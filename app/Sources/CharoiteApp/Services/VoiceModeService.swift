import AVFoundation
import Foundation

#if os(macOS)

/// Isolated local Voice Mode controller shared by `WorkspaceView`, `TodayWorkspaceView`, and `LocalChatView`.
///
/// Guarantees:
/// - Never starts automatically; launches `src/voice.py --mode ndjson --force` only on explicit user action.
/// - Waits for `ready` with explicit boolean `meeting_active == false` before opening the microphone.
/// - Closes microphone BEFORE sending `cmd=audio` (and enforces a 30s wall-clock cap even without audio frames).
/// - Ignores stale turns while waiting for a matching cancellation acknowledgement.
/// - Reopens capture only after confirmed silence. Drops the transport on a failed acknowledgement.
/// - Keeps only an ephemeral `currentTurn` (never saved to `LocalChatService` history, never logged).
/// - Cooperates exclusively with `DictationService` (including during the post-speech re-listen delay).
/// - Immediately stops microphone, process, and speech output before `SuflerService.start`, on
///   `meeting_paused`, when the last host window disappears, and on app termination.
@MainActor
final class VoiceModeService: ObservableObject {
    static let shared = VoiceModeService.makeShared()

    enum CancelFollowUp {
        case pause
        case listen
    }

    private struct PendingCancel {
        let id: String
        let followUp: CancelFollowUp
        let generation: UInt64
        let keepBargeInCapture: Bool
    }

    @Published private(set) var phase: Phase = .idle
    @Published private(set) var currentTurn: VoiceTurnEntry?
    @Published private(set) var statusText: String = ""
    @Published private(set) var speechDetected: Bool = false
    @Published private(set) var isSpeakingOutput: Bool = false
    @Published private(set) var aecEnabled: Bool = true
    @Published private(set) var autoListenPending: Bool = false
    @Published private(set) var sessionNoLookup: Bool = false

    /// Non-`@Published` high-frequency level meter sampled by `VoiceOrbView`'s `Canvas`.
    let levelMeter = VoiceAudioLevelMeter()

    private let reserveCapture: @MainActor () -> FileHandle?
    let reserveBargeInLease: (@MainActor () -> VoiceOutputBarrier.SharedVoiceLease?)?
    var captureLock: FileHandle?
    var bargeInLease: VoiceOutputBarrier.SharedVoiceLease?
    private let makeTransport: @MainActor () -> VoiceProcessTransporting
    let makeCapture: @MainActor () -> VoiceAudioCapturing
    let makeBargeInCapture: (@MainActor () -> VoiceAudioCapturing)?
    private let requestMicPermission: @MainActor (@escaping @MainActor (Bool) -> Void) -> Void
    let isMeetingActive: @MainActor () -> Bool
    let isDictationActive: @MainActor () -> Bool
    let scheduleTimer: TimerScheduler
    private let readyTimeout: TimeInterval
    private let turnTimeout: TimeInterval
    private let cancelBarrierTimeout: TimeInterval
    private let maxRecordingDuration: TimeInterval
    let continuousMode: Bool
    private let postSpeechDelayWithAEC: TimeInterval
    private let postSpeechDelayNoAEC: TimeInterval
    static let defaultBargeInConfig = VoiceBargeInDetector.Config()
    let speechHoldOffDelay: TimeInterval
    let smartTurnProbeDelay: TimeInterval
    let eotTimeout: TimeInterval
    private let maxConsecutiveEmptyTurns: Int

    var transport: VoiceProcessTransporting?
    var capture: VoiceAudioCapturing?
    var bargeInCapture: VoiceAudioCapturing?
    var bargeInToken: UInt64 = 0
    var bargeInTailCancel: TimerCanceller?
    var bargeInTailUsedForSpeechSegment: Bool = false
    var bargeInDuckActive: Bool = false
    var hasMicPermission: Bool = false
    var smartTurnAvailable: Bool = false
    var pendingEOTProbe: PendingEOTProbe?
    var eotTimeoutCancel: TimerCanceller?
    var parser = VoiceNDJSONParser()
    var sessionGeneration: UInt64 = 0
    var operationToken: UInt64 = 0
    var phaseTimeoutCancel: TimerCanceller?
    var autoListenCancel: TimerCanceller?
    var speechHoldOffCancel: TimerCanceller?
    private var cancelBarrierCancel: TimerCanceller?
    private var pendingCancel: PendingCancel?
    var hasPendingCancel: Bool { pendingCancel != nil }
    func setSpeakingOutput(_ value: Bool) { isSpeakingOutput = value }
    func markAECDisabled() { aecEnabled = false }
    func updateListeningSpeechDetected(_ active: Bool) {
        speechDetected = active
        statusText = active ? VoiceStatus.hearing : VoiceStatus.listening
    }
    var awaitingNoLookupAck = false
    private var consecutiveEmptyTurns = 0
    private var turnBeforeCurrentRequest: VoiceTurnEntry?
    var activeHosts: Set<UUID> = []

    init(
        reserveCapture: @escaping @MainActor () -> FileHandle? = {
            VoiceOutputBarrier.recordingLock(root: AppSettings.charoiteRoot)
        },
        reserveBargeInLease: (@MainActor () -> VoiceOutputBarrier.SharedVoiceLease?)? = nil,
        makeTransport: @escaping @MainActor () -> VoiceProcessTransporting = { PythonVoiceTransport() },
        makeCapture: @escaping @MainActor () -> VoiceAudioCapturing = { AVEngineVoiceAudioCapture() },
        makeBargeInCapture: (@MainActor () -> VoiceAudioCapturing)? = nil,
        requestMicPermission: @escaping @MainActor (@escaping @MainActor (Bool) -> Void) -> Void = VoiceModeService.defaultMicPermission,
        isMeetingActive: @escaping @MainActor () -> Bool = { SuflerService.shared.hasActiveLifecycle },
        isDictationActive: @escaping @MainActor () -> Bool = { DictationService.shared.isRecording },
        scheduleTimer: @escaping TimerScheduler = VoiceModeService.defaultScheduleTimer,
        readyTimeout: TimeInterval = 12.0,
        turnTimeout: TimeInterval = 100.0,
        cancelTimeout: TimeInterval = 2.5,
        maxRecordingDuration: TimeInterval = VoicePCMBuffer.maxDurationSeconds,
        continuousMode: Bool = true,
        postSpeechDelayWithAEC: TimeInterval = 0.28,
        postSpeechDelayNoAEC: TimeInterval = 0.55,
        speechHoldOffDelay: TimeInterval = 0.22,
        smartTurnProbeDelay: TimeInterval = 0.42,
        eotTimeout: TimeInterval = 0.35,
        maxConsecutiveEmptyTurns: Int = 3
    ) {
        self.reserveCapture = reserveCapture
        self.reserveBargeInLease = reserveBargeInLease
        self.makeTransport = makeTransport
        self.makeCapture = makeCapture
        self.makeBargeInCapture = makeBargeInCapture
        self.requestMicPermission = requestMicPermission
        self.isMeetingActive = isMeetingActive
        self.isDictationActive = isDictationActive
        self.scheduleTimer = scheduleTimer
        self.readyTimeout = readyTimeout
        self.turnTimeout = turnTimeout
        self.cancelBarrierTimeout = cancelTimeout
        self.maxRecordingDuration = maxRecordingDuration
        self.continuousMode = continuousMode
        self.postSpeechDelayWithAEC = postSpeechDelayWithAEC
        self.postSpeechDelayNoAEC = postSpeechDelayNoAEC
        self.speechHoldOffDelay = speechHoldOffDelay
        self.smartTurnProbeDelay = smartTurnProbeDelay
        self.eotTimeout = eotTimeout
        self.maxConsecutiveEmptyTurns = max(1, maxConsecutiveEmptyTurns)
    }
}

extension VoiceModeService {
    /// Pauses live listening while keeping the dialog dock and latest reply visible.
    func pauseListening() {
        cancelAutoListen()
        switch phase {
        case .recording:
            operationToken &+= 1
            cancelTimeout()
            clearPendingEOTProbe()
            stopAndDiscardCapture()
            speechDetected = false
            levelMeter.updateInputLevel(0)
            if transport != nil {
                phase = .ready
                statusText = VoiceStatus.resumeHint
            } else {
                phase = .idle
                statusText = ""
            }
        case .ready:
            stopAndDiscardBargeInMonitor()
            statusText = VoiceStatus.resumeHint
        default:
            break
        }
    }

    /// Cancels the in-flight operation.
    /// During `.processing`, sends an in-process `cmd=cancel` barrier to preserve history and session
    /// no-lookup; a second cancel while awaiting confirmation tears down immediately.
    func cancelCurrent() {
        cancelAutoListen()
        clearPendingEOTProbe()
        bargeInTailUsedForSpeechSegment = false
        clearSpeechOutputState()
        switch phase {
        case .startingProcess, .requestingPermission:
            teardownSession(graceful: false)
            consecutiveEmptyTurns = 0
            currentTurn = nil
            phase = .idle
            statusText = ""
        case .recording:
            operationToken &+= 1
            cancelTimeout()
            clearPendingEOTProbe()
            stopAndDiscardCapture()
            speechDetected = false
            levelMeter.updateInputLevel(0)
            if transport != nil {
                phase = .ready
                statusText = VoiceStatus.recordingCancelled
            } else {
                phase = .idle
                statusText = ""
            }
        case .processing:
            if pendingCancel != nil {
                // Second cancel while barrier is waiting: terminate immediately without dropping sessionNoLookup.
                teardownSession(graceful: false)
                currentTurn = VoiceTurnEntry(interrupted: true)
                phase = .idle
                statusText = VoiceStatus.replyCancelled
            } else {
                requestInProcessCancel(followUp: .pause)
            }
        case .idle, .ready, .pausedForMeeting, .error:
            break
        }
    }

    /// No speech can outlive Close. An idle worker can finish its in-band stop.
    func closeSession() {
        teardownSession(graceful: phase != .processing)
        sessionNoLookup = false
        consecutiveEmptyTurns = 0
        currentTurn = nil
        phase = .idle
        statusText = ""
    }

    /// Immediate preemption: stops microphone and requests child termination synchronously without blocking main.
    /// Must be called BEFORE `SuflerService.start`, on `meeting_paused`, last host disappear, and quit.
    func stopImmediately(reason: StopReason) {
        let wasActive = phase.isActiveSession || transport != nil || capture != nil || bargeInCapture != nil || autoListenCancel != nil
        teardownSession(graceful: false)
        consecutiveEmptyTurns = 0

        switch reason {
        case .meetingStarted:
            guard wasActive else { return }
            markPausedForMeeting()
        case .meetingPausedEvent:
            markPausedForMeeting()
        case .userClosed, .viewDisappeared, .appClosing:
            // Hiding or minimizing the last window is not an explicit end of the conversation.
            if case .userClosed = reason { sessionNoLookup = false }
            if case .appClosing = reason { sessionNoLookup = false }
            if case .appClosing = reason { VoiceOutputBarrier.shared.interruptAll() }
            currentTurn = nil
            phase = .idle
            statusText = ""
        }
    }
}

extension VoiceModeService {
    // MARK: - Internal state transitions

    func beginSessionAndRecord() {
        guard hasVisibleHost else { return }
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
        statusText = VoiceStatus.starting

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
            failSession(VoiceStatus.startFailed)
            return
        }

        armTimeout(readyTimeout, for: .startingProcess)
    }

    func beginPermissionAndCapture(
        generation gen: UInt64,
        promoteBargeIn: Bool = false,
        confirmedBargeInSpeech: Bool = true
    ) {
        guard gen == sessionGeneration, transport != nil else { return }
        guard hasVisibleHost else {
            stopImmediately(reason: .viewDisappeared)
            return
        }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        guard !isDictationActive() else {
            if promoteBargeIn { stopAndDiscardBargeInMonitor() }
            return
        }
        cancelAutoListen()
        operationToken &+= 1
        let op = operationToken
        phase = .requestingPermission
        statusText = VoiceStatus.checkingPermission

        requestMicPermission { [weak self] granted in
            guard let self else { return }
            // A late permission callback for a stale generation/operation must never touch a newer monitor.
            guard gen == self.sessionGeneration,
                  op == self.operationToken,
                  self.phase == .requestingPermission,
                  self.transport != nil else {
                return
            }
            guard self.hasVisibleHost else {
                self.stopImmediately(reason: .viewDisappeared)
                return
            }
            guard !self.isMeetingActive() else {
                self.stopImmediately(reason: .meetingStarted)
                return
            }
            guard !self.isDictationActive() else {
                self.stopAndDiscardBargeInMonitor()
                self.phase = .ready
                self.statusText = VoiceStatus.dictationPaused
                return
            }
            guard granted else {
                self.hasMicPermission = false
                self.failAndTerminate(VoiceStatus.permissionDenied)
                return
            }
            self.hasMicPermission = true
            self.startAudioCapture(
                generation: gen,
                operation: op,
                promoteBargeIn: promoteBargeIn,
                confirmedBargeInSpeech: confirmedBargeInSpeech
            )
        }
    }

    func startAudioCapture(
        generation gen: UInt64,
        operation op: UInt64,
        promoteBargeIn: Bool = false,
        confirmedBargeInSpeech: Bool = true
    ) {
        guard gen == sessionGeneration, op == operationToken, transport != nil else { return }
        guard hasVisibleHost else {
            stopImmediately(reason: .viewDisappeared)
            return
        }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        guard !isDictationActive() else {
            stopAndDiscardBargeInMonitor()
            phase = .ready
            statusText = VoiceStatus.dictationPaused
            return
        }
        speechDetected = false
        levelMeter.updateInputLevel(0)

        if promoteBargeIn {
            // Voice barge-in promotion must always pass through the transition-locked SharedVoiceLease
            // with zero unprotected fallback and fail closed on any error.
            guard let lease = bargeInLease,
                  let activeBargeIn = bargeInCapture,
                  activeBargeIn.isCapturing,
                  activeBargeIn.aecEnabled else {
                stopAndDiscardBargeInMonitor()
                failAndTerminate(VoiceStatus.stopUnconfirmed)
                return
            }
            bargeInLease = nil
            var promotedCapture: VoiceAudioCapturing?
            var promotedConfirmedInterrupt = false
            let exclusiveLock = lease.promoteToRecording(
                commit: { [weak self] _ in
                    guard let self,
                          gen == self.sessionGeneration,
                          op == self.operationToken,
                          self.transport != nil,
                          self.hasVisibleHost,
                          !self.isMeetingActive(),
                          !self.isDictationActive(),
                          self.bargeInCapture === activeBargeIn,
                          activeBargeIn.isCapturing,
                          activeBargeIn.aecEnabled else {
                        return false
                    }
                    promotedConfirmedInterrupt = activeBargeIn.hasConfirmedBargeInInterrupt
                    let callbacks = self.makeRecordingCallbacks(generation: gen, operation: op)
                    guard activeBargeIn.promoteToRecording(callbacks: callbacks) else {
                        return false
                    }
                    promotedCapture = activeBargeIn
                    return true
                },
                onFailure: { [weak self] in
                    // Tear down running capture completely BEFORE releasing locks.
                    self?.stopAndDiscardBargeInMonitor()
                }
            )
            guard let lock = exclusiveLock, let promoted = promotedCapture else {
                stopAndDiscardBargeInMonitor()
                if isMeetingActive() {
                    stopImmediately(reason: .meetingStarted)
                } else if !hasVisibleHost {
                    stopImmediately(reason: .viewDisappeared)
                } else if isDictationActive() {
                    phase = .ready
                    statusText = VoiceStatus.dictationPaused
                } else {
                    failAndTerminate(VoiceStatus.stopUnconfirmed)
                }
                return
            }
            let confirmedSpeech = confirmedBargeInSpeech || promotedConfirmedInterrupt
            captureLock = lock
            bargeInToken &+= 1
            bargeInCapture = nil
            capture = promoted
            aecEnabled = promoted.aecEnabled
            speechDetected = confirmedSpeech
            phase = .recording
            statusText = confirmedSpeech ? VoiceStatus.hearing : VoiceStatus.listening
            armTimeout(maxRecordingDuration, for: .recording)
            return
        }

        // Release any shared barge-in monitor lock before acquiring the exclusive capture lock.
        stopAndDiscardBargeInMonitor()
        // A detached player can outlive the worker's acknowledgement.
        guard let lock = reserveCapture() else {
            failAndTerminate(VoiceStatus.stopUnconfirmed)
            return
        }
        captureLock = lock
        let cap = makeCapture()
        capture = cap
        let callbacks = makeRecordingCallbacks(generation: gen, operation: op)

        do {
            try cap.start(callbacks: callbacks)
        } catch {
            stopAndDiscardCapture()
            let msg = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            failAndTerminate(msg)
            return
        }

        aecEnabled = cap.aecEnabled
        speechDetected = false
        phase = .recording
        statusText = VoiceStatus.listening
        armTimeout(maxRecordingDuration, for: .recording)
    }
}

extension VoiceModeService {
    func handleIdleListenTimeout(generation gen: UInt64) {
        guard gen == sessionGeneration, phase == .recording else { return }
        operationToken &+= 1
        cancelTimeout()
        clearPendingEOTProbe()
        stopAndDiscardCapture()
        speechDetected = false
        levelMeter.updateInputLevel(0)
        guard transport != nil else {
            phase = .idle
            statusText = ""
            return
        }
        phase = .ready
        statusText = VoiceStatus.silence
    }

    func finishRecordingAndSend(generation gen: UInt64, fromSample: Int = 0) {
        guard gen == sessionGeneration, phase == .recording else { return }
        operationToken &+= 1
        cancelTimeout()
        cancelAutoListen()
        clearPendingEOTProbe()
        speechDetected = false
        levelMeter.updateInputLevel(0)

        // Strictly close microphone capture BEFORE encoding or sending audio.
        let pcm = stopAndTakeCapture(fromSample: fromSample)
        sendCapturedPCM(pcm, generation: gen)
    }

    func finishRecordingIfSpeechRevisionMatches(generation gen: UInt64, expectedRevision: Int) {
        guard gen == sessionGeneration, phase == .recording else { return }
        guard let activeCapture = capture,
              let pcm = activeCapture.stopAndTakePCMIfSpeechRevisionMatches(expectedRevision) else {
            return
        }
        capture = nil
        captureLock = nil
        operationToken &+= 1
        cancelTimeout()
        cancelAutoListen()
        clearPendingEOTProbe()
        speechDetected = false
        levelMeter.updateInputLevel(0)
        sendCapturedPCM(pcm, generation: gen)
    }

    private func sendCapturedPCM(_ pcm: Data, generation gen: UInt64) {
        guard gen == sessionGeneration, !isMeetingActive(), let activeTransport = transport else {
            if isMeetingActive() { stopImmediately(reason: .meetingStarted) }
            return
        }
        guard !pcm.isEmpty else {
            phase = .ready
            statusText = VoiceStatus.emptyRecording
            return
        }
        guard let line = try? VoiceCommand.audio(pcmS16LE: pcm).encodedLine(),
              activeTransport.send(line) else {
            failAndTerminate(VoiceStatus.audioSendFailed)
            return
        }
        turnBeforeCurrentRequest = currentTurn
        currentTurn = nil
        bargeInTailUsedForSpeechSegment = false
        clearSpeechOutputState()
        phase = .processing
        statusText = VoiceStatus.thinking
        armTimeout(turnTimeout, for: .processing)
    }
}

extension VoiceModeService {
    func handleRecordingWallClockLimit(generation gen: UInt64) {
        guard gen == sessionGeneration, phase == .recording else { return }
        operationToken &+= 1
        cancelTimeout()
        cancelAutoListen()
        clearPendingEOTProbe()
        stopAndDiscardCapture()
        speechDetected = false
        levelMeter.updateInputLevel(0)
        guard transport != nil else {
            phase = .idle
            statusText = ""
            return
        }
        phase = .ready
        statusText = VoiceStatus.captureLimit
    }
}

extension VoiceModeService {
    func requestInProcessCancel(followUp: CancelFollowUp, keepBargeInCapture: Bool = false) {
        guard phase == .processing else { return }
        if let existing = pendingCancel, existing.generation == sessionGeneration {
            if followUp == .listen && existing.followUp != .listen {
                pendingCancel = PendingCancel(id: existing.id, followUp: .listen, generation: existing.generation, keepBargeInCapture: existing.keepBargeInCapture || keepBargeInCapture)
            }
            return
        }
        guard let activeTransport = transport else {
            failAndTerminate(VoiceStatus.stopUnconfirmed)
            return
        }
        operationToken &+= 1
        cancelTimeout()
        cancelAutoListen()
        let keepMonitor = followUp == .listen && keepBargeInCapture && aecEnabled && bargeInCapture != nil
        if keepMonitor {
            clearSpeechPlaybackIndicatorsOnly()
        } else {
            clearSpeechOutputState()
        }
        turnBeforeCurrentRequest = nil

        let cancelId = UUID().uuidString
        guard let line = try? VoiceCommand.cancelBarrier(id: cancelId).encodedLine(),
              activeTransport.send(line) else {
            handleUnconfirmedCancel(followUp: followUp)
            return
        }

        let gen = sessionGeneration
        pendingCancel = PendingCancel(id: cancelId, followUp: followUp, generation: gen, keepBargeInCapture: keepMonitor)
        statusText = VoiceStatus.stopping
        cancelBarrierCancel?()
        cancelBarrierCancel = scheduleTimer(cancelBarrierTimeout) { [weak self] in
            guard let self,
                  let pending = self.pendingCancel,
                  pending.generation == gen,
                  pending.id == cancelId else {
                return
            }
            self.cancelBarrierCancel = nil
            self.pendingCancel = nil
            self.handleUnconfirmedCancel(followUp: pending.followUp)
        }
    }
}

private extension VoiceModeService {
    private func handleUnconfirmedCancel(followUp: CancelFollowUp) {
        // Never open the microphone without confirmed stop of previous audio.
        // Preserve sessionNoLookup across teardown so restart restores it.
        teardownSession(graceful: false)
        switch followUp {
        case .listen:
            failSession(VoiceStatus.stopUnconfirmed)
        case .pause:
            currentTurn = VoiceTurnEntry(interrupted: true)
            phase = .idle
            statusText = VoiceStatus.replyCancelled
        }
    }
}

// MARK: - Voice worker events

extension VoiceModeService {
    func handleEvent(_ event: VoiceEvent, generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        switch event {
        case .ready(let state, let meetingActive, let smartTurn):
            handleReady(state, meetingActive: meetingActive, smartTurnAvailable: smartTurn, generation: gen)

        case .sessionNoLookupConfirmed:
            sessionNoLookup = true
            if awaitingNoLookupAck && phase == .startingProcess {
                awaitingNoLookupAck = false
                cancelTimeout()
                phase = .ready
                beginPermissionAndCapture(generation: gen)
            }

        case .cancelled(let cancelId, let audioStopped, let noLookup):
            handleCancellation(cancelId, audioStopped: audioStopped, noLookup: noLookup, generation: gen)

        case .meetingPaused(_, let noLookup):
            if noLookup { sessionNoLookup = true }
            stopImmediately(reason: .meetingPausedEvent)

        case .speechState(let speaking):
            guard pendingCancel == nil, phase == .processing else { return }
            if speaking {
                cancelBargeInTailTimer()
                bargeInTailUsedForSpeechSegment = false
                speechHoldOffCancel?()
                speechHoldOffCancel = nil
                isSpeakingOutput = true
                levelMeter.setSpeakingOutput(true)
                let thinking = VoiceStatus.thinking
                let preparing = VoiceStatus.preparing
                if statusText == thinking || statusText == preparing {
                    statusText = VoiceStatus.speaking
                }
                startBargeInMonitorIfEligible(generation: gen)
            } else {
                handleSpeechEndedWithOptionalBargeInTail(generation: gen)
                scheduleSpeechOutputHoldOff(generation: gen)
            }

        case .bargeIn(let action, _, _):
            handleBargeInEventFromWorker(action: action)

        case .eotResult(let requestId, let complete, let probability, let smartTurnUsed):
            handleEOTResult(requestId: requestId, complete: complete, probability: probability, smartTurnUsed: smartTurnUsed, generation: gen)

        case .speechLevel(let level):
            guard pendingCancel == nil, phase == .processing else { return }
            speechHoldOffCancel?()
            speechHoldOffCancel = nil
            if !isSpeakingOutput {
                isSpeakingOutput = true
                levelMeter.setSpeakingOutput(true)
            }
            levelMeter.updateOutputLevel(level)

        case .answerReady(let entry):
            if entry.sessionNoLookup {
                sessionNoLookup = true
            }
            guard pendingCancel == nil, phase == .processing, currentTurn == nil, !entry.answerText.isEmpty else { return }
            turnBeforeCurrentRequest = nil
            currentTurn = entry
            if !isSpeakingOutput {
                statusText = VoiceStatus.preparing
            }
            armTimeout(180, for: .processing)

        case .turnDone(let entry):
            handleCompletedTurn(entry, generation: gen)

        case .error(let message):
            // A corrupted line loses turn boundaries. Never associate a late
            // reply with the next recording, even for recoverable STT errors.
            failAndTerminate(message)

        case .ignored:
            break
        }
    }

    func handleReady(_ state: String, meetingActive: Bool, smartTurnAvailable: Bool, generation gen: UInt64) {
        if meetingActive || state == "paused_meeting" || isMeetingActive() {
            stopImmediately(reason: .meetingPausedEvent)
            return
        }
        self.smartTurnAvailable = smartTurnAvailable
        if phase == .startingProcess {
            if sessionNoLookup {
                guard let activeTransport = transport,
                      let line = try? VoiceCommand.setSessionNoLookup.encodedLine(),
                      activeTransport.send(line) else {
                    failAndTerminate(VoiceStatus.restoreFailed)
                    return
                }
                awaitingNoLookupAck = true
                statusText = VoiceStatus.restoring
            } else {
                cancelTimeout()
                phase = .ready
                beginPermissionAndCapture(generation: gen)
            }
        }
    }

    func handleCancellation(_ cancelId: String?, audioStopped: Bool, noLookup: Bool, generation gen: UInt64) {
        if noLookup {
            sessionNoLookup = true
        }
        guard let pending = pendingCancel,
              pending.generation == gen,
              cancelId == pending.id else {
            return
        }
        cancelBarrierCancel?()
        cancelBarrierCancel = nil
        pendingCancel = nil
        guard audioStopped else {
            handleUnconfirmedCancel(followUp: pending.followUp)
            return
        }
        guard !isMeetingActive() else {
            stopImmediately(reason: .meetingStarted)
            return
        }
        switch pending.followUp {
        case .listen:
            phase = .ready
            if isDictationActive() {
                stopAndDiscardBargeInMonitor()
                statusText = VoiceStatus.dictationPaused
            } else if !hasVisibleHost {
                stopImmediately(reason: .viewDisappeared)
            } else if aecEnabled {
                if pending.keepBargeInCapture {
                    beginPermissionAndCapture(generation: gen, promoteBargeIn: true)
                } else {
                    stopAndDiscardBargeInMonitor()
                    beginPermissionAndCapture(generation: gen)
                }
            } else {
                stopAndDiscardBargeInMonitor()
                // Allow output already buffered by a non-AEC device to drain.
                statusText = VoiceStatus.listeningAgain
                scheduleAutoListen(generation: gen)
            }
        case .pause:
            stopAndDiscardBargeInMonitor()
            currentTurn = VoiceTurnEntry(interrupted: true)
            phase = .ready
            statusText = VoiceStatus.replyCancelled
        }
    }

    func handleCompletedTurn(_ entry: VoiceTurnEntry, generation gen: UInt64) {
        if entry.sessionNoLookup {
            sessionNoLookup = true
        }
        guard pendingCancel == nil, phase == .processing else { return }
        cancelTimeout()
        if entry.pausedForMeeting {
            clearSpeechOutputState()
            stopImmediately(reason: .meetingPausedEvent)
            return
        }

        if entry.errorCode == "empty_utterance" {
            clearSpeechOutputState()
            consecutiveEmptyTurns += 1
            if currentTurn == nil {
                currentTurn = turnBeforeCurrentRequest
            }
            turnBeforeCurrentRequest = nil
            phase = .ready
            if continuousMode && consecutiveEmptyTurns < maxConsecutiveEmptyTurns && !isMeetingActive() && !isDictationActive() && hasVisibleHost {
                statusText = VoiceStatus.tryAgain
                scheduleAutoListen(generation: gen)
            } else {
                statusText = VoiceStatus.notHeard
            }
            return
        }

        let canAutoListen = entry.error.isEmpty
            && !entry.interrupted
            && entry.intent != "control"
            && !Self.isFarewell(entry.userText)
            && continuousMode
            && !isMeetingActive()
            && !isDictationActive()
            && hasVisibleHost
        if canAutoListen && canPromoteBargeInOnTurnDone(generation: gen) {
            bargeInDuckActive = false
            cancelBargeInTailTimer()
            bargeInTailUsedForSpeechSegment = false
            clearSpeechPlaybackIndicatorsOnly()
            consecutiveEmptyTurns = 0
            turnBeforeCurrentRequest = nil
            currentTurn = entry
            phase = .ready
            statusText = VoiceStatus.listeningAgain
            beginPermissionAndCapture(
                generation: gen,
                promoteBargeIn: true,
                confirmedBargeInSpeech: false
            )
            return
        }

        clearSpeechOutputState()
        consecutiveEmptyTurns = 0
        turnBeforeCurrentRequest = nil
        currentTurn = entry
        phase = .ready

        if !entry.error.isEmpty {
            statusText = entry.error
        } else if entry.interrupted || entry.intent == "control" {
            statusText = VoiceStatus.paused
        } else if Self.isFarewell(entry.userText) {
            statusText = VoiceStatus.farewell
        } else if canAutoListen {
            statusText = VoiceStatus.listeningAgain
            scheduleAutoListen(generation: gen)
        } else {
            statusText = VoiceStatus.ready
        }
    }
}

// MARK: - Timeouts and teardown

extension VoiceModeService {
    func cancelAutoListen() {
        autoListenCancel?()
        autoListenCancel = nil
        autoListenPending = false
    }

    func scheduleAutoListen(generation gen: UInt64) {
        cancelAutoListen()
        guard gen == sessionGeneration, phase == .ready, transport != nil else { return }
        let op = operationToken
        let delay = aecEnabled ? postSpeechDelayWithAEC : postSpeechDelayNoAEC
        autoListenPending = true
        autoListenCancel = scheduleTimer(delay) { [weak self] in
            guard let self else { return }
            self.autoListenCancel = nil
            self.autoListenPending = false
            guard gen == self.sessionGeneration,
                  op == self.operationToken,
                  self.phase == .ready,
                  self.transport != nil,
                  self.hasVisibleHost else {
                return
            }
            guard !self.isMeetingActive() else {
                self.stopImmediately(reason: .meetingStarted)
                return
            }
            guard !self.isDictationActive() else {
                self.statusText = VoiceStatus.dictationPaused
                return
            }
            self.beginPermissionAndCapture(generation: gen)
        }
    }
}

private extension VoiceModeService {
    func handleProcessClosed(exitCode: Int32?, generation gen: UInt64) {
        guard gen == sessionGeneration else { return }
        for event in parser.flush() {
            handleEvent(event, generation: gen)
            guard gen == sessionGeneration else { return }
        }
        if phase == .processing { sessionNoLookup = true }
        awaitingNoLookupAck = false
        pendingCancel = nil
        cancelBarrierCancel?()
        cancelBarrierCancel = nil
        cancelTimeout()
        cancelAutoListen()
        clearPendingEOTProbe()
        bargeInTailUsedForSpeechSegment = false
        hasMicPermission = false
        clearSpeechOutputState()
        stopAndDiscardCapture()
        smartTurnAvailable = false
        speechDetected = false
        levelMeter.reset()
        transport = nil
        parser.reset()

        guard phase != .idle && phase != .pausedForMeeting else { return }
        let msg: String
        if let code = exitCode, code != 0 {
            msg = VoiceStatus.exitError(code)
        } else {
            msg = VoiceStatus.workerStopped
        }
        failSession(msg)
    }

    func teardownSession(graceful: Bool) {
        // The last utterance might have disabled lookup before stdout reached the UI.
        // Never keep a permissive default across loss of the worker in mid-turn.
        if phase == .processing { sessionNoLookup = true }
        sessionGeneration &+= 1
        operationToken &+= 1
        turnBeforeCurrentRequest = nil
        awaitingNoLookupAck = false
        pendingCancel = nil
        cancelBarrierCancel?()
        cancelBarrierCancel = nil
        cancelTimeout()
        cancelAutoListen()
        clearPendingEOTProbe()
        bargeInTailUsedForSpeechSegment = false
        hasMicPermission = false
        clearSpeechOutputState()
        stopAndDiscardCapture()
        smartTurnAvailable = false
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

    func markPausedForMeeting() {
        currentTurn = nil
        phase = .pausedForMeeting
        statusText = VoiceStatus.meetingPaused
    }
}

extension VoiceModeService {
    func failAndTerminate(_ message: String) {
        teardownSession(graceful: false)
        failSession(message)
    }
}

private extension VoiceModeService {
    func failSession(_ message: String) {
        phase = .error(message)
        statusText = message
    }
}

#endif
