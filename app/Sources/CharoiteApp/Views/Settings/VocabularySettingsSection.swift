import AppKit
import SwiftUI

#if os(macOS)

/// Секция Настроек для словаря замен `sufler.vocabulary` (№1211).
struct VocabularySettingsSection: View {
    @AppStorage("charoite.root") private var root = ""
    @State private var outcome: VocabularyLoadOutcome = .loaded(VocabularySnapshot(entries: [], fileData: Data()))
    @State private var editorSnapshot: VocabularySnapshot?

    private var currentRoot: URL {
        _ = root
        return AppSettings.charoiteRoot
    }

    var body: some View {
        Section(L.t("Словарь замен", "Replacement dictionary", "替换词典")) {
            HStack(spacing: 10) {
                summaryView
                Spacer()
                switch outcome {
                case .loaded:
                    Button(L.t("Редактировать словарь…", "Edit dictionary…", "编辑词典…")) {
                        reload()
                        if case .loaded(let snapshot) = outcome {
                            editorSnapshot = snapshot
                        }
                    }
                    .charoite(.regular, .s)
                case .unsupported:
                    Button(L.t("Открыть config.yaml", "Open config.yaml", "打开 config.yaml")) {
                        let cfg = currentRoot.appendingPathComponent("config/config.yaml")
                        NSWorkspace.shared.open(cfg)
                    }
                    .charoite(.regular, .s)
                case .missingConfig:
                    EmptyView()
                }
            }
            Text(L.t(
                "Исправляет термины и фамилии, которые STT искажает (регистронезависимо, по границам слов). Работает на живой записи, диктовке, заметках и импорте; изменения вступают в силу со следующей записи.",
                "Fixes domain terms and names that STT mangles (case-insensitive, whole-word match). Works in live recording, dictation, notes and import; changes apply to the next recording.",
                "修正语音识别容易出错的术语和姓名（不区分大小写、按词边界匹配）。适用于实时录制、听写、笔记和导入；更改将在下次录制生效。"))
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .onAppear { reload() }
        .onChange(of: root) { _, _ in reload() }
        .sheet(item: $editorSnapshot) { snapshot in
            VocabularyEditorSheet(
                root: currentRoot,
                snapshot: snapshot,
                onSaved: { saved in
                    outcome = .loaded(saved)
                    editorSnapshot = nil
                },
                onCancel: {
                    editorSnapshot = nil
                    reload()
                })
        }
    }

    @ViewBuilder
    private var summaryView: some View {
        switch outcome {
        case .loaded(let snapshot):
            if snapshot.entries.isEmpty {
                Text(L.t("Правил пока нет", "No rules yet", "暂无规则"))
                    .foregroundStyle(.secondary)
            } else {
                Text(L.t(
                    "Правил: \(snapshot.entries.count)",
                    "Rules: \(snapshot.entries.count)",
                    "规则数：\(snapshot.entries.count)"))
            }
        case .missingConfig:
            Text(L.t(
                "config.yaml появится после мастера настройки",
                "config.yaml will appear after the setup wizard",
                "完成设置向导后将生成 config.yaml"))
                .font(.caption)
                .foregroundStyle(.secondary)
        case .unsupported(let reason):
            Text(reason)
                .font(.caption)
                .foregroundStyle(Theme.warning)
        }
    }

    private func reload() {
        outcome = VocabularyConfig.load(root: currentRoot)
    }
}

struct VocabularyEditorSheet: View {
    let root: URL
    let snapshot: VocabularySnapshot
    let onSaved: @MainActor (VocabularySnapshot) -> Void
    let onCancel: @MainActor () -> Void

    @State private var entries: [VocabularyEntry] = []
    @State private var newWrong = ""
    @State private var newRight = ""
    @State private var saving = false
    @State private var errorMessage = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(
                L.t("Словарь замен STT", "STT replacement dictionary", "语音识别替换词典"),
                systemImage: "character.book.closed"
            )
            .font(.headline)

            Text(L.t(
                "Слева — как распознаётся ошибочно, справа — как должно писаться. Правила сохраняются в sufler.vocabulary файла config.yaml.",
                "Left — misheard text, right — target spelling. Rules are saved to sufler.vocabulary in config.yaml.",
                "左侧为误识别文本，右侧为正确写法。规则保存在 config.yaml 的 sufler.vocabulary 中。"))
                .font(.callout)
                .foregroundStyle(.secondary)

            HStack(spacing: 8) {
                TextField(L.t("Как слышит (напр. чароид)", "Heard as", "识别为"), text: $newWrong)
                    .textFieldStyle(.roundedBorder)
                    .disabled(saving)
                Image(systemName: "arrow.right")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField(L.t("Как писать (напр. Чароит)", "Write as", "替换为"), text: $newRight)
                    .textFieldStyle(.roundedBorder)
                    .disabled(saving)
                    .onSubmit { addNewEntry() }
                Button(L.t("Добавить", "Add", "添加")) {
                    addNewEntry()
                }
                .charoite(.regular, .s)
                .disabled(saving || newWrong.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            if entries.isEmpty {
                Text(L.t(
                    "Список пуст. Добавьте первую пару выше.",
                    "The list is empty. Add your first pair above.",
                    "列表为空。请在上方添加第一条规则。"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach($entries) { $entry in
                            HStack(spacing: 8) {
                                TextField(L.t("Как слышит", "Heard as", "识别为"), text: $entry.wrong)
                                    .textFieldStyle(.roundedBorder)
                                    .disabled(saving)
                                Image(systemName: "arrow.right")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                TextField(L.t("Как писать", "Write as", "替换为"), text: $entry.right)
                                    .textFieldStyle(.roundedBorder)
                                    .disabled(saving)
                                Button {
                                    entries.removeAll { $0.id == entry.id }
                                    errorMessage = ""
                                } label: {
                                    Image(systemName: "trash")
                                }
                                .buttonStyle(.plain)
                                .foregroundStyle(.secondary)
                                .disabled(saving)
                                .help(L.t("Удалить правило", "Remove rule", "删除规则"))
                                .accessibilityLabel(L.t("Удалить правило", "Remove rule", "删除规则"))
                            }
                        }
                    }
                    .padding(2)
                }
            }

            if !errorMessage.isEmpty {
                Text(errorMessage)
                    .font(.caption)
                    .foregroundStyle(Theme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack {
                if saving { ProgressView().controlSize(.small) }
                Spacer()
                Button(L.t("Отмена", "Cancel", "取消")) {
                    onCancel()
                }
                .charoite(.quiet, .l)
                .keyboardShortcut(.cancelAction)
                .disabled(saving)

                Button(L.t("Сохранить", "Save", "保存")) {
                    saveEntries()
                }
                .charoite(.prominent, .l)
                .disabled(saving)
            }
        }
        .padding(16)
        .frame(width: 560, height: 420)
        .interactiveDismissDisabled(saving)
        .onAppear {
            entries = snapshot.entries
            errorMessage = ""
        }
    }

    private func addNewEntry() {
        let wrong = newWrong.trimmingCharacters(in: .whitespacesAndNewlines)
        let right = newRight.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !wrong.isEmpty else { return }
        if entries.contains(where: {
            $0.wrong.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == wrong.lowercased()
        }) {
            errorMessage = L.t(
                "Правило для «\(wrong)» уже есть в списке.",
                "A rule for “\(wrong)” is already in the list.",
                "列表中已存在「\(wrong)」的规则。")
            return
        }
        entries.append(VocabularyEntry(wrong: wrong, right: right))
        newWrong = ""
        newRight = ""
        errorMessage = ""
    }

    private func saveEntries() {
        guard !saving else { return }
        var toSave = entries
        let pendingWrong = newWrong.trimmingCharacters(in: .whitespacesAndNewlines)
        let pendingRight = newRight.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pendingWrong.isEmpty || !pendingRight.isEmpty {
            toSave.append(VocabularyEntry(wrong: pendingWrong, right: pendingRight))
        }
        saving = true
        errorMessage = ""
        Task {
            let outcome = await VocabularyConfig.save(toSave, snapshot: snapshot, root: root)
            saving = false
            switch outcome {
            case .saved(let saved):
                onSaved(saved)
            case .changed:
                errorMessage = L.t(
                    "config.yaml изменился с момента открытия окна — закройте и откройте словарь заново.",
                    "config.yaml changed since this sheet opened — close and reopen the dictionary.",
                    "窗口打开后 config.yaml 已更改——请关闭并重新打开词典。")
            case .failed(let reason):
                errorMessage = reason
            }
        }
    }
}

#endif
