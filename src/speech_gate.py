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
import collections
import dataclasses
import pathlib
import sys
import threading

import numpy as np

import charoite_paths

VAD_BACKENDS = ("auto", "silero", "rms")
DEFAULT_VAD_BACKEND = "auto"
DEFAULT_VAD_THRESHOLD = 0.30
SILERO_MIN_FRAMES = 5
#: Режимы нарезки живого потока: auto (VAD-фразы при Silero, иначе fixed) | vad | fixed.
CHUNK_MODES = ("auto", "vad", "fixed")
DEFAULT_CHUNK_MODE = "auto"
DEFAULT_VAD_PAUSE_S = 0.40
DEFAULT_VAD_MAX_S = 6.0
DEFAULT_VAD_MIN_S = 0.60
DEFAULT_VAD_PAD_S = 0.16
DEFAULT_ECHO_TAIL_S = 0.35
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


def _positive_float(audio: dict, key: str, default: float, *, allow_zero: bool = False) -> float:
    raw = audio.get(key, default)
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"audio.{key} должен быть числом, получено {raw!r}")
    val = float(raw)
    if (val < 0.0) if allow_zero else (val <= 0.0):
        op = ">= 0" if allow_zero else "> 0"
        raise ValueError(f"audio.{key} должен быть {op}, получено {val}")
    return val


def chunk_settings(audio: dict) -> tuple[str, float, float, float, float]:
    """Параметры потоковой VAD-нарезки: (chunk_mode, pause_s, max_s, min_s, pad_s)."""
    raw_mode = audio.get("chunk_mode", DEFAULT_CHUNK_MODE)
    mode = str(raw_mode).strip().lower() if raw_mode is not None else DEFAULT_CHUNK_MODE
    if mode not in CHUNK_MODES:
        raise ValueError(
            f"неизвестный audio.chunk_mode: {raw_mode!r} "
            f"(ожидается {' | '.join(CHUNK_MODES)})"
        )
    pause_s = _positive_float(audio, "vad_pause_seconds", DEFAULT_VAD_PAUSE_S)
    max_s = _positive_float(audio, "vad_max_chunk_seconds", DEFAULT_VAD_MAX_S)
    min_s = _positive_float(audio, "vad_min_chunk_seconds", DEFAULT_VAD_MIN_S)
    pad_s = _positive_float(audio, "vad_pad_seconds", DEFAULT_VAD_PAD_S, allow_zero=True)
    if min_s > max_s:
        raise ValueError(
            f"audio.vad_min_chunk_seconds ({min_s}) не может превышать vad_max_chunk_seconds ({max_s})"
        )
    return mode, pause_s, max_s, min_s, pad_s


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

    def _trip_to_rms(self, exc: Exception) -> None:
        """Снять сломанную сессию Silero ONNX и перейти на RMS без потери захвата."""
        self._sess = None
        self.backend = "rms"
        self.refusal = f"сбой Silero VAD ONNX ({type(exc).__name__}): {exc}"
        print(f"[vad] {self.refusal} — откат на RMS ({self.vad_db:g} дБFS)", file=sys.stderr)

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
                self._trip_to_rms(exc)
                return _rms_above(mono, self.vad_db)

    def score_frames(self, frames: np.ndarray, *,
                     state: np.ndarray,
                     ctx: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        """Прогнать последовательные полные фреймы через Silero с переносом RNN-состояния.

        Возвращает `(probs, new_state, new_ctx)` или `None`, если Silero недоступен
        или упал в рантайме (с тем же откатом `self.backend = 'rms'`)."""
        if self._sess is None or self.sr not in SILERO_RATES:
            return None
        win, ctx_len = SILERO_RATES[self.sr]
        mono = _to_mono_float32(frames)
        n_frames = len(mono) // win
        if n_frames == 0:
            return np.empty(0, dtype=np.float32), state, ctx
        used = mono[:n_frames * win]
        if len(ctx) != ctx_len:
            ctx = np.zeros(ctx_len, dtype=np.float32)
        buf = np.concatenate([ctx, used])
        sr_arr = np.array(self.sr, dtype=np.int64)
        probs = np.empty(n_frames, dtype=np.float32)
        cur_state = state
        with self._lock:
            sess = self._sess
            if sess is None:
                return None
            try:
                for i in range(n_frames):
                    start = i * win
                    inp = buf[start:start + ctx_len + win][None, :]
                    out, cur_state = sess.run(None, {"input": inp, "state": cur_state, "sr": sr_arr})
                    probs[i] = float(out[0, 0])
            except Exception as exc:  # noqa: BLE001 — откат на RMS без потери захвата звука
                self._trip_to_rms(exc)
                return None
        new_ctx = buf[n_frames * win:n_frames * win + ctx_len].copy()
        return probs, cur_state, new_ctx


@dataclasses.dataclass(frozen=True)
class PhraseSlice:
    """Готовая речевая фраза в абсолютных координатах оси сэмплов канала."""
    start: int
    end: int
    from_cap: bool
    has_next_overlap: bool
    speech_s: float


@dataclasses.dataclass(frozen=True)
class CutterStep:
    """Результат одного прохода потокового VAD-сегментатора по снимку буфера."""
    slices: tuple[PhraseSlice, ...]
    consume_until: int
    active_span: tuple[int, int] | None
    gate_ticks: tuple[tuple[float, float], ...]
    failed: bool = False


class VadPhraseCutter:
    """Потоковая нарезка фраз по паузам Silero VAD в координатах оси `_appended`.

    Работает строго на абсолютных индексах сэмплов: возвращает `consume_until`,
    чтобы `AudioHub` резал `_bufs` под `_lock` без гонки с потолком `BUF_CAP_S`.
    Параллельно ведёт совместимый с `speech_starts` счётчик окон `chunk_s/step_s`
    на тех же Silero-вероятностях кадров (без повторных вызовов ONNX), чтобы
    `owner_voice.call_from_gate` сходился между живым потоком и пересборкой."""

    def __init__(self, gate: SpeechGate, *,
                 pause_s: float = DEFAULT_VAD_PAUSE_S,
                 max_s: float = DEFAULT_VAD_MAX_S,
                 min_s: float = DEFAULT_VAD_MIN_S,
                 pad_s: float = DEFAULT_VAD_PAD_S,
                 overlap_s: float = 0.5,
                 gate_chunk_s: float = 3.0,
                 gate_overlap_s: float = 0.5):
        if gate.sr not in SILERO_RATES:
            raise ValueError(f"VadPhraseCutter поддерживает 8000/16000 Гц, получено {gate.sr}")
        self._gate = gate
        self.sr = gate.sr
        self._win, self._ctx_len = SILERO_RATES[self.sr]
        frame_s = self._win / self.sr
        self._pause_frames = max(1, int(round(pause_s / frame_s)))
        self._max_samples = max(self._win, int(round(max_s * self.sr)))
        self._min_samples = max(self._win, int(round(min_s * self.sr)))
        self._pad_samples = max(0, int(round(pad_s * self.sr)))
        self._overlap_samples = max(0, min(self._max_samples - self._win, int(round(overlap_s * self.sr))))
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ctx = np.zeros(self._ctx_len, dtype=np.float32)
        self._cursor: int | None = None
        self._in_speech = False
        self._sp_start = 0
        self._last_speech_end = 0
        self._hits = 0
        self._hit_ends: collections.deque[int] = collections.deque()
        self._sil = 0
        self._from_cap = False
        # Совместимый с speech_starts счётчик 3.0/0.5 с окон для note_gate.
        self._g_need_f = max(1, int(round(gate_chunk_s / frame_s)))
        self._g_step_f = max(1, int(round(step_seconds(gate_chunk_s, gate_overlap_s) / frame_s)))
        self._g_step_s = step_seconds(gate_chunk_s, gate_overlap_s)
        self._g_next_start_f = 0
        self._g_frame_idx = 0
        self._g_flags: list[int] = []
        self._g_origin_f = 0

    def _reset_speech(self) -> None:
        self._in_speech = False
        self._hits = 0
        self._hit_ends.clear()
        self._sil = 0
        self._from_cap = False

    def _push_gate_frame(self, is_hit: bool, out_ticks: list[tuple[float, float]]) -> None:
        self._g_flags.append(1 if is_hit else 0)
        self._g_frame_idx += 1
        need_hits = min(self._gate.min_frames, self._g_need_f)
        while self._g_next_start_f + self._g_need_f <= self._g_frame_idx:
            rel = self._g_next_start_f - self._g_origin_f
            if rel >= 0:
                window_hits = sum(self._g_flags[rel:rel + self._g_need_f])
                if window_hits >= need_hits:
                    out_ticks.append((self._g_next_start_f * self._win / self.sr, self._g_step_s))
            self._g_next_start_f += self._g_step_f
        trim = self._g_next_start_f - self._g_origin_f
        if trim > 0:
            del self._g_flags[:trim]
            self._g_origin_f = self._g_next_start_f

    def process(self, buf: np.ndarray, buf_start: int) -> CutterStep:
        """Обработать новые полные фреймы в `buf` (чей индекс 0 = `buf_start`)."""
        buf_end = buf_start + len(buf)
        if self._cursor is None:
            self._cursor = buf_start
            self._g_origin_f = buf_start // self._win
            self._g_frame_idx = self._g_origin_f
            self._g_next_start_f = self._g_origin_f
        elif buf_start > self._cursor:
            # Буфер обрезан потолком BUF_CAP_S: сбрасываем RNN-состояние, незавершённую
            # фразу и синхронизируем ось, чтобы новая речь не наследовала чужое from_cap.
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
            self._ctx = np.zeros(self._ctx_len, dtype=np.float32)
            self._cursor = buf_start
            self._reset_speech()
            self._last_speech_end = buf_start
            self._g_flags.clear()
            self._g_origin_f = buf_start // self._win
            self._g_frame_idx = self._g_origin_f
            self._g_next_start_f = max(self._g_next_start_f, self._g_origin_f)

        avail = buf_end - self._cursor
        n_frames = avail // self._win
        if n_frames <= 0:
            active = (self._sp_start, self._cursor) if self._in_speech and self._hits > 0 else None
            consume = max(buf_start, self._sp_start) if self._in_speech else max(buf_start, self._cursor - self._pad_samples)
            return CutterStep((), consume, active, ())

        rel_start = self._cursor - buf_start
        chunk_frames = buf[rel_start:rel_start + n_frames * self._win]
        scored = self._gate.score_frames(chunk_frames, state=self._state, ctx=self._ctx)
        if scored is None:
            return CutterStep((), buf_start, None, (), failed=True)
        probs, self._state, self._ctx = scored

        slices: list[PhraseSlice] = []
        gate_ticks: list[tuple[float, float]] = []
        thr = self._gate.threshold
        min_frames = self._gate.min_frames

        for i in range(n_frames):
            f_start = self._cursor + i * self._win
            f_end = f_start + self._win
            hit = float(probs[i]) >= thr
            self._push_gate_frame(hit, gate_ticks)
            if hit:
                if not self._in_speech:
                    self._in_speech = True
                    self._sp_start = max(buf_start, f_start - self._pad_samples)
                    self._hits = 0
                    self._hit_ends.clear()
                    self._sil = 0
                    self._from_cap = False
                self._hits += 1
                self._hit_ends.append(f_end)
                self._sil = 0
                self._last_speech_end = f_end
                if f_end - self._sp_start >= self._max_samples:
                    if self._hits >= min_frames:
                        step_samples = max(self._win, (f_end - self._sp_start) - self._overlap_samples)
                        slices.append(PhraseSlice(
                            start=self._sp_start,
                            end=f_end,
                            from_cap=self._from_cap,
                            has_next_overlap=True,
                            speech_s=step_samples / self.sr,
                        ))
                    self._sp_start = max(buf_start, f_end - self._overlap_samples)
                    while self._hit_ends and self._hit_ends[0] <= self._sp_start:
                        self._hit_ends.popleft()
                    self._hits = len(self._hit_ends)
                    self._from_cap = True
            elif self._in_speech:
                self._sil += 1
                if self._sil >= self._pause_frames:
                    seg_end = min(f_end, self._last_speech_end + self._pad_samples)
                    need_samples = (
                        min(self._min_samples, max(self._win, self._overlap_samples))
                        if self._from_cap else self._min_samples
                    )
                    if self._hits >= min_frames and (seg_end - self._sp_start) >= need_samples:
                        slices.append(PhraseSlice(
                            start=self._sp_start,
                            end=seg_end,
                            from_cap=self._from_cap,
                            has_next_overlap=False,
                            speech_s=(seg_end - self._sp_start) / self.sr,
                        ))
                    self._reset_speech()

        self._cursor += n_frames * self._win
        active = (self._sp_start, self._cursor) if self._in_speech and self._hits > 0 else None
        if self._in_speech:
            consume = max(buf_start, self._sp_start)
        else:
            consume = max(buf_start, self._cursor - self._pad_samples)
        return CutterStep(tuple(slices), consume, active, tuple(gate_ticks))


def trim_echo_spans(mic_start_t: float, mic_end_t: float,
                    bh_intervals: list[tuple[float, float]] | tuple[tuple[float, float], ...],
                    *, tail_s: float = DEFAULT_ECHO_TAIL_S,
                    min_keep_s: float = DEFAULT_VAD_MIN_S) -> tuple[tuple[float, float], ...]:
    """Вычесть интервалы речи `blackhole` (+акустический хвост `tail_s`) из `[mic_start_t, mic_end_t]`.

    Возвращает кортеж чистых непокрытых отрезков длиной `>= min_keep_s`, никогда
    не склеивая края поверх эха посередине фразы."""
    if mic_end_t <= mic_start_t:
        return ()
    if not bh_intervals:
        return ((mic_start_t, mic_end_t),) if (mic_end_t - mic_start_t) >= min_keep_s else ()
    covered = sorted(
        (max(mic_start_t, a), min(mic_end_t, b + tail_s))
        for a, b in bh_intervals
        if b + tail_s > mic_start_t and a < mic_end_t
    )
    if not covered:
        return ((mic_start_t, mic_end_t),) if (mic_end_t - mic_start_t) >= min_keep_s else ()
    merged: list[list[float]] = []
    for a, b in covered:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    uncovered: list[tuple[float, float]] = []
    cur = mic_start_t
    for a, b in merged:
        if a > cur and (a - cur) >= min_keep_s:
            uncovered.append((cur, a))
        cur = max(cur, b)
    if cur < mic_end_t and (mic_end_t - cur) >= min_keep_s:
        uncovered.append((cur, mic_end_t))
    return tuple(uncovered)


def trim_echo_span(mic_start_t: float, mic_end_t: float,
                   bh_intervals: list[tuple[float, float]] | tuple[tuple[float, float], ...],
                   *, tail_s: float = DEFAULT_ECHO_TAIL_S,
                   min_keep_s: float = DEFAULT_VAD_MIN_S) -> tuple[float, float] | None:
    """Одиночная проекция `trim_echo_spans`: самый длинный чистый отрезок `>= min_keep_s` или `None`."""
    spans = trim_echo_spans(mic_start_t, mic_end_t, bh_intervals, tail_s=tail_s, min_keep_s=min_keep_s)
    if not spans:
        return None
    return max(spans, key=lambda item: item[1] - item[0])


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
