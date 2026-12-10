import XCTest
@testable import CharoiteApp

#if os(macOS)
@MainActor
final class VocabularyConfigTests: XCTestCase {
    private func makeTempRoot() throws -> (URL, URL) {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-vocab-\(UUID().uuidString)", isDirectory: true)
        let cfgDir = root.appendingPathComponent("config", isDirectory: true)
        try FileManager.default.createDirectory(at: cfgDir, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: root) }
        return (root, cfgDir.appendingPathComponent("config.yaml"))
    }

    func testParseEmptyPopulatedAndHeaderCommentBlocks() {
        let empty = """
        sufler:
          language: ru
          vocabulary: {}
          post_meeting_hook: ""
        """
        guard case .loaded(let emptySnap) = VocabularyConfig.parse(in: empty) else {
            return XCTFail("expected empty loaded snapshot")
        }
        XCTAssertTrue(emptySnap.entries.isEmpty)

        // Пустой vocabulary: без {} и с закомментированным примером (как в config.example.yaml)
        let emptyWithComments = """
        sufler:
          vocabulary: # словарь
            # "чароид": "Чароит"
          post_meeting_hook: ""
        """
        guard case .loaded(let commentSnap) = VocabularyConfig.parse(in: emptyWithComments) else {
            return XCTFail("expected loaded snapshot for empty vocabulary with comments")
        }
        XCTAssertTrue(commentSnap.entries.isEmpty)

        let populated = """
        sufler:
          language: ru
          vocabulary:
            # комментарий внутри словаря
            "чароид": "Чароит"
            'юпэй': 'YuPay'
            "путь": "C:\\\\new\\\\1"
            термин: Значение # хвост
          post_meeting_hook: ""
        """
        guard case .loaded(let snap) = VocabularyConfig.parse(in: populated) else {
            return XCTFail("expected loaded entries")
        }
        XCTAssertEqual(snap.entries.map { [$0.wrong, $0.right] }, [
            ["чароид", "Чароит"],
            ["юпэй", "YuPay"],
            ["путь", "C:\\new\\1"],
            ["термин", "Значение"],
        ])
    }

    func testParseRefusesHiddenVocabularyKeysAndYAML11Traps() {
        let cases: [(String, String)] = [
            ("inline flow map", "sufler:\n  vocabulary: {\"a\": \"b\"}\n"),
            ("tab child", "sufler:\n  vocabulary:\n\t\"a\": \"b\"\n"),
            ("block scalar", "sufler:\n  vocabulary:\n    \"a\": |\n      multiline\n"),
            ("double-quoted vocabulary key", "sufler:\n  \"vocabulary\":\n    \"a\": \"b\"\n"),
            ("single-quoted vocabulary key", "sufler:\n  'vocabulary':\n    \"a\": \"b\"\n"),
            ("spaced vocabulary key", "sufler:\n  vocabulary :\n    \"a\": \"b\"\n"),
            ("duplicate vocabulary key", "sufler:\n  vocabulary: {}\n  vocabulary: {}\n"),
            ("duplicate entry", "sufler:\n  vocabulary:\n    \"a\": \"1\"\n    \"a\": \"2\"\n"),
            ("unquoted null", "sufler:\n  vocabulary:\n    word: null\n"),
            ("unquoted tilde", "sufler:\n  vocabulary:\n    word: ~\n"),
            ("unquoted sexagesimal", "sufler:\n  vocabulary:\n    12:30: полдень\n"),
            ("unquoted octal", "sufler:\n  vocabulary:\n    010: восемь\n"),
            ("unquoted int", "sufler:\n  vocabulary:\n    123: сто\n"),
            ("unquoted date", "sufler:\n  vocabulary:\n    2026-01-01: дата\n"),
            ("unquoted nan", "sufler:\n  vocabulary:\n    слово: .nan\n"),
            ("unquoted hash in key", "sufler:\n  vocabulary:\n    a # b: c\n"),
            ("tab comment in value", "sufler:\n  vocabulary:\n    термин: Значение\t# коммент\n"),
            ("colon in value", "sufler:\n  vocabulary:\n    a: foo:\n"),
            ("missing space after colon", "sufler:\n  vocabulary:\n    \"a\":b\n"),
            ("vocabulary no space before braces", "sufler:\n  vocabulary:{}\n"),
            ("vocabulary no space before hash", "sufler:\n  vocabulary:#comment\n"),
            ("merge key inside vocabulary", "sufler:\n  vocabulary:\n    <<: val\n"),
            ("equals key inside vocabulary", "sufler:\n  vocabulary:\n    =: val\n"),
            ("escaped newline in value", "sufler:\n  vocabulary:\n    \"a\": \"b\\nc\"\n"),
            ("BOM before sufler", "\u{FEFF}sufler:\n  vocabulary: {}\n"),
        ]
        for (name, yaml) in cases {
            if case .unsupported = VocabularyConfig.parse(in: yaml) {
            } else {
                XCTFail("\(name) must return .unsupported")
            }
        }
    }

    func testReplacingPreservesCommentsCRLFMissingAndMultipleSuflerSections() {
        let crlf = "llm:\r\n  engine: ollama\r\nsufler:\r\n  # словарь\r\n  vocabulary: {}\r\n  post_meeting_hook: \"\"\r\n"
        guard case .text(let updatedCRLF) = VocabularyConfig.replacing([("чароид", "Чароит"), ("путь", "C:\\new\\1")], in: crlf) else {
            return XCTFail("expected CRLF rewrite")
        }
        XCTAssertTrue(updatedCRLF.contains("\r\n"))
        XCTAssertTrue(updatedCRLF.contains("# словарь"))
        XCTAssertTrue(updatedCRLF.contains("\"путь\": \"C:\\\\new\\\\1\""))
        guard case .loaded(let parsedCRLF) = VocabularyConfig.parse(in: updatedCRLF) else {
            return XCTFail("re-parse CRLF must succeed")
        }
        XCTAssertEqual(parsedCRLF.entries.map { [$0.wrong, $0.right] }, [
            ["чароид", "Чароит"],
            ["путь", "C:\\new\\1"],
        ])

        // Очистка обратно в vocabulary: {}
        guard case .text(let cleared) = VocabularyConfig.replacing([], in: updatedCRLF) else {
            return XCTFail("expected cleared YAML")
        }
        XCTAssertTrue(cleared.contains("  vocabulary: {}"))

        // Файл без секции sufler:
        let noSufler = "llm:\n  engine: ollama\n"
        guard case .text(let withSufler) = VocabularyConfig.replacing([("а", "б")], in: noSufler) else {
            return XCTFail("expected sufler block insertion")
        }
        XCTAssertTrue(withSufler.contains("sufler:\n  vocabulary:\n    \"а\": \"б\""))

        // Две секции sufler: — правится последняя (как у PyYAML)
        let twoSufler = "sufler:\n  language: ru\nllm:\n  m: 1\nsufler:\n    quiet: true\n"
        guard case .text(let updatedTwo) = VocabularyConfig.replacing([("а", "б")], in: twoSufler) else {
            return XCTFail("expected rewrite of last sufler section")
        }
        XCTAssertTrue(updatedTwo.contains("    vocabulary:\n      \"а\": \"б\""))
    }

    func testNormalizedPairsRejectsCaseInsensitiveDuplicatesAndNewlines() {
        let dup = VocabularyConfig.normalizedPairs(from: [
            VocabularyEntry(wrong: "Чароид", right: "Charoite"),
            VocabularyEntry(wrong: "чароид", right: "Чароит"),
        ])
        guard case .failure = dup else { return XCTFail("duplicate key must fail") }

        for bad in ["a\nb", "a\r\nb", "a\u{2028}b", "a\u{2029}b", "a\u{0085}b"] {
            let res = VocabularyConfig.normalizedPairs(from: [
                VocabularyEntry(wrong: "ключ", right: bad),
            ])
            guard case .failure = res else {
                return XCTFail("disallowed newline/control \(bad.debugDescription) must fail")
            }
        }

        let emptyWrong = VocabularyConfig.normalizedPairs(from: [
            VocabularyEntry(wrong: "  ", right: "val"),
        ])
        guard case .failure = emptyWrong else { return XCTFail("empty wrong with non-empty right must fail") }
    }

    func testSaveUsesRealConfigEditCheckWithNaNBackslashesAndOpenSheetCAS() async throws {
        try ConfigEditCheck.installForTest(self)
        let (root, cfg) = try makeTempRoot()
        let initial = """
        llm:
          engine: ollama
          temperature: .nan
        sufler:
          user_name: "Владелец"
          vocabulary: {}
        """
        try initial.write(to: cfg, atomically: true, encoding: .utf8)

        guard case .loaded(let snap) = VocabularyConfig.load(root: root) else {
            return XCTFail("expected initial load")
        }

        // 1. Внешняя правка ПОКА лист открыт (до вызова save) — CAS обязан вернуть .changed.
        try (initial + "\n# edited while sheet open\n").write(to: cfg, atomically: true, encoding: .utf8)
        let staleOpen = await VocabularyConfig.save(
            [VocabularyEntry(wrong: "чароид", right: "Чароит")],
            snapshot: snap,
            root: root)
        XCTAssertEqual(staleOpen, .changed)

        // 2. Свежая загрузка + сохранение с .nan в другой секции и обратным слэшем в right.
        try initial.write(to: cfg, atomically: true, encoding: .utf8)
        guard case .loaded(let freshSnap) = VocabularyConfig.load(root: root) else {
            return XCTFail("expected fresh load")
        }
        let saved = await VocabularyConfig.save(
            [
                VocabularyEntry(wrong: "чароид", right: "Чароит"),
                VocabularyEntry(wrong: "путь", right: "C:\\new\\1"),
            ],
            snapshot: freshSnap,
            root: root)
        guard case .saved(let nextSnap) = saved else {
            return XCTFail("expected .saved, got \(saved)")
        }
        XCTAssertEqual(nextSnap.entries.map { [$0.wrong, $0.right] }, [
            ["чароид", "Чароит"],
            ["путь", "C:\\new\\1"],
        ])

        // 3. Отказ ConfigEditCheck (ненулевой exit / таймаут / битый YAML) не трогает файл.
        let beforeFail = try Data(contentsOf: cfg)
        let sh = URL(fileURLWithPath: "/bin/sh")
        let failScript = root.appendingPathComponent("fail.sh")
        try "#!/bin/sh\nexit 2\n".write(to: failScript, atomically: true, encoding: .utf8)
        let failed = await VocabularyConfig.save(
            [VocabularyEntry(wrong: "тест", right: "Тест")],
            snapshot: nextSnap,
            root: root,
            check: ConfigEditCheck(python: sh, script: failScript.path, timeout: 5))
        guard case .failed = failed else {
            return XCTFail("expected .failed when verifier exits non-zero, got \(failed)")
        }
        XCTAssertEqual(try Data(contentsOf: cfg), beforeFail)

        // 4. Таймаут верификатора.
        let slowScript = root.appendingPathComponent("slow.sh")
        try "#!/bin/sh\nsleep 10\n".write(to: slowScript, atomically: true, encoding: .utf8)
        let timedOut = await VocabularyConfig.save(
            [VocabularyEntry(wrong: "тест", right: "Тест")],
            snapshot: nextSnap,
            root: root,
            check: ConfigEditCheck(python: sh, script: slowScript.path, timeout: 0.5))
        guard case .failed = timedOut else {
            return XCTFail("expected .failed on timeout, got \(timedOut)")
        }
        XCTAssertEqual(try Data(contentsOf: cfg), beforeFail)
    }
}
#endif
