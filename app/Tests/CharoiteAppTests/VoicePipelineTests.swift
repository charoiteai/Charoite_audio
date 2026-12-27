import AppKit
import AVFoundation
import Darwin
import XCTest
@testable import CharoiteApp

extension VoicePCMBuffer {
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

        // Smart Turn check_eot encoding + ready(smart_turn_available) + eot_result parsing.
        let eotLine = try VoiceCommand.checkEOT(
            requestId: "req-42",
            silenceSeconds: 0.44,
            pcmS16LE: Data([0x01, 0x02, 0x03, 0x04])
        ).encodedLine()
        let eotObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(eotLine.dropLast())) as? [String: Any])
        XCTAssertEqual(eotObj["cmd"] as? String, "check_eot")
        XCTAssertEqual(eotObj["request_id"] as? String, "req-42")
        XCTAssertEqual((eotObj["silence_s"] as? NSNumber)?.doubleValue ?? -1, 0.44, accuracy: 0.0001)
        XCTAssertEqual(eotObj["pcm_s16le"] as? String, Data([0x01, 0x02, 0x03, 0x04]).base64EncodedString())

        let readyST = VoiceEvent.parse(lineData: Data(#"{"type":"ready","state":"idle","meeting_active":false,"smart_turn_available":true}"#.utf8))
        XCTAssertEqual(readyST, .ready(state: "idle", meetingActive: false, smartTurnAvailable: true))
        let eotEv = VoiceEvent.parse(lineData: Data(#"{"type":"eot_result","request_id":"req-42","complete":true,"probability":0.87,"smart_turn_used":true}"#.utf8))
        XCTAssertEqual(eotEv, .eotResult(requestId: "req-42", complete: true, probability: 0.87, smartTurnUsed: true))
        let eotZero = VoiceEvent.parse(lineData: Data(#"{"type":"eot_result","request_id":"req-42","complete":false,"probability":0.0,"smart_turn_used":true}"#.utf8))
        XCTAssertEqual(eotZero, .eotResult(requestId: "req-42", complete: false, probability: 0.0, smartTurnUsed: true))
        let eotSub90 = VoiceEvent.parse(lineData: Data(#"{"type":"eot_result","request_id":"req-42","complete":true,"probability":0.89996,"smart_turn_used":true}"#.utf8))
        XCTAssertEqual(eotSub90, .eotResult(requestId: "req-42", complete: true, probability: 0.89996, smartTurnUsed: true))
        let eotOne = VoiceEvent.parse(lineData: Data(#"{"type":"eot_result","request_id":"req-42","complete":true,"probability":1.0,"smart_turn_used":true}"#.utf8))
        XCTAssertEqual(eotOne, .eotResult(requestId: "req-42", complete: true, probability: 1.0, smartTurnUsed: true))
        let eotOOB = VoiceEvent.parse(lineData: Data(#"{"type":"eot_result","request_id":"req-42","complete":true,"probability":1.2,"smart_turn_used":true}"#.utf8))
        XCTAssertEqual(eotOOB, .eotResult(requestId: "req-42", complete: true, probability: 1.2, smartTurnUsed: true))
        for malformed in [
            #"{"type":"eot_result","request_id":"req-42","complete":false,"smart_turn_used":true}"#,
            #"{"type":"eot_result","request_id":"req-42","complete":false,"probability":null,"smart_turn_used":true}"#,
            #"{"type":"eot_result","request_id":"req-42","complete":false,"probability":"0.2","smart_turn_used":true}"#,
            #"{"type":"eot_result","request_id":"req-42","complete":false,"probability":true,"smart_turn_used":true}"#,
        ] {
            XCTAssertEqual(
                VoiceEvent.parse(lineData: Data(malformed.utf8)),
                .eotResult(requestId: "req-42", complete: false, probability: nil, smartTurnUsed: true)
            )
        }
        let badEot = VoiceEvent.parse(lineData: Data(#"{"type":"eot_result","request_id":"req-42","complete":1}"#.utf8))
        XCTAssertEqual(badEot, .ignored(type: "eot_result"))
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
        XCTAssertNotNil(detector.speechOnsetSample)
    }

    func testVoicePCMBufferBargeInRingBufferIsBoundedAndPreservesSpeechPreRoll() {
        let limitHits = SyncBox(0)
        let interrupts = SyncBox(0)
        let buf = VoicePCMBuffer(
            bargeInConfig: VoiceBargeInDetector.Config(),
            onLimitReached: { limitHits.mutate { $0 += 1 } },
            onBargeInEvent: { event in
                if case .interrupt = event {
                    interrupts.mutate { $0 += 1 }
                }
            }
        )

        // Feed 35 seconds (> 30 s recording cap) of quiet ambient audio during long TTS playback.
        // The ring buffer must stay O(1) bounded and never fire onLimitReached.
        let ambientChunk = [Float](repeating: 0.002, count: 1_600) // 100 ms @ 16 kHz
        for _ in 0..<350 {
            buf.appendMonoFloat(ambientChunk, sampleRate: 16_000)
        }
        XCTAssertEqual(limitHits.get(), 0, "barge-in ring buffer must not hit the 30 s cap")
        XCTAssertEqual(interrupts.get(), 0)

        // User begins speaking over the assistant ("Нет, не пятница, а среда"): 400 ms loud speech.
        let speechChunk = [Float](repeating: 0.35, count: 1_600)
        for _ in 0..<4 {
            buf.appendMonoFloat(speechChunk, sampleRate: 16_000)
        }
        XCTAssertEqual(interrupts.get(), 1)

        // Simulate 2.3 s cancel barrier delay while the user continues speaking ("пятница, а среда..."):
        // frozen pre-roll MUST NOT evict the opening words and MUST stay bounded by
        // ringBufferDuration + postInterruptCapDuration without hitting the 30 s cap.
        let duringCancelChunk = [Float](repeating: 0.45, count: 1_600)
        for _ in 0..<23 {
            buf.appendMonoFloat(duringCancelChunk, sampleRate: 16_000)
        }
        XCTAssertEqual(interrupts.get(), 1, "interrupt callback must fire only once")
        XCTAssertEqual(limitHits.get(), 0, "continuous capture during cancel must not hit 30 s cap")

        XCTAssertTrue(buf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config()))
        let preRoll = buf.takeDataAndReset(fromSample: 0)
        let biCfg = VoiceBargeInDetector.Config()
        let maxPostBytes = Int((biCfg.ringBufferDuration + biCfg.postInterruptCapDuration) * VoicePCMBuffer.targetSampleRate) * 2
        XCTAssertEqual(preRoll.count % 2, 0)
        XCTAssertLessThanOrEqual(preRoll.count, maxPostBytes, "post-interrupt buffer must stay O(1) bounded")
        // Preserves ~0.55 s pre-roll + 0.40 s onset speech + 2.30 s spoken during 2.3 s cancel ACK (~3.25 s total).
        XCTAssertGreaterThanOrEqual(preRoll.count, Int(3.10 * VoicePCMBuffer.targetSampleRate) * 2)

        let samples = decodeLEInt16(preRoll)
        let onsetRegion = Array(samples[Int(0.55 * 16_000)..<Int(0.90 * 16_000)])
        XCTAssertGreaterThan(rms(onsetRegion) / 32768.0, 0.25, "opening words before interrupt must never be evicted on 2.3 s cancel ACK")
        let tailSlice = Array(samples.suffix(Int(0.40 * VoicePCMBuffer.targetSampleRate)))
        XCTAssertGreaterThan(rms(tailSlice) / 32768.0, 0.38, "tail of pre-roll must include syllables spoken during cancel wait")
    }

    func testVoicePCMBufferBargeInLinksBurstsForF1MilenaQwenAndIgnoresSingleUgu() {
        func runPhrase(
            segmentsMs: [(Int, Int)],
            totalPhraseMs: Int,
            postCancelMs: Int
        ) -> (interruptAtMs: Int?, preRoll: Data) {
            let sr = 16_000
            let warmUpMs = 300
            let interruptMs = SyncBox<Int?>(nil)
            let buf = VoicePCMBuffer(
                bargeInConfig: VoiceBargeInDetector.Config(),
                onBargeInEvent: { event in
                    if case .interrupt = event {
                        interruptMs.mutate { current in
                            if current == nil { current = -1 }
                        }
                    }
                }
            )
            // 300 ms quiet warm-up past ignoreInitialDuration (220 ms) as in live assistant playback.
            let chunkMs = 20
            let chunkSamples = sr * chunkMs / 1000
            let ambient = [Float](repeating: 0.002, count: chunkSamples)
            for _ in 0..<(warmUpMs / chunkMs) {
                buf.appendMonoFloat(ambient, sampleRate: Double(sr))
            }
            var detectedAt: Int?
            let endMs = totalPhraseMs + postCancelMs
            var tMs = 0
            while tMs < endMs {
                var chunk = [Float](repeating: 0.002, count: chunkSamples)
                for i in 0..<chunkSamples {
                    let sampleMs = tMs + (i * 1000) / sr
                    for (lo, hi) in segmentsMs where sampleMs >= lo && sampleMs < hi {
                        chunk[i] = 0.32
                        break
                    }
                }
                buf.appendMonoFloat(chunk, sampleRate: Double(sr))
                if detectedAt == nil, interruptMs.get() != nil {
                    detectedAt = tMs + chunkMs
                }
                tMs += chunkMs
            }
            let promoted = buf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config())
            return (detectedAt, promoted ? buf.takeDataAndReset(fromSample: 0) : Data())
        }

        // 1. F1 "Нет, не пятница, а среда": 40-250, 600-1070, 1210-1270, 1550-1990 ms + 2.3 s cancel wait.
        let f1 = runPhrase(
            segmentsMs: [(40, 250), (600, 1070), (1210, 1270), (1550, 1990)],
            totalPhraseMs: 2050,
            postCancelMs: 2300
        )
        XCTAssertNotNil(f1.interruptAtMs)
        XCTAssertLessThanOrEqual(f1.interruptAtMs ?? 9999, 1050, "F1 must interrupt on second burst, not at 1940 ms")
        let f1Samples = decodeLEInt16(f1.preRoll)
        let f1DurationMs = (f1Samples.count * 1000) / 16_000
        XCTAssertGreaterThanOrEqual(f1DurationMs, 4_200, "F1 must keep opening 'Нет' + full phrase + 2.3 s cancel wait")
        // Opening burst ("Нет", 40-250 ms) is inside the first 600 ms of the preserved buffer.
        let f1Head = Array(f1Samples.prefix(Int(0.60 * 16_000)))
        XCTAssertGreaterThan(rms(f1Head) / 32768.0, 0.12, "F1 opening burst must be preserved intact")

        // 2. Milena "Нет, не пятница, а среда": 10-210, 510-1370, 1580-2080 ms.
        let milena = runPhrase(
            segmentsMs: [(10, 210), (510, 1370), (1580, 2080)],
            totalPhraseMs: 2100,
            postCancelMs: 400
        )
        XCTAssertNotNil(milena.interruptAtMs)
        XCTAssertLessThanOrEqual(milena.interruptAtMs ?? 9999, 950, "Milena must interrupt on second burst")
        let milenaHead = Array(decodeLEInt16(milena.preRoll).prefix(Int(0.60 * 16_000)))
        XCTAssertGreaterThan(rms(milenaHead) / 32768.0, 0.12, "Milena opening burst must be preserved intact")

        // 3. Qwen "Нет, не пятница, а среда": 40-340, 870-1670 ms (530 ms pause after "Нет").
        let qwen = runPhrase(
            segmentsMs: [(40, 340), (870, 1670)],
            totalPhraseMs: 1700,
            postCancelMs: 400
        )
        XCTAssertNotNil(qwen.interruptAtMs)
        XCTAssertLessThanOrEqual(qwen.interruptAtMs ?? 9999, 1300, "Qwen 530 ms comma pause must preserve opening onset")
        let qwenHead = Array(decodeLEInt16(qwen.preRoll).prefix(Int(0.70 * 16_000)))
        XCTAssertGreaterThan(rms(qwenHead) / 32768.0, 0.14, "Qwen opening 'Нет' must be preserved intact")

        // 4. Single "угу" (330 ms) followed by silence must NEVER interrupt.
        let ugu = runPhrase(
            segmentsMs: [(40, 370)],
            totalPhraseMs: 1200,
            postCancelMs: 0
        )
        XCTAssertNil(ugu.interruptAtMs, "single 330 ms backchannel ('угу') must not interrupt playback")

        // 5. Two separate short "угу" (320 ms each, 450 ms pause <= 650 ms) must NOT sum into interrupt.
        let twoUgu = runPhrase(
            segmentsMs: [(40, 360), (810, 1130)],
            totalPhraseMs: 1800,
            postCancelMs: 0
        )
        XCTAssertNil(twoUgu.interruptAtMs, "two separate short 'угу' bursts must not sum into interrupt")

        // 5b. Chopped multi-word correction (200, 100, 300, 300 ms with 150 ms pauses) confirms via
        //     >=3 substantive bursts & >=0.60 s active speech (no silence added), keeping opening burst.
        let chopped = runPhrase(
            segmentsMs: [(40, 240), (390, 490), (640, 940), (1090, 1390)],
            totalPhraseMs: 1500,
            postCancelMs: 300
        )
        XCTAssertNotNil(chopped.interruptAtMs, "chopped 200/100/300/300 ms correction must interrupt")
        XCTAssertLessThanOrEqual(chopped.interruptAtMs ?? 9999, 1300)
        let choppedHead = Array(decodeLEInt16(chopped.preRoll).prefix(Int(0.65 * 16_000)))
        XCTAssertGreaterThan(rms(choppedHead) / 32768.0, 0.12, "chopped correction must preserve opening 200 ms burst")

        // 5c. Short noise clicks (6 x 50 ms with 150 ms pauses) and long gap (> 650 ms) must NOT interrupt.
        let clicks = runPhrase(
            segmentsMs: [(40, 90), (240, 290), (440, 490), (640, 690), (840, 890), (1040, 1090)],
            totalPhraseMs: 1400,
            postCancelMs: 0
        )
        XCTAssertNil(clicks.interruptAtMs, "short <80 ms clicks must never satisfy multi-burst threshold")
        let longGap = runPhrase(
            segmentsMs: [(40, 240), (390, 590), (1300, 1550)],
            totalPhraseMs: 1800,
            postCancelMs: 0
        )
        XCTAssertNil(longGap.interruptAtMs, "gap > 650 ms must reset multi-burst accumulator")

        // 6. hasActiveSpeechCandidate stays true during a live burst, through a linked intra-phrase
        //    pause (<= 650 ms), and when an interrupt was already captured on the audio thread;
        //    expiry emits .candidateExpired and clears candidate cleanly.
        var det = VoiceBargeInDetector()
        let f10ms = 160
        for _ in 0..<25 { _ = det.ingest(rms: 0.002, sampleCount: f10ms) }
        XCTAssertFalse(det.hasActiveSpeechCandidate)
        for _ in 0..<15 { _ = det.ingest(rms: 0.20, sampleCount: f10ms) }
        XCTAssertTrue(det.hasActiveSpeechCandidate)
        for _ in 0..<15 { _ = det.ingest(rms: 0.002, sampleCount: f10ms) }
        XCTAssertTrue(det.hasActiveSpeechCandidate, "linked intra-phrase pause must preserve candidate")
        var sawExpired = false
        for _ in 0..<55 {
            if det.ingest(rms: 0.002, sampleCount: f10ms) == .candidateExpired {
                sawExpired = true
            }
        }
        XCTAssertTrue(sawExpired, "linked pause expiry must emit .candidateExpired")
        XCTAssertFalse(det.hasActiveSpeechCandidate, "expired linked pause must clear candidate")
        for _ in 0..<38 { _ = det.ingest(rms: 0.25, sampleCount: f10ms) }
        XCTAssertTrue(det.interrupted)
        XCTAssertTrue(det.hasConfirmedInterrupt)
        XCTAssertTrue(det.hasActiveSpeechCandidate, "captured audio-thread interrupt must never look like silence")
    }

    func testVoicePCMBufferExpiredPrefixFloorBoundsSnapshotManualStopAndOverflow() {
        let sr = 16_000
        let quiet = [Float](repeating: 0.002, count: sr / 10)   // 100 ms
        let oldUgu = [Float](repeating: 0.60, count: sr / 10)   // distinct high amplitude 0.60
        let newSpeech = [Float](repeating: 0.22, count: sr / 10) // distinct moderate amplitude 0.22

        // 1. Expired unconfirmed "угу" sets floor under lock across currentTrimmedStartSample,
        //    snapshotRecentPCM (check_eot), and manual/forced takeDataAndReset(fromSample: 0).
        let buf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        for _ in 0..<3 { buf.appendMonoFloat(quiet, sampleRate: Double(sr)) }
        for _ in 0..<2 { buf.appendMonoFloat(oldUgu, sampleRate: Double(sr)) } // 200 ms "угу"
        var epCfg = VoiceSpeechEndpoint.Config()
        epCfg.ignoreInitialDuration = 0.0
        XCTAssertTrue(buf.promoteBargeInToRecording(endpointConfig: epCfg))
        for _ in 0..<8 { buf.appendMonoFloat(quiet, sampleRate: Double(sr)) } // 800 ms > 650 ms expires prefix

        let floorWithoutSpeech = buf.currentTrimmedStartSample()
        XCTAssertGreaterThan(floorWithoutSpeech, 0, "currentTrimmedStartSample must expose expired floor without speechDetected")
        let snapQuiet = decodeLEInt16(buf.snapshotRecentPCM(maxSeconds: 8.0))
        let maxQuiet = snapQuiet.map { abs(Int($0)) }.max() ?? 0
        XCTAssertLessThan(Double(maxQuiet) / 32768.0, 0.05, "snapshotRecentPCM must exclude expired 0.60 'угу'")

        // Speak new question at 0.22 amplitude: both snapshotRecentPCM and takeDataAndReset(fromSample: 0)
        // preserve the 0.22 question cleanly while excluding 0.60 "угу".
        for _ in 0..<4 { buf.appendMonoFloat(newSpeech, sampleRate: Double(sr)) }
        for _ in 0..<3 { buf.appendMonoFloat(quiet, sampleRate: Double(sr)) }
        let snapNew = decodeLEInt16(buf.snapshotRecentPCM(maxSeconds: 8.0))
        let snapMax = Double(snapNew.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(snapMax, 0.35, "check_eot snapshot must never contain expired 0.60 'угу'")
        XCTAssertGreaterThan(rms(snapNew) / 32768.0, 0.08, "check_eot snapshot must keep new 0.22 speech intact")

        let manualPCM = decodeLEInt16(buf.takeDataAndReset(fromSample: 0))
        let manualMax = Double(manualPCM.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(manualMax, 0.35, "forced stop fromSample=0 must never return expired 0.60 'угу'")
        XCTAssertGreaterThan(rms(manualPCM) / 32768.0, 0.08, "forced stop must keep new 0.22 speech intact")

        // 2. Boundary / overflow safety: fromSample at end, past end, and Int.max return empty Data (never whole buffer).
        for sampleOffset in [3_200, 5_000, Int.max] {
            let b = VoicePCMBuffer(endpointConfig: epCfg)
            for _ in 0..<2 { b.appendMonoFloat(newSpeech, sampleRate: Double(sr)) } // 3_200 samples
            XCTAssertTrue(b.takeDataAndReset(fromSample: sampleOffset).isEmpty, "OOB/Int.max fromSample must return empty Data")
        }

        // 3. Normal recording (no expired prefix) keeps full onset and recent context intact.
        let normal = VoicePCMBuffer(endpointConfig: epCfg)
        for _ in 0..<2 { normal.appendMonoFloat(quiet, sampleRate: Double(sr)) }
        for _ in 0..<3 { normal.appendMonoFloat(newSpeech, sampleRate: Double(sr)) }
        let normalSnap = decodeLEInt16(normal.snapshotRecentPCM(maxSeconds: 8.0))
        XCTAssertGreaterThanOrEqual(normalSnap.count, Int(0.45 * Double(sr)))
        XCTAssertGreaterThan(rms(normalSnap) / 32768.0, 0.12)
        let normalOut = decodeLEInt16(normal.takeDataAndReset(fromSample: 0))
        XCTAssertGreaterThanOrEqual(normalOut.count, Int(0.45 * Double(sr)))
    }

    func testVoicePCMBufferSlowMultiBurstRetainsFirstWordClickDoesNotResetPauseAndExpiredPromotesClean() {
        let sr = 16_000
        let chunkMs = 20
        let chunkSamples = sr * chunkMs / 1000
        func feed(_ buf: VoicePCMBuffer, amp: Float, ms: Int) {
            let chunk = [Float](repeating: amp, count: chunkSamples)
            for _ in 0..<(ms / chunkMs) { buf.appendMonoFloat(chunk, sampleRate: Double(sr)) }
        }

        // 1. Slow 200/100/200/100 ms with 600/600/600 ms pauses (20 ms chunks) confirms at ~2.4 s,
        //    retains Burst 1's 0.62 marker despite 2.0 s passive ring, and survives 2.4 s cancel wait.
        let slowInterrupts = SyncBox(0)
        let slowLimits = SyncBox(0)
        let slowBuf = VoicePCMBuffer(
            bargeInConfig: VoiceBargeInDetector.Config(),
            onLimitReached: { slowLimits.mutate { $0 += 1 } },
            onBargeInEvent: { event in if case .interrupt = event { slowInterrupts.mutate { $0 += 1 } } }
        )
        feed(slowBuf, amp: 0.002, ms: 2_500) // passive ring stays bounded at 2.0 s
        feed(slowBuf, amp: 0.62, ms: 200)    // distinct marker on first word
        feed(slowBuf, amp: 0.002, ms: 600)
        feed(slowBuf, amp: 0.26, ms: 100)
        feed(slowBuf, amp: 0.002, ms: 600)
        feed(slowBuf, amp: 0.26, ms: 200)
        feed(slowBuf, amp: 0.002, ms: 600)
        feed(slowBuf, amp: 0.26, ms: 100)    // 2.4 s -> multiBurst interrupt
        XCTAssertEqual(slowInterrupts.get(), 1, "200/100/200/100 with 600 ms pauses must interrupt at ~2.4 s")
        feed(slowBuf, amp: 0.24, ms: 2_400)  // full cancel-barrier wait headroom preserved
        XCTAssertEqual(slowLimits.get(), 0, "cancel wait after 2.4 s multi-burst must not overflow cap")
        XCTAssertTrue(slowBuf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config()))
        let slowSamples = decodeLEInt16(slowBuf.takeDataAndReset(fromSample: 0))
        let openingMax = Double(slowSamples.prefix(Int(0.90 * Double(sr))).map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertGreaterThan(openingMax, 0.50, "first word 0.62 marker must survive 2.4 s multi-burst + 2.4 s wait")
        XCTAssertGreaterThanOrEqual((slowSamples.count * 1000) / sr, 5_100)

        // 2. 20 ms click (< minLinked) after 600 ms silence must NOT reset pause or resurrect old "угу"
        //    in either VoiceBargeInDetector or PromotedCandidate (including a series of 20 ms clicks).
        let clickBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed(clickBuf, amp: 0.002, ms: 300)
        feed(clickBuf, amp: 0.60, ms: 200)  // old "угу"
        feed(clickBuf, amp: 0.002, ms: 600)
        feed(clickBuf, amp: 0.30, ms: 20)   // 20 ms click < 30 ms minLinked
        feed(clickBuf, amp: 0.002, ms: 450)
        XCTAssertFalse(clickBuf.hasActiveBargeInSpeechCandidate(), "20 ms click must not reset 600 ms silence")
        feed(clickBuf, amp: 0.22, ms: 400)  // real speech interrupts fresh without old "угу"
        XCTAssertTrue(clickBuf.hasConfirmedBargeInInterrupt())
        XCTAssertTrue(clickBuf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config()))
        let clickSamples = decodeLEInt16(clickBuf.takeDataAndReset(fromSample: 0))
        let clickMax = Double(clickSamples.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(clickMax, 0.35, "old 0.60 'угу' must not be resurrected through 20 ms click")

        var epCfg = VoiceSpeechEndpoint.Config()
        epCfg.ignoreInitialDuration = 0.0
        let promoClick = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed(promoClick, amp: 0.002, ms: 300)
        feed(promoClick, amp: 0.60, ms: 200)
        XCTAssertTrue(promoClick.promoteBargeInToRecording(endpointConfig: epCfg))
        feed(promoClick, amp: 0.002, ms: 300)
        for _ in 0..<3 {
            feed(promoClick, amp: 0.30, ms: 20)
            feed(promoClick, amp: 0.002, ms: 160)
        }
        feed(promoClick, amp: 0.22, ms: 400)
        let promoMax = Double(decodeLEInt16(promoClick.snapshotRecentPCM(maxSeconds: 8.0)).map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(promoMax, 0.35, "series of 20 ms clicks in PromotedCandidate must not keep old 0.60 'угу'")

        // 3. Candidate expiring right before promoteBargeInToRecording lock starts normal recording from clean buffer.
        let expBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed(expBuf, amp: 0.002, ms: 300)
        feed(expBuf, amp: 0.60, ms: 200)
        XCTAssertTrue(expBuf.hasActiveBargeInSpeechCandidate())
        feed(expBuf, amp: 0.002, ms: 700) // expires before promote acquires lock
        XCTAssertFalse(expBuf.hasActiveBargeInSpeechCandidate())
        XCTAssertTrue(expBuf.promoteBargeInToRecording(endpointConfig: epCfg))
        XCTAssertTrue(expBuf.snapshotRecentPCM(maxSeconds: 8.0).isEmpty, "expired promotion must start from clean empty buffer")
        XCTAssertTrue(expBuf.takeDataAndReset(fromSample: 0).isEmpty, "manual stop right after expired promotion must not return old 'угу'")
    }

    func testVoiceBargeInWindowRollPreservesDuckEndedLatestBurstAndBlocksOldUgu() {
        let sr = 16_000
        let f10 = sr / 100
        func feed10(_ buf: VoicePCMBuffer, amp: Float, ms: Int) {
            let chunk = [Float](repeating: amp, count: f10)
            for _ in 0..<(ms / 10) { buf.appendMonoFloat(chunk, sampleRate: Double(sr)) }
        }

        // 1. 10 ms PCM, bursts 200/100/100/100 ms with 630/630/620 ms silence (total 500 ms < 600 ms):
        //    at 2.51 s gap > 120 and window > 2500 collide -> must emit .backchannelEnded (never drop duck),
        //    roll window forward to Burst 4 (0.48 marker), drop Bursts 1..3 (0.62 marker), and keep Burst 4
        //    when continuation arrives 300 ms later. Also check +/-1 frame boundaries (620 vs 630 ms).
        for pause3 in [610, 620, 630] {
            let events = SyncBox<[VoiceBargeInDetector.Event]>([])
            let buf = VoicePCMBuffer(
                bargeInConfig: VoiceBargeInDetector.Config(),
                onBargeInEvent: { ev in events.mutate { $0.append(ev) } }
            )
            feed10(buf, amp: 0.002, ms: 300)
            feed10(buf, amp: 0.62, ms: 200)
            feed10(buf, amp: 0.002, ms: 630)
            feed10(buf, amp: 0.62, ms: 100)
            feed10(buf, amp: 0.002, ms: 630)
            feed10(buf, amp: 0.62, ms: 100)
            feed10(buf, amp: 0.002, ms: pause3)
            feed10(buf, amp: 0.48, ms: 100) // Burst 4 triggers duck, total 500 ms -> no interrupt
            XCTAssertFalse(buf.hasConfirmedBargeInInterrupt(), "500 ms total must not falsely interrupt")
            feed10(buf, amp: 0.002, ms: 300) // crosses 2.50/2.51 s boundary
            let evList = events.get()
            let duckCount = evList.filter { if case .duck = $0 { return true }; return false }.count
            let endCount = evList.filter { if case .backchannelEnded = $0 { return true }; return false }.count
            XCTAssertEqual(duckCount, 4, "all 4 bursts >= 100 ms ducked (pause3=\(pause3))")
            XCTAssertEqual(endCount, 4, "every duck including Burst 4 at 2.51 s must emit backchannelEnded (pause3=\(pause3))")
            XCTAssertTrue(buf.hasActiveBargeInSpeechCandidate(), "Burst 4 must carry forward into new window")

            // Continuation 300 ms after Burst 4 confirms with Burst 4 (0.48) preserved and Bursts 1..3 (0.62) dropped.
            feed10(buf, amp: 0.24, ms: 400)
            XCTAssertTrue(buf.hasConfirmedBargeInInterrupt())
            XCTAssertTrue(buf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config()))
            let samples = decodeLEInt16(buf.takeDataAndReset(fromSample: 0))
            let peak = Double(samples.map { abs(Int($0)) }.max() ?? 0) / 32768.0
            XCTAssertLessThan(peak, 0.56, "older 0.62 bursts from expired window must be dropped (pause3=\(pause3))")
            XCTAssertGreaterThan(peak, 0.40, "carried-over Burst 4 (0.48) must be preserved (pause3=\(pause3))")
        }

        // 2. Single-block event collapsing: .backchannelEnded followed by .candidateExpired in ONE 64 ms
        //    (1024-sample) block must never lose .backchannelEnded.
        var shortCfg = VoiceBargeInDetector.Config()
        shortCfg.phraseLinkGapDuration = 0.14
        let blockEvents = SyncBox<[VoiceBargeInDetector.Event]>([])
        let blockBuf = VoicePCMBuffer(
            bargeInConfig: shortCfg,
            onBargeInEvent: { ev in blockEvents.mutate { $0.append(ev) } }
        )
        feed10(blockBuf, amp: 0.002, ms: 300)
        feed10(blockBuf, amp: 0.30, ms: 120)
        feed10(blockBuf, amp: 0.002, ms: 110) // 110 ms silence so next 64 ms crosses BOTH 120 ms gap AND 140 ms link!
        blockBuf.appendMonoFloat([Float](repeating: 0.002, count: 1_024), sampleRate: Double(sr))
        XCTAssertFalse(blockBuf.hasActiveBargeInSpeechCandidate())
        if case .backchannelEnded = blockEvents.get().last {} else {
            XCTFail("64 ms block crossing gap + expiry must preserve backchannelEnded, got \(blockEvents.get())")
        }

        // 3. Same 200/100/100/100 window roll AFTER turn_done handoff (VoiceSpeechEndpoint.PromotedCandidate):
        //    old 0.62 bursts are trimmed out, Burst 4 (0.48) + continuation (+300 ms) are preserved.
        var epCfg = VoiceSpeechEndpoint.Config()
        epCfg.ignoreInitialDuration = 0.0
        let commitStart = SyncBox<Int?>(nil)
        let postBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed10(postBuf, amp: 0.002, ms: 300)
        feed10(postBuf, amp: 0.62, ms: 200)
        feed10(postBuf, amp: 0.002, ms: 630)
        feed10(postBuf, amp: 0.62, ms: 100)
        feed10(postBuf, amp: 0.002, ms: 630)
        feed10(postBuf, amp: 0.62, ms: 100)
        XCTAssertTrue(postBuf.promoteBargeInToRecording(
            endpointConfig: epCfg,
            onAutoCommit: { start in commitStart.mutate { $0 = start } }
        ))
        feed10(postBuf, amp: 0.002, ms: 620)
        feed10(postBuf, amp: 0.48, ms: 100) // Burst 4 finishes at 2.38 s
        feed10(postBuf, amp: 0.002, ms: 300) // crosses 2.51 s -> rolls to Burst 4, drops 0.62 bursts
        feed10(postBuf, amp: 0.24, ms: 400) // continuation confirms
        feed10(postBuf, amp: 0.002, ms: 1_200)
        let startIdx = commitStart.get() ?? -1
        XCTAssertGreaterThan(startIdx, 0, "rolled window after turn_done must trim expired 0.62 bursts")
        let postSamples = decodeLEInt16(postBuf.takeDataAndReset(fromSample: startIdx))
        let postPeak = Double(postSamples.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(postPeak, 0.56, "expired 0.62 bursts must be trimmed after turn_done roll")
        XCTAssertGreaterThan(postPeak, 0.40, "Burst 4 (0.48) must be preserved after turn_done roll")
    }

    func testVoiceWindowRollFloorMidBurstAndShortLinkedBeginningBeforeAndAfterTurnDone() {
        let sr = 16_000
        let f10 = sr / 100
        func feed10(_ buf: VoicePCMBuffer, amp: Float, ms: Int) {
            let chunk = [Float](repeating: amp, count: f10)
            for _ in 0..<(ms / 10) { buf.appendMonoFloat(chunk, sampleRate: Double(sr)) }
        }
        func peakOf(_ data: Data) -> Double {
            Double(decodeLEInt16(data).map { abs(Int($0)) }.max() ?? 0) / 32768.0
        }
        var epCfg = VoiceSpeechEndpoint.Config()
        epCfg.ignoreInitialDuration = 0.0

        // 1. Short gap (480 ms < 550 ms preRoll): 200/100/100/100 through 630/630/480, then 300 ms + 420 ms.
        //    Dropped Burst 3 (0.62 @ [1.56, 1.66]) must NEVER leak before turn_done, across roll->handoff, or after turn_done.
        let detBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed10(detBuf, amp: 0.002, ms: 300)
        feed10(detBuf, amp: 0.62, ms: 200); feed10(detBuf, amp: 0.002, ms: 630)
        feed10(detBuf, amp: 0.62, ms: 100); feed10(detBuf, amp: 0.002, ms: 630)
        feed10(detBuf, amp: 0.62, ms: 100); feed10(detBuf, amp: 0.002, ms: 480)
        feed10(detBuf, amp: 0.48, ms: 100); feed10(detBuf, amp: 0.002, ms: 300)
        feed10(detBuf, amp: 0.24, ms: 420)
        XCTAssertTrue(detBuf.hasConfirmedBargeInInterrupt())
        XCTAssertTrue(detBuf.promoteBargeInToRecording(endpointConfig: epCfg))
        let detPeak = peakOf(detBuf.takeDataAndReset(fromSample: 0))
        XCTAssertLessThan(detPeak, 0.56, "dropped 0.62 Burst 3 must not leak when gap=480ms < 550ms preRoll")
        XCTAssertGreaterThan(detPeak, 0.40, "Burst 4 (0.48) must stay intact")

        // 1b. Promote right AFTER roll (at 2.52 s), then finish remaining 20 ms pause + 420 ms speech.
        let rollPromoteCommit = SyncBox<Int?>(nil)
        let rollPromoteBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed10(rollPromoteBuf, amp: 0.002, ms: 300)
        feed10(rollPromoteBuf, amp: 0.62, ms: 200); feed10(rollPromoteBuf, amp: 0.002, ms: 630)
        feed10(rollPromoteBuf, amp: 0.62, ms: 100); feed10(rollPromoteBuf, amp: 0.002, ms: 630)
        feed10(rollPromoteBuf, amp: 0.62, ms: 100); feed10(rollPromoteBuf, amp: 0.002, ms: 480)
        feed10(rollPromoteBuf, amp: 0.48, ms: 100); feed10(rollPromoteBuf, amp: 0.002, ms: 280) // crosses 2.51 s roll
        XCTAssertTrue(rollPromoteBuf.promoteBargeInToRecording(
            endpointConfig: epCfg,
            onAutoCommit: { s in rollPromoteCommit.mutate { $0 = s } }
        ))
        feed10(rollPromoteBuf, amp: 0.002, ms: 20)
        feed10(rollPromoteBuf, amp: 0.24, ms: 420)
        feed10(rollPromoteBuf, amp: 0.002, ms: 1_200)
        let rpPeak = peakOf(rollPromoteBuf.takeDataAndReset(fromSample: rollPromoteCommit.get() ?? 0))
        XCTAssertLessThan(rpPeak, 0.56, "promotion right after roll must exclude dropped 0.62 Burst 3")
        XCTAssertGreaterThan(rpPeak, 0.40, "promotion right after roll must preserve 0.48 Burst 4")

        // 2. Mid-burst expiry sweep: B1[0,.2], B2[.8,.9], B3[1.45,1.55], B4[1.77,1.87], 420 ms at 2.48..2.52 (+ 2.53 negative).
        for tStartMs in [2_480, 2_490, 2_500, 2_510, 2_520, 2_530] {
            let pause4Ms = tStartMs - 1_870
            let shouldKeepB4 = tStartMs <= 2_520

            // 2a. Before turn_done (detector).
            let dBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
            feed10(dBuf, amp: 0.002, ms: 300)
            feed10(dBuf, amp: 0.62, ms: 200); feed10(dBuf, amp: 0.002, ms: 600)
            feed10(dBuf, amp: 0.62, ms: 100); feed10(dBuf, amp: 0.002, ms: 550)
            feed10(dBuf, amp: 0.62, ms: 100); feed10(dBuf, amp: 0.002, ms: 220)
            feed10(dBuf, amp: 0.48, ms: 100); feed10(dBuf, amp: 0.002, ms: pause4Ms)
            feed10(dBuf, amp: 0.24, ms: 420)
            XCTAssertTrue(dBuf.hasConfirmedBargeInInterrupt(), "detector must confirm at tStart=\(tStartMs)")
            XCTAssertTrue(dBuf.promoteBargeInToRecording(endpointConfig: epCfg))
            let dPeak = peakOf(dBuf.takeDataAndReset(fromSample: 0))
            XCTAssertLessThan(dPeak, 0.56, "detector must exclude 0.62 B3 at tStart=\(tStartMs)")
            if shouldKeepB4 {
                XCTAssertGreaterThan(dPeak, 0.40, "detector must keep 0.48 B4 at tStart=\(tStartMs)")
            } else {
                XCTAssertLessThan(dPeak, 0.35, "detector must drop 0.48 B4 when pause > 650 ms (tStart=\(tStartMs))")
            }

            // 2b. After turn_done (promoted endpoint).
            let pCommit = SyncBox<Int?>(nil)
            let pBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
            feed10(pBuf, amp: 0.002, ms: 300)
            feed10(pBuf, amp: 0.62, ms: 200); feed10(pBuf, amp: 0.002, ms: 600)
            feed10(pBuf, amp: 0.62, ms: 100); feed10(pBuf, amp: 0.002, ms: 550)
            feed10(pBuf, amp: 0.62, ms: 100); feed10(pBuf, amp: 0.002, ms: 220)
            feed10(pBuf, amp: 0.48, ms: 100)
            XCTAssertTrue(pBuf.promoteBargeInToRecording(
                endpointConfig: epCfg,
                onAutoCommit: { s in pCommit.mutate { $0 = s } }
            ))
            feed10(pBuf, amp: 0.002, ms: pause4Ms)
            feed10(pBuf, amp: 0.24, ms: 420)
            feed10(pBuf, amp: 0.002, ms: 1_200)
            let pPeak = peakOf(pBuf.takeDataAndReset(fromSample: pCommit.get() ?? 0))
            XCTAssertLessThan(pPeak, 0.56, "promoted must exclude 0.62 B3 at tStart=\(tStartMs)")
            if shouldKeepB4 {
                XCTAssertGreaterThan(pPeak, 0.40, "promoted must keep 0.48 B4 at tStart=\(tStartMs)")
            } else {
                XCTAssertLessThan(pPeak, 0.35, "promoted must drop 0.48 B4 when pause > 650 ms (tStart=\(tStartMs))")
            }
        }

        // 3. 30–79 ms linked beginning (50 ms @ [1.85, 1.90]) survives boundary with 600 ms pause,
        //    but does NOT count toward >= 80 ms / 600 ms multi-burst confirmation; 20 ms click stays a click.
        let shortKeepBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed10(shortKeepBuf, amp: 0.002, ms: 300)
        feed10(shortKeepBuf, amp: 0.62, ms: 200); feed10(shortKeepBuf, amp: 0.002, ms: 600)
        feed10(shortKeepBuf, amp: 0.62, ms: 100); feed10(shortKeepBuf, amp: 0.002, ms: 550)
        feed10(shortKeepBuf, amp: 0.62, ms: 100); feed10(shortKeepBuf, amp: 0.002, ms: 300)
        feed10(shortKeepBuf, amp: 0.48, ms: 50) // 50 ms linked beginning (30..79 ms)
        feed10(shortKeepBuf, amp: 0.002, ms: 600) // crosses 2.50 s -> keeps 50 ms B4, drops 0.62 B3
        feed10(shortKeepBuf, amp: 0.24, ms: 420)
        XCTAssertTrue(shortKeepBuf.hasConfirmedBargeInInterrupt())
        XCTAssertTrue(shortKeepBuf.promoteBargeInToRecording(endpointConfig: epCfg))
        let skPeak = peakOf(shortKeepBuf.takeDataAndReset(fromSample: 0))
        XCTAssertLessThan(skPeak, 0.56, "old 0.62 bursts dropped before 50 ms linked beginning")
        XCTAssertGreaterThan(skPeak, 0.40, "50 ms linked beginning (0.48) preserved across 600 ms pause")

        let noCountBuf = VoicePCMBuffer(bargeInConfig: VoiceBargeInDetector.Config())
        feed10(noCountBuf, amp: 0.002, ms: 300)
        feed10(noCountBuf, amp: 0.48, ms: 50); feed10(noCountBuf, amp: 0.002, ms: 600)
        feed10(noCountBuf, amp: 0.24, ms: 200); feed10(noCountBuf, amp: 0.002, ms: 150)
        feed10(noCountBuf, amp: 0.24, ms: 350) // 50+200+350 = 600 ms, but 50 ms is NOT substantive -> 2 < 3!
        XCTAssertFalse(noCountBuf.hasConfirmedBargeInInterrupt(), "30–79 ms burst must not count in >=80ms/600ms confirmation")
    }

    func testVoicePCMBufferInPlacePromotionAndAtomicSmartTurnCommit() throws {
        // 1. In-place promotion transitions the same VoicePCMBuffer from barge-in into recording
        //    with zero gap, keeping opening pre-roll + cancel-barrier speech + live continuation.
        let interrupts = SyncBox(0)
        let buf = VoicePCMBuffer(
            bargeInConfig: VoiceBargeInDetector.Config(),
            onBargeInEvent: { event in
                if case .interrupt = event { interrupts.mutate { $0 += 1 } }
            }
        )
        let quiet = [Float](repeating: 0.002, count: 1_600)
        for _ in 0..<3 { buf.appendMonoFloat(quiet, sampleRate: 16_000) }
        let opening = [Float](repeating: 0.30, count: 1_600)
        for _ in 0..<4 { buf.appendMonoFloat(opening, sampleRate: 16_000) }
        XCTAssertEqual(interrupts.get(), 1)
        // 2.3 s spoken during cancel barrier.
        let duringCancel = [Float](repeating: 0.35, count: 1_600)
        for _ in 0..<23 { buf.appendMonoFloat(duringCancel, sampleRate: 16_000) }

        let commitStart = SyncBox<Int?>(nil)
        var epCfg = VoiceSpeechEndpoint.Config()
        epCfg.ignoreInitialDuration = 0.0
        epCfg.smartTurnProbeDuration = 0.42
        let promoted = buf.promoteBargeInToRecording(
            endpointConfig: epCfg,
            onAutoCommit: { startSample in commitStart.mutate { $0 = startSample } }
        )
        XCTAssertTrue(promoted)
        // Continue live speech + trailing silence after promotion.
        let afterAck = [Float](repeating: 0.40, count: 1_600)
        for _ in 0..<3 { buf.appendMonoFloat(afterAck, sampleRate: 16_000) }
        for _ in 0..<13 { buf.appendMonoFloat(quiet, sampleRate: 16_000) }
        XCTAssertEqual(commitStart.get(), 0, "in-place promoted barge-in must commit from sample 0")
        let pcm = buf.takeDataAndReset(fromSample: commitStart.get() ?? 0)
        XCTAssertGreaterThanOrEqual(pcm.count, Int(4.3 * 16_000) * 2)

        // 2. Atomic tryTakeDataAndResetIfSpeechRevisionMatches refuses commit when speech resumed
        //    concurrently, defers early (< 0.96 s) Smart Turn approvals by persisting
        //    currentPauseCommitDuration on endpoint, cancels on 940 ms resume, and commits
        //    at >= 0.96 s (immediately on late response, or on ingest after early response).
        let probeRev = SyncBox<Int?>(nil)
        let stAutoCommit = SyncBox<Int?>(nil)
        var stCfg = VoiceSpeechEndpoint.Config()
        stCfg.smartTurnProbeDuration = 0.42
        stCfg.silenceCommitDuration = 1.15
        stCfg.smartTurnCommitDuration = 0.96
        let stBuf = VoicePCMBuffer(
            endpointConfig: stCfg,
            onAutoCommit: { startSample in stAutoCommit.mutate { $0 = startSample } },
            onEOTProbe: { _, rev in probeRev.mutate { $0 = rev } }
        )
        let quiet20 = [Float](repeating: 0.001, count: 320) // 20 ms @ 16 kHz
        let speech20 = [Float](repeating: 0.35, count: 320) // 20 ms @ 16 kHz
        for _ in 0..<10 { stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) }
        for _ in 0..<15 { stBuf.appendMonoFloat(speech20, sampleRate: 16_000) }
        for _ in 0..<25 { stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) } // 500 ms silence
        let rev1 = try XCTUnwrap(probeRev.get())

        // User resumes speaking on audio thread BEFORE Smart Turn commit acquires lock -> returns nil
        // and leaves all buffered PCM (before and after resumption) completely intact.
        for _ in 0..<5 { stBuf.appendMonoFloat(speech20, sampleRate: 16_000) }
        XCTAssertNil(stBuf.tryTakeDataAndResetIfSpeechRevisionMatches(rev1))
        XCTAssertNotEqual(stBuf.currentSpeechRevision(), rev1)
        let stillBuffered = stBuf.snapshotRecentPCM(maxSeconds: 8.0)
        XCTAssertGreaterThanOrEqual(
            stillBuffered.count,
            Int(0.85 * 16_000) * 2,
            "failed atomic revision check must keep buffered PCM intact"
        )

        // Next pause probes rev2; early approval at 500 ms (< 960 ms) returns nil without draining
        // and persists currentPauseCommitDuration = 0.96 on endpoint.
        for _ in 0..<25 { stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) } // 500 ms silence
        let rev2 = try XCTUnwrap(probeRev.get())
        XCTAssertNotEqual(rev2, rev1)
        XCTAssertNil(stBuf.tryTakeDataAndResetIfSpeechRevisionMatches(rev2), "early approval < 960 ms must defer")
        XCTAssertNil(stAutoCommit.get())
        // Silence up to 940 ms must still NOT commit; resuming speech at 940 ms cancels deferred commit.
        for _ in 0..<22 { stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) } // +440 ms = 940 ms
        XCTAssertNil(stAutoCommit.get(), "deferred Smart Turn commit must not fire at 940 ms")
        for _ in 0..<5 { stBuf.appendMonoFloat(speech20, sampleRate: 16_000) } // resume at 940 ms
        XCTAssertNil(stAutoCommit.get())
        XCTAssertNotEqual(stBuf.currentSpeechRevision(), rev2)
        XCTAssertNil(stBuf.tryTakeDataAndResetIfSpeechRevisionMatches(rev2), "stale revision after 940 ms resume must fail")

        // Next pause probes rev3; early approval at 500 ms persists 0.96 s and ingest auto-commits at 960 ms.
        for _ in 0..<25 { stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) } // 500 ms silence
        let rev3 = try XCTUnwrap(probeRev.get())
        XCTAssertNotEqual(rev3, rev2)
        XCTAssertNil(stBuf.tryTakeDataAndResetIfSpeechRevisionMatches(rev3))
        for _ in 0..<22 { stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) } // 940 ms
        XCTAssertNil(stAutoCommit.get(), "must still be waiting at 940 ms")
        stBuf.appendMonoFloat(quiet20, sampleRate: 16_000) // 960 ms (< 1150 ms regular VAD)
        let deferredStart = try XCTUnwrap(stAutoCommit.get(), "persisted 0.96 s Smart Turn target must commit at 960 ms")
        let deferredPCM = stBuf.takeDataAndReset(fromSample: deferredStart)
        XCTAssertGreaterThanOrEqual(deferredPCM.count, Int(2.8 * 16_000) * 2)

        // Late positive response arriving at >= 960 ms (< 1150 ms) commits atomically and immediately.
        let lateProbeRev = SyncBox<Int?>(nil)
        let lateAutoCommit = SyncBox<Int?>(nil)
        let lateBuf = VoicePCMBuffer(
            endpointConfig: stCfg,
            onAutoCommit: { startSample in lateAutoCommit.mutate { $0 = startSample } },
            onEOTProbe: { _, rev in lateProbeRev.mutate { $0 = rev } }
        )
        for _ in 0..<10 { lateBuf.appendMonoFloat(quiet20, sampleRate: 16_000) }
        for _ in 0..<15 { lateBuf.appendMonoFloat(speech20, sampleRate: 16_000) }
        for _ in 0..<48 { lateBuf.appendMonoFloat(quiet20, sampleRate: 16_000) } // 960 ms silence
        XCTAssertNil(lateAutoCommit.get(), "regular 1.15 s VAD must not have fired at 960 ms")
        let lateRev = try XCTUnwrap(lateProbeRev.get())
        let committed = lateBuf.tryTakeDataAndResetIfSpeechRevisionMatches(lateRev)
        XCTAssertNotNil(committed, "late Smart Turn approval at >= 960 ms must commit atomically")
        XCTAssertGreaterThanOrEqual(committed?.count ?? 0, Int(1.1 * 16_000) * 2)
        // Already committed -> second attempt returns nil and buffer is empty.
        XCTAssertNil(lateBuf.tryTakeDataAndResetIfSpeechRevisionMatches(lateRev))
        XCTAssertTrue(lateBuf.snapshotRecentPCM(maxSeconds: 8.0).isEmpty)

        // Clamp check: if regular silenceCommitDuration < 0.96 s, Smart Turn never extends past it.
        var shortCfg = VoiceSpeechEndpoint.Config()
        shortCfg.smartTurnProbeDuration = 0.42
        shortCfg.silenceCommitDuration = 0.80
        shortCfg.smartTurnCommitDuration = 0.96
        var shortEp = VoiceSpeechEndpoint(config: shortCfg)
        for _ in 0..<20 { _ = shortEp.ingest(rms: 0.002, sampleCount: 160) }
        for _ in 0..<20 { _ = shortEp.ingest(rms: 0.14, sampleCount: 160) }
        var shortRev: Int?
        for _ in 0..<45 {
            if case .probeEndOfTurn(_, let r) = shortEp.ingest(rms: 0.002, sampleCount: 160) { shortRev = r }
        }
        let sRev = try XCTUnwrap(shortRev)
        XCTAssertNil(shortEp.tryCommitProbedPause(expectedRevision: sRev))
        var clampedCommit = false
        for _ in 0..<35 { // 450 + 350 = 800 ms
            if case .commit = shortEp.ingest(rms: 0.002, sampleCount: 160) {
                clampedCommit = true
                break
            }
        }
        XCTAssertTrue(clampedCommit, "Smart Turn commit target must clamp to min(0.96, silenceCommitDuration)")
    }

    private struct SmartTurnPCMFixture {
        let buffer: VoicePCMBuffer
        let probeRev = SyncBox<Int?>(nil)
        let probeCount = SyncBox(0)
        let autoCommit = SyncBox<Int?>(nil)

        init(probeDuration: Double = 0.42) {
            var cfg = VoiceSpeechEndpoint.Config()
            cfg.smartTurnProbeDuration = probeDuration
            cfg.silenceCommitDuration = 1.15
            cfg.smartTurnCommitDuration = 0.96
            let pRev = probeRev
            let pCount = probeCount
            let commit = autoCommit
            self.buffer = VoicePCMBuffer(
                endpointConfig: cfg,
                onAutoCommit: { startSample in commit.mutate { $0 = startSample } },
                onEOTProbe: { _, rev in
                    pRev.mutate { $0 = rev }
                    pCount.mutate { $0 += 1 }
                }
            )
        }

        func feed(_ amplitude: Float, ms: Int) {
            precondition(ms >= 0 && ms % 20 == 0)
            let chunk = [Float](repeating: amplitude, count: 320) // 20 ms @ 16 kHz
            for _ in 0..<(ms / 20) {
                buffer.appendMonoFloat(chunk, sampleRate: 16_000)
            }
        }
    }

    func testVoicePCMBufferStaleRevisionApprovalNeverExtractsOrShortensNewPause() throws {
        // 1. After probe1 -> speech resume -> probe2, stale approval (rev1) arriving during the
        //    new pause at 1000 ms (within 960..1100 ms) must neither extract audio nor alter
        //    buffered PCM; matching rev2 then extracts all audio exactly once.
        let f1 = SmartTurnPCMFixture()
        f1.feed(0.001, ms: 200)
        f1.feed(0.48, ms: 300)
        f1.feed(0.001, ms: 500) // probe rev1
        let rev1 = try XCTUnwrap(f1.probeRev.get())
        f1.feed(0.28, ms: 200)  // resume -> rev2
        f1.feed(0.001, ms: 1_000) // probe rev2, < 1150 ms
        let rev2 = try XCTUnwrap(f1.probeRev.get())
        XCTAssertNotEqual(rev2, rev1)
        XCTAssertNil(f1.autoCommit.get(), "regular 1.15 s VAD must not have fired at 1000 ms")

        let beforeStale = f1.buffer.snapshotRecentPCM(maxSeconds: 8.0)
        XCTAssertGreaterThanOrEqual(beforeStale.count, Int(2.1 * 16_000) * 2)
        XCTAssertNil(
            f1.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(rev1),
            "stale rev1 approval during 1000 ms probed pause must not extract audio"
        )
        XCTAssertNil(f1.autoCommit.get())
        XCTAssertEqual(
            f1.buffer.snapshotRecentPCM(maxSeconds: 8.0),
            beforeStale,
            "rejected stale rev1 approval must leave buffered PCM completely untouched"
        )
        let extracted = try XCTUnwrap(
            f1.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(rev2),
            "matching rev2 approval at 1000 ms must extract full buffered audio"
        )
        XCTAssertEqual(extracted, beforeStale)
        XCTAssertNil(f1.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(rev2))
        XCTAssertTrue(f1.buffer.snapshotRecentPCM(maxSeconds: 8.0).isEmpty)

        // 2. Stale approval (oldRev) arriving at 500 ms of the new probed pause must NOT shorten
        //    the new pause from 1.15 s down to 0.96 s.
        let f2 = SmartTurnPCMFixture()
        f2.feed(0.001, ms: 200)
        f2.feed(0.48, ms: 300)
        f2.feed(0.001, ms: 500) // probe oldRev
        let oldRev = try XCTUnwrap(f2.probeRev.get())
        f2.feed(0.28, ms: 200)  // resume
        f2.feed(0.001, ms: 500) // probe newRev
        let newRev = try XCTUnwrap(f2.probeRev.get())
        XCTAssertNotEqual(newRev, oldRev)

        XCTAssertNil(f2.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(oldRev))
        f2.feed(0.001, ms: 500) // 1000 ms (> 960 ms, < 1150 ms)
        XCTAssertNil(f2.autoCommit.get(), "stale oldRev at 500 ms must not shorten new pause to 960 ms")
        XCTAssertGreaterThanOrEqual(f2.buffer.snapshotRecentPCM(maxSeconds: 8.0).count, Int(2.1 * 16_000) * 2)
        f2.feed(0.001, ms: 160) // 1160 ms -> regular 1.15 s VAD
        let regularStart = try XCTUnwrap(f2.autoCommit.get(), "regular 1.15 s pause must still commit")
        XCTAssertGreaterThanOrEqual(f2.buffer.takeDataAndReset(fromSample: regularStart).count, Int(2.2 * 16_000) * 2)
    }

    func testVoicePCMBufferUnprobedMatchingRevisionKeepsRegularPauseAndData() throws {
        // 1. No probe configured (smartTurnProbeDuration = 0): matching revision must neither
        //    shorten the pause at 500 ms nor extract audio at 1000 ms; data stays intact until 1.15 s.
        let noProbe = SmartTurnPCMFixture(probeDuration: 0.0)
        noProbe.feed(0.001, ms: 200)
        noProbe.feed(0.42, ms: 300)
        noProbe.feed(0.001, ms: 500)
        let curRev = noProbe.buffer.currentSpeechRevision()

        XCTAssertNil(noProbe.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(curRev))
        noProbe.feed(0.001, ms: 500) // 1000 ms
        XCTAssertNil(noProbe.autoCommit.get(), "unprobed matching revision at 500 ms must not shorten pause to 960 ms")
        let beforeAt1000 = noProbe.buffer.snapshotRecentPCM(maxSeconds: 8.0)
        XCTAssertGreaterThanOrEqual(beforeAt1000.count, Int(1.4 * 16_000) * 2)
        XCTAssertNil(
            noProbe.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(curRev),
            "unprobed matching revision at 1000 ms must not extract audio"
        )
        XCTAssertEqual(noProbe.buffer.snapshotRecentPCM(maxSeconds: 8.0), beforeAt1000)
        noProbe.feed(0.001, ms: 160) // 1160 ms
        let start1 = try XCTUnwrap(noProbe.autoCommit.get())
        XCTAssertGreaterThanOrEqual(noProbe.buffer.takeDataAndReset(fromSample: start1).count, Int(1.5 * 16_000) * 2)

        // 2. Smart Turn probe configured (0.42 s), but approval with matching revision arrives
        //    BEFORE the probe has fired (at 200 ms): must not persist 0.96 s shortcut.
        let early = SmartTurnPCMFixture(probeDuration: 0.42)
        early.feed(0.001, ms: 200)
        early.feed(0.42, ms: 300)
        early.feed(0.001, ms: 200) // < 420 ms
        XCTAssertEqual(early.probeCount.get(), 0)
        let preProbeRev = early.buffer.currentSpeechRevision()

        XCTAssertNil(early.buffer.tryTakeDataAndResetIfSpeechRevisionMatches(preProbeRev))
        early.feed(0.001, ms: 800) // 1000 ms (probe fired at 420 ms, no post-probe approval)
        XCTAssertEqual(early.probeCount.get(), 1)
        XCTAssertNil(early.autoCommit.get(), "matching revision before probe fired must not shorten pause to 960 ms")
        XCTAssertGreaterThanOrEqual(early.buffer.snapshotRecentPCM(maxSeconds: 8.0).count, Int(1.4 * 16_000) * 2)
        early.feed(0.001, ms: 160) // 1160 ms
        let start2 = try XCTUnwrap(early.autoCommit.get())
        XCTAssertGreaterThanOrEqual(early.buffer.takeDataAndReset(fromSample: start2).count, Int(1.5 * 16_000) * 2)
    }

    func testVoiceSpeechEndpointSmartTurnProbeExtendAndSpeechResumption() throws {
        var cfg = VoiceSpeechEndpoint.Config()
        cfg.smartTurnProbeDuration = 0.42
        cfg.silenceCommitDuration = 1.15
        cfg.extendedSilenceCommitDuration = 2.0
        var ep = VoiceSpeechEndpoint(config: cfg)
        let frame = 160 // 10 ms @ 16 kHz

        for _ in 0..<20 { _ = ep.ingest(rms: 0.002, sampleCount: frame) }
        for _ in 0..<20 { _ = ep.ingest(rms: 0.12, sampleCount: frame) }
        XCTAssertTrue(ep.speechDetected)

        // Silence reaches 420 ms -> emits single probeEndOfTurn without committing yet.
        var probedRev: Int?
        var probeCount = 0
        for _ in 0..<45 {
            if case .probeEndOfTurn(_, let rev) = ep.ingest(rms: 0.002, sampleCount: frame) {
                probedRev = rev
                probeCount += 1
            }
        }
        XCTAssertEqual(probeCount, 1)
        let rev1 = try XCTUnwrap(probedRev)

        // Extending pause on incomplete thought prevents commit at 1.15 s and lets user pause until 2.0 s.
        ep.extendCurrentPause(forRevision: rev1)
        var earlyCommit = false
        for _ in 0..<110 {
            if case .commit = ep.ingest(rms: 0.002, sampleCount: frame) { earlyCommit = true }
        }
        XCTAssertFalse(earlyCommit, "extended Smart Turn pause must not cut off thought at 1.15 s")

        // User resumes speaking -> speechResumed increments revision; stale extendCurrentPause is ignored.
        var resumedRev: Int?
        for _ in 0..<10 {
            if case .speechResumed(let r) = ep.ingest(rms: 0.14, sampleCount: frame) { resumedRev = r }
        }
        XCTAssertNotNil(resumedRev)
        XCTAssertNotEqual(resumedRev, rev1)
        ep.extendCurrentPause(forRevision: rev1) // stale revision must be no-op

        // Subsequent silence falls back to standard 1.15 s commit if Smart Turn never extends it.
        var finalCommit = false
        for _ in 0..<120 {
            if case .commit = ep.ingest(rms: 0.002, sampleCount: frame) {
                finalCommit = true
                break
            }
        }
        XCTAssertTrue(finalCommit)

        // Snapshot <= 8 s is non-destructive and capped at 256_000 bytes.
        let snapBuf = VoicePCMBuffer()
        let sec10 = [Float](repeating: 0.10, count: 16_000)
        for _ in 0..<10 { snapBuf.appendMonoFloat(sec10, sampleRate: 16_000) }
        let snap = snapBuf.snapshotRecentPCM(maxSeconds: 8.0)
        XCTAssertEqual(snap.count, 8 * 16_000 * 2)
        let full = snapBuf.takeDataAndReset()
        XCTAssertGreaterThan(full.count, snap.count, "snapshotRecentPCM must not drain buffer")
    }

    func testVoicePCMBufferPromotedShortPhraseFinishedDuringCancelStillAutoCommits() {
        // Even if the user finished a short phrase during the cancel barrier before promotion,
        // trailing silence after in-place promotion still auto-commits from sample 0.
        let interrupts = SyncBox(0)
        let buf = VoicePCMBuffer(
            bargeInConfig: VoiceBargeInDetector.Config(),
            onBargeInEvent: { event in
                if case .interrupt = event { interrupts.mutate { $0 += 1 } }
            }
        )
        let quiet = [Float](repeating: 0.001, count: 1_600)
        for _ in 0..<3 { buf.appendMonoFloat(quiet, sampleRate: 16_000) }
        let shortPhrase = [Float](repeating: 0.30, count: 1_600)
        for _ in 0..<4 { buf.appendMonoFloat(shortPhrase, sampleRate: 16_000) }
        XCTAssertEqual(interrupts.get(), 1)

        let shortCommit = SyncBox<Int?>(nil)
        var epCfg = VoiceSpeechEndpoint.Config()
        epCfg.ignoreInitialDuration = 0.0
        XCTAssertTrue(buf.promoteBargeInToRecording(
            endpointConfig: epCfg,
            onAutoCommit: { startSample in shortCommit.mutate { $0 = startSample } }
        ))
        XCTAssertEqual(buf.currentTrimmedStartSample(), 0)
        for _ in 0..<13 {
            buf.appendMonoFloat(quiet, sampleRate: 16_000)
        }
        XCTAssertEqual(shortCommit.get(), 0, "short phrase finished before promotion must still auto-commit from sample 0")
        let combined = buf.takeDataAndReset(fromSample: shortCommit.get() ?? 0)
        let combinedSamples = decodeLEInt16(combined)
        XCTAssertGreaterThan(rms(Array(combinedSamples.prefix(16_000))) / 32768.0, 0.12)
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

    func testVoicePCMBufferPostInterruptOverflowRejectsPromotionWhile2400msWaitSucceeds() {
        let quiet = [Float](repeating: 0.002, count: 1_600)
        let speech = [Float](repeating: 0.35, count: 1_600)

        // 1. Positive case: 2.4 s ACK/permission wait after interrupt stays under 5 s cap and promotes cleanly.
        let okLimits = SyncBox(0)
        let okInterrupts = SyncBox(0)
        let okBuf = VoicePCMBuffer(
            bargeInConfig: VoiceBargeInDetector.Config(),
            onLimitReached: { okLimits.mutate { $0 += 1 } },
            onBargeInEvent: { event in
                if case .interrupt = event { okInterrupts.mutate { $0 += 1 } }
            }
        )
        for _ in 0..<3 { okBuf.appendMonoFloat(quiet, sampleRate: 16_000) }
        for _ in 0..<4 { okBuf.appendMonoFloat(speech, sampleRate: 16_000) }
        XCTAssertEqual(okInterrupts.get(), 1)
        for _ in 0..<24 { okBuf.appendMonoFloat(speech, sampleRate: 16_000) }
        XCTAssertEqual(okLimits.get(), 0, "2.4 s post-interrupt wait must not overflow cap")
        XCTAssertTrue(okBuf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config()))
        let okPCM = okBuf.takeDataAndReset(fromSample: 0)
        // Exact input is 0.3 s quiet + 0.4 s speech + 2.4 s wait = 3.1 s (49_600 samples); allow minimal converter tolerance.
        let expectedSamples = (3 + 4 + 24) * 1_600
        let toleranceSamples = 320
        XCTAssertGreaterThanOrEqual(okPCM.count, (expectedSamples - toleranceSamples) * 2)
        XCTAssertLessThanOrEqual(okPCM.count, (expectedSamples + toleranceSamples) * 2)

        // 2. Overflow case: audio exceeding frozen pre-roll cap (5.0 s) marks overflow under lock,
        //    signals safe termination via onLimitReached, and forbids promotion (never splices gapped PCM).
        let overLimits = SyncBox(0)
        let overInterrupts = SyncBox(0)
        let overBuf = VoicePCMBuffer(
            bargeInConfig: VoiceBargeInDetector.Config(),
            onLimitReached: { overLimits.mutate { $0 += 1 } },
            onBargeInEvent: { event in
                if case .interrupt = event { overInterrupts.mutate { $0 += 1 } }
            }
        )
        for _ in 0..<3 { overBuf.appendMonoFloat(quiet, sampleRate: 16_000) }
        for _ in 0..<4 { overBuf.appendMonoFloat(speech, sampleRate: 16_000) }
        XCTAssertEqual(overInterrupts.get(), 1)
        // Push 4.5 s more (total > 5.0 s cap) so samples past cap are dropped.
        for _ in 0..<45 { overBuf.appendMonoFloat(speech, sampleRate: 16_000) }
        XCTAssertEqual(overLimits.get(), 1, "post-interrupt overflow must signal safe stop once")
        XCTAssertFalse(
            overBuf.promoteBargeInToRecording(endpointConfig: VoiceSpeechEndpoint.Config()),
            "overflowed barge-in buffer must refuse promotion so gapped PCM is never spliced"
        )
    }

    func testVoiceOutputBarrierTransitionLockBlocksConcurrentRecordingAndGuardsPathSwap() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Deterministic mid-transition race: after SH is released and before EX is acquired,
        //    concurrent recordingLock(root:) and sharedVoiceLock(root:) MUST both fail (nil).
        let lease1 = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLease(root: dir))
        var sawBlockedEXMidTransition = false
        var sawBlockedSHMidTransition = false
        var failed1 = false
        let ex1 = lease1.promoteToRecording(
            onTransitionAcquired: {
                sawBlockedEXMidTransition = VoiceOutputBarrier.recordingLock(root: dir) == nil
                sawBlockedSHMidTransition = VoiceOutputBarrier.sharedVoiceLock(root: dir) == nil
            },
            commit: { _ in true },
            onFailure: { failed1 = true }
        )
        XCTAssertTrue(sawBlockedEXMidTransition, "transition lock must block concurrent EX in SH->EX gap")
        XCTAssertTrue(sawBlockedSHMidTransition, "transition lock must block concurrent SH in SH->EX gap")
        XCTAssertFalse(failed1)
        let lock1 = try XCTUnwrap(ex1)
        XCTAssertNil(VoiceOutputBarrier.recordingLock(root: dir), "acquired EX lock must block competitors")
        try lock1.close()
        // Once EX is closed, both EX and transition lock are cleanly released.
        let probeAfter1 = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
        try probeAfter1.close()

        // 2. Player SH lock is never weakened: if another player still holds SH, EX fails and
        //    onFailure runs while the transition lock is STILL held, then transition is released.
        let playerSH = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLock(root: dir))
        let lease2 = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLease(root: dir))
        var transitionHeldDuringFailure = false
        let ex2 = lease2.promoteToRecording(
            commit: { _ in true },
            onFailure: {
                transitionHeldDuringFailure = VoiceOutputBarrier.recordingLock(root: dir) == nil
            }
        )
        XCTAssertNil(ex2, "active player SH lock must prevent EX promotion")
        XCTAssertTrue(transitionHeldDuringFailure, "onFailure must complete before releasing transition lock")
        try playerSH.close()
        let probeAfter2 = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
        try probeAfter2.close()

        // 3. Commit failure runs onFailure while transition+EX are held, then releases both cleanly.
        let lease3 = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLease(root: dir))
        var blockedDuringCommitFailure = false
        let ex3 = lease3.promoteToRecording(
            commit: { _ in false },
            onFailure: {
                blockedDuringCommitFailure = VoiceOutputBarrier.recordingLock(root: dir) == nil
            }
        )
        XCTAssertNil(ex3)
        XCTAssertTrue(blockedDuringCommitFailure)
        let probeAfter3 = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
        try probeAfter3.close()

        // 4. Busy transition lock acquired AFTER taking lease: onFailure must run BEFORE SH is released.
        //    Even if the external transition lock is closed inside onFailure, recordingLock must STILL fail
        //    because SH is still held; once promoteToRecording returns, EX becomes available.
        let leaseBusy = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLease(root: dir))
        let transPath = dir.appendingPathComponent("logs/voice-output-transition.lock").path
        let busyFD = Darwin.open(transPath, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_EXLOCK | O_CREAT, 0o600)
        XCTAssertGreaterThanOrEqual(busyFD, 0)
        XCTAssertNil(VoiceOutputBarrier.recordingLock(root: dir), "busy transition lock must block EX")
        var shStillBlockedEXDuringOnFailure = false
        var busyFailureCalled = false
        let exBusy = leaseBusy.promoteToRecording(
            commit: { _ in true },
            onFailure: {
                busyFailureCalled = true
                // Release external transition lock inside onFailure -> SH must still block EX!
                Darwin.close(busyFD)
                shStillBlockedEXDuringOnFailure = VoiceOutputBarrier.recordingLock(root: dir) == nil
            }
        )
        XCTAssertNil(exBusy)
        XCTAssertTrue(busyFailureCalled)
        XCTAssertTrue(shStillBlockedEXDuringOnFailure, "SH must stay held until onFailure finishes stopping the monitor")
        let probeAfterBusy = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
        try probeAfterBusy.close()

        // 5. Swapped output lock inode (unlinked & recreated) is rejected by promoteToRecording.
        let lease4 = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLease(root: dir))
        let outLockURL = dir.appendingPathComponent("logs/voice-output.lock")
        try FileManager.default.removeItem(at: outLockURL)
        FileManager.default.createFile(atPath: outLockURL.path, contents: Data())
        var swapFailed = false
        XCTAssertNil(lease4.promoteToRecording(commit: { _ in true }, onFailure: { swapFailed = true }))
        XCTAssertTrue(swapFailed, "swapped voice-output.lock inode must fail closed")

        // 6. Symlinked transition lock path is rejected by both recordingLock and promoteToRecording.
        let lease5 = try XCTUnwrap(VoiceOutputBarrier.sharedVoiceLease(root: dir))
        let decoy = dir.appendingPathComponent("decoy.lock")
        FileManager.default.createFile(atPath: decoy.path, contents: Data())
        try FileManager.default.removeItem(atPath: transPath)
        try FileManager.default.createSymbolicLink(atPath: transPath, withDestinationPath: decoy.path)
        XCTAssertNil(VoiceOutputBarrier.recordingLock(root: dir), "symlinked transition lock must fail closed")
        var symlinkFailed = false
        XCTAssertNil(lease5.promoteToRecording(commit: { _ in true }, onFailure: { symlinkFailed = true }))
        XCTAssertTrue(symlinkFailed, "symlinked transition lock must reject promotion")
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
