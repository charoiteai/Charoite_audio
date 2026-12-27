import AVFoundation
import Foundation

#if os(macOS)

enum VoiceAudioCaptureError: LocalizedError, Equatable {
    case voiceProcessingUnavailable
    case invalidInputFormat
    case engineStartFailed(String)

    var errorDescription: String? {
        switch self {
        case .voiceProcessingUnavailable:
            return L.t(
                "Для этого микрофона недоступно эхоподавление (AEC). Выберите другой вход в настройках звука.",
                "Echo cancellation (AEC) is unavailable for this microphone. Choose another input in Sound settings.",
                "此麦克风不支持回声消除 (AEC)。请在声音设置中选择其他输入设备。"
            )
        case .invalidInputFormat:
            return L.t(
                "Микрофон недоступен или вернул пустой аудиоформат",
                "Microphone is unavailable or returned an invalid audio format",
                "麦克风不可用或返回了无效的音频格式"
            )
        case .engineStartFailed(let detail):
            return L.t(
                "Не удалось запустить захват микрофона: \(detail)",
                "Failed to start microphone capture: \(detail)",
                "无法启动麦克风采集：\(detail)"
            )
        }
    }
}

/// In-memory audio pipeline:
/// 1) Sanitizes Float32/Int16/Int32 input and deterministically extracts a clean mono Float32 signal
///    (selecting the active channel with hysteresis on multi-channel macOS devices so anti-phase pairs
///    or 8-channel interfaces with 1 active mic never collapse to silence).
/// 2) Resamples to mono Int16 little-endian @ 16000 Hz via `AVAudioConverter` (high-quality anti-aliasing)
///    with a deterministic boxcar-filtered linear fallback if `AVAudioConverter` rejects a device format.
/// 3) Feeds `VoiceSpeechEndpoint` and throttled level metering, capped at 30 s. Never writes audio to disk.
final class VoicePCMBuffer: @unchecked Sendable {
    static let targetSampleRate: Double = 16_000.0
    static let maxDurationSeconds: Double = 30.0
    static let maxSamples: Int = Int(targetSampleRate * maxDurationSeconds)   // 480_000 samples
    static let maxBytes: Int = maxSamples * MemoryLayout<Int16>.size          // 960_000 bytes
    static let targetFormat: AVAudioFormat = AVAudioFormat(
        commonFormat: .pcmFormatInt16,
        sampleRate: targetSampleRate,
        channels: 1,
        interleaved: true
    )!

    private let lock = NSLock()
    private let maxSamplesLimit: Int
    private var storage = Data()
    private var sampleCount = 0
    private var converter: AVAudioConverter?
    private var converterInputRate: Double = 0
    private var fallbackSampleRemainder: Double = 0
    private var selectedChannel: Int?
    private var endpoint: VoiceSpeechEndpoint?
    private var bargeInDetector: VoiceBargeInDetector?
    private var endpointCursor = 0
    private var bargeInRingStartSample = 0
    private var bargeInOverflowed = false
    private var limitFired = false
    private var onLimitReached: (@Sendable () -> Void)?
    private var onAutoCommit: (@Sendable (Int) -> Void)?
    private var onIdleTimeout: (@Sendable () -> Void)?
    private var onSpeechDetected: (@Sendable (Bool) -> Void)?
    private var onLevel: (@Sendable (Double) -> Void)?
    private var onBargeInEvent: (@Sendable (VoiceBargeInDetector.Event) -> Void)?
    private var onEOTProbe: (@Sendable (Double, Int) -> Void)?
    private var onSpeechResumed: (@Sendable (Int) -> Void)?
    private var lastLevelReportUptime: TimeInterval = 0

    init(
        maxSamples: Int = VoicePCMBuffer.maxSamples,
        endpointConfig: VoiceSpeechEndpoint.Config? = nil,
        bargeInConfig: VoiceBargeInDetector.Config? = nil,
        onLimitReached: (@Sendable () -> Void)? = nil,
        onAutoCommit: (@Sendable (Int) -> Void)? = nil,
        onIdleTimeout: (@Sendable () -> Void)? = nil,
        onSpeechDetected: (@Sendable (Bool) -> Void)? = nil,
        onLevel: (@Sendable (Double) -> Void)? = nil,
        onBargeInEvent: (@Sendable (VoiceBargeInDetector.Event) -> Void)? = nil,
        onEOTProbe: (@Sendable (Double, Int) -> Void)? = nil,
        onSpeechResumed: (@Sendable (Int) -> Void)? = nil
    ) {
        self.maxSamplesLimit = max(1, maxSamples)
        self.bargeInDetector = bargeInConfig.map { VoiceBargeInDetector(config: $0) }
        self.endpoint = endpointConfig.map { VoiceSpeechEndpoint(config: $0) }
        self.onLimitReached = onLimitReached
        self.onAutoCommit = onAutoCommit
        self.onIdleTimeout = onIdleTimeout
        self.onSpeechDetected = onSpeechDetected
        self.onLevel = onLevel
        self.onBargeInEvent = onBargeInEvent
        self.onEOTProbe = onEOTProbe
        self.onSpeechResumed = onSpeechResumed
    }

    /// Converts an `AVAudioPCMBuffer` to mono 16 kHz s16le in memory and updates VAD/level callbacks.
    func append(buffer: AVAudioPCMBuffer) {
        let frames = Int(buffer.frameLength)
        let format = buffer.format
        guard frames > 0, format.sampleRate.isFinite, format.sampleRate > 0, format.channelCount > 0 else { return }

        var notifyLimit: (@Sendable () -> Void)?
        var notifyCommit: ((@Sendable (Int) -> Void), Int)?
        var notifyIdle: (@Sendable () -> Void)?
        var notifySpeech: ((@Sendable (Bool) -> Void), Bool)?
        var notifyLevel: ((@Sendable (Double) -> Void), Double)?
        var notifyBargeIn: ((@Sendable (VoiceBargeInDetector.Event) -> Void), VoiceBargeInDetector.Event)?
        var notifyEOTProbe: ((@Sendable (Double, Int) -> Void), Double, Int)?
        var notifySpeechResumed: ((@Sendable (Int) -> Void), Int)?

        lock.lock()
        let sampleLimit = activeSampleLimitLocked
        if bargeInDetector?.interrupted == true && (bargeInOverflowed || sampleCount >= sampleLimit) {
            bargeInOverflowed = true
        } else if sampleCount < sampleLimit {
            let mono = extractCleanMonoLocked(from: buffer)
            if !mono.isEmpty {
                let prevSamples = sampleCount
                let converted = convertMonoToTargetLocked(mono, sampleRate: format.sampleRate)
                let added = sampleCount - prevSamples
                let chunkRMS = Self.computeRMS(mono)

                if let levelCb = onLevel {
                    let now = ProcessInfo.processInfo.systemUptime
                    if now - lastLevelReportUptime >= 0.032 {
                        lastLevelReportUptime = now
                        notifyLevel = (levelCb, chunkRMS)
                    }
                }

                if converted, added > 0, var bi = bargeInDetector {
                    let event = bi.ingestInt16Stream(
                        storage: &storage,
                        sampleCount: &sampleCount,
                        cursor: &endpointCursor,
                        ringStartSample: &bargeInRingStartSample
                    )
                    if bi.postInterruptOverflowed {
                        bargeInOverflowed = true
                    }
                    bargeInDetector = bi
                    if event != .none, let cb = onBargeInEvent {
                        notifyBargeIn = (cb, event)
                        if case .interrupt = event {
                            onBargeInEvent = nil
                        }
                    }
                } else if converted, added > 0, var ep = endpoint {
                    let event = updateEndpointLocked(&ep)
                    endpoint = ep
                    switch event {
                    case .none:
                        break
                    case .speechStarted:
                        if let cb = onSpeechDetected {
                            notifySpeech = (cb, true)
                        }
                    case .speechResumed(let revision):
                        if let cb = onSpeechResumed {
                            notifySpeechResumed = (cb, revision)
                        }
                    case .speechCancelled:
                        if let cb = onSpeechDetected {
                            notifySpeech = (cb, false)
                        }
                    case .probeEndOfTurn(let silenceSeconds, let revision):
                        if let cb = onEOTProbe {
                            notifyEOTProbe = (cb, silenceSeconds, revision)
                        }
                    case .commit(let startSample):
                        if let cb = onAutoCommit {
                            notifyCommit = (cb, startSample)
                            onAutoCommit = nil
                            onIdleTimeout = nil
                            onEOTProbe = nil
                        }
                    case .idleTimeout:
                        if let cb = onIdleTimeout {
                            notifyIdle = (cb)
                            onAutoCommit = nil
                            onIdleTimeout = nil
                            onEOTProbe = nil
                        }
                    }
                }
            }
            if bargeInDetector == nil, sampleCount >= maxSamplesLimit && !limitFired {
                limitFired = true
                notifyLimit = onLimitReached
                onLimitReached = nil
                onAutoCommit = nil
                onIdleTimeout = nil
            }
        }
        if bargeInDetector?.interrupted == true, bargeInOverflowed, !limitFired {
            limitFired = true
            notifyLimit = onLimitReached
            onLimitReached = nil
            onBargeInEvent = nil
        }
        lock.unlock()

        if let (cb, lvl) = notifyLevel { cb(lvl) }
        if let (cb, event) = notifyBargeIn {
            cb(event)
            if case .interrupt = event {
                notifyLimit?()
                return
            }
        }
        if let (cb, active) = notifySpeech { cb(active) }
        if let (cb, revision) = notifySpeechResumed { cb(revision) }
        if let (cb, silenceSeconds, revision) = notifyEOTProbe { cb(silenceSeconds, revision) }
        if let (cb, startSample) = notifyCommit {
            cb(startSample)
            return
        }
        if let cb = notifyIdle {
            cb()
            return
        }
        notifyLimit?()
    }

    // Device callbacks range from a few samples to hundreds of milliseconds. Read the
    // converted stream in fixed 10 ms frames, retaining any partial frame for the next tap.
    // A transient across two callbacks cannot count as two whole blocks of speech.
    private func updateEndpointLocked(_ detector: inout VoiceSpeechEndpoint) -> VoiceSpeechEndpoint.Event {
        let frameLength = Int(Self.targetSampleRate / 100)
        var change = VoiceSpeechEndpoint.Event.none
        return storage.withUnsafeBytes { (bytes: UnsafeRawBufferPointer) in
            while endpointCursor + frameLength <= sampleCount {
                var energy = 0.0
                let end = endpointCursor + frameLength
                for index in endpointCursor..<end {
                    let sample = bytes.loadUnaligned(fromByteOffset: index * 2, as: Int16.self)
                    let value = Double(Int16(littleEndian: sample)) / 32768.0
                    energy += value * value
                }
                endpointCursor = end
                let event = detector.ingest(rms: sqrt(energy / Double(frameLength)), sampleCount: frameLength)
                switch event {
                case .none: break
                case .speechStarted, .speechResumed, .speechCancelled, .probeEndOfTurn: change = event
                case .idleTimeout, .commit: return event
                }
            }
            return change
        }
    }

    /// Flushes remaining anti-aliasing filter samples, resets state, and returns accumulated s16le bytes.
    func takeDataAndReset() -> Data {
        takeDataAndReset(fromSample: 0)
    }

    private var minExportSampleLocked: Int {
        max(0, endpoint?.expiredPrefixFloorSample ?? 0)
    }

    /// Safely slices even 16-bit PCM bytes starting at `max(fromSample, minExportSampleLocked)`.
    /// Never multiplies unbounded `Int` values (e.g. `Int.max`) and returns empty `Data()`
    /// when the effective start is at or beyond the end of buffered samples.
    private func sliceAvailablePCMLocked(fromSample: Int) -> Data {
        let evenAvailable = storage.count & ~1
        let availableSamples = evenAvailable / MemoryLayout<Int16>.size
        let effectiveStart = max(max(0, fromSample), minExportSampleLocked)
        guard effectiveStart < availableSamples else { return Data() }
        let byteOffset = effectiveStart * MemoryLayout<Int16>.size
        if byteOffset == 0 {
            return evenAvailable == storage.count ? storage : Data(storage.prefix(evenAvailable))
        }
        let start = storage.index(storage.startIndex, offsetBy: byteOffset)
        let end = storage.index(storage.startIndex, offsetBy: evenAvailable)
        return Data(storage[start..<end])
    }

    /// Flushes converter and returns s16le bytes starting at `max(fromSample, expiredPrefixFloorSample)`.
    func takeDataAndReset(fromSample: Int) -> Data {
        lock.lock()
        defer { lock.unlock() }
        flushConverterLocked()
        let out = sliceAvailablePCMLocked(fromSample: fromSample)
        resetLocked()
        return out
    }

    /// Current VAD-suggested start sample (with pre-roll) if speech was detected, or the expired-prefix floor.
    func currentTrimmedStartSample() -> Int {
        lock.lock()
        defer { lock.unlock() }
        guard let ep = endpoint else { return 0 }
        return ep.speechDetected ? ep.trimmedStartSample : ep.expiredPrefixFloorSample
    }

    /// Non-destructive snapshot of the most recent `maxSeconds` (<= 8 s) of 16 kHz s16le PCM,
    /// strictly bounded below by `expiredPrefixFloorSample`.
    func snapshotRecentPCM(maxSeconds: Double = 8.0) -> Data {
        lock.lock()
        defer { lock.unlock() }
        let evenAvailable = storage.count & ~1
        let availableSamples = evenAvailable / MemoryLayout<Int16>.size
        let floorSample = minExportSampleLocked
        guard floorSample < availableSamples else { return Data() }
        let boundedSeconds = max(0.1, min(8.0, maxSeconds.isFinite ? maxSeconds : 8.0))
        let maxSamples = max(1, Int(boundedSeconds * Self.targetSampleRate))
        let startSample = max(floorSample, availableSamples - maxSamples)
        let startByte = startSample * MemoryLayout<Int16>.size
        let start = storage.index(storage.startIndex, offsetBy: startByte)
        let end = storage.index(storage.startIndex, offsetBy: evenAvailable)
        return Data(storage[start..<end])
    }

    func extendCurrentPause(forRevision revision: Int) {
        lock.lock()
        defer { lock.unlock() }
        endpoint?.extendCurrentPause(forRevision: revision)
    }

    func currentSpeechRevision() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return endpoint?.speechRevision ?? 0
    }

    func hasActiveBargeInSpeechCandidate() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return !bargeInOverflowed && (bargeInDetector?.hasActiveSpeechCandidate ?? false)
    }

    func hasConfirmedBargeInInterrupt() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return !bargeInOverflowed && (bargeInDetector?.hasConfirmedInterrupt ?? false)
    }

    /// Atomically verifies `expectedRevision` and the active probed pause under `lock` (the same
    /// lock held by the audio tap thread). Commits and takes trimmed PCM once continuous silence
    /// reached `min(smartTurnCommitDuration, silenceCommitDuration)`; if earlier, persists the
    /// shortened `currentPauseCommitDuration` on `endpoint` and returns `nil` without teardown.
    func tryTakeDataAndResetIfSpeechRevisionMatches(_ expectedRevision: Int) -> Data? {
        lock.lock()
        defer { lock.unlock() }
        guard var ep = endpoint else {
            return nil
        }
        let fromSample = ep.tryCommitProbedPause(expectedRevision: expectedRevision)
        endpoint = ep
        guard let fromSample else {
            return nil
        }
        flushConverterLocked()
        let out = sliceAvailablePCMLocked(fromSample: fromSample)
        resetLocked()
        return out
    }

    /// Promotes an active barge-in monitor accumulator in place to live recording under `lock`
    /// with zero tap restart gap, keeping the frozen pre-roll and active converter intact.
    func promoteBargeInToRecording(
        endpointConfig: VoiceSpeechEndpoint.Config?,
        onLimitReached: (@Sendable () -> Void)? = nil,
        onAutoCommit: (@Sendable (Int) -> Void)? = nil,
        onIdleTimeout: (@Sendable () -> Void)? = nil,
        onSpeechDetected: (@Sendable (Bool) -> Void)? = nil,
        onLevel: (@Sendable (Double) -> Void)? = nil,
        onEOTProbe: (@Sendable (Double, Int) -> Void)? = nil,
        onSpeechResumed: (@Sendable (Int) -> Void)? = nil
    ) -> Bool {
        lock.lock()
        guard let detector = bargeInDetector, !bargeInOverflowed, !detector.postInterruptOverflowed else {
            lock.unlock()
            return false
        }
        let confirmedInterrupt = detector.interrupted
        let hasLiveCandidate = detector.hasActiveSpeechCandidate
        if !confirmedInterrupt && !hasLiveCandidate {
            // Candidate expired before lock acquisition (e.g. during async mic permission check):
            // start authorized normal recording in place from a clean empty buffer without restart.
            storage.removeAll(keepingCapacity: true)
            sampleCount = 0
        } else if !detector.preRollFrozen {
            let evenAvailable = min(storage.count, sampleCount * MemoryLayout<Int16>.size) & ~1
            let offset = detector.preRollByteOffset(
                ringStartSample: bargeInRingStartSample,
                availableBytes: evenAvailable
            )
            if offset > 0 {
                if offset >= storage.count {
                    storage.removeAll(keepingCapacity: true)
                } else {
                    storage.removeFirst(offset)
                }
            }
        }
        let maxBytes = maxSamplesLimit * MemoryLayout<Int16>.size
        let evenBytes = min(storage.count, maxBytes) & ~1
        if storage.count > evenBytes {
            storage.removeLast(storage.count - evenBytes)
        }
        sampleCount = evenBytes / MemoryLayout<Int16>.size
        endpointCursor = sampleCount
        let confirmedSpeech = confirmedInterrupt && sampleCount > 0
        let promotedCandidate = (confirmedSpeech || !hasLiveCandidate)
            ? nil
            : detector.promotedCandidateState(sampleOffset: sampleCount)
        let inheritedFloor = detector.noiseFloor
        bargeInDetector = nil
        bargeInRingStartSample = 0
        onBargeInEvent = nil
        limitFired = false
        lastLevelReportUptime = 0
        endpoint = endpointConfig.map { rawCfg in
            var cfg = rawCfg
            cfg.initialNoiseFloor = max(cfg.initialNoiseFloor, min(cfg.maxNoiseFloor, inheritedFloor))
            return VoiceSpeechEndpoint(
                config: cfg,
                seededSpeechDetected: confirmedSpeech,
                initialSampleOffset: sampleCount,
                promotedCandidate: promotedCandidate
            )
        }
        self.onLimitReached = onLimitReached
        self.onAutoCommit = onAutoCommit
        self.onIdleTimeout = onIdleTimeout
        self.onSpeechDetected = onSpeechDetected
        self.onLevel = onLevel
        self.onEOTProbe = onEOTProbe
        self.onSpeechResumed = onSpeechResumed
        let notifyConfirmedSpeech = confirmedSpeech ? onSpeechDetected : nil
        lock.unlock()
        notifyConfirmedSpeech?(true)
        return true
    }

    func discard() {
        lock.lock()
        defer { lock.unlock() }
        resetLocked()
    }

    // MARK: - Deterministic mono extraction & resampling

    /// Extracts finite, clamped `[-1, 1]` mono Float32 samples from Float32, Int16, or Int32 buffers.
    /// On multi-channel devices, picks the highest-energy channel with 1.5x hysteresis so anti-phase
    /// pairs or sparse multi-input interfaces never collapse to zero.
    private func extractCleanMonoLocked(from buffer: AVAudioPCMBuffer) -> [Float] {
        let frames = Int(buffer.frameLength)
        let fmt = buffer.format
        let channels = Int(fmt.channelCount)
        guard frames > 0, channels > 0 else { return [] }

        var perChannel: [[Float]] = Array(repeating: [Float](repeating: 0, count: frames), count: channels)

        switch fmt.commonFormat {
        case .pcmFormatFloat32:
            guard let data = buffer.floatChannelData else { return [] }
            if fmt.isInterleaved {
                let src = data[0]
                for i in 0..<frames {
                    let base = i * channels
                    for ch in 0..<channels {
                        let v = src[base + ch]
                        perChannel[ch][i] = v.isFinite ? max(-1.0, min(1.0, v)) : 0.0
                    }
                }
            } else {
                for ch in 0..<channels {
                    let src = data[ch]
                    for i in 0..<frames {
                        let v = src[i]
                        perChannel[ch][i] = v.isFinite ? max(-1.0, min(1.0, v)) : 0.0
                    }
                }
            }
        case .pcmFormatInt16:
            guard let data = buffer.int16ChannelData else { return [] }
            let scale: Float = 1.0 / 32768.0
            if fmt.isInterleaved {
                let src = data[0]
                for i in 0..<frames {
                    let base = i * channels
                    for ch in 0..<channels {
                        perChannel[ch][i] = max(-1.0, min(1.0, Float(src[base + ch]) * scale))
                    }
                }
            } else {
                for ch in 0..<channels {
                    let src = data[ch]
                    for i in 0..<frames {
                        perChannel[ch][i] = max(-1.0, min(1.0, Float(src[i]) * scale))
                    }
                }
            }
        case .pcmFormatInt32:
            guard let data = buffer.int32ChannelData else { return [] }
            let scale: Float = 1.0 / 2_147_483_648.0
            if fmt.isInterleaved {
                let src = data[0]
                for i in 0..<frames {
                    let base = i * channels
                    for ch in 0..<channels {
                        perChannel[ch][i] = max(-1.0, min(1.0, Float(src[base + ch]) * scale))
                    }
                }
            } else {
                for ch in 0..<channels {
                    let src = data[ch]
                    for i in 0..<frames {
                        perChannel[ch][i] = max(-1.0, min(1.0, Float(src[i]) * scale))
                    }
                }
            }
        default:
            return []
        }

        if channels == 1 {
            selectedChannel = 0
            return perChannel[0]
        }

        var bestCh = 0
        var bestRMS = -1.0
        var rmsValues = [Double](repeating: 0.0, count: channels)
        for ch in 0..<channels {
            let r = Self.computeRMS(perChannel[ch])
            rmsValues[ch] = r
            if r > bestRMS {
                bestRMS = r
                bestCh = ch
            }
        }

        if let current = selectedChannel, current < channels {
            // Switch channel only if another channel is meaningfully stronger (1.5x hysteresis).
            if bestCh != current && bestRMS > max(1e-5, rmsValues[current] * 1.5) {
                selectedChannel = bestCh
            }
        } else {
            selectedChannel = bestCh
        }

        let chosen = min(selectedChannel ?? bestCh, channels - 1)
        return perChannel[chosen]
    }

    private func convertMonoToTargetLocked(_ mono: [Float], sampleRate: Double) -> Bool {
        let originalSamples = sampleCount
        if let monoFmt = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: sampleRate,
            channels: 1,
            interleaved: false
        ),
        let conv = ensureConverterLocked(for: monoFmt) {
            let maxInputChunk = 32_768
            let ratio = Self.targetSampleRate / sampleRate
            var offset = 0
            var failed = false
            while offset < mono.count && sampleCount < activeSampleLimitLocked {
                let chunkCount = min(maxInputChunk, mono.count - offset)
                let capFrames = AVAudioFrameCount(max(64, Int(ceil(Double(chunkCount) * ratio)) + 128))
                guard let inBuf = AVAudioPCMBuffer(pcmFormat: monoFmt, frameCapacity: AVAudioFrameCount(chunkCount)),
                      let dst = inBuf.floatChannelData?[0],
                      let outBuf = AVAudioPCMBuffer(pcmFormat: Self.targetFormat, frameCapacity: capFrames) else {
                    failed = true
                    break
                }
                inBuf.frameLength = AVAudioFrameCount(chunkCount)
                mono.withUnsafeBufferPointer { src in
                    if let base = src.baseAddress {
                        dst.update(from: base.advanced(by: offset), count: chunkCount)
                    }
                }
                var convErr: NSError?
                var supplied = false
                let status = conv.convert(to: outBuf, error: &convErr) { _, outStatus in
                    if supplied {
                        outStatus.pointee = .noDataNow
                        return nil
                    }
                    supplied = true
                    outStatus.pointee = .haveData
                    return inBuf
                }
                if status == .error {
                    failed = true
                    break
                }
                if outBuf.frameLength > 0 {
                    appendConvertedLocked(outBuf)
                }
                offset += chunkCount
            }
            if !failed {
                if offset < mono.count && bargeInDetector?.interrupted == true {
                    bargeInOverflowed = true
                }
                // Keep converter state intact even when a tiny fractional chunk yields 0 frames
                // while priming the FIR filter; never duplicate it via the fallback resampler.
                return true
            }
            // A later slice failed. Roll back this block before converting it in full.
            storage.removeLast((sampleCount - originalSamples) * MemoryLayout<Int16>.size)
            sampleCount = originalSamples
            converter?.reset()
            converter = nil
            converterInputRate = 0
        }

        // Deterministic boxcar-filtered linear fallback if AVAudioConverter failed.
        let exactOut = Double(mono.count) * (Self.targetSampleRate / sampleRate) + fallbackSampleRemainder
        let targetCount = Int(floor(exactOut + 1e-9))
        fallbackSampleRemainder = max(0.0, exactOut - Double(targetCount))
        guard targetCount > 0 else { return true }
        let fallback = Self.boxcarLinearResampleToInt16(
            mono,
            fromRate: sampleRate,
            toRate: Self.targetSampleRate,
            targetCount: targetCount
        )
        guard !fallback.isEmpty else { return false }
        appendInt16SamplesLocked(fallback)
        return true
    }

    static func boxcarLinearResampleToInt16(
        _ mono: [Float],
        fromRate: Double,
        toRate: Double,
        targetCount: Int? = nil
    ) -> [Int16] {
        guard !mono.isEmpty, fromRate.isFinite, fromRate > 0, toRate.isFinite, toRate > 0 else { return [] }
        let ratio = fromRate / toRate
        let outCount: Int
        if let targetCount {
            guard targetCount > 0 else { return [] }
            outCount = targetCount
        } else {
            outCount = max(1, Int((Double(mono.count) * (toRate / fromRate)).rounded()))
        }
        let halfWindow = ratio > 1.0 ? max(1, Int(floor(ratio * 0.5))) : 0
        var out = [Int16](repeating: 0, count: outCount)
        let lastIdx = mono.count - 1
        for i in 0..<outCount {
            let center = min(Double(lastIdx), Double(i) * ratio)
            let sample: Double
            if halfWindow > 0 {
                let lo = max(0, Int(floor(center)) - halfWindow)
                let hi = min(lastIdx, Int(ceil(center)) + halfWindow)
                var sum = 0.0
                for j in lo...hi { sum += Double(mono[j]) }
                sample = sum / Double(hi - lo + 1)
            } else {
                let idx = min(lastIdx, Int(floor(center)))
                let next = min(lastIdx, idx + 1)
                let frac = center - Double(idx)
                sample = Double(mono[idx]) * (1.0 - frac) + Double(mono[next]) * frac
            }
            let clamped = max(-1.0, min(1.0, sample))
            out[i] = Int16(max(-32768.0, min(32767.0, (clamped * 32767.0).rounded())))
        }
        return out
    }

    static func computeRMS(_ samples: [Float]) -> Double {
        guard !samples.isEmpty else { return 0.0 }
        var sumSq = 0.0
        for s in samples {
            let d = Double(s)
            sumSq += d * d
        }
        let val = sqrt(sumSq / Double(samples.count))
        return val.isFinite ? val : 0.0
    }

    private func ensureConverterLocked(for monoFormat: AVAudioFormat) -> AVAudioConverter? {
        if let existing = converter, converterInputRate == monoFormat.sampleRate {
            return existing
        }
        guard let created = AVAudioConverter(from: monoFormat, to: Self.targetFormat) else {
            return nil
        }
        created.sampleRateConverterQuality = AVAudioQuality.high.rawValue
        converter = created
        converterInputRate = monoFormat.sampleRate
        return created
    }

    private var activeSampleLimitLocked: Int {
        if let bi = bargeInDetector, bi.interrupted {
            return min(maxSamplesLimit, bi.maxPostInterruptSamples)
        }
        return maxSamplesLimit
    }

    private func flushConverterLocked() {
        guard let conv = converter, sampleCount < activeSampleLimitLocked else { return }
        guard let flushBuf = AVAudioPCMBuffer(pcmFormat: Self.targetFormat, frameCapacity: 4096) else { return }
        for _ in 0..<16 {
            guard sampleCount < activeSampleLimitLocked else { break }
            flushBuf.frameLength = 0
            var convErr: NSError?
            let status = conv.convert(to: flushBuf, error: &convErr) { _, outStatus in
                outStatus.pointee = .endOfStream
                return nil
            }
            if status != .error, flushBuf.frameLength > 0 {
                appendConvertedLocked(flushBuf)
            }
            if status == .endOfStream || status == .error || flushBuf.frameLength == 0 {
                break
            }
        }
    }

    private func appendConvertedLocked(_ outBuf: AVAudioPCMBuffer) {
        let produced = Int(outBuf.frameLength)
        guard produced > 0, let ptr = outBuf.int16ChannelData?[0] else { return }
        let remaining = activeSampleLimitLocked - sampleCount
        if produced > remaining && bargeInDetector?.interrupted == true {
            bargeInOverflowed = true
        }
        let take = min(produced, remaining)
        guard take > 0 else { return }
        storage.append(UnsafeRawPointer(ptr).assumingMemoryBound(to: UInt8.self),
                       count: take * MemoryLayout<Int16>.size)
        sampleCount += take
    }

    private func appendInt16SamplesLocked(_ samples: [Int16]) {
        let remaining = activeSampleLimitLocked - sampleCount
        if samples.count > remaining && bargeInDetector?.interrupted == true {
            bargeInOverflowed = true
        }
        let take = min(samples.count, remaining)
        guard take > 0 else { return }
        samples.withUnsafeBufferPointer { buf in
            guard let base = buf.baseAddress else { return }
            storage.append(UnsafeRawPointer(base).assumingMemoryBound(to: UInt8.self),
                           count: take * MemoryLayout<Int16>.size)
        }
        sampleCount += take
    }

    private func resetLocked() {
        storage.removeAll(keepingCapacity: false)
        sampleCount = 0
        converter?.reset()
        converter = nil
        converterInputRate = 0
        fallbackSampleRemainder = 0
        selectedChannel = nil
        endpoint = nil
        bargeInDetector = nil
        endpointCursor = 0
        bargeInRingStartSample = 0
        bargeInOverflowed = false
        limitFired = false
        onLimitReached = nil
        onAutoCommit = nil
        onIdleTimeout = nil
        onSpeechDetected = nil
        onLevel = nil
        onBargeInEvent = nil
        onEOTProbe = nil
        onSpeechResumed = nil
        lastLevelReportUptime = 0
    }
}

/// Callback bundle passed when starting live voice microphone capture.
struct VoiceCaptureCallbacks {
    var onLimitReached: @MainActor () -> Void
    var onAutoCommit: (@MainActor (Int) -> Void)?
    var onIdleTimeout: (@MainActor () -> Void)?
    var onSpeechDetected: (@MainActor (Bool) -> Void)?
    var onLevel: (@MainActor (Double) -> Void)?
    var requireAEC: Bool = false
    var bargeInConfig: VoiceBargeInDetector.Config?
    var onBargeInEvent: (@MainActor (VoiceBargeInDetector.Event) -> Void)?
    var smartTurnProbeDuration: Double = 0.0
    var onEOTProbe: (@MainActor (Double, Int) -> Void)?
    var onSpeechResumed: (@MainActor (Int) -> Void)?
}

/// Testable microphone capture seam for Charoite Voice.
@MainActor
protocol VoiceAudioCapturing: AnyObject {
    var isCapturing: Bool { get }
    var aecEnabled: Bool { get }
    var hasActiveBargeInSpeechCandidate: Bool { get }
    var hasConfirmedBargeInInterrupt: Bool { get }
    func start(onLimitReached: @escaping @MainActor () -> Void) throws
    func start(callbacks: VoiceCaptureCallbacks) throws
    func promoteToRecording(callbacks: VoiceCaptureCallbacks) -> Bool
    func stopAndTakePCM() -> Data
    func stopAndTakePCM(fromSample: Int) -> Data
    func stopAndTakePCMIfSpeechRevisionMatches(_ expectedRevision: Int) -> Data?
    func snapshotRecentPCM(maxSeconds: Double) -> Data
    func extendCurrentPause(forRevision revision: Int)
    func currentTrimmedStartSample() -> Int
    func stopAndDiscard()
}

extension VoiceAudioCapturing {
    var aecEnabled: Bool { true }
    var hasActiveBargeInSpeechCandidate: Bool { false }
    var hasConfirmedBargeInInterrupt: Bool { false }

    func start(callbacks: VoiceCaptureCallbacks) throws {
        try start(onLimitReached: callbacks.onLimitReached)
    }

    func promoteToRecording(callbacks: VoiceCaptureCallbacks) -> Bool {
        _ = callbacks
        return false
    }

    func stopAndTakePCM(fromSample: Int) -> Data {
        _ = fromSample
        return stopAndTakePCM()
    }

    func stopAndTakePCMIfSpeechRevisionMatches(_ expectedRevision: Int) -> Data? {
        _ = expectedRevision
        return nil
    }

    func snapshotRecentPCM(maxSeconds: Double) -> Data {
        _ = maxSeconds
        return Data()
    }

    func extendCurrentPause(forRevision revision: Int) { _ = revision }

    func currentTrimmedStartSample() -> Int { 0 }
}

#endif
