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

/// In-memory `AVAudioConverter` pipeline with anti-aliasing filter:
/// converts arbitrary linear PCM buffers -> mono Int16 little-endian @ 16000 Hz, capped at 30s.
/// Never writes audio to disk.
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
    private var converterInputFormat: AVAudioFormat?
    private var limitFired = false
    private var onLimitReached: (@Sendable () -> Void)?

    init(maxSamples: Int = VoicePCMBuffer.maxSamples, onLimitReached: (@Sendable () -> Void)? = nil) {
        self.maxSamplesLimit = max(1, maxSamples)
        self.onLimitReached = onLimitReached
    }

    /// Converts an `AVAudioPCMBuffer` via reusable `AVAudioConverter` (with high-quality SRC anti-aliasing)
    /// to mono 16 kHz s16le in memory and appends up to the 30s cap.
    func append(buffer: AVAudioPCMBuffer) {
        let frames = Int(buffer.frameLength)
        let format = buffer.format
        guard frames > 0, format.sampleRate.isFinite, format.sampleRate > 0, format.channelCount > 0 else { return }

        let safeInput = Self.sanitizeFloat32IfNeeded(buffer)
        var notifyLimit: (@Sendable () -> Void)?

        lock.lock()
        if sampleCount < maxSamplesLimit, let conv = ensureConverterLocked(for: safeInput.format) {
            let ratio = Self.targetSampleRate / safeInput.format.sampleRate
            let capFrames = AVAudioFrameCount(max(64, Int(ceil(Double(frames) * ratio)) + 64))
            if let outBuf = AVAudioPCMBuffer(pcmFormat: Self.targetFormat, frameCapacity: capFrames) {
                var convErr: NSError?
                var supplied = false
                let status = conv.convert(to: outBuf, error: &convErr) { _, outStatus in
                    if supplied {
                        outStatus.pointee = .noDataNow
                        return nil
                    }
                    supplied = true
                    outStatus.pointee = .haveData
                    return safeInput
                }
                if status != .error, outBuf.frameLength > 0 {
                    appendConvertedLocked(outBuf)
                }
            }
            if sampleCount >= maxSamplesLimit && !limitFired {
                limitFired = true
                notifyLimit = onLimitReached
                onLimitReached = nil
            }
        }
        lock.unlock()

        notifyLimit?()
    }

    /// Flushes remaining anti-aliasing filter samples, resets state, and returns accumulated s16le bytes.
    func takeDataAndReset() -> Data {
        lock.lock()
        defer { lock.unlock() }
        flushConverterLocked()
        let out = storage
        resetLocked()
        return out
    }

    func discard() {
        lock.lock()
        defer { lock.unlock() }
        resetLocked()
    }

    private func ensureConverterLocked(for inputFormat: AVAudioFormat) -> AVAudioConverter? {
        if let existing = converter, converterInputFormat == inputFormat {
            return existing
        }
        guard let created = AVAudioConverter(from: inputFormat, to: Self.targetFormat) else {
            return nil
        }
        created.sampleRateConverterQuality = AVAudioQuality.high.rawValue
        created.downmix = inputFormat.channelCount > 1
        converter = created
        converterInputFormat = inputFormat
        return created
    }

    private func flushConverterLocked() {
        guard let conv = converter, sampleCount < maxSamplesLimit else { return }
        guard let flushBuf = AVAudioPCMBuffer(pcmFormat: Self.targetFormat, frameCapacity: 512) else { return }
        for _ in 0..<4 {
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
        // Both supported macOS architectures use little-endian PCM. Copy one frame block per tap.
        storage.append(UnsafeRawPointer(ptr).assumingMemoryBound(to: UInt8.self),
                       count: take * MemoryLayout<Int16>.size)
        sampleCount += take
    }

    private func resetLocked() {
        storage.removeAll(keepingCapacity: false)
        sampleCount = 0
        converter?.reset()
        converter = nil
        converterInputFormat = nil
        limitFired = false
        onLimitReached = nil
    }

    /// Prevents NaN/Inf in Float32 input from poisoning AVAudioConverter's FIR filter state.
    private static func sanitizeFloat32IfNeeded(_ buffer: AVAudioPCMBuffer) -> AVAudioPCMBuffer {
        let fmt = buffer.format
        guard fmt.commonFormat == .pcmFormatFloat32, let ptr = buffer.floatChannelData else {
            return buffer
        }
        let frames = Int(buffer.frameLength)
        let channels = Int(fmt.channelCount)
        let interleaved = fmt.isInterleaved

        var needsCopy = false
        if interleaved {
            let total = frames * channels
            let src = ptr[0]
            for i in 0..<total where !src[i].isFinite || src[i] < -1.0 || src[i] > 1.0 {
                needsCopy = true
                break
            }
        } else {
            outer: for ch in 0..<channels {
                let src = ptr[ch]
                for i in 0..<frames where !src[i].isFinite || src[i] < -1.0 || src[i] > 1.0 {
                    needsCopy = true
                    break outer
                }
            }
        }
        guard needsCopy,
              let clean = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: buffer.frameLength),
              let dst = clean.floatChannelData else {
            return buffer
        }
        clean.frameLength = buffer.frameLength
        if interleaved {
            let total = frames * channels
            let src = ptr[0]
            let out = dst[0]
            for i in 0..<total {
                let v = src[i]
                out[i] = v.isFinite ? max(-1.0, min(1.0, v)) : 0.0
            }
        } else {
            for ch in 0..<channels {
                let src = ptr[ch]
                let out = dst[ch]
                for i in 0..<frames {
                    let v = src[i]
                    out[i] = v.isFinite ? max(-1.0, min(1.0, v)) : 0.0
                }
            }
        }
        return clean
    }
}

/// Testable microphone capture seam for Charoite Voice.
@MainActor
protocol VoiceAudioCapturing: AnyObject {
    var isCapturing: Bool { get }
    func start(onLimitReached: @escaping @MainActor () -> Void) throws
    func stopAndTakePCM() -> Data
    func stopAndDiscard()
}

/// Real macOS `AVAudioEngine` microphone capture with mandatory VoiceProcessingIO AEC.
@MainActor
final class AVEngineVoiceAudioCapture: VoiceAudioCapturing {
    private var engine: AVAudioEngine?
    private var pcmBuffer: VoicePCMBuffer?
    private var tapInstalled = false
    private(set) var isCapturing = false

    func start(onLimitReached: @escaping @MainActor () -> Void) throws {
        stopAndDiscard()

        let engine = AVAudioEngine()
        let input = engine.inputNode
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

        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate.isFinite, format.sampleRate > 0, format.channelCount > 0 else {
            engine.stop()
            engine.reset()
            throw VoiceAudioCaptureError.invalidInputFormat
        }

        let accumulator = VoicePCMBuffer {
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    onLimitReached()
                }
            }
        }

        input.installTap(onBus: 0, bufferSize: 4096, format: format) { buffer, _ in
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
        teardownEngine()
        let data = pcmBuffer?.takeDataAndReset() ?? Data()
        pcmBuffer = nil
        return data
    }

    func stopAndDiscard() {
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
