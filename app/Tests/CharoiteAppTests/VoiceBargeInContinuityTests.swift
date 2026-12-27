import AVFoundation
import Foundation
import XCTest
@testable import CharoiteApp

#if os(macOS)

/// Real `VoicePCMBuffer` + `VoiceOutputBarrier` + `VoiceModeService` continuity tests
/// covering end-of-speech barge-in handoff without duplicating test doubles.
@MainActor
final class VoiceBargeInContinuityTests: XCTestCase {
    private final class PCMBackedBargeInCapture: VoiceAudioCapturing {
        private var buffer: VoicePCMBuffer?
        private var callbacks: VoiceCaptureCallbacks?
        private var token: UInt64 = 0
        private(set) var isCapturing = false
        var aecEnabled = true
        var startCount = 0
        var promoteCount = 0
        var discardCount = 0
        var deferBargeInEvents = false
        var deferredBargeInEvents: [() -> Void] = []

        var hasActiveBargeInSpeechCandidate: Bool {
            isCapturing && aecEnabled && (buffer?.hasActiveBargeInSpeechCandidate() ?? false)
        }

        var hasConfirmedBargeInInterrupt: Bool {
            isCapturing && aecEnabled && (buffer?.hasConfirmedBargeInInterrupt() ?? false)
        }

        func start(onLimitReached: @escaping @MainActor () -> Void) throws {
            try start(callbacks: VoiceCaptureCallbacks(onLimitReached: onLimitReached))
        }

        func start(callbacks: VoiceCaptureCallbacks) throws {
            stopAndDiscard()
            token &+= 1
            let current = token
            startCount += 1
            self.callbacks = callbacks
            isCapturing = true
            let enableEndpoint = callbacks.onAutoCommit != nil || callbacks.onIdleTimeout != nil
            var epCfg: VoiceSpeechEndpoint.Config?
            if enableEndpoint {
                var cfg = VoiceSpeechEndpoint.Config()
                cfg.ignoreInitialDuration = 0.0
                cfg.smartTurnProbeDuration = callbacks.smartTurnProbeDuration
                epCfg = cfg
            }
            buffer = VoicePCMBuffer(
                endpointConfig: callbacks.bargeInConfig == nil ? epCfg : nil,
                bargeInConfig: callbacks.bargeInConfig,
                onLimitReached: { [weak self] in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onLimitReached()
                    }
                },
                onAutoCommit: { [weak self] startSample in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onAutoCommit?(startSample)
                    }
                },
                onIdleTimeout: { [weak self] in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onIdleTimeout?()
                    }
                },
                onSpeechDetected: { [weak self] active in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onSpeechDetected?(active)
                    }
                },
                onBargeInEvent: { [weak self] event in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        let deliver = { [weak self] in
                            guard let self, self.token == current, self.isCapturing else { return }
                            self.callbacks?.onBargeInEvent?(event)
                        }
                        if self.deferBargeInEvents {
                            self.deferredBargeInEvents.append(deliver)
                        } else {
                            deliver()
                        }
                    }
                },
                onEOTProbe: { [weak self] silenceSeconds, rev in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onEOTProbe?(silenceSeconds, rev)
                    }
                },
                onSpeechResumed: { [weak self] rev in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onSpeechResumed?(rev)
                    }
                }
            )
        }

        func promoteToRecording(callbacks: VoiceCaptureCallbacks) -> Bool {
            guard isCapturing, aecEnabled, let buf = buffer else { return false }
            token &+= 1
            let current = token
            promoteCount += 1
            self.callbacks = callbacks
            var cfg = VoiceSpeechEndpoint.Config()
            cfg.ignoreInitialDuration = 0.0
            cfg.smartTurnProbeDuration = callbacks.smartTurnProbeDuration
            return buf.promoteBargeInToRecording(
                endpointConfig: cfg,
                onLimitReached: { [weak self] in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onLimitReached()
                    }
                },
                onAutoCommit: { [weak self] startSample in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onAutoCommit?(startSample)
                    }
                },
                onIdleTimeout: { [weak self] in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onIdleTimeout?()
                    }
                },
                onSpeechDetected: { [weak self] active in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onSpeechDetected?(active)
                    }
                },
                onEOTProbe: { [weak self] silenceSeconds, rev in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onEOTProbe?(silenceSeconds, rev)
                    }
                },
                onSpeechResumed: { [weak self] rev in
                    MainActor.assumeIsolated {
                        guard let self, self.token == current, self.isCapturing else { return }
                        self.callbacks?.onSpeechResumed?(rev)
                    }
                }
            )
        }

        func feedBlock(_ samples: [Float]) {
            guard let buf = buffer, !samples.isEmpty else { return }
            buf.appendMonoFloat(samples, sampleRate: 16_000)
        }

        func feed(amplitude: Float, durationMs: Int, chunkMs: Int = 20) {
            guard let buf = buffer, durationMs > 0 else { return }
            let sr = 16_000
            var remaining = durationMs
            while remaining > 0 {
                let step = min(chunkMs, remaining)
                let samples = [Float](repeating: amplitude, count: sr * step / 1000)
                buf.appendMonoFloat(samples, sampleRate: Double(sr))
                remaining -= step
            }
        }

        func flushDeferredBargeInEvents() {
            let pending = deferredBargeInEvents
            deferredBargeInEvents.removeAll()
            for deliver in pending { deliver() }
        }

        func stopAndTakePCM() -> Data { stopAndTakePCM(fromSample: 0) }

        func stopAndTakePCM(fromSample: Int) -> Data {
            token &+= 1
            isCapturing = false
            callbacks = nil
            let data = buffer?.takeDataAndReset(fromSample: fromSample) ?? Data()
            buffer = nil
            return data
        }

        func stopAndTakePCMIfSpeechRevisionMatches(_ expectedRevision: Int) -> Data? {
            guard let data = buffer?.tryTakeDataAndResetIfSpeechRevisionMatches(expectedRevision) else {
                return nil
            }
            token &+= 1
            isCapturing = false
            callbacks = nil
            buffer = nil
            return data
        }

        func extendCurrentPause(forRevision revision: Int) {
            buffer?.extendCurrentPause(forRevision: revision)
        }

        func currentTrimmedStartSample() -> Int {
            buffer?.currentTrimmedStartSample() ?? 0
        }

        func snapshotRecentPCM(maxSeconds: Double) -> Data {
            buffer?.snapshotRecentPCM(maxSeconds: maxSeconds) ?? Data()
        }

        func stopAndDiscard() {
            token &+= 1
            discardCount += 1
            isCapturing = false
            callbacks = nil
            buffer?.discard()
            buffer = nil
        }
    }

    private func makeHarness(
        dir: URL,
        permissionProvider: @escaping @MainActor () -> Bool = { true }
    ) -> (
        service: VoiceModeService,
        transport: VoiceModeTests.FakeTransport,
        mainCapture: VoiceModeTests.FakeCapture,
        aecCapture: PCMBackedBargeInCapture,
        clock: VoiceTestScheduler,
        permChecks: () -> Int
    ) {
        let clock = VoiceTestScheduler()
        let transport = VoiceModeTests.FakeTransport()
        let mainCapture = VoiceModeTests.FakeCapture()
        let aecCapture = PCMBackedBargeInCapture()
        var checks = 0
        let service = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { transport },
            makeCapture: { mainCapture },
            makeBargeInCapture: { aecCapture },
            requestMicPermission: { cb in
                checks += 1
                cb(permissionProvider())
            },
            isMeetingActive: { false },
            scheduleTimer: clock.schedule
        )
        service.setHostVisible(UUID(), visible: true)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        return (service, transport, mainCapture, aecCapture, clock, { checks })
    }

    private func decodeLastSentPCM(_ transport: VoiceModeTests.FakeTransport) throws -> [Int16] {
        let line = try XCTUnwrap(transport.sentLines.last)
        let body = line.last == 0x0A ? Data(line.dropLast()) : line
        let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(obj["cmd"] as? String, "audio")
        let b64 = try XCTUnwrap(obj["pcm_s16le"] as? String)
        let pcm = try XCTUnwrap(Data(base64Encoded: b64))
        let count = pcm.count / 2
        var samples: [Int16] = []
        samples.reserveCapacity(count)
        pcm.withUnsafeBytes { raw in
            for i in 0..<count {
                samples.append(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self)))
            }
        }
        return samples
    }

    private func rms(_ slice: ArraySlice<Int16>) -> Double {
        guard !slice.isEmpty else { return 0 }
        let sumSq = slice.reduce(0.0) { acc, s in acc + Double(s) * Double(s) }
        return sqrt(sumSq / Double(slice.count))
    }

    func testEndOfSpeechNetWithPausePromotesSingleAECSessionAndPreservesFullPhrase() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let h = makeHarness(dir: dir)
        let mainStartsInit = h.mainCapture.startCount
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertEqual(h.aecCapture.startCount, 1)

        // Warm-up 300 ms quiet, then "Нет" (210 ms) starts 150 ms before speech_state(false).
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.32, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(h.aecCapture.isCapturing, "candidate at speech_state(false) keeps AEC open")

        // Confirmed turn_done with continuous auto-listen promotes the SAME AEC session (SH -> EX).
        let permBefore = h.permChecks()
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Когда?","answer_text":"В пятницу.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertFalse(h.service.speechDetected)
        XCTAssertEqual(h.permChecks(), permBefore + 1, "turn_done handoff must re-check mic permission")
        XCTAssertEqual(h.aecCapture.startCount, 1, "must reuse existing AEC session without restart")
        XCTAssertEqual(h.aecCapture.promoteCount, 1)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit, "must not start a fresh main capture")
        XCTAssertNil(VoiceOutputBarrier.recordingLock(root: dir), "promoted session must hold EX lock")

        // Remaining 60 ms of "Нет", 350 ms comma pause (> 130 ms backchannel gap), 470 ms "не пятница", then silence.
        h.aecCapture.feed(amplitude: 0.32, durationMs: 60)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 350)
        h.clock.advance(by: 0.60) // Old tail timer must be cancelled and harmless.
        XCTAssertEqual(h.service.phase, .recording)
        h.aecCapture.feed(amplitude: 0.36, durationMs: 470)
        XCTAssertTrue(h.service.speechDetected, "continuation 'не пятница' confirms promoted candidate")
        let sentBeforeCommit = h.transport.sentLines.count
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_200)

        XCTAssertEqual(h.service.phase, .processing)
        XCTAssertEqual(h.transport.sentLines.count, sentBeforeCommit + 1)
        let samples = try decodeLastSentPCM(h.transport)
        let durationMs = (samples.count * 1000) / 16_000
        // 300 ms pre-roll + 210 ms "Нет" + 350 ms pause + 470 ms "не пятница" + 1150 ms commit silence ≈ 2480 ms.
        XCTAssertGreaterThanOrEqual(durationMs, 2_350, "sent PCM must keep opening 'Нет', pause, and continuation")
        XCTAssertGreaterThan(rms(samples[Int(0.25 * 16_000)..<Int(0.55 * 16_000)]) / 32768.0, 0.20, "opening 'Нет' intact")
        XCTAssertGreaterThan(rms(samples[Int(0.85 * 16_000)..<Int(1.30 * 16_000)]) / 32768.0, 0.25, "'не пятница' intact")
        h.service.closeSession()
    }

    func testSingleAndDoubleUguAtEndOfSpeechNeverAutoSendAndTrimPrefixBeforeLaterQuestion() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let h = makeHarness(dir: dir)
        let mainStartsInit = h.mainCapture.startCount

        // 1. Single "угу" (210 ms) + silence never auto-sends; later real question trims old "угу" prefix.
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.28, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Ок","answer_text":"Хорошо.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit)

        let sentAfterPromote1 = h.transport.sentLines.count
        h.aecCapture.feed(amplitude: 0.28, durationMs: 60) // finishes 210 ms "угу"
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_500)
        XCTAssertEqual(h.service.phase, .recording, "single 'угу' + silence must not commit")
        XCTAssertFalse(h.service.speechDetected)
        XCTAssertEqual(h.transport.sentLines.count, sentAfterPromote1)

        // Later real question after > 650 ms pause must commit cleanly with the old "угу" trimmed off.
        h.aecCapture.feed(amplitude: 0.42, durationMs: 500)
        XCTAssertTrue(h.service.speechDetected)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_200)
        XCTAssertEqual(h.service.phase, .processing)
        XCTAssertEqual(h.transport.sentLines.count, sentAfterPromote1 + 1)
        let laterSamples = try decodeLastSentPCM(h.transport)
        let laterDurationMs = (laterSamples.count * 1000) / 16_000
        // ~350 ms pre-roll + 500 ms new question + 1150 ms silence ≈ 2000 ms (old "угу" from 1.5 s earlier is cut off).
        XCTAssertLessThanOrEqual(laterDurationMs, 2_250, "expired 'угу' prefix must be trimmed before later question")
        XCTAssertGreaterThanOrEqual(laterDurationMs, 1_850)

        // 2. Double "угу" (320 ms + 450 ms pause + 320 ms) + silence never auto-sends.
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.28, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Дальше","answer_text":"Понял.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit, "second turn handoff still needs zero fresh starts")

        let sentAfterPromote2 = h.transport.sentLines.count
        h.aecCapture.feed(amplitude: 0.28, durationMs: 170) // 320 ms first "угу"
        h.aecCapture.feed(amplitude: 0.002, durationMs: 450)
        h.aecCapture.feed(amplitude: 0.28, durationMs: 320) // 320 ms second "угу"
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_600)
        XCTAssertEqual(h.service.phase, .recording, "double 'угу' + silence must never auto-send")
        XCTAssertFalse(h.service.speechDetected)
        XCTAssertEqual(h.transport.sentLines.count, sentAfterPromote2)
        h.service.closeSession()
    }

    func testAudioThreadInterruptBeforeMainCallbackSurvivesSpeechStateFalseTurnDoneAndDeniedPerm() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        var grantPerm = true
        let h = makeHarness(dir: dir, permissionProvider: { grantPerm })
        let mainStartsInit = h.mainCapture.startCount

        // 1. Audio thread catches .interrupt before main callback runs; speech_state(false) must NOT drop it.
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.deferBargeInEvents = true
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.35, durationMs: 400)
        XCTAssertTrue(h.aecCapture.hasConfirmedBargeInInterrupt)
        XCTAssertTrue(h.aecCapture.hasActiveBargeInSpeechCandidate)

        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(h.aecCapture.isCapturing, "already-interrupted frozen pre-roll must never be treated as silence")
        let cancelLine = try XCTUnwrap(h.transport.sentLines.last)
        let cancelObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(cancelLine.dropLast())) as? [String: Any])
        XCTAssertEqual(cancelObj["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelObj["cancel_id"] as? String)

        // Late queued .interrupt callback is a harmless no-op; matching cancelled promotes in place.
        h.aecCapture.flushDeferredBargeInEvents()
        h.transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertTrue(h.service.speechDetected)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit)

        // 2. Audio thread catches .interrupt before main callback runs; turn_done promotes directly with speechDetected=true.
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.35, durationMs: 400)
        XCTAssertTrue(h.aecCapture.hasConfirmedBargeInInterrupt)
        let sentBeforeTurnDone = h.transport.sentLines.count
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ответ.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertTrue(h.service.speechDetected, "already-confirmed interrupt at turn_done must start in hearing state")
        XCTAssertEqual(h.transport.sentLines.count, sentBeforeTurnDone, "no cancel needed after turn_done")
        h.aecCapture.flushDeferredBargeInEvents()
        XCTAssertEqual(h.service.phase, .recording)

        // 3. Revoked mic permission on turn_done re-check fails closed and releases SH so EX is immediately available.
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.deferBargeInEvents = false
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.30, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        grantPerm = false
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ответ.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        if case .error = h.service.phase {} else { XCTFail("revoked mic permission must fail closed") }
        XCTAssertFalse(h.aecCapture.isCapturing)
        let probeEX = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
        try probeEX.close()
    }

    func testTurnDonePromotionAbortsWhenMeetingOrDictationStartsMidTransition() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Meeting or dictation flips while async mic permission re-check is in flight.
        for flipMeeting in [true, false] {
            var meetingActive = false
            var dictationActive = false
            var pendingPerm: (@MainActor (Bool) -> Void)?
            var deferPerm = false
            let transport = VoiceModeTests.FakeTransport()
            let aecCapture = PCMBackedBargeInCapture()
            let service = VoiceModeService(
                reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
                reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
                makeTransport: { transport },
                makeCapture: { VoiceModeTests.FakeCapture() },
                makeBargeInCapture: { aecCapture },
                requestMicPermission: { cb in
                    if deferPerm { pendingPerm = cb } else { cb(true) }
                },
                isMeetingActive: { meetingActive },
                isDictationActive: { dictationActive },
                scheduleTimer: VoiceTestScheduler().schedule
            )
            service.setHostVisible(UUID(), visible: true)
            service.toggleRecordOrSend()
            transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
            service.toggleRecordOrSend()
            transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
            aecCapture.feed(amplitude: 0.002, durationMs: 300)
            aecCapture.feed(amplitude: 0.30, durationMs: 150)
            transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
            deferPerm = true
            transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
            XCTAssertEqual(service.phase, .requestingPermission)
            let resumePerm = try XCTUnwrap(pendingPerm)
            if flipMeeting { meetingActive = true } else { dictationActive = true }
            resumePerm(true)
            XCTAssertFalse(aecCapture.isCapturing, "mid-transition barrier must tear down AEC monitor")
            XCTAssertEqual(aecCapture.promoteCount, 0)
            XCTAssertEqual(service.phase, flipMeeting ? .pausedForMeeting : .ready)
            let ex = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
            try ex.close()
            service.closeSession()
        }

        // 2. Meeting or dictation flips right inside SH->EX commit (5th barrier check during turn_done).
        for flipMeeting in [true, false] {
            var meetingActive = false
            var dictationActive = false
            var guardChecks = 0
            let transport = VoiceModeTests.FakeTransport()
            let aecCapture = PCMBackedBargeInCapture()
            let service = VoiceModeService(
                reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
                reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
                makeTransport: { transport },
                makeCapture: { VoiceModeTests.FakeCapture() },
                makeBargeInCapture: { aecCapture },
                requestMicPermission: { $0(true) },
                isMeetingActive: {
                    if flipMeeting && guardChecks > 0 {
                        guardChecks -= 1
                        if guardChecks == 0 { meetingActive = true }
                    }
                    return meetingActive
                },
                isDictationActive: {
                    if !flipMeeting && guardChecks > 0 {
                        guardChecks -= 1
                        if guardChecks == 0 { dictationActive = true }
                    }
                    return dictationActive
                },
                scheduleTimer: VoiceTestScheduler().schedule
            )
            service.setHostVisible(UUID(), visible: true)
            service.toggleRecordOrSend()
            transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
            service.toggleRecordOrSend()
            transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
            aecCapture.feed(amplitude: 0.002, durationMs: 300)
            aecCapture.feed(amplitude: 0.30, durationMs: 150)
            transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
            // handleCompletedTurn(1) + beginPermission(2) + callback(3) + startAudioCapture(4) + commit(5).
            guardChecks = 5
            transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
            XCTAssertFalse(aecCapture.isCapturing, "commit-time barrier flip must abort SH->EX promotion cleanly")
            XCTAssertEqual(aecCapture.promoteCount, 0, "promoteToRecording must not run after barrier flips")
            XCTAssertEqual(service.phase, flipMeeting ? .pausedForMeeting : .ready)
            let ex = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
            try ex.close()
            service.closeSession()
        }
    }

    func testDelayedBoundaryAfterSpeechStateFalsePreservesNetAndStopsOnCandidateExpiry() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let h = makeHarness(dir: dir)
        let mainStartsInit = h.mainCapture.startCount

        // 1. "Нет" (210 ms) starts 150 ms before speech_state(false); next speech_state(true)/turn_done
        //    is delayed > 400 ms. Bounded <=1.4 s tail preserves "Нет", 350 ms pause, and 470 ms "не пятница".
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.32, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.clock.advance(by: 0.45) // past old 400 ms limit while boundary is delayed
        XCTAssertTrue(h.aecCapture.isCapturing, "active candidate must survive delayed boundary past 400 ms")

        h.aecCapture.feed(amplitude: 0.32, durationMs: 60)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 350)
        h.aecCapture.feed(amplitude: 0.36, durationMs: 470)
        let cancelLine = try XCTUnwrap(h.transport.sentLines.last)
        let cancelObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(cancelLine.dropLast())) as? [String: Any])
        XCTAssertEqual(cancelObj["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelObj["cancel_id"] as? String)
        h.transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit, "delayed-boundary interrupt promotes without restart")

        let sentBeforeCommit = h.transport.sentLines.count
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_200)
        XCTAssertEqual(h.transport.sentLines.count, sentBeforeCommit + 1)
        let pcm = try decodeLastSentPCM(h.transport)
        XCTAssertGreaterThan(rms(pcm[Int(0.25 * 16_000)..<Int(0.55 * 16_000)]) / 32768.0, 0.20, "opening 'Нет' intact")
        XCTAssertGreaterThan(rms(pcm[Int(0.85 * 16_000)..<Int(1.30 * 16_000)]) / 32768.0, 0.25, "'не пятница' intact")

        // 2. Single "угу" followed by silence during delayed boundary closes immediately on .candidateExpired
        //    (before the 1.4 s hard cap) and releases SH so EX is immediately available.
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.28, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.aecCapture.feed(amplitude: 0.28, durationMs: 60)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 700) // > 650 ms triggers .candidateExpired
        XCTAssertFalse(h.aecCapture.isCapturing, "candidate expiry must stop AEC immediately without waiting 1.4 s")
        let ex = try XCTUnwrap(VoiceOutputBarrier.recordingLock(root: dir))
        try ex.close()
        h.service.closeSession()
    }

    func testChoppedMultiWordCorrectionConfirmsAcrossTurnDoneHandoffAndRejectsNoise() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let h = makeHarness(dir: dir)
        let mainStartsInit = h.mainCapture.startCount

        // 1. Chopped correction 200, 100, 300, 300 ms with 150 ms pauses spanning turn_done handoff.
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.30, durationMs: 150)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertFalse(h.service.speechDetected)

        let sentBefore = h.transport.sentLines.count
        h.aecCapture.feed(amplitude: 0.30, durationMs: 50)  // finishes burst 1 (200 ms)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 150)
        h.aecCapture.feed(amplitude: 0.30, durationMs: 100) // burst 2 (100 ms)
        XCTAssertFalse(h.service.speechDetected, "only 2 bursts / 300 ms active must not confirm yet")
        h.aecCapture.feed(amplitude: 0.002, durationMs: 150)
        h.aecCapture.feed(amplitude: 0.32, durationMs: 300) // burst 3 (300 ms -> 3 bursts, 600 ms active)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 150)
        h.aecCapture.feed(amplitude: 0.32, durationMs: 300) // burst 4 (300 ms)
        XCTAssertTrue(h.service.speechDetected, "chopped 200/100/300/300 ms correction must confirm across handoff")
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_200)
        XCTAssertEqual(h.service.phase, .processing)
        XCTAssertEqual(h.transport.sentLines.count, sentBefore + 1)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit)
        let pcm = try decodeLastSentPCM(h.transport)
        XCTAssertGreaterThan(rms(pcm[Int(0.25 * 16_000)..<Int(0.55 * 16_000)]) / 32768.0, 0.18, "burst 1 preserved")

        // 2. Short 50 ms noise clicks after turn_done handoff must NOT confirm; expired high-amplitude "угу"
        //    is excluded from manual Send (toggleRecordOrSend).
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300)
        h.aecCapture.feed(amplitude: 0.60, durationMs: 150) // distinct 0.60 amplitude
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.transport.emitLine(#"{"type":"turn_done","user_text":"Ок","answer_text":"Ок.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        h.aecCapture.feed(amplitude: 0.60, durationMs: 50)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 150)
        for _ in 0..<4 {
            h.aecCapture.feed(amplitude: 0.30, durationMs: 50) // < 80 ms noise click
            h.aecCapture.feed(amplitude: 0.002, durationMs: 150)
        }
        XCTAssertFalse(h.service.speechDetected, "short <80 ms clicks must never confirm")
        h.aecCapture.feed(amplitude: 0.002, durationMs: 700) // expires prefix
        let snapAfterExpiry = h.aecCapture.snapshotRecentPCM(maxSeconds: 8.0)
        let snapSamples: [Int16] = snapAfterExpiry.withUnsafeBytes { raw in
            (0..<(snapAfterExpiry.count / 2)).map { Int16(littleEndian: raw.loadUnaligned(fromByteOffset: $0 * 2, as: Int16.self)) }
        }
        let maxSnap = Double(snapSamples.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(maxSnap, 0.35, "snapshotRecentPCM must not leak expired 0.60 'угу'")
        // Manual Send (toggleRecordOrSend) after expired "угу" also excludes 0.60 while keeping 0.22 speech.
        h.aecCapture.feed(amplitude: 0.22, durationMs: 300)
        h.service.toggleRecordOrSend()
        let manualPCM = try decodeLastSentPCM(h.transport)
        let manualMax = Double(manualPCM.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(manualMax, 0.35, "manual Send must never leak expired 0.60 'угу'")
        XCTAssertGreaterThan(rms(manualPCM[...]) / 32768.0, 0.08, "manual Send must keep 0.22 speech")
        h.service.closeSession()
    }

    func testSlowMultiBurstOverSpeechStateFalseWithPerBlockClockAndExpiredPermissionRace() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Slow 200/100/200/100 ms with 600/600/600 ms silence over speech_state(false),
        //    advancing virtual clock by 20 ms on every 20 ms PCM block.
        let h = makeHarness(dir: dir)
        let mainStartsInit = h.mainCapture.startCount
        func feedWithClock(amp: Float, ms: Int) {
            for _ in 0..<(ms / 20) {
                h.aecCapture.feed(amplitude: amp, durationMs: 20, chunkMs: 20)
                h.clock.advance(by: 0.02)
            }
        }

        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        feedWithClock(amp: 0.002, ms: 1_000)
        feedWithClock(amp: 0.62, ms: 40) // Burst 1 starts right before speech_state(false)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        feedWithClock(amp: 0.62, ms: 160) // finishes 200 ms Burst 1 (distinct 0.62 marker)
        feedWithClock(amp: 0.002, ms: 600)
        feedWithClock(amp: 0.26, ms: 100)
        feedWithClock(amp: 0.002, ms: 600)
        feedWithClock(amp: 0.26, ms: 200)
        feedWithClock(amp: 0.002, ms: 600)
        feedWithClock(amp: 0.26, ms: 100) // ~2.36 s after false -> confirms inside <= 2.5 s tail
        XCTAssertTrue(h.aecCapture.isCapturing, "active slow multi-burst must not be cut off by 1.4 s timer")
        let cancelLine = try XCTUnwrap(h.transport.sentLines.last)
        let cancelObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(cancelLine.dropLast())) as? [String: Any])
        XCTAssertEqual(cancelObj["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelObj["cancel_id"] as? String)
        h.transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(h.service.phase, .recording)
        XCTAssertTrue(h.service.speechDetected)
        XCTAssertEqual(h.mainCapture.startCount, mainStartsInit)
        let sentBefore = h.transport.sentLines.count
        feedWithClock(amp: 0.002, ms: 1_200)
        XCTAssertEqual(h.transport.sentLines.count, sentBefore + 1)
        let slowPCM = try decodeLastSentPCM(h.transport)
        let firstWordMax = Double(slowPCM.prefix(Int(0.90 * 16_000)).map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertGreaterThan(firstWordMax, 0.50, "opening 0.62 first word must survive 2.4 s phrase over speech_state(false)")
        h.service.closeSession()

        // 2. Candidate alive at turn_done canPromote, then expires during async requestMicPermission before lock:
        //    promotes in place with zero restart from a completely clean empty buffer (no stale 0.60 "угу").
        var pendingPerm: (@MainActor (Bool) -> Void)?
        var deferPerm = false
        let transport = VoiceModeTests.FakeTransport()
        let mainCap = VoiceModeTests.FakeCapture()
        let aecCap = PCMBackedBargeInCapture()
        let svc = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { transport },
            makeCapture: { mainCap },
            makeBargeInCapture: { aecCap },
            requestMicPermission: { cb in if deferPerm { pendingPerm = cb } else { cb(true) } },
            isMeetingActive: { false },
            scheduleTimer: VoiceTestScheduler().schedule
        )
        svc.setHostVisible(UUID(), visible: true)
        svc.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        let mainStarts2 = mainCap.startCount
        svc.toggleRecordOrSend()
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        aecCap.feed(amplitude: 0.002, durationMs: 300)
        aecCap.feed(amplitude: 0.60, durationMs: 200)
        aecCap.feed(amplitude: 0.002, durationMs: 550) // still alive (<= 650 ms)
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        deferPerm = true
        transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(svc.phase, .requestingPermission)
        let resumePerm = try XCTUnwrap(pendingPerm)
        aecCap.feed(amplitude: 0.002, durationMs: 150) // 550 + 150 = 700 > 650 ms -> expires before promote lock
        XCTAssertFalse(aecCap.hasActiveBargeInSpeechCandidate)
        resumePerm(true)
        XCTAssertEqual(svc.phase, .recording)
        XCTAssertFalse(svc.speechDetected)
        XCTAssertEqual(mainCap.startCount, mainStarts2, "expired-during-permission promotion must not restart capture")
        XCTAssertTrue(aecCap.snapshotRecentPCM(maxSeconds: 8.0).isEmpty, "clean buffer after mid-permission expiry")
        aecCap.feed(amplitude: 0.22, durationMs: 300)
        svc.toggleRecordOrSend()
        let cleanPCM = try decodeLastSentPCM(transport)
        let cleanMax = Double(cleanPCM.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(cleanMax, 0.35, "stale 0.60 'угу' must never leak after mid-permission expiry")
        XCTAssertGreaterThan(rms(cleanPCM[...]) / 32768.0, 0.08)
        svc.closeSession()
    }

    func testDuckEndedReachesTransportOnWindowRollAnd1024SampleTapConfirmsAt2500ms() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Continuous playback, 10 ms PCM, 200/100/100/100 with 630/630/620 silence:
        //    transport receives barge_in ended=true for Burst 4 at 2.51 s (no stuck duck, no false cancel),
        //    and continuation +300 ms later preserves Burst 4 (0.48) while dropping Bursts 1..3 (0.62).
        let h = makeHarness(dir: dir)
        h.service.toggleRecordOrSend()
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        let sentBefore = h.transport.sentLines.count
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.62, durationMs: 200, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 630, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.62, durationMs: 100, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 630, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.62, durationMs: 100, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 620, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.48, durationMs: 100, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300, chunkMs: 10)

        let bargeObjs = try h.transport.sentLines.dropFirst(sentBefore).map { line -> [String: Any] in
            let body = line.last == 0x0A ? Data(line.dropLast()) : line
            return try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        }
        XCTAssertTrue(bargeObjs.allSatisfy { ($0["cmd"] as? String) == "barge_in" }, "no false cancel on 500 ms total")
        XCTAssertEqual(bargeObjs.filter { ($0["ended"] as? Bool) == false }.count, 4)
        XCTAssertEqual(bargeObjs.filter { ($0["ended"] as? Bool) == true }.count, 4, "ended=true must reach transport for Burst 4")
        XCTAssertEqual(bargeObjs.last?["ended"] as? Bool, true)

        // Continuation 300 ms after Burst 4 interrupts and preserves Burst 4 (0.48) without old 0.62 bursts.
        h.aecCapture.feed(amplitude: 0.24, durationMs: 400, chunkMs: 10)
        let cancelLine = try XCTUnwrap(h.transport.sentLines.last)
        let cancelObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(cancelLine.dropLast())) as? [String: Any])
        XCTAssertEqual(cancelObj["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelObj["cancel_id"] as? String)
        h.transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        h.aecCapture.feed(amplitude: 0.002, durationMs: 1_200, chunkMs: 10)
        let rolledPCM = try decodeLastSentPCM(h.transport)
        let rolledPeak = Double(rolledPCM.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(rolledPeak, 0.56, "expired 0.62 bursts must not appear in sent PCM")
        XCTAssertGreaterThan(rolledPeak, 0.40, "carried Burst 4 (0.48) must appear in sent PCM")

        // 2. Repeated speech_state(false) without true after duck must deliver ended=true immediately
        //    on backchannelEnded (130 ms, duration_s ~= 0.12, capture still alive) — not via late
        //    candidateExpired compensation (duration_s = 0.0) — and stop cleanly by 700 ms without
        //    duplicate ended=true or cancel.
        h.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        let sentBeforeDuckFalse = h.transport.sentLines.count
        let decodeTailCommands = { () throws -> [[String: Any]] in
            try h.transport.sentLines.dropFirst(sentBeforeDuckFalse).map { line -> [String: Any] in
                let body = line.last == 0x0A ? Data(line.dropLast()) : line
                return try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
            }
        }
        h.aecCapture.feed(amplitude: 0.002, durationMs: 300, chunkMs: 10)
        h.aecCapture.feed(amplitude: 0.30, durationMs: 120, chunkMs: 10) // sends duck (ended=false)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)

        // At 120 ms silence (== gapLimit): backchannelEnded has NOT fired yet.
        h.aecCapture.feed(amplitude: 0.002, durationMs: 120, chunkMs: 10)
        XCTAssertTrue(h.aecCapture.isCapturing)
        let at120 = try decodeTailCommands()
        XCTAssertTrue(at120.allSatisfy { ($0["cmd"] as? String) == "barge_in" }, "no cancel during backchannel gap")
        XCTAssertEqual(at120.filter { ($0["ended"] as? Bool) == false }.count, 1)
        XCTAssertEqual(at120.filter { ($0["ended"] as? Bool) == true }.count, 0, "no ended=true yet at 120 ms")

        // At 130 ms silence (> gapLimit): exactly one ended=true with duration_s ~= 0.12 while capture stays alive.
        h.aecCapture.feed(amplitude: 0.002, durationMs: 10, chunkMs: 10)
        XCTAssertTrue(h.aecCapture.isCapturing, "capture must stay alive for candidate window at 130 ms")
        let at130 = try decodeTailCommands()
        XCTAssertTrue(at130.allSatisfy { ($0["cmd"] as? String) == "barge_in" }, "no cancel at 130 ms")
        let endedAt130 = at130.filter { ($0["ended"] as? Bool) == true }
        XCTAssertEqual(endedAt130.count, 1, "duck before repeated false must send ended=true on backchannelEnded at 130 ms")
        let endedDur = try XCTUnwrap((endedAt130.first?["duration_s"] as? NSNumber)?.doubleValue)
        XCTAssertEqual(endedDur, 0.12, accuracy: 0.02, "ended=true at 130 ms must carry real ~0.12 s duration, not 0.0")

        // Remaining 570 ms (700 ms total): candidateExpired stops capture without duplicate ended=true or cancel.
        h.aecCapture.feed(amplitude: 0.002, durationMs: 570, chunkMs: 10)
        XCTAssertFalse(h.aecCapture.isCapturing)
        let tailObjs = try decodeTailCommands()
        XCTAssertTrue(tailObjs.allSatisfy { ($0["cmd"] as? String) == "barge_in" }, "no cancel through 700 ms")
        XCTAssertEqual(tailObjs.filter { ($0["ended"] as? Bool) == false }.count, 1)
        XCTAssertEqual(tailObjs.filter { ($0["ended"] as? Bool) == true }.count, 1, "no duplicate ended=true on candidateExpired")
        h.service.closeSession()

        // 3. 1024-sample (64 ms @ 16 kHz) tap blocks with synchronous virtual clock:
        //    confirmation at 2500 ms arriving past 2500 ms wall clock (at 2516 ms <= 2570 ms tap slack)
        //    succeeds, while repeated false/noise never extend past 2.57 s.
        let h2 = makeHarness(dir: dir)
        let blockSamples = 1_024
        let blockDuration = Double(blockSamples) / 16_000.0 // 0.064 s
        var stream: [Float] = Array(repeating: 0.002, count: 16 * 1_024 - 160) // 1.014 s warm-up
        let phraseSegments: [(Float, Int)] = [
            (0.62, 200), (0.002, 630), (0.26, 100), (0.002, 630),
            (0.26, 200), (0.002, 630), (0.26, 110), (0.002, 128), // hits 600 ms at 2490 ms inside block #39
        ]
        for (amp, ms) in phraseSegments {
            stream.append(contentsOf: Array(repeating: amp, count: ms * 16))
        }
        h2.service.toggleRecordOrSend()
        h2.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        var cursor = 0
        var sentFalse = false
        var elapsedAfterFalse = 0.0
        while cursor + blockSamples <= stream.count {
            let slice = Array(stream[cursor..<(cursor + blockSamples)])
            // Virtual clock advances for the 64 ms tap capture window (+20 ms audio->main hop at boundary).
            h2.clock.advance(by: blockDuration)
            if sentFalse {
                elapsedAfterFalse += blockDuration
                if elapsedAfterFalse > 2.49 && elapsedAfterFalse < 2.50 {
                    h2.clock.advance(by: 0.02)
                    elapsedAfterFalse += 0.02
                }
            }
            h2.aecCapture.feedBlock(slice)
            cursor += blockSamples
            // Block #16 delivers the opening 10 ms of Burst 1; speech_state(false) fires immediately after.
            if !sentFalse && cursor == 16 * blockSamples {
                h2.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
                sentFalse = true
            }
            if h2.service.hasPendingCancel { break }
        }
        XCTAssertGreaterThan(elapsedAfterFalse, 2.50, "test must exercise delivery past 2.50 s within 70 ms tap slack")
        XCTAssertLessThanOrEqual(elapsedAfterFalse, 2.57)
        XCTAssertTrue(h2.service.hasPendingCancel, "2500 ms confirmation arriving in 1024-sample block past 2.50 s must interrupt")
        let cancel2 = try XCTUnwrap(h2.transport.sentLines.last)
        let obj2 = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(cancel2.dropLast())) as? [String: Any])
        XCTAssertEqual(obj2["cmd"] as? String, "cancel")
        let id2 = try XCTUnwrap(obj2["cancel_id"] as? String)
        h2.transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(id2)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(h2.service.phase, .recording)
        h2.aecCapture.feed(amplitude: 0.002, durationMs: 1_200, chunkMs: 20)
        let tapPCM = try decodeLastSentPCM(h2.transport)
        let tapHeadMax = Double(tapPCM.prefix(Int(0.95 * 16_000)).map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertGreaterThan(tapHeadMax, 0.50, "opening 0.62 Burst 1 must survive 1024-sample 2500 ms boundary")
        h2.service.closeSession()

        // 4. Transition right AFTER roll (480 ms gap < 550 ms preRoll): turn_done promotes cleanly
        //    without leaking dropped Burst 3 (0.62) into sent PCM while preserving Burst 4 (0.48).
        let h3 = makeHarness(dir: dir)
        h3.service.toggleRecordOrSend()
        h3.transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 300, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.62, durationMs: 200, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 630, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.62, durationMs: 100, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 630, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.62, durationMs: 100, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 480, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.48, durationMs: 100, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 280, chunkMs: 10) // rolls at 2.51 s with floor=1.66 s
        h3.transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        h3.transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок.","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(h3.service.phase, .recording)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 20, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.24, durationMs: 420, chunkMs: 10)
        h3.aecCapture.feed(amplitude: 0.002, durationMs: 1_200, chunkMs: 10)
        let handoffPCM = try decodeLastSentPCM(h3.transport)
        let handoffPeak = Double(handoffPCM.map { abs(Int($0)) }.max() ?? 0) / 32768.0
        XCTAssertLessThan(handoffPeak, 0.56, "turn_done handoff after roll must exclude 0.62 Burst 3")
        XCTAssertGreaterThan(handoffPeak, 0.40, "turn_done handoff after roll must preserve 0.48 Burst 4")
        h3.service.closeSession()
    }

    private func makeRealPCMSmartTurnHarness(
        dir: URL,
        smartTurnAvailable: Bool = true,
        eotTimeout: TimeInterval = 0.35,
        isMeetingActive: @escaping @MainActor () -> Bool = { false }
    ) -> (
        service: VoiceModeService,
        transport: VoiceModeTests.FakeTransport,
        capture: PCMBackedBargeInCapture,
        clock: VoiceTestScheduler
    ) {
        let clock = VoiceTestScheduler()
        let transport = VoiceModeTests.FakeTransport()
        let capture = PCMBackedBargeInCapture()
        let service = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { transport },
            makeCapture: { capture },
            makeBargeInCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: isMeetingActive,
            scheduleTimer: clock.schedule,
            smartTurnProbeDelay: 0.42,
            eotTimeout: eotTimeout
        )
        service.setHostVisible(UUID(), visible: true)
        service.toggleRecordOrSend()
        transport.emitLine(
            "{\"type\":\"ready\",\"state\":\"idle\",\"meeting_active\":false,\"smart_turn_available\":\(smartTurnAvailable ? "true" : "false")}"
        )
        return (service, transport, capture, clock)
    }

    private func decodeLastCommand(_ transport: VoiceModeTests.FakeTransport) throws -> [String: Any] {
        let line = try XCTUnwrap(transport.sentLines.last)
        let body = line.last == 0x0A ? Data(line.dropLast()) : line
        return try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
    }

    func testSmartTurnRealPCMBufferProbabilityGate960msDeferResumeLateAndBarriers() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Boundary 0.899 / 0.89996 and out-of-range 1.2 on complete=true, plus malformed
        //    complete=false (missing/null/1.2) on real VoicePCMBuffer + real NDJSON parser keep
        //    regular 1.15 s VAD (no 960 ms shortcut and no 2.0 s extension), while valid 0.0
        //    on complete=false extends pause past 1.15 s to 2.0 s.
        for invalidProb in ["0.899", "0.89996", "1.2"] {
            let h1 = makeRealPCMSmartTurnHarness(dir: dir)
            h1.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
            h1.capture.feed(amplitude: 0.30, durationMs: 300, chunkMs: 20)
            h1.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
            let cmdLow = try decodeLastCommand(h1.transport)
            XCTAssertEqual(cmdLow["cmd"] as? String, "check_eot")
            let reqLow = try XCTUnwrap(cmdLow["request_id"] as? String)
            h1.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqLow)\",\"complete\":true,\"probability\":\(invalidProb),\"smart_turn_used\":true}")
            XCTAssertEqual(h1.service.phase, .recording)
            h1.capture.feed(amplitude: 0.002, durationMs: 580, chunkMs: 20) // 1000 ms silence
            XCTAssertEqual(h1.service.phase, .recording, "probability \(invalidProb) must not trigger 960 ms Smart Turn commit")
            h1.capture.feed(amplitude: 0.002, durationMs: 160, chunkMs: 20) // 1160 ms -> regular 1.15 s VAD
            XCTAssertEqual(h1.service.phase, .processing)
            XCTAssertEqual(try decodeLastCommand(h1.transport)["cmd"] as? String, "audio")
            h1.service.closeSession()
        }

        // Malformed complete=false keeps regular 1.15 s pause (no 2.0 s extension); valid 0.0 extends to 2.0 s.
        for badIncClause in ["", "\"probability\":null,", "\"probability\":1.2,"] {
            let hInc = makeRealPCMSmartTurnHarness(dir: dir)
            hInc.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
            hInc.capture.feed(amplitude: 0.30, durationMs: 300, chunkMs: 20)
            hInc.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
            let reqInc = try XCTUnwrap(try decodeLastCommand(hInc.transport)["request_id"] as? String)
            hInc.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqInc)\",\"complete\":false,\(badIncClause)\"smart_turn_used\":true}")
            hInc.capture.feed(amplitude: 0.002, durationMs: 740, chunkMs: 20) // 1160 ms -> regular 1.15 s VAD
            XCTAssertEqual(hInc.service.phase, .processing, "malformed complete=false must not extend past 1.15 s")
            hInc.service.closeSession()
        }
        let hZero = makeRealPCMSmartTurnHarness(dir: dir)
        hZero.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
        hZero.capture.feed(amplitude: 0.30, durationMs: 300, chunkMs: 20)
        hZero.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
        let reqZero = try XCTUnwrap(try decodeLastCommand(hZero.transport)["request_id"] as? String)
        hZero.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqZero)\",\"complete\":false,\"probability\":0.0,\"smart_turn_used\":true}")
        hZero.capture.feed(amplitude: 0.002, durationMs: 800, chunkMs: 20) // 1220 ms -> extended to 2.0 s
        XCTAssertEqual(hZero.service.phase, .recording, "valid 0.0 complete=false must extend pause past 1.15 s")
        hZero.capture.feed(amplitude: 0.002, durationMs: 800, chunkMs: 20) // 2020 ms -> extended commit fires
        XCTAssertEqual(hZero.service.phase, .processing)
        hZero.service.closeSession()

        // 2. Early 0.90 defers without teardown, duplicate is ignored, 940 ms resume cancels deferred
        //    commit and advances revision, and next early 0.90 commits cleanly at exactly 960 ms.
        let h2 = makeRealPCMSmartTurnHarness(dir: dir)
        h2.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
        h2.capture.feed(amplitude: 0.42, durationMs: 300, chunkMs: 20)
        h2.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
        let reqA = try XCTUnwrap(try decodeLastCommand(h2.transport)["request_id"] as? String)
        h2.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqA)\",\"complete\":true,\"probability\":0.90,\"smart_turn_used\":true}")
        XCTAssertEqual(h2.service.phase, .recording, "early 0.90 at 420 ms must defer without teardown")
        XCTAssertTrue(h2.capture.isCapturing)
        // Duplicate response for reqA must be ignored.
        h2.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqA)\",\"complete\":true,\"probability\":0.99,\"smart_turn_used\":true}")
        XCTAssertEqual(h2.service.phase, .recording)
        // Silence up to 940 ms -> still recording; speech resume at 940 ms cancels deferred 960 ms commit.
        h2.capture.feed(amplitude: 0.002, durationMs: 520, chunkMs: 20) // 940 ms
        XCTAssertEqual(h2.service.phase, .recording, "must not commit at 940 ms before 960 ms threshold")
        h2.capture.feed(amplitude: 0.34, durationMs: 200, chunkMs: 20) // resume at 940 ms
        XCTAssertEqual(h2.service.phase, .recording)
        // New pause emits fresh check_eot (new revision); early 0.90 commits via ingest at 960 ms (< 1150 ms).
        h2.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
        let reqB = try XCTUnwrap(try decodeLastCommand(h2.transport)["request_id"] as? String)
        XCTAssertNotEqual(reqB, reqA)
        h2.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqB)\",\"complete\":true,\"probability\":0.90,\"smart_turn_used\":true}")
        XCTAssertEqual(h2.service.phase, .recording)
        h2.capture.feed(amplitude: 0.002, durationMs: 520, chunkMs: 20) // 940 ms
        XCTAssertEqual(h2.service.phase, .recording)
        h2.capture.feed(amplitude: 0.002, durationMs: 20, chunkMs: 20) // 960 ms -> deferred commit fires
        XCTAssertEqual(h2.service.phase, .processing)
        let pcm2 = try decodeLastSentPCM(h2.transport)
        XCTAssertGreaterThanOrEqual(pcm2.count, Int(2.3 * 16_000), "committed PCM must keep both speech segments")
        h2.service.closeSession()

        // 3. Late positive response with exact upper bound 1.0 (>= 960 ms, < 1150 ms) commits
        //    atomically without waiting for next ingest.
        let h3 = makeRealPCMSmartTurnHarness(dir: dir, eotTimeout: 0.70)
        h3.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
        h3.capture.feed(amplitude: 0.32, durationMs: 300, chunkMs: 20)
        h3.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
        let reqLate = try XCTUnwrap(try decodeLastCommand(h3.transport)["request_id"] as? String)
        h3.capture.feed(amplitude: 0.002, durationMs: 560, chunkMs: 20) // 980 ms silence (< 1150 ms)
        XCTAssertEqual(h3.service.phase, .recording)
        h3.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqLate)\",\"complete\":true,\"probability\":1.0,\"smart_turn_used\":true}")
        XCTAssertEqual(h3.service.phase, .processing, "late 1.0 approval at >= 960 ms must commit immediately")
        XCTAssertEqual(try decodeLastCommand(h3.transport)["cmd"] as? String, "audio")
        h3.service.closeSession()

        // 4. Meeting start and session close during deferred 960 ms wait tear down immediately without sending audio.
        let hMeet = makeRealPCMSmartTurnHarness(dir: dir)
        hMeet.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
        hMeet.capture.feed(amplitude: 0.30, durationMs: 300, chunkMs: 20)
        hMeet.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
        let reqMeet = try XCTUnwrap(try decodeLastCommand(hMeet.transport)["request_id"] as? String)
        hMeet.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqMeet)\",\"complete\":true,\"probability\":0.95,\"smart_turn_used\":true}")
        XCTAssertEqual(hMeet.service.phase, .recording)
        let sentBeforeMeet = hMeet.transport.sentLines.count
        hMeet.transport.emitLine(#"{"type":"meeting_paused"}"#)
        XCTAssertEqual(hMeet.service.phase, .pausedForMeeting)
        XCTAssertFalse(hMeet.capture.isCapturing)
        hMeet.capture.feed(amplitude: 0.002, durationMs: 800, chunkMs: 20)
        XCTAssertEqual(hMeet.transport.sentLines.count, sentBeforeMeet)
        hMeet.service.closeSession()

        let hClose = makeRealPCMSmartTurnHarness(dir: dir)
        hClose.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
        hClose.capture.feed(amplitude: 0.30, durationMs: 300, chunkMs: 20)
        hClose.capture.feed(amplitude: 0.002, durationMs: 420, chunkMs: 20)
        let reqClose = try XCTUnwrap(try decodeLastCommand(hClose.transport)["request_id"] as? String)
        hClose.transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqClose)\",\"complete\":true,\"probability\":0.95,\"smart_turn_used\":true}")
        XCTAssertEqual(hClose.service.phase, .recording)
        let sentBeforeClose = hClose.transport.sentLines.count
        hClose.service.closeSession()
        XCTAssertEqual(hClose.service.phase, .idle)
        XCTAssertFalse(hClose.capture.isCapturing)
        hClose.capture.feed(amplitude: 0.002, durationMs: 800, chunkMs: 20)
        XCTAssertEqual(hClose.transport.sentLines.count, sentBeforeClose)

        // 5. No-model (smart_turn_available: false) never sends check_eot and commits at regular 1.15 s VAD.
        let hOff = makeRealPCMSmartTurnHarness(dir: dir, smartTurnAvailable: false)
        hOff.capture.feed(amplitude: 0.002, durationMs: 200, chunkMs: 20)
        hOff.capture.feed(amplitude: 0.30, durationMs: 300, chunkMs: 20)
        hOff.capture.feed(amplitude: 0.002, durationMs: 1_000, chunkMs: 20)
        XCTAssertEqual(hOff.service.phase, .recording)
        XCTAssertTrue(hOff.transport.sentLines.isEmpty, "no-model must never emit check_eot")
        hOff.capture.feed(amplitude: 0.002, durationMs: 160, chunkMs: 20) // 1160 ms
        XCTAssertEqual(hOff.service.phase, .processing)
        XCTAssertEqual(try decodeLastCommand(hOff.transport)["cmd"] as? String, "audio")
        hOff.service.closeSession()
    }
}

#endif
