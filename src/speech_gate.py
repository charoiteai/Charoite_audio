"""Гейт речи — одна формула для хаба захвата и пересборки (№586, №1141).

По умолчанию (`vad_backend: auto`) использует Silero VAD v6.3 ONNX, если файл
`models/vad/silero_vad.onnx` на месте и частота поддерживается (8/16 кГц), иначе
откатывается на энергетический RMS-порог `audio.vad_energy_db`.

Хаб режет живой поток на чанки `chunk_seconds` с шагом `chunk_seconds −
overlap_seconds` и зовёт гейт на каждом; пересборка режет запись тем же разрезом
от нуля (`speech_starts(..., gate=gate)`). Silero сбрасывает состояние перед
каждым чанком (stateless), поэтому живой хаб и пересборка выносят одно решение
на одном и том же чанке без дрейфа при перезапусках каналов.
"""
from __future__ import annotations

from collections.abc import Callable
import pathlib
import sys
import threading

import numpy as np

import charoite_paths

VAD_BACKENDS = ("auto", "silero", "rms")
DEFAULT_VAD_BACKEND = "auto"
DEFAULT_VAD_THRESHOLD = 0.30
SILERO_MIN_FRAMES = 5
#: Частота → (размер окна фрейма, длина контекста) для Silero VAD v5/v6 ONNX.
SILERO_RATES: dict[int, tuple[int, int]] = {
    16000: (512, 64),
    8000: (256, 32),
}
VAD_MIN_BYTES = 1024 * 1024
_ONNX_MAGIC = b"\x08"
_VAD_INSTALL_CMD = ".venv/bin/python scripts/get_models.py --vad"


def vad_model_path(root: pathlib.Path | None = None) -> pathlib.Path:
    """Путь к весам Silero VAD внутри корня данных (вычисляется на вызове)."""
    base = root if root is not None else charoite_paths.resolve_root(__file__)
    return base / charoite_paths.MODELS_DIR / "vad" / "silero_vad.onnx"


def _to_mono_float32(chunk: np.ndarray) -> np.ndarray:
    """Нормализация входа (int16/uint8/float64/многоканальный) к 1D float32 в [-1, 1]."""
    arr = np.asarray(chunk)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if np.issubdtype(arr.dtype, np.unsignedinteger):
        half = (float(np.iinfo(arr.dtype).max) + 1.0) / 2.0
        arr = (arr.astype(np.float32) - half) / half
    elif np.issubdtype(arr.dtype, np.signedinteger):
        scale = float(np.iinfo(arr.dtype).max) + 1.0
        arr = arr.astype(np.float32) / scale
    if arr.ndim > 1:
        arr = arr.mean(axis=-1, dtype=np.float32)
    return np.ascontiguousarray(arr.reshape(-1), dtype=np.float32)


def _rms_above(mono: np.ndarray, vad_db: float) -> bool:
    """RMS уже нормализованного 1D float32 чанка в дБFS строго выше порога."""
    rms = float(np.sqrt(np.mean(mono ** 2)) + 1e-9)
    return bool(20 * np.log10(rms) > vad_db)


def chunk_is_speech(chunk: np.ndarray, vad_db: float) -> bool:
    """RMS чанка в дБFS выше порога."""
    mono = _to_mono_float32(chunk)
    if mono.size == 0:
        return False
    return _rms_above(mono, vad_db)


def settings(audio: dict) -> tuple[float, float, float]:
    """Разрез и порог из раздела `audio` конфига: (chunk_s, overlap_s, vad_db).

    Один читатель на хаб и пересборку: ключ, переименованный в одном месте,
    не разведёт живой счёт с пересборочным молча.
    """
    return (float(audio["chunk_seconds"]), float(audio["overlap_seconds"]),
            float(audio["vad_energy_db"]))


def step_seconds(chunk_s: float, overlap_s: float) -> float:
    """Шаг разреза: новые секунды звука, которые приносит каждый чанк."""
    return chunk_s - overlap_s


def speech_starts(x: np.ndarray, sr: int, chunk_s: float, overlap_s: float,
                  vad_db: float, *,
                  gate: Callable[[np.ndarray], bool] | None = None) -> list[float]:
    """Моменты начала (с от начала записи) чанков, прошедших гейт.

    Разрез как у хаба: окно `chunk_s`, шаг `step_seconds`; хвост короче окна
    не судится — хаб тоже ждёт полного чанка. Без `gate` судит чистым RMS
    (обратная совместимость с тестами и прямыми вызовами).
    """
    need = int(sr * chunk_s)
    step = int(sr * step_seconds(chunk_s, overlap_s))
    if need <= 0 or step <= 0:
        return []
    judge = gate if gate is not None else (lambda seg: chunk_is_speech(seg, vad_db))
    return [i / sr for i in range(0, len(x) - need + 1, step)
            if judge(x[i:i + need])]


class SpeechGate:
    """Единый гейт речи: Silero VAD v6.3 (ONNX, stateless per-chunk) или RMS."""

    def __init__(self, *, vad_db: float, sr: int, backend: str = "rms",
                 threshold: float = DEFAULT_VAD_THRESHOLD,
                 min_frames: int = SILERO_MIN_FRAMES,
                 session: object | None = None,
                 refusal: str | None = None):
        self.vad_db = float(vad_db)
        self.sr = int(sr)
        self.backend = backend
        self.threshold = float(threshold)
        self.min_frames = max(1, int(min_frames))
        self._sess = session
        self.refusal = refusal
        self._lock = threading.Lock()

    def __call__(self, chunk: np.ndarray) -> bool:
        mono = _to_mono_float32(chunk)
        if mono.size == 0 or not has_sound(mono):
            return False
        if self._sess is None:
            return _rms_above(mono, self.vad_db)
        return self._silero_speech(mono)

    def _silero_speech(self, mono: np.ndarray) -> bool:
        win, ctx_len = SILERO_RATES[self.sr]
        rem = len(mono) % win
        pad_right = (win - rem) if rem else 0
        # Один буфер с ctx_len нулей слева и pad_right справа: zero-copy срезы
        # вместо 94 аллокаций np.concatenate и сохранение исходного `mono` для RMS.
        padded = np.pad(mono, (ctx_len, pad_right), mode="constant")
        n_frames = (len(mono) + pad_right) // win
        need_hits = min(self.min_frames, n_frames)
        state = np.zeros((2, 1, 128), dtype=np.float32)
        sr_arr = np.array(self.sr, dtype=np.int64)
        hits = 0
        with self._lock:
            sess = self._sess
            if sess is None:
                return _rms_above(mono, self.vad_db)
            try:
                for i in range(n_frames):
                    start = i * win
                    inp = padded[start:start + ctx_len + win][None, :]
                    out, state = sess.run(None, {"input": inp, "state": state, "sr": sr_arr})
                    if float(out[0, 0]) >= self.threshold:
                        hits += 1
                        if hits >= need_hits:
                            return True
                return False
            except Exception as exc:  # noqa: BLE001 — откат на RMS без потери захвата звука
                self._sess = None
                self.backend = "rms"
                self.refusal = f"сбой Silero VAD ONNX ({type(exc).__name__}): {exc}"
                print(f"[vad] {self.refusal} — откат на RMS ({self.vad_db:g} дБFS)",
                      file=sys.stderr)
                return _rms_above(mono, self.vad_db)


def _check_vad_file(path: pathlib.Path) -> tuple[str | None, bool]:
    """Офлайновая проверка файла Silero VAD: (причина_отказа_или_None, файл_есть_или_битый)."""
    try:
        if not path.exists():
            return f"модели VAD нет ({path}) — поставить: {_VAD_INSTALL_CMD}", False
        with path.open("rb") as f:
            head = f.read(1)
        size = path.stat().st_size
    except OSError as exc:
        return f"{path} не читается ({exc}) — поставить: {_VAD_INSTALL_CMD}", True
    if head != _ONNX_MAGIC:
        return f"{path.name} не похож на .onnx — поставить: {_VAD_INSTALL_CMD}", True
    if size < VAD_MIN_BYTES:
        return f"{path.name} слишком мал ({size} байт) — поставить: {_VAD_INSTALL_CMD}", True
    return None, True


def _warn_fallback(explicit: bool, reason: str, vad_db: float) -> None:
    if explicit:
        print(f"[vad] {reason}; откат на RMS ({vad_db:g} дБFS)", file=sys.stderr)


def build_gate(audio_cfg: dict, *, sr: int,
               model_path: pathlib.Path | None = None) -> SpeechGate:
    """Собрать гейт речи по разделу `audio` конфига и фактической частоте `sr`.

    - `vad_backend: auto` (по умолчанию) включает Silero при валидной модели и
      `sr in (8000, 16000)`, иначе тихо работает на RMS.
    - `vad_backend: silero` при отсутствии модели/ORT или неподдерживаемой
      частоте откатывается на RMS с предупреждением в stderr (захват не падает).
    - `vad_backend: rms` всегда использует энергетический порог.
    - Неизвестный `vad_backend` или `vad_threshold` вне (0, 1) — `ValueError`.
    """
    vad_db = float(audio_cfg["vad_energy_db"])
    raw_backend = audio_cfg.get("vad_backend", DEFAULT_VAD_BACKEND)
    backend = str(raw_backend).strip().lower() if raw_backend is not None else DEFAULT_VAD_BACKEND
    if backend not in VAD_BACKENDS:
        raise ValueError(
            f"неизвестный audio.vad_backend: {raw_backend!r} "
            f"(ожидается {' | '.join(VAD_BACKENDS)})")
    raw_threshold = audio_cfg.get("vad_threshold", DEFAULT_VAD_THRESHOLD)
    if raw_threshold is None:
        raw_threshold = DEFAULT_VAD_THRESHOLD
    if isinstance(raw_threshold, bool):
        raise ValueError(f"audio.vad_threshold должен быть числом в (0, 1), получено {raw_threshold!r}")
    threshold = float(raw_threshold)
    if not (0.0 < threshold < 1.0):
        raise ValueError(f"audio.vad_threshold должен быть в (0, 1), получено {threshold}")

    if backend == "rms":
        return SpeechGate(vad_db=vad_db, sr=sr, backend="rms", threshold=threshold)

    explicit = backend == "silero"
    if sr not in SILERO_RATES:
        reason = f"Silero VAD поддерживает 8000/16000 Гц, получено {sr}"
        _warn_fallback(explicit, reason, vad_db)
        return SpeechGate(vad_db=vad_db, sr=sr, backend="rms",
                          threshold=threshold, refusal=reason)

    path = model_path if model_path is not None else vad_model_path()
    problem, present_or_broken = _check_vad_file(path)
    if problem is not None:
        # В режиме auto молчим только при штатном отсутствии файла; битый или
        # нечитаемый файл на диске всегда сообщает о себе в stderr.
        _warn_fallback(explicit or present_or_broken, problem, vad_db)
        return SpeechGate(vad_db=vad_db, sr=sr, backend="rms",
                          threshold=threshold, refusal=problem)

    try:
        import onnxruntime as ort
    except ImportError as exc:
        reason = f"нет onnxruntime ({exc})"
        _warn_fallback(explicit, reason, vad_db)
        return SpeechGate(vad_db=vad_db, sr=sr, backend="rms",
                          threshold=threshold, refusal=reason)

    try:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        sess = ort.InferenceSession(str(path), sess_options=opts,
                                    providers=["CPUExecutionProvider"])
    except Exception as exc:  # noqa: BLE001 — повреждённый файл не роняет запись
        reason = f"не загрузилась модель VAD {path} ({type(exc).__name__}: {exc})"
        _warn_fallback(True, reason, vad_db)
        return SpeechGate(vad_db=vad_db, sr=sr, backend="rms",
                          threshold=threshold, refusal=reason)

    return SpeechGate(vad_db=vad_db, sr=sr, backend="silero",
                      threshold=threshold, session=sess)


def has_sound(x: np.ndarray) -> bool:
    """В отсчётах ЗАПИСИ есть звук: хоть один ненулевой. Отсчёты — уже квантованные
    (s16le `.pcm` или он же, прочитанный как float); живой хаб зовёт это на тех же
    байтах, что пишет в файл, — повторно квантовать нельзя: отсчёт ±1, прочитанный
    как 1/32768, второй раз ушёл бы в ноль (Critical обеих голов in2 по №654)."""
    return bool(np.any(x))


def zero_runs(x: np.ndarray, sr: int, min_s: float,
              block_s: float = 0.1) -> list[tuple[float, float]]:
    """Серии подряд идущих блоков по `block_s`, где ВСЕ отсчёты точно ноль.

    Точный ноль — не «тихо», а отсутствие записи: канал собеседников,
    переставший писаться посреди звонка, отдаёт цифровые нули. Один ненулевой
    отсчёт в блоке рвёт серию (щелчок, шум нарезки). В выход — серии длиной не
    меньше `min_s`, в секундах от начала записи; серия, дотянувшаяся до конца
    записи, тоже. Неполный последний блок не считается вовсе: как и у гейта,
    хвост короче окна не судится.

    Не знает ни про пересборку, ни про каналы: живой хаб берёт тот же
    `has_sound` для часов содержимого канала (№654).
    """
    width = int(sr * block_s)
    if width <= 0 or len(x) == 0:
        return []
    out: list[tuple[float, float]] = []
    run_start: int | None = None
    i = 0
    while i + width <= len(x):
        if has_sound(x[i:i + width]):
            if run_start is not None:
                if (i - run_start) / sr >= min_s:
                    out.append((run_start / sr, i / sr))
                run_start = None
        elif run_start is None:
            run_start = i
        i += width
    if run_start is not None and (i - run_start) / sr >= min_s:
        out.append((run_start / sr, i / sr))
    return out
