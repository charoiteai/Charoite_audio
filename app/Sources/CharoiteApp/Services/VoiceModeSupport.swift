import AVFoundation
import Foundation

#if os(macOS)

extension VoiceModeService {
    enum Phase: Equatable {
        case idle
        case startingProcess
        case requestingPermission
        case ready
        case recording
        case processing
        case pausedForMeeting
        case error(String)

        var isActiveSession: Bool {
            switch self {
            case .startingProcess, .requestingPermission, .ready, .recording, .processing:
                return true
            case .idle, .pausedForMeeting, .error:
                return false
            }
        }

        var canCancel: Bool {
            switch self {
            case .startingProcess, .requestingPermission, .recording, .processing:
                return true
            case .idle, .ready, .pausedForMeeting, .error:
                return false
            }
        }
    }

    enum StopReason: Equatable {
        case userClosed
        case meetingStarted
        case meetingPausedEvent
        case viewDisappeared
        case appClosing
    }

    typealias TimerCanceller = @MainActor () -> Void
    typealias TimerScheduler = @MainActor (_ delay: TimeInterval, _ action: @escaping @MainActor () -> Void) -> TimerCanceller

    /// Computes deadline synchronously at scheduling time so busy main-thread work never extends it.
    static func defaultScheduleTimer(
        _ delay: TimeInterval,
        action: @escaping @MainActor () -> Void
    ) -> TimerCanceller {
        let clamped = max(0.0, delay)
        let deadline = ContinuousClock.now + .seconds(clamped)
        let tol: Duration = clamped < 1.0 ? .zero : .milliseconds(50)
        var cancelled = false
        let task = Task { @MainActor in
            if clamped > 0 {
                try? await ContinuousClock().sleep(until: deadline, tolerance: tol)
            } else {
                await Task.yield()
            }
            guard !cancelled, !Task.isCancelled else { return }
            action()
        }
        return {
            cancelled = true
            task.cancel()
        }
    }

    static func defaultMicPermission(_ completion: @escaping @MainActor (Bool) -> Void) {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            completion(true)
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        completion(granted)
                    }
                }
            }
        default:
            completion(false)
        }
    }

    /// Detects explicit Russian/English conversational farewell phrases that should pause the continuous loop.
    static func isFarewell(_ text: String) -> Bool {
        let normalized = text
            .lowercased()
            .components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }
            .joined(separator: " ")
        guard !normalized.isEmpty else { return false }
        let phrases: Set<String> = [
            "пока", "до свидания", "до встречи", "до скорой встречи", "увидимся",
            "спасибо пока", "всё пока", "все пока", "всего доброго", "спокойной ночи",
            "заверши диалог", "закончи диалог", "хватит", "достаточно", "отбой",
            "bye", "goodbye", "see you", "end dialog", "stop listening",
        ]
        return phrases.contains(normalized)
    }

    /// Whether the global voice dialog dock should be displayed.
    var isDockVisible: Bool {
        phase != .idle || currentTurn != nil
    }

    /// True whenever Voice Mode owns or is about to re-open the microphone (blocks global dictation).
    var blocksDictation: Bool {
        phase.canCancel || autoListenCancel != nil || bargeInTailCancel != nil
    }

    // MARK: - Window / host lifecycle

    /// Updates actual window/host visibility. Never auto-starts voice when a window becomes visible;
    /// immediately tears down capture and worker when the last visible representation is lost.
    func setHostVisible(_ id: UUID, visible: Bool) {
        if visible {
            activeHosts.insert(id)
        } else {
            let removed = activeHosts.remove(id) != nil
            if removed && activeHosts.isEmpty {
                stopImmediately(reason: .viewDisappeared)
            }
        }
    }

    var hasVisibleHost: Bool {
        !activeHosts.isEmpty
    }

    // MARK: - Primary user actions

    /// Start, resume, or stop the microphone before sending a turn.
    func toggleRecordOrSend() {
        switch phase {
        case .idle, .error, .pausedForMeeting:
            beginSessionAndRecord()
        case .ready:
            guard !isMeetingActive() else {
                stopImmediately(reason: .meetingStarted)
                return
            }
            guard !isDictationActive() else {
                stopAndDiscardBargeInMonitor()
                return
            }
            cancelAutoListen()
            stopAndDiscardBargeInMonitor()
            beginPermissionAndCapture(generation: sessionGeneration)
        case .recording:
            let startSample = capture?.currentTrimmedStartSample() ?? 0
            finishRecordingAndSend(generation: sessionGeneration, fromSample: startSample)
        case .startingProcess, .requestingPermission, .processing:
            break
        }
    }

    /// Interactive orb tap: starts or resumes listening, sends early while speaking,
    /// or interrupts the assistant mid-answer and resumes after confirmed silence.
    func handleOrbTap() {
        switch phase {
        case .idle, .error, .pausedForMeeting, .ready:
            toggleRecordOrSend()
        case .recording:
            if speechDetected {
                let startSample = capture?.currentTrimmedStartSample() ?? 0
                finishRecordingAndSend(generation: sessionGeneration, fromSample: startSample)
            } else {
                pauseListening()
            }
        case .processing:
            interruptAndListen()
        case .startingProcess, .requestingPermission:
            cancelCurrent()
        }
    }

    /// Interrupts the current assistant answer in-process via a confirmed cancel barrier
    /// (preserving conversation history and session no-lookup), then listens for the next question.
    func interruptAndListen(keepBargeInCapture: Bool = false) {
        guard phase == .processing else {
            toggleRecordOrSend()
            return
        }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        guard !isDictationActive() else {
            stopAndDiscardBargeInMonitor()
            return
        }
        requestInProcessCancel(followUp: .listen, keepBargeInCapture: keepBargeInCapture)
    }

    func cancelTimeout() {
        phaseTimeoutCancel?()
        phaseTimeoutCancel = nil
    }

    func stopAndTakeCapture(fromSample: Int = 0) -> Data {
        let cap = capture
        capture = nil
        let lock = captureLock
        captureLock = nil
        defer { try? lock?.close() }
        return cap?.stopAndTakePCM(fromSample: fromSample) ?? Data()
    }

    func stopAndDiscardCapture() {
        let cap = capture
        capture = nil
        cap?.stopAndDiscard()
        let lock = captureLock
        captureLock = nil
        try? lock?.close()
    }

    func handleOutput(_ data: Data, generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        for event in parser.append(data) {
            handleEvent(event, generation: gen)
            guard gen == sessionGeneration else { return }
        }
    }

    func handleSendFailure(generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        failAndTerminate(VoiceStatus.sendFailed)
    }

    /// Starting, recording and processing never overlap. Only the active phase owns a deadline.
    func armTimeout(_ timeout: TimeInterval, for expected: Phase) {
        guard phase == expected else { return }
        cancelTimeout()
        let gen = sessionGeneration
        let op = operationToken
        phaseTimeoutCancel = scheduleTimer(timeout) { [weak self] in
            guard let self,
                  self.phase == expected,
                  gen == self.sessionGeneration,
                  op == self.operationToken else {
                return
            }
            self.phaseTimeoutCancel = nil
            switch expected {
            case .startingProcess:
                let msg = self.awaitingNoLookupAck
                    ? VoiceStatus.restoreFailed
                    : VoiceStatus.startTimeout
                self.failAndTerminate(msg)
            case .recording:
                self.handleRecordingWallClockLimit(generation: gen)
            case .processing:
                self.failAndTerminate(VoiceStatus.replyTimeout)
            default: break
            }
        }
    }
}

/// Resolve strings when the UI requests them, including after a language change.
@MainActor
enum VoiceStatus {
    static var resumeHint: String {
        L.t(
            "Диалог на паузе — нажмите на сферу, чтобы продолжить",
            "Dialog paused — click the orb to continue",
            "对话已暂停——点击光球继续"
        )
    }
    static var recordingCancelled: String { L.t("Запись отменена", "Recording cancelled", "录音已取消") }
    static var replyCancelled: String { L.t("Ответ отменён", "Response cancelled", "回复已取消") }
    static var starting: String { L.t("Запускаю голосовой диалог…", "Starting voice dialog…", "正在启动语音对话…") }
    static var startFailed: String { L.t("Не удалось запустить голосовой процесс", "Failed to launch voice process", "无法启动语音进程") }
    static var checkingPermission: String { L.t("Проверяю доступ к микрофону…", "Checking microphone access…", "正在检查麦克风权限…") }
    static var dictationPaused: String { L.t("Пауза: идёт диктовка", "Paused: dictation active", "已暂停：正在听写") }
    static var permissionDenied: String {
        L.t(
            "Нет доступа к микрофону — откройте Системные настройки › Конфиденциальность › Микрофон",
            "No microphone access — open System Settings › Privacy & Security › Microphone",
            "无麦克风权限——请打开系统设置 › 隐私与安全性 › 麦克风"
        )
    }
    static var hearing: String {
        L.t(
            "Слышу вас — после паузы отвечу сама",
            "Hearing you — I will answer after a pause",
            "正在听您说——停顿后自动回复"
        )
    }
    static var listening: String { L.t("Слушаю — просто говорите", "Listening — just speak", "正在聆听——请直接说话") }
    static var silence: String {
        L.t(
            "Тишина — нажмите на сферу, чтобы продолжить разговор",
            "Quiet — click the orb to continue talking",
            "暂无语音——点击光球继续对话"
        )
    }
    static var emptyRecording: String {
        L.t(
            "Пустая запись — попробуйте сказать ещё раз",
            "Empty recording — please try speaking again",
            "录音为空——请再试一次"
        )
    }
    static var audioSendFailed: String {
        L.t(
            "Не удалось отправить аудио голосовому процессу",
            "Failed to send audio to voice process",
            "无法向语音进程发送音频"
        )
    }
    static var thinking: String { L.t("Думаю…", "Thinking…", "正在思考…") }
    static var captureLimit: String {
        L.t(
            "Захват микрофона остановлен по лимиту — нажмите на сферу, чтобы повторить",
            "Microphone capture stopped at time limit — click the orb to try again",
            "麦克风采集已达时长上限——点击光球重试"
        )
    }
    static var stopUnconfirmed: String {
        L.t(
            "Не удалось подтвердить остановку речи — нажмите на сферу, чтобы продолжить",
            "Could not confirm speech stop — click the orb to continue",
            "无法确认语音已停止——点击光球继续"
        )
    }
    static var stopping: String { L.t("Останавливаю ответ…", "Stopping response…", "正在停止回复…") }
    static var restoreFailed: String {
        L.t(
            "Не удалось восстановить запрет обращения к записям",
            "Failed to restore no-lookup session restriction",
            "无法恢复禁止检索记录状态"
        )
    }
    static var restoring: String { L.t("Восстанавливаю режим без записей…", "Restoring no-lookup restriction…", "正在恢复无记录模式…") }
    static var listeningAgain: String { L.t("Слушаю дальше…", "Listening for follow-up…", "继续聆听…") }
    static var preparing: String { L.t("Готовлю озвучку…", "Preparing speech…", "正在准备语音…") }
    static var speaking: String { L.t("Озвучиваю ответ…", "Reading the answer…", "正在朗读回答…") }
    static var tryAgain: String { L.t("Не расслышала — слушаю дальше…", "Did not catch that — still listening…", "没有听清——继续聆听…") }
    static var notHeard: String {
        L.t(
            "Не удалось разобрать вопрос — нажмите на сферу, чтобы спросить",
            "Could not hear the question — click the orb to try again",
            "未能识别问题——点击光球重试"
        )
    }
    static var paused: String { L.t("Диалог на паузе", "Dialog paused", "对话已暂停") }
    static var farewell: String {
        L.t(
            "До связи — нажмите на сферу, когда понадоблюсь",
            "Talk soon — click the orb whenever you need me",
            "回头见——需要时点击光球"
        )
    }
    static var ready: String { L.t("Готов к следующему вопросу", "Ready for next question", "准备回答下一个问题") }
    static var sendFailed: String {
        L.t(
            "Не удалось отправить команду голосовому процессу",
            "Failed to send command to voice process",
            "无法向语音进程发送命令"
        )
    }
    static func exitError(_ code: Int32) -> String {
        L.t(
            "Голосовой процесс завершился с ошибкой (код \(code))",
            "Voice process exited unexpectedly (code \(code))",
            "语音进程意外退出（代码 \(code)）"
        )
    }
    static var workerStopped: String { L.t("Голосовой процесс остановился", "Voice process stopped unexpectedly", "语音进程意外停止") }
    static var startTimeout: String {
        L.t(
            "Голосовой процесс не ответил вовремя",
            "Voice process did not become ready in time",
            "语音进程未按时就绪"
        )
    }
    static var replyTimeout: String {
        L.t(
            "Превышено время ожидания ответа голосового режима",
            "Voice mode response timed out",
            "语音模式回复超时"
        )
    }
    static var meetingPaused: String {
        L.t(
            "Голосовой режим остановлен: идёт запись встречи",
            "Voice mode stopped: a meeting is being recorded",
            "语音模式已停止：正在录制会议"
        )
    }
}

#endif
