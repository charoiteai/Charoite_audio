import Darwin
import Foundation

#if os(macOS)

struct VocabularyEntry: Identifiable, Equatable, Sendable {
    let id: UUID
    var wrong: String
    var right: String

    init(id: UUID = UUID(), wrong: String, right: String) {
        self.id = id
        self.wrong = wrong
        self.right = right
    }
}

struct VocabularyValidationError: Error, LocalizedError, Equatable, Sendable {
    let message: String
    var errorDescription: String? { message }
}

enum VocabularyLoadOutcome: Equatable, Sendable {
    case loaded([VocabularyEntry])
    case missingConfig
    case unsupported(String)
}

enum VocabularySaveOutcome: Equatable, Sendable {
    case saved([VocabularyEntry])
    case changed
    case failed(String)
}

/// Безопасное чтение и запись `sufler.vocabulary` в `config/config.yaml` (№1211).
///
/// Сохраняет комментарии и все остальные секции конфига. Перед записью на диск
/// проверяет обновлённый YAML тем же `yaml.safe_load`, что у демона, убеждается,
/// что не изменился ни один другой ключ конфига, и перечитывает исходные байты (CAS).
enum VocabularyConfig {
    typealias Verifier = @Sendable (String, String, [(String, String)], URL) async -> String?

    static func load(root: URL) -> VocabularyLoadOutcome {
        let cfg = root.appendingPathComponent("config/config.yaml")
        guard FileManager.default.fileExists(atPath: cfg.path) else {
            return .missingConfig
        }
        guard let data = try? Data(contentsOf: cfg),
              let text = String(bytes: data, encoding: .utf8) else {
            return .unsupported(L.t(
                "config.yaml не читается или не в UTF-8 — откройте файл в редакторе.",
                "config.yaml cannot be read or is not UTF-8 — open it in an editor.",
                "无法读取 config.yaml 或文件不是 UTF-8——请在编辑器中打开。"))
        }
        return parse(in: text)
    }

    static func parse(in text: String) -> VocabularyLoadOutcome {
        VocabularyYAMLCodec.parse(in: text)
    }

    static func replacing(_ pairs: [(String, String)], in text: String) -> AppSettings.CASText {
        VocabularyYAMLCodec.replacing(pairs, in: text)
    }

    /// Проверяет и очищает список правил перед записью.
    static func normalizedPairs(
        from entries: [VocabularyEntry]
    ) -> Result<[(String, String)], VocabularyValidationError> {
        var result: [(String, String)] = []
        var seen: Set<String> = []
        for item in entries {
            let wrong = item.wrong.trimmingCharacters(in: .whitespacesAndNewlines)
            let right = item.right.trimmingCharacters(in: .whitespacesAndNewlines)
            if wrong.isEmpty && right.isEmpty { continue }
            guard !wrong.isEmpty else {
                return .failure(VocabularyValidationError(message: L.t(
                    "Поле «Как слышит STT» не может быть пустым.",
                    "The “Heard as” field cannot be empty.",
                    "「识别结果」字段不能为空。")))
            }
            guard !wrong.contains("\n"), !wrong.contains("\r"),
                  !right.contains("\n"), !right.contains("\r") else {
                return .failure(VocabularyValidationError(message: L.t(
                    "Переводы строк внутри словаря не поддерживаются.",
                    "Line breaks are not supported inside vocabulary entries.",
                    "词典条目中不支持换行符。")))
            }
            let folded = wrong.lowercased()
            guard !seen.contains(folded) else {
                return .failure(VocabularyValidationError(message: L.t(
                    "Дублирующееся правило для «\(wrong)» (сравнение без учёта регистра).",
                    "Duplicate rule for “\(wrong)” (matching is case-insensitive).",
                    "「\(wrong)」存在重复规则（匹配不区分大小写）。")))
            }
            seen.insert(folded)
            result.append((wrong, right))
        }
        return .success(result)
    }

    @MainActor
    static func save(
        _ entries: [VocabularyEntry],
        root: URL,
        verifier: Verifier = verifyWithPython
    ) async -> VocabularySaveOutcome {
        let pairs: [(String, String)]
        switch normalizedPairs(from: entries) {
        case .success(let cleaned):
            pairs = cleaned
        case .failure(let error):
            return .failed(error.message)
        }

        let cfg = root.appendingPathComponent("config/config.yaml")
        guard FileManager.default.fileExists(atPath: cfg.path) else {
            return .failed(L.t(
                "config.yaml ещё нет — сначала пройдите мастер настройки.",
                "config.yaml does not exist yet — complete the setup wizard first.",
                "config.yaml 尚不存在——请先完成设置向导。"))
        }
        guard let bytes = try? Data(contentsOf: cfg),
              let oldText = String(bytes: bytes, encoding: .utf8) else {
            return .failed(L.t(
                "config.yaml не читается или не в UTF-8.",
                "config.yaml cannot be read or is not UTF-8.",
                "无法读取 config.yaml 或文件不是 UTF-8。"))
        }

        let updated: String
        switch replacing(pairs, in: oldText) {
        case .text(let next):
            updated = next
        case .unsupported(let reason):
            return .failed(reason)
        case .changed:
            return .changed
        }

        if let refusal = await verifier(oldText, updated, pairs, root) {
            return .failed(refusal)
        }

        guard let again = try? Data(contentsOf: cfg) else {
            return .failed(L.t(
                "config.yaml пропал во время проверки.",
                "config.yaml vanished during verification.",
                "检查期间 config.yaml 消失了。"))
        }
        guard again == bytes else {
            return .changed
        }

        do {
            try updated.write(to: cfg, atomically: true, encoding: .utf8)
            return .saved(pairs.map { VocabularyEntry(wrong: $0.0, right: $0.1) })
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    // MARK: - PyYAML verification before atomic write

    @Sendable
    static func verifyWithPython(
        old: String,
        new: String,
        pairs: [(String, String)],
        root: URL
    ) async -> String? {
        await verifyWithPython(old: old, new: new, pairs: pairs, root: root, python: nil)
    }

    @Sendable
    static func verifyWithPython(
        old: String,
        new: String,
        pairs: [(String, String)],
        root: URL,
        python: URL?
    ) async -> String? {
        let expectedDict = Dictionary(uniqueKeysWithValues: pairs)
        let body: [String: Any] = [
            "old": old,
            "new": new,
            "expected": expectedDict,
        ]
        guard let payload = try? JSONSerialization.data(withJSONObject: body) else {
            return verifyPrefix + "не удалось собрать вход проверки"
        }
        let script = """
        import json, sys, yaml
        req = json.load(sys.stdin)
        old_doc = yaml.safe_load(req["old"]) or {}
        new_doc = yaml.safe_load(req["new"]) or {}
        if not isinstance(old_doc, dict) or not isinstance(new_doc, dict):
            print("отказ: корень config.yaml не является словарём")
            sys.exit(1)
        raw_old_sufler = old_doc.get("sufler")
        raw_new_sufler = new_doc.get("sufler")
        if raw_old_sufler is not None and not isinstance(raw_old_sufler, dict):
            print("отказ: секция sufler не является словарём")
            sys.exit(1)
        if not isinstance(raw_new_sufler, dict):
            print("отказ: новая секция sufler не является словарём")
            sys.exit(1)
        old_sufler = dict(raw_old_sufler or {})
        new_sufler = dict(raw_new_sufler)
        got = new_sufler.pop("vocabulary", None)
        old_sufler.pop("vocabulary", None)
        old_rest = {k: v for k, v in old_doc.items() if k != "sufler"}
        new_rest = {k: v for k, v in new_doc.items() if k != "sufler"}
        if old_rest != new_rest or old_sufler != new_sufler:
            print("отказ: правка задела другие ключи config.yaml")
            sys.exit(1)
        if not isinstance(got, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in got.items()) or got != req["expected"]:
            print("отказ: итоговый vocabulary не совпал с ожидаемым")
            sys.exit(1)
        print("ok")
        """
        let process = Process()
        AppSettings.preparePython(process, root: root, executable: python)
        process.arguments = ["-c", script]
        return await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                cont.resume(returning: runVerifier(process, payload: payload))
            }
        }
    }

    private static func runVerifier(_ process: Process, payload: Data) -> String? {
        let input = Pipe(), output = Pipe(), errors = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
        let exited = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in exited.signal() }
        do {
            try process.run()
        } catch {
            return verifyPrefix + error.localizedDescription
        }
        let pid = process.processIdentifier
        let group = DispatchGroup()
        final class Box: @unchecked Sendable {
            private let lock = NSLock()
            private var data = Data()
            func set(_ d: Data) { lock.lock(); data = d; lock.unlock() }
            func get() -> Data { lock.lock(); defer { lock.unlock() }; return data }
        }
        let outBox = Box(), errBox = Box()
        for (pipe, box) in [(output, outBox), (errors, errBox)] {
            group.enter()
            DispatchQueue.global(qos: .userInitiated).async {
                box.set(pipe.fileHandleForReading.readDataToEndOfFile())
                group.leave()
            }
        }
        DispatchQueue.global(qos: .userInitiated).async {
            try? input.fileHandleForWriting.write(contentsOf: payload)
            try? input.fileHandleForWriting.close()
        }
        if exited.wait(timeout: .now() + 10) == .timedOut {
            kill(pid, SIGKILL)
            _ = exited.wait(timeout: .now() + 2)
            return verifyPrefix + L.t("проверка YAML не уложилась в 10 с", "YAML check timed out", "YAML 检查超时")
        }
        _ = group.wait(timeout: .now() + 2)
        let line = (String(bytes: outBox.get(), encoding: .utf8) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if process.terminationReason == .exit, process.terminationStatus == 0, line == "ok" {
            return nil
        }
        if line.hasPrefix("отказ: ") {
            return verifyPrefix + String(line.dropFirst("отказ: ".count))
        }
        let errTail = (String(bytes: errBox.get(), encoding: .utf8) ?? "")
            .split(whereSeparator: \.isNewline).last.map(String.init) ?? ""
        return verifyPrefix + (errTail.isEmpty ? "exit \(process.terminationStatus)" : errTail)
    }

    private static var verifyPrefix: String {
        L.t("проверка config.yaml: ", "config.yaml check: ", "config.yaml 检查：")
    }
}

#endif
