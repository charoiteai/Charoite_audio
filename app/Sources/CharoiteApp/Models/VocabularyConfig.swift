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

/// Снимок `sufler.vocabulary` и исходных байтов `config.yaml` на момент открытия редактора.
struct VocabularySnapshot: Identifiable, Equatable, Sendable {
    let id: UUID
    let entries: [VocabularyEntry]
    let fileData: Data

    init(id: UUID = UUID(), entries: [VocabularyEntry], fileData: Data) {
        self.id = id
        self.entries = entries
        self.fileData = fileData
    }
}

struct VocabularyValidationError: Error, LocalizedError, Equatable, Sendable {
    let message: String
    var errorDescription: String? { message }
}

enum VocabularyLoadOutcome: Equatable, Sendable {
    case loaded(VocabularySnapshot)
    case missingConfig
    case unsupported(String)
}

enum VocabularySaveOutcome: Equatable, Sendable {
    case saved(VocabularySnapshot)
    case changed
    case failed(String)
}

/// Безопасное чтение и запись `sufler.vocabulary` в `config/config.yaml` (№1211).
///
/// Сохраняет комментарии и все остальные секции конфига. Перед записью на диск
/// проверяет обновлённый YAML тем же `ConfigEditCheck` (`scripts/install_engine.py
/// --verify-config-edit`), убеждается, что исходный файл не менялся с момента
/// открытия редактора и не изменился за время проверки (байтовый CAS).
enum VocabularyConfig {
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
        return parse(in: text, fileData: data)
    }

    static func parse(in text: String, fileData: Data? = nil) -> VocabularyLoadOutcome {
        VocabularyYAMLCodec.parse(in: text, fileData: fileData)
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
            guard !containsDisallowedControl(wrong), !containsDisallowedControl(right) else {
                return .failure(VocabularyValidationError(message: L.t(
                    "Переводы строк и управляющие знаки внутри словаря не поддерживаются.",
                    "Line breaks and control characters are not supported inside vocabulary entries.",
                    "词典条目中不支持换行符和控制字符。")))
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

    private static func containsDisallowedControl(_ text: String) -> Bool {
        text.unicodeScalars.contains { scalar in
            CharacterSet.newlines.contains(scalar)
                || (scalar.value < 0x20 && scalar.value != 0x09)
        }
    }

    @MainActor
    static func save(
        _ entries: [VocabularyEntry],
        snapshot: VocabularySnapshot,
        root: URL,
        check: ConfigEditCheck? = nil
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
        guard bytes == snapshot.fileData else {
            return .changed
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

        let expectedDict = Dictionary(
            snapshot.entries.map { ($0.wrong, $0.right) },
            uniquingKeysWith: { _, latest in latest })
        let valueDict = Dictionary(uniqueKeysWithValues: pairs)
        let verifier = check ?? ConfigEditCheck.current
        if let refusal = await verifier.refusalForVocabulary(
            old: oldText,
            new: updated,
            expected: expectedDict,
            value: valueDict,
            root: root
        ) {
            return .failed(refusal)
        }

        guard let again = try? Data(contentsOf: cfg) else {
            return .failed(L.t(
                "config.yaml пропал во время проверки.",
                "config.yaml vanished during verification.",
                "检查期间 config.yaml 消失了。"))
        }
        guard again == snapshot.fileData else {
            return .changed
        }

        let nextData = Data(updated.utf8)
        do {
            try nextData.write(to: cfg, options: .atomic)
            let savedEntries = pairs.map { VocabularyEntry(wrong: $0.0, right: $0.1) }
            return .saved(VocabularySnapshot(entries: savedEntries, fileData: nextData))
        } catch {
            return .failed(error.localizedDescription)
        }
    }
}

#endif
