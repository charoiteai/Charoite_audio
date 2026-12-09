import XCTest
@testable import CharoiteApp

#if os(macOS)
@MainActor
final class VocabularyConfigTests: XCTestCase {
    private func testPython() -> URL? {
        if let configured = ConfigEditCheck.testPython {
            return configured
        }
        let proc = Process()
        let out = Pipe()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        proc.arguments = ["-C", ConfigEditCheck.repo.path, "rev-parse", "--git-common-dir"]
        proc.standardOutput = out
        proc.standardError = FileHandle.nullDevice
        guard (try? proc.run()) != nil else { return nil }
        proc.waitUntilExit()
        guard proc.terminationStatus == 0,
              let raw = String(bytes: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty else { return nil }
        let gitCommon = URL(fileURLWithPath: raw, relativeTo: ConfigEditCheck.repo).standardizedFileURL
        let candidate = gitCommon.deletingLastPathComponent().appendingPathComponent(".venv/bin/python")
        return FileManager.default.isExecutableFile(atPath: candidate.path) ? candidate : nil
    }

    func testParseEmptyAndPopulatedVocabularyBlocks() {
        let empty = """
        sufler:
          language: ru
          vocabulary: {}
          post_meeting_hook: ""
        """
        XCTAssertEqual(VocabularyConfig.parse(in: empty), .loaded([]))

        let populated = """
        sufler:
          language: ru
          vocabulary:
            # комментарий внутри словаря
            "чароид": "Чароит"
            'юпэй': 'YuPay'
            термин: Значение # хвост
          post_meeting_hook: ""
        """
        guard case .loaded(let items) = VocabularyConfig.parse(in: populated) else {
            return XCTFail("expected loaded entries")
        }
        XCTAssertEqual(items.map { [$0.wrong, $0.right] }, [
            ["чароид", "Чароит"],
            ["юпэй", "YuPay"],
            ["термин", "Значение"],
        ])
    }

    func testParseRefusesUnsupportedYAMLForms() {
        let inlineFlow = """
        sufler:
          vocabulary: {"a": "b"}
        """
        if case .unsupported = VocabularyConfig.parse(in: inlineFlow) {
        } else {
            XCTFail("inline non-empty flow map must be unsupported")
        }

        let tabbed = "sufler:\n  vocabulary:\n\t\"a\": \"b\"\n"
        if case .unsupported = VocabularyConfig.parse(in: tabbed) {
        } else {
            XCTFail("tab-indented child must be unsupported")
        }

        let blockScalar = """
        sufler:
          vocabulary:
            "a": |
              multiline
        """
        if case .unsupported = VocabularyConfig.parse(in: blockScalar) {
        } else {
            XCTFail("block scalar must be unsupported")
        }

        let yamlNull = """
        sufler:
          vocabulary:
            word: null
        """
        if case .unsupported = VocabularyConfig.parse(in: yamlNull) {
        } else {
            XCTFail("unquoted YAML null must be unsupported")
        }

        let duplicateInFile = """
        sufler:
          vocabulary:
            "a": "1"
            "a": "2"
        """
        if case .unsupported = VocabularyConfig.parse(in: duplicateInFile) {
        } else {
            XCTFail("duplicate keys in YAML must be unsupported")
        }
    }

    func testReplacingPreservesCommentsOtherSectionsAndRoundTrips() {
        let original = """
        llm:
          engine: ollama
        sufler:
          language: ru
          # словарь замен
          vocabulary: {}
          # хук
          post_meeting_hook: ""
        """
        let pairs = [
            ("чароид", "Чароит"),
            ("кью\"энд\"эй", "Q&A"),
        ]
        guard case .text(let updated) = VocabularyConfig.replacing(pairs, in: original) else {
            return XCTFail("expected rewritten YAML")
        }
        XCTAssertTrue(updated.contains("engine: ollama"))
        XCTAssertTrue(updated.contains("# словарь замен"))
        XCTAssertTrue(updated.contains("# хук"))
        XCTAssertTrue(updated.contains("post_meeting_hook: \"\""))

        guard case .loaded(let parsed) = VocabularyConfig.parse(in: updated) else {
            return XCTFail("re-parse must succeed")
        }
        XCTAssertEqual(parsed.map { [$0.wrong, $0.right] }, [
            ["чароид", "Чароит"],
            ["кью\"энд\"эй", "Q&A"],
        ])

        // Очистка словаря обратно в vocabulary: {}
        guard case .text(let cleared) = VocabularyConfig.replacing([], in: updated) else {
            return XCTFail("expected cleared YAML")
        }
        XCTAssertTrue(cleared.contains("  vocabulary: {}"))
        XCTAssertEqual(VocabularyConfig.parse(in: cleared), .loaded([]))
    }

    func testNormalizedPairsRejectsCaseInsensitiveDuplicatesAndNewlines() {
        let dup = VocabularyConfig.normalizedPairs(from: [
            VocabularyEntry(wrong: "Чароид", right: "Charoite"),
            VocabularyEntry(wrong: "чароид", right: "Чароит"),
        ])
        guard case .failure = dup else {
            return XCTFail("duplicate case-insensitive key must fail")
        }

        let newline = VocabularyConfig.normalizedPairs(from: [
            VocabularyEntry(wrong: "a\nb", right: "c"),
        ])
        guard case .failure = newline else {
            return XCTFail("newline in key must fail")
        }
    }

    func testSaveChecksBytesCASAndRealPyYAMLVerification() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-vocab-\(UUID().uuidString)", isDirectory: true)
        let cfgDir = root.appendingPathComponent("config", isDirectory: true)
        try FileManager.default.createDirectory(at: cfgDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let cfg = cfgDir.appendingPathComponent("config.yaml")
        let initial = """
        llm:
          engine: ollama
        sufler:
          user_name: "Владелец"
          vocabulary: {}
        """
        try initial.write(to: cfg, atomically: true, encoding: .utf8)

        // 1. CAS: если файл изменился во время проверки, запись отменяется.
        let casOutcome = await VocabularyConfig.save(
            [VocabularyEntry(wrong: "чароид", right: "Чароит")],
            root: root,
            verifier: { _, _, _, _ in
                try? (initial + "\n# external edit\n").write(to: cfg, atomically: true, encoding: .utf8)
                return nil
            })
        XCTAssertEqual(casOutcome, .changed)
        XCTAssertTrue((try String(contentsOf: cfg, encoding: .utf8)).contains("# external edit"))

        // 2. Реальная проверка PyYAML (если .venv доступен) + запись.
        try initial.write(to: cfg, atomically: true, encoding: .utf8)
        let py = testPython()
        let saved = await VocabularyConfig.save(
            [VocabularyEntry(wrong: "чароид", right: "Чароит"), VocabularyEntry(wrong: "юпэй", right: "YuPay")],
            root: root,
            verifier: { old, new, pairs, r in
                guard let py else { return nil }
                return await VocabularyConfig.verifyWithPython(old: old, new: new, pairs: pairs, root: r, python: py)
            })
        guard case .saved(let entries) = saved else {
            return XCTFail("expected .saved, got \(saved)")
        }
        XCTAssertEqual(entries.count, 2)
        guard case .loaded(let reloaded) = VocabularyConfig.load(root: root) else {
            return XCTFail("expected reloaded entries")
        }
        XCTAssertEqual(reloaded.map { [$0.wrong, $0.right] }, [
            ["чароид", "Чароит"],
            ["юпэй", "YuPay"],
        ])
    }
}
#endif
