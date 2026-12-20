# Charoite（紫龙晶）

[![CI](https://github.com/charoiteai/Charoite_audio/actions/workflows/ci.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/ci.yml) [![swift-tests](https://github.com/charoiteai/Charoite_audio/actions/workflows/swift-tests.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/swift-tests.yml) [![windows-app](https://github.com/charoiteai/Charoite_audio/actions/workflows/windows-app.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/windows-app.yml) [![CodeQL](https://github.com/charoiteai/Charoite_audio/actions/workflows/codeql.yml/badge.svg)](https://github.com/charoiteai/Charoite_audio/actions/workflows/codeql.yml) ![License](https://img.shields.io/badge/license-Apache--2.0-blue) ![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20preview%20%7C%20iOS%20%C2%B7%20Android-lightgrey) ![Local](https://img.shields.io/badge/cloud-none%20by%20default-success) [![Release](https://img.shields.io/github/v/release/charoiteai/Charoite_audio)](https://github.com/charoiteai/Charoite_audio/releases)

**本地优先的 AI 会议助手：说话人分离 + 自更新知识图谱。会议处理默认在本机进行。**

启用云端或远程模型功能后，逐字稿或图谱文本会发送到本机之外。更新检查和模型下载也会使用网络。接收方、设置与限制见 [PRIVACY.md](PRIVACY.md)。

*[English](../../README.md) · [Русский](../ru/README.md)*

> **[宣言：local-first ≠ local-only](MANIFESTO.md)** — 数月真实会议教会我们的
> 事：本地模型在哪里出色、为什么知识图谱由强模型维护。数字、边界，
> 以及能证明我们错了的那个测试。

![Charoite 应用 — 带来源引用的档案问答（英文界面）](../img/app-main-en.png)

![会议任务 — 图谱中所有复选框汇于一窗（英文界面）](../img/app-tasks-en.png)

Charoite 倾听您的会议（麦克风 + 系统声音，无需机器人入会），本地转写、区分说话人、会议进行中即时回答问题，会后自动构建 Obsidian 知识图谱：人物、系统、决定和贯穿性主题在所有会议之间被持续记住。

## 为什么选 Charoite

- **默认 100% 本地。** 音频、语音识别（俄语支持流式 Silero VAD + GigaAM v4 int8）、说话人分离、LLM 摘要——全部在您的机器上（Ollama + ONNX）。无云端、无遥测、无账号。可选的云端层默认关闭。
- **真正可用的说话人分离。** 会议中实时显示「说话人 1/2/…」标签，会后对完整录音离线重建——每位说话人的段落干净利落。有人自我介绍时姓名自动关联——绝不靠猜，并可在会议卡片中直接重命名或合并说话人。
- **知识图谱，而不是笔记堆。** 会议成为记录；人物、系统、决定成为 Markdown 节点；反复出现的主题成为带状态和历史的「核心」。Markdown 文件夹之上还有可随时重建的本地 SQLite 图谱索引，记录决策时间线、未决事项，并支持可选的多跳图谱检索（`sufler.graph_ppr`，默认关闭）。会议中 Charoite 会低声提示：「⏮ 7月15日讨论过，当时的状态是……」。
- **主题档案。** 夜间由本地模型为每个贯穿性主题生成综述：当前状态、时间线、已定事项、未决问题、相关人员——每一条都链接到来源节点。检索**优先**查询档案索引，因此「这个主题现在怎么样」由一份写好的综述回答，而不是十几个零散片段。重建按时间预算增量推进：未变动的主题不惊动模型，夜间时间预算耗尽或收到 `SIGTERM` 时保留已完成工作，重建时保留「作者修改」小节。
- **云端模型——可选，每一步都可选。** 五个开关默认全部关闭，逐项启用：会后复盘（`cloud_enrich`）、对话节奏中的第二意见（`cloud_live`，另有 `cloud_hints` 细化每条提示）、带修改权限的档案复核（`cloud_edit_graph`）——这些通过 Claude CLI 按订阅运行，环境中不放 API 密钥。第五个 `cloud_engine` 把整个对话交给你指定的 OpenAI 兼容网关（密钥放在单独文件里），笔记本从此不必常驻大模型。哪些内容会上云、哪些永不上云——见 [PRIVACY.md](PRIVACY.md)。
- **每场会议的分层文档**：一分钟摘要（含与过往会议的关联）→ 会议纪要 → 复盘（基于实时脉络精修）→ 带按句时间轴音频回放的完整逐字稿。想读多深读多深。
- **实时辅助**：屏幕上的会议脉络与实验性[时间线动态](../live-feed.md)（示例配置已启用；未设置该开关时保留经典模式）、对方向您提问时的即时本地回答（⚡）、会中一键手动书签（`🔖`、`⌘⇧M`，自动带入纪要与复盘）、按需生成的最近几分钟摘要、实时纪要草稿、语音笔记和听写。
- **Claude Code 与 MCP 工具。** MCP 服务器（`src/mcp_server.py`）提供进行中的会议工具（状态、逐字稿、笔记、提示、纪要、图谱更新）以及只读记忆与图谱工具（`sufler_search_memory`、`sufler_dossier`、`sufler_meetings`、`sufler_tasks`、`sufler_node`、`sufler_open_loops`、`sufler_timeline`、`sufler_dossier_sections`）。只有在注册时指定了数据文件夹（`CHAROITE_ROOT`）才会工作——见[安装](SETUP.md)。
- **中文原生的 LLM。** 默认主模型是 Qwen（阿里巴巴出品）——中文就是它的母语；语音识别用 Whisper（`stt.backend: whisper`，`language: zh`），或专为中文的 SenseVoice（`stt.backend: sensevoice`，模型用 `get_models.py --stt sensevoice` 安装）。

## 与其他方案的对比

|  | 云端会议助手 | 本地转写工具 | **Charoite** |
|---|:---:|:---:|:---:|
| 音频留在您的机器上 | ✗ | ✓ | ✓ |
| 无机器人加入通话 | 视情况 | ✓ | ✓ |
| 说话人分离 | ✓ | 少见 | ✓ |
| 会议进行中的实时提示 | ✓ | ✗ | ✓ |
| 跨会议记忆（知识图谱） | ✗ | ✗ | ✓ |
| 完全离线可用¹ | ✗ | ✓ | ✓ |
| 开源 | 少见 | 视情况 | ✓ |

¹ 请先安装模型，保持模型地址为本机地址，关闭云端功能和更新检查，并且不要启动下载。

云端助手很聪明，但您的对话存放在别人的服务器上。本地转写工具保护隐私，
却在会议结束的那一刻就忘掉它。Charoite 将默认本地处理与跨会议记忆结合起来。
启用可选的云端或远程模型处理会改变会议文本的接收方；详见 [PRIVACY.md](PRIVACY.md)。

## 系统要求

- Apple Silicon Mac（M1 及以上），原生 macOS 应用需要 macOS 14+（Windows x86_64 试点客户端位于 [app-windows/](app-windows/README.md)）；建议 16 GB 内存——8 GB 可运行一个轻量模型，32 GB 与 64 GB 可用更大的方案（见下表）
- [Ollama](https://ollama.com) — 哪些模型放得下，见下方内存表
- Python 3.11+（仅在从源码运行时需要——应用自带运行环境）
- 通话声音通过 macOS 自身（ScreenCaptureKit）捕获，无需设置：系统只会请求一次权限。仅在权限被拒绝、或不经应用直接在终端运行时（ScreenCaptureKit 音频流由应用建立）才需要 [BlackHole](https://existential.audio/blackhole/)
- 语音识别：应用内置运行环境可运行 GigaAM（俄语）与 SenseVoice（中文及另外四种语言；模型用 `scripts/get_models.py --stt sensevoice` 安装）；Parakeet 与 Whisper 需从源码安装（`pip install .`），或用 `scripts/build_embedded_python.sh --extras` 构建应用包
- 可选：[Obsidian](https://obsidian.md) 浏览图谱

## 按内存选模型

一切本地运行。STT（约1 GB）和说话人分离（约0.5 GB）恒定；随内存扩展的是 LLM。全程 `num_ctx: 8192`。语义搜索需另加 `bge-m3`（约1.2 GB）——16 GB 以上推荐开启。

| 内存 | 主 LLM | 轻量 LLM | 图谱 | 能得到什么 |
|----|----|----|----|----|
| **8 GB** | `qwen3.5:4b`（3.2 GB） | 同左 | 有 | 一个模型兼顾两种角色；核心复核关闭——它会拉起 `bge-m3`，而它放不下 |
| **16 GB** | `qwen3.5:4b`（3.2 GB） | 同左 | 有 | 与 8 GB 相同的模型，另加语义核心复核（`bge-m3` 放得下） |
| **32 GB** | `qwen3.8:27b-mlx`（16.9 GB） | `qwen3.5:4b` | 有 | 引用更准确（96%）；解析慢三倍，但它在后台运行 |
| **64 GB+** | `qwen4:35b-a3b`（24 GB 显存 / 35 GB 磁盘） | `qwen3.5:4b` | 有 | 日常配置（Ollama 0.40.21+）：MLX nvfp4，单轮比 `qwen3.6:35b-mlx` 多 19% 决定且引文 100% 可核验 |

以上数字来自 8 月 19 日在三场真实会议上的基准测试（`scripts/bench_extract.py`，
沿用 8 月 14 日的方法）。它同时废除了「低于 16 GB 关闭图谱」的旧规则：
`qwen3.5:4b` 解析了全部三场会议（31 条决定、30 个核心、96% 引用），发现比
`gemma4:12b` 更多，且快三倍。破坏 JSON 模式的不是参数量级，而是具体模型：
`GigaChat3.1-10B` 有六分之五的分片没有给出解析，因此未列入表格。

4 GB 只跑 STT；`llm.base_url` 指向你自己的另一台机器仅在显式设置 `llm.allow_remote: true` 时有效（逐字稿会离开本机；`CHAROITE_NO_CLOUD` 下被拒绝，见 `docs/MODELS.md`）。

**手机**：目前不运行任何模型——iPhone 与 Android 伴侣应用只负责录音和投递，
其余一切都在 Mac 上完成。设备端的 STT 与轻量生成（iOS 26+ 上借助内置的约 3B
Foundation Models）只是计划，尚未发布。完整的 macOS 模型表、手机计划和选型依据：
[docs/zh/MODELS.md](MODELS.md)。

## 快速开始

**方式 A — macOS 应用（推荐）。** Python 已内置于应用中：无需 `git clone`、
`venv` 或 `pip`。只需安装语言模型：

模型运行时与模型由应用**自行安装**：首次启动时它会显示缺少什么，并给出一个
按钮——无需终端。

如果你更愿意手动安装：

```bash
brew install ollama && brew services start ollama
```

那么请**要么装 brew，要么装 Ollama.app，不要同时装。** Ollama 应用会启动自己的
服务端并占用 11434 端口，此后 brew 服务只会悄悄停在 `error` 状态，其升级也不会
生效——详见 [SETUP.md](SETUP.md)。

从[最新发布](https://github.com/charoiteai/Charoite_audio/releases/latest)下载
`Charoite.dmg`，把应用拖入「应用程序」—— 映像窗口会指明位置。发布版本已用
Developer ID 证书签名并经 Apple 公证，双击即可打开。若你自行构建应用（或某个
发布在没有签名密钥的情况下产出 —— 发布说明会注明），则为 ad-hoc 签名（或已签名
但未公证），首次启动会被 macOS 拦截：系统设置 → 隐私与安全性 → *仍要打开*（或执行
`xattr -d com.apple.quarantine /Applications/Charoite.app`）。macOS 15+ 上
右键 → 打开已失效。

之后应用会自行更新：有新版本时，「今天」标签页会出现一行带按钮的提示。替换之前，
下载内容必须与用维护者私钥签名的清单一致（该私钥从不进入 GitHub 或 CI），并带有
本项目的 Apple Developer ID 签名——否则取消更新。旧副本在替换成功前一直保留；而在
录制会议期间更新根本不会开始 —— 重启会中断录音。映像旁边还有 `Charoite.app.zip`：
应用更新用的就是它，也可以手动解压。

其余步骤都在界面中完成：首次运行向导询问姓名与图谱文件夹，展示匹配本机内存的
模型方案并一键安装；麦克风与系统音频权限由 macOS 自行询问。应用把自己的数据——
配置、逐字稿、录音、日志——放在 `~/Library/Application Support/Charoite`
（在 设置 → 连接 → 数据文件夹 中可更改）。界面和会议文档都跟随该配置中的
`sufler.language`——出厂为俄文；设为 `zh` 或 `en` 并重启后两者一起切换。

实时逐字稿与会议脉络、提示与即时回答、档案问答与简报、带图谱记忆的本地聊天、
听写（⌥⌘D）、语音笔记（⌥⌘N）和日记（⌥⌘J）。在提供录制按钮前，应用会检查真实会议链路：python 运行
环境、守护进程与配置、依赖、麦克风与音频输入、Ollama 模型以及图谱文件夹。
缺少 `bge-m3` 或可选图谱会明确显示为功能限制，而不会伪装成原因不明的“故障”。

**方式 B — 从源码运行**（开发、自定义构建）：

```bash
git clone https://github.com/charoiteai/Charoite_audio && cd Charoite_audio
python3 -m venv .venv && .venv/bin/pip install .
cp config/config.example.zh.yaml config/config.yaml   # 填入 user_name 和 graph_dir
CHAROITE_ROOT="$PWD" .venv/bin/python src/main.py     # 终端里的实时逐字稿 + 提示
```

`CHAROITE_ROOT` 指明数据文件夹：守护进程、`src/main.py`、逐字稿重建和导入都不会
根据代码所在位置去猜——没有它，它们会给出一行修复方法并以退出码 5 停止。英文预设是
`config/config.example.en.yaml`，俄文预设是 `config/config.example.yaml`。

自行构建带内置运行环境的应用包：
`scripts/build_embedded_python.sh && app/make_app.sh`。

哪里不工作？一条命令告诉你缺什么、怎么修：

```bash
.venv/bin/python scripts/doctor.py
```


**还没有会议？** 把 `graph_dir` 指向内置的[中文演示图谱](demo/README.md)（`demo/graph_zh`；英文为 `demo/graph_en`，俄文为 `demo/graph`），问一句「支付服务商最后定了哪一家？」——录音之前就能看到产品的样子。一条命令验证整个检索闭环：`.venv/bin/python scripts/memory_bench.py --demo-zh`（英文 `--demo-en`，俄文 `--demo`）。已有旧录音？一条命令把会议文件（音频/文本/Zoom字幕）导入档案和图谱：`CHAROITE_ROOT="$PWD" .venv/bin/python scripts/import_meeting.py 文件 --date 2026-07-15`。或把文件拖到应用的「外部录音」标签页，或指定监视文件夹（设置 → 录音导入）——放进去的录音自动成为会议。iPhone 自带「语音备忘录」的录音也可以走同一条路（需主动开启，`audio.voice_memos_bridge`）。替换词典（`sufler.vocabulary`）可修正 STT 总写错的术语——一处声明，处处生效。

STT 模型首次运行自动下载。实时说话人分离（按声音区分的「Собеседник 1/2/…」）只需一条命令，它会安装两个模型——先是嵌入，然后是分段（在应用中是首次运行向导里的一个按钮）：

```bash
.venv/bin/python scripts/get_models.py --diar    # 嵌入模型可选：--list
```

没有这两个文件 Charoite 也能工作，只是标签按声道区分（你 vs. 对方），并且守护进程会在会议开始时说明这一点。只有嵌入、没有分段时，实时标注停留在简化模式，会后也不会重新标注说话人。详见 [docs/zh/DIARIZATION.md](DIARIZATION.md)。

## Windows 客户端（app-windows/，试点 MVP）

面向 Windows x86_64 的轻量 Tauri v2 桌面客户端（[app-windows/](app-windows/README.md)）通过 NDJSON 驱动同一 Python 守护进程，并使用原生 WASAPI loopback 捕获系统通话音频与麦克风（无需虚拟音频驱动）。界面包含四个无 npm 依赖的标签页（录音与实时逐字稿、会议与纪要、记忆检索、设置与诊断），CI 在 `windows-latest` 上自动构建独立便携包 `Charoite-Windows-Pilot-x86_64.zip`。架构与构建见 [app-windows/README.md](app-windows/README.md)。

## iPhone 伴侣应用（app-ios/）

手机是桌上的麦克风，大脑仍在 Mac。SwiftUI 伴侣应用
（[app-ios/](app-ios/README.md)）录制会议、语音笔记和日记条目（后台安全，并在
灵动岛显示 Live Activity 计时器与「停止」按钮），通过设备本地的发件队列把文件放入你选定的
iCloud Drive 文件夹——同时把图谱读回来：会议动态与任务复选框，直接来自
Obsidian 和 Mac 应用所看到的同一批 markdown 文件。使用 XcodeGen 构建：
`cd app-ios && xcodegen generate`，然后打开 `CharoiteiOS.xcodeproj`。

打开应用即开始录音（一项设置，默认开启）；App Intent「用 Charoite 开始录音」可从
Siri、快捷指令或操作按钮做同样的事。录音途中来电是暂停而非丢失：麦克风暂时交给通话，
通话结束后应用最多等待一分钟让输入恢复，并继续写入同一个文件；若输入始终没有回来，
会议就在新文件中继续。若系统没有通知通话结束（iOS 并不保证），应用会自行检查输入——
第一分钟之后每半分钟一次——并在麦克风空闲时立即恢复录音。

## Android 伴侣应用（app-android/）

平板或 Android 手机上的同一角色（[app-android/](app-android/README.md)）：通过
前台服务后台录音、设备本地队列、来自同一批 markdown 文件的会议动态与任务
复选框。录音以 16 kHz 单声道 WAV 写入——正是识别所需要的，也是一种能挺过
崩溃的格式——并落入你只需选择一次的文件夹；Mac 通过 Syncthing 或任意同步
工具看到该文件夹。该应用完全不持有任何网络权限。构建：
`cd app-android && ./gradlew assembleDebug`。

## 文档

- [路线图](ROADMAP.md) · [参与贡献](CONTRIBUTING.md) · [维护说明](MAINTENANCE.md) · [发布流程](RELEASING.md)

- [宣言](MANIFESTO.md) — 为什么流水线交给本地模型、图谱交给强模型
- [安装](SETUP.md) — 依赖、配置、系统音频、权限、首次运行
- [用户实用指南](USER_GUIDE.md) — 从就绪检查到结果卡片与重试的完整流程
- [数据与恢复](DATA_AND_RECOVERY.md) — 存储位置、保留期、备份与安全恢复
- [功能](FEATURES.md) — Charoite 在会议中和会后能做的一切
- [实验性时间线动态](../live-feed.md) — 本地时间线会议动态与发布门槛
- [架构](ARCHITECTURE.md) — 守护进程、两遍说话人分离、图谱流水线、分层边界
- [实时链路不变量](INVARIANTS.md) — 音频缓冲区完整性与设备异常降级契约
- [模型](MODELS.md) — 为什么是这些默认值，附基准测试；**macOS（4/8/16/32/64 GB）与 iOS 的内存预设**
- [隐私](PRIVACY.md) · [隐私校验](../PRIVACY_CHECKS.md) — 本地默认边界、可选云端开关与可复现发布前检查
- [安全](SECURITY.md) — 威胁模型：什么会离开本机、prompt injection 隔离、供应链
- [说话人分离](DIARIZATION.md) — 嵌入与分段模型、Nemotron 和调优
- [设计](DESIGN.md) — macOS 与 iOS 共用的设计令牌和界面约定
- [包](../../packages/README.md) · [脚本](scripts/README.md) · [测试](tests/README.md) · [开发日志](../../devlog/README.md) · [macOS 应用](app/README.md) · [Windows 客户端](app-windows/README.md) · [iOS](app-ios/README.md) · [Android](app-android/README.md)

## 隐私

见 [PRIVACY.md](PRIVACY.md)。简而言之：无遥测；会议处理默认使用本地服务。明确启用云端功能或 `llm.allow_remote: true` 后，逐字稿或图谱文本可以发送到 Mac 之外。云层之外有两个明确列出的例外：向 GitHub 公共 API 查询版本（不发送会议内容，但请求会暴露 IP 和使用 Charoite 这一事实；`sufler.check_updates: false` 可关闭）以及模型下载；`CHAROITE_NO_CLOUD=1` 会跳过版本检查，并拒绝守护进程在运行中自行下载权重（你亲自发起的安装属于你的明确操作）。录音在 `record_keep_days` 天后自动删除。声纹向量只存在于会议进行时的内存中——不保存任何声纹。

## 状态

公开测试版——当前版本见[发布页](https://github.com/charoiteai/Charoite_audio/releases/latest)。欢迎 Issues 和反馈；提问请到 [Discussions](https://github.com/charoiteai/Charoite_audio/discussions)。原生 macOS 应用在 [app/](app/README.md)，构建命令 `app/make_app.sh`；Windows 试点客户端在 [app-windows/](app-windows/README.md)；iPhone 伴侣应用在 [app-ios/](app-ios/README.md)，安卓伴侣应用在 [app-android/](app-android/README.md)。macOS 界面、手机应用、会议文档、图谱内容和提示已支持中文。路线图见 [ROADMAP.md](ROADMAP.md)：Windows 试点稳定化、手机经 Wi-Fi 直接投递录音、把多跳图谱检索接入应用内「记忆」页面、iPhone 伴侣应用上架 App Store，以及在应用内查看图谱节点。

如果 Charoite 对您有用，一颗 ⭐ 能帮助更多人找到它。

## 许可证

Apache-2.0。
