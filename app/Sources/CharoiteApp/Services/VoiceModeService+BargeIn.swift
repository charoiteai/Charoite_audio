#if os(macOS)
import Foundation

// MARK: - Full-duplex AEC voice barge-in & playback hold-off

extension VoiceModeService {
    static func makeShared() -> VoiceModeService {
        VoiceModeService(
            reserveBargeInCapture: {
                VoiceOutputBarrier.sharedVoiceLock(root: AppSettings.charoiteRoot)
            },
            makeBargeInCapture: { AVEngineVoiceAudioCapture() }
        )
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

    func clearSpeechOutputState() {
        stopAndDiscardBargeInMonitor()
        speechHoldOffCancel?()
        speechHoldOffCancel = nil
        setSpeakingOutput(false)
        levelMeter.setSpeakingOutput(false)
    }

    func startBargeInMonitorIfEligible(generation gen: UInt64) {
        guard let reserveShared = reserveBargeInCapture,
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
        guard let sharedLock = reserveShared() else { return }
        bargeInLock = sharedLock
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
            bargeInConfig: VoiceBargeInDetector.Config(),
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
        switch event {
        case .none:
            break
        case .duck(let rms, let duration):
            guard let activeTransport = transport,
                  let line = try? VoiceCommand.bargeIn(
                      durationSeconds: duration, ended: false, micRMS: rms, vadSpeech: true
                  ).encodedLine() else { return }
            if !activeTransport.send(line) {
                stopAndDiscardBargeInMonitor()
            }
        case .backchannelEnded(let duration):
            guard let activeTransport = transport,
                  let line = try? VoiceCommand.bargeIn(
                      durationSeconds: duration, ended: true, micRMS: 0.01, vadSpeech: false
                  ).encodedLine() else { return }
            if !activeTransport.send(line) {
                stopAndDiscardBargeInMonitor()
            }
        case .interrupt:
            stopAndDiscardBargeInMonitor()
            interruptAndListen()
        }
    }

    func stopAndDiscardBargeInMonitor() {
        bargeInToken &+= 1
        let cap = bargeInCapture
        bargeInCapture = nil
        cap?.stopAndDiscard()
        bargeInLock = nil
    }
}
#endif
