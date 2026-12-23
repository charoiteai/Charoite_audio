"""Dual-tier loopback-only cancellable LLM client for Charoite Voice.

Architecture (validated on M1 Max 64 GB):
- Fast tier (``qwen3.5:4b``, ~4.2 GB) handles quick dialogue & routing while
  deep tier (``qwen4:35b-a3b``, ~24.9 GB) runs grounded graph synthesis.
- Running two separate models avoids single-model serialization stalls while
  keeping total resident VRAM ~29 GB.
- Each tier owns a bounded single-active-slot controller: starting a newer
  epoch immediately cancels and closes the previous HTTP stream so stale
  requests cannot queue behind each other.
"""
from __future__ import annotations

import dataclasses
import json
import re
import threading
import time
from collections.abc import Iterator

import requests

import privacy
import threads
from charoite_voice.config import (
    VoiceConfig,
    validate_local_model_tag,
    validate_loopback_url,
)

# Common Russian abbreviations that end in a dot without terminating a sentence.
_ABBREV_TAIL_RE = re.compile(
    r"(?:^|\s)(?:т\.д|т\.п|и\s+т\.д|и\s+т\.п|др|пр|см|стр|рис|табл|руб|коп|"
    r"г|гг|в|вв|н\.э|до\s+н\.э|ул|д|кв|тел|им|проф|акад|т\.е|т\.к|к\s+прим)\.$",
    re.IGNORECASE,
)
_INITIAL_RE = re.compile(r"(?:^|\s)[А-ЯЁA-Z]\.$")
_DECIMAL_OR_DATE_DOT_RE = re.compile(r"\d\.$")


class SentenceChunker:
    """Incrementally splits streamed Russian tokens into speakable sentences."""

    def __init__(self, *, min_chars: int = 12, max_chars: int = 220) -> None:
        self._buf: list[str] = []
        self._min_chars = max(1, int(min_chars))
        self._max_chars = max(self._min_chars + 10, int(max_chars))

    def feed(self, chunk: str) -> list[str]:
        if not chunk:
            return []
        self._buf.append(chunk)
        text = "".join(self._buf)
        emitted: list[str] = []

        while True:
            split_idx = self._find_split(text)
            if split_idx is None:
                break
            sent = text[:split_idx].strip()
            text = text[split_idx:].lstrip()
            if sent:
                emitted.append(sent)

        self._buf = [text] if text else []
        return emitted

    def flush(self) -> str:
        text = "".join(self._buf).strip()
        self._buf.clear()
        return text

    def _find_split(self, text: str) -> int | None:
        n = len(text)
        for i, ch in enumerate(text):
            if ch == "\n" and i >= self._min_chars:
                return i + 1
            if ch in (".", "!", "?", "…"):
                # Require trailing whitespace or end-of-chunk pause cues after punctuation.
                if i + 1 >= n:
                    continue
                nxt = text[i + 1]
                if not nxt.isspace():
                    continue
                prefix = text[: i + 1]
                if len(prefix.strip()) < self._min_chars:
                    continue
                if ch == "." and (
                    _ABBREV_TAIL_RE.search(prefix)
                    or _INITIAL_RE.search(prefix)
                    or _DECIMAL_OR_DATE_DOT_RE.search(prefix)
                ):
                    continue
                return i + 1

        # Hard length cap so TTS doesn't stall on a run-on sentence without punctuation.
        if n >= self._max_chars:
            cut = text.rfind(" ", self._min_chars, self._max_chars)
            if cut > self._min_chars:
                return cut + 1
            return self._max_chars
        return None


@dataclasses.dataclass
class StreamMetrics:
    """Measured timings for one LLM streaming call."""

    model: str
    tier: str
    epoch: int
    ttft_ms: float | None = None
    first_sentence_ms: float | None = None
    total_ms: float = 0.0
    chars: int = 0
    cancelled: bool = False
    error: str = ""


class StreamAborted(Exception):
    """Raised internally when a generation slot is preempted by a newer epoch."""


class _ActiveGeneration:
    """Tracks one in-flight streaming HTTP request for deterministic abort."""

    def __init__(self, epoch: int, cancel_event: threading.Event) -> None:
        self.epoch = epoch
        self.cancel_event = cancel_event
        self.response: requests.Response | None = None
        self.cancelled_at: float | None = None
        self.finished_event = threading.Event()
        self._lock = threading.Lock()

    def attach_response(self, response: requests.Response) -> None:
        with self._lock:
            self.response = response
            if self.cancel_event.is_set():
                try:
                    response.close()
                except Exception:  # noqa: BLE001 — closing already-closed socket
                    pass

    def abort(self, *, non_blocking: bool = False) -> None:
        with self._lock:
            if not self.cancel_event.is_set():
                self.cancelled_at = time.monotonic()
                self.cancel_event.set()
            resp = self.response
        if resp is not None:
            def _close_resp() -> None:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001 — socket may already be closed
                    pass

            if non_blocking:
                threads.spawn(
                    _close_resp,
                    name="voice-abort-close",
                    role="process",
                    detached="non-blocking socket close on LLM slot eviction",
                )
            else:
                _close_resp()

    def mark_finished(self) -> float | None:
        self.finished_event.set()
        if self.cancelled_at is None:
            return None
        return max(0.0, (time.monotonic() - self.cancelled_at) * 1000.0)


_MIN_OLLAMA_LOCAL_VERSION = (0, 34, 4)
_STABLE_SEMVER_RE = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


class VoiceLLMClient:
    """Loopback-only dual-tier Ollama streaming client with bounded slot preemption.

    Enforces parity with ``LLM.require_local_ollama_model``: verifies stable
    Ollama ``>= 0.34.4`` via loopback ``/api/version`` (without proxies or
    redirects) and pins ``<base>:local`` on every chat request.
    """

    def __init__(
        self,
        cfg: VoiceConfig,
        *,
        session: requests.Session | None = None,
    ) -> None:
        self.ollama_url = validate_loopback_url(cfg.ollama_url, field_name="voice.ollama_url")
        self.fast_model = validate_local_model_tag(cfg.fast_model, field_name="voice.fast_model")
        self.deep_model = validate_local_model_tag(cfg.deep_model, field_name="voice.deep_model")
        self.num_ctx = cfg.num_ctx
        self.fast_num_predict = cfg.fast_num_predict
        self.deep_num_predict = cfg.deep_num_predict
        self.temperature = cfg.temperature
        self.timeout_s = cfg.llm_timeout_s
        # Injected session is used in tests; production uses thread-safe per-call requests.
        self._session = session
        self._lock = threading.Lock()
        self._verified_local_base: str | None = None
        self._active: dict[str, _ActiveGeneration] = {}
        self._evicted_count = 0
        self._last_cancel_release_ms: float | None = None

    @property
    def evicted_count(self) -> int:
        with self._lock:
            return self._evicted_count

    @property
    def last_cancel_release_ms(self) -> float | None:
        with self._lock:
            return self._last_cancel_release_ms

    def cancel_tier(self, tier: str, *, wait_s: float = 0.0) -> float | None:
        """Abort the active generation on ``tier`` (``fast`` or ``deep``)."""
        with self._lock:
            gen = self._active.get(tier)
        if gen is None:
            return None
        gen.abort()
        if wait_s > 0.0:
            gen.finished_event.wait(timeout=wait_s)
        with self._lock:
            return self._last_cancel_release_ms

    def cancel_all(self, *, wait_s: float = 0.0) -> None:
        """Abort all active generations across both tiers immediately."""
        with self._lock:
            gens = list(self._active.values())
        for gen in gens:
            gen.abort()
        if wait_s > 0.0:
            deadline = time.monotonic() + wait_s
            for gen in gens:
                rem = max(0.0, deadline - time.monotonic())
                gen.finished_event.wait(timeout=rem)

    def close(self) -> None:
        self.cancel_all(wait_s=0.5)

    def _request_kwargs(self, url: str) -> dict:
        kw = privacy.proxies_for(url)
        kw["allow_redirects"] = False
        if "proxies" not in kw:
            kw["proxies"] = {"http": None, "https": None, "all": None}
        return kw

    def _require_local_ollama_model(self, base_url: str, model: str, *, field_name: str) -> str:
        """Verify stable Ollama >= 0.34.4 on loopback and return ``<base>:local``."""
        base_tag = validate_local_model_tag(model, field_name=field_name)
        reference = f"{base_tag}:local"
        with self._lock:
            if self._verified_local_base == base_url:
                return reference
        ver_url = f"{base_url}/api/version"
        req_kw = self._request_kwargs(ver_url)
        get_fn = self._session.get if (self._session is not None and hasattr(self._session, "get")) else requests.get
        resp = get_fn(ver_url, timeout=(min(3.0, self.timeout_s), min(5.0, self.timeout_s)), **req_kw)
        try:
            if 300 <= resp.status_code < 400:
                raise RuntimeError(f"Ollama /api/version refused HTTP redirect ({resp.status_code})")
            if resp.status_code != 200:
                raise RuntimeError(f"Ollama local model contract: /api/version returned HTTP {resp.status_code}")
            body = resp.json()
        except ValueError as exc:
            raise RuntimeError("Ollama local model contract: invalid /api/version JSON") from exc
        finally:
            resp.close()
        if not isinstance(body, dict) or body.get("error"):
            raise RuntimeError("Ollama local model contract: unexpected /api/version response")
        version = body.get("version")
        match = _STABLE_SEMVER_RE.fullmatch(version) if isinstance(version, str) else None
        if match is None or tuple(map(int, match.groups())) < _MIN_OLLAMA_LOCAL_VERSION:
            raise RuntimeError("Ollama local model contract requires a stable server version >= 0.34.4")
        with self._lock:
            self._verified_local_base = base_url
        return reference

    def stream_chat(
        self,
        *,
        tier: str,
        messages: list[dict[str, str]],
        epoch: int,
        cancel_event: threading.Event | None = None,
        think: bool = False,
        num_predict: int | None = None,
        metrics_out: StreamMetrics | None = None,
    ) -> Iterator[str]:
        """Stream text chunks from the requested local tier with strict loopback guards.

        - Re-validates loopback URL and local model tag at call time (mutation-critical door).
        - Explicitly disables proxies and HTTP redirects (`allow_redirects=False`).
        - Preempts any older in-flight generation on the same tier so stale turns
          never queue behind each other.
        """
        if tier not in ("fast", "deep"):
            raise ValueError(f"unknown voice LLM tier: {tier!r}")
        model = self.fast_model if tier == "fast" else self.deep_model
        # Re-check local-only doors and :local manifest contract at the exact transport boundary.
        base_url = validate_loopback_url(self.ollama_url, field_name="voice.ollama_url")
        safe_model = self._require_local_ollama_model(base_url, model, field_name=f"voice.{tier}_model")
        url = f"{base_url}/api/chat"

        ev = cancel_event if cancel_event is not None else threading.Event()
        gen = _ActiveGeneration(epoch=epoch, cancel_event=ev)

        prev: _ActiveGeneration | None = None
        with self._lock:
            prev = self._active.get(tier)
            if prev is not None and epoch < prev.epoch:
                # Late stale epoch must never evict a newer turn!
                if metrics_out is not None:
                    metrics_out.cancelled = True
                return
            if prev is not None and prev is not gen:
                self._evicted_count += 1
            self._active[tier] = gen
        if prev is not None and prev is not gen:
            prev.abort(non_blocking=True)

        if ev.is_set():
            if metrics_out is not None:
                metrics_out.cancelled = True
            self._release_slot(tier, gen)
            return

        limit = num_predict if num_predict is not None else (
            self.fast_num_predict if tier == "fast" else self.deep_num_predict
        )
        payload = {
            "model": safe_model,
            "messages": messages,
            "stream": True,
            "think": bool(think),
            "truncate": False,
            "shift": False,
            "keep_alive": "10m",
            "options": {
                "temperature": self.temperature,
                "num_ctx": self.num_ctx,
                "num_predict": int(limit),
            },
        }
        req_kwargs = self._request_kwargs(url)

        t0 = time.monotonic()
        connect_to = min(5.0, self.timeout_s)
        total_chars = 0
        done_seen = False
        resp: requests.Response | None = None
        try:
            post_fn = self._session.post if self._session is not None else requests.post
            resp = post_fn(
                url,
                json=payload,
                stream=True,
                timeout=(connect_to, self.timeout_s),
                **req_kwargs,
            )
            gen.attach_response(resp)
            if 300 <= resp.status_code < 400:
                raise RuntimeError(f"voice LLM refused HTTP redirect ({resp.status_code})")
            if resp.status_code != 200:
                preview = (resp.text or "")[:200]
                raise RuntimeError(f"voice LLM HTTP {resp.status_code}: {preview}")

            for raw_line in resp.iter_lines():
                if ev.is_set():
                    if metrics_out is not None:
                        metrics_out.cancelled = True
                    return
                if not raw_line:
                    continue
                data = json.loads(raw_line)
                if isinstance(data, dict) and data.get("error"):
                    raise RuntimeError(f"voice LLM stream error: {data['error']}")
                msg = data.get("message") if isinstance(data, dict) else None
                chunk = (msg.get("content") if isinstance(msg, dict) else None) or ""
                if chunk:
                    if metrics_out is not None and metrics_out.ttft_ms is None:
                        metrics_out.ttft_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    total_chars += len(chunk)
                    yield chunk
                if isinstance(data, dict) and data.get("done"):
                    done_seen = True
                    break
            if not done_seen and not ev.is_set():
                raise RuntimeError("voice LLM stream truncated without done")
        except (requests.RequestException, OSError, ValueError) as exc:
            if ev.is_set():
                if metrics_out is not None:
                    metrics_out.cancelled = True
                return
            if metrics_out is not None:
                metrics_out.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001 — socket cleanup
                    pass
            if metrics_out is not None:
                metrics_out.total_ms = round((time.monotonic() - t0) * 1000.0, 2)
                metrics_out.chars = total_chars
            self._release_slot(tier, gen)

    def _release_slot(self, tier: str, gen: _ActiveGeneration) -> None:
        release_ms = gen.mark_finished()
        with self._lock:
            if release_ms is not None:
                self._last_cancel_release_ms = round(release_ms, 2)
            if self._active.get(tier) is gen:
                del self._active[tier]
