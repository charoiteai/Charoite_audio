import SwiftUI

#if os(macOS)

/// Нижняя строка ввода во время встречи: вопрос ассистенту, диктовка и ручная метка момента (№1244).
struct SuflerAskBar: View {
    @ObservedObject var sufler: SuflerService
    @Binding var question: String

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "questionmark.bubble")
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            TextField(L.t("Спросить по этой встрече и графу…",
                          "Ask about this meeting and the graph…",
                          "就本次会议和图谱提问…"),
                      text: $question)
                .textFieldStyle(.plain)
                .onSubmit { submitQuestion() }
            DictationButton(text: $question)
            Button {
                submitBookmark()
            } label: {
                Label(L.t("Метка", "Mark", "标记"), systemImage: "bookmark")
                    .labelStyle(.iconOnly)
            }
            .charoite(.quiet)
            .keyboardShortcut("m", modifiers: [.command, .shift])
            .help(L.t("Поставить ручную метку момента (⌘⇧M): с текстом поля или без",
                      "Bookmark this moment (⌘⇧M): optional note from input",
                      "标记当前时刻（⌘⇧M）：可附带输入框备注"))
            .accessibilityIdentifier("meeting.bookmark")
            Button(L.t("Спросить", "Ask", "提问")) { submitQuestion() }
                .charoite(.prominent)
                // при идущей подсказке вопрос отбрасывает guard в ask
                // (демон-то принял бы, отказ живёт на стороне приложения),
                // а поле уже очистилось — текст терялся (ревью 16.08)
                .disabled(question.trimmingCharacters(in: .whitespaces).isEmpty
                          || (sufler.isHinting && !sufler.liveFeed))
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
    }

    private func submitQuestion() {
        let q = question.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty, sufler.isRunning, !sufler.isHinting || sufler.liveFeed else { return }
        question = ""
        sufler.ask(q)
    }

    private func submitBookmark() {
        guard sufler.isRunning else { return }
        let note = question.trimmingCharacters(in: .whitespacesAndNewlines)
        question = ""
        sufler.bookmark(note)
    }
}

#endif
