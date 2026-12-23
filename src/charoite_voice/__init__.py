"""Charoite Voice — isolated local full-duplex Russian voice companion.

Runs strictly as a separate process/layer outside live meeting recording:
- zero cloud egress (loopback-only LLM/TTS, local model tags only),
- read-only access to the Charoite knowledge graph and dossiers,
- single-owner atomic audio output to eliminate barge-in TOCTOU races,
- continuous fail-closed live-meeting preemption via ``busy_signals``.
"""
from __future__ import annotations

from charoite_voice.config import VoiceConfig, load_voice_config
from charoite_voice.duplex import (
    BargeInAction,
    DuplexStateMachine,
    EndOfTurnDetector,
    PartialTranscriptStabilizer,
    VoiceState,
    classify_barge_in,
)
from charoite_voice.evidence import (
    EvidenceItem,
    GroundingResult,
    IntentKind,
    MemoryEvidence,
    ReadOnlyMemoryBridge,
    classify_intent,
    clean_for_speech,
    static_ack_for,
    verify_grounded_response,
)
from charoite_voice.llm_client import SentenceChunker, VoiceLLMClient
from charoite_voice.tts import (
    LocalHttpTTSBackend,
    MacOSSayBackend,
    NullTTSBackend,
    SpeechOutput,
)
from charoite_voice.engine import MeetingGuard, TurnTelemetry, VoiceEngine

__all__ = [
    "BargeInAction",
    "DuplexStateMachine",
    "EndOfTurnDetector",
    "EvidenceItem",
    "GroundingResult",
    "IntentKind",
    "LocalHttpTTSBackend",
    "MacOSSayBackend",
    "MeetingGuard",
    "MemoryEvidence",
    "NullTTSBackend",
    "PartialTranscriptStabilizer",
    "ReadOnlyMemoryBridge",
    "SentenceChunker",
    "SpeechOutput",
    "TurnTelemetry",
    "VoiceConfig",
    "VoiceEngine",
    "VoiceLLMClient",
    "VoiceState",
    "classify_barge_in",
    "classify_intent",
    "clean_for_speech",
    "load_voice_config",
    "static_ack_for",
    "verify_grounded_response",
]
