# Charoite Windows Shell (`app-windows/`)

Thin Tauri v2 desktop companion for Charoite on Windows x86_64 (pilot stage).

## Architecture

- **Audio producer (`src-tauri/src/wasapi_capture.rs`, `src-tauri/src/pcm_stream.rs`):**
  Captures Windows system audio via WASAPI loopback (`Direction::Capture` on the default
  `Render` endpoint in `PollingShared` mode with silence fill) and microphone input,
  writing growing mono `s16le` `.pcm` files opened with `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`
  and publishing `data/sck_stream.json` (`engine: "wasapi"`) for `src/audio.py::TapStreamCapture`.
- **Daemon bridge (`src-tauri/src/daemon_bridge.rs`):**
  Spawns `python.exe src/daemon.py` with `CHAROITE_ROOT`, `PYTHONUTF8=1`, `PYTHONUNBUFFERED=1`,
  and `CREATE_NO_WINDOW`, forwarding NDJSON events from stdout to the WebView2 UI and sending
  single-line commands (`hint`, `summary`, `stop`) to stdin.
- **UI (`ui/`):**
  Zero-dependency HTML/CSS/JS frontend (no npm build chain) hosted by Tauri v2 with a system
  tray icon.
- **Diagnostics CLI (`charoite-win-diag`):**
  - `charoite-win-diag devices` — prints JSON inventory of all WASAPI render/capture endpoints.
  - `charoite-win-diag synthetic-stream <data_root> [duration_ms] [sample_rate]` — writes a live
    dual-channel synthetic PCM stream + `data/sck_stream.json` for end-to-end Rust → Python
    `TapStreamCapture` verification in CI without physical audio hardware.

## Local & CI commands

```bash
cd app-windows/src-tauri
cargo test
cargo build --bin charoite-win-diag
```

Windows builds (`windows-latest`) run automatically in `.github/workflows/windows-app.yml`,
including the live Rust → Python `TapStreamCapture` interprocess check.
