# Раскладка кода Чароита (генерируется `scripts/layout_map.py`, руками не править)

Источник истины — `docs/design/layout.json`; гейт — `tests/test_import_boundaries.py`. Снимок allowlist: 2026-09-20T17:26Z (момент последнего `--regen`; версия файла — git). Модулей 138.

## Слои и направление стрелок

Таблица брифа владельца 19.09, слой core расколот на base и runtime (№365); правка слоя — только поправкой с обоснованием ниже: перенос слоя одной строкой без причины легализовал бы ребро молча.

- **base** (зависит от: —; модулей 19): `charoite_graph.address_policy`, `charoite_graph.embed_door`, `charoite_graph.frontmatter`, `charoite_graph.model_seam`, `charoite_graph.net`, `charoite_graph.notices`, `charoite_graph.own_network`, `charoite_graph.redirects`, `charoite_graph.safe_write`, `dossier_telemetry`, `exit_codes`, `feed_contract`, `file_locks`, `jsonl_log`, `media_meta`, `once`, `task_line`, `threads`, `vocabulary`
- **runtime** (зависит от: base; модулей 8): `charoite_paths`, `config_loader`, `deps`, `foreign_python`, `live_gate`, `machine_power`, `privacy`, `scratch_files`
- **llm** (зависит от: base, runtime; модулей 8): `cancellable_http`, `decision_gate`, `external_digest`, `llm`, `llm_health`, `model_lease`, `model_ledger`, `nli`
- **graph** (зависит от: base; модулей 20): `charoite_graph`, `charoite_graph.cli`, `charoite_graph.dossier`, `charoite_graph.dossier_compaction`, `charoite_graph.graph_names`, `charoite_graph.graph_nodes`, `charoite_graph.graph_projection`, `charoite_graph.graph_schema`, `charoite_graph.graph_search`, `charoite_graph.owner_ledger`, `charoite_graph.owner_profile`, `charoite_graph.patterns`, `charoite_graph.ppr`, `charoite_graph.proactive`, `charoite_graph.proactive_ops`, `charoite_graph.temporal_ledger`, `charoite_graph.text_norm`, `charoite_schema`, `graph_links`, `tier3`
- **cloud** (зависит от: base, runtime; модулей 6): `cloud`, `night_cloud`, `pii_fake`, `pii_fake_pool`, `pii_mask`, `pii_ner`
- **audio** (зависит от: base, runtime; модулей 13): `audio`, `channel_labels`, `diarize`, `diarize_live`, `diarize_nemotron`, `frame_drops`, `live_nemotron`, `owner_voice`, `sherpa_config`, `speech_gate`, `stt`, `stt_runtime`, `voice_pitch`
- **meeting** (зависит от: base, runtime, llm, graph, cloud, audio; модулей 46): `action_items`, `autostop`, `busy_signals`, `channel_trace`, `cloud_door`, `debrief_pipeline`, `debrief_refinement`, `dossier_compaction_runner`, `dossier_incremental`, `fact_check`, `graph_updater`, `graphs`, `grounded_feed`, `grounded_feed.accepted_source`, `grounded_feed.actor_core`, `grounded_feed.bridge`, `grounded_feed.events`, `grounded_feed.export`, `grounded_feed.local_runner`, `grounded_feed.publish`, `grounded_feed.render`, `grounded_feed.runtime`, `grounded_feed.semantic`, `grounded_feed.session`, `grounded_feed.source_actor`, `grounded_feed.thread`, `hint_guard`, `install_profile`, `lexicon`, `live_feed`, `live_sidecar`, `meeting_archive`, `meeting_processing`, `meeting_source`, `meeting_stamp`, `meeting_tail`, `meeting_thread`, `name_fixes`, `question_filter`, `rebuild_transcript`, `retro_fill`, `review_bridge`, `speaker_names`, `thesis_rules`, `transcript`, `transcript_origin`
- **app** (зависит от: base, runtime, llm, graph, cloud, audio, meeting; модулей 18): `brain`, `charoite_voice`, `charoite_voice.config`, `charoite_voice.duplex`, `charoite_voice.engine`, `charoite_voice.evidence`, `charoite_voice.llm_client`, `charoite_voice.meeting`, `charoite_voice.tts`, `charoite_voice.web_search`, `daemon`, `dictate`, `dictate_note`, `main`, `mcp_server`, `transcribe_file`, `voice`, `voice_memos_bridge`

## Слой окружения и слои без него

Слой окружения — runtime (там канон корней `src/charoite_paths.py`). Модуль слоя без окружения не импортирует его и не касается окружения ни одной формой области `layer` таблицы ROOT_SHAPES: any_env, home, any_file, sys_path, dynamic_import.

- **base**: слою base окружение не дано (allowed: —): путь приходит параметром — его собирает вызывающий из слоя, которому виден runtime (runtime, llm, cloud, audio, meeting, app)
- **graph**: слою graph окружение не дано (allowed: base): путь приходит параметром — его собирает вызывающий из слоя, которому виден runtime (meeting, app)

## Пакет поиска по графу — замыкание входов `charoite_graph.cli`, `charoite_graph.dossier_compaction`, `charoite_graph.embed_door`, `charoite_graph.graph_projection`, `charoite_graph.graph_search`, `charoite_graph.owner_ledger`, `charoite_graph.owner_profile`, `charoite_graph.patterns`, `charoite_graph.proactive`, `charoite_graph.proactive_ops`, `charoite_graph.temporal_ledger`

Ставится без приложения: модули ниже и только они; проба — `tests/test_entry_points_contract.py`.

Модулей 26: `charoite_graph`, `charoite_graph.address_policy`, `charoite_graph.cli`, `charoite_graph.dossier`, `charoite_graph.dossier_compaction`, `charoite_graph.embed_door`, `charoite_graph.frontmatter`, `charoite_graph.graph_names`, `charoite_graph.graph_nodes`, `charoite_graph.graph_projection`, `charoite_graph.graph_schema`, `charoite_graph.graph_search`, `charoite_graph.model_seam`, `charoite_graph.net`, `charoite_graph.notices`, `charoite_graph.own_network`, `charoite_graph.owner_ledger`, `charoite_graph.owner_profile`, `charoite_graph.patterns`, `charoite_graph.ppr`, `charoite_graph.proactive`, `charoite_graph.proactive_ops`, `charoite_graph.redirects`, `charoite_graph.safe_write`, `charoite_graph.temporal_ledger`, `charoite_graph.text_norm`

## Поправки к таблице брифа (с обоснованием)

- `charoite_graph.address_policy` → base: политика адреса модели (№522): одна функция guard_model_url для фабрики векторизатора пакета и privacy._guarded_url, только stdlib и net; читают privacy (слой runtime) и дверь векторов пакета
- `charoite_graph.embed_door` → base: дверь векторов в пакете: тянет только model_seam и notices; в graph дала бы ребро llm → graph (llm импортирует её формой import charoite_graph.embed_door as …, без ребра на узел пакета)
- `charoite_graph.model_seam` → base: шов способности: тип векторизатора нужен обоим берегам — и слою моделей, который его строит, и графу, который его получает. В llm он дал бы графу импорт ради аннотации, то есть ровно то ребро, которое шов снимает (гейт считает импорты обходом всего дерева, включая TYPE_CHECKING). Зависимостей нет: модуль читает и doctor.py, обязанный работать до установки пакетов (№321, кусок 2а)
- `charoite_graph.net` → base: транспорт к адресу на этой машине мимо прокси (№525): is_loopback_host и open_url, только stdlib; читают privacy (слой runtime, правило proxies_for для requests) и дверь векторов пакета
- `charoite_graph.notices` → base: реестр «сказать один раз» на экземпляре для двери пакета, только stdlib; вторая реализация рядом с once до №524
- `charoite_graph.own_network` → base: предикат «своя сеть» явным списком сетей (№522): один на политику адреса (открытый http можно?) и транспорт net/privacy (мимо прокси?), только stdlib
- `charoite_paths` → runtime: корни данных и кода; машинный замер: на импорте из репозитория не тянет ничего (коды выхода дверь точки входа берёт лениво, на отказе — №340), а импортируют его модули всех слоёв. Слой app достался от брифа и делал нарушением каждый импорт в него; перенос вниз снимает все такие рёбра allowlist и не создаёт ни одного нового (№321, фаза 3)
- `charoite_schema` → graph: значение схемы хранилища (№422): имена папок и разделов читают модули графа, модуль тянет только stdlib и класс схемы из пакета графа; окружения не знает
- `decision_gate` → llm: ONNX-гейт «будить ли модель»: NLI zero-shot или обученная голова; читают daemon (тень ⚡) и scripts/gate_bench.py
- `deps` → runtime: рецепт про интерпретатор и .venv; ничего из репо не импортирует
- `external_digest` → llm: разбиение длинной речи на фрагменты и сборка документов через клиент модели без доступа к хранилищу
- `fact_check` → meeting: сверка якорей документа со стенограммой; ничего из репо не импортирует, читают daemon, main, rebuild_transcript
- `foreign_python` → runtime: дверь «скрипт продукта под чужим интерпретатором» (№473): чистое окружение ребёнка по рецепту пробы готовности и исход значением; долгий ребёнок с протоколом строками — spawn_stream (№478); из репо тянет exit_codes и threads (base), зовут его audio (diarize_nemotron, live_nemotron)
- `graph_updater` → meeting: до разреза (№322) целиком встречный: встречная и графовая половины в одном файле
- `graphs` → meeting: дверь окружения графа (№365): собирает каталог кэша векторов и ночное окно из корня данных, замка демона и конфига — то есть читает runtime, которого слою graph не дано. В graph она делала бы окружение частью пакета поиска; читают её meeting и app
- `install_profile` → meeting: бриф ставит в app, но по коду это предикат над конфигом, импортирующий graphs; читают graph_updater и rebuild_transcript — до фазы 3 (№321: flag() в config_loader) держим в meeting
- `jsonl_log` → base: дописываемый журнал JSON-строк в logs/ с починкой оборванной строки (№807): писатель и читатель одни на проект — журнал вызовов модели (model_ledger, llm) и база бенча памяти (scripts/memory_bench). Только stdlib; в llm он закрыл бы журнал бенчу от слоёв ниже
- `media_meta` → base: разбор контейнеров mp4/caf/wav ради момента записи; ничего из репо не импортирует
- `meeting_tail` → meeting: граница конца звонка (№733): делит сегменты стенограммы на разговор и хвост после звонка. Импортов из репозитория нет, только stdlib; единственный потребитель — rebuild_transcript (meeting). В base модуль открылся бы всем слоям, хотя решение о хвосте — предметное правило встречи
- `model_ledger` → llm: журнал вызовов модели по потребителям (№807): строку пишет транспорт llm.py из своих швов (_open_stream, _post_busy), метку потребителя ставят демон и разбор графа — слой транспорта, рядом с арендой model_lease; сам зовёт только runtime и base (charoite_paths, config_loader — выключатель из конфига корня, jsonl_log, once).
- `nli` → llm: ONNX-инференс NLI-модели; читают tier3, daemon и scripts/doctor.py (годность — refusal(), проба — judge())
- `once` → base: общий реестр «уже сказали» на процесс: ключ (пространство, смысл), только stdlib. Зовут его llm (llm, model_lease; llm передаёт его двери векторов значением), meeting (graphs) и scripts/import_meeting — реестр в llm дал бы ребро base → llm
- `task_line` → base: грамматика строки поручения (№366): статус чекбокса и пометка контроля задач; читают action_items и review_bridge (meeting), fix_action_items и meeting_archive — источник саммари без учёта после встречи, without_statuses (№392); ничего из репо не импортирует
- `threads` → base: шов потоков продукта: поток — сам threading.Thread/Timer, реестр — метаданные при потоке (роль и причина detached). Импортов из репозитория нет, только stdlib; зовут его app (daemon, main, dictate), audio, llm и meeting. В app он дал бы ребро base → app: реестр обязан быть ниже всех, кто заводит поток
- `tier3` → graph: ревизия ядер графа: bge-m3 и NLI приходят через шов model_seam, ночное окно — параметром may_continue, у приложения его собирает одна дверь graphs.revise_cores (№365); корня данных и замка демона модуль не знает — граф, не облако
- `vocabulary` → base: декларативные замены из config.yaml; читают stt (audio) и import_meeting — в meeting дал бы ребро audio → meeting

## Корень выводит один модуль — объявленные исключения

Канон: `src/charoite_paths.py`. Область правила: `src/`, `scripts/`.

- `scripts/layout_map.py`, форма «file»: сам гейт раскладки: строка вычисляет корень РЕПОЗИТОРИЯ — две ступени вверх от scripts/layout_map.py, из него берутся src/, docs/design/layout.json и карта; sys.path она не трогает. Канон в этот момент недостижим: чтобы импортировать src/charoite_paths.py, надо сперва тем же подъёмом от __file__ положить src/ в sys.path — эта строка и есть такой подъём, сделанный до всякого канона. Цепочка ведёт к корню КОДА (src/, docs/design/layout.json), данных он не касается (№338)
- `scripts/restore.py`, форма «file»: шаблон отката одного прогона: он живёт в каталоге прогона вместе с run.json и копиями файлов, поэтому __file__ здесь — единственный способ найти прогон. Канон корней по замыслу недостижим: откат идёт системным python3 из снимка, даже когда репозиторий уже другой (№998)
- `src/deps.py`, форма «file»: рецепт про интерпретатор: по своему докстрингу не может импортировать ничего, иначе упадёт первым — в том числе канон путей. Цепочка ведёт к .venv, то есть к корню КОДА, а не данных (обе головы круга №321)

## Рёбра против стрелок (allowlist с карточками на снятие)

Рёбра на момент снимка пишет `--regen` по замеру, руками их не считают; карточка — решение человека: где ребро снимается.

Всего 3.

- `audio` (audio) → `meeting_stamp` (meeting) — №322
- `channel_labels` (audio) → `speaker_names` (meeting) — №322
- `diarize` (audio) → `llm` (llm) — №322 (LLM.complete для имён спикеров — вызов точки входа)

## Долг по карточкам (производная: рёбра против стрелок, входы без пробы, литералы имён)

Нигде не хранится и ничего не останавливает: долг снимает карточка, карта его только показывает.

- №322 — 3: ребро `audio` → `meeting_stamp`; ребро `channel_labels` → `speaker_names`; ребро `diarize` → `llm`
- №364 — 10: вход `app/make_app.sh` без пробы; вход `app/stage_code.sh` без пробы; вход `scripts/build_app_icon.sh` без пробы; вход `scripts/build_embedded_python.sh` без пробы; вход `scripts/layout_map.py` без пробы; вход `scripts/make_dmg.sh` без пробы; вход `scripts/nightly.sh` без пробы; вход `scripts/notarize.sh` без пробы; вход `scripts/preflight.sh` без пробы; вход `src/mcp_server.py` без пробы
- №793 — 1: вход `scripts/build_fake_pool.py` без пробы

## Точки входа — исполняемые файлы (кто зовёт из кода)

Ручная точка входа — исполняемый файл, которого из кода репозитория никто не зовёт: запускает человек или внешний конфиг; обоснование обязательно, и пометку гейт снимает, как только файл начинает звать код.

- `app/make_app.sh` ← .github/workflows/release-app.yml, .github/workflows/swift-tests.yml, scripts/doctor.py, scripts/make_dmg.sh; не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `app/stage_code.sh` ← app/make_app.sh; не запускается: shell-скрипт: пробника нет; поведение держит test_install_engine (дерево бандла из него же); снимет №364 (проба вместо none)
- `scripts/bench_extract.py` ← ручной запуск: бенчмарк извлечения, ручной прогон; проба help
- `scripts/bench_models.py` ← ручной запуск: бенчмарк моделей, ручной прогон; проба help
- `scripts/bench_task_reviser.py` ← ручной запуск: замер ревизора поручений на синтетическом наборе (№998), ручной прогон на живой модели; проба help
- `scripts/build_app_icon.sh` ← ручной запуск: сборка иконки приложения руками; не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `scripts/build_embedded_python.sh` ← .github/workflows/release-app.yml, app/make_app.sh; не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `scripts/build_fake_pool.py` ← ручной запуск: сборка пула подставных имён маски (№793) руками, вывод в src/pii_fake_pool.py; не запускается: без аргументов: печатает модуль пула в stdout; поведение держит test_every_pool_word_declines; снимет №793 (сборщик пула подставных имён)
- `scripts/check_private_markers.py` ← .github/workflows/supply-chain.yml, .pre-commit-config.yaml, scripts/preflight.sh; проба help
- `scripts/check_test_assertions.py` ← .github/workflows/ci.yml, .pre-commit-config.yaml; проба help
- `scripts/cloud_review.py` ← src/graph_updater.py; проба help
- `scripts/decision_evidence_audit.py` ← ручной запуск: проверка цитат и истории решений в экспортированных записях, ручной прогон; проба help
- `scripts/dedup_archive.py` ← ручной запуск: разовая уборка дублей архива руками; проба help
- `scripts/dedup_graph.py` ← scripts/nightly.sh; проба help
- `scripts/diar_bench.py` ← ручной запуск: бенчмарк диаризации, ручной прогон; проба help
- `scripts/doctor.py` ← scripts/install_engine.py, src/deps.py, src/rebuild_transcript.py; проба help
- `scripts/fix_action_items.py` ← ручной запуск: разовая починка поручений руками; проба help
- `scripts/forget_meeting.py` ← app/Sources/CharoiteApp/Services/MeetingActionsService.swift; проба help
- `scripts/gate_bench.py` ← ручной запуск: замер решающего гейта, ручной прогон; проба help
- `scripts/get_models.py` ← app/Sources/CharoiteApp/Services/ModelPullService.swift, scripts/diar_bench.py, scripts/doctor.py, src/diarize_live.py, src/speech_gate.py, src/stt.py; проба help
- `scripts/graph_doctor.py` ← scripts/nightly.sh; проба help
- `scripts/graph_search_index.py` ← scripts/nightly.sh; проба help
- `scripts/import_meeting.py` ← app/Sources/CharoiteApp/Services/ImportService.swift, scripts/doctor.py, src/daemon.py; проба help+refuse
- `scripts/install_engine.py` ← .github/workflows/swift-tests.yml, app/Sources/CharoiteApp/Models/ConfigEditCheck.swift, app/Sources/CharoiteApp/Services/NemotronEngineService.swift, scripts/lock_runtime_deps.py, src/diarize_nemotron.py; проба help+refuse
- `scripts/layout_map.py` ← .github/workflows/ci.yml, scripts/preflight.sh; не запускается: режимы руками, --help нет — голый запуск пишет карту; снимет №364 (проба вместо none)
- `scripts/lock_runtime_deps.py` ← scripts/build_embedded_python.sh, scripts/install_engine.py; проба help
- `scripts/make_dmg.sh` ← .github/workflows/release-app.yml; не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `scripts/memory_bench.py` ← scripts/doctor.py, scripts/nightly.sh; проба help
- `scripts/memory_case_suite.py` ← ручной запуск: валидация и экспорт учебных вопросов памяти, ручной прогон; проба help
- `scripts/memory_v3_bench.py` ← ручной запуск: синтетический 12-месячный калибровочный бенчмарк Memory v3 (dev/held_out и SLA-гейт), ручной прогон; проба help
- `scripts/merge_graphs.py` ← ручной запуск: слияние графов руками; проба help
- `scripts/migrate_placeholders.py` ← ручной запуск: разовая миграция заглушек руками; проба help
- `scripts/morning_brief.py` ← scripts/nightly.sh; проба help
- `scripts/mutate_check.py` ← .github/workflows/nightly.yml, scripts/preflight.sh; проба help+refuse
- `scripts/nemotron_shadow_check.py` ← ручной запуск: сверка журнала тени Nemotron с финальной разметкой, ручной прогон (№478 B); проба help
- `scripts/nemotron_shadow_replay.py` ← ручной запуск: прогон записи через тень Nemotron без звонка, ручной прогон (№478 B); проба help+refuse
- `scripts/night_gate.py` ← scripts/nightly.sh; проба help
- `scripts/nightly.sh` ← app/Sources/CharoiteApp/Services/NightlyAgent.swift, app/Sources/CharoiteApp/Services/NightlyStatusService.swift, app/Sources/CharoiteApp/Views/Settings/SettingsView.swift; не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `scripts/nightly_claude_cores.py` ← scripts/nightly.sh; проба help
- `scripts/nightly_dossier.py` ← scripts/forget_meeting.py, scripts/nightly.sh; проба help
- `scripts/nightly_dossier_review.py` ← scripts/nightly.sh; проба help
- `scripts/notarize.sh` ← .github/workflows/release-app.yml; не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `scripts/preflight.sh` ← ручной запуск: приёмка перед кругом голов и чужой работы — ручной запуск (№339); не запускается: shell-скрипт: пробника нет; снимет №364 (проба вместо none)
- `scripts/proactive_shadow.py` ← ручной запуск: ручной прогон shadow-триггеров Wave 5, Curiosity Loop, feedback и метрик полезности/шума; проба help+refuse
- `scripts/protocol.py` ← app/Sources/CharoiteApp/Services/MeetingActionsService.swift; проба help
- `scripts/rename_meeting.py` ← app/Sources/CharoiteApp/Services/MeetingCard.swift; проба help
- `scripts/rename_speaker.py` ← app/Sources/CharoiteApp/Services/MeetingSpeakerService.swift; проба help
- `scripts/retrieval_compare.py` ← ручной запуск: сравнение результатов поиска по эталонным вопросам, ручной прогон; проба help
- `scripts/runtime_profile.py` ← ручной запуск: замер локального потокового транспорта на заданных запросах, ручной прогон; проба help
- `scripts/sign_release_manifest.py` ← .github/workflows/release-app.yml; проба help
- `scripts/stt_bench.py` ← ручной запуск: бенчмарк STT, ручной прогон; проба help
- `scripts/task_reviser.py` ← ручной запуск: ревизор статусов поручений локальной моделью (№998): ручной прогон и launchd; сторож --watch; проба help
- `scripts/tasks_control.py` ← ручной запуск: контроль поручений: снятие старых и ничьих по правилам с откатом прогона (№366), ручной прогон и launchd; проба help
- `scripts/tier3_cores.py` ← scripts/nightly.sh, src/graph_updater.py; проба help
- `scripts/voice_bench.py` ← ручной запуск: бенчмарк Charoite Voice (--mock и --live на локальной Ollama), ручной прогон; проба help
- `scripts/wait_for_idle.py` ← scripts/nightly.sh; проба help
- `src/cancellable_http.py` ← ручной запуск: Task 859: internal HTTP worker launches its own file dynamically from ProcessResponse; not a user command; self-launch is not resolved by the static caller scan; проба help
- `src/daemon.py` ← app/Sources/CharoiteApp/Models/AppSettings.swift, app/Sources/CharoiteApp/Services/SetupReadinessService.swift, app/Sources/CharoiteApp/Services/SuflerService.swift, app/Sources/CharoiteApp/Views/Settings/SettingsView.swift; проба refuse
- `src/diarize.py` ← ручной запуск: диаризация одной записи из терминала ради замеров; конвейер зовёт модуль импортом, не процессом; проба refuse
- `src/diarize_nemotron.py` ← scripts/lock_runtime_deps.py; проба help
- `src/dictate.py` ← app/Sources/CharoiteApp/Services/DictationService.swift; проба refuse
- `src/dictate_note.py` ← app/Sources/CharoiteApp/Services/DictationService.swift, scripts/import_meeting.py; проба refuse
- `src/graph_updater.py` ← scripts/import_meeting.py, src/mcp_server.py, src/rebuild_transcript.py, src/transcribe_file.py; проба refuse
- `src/main.py` ← scripts/doctor.py; проба refuse
- `src/mcp_server.py` ← ручной запуск: запускает конфиг настольного MCP-клиента вне репозитория; не запускается: stdio-сервер: проба не умеет закрыть ему ввод; без CHAROITE_ROOT отказ приходит ошибкой инструмента (isError) с рецептом, stderr клиент MCP не показывает; снимет №364 (проба вместо none)
- `src/meeting_archive.py` ← ручной запуск: разовая миграция архива `--all` руками; проба refuse
- `src/rebuild_transcript.py` ← app/Sources/CharoiteApp/Services/MeetingProcessingService.swift, scripts/doctor.py, src/daemon.py, src/transcript.py; проба refuse
- `src/retro_fill.py` ← scripts/import_meeting.py; проба help
- `src/transcribe_file.py` ← scripts/import_meeting.py; проба refuse
- `src/voice.py` ← app/Sources/CharoiteApp/Services/VoiceProcessTransport.swift; проба help+refuse
- `src/voice_memos_bridge.py` ← ручной запуск: мост Диктофона — отдельный процесс, поднимается руками до №210; проба refuse

## Пути, названные кодом, но не исполняемые (подсказки и сообщения)

- `scripts/restore.py` ← scripts/tasks_control.py
- `src/brain.py` ← scripts/layout_map.py
- `src/charoite_graph/cli.py` ← scripts/layout_map.py
- `src/charoite_graph/graph_names.py` ← scripts/check_private_markers.py
- `src/charoite_graph/graph_search.py` ← scripts/layout_map.py, scripts/memory_bench.py
- `src/charoite_graph/safe_write.py` ← scripts/tasks_control.py
- `src/charoite_paths.py` ← scripts/layout_map.py
- `src/charoite_schema.py` ← .github/workflows/swift-tests.yml
- `src/exit_codes.py` ← scripts/preflight.sh
- `src/file_locks.py` ← scripts/tasks_control.py
- `src/graphs.py` ← scripts/layout_map.py
- `src/llm_health.py` ← scripts/doctor.py
- `src/privacy.py` ← scripts/doctor.py
- `src/task_line.py` ← scripts/tasks_control.py
- `src/threads.py` ← scripts/layout_map.py

## Пути, названные в документации и конфигах

- `app/make_app.sh` ← README.md, app/README.md, docs/ARCHITECTURE.md, docs/RELEASING.md, docs/SETUP.md, docs/ru/ARCHITECTURE.md, docs/ru/README.md, docs/ru/RELEASING.md, docs/ru/SETUP.md, docs/ru/app/README.md, docs/ru/scripts/README.md, docs/zh/ARCHITECTURE.md, docs/zh/README.md, docs/zh/RELEASING.md, docs/zh/SETUP.md, docs/zh/app/README.md, docs/zh/scripts/README.md, scripts/README.md
- `app/stage_code.sh` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `scripts/bench_extract.py` ← MANIFESTO.md, README.md, docs/MODELS.md, docs/ru/MANIFESTO.md, docs/ru/MODELS.md, docs/ru/README.md, docs/zh/MANIFESTO.md, docs/zh/MODELS.md, docs/zh/README.md
- `scripts/bench_models.py` ← docs/FEATURES.md, docs/MODELS.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/zh/MODELS.md
- `scripts/bench_task_reviser.py` ← docs/research/model-specializer.md, docs/ru/research/model-specializer.md
- `scripts/build_app_icon.sh` ← docs/ru/scripts/README.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/build_embedded_python.sh` ← README.md, app/README.md, docs/RELEASING.md, docs/SETUP.md, docs/ru/README.md, docs/ru/RELEASING.md, docs/ru/SETUP.md, docs/ru/app/README.md, docs/ru/scripts/README.md, docs/zh/README.md, docs/zh/RELEASING.md, docs/zh/SETUP.md, docs/zh/app/README.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/check_private_markers.py` ← CONTRIBUTING.md, MAINTENANCE.md, docs/PRIVACY_CHECKS.md, docs/ru/CONTRIBUTING.md, docs/ru/MAINTENANCE.md, docs/zh/CONTRIBUTING.md, docs/zh/MAINTENANCE.md
- `scripts/check_test_assertions.py` ← CONTRIBUTING.md, docs/ru/CONTRIBUTING.md, docs/ru/tests/README.md, docs/zh/CONTRIBUTING.md, docs/zh/tests/README.md
- `scripts/cloud_review.py` ← docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `scripts/decision_evidence_audit.py` ← docs/FEATURES.md, docs/ru/FEATURES.md
- `scripts/dedup_archive.py` ← docs/DATA_AND_RECOVERY.md, docs/FEATURES.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/FEATURES.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md
- `scripts/dedup_graph.py` ← docs/ARCHITECTURE.md, docs/DATA_AND_RECOVERY.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md
- `scripts/diar_bench.py` ← docs/DIARIZATION.md, docs/FEATURES.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/zh/DIARIZATION.md
- `scripts/doctor.py` ← README.md, docs/ARCHITECTURE.md, docs/DATA_AND_RECOVERY.md, docs/DIARIZATION.md, docs/FEATURES.md, docs/MODELS.md, docs/SETUP.md, docs/USER_GUIDE.md, docs/research/diarization-log.md, docs/ru/ARCHITECTURE.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/ru/README.md, docs/ru/SETUP.md, docs/ru/USER_GUIDE.md, docs/zh/ARCHITECTURE.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md, docs/zh/MODELS.md, docs/zh/README.md, docs/zh/SETUP.md, docs/zh/USER_GUIDE.md, pyproject.toml
- `scripts/fix_action_items.py` ← docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `scripts/forget_meeting.py` ← PRIVACY.md, docs/DATA_AND_RECOVERY.md, docs/FEATURES.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/FEATURES.md, docs/ru/PRIVACY.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md, docs/zh/PRIVACY.md
- `scripts/gate_bench.py` ← ROADMAP.md, config/config.example.en.yaml, config/config.example.yaml, config/config.example.zh.yaml, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/MODELS.md, docs/research/decision-gate.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/ru/ROADMAP.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/MODELS.md, docs/zh/ROADMAP.md
- `scripts/get_models.py` ← PRIVACY.md, README.md, ROADMAP.md, SECURITY.md, config/README.md, config/config.example.zh.yaml, docs/DIARIZATION.md, docs/FEATURES.md, docs/MODELS.md, docs/SETUP.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/ru/PRIVACY.md, docs/ru/README.md, docs/ru/ROADMAP.md, docs/ru/SECURITY.md, docs/ru/SETUP.md, docs/ru/config/README.md, docs/zh/DIARIZATION.md, docs/zh/FEATURES.md, docs/zh/MODELS.md, docs/zh/PRIVACY.md, docs/zh/README.md, docs/zh/ROADMAP.md, docs/zh/SECURITY.md, docs/zh/SETUP.md, docs/zh/config/README.md
- `scripts/graph_doctor.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md
- `scripts/graph_search_index.py` ← docs/DATA_AND_RECOVERY.md, docs/FEATURES.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/FEATURES.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md
- `scripts/import_meeting.py` ← PRIVACY.md, README.md, docs/DATA_AND_RECOVERY.md, docs/FEATURES.md, docs/USER_GUIDE.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/FEATURES.md, docs/ru/PRIVACY.md, docs/ru/README.md, docs/ru/USER_GUIDE.md, docs/ru/scripts/README.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md, docs/zh/PRIVACY.md, docs/zh/README.md, docs/zh/USER_GUIDE.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/install_engine.py` ← PRIVACY.md, README.md, config/config.example.en.yaml, config/config.example.yaml, config/config.example.zh.yaml, docs/DIARIZATION.md, docs/FEATURES.md, docs/MODELS.md, docs/SETUP.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/ru/PRIVACY.md, docs/ru/SETUP.md, docs/zh/DIARIZATION.md, docs/zh/FEATURES.md, docs/zh/MODELS.md, docs/zh/PRIVACY.md, docs/zh/SETUP.md
- `scripts/layout_map.py` ← CONTRIBUTING.md, ROADMAP.md, docs/ARCHITECTURE.md, docs/RELEASING.md, docs/ru/ARCHITECTURE.md, docs/ru/CONTRIBUTING.md, docs/ru/RELEASING.md, docs/ru/ROADMAP.md, docs/zh/ARCHITECTURE.md, docs/zh/CONTRIBUTING.md, docs/zh/RELEASING.md, docs/zh/ROADMAP.md, packages/README.md
- `scripts/lock_runtime_deps.py` ← SECURITY.md, docs/DIARIZATION.md, docs/RELEASING.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/ru/RELEASING.md, docs/ru/SECURITY.md, docs/ru/app-windows/README.md, docs/zh/RELEASING.md, docs/zh/SECURITY.md, docs/zh/app-windows/README.md, requirements-nemotron.in, requirements-runtime.in
- `scripts/make_dmg.sh` ← docs/RELEASING.md, docs/ru/RELEASING.md, docs/ru/scripts/README.md, docs/zh/RELEASING.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/memory_bench.py` ← CONTRIBUTING.md, MANIFESTO.md, README.md, config/README.md, config/memory_bench.example.yaml, demo/README.md, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/CONTRIBUTING.md, docs/ru/FEATURES.md, docs/ru/MANIFESTO.md, docs/ru/README.md, docs/ru/config/README.md, docs/ru/demo/README.md, docs/zh/ARCHITECTURE.md, docs/zh/CONTRIBUTING.md, docs/zh/MANIFESTO.md, docs/zh/README.md, docs/zh/config/README.md, docs/zh/demo/README.md
- `scripts/memory_case_suite.py` ← docs/FEATURES.md, docs/ru/FEATURES.md
- `scripts/merge_graphs.py` ← docs/FEATURES.md, docs/ru/FEATURES.md
- `scripts/migrate_placeholders.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md
- `scripts/morning_brief.py` ← docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `scripts/mutate_check.py` ← CONTRIBUTING.md, docs/ru/CONTRIBUTING.md, docs/ru/tests/README.md, docs/zh/CONTRIBUTING.md, docs/zh/tests/README.md
- `scripts/nemotron_shadow_check.py` ← docs/DIARIZATION.md, docs/FEATURES.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/zh/DIARIZATION.md
- `scripts/nemotron_shadow_replay.py` ← docs/DIARIZATION.md, docs/FEATURES.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/zh/DIARIZATION.md
- `scripts/night_gate.py` ← docs/ARCHITECTURE.md, docs/SETUP.md, docs/ru/ARCHITECTURE.md, docs/ru/SETUP.md, docs/zh/ARCHITECTURE.md
- `scripts/nightly.sh` ← config/memory_bench.example.yaml, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/SETUP.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/SETUP.md, docs/ru/scripts/README.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/SETUP.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/nightly_dossier.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md
- `scripts/nightly_dossier_review.py` ← docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `scripts/notarize.sh` ← docs/RELEASING.md, docs/ru/RELEASING.md, docs/ru/scripts/README.md, docs/zh/RELEASING.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/preflight.sh` ← .github/pull_request_template.md, CONTRIBUTING.md, MAINTENANCE.md, docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/ru/CONTRIBUTING.md, docs/ru/MAINTENANCE.md, docs/ru/scripts/README.md, docs/zh/ARCHITECTURE.md, docs/zh/CONTRIBUTING.md, docs/zh/MAINTENANCE.md, docs/zh/scripts/README.md, scripts/README.md
- `scripts/protocol.py` ← docs/FEATURES.md, docs/USER_GUIDE.md, docs/ru/FEATURES.md, docs/ru/USER_GUIDE.md, docs/ru/app-windows/README.md, docs/zh/FEATURES.md, docs/zh/USER_GUIDE.md, docs/zh/app-windows/README.md
- `scripts/rename_meeting.py` ← docs/DATA_AND_RECOVERY.md, docs/FEATURES.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/FEATURES.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/FEATURES.md
- `scripts/rename_speaker.py` ← ROADMAP.md, docs/FEATURES.md, docs/USER_GUIDE.md, docs/ru/FEATURES.md, docs/ru/ROADMAP.md, docs/ru/USER_GUIDE.md, docs/zh/FEATURES.md, docs/zh/ROADMAP.md, docs/zh/USER_GUIDE.md
- `scripts/retrieval_compare.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md
- `scripts/runtime_profile.py` ← docs/FEATURES.md, docs/ru/FEATURES.md
- `scripts/sign_release_manifest.py` ← docs/RELEASING.md, docs/ru/RELEASING.md, docs/zh/RELEASING.md
- `scripts/stt_bench.py` ← docs/FEATURES.md, docs/MODELS.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/zh/MODELS.md
- `scripts/task_reviser.py` ← docs/research/model-specializer.md, docs/ru/research/model-specializer.md
- `scripts/tasks_control.py` ← docs/research/model-specializer.md, docs/ru/research/model-specializer.md
- `scripts/tier3_cores.py` ← config/config.example.en.yaml, config/config.example.yaml, docs/FEATURES.md, docs/MODELS.md, docs/ru/FEATURES.md, docs/ru/MODELS.md, docs/zh/FEATURES.md, docs/zh/MODELS.md
- `scripts/voice_bench.py` ← docs/VOICE.md, docs/ru/VOICE.md
- `src/audio.py` ← docs/INVARIANTS.md, docs/ru/INVARIANTS.md, docs/ru/app-windows/README.md, docs/zh/INVARIANTS.md, docs/zh/app-windows/README.md
- `src/brain.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md
- `src/channel_labels.py` ← docs/ARCHITECTURE.md, docs/research/diarization-log.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/charoite_graph/dossier.py` ← docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `src/charoite_graph/frontmatter.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/charoite_graph/graph_names.py` ← CONTRIBUTING.md, docs/ru/CONTRIBUTING.md, docs/zh/CONTRIBUTING.md
- `src/charoite_graph/graph_nodes.py` ← docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `src/charoite_graph/graph_projection.py` ← ROADMAP.md, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/ROADMAP.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/ROADMAP.md
- `src/charoite_graph/graph_search.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/scripts/README.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/scripts/README.md, scripts/README.md
- `src/charoite_graph/ppr.py` ← ROADMAP.md, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/ROADMAP.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/ROADMAP.md
- `src/charoite_graph/redirects.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/charoite_graph/safe_write.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/charoite_graph/temporal_ledger.py` ← ROADMAP.md, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/ROADMAP.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/ROADMAP.md
- `src/charoite_paths.py` ← CONTRIBUTING.md, docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/ru/CONTRIBUTING.md, docs/zh/ARCHITECTURE.md, docs/zh/CONTRIBUTING.md
- `src/charoite_schema.py` ← CONTRIBUTING.md, docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/ru/CONTRIBUTING.md, docs/zh/ARCHITECTURE.md, docs/zh/CONTRIBUTING.md
- `src/cloud.py` ← docs/ARCHITECTURE.md, docs/MODELS.md, docs/ru/ARCHITECTURE.md, docs/ru/MODELS.md, docs/zh/ARCHITECTURE.md, docs/zh/MODELS.md
- `src/daemon.py` ← SECURITY.md, app/README.md, docs/ARCHITECTURE.md, docs/SETUP.md, docs/ru/ARCHITECTURE.md, docs/ru/SECURITY.md, docs/ru/SETUP.md, docs/ru/app-windows/README.md, docs/ru/app/README.md, docs/zh/ARCHITECTURE.md, docs/zh/SECURITY.md, docs/zh/SETUP.md, docs/zh/app-windows/README.md, docs/zh/app/README.md
- `src/decision_gate.py` ← docs/ARCHITECTURE.md, docs/research/decision-gate.md, docs/ru/ARCHITECTURE.md, docs/ru/scripts/README.md, docs/zh/ARCHITECTURE.md, docs/zh/scripts/README.md, scripts/README.md
- `src/deps.py` ← docs/SETUP.md, docs/ru/SETUP.md, docs/zh/SETUP.md
- `src/diarize.py` ← docs/ARCHITECTURE.md, docs/DIARIZATION.md, docs/ru/ARCHITECTURE.md, docs/ru/DIARIZATION.md, docs/zh/ARCHITECTURE.md, docs/zh/DIARIZATION.md
- `src/diarize_live.py` ← docs/ARCHITECTURE.md, docs/DIARIZATION.md, docs/ru/ARCHITECTURE.md, docs/ru/DIARIZATION.md, docs/zh/ARCHITECTURE.md, docs/zh/DIARIZATION.md
- `src/diarize_nemotron.py` ← docs/ARCHITECTURE.md, docs/DIARIZATION.md, docs/FEATURES.md, docs/research/diarization-log.md, docs/ru/ARCHITECTURE.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/DIARIZATION.md, docs/zh/FEATURES.md, requirements-nemotron.in, scripts/README.md
- `src/dossier_incremental.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md
- `src/exit_codes.py` ← docs/SETUP.md, docs/ru/SETUP.md, docs/zh/SETUP.md
- `src/file_locks.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/foreign_python.py` ← docs/research/diarization-log.md
- `src/graph_links.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/graph_updater.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/live_gate.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/live_nemotron.py` ← docs/ARCHITECTURE.md, docs/DIARIZATION.md, docs/ru/ARCHITECTURE.md, docs/ru/DIARIZATION.md, docs/zh/ARCHITECTURE.md, docs/zh/DIARIZATION.md
- `src/llm.py` ← config/config.example.yaml, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md
- `src/llm_health.py` ← docs/ARCHITECTURE.md
- `src/machine_power.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/main.py` ← README.md, docs/ARCHITECTURE.md, docs/MODELS.md, docs/SETUP.md, docs/ru/ARCHITECTURE.md, docs/ru/MODELS.md, docs/ru/README.md, docs/ru/SETUP.md, docs/zh/ARCHITECTURE.md, docs/zh/MODELS.md, docs/zh/README.md, docs/zh/SETUP.md
- `src/mcp_server.py` ← README.md, ROADMAP.md, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/SETUP.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/ru/README.md, docs/ru/ROADMAP.md, docs/ru/SETUP.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, docs/zh/README.md, docs/zh/ROADMAP.md, docs/zh/SETUP.md
- `src/meeting_archive.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/night_cloud.py` ← pyproject.toml
- `src/nli.py` ← docs/ARCHITECTURE.md, docs/FEATURES.md, docs/research/decision-gate.md, docs/ru/ARCHITECTURE.md, docs/ru/FEATURES.md, docs/zh/ARCHITECTURE.md, docs/zh/FEATURES.md, pyproject.toml
- `src/once.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/owner_voice.py` ← docs/DIARIZATION.md, docs/ru/DIARIZATION.md, docs/zh/DIARIZATION.md
- `src/pii_fake_pool.py` ← docs/ru/scripts/README.md, docs/zh/scripts/README.md, scripts/README.md
- `src/privacy.py` ← CONTRIBUTING.md, MANIFESTO.md, PRIVACY.md, SECURITY.md, docs/ARCHITECTURE.md, docs/FEATURES.md, docs/ru/ARCHITECTURE.md, docs/ru/CONTRIBUTING.md, docs/ru/FEATURES.md, docs/ru/MANIFESTO.md, docs/ru/PRIVACY.md, docs/ru/SECURITY.md, docs/zh/ARCHITECTURE.md, docs/zh/CONTRIBUTING.md, docs/zh/FEATURES.md, docs/zh/MANIFESTO.md, docs/zh/PRIVACY.md, docs/zh/SECURITY.md
- `src/rebuild_transcript.py` ← config/config.example.yaml, docs/ARCHITECTURE.md, docs/DATA_AND_RECOVERY.md, docs/MODELS.md, docs/USER_GUIDE.md, docs/ru/ARCHITECTURE.md, docs/ru/DATA_AND_RECOVERY.md, docs/ru/MODELS.md, docs/ru/USER_GUIDE.md, docs/zh/ARCHITECTURE.md, docs/zh/DATA_AND_RECOVERY.md, docs/zh/USER_GUIDE.md
- `src/sherpa_config.py` ← docs/DIARIZATION.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/zh/DIARIZATION.md
- `src/speaker_names.py` ← docs/DIARIZATION.md, docs/FEATURES.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/ru/FEATURES.md, docs/zh/DIARIZATION.md, docs/zh/FEATURES.md
- `src/stt_runtime.py` ← CONTRIBUTING.md, docs/ru/CONTRIBUTING.md, docs/zh/CONTRIBUTING.md
- `src/threads.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/tier3.py` ← config/config.example.en.yaml, config/config.example.yaml, docs/FEATURES.md, docs/ru/FEATURES.md, docs/zh/FEATURES.md
- `src/transcript.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/transcript_origin.py` ← docs/ARCHITECTURE.md, docs/ru/ARCHITECTURE.md, docs/zh/ARCHITECTURE.md
- `src/voice.py` ← config/config.example.yaml, docs/VOICE.md, docs/ru/VOICE.md
- `src/voice_pitch.py` ← docs/DIARIZATION.md, docs/research/diarization-log.md, docs/ru/DIARIZATION.md, docs/zh/DIARIZATION.md

## Голые имена без цели в репозитории (чужие или порождаемые скрипты — справка)

- `replace.sh` ← app/Sources/CharoiteApp/Services/UpdateService.swift

## Область замера (таблица KINDS сторожа; кандидаты в точки входа — всегда код)

- `docs/design/layout.md` — out (git): карта — производная замера, не источник
- `tests/` — out (git): тесты строят синтетические деревья: пути в них — не факты о репозитории
- `app/Tests/` — out (git): Swift-тесты приложения: те же выдуманные пути
- `app-ios/` — out (git): телефон python и shell не запускает — пути там только в тексте
- `app-android/` — out (git): телефон python и shell не запускает — пути там только в тексте
- `app-windows/` — out (git): Windows-оболочка на Tauri/Rust и её E2E-скрипт — отдельный клиентский таргет
- `devlog/_posts/` — history (git): датированные посты — снимок своего дня
- `CHANGELOG.md` — history (git): релизные заметки — снимок своего дня, записи о вышедших версиях не правятся
- `app/build/` — out (walk): сборка
- `app/.build/` — out (walk): сборка
- `.build/` — out (walk): сборка
- `build/` — out (walk): сборка
- `.venv/` — out (walk): окружение
- `node_modules/` — out (walk): чужой код
- `.git/` — out (walk): служебный каталог git
- `app/` — code (git): приложение зовёт python и shell
- `scripts/` — code (git): скрипты зовут друг друга и модули; проза по суффиксу (README)
- `src/` — code (git): модули зовут скрипты и подсказывают пути человеку
- `packages/` — code (git): метаданные дистрибутива — №427; код пакета живёт в src/<пакет>/, python здесь краснеет, пока не принято решение
- `.github/` — code (git): workflow CI — источник запуска
- `.pre-commit-config.yaml` — code (git): хуки — источник запуска
