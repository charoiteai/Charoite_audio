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


class EndOfTurnDetector:
    """Adaptive Russian End-of-Turn detector with optional local Smart Turn v3 ONNX.

    Never downloads weights from the network. When ``smart_turn_model`` points
    to an existing local ONNX file (e.g. ``models/voice/smart_turn_v3.onnx``),
    it can score raw 16 kHz audio; otherwise it uses Silero VAD silence duration
    combined with Russian prosodic/syntactic continuation heuristics.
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

            self._onnx_session = ort.InferenceSession(
                str(path), providers=["CPUExecutionProvider"]
            )
            self._onnx_path = path
        except Exception:  # noqa: BLE001 — optional accelerator degrades to prosody rules
            self._onnx_session = None
            self._onnx_path = None

    @property
    def has_smart_turn(self) -> bool:
        return self._onnx_session is not None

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
                arr = np.asarray(audio_16k, dtype=np.float32).reshape(1, -1)
                out = self._onnx_session.run(None, {inp.name: arr})
                prob = float(np.ravel(out[0])[0])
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
