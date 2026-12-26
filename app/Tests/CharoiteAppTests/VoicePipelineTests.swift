import AppKit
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
final class VoiceTestScheduler {
    private final class Entry {
        let id: UInt64
        let fireAt: TimeInterval
        let action: @MainActor () -> Void
        var cancelled = false

        init(id: UInt64, fireAt: TimeInterval, action: @escaping @MainActor () -> Void) {
            self.id = id
            self.fireAt = fireAt
            self.action = action
        }
    }

    private(set) var now: TimeInterval = 0
    private var nextID: UInt64 = 0
    private var entries: [Entry] = []

    var pendingCount: Int {
        entries.filter { !$0.cancelled }.count
    }

    func schedule(_ delay: TimeInterval, action: @escaping @MainActor () -> Void) -> VoiceModeService.TimerCanceller {
        nextID &+= 1
        let entry = Entry(id: nextID, fireAt: now + max(0.0, delay), action: action)
        entries.append(entry)
        return {
            entry.cancelled = true
        }
    }

    func advance(by delta: TimeInterval) {
        let target = now + max(0.0, delta)
        while true {
            entries.removeAll { $0.cancelled }
            let due = entries
                .filter { $0.fireAt <= target + 1e-12 }
                .min { a, b in a.fireAt == b.fireAt ? a.id < b.id : a.fireAt < b.fireAt }
            guard let next = due else { break }
            entries.removeAll { $0.id == next.id }
            now = max(now, next.fireAt)
            guard !next.cancelled else { continue }
            next.action()
        }
        now = max(now, target)
    }
}

@MainActor
final class VoicePipelineTests: XCTestCase {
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

    // MARK: - Protocol, strict ready validation, and bounded NDJSON parser tests

    func testDefaultTimerDoesNotFireEarlyAndHonorsExplicitCancel() async {
        // Explicit cancellation must prevent the callback from ever firing.
        var cancelledFired = false
        let cancel = VoiceModeService.defaultScheduleTimer(0.015) {
            cancelledFired = true
        }
        cancel()

        // The real clock may wake late under load, but never before the requested delay.
        let t0 = ContinuousClock.now
        let fired = expectation(description: "timer fired")
        var firedAt: ContinuousClock.Instant?
        _ = VoiceModeService.defaultScheduleTimer(0.06) {
            firedAt = ContinuousClock.now
            fired.fulfill()
        }
        await fulfillment(of: [fired], timeout: 5.0)
        XCTAssertFalse(cancelledFired, "cancelled timer must not fire")
        guard let firedAt else { return XCTFail("missing timer callback") }
        XCTAssertGreaterThanOrEqual(firedAt - t0, .milliseconds(55))
    }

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

    func testQuietWordsAreNotLearnedAsSteadyBackground() {
        for frames in [16, 25, 65] {
            var detector = VoiceSpeechEndpoint()
            for _ in 0..<frames {
                _ = detector.ingest(rms: 0.030, sampleCount: 160)
            }
            XCTAssertLessThan(detector.noiseFloor, 0.010)
            var committed = false
            for _ in 0..<115 {
                if case .commit(startSample: 0) = detector.ingest(rms: 0.001, sampleCount: 160) {
                    committed = true
                }
            }
            XCTAssertTrue(committed, "quiet word of \(frames * 10) ms")
        }

        var changing = VoiceSpeechEndpoint()
        for _ in 0..<10 { _ = changing.ingest(rms: 0.030, sampleCount: 160) }
        XCTAssertEqual(changing.ingest(rms: 0.016, sampleCount: 160), .speechStarted)
        XCTAssertEqual(changing.speechOnsetSample, 0)
    }

    func testSoftLeadingConsonantBeforeShortStressedVowel() {
        var detector = VoiceSpeechEndpoint()
        var committed = false
        for _ in 0..<46 { _ = detector.ingest(rms: 0.001, sampleCount: 160) }
        for level in [0.0091, 0.0103, 0.0099, 0.0072, 0.0059] {
            _ = detector.ingest(rms: level, sampleCount: 160)
        }
        for _ in 0..<8 { _ = detector.ingest(rms: 0.002, sampleCount: 160) }
        for level in [0.016, 0.088, 0.098, 0.093, 0.095, 0.094, 0.073, 0.085, 0.051, 0.033, 0.011] {
            _ = detector.ingest(rms: level, sampleCount: 160)
        }
        for _ in 0..<125 {
            if case .commit = detector.ingest(rms: 0.002, sampleCount: 160) {
                committed = true
            }
        }
        XCTAssertTrue(committed, "a short command must survive a softened initial consonant")
    }

    func testSteadyBackgroundAndShortBurstsDoNotSubmitVoiceQuestions() {
        for background in [0.015, 0.020, 0.025] {
            var detector = VoiceSpeechEndpoint()
            for index in 1...2500 {
                let level = background * (index.isMultiple(of: 2) ? 0.94 : 1.06)
                let event = detector.ingest(rms: level, sampleCount: 160)
                XCTAssertEqual(event, index == 2500 ? .idleTimeout : .none)
            }
            XCTAssertFalse(detector.speechDetected)
        }
        // The same isolated 30 ms pulse, straddling a callback boundary, must
        // not be counted as two complete 100 ms chunks of voiced input.
        for ms in [10, 20, 50, 100] {
            let commits = SyncBox(0)
            let pcm = VoicePCMBuffer(endpointConfig: .init(), onAutoCommit: { _ in
                commits.mutate { $0 += 1 }
            })
            var levels = [Float](repeating: 0, count: 32_000)
            for i in (485 * 16)..<(515 * 16) { levels[i] = 0.17 }
            for i in stride(from: 0, to: levels.count, by: ms * 16) {
                pcm.appendMonoFloat(Array(levels[i..<(i + ms * 16)]), sampleRate: 16_000)
            }
            XCTAssertEqual(commits.get(), 0, "false submit at \(ms) ms")
        }
    }

    func testVoiceSpeechEndpointHandlesShortCommandsAt10_20_50_100msWithoutClickFalsePositives() {
        let rate = Int(VoicePCMBuffer.targetSampleRate)
        for chunkMs in [10, 20, 50, 100] {
            let chunk = rate * chunkMs / 1000

            // Short contiguous command ("Стоп" / "Stop." ~160..200 ms) must commit across all chunk sizes.
            var epStop = VoiceSpeechEndpoint()
            var sawStart = false
            var committed = false
            for _ in 0..<(300 / chunkMs) {
                _ = epStop.ingest(rms: 0.002, sampleCount: chunk)
            }
            let speechBlocks = max(2, Int(ceil(180.0 / Double(chunkMs))))
            for _ in 0..<speechBlocks {
                let ev = epStop.ingest(rms: 0.08, sampleCount: chunk)
                if ev == .speechStarted { sawStart = true }
            }
            XCTAssertTrue(sawStart, "short command must trigger speechStarted at \(chunkMs)ms chunks")
            let silenceBlocks = Int(ceil(1300.0 / Double(chunkMs)))
            for _ in 0..<silenceBlocks {
                if case .commit = epStop.ingest(rms: 0.002, sampleCount: chunk) {
                    committed = true
                    break
                }
            }
            XCTAssertTrue(committed, "short command must commit at \(chunkMs)ms chunks")

            // Two-syllable short command ("Пока": 80ms voiced + 40ms voiceless plosive + 80ms voiced) at 10/20ms.
            if chunkMs <= 20 {
                var epBye = VoiceSpeechEndpoint()
                var byeStart = false
                var byeCommit = false
                for _ in 0..<(200 / chunkMs) { _ = epBye.ingest(rms: 0.002, sampleCount: chunk) }
                for _ in 0..<(80 / chunkMs) {
                    if epBye.ingest(rms: 0.08, sampleCount: chunk) == .speechStarted { byeStart = true }
                }
                for _ in 0..<(40 / chunkMs) { _ = epBye.ingest(rms: 0.003, sampleCount: chunk) }
                for _ in 0..<(100 / chunkMs) {
                    if epBye.ingest(rms: 0.08, sampleCount: chunk) == .speechStarted { byeStart = true }
                }
                for _ in 0..<silenceBlocks {
                    if case .commit = epBye.ingest(rms: 0.002, sampleCount: chunk) {
                        byeCommit = true
                        break
                    }
                }
                XCTAssertTrue(byeStart && byeCommit, "short two-syllable farewell must commit at \(chunkMs)ms chunks")
            }

            // Isolated click (<= 40ms at fine chunks or single 100ms spike) must NOT commit.
            var epClick = VoiceSpeechEndpoint()
            var clickCommit = false
            for _ in 0..<(200 / chunkMs) { _ = epClick.ingest(rms: 0.002, sampleCount: chunk) }
            let clickBlocks = max(1, 40 / chunkMs)
            for _ in 0..<clickBlocks {
                if case .commit = epClick.ingest(rms: 0.12, sampleCount: chunk) { clickCommit = true }
            }
            for _ in 0..<silenceBlocks {
                if case .commit = epClick.ingest(rms: 0.002, sampleCount: chunk) { clickCommit = true }
            }
            XCTAssertFalse(clickCommit, "single click must not commit at \(chunkMs)ms chunks")
        }
    }

    func testPCMBufferPreservesAccurateLengthAcrossFractionalAndLargeBuffers() {
        // 1. 100 fractional 44.1 kHz chunks of 512 frames (~11.6ms each) -> 51_200 input frames -> ~18_576 output samples.
        let fracBuf = VoicePCMBuffer()
        let chunk512 = [Float](repeating: 0.25, count: 512)
        for _ in 0..<100 {
            fracBuf.appendMonoFloat(chunk512, sampleRate: 44_100)
        }
        let fracSamples = decodeLEInt16(fracBuf.takeDataAndReset())
        let expectedFrac = Int((51_200.0 * 16_000.0 / 44_100.0).rounded())
        XCTAssertEqual(fracSamples.count, expectedFrac, accuracy: 64)

        // 2. Tiny fractional chunks (64 frames @ 44.1 kHz) must not be duplicated by fallback.
        let tinyBuf = VoicePCMBuffer()
        let chunk64 = [Float](repeating: 0.2, count: 64)
        for _ in 0..<100 {
            tinyBuf.appendMonoFloat(chunk64, sampleRate: 44_100)
        }
        let tinySamples = decodeLEInt16(tinyBuf.takeDataAndReset())
        let expectedTiny = Int((6_400.0 * 16_000.0 / 44_100.0).rounded())
        XCTAssertEqual(tinySamples.count, expectedTiny, accuracy: 64)

        // 3. Large single buffer (> 32_768 internal slice limit): 160_000 frames @ 48 kHz -> ~53_333 output samples.
        let largeBuf = VoicePCMBuffer()
        largeBuf.appendMonoFloat([Float](repeating: 0.15, count: 160_000), sampleRate: 48_000)
        let largeSamples = decodeLEInt16(largeBuf.takeDataAndReset())
        XCTAssertEqual(largeSamples.count, 53_333, accuracy: 64)

        // 4. Boxcar fallback rounds fractional length accurately instead of truncating.
        XCTAssertEqual(
            VoicePCMBuffer.boxcarLinearResampleToInt16(chunk512, fromRate: 44_100, toRate: 16_000).count,
            186
        )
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

    func testBargeInCommandEncodingAndEventParsing() throws {
        let line = try VoiceCommand.bargeIn(
            partialText: "стоп",
            durationSeconds: 0.25,
            ended: false,
            micRMS: 0.14,
            vadSpeech: true
        ).encodedLine()
        XCTAssertEqual(line.last, 0x0A)
        let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(line.dropLast())) as? [String: Any])
        XCTAssertEqual(obj["cmd"] as? String, "barge_in")
        XCTAssertEqual(obj["text"] as? String, "стоп")
        XCTAssertEqual((obj["duration_s"] as? NSNumber)?.doubleValue ?? -1, 0.25, accuracy: 0.0001)
        XCTAssertEqual((obj["mic_rms"] as? NSNumber)?.doubleValue ?? -1, 0.14, accuracy: 0.0001)
        XCTAssertEqual(obj["ended"] as? Bool, false)
        XCTAssertEqual(obj["vad_speech"] as? Bool, true)

        let parsed = VoiceEvent.parse(lineData: Data(#"{"type":"barge_in","action":"duck","state":"ducking","epoch":4}"#.utf8))
        XCTAssertEqual(parsed, .bargeIn(action: "duck", state: "ducking", epoch: 4))
    }

    func testVoiceBargeInDetectorIgnoresInitialWindowAndDistinguishesBackchannelFromInterrupt() {
        var detector = VoiceBargeInDetector()
        let frame = 160 // 10 ms @ 16 kHz

        // Loud transient inside initial ignore window (220 ms) must be ignored.
        for _ in 0..<22 {
            XCTAssertEqual(detector.ingest(rms: 0.20, sampleCount: frame), .none)
        }

        // Brief backchannel (~120 ms) triggers duck, then backchannelEnded after gap > 120 ms.
        var sawDuck = false
        for _ in 0..<12 {
            if case .duck = detector.ingest(rms: 0.18, sampleCount: frame) {
                sawDuck = true
            }
        }
        XCTAssertTrue(sawDuck)

        var sawBackchannelEnd = false
        for _ in 0..<15 {
            if case .backchannelEnded = detector.ingest(rms: 0.002, sampleCount: frame) {
                sawBackchannelEnd = true
            }
        }
        XCTAssertTrue(sawBackchannelEnd)
        XCTAssertFalse(detector.interrupted)

        // Sustained user speech (>= 360 ms) triggers duck then interrupt once.
        var interruptCount = 0
        for _ in 0..<45 {
            if case .interrupt = detector.ingest(rms: 0.22, sampleCount: frame) {
                interruptCount += 1
            }
        }
        XCTAssertEqual(interruptCount, 1)
        XCTAssertTrue(detector.interrupted)
    }

    func testSharedVoiceLockCoexistsWithSharedPlaybackButRespectsExclusiveMeetingLock() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        var sharedPlayback = VoiceOutputBarrier.sharedVoiceLock(root: dir)
        XCTAssertNotNil(sharedPlayback)
        var sharedBargeIn = VoiceOutputBarrier.sharedVoiceLock(root: dir)
        XCTAssertNotNil(sharedBargeIn, "shared barge-in lock must coexist with shared TTS lock")
        XCTAssertNil(VoiceOutputBarrier.recordingLock(root: dir), "exclusive meeting lock must not succeed while shared lock is held")

        sharedPlayback = nil
        sharedBargeIn = nil

        var exclusiveMeeting = VoiceOutputBarrier.recordingLock(root: dir)
        XCTAssertNotNil(exclusiveMeeting)
        XCTAssertNil(VoiceOutputBarrier.sharedVoiceLock(root: dir), "barge-in monitor must never acquire lock during meeting recording")
        exclusiveMeeting = nil
    }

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
