import Foundation

#if os(macOS)

/// Нормализованный снимок корня и графа, при котором строился план переименования спикеров.
/// В отличие от `MeetingForgetScope`, граф здесь опционален: на лёгком профиле без графа
/// спикеры всё равно переименовываются в стенограмме и минутках.
struct MeetingSpeakerScope: Equatable, Sendable {
    let python: AppSettings.PythonScope
    let graph: URL?

    var root: URL { python.dataRoot }
    var codeRoot: URL { python.codeRoot }
    var executable: URL { python.executable }

    init(python: AppSettings.PythonScope, graph: URL? = nil) {
        self.python = python
        self.graph = graph.map { MeetingForgetScope.normalizedDirectory($0) }
    }

    init(root: URL, graph: URL? = nil) {
        self.init(python: AppSettings.PythonScope.resolve(root: root), graph: graph)
    }

    @MainActor
    static func current(for meeting: MeetingProcessingSnapshot? = nil) -> MeetingSpeakerScope {
        let python = AppSettings.PythonScope.resolve()
        let noteGraph = meeting?.notePath.map {
            URL(fileURLWithPath: $0).deletingLastPathComponent().deletingLastPathComponent()
        }
        return MeetingSpeakerScope(
            python: python,
            graph: noteGraph ?? AppSettings.graphDir(root: python.dataRoot))
    }
}

struct MeetingSpeakerItem: Decodable, Equatable, Sendable, Identifiable {
    let name: String
    let utterances: Int
    let isNeutral: Bool

    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name
        case utterances
        case isNeutral = "is_neutral"
    }
}

struct MeetingSpeakerInventory: Decodable, Equatable, Sendable {
    let transcript: String
    let meetingKey: String
    let speakers: [MeetingSpeakerItem]
    let busyReason: String?
    let hasDebriefBinding: Bool
    let ownerName: String

    enum CodingKeys: String, CodingKey {
        case transcript
        case meetingKey = "meeting_key"
        case speakers
        case busyReason = "busy_reason"
        case hasDebriefBinding = "has_debrief_binding"
        case ownerName = "owner_name"
    }
}

struct SpeakerRenamePair: Equatable, Sendable {
    let from: String
    let to: String
}

struct SpeakerRenamePlan: Decodable, Equatable, Sendable {
    let token: String
    let text: String
    let mapping: [String: String]
    let merges: [[String]]
    let warnings: [String]
    let staleArtifacts: [String]

    enum CodingKeys: String, CodingKey {
        case token
        case text
        case mapping
        case merges
        case warnings
        case staleArtifacts = "stale_artifacts"
    }
}

struct PlannedSpeakerRename: Equatable, Sendable {
    let meeting: MeetingProcessingSnapshot
    let scope: MeetingSpeakerScope
    let pairs: [SpeakerRenamePair]
    let plan: SpeakerRenamePlan
}

struct SpeakerRenameApplyResult: Decodable, Equatable, Sendable {
    let mapping: [String: String]
    let utterancesUpdated: Int
    let minutesUpdated: Bool
    let archiveUpdated: Bool
    let staleArtifacts: [String]
    let warnings: [String]

    enum CodingKeys: String, CodingKey {
        case mapping
        case utterancesUpdated = "utterances_updated"
        case minutesUpdated = "minutes_updated"
        case archiveUpdated = "archive_updated"
        case staleArtifacts = "stale_artifacts"
        case warnings
    }
}

enum SpeakerInventoryOutcome: Equatable, Sendable {
    case ready(MeetingSpeakerInventory)
    case failed(String)
}

enum SpeakerPlanOutcome: Equatable, Sendable {
    case ready(PlannedSpeakerRename)
    case failed(String)
}

enum SpeakerApplyOutcome: Equatable, Sendable {
    case applied(SpeakerRenameApplyResult)
    case failed(String)
}

enum SpeakerRenameConfirmationDecision: Equatable, Sendable {
    case proceed(PlannedSpeakerRename)
    case scopeChanged(String)
    case ignore
}

extension MeetingActionCommand {
    static func speakerList(
        scope: MeetingSpeakerScope,
        transcriptPath: String
    ) -> MeetingActionCommand {
        var args = [
            scope.codeRoot.appendingPathComponent("scripts/rename_speaker.py").path,
            transcriptPath,
        ]
        if let graph = scope.graph {
            args += ["--graph", graph.path]
        }
        args.append("--list-json")
        return MeetingActionCommand(python: scope.python, arguments: args)
    }

    static func speakerRenamePlan(
        scope: MeetingSpeakerScope,
        transcriptPath: String,
        pairs: [SpeakerRenamePair]
    ) -> MeetingActionCommand {
        speakerRename(
            scope: scope,
            transcriptPath: transcriptPath,
            pairs: pairs,
            apply: false,
            token: nil)
    }

    static func speakerRenameApply(_ planned: PlannedSpeakerRename) -> MeetingActionCommand {
        speakerRename(
            scope: planned.scope,
            transcriptPath: planned.meeting.transcriptPath,
            pairs: planned.pairs,
            apply: true,
            token: planned.plan.token)
    }

    private static func speakerRename(
        scope: MeetingSpeakerScope,
        transcriptPath: String,
        pairs: [SpeakerRenamePair],
        apply: Bool,
        token: String?
    ) -> MeetingActionCommand {
        var args = [
            scope.codeRoot.appendingPathComponent("scripts/rename_speaker.py").path,
            transcriptPath,
        ]
        if let graph = scope.graph {
            args += ["--graph", graph.path]
        }
        for pair in pairs {
            args += ["--map", "\(pair.from)=\(pair.to)"]
        }
        if apply {
            if let token {
                args += ["--expected-plan", token]
            }
            args += ["--yes", "--json"]
        } else {
            args.append("--plan-json")
        }
        return MeetingActionCommand(python: scope.python, arguments: args)
    }
}

enum MeetingSpeakerService {
    static func inventory(
        _ snapshot: MeetingProcessingSnapshot,
        scope: MeetingSpeakerScope,
        runner: @Sendable (MeetingActionCommand) async -> MeetingActionResult
    ) async -> SpeakerInventoryOutcome {
        let result = await runner(.speakerList(
            scope: scope,
            transcriptPath: snapshot.transcriptPath))
        guard result.succeeded else {
            return .failed(result.text.isEmpty ? fallbackReadError : result.text)
        }
        guard let data = result.text.data(using: .utf8),
              let inv = try? JSONDecoder().decode(MeetingSpeakerInventory.self, from: data) else {
            return .failed(fallbackReadError)
        }
        if let busy = inv.busyReason, !busy.isEmpty {
            return .failed(busy)
        }
        return .ready(inv)
    }

    static func plan(
        _ snapshot: MeetingProcessingSnapshot,
        scope: MeetingSpeakerScope,
        pairs: [SpeakerRenamePair],
        runner: @Sendable (MeetingActionCommand) async -> MeetingActionResult
    ) async -> SpeakerPlanOutcome {
        guard !pairs.isEmpty else {
            return .failed(L.t(
                "Измените хотя бы одно имя спикера.",
                "Change at least one speaker name.",
                "请至少修改一位说话人的名称。"))
        }
        let result = await runner(.speakerRenamePlan(
            scope: scope,
            transcriptPath: snapshot.transcriptPath,
            pairs: pairs))
        guard result.succeeded else {
            return .failed(result.text.isEmpty ? fallbackPlanError : result.text)
        }
        guard let data = result.text.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(SpeakerRenamePlan.self, from: data),
              parsed.token.range(of: #"^[0-9a-f]{64}$"#, options: .regularExpression) != nil else {
            return .failed(fallbackPlanError)
        }
        return .ready(PlannedSpeakerRename(
            meeting: snapshot,
            scope: scope,
            pairs: pairs,
            plan: parsed))
    }

    static func apply(
        _ planned: PlannedSpeakerRename,
        runner: @Sendable (MeetingActionCommand) async -> MeetingActionResult
    ) async -> SpeakerApplyOutcome {
        let result = await runner(.speakerRenameApply(planned))
        guard result.succeeded else {
            return .failed(result.text.isEmpty ? fallbackApplyError : result.text)
        }
        guard let data = result.text.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(SpeakerRenameApplyResult.self, from: data) else {
            return .failed(fallbackApplyError)
        }
        return .applied(parsed)
    }

    static func confirmRename(
        planned: PlannedSpeakerRename?,
        currentMeeting: MeetingProcessingSnapshot,
        displayedMeeting: MeetingProcessingSnapshot?,
        isPresented: Bool,
        currentScope: MeetingSpeakerScope
    ) -> SpeakerRenameConfirmationDecision {
        guard isPresented,
              let planned,
              planned.meeting.meetingID == currentMeeting.meetingID,
              planned.meeting.meetingID == displayedMeeting?.meetingID else {
            return .ignore
        }
        guard currentScope == planned.scope else {
            return .scopeChanged(L.t(
                "Настройки папок изменились после построения плана — откройте «Переименовать спикеров…» заново.",
                "Folder settings changed after building the plan — reopen “Rename speakers…”.",
                "生成计划后文件夹设置已更改——请重新打开「重命名说话人…」。"))
        }
        return .proceed(planned)
    }

    /// Честное итоговое сообщение: называет число обновлённых реплик,
    /// перечисляет производные, которые обновит «Пересобрать результат»
    /// (Саммари, Заметка графа), и отдельно предупреждает про Разбор,
    /// который относится к версии до правки имён (выходной круг №1209, C1).
    static func resultMessage(for outcome: SpeakerRenameApplyResult) -> String {
        var parts = [L.t(
            "Имена спикеров обновлены (реплик: \(outcome.utterancesUpdated)).",
            "Speaker names updated (utterances: \(outcome.utterancesUpdated)).",
            "说话人名称已更新（发言数：\(outcome.utterancesUpdated)）。")]
        let rebuildable = outcome.staleArtifacts
            .filter { $0 == "summary" || $0 == "graph_note" }
            .compactMap { staleLabel($0) }
        if !rebuildable.isEmpty {
            let joined = rebuildable.joined(separator: ", ")
            parts.append(L.t(
                "\(joined) ещё со старыми именами — нажмите «Пересобрать результат».",
                "\(joined) still use previous names — press “Rebuild result”.",
                "\(joined)仍使用旧名称——请点按「重建结果」。"))
        }
        if outcome.staleArtifacts.contains("debrief") {
            parts.append(L.t(
                "Разбор относится к версии до правки имён.",
                "Analysis reflects the version before speaker renaming.",
                "分析对应重命名说话人之前的版本。"))
        }
        if !outcome.warnings.isEmpty {
            let joined = outcome.warnings.joined(separator: "; ")
            parts.append(L.t(
                "Предупреждения: \(joined)",
                "Warnings: \(joined)",
                "警告：\(joined)"))
        }
        return parts.joined(separator: " ")
    }

    private static func staleLabel(_ key: String) -> String? {
        switch key {
        case "debrief": return L.t("Разбор", "Analysis", "分析")
        case "summary": return L.t("Саммари", "Summary", "摘要")
        case "graph_note": return L.t("Заметка графа", "Graph note", "图谱笔记")
        default: return nil
        }
    }

    private static var fallbackReadError: String {
        L.t("Не удалось прочитать список спикеров стенограммы.",
            "Could not read speakers from the transcript.",
            "无法从逐字稿读取说话人列表。")
    }

    private static var fallbackPlanError: String {
        L.t("Не удалось проверить план переименования спикеров. Повторите попытку.",
            "Could not verify the speaker rename plan. Please try again.",
            "无法验证说话人重命名计划，请重试。")
    }

    private static var fallbackApplyError: String {
        L.t("Не удалось применить переименование спикеров.",
            "Could not apply speaker rename.",
            "无法应用说话人重命名。")
    }
}

extension MeetingCardActionController {
    func dismissSpeakersSheet() {
        guard !actionBusy else { return }
        clearSpeakersState()
    }

    func clearSpeakerRenamePlan() {
        guard !actionBusy else { return }
        plannedSpeakerRename = nil
        speakerError = ""
    }

    func isSpeakersSheetPresented(for current: MeetingProcessingSnapshot) -> Bool {
        showSpeakersSheet
            && speakerInventoryMeetingID == current.meetingID
            && displayedMeeting?.meetingID == current.meetingID
    }

    func openSpeakers(for snapshot: MeetingProcessingSnapshot) {
        guard !actionBusy, displayedMeeting?.meetingID == snapshot.meetingID else { return }
        let id = beginAction()
        actionMessage = ""
        clearSpeakersState()
        let scope = speakerScopeProvider(snapshot)
        Task {
            let outcome = await MeetingSpeakerService.inventory(
                snapshot,
                scope: scope,
                runner: runner)
            guard accepts(id, for: snapshot.meetingID) else { return }
            finishAction()
            switch outcome {
            case .ready(let inv):
                if inv.speakers.isEmpty {
                    actionMessage = L.t(
                        "В стенограмме нет размеченных спикеров.",
                        "No labelled speakers were found in the transcript.",
                        "逐字稿中未找到已标注的说话人。")
                } else {
                    speakerInventory = inv
                    speakerInventoryMeetingID = snapshot.meetingID
                    showSpeakersSheet = true
                }
            case .failed(let message):
                actionMessage = message
            }
        }
    }

    func prepareSpeakerRename(
        for snapshot: MeetingProcessingSnapshot,
        pairs: [SpeakerRenamePair]
    ) {
        guard !actionBusy, isSpeakersSheetPresented(for: snapshot) else { return }
        let id = beginAction()
        speakerError = ""
        let scope = speakerScopeProvider(snapshot)
        Task {
            let outcome = await MeetingSpeakerService.plan(
                snapshot,
                scope: scope,
                pairs: pairs,
                runner: runner)
            guard accepts(id, for: snapshot.meetingID) else { return }
            finishAction()
            switch outcome {
            case .ready(let planned):
                plannedSpeakerRename = planned
            case .failed(let message):
                speakerError = message
            }
        }
    }

    func runSpeakerRename(
        for current: MeetingProcessingSnapshot,
        onApplied: @escaping @MainActor (SpeakerRenameApplyResult) -> Void
    ) {
        guard !actionBusy else { return }
        let decision = MeetingSpeakerService.confirmRename(
            planned: plannedSpeakerRename,
            currentMeeting: current,
            displayedMeeting: displayedMeeting,
            isPresented: isSpeakersSheetPresented(for: current),
            currentScope: speakerScopeProvider(current))
        switch decision {
        case .ignore:
            return
        case .scopeChanged(let message):
            clearSpeakersState()
            actionMessage = message
        case .proceed(let planned):
            let id = beginAction()
            speakerError = ""
            Task {
                let outcome = await MeetingSpeakerService.apply(planned, runner: runner)
                if case .applied(let applied) = outcome {
                    onApplied(applied)
                }
                guard accepts(id, for: planned.meeting.meetingID) else { return }
                finishAction()
                switch outcome {
                case .applied(let applied):
                    clearSpeakersState()
                    actionMessage = MeetingSpeakerService.resultMessage(for: applied)
                case .failed(let message):
                    plannedSpeakerRename = nil
                    speakerError = message
                }
            }
        }
    }

    private func clearSpeakersState() {
        showSpeakersSheet = false
        speakerInventory = nil
        speakerInventoryMeetingID = nil
        plannedSpeakerRename = nil
        speakerError = ""
    }
}

#endif
