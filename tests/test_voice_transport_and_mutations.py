"""Deterministic transport, non-blocking cancel, command-safety, and mutation tests for Charoite Voice."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest
import requests

import charoite_voice.llm_client as llm_client_mod
from charoite_voice.config import VoiceConfig
from charoite_voice.llm_client import StreamMetrics, VoiceLLMClient, _ActiveGeneration
from charoite_voice.tts import (
    LocalHttpTTSBackend,
    MacOSSayBackend,
    NullTTSBackend,
    SpeechOutput,
    pronunciation,
)


def test_voice_reads_calendar_dates_but_preserves_invalid_dates_and_identifiers():
    raw = "Источник «2024-02-29». Задача на 2026-12-18."
    assert pronunciation(raw) == (
        "Источник двадцать девятое февраля две тысячи двадцать четвёртого года. "
        "Задача на восемнадцатое декабря две тысячи двадцать шестого года."
    )
    assert pronunciation("до 2023-01-03") == "до третьего января две тысячи двадцать третьего года"
    assert pronunciation("к 2000-09-20") == "к двадцатому сентября двухтысячного года"
    assert pronunciation("с 2030-10-31") == "с тридцать первого октября две тысячи тридцатого года"
    tricky = "2025-02-29, 2026-13-10, item-2025-01-01, /2025-01-02/path, 2025-01-03T09:10"
    assert pronunciation(tricky) == tricky


class _FakeResp:
    def __init__(
        self,
        status_code: int = 200,
        *,
        lines: list[bytes] | None = None,
        content: bytes = b"",
        text: str = "",
        json_body: object = None,
        invalid_json: bool = False,
        on_line=None,
    ):
        self.status_code = status_code
        self._lines = lines or []
        self.content = content
        self.text = text
        self._json_body = json_body
        self._invalid_json = invalid_json
        self._on_line = on_line
        self.closed = False
        self.close_count = 0

    def iter_lines(self):
        for idx, line in enumerate(self._lines):
            if self._on_line is not None:
                self._on_line(idx)
            yield line

    def iter_content(self, chunk_size):
        assert chunk_size == 16384
        yield self.content

    def json(self):
        if self._invalid_json:
            raise ValueError("bad json")
        return self._json_body

    def close(self) -> None:
        self.closed = True
        self.close_count += 1


class _QueueSession:
    def __init__(self, post_resps: list[_FakeResp], *, version_resps: list[_FakeResp] | None = None):
        self._post_resps = list(post_resps)
        self._version_resps = list(version_resps or [_FakeResp(200, json_body={"version": "0.40.21"})])
        self.post_calls: list[dict] = []
        self.get_calls: list[dict] = []

    def get(self, url, **kwargs):
        self.get_calls.append({"url": url, "kwargs": kwargs})
        return self._version_resps.pop(0) if len(self._version_resps) > 1 else self._version_resps[0]

    def post(self, url, **kwargs):
        self.post_calls.append({"url": url, "kwargs": kwargs})
        return self._post_resps.pop(0) if len(self._post_resps) > 1 else self._post_resps[0]


# --- Ollama /api/version contract boundaries & caching ----------------------

def test_ollama_version_exact_boundary_cache_hit_and_all_rejections():
    # Exact minimum version 0.34.4 succeeds and caches across subsequent calls.
    r1 = _FakeResp(200, lines=[json.dumps({"message": {"content": "раз"}, "done": True}).encode()])
    r2 = _FakeResp(200, lines=[json.dumps({"message": {"content": "два"}, "done": True}).encode()])
    ver_ok = _FakeResp(200, json_body={"version": "0.34.4"})
    sess = _QueueSession([r1, r2], version_resps=[ver_ok])
    cfg = VoiceConfig(enabled=True, llm_timeout_s=2.0, fast_num_predict=77, deep_num_predict=188)
    client = VoiceLLMClient(cfg, session=sess)

    assert "".join(client.stream_chat(tier="fast", messages=[], epoch=1)) == "раз"
    assert ver_ok.closed is True
    assert sess.get_calls[0]["kwargs"]["timeout"] == (2.0, 2.0)
    assert sess.post_calls[0]["kwargs"]["timeout"] == (2.0, 2.0)
    assert sess.post_calls[0]["kwargs"]["json"]["options"]["num_predict"] == 77

    # Second call reuses verified base (no second GET) and still pins :local and deep num_predict.
    assert "".join(
        client.stream_chat(tier="deep", messages=[], epoch=2, think=True)
    ) == "два"
    assert len(sess.get_calls) == 1
    assert sess.post_calls[1]["kwargs"]["json"]["model"] == f"{cfg.deep_model}:local"
    assert sess.post_calls[1]["kwargs"]["json"]["think"] is True
    assert sess.post_calls[1]["kwargs"]["json"]["options"]["num_predict"] == 188

    # Explicit num_predict override wins over tier default; unknown tier raises ValueError.
    r3 = _FakeResp(200, lines=[json.dumps({"message": {"content": "три"}, "done": True}).encode()])
    sess._post_resps = [r3]
    assert "".join(client.stream_chat(tier="fast", messages=[], epoch=3, num_predict=33)) == "три"
    assert sess.post_calls[2]["kwargs"]["json"]["options"]["num_predict"] == 33
    with pytest.raises(ValueError, match="unknown voice LLM tier"):
        list(client.stream_chat(tier="invalid", messages=[], epoch=4))

    # Rejections on /api/version: exact 300 redirect, 500 HTTP, invalid JSON, non-dict, error dict, prerelease.
    cases = [
        (_FakeResp(300), "redirect"),
        (_FakeResp(400), "HTTP 400"),
        (_FakeResp(500), "HTTP 500"),
        (_FakeResp(200, invalid_json=True), "invalid /api/version JSON"),
        (_FakeResp(200, json_body=["0.40.0"]), "unexpected /api/version"),
        (_FakeResp(200, json_body={"error": "version endpoint disabled"}), "unexpected /api/version"),
        (_FakeResp(200, json_body={"version": "0.34.3"}), "0.34.4"),
        (_FakeResp(200, json_body={"version": "0.34.4-rc1"}), "0.34.4"),
        (_FakeResp(200, json_body={"version": 12345}), "0.34.4"),
    ]
    for bad_ver, expected_msg in cases:
        c = VoiceLLMClient(cfg, session=_QueueSession([_FakeResp(200)], version_resps=[bad_ver]))
        with pytest.raises(RuntimeError, match=expected_msg):
            list(c.stream_chat(tier="fast", messages=[], epoch=1))
        assert bad_ver.closed is True


# --- HTTP error boundaries, exact metrics, and total HTTP stream deadline ---

def test_stream_chat_exact_300_redirect_503_preview_and_exact_metrics(monkeypatch):
    cfg = VoiceConfig(enabled=True, llm_timeout_s=10.0)

    # Exact lower redirect boundary 300 refused as redirect.
    r300 = _FakeResp(300)
    c300 = VoiceLLMClient(cfg, session=_QueueSession([r300]))
    with pytest.raises(RuntimeError, match="redirect"):
        list(c300.stream_chat(tier="fast", messages=[], epoch=1))
    assert r300.closed is True

    # No upstream error text in application diagnostics.
    long_err = "runner busy " + ("q" * 240)
    r503 = _FakeResp(503, text=long_err)
    c503 = VoiceLLMClient(cfg, session=_QueueSession([r503]))
    with pytest.raises(RuntimeError, match=r"503") as exc_info:
        list(c503.stream_chat(tier="fast", messages=[], epoch=1))
    assert "runner busy" not in str(exc_info.value)
    assert r503.closed is True

    # Deterministic monotonic clock checks fractional ttft_ms, total_ms, blank-line skip, and exact deadline boundary.
    times = iter([100.0, 100.01, 100.01234, 100.01234, 110.0, 110.05678])
    monkeypatch.setattr(llm_client_mod, "time", SimpleNamespace(monotonic=lambda: next(times)))
    lines = [
        b"",
        json.dumps({"message": {"content": "АБ"}, "done": False}).encode(),
        json.dumps({"message": {"content": "ВГД"}, "done": True}).encode(),
    ]
    r_ok = _FakeResp(200, lines=lines)
    c_ok = VoiceLLMClient(cfg, session=_QueueSession([r_ok]))
    m = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=1)
    assert "".join(c_ok.stream_chat(tier="fast", messages=[], epoch=1, metrics_out=m)) == "АБВГД"
    assert m.ttft_ms == 12.34
    assert m.total_ms == 10056.78
    assert m.chars == 5
    assert r_ok.closed is True
    assert r_ok.close_count == 1


def test_stream_chat_enforces_total_http_deadline_and_records_errors(monkeypatch):
    cfg = VoiceConfig(enabled=True, llm_timeout_s=5.0)
    # t0 = 10.0 -> deadline = 15.0; first line at 15.001 exceeds total stream lifetime!
    times = iter([10.0, 15.001, 15.002])
    monkeypatch.setattr(llm_client_mod, "time", SimpleNamespace(monotonic=lambda: next(times)))
    r_slow = _FakeResp(200, lines=[json.dumps({"message": {"content": "поздно"}, "done": True}).encode()])
    c_slow = VoiceLLMClient(cfg, session=_QueueSession([r_slow]))
    m_to = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=1)
    with pytest.raises(TimeoutError, match="total stream timeout"):
        list(c_slow.stream_chat(tier="fast", messages=[], epoch=1, metrics_out=m_to))
    assert "TimeoutError" in m_to.error
    assert r_slow.closed is True

    # RequestException without cancel populates metrics_out.error and re-raises.
    class _FailPostSess(_QueueSession):
        def post(self, url, **kwargs):
            _ = (url, kwargs)
            raise requests.ConnectionError("refused")

    monkeypatch.setattr(llm_client_mod, "time", SimpleNamespace(monotonic=lambda: 20.0))
    c_err = VoiceLLMClient(cfg, session=_FailPostSess([]))
    m_err = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=1)
    with pytest.raises(requests.ConnectionError):
        list(c_err.stream_chat(tier="fast", messages=[], epoch=1, metrics_out=m_err))
    assert m_err.error == "ConnectionError"


# --- Mid-stream cancel, cancel during post(), cancel-error metrics, slot release ---

def test_stream_chat_mid_stream_cancel_and_cancel_exception_metrics(monkeypatch):
    cfg = VoiceConfig(enabled=True)
    ev = threading.Event()

    def _cancel_on_second(idx: int) -> None:
        if idx == 1:
            ev.set()

    r_mid = _FakeResp(
        200,
        lines=[
            json.dumps({"message": {"content": "первый"}, "done": False}).encode(),
            json.dumps({"message": {"content": "второй-не-должен-выйти"}, "done": True}).encode(),
        ],
        on_line=_cancel_on_second,
    )
    client = VoiceLLMClient(cfg, session=_QueueSession([r_mid]))
    m = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=1)
    chunks = list(client.stream_chat(tier="fast", messages=[], epoch=1, cancel_event=ev, metrics_out=m))
    client.close()
    assert chunks == ["первый"]
    assert m.cancelled is True
    assert m.error == ""
    assert r_mid.closed is True

    # OSError raised while cancel_event is set marks cancelled=True and suppresses exception.
    ev2 = threading.Event()

    class _RaiseOnCancelResp(_FakeResp):
        def iter_lines(self):
            ev2.set()
            raise OSError("socket aborted")
            yield b""

    r_os = _RaiseOnCancelResp(200)
    client2 = VoiceLLMClient(cfg, session=_QueueSession([r_os]))
    m2 = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=2)
    assert list(client2.stream_chat(tier="fast", messages=[], epoch=2, cancel_event=ev2, metrics_out=m2)) == []
    client2.close()
    assert m2.cancelled is True
    assert m2.error == ""
    assert r_os.closed is True


def test_cancel_during_in_flight_post_closes_once_and_emits_nothing():
    cfg = VoiceConfig(enabled=True)
    in_post = threading.Event()
    release_post = threading.Event()
    late_resp = _FakeResp(
        200,
        lines=[json.dumps({"message": {"content": "утечка"}, "done": True}).encode()],
    )

    class _SlowPostSess(_QueueSession):
        def post(self, url, **kwargs):
            _ = (url, kwargs)
            in_post.set()
            release_post.wait(timeout=2.0)
            return late_resp

    client = VoiceLLMClient(cfg, session=_SlowPostSess([]))
    m = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=1)
    out: list[str] = []

    def _run():
        out.extend(client.stream_chat(tier="fast", messages=[], epoch=1, metrics_out=m))

    th = threading.Thread(target=_run)
    th.start()
    assert in_post.wait(timeout=2.0)

    # Cancel while post() has not yet attached a response.
    client.cancel_tier("fast", wait_s=0.0)
    release_post.set()
    th.join(timeout=2.0)
    client.close()

    assert out == []
    assert m.cancelled is True
    assert late_resp.closed is True
    assert late_resp.close_count == 1


def test_non_blocking_cancel_all_eviction_and_bounded_close_threads():
    cfg = VoiceConfig(enabled=True)
    release_close = threading.Event()
    close_started = threading.Event()

    class _HungReadAndCloseResp:
        def __init__(self):
            self.status_code = 200
            self.text = ""
            self.closed = False
            self.close_count = 0
            self.read_started = threading.Event()
            self._unblock_read = threading.Event()

        def iter_lines(self):
            self.read_started.set()
            self._unblock_read.wait(timeout=5.0)
            raise OSError("unblocked")
            yield b""

        def close(self) -> None:
            close_started.set()
            release_close.wait(timeout=5.0)
            self.close_count += 1
            self.closed = True
            self._unblock_read.set()

    resps = [_HungReadAndCloseResp() for _ in range(4)]
    client = VoiceLLMClient(cfg, session=_QueueSession(resps), max_close_threads=2)
    workers: list[threading.Thread] = []

    try:
        # Start fast and deep streams with hung reads and hung close().
        t_fast = threading.Thread(target=lambda: list(client.stream_chat(tier="fast", messages=[], epoch=1)))
        t_deep = threading.Thread(target=lambda: list(client.stream_chat(tier="deep", messages=[], epoch=1)))
        t_fast.start()
        t_deep.start()
        workers.extend([t_fast, t_deep])
        assert resps[0].read_started.wait(timeout=2.0)
        assert resps[1].read_started.wait(timeout=2.0)

        # cancel_all(wait_s=0.0) MUST return immediately even while close() is hung!
        t0 = time.monotonic()
        client.cancel_all(wait_s=0.0)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert elapsed_ms < 80.0
        assert close_started.wait(timeout=2.0)

        # Close-thread cap (max_close_threads=2): 3rd schedule is refused while 2 close workers are hung!
        assert client._schedule_close(_FakeResp(200)) is False

        # Same-epoch eviction (epoch == prev.epoch) also evicts prev without blocking; stale epoch (<) is rejected.
        r_same1 = _HungReadAndCloseResp()
        r_same2 = _FakeResp(200, lines=[json.dumps({"message": {"content": "новый"}, "done": True}).encode()])
        c2 = VoiceLLMClient(cfg, session=_QueueSession([r_same1, r_same2]), max_close_threads=2)
        t_old = threading.Thread(target=lambda: list(c2.stream_chat(tier="deep", messages=[], epoch=5)))
        t_old.start()
        assert r_same1.read_started.wait(timeout=2.0)

        m_stale = StreamMetrics(model=cfg.deep_model, tier="deep", epoch=4)
        assert list(c2.stream_chat(tier="deep", messages=[], epoch=4, metrics_out=m_stale)) == []
        assert m_stale.cancelled is True
        assert c2.evicted_count == 0

        t_ev0 = time.monotonic()
        got = "".join(c2.stream_chat(tier="deep", messages=[], epoch=5))
        assert (time.monotonic() - t_ev0) * 1000.0 < 120.0
        assert got == "новый"
        assert c2.evicted_count == 1
        # Below cap, _schedule_close returns True and closes cleanly.
        r_extra = _FakeResp(200)
        assert c2._schedule_close(r_extra) is True
    finally:
        release_close.set()
        for r in resps:
            r._unblock_read.set()
        client.close()
        for w in workers:
            w.join(timeout=2.0)
        if "r_same1" in locals():
            r_same1._unblock_read.set()
            t_old.join(timeout=2.0)
            c2.close()


def test_release_slot_fractional_cancel_ms_and_active_generation_oneshot(monkeypatch):
    cfg = VoiceConfig(enabled=True)
    # Direct unit test of _ActiveGeneration one-shot close & exact fractional release ms.
    ev = threading.Event()
    gen = _ActiveGeneration(epoch=1, cancel_event=ev)
    resp = _FakeResp(200)
    assert gen.attach_response(resp) is False
    monkeypatch.setattr(llm_client_mod, "time", SimpleNamespace(monotonic=lambda: 10.0))
    assert gen.abort() is resp
    assert gen.abort() is None
    assert gen.take_unclosed_response() is None

    monkeypatch.setattr(llm_client_mod, "time", SimpleNamespace(monotonic=lambda: 10.01567))
    client = VoiceLLMClient(cfg, session=_QueueSession([]))
    client._active["deep"] = gen
    client._release_slot("deep", gen)
    assert client.last_cancel_release_ms == 15.67
    assert client.cancel_tier("deep") is None  # slot cleared cleanly

    # Stale evicted gen finishing must NOT delete a newer active gen from _active[tier].
    newer = _ActiveGeneration(epoch=2, cancel_event=threading.Event())
    client._active["deep"] = newer
    client._release_slot("deep", gen)
    assert client._active.get("deep") is newer

    # Normal take_unclosed_response is also one-shot.
    gen2 = _ActiveGeneration(epoch=3, cancel_event=threading.Event())
    r2 = _FakeResp(200)
    assert gen2.attach_response(r2) is False
    assert gen2.take_unclosed_response() is r2
    assert gen2.take_unclosed_response() is None


def test_cancel_while_checking_ollama_version_skips_chat_and_releases_the_tier():
    cancel = threading.Event()

    class CancelDuringVersionCheck(_QueueSession):
        def get(self, url, **kwargs):
            response = super().get(url, **kwargs)
            cancel.set()
            return response

    cfg = VoiceConfig(enabled=True)
    frame = json.dumps({"message": {"content": "новый"}, "done": True}).encode()
    session = CancelDuringVersionCheck([_FakeResp(lines=[frame])])
    client = VoiceLLMClient(cfg, session=session)
    metrics = StreamMetrics(model=cfg.deep_model, tier="deep", epoch=1)
    try:
        assert not list(client.stream_chat(
            tier="deep", messages=[], epoch=1, cancel_event=cancel, metrics_out=metrics,
        ))
        assert len(session.get_calls) == 1 and not session.post_calls
        assert metrics.cancelled is True and not metrics.error
        assert list(client.stream_chat(tier="deep", messages=[], epoch=2)) == ["новый"]
        assert len(session.post_calls) == 1 and client.evicted_count == 0
    finally:
        client.close()


def test_pre_cancelled_generation_never_consumes_a_chat_slot_or_response():
    cfg = VoiceConfig(enabled=True)
    cancelled = threading.Event()
    cancelled.set()
    session = _QueueSession([])
    client = VoiceLLMClient(cfg, session=session)
    metrics = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=4)
    assert not list(client.stream_chat(
        tier="fast", messages=[], epoch=4, cancel_event=cancelled, metrics_out=metrics,
    ))
    assert metrics.cancelled and not session.post_calls
    assert client.cancel_tier("fast") is None
    late = _ActiveGeneration(epoch=4, cancel_event=cancelled)
    assert late.attach_response(_FakeResp()) is True
    assert late.take_unclosed_response() is None
    assert late.abort() is None


def test_stream_cleanup_releases_normal_connections_inline_but_dispatches_cancellation(monkeypatch):
    cfg = VoiceConfig(enabled=True)
    event = threading.Event()
    frame = b'{"message":{"content":"ok"},"done":true}'
    normal = _FakeResp(lines=[frame])
    cancelled = _FakeResp(lines=[frame], on_line=lambda _: event.set())
    client = VoiceLLMClient(cfg, session=_QueueSession([normal, cancelled]))
    pending = []

    def enqueue(response):
        pending.append(response)
        return True

    monkeypatch.setattr(client, "_schedule_close", enqueue)
    assert list(client.stream_chat(tier="fast", messages=[], epoch=1)) == ["ok"]
    assert normal.close_count == 1 and not pending
    assert not list(client.stream_chat(tier="fast", messages=[], epoch=2, cancel_event=event))
    assert pending == [cancelled] and not cancelled.closed
    pending.pop().close()
    assert cancelled.close_count == 1


# --- Direct requests transport path (session=None) via conftest guard -------

def test_sessionless_llm_and_tts_use_direct_requests_with_proxies_for(_сеть_закрыта):
    seen_ver: list[dict] = []
    seen_chat: list[dict] = []
    seen_tts: list[dict] = []

    def _ver_route(url, **kwargs):
        seen_ver.append({"url": url, "kwargs": kwargs})
        return _FakeResp(200, json_body={"version": "0.40.21"})

    def _chat_route(url, **kwargs):
        seen_chat.append({"url": url, "kwargs": kwargs})
        return _FakeResp(200, lines=[json.dumps({"message": {"content": "ок"}, "done": True}).encode()])

    def _tts_route(url, **kwargs):
        seen_tts.append({"url": url, "kwargs": kwargs})
        return _FakeResp(200, content=b"\x01\x02\x03\x04")

    _сеть_закрыта[("GET", "http://127.0.0.1:11434/api/version")] = _ver_route
    _сеть_закрыта[("POST", "http://127.0.0.1:11434/api/chat")] = _chat_route
    _сеть_закрыта[("POST", "http://127.0.0.1:8880/v1/audio/speech")] = _tts_route

    cfg = VoiceConfig(enabled=True, ollama_url="http://127.0.0.1:11434")
    llm = VoiceLLMClient(cfg)  # session=None -> real requests.get / requests.post
    assert "".join(llm.stream_chat(tier="fast", messages=[], epoch=1)) == "ок"
    assert seen_ver[0]["kwargs"]["allow_redirects"] is False
    assert seen_ver[0]["kwargs"]["proxies"] == {"http": None, "https": None, "all": None}
    assert seen_chat[0]["kwargs"]["allow_redirects"] is False
    assert seen_chat[0]["kwargs"]["proxies"] == {"http": None, "https": None, "all": None}
    assert seen_chat[0]["kwargs"]["stream"] is True
    assert seen_chat[0]["kwargs"]["timeout"] == (5.0, 45.0)

    tts = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880")  # session=None -> real requests.post
    assert tts.synthesize_pcm("Тест") == b"\x01\x02\x03\x04"
    assert seen_tts[0]["kwargs"]["allow_redirects"] is False
    assert seen_tts[0]["kwargs"]["stream"] is True
    assert seen_tts[0]["kwargs"]["proxies"] == {"http": None, "https": None, "all": None}


# --- TTS command safety and zero output after cancel ------------------------

def test_tts_command_safety_and_no_output_after_cancel():
    # MacOSSayBackend rejects flag injection, NUL/newline, and out-of-range rates.
    for bad_voice in ("", "  ", "-f", "Milena\n-o", "Milena\x00", 123):
        with pytest.raises(ValueError):
            MacOSSayBackend(voice=bad_voice)  # type: ignore[arg-type]
    for bad_rate in (True, 50, 700, "195"):
        with pytest.raises(ValueError):
            MacOSSayBackend(rate=bad_rate)  # type: ignore[arg-type]
    for bad_aiff in ("-f", "/tmp/a\x00.aiff", "/tmp/a\n.aiff", 123):
        with pytest.raises(ValueError):
            MacOSSayBackend(output_aiff=bad_aiff)  # type: ignore[arg-type]

    # Cancelled prepare returns None for both MacOSSayBackend and LocalHttpTTSBackend.
    ev = threading.Event()
    ev.set()
    assert MacOSSayBackend().prepare("текст", cancel_event=ev) is None

    sess = _QueueSession([_FakeResp(200, content=b"\x00\x01")])
    tts = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", session=sess)
    assert tts.prepare("текст", cancel_event=ev) is None
    assert sess.post_calls == []

    # LocalHttpTTSBackend rejects invalid model/voice/samplerate/timeout_s.
    with pytest.raises(ValueError):
        LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", model="bad\x00")
    with pytest.raises(ValueError):
        LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", voice="")
    with pytest.raises(ValueError):
        LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", samplerate=0)
    with pytest.raises(ValueError):
        LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", timeout_s=500.0)

    # SpeechOutput refuses pre-cancelled speak() before calling backend.prepare().
    called: list[str] = []
    backend = NullTTSBackend(prepare_hook=called.append)
    out = SpeechOutput(backend)
    out.sync_epoch(1)
    res = out.speak(1, "не должно звучать", cancel_event=ev)
    assert res.spoken is False
    assert res.interrupted is True
    assert called == []
    assert backend.spoken_texts == []


def test_local_http_pcm_limits_cancellation_and_russian_profile():
    model = "mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-bf16"
    event = threading.Event()
    for size in (0, 1, 122):
        resp = _FakeResp(200, content=b"\0" * size)
        client = LocalHttpTTSBackend(base_url="http://localhost", samplerate=1, session=_QueueSession([resp]))
        with pytest.raises(ValueError):
            client.synthesize_pcm("Один")
        assert resp.closed
    wav = _FakeResp(200, content=b"RIFFwav!")
    valid = _FakeResp(200, content=b"\1\2" * 60)
    session = _QueueSession([wav, valid])
    client = LocalHttpTTSBackend(
        base_url="http://localhost", model=model, voice="Vivian", samplerate=1, session=session,
    )
    with pytest.raises(ValueError):
        client.synthesize_pcm("Два")
    assert client.prepare("Три", cancel_event=event) == valid.content
    assert session.post_calls[-1]["kwargs"]["json"]["lang_code"] == "russian"
    assert session.post_calls[-1]["kwargs"]["json"]["temperature"] == 0.3
    assert session.post_calls[-1]["kwargs"]["stream"] is True
    assert valid.closed and wav.closed

    class CancelResponse(_FakeResp):
        def iter_content(self, chunk_size):
            event.set()
            yield b"\0\1"
            raise AssertionError("must stop reading on cancellation")

    response = CancelResponse()
    direct = CancelResponse()
    client = LocalHttpTTSBackend(base_url="http://localhost", session=_QueueSession([direct, response]))
    assert client.synthesize_pcm("Стоп", cancel_event=event) == b""
    assert event.is_set() and direct.close_count == 1
    event.clear()
    assert client.prepare("Стоп", cancel_event=event) is None
    assert response.closed


@pytest.mark.parametrize("exited_on_start", [True, False])
def test_say_nonzero_is_not_success_and_resets_playback(monkeypatch, exited_on_start):
    status = 2 if exited_on_start else None

    def wait(timeout=None):
        nonlocal status
        status = 2
        return status

    states = []
    proc = SimpleNamespace(stdin=None, poll=lambda: status, wait=wait)
    monkeypatch.setattr("charoite_voice.tts.subprocess.Popen", lambda *a, **k: proc)
    out = SpeechOutput(MacOSSayBackend())
    out.sync_epoch(1)
    with pytest.raises(RuntimeError, match="speech process"):
        out.speak(1, "Привет", on_speaking_change=states.append)
    assert states == ([] if exited_on_start else [True, False])
    assert not out.is_speaking
    assert out.last_interrupt_confirmed


def test_pcm_waits_for_device_to_drain_before_closing(monkeypatch):
    import sys
    from types import SimpleNamespace

    import numpy as np

    from charoite_voice.tts import _PCMPlaybackHandle

    class Stop(Exception):
        pass

    seen = []

    class Output:
        def __init__(self, **kwargs):
            self.callback = kwargs["callback"]
            self.finished = kwargs["finished_callback"]
            seen.append(self)

        def start(self):
            pass

        def abort(self, *, ignore_errors):
            assert not ignore_errors
            seen.append("abort")

        def close(self, *, ignore_errors):
            assert not ignore_errors
            seen.append("close")

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Output, CallbackStop=Stop))
    handle = _PCMPlaybackHandle(b"\x00\x40", 24000, started_ts=0)
    frame = np.zeros((4, 1), dtype=np.float32)
    with pytest.raises(Stop):
        seen[0].callback(frame, 4, None, None)
    assert frame[:, 0].tolist() == [0.5, 0.0, 0.0, 0.0]
    assert not handle.wait(timeout=0)
    seen[0].finished()
    assert handle.wait(timeout=0)
    assert seen[1:] == ["abort", "close"]


@pytest.mark.parametrize("end", ["drain", "stop", "error"])
def test_recording_excludes_prepared_neural_speech_until_device_is_closed(tmp_path, monkeypatch, end):
    import os
    import sys

    import file_locks
    from charoite_voice.engine import build_tts_backend

    if os.name != "posix":
        pytest.skip("macOS speaker ownership uses POSIX file descriptors")
    backend = build_tts_backend(
        VoiceConfig(tts_backend="local_http", tts_url="http://127.0.0.1:8880"), data_root=tmp_path,
    )
    logs = tmp_path / "logs"
    logs.mkdir()
    marker = logs / "voice-output.lock"
    marker.touch(mode=0o600)
    opened = []

    def assert_busy():
        with marker.open("rb") as check, pytest.raises(BlockingIOError):
            file_locks.flock(check.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)

    class Output:
        def __init__(self, **kwargs):
            assert_busy()
            self.finished = kwargs["finished_callback"]
            opened.append(self)

        def start(self):
            if end == "error":
                raise OSError("device unavailable")

        def abort(self, *, ignore_errors):
            assert not ignore_errors
            pass

        def close(self, *, ignore_errors):
            assert not ignore_errors
            assert_busy()
            opened.append("closed")

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Output))
    pcm = bytes(16)
    with marker.open("rb") as meeting:
        file_locks.flock(meeting.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
        with pytest.raises(BlockingIOError):
            backend.start_prepared(pcm)
        assert not opened
    if end == "error":
        with pytest.raises(OSError, match="device unavailable"):
            backend.start_prepared(pcm)
    else:
        handle = backend.start_prepared(pcm)
        assert_busy()
        if end == "stop":
            handle.stop_immediate()
        else:
            opened[0].finished()
            assert_busy()
        assert handle.wait(timeout=0)
    assert len(opened) == 2 and opened[1] == "closed"
    with marker.open("rb") as after:
        file_locks.flock(after.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
    assert marker.stat().st_size == 0


@pytest.mark.parametrize("kind", ["macos_say", "local_http"])
def test_daemon_still_recording_after_app_exit_rejects_late_reply(tmp_path, monkeypatch, kind):
    import os
    import sys

    import file_locks
    from charoite_voice.engine import build_tts_backend
    from charoite_voice.meeting import fail_closed_meeting_probe

    if os.name != "posix":
        pytest.skip("macOS playback uses POSIX file descriptors")
    logs = tmp_path / "logs"
    logs.mkdir()
    daemon = logs / "daemon.lock"
    daemon.touch()
    cfg = VoiceConfig(tts_backend=kind, tts_url="http://127.0.0.1:8880")
    backend = build_tts_backend(cfg, data_root=tmp_path)
    assert not fail_closed_meeting_probe(tmp_path)
    opened = []

    def forbidden(*args, **kwargs):
        opened.append(True)
        raise AssertionError("late playback")

    monkeypatch.setattr("charoite_voice.tts.subprocess.Popen", forbidden)
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=forbidden))
    # A meeting started after the first probe. The app's exclusive lock
    # disappeared in a crash, but the daemon still owns the microphone.
    with daemon.open("rb") as owner:
        file_locks.flock(owner.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
        with pytest.raises(BlockingIOError, match="recording daemon"):
            backend.start_prepared("Вопрос" if kind == "macos_say" else bytes(16))
        assert not opened
        with (logs / "voice-output.lock").open("rb") as other:
            file_locks.flock(other.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
    assert not fail_closed_meeting_probe(tmp_path)


@pytest.mark.parametrize("failed", [{"abort"}, {"close"}, {"abort", "close"}])
def test_only_confirmed_pcm_shutdown_releases_the_output_lock(tmp_path, monkeypatch, failed):
    import os
    import sys

    import file_locks
    from charoite_voice.tts import _PCMPlaybackHandle

    if os.name != "posix":
        pytest.skip("macOS playback uses POSIX file descriptors")
    attempts = []

    class Output:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

        def abort(self, ignore_errors=True):
            attempts.append(("abort", ignore_errors))
            if not ignore_errors and "abort" in failed:
                raise OSError("abort")

        def close(self, ignore_errors=True):
            attempts.append(("close", ignore_errors))
            if not ignore_errors and "close" in failed:
                raise OSError("close")

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Output))
    monkeypatch.setattr(_PCMPlaybackHandle, "_unconfirmed", None, raising=False)
    handle = _PCMPlaybackHandle(bytes(16), 24000, started_ts=0, data_root=tmp_path)
    handle.stop_immediate()
    try:
        assert attempts == [("abort", False), ("close", False)]
        assert handle.wait(timeout=0)
        with (tmp_path / "logs" / "voice-output.lock").open("rb") as check:
            if len(failed) == 2:
                assert _PCMPlaybackHandle._unconfirmed is handle
                with pytest.raises(BlockingIOError):
                    file_locks.flock(check.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
                with pytest.raises(RuntimeError, match="shutdown not confirmed"):
                    _PCMPlaybackHandle(bytes(16), 24000, started_ts=0, data_root=tmp_path)
            else:
                assert _PCMPlaybackHandle._unconfirmed is None
                file_locks.flock(check.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
    finally:
        # Release only this synthetic stand-in for worker exit.
        if _PCMPlaybackHandle._unconfirmed is handle:
            handle._lease.close()


def test_bad_terminal_frames_never_look_complete():
    for terminal in ({"done": "true"}, {"done": True, "done_reason": "length"}):
        response = _FakeResp(200, lines=[json.dumps(terminal).encode()])
        client = VoiceLLMClient(VoiceConfig(), session=_QueueSession([response]))
        with pytest.raises(RuntimeError, match="truncated"):
            list(client.stream_chat(tier="deep", messages=[], epoch=1))
        assert response.closed


def test_cancel_wakes_blocked_reader_even_when_close_slots_are_full():
    cfg = VoiceConfig()
    reading = threading.Event()
    woke = threading.Event()
    blocker = threading.Event()
    in_close = threading.Event()

    class Read(_FakeResp):
        def iter_lines(self):
            reading.set()
            assert woke.wait(timeout=3)
            yield b'{"done": true}'

        def shutdown(self):
            woke.set()

    class Busy(_FakeResp):
        def close(self):
            in_close.set()
            blocker.wait(timeout=3)

    response = Read()
    response.raw = response
    client = VoiceLLMClient(cfg, session=_QueueSession([response]), max_close_threads=1)
    worker = threading.Thread(target=lambda: list(client.stream_chat(tier="deep", messages=[], epoch=1)))
    try:
        assert client._schedule_close(Busy())
        assert in_close.wait(timeout=1)
        worker.start()
        assert reading.wait(timeout=2)
        client.cancel_all()
        worker.join(timeout=1)
        assert woke.is_set() and not worker.is_alive()
        assert response.close_count == 1
    finally:
        blocker.set()
        client.close()


def test_speaker_inherits_content_free_lock_until_exit(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys

    import file_locks
    from charoite_voice.engine import build_tts_backend

    if os.name != "posix":
        pytest.skip("macOS speaker ownership uses POSIX file descriptors")
    children = []
    popen = subprocess.Popen

    def speaker(_cmd, **options):
        # Hold the actual inherited descriptor until the synthetic child sees EOF.
        children.append(popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"], **options))
        return SimpleNamespace(stdin=None)

    monkeypatch.setattr("charoite_voice.tts.subprocess.Popen", speaker)
    backend = build_tts_backend(VoiceConfig(tts_backend="macos_say"), data_root=tmp_path)
    backend.start_prepared("Проверка")
    marker = tmp_path / "logs" / "voice-output.lock"
    try:
        assert marker.parent.stat().st_mode & 0o777 == 0o700
        assert marker.stat().st_size == 0 and marker.stat().st_mode & 0o777 == 0o600
        with marker.open("rb") as check, pytest.raises(BlockingIOError):
            file_locks.flock(check.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
    finally:
        children[0].stdin.close()
        assert children[0].wait(timeout=5) == 0
    with marker.open("rb") as check:
        file_locks.flock(check.fileno(), file_locks.LOCK_EX | file_locks.LOCK_NB)
        with pytest.raises(BlockingIOError):
            backend.start_prepared("Стоп")
        assert len(children) == 1


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "logs_link"])
def test_speaker_lock_never_follows_links(tmp_path, monkeypatch, kind):
    import os

    if os.name != "posix":
        pytest.skip("macOS speaker ownership uses POSIX file descriptors")
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "marker"
    original.write_text("unchanged", encoding="utf-8")
    logs = tmp_path / "logs"
    if kind == "logs_link":
        logs.symlink_to(outside, target_is_directory=True)
    else:
        logs.mkdir()
        path = logs / "voice-output.lock"
        (path.symlink_to if kind == "symlink" else path.hardlink_to)(original)
    monkeypatch.setattr("charoite_voice.tts.subprocess.Popen", lambda *a, **k: pytest.fail("unsafe launch"))
    with pytest.raises(OSError):
        MacOSSayBackend(data_root=tmp_path).start_prepared("Стоп")
    assert original.read_text(encoding="utf-8") == "unchanged"
    assert list(outside.iterdir()) == [original]


def test_local_http_tts_limits_stuck_inflight_across_cancels_and_recovers(monkeypatch):
    """Repeated cancels while an HTTP TTS stream is stuck must keep <=1 in-flight request,
    fall back to text without blocking playback/cancel, emit no stale audio, and recover."""
    from charoite_voice.engine import VoiceEngine

    stuck_entered = threading.Event()
    release_stuck = threading.Event()
    played_pcms: list[bytes] = []

    class _FakePlayback:
        _unconfirmed = None

        def __init__(self, pcm_bytes: bytes, samplerate: int, *, started_ts: float, data_root=None):
            _ = (samplerate, data_root)
            self.started_ts = started_ts
            self.stopped_confirmed = True
            played_pcms.append(pcm_bytes)

        def wait(self, timeout=None):
            _ = timeout
            return True

        def set_ducked(self, ducked: bool) -> None:
            _ = ducked

        def stop_immediate(self) -> None:
            self.stopped_confirmed = True

    monkeypatch.setattr("charoite_voice.tts._PCMPlaybackHandle", _FakePlayback)

    class _StuckResponse(_FakeResp):
        def iter_content(self, chunk_size: int = 16384):
            _ = chunk_size
            stuck_entered.set()
            release_stuck.wait(timeout=5.0)
            yield b"\x01\x02" * 64

    stuck_resp = _StuckResponse(200)
    fresh_pcm = b"\x03\x04" * 128
    fresh_resp = _FakeResp(200, content=fresh_pcm)

    class _CountingSession:
        def __init__(self):
            self._lock = threading.Lock()
            self.post_calls = 0
            self.inflight = 0
            self.max_inflight = 0

        def post(self, url, **kwargs):
            _ = (url, kwargs)
            with self._lock:
                self.post_calls += 1
                call_num = self.post_calls
                self.inflight += 1
                self.max_inflight = max(self.max_inflight, self.inflight)
            if call_num == 1:
                class _TrackedStuck(_FakeResp):
                    def __init__(self, inner, outer):
                        super().__init__(200)
                        self._inner = inner
                        self._outer = outer

                    def iter_content(self, chunk_size: int = 16384):
                        return self._inner.iter_content(chunk_size=chunk_size)

                    def close(self):
                        if not self.closed:
                            self.closed = True
                            self.close_count += 1
                            self._inner.close()
                            with self._outer._lock:
                                self._outer.inflight -= 1

                return _TrackedStuck(stuck_resp, self)
            if call_num == 2:
                with self._lock:
                    self.inflight -= 1
                raise requests.ConnectionError("local tts restarting")

            class _TrackedFresh(_FakeResp):
                def __init__(self, inner, outer):
                    super().__init__(200, content=inner.content)
                    self._inner = inner
                    self._outer = outer

                def close(self):
                    if not self.closed:
                        self.closed = True
                        self.close_count += 1
                        self._inner.close()
                        with self._outer._lock:
                            self._outer.inflight -= 1

            return _TrackedFresh(fresh_resp, self)

    class _ScriptedLLM:
        fast_model = "qwen3.5:4b"
        deep_model = "qwen4:35b-a3b"
        evicted_count = 0

        def __init__(self, replies: list[str]):
            self._replies = list(replies)
            self._idx = 0

        def cancel_all(self, *, wait_s: float = 0.0) -> None:
            _ = wait_s

        def cancel_tier(self, tier: str, *, wait_s: float = 0.0, **_kw) -> None:
            _ = (tier, wait_s)

        def close(self) -> None:
            pass

        def stream_chat(self, **_kw):
            text = self._replies[self._idx]
            self._idx += 1
            yield text

    sess = _CountingSession()
    backend = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", session=sess)
    llm = _ScriptedLLM([
        "Первый зависший ответ.",
        "Второй резервный текст.",
        "Третий резервный текст.",
        "Четвёртый текст при сбое.",
        "Свежий ответ работает.",
    ])
    engine = VoiceEngine(
        VoiceConfig(enabled=True, tts_backend="local_http"),
        llm_client=llm,
        tts_backend=backend,
        meeting_probe=lambda: False,
    )
    engine.start()
    try:
        # 1. Start turn 1 and cancel while iter_content is stuck.
        c1 = threading.Event()
        box1: dict = {}
        t1 = threading.Thread(
            target=lambda: box1.update(tel=engine.handle_utterance("Расскажи о море", cancel_event=c1))
        )
        t1.start()
        assert stuck_entered.wait(timeout=3.0)
        c1.set()
        engine._cancel_input()

        # Non-blocking guard refuses a second concurrent synthesize_pcm immediately with exact message.
        with pytest.raises(RuntimeError) as busy_exc:
            backend.synthesize_pcm("Параллельный запрос")
        assert str(busy_exc.value) == "local TTS busy"
        assert sess.post_calls == 1 and sess.max_inflight == 1

        # 2 & 3. Two more turns + cancels while turn 1 HTTP is still stuck fall back to text immediately
        #        without opening additional HTTP requests or blocking.
        tel2 = engine.handle_utterance("Расскажи о горах")
        assert tel2.intent == "chitchat"
        assert tel2.error == "tts_unavailable"
        assert "Второй резервный текст." in tel2.answer_text
        assert tel2.heard_text == ""
        engine._cancel_input()

        tel3 = engine.handle_utterance("Расскажи о звёздах")
        assert tel3.intent == "chitchat"
        assert tel3.error == "tts_unavailable"
        assert "Третий резервный текст." in tel3.answer_text
        assert tel3.heard_text == ""
        engine._cancel_input()

        assert sess.post_calls == 1 and sess.max_inflight == 1
        assert played_pcms == []

        # Release stuck HTTP response: cancelled turn 1 closes response, emits zero audio, frees guard.
        release_stuck.set()
        t1.join(timeout=5.0)
        assert not t1.is_alive()
        assert box1["tel"].interrupted is True
        assert stuck_resp.closed is True
        assert played_pcms == []

        # 4. Transport error in post() also releases the guard in finally -> fallback text, no wedge.
        tel4 = engine.handle_utterance("Расскажи о лесе")
        assert tel4.error == "tts_unavailable"
        assert "Четвёртый текст при сбое." in tel4.answer_text
        assert played_pcms == []

        # 5. Once released, a fresh response synthesizes and plays audio normally.
        tel5 = engine.handle_utterance("Расскажи о солнце")
        assert tel5.intent == "chitchat"
        assert tel5.error == "" and tel5.interrupted is False
        assert tel5.heard_text == "Свежий ответ работает."
        assert played_pcms == [fresh_pcm]
        assert fresh_resp.closed is True
        assert sess.post_calls == 3 and sess.max_inflight == 1
    finally:
        release_stuck.set()
        engine.close()


@pytest.mark.сеть_разрешена
def test_cancel_after_released_content_length_and_active_chunked_stream():
    """#1599: cancelling after urllib3 releases a Content-Length connection must not raise RuntimeError,
    while cancelling an active blocked chunked stream must still wake iter_lines via shutdown()."""
    import io
    import queue
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import requests

    import privacy
    from charoite_voice.engine import VoiceEngine

    chunked_started = threading.Event()
    chunked_release = threading.Event()
    state_lock = threading.Lock()
    mode_box = {"mode": "content_length"}

    def _reply_for_payload(raw_body: bytes) -> str:
        try:
            req = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            req = {}
        msgs = req.get("messages") if isinstance(req, dict) else None
        prompt = ""
        if isinstance(msgs, list) and msgs and isinstance(msgs[-1], dict):
            prompt = str(msgs[-1].get("content", ""))
        if "океан" in prompt:
            return "Ответ про океан."
        if "лес" in prompt:
            return "Ответ про лес."
        if "горы" in prompt:
            return "Ответ про горы."
        return "Ответ прямой."

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            body = json.dumps({"version": "0.40.21"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw_body = self.rfile.read(length) if length else b""
            with state_lock:
                mode = mode_box["mode"]
            if mode == "content_length":
                reply = _reply_for_payload(raw_body)
                body = (
                    json.dumps({"message": {"content": reply}, "done": False}).encode()
                    + b"\n"
                    + json.dumps({"message": {"content": ""}, "done": True, "done_reason": "stop"}).encode()
                    + b"\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                first = json.dumps({"message": {"content": "Поток начался."}, "done": False}).encode() + b"\n"
                self.wfile.write(f"{len(first):x}\r\n".encode() + first + b"\r\n")
                self.wfile.flush()
                chunked_started.set()
                chunked_release.wait(timeout=5.0)
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass

        def log_message(self, *args):
            pass

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    except OSError as exc:
        pytest.skip(f"loopback HTTP server unavailable: {exc}")
    srv.daemon_threads = True
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    session = requests.Session()
    cfg = VoiceConfig(enabled=True, ollama_url=base_url, fast_model="qwen3.5:4b", deep_model="qwen4:35b-a3b")

    try:
        # 1. Direct client test: Content-Length response is already released to the pool before cancel_tier().
        client = VoiceLLMClient(cfg, session=session)
        try:
            gen = client.stream_chat(tier="fast", messages=[{"role": "user", "content": "Привет"}], epoch=1)
            first_chunk = next(gen)
            assert first_chunk == "Ответ прямой."
            resp_released = session.post(
                f"{base_url}/api/chat",
                json={},
                stream=True,
                timeout=5.0,
                **privacy.proxies_for(base_url),
            )
            assert list(resp_released.iter_lines())
            # Confirm urllib3 actually raises RuntimeError on raw.shutdown() after pool release.
            with pytest.raises(RuntimeError):
                resp_released.raw.shutdown()
            assert client._schedule_close(resp_released) is True
            client.cancel_tier("fast", wait_s=0.5)
            assert list(gen) == []

            # 2. Active chunked stream: cancel_tier must still wake the blocked reader promptly (not wait 5s).
            with state_lock:
                mode_box["mode"] = "chunked"
            chunked_started.clear()
            chunked_release.clear()
            first_chunk_received = threading.Event()
            got_chunks: list[str] = []
            m_chunked = StreamMetrics(model=cfg.fast_model, tier="fast", epoch=2)
            err_box: list[BaseException] = []

            def _consume_chunked():
                try:
                    for ch in client.stream_chat(
                        tier="fast", messages=[{"role": "user", "content": "Поток"}], epoch=2, metrics_out=m_chunked,
                    ):
                        got_chunks.append(ch)
                        first_chunk_received.set()
                except BaseException as exc:  # noqa: BLE001
                    err_box.append(exc)

            th = threading.Thread(target=_consume_chunked)
            th.start()
            try:
                assert chunked_started.wait(timeout=3.0)
                assert first_chunk_received.wait(timeout=3.0)
                t0 = time.monotonic()
                client.cancel_tier("fast", wait_s=0.5)
                th.join(timeout=2.0)
                elapsed = time.monotonic() - t0
                assert not th.is_alive(), "cancel_tier did not wake blocked chunked reader"
                assert elapsed < 2.0
                assert err_box == []
                assert m_chunked.cancelled is True
                assert got_chunks == ["Поток начался."]
            finally:
                chunked_release.set()
                client.cancel_tier("fast", wait_s=0.5)
                th.join(timeout=2.0)
        finally:
            client.close()

        # 3. Full VoiceEngine NDJSON loop: cancel and meeting preemption during speech after
        #    Content-Length response completed; engine stays alive, drops stale replies, answers status and a new turn.
        with state_lock:
            mode_box["mode"] = "content_length"
        speaking_started = threading.Event()
        speech_stopped = threading.Event()
        hold_speech = threading.Event()
        meeting_flag = {"active": False}
        spoken_texts: list[str] = []

        class _BlockingHandle:
            def __init__(self, hold: bool) -> None:
                self._started_ts = time.monotonic()
                self._ev = threading.Event()
                self._hold = hold
                self._stopped = False

            @property
            def started_ts(self) -> float:
                return self._started_ts

            @property
            def stopped_confirmed(self) -> bool:
                return self._stopped

            def wait(self, timeout: float | None = None) -> bool:
                if not self._hold:
                    return True
                return self._ev.wait(timeout=5.0 if timeout is None else timeout)

            def set_ducked(self, ducked: bool) -> None:
                _ = ducked

            def stop_immediate(self) -> None:
                self._stopped = True
                self._ev.set()
                speech_stopped.set()

        class _BlockingTTS:
            name = "blocking-test"

            def prepare(self, text: str, *, cancel_event: threading.Event | None = None):
                _ = cancel_event
                return text

            def start_prepared(self, prepared, *, ducked: bool = False):
                _ = ducked
                spoken_texts.append(str(prepared))
                speaking_started.set()
                return _BlockingHandle(hold_speech.is_set())

        hold_speech.set()
        out_buf = io.StringIO()
        cmd_queue: queue.Queue[str | None] = queue.Queue()

        def _cmd_iter():
            while True:
                item = cmd_queue.get()
                if item is None:
                    return
                yield item

        eng_session = requests.Session()
        llm_eng = VoiceLLMClient(cfg, session=eng_session)
        engine = VoiceEngine(
            cfg,
            llm_client=llm_eng,
            tts_backend=_BlockingTTS(),
            meeting_probe=lambda: meeting_flag["active"],
        )
        loop_rc: list[int] = []
        loop_th = threading.Thread(
            target=lambda: loop_rc.append(engine.run_ndjson_stdio(_cmd_iter(), out_buf)),
        )
        loop_th.start()
        try:
            cmd_queue.put(json.dumps({"cmd": "utterance", "text": "Расскажи про океан"}) + "\n")
            assert speaking_started.wait(timeout=3.0)
            # Cancel while speech is active and Content-Length HTTP response is already released.
            cmd_queue.put(json.dumps({"cmd": "cancel", "cancel_id": "c-1599"}) + "\n")
            assert speech_stopped.wait(timeout=2.0)

            # Next turn with meeting preemption during speech.
            speaking_started.clear()
            speech_stopped.clear()
            cmd_queue.put(json.dumps({"cmd": "utterance", "text": "Расскажи про лес"}) + "\n")
            assert speaking_started.wait(timeout=3.0)
            meeting_flag["active"] = True
            assert speech_stopped.wait(timeout=2.0)
            meeting_flag["active"] = False

            # Status + fresh normal turn succeed cleanly without stale answers leaking.
            hold_speech.clear()
            cmd_queue.put(json.dumps({"cmd": "status"}) + "\n")
            cmd_queue.put(json.dumps({"cmd": "utterance", "text": "Расскажи про горы"}) + "\n")
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                raw_lines = [ln for ln in out_buf.getvalue().splitlines() if ln.strip()]
                if any(
                    json.loads(ln).get("type") == "turn_done"
                    and json.loads(ln).get("user_text") == "Расскажи про горы"
                    for ln in raw_lines
                ):
                    break
                time.sleep(0.05)
            cmd_queue.put(json.dumps({"cmd": "stop"}) + "\n")
            cmd_queue.put(None)
            loop_th.join(timeout=5.0)
            assert not loop_th.is_alive()
            assert loop_rc == [0]

            parsed = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
            assert not any(ev.get("type") == "error" and ev.get("error") == "RuntimeError" for ev in parsed)
            assert any(ev.get("type") == "cancelled" and ev.get("cancel_id") == "c-1599" for ev in parsed)
            assert any(ev.get("type") == "meeting_paused" for ev in parsed)
            assert any(ev.get("type") == "status" for ev in parsed)
            # Cancelled and meeting-preempted turns must never emit a completed non-interrupted turn_done.
            for stale_prompt in ("Расскажи про океан", "Расскажи про лес"):
                stale_done = [
                    ev for ev in parsed
                    if ev.get("type") == "turn_done" and ev.get("user_text") == stale_prompt
                ]
                assert not any(not ev.get("interrupted") and not ev.get("paused_for_meeting") for ev in stale_done)
            fresh_done = [
                ev for ev in parsed
                if ev.get("type") == "turn_done" and ev.get("user_text") == "Расскажи про горы"
            ]
            assert len(fresh_done) == 1
            assert fresh_done[0]["interrupted"] is False
            assert fresh_done[0]["paused_for_meeting"] is False
            assert fresh_done[0]["error"] == ""
            assert fresh_done[0]["answer_text"] == "Ответ про горы."
            assert "Ответ про горы." in spoken_texts
        finally:
            hold_speech.clear()
            cmd_queue.put(json.dumps({"cmd": "stop"}) + "\n")
            cmd_queue.put(None)
            engine.close()
            loop_th.join(timeout=5.0)
            llm_eng.close()
            eng_session.close()
    finally:
        chunked_release.set()
        session.close()
        srv.shutdown()
        srv.server_close()
