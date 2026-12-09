import SwiftUI

#if os(macOS)

/// Настройки: путь установки Charoite_audio и адрес Ollama. Всё локальное.
struct SettingsView: View {
    @AppStorage("charoite.root") private var root = ""
    // Отсутствие ключа = прежний договор #328 (явный путь с кодом = код оттуда),
    // поэтому дефолт true; тумблер показывается только там, где есть выбор.
    @AppStorage("charoite.codeFromRoot") private var codeFromRoot = true
    @AppStorage("charoite.ollama") private var ollama = ""
    @AppStorage("charoite.calendarBriefs") private var calendarBriefs = false
    @AppStorage("charoite.importDir") private var importDir = ""
    @AppStorage("charoite.importWatch") private var importWatch = false
    /// Не @AppStorage: источник правды — config.yaml, его читает ночной скрипт.
    /// Здесь только отражение, начальное значение берётся из файла в onAppear.
    @State private var cloudEditGraph = false
    @State private var cloudEditNote = ""
    /// `sufler.cloud_engine`: весь чат (подсказки, тезисы, минутки) идёт не на
    /// локальную модель, а в облачный шлюз. Отдельный ключ от остальных
    /// облачных тумблеров: те отправляют кусок по случаю, этот — весь поток.
    @State private var cloudEngine = false
    @State private var cloudEngineNote = ""
    /// Тоже из config.yaml (`sufler.check_updates`): единственный поход
    /// приложения в интернет — раз в сутки спросить GitHub номер выпуска.
    /// До этого тумблера о нём знал только config.yaml, а экран обещал
    /// «ничего не покидает этот Mac» (дизайн-аудит 21.08, честность).
    @State private var checkUpdates = true
    @State private var checkUpdatesNote = ""
    @State private var updateCheckNote = ""
    @ObservedObject private var importer = ImportService.shared
    @ObservedObject private var launchAtLogin = LaunchAtLoginService.shared
    @State private var check = ""
    // Считается в фоне и только при смене пути: раньше это было вычисляемое
    // свойство, и полный обход графа (в iCloud — с докачкой выгруженных
    // файлов) выполнялся на КАЖДЫЙ символ, набранный в поле пути.
    @State private var graphStats = ""

    /// Тумблер, чьё состояние живёт в config.yaml: меняется только после
    /// удачной записи, иначе — заметка и прежнее положение.
    private func configBinding(_ state: Binding<Bool>, key: String,
                               note: Binding<String>) -> Binding<Bool> {
        Binding(
            get: { state.wrappedValue },
            set: { on in
                if AppSettings.setConfigFlag(key, on) {
                    state.wrappedValue = on
                    note.wrappedValue = ""
                } else {
                    note.wrappedValue = L.t("не нашёл ключ \(key) в config.yaml",
                                            "\(key) key not found in config.yaml",
                                            "在 config.yaml 中未找到 \(key) 键")
                }
            })
    }

    /// В выбранной папке лежит код демона — тогда и только тогда есть что решать.
    private var localCodeAtRoot: Bool {
        guard let chosen = AppSettings.explicitRoot else { return false }
        return FileManager.default.fileExists(atPath: chosen.appendingPathComponent("src/daemon.py").path)
    }

    var body: some View {
        Form {
            Section(L.t("Общие", "General", "通用")) {
                Toggle(
                    L.t("Запускать Charoite при входе",
                        "Launch Charoite at login",
                        "登录时启动 Charoite"),
                    isOn: Binding(
                        get: { launchAtLogin.isEnabled },
                        set: { launchAtLogin.setEnabled($0) }))
                if !launchAtLogin.note.isEmpty {
                    Text(launchAtLogin.note)
                        .font(.caption)
                        .foregroundStyle(Theme.warning)
                }
                Button(L.t("Мастер настройки…", "Setup wizard…", "设置向导…")) {
                    WorkspaceNavigation.shared.openFirstRun()
                }
                .charoite(.regular, .s)
            }
            Section(L.t("Подключение", "Connection", "连接")) {
                TextField(L.t("Папка данных", "Data folder", "数据文件夹"),
                          text: $root,
                          prompt: Text("~/Charoite_audio"))
                    .help(L.t("Где лежат данные: config/config.yaml, transcripts/, models/ (для установки из клона — сам клон с .venv и src/daemon.py)", "Where the data lives: config/config.yaml, transcripts/, models/ (for a cloned install — the clone itself with .venv and src/daemon.py)", "数据所在位置：config/config.yaml、transcripts/、models/（克隆安装则为含 .venv 与 src/daemon.py 的克隆目录）"))
                // Пустое поле — не «нигде»: при коде в приложении данные идут в
                // Application Support, при запуске из клона — в сам клон.
                // Человек должен видеть, куда именно, не заглядывая в код.
                Text(L.t("Сейчас: \(AppSettings.charoiteRoot.path)", "Now: \(AppSettings.charoiteRoot.path)", "当前：\(AppSettings.charoiteRoot.path)"))
                    .font(.caption).foregroundStyle(.secondary)
                if AppSettings.legacyCloneAwaitsChoice {
                    HStack(spacing: 8) {
                        Text(L.t("Найден клон ~/Charoite_audio — при коде в приложении он не берётся сам", "Found the ~/Charoite_audio clone — with bundled code it is not adopted automatically", "发现 ~/Charoite_audio 克隆 — 内置代码时不会自动采用"))
                            .font(.caption).foregroundStyle(.secondary)
                        Button(L.t("Использовать для данных", "Use for data", "用作数据")) {
                            AppSettings.adoptLegacyCloneAsDataRoot()
                            root = "~/Charoite_audio"
                        }
                        .charoite(.link, .s)
                    }
                }
                // Явная папка данных ещё не разрешение исполнять её код с
                // правами приложения — это отдельное, видимое решение.
                if AppSettings.codeIsEmbedded, !root.isEmpty, localCodeAtRoot {
                    Toggle(isOn: $codeFromRoot) {
                        Text(L.t("Запускать код демона из этой папки (разработка)", "Run the daemon code from this folder (development)", "从此文件夹运行守护进程代码（开发）"))
                    }
                    .help(L.t("Выключено — код из приложения (подписанный бандл). Включено — src/daemon.py из выбранной папки, с правами приложения на микрофон и экран.", "Off — code from the app (signed bundle). On — src/daemon.py from the chosen folder, with the app's microphone and screen permissions.", "关闭 — 使用应用（已签名包）内的代码。开启 — 使用所选文件夹中的 src/daemon.py，并拥有应用的麦克风与屏幕权限。"))
                }
                TextField("Ollama",
                          text: $ollama,
                          prompt: Text("http://localhost:11434"))
                // Адрес не на этой машине отвергнут — но молча подменить его
                // значило бы сделать вид, что настройка применена. Человек
                // должен видеть, что запросы идут локально и почему.
                if let rejected = AppSettings.ollamaURLRejection {
                    Label {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(L.t("Адрес \(rejected.url) не используется — работаем локально",
                                     "Address \(rejected.url) is not used — running locally",
                                     "地址 \(rejected.url) 未使用 — 本地运行"))
                                .font(.callout)
                            Text(rejected.reason)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    } icon: {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(Theme.warning)
                    }
                }
                LabeledContent(L.t("Граф встреч", "Meeting graph", "会议图谱")) {
                    Text(AppSettings.graphDir?.path ?? L.t("не задан (graph_dir в config.yaml)", "not set (graph_dir in config.yaml)", "未设置（config.yaml 中的 graph_dir）"))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                // прозрачность: сразу видно, что граф живой и наполняется —
                // без этого «архив молчит» неотличим от «путь не тот»
                if !graphStats.isEmpty {
                    LabeledContent(L.t("В графе", "In the graph", "图谱中")) {
                        Text(graphStats)
                            .foregroundStyle(.secondary)
                    }
                }
                HStack {
                    Button(L.t("Проверить", "Check", "检查")) { Task { await runCheck() } }
                        .charoite(.regular, .s)
                    if !check.isEmpty {
                        Text(check).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            Section(L.t("Ночной цикл", "Nightly cycle", "夜间流程")) {
                LabeledContent(L.t("Пока вы спите", "While you sleep", "在你入睡时")) {
                    Text(nightlyLabel)
                        .foregroundStyle(.secondary)
                }
                HStack {
                    // свой выключенный в файле агент включается установкой; чужой
                    // выключенный (`.foreignDisabled`) — «Выключить», то есть удаление файла
                    let on = nightlyInstalled && !nightlyDisabledInFile
                    Button(on ? L.t("Выключить", "Turn off", "关闭") : L.t("Включить", "Turn on", "开启")) {
                        on ? nightlyDisable() : nightlyEnable()
                    }
                    .charoite(.regular, .s)
                    if !nightlyNote.isEmpty {
                        Text(nightlyNote).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text(L.t("Ночное расписание (\(NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript)))): запускается в первый слот, когда Mac не спит, остальные пропускает. Проверяет дубли тем в графе (с бэкапами), обновляет сводки по темам, утренний бриф _Сегодня.md и проверку качества поиска. Всё локально; лог в logs/nightly.log.",
                         "Nightly schedule (\(NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript)))): runs in the first slot that finds the Mac awake and skips the rest. Checks duplicate topics in the graph (with backups), updates topic dossiers, builds the _Today.md brief and checks search quality. All local; log in logs/nightly.log.",
                         "夜间计划（\(NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript)))）：在 Mac 醒着的第一个时段运行，跳过其余时段。检查图谱中的重复主题（含备份）、更新主题档案、生成 _Today.md 简报并检查搜索质量。全部本地运行；日志见 logs/nightly.log。"))
                    .font(.caption).foregroundStyle(.secondary)

                // Облачная поверхность (правило ревизии: поверхность обозначает
                // происхождение) — единственный тумблер экрана, который меняет
                // обещание приватности, не должен выглядеть как остальные.
                CloudSurface {
                    // Binding, а не onChange с откатом: откат сам менял состояние
                    // и снова звал обработчик — при отсутствии ключа в файле
                    // запись падала по кругу, окно зависало (ревью 22.08,
                    // DeepSeek и локальная голова независимо). Setter зовёт
                    // только человек; состояние меняется после удачной записи.
                    Toggle(L.t("Разрешить облаку править досье",
                               "Let the cloud edit dossiers",
                               "允许云端修改档案"),
                           isOn: configBinding($cloudEditGraph, key: "cloud_edit_graph",
                                               note: $cloudEditNote))
                    if !cloudEditNote.isEmpty {
                        Text(cloudEditNote).font(.caption).foregroundStyle(Theme.warning)
                    }
                    Text(L.t("Ночью локальная модель собирает досье по темам. С этой галочкой облачная модель проходит вторым и правит их сама: замечает отменённые решения, истёкшие сроки, расхождения между источниками. Без галочки — только пишет отчёт, а правите вы. Стенограммы, минутки и раздел «Правки автора» не трогаются никогда; перед каждой правкой — бэкап. Уходит с машины: текст досье.",
                             "At night a local model builds topic dossiers. With this on, a cloud model makes a second pass and edits them itself: it spots superseded decisions, expired deadlines, contradictions between sources. Off — it only writes a report and you apply the fixes. Transcripts, minutes and the “Author edits” section are never touched; every edit is backed up first. Leaves the machine: the dossier text.",
                             "夜间由本地模型生成主题档案。开启后，云端模型会进行第二遍并自行修改：发现被推翻的决定、已过期的期限、来源之间的矛盾。关闭时只写报告，由你来修改。会议记录、纪要和“作者修改”小节永不触碰；每次修改前先备份。离开本机的内容：档案文本。"))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            Section(L.t("Импорт записей", "Recording import", "录音导入")) {
                TextField(L.t("Папка импорта", "Import folder", "导入文件夹"),
                          text: $importDir,
                          prompt: Text("~/Charoite_inbox"))
                    .help(L.t("Сюда кладут записи встреч: m4a/wav/mp3, txt/md, vtt/srt", "Drop meeting recordings here: m4a/wav/mp3, txt/md, vtt/srt", "把会议录音放在这里：m4a/wav/mp3、txt/md、vtt/srt"))
                    // Слежение перезапускаем по Enter, а не на каждый символ.
                    // Пока стоял onChange, набор пути «~/Downloads/meetings»
                    // на промежуточном «~/Downloads» запускал сканер: чужие
                    // медиафайлы из Загрузок превращались во встречи графа и
                    // физически уезжали в done/. Перемещение пользовательских
                    // данных по опечатке — не та цена за удобство.
                    .onSubmit {
                        if importWatch { importer.enable(dir: importDir) }
                    }
                Toggle(L.t("Следить за папкой", "Watch the folder", "监视文件夹"), isOn: $importWatch)
                    .disabled(importDir.isEmpty)
                    .onChange(of: importWatch) { _, on in
                        on ? importer.enable(dir: importDir) : importer.disable()
                    }
                HStack {
                    Button(L.t("Импортировать сейчас", "Import now", "立即导入")) { importer.scanNow(dir: importDir) }
                        .charoite(.regular, .s)
                        .disabled(importDir.isEmpty)
                    if !importer.status.isEmpty {
                        Text(importer.status).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text(L.t("Упавший в папку файл станет встречей графа: стенограмма, протокол, задачи, узлы. Готовые уходят в done/ и удаляются через audio.import_keep_days (по умолчанию 2 дня) вместе с аудио-исходником в архиве; сбойные остаются на виду. Очередь и сроки — во вкладке «Внешняя запись». Локально.",
                         "A file dropped here becomes a meeting in the graph: transcript, minutes, tasks, nodes. Processed ones move to done/ and are deleted after audio.import_keep_days (default 2 days) together with the audio source in the archive; failed ones stay visible. Queue and deadlines live in the “External recording” tab. Locally.",
                         "放入此处的文件会成为图谱中的一场会议：逐字稿、纪要、任务、节点。处理完的移入 done/，并在 audio.import_keep_days（默认 2 天）后与归档中的音频源一起删除；失败的保留可见。队列与期限见“外部录音”标签页。全部本地。"))
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section(L.t("Разметка голосов", "Voice labelling", "说话人标注")) {
                if !ModelPullService.diarizationInstalled {
                    DiarizationInstallButton()
                }
                NemotronEngineControl()
                Text(L.t("Разметка решает, кто из собеседников что сказал. После встречи её может делать Nemotron — второй движок, точнее на разборе; sherpa остаётся запасным и работает, если Nemotron выключен или не готов. Локально.",
                         "Voice labelling decides which participant said what. After the meeting it can be done by Nemotron, a second, more accurate engine; sherpa stays as the fallback when Nemotron is off or not ready. Locally.",
                         "说话人标注决定哪位参与者说了什么。会后可由 Nemotron（第二个、更准确的引擎）完成；Nemotron 关闭或未就绪时，sherpa 作为备用。全部本地。"))
                    .font(.caption).foregroundStyle(.secondary)
            }
            VocabularySettingsSection()
            Section(L.t("Календарь", "Calendar", "日历")) {
                Toggle(L.t("Бриф и напоминание о записи", "Brief and a nudge to record", "简报与录制提醒"), isOn: $calendarBriefs)
                    .onChange(of: calendarBriefs) { _, on in
                        on
                            ? CalendarService.shared.enable(askForNotifications: true)
                            : CalendarService.shared.disable()
                    }
                Text(L.t("Читает только название и время событий — для кнопки «Бриф», системного уведомления и полосы внутри окна. Запись сама не включается: спрашиваем и ждём ответа, «Не сейчас» по этой встрече больше не повторяем. Локально, ничего не пишет.",
                         "Reads only event titles and times — for the Brief button, a system notification and the in-window bar. Recording never starts on its own: we ask and wait, and “Not now” is remembered for that meeting. Local, write-free.",
                         "仅读取日程的标题与时间——用于「简报」按钮、系统通知和窗口内提示条。录制不会自动开始：我们询问并等待你的选择，选择「暂不」后不再就该会议询问。本地运行，不做任何写入。"))
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section(L.t("Что уходит с машины", "What leaves this Mac", "离开本机的内容")) {
                // Честная сводка вместо прежнего «ничего не покидает этот Mac»:
                // на этом же экране живёт облачный тумблер, на встрече — слой
                // Claude, а раз в сутки приложение спрашивает GitHub о версии.
                // Человек решает, записывать ли совещания, именно по этим
                // словам (дизайн-аудит 21.08).
                Text(L.t("По умолчанию всё локально: аудио, распознавание, модели, граф. В облако уходит только то, что вы включите сами: слой Claude на встрече (кусок стенограммы), правка досье облаком выше и облачный чат ниже.",
                         "By default everything is local: audio, recognition, models, graph. Only what you turn on yourself goes to the cloud: the Claude layer during a meeting (a slice of the transcript), cloud dossier edits above and the cloud chat below.",
                         "默认一切在本地：音频、识别、模型、图谱。只有你自己开启的内容才会上云：会议中的 Claude 层（一段逐字稿）、上面的云端档案修改以及下面的云端对话。"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Toggle(L.t("Облачный чат вместо локальной модели",
                           "Cloud chat instead of the local model",
                           "用云端对话替代本地模型"),
                       isOn: configBinding($cloudEngine, key: "cloud_engine",
                                           note: $cloudEngineNote))
                    .disabled(AppSettings.cloudForbiddenByEnvironment)
                if !cloudEngineNote.isEmpty {
                    Text(cloudEngineNote).font(.caption).foregroundStyle(Theme.warning)
                }
                Text(AppSettings.cloudForbiddenByEnvironment
                     ? L.t("Выключено рубильником CHAROITE_NO_CLOUD вместе со всем облачным.",
                           "Turned off by the CHAROITE_NO_CLOUD switch along with everything cloud.",
                           "已由 CHAROITE_NO_CLOUD 开关连同所有云端功能一起关闭。")
                     : L.t("Подсказки, тезисы и минутки считает облачная модель: ноутбук перестаёт держать большую модель, зато стенограмма уходит наружу постоянно, а не по случаю. Нужны адрес шлюза (llm.cloud_base_url), имя модели и ключ в отдельном файле. Пропала сеть — отвечает локальная модель, если она установлена. Распознавание речи, диаризация и поиск остаются на этой машине при любом положении тумблера.",
                           "Hints, theses and minutes are computed by a cloud model: the laptop stops holding a large model, but the transcript leaves the machine continuously rather than occasionally. Needs a gateway address (llm.cloud_base_url), a model name and a key in a separate file. If the network drops, the local model answers, when installed. Speech recognition, diarization and search stay on this Mac either way.",
                           "提示、要点与纪要由云端模型生成：本机不再常驻大模型，但逐字稿会持续离开本机，而非偶尔。需要网关地址（llm.cloud_base_url）、模型名称以及放在单独文件中的密钥。断网时由本地模型作答（若已安装）。无论开关如何，语音识别、说话人分离与检索都留在本机。"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                // Тот же договор, что у облачного тумблера: источник правды —
                // config.yaml, его же читает VersionStatusService.
                Toggle(L.t("Спрашивать GitHub о новой версии",
                           "Ask GitHub about a new version",
                           "向 GitHub 查询新版本"),
                       isOn: configBinding($checkUpdates, key: "check_updates",
                                           note: $checkUpdatesNote))
                    .disabled(AppSettings.cloudForbiddenByEnvironment)
                if !checkUpdatesNote.isEmpty {
                    Text(checkUpdatesNote).font(.caption).foregroundStyle(Theme.warning)
                }
                Text(AppSettings.cloudForbiddenByEnvironment
                     ? L.t("Выключено рубильником CHAROITE_NO_CLOUD вместе со всем облачным.",
                           "Turned off by the CHAROITE_NO_CLOUD switch along with everything cloud.",
                           "已由 CHAROITE_NO_CLOUD 开关连同所有云端功能一起关闭。")
                     : L.t("Обычный GET к публичному API GitHub без токена и без данных о вас — чтобы заметить, что приложение и выпуск разошлись. Проверяем при возвращении к приложению, не чаще раза в четыре часа: суточная пауза превращала день выпуска в день ожидания. Выключено — сверяемся только с рабочей папкой.",
                           "A plain GET to GitHub's public API, no token and nothing about you — so you notice when the app and the release drift apart. Checked when you come back to the app, at most once every four hours: a daily pause used to turn release day into waiting day. Off — we only compare with the working folder.",
                           "对 GitHub 公共 API 的普通 GET 请求，无令牌、不含你的任何数据——用于发现应用与发布版本不一致。回到应用时检查，最多每四小时一次：过去的一天间隔让发布日变成了等待日。关闭后只与工作目录比对。"))
                    .font(.caption).foregroundStyle(.secondary)
                // Человек спросил — отвечаем сейчас: кнопка обходит троттл.
                HStack {
                    Button(L.t("Проверить сейчас", "Check now", "立即检查")) {
                        VersionStatusService.shared.refresh(force: true)
                        updateCheckNote = L.t("Спросил GitHub — ответ появится в строке версии.",
                                              "Asked GitHub — the answer lands in the version line.",
                                              "已询问 GitHub——结果将显示在版本行。")
                    }
                        .charoite(.regular, .s)
                        .disabled(!AppSettings.checkUpdates
                                  || AppSettings.cloudForbiddenByEnvironment)
                    if !updateCheckNote.isEmpty {
                        Text(updateCheckNote).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 440)
        .navigationTitle(L.t("Настройки", "Settings", "设置"))
        // Состояние галочки читаем из файла, а не помним своё: конфиг могли
        // поправить руками, и тогда UI обязан показать то, что там лежит.
        .onAppear {
            cloudEditGraph = AppSettings.configFlag("cloud_edit_graph")
            cloudEngine = AppSettings.configFlag("cloud_engine")
            checkUpdates = AppSettings.checkUpdates
            // Заметка об ошибке записи — про прошлую попытку: конфиг могли
            // починить, и висеть она не должна (ревью 22.08).
            cloudEditNote = ""
            checkUpdatesNote = ""
            launchAtLogin.refresh()
        }
        // Пересчёт только когда путь установки действительно сменился, и не
        // на главном потоке: обход графа в iCloud занимает секунды.
        .task(id: root) {
            // nonisolated-функция в detached-задаче: на Swift 5.10 (Xcode 15.4,
            // раннер CI) computeGraphStats внутри View считается async-вызовом
            // и требует await, на более новом компиляторе — нет. Явная
            // nonisolated-обёртка снимает расхождение.
            let stats = await Self.graphStatsInBackground()
            graphStats = stats
        }
    }

    // ─ Ночной цикл: launchd-plist одной кнопкой (владелец — NightlyAgent) ─

    private var nightlyInstalled: Bool {
        _ = nightlyTick   // перерисовка после включения/выключения
        return FileManager.default.fileExists(atPath: NightlyAgent.plistURL.path)
    }

    private var nightlyDisabledInFile: Bool {
        _ = nightlyTick
        return NightlyAgent.shown(script: nightlyScript) == .disabled
    }

    private var nightlyScript: String {
        AppSettings.charoiteRoot.appendingPathComponent("scripts/nightly.sh").path
    }

    /// Подпись по файлу агента: ручной plist честно показывает свои слоты
    /// рядом со слотами приложения. Совета «Выключить, затем Включить» нет:
    /// переустановка стирает окружение ручного plist и обрывает идущую ночь (круг 7).
    private var nightlyLabel: String {
        guard nightlyInstalled else { return L.t("выключен", "off", "已关闭") }
        switch NightlyAgent.shown(script: nightlyScript) {
        case .ours:
            let have = NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript))
            return L.t("включён · \(have) — проверка дублей тем, сводки по темам, утренний бриф",
                       "on · \(have) — duplicate topic check, topic dossiers, morning brief",
                       "已开启 · \(have) — 重复主题检查、主题档案、晨间简报")
        case .manual(let have):
            let app = NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript))
            return L.t("включён, агент настроен вручную · \(have) (приложение ставит \(app))",
                       "on, agent set up by hand · \(have) (the app installs \(app))",
                       "已开启，启动代理为手动配置 · \(have)（应用安装的是 \(app)）")
        case .stale(let have):
            return L.t("включён · настроен прежней версией приложения (\(have)) — приведу при запуске, если ночь не идёт",
                       "on · set up by an earlier app version (\(have)) — updated at launch unless the night is running",
                       "已开启 · 由旧版应用配置（\(have)）— 启动时若夜间任务未在运行则更新")
        case .irreducible:
            return L.t("включён, агент настроен вручную · расписание не сводится к часам и минутам",
                       "on, agent set up by hand · its schedule is not plain hours and minutes",
                       "已开启，启动代理为手动配置 · 其时间表不是单纯的时与分")
        case .otherTrigger:
            return L.t("включён, агент настроен вручную · запускается не только по расписанию",
                       "on, agent set up by hand · it also starts outside the schedule",
                       "已开启，启动代理为手动配置 · 它不只按时间表启动")
        case .disabled:
            let want = NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript))
            return L.t("выключен в файле агента (Disabled) — «Включить» снимет флаг и поставит \(want), окружение останется",
                       "disabled in the agent file (Disabled) — Turn on clears the flag and sets \(want), keeping the environment",
                       "已在启动代理文件中停用（Disabled）— 「开启」会清除该标志并设为 \(want)，保留环境变量")
        case .foreignDisabled:
            return L.t("выключен в файле агента (Disabled), «Включить» его не трогает — «Выключить» удалит файл",
                       "disabled in the agent file (Disabled), Turn on leaves it alone — Turn off deletes the file",
                       "已在启动代理文件中停用（Disabled），「开启」不会改动它 —「关闭」会删除该文件")
        case .unreadable:
            return L.t("включён · файл агента не читается", "on · the agent file cannot be read", "已开启 · 无法读取启动代理文件")
        }
    }

    @State private var nightlyTick = 0
    @State private var nightlyNote = ""

    private func nightlyEnable() {
        switch NightlyAgent.install(root: AppSettings.charoiteRoot) {
        case .done:
            nightlyNote = L.t("готово — ночь в \(NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript))), что застанет машину", "done — the night runs at \(NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript))), whichever finds the Mac awake", "完成 — 夜间任务在 \(NightlyAgent.text(of: NightlyAgent.slots(for: nightlyScript))) 运行，以 Mac 醒着的时刻为准")
        case .noScript:
            nightlyNote = L.t("scripts/nightly.sh не найден — проверьте путь установки", "scripts/nightly.sh not found — check the install path", "未找到 scripts/nightly.sh — 请检查安装路径")
        case .failed(let error):
            nightlyNote = L.t("не удалось: \(error)", "failed: \(error)", "失败：\(error)")
        }
        nightlyTick += 1
    }

    private func nightlyDisable() {
        NightlyAgent.uninstall()
        nightlyNote = L.t("выключен", "off", "已关闭")
        nightlyTick += 1
    }

    /// «N заметок · последняя встреча DD.MM» — по файловой системе, мгновенно.
    /// Обёртка для .task: считает в фоне и возвращает готовую строку.
    private nonisolated static func graphStatsInBackground() async -> String {
        await Task.detached(priority: .utility) { computeGraphStats() }.value
    }

    private nonisolated static func computeGraphStats() -> String {
        guard let graph = AppSettings.graphDir,
              let walker = FileManager.default.enumerator(
                at: graph, includingPropertiesForKeys: [.contentModificationDateKey],
                options: [.skipsHiddenFiles]) else { return "" }
        var notes = 0
        var lastMeeting: String?
        for case let url as URL in walker where url.pathExtension == "md" {
            notes += 1
            let name = url.deletingPathExtension().lastPathComponent
            let folder = url.deletingLastPathComponent().lastPathComponent
            if GraphFolders.meetings.contains(folder),
               name >= (lastMeeting ?? "") {
                lastMeeting = name
            }
        }
        guard notes > 0 else { return "" }
        var parts = [L.t("\(notes) заметок", "\(notes) notes", "\(notes) 条笔记")]
        if let m = lastMeeting { parts.append(L.t("последняя встреча \(String(m.prefix(10)))", "last meeting \(String(m.prefix(10)))", "最近会议 \(String(m.prefix(10)))")) }
        return parts.joined(separator: " · ")
    }

    /// Сколько файлов графа реально доступно поиску.
    ///
    /// Дефект, который это ловит, был невидим полностью: iCloud пометил папки
    /// «Люди», «Системы», «Встречи» флагом UF_HIDDEN, обходчик поиска их
    /// пропускал, и приложение честно отвечало «в памяти этого нет» про людей,
    /// с которыми встречи были на этой неделе. Ни ошибки, ни предупреждения —
    /// просто половина графа перестала существовать. Пока такие расхождения
    /// не показаны человеку, о них узнают случайно.
    private nonisolated static func countGraphFiles(_ graph: URL) -> (onDisk: Int, visible: Int) {
        let fm = FileManager.default
        var onDisk = 0, visible = 0
        // «На диске» — всё, кроме служебных папок с точкой в имени.
        guard let walker = fm.enumerator(at: graph, includingPropertiesForKeys: nil) else {
            return (0, 0)
        }
        for case let url as URL in walker where url.pathExtension == "md" {
            let service = url.pathComponents.contains { $0.hasPrefix(".") && $0.count > 1 }
            if service { continue }
            onDisk += 1
            let hidden = (try? url.resourceValues(forKeys: [.isHiddenKey]))?.isHidden ?? false
            if !hidden { visible += 1 }
        }
        return (onDisk, visible)
    }

    private func graphVisibility() -> String {
        guard let graph = AppSettings.graphDir else {
            return L.t("– граф не задан", "– graph not set", "– 未设置图谱")
        }
        let (onDisk, visible) = Self.countGraphFiles(graph)
        guard onDisk > 0 else { return L.t("✓ граф", "✓ graph", "✓ 图谱") }
        let hidden = onDisk - visible
        guard hidden > 0 else {
            return L.t("✓ граф: \(onDisk) заметок", "✓ graph: \(onDisk) notes", "✓ 图谱：\(onDisk) 条笔记")
        }
        // Поиск на флаг больше не смотрит, но человеку знать полезно: файлы с
        // ним не видны в Finder и могут пропасть из чужих инструментов.
        return L.t("✓ граф: \(onDisk) заметок, из них \(hidden) помечены скрытыми (iCloud)",
                   "✓ graph: \(onDisk) notes, \(hidden) flagged hidden by iCloud",
                   "✓ 图谱：\(onDisk) 条笔记，其中 \(hidden) 条被 iCloud 标记为隐藏")
    }

    private func runCheck() async {
        var parts: [String] = []
        // Демон живёт у корня КОДА (бандл или выбранная папка), а не данных:
        // при коде в приложении проверка по папке данных всегда была красной.
        let daemon = AppSettings.codeRoot.appendingPathComponent("src/daemon.py")
        parts.append(FileManager.default.fileExists(atPath: daemon.path)
                     ? L.t("✓ демон", "✓ daemon", "✓ 守护进程") : L.t("✗ демон не найден", "✗ daemon not found", "✗ 未找到守护进程"))
        if let url = URL(string: AppSettings.ollamaURL + "/api/tags") {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.connectionProxyDictionary = [:]
            cfg.timeoutIntervalForRequest = 4
            if let (data, _) = try? await URLSession(configuration: cfg).data(from: url) {
                parts.append("✓ Ollama")
                // семантический слой поиска живёт на bge-m3 — покажем сразу,
                // стоит ли она, вместо молчаливой лексической деградации
                let names = ((try? JSONSerialization.jsonObject(with: data) as? [String: Any])
                    .flatMap { $0["models"] as? [[String: Any]] } ?? [])
                    .compactMap { $0["name"] as? String }
                if names.contains(where: { $0.hasPrefix("bge-m3") }) {
                    // видно не только «модель есть», но и что индекс реально построен
                    // Полнота индекса, а не просто «сколько файлов»: индекс
                    // набирается фоном по 48 блоков за поиск, и пока он неполон,
                    // семантика молча работает вполсилы. Без этой строки
                    // человек видит «✓ семантика» и считает, что всё готово.
                    let indexed = await SemanticIndex.shared.count()
                    let chunks = await SemanticIndex.shared.totalChunks()
                    let total = AppSettings.graphDir.map { Self.countGraphFiles($0).onDisk } ?? 0
                    if indexed == 0 {
                        parts.append(L.t("✓ bge-m3 (индекс построится при первом поиске)", "✓ bge-m3 (index builds on first search)", "✓ bge-m3（首次搜索时建立索引）"))
                    } else if total > 0, indexed < total * 9 / 10 {
                        parts.append(L.t("◔ семантика: \(indexed) из \(total) заметок, \(chunks) блоков — индекс ещё набирается",
                                         "◔ semantics: \(indexed) of \(total) notes, \(chunks) chunks — still indexing",
                                         "◔ 语义：\(total) 条中已索引 \(indexed) 条，\(chunks) 个块——仍在建立索引"))
                    } else {
                        parts.append(L.t("✓ семантика: \(indexed) заметок, \(chunks) блоков",
                                         "✓ semantics: \(indexed) notes, \(chunks) chunks",
                                         "✓ 语义：\(indexed) 条笔记，\(chunks) 个块"))
                    }
                } else {
                    parts.append(L.t("– bge-m3 нет: ollama pull bge-m3", "– no bge-m3: ollama pull bge-m3", "– 缺少 bge-m3：ollama pull bge-m3"))
                }
            } else {
                parts.append(L.t("✗ Ollama не отвечает", "✗ Ollama not responding", "✗ Ollama 无响应"))
            }
        }
        parts.append(graphVisibility())
        check = parts.joined(separator: "  ")
    }
}

#endif
