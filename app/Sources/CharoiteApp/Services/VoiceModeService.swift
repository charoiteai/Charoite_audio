import AVFoundation
import Foundation

#if os(macOS)

/// Isolated local Voice Mode controller shared by `WorkspaceView`, `TodayWorkspaceView`, and `LocalChatView`.
///
/// Guarantees:
/// - Never starts automatically; launches `src/voice.py --mode ndjson --force` only on explicit user action.
/// - Waits for `ready` with explicit boolean `meeting_active == false` before opening the microphone.
/// - Closes microphone BEFORE sending `cmd=audio` (and enforces a 30s wall-clock cap even without audio frames).
/// - Resets the entire old transport on cancel/interrupt so no late `turn_done` can reach a subsequent turn.
/// - Keeps only an ephemeral `currentTurn` (never saved to `LocalChatService` history, never logged).
/// - Cooperates exclusively with `DictationService` (including during the post-speech re-listen delay).
/// - Immediately stops microphone, process, and speech output before `SuflerService.start`, on
///   `meeting_paused`, when the last host window disappears, and on app termination.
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
    @Published private(set) var speechDetected: Bool = false
    @Published private(set) var isSpeakingOutput: Bool = false
    @Published private(set) var aecEnabled: Bool = true
    @Published private(set) var autoListenPending: Bool = false

    /// Non-`@Published` high-frequency level meter sampled by `VoiceOrbView`'s `Canvas`.
    let levelMeter = VoiceAudioLevelMeter()

    /// Whether the global voice dialog dock should be displayed.
    var isDockVisible: Bool {
        phase != .idle || currentTurn != nil
    }

    /// True whenever Voice Mode owns or is about to re-open the microphone (blocks global dictation).
    var blocksDictation: Bool {
        phase.canCancel || autoListenTask != nil
    }

    private let makeTransport: @MainActor () -> VoiceProcessTransporting
    private let makeCapture: @MainActor () -> VoiceAudioCapturing
    private let requestMicPermission: @MainActor (@escaping @MainActor (Bool) -> Void) -> Void
    private let isMeetingActive: @MainActor () -> Bool
    private let isDictationActive: @MainActor () -> Bool
    private let readyTimeout: TimeInterval
    private let turnTimeout: TimeInterval
    private let maxRecordingDuration: TimeInterval
    private let continuousMode: Bool
    private let postSpeechDelayWithAEC: TimeInterval
    private let postSpeechDelayNoAEC: TimeInterval
    private let speechHoldOffDelay: TimeInterval
    private let maxConsecutiveEmptyTurns: Int

    private var transport: VoiceProcessTransporting?
    private var capture: VoiceAudioCapturing?
    private var parser = VoiceNDJSONParser()
    private var sessionGeneration: UInt64 = 0
    private var operationToken: UInt64 = 0
    private var phaseTimeout: Task<Void, Never>?
    private var autoListenTask: Task<Void, Never>?
    private var speechHoldOffTask: Task<Void, Never>?
    private var consecutiveEmptyTurns = 0
    private var turnBeforeCurrentRequest: VoiceTurnEntry?
    private var activeHosts: Set<UUID> = []
    private var everRegisteredHost = false

    init(
        makeTransport: @escaping @MainActor () -> VoiceProcessTransporting = { PythonVoiceTransport() },
        makeCapture: @escaping @MainActor () -> VoiceAudioCapturing = { AVEngineVoiceAudioCapture() },
        requestMicPermission: @escaping @MainActor (@escaping @MainActor (Bool) -> Void) -> Void = VoiceModeService.defaultMicPermission,
        isMeetingActive: @escaping @MainActor () -> Bool = { SuflerService.shared.hasActiveLifecycle },
        isDictationActive: @escaping @MainActor () -> Bool = { DictationService.shared.isRecording },
        readyTimeout: TimeInterval = 12.0,
        turnTimeout: TimeInterval = 100.0,
        maxRecordingDuration: TimeInterval = VoicePCMBuffer.maxDurationSeconds,
        continuousMode: Bool = true,
        postSpeechDelayWithAEC: TimeInterval = 0.28,
        postSpeechDelayNoAEC: TimeInterval = 0.55,
        speechHoldOffDelay: TimeInterval = 0.22,
        maxConsecutiveEmptyTurns: Int = 3
    ) {
        self.makeTransport = makeTransport
        self.makeCapture = makeCapture
        self.requestMicPermission = requestMicPermission
        self.isMeetingActive = isMeetingActive
        self.isDictationActive = isDictationActive
        self.readyTimeout = readyTimeout
        self.turnTimeout = turnTimeout
        self.maxRecordingDuration = maxRecordingDuration
        self.continuousMode = continuousMode
        self.postSpeechDelayWithAEC = postSpeechDelayWithAEC
        self.postSpeechDelayNoAEC = postSpeechDelayNoAEC
        self.speechHoldOffDelay = speechHoldOffDelay
        self.maxConsecutiveEmptyTurns = max(1, maxConsecutiveEmptyTurns)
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

    // MARK: - Window / host lifecycle

    /// Registers a visible SwiftUI host (`WorkspaceView` or standalone `LocalChatView`).
    /// Switching tabs inside `WorkspaceView` keeps the main host registered so the dialog survives navigation.
    func registerHost(_ id: UUID) {
        everRegisteredHost = true
        activeHosts.insert(id)
    }

    /// Removes a disappearing host. When the last visible host closes, stops the microphone and `voice.py`.
    func unregisterHost(_ id: UUID) {
        let removed = activeHosts.remove(id) != nil
        if removed && activeHosts.isEmpty {
            stopImmediately(reason: .viewDisappeared)
        }
    }

    private var hasHostForAutoListen: Bool {
        !everRegisteredHost || !activeHosts.isEmpty
    }

    // MARK: - Primary user actions

    /// Explicit primary button action:
    /// - idle/error/paused -> launch voice.py, wait for ready, then open mic
    /// - ready -> cancel any pending delay and open mic immediately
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
            guard !isDictationActive() else { return }
            cancelAutoListen()
            beginPermissionAndCapture(generation: sessionGeneration)
        case .recording:
            let startSample = capture?.currentTrimmedStartSample() ?? 0
            finishRecordingAndSend(generation: sessionGeneration, fromSample: startSample)
        case .startingProcess, .requestingPermission, .processing:
            break
        }
    }

    /// Interactive orb tap: starts or resumes listening, sends early while speaking,
    /// or interrupts the assistant mid-answer and immediately listens for the next question.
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

    /// Interrupts the current assistant answer (discarding the old transport to preserve turn safety)
    /// and immediately starts listening for a fresh question.
    func interruptAndListen() {
        guard phase == .processing else {
            toggleRecordOrSend()
            return
        }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        guard !isDictationActive() else { return }
        beginSessionAndRecord()
    }

    /// Pauses live listening while keeping the dialog dock and latest reply visible.
    func pauseListening() {
        cancelAutoListen()
        switch phase {
        case .recording:
            operationToken &+= 1
            cancelTimeout()
            stopAndDiscardCapture()
            speechDetected = false
            levelMeter.updateInputLevel(0)
            if transport != nil {
                phase = .ready
                statusText = L.t(
                    "Диалог на паузе — нажмите на сферу, чтобы продолжить",
                    "Dialog paused — click the orb to continue",
                    "对话已暂停——点击光球继续"
                )
            } else {
                phase = .idle
                statusText = ""
            }
        case .ready:
            statusText = L.t(
                "Диалог на паузе — нажмите на сферу, чтобы продолжить",
                "Dialog paused — click the orb to continue",
                "对话已暂停——点击光球继续"
            )
        default:
            break
        }
    }

    /// Cancels the in-flight operation.
    /// During `.processing` / `.startingProcess` / `.requestingPermission`, resets the entire old transport
    /// so no late `turn_done` from a cancelled request can ever arrive in a subsequent turn.
    func cancelCurrent() {
        cancelAutoListen()
        clearSpeechOutputState()
        switch phase {
        case .startingProcess, .requestingPermission:
            stopImmediately(reason: .userClosed)
        case .recording:
            operationToken &+= 1
            cancelTimeout()
            stopAndDiscardCapture()
            speechDetected = false
            levelMeter.updateInputLevel(0)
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

    /// No speech can outlive Close. An idle worker can finish its in-band stop.
    func closeSession() {
        teardownSession(graceful: phase != .processing)
        consecutiveEmptyTurns = 0
        currentTurn = nil
        phase = .idle
        statusText = ""
    }

    /// Immediate preemption: stops microphone and requests child termination synchronously without blocking main.
    /// Must be called BEFORE `SuflerService.start`, on `meeting_paused`, last host disappear, and quit.
    func stopImmediately(reason: StopReason) {
        let wasActive = phase.isActiveSession || transport != nil || capture != nil || autoListenTask != nil
        teardownSession(graceful: false)
        consecutiveEmptyTurns = 0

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

    /// Detects explicit Russian/English conversational farewell phrases that should pause the continuous loop.
    static func isFarewell(_ text: String) -> Bool {
        let normalized = text
            .lowercased()
            .components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }
            .joined(separator: " ")
        guard !normalized.isEmpty else { return false }
        let phrases: Set<String> = [
            "пока", "до свидания", "до встречи", "спасибо пока", "всё пока", "все пока",
            "заверши диалог", "закончи диалог", "хватит", "достаточно", "отбой",
            "bye", "goodbye", "see you", "end dialog", "stop listening",
        ]
        return phrases.contains(normalized)
    }

    // MARK: - Internal state transitions

    private func beginSessionAndRecord() {
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingPausedEvent)
            return
        }
        guard !isDictationActive() else { return }
        teardownSession(graceful: false)
        consecutiveEmptyTurns = 0
        let gen = sessionGeneration

        let newTransport = makeTransport()
        transport = newTransport
        phase = .startingProcess
        statusText = L.t("Запускаю голосовой диалог…", "Starting voice dialog…", "正在启动语音对话…")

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
        guard !isDictationActive() else { return }
        cancelAutoListen()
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
            guard !self.isDictationActive() else {
                self.phase = .ready
                self.statusText = L.t("Пауза: идёт диктовка", "Paused: dictation active", "已暂停：正在听写")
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
        guard !isDictationActive() else {
            phase = .ready
            return
        }
        speechDetected = false
        levelMeter.updateInputLevel(0)

        let cap = makeCapture()
        capture = cap
        let callbacks = VoiceCaptureCallbacks(
            onLimitReached: { [weak self] in
                guard let self else { return }
                guard gen == self.sessionGeneration,
                      op == self.operationToken,
                      self.phase == .recording else {
                    return
                }
                let startSample = self.capture?.currentTrimmedStartSample() ?? 0
                self.finishRecordingAndSend(generation: gen, fromSample: startSample)
            },
            onAutoCommit: { [weak self] startSample in
                guard let self else { return }
                guard gen == self.sessionGeneration,
                      op == self.operationToken,
                      self.phase == .recording else {
                    return
                }
                self.finishRecordingAndSend(generation: gen, fromSample: startSample)
            },
            onIdleTimeout: { [weak self] in
                guard let self else { return }
                guard gen == self.sessionGeneration,
                      op == self.operationToken,
                      self.phase == .recording else {
                    return
                }
                self.handleIdleListenTimeout(generation: gen)
            },
            onSpeechDetected: { [weak self] active in
                guard let self else { return }
                guard gen == self.sessionGeneration,
                      op == self.operationToken,
                      self.phase == .recording else {
                    return
                }
                self.speechDetected = active
                self.statusText = active
                    ? L.t(
                        "Слышу вас — после паузы отвечу сама",
                        "Hearing you — I will answer after a pause",
                        "正在听您说——停顿后自动回复"
                    )
                    : L.t(
                        "Слушаю — просто говорите",
                        "Listening — just speak",
                        "正在聆听——请直接说话"
                    )
            },
            onLevel: { [weak self] level in
                guard let self else { return }
                guard gen == self.sessionGeneration,
                      op == self.operationToken,
                      self.phase == .recording else {
                    return
                }
                self.levelMeter.updateInputLevel(level)
            }
        )

        do {
            try cap.start(callbacks: callbacks)
        } catch {
            capture = nil
            let msg = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            failAndTerminate(msg)
            return
        }

        aecEnabled = cap.aecEnabled
        phase = .recording
        statusText = L.t(
            "Слушаю — просто говорите",
            "Listening — just speak",
            "正在聆听——请直接说话"
        )
        armTimeout(maxRecordingDuration, for: .recording)
    }

    private func handleIdleListenTimeout(generation gen: UInt64) {
        guard gen == sessionGeneration, phase == .recording else { return }
        operationToken &+= 1
        cancelTimeout()
        stopAndDiscardCapture()
        speechDetected = false
        levelMeter.updateInputLevel(0)
        guard transport != nil else {
            phase = .idle
            statusText = ""
            return
        }
        phase = .ready
        statusText = L.t(
            "Тишина — нажмите на сферу, чтобы продолжить разговор",
            "Quiet — click the orb to continue talking",
            "暂无语音——点击光球继续对话"
        )
    }

    private func finishRecordingAndSend(generation gen: UInt64, fromSample: Int = 0) {
        guard gen == sessionGeneration, phase == .recording else { return }
        operationToken &+= 1
        cancelTimeout()
        cancelAutoListen()
        speechDetected = false
        levelMeter.updateInputLevel(0)

        // Strictly close microphone capture BEFORE encoding or sending audio.
        let pcm = stopAndTakeCapture(fromSample: fromSample)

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

        turnBeforeCurrentRequest = currentTurn
        currentTurn = nil
        clearSpeechOutputState()
        phase = .processing
        statusText = L.t("Думаю…", "Thinking…", "正在思考…")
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

        case .speechState(let speaking):
            guard phase == .processing else { return }
            if speaking {
                speechHoldOffTask?.cancel()
                speechHoldOffTask = nil
                isSpeakingOutput = true
                levelMeter.setSpeakingOutput(true)
                if statusText == L.t("Думаю…", "Thinking…", "正在思考…") {
                    statusText = L.t("Отвечаю…", "Speaking…", "正在回复…")
                }
            } else {
                scheduleSpeechOutputHoldOff(generation: gen)
            }

        case .speechLevel(let level):
            guard phase == .processing else { return }
            speechHoldOffTask?.cancel()
            speechHoldOffTask = nil
            if !isSpeakingOutput {
                isSpeakingOutput = true
                levelMeter.setSpeakingOutput(true)
            }
            levelMeter.updateOutputLevel(level)

        case .answerReady(let entry):
            guard phase == .processing, currentTurn == nil, !entry.answerText.isEmpty else { return }
            turnBeforeCurrentRequest = nil
            currentTurn = entry
            statusText = L.t("Озвучиваю ответ…", "Reading the answer…", "正在朗读回答…")
            armTimeout(180, for: .processing)

        case .turnDone(let entry):
            guard phase == .processing else { return }
            cancelTimeout()
            clearSpeechOutputState()
            if entry.pausedForMeeting {
                stopImmediately(reason: .meetingPausedEvent)
                return
            }

            if entry.errorCode == "empty_utterance" {
                consecutiveEmptyTurns += 1
                if currentTurn == nil {
                    currentTurn = turnBeforeCurrentRequest
                }
                turnBeforeCurrentRequest = nil
                phase = .ready
                if continuousMode && consecutiveEmptyTurns < maxConsecutiveEmptyTurns && !isMeetingActive() && !isDictationActive() && hasHostForAutoListen {
                    statusText = L.t(
                        "Не расслышала — слушаю дальше…",
                        "Did not catch that — still listening…",
                        "没有听清——继续聆听…"
                    )
                    scheduleAutoListen(generation: gen)
                } else {
                    statusText = L.t(
                        "Не удалось разобрать вопрос — нажмите на сферу, чтобы спросить",
                        "Could not hear the question — click the orb to try again",
                        "未能识别问题——点击光球重试"
                    )
                }
                return
            }

            consecutiveEmptyTurns = 0
            turnBeforeCurrentRequest = nil
            currentTurn = entry
            phase = .ready

            if !entry.error.isEmpty {
                statusText = entry.error
            } else if entry.interrupted || entry.intent == "control" {
                statusText = L.t("Диалог на паузе", "Dialog paused", "对话已暂停")
            } else if Self.isFarewell(entry.userText) {
                statusText = L.t(
                    "До связи — нажмите на сферу, когда понадоблюсь",
                    "Talk soon — click the orb whenever you need me",
                    "回头见——需要时点击光球"
                )
            } else if continuousMode && !isMeetingActive() && !isDictationActive() && hasHostForAutoListen {
                statusText = L.t("Слушаю дальше…", "Listening for follow-up…", "继续聆听…")
                scheduleAutoListen(generation: gen)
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

    private func scheduleAutoListen(generation gen: UInt64) {
        cancelAutoListen()
        guard gen == sessionGeneration, phase == .ready, transport != nil else { return }
        let op = operationToken
        let delay = aecEnabled ? postSpeechDelayWithAEC : postSpeechDelayNoAEC
        autoListenPending = true
        autoListenTask = Task { [weak self] in
            if delay > 0 {
                let tol: Duration = delay < 1.0 ? .zero : .milliseconds(50)
                try? await Task.sleep(for: .seconds(delay), tolerance: tol)
            }
            guard !Task.isCancelled, let self else { return }
            self.autoListenTask = nil
            self.autoListenPending = false
            guard gen == self.sessionGeneration,
                  op == self.operationToken,
                  self.phase == .ready,
                  self.transport != nil,
                  self.hasHostForAutoListen else {
                return
            }
            guard !self.isMeetingActive() else {
                self.stopImmediately(reason: .meetingStarted)
                return
            }
            guard !self.isDictationActive() else {
                self.statusText = L.t("Пауза: идёт диктовка", "Paused: dictation active", "已暂停：正在听写")
                return
            }
            self.beginPermissionAndCapture(generation: gen)
        }
    }

    private func cancelAutoListen() {
        autoListenTask?.cancel()
        autoListenTask = nil
        autoListenPending = false
    }

    private func scheduleSpeechOutputHoldOff(generation gen: UInt64) {
        speechHoldOffTask?.cancel()
        let op = operationToken
        let delay = speechHoldOffDelay
        speechHoldOffTask = Task { [weak self] in
            if delay > 0 {
                let tol: Duration = delay < 1.0 ? .zero : .milliseconds(50)
                try? await Task.sleep(for: .seconds(delay), tolerance: tol)
            }
            guard !Task.isCancelled, let self else { return }
            guard gen == self.sessionGeneration, op == self.operationToken, self.phase == .processing else { return }
            self.isSpeakingOutput = false
            self.levelMeter.setSpeakingOutput(false)
            self.speechHoldOffTask = nil
        }
    }

    private func clearSpeechOutputState() {
        speechHoldOffTask?.cancel()
        speechHoldOffTask = nil
        isSpeakingOutput = false
        levelMeter.setSpeakingOutput(false)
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
        cancelAutoListen()
        clearSpeechOutputState()
        stopAndDiscardCapture()
        speechDetected = false
        levelMeter.reset()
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
            let tol: Duration = timeout < 1.0 ? .zero : .milliseconds(100)
            try? await Task.sleep(for: .seconds(timeout), tolerance: tol)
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
                let startSample = self.capture?.currentTrimmedStartSample() ?? 0
                self.finishRecordingAndSend(generation: gen, fromSample: startSample)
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
        turnBeforeCurrentRequest = nil
        cancelTimeout()
        cancelAutoListen()
        clearSpeechOutputState()
        stopAndDiscardCapture()
        speechDetected = false
        levelMeter.reset()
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

    private func stopAndTakeCapture(fromSample: Int = 0) -> Data {
        let cap = capture
        capture = nil
        return cap?.stopAndTakePCM(fromSample: fromSample) ?? Data()
    }

    private func stopAndDiscardCapture() {
        let cap = capture
        capture = nil
        cap?.stopAndDiscard()
    }
}

#endif
