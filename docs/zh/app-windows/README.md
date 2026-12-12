# Charoite Windows 客户端（`app-windows/`）

*[English](../../../app-windows/README.md) · [Русский](../../ru/app-windows/README.md) · [**中文**]*

面向 Windows x86_64 的轻量 Tauri v2 桌面客户端（试点 MVP）。

## 架构与 MVP 界面

- **音频采集（`src-tauri/src/wasapi_capture.rs`、`src-tauri/src/pcm_stream.rs`）：**
  通过 WASAPI loopback 捕获 Windows 系统音频（在默认输出设备上以 `PollingShared` 模式运行，
  200 ms 环形缓冲区、完整排空数据包、原生混音格式回退与挂钟静音补齐）以及麦克风输入。
  以 `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE` 写入持续增长的单声道 `s16le` `.pcm` 文件，
  并原子发布 `data/sck_stream.json`（`engine: "wasapi"`）供 `src/audio.py::TapStreamCapture` 读取。
- **守护进程桥接（`src-tauri/src/daemon_bridge.rs`）：**
  携带 `CHAROITE_ROOT`、`PYTHONUTF8=1`、`PYTHONUNBUFFERED=1` 和 `CREATE_NO_WINDOW` 启动
  `python.exe src/daemon.py`，将 NDJSON 事件流式传给界面，在 Rust 侧处理 `autostop`，并在提前退出时清理孤儿音频进程。
- **设置与便携包（`src-tauri/src/settings.rs`）：**
  自动探测 `charoite-windows.exe` 旁的内置 `python/python.exe` 与 `code/src/daemon.py`，将自定义路径写入
  `shell.json`，并原子修改 `config/config.yaml`，支持本地 Ollama 或双开关云端门禁
  （`llm.engine: cloud` + `sufler.cloud_engine: true`；API 密钥仅保存在 `data_root` 或
  `~/.config/charoite` 下经校验的 `llm.cloud_key_file` 中，绝不写入 `config.yaml`）。
- **工作区与纪要（`src-tauri/src/workspace.rs`）：**
  提供会议库（`Встречи-архив` + `transcripts/`）、安全文档查看器（拦截路径穿越）、通过
  `scripts/protocol.py` 导出规范会议协议、不区分大小写的本地图谱与逐字稿搜索，以及 Python/ONNX 环境诊断。
- **零 npm 界面（`ui/`）：**
  基于纯 HTML/CSS/JS 的四标签页界面（录音与实时逐字稿、会议与纪要、记忆检索、设置与诊断），支持最小化到系统托盘。
- **诊断命令行（`charoite-win-diag`）：**
  - `charoite-win-diag devices` — 输出 WASAPI 播放/采集设备的 JSON 清单。
  - `charoite-win-diag synthetic-stream <data_root> [duration_ms] [sample_rate]` — 生成用于 CI 验证的双声道合成实时 PCM 流。

## 便携试点包

在 Windows x86_64 上构建独立 ZIP 包（`Charoite-Windows-Pilot-x86_64.zip` + `.sha256`）：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File app-windows/tools/build_pilot_bundle.ps1 -OutDir dist-windows
```

该脚本按 `SHA256SUMS` 校验独立版 CPython 3.12，使用 `--require-hashes -r requirements-runtime-windows.lock`
安装全部 Windows x86_64 依赖（可通过 `.venv/bin/python scripts/lock_runtime_deps.py windows` 重新生成），
执行 ONNX/PII 导入冒烟测试，并打包两个 Rust 发布二进制。`.github/workflows/windows-app.yml` 会在
`windows-latest` 上自动构建、校验并上传该试点构建产物。
