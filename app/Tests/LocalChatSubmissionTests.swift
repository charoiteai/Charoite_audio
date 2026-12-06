import XCTest
@testable import CharoiteApp

#if os(macOS)
@MainActor
final class LocalChatSubmissionTests: XCTestCase {
    private func withHistory(_ body: (LocalChatService, URL, Data) throws -> Void) throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let url = dir.appendingPathComponent("history.json")
        let initial = [LocalChatService.Message(role: "user", text: "Сохранённый вопрос")]
        let bytes = try JSONEncoder().encode(initial)
        try bytes.write(to: url)
        try body(LocalChatService(historyURL: url), url, bytes)
    }

    func testRejectedSubmissionDuringStreamingPreservesDraftAndHistory() throws {
        try withHistory { service, url, bytes in
            service.isStreaming = true
            let before = service.messages
            var draft = "Новый вопрос\nс уточнением"
            // Exercise the actual view transition without constructing a window.
            // Reverting it to unconditional clearing makes this test fail.
            LocalChatView.submitDraft(&draft, using: service)
            XCTAssertEqual(draft, "Новый вопрос\nс уточнением")
            XCTAssertEqual(service.messages, before)
            XCTAssertTrue(service.isStreaming)
            XCTAssertEqual(try Data(contentsOf: url), bytes)
        }
    }

    func testStopPreservesVisibleQuestionBeforeRetrievalReturns() throws {
        try withHistory { service, url, _ in
            service.messages.append(.init(role: "user", text: "Новый вопрос до поиска"))
            service.messages.append(.init(role: "assistant", text: ""))
            service.isStreaming = true
            service.stopStreaming()
            XCTAssertFalse(service.isStreaming)
            let saved = try JSONDecoder().decode([LocalChatService.Message].self, from: Data(contentsOf: url))
            let visible = service.messages.filter { !$0.text.isEmpty }
            XCTAssertEqual(saved, visible)
            XCTAssertEqual(LocalChatService(historyURL: url).messages, visible)
        }
    }

    func testWhitespaceSubmissionDoesNotCreateMessagesOrStartStreaming() throws {
        try withHistory { service, url, bytes in
            let before = service.messages
            XCTAssertFalse(service.send(" \n\t "))
            XCTAssertEqual(service.messages, before)
            XCTAssertFalse(service.isStreaming)
            XCTAssertEqual(try Data(contentsOf: url), bytes)
        }
    }

    func testStopDoesNotPersistAnEmptyAnswerPlaceholder() throws {
        try withHistory { service, url, _ in
            service.messages.append(.init(role: "user", text: "Вопрос"))
            service.messages.append(.init(role: "assistant", text: ""))
            service.isStreaming = true
            service.stopStreaming()
            let saved = try JSONDecoder().decode([LocalChatService.Message].self, from: Data(contentsOf: url))
            XCTAssertEqual(saved.map(\.text), ["Сохранённый вопрос", "Вопрос"])
        }
    }

    func testStopMarksAVisiblePartialAnswerAsInterrupted() throws {
        try withHistory { service, url, _ in
            service.messages.append(.init(role: "user", text: "Вопрос"))
            service.messages.append(.init(role: "assistant", text: "Начало отв"))
            service.isStreaming = true
            service.stopStreaming()
            let saved = try JSONDecoder().decode([LocalChatService.Message].self, from: Data(contentsOf: url))
            XCTAssertEqual(saved.last?.text, "Начало отв")
            XCTAssertEqual(saved.last?.interrupted, true)
            XCTAssertNil(saved.last?.meta)
        }
    }

    func testQuestionLongerThanModelWindowIsRefusedAndDraftKept() throws {
        try withHistory { service, url, bytes in
            let before = service.messages
            var draft = String(repeating: "会", count: ChatContextWindow.maxPrompt + 1)
            let original = draft
            LocalChatView.submitDraft(&draft, using: service)
            XCTAssertEqual(draft, original)
            XCTAssertEqual(service.messages, before)
            XCTAssertFalse(service.isStreaming)
            XCTAssertFalse(service.status.isEmpty)
            XCTAssertEqual(try Data(contentsOf: url), bytes)
        }
    }

    /// Редкий иероглиф — 3,5 токена: 6 000 знаков в пределе по знакам,
    /// но не в окне модели (№743).
    func testQuestionOverTokenWindowIsRefusedAndDraftKept() throws {
        try withHistory { service, url, bytes in
            let before = service.messages
            var draft = String(repeating: "𠀀", count: 6_000)
            XCTAssertLessThanOrEqual(draft.count, ChatContextWindow.maxPrompt)
            let original = draft
            LocalChatView.submitDraft(&draft, using: service)
            XCTAssertEqual(draft, original)
            XCTAssertEqual(service.messages, before)
            XCTAssertFalse(service.isStreaming)
            XCTAssertFalse(service.status.isEmpty)
            XCTAssertEqual(try Data(contentsOf: url), bytes)
        }
    }

    func testStopBeforeFirstTokenLeavesScreenEqualToFile() throws {
        try withHistory { service, url, _ in
            service.messages.append(.init(role: "user", text: "Вопрос"))
            service.messages.append(.init(role: "assistant", text: ""))
            service.isStreaming = true
            service.stopStreaming()
            let saved = try JSONDecoder().decode([LocalChatService.Message].self, from: Data(contentsOf: url))
            XCTAssertEqual(service.messages, saved)
            XCTAssertFalse(service.messages.contains { $0.role == "assistant" })
        }
    }

    func testStopAfterDoneDoesNotMarkCompleteAnswerInterrupted() throws {
        try withHistory { service, _, _ in
            service.messages.append(.init(role: "user", text: "Вопрос"))
            let answer = LocalChatService.Message(role: "assistant", text: "Полный ответ")
            service.messages.append(answer)
            service.completedBubble = answer.id
            service.isStreaming = true
            service.stopStreaming()
            XCTAssertNil(service.messages.last?.interrupted)
        }
    }

    func testDefaultsUseQwen4AndDropRemovedGemmaLatest() throws {
        try withHistory { service, _, _ in
            XCTAssertEqual(service.model, "qwen4:35b-a3b")
            XCTAssertEqual(service.models, ModelPresetPolicy.defaultChatModels)
            XCTAssertTrue(service.models.contains("qwen4:35b-a3b"))
            XCTAssertTrue(service.models.contains("qwen3.5:4b"))
            XCTAssertFalse(service.models.contains("gemma4:latest"))
        }
    }

    func testEffectiveModelSwitchesHeavyModelToLightDuringMeeting() {
        let installed = ["qwen4:35b-a3b", "qwen3.6:35b-mlx", "qwen3.6:35b-a3b", "qwen3.8:27b-mlx", "qwen3.5:4b"]

        // 1. Вне встречи выбранная тяжёлая модель не подменяется
        let idle = LocalChatService.effectiveModel(
            selected: "qwen4:35b-a3b", meetingRunning: false,
            configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
            availableModels: installed)
        XCTAssertEqual(idle.model, "qwen4:35b-a3b")
        XCTAssertFalse(idle.switchedToLight)

        // 2. Во время встречи qwen4, qwen3.8 и legacy qwen3.6 уступают лёгкой модели
        for heavy in ["qwen4:35b-a3b", "qwen3.6:35b-mlx", "qwen3.6:35b-a3b", "qwen3.8:27b-mlx"] {
            let live = LocalChatService.effectiveModel(
                selected: heavy, meetingRunning: true,
                configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
                availableModels: installed)
            XCTAssertEqual(live.model, "qwen3.5:4b", heavy)
            XCTAssertTrue(live.switchedToLight, heavy)
        }

        // 3. Пользовательская основная и лёгкая модели уважаются, включая untagged → tagged и :latest
        let custom = LocalChatService.effectiveModel(
            selected: "custom-main:35b", meetingRunning: true,
            configuredMain: "custom-main", configuredSmall: "custom-small",
            availableModels: ["custom-main:35b", "custom-small:latest"])
        XCTAssertEqual(custom.model, "custom-small:latest")
        XCTAssertTrue(custom.switchedToLight)

        // 4. Уже выбранная лёгкая модель не переключается повторно
        let alreadyLight = LocalChatService.effectiveModel(
            selected: "qwen3.5:4b", meetingRunning: true,
            configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
            availableModels: installed)
        XCTAssertEqual(alreadyLight.model, "qwen3.5:4b")
        XCTAssertFalse(alreadyLight.switchedToLight)

        // 5. Отсутствие small_model в Ollama (или пустой /api/tags) НЕ уводит запрос в 404
        let missingSmall = LocalChatService.effectiveModel(
            selected: "qwen4:35b-a3b", meetingRunning: true,
            configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
            availableModels: ["qwen4:35b-a3b"])
        XCTAssertEqual(missingSmall.model, "qwen4:35b-a3b")
        XCTAssertFalse(missingSmall.switchedToLight)

        let emptyTags = LocalChatService.effectiveModel(
            selected: "qwen4:35b-a3b", meetingRunning: true,
            configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
            availableModels: [])
        XCTAssertEqual(emptyTags.model, "qwen4:35b-a3b")
        XCTAssertFalse(emptyTags.switchedToLight)

        // 6. Пустой small_model при кастомной модели не подменяет на зашитую qwen3.5:4b
        let customNoSmall = LocalChatService.effectiveModel(
            selected: "custom:4b", meetingRunning: true,
            configuredMain: "custom:4b", configuredSmall: "  ",
            availableModels: ["custom:4b", "qwen3.5:4b"])
        XCTAssertEqual(customNoSmall.model, "custom:4b")
        XCTAssertFalse(customNoSmall.switchedToLight)

        // 7. До ответа /api/tags (availableModels == nil) не переключаем вслепую даже с small_model
        let unknownTags = LocalChatService.effectiveModel(
            selected: "qwen4:35b-a3b", meetingRunning: true,
            configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
            availableModels: nil)
        XCTAssertEqual(unknownTags.model, "qwen4:35b-a3b")
        XCTAssertFalse(unknownTags.switchedToLight)

        // 8. Сторонняя модель в пикере (не main и не тяжёлый пресет) остаётся без подмены
        let thirdParty = LocalChatService.effectiveModel(
            selected: "phi4-mini:latest", meetingRunning: true,
            configuredMain: "qwen4:35b-a3b", configuredSmall: "qwen3.5:4b",
            availableModels: ["qwen4:35b-a3b", "qwen3.5:4b", "phi4-mini:latest"])
        XCTAssertEqual(thirdParty.model, "phi4-mini:latest")
        XCTAssertFalse(thirdParty.switchedToLight)
    }

    func testResolveModelAfterRefreshRespectsConfigOnFirstSyncAndUserChoiceLater() {
        let installed = ["custom-main:latest", "qwen3.6:35b-mlx", "qwen4:35b-a3b"]
        // Первая синхронизация уважает llm.model из конфига (в т.ч. без :latest)
        XCTAssertEqual(
            LocalChatService.resolveModelAfterRefresh(
                current: "qwen4:35b-a3b", installed: installed,
                configuredMain: "custom-main", preferConfigured: true),
            "custom-main:latest")
        // Повторный refresh не перетирает ручной выбор пользователя, пока модель есть
        XCTAssertEqual(
            LocalChatService.resolveModelAfterRefresh(
                current: "qwen3.6:35b-mlx", installed: installed,
                configuredMain: "custom-main", preferConfigured: false),
            "qwen3.6:35b-mlx")
        // Если выбранную модель удалили — падаем на configuredMain, а не на первую по алфавиту
        XCTAssertEqual(
            LocalChatService.resolveModelAfterRefresh(
                current: "deleted:7b", installed: installed,
                configuredMain: "qwen3.6:35b-mlx", preferConfigured: false),
            "qwen3.6:35b-mlx")
    }
}
#endif
