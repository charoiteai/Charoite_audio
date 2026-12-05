import XCTest
@testable import CharoiteApp

/// Мастер первого запуска рапортовал «Сохранено», не создав config.yaml.
///
/// Два независимых дефекта складывались в один результат: на чистой машине
/// установка не начиналась вовсе, а приложение показывало успех.
///
/// 1. Образец конфига искали только в папке ДАННЫХ. В бандловой поставке он
///    лежит в `Contents/Resources/charoite/config/` — то есть в корне КОДА.
///    У нового пользователя в папке данных нет ни конфига, ни образца.
/// 2. Каталог `config/` никто не создавал, а `copyItem` в несуществующую
///    папку — ошибка. На свежей установке она случалась всегда.
///
/// Итог для человека: готовность вечно красная, «Начать слушать»
/// заблокирована, причина нигде не названа (аудит 0.46.0, P0-7).
final class FirstRunConfigTests: XCTestCase {

    private var tmp: URL!
    private let rootKey = "charoite.root"

    override func setUp() {
        super.setUp()
        tmp = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("charoite-firstrun-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        UserDefaults.standard.set(tmp.path, forKey: rootKey)
    }

    override func tearDown() {
        UserDefaults.standard.removeObject(forKey: rootKey)
        try? FileManager.default.removeItem(at: tmp)
        super.tearDown()
    }

    /// Кладёт образец туда, где он лежит в поставке рядом с данными.
    private func placeExample() throws {
        let dir = tmp.appendingPathComponent("config")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try """
        sufler:
          user_name: "владелец"
          graph_dir: ""
        """.write(to: dir.appendingPathComponent("config.example.yaml"),
                  atomically: true, encoding: .utf8)
    }

    /// Сценарий нового пользователя: папка данных пуста, конфига нет.
    func testConfigCreatedFromExample() throws {
        try placeExample()

        let ok = AppSettings.setConfigValue("user_name", "Тестовый владелец")

        XCTAssertTrue(ok, "на чистой установке конфиг обязан создаваться: "
                        + "иначе мастер настраивает в пустоту")
        let cfg = tmp.appendingPathComponent("config/config.yaml")
        XCTAssertTrue(FileManager.default.fileExists(atPath: cfg.path),
                      "config.yaml не создан — готовность останется красной навсегда")
        let text = try String(contentsOf: cfg, encoding: .utf8)
        XCTAssertTrue(text.contains("Тестовый владелец"),
                      "значение не записалось, хотя файл появился")
    }

    /// Каталог `config/` создаётся сам: до первого запуска его никто не размечает,
    /// а `copyItem` в несуществующую папку — ошибка.
    func testConfigDirectoryCreatedAutomatically() throws {
        XCTAssertFalse(
            FileManager.default.fileExists(atPath: tmp.appendingPathComponent("config").path),
            "предпосылка теста: каталога ещё нет")

        // Образец кладём после проверки — сама попытка записи должна
        // создать каталог, даже если копировать в итоге будет нечего.
        _ = AppSettings.setConfigValue("user_name", "Кто-то")

        var isDir: ObjCBool = false
        let exists = FileManager.default.fileExists(
            atPath: tmp.appendingPathComponent("config").path, isDirectory: &isDir)
        XCTAssertTrue(exists && isDir.boolValue,
                      "каталог config/ не создан — копирование образца обречено")
    }

    /// Без образца запись честно отказывает, а не делает вид, что всё хорошо.
    ///
    /// Это и есть половина дефекта: `false` возвращался и раньше, но
    /// вызывающий его не смотрел. Здесь фиксируем сам контракт.
    func testMissingExampleReportsFailure() {
        let ok = AppSettings.setConfigValue("user_name", "Кто-то")
        XCTAssertFalse(ok, "образца нет — записывать не из чего, и об этом "
                         + "обязан узнать вызывающий")
        XCTAssertNil(AppSettings.configExampleURL)
    }

    /// Образец, лежащий рядом с данными, находится.
    func testExampleFoundNextToData() throws {
        try placeExample()
        XCTAssertNotNil(AppSettings.configExampleURL,
                        "образец рядом с данными обязан находиться — это ручная установка")
    }

    /// Сторож проводки: результат записи нельзя игнорировать.
    ///
    /// Дефект был не в логике записи, а в том, что вызывающий не смотрел на
    /// ответ и показывал «Сохранено» безусловно. Если это вернётся, тест
    /// упадёт раньше пользователя.
    func testSaveResultIsChecked() throws {
        let view = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/CharoiteApp/Views/Sufler/FirstRunView.swift")
        let text = try String(contentsOf: view, encoding: .utf8)

        guard let range = text.range(of: "private func saveConfig()") else {
            return XCTFail("saveConfig не найден — тест устарел вместе с экраном")
        }
        let body = String(text[range.lowerBound...].prefix(900))

        XCTAssertTrue(body.contains("configSaveFailure"),
                      "отказ записи не показывается человеку: он снова увидит "
                    + "«Сохранено» там, где ничего не сохранилось")
        XCTAssertFalse(
            body.contains("configSaved = true\n"),
            "configSaved выставляется безусловно — это и есть починенный дефект")
    }

    /// Поведенческий тест единого входа старта записи из UI: до прохождения
    /// мастера открывается лист онбординга, после — вкладка «Встреча» и старт.
    @MainActor
    func testStartRecordingFromUIGatesOnFirstRun() {
        let nav = WorkspaceNavigation.shared
        let prevSelection = nav.selection
        let prevFirstRun = nav.showFirstRun
        defer {
            nav.selection = prevSelection
            nav.showFirstRun = prevFirstRun
        }

        nav.selection = .today
        nav.showFirstRun = false
        var started = 0
        XCTAssertFalse(nav.startRecordingFromUI(firstRunSeen: false) { started += 1 })
        XCTAssertTrue(nav.showFirstRun, "до первого запуска запись должна открывать мастер")
        XCTAssertEqual(started, 0)

        nav.showFirstRun = false
        XCTAssertTrue(nav.startRecordingFromUI(firstRunSeen: true) { started += 1 })
        XCTAssertEqual(nav.selection, .meeting)
        XCTAssertEqual(started, 1)
    }

    @MainActor
    func testOpenMeetingExternallyAdvancesNonceAndSelectsMeetings() {
        let nav = WorkspaceNavigation.shared
        let prevSelection = nav.selection
        let prevMeetingID = nav.selectedMeetingID
        defer {
            nav.selection = prevSelection
            nav.selectedMeetingID = prevMeetingID
        }

        let before = nav.externalOpenNonce
        nav.openMeetingExternally(id: "2026-12-05_1000")
        XCTAssertEqual(nav.selection, .meetings)
        XCTAssertEqual(nav.selectedMeetingID, "2026-12-05_1000")
        XCTAssertEqual(nav.externalOpenNonce, before &+ 1)

        nav.openMeetingExternally(id: "2026-12-05_1000")
        XCTAssertEqual(nav.externalOpenNonce, before &+ 2,
                       "повторное внешнее открытие того же ID тоже обязано сбрасывать активный поиск")
    }

    /// Сторож проводки Spotlight и URL-схемы: они обязаны открывать библиотеку (.meetings).
    func testSpotlightAndURLOpenMeetingsLibrary() throws {
        let sources = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/CharoiteApp")

        let app = try String(contentsOf: sources.appendingPathComponent("App/CharoiteApp.swift"), encoding: .utf8)
        XCTAssertFalse(app.contains("open(.meeting, meetingID:"),
                       "Spotlight и charoite://meeting/<id> должны открывать библиотеку (.meetings), а не живой суфлёр")
        XCTAssertTrue(app.contains("openMeetingExternally(id:"))
    }

    /// Демо-граф копируется из read-only корня кода в записываемую папку данных
    /// с правами 0700/0600 и приоритетом языка UI, и никогда не пишется внутрь `.app`.
    func testMaterializeDemoGraphCopiesToWritableDataRootAndPrefersLocale() throws {
        let fm = FileManager.default
        let code = tmp.appendingPathComponent("bundle/Charoite.app/Contents/Resources/charoite", isDirectory: true)
        let data = tmp.appendingPathComponent("data", isDirectory: true)
        let bundle = tmp.appendingPathComponent("bundle/Charoite.app", isDirectory: true)
        try fm.createDirectory(at: code.appendingPathComponent("demo/graph_en"), withIntermediateDirectories: true)
        try "hello".write(to: code.appendingPathComponent("demo/graph_en/note.md"), atomically: true, encoding: .utf8)
        try fm.createDirectory(at: data.appendingPathComponent("demo/graph"), withIntermediateDirectories: true)

        // В dataRoot уже есть русский demo/graph, но для lang="en" должен
        // выиграть demo/graph_en из codeRoot и скопироваться в dataRoot.
        let materialized = AppSettings.materializeDemoGraph(
            lang: "en", dataRoot: data, codeRoot: code, bundleURL: bundle)
        let expected = data.appendingPathComponent("demo/graph_en").standardizedFileURL
        XCTAssertEqual(materialized?.standardizedFileURL, expected)
        XCTAssertFalse(AppSettings.isInsideAppBundle(expected, bundleURL: bundle))

        let copiedFile = expected.appendingPathComponent("note.md")
        XCTAssertEqual(try String(contentsOf: copiedFile, encoding: .utf8), "hello")
        let dirMode = (try fm.attributesOfItem(atPath: expected.path)[.posixPermissions] as? NSNumber)?.intValue
        let fileMode = (try fm.attributesOfItem(atPath: copiedFile.path)[.posixPermissions] as? NSNumber)?.intValue
        XCTAssertEqual(dirMode, 0o700)
        XCTAssertEqual(fileMode, 0o600)

        // Попытка материализовать внутрь .app-бандла (в т.ч. через симлинк или
        // внутри другого .app) обязана отказать.
        XCTAssertNil(AppSettings.materializeDemoGraph(
            lang: "en", dataRoot: code, codeRoot: code, bundleURL: bundle))
        let otherApp = tmp.appendingPathComponent("Other.app/Contents/Data", isDirectory: true)
        XCTAssertTrue(AppSettings.isInsideAppBundle(otherApp, bundleURL: bundle))
        let link = tmp.appendingPathComponent("link-to-bundle")
        try fm.createSymbolicLink(at: link, withDestinationURL: code)
        XCTAssertTrue(AppSettings.isInsideAppBundle(link.appendingPathComponent("demo/graph_en"),
                                                    bundleURL: bundle))
    }
}
