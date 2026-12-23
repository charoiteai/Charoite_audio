# Charoite Voice

***English** · [Русский](ru/VOICE.md)*

Charoite Voice is an isolated, local-only full-duplex voice companion over your
Charoite knowledge graph, dossiers, decisions, and open loops. It runs as a
separate process (`src/voice.py`), never modifies the Obsidian vault, and
automatically yields whenever a live meeting recording starts.

## Design principles & measured M1 Max 64 GB baseline

Hardware spike measured on Apple M1 Max 64 GB (Ollama 0.40+, MLX runner, idle
machine):

- **Dual-tier concurrency beats single-model interleaving:** two concurrent
  requests against `qwen4:35b-a3b` serialize (the second request waited
  `4.21 s`). Running `qwen3.5:4b` (`4.17 GB`) alongside `qwen4:35b-a3b`
  (`24.9 GB`, `29.07 GB` combined) lets the fast model answer in `0.29 s` TTFT
  (`0.56 s` first sentence) *while* `35B` is generating, with zero `503`s.
  Measured end-to-end via `scripts/voice_bench.py --live --rounds 3`: chitchat
  EOT→first audio `p50 = 353 ms` (`p95 = 379 ms`), memory EOT→static ACK
  `p50 = 0.9 ms`, full grounded `35B` synthesis + verification `p50 = 1.55 s`
  (`p95 = 1.61 s`).
- **Zero pre-evidence fabrication:** before graph retrieval returns, Charoite
  Voice speaks only a deterministic static neutral acknowledgement (no LLM call
  before sources arrive).
- **Post-generation fact grounding:** retrieved graph snippets are treated as
  untrusted data (`<untrusted_evidence>` with injection filtering). Before any
  grounded answer is sent to TTS, `verify_grounded_response` checks every stated
  date and bracketed source citation against the retrieved evidence; unverified
  claims fall back to a deterministic summary built strictly from verified
  evidence items.
- **Single-owner atomic audio output:** `SpeechOutput` serializes epoch checks,
  playback start, ducking, and immediate hard stop under one lock to eliminate
  barge-in TOCTOU races.
- **Ducking before backchannel vs interrupt:** initial speech during playback
  enters `DUCKING` so utterances like «да, подожди» trigger an immediate hard
  interrupt instead of slipping through as a backchannel.
- **Continuous fail-closed meeting guard:** `MeetingGuard` polls
  `fail_closed_meeting_probe` on `logs/daemon.lock` every `0.25 s`. If a meeting
  starts — or if the lock probe raises an I/O/permission error — voice output
  and LLM generation abort immediately.
- **Strict loopback privacy:** all voice LLM and HTTP TTS endpoints require
  loopback URLs (`privacy.is_loopback_url`), disable system proxies and HTTP
  redirects (`allow_redirects=False`), verify Ollama `>= 0.34.4` via `/api/version`,
  and pin `<model>:local` on every chat call.

## Package layout (`src/charoite_voice/`)

- `config.py` — opt-in `voice:` config validation and loopback/model-tag doors.
- `duplex.py` — pure full-duplex state machine (`DUCKING`, backchannel vs
  interrupt), `EchoGuard`, streaming ASR `PartialTranscriptStabilizer`, and
  adaptive Russian `EndOfTurnDetector` (with optional local Smart Turn v3 ONNX).
- `evidence.py` — read-only `ReadOnlyMemoryBridge` (external SQLite cache under
  `<CHAROITE_ROOT>/data/voice_cache/`, never inside the vault), multiline
  injection sanitizer + XML attribute escaping, static ACKs, and
  `verify_grounded_response`.
- `llm_client.py` — dual-tier cancellable loopback Ollama client (`:local`
  manifest pinning) with per-tier single-slot epoch eviction and Russian
  `SentenceChunker`.
- `tts.py` — single-owner two-phase `SpeechOutput` + `MacOSSayBackend` (stdin
  `-f -`, immune to CLI flag injection), `LocalHttpTTSBackend`
  (`/v1/audio/speech` for local Qwen3-TTS MLX / ONNX), and `NullTTSBackend`.
- `engine.py` — `VoiceEngine`, fail-closed `MeetingGuard`, telemetry, and
  non-blocking NDJSON stdio loop.

## Usage

```sh
# Single grounded question (headless/text mode; pass --force if voice.enabled is false)
CHAROITE_ROOT=/path/to/data .venv/bin/python src/voice.py --force --tts null --ask "Что решили по релизу?"

# Interactive CLI or NDJSON protocol (for UI integration)
CHAROITE_ROOT=/path/to/data .venv/bin/python src/voice.py --mode cli
CHAROITE_ROOT=/path/to/data .venv/bin/python src/voice.py --mode ndjson

# Reproducible benchmark (mock for CI, live for M1 Max Ollama)
.venv/bin/python scripts/voice_bench.py --mock
.venv/bin/python scripts/voice_bench.py --live --rounds 3
```
