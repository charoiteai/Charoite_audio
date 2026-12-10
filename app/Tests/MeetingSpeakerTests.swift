import XCTest
@testable import CharoiteApp

#if os(macOS)
@MainActor
final class MeetingSpeakerTests: XCTestCase {
    private func snapshot(
        id: String,
        transcriptPath: String? = nil,
        notePath: String? = "/tmp/graph/Встречи/note.md"
    ) -> MeetingProcessingSnapshot {
        MeetingProcessingSnapshot(
            schemaVersion: 1,
            meetingID: id,
            state: .ready,
            stage: "complete",
            startedAt: 1_700_000_000,
            updatedAt: 1_700_000_100,
            transcriptPath: transcriptPath ?? "/tmp/\(id).md",
            notePath: notePath,
            error: nil)
    }

    private func makeScope(
        root: String = "/tmp/charoite-root",
        graph: String? = "/tmp/charoite-graph"
    ) -> MeetingSpeakerScope {
        MeetingSpeakerScope(
            root: URL(fileURLWithPath: root),
            graph: graph.map { URL(fileURLWithPath: $0) })
    }

    nonisolated private static func inventoryJSON(
        speakers: [[String: Any]] = [
            ["name": "Собеседник 1", "utterances": 3, "is_neutral": true],
            ["name": "Участник А", "utterances": 2, "is_neutral": false],
        ],
        busyReason: String? = nil
    ) -> String {
        var obj: [String: Any] = [
            "transcript": "2026-08-03_1130.md",
            "meeting_key": "2026-08-03_1130",
            "speakers": speakers,
            "has_debrief_binding": true,
            "owner_name": "Владелец Тестов",
        ]
        if let busyReason {
            obj["busy_reason"] = busyReason
        }
        let data = try! JSONSerialization.data(withJSONObject: obj)
        return String(decoding: data, as: UTF8.self)
    }

    nonisolated private static func planJSON(
        token: String = String(repeating: "b", count: 64),
        stale: [String] = ["debrief", "summary", "graph_note"]
    ) -> String {
        let obj: [String: Any] = [
            "token": token,
            "text": "Стенограмма: test.md\n  Собеседник 1 → Участник Б (3 реплик)",
            "mapping": ["Собеседник 1": "Участник Б"],
            "merges": [],
            "warnings": [],
            "stale_artifacts": stale,
        ]
        let data = try! JSONSerialization.data(withJSONObject: obj)
        return String(decoding: data, as: UTF8.self)
    }

    nonisolated private static func applyJSON(
        utterances: Int = 3,
        stale: [String] = ["debrief", "summary"]
    ) -> String {
        let obj: [String: Any] = [
            "mapping": ["Собеседник 1": "Участник Б"],
            "utterances_updated": utterances,
            "minutes_updated": true,
            "archive_updated": true,
            "stale_artifacts": stale,
            "warnings": [],
        ]
        let data = try! JSONSerialization.data(withJSONObject: obj)
        return String(decoding: data, as: UTF8.self)
    }

    func testSpeakerCommandsBuildExpectedCLIArgumentsWithAndWithoutGraph() {
        let scopeWithGraph = makeScope(root: "/tmp/charoite", graph: "/tmp/graph")
        let listCmd = MeetingActionCommand.speakerList(
            scope: scopeWithGraph,
            transcriptPath: "/tmp/charoite/transcripts/2026-08-03_1130.md")
        XCTAssertEqual(listCmd.arguments, [
            "/tmp/charoite/scripts/rename_speaker.py",
            "/tmp/charoite/transcripts/2026-08-03_1130.md",
            "--graph", "/tmp/graph",
            "--list-json",
        ])

        let scopeNoGraph = makeScope(root: "/tmp/charoite", graph: nil)
        let pairs = [
            SpeakerRenamePair(from: "Участник А", to: "Участник Б"),
            SpeakerRenamePair(from: "Участник Б", to: "Участник А"),
        ]
        let planCmd = MeetingActionCommand.speakerRenamePlan(
            scope: scopeNoGraph,
            transcriptPath: "/tmp/charoite/transcripts/2026-08-03_1130.md",
            pairs: pairs)
        XCTAssertEqual(planCmd.arguments, [
            "/tmp/charoite/scripts/rename_speaker.py",
            "/tmp/charoite/transcripts/2026-08-03_1130.md",
            "--map", "Участник А=Участник Б",
            "--map", "Участник Б=Участник А",
            "--plan-json",
        ])
        XCTAssertFalse(planCmd.arguments.contains("--yes"))
        XCTAssertFalse(planCmd.arguments.contains("--graph"))
    }

    func testSpeakerPlanRejectsMalformedTokenAndEmptyPairs() async {
        let target = snapshot(id: "2026-08-03_1130")
        let scope = makeScope()

        let emptyOutcome = await MeetingSpeakerService.plan(target, scope: scope, pairs: []) { _ in
            XCTFail("empty pairs must not invoke runner")
            return MeetingActionResult(succeeded: true, text: "")
        }
        guard case .failed = emptyOutcome else {
            return XCTFail("expected failure for empty pairs")
        }

        let pair = [SpeakerRenamePair(from: "Собеседник 1", to: "Участник Б")]
        for raw in ["not json", Self.planJSON(token: ""), Self.planJSON(token: "short")] {
            let outcome = await MeetingSpeakerService.plan(target, scope: scope, pairs: pair) { _ in
                MeetingActionResult(succeeded: true, text: raw)
            }
            guard case .failed = outcome else {
                XCTFail("must refuse malformed token: \(raw)")
                continue
            }
        }
    }

    func testOpenSpeakersDropsStaleResponseAfterSwitchingMeeting() async {
        let meetingA = snapshot(id: "2030-01-15_100000_A")
        let meetingB = snapshot(id: "2030-01-15_110000_B")
        let scope = makeScope()
        var started: CheckedContinuation<Void, Never>?
        var release: CheckedContinuation<MeetingActionResult, Never>?

        let controller = MeetingCardActionController(
            scopeProvider: { nil },
            speakerScopeProvider: { scope },
            runner: { _ in
                await withCheckedContinuation { continuation in
                    Task { @MainActor in
                        release = continuation
                        started?.resume()
                        started = nil
                    }
                }
            })

        controller.appear(with: meetingA)
        await withCheckedContinuation { cont in
            started = cont
            controller.openSpeakers(for: meetingA)
        }

        controller.meetingChanged(to: meetingB)
        XCTAssertFalse(controller.actionBusy)

        release?.resume(returning: MeetingActionResult(succeeded: true, text: Self.inventoryJSON()))
        await Task.yield()
        try? await Task.sleep(nanoseconds: 20_000_000)

        XCTAssertFalse(controller.showSpeakersSheet)
        XCTAssertNil(controller.speakerInventory)
        XCTAssertFalse(controller.isSpeakersSheetPresented(for: meetingB))
    }

    func testFullSpeakerRenameFlowAndScopeChangeGuard() async {
        let meeting = snapshot(id: "2030-01-15_100000_A")
        var currentScope = makeScope(root: "/tmp/root", graph: "/tmp/graph-a")
        var executed: [MeetingActionCommand] = []

        let controller = MeetingCardActionController(
            scopeProvider: { nil },
            speakerScopeProvider: { currentScope },
            runner: { cmd in
                await MainActor.run { executed.append(cmd) }
                if cmd.arguments.contains("--list-json") {
                    return MeetingActionResult(succeeded: true, text: Self.inventoryJSON())
                }
                if cmd.arguments.contains("--plan-json") {
                    return MeetingActionResult(succeeded: true, text: Self.planJSON())
                }
                return MeetingActionResult(succeeded: true, text: Self.applyJSON())
            })

        controller.appear(with: meeting)
        controller.openSpeakers(for: meeting)
        for _ in 0..<20 where !controller.showSpeakersSheet {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertTrue(controller.isSpeakersSheetPresented(for: meeting))

        let pairs = [SpeakerRenamePair(from: "Собеседник 1", to: "Участник Б")]
        controller.prepareSpeakerRename(for: meeting, pairs: pairs)
        for _ in 0..<20 where controller.plannedSpeakerRename == nil {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertNotNil(controller.plannedSpeakerRename)

        // Смена папки графа после построения плана отменяет применение без запуска --yes.
        currentScope = makeScope(root: "/tmp/root", graph: "/tmp/graph-b")
        var appliedCount = 0
        controller.runSpeakerRename(for: meeting) { _ in appliedCount += 1 }
        XCTAssertEqual(appliedCount, 0)
        XCTAssertFalse(controller.showSpeakersSheet)
        XCTAssertFalse(controller.actionMessage.isEmpty)
        XCTAssertFalse(executed.contains { $0.arguments.contains("--yes") })

        // Повторяем на актуальном scope — применение проходит и возвращает честное сообщение про Разбор/Саммари.
        controller.openSpeakers(for: meeting)
        for _ in 0..<20 where !controller.showSpeakersSheet {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        controller.prepareSpeakerRename(for: meeting, pairs: pairs)
        for _ in 0..<20 where controller.plannedSpeakerRename == nil {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        controller.runSpeakerRename(for: meeting) { res in
            appliedCount += res.utterancesUpdated
        }
        for _ in 0..<20 where controller.showSpeakersSheet || controller.actionBusy {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertEqual(appliedCount, 3)
        XCTAssertFalse(controller.showSpeakersSheet)
        XCTAssertTrue(controller.actionMessage.contains("3"))
        XCTAssertTrue(
            controller.actionMessage.contains("Разбор")
            || controller.actionMessage.contains("Analysis")
            || controller.actionMessage.contains("分析"))
    }

    func testStaleDebriefBindingKeepsAnalysisDepthVisibleWithoutNotePath() throws {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-stale-debrief-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let tr = dir.appendingPathComponent("2026-08-03_1130.md")
        try "**Участник А** [11:30]:\nТекст.\n".write(to: tr, atomically: true, encoding: .utf8)
        let binding = dir.appendingPathComponent("2026-08-03_1130.md.debrief-binding.json")
        try #"{"owner":"2026-08-03_1130.md","full_sha256":"0000"}"#
            .write(to: binding, atomically: true, encoding: .utf8)

        let snap = snapshot(id: "2026-08-03_1130", transcriptPath: tr.path, notePath: nil)
        let verified = MeetingCardDepth.verifiedConversation(card: MeetingCard(), meeting: snap)
        XCTAssertNil(verified)
        XCTAssertTrue(MeetingCardDepth.hasStaleDebriefBinding(meeting: snap, verifiedConversation: nil))

        let depths = MeetingCardDepth.available(
            card: MeetingCard(),
            meeting: snap,
            conversation: nil,
            resolutionComplete: true)
        XCTAssertTrue(depths.contains(.analysis))
        XCTAssertTrue(depths.contains(.transcript))
    }

    func testRepositoryInvalidateReloadsParticipantsWhenSnapshotUnchanged() throws {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-repo-inv-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let tr = dir.appendingPathComponent("2026-08-03_1130.md")
        try "# Встреча\nУчастники (звучали в разговоре): Собеседник 1\n\n**Собеседник 1** [11:30]:\nПривет.\n"
            .write(to: tr, atomically: true, encoding: .utf8)

        let snap = snapshot(id: "2026-08-03_1130", transcriptPath: tr.path, notePath: nil)
        let repo = MeetingRepository.shared
        let prior = repo.records.map(\.snapshot)
        defer { repo.apply(prior) }

        repo.apply([snap])
        XCTAssertEqual(repo.record(id: snap.meetingID)?.card.participants, ["Собеседник 1"])

        // Обновляем файл на диске без изменения snapshot (JSON статуса остался прежним).
        try "# Встреча\nУчастники (звучали в разговоре): Участник А\n\n**Участник А** [11:30]:\nПривет.\n"
            .write(to: tr, atomically: true, encoding: .utf8)
        repo.apply([snap])
        XCTAssertEqual(repo.record(id: snap.meetingID)?.card.participants, ["Собеседник 1"])

        repo.invalidate(meetingID: snap.meetingID)
        XCTAssertEqual(repo.record(id: snap.meetingID)?.card.participants, ["Участник А"])
        XCTAssertTrue(repo.record(id: snap.meetingID)?.searchableText.contains("участник а") == true)
    }

    func testSpeakerScopeResolvesGraphFromMeetingNotePathAndSurfacesWarnings() {
        let projectGraph = "/tmp/project-graph"
        let snap = snapshot(
            id: "2026-08-03_1130",
            transcriptPath: "/tmp/transcripts/2026-08-03_1130.md",
            notePath: "\(projectGraph)/Встречи/2026-08-03_1130.md")
        let scope = MeetingSpeakerScope.current(for: snap)
        XCTAssertEqual(scope.graph?.path, MeetingForgetScope.normalizedDirectory(URL(fileURLWithPath: projectGraph)).path)

        let res = SpeakerRenameApplyResult(
            mapping: ["Собеседник 1": "Участник А"],
            utterancesUpdated: 2,
            minutesUpdated: false,
            archiveUpdated: false,
            staleArtifacts: ["summary"],
            warnings: ["архив встречи не обновился: занят"])
        let msg = MeetingSpeakerService.resultMessage(for: res)
        XCTAssertTrue(msg.contains("архив встречи не обновился: занят"))
    }
}
#endif
