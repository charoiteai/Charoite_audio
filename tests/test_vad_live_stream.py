"""Поведенческие тесты потоковой VAD-нарезки фраз, интервального эходава и живого GigaAM-v4 (№1234)."""
from __future__ import annotations

import pathlib
import sys
import types

import numpy as np
import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import audio as a  # noqa: E402
import diarize_live as dl  # noqa: E402
import owner_voice as ov  # noqa: E402
import speech_gate as sg  # noqa: E402
import stt as stt_mod  # noqa: E402
import stt_runtime  # noqa: E402
import transcript as tr_mod  # noqa: E402

SR = 16000
WIN = 512


class _EnergySilero:
    """Детерминированная ORT-сессия Silero для тестов: выдаёт prob=0.9, если RMS фрейма > 0.05."""

    def __init__(self, *, threshold_amp: float = 0.05, boom: Exception | None = None):
        self.threshold_amp = threshold_amp
        self.boom = boom
        self.calls = 0

    def run(self, _outputs, feeds):
        if self.boom is not None:
            raise self.boom
        self.calls += 1
        inp = feeds["input"][0]
        # Берём саму новую часть фрейма (хвост после ctx_len=64)
        frame = inp[-WIN:]
        rms = float(np.sqrt(np.mean(frame ** 2)))
        prob = 0.9 if rms >= self.threshold_amp else 0.05
        return np.array([[prob]], dtype=np.float32), feeds["state"]


def _silero_gate(sess=None, *, threshold: float = 0.30, min_frames: int = 5) -> sg.SpeechGate:
    return sg.SpeechGate(
        vad_db=-55.0,
        sr=SR,
        backend="silero",
        threshold=threshold,
        min_frames=min_frames,
        session=sess if sess is not None else _EnergySilero(),
    )


def _tone(seconds: float, amp: float = 0.25, *, offset: float = 0.0) -> np.ndarray:
    n = int(round(seconds * SR))
    t = np.arange(n, dtype=np.float32) / SR + offset
    return (np.sin(2.0 * np.pi * 220.0 * t) * amp).astype(np.float32)


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(round(seconds * SR)), dtype=np.float32)


def _vad_hub(gate: sg.SpeechGate | None = None, *, labels=("blackhole", "mic"), **audio_extra) -> a.AudioHub:
    audio_cfg = {
        "samplerate": SR,
        "chunk_seconds": 3.0,
        "overlap_seconds": 0.5,
        "vad_energy_db": -55.0,
        "vad_backend": "silero",
        "chunk_mode": "auto",
        "vad_pause_seconds": 0.40,
        "vad_max_chunk_seconds": 6.0,
        "vad_min_chunk_seconds": 0.60,
        "vad_pad_seconds": 0.16,
        "record": False,
        "device": "auto",
    }
    audio_cfg.update(audio_extra)
    cfg = {
        "audio": audio_cfg,
        "log": {"recordings_dir": "recordings"},
        "sufler": {"user_name": "Владелец"},
    }
    hub = a.AudioHub(cfg, captures=[], gate=gate if gate is not None else _silero_gate())
    hub._register_captures([types.SimpleNamespace(label=lb) for lb in labels])
    return hub


# ------------------------------------------------------------------ chunk_settings & VadPhraseCutter

def test_chunk_settings_validates_modes_and_bounds():
    assert sg.chunk_settings({}) == ("auto", 0.40, 6.0, 0.60, 0.16)
    assert sg.chunk_settings({"chunk_mode": "VAD", "vad_pad_seconds": 0}) == ("vad", 0.40, 6.0, 0.60, 0.0)
    with pytest.raises(ValueError, match="chunk_mode"):
        sg.chunk_settings({"chunk_mode": "stream"})
    with pytest.raises(ValueError, match="vad_pause_seconds"):
        sg.chunk_settings({"vad_pause_seconds": 0})
    with pytest.raises(ValueError, match="vad_pause_seconds"):
        sg.chunk_settings({"vad_pause_seconds": True})
    with pytest.raises(ValueError, match="vad_min_chunk_seconds"):
        sg.chunk_settings({"vad_min_chunk_seconds": 7.0, "vad_max_chunk_seconds": 6.0})


def test_cutter_emits_phrase_on_pause_trims_right_pad_and_drops_short_click():
    gate = _silero_gate()
    cutter = sg.VadPhraseCutter(gate, pause_s=0.40, max_s=6.0, min_s=0.60, pad_s=0.16, overlap_s=0.5)
    # 1) Короткий щелчок 2 фрейма (64 мс < SILERO_MIN_FRAMES=5) + 0.5 с тишины → не должен пройти
    click = np.concatenate([_silence(0.5), _tone(0.064), _silence(0.6)])
    step1 = cutter.process(click, 0)
    assert step1.slices == ()
    assert step1.consume_until > int(0.8 * SR)  # тишина сброшена, буфер не копит мусор

    # 2) Нормальная фраза 1.2 с + пауза 0.6 с → 1 фраза, правый край по pad (0.16 с), не по pause (0.40 с)
    buf = np.concatenate([_silence(0.5), _tone(1.2), _silence(0.6)])
    cutter2 = sg.VadPhraseCutter(gate, pause_s=0.40, max_s=6.0, min_s=0.60, pad_s=0.16, overlap_s=0.5)
    step2 = cutter2.process(buf, 0)
    assert len(step2.slices) == 1
    sl = step2.slices[0]
    assert sl.from_cap is False and sl.has_next_overlap is False
    dur_s = (sl.end - sl.start) / SR
    # 1.2 с речи + до 0.32 с падов с двух сторон (~1.52 с), строго меньше 1.2 + 0.16 + 0.40 = 1.76 с
    assert 1.35 <= dur_s <= 1.60
    assert sl.speech_s == pytest.approx(dur_s, abs=1e-4)


def test_cutter_splits_long_monologue_at_max_with_overlap_and_marks_from_cap():
    gate = _silero_gate()
    cutter = sg.VadPhraseCutter(gate, pause_s=0.40, max_s=3.0, min_s=0.60, pad_s=0.16, overlap_s=0.5)
    stream = np.concatenate([_silence(0.32), _tone(4.5), _silence(0.6)])
    step = cutter.process(stream, 0)
    assert len(step.slices) == 2
    first, second = step.slices
    assert first.from_cap is False and first.has_next_overlap is True
    assert second.from_cap is True and second.has_next_overlap is False
    # Перекрытие ровно overlap_s = 0.5 с
    assert first.end - second.start == int(0.5 * SR)
    assert first.speech_s == pytest.approx((first.end - first.start - int(0.5 * SR)) / SR, abs=1e-4)


def test_cutter_recovers_axis_after_buffer_cap_drop():
    gate = _silero_gate()
    cutter = sg.VadPhraseCutter(gate, pause_s=0.40, max_s=6.0, min_s=0.60, pad_s=0.16)
    s1 = cutter.process(_silence(1.0), 0)
    assert s1.slices == ()
    # Буфер прыгнул вперёд на 10 секунд (как при BUF_CAP_S)
    jumped_start = 10 * SR
    buf = np.concatenate([_silence(0.3), _tone(1.0), _silence(0.6)])
    s2 = cutter.process(buf, jumped_start)
    assert len(s2.slices) == 1
    sl = s2.slices[0]
    assert sl.start >= jumped_start and sl.end <= jumped_start + len(buf)


# ------------------------------------------------------------------ trim_echo_span

def test_trim_echo_span_handles_full_echo_before_after_and_head_trim():
    # 1) Полное эхо (накрыто blackhole + tail 0.35 с) → None
    assert sg.trim_echo_span(10.1, 11.4, [(10.0, 11.2)], tail_s=0.35, min_keep_s=0.6) is None
    # 2) Владелец сказал ДО начала blackhole → сохраняется целиком
    assert sg.trim_echo_span(10.0, 11.8, [(11.9, 13.0)], tail_s=0.35, min_keep_s=0.6) == (10.0, 11.8)
    # 3) Владелец ответил сразу ПОСЛЕ хвоста эха (без 3-секундного мьюта!) → сохраняется целиком
    assert sg.trim_echo_span(12.0, 13.2, [(10.0, 11.5)], tail_s=0.35, min_keep_s=0.6) == (12.0, 13.2)
    # 4) Эхо склеилось в голове с ответом владельца в хвосте → обрезает эхо, оставляет хвост
    kept = sg.trim_echo_span(10.0, 13.0, [(10.0, 11.0)], tail_s=0.35, min_keep_s=0.6)
    assert kept == pytest.approx((11.35, 13.0), abs=1e-6)
    # 5) Непокрытый остаток короче min_keep_s → None
    assert sg.trim_echo_span(10.0, 11.7, [(10.0, 11.0)], tail_s=0.35, min_keep_s=0.6) is None


# ------------------------------------------------------------------ AudioHub VAD mode (mutation_critical)

def test_audio_hub_vad_mode_axis_seq_gap_and_shed_chunk_s():
    hub = _vad_hub(labels=("blackhole",), vad_max_chunk_seconds=4.0)
    assert hub.chunk_mode == "vad"
    assert hub.shed_chunk_s == 4.0

    # Две независимые фразы через паузу (1.0 с + пауза 0.6 с + 1.0 с + пауза 0.6 с)
    stream = np.concatenate([_silence(0.4), _tone(1.0, offset=0.1), _silence(0.6),
                             _tone(1.0, offset=2.0), _silence(0.6)])
    cap = types.SimpleNamespace(label="blackhole")
    hub._consume(cap, stream)
    placed = hub.pull_placed()
    assert len(placed) == 2
    p1, p2 = placed
    # Строгий инвариант оси сэмплов: срез равен исходному потоку в p.start
    for p in placed:
        assert np.array_equal(p.chunk, stream[p.start:p.start + len(p.chunk)])
        assert p.has_next_overlap is False
    # Между двумя паузовыми фразами seq НЕ соседний → Transcript._cut_overlap не ест повтор
    assert p2.seq[1] - p1.seq[1] >= 2
    # Совместимые тики гейта для note_gate собраны и очищаются drain_gate_ticks()
    ticks = hub.drain_gate_ticks()
    assert len(ticks) >= 1
    assert hub.drain_gate_ticks() == []


def test_audio_hub_vad_mode_keeps_adjacent_seq_across_max_cap_split():
    hub = _vad_hub(labels=("blackhole",), vad_max_chunk_seconds=3.0)
    stream = np.concatenate([_silence(0.32), _tone(4.5), _silence(0.6)])
    cap = types.SimpleNamespace(label="blackhole")
    hub._consume(cap, stream)
    placed = hub.pull_placed()
    assert len(placed) == 2
    p1, p2 = placed
    assert p1.has_next_overlap is True and p2.has_next_overlap is False
    # Продолжение после max_s — строго соседний seq (n и n+1), чтобы Transcript срезал 0.5 с шва
    assert p2.seq == ("blackhole", p1.seq[1] + 1)
    assert np.array_equal(p1.chunk, stream[p1.start:p1.start + len(p1.chunk)])
    assert np.array_equal(p2.chunk, stream[p2.start:p2.start + len(p2.chunk)])


def test_audio_hub_vad_interval_echo_suppression_and_owner_reply_preservation(monkeypatch):
    t_now = [100.0]
    monkeypatch.setattr(a.time, "monotonic", lambda: t_now[0])
    hub = _vad_hub(labels=("blackhole", "mic"))
    bh_cap = types.SimpleNamespace(label="blackhole")
    mic_cap = types.SimpleNamespace(label="mic")

    # 1) Одновременное эхо в mic во время речи blackhole → mic отброшен
    bh_seg = np.concatenate([_silence(0.32), _tone(1.2), _silence(0.6)])
    mic_seg = np.concatenate([_silence(0.32), _tone(1.2), _silence(0.6)])
    t_now[0] = 102.12
    hub._consume(bh_cap, bh_seg)
    hub._consume(mic_cap, mic_seg)
    batch1 = hub.pull_placed()
    assert [p.speaker for p in batch1] == [hub.SPEAKER["blackhole"]]

    # 2) Владелец отвечает через 0.5 с после замолкания blackhole (НЕ ждём 3 с мьюта!) → mic проходит
    t_now[0] = 105.0
    hub._consume(bh_cap, _silence(2.88))
    mic_reply = np.concatenate([_silence(0.9), _tone(1.2), _silence(0.78)])
    hub._consume(mic_cap, mic_reply)
    batch2 = hub.pull_placed()
    assert [p.speaker for p in batch2] == [hub.SPEAKER["mic"]]
    # В _mic_speech записаны кортежи (ts, speech_s)
    assert hub._mic_speech and isinstance(hub._mic_speech[-1], tuple) and hub._mic_speech[-1][1] > 0.5


def test_audio_hub_vad_trims_echo_head_when_owner_speaks_immediately_after(monkeypatch):
    t_now = [200.0]
    monkeypatch.setattr(a.time, "monotonic", lambda: t_now[0])
    hub = _vad_hub(labels=("blackhole", "mic"))
    bh_cap = types.SimpleNamespace(label="blackhole")
    mic_cap = types.SimpleNamespace(label="mic")

    # blackhole говорит 1.0 с (t=196.32..197.48), затем тишина 2.52 с;
    # mic непрерывно 3.0 с (эхо 1.0 с + ответ владельца 2.0 с) + пауза 0.6 с.
    bh_audio = np.concatenate([_silence(0.32), _tone(1.0), _silence(2.68)])
    mic_audio = np.concatenate([_silence(0.32), _tone(3.0), _silence(0.68)])
    t_now[0] = 200.0
    hub._consume(bh_cap, bh_audio)
    hub._consume(mic_cap, mic_audio)
    batch = hub.pull_placed()
    speakers = {p.speaker: p for p in batch}
    assert hub.SPEAKER["blackhole"] in speakers
    assert hub.SPEAKER["mic"] in speakers
    mic_p = speakers[hub.SPEAKER["mic"]]
    # Голова с эхом обрезана: осталось ~1.5–2.2 с чистого хвоста ответа владельца, ось точна
    assert len(mic_p.chunk) < len(mic_audio) - int(1.0 * SR)
    assert np.array_equal(mic_p.chunk, mic_audio[mic_p.start:mic_p.start + len(mic_p.chunk)])


def test_audio_hub_vad_falls_back_to_fixed_on_runtime_silero_error():
    sess = _EnergySilero(boom=RuntimeError("ort boom"))
    hub = _vad_hub(gate=_silero_gate(sess), labels=("blackhole",))
    assert hub.chunk_mode == "vad"
    cap = types.SimpleNamespace(label="blackhole")
    hub._consume(cap, _tone(3.2))
    placed = hub.pull_placed()
    assert hub.chunk_mode == "fixed"
    assert hub._gate.backend == "rms"
    assert len(placed) == 1 and len(placed[0].chunk) == int(3.0 * SR)


# ------------------------------------------------------------------ diarize_live, owner_voice, stt

def test_plan_pieces_and_segment_tracker_keep_short_single_speaker_vad_phrase():
    # 1) allow_defer=False не придерживает сегмент даже в edge_eps у правого края
    wins, deferred, kept = dl.plan_pieces([(0.0, 0.99, 0)], int(1.0 * SR), SR,
                                          min_stt=0.5, step_s=1.0, allow_defer=False)
    assert deferred is False and len(wins) == 1 and len(kept) == 1

    # 2) Critical #2: короткая односпикерная VAD-фраза (0.8 с, сырая речь 0.55 с < min_stt=1.0)
    # уже обученного голоса не должна теряться при allow_defer=False
    class _FakeSeg:
        def __init__(self, s, e):
            self.start, self.end = s, e

    class _FakeDiar:
        def __init__(self, segs):
            self._segs = segs

        def process(self, _chunk):
            return types.SimpleNamespace(sort_by_start_time=lambda: list(self._segs))

    emb = np.zeros(8, dtype=np.float32)
    emb[0] = 1.0
    tracker = dl.SegmentTracker.__new__(dl.SegmentTracker)
    tracker.sr = SR
    tracker.threshold = 0.62
    tracker.min_segment = 0.4
    tracker.min_new = 0.8
    tracker.min_stt = 1.0
    tracker.new_glue = 0.72
    tracker.max_voices = 8
    tracker.step_s = 2.5
    tracker.mic_channel = "mic"
    tracker._centroids = [emb.copy()]
    tracker._counts = [5.0]
    tracker._mic_founded = set()
    tracker._last_by_channel = {}
    tracker._embed = lambda _seg: emb.copy()
    tracker._diar = _FakeDiar([_FakeSeg(0.16, 0.71)])  # 0.55 с < min_stt=1.0

    short_chunk = _tone(0.87)
    # В обычном чанковом режиме (allow_defer=True) прежняя политика сохранена
    assert tracker.split(short_chunk, channel="blackhole", allow_defer=True) == dl.SplitResult([], None)
    # В VAD-фразе (allow_defer=False) короткая реплика известного голоса 1 сохраняется целиком!
    res = tracker.split(short_chunk, channel="blackhole", step_s=0.87, allow_defer=False)
    assert res == dl.SplitResult(None, 1)

    # guarded_split пробрасывает step_s и allow_defer
    res2, failed = stt_runtime.guarded_split(tracker, short_chunk, "blackhole", step_s=0.87, allow_defer=False)
    assert failed is False and res2 == dl.SplitResult(None, 1)


def test_owner_voice_note_gate_sums_variable_step_seconds_accurately():
    heard = ov.Heard()
    # 5 длинных фраз по 5.5 с (27.5 с) + 1 короткая 1.0 с = 28.5 с < 30 с
    for i in range(5):
        heard.note_gate(i * 10.0, 5.5, is_mic=False)
    heard.note_gate(55.0, 1.0, is_mic=False)
    assert heard.call is False
    # Ещё 2.0 с → 30.5 с >= 30 с → звонок подтверждён
    heard.note_gate(60.0, 2.0, is_mic=False)
    assert heard.call is True


def test_load_live_stt_uses_v4_with_silero_and_falls_back_without_silero_or_cache():
    seen: list[tuple[str | None, str | None]] = []
    logs: list[str] = []

    def fake_factory(cfg):
        s = cfg["stt"]
        seen.append((s.get("gigaam_model"), s.get("gigaam_quantization")))
        return types.SimpleNamespace(model=s.get("gigaam_model"), quant=s.get("gigaam_quantization"))

    # 1) Без явного gigaam_model + Silero → v4 int8
    obj = stt_mod.load_live_stt({"stt": {"backend": "gigaam"}}, allow_v4=True, factory=fake_factory, log=logs.append)
    assert (obj.model, obj.quant) == ("gigaam-v4-e2e-rnnt", "int8")

    # 2) Явный v4, но allow_v4=False (нет Silero, RMS) → откат на v3 fp32 с логом
    obj2 = stt_mod.load_live_stt(
        {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v4-e2e-rnnt", "gigaam_quantization": "int8"}},
        allow_v4=False, factory=fake_factory, log=logs.append,
    )
    assert (obj2.model, obj2.quant) == ("gigaam-v3-e2e-rnnt", None)
    assert any("без Silero VAD" in m for m in logs)

    # 3) Явный gigaam-v3-e2e-rnnt в конфиге пользователя уважается как есть
    obj3 = stt_mod.load_live_stt(
        {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}},
        allow_v4=True, factory=fake_factory,
    )
    assert obj3.model == "gigaam-v3-e2e-rnnt"

    # 4) Офлайн-ошибка загрузки v4 → безопасный откат на v3 fp32
    def flaky_factory(cfg):
        if cfg["stt"].get("gigaam_model") == "gigaam-v4-e2e-rnnt":
            raise OSError("offline cache empty")
        return fake_factory(cfg)

    obj4 = stt_mod.load_live_stt(
        {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v4-e2e-rnnt", "gigaam_quantization": "int8"}},
        allow_v4=True, factory=flaky_factory, log=logs.append,
    )
    assert (obj4.model, obj4.quant) == ("gigaam-v3-e2e-rnnt", None)

    # 5) Не-gigaam бэкенд не трогается
    obj5 = stt_mod.load_live_stt({"stt": {"backend": "whisper"}}, allow_v4=False, factory=lambda c: c["stt"]["backend"])
    assert obj5 == "whisper"


def test_transcript_adjacent_overlap_skipped_after_pause_and_kept_after_cap(tmp_path):
    # Проверка интеграции seq-контракта между AudioHub VAD и Transcript.add
    tr = tr_mod.Transcript(tmp_path)
    # 1) Соседние чанки после max_s (seq 0 и 1) — повтор на стыке срезается
    assert tr.add("привет коллеги обсудим релиз завтра", speaker="Собеседник", seq=("blackhole", 0))
    added_cap = tr.add("обсудим релиз завтра утром", speaker="Собеседник", seq=("blackhole", 1))
    assert added_cap == "утром"
    # 2) Новая фраза через паузу (пропуск seq → 3) — совпадение начала НЕ режется как шов
    added_pause = tr.add("утром мы согласовали план", speaker="Собеседник", seq=("blackhole", 3))
    assert added_pause == "утром мы согласовали план"
