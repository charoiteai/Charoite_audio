#if os(macOS)
import Foundation

// MARK: - Optional async Smart Turn end-of-turn probing

extension VoiceModeService {
    struct PendingEOTProbe {
        let requestId: String
        let generation: UInt64
        let operation: UInt64
        let speechRevision: Int
    }

    /// Sends a bounded non-blocking `cmd=check_eot` snapshot (<= 8 s PCM) to the local Python worker.
    /// Never blocks the audio thread and falls back cleanly to the deterministic endpoint detector on
    /// timeout, transport error, speech resumption, or unavailable model.
    func handleEOTProbe(
        silenceSeconds: Double,
        speechRevision: Int,
        generation gen: UInt64,
        operation op: UInt64
    ) {
        guard smartTurnAvailable,
              phase == .recording,
              gen == sessionGeneration,
              op == operationToken,
              pendingEOTProbe == nil,
              !isMeetingActive(),
              let activeTransport = transport,
              let activeCapture = capture else {
            return
        }
        let tailPCM = activeCapture.snapshotRecentPCM(maxSeconds: 8.0)
        // Python Smart Turn requires at least 1600 samples (100 ms @ 16 kHz = 3200 bytes).
        guard tailPCM.count >= 3_200 else { return }
        let requestId = UUID().uuidString
        guard let line = try? VoiceCommand.checkEOT(
            requestId: requestId,
            silenceSeconds: silenceSeconds,
            pcmS16LE: tailPCM
        ).encodedLine(),
        activeTransport.send(line) else {
            // Transport send failure or encoding issue: fall back silently to deterministic VAD pause.
            return
        }
        pendingEOTProbe = PendingEOTProbe(
            requestId: requestId,
            generation: gen,
            operation: op,
            speechRevision: speechRevision
        )
        eotTimeoutCancel?()
        eotTimeoutCancel = scheduleTimer(eotTimeout) { [weak self] in
            guard let self,
                  let pending = self.pendingEOTProbe,
                  pending.requestId == requestId,
                  pending.generation == gen,
                  pending.operation == op else {
                return
            }
            // Timed out waiting for Smart Turn: drop probe and let deterministic silenceCommitDuration finish.
            self.clearPendingEOTProbe()
        }
    }

    func handleSpeechResumed(generation gen: UInt64, operation op: UInt64) {
        guard gen == sessionGeneration, op == operationToken, phase == .recording else { return }
        clearPendingEOTProbe()
    }

    /// Minimum Smart Turn completion probability accepted before shortening the silence pause
    /// (to >= 0.96 s continuous silence); lower confidence keeps the regular deterministic VAD.
    static let smartTurnMinCommitProbability: Double = 0.90

    func handleEOTResult(
        requestId: String?,
        complete: Bool,
        probability: Double?,
        smartTurnUsed: Bool,
        generation gen: UInt64
    ) {
        guard let pending = pendingEOTProbe,
              gen == sessionGeneration,
              pending.generation == gen,
              pending.operation == operationToken,
              phase == .recording,
              let requestId,
              requestId == pending.requestId else {
            return
        }
        clearPendingEOTProbe()
        guard let activeCapture = capture else {
            return
        }
        guard smartTurnUsed else {
            // Smart Turn fell back or had insufficient audio: keep standard deterministic endpoint timing.
            return
        }
        guard let probability,
              probability.isFinite,
              probability >= 0.0,
              probability <= 1.0 else {
            // Missing, malformed, non-finite, or out-of-range probability: keep regular deterministic VAD pause.
            return
        }
        if complete {
            guard probability >= Self.smartTurnMinCommitProbability else {
                // Below high-confidence threshold: keep regular deterministic VAD pause.
                return
            }
            finishRecordingIfSpeechRevisionMatches(generation: gen, expectedRevision: pending.speechRevision)
        } else {
            activeCapture.extendCurrentPause(forRevision: pending.speechRevision)
        }
    }

    func clearPendingEOTProbe() {
        eotTimeoutCancel?()
        eotTimeoutCancel = nil
        pendingEOTProbe = nil
    }

    func makeRecordingCallbacks(
        generation gen: UInt64,
        operation op: UInt64
    ) -> VoiceCaptureCallbacks {
        var callbacks = VoiceCaptureCallbacks(
            onLimitReached: { [weak self] in
                guard let self, gen == self.sessionGeneration, op == self.operationToken, self.phase == .recording else {
                    return
                }
                let startSample = self.capture?.currentTrimmedStartSample() ?? 0
                self.finishRecordingAndSend(generation: gen, fromSample: startSample)
            },
            onAutoCommit: { [weak self] startSample in
                guard let self, gen == self.sessionGeneration, op == self.operationToken, self.phase == .recording else {
                    return
                }
                self.finishRecordingAndSend(generation: gen, fromSample: startSample)
            },
            onIdleTimeout: { [weak self] in
                guard let self, gen == self.sessionGeneration, op == self.operationToken, self.phase == .recording else {
                    return
                }
                self.handleIdleListenTimeout(generation: gen)
            },
            onSpeechDetected: { [weak self] active in
                guard let self, gen == self.sessionGeneration, op == self.operationToken, self.phase == .recording else {
                    return
                }
                self.updateListeningSpeechDetected(active)
            },
            onLevel: { [weak self] level in
                guard let self, gen == self.sessionGeneration, op == self.operationToken, self.phase == .recording else {
                    return
                }
                self.levelMeter.updateInputLevel(level)
            }
        )
        if smartTurnAvailable {
            callbacks.smartTurnProbeDuration = smartTurnProbeDelay
            callbacks.onEOTProbe = { [weak self] silenceSeconds, revision in
                self?.handleEOTProbe(
                    silenceSeconds: silenceSeconds,
                    speechRevision: revision,
                    generation: gen,
                    operation: op
                )
            }
            callbacks.onSpeechResumed = { [weak self] _ in
                self?.handleSpeechResumed(generation: gen, operation: op)
            }
        }
        return callbacks
    }
}
#endif
