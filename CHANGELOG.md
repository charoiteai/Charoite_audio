# Changelog

All notable changes to Charoite are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.106.2](https://github.com/charoiteai/Charoite_audio/compare/v0.106.1...v0.106.2) (2027-01-02)


### Bug Fixes

* correct graph parsing and qualified links across cache upgrades ([5064e56](https://github.com/charoiteai/Charoite_audio/commit/5064e562a4ca037414ae2dd5f854e44faad6eda7))
* lock-sync projection caches and harden conflicts and FTS5 ([f4f2616](https://github.com/charoiteai/Charoite_audio/commit/f4f2616c163b57f5b048d6c0b3b43d1758cfa13e))
* preserve dossier progress and distinguish interrupted nightly attempts ([f0c1e17](https://github.com/charoiteai/Charoite_audio/commit/f0c1e17ac7453b7fb58337fe39d57e783dfee5a2))
* report incomplete graph scans and keep paths on read errors ([2168331](https://github.com/charoiteai/Charoite_audio/commit/21683313c52cff8978aa17b8c0a87a017b5d0f2a))
* skip bytecode during staging and preserve the previous app on build failure ([#1076](https://github.com/charoiteai/Charoite_audio/issues/1076)) ([a879af8](https://github.com/charoiteai/Charoite_audio/commit/a879af82f7cc2dfed3d3067b31ab4179fa27b5f3))

## [0.106.1](https://github.com/charoiteai/Charoite_audio/compare/v0.106.0...v0.106.1) (2026-12-28)


### Bug Fixes

* **ci:** reject incomplete macOS release uploads on automatic retries ([#1052](https://github.com/charoiteai/Charoite_audio/issues/1052)) ([1b4a88d](https://github.com/charoiteai/Charoite_audio/commit/1b4a88d22c30ff2dc7222789b2312dd330ac6216))
* **nightly:** preserve dossier budget progress, report stalls, and reuse morning brief projection ([4013095](https://github.com/charoiteai/Charoite_audio/commit/4013095ba3b7f2bfbbc2f8e31b6fe200b77d1781))

## [0.106.0](https://github.com/charoiteai/Charoite_audio/compare/v0.105.0...v0.106.0) (2026-12-27)


### Features

* **app:** add read-only utterance audio player in meeting card ([#992](https://github.com/charoiteai/Charoite_audio/issues/992)) ([9fd9e81](https://github.com/charoiteai/Charoite_audio/commit/9fd9e8120a73807e6b7fcba61b37c9b18663814a))
* **app:** add STT replacement dictionary editor in Settings ([#991](https://github.com/charoiteai/Charoite_audio/issues/991)) ([d4900a0](https://github.com/charoiteai/Charoite_audio/commit/d4900a089227e6921198ee4edd696dbe0ed4e07d))
* **app:** enable full-duplex AEC voice barge-in with safe half-duplex fallback ([23003fe](https://github.com/charoiteai/Charoite_audio/commit/23003fe1c7073025cd247c3a9ed42ab2bbc9c086))
* **audio:** streaming Silero VAD phrase chunking and live GigaAM v4 int8 ([#997](https://github.com/charoiteai/Charoite_audio/issues/997)) ([0da5253](https://github.com/charoiteai/Charoite_audio/commit/0da5253130b112cf3324ffa46d8a52cb747ca59e))
* **debrief:** add local refinement engine, link verifier, strict-JSON fallback, and mutator RSS cap ([#941](https://github.com/charoiteai/Charoite_audio/issues/941)) ([3791b3b](https://github.com/charoiteai/Charoite_audio/commit/3791b3bf14251861579014adbfb3507f89ee76d5))
* **debrief:** integrate guarded Stop pipeline and verified Analysis tab UI ([#942](https://github.com/charoiteai/Charoite_audio/issues/942)) ([c18741f](https://github.com/charoiteai/Charoite_audio/commit/c18741f0967435809f35cad4b04bb1cf1f3d2d19))
* **debrief:** show a verified conclusion from the live thread ([#963](https://github.com/charoiteai/Charoite_audio/issues/963)) ([0bb3380](https://github.com/charoiteai/Charoite_audio/commit/0bb33807e142cadf1ac25db047f21d8458f1fc68))
* **dossier:** break down semantic_rejected telemetry and add safe structured append retry feedback ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#957](https://github.com/charoiteai/Charoite_audio/issues/957)) ([81b5035](https://github.com/charoiteai/Charoite_audio/commit/81b5035487d3ebc6c27a3c194d45fb6151a8ba8b))
* **dossier:** enforce Ollama JSON Schema and 1-based line_span anchors ([#965](https://github.com/charoiteai/Charoite_audio/issues/965)) ([824fbb0](https://github.com/charoiteai/Charoite_audio/commit/824fbb0dc87f3cff2124b85e42d02e8528400f8e))
* **dossier:** quarantine repeated topic refusals with content-free sidecar ([#1137](https://github.com/charoiteai/Charoite_audio/issues/1137)) ([#974](https://github.com/charoiteai/Charoite_audio/issues/974)) ([a4d42f8](https://github.com/charoiteai/Charoite_audio/commit/a4d42f8e16728e77bbadfe862a42402c74f7b4e5))
* **dossier:** require anchor quotes in additions, pass untrusted anchors to judge, and extend semantic can_split ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#960](https://github.com/charoiteai/Charoite_audio/issues/960)) ([2bf40d4](https://github.com/charoiteai/Charoite_audio/commit/2bf40d4425cf8863bff09918a1fb51c457737399))
* **dossier:** switch append generation to structured JSON patch ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#946](https://github.com/charoiteai/Charoite_audio/issues/946)) ([4bde1ce](https://github.com/charoiteai/Charoite_audio/commit/4bde1ce2bd08a2f44a829bc70fece16bb0023f69))
* **graph:** add local graph memory and budgeted dossier updates ([#1011](https://github.com/charoiteai/Charoite_audio/issues/1011)) ([8762640](https://github.com/charoiteai/Charoite_audio/commit/8762640504fd96a31b7d266bb29c28dafeba8d26))
* **graph:** add Wave 4 owner ledger, projection v2, revoke and CLI/MCP integration ([5bb2b67](https://github.com/charoiteai/Charoite_audio/commit/5bb2b673817a35ffd79f92fdf2fb603c42894408))
* **graph:** add Wave 4b threshold dossier compaction with conservation invariants and opt-in nightly runner ([9363950](https://github.com/charoiteai/Charoite_audio/commit/936395077b170a8e9e46f3a904b42ed8a4b35d58))
* **graph:** add Wave 5 proactive memory shadow engine, owner profile, and curiosity loop ([f4bb321](https://github.com/charoiteai/Charoite_audio/commit/f4bb3217d17f4b63c748f40e5041e500cfce892c))
* **mcp:** add read-only memory search, dossier, meetings and tasks tools ([#1243](https://github.com/charoiteai/Charoite_audio/issues/1243)) ([#995](https://github.com/charoiteai/Charoite_audio/issues/995)) ([70f74a5](https://github.com/charoiteai/Charoite_audio/commit/70f74a5d7e32672bb7db1ddfa1036120d67a8f75))
* **meetings:** add manual mid-meeting bookmark button, hotkey and minutes/debrief hook ([#1244](https://github.com/charoiteai/Charoite_audio/issues/1244)) ([#996](https://github.com/charoiteai/Charoite_audio/issues/996)) ([48549e6](https://github.com/charoiteai/Charoite_audio/commit/48549e61755871b6d1472e46be4d8c9c0d6947cc))
* **meetings:** rename and merge speakers from meeting card ([#1209](https://github.com/charoiteai/Charoite_audio/issues/1209)) ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([2f0e9fd](https://github.com/charoiteai/Charoite_audio/commit/2f0e9fd34bf90a9eea1db69581d2aedb1d065060))
* **memory:** add Wave 5b Patterns & Lessons engine and hardening fixes ([396c8a2](https://github.com/charoiteai/Charoite_audio/commit/396c8a23c74da09e4364cf7563709860d3b7d34d))
* **models:** update 64GB preset and local chat defaults to qwen4:35b-a3b ([#983](https://github.com/charoiteai/Charoite_audio/issues/983)) ([e7e5002](https://github.com/charoiteai/Charoite_audio/commit/e7e500253644f127b53e5168e49d724a7dd151a1))
* **stt:** bump onnx-asr to 0.13.0 and enable gigaam-v4 int8 in rebuild ([#1142](https://github.com/charoiteai/Charoite_audio/issues/1142)) ([#994](https://github.com/charoiteai/Charoite_audio/issues/994)) ([51d03d8](https://github.com/charoiteai/Charoite_audio/commit/51d03d8ea963aca02f8b5494eb1b66f442b7fc5c))
* **ux:** bundled demo graph, folder creation, localization and novice polish ([#980](https://github.com/charoiteai/Charoite_audio/issues/980)) ([00f96be](https://github.com/charoiteai/Charoite_audio/commit/00f96be4bcb665188c677db6282862b029ed2ca6))
* **vad:** optional Silero VAD v6.3 ONNX gate for live hub and rebuild ([#1141](https://github.com/charoiteai/Charoite_audio/issues/1141)) ([#976](https://github.com/charoiteai/Charoite_audio/issues/976)) ([16e948b](https://github.com/charoiteai/Charoite_audio/commit/16e948b7a166dcfa2d920b7c885cca9f3e3cf057))
* **voice:** add isolated Charoite Voice full-duplex companion ([ff00258](https://github.com/charoiteai/Charoite_audio/commit/ff002585950800e1cf26f9169642b1e1703f2dd4))
* **voice:** add opt-in privacy-guarded public web lookup ([2df5b52](https://github.com/charoiteai/Charoite_audio/commit/2df5b52fc1b98a592e5dc4c1a86067aabb288ed4))
* **voice:** burst-linked barge-in, in-place AEC, async Smart Turn, streaming ([aa36273](https://github.com/charoiteai/Charoite_audio/commit/aa36273da8f5a382f3ecaaa76d70669cb173e572))
* **voice:** connect private microphone turns, local speech and verified source replies ([2a099c5](https://github.com/charoiteai/Charoite_audio/commit/2a099c5c9c558a6bef3957d394743bb92fc634af))
* **voice:** improve work dialog synthesis, carryover, and projection freshness ([2da32d0](https://github.com/charoiteai/Charoite_audio/commit/2da32d05ccd37642290881fe16f86892cad09389))
* **voice:** support continuous local conversations from Today and chat ([51ad5bf](https://github.com/charoiteai/Charoite_audio/commit/51ad5bf7ba2150e9299103e9a4c826eee73e73f8))
* **windows:** add cross-platform core compatibility layer and Windows CI ([#981](https://github.com/charoiteai/Charoite_audio/issues/981)) ([a7a33a5](https://github.com/charoiteai/Charoite_audio/commit/a7a33a5398759867397d45278a40f1dffd5ddb9a))
* **windows:** add MVP screens, settings editor, Windows lock and portable pilot bundle ([#988](https://github.com/charoiteai/Charoite_audio/issues/988)) ([2732e17](https://github.com/charoiteai/Charoite_audio/commit/2732e1717f742560ea97d636f264e0e167bc4790))
* **windows:** add Tauri v2 desktop shell, WASAPI audio producer and Windows CI ([#984](https://github.com/charoiteai/Charoite_audio/issues/984)) ([db40499](https://github.com/charoiteai/Charoite_audio/commit/db404999e321a14a0043191b18cd0b10bb5ec3b0))


### Bug Fixes

* **app:** bind meeting forget confirmation to planned snapshot and scope ([#936](https://github.com/charoiteai/Charoite_audio/issues/936)) ([2b61b8a](https://github.com/charoiteai/Charoite_audio/commit/2b61b8a871f8eaf53adb063af0243aede72df3f6))
* **app:** verify confirmed meeting deletion plan under locks ([#938](https://github.com/charoiteai/Charoite_audio/issues/938)) ([8a1d4b5](https://github.com/charoiteai/Charoite_audio/commit/8a1d4b5dea72ccbf7fe5ec853b55bc82a2d2c4fb))
* **capture:** decode ScreenCaptureKit audio buffers by actual ASBD ([#1217](https://github.com/charoiteai/Charoite_audio/issues/1217)) ([#993](https://github.com/charoiteai/Charoite_audio/issues/993)) ([d9f6770](https://github.com/charoiteai/Charoite_audio/commit/d9f6770b87bd5d2ef912508ee63c543e6e701638))
* **daemon:** guard startup graph reads with sticky info status and docs ([f112155](https://github.com/charoiteai/Charoite_audio/commit/f1121551082fa32956cb3dba5087a62704d7d5f6))
* **debrief:** handle valid empty live-thread stop exports cleanly ([#1154](https://github.com/charoiteai/Charoite_audio/issues/1154)) ([#978](https://github.com/charoiteai/Charoite_audio/issues/978)) ([e6cec0a](https://github.com/charoiteai/Charoite_audio/commit/e6cec0a85b81f17c0d8890e81bd9cfc9fbb192a7))
* **debrief:** normalize quote matching, enable JSON schemas, and fix audit boundary ([#1102](https://github.com/charoiteai/Charoite_audio/issues/1102)) ([#948](https://github.com/charoiteai/Charoite_audio/issues/948)) ([29a9db0](https://github.com/charoiteai/Charoite_audio/commit/29a9db0f67ee7930986ce0484c9a3db7eca75bda))
* **debrief:** recover short drafts and preserve verified paragraphs ([#962](https://github.com/charoiteai/Charoite_audio/issues/962)) ([99f5c11](https://github.com/charoiteai/Charoite_audio/commit/99f5c1156915b4636cb73769f170c27da70a2f63))
* **doctor:** read tinfoil package pins from pyproject.toml ([#982](https://github.com/charoiteai/Charoite_audio/issues/982)) ([724888a](https://github.com/charoiteai/Charoite_audio/commit/724888a66e4bfed92fd6108c573036576950ddf5))
* **dossier:** break quarantine mass-refusal deadlock and pre-split large batches ([#989](https://github.com/charoiteai/Charoite_audio/issues/989)) ([5d44662](https://github.com/charoiteai/Charoite_audio/commit/5d446629388c91f83503f0aac8e996a039d663b9))
* **dossier:** canonicalize open-text quotes and add bounded semantic_check quote_feedback retry ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#950](https://github.com/charoiteai/Charoite_audio/issues/950)) ([f933ac4](https://github.com/charoiteai/Charoite_audio/commit/f933ac40e54e35bd5079f450730dd6ce8b24d13c))
* **dossier:** filter nested archive bundle artifacts before scan deduplication ([#1305](https://github.com/charoiteai/Charoite_audio/issues/1305)) ([5d5afb8](https://github.com/charoiteai/Charoite_audio/commit/5d5afb87081580dc1896e85dbd4ca7f07fffe9d7))
* **dossier:** fold trivial wikilink aliases, retry mismatched relevance quotes, and scale append num_predict ([#944](https://github.com/charoiteai/Charoite_audio/issues/944)) ([b262322](https://github.com/charoiteai/Charoite_audio/commit/b2623223d0ba8f5942ae861509d4cd611f051260))
* **dossier:** forward sanitized validator notes on retry, harden relevance spans, and split audit refusals ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#967](https://github.com/charoiteai/Charoite_audio/issues/967)) ([d0c0c46](https://github.com/charoiteai/Charoite_audio/commit/d0c0c461c775b670847ac856a6af97f6df871796))
* **dossier:** harden quote matching, quote_feedback retry, open-item contract, and 65k context step ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#958](https://github.com/charoiteai/Charoite_audio/issues/958)) ([82b0a2a](https://github.com/charoiteai/Charoite_audio/commit/82b0a2ab21d46050dcd845c1308d5e0467695cf4))
* **dossier:** match inline emphasis quotes, canonicalize wikilink sources, add context fallback and stage telemetry ([#943](https://github.com/charoiteai/Charoite_audio/issues/943)) ([6802d66](https://github.com/charoiteai/Charoite_audio/commit/6802d66e800eabdc1916c8351a5f70e87efc02dc))
* **dossier:** normalize patch speaker labels, omit anonymous people entries, and raise AUDIT_PREDICT to 4096 ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#947](https://github.com/charoiteai/Charoite_audio/issues/947)) ([0306b76](https://github.com/charoiteai/Charoite_audio/commit/0306b761947f18e2ce6250c34e7fa00a33524bbc))
* **dossier:** raise append/judge output ceilings, add schema feedback, and fix quote hints ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#961](https://github.com/charoiteai/Charoite_audio/issues/961)) ([82edc73](https://github.com/charoiteai/Charoite_audio/commit/82edc73d4698fc9126a1740a41089e9fe414be6a))
* **dossier:** raise MAIN_JUDGE_PREDICT to 4096, tighten quote copying, and separate claim_source_missing ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#949](https://github.com/charoiteai/Charoite_audio/issues/949)) ([6086452](https://github.com/charoiteai/Charoite_audio/commit/6086452b31e2bc61629caa0d4eaf5351ac18064e))
* **dossier:** retain meeting coverage and completed work on SIGTERM ([#1001](https://github.com/charoiteai/Charoite_audio/issues/1001)) ([ff178ce](https://github.com/charoiteai/Charoite_audio/commit/ff178ce9ecdbf50ab66ed4f889ec1103f29fd619))
* **dossier:** set APPEND_PREDICT=2800, split batch JSON truncation, harden quote matching and retry feedback ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#959](https://github.com/charoiteai/Charoite_audio/issues/959)) ([ea4e984](https://github.com/charoiteai/Charoite_audio/commit/ea4e984a63c804148ff99cb7eb2bb89f88afb3ba))
* **dossier:** stop quote echo on retries, align diarization rule, and add stage-progress retry budget ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([#964](https://github.com/charoiteai/Charoite_audio/issues/964)) ([be48444](https://github.com/charoiteai/Charoite_audio/commit/be484445a775b08b7ee77b71e3f2b2b11af22103))
* **dossier:** summarize repeated duplicate-name warnings and quiet re-scans ([#1136](https://github.com/charoiteai/Charoite_audio/issues/1136)) ([#973](https://github.com/charoiteai/Charoite_audio/issues/973)) ([7153c9f](https://github.com/charoiteai/Charoite_audio/commit/7153c9f515a15f82581b08871d1b9569fcae6437))
* **dossier:** use DOC_STREAM_TIMEOUT, report missing citations on retry, and split unattributed multi-source batches ([#945](https://github.com/charoiteai/Charoite_audio/issues/945)) ([1a2bc3f](https://github.com/charoiteai/Charoite_audio/commit/1a2bc3fb0337d79a9ab17fdd103b2722a144fd68))
* **import:** diarize external audio and process every transcript segment ([d626fcd](https://github.com/charoiteai/Charoite_audio/commit/d626fcd10aa4e7862b5e9d043de9d72783631aaf))
* **rebuild:** remove example names from name_speakers prompt and require quote evidence ([#1153](https://github.com/charoiteai/Charoite_audio/issues/1153)) ([#977](https://github.com/charoiteai/Charoite_audio/issues/977)) ([20e72f7](https://github.com/charoiteai/Charoite_audio/commit/20e72f7c075c13299930d8cf4ad8b7474b2c1831))
* resolve wave 1 audit defects, CI regressions, and docs ([e6b1eb1](https://github.com/charoiteai/Charoite_audio/commit/e6b1eb175d987435dd5616595e2fcd4f0e415ced))
* **ux:** first-run onboarding, readiness checks, meeting navigation and CLI ([#979](https://github.com/charoiteai/Charoite_audio/issues/979)) ([9218012](https://github.com/charoiteai/Charoite_audio/commit/92180126c2fdfa76c2fea47c1dd64744050c67c3))
* **voice:** avoid repeating indexed facts and preserve distinct decisions ([1ae03a9](https://github.com/charoiteai/Charoite_audio/commit/1ae03a9fe71f560f5c88ebfaec164926b810c5ce))
* **voice:** distinguish current plans from earlier decisions by subject ([1ac4930](https://github.com/charoiteai/Charoite_audio/commit/1ac4930225810876a928c1b8bef65aea6c65c52b))
* **voice:** interrupt owned audio processes and decline unverified answers ([de9682a](https://github.com/charoiteai/Charoite_audio/commit/de9682a82419315ce2448c0e89bd694e17312c03))
* **voice:** keep clipped search fragments out of spoken claims ([f318a8d](https://github.com/charoiteai/Charoite_audio/commit/f318a8d6711ea4cd15db80adba52434582549767))
* **voice:** keep independent warnings beside repeated search hits ([78be541](https://github.com/charoiteai/Charoite_audio/commit/78be541bab99e47af3e49b32d2e0b35234320e82))
* **voice:** match complete multi-sentence decisions within excerpts ([757330b](https://github.com/charoiteai/Charoite_audio/commit/757330b65ca1a984b90322dc44bd6068bc0d2f8d))
* **voice:** reserve audio output from meeting startup through teardown ([503aeee](https://github.com/charoiteai/Charoite_audio/commit/503aeee11e1f96f5bf4fd4c9c6e001cf0d725302))
* **voice:** track playback across app restarts and cite only primary sources ([cac1762](https://github.com/charoiteai/Charoite_audio/commit/cac176255f7cdeaa9ce35d4ba79fe724217f2424))
* **voice:** type local speech and language model request bodies ([7d06f0a](https://github.com/charoiteai/Charoite_audio/commit/7d06f0ab4d3b814a9fd469a7783f8b3fc927d9fb))
* **voice:** verify capture ownership and retain failed audio devices safely ([b2c7571](https://github.com/charoiteai/Charoite_audio/commit/b2c75717df70adcfc4ed7dc2c2834141c61d3581))
* **voice:** wait for silence and respect revised graph facts ([e46d7e8](https://github.com/charoiteai/Charoite_audio/commit/e46d7e8cb1d66eb0848649c8f19e558fe884dcdf))

## [0.105.0](https://github.com/charoiteai/Charoite_audio/compare/v0.104.0...v0.105.0) (2026-11-16)


### Features

* **app:** simplify workspace layout, meeting controls, and library search detail ([#933](https://github.com/charoiteai/Charoite_audio/issues/933)) ([b656c90](https://github.com/charoiteai/Charoite_audio/commit/b656c90d90ecb786158d390df397c64f02497614))
* **sufler:** add local chronological meeting feed with bounded cancellable transport ([2cf1c54](https://github.com/charoiteai/Charoite_audio/commit/2cf1c5465406549432f2a9203cc72310e0253686))


### Bug Fixes

* preserve live feed on worker cleanup refusal ([#930](https://github.com/charoiteai/Charoite_audio/issues/930)) ([68b53e3](https://github.com/charoiteai/Charoite_audio/commit/68b53e31624e61ec7fda058d094969adc137cc9d))
* preserve the first dossier backup on timestamp collision ([#927](https://github.com/charoiteai/Charoite_audio/issues/927)) ([e22118c](https://github.com/charoiteai/Charoite_audio/commit/e22118c30dec61dc109fd6932792d6ba05f88403))

## [0.104.0](https://github.com/charoiteai/Charoite_audio/compare/v0.103.1...v0.104.0) (2026-11-11)


### Features

* **tasks:** ревизор статусов поручений на локальной модели (№998) ([#917](https://github.com/charoiteai/Charoite_audio/issues/917)) ([7df58e1](https://github.com/charoiteai/Charoite_audio/commit/7df58e13a11d13c1be71769f75f30115e64b41df))


### Bug Fixes

* **dossier:** scale stage context windows, table quotes, and telemetry sidecar ([#923](https://github.com/charoiteai/Charoite_audio/issues/923)) ([910b923](https://github.com/charoiteai/Charoite_audio/commit/910b923c85b6a2398a6a7426b4f0feb2aba1f211))

## [0.103.1](https://github.com/charoiteai/Charoite_audio/compare/v0.103.0...v0.103.1) (2026-11-08)


### Bug Fixes

* **dossier:** admit full input and bound claim audits ([#990](https://github.com/charoiteai/Charoite_audio/issues/990)) ([36668a4](https://github.com/charoiteai/Charoite_audio/commit/36668a49d52377fb54aa5340140bbfaa547fcb57))

## [0.103.0](https://github.com/charoiteai/Charoite_audio/compare/v0.102.0...v0.103.0) (2026-11-07)


### Features

* **dossier:** preserve history when adding new meeting facts ([#909](https://github.com/charoiteai/Charoite_audio/issues/909)) ([1ae08c2](https://github.com/charoiteai/Charoite_audio/commit/1ae08c23c74ee1b0a3799e137c27c1c1b24b7962))


### Bug Fixes

* bind release signing to reviewed archive and app anchor ([#908](https://github.com/charoiteai/Charoite_audio/issues/908)) ([ca7144d](https://github.com/charoiteai/Charoite_audio/commit/ca7144d9b46481c9572fa74f03a112b4207b7639))
* **ci:** pin full Linux pytest to the explicit Ubuntu baseline ([#912](https://github.com/charoiteai/Charoite_audio/issues/912)) ([0058328](https://github.com/charoiteai/Charoite_audio/commit/005832892bfb8b9d8cca9d90ed70537d69242d3a))
* **dossier:** share parsing and preserve author edits ([#902](https://github.com/charoiteai/Charoite_audio/issues/902)) ([f0a3ce5](https://github.com/charoiteai/Charoite_audio/commit/f0a3ce57568efb5e2246fd25e627fa76114e152f))
* **nightly:** distinguish dossier refusal phases safely ([#910](https://github.com/charoiteai/Charoite_audio/issues/910)) ([2106ed5](https://github.com/charoiteai/Charoite_audio/commit/2106ed52c9b3f70f5d0c8b6363e9e3171ae767be))

## [0.102.0](https://github.com/charoiteai/Charoite_audio/compare/v0.101.0...v0.102.0) (2026-11-01)


### Features

* **dossier:** generator input label in the header, not a rebuild trigger (№842) ([#894](https://github.com/charoiteai/Charoite_audio/issues/894)) ([6303ace](https://github.com/charoiteai/Charoite_audio/commit/6303ace6f5ee6351f5c70f2ba6f33f2a6925091f))


### Bug Fixes

* bind graph mutations to physical graph identity ([826001b](https://github.com/charoiteai/Charoite_audio/commit/826001b200fa4f6cd63666df0c285d4553641145))
* **dossier:** author edits survive an owner-typed heading ([#895](https://github.com/charoiteai/Charoite_audio/issues/895)) ([ebb52d3](https://github.com/charoiteai/Charoite_audio/commit/ebb52d3eec7839df3d304f1b3437abcf88bce6fb))
* **dossier:** preserve revision hold when its date is damaged ([#900](https://github.com/charoiteai/Charoite_audio/issues/900)) ([fdaae01](https://github.com/charoiteai/Charoite_audio/commit/fdaae018c3db9dd713bd9f60a21c79a1081490d4))
* **forget:** match manifest paths and preserve malformed records ([#897](https://github.com/charoiteai/Charoite_audio/issues/897)) ([58b60eb](https://github.com/charoiteai/Charoite_audio/commit/58b60ebd334acbfc3cf6d06c45fd76ce48c08935))
* **graph:** refresh forget plans and indexes under the shared lock ([#899](https://github.com/charoiteai/Charoite_audio/issues/899)) ([bf947b8](https://github.com/charoiteai/Charoite_audio/commit/bf947b8fe5e3ae136025d3fccf0e4d1f3e2107d5))

## [0.101.0](https://github.com/charoiteai/Charoite_audio/compare/v0.100.0...v0.101.0) (2026-10-30)


### Features

* **audio:** dead call channel content is a trace event during a call ([#884](https://github.com/charoiteai/Charoite_audio/issues/884)) ([0c91187](https://github.com/charoiteai/Charoite_audio/commit/0c9118706cba1c09025076f07b5725efa41359db))
* **debrief:** deadline gate on the debrief's tasks section ([#875](https://github.com/charoiteai/Charoite_audio/issues/875)) ([7003732](https://github.com/charoiteai/Charoite_audio/commit/70037324fa5824902f3e8e04a2e41370165f1ada))
* **dossier:** one plan for the dossier body by its meetings (part 1) ([#889](https://github.com/charoiteai/Charoite_audio/issues/889)) ([74a780b](https://github.com/charoiteai/Charoite_audio/commit/74a780b918cfdb8efa0c76cd63117cb03690b1b3))
* **graph:** second extraction pass with 6000-char chunks behind a flag ([#821](https://github.com/charoiteai/Charoite_audio/issues/821)) ([#866](https://github.com/charoiteai/Charoite_audio/issues/866)) ([63e2395](https://github.com/charoiteai/Charoite_audio/commit/63e2395d3ca889d34af670ca7e9b65b603f9b5f4))
* **graph:** second pass on by default for the measured model, explicit key wins ([#822](https://github.com/charoiteai/Charoite_audio/issues/822)) ([#870](https://github.com/charoiteai/Charoite_audio/issues/870)) ([453eea7](https://github.com/charoiteai/Charoite_audio/commit/453eea77359624ab578224ea79d9fee8fc001ed4))
* **llm:** model call ledger per consumer ([#807](https://github.com/charoiteai/Charoite_audio/issues/807)) ([#869](https://github.com/charoiteai/Charoite_audio/issues/869)) ([2e2f1cc](https://github.com/charoiteai/Charoite_audio/commit/2e2f1ccb6474beafd5665397592ce4936e4d1805))
* **probes:** memory bench in two layers — fact ranks once, synthesis replay from saved packets ([#890](https://github.com/charoiteai/Charoite_audio/issues/890)) ([d5ad477](https://github.com/charoiteai/Charoite_audio/commit/d5ad477720c14ca0541d52c1d5bcdd2d143b2b3f))


### Bug Fixes

* **brain:** send every meeting decision, participant and topic to memory ([#877](https://github.com/charoiteai/Charoite_audio/issues/877)) ([902320a](https://github.com/charoiteai/Charoite_audio/commit/902320aa919404d6368eb49c19dbf4e48b1bd01d))
* **dossier:** keep a cloud-reviewed body from the night rebuild ([#841](https://github.com/charoiteai/Charoite_audio/issues/841)) ([#881](https://github.com/charoiteai/Charoite_audio/issues/881)) ([ac1e6c3](https://github.com/charoiteai/Charoite_audio/commit/ac1e6c3e458629772936be129d38a67f62bd7f75))
* file snapshot sees a write that keeps mtime; one graph lock dir (№853) ([#887](https://github.com/charoiteai/Charoite_audio/issues/887)) ([47ffe9f](https://github.com/charoiteai/Charoite_audio/commit/47ffe9fea5d417b3d9f0928ce94658d0418aa5fd))
* **forget:** drop a meeting item as a block, delete night dossiers that retell it ([#888](https://github.com/charoiteai/Charoite_audio/issues/888)) ([0161b6a](https://github.com/charoiteai/Charoite_audio/commit/0161b6a0bcfdcffa0219890e85233aa350fa6b2b))
* **graph:** an entity type outside the parse list gives no new node ([#885](https://github.com/charoiteai/Charoite_audio/issues/885)) ([66ca698](https://github.com/charoiteai/Charoite_audio/commit/66ca698be7948c227e5fa88337cb4aa12c537099))
* **graph:** bare name guessed by substring is judged by the namesake gate ([#876](https://github.com/charoiteai/Charoite_audio/issues/876)) ([33a6889](https://github.com/charoiteai/Charoite_audio/commit/33a688919a32227cc0e4343d929e982041c2d1aa))
* **graph:** keep stable node description, meeting episode on its line ([#882](https://github.com/charoiteai/Charoite_audio/issues/882)) ([f5b38b9](https://github.com/charoiteai/Charoite_audio/commit/f5b38b9a7cf21ebc924f59c6862c701023683ab9))
* **graph:** merge reworded duplicate decisions on the way out of extract ([#824](https://github.com/charoiteai/Charoite_audio/issues/824)) ([#871](https://github.com/charoiteai/Charoite_audio/issues/871)) ([63f98d1](https://github.com/charoiteai/Charoite_audio/commit/63f98d1379eabd0535d0e6114861e7a12916cab8))
* **graph:** second pass keeps opposite and specific decisions ([#833](https://github.com/charoiteai/Charoite_audio/issues/833)) ([#872](https://github.com/charoiteai/Charoite_audio/issues/872)) ([2216f53](https://github.com/charoiteai/Charoite_audio/commit/2216f53247d593a58adcb70ef0974c225e136a80))
* **memory:** dossier band in EXPAND and LIVE profiles ([#893](https://github.com/charoiteai/Charoite_audio/issues/893)) ([7ff31be](https://github.com/charoiteai/Charoite_audio/commit/7ff31be3d1706e94cd1a77774cad15c608e2150a))
* **nightly:** Sunday dossier night stays incremental, full rebuild only by hand ([#879](https://github.com/charoiteai/Charoite_audio/issues/879)) ([2ee773c](https://github.com/charoiteai/Charoite_audio/commit/2ee773c05c5d4e14af0d48e14eda6fd7d0d2dde4))
* **pii:** mask lowercase names, drop speaker labels and speech spans ([#874](https://github.com/charoiteai/Charoite_audio/issues/874)) ([c86e9c1](https://github.com/charoiteai/Charoite_audio/commit/c86e9c16bf0a4fdfb8a6ebfabee85b16992af2b6))
* **privacy:** non-UTF-8 text, media by signature, push hint after squash ([#880](https://github.com/charoiteai/Charoite_audio/issues/880)) ([1839377](https://github.com/charoiteai/Charoite_audio/commit/1839377a04d379121e1258741e35593c6cd01a6a))
* **tests:** refuse a run under background QoS instead of failing on timeouts ([#817](https://github.com/charoiteai/Charoite_audio/issues/817)) ([#868](https://github.com/charoiteai/Charoite_audio/issues/868)) ([d260f87](https://github.com/charoiteai/Charoite_audio/commit/d260f87958f310cd75588578dac27fc2cacd1ee8))
* **tier3:** judge only cores with an essence of their own ([#628](https://github.com/charoiteai/Charoite_audio/issues/628)) ([#886](https://github.com/charoiteai/Charoite_audio/issues/886)) ([5a71bbb](https://github.com/charoiteai/Charoite_audio/commit/5a71bbb9ee282e433543b600c3969bf1791d0586))


### Performance Improvements

* **daemon:** live minutes draft every 600 s instead of 150 s ([#892](https://github.com/charoiteai/Charoite_audio/issues/892)) ([efcea77](https://github.com/charoiteai/Charoite_audio/commit/efcea7766a6dbf753324f8035621057f340ba6c2))

## [0.100.0](https://github.com/charoiteai/Charoite_audio/compare/v0.99.0...v0.100.0) (2026-10-27)


### Features

* **daemon:** name macOS Low Power Mode while hints slow down ([#856](https://github.com/charoiteai/Charoite_audio/issues/856)) ([b311d53](https://github.com/charoiteai/Charoite_audio/commit/b311d5304b0e5b14adba0915c8a1367a26e2ea44))
* **graph:** bare name with living namesakes is not written into a node by a meeting ([#864](https://github.com/charoiteai/Charoite_audio/issues/864)) ([15cd746](https://github.com/charoiteai/Charoite_audio/commit/15cd746ffae5fc4d0f9543ac8b14c1f9c3378b0a))
* **graph:** доктор считает сборные узлы людей, лента graph_feed.json (№611 этап 1) ([#858](https://github.com/charoiteai/Charoite_audio/issues/858)) ([effd1b2](https://github.com/charoiteai/Charoite_audio/commit/effd1b2ff6c2dcd74ceb6f755c320ac25feb04dc))
* **meeting:** keep the after-call tail out of the published meeting ([#852](https://github.com/charoiteai/Charoite_audio/issues/852)) ([030cf29](https://github.com/charoiteai/Charoite_audio/commit/030cf29a8a965f84521e8b6d7053181bf6e33ce8))
* **minutes:** deadline gate marks an action item's deadline the speech does not confirm ([#859](https://github.com/charoiteai/Charoite_audio/issues/859)) ([ed705d8](https://github.com/charoiteai/Charoite_audio/commit/ed705d8809a1d3509194d4ba7d128609bf4e4c9b))
* **night:** ночная ревизия ядер через Tinfoil с аттестацией (этап 1, №792) ([#857](https://github.com/charoiteai/Charoite_audio/issues/857)) ([2e9abd0](https://github.com/charoiteai/Charoite_audio/commit/2e9abd0421211193856a4f2534d88817b3b6b7ca))
* **privacy:** fake names instead of real ones in cloud prompts ([#793](https://github.com/charoiteai/Charoite_audio/issues/793)) ([#860](https://github.com/charoiteai/Charoite_audio/issues/860)) ([8f2e2d7](https://github.com/charoiteai/Charoite_audio/commit/8f2e2d7e48f67e9accb9fed1ed3a34fc3c14d7bc))


### Bug Fixes

* **chat:** search only locally, drop the companion server read path ([#854](https://github.com/charoiteai/Charoite_audio/issues/854)) ([e8d5f4d](https://github.com/charoiteai/Charoite_audio/commit/e8d5f4d8f10bf2140dfef8c27ec881ef9a3e80cc))
* **dossier:** diarization label is never an actor of a dossier ([#865](https://github.com/charoiteai/Charoite_audio/issues/865)) ([ec7ca0a](https://github.com/charoiteai/Charoite_audio/commit/ec7ca0afbf8cd081fb7677f41c6d6b2904baaab8))
* **graph:** recognise every merged-stub form, never write meetings into stubs ([#851](https://github.com/charoiteai/Charoite_audio/issues/851)) ([7a12de0](https://github.com/charoiteai/Charoite_audio/commit/7a12de0e1ccc57a74b22f5f533bdf06c9aabc99d))
* **live:** auto ⏮ matches speech only, letter+digit code counts once; remove deja-vu loop ([#850](https://github.com/charoiteai/Charoite_audio/issues/850)) ([8689731](https://github.com/charoiteai/Charoite_audio/commit/8689731eb85b9c0c2592448edeb4f28309edbac1))
* **meetings:** card reads the cloud review result from the meeting status ([#855](https://github.com/charoiteai/Charoite_audio/issues/855)) ([5a2989a](https://github.com/charoiteai/Charoite_audio/commit/5a2989ab50d30847956235d87edfcd3b4119a750))
* **search:** one coverage rule for the block winner, judged on the shown window ([#849](https://github.com/charoiteai/Charoite_audio/issues/849)) ([2ded71f](https://github.com/charoiteai/Charoite_audio/commit/2ded71f97747533f7fb13cc0213ee4005b2cbb12))
* **search:** semantic index owns its background refresh; tests and probes use own instances ([#847](https://github.com/charoiteai/Charoite_audio/issues/847)) ([da0b945](https://github.com/charoiteai/Charoite_audio/commit/da0b94535c4c30add3cc48cf3204046d6f683692))
* **search:** semantic index prune keeps unread files and applies while indexing runs ([#853](https://github.com/charoiteai/Charoite_audio/issues/853)) ([86c673b](https://github.com/charoiteai/Charoite_audio/commit/86c673b350a2e70cd755edd1bfa38716b0e62b2a))

## [0.99.0](https://github.com/charoiteai/Charoite_audio/compare/v0.98.1...v0.99.0) (2026-10-22)


### Features

* **privacy:** guard checks graph people names on the maintainer machine ([#841](https://github.com/charoiteai/Charoite_audio/issues/841)) ([da82f93](https://github.com/charoiteai/Charoite_audio/commit/da82f93fa6126cc9bcc037dd8c7be775ae477b8a))


### Bug Fixes

* **app:** task badge and memory meeting count match the screens they open ([#838](https://github.com/charoiteai/Charoite_audio/issues/838)) ([42c6389](https://github.com/charoiteai/Charoite_audio/commit/42c63890c48d0477004423d188cf9c4d3fb590a6))
* **busy:** resident local models count as a busy machine ([#595](https://github.com/charoiteai/Charoite_audio/issues/595)) ([#839](https://github.com/charoiteai/Charoite_audio/issues/839)) ([0e036c7](https://github.com/charoiteai/Charoite_audio/commit/0e036c708f72c4911a1143bdd8f6604cdce986ac))
* **fact-check:** numeric dates without version tails, year suffix only after a year ([#762](https://github.com/charoiteai/Charoite_audio/issues/762)) ([#845](https://github.com/charoiteai/Charoite_audio/issues/845)) ([a191890](https://github.com/charoiteai/Charoite_audio/commit/a1918907cb5e76beb996b780d9f59830d4ab1ce6))
* **mcp:** tool answers and errors pass one path scrub ([#762](https://github.com/charoiteai/Charoite_audio/issues/762)) ([#844](https://github.com/charoiteai/Charoite_audio/issues/844)) ([2cd3d94](https://github.com/charoiteai/Charoite_audio/commit/2cd3d94ba27210a82b537246b4f83a433fd8253d))
* **minutes:** the model no longer writes the meeting date ([#840](https://github.com/charoiteai/Charoite_audio/issues/840)) ([5380779](https://github.com/charoiteai/Charoite_audio/commit/5380779ca8025ac063f034972296b8bcabd67e40))
* **mutate:** a door decision moved to another module stays critical ([#762](https://github.com/charoiteai/Charoite_audio/issues/762)) ([#846](https://github.com/charoiteai/Charoite_audio/issues/846)) ([6485f78](https://github.com/charoiteai/Charoite_audio/commit/6485f788f0f5314ab8e124b2f4be8b4e4aed998c))
* **nemotron:** engine check compares mlx-audio with the product and probes the interpreter in use ([#836](https://github.com/charoiteai/Charoite_audio/issues/836)) ([87f02db](https://github.com/charoiteai/Charoite_audio/commit/87f02db0da372e4b8c7ca9aeb510350279490e94))

## [0.98.1](https://github.com/charoiteai/Charoite_audio/compare/v0.98.0...v0.98.1) (2026-10-21)


### Bug Fixes

* **prep:** "What you promised" shows only the owner's items ([#834](https://github.com/charoiteai/Charoite_audio/issues/834)) ([7ce58ba](https://github.com/charoiteai/Charoite_audio/commit/7ce58ba8dd31d55cbcadf74a7b43e90d9b97f82d))

## [0.98.0](https://github.com/charoiteai/Charoite_audio/compare/v0.97.0...v0.98.0) (2026-10-20)


### Features

* **chat:** one model-window budget for the turn, search at 25×1000 ([#832](https://github.com/charoiteai/Charoite_audio/issues/832)) ([7aeb56d](https://github.com/charoiteai/Charoite_audio/commit/7aeb56d938fbdf7656eb2f481b92d5faa9df23bc))


### Bug Fixes

* **chat:** search decides "not in memory", the answer no longer contradicts itself ([#830](https://github.com/charoiteai/Charoite_audio/issues/830)) ([aa9bdf4](https://github.com/charoiteai/Charoite_audio/commit/aa9bdf4f7f4f79aa3db7b90a2332abfa2ba57827))
* **rebuild:** judge a recording by its writer's claim on the .pcm, not by the meeting lock ([#825](https://github.com/charoiteai/Charoite_audio/issues/825)) ([adf6d69](https://github.com/charoiteai/Charoite_audio/commit/adf6d6938400d6b3def924e7c3d7ffd7cf2b7462))

## [0.97.0](https://github.com/charoiteai/Charoite_audio/compare/v0.96.0...v0.97.0) (2026-10-20)


### Features

* **chat:** one turn builder for chat, probes and the memory bench ([#818](https://github.com/charoiteai/Charoite_audio/issues/818)) ([0aef0e2](https://github.com/charoiteai/Charoite_audio/commit/0aef0e292774f282a31de68b1c7d128ef0ddb760))
* **dossier:** one queue across graphs and a time budget ([#819](https://github.com/charoiteai/Charoite_audio/issues/819)) ([1faef06](https://github.com/charoiteai/Charoite_audio/commit/1faef0690c6ccf2ab704b1d16174105f9bb0064c))
* **nightly:** evening slots with a gate, so a closed laptop does not lose the night ([#817](https://github.com/charoiteai/Charoite_audio/issues/817)) ([744b668](https://github.com/charoiteai/Charoite_audio/commit/744b668ff71bef54f8b2b4f01c238d6b05c73b02))


### Bug Fixes

* **app:** judge daemon death only after its stdout is drained ([#822](https://github.com/charoiteai/Charoite_audio/issues/822)) ([4fe6453](https://github.com/charoiteai/Charoite_audio/commit/4fe6453825e5fa42d39209e88ecdebe8882ee918))
* **app:** take the app binary from SwiftPM's bin path, so Swift 6.4 builds a bundle ([#821](https://github.com/charoiteai/Charoite_audio/issues/821)) ([15ae603](https://github.com/charoiteai/Charoite_audio/commit/15ae60334c2d70866d474909d9f52183a522602c))
* **chat:** folder indexes leave the chat, the map stays with its own chip ([#828](https://github.com/charoiteai/Charoite_audio/issues/828)) ([9ec191c](https://github.com/charoiteai/Charoite_audio/commit/9ec191c305df217b7f0d94ed42e4f991af57c5b8))
* **dossier:** Sunday full rebuild gets a budget and leaves the night tail its time ([#820](https://github.com/charoiteai/Charoite_audio/issues/820)) ([b78559f](https://github.com/charoiteai/Charoite_audio/commit/b78559fd629042201a2aebe31a70831787e770a5))
* **minutes:** one entry for post-model minutes steps on all four paths ([#815](https://github.com/charoiteai/Charoite_audio/issues/815)) ([09635d5](https://github.com/charoiteai/Charoite_audio/commit/09635d5e75581fd7b731a388316dbe176dc905aa))
* **models:** one download per target under a lock ([#823](https://github.com/charoiteai/Charoite_audio/issues/823)) ([246402a](https://github.com/charoiteai/Charoite_audio/commit/246402a94add82a6847e7d1809f2987de40e8027))
* **mutate:** slow green baseline is no longer read as a red one ([#824](https://github.com/charoiteai/Charoite_audio/issues/824)) ([806f67b](https://github.com/charoiteai/Charoite_audio/commit/806f67bb04f526da28153d5fbe91501c626b766d))

## [0.96.0](https://github.com/charoiteai/Charoite_audio/compare/v0.95.0...v0.96.0) (2026-10-17)


### Features

* **app:** Nemotron diarization button with config check and long-process gate ([#806](https://github.com/charoiteai/Charoite_audio/issues/806)) ([11f5b33](https://github.com/charoiteai/Charoite_audio/commit/11f5b33ea05f738276edcb3ac12a0eb3b1dc3114))
* **bench:** consolidate retrieval, evidence and runtime measurement tools ([#780](https://github.com/charoiteai/Charoite_audio/issues/780)) ([0baa53a](https://github.com/charoiteai/Charoite_audio/commit/0baa53a00213e13e129f663b349e3ad173b02813))
* **cloud:** separate model key for meeting debrief, Sonnet by default ([#770](https://github.com/charoiteai/Charoite_audio/issues/770)) ([5149770](https://github.com/charoiteai/Charoite_audio/commit/5149770552b2b49c8b48dec12ad44a8351028cbf))
* **doctor:** report NLI availability and add a local probe ([#788](https://github.com/charoiteai/Charoite_audio/issues/788)) ([937932b](https://github.com/charoiteai/Charoite_audio/commit/937932b5953b40983675d20e3c8de12ae332c965))
* **graph:** freshness by the matched block date in meeting-graph search ([#772](https://github.com/charoiteai/Charoite_audio/issues/772)) ([d4dda87](https://github.com/charoiteai/Charoite_audio/commit/d4dda875528d8d873fd256399bc5359236c9968d))
* **memory:** включить связанные источники в поиск приложения ([#776](https://github.com/charoiteai/Charoite_audio/issues/776)) ([1c74235](https://github.com/charoiteai/Charoite_audio/commit/1c74235887d6ffb86309cb7e29ceda2f3e9d966a))
* **nemotron:** install disk gate, memory field and offer() in --plan ([#787](https://github.com/charoiteai/Charoite_audio/issues/787)) ([b33525b](https://github.com/charoiteai/Charoite_audio/commit/b33525b0cb7ccbe4b11922ef021a7f15ed0457c4))
* **tasks:** allow undoing the last status change ([#794](https://github.com/charoiteai/Charoite_audio/issues/794)) ([4bac9c9](https://github.com/charoiteai/Charoite_audio/commit/4bac9c986c9a1424437d8fe6ad01fa66484019c3))


### Bug Fixes

* **capture:** one time axis per channel — dropped buffers no longer shift the mic ([#814](https://github.com/charoiteai/Charoite_audio/issues/814)) ([1be3ec7](https://github.com/charoiteai/Charoite_audio/commit/1be3ec70c2ee0ac365a25de5546631d4bc0f1b58))
* **chat:** preserve reading position during streamed replies ([#790](https://github.com/charoiteai/Charoite_audio/issues/790)) ([2605381](https://github.com/charoiteai/Charoite_audio/commit/2605381520a9b9bc22c1c80150c8e34d2d71fe3f))
* **ci:** docs-guard — package README/LICENSE scope ([#695](https://github.com/charoiteai/Charoite_audio/issues/695)) ([#807](https://github.com/charoiteai/Charoite_audio/issues/807)) ([97d9ad8](https://github.com/charoiteai/Charoite_audio/commit/97d9ad846d62056b4074426a68dd1c6dda2f4e95))
* **diarization:** preserve short replies of established Nemotron speakers ([#791](https://github.com/charoiteai/Charoite_audio/issues/791)) ([a1827ef](https://github.com/charoiteai/Charoite_audio/commit/a1827efecc03cf8bc0091ca3eb505897607e11b9))
* **diarization:** run selected Nemotron on microphone-only recordings ([#789](https://github.com/charoiteai/Charoite_audio/issues/789)) ([b7f2d5e](https://github.com/charoiteai/Charoite_audio/commit/b7f2d5e005d589b8b4d9412f2909ede2f75fa220))
* **dossier:** validate index schema before lookup ([#796](https://github.com/charoiteai/Charoite_audio/issues/796)) ([8547b5c](https://github.com/charoiteai/Charoite_audio/commit/8547b5cdc00cef5e8f0da2ba40a4c25e6b0a80d8))
* **gate:** bound zero-shot NLI confidence by absolute support ([#784](https://github.com/charoiteai/Charoite_audio/issues/784)) ([8a91073](https://github.com/charoiteai/Charoite_audio/commit/8a910735bc750d1bf68db23cf550702e8bf5393b))
* **llm:** the meeting owns the model keep-alive; local model is handed back at stop ([#811](https://github.com/charoiteai/Charoite_audio/issues/811)) ([b77f102](https://github.com/charoiteai/Charoite_audio/commit/b77f1025a63f8214f58599ddcedbc2963111d2a4))
* **memory:** deterministic graph search bench — drop seed pin, migrate alert keys ([#631](https://github.com/charoiteai/Charoite_audio/issues/631)) ([#771](https://github.com/charoiteai/Charoite_audio/issues/771)) ([df56a53](https://github.com/charoiteai/Charoite_audio/commit/df56a535c1b1c018ed10aa9a669c82d884b6c609))
* **memory:** deterministic graph search order on score ties ([#768](https://github.com/charoiteai/Charoite_audio/issues/768)) ([60ea056](https://github.com/charoiteai/Charoite_audio/commit/60ea0564d3c89b1dad7122a31fe8eb49f3d1ae83))
* **nemotron:** expose speech coverage for short and missed voices ([#795](https://github.com/charoiteai/Charoite_audio/issues/795)) ([732e600](https://github.com/charoiteai/Charoite_audio/commit/732e60070e0ab3315ea8c6c8767dfa5501a12e4d))
* **nemotron:** report live waits including tracker fallbacks ([#793](https://github.com/charoiteai/Charoite_audio/issues/793)) ([bbce9f1](https://github.com/charoiteai/Charoite_audio/commit/bbce9f168e16bc85041b3314a05dc902c59f84b4))
* **nli:** validate the entailment label order from model metadata ([#783](https://github.com/charoiteai/Charoite_audio/issues/783)) ([7d1d584](https://github.com/charoiteai/Charoite_audio/commit/7d1d58496d09a7a00f2c18fd997dce5cb2f4d5e7))
* post-merge review of Codex PRs — revert [#791](https://github.com/charoiteai/Charoite_audio/issues/791), safe task undo, doctor version advice ([#695](https://github.com/charoiteai/Charoite_audio/issues/695)) ([#808](https://github.com/charoiteai/Charoite_audio/issues/808)) ([8face92](https://github.com/charoiteai/Charoite_audio/commit/8face924abca18d6588e3ccdb393e5a3ba9963ef))
* **repo:** harden dossier fallback and repository guards ([#792](https://github.com/charoiteai/Charoite_audio/issues/792)) ([8f20fba](https://github.com/charoiteai/Charoite_audio/commit/8f20fba8d3074d534af2795434b93c1954f11541))
* **status:** status follows the transcript renamed mid-run; retry finds the running rebuild ([#810](https://github.com/charoiteai/Charoite_audio/issues/810)) ([a8c03d7](https://github.com/charoiteai/Charoite_audio/commit/a8c03d7fd7f13f1163d8904e3695e50505b7dda9))
* **storage:** validate retention and preserve distinct backups ([#809](https://github.com/charoiteai/Charoite_audio/issues/809)) ([29a023b](https://github.com/charoiteai/Charoite_audio/commit/29a023b99bfaab040a4b6c0de5f7b583759ca9bf))
* **ui:** keep meeting library usable in narrow windows ([#781](https://github.com/charoiteai/Charoite_audio/issues/781)) ([7a8e3f3](https://github.com/charoiteai/Charoite_audio/commit/7a8e3f357db56c329a7b6803b57b8e5ffebde01c))
* **ui:** keep task filters accessible at workspace minimum width ([#786](https://github.com/charoiteai/Charoite_audio/issues/786)) ([8fd42ec](https://github.com/charoiteai/Charoite_audio/commit/8fd42ec86bf212f7356a8a77699c4d6a4a79ed3e))
* **ui:** preserve chat drafts and clarify answer provenance ([#785](https://github.com/charoiteai/Charoite_audio/issues/785)) ([972f2aa](https://github.com/charoiteai/Charoite_audio/commit/972f2aa39021efd31f9ef960fcc43a3c038f9ab2))
* **ux:** correct context, selection, search and recovery across five screens ([#804](https://github.com/charoiteai/Charoite_audio/issues/804)) ([fc9c3c6](https://github.com/charoiteai/Charoite_audio/commit/fc9c3c6fa67bbf815a897657a19ee9746fdb2961))

## [0.95.0](https://github.com/charoiteai/Charoite_audio/compare/v0.94.0...v0.95.0) (2026-10-08)


### Features

* **diarization:** engine state in one function and an honest installer outcome ([#761](https://github.com/charoiteai/Charoite_audio/issues/761)) ([d2541cf](https://github.com/charoiteai/Charoite_audio/commit/d2541cff7baebea6b97d776e5071ad6e33da3107))


### Bug Fixes

* **derivatives:** module audit fixes for writes, derivatives and the vector cache ([#765](https://github.com/charoiteai/Charoite_audio/issues/765)) ([522cdcd](https://github.com/charoiteai/Charoite_audio/commit/522cdcda1063fe379f293a0b688f61b4d364aaab))
* **dossier:** a dossier not in UTF-8 no longer stops the nightly dossier step ([#763](https://github.com/charoiteai/Charoite_audio/issues/763)) ([b08acd0](https://github.com/charoiteai/Charoite_audio/commit/b08acd0e25fd842865038cd8c1d1091488da5fdc))

## [0.94.0](https://github.com/charoiteai/Charoite_audio/compare/v0.93.0...v0.94.0) (2026-10-06)


### Features

* **graph:** dossiers axis in the memory profile and bench ([#743](https://github.com/charoiteai/Charoite_audio/issues/743)) ([fd7c8d8](https://github.com/charoiteai/Charoite_audio/commit/fd7c8d840784677817585fa30719ac72d3b3305d))
* **memory:** consumer profiles in brain.py, the bench measures the daemon's path ([#734](https://github.com/charoiteai/Charoite_audio/issues/734)) ([53f5c43](https://github.com/charoiteai/Charoite_audio/commit/53f5c43d32fabce36f88a0a0ade18d0fe6f5b19b))


### Bug Fixes

* **audio:** disk and memory headroom checks before recording ([#319](https://github.com/charoiteai/Charoite_audio/issues/319)) ([#728](https://github.com/charoiteai/Charoite_audio/issues/728)) ([b48b204](https://github.com/charoiteai/Charoite_audio/commit/b48b20483698df609f502ee6e94c1616cac02604))
* **diarization:** a long channel the engine failed to label cancels the rebuild ([#732](https://github.com/charoiteai/Charoite_audio/issues/732)) ([d1f1b4e](https://github.com/charoiteai/Charoite_audio/commit/d1f1b4eaf25e6c6202ba571f2ebe9b20b568e51e))
* **diarization:** install the segmentation model with the voice set ([#730](https://github.com/charoiteai/Charoite_audio/issues/730)) ([b72081a](https://github.com/charoiteai/Charoite_audio/commit/b72081aeb5fe2a8533c66930fd5f175e45112ddb))
* **graph:** newest meeting reaches the dossier prompt ([#741](https://github.com/charoiteai/Charoite_audio/issues/741)) ([2a2c8b0](https://github.com/charoiteai/Charoite_audio/commit/2a2c8b0bb0549b9c83d2cff0a4ce6d64e6ebfb8f))
* **memory:** answer profile without dossiers ([#744](https://github.com/charoiteai/Charoite_audio/issues/744)) ([ef3dbb4](https://github.com/charoiteai/Charoite_audio/commit/ef3dbb449a5d839e086c55f9bd5fd31334187bcc))
* **memory:** the panel answer gets the role and budget 3000, and the shared system when its own search fails ([#752](https://github.com/charoiteai/Charoite_audio/issues/752)) ([7f3eaa9](https://github.com/charoiteai/Charoite_audio/commit/7f3eaa9fbb27ae12f48a35f08998484c1709adef))
* **mutation:** a door function's zone follows name mentions in its module ([#726](https://github.com/charoiteai/Charoite_audio/issues/726)) ([a37856d](https://github.com/charoiteai/Charoite_audio/commit/a37856d7ce819abe5358d998bdac28b41ea93454))
* **names:** отказы имён дописываются в конец ревизии, гонка и шум мимо раздела ([#727](https://github.com/charoiteai/Charoite_audio/issues/727)) ([1b5457d](https://github.com/charoiteai/Charoite_audio/commit/1b5457dd8a1ae4fa0749e16d5cb18011c948fc08))
* **privacy:** keep the previous minutes generation and scrub hints ([#733](https://github.com/charoiteai/Charoite_audio/issues/733)) ([282a528](https://github.com/charoiteai/Charoite_audio/commit/282a528f5a96f8bb580db3ca5f469decb6324a18))
* **privacy:** show a policy-refused model address before the meeting starts ([#724](https://github.com/charoiteai/Charoite_audio/issues/724)) ([17d0d83](https://github.com/charoiteai/Charoite_audio/commit/17d0d83496c1f4a7df4ac3042208ef2868ba37fb))
* **rebuild:** neutral labels for echo voices where the call channel is dead ([#747](https://github.com/charoiteai/Charoite_audio/issues/747)) ([79979f1](https://github.com/charoiteai/Charoite_audio/commit/79979f10854758eecd1369a041fd624a07e8bdd9))
* **status:** an unfinished rebuild is visible on the ready meeting ([#731](https://github.com/charoiteai/Charoite_audio/issues/731)) ([1b7118d](https://github.com/charoiteai/Charoite_audio/commit/1b7118d3c29d781163871bd282e8b3856a17a1e6))
* **transcript:** pending-names flag follows content, not the banner line ([#501](https://github.com/charoiteai/Charoite_audio/issues/501)) ([3c120ac](https://github.com/charoiteai/Charoite_audio/commit/3c120ac1516dd601344bcc50b4566cebaf11f4c6))

## [0.93.0](https://github.com/charoiteai/Charoite_audio/compare/v0.92.0...v0.93.0) (2026-10-03)


### Features

* **rebuild:** Nemotron labels the mic of a call, sherpa stays the fallback ([#509](https://github.com/charoiteai/Charoite_audio/issues/509)) ([#718](https://github.com/charoiteai/Charoite_audio/issues/718)) ([30f5dc9](https://github.com/charoiteai/Charoite_audio/commit/30f5dc9813190c12b1d79a6cbce3d6e817b8fb22))
* **rebuild:** Nemotron labels the mic of an in-person meeting ([#596](https://github.com/charoiteai/Charoite_audio/issues/596)) ([#722](https://github.com/charoiteai/Charoite_audio/issues/722)) ([f3a51cd](https://github.com/charoiteai/Charoite_audio/commit/f3a51cd5bab887ce34f683a421b4cdc33a754b98))


### Bug Fixes

* **diarize:** one call threshold for the live feed and the rebuild ([#586](https://github.com/charoiteai/Charoite_audio/issues/586), [#587](https://github.com/charoiteai/Charoite_audio/issues/587)) ([#721](https://github.com/charoiteai/Charoite_audio/issues/721)) ([1e81358](https://github.com/charoiteai/Charoite_audio/commit/1e8135875e79d6f48d39839c0c8854260d5381c2))
* **nemotron:** the stream child leaves with its parent, the journal says who ended it ([#720](https://github.com/charoiteai/Charoite_audio/issues/720)) ([648f826](https://github.com/charoiteai/Charoite_audio/commit/648f826c4e5ad5098be0686c3b11016d46777c67))
* **rebuild:** one owner rule for the live feed and the final transcript ([#509](https://github.com/charoiteai/Charoite_audio/issues/509)) ([#717](https://github.com/charoiteai/Charoite_audio/issues/717)) ([1ba1b70](https://github.com/charoiteai/Charoite_audio/commit/1ba1b70417005545d9874f073ab38650b2afca42))

## [0.92.0](https://github.com/charoiteai/Charoite_audio/compare/v0.91.0...v0.92.0) (2026-10-01)


### Features

* **diarize:** live Nemotron labels the other side in on mode, MLX cache capped always ([#478](https://github.com/charoiteai/Charoite_audio/issues/478)) ([#708](https://github.com/charoiteai/Charoite_audio/issues/708)) ([576f377](https://github.com/charoiteai/Charoite_audio/commit/576f3775547560baeae8eb6c2fa5a7a3229d06f4))
* **mutation:** sample of 60 over product code, critical zones hold the merge, resumable runs ([#469](https://github.com/charoiteai/Charoite_audio/issues/469)) ([#709](https://github.com/charoiteai/Charoite_audio/issues/709)) ([f4aebf9](https://github.com/charoiteai/Charoite_audio/commit/f4aebf9a5a0346323872ae449f98d2ad783ea90a))


### Bug Fixes

* **diarize:** an in-room microphone merges voice shards under a veto, not through a single bridge ([#711](https://github.com/charoiteai/Charoite_audio/issues/711)) ([b13c19e](https://github.com/charoiteai/Charoite_audio/commit/b13c19e6584b0719877c6f970b14860245449f46))
* **diarize:** one person, one label in the live feed of the stream mode ([#580](https://github.com/charoiteai/Charoite_audio/issues/580)) ([#715](https://github.com/charoiteai/Charoite_audio/issues/715)) ([a189f7c](https://github.com/charoiteai/Charoite_audio/commit/a189f7cef72827fc386f9a92fdecb0c9eee1ed70))
* **diarize:** the microphone keeps its own tracker slots on a big call ([#573](https://github.com/charoiteai/Charoite_audio/issues/573)) ([#714](https://github.com/charoiteai/Charoite_audio/issues/714)) ([bfd12ce](https://github.com/charoiteai/Charoite_audio/commit/bfd12ce47c8c325528b02d531ce9617c1a3e0a4c))
* **nemotron:** the live stream yields for its own footprint, not for machine pressure ([#579](https://github.com/charoiteai/Charoite_audio/issues/579)) ([#716](https://github.com/charoiteai/Charoite_audio/issues/716)) ([a017507](https://github.com/charoiteai/Charoite_audio/commit/a017507cb661aef9b00674dbd8a6b96eaeeeccee))

## [0.91.0](https://github.com/charoiteai/Charoite_audio/compare/v0.90.0...v0.91.0) (2026-09-30)


### Features

* **diarize:** replay recordings through the Nemotron shadow, check its journal and measure the child's memory ([#478](https://github.com/charoiteai/Charoite_audio/issues/478)) ([#706](https://github.com/charoiteai/Charoite_audio/issues/706)) ([e53ec04](https://github.com/charoiteai/Charoite_audio/commit/e53ec040ae003a5ecfb7a7a0c846361695353b09))
* **graph:** one model-address policy for the package factory and the app ([#522](https://github.com/charoiteai/Charoite_audio/issues/522)) ([#700](https://github.com/charoiteai/Charoite_audio/issues/700)) ([4c1de58](https://github.com/charoiteai/Charoite_audio/commit/4c1de580a51c2c12766109129ac355f04ce013b3))
* **markers:** pre-push gate judges every outgoing commit ([#541](https://github.com/charoiteai/Charoite_audio/issues/541)) ([#702](https://github.com/charoiteai/Charoite_audio/issues/702)) ([734f4af](https://github.com/charoiteai/Charoite_audio/commit/734f4afa9c799dec779b4efb65784a4af9693fb0))


### Bug Fixes

* **diarize:** speech of a voice candidate with no free slot reaches live STT ([#571](https://github.com/charoiteai/Charoite_audio/issues/571)) ([#707](https://github.com/charoiteai/Charoite_audio/issues/707)) ([893d177](https://github.com/charoiteai/Charoite_audio/commit/893d1771647bf25ea4830541ccf5671a1c34130d))
* **nemotron:** the audio thread never waits on shadow I/O and its child dies with the daemon ([#533](https://github.com/charoiteai/Charoite_audio/issues/533)) ([#701](https://github.com/charoiteai/Charoite_audio/issues/701)) ([441fbee](https://github.com/charoiteai/Charoite_audio/commit/441fbee2b1b09419610b96042a97ad413931647f))
* **rebuild:** an in-room meeting hints the mic as an upper bound and never names a collapsed label ([#705](https://github.com/charoiteai/Charoite_audio/issues/705)) ([ff208b3](https://github.com/charoiteai/Charoite_audio/commit/ff208b3ab9d706ece26a5bee10f8350a248cb672))
* **review:** the name-fix section tells the model its lines apply in one pass ([#704](https://github.com/charoiteai/Charoite_audio/issues/704)) ([fde3a6e](https://github.com/charoiteai/Charoite_audio/commit/fde3a6ee61a181a291a542cf7c270c211df5df1d))

## [0.90.0](https://github.com/charoiteai/Charoite_audio/compare/v0.89.0...v0.90.0) (2026-09-30)


### Features

* **graph:** charoite-graph command line searches a folder without the app ([#323](https://github.com/charoiteai/Charoite_audio/issues/323)) ([#698](https://github.com/charoiteai/Charoite_audio/issues/698)) ([c4bde51](https://github.com/charoiteai/Charoite_audio/commit/c4bde518a472d2a3a7e7d2371ebefdfce776055f))


### Bug Fixes

* **mutate:** the mutator names its data root through the canon door ([#440](https://github.com/charoiteai/Charoite_audio/issues/440)) ([#695](https://github.com/charoiteai/Charoite_audio/issues/695)) ([b17c188](https://github.com/charoiteai/Charoite_audio/commit/b17c1889db9a8a146db9a3a05cb5b0b3bdfe768d))
* **net:** requests, urllib and the audio websocket reach 127.0.0.1 directly, not through a proxy ([#699](https://github.com/charoiteai/Charoite_audio/issues/699)) ([d4c7549](https://github.com/charoiteai/Charoite_audio/commit/d4c75496ecd013f635eb189698d669415a7fc98a))

## [0.89.0](https://github.com/charoiteai/Charoite_audio/compare/v0.88.1...v0.89.0) (2026-09-29)


### Features

* **audio:** one sample axis per channel for chunks and frame listeners ([#687](https://github.com/charoiteai/Charoite_audio/issues/687)) ([414bc7f](https://github.com/charoiteai/Charoite_audio/commit/414bc7feed0c30c98c3cc7d7e27d657acb758a2a))
* **graph:** the vector door is the graph package's second entry ([#462](https://github.com/charoiteai/Charoite_audio/issues/462)) ([#693](https://github.com/charoiteai/Charoite_audio/issues/693)) ([b5eba00](https://github.com/charoiteai/Charoite_audio/commit/b5eba0011957410e0460459cd7e5be2aa2d516e4))
* **live:** streaming Nemotron runs in shadow on the call channel ([#478](https://github.com/charoiteai/Charoite_audio/issues/478) A2) ([#689](https://github.com/charoiteai/Charoite_audio/issues/689)) ([2bfb494](https://github.com/charoiteai/Charoite_audio/commit/2bfb494332cb3d086a86d74f7755ffc0e501b5ff))


### Bug Fixes

* **diarize:** an interpreter setting under ~ runs the engine instead of falling back ([#684](https://github.com/charoiteai/Charoite_audio/issues/684)) ([a52bfde](https://github.com/charoiteai/Charoite_audio/commit/a52bfde02414b9b75488b2193f07c3f4ff12496a))
* **forget:** every meeting log is found by the stamp its writer used ([#514](https://github.com/charoiteai/Charoite_audio/issues/514)) ([#691](https://github.com/charoiteai/Charoite_audio/issues/691)) ([0676615](https://github.com/charoiteai/Charoite_audio/commit/0676615fea294f6edf4b5a4a2336550eeaf1876f))
* **live:** the Nemotron stream frame is the model's 10 ms hop and every front is checked against the audio ([#478](https://github.com/charoiteai/Charoite_audio/issues/478)) ([#692](https://github.com/charoiteai/Charoite_audio/issues/692)) ([bcaeaa8](https://github.com/charoiteai/Charoite_audio/commit/bcaeaa867e7f4abb7cb5bf86781241d6755b0505))
* **names:** the name guard says which rule refused a proposed name ([#685](https://github.com/charoiteai/Charoite_audio/issues/685)) ([d92ed99](https://github.com/charoiteai/Charoite_audio/commit/d92ed99102a4d6a65c829c918acb5cc1f188b148))
* **rebuild:** the names warning tells a silent model from refused names ([#682](https://github.com/charoiteai/Charoite_audio/issues/682)) ([e60b6e7](https://github.com/charoiteai/Charoite_audio/commit/e60b6e721a8ef583a181ade97cec7cadc7923e93))
* **rebuild:** the transcript header keeps no local path of an engine refusal ([#686](https://github.com/charoiteai/Charoite_audio/issues/686)) ([1dbd0a3](https://github.com/charoiteai/Charoite_audio/commit/1dbd0a3378967b220f84a9ed911ec0bd5082b274))


### Performance Improvements

* **diarize:** one factory decides sherpa threads, the rebuild yields to a live meeting before each heavy step ([#688](https://github.com/charoiteai/Charoite_audio/issues/688)) ([bba62c4](https://github.com/charoiteai/Charoite_audio/commit/bba62c4521579df73e7dd6b3547604076c1c5d10))
* **diarize:** the pass after a meeting labels on two sherpa threads ([#508](https://github.com/charoiteai/Charoite_audio/issues/508)) ([#694](https://github.com/charoiteai/Charoite_audio/issues/694)) ([5fcac38](https://github.com/charoiteai/Charoite_audio/commit/5fcac38215ae1bab201fa4b6f4c248e57b095724))

## [0.88.1](https://github.com/charoiteai/Charoite_audio/compare/v0.88.0...v0.88.1) (2026-09-29)


### Bug Fixes

* **diarization:** the bundle python leaves no bytecode in the signed app ([#489](https://github.com/charoiteai/Charoite_audio/issues/489)) ([#681](https://github.com/charoiteai/Charoite_audio/issues/681)) ([28d1980](https://github.com/charoiteai/Charoite_audio/commit/28d1980dc5b6a0e23a42f6313b668f8e15d61b5f))
* **diarization:** the Nemotron installer works from the app bundle and never writes into it ([#489](https://github.com/charoiteai/Charoite_audio/issues/489)) ([#678](https://github.com/charoiteai/Charoite_audio/issues/678)) ([6a2f5de](https://github.com/charoiteai/Charoite_audio/commit/6a2f5deb317e7598c2ded712fa31a9e555c1f6d8))
* **doctor:** the doctor starts on any Python again — numpy only where the engine runs ([#490](https://github.com/charoiteai/Charoite_audio/issues/490)) ([#679](https://github.com/charoiteai/Charoite_audio/issues/679)) ([d918438](https://github.com/charoiteai/Charoite_audio/commit/d91843815f01a5c4d1dd2ec132f264b33fa3efc7))

## [0.88.0](https://github.com/charoiteai/Charoite_audio/compare/v0.87.0...v0.88.0) (2026-09-29)


### Features

* **diarization:** Nemotron 3 Diarization as an experimental bench engine ([#648](https://github.com/charoiteai/Charoite_audio/issues/648)) ([17af3db](https://github.com/charoiteai/Charoite_audio/commit/17af3db9c931b2d5a6cfd3a2608c331dbd5e1490))
* **diarization:** the product installs the Nemotron engine environment from a hashed lock ([#474](https://github.com/charoiteai/Charoite_audio/issues/474)) ([#672](https://github.com/charoiteai/Charoite_audio/issues/672)) ([0f4e6de](https://github.com/charoiteai/Charoite_audio/commit/0f4e6de288a337efb1b5cc88cf119716d46220be))
* **graph:** consumers of the graph package ask the storage schema ([#663](https://github.com/charoiteai/Charoite_audio/issues/663)) ([0c41c02](https://github.com/charoiteai/Charoite_audio/commit/0c41c0238ae95091f06413aef3447920529777fa))
* **graph:** the vault schema as a value and a folder-literal guard with debt ([#654](https://github.com/charoiteai/Charoite_audio/issues/654)) ([0d8fec3](https://github.com/charoiteai/Charoite_audio/commit/0d8fec31edf78e764c896d8aba51cebde84ea3e8))
* **llm:** one strict JSON door in llm, the doctor names the diagnosis by an explicit pair ([#656](https://github.com/charoiteai/Charoite_audio/issues/656)) ([843bb01](https://github.com/charoiteai/Charoite_audio/commit/843bb01b00fd58b156f5628c36fe9cb3e9094fc1))
* **mutation:** --jobs N runs the mutation plan of a range as parallel shares under a shared lock ([#667](https://github.com/charoiteai/Charoite_audio/issues/667)) ([e8e7956](https://github.com/charoiteai/Charoite_audio/commit/e8e79566c3d6816534f4de8277883fd3d84e3627))
* **mutation:** the whole plan in four shards, the verdict is the mutator's ([#649](https://github.com/charoiteai/Charoite_audio/issues/649)) ([269c0ea](https://github.com/charoiteai/Charoite_audio/commit/269c0eaf0f50e568ada52064381c14a5b650eb94))
* **rebuild:** Nemotron labels the call voices after the meeting behind a switch with a visible sherpa fallback ([#473](https://github.com/charoiteai/Charoite_audio/issues/473)) ([#669](https://github.com/charoiteai/Charoite_audio/issues/669)) ([c5d0c54](https://github.com/charoiteai/Charoite_audio/commit/c5d0c5460acdd0cdaf2d8c0c456b58d4dcd4bd55))
* **threads:** background threads only through threads.spawn and threads.timer, with name and role ([#658](https://github.com/charoiteai/Charoite_audio/issues/658)) ([1666e5b](https://github.com/charoiteai/Charoite_audio/commit/1666e5ba970a16b800fad73447260a873c8ba5a6))


### Bug Fixes

* **install:** the engine's pip takes nothing of the person's pip setup ([#484](https://github.com/charoiteai/Charoite_audio/issues/484)) ([#675](https://github.com/charoiteai/Charoite_audio/issues/675)) ([4da8ded](https://github.com/charoiteai/Charoite_audio/commit/4da8dede71553c06f6651760a9b62bbfe5d32a96))
* **install:** the network announcement reaches a pipe before the connection ([#481](https://github.com/charoiteai/Charoite_audio/issues/481)) ([#674](https://github.com/charoiteai/Charoite_audio/issues/674)) ([9fc8c1f](https://github.com/charoiteai/Charoite_audio/commit/9fc8c1f367911afa3c31a0f3bdf6025f73e979f3))
* **llm:** a model refusal carries its kind, the daemon's status line reads it ([#665](https://github.com/charoiteai/Charoite_audio/issues/665)) ([fedd875](https://github.com/charoiteai/Charoite_audio/commit/fedd875d29ea4e4071561785e7db17fb7c118c98))
* **mutation:** the mutant copy is a local clone on a range resolved once ([#662](https://github.com/charoiteai/Charoite_audio/issues/662)) ([b0171b2](https://github.com/charoiteai/Charoite_audio/commit/b0171b233ef46831e041fdd292bbdce71f72e9b8))
* **sidecar:** WriteOutcome refusals are class strings, not tuple fields ([#477](https://github.com/charoiteai/Charoite_audio/issues/477)) ([#671](https://github.com/charoiteai/Charoite_audio/issues/671)) ([079937d](https://github.com/charoiteai/Charoite_audio/commit/079937dfb730daed6effb52294d05288a846c46d))
* **tests:** the fit-cache sweeper is read at the lock boundary, where its invariant holds ([#660](https://github.com/charoiteai/Charoite_audio/issues/660)) ([db09f46](https://github.com/charoiteai/Charoite_audio/commit/db09f463243a8095a2c4e9d7c6955b41905d5a58))

## [0.87.0](https://github.com/charoiteai/Charoite_audio/compare/v0.86.2...v0.87.0) (2026-09-27)


### Features

* **gate:** decision gate in shadow mode for instant answers ([#651](https://github.com/charoiteai/Charoite_audio/issues/651)) ([0a10398](https://github.com/charoiteai/Charoite_audio/commit/0a103980db9f2fb9536cc6806f433ad9b10a86b3))


### Bug Fixes

* **embed:** the vector door says when the server truncates the input ([#653](https://github.com/charoiteai/Charoite_audio/issues/653)) ([ef085bf](https://github.com/charoiteai/Charoite_audio/commit/ef085bf4b9d52ec195f5c4b1a0d55f094581e9ff))
* **lint:** broad except is gated by ruff BLE001 and E722, rules in one place ([#643](https://github.com/charoiteai/Charoite_audio/issues/643)) ([32e34ef](https://github.com/charoiteai/Charoite_audio/commit/32e34ef5be26ab088ae5d26f07f08edb34d69fa8))
* **llm:** strict JSON falls back to the prompt when the server lacks a grammar ([#645](https://github.com/charoiteai/Charoite_audio/issues/645)) ([1410cd9](https://github.com/charoiteai/Charoite_audio/commit/1410cd9585be8553b1980ff39b56c1e02c98aa1c))

## [0.86.2](https://github.com/charoiteai/Charoite_audio/compare/v0.86.1...v0.86.2) (2026-09-26)


### Bug Fixes

* **forget:** name the day folders that forget leaves behind ([#635](https://github.com/charoiteai/Charoite_audio/issues/635)) ([c24f251](https://github.com/charoiteai/Charoite_audio/commit/c24f251a1b3f02e9fba70291552b37a1850c317e))
* **guards:** сторожа маски прав и раскладки меряют предмет, а не текст и литерал ([#634](https://github.com/charoiteai/Charoite_audio/issues/634)) ([6e1421f](https://github.com/charoiteai/Charoite_audio/commit/6e1421f8782f231dfa1a4dd591bf4ab5d9af02a9))
* **mcp:** отказ без корня данных — ошибка инструмента, а не строка ответа ([#639](https://github.com/charoiteai/Charoite_audio/issues/639)) ([56bf878](https://github.com/charoiteai/Charoite_audio/commit/56bf8787d01ec347f93cb15422cd3eb5ac60fa52))
* **mutation:** бюджет прогона --budget-s и отчёт после каждого мутанта ([#637](https://github.com/charoiteai/Charoite_audio/issues/637)) ([b98a6f3](https://github.com/charoiteai/Charoite_audio/commit/b98a6f39e8378731620130c9846e6afd43a4b7ab))
* **summary:** отметки в каноне минуток не старят саммари ([#641](https://github.com/charoiteai/Charoite_audio/issues/641)) ([ffd4c1e](https://github.com/charoiteai/Charoite_audio/commit/ffd4c1e62726a9320cf8f24ab8800a8795db4ad0))
* **tests:** «Ollama лежит» маршрутом сторожа, узкие перехваты llm.py ([#636](https://github.com/charoiteai/Charoite_audio/issues/636)) ([ba70741](https://github.com/charoiteai/Charoite_audio/commit/ba707418bada435c3f672ea03e004c7668c0e4cf))


### Performance Improvements

* **archive:** снимать UF_HIDDEN один раз на массовый обход ([#633](https://github.com/charoiteai/Charoite_audio/issues/633)) ([94ccecd](https://github.com/charoiteai/Charoite_audio/commit/94ccecdaccd40c56b1768285653a49c2ab85a6d5))

## [0.86.1](https://github.com/charoiteai/Charoite_audio/compare/v0.86.0...v0.86.1) (2026-09-26)


### Bug Fixes

* **mutation:** оператор «снять not» и исход «строки есть, мутировать нечего» ([#630](https://github.com/charoiteai/Charoite_audio/issues/630)) ([4e75e81](https://github.com/charoiteai/Charoite_audio/commit/4e75e8196bf6798960ac5688cede442e795466c1))
* **tasks:** канон минуток получает паспорт производной, правленый канон раскладка не трогает ([#632](https://github.com/charoiteai/Charoite_audio/issues/632)) ([0b771f4](https://github.com/charoiteai/Charoite_audio/commit/0b771f46926e3db5e885ce42507caa2e51d51e32))

## [0.86.0](https://github.com/charoiteai/Charoite_audio/compare/v0.85.0...v0.86.0) (2026-09-25)


### Features

* **import:** ключ «откуда запись» в сайдкаре стенограммы и дедуп повторов по нему ([#629](https://github.com/charoiteai/Charoite_audio/issues/629)) ([4f9b56e](https://github.com/charoiteai/Charoite_audio/commit/4f9b56ebab3c71b1774ad3a1898eb1fb67c73e32))
* **layout:** раскол core на base и runtime и гейт окружения по слою ([#625](https://github.com/charoiteai/Charoite_audio/issues/625)) ([6c67af9](https://github.com/charoiteai/Charoite_audio/commit/6c67af97d64d8dc40a5c19467de482662d54feae))
* **llm:** повтор минуток не пересчитывает сводки частей длинной встречи ([#623](https://github.com/charoiteai/Charoite_audio/issues/623)) ([77bbb9a](https://github.com/charoiteai/Charoite_audio/commit/77bbb9a7486996ffcbe3a29a583138cf5693c4ed))
* **tasks:** разбор строки поручения, ключ без полей и общая таблица форм ([#621](https://github.com/charoiteai/Charoite_audio/issues/621)) ([ad7f61a](https://github.com/charoiteai/Charoite_audio/commit/ad7f61a5577c488626377d3a52b4dd8ad891ca72))


### Bug Fixes

* **forget:** встреча, от которой осталась только папка архива, находится и забывается ([#622](https://github.com/charoiteai/Charoite_audio/issues/622)) ([ac482f7](https://github.com/charoiteai/Charoite_audio/commit/ac482f754aebdce5978530c71f5abd177e14e896))
* **graph:** nightly copies log no longer says the key is off when nothing is identical ([#627](https://github.com/charoiteai/Charoite_audio/issues/627)) ([e107cb0](https://github.com/charoiteai/Charoite_audio/commit/e107cb0d42a887437ec913f2a83b0cd88e113946)), closes [#362](https://github.com/charoiteai/Charoite_audio/issues/362)
* **mcp:** без корня данных — отказ с рецептом в ответе инструмента, догадки нет ([#628](https://github.com/charoiteai/Charoite_audio/issues/628)) ([b5a5671](https://github.com/charoiteai/Charoite_audio/commit/b5a56715995b24c26f777b000e3fcd398a4c00d9))

## [0.85.0](https://github.com/charoiteai/Charoite_audio/compare/v0.84.1...v0.85.0) (2026-09-24)


### Features

* **memory:** флаг записи во внешнюю память sufler.brain, по умолчанию выключен ([#619](https://github.com/charoiteai/Charoite_audio/issues/619)) ([7fb7571](https://github.com/charoiteai/Charoite_audio/commit/7fb75718ba32dd422a0e36c3f70fc5ed7107f58c))


### Bug Fixes

* **tasks:** переписчики поручений не трогают поставленный статус ([#616](https://github.com/charoiteai/Charoite_audio/issues/616)) ([22b3fe5](https://github.com/charoiteai/Charoite_audio/commit/22b3fe528ce2bcb754bc1e9d12302b202ef7776f))

## [0.84.1](https://github.com/charoiteai/Charoite_audio/compare/v0.84.0...v0.84.1) (2026-09-23)


### Bug Fixes

* **tasks:** одно поручение — один пункт во вкладке «Задачи» ([#614](https://github.com/charoiteai/Charoite_audio/issues/614)) ([be552c4](https://github.com/charoiteai/Charoite_audio/commit/be552c47df1748ab2d82f5d6a9417f90c79370eb))

## [0.84.0](https://github.com/charoiteai/Charoite_audio/compare/v0.83.0...v0.84.0) (2026-09-23)


### Features

* **entry:** девять входов называют корень дверью канона — без корня код 5 и рецепт ([#608](https://github.com/charoiteai/Charoite_audio/issues/608)) ([27913a1](https://github.com/charoiteai/Charoite_audio/commit/27913a1fc6d583847daf834d3aa9964d47cb568d))
* **layout:** вход обязан назвать корень — правило включено на scripts/ ([#607](https://github.com/charoiteai/Charoite_audio/issues/607)) ([36bb471](https://github.com/charoiteai/Charoite_audio/commit/36bb4714f0b6c2ad1bc74b274b58658095f28b36))
* **layout:** закрытая схема полей артефакта и долг по карточкам ([#613](https://github.com/charoiteai/Charoite_audio/issues/613)) ([c693d2d](https://github.com/charoiteai/Charoite_audio/commit/c693d2dde065c8e7d3ac615fecc219afd82df90d))
* **layout:** форму раскладки и грамматику импорта знает по одной функции ([#599](https://github.com/charoiteai/Charoite_audio/issues/599)) ([20efe6c](https://github.com/charoiteai/Charoite_audio/commit/20efe6c23cbc7b4ac4e900fca25df4f0cdf67d8d))
* **paths:** точка входа называет корень явно, а не узаконивает догадку ([#602](https://github.com/charoiteai/Charoite_audio/issues/602)) ([c68f003](https://github.com/charoiteai/Charoite_audio/commit/c68f0035f741d8e768db6cb30be4f9c69eef4504))
* **preflight:** контракты запуска точек входа, preflight как локальная сводка, мутатор в CI ([#605](https://github.com/charoiteai/Charoite_audio/issues/605)) ([486164a](https://github.com/charoiteai/Charoite_audio/commit/486164af6aaf791f760fdb67a7d2da564f031bac))
* **scripts:** семь входов отвечают на --help (пилот исполнителя) ([#606](https://github.com/charoiteai/Charoite_audio/issues/606)) ([7137df7](https://github.com/charoiteai/Charoite_audio/commit/7137df77b330887f15e798c1c65ad246182b2919))


### Bug Fixes

* **graph:** конфликтные копии документов встреч — писать только изменения и не на месте, уборка копий в ночном дедупе ([#611](https://github.com/charoiteai/Charoite_audio/issues/611)) ([dfca6f4](https://github.com/charoiteai/Charoite_audio/commit/dfca6f4b877a19aaa636aba1a13e99d0db9a6575))
* **mutate:** тесты модуля находятся и по загрузке по пути, не только по import ([#609](https://github.com/charoiteai/Charoite_audio/issues/609)) ([d77de58](https://github.com/charoiteai/Charoite_audio/commit/d77de5821a219dbbbecb8955937b04347eb508db))
* **night:** ревизия ядер снова идёт — пачки в двери эмбеддингов и итог по каждому графу ([#610](https://github.com/charoiteai/Charoite_audio/issues/610)) ([5273652](https://github.com/charoiteai/Charoite_audio/commit/5273652efd9210cdcdb4180d6d2d8502ed977574))
* **paths:** корень данных спрашивается на вызове, а не запоминается на импорте ([#601](https://github.com/charoiteai/Charoite_audio/issues/601)) ([16c0013](https://github.com/charoiteai/Charoite_audio/commit/16c00134252afde8d64acc34a048de5155c55ded))
* **paths:** корень кода один на процесс, от места канона ([#612](https://github.com/charoiteai/Charoite_audio/issues/612)) ([cb1060a](https://github.com/charoiteai/Charoite_audio/commit/cb1060a2d9df598a9480f2e8b249d8a8314a3979))

## [0.83.0](https://github.com/charoiteai/Charoite_audio/compare/v0.82.0...v0.83.0) (2026-09-20)


### Features

* **app:** свёртка здоровья систем для иконки и строки меню-бара (№139, №313) ([#592](https://github.com/charoiteai/Charoite_audio/issues/592)) ([8b3311b](https://github.com/charoiteai/Charoite_audio/commit/8b3311b302d7de323f1cc9e8824c49ba94872ead))
* **archive:** саммари — производная с паспортом по канону материалов; единый шов записи производных (№314) ([#593](https://github.com/charoiteai/Charoite_audio/issues/593)) ([85bf212](https://github.com/charoiteai/Charoite_audio/commit/85bf212f358500f62779bc359d33f2a35506cd21))
* **layout:** границы слоёв — машинная раскладка, тест-сторож и карта (№320, фаза 0) ([#594](https://github.com/charoiteai/Charoite_audio/issues/594)) ([6f25fb4](https://github.com/charoiteai/Charoite_audio/commit/6f25fb484bd64358b5a5abc481dcc866deabbf95))
* **phone:** причина остановки записи на телефоне — манифест парой с аудио и след на Mac (№200) ([#591](https://github.com/charoiteai/Charoite_audio/issues/591)) ([247f90c](https://github.com/charoiteai/Charoite_audio/commit/247f90cd64b939a9e64a44bfbb9c63db159181a5))


### Bug Fixes

* **layout:** корень данных выводит один модуль — канон, и это проверяет гейт ([#595](https://github.com/charoiteai/Charoite_audio/issues/595)) ([ba6ee72](https://github.com/charoiteai/Charoite_audio/commit/ba6ee72ca12d35e06079a6e29b47f03772ef9b13))
* **minutes:** оговорка о неполной записи в промпт производных и итог из сайдкара ([#588](https://github.com/charoiteai/Charoite_audio/issues/588)) ([c81e686](https://github.com/charoiteai/Charoite_audio/commit/c81e686fa440b10e56af92deb1455ff0b40f53bd))
* **status:** липкость статуса ставит писатель, слои в приложении по владельцу ([#590](https://github.com/charoiteai/Charoite_audio/issues/590)) ([0c13889](https://github.com/charoiteai/Charoite_audio/commit/0c13889da7014ad128d5a878ae17e9806fe96a16))

## [0.82.0](https://github.com/charoiteai/Charoite_audio/compare/v0.81.3...v0.82.0) (2026-09-19)


### Features

* **audio:** след пропажи канала в документах встречи — событие хаба из одной точки (№234) ([#587](https://github.com/charoiteai/Charoite_audio/issues/587)) ([12e6818](https://github.com/charoiteai/Charoite_audio/commit/12e68189345de6431b561370884cca272ffc958b))
* **memory:** память подсказок без сервера — индекс графа в процессе демона ([#577](https://github.com/charoiteai/Charoite_audio/issues/577)) ([78feef5](https://github.com/charoiteai/Charoite_audio/commit/78feef592fe2dbe7aaff6943e359ae18cb58376c))


### Bug Fixes

* **audio:** конструктор хаба без ввода-вывода и один гвард на проход потребителя (№311) ([#585](https://github.com/charoiteai/Charoite_audio/issues/585)) ([45e530f](https://github.com/charoiteai/Charoite_audio/commit/45e530f))
* **audio:** потеря любого канала — одно событие с одним липким слоем ([#581](https://github.com/charoiteai/Charoite_audio/issues/581)) ([502c7bf](https://github.com/charoiteai/Charoite_audio/commit/502c7bfc831b4d1ab92eed483980bbc92be88795))
* **graph:** мёртвые ссылки снимаются по факту графа, доктор видит не-UTF-8 ([#571](https://github.com/charoiteai/Charoite_audio/issues/571)) ([5b18ee4](https://github.com/charoiteai/Charoite_audio/commit/5b18ee45ce92b9d3d0946f82b43908eb0e238034))
* **graph:** отложенная сущность на повторе получает псевдоним в узле-кандидате ([#574](https://github.com/charoiteai/Charoite_audio/issues/574)) ([6135147](https://github.com/charoiteai/Charoite_audio/commit/6135147bfd10e9b4328c75e4a97ad75c80fcc540))
* **graph:** папка архива не ссылается на заметку, которой в графе нет ([#573](https://github.com/charoiteai/Charoite_audio/issues/573)) ([3d3f018](https://github.com/charoiteai/Charoite_audio/commit/3d3f018edfbd7ef61d1bce3168645f03f7b9f7d3))
* **graph:** параллельное ядро и узел-двойник ссылаются друг на друга ([#575](https://github.com/charoiteai/Charoite_audio/issues/575)) ([ccdb6bb](https://github.com/charoiteai/Charoite_audio/commit/ccdb6bb555c8e6e76acd7dbd7c258248529b34bb))
* **graph:** причина отказа записи — значение, а не текст в чужом модуле ([#572](https://github.com/charoiteai/Charoite_audio/issues/572)) ([d616e30](https://github.com/charoiteai/Charoite_audio/commit/d616e306ce4df29bc8456f5a918e185b07e5739e))
* **graph:** след автосклейки в шапке узла, вето из узла, писатель через гейт обновления ([#576](https://github.com/charoiteai/Charoite_audio/issues/576)) ([0ca6abf](https://github.com/charoiteai/Charoite_audio/commit/0ca6abf8e3f3165eeced4fcd0b5e7f2fb0dd672f))
* **graph:** текст с нечитаемыми символами не уезжает в граф ([#569](https://github.com/charoiteai/Charoite_audio/issues/569)) ([ca6c06f](https://github.com/charoiteai/Charoite_audio/commit/ca6c06fd00a8798f0d9d1e1bb013edcba9df9c45))
* **llm:** аренда модели у клиента — перезапуск сервера щадит живую генерацию (№264) ([#582](https://github.com/charoiteai/Charoite_audio/issues/582)) ([67f4b7c](https://github.com/charoiteai/Charoite_audio/commit/67f4b7c459b8dc7e110fa1c0cd56b3c453fd7393))
* **memory:** ответ не утверждает, что непрочитанное проверено ([#579](https://github.com/charoiteai/Charoite_audio/issues/579)) ([efe1914](https://github.com/charoiteai/Charoite_audio/commit/efe19142ffd52dec5493944eb0b31f7e52db29ba))
* **memory:** роль документа при чтении — досье не голосуют и не берут слот, указатели вне индекса (№296) ([#584](https://github.com/charoiteai/Charoite_audio/issues/584)) ([4b2f327](https://github.com/charoiteai/Charoite_audio/commit/4b2f327149d12db1e723d42ac17ca8a03642c30e))
* **memory:** ссылка ведёт туда, куда написано — ключ связи стал путём ([#580](https://github.com/charoiteai/Charoite_audio/issues/580)) ([c7456c1](https://github.com/charoiteai/Charoite_audio/commit/c7456c101512489ea8fc24153282fbfd63580a33))
* **memory:** ссылка на слитый узел ведёт к канону, а не к заглушке ([#578](https://github.com/charoiteai/Charoite_audio/issues/578)) ([8c7cf1f](https://github.com/charoiteai/Charoite_audio/commit/8c7cf1f40ae2236060ebd7693c4c6217a33954c1))
* **minutes:** паспорт производной — владелец и источник решают свежесть, а не «если файла нет» (№309) ([#586](https://github.com/charoiteai/Charoite_audio/issues/586)) ([7155293](https://github.com/charoiteai/Charoite_audio/commit/71552933c91376c24e3083890ecd430d4cccc1bd))

## [0.81.3](https://github.com/charoiteai/Charoite_audio/compare/v0.81.2...v0.81.3) (2026-09-14)


### Bug Fixes

* **audio:** stop() without hanging on a dead stream, queue drain before finalising, partial sink cleanup ([#557](https://github.com/charoiteai/Charoite_audio/issues/557)) ([4003afa](https://github.com/charoiteai/Charoite_audio/commit/4003afa4bc05e3669fdf388e124b378c9ac5635c))
* **cloud-review:** displaced stub facts, retry gate by review stage, name-fix chain to a fixed point ([#556](https://github.com/charoiteai/Charoite_audio/issues/556)) ([071121e](https://github.com/charoiteai/Charoite_audio/commit/071121ebee6e5d456a6c271794dc7bc68d990c73))
* **graph:** граница ссылки в MOC и слиянии, нечитаемый узел не роняет встречу, ссылка ядра в ядро ([#563](https://github.com/charoiteai/Charoite_audio/issues/563)) ([9481544](https://github.com/charoiteai/Charoite_audio/commit/948154482aa0edf45c761805bd69a4d24cb291d8))
* **import:** source marker survives rename, diary links the graph key, voice notes keep their recording moment ([#559](https://github.com/charoiteai/Charoite_audio/issues/559)) ([f8b941d](https://github.com/charoiteai/Charoite_audio/commit/f8b941d565140b4712330d0f7cccff0397918e29))
* **ios:** доставка ждёт выгрузку iCloud, ошибка кодека и сброс аудиослужбы продолжают встречу новым файлом ([#565](https://github.com/charoiteai/Charoite_audio/issues/565)) ([91ed286](https://github.com/charoiteai/Charoite_audio/commit/91ed2860b4309e98f0a4134d26f7f8543630760a))
* **live:** theses and minutes drafts under the hint arbiter, two-minute stream read timeout, honest thread counters ([#558](https://github.com/charoiteai/Charoite_audio/issues/558)) ([348ed32](https://github.com/charoiteai/Charoite_audio/commit/348ed32625f889f26e6e39303422d4fc56d482ef))
* **llm:** таймаут облака от вызывающего, 404 модели не смерть сервера, минутки MCP через свёртку ([#562](https://github.com/charoiteai/Charoite_audio/issues/562)) ([d1b71d5](https://github.com/charoiteai/Charoite_audio/commit/d1b71d550110dac07afc38da03e6c1f7de041987))
* **mac:** микрофон дожидается кадров до манифеста, повтор ищет снимок своей встречи, статусы сбоев честнее ([#564](https://github.com/charoiteai/Charoite_audio/issues/564)) ([1a01533](https://github.com/charoiteai/Charoite_audio/commit/1a01533755f1cc6cce8684c7c549bc5e41c79efa))
* **nightly:** копия досье перед пересборкой, замок графа на одну запись, отчёты атомарно ([#561](https://github.com/charoiteai/Charoite_audio/issues/561)) ([2acd93d](https://github.com/charoiteai/Charoite_audio/commit/2acd93dacf46fefa92d09907ab3240dac87db998))
* **stt:** offline tools — diarize CLI args, WAV normalisation, seam indexes, sticky echo ([#555](https://github.com/charoiteai/Charoite_audio/issues/555)) ([fc17b9d](https://github.com/charoiteai/Charoite_audio/commit/fc17b9d5c9a1a51ea0a0e416dcc6fbc8e4da00ce))

## [0.81.2](https://github.com/charoiteai/Charoite_audio/compare/v0.81.1...v0.81.2) (2026-09-13)


### Bug Fixes

* **ios:** после звонка ждать микрофон до минуты и продолжать встречу новым файлом ([#530](https://github.com/charoiteai/Charoite_audio/issues/530)) ([5efabf6](https://github.com/charoiteai/Charoite_audio/commit/5efabf6dc29cd1a2ba8c3225e34c34900f72456b))

## [0.81.1](https://github.com/charoiteai/Charoite_audio/compare/v0.81.0...v0.81.1) (2026-09-13)


### Bug Fixes

* **cloud-review:** keep displaced node bodies and skip a second pass when a neighbour delivered ([#550](https://github.com/charoiteai/Charoite_audio/issues/550)) ([042707f](https://github.com/charoiteai/Charoite_audio/commit/042707f7c017372133a354409113b71f52e875ef))
* **rebuild:** trust guards for model names, capped yield to live, minutes names by their own numbering ([#551](https://github.com/charoiteai/Charoite_audio/issues/551)) ([9b28ec9](https://github.com/charoiteai/Charoite_audio/commit/9b28ec9c53b30a6af31176d3b5c4078c51eef2ff))
* **review:** one section predicate for the minutes, assignee case in the bridge dedup, expect gate on minutes writes ([#553](https://github.com/charoiteai/Charoite_audio/issues/553)) ([eb7e23a](https://github.com/charoiteai/Charoite_audio/commit/eb7e23af8a67037e5c674a66845678d683d3ddad))

## [0.81.0](https://github.com/charoiteai/Charoite_audio/compare/v0.80.0...v0.81.0) (2026-09-12)


### Features

* **review:** исправления имён меток по ревизии — перештамповка стенограммы и участников минуток ([#548](https://github.com/charoiteai/Charoite_audio/issues/548)) ([cfef20e](https://github.com/charoiteai/Charoite_audio/commit/cfef20ee2f4a6a50bd81a3d5cc830f2b96cf6381))

## [0.80.0](https://github.com/charoiteai/Charoite_audio/compare/v0.79.0...v0.80.0) (2026-09-12)


### Features

* **review:** ревизия снимает ложные поручения и решения, память встречи переотправляется после неё ([#545](https://github.com/charoiteai/Charoite_audio/issues/545)) ([c0f0cc6](https://github.com/charoiteai/Charoite_audio/commit/c0f0cc6d7290bdc868b31b303d7efbc52f49fc66))


### Bug Fixes

* **review:** один повтор облачной ревизии после сбоя запуска и этап ревизии в статусе встречи ([#546](https://github.com/charoiteai/Charoite_audio/issues/546)) ([ea18aa5](https://github.com/charoiteai/Charoite_audio/commit/ea18aa56e1631a228d6ac1f5afa8da0143a02f23))

## [0.79.0](https://github.com/charoiteai/Charoite_audio/compare/v0.78.0...v0.79.0) (2026-09-12)


### Features

* **graph:** узел сущности не заводится для мусора, опечатки существующего имени и неоднозначности ([#544](https://github.com/charoiteai/Charoite_audio/issues/544)) ([5781fb9](https://github.com/charoiteai/Charoite_audio/commit/5781fb9251a451c5585b52384686c1ecc0c37dc4))
* **graph:** хроника вытеснений у человека и системы держит десять строк, старшие уходят в архив узла ([#542](https://github.com/charoiteai/Charoite_audio/issues/542)) ([3fcd19b](https://github.com/charoiteai/Charoite_audio/commit/3fcd19b376e839701697f626fc849fc73d2400d9))


### Bug Fixes

* **audio:** предупреждение о записи без собеседников и при смерти канала посреди встречи ([#541](https://github.com/charoiteai/Charoite_audio/issues/541)) ([7c19922](https://github.com/charoiteai/Charoite_audio/commit/7c19922244a3cb7d4e5fce13879da7daa2128888))

## [0.78.0](https://github.com/charoiteai/Charoite_audio/compare/v0.77.1...v0.78.0) (2026-09-12)


### Features

* **graph:** описание человека и системы — факт с датой, прежнее уходит в хронику узла ([#539](https://github.com/charoiteai/Charoite_audio/issues/539)) ([8642a31](https://github.com/charoiteai/Charoite_audio/commit/8642a31d9b2e5a9d22a8838b66ec02b40a8ad27a))
* **minutes:** владелец поручения — одним написанием при записи минуток и моста ревизии ([#536](https://github.com/charoiteai/Charoite_audio/issues/536)) ([7b88162](https://github.com/charoiteai/Charoite_audio/commit/7b88162))


### Bug Fixes

* **app:** предупреждение о записи без собеседников держится на экране до конца встречи ([#538](https://github.com/charoiteai/Charoite_audio/issues/538)) ([4e77c02](https://github.com/charoiteai/Charoite_audio/commit/4e77c02bda123232c8eef265fb341258e7722b4e))
* **audio:** предупреждение о записи без собеседников и при отказе канала на старте ([#537](https://github.com/charoiteai/Charoite_audio/issues/537)) ([d24fef8](https://github.com/charoiteai/Charoite_audio/commit/d24fef81da80e72cd58248751fc57991ca4f437d))


### Reverts

* **ios:** app-ios обратно к состоянию 0.77.1 — код PR [#530](https://github.com/charoiteai/Charoite_audio/issues/530) вошёл в main squash'ем [#533](https://github.com/charoiteai/Charoite_audio/issues/533) ([#534](https://github.com/charoiteai/Charoite_audio/issues/534)) ([e8804a6](https://github.com/charoiteai/Charoite_audio/commit/e8804a6ff03169884129f979afe5746728f814dd))

## [0.77.1](https://github.com/charoiteai/Charoite_audio/compare/v0.77.0...v0.77.1) (2026-09-11)


### Bug Fixes

* **audio:** предупреждение о записи без собеседников доходит до интерфейса ([#531](https://github.com/charoiteai/Charoite_audio/issues/531)) ([61b25c2](https://github.com/charoiteai/Charoite_audio/commit/61b25c2fa19c57798ff351bb110d0146707de815))

## [0.77.0](https://github.com/charoiteai/Charoite_audio/compare/v0.76.0...v0.77.0) (2026-09-08)


### Features

* **cloud:** усилие для всех headless-вызовов claude -p ([#528](https://github.com/charoiteai/Charoite_audio/issues/528)) ([048e93b](https://github.com/charoiteai/Charoite_audio/commit/048e93b932414729a22b061be329e00c2c82b1d9))

## [0.76.0](https://github.com/charoiteai/Charoite_audio/compare/v0.75.0...v0.76.0) (2026-09-08)


### Features

* **cloud:** усилие разбора cloud_effort и потолок ревизии 45 мин ([#526](https://github.com/charoiteai/Charoite_audio/issues/526)) ([cee6771](https://github.com/charoiteai/Charoite_audio/commit/cee6771ea7948f235ef607882f8bf35d724898a9))


### Bug Fixes

* **tests:** тесты не дотягиваются до графов iCloud — graph_dir из env закрывает обход iCloud ([#525](https://github.com/charoiteai/Charoite_audio/issues/525)) ([4d6e8ba](https://github.com/charoiteai/Charoite_audio/commit/4d6e8bae71b5bbdbe755c4d73a2d9164747b14eb))

## [0.75.0](https://github.com/charoiteai/Charoite_audio/compare/v0.74.1...v0.75.0) (2026-09-07)


### Features

* **import:** мост из Диктофона — записи Voice Memos с Mac в папку импорта ([#522](https://github.com/charoiteai/Charoite_audio/issues/522)) ([cee68f9](https://github.com/charoiteai/Charoite_audio/commit/cee68f92b7979728f764b3c6016f4929f899ebb4))

## [0.74.1](https://github.com/charoiteai/Charoite_audio/compare/v0.74.0...v0.74.1) (2026-09-07)


### Bug Fixes

* **graph:** резолвер ссылок с псевдонимами, актив/архив в doctor, порядок слов в каноне, гейт ссылок облачной ревизии ([#520](https://github.com/charoiteai/Charoite_audio/issues/520)) ([f7364f2](https://github.com/charoiteai/Charoite_audio/commit/f7364f236f7be87850066065629f7c35e96efdea))

## [0.74.0](https://github.com/charoiteai/Charoite_audio/compare/v0.73.0...v0.74.0) (2026-09-06)


### Features

* **review:** мост L4 в минутки — восстановленные ревизией поручения чекбоксами ([#518](https://github.com/charoiteai/Charoite_audio/issues/518)) ([6942e66](https://github.com/charoiteai/Charoite_audio/commit/6942e6689f6cddac6f1b55a9e2fa16b1be9e6ec4))


### Bug Fixes

* **app:** диктовка читает фокус в фоне на старте и при доставке ([#517](https://github.com/charoiteai/Charoite_audio/issues/517)) ([7f5bf40](https://github.com/charoiteai/Charoite_audio/commit/7f5bf4084632cb0b781cb4de75ce4c8d4dfb4ab3))

## [0.73.0](https://github.com/charoiteai/Charoite_audio/compare/v0.72.3...v0.73.0) (2026-09-06)


### Features

* **import:** дата встречи из самой записи, а не из mtime файла ([#515](https://github.com/charoiteai/Charoite_audio/issues/515)) ([9f1ffcb](https://github.com/charoiteai/Charoite_audio/commit/9f1ffcba07ef7730ca0c30c84114f3dc1fea9a2a))

## [0.72.3](https://github.com/charoiteai/Charoite_audio/compare/v0.72.2...v0.72.3) (2026-09-06)


### Bug Fixes

* **graph:** голос из бытового фона записи не становится участником встречи ([#512](https://github.com/charoiteai/Charoite_audio/issues/512)) ([44a8eeb](https://github.com/charoiteai/Charoite_audio/commit/44a8eebaff8d797a872abc4c54a5bf89d51e3ca6))

## [0.72.2](https://github.com/charoiteai/Charoite_audio/compare/v0.72.1...v0.72.2) (2026-09-06)


### Bug Fixes

* **minutes:** поручение только участнику встречи ([#510](https://github.com/charoiteai/Charoite_audio/issues/510)) ([42644c7](https://github.com/charoiteai/Charoite_audio/commit/42644c775bf72d8779b768af6bb649fc87315c24))

## [0.72.1](https://github.com/charoiteai/Charoite_audio/compare/v0.72.0...v0.72.1) (2026-09-06)


### Bug Fixes

* **graph:** звательный падеж не плодит второй узел человека ([#508](https://github.com/charoiteai/Charoite_audio/issues/508)) ([32e1919](https://github.com/charoiteai/Charoite_audio/commit/32e19194cdb6fdd86707130d5727973642111a60))

## [0.72.0](https://github.com/charoiteai/Charoite_audio/compare/v0.71.0...v0.72.0) (2026-09-05)


### Features

* **daemon:** ретеншн копий импорта из демона при старте и на каждом старте встречи ([#506](https://github.com/charoiteai/Charoite_audio/issues/506)) ([947681b](https://github.com/charoiteai/Charoite_audio/commit/947681b8bf22083a21c74689d1cc88f03acd3727))


### Bug Fixes

* **diary:** текстовый режим не прогревает STT в фоне — SIGABRT на выходе красил CI ([#504](https://github.com/charoiteai/Charoite_audio/issues/504)) ([97ea9bf](https://github.com/charoiteai/Charoite_audio/commit/97ea9bf688a8e98e94f1719009c727399f65f27a))

## [0.71.0](https://github.com/charoiteai/Charoite_audio/compare/v0.70.0...v0.71.0) (2026-09-05)


### Features

* **app:** номер версии на виду — подвал сайдбара Mac и настройки записи iPhone ([#500](https://github.com/charoiteai/Charoite_audio/issues/500)) ([f332d66](https://github.com/charoiteai/Charoite_audio/commit/f332d6626b8732e2ed624de9bd068873ce0fff28))


### Bug Fixes

* **audit:** правки по аудиту зоны 03–05.09 — зонд CLI облака, забывание встречи с копией импорта и посекундными файлами, ретеншн после переименования ([#499](https://github.com/charoiteai/Charoite_audio/issues/499)) ([08e5683](https://github.com/charoiteai/Charoite_audio/commit/08e568381778922cbb7d660f6c8b11d85df9708b))
* **import:** импортированная встреча получает статус для списка встреч ([#502](https://github.com/charoiteai/Charoite_audio/issues/502)) ([0a877e6](https://github.com/charoiteai/Charoite_audio/commit/0a877e6b77d1d331adaedbebb010ab60f33165fe))

## [0.70.0](https://github.com/charoiteai/Charoite_audio/compare/v0.69.4...v0.70.0) (2026-09-05)


### Features

* **import:** вкладка «Внешняя запись» — очередь, метки сбоя и ретеншн копий (№166) ([#496](https://github.com/charoiteai/Charoite_audio/issues/496)) ([2592460](https://github.com/charoiteai/Charoite_audio/commit/2592460d410a1a90a89b1c5e9b3aeef56af230a8))
* **ios:** слушать и записывать сразу — автостарт, взвод на занятом микрофоне, интент «Начать запись» (№167) ([#497](https://github.com/charoiteai/Charoite_audio/issues/497)) ([7b83ed2](https://github.com/charoiteai/Charoite_audio/commit/7b83ed2d08f323d966e3a342a46539b2cf8af4af))

## [0.69.4](https://github.com/charoiteai/Charoite_audio/compare/v0.69.3...v0.69.4) (2026-09-05)


### Bug Fixes

* **rename:** never rename a transcript under a foreign sidecar ([#494](https://github.com/charoiteai/Charoite_audio/issues/494)) ([60dd9e1](https://github.com/charoiteai/Charoite_audio/commit/60dd9e167ead5668215d43d1c299a84a4123eb9c))

## [0.69.3](https://github.com/charoiteai/Charoite_audio/compare/v0.69.2...v0.69.3) (2026-09-05)


### Bug Fixes

* **rebuild:** resolve recordings of a retitled meeting by the exact stamp ([#492](https://github.com/charoiteai/Charoite_audio/issues/492)) ([5a5ed2c](https://github.com/charoiteai/Charoite_audio/commit/5a5ed2cfd93fb4326ae3cdf4b228dad3de5de411))

## [0.69.2](https://github.com/charoiteai/Charoite_audio/compare/v0.69.1...v0.69.2) (2026-09-04)


### Bug Fixes

* **dictation:** paste only into the app where the hotkey was pressed ([#488](https://github.com/charoiteai/Charoite_audio/issues/488)) ([6c36ee0](https://github.com/charoiteai/Charoite_audio/commit/6c36ee0f0b6e8c6847ffe81c175ac9f618151bd6))

## [0.69.1](https://github.com/charoiteai/Charoite_audio/compare/v0.69.0...v0.69.1) (2026-09-04)


### Bug Fixes

* **rebuild:** a hand-edited transcript is not re-recognized — minutes follow the edited text ([#489](https://github.com/charoiteai/Charoite_audio/issues/489)) ([7087877](https://github.com/charoiteai/Charoite_audio/commit/708787713ec3357f92433dd545b6d65b44d4c879))

## [0.69.0](https://github.com/charoiteai/Charoite_audio/compare/v0.68.0...v0.69.0) (2026-09-03)


### Features

* **dictation:** live draft from the system engine while you speak ([#486](https://github.com/charoiteai/Charoite_audio/issues/486)) ([b1528fb](https://github.com/charoiteai/Charoite_audio/commit/b1528fb000611eb91726761a645fbecca06e2e56))

## [0.68.0](https://github.com/charoiteai/Charoite_audio/compare/v0.67.0...v0.68.0) (2026-09-02)


### Features

* **rebuild:** regenerate untouched minutes from the final transcript ([#483](https://github.com/charoiteai/Charoite_audio/issues/483)) ([46792c1](https://github.com/charoiteai/Charoite_audio/commit/46792c1de7d96c0964be80c3ecd78d38c39fd0c3))


### Bug Fixes

* **app:** "Rebuild result" reports what happened instead of "started" ([#484](https://github.com/charoiteai/Charoite_audio/issues/484)) ([6868cd0](https://github.com/charoiteai/Charoite_audio/commit/6868cd0ca9fb07870d5e1a5258611cc767b0a54e))
* **tasks:** synthetic names in policy comments and tests ([#481](https://github.com/charoiteai/Charoite_audio/issues/481)) ([f0f9308](https://github.com/charoiteai/Charoite_audio/commit/f0f9308ea99e46ee48c04d1673eac273129635d7))

## [0.67.0](https://github.com/charoiteai/Charoite_audio/compare/v0.66.1...v0.67.0) (2026-09-01)


### Features

* **tasks:** overdue-past-a-week tasks fold into Stale too ([#479](https://github.com/charoiteai/Charoite_audio/issues/479)) ([2927931](https://github.com/charoiteai/Charoite_audio/commit/292793117fcb58ded8f4227071dd14596f1984e4))

## [0.66.1](https://github.com/charoiteai/Charoite_audio/compare/v0.66.0...v0.66.1) (2026-09-01)


### Bug Fixes

* **app:** sidebar hit-test was two rows off — clicks landed on the wrong section ([#477](https://github.com/charoiteai/Charoite_audio/issues/477)) ([eb742f5](https://github.com/charoiteai/Charoite_audio/commit/eb742f5a0b9c201761197612a7dc5351fa534e2d))

## [0.66.0](https://github.com/charoiteai/Charoite_audio/compare/v0.65.1...v0.66.0) (2026-09-01)


### Features

* **tasks:** Mine section always first, stale open items fold away ([#475](https://github.com/charoiteai/Charoite_audio/issues/475)) ([7d04347](https://github.com/charoiteai/Charoite_audio/commit/7d043473d7d0b80254d4c2e17c5ed80d38a88014))

## [0.65.1](https://github.com/charoiteai/Charoite_audio/compare/v0.65.0...v0.65.1) (2026-09-01)


### Bug Fixes

* **app:** batch transcript and hint-stream publishes — buttons drown no more ([#473](https://github.com/charoiteai/Charoite_audio/issues/473)) ([41bf940](https://github.com/charoiteai/Charoite_audio/commit/41bf9406ecc520a3ba6108918e6710d1cb9939ec))

## [0.65.0](https://github.com/charoiteai/Charoite_audio/compare/v0.64.2...v0.65.0) (2026-09-01)


### Features

* **app:** auto-hint card lives 3 minutes instead of dying with the next thread update ([#472](https://github.com/charoiteai/Charoite_audio/issues/472)) ([b9c835f](https://github.com/charoiteai/Charoite_audio/commit/b9c835f675d716679d521a59cfcb8a31bf7d5f07))
* **autostop:** farewells end the meeting — one cuts silence to a minute, two stop at once ([#471](https://github.com/charoiteai/Charoite_audio/issues/471)) ([6f929e2](https://github.com/charoiteai/Charoite_audio/commit/6f929e21a82c17a273de5af9959c6958e909697f))
* **lexicon:** graph aliases canonize surnames and abbreviations at rebuild ([#469](https://github.com/charoiteai/Charoite_audio/issues/469)) ([4f6d584](https://github.com/charoiteai/Charoite_audio/commit/4f6d584e427f6347107fe699f89c748bdd70ce9c))

## [0.64.2](https://github.com/charoiteai/Charoite_audio/compare/v0.64.1...v0.64.2) (2026-08-31)


### Bug Fixes

* **live:** short real questions, explicit question for instant answers, retire the dead cloud lane ([#466](https://github.com/charoiteai/Charoite_audio/issues/466)) ([394188e](https://github.com/charoiteai/Charoite_audio/commit/394188ee9bd78512b2ac569ff2ec01e4a51fde7d))
* **minutes:** Tasks pane sees the live draft; bare heading closes the section ([#462](https://github.com/charoiteai/Charoite_audio/issues/462)) ([34b31c2](https://github.com/charoiteai/Charoite_audio/commit/34b31c295d466329e4bf25ae9d0379c489727c44))
* **minutes:** the third write path, restamp after rebuild, and a loud BlackHole fallback ([#464](https://github.com/charoiteai/Charoite_audio/issues/464)) ([1412564](https://github.com/charoiteai/Charoite_audio/commit/1412564793c66c001ae049b6988d4817f3883c94))
* **pipeline:** owner label never inherits a name; shared write gate; critical menu-bar icon ([#465](https://github.com/charoiteai/Charoite_audio/issues/465)) ([243fd55](https://github.com/charoiteai/Charoite_audio/commit/243fd5563e023486f1d6a5033cc391aebaf82cf2))

## [0.64.1](https://github.com/charoiteai/Charoite_audio/compare/v0.64.0...v0.64.1) (2026-08-31)


### Bug Fixes

* **live:** dialogue markup under the hint lock, dropped stream frames reported, minutes draft and final share a lock ([#457](https://github.com/charoiteai/Charoite_audio/issues/457)) ([239c579](https://github.com/charoiteai/Charoite_audio/commit/239c579efc71ad6dea1c8a0dc6d8331ff7341fb6))
* **pipeline:** _live rescue no longer shadows the minute-stamped final ([#460](https://github.com/charoiteai/Charoite_audio/issues/460)) ([e130af8](https://github.com/charoiteai/Charoite_audio/commit/e130af82ae5c4973d4d93bf5ad30fc7b61f21a5f))
* **pipeline:** status keyed by the meeting, atomic writes, a copy before every rebuild, sleep is not a failed night ([#456](https://github.com/charoiteai/Charoite_audio/issues/456)) ([d59ccb5](https://github.com/charoiteai/Charoite_audio/commit/d59ccb58b8d8c80228b9bf07229ee7ccd3241946))

## [0.64.0](https://github.com/charoiteai/Charoite_audio/compare/v0.63.0...v0.64.0) (2026-08-29)


### Features

* **cloud:** the cloud edits a copy, so authorship is known by construction ([#447](https://github.com/charoiteai/Charoite_audio/issues/447)) ([d633221](https://github.com/charoiteai/Charoite_audio/commit/d633221d5e8480a87b2d75018bf5445a51394c99))
* **graph:** find_canonical reads node aliases; chronicle keeps the superseded status ([#451](https://github.com/charoiteai/Charoite_audio/issues/451)) ([97a7b41](https://github.com/charoiteai/Charoite_audio/commit/97a7b413f871206829b697683b3e87d5c8e55ac8))
* **graph:** migrate accumulated speaker-placeholder nodes into plain text ([#454](https://github.com/charoiteai/Charoite_audio/issues/454)) ([dcebf3c](https://github.com/charoiteai/Charoite_audio/commit/dcebf3c0f3c701d171436fd28685c15a8004abb4))
* **graph:** speaker labels are not people, and the night measures graph health ([#448](https://github.com/charoiteai/Charoite_audio/issues/448)) ([fb05e15](https://github.com/charoiteai/Charoite_audio/commit/fb05e15d12e1846db81fe7c044094b1d85d963d0))
* **updates:** release day stops being waiting day ([#445](https://github.com/charoiteai/Charoite_audio/issues/445)) ([bdb6d3c](https://github.com/charoiteai/Charoite_audio/commit/bdb6d3c07119fdda1226081b23f21b23f4a337f1))


### Bug Fixes

* audit tails of 20.08 re-checked against main — eleven open items closed ([#455](https://github.com/charoiteai/Charoite_audio/issues/455)) ([f3eb98e](https://github.com/charoiteai/Charoite_audio/commit/f3eb98ebd3df93ecc70ec7d045cdf5a9b3dc4b0f))
* **graph:** doctor rejects absolute, ../ and hidden link targets before resolving ([#450](https://github.com/charoiteai/Charoite_audio/issues/450)) ([2b12790](https://github.com/charoiteai/Charoite_audio/commit/2b12790c561a33c008367673c5cb17afbdf9da09))
* **graph:** the doctor tells a node named «Linux 1.8» from an attachment ([#449](https://github.com/charoiteai/Charoite_audio/issues/449)) ([ef82d90](https://github.com/charoiteai/Charoite_audio/commit/ef82d90b4266d7478034ba9778cad9155dceb895))
* **setup:** the readiness probe runs python isolated from the data folder ([#444](https://github.com/charoiteai/Charoite_audio/issues/444)) ([4c90a22](https://github.com/charoiteai/Charoite_audio/commit/4c90a22f7751a3c1ac4411807d20e39c88ebca0d))
* **transcript:** physical chunk numbers, head from the layout, seam chain survives a swallowed chunk ([#453](https://github.com/charoiteai/Charoite_audio/issues/453)) ([10a9b5f](https://github.com/charoiteai/Charoite_audio/commit/10a9b5f144159053185f69992f4249a2d3982b0a))
* **transcript:** seam dedup survives a label change on the same channel ([#452](https://github.com/charoiteai/Charoite_audio/issues/452)) ([acf3ede](https://github.com/charoiteai/Charoite_audio/commit/acf3ede1c9bf6b8271d1b31dba0e613e31aa9ff6))

## [0.63.0](https://github.com/charoiteai/Charoite_audio/compare/v0.62.0...v0.63.0) (2026-08-28)


### Features

* **telemetry:** the lag line counts model calls, not just seconds ([#442](https://github.com/charoiteai/Charoite_audio/issues/442)) ([de7bee2](https://github.com/charoiteai/Charoite_audio/commit/de7bee26bddefbbde95579c77faf568e4891bcd6))


### Bug Fixes

* **graph:** a node is never lost mid-write ([#441](https://github.com/charoiteai/Charoite_audio/issues/441)) ([21f5a44](https://github.com/charoiteai/Charoite_audio/commit/21f5a443eff019db7b3d08eeed46c5fdf07bef9b))

## [0.62.0](https://github.com/charoiteai/Charoite_audio/compare/v0.61.2...v0.62.0) (2026-08-27)


### Features

* **llm:** cloud chat engine — the laptop stops holding a large model ([#436](https://github.com/charoiteai/Charoite_audio/issues/436)) ([41de4c8](https://github.com/charoiteai/Charoite_audio/commit/41de4c829d75d1ab819de5952137701c3daddd83))
* **telemetry:** логи отвечают, почему отстаёт STT и почему молчат подсказки ([#440](https://github.com/charoiteai/Charoite_audio/issues/440)) ([74afcf0](https://github.com/charoiteai/Charoite_audio/commit/74afcf024de35263389f162a240091d54a0eec29))


### Bug Fixes

* **cloud-chat:** translate the zh config block and stop passing a cloud model name to the local engine ([#437](https://github.com/charoiteai/Charoite_audio/issues/437)) ([9e728e4](https://github.com/charoiteai/Charoite_audio/commit/9e728e4f885d743da3ca10759ea792286bef47d2))
* **cloud:** a CLI failure is never an answer, and every graph writer takes the lock ([#434](https://github.com/charoiteai/Charoite_audio/issues/434)) ([29d2427](https://github.com/charoiteai/Charoite_audio/commit/29d2427f7422dea8c52191fa4c7eee93735681d6))
* **cloud:** a rollback no longer swallows the neighbouring meeting's work ([#439](https://github.com/charoiteai/Charoite_audio/issues/439)) ([08cea8e](https://github.com/charoiteai/Charoite_audio/commit/08cea8e9aaf6ae1e4b5794d23a636b39ee98afd4))
* **graph:** a fact's provenance comes from the transcript, never from the model ([#438](https://github.com/charoiteai/Charoite_audio/issues/438)) ([09dff41](https://github.com/charoiteai/Charoite_audio/commit/09dff411f098a086293cf6799cb3ea3d6f1e22f3))
* **nightly:** the night ends at night, yields to a meeting, and never lies "ok" ([#435](https://github.com/charoiteai/Charoite_audio/issues/435)) ([d4505a5](https://github.com/charoiteai/Charoite_audio/commit/d4505a5c98d732c9edee8f43bb8b221ffade3951))
* **runtime:** keep live pipeline failures visible ([#431](https://github.com/charoiteai/Charoite_audio/issues/431)) ([2cda290](https://github.com/charoiteai/Charoite_audio/commit/2cda290f55565e38f5906b1dd6804fc6a06b5d15))
* **sufler:** deep pass must not starve live hints — quiet profile only ([#430](https://github.com/charoiteai/Charoite_audio/issues/430)) ([2d0c387](https://github.com/charoiteai/Charoite_audio/commit/2d0c3870b7a5c3ead26fa3ebf0c9fe06f6b20b2a))


### Performance Improvements

* **app:** recording clock repaints itself, not every subscriber ([#433](https://github.com/charoiteai/Charoite_audio/issues/433)) ([bd72d41](https://github.com/charoiteai/Charoite_audio/commit/bd72d41700eb37699da7457a4f4ed8205a890ac4))

## [0.61.2](https://github.com/charoiteai/Charoite_audio/compare/v0.61.1...v0.61.2) (2026-08-25)


### Bug Fixes

* **devlog:** post dates were in the future — Jekyll silently drops future posts ([#424](https://github.com/charoiteai/Charoite_audio/issues/424)) ([87697a7](https://github.com/charoiteai/Charoite_audio/commit/87697a73726399d54bb105030a016c68df577d32))

## [0.61.1](https://github.com/charoiteai/Charoite_audio/compare/v0.61.0...v0.61.1) (2026-08-25)


### Miscellaneous Chores

* **release:** cut 0.61.1 with the day's overhaul batches ([#416](https://github.com/charoiteai/Charoite_audio/issues/416)) ([373bd44](https://github.com/charoiteai/Charoite_audio/commit/373bd44c7f9f64402e78d6af8d9b050b40bd6ba5))

## [0.61.0](https://github.com/charoiteai/Charoite_audio/compare/v0.60.0...v0.61.0) (2026-08-24)


### Features

* **sufler:** owner echo by text — speakers no longer eat the signature ([#401](https://github.com/charoiteai/Charoite_audio/issues/401)) ([12843c4](https://github.com/charoiteai/Charoite_audio/commit/12843c48cc89f65cae685d5026481781a2e73356))
* **tests:** mutator coordinates with the live loop and the night ([#399](https://github.com/charoiteai/Charoite_audio/issues/399)) ([abcd220](https://github.com/charoiteai/Charoite_audio/commit/abcd220eddd917c455861b34ccf6678fcf919230))

## [0.60.0](https://github.com/charoiteai/Charoite_audio/compare/v0.59.0...v0.60.0) (2026-08-24)


### Features

* **app:** memory screen — source chips, provenance line, inventory column ([#396](https://github.com/charoiteai/Charoite_audio/issues/396)) ([580083f](https://github.com/charoiteai/Charoite_audio/commit/580083f4a78e9bff8747a5a3f03d1b30fe7e65ff))
* **sufler:** hint layer observability + self-healing guard ([#398](https://github.com/charoiteai/Charoite_audio/issues/398)) ([745c6d0](https://github.com/charoiteai/Charoite_audio/commit/745c6d0bbb94f05f352016bac308a35dd466cef4))

## [0.59.0](https://github.com/charoiteai/Charoite_audio/compare/v0.58.4...v0.59.0) (2026-08-24)


### Features

* **design:** библиотека встреч — лента карточек по дням, мини-сегмент глубин, ошибка словами (№55, экран 3) ([#391](https://github.com/charoiteai/Charoite_audio/issues/391)) ([3babea0](https://github.com/charoiteai/Charoite_audio/commit/3babea024ea7c1447b40188bfb319081774a034f))
* **sufler:** панель без лишних слов — ⚡ без строки вопроса, тезисы убраны из панели, «Конспект» вместо второй «Подсказки» ([#394](https://github.com/charoiteai/Charoite_audio/issues/394)) ([1ac6b29](https://github.com/charoiteai/Charoite_audio/commit/1ac6b29ddcd4e9ed7c82749a8e9c44ff1b81cc6e))


### Bug Fixes

* **sufler:** подсказчик не умирает молча — весь шаг авто-цикла под try, замок с потолком ожидания ([#393](https://github.com/charoiteai/Charoite_audio/issues/393)) ([40c942d](https://github.com/charoiteai/Charoite_audio/commit/40c942d5a68adb853bc3a7ed6c9d04ba5410c666))

## [0.58.4](https://github.com/charoiteai/Charoite_audio/compare/v0.58.3...v0.58.4) (2026-08-23)


### Bug Fixes

* **graph:** две встречи одной минуты порознь; brain забывает и переименовывает по ключу (№39, №41) ([#388](https://github.com/charoiteai/Charoite_audio/issues/388)) ([5e2d246](https://github.com/charoiteai/Charoite_audio/commit/5e2d24691f4c671c8f9c0b6161e03de929cc3c31))

## [0.58.3](https://github.com/charoiteai/Charoite_audio/compare/v0.58.2...v0.58.3) (2026-08-23)


### Bug Fixes

* **app:** иконка macOS без серой плитки на Tahoe — Icon Composer + Assets.car ([#386](https://github.com/charoiteai/Charoite_audio/issues/386)) ([ca295bb](https://github.com/charoiteai/Charoite_audio/commit/ca295bbaeabd80f5eb61c701e64a6b7ff462672d))
* **paths:** единая точка «где граф» — относительный graph_dir от папки данных (№36) ([#385](https://github.com/charoiteai/Charoite_audio/issues/385)) ([87d8d6b](https://github.com/charoiteai/Charoite_audio/commit/87d8d6bd1422291a81bfe04fc3baf89a9171ac47))

## [0.58.2](https://github.com/charoiteai/Charoite_audio/compare/v0.58.1...v0.58.2) (2026-08-23)


### Bug Fixes

* **app:** захват ScreenCaptureKit пересоздаётся после didStopWithError ([#383](https://github.com/charoiteai/Charoite_audio/issues/383)) ([4145896](https://github.com/charoiteai/Charoite_audio/commit/4145896871bcd068fe43c24e5ce43722a6678311))

## [0.58.1](https://github.com/charoiteai/Charoite_audio/compare/v0.58.0...v0.58.1) (2026-08-22)


### Bug Fixes

* **cloud:** гейты режима правки графа — удаление, переписывание, скрытые пути, откат, замок, карантин ([#381](https://github.com/charoiteai/Charoite_audio/issues/381)) ([9b8220c](https://github.com/charoiteai/Charoite_audio/commit/9b8220c8bcf9d99d64298e7581b4be72206ce1c2))
* **cloud:** прокси для headless claude — одна точка, запас-не-перекрытие, и у разбора встречи тоже ([#379](https://github.com/charoiteai/Charoite_audio/issues/379)) ([85910ca](https://github.com/charoiteai/Charoite_audio/commit/85910ca62445ec2f0a18670e5cdc1773f1bbf8e5))
* **nightly:** ревизия досье — проверка ответа до записи, код возврата, отчёт в обоих режимах, бэкап с временем ([#382](https://github.com/charoiteai/Charoite_audio/issues/382)) ([37393a9](https://github.com/charoiteai/Charoite_audio/commit/37393a9cec8b3408fd97497aa72c2137eb0d6ed8))
* **nightly:** ревизия ядер — свежесть и курсор вместо алфавита, бюджет по целым ядрам ([#380](https://github.com/charoiteai/Charoite_audio/issues/380)) ([9388ab0](https://github.com/charoiteai/Charoite_audio/commit/9388ab077f02d8fecb689ed346c4e83ee54d1f94))
* **privacy:** хвосты аудита 16.08 — симлинки импорта, покой WAV по размеру, потолок логов, чат 0600 ([#377](https://github.com/charoiteai/Charoite_audio/issues/377)) ([8b26643](https://github.com/charoiteai/Charoite_audio/commit/8b266436daff05466960222b1a1981fd2f73652f))
* **release:** гейт подписи — неподписанный выпуск не бывает latest ([#375](https://github.com/charoiteai/Charoite_audio/issues/375)) ([6605195](https://github.com/charoiteai/Charoite_audio/commit/6605195d14cc6b1556e6dd72cbb724dd00c9fc27))

## [0.58.0](https://github.com/charoiteai/Charoite_audio/compare/v0.57.0...v0.58.0) (2026-08-22)


### Features

* **design:** карточка встречи — четыре глубины чтения на месте, одна дверь в редактор ([#371](https://github.com/charoiteai/Charoite_audio/issues/371)) ([220ab81](https://github.com/charoiteai/Charoite_audio/commit/220ab81cd13b0a85359b196a21c9649c646ee56d))
* **design:** пустые состояния говорят, что нажать; «Сегодня» без календаря ([#373](https://github.com/charoiteai/Charoite_audio/issues/373)) ([c570b05](https://github.com/charoiteai/Charoite_audio/commit/c570b05066380aa9544477426c4c894f8f021831))
* **design:** честность о сети, поверхности происхождения и дисциплина токенов ([#369](https://github.com/charoiteai/Charoite_audio/issues/369)) ([8272874](https://github.com/charoiteai/Charoite_audio/commit/82728740c17ee6e76ea950c89e15d9f73b64d203))

## [0.57.0](https://github.com/charoiteai/Charoite_audio/compare/v0.56.0...v0.57.0) (2026-08-22)


### Features

* **ios:** TestFlight-доставка компаньона — ExportOptions и ключ шифрования ([#365](https://github.com/charoiteai/Charoite_audio/issues/365)) ([3b11c72](https://github.com/charoiteai/Charoite_audio/commit/3b11c72c65547182d0af13ff5812bd355f539c88))
* **tasks:** сводка «просрочено · открыто · сделано» и режим «По сроку» ([#367](https://github.com/charoiteai/Charoite_audio/issues/367)) ([273498c](https://github.com/charoiteai/Charoite_audio/commit/273498ca3878d682e87e326152e39f9057e99c6c))
* **update:** два якоря подлинности обновления, независимые от GitHub ([#366](https://github.com/charoiteai/Charoite_audio/issues/366)) ([014b45f](https://github.com/charoiteai/Charoite_audio/commit/014b45f060cde6a84723501ae168c5e697d2315a))


### Bug Fixes

* keep live STT ahead of audio ([#362](https://github.com/charoiteai/Charoite_audio/issues/362)) ([1c304de](https://github.com/charoiteai/Charoite_audio/commit/1c304deddc811d12dc8734adc5e652ef67bcc230))
* **tests:** мутатор судил мутанта по байткоду соседа — запрет .pyc в дереве ([#368](https://github.com/charoiteai/Charoite_audio/issues/368)) ([aff65c8](https://github.com/charoiteai/Charoite_audio/commit/aff65c8afa15461988297b21d6e01f0149276f92))
* снимки графов вне iCloud (клоны APFS) + потолок ночного прогона ([#363](https://github.com/charoiteai/Charoite_audio/issues/363)) ([3424e41](https://github.com/charoiteai/Charoite_audio/commit/3424e41364033a217d83231fd7f3c45abfae7f89))

## [0.56.0](https://github.com/charoiteai/Charoite_audio/compare/v0.55.2...v0.56.0) (2026-08-20)


### Features

* **tests:** мутатор — ломает изменённые строки и требует, чтобы тесты упали ([#360](https://github.com/charoiteai/Charoite_audio/issues/360)) ([b9d9082](https://github.com/charoiteai/Charoite_audio/commit/b9d9082ed414154dd1f5bcfc84e07382688f7a5d))

## [0.55.2](https://github.com/charoiteai/Charoite_audio/compare/v0.55.1...v0.55.2) (2026-08-20)


### Bug Fixes

* **diarize:** в звонке владелец — весь микрофон, а не доминирующий голос ([#356](https://github.com/charoiteai/Charoite_audio/issues/356)) ([04c4396](https://github.com/charoiteai/Charoite_audio/commit/04c43964bd710e8cacf6286150c27ffe89638dd5))
* три Critical конвейера и потеря живого звука ([#355](https://github.com/charoiteai/Charoite_audio/issues/355)) ([3cfe6a3](https://github.com/charoiteai/Charoite_audio/commit/3cfe6a3eebdc8931916bfa56a15ff524ff8dba86))

## [0.55.1](https://github.com/charoiteai/Charoite_audio/compare/v0.55.0...v0.55.1) (2026-08-20)


### Bug Fixes

* **search:** китайский запрос не находил ничего — ни в бенче, ни в приложении ([#352](https://github.com/charoiteai/Charoite_audio/issues/352)) ([7c53007](https://github.com/charoiteai/Charoite_audio/commit/7c53007ac41b28b5e873010316aec744ae01a630))
* **stt:** поток умирал на первой реплике — имя heard затенило словарь автостопа ([#354](https://github.com/charoiteai/Charoite_audio/issues/354)) ([5dbd1bc](https://github.com/charoiteai/Charoite_audio/commit/5dbd1bc160bd95c2431f52bcb77eec655ac6a845))

## [0.55.0](https://github.com/charoiteai/Charoite_audio/compare/v0.54.0...v0.55.0) (2026-08-19)


### Features

* **diarize:** имя владельца по каналу захвата, без голосовой биометрии ([#349](https://github.com/charoiteai/Charoite_audio/issues/349)) ([b870c2d](https://github.com/charoiteai/Charoite_audio/commit/b870c2dc914f56f8fbd04db7095f4638a4908c96))
* **lifecycle:** подмашина остановки — у застревания появился выход ([#351](https://github.com/charoiteai/Charoite_audio/issues/351)) ([047cf43](https://github.com/charoiteai/Charoite_audio/commit/047cf43c64dab0d2f55f6be2aa5ea48626dd002b))

## [0.54.0](https://github.com/charoiteai/Charoite_audio/compare/v0.53.0...v0.54.0) (2026-08-19)


### Features

* **install:** профили под 8/16/32/64 ГБ по замерам, а не по правилу «30B» ([#345](https://github.com/charoiteai/Charoite_audio/issues/345)) ([ab988a7](https://github.com/charoiteai/Charoite_audio/commit/ab988a76146673b2e36166fc7cd6a867ac00477b))

## [0.53.0](https://github.com/charoiteai/Charoite_audio/compare/v0.52.2...v0.53.0) (2026-08-18)


### Features

* **record:** забытая запись останавливается сама — тишина и потолок длительности ([#342](https://github.com/charoiteai/Charoite_audio/issues/342)) ([98989ff](https://github.com/charoiteai/Charoite_audio/commit/98989ff092f0210c018feaddc4a1b5ccc699ff91))

## [0.52.2](https://github.com/charoiteai/Charoite_audio/compare/v0.52.1...v0.52.2) (2026-08-18)


### Bug Fixes

* **live:** подсказки переживают занятую модель — ретраи, гейт фона, статусы вместо ошибок в панели ([#339](https://github.com/charoiteai/Charoite_audio/issues/339)) ([6256807](https://github.com/charoiteai/Charoite_audio/commit/6256807c95b9041d88735ed93bdfacfb0ebc1f07))

## [0.52.1](https://github.com/charoiteai/Charoite_audio/compare/v0.52.0...v0.52.1) (2026-08-18)


### Bug Fixes

* **app:** байткод вложенного python — в кэш пользователя, не в подписанный бандл ([#338](https://github.com/charoiteai/Charoite_audio/issues/338)) ([ebac0dd](https://github.com/charoiteai/Charoite_audio/commit/ebac0dd9b0a43f88c36dda46cbd8da3fb532f2e6))
* **release:** имя владельца сертификата — маска в логах CI ([#336](https://github.com/charoiteai/Charoite_audio/issues/336)) ([04e29aa](https://github.com/charoiteai/Charoite_audio/commit/04e29aa23bb6eed6aee0e1555b92682a9724c990))

## [0.52.0](https://github.com/charoiteai/Charoite_audio/compare/v0.51.0...v0.52.0) (2026-08-18)


### Features

* **release:** Developer ID подпись, hardened runtime и нотаризация в CI ([#335](https://github.com/charoiteai/Charoite_audio/issues/335)) ([4de5d8b](https://github.com/charoiteai/Charoite_audio/commit/4de5d8b4a15575fdd1ea6e39fa3a0709f304240e))


### Bug Fixes

* **nightly:** партия A по аудиту ночного конвейера — граф без модели, tier3, досье, Opus-шаги, бриф, доставка ревизии ([#333](https://github.com/charoiteai/Charoite_audio/issues/333)) ([7e2fbd7](https://github.com/charoiteai/Charoite_audio/commit/7e2fbd7dfaf6a499eec0facae383f31fdd0ba409))

## [0.51.0](https://github.com/charoiteai/Charoite_audio/compare/v0.50.0...v0.51.0) (2026-08-17)


### Features

* **app:** record capsule with readiness on the Today screen ([#320](https://github.com/charoiteai/Charoite_audio/issues/320)) ([c67b01a](https://github.com/charoiteai/Charoite_audio/commit/c67b01a729fdee0d34c6693bd80eea3aa9728b83))
* **diarize:** positional live diarization — per-piece STT windows ([#317](https://github.com/charoiteai/Charoite_audio/issues/317)) ([0575471](https://github.com/charoiteai/Charoite_audio/commit/05754714cd881a53ec9fc204e570dc33d546c8be))
* **graph:** live cross-check of the meeting against graph nodes ([#318](https://github.com/charoiteai/Charoite_audio/issues/318)) ([a853715](https://github.com/charoiteai/Charoite_audio/commit/a853715e5b3810a54435c8d9936fca32aceff163))
* **llm:** второй движок mlx-server — кэш префикса для живой нити ([#314](https://github.com/charoiteai/Charoite_audio/issues/314)) ([8031cf5](https://github.com/charoiteai/Charoite_audio/commit/8031cf57019228e2a0c1a0908415355070dabb32))


### Bug Fixes

* **app:** audit 14.08 hotfixes — silent exit 75, name collisions, proxy, unwraps, l10n ([#321](https://github.com/charoiteai/Charoite_audio/issues/321)) ([aada229](https://github.com/charoiteai/Charoite_audio/commit/aada229076a7dafee53343b8100140628cfdbdb3))
* **app:** fail closed before replacing updater bundle ([#306](https://github.com/charoiteai/Charoite_audio/issues/306)) ([76130a8](https://github.com/charoiteai/Charoite_audio/commit/76130a8c7a07d78ef67a68c69ad2d4dc9c13102d))
* **app:** панель суфлёра стопкой вместо или-или, вычистка архивного контура ([#322](https://github.com/charoiteai/Charoite_audio/issues/322)) ([855c09b](https://github.com/charoiteai/Charoite_audio/commit/855c09b5840317ef1357a8940af7d1f8932f6583))
* **audit:** партия по аудиту DeepSeek 16.08 — граница штампа, права, allow_remote, апдейтер, пины CI ([#331](https://github.com/charoiteai/Charoite_audio/issues/331)) ([7a74573](https://github.com/charoiteai/Charoite_audio/commit/7a745739afaf64fed32d4f5ed804257eb197b5cb))
* **cloud:** изоляция headless-вызовов claude от инъекций из стенограмм ([#308](https://github.com/charoiteai/Charoite_audio/issues/308)) ([16338df](https://github.com/charoiteai/Charoite_audio/commit/16338dfefea593c84b2ee5206063edbe2a80074e))
* **cloud:** инструменты разбора встречи ограничены рабочим графом ([#332](https://github.com/charoiteai/Charoite_audio/issues/332)) ([6ba6a63](https://github.com/charoiteai/Charoite_audio/commit/6ba6a635e1f4d5f58f5ccfa30bc9c3b19632c260))
* **daemon:** ⚡ живёт после опознания имени, сироты пересобираются по одной ([#313](https://github.com/charoiteai/Charoite_audio/issues/313)) ([14bffe4](https://github.com/charoiteai/Charoite_audio/commit/14bffe408c223026a6b85bef1d992e5883b85530))
* **privacy:** данные встреч закрыты от других учёток, сырые потоки под ретеншн ([#324](https://github.com/charoiteai/Charoite_audio/issues/324)) ([d10686f](https://github.com/charoiteai/Charoite_audio/commit/d10686f4fb52230ac761d741a62078ad87254343))
* **privacy:** демон только из бандла, забытая встреча уходит из индекса ([#328](https://github.com/charoiteai/Charoite_audio/issues/328)) ([c114389](https://github.com/charoiteai/Charoite_audio/commit/c1143898013008577c2a2864bb6fb1ae9c6e0e9b))
* **privacy:** папка данных не подхватывается из записываемого клона — вторая дверь TCC ([#329](https://github.com/charoiteai/Charoite_audio/issues/329)) ([e83ade7](https://github.com/charoiteai/Charoite_audio/commit/e83ade775c8c1da965b6e327fa79fc9c3d116d99))
* **privacy:** хвосты второго мнения по [#324](https://github.com/charoiteai/Charoite_audio/issues/324)–[#328](https://github.com/charoiteai/Charoite_audio/issues/328) — рубильник, pip мимо lock, забывание, пустая сессия ([#330](https://github.com/charoiteai/Charoite_audio/issues/330)) ([b626d00](https://github.com/charoiteai/Charoite_audio/commit/b626d0078e8d8ff4406d96d56bf7a8994681f19b))
* **release:** sha256 у встроенного CPython, dependabot pip, честный swiftlint-хук ([#310](https://github.com/charoiteai/Charoite_audio/issues/310)) ([0193a9f](https://github.com/charoiteai/Charoite_audio/commit/0193a9f63e112647763375873a7cf4ef0ed4564e))
* **security:** право правки живёт только с бэкапом, документы говорят правду ([#316](https://github.com/charoiteai/Charoite_audio/issues/316)) ([283d2f1](https://github.com/charoiteai/Charoite_audio/commit/283d2f1383e62fbe38c0ae88d4f1de7a6d8cdbc4))
* **supply:** lock с хешами для бандла, суммы моделей, SHA-пины релизных workflow ([#325](https://github.com/charoiteai/Charoite_audio/issues/325)) ([4f095bf](https://github.com/charoiteai/Charoite_audio/commit/4f095bf51647eda102ae2f7a149f6349ab688d34))

## [0.50.0](https://github.com/charoiteai/Charoite_audio/compare/v0.49.0...v0.50.0) (2026-08-14)


### Features

* **app:** движок моделей ставится кнопкой, а не двумя командами в терминале ([#300](https://github.com/charoiteai/Charoite_audio/issues/300)) ([a1ac2e5](https://github.com/charoiteai/Charoite_audio/commit/a1ac2e5c5137c1be9da92d6816815ee709df2d7f))
* **bench:** сравнение моделей на разборе встречи, а не на скорости ([#296](https://github.com/charoiteai/Charoite_audio/issues/296)) ([2f54c75](https://github.com/charoiteai/Charoite_audio/commit/2f54c75e33eb612e5e7598ffd828c716e1bc0b6f))


### Bug Fixes

* **app:** keep stuck daemon lifecycle active ([#304](https://github.com/charoiteai/Charoite_audio/issues/304)) ([ad32348](https://github.com/charoiteai/Charoite_audio/commit/ad323487ee576d2b2c78a93abe6c642be7372c3d))
* **app:** serialize recording lifecycle and isolate capture files ([#301](https://github.com/charoiteai/Charoite_audio/issues/301)) ([4d0c1df](https://github.com/charoiteai/Charoite_audio/commit/4d0c1df08e84714cf9c17be74ab786fc7a0b8bb5))
* **bench:** ненастроенный бенч памяти — не провал, а подсказка ([#299](https://github.com/charoiteai/Charoite_audio/issues/299)) ([9d3193d](https://github.com/charoiteai/Charoite_audio/commit/9d3193d16eed4100b332534d974dad1de5b90fde))
* **ci:** ночные iOS-тесты падали не по делу — из-за языка раннера ([#294](https://github.com/charoiteai/Charoite_audio/issues/294)) ([5c8f7cb](https://github.com/charoiteai/Charoite_audio/commit/5c8f7cbc8d31db6be622d466a178165df1ed5af5))
* **diar:** короткие «да» и «угу» — один голос, а не восемь собеседников ([#303](https://github.com/charoiteai/Charoite_audio/issues/303)) ([3844cd5](https://github.com/charoiteai/Charoite_audio/commit/3844cd5fb414683a109a00dc68450b5f499d9f70))
* **diar:** порог склейки голосов измерен, а участники больше не дробятся ([#302](https://github.com/charoiteai/Charoite_audio/issues/302)) ([fcb7ec3](https://github.com/charoiteai/Charoite_audio/commit/fcb7ec3da0de25368c45721d0a2d728cdc19e504))
* **graph:** цитата ядра — непрерывный отрезок, а не склейка через многоточие ([#297](https://github.com/charoiteai/Charoite_audio/issues/297)) ([bea6f3b](https://github.com/charoiteai/Charoite_audio/commit/bea6f3b76f9d4af11a200aa0ead0c76512b7501c))

## [0.49.0](https://github.com/charoiteai/Charoite_audio/compare/v0.48.1...v0.49.0) (2026-08-13)


### Features

* **app:** встреча с неразобранными именами не выглядит готовой до конца ([#293](https://github.com/charoiteai/Charoite_audio/issues/293)) ([748d840](https://github.com/charoiteai/Charoite_audio/commit/748d8406b418f96b7bf883f8bf47058b8dd952bc))


### Bug Fixes

* **nightly:** бриф к утру, а ревизия ядер — по свежим ядрам ([#290](https://github.com/charoiteai/Charoite_audio/issues/290)) ([f9046ca](https://github.com/charoiteai/Charoite_audio/commit/f9046ca03a4c93e6f117967b8c17a51a34998302))
* **rebuild:** молчание модели на именах — не успешный прогон ([#292](https://github.com/charoiteai/Charoite_audio/issues/292)) ([d2736aa](https://github.com/charoiteai/Charoite_audio/commit/d2736aad9b46629a157c1c14ba3fcdf364a3a0c7))

## [0.48.1](https://github.com/charoiteai/Charoite_audio/compare/v0.48.0...v0.48.1) (2026-08-12)


### Bug Fixes

* **app:** ночь с молчащей моделью больше не считается успешной ([#282](https://github.com/charoiteai/Charoite_audio/issues/282)) ([b3c70fa](https://github.com/charoiteai/Charoite_audio/commit/b3c70fa0c6707cec3bf67da1123afb9414e9bd58))
* **nightly:** цикл ждёт разбор встречи и работает на одной модели ([#284](https://github.com/charoiteai/Charoite_audio/issues/284)) ([0defaf9](https://github.com/charoiteai/Charoite_audio/commit/0defaf9b27c5356e68f0969f26f72370f1b5e523))
* **rebuild:** пересборка встречи не запускается второй раз поверх идущей ([#285](https://github.com/charoiteai/Charoite_audio/issues/285)) ([42fe950](https://github.com/charoiteai/Charoite_audio/commit/42fe9504c8fbe356654d08e98621bd574303c592))

## [0.48.0](https://github.com/charoiteai/Charoite_audio/compare/v0.47.0...v0.48.0) (2026-08-12)


### Features

* **ci:** сторож conventional-заголовков PR ([#281](https://github.com/charoiteai/Charoite_audio/issues/281)) ([e894c6e](https://github.com/charoiteai/Charoite_audio/commit/e894c6eb6cd5e8e742e93d63df5d557646f3cf2d))


### Bug Fixes

* **app:** адрес LLM в приложении подчиняется privacy — P0-6 закрыт ([#273](https://github.com/charoiteai/Charoite_audio/issues/273)) ([5ad7074](https://github.com/charoiteai/Charoite_audio/commit/5ad70749806f97d26cca52c4749995a1a9fad3dc))
* **app:** готовность знает про «Запись экрана» и требует перезапуска — P0-10 ([#276](https://github.com/charoiteai/Charoite_audio/issues/276)) ([d108605](https://github.com/charoiteai/Charoite_audio/commit/d108605084f6ee11530d87688850dcb52a16753a))
* **app:** мастер первого запуска создаёт config.yaml и не врёт «Сохранено» — P0-7 ([#275](https://github.com/charoiteai/Charoite_audio/issues/275)) ([4c90e31](https://github.com/charoiteai/Charoite_audio/commit/4c90e317ee050e5226f9394644a106b43cc00620))
* **app:** остановка захвата не стирает файлы следующей встречи — P0-5 ([#277](https://github.com/charoiteai/Charoite_audio/issues/277)) ([e236f58](https://github.com/charoiteai/Charoite_audio/commit/e236f58a08fd8e9c550c7231cde165720b0d54a5))
* **ios:** прерывание без `.ended` больше не вечное — P0-9 ([#278](https://github.com/charoiteai/Charoite_audio/issues/278)) ([3be0234](https://github.com/charoiteai/Charoite_audio/commit/3be02346ffb88dfc8e6c2d9538bcbfa967c3c9a8))

## [0.47.0](https://github.com/charoiteai/Charoite_audio/compare/v0.46.0...v0.47.0) (2026-08-11)


### Features

* **app:** native macOS integration + import pipeline fixes ([#251](https://github.com/charoiteai/Charoite_audio/issues/251)) ([c82c4c4](https://github.com/charoiteai/Charoite_audio/commit/c82c4c430fa495bac68b8792e619975bafffdd06))
* **app:** python-контур внутри бандла — установка без терминала ([#261](https://github.com/charoiteai/Charoite_audio/issues/261)) ([4d829a9](https://github.com/charoiteai/Charoite_audio/commit/4d829a963ba7758ded5d09505ab59a02a4d7b2ed))
* **app:** код демона в бандле + документация приведена к реальности ([#264](https://github.com/charoiteai/Charoite_audio/issues/264)) ([95a0b2b](https://github.com/charoiteai/Charoite_audio/commit/95a0b2bd55d5e00574dcd4c16a6a917355ccb302))
* **app:** наборы моделей под память машины — выбор в мастере ([#263](https://github.com/charoiteai/Charoite_audio/issues/263)) ([9cbbf18](https://github.com/charoiteai/Charoite_audio/commit/9cbbf18a128c87801ae7d90376a9382bed296c30))
* **app:** подробный протокол в карточке встречи и задачи по дате встречи ([#247](https://github.com/charoiteai/Charoite_audio/issues/247)) ([6380b3a](https://github.com/charoiteai/Charoite_audio/commit/6380b3a1b7b0bc85d177c17ad30061878541c0b1))
* **app:** срок поручения чипом на экране задач ([#266](https://github.com/charoiteai/Charoite_audio/issues/266)) ([99a5d17](https://github.com/charoiteai/Charoite_audio/commit/99a5d17ded07b31f2f40410f5e0aeed50415e265))
* **app:** экран «Календарь» — события дня с отметками записанных встреч ([#240](https://github.com/charoiteai/Charoite_audio/issues/240)) ([3c94bf2](https://github.com/charoiteai/Charoite_audio/commit/3c94bf266c4189feebb5682de79d9ae5fe6b61ab))
* **audio:** Core Audio tap infrastructure (disabled), orphan cleanup, config ladder ([#248](https://github.com/charoiteai/Charoite_audio/issues/248)) ([06061d6](https://github.com/charoiteai/Charoite_audio/commit/06061d6ad3c83b3a880071f1cbf1f6d2ae98b92a))
* **audio:** системный звук из коробки через ScreenCaptureKit ([#260](https://github.com/charoiteai/Charoite_audio/issues/260)) ([a853b12](https://github.com/charoiteai/Charoite_audio/commit/a853b12616c280e489464d35aab717f783679c31))
* **stt:** SenseVoice — китайское распознавание без Whisper ([#268](https://github.com/charoiteai/Charoite_audio/issues/268)) ([4d94bbf](https://github.com/charoiteai/Charoite_audio/commit/4d94bbf80611d3fdc26a49028acda1b5e792938c))
* **sufler:** имя спикера при смене голоса; облако правит нить, а не комментирует ([#244](https://github.com/charoiteai/Charoite_audio/issues/244)) ([55c78d5](https://github.com/charoiteai/Charoite_audio/commit/55c78d58a9503329e69bd1fefad9d8726ee8428a))
* саммари, карточка и телефон говорят на всех трёх языках ([#267](https://github.com/charoiteai/Charoite_audio/issues/267)) ([c24533c](https://github.com/charoiteai/Charoite_audio/commit/c24533c6d38ffec03f608eea60d9d9a6f800133e))


### Bug Fixes

* **app:** meeting thread stays on screen after Stop ([#255](https://github.com/charoiteai/Charoite_audio/issues/255)) ([9868df4](https://github.com/charoiteai/Charoite_audio/commit/9868df4a3659541f65a5293c6c5745a2366d2c5c))
* **app:** второе окно рисовалось криво — ширина колонки сайдбара не задана ([#262](https://github.com/charoiteai/Charoite_audio/issues/262)) ([1768f82](https://github.com/charoiteai/Charoite_audio/commit/1768f82b8fd32bc25078866cd88381dc6821f4ef))
* **audio:** disable tap by default — its lifecycle wedges CoreAudio on 26.5 ([#256](https://github.com/charoiteai/Charoite_audio/issues/256)) ([6fcabbe](https://github.com/charoiteai/Charoite_audio/commit/6fcabbe201679c457fdd884fdd71799a2d97ca98))
* **audio:** tap stream survives odd reads and resumes after restart ([#252](https://github.com/charoiteai/Charoite_audio/issues/252)) ([9d632e7](https://github.com/charoiteai/Charoite_audio/commit/9d632e749f464f1eab96d87d1953fda954064419))
* **audio:** конвейер переживает мёртвый канал — не встаёт вместе с ним ([#249](https://github.com/charoiteai/Charoite_audio/issues/249)) ([f918a2a](https://github.com/charoiteai/Charoite_audio/commit/f918a2a6d09e248783ebf79d1c6ae0f6b0554639))
* **design:** buttons never shrink; meeting toolbar scrolls instead of hiding ([#258](https://github.com/charoiteai/Charoite_audio/issues/258)) ([6a56a8f](https://github.com/charoiteai/Charoite_audio/commit/6a56a8ffecf70fe3525446aa46b34a6a4c0b62c0))
* **ios:** a call is a pause, not a failure — keep the file, resume after ([#253](https://github.com/charoiteai/Charoite_audio/issues/253)) ([745c756](https://github.com/charoiteai/Charoite_audio/commit/745c75619c65fc2ebf3356d4cfb819aba7eafb0f))
* **ios:** reject non-iCloud delivery folder, forget local bookmarks ([#250](https://github.com/charoiteai/Charoite_audio/issues/250)) ([d9adf45](https://github.com/charoiteai/Charoite_audio/commit/d9adf457b67b3fb2b6e52dfc042953e24ba53866))
* **sufler:** подсказка — имя при передаче слова, без отчётных глаголов ([#245](https://github.com/charoiteai/Charoite_audio/issues/245)) ([2d42788](https://github.com/charoiteai/Charoite_audio/commit/2d427886d7406d54a4fe9434d2eddf81f0768e58))
* аудит 0.46.0 — встреча переживает аварию, ретеншн мирится с восстановлением ([#269](https://github.com/charoiteai/Charoite_audio/issues/269)) ([a28ac5d](https://github.com/charoiteai/Charoite_audio/commit/a28ac5d23d2e741e11364e030cf3b5874de1eb36))
* целостность пересборки, privacy и календаря ([#246](https://github.com/charoiteai/Charoite_audio/issues/246)) ([580625d](https://github.com/charoiteai/Charoite_audio/commit/580625d83343c1fbef4934be64bff6a1c1057523))

## [0.46.0](https://github.com/charoiteai/Charoite_audio/compare/v0.45.0...v0.46.0) (2026-08-04)


### Features

* **macOS:** связать поручения с их встречами ([#236](https://github.com/charoiteai/Charoite_audio/issues/236)) ([4aef81b](https://github.com/charoiteai/Charoite_audio/commit/4aef81bce32b268b3dd268066a2eabb1e99e8d38))


### Bug Fixes

* аудит 0.45.0 — ключ API, privacy-обходы, договор об имени встречи ([#237](https://github.com/charoiteai/Charoite_audio/issues/237)) ([1435e2e](https://github.com/charoiteai/Charoite_audio/commit/1435e2ebb8c0cbee6664abcfb3d40b6cfcbd3e45))
* рабочий стол после живого прогона — сайдбар, карточка, протокол ([#234](https://github.com/charoiteai/Charoite_audio/issues/234)) ([a0c7d32](https://github.com/charoiteai/Charoite_audio/commit/a0c7d329687d1defaeae39d6635386a50b423763))

## [0.45.0](https://github.com/charoiteai/Charoite_audio/compare/v0.44.0...v0.45.0) (2026-08-04)


### Features

* **sufler:** одно полотно вместо трёх панелей — нить, и в ней всё ([#232](https://github.com/charoiteai/Charoite_audio/issues/232)) ([33b352e](https://github.com/charoiteai/Charoite_audio/commit/33b352e50be80c4c203218112c0682571358f86b))
* единый рабочий стол Charoite и переносимые карточки встреч ([#230](https://github.com/charoiteai/Charoite_audio/issues/230)) ([71d7989](https://github.com/charoiteai/Charoite_audio/commit/71d79893e9049e12b2e965f2135e26698223b3bd))

## [0.44.0](https://github.com/charoiteai/Charoite_audio/compare/v0.43.0...v0.44.0) (2026-08-03)


### Features

* **app:** кнопка «Повторить обработку» — ошибка встречи больше не тупик ([#201](https://github.com/charoiteai/Charoite_audio/issues/201)) ([a6fb8a6](https://github.com/charoiteai/Charoite_audio/commit/a6fb8a6236b9742643375af991d5322a74ef05cd))
* **app:** список последних встреч — состояние, результат и повтор по каждой ([#204](https://github.com/charoiteai/Charoite_audio/issues/204)) ([89285d8](https://github.com/charoiteai/Charoite_audio/commit/89285d83fcec7cbd6fcb3a720c75dfb49565ebad))
* **app:** таймер записи и состояния встречи в меню-баре ([#203](https://github.com/charoiteai/Charoite_audio/issues/203)) ([379ab50](https://github.com/charoiteai/Charoite_audio/commit/379ab505fdedd8f1db0e3e89c7cff307515e6edb))
* **ios:** очередь как экран; архив — одна встреча, одна папка ([#213](https://github.com/charoiteai/Charoite_audio/issues/213)) ([dd4c118](https://github.com/charoiteai/Charoite_audio/commit/dd4c118ae6469979bbc3a4b5e6c65ce74ec0b14c))
* **macOS:** карточка встречи — результат в приложении, не в файле ([#220](https://github.com/charoiteai/Charoite_audio/issues/220)) ([fedf4cc](https://github.com/charoiteai/Charoite_audio/commit/fedf4cc8a7480dccaeec8057aeb4543e414e0149))
* **sufler:** нить встречи — растёт, а не пересобирается ([#218](https://github.com/charoiteai/Charoite_audio/issues/218)) ([d27a4ee](https://github.com/charoiteai/Charoite_audio/commit/d27a4eeb2f787df258baf6fd29cc78fc7e6c66e4))
* **sufler:** подсказка ведёт нить разговора, а не отвечает за вас ([#216](https://github.com/charoiteai/Charoite_audio/issues/216)) ([2cbcf84](https://github.com/charoiteai/Charoite_audio/commit/2cbcf84cf74a0738fef37834cf4eb2fd72475431))
* честное время обработки, прогресс по частям и doctor про работу ([#212](https://github.com/charoiteai/Charoite_audio/issues/212)) ([a00a281](https://github.com/charoiteai/Charoite_audio/commit/a00a28192fed96aec98be78caebbea6c3c70b975))


### Bug Fixes

* **app:** «Повторить обработку» — три гонки, из-за которых мог стартовать второй конвейер ([#202](https://github.com/charoiteai/Charoite_audio/issues/202)) ([0fac660](https://github.com/charoiteai/Charoite_audio/commit/0fac660c20741954d09a0d6b2331c8be9fe24a1e))
* **archive:** решения в саммари берём из минуток, а не ищем заново ([#215](https://github.com/charoiteai/Charoite_audio/issues/215)) ([a52eeda](https://github.com/charoiteai/Charoite_audio/commit/a52eedaa4dfcda849d9474e5b5013bc8c1bb6c72))
* **archive:** саммари теряло решения встречи, а потом и поручения ([#214](https://github.com/charoiteai/Charoite_audio/issues/214)) ([93724cb](https://github.com/charoiteai/Charoite_audio/commit/93724cb52d9e83d25191524d0fa46effc3d7d222))
* **graph:** модель выбирает проект из существующих, а не придумывает ([#209](https://github.com/charoiteai/Charoite_audio/issues/209)) ([d62206e](https://github.com/charoiteai/Charoite_audio/commit/d62206edc24e79f8363ce21adeae2436fc912fe8))
* **graph:** разбор переживает вставшую модель и догоняет упавшие встречи ([#208](https://github.com/charoiteai/Charoite_audio/issues/208)) ([4e2729b](https://github.com/charoiteai/Charoite_audio/commit/4e2729b35edc9c8499b343c35dd15749fe85ffe4))
* **ios:** «Поделиться записью» переживает доставку ([#207](https://github.com/charoiteai/Charoite_audio/issues/207)) ([a8d0602](https://github.com/charoiteai/Charoite_audio/commit/a8d0602a0777390e4ee68d85fff5483ba5475956))
* **ios:** сторож вставшей записи, кнопка «Поделиться» и файловый доступ ([#205](https://github.com/charoiteai/Charoite_audio/issues/205)) ([23168a7](https://github.com/charoiteai/Charoite_audio/commit/23168a7016aba949c7adf78ec2adbf1b903ff3d5))
* **ios:** файловый доступ к очереди записей — ключи в project.yml ([#206](https://github.com/charoiteai/Charoite_audio/issues/206)) ([d1d4228](https://github.com/charoiteai/Charoite_audio/commit/d1d4228fa4d447014c22eed6984fa5ad84d76282))
* **llm:** перезапускаем того, кто держит порт, а не что установлено ([#210](https://github.com/charoiteai/Charoite_audio/issues/210)) ([a5438ff](https://github.com/charoiteai/Charoite_audio/commit/a5438ffe9e0b9c0a48567ef7eceed12372fb5fff))
* **macOS:** полировка списка встреч по разбору ([#219](https://github.com/charoiteai/Charoite_audio/issues/219)) ([ce4f380](https://github.com/charoiteai/Charoite_audio/commit/ce4f380eadc01908ec6948732773b4dfc517d4c9))
* **privacy:** llm.base_url через privacy, полные границы правки графа, забывание доходит до .cloud_backup ([#199](https://github.com/charoiteai/Charoite_audio/issues/199)) ([56e08ff](https://github.com/charoiteai/Charoite_audio/commit/56e08ff4d96aa9d727ba28451b6353bf4bb9ba11))
* **rename:** главный файл без темы получает её при переименовании ([#221](https://github.com/charoiteai/Charoite_audio/issues/221)) ([fedd433](https://github.com/charoiteai/Charoite_audio/commit/fedd433ea61802db8f7193b5329310844669e2c1))
* **ui:** находки живого прохода по приложениям ([#211](https://github.com/charoiteai/Charoite_audio/issues/211)) ([04a1b26](https://github.com/charoiteai/Charoite_audio/commit/04a1b2653fb486e7b83777e45bbd18ef3760a507))

## [0.43.0](https://github.com/charoiteai/Charoite_audio/compare/v0.42.0...v0.43.0) (2026-07-31)


### Features

* **macOS:** проверить готовность до первой встречи ([#197](https://github.com/charoiteai/Charoite_audio/issues/197)) ([162c4a5](https://github.com/charoiteai/Charoite_audio/commit/162c4a554d522bc999a67cad876c500da15e76ff))

## [0.42.0](https://github.com/charoiteai/Charoite_audio/compare/v0.41.0...v0.42.0) (2026-07-31)


### Features

* **macOS:** show post-meeting processing status ([#192](https://github.com/charoiteai/Charoite_audio/issues/192)) ([0c480db](https://github.com/charoiteai/Charoite_audio/commit/0c480db1fe576c05ec8174ae38fe8036b4af964f))


### Bug Fixes

* **mcp:** сервер поднимается и на mcp 2.x ([#190](https://github.com/charoiteai/Charoite_audio/issues/190)) ([1ec2e9d](https://github.com/charoiteai/Charoite_audio/commit/1ec2e9d4cd86003facc00e1e0f0c89e66c92c0b7))

## [0.41.0](https://github.com/charoiteai/Charoite_audio/compare/v0.40.0...v0.41.0) (2026-07-31)


### Features

* **android:** компаньон для Android — запись, доставка, граф ([#178](https://github.com/charoiteai/Charoite_audio/issues/178)) ([8688f93](https://github.com/charoiteai/Charoite_audio/commit/8688f93735517b4330f409c3b47304f3b756c095))
* **macOS:** напоминать о записи вне окна приложения ([#188](https://github.com/charoiteai/Charoite_audio/issues/188)) ([4ed2dea](https://github.com/charoiteai/Charoite_audio/commit/4ed2dead31aa8f8caee268999bb15d39e8ea932a))


### Bug Fixes

* **android:** make companion checks and imports reliable ([#180](https://github.com/charoiteai/Charoite_audio/issues/180)) ([9e9bd03](https://github.com/charoiteai/Charoite_audio/commit/9e9bd033dfe30006eb3e7432bb0299be1f7afc18))
* **android:** protect recordings during recovery and delivery ([#187](https://github.com/charoiteai/Charoite_audio/issues/187)) ([90fc3ca](https://github.com/charoiteai/Charoite_audio/commit/90fc3ca0f001631345fd17ee776b30d28087fd7d))

## [0.40.0](https://github.com/charoiteai/Charoite_audio/compare/v0.39.0...v0.40.0) (2026-07-30)


### Features

* **bench:** DER-бенч диаризации — «путает говорящих» стало числом ([#172](https://github.com/charoiteai/Charoite_audio/issues/172)) ([0ce2b37](https://github.com/charoiteai/Charoite_audio/commit/0ce2b3704db83fc737f94802482f24e81bb68bc5))
* **cloud:** воркер разбора — таймаут, проверка ответа и границы правок графа ([#177](https://github.com/charoiteai/Charoite_audio/issues/177)) ([58acd09](https://github.com/charoiteai/Charoite_audio/commit/58acd097a82694a8231f072157723dfeb7ca45a1))
* **diarize:** живая диаризация по кускам речи — DER 0.725 → 0.246 ([#173](https://github.com/charoiteai/Charoite_audio/issues/173)) ([5cb4cff](https://github.com/charoiteai/Charoite_audio/commit/5cb4cff4d54825acea8c9ef078593bd3a8834e90))
* **voice:** гейт по голосу — басовитого собеседника больше не назовут Анной ([#170](https://github.com/charoiteai/Charoite_audio/issues/170)) ([f7abf96](https://github.com/charoiteai/Charoite_audio/commit/f7abf965a3adb5075d4a55a7a049d7c29c7ec522))


### Bug Fixes

* **privacy:** облако читает подготовленный набор, а не весь репозиторий ([#175](https://github.com/charoiteai/Charoite_audio/issues/175)) ([a3f96c2](https://github.com/charoiteai/Charoite_audio/commit/a3f96c22397ad9b9586e472878858fba1f12403f))
* **privacy:** право писать даёт cloud_edit_graph, а не согласие на разбор ([#174](https://github.com/charoiteai/Charoite_audio/issues/174)) ([8ea9f14](https://github.com/charoiteai/Charoite_audio/commit/8ea9f1407f1bfdf9e04534e3800ed81c2a0dce1e))

## [0.39.0](https://github.com/charoiteai/Charoite_audio/compare/v0.38.1...v0.39.0) (2026-07-30)


### Features

* **cue:** полоса «встреча началась — начать запись?» ([#168](https://github.com/charoiteai/Charoite_audio/issues/168)) ([96a7313](https://github.com/charoiteai/Charoite_audio/commit/96a731388c77df4ce8a5ba52d22fe6d9e69926b4))
* **forget:** забыть встречу целиком — scripts/forget_meeting.py ([#163](https://github.com/charoiteai/Charoite_audio/issues/163)) ([91bad9d](https://github.com/charoiteai/Charoite_audio/commit/91bad9d62d5b898cf9b1d6f5be962cb426ebc0f7))
* **models:** модель диаризации ставится одной командой ([#164](https://github.com/charoiteai/Charoite_audio/issues/164)) ([506406c](https://github.com/charoiteai/Charoite_audio/commit/506406cd147e7d772f567fde6144b0edaeebd418))
* **protocol:** протокол встречи одной командой — в буфер, в файл, для письма ([#166](https://github.com/charoiteai/Charoite_audio/issues/166)) ([d0daec9](https://github.com/charoiteai/Charoite_audio/commit/d0daec97f487439476eaad40e15879b1659e4754))

## [0.38.1](https://github.com/charoiteai/Charoite_audio/compare/v0.38.0...v0.38.1) (2026-07-30)


### Bug Fixes

* **docs:** команды README запускаются через .venv, а не тем питоном, где нет пакетов ([#157](https://github.com/charoiteai/Charoite_audio/issues/157)) ([c4ed6d4](https://github.com/charoiteai/Charoite_audio/commit/c4ed6d423c921d6674f247989806d5e5e60cc662))
* **markers:** страж обезличивания проверяет всё дерево, а не только диф ([#159](https://github.com/charoiteai/Charoite_audio/issues/159)) ([1a04da6](https://github.com/charoiteai/Charoite_audio/commit/1a04da673e78564f5f0e62f8f64cd216abf12bfc))
* **names:** опознанное имя проверяется одинаково с моделью голосов и без неё ([#155](https://github.com/charoiteai/Charoite_audio/issues/155)) ([3ef05e5](https://github.com/charoiteai/Charoite_audio/commit/3ef05e56d716caceb6a14394d91280e3541b3530))
* **privacy:** все четыре тумблера облака решаются в src/privacy.py ([#156](https://github.com/charoiteai/Charoite_audio/issues/156)) ([7fb826f](https://github.com/charoiteai/Charoite_audio/commit/7fb826f2b997f445c384f60356a38f18372c4291))

## [0.38.0](https://github.com/charoiteai/Charoite_audio/compare/v0.37.0...v0.38.0) (2026-07-30)


### Features

* **graph:** досье по темам — сводки поверх ядер с индексом для поиска, инкрементальная пересборка по отпечатку источников, опциональная ревизия облаком ([#150](https://github.com/charoiteai/Charoite_audio/issues/150)) ([fcb7899](https://github.com/charoiteai/Charoite_audio/commit/fcb7899))
* **app:** тумблер «Разрешить облаку править досье» в Настройках ([#152](https://github.com/charoiteai/Charoite_audio/issues/152)) ([06d4782](https://github.com/charoiteai/Charoite_audio/commit/06d4782e4789c3d7019cad322c0ccf2ee3a1e674))
* **tasks:** поручения из минуток доходят до окна задач ([#149](https://github.com/charoiteai/Charoite_audio/issues/149)) ([1143b1b](https://github.com/charoiteai/Charoite_audio/commit/1143b1bf426da020db8a2340b8c79bc4fa99eb64))

## [0.37.0](https://github.com/charoiteai/Charoite_audio/compare/v0.36.0...v0.37.0) (2026-07-29)


### Features

* **graph:** дедупликация копий файлов — в поиске и в ночном цикле ([#145](https://github.com/charoiteai/Charoite_audio/issues/145)) ([770206b](https://github.com/charoiteai/Charoite_audio/commit/770206b8f9db52dbe0b190b8af81efefe7095b42))
* **search:** чанкинг семантики, бюджет контекста, ускорение вчетверо ([#146](https://github.com/charoiteai/Charoite_audio/issues/146)) ([cfdf80d](https://github.com/charoiteai/Charoite_audio/commit/cfdf80d11c33ec84b4ab2d372f4a6929ad5fb0f9))


### Bug Fixes

* kill-switch, потеря встречи при рестарте, нерабочие пресеты en/zh ([#141](https://github.com/charoiteai/Charoite_audio/issues/141)) ([912fbe0](https://github.com/charoiteai/Charoite_audio/commit/912fbe0598d750f0c34c3f0182d0c8890e822ffb))
* аварийное восстановление встречи, заморозки UI, доделанная локализация ([#144](https://github.com/charoiteai/Charoite_audio/issues/144)) ([940877d](https://github.com/charoiteai/Charoite_audio/commit/940877db8451a11da25ffc69714d1655c8587d5a))

## [0.36.0](https://github.com/charoiteai/Charoite_audio/compare/v0.35.0...v0.36.0) (2026-07-28)


### Features

* **chat:** 32K context with matching budgets ([#138](https://github.com/charoiteai/Charoite_audio/issues/138)) ([63f189e](https://github.com/charoiteai/Charoite_audio/commit/63f189ea5fd885efdc4972d7b71c288348be19c9))
* smarter local chat + UI in three languages + English screenshots ([#135](https://github.com/charoiteai/Charoite_audio/issues/135)) ([8bb7978](https://github.com/charoiteai/Charoite_audio/commit/8bb79780e014bfc54c5416ade081314314c3df6c))


### Bug Fixes

* **privacy:** CHAROITE_NO_CLOUD kill-switch alias ([#139](https://github.com/charoiteai/Charoite_audio/issues/139)) ([889c34e](https://github.com/charoiteai/Charoite_audio/commit/889c34e68388fcd870315a4e123bf05cfb15dd63))

## [0.35.0](https://github.com/charoiteai/Charoite_audio/compare/v0.34.0...v0.35.0) (2026-07-28)


### Features

* **i18n:** Chinese face — engine prompts, config preset, README and docs ([#132](https://github.com/charoiteai/Charoite_audio/issues/132)) ([df8db39](https://github.com/charoiteai/Charoite_audio/commit/df8db398a7e2b11ef71ae02d37bbe0e561c2b642))
* **i18n:** every folder documented in three languages + the owl icon returns ([#134](https://github.com/charoiteai/Charoite_audio/issues/134)) ([854cd3c](https://github.com/charoiteai/Charoite_audio/commit/854cd3cfc172e5f7d9eafac054d6fb1977881cb3))

## [0.34.0](https://github.com/charoiteai/Charoite_audio/compare/v0.33.0...v0.34.0) (2026-07-28)


### Features

* brand crystal icons for macOS and iOS + English config preset ([#130](https://github.com/charoiteai/Charoite_audio/issues/130)) ([9e24691](https://github.com/charoiteai/Charoite_audio/commit/9e246917fe51377f1c7bd25dc084ad38979cf6b1))

## [0.33.0](https://github.com/charoiteai/Charoite_audio/compare/v0.32.0...v0.33.0) (2026-07-28)


### Features

* **app:** cloud Claude feed lives inside the hint pane ([#128](https://github.com/charoiteai/Charoite_audio/issues/128)) ([96259e4](https://github.com/charoiteai/Charoite_audio/commit/96259e46449fe5e7cbdeebe7a04d06e5517057c2))

## [0.32.0](https://github.com/charoiteai/Charoite_audio/compare/v0.31.1...v0.32.0) (2026-07-28)


### Features

* **ios:** meetings feed, graph tasks and a Live Activity recording timer ([#126](https://github.com/charoiteai/Charoite_audio/issues/126)) ([2b90f03](https://github.com/charoiteai/Charoite_audio/commit/2b90f030dc99169d13e72bec22676e963f139eb4))

## [0.31.1](https://github.com/charoiteai/Charoite_audio/compare/v0.31.0...v0.31.1) (2026-07-27)


### Bug Fixes

* voice-notes index first letter + cloud guard covers scripts/ ([#115](https://github.com/charoiteai/Charoite_audio/issues/115)) ([ea7e77b](https://github.com/charoiteai/Charoite_audio/commit/ea7e77bd463028827f77a2285cf36ee2d58d2387))

## [0.31.0](https://github.com/charoiteai/Charoite_audio/compare/v0.30.0...v0.31.0) (2026-07-27)


### Features

* iOS folder-picker delivery + outbox queue; nightly Opus review in brief ([#111](https://github.com/charoiteai/Charoite_audio/issues/111)) ([7c0dde1](https://github.com/charoiteai/Charoite_audio/commit/7c0dde11c63427d6d3fe21a02d8d91c99281ade5))

## [0.30.0](https://github.com/charoiteai/Charoite_audio/compare/v0.29.0...v0.30.0) (2026-07-27)


### Features

* iPhone companion v1 skeleton + voice-note routing in import ([#108](https://github.com/charoiteai/Charoite_audio/issues/108)) ([e3dd182](https://github.com/charoiteai/Charoite_audio/commit/e3dd182d301b6f762f9d42fd1cdd08b61d0621bb))

## [0.29.0](https://github.com/charoiteai/Charoite_audio/compare/v0.28.0...v0.29.0) (2026-07-27)


### Features

* merge same-voice diarization shards (no biometrics stored) ([#106](https://github.com/charoiteai/Charoite_audio/issues/106)) ([c588393](https://github.com/charoiteai/Charoite_audio/commit/c588393d9da78b2f616a6e133669c333cbe8d1ef))

## [0.28.0](https://github.com/charoiteai/Charoite_audio/compare/v0.27.0...v0.28.0) (2026-07-27)


### Features

* copy buttons on panes + speaker-name canon from graph + faster first context ([#103](https://github.com/charoiteai/Charoite_audio/issues/103)) ([002d5ef](https://github.com/charoiteai/Charoite_audio/commit/002d5efd33e8101cb5fc06d844f79be06cad686a))

## [0.27.0](https://github.com/charoiteai/Charoite_audio/compare/v0.26.0...v0.27.0) (2026-07-27)


### Features

* **archive:** meeting time in archive folder name («date HH-MM — topic») ([#101](https://github.com/charoiteai/Charoite_audio/issues/101)) ([2587564](https://github.com/charoiteai/Charoite_audio/commit/2587564e1752a62931518d1a438327a04c9dfddd))

## [0.26.0](https://github.com/charoiteai/Charoite_audio/compare/v0.25.0...v0.26.0) (2026-07-27)


### Features

* cloud refinement into the hint card itself + opening archive brief ([#99](https://github.com/charoiteai/Charoite_audio/issues/99)) ([ecfd877](https://github.com/charoiteai/Charoite_audio/commit/ecfd8770a77dda4f6373abf9f51cbc1b7cdb5f84))

## [0.25.0](https://github.com/charoiteai/Charoite_audio/compare/v0.24.0...v0.25.0) (2026-07-27)


### Features

* live meeting context from archive + cloud-refined hints ([#97](https://github.com/charoiteai/Charoite_audio/issues/97)) ([c497d4c](https://github.com/charoiteai/Charoite_audio/commit/c497d4c80251c5ed8c8ee24cafd11e4a006ce5bf))

## [0.24.0](https://github.com/charoiteai/Charoite_audio/compare/v0.23.0...v0.24.0) (2026-07-27)


### Features

* import folder, replacement dictionary, post-meeting hook ([#95](https://github.com/charoiteai/Charoite_audio/issues/95)) ([cfd9d92](https://github.com/charoiteai/Charoite_audio/commit/cfd9d9275c8d4b85558968e3a22d105f3b2909aa))

## [0.23.0](https://github.com/charoiteai/Charoite_audio/compare/v0.22.1...v0.23.0) (2026-07-27)


### Features

* voice diary (⌥⌘J) + one-command meeting import ([#93](https://github.com/charoiteai/Charoite_audio/issues/93)) ([908eb92](https://github.com/charoiteai/Charoite_audio/commit/908eb92b06c43fabe4f66c4c59fffb31092e34f6))

## [0.22.1](https://github.com/charoiteai/Charoite_audio/compare/v0.22.0...v0.22.1) (2026-07-26)


### Bug Fixes

* **app:** canonical rel paths — /var vs /private/var symlink broke index keys ([#90](https://github.com/charoiteai/Charoite_audio/issues/90)) ([440c0e9](https://github.com/charoiteai/Charoite_audio/commit/440c0e96864b1f7131a52217d4367531b669153f))
* **privacy:** облако выключено по умолчанию во всех трёх местах чтения конфига ([#87](https://github.com/charoiteai/Charoite_audio/issues/87)) ([58982a9](https://github.com/charoiteai/Charoite_audio/commit/58982a92d3cfc64a66fe6236b26cbb0f9a092a10))
* **privacy:** облако выключено по умолчанию во всех трёх местах чтения конфига ([#89](https://github.com/charoiteai/Charoite_audio/issues/89)) ([630185a](https://github.com/charoiteai/Charoite_audio/commit/630185ace9efadd8ff24d412458a5554a3f085f5))
* **release:** Charoite.app.zip собирается из кода своего тега, а не из вершины main ([630185a](https://github.com/charoiteai/Charoite_audio/commit/630185ace9efadd8ff24d412458a5554a3f085f5))
* **release:** Charoite.app.zip собирается из кода своего тега, а не из вершины main ([58982a9](https://github.com/charoiteai/Charoite_audio/commit/58982a92d3cfc64a66fe6236b26cbb0f9a092a10))
* **search:** семантика по всему графу, инвалидация индекса, латинский стеммер ([630185a](https://github.com/charoiteai/Charoite_audio/commit/630185ace9efadd8ff24d412458a5554a3f085f5))
* **search:** семантика по всему графу, инвалидация индекса, латинский стеммер ([58982a9](https://github.com/charoiteai/Charoite_audio/commit/58982a92d3cfc64a66fe6236b26cbb0f9a092a10))
* **tier3:** ревизия помечает, но не сливает без явного разрешения — днём и ночью ([630185a](https://github.com/charoiteai/Charoite_audio/commit/630185ace9efadd8ff24d412458a5554a3f085f5))
* **tier3:** ревизия помечает, но не сливает без явного разрешения — днём и ночью ([58982a9](https://github.com/charoiteai/Charoite_audio/commit/58982a92d3cfc64a66fe6236b26cbb0f9a092a10))
* **ui:** подсказка кнопки Claude ведёт к существующему тумблеру ([630185a](https://github.com/charoiteai/Charoite_audio/commit/630185ace9efadd8ff24d412458a5554a3f085f5))
* **ui:** подсказка кнопки Claude ведёт к существующему тумблеру ([58982a9](https://github.com/charoiteai/Charoite_audio/commit/58982a92d3cfc64a66fe6236b26cbb0f9a092a10))

## [0.22.0](https://github.com/charoiteai/Charoite_audio/compare/v0.21.0...v0.22.0) (2026-07-25)


### Features

* **bench:** --demo-en — the English demo loop check (3/3 live) ([#80](https://github.com/charoiteai/Charoite_audio/issues/80)) ([26c7259](https://github.com/charoiteai/Charoite_audio/commit/26c72595abb9fbec2f14dd93376e51a719cf7a70))

## [0.21.0](https://github.com/charoiteai/Charoite_audio/compare/v0.20.0...v0.21.0) (2026-07-25)


### Features

* **app:** tasks grouped by source file ([#78](https://github.com/charoiteai/Charoite_audio/issues/78)) ([b130b7a](https://github.com/charoiteai/Charoite_audio/commit/b130b7ab2d1005ebb129954859faf711b3139d1e))

## [0.20.0](https://github.com/charoiteai/Charoite_audio/compare/v0.19.1...v0.20.0) (2026-07-25)


### Features

* **bench:** --demo mode — verify the RAG loop before any meeting ([#75](https://github.com/charoiteai/Charoite_audio/issues/75)) ([626358d](https://github.com/charoiteai/Charoite_audio/commit/626358dbe7aaa51353279207796c46ff7c755c65))

## [0.19.1](https://github.com/charoiteai/Charoite_audio/compare/v0.19.0...v0.19.1) (2026-07-25)


### Bug Fixes

* **ci:** release-app fires after release-please via workflow_run ([#72](https://github.com/charoiteai/Charoite_audio/issues/72)) ([86a8015](https://github.com/charoiteai/Charoite_audio/commit/86a80153cbe5789a8790b035281c7a63e0445143))

## [0.19.0](https://github.com/charoiteai/Charoite_audio/compare/v0.18.0...v0.19.0) (2026-07-25)


### Features

* **app:** semantic index size in the Settings check ([#70](https://github.com/charoiteai/Charoite_audio/issues/70)) ([798400a](https://github.com/charoiteai/Charoite_audio/commit/798400a7ff7f7956ecc002346d0c707a5dff23f2))

## [0.18.0](https://github.com/charoiteai/Charoite_audio/compare/v0.17.0...v0.18.0) (2026-07-25)


### Features

* English search stemming + English demo graph with e2e tests ([#67](https://github.com/charoiteai/Charoite_audio/issues/67)) ([bc6212c](https://github.com/charoiteai/Charoite_audio/commit/bc6212c0177d51574d37c4f77096612be67af09b))

## [0.17.0](https://github.com/charoiteai/Charoite_audio/compare/v0.16.0...v0.17.0) (2026-07-25)


### Features

* **app:** archive answer history survives restarts ([#65](https://github.com/charoiteai/Charoite_audio/issues/65)) ([6a3be7d](https://github.com/charoiteai/Charoite_audio/commit/6a3be7dfe80d5997f57d8a17f6721079919f8c94))

## [0.16.0](https://github.com/charoiteai/Charoite_audio/compare/v0.15.0...v0.16.0) (2026-07-25)


### Features

* English graph node content (phase 2) — values only, stable contract ([#63](https://github.com/charoiteai/Charoite_audio/issues/63)) ([048fcc0](https://github.com/charoiteai/Charoite_audio/commit/048fcc064446ed090cc55f5d0e3a3c91acb90341))

## [0.15.0](https://github.com/charoiteai/Charoite_audio/compare/v0.14.1...v0.15.0) (2026-07-25)


### Features

* English meeting documents (phase 1) — sufler.language: en ([#61](https://github.com/charoiteai/Charoite_audio/issues/61)) ([bc2170b](https://github.com/charoiteai/Charoite_audio/commit/bc2170bd3a32ac098bbc7df9fa58c131cafb18af))

## [0.14.1](https://github.com/charoiteai/Charoite_audio/compare/v0.14.0...v0.14.1) (2026-07-25)


### Bug Fixes

* **app:** dictation auto-stop after 10 minutes ([#57](https://github.com/charoiteai/Charoite_audio/issues/57)) ([ef903fa](https://github.com/charoiteai/Charoite_audio/commit/ef903fa41f8b8985f2fd5b7e0f8a6e897c389657))

## [0.14.0](https://github.com/charoiteai/Charoite_audio/compare/v0.13.1...v0.14.0) (2026-07-25)


### Features

* **app:** night cycle toggle in Settings ([#54](https://github.com/charoiteai/Charoite_audio/issues/54)) ([7a8bf16](https://github.com/charoiteai/Charoite_audio/commit/7a8bf16a9e939de96f670b75e817cdef6bf45561))

## [0.13.1](https://github.com/charoiteai/Charoite_audio/compare/v0.13.0...v0.13.1) (2026-07-25)


### Bug Fixes

* **app:** bundle version from the latest git tag ([#51](https://github.com/charoiteai/Charoite_audio/issues/51)) ([cb129f0](https://github.com/charoiteai/Charoite_audio/commit/cb129f080188e1b32f93123dcfd57b240e322679))

## [0.13.0](https://github.com/charoiteai/Charoite_audio/compare/v0.12.0...v0.13.0) (2026-07-25)


### Features

* **scripts:** doctor.py — one-command install diagnosis ([#47](https://github.com/charoiteai/Charoite_audio/issues/47)) ([97e184a](https://github.com/charoiteai/Charoite_audio/commit/97e184af585a40f56edbe0ff758d354579c63cf2))

## [0.12.0](https://github.com/charoiteai/Charoite_audio/compare/v0.11.0...v0.12.0) (2026-07-25)


### Features

* **app:** bge-m3 check in Settings + first package tests ([#45](https://github.com/charoiteai/Charoite_audio/issues/45)) ([3861f8f](https://github.com/charoiteai/Charoite_audio/commit/3861f8f7cfd5ebd6f681f7c72516a8d7d763a85a))

## [0.11.0](https://github.com/charoiteai/Charoite_audio/compare/v0.10.0...v0.11.0) (2026-07-25)


### Features

* **app:** calendar brief — one-click prep for the next meeting (opt-in) ([#43](https://github.com/charoiteai/Charoite_audio/issues/43)) ([19d5cb6](https://github.com/charoiteai/Charoite_audio/commit/19d5cb6cb344fadfbbd42433e4f68827acef958c))

## [0.10.0](https://github.com/charoiteai/Charoite_audio/compare/v0.9.0...v0.10.0) (2026-07-25)


### Features

* custom minutes template + copy-all-open-tasks + bge-m3 RAM note ([#41](https://github.com/charoiteai/Charoite_audio/issues/41)) ([04aac8f](https://github.com/charoiteai/Charoite_audio/commit/04aac8fe9d9581066e52f6f9b37c47d7f2732704))

## [0.9.0](https://github.com/charoiteai/Charoite_audio/compare/v0.8.0...v0.9.0) (2026-07-25)


### Features

* **app:** streaming archive answers + live model list ([#39](https://github.com/charoiteai/Charoite_audio/issues/39)) ([8023572](https://github.com/charoiteai/Charoite_audio/commit/8023572d3d75d00c8b01e628f2a0179a7744227a))

## [0.8.0](https://github.com/charoiteai/Charoite_audio/compare/v0.7.0...v0.8.0) (2026-07-25)


### Features

* **app:** semantic layer in the built-in search (bge-m3 + RRF) ([#37](https://github.com/charoiteai/Charoite_audio/issues/37)) ([7cd0e47](https://github.com/charoiteai/Charoite_audio/commit/7cd0e47b52795b74b2f309b9c33f86817a4e2bc9))

## [0.7.0](https://github.com/charoiteai/Charoite_audio/compare/v0.6.0...v0.7.0) (2026-07-25)


### Features

* improvement cycle — 12 UX/bug/docs/feature upgrades ([#35](https://github.com/charoiteai/Charoite_audio/issues/35)) ([7c6d75d](https://github.com/charoiteai/Charoite_audio/commit/7c6d75daddc75e216fdbad180dbd5c41cec20e49))

## [0.6.0](https://github.com/charoiteai/Charoite_audio/compare/v0.5.0...v0.6.0) (2026-07-24)


### Features

* **search:** archive search v2 — ranking, honesty gate, clickable sources ([#33](https://github.com/charoiteai/Charoite_audio/issues/33)) ([92d2084](https://github.com/charoiteai/Charoite_audio/commit/92d20844912b185bce988b28fb720cf261c0a4db))

## [0.5.0](https://github.com/charoiteai/Charoite_audio/compare/v0.4.0...v0.5.0) (2026-07-24)


### Features

* **app:** native macOS app — SwiftUI shell over the daemon ([#31](https://github.com/charoiteai/Charoite_audio/issues/31)) ([59c38c4](https://github.com/charoiteai/Charoite_audio/commit/59c38c4250bf9ca49cd218e4841e3f61b713fb5c))

## [0.4.0](https://github.com/charoiteai/Charoite_audio/compare/v0.3.0...v0.4.0) (2026-07-24)


### Features

* **sleep:** morning brief + memory bench + unified nightly loop ([#29](https://github.com/charoiteai/Charoite_audio/issues/29)) ([58e9c07](https://github.com/charoiteai/Charoite_audio/commit/58e9c07d3b8888dfcb31855e98b55b6e76b494ab))

## [0.3.0](https://github.com/charoiteai/Charoite_audio/compare/v0.2.0...v0.3.0) (2026-07-24)


### Features

* **brief:** auto-brief from the archive at meeting start ([#27](https://github.com/charoiteai/Charoite_audio/issues/27)) ([7154e0e](https://github.com/charoiteai/Charoite_audio/commit/7154e0e00a1d995c783669f38e6b76d4bc762f26))

## [0.2.0](https://github.com/charoiteai/Charoite_audio/compare/v0.1.3...v0.2.0) (2026-07-24)


### Features

* **nli:** semantic thesis dedup via local NLI + honest instant prompt ([#23](https://github.com/charoiteai/Charoite_audio/issues/23)) ([559416e](https://github.com/charoiteai/Charoite_audio/commit/559416eca1842e9d6c118d08a80f5db222400540))
* **tier3:** automatic core revision everywhere, cautious mode ([#25](https://github.com/charoiteai/Charoite_audio/issues/25)) ([57f1eb6](https://github.com/charoiteai/Charoite_audio/commit/57f1eb6a94a817ae7e4456803ef45d44524ecd7d))
* **tier3:** core revision tool — duplicates and nestings via bge-m3 + NLI ([#24](https://github.com/charoiteai/Charoite_audio/issues/24)) ([5131e29](https://github.com/charoiteai/Charoite_audio/commit/5131e29386a5e17fab210ccc6e0ae0f2b0b4a87b))


### Bug Fixes

* **cloud:** cloud panel no longer invents agenda from prompt hardcode ([#20](https://github.com/charoiteai/Charoite_audio/issues/20)) ([1ddbeb2](https://github.com/charoiteai/Charoite_audio/commit/1ddbeb236c8a2170601fffdf1b2ceb54325883b4))
* **graph:** core provenance survives paraphrasing — fuzzy anchor to transcript ([#22](https://github.com/charoiteai/Charoite_audio/issues/22)) ([27e4fad](https://github.com/charoiteai/Charoite_audio/commit/27e4fadb7a4dd02474b70f24c59b3d3e15558e3c))

## [0.1.3](https://github.com/charoiteai/Charoite_audio/compare/v0.1.2...v0.1.3) (2026-07-23)


### Bug Fixes

* граф не обновлялся — модель уходила думать и обрывала JSON ([#10](https://github.com/charoiteai/Charoite_audio/issues/10)) ([e47af9f](https://github.com/charoiteai/Charoite_audio/commit/e47af9fff7a0931097b0f4e3ab1807e4274980b4))
* детекция вопросов — ловим «?» в любом месте, спорное решает модель ([#11](https://github.com/charoiteai/Charoite_audio/issues/11)) ([f147b85](https://github.com/charoiteai/Charoite_audio/commit/f147b855b1b3f83e29f5a81cbb0b44cb5de057b4))
* имя проекта из содержания, неоднозначные имена, пометка NOISE ([#12](https://github.com/charoiteai/Charoite_audio/issues/12)) ([0b06c24](https://github.com/charoiteai/Charoite_audio/commit/0b06c24ff340590023d30d6609b9ddedcd8ab06e))

## [0.1.2] - 2026-07-22

### Added

- **Speaker names survive the post-meeting rebuild.** The daemon now hands the
  rebuild what it learned during the meeting (a sidecar with the live speaker
  count and recognised names); the rebuild maps those names onto its own
  clusters **by time**, because the two clusterings are independent and matching
  them by label would attach a name to the wrong person.
- **Fewer phantom speakers.** The live speaker count is passed to the offline
  clustering as a hint instead of letting it decide freely — in a real meeting
  auto mode produced 14 "people" where the live pass had heard 8.
- **Provenance in the knowledge graph.** Each chronicle entry now records who
  said it, when, and the exact quote. The quote is verified against the
  transcript before writing: models readily invent plausible wording, and an
  invented quote in a graph is worse than none.
- **Déjà vu matches by meaning.** Recurring topics are now found via embeddings
  instead of comparing word stems, which could not connect "we cut the GPU
  funding" to the topic "GPU budget". The threshold is relative to the median,
  since bi-encoder scores sit in a narrow band.

### Fixed

- **Minutes and summaries no longer sprawl.** They were running 2-3× longer than
  a document meant to be read in a minute. Length is now enforced in code rather
  than asked for in the prompt — models do not count their own output reliably.
- **Prompts follow current guidance**: data is delimited from instructions, rules
  are phrased positively ("write it this way") instead of stacked negations, and
  the task format carries one worked example.
- Embedding calls time out in 20s instead of 120s, so a busy backend cannot stall
  the déjà vu loop.
- The auto-hint loop no longer dies silently on an unexpected error.

## [0.1.1] - 2026-07-22

### Fixed

- **Explicit context window (`num_ctx`) for every LLM call.** Graph extraction,
  the post-meeting debrief and the MCP minutes tool were calling Ollama without
  it, so the model loaded with the (very large) context from its Modelfile,
  bloating the KV cache and swapping on 16–32 GB machines.
- **Minutes no longer pull a second heavy model.** The MCP minutes tool had a
  hardcoded 17 GB model that could not run alongside the resident one on 16 GB;
  it now uses the model from the config.
- **Speaker naming: "the name is a vocative, not the speaker".** The guard that
  prevents *"Sam, what do you think?"* from labelling the **current** speaker as
  Sam compared against a line format that never matches the transcript tail, so
  it never fired.
- **Name parsing no longer drops every name.** A greedy `{...}` match glued two
  JSON objects together and failed to parse; the last flat object is used now.
- **Summary history takes the newest events.** The per-topic chronicle is written
  newest-first, so taking the last three entries fed the summary the *oldest*
  context instead of what happened most recently.

## [0.1.0] - 2026-07-21

Initial public release. A fully local AI meeting assistant for macOS on Apple
Silicon — audio, transcription, diarization and LLM summaries all run on your
machine. Nothing leaves the Mac by default.

### Added

- **Fully local pipeline.** Speech-to-text (GigaAM via ONNX), diarization
  (ERes2Net embeddings) and summaries/graph (Qwen via Ollama) run on-device.
  No cloud, no telemetry, no accounts.
- **Speaker diarization that ships.** Live `Speaker 1/2/…` labels during the
  meeting, plus an offline re-pass over the full recording afterwards for clean
  per-speaker paragraphs. Names are filled in only when someone introduces
  themselves — never guessed.
- **Self-updating knowledge graph.** Meetings become episodes; people, systems
  and decisions become nodes; recurring topics become "Cores" with status and
  history. During a meeting Charoite surfaces past context: *"⏮ this was
  discussed on <date>, status was …"*.
- **Layered output per meeting.** One-minute Summary (with links to what changed
  since previous meetings) → Minutes → Debrief → full Transcript. Read as deep
  as you need.
- **Real-time assistance.** Instant local answer when the other side asks you a
  question (⚡), auto-theses, live draft minutes, voice notes and dictation.
- **Optional cloud layer.** A deeper post-meeting analysis via an external
  provider exists in the code but is **off by default** and clearly documented.
  Leave it off and the product stays 100% offline.
- **Privacy by architecture.** All network calls go to `localhost` only; voice
  embeddings used to tell speakers apart live in RAM for the duration of the
  meeting and are never written to disk. Verifiable with Wireshark or LuLu.
- **Explicit model context sizing** (`num_ctx`) across LLM calls to keep the
  local KV-cache small and inference fast on 16–32 GB machines.

### Requirements

- macOS 14+ on Apple Silicon (M1 or newer), 16 GB+ unified memory (32 GB ideal),
  Ollama with the documented models pulled.

### Known limitations

- Terminal / command-line workflow for now; a one-click macOS app is planned.
- Prompts are Russian-first; English prompts for a wider audience are on the
  roadmap.
- Cross-meeting voice recognition (binding a voice to a person node
  automatically) is not implemented yet.

[0.1.0]: https://github.com/charoiteai/Charoite_audio/releases/tag/v0.1.0
