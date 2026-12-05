import Foundation

/// Настройки приложения — всё локальное, персист в UserDefaults.
///
/// Никаких удалённых серверов по умолчанию: Ollama на этой машине, демон
/// суфлёра — из папки установки Charoite_audio, граф — из config.yaml суфлёра.
enum AppSettings {
    /// Папка данных: config/, transcripts/, recordings/, models/, logs/.
    ///
    /// Порядок: путь, выбранный человеком в Настройках → без вложенного кода
    /// (запуск из клона) — сам клон в домашней папке → при вложенном коде —
    /// рабочая папка приложения в Application Support.
    ///
    /// Клон `~/Charoite_audio` при вложенном коде больше НЕ подхватывается
    /// сам по наличию `src/daemon.py`. Папка данных — это ещё и
    /// `config/config.yaml` с `sufler.post_meeting_hook` (команда, которую
    /// демон запускает после каждой встречи через shell) и `models/`. Пока
    /// корень данных брался по первому попавшемуся клону, любой процесс без
    /// TCC-прав подкладывал пустой `~/Charoite_audio/src/daemon.py` и свой
    /// `config.yaml` — и подписанное приложение выполняло его команду после
    /// первой же встречи со своими правами на микрофон и экран. #328 закрыл
    /// эту дверь для кода, а для данных она оставалась (второе мнение по
    /// #328, 16.08). Тот, у кого данные в клоне, выбирает его явно — см.
    /// `legacyCloneAwaitsChoice` и предложение на экране «Сегодня».
    static var charoiteRoot: URL {
        if let chosen = explicitRoot { return chosen }
        return codeIsEmbedded ? workspaceRoot : legacyCloneRoot
    }

    /// Папка, выбранная человеком в Настройках (`charoite.root`); пусто — не выбрана.
    static var explicitRoot: URL? {
        guard let s = UserDefaults.standard.string(forKey: "charoite.root"), !s.isEmpty else { return nil }
        let standardizedPath = URL(fileURLWithPath: (s as NSString).expandingTildeInPath).standardizedFileURL.path
        return URL(fileURLWithPath: standardizedPath, isDirectory: true)
    }

    /// Клон репозитория в домашней папке — установка через терминал.
    static var legacyCloneRoot: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Charoite_audio")
    }

    /// В клоне есть данные или код: раньше приложение брало такую папку само.
    static var legacyCloneLooksUsed: Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: legacyCloneRoot.appendingPathComponent("config/config.yaml").path)
            || fm.fileExists(atPath: legacyCloneRoot.appendingPathComponent("src/daemon.py").path)
    }

    /// Откуда берётся папка данных — чистой функцией ради тестов и текста в интерфейсе.
    enum DataSource: Equatable {
        case chosenByHuman     // путь из Настроек
        case workspace         // Application Support: код в бандле, данные — человеку
        case legacyClone       // запуск из клона: данные рядом с кодом
    }

    static func dataSource(embedded: Bool, explicitRoot: Bool) -> DataSource {
        if explicitRoot { return .chosenByHuman }
        return embedded ? .workspace : .legacyClone
    }

    /// Клон в домашней папке выглядит рабочим, но при вложенном коде сам не
    /// берётся — решить должен человек, один раз и видимо.
    static func legacyCloneAwaitsChoice(embedded: Bool, explicitRoot: Bool,
                                        cloneLooksUsed: Bool) -> Bool {
        embedded && !explicitRoot && cloneLooksUsed
    }

    static var legacyCloneAwaitsChoice: Bool {
        legacyCloneAwaitsChoice(embedded: codeIsEmbedded, explicitRoot: explicitRoot != nil,
                                cloneLooksUsed: legacyCloneLooksUsed)
    }

    /// Разрешение запускать код демона из явно выбранной папки (разработка).
    ///
    /// Ключ `charoite.codeFromRoot`. Отсутствие ключа — прежний договор
    /// (#328): явный путь с `src/daemon.py` = код оттуда, это видно в
    /// Настройках. Предложение миграции папки данных пишет `false` явно:
    /// человек выбирает, ГДЕ ДАННЫЕ, а не чей код исполнять с правами
    /// приложения — эти два решения не должны склеиваться.
    static var codeFromRootAllowed: Bool {
        let d = UserDefaults.standard
        return d.object(forKey: "charoite.codeFromRoot") == nil ? true : d.bool(forKey: "charoite.codeFromRoot")
    }

    /// Человек согласился взять клон как папку данных: путь пишем явно, а
    /// разрешение на код из него — явно НЕ даём (см. `codeFromRootAllowed`).
    static func adoptLegacyCloneAsDataRoot() {
        let d = UserDefaults.standard
        d.set(false, forKey: "charoite.codeFromRoot")
        d.set("~/Charoite_audio", forKey: "charoite.root")
    }

    /// Код демона, вложенный в бандл: `Resources/charoite/src/daemon.py`.
    ///
    /// Без него вложенный python бесполезен — демон запускается как
    /// `src/daemon.py`, и папку репозитория пришлось бы клонировать, то есть
    /// «установка без терминала» осталась бы обещанием.
    static var embeddedCodeRoot: URL {
        Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/charoite")
    }

    static var codeIsEmbedded: Bool {
        FileManager.default.fileExists(
            atPath: embeddedCodeRoot.appendingPathComponent("src/daemon.py").path)
    }

    /// Куда писать данные, когда код лежит в подписанном бандле.
    ///
    /// Бандл доступен только на чтение, а записи, стенограммы, логи и модели
    /// принадлежат человеку. Application Support — штатное место для такого
    /// на macOS, и оно переживает переустановку приложения.
    static var workspaceRoot: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory,
                                            in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Application Support")
        let root = base.appendingPathComponent("Charoite", isDirectory: true)
        FileManager.default.createPrivateDirectory(at: root)
        return root
    }

    /// Откуда запускать код: вложенный в бандл, если рядом с данными его нет.
    ///
    /// Молчаливого предпочтения записываемой копии здесь больше нет.
    /// Приложение подписано и держит выданные ему права на микрофон и запись
    /// экрана; демон наследует их, запускаясь дочерним процессом. Пока код
    /// брался из первой попавшейся папки с `src/daemon.py`, любой процесс без
    /// TCC-прав мог подложить `~/Charoite_audio/src/daemon.py` — и Charoite
    /// выполнил бы его со своими разрешениями (аудит 16.08). Комментарий у
    /// запуска демона всё это время обещал обратное: «бандл подписан и
    /// доступен только на чтение».
    ///
    /// Правило: есть вложенный код — идём из бандла. Локальный код нужен
    /// разработчику, и это остаётся возможным: путь, ЯВНО выбранный
    /// человеком в Настройках (`charoite.root`), уважается — но он виден
    /// в интерфейсе, а не подхватывается сам.
    static func codeRoot(dataRoot: URL? = nil) -> URL {
        let data = dataRoot ?? charoiteRoot
        let localCode = data.appendingPathComponent("src/daemon.py").path
        let source = codeSource(embedded: codeIsEmbedded, explicitRoot: explicitRoot != nil,
                                localCodeExists: FileManager.default.fileExists(atPath: localCode),
                                codeFromRoot: codeFromRootAllowed)
        switch source {
        case .embedded: return embeddedCodeRoot
        case .chosenByHuman, .besideData: return data
        }
    }

    /// Решение о корне кода без обращения к диску и настройкам — для тестов
    /// и для внятного объяснения в интерфейсе.
    enum CodeSource: Equatable {
        case embedded          // подписанный бандл, только на чтение
        case chosenByHuman     // путь из Настроек: разработческая установка
        case besideData        // код лежит рядом с данными (клон репозитория)
    }

    static func codeSource(embedded: Bool, explicitRoot: Bool,
                           localCodeExists: Bool, codeFromRoot: Bool = true) -> CodeSource {
        if embedded && !explicitRoot { return .embedded }
        // явная папка данных ещё не разрешение исполнять её код: тумблер отдельный
        if embedded && !codeFromRoot { return .embedded }
        if localCodeExists { return explicitRoot ? .chosenByHuman : .besideData }
        return embedded ? .embedded : .besideData
    }

    static var codeRoot: URL { codeRoot(dataRoot: nil) }

    /// Найти исходную папку встроенного демо-графа с приоритетом языка UI
    /// (`demo/graph_en` / `demo/graph_zh` → `demo/graph`), сначала в папке данных,
    /// затем в корне кода. Проверяет, что по пути действительно директория.
    static func demoGraphSource(
        lang: String = L.lang,
        dataRoot: URL? = nil,
        codeRoot: URL? = nil,
        fm: FileManager = .default
    ) -> (relativePath: String, url: URL)? {
        let data = (dataRoot ?? charoiteRoot).standardizedFileURL
        let code = (codeRoot ?? self.codeRoot).standardizedFileURL
        let preferred: String = switch lang {
        case "en": "demo/graph_en"
        case "zh": "demo/graph_zh"
        default: "demo/graph"
        }
        let rels = preferred == "demo/graph" ? ["demo/graph"] : [preferred, "demo/graph"]
        let bases = data.path == code.path ? [data] : [data, code]
        for rel in rels {
            for base in bases {
                let candidate = base.appendingPathComponent(rel, isDirectory: true).standardizedFileURL
                var isDir: ObjCBool = false
                if fm.fileExists(atPath: candidate.path, isDirectory: &isDir), isDir.boolValue {
                    return (rel, candidate)
                }
            }
        }
        return nil
    }

    /// Проверяет, лежит ли путь внутри бандла приложения (`Contents/...`):
    /// писать `graph_dir` внутрь подписанного `.app` запрещено (ломает подпись и TCC).
    static func isInsideAppBundle(_ url: URL, bundleURL: URL = Bundle.main.bundleURL) -> Bool {
        let target = url.standardizedFileURL.path
        let bundle = bundleURL.standardizedFileURL.path
        guard bundle.hasSuffix(".app") else { return false }
        return target == bundle || target.hasPrefix(bundle + "/")
    }

    /// Подготовить записываемую копию демо-графа в папке данных пользователя.
    ///
    /// В бандловой поставке `demo/` лежит в `Contents/Resources/charoite/demo/`
    /// (read-only + подписанный `.app`). Копируем выбранный шаблон в
    /// `dataRoot/demo/graph*` с правами 0700/0600, чтобы никогда не писать внутрь бандла.
    static func materializeDemoGraph(
        lang: String = L.lang,
        dataRoot: URL? = nil,
        codeRoot: URL? = nil,
        bundleURL: URL = Bundle.main.bundleURL,
        fm: FileManager = .default
    ) -> URL? {
        let data = (dataRoot ?? charoiteRoot).standardizedFileURL
        guard let source = demoGraphSource(lang: lang, dataRoot: data, codeRoot: codeRoot, fm: fm) else {
            return nil
        }
        let dest = data.appendingPathComponent(source.relativePath, isDirectory: true).standardizedFileURL
        guard !isInsideAppBundle(dest, bundleURL: bundleURL) else { return nil }

        var isDir: ObjCBool = false
        if fm.fileExists(atPath: dest.path, isDirectory: &isDir) {
            return isDir.boolValue ? dest : nil
        }

        let parent = dest.deletingLastPathComponent()
        guard fm.createPrivateDirectory(at: parent) else { return nil }
        let staging = parent.appendingPathComponent(".\(dest.lastPathComponent).tmp-\(UUID().uuidString)",
                                                  isDirectory: true)
        do {
            try fm.copyItem(at: source.url, to: staging)
            hardenTreePermissions(at: staging, fm: fm)
            try fm.moveItem(at: staging, to: dest)
            return dest
        } catch {
            try? fm.removeItem(at: staging)
            return nil
        }
    }

    private static func hardenTreePermissions(at root: URL, fm: FileManager) {
        try? fm.setAttributes([.posixPermissions: PrivateFiles.dirMode], ofItemAtPath: root.path)
        guard let walker = fm.enumerator(at: root, includingPropertiesForKeys: [.isDirectoryKey]) else { return }
        for case let item as URL in walker {
            let isDir = (try? item.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
            let mode = isDir ? PrivateFiles.dirMode : PrivateFiles.fileMode
            try? fm.setAttributes([.posixPermissions: mode], ofItemAtPath: item.path)
        }
    }

    /// Подготовить процесс python: интерпретатор, рабочий каталог кода и
    /// корень данных в окружении.
    ///
    /// Собрано в одну функцию намеренно: штатные запуски python раньше
    /// сами склеивали путь — они разъезжались при первой же правке.
    /// С разведёнными корнями цена расхождения выше: процесс, запущенный из
    /// бандла без CHAROITE_ROOT, попытается писать в подписанную папку.
    /// `executable` нужен контурам, где готовая команда оборачивает python
    /// (`/usr/bin/nice`) или была собрана до перехода в detached-задачу.
    /// `extraEnvironment` ложится до `CHAROITE_ROOT`: перекрыть корень данных
    /// параметром нельзя (установщик Nemotron, №622).
    /// Захваченный контракт запуска Python-скрипта: `codeRoot` строится только
    /// внутри `AppSettings.codeRoot(dataRoot:)`, без произвольной подмены снаружи.
    struct PythonScope: Equatable, Sendable {
        let dataRoot: URL
        let codeRoot: URL
        let executable: URL

        fileprivate init(dataRoot: URL, codeRoot: URL, executable: URL) {
            self.dataRoot = dataRoot
            self.codeRoot = codeRoot
            self.executable = executable
        }

        static func resolve(root: URL? = nil) -> PythonScope {
            let resolvedData = URL(
                fileURLWithPath: (root ?? AppSettings.charoiteRoot).standardizedFileURL.path,
                isDirectory: true)
            let resolvedCode = URL(
                fileURLWithPath: AppSettings.codeRoot(dataRoot: resolvedData).standardizedFileURL.path,
                isDirectory: true)
            let resolvedExec = URL(
                fileURLWithPath: AppSettings.pythonExecutable(root: resolvedData).standardizedFileURL.path,
                isDirectory: false)
            return PythonScope(
                dataRoot: resolvedData,
                codeRoot: resolvedCode,
                executable: resolvedExec)
        }
    }

    static func preparePython(
        _ process: Process,
        root: URL? = nil,
        executable: URL? = nil,
        extraEnvironment: [String: String] = [:]
    ) {
        let dataRoot = root ?? charoiteRoot
        process.executableURL = executable ?? pythonExecutable(root: dataRoot)
        process.currentDirectoryURL = codeRoot(dataRoot: dataRoot)
        applyPythonEnvironment(process, dataRoot: dataRoot, extraEnvironment: extraEnvironment)
    }

    static func preparePython(
        _ process: Process,
        scope: PythonScope,
        extraEnvironment: [String: String] = [:]
    ) {
        process.executableURL = scope.executable
        process.currentDirectoryURL = scope.codeRoot
        applyPythonEnvironment(process, dataRoot: scope.dataRoot, extraEnvironment: extraEnvironment)
    }

    private static func applyPythonEnvironment(
        _ process: Process,
        dataRoot: URL,
        extraEnvironment: [String: String]
    ) {
        var env = ProcessInfo.processInfo.environment
        env.merge(extraEnvironment) { _, new in new }
        env["CHAROITE_ROOT"] = dataRoot.path
        process.environment = env
    }

    /// Путь к скрипту поставки — он лежит рядом с кодом, а не с данными.
    static func scriptPath(_ relative: String, root: URL? = nil) -> String {
        codeRoot(dataRoot: root).appendingPathComponent(relative).path
    }

    static let defaultOllamaURL = "http://localhost:11434"

    /// Решение по адресу LLM-сервера: тот же договор, что у `privacy.py`.
    ///
    /// Приложение — второй путь наружу, которого питоновские правила не
    /// видели. Поле в настройках принимало любой адрес с хостом, и на него
    /// уходили чанки семантического индекса (весь архив встреч) и живая
    /// стенограмма — при том, что демон на этом же конфиге отказывается
    /// работать через `privacy.llm_base_url`. Обещание «ничего не уходит с
    /// этой машины» держал один слой из двух (аудиты 0.45.0 P1-5,
    /// 0.46.0 P0-6).
    ///
    /// Правило повторяет питон дословно: loopback проходит всегда,
    /// остальное — только при явном `llm.allow_remote: true` в
    /// `config/config.yaml`, и никогда под рубильником `CHAROITE_NO_CLOUD`
    /// / `SUFLER_NO_CLOUD`. Молчание конфига — это «нет».
    enum RemoteHostDecision: Equatable {
        /// Адрес разрешён — им и пользуемся.
        case allowed(String)
        /// Адрес отвергнут: работаем локально, но человек должен это увидеть.
        /// В параметрах — сам адрес и причина, чтобы показать их в настройках.
        case rejected(url: String, reason: String)
    }

    static var ollamaURLDecision: RemoteHostDecision {
        let raw = (UserDefaults.standard.string(forKey: "charoite.ollama") ?? "")
            .trimmingCharacters(in: .whitespaces)
        guard let u = URL(string: raw), let host = u.host, !host.isEmpty else {
            return .allowed(defaultOllamaURL)      // поле пустое или мусор — дефолт
        }
        let url = raw.hasSuffix("/") ? String(raw.dropLast()) : raw
        if isLoopbackHost(host) { return .allowed(url) }

        let env = ProcessInfo.processInfo.environment
        for key in ["CHAROITE_NO_CLOUD", "SUFLER_NO_CLOUD"] where !(env[key] ?? "").isEmpty {
            return .rejected(
                url: url,
                reason: L.t(
                    "адрес указывает не на эту машину, а рубильник \(key) запрещает любой выход наружу",
                    "the address points off this Mac, and \(key) forbids any outbound network requests",
                    "该地址指向本机之外，且开关 \(key) 禁止任何对外网络请求"))
        }
        if configFlag("allow_remote") {
            return .allowed(url)
        }
        return .rejected(
            url: url,
            reason: L.t(
                "адрес указывает не на эту машину. Чароит локальный по умолчанию: чтобы обращаться к другому хосту, поставьте в config/config.yaml явное llm.allow_remote: true",
                "the address points off this Mac. Charoite is local by default: to reach another host, set llm.allow_remote: true in config/config.yaml",
                "该地址指向本机之外。Charoite 默认仅在本地运行：如需访问其他主机，请在 config/config.yaml 中显式设置 llm.allow_remote: true"))
    }

    /// Адрес, по которому реально ходим. Отвергнутый адрес не подменяем молча —
    /// причина доступна через `ollamaURLRejection` и показывается в настройках.
    static var ollamaURL: String {
        switch ollamaURLDecision {
        case .allowed(let url): return url
        case .rejected: return defaultOllamaURL
        }
    }

    /// Непустое, если адрес из настроек отвергнут: (адрес, причина).
    static var ollamaURLRejection: (url: String, reason: String)? {
        if case .rejected(let url, let reason) = ollamaURLDecision {
            return (url, reason)
        }
        return nil
    }

    /// Указывает ли хост на эту машину: имена + разбор IP, всё остальное
    /// (имя машины, .local, домен) — не сюда.
    ///
    /// Строже питона ровно в одном месте, и это осознанно (аудит 16.08):
    /// `privacy._is_loopback` отвергает `0.0.0.0`, потому что
    /// `ipaddress` не считает его петлёй, — а как адрес НАЗНАЧЕНИЯ он
    /// ведёт на эту же машину, и запрос никуда не уходит. Здесь он
    /// разрешён; расхождение не про приватность, а про строгость разбора,
    /// и раньше комментарий обещал дословное повторение питона — врал.
    static func isLoopbackHost(_ host: String) -> Bool {
        let h = host.lowercased()
        if ["localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]"].contains(h) { return true }
        if h.hasPrefix("127.") {
            let parts = h.split(separator: ".")
            return parts.count == 4 && parts.allSatisfy { UInt8($0) != nil }
        }
        return false
    }

    /// Папка графа Obsidian — читается из config/config.yaml суфлёра
    /// (sufler.graph_dir), чтобы не настраивать одно и то же дважды.
    /// CHAROITE_GRAPH_DIR или SUFLER_GRAPH_DIR перекрывает конфиг (скрины и
    /// тесты на демо-графе). Оба имени — с тем же приоритетом, что у Python
    /// (`src/graphs.py`): демон получает окружение приложения, и одно имя на
    /// одной стороне давало бы UI на одном графе, а запись — на другом.
    static let graphDirEnvNames = ["CHAROITE_GRAPH_DIR", "SUFLER_GRAPH_DIR"]

    static var graphDir: URL? {
        graphDir(root: charoiteRoot)
    }

    static func graphDir(root: URL) -> URL? {
        for name in graphDirEnvNames {
            if let env = ProcessInfo.processInfo.environment[name],
               !env.trimmingCharacters(in: .whitespaces).isEmpty {
                return resolvePath(env, relativeTo: root)
            }
        }
        if let v = configValue("graph_dir", root: root) {
            return resolvePath(v, relativeTo: root)
        }
        return nil
    }

    /// Относительный путь в config.yaml считается от корня установки — так же,
    /// как его видит Python-демон с `currentDirectoryURL = charoiteRoot`.
    /// Иначе документированный `graph_dir: demo/graph` работал в демоне, но
    /// приложение искало граф относительно случайной текущей папки .app.
    static func resolvePath(_ raw: String, relativeTo root: URL) -> URL {
        let expanded = (raw as NSString).expandingTildeInPath
        let resolved: URL
        if (expanded as NSString).isAbsolutePath {
            resolved = URL(fileURLWithPath: expanded).standardizedFileURL
        } else {
            resolved = root.appendingPathComponent(expanded).standardizedFileURL
        }
        return URL(fileURLWithPath: resolved.path)
    }

    /// Язык интерфейса: та же настройка, что у документов встреч
    /// (sufler.language: ru|en|zh) — продукт переключается одним ключом,
    /// а не системной локалью. CHAROITE_UI_LANG перекрывает (скрины/тесты).
    static var uiLanguage: String {
        if let env = ProcessInfo.processInfo.environment["CHAROITE_UI_LANG"],
           ["ru", "en", "zh"].contains(env) { return env }
        if let v = configValue("language"), ["ru", "en", "zh"].contains(v) { return v }
        return "ru"
    }

    /// Лёгкий разбор одной строки config.yaml, без YAML-зависимости.
    /// Ключ ищется по всему файлу (stt.language и sufler.language совпадают
    /// по имени — берём последнее вхождение: sufler-секция ниже stt).
    /// Спрашивать ли GitHub о последнем выпуске.
    ///
    /// Единственный исходящий запрос, который делает приложение само:
    /// публичный GET за номером версии, без токена и без данных о человеке.
    /// Выключается `sufler.check_updates: false` в конфиге и общим рубильником
    /// `CHAROITE_NO_CLOUD` — тем же, что запрещает облачные шаги: кто выключил
    /// облако целиком, не ждёт от приложения похода в сеть за версией.
    static var checkUpdates: Bool {
        if cloudForbiddenByEnvironment { return false }
        return configValue("check_updates")?.lowercased() != "false"
    }

    /// Общий рубильник облака из окружения: экран настроек показывает его
    /// состояние рядом с тумблером проверки версии, а не притворяется, что
    /// тумблер что-то решает, когда решение уже принято снаружи.
    static var cloudForbiddenByEnvironment: Bool {
        // Непустое значение, как у демона (src/privacy.py): `CHAROITE_NO_CLOUD=`
        // там облако не запрещает, и приложение не должно спорить с ним.
        let env = ProcessInfo.processInfo.environment
        return ["CHAROITE_NO_CLOUD", "SUFLER_NO_CLOUD"]
            .contains { !(env[$0] ?? "").isEmpty }
    }

    static func configValue(_ key: String) -> String? {
        configValue(key, root: charoiteRoot)
    }

    /// Значение ключа в конфиге данного корня: служба, начавшая долгое
    /// действие, держит корень с его начала, а не перечитывает настройку.
    static func configValue(_ key: String, root: URL) -> String? {
        let cfg = root.appendingPathComponent("config/config.yaml")
        guard let text = try? String(contentsOf: cfg, encoding: .utf8) else { return nil }
        return parseValue(key, in: text)
    }

    /// Интерпретатор, которым запускается python-контур.
    ///
    /// Порядок осознанный:
    /// 1. **Вложенный в бандл** (`Contents/Resources/python`) — с ним
    ///    установка не начинается с терминала: ни git clone, ни venv, ни pip.
    ///    Переносимая сборка CPython, независимая от Homebrew.
    /// 2. **`.venv` рядом с репозиторием** — как было раньше. Разработчик и
    ///    тот, кто ставил руками, не должны ничего замечать.
    ///
    /// Возвращаем путь, а не факт наличия: вызывающих десять штук, и каждый
    /// раньше собирал `.venv/bin/python` сам — расходились бы по одному.
    /// `root` передают те вызовы, которые уже принимают корень параметром —
    /// им подменяют путь тесты. Игнорировать его значило бы сделать их
    /// непроверяемыми: поймано тестами при переходе на вложенный контур.
    static func pythonExecutable(root: URL? = nil) -> URL {
        let embedded = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Resources/python/bin/python3")
        if FileManager.default.isExecutableFile(atPath: embedded.path) { return embedded }
        return (root ?? charoiteRoot).appendingPathComponent(".venv/bin/python")
    }

    static var pythonExecutable: URL { pythonExecutable(root: nil) }

    /// Контур взят из бандла — то есть терминал при установке не понадобился.
    static var pythonIsEmbedded: Bool {
        pythonExecutable.path.contains("Contents/Resources/python")
    }

    /// Записать значение в `config/config.yaml` — без YAML-зависимости.
    ///
    /// До этого приложение конфиг только читало, и два обязательных поля —
    /// имя владельца и папка графа — человек правил в текстовом редакторе.
    /// Для «поставил и работает» это лишний шаг: те же два поля спрашивает
    /// мастер первого запуска.
    ///
    /// Возвращает false, если файла нет и создать его не удалось: молчаливый
    /// отказ здесь означал бы «настроил, а ничего не изменилось».
    ///
    /// Две поправки после аудита 0.46.0 (P0-7), из-за которых на чистой
    /// машине не работало вообще ничего:
    ///
    /// 1. **Образец искали в папке ДАННЫХ.** В бандловой установке он лежит
    ///    в поставке (`Contents/Resources/charoite/config/`), то есть в
    ///    корне КОДА — у нового пользователя в папке данных нет ни его, ни
    ///    самого конфига. Копирование падало, мастер молча ничего не
    ///    сохранял. Теперь смотрим оба корня: сначала данные (ручная
    ///    установка), потом код (бандл).
    /// 2. **Каталог `config/` никто не создавал.** `copyItem` в
    ///    несуществующую папку — ошибка, и на свежей установке она случалась
    ///    всегда, потому что папку данных до первого запуска никто не
    ///    размечает.
    /// Несколько ключей одной записью файла.
    ///
    /// По ключу за раз профиль ложился в конфиг частями: модели записались,
    /// флаги нет — и человек оставался с гибридом старого и нового набора,
    /// который ничем себя не выдаёт (ревью 19.08, DeepSeek). Пишем всё или
    /// ничего.
    @discardableResult
    static func setConfigValues(_ pairs: [(key: String, value: String)]) -> Bool {
        guard !pairs.isEmpty else { return true }
        guard let cfg = ensureConfigExists(),
              var text = try? String(contentsOf: cfg, encoding: .utf8) else { return false }
        for pair in pairs {
            text = replacing(pair.key, with: pair.value, in: text)
        }
        return (try? text.write(to: cfg, atomically: true, encoding: .utf8)) != nil
    }

    /// Путь к config.yaml, создавая его из образца при первом запуске.
    private static func ensureConfigExists() -> URL? {
        let cfg = charoiteRoot.appendingPathComponent("config/config.yaml")
        let fm = FileManager.default
        if !fm.fileExists(atPath: cfg.path) {
            // Папка данных на первом запуске пуста — размечаем сами.
            guard (try? fm.createDirectory(at: cfg.deletingLastPathComponent(),
                                           withIntermediateDirectories: true)) != nil else {
                return nil
            }
            guard let example = configExampleURL,
                  (try? fm.copyItem(at: example, to: cfg)) != nil else { return nil }
        }
        return cfg
    }

    @discardableResult
    static func setConfigValue(_ key: String, _ value: String) -> Bool {
        setConfigValues([(key, value)])
    }

    /// Образец конфига из поставки: в ручной установке лежит рядом с данными,
    /// в бандловой — внутри приложения. Ищем в обоих корнях, потому что
    /// «код в поставке, данные у человека» — это две разные папки.
    static var configExampleURL: URL? {
        let candidates = [
            charoiteRoot.appendingPathComponent("config/config.example.yaml"),
            codeRoot.appendingPathComponent("config/config.example.yaml"),
        ]
        return candidates.first { FileManager.default.fileExists(atPath: $0.path) }
    }

    /// Замена значения ключа в тексте конфига. Чистая функция — под тестом.
    ///
    /// Правим ПОСЛЕДНЕЕ вхождение по той же причине, по какой его читает
    /// parseValue: одинаковые имена ключей встречаются в разных секциях, и
    /// секция sufler лежит ниже. Значение всегда в кавычках: путь с пробелом
    /// или имя с двоеточием иначе ломают YAML молча.
    static func replacing(_ key: String, with value: String, in text: String) -> String {
        var lines = text.components(separatedBy: "\n")
        let escaped = value.replacingOccurrences(of: "\"", with: "\\\"")
        var target: Int?
        for (i, line) in lines.enumerated()
        where line.trimmingCharacters(in: .whitespaces).hasPrefix(key + ":") {
            target = i
        }
        if let i = target {
            lines[i] = rewritten(lines[i], key: key, escaped: escaped)
            return lines.joined(separator: "\n")
        }
        // Ключа нет вовсе — дописываем в секцию sufler, а не в конец файла:
        // в корне YAML он ничего не настроит. Отступ — как у детей секции:
        // литерал в два пробела у секции с детьми в четыре ломал YAML.
        switch suflerSection(in: lines) {
        case .found(_, let end, let indent):
            lines.insert("\(indent)\(key): \"\(escaped)\"", at: end)
            return lines.joined(separator: "\n")
        case .absent:
            return text + "\nsufler:\n  \(key): \"\(escaped)\"\n"
        case .unsupported:
            // Сломать YAML хуже, чем не записать: после сломанного файла
            // демон не стартует. Сигнал отказа мастеру — №640.
            return text
        }
    }

    /// Строка ключа с новым значением: отступ и комментарий справа — прежние
    /// (комментарий объясняет поле человеку).
    private static func rewritten(_ line: String, key: String, escaped: String) -> String {
        let indent = String(line.prefix { $0 == " " })
        let comment = line.range(of: " #").map { String(line[$0.lowerBound...]) } ?? ""
        return "\(indent)\(key): \"\(escaped)\"\(comment)"
    }

    /// Замена ключа только внутри последней секции `sufler:` — её читает PyYAML.
    /// Ключ в первой (мёртвой) секции не трогаем, в последней нет — дописываем
    /// в её конец (сверка out1 №6).
    static func replacingInSufler(_ key: String, with value: String, in text: String) -> CASText {
        var lines = text.components(separatedBy: "\n")
        let escaped = value.replacingOccurrences(of: "\"", with: "\\\"")
        switch suflerSection(in: lines) {
        case .found(let header, let end, let indent):
            if let i = (header + 1..<end).last(where: {
                lines[$0].trimmingCharacters(in: .whitespaces).hasPrefix(key + ":")
            }) {
                guard let comment = simpleValueComment(in: lines, at: i, key: key, indent: indent) else {
                    return .unsupported(L.t("значение сложной формы — поправьте config.yaml руками",
                                            "the key value has a complex form — edit config.yaml by hand",
                                            "该键的值格式复杂——请手动编辑 config.yaml"))
                }
                let cr = lines[i].hasSuffix("\r") ? "\r" : ""
                lines[i] = "\(indent)\(key): \"\(escaped)\"" + (comment.isEmpty ? "" : " \(comment)") + cr
            } else {
                lines.insert("\(indent)\(key): \"\(escaped)\"", at: end)
            }
            return .text(lines.joined(separator: "\n"))
        case .absent:
            // Секции по заголовку нет, а слово `sufler` в тексте есть: `sufler :`,
            // BOM, кавычки — секцию не распознали, и `replacing` переписал бы
            // строку мимо белого списка или дописал второй блок (круг fix6, Haiku C-1, C-2).
            if text.contains("sufler") {
                return .unsupported(L.t("секция sufler записана непривычно — поправьте config.yaml руками",
                                        "the sufler section has an unusual form — edit config.yaml by hand",
                                        "sufler 段格式不常见——请手动编辑 config.yaml"))
            }
            return .text(replacing(key, with: value, in: text))
        case .unsupported(let reason):
            return .unsupported(reason)
        }
    }

    /// Белый список формы значения (круг fix5): переписать строку ключа можно, только если
    /// 1) ключ стоит ровно на отступе детей секции (глубже — строка внутри чужого значения);
    /// 2) значение на строке ключа — законченный однострочный скаляр: голое слово из
    ///    `[A-Za-z0-9_.-]`, `"…"` без `"` и `\` внутри или `'…'`, дальше только комментарий;
    /// 3) первая следующая строка, не пустая и не комментарий, не глубже ключа (или конца нет).
    /// Возвращает комментарий строки (`""` — его нет) или `nil` — отказ, файл не трогать.
    /// Ложный отказ на экзотике дешевле сломанного YAML; разбор формы для чтения — долг №640.
    private static func simpleValueComment(in lines: [String], at i: Int, key: String,
                                           indent: String) -> String? {
        let pattern = "^" + NSRegularExpression.escapedPattern(for: indent + key)
            + #":[ ]+([A-Za-z0-9_.-]+|"[^"\\]*"|'[^']*')[ ]*(#.*)?\r?$"#
        let line = lines[i]
        guard let re = try? NSRegularExpression(pattern: pattern),
              let m = re.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)) else { return nil }
        let comment = Range(m.range(at: 2), in: line).map {
            String(line[$0]).trimmingCharacters(in: CharacterSet(charactersIn: "\r"))
        } ?? ""
        if let j = (i + 1..<lines.count).first(where: {
            let t = lines[$0].trimmingCharacters(in: .whitespacesAndNewlines)
            return !t.isEmpty && !t.hasPrefix("#")
        }) {
            let lead = lines[j].prefix { $0 == " " || $0 == "\t" }
            if lead.contains("\t") || lead.count > indent.count { return nil }
        }
        return comment
    }

    /// Исход условной записи ключа.
    enum ConfigCAS: Equatable {
        case written
        /// Значение в момент записи не то, что ждали; файл не тронут.
        case changed(current: String?)
        case failed(reason: String)
    }

    /// Ядро условной записи — текст без файла.
    enum CASText: Equatable {
        case text(String)
        case changed(String?)
        case unsupported(String)
    }

    /// Записать ключ, только если его сырое значение всё ещё `expected`
    /// (`nil` — ключа нет или он пуст). Сравнение строковое, точное: регистр и
    /// голое `off` нормализует только Python, здесь нормализации нет (№622).
    ///
    /// Новый текст до записи сверяет `ConfigEditCheck` — тот же `yaml.safe_load`,
    /// что у демона (круг fix6): отказ проверки — файл не трогаем. Пока идёт
    /// проверка, файл могли изменить: перед записью он перечитывается и обязан
    /// совпасть с прочитанным байт в байт (CAS), а `recheck` ещё раз спрашивает
    /// допуск (запись встречи, выход, смена корня). Между перечтением и записью
    /// `await` нет. Файла нет — отказ: образец несёт `diarize_backend: sherpa`,
    /// а `ensureConfigExists` берёт `charoiteRoot`, а не `root`; файл создаёт
    /// мастер первого запуска.
    @MainActor
    static func setConfigValueIfUnchanged(_ key: String, expected: String?, value: String, root: URL,
                                          recheck: @MainActor () -> String? = { nil }) async -> ConfigCAS {
        let cfg = root.appendingPathComponent("config/config.yaml")
        guard FileManager.default.fileExists(atPath: cfg.path) else {
            return .failed(reason: L.t("config.yaml ещё нет — сначала пройдите первый запуск",
                                       "config.yaml does not exist yet — finish the first run first",
                                       "config.yaml 尚不存在——请先完成首次运行"))
        }
        let bytes: Data
        do {
            bytes = try Data(contentsOf: cfg)
        } catch {
            return .failed(reason: error.localizedDescription)
        }
        guard let text = String(data: bytes, encoding: .utf8) else {
            return .failed(reason: L.t("config.yaml не в UTF-8", "config.yaml is not UTF-8", "config.yaml 不是 UTF-8"))
        }
        switch replacingIfUnchanged(key, expected: expected, value: value, in: text) {
        case .changed(let current):
            return .changed(current: current)
        case .unsupported(let reason):
            return .failed(reason: reason)
        case .text(let updated):
            if let reason = await ConfigEditCheck.current.refusal(old: text, new: updated, key: key,
                                                                  expected: expected, value: value, root: root) {
                return .failed(reason: reason)
            }
            // Сравнение байтов, а не строк: `==` у String — каноническая
            // эквивалентность Unicode, иная нормализация прошла бы как «не менялся».
            guard let again = try? Data(contentsOf: cfg) else {
                return .failed(reason: L.t("config.yaml пропал во время проверки", "config.yaml vanished during the check",
                                           "检查期间 config.yaml 消失了"))
            }
            guard again == bytes else {
                return .changed(current: parseValue(key, in: String(bytes: again, encoding: .utf8) ?? ""))
            }
            if let reason = recheck() { return .failed(reason: reason) }
            do {
                try updated.write(to: cfg, atomically: true, encoding: .utf8)
                return .written
            } catch {
                return .failed(reason: error.localizedDescription)
            }
        }
    }

    /// Чистое ядро условной записи: значение не `expected` — `.changed`;
    /// секцию sufler правкой строки не поправить — `.unsupported`; иначе — текст
    /// после `replacingInSufler`.
    static func replacingIfUnchanged(_ key: String, expected: String?, value: String,
                                     in text: String) -> CASText {
        let current = parseValue(key, in: text)
        guard current == expected else { return .changed(current) }
        return replacingInSufler(key, with: value, in: text)
    }

    /// Где в тексте конфига секция `sufler:` и куда в неё дописывать ключ.
    enum SuflerSection: Equatable {
        /// `header` — строка заголовка; `end` — место вставки (сразу после
        /// последней строки секции с отступом); `indent` — отступ детей.
        case found(header: Int, end: Int, indent: String)
        case absent
        /// Секция есть, но дописать в неё строкой нельзя — причина человеку.
        case unsupported(String)
    }

    /// Общий расчёт секции для `replacing`, `settingFlag` и условной записи.
    ///
    /// Заголовок — ПОСЛЕДНЯЯ строка `sufler:` с нулевым отступом: `parseValue`
    /// и PyYAML читают последнюю секцию, ключ во вложенной или первой PyYAML
    /// потерял бы молча. Секция кончается на первой непустой строке без
    /// отступа, кроме комментария. Вставка — после последней строки с
    /// отступом, а не перед пустыми строками и комментариями, которые
    /// отделяют следующую секцию.
    static func suflerSection(in lines: [String]) -> SuflerSection {
        guard let header = lines.lastIndex(where: { $0.hasPrefix("sufler:") }) else {
            return .absent
        }
        let rest = lines[header].dropFirst("sufler:".count)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !rest.isEmpty && !rest.hasPrefix("#") {
            return .unsupported(L.t(
                "секция sufler записана в одну строку — поправьте config.yaml руками",
                "the sufler section is written on one line — fix config.yaml by hand",
                "sufler 段写在了一行里——请手动修改 config.yaml"))
        }
        var insertAt = header + 1
        var indent: String?
        var i = header + 1
        while i < lines.endIndex {
            let line = lines[i]
            let t = line.trimmingCharacters(in: .whitespacesAndNewlines)
            defer { i += 1 }
            if t.isEmpty { continue }
            let indented = line.hasPrefix(" ") || line.hasPrefix("\t")
            if !indented {
                if t.hasPrefix("#") { continue }   // комментарий с нулевым отступом секцию не кончает
                break
            }
            insertAt = i + 1
            if indent == nil, !t.hasPrefix("#") {
                let prefix = String(line.prefix(while: { $0 == " " || $0 == "\t" }))
                if prefix.contains("\t") {
                    return .unsupported(L.t(
                        "в секции sufler отступ табом — YAML так не читает, поправьте config.yaml",
                        "the sufler section is indented with a tab — YAML does not read that, fix config.yaml",
                        "sufler 段使用了制表符缩进——YAML 无法读取，请修改 config.yaml"))
                }
                indent = prefix
            }
        }
        return .found(header: header, end: insertAt, indent: indent ?? "  ")
    }

    /// Отделено от чтения файла ради тестов: разбор — чистая функция.
    ///
    /// Три ловушки, каждая давала молчаливый отказ.
    /// • CRLF: `.whitespaces` не включает `\r`, и путь графа получал хвостовой
    ///   возврат каретки — каталог «не существовал», архив молчал, а язык
    ///   «en\r» не совпадал ни с одним значением и откатывался на русский.
    ///   Файл с CRLF появляется сам: редактор на Windows, шара, копипаст.
    /// • `#` внутри значения: `graph_dir: "~/Vault #1"` резался до `~/Vault`.
    /// • Блочный скаляр (`key: >`) давал значение «>» — то есть относительный
    ///   путь от рабочего каталога приложения.
    static func parseValue(_ key: String, in text: String) -> String? {
        var found: String?
        for rawLine in text.split(whereSeparator: \.isNewline) {
            let t = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            guard t.hasPrefix(key + ":") else { continue }
            var v = t.dropFirst(key.count + 1)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !v.hasPrefix(">"), !v.hasPrefix("|") else { continue }  // блочный скаляр не наш случай
            if let quote = v.first, quote == "\"" || quote == "'" {
                // Значение в кавычках: берём ровно до закрывающей кавычки,
                // всё после неё — комментарий. Раньше комментарий у такой
                // строки не отсекался вовсе, и в поле мастера приезжало
                //   Мария"           # метка вашего микрофона
                // (найдено на живом экране 07.08, когда конфиг стал писаться
                // из приложения — а оно пишет значения в кавычках всегда:
                // путь с пробелом или имя с двоеточием иначе ломают YAML).
                let body = v.dropFirst()
                if let close = body.firstIndex(of: quote) {
                    v = String(body[..<close])
                } else {
                    v = String(body)   // кавычка не закрыта — берём остаток
                }
            } else if let hash = v.range(of: " #") {   // комментарий отделён пробелом
                v = String(v[..<hash.lowerBound])
            }
            v = v.trimmingCharacters(in: .whitespacesAndNewlines)
            v = v.trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
            v = v.trimmingCharacters(in: .whitespacesAndNewlines)
            if !v.isEmpty { found = v }
        }
        return found
    }

    /// Логический ключ конфига. Отсутствует или не распознан — `false`:
    /// для облачных разрешений безопасный дефолт — «нельзя».
    ///
    /// Список ровно тот, что питон считает разрешением: PyYAML разбирает
    /// true/yes/on в булево True, и `is True` в privacy.py его принимает.
    /// «1» PyYAML читает числом — питон отказывает, значит и здесь нельзя:
    /// тумблер в UI не имеет права показывать «включено» там, где демон
    /// скажет «нет».
    static func configFlag(_ key: String) -> Bool {
        let cfg = charoiteRoot.appendingPathComponent("config/config.yaml")
        guard let text = try? String(contentsOf: cfg, encoding: .utf8) else { return false }
        return parseBool(key, in: text) == true
    }

    /// Ровно те токены, которые PyYAML читает как булево (регистр — как у
    /// PyYAML, без «tRUE»). Всё остальное для питона — строка или число.
    private static let yamlTrue: Set<String> = ["true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"]
    private static let yamlFalse: Set<String> = ["false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"]

    /// Логическое значение ключа так, как его прочитает демон: `true` только
    /// для ГОЛОГО булева токена. `allow_remote: "true"` — в кавычках — для
    /// PyYAML строка, и `privacy.py` (`is True`) отказывает; `parseValue`
    /// кавычки снимает, и приложение по нему разрешало удалённый хост там,
    /// где демон падал на старте (аудит DeepSeek 16.08). Мастер конфига
    /// пишет значения в кавычках всегда — расхождение было штатным.
    /// Отсутствие, кавычки, «1», мусор — `nil`.
    static func parseBool(_ key: String, in text: String) -> Bool? {
        var found: Bool?
        var seen = false
        for rawLine in text.split(whereSeparator: \.isNewline) {
            let t = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            guard t.hasPrefix(key + ":") else { continue }
            var v = t.dropFirst(key.count + 1).trimmingCharacters(in: .whitespacesAndNewlines)
            if let hash = v.range(of: " #") { v = String(v[..<hash.lowerBound]) }
            if v.hasPrefix("#") { v = "" }
            v = v.trimmingCharacters(in: .whitespacesAndNewlines)
            seen = true
            if yamlTrue.contains(v) { found = true }
            else if yamlFalse.contains(v) { found = false }
            else { found = nil }          // кавычки, число, пусто — не булево
        }
        return seen ? found : nil
    }

    /// Переписать логический ключ в config.yaml суфлёра.
    ///
    /// Приложение не тащит YAML-зависимость ради одного тумблера: правится
    /// ровно та строка, где ключ уже объявлен, остальной файл — включая
    /// комментарии, которыми конфиг и документирован — не трогается.
    /// Ключа в файле нет — не дописываем: значит конфиг не от этой версии,
    /// и молча менять его структуру опаснее, чем отказать.
    @discardableResult
    static func setConfigFlag(_ key: String, _ value: Bool) -> Bool {
        let cfg = charoiteRoot.appendingPathComponent("config/config.yaml")
        guard let text = try? String(contentsOf: cfg, encoding: .utf8),
              let out = settingFlag(key, value, in: text) else { return false }
        do {
            try out.write(to: cfg, atomically: true, encoding: .utf8)
            return true
        } catch {
            return false
        }
    }

    /// Ядро `setConfigFlag` без файла — под тест. `nil` — ключа нет и
    /// вставить его некуда: файл не трогаем.
    static func settingFlag(_ key: String, _ value: Bool, in text: String) -> String? {
        var out: [String] = []
        var done = false
        for line in text.components(separatedBy: "\n") {
            let t = line.trimmingCharacters(in: .whitespaces)
            if !done, t.hasPrefix(key + ":") {
                // отступ сохраняем — ключ живёт внутри секции
                let indent = String(line.prefix(while: { $0 == " " }))
                // хвостовой комментарий сохраняем: он объясняет смысл ключа
                var tail = ""
                if let hash = line.range(of: " #") { tail = String(line[hash.lowerBound...]) }
                out.append("\(indent)\(key): \(value)\(tail)")
                done = true
            } else {
                out.append(line)
            }
        }
        if !done {
            // Ключа в файле нет — так бывает у всех, кто поставил Чароит до
            // появления тумблера: строка не находится, тумблер молча не
            // работает (круг-1 DS по #436). Дописываем в конец секции
            // sufler — она есть в любом рабочем конфиге, потому что без неё
            // демон не стартует. Отступ — у первого ребёнка секции (круг-2
            // GLM, I7); секции нет или она в неподдерживаемом виде — отказ.
            guard case .found(_, let end, let indent) = suflerSection(in: out) else { return nil }
            out.insert("\(indent)\(key): \(value)", at: end)
            done = true
        }
        return out.joined(separator: "\n")
    }
}
