# 为什么选择这些模型

*[English](../MODELS.md) · [Русский](../ru/MODELS.md) · **中文***

一切都在本地运行。以下是每个默认选择的依据:我们在 M1 Max(32 GB)上的
基准测试,加上独立来源。每个选择都可以在配置中替换。标题中的 LLM 属于「完整」
配置（64 GB）；内存较小的机器从下文按 RAM 划分的预设中取用自己的组合，配置
模板则从 16 GB 组合起步。

## STT: GigaAM v4 int8（默认，自动回退 v3）

`gigaam-v4-e2e-rnnt`（`int8`，离线或无 VAD 时自动回退 `gigaam-v3-e2e-rnnt`），通过 [onnx_asr](https://github.com/istupakov/onnx-asr) 运行 —
由 [Sber](https://github.com/salute-developers/GigaAM) 开发的俄语 ASR 模型系列，MIT 许可。

- **速度**:3 秒的音频块在 M1 Max 上约 0.1–0.6 秒完成转写 — 实时逐字稿的
  延迟主要由 STT 决定,这留出了充足余量。刻意使用 CPU 执行提供程序：CoreML
  提供程序在 GigaAM 上运行时会崩溃，而 CPU 可达约 28 倍实时（17.6 秒音频用
  0.63 秒，2026-07-16 实测）。
- **俄语质量**:在真实会议上明显比 whisper-large-v3-turbo 更准确 —
  短音频块上的幻觉更少,对领域术语和缩写更稳健。
- **内置标点和大小写**(e2e 模型)— 这一点至关重要:句尾的 “?” 是触发
  即时回答的主要信号,并且逐字稿无需处理即可直接阅读。
- **实时流与离线重建（`gigaam-v4-e2e-rnnt`，`int8`）**：在 `onnx-asr >= 0.13.0`
  且启用 Silero VAD（`audio.chunk_mode: auto`，按 0.40 秒停顿切分最长 6 秒短语并带区间回声抑制）时，
  实时流与会后重建默认使用 `gigaam-v4-e2e-rnnt`（`int8`，速度约为 v3 fp32 的 2.5–3.5 倍，
  实时 WER 相比固定 3 秒切块减半）。无 Silero VAD 或离线缺少 v4 权重时自动记录原因并回退到 `gigaam-v3-e2e-rnnt`。
- 模型在首次使用时从 Hugging Face 下载。在 `CHAROITE_NO_CLOUD` 下下载被拒绝：
  缓存为空时 STT 会给出明确的错误，而不是在会议中途联网。

配置中的替代选项（`stt.backend`）：`whisper`(mlx,支持 100+ 种语言)、`parakeet`
(英语,速度极快)和 `sensevoice`（中文，见下文）。

## 主 LLM：qwen4:35b-a3b（64 GB+ 配置；前代：qwen3.6:35b-mlx）

在 64 GB+ 机器上，「完整」配置使用 `qwen4:35b-a3b`（需 Ollama 0.40.21+，
MLX nvfp4，约 24 GB 显存 / 35 GB 磁盘；单轮比 `qwen3.6:35b-mlx` 多 19% 决定且引文
100% 可核验，回退标签为 `qwen3.6:35b-mlx`）。下方引擎与 30B 级基准基于前代
`qwen3.6:35b-mlx` 测得：

MoE 架构:总参数约 35B,激活参数约 3B — 以小模型的速度提供 30B 级的质量。

- **我们在真实会议逐字稿上的基准测试**:首个 token 0.27 秒,完整回答
  2.2 秒 — 对比 dense 模型 gemma4:26b 的 1.08 秒 / 4.5 秒,同时更稳定地
  保持助手角色(gemma 会混淆发言人)。
- **生成速度**（M1 Max、32 GB、`num_ctx: 8192`，2026-08-08 两次相同条件实测）：
  `qwen3.6:35b-a3b` 约 27 tok/s，轻量的 `qwen3.5:4b` 约 32 tok/s。说话速度约为
  每秒 4-5 个 token，因此两者都跑在对话前面——重要的是每条提示的速度，而不是
  每小时的吞吐。
- **30B 级是结构化/图谱抽取的下限** — 这不是我们的偏好,而是行业观察:
  [LightRAG](https://github.com/hkuds/lightrag) 将 Qwen3-30B-A3B 列为
  实体抽取的合理下限;
  [Graphiti](https://github.com/getzep/graphiti) 警告过小的模型会破坏
  JSON schema;在 schema 引导的 KG 基准测试
  [OSKGC](https://ceur-ws.org/Vol-4041/paper1.pdf) 中,7–8B 模型比前沿
  模型低约 0.1 Micro F1,且在本体合规性上问题最大。Charoite 要构建
  知识图谱——完整配置的主模型正是这样选出来的，64 GB 上依然是 35B。但作为
  「不可低于」的硬性下限，这条规则并未成立：我们自己 8 月 19 日在三场真实
  会议上的基准显示，`qwen3.5:4b` 抽取图谱优于 `gemma4:12b`（31 条决定对 28，
  96% 对 100% 可核对引用），而破坏 JSON 的是具体模型（`GigaChat3.1-10B`，
  六分之五的分片），不是参数量级。详见下文「30B 下限已废除」。
- 所有调用均 `think: false`:推理模式会把输出移入 thinking 字段
  (content 为空),并增加约 10 秒延迟。

## 引擎：改用 MLX 构建而非 GGUF（2026-08-12 实测）

Ollama 以两个标签提供同一个 MoE：`qwen3.6:35b-a3b`（GGUF、llama.cpp、23 GB、
Q4_K_M）与 `qwen3.6:35b-mlx`（Apple MLX 引擎、21 GB）。架构与能力一致：
completion、vision、tools、thinking。无需迁移 —— 只改 `llm.model` 中的一个标签。

在 M1 Max、64 GB 上测量，三次运行，取热启动中位数（`scripts/bench_models.py`）：

| 场景 | `35b-a3b`（GGUF） | `35b-mlx`（MLX） | Muse Glimmer 30B（MLX） |
|---|---|---|---|
| 简短提示 | 0.3 秒 / 40.6 tok/s | **0.1 秒 / 49.5** | 5.7 秒 / 15.8 |
| 文本抽取 | 0.3 秒 / 13.6 | **0.1 秒 / 46.7** | 13.3 秒 / 16.4 |
| 长上下文（2 万字符） | 0.4 秒 / 31.2 | **0.1 秒 / 50.8** | 10.1 秒 / 15.3 |
| 冷启动（加载权重） | 9.2 秒 | 21 秒 | 72 秒 |

选择 MLX。俄语另在真实速记稿上验证：会议纪要质量相当，语言干净。

**8 月 13 日测了质量，第一轮看上去像是对 MLX 的判决。** 在六场会议上，核心引语真正能在速记稿中找到的比例：MLX 为 43 条中的 22 条（51%），GGUF 为 43 条中的 35 条（81%）——而两者的产出量完全相同。逐条读过原始结果后原因清楚了：MLX 会把相距很远的两段用省略号缝成一条引语（第一轮 15 条里有 11 条，GGUF 一条都没有）。这样的「引语」锚点检索永远找不到，于是核心失去了可核验的依据，外表却与正常的毫无区别。

问题出在措辞，而不在模型构建。收紧提示词之后——「逐字且连续的片段，连续 5-15 个词……不得用省略号把不同位置的片段缝在一起」——在三场会议上：**MLX 为 17 条中的 16 条（94%）**，GGUF 为 20 条中的 16 条（80%），产出量持平（21 条决议对 19 条），中位耗时 52 秒对 107 秒。也就是说，MLX 既更有依据，又快一倍。

**我们继续用 MLX。** 对数据的保留说明：第二轮只有三场会议、十七个核心；效果显著且原因明确，但这不是十场会议。

速度只是答案的一半，而 `bench_models.py` 只量这一半。另一半交给
`scripts/bench_extract.py`：它用送进知识图谱的同一个抽取函数，在同一批速记稿上
跑不同模型。除了产出量（决议、核心、人物）之外，它还检查模型悄悄出错的地方——
**核心里的引语真正能在速记稿中找到的比例**（用的正是把锚点写进图谱的那套检索），
以及时间戳确实出现在文本中的比例。编造的引语就是编造的依据：节点本身看着毫无问题，
除此之外没有别的办法发现这种偷换。内容上的完整性（「有没有抓住待办事项」）由人来读——
原始抽取结果落在 `logs/bench_extract/`。

**对数据的诚实说明。** 测试时三个约 21 GB 的模型共用 64 GB 内存并互相挤出 ——
「文本抽取」一行（13.6 对 46.7）几乎肯定捕捉到了 GGUF 的重新加载；仅仅更换引擎
不会产生 3.4 倍差距。较为现实的收益估计是 20–30%。量化方式也不相同
（23 GB 对 21 GB），且质量只在单一任务上作了比较。

**代价。** 冷启动翻倍：21 秒对 9 秒。长时间闲置后，会议中的第一条提示会来得更晚；
之后模型会依据 `keep_alive` 常驻内存：会议录制期间为最后一次请求后 90 分钟，
其余情况（后台处理、夜间任务）为 10 分钟，因此处理完会议后内存很快释放。
处理流程的每次聊天请求都显式携带该期限：缺少该键时，Ollama 会沿用上一次请求的期限。
远程服务器以及未指定数据目录的进程始终为 90 分钟——从那里无法判断会议是否在进行。
应用内置聊天使用自己的 30 分钟期限。
控制台模式（`src/main.py`）录制的会议与守护进程持有同一个会议锁，后台任务可以看到它。
录制期间，会议持有者（守护进程或控制台）每 3 分钟为已在内存中的会议模型（使用服务器当前持有的上下文大小）重新确认 90 分钟期限，因此最后到达的后台请求不会在讲话停顿中卸载它们。不在内存中的模型不会被触及（检查与对该模型的请求之间仍有窗口）。会议结束时，这些模型恢复为 10 分钟期限。

**回滚**只是换个标签：把 `qwen3.6:35b-a3b` 写入 `llm.model` 与
`sufler.think_model`（「完整」配置会把 MLX 标签写进这两个键）。

**Muse Glimmer 30B**（Meta Superintelligence Labs 首个开放权重模型，Apache 2.0）
不适合作为对话模型：15–16 tok/s，首个 token 需要 5 到 13 秒。原因在架构 ——
稠密 30B 会撞上内存带宽上限，而 MoE 只用三十亿激活参数计算。我们把它留给
智能体类任务（严格的 function calling、131K 上下文），那里格式纪律比延迟更重要。

需要 Ollama 0.32+：在 0.20 上 MLX 标签会返回 412「requires a newer version」。

**`mlx_lm.server` 作为独立引擎（2026-08-15 实测）。** LLM 调用点也支持
OpenAI 兼容的 `mlx_lm.server`（配置里 `llm.engine: mlx-server`）——
与 Ollama 引擎在同样三场会议上对测：锚点略准（引语 34/35 对 36/39，
时间戳 35/35），但长会的一个抽取分块解析失败（该服务没有严格 JSON
模式；Ollama 配 `format: "json"` 一个都没丢），抽取慢 15–35%，
而实时脉络从前缀缓存得不到任何收益 —— 它的提示词天生就小（电报式
脉络加一小段新对话），无可缓存。**生产默认仍是 `ollama`**；该引擎
保留为「对长文档连续提问」场景的配置选项，待 `mlx_lm.server` 获得
严格 JSON 模式或 Ollama 获得前缀缓存后再测。

## Qwen3.8-27B：不是默认，而是 32 GB 预设（2026-08-14 实测）

Qwen3.8 家族首个开放的 dense 模型 — 混合注意力（64 层中 48 层为线性注意力）、
原生多模态、内置 MTP 草稿头、262K 上下文、Apache 2.0；`qwen3.8:27b-mlx`
标签需要 Ollama ≥ 0.32.12。权重发布当天即按上文同一方法实测：
`bench_extract.py` 用生产环境的图谱抽取函数跑三场真实会议
（14.7 万 / 3.5 万 / 2.5 万字符），两个模型均为 MLX 4-bit、同一运行时。

| | qwen3.6:35b-mlx | qwen3.8:27b-mlx |
|---|---|---|
| 决定 / 核心 | 42 / 39 | 47 / 31 |
| 核心引文在逐字稿中可找到 | 36/39 (92%) | 30/31 (96%) |
| 时间戳真实存在 | 35/39 (89%) | 29/31 (93%) |
| 每场会议中位耗时 | **57 秒** | 224 秒 |
| 14.7 万字符的长会 | **254 秒** | 931 秒 |

锚点更准 — 仍然当不了默认：

- **端到端慢 3.7–3.9 倍。** dense 27B 受制于内存带宽，而 MoE 只用三十亿
  激活参数计算（Muse Glimmer 的教训重演）。抽取分块跑在单请求 300 秒
  超时的边缘，且有一个分块的 JSON 完全没有解析出来 — 半场会议悄悄丢失
  （31 比 39 的核心差距部分源于此：精度的提升是用完整性换的）。
- **前缀缓存在它身上不生效。** 通过 `mlx_lm.server` 发三个共享约 6.2k
  token 前缀的请求：端到端 77.2 / 74.7 / 75.9 秒，生成部分完全相同 —
  「加速」1.0 倍。88 倍的基线是同一协议在我们 full-attention MoE 上的
  实测（2026-08-14：对同一份 15.6k token 逐字稿连续提三个问题，经
  `mlx_lm.server`，冷预填充 29–34 秒对缓存后 0.3–0.4 秒，生成速度不变）。
  线性注意力层保存的是循环状态而非 KV 缓存，服务端无法从前缀续算。
- 预填充目前也慢：约 95 tok/s，MoE 约 520 — 很可能部分归因于当前运行时
  对混合注意力实现尚不成熟。

它的去处：32 GB「精确」预设的主模型（自下文 8 月 19 日的基准起）。16.9 GB
（按 Ollama 清单）在 32 GB 机器上留出了余地，而 20.4 GB 的 MoE 在那里会进入
交换分区；它的慢体现在图谱抽取上——那是后台工作，会为正在进行的会议让路，
而自动提示与脉络运行在轻量模型上（`sufler.quiet`，默认开启）。当运行时学会
它的 MTP 草稿头（投机解码可能改写速度结论）、或 `mlx_lm` 学会缓存混合
注意力状态时，重新测。

## 轻量模型:qwen3.5:4b

实时要点、分类、会议纪要草稿 — 所有需要每隔几秒与主模型并行运行的任务。

- **我们对比 gemma4:e4b 的基准测试**(2026 年 7 月,真实助手任务):
  问题分类更准确(e4b 答错了一个直接提问),要点生成 2.9 秒对 3.3 秒
  且没有客套开场白,内存 3.4 GB 对 9.6 GB — 与主模型并行时轻了近 3 倍。
- 例外是**对话标注**(`markup_model`):那里要求逐字保留原文,而 qwen3.5:4b
  倾向于轻微润色——校验会丢弃这样的回答。配置在这里放的是本机上本就常驻的
  模型：32/64 GB 上是主模型，8/16 GB 上是轻量模型，因此那里标注触发得更少。
  `gemma4:latest` 已从默认中移除：没有任何配置会下载它，这条回路对所有人都
  悄无声息地缺席了（8 月 19 日评审）。
- 要点和会议纪要草稿运行在 `sufler.think_model` 上：64 GB 配置是主模型，
  更低的配置是轻量模型。
- 内存非常有限时 — `qwen3.5:2b`(同家族的 edge 级模型)。

## 说话人分离:ERes2Net(3D-Speaker)

说话人嵌入 — [ERes2Net](https://github.com/modelscope/3D-Speaker)
(ONNX,512 维)。不随包提供：`scripts/get_models.py --diar` 先安装嵌入模型，
再安装 pyannote 3.0 分段模型（默认嵌入 `eres2net-base`，40 MB；可选
`eres2net-en` 27 MB 与 `eres2netv2` 71 MB；分段约 7 MB；每个文件都会与内置的
sha256 核对）。`--segmentation` 仍只安装分段模型。详见 [DIARIZATION.md](DIARIZATION.md)。

- **我们在真实会议录音上的基准测试**,对比 CAM++ 和 TitaNet:ERes2Net
  区分相同/不同说话人的能力最强 — 同一说话人余弦相似度 0.29–0.8,
  通话通道上跨说话人 ≤0.16,由此得到可用的阈值(0.45 加相对的说话人
  切换规则)。
- 市场背景:即使是最好的开源管线 pyannote 3.1,在会议(AMI)上的 DER
  也约为 19%,且以录音中途标签互换著称 — 因此 Charoite 在实时说话人
  分离之外,还对完整录音做离线重跑(回声过滤、微片段合并、姓名分配)。

## Nemotron 引擎(可选,Apple Silicon)

会后处理可以用 [Nemotron 3
Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) 代替 sherpa
标注通话声道(`sufler.diarize_backend: nemotron`)。其 MLX 移植版
(`mlx-community/Nemotron-3-Diarization`)由 `scripts/install_engine.py
nemotron` 从固定修订以 sha256 校验下载到 `models/diar/nemotron`;安装好的环境
位于数据根目录的 `engines/nemotron`。

- **许可证:**权重为 NVIDIA OpenMDW 1.1,而非 Apache-2.0——它们不在本仓库中,
  需自行下载并接受条款
  (<https://huggingface.co/nvidia/Nemotron-3-Diarization/blob/main/LICENSE>)。
- **大小:**环境约 601 MB(本安装器于 2026-09-29 在 Apple Silicon 上放置的环境
  的 `du -sm` 值,测量于 2026-10-05);权重约 190 MB,sherpa 声纹集(嵌入 +
  分段)约 47 MB。`scripts/install_engine.py nemotron --plan` 以一行 JSON 输出
  这些数字(已在位的权重或音色集计为 0——权重按每个文件的 sha256,与下载所用
  相同的校验;而环境始终按完整大小计算:安装每次都会重建环境)、网络地址和
  许可证,不建立连接。
- **可用空间:**重新安装约需 1.2 GB 可用空间,首次安装约需 1.4 GB;`--plan` 在
  `disk` 字段中输出该数值。

## 必须显式设置 num_ctx

部分 Ollama Modelfile 的默认上下文是 262144 — 如果不显式设置
`num_ctx`,KV cache 会膨胀数 GB,生成速度下降数倍。Charoite 对 Ollama 的每次
调用都显式传入 `num_ctx`：实时回路与文档用 `llm.num_ctx`（8192），会后读取长
逐字稿的图谱抽取与纪要回填用 16384。`mlx_lm.server` 则在服务启动时设定上下文。

## 嵌入：bge-m3

`bge-m3`（Ollama，常驻约 1.2 GB）把文本转成向量，供核心复核（tier3）、
提示记忆的图谱搜索和应用内搜索使用。无论 `llm.engine` 是什么，它都留在 Ollama
上——`mlx_lm.server` 不提供嵌入。`sufler.embed_model` 可以替换它，但阈值（核心
复核的 0.55 预筛）是按 bge-m3 的余弦分布调出来的。

**输入上限：2048 个 token。** 模型声称支持 8192，但 Ollama 按运行器的物理批大小
截断输入：2026-09-26 在 Ollama 0.34.4 上实测，更长的输入返回 HTTP 200，
`prompt_eval_count` 为 2048，超出上限的唯一尾部不改变向量（余弦 1.0）。这相当于
5–6 千字符的图谱文本；搜索块都在其内（工作图谱 80 个块中最长的为 1587 token）。
自 0.87.0 起每个请求都带 `truncate: false`：过长的输入会被拒绝（HTTP 400），
而不是被悄悄截断；嵌入入口会用截断方式重试这一批，并说明一次，按编号和长度
指出该批中最长的文本（绝不写出内容）。

请求分批发送——每次最多 64 段文本、72 000 字符：Ollama 0.34 对一次性发送的
808 个核心（162 677 字符）返回 HTTP 400，而同样的文本按每批 100 个都能通过。

## NLI：mDeBERTa-v3（可选）

嵌入衡量「说的是不是同一件事」，NLI 衡量「表述的是不是同一个意思」——「预算已
批准」和「预算未批准」对 bge-m3 来说几乎一样，对 NLI 来说是矛盾。
`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7`（ONNX，约 1.1 GB）
基于 onnxruntime + tokenizers 运行，不需要 torch。它为三件事做裁判：剔除彼此
重复的要点（双向蕴含，阈值 0.8）、核心复核的语义去重，以及决策门的零样本后备
（见下文）。

没有任何脚本会下载它。请把 `model.onnx`、`tokenizer.json` 和 `config.json`
放进数据根目录下的 `models/nli/`，例如：
`optimum-cli export onnx --model MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7 models/nli/`。
`config.json` 必须带 `id2label`，在索引 0、1、2 上恰好是 `entailment`、
`neutral`、`contradiction`（顺序不限）：蕴含的 logit 按它读取，绝不猜测。缺少
`config.json` 或标签是通用的 `LABEL_0…` 时，裁判会关闭，效果同没有模型：守护进程
日志只写一次原因（`тезис-дедуп выключен: …`），会后的核心复核输出
`tier3: пропущен — …`，夜间复核（`scripts/tier3_cores.py`）写在自己的日志里；输出不是三个有限 logit 时抛出 `SeamTransportError`（要点去重视作不重复）。
没有它时，要点不做语义去重，核心复核不会运行（会在自己的日志里说明原因）；
其他一切照常。

普通的 `scripts/doctor.py` 按守护进程相同的方式报告 NLI 是否可用（文件、`config.json` 标签、依赖），不加载模型；仅当模型文件齐全时才会导入 onnxruntime 和 tokenizers。可用不代表推理已经验证。单独运行本地检查：

```bash
CHAROITE_ROOT=/path/to/data .venv/bin/python scripts/doctor.py --probe-nli
```

该命令只检查 NLI，不下载权重，也不向 LLM 发送请求。检查开始时若会议正在进行则推迟；检查之后才开始的会议不会取消已在加载模型的检查。退出码 0 表示测试语句通过；1 表示模型不可用、检查失败或已推迟。这是就绪检查，不是实际会议上的质量评估。

## 决策门（研究，仅影子模式）

一句话值不值得为 ⚡ 唤醒模型？今天由结构检查决定（「?」或疑问词，然后是长度
和重复），模型找不到问题时回答「请澄清」——这样的拒绝不会进入脉络，但模型的
时间（以及开启云层时的额度）已经花掉了。决策模型（编码器加决策头，一次前向、
不生成）能在几十毫秒内作答并给出置信度。

`sufler.decision_gate_shadow: true`（默认关闭）会在每次 ⚡ 旁运行它，但它什么
也不决定：判定写入 `logs/daemon.err.log`，与结果（已回答 / 拒绝 / 无回答）并排——
标签、置信度、延迟，绝不写文本。后端按优先级：`models/decision/question_gate/`
中训练好的决策头（`model.onnx`、`tokenizer.json`、带校准温度的 `labels.json`），
否则基于 NLI 模型的零样本，否则关闭并写一行说明原因。`scripts/gate_bench.py`
（`harvest`、`eval`、`shadow`）把这些行变成数字：门能省下多少空调用、会丢掉
多少真正的问题。候选模型与计划见
[research/decision-gate.md](../research/decision-gate.md)（俄文）。

## 英文会议

默认 STT 面向俄语。面向英语用户:

- **Parakeet TDT 0.6B v3**(`stt.backend: parakeet`)— Open ASR
  Leaderboard 上 6.32% WER,对比 Whisper 的 7.44%,速度可达实时的
  数千倍;配置中已支持。
- **Moonshine** — 原生流式(边说边出词,延迟约 107 ms,模型最小
  27 MB)— 可替代服务端流式 STT、用于提前检测提问的候选方案。
- `whisper-large-v3-turbo` — 多语言后备方案(100+ 种语言)。

## 中文会议

- **SenseVoice Small**（`stt.backend: sensevoice`）— 专用路径：中文及另外四种东亚语言共用一个 228 MB 的 int8 模型，通过已为说话人分离安装的同一套 sherpa-onnx 运行——不引入新依赖。已开启文本反规范化（`use_itn`）：数字与时间以数字形式给出（「3点15分」→「3:15」），而不是写成汉字；对纪要和行动项而言，这就是「可用」与「得手动重写」的区别。安装：`scripts/get_models.py --stt sensevoice`。
- `whisper-large-v3-turbo`（`stt.backend: whisper`、`language: zh`）作为备用：多语言、更重，在中文上是通才。

**我们实测了什么（08-10，`scripts/stt_bench.py --compare`）。** 在英文合成语句上 Whisper 更准：CER 0.064，SenseVoice 为 0.149——所以不要为了英文而「以防万一」切换到 SenseVoice。中文那一半对比目前还缺：本机 macOS 的中文语音在列表中可见却尚未下载，`say` 返回的是静音而不是语音。在这个数字出现之前，「SenseVoice 在中文上更好」只是基于其设计的合理预期，而不是我们能拿出的结果。

无论选哪个，主 LLM Qwen 的中文都是母语级。

## 手机(路线图)

内存预算:6 GB 的手机实际能给模型约 3–3.5 GB。可行的移动端组合:
**Moonshine Tiny/Base**(27–245 MB,CPU)或基于 ANE 的 ASR,加
**qwen3.5:0.8b/2b**(手机上约 25–40 tok/s)用于要点和摘要。iOS 上
还有:内置的约 3B Foundation Models(iOS 26+,零下载)和用于原生
Swift 推理的 Core AI;说话人分离通过 ANE 管线。模型选择仍在配置中。

## 按 RAM 划分的预设 — macOS

实时提示和图谱 LLM 是吃内存的部分;STT(约 1 GB)和说话人分离
(约 0.5 GB)恒定。数字为 Apple Silicon 上的工作集，所有实时工作都用
`num_ctx: 8192`（必须——更大的上下文会撑爆内存；只有会后的图谱抽取使用 16384）。

| RAM | 主 LLM | 轻量 LLM | STT | 能得到什么 |
|----|----|----|----|----|
| **4 GB** | — | — | GigaAM | 不够运行本地 LLM。只运行 STT(实时逐字稿 + 保存会议纪要)。提示可以交给你自己另一台机器上的 Ollama——但逐字稿会发往那里，因此配置中必须显式写上 `llm.allow_remote: true`，且在 `CHAROITE_NO_CLOUD` 下会被拒绝（见 [PRIVACY.md](PRIVACY.md)）。 |
| **8 GB** | `qwen3.5:4b` (3.2 GB) | 同一模型 | GigaAM | 逐字稿、要点、会议纪要草稿、基础提示。一个模型兼任两个角色;无并行 Claude 层。图谱可用（见下方 8 月 19 日基准），但核心复核关闭：它会拉起 `bge-m3`，在系统旁再占 1.2 GB。 |
| **16 GB** | `qwen3.5:4b` (3.2 GB) | 同一模型 | GigaAM | 完整实时循环:提示 + 要点 + 会议纪要并行，另加语义核心复核（`bge-m3`，+1.2 GB）。模型与 8 GB 相同——基准中它比 `gemma4:12b` 发现更多，而 12b 加上嵌入模型会在 16 GB 机器上顶到 17–19 GB。推荐的入门配置。 |
| **32 GB** | `qwen3.8:27b-mlx` (16.9 GB) | `qwen3.5:4b` | GigaAM | 引用更准确（96%），代价是抽取慢三倍——而抽取是后台工作，如今还会为正在进行的会议让路。这里刻意不放 35B：20.4 GB 权重加上 STT、嵌入模型与系统，就是 32 GB 里的 27–30 GB，第一次长抽取即进入交换分区。 |
| **64 GB+** | `qwen4:35b-a3b`（24 GB 显存 / 35 GB 磁盘） | `qwen3.5:4b` | GigaAM | 日常配置（Ollama 0.40.21+）：MLX nvfp4，单轮比 `qwen3.6:35b-mlx` 多 19% 决定且引文 100% 可核验（无需第二轮）。有余量处理长会议与离线重建而不挤掉模型；回退：`qwen3.6:35b-mlx`。 |

经验法则:8 GB 以下只在本地保留 STT。`small_model` 始终与主模型并行
运行,因此要同时为两者预留内存。

应用的首次运行向导会读取本机内存，推荐留有余量的那一行，并整体应用：除
`model` 和 `small_model` 外，还写入 `think_model`（64 GB 上为主模型，更低为
轻量模型）、`markup_model`（32/64 GB 上为主模型，8/16 GB 上为轻量模型）、
`deja_vu` 与 `tier3`（仅 8 GB 上关闭），并在每个配置上写 `graph: true`。
任何配置都不写入 `graph_second_pass`：第二轮解析仅在测量过的组合上默认开启——
Ollama 上的 `qwen3.6:35b-mlx` 且 `language: ru`（决定覆盖率 57–65 % → 77–82 %，
每场会议多 2–2.5 分钟模型时间）。由守护进程根据 `llm.model` 决定；您在配置中
设置的 `graph_second_pass: true` 或 `false` 始终优先。
同一决定的不同表述（分块重叠、纪要被读两次）会在解析输出时合并，不调用模型——
`graph_decision_merge: true`，仅对 `language: ru` 有效；默认关闭：简短表述仍可能把不同决定合并。合并与第二遍都只在两行的标记完全一致时（数字、CRM 这类 2–3 个字母的词、单字母方案，但俄语虚词字母如 «а»、«в»、«к»、«с» 除外：«方案 А» 与 «方案 В» 仍会合并；«т. д.» 这类缩写只在小写时剔除，句首的 «Т. е.» 算作两个标记）才视为同一决定：概括性的一行不再吞掉细化项（“……到 CRM”“……到 DWH”），代价是在 17 场会议的基准上多出约 4 % 的行。

**对话标注与轻量配置。** 在段落内部划分发言边界的回路要求逐字不改：校验会
比对词序列，只要模型改动了任何一个字就丢弃该结果。4B 比 gemma 更常改词，
因此在 8 GB 与 16 GB 配置上标注触发得更少——这是轻量配置的代价，而不是故障。
在 32 GB 与 64 GB 上，配置会把这里设为本就常驻的主模型。

**30B 下限已废除（8 月 19 日基准）。** 同一个 `scripts/bench_extract.py`
在三场真实会议（2.4 万–10.6 万字符）上的结果：`qwen3.5:4b` — 3/3 解析成功，
31 条决定、30 个核心、96% 引用，中位数 113 秒；`gemma4:12b` — 3/3，28 条决定、
24 个核心、100% 引用，353 秒；`gemma4:latest`（即 e4b）— 3/3，16 条决定、
23 个核心、95%，152 秒；`GigaChat3.1-10B` — 2/3，六分之五的分片 JSON 损坏。
也就是说 4B 抽取图谱比 12B 更好，破坏 schema 的是具体模型而非参数量级。
`gemma4:latest` 因同样的原因离开 16 GB 一行：更重（8.9 对 7.0 GB）而发现更少。

## 按 RAM 划分的预设 — iOS / iPadOS（计划）

今天手机上不运行任何模型：[iPhone](app-ios/README.md) 与
[Android](app-android/README.md) 伴侣应用负责录音和送达音频，STT、说话人分离、
LLM 与图谱都在 Mac 上运行。下表是设备端工作的计划，而不是已发布的功能。

手机和平板装不下 30B 模型,所以分工不同:设备负责 STT 和轻量生成,
更重的任务通过 REST API(`llm.base_url`)交给 Mac。iOS 还对单个应用
的内存设上限(约为物理内存的一半),因此可用预算小于标称数字。

| 设备 RAM | 本地 | 通过 REST API | 备注 |
|----|----|----|----|
| **4 GB**(较旧的 iPhone/iPad) | 仅 STT(Moonshine Tiny,ANE) | 提示、要点、图谱 | 瘦客户端。逐字稿在设备上实时生成,智能功能全部来自 Mac。 |
| **6 GB**(iPhone 15/16 标准版) | STT + `qwen3.5:0.8b` 生成要点 | 提示、会议纪要、图谱 | 设备端要点和快速回答;深度任务交给 Mac。 |
| **8 GB**(iPhone Pro、iPad) | STT + `qwen3.5:2b` | 图谱、云层 | 实时循环大部分在本地运行;只有图谱需要 Mac。 |
| **iOS 26+**(任何设备) | + 内置约 3B Foundation Models | 图谱 | Apple 的设备端模型通过 Core AI 免费提供(零下载)— 用于要点/分类,图谱留在 Mac 上。 |

移动端 STT 选择 **Moonshine**(原生流式,27–245 MB,延迟约 107 ms)
而非为 Mac 调优的 GigaAM。iOS 上的说话人分离通过 ANE 管线运行。
这一切都保持可配置 — 手机是客户端,只要能连上 Mac,就可以借用
Mac 的模型。

## 云端模型（当该层开启时）

云层默认完全关闭——哪个开关启用什么，见 [PRIVACY.md](PRIVACY.md)。本节
只谈模型选择。

| 配置键 | 默认值 | 在哪里运行 |
|----|----|----|
| `cloud_debrief_model` | `claude-sonnet-5-5` | 会后复盘：质量足够，时间与开销更低；改回 Opus 就在此填入 `claude-opus-5` |
| `cloud_model` | `claude-opus-5` | 每夜的核心与档案修订（不是复盘）——不在对话速度下运行，因此值得用最强的模型 |
| `cloud_live_model` | `claude-haiku-4-5` | 会议进行中回答问题：速度更重要 |
| `cloud_hints_model` | `claude-haiku-4-5` | 修订屏幕上的脉络（`cloud_hints`）：同理，但更频繁 |
| `cloud_effort` | `medium` | 会后复盘的推理强度（`low`…`max` 或 `auto`）。无此项时 headless `claude -p` 以 `high` 运行（从带全局设置的 shell 启动则为 `max`）：按 80 份复盘日志（28.08–08.09），22 次在 34–47 处图谱修改上撞到 30 分钟上限并被隔离；`medium` 缩短运行，使复盘落在这 30 分钟之内。上限没有提高：下一场会议的工作进程等待图谱锁的时间也同样长 |
| `cloud_live_effort` | `low` | 会中调用（对话线修正、问题回答，60–90 秒上限）：推理更短，回复更快 |
| `cloud_night_effort` | `high` | 每夜档案与核心修订：600 秒上限且无图谱锁，深度优先于速度 |

默认值只写在一个地方——`src/cloud.py`——并与示例配置保持一致；不一致会导致
测试失败。此前这些字面量散落在每个调用点，其中一个键（`cloud_model`）有两个
不同的默认值：配置被精简后，会后复盘与夜间修订会走向不同的模型。现在职责已
拆分：`cloud_debrief_model` 是会后复盘（默认 Sonnet；改回 Opus 就填入
`claude-opus-5`），`cloud_model` 只管每夜的核心与档案修订，`cloud_live_model` /
`cloud_hints_model` 是会中调用。

上面这些键驱动的是 Claude CLI。第三个聊天引擎是另一回事：`llm.engine: cloud`
把提示、要点、脉络和会议纪要发往兼容 OpenAI 的网关，而不是本地模型。它的
模型是 `llm.cloud_model`，没有默认值——缺了它引擎不会启动（示例配置写的是
`deepseek-chat`），而且还需要 `sufler.cloud_engine: true`。无论哪个引擎，嵌入、
NLI 与 STT 都留在本地；网关不可达时由本地模型作答（`llm.cloud_fallback_local`）。

## 更换模型

所有设置都在 `config/config.yaml` 中:`stt.backend`、`llm.model`、
`llm.small_model`、`sufler.think_model`、`sufler.markup_model`、
`sufler.embed_model`；说话人嵌入模型就是文件 `models/diar/embedding.onnx`，
NLI 模型是文件夹 `models/nli/`。更换 LLM 组合最简单的方式是在首次运行向导里
选一个配置（见上表）：它一步写入模型以及配套的开关。
