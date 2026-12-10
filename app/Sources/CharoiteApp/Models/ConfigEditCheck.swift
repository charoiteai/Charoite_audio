import Darwin
import Foundation

/// Проверка правки `config.yaml` кнопкой Nemotron тем же парсером, что у демона
/// (`yaml.safe_load`): `scripts/install_engine.py --verify-config-edit` (№622, круг fix6).
///
/// Построчный разбор приложения — первый фильтр, не оракул: семь кругов подряд
/// находили контекст документа, которого строка не видит, — ключ внутри чужой
/// кавычки или flow-скобки выше, второй блок `sufler:`, секция во flow-форме.
/// Интерпретатор и код — те же, которыми кнопка зовёт установщик
/// (`AppSettings.preparePython`, `scriptPath`). Процесс не запустился, упал,
/// не уложился в срок или ответил не `ok` — отказ записи.
struct ConfigEditCheck: Sendable {
    /// `nil` — интерпретатор приложения для корня данных; тесты подставляют свой.
    var python: URL?
    /// `nil` — `scripts/install_engine.py` из корня кода.
    var script: String?
    var timeout: TimeInterval = 10

    static let live = ConfigEditCheck()

    /// Проверка, которой пользуется условная запись; тесты подменяют интерпретатор.
    @MainActor static var current = ConfigEditCheck.live

    /// `nil` — правка верна; иначе причина отказа человеку.
    func refusal(old: String, new: String, key: String, expected: String?, value: String,
                 root: URL) async -> String? {
        let body: [String: Any] = ["old": old, "new": new, "key": key,
                                   "expected": expected ?? NSNull(), "value": value]
        return await verify(body: body, root: root)
    }

    /// Проверка правки словаря `sufler.vocabulary` тем же скриптом `install_engine.py`.
    func refusalForVocabulary(
        old: String,
        new: String,
        expected: [String: String],
        value: [String: String],
        root: URL
    ) async -> String? {
        let body: [String: Any] = [
            "old": old,
            "new": new,
            "key": "vocabulary",
            "expected": expected,
            "value": value,
        ]
        return await verify(body: body, root: root)
    }

    private func verify(body: [String: Any], root: URL) async -> String? {
        guard let payload = try? JSONSerialization.data(withJSONObject: body) else {
            return Self.prefix + L.t("не собран вход", "failed to encode payload", "无法编码校验输入")
        }
        let process = Process()
        AppSettings.preparePython(process, root: root, executable: python)
        process.arguments = [script ?? AppSettings.scriptPath("scripts/install_engine.py", root: root),
                             "--verify-config-edit"]
        let timeout = timeout
        return await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                cont.resume(returning: Self.run(process, payload: payload, timeout: timeout))
            }
        }
    }

    private static var prefix: String {
        L.t("проверка записи config.yaml: ", "config.yaml write check: ", "config.yaml 写入检查：")
    }

    private static func localizedReason(_ raw: Substring) -> String {
        switch raw {
        case "vocab:invalid_payload":
            return L.t("неверный формат данных словаря", "invalid dictionary payload", "词典数据格式无效")
        case "vocab:old_invalid_yaml":
            return L.t("старый config.yaml не читается как YAML", "existing config.yaml is not valid YAML", "现有 config.yaml 不是有效的 YAML")
        case "vocab:old_not_dict":
            return L.t("корень config.yaml не является словарём", "config.yaml root is not a mapping", "config.yaml 根不是映射")
        case "vocab:sufler_not_dict":
            return L.t("секция sufler не является словарём", "sufler section is not a mapping", "sufler 段不是映射")
        case "vocab:stale_or_mismatch":
            return L.t("словарь в config.yaml отличается от открытого в окне", "vocabulary in config.yaml differs from the loaded view", "config.yaml 中的词典与窗口加载的内容不一致")
        case "vocab:new_invalid_yaml":
            return L.t("после правки config.yaml не читается как YAML", "updated config.yaml is not valid YAML", "修改后的 config.yaml 不是有效的 YAML")
        case "vocab:duplicate_key":
            return L.t("обнаружен дублирующийся ключ vocabulary", "duplicate vocabulary key detected", "检测到重复的 vocabulary 键")
        case "vocab:other_keys_changed":
            return L.t("правка задела другие ключи config.yaml", "edit modified other config.yaml keys", "修改影响了 config.yaml 中的其他键")
        case "vocab:apply_failed":
            return L.t("правило не прошло проверку словаря", "rule failed dictionary validation", "规则未通过词典校验")
        default:
            return String(raw)
        }
    }

    /// Блокирующий прогон — вне главного потока.
    private static func run(_ process: Process, payload: Data, timeout: TimeInterval) -> String? {
        let input = Pipe(), output = Pipe(), errors = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        // Ребёнок, вышедший не читая stdin, не должен валить приложение SIGPIPE.
        _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
        let exited = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in exited.signal() }
        do {
            try process.run()
        } catch {
            return prefix + L.t("не запустилась — ", "did not start — ", "未能启动——") + error.localizedDescription
        }
        let pid = process.processIdentifier
        let readers = DispatchGroup()
        let out = Box(), err = Box()
        for (pipe, box) in [(output, out), (errors, err)] {
            readers.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                box.set(pipe.fileHandleForReading.readDataToEndOfFile())
                readers.leave()
            }
        }
        DispatchQueue.global(qos: .userInitiated).async {
            try? input.fileHandleForWriting.write(contentsOf: payload)
            try? input.fileHandleForWriting.close()
        }
        if exited.wait(timeout: .now() + timeout) == .timedOut {
            kill(pid, SIGKILL)
            _ = exited.wait(timeout: .now() + 2)
            return prefix + L.t("не уложилась в \(Int(timeout)) с", "timed out after \(Int(timeout)) s",
                                "超时（\(Int(timeout)) 秒）")
        }
        _ = readers.wait(timeout: .now() + 2)
        let line = (String(bytes: out.get(), encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if process.terminationReason == .exit, process.terminationStatus == 0, line == "ok" { return nil }
        if line.hasPrefix("отказ: ") {
            return prefix + localizedReason(line.dropFirst("отказ: ".count))
        }
        let tail = (String(bytes: err.get(), encoding: .utf8) ?? "")
            .split(whereSeparator: \.isNewline).last.map(String.init) ?? ""
        return prefix + L.t("процесс вышел с кодом ", "process exited with code ", "进程退出码 ")
            + "\(process.terminationStatus)" + (tail.isEmpty ? "" : " — \(tail)")
    }

    private final class Box: @unchecked Sendable {
        private let lock = NSLock()
        private var data = Data()
        func set(_ d: Data) { lock.lock(); data = d; lock.unlock() }
        func get() -> Data { lock.lock(); defer { lock.unlock() }; return data }
    }
}
