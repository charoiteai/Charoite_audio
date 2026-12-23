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
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import requests

import privacy
from charoite_voice.config import validate_loopback_url


class PlaybackHandle(Protocol):
    """Control handle for one active speech utterance."""

    @property
    def started_ts(self) -> float: ...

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

    def wait(self, timeout: float | None = None) -> bool:
        try:
            self._proc.wait(timeout=timeout)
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

    def __init__(self, *, voice: str = "Milena", rate: int = 195, output_aiff: str = "") -> None:
        v = (voice or "").strip()
        if not v or v.startswith("-"):
            raise ValueError(f"invalid macOS say voice: {voice!r}")
        self.voice = v
        self.rate = int(rate)
        self.output_aiff = output_aiff

    def prepare(self, text: str, *, cancel_event: threading.Event | None = None) -> str:
        _ = cancel_event
        return text

    def start_prepared(self, prepared: str, *, ducked: bool = False) -> PlaybackHandle:
        _ = ducked
        cmd = ["say", "-v", self.voice, "-r", str(self.rate)]
        if self.output_aiff:
            cmd.extend(["-o", self.output_aiff])
        cmd.extend(["-f", "-"])
        t0 = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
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

    def __init__(self, pcm_bytes: bytes, samplerate: int, *, started_ts: float) -> None:
        import numpy as np
        import sounddevice as sd

        self._sd = sd
        self._started_ts = started_ts
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._stopped = False
        self._closed = False
        self._ducked = False
        if len(pcm_bytes) % 2 != 0:
            raise ValueError("16-bit PCM audio payload must have an even byte length")
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        self._samples = samples
        self._pos = 0

        def _cb(outdata, frames, _time_info, _status):
            with self._lock:
                if self._stopped or self._pos >= len(self._samples):
                    outdata.fill(0)
                    self._done.set()
                    raise sd.CallbackStop()
                end = min(len(self._samples), self._pos + frames)
                chunk = self._samples[self._pos:end]
                gain = 0.2 if self._ducked else 1.0
                outdata[: len(chunk), 0] = chunk * gain
                if len(chunk) < frames:
                    outdata[len(chunk):, 0] = 0
                self._pos = end
                if self._pos >= len(self._samples):
                    self._done.set()
                    raise sd.CallbackStop()

        self._stream = sd.OutputStream(
            samplerate=samplerate,
            channels=1,
            dtype="float32",
            callback=_cb,
        )
        self._stream.start()

    @property
    def started_ts(self) -> float:
        return self._started_ts

    def wait(self, timeout: float | None = None) -> bool:
        ok = self._done.wait(timeout=timeout)
        if ok:
            self._close_stream()
        return ok

    def set_ducked(self, ducked: bool) -> None:
        with self._lock:
            self._ducked = bool(ducked)

    def stop_immediate(self) -> None:
        with self._lock:
            self._stopped = True
        self._done.set()
        self._close_stream()

    def _close_stream(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            stream = self._stream
        try:
            stream.abort()
        except Exception:  # noqa: BLE001 — audio device cleanup
            pass
        try:
            stream.close()
        except Exception:  # noqa: BLE001 — audio device cleanup
            pass


class LocalHttpTTSBackend:
    """Loopback-only OpenAI-compatible ``/v1/audio/speech`` backend (Qwen3-TTS MLX / ONNX).

    Enforces ``validate_loopback_url``, disables system proxies and redirects.
    HTTP synthesis runs in ``prepare()`` outside ``SpeechOutput`` locks.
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
    ) -> None:
        self.base_url = validate_loopback_url(base_url, field_name="voice.tts_url")
        self.model = model
        self.voice = voice
        self.samplerate = int(samplerate)
        self.timeout_s = float(timeout_s)
        self._session = session

    def synthesize_pcm(self, text: str) -> bytes:
        """Fetch raw 16-bit mono PCM strictly from the loopback TTS endpoint."""
        safe_base = validate_loopback_url(self.base_url, field_name="voice.tts_url")
        url = f"{safe_base}/v1/audio/speech"
        req_kwargs = privacy.proxies_for(url)
        req_kwargs["allow_redirects"] = False
        if "proxies" not in req_kwargs:
            req_kwargs["proxies"] = {"http": None, "https": None, "all": None}
        payload = {
            "model": self.model,
            "voice": self.voice,
            "input": text,
            "response_format": "pcm",
        }
        post_fn = self._session.post if self._session is not None else requests.post
        resp = post_fn(
            url,
            json=payload,
            timeout=(min(5.0, self.timeout_s), self.timeout_s),
            **req_kwargs,
        )
        try:
            if 300 <= resp.status_code < 400:
                raise RuntimeError(f"local TTS refused HTTP redirect ({resp.status_code})")
            if resp.status_code != 200:
                raise RuntimeError(f"local TTS HTTP {resp.status_code}: {(resp.text or '')[:160]}")
            return bytes(resp.content)
        finally:
            resp.close()

    def prepare(self, text: str, *, cancel_event: threading.Event | None = None) -> bytes | None:
        if cancel_event is not None and cancel_event.is_set():
            return None
        return self.synthesize_pcm(text)

    def start_prepared(self, prepared: bytes, *, ducked: bool = False) -> PlaybackHandle:
        t0 = time.monotonic()
        handle = _PCMPlaybackHandle(prepared, self.samplerate, started_ts=t0)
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
        self._stop_delay_s = max(0.0, float(stop_delay_s))
        self._on_stop = on_stop
        self._stop_ev = threading.Event()
        self.ducked = False
        self.stopped = False
        self.active = True

    @property
    def started_ts(self) -> float:
        return self._started_ts

    def wait(self, timeout: float | None = None) -> bool:
        if self._duration_s > 0.0:
            wait_for = self._duration_s if timeout is None else min(self._duration_s, timeout)
            self._stop_ev.wait(timeout=wait_for)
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
        prepare_hook: Callable[[str], None] | None = None,
        stop_delay_s: float = 0.0,
        on_start: Callable[[str], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.char_duration_s = float(char_duration_s)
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
        self._last_silence_ts: float | None = None
        self._last_barge_in_to_silence_ms: float | None = None

    @property
    def epoch(self) -> int:
        with self._state_lock:
            return self._epoch

    @property
    def is_speaking(self) -> bool:
        with self._state_lock:
            return self._active_handle is not None

    @property
    def last_barge_in_to_silence_ms(self) -> float | None:
        with self._state_lock:
            return self._last_barge_in_to_silence_ms

    def sync_epoch(self, epoch: int) -> None:
        """Monotonically advance output epoch to match the duplex state machine."""
        with self._state_lock:
            if epoch > self._epoch:
                self._epoch = epoch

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
                handle.stop_immediate()
        if self._on_playback_state is not None:
            self._on_playback_state(False, 0.0)

        t_silent = self._clock()
        silence_ms = round(max(0.0, (t_silent - t0) * 1000.0), 3)
        with self._state_lock:
            self._last_silence_ts = t_silent
            self._last_barge_in_to_silence_ms = silence_ms
        return silence_ms

    def speak(
        self,
        epoch: int,
        text: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> SpeakResult:
        """Synthesize outside locks, then atomically re-verify epoch and start playback."""
        clean = (text or "").strip()
        if not clean:
            return SpeakResult(False, False, "empty_text", epoch)

        # Fast pre-synthesis check.
        with self._state_lock:
            if self._paused_for_meeting:
                return SpeakResult(False, False, "paused_for_meeting", epoch)
            if epoch != self._epoch:
                return SpeakResult(False, False, "stale_epoch", epoch)

        # Phase 1: prepare (e.g., HTTP PCM synthesis) OUTSIDE all locks.
        prepared = self._backend.prepare(clean, cancel_event=cancel_event)
        if prepared is None or (cancel_event is not None and cancel_event.is_set()):
            return SpeakResult(False, True, "cancelled_during_prepare", epoch)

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
                prev.stop_immediate()
            handle = self._backend.start_prepared(prepared, ducked=ducked)
            with self._state_lock:
                # One last check in case interrupt() bumped epoch while start_prepared ran.
                if self._paused_for_meeting or epoch != self._epoch:
                    late_abort = True
                else:
                    self._active_handle = handle
                    late_abort = False
                    started_ts = handle.started_ts
            if late_abort:
                handle.stop_immediate()
                return SpeakResult(False, True, "stale_epoch", epoch)
            if self._on_playback_state is not None:
                self._on_playback_state(True, 0.03 if ducked else 0.12)

        handle.wait()
        finished_ts = self._clock()
        with self._state_lock:
            interrupted = self._epoch != epoch or self._paused_for_meeting
            if self._active_handle is handle:
                self._active_handle = None
                still_speaking = False
            else:
                still_speaking = self._active_handle is not None
        if not still_speaking and self._on_playback_state is not None:
            self._on_playback_state(False, 0.0)
        return SpeakResult(
            spoken=True,
            interrupted=interrupted,
            reason="interrupted" if interrupted else "completed",
            epoch=epoch,
            first_audio_ts=started_ts,
            finished_ts=finished_ts,
        )
