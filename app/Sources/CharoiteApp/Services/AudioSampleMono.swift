import CoreAudio
import CoreMedia
import Foundation

/// Декодер входящего `CMSampleBuffer` / `AudioBufferList` в моно `s16le` (`[Int16]`)
/// строго по его `AudioStreamBasicDescription`.
///
/// Единая точка разбора `ASBD` для `SystemAudioCapture.Sink` (№1217):
/// валидирует частоту, флаги, раскладку и границы буферов; неподдерживаемый
/// или усечённый формат честно отклоняет (`.unsupported`), вместо того чтобы
/// молча читать `Int16` как `Float32`.
enum AudioSampleMono {

    enum SampleEncoding: Equatable {
        case float32
        case int16
        case int24Packed                   // 3 байта/сэмпл, little-endian signed
        case int24In32(alignedHigh: Bool)  // 4 байта/сэмпл, 24 значимых бита
        case int32

        var bytesPerSample: Int {
            switch self {
            case .int16: return 2
            case .int24Packed: return 3
            case .float32, .int24In32, .int32: return 4
            }
        }

        var shortLabel: String {
            switch self {
            case .float32: return "f32"
            case .int16: return "s16"
            case .int24Packed: return "s24p"
            case .int24In32(let high): return high ? "s24h" : "s24l"
            case .int32: return "s32"
            }
        }
    }

    struct Format: Equatable {
        let sampleRate: Int
        let channels: Int
        let encoding: SampleEncoding
        let nonInterleaved: Bool
        /// Шаг одного кадра в байтах внутри буфера (`mBytesPerFrame`).
        let bytesPerFrame: Int

        var label: String {
            let layout = channels == 1 ? "" : (nonInterleaved ? " ni" : " ilv")
            return "\(encoding.shortLabel) \(channels)к\(layout)"
        }
    }

    enum DecodeResult: Equatable {
        case pcm(samples: [Int16], format: Format)
        case empty
        case unsupported(String)
    }

    struct FormatError: Error, Equatable {
        let message: String
    }

    private static let maxChannels = 64
    private static let maxSampleRate: Double = 1_000_000

    /// Единственная точка входа для `CMSampleBuffer` из ScreenCaptureKit.
    static func decode(_ sb: CMSampleBuffer) -> DecodeResult {
        guard sb.isValid else { return .unsupported("невалидный CMSampleBuffer") }
        guard let desc = sb.formatDescription?.audioStreamBasicDescription else {
            return .unsupported("нет AudioStreamBasicDescription")
        }
        let format: Format
        switch parseFormat(desc) {
        case .success(let parsed):
            format = parsed
        case .failure(let reason):
            return .unsupported(reason.message)
        }
        let numSamples = sb.numSamples
        if numSamples == 0 { return .empty }
        if numSamples < 0 { return .unsupported("отрицательный numSamples=\(numSamples)") }
        do {
            return try sb.withAudioBufferList { list, _ in
                decode(bufferList: list, format: format, expectedFrames: numSamples)
            }
        } catch {
            return .unsupported("ошибка чтения AudioBufferList: \(error.localizedDescription)")
        }
    }

    /// Разобрать и провалидировать `AudioStreamBasicDescription`.
    static func parseFormat(_ desc: AudioStreamBasicDescription) -> Result<Format, FormatError> {
        guard desc.mFormatID == kAudioFormatLinearPCM else {
            return .failure(FormatError(message: "не LinearPCM (\(describe(desc)))"))
        }
        guard desc.mSampleRate.isFinite, desc.mSampleRate >= 1, desc.mSampleRate <= maxSampleRate else {
            return .failure(FormatError(message: "невалидная частота (\(describe(desc)))"))
        }
        let rate = Int(desc.mSampleRate.rounded())
        let channels = Int(desc.mChannelsPerFrame)
        guard channels > 0, channels <= maxChannels else {
            return .failure(FormatError(message: "невалидное число каналов (\(describe(desc)))"))
        }
        guard desc.mFramesPerPacket == 1 else {
            return .failure(FormatError(message: "mFramesPerPacket != 1 (\(describe(desc)))"))
        }
        let flags = desc.mFormatFlags
        guard (flags & kAudioFormatFlagIsBigEndian) == 0 else {
            return .failure(FormatError(message: "big-endian не поддерживается (\(describe(desc)))"))
        }
        guard (flags & kLinearPCMFormatFlagsSampleFractionMask) == 0 else {
            return .failure(FormatError(message: "fixed-point не поддерживается (\(describe(desc)))"))
        }
        let isFloat = (flags & kAudioFormatFlagIsFloat) != 0
        let isSigned = (flags & kAudioFormatFlagIsSignedInteger) != 0
        guard isFloat != isSigned else {
            return .failure(FormatError(message: "неподдерживаемый тип сэмпла (\(describe(desc)))"))
        }
        let isNonInterleaved = (flags & kAudioFormatFlagIsNonInterleaved) != 0
        let isAlignedHigh = (flags & kAudioFormatFlagIsAlignedHigh) != 0
        let bpf = Int(desc.mBytesPerFrame)
        guard bpf > 0 else {
            return .failure(FormatError(message: "mBytesPerFrame == 0 (\(describe(desc)))"))
        }
        if desc.mBytesPerPacket != 0 && desc.mBytesPerPacket != desc.mBytesPerFrame {
            return .failure(FormatError(message: "mBytesPerPacket != mBytesPerFrame (\(describe(desc)))"))
        }
        let containerBytes: Int
        if isNonInterleaved || channels == 1 {
            containerBytes = bpf
        } else {
            guard bpf % channels == 0 else {
                return .failure(FormatError(message: "mBytesPerFrame не кратен каналам (\(describe(desc)))"))
            }
            containerBytes = bpf / channels
        }
        guard let encoding = resolveEncoding(
            isFloat: isFloat,
            bits: desc.mBitsPerChannel,
            containerBytes: containerBytes,
            alignedHigh: isAlignedHigh
        ) else {
            return .failure(FormatError(message: "неподдерживаемая разрядность (\(describe(desc)))"))
        }
        return .success(Format(
            sampleRate: rate,
            channels: channels,
            encoding: encoding,
            nonInterleaved: isNonInterleaved,
            bytesPerFrame: bpf))
    }

    /// Декодировать `AudioBufferList` с разбором `ASBD` (прямой шов для тестов).
    static func decode(
        bufferList: UnsafeMutableAudioBufferListPointer,
        asbd: AudioStreamBasicDescription,
        expectedFrames: Int? = nil
    ) -> DecodeResult {
        switch parseFormat(asbd) {
        case .success(let format):
            return decode(bufferList: bufferList, format: format, expectedFrames: expectedFrames)
        case .failure(let reason):
            return .unsupported(reason.message)
        }
    }

    static func decode(
        bufferList: UnsafeMutableAudioBufferListPointer,
        format: Format,
        expectedFrames: Int? = nil
    ) -> DecodeResult {
        if let expectedFrames {
            if expectedFrames == 0 { return .empty }
            if expectedFrames < 0 {
                return .unsupported("отрицательный expectedFrames=\(expectedFrames)")
            }
        }
        return withUnsafeTemporaryAllocation(of: UnsafeRawPointer.self, capacity: format.channels) { ptrs in
            guard let frames = resolveChannelPointers(
                bufferList: bufferList,
                format: format,
                expectedFrames: expectedFrames,
                into: ptrs
            ) else {
                return .unsupported("несогласованный AudioBufferList для \(format.label)")
            }
            if frames == 0 { return .empty }
            let samples = mixToMono(ptrs: UnsafeBufferPointer(ptrs), frames: frames, format: format)
            return .pcm(samples: samples, format: format)
        }
    }

    private static func resolveEncoding(
        isFloat: Bool,
        bits: UInt32,
        containerBytes: Int,
        alignedHigh: Bool
    ) -> SampleEncoding? {
        switch (isFloat, bits, containerBytes) {
        case (true, 32, 4): return .float32
        case (false, 16, 2): return .int16
        case (false, 24, 3): return .int24Packed
        case (false, 24, 4): return .int24In32(alignedHigh: alignedHigh)
        case (false, 32, 4): return .int32
        default: return nil
        }
    }

    /// Заполняет `ptrs` указателями каналов и проверяет границы `mDataByteSize` против `expectedFrames`.
    /// Возвращает `nil` при несогласованности раскладки, `mData == nil` или усечённом буфере.
    private static func resolveChannelPointers(
        bufferList: UnsafeMutableAudioBufferListPointer,
        format: Format,
        expectedFrames: Int?,
        into ptrs: UnsafeMutableBufferPointer<UnsafeRawPointer>
    ) -> Int? {
        let channels = format.channels
        let bpf = format.bytesPerFrame
        var written = 0
        let minAvail: Int

        if format.nonInterleaved || channels == 1 {
            guard bufferList.count == channels else { return nil }
            var avail = Int.max
            for ch in 0..<channels {
                let buf = bufferList[ch]
                guard buf.mNumberChannels == 1 else { return nil }
                let byteSize = Int(buf.mDataByteSize)
                if byteSize == 0 {
                    avail = 0
                    continue
                }
                guard let raw = buf.mData else { return nil }
                ptrs.initializeElement(at: written, to: UnsafeRawPointer(raw))
                written += 1
                avail = min(avail, byteSize / bpf)
            }
            minAvail = avail == Int.max ? 0 : avail
        } else {
            guard bufferList.count == 1 else { return nil }
            let buf = bufferList[0]
            guard Int(buf.mNumberChannels) == channels else { return nil }
            let byteSize = Int(buf.mDataByteSize)
            if byteSize == 0 {
                minAvail = 0
            } else {
                guard let raw = buf.mData else { return nil }
                minAvail = byteSize / bpf
                let sampleBytes = format.encoding.bytesPerSample
                let base = UnsafeRawPointer(raw)
                for ch in 0..<channels {
                    ptrs.initializeElement(at: ch, to: base.advanced(by: ch * sampleBytes))
                }
                written = channels
            }
        }

        if let expectedFrames {
            guard minAvail >= expectedFrames, written == channels else { return nil }
            return expectedFrames
        }
        if minAvail == 0 { return 0 }
        guard written == channels else { return nil }
        return minAvail
    }

    private static func describe(_ desc: AudioStreamBasicDescription) -> String {
        let rateStr: String
        if desc.mSampleRate.isFinite, let intRate = Int(exactly: desc.mSampleRate.rounded()) {
            rateStr = String(intRate)
        } else {
            rateStr = "\(desc.mSampleRate)"
        }
        return String(
            format: "fmt=0x%x sr=%@ flags=0x%x bits=%u bpf=%u bpp=%u fpp=%u ch=%u",
            desc.mFormatID, rateStr, desc.mFormatFlags, desc.mBitsPerChannel,
            desc.mBytesPerFrame, desc.mBytesPerPacket, desc.mFramesPerPacket,
            desc.mChannelsPerFrame)
    }
}

// MARK: - Сведение каналов в моно s16le

extension AudioSampleMono {

    private static func mixToMono(ptrs: UnsafeBufferPointer<UnsafeRawPointer>, frames: Int, format: Format) -> [Int16] {
        var out = [Int16](repeating: 0, count: frames)
        switch format.encoding {
        case .float32:
            mixFloat32(ptrs: ptrs, frames: frames, format: format, into: &out)
        case .int16:
            mixInt16(ptrs: ptrs, frames: frames, format: format, into: &out)
        case .int24Packed:
            mixInt24Packed(ptrs: ptrs, frames: frames, format: format, into: &out)
        case .int24In32(alignedHigh: true), .int32:
            mixInt32(ptrs: ptrs, frames: frames, format: format, into: &out)
        case .int24In32(alignedHigh: false):
            mixInt24In32Low(ptrs: ptrs, frames: frames, format: format, into: &out)
        }
        return out
    }

    private static func mixFloat32(
        ptrs: UnsafeBufferPointer<UnsafeRawPointer>, frames: Int, format: Format, into out: inout [Int16]
    ) {
        let channels = format.channels
        let stride = format.bytesPerFrame
        let invChannels = 1.0 / Double(channels)
        for i in 0..<frames {
            let off = i * stride
            var sum: Double = 0
            for ch in 0..<channels {
                sum += Double(ptrs[ch].loadUnaligned(fromByteOffset: off, as: Float.self))
            }
            let avg = sum * invChannels
            // isFinite обязателен: Int16(NaN) — краш аудио-нити.
            out[i] = avg.isFinite ? Int16(max(-1.0, min(1.0, avg)) * 32767.0) : 0
        }
    }

    private static func mixInt16(
        ptrs: UnsafeBufferPointer<UnsafeRawPointer>, frames: Int, format: Format, into out: inout [Int16]
    ) {
        let channels = format.channels
        let stride = format.bytesPerFrame
        if channels == 1 {
            let base = ptrs[0]
            for i in 0..<frames { out[i] = base.loadUnaligned(fromByteOffset: i * stride, as: Int16.self) }
            return
        }
        let ch64 = Int64(channels)
        for i in 0..<frames {
            let off = i * stride
            var sum: Int64 = 0
            for ch in 0..<channels {
                sum += Int64(ptrs[ch].loadUnaligned(fromByteOffset: off, as: Int16.self))
            }
            out[i] = Int16(clamping: sum / ch64)
        }
    }

    private static func mixInt24Packed(
        ptrs: UnsafeBufferPointer<UnsafeRawPointer>, frames: Int, format: Format, into out: inout [Int16]
    ) {
        let channels = format.channels
        let stride = format.bytesPerFrame
        let ch64 = Int64(channels)
        for i in 0..<frames {
            let off = i * stride
            var sum: Int64 = 0
            for ch in 0..<channels {
                let p = ptrs[ch]
                let b0 = UInt32(p.load(fromByteOffset: off, as: UInt8.self))
                let b1 = UInt32(p.load(fromByteOffset: off + 1, as: UInt8.self))
                let b2 = UInt32(p.load(fromByteOffset: off + 2, as: UInt8.self))
                let packed = (b0 | (b1 << 8) | (b2 << 16)) << 8
                sum += Int64(Int32(bitPattern: packed) >> 8)
            }
            out[i] = Int16(clamping: (sum / ch64) >> 8)
        }
    }

    private static func mixInt24In32Low(
        ptrs: UnsafeBufferPointer<UnsafeRawPointer>, frames: Int, format: Format, into out: inout [Int16]
    ) {
        let channels = format.channels
        let stride = format.bytesPerFrame
        let ch64 = Int64(channels)
        for i in 0..<frames {
            let off = i * stride
            var sum: Int64 = 0
            for ch in 0..<channels {
                let raw = ptrs[ch].loadUnaligned(fromByteOffset: off, as: UInt32.self)
                sum += Int64(Int32(bitPattern: raw << 8) >> 8)
            }
            out[i] = Int16(clamping: (sum / ch64) >> 8)
        }
    }

    private static func mixInt32(
        ptrs: UnsafeBufferPointer<UnsafeRawPointer>, frames: Int, format: Format, into out: inout [Int16]
    ) {
        let channels = format.channels
        let stride = format.bytesPerFrame
        let ch64 = Int64(channels)
        for i in 0..<frames {
            let off = i * stride
            var sum: Int64 = 0
            for ch in 0..<channels {
                sum += Int64(ptrs[ch].loadUnaligned(fromByteOffset: off, as: Int32.self))
            }
            out[i] = Int16(clamping: (sum / ch64) >> 16)
        }
    }
}
