"""Concurrency, TOCTOU, meeting preemption, cancel-storm, and NDJSON tests for Charoite Voice."""
from __future__ import annotations

import io
import json
import pathlib
import threading
import time

import charoite_schema
from charoite_voice.config import VoiceConfig
from charoite_voice.duplex import VoiceState
from charoite_voice.engine import VoiceEngine, fail_closed_meeting_probe
from charoite_voice.evidence import ReadOnlyMemoryBridge
from charoite_voice.llm_client import StreamMetrics, VoiceLLMClient
from charoite_voice.tts import NullTTSBackend, SpeechOutput


# --- Mandatory Test 1: TOCTOU barge-in race & stale epoch fencing -----------

def test_speech_output_eliminates_toctou_and_blocks_stale_chunks():
    backend = NullTTSBackend(char_duration_s=0.02)
    out = SpeechOutput(backend)
    out.sync_epoch(1)

    # Start speaking epoch 1 in a worker thread, interrupt immediately on start.
    started = threading.Event()
    backend._on_start = lambda _t: started.set()
    res_box: dict = {}

    def _run_speak():
        res_box["r1"] = out.speak(1, "Длинная реплика, которую сейчас перебьют.")

    th = threading.Thread(target=_run_speak)
    th.start()
    assert started.wait(timeout=2.0)

    silence_ms = out.interrupt(new_epoch=2)
    th.join(timeout=2.0)

    assert silence_ms < 150.0
    assert res_box["r1"].interrupted is True
    assert backend.stop_count == 1

    # Any late chunk arriving with old epoch 1 MUST NEVER reach the backend!
    late = out.speak(1, "Запоздавший кусок старой эпохи")
    assert late.spoken is False
    assert late.reason == "stale_epoch"
    assert "Запоздавший кусок старой эпохи" not in backend.spoken_texts

    # New epoch 2 speaks normally.
    backend._on_start = None
    backend.char_duration_s = 0.0
    ok = out.speak(2, "Новая эпоха")
    assert ok.spoken is True
    assert ok.interrupted is False
    assert "Новая эпоха" in backend.spoken_texts


def test_speech_output_interrupt_never_blocks_on_prepare_and_prevents_overlap():
    in_prepare = threading.Event()
    release_prepare = threading.Event()

    def _slow_prepare(_text: str) -> None:
        in_prepare.set()
        release_prepare.wait(timeout=2.0)

    backend = NullTTSBackend(prepare_hook=_slow_prepare)
    out = SpeechOutput(backend)
    out.sync_epoch(1)
    res_box: dict = {}

    th = threading.Thread(target=lambda: res_box.update(r=out.speak(1, "Фраза на синтезе")))
    th.start()
    assert in_prepare.wait(timeout=2.0)

    # Interrupt returns IMMEDIATELY while prepare() is still blocked!
    t0 = time.monotonic()
    silence_ms = out.interrupt(new_epoch=2)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 100.0
    assert silence_ms < 100.0

    # Release slow prepare() -> stale epoch MUST NOT play!
    release_prepare.set()
    th.join(timeout=2.0)
    assert res_box["r"].spoken is False
    assert res_box["r"].reason == "stale_epoch"
    assert backend.spoken_texts == []

    # Verify playback_lock serializes slow stop_immediate() vs next speak(epoch=2) (no overlap!).
    backend2 = NullTTSBackend(char_duration_s=0.5, stop_delay_s=0.05)
    out2 = SpeechOutput(backend2)
    out2.sync_epoch(1)
    started = threading.Event()
    backend2._on_start = lambda _t: started.set()
    t_old = threading.Thread(target=lambda: out2.speak(1, "Старый звук"))
    t_old.start()
    assert started.wait(timeout=2.0)

    t_int = threading.Thread(target=lambda: out2.interrupt(new_epoch=2))
    t_int.start()
    time.sleep(0.01)  # interrupt holds _playback_lock while stopping old handle
    backend2._on_start = None
    backend2.char_duration_s = 0.0
    res_new = out2.speak(2, "Новый звук")
    t_int.join(timeout=2.0)
    t_old.join(timeout=2.0)
    assert res_new.spoken is True
    assert backend2.overlap_detected is False


# --- Mandatory Test 2: Live meeting starts mid-TTS & mid-stalled-LLM --------

class _HangingLLMClient:
    fast_model = "qwen3.5:4b"
    deep_model = "qwen4:35b-a3b"

    def __init__(self):
        self.in_stream = threading.Event()
        self.cancelled_ev = threading.Event()
        self.evicted_count = 0
        self.last_cancel_release_ms = 0.0

    def cancel_all(self, *, wait_s: float = 0.0) -> None:
        _ = wait_s
        self.cancelled_ev.set()

    def close(self) -> None:
        self.cancelled_ev.set()

    def stream_chat(self, *, tier, messages, epoch, cancel_event=None, think=False, num_predict=None, metrics_out=None):
        _ = (tier, messages, epoch, think, num_predict)
        self.in_stream.set()
        for _ in range(100):
            if self.cancelled_ev.is_set() or (cancel_event is not None and cancel_event.is_set()):
                if metrics_out is not None:
                    metrics_out.cancelled = True
                return
            time.sleep(0.01)
        yield "Это не должно дойти до озвучки."


def test_meeting_starts_mid_tts_and_mid_stalled_llm_and_unreadable_fails_closed(tmp_path: pathlib.Path):
    meeting_flag = {"active": False, "fail": False}

    def _probe() -> bool:
        if meeting_flag["fail"]:
            raise OSError("cannot read daemon.lock")
        return meeting_flag["active"]

    events: list[dict] = []
    cfg = VoiceConfig(enabled=True, tts_backend="null", meeting_poll_s=0.05)
    llm_stub = _HangingLLMClient()
    tts = NullTTSBackend(char_duration_s=0.05)
    engine = VoiceEngine(
        cfg,
        llm_client=llm_stub,
        tts_backend=tts,
        meeting_probe=_probe,
        event_sink=events.append,
    )
    engine.start()
    try:
        # 1. Start a chitchat turn that hangs inside LLM stream.
        tel_box: dict = {}
        th = threading.Thread(target=lambda: tel_box.update(tel=engine.handle_utterance("Привет!")))
        th.start()
        assert llm_stub.in_stream.wait(timeout=2.0)

        # Live meeting begins mid-LLM!
        meeting_flag["active"] = True
        th.join(timeout=2.0)
        assert not th.is_alive()
        assert llm_stub.cancelled_ev.is_set()
        assert engine.duplex.state is VoiceState.PAUSED_MEETING
        assert any(e.get("type") == "meeting_paused" for e in events)
        assert tel_box["tel"].interrupted or tel_box["tel"].paused_for_meeting

        # While meeting is active, new utterances are refused without touching TTS/LLM.
        t_paused = engine.handle_utterance("Расскажи про задачи")
        assert t_paused.paused_for_meeting is True
        assert tts.spoken_texts == []

        # Meeting ends -> engine resumes cleanly.
        meeting_flag["active"] = False
        time.sleep(0.12)
        assert engine.duplex.state is VoiceState.IDLE

        # 2. Unreadable meeting signal MUST fail closed!
        meeting_flag["fail"] = True
        assert engine.meeting_guard.check_once() is True
        assert engine.duplex.state is VoiceState.PAUSED_MEETING
        assert "unreadable" in engine.meeting_guard.reason
    finally:
        engine.close()


def test_meeting_starts_during_active_tts_stops_audio_immediately():
    active = {"on": False}
    cfg = VoiceConfig(enabled=True, tts_backend="null", meeting_poll_s=0.05)
    tts = NullTTSBackend(char_duration_s=0.05)
    started = threading.Event()
    tts._on_start = lambda _t: started.set()

    class _FastStub:
        fast_model = "qwen3.5:4b"
        deep_model = "qwen4:35b-a3b"
        evicted_count = 0
        def cancel_all(self, *, wait_s: float = 0.0) -> None:
            _ = wait_s
        def close(self) -> None:
            pass
        def stream_chat(self, **_kw):
            yield "Очень длинное приветственное предложение для проверки остановки речи! "

    engine = VoiceEngine(cfg, llm_client=_FastStub(), tts_backend=tts, meeting_probe=lambda: active["on"])
    engine.start()
    try:
        box: dict = {}
        th = threading.Thread(target=lambda: box.update(tel=engine.handle_utterance("Привет!")))
        th.start()
        assert started.wait(timeout=2.0)

        active["on"] = True
        th.join(timeout=2.0)
        assert not th.is_alive()
        assert tts.stop_count >= 1
        assert engine.duplex.state is VoiceState.PAUSED_MEETING
        assert box["tel"].interrupted or box["tel"].paused_for_meeting
    finally:
        engine.close()


# --- Mandatory Test 5: Rapid cancel storm on busy 35B + clean follow-up -----

class _BlockingStreamResp:
    def __init__(self, idx: int, *, slow: bool):
        self.idx = idx
        self.slow = slow
        self.status_code = 200
        self.text = ""
        self.closed = False
        self._close_ev = threading.Event()

    def iter_lines(self):
        if not self.slow:
            yield json.dumps({"message": {"content": "Финал принят."}, "done": True}).encode()
            return
        for step in range(40):
            if self._close_ev.wait(timeout=0.015):
                raise OSError("socket closed on cancel")
            yield json.dumps({"message": {"content": f"слово{step} "}, "done": False}).encode()

    def close(self) -> None:
        self.closed = True
        self._close_ev.set()


def test_rapid_cancel_storm_evicts_stale_35b_and_clean_followup_succeeds():
    resps: list[_BlockingStreamResp] = []

    class _StormSession:
        def __init__(self):
            self._n = 0
            self._lock = threading.Lock()

        def get(self, url, **kwargs):
            _ = (url, kwargs)

            class _VerResp:
                status_code = 200

                def json(self):
                    return {"version": "0.40.21"}

                def close(self):
                    pass

            return _VerResp()

        def post(self, url, **kwargs):
            _ = (url, kwargs)
            with self._lock:
                self._n += 1
                idx = self._n
            r = _BlockingStreamResp(idx, slow=(idx <= 4))
            resps.append(r)
            return r

        def close(self) -> None:
            pass

    cfg = VoiceConfig(enabled=True, ollama_url="http://127.0.0.1:11434")
    client = VoiceLLMClient(cfg, session=_StormSession())
    workers: list[threading.Thread] = []

    try:
        # Launch 4 overlapping slow 35B generations; each newer epoch evicts the prior one.
        for ep in range(1, 5):
            def _run(e: int) -> None:
                list(client.stream_chat(tier="deep", messages=[{"role": "user", "content": f"q{e}"}], epoch=e))

            th = threading.Thread(target=_run, args=(ep,))
            th.start()
            workers.append(th)
            time.sleep(0.03)

        # Cancel the 4th slow generation and immediately run follow-up epoch 5.
        client.cancel_tier("deep", wait_s=1.0)
        for th in workers:
            th.join(timeout=2.0)
            assert not th.is_alive()

        m = StreamMetrics(model="qwen4:35b-a3b", tier="deep", epoch=5)
        out = "".join(
            client.stream_chat(tier="deep", messages=[{"role": "user", "content": "ok"}], epoch=5, metrics_out=m)
        )
        assert out == "Финал принят."
        assert m.ttft_ms is not None and m.ttft_ms < 200.0
        assert client.evicted_count >= 3
        assert all(r.closed for r in resps)

        # Late stale epoch < current epoch MUST NOT evict a newer active turn!
        hold_ev = threading.Event()
        slow_new = _BlockingStreamResp(99, slow=True)

        class _EpochSess(_StormSession):
            def post(self, url, **kwargs):
                _ = (url, kwargs)
                hold_ev.set()
                return slow_new

        c2 = VoiceLLMClient(cfg, session=_EpochSess())
        t_new = threading.Thread(
            target=lambda: list(c2.stream_chat(tier="deep", messages=[], epoch=10))
        )
        t_new.start()
        assert hold_ev.wait(timeout=2.0)
        m_stale = StreamMetrics(model="qwen4:35b-a3b", tier="deep", epoch=9)
        assert list(c2.stream_chat(tier="deep", messages=[], epoch=9, metrics_out=m_stale)) == []
        assert m_stale.cancelled is True
        assert slow_new.closed is False
        c2.cancel_tier("deep", wait_s=1.0)
        t_new.join(timeout=2.0)
        c2.close()
    finally:
        client.close()


def test_fail_closed_meeting_probe_detects_flock_and_raises_on_io_error(tmp_path: pathlib.Path, monkeypatch):
    import fcntl

    # Absent lockfile -> idle (False).
    assert fail_closed_meeting_probe(tmp_path) is False

    # Held flock -> active (True).
    logs = tmp_path / "logs"
    logs.mkdir()
    lock_file = logs / "daemon.lock"
    lock_file.write_text("", encoding="utf-8")
    with lock_file.open("r+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert fail_closed_meeting_probe(tmp_path) is True
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    assert fail_closed_meeting_probe(tmp_path) is False

    # PermissionError / unreadable lock -> raises (so MeetingGuard fails closed!).
    monkeypatch.setattr("charoite_voice.engine.os.open", lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("denied")))
    try:
        fail_closed_meeting_probe(tmp_path)
        assert False, "expected PermissionError"
    except PermissionError:
        pass


def test_stream_error_never_speaks_truncated_llm_output(tmp_path: pathlib.Path):
    vault = tmp_path / "vault"
    cache = tmp_path / "cache"
    (vault / "Встречи").mkdir(parents=True)
    (vault / "Встречи" / "2026-12-12 Релиз.md").write_text(
        "---\ndate: 2026-12-12\ntype: meeting\n---\n# Релиз\n\n"
        "## Решения\n- Решили перенести релиз на 2026-12-18.\n",
        encoding="utf-8",
    )

    class _HalfBrokenLLM:
        fast_model = "qwen3.5:4b"
        deep_model = "qwen4:35b-a3b"
        evicted_count = 0
        def cancel_all(self, *, wait_s: float = 0.0) -> None:
            _ = wait_s
        def close(self) -> None:
            pass
        def stream_chat(self, **_kw):
            yield "Половина обрезанного "
            raise RuntimeError("voice LLM stream truncated without done")

    cfg = VoiceConfig(enabled=True, tts_backend="null")
    bridge = ReadOnlyMemoryBridge(graph_dir=vault, cache_dir=cache, schema=charoite_schema.CHAROITE)
    tts = NullTTSBackend()
    engine = VoiceEngine(cfg, memory_bridge=bridge, llm_client=_HalfBrokenLLM(), tts_backend=tts, meeting_probe=lambda: False)
    engine.start()
    try:
        tel = engine.handle_utterance("Что решили по релизу?")
        assert tel.error
        assert tel.used_fallback is True
        assert "Половина обрезанного" not in tel.answer_text
        assert "2026-12-18" in tel.answer_text
    finally:
        engine.close()
        bridge.close()


# --- NDJSON stdio protocol & full grounded turn with static ACK -------------

def test_ndjson_stdio_loop_and_static_ack_before_deep_answer(tmp_path: pathlib.Path):
    vault = tmp_path / "vault"
    cache = tmp_path / "cache"
    (vault / "Встречи").mkdir(parents=True)
    (vault / "Встречи" / "2026-12-12 Релиз.md").write_text(
        "---\ndate: 2026-12-12\ntype: meeting\n---\n# Релиз\n\n"
        "## Решения\n- Решили перенести релиз на 2026-12-18.\n",
        encoding="utf-8",
    )

    class _DeepStub:
        fast_model = "qwen3.5:4b"
        deep_model = "qwen4:35b-a3b"
        evicted_count = 0
        def cancel_all(self, *, wait_s: float = 0.0) -> None:
            _ = wait_s
        def close(self) -> None:
            pass
        def stream_chat(self, *, tier, **_kw):
            if tier == "fast":
                yield "Привет, рад слышать!"
            else:
                yield "По встрече Релиз от 12 декабря релиз перенесли на 18 декабря."

    cfg = VoiceConfig(enabled=True, tts_backend="null")
    bridge = ReadOnlyMemoryBridge(graph_dir=vault, cache_dir=cache, schema=charoite_schema.CHAROITE)
    tts = NullTTSBackend()
    engine = VoiceEngine(cfg, memory_bridge=bridge, llm_client=_DeepStub(), tts_backend=tts, meeting_probe=lambda: False)

    stdin = io.StringIO(
        json.dumps({"cmd": "partial", "text": "что решили по"}) + "\n"
        + json.dumps({"cmd": "utterance", "text": "Что решили по релизу?"}) + "\n"
        + json.dumps([1, 2, 3]) + "\n"
        + json.dumps({"cmd": "barge_in", "duration_s": "nan-bad"}) + "\n"
        + json.dumps({"cmd": "status"}) + "\n"
        + "not-json\n"
        + json.dumps({"cmd": "stop"}) + "\n"
    )
    stdout = io.StringIO()
    rc = engine.run_ndjson_stdio(stdin, stdout)
    bridge.close()

    assert rc == 0
    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    types = [e["type"] for e in lines]
    assert "ready" in types
    assert "partial" in types
    assert "turn_done" in types
    assert "status" in types
    assert types.count("error") >= 3

    turn = next(e for e in lines if e["type"] == "turn_done")
    assert turn["ack_text"].startswith("Сейчас")
    assert turn["grounded"] is True
    assert "18 декабря" in turn["answer_text"]
    # Static ACK was spoken FIRST before the grounded answer!
    assert tts.spoken_texts[0] == turn["ack_text"]
    assert "18 декабря" in " ".join(tts.spoken_texts[1:])
