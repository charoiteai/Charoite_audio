"""Validated opt-in configuration and local-only admission doors for Charoite Voice.

All voice inference and synthesis endpoints are strictly restricted to loopback
hosts (`localhost`, `127.0.0.1`, `::1`), even if the general ``llm.allow_remote``
flag is enabled. Model tags are validated against remote/cloud selectors via
``LLM.validate_local_model_tag``.
"""
from __future__ import annotations

import dataclasses
import math
import urllib.parse

import llm as llm_mod
import privacy

VALID_TTS_BACKENDS = ("macos_say", "local_http", "null")
VALID_AEC_MODES = ("voice_processing_io", "headphones", "echo_guard")

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_FAST_MODEL = "qwen3.5:4b"
DEFAULT_DEEP_MODEL = "qwen4:35b-a3b"
DEFAULT_TTS_BACKEND = "macos_say"
DEFAULT_TTS_VOICE = "Milena"
DEFAULT_TTS_RATE = 195
DEFAULT_AEC_MODE = "headphones"


class VoiceConfigError(ValueError):
    """Raised when ``voice:`` configuration is invalid or violates privacy policy."""


def validate_loopback_url(
    raw: object,
    *,
    field_name: str,
    allowed_schemes: tuple[str, ...] = ("http", "https"),
) -> str:
    """Validate that a voice endpoint URL is strictly loopback and well-formed.

    Refuses non-loopback hosts, embedded credentials, unknown schemes, and
    malformed URLs unconditionally (zero cloud/LAN egress for voice mode).
    """
    if not isinstance(raw, str):
        raise VoiceConfigError(f"{field_name} must be a non-empty URL string")
    url = raw.strip().rstrip("/")
    if not url:
        raise VoiceConfigError(f"{field_name} must be a non-empty URL string")
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise VoiceConfigError(f"{field_name} is malformed") from exc
    if port == 0 or parsed.query or parsed.fragment:
        raise VoiceConfigError(f"{field_name} is not a valid service base URL")
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        raise VoiceConfigError(
            f"{field_name} has unsupported scheme {scheme!r}; expected {', '.join(allowed_schemes)}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise VoiceConfigError(f"{field_name} must not embed credentials")
    if not parsed.hostname:
        raise VoiceConfigError(f"{field_name} is missing a hostname")
    if "%" in parsed.netloc:
        raise VoiceConfigError(f"{field_name} must not contain percent-encoded host/zone syntax")
    if not privacy.is_loopback_url(url):
        raise VoiceConfigError(
            f"{field_name} = {url!r} is refused: Charoite Voice permits loopback addresses only"
        )
    return url


def validate_local_model_tag(raw: object, *, field_name: str) -> str:
    """Validate that a voice model selector is strictly local (no :cloud/-cloud)."""
    if not isinstance(raw, str) or not raw.strip():
        raise VoiceConfigError(f"{field_name} must be a non-empty model tag string")
    try:
        return llm_mod.LLM.validate_local_model_tag(raw.strip())
    except (ValueError, privacy.PrivacyRefused) as exc:
        raise VoiceConfigError(f"{field_name}: {exc}") from exc


def _non_neg_float(
    raw: object,
    default: float,
    *,
    field_name: str,
    min_val: float = 0.0,
    max_val: float | None = None,
) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise VoiceConfigError(f"{field_name} must be a finite number")
    val = float(raw)
    if not math.isfinite(val) or val < min_val:
        raise VoiceConfigError(f"{field_name} must be >= {min_val}")
    if max_val is not None and val > max_val:
        raise VoiceConfigError(f"{field_name} must be <= {max_val}")
    return val


def _pos_float(
    raw: object,
    default: float,
    *,
    field_name: str,
    min_val: float = 0.0,
    max_val: float | None = None,
) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise VoiceConfigError(f"{field_name} must be a finite number")
    val = float(raw)
    if not math.isfinite(val) or val <= min_val:
        raise VoiceConfigError(f"{field_name} must be > {min_val}")
    if max_val is not None and val > max_val:
        raise VoiceConfigError(f"{field_name} must be <= {max_val}")
    return val


def _pos_int(
    raw: object,
    default: int,
    *,
    field_name: str,
    min_val: int = 1,
    max_val: int | None = None,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise VoiceConfigError(f"{field_name} must be an integer")
    if raw < min_val:
        raise VoiceConfigError(f"{field_name} must be >= {min_val}")
    if max_val is not None and raw > max_val:
        raise VoiceConfigError(f"{field_name} must be <= {max_val}")
    return raw


@dataclasses.dataclass(frozen=True)
class VoiceConfig:
    """Validated runtime settings for Charoite Voice."""

    enabled: bool = False
    ollama_url: str = DEFAULT_OLLAMA_URL
    fast_model: str = DEFAULT_FAST_MODEL
    deep_model: str = DEFAULT_DEEP_MODEL
    deep_think_for_analysis: bool = False
    num_ctx: int = 4096
    fast_num_predict: int = 96
    deep_num_predict: int = 240
    temperature: float = 0.2
    llm_timeout_s: float = 45.0
    tts_backend: str = DEFAULT_TTS_BACKEND
    tts_url: str = ""
    tts_voice: str = DEFAULT_TTS_VOICE
    tts_model: str = "qwen3-tts"
    tts_rate: int = DEFAULT_TTS_RATE
    aec_mode: str = DEFAULT_AEC_MODE
    vad_pause_s: float = 0.42
    vad_continuation_pause_s: float = 0.85
    backchannel_max_s: float = 0.75
    ducking_timeout_s: float = 0.85
    meeting_poll_s: float = 0.25
    smart_turn_model: str = ""
    max_history_turns: int = 8
    max_evidence_items: int = 6
    grounded_synthesis: bool = False
    work_followup_carryover: bool = False
    projection_sync_interval_s: float | None = None
    web_search_enabled: bool = False
    web_search_timeout_s: float = 4.0


def load_voice_config(cfg: dict | None) -> VoiceConfig:
    """Parse and strictly validate the ``voice`` section of Charoite's config."""
    root_cfg = cfg if isinstance(cfg, dict) else {}
    raw_voice = root_cfg.get("voice")
    if raw_voice is None:
        raw_voice = {}
    if not isinstance(raw_voice, dict):
        raise VoiceConfigError("voice section in config must be a mapping")

    # Strict opt-in: only literal boolean True activates voice mode.
    enabled = raw_voice.get("enabled") is True

    llm_sec = root_cfg.get("llm") if isinstance(root_cfg.get("llm"), dict) else {}
    if "ollama_url" in raw_voice and raw_voice["ollama_url"] is not None:
        raw_url: object = raw_voice["ollama_url"]
    else:
        try:
            raw_url = privacy.llm_base_url({"llm": llm_sec})
        except privacy.PrivacyRefused as exc:
            raise VoiceConfigError(f"voice.ollama_url: {exc}") from exc
    ollama_url = validate_loopback_url(raw_url, field_name="voice.ollama_url")

    raw_fast = raw_voice["fast_model"] if "fast_model" in raw_voice and raw_voice["fast_model"] is not None else (
        llm_sec["small_model"] if "small_model" in llm_sec and llm_sec["small_model"] is not None else DEFAULT_FAST_MODEL
    )
    raw_deep = raw_voice["deep_model"] if "deep_model" in raw_voice and raw_voice["deep_model"] is not None else (
        llm_sec["model"] if "model" in llm_sec and llm_sec["model"] is not None else DEFAULT_DEEP_MODEL
    )
    fast_model = validate_local_model_tag(raw_fast, field_name="voice.fast_model")
    deep_model = validate_local_model_tag(raw_deep, field_name="voice.deep_model")

    tts_backend_raw = raw_voice.get("tts_backend", DEFAULT_TTS_BACKEND)
    if not isinstance(tts_backend_raw, str):
        raise VoiceConfigError("voice.tts_backend must be a string")
    tts_backend = tts_backend_raw.strip().lower()
    if tts_backend not in VALID_TTS_BACKENDS:
        raise VoiceConfigError(
            f"voice.tts_backend = {tts_backend!r}; expected one of {', '.join(VALID_TTS_BACKENDS)}"
        )

    tts_url = ""
    raw_tts_url = raw_voice.get("tts_url")
    if tts_backend == "local_http":
        effective_tts_url = "http://127.0.0.1:8880" if raw_tts_url is None else raw_tts_url
        tts_url = validate_loopback_url(effective_tts_url, field_name="voice.tts_url")
    elif raw_tts_url is not None and raw_tts_url != "":
        tts_url = validate_loopback_url(raw_tts_url, field_name="voice.tts_url")

    aec_raw = raw_voice.get("aec_mode", DEFAULT_AEC_MODE)
    if not isinstance(aec_raw, str):
        raise VoiceConfigError("voice.aec_mode must be a string")
    aec_mode = aec_raw.strip().lower()
    if aec_mode not in VALID_AEC_MODES:
        raise VoiceConfigError(
            f"voice.aec_mode = {aec_mode!r}; expected one of {', '.join(VALID_AEC_MODES)}"
        )

    tts_voice_raw = raw_voice.get("tts_voice", DEFAULT_TTS_VOICE)
    if not isinstance(tts_voice_raw, str) or not tts_voice_raw.strip():
        raise VoiceConfigError("voice.tts_voice must be a non-empty string")
    tts_voice = tts_voice_raw.strip()
    if tts_voice.startswith("-"):
        raise VoiceConfigError("voice.tts_voice must not start with '-'")
    tts_model_raw = raw_voice.get("tts_model", "qwen3-tts")
    if not isinstance(tts_model_raw, str) or not tts_model_raw.strip():
        raise VoiceConfigError("voice.tts_model must be a non-empty string")

    smart_turn_raw = raw_voice.get("smart_turn_model", "")
    if smart_turn_raw is None:
        smart_turn_raw = ""
    if not isinstance(smart_turn_raw, str):
        raise VoiceConfigError("voice.smart_turn_model must be a string path")

    temp = _non_neg_float(
        raw_voice.get("temperature"), 0.2, field_name="voice.temperature", max_val=1.5
    )

    return VoiceConfig(
        enabled=enabled,
        ollama_url=ollama_url,
        fast_model=fast_model,
        deep_model=deep_model,
        deep_think_for_analysis=raw_voice.get("deep_think_for_analysis") is True,
        num_ctx=_pos_int(raw_voice.get("num_ctx"), 4096, field_name="voice.num_ctx", min_val=512),
        fast_num_predict=_pos_int(
            raw_voice.get("fast_num_predict"), 96, field_name="voice.fast_num_predict", min_val=16
        ),
        deep_num_predict=_pos_int(
            raw_voice.get("deep_num_predict"), 240, field_name="voice.deep_num_predict", min_val=32
        ),
        temperature=temp,
        llm_timeout_s=_pos_float(
            raw_voice.get("llm_timeout_s"),
            45.0,
            field_name="voice.llm_timeout_s",
            min_val=1.0,
            max_val=300.0,
        ),
        tts_backend=tts_backend,
        tts_url=tts_url,
        tts_voice=tts_voice,
        tts_model=tts_model_raw.strip(),
        tts_rate=_pos_int(
            raw_voice.get("tts_rate"),
            DEFAULT_TTS_RATE,
            field_name="voice.tts_rate",
            min_val=80,
            max_val=600,
        ),
        aec_mode=aec_mode,
        vad_pause_s=_pos_float(raw_voice.get("vad_pause_s"), 0.42, field_name="voice.vad_pause_s", min_val=0.1),
        vad_continuation_pause_s=_pos_float(
            raw_voice.get("vad_continuation_pause_s"),
            0.85,
            field_name="voice.vad_continuation_pause_s",
            min_val=0.2,
        ),
        backchannel_max_s=_pos_float(
            raw_voice.get("backchannel_max_s"), 0.75, field_name="voice.backchannel_max_s", min_val=0.1
        ),
        ducking_timeout_s=_pos_float(
            raw_voice.get("ducking_timeout_s"), 0.85, field_name="voice.ducking_timeout_s", min_val=0.15
        ),
        meeting_poll_s=_pos_float(
            raw_voice.get("meeting_poll_s"), 0.25, field_name="voice.meeting_poll_s", min_val=0.05
        ),
        smart_turn_model=smart_turn_raw.strip(),
        max_history_turns=_pos_int(
            raw_voice.get("max_history_turns"), 8, field_name="voice.max_history_turns", min_val=1
        ),
        max_evidence_items=_pos_int(
            raw_voice.get("max_evidence_items"), 6, field_name="voice.max_evidence_items", min_val=1
        ),
        grounded_synthesis=raw_voice.get("grounded_synthesis") is True,
        work_followup_carryover=raw_voice.get("work_followup_carryover") is True,
        projection_sync_interval_s=(
            None
            if raw_voice.get("projection_sync_interval_s") is None
            else _non_neg_float(
                raw_voice.get("projection_sync_interval_s"),
                0.0,
                field_name="voice.projection_sync_interval_s",
                max_val=3600.0,
            )
        ),
        web_search_enabled=privacy.voice_web_search_enabled(root_cfg),
        web_search_timeout_s=_non_neg_float(
            raw_voice.get("web_search_timeout_s"),
            4.0,
            field_name="voice.web_search_timeout_s",
            min_val=0.5,
            max_val=8.0,
        ),
    )
