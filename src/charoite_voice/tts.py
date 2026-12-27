"""Single-owner atomic audio output & pluggable streaming Russian TTS backends.

Eliminates TOCTOU races and lock-inversion stalls:
- ``SpeechOutput`` separates ``_state_lock`` (microsecond lock for epoch,
  meeting pause, and ducking flags) from ``_playback_lock`` (serializes
  ``stop_immediate`` and ``start_prepared`` so a new handle NEVER starts while
  a previous handle is still stopping).
- Slow synthesis (e.g. HTTP POST to local Qwen3-TTS / ONNX) runs in ``prepare``
  OUTSIDE both locks so ``interrupt()`` and ``MeetingGuard`` never block waiting
  on synthesis, and epoch/pause/cancel are re-verified atomically right before
  starting playback.
"""
from __future__ import annotations

import dataclasses
import datetime
import math
import pathlib
import re
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from typing import Any, Protocol

import requests

import privacy
from charoite_voice.config import validate_loopback_url
from charoite_voice.meeting import _speech_lock


_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_ISO_DAY = re.compile(r"(?<![\w/-])\d{4}-\d{2}-\d{2}(?![\w/-])")


# Digits in dates are ambiguous for the local synthesizers. These are the
# ordinals needed for a day of the month and the last two digits of a year.
_ORDINAL = (
    "", "первое", "второе", "третье", "четвёртое", "пятое", "шестое", "седьмое",
    "восьмое", "девятое", "десятое", "одиннадцатое", "двенадцатое", "тринадцатое",
    "четырнадцатое", "пятнадцатое", "шестнадцатое", "семнадцатое", "восемнадцатое", "девятнадцатое",
)
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_ROUND = (
    "", "", "двадцатое", "тридцатое", "сороковое", "пятидесятое",
    "шестидесятое", "семидесятое", "восьмидесятое", "девяностое",
)


def _ordinal(value: int, suffix: str = "") -> str:
    tens, units = divmod(value, 10)
    word = _ORDINAL[value] if value < 20 else (
        f"{_TENS[tens]} {_ORDINAL[units]}" if units else _ROUND[tens]
    )
    if not suffix:
        return word
    return (word if word.endswith("третье") else word[:-1]) + suffix


def _spoken_date(match: re.Match[str]) -> str:
    try:
        date = datetime.date.fromisoformat(match[0])
    except ValueError:
        return match[0]
    before = match.string[max(0, match.start() - 12):match.start()].lower().split()
    prep = before[-1] if before else ""
    suffix = "му" if prep in {"к", "ко"} else "го" if prep in {"от", "до", "с", "со", "после"} else ""
    day = _ordinal(date.day, suffix)
    year = str(date.year)
    if date.year == 2000:
        year = "двухтысячного"
    elif 2000 < date.year < 2100:
        year = "две тысячи " + _ordinal(date.year - 2000, "го")
    return f"{day} {_MONTHS[date.month - 1]} {year} года"


def pronunciation(text: str) -> str:
    """Keep exact dates in the transcript, but give Russian voices an unambiguous reading."""
    return _ISO_DAY.sub(_spoken_date, text.replace("«", "").replace("»", ""))


class PlaybackHandle(Protocol):
    """Control handle for one active speech utterance."""

    @property
    def started_ts(self) -> float: ...

    @property
    def stopped_confirmed(self) -> bool: ...

    def wait(self, timeout: float | None = None) -> bool: ...

    def set_ducked(self, ducked: bool) -> None: ...

    def stop_immediate(self) -> None: ...


class TTSBackend(Protocol):
    """Pluggable low-latency two-phase TTS backend."""

    name: str

    def prepare(self, text: str, *, cancel_event: threading.Event | None = None) -> Any: ...

    def start_prepared(self, prepared: Any, *, ducked: bool = False) -> PlaybackHandle: ...


@dataclasses.dataclass(frozen=True)
class SpeakResult:
    """Outcome of a single ``SpeechOutput.speak`` call."""

    spoken: bool
    interrupted: bool
    reason: str
    epoch: int
    first_audio_ts: float | None = None
    finished_ts: float | None = None


class _MacOSSayHandle:
    """Subprocess handle for macOS built-in ``say`` with <=40 ms hard stop."""

    def __init__(self, proc: subprocess.Popen, started_ts: float) -> None:
        self._proc = proc
        self._started_ts = started_ts
        self._lock = threading.Lock()
        self._stopped = False

    @property
    def started_ts(self) -> float:
        return self._started_ts

    @property
    def stopped_confirmed(self) -> bool:
        return self._proc.poll() is not None

    def check_started(self) -> None:
        status = self._proc.poll()
        if status is not None and status != 0 and not self._stopped:
            raise RuntimeError("speech process failed")

    def wait(self, timeout: float | None = None) -> bool:
        try:
            status = self._proc.wait(timeout=timeout)
            if status and not self._stopped:
                raise RuntimeError("speech process failed")
            return True
        except subprocess.TimeoutExpired:
            return False

    def set_ducked(self, ducked: bool) -> None:
        _ = ducked

    def stop_immediate(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            proc = self._proc
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.04)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=0.2)
            except OSError:
                pass
        except OSError:
            pass


class MacOSSayBackend:
    """Zero-dependency built-in Russian TTS on macOS (e.g., ``Milena``).

    Feeds spoken text strictly over ``stdin`` (``say -f -``) so text beginning
    with ``-f`` / ``-o`` can never be parsed as CLI flags.
    """

    name = "macos_say"

    def __init__(self, *, voice: str = "Milena", rate: int = 195, output_aiff: str = "",
                 data_root: pathlib.Path | None = None) -> None:
        if not isinstance(voice, str):
            raise ValueError(f"invalid macOS say voice: {voice!r}")
        v = voice.strip()
        if not v or v.startswith("-") or any(c in v for c in ("\x00", "\r", "\n")):
            raise ValueError(f"invalid macOS say voice: {voice!r}")
        if isinstance(rate, bool) or not isinstance(rate, int) or rate < 80 or rate > 600:
            raise ValueError(f"invalid macOS say rate: {rate!r}")
        if not isinstance(output_aiff, str):
            raise ValueError(f"invalid macOS say output_aiff: {output_aiff!r}")
        aiff = output_aiff.strip()
        if aiff and (aiff.startswith("-") or any(c in aiff for c in ("\x00", "\r", "\n"))):
            raise ValueError(f"invalid macOS say output_aiff: {output_aiff!r}")
        self.voice = v
        self.rate = rate
        self.output_aiff = aiff
        self.data_root = data_root

    def prepare(self, text: str, *, cancel_event: threading.Event | None = None) -> str | None:
        if cancel_event is not None and cancel_event.is_set():
            return None
        return text

    def start_prepared(self, prepared: str, *, ducked: bool = False) -> PlaybackHandle:
        _ = ducked
        cmd = ["say", "-v", self.voice, "-r", str(self.rate)]
        if self.output_aiff:
            cmd.extend(["-o", self.output_aiff])
        cmd.extend(["-f", "-"])
        t0 = time.monotonic()
        with _speech_lock(self.data_root) as inherited:
            proc = subprocess.Popen(
                cmd,
                shell=False,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                pass_fds=inherited,
            )
        if proc.stdin is not None:
            try:
                proc.stdin.write((prepared + "\n").encode("utf-8"))
                proc.stdin.close()
            except OSError:
                pass
        return _MacOSSayHandle(proc, t0)


class _PCMPlaybackHandle:
    """PCM audio playback handle backed by ``sounddevice`` with immediate abort."""

    # If PortAudio can confirm neither abort nor close, keep the stream, its
    # callback and its shared lock alive until the voice process exits. A second
    # stream cannot safely be started on a device in this state.
    _unconfirmed: _PCMPlaybackHandle | None = None

    def __init__(
        self, pcm_bytes: bytes, samplerate: int, *, started_ts: float, data_root: pathlib.Path | None = None,
    ) -> None:
        import numpy as np
        import sounddevice as sd

        if _PCMPlaybackHandle._unconfirmed is not None:
            raise RuntimeError("audio device shutdown not confirmed")
        self._started_ts = started_ts
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._stopped = False
        self._closed = False
        self._ducked = False
        self._current_rms = 0.0
        if len(pcm_bytes) % 2 != 0:
            raise ValueError("16-bit PCM audio payload must have an even byte length")
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        self._samples = samples
        self._pos = 0

        def _cb(outdata, frames, _time_info, _status):
            with self._lock:
                if self._stopped or self._pos >= len(self._samples):
                    self._current_rms = 0.0
                    outdata.fill(0)
                    raise sd.CallbackStop()
                end = min(len(self._samples), self._pos + frames)
                chunk = self._samples[self._pos:end]
                gain = 0.2 if self._ducked else 1.0
                outdata[: len(chunk), 0] = chunk * gain
                if len(chunk) < frames:
                    outdata[len(chunk):, 0] = 0
                self._current_rms = (
                    float(np.sqrt(float(np.dot(chunk, chunk)) / len(chunk))) * gain
                    if len(chunk) else 0.0
                )
                self._pos = end
                if self._pos >= len(self._samples):
                    self._current_rms = 0.0
                    raise sd.CallbackStop()

        # No playback device is opened unless we can exclude meeting capture.
        # Keep the shared lock through device drain, cancellation and teardown.
        with ExitStack() as lease:
            lease.enter_context(_speech_lock(data_root))
            self._stream = sd.OutputStream(
                samplerate=samplerate,
                channels=1,
                dtype="float32",
                callback=_cb,
                finished_callback=self._done.set,
            )
            self._lease = lease.pop_all()
        try:
            self._stream.start()
        except Exception:
            self._close_stream()
            raise

    @property
    def started_ts(self) -> float:
        return self._started_ts

    @property
    def current_rms(self) -> float:
        with self._lock:
            return 0.0 if (self._stopped or self._closed) else self._current_rms

    @property
    def stopped_confirmed(self) -> bool:
        with self._lock:
            return _PCMPlaybackHandle._unconfirmed is None and self._closed

    def wait(self, timeout: float | None = None) -> bool:
        ok = self._done.wait(timeout=timeout)
        if ok:
            self._close_stream()
        return ok

    def set_ducked(self, ducked: bool) -> None:
        with self._lock:
            self._ducked = bool(ducked)

    def stop_immediate(self) -> None:
        self._close_stream()
        self._done.set()

    def _close_stream(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stopped = True
            self._current_rms = 0.0
            stream = self._stream
        # sounddevice ignores PortAudio errors by default. Either successful
        # operation confirms silence, as does a normal finished_callback.
        try:
            stream.abort(ignore_errors=False)
        except Exception:  # noqa: BLE001 — still try close on a failed abort
            aborted = False
        else:
            aborted = True
        try:
            stream.close(ignore_errors=False)
        except Exception:  # noqa: BLE001 — retain ownership if output may still be live
            if not aborted and not self._done.is_set():
                _PCMPlaybackHandle._unconfirmed = self
                return
        self._lease.close()


class LocalHttpTTSBackend:
    """Loopback-only OpenAI-compatible ``/v1/audio/speech`` backend (Qwen3-TTS MLX / ONNX).

    Enforces ``validate_loopback_url``, disables system proxies and redirects.
    HTTP synthesis runs in ``prepare()`` outside ``SpeechOutput`` locks and allows
    at most one in-flight HTTP request per instance via a non-blocking guard so
    repeated cancels against a stalled server fall back to text without piling up
    or blocking playback/cancellation.
    """

    name = "local_http"

    def __init__(
        self,
        *,
        base_url: str,
        model: str = "qwen3-tts",
        voice: str = "ru",
        samplerate: int = 24000,
        timeout_s: float = 20.0,
        session: requests.Session | None = None,
        data_root: pathlib.Path | None = None,
    ) -> None:
        self.data_root = data_root
        self.base_url = validate_loopback_url(base_url, field_name="voice.tts_url")
        if not isinstance(model, str) or not model.strip() or "\x00" in model:
            raise ValueError(f"invalid local TTS model: {model!r}")
        if not isinstance(voice, str) or not voice.strip() or "\x00" in voice:
            raise ValueError(f"invalid local TTS voice: {voice!r}")
        if isinstance(samplerate, bool) or not isinstance(samplerate, int) or samplerate <= 0:
            raise ValueError(f"invalid local TTS samplerate: {samplerate!r}")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"invalid local TTS timeout_s: {timeout_s!r}")
        to = float(timeout_s)
        if not math.isfinite(to) or to <= 0.0 or to > 120.0:
            raise ValueError(f"invalid local TTS timeout_s: {timeout_s!r}")
        self.model = model.strip()
        self.voice = voice.strip()
        self.samplerate = samplerate
        self.timeout_s = to
        self._session = session
        self._inflight_lock = threading.Lock()

    def synthesize_pcm(self, text: str, *, cancel_event: threading.Event | None = None) -> bytes:
        """Fetch raw 16-bit mono PCM strictly from the loopback TTS endpoint."""
        safe_base = validate_loopback_url(self.base_url, field_name="voice.tts_url")
        if not self._inflight_lock.acquire(blocking=False):
            raise RuntimeError("local TTS busy")
        try:
            url = f"{safe_base}/v1/audio/speech"
            payload: dict[str, str | float] = {
                "model": self.model,
                "voice": self.voice,
                "input": text,
                "response_format": "pcm",
            }
            if self.model.lower().startswith("mlx-community/qwen3-tts-"):
                payload["lang_code"] = "russian"
                payload["temperature"] = 0.3
            timeout = (min(5.0, self.timeout_s), self.timeout_s)
            if self._session is not None:
                resp = self._session.post(
                    url,
                    json=payload,
                    stream=True,
                    timeout=timeout,
                    **privacy.proxies_for(url),
                )
            else:
                resp = requests.post(
                    url,
                    json=payload,
                    stream=True,
                    timeout=timeout,
                    **privacy.proxies_for(url),
                )
            try:
                if 300 <= resp.status_code < 400:
                    raise RuntimeError(f"local TTS refused HTTP redirect ({resp.status_code})")
                if resp.status_code != 200:
                    raise RuntimeError(f"local TTS HTTP {resp.status_code}")
                pcm = bytearray()
                for block in resp.iter_content(chunk_size=16384):
                    if cancel_event is not None and cancel_event.is_set():
                        return b""
                    pcm.extend(block)
                    if len(pcm) > self.samplerate * 120:  # 60 s, mono 16-bit
                        raise ValueError("PCM payload too large")
                if not pcm or len(pcm) % 2 or pcm.startswith(b"RIFF"):
                    raise ValueError("expected raw 16-bit PCM")
                return bytes(pcm)
            finally:
                resp.close()
        finally:
            self._inflight_lock.release()

    def prepare(self, text: str, *, cancel_event: threading.Event | None = None) -> bytes | None:
        if cancel_event is not None and cancel_event.is_set():
            return None
        pcm = self.synthesize_pcm(text, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return None
        return pcm

    def start_prepared(self, prepared: bytes, *, ducked: bool = False) -> PlaybackHandle:
        t0 = time.monotonic()
        handle = _PCMPlaybackHandle(prepared, self.samplerate, started_ts=t0, data_root=self.data_root)
        if ducked:
            handle.set_ducked(True)
        return handle


class _NullPlaybackHandle:
    """Deterministic playback handle for tests and headless benchmarks."""

    def __init__(
        self,
        text: str,
        *,
        duration_s: float,
        started_ts: float,
        stop_delay_s: float = 0.0,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.text = text
        self._duration_s = max(0.0, float(duration_s))
        self._started_ts = started_ts
        self._deadline = time.monotonic() + self._duration_s
        self._stop_delay_s = max(0.0, float(stop_delay_s))
        self._on_stop = on_stop
        self._stop_ev = threading.Event()
        self.ducked = False
        self.stopped = False
        self.active = True

    @property
    def started_ts(self) -> float:
        return self._started_ts

    @property
    def stopped_confirmed(self) -> bool:
        return self.stopped and not self.active

    def wait(self, timeout: float | None = None) -> bool:
        if self._duration_s > 0.0 and not self._stop_ev.is_set():
            remaining = max(0.0, self._deadline - time.monotonic())
            if remaining > 0.0:
                wait_for = remaining if timeout is None else min(remaining, max(0.0, float(timeout)))
                if not self._stop_ev.wait(timeout=wait_for) and timeout is not None and time.monotonic() < self._deadline:
                    return False
        self.active = False
        return True

    def set_ducked(self, ducked: bool) -> None:
        self.ducked = bool(ducked)

    def stop_immediate(self) -> None:
        if self._stop_delay_s > 0.0:
            time.sleep(self._stop_delay_s)
        self.stopped = True
        self.active = False
        self._stop_ev.set()
        if self._on_stop is not None:
            self._on_stop()


class NullTTSBackend:
    """Headless TTS backend recording every spoken utterance, overlap, and stop event."""

    name = "null"

    def __init__(
        self,
        *,
        char_duration_s: float = 0.0,
        simulate_audible: bool = False,
        prepare_hook: Callable[[str], None] | None = None,
        stop_delay_s: float = 0.0,
        on_start: Callable[[str], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.char_duration_s = float(char_duration_s)
        self.is_audible = bool(simulate_audible)
        self.prepare_hook = prepare_hook
        self.stop_delay_s = float(stop_delay_s)
        self._on_start = on_start
        self._on_stop = on_stop
        self._clock = clock
        self.spoken_texts: list[str] = []
        self.duck_events: list[bool] = []
        self.stop_count = 0
        self.overlap_detected = False
        self._current_live: _NullPlaybackHandle | None = None

    def prepare(self, text: str, *, cancel_event: threading.Event | None = None) -> str | None:
        if self.prepare_hook is not None:
            self.prepare_hook(text)
        if cancel_event is not None and cancel_event.is_set():
            return None
        return text

    def start_prepared(self, prepared: str, *, ducked: bool = False) -> PlaybackHandle:
        if self._current_live is not None and self._current_live.active:
            self.overlap_detected = True
        self.spoken_texts.append(prepared)
        if self._on_start is not None:
            self._on_start(prepared)
        t0 = self._clock()
        dur = len(prepared) * self.char_duration_s

        def _note_stop() -> None:
            self.stop_count += 1
            if self._on_stop is not None:
                self._on_stop()

        handle = _NullPlaybackHandle(
            prepared,
            duration_s=dur,
            started_ts=t0,
            stop_delay_s=self.stop_delay_s,
            on_stop=_note_stop,
        )
        self._current_live = handle
        if ducked:
            handle.set_ducked(True)
            self.duck_events.append(True)
        return handle


class SpeechOutput:
    """Sole atomic owner of audio playback, epoch gating, ducking, and hard stop.

    Lock ordering (strictly acyclic): ``_playback_lock`` -> ``_state_lock``
    (or ``_state_lock`` alone). ``prepare()`` runs outside both locks so
    emergency interrupts and live-meeting pauses never wait for slow synthesis.
    """

    def __init__(
        self,
        backend: TTSBackend,
        *,
        on_playback_state: Callable[[bool, float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._backend = backend
        self._on_playback_state = on_playback_state
        self._clock = clock
        self._state_lock = threading.Lock()
        self._playback_lock = threading.Lock()
        self._epoch: int = 0
        self._paused_for_meeting: bool = False
        self._ducked: bool = False
        self._active_handle: PlaybackHandle | None = None
        self._last_interrupt_confirmed: bool = True
        self._last_silence_ts: float | None = None
        self._last_barge_in_to_silence_ms: float | None = None

    @property
    def epoch(self) -> int:
        with self._state_lock:
            return self._epoch

    @property
    def backend_name(self) -> str:
        return str(getattr(self._backend, "name", ""))

    @property
    def is_audible(self) -> bool:
        return bool(getattr(self._backend, "is_audible", self.backend_name != "null"))

    @property
    def is_speaking(self) -> bool:
        with self._state_lock:
            return self._active_handle is not None

    @property
    def last_barge_in_to_silence_ms(self) -> float | None:
        with self._state_lock:
            return self._last_barge_in_to_silence_ms

    @property
    def last_interrupt_confirmed(self) -> bool:
        with self._state_lock:
            return self._last_interrupt_confirmed and _PCMPlaybackHandle._unconfirmed is None

    def sync_epoch(self, epoch: int) -> None:
        """Monotonically advance output epoch to match the duplex state machine."""
        with self._state_lock:
            if epoch > self._epoch:
                self._epoch = epoch
                self._ducked = False

    def set_meeting_paused(self, paused: bool) -> float | None:
        """Pause (with immediate hard stop) or resume output around live meetings."""
        if paused:
            return self.interrupt(new_epoch=None, pause_for_meeting=True)
        with self._state_lock:
            self._paused_for_meeting = False
        return None

    def duck(self, epoch: int) -> bool:
        """Attenuate active playback while classifying a potential barge-in."""
        with self._state_lock:
            if epoch != self._epoch or self._paused_for_meeting:
                return False
            self._ducked = True
            handle = self._active_handle
        if handle is not None:
            handle.set_ducked(True)
        return True

    def resume_from_duck(self, epoch: int) -> bool:
        with self._state_lock:
            if epoch != self._epoch or self._paused_for_meeting:
                return False
            self._ducked = False
            handle = self._active_handle
        if handle is not None:
            handle.set_ducked(False)
        return True

    def _stop_locked(self, handle: PlaybackHandle) -> None:
        """Hold _playback_lock. A failed stop stays unsafe even after detaching the handle."""
        confirmed = False
        try:
            handle.stop_immediate()
            confirmed = getattr(handle, "stopped_confirmed", False) is True
        except Exception:  # noqa: BLE001 — fail closed without leaking backend details
            pass
        if not confirmed:
            with self._state_lock:
                self._last_interrupt_confirmed = False

    def interrupt(
        self,
        new_epoch: int | None = None,
        *,
        pause_for_meeting: bool = False,
    ) -> float:
        """Atomically advance epoch, serialize hard stop under playback lock, and return silence ms."""
        t0 = self._clock()
        # Step 1: immediately fence epoch & meeting pause under _state_lock (never waits on I/O).
        with self._state_lock:
            if pause_for_meeting:
                self._paused_for_meeting = True
            if new_epoch is None:
                self._epoch += 1
            else:
                self._epoch = max(self._epoch + 1, int(new_epoch))
            self._ducked = False

        # Step 2: serialize stop_immediate() under _playback_lock so no newer
        # speak() can start audio before the interrupted handle is fully silent.
        with self._playback_lock:
            with self._state_lock:
                handle = self._active_handle
                self._active_handle = None
            if handle is not None:
                self._stop_locked(handle)
        if self._on_playback_state is not None:
            self._on_playback_state(False, 0.0)

        t_silent = self._clock()
        silence_ms = round(max(0.0, (t_silent - t0) * 1000.0), 3)
        with self._state_lock:
            self._last_silence_ts = t_silent
            self._last_barge_in_to_silence_ms = silence_ms
        return silence_ms

    def prepare_text(
        self,
        epoch: int,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, Any] | None:
        """Normalize text and run ``backend.prepare`` outside locks if epoch is still current."""
        clean = pronunciation(text or "").strip()
        if not clean:
            return None
        if cancel_event is not None and cancel_event.is_set():
            return None
        with self._state_lock:
            if self._paused_for_meeting or epoch != self._epoch:
                return None
        prepared = self._backend.prepare(clean, cancel_event=cancel_event)
        if prepared is None or (cancel_event is not None and cancel_event.is_set()):
            return None
        return clean, prepared

    def speak_prepared(
        self,
        epoch: int,
        prepared: Any,
        *,
        cancel_event: threading.Event | None = None,
        meeting_probe: Callable[[], bool] | None = None,
        on_level: Callable[[float], None] | None = None,
        on_speaking_change: Callable[[bool], None] | None = None,
        level_interval_s: float = 0.065,
    ) -> SpeakResult:
        """Start an already-prepared utterance atomically under ``_playback_lock``."""
        if prepared is None or (cancel_event is not None and cancel_event.is_set()):
            return SpeakResult(False, True, "cancelled_during_prepare", epoch)

        if meeting_probe is not None and meeting_probe():
            return SpeakResult(False, False, "paused_for_meeting", epoch)

        # Phase 2: re-check epoch/pause and start playback atomically under _playback_lock.
        with self._playback_lock:
            with self._state_lock:
                if self._paused_for_meeting:
                    return SpeakResult(False, False, "paused_for_meeting", epoch)
                if epoch != self._epoch or (cancel_event is not None and cancel_event.is_set()):
                    return SpeakResult(False, False, "stale_epoch", epoch)
                prev = self._active_handle
                self._active_handle = None
                ducked = self._ducked
            if prev is not None:
                self._stop_locked(prev)
            if not self.last_interrupt_confirmed:
                raise RuntimeError("speech output shutdown not confirmed")
            handle = self._backend.start_prepared(prepared, ducked=ducked)
            with self._state_lock:
                # One last check in case interrupt() or cancel fired while start_prepared ran.
                if self._paused_for_meeting or epoch != self._epoch or (
                    cancel_event is not None and cancel_event.is_set()
                ):
                    late_abort = True
                else:
                    self._active_handle = handle
                    late_abort = False
                    started_ts = handle.started_ts
            if late_abort:
                self._stop_locked(handle)
                return SpeakResult(False, True, "stale_epoch", epoch)
            check_started = getattr(handle, "check_started", None)
            if callable(check_started):
                try:
                    check_started()
                except Exception:
                    with self._state_lock:
                        if self._active_handle is handle:
                            self._active_handle = None
                    self._stop_locked(handle)
                    raise
            if self._on_playback_state is not None:
                self._on_playback_state(True, 0.03 if ducked else 0.12)

        emitted_speaking = False
        completed = False
        try:
            if on_speaking_change is not None:
                on_speaking_change(True)
                emitted_speaking = True
            if on_level is not None and hasattr(handle, "current_rms"):
                poll_s = max(0.02, float(level_interval_s))
                while not handle.wait(timeout=poll_s):
                    with self._state_lock:
                        active = (
                            not self._paused_for_meeting
                            and self._epoch == epoch
                            and self._active_handle is handle
                        )
                    if not active or (cancel_event is not None and cancel_event.is_set()):
                        break
                    rms = float(getattr(handle, "current_rms", 0.0))
                    if math.isfinite(rms):
                        on_level(max(0.0, min(1.0, rms)))
                else:
                    completed = True
            else:
                handle.wait()
                completed = True
        finally:
            with self._playback_lock:
                with self._state_lock:
                    owned = self._active_handle is handle
                    if owned:
                        self._active_handle = None
                    still_speaking = self._active_handle is not None
                if owned and not completed:
                    self._stop_locked(handle)
            if emitted_speaking and on_speaking_change is not None:
                on_speaking_change(False)
            if not still_speaking and self._on_playback_state is not None:
                self._on_playback_state(False, 0.0)
        finished_ts = self._clock()
        with self._state_lock:
            interrupted = (
                self._epoch != epoch
                or self._paused_for_meeting
                or not completed
                or (cancel_event is not None and cancel_event.is_set())
            )
        return SpeakResult(
            spoken=True,
            interrupted=interrupted,
            reason="interrupted" if interrupted else "completed",
            epoch=epoch,
            first_audio_ts=started_ts,
            finished_ts=finished_ts,
        )

    def speak(
        self,
        epoch: int,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
        meeting_probe: Callable[[], bool] | None = None,
        on_level: Callable[[float], None] | None = None,
        on_speaking_change: Callable[[bool], None] | None = None,
        level_interval_s: float = 0.065,
    ) -> SpeakResult:
        """Synthesize outside locks, then atomically re-verify epoch and start playback."""
        clean = pronunciation(text or "").strip()
        if not clean:
            return SpeakResult(False, False, "empty_text", epoch)

        # Fast pre-synthesis check.
        if cancel_event is not None and cancel_event.is_set():
            return SpeakResult(False, True, "cancelled_before_prepare", epoch)
        with self._state_lock:
            if self._paused_for_meeting:
                return SpeakResult(False, False, "paused_for_meeting", epoch)
            if epoch != self._epoch:
                return SpeakResult(False, False, "stale_epoch", epoch)

        # Phase 1: prepare (e.g., HTTP PCM synthesis) OUTSIDE all locks.
        prepared = self._backend.prepare(clean, cancel_event=cancel_event)
        return self.speak_prepared(
            epoch,
            prepared,
            cancel_event=cancel_event,
            meeting_probe=meeting_probe,
            on_level=on_level,
            on_speaking_change=on_speaking_change,
            level_interval_s=level_interval_s,
        )
