import CoreAudio
import CoreMedia
import XCTest
@testable import CharoiteApp

/// Тесты декодера `AudioSampleMono` (№1217): Int16, Int24 (packed / 24-in-32),
/// Int32, Float32 (interleaved и non-interleaved), краевые случаи и связка с `ChannelAxis`.
final class AudioSampleMonoTests: XCTestCase {

    // MARK: - Хелперы сборки ASBD, AudioBufferList и CMSampleBuffer

    private func makeASBD(
        sampleRate: Double = 16_000,
        formatID: AudioFormatID = kAudioFormatLinearPCM,
        flags: AudioFormatFlags,
        channels: UInt32,
        bitsPerChannel: UInt32,
        bytesPerFrame: UInt32,
        bytesPerPacket: UInt32? = nil,
        framesPerPacket: UInt32 = 1
    ) -> AudioStreamBasicDescription {
        AudioStreamBasicDescription(
            mSampleRate: sampleRate,
            mFormatID: formatID,
            mFormatFlags: flags,
            mBytesPerPacket: bytesPerPacket ?? bytesPerFrame,
            mFramesPerPacket: framesPerPacket,
            mBytesPerFrame: bytesPerFrame,
            mChannelsPerFrame: channels,
            mBitsPerChannel: bitsPerChannel,
            mReserved: 0)
    }

    private func decodeSingleBuffer(
        bytes: [UInt8],
        numberChannels: UInt32,
        asbd: AudioStreamBasicDescription,
        expectedFrames: Int? = nil,
        misalignOffset: Int = 0
    ) -> AudioSampleMono.DecodeResult {
        var storage = [UInt8](repeating: 0, count: misalignOffset) + bytes
        return storage.withUnsafeMutableBytes { raw in
            var abl = AudioBufferList(
                mNumberBuffers: 1,
                mBuffers: AudioBuffer(
                    mNumberChannels: numberChannels,
                    mDataByteSize: UInt32(bytes.count),
                    mData: bytes.isEmpty ? nil : raw.baseAddress?.advanced(by: misalignOffset)))
            return withUnsafeMutablePointer(to: &abl) { ptr in
                AudioSampleMono.decode(
                    bufferList: UnsafeMutableAudioBufferListPointer(ptr),
                    asbd: asbd,
                    expectedFrames: expectedFrames)
            }
        }
    }

    private func decodePlanarBuffers(
        channelBytes: [[UInt8]],
        asbd: AudioStreamBasicDescription,
        expectedFrames: Int? = nil,
        misalignOffset: Int = 0
    ) -> AudioSampleMono.DecodeResult {
        let listPtr = AudioBufferList.allocate(maximumBuffers: channelBytes.count)
        defer { free(listPtr.unsafeMutablePointer) }
        var allocations: [UnsafeMutableRawPointer] = []
        defer { allocations.forEach { $0.deallocate() } }

        for (idx, bytes) in channelBytes.enumerated() {
            if bytes.isEmpty {
                listPtr[idx] = AudioBuffer(mNumberChannels: 1, mDataByteSize: 0, mData: nil)
            } else {
                let alloc = UnsafeMutableRawPointer.allocate(
                    byteCount: bytes.count + misalignOffset,
                    alignment: 1)
                allocations.append(alloc)
                let dst = alloc.advanced(by: misalignOffset)
                bytes.withUnsafeBytes { raw in
                    dst.copyMemory(from: raw.baseAddress!, byteCount: bytes.count)
                }
                listPtr[idx] = AudioBuffer(
                    mNumberChannels: 1,
                    mDataByteSize: UInt32(bytes.count),
                    mData: dst)
            }
        }
        return AudioSampleMono.decode(
            bufferList: listPtr,
            asbd: asbd,
            expectedFrames: expectedFrames)
    }

    private func rawBytes<T>(_ values: [T]) -> [UInt8] {
        values.withUnsafeBytes { Array($0) }
    }

    private func assertPCM(
        _ result: AudioSampleMono.DecodeResult,
        samples expected: [Int16],
        sampleRate: Int,
        label: String,
        file: StaticString = #filePath,
        line: UInt = #line
    ) {
        guard case .pcm(let got, let fmt) = result else {
            return XCTFail("ожидался .pcm, получили \(result)", file: file, line: line)
        }
        XCTAssertEqual(got, expected, file: file, line: line)
        XCTAssertEqual(fmt.sampleRate, sampleRate, file: file, line: line)
        XCTAssertEqual(fmt.label, label, file: file, line: line)
    }

    private func makeInterleavedCMSampleBuffer(
        bytes: [UInt8],
        asbd: AudioStreamBasicDescription,
        numSamples: CMItemCount
    ) throws -> CMSampleBuffer {
        var desc = asbd
        var fmtDesc: CMAudioFormatDescription?
        let fmtStatus = CMAudioFormatDescriptionCreate(
            allocator: kCFAllocatorDefault,
            asbd: &desc,
            layoutSize: 0,
            layout: nil,
            magicCookieSize: 0,
            magicCookie: nil,
            extensions: nil,
            formatDescriptionOut: &fmtDesc)
        XCTAssertEqual(fmtStatus, noErr)
        let formatDescription = try XCTUnwrap(fmtDesc)

        var blockBuf: CMBlockBuffer?
        let blockStatus = CMBlockBufferCreateWithMemoryBlock(
            allocator: kCFAllocatorDefault,
            memoryBlock: nil,
            blockLength: max(1, bytes.count),
            blockAllocator: kCFAllocatorDefault,
            customBlockSource: nil,
            offsetToData: 0,
            dataLength: bytes.count,
            flags: 0,
            blockBufferOut: &blockBuf)
        XCTAssertEqual(blockStatus, kCMBlockBufferNoErr)
        let block = try XCTUnwrap(blockBuf)
        if !bytes.isEmpty {
            let copyStatus = bytes.withUnsafeBytes { raw in
                CMBlockBufferReplaceDataBytes(
                    with: raw.baseAddress!,
                    blockBuffer: block,
                    offsetIntoDestination: 0,
                    dataLength: bytes.count)
            }
            XCTAssertEqual(copyStatus, kCMBlockBufferNoErr)
        }

        var sampleBuffer: CMSampleBuffer?
        let sbStatus = CMAudioSampleBufferCreateReadyWithPacketDescriptions(
            allocator: kCFAllocatorDefault,
            dataBuffer: block,
            formatDescription: formatDescription,
            sampleCount: numSamples,
            presentationTimeStamp: CMTime(value: 0, timescale: CMTimeScale(asbd.mSampleRate)),
            packetDescriptions: nil,
            sampleBufferOut: &sampleBuffer)
        XCTAssertEqual(sbStatus, noErr)
        return try XCTUnwrap(sampleBuffer)
    }

    private func makeNonInterleavedCMSampleBuffer(
        channelBytes: [[UInt8]],
        asbd: AudioStreamBasicDescription,
        numSamples: CMItemCount
    ) throws -> CMSampleBuffer {
        var desc = asbd
        var fmtDesc: CMAudioFormatDescription?
        let fmtStatus = CMAudioFormatDescriptionCreate(
            allocator: kCFAllocatorDefault,
            asbd: &desc,
            layoutSize: 0,
            layout: nil,
            magicCookieSize: 0,
            magicCookie: nil,
            extensions: nil,
            formatDescriptionOut: &fmtDesc)
        XCTAssertEqual(fmtStatus, noErr)
        let formatDescription = try XCTUnwrap(fmtDesc)

        var timing = CMSampleTimingInfo(
            duration: CMTime(value: 1, timescale: CMTimeScale(asbd.mSampleRate)),
            presentationTimeStamp: CMTime(value: 0, timescale: CMTimeScale(asbd.mSampleRate)),
            decodeTimeStamp: .invalid)
        var sampleBuffer: CMSampleBuffer?
        let createStatus = CMSampleBufferCreate(
            allocator: kCFAllocatorDefault,
            dataBuffer: nil,
            dataReady: false,
            makeDataReadyCallback: nil,
            refcon: nil,
            formatDescription: formatDescription,
            sampleCount: numSamples,
            sampleTimingEntryCount: 1,
            sampleTimingArray: &timing,
            sampleSizeEntryCount: 0,
            sampleSizeArray: nil,
            sampleBufferOut: &sampleBuffer)
        XCTAssertEqual(createStatus, noErr)
        let sb = try XCTUnwrap(sampleBuffer)

        let listPtr = AudioBufferList.allocate(maximumBuffers: channelBytes.count)
        defer { free(listPtr.unsafeMutablePointer) }
        var allocations: [UnsafeMutableRawPointer] = []
        defer { allocations.forEach { $0.deallocate() } }

        for (idx, bytes) in channelBytes.enumerated() {
            let alloc = UnsafeMutableRawPointer.allocate(byteCount: max(1, bytes.count), alignment: 8)
            allocations.append(alloc)
            if !bytes.isEmpty {
                bytes.withUnsafeBytes { raw in
                    alloc.copyMemory(from: raw.baseAddress!, byteCount: bytes.count)
                }
            }
            listPtr[idx] = AudioBuffer(
                mNumberChannels: 1,
                mDataByteSize: UInt32(bytes.count),
                mData: bytes.isEmpty ? nil : alloc)
        }
        let attachStatus = CMSampleBufferSetDataBufferFromAudioBufferList(
            sb,
            blockBufferAllocator: kCFAllocatorDefault,
            blockBufferMemoryAllocator: kCFAllocatorDefault,
            flags: 0,
            bufferList: listPtr.unsafePointer)
        XCTAssertEqual(attachStatus, noErr)
        return sb
    }

    // MARK: - Int16 (включая регрессию Bluetooth HFP 16 кГц)

    func testInt16MonoBluetoothHFPExactCopyAndNoAxisGaps() throws {
        // Реальный физический формат Bluetooth HFP: sr=16000, flags=0xc, bpf=2, ch=1, bits=16.
        let asbd = makeASBD(
            sampleRate: 16_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 1,
            bitsPerChannel: 16,
            bytesPerFrame: 2)
        let framesPerBuf = 3520 // 220 мс при 16 кГц
        let input: [Int16] = (0..<framesPerBuf).map { i in
            switch i {
            case 0: return Int16.min
            case 1: return -1234
            case 2: return -1
            case 3: return 0
            case 4: return 4321
            case 5: return Int16.max
            default: return Int16(((i * 73) % 20_000) - 10_000)
            }
        }
        let sb = try makeInterleavedCMSampleBuffer(
            bytes: rawBytes(input),
            asbd: asbd,
            numSamples: framesPerBuf)

        let result = AudioSampleMono.decode(sb)
        guard case .pcm(let samples, let fmt) = result else {
            return XCTFail("ожидался .pcm, получили \(result)")
        }
        XCTAssertEqual(samples, input)
        XCTAssertEqual(fmt.sampleRate, 16_000)
        XCTAssertEqual(fmt.label, "s16 1к")

        // Связка с ChannelAxis: 50 буферов подряд по 220 мс → 0 дыр и 0 нулей.
        var axis = ChannelAxis(rate: 16_000)
        for idx in 0..<50 {
            let host = 100.0 + Double(idx * framesPerBuf) / 16_000.0
            XCTAssertEqual(axis.plan(host: host, epoch: 100.0), .write)
            guard case .pcm(let decoded, _) = AudioSampleMono.decode(sb) else {
                return XCTFail("ожидался .pcm")
            }
            axis.didWrite(decoded.count)
        }
        XCTAssertEqual(axis.gaps, 0)
        XCTAssertEqual(axis.zeroFrames, 0)
        XCTAssertEqual(axis.fileFrames, 50 * framesPerBuf)
    }

    func testInt16StereoInterleavedAndNonInterleavedNoOverflow() {
        let left: [Int16] = [Int16.min, Int16.max, 30_000, 1000, -500]
        let right: [Int16] = [Int16.min, Int16.max, 30_000, -1000, 1500]
        let expected: [Int16] = [Int16.min, Int16.max, 30_000, 0, 500]

        var interleaved: [Int16] = []
        for i in 0..<left.count { interleaved.append(left[i]); interleaved.append(right[i]) }
        let ilvASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 2,
            bitsPerChannel: 16,
            bytesPerFrame: 4)
        assertPCM(
            decodeSingleBuffer(bytes: rawBytes(interleaved), numberChannels: 2, asbd: ilvASBD),
            samples: expected, sampleRate: 48_000, label: "s16 2к ilv")

        let niASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
            channels: 2,
            bitsPerChannel: 16,
            bytesPerFrame: 2)
        assertPCM(
            decodePlanarBuffers(channelBytes: [rawBytes(left), rawBytes(right)], asbd: niASBD),
            samples: expected, sampleRate: 48_000, label: "s16 2к ni")
    }

    // MARK: - Float32 (SCK системный звук и встроенный микрофон)

    func testFloat32NonInterleavedCMSampleBufferClampingAndNaNGuard() throws {
        let asbd = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
            channels: 2,
            bitsPerChannel: 32,
            bytesPerFrame: 4)
        let left: [Float] = [0.0, 1.0, -1.0, 2.5, -3.0, .nan, .infinity, -.infinity, 0.5]
        let right: [Float] = [0.0, 1.0, -1.0, 2.5, -3.0, 0.2, 0.0, 0.0, -0.5]
        let sb = try makeNonInterleavedCMSampleBuffer(
            channelBytes: [rawBytes(left), rawBytes(right)],
            asbd: asbd,
            numSamples: left.count)

        let expected: [Int16] = [0, 32_767, -32_767, 32_767, -32_767, 0, 0, 0, 0]
        assertPCM(AudioSampleMono.decode(sb), samples: expected, sampleRate: 48_000, label: "f32 2к ni")
    }

    func testFloat32InterleavedStereo() {
        let asbd = makeASBD(
            sampleRate: 16_000,
            flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
            channels: 2,
            bitsPerChannel: 32,
            bytesPerFrame: 8)
        let interleaved: [Float] = [0.5, 0.5, -0.5, -0.5, 1.0, 0.0]
        let expected: [Int16] = [16_383, -16_383, 16_383]
        assertPCM(
            decodeSingleBuffer(bytes: rawBytes(interleaved), numberChannels: 2, asbd: asbd),
            samples: expected, sampleRate: 16_000, label: "f32 2к ilv")
    }

    // MARK: - Int32

    func testInt32InterleavedCMSampleBufferAndNonInterleaved() throws {
        let left: [Int32] = [Int32.max, Int32.min, 0, 0x4000_0000, -0x4000_0000]
        let right: [Int32] = [Int32.max, Int32.min, 0, 0, -0x4000_0000]
        let expected: [Int16] = [32_767, -32_768, 0, 8_192, -16_384]

        var interleaved: [Int32] = []
        for i in 0..<left.count { interleaved.append(left[i]); interleaved.append(right[i]) }
        let ilvASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 2,
            bitsPerChannel: 32,
            bytesPerFrame: 8)
        let sb = try makeInterleavedCMSampleBuffer(
            bytes: rawBytes(interleaved),
            asbd: ilvASBD,
            numSamples: left.count)
        assertPCM(AudioSampleMono.decode(sb), samples: expected, sampleRate: 48_000, label: "s32 2к ilv")

        let niASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
            channels: 2,
            bitsPerChannel: 32,
            bytesPerFrame: 4)
        assertPCM(
            decodePlanarBuffers(channelBytes: [rawBytes(left), rawBytes(right)], asbd: niASBD),
            samples: expected, sampleRate: 48_000, label: "s32 2к ni")
    }

    // MARK: - Int24 (packed 3 Б и 24-in-32 high/low aligned)

    func testInt24PackedInterleavedAndNonInterleaved() {
        // +0x7FFFFF (max), -0x800000 (min), -1, +0x200000 (+8192)
        let ch0: [UInt8] = [
            0xFF, 0xFF, 0x7F,
            0x00, 0x00, 0x80,
            0xFF, 0xFF, 0xFF,
            0x00, 0x00, 0x20,
        ]
        let ch1: [UInt8] = [
            0xFF, 0xFF, 0x7F,
            0x00, 0x00, 0x80,
            0xFF, 0xFF, 0xFF,
            0x00, 0x00, 0x00,
        ]
        let expected: [Int16] = [32_767, -32_768, -1, 4_096]

        let niASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
            channels: 2,
            bitsPerChannel: 24,
            bytesPerFrame: 3)
        assertPCM(
            decodePlanarBuffers(channelBytes: [ch0, ch1], asbd: niASBD),
            samples: expected, sampleRate: 48_000, label: "s24p 2к ni")

        var ilv: [UInt8] = []
        for frame in 0..<4 {
            let off = frame * 3
            ilv.append(contentsOf: ch0[off..<(off + 3)])
            ilv.append(contentsOf: ch1[off..<(off + 3)])
        }
        let ilvASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 2,
            bitsPerChannel: 24,
            bytesPerFrame: 6)
        assertPCM(
            decodeSingleBuffer(bytes: ilv, numberChannels: 2, asbd: ilvASBD),
            samples: expected, sampleRate: 48_000, label: "s24p 2к ilv")
    }

    func testInt24In32HighAndLowAligned() {
        let highVals: [Int32] = [0x7FFF_FF00, Int32(bitPattern: 0x8000_0000), 0x4000_0000, 0]
        let highASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsAlignedHigh,
            channels: 1,
            bitsPerChannel: 24,
            bytesPerFrame: 4)
        assertPCM(
            decodeSingleBuffer(bytes: rawBytes(highVals), numberChannels: 1, asbd: highASBD),
            samples: [32_767, -32_768, 16_384, 0], sampleRate: 48_000, label: "s24h 1к")

        // Low-aligned: значимые 24 бита в [23:0], старший байт может быть 0x00 или sign-extended 0xFF
        let lowVals: [UInt32] = [0x007F_FFFF, 0x0080_0000, 0xFF80_0000, 0x0020_0000]
        let lowASBD = makeASBD(
            sampleRate: 48_000,
            flags: kAudioFormatFlagIsSignedInteger,
            channels: 1,
            bitsPerChannel: 24,
            bytesPerFrame: 4)
        assertPCM(
            decodeSingleBuffer(bytes: rawBytes(lowVals), numberChannels: 1, asbd: lowASBD),
            samples: [32_767, -32_768, -32_768, 8_192], sampleRate: 48_000, label: "s24l 1к")
    }

    // MARK: - Невыровненные буферы, пустые и усечённые буферы

    func testUnalignedBufferPointersDoNotTrap() {
        let asbd16 = makeASBD(
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 1,
            bitsPerChannel: 16,
            bytesPerFrame: 2)
        let samples16: [Int16] = [100, -200, 300]
        assertPCM(
            decodeSingleBuffer(bytes: rawBytes(samples16), numberChannels: 1, asbd: asbd16, misalignOffset: 1),
            samples: samples16, sampleRate: 16_000, label: "s16 1к")

        let asbd32 = makeASBD(
            flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
            channels: 1,
            bitsPerChannel: 32,
            bytesPerFrame: 4)
        let samplesF: [Float] = [0.5, -0.5]
        assertPCM(
            decodeSingleBuffer(bytes: rawBytes(samplesF), numberChannels: 1, asbd: asbd32, misalignOffset: 1),
            samples: [16_383, -16_383], sampleRate: 16_000, label: "f32 1к")
    }

    func testZeroNumSamplesReturnsEmptyEvenWithNonZeroByteSize() throws {
        var asbd = makeASBD(
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 1,
            bitsPerChannel: 16,
            bytesPerFrame: 2)
        let garbage: [Int16] = [12_345, -12_345, 7_777]
        let bytes = rawBytes(garbage)

        // 1) Прямой путь AudioBufferList с expectedFrames == 0 при непустых байтах.
        XCTAssertEqual(
            decodeSingleBuffer(bytes: bytes, numberChannels: 1, asbd: asbd, expectedFrames: 0),
            .empty)

        // 2) Настоящий CMSampleBuffer с numSamples == 0 и непустым CMBlockBuffer.
        var fmtDesc: CMAudioFormatDescription?
        XCTAssertEqual(CMAudioFormatDescriptionCreate(
            allocator: kCFAllocatorDefault, asbd: &asbd, layoutSize: 0, layout: nil,
            magicCookieSize: 0, magicCookie: nil, extensions: nil, formatDescriptionOut: &fmtDesc), noErr)
        var blockBuf: CMBlockBuffer?
        XCTAssertEqual(CMBlockBufferCreateWithMemoryBlock(
            allocator: kCFAllocatorDefault, memoryBlock: nil, blockLength: bytes.count,
            blockAllocator: kCFAllocatorDefault, customBlockSource: nil,
            offsetToData: 0, dataLength: bytes.count, flags: 0, blockBufferOut: &blockBuf), kCMBlockBufferNoErr)
        let block = try XCTUnwrap(blockBuf)
        XCTAssertEqual(bytes.withUnsafeBytes { raw in
            CMBlockBufferReplaceDataBytes(
                with: raw.baseAddress!, blockBuffer: block, offsetIntoDestination: 0, dataLength: bytes.count)
        }, kCMBlockBufferNoErr)
        var sb: CMSampleBuffer?
        XCTAssertEqual(CMSampleBufferCreate(
            allocator: kCFAllocatorDefault, dataBuffer: block, dataReady: true,
            makeDataReadyCallback: nil, refcon: nil, formatDescription: try XCTUnwrap(fmtDesc),
            sampleCount: 0, sampleTimingEntryCount: 0, sampleTimingArray: nil,
            sampleSizeEntryCount: 0, sampleSizeArray: nil, sampleBufferOut: &sb), noErr)
        XCTAssertEqual(AudioSampleMono.decode(try XCTUnwrap(sb)), .empty)
    }

    func testTruncatedBufferAgainstExpectedFramesReturnsUnsupported() {
        let asbd = makeASBD(
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 1,
            bitsPerChannel: 16,
            bytesPerFrame: 2)
        // 50 кадров в буфере, но ожидается 100
        let samples = [Int16](repeating: 42, count: 50)
        let res = decodeSingleBuffer(
            bytes: rawBytes(samples),
            numberChannels: 1,
            asbd: asbd,
            expectedFrames: 100)
        guard case .unsupported = res else {
            return XCTFail("усечённый буфер обязан вернуть .unsupported, получили \(res)")
        }
    }

    // MARK: - Неподдерживаемые и битые ASBD / AudioBufferList

    func testUnsupportedFormatsRejectedSafely() {
        let badASBDs: [(String, AudioStreamBasicDescription)] = [
            ("non-LPCM", makeASBD(
                formatID: kAudioFormatMPEG4AAC,
                flags: 0, channels: 1, bitsPerChannel: 16, bytesPerFrame: 2)),
            ("big-endian", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked | kAudioFormatFlagIsBigEndian,
                channels: 1, bitsPerChannel: 16, bytesPerFrame: 2)),
            ("fixedPoint8_24", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked | (24 << kLinearPCMFormatFlagsSampleFractionShift),
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("rate=0", makeASBD(
                sampleRate: 0,
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 16, bytesPerFrame: 2)),
            ("rate=NaN", makeASBD(
                sampleRate: .nan,
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("rate=Inf", makeASBD(
                sampleRate: .infinity,
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("rate=1e20", makeASBD(
                sampleRate: 1e20,
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("rate=-1e20", makeASBD(
                sampleRate: -1e20,
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("rate=greatestFiniteMagnitude", makeASBD(
                sampleRate: .greatestFiniteMagnitude,
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("nonLPCM+rate=1e20", makeASBD(
                sampleRate: 1e20,
                formatID: kAudioFormatMPEG4AAC,
                flags: 0, channels: 1, bitsPerChannel: 16, bytesPerFrame: 2)),
            ("channels=0", makeASBD(
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 0, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("channels=65", makeASBD(
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 65, bitsPerChannel: 32, bytesPerFrame: 260)),
            ("fpp=2", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 16, bytesPerFrame: 2, framesPerPacket: 2)),
            ("float+signed", makeASBD(
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsSignedInteger,
                channels: 1, bitsPerChannel: 32, bytesPerFrame: 4)),
            ("unsigned8", makeASBD(
                flags: kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 8, bytesPerFrame: 1)),
            ("signed8", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 8, bytesPerFrame: 1)),
            ("float64", makeASBD(
                flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 64, bytesPerFrame: 8)),
            ("bpf=0", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 16, bytesPerFrame: 0)),
            ("bpfNotDivisibleByChannels", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
                channels: 2, bitsPerChannel: 16, bytesPerFrame: 3)),
            ("bppMismatch", makeASBD(
                flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
                channels: 1, bitsPerChannel: 16, bytesPerFrame: 2, bytesPerPacket: 4)),
        ]
        for (name, asbd) in badASBDs {
            if case .success(let fmt) = AudioSampleMono.parseFormat(asbd) {
                XCTFail("\(name) не должен был пройти parseFormat: \(fmt)")
            }
        }
    }

    func testNilDataWithNonZeroByteSizeAndWrongBufferCountRejected() {
        let monoASBD = makeASBD(
            flags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
            channels: 1,
            bitsPerChannel: 16,
            bytesPerFrame: 2)
        var nilDataABL = AudioBufferList(
            mNumberBuffers: 1,
            mBuffers: AudioBuffer(mNumberChannels: 1, mDataByteSize: 16, mData: nil))
        let resNil = withUnsafeMutablePointer(to: &nilDataABL) { ptr in
            AudioSampleMono.decode(
                bufferList: UnsafeMutableAudioBufferListPointer(ptr),
                asbd: monoASBD,
                expectedFrames: 8)
        }
        guard case .unsupported = resNil else {
            return XCTFail("mData == nil при mDataByteSize > 0 обязан вернуть .unsupported")
        }

        // Stereo non-interleaved, но в AudioBufferList только 1 буфер
        let niStereo = makeASBD(
            flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
            channels: 2,
            bitsPerChannel: 32,
            bytesPerFrame: 4)
        let resShort = decodeSingleBuffer(
            bytes: rawBytes([Float(0.1), Float(0.2)]),
            numberChannels: 1,
            asbd: niStereo)
        guard case .unsupported = resShort else {
            return XCTFail("1 буфер вместо 2 для stereo non-interleaved обязан вернуть .unsupported")
        }

        // Stereo interleaved, но mNumberChannels == 1
        let ilvStereo = makeASBD(
            flags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
            channels: 2,
            bitsPerChannel: 32,
            bytesPerFrame: 8)
        let resBadCh = decodeSingleBuffer(
            bytes: rawBytes([Float(0.1), Float(0.2)]),
            numberChannels: 1,
            asbd: ilvStereo)
        guard case .unsupported = resBadCh else {
            return XCTFail("mNumberChannels != 2 для stereo interleaved обязан вернуть .unsupported")
        }
    }
}
