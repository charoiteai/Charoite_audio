import AVFoundation
import Foundation

#if os(macOS)

/// Real macOS `AVAudioEngine` microphone capture:
/// - Prefers hardware VoiceProcessingIO AEC.
/// - If VoiceProcessingIO fails or is unavailable on the current microphone, discards that
///   engine cleanly and falls back to a fresh `AVAudioEngine` without VoiceProcessingIO
///   (`aecEnabled == false`), because the microphone stays closed during assistant speech.
/// - Supports gapless in-place promotion of an active AEC barge-in tap into recording.
@MainActor
final class AVEngineVoiceAudioCapture: VoiceAudioCapturing {
    private var engine: AVAudioEngine?
    private var pcmBuffer: VoicePCMBuffer?
    private var tapInstalled = false
    private var captureToken: UInt64 = 0
    private(set) var isCapturing = false
    private(set) var aecEnabled = false

    var hasActiveBargeInSpeechCandidate: Bool {
        isCapturing && aecEnabled && (pcmBuffer?.hasActiveBargeInSpeechCandidate() ?? false)
    }

    var hasConfirmedBargeInInterrupt: Bool {
        isCapturing && aecEnabled && (pcmBuffer?.hasConfirmedBargeInInterrupt() ?? false)
    }

    func start(onLimitReached: @escaping @MainActor () -> Void) throws {
        try start(callbacks: VoiceCaptureCallbacks(onLimitReached: onLimitReached))
    }

    func start(callbacks: VoiceCaptureCallbacks) throws {
        stopAndDiscard()
        captureToken &+= 1
        let token = captureToken
        let enableEndpoint = callbacks.onAutoCommit != nil || callbacks.onIdleTimeout != nil

        // First attempt: hardware VoiceProcessingIO AEC on a fresh AVAudioEngine.
        do {
            try startEngine(useVoiceProcessing: true, enableEndpoint: enableEndpoint, token: token, callbacks: callbacks)
            aecEnabled = true
            return
        } catch {
            // Must discard the failed AVAudioEngine completely before fallback.
            teardownEngine()
            if callbacks.requireAEC {
                throw error
            }
        }

        // Second attempt: clean AVAudioEngine without VoiceProcessingIO (half-duplex safe).
        try startEngine(useVoiceProcessing: false, enableEndpoint: enableEndpoint, token: token, callbacks: callbacks)
        aecEnabled = false
    }

    func promoteToRecording(callbacks: VoiceCaptureCallbacks) -> Bool {
        guard isCapturing,
              aecEnabled,
              let engine,
              engine.isRunning,
              tapInstalled,
              engine.inputNode.isVoiceProcessingEnabled,
              let buffer = pcmBuffer else {
            return false
        }
        captureToken &+= 1
        let token = captureToken
        let enableEndpoint = callbacks.onAutoCommit != nil || callbacks.onIdleTimeout != nil
        var epConfig: VoiceSpeechEndpoint.Config?
        if enableEndpoint {
            var cfg = VoiceSpeechEndpoint.Config()
            cfg.ignoreInitialDuration = 0.0
            cfg.smartTurnProbeDuration = callbacks.smartTurnProbeDuration
            epConfig = cfg
        }
        return buffer.promoteBargeInToRecording(
            endpointConfig: epConfig,
            onLimitReached: wrapVoidCallback(token: token, callbacks.onLimitReached),
            onAutoCommit: callbacks.onAutoCommit.map { wrapIntCallback(token: token, $0) },
            onIdleTimeout: callbacks.onIdleTimeout.map { wrapVoidCallback(token: token, $0) },
            onSpeechDetected: callbacks.onSpeechDetected.map { wrapBoolCallback(token: token, $0) },
            onLevel: callbacks.onLevel.map { wrapDoubleCallback(token: token, $0) },
            onEOTProbe: callbacks.onEOTProbe.map { wrapEOTProbeCallback(token: token, $0) },
            onSpeechResumed: callbacks.onSpeechResumed.map { wrapIntCallback(token: token, $0) }
        )
    }

    private func startEngine(
        useVoiceProcessing: Bool,
        enableEndpoint: Bool,
        token: UInt64,
        callbacks: VoiceCaptureCallbacks
    ) throws {
        let engine = AVAudioEngine()
        let input = engine.inputNode

        if useVoiceProcessing {
            do {
                try input.setVoiceProcessingEnabled(true)
            } catch {
                engine.stop()
                engine.reset()
                throw VoiceAudioCaptureError.voiceProcessingUnavailable
            }
            guard input.isVoiceProcessingEnabled else {
                engine.stop()
                engine.reset()
                throw VoiceAudioCaptureError.voiceProcessingUnavailable
            }
        }

        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate.isFinite, format.sampleRate > 0, format.channelCount > 0 else {
            engine.stop()
            engine.reset()
            throw VoiceAudioCaptureError.invalidInputFormat
        }

        let accumulator = makeAccumulator(
            useVoiceProcessing: useVoiceProcessing,
            enableEndpoint: enableEndpoint,
            token: token,
            callbacks: callbacks
        )

        // 1024 frames (~21 ms @ 48 kHz) keeps orb animation smooth and VAD onset responsive.
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            accumulator.append(buffer: buffer)
        }
        tapInstalled = true

        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            tapInstalled = false
            engine.stop()
            engine.reset()
            accumulator.discard()
            throw VoiceAudioCaptureError.engineStartFailed(error.localizedDescription)
        }

        self.engine = engine
        self.pcmBuffer = accumulator
        self.isCapturing = true
    }

    private func makeAccumulator(
        useVoiceProcessing: Bool,
        enableEndpoint: Bool,
        token: UInt64,
        callbacks: VoiceCaptureCallbacks
    ) -> VoicePCMBuffer {
        var epConfig: VoiceSpeechEndpoint.Config?
        if enableEndpoint {
            var cfg = VoiceSpeechEndpoint.Config()
            // Ignore the first 150 ms without AEC to avoid catching any residual audio tail.
            cfg.ignoreInitialDuration = useVoiceProcessing ? 0.05 : 0.15
            cfg.smartTurnProbeDuration = callbacks.smartTurnProbeDuration
            epConfig = cfg
        }
        return VoicePCMBuffer(
            endpointConfig: callbacks.bargeInConfig == nil ? epConfig : nil,
            bargeInConfig: callbacks.bargeInConfig,
            onLimitReached: wrapVoidCallback(token: token, callbacks.onLimitReached),
            onAutoCommit: callbacks.onAutoCommit.map { wrapIntCallback(token: token, $0) },
            onIdleTimeout: callbacks.onIdleTimeout.map { wrapVoidCallback(token: token, $0) },
            onSpeechDetected: callbacks.onSpeechDetected.map { wrapBoolCallback(token: token, $0) },
            onLevel: callbacks.onLevel.map { wrapDoubleCallback(token: token, $0) },
            onBargeInEvent: callbacks.onBargeInEvent.map { wrapBargeInCallback(token: token, $0) },
            onEOTProbe: callbacks.onEOTProbe.map { wrapEOTProbeCallback(token: token, $0) },
            onSpeechResumed: callbacks.onSpeechResumed.map { wrapIntCallback(token: token, $0) }
        )
    }

    func stopAndTakePCM() -> Data {
        stopAndTakePCM(fromSample: 0)
    }

    func stopAndTakePCM(fromSample: Int) -> Data {
        captureToken &+= 1
        teardownEngine()
        let data = pcmBuffer?.takeDataAndReset(fromSample: fromSample) ?? Data()
        pcmBuffer = nil
        return data
    }

    func stopAndTakePCMIfSpeechRevisionMatches(_ expectedRevision: Int) -> Data? {
        guard let data = pcmBuffer?.tryTakeDataAndResetIfSpeechRevisionMatches(expectedRevision) else {
            return nil
        }
        captureToken &+= 1
        teardownEngine()
        pcmBuffer = nil
        return data
    }

    func snapshotRecentPCM(maxSeconds: Double) -> Data {
        pcmBuffer?.snapshotRecentPCM(maxSeconds: maxSeconds) ?? Data()
    }

    func extendCurrentPause(forRevision revision: Int) {
        pcmBuffer?.extendCurrentPause(forRevision: revision)
    }

    func currentTrimmedStartSample() -> Int {
        pcmBuffer?.currentTrimmedStartSample() ?? 0
    }

    func stopAndDiscard() {
        captureToken &+= 1
        teardownEngine()
        pcmBuffer?.discard()
        pcmBuffer = nil
    }

    private func teardownEngine() {
        isCapturing = false
        if let engine {
            if tapInstalled {
                engine.inputNode.removeTap(onBus: 0)
                tapInstalled = false
            }
            engine.stop()
            engine.reset()
        }
        engine = nil
    }

    private func wrapVoidCallback(token: UInt64, _ cb: @escaping @MainActor () -> Void) -> @Sendable () -> Void {
        { [weak self] in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.captureToken == token, self.isCapturing else { return }
                    cb()
                }
            }
        }
    }

    private func wrapIntCallback(token: UInt64, _ cb: @escaping @MainActor (Int) -> Void) -> @Sendable (Int) -> Void {
        { [weak self] value in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.captureToken == token, self.isCapturing else { return }
                    cb(value)
                }
            }
        }
    }

    private func wrapBoolCallback(token: UInt64, _ cb: @escaping @MainActor (Bool) -> Void) -> @Sendable (Bool) -> Void {
        { [weak self] value in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.captureToken == token, self.isCapturing else { return }
                    cb(value)
                }
            }
        }
    }

    private func wrapDoubleCallback(token: UInt64, _ cb: @escaping @MainActor (Double) -> Void) -> @Sendable (Double) -> Void {
        { [weak self] value in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.captureToken == token, self.isCapturing else { return }
                    cb(value)
                }
            }
        }
    }

    private func wrapBargeInCallback(
        token: UInt64,
        _ cb: @escaping @MainActor (VoiceBargeInDetector.Event) -> Void
    ) -> @Sendable (VoiceBargeInDetector.Event) -> Void {
        { [weak self] event in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.captureToken == token, self.isCapturing else { return }
                    cb(event)
                }
            }
        }
    }

    private func wrapEOTProbeCallback(
        token: UInt64,
        _ cb: @escaping @MainActor (Double, Int) -> Void
    ) -> @Sendable (Double, Int) -> Void {
        { [weak self] silenceSeconds, revision in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self, self.captureToken == token, self.isCapturing else { return }
                    cb(silenceSeconds, revision)
                }
            }
        }
    }
}

#endif
