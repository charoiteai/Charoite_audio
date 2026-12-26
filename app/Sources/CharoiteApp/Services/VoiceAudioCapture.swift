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

/// Pure, deterministic streaming Voice Activity / End-of-Turn detector over 16 kHz PCM chunks.
///
/// Tracks an adaptive room noise floor (fast drop, slow capped rise on non-speech frames),
/// detects speech onset with hysteresis, keeps a pre-roll start sample so the opening syllable
/// is never clipped, commits automatically after sustained post-speech silence, and signals
/// `idleTimeout` if no speech arrives within the listen window.
struct VoiceSpeechEndpoint: Equatable {
    enum Event: Equatable {
        case none
        case speechStarted
        case speechCancelled
        case commit(startSample: Int)
        case idleTimeout
    }

    struct Config: Equatable {
        var sampleRate: Double = VoicePCMBuffer.targetSampleRate
        var initialNoiseFloor: Double = 0.004
        var maxNoiseFloor: Double = 0.035
        var minOnsetThreshold: Double = 0.012
        var minHoldThreshold: Double = 0.008
        var onsetMultiplier: Double = 2.6
        var holdMultiplier: Double = 1.8
        var onsetDuration: Double = 0.10
        var steadyNoiseDuration: Double = 1.0
        // A softened initial consonant can leave only 110 ms of the vowel above threshold.
        // Require one 10 ms frame beyond a single 100 ms impulse.
        var minSpeechDuration: Double = 0.11
        var onsetGapTolerance: Double = 0.09
        var silenceCommitDuration: Double = 1.15
        var preRollDuration: Double = 0.35
        var idleTimeoutDuration: Double = 25.0
        var ignoreInitialDuration: Double = 0.0
    }

    let config: Config
    private(set) var noiseFloor: Double
    private(set) var speechDetected: Bool = false
    private(set) var speechOnsetSample: Int?
    private(set) var totalSamples: Int = 0

    private var candidateSpeechSamples: Int = 0
    private var candidateStartSample: Int?
    private var candidateGapSamples: Int = 0
    private var candidatePeak: Double = 0
    private var candidateMinimum: Double = 0
    private var confirmedSpeechSamples: Int = 0
    private var trailingSilenceSamples: Int = 0
    private var finished: Bool = false

    init(config: Config = Config()) {
        self.config = config
        self.noiseFloor = max(0.001, min(config.maxNoiseFloor, config.initialNoiseFloor))
    }

    var onsetThreshold: Double {
        max(config.minOnsetThreshold, noiseFloor * config.onsetMultiplier)
    }

    var holdThreshold: Double {
        max(config.minHoldThreshold, noiseFloor * config.holdMultiplier)
    }

    /// Suggested buffer start sample preserving pre-roll before speech onset (0 if no onset yet).
    var trimmedStartSample: Int {
        guard let onset = speechOnsetSample else { return 0 }
        let preRoll = Int(config.preRollDuration * config.sampleRate)
        return max(0, onset - preRoll)
    }

    mutating func ingest(rms rawRMS: Double, sampleCount: Int) -> Event {
        guard !finished, sampleCount > 0 else { return .none }
        let chunkStart = totalSamples
        totalSamples += sampleCount

        let rms = rawRMS.isFinite ? max(0.0, min(1.0, rawRMS)) : 0.0
        let ignoreSamples = Int(config.ignoreInitialDuration * config.sampleRate)
        if totalSamples <= ignoreSamples {
            adaptNoiseFloor(rms: rms)
            return .none
        }

        let gapLimit = max(0, Int(config.onsetGapTolerance * config.sampleRate))
        if !speechDetected {
            let idleLimit = Int(config.idleTimeoutDuration * config.sampleRate)
            if idleLimit > 0 && totalSamples >= idleLimit {
                finished = true
                return .idleTimeout
            }
            let needed = max(1, Int(config.onsetDuration * config.sampleRate))
            if rms >= (candidateStartSample == nil ? onsetThreshold : holdThreshold) {
                if candidateStartSample == nil {
                    candidateStartSample = chunkStart
                    candidateMinimum = rms
                    candidatePeak = rms
                }
                candidateMinimum = min(candidateMinimum, rms)
                candidatePeak = max(candidatePeak, rms)
                candidateGapSamples = 0
                candidateSpeechSamples += sampleCount
                guard candidateSpeechSamples >= needed else { return .none }
                // A quiet vowel can be as steady as background over the first 100 ms.
                // Keep the onset until we hear modulation, a pause or sustained noise.
                let continuous = totalSamples - (candidateStartSample ?? chunkStart) == candidateSpeechSamples
                if continuous && candidatePeak <= config.maxNoiseFloor && candidatePeak < 1.5 * candidateMinimum {
                    if candidateSpeechSamples >= Int(config.steadyNoiseDuration * config.sampleRate) {
                        noiseFloor = max(noiseFloor, candidateMinimum)
                        candidateSpeechSamples = 0
                        candidateStartSample = nil
                    }
                    return .none
                }
                return startSpeech(through: totalSamples, gapLimit: gapLimit)
            }
            if candidateSpeechSamples >= needed,
               candidateSpeechSamples >= Int(config.minSpeechDuration * config.sampleRate) {
                // A short quiet word ended before it could be classified as steady noise.
                return startSpeech(through: chunkStart, gapLimit: gapLimit)
            }
            if candidateSpeechSamples > 0 {
                candidateGapSamples += sampleCount
                if candidateGapSamples <= gapLimit { return .none }
                candidateSpeechSamples = 0
                candidateStartSample = nil
                candidateGapSamples = 0
            }
            adaptNoiseFloor(rms: rms)
            return .none
        }

        // Speech already active.
        if rms >= holdThreshold {
            if trailingSilenceSamples <= gapLimit { confirmedSpeechSamples += trailingSilenceSamples }
            confirmedSpeechSamples += sampleCount
            trailingSilenceSamples = 0
            return .none
        }

        trailingSilenceSamples += sampleCount
        let minSpeech = Int(config.minSpeechDuration * config.sampleRate)
        let commitSilence = max(1, Int(config.silenceCommitDuration * config.sampleRate))
        if trailingSilenceSamples >= commitSilence {
            if confirmedSpeechSamples >= minSpeech {
                finished = true
                return .commit(startSample: trimmedStartSample)
            }
            // Short noise burst (onsetDuration ..< minSpeechDuration): reset speech state
            // so the detector never wedges in `speechDetected = true` until the 30s cap.
            speechDetected = false
            speechOnsetSample = nil
            candidateSpeechSamples = 0
            candidateStartSample = nil
            candidateGapSamples = 0
            confirmedSpeechSamples = 0
            trailingSilenceSamples = 0
            let idleLimit = Int(config.idleTimeoutDuration * config.sampleRate)
            if idleLimit > 0 && totalSamples >= idleLimit {
                finished = true
                return .idleTimeout
            }
            return .speechCancelled
        }
        return .none
    }

    private mutating func startSpeech(through end: Int, gapLimit: Int) -> Event {
        let onset = candidateStartSample ?? (end - candidateSpeechSamples)
        speechDetected = true
        speechOnsetSample = onset
        // Count a short gap between syllables only after speech resumes.
        confirmedSpeechSamples = candidateSpeechSamples + min(gapLimit, end - onset - candidateSpeechSamples)
        trailingSilenceSamples = totalSamples - end
        return .speechStarted
    }

    private mutating func adaptNoiseFloor(rms: Double) {
        if rms < noiseFloor {
            noiseFloor += (rms - noiseFloor) * 0.20
        } else {
            noiseFloor += (rms - noiseFloor) * 0.015
        }
        noiseFloor = max(0.001, min(config.maxNoiseFloor, noiseFloor))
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
    private var limitFired = false
    private var onLimitReached: (@Sendable () -> Void)?
    private var onAutoCommit: (@Sendable (Int) -> Void)?
    private var onIdleTimeout: (@Sendable () -> Void)?
    private var onSpeechDetected: (@Sendable (Bool) -> Void)?
    private var onLevel: (@Sendable (Double) -> Void)?
    private var onBargeInEvent: (@Sendable (VoiceBargeInDetector.Event) -> Void)?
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
        onBargeInEvent: (@Sendable (VoiceBargeInDetector.Event) -> Void)? = nil
    ) {
        self.maxSamplesLimit = max(1, maxSamples)
        self.endpoint = endpointConfig.map { VoiceSpeechEndpoint(config: $0) }
        self.bargeInDetector = bargeInConfig.map { VoiceBargeInDetector(config: $0) }
        self.onLimitReached = onLimitReached
        self.onAutoCommit = onAutoCommit
        self.onIdleTimeout = onIdleTimeout
        self.onSpeechDetected = onSpeechDetected
        self.onLevel = onLevel
        self.onBargeInEvent = onBargeInEvent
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

        lock.lock()
        if sampleCount < maxSamplesLimit {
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
                    let event = bi.ingestInt16Stream(storage: &storage, sampleCount: &sampleCount, cursor: &endpointCursor)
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
                    case .speechCancelled:
                        if let cb = onSpeechDetected {
                            notifySpeech = (cb, false)
                        }
                    case .commit(let startSample):
                        if let cb = onAutoCommit {
                            notifyCommit = (cb, startSample)
                            onAutoCommit = nil
                            onIdleTimeout = nil
                        }
                    case .idleTimeout:
                        if let cb = onIdleTimeout {
                            notifyIdle = (cb)
                            onAutoCommit = nil
                            onIdleTimeout = nil
                        }
                    }
                }
            }
            if sampleCount >= maxSamplesLimit && !limitFired {
                limitFired = true
                notifyLimit = onLimitReached
                onLimitReached = nil
                onAutoCommit = nil
                onIdleTimeout = nil
            }
        }
        lock.unlock()

        if let (cb, lvl) = notifyLevel { cb(lvl) }
        if let (cb, event) = notifyBargeIn {
            cb(event)
            if case .interrupt = event {
                return
            }
        }
        if let (cb, active) = notifySpeech { cb(active) }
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
                case .speechStarted, .speechCancelled: change = event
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

    /// Flushes converter and returns s16le bytes starting at `fromSample` (clamped safely to buffer bounds).
    func takeDataAndReset(fromSample: Int) -> Data {
        lock.lock()
        defer { lock.unlock() }
        flushConverterLocked()
        let out: Data
        let safeStart = max(0, fromSample)
        let byteOffset = safeStart * MemoryLayout<Int16>.size
        if byteOffset > 0 && byteOffset < storage.count {
            out = Data(storage.dropFirst(byteOffset))
        } else {
            out = storage
        }
        resetLocked()
        return out
    }

    /// Current VAD-suggested start sample (with pre-roll) if speech was detected, otherwise 0.
    func currentTrimmedStartSample() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return endpoint?.speechDetected == true ? (endpoint?.trimmedStartSample ?? 0) : 0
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
            while offset < mono.count && sampleCount < maxSamplesLimit {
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

    private func flushConverterLocked() {
        guard let conv = converter, sampleCount < maxSamplesLimit else { return }
        guard let flushBuf = AVAudioPCMBuffer(pcmFormat: Self.targetFormat, frameCapacity: 4096) else { return }
        for _ in 0..<16 {
            guard sampleCount < maxSamplesLimit else { break }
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
        let take = min(produced, maxSamplesLimit - sampleCount)
        guard take > 0 else { return }
        storage.append(UnsafeRawPointer(ptr).assumingMemoryBound(to: UInt8.self),
                       count: take * MemoryLayout<Int16>.size)
        sampleCount += take
    }

    private func appendInt16SamplesLocked(_ samples: [Int16]) {
        let take = min(samples.count, maxSamplesLimit - sampleCount)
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
        limitFired = false
        onLimitReached = nil
        onAutoCommit = nil
        onIdleTimeout = nil
        onSpeechDetected = nil
        onLevel = nil
        onBargeInEvent = nil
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
}

/// Testable microphone capture seam for Charoite Voice.
@MainActor
protocol VoiceAudioCapturing: AnyObject {
    var isCapturing: Bool { get }
    var aecEnabled: Bool { get }
    func start(onLimitReached: @escaping @MainActor () -> Void) throws
    func start(callbacks: VoiceCaptureCallbacks) throws
    func stopAndTakePCM() -> Data
    func stopAndTakePCM(fromSample: Int) -> Data
    func currentTrimmedStartSample() -> Int
    func stopAndDiscard()
}

extension VoiceAudioCapturing {
    var aecEnabled: Bool { true }

    func start(callbacks: VoiceCaptureCallbacks) throws {
        try start(onLimitReached: callbacks.onLimitReached)
    }

    func stopAndTakePCM(fromSample: Int) -> Data {
        _ = fromSample
        return stopAndTakePCM()
    }

    func currentTrimmedStartSample() -> Int { 0 }
}

/// Real macOS `AVAudioEngine` microphone capture:
/// - Prefers hardware VoiceProcessingIO AEC.
/// - If VoiceProcessingIO fails or is unavailable on the current microphone, discards that
///   engine cleanly and falls back to a fresh `AVAudioEngine` without VoiceProcessingIO
///   (`aecEnabled == false`), because the microphone stays closed during assistant speech.
@MainActor
final class AVEngineVoiceAudioCapture: VoiceAudioCapturing {
    private var engine: AVAudioEngine?
    private var pcmBuffer: VoicePCMBuffer?
    private var tapInstalled = false
    private var captureToken: UInt64 = 0
    private(set) var isCapturing = false
    private(set) var aecEnabled = false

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

        var epConfig: VoiceSpeechEndpoint.Config?
        if enableEndpoint {
            var cfg = VoiceSpeechEndpoint.Config()
            // Ignore the first 150 ms without AEC to avoid catching any residual audio tail.
            cfg.ignoreInitialDuration = useVoiceProcessing ? 0.05 : 0.15
            epConfig = cfg
        }

        let accumulator = VoicePCMBuffer(
            endpointConfig: callbacks.bargeInConfig == nil ? epConfig : nil,
            bargeInConfig: callbacks.bargeInConfig,
            onLimitReached: { [weak self] in
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        guard let self, self.captureToken == token, self.isCapturing else { return }
                        callbacks.onLimitReached()
                    }
                }
            },
            onAutoCommit: callbacks.onAutoCommit.map { cb -> (@Sendable (Int) -> Void) in
                { [weak self] startSample in
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            guard let self, self.captureToken == token, self.isCapturing else { return }
                            cb(startSample)
                        }
                    }
                }
            },
            onIdleTimeout: callbacks.onIdleTimeout.map { cb -> (@Sendable () -> Void) in
                { [weak self] in
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            guard let self, self.captureToken == token, self.isCapturing else { return }
                            cb()
                        }
                    }
                }
            },
            onSpeechDetected: callbacks.onSpeechDetected.map { cb -> (@Sendable (Bool) -> Void) in
                { [weak self] active in
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            guard let self, self.captureToken == token, self.isCapturing else { return }
                            cb(active)
                        }
                    }
                }
            },
            onLevel: callbacks.onLevel.map { cb -> (@Sendable (Double) -> Void) in
                { [weak self] level in
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            guard let self, self.captureToken == token, self.isCapturing else { return }
                            cb(level)
                        }
                    }
                }
            },
            onBargeInEvent: callbacks.onBargeInEvent.map { cb -> (@Sendable (VoiceBargeInDetector.Event) -> Void) in
                { [weak self] event in
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            guard let self, self.captureToken == token, self.isCapturing else { return }
                            cb(event)
                        }
                    }
                }
            }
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
}

#endif
