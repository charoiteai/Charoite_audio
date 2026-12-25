# Charoite

[![CI](https://github.com/charoiteai/Charoite_audio/actions/workflows/ci.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/ci.yml) [![swift-tests](https://github.com/charoiteai/Charoite_audio/actions/workflows/swift-tests.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/swift-tests.yml) [![windows-app](https://github.com/charoiteai/Charoite_audio/actions/workflows/windows-app.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/windows-app.yml) [![CodeQL](https://github.com/charoiteai/Charoite_audio/actions/workflows/codeql.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/codeql.yml) ![License](https://img.shields.io/badge/license-Apache--2.0-blue) ![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20preview%20%7C%20iOS%20%C2%B7%20Android-lightgrey) ![Local](https://img.shields.io/badge/cloud-none%20by%20default-success) [![Release](https://img.shields.io/github/v/release/charoiteai/Charoite_audio)](https://github.com/charoiteai/Charoite_audio/releases)

**Local-first AI meeting assistant with speaker diarization and a self-updating knowledge graph. Meeting processing is local by default.**

Enabling cloud or remote-model features sends transcript or graph text off your machine. Update checks and model downloads also use the network. See [PRIVACY.md](PRIVACY.md) for destinations, controls and limitations.

Charoite listens to your meetings (microphone + system audio, no bots joining calls), transcribes them locally, tells speakers apart, answers questions mid-meeting, and after each meeting builds an Obsidian knowledge graph that remembers people, systems, decisions and recurring topics — across all your meetings.

*[Русский](docs/ru/README.md) · [中文](docs/zh/README.md). Charoite is Russian-first today (GigaAM STT is SOTA for Russian); English works via Parakeet/Whisper, Chinese via SenseVoice or Whisper — and Qwen, the default LLM, is native in Chinese.*

> **[Manifesto: local-first, not local-only](MANIFESTO.md)** — what months on real
> meetings taught us about where local models shine and why a strong model
> runs the knowledge graph. Numbers, boundaries, and the test that would
> prove us wrong.

![Charoite app — archive answers with sources, English UI](docs/img/app-main-en.png)

![Meeting tasks — every graph checkbox in one window](docs/img/app-tasks-en.png)

## Why Charoite

- **100% local by default.** Audio, transcription (streaming Silero VAD + GigaAM v4 int8 for Russian), diarization, LLM summaries — all on your machine (Ollama + ONNX). No cloud, no telemetry, no accounts. The optional cloud layer is off unless you turn it on.
- **Speaker diarization that ships.** Live "Speaker 1/2/…" labels during the meeting, plus an offline re-pass over the full recording after the meeting for clean paragraphs per speaker. Names are assigned automatically when someone introduces themselves — never guessed — and speakers can be renamed or merged straight from the meeting card.
- **A knowledge graph, not a pile of notes.** Meetings become episodes; people, systems and decisions become Markdown nodes; recurring topics become "Cores" with status and history. On top of the Markdown folder sits a rebuildable local SQLite graph index with decision timelines, open-loop tracking and optional multi-hop search (`sufler.graph_ppr`, off by default). During a meeting Charoite whispers "⏮ this was discussed on Jul 15, status was …".
- **[Voice conversations on Mac](docs/VOICE.md).** Click **Talk** on **Today**. Charoite can suggest a topic, follow the conversation and listen again after each reply. Ask about a meeting to hear an excerpt and its source.
- **Topic dossiers.** At night a local model builds a summary per cross-cutting topic: current state, chronology, decisions, open questions, who is involved — each point linked to its source node. Search checks dossiers **first**, so "where does this topic stand" gets a direct summary instead of scattered fragments. Rebuilds are incremental and budgeted: unchanged topics skip the model, completed work is preserved when the nightly time budget expires or the job receives `SIGTERM`, and rebuilds preserve the "Author edits" section.
- **Cloud models — optional, at every step.** All five permission switches are off by default and enabled one by one: post-meeting review (`cloud_enrich`), a second opinion at conversation speed (`cloud_live`), refinement of every hint (`cloud_hints`), dossier review with the right to edit (`cloud_edit_graph`) — these run through the Claude CLI on a subscription, with no API key in the environment. The fifth, `cloud_engine`, moves the whole chat to an OpenAI-compatible gateway you name (its key lives in a separate file), so the laptop no longer holds a large model. What leaves for the cloud and what never does — see [PRIVACY.md](PRIVACY.md).
- **Layered output per meeting**: one-minute Summary (with links to what changed since past meetings) → Minutes → Debrief (refined from the live thread) → full Transcript with built-in per-utterance audio playback. Read as deep as you need.
- **Real-time help**: the meeting thread and experimental [chronological live feed](docs/live-feed.md) (enabled in example configs; classic mode stays default without the key), instant local answers when the other side asks you a question (⚡), one-click manual bookmarks (`🔖`, `⌘⇧M`) forwarded into minutes and debrief, a digest of the last minutes on demand, live draft minutes, voice notes and dictation.
- **Claude Code & MCP tools.** An MCP server (`src/mcp_server.py`) exposes the live meeting (status, transcript, notes, hints, minutes, graph update) plus read-only memory tools (`sufler_search_memory`, `sufler_dossier`, `sufler_meetings`, `sufler_tasks`, `sufler_node`, `sufler_open_loops`, `sufler_timeline`, `sufler_dossier_sections`). It works only with the data folder named at registration (`CHAROITE_ROOT`) — see [Setup](docs/SETUP.md).

## How it compares

|  | Cloud meeting assistants | Local transcribers | **Charoite** |
|---|:---:|:---:|:---:|
| Audio stays on your machine | ✗ | ✓ | ✓ |
| No bot joins the call | sometimes | ✓ | ✓ |
| Speaker diarization | ✓ | rarely | ✓ |
| Live hints during the meeting | ✓ | ✗ | ✓ |
| Memory across meetings (graph) | ✗ | ✗ | ✓ |
| Works fully offline¹ | ✗ | ✓ | ✓ |
| Open source | rarely | sometimes | ✓ |

¹ Install models first, keep model endpoints local, disable cloud features and update checks, and do not start downloads.

Cloud assistants are smart but your conversations live on someone else's
servers. Local transcribers keep audio private but forget each meeting the
moment it ends. Charoite combines local-by-default meeting processing with
memory across meetings. Optional cloud and remote-model processing changes
where meeting text is sent; see [PRIVACY.md](PRIVACY.md).

## Requirements

- Apple Silicon Mac (M1 or newer), macOS 14+ for the native macOS app (a pilot Windows x86_64 client lives in [app-windows/](app-windows)); 16 GB RAM recommended — 8 GB works with one small model, 32 and 64 GB unlock the larger sets (table below)
- [Ollama](https://ollama.com) — see the RAM table below for which models fit
- Python 3.11+ (only for running from sources — the app ships its own runtime)
- Call audio — through macOS itself (ScreenCaptureKit), nothing to set up: the system asks for permission once. [BlackHole](https://existential.audio/blackhole/) is only needed when that permission is denied or when you run from the terminal without the app (the ScreenCaptureKit stream is the app's)
- Speech recognition: the app's built-in runtime runs GigaAM (Russian) and SenseVoice (Chinese and four more languages; its model comes via `scripts/get_models.py --stt sensevoice`); Parakeet and Whisper come with an install from source (`pip install .`) or a bundle built with `scripts/build_embedded_python.sh --extras`
- Optional: [Obsidian](https://obsidian.md) to browse the graph

## Which models for your RAM

Everything runs locally. STT (~1 GB) and diarization (~0.5 GB) are constant;
the LLMs are what scale with memory. `num_ctx: 8192` throughout.
Semantic search adds `bge-m3` (~1.2 GB) — recommended at 16 GB+.

| RAM | Main LLM | Light LLM | Graph | Notes |
|----|----|----|----|----|
| **8 GB** | `qwen3.5:4b` (3.2 GB) | same | yes | One model for both roles; core revision off — it pulls in `bge-m3`, which does not fit alongside |
| **16 GB** | `qwen3.5:4b` (3.2 GB) | same | yes | The same model as on 8 GB plus semantic core revision (`bge-m3` fits) |
| **32 GB** | `qwen3.8:27b-mlx` (16.9 GB) | `qwen3.5:4b` | yes | More accurate quotes (96%); extraction is three times slower, and it runs in the background |
| **64 GB+** | `qwen4:35b-a3b` (24 GB GPU / 35 GB disk) | `qwen3.5:4b` | yes | Working set (Ollama 0.40.21+): MLX nvfp4, +19% decisions and 100% verifiable quotes vs `qwen3.6:35b-mlx` in one pass |

The numbers come from local benchmarks on three real meetings
(`scripts/bench_extract.py`). `qwen3.5:4b` parsed all three meetings
(31 decisions, 30 cores, 96% quotes) — more findings than `gemma4:12b`, and
three times faster. What breaks the JSON schema is not the size class but
particular models: `GigaChat3.1-10B` failed to parse in five parts out of
six and did not make the table. On 4 GB run STT only; `llm.base_url` may point at another machine you own only with an explicit `llm.allow_remote: true` (transcripts leave this device; refused under `CHAROITE_NO_CLOUD` — see `docs/MODELS.md`).

**Phones**: today they run no models — the iPhone and Android companions
record and deliver the audio, and everything else happens on the Mac.
On-device STT and light generation (on iOS 26+ with the built-in ~3B
Foundation Models) is a plan, not a shipped feature. Full macOS tables, the
phone plan and the reasoning: [docs/MODELS.md](docs/MODELS.md).

## Quick start

**Option A — the macOS app (recommended).** Python ships inside the app: no
`git clone`, no `venv`, no `pip`. All you need is the language model:

The app installs the model runtime and the models **itself**: on first launch
it shows what is missing and offers a button — no terminal needed.

If you prefer doing it by hand:

```bash
brew install ollama && brew services start ollama
```

Then install **either brew or Ollama.app, never both**. The Ollama app starts
its own server and takes port 11434; the brew service then sits silently in
`error` and its upgrades never take effect — see [SETUP.md](docs/SETUP.md).

Download `Charoite.dmg` from the [latest release](https://github.com/charoiteai/Charoite_audio/releases/latest)
and drag the app into Applications — the disk image window shows where.
Release builds are signed with a Developer ID certificate and notarised by
Apple, so the app opens with a plain double click. If you build the app
yourself (or a release was cut without the signing secrets — the release
notes say so), the bundle is ad-hoc signed — or signed but not notarised —
and macOS blocks the first launch: System Settings → Privacy & Security → *Open Anyway* (or
`xattr -d com.apple.quarantine /Applications/Charoite.app`). Right-click →
Open no longer works on macOS 15+.

After that the app updates itself: when a new version is out, a line with a
button appears on the Today tab. Before the swap the download must match a
manifest signed with the maintainer's own key (it never enters GitHub or CI)
and carry the project's Apple Developer ID signature — otherwise the update
is cancelled. Your old copy stays in place until the swap succeeds, and an
update will not even start while a meeting is being recorded — the restart
would cut the recording short. `Charoite.app.zip` sits next to the image: it
is what the app updates from, and you can unpack it by hand.

Everything else happens in the interface: the first-run wizard asks for your
name and graph folder, shows model sets sized to your machine's memory and
installs them with a button; macOS asks for microphone and system-audio
permissions itself. The app keeps its data — config, transcripts,
recordings, logs — in `~/Library/Application Support/Charoite`
(Settings → Connection → Data folder changes it). The interface and meeting
documents follow `sufler.language` in that config — Russian out of the box;
`en` or `zh` switches both after a restart.

Live transcript and the meeting thread, hints and instant answers, questions
and briefs over the archive, a local chat with graph memory, dictation (⌥⌘D),
voice notes (⌥⌘N) and a diary (⌥⌘J). Before offering to record, the app
checks the real meeting path: python runtime,
daemon and config, dependencies, microphone and audio inputs, Ollama models
and the graph folder. A missing `bge-m3` or the optional graph is shown as a
limitation, not as an indistinguishable "failure".

If some or all graph files are unreadable when recording starts, Charoite
keeps whatever startup context is still readable, shows an informational
notice instead of an error, and continues recording.

**Option B — from source** (development, custom build):

```bash
git clone https://github.com/charoiteai/Charoite_audio && cd Charoite_audio
python3 -m venv .venv && .venv/bin/pip install .
cp config/config.example.en.yaml config/config.yaml   # English preset; fill in user_name and graph_dir
CHAROITE_ROOT="$PWD" .venv/bin/python src/main.py     # live transcript + hints in the terminal
```

`CHAROITE_ROOT` names the data folder: the daemon, `src/main.py`, the
transcript rebuild and the importer never guess it from where the code lies —
without it they stop with a one-line recipe and exit code 5. The Russian preset is
`config/config.example.yaml`, the Chinese one `config/config.example.zh.yaml`.

To build the app with the embedded runtime yourself:
`scripts/build_embedded_python.sh && app/make_app.sh`.

Something not working? One command shows what is missing and how to fix it:

```bash
.venv/bin/python scripts/doctor.py
```


**No meetings yet?** Point `graph_dir` at the bundled [demo graph](demo)
(Russian), `demo/graph_en` (English) or `demo/graph_zh` (Chinese) and ask
«что решили по платёжному провайдеру?» / "what did we decide about the
payment provider?" — see the product working before recording anything.
One command validates the whole retrieval loop: `.venv/bin/python scripts/memory_bench.py --demo` (`--demo-en`, `--demo-zh` for the other two).
Got old recordings? One command imports a meeting file (audio/text/Zoom-subtitles) into the archive and the graph: `CHAROITE_ROOT="$PWD" .venv/bin/python scripts/import_meeting.py file --date 2026-07-15`. Or drop the file on the app's External recording tab, or set a watched folder (Settings → Recording import) — recordings dropped there become meetings on their own. Recordings from the stock iPhone Voice Memos app can flow in the same way (opt-in, `audio.voice_memos_bridge`). A replacement dictionary (`sufler.vocabulary`) fixes terms the STT keeps mangling, everywhere at once.

STT models download automatically on first run (GigaAM via `onnx_asr`). Live diarization ("Speaker 1/2/…" per voice) takes one command, which installs both models — embeddings, then segmentation (in the app — a button in the first-run wizard):

```bash
.venv/bin/python scripts/get_models.py --diar    # embedding choices: --list
```

Without both files Charoite still works, but labels follow channels (you vs. the other side) and the daemon says so when the meeting starts. Embeddings without segmentation leave live labels in a simplified mode and skip re-labelling after the meeting. Details in [docs/DIARIZATION.md](docs/DIARIZATION.md).

Optional: the post-meeting pass can run on [Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) (MLX port) instead of sherpa — `sufler.diarize_backend: nemotron`. Its environment is installed once on your command (`scripts/install_engine.py nemotron`, or the Nemotron button in the app, which checks the config first); when selected it also covers microphone-only recordings. Details in [docs/DIARIZATION.md](docs/DIARIZATION.md#post-meeting-pass-on-nemotron).

## Windows client (app-windows/, pilot MVP)

A thin Tauri v2 desktop client for Windows x86_64 ([app-windows/](app-windows)) runs the same Python daemon over NDJSON with native WASAPI loopback capture (system call audio + microphone without virtual audio drivers). It ships a four-tab zero-npm UI (Recording & Live Transcript, Meetings & Protocol, Memory Search, Settings & Diagnostics) and a self-contained portable pilot bundle (`Charoite-Windows-Pilot-x86_64.zip`) built in CI on `windows-latest`. See [app-windows/README.md](app-windows/README.md) for architecture and build instructions.

## iPhone companion (app-ios/)

The phone is the microphone on the table, the Mac stays the brain. The
SwiftUI companion ([app-ios/](app-ios)) records meetings, voice notes
and diary entries (background-safe, with a Live Activity timer and a Stop
button in the Dynamic Island), drops files into a user-chosen iCloud Drive folder with
an on-device outbox queue — and reads the graph back: a meetings feed
and task checkboxes straight from the same markdown files Obsidian and
the Mac app see. Build with XcodeGen: `cd app-ios && xcodegen generate`,
then open `CharoiteiOS.xcodeproj`.

Opening the app starts recording right away (a setting, on by default), and
an App Intent "Start recording in Charoite" does the same from Siri,
Shortcuts or the Action button. A call mid-recording is a pause, not a loss:
the microphone goes to the call, and when it ends the app waits up to a
minute for the input and continues the same file; if the input never comes
back, the meeting continues in a new file. If the system never reports the
end of the call (iOS does not guarantee it), the app checks the input itself
— every half a minute after the first one — and resumes as soon as the
microphone is free.

## Android companion (app-android/)

The same role for a tablet or an Android phone
([app-android/](app-android)): background recording through a foreground
service, an on-device queue, the meetings feed and task checkboxes from
the same markdown files. Recordings are written as 16 kHz mono WAV —
exactly what recognition needs, and a format that survives a crash —
and land in a folder you pick once; the Mac sees that folder through
Syncthing or any sync tool. The app holds no network permissions at all.
Build: `cd app-android && ./gradlew assembleDebug`.

## Documentation

- [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Maintenance](MAINTENANCE.md) · [Releasing](docs/RELEASING.md)

- [Manifesto](MANIFESTO.md) — why local models run the conveyor and a strong model runs the graph
- [Setup](docs/SETUP.md) — install, config, system audio, permissions, first run
- [Practical user guide](docs/USER_GUIDE.md) — the complete path from readiness to a result card and retry
- [Data and recovery](docs/DATA_AND_RECOVERY.md) — storage, retention, backups and safe recovery
- [Features](docs/FEATURES.md) — everything Charoite does, live and post-meeting
- [Experimental live feed](docs/live-feed.md) — chronological grounded meeting feed and release gates
- [Architecture](docs/ARCHITECTURE.md) — the daemon, two-pass diarization, graph pipeline, layer boundaries
- [Live invariants](docs/INVARIANTS.md) — audio buffer accounting and honest device degradation contracts
- [Models](docs/MODELS.md) — why these defaults, with benchmarks; **RAM presets for macOS (8/16/32/64 GB; on 4 GB — STT only) and iOS**
- [Privacy](PRIVACY.md) · [Privacy checks](docs/PRIVACY_CHECKS.md) — what stays local, opt-in cloud switches and reproducible pre-publication checks
- [Security](SECURITY.md) — the threat model: what leaves the machine, prompt-injection isolation, supply chain
- [Diarization](docs/DIARIZATION.md) — embeddings, segmentation, Nemotron and tuning
- [Design](docs/DESIGN.md) — shared tokens and UI conventions for macOS and iOS
- [Packages](packages/README.md) · [Scripts](scripts/README.md) · [Tests](tests/README.md) · [Devlog](devlog/README.md) · [macOS app](app/README.md) · [Windows client](app-windows/README.md) · [iOS](app-ios/README.md) · [Android](app-android/README.md)

## Privacy

See [PRIVACY.md](PRIVACY.md). Short version: no telemetry; meeting processing uses local services by default. Explicitly enabled cloud features or `llm.allow_remote: true` can send transcript or graph text off this Mac. Two named exceptions outside the cloud layer: a version check against GitHub's public API (no meeting content is sent, but the request reveals your IP and use of Charoite; `sufler.check_updates: false` turns it off) and model downloads; `CHAROITE_NO_CLOUD=1` skips the version check and refuses the daemon's own on-demand download (an install you start yourself is your explicit action). Recordings auto-delete after `record_keep_days`. Voice embeddings live only in RAM during a meeting; no voice prints are stored.

## Status

Public beta — the current version is on the [Releases page](https://github.com/charoiteai/Charoite_audio/releases/latest). Issues and feedback welcome; questions go to [Discussions](https://github.com/charoiteai/Charoite_audio/discussions). The native macOS app lives in [app/](app) — build with `app/make_app.sh`; the pilot Windows client is in [app-windows/](app-windows); the iPhone companion is in [app-ios/](app-ios) and the Android one in [app-android/](app-android). Roadmap in [ROADMAP.md](ROADMAP.md): Windows pilot stabilization, direct Wi-Fi delivery from phones, bringing multi-hop graph memory into the app's Memory screen, the iPhone companion in the App Store and graph nodes inside the app.

If Charoite is useful to you, a ⭐ helps other people find it.

## License

Apache-2.0.
