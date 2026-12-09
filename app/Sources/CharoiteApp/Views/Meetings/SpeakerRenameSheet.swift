import SwiftUI

#if os(macOS)

/// Диалог переименования и объединения спикеров встречи (№1209).
///
/// Поддерживает одновременное изменение нескольких дорожек (обмен A ↔ B и
/// слияние двух дорожек в одного участника) в два шага: редактирование →
/// сухой план (`--plan-json`) → подтверждение по 64-hex токену (`--yes`).
struct SpeakerRenameSheet: View {
    let meeting: MeetingProcessingSnapshot
    let inventory: MeetingSpeakerInventory
    @ObservedObject var controller: MeetingCardActionController
    let isRebuilding: Bool
    let onApplied: @MainActor (SpeakerRenameApplyResult) -> Void

    @State private var draftNames: [String: String] = [:]

    private var changedPairs: [SpeakerRenamePair] {
        inventory.speakers.compactMap { item in
            let next = (draftNames[item.name] ?? item.name)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !next.isEmpty, next != item.name else { return nil }
            return SpeakerRenamePair(from: item.name, to: next)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(
                L.t("Спикеры встречи", "Meeting speakers", "会议说话人"),
                systemImage: "person.2"
            )
            .font(.headline)
            Text(meeting.title)
                .font(.subheadline.weight(.medium))

            if let planned = controller.plannedSpeakerRename,
               planned.meeting.meetingID == meeting.meetingID {
                previewStep(planned)
            } else {
                editStep
            }

            if !controller.speakerError.isEmpty {
                Text(controller.speakerError)
                    .font(.caption)
                    .foregroundStyle(Theme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(16)
        .frame(width: 560, height: 420)
        .interactiveDismissDisabled(controller.actionBusy)
        .onAppear { seedDrafts() }
        .onChange(of: inventory) { _, _ in seedDrafts() }
    }

    private var editStep: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(L.t(
                "Измените имена нужных дорожек. Можно менять местами двух спикеров разом или объединить две дорожки в одно имя.",
                "Edit any speaker names below. You can swap two speakers at once or merge two tracks into one name.",
                "修改下方的说话人名称。支持一次互换两位说话人，或将两条音轨合并为同一名称。"))
                .font(.callout)
                .foregroundStyle(.secondary)

            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(inventory.speakers) { item in
                        speakerRow(item)
                    }
                }
                .padding(2)
            }

            HStack {
                if controller.actionBusy { ProgressView().controlSize(.small) }
                Spacer()
                Button(L.t("Отмена", "Cancel", "取消")) {
                    controller.dismissSpeakersSheet()
                }
                .charoite(.quiet, .l)
                .keyboardShortcut(.cancelAction)
                .disabled(controller.actionBusy)

                Button(L.t("Проверить изменения…", "Review changes…", "检查更改…")) {
                    controller.prepareSpeakerRename(for: meeting, pairs: changedPairs)
                }
                .charoite(.prominent, .l)
                .disabled(controller.actionBusy || isRebuilding || changedPairs.isEmpty)
            }
        }
    }

    private func speakerRow(_ item: MeetingSpeakerItem) -> some View {
        let otherNames = inventory.speakers
            .map(\.name)
            .filter { $0 != item.name && !item.name.isEmpty }
        let binding = Binding<String>(
            get: { draftNames[item.name] ?? item.name },
            set: { draftNames[item.name] = $0 })
        return HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Text(item.name)
                        .font(.callout.weight(.medium))
                        .lineLimit(1)
                    if item.isNeutral {
                        Text(L.t("не определён", "unnamed", "未命名"))
                            .font(.caption2)
                            .foregroundStyle(Theme.warning)
                    }
                }
                Text(L.t(
                    "Реплик: \(item.utterances)",
                    "Utterances: \(item.utterances)",
                    "发言数：\(item.utterances)"))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .frame(width: 185, alignment: .leading)

            Image(systemName: "arrow.right")
                .font(.caption)
                .foregroundStyle(.secondary)

            TextField(item.name, text: binding)
                .textFieldStyle(.roundedBorder)
                .disabled(controller.actionBusy)

            if !otherNames.isEmpty {
                Menu {
                    ForEach(otherNames, id: \.self) { candidate in
                        Button(candidate) { draftNames[item.name] = candidate }
                    }
                } label: {
                    Image(systemName: "arrow.triangle.merge")
                }
                .menuStyle(.borderlessButton)
                .frame(width: 24)
                .disabled(controller.actionBusy)
                .help(L.t("Объединить с другим спикером", "Merge with another speaker", "与其他说话人合并"))
            }
        }
        .padding(.vertical, 3)
    }

    private func previewStep(_ planned: PlannedSpeakerRename) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(L.t(
                "Проверьте план перед записью. Прежняя версия сохранится в .prev/.",
                "Review the plan before writing. The previous copy is kept in .prev/.",
                "写入前请确认计划。原版本将保存在 .prev/ 中。"))
                .font(.callout)
                .foregroundStyle(.secondary)

            ScrollView {
                Text(planned.plan.text)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(8)
            .background(
                RoundedRectangle(cornerRadius: Theme.radiusCard)
                    .fill(Color(nsColor: .quaternarySystemFill)))

            HStack {
                Button(L.t("Назад", "Back", "返回")) {
                    controller.clearSpeakerRenamePlan()
                }
                .charoite(.quiet, .l)
                .disabled(controller.actionBusy)
                Spacer()
                if controller.actionBusy { ProgressView().controlSize(.small) }
                Button(L.t("Отмена", "Cancel", "取消")) {
                    controller.dismissSpeakersSheet()
                }
                .charoite(.quiet, .l)
                .keyboardShortcut(.cancelAction)
                .disabled(controller.actionBusy)
                Button(L.t("Применить", "Apply", "应用")) {
                    controller.runSpeakerRename(for: meeting, onApplied: onApplied)
                }
                .charoite(.prominent, .l)
                .disabled(controller.actionBusy || isRebuilding || !controller.isSpeakersSheetPresented(for: meeting))
            }
        }
    }

    private func seedDrafts() {
        var next: [String: String] = [:]
        for item in inventory.speakers {
            next[item.name] = item.name
        }
        draftNames = next
    }
}

#endif
