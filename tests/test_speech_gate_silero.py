"""Тесты Silero VAD v6.3 ONNX в `speech_gate`, проводки `AudioHub`/`rebuild_transcript` и `get_models --vad` (№1141)."""
from __future__ import annotations

import ast
import pathlib
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import audio  # noqa: E402
import charoite_paths  # noqa: E402
import get_models  # noqa: E402
import rebuild_transcript  # noqa: E402
import speech_gate  # noqa: E402


class _FakeSession:
    """Фейковая ORT-сессия Silero VAD: проверяет формы, амплитуды, потокобезопасность и ранний выход."""

    def __init__(self, prob: float | list[float] = 0.9, *, boom: Exception | None = None,
                 delay_s: float = 0.0):
        self.prob = prob
        self.boom = boom
        self.delay_s = delay_s
        self.calls: list[tuple[tuple[int, ...], int, float]] = []
        self._in_run = False
        self.concurrent_detected = False

    def run(self, _outputs, feeds):
        if self._in_run:
            self.concurrent_detected = True
        self._in_run = True
        try:
            if self.delay_s:
                time.sleep(self.delay_s)
            if self.boom is not None:
                raise self.boom
            inp = feeds["input"]
            state = feeds["state"]
            sr = int(feeds["sr"])
            assert state.shape == (2, 1, 128)
            assert state.dtype == np.float32
            assert inp.dtype == np.float32
            idx = len(self.calls)
            self.calls.append((tuple(inp.shape), sr, float(np.max(np.abs(inp)))))
            p = self.prob[idx] if isinstance(self.prob, list) else self.prob
            return np.array([[p]], dtype=np.float32), state
        finally:
            self._in_run = False


def _audio_cfg(**extra) -> dict:
    base = {
        "samplerate": 16000,
        "chunk_seconds": 3.0,
        "overlap_seconds": 0.5,
        "vad_energy_db": -55.0,
    }
    base.update(extra)
    return base


def _make_fake_onnx(path: pathlib.Path, size: int = 2_100_000) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x08" + b"\x00" * (size - 1))
    return path


# ------------------------------------------------------------ _to_mono_float32 & chunk_is_speech

def test_to_mono_float32_normalizes_int16_uint8_float64_stereo_and_empty():
    empty = speech_gate._to_mono_float32(np.empty(0, dtype=np.float32))
    assert isinstance(empty, np.ndarray) and empty.size == 0 and empty.dtype == np.float32

    # Точная амплитуда int16: 16384 / 32768 == 0.5 (убивает Div→Mult, Add→Sub, 1.0→0)
    int16_mono = speech_gate._to_mono_float32(np.array([16384, -16384], dtype=np.int16))
    assert int16_mono.dtype == np.float32
    assert np.allclose(int16_mono, [0.5, -0.5], atol=1e-6)

    # uint8 PCM: 128 — тишина (0.0), 192 — +0.5
    uint8_silence = speech_gate._to_mono_float32(np.full(1024, 128, dtype=np.uint8))
    assert np.allclose(uint8_silence, 0.0, atol=1e-6)
    assert speech_gate.chunk_is_speech(np.full(1024, 128, dtype=np.uint8), -55.0) is False
    uint8_half = speech_gate._to_mono_float32(np.array([192, 64], dtype=np.uint8))
    assert np.allclose(uint8_half, [0.5, -0.5], atol=1e-6)

    # float64 стерео → 1D float32 среднее по каналам
    stereo = speech_gate._to_mono_float32(np.array([[0.2, 0.6], [-0.4, 0.0]], dtype=np.float64))
    assert stereo.dtype == np.float32 and stereo.shape == (2,)
    assert np.allclose(stereo, [0.4, -0.2], atol=1e-6)


def test_chunk_is_speech_edge_cases_empty_zero_and_strict_threshold():
    assert speech_gate.chunk_is_speech(np.empty(0, dtype=np.float32), -55.0) is False
    # Точные нули: добавка 1e-9 даёт -180 дБFS (не -inf / NaN)
    assert speech_gate.chunk_is_speech(np.zeros(16, dtype=np.float32), -179.0) is False
    assert speech_gate.chunk_is_speech(np.zeros(16, dtype=np.float32), -181.0) is True
    # Строгое `>` на границе: берём точный уровень вычисленного dB и проверяем равенство
    x = np.full(16, 0.01, dtype=np.float32)
    exact_db = float(20 * np.log10(float(np.sqrt(np.mean(x ** 2)) + 1e-9)))
    assert speech_gate.chunk_is_speech(x, exact_db) is False
    assert speech_gate.chunk_is_speech(x, exact_db - 1e-4) is True


# ------------------------------------------------------------ SpeechGate / build_gate

def test_build_gate_validation_rejects_bad_backend_and_threshold():
    with pytest.raises(ValueError, match="vad_backend"):
        speech_gate.build_gate(_audio_cfg(vad_backend="webrtc"), sr=16000)
    with pytest.raises(ValueError, match="vad_threshold"):
        speech_gate.build_gate(_audio_cfg(vad_threshold=0.0), sr=16000)
    with pytest.raises(ValueError, match="vad_threshold"):
        speech_gate.build_gate(_audio_cfg(vad_threshold=1.0), sr=16000)
    with pytest.raises(ValueError, match="vad_threshold"):
        speech_gate.build_gate(_audio_cfg(vad_threshold=True), sr=16000)

    # vad_threshold: None из YAML подставляет DEFAULT_VAD_THRESHOLD
    g = speech_gate.build_gate(_audio_cfg(vad_backend="rms", vad_threshold=None), sr=16000)
    assert g.threshold == speech_gate.DEFAULT_VAD_THRESHOLD


def test_build_gate_success_wires_ort_options_and_returns_silero_gate(tmp_path, monkeypatch):
    """Happy-path build_gate с подменённым onnxruntime (проверяет потоки 1/1, провайдер и работу гейта)."""
    model = _make_fake_onnx(tmp_path / "silero_vad.onnx")
    recorded: dict = {}
    fake_sess = _FakeSession(prob=0.8)

    class _FakeOpts:
        def __init__(self):
            self.intra_op_num_threads = 0
            self.inter_op_num_threads = 0

    class _FakeOrt:
        SessionOptions = _FakeOpts

        @staticmethod
        def InferenceSession(path, sess_options=None, providers=None):
            recorded["path"] = path
            recorded["intra"] = sess_options.intra_op_num_threads
            recorded["inter"] = sess_options.inter_op_num_threads
            recorded["providers"] = list(providers)
            return fake_sess

    monkeypatch.setitem(sys.modules, "onnxruntime", _FakeOrt)
    g = speech_gate.build_gate(_audio_cfg(vad_backend="auto", vad_threshold=0.35),
                               sr=16000, model_path=model)
    assert isinstance(g, speech_gate.SpeechGate)
    assert g.backend == "silero" and g.refusal is None and g.threshold == 0.35
    assert recorded == {
        "path": str(model),
        "intra": 1,
        "inter": 1,
        "providers": ["CPUExecutionProvider"],
    }
    assert g(np.full(48000, 0.25, dtype=np.float32)) is True
    assert len(fake_sess.calls) == 5
    assert all(amp == pytest.approx(0.25, abs=1e-6) for _, _, amp in fake_sess.calls)


def test_build_gate_rms_auto_and_silero_fallback(tmp_path, capsys):
    missing = tmp_path / "models" / "vad" / "silero_vad.onnx"

    g_rms = speech_gate.build_gate(_audio_cfg(vad_backend="rms"), sr=16000, model_path=missing)
    assert g_rms.backend == "rms"
    assert g_rms.refusal is None
    assert capsys.readouterr().err == ""

    g_auto = speech_gate.build_gate(_audio_cfg(vad_backend="auto"), sr=16000, model_path=missing)
    assert g_auto.backend == "rms"
    assert g_auto.refusal and "get_models.py --vad" in g_auto.refusal
    assert capsys.readouterr().err == ""

    g_sil = speech_gate.build_gate(_audio_cfg(vad_backend="silero"), sr=16000, model_path=missing)
    assert g_sil.backend == "rms"
    err = capsys.readouterr().err
    assert "get_models.py --vad" in err and "RMS" in err


def test_check_vad_file_rejects_html_truncated_and_unreadable_and_auto_warns(tmp_path, capsys):
    # HTML вместо ONNX (размер >= 1 МБ, чтобы тестировалась именно проверка магии) → предупреждение даже в auto
    html_file = tmp_path / "html.onnx"
    html_file.write_bytes(b"<!DOCTYPE html>" + b" " * speech_gate.VAD_MIN_BYTES)
    g_html = speech_gate.build_gate(_audio_cfg(vad_backend="auto"), sr=16000, model_path=html_file)
    assert g_html.backend == "rms" and g_html.refusal and "не похож на .onnx" in g_html.refusal
    assert "не похож на .onnx" in capsys.readouterr().err

    # Ровно VAD_MIN_BYTES валиден (убивает Lt→LtE)
    exact_min = _make_fake_onnx(tmp_path / "exact_min.onnx", size=speech_gate.VAD_MIN_BYTES)
    assert speech_gate._check_vad_file(exact_min) == (None, True)

    # Обрезанный файл (< 1 МБ) → предупреждение даже в auto
    short_file = tmp_path / "short.onnx"
    short_file.write_bytes(b"\x08" + b"\x00" * 100)
    g_short = speech_gate.build_gate(_audio_cfg(vad_backend="auto"), sr=16000, model_path=short_file)
    assert g_short.backend == "rms" and g_short.refusal and "мал" in g_short.refusal
    assert "мал" in capsys.readouterr().err

    # Каталог вместо файла → OSError перехватывается, откат с предупреждением
    as_dir = tmp_path / "dir.onnx"
    as_dir.mkdir()
    g_dir = speech_gate.build_gate(_audio_cfg(vad_backend="auto"), sr=16000, model_path=as_dir)
    assert g_dir.backend == "rms" and g_dir.refusal and "не читается" in g_dir.refusal
    assert "не читается" in capsys.readouterr().err

    # PermissionError при path.exists() в auto-режиме не роняет build_gate и предупреждает в stderr
    class _DeniedPath:
        name = "denied.onnx"

        def exists(self):
            raise PermissionError("access denied")

    g_perm = speech_gate.build_gate(_audio_cfg(vad_backend="auto"), sr=16000, model_path=_DeniedPath())
    assert g_perm.backend == "rms" and g_perm.refusal and "access denied" in g_perm.refusal
    assert "access denied" in capsys.readouterr().err


def test_build_gate_missing_onnxruntime_falls_back_to_rms(tmp_path, monkeypatch, capsys):
    model = _make_fake_onnx(tmp_path / "silero_vad.onnx")
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    g = speech_gate.build_gate(_audio_cfg(vad_backend="silero"), sr=16000, model_path=model)
    assert g.backend == "rms" and g.refusal and "onnxruntime" in g.refusal
    assert "onnxruntime" in capsys.readouterr().err


def test_build_gate_unsupported_sr_falls_back_to_rms(tmp_path, capsys):
    model = _make_fake_onnx(tmp_path / "silero_vad.onnx")
    g = speech_gate.build_gate(_audio_cfg(vad_backend="silero"), sr=48000, model_path=model)
    assert g.backend == "rms"
    assert g.refusal and "48000" in g.refusal
    assert "48000" in capsys.readouterr().err


def test_build_gate_corrupt_onnx_falls_back_to_rms(tmp_path, monkeypatch, capsys):
    model = _make_fake_onnx(tmp_path / "silero_vad.onnx")

    class _BoomOrt:
        class SessionOptions:
            intra_op_num_threads = 0
            inter_op_num_threads = 0

        @staticmethod
        def InferenceSession(*_a, **_kw):
            raise RuntimeError("corrupt graph")

    monkeypatch.setitem(sys.modules, "onnxruntime", _BoomOrt)
    g = speech_gate.build_gate(_audio_cfg(vad_backend="auto"), sr=16000, model_path=model)
    assert g.backend == "rms"
    assert g.refusal and "corrupt graph" in g.refusal
    assert "corrupt graph" in capsys.readouterr().err


def test_vad_model_path_resolves_data_root_at_call_time(tmp_path):
    r1 = tmp_path / "root1"
    r2 = tmp_path / "root2"
    charoite_paths.use_data_root(r1, replace=True)
    assert speech_gate.vad_model_path() == r1 / "models" / "vad" / "silero_vad.onnx"
    charoite_paths.use_data_root(r2, replace=True)
    assert speech_gate.vad_model_path() == r2 / "models" / "vad" / "silero_vad.onnx"


def test_speech_gate_zero_prefilter_skips_session():
    sess = _FakeSession(prob=0.99)
    gate = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero", session=sess)
    assert gate(np.zeros(48000, dtype=np.float32)) is False
    assert gate(np.empty(0, dtype=np.float32)) is False
    # uint8 тишина (128 → 0.0) тоже отсекается префильтром без вызовов ONNX
    assert gate(np.full(512, 128, dtype=np.uint8)) is False
    assert sess.calls == []
    # uint8 нули — это -1.0 (полная амплитуда), префильтр их НЕ отбрасывает
    assert gate(np.zeros(512, dtype=np.uint8)) is True
    assert len(sess.calls) == 1 and sess.calls[0][2] == pytest.approx(1.0, abs=1e-6)
    rms_gate = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="rms")
    assert rms_gate(np.zeros(512, dtype=np.uint8)) is True


def test_speech_gate_pads_non_multiple_3s_chunk_and_threshold_boundary():
    # 48000 = 93 * 512 + 384 → с паддингом ровно 94 фрейма по (1, 576)
    sess_low = _FakeSession(prob=0.1)
    gate_low = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero",
                                      threshold=0.30, session=sess_low)
    chunk = np.full(48000, 0.05, dtype=np.float32)
    assert gate_low(chunk) is False
    assert len(sess_low.calls) == 94
    assert all(shape == (1, 576) and sr == 16000 for shape, sr, _ in sess_low.calls)

    # Граница `prob == threshold` засчитывается (`>=`): 0.5 точно представим в float32
    sess_eq = _FakeSession(prob=0.5)
    gate_eq = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero",
                                     threshold=0.5, session=sess_eq)
    assert gate_eq(chunk) is True
    assert len(sess_eq.calls) == 5

    # Разные амплитуды в соседних фреймах: сдвиг окна i * win (убивает Mult→FloorDiv)
    sess_step = _FakeSession(prob=0.1)
    gate_step = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero",
                                       threshold=0.5, session=sess_step)
    two_frames = np.concatenate([np.full(512, 0.1, dtype=np.float32),
                                 np.full(512, 0.6, dtype=np.float32)])
    assert gate_step(two_frames) is False
    assert [round(amp, 2) for _, _, amp in sess_step.calls] == [0.1, 0.6]

    # min_frames=0 зажимается в 1 (не принимает тишину с 0 попаданий)
    sess_zero = _FakeSession(prob=0.05)
    gate_min0 = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero",
                                       threshold=0.30, min_frames=0, session=sess_zero)
    assert gate_min0.min_frames == 1
    assert gate_min0(np.full(512, 0.05, dtype=np.float32)) is False


def test_speech_gate_8khz_short_chunk_and_int16_amplitude():
    # 8 кГц: окно 256 + контекст 32 = 288; короткий чанк 400 сэмплов → 2 фрейма (need_hits=2)
    sess = _FakeSession(prob=0.7)
    gate = speech_gate.SpeechGate(vad_db=-55.0, sr=8000, backend="silero",
                                  threshold=0.30, session=sess)
    chunk_int16 = np.full((400, 2), 16384, dtype=np.int16)
    assert gate(chunk_int16) is True
    assert [(s, sr) for s, sr, _ in sess.calls] == [((1, 288), 8000), ((1, 288), 8000)]
    assert all(amp == pytest.approx(0.5, abs=1e-6) for _, _, amp in sess.calls)

    # int16 в RMS не переполняется
    rms_gate = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="rms")
    assert rms_gate(np.full(1024, 20000, dtype=np.int16)) is True
    assert speech_gate.chunk_is_speech(np.full(1024, 20000, dtype=np.int16), -55.0) is True


def test_speech_gate_runtime_error_falls_back_on_unpadded_mono_and_warns_once(capsys):
    """При сбое sess.run короткий чанк (-50 дБFS, 64 сэмпла) судится по исходному `mono`, без паддинга нулями."""
    sess = _FakeSession(boom=RuntimeError("ort crash"))
    gate = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero", session=sess)
    short_loud = np.full(64, 10 ** (-50 / 20), dtype=np.float32)  # с паддингом до 512 было бы -59 дБFS
    quiet = np.full(1024, 1e-5, dtype=np.float32)
    assert gate(short_loud) is True
    assert gate.backend == "rms"
    assert gate.refusal and "ort crash" in gate.refusal
    assert "ort crash" in capsys.readouterr().err
    # Следующие вызовы идут по RMS без повторного спама в stderr
    assert gate(short_loud) is True
    assert gate(quiet) is False
    assert capsys.readouterr().err == ""


def test_speech_gate_concurrent_calls_and_concurrent_fallback():
    sess = _FakeSession(prob=0.05, delay_s=0.002)
    gate = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero", session=sess)
    chunk = np.full(512 * 3, 0.05, dtype=np.float32)
    results = []

    def worker():
        results.append(gate(chunk))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert results == [False, False, False, False]
    assert sess.concurrent_detected is False

    # Конкурентный сбой: второй поток, дождавшийся замка после сброса `_sess`,
    # идёт по ветке `if sess is None: return _rms_above(mono, self.vad_db)`
    sess_boom = _FakeSession(boom=RuntimeError("race boom"), delay_s=0.01)
    gate2 = speech_gate.SpeechGate(vad_db=-55.0, sr=16000, backend="silero", session=sess_boom)
    loud = np.full(64, 10 ** (-50 / 20), dtype=np.float32)
    out2: list[bool] = []
    t1 = threading.Thread(target=lambda: out2.append(gate2(loud)))
    t2 = threading.Thread(target=lambda: out2.append(gate2(loud)))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert out2 == [True, True]
    assert gate2.backend == "rms"


# ------------------------------------------------------------ mutation_critical: AudioHub & rebuild

def test_audio_hub_init_builds_gate_and_is_speech_delegates(monkeypatch):
    """Закрывает мутации src/audio.py (__init__ и is_speech) из mutation_critical."""
    seen: list[tuple[dict, int]] = []
    verdict = {"val": False}

    def fake_build_gate(acfg, *, sr):
        seen.append((dict(acfg), sr))
        return lambda _chunk: verdict["val"]

    monkeypatch.setattr(speech_gate, "build_gate", fake_build_gate)
    cfg = {
        "audio": _audio_cfg(record=False, device="auto"),
        "sufler": {"user_name": "Тест"},
    }
    hub = audio.AudioHub(cfg)
    assert len(seen) == 1 and seen[0][1] == 16000
    assert seen[0][0]["vad_energy_db"] == -55.0

    loud = np.full(48000, 0.2, dtype=np.float32)
    verdict["val"] = False
    assert hub.is_speech(loud) is False
    quiet = np.full(48000, 1e-6, dtype=np.float32)
    verdict["val"] = True
    assert hub.is_speech(quiet) is True


def test_audio_hub_and_speech_starts_share_built_gate():
    """Живой хаб и пересборка выносят одинаковое решение на одном наборе чанков."""
    acfg = _audio_cfg(vad_backend="rms", record=False, device="auto")
    hub = audio.AudioHub({"audio": acfg, "sufler": {"user_name": "Тест"}})
    gate = speech_gate.build_gate(acfg, sr=16000)
    x = np.concatenate([np.zeros(16000 * 5, dtype=np.float32),
                        np.full(16000 * 5, 0.05, dtype=np.float32)])
    starts = speech_gate.speech_starts(x, 16000, 3.0, 0.5, -55.0, gate=gate)
    need, step = int(16000 * 3.0), int(16000 * 2.5)
    hub_starts = [i / 16000 for i in range(0, len(x) - need + 1, step)
                  if hub.is_speech(x[i:i + need])]
    assert hub_starts == starts and len(starts) > 0


def test_rebuild_transcript_wires_build_gate_with_wav_sr():
    """Живой хаб и пересборка оба строят гейт через speech_gate.build_gate."""
    src = pathlib.Path(rebuild_transcript.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    build_calls = [
        ast.unparse(n) for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "build_gate"
    ]
    assert any("speech_gate.build_gate" in c and "sr=sr" in c for c in build_calls), build_calls

    starts_calls = [
        ast.unparse(n) for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "speech_starts"
    ]
    assert any("gate=gate" in c for c in starts_calls), starts_calls


def test_speech_starts_respects_custom_gate():
    x = np.full(16000 * 10, 0.05, dtype=np.float32)
    assert speech_gate.speech_starts(x, 16000, 3.0, 0.5, -55.0, gate=lambda _c: False) == []
    starts = speech_gate.speech_starts(x, 16000, 3.0, 0.5, -55.0, gate=lambda _c: True)
    assert starts == [0.0, 2.5, 5.0]


# ------------------------------------------------------------ get_models.py --vad

def test_get_models_vad_metadata_and_target_match_speech_gate():
    assert get_models.VAD_DEFAULT in get_models.VAD_MODELS
    m = get_models.VAD_MODELS[get_models.VAD_DEFAULT]
    assert m.url.startswith("https://")
    assert len(m.sha256) == 64
    assert m.size_mb > 0
    assert get_models.vad_target(REPO) == speech_gate.vad_model_path(REPO)


def test_get_models_vad_check_missing_and_valid_2mb(tmp_path, capsys):
    missing = tmp_path / "silero_vad.onnx"
    args_missing = SimpleNamespace(vad=get_models.VAD_DEFAULT, dest=missing, url=None, check=True)
    assert get_models._install_vad(args_missing) == 1
    out = capsys.readouterr().out
    assert "--vad" in out and "--diar" not in out

    valid = _make_fake_onnx(tmp_path / "silero_vad.onnx", size=2_100_000)
    args_ok = SimpleNamespace(vad=get_models.VAD_DEFAULT, dest=valid, url=None, check=True)
    assert get_models._install_vad(args_ok) == 0
    assert "на месте" in capsys.readouterr().out
