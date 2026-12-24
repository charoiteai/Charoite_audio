import SwiftUI

#if os(macOS)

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
            return voice.isSpeakingOutput
                ? L.t("Отвечаю", "Speaking", "正在回复")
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
            .help(orbAccessibilityLabel)
            .accessibilityLabel(orbAccessibilityLabel)

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) {
                    Text(L.t("Голосовой диалог", "Voice dialog", "语音对话"))
                        .font(.callout.weight(.semibold))
                    Text(phaseBadgeTitle)
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(badgeColor)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(badgeColor.opacity(0.13)))
                    if voice.phase == .recording && !voice.aecEnabled {
                        Text(L.t("без эхоподавления", "no hardware AEC", "无硬件回声消除"))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 4)
                    actionButtons
                }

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
    }

    @ViewBuilder
    private func turnSummary(_ turn: VoiceTurnEntry) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if !turn.userText.isEmpty {
                Text(L.t("Вы: ", "You: ", "你：") + turn.userText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
            if !turn.answerText.isEmpty {
                Text(turn.answerText)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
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
