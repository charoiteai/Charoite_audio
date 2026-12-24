# Charoite Windows Client (`app-windows/`)

*[**English**] · [Русский](../docs/ru/app-windows/README.md) · [中文](../docs/zh/app-windows/README.md)*

Thin Tauri v2 desktop client for Charoite on Windows x86_64 (pilot MVP).

## Architecture & MVP Screens

- **Audio producer (`src-tauri/src/wasapi_capture.rs`, `src-tauri/src/pcm_stream.rs`):**
  Captures Windows system audio via WASAPI loopback (`Direction::Capture` on the default
  `Render` endpoint in `PollingShared` mode with 200 ms ring buffer, full packet draining,
  native mix-format fallback, and wall-clock silence pacing) plus microphone input. Writes
  growing mono `s16le` `.pcm` files opened with `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`
  and publishes atomic `data/sck_stream.json` (`engine: "wasapi"`) for `src/audio.py::TapStreamCapture`.
- **Daemon bridge (`src-tauri/src/daemon_bridge.rs`):**
  Spawns `python.exe src/daemon.py` with `CHAROITE_ROOT`, `PYTHONUTF8=1`, `PYTHONUNBUFFERED=1`,
  and `CREATE_NO_WINDOW`, streaming NDJSON events to the UI, handling `autostop` in Rust, and
  cleaning up orphaned audio producers on early exit.
- **Settings & portable bundle (`src-tauri/src/settings.rs`):**
  Auto-detects bundled `python/python.exe` and `code/src/daemon.py` next to `charoite-windows.exe`,
  persists custom paths to `shell.json`, and edits `config/config.yaml` atomically with the
  two-key cloud gate (`llm.engine: cloud` + `sufler.cloud_engine: true`; live chat is sent
  unmasked to the configured OpenAI-compatible gateway, while API keys are stored exclusively
  inside a validated `llm.cloud_key_file` under `data_root` or `~/.config/charoite`, never inside
  `config.yaml`) or local Ollama.
- **Workspace & protocol (`src-tauri/src/workspace.rs`):**
  Provides meeting library (`Встречи-архив` + `transcripts/`), safe document viewer (path traversal
  blocked), canonical protocol export via `scripts/protocol.py`, case-insensitive local graph/transcript
  search, and runtime/ONNX environment diagnostics.
- **Zero-npm UI (`ui/`):**
  Four-tab HTML/CSS/JS interface (Recording & Live Transcript, Meetings & Protocol, Memory Search,
  Settings & Diagnostics) with minimize-to-tray behavior.
- **Diagnostics CLI (`charoite-win-diag`):**
  - `charoite-win-diag devices` — prints JSON inventory of WASAPI render/capture endpoints.
  - `charoite-win-diag synthetic-stream <data_root> [duration_ms] [sample_rate]` — live dual-channel
    synthetic PCM stream for CI verification.

## Portable Pilot Bundle

Build a self-contained ZIP (`Charoite-Windows-Pilot-x86_64.zip` + `.sha256`) on Windows x86_64:

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File app-windows/tools/build_pilot_bundle.ps1 -OutDir dist-windows
```

The script verifies standalone CPython 3.12 against `SHA256SUMS`, stages `config/` using a strict
`config.example*.yaml` allowlist (so local `config.yaml` and backups never enter the bundle),
installs all Windows x86_64 dependencies with `--require-hashes -r requirements-runtime-windows.lock`
(regenerated via `python scripts/lock_runtime_deps.py windows`), runs an ONNX/PII smoke import check,
and bundles both Rust release binaries. `.github/workflows/windows-app.yml` builds, verifies, and
uploads this pilot artifact automatically on `windows-latest`.
