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
        inp_arr = feeds["input"]
        state_arr = feeds["state"]
        # Жёсткая сверка контракта Silero ONNX (1, ctx+win) и state (2, 1, 128)
        assert inp_arr.shape == (1, 64 + WIN), inp_arr.shape
        assert state_arr.shape == (2, 1, 128), state_arr.shape
        inp = inp_arr[0]
        # Берём саму новую часть фрейма (хвост после ctx_len=64)
        frame = inp[-WIN:]
        rms = float(np.sqrt(np.mean(frame ** 2)))
        prob = 0.9 if rms >= self.threshold_amp else 0.05
        return np.array([[prob]], dtype=np.float32), state_arr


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

    # 3) Явный live_gigaam_model: gigaam-v3-e2e-rnnt в конфиге уважается как есть,
    # а базовый gigaam-v3-e2e-rnnt из config.example.yaml обновляется до v4 int8 при Silero VAD
    obj3 = stt_mod.load_live_stt(
        {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt", "live_gigaam_model": "gigaam-v3-e2e-rnnt"}},
        allow_v4=True, factory=fake_factory,
    )
    assert obj3.model == "gigaam-v3-e2e-rnnt"
    obj3b = stt_mod.load_live_stt(
        {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}},
        allow_v4=True, factory=fake_factory,
    )
    assert (obj3b.model, obj3b.quant) == ("gigaam-v4-e2e-rnnt", "int8")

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


# ------------------------------------------------------------------ Регрессии выходного ревью №1234

def test_trim_echo_spans_never_bridges_middle_echo_and_splits_clean_sides():
    # Important #3: эхо посередине не должно склеивать левый и правый чистые отрезки в (10.0, 14.5)
    assert sg.trim_echo_spans(10.0, 14.5, [(10.4, 13.8)], tail_s=0.35, min_keep_s=0.6) == ()
    assert sg.trim_echo_span(10.0, 14.5, [(10.4, 13.8)], tail_s=0.35, min_keep_s=0.6) is None
    # Оба чистых края >= 0.6 с возвращаются двумя отдельными чистыми отрезками без эха посередине
    spans = sg.trim_echo_spans(10.0, 14.5, [(11.0, 12.0)], tail_s=0.35, min_keep_s=0.6)
    assert len(spans) == 2
    assert spans[0] == pytest.approx((10.0, 11.0), abs=1e-6)
    assert spans[1] == pytest.approx((12.35, 14.5), abs=1e-6)


def test_cutter_emits_closing_overlap_tail_after_max_cap_and_resets_from_cap_on_buf_jump():
    # Important #4: остановка речи через 0.05 с (< SILERO_MIN_FRAMES) после срезки по max_s
    # обязана выпустить закрывающий from_cap-слайс для 0.5 с придержанного хвоста
    cutter = sg.VadPhraseCutter(_silero_gate(), pause_s=0.40, max_s=3.0, min_s=0.6, pad_s=0.12, overlap_s=0.5)
    audio = np.concatenate([_silence(0.2), _tone(3.05), _silence(0.6)])
    step = cutter.process(audio, 0)
    assert len(step.slices) == 2
    assert step.slices[0].has_next_overlap is True and step.slices[0].from_cap is False
    assert step.slices[1].has_next_overlap is False and step.slices[1].from_cap is True
    assert step.slices[1].end > step.slices[0].end

    # Minor #1: скачок оси (BUF_CAP_S) сбрасывает незавершённую фразу с from_cap=True
    cutter2 = sg.VadPhraseCutter(_silero_gate(), pause_s=0.40, max_s=3.0, min_s=0.6, pad_s=0.12, overlap_s=0.5)
    part1 = np.concatenate([_silence(0.2), _tone(3.2)])
    s1 = cutter2.process(part1, 0)
    assert len(s1.slices) == 1 and s1.slices[0].has_next_overlap is True
    # Теперь cutter2 внутри фразы с _from_cap=True; прыгаем через 5 с сброса буфера
    jumped = len(part1) + 5 * SR
    part2 = np.concatenate([_silence(0.2), _tone(1.0), _silence(0.6)])
    s2 = cutter2.process(part2, jumped)
    assert len(s2.slices) == 1
    assert s2.slices[0].from_cap is False
    assert cutter2._g_origin_f == jumped // WIN


def test_audio_hub_vad_echo_drop_advances_seq_and_survives_25s_stall_and_middle_echo(monkeypatch):
    # Important #1: отброшенный эхом slice 1 (max_s) сдвигает chunk_no, чтобы slice 2 не был смежным с prev
    t_now = [100.0]
    monkeypatch.setattr(a.time, "monotonic", lambda: t_now[0])
    hub = _vad_hub(labels=("blackhole", "mic"), vad_max_chunk_seconds=3.0)
    bh_cap = types.SimpleNamespace(label="blackhole")
    mic_cap = types.SimpleNamespace(label="mic")

    # Реплика 0 владельца (без эха)
    t_now[0] = 102.0
    hub._consume(bh_cap, _silence(2.0))
    hub._consume(mic_cap, np.concatenate([_silence(0.2), _tone(1.0), _silence(0.8)]))
    p0 = [p for p in hub.pull_placed() if p.speaker == hub.SPEAKER["mic"]]
    assert len(p0) == 1 and p0[0].seq == ("mic", 0)

    # Затем 3.0 с эха в обоих каналах + 1.2 с ответа владельца без паузы (> max_s=3.0)
    t_now[0] = 107.0
    hub._consume(bh_cap, np.concatenate([_silence(0.2), _tone(3.0), _silence(1.8)]))
    hub._consume(mic_cap, np.concatenate([_silence(0.2), _tone(4.2), _silence(0.6)]))
    p1 = [p for p in hub.pull_placed() if p.speaker == hub.SPEAKER["mic"]]
    assert len(p1) == 1
    # Номер не должен быть ("mic", 1) — иначе Transcript.add срежет совпадающее начало новой реплики!
    assert p1[0].seq[1] >= p0[0].seq[1] + 2

    # Important #2: задержка stt_loop на 25 с (в пределах BUF_CAP_S=60) не роняет подавление эха
    hub2 = _vad_hub(labels=("blackhole", "mic"))
    t_now[0] = 200.0
    seg = np.concatenate([_silence(0.2), _tone(1.5), _silence(0.6)])
    hub2._consume(bh_cap, seg)
    hub2._consume(mic_cap, seg)
    t_now[0] = 225.0  # 25 с пауза до вызова pull_placed()
    batch_delayed = hub2.pull_placed()
    assert [p.speaker for p in batch_delayed] == [hub2.SPEAKER["blackhole"]]

    # Important #3 (end-to-end в AudioHub): эхо посередине фразы делит её на 2 чистых куска
    hub3 = _vad_hub(labels=("blackhole", "mic"), vad_max_chunk_seconds=6.0)
    t_now[0] = 300.0
    bh_mid = np.concatenate([_silence(1.2), _tone(1.0), _silence(3.0)])
    mic_long = np.concatenate([_silence(0.2), _tone(4.2), _silence(0.8)])
    hub3._consume(bh_cap, bh_mid)
    hub3._consume(mic_cap, mic_long)
    mic_parts = [p for p in hub3.pull_placed() if p.speaker == hub3.SPEAKER["mic"]]
    assert len(mic_parts) == 2
    assert mic_parts[0].has_next_overlap is False
    assert mic_parts[1].seq[1] - mic_parts[0].seq[1] >= 2


def test_audio_hub_vad_buffer_eviction_step_s_config_modes_and_check_content(monkeypatch):
    # Important #5 (mutation_critical src/audio.py) + Minor #3 (shed_chunk_s property)
    # 1) Буфер реально очищается после pull_placed() (backlog падает почти к 0) + step_s заполнен
    hub = _vad_hub(labels=("blackhole",), vad_max_chunk_seconds=4.0)
    cap = types.SimpleNamespace(label="blackhole")
    hub._consume(cap, np.concatenate([_silence(0.3), _tone(1.2), _silence(0.6)]))
    before_len = len(hub._bufs["blackhole"])
    placed = hub.pull_placed()
    assert len(placed) == 1
    assert placed[0].step_s is not None and placed[0].step_s == pytest.approx(len(placed[0].chunk) / SR, abs=0.05)
    assert len(hub._bufs["blackhole"]) < before_len // 3
    assert hub.health_snapshot()["backlog_seconds"] < 0.3

    # 2) chunk_mode="fixed" при наличии Silero-гейта остаётся fixed и отдаёт фиксированный step_s
    hub_fixed = _vad_hub(labels=("blackhole",), chunk_mode="fixed", vad_max_chunk_seconds=6.0)
    assert hub_fixed.chunk_mode == "fixed"
    assert hub_fixed.shed_chunk_s == hub_fixed.chunk_s == 3.0
    hub_fixed._consume(cap, _tone(3.2))
    p_fixed = hub_fixed.pull_placed()
    assert len(p_fixed) == 1
    assert p_fixed[0].step_s == pytest.approx(2.5, abs=1e-6)
    assert p_fixed[0].has_next_overlap is True

    # 3) vad_max_chunk_seconds < chunk_seconds → shed_chunk_s равен max(chunk_s, vad_max_s) == chunk_s
    hub_small_max = _vad_hub(labels=("blackhole",), chunk_seconds=4.0, vad_max_chunk_seconds=2.5)
    assert hub_small_max.chunk_mode == "vad"
    assert hub_small_max.shed_chunk_s == 4.0

    # 4) Рантайм-откат Silero обновляет shed_chunk_s обратно к chunk_s (Minor #3)
    boom_hub = _vad_hub(gate=_silero_gate(_EnergySilero(boom=RuntimeError("boom"))),
                        labels=("blackhole",), vad_max_chunk_seconds=6.0)
    assert boom_hub.shed_chunk_s == 6.0
    boom_hub._consume(cap, _tone(3.2))
    boom_hub.pull_placed()
    assert boom_hub.chunk_mode == "fixed"
    assert boom_hub.shed_chunk_s == boom_hub.chunk_s == 3.0

    # 5) _check_content суммирует переменный speech_s из кортежей (ts, speech_s) и чистит старые
    now = a.time.time()
    # 5a) 30 длинных VAD-фраз по 4.5 с = 135 с >= 120 с (при step=2.5 было бы 75 с < 120 с)
    hub_long = _vad_hub(labels=("blackhole", "mic"))
    hub_long._call = True
    hub_long._content_ts["blackhole"] = now - a.CONTENT_SILENT_S - 1.0
    hub_long._mic_speech.append((now - a.CONTENT_SILENT_S - 10.0, 50.0))  # просрочена, должна удалиться
    for i in range(30):
        hub_long._mic_speech.append((now - 10.0 - i, 4.5))
    hub_long._check_content(now, "blackhole")
    assert "blackhole" in hub_long._silent_open
    assert len(hub_long._mic_speech) == 30

    # 5b) 55 коротких VAD-фраз по 1.0 с = 55 с < 120 с (при step=2.5 было бы 137.5 с >= 120 с)
    hub_short = _vad_hub(labels=("blackhole", "mic"))
    hub_short._call = True
    hub_short._content_ts["blackhole"] = now - a.CONTENT_SILENT_S - 1.0
    for i in range(55):
        hub_short._mic_speech.append((now - 10.0 - i, 1.0))
    hub_short._check_content(now, "blackhole")
    assert "blackhole" not in hub_short._silent_open


def test_copilot_regressions_step_s_preserved_with_bh_history_and_foreign_candidate_blocked(monkeypatch):
    # 1) При непустой истории _bh_intervals непересечённый max_s-слайс mic обязан сохранить
    # урезанный перекрытием step_s (max_s - overlap_s), а не полную длительность
    t_now = [400.0]
    monkeypatch.setattr(a.time, "monotonic", lambda: t_now[0])
    hub = _vad_hub(labels=("blackhole", "mic"), vad_max_chunk_seconds=3.0)
    bh_cap = types.SimpleNamespace(label="blackhole")
    mic_cap = types.SimpleNamespace(label="mic")
    hub._consume(bh_cap, np.concatenate([_silence(0.2), _tone(1.0), _silence(0.8)]))
    hub._consume(mic_cap, _silence(2.0))
    hub.pull_placed()
    assert hub._bh_intervals  # история blackhole непуста

    t_now[0] = 410.0
    hub._consume(bh_cap, _silence(4.5))
    hub._consume(mic_cap, np.concatenate([_silence(0.2), _tone(3.8), _silence(0.5)]))
    mic_placed = [p for p in hub.pull_placed() if p.speaker == hub.SPEAKER["mic"]]
    assert len(mic_placed) == 2
    assert mic_placed[0].has_next_overlap is True
    assert mic_placed[0].step_s == pytest.approx(len(mic_placed[0].chunk) / SR - hub.overlap_s, abs=0.05)

    # 2) SegmentTracker.split не отдаёт фразу целиком известному голосу, если среди
    # записей есть отрицательный кандидат (новый чужой спикер)
    class _FakeSeg:
        def __init__(self, s, e):
            self.start, self.end = s, e

    class _FakeDiar:
        def __init__(self, segs):
            self._segs = segs

        def process(self, _chunk):
            return types.SimpleNamespace(sort_by_start_time=lambda: list(self._segs))

    emb0 = np.zeros(8, dtype=np.float32)
    emb0[0] = 1.0
    emb1 = np.zeros(8, dtype=np.float32)
    emb1[1] = 1.0
    call_idx = [0]

    def _embed(_seg):
        call_idx[0] += 1
        return emb0.copy() if call_idx[0] == 1 else emb1.copy()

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
    tracker._centroids = [emb0.copy()]
    tracker._counts = [5.0]
    tracker._mic_founded = set()
    tracker._last_by_channel = {}
    tracker._embed = _embed
    tracker._diar = _FakeDiar([_FakeSeg(0.1, 0.65), _FakeSeg(0.7, 1.55)])
    mixed = tracker.split(_tone(1.7), channel="blackhole", step_s=1.7, allow_defer=False)
    assert mixed != dl.SplitResult(None, 1)


def test_speech_gate_score_frames_cutter_and_trim_echo_exact_boundaries():
    # 1) chunk_settings: None-значение ключа даёт default, min_s == max_s допустимо
    assert sg.chunk_settings({"vad_pause_seconds": None})[1] == sg.DEFAULT_VAD_PAUSE_S
    assert sg.chunk_settings({"vad_min_chunk_seconds": 3.0, "vad_max_chunk_seconds": 3.0})[2:4] == (3.0, 3.0)

    # 2) score_frames: нет сессии / неверная частота / меньше 1 фрейма / чужой ctx / хвост new_ctx
    g_rms = sg.SpeechGate(vad_db=-55.0, sr=SR, backend="rms")
    assert g_rms.score_frames(_tone(0.1), state=np.zeros((2, 1, 128), np.float32), ctx=np.zeros(64, np.float32)) is None
    g_bad_sr = sg.SpeechGate(vad_db=-55.0, sr=44100, backend="silero", session=_EnergySilero())
    assert g_bad_sr.score_frames(_tone(0.1), state=np.zeros((2, 1, 128), np.float32), ctx=np.zeros(64, np.float32)) is None

    g = _silero_gate()
    st0 = np.zeros((2, 1, 128), dtype=np.float32)
    ctx0 = np.zeros(64, dtype=np.float32)
    short_res = g.score_frames(np.zeros(WIN - 1, dtype=np.float32), state=st0, ctx=ctx0)
    assert short_res is not None and len(short_res[0]) == 0
    # Неверная длина ctx (0 вместо 64) безопасно пересоздаётся нулями, а new_ctx равен хвосту кадра
    ramp = np.arange(WIN * 2, dtype=np.float32) / float(WIN * 2)
    res_bad_ctx = g.score_frames(ramp, state=st0, ctx=np.empty(0, dtype=np.float32))
    assert res_bad_ctx is not None and len(res_bad_ctx[0]) == 2
    assert np.allclose(res_bad_ctx[2], ramp[-64:])

    # 3) Дефолты VadPhraseCutter, граничные клампы + точные gate_ticks и начало с ненулевого buf_start
    c_def = sg.VadPhraseCutter(g)
    assert c_def._pause_frames == int(round(sg.DEFAULT_VAD_PAUSE_S / (WIN / SR)))
    assert c_def._min_samples == int(round(sg.DEFAULT_VAD_MIN_S * SR))
    assert c_def._overlap_samples == int(round(0.5 * SR))
    assert c_def._g_need_f == 94 and c_def._g_step_f == 78 and c_def._g_step_s == 2.5
    assert c_def._in_speech is False and c_def._from_cap is False
    c_clamped = sg.VadPhraseCutter(g, pause_s=0.001, max_s=4 * WIN / SR, overlap_s=4 * WIN / SR,
                                   gate_chunk_s=0.001, gate_overlap_s=0.0)
    assert c_clamped._pause_frames == 1 and c_clamped._overlap_samples == 3 * WIN
    assert c_clamped._g_need_f == 1 and c_clamped._g_step_f == 1

    # Проверка consume = cursor - pad_samples (> buf_start) как при n_frames > 0, так и при n_frames == 0
    c_con = sg.VadPhraseCutter(g, pad_s=0.16)
    s_con1 = c_con.process(_silence(10 * WIN / SR), 0)
    assert s_con1.consume_until == 10 * WIN - c_con._pad_samples
    s_con2 = c_con.process(np.zeros(10 * WIN + WIN // 2, dtype=np.float32), 0)
    assert s_con2.consume_until == 10 * WIN - c_con._pad_samples

    # Менее 1 фрейма вне речи и внутри речи: возвращает CutterStep (не None), точный active_span и consume
    step_tiny = c_def.process(np.zeros(WIN // 2, dtype=np.float32), 10 * WIN)
    assert step_tiny is not None and step_tiny.slices == () and step_tiny.active_span is None
    assert c_def._g_origin_f == 10
    # Внутри речи + 0 новых полных фреймов: active_span не None и consume == _sp_start
    step_sp = c_def.process(_tone(WIN * 6 / SR), 10 * WIN)
    assert step_sp.active_span is not None
    step_sub = c_def.process(np.zeros(WIN // 2, dtype=np.float32), 10 * WIN + WIN * 6)
    assert step_sub is not None and step_sub.active_span is not None

    # Точные тики gate_ticks на 94 и 172 фреймах (шаг 78 фреймов = 2.496 с) + порог min_frames
    c_ticks = sg.VadPhraseCutter(_silero_gate(min_frames=5))
    s_t1 = c_ticks.process(_tone(94 * WIN / SR), 0)
    assert s_t1.gate_ticks == ((0.0, 2.5),)
    s_t2 = c_ticks.process(_tone(78 * WIN / SR), 94 * WIN)
    assert s_t2.gate_ticks == ((78 * WIN / SR, 2.5),)
    # Ровно min_frames - 1 (4) хита в окне 94 фреймов → 0 тиков; 5 хитов → 1 тик
    c_min4 = sg.VadPhraseCutter(_silero_gate(min_frames=5))
    assert c_min4.process(np.concatenate([_tone(4 * WIN / SR), _silence(90 * WIN / SR)]), 0).gate_ticks == ()
    c_min5 = sg.VadPhraseCutter(_silero_gate(min_frames=5))
    assert len(c_min5.process(np.concatenate([_tone(5 * WIN / SR), _silence(89 * WIN / SR)]), 0).gate_ticks) == 1

    # 4) Точные границы prob == thr, hits == min_frames, sil == pause_frames, max_samples, min_samples
    class _FixedProbs:
        def __init__(self, probs):
            self._probs = list(probs)
            self._i = 0

        def run(self, _out, feeds):
            assert feeds["input"].shape == (1, 64 + WIN)
            assert feeds["state"].shape == (2, 1, 128)
            p = self._probs[self._i]
            self._i += 1
            return np.array([[p]], dtype=np.float32), feeds["state"]

    # Точное попадание prob == 0.5 (двоично точное для float32: 5 кадров речи + 1 кадр тишины)
    g_eq = _silero_gate(_FixedProbs([0.5] * 5 + [0.25]), threshold=0.5, min_frames=5)
    c_eq = sg.VadPhraseCutter(g_eq, pause_s=WIN / SR, max_s=10 * WIN / SR, min_s=5 * WIN / SR, pad_s=0.0, overlap_s=WIN / SR)
    s_eq = c_eq.process(np.zeros(6 * WIN, dtype=np.float32), 0)
    assert len(s_eq.slices) == 1 and s_eq.slices[0].start == 0 and s_eq.slices[0].end == 5 * WIN

    # Ненулевой buf_start + длина 5*WIN < min_s=6*WIN: отбрасывается (ловит Sub->Add в seg_end - sp_start)
    g_short = _silero_gate(_FixedProbs([0.5] * 5 + [0.25]), threshold=0.5, min_frames=5)
    c_short = sg.VadPhraseCutter(g_short, pause_s=WIN / SR, max_s=10 * WIN / SR, min_s=6 * WIN / SR, pad_s=0.0, overlap_s=WIN / SR)
    assert c_short.process(np.zeros(6 * WIN, dtype=np.float32), 10 * WIN).slices == ()

    # 4 кадра речи (< min_frames=5) не дают слайс даже при длине >= min_samples
    g_4 = _silero_gate(_FixedProbs([0.5] * 4 + [0.25]), threshold=0.5, min_frames=5)
    c_4 = sg.VadPhraseCutter(g_4, pause_s=WIN / SR, max_s=10 * WIN / SR, min_s=4 * WIN / SR, pad_s=0.0, overlap_s=WIN / SR)
    assert c_4.process(np.zeros(5 * WIN, dtype=np.float32), 0).slices == ()

    # Срез на max_samples при ровно hits == min_frames (5 из 6 кадров, пауза 2 кадра)
    g_cap_eq = _silero_gate(_FixedProbs([0.5, 0.25, 0.5, 0.5, 0.5, 0.5]), threshold=0.5, min_frames=5)
    c_cap_eq = sg.VadPhraseCutter(g_cap_eq, pause_s=2 * WIN / SR, max_s=6 * WIN / SR, min_s=5 * WIN / SR, pad_s=0.0, overlap_s=WIN / SR)
    assert len(c_cap_eq.process(np.zeros(6 * WIN, dtype=np.float32), 0).slices) == 1

    # Точный срез на f_end - sp_start == max_samples (6 кадров), проверка _hits == 5 (<= vs <) и _reset_speech._from_cap
    g_cap = _silero_gate(_FixedProbs([0.9] * 6 + [0.05]), threshold=0.30, min_frames=5)
    c_cap = sg.VadPhraseCutter(g_cap, pause_s=WIN / SR, max_s=6 * WIN / SR, min_s=5 * WIN / SR, pad_s=0.0, overlap_s=5 * WIN / SR)
    s_cap1 = c_cap.process(np.zeros(6 * WIN, dtype=np.float32), 0)
    assert len(s_cap1.slices) == 1 and s_cap1.slices[0].has_next_overlap is True
    assert c_cap._hits == 5  # кадр 0 с f_end == sp_start вытолкнут (<=, а не <)
    # Вызов с buf_start == cursor (без скачка оси!) сохраняет _from_cap=True, а после паузы _reset_speech ставит False
    s_cap2 = c_cap.process(np.zeros(WIN, dtype=np.float32), 6 * WIN)
    assert len(s_cap2.slices) == 1 and s_cap2.slices[0].from_cap is True
    assert c_cap._from_cap is False

    # 5) trim_echo_spans: точные двоичные границы empty, хвост эха (Add->Sub), min_keep_s
    assert sg.trim_echo_spans(10.0, 10.0, []) == ()
    assert sg.trim_echo_spans(10.0, 10.5, [], min_keep_s=0.5) == ((10.0, 10.5),)
    assert sg.trim_echo_spans(10.0, 10.25, [], min_keep_s=0.5) == ()
    # Хвост эха b + tail_s == 10.25 срезает голову (ловит Add->Sub на b + tail_s)
    assert sg.trim_echo_spans(10.0, 11.0, [(9.0, 10.0)], tail_s=0.25, min_keep_s=0.5) == ((10.25, 11.0),)
    # Соприкасающиеся и вложенные интервалы с точными границами 0.5 с
    assert sg.trim_echo_spans(10.0, 14.0, [(10.5, 11.0), (11.25, 12.0), (12.25, 13.25)], tail_s=0.25, min_keep_s=0.5) == (
        (10.0, 10.5), (13.5, 14.0),
    )


def test_audio_hub_vad_edge_invariants_active_span_ordering_and_bh_eviction(monkeypatch):
    # 1) Placed default has_next_overlap=True и _sample_to_mono точен на разных осях
    assert a.Placed("Собеседник", np.zeros(10, np.float32), 0, ("blackhole", 0)).has_next_overlap is True
    t_now = [500.0]
    monkeypatch.setattr(a.time, "monotonic", lambda: t_now[0])
    hub = _vad_hub(labels=("aux", "blackhole", "mic"), vad_max_chunk_seconds=4.0)
    assert hub._sample_to_mono(SR, (2 * SR, 100.0)) == pytest.approx(99.0)

    # 2) Незавершённая активная фраза blackhole (active_span без паузы!) гасит синхронный mic-слайс
    # и blackhole обрабатывается раньше даже при наличии канала "aux" < "blackhole"
    bh_cap = types.SimpleNamespace(label="blackhole")
    mic_cap = types.SimpleNamespace(label="mic")
    aux_cap = types.SimpleNamespace(label="aux")
    t_now[0] = 502.0
    hub._consume(aux_cap, _silence(2.0))
    hub._consume(bh_cap, np.concatenate([_silence(0.2), _tone(1.8)]))  # ещё говорит (нет паузы -> active_span)
    hub._consume(mic_cap, np.concatenate([_silence(0.2), _tone(1.2), _silence(0.6)]))
    batch = hub.pull_placed()
    assert not any(p.speaker == hub.SPEAKER["mic"] for p in batch)

    # 3) Второй и третий проходы pull_placed при cur_start > 16000: буфер режется ровно на
    # (consume_until - cur_start), оставляя pad_s (при Sub->Add cur_buf стирается в 0)
    t_now[0] = 505.0
    hub._consume(bh_cap, np.concatenate([_silence(0.6), _tone(1.0), _silence(0.6)]))
    assert hub._axis_time["blackhole"][0] == hub._appended["blackhole"]
    batch2 = hub.pull_placed()
    assert len(batch2) >= 1 and int(0.1 * SR) <= len(hub._bufs["blackhole"]) < int(0.4 * SR)
    cur_start_after_2 = hub._appended["blackhole"] - len(hub._bufs["blackhole"])
    assert cur_start_after_2 > SR  # строго ненулевой сдвиг буфера перед третьим проходом
    t_now[0] = 508.0
    hub._consume(bh_cap, np.concatenate([_silence(0.4), _tone(1.0), _silence(0.6)]))
    batch3 = hub.pull_placed()
    assert len(batch3) >= 1 and int(0.12 * SR) <= len(hub._bufs["blackhole"]) < int(0.4 * SR)

    # 4) Вытеснение _bh_intervals по границе BUF_CAP_S: интервал с end < cutoff уходит,
    # интервал с start < cutoff <= end остаётся
    hub._bh_intervals.clear()
    t_now[0] = 600.0
    cutoff = 600.0 - float(hub.BUF_CAP_S)
    hub._bh_intervals.append((cutoff - 5.0, cutoff - 0.1))  # полностью старый -> удалится
    hub._bh_intervals.append((cutoff - 2.0, cutoff))        # end == cutoff -> остаётся!
    hub.pull_placed()
    assert list(hub._bh_intervals) == [(cutoff - 2.0, cutoff)]

    # 5) Обрезка головы на max_s-слайсе mic сохраняет (span_dur - overlap_s) < (max_s - overlap_s),
    # а обрезка хвоста на max_s-слайсе даёт has_next_overlap=False и полную span_dur
    hub_h = _vad_hub(labels=("blackhole", "mic"), vad_max_chunk_seconds=3.0)
    t_now[0] = 700.0
    hub_h._consume(bh_cap, np.concatenate([_silence(0.2), _tone(0.8), _silence(3.5)]))
    hub_h._consume(mic_cap, np.concatenate([_silence(0.2), _tone(3.7), _silence(0.6)]))
    mic_out = [p for p in hub_h.pull_placed() if p.speaker == hub_h.SPEAKER["mic"]]
    assert len(mic_out) == 2
    assert mic_out[0].has_next_overlap is True
    assert mic_out[0].step_s == pytest.approx(len(mic_out[0].chunk) / SR - hub_h.overlap_s, abs=0.05)
    assert mic_out[0].step_s < hub_h.vad_max_s - hub_h.overlap_s - 0.5

    # Обрезка хвоста max_s-слайса (эхо в конце [2.2..3.1] с): has_next_overlap=False, step_s == span_dur
    hub_t = _vad_hub(labels=("blackhole", "mic"), vad_max_chunk_seconds=3.0)
    t_now[0] = 800.0
    hub_t._consume(bh_cap, np.concatenate([_silence(2.2), _tone(1.0), _silence(2.3)]))
    hub_t._consume(mic_cap, np.concatenate([_silence(0.2), _tone(4.5), _silence(0.8)]))
    mic_t = [p for p in hub_t.pull_placed() if p.speaker == hub_t.SPEAKER["mic"]]
    assert len(mic_t) == 2
    assert mic_t[0].has_next_overlap is False
    assert len(mic_t[0].chunk) < int(2.3 * SR)  # хвост реально обрезан (ловит Sub->Add на u1 - t0)
    assert mic_t[0].step_s == pytest.approx(len(mic_t[0].chunk) / SR, abs=0.05)
    # Второй кусок (from_cap=True) получил обрезку головы эхом -> seq с разрывом >= 2 (не смежный!)
    assert mic_t[1].seq[1] - mic_t[0].seq[1] >= 2

    # 6) Канал только mic (без blackhole) и пустой слайс (r1 == r0) не выпускают пустой Placed
    hub_only_mic = _vad_hub(labels=("mic",))
    hub_only_mic._consume(mic_cap, np.concatenate([_silence(0.2), _tone(1.0), _silence(0.6)]))
    assert len(hub_only_mic.pull_placed()) == 1
    hub_empty = _vad_hub(labels=("blackhole",))
    hub_empty._consume(bh_cap, _silence(0.2))
    hub_empty._cutters["blackhole"] = types.SimpleNamespace(
        process=lambda _b, bs: sg.CutterStep(
            (sg.PhraseSlice(start=bs, end=bs, from_cap=False, has_next_overlap=False, speech_s=0.0),),
            bs, None, (),
        )
    )
    assert hub_empty.pull_placed() == []
