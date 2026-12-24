import AppKit
import SwiftUI

#if os(macOS)

/// Tracks the actual AppKit `NSWindow` lifecycle (close, hide, miniaturize, orderOut/`isVisible`,
/// app hide, window detach/reattach) rather than relying solely on SwiftUI `onDisappear`.
struct VoiceWindowHostObserver: NSViewRepresentable {
    func makeNSView(context: Context) -> HostView {
        let view = HostView()
        // Each live NSView owns its own registration, even while SwiftUI is replacing it.
        let hostID = UUID()
        view.onVisibilityChange = { visible in
            VoiceModeService.shared.setHostVisible(hostID, visible: visible)
        }
        return view
    }

    func updateNSView(_ nsView: HostView, context: Context) {}

    static func dismantleNSView(_ nsView: HostView, coordinator: ()) {
        nsView.dismantle()
    }

    final class HostView: NSView {
        var onVisibilityChange: (@MainActor (Bool) -> Void)?
        private weak var observedWindow: NSWindow?
        private var visibilityObservation: NSKeyValueObservation?
        private var observingApp = false
        private var closingWindow = false
        private var miniaturizedWindow = false
        private var appHidden = false
        private var dismantled = false
        private var lastReportedVisible: Bool?

        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func viewDidHide() {
            super.viewDidHide()
            reportVisibility()
        }

        override func viewDidUnhide() {
            super.viewDidUnhide()
            reportVisibility()
        }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            syncWindowAttachment()
        }

        override func viewDidMoveToSuperview() {
            super.viewDidMoveToSuperview()
            syncWindowAttachment()
        }

        func syncWindowAttachment() {
            guard !dismantled else { return }
            ensureAppObservers()
            let currentWindow = self.window
            if currentWindow !== observedWindow {
                detachWindowObservers()
                observedWindow = currentWindow
                closingWindow = false
                miniaturizedWindow = currentWindow?.isMiniaturized ?? false
                appHidden = NSApp?.isHidden == true
                if let win = currentWindow {
                    attachWindowObservers(to: win)
                }
            }
            reportVisibility()
        }

        func dismantle() {
            guard !dismantled else { return }
            dismantled = true
            detachWindowObservers()
            detachAppObservers()
            observedWindow = nil
            reportVisibility()
            onVisibilityChange = nil
        }

        var isEffectivelyVisible: Bool {
            guard !dismantled, let win = self.window, self.superview != nil else { return false }
            guard !closingWindow, !miniaturizedWindow, !appHidden else { return false }
            if NSApp?.isHidden == true { return false }
            return win.isVisible && !win.isMiniaturized && !isHiddenOrHasHiddenAncestor
        }

        private func ensureAppObservers() {
            guard !observingApp else { return }
            observingApp = true
            let center = NotificationCenter.default
            center.addObserver(self, selector: #selector(handleAppHidden), name: NSApplication.willHideNotification, object: nil)
            center.addObserver(self, selector: #selector(handleAppHidden), name: NSApplication.didHideNotification, object: nil)
            center.addObserver(self, selector: #selector(handleAppUnhidden), name: NSApplication.didUnhideNotification, object: nil)
        }

        private func detachAppObservers() {
            guard observingApp else { return }
            observingApp = false
            let center = NotificationCenter.default
            center.removeObserver(self, name: NSApplication.willHideNotification, object: nil)
            center.removeObserver(self, name: NSApplication.didHideNotification, object: nil)
            center.removeObserver(self, name: NSApplication.didUnhideNotification, object: nil)
        }

        private func attachWindowObservers(to win: NSWindow) {
            let center = NotificationCenter.default
            center.addObserver(self, selector: #selector(handleWindowWillClose), name: NSWindow.willCloseNotification, object: win)
            center.addObserver(self, selector: #selector(handleWindowMiniaturized), name: NSWindow.willMiniaturizeNotification, object: win)
            center.addObserver(self, selector: #selector(handleWindowMiniaturized), name: NSWindow.didMiniaturizeNotification, object: win)
            center.addObserver(self, selector: #selector(handleWindowDeminiaturized), name: NSWindow.didDeminiaturizeNotification, object: win)
            center.addObserver(self, selector: #selector(handleWindowActivated), name: NSWindow.didBecomeKeyNotification, object: win)
            center.addObserver(self, selector: #selector(handleWindowActivated), name: NSWindow.didBecomeMainNotification, object: win)
            center.addObserver(self, selector: #selector(handleWindowVisibilityChanged), name: NSWindow.didChangeOcclusionStateNotification, object: win)
            visibilityObservation = win.observe(\.isVisible, options: [.new]) { [weak self, weak win] _, change in
                let becameVisible = change.newValue ?? false
                let apply = {
                    MainActor.assumeIsolated {
                        guard let self, let win, win === self.observedWindow else { return }
                        if becameVisible {
                            self.closingWindow = false
                        }
                        self.reportVisibility()
                    }
                }
                if Thread.isMainThread {
                    apply()
                } else {
                    DispatchQueue.main.async(execute: apply)
                }
            }
        }

        private func detachWindowObservers() {
            visibilityObservation?.invalidate()
            visibilityObservation = nil
            guard let win = observedWindow else { return }
            let center = NotificationCenter.default
            center.removeObserver(self, name: NSWindow.willCloseNotification, object: win)
            center.removeObserver(self, name: NSWindow.willMiniaturizeNotification, object: win)
            center.removeObserver(self, name: NSWindow.didMiniaturizeNotification, object: win)
            center.removeObserver(self, name: NSWindow.didDeminiaturizeNotification, object: win)
            center.removeObserver(self, name: NSWindow.didBecomeKeyNotification, object: win)
            center.removeObserver(self, name: NSWindow.didBecomeMainNotification, object: win)
            center.removeObserver(self, name: NSWindow.didChangeOcclusionStateNotification, object: win)
        }

        @objc private func handleWindowWillClose(_ notification: Notification) {
            closingWindow = true
            reportVisibility()
        }

        @objc private func handleWindowMiniaturized(_ notification: Notification) {
            miniaturizedWindow = true
            reportVisibility()
        }

        @objc private func handleWindowDeminiaturized(_ notification: Notification) {
            miniaturizedWindow = false
            closingWindow = false
            reportVisibility()
        }

        @objc private func handleWindowActivated(_ notification: Notification) {
            guard let win = self.window, win.isVisible, !win.isMiniaturized else { return }
            closingWindow = false
            miniaturizedWindow = false
            reportVisibility()
        }

        @objc private func handleWindowVisibilityChanged(_ notification: Notification) {
            if let win = self.window, win.isVisible {
                closingWindow = false
            }
            reportVisibility()
        }

        @objc private func handleAppHidden(_ notification: Notification) {
            appHidden = true
            reportVisibility()
        }

        @objc private func handleAppUnhidden(_ notification: Notification) {
            appHidden = false
            reportVisibility()
        }

        private func reportVisibility() {
            let visible = isEffectivelyVisible
            guard lastReportedVisible != visible else { return }
            lastReportedVisible = visible
            onVisibilityChange?(visible)
        }

        deinit {
            NotificationCenter.default.removeObserver(self)
        }
    }
}

/// Live voice dialog dock shared across the main workspace (`WorkspaceView`) and standalone `LocalChatView`.
///
/// Displays the audio-reactive `VoiceOrbView`, clear live status, latest ephemeral user/assistant turn,
/// clickable source chips (which navigate to meeting cards without terminating the dialog), and
/// direct pause/send/interrupt/close controls.
struct VoiceDialogDock: View {
    @ObservedObject private var voice = VoiceModeService.shared
    @ObservedObject private var sufler = SuflerService.shared
    @ObservedObject private var dictation = DictationService.shared

    var compact: Bool = false

    /// Bounds the scrollable turn area so long answers never push controls or chat input off-screen
    /// in compact layouts (520x420 standalone chat window and 430pt drawer).
    static func maxTurnContentHeight(compact: Bool) -> CGFloat {
        compact ? 96 : 180
    }

    private var orbAccessibilityLabel: String {
        switch voice.phase {
        case .recording:
            return voice.speechDetected
                ? L.t("Отправить вопрос сейчас", "Send question now", "立即发送问题")
                : L.t("Поставить диалог на паузу", "Pause dialog", "暂停对话")
        case .processing:
            return L.t("Прервать ответ и задать новый вопрос", "Interrupt answer and ask again", "打断回复并重新提问")
        case .startingProcess, .requestingPermission:
            return L.t("Отменить запуск голоса", "Cancel voice startup", "取消启动语音")
        case .idle, .ready, .pausedForMeeting, .error:
            return L.t("Начать или продолжить разговор голосом", "Start or resume voice dialog", "开始或继续语音对话")
        }
    }

    private var phaseBadgeTitle: String {
        switch voice.phase {
        case .recording:
            return voice.speechDetected
                ? L.t("Слышу вас", "Hearing you", "正在听您说")
                : L.t("Слушаю", "Listening", "正在聆听")
        case .processing:
            if voice.isSpeakingOutput {
                return L.t("Отвечаю", "Speaking", "正在回复")
            }
            return voice.currentTurn != nil
                ? L.t("Подготовка", "Preparing", "准备中")
                : L.t("Думаю", "Thinking", "正在思考")
        case .startingProcess, .requestingPermission:
            return L.t("Запуск", "Starting", "正在启动")
        case .ready:
            return voice.autoListenPending
                ? L.t("Слушаю дальше", "Listening next", "继续聆听")
                : L.t("На паузе", "Paused", "已暂停")
        case .pausedForMeeting:
            return L.t("Запись встречи", "Meeting active", "正在录制会议")
        case .error:
            return L.t("Ошибка", "Error", "错误")
        case .idle:
            return L.t("Голос", "Voice", "语音")
        }
    }

    var body: some View {
        HStack(alignment: .center, spacing: compact ? 12 : 16) {
            Button {
                voice.handleOrbTap()
            } label: {
                VoiceOrbView(
                    phase: voice.phase,
                    speechDetected: voice.speechDetected,
                    isSpeakingOutput: voice.isSpeakingOutput,
                    meter: voice.levelMeter,
                    style: .stage,
                    size: compact ? 54 : 68
                )
            }
            .buttonStyle(.plain)
            .disabled(sufler.hasActiveLifecycle || dictation.isRecording)
            .accessibilityIdentifier("voice.orb")
            .help(orbAccessibilityLabel)
            .accessibilityLabel(orbAccessibilityLabel)

            VStack(alignment: .leading, spacing: 5) {
                headerRow

                if case .error(let errText) = voice.phase {
                    Text(errText)
                        .font(.caption)
                        .foregroundStyle(Theme.warning)
                        .fixedSize(horizontal: false, vertical: true)
                } else if !voice.statusText.isEmpty {
                    Text(voice.statusText)
                        .font(.caption)
                        .foregroundStyle(voice.phase == .pausedForMeeting ? Theme.warning : .secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if let turn = voice.currentTurn {
                    turnSummary(turn)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, compact ? 12 : 16)
        .padding(.vertical, compact ? 10 : 12)
        .background(Theme.accent.opacity(0.045))
    }

    @ViewBuilder
    private var titleAndBadge: some View {
        HStack(spacing: 6) {
            Text(L.t("Голосовой диалог", "Voice dialog", "语音对话"))
                .font(.callout.weight(.semibold))
                .lineLimit(1)
            Text(phaseBadgeTitle)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(badgeColor)
                .padding(.horizontal, 7)
                .padding(.vertical, 2)
                .background(Capsule().fill(badgeColor.opacity(0.13)))
                .lineLimit(1)
            if voice.phase == .recording && !voice.aecEnabled {
                Text(L.t("без эхоподавления", "no hardware AEC", "无硬件回声消除"))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
    }

    @ViewBuilder
    private var headerRow: some View {
        // Keep Pause/Close and primary actions fully visible in narrow 430pt/520pt layouts
        // by stacking controls onto their own row whenever a single row would clip them.
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) {
                titleAndBadge
                    .fixedSize(horizontal: true, vertical: false)
                Spacer(minLength: 4)
                actionButtons
            }
            VStack(alignment: .leading, spacing: 6) {
                titleAndBadge
                actionButtons
            }
        }
    }

    private var badgeColor: Color {
        switch voice.phase {
        case .recording:
            return voice.speechDetected ? Theme.sky : Theme.accent
        case .processing:
            return Theme.violet
        case .pausedForMeeting, .error:
            return Theme.warning
        case .startingProcess, .requestingPermission, .ready, .idle:
            return Theme.accent
        }
    }

    @ViewBuilder
    private var actionButtons: some View {
        HStack(spacing: 6) {
            if voice.phase == .recording {
                Button(L.t("Отправить", "Send", "发送")) {
                    voice.toggleRecordOrSend()
                }
                .charoite(.regular, .s)
                Button(L.t("Пауза", "Pause", "暂停")) {
                    voice.pauseListening()
                }
                .charoite(.quiet, .s)
            } else if voice.phase == .processing {
                Button(L.t("Перебить", "Interrupt", "打断")) {
                    voice.interruptAndListen()
                }
                .charoite(.regular, .s)
                .disabled(sufler.hasActiveLifecycle || dictation.isRecording)
                Button(L.t("Отмена", "Cancel", "取消")) {
                    voice.cancelCurrent()
                }
                .charoite(.quiet, .s)
            } else if voice.phase == .startingProcess || voice.phase == .requestingPermission {
                Button(L.t("Отмена", "Cancel", "取消")) {
                    voice.cancelCurrent()
                }
                .charoite(.quiet, .s)
            } else if voice.phase == .ready {
                Button(L.t("Слушать", "Listen", "聆听")) {
                    voice.toggleRecordOrSend()
                }
                .charoite(.regular, .s)
                .disabled(sufler.hasActiveLifecycle || dictation.isRecording)
            } else if case .error = voice.phase {
                Button(L.t("Повторить", "Retry", "重试")) {
                    voice.toggleRecordOrSend()
                }
                .charoite(.regular, .s)
                .disabled(sufler.hasActiveLifecycle || dictation.isRecording)
            }

            Button(L.t("Закрыть", "Close", "关闭")) {
                voice.closeSession()
            }
            .charoite(.quiet, .s)
        }
        .fixedSize(horizontal: true, vertical: false)
        .layoutPriority(1)
    }

    @ViewBuilder
    private func turnTextContent(_ turn: VoiceTurnEntry) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if !turn.userText.isEmpty {
                Text(L.t("Вы: ", "You: ", "你：") + turn.userText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
            if !turn.answerText.isEmpty {
                Text(turn.answerText)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
    }

    @ViewBuilder
    private func turnSummary(_ turn: VoiceTurnEntry) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if !turn.userText.isEmpty || !turn.answerText.isEmpty {
                ViewThatFits(in: .vertical) {
                    turnTextContent(turn)
                    ScrollView(.vertical) {
                        turnTextContent(turn)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .frame(maxHeight: Self.maxTurnContentHeight(compact: compact))
            }
            if !turn.sources.isEmpty {
                SourceChipsRow(sources: turn.sources)
            }
            if turn.pausedForMeeting {
                Text(L.t("пауза: идёт запись встречи", "paused: meeting recording active", "已暂停：正在录制会议"))
                    .font(.caption2)
                    .foregroundStyle(Theme.warning)
            } else if turn.interrupted {
                Text(L.t("ответ прерван", "response interrupted", "回复已中断"))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            if !turn.error.isEmpty && turn.error != voice.statusText {
                Text(turn.error)
                    .font(.caption2)
                    .foregroundStyle(Theme.warning)
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.radiusCard, style: .continuous)
            .fill(Color(nsColor: .controlBackgroundColor)))
        .overlay(RoundedRectangle(cornerRadius: Theme.radiusCard, style: .continuous)
            .strokeBorder(Color.primary.opacity(0.10), lineWidth: 1))
    }
}

#endif
