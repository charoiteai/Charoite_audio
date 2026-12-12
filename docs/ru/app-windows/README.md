# Клиент Charoite для Windows (`app-windows/`)

*[English](../../../app-windows/README.md) · [**Русский**] · [中文](../../zh/app-windows/README.md)*

Тонкий десктопный клиент Charoite на Tauri v2 для Windows x86_64 (пилотный MVP).

## Архитектура и экраны MVP

- **Захват звука (`src-tauri/src/wasapi_capture.rs`, `src-tauri/src/pcm_stream.rs`):**
  Захватывает системный звук Windows через WASAPI loopback (`Direction::Capture` на устройстве
  вывода по умолчанию в режиме `PollingShared` с кольцевым буфером 200 мс, полным вычитыванием
  пакетов, откатом на нативный mix-формат и выравниванием тишины по системным часам) и микрофон.
  Пишет растущие моно `s16le` `.pcm`-файлы с флагами `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`
  и атомарно публикует `data/sck_stream.json` (`engine: "wasapi"`) для `src/audio.py::TapStreamCapture`.
- **Мост к демону (`src-tauri/src/daemon_bridge.rs`):**
  Запускает `python.exe src/daemon.py` с `CHAROITE_ROOT`, `PYTHONUTF8=1`, `PYTHONUNBUFFERED=1`
  и `CREATE_NO_WINDOW`, передаёт NDJSON-события в интерфейс, обрабатывает `autostop` на стороне Rust
  и завершает осиротевшие процессы захвата звука при раннем выходе.
- **Настройки и переносимый бандл (`src-tauri/src/settings.rs`):**
  Автоматически находит встроенные `python/python.exe` и `code/src/daemon.py` рядом с
  `charoite-windows.exe`, сохраняет пользовательские пути в `shell.json` и атомарно правит
  `config/config.yaml` с двухключевым гейтом облака (`llm.engine: cloud` + `sufler.cloud_engine: true`;
  живой чат идёт без маски на указанный OpenAI-совместимый шлюз, а API-ключ хранится строго в
  проверенном `llm.cloud_key_file` внутри `data_root` или `~/.config/charoite`, никогда не внутри
  `config.yaml`) либо локальной Ollama.
- **Рабочее пространство и протокол (`src-tauri/src/workspace.rs`):**
  Библиотека встреч (`Встречи-архив` + `transcripts/`), безопасный просмотр документов (защита от
  выхода за каталог), экспорт канонического протокола через `scripts/protocol.py`, регистронезависимый
  локальный поиск по графу и стенограммам, диагностика окружения Python и ONNX.
- **Интерфейс без npm (`ui/`):**
  Четыре вкладки на чистых HTML/CSS/JS («Запись и стенограмма», «Встречи и протокол», «Поиск по памяти»,
  «Настройки и диагностика») со сворачиванием в системный трей.
- **Диагностический CLI (`charoite-win-diag`):**
  - `charoite-win-diag devices` — выводит JSON-список аудиоустройств WASAPI (render/capture).
  - `charoite-win-diag synthetic-stream <data_root> [duration_ms] [sample_rate]` — живой двухканальный
    синтетический PCM-поток для проверки в CI.

## Портативный пилотный бандл

Сборка автономного ZIP-архива (`Charoite-Windows-Pilot-x86_64.zip` + `.sha256`) на Windows x86_64:

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File app-windows/tools/build_pilot_bundle.ps1 -OutDir dist-windows
```

Скрипт проверяет автономный CPython 3.12 по `SHA256SUMS`, ставит все зависимости Windows x86_64
через `--require-hashes -r requirements-runtime-windows.lock` (пересобирается командой
`.venv/bin/python scripts/lock_runtime_deps.py windows`), прогоняет smoke-проверку импортов ONNX/PII
и упаковывает оба release-бинарника Rust. Workflow `.github/workflows/windows-app.yml` собирает,
проверяет и публикует этот пилотный артефакт автоматически на `windows-latest`.
