# Why these models

***English** · [Русский](ru/MODELS.md) · [中文](zh/MODELS.md)*

Everything runs locally. Below is the reasoning for each default: our own
benchmarks on an M1 Max (32 GB) plus independent sources. Every choice is
replaceable in the config. The LLMs named in the headings are the Full
profile (64 GB); a smaller machine gets its set from the RAM presets below,
and the config template starts on the 16 GB set.

## STT: GigaAM v4 int8 (default, v3 fallback)

`gigaam-v4-e2e-rnnt` (`int8`, with automatic fallback to `gigaam-v3-e2e-rnnt`)
via [onnx_asr](https://github.com/istupakov/onnx-asr) — a Russian ASR family by
[Sber](https://github.com/salute-developers/GigaAM), MIT.

- **Speed**: a 3-second chunk transcribes in ~0.1–0.6 s on M1 Max — live
  transcript latency is dominated by STT, and this leaves headroom. It runs
  on the CPU execution provider on purpose: the CoreML provider crashes on
  GigaAM at runtime, and the CPU gives ~28× real time (17.6 s of audio in
  0.63 s, measured 2026-07-16).
- **Russian quality**: on real meetings it is clearly more accurate than
  whisper-large-v3-turbo — fewer hallucinations on short chunks, more robust
  to domain terms and acronyms.
- **Built-in punctuation & capitalization** (e2e model) — critical because
  the trailing «?» is the main trigger for instant answers, and it makes
  transcripts readable as-is.
- **Live streaming & offline rebuild (`gigaam-v4-e2e-rnnt`, `int8`)**: with
  `onnx-asr >= 0.13.0` and Silero VAD (`audio.chunk_mode: auto`, phrase
  segmentation up to 6 s with pause cutoff 0.40 s and interval echo
  suppression), both live streaming (`load_live_stt`) and post-meeting rebuild
  (`src/rebuild_transcript.py`) default to `gigaam-v4-e2e-rnnt` with
  `quantization="int8"` (~2.5–3.5× faster than v3 fp32, halving live WER
  against 3 s fixed chunks). If Silero VAD is unavailable (RMS fallback) or
  v4 weights are absent offline (e.g. under `CHAROITE_NO_CLOUD`), live
  streaming logs the reason and falls back to `gigaam-v3-e2e-rnnt`. Models,
  quantization, and chunking are configurable via `stt.gigaam_model`,
  `stt.gigaam_quantization`, `stt.rebuild_gigaam_model`,
  `stt.rebuild_gigaam_quantization`, and `audio.chunk_mode`.
- The model downloads from Hugging Face on first use. Under
  `CHAROITE_NO_CLOUD` the download is refused: with an empty cache STT fails
  with a clear error instead of reaching the network mid-meeting.

Config alternatives (`stt.backend`): `whisper` (mlx, 100+ languages),
`parakeet` (English, extremely fast) and `sensevoice` (Chinese, see below).

## Main LLM: qwen4:35b-a3b (64 GB+ profile; predecessor: qwen3.6:35b-mlx)

On 64 GB+ machines the Full profile uses `qwen4:35b-a3b` (Ollama 0.40.21+,
MLX nvfp4, ~24 GB GPU / 35 GB disk; +19% decisions and 100% verifiable quotes
vs `qwen3.6:35b-mlx` in a single pass, rollback tag: `qwen3.6:35b-mlx`).
Historical single-pass and engine benchmarks below were run on its predecessor
`qwen3.6:35b-mlx`:

MoE: ~35B total, ~3B active parameters — 30B-class quality at small-model
speed.

- **Our benchmark on a real meeting transcript**: first token in 0.27 s,
  full answer in 2.2 s — vs 1.08 s / 4.5 s for dense gemma4:26b, while
  holding the assistant role more reliably (gemma confused who said what).
- **Generation speed** (M1 Max, 32 GB, `num_ctx: 8192`, two identical runs
  on 2026-08-08): ~27 tok/s for `qwen3.6:35b-a3b` and ~32 tok/s for the
  light `qwen3.5:4b`. Speech is 4–5 tokens per second, so both stay ahead
  of the conversation — the throughput that matters is per hint, not per
  hour.
- **The 30B class is the floor for structured/graph extraction** — not our
  preference but an industry observation:
  [LightRAG](https://github.com/hkuds/lightrag) names Qwen3-30B-A3B a
  reasonable minimum for entity extraction;
  [Graphiti](https://github.com/getzep/graphiti) warns that very small
  models break the JSON schema; on the schema-guided KG benchmark
  [OSKGC](https://ceur-ws.org/Vol-4041/paper1.pdf) 7–8B models lose
  ~0.1 Micro F1 vs frontier and struggle most with ontology compliance.
  That is how the main model for the full profile was chosen, and on 64 GB
  it is still 35B. As a hard floor, though, the rule did not hold: our own
  benchmark on 19.08 across three real meetings showed `qwen3.5:4b`
  extracting the graph better than `gemma4:12b` (31 decisions against 28,
  96% against 100% verifiable quotes), and what breaks the JSON is a
  particular model (`GigaChat3.1-10B` — five parts out of six), not the size
  class. See "The 30B floor is retired" below.
- `think: false` everywhere: reasoning mode moves output into the thinking
  field (empty content) and adds ~10 s of latency.

## Engine: MLX build instead of GGUF (measured 2026-08-12)

Ollama ships the same MoE under two tags: `qwen3.6:35b-a3b` (GGUF,
llama.cpp, 23 GB, Q4_K_M) and `qwen3.6:35b-mlx` (Apple's MLX engine, 21 GB).
Architecture and capabilities match: completion, vision, tools, thinking.
No migration needed — it is one tag in `llm.model`.

Measured on M1 Max, 64 GB, three runs, median over warm ones
(`scripts/bench_models.py`):

| Case | `35b-a3b` (GGUF) | `35b-mlx` (MLX) | Muse Glimmer 30B (MLX) |
|---|---|---|---|
| short prompt | 0.3 s / 40.6 tok/s | **0.1 s / 49.5** | 5.7 s / 15.8 |
| text extraction | 0.3 s / 13.6 | **0.1 s / 46.7** | 13.3 s / 16.4 |
| long context (20k chars) | 0.4 s / 31.2 | **0.1 s / 50.8** | 10.1 s / 15.3 |
| cold start (weight load) | 9.2 s | 21 s | 72 s |

MLX won. Russian was checked separately on a real transcript: minutes of
comparable quality, clean language.

**Quality was measured on Aug 13, and the first run looked like a verdict
against MLX.** Across six meetings, the share of core quotes actually found in
the transcript: MLX 22 of 43 (51%), GGUF 35 of 43 (81%) — with an identical
volume of findings. Reading the raw output showed why: MLX stitched a quote out
of two distant fragments joined by an ellipsis (11 of 15 in the first run;
GGUF, none). Such a "quote" is never found by the anchor search, so the core
ends up without a verifiable basis while looking perfectly ordinary.

The cause was the wording, not the build. After tightening the prompt — "a
VERBATIM CONTIGUOUS fragment, 5-15 words in a row… you may not stitch pieces
from different places with an ellipsis" — across three meetings: **MLX 16 of 17
(94%)**, GGUF 16 of 20 (80%), same volume (21 decisions vs 19), median 52
seconds vs 107. So MLX is both better grounded and twice as fast.

**We stay on MLX.** Caveat on the numbers: the second run is three meetings and
seventeen cores; the effect is large and has a clear cause, but it is not ten
meetings.

Speed is half the answer, and `bench_models.py` measures only that half. The
other half is `scripts/bench_extract.py`: it runs the very extraction function
that feeds the graph over the same transcripts with different models. Beyond
volume (decisions, cores, people) it checks what a model gets wrong quietly —
**the share of core quotes that are actually found in the transcript** (by the
same search that anchors them in the graph) and the share of timestamps that
really occur in the text. An invented quote is an invented basis for a node:
the node itself looks fine, and there is no other way to catch the swap.
Substantive completeness ("did it catch the action items") is read by a human —
raw extractions land in `logs/bench_extract/`.

**Honest caveats.** Three ~21 GB models shared 64 GB during the run and
evicted each other — the "text extraction" row (13.6 vs 46.7) almost
certainly caught a GGUF reload; a 3.4× gap does not come from an engine
swap. A realistic estimate of the win is 20–30%. Quantisation differs too
(23 GB vs 21 GB), and quality was compared on a single task.

**What it costs.** Cold start doubles: 21 s against 9. After a long idle the
first prompt on a meeting arrives later; afterwards the model stays resident
via `keep_alive`: 90 minutes after the last request while a meeting is being
recorded, 10 minutes otherwise (background processing, the night run), so
the memory is freed soon after the meeting is processed. Every chat request
from the pipeline sends the term explicitly: Ollama keeps the term of the
previous request when the key is missing. A remote server, or a process whose
data folder is not named, always gets 90 minutes — there is no way to tell a
meeting from there. The app's built-in chat sets its own 30-minute term. A
meeting recorded by the console mode (`src/main.py`) holds the same meeting
lock as the daemon, so the background sees it. While recording, the meeting
owner (daemon or console) re-asserts the 90-minute term every 3 minutes for the
meeting's models that are already in memory, with the context size the server
holds them at, so a background request that lands last cannot unload them
during a pause in speech. Models that are not in memory are left alone (a model
can still leave memory between the check and the request for it).
When the meeting ends they get the 10-minute term back.

**Rollback** is a tag swap: put `qwen3.6:35b-a3b` into `llm.model` and
`sufler.think_model` (the Full profile writes the MLX tag into both).

**Muse Glimmer 30B** (the first open-weight model from Meta Superintelligence
Labs, Apache 2.0) is not usable as the chat model: 15–16 tok/s and 5 to 13
seconds to the first token. The reason is architectural — a dense 30B hits
memory bandwidth where an MoE computes with three billion active parameters.
We keep it in mind for agentic work (strict function calling, 131K context),
where format discipline matters more than latency.

Requires Ollama 0.32+: on 0.20 the MLX tags return 412 "requires a newer
version".

**`mlx_lm.server` as a separate engine (measured 2026-08-15).** The gateway
also speaks the OpenAI-compatible `mlx_lm.server` (`llm.engine:
mlx-server` in the config) — measured against the Ollama engine on the
same three meetings: anchors slightly better (quotes 34/35 vs 36/39,
timestamps 35/35), but one extraction chunk of the long meeting failed to
parse (no strict JSON mode on that server; Ollama with `format: "json"`
lost none), extraction is 15–35% slower, and the live thread gains nothing
from the prefix cache — its prompt is small by construction (the telegraph
thread plus a short tail), so there is nothing to cache. **The production
default stays `ollama`**; the engine remains a config option for
long-document Q&A sessions, to re-measure when `mlx_lm.server` grows a
strict JSON mode or Ollama grows a prefix cache.

## Qwen3.8-27B: not the default, the 32 GB preset (measured 2026-08-14)

The first open dense model of the Qwen3.8 family — hybrid attention (linear
on 48 of 64 layers), native VL, an MTP draft head, 262K context, Apache 2.0;
the `qwen3.8:27b-mlx` tag needs Ollama ≥ 0.32.12. Measured the day the
weights landed, same methodology as everything above: `bench_extract.py`
runs the production graph-extraction function over three real meetings
(147k / 35k / 25k chars), both models as MLX 4-bit under one runtime.

| | qwen3.6:35b-mlx | qwen3.8:27b-mlx |
|---|---|---|
| decisions / cores | 42 / 39 | 47 / 31 |
| core quotes found in the transcript | 36/39 (92%) | 30/31 (96%) |
| timestamps that exist in the text | 35/39 (89%) | 29/31 (93%) |
| median per meeting | **57 s** | 224 s |
| the 147k-char meeting | **254 s** | 931 s |

Better anchors — and still not the default:

- **3.7–3.9× slower end to end.** A dense 27B pays memory bandwidth where
  the MoE computes with three billion active parameters (the Muse Glimmer
  lesson again). Extraction chunks ran at the edge of the 300-second
  per-request timeout, and one chunk's JSON did not parse at all — half a
  meeting silently missing (the 31-vs-39 core gap is partly that, so the
  precision win is paid for with completeness).
- **Prefix caching does not work on it.** Three requests sharing a
  ~6.2k-token prefix through `mlx_lm.server`: 77.2 / 74.7 / 75.9 s
  end-to-end with identical short generations — a 1.0× "speedup". The 88×
  baseline is the same protocol on our full-attention MoE (measured
  2026-08-14: three consecutive questions over one 15.6k-token transcript
  via `mlx_lm.server`, prefill 29–34 s cold against 0.3–0.4 s cached,
  generation speed unchanged). Linear-attention layers carry recurrent
  state instead of a KV cache, so the server cannot resume from a prefix.
- Prefill is slow today too: ~95 tok/s against ~520 on the MoE — likely in
  part an immature hybrid-attention implementation in current runtimes.

Where it landed: the main model of the 32 GB "Precise" preset (since the
2026-08-19 benchmark below). At 16.9 GB (Ollama manifest) it leaves room on a
32 GB machine where the 20.4 GB MoE would swap; its slowness is paid in
graph extraction, which is background work and yields to a live meeting,
while automatic hints and the thread run on the light model (`sufler.quiet`,
on by default). Re-measure when runtimes learn its MTP draft head
(speculative decoding may change the speed verdict) or when `mlx_lm` learns to
cache hybrid-attention state.

## Light model: qwen3.5:4b

Live theses, classification, draft minutes — everything that must run every
few seconds in parallel with the main model.

- **Our benchmark vs gemma4:e4b** (July 2026, real assistant tasks):
  more accurate question classification (e4b failed a direct question),
  theses in 2.9 s vs 3.3 s without filler preambles, and 3.4 GB RAM vs
  9.6 GB — almost 3x lighter next to the main model.
- The exception is **dialogue markup** (`markup_model`): words must stay
  verbatim there, and qwen3.5:4b tends to slightly polish them — validation
  drops such answers. The profile puts here the model that is resident on
  the machine anyway: the main one on 32/64 GB, the light one on 8/16 GB, where
  markup therefore fires less often. `gemma4:latest` left the default: no
  profile downloads it, so the loop was silently missing for everyone
  (review 19.08).
- Theses and the minutes draft run on `sufler.think_model`: the main model on
  the 64 GB profile, the light one below it.
- Very low RAM — `qwen3.5:2b` (edge-class model of the same family).

## Diarization: ERes2Net (3D-Speaker)

Speaker embeddings — [ERes2Net](https://github.com/modelscope/3D-Speaker)
(ONNX, 512-dim). Not bundled: `scripts/get_models.py --diar` installs the
embedding model and then the pyannote 3.0 segmentation model (default
embedding `eres2net-base`, 40 MB; `eres2net-en` 27 MB and `eres2netv2` 71 MB
on request; segmentation about 7 MB; every file is checked against a pinned
sha256). `--segmentation` still installs the segmentation model alone.
Details — [DIARIZATION.md](DIARIZATION.md).

- **Our benchmark on real meeting recordings** against CAM++ and TitaNet:
  ERes2Net separates same/other voices best — same-speaker cosine 0.29–0.8
  with cross-speaker ≤0.16 on the call channel, which yields workable
  thresholds (0.45 + a relative speaker-switch rule).
- Market context: even the best open pipeline, pyannote 3.1, reports
  DER ~19% on meetings (AMI) and is known for mid-recording label swaps —
  which is why Charoite complements live diarization with an offline
  re-pass over the full recording (echo filter, micro-fragment merging,
  name assignment).

## Nemotron diarization engine (optional, Apple Silicon)

The after-meeting pass can label the call channel with [Nemotron 3
Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) instead of
sherpa (`sufler.diarize_backend: nemotron`). Its MLX port
(`mlx-community/Nemotron-3-Diarization`) is fetched by `scripts/install_engine.py
nemotron` from a pinned revision with sha256 checks into `models/diar/nemotron`;
the installed environment goes into `engines/nemotron` under the data root.

- **Licence:** the weights are NVIDIA OpenMDW 1.1, not Apache-2.0 — they are not
  in this repository, you download them yourself and accept the terms
  (<https://huggingface.co/nvidia/Nemotron-3-Diarization/blob/main/LICENSE>).
- **Sizes:** the environment is about 601 MB (`du -sm` of the environment this
  installer placed on Apple Silicon on 2026-09-29, measured 2026-10-05); the
  weights are about 190 MB and the sherpa voice set (embedding + segmentation)
  about 47 MB. `scripts/install_engine.py nemotron --plan` prints these numbers
  (only the weights and the voice set contribute 0 when already in place — the
  weights by the sha256 of every file, the same check the download uses; the
  environment is always counted in full, because the install rebuilds it every
  time), the network addresses and the licence as one JSON line
  without connecting.
- **Free space:** about 1.2 GB for a reinstall and about 1.4 GB for a first
  install; `--plan` prints this in the `disk` field.

## Mandatory explicit num_ctx

Some Ollama Modelfiles ship with a 262144 context default — without an
explicit `num_ctx` the KV cache balloons by gigabytes and generation slows
down several-fold. Every Charoite call to Ollama passes `num_ctx` explicitly:
`llm.num_ctx` (8192) for the live loop and documents, 16384 for graph
extraction and the retro-fill of minutes, which read a long transcript after
the meeting. `mlx_lm.server` takes its context at server start instead.

## Embeddings: bge-m3

`bge-m3` (Ollama, ~1.2 GB resident) turns text into vectors for the
core revision (tier3), the hint memory's graph search and the app's search.
It stays on Ollama whatever `llm.engine` says — `mlx_lm.server` serves no
embeddings. `sufler.embed_model` swaps it, but the
thresholds (the core revision's 0.55 prefilter) were
tuned on bge-m3's cosine spread.

**Input ceiling: 2048 tokens.** The model declares 8192, but Ollama cuts the
input at the runner's physical batch: measured 2026-09-26 on Ollama 0.34.4, a
longer input returns HTTP 200 with `prompt_eval_count` 2048, and a unique
tail past the limit leaves the vector unchanged (cosine 1.0). That is 5–6
thousand characters of graph text; search chunks stay under it (the longest
of 80 on a working graph is 1587 tokens). Since 0.87.0 every request goes out
with `truncate: false`, so an over-long input is refused (HTTP 400) instead of
cut silently; the embedding door retries that batch with truncation and says
so once, naming the batch's longest text by number and length (never its
content).

Requests are batched — at most 64 texts and 72 000 characters per call:
Ollama 0.34 refused 808 cores (162 677 characters) sent as one request with
HTTP 400, while the same texts in batches of 100 went through.

## NLI: mDeBERTa-v3 (optional)

Embeddings measure "is this about the same thing"; NLI measures "does this
state the same thing" — "the budget is approved" and "the budget is not
approved" are near twins for bge-m3 and a contradiction for NLI.
`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7` (ONNX, ~1.1 GB)
runs on onnxruntime + tokenizers, no torch. It is the judge for three things:
dropping theses that repeat each other (entailment both ways, threshold 0.8),
the semantic dedup of the core revision, and the decision gate's zero-shot
fallback (below).

Nothing downloads it. Put `model.onnx`, `tokenizer.json` and `config.json`
into `models/nli/` under the data root, for example with
`optimum-cli export onnx --model MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7 models/nli/`.
`config.json` must carry `id2label` with exactly `entailment`, `neutral` and
`contradiction` on indices 0, 1, 2 in any order: the entailment logit is read
from it, never guessed. A missing `config.json` or generic `LABEL_0…` names
switch the judge off, as if the model were absent: the daemon log says why once
(`тезис-дедуп выключен: …`), the core revision after a meeting prints
`tier3: пропущен — …`, the nightly one (`scripts/tier3_cores.py`) says it in its own log, and a malformed non-3-logit output raises `SeamTransportError` (treated as "not a duplicate" by the thesis dedup).
Without it theses are not deduplicated by meaning and the core revision does
not run (it says why in its log); everything else works as before.

The regular `scripts/doctor.py` reports NLI readiness the same way the daemon sees it (files, `config.json` labels, packages) without loading the model; it imports onnxruntime and tokenizers only if the model files are in place. A ready set does not mean inference works. For a dedicated local probe:

```bash
CHAROITE_ROOT=/path/to/data .venv/bin/python scripts/doctor.py --probe-nli
```

This checks only NLI, downloads no weights, and makes no LLM requests. If a meeting is running when the probe starts, it is deferred; a meeting that starts after this check does not cancel a probe already loading the model. Exit 0 means the judge canary passed; exit 1 means unavailable, failed, or deferred. This checks readiness, not quality on real meetings.

## Decision gate (research, shadow mode only)

Should a remark wake the model for ⚡ at all? Today structural checks decide
(a «?» or a question word, then length and repetition), and the model answers
"please clarify" when it finds no question — the refusal stays out of the
thread, but the seconds (and the cloud quota, if on) are spent. A decision
model (an encoder with a decision head, one pass, no generation) answers in
tens of milliseconds and returns a confidence.

`sufler.decision_gate_shadow: true` (off by default) runs it next to every
⚡ and decides nothing: the verdict is written to `logs/daemon.err.log` next to
the outcome (answered / refusal / failed) — label, confidence, latency,
never the text. Backends, best first: a trained head in
`models/decision/question_gate/` (`model.onnx`, `tokenizer.json`,
`labels.json` with the calibration temperature), otherwise zero-shot over the
NLI model, otherwise off with a line saying why. `scripts/gate_bench.py`
(`harvest`, `eval`, `shadow`) turns those lines into a number — how many
empty calls the gate would save and how many real questions it would lose.
Candidates and plan: [research/decision-gate.md](research/decision-gate.md)
(in Russian).

## English meetings

The default STT targets Russian. For English audiences:

- **Parakeet TDT 0.6B v3** (`stt.backend: parakeet`) — 6.32% WER on the Open
  ASR Leaderboard vs 7.44% for Whisper, up to thousands of times real-time;
  already supported in the config.
- **Moonshine** — streaming by design (words appear as you speak, ~107 ms
  latency, models from 27 MB) — a candidate for early question detection
  instead of a server-side streaming STT.
- `whisper-large-v3-turbo` — the multilingual fallback (100+ languages).

## Chinese meetings

- **SenseVoice Small** (`stt.backend: sensevoice`) — the specialized path:
  Chinese plus four more East Asian languages in one 228 MB int8 model,
  run through the same sherpa-onnx that is already installed for diarization
  — no new dependency. Text normalization is on (`use_itn`), so numbers and
  times arrive as digits («3点15分» → «3:15») rather than spelled out; for
  minutes and action items that is the difference between usable and
  rewrite-by-hand. Install: `scripts/get_models.py --stt sensevoice`.
- `whisper-large-v3-turbo` (`stt.backend: whisper`, `language: zh`) remains
  the fallback — multilingual, heavier, and a generalist on Chinese.

**What we measured (10.08, `scripts/stt_bench.py --compare`).** On English
synthesized phrases Whisper is more accurate: CER 0.064 against SenseVoice's
0.149 — so do not switch to SenseVoice for English «just in case». The
Chinese half of the comparison is still missing: the macOS Chinese voice is
listed but not downloaded on our machine, and `say` returns silence instead
of speech. Until that number exists, «SenseVoice is better on Chinese» is a
reasonable expectation from its design, not a result we can show.

The main LLM, Qwen, is native in Chinese either way.

## Phones (roadmap)

Memory budget: a 6 GB phone realistically gives a model ~3–3.5 GB. The
working mobile stack: **Moonshine Tiny/Base** (27–245 MB, CPU) or ANE-based
ASR + **qwen3.5:0.8b/2b** (~25–40 tok/s on phones) for theses and summaries.
On iOS additionally: the built-in ~3B Foundation Models (iOS 26+, zero
download) and Core AI for native Swift inference; diarization via ANE
pipelines. Model choice stays in the config.

## Presets by RAM — macOS

Live suggestions and the graph LLM are the memory-hungry parts; STT (~1 GB)
and diarization (~0.5 GB) are constant. Numbers are the working set on Apple
Silicon with `num_ctx: 8192` for everything live (mandatory — larger contexts
blow up RAM; only graph extraction after the meeting asks for 16384).

| RAM | Main LLM | Light LLM | STT | What you get |
|----|----|----|----|----|
| **4 GB** | — | — | GigaAM | Not enough for a local LLM. Run STT only (live transcript + saved minutes). Suggestions can go to Ollama on another machine you own — but that sends transcripts off this device, so it requires an explicit `llm.allow_remote: true` in the config and is refused under `CHAROITE_NO_CLOUD` (see [PRIVACY.md](../PRIVACY.md)). |
| **8 GB** | `qwen3.5:4b` (3.2 GB) | same model | GigaAM | Transcript, theses, draft minutes, basic suggestions. One model serves both roles; no parallel Claude layer. The graph works — see the 19.08 benchmark below — but déjà vu and the core revision are off: both pull in `bge-m3`, another 1.2 GB next to the system. |
| **16 GB** | `qwen3.5:4b` (3.2 GB) | same model | GigaAM | Full live loop: suggestions + theses + minutes in parallel, plus semantic memory (déjà vu and core revision: `bge-m3`, +1.2 GB). Same model as on 8 GB — in the benchmark it finds more than `gemma4:12b`, while 12b together with the embedder would hit 17–19 GB on a 16 GB machine. Recommended entry point. |
| **32 GB** | `qwen3.8:27b-mlx` (16.9 GB) | `qwen3.5:4b` | GigaAM | More accurate quotes (96%) at the price of a three-times-slower extraction — which is background work and now yields to a live meeting. 35B is not here on purpose: 20.4 GB of weights plus STT, the embedder and the system is 27–30 GB out of 32, i.e. swap on the first long extraction. |
| **64 GB+** | `qwen4:35b-a3b` (24 GB GPU / 35 GB disk) | `qwen3.5:4b` | GigaAM | Working set (Ollama 0.40.21+): MLX nvfp4, +19% decisions and 100% verifiable quotes vs `qwen3.6:35b-mlx` in a single pass (second pass not needed). Headroom for longer meetings and offline rebuild without eviction; rollback: `qwen3.6:35b-mlx`. |

Rules of thumb: below 8 GB, keep only STT locally. The `small_model` always
runs next to the main one, so budget for both at once.

The app's first-run wizard reads the machine's memory, recommends the row
that fits with room to spare and applies it as a whole: besides `model` and
`small_model` it writes `think_model` (main model on 64 GB, light below),
`markup_model` (main on 32/64 GB, light on 8/16), `deja_vu` and `tier3` (off
on 8 GB only) and `graph: true` on every profile. No profile writes
`graph_second_pass`: the second extraction pass is on by default only where it was
measured — `qwen3.6:35b-mlx` on Ollama with `language: ru` (decision coverage
57–65 % → 77–82 %, +2–2.5 model minutes per meeting). The daemon decides this
from `llm.model`; your own `graph_second_pass: true` or `false` always wins.
Rewordings of one decision (overlapping chunks, minutes read twice) are merged
on the way out without a model call — `graph_decision_merge: true`, for
`language: ru` only; off by default: short wordings can still merge different
decisions. Both the merge and the second pass treat two lines as one decision only when
their labels match exactly — numbers, 2–3-letter words like CRM and one-letter variants (except function letters such as
«а», «в», «к», «с»: «вариант А» and «вариант В» still merge; abbreviations like «т. д.» are cut
only in lower case, so a sentence-initial «Т. е.» counts as two labels):
a general line no longer swallows its refinements («… to CRM», «… to DWH»), at the cost of
about 4 % more lines on the 17-meeting bench.

**Dialogue markup and the light profiles.** The loop that splits a paragraph
into replies needs verbatim output: validation compares the words and drops
any answer where the model changed something. A 4B edits more often than
gemma, so on the 8 and 16 GB profiles markup fires less often — that is the
price of a light set, not a breakage. On 32 and 64 GB the profile puts the
main model here, the one that is resident anyway.

**The 30B floor is retired (benchmark 19.08).** The same
`scripts/bench_extract.py` on three real meetings (24–106k characters) gave:
`qwen3.5:4b` — 3/3 parsed, 31 decisions, 30 cores, 96% quotes, 113 s median;
`gemma4:12b` — 3/3, 28 decisions, 24 cores, 100% quotes, 353 s;
`gemma4:latest` (e4b) — 3/3, 16 decisions, 23 cores, 95%, 152 s;
`GigaChat3.1-10B` — 2/3, broken JSON in five parts out of six. So a 4B model
extracts the graph better than a 12B one, and what breaks the schema is a
particular model rather than the size class. `gemma4:latest` left the 16 GB
row for the same reason: it is heavier (8.9 GB against 7.0) and finds less.

## Presets by RAM — iOS / iPadOS (plan)

Today the phone runs no models at all: the [iPhone](../app-ios/README.md) and
[Android](../app-android/README.md) companions record and deliver the audio,
and STT, diarization, the LLM and the graph run on the Mac. The table below is
the plan for on-device work, not a shipped feature.

Phones and tablets can't hold a 30B model, so the split is different: the
device does STT and light generation, anything heavier goes to a Mac over the
REST API (`llm.base_url`). iOS RAM is also capped per app (roughly half the
physical RAM), so the usable budget is smaller than the sticker number.

| Device RAM | Local | Over REST API | Notes |
|----|----|----|----|
| **4 GB** (older iPhone/iPad) | STT only (Moonshine Tiny, ANE) | suggestions, theses, graph | Thin client. Live transcript on device, everything smart from the Mac. |
| **6 GB** (iPhone 15/16 base) | STT + `qwen3.5:0.8b` for theses | suggestions, minutes, graph | On-device theses and quick answers; the Mac handles depth. |
| **8 GB** (iPhone Pro, iPad) | STT + `qwen3.5:2b` | graph, cloud layer | Most of the live loop runs locally; only the graph needs the Mac. |
| **iOS 26+** (any) | + built-in ~3B Foundation Models | graph | Apple's on-device model ships free (zero download) via Core AI — use it for theses/classification, keep the graph on the Mac. |

The mobile STT choice is **Moonshine** (streaming by design, 27–245 MB, ~107 ms
latency) rather than GigaAM, which is tuned for the Mac. Diarization on iOS
runs through ANE pipelines. All of this stays configurable — the phone is a
client that can borrow the Mac's models whenever they're reachable.

## Cloud models (when the layer is on)

The cloud layer is off by default in full — which switch enables what is
described in [PRIVACY.md](../PRIVACY.md). This section is only about model
choice.

| Config key | Default | Where it runs |
|----|----|----|
| `cloud_debrief_model` | `claude-sonnet-5-5` | post-meeting debrief: quality is enough while time and spend are lower; put `claude-opus-5` here to go back to Opus |
| `cloud_model` | `claude-opus-5` | nightly core and dossier reviews (not the debrief) — not at conversation speed, so the strongest model is worth it |
| `cloud_live_model` | `claude-haiku-4-5` | answering a question mid-meeting: speed matters more |
| `cloud_hints_model` | `claude-haiku-4-5` | revision of the on-screen thread (`cloud_hints`): same, but more often |
| `cloud_effort` | `medium` | reasoning effort for the post-meeting debrief (`low`…`max`, or `auto`). Headless `claude -p` otherwise runs at `high` (at `max` from a shell with a global setting): by 80 review logs (28.08–08.09) 22 debriefs hit the 30-minute ceiling on 34–47 graph edits and were quarantined; `medium` shortens the run so it fits those 30 minutes. The ceiling was not raised: the next meeting's worker waits for the graph lock just as long |
| `cloud_live_effort` | `low` | in-meeting calls (thread fixes, answer to a question, 60–90 s ceilings): shorter reasoning, faster reply |
| `cloud_night_effort` | `high` | nightly dossier and core reviews: 600 s ceiling and no graph lock, depth over speed |
| `cloud_night_tinfoil_model` | `deepseek-v4-1-flash` | nightly core review when `cloud_night_provider: tinfoil` (attested router, see PRIVACY.md) |
| `cloud_night_tinfoil_effort` | `max` | effort for the Tinfoil night review: `low`, `high`, `xhigh` or `max` (`medium` and `auto` are refused by the gateway; an unknown value falls back to `max` with a warning) |

Defaults live in one place — `src/cloud.py` — and match the example configs; a
mismatch fails a test. Previously the literal sat in every call site, and one
key (`cloud_model`) had two different defaults: with a trimmed config the
post-meeting debrief and the nightly review went to different models. The roles
are now split: `cloud_debrief_model` is the post-meeting debrief (Sonnet by
default; set `claude-opus-5` there to go back), `cloud_model` is only the
nightly core and dossier reviews, and `cloud_live_model` /
`cloud_hints_model` are the in-meeting calls.

The keys above drive the Claude CLI. The third chat engine is a different
thing: `llm.engine: cloud` sends hints, theses, the thread and minutes to an
OpenAI-compatible gateway instead of the local model. Its model is
`llm.cloud_model`, which has no default — the engine refuses to start without
it (the example config names `deepseek-chat`) — and it needs
`sufler.cloud_engine: true` as well. Embeddings, NLI and STT stay local with
any engine; when the gateway is unreachable the local model answers
(`llm.cloud_fallback_local`).

## Swapping models

Everything lives in `config/config.yaml`: `stt.backend`, `llm.model`,
`llm.small_model`, `sufler.think_model`, `sufler.markup_model`,
`sufler.embed_model`; the speaker-embedding model is just the file
`models/diar/embedding.onnx`, the NLI model — the folder `models/nli/`. The
simplest way to change the LLM set is a profile in the app's first-run wizard
(see the table above): it writes the models and the flags that go with them
in one step.
