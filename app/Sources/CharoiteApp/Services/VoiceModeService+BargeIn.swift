#if os(macOS)
import Foundation

// MARK: - Full-duplex AEC voice barge-in & playback hold-off

extension VoiceModeService {
    static func makeShared() -> VoiceModeService {
        VoiceModeService(
            reserveBargeInLease: {
                VoiceOutputBarrier.sharedVoiceLease(root: AppSettings.charoiteRoot)
            },
            makeBargeInCapture: { AVEngineVoiceAudioCapture() }
        )
    }

    /// Single source of truth for the bounded tail ceiling after the first `speech_state(false)`:
    /// `multiBurstWindowDuration` (2.50 s) + `tapDeliverySlackDuration` (0.07 s for 1024-sample tap).
    var bargeInTailDuration: TimeInterval {
        Self.defaultBargeInConfig.multiBurstWindowDuration + VoiceBargeInDetector.Config.tapDeliverySlackDuration
    }

    func scheduleSpeechOutputHoldOff(generation gen: UInt64) {
        speechHoldOffCancel?()
        let op = operationToken
        let delay = speechHoldOffDelay
        speechHoldOffCancel = scheduleTimer(delay) { [weak self] in
            guard let self else { return }
            guard gen == self.sessionGeneration,
                  op == self.operationToken,
                  !self.hasPendingCancel,
                  self.phase == .processing else {
                return
            }
            self.setSpeakingOutput(false)
            self.levelMeter.setSpeakingOutput(false)
            self.speechHoldOffCancel = nil
        }
    }

    func clearSpeechPlaybackIndicatorsOnly() {
        speechHoldOffCancel?()
        speechHoldOffCancel = nil
        setSpeakingOutput(false)
        levelMeter.setSpeakingOutput(false)
    }

    func clearSpeechOutputState() {
        stopAndDiscardBargeInMonitor()
        clearSpeechPlaybackIndicatorsOnly()
    }

    func startBargeInMonitorIfEligible(generation gen: UInt64) {
        guard let reserveLease = reserveBargeInLease,
              aecEnabled,
              capture == nil,
              bargeInCapture == nil,
              phase == .processing,
              !hasPendingCancel,
              transport != nil,
              hasVisibleHost,
              !isMeetingActive(),
              !isDictationActive() else {
            return
        }
        guard let lease = reserveLease() else { return }
        bargeInLease = lease
        bargeInToken &+= 1
        let token = bargeInToken
        let cap = (makeBargeInCapture ?? makeCapture)()
        bargeInCapture = cap
        let callbacks = VoiceCaptureCallbacks(
            onLimitReached: { [weak self] in
                guard let self, self.bargeInToken == token else { return }
                self.stopAndDiscardBargeInMonitor()
            },
            requireAEC: true,
            bargeInConfig: Self.defaultBargeInConfig,
            onBargeInEvent: { [weak self] event in
                guard let self,
                      self.bargeInToken == token,
                      self.sessionGeneration == gen,
                      self.phase == .processing,
                      !self.hasPendingCancel else {
                    return
                }
                self.handleBargeInDetectorEvent(event)
            }
        )
        do {
            try cap.start(callbacks: callbacks)
            guard cap.aecEnabled else {
                // Fail closed: disable full-duplex barge-in for this session when AEC is unavailable.
                markAECDisabled()
                stopAndDiscardBargeInMonitor()
                return
            }
        } catch {
            // Device cannot run full-duplex VoiceProcessingIO during playback; stay in half-duplex mode.
            markAECDisabled()
            stopAndDiscardBargeInMonitor()
        }
    }

    func handleBargeInDetectorEvent(_ event: VoiceBargeInDetector.Event) {
        if isMeetingActive() {
            stopImmediately(reason: .meetingStarted)
            return
        }
        if !hasVisibleHost {
            stopImmediately(reason: .viewDisappeared)
            return
        }
        if isDictationActive() {
            stopAndDiscardBargeInMonitor()
            return
        }
        let inTail = bargeInTailCancel != nil
        switch event {
        case .none:
            break
        case .duck(let rms, let duration):
            if inTail { return }
            guard let activeTransport = transport,
                  let line = try? VoiceCommand.bargeIn(
                      durationSeconds: duration, ended: false, micRMS: rms, vadSpeech: true
                  ).encodedLine() else { return }
            if activeTransport.send(line) {
                bargeInDuckActive = true
            } else {
                stopAndDiscardBargeInMonitor()
            }
        case .backchannelEnded(let duration):
            if !inTail || bargeInDuckActive {
                guard sendBargeInEndedToTransport(durationSeconds: duration) else { return }
            }
            if inTail, bargeInCapture?.hasActiveBargeInSpeechCandidate != true {
                stopAndDiscardBargeInMonitor()
            }
        case .candidateExpired:
            if bargeInDuckActive {
                _ = sendBargeInEndedToTransport(durationSeconds: 0.0)
            }
            if inTail, bargeInCapture?.hasActiveBargeInSpeechCandidate != true {
                stopAndDiscardBargeInMonitor()
            }
        case .interrupt:
            bargeInDuckActive = false
            cancelBargeInTailTimer()
            // Keep the AEC barge-in ring buffer capturing continuously during the cancel barrier
            // so syllables spoken while waiting for `cancelled(audio_stopped: true)` are never lost.
            interruptAndListen(keepBargeInCapture: bargeInCapture != nil)
        }
    }

    private func sendBargeInEndedToTransport(durationSeconds duration: Double) -> Bool {
        bargeInDuckActive = false
        guard let activeTransport = transport,
              let line = try? VoiceCommand.bargeIn(
                  durationSeconds: duration, ended: true, micRMS: 0.01, vadSpeech: false
              ).encodedLine() else { return false }
        if !activeTransport.send(line) {
            stopAndDiscardBargeInMonitor()
            return false
        }
        return true
    }

    func handleSpeechEndedWithOptionalBargeInTail(generation gen: UInt64) {
        // Never extend an already running tail on repeated `speech_state(false)`.
        if bargeInTailCancel != nil {
            return
        }
        guard gen == sessionGeneration,
              phase == .processing,
              !hasPendingCancel,
              transport != nil,
              hasVisibleHost,
              hasMicPermission,
              !isMeetingActive(),
              !isDictationActive(),
              let activeCap = bargeInCapture,
              activeCap.isCapturing,
              activeCap.aecEnabled,
              bargeInLease != nil else {
            if bargeInDuckActive && phase == .processing && !hasPendingCancel {
                _ = sendBargeInEndedToTransport(durationSeconds: 0.0)
            }
            stopAndDiscardBargeInMonitor()
            return
        }
        // An interrupt already captured on the audio thread (frozen pre-roll) is never silence,
        // even if its main-actor callback has not yet executed.
        if activeCap.hasConfirmedBargeInInterrupt {
            handleBargeInDetectorEvent(.interrupt(rms: 0.0, durationSeconds: 0.0))
            return
        }
        guard !bargeInTailUsedForSpeechSegment,
              activeCap.hasActiveBargeInSpeechCandidate else {
            if bargeInDuckActive {
                _ = sendBargeInEndedToTransport(durationSeconds: 0.0)
            }
            stopAndDiscardBargeInMonitor()
            return
        }
        bargeInTailUsedForSpeechSegment = true
        let token = bargeInToken
        let op = operationToken
        bargeInTailCancel = scheduleTimer(bargeInTailDuration) { [weak self] in
            guard let self,
                  self.sessionGeneration == gen,
                  self.bargeInToken == token,
                  self.operationToken == op,
                  self.phase == .processing,
                  !self.hasPendingCancel else {
                return
            }
            self.bargeInTailCancel = nil
            if self.bargeInCapture?.hasConfirmedBargeInInterrupt == true {
                self.handleBargeInDetectorEvent(.interrupt(rms: 0.0, durationSeconds: 0.0))
                return
            }
            if self.bargeInDuckActive {
                _ = self.sendBargeInEndedToTransport(durationSeconds: 0.0)
            }
            self.stopAndDiscardBargeInMonitor()
        }
    }

    func canPromoteBargeInOnTurnDone(generation gen: UInt64) -> Bool {
        guard gen == sessionGeneration,
              hasMicPermission,
              let activeCap = bargeInCapture,
              activeCap.isCapturing,
              activeCap.aecEnabled,
              bargeInLease != nil else {
            return false
        }
        return activeCap.hasActiveBargeInSpeechCandidate
    }

    func cancelBargeInTailTimer() {
        bargeInTailCancel?()
        bargeInTailCancel = nil
    }

    func handleBargeInEventFromWorker(action: String) {
        if action == "interrupt", phase == .processing, !hasPendingCancel {
            cancelBargeInTailTimer()
            interruptAndListen(keepBargeInCapture: bargeInCapture != nil)
        }
    }

    func stopAndDiscardBargeInMonitor() {
        bargeInDuckActive = false
        cancelBargeInTailTimer()
        bargeInToken &+= 1
        let cap = bargeInCapture
        bargeInCapture = nil
        cap?.stopAndDiscard()
        bargeInLease?.release()
        bargeInLease = nil
    }
}
#endif
