"""Pure deterministic full-duplex state machine, turn detection, and ASR stabilizer.

Designed as a pure, thread-safe decision core (no I/O, no model servers) so
every barge-in, ducking, backchannel, self-echo, and end-of-turn transition is
exhaustively testable without hardware races.
"""
from __future__ import annotations

import dataclasses
import enum
import pathlib
import re
import threading
import time
from collections.abc import Callable

import numpy as np


class VoiceState(str, enum.Enum):
    """Finite states of the full-duplex voice dialogue."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    DUCKING = "ducking"
    INTERRUPTED = "interrupted"
    PAUSED_MEETING = "paused_meeting"


class BargeInAction(str, enum.Enum):
    """Decision on user speech detected while the assistant is speaking."""

    IGNORE_ECHO = "ignore_echo"
    DUCK = "duck"
    BACKCHANNEL = "backchannel"
    INTERRUPT = "interrupt"


_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)

#: Pure Russian/short acknowledgement tokens that, when spoken briefly alone,
#: must NOT cancel an ongoing assistant answer.
BACKCHANNEL_TOKENS: frozenset[str] = frozenset({
    "угу", "ага", "да", "ладно", "понял", "поняла", "понятно",
    "ок", "окей", "хорошо", "ясно", "точно", "верно", "слушаю",
    "мгм", "угум", "так", "давай", "класс", "супер", "отлично",
    "uh", "uhhuh", "yeah", "yep", "ok", "okay", "right", "got",
})

#: Explicit stop / steering / negation tokens that ALWAYS trigger a hard
#: interrupt, even when preceded by a backchannel word (e.g. "да, подожди",
#: "угу, стоп", "хорошо, но давай другое").
INTERRUPT_TOKENS: frozenset[str] = frozenset({
    "стоп", "стой", "подожди", "погоди", "хватит", "перестань",
    "отмена", "отмени", "нет", "тихо", "замолчи", "секунду",
    "минутку", "постой", "другое", "другой", "другую", "не",
    "но", "почему", "какой", "какая", "какие", "когда", "кто",
    "что", "где", "сколько", "покажи", "проверь", "найди",
    "скажи", "расскажи", "вернись", "повтори", "помедленнее",
    "stop", "wait", "hold", "cancel", "no", "quiet",
})

#: Trailing Russian connectors that indicate the speaker paused mid-thought.
CONTINUATION_TAILS: frozenset[str] = frozenset({
    "и", "но", "а", "или", "что", "чтобы", "чтоб", "если",
    "когда", "потому", "который", "которая", "которые", "где",
    "куда", "откуда", "зачем", "почему", "как", "по", "для",
    "в", "во", "на", "с", "со", "к", "ко", "о", "об", "про",
    "из", "от", "до", "при", "между", "через", "после", "перед",
    "ээ", "эээ", "мм", "ммм", "ну", "типа", "короче", "значит",
})


def tokenize_words(text: str) -> list[str]:
    """Extract normalized lowercase words (preserving Cyrillic ё/е distinctions)."""
    return [m.group(0).lower() for m in _WORD_RE.finditer(text or "")]


def classify_barge_in(
    text: str,
    *,
    duration_s: float,
    backchannel_max_s: float = 0.75,
    max_backchannel_words: int = 2,
) -> BargeInAction:
    """Distinguish a brief backchannel from a real barge-in interrupt.

    Critical rule (handles "да, подожди" / "угу, стоп"):
    1. Any explicit interrupt/steering/question token -> INTERRUPT immediately.
    2. Empty transcript while speech is short -> DUCK (wait for ASR or duration).
    3. Long speech (> backchannel_max_s) or > 2 words -> INTERRUPT.
    4. Short 1–2 word utterance made solely of backchannel tokens -> BACKCHANNEL.
    5. Any other substantive word (e.g. a topic name like "релиз") -> INTERRUPT.
    """
    words = tokenize_words(text)
    if any(w in INTERRUPT_TOKENS for w in words):
        return BargeInAction.INTERRUPT
    if not words:
        if duration_s > backchannel_max_s:
            return BargeInAction.INTERRUPT
        return BargeInAction.DUCK
    if duration_s > backchannel_max_s or len(words) > max_backchannel_words:
        return BargeInAction.INTERRUPT
    if all(w in BACKCHANNEL_TOKENS for w in words):
        return BargeInAction.BACKCHANNEL
    return BargeInAction.INTERRUPT


@dataclasses.dataclass
class EchoGateDecision:
    """Outcome of the echo-awareness gate for an incoming mic frame."""

    is_user_speech: bool
    reason: str
    mic_rms: float
    ref_rms: float


class EchoGuard:
    """Honest echo gate paired with real AEC modes.

    - ``voice_processing_io`` / ``headphones``: trusts acoustic isolation or OS
      hardware AEC and passes VAD speech directly for true full-duplex barge-in.
    - ``echo_guard`` (speakers without hardware AEC): compares mic RMS against
      an exponentially smoothed playback reference level so self-echo below
      ``barge_in_ratio * ref_rms`` is rejected, while noticeably louder close-mic
      human speech can still interrupt. Clearly NOT a substitute for real AEC.
    """

    def __init__(
        self,
        *,
        mode: str = "headphones",
        barge_in_ratio: float = 1.6,
        min_speech_rms: float = 0.015,
        tail_hold_s: float = 0.18,
    ) -> None:
        self.mode = mode
        self.barge_in_ratio = float(barge_in_ratio)
        self.min_speech_rms = float(min_speech_rms)
        self.tail_hold_s = float(tail_hold_s)
        self._ref_rms: float = 0.0
        self._last_playback_ts: float | None = None
        self._lock = threading.Lock()

    def note_playback_frame(self, samples: np.ndarray | None = None, *, rms: float | None = None, now: float | None = None) -> None:
        """Record reference playback energy for the echo-guard fallback mode."""
        t = time.monotonic() if now is None else float(now)
        if rms is not None:
            level = max(0.0, float(rms))
        elif samples is not None and samples.size > 0:
            arr = np.asarray(samples, dtype=np.float32)
            level = float(np.sqrt(np.mean(arr * arr)))
        else:
            level = 0.0
        with self._lock:
            self._ref_rms = max(level, self._ref_rms * 0.7)
            if level > 1e-4:
                self._last_playback_ts = t

    def clear_playback(self) -> None:
        with self._lock:
            self._ref_rms = 0.0

    def evaluate(
        self,
        *,
        mic_rms: float,
        vad_speech: bool,
        assistant_speaking: bool,
        now: float | None = None,
    ) -> EchoGateDecision:
        t = time.monotonic() if now is None else float(now)
        mic_rms = max(0.0, float(mic_rms))
        with self._lock:
            ref = self._ref_rms
            in_tail = (
                self._last_playback_ts is not None
                and (t - self._last_playback_ts) <= self.tail_hold_s
            )
        if not vad_speech:
            return EchoGateDecision(False, "vad_silence", mic_rms, ref)
        if not assistant_speaking and not in_tail:
            return EchoGateDecision(True, "assistant_silent", mic_rms, ref)
        if self.mode in ("headphones", "voice_processing_io"):
            return EchoGateDecision(True, f"aec_{self.mode}", mic_rms, ref)
        # echo_guard fallback: require close-mic energy clearly above speaker ref.
        threshold = max(self.min_speech_rms, ref * self.barge_in_ratio)
        if mic_rms >= threshold:
            return EchoGateDecision(True, "barge_in_above_echo", mic_rms, ref)
        return EchoGateDecision(False, "suppressed_self_echo", mic_rms, ref)


@dataclasses.dataclass(frozen=True)
class PartialUpdate:
    """Result of feeding a streaming ASR partial hypothesis."""

    committed: str
    unstable: str
    full_text: str
    revised: bool
    stable_s: float


class PartialTranscriptStabilizer:
    """Tracks streaming ASR partial hypotheses and mid-utterance self-corrections.

    Streaming ASR (or sliding-window GigaAM) frequently revises the last 1–2
    words as acoustic context grows. This stabilizer keeps a monotonic committed
    prefix (words unchanged across two consecutive updates) while exposing the
    live full hypothesis and revision flag so downstream turn/barge-in logic can
    react quickly without freezing on a misheard tail word.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._prev_words: list[str] = []
        self._committed_words: list[str] = []
        self._full_text: str = ""
        self._last_change_ts: float = self._clock()

    def reset(self) -> None:
        self._prev_words = []
        self._committed_words = []
        self._full_text = ""
        self._last_change_ts = self._clock()

    def update(self, hypothesis: str, *, now: float | None = None) -> PartialUpdate:
        t = self._clock() if now is None else float(now)
        cleaned = " ".join((hypothesis or "").split())
        words = cleaned.split(" ") if cleaned else []

        common = 0
        for a, b in zip(self._prev_words, words):
            if a.lower() == b.lower():
                common += 1
            else:
                break

        revised = False
        if len(self._prev_words) > 0 and common < len(self._prev_words):
            revised = True
            # If ASR self-corrected inside the committed prefix, roll back honestly.
            if common < len(self._committed_words):
                self._committed_words = words[:common]

        # Promote stable prefix words seen identically twice in a row.
        if common > len(self._committed_words):
            self._committed_words = words[:common]

        if cleaned != self._full_text:
            self._last_change_ts = t
        self._prev_words = words
        self._full_text = cleaned

        committed = " ".join(self._committed_words)
        unstable = " ".join(words[len(self._committed_words):])
        return PartialUpdate(
            committed=committed,
            unstable=unstable,
            full_text=cleaned,
            revised=revised,
            stable_s=max(0.0, t - self._last_change_ts),
        )

    def finalize(self, final_text: str | None = None) -> str:
        text = " ".join((final_text if final_text is not None else self._full_text).split())
        self.reset()
        return text


@dataclasses.dataclass(frozen=True)
class TurnDecision:
    """Result of an end-of-turn check."""

    complete: bool
    confidence: float
    reason: str
    required_pause_s: float


_WHISPER_SR = 16000
_WHISPER_N_FFT = 400
_WHISPER_HOP = 160
_WHISPER_N_MELS = 80
_SMART_TURN_MAX_SECONDS = 8.0
_SLANEY_MEL_CACHE: dict[tuple[int, int, int], np.ndarray] = {}


def _slaney_mel_filterbank(
    sr: int = _WHISPER_SR,
    n_fft: int = _WHISPER_N_FFT,
    n_mels: int = _WHISPER_N_MELS,
) -> np.ndarray:
    """Compute Whisper/Slaney mel filterbank in pure numpy (no transformers import)."""
    key = (sr, n_fft, n_mels)
    cached = _SLANEY_MEL_CACHE.get(key)
    if cached is not None:
        return cached

    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = float(np.log(6.4) / 27.0)

    def _hz_to_mel(hz: float) -> float:
        if hz >= min_log_hz:
            return min_log_mel + float(np.log(max(hz, 1e-12) / min_log_hz)) / logstep
        return hz / f_sp

    def _mel_to_hz(mel: np.ndarray) -> np.ndarray:
        return np.where(
            mel >= min_log_mel,
            min_log_hz * np.exp(logstep * (mel - min_log_mel)),
            f_sp * mel,
        )

    n_freqs = n_fft // 2 + 1
    fft_freqs = np.linspace(0.0, sr / 2.0, n_freqs, dtype=np.float64)
    mel_pts = np.linspace(_hz_to_mel(0.0), _hz_to_mel(sr / 2.0), n_mels + 2, dtype=np.float64)
    hz_pts = _mel_to_hz(mel_pts)
    f_diff = np.diff(hz_pts)
    ramps = hz_pts[:, None] - fft_freqs[None, :]
    weights = np.zeros((n_mels, n_freqs), dtype=np.float64)
    for idx in range(n_mels):
        lower = -ramps[idx] / f_diff[idx]
        upper = ramps[idx + 2] / f_diff[idx + 1]
        weights[idx] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / (hz_pts[2 : n_mels + 2] - hz_pts[:n_mels])
    weights *= enorm[:, None]
    _SLANEY_MEL_CACHE[key] = weights
    return weights


def extract_whisper_mel_features(
    audio_16k: np.ndarray,
    *,
    max_seconds: float = _SMART_TURN_MAX_SECONDS,
    n_mels: int = _WHISPER_N_MELS,
    do_normalize: bool = True,
) -> np.ndarray:
    """Convert 16 kHz mono audio into Smart Turn v3.2 Whisper log-Mel tensor ``(1, 80, 800)``.

    Matches ``pipecat-ai/smart-turn`` preprocessing: truncates to the LAST ``max_seconds``
    (default 8 s), left-pads with zeros so end-of-turn intonation stays right-aligned,
    applies zero-mean unit-variance waveform normalization (``do_normalize=True``),
    and computes Whisper's 80-bin Slaney log-Mel spectrogram in pure numpy.
    """
    n_samples = max(_WHISPER_N_FFT, int(round(float(max_seconds) * _WHISPER_SR)))
    arr = np.asarray(audio_16k, dtype=np.float32).ravel()
    if arr.size == 0:
        arr = np.zeros(n_samples, dtype=np.float32)
    else:
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
        if arr.size > n_samples:
            arr = arr[-n_samples:]
        elif arr.size < n_samples:
            arr = np.pad(arr, (n_samples - arr.size, 0), mode="constant")

    if do_normalize:
        mean = float(np.mean(arr))
        var = float(np.var(arr))
        arr = ((arr - mean) / float(np.sqrt(var + 1e-7))).astype(np.float32)

    window = np.hanning(_WHISPER_N_FFT + 1)[:-1].astype(np.float64)
    padded = np.pad(arr.astype(np.float64), (_WHISPER_N_FFT // 2, _WHISPER_N_FFT // 2), mode="reflect")
    n_frames = 1 + (padded.size - _WHISPER_N_FFT) // _WHISPER_HOP
    strides = (padded.strides[0] * _WHISPER_HOP, padded.strides[0])
    frames = np.lib.stride_tricks.as_strided(padded, shape=(n_frames, _WHISPER_N_FFT), strides=strides)
    stft = np.fft.rfft(frames * window, axis=1)
    magnitudes = (np.abs(stft[:-1]) ** 2).T
    mel = _slaney_mel_filterbank(_WHISPER_SR, _WHISPER_N_FFT, n_mels) @ magnitudes
    log_spec = np.log10(np.maximum(mel, 1e-10))
    log_spec = np.maximum(log_spec, float(log_spec.max()) - 8.0)
    log_spec = (log_spec + 4.0) / 4.0
    return log_spec.astype(np.float32)[None, :, :]


class EndOfTurnDetector:
    """Adaptive Russian End-of-Turn detector with optional local Smart Turn v3 ONNX.

    Never downloads weights from the network. When ``smart_turn_model`` points
    to an existing local ONNX file (e.g. ``models/voice/smart-turn-v3.2-cpu.onnx``),
    it extracts Whisper 80-bin log-Mel features ``(1, 80, 800)`` (or raw 2D waveforms
    for custom 1D test models) and scores turn completion; otherwise it uses Silero VAD
    silence duration combined with Russian prosodic/syntactic continuation heuristics.
    """

    def __init__(
        self,
        *,
        base_pause_s: float = 0.42,
        continuation_pause_s: float = 0.85,
        smart_turn_model: str = "",
        smart_turn_threshold: float = 0.55,
    ) -> None:
        self.base_pause_s = float(base_pause_s)
        self.continuation_pause_s = float(continuation_pause_s)
        self.smart_turn_threshold = float(smart_turn_threshold)
        self._onnx_session = None
        # Button-driven turns never need the optional model. Defer loading until there is real input.
        self._onnx_path = pathlib.Path(smart_turn_model) if smart_turn_model else None
        self._load_attempted = False

    def _try_load_onnx(self, path: pathlib.Path) -> None:
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.inter_op_num_threads = 1
            self._onnx_session = ort.InferenceSession(
                str(path), sess_options=opts, providers=["CPUExecutionProvider"]
            )
            self._onnx_path = path
        except Exception:  # noqa: BLE001 — optional accelerator degrades to prosody rules
            self._onnx_session = None
            self._onnx_path = None

    @property
    def smart_turn_configured(self) -> bool:
        """True when a local Smart Turn ONNX file is configured and present (does not load weights)."""
        return self._onnx_path is not None and self._onnx_path.is_file()

    @property
    def has_smart_turn(self) -> bool:
        return self._onnx_session is not None

    def _prepare_onnx_input(self, inp: object, audio_16k: np.ndarray) -> np.ndarray:
        shape = getattr(inp, "shape", None) or ()
        if len(shape) == 3:
            n_mels = shape[1] if isinstance(shape[1], int) and shape[1] > 0 else _WHISPER_N_MELS
            n_frames = shape[2] if isinstance(shape[2], int) and shape[2] > 0 else 800
            max_sec = (n_frames * _WHISPER_HOP) / _WHISPER_SR
            feats = extract_whisper_mel_features(audio_16k, max_seconds=max_sec, n_mels=n_mels)
            if feats.shape[2] > n_frames:
                feats = feats[:, :, -n_frames:]
            elif feats.shape[2] < n_frames:
                feats = np.pad(feats, ((0, 0), (0, 0), (n_frames - feats.shape[2], 0)), mode="constant")
            return feats
        return np.asarray(audio_16k, dtype=np.float32).reshape(1, -1)

    def _required_pause(self, partial_text: str) -> tuple[float, str]:
        stripped = (partial_text or "").strip()
        if not stripped:
            return self.base_pause_s, "empty_text"
        if stripped.endswith(("?", "!", ".")):
            return max(0.28, self.base_pause_s * 0.85), "terminal_punctuation"
        if stripped.endswith((",", "—", "-", ":")):
            return self.continuation_pause_s, "trailing_comma_or_dash"
        words = tokenize_words(stripped)
        if words and words[-1] in CONTINUATION_TAILS:
            return self.continuation_pause_s, "russian_continuation_tail"
        return self.base_pause_s, "default_pause"

    def check(
        self,
        *,
        silence_s: float,
        partial_text: str = "",
        audio_16k: np.ndarray | None = None,
    ) -> TurnDecision:
        silence_s = max(0.0, float(silence_s))
        req_pause, reason = self._required_pause(partial_text)

        # Optional local Smart Turn v3 ONNX check when audio is provided.
        if audio_16k is not None and audio_16k.size >= 1600 and not self._load_attempted:
            self._load_attempted = True
            if self._onnx_path is not None and self._onnx_path.is_file():
                self._try_load_onnx(self._onnx_path)
        if self._onnx_session is not None and audio_16k is not None and audio_16k.size >= 1600:
            try:
                inp = self._onnx_session.get_inputs()[0]
                arr = self._prepare_onnx_input(inp, audio_16k)
                out = self._onnx_session.run(None, {inp.name: arr})
                if not isinstance(out, (list, tuple)) or len(out) != 1:
                    raise ValueError("expected single smart turn output tensor")
                raw_out = np.ravel(out[0])
                if raw_out.size != 1:
                    raise ValueError("expected scalar smart turn output")
                raw = raw_out[0]
                if isinstance(raw, (bool, np.bool_)) or not isinstance(
                    raw, (int, float, np.integer, np.floating)
                ):
                    raise ValueError("non-numeric smart turn score")
                prob = float(raw)
                if not np.isfinite(prob) or prob < 0.0 or prob > 1.0:
                    raise ValueError("out-of-range smart turn score")
                if prob >= self.smart_turn_threshold and silence_s >= 0.20:
                    return TurnDecision(True, prob, "smart_turn_onnx", 0.20)
                if silence_s < self.continuation_pause_s:
                    return TurnDecision(False, prob, "smart_turn_incomplete", self.continuation_pause_s)
            except Exception:  # noqa: BLE001 — fallback cleanly to deterministic pause rule
                pass

        if silence_s >= req_pause:
            conf = 0.9 if reason == "terminal_punctuation" else 0.75
            return TurnDecision(True, conf, reason, req_pause)
        return TurnDecision(False, 0.2, f"waiting_{reason}", req_pause)


@dataclasses.dataclass(frozen=True)
class Transition:
    """Atomic state transition emitted by ``DuplexStateMachine``."""

    prev_state: VoiceState
    next_state: VoiceState
    epoch: int
    action: BargeInAction | None = None
    reason: str = ""


class DuplexStateMachine:
    """Thread-safe full-duplex dialogue state machine with monotonic epoching.

    Key invariants:
    - ``epoch`` increments strictly on every hard interrupt, new user turn
      commit, or meeting preemption.
    - While ``SPEAKING``, initial user voice enters ``DUCKING`` (attenuating
      playback immediately) so utterances like "да, подожди" do not slip past
      as backchannels before the second word arrives.
    - ``PAUSED_MEETING`` blocks all listening/speaking until the meeting ends
      and explicit resume is called.
    """

    def __init__(
        self,
        *,
        backchannel_max_s: float = 0.75,
        ducking_timeout_s: float = 0.85,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._state: VoiceState = VoiceState.IDLE
        self._epoch: int = 0
        self._duck_started_ts: float | None = None
        self._backchannel_max_s = float(backchannel_max_s)
        self._ducking_timeout_s = float(ducking_timeout_s)
        self._clock = clock

    @property
    def state(self) -> VoiceState:
        with self._lock:
            return self._state

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def start_listening(self) -> Transition:
        with self._lock:
            if self._state is VoiceState.PAUSED_MEETING:
                return Transition(self._state, self._state, self._epoch, reason="meeting_active")
            prev = self._state
            self._state = VoiceState.LISTENING
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, reason="user_speech_start")

    def commit_user_turn(self) -> Transition:
        """Advance epoch and enter THINKING for a finalized user utterance."""
        with self._lock:
            if self._state is VoiceState.PAUSED_MEETING:
                return Transition(self._state, self._state, self._epoch, reason="meeting_active")
            prev = self._state
            self._epoch += 1
            self._state = VoiceState.THINKING
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, reason="turn_committed")

    def start_speaking(self, epoch: int) -> Transition:
        with self._lock:
            if self._state is VoiceState.PAUSED_MEETING or epoch != self._epoch:
                return Transition(self._state, self._state, self._epoch, reason="stale_or_paused")
            prev = self._state
            self._state = VoiceState.SPEAKING
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, reason="assistant_speak")

    def finish_speaking(self, epoch: int) -> Transition:
        with self._lock:
            if epoch != self._epoch or self._state not in (VoiceState.THINKING, VoiceState.SPEAKING, VoiceState.DUCKING):
                return Transition(self._state, self._state, self._epoch, reason="stale_or_not_speaking")
            prev = self._state
            self._state = VoiceState.IDLE
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, reason="speech_complete")

    def on_speech_during_output(
        self,
        *,
        partial_text: str = "",
        speech_duration_s: float = 0.0,
        utterance_ended: bool = False,
        now: float | None = None,
    ) -> Transition:
        """Process user speech detected while SPEAKING, DUCKING, or THINKING."""
        t = self._clock() if now is None else float(now)
        with self._lock:
            prev = self._state
            if prev is VoiceState.PAUSED_MEETING:
                return Transition(prev, prev, self._epoch, reason="meeting_active")

            if prev is VoiceState.THINKING:
                # Any clear speech during thinking immediately supersedes the old turn.
                action = classify_barge_in(
                    partial_text,
                    duration_s=speech_duration_s,
                    backchannel_max_s=self._backchannel_max_s,
                )
                if action is BargeInAction.INTERRUPT:
                    self._epoch += 1
                    self._state = VoiceState.INTERRUPTED
                    return Transition(prev, self._state, self._epoch, action=action, reason="barge_in_thinking")
                return Transition(prev, prev, self._epoch, action=action, reason="thinking_non_interrupt")

            if prev not in (VoiceState.SPEAKING, VoiceState.DUCKING):
                return Transition(prev, prev, self._epoch, reason="not_speaking")

            if prev is VoiceState.SPEAKING:
                self._duck_started_ts = t

            elapsed_duck = (t - self._duck_started_ts) if self._duck_started_ts is not None else speech_duration_s
            eff_dur = max(float(speech_duration_s), max(0.0, elapsed_duck))

            action = classify_barge_in(
                partial_text,
                duration_s=eff_dur,
                backchannel_max_s=self._backchannel_max_s,
            )

            # Never prematurely classify as BACKCHANNEL while the user is still
            # speaking ("да..." might continue into "да, подожди")!
            if action is BargeInAction.BACKCHANNEL and not utterance_ended:
                if eff_dur >= self._ducking_timeout_s:
                    action = BargeInAction.INTERRUPT
                else:
                    self._state = VoiceState.DUCKING
                    return Transition(prev, VoiceState.DUCKING, self._epoch, action=BargeInAction.DUCK, reason="duck_wait_end")

            if action is BargeInAction.DUCK:
                if utterance_ended and not tokenize_words(partial_text) and eff_dur <= self._backchannel_max_s:
                    # Short completed acoustic blip with empty ASR -> resume speaking cleanly.
                    self._state = VoiceState.SPEAKING
                    self._duck_started_ts = None
                    return Transition(
                        prev,
                        VoiceState.SPEAKING,
                        self._epoch,
                        action=BargeInAction.BACKCHANNEL,
                        reason="empty_short_resume",
                    )
                if eff_dur >= self._ducking_timeout_s:
                    action = BargeInAction.INTERRUPT
                else:
                    self._state = VoiceState.DUCKING
                    return Transition(prev, VoiceState.DUCKING, self._epoch, action=BargeInAction.DUCK, reason="duck_pending")

            if action is BargeInAction.BACKCHANNEL:
                # Utterance ended short and purely as a backchannel -> resume speaking!
                self._state = VoiceState.SPEAKING
                self._duck_started_ts = None
                return Transition(prev, VoiceState.SPEAKING, self._epoch, action=BargeInAction.BACKCHANNEL, reason="backchannel_resume")

            # Hard INTERRUPT: advance epoch immediately and drop output.
            self._epoch += 1
            self._state = VoiceState.INTERRUPTED
            self._duck_started_ts = None
            return Transition(prev, VoiceState.INTERRUPTED, self._epoch, action=BargeInAction.INTERRUPT, reason="hard_interrupt")

    def resume_ducking(self) -> Transition:
        """Resume full-volume speaking when a short acoustic backchannel ends in silence.

        Only transitions ``DUCKING -> SPEAKING`` and can never escalate into ``INTERRUPT``.
        """
        with self._lock:
            prev = self._state
            if prev is not VoiceState.DUCKING:
                return Transition(prev, prev, self._epoch, reason="not_ducking")
            self._state = VoiceState.SPEAKING
            self._duck_started_ts = None
            return Transition(
                prev,
                VoiceState.SPEAKING,
                self._epoch,
                action=BargeInAction.BACKCHANNEL,
                reason="backchannel_resume",
            )

    def force_interrupt(self, reason: str = "manual_interrupt") -> Transition:
        with self._lock:
            prev = self._state
            if prev is VoiceState.PAUSED_MEETING:
                return Transition(prev, prev, self._epoch, reason="meeting_active")
            self._epoch += 1
            self._state = VoiceState.INTERRUPTED
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, action=BargeInAction.INTERRUPT, reason=reason)

    def pause_for_meeting(self, reason: str = "live_meeting_active") -> Transition:
        """Immediately preempt voice mode when a live meeting starts or signal fails."""
        with self._lock:
            prev = self._state
            self._epoch += 1
            self._state = VoiceState.PAUSED_MEETING
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, action=BargeInAction.INTERRUPT, reason=reason)

    def resume_after_meeting(self) -> Transition:
        with self._lock:
            prev = self._state
            if prev is not VoiceState.PAUSED_MEETING:
                return Transition(prev, prev, self._epoch, reason="not_paused")
            self._state = VoiceState.IDLE
            self._duck_started_ts = None
            return Transition(prev, self._state, self._epoch, reason="meeting_ended")
