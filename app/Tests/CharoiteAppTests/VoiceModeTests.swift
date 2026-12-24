import AVFoundation
import Darwin
import XCTest
@testable import CharoiteApp

private extension VoicePCMBuffer {
    /// Convenience helper for synthetic Float32 mono tests.
    func appendMonoFloat(_ mono: [Float], sampleRate: Double) {
        guard !mono.isEmpty, sampleRate.isFinite, sampleRate > 0 else { return }
        guard let fmt = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: sampleRate,
            channels: 1,
            interleaved: false
        ),
        let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(mono.count)),
        let dst = buf.floatChannelData?[0] else {
            return
        }
        buf.frameLength = AVAudioFrameCount(mono.count)
        for i in 0..<mono.count {
            dst[i] = mono[i]
        }
        append(buffer: buf)
    }
}

#if os(macOS)

@MainActor
final class VoiceModeTests: XCTestCase {

    private final class SyncBox<Value>: @unchecked Sendable {
        private let lock = NSLock()
        private var value: Value
        init(_ value: Value) { self.value = value }
        func get() -> Value {
            lock.lock(); defer { lock.unlock() }
            return value
        }
        func mutate(_ body: (inout Value) -> Void) {
            lock.lock(); defer { lock.unlock() }
            body(&value)
        }
    }

    // MARK: - Synthetic test doubles (no audio hardware, no subprocesses, no disk I/O)

    private final class FakeTransport: VoiceProcessTransporting {
        var started = false
        var sentLines: [Data] = []
        var stopGracefullyCount = 0
        var terminateImmediatelyCount = 0
        var startError: Error?
        var sendSucceeds = true
        var onOutput: (@MainActor (Data) -> Void)?
        var onClosed: (@MainActor (Int32?) -> Void)?
        var onSendFailed: (@MainActor () -> Void)?

        func start(
            onOutput: @escaping @MainActor (Data) -> Void,
            onClosed: @escaping @MainActor (Int32?) -> Void,
            onSendFailed: @escaping @MainActor () -> Void
        ) throws {
            if let startError { throw startError }
            started = true
            self.onOutput = onOutput
            self.onClosed = onClosed
            self.onSendFailed = onSendFailed
        }

        @discardableResult
        func send(_ data: Data) -> Bool {
            guard sendSucceeds else { return false }
            sentLines.append(data)
            return true
        }

        func stopGracefully() {
            stopGracefullyCount += 1
        }

        func terminateImmediately() {
            terminateImmediatelyCount += 1
        }

        func emitLine(_ json: String) {
            onOutput?(Data((json + "\n").utf8))
        }

        func emitClosed(_ code: Int32?) {
            onClosed?(code)
        }

        func emitSendFailure() {
            onSendFailed?()
        }
    }

    private final class FakeCapture: VoiceAudioCapturing {
        private(set) var isCapturing = false
        var aecEnabled = true
        var startError: Error?
        var pcmToReturn = Data([0x01, 0x00, 0xFF, 0x7F])
        var trimmedStartSampleToReturn = 0
        var lastFromSample: Int?
        var startCount = 0
        var stopTakeCount = 0
        var stopDiscardCount = 0
        var onLimitReached: (@MainActor () -> Void)?
        var callbacks: VoiceCaptureCallbacks?
        var onStopTake: (() -> Void)?

        func start(onLimitReached: @escaping @MainActor () -> Void) throws {
            try start(callbacks: VoiceCaptureCallbacks(onLimitReached: onLimitReached))
        }

        func start(callbacks: VoiceCaptureCallbacks) throws {
            if let startError { throw startError }
            startCount += 1
            isCapturing = true
            self.onLimitReached = callbacks.onLimitReached
            self.callbacks = callbacks
        }

        func stopAndTakePCM() -> Data {
            stopAndTakePCM(fromSample: 0)
        }

        func stopAndTakePCM(fromSample: Int) -> Data {
            stopTakeCount += 1
            lastFromSample = fromSample
            isCapturing = false
            onStopTake?()
            return pcmToReturn
        }

        func currentTrimmedStartSample() -> Int {
            trimmedStartSampleToReturn
        }

        func stopAndDiscard() {
            stopDiscardCount += 1
            isCapturing = false
            onLimitReached = nil
            callbacks = nil
        }
    }

    // MARK: - Protocol, strict ready validation, and bounded NDJSON parser tests

    func testVoiceCommandEncodesSingleLineJSONWithBase64PCM() throws {
        let pcm = Data([0x34, 0x12, 0xFF, 0x7F])
        let audioLine = try VoiceCommand.audio(pcmS16LE: pcm).encodedLine()
        XCTAssertEqual(audioLine.last, 0x0A)
        let body = Data(audioLine.dropLast())
        XCTAssertFalse(body.contains(0x0A), "cmd=audio must be a single JSON line")
        let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: String])
        XCTAssertEqual(obj["cmd"], "audio")
        XCTAssertEqual(obj["pcm_s16le"], pcm.base64EncodedString())

        let cancelObj = try XCTUnwrap(
            JSONSerialization.jsonObject(with: Data(try VoiceCommand.cancel.encodedLine().dropLast())) as? [String: String]
        )
        XCTAssertEqual(cancelObj, ["cmd": "cancel"])

        let stopObj = try XCTUnwrap(
            JSONSerialization.jsonObject(with: Data(try VoiceCommand.stop.encodedLine().dropLast())) as? [String: String]
        )
        XCTAssertEqual(stopObj, ["cmd": "stop"])
    }

    func testThirtySecondAudioFitsThePythonReaderEvenWhenEveryBase64CharacterIsASlash() throws {
        let pcm = Data(repeating: 0xff, count: VoicePCMBuffer.maxBytes)
        let message = try VoiceCommand.audio(pcmS16LE: pcm).encodedLine()
        XCTAssertLessThanOrEqual(message.count, 1_281_024)
        let payload = try XCTUnwrap(JSONSerialization.jsonObject(with: message) as? [String: String])
        XCTAssertEqual(Data(base64Encoded: try XCTUnwrap(payload["pcm_s16le"])), pcm)
    }

    func testReadyRejectsMissingOrNonBooleanMeetingActive() {
        let badReadyLines = [
            #"{"type":"ready","state":"idle"}"#,
            #"{"type":"ready","state":"idle","meeting_active":"false"}"#,
            #"{"type":"ready","state":"idle","meeting_active":0}"#,
            #"{"type":"ready","state":"idle","meeting_active":1}"#,
            #"{"type":"ready","state":"idle","meeting_active":null}"#,
            #"{"type":"ready","state":"","meeting_active":false}"#,
            #"{"type":"ready","state":"invalid","meeting_active":false}"#,
        ]
        for line in badReadyLines {
            let parsed = VoiceEvent.parse(lineData: Data(line.utf8))
            if case .error = parsed {
                // expected fail-closed rejection
            } else {
                XCTFail("expected .error for \(line), got \(String(describing: parsed))")
            }
        }
        XCTAssertEqual(
            VoiceEvent.parse(lineData: Data(#"{"type":"ready","state":"idle","meeting_active":false}"#.utf8)),
            .ready(state: "idle", meetingActive: false)
        )
        XCTAssertEqual(
            VoiceEvent.parse(lineData: Data(#"{"type":"ready","state":"paused_meeting","meeting_active":true}"#.utf8)),
            .ready(state: "paused_meeting", meetingActive: true)
        )
    }

    func testVoiceErrorsAreActionableAndDoNotEchoProcessDetails() {
        func parse(_ json: String) -> VoiceEvent? { VoiceEvent.parse(lineData: Data(json.utf8)) }
        XCTAssertEqual(parse(#"{"type":"error","error":"meeting_active"}"#), .meetingPaused(reason: "meeting_active"))
        guard case .error(let stt) = parse(#"{"type":"error","error":"stt_unavailable"}"#),
              case .error(let unknown) = parse(#"{"type":"error","error":"private details"}"#),
              case .turnDone(let reply) = parse(#"{"type":"turn_done","answer_text":"Example","error":"tts_unavailable"}"#)
        else { return XCTFail("Expected recoverable errors") }
        XCTAssertTrue(stt.contains("GigaAM"))
        XCTAssertFalse(unknown.contains("private details"))
        XCTAssertEqual(reply.answerText, "Example")
        XCTAssertTrue(reply.error.contains("macOS"))
    }

    func testNDJSONParserHandlesSplitUTF8AndBoundsOversizedLines() {
        let line1 = #"{"type":"ready","state":"idle","meeting_active":false}"# + "\r\n"
        let line2 = #"{"type":"turn_done","user_text":"Привет","answer_text":"Ответ","error":"","interrupted":false,"paused_for_meeting":false}"# + "\n"
        let combined = Data((line1 + line2).utf8)
        // Exact byte boundary, split in the middle of the first Cyrillic scalar.
        var parser = VoiceNDJSONParser(maxLineBytes: line2.utf8.count - 1)
        let split = combined.firstIndex(of: 0xD0)! + 1
        let events = parser.append(Data(combined[..<split])) + parser.append(Data(combined[split...])) + parser.flush()
        XCTAssertEqual(events.count, 2)
        XCTAssertEqual(events[0], .ready(state: "idle", meetingActive: false))
        if case .turnDone(let entry) = events[1] {
            XCTAssertEqual(entry.userText, "Привет")
            XCTAssertEqual(entry.answerText, "Ответ")
        } else {
            XCTFail("expected turnDone")
        }

        // Oversized line split across chunks emits one error, drops remainder until '\n', then recovers.
        var bounded = VoiceNDJSONParser(maxLineBytes: 64)
        let giantPart1 = Data(String(repeating: "a", count: 80).utf8)
        let giantPart2 = Data((String(repeating: "b", count: 80) + "\n").utf8)
        let nextValid = Data((#"{"type":"meeting_paused","reason":"live"}"# + "\n").utf8)
        let e1 = bounded.append(giantPart1)
        let e2 = bounded.append(giantPart2)
        let e3 = bounded.append(nextValid)
        XCTAssertEqual(e1.count, 1)
        if case .error = e1[0] {} else { XCTFail("expected oversized line error") }
        XCTAssertTrue(e2.isEmpty, "tail of oversized line must be discarded silently until newline")
        XCTAssertEqual(e3, [.meetingPaused(reason: "live")])
    }

    // MARK: - AVAudioConverter anti-aliasing & boundary tests

    func testAVAudioConverterDownmixesResamplesFiltersAliasingAndCapsAt30s() throws {
        // 1. 48 kHz stereo Float32 in-band 1 kHz sine -> 16 kHz mono s16le preserves signal.
        let fmt48Stereo = try XCTUnwrap(
            AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48_000, channels: 2, interleaved: false)
        )
        let frames48: AVAudioFrameCount = 4_800 // 100 ms
        let inBandBuf = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: fmt48Stereo, frameCapacity: frames48))
        inBandBuf.frameLength = frames48
        let chIn = try XCTUnwrap(inBandBuf.floatChannelData)
        for i in 0..<Int(frames48) {
            let v = Float(sin(2.0 * Double.pi * 1_000.0 * Double(i) / 48_000.0)) * 0.8
            chIn[0][i] = v
            chIn[1][i] = v
        }
        let pcmIn = VoicePCMBuffer()
        pcmIn.append(buffer: inBandBuf)
        let inData = pcmIn.takeDataAndReset()
        let inSamples = decodeLEInt16(inData)
        XCTAssertEqual(inSamples.count, 1_600, accuracy: 32)
        XCTAssertGreaterThan(rms(inSamples), 10_000.0, "1 kHz in-band tone must pass through AVAudioConverter")

        // 2. 12 kHz above-Nyquist tone at 48 kHz MUST be strongly attenuated by anti-aliasing filter (Nyquist = 8 kHz).
        let aliasBuf = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: fmt48Stereo, frameCapacity: frames48))
        aliasBuf.frameLength = frames48
        let chAlias = try XCTUnwrap(aliasBuf.floatChannelData)
        for i in 0..<Int(frames48) {
            let v = Float(sin(2.0 * Double.pi * 12_000.0 * Double(i) / 48_000.0)) * 0.8
            chAlias[0][i] = v
            chAlias[1][i] = v
        }
        let pcmAlias = VoicePCMBuffer()
        pcmAlias.append(buffer: aliasBuf)
        let aliasSamples = decodeLEInt16(pcmAlias.takeDataAndReset())
        XCTAssertLessThan(rms(aliasSamples), 1_500.0, "12 kHz tone must be filtered out before 16 kHz decimation")

        // 3. Non-integer ratio 44.1 kHz -> 16 kHz across multiple chunks + NaN/Inf sanitization.
        let pcm441 = VoicePCMBuffer()
        pcm441.appendMonoFloat([Float.nan, Float.infinity, -Float.infinity] + [Float](repeating: 0.25, count: 4_407), sampleRate: 44_100)
        let samples441 = decodeLEInt16(pcm441.takeDataAndReset())
        XCTAssertEqual(samples441.count, 1_600, accuracy: 32)
        XCTAssertGreaterThan(rms(samples441), 3_000.0, "NaN/Inf prefix must not poison subsequent SRC output")

        // 4. Strict sample cap fires callback once and never exceeds maxSamples.
        let hits = SyncBox(0)
        let capped = VoicePCMBuffer(maxSamples: 100) {
            hits.mutate { $0 += 1 }
        }
        capped.appendMonoFloat([Float](repeating: 0.2, count: 200), sampleRate: 16_000)
        capped.appendMonoFloat([Float](repeating: 0.2, count: 200), sampleRate: 16_000)
        let out = capped.takeDataAndReset()
        XCTAssertEqual(out.count, 100 * 2)
        XCTAssertEqual(hits.get(), 1)
        XCTAssertEqual(VoicePCMBuffer.maxSamples, 480_000)
        XCTAssertEqual(VoicePCMBuffer.maxBytes, 960_000)
    }

    // MARK: - Non-blocking VoiceStdinWriter and isolated worker shutdown

    func testStdinWriterDoesNotBlockMainThreadOnFullPipeAndCancelsCleanly() throws {
        let pipe = Pipe()
        defer { try? pipe.fileHandleForReading.close() }
        let writer = try VoiceStdinWriter(handle: pipe.fileHandleForWriting, maxQueueDepth: 2, maxPayloadBytes: 1_500_000)

        // 1.28 MiB exceeds the 64 KiB pipe buffer with nobody reading -> enqueue & cancel MUST NOT block!
        let largePayload = Data(repeating: 0x41, count: 1_280_000)
        let t0 = Date()
        let accepted = writer.enqueue(largePayload, timeout: 2.0) {}
        XCTAssertTrue(accepted)
        XCTAssertTrue(writer.enqueue(Data("second\n".utf8), timeout: 2.0) {})
        XCTAssertFalse(writer.enqueue(Data("overflow\n".utf8), timeout: 2.0) {}, "queue depth cap must reject overflow")
        XCTAssertFalse(writer.enqueue(Data(repeating: 0x42, count: 1_600_000), timeout: 2.0) {}, "oversized payload rejected")

        writer.cancelAndCloseImmediately()
        let elapsed = Date().timeIntervalSince(t0)
        XCTAssertLessThan(elapsed, 0.2, "enqueue + cancelAndCloseImmediately must never block @MainActor")
    }

    func testShutdownNeverSignalsOrWaitsForAReusedGroup() async throws {
        var running = true
        var signalTargets: [pid_t] = []
        let barrier = VoiceOutputBarrier(
            reserve: { FileHandle.nullDevice }, groupOf: { $0 },
            signalGroup: { signalTargets.append($0); return true }
        )
        let pid: pid_t = 400001
        try barrier.register(pid: pid) { running }
        barrier.interruptAfterGrace(pid, delay: .milliseconds(50))
        running = false
        barrier.interrupt(pid)
        var silent = false
        barrier.reserveRecording { silent = $0 != nil }
        XCTAssertTrue(silent, "a recycled PID does not block a meeting")
        try barrier.register(pid: pid) { true }
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertTrue(signalTargets.isEmpty, "a previous close cannot signal a new process")
        barrier.interruptAll()
        barrier.interruptAll()
        XCTAssertEqual(signalTargets, [pid])
    }

    func testShutdownEscalatesAfterGraceWhileOwnedLeaderIsAlive() async throws {
        var targets: [pid_t] = []
        let barrier = VoiceOutputBarrier(
            reserve: { FileHandle.nullDevice }, groupOf: { $0 },
            signalGroup: { targets.append($0); return true }
        )
        try barrier.register(pid: 400002) { true }
        barrier.interruptAfterGrace(400002, delay: .milliseconds(50))
        XCTAssertTrue(targets.isEmpty)
        try await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(targets, [400002])
    }

    func testMeetingWaitsForAlreadyDetachedWorkersAndFailsClosedOnTimeout() async throws {
        var alive: Set<pid_t> = [400001, 400002]
        var leaders = alive
        var interrupted: Set<pid_t> = []
        let barrier = VoiceOutputBarrier(
            reserve: { alive.isEmpty ? FileHandle.nullDevice : nil },
            groupOf: { leaders.contains($0) || $0 == getpgrp() ? $0 : -1 },
            signalGroup: { interrupted.insert($0); return true }
        )
        XCTAssertThrowsError(try barrier.register(pid: 1) { true })
        XCTAssertThrowsError(try barrier.register(pid: 400003) { true })
        XCTAssertThrowsError(try barrier.register(pid: getpgrp()) { true })
        for group in alive {
            try barrier.register(pid: group) { leaders.contains(group) }
        }
        leaders.remove(400002)
        var result: Bool?
        barrier.reserveRecording(timeout: .milliseconds(750)) { result = $0 != nil }
        XCTAssertNil(result)
        XCTAssertEqual(interrupted, [400001], "never target a group with no live leader")
        leaders.remove(400001)
        alive.remove(400001)
        try await Task.sleep(for: .milliseconds(40))
        XCTAssertNil(result, "a previous speech child still owns its group")
        let timedOut: Bool = await withCheckedContinuation { done in
            barrier.reserveRecording(timeout: .zero) { done.resume(returning: $0 != nil) }
        }
        XCTAssertFalse(timedOut)
        alive.removeAll()
        try await Task.sleep(for: .milliseconds(75))
        XCTAssertEqual(result, true)
        result = nil
        barrier.reserveRecording { result = $0 != nil }
        XCTAssertEqual(result, true, "no delay when voice is inactive")
    }

    func testSpeechLockSurvivesWorkerExitAndIsVisibleToFreshApp() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let logs = root.appendingPathComponent("logs")
        try FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let lock = logs.appendingPathComponent("voice-output.lock")
        let reserve = { VoiceOutputBarrier.recordingLock(root: root) }
        try XCTUnwrap(reserve()).close()
        let child = Darwin.open(lock.path, O_RDONLY | O_CREAT | O_SHLOCK | O_NONBLOCK, 0o600)
        guard child >= 0 else { return XCTFail("cannot lock temporary speech fixture") }
        XCTAssertNil(reserve())
        let fresh = VoiceOutputBarrier(reserve: reserve)
        var held: FileHandle?
        fresh.reserveRecording(timeout: .seconds(1)) { held = $0 }
        XCTAssertNil(held, "no PID is needed to detect active playback")
        Darwin.close(child)
        try await Task.sleep(for: .milliseconds(100))
        try XCTUnwrap(held).close()
        try XCTUnwrap(reserve()).close()
        try FileManager.default.removeItem(at: lock)
        try FileManager.default.createSymbolicLink(at: lock, withDestinationURL: root)
        XCTAssertNil(reserve())
    }

    func testMeetingReservationPreventsLatePlaybackUntilFinalTeardown() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let fresh = VoiceOutputBarrier(reserve: { VoiceOutputBarrier.recordingLock(root: root) })
        var held: FileHandle?
        fresh.reserveRecording { held = $0 }
        let owner = try XCTUnwrap(held)
        let path = root.appendingPathComponent("logs/voice-output.lock").path
        let speaker = { Darwin.open(path, O_RDONLY | O_SHLOCK | O_NONBLOCK) }
        let childDuringRecording = speaker()
        let error = errno
        if childDuringRecording >= 0 { Darwin.close(childDuringRecording) }
        XCTAssertEqual(childDuringRecording, -1, "a reply prepared before the crash cannot play during a recording")
        XCTAssertEqual(error, EWOULDBLOCK)
        XCTAssertNil(VoiceOutputBarrier.recordingLock(root: root))
        try owner.close()
        let child = speaker()
        guard child >= 0 else { return XCTFail("recording did not release its lock") }
        Darwin.close(child)
    }

    func testMeetingWaitsForTerminationOfStuckWorkerAndItsAudioChild() async throws {
        // The leader would exit on TERM, leaving the speech child behind.
        // Interrupt must silence both while ownership can still be verified.
        let worker = Process()
        let pipe = Pipe()
        worker.executableURL = URL(fileURLWithPath: "/bin/sh")
        worker.arguments = ["-c", "trap '' TERM; /bin/sleep 4 & child=$!; trap - TERM; echo $child; wait"]
        worker.standardOutput = pipe
        worker.standardError = FileHandle.nullDevice
        try worker.run()
        let pid = worker.processIdentifier
        let childLine = pipe.fileHandleForReading.availableData
        let child = try XCTUnwrap(pid_t(String(decoding: childLine, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)))
        let barrier = VoiceOutputBarrier(reserve: { FileHandle.nullDevice })
        try barrier.register(pid: pid) { worker.isRunning }
        XCTAssertEqual(getpgid(child), pid)
        barrier.interrupt(pid)
        let silent: Bool = await withCheckedContinuation { done in
            barrier.reserveRecording(timeout: .seconds(2)) { done.resume(returning: $0 != nil) }
        }
        XCTAssertTrue(silent)
        XCTAssertFalse(worker.isRunning)
        // The test sleep does not implement the real speaker lock. Allow
        // launchd to reap the already signalled child independently of its parent.
        let deadline = ContinuousClock.now + .seconds(1)
        while Darwin.kill(child, 0) == 0 && ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertEqual(Darwin.kill(child, 0), -1)
        XCTAssertEqual(errno, ESRCH)
    }

    func testPythonVoiceTransportUsesPreparePythonAndNullStderr() {
        let root = URL(fileURLWithPath: "/tmp/charoite-voice-test-root")
        let proc = PythonVoiceTransport.makeProcess(root: root)
        XCTAssertEqual(proc.arguments, ["src/voice.py", "--mode", "ndjson", "--force"])
        XCTAssertEqual(proc.executableURL, AppSettings.pythonExecutable(root: root))
        XCTAssertEqual(
            proc.currentDirectoryURL?.standardizedFileURL.path,
            AppSettings.codeRoot(dataRoot: root).standardizedFileURL.path
        )
        XCTAssertEqual(proc.environment?["CHAROITE_ROOT"], root.path)
        XCTAssertTrue((proc.standardError as? FileHandle) === FileHandle.nullDevice)
    }

    // MARK: - VoiceModeService lifecycle, cancel transport reset, 30s timer, send failure

    func testCloseBeforeSendingStopsAnIdleWorkerGracefully() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertTrue(capture.isCapturing)
        service.closeSession()
        XCTAssertFalse(capture.isCapturing)
        XCTAssertEqual(transport.stopGracefullyCount, 1)
        XCTAssertEqual(transport.terminateImmediatelyCount, 0)
        XCTAssertEqual(service.phase, .idle)
    }

    func testHappyPathClosesMicBeforeSendingAudioAndDoesNotTouchChatHistory() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let chat = LocalChatService(historyURL: dir.appendingPathComponent("history.json"))
        let initialMessages = chat.messages

        let transport = FakeTransport()
        let capture = FakeCapture()
        var captureWasStoppedBeforeSend = false
        capture.onStopTake = { captureWasStoppedBeforeSend = transport.sentLines.isEmpty }

        let service = VoiceModeService(
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )

        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .startingProcess)
        XCTAssertEqual(capture.startCount, 0)

        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        service.toggleRecordOrSend()
        XCTAssertTrue(captureWasStoppedBeforeSend)
        XCTAssertFalse(capture.isCapturing)
        XCTAssertEqual(service.phase, .processing)

        transport.emitLine(#"{"type":"turn_done","user_text":"Какие задачи?","answer_text":"Две задачи.","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertEqual(service.currentTurn?.answerText, "Две задачи.")
        XCTAssertEqual(chat.messages, initialMessages)

        service.toggleRecordOrSend()
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)
        XCTAssertNil(service.currentTurn, "the previous answer cannot describe a new question")
        service.closeSession()
        XCTAssertEqual(service.phase, .idle)
        XCTAssertNil(service.currentTurn)
        XCTAssertEqual(transport.terminateImmediatelyCount, 1)
        XCTAssertEqual(transport.stopGracefullyCount, 0)
    }

    func testCancelDuringProcessingResetsEntireTransportAndBlocksStaleTurnDoneInNextTurn() {
        var transports: [FakeTransport] = []
        let capture = FakeCapture()
        let service = VoiceModeService(
            makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )

        service.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)

        // Cancel during processing MUST reset the entire old transport!
        service.cancelCurrent()
        XCTAssertEqual(service.phase, .idle)
        XCTAssertEqual(service.currentTurn?.interrupted, true)
        XCTAssertEqual(transports[0].terminateImmediatelyCount, 1)

        // Start a brand-new turn on transport[1]; late turn_done from transport[0] MUST be ignored even during .processing!
        service.toggleRecordOrSend()
        XCTAssertEqual(transports.count, 2)
        transports[1].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)

        transports[0].emitLine(#"{"type":"turn_done","user_text":"старый","answer_text":"чужой ответ","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .processing, "late turn_done from cancelled transport must not complete new turn")
        XCTAssertNotEqual(service.currentTurn?.answerText, "чужой ответ")

        transports[1].emitLine(#"{"type":"turn_done","user_text":"новый","answer_text":"правильный ответ","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertEqual(service.currentTurn?.answerText, "правильный ответ")
    }

    func testMissingMeetingActiveInReadyBlocksMicAndTerminatesSession() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle"}"#)
        if case .error = service.phase {} else { XCTFail("expected error on missing meeting_active") }
        XCTAssertEqual(capture.startCount, 0)
        XCTAssertEqual(transport.terminateImmediatelyCount, 1)
    }

    func testAnswerIsReadableBeforeSpeechEndsAndSourceLinksCannotEscapeGraph() async throws {
        let transport = FakeTransport()
        let service = VoiceModeService(
            makeTransport: { transport }, makeCapture: { FakeCapture() },
            requestMicPermission: { $0(true) }, isMeetingActive: { false }, turnTimeout: 0.03
        )
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"answer_ready","answer_text":"Example","source_rels":["Docs/Test.md","Docs/../../outside.md"]}"#)
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(service.phase, .processing)
        XCTAssertEqual(service.currentTurn?.answerText, "Example")
        XCTAssertEqual(service.currentTurn?.sources.map(\.rel), ["Docs/Test.md"])
        transport.emitLine(#"{"type":"turn_done","answer_text":"Example","source_rels":["Docs/Test.md"]}"#)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertEqual(service.currentTurn?.sources.map(\.rel), ["Docs/Test.md"])
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let docs = root.appendingPathComponent("Docs")
        try FileManager.default.createDirectory(at: docs, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let file = docs.appendingPathComponent("Test.md")
        try Data("example".utf8).write(to: file)
        XCTAssertEqual(SourceChipsRow.documentURL(graph: root, rel: "Docs/Test.md")?.path, file.resolvingSymlinksInPath().path)
        XCTAssertNil(SourceChipsRow.documentURL(graph: root, rel: "Docs/../Docs/Test.md"))
        try FileManager.default.createSymbolicLink(at: docs.appendingPathComponent("Alias.md"), withDestinationURL: file)
        XCTAssertNil(SourceChipsRow.documentURL(graph: root, rel: "Docs/Alias.md"))
        service.closeSession()
    }

    func testCorruptReplyTerminatesTransportBeforeNextQuestion() {
        let first = FakeTransport()
        let second = FakeTransport()
        var remaining = [first, second]
        let service = VoiceModeService(
            makeTransport: { remaining.removeFirst() },
            makeCapture: { FakeCapture() },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )
        for transport in [first, second] {
            service.toggleRecordOrSend()
            transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
            service.toggleRecordOrSend()
            XCTAssertEqual(service.phase, .processing)
            if transport === first {
                first.emitLine("{")
                guard case .error = service.phase else { return XCTFail("expected fatal framing error") }
                XCTAssertEqual(first.terminateImmediatelyCount, 1)
            }
        }
        first.emitLine(#"{"type":"turn_done","answer_text":"stale"}"#)
        XCTAssertNil(service.currentTurn)
        XCTAssertEqual(service.phase, .processing)
        second.emitLine(#"{"type":"turn_done","answer_text":"current"}"#)
        XCTAssertEqual(service.currentTurn?.answerText, "current")
        service.closeSession()
    }

    func testWallClock30SecondTimerClosesMicEvenWithoutAudioSignal() async {
        let transport = FakeTransport()
        let capture = FakeCapture()
        capture.pcmToReturn = Data() // simulate silence/no audio callbacks arriving

        let service = VoiceModeService(
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false },
            maxRecordingDuration: 0.04
        )

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        try? await Task.sleep(nanoseconds: 100_000_000)
        XCTAssertFalse(capture.isCapturing, "wall-clock timer must close mic even if audio callbacks stop")
        XCTAssertEqual(capture.stopTakeCount, 1)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertTrue(transport.sentLines.isEmpty)
    }

    func testAsyncSendFailureTerminatesCurrentSession() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)

        transport.emitSendFailure()
        if case .error = service.phase {} else { XCTFail("expected error after async send failure") }
        XCTAssertEqual(transport.terminateImmediatelyCount, 1)
    }

    func testAECUnavailableMeetingPreemptionPermissionRaceAndTimeouts() async {
        // AEC unavailable
        let tAEC = FakeTransport()
        let cAEC = FakeCapture()
        cAEC.startError = VoiceAudioCaptureError.voiceProcessingUnavailable
        let sAEC = VoiceModeService(makeTransport: { tAEC }, makeCapture: { cAEC }, requestMicPermission: { $0(true) }, isMeetingActive: { false })
        sAEC.toggleRecordOrSend()
        tAEC.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        if case .error(let msg) = sAEC.phase { XCTAssertTrue(msg.contains("AEC")) } else { XCTFail("expected AEC error") }
        XCTAssertEqual(tAEC.terminateImmediatelyCount, 1)

        // Idle preemption on SuflerService.start keeps .idle; active preemption sets .pausedForMeeting
        let tMeet = FakeTransport()
        let cMeet = FakeCapture()
        let sMeet = VoiceModeService(makeTransport: { tMeet }, makeCapture: { cMeet }, requestMicPermission: { $0(true) }, isMeetingActive: { false })
        sMeet.stopImmediately(reason: .meetingStarted)
        XCTAssertEqual(sMeet.phase, .idle)
        sMeet.toggleRecordOrSend()
        tMeet.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sMeet.stopImmediately(reason: .meetingStarted)
        XCTAssertEqual(sMeet.phase, .pausedForMeeting)
        XCTAssertFalse(cMeet.isCapturing)
        XCTAssertEqual(tMeet.terminateImmediatelyCount, 1)

        // Cancel during TCC permission request prevents mic open on late grant
        let tTCC = FakeTransport()
        let cTCC = FakeCapture()
        var pendingGrant: (@MainActor (Bool) -> Void)?
        let sTCC = VoiceModeService(makeTransport: { tTCC }, makeCapture: { cTCC }, requestMicPermission: { pendingGrant = $0 }, isMeetingActive: { false })
        sTCC.toggleRecordOrSend()
        tTCC.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sTCC.cancelCurrent()
        pendingGrant?(true)
        XCTAssertEqual(sTCC.phase, .idle)
        XCTAssertEqual(cTCC.startCount, 0)

        // Hung turn timeout
        let tHang = FakeTransport()
        let cHang = FakeCapture()
        let sHang = VoiceModeService(makeTransport: { tHang }, makeCapture: { cHang }, requestMicPermission: { $0(true) }, isMeetingActive: { false }, readyTimeout: 1.0, turnTimeout: 0.03)
        sHang.toggleRecordOrSend()
        tHang.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sHang.toggleRecordOrSend()
        try? await Task.sleep(nanoseconds: 80_000_000)
        if case .error = sHang.phase {} else { XCTFail("expected turn timeout error") }
        XCTAssertEqual(tHang.terminateImmediatelyCount, 1)
    }

    // MARK: - Live dialog, VAD, multi-channel downmix, orb meter and host isolation (№1573)

    func testVoiceSpeechEndpointDetectsSpeechCommitsAfterSilenceAndHandlesIdleTimeout() {
        var cfg = VoiceSpeechEndpoint.Config()
        cfg.onsetDuration = 0.15
        cfg.minSpeechDuration = 0.30
        cfg.silenceCommitDuration = 0.60
        cfg.preRollDuration = 0.25
        cfg.idleTimeoutDuration = 1.0

        // Speech + trailing silence -> speechStarted then commit with pre-roll preserved.
        var ep = VoiceSpeechEndpoint(config: cfg)
        let chunk = 1600 // 100 ms @ 16 kHz
        XCTAssertEqual(ep.ingest(rms: 0.002, sampleCount: chunk), .none)
        XCTAssertEqual(ep.ingest(rms: 0.002, sampleCount: chunk), .none)
        XCTAssertEqual(ep.ingest(rms: 0.002, sampleCount: chunk), .none)
        XCTAssertEqual(ep.ingest(rms: 0.002, sampleCount: chunk), .none)
        XCTAssertEqual(ep.ingest(rms: .nan, sampleCount: chunk), .none) // NaN must not poison noise floor
        // 200 ms speech -> onset triggers on second chunk (onset at sample 8000)
        XCTAssertEqual(ep.ingest(rms: 0.09, sampleCount: chunk), .none)
        XCTAssertEqual(ep.ingest(rms: 0.09, sampleCount: chunk), .speechStarted)
        XCTAssertTrue(ep.speechDetected)
        XCTAssertEqual(ep.ingest(rms: 0.08, sampleCount: chunk), .none)
        XCTAssertEqual(ep.ingest(rms: 0.07, sampleCount: chunk), .none)
        // 600 ms silence -> commit at 8000 - 4000 (250 ms pre-roll) = 4000
        for _ in 0..<5 {
            XCTAssertEqual(ep.ingest(rms: 0.002, sampleCount: chunk), .none)
        }
        XCTAssertEqual(ep.ingest(rms: 0.002, sampleCount: chunk), .commit(startSample: 4000))

        // Sustained silence without speech -> idleTimeout
        var silent = VoiceSpeechEndpoint(config: cfg)
        for _ in 0..<9 {
            XCTAssertEqual(silent.ingest(rms: 0.001, sampleCount: chunk), .none)
        }
        XCTAssertEqual(silent.ingest(rms: 0.001, sampleCount: chunk), .idleTimeout)

        // Short noise burst (onsetDuration <= 200 ms < minSpeechDuration 300 ms) must cancel back to
        // waiting instead of wedging in speechDetected=true, then allow either real speech or idleTimeout.
        var burstCfg = cfg
        burstCfg.idleTimeoutDuration = 2.0
        var noisy = VoiceSpeechEndpoint(config: burstCfg)
        XCTAssertEqual(noisy.ingest(rms: 0.09, sampleCount: chunk), .none)
        XCTAssertEqual(noisy.ingest(rms: 0.09, sampleCount: chunk), .speechStarted)
        XCTAssertTrue(noisy.speechDetected)
        for _ in 0..<5 {
            XCTAssertEqual(noisy.ingest(rms: 0.002, sampleCount: chunk), .none)
        }
        XCTAssertEqual(noisy.ingest(rms: 0.002, sampleCount: chunk), .speechCancelled)
        XCTAssertFalse(noisy.speechDetected)
        XCTAssertNil(noisy.speechOnsetSample)
        // Subsequent real speech gets a fresh onset sample (not tied to the old noise burst).
        XCTAssertEqual(noisy.ingest(rms: 0.09, sampleCount: chunk), .none)
        XCTAssertEqual(noisy.ingest(rms: 0.09, sampleCount: chunk), .speechStarted)
        XCTAssertEqual(noisy.speechOnsetSample, 8 * chunk)
    }

    func testMultiChannelAntiPhaseDownmixAndBoxcarFallbackPreserveSignal() throws {
        // 2-channel anti-phase input (L = +sin, R = -sin): naive (L+R)/2 would cancel to silence.
        let fmt = try XCTUnwrap(AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48_000, channels: 2, interleaved: false))
        let frames = 4800
        let buf = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(frames)))
        buf.frameLength = AVAudioFrameCount(frames)
        let ch0 = try XCTUnwrap(buf.floatChannelData?[0])
        let ch1 = try XCTUnwrap(buf.floatChannelData?[1])
        for i in 0..<frames {
            let s = Float(sin(2.0 * .pi * 440.0 * Double(i) / 48_000.0) * 0.5)
            ch0[i] = s
            ch1[i] = -s
        }

        let pcmBuf = VoicePCMBuffer()
        pcmBuf.append(buffer: buf)
        let pcm = pcmBuf.takeDataAndReset()
        let samples = decodeLEInt16(pcm)
        XCTAssertGreaterThan(samples.count, 1000)
        XCTAssertGreaterThan(rms(samples), 6000.0, "anti-phase stereo must not cancel out to silence")

        // Boxcar-filtered fallback resampler must preserve 440 Hz and attenuate 12 kHz alias.
        let low = (0..<4800).map { Float(sin(2.0 * .pi * 440.0 * Double($0) / 48_000.0) * 0.6) }
        let high = (0..<4800).map { Float(sin(2.0 * .pi * 12_000.0 * Double($0) / 48_000.0) * 0.6) }
        let lowOut = VoicePCMBuffer.boxcarLinearResampleToInt16(low, fromRate: 48_000, toRate: 16_000)
        let highOut = VoicePCMBuffer.boxcarLinearResampleToInt16(high, fromRate: 48_000, toRate: 16_000)
        XCTAssertGreaterThan(rms(lowOut), 9000.0)
        XCTAssertLessThan(rms(highOut), rms(lowOut) * 0.35)
    }

    func testContinuousDialogAutoReopensMicRecoversEmptyUtteranceAndStopsOnFarewell() async throws {
        let transport = FakeTransport()
        let capture = FakeCapture()
        capture.aecEnabled = false // verify fallback path with no hardware AEC

        let service = VoiceModeService(
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            isDictationActive: { false },
            continuousMode: true,
            postSpeechDelayWithAEC: 0.02,
            postSpeechDelayNoAEC: 0.03,
            speechHoldOffDelay: 0.02,
            maxConsecutiveEmptyTurns: 2
        )

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertFalse(service.aecEnabled)
        XCTAssertEqual(capture.startCount, 1)

        // Simulate VAD auto-commit on pause in speech
        capture.callbacks?.onSpeechDetected?(true)
        XCTAssertTrue(service.speechDetected)
        capture.callbacks?.onAutoCommit?(128)
        XCTAssertEqual(capture.lastFromSample, 128)
        XCTAssertEqual(service.phase, .processing)

        // Assistant speaks and finishes -> service returns to .ready and auto-reopens mic after delay
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(service.isSpeakingOutput)
        transport.emitLine(#"{"type":"speech_level","level":0.65}"#)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.65, accuracy: 0.001)
        transport.emitLine(#"{"type":"turn_done","user_text":"Привет","answer_text":"Привет!","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertFalse(service.isSpeakingOutput)
        XCTAssertTrue(service.blocksDictation, "pending auto-listen must still block dictation")

        try await Task.sleep(for: .milliseconds(120))
        XCTAssertEqual(service.phase, .recording, "continuous dialog must reopen mic automatically")
        XCTAssertEqual(capture.startCount, 2)

        // Recoverable empty_utterance keeps transport alive and preserves previous currentTurn
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"","answer_text":"","intent":"empty","error":"empty_utterance","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(transport.terminateImmediatelyCount, 0)
        XCTAssertEqual(service.currentTurn?.answerText, "Привет!", "empty_utterance must not wipe prior answer")
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertEqual(service.phase, .recording, "first empty utterance retries automatically")
        XCTAssertEqual(capture.startCount, 3)

        // Second consecutive empty_utterance hits cap (2) and pauses cleanly in .ready
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"","answer_text":"","intent":"empty","error":"empty_utterance","interrupted":false,"paused_for_meeting":false}"#)
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertEqual(service.phase, .ready, "consecutive empty cap must stop looping")
        XCTAssertEqual(capture.startCount, 3)

        // Farewell pauses continuous loop cleanly
        service.toggleRecordOrSend()
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"Пока","answer_text":"До встречи!","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertEqual(service.phase, .ready, "farewell must not reopen microphone")
        XCTAssertEqual(capture.startCount, 4)

        service.closeSession()
    }

    func testDictationExclusionHostLifecycleAndOrbInterruptWorkSafely() async throws {
        var transports: [FakeTransport] = []
        let capture = FakeCapture()
        var dictationActive = false
        let service = VoiceModeService(
            makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            isDictationActive: { dictationActive },
            continuousMode: true,
            postSpeechDelayWithAEC: 0.04,
            postSpeechDelayNoAEC: 0.04
        )

        let workspaceHost = UUID()
        let chatTabHost = UUID()
        service.registerHost(workspaceHost)
        service.registerHost(chatTabHost)

        service.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)

        // Switching away from chat tab while WorkspaceView stays alive keeps dialog running
        service.unregisterHost(chatTabHost)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // Orb tap during processing interrupts old transport and starts fresh session immediately
        capture.callbacks?.onAutoCommit?(0)
        XCTAssertEqual(service.phase, .processing)
        service.handleOrbTap()
        XCTAssertEqual(transports.count, 2)
        XCTAssertEqual(transports[0].terminateImmediatelyCount, 1)
        XCTAssertEqual(service.phase, .startingProcess)
        transports[1].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)

        // Dictation starting before post-speech delay fires prevents voice from reopening mic
        capture.callbacks?.onAutoCommit?(0)
        transports[1].emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        dictationActive = true
        try await Task.sleep(for: .milliseconds(90))
        XCTAssertEqual(service.phase, .ready, "voice must not reopen mic while dictation is active")
        XCTAssertFalse(capture.isCapturing)

        // Out-of-phase speech_state/speech_level must be ignored
        transports[1].emitLine(#"{"type":"speech_state","speaking":true}"#)
        transports[1].emitLine(#"{"type":"speech_level","level":0.9}"#)
        XCTAssertFalse(service.isSpeakingOutput)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.0)

        // Unregistering the last host stops voice immediately
        service.unregisterHost(workspaceHost)
        XCTAssertEqual(service.phase, .idle)
        XCTAssertEqual(transports[1].terminateImmediatelyCount, 1)
    }

    func testVoiceAudioLevelMeterAndOrbWaveformPath() {
        let meter = VoiceAudioLevelMeter()
        meter.setSpeakingOutput(true)
        let synth = meter.displayLevel(phase: .processing, speechDetected: false, at: 1.5, now: 10.0)
        XCTAssertGreaterThan(synth, 0.05)
        XCTAssertLessThanOrEqual(synth, 1.0)

        meter.updateOutputLevel(0.5, now: 10.0)
        let live = meter.displayLevel(phase: .processing, speechDetected: false, at: 1.6, now: 10.1)
        XCTAssertGreaterThan(live, 0.1)

        meter.reset()
        XCTAssertEqual(meter.displayLevel(phase: .idle, speechDetected: false, at: 2.0, now: 11.0), 0.0)

        let path = VoiceOrbView.waveformPath(
            center: CGPoint(x: 40, y: 40),
            baseRadius: 20,
            amplitude: 4,
            phase: 0.7,
            points: 32
        )
        XCTAssertFalse(path.isEmpty)
    }

    // MARK: - Helpers

    private func decodeLEInt16(_ data: Data) -> [Int16] {
        let count = data.count / 2
        var out: [Int16] = []
        out.reserveCapacity(count)
        data.withUnsafeBytes { raw in
            for i in 0..<count {
                out.append(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self)))
            }
        }
        return out
    }

    private func rms(_ samples: [Int16]) -> Double {
        guard !samples.isEmpty else { return 0 }
        let sumSq = samples.reduce(0.0) { acc, s in acc + Double(s) * Double(s) }
        return sqrt(sumSq / Double(samples.count))
    }
}

#endif
