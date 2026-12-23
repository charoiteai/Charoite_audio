import AVFoundation
import Foundation

#if os(macOS)

/// Isolated local Voice Mode controller for `LocalChatView`.
///
/// Guarantees:
/// - Never starts automatically; launches `src/voice.py --mode ndjson --force` only on explicit user action.
/// - Waits for `ready` with explicit boolean `meeting_active == false` before opening microphone with AEC.
/// - Closes microphone BEFORE sending `cmd=audio` (and enforces a 30s wall-clock cap even without audio frames).
/// - Resets the entire old transport on cancel so no late `turn_done` can reach a subsequent turn.
/// - Keeps only an ephemeral `currentTurn` (never saved to `LocalChatService` history, never logged).
/// - Immediately stops microphone, process, and speech output before `SuflerService.start`, on
///   `meeting_paused`, view disappear, and app termination.
@MainActor
final class VoiceModeService: ObservableObject {
    static let shared = VoiceModeService()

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

    @Published private(set) var phase: Phase = .idle
    @Published private(set) var currentTurn: VoiceTurnEntry?
    @Published private(set) var statusText: String = ""

    private let makeTransport: @MainActor () -> VoiceProcessTransporting
    private let makeCapture: @MainActor () -> VoiceAudioCapturing
    private let requestMicPermission: @MainActor (@escaping @MainActor (Bool) -> Void) -> Void
    private let isMeetingActive: @MainActor () -> Bool
    private let readyTimeout: TimeInterval
    private let turnTimeout: TimeInterval
    private let maxRecordingDuration: TimeInterval

    private var transport: VoiceProcessTransporting?
    private var capture: VoiceAudioCapturing?
    private var parser = VoiceNDJSONParser()
    private var sessionGeneration: UInt64 = 0
    private var operationToken: UInt64 = 0
    private var phaseTimeout: Task<Void, Never>?

    init(
        makeTransport: @escaping @MainActor () -> VoiceProcessTransporting = { PythonVoiceTransport() },
        makeCapture: @escaping @MainActor () -> VoiceAudioCapturing = { AVEngineVoiceAudioCapture() },
        requestMicPermission: @escaping @MainActor (@escaping @MainActor (Bool) -> Void) -> Void = VoiceModeService.defaultMicPermission,
        isMeetingActive: @escaping @MainActor () -> Bool = { SuflerService.shared.hasActiveLifecycle },
        readyTimeout: TimeInterval = 12.0,
        turnTimeout: TimeInterval = 100.0,
        maxRecordingDuration: TimeInterval = VoicePCMBuffer.maxDurationSeconds
    ) {
        self.makeTransport = makeTransport
        self.makeCapture = makeCapture
        self.requestMicPermission = requestMicPermission
        self.isMeetingActive = isMeetingActive
        self.readyTimeout = readyTimeout
        self.turnTimeout = turnTimeout
        self.maxRecordingDuration = maxRecordingDuration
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

    /// Explicit primary button action:
    /// - idle/error/paused -> launch voice.py, wait for ready, then start AEC mic
    /// - ready -> request mic permission and start AEC mic
    /// - recording -> stop mic FIRST and send `cmd=audio`
    func toggleRecordOrSend() {
        switch phase {
        case .idle, .error, .pausedForMeeting:
            beginSessionAndRecord()
        case .ready:
            guard !isMeetingActive() else {
                stopImmediately(reason: .meetingStarted)
                return
            }
            beginPermissionAndCapture(generation: sessionGeneration)
        case .recording:
            finishRecordingAndSend(generation: sessionGeneration)
        case .startingProcess, .requestingPermission, .processing:
            break
        }
    }

    /// Cancels the in-flight operation.
    /// During `.processing` / `.startingProcess` / `.requestingPermission`, resets the entire old transport
    /// so no late `turn_done` from a cancelled request can ever arrive in a subsequent turn.
    func cancelCurrent() {
        switch phase {
        case .startingProcess, .requestingPermission:
            stopImmediately(reason: .userClosed)
        case .recording:
            operationToken &+= 1
            cancelTimeout()
            stopAndDiscardCapture()
            if transport != nil {
                phase = .ready
                statusText = L.t("Запись отменена", "Recording cancelled", "录音已取消")
            } else {
                phase = .idle
                statusText = ""
            }
        case .processing:
            // Discard the whole transport so no stale turn_done can arrive.
            teardownSession(graceful: false)
            currentTurn = VoiceTurnEntry(interrupted: true)
            phase = .idle
            statusText = L.t("Ответ отменён", "Response cancelled", "回复已取消")
        case .idle, .ready, .pausedForMeeting, .error:
            break
        }
    }

    /// Cleanly closes the voice session (sends `cmd=stop`, closes stdin off-main, drops ephemeral UI).
    func closeSession() {
        teardownSession(graceful: true)
        currentTurn = nil
        phase = .idle
        statusText = ""
    }

    /// Immediate preemption: stops microphone and requests child termination synchronously without blocking main.
    /// Must be called BEFORE `SuflerService.start`, on `meeting_paused`, view disappear, and quit.
    func stopImmediately(reason: StopReason) {
        let wasActive = phase.isActiveSession || transport != nil || capture != nil
        teardownSession(graceful: false)

        switch reason {
        case .meetingStarted:
            guard wasActive else { return }
            markPausedForMeeting()
        case .meetingPausedEvent:
            markPausedForMeeting()
        case .userClosed, .viewDisappeared, .appClosing:
            if case .appClosing = reason { VoiceOutputBarrier.shared.interruptAll() }
            currentTurn = nil
            phase = .idle
            statusText = ""
        }
    }

    // MARK: - Internal state transitions

    private func beginSessionAndRecord() {
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingPausedEvent)
            return
        }
        teardownSession(graceful: false)
        let gen = sessionGeneration

        let newTransport = makeTransport()
        transport = newTransport
        phase = .startingProcess
        statusText = L.t("Запускаю голосовой режим…", "Starting voice mode…", "正在启动语音模式…")

        do {
            try newTransport.start(
                onOutput: { [weak self] data in
                    self?.handleOutput(data, generation: gen)
                },
                onClosed: { [weak self] exitCode in
                    self?.handleProcessClosed(exitCode: exitCode, generation: gen)
                },
                onSendFailed: { [weak self] in
                    self?.handleSendFailure(generation: gen)
                }
            )
        } catch {
            guard gen == sessionGeneration else { return }
            transport = nil
            failSession(L.t(
                "Не удалось запустить голосовой процесс",
                "Failed to launch voice process",
                "无法启动语音进程"
            ))
            return
        }

        armTimeout(readyTimeout, for: .startingProcess)
    }

    private func beginPermissionAndCapture(generation gen: UInt64) {
        guard gen == sessionGeneration, transport != nil else { return }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        operationToken &+= 1
        let op = operationToken
        phase = .requestingPermission
        statusText = L.t("Проверяю доступ к микрофону…", "Checking microphone access…", "正在检查麦克风权限…")

        requestMicPermission { [weak self] granted in
            guard let self else { return }
            guard gen == self.sessionGeneration,
                  op == self.operationToken,
                  self.phase == .requestingPermission,
                  self.transport != nil else {
                return
            }
            guard !self.isMeetingActive() else {
                self.stopImmediately(reason: .meetingStarted)
                return
            }
            guard granted else {
                self.failAndTerminate(L.t(
                    "Нет доступа к микрофону — откройте Системные настройки › Конфиденциальность › Микрофон",
                    "No microphone access — open System Settings › Privacy & Security › Microphone",
                    "无麦克风权限——请打开系统设置 › 隐私与安全性 › 麦克风"
                ))
                return
            }
            self.startAudioCapture(generation: gen, operation: op)
        }
    }

    private func startAudioCapture(generation gen: UInt64, operation op: UInt64) {
        guard gen == sessionGeneration, op == operationToken, transport != nil else { return }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        let cap = makeCapture()
        capture = cap
        do {
            try cap.start { [weak self] in
                guard let self else { return }
                guard gen == self.sessionGeneration,
                      op == self.operationToken,
                      self.phase == .recording else {
                    return
                }
                self.finishRecordingAndSend(generation: gen)
            }
        } catch {
            let msg = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            failAndTerminate(msg)
            return
        }

        phase = .recording
        statusText = L.t(
            "Слушаю (до 30 с) — нажмите «Отправить» или «Отмена»",
            "Listening (up to 30s) — press Send or Cancel",
            "正在聆听（最多 30 秒）——点击发送或取消"
        )
        armTimeout(maxRecordingDuration, for: .recording)
    }

    private func finishRecordingAndSend(generation gen: UInt64) {
        guard gen == sessionGeneration, phase == .recording else { return }
        operationToken &+= 1
        cancelTimeout()

        // Strictly close microphone capture BEFORE encoding or sending audio.
        let pcm = stopAndTakeCapture()

        guard gen == sessionGeneration, !isMeetingActive(), let activeTransport = transport else {
            if isMeetingActive() {
                stopImmediately(reason: .meetingStarted)
            }
            return
        }
        guard !pcm.isEmpty else {
            phase = .ready
            statusText = L.t(
                "Пустая запись — попробуйте сказать ещё раз",
                "Empty recording — please try speaking again",
                "录音为空——请再试一次"
            )
            return
        }
        guard let line = try? VoiceCommand.audio(pcmS16LE: pcm).encodedLine(),
              activeTransport.send(line) else {
            failAndTerminate(L.t(
                "Не удалось отправить аудио голосовому процессу",
                "Failed to send audio to voice process",
                "无法向语音进程发送音频"
            ))
            return
        }

        currentTurn = nil
        phase = .processing
        statusText = L.t("Готовлю ответ…", "Preparing response…", "正在准备回复…")
        armTimeout(turnTimeout, for: .processing)
    }

    private func handleOutput(_ data: Data, generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        for event in parser.append(data) {
            handleEvent(event, generation: gen)
            guard gen == sessionGeneration else { return }
        }
    }

    private func handleEvent(_ event: VoiceEvent, generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        switch event {
        case .ready(let state, let meetingActive):
            if meetingActive || state == "paused_meeting" || isMeetingActive() {
                stopImmediately(reason: .meetingPausedEvent)
                return
            }
            if phase == .startingProcess {
                cancelTimeout()
                phase = .ready
                beginPermissionAndCapture(generation: gen)
            }

        case .meetingPaused:
            stopImmediately(reason: .meetingPausedEvent)

        case .answerReady(let entry):
            guard phase == .processing, currentTurn == nil, !entry.answerText.isEmpty else { return }
            currentTurn = entry
            statusText = L.t("Озвучиваю ответ…", "Reading the answer…", "正在朗读回答…")
            armTimeout(180, for: .processing)

        case .turnDone(let entry):
            guard phase == .processing else { return }
            cancelTimeout()
            currentTurn = entry
            if entry.pausedForMeeting {
                stopImmediately(reason: .meetingPausedEvent)
                return
            }
            phase = .ready
            if !entry.error.isEmpty {
                statusText = entry.error
            } else if entry.interrupted {
                statusText = L.t("Ответ прерван", "Response interrupted", "回复已中断")
            } else {
                statusText = L.t("Готов к следующему вопросу", "Ready for next question", "准备回答下一个问题")
            }

        case .error(let message):
            // A corrupted line loses turn boundaries. Never associate a late
            // reply with the next recording, even for recoverable STT errors.
            failAndTerminate(message)

        case .ignored:
            break
        }
    }

    private func handleSendFailure(generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        failAndTerminate(L.t(
            "Не удалось отправить команду голосовому процессу",
            "Failed to send command to voice process",
            "无法向语音进程发送命令"
        ))
    }

    private func handleProcessClosed(exitCode: Int32?, generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        for event in parser.flush() {
            handleEvent(event, generation: gen)
            guard gen == sessionGeneration else { return }
        }
        cancelTimeout()
        stopAndDiscardCapture()
        transport = nil
        parser.reset()

        guard phase != .idle && phase != .pausedForMeeting else { return }
        let msg: String
        if let code = exitCode, code != 0 {
            msg = L.t(
                "Голосовой процесс завершился с ошибкой (код \(code))",
                "Voice process exited unexpectedly (code \(code))",
                "语音进程意外退出（代码 \(code)）"
            )
        } else {
            msg = L.t(
                "Голосовой процесс остановился",
                "Voice process stopped unexpectedly",
                "语音进程意外停止"
            )
        }
        failSession(msg)
    }

    /// Starting, recording and processing never overlap. Only the active phase owns a deadline.
    private func armTimeout(_ timeout: TimeInterval, for expected: Phase) {
        guard phase == expected else { return }
        cancelTimeout()
        let gen = sessionGeneration
        let op = operationToken
        phaseTimeout = Task { [weak self] in
            try? await Task.sleep(for: .seconds(timeout))
            guard !Task.isCancelled, let self,
                  self.phase == expected, gen == self.sessionGeneration, op == self.operationToken else { return }
            switch expected {
            case .startingProcess:
                self.failAndTerminate(L.t(
                    "Голосовой процесс не ответил вовремя",
                    "Voice process did not become ready in time",
                    "语音进程未按时就绪"
                ))
            case .recording:
                self.finishRecordingAndSend(generation: gen)
            case .processing:
                self.failAndTerminate(L.t(
                    "Превышено время ожидания ответа голосового режима",
                    "Voice mode response timed out",
                    "语音模式回复超时"
                ))
            default: break
            }
        }
    }

    private func cancelTimeout() {
        phaseTimeout?.cancel()
        phaseTimeout = nil
    }

    private func teardownSession(graceful: Bool) {
        sessionGeneration &+= 1
        operationToken &+= 1
        cancelTimeout()
        stopAndDiscardCapture()
        let active = transport
        transport = nil
        parser.reset()
        if graceful {
            active?.stopGracefully()
        } else {
            active?.terminateImmediately()
        }
    }

    private func markPausedForMeeting() {
        currentTurn = nil
        phase = .pausedForMeeting
        statusText = L.t(
            "Голосовой режим остановлен: идёт запись встречи",
            "Voice mode stopped: a meeting is being recorded",
            "语音模式已停止：正在录制会议"
        )
    }

    private func failAndTerminate(_ message: String) {
        teardownSession(graceful: false)
        failSession(message)
    }

    private func failSession(_ message: String) {
        phase = .error(message)
        statusText = message
    }

    private func stopAndTakeCapture() -> Data {
        let cap = capture
        capture = nil
        return cap?.stopAndTakePCM() ?? Data()
    }

    private func stopAndDiscardCapture() {
        let cap = capture
        capture = nil
        cap?.stopAndDiscard()
    }
}

#endif
