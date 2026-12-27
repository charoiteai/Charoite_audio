import AppKit
import Darwin
import AVFoundation
import XCTest
@testable import CharoiteApp

#if os(macOS)

@MainActor
final class VoiceModeTests: XCTestCase {
    // MARK: - VoiceModeService lifecycle, cancellation, 30s timer, send failure

    func testCloseBeforeSendingStopsAnIdleWorkerGracefully() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)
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
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)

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

    func testCancelDuringProcessingUsesBarrierAndBlocksStaleTurnDoneAndEmptyUtterance() throws {
        var transports: [FakeTransport] = []
        let capture = FakeCapture()
        let clock = VoiceTestScheduler()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false },
            scheduleTimer: clock.schedule,
            cancelTimeout: 1.0
        )
        service.setHostVisible(UUID(), visible: true)

        service.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)

        // Cancel during processing prefers an in-process cancel barrier to keep history & session state.
        service.cancelCurrent()
        XCTAssertEqual(service.phase, .processing)
        XCTAssertEqual(transports[0].terminateImmediatelyCount, 0)
        let cancelPayload = try decodeCommand(try XCTUnwrap(transports[0].sentLines.last))
        XCTAssertEqual(cancelPayload["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelPayload["cancel_id"] as? String)

        // Late events arriving before the matching barrier confirmation must be ignored.
        transports[0].emitLine(#"{"type":"turn_done","user_text":"","answer_text":"","intent":"empty","error":"empty_utterance","interrupted":false,"paused_for_meeting":false}"#)
        transports[0].emitLine(#"{"type":"turn_done","user_text":"старый","answer_text":"чужой ответ","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .processing)
        XCTAssertNil(service.currentTurn)

        // Mismatched cancel_id does not release the barrier.
        transports[0].emitLine(#"{"type":"cancelled","cancel_id":"wrong","audio_stopped":true,"session_no_lookup":false}"#)
        XCTAssertEqual(service.phase, .processing)

        // Matching barrier confirmation transitions cleanly to .ready in the same process.
        transports[0].emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(service.phase, .ready)
        XCTAssertEqual(service.currentTurn?.interrupted, true)
        XCTAssertEqual(transports.count, 1)

        // Subsequent turn runs on the same transport; stale events are blocked.
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .recording)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)
        transports[0].emitLine(#"{"type":"turn_done","user_text":"новый","answer_text":"правильный ответ","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertEqual(service.currentTurn?.answerText, "правильный ответ")
    }

    func testMissingMeetingActiveInReadyBlocksMicAndTerminatesSession() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle"}"#)
        if case .error = service.phase {} else { XCTFail("expected error on missing meeting_active") }
        XCTAssertEqual(capture.startCount, 0)
        XCTAssertEqual(transport.terminateImmediatelyCount, 1)
    }

    func testAnswerIsReadableBeforeSpeechEndsAndSourceLinksCannotEscapeGraph() throws {
        let transport = FakeTransport()
        let clock = VoiceTestScheduler()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport }, makeCapture: { FakeCapture() },
            requestMicPermission: { $0(true) }, isMeetingActive: { false }, scheduleTimer: clock.schedule, turnTimeout: 0.03
        )
        service.setHostVisible(UUID(), visible: true)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"answer_ready","answer_text":"Example","source_rels":["Docs/Test.md","Docs/../../outside.md"]}"#)
        clock.advance(by: 0.1)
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
            reserveCapture: { .nullDevice }, makeTransport: { remaining.removeFirst() },
            makeCapture: { FakeCapture() },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)
        for transport in [first, second] {
            service.toggleRecordOrSend()
            transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
            if transport === second {
                XCTAssertEqual(service.phase, .startingProcess)
                XCTAssertTrue(service.sessionNoLookup)
                transport.emitLine(#"{"type":"session_no_lookup","enabled":true}"#)
            }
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

    func testWallClock30SecondTimerDiscardsStalledCaptureEvenAfterSpeechOnset() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let clock = VoiceTestScheduler()
        // Non-empty partial audio simulates dropped callbacks after speech started.
        capture.pcmToReturn = Data(repeating: 0x22, count: 6400)

        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false },
            scheduleTimer: clock.schedule,
            maxRecordingDuration: 0.04
        )
        service.setHostVisible(UUID(), visible: true)

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        let staleCallbacks = capture.callbacks
        staleCallbacks?.onSpeechDetected?(true)
        staleCallbacks?.onLevel?(0.4)
        XCTAssertTrue(service.speechDetected)

        // Just before deadline: capture is still active.
        clock.advance(by: 0.039)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // At exact deadline with no further audio chunks: stop and discard fragment, never send as full utterance.
        clock.advance(by: 0.001)
        XCTAssertFalse(capture.isCapturing, "wall-clock timer must close mic even if audio callbacks stop")
        XCTAssertEqual(capture.stopDiscardCount, 1)
        XCTAssertEqual(capture.stopTakeCount, 0)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertFalse(service.speechDetected)
        XCTAssertEqual(service.levelMeter.inputLevel, 0.0)
        XCTAssertTrue(transport.sentLines.isEmpty, "dropped audio fragment must not be sent as a full utterance")

        // Stale callbacks from the timed-out capture must be completely ignored.
        staleCallbacks?.onAutoCommit?(0)
        staleCallbacks?.onLimitReached()
        staleCallbacks?.onSpeechDetected?(true)
        staleCallbacks?.onLevel?(0.8)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertFalse(service.speechDetected)
        XCTAssertEqual(service.levelMeter.inputLevel, 0.0)
        XCTAssertTrue(transport.sentLines.isEmpty)
    }

    func testAsyncSendFailureTerminatesCurrentSession() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { cb in cb(true) },
            isMeetingActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)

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
        let sAEC = VoiceModeService(reserveCapture: { .nullDevice }, makeTransport: { tAEC }, makeCapture: { cAEC }, requestMicPermission: { $0(true) }, isMeetingActive: { false })
        sAEC.setHostVisible(UUID(), visible: true)
        sAEC.toggleRecordOrSend()
        tAEC.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        if case .error(let msg) = sAEC.phase { XCTAssertTrue(msg.contains("AEC")) } else { XCTFail("expected AEC error") }
        XCTAssertEqual(tAEC.terminateImmediatelyCount, 1)

        // Idle preemption on SuflerService.start keeps .idle; active preemption sets .pausedForMeeting
        let tMeet = FakeTransport()
        let cMeet = FakeCapture()
        let sMeet = VoiceModeService(reserveCapture: { .nullDevice }, makeTransport: { tMeet }, makeCapture: { cMeet }, requestMicPermission: { $0(true) }, isMeetingActive: { false })
        sMeet.setHostVisible(UUID(), visible: true)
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
        let sTCC = VoiceModeService(reserveCapture: { .nullDevice }, makeTransport: { tTCC }, makeCapture: { cTCC }, requestMicPermission: { pendingGrant = $0 }, isMeetingActive: { false })
        sTCC.setHostVisible(UUID(), visible: true)
        sTCC.toggleRecordOrSend()
        tTCC.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sTCC.cancelCurrent()
        pendingGrant?(true)
        XCTAssertEqual(sTCC.phase, .idle)
        XCTAssertEqual(cTCC.startCount, 0)

        // Hung turn timeout (deterministic controlled clock — no flaky CI sleep race).
        let tHang = FakeTransport()
        let cHang = FakeCapture()
        let hangClock = VoiceTestScheduler()
        let sHang = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { tHang },
            makeCapture: { cHang },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            scheduleTimer: hangClock.schedule,
            readyTimeout: 1.0,
            turnTimeout: 0.03
        )
        sHang.setHostVisible(UUID(), visible: true)
        sHang.toggleRecordOrSend()
        tHang.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sHang.toggleRecordOrSend()
        XCTAssertEqual(sHang.phase, .processing)
        hangClock.advance(by: 0.029)
        XCTAssertEqual(sHang.phase, .processing)
        XCTAssertEqual(tHang.terminateImmediatelyCount, 0)
        hangClock.advance(by: 0.001)
        if case .error = sHang.phase {} else { XCTFail("expected turn timeout error") }
        XCTAssertEqual(tHang.terminateImmediatelyCount, 1)
    }

    func testContinuousDialogAutoReopensMicRecoversEmptyUtteranceAndStopsOnFarewell() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        capture.aecEnabled = false // verify fallback path with no hardware AEC
        let clock = VoiceTestScheduler()

        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            isDictationActive: { false },
            scheduleTimer: clock.schedule,
            continuousMode: true,
            postSpeechDelayWithAEC: 0.02,
            postSpeechDelayNoAEC: 0.03,
            speechHoldOffDelay: 0.02,
            maxConsecutiveEmptyTurns: 2
        )
        service.setHostVisible(UUID(), visible: true)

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

        clock.advance(by: 0.029)
        XCTAssertEqual(service.phase, .ready)
        clock.advance(by: 0.001)
        XCTAssertEqual(service.phase, .recording, "continuous dialog must reopen mic automatically")
        XCTAssertEqual(capture.startCount, 2)

        // Recoverable empty_utterance keeps transport alive and preserves previous currentTurn
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"","answer_text":"","intent":"empty","error":"empty_utterance","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(transport.terminateImmediatelyCount, 0)
        XCTAssertEqual(service.currentTurn?.answerText, "Привет!", "empty_utterance must not wipe prior answer")
        clock.advance(by: 0.03)
        XCTAssertEqual(service.phase, .recording, "first empty utterance retries automatically")
        XCTAssertEqual(capture.startCount, 3)

        // Second consecutive empty_utterance hits cap (2) and pauses cleanly in .ready
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"","answer_text":"","intent":"empty","error":"empty_utterance","interrupted":false,"paused_for_meeting":false}"#)
        clock.advance(by: 0.1)
        XCTAssertEqual(service.phase, .ready, "consecutive empty cap must stop looping")
        XCTAssertEqual(capture.startCount, 3)

        // Recognized English Stop. returns control and never reopens microphone
        service.toggleRecordOrSend()
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"Stop.","answer_text":"","intent":"control","error":"","interrupted":true,"paused_for_meeting":false}"#)
        clock.advance(by: 1.0)
        XCTAssertEqual(service.phase, .ready, "recognized Stop. control must not reopen microphone")
        XCTAssertFalse(service.autoListenPending)
        XCTAssertEqual(capture.startCount, 4)

        // Farewell pauses continuous loop cleanly
        service.toggleRecordOrSend()
        capture.callbacks?.onAutoCommit?(0)
        transport.emitLine(#"{"type":"turn_done","user_text":"До встречи","answer_text":"До встречи!","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        clock.advance(by: 1.0)
        XCTAssertEqual(service.phase, .ready, "farewell must not reopen microphone")
        XCTAssertFalse(service.autoListenPending)
        XCTAssertEqual(capture.startCount, 5)

        service.closeSession()
    }

    func testMicRequiresSilenceEvenWhenInterruptedWorkerAcknowledgesStop() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: root) }
        let capture = FakeCapture()
        let transport = FakeTransport()
        let reserve = { VoiceOutputBarrier.recordingLock(root: root) }
        let service = VoiceModeService(
            reserveCapture: reserve, makeTransport: { transport }, makeCapture: { capture },
            requestMicPermission: { $0(true) }, isMeetingActive: { false }, isDictationActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertTrue(capture.isCapturing)
        XCTAssertNil(reserve(), "capture must keep the output lock")
        capture.callbacks?.onAutoCommit?(0)
        let lock = root.appendingPathComponent("logs/voice-output.lock")
        let player = Darwin.open(lock.path, O_RDONLY | O_SHLOCK | O_NONBLOCK)
        guard player >= 0 else { return XCTFail("mic did not release output lock before sending") }
        defer { Darwin.close(player) }
        service.handleOrbTap()
        let message = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        let id = try XCTUnwrap(message["cancel_id"] as? String)
        transport.emitLine(#"{"type":"cancelled","cancel_id":"\#(id)","audio_stopped":true}"#)
        XCTAssertFalse(capture.isCapturing)
        XCTAssertEqual(capture.startCount, 1)
        guard case .error = service.phase else { return XCTFail("detached playback must block listening") }
    }

    func testDictationExclusionHostLifecycleAndOrbInterruptWorkSafely() throws {
        var transports: [FakeTransport] = []
        let capture = FakeCapture()
        capture.aecEnabled = false
        var dictationActive = false
        let clock = VoiceTestScheduler()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            isDictationActive: { dictationActive },
            scheduleTimer: clock.schedule,
            cancelTimeout: 1.0,
            continuousMode: true,
            postSpeechDelayWithAEC: 0.04,
            postSpeechDelayNoAEC: 0.04
        )

        let workspaceHost = UUID()
        let chatTabHost = UUID()
        service.setHostVisible(workspaceHost, visible: true)
        service.setHostVisible(chatTabHost, visible: true)

        service.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)

        // Switching away from chat tab while WorkspaceView stays alive keeps dialog running
        service.setHostVisible(chatTabHost, visible: false)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // Orb tap during processing sends in-process cancel barrier and waits for confirmed audio stop
        capture.callbacks?.onAutoCommit?(0)
        XCTAssertEqual(service.phase, .processing)
        service.handleOrbTap()
        XCTAssertEqual(transports.count, 1)
        XCTAssertEqual(transports[0].terminateImmediatelyCount, 0)
        XCTAssertFalse(capture.isCapturing, "mic must stay closed until cancel barrier confirms stop")
        let cancelPayload = try decodeCommand(try XCTUnwrap(transports[0].sentLines.last))
        let cancelId = try XCTUnwrap(cancelPayload["cancel_id"] as? String)
        transports[0].emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertTrue(service.autoListenPending)
        clock.advance(by: 0.039)
        XCTAssertFalse(capture.isCapturing)
        clock.advance(by: 0.002)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // Dictation starting before post-speech delay fires prevents voice from reopening mic
        capture.callbacks?.onAutoCommit?(0)
        transports[0].emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        dictationActive = true
        clock.advance(by: 0.05)
        XCTAssertEqual(service.phase, .ready, "voice must not reopen mic while dictation is active")
        XCTAssertFalse(capture.isCapturing)

        // Out-of-phase speech_state/speech_level must be ignored
        transports[0].emitLine(#"{"type":"speech_state","speaking":true}"#)
        transports[0].emitLine(#"{"type":"speech_level","level":0.9}"#)
        XCTAssertFalse(service.isSpeakingOutput)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.0)

        // Unregistering the last host stops voice immediately
        service.setHostVisible(workspaceHost, visible: false)
        XCTAssertEqual(service.phase, .idle)
        XCTAssertEqual(transports[0].terminateImmediatelyCount, 1)
    }

    func testWindowHostObserverStopsCaptureOnLastWindowHideCloseMiniaturizeAndKeepsTwoWindows() async {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )

        let host1 = UUID()
        let host2 = UUID()
        let win1 = TestWindow(
            contentRect: NSRect(x: 0, y: 0, width: 640, height: 480),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win1.isReleasedWhenClosed = false
        let win2 = TestWindow(
            contentRect: NSRect(x: 0, y: 0, width: 520, height: 420),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win2.isReleasedWhenClosed = false

        let view1 = VoiceWindowHostObserver.HostView()
        view1.onVisibilityChange = { service.setHostVisible(host1, visible: $0) }
        // A view can be created before SwiftUI attaches it to the window.
        view1.syncWindowAttachment()
        win1.contentView?.addSubview(view1)

        let view2 = VoiceWindowHostObserver.HostView()
        view2.onVisibilityChange = { service.setHostVisible(host2, visible: $0) }
        view2.syncWindowAttachment()
        win2.contentView?.addSubview(view2)
        await withCheckedContinuation { done in
            DispatchQueue.main.async { done.resume() }
        }

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // Closing or hiding one of two windows keeps capture alive.
        win1.setSimulatedVisible(false)
        NotificationCenter.default.post(name: NSWindow.willCloseNotification, object: win1)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // Hiding the last window (red close button orderOut without SwiftUI onDisappear) stops capture immediately.
        win2.setSimulatedVisible(false)
        XCTAssertEqual(service.phase, .idle)
        XCTAssertFalse(capture.isCapturing)
        XCTAssertEqual(transport.terminateImmediatelyCount, 1)

        // Making the window visible again must NOT auto-reopen voice without explicit user action.
        win2.setSimulatedVisible(true)
        XCTAssertEqual(service.phase, .idle)
        XCTAssertFalse(capture.isCapturing)

        // Miniaturizing the last visible window also stops capture immediately.
        let transport2 = FakeTransport()
        let capture2 = FakeCapture()
        var pendingGrant: (@MainActor (Bool) -> Void)?
        let service2 = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport2 },
            makeCapture: { capture2 },
            requestMicPermission: { pendingGrant = $0 },
            isMeetingActive: { false }
        )
        let host3 = UUID()
        let win3 = TestWindow(
            contentRect: NSRect(x: 0, y: 0, width: 520, height: 420),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win3.isReleasedWhenClosed = false
        let view3 = VoiceWindowHostObserver.HostView()
        view3.onVisibilityChange = { service2.setHostVisible(host3, visible: $0) }
        win3.contentView?.addSubview(view3)

        service2.toggleRecordOrSend()
        transport2.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service2.phase, .requestingPermission)
        NotificationCenter.default.post(name: NSWindow.willMiniaturizeNotification, object: win3)
        XCTAssertEqual(service2.phase, .idle)
        // Late TCC grant after window miniaturize must NOT open the microphone.
        pendingGrant?(true)
        XCTAssertEqual(capture2.startCount, 0)
        XCTAssertEqual(service2.phase, .idle)

        // Deminiaturizing re-registers visibility without auto-starting voice.
        NotificationCenter.default.post(name: NSWindow.didDeminiaturizeNotification, object: win3)
        XCTAssertEqual(service2.phase, .idle)
        XCTAssertEqual(capture2.startCount, 0)

        view1.dismantle()
        view2.dismantle()
        view3.dismantle()
    }

    func testPermissionNeedsVisibleHostAndLostTurnCannotRestoreLookup() throws {
        for interruption in ["pause", "cancel", "exit", "window", "message"] {
            var transports: [FakeTransport] = []
            let capture = FakeCapture()
            let service = VoiceModeService(
                reserveCapture: { .nullDevice }, makeTransport: {
                    let transport = FakeTransport()
                    transports.append(transport)
                    return transport
                },
                makeCapture: { capture },
                requestMicPermission: { $0(true) },
                isMeetingActive: { false },
                isDictationActive: { false }
            )
            service.handleOrbTap()
            XCTAssertTrue(transports.isEmpty)
            let host = UUID()
            service.setHostVisible(host, visible: true)
            service.handleOrbTap()
            let first = try XCTUnwrap(transports.first)
            first.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
            XCTAssertTrue(capture.isCapturing)
            if interruption == "message" {
                first.emitLine(#"{"type":"meeting_paused","reason":"live","session_no_lookup":true}"#)
            } else {
                service.toggleRecordOrSend()
                XCTAssertEqual(service.phase, .processing)
                switch interruption {
                case "cancel":
                    service.handleOrbTap()
                    service.stopImmediately(reason: .meetingStarted)
                case "window":
                    service.setHostVisible(host, visible: false)
                    service.setHostVisible(host, visible: true)
                case "exit": first.emitClosed(1)
                default: service.stopImmediately(reason: .meetingStarted)
                }
            }
            XCTAssertTrue(service.sessionNoLookup)
            XCTAssertFalse(capture.isCapturing)
            service.handleOrbTap()
            let second = try XCTUnwrap(transports.last)
            XCTAssertFalse(first === second)
            second.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
            let restore = try decodeCommand(try XCTUnwrap(second.sentLines.last))
            XCTAssertEqual(restore["cmd"] as? String, "set_session_no_lookup")
            first.emitLine(#"{"type":"session_no_lookup","enabled":true}"#)
            XCTAssertFalse(capture.isCapturing)
            second.emitLine(#"{"type":"session_no_lookup","enabled":true}"#)
            XCTAssertTrue(capture.isCapturing)
            service.closeSession()
            XCTAssertFalse(service.sessionNoLookup)
        }
    }

    func testSessionNoLookupPersistsAcrossOrbInterruptMeetingPauseAndRestartUntilExplicitClose() throws {
        var transports: [FakeTransport] = []
        let capture = FakeCapture()
        let clock = VoiceTestScheduler()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            scheduleTimer: clock.schedule,
            readyTimeout: 2.0,
            cancelTimeout: 1.0
        )
        service.setHostVisible(UUID(), visible: true)

        service.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"session_no_lookup","enabled":true}"#)
        XCTAssertTrue(service.sessionNoLookup)

        // Unconfirmed audio stop (audio_stopped: false) during orb interrupt must NOT open microphone,
        // and must preserve sessionNoLookup across teardown.
        service.handleOrbTap()
        let cid1 = try XCTUnwrap((try decodeCommand(try XCTUnwrap(transports[0].sentLines.last)))["cancel_id"] as? String)
        transports[0].emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid1)\",\"audio_stopped\":false,\"session_no_lookup\":true}")
        if case .error = service.phase {} else { XCTFail("unconfirmed stop must fail closed") }
        XCTAssertFalse(capture.isCapturing)
        XCTAssertTrue(service.sessionNoLookup)

        // Restarting after error must send set_session_no_lookup and wait for ack BEFORE opening mic.
        service.toggleRecordOrSend()
        XCTAssertEqual(transports.count, 2)
        transports[1].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .startingProcess, "must wait for set_session_no_lookup ack before mic open")
        XCTAssertFalse(capture.isCapturing)
        let restoreCmd = try decodeCommand(try XCTUnwrap(transports[1].sentLines.last))
        XCTAssertEqual(restoreCmd["cmd"] as? String, "set_session_no_lookup")
        XCTAssertEqual(restoreCmd["enabled"] as? Bool, true)
        transports[1].emitLine(#"{"type":"session_no_lookup","enabled":true}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(capture.isCapturing)

        // Meeting pause tears down worker immediately while preserving sessionNoLookup in memory.
        service.stopImmediately(reason: .meetingStarted)
        XCTAssertEqual(service.phase, .pausedForMeeting)
        XCTAssertTrue(service.sessionNoLookup)

        // Resuming after meeting restores session_no_lookup before opening mic; timeout fails closed.
        service.toggleRecordOrSend()
        XCTAssertEqual(transports.count, 3)
        transports[2].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertFalse(capture.isCapturing)
        clock.advance(by: 2.0)
        if case .error = service.phase {} else { XCTFail("missing no-lookup ack must fail closed") }
        XCTAssertFalse(capture.isCapturing)
        XCTAssertTrue(service.sessionNoLookup)

        // Explicit close resets sessionNoLookup so a brand-new session starts cleanly.
        service.closeSession()
        XCTAssertFalse(service.sessionNoLookup)
        XCTAssertEqual(service.phase, .idle)
    }

    func testSpeechStateDistinguishesPreparingPlaybackAndTTSFailureAndCompactLayoutBounds() {
        let transport = FakeTransport()
        let capture = FakeCapture()
        let clock = VoiceTestScheduler()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice }, makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            scheduleTimer: clock.schedule
        )
        service.setHostVisible(UUID(), visible: true)

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)

        // answer_ready before speech_state(true) is preparation, not active playback.
        transport.emitLine(#"{"type":"answer_ready","answer_text":"Длинный текст ответа"}"#)
        XCTAssertFalse(service.isSpeakingOutput)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.0)
        XCTAssertEqual(service.statusText, L.t("Готовлю озвучку…", "Preparing speech…", "正在准备语音…"))

        // Actual playback starts only on speech_state(true).
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(service.isSpeakingOutput)
        XCTAssertEqual(service.statusText, L.t("Озвучиваю ответ…", "Reading the answer…", "正在朗读回答…"))
        transport.emitLine(#"{"type":"speech_level","level":0.55}"#)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.55, accuracy: 0.001)
        transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Длинный текст ответа","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertFalse(service.isSpeakingOutput)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.0)

        // TTS failure must leave isSpeakingOutput false, level 0, and not auto-reopen microphone.
        service.toggleRecordOrSend()
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"answer_ready","answer_text":"Ответ без звука"}"#)
        XCTAssertFalse(service.isSpeakingOutput)
        transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ответ без звука","intent":"chitchat","error":"tts_unavailable","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertFalse(service.isSpeakingOutput)
        XCTAssertEqual(service.levelMeter.outputLevel, 0.0)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertTrue(service.statusText.contains("macOS"))
        clock.advance(by: 1.0)
        XCTAssertEqual(service.phase, .ready, "TTS error must not auto-reopen microphone")

        // Compact layout height caps keep Pause/Close and input bar visible in 520x420 and 430pt.
        XCTAssertLessThanOrEqual(VoiceDialogDock.maxTurnContentHeight(compact: true), 110)
        XCTAssertLessThan(
            VoiceDialogDock.maxTurnContentHeight(compact: true),
            VoiceDialogDock.maxTurnContentHeight(compact: false)
        )
        service.closeSession()
    }

    func testVoiceBargeInDucksAndInterruptsWithAECAndStaysOffWithoutAEC() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. With hardware AEC enabled: speech_state(true) starts barge-in monitor,
        //    duck/backchannel send cmd=barge_in, sustained speech interrupts and promotes in place.
        let transport = FakeTransport()
        let mainCapture = FakeCapture()
        let bargeInCapture = FakeCapture()
        let service = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { transport },
            makeCapture: { mainCapture },
            makeBargeInCapture: { bargeInCapture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )
        service.setHostVisible(UUID(), visible: true)

        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(service.phase, .recording)
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)
        XCTAssertFalse(mainCapture.isCapturing)
        XCTAssertEqual(bargeInCapture.startCount, 0)

        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertEqual(bargeInCapture.startCount, 1)
        XCTAssertTrue(bargeInCapture.isCapturing)
        XCTAssertEqual(bargeInCapture.callbacks?.requireAEC, true)

        bargeInCapture.callbacks?.onBargeInEvent?(.duck(rms: 0.16, durationSeconds: 0.12))
        let duckPayload = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(duckPayload["cmd"] as? String, "barge_in")
        XCTAssertEqual(duckPayload["ended"] as? Bool, false)

        bargeInCapture.callbacks?.onBargeInEvent?(.backchannelEnded(durationSeconds: 0.15))
        let resumePayload = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(resumePayload["cmd"] as? String, "barge_in")
        XCTAssertEqual(resumePayload["ended"] as? Bool, true)

        bargeInCapture.callbacks?.onBargeInEvent?(.interrupt(rms: 0.20, durationSeconds: 0.38))
        XCTAssertTrue(bargeInCapture.isCapturing, "AEC barge-in ring buffer stays active during cancel barrier to avoid dropping syllables")
        let cancelPayload = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(cancelPayload["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelPayload["cancel_id"] as? String)
        let mainStartsBeforeInterrupt = mainCapture.startCount

        transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(bargeInCapture.promoteCount, 1, "voice interrupt promotes same AEC capture in place")
        XCTAssertTrue(bargeInCapture.isCapturing)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertEqual(mainCapture.startCount, mainStartsBeforeInterrupt, "no fresh AVAudioEngine restart on voice barge-in")

        // Server-side barge_in interrupt event must also promote the active AEC monitor after cancel barrier.
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)
        XCTAssertFalse(bargeInCapture.isCapturing)
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(bargeInCapture.isCapturing)
        transport.emitLine(#"{"type":"barge_in","action":"interrupt","state":"interrupted","epoch":3}"#)
        XCTAssertTrue(bargeInCapture.isCapturing)
        let srvCancel = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(srvCancel["cmd"] as? String, "cancel")
        let srvCancelId = try XCTUnwrap(srvCancel["cancel_id"] as? String)
        XCTAssertNotEqual(srvCancelId, cancelId)
        transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(srvCancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(bargeInCapture.promoteCount, 2)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertEqual(mainCapture.startCount, mainStartsBeforeInterrupt)

        // Manual "Interrupt" (orb tap) closes any barge-in monitor and opens fresh main capture as before.
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(bargeInCapture.isCapturing)
        service.handleOrbTap()
        XCTAssertFalse(bargeInCapture.isCapturing, "manual interrupt closes barge-in monitor")
        let manualCancelId = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["cancel_id"] as? String)
        transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(manualCancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(service.phase, .recording)
        XCTAssertEqual(mainCapture.startCount, mainStartsBeforeInterrupt + 1, "manual interrupt starts fresh main capture")
        XCTAssertTrue(mainCapture.isCapturing)

        // speech_state(false) and meeting_paused must both close an active barge-in monitor.
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(bargeInCapture.isCapturing)
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertFalse(bargeInCapture.isCapturing)
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(bargeInCapture.isCapturing)
        transport.emitLine(#"{"type":"meeting_paused","reason":"live_meeting_active"}"#)
        XCTAssertFalse(bargeInCapture.isCapturing)
        XCTAssertEqual(service.phase, .pausedForMeeting)

        // 2. Without AEC (half-duplex fallback): barge-in monitor must never start during TTS.
        let halfTransport = FakeTransport()
        let halfCapture = FakeCapture()
        halfCapture.aecEnabled = false
        let halfBargeIn = FakeCapture()
        let halfService = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { halfTransport },
            makeCapture: { halfCapture },
            makeBargeInCapture: { halfBargeIn },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )
        halfService.setHostVisible(UUID(), visible: true)
        halfService.toggleRecordOrSend()
        halfTransport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        halfService.toggleRecordOrSend()
        halfTransport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertEqual(halfBargeIn.startCount, 0, "voice barge-in must stay off when AEC is unavailable")
        halfService.closeSession()

        // 3. Fail-closed if barge-in capture itself reports aecEnabled == false on start.
        let nonAecBargeIn = FakeCapture()
        nonAecBargeIn.aecEnabled = false
        let nonAecMain = FakeCapture()
        let nonAecTransport = FakeTransport()
        let nonAecService = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { nonAecTransport },
            makeCapture: { nonAecMain },
            makeBargeInCapture: { nonAecBargeIn },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )
        nonAecService.setHostVisible(UUID(), visible: true)
        nonAecService.toggleRecordOrSend()
        nonAecTransport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        nonAecService.toggleRecordOrSend()
        nonAecTransport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertFalse(nonAecBargeIn.isCapturing, "barge-in monitor must immediately tear down if capture lacks AEC")
        XCTAssertFalse(nonAecService.aecEnabled, "failed AEC barge-in must latch half-duplex mode for the session")
        let startsAfterFallback = nonAecBargeIn.startCount
        nonAecTransport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        nonAecTransport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertEqual(nonAecBargeIn.startCount, startsAfterFallback, "must not retry AVAudioEngine on every speech_state")
        nonAecService.closeSession()
    }

    func testVoiceBargeInInPlacePromotionFailClosedOnErrorsAndStalePermission() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        func makeService(
            transport: FakeTransport,
            main: FakeCapture,
            bargeIn: @escaping @MainActor () -> FakeCapture,
            permission: @escaping @MainActor (@escaping @MainActor (Bool) -> Void) -> Void = { $0(true) },
            dictation: @escaping @MainActor () -> Bool = { false }
        ) -> VoiceModeService {
            let svc = VoiceModeService(
                reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
                reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
                makeTransport: { transport },
                makeCapture: { main },
                makeBargeInCapture: { bargeIn() },
                requestMicPermission: permission,
                isMeetingActive: { false },
                isDictationActive: dictation
            )
            svc.setHostVisible(UUID(), visible: true)
            return svc
        }

        // 1. Happy path: releases real O_SHLOCK before O_EXLOCK and promotes without restarting mainCapture.
        let t1 = FakeTransport()
        let m1 = FakeCapture()
        let b1 = FakeCapture()
        let s1 = makeService(transport: t1, main: m1, bargeIn: { b1 })
        s1.toggleRecordOrSend()
        t1.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        XCTAssertEqual(m1.startCount, 1)
        s1.toggleRecordOrSend()
        t1.emitLine(#"{"type":"speech_state","speaking":true}"#)
        b1.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid1 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(t1.sentLines.last))["cancel_id"] as? String)
        t1.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid1)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(s1.phase, .recording)
        XCTAssertTrue(s1.speechDetected)
        XCTAssertEqual(b1.promoteCount, 1)
        XCTAssertEqual(m1.startCount, 1, "in-place promotion must never start a fresh capture")
        XCTAssertNil(VoiceOutputBarrier.sharedVoiceLock(root: dir), "exclusive O_EXLOCK must be active")

        // 2. promoteToRecording failure -> fail closed, clean discard, lock released, zero fresh restarts.
        s1.toggleRecordOrSend()
        t1.emitLine(#"{"type":"speech_state","speaking":true}"#)
        b1.supportsInPlacePromotion = false
        b1.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid2 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(t1.sentLines.last))["cancel_id"] as? String)
        t1.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid2)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertFalse(b1.isCapturing)
        if case .error = s1.phase {} else { XCTFail("promote failure must fail closed") }
        XCTAssertEqual(m1.startCount, 1, "promote failure must never fall back to fresh capture start")
        XCTAssertNotNil(VoiceOutputBarrier.recordingLock(root: dir), "exclusive lock must be released on promote failure")
        s1.closeSession()

        // 3. Lost AEC or stopped capture before promote -> fail closed without restarting mainCapture.
        let t2 = FakeTransport()
        let m2 = FakeCapture()
        let b2 = FakeCapture()
        let s2 = makeService(transport: t2, main: m2, bargeIn: { b2 })
        s2.toggleRecordOrSend()
        t2.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        s2.toggleRecordOrSend()
        t2.emitLine(#"{"type":"speech_state","speaking":true}"#)
        b2.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid3 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(t2.sentLines.last))["cancel_id"] as? String)
        b2.aecEnabled = false // AEC lost before cancel ACK
        t2.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid3)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertFalse(b2.isCapturing)
        if case .error = s2.phase {} else { XCTFail("lost AEC after voice interrupt must fail closed") }
        XCTAssertEqual(m2.startCount, 1, "lost AEC must not restart fresh capture")
        s2.closeSession()

        // 4. Exclusive lock denied (lingering shared lock) -> fail closed, zero fresh restarts.
        let t3 = FakeTransport()
        let m3 = FakeCapture()
        let b3 = FakeCapture()
        let s3 = makeService(transport: t3, main: m3, bargeIn: { b3 })
        s3.toggleRecordOrSend()
        t3.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        s3.toggleRecordOrSend()
        t3.emitLine(#"{"type":"speech_state","speaking":true}"#)
        var externalShared = VoiceOutputBarrier.sharedVoiceLock(root: dir)
        XCTAssertNotNil(externalShared)
        b3.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid4 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(t3.sentLines.last))["cancel_id"] as? String)
        t3.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid4)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertFalse(b3.isCapturing)
        if case .error = s3.phase {} else { XCTFail("O_EXLOCK denial must fail closed") }
        XCTAssertEqual(m3.startCount, 1, "lock failure must not start fresh capture")
        externalShared = nil
        s3.closeSession()

        // 5. Aborted cancel (audio_stopped: false) discards monitor immediately and never restarts.
        let t4 = FakeTransport()
        let m4 = FakeCapture()
        let b4 = FakeCapture()
        let s4 = makeService(transport: t4, main: m4, bargeIn: { b4 })
        s4.toggleRecordOrSend()
        t4.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        s4.toggleRecordOrSend()
        t4.emitLine(#"{"type":"speech_state","speaking":true}"#)
        b4.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid5 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(t4.sentLines.last))["cancel_id"] as? String)
        t4.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid5)\",\"audio_stopped\":false,\"session_no_lookup\":false}")
        XCTAssertFalse(b4.isCapturing)
        XCTAssertEqual(m4.startCount, 1)
        s4.closeSession()
    }

    func testVoiceBargeInStalePermissionAndDictationAtInterrupt() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Stale requestMicPermission callback from an older generation/op must NEVER disturb a newer monitor.
        var transports: [FakeTransport] = []
        var bargeIns: [FakeCapture] = []
        let m5 = FakeCapture()
        var holdPermission = false
        var stalePermissionCb: (@MainActor (Bool) -> Void)?
        var dictationOn = false
        let s5 = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { m5 },
            makeBargeInCapture: {
                let b = FakeCapture()
                bargeIns.append(b)
                return b
            },
            requestMicPermission: { cb in
                if holdPermission { stalePermissionCb = cb } else { cb(true) }
            },
            isMeetingActive: { false },
            isDictationActive: { dictationOn }
        )
        s5.setHostVisible(UUID(), visible: true)
        s5.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        s5.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"speech_state","speaking":true}"#)
        holdPermission = true
        bargeIns[0].callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid6 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transports[0].sentLines.last))["cancel_id"] as? String)
        transports[0].emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid6)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(s5.phase, .requestingPermission)
        let savedStaleCb = try XCTUnwrap(stalePermissionCb)

        // Start a fresh session + fresh barge-in monitor while old permission callback is still pending.
        s5.closeSession()
        holdPermission = false
        s5.toggleRecordOrSend()
        transports[1].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        s5.toggleRecordOrSend()
        transports[1].emitLine(#"{"type":"speech_state","speaking":true}"#)
        let freshMonitor = bargeIns[1]
        XCTAssertTrue(freshMonitor.isCapturing)
        let freshDiscardsBefore = freshMonitor.stopDiscardCount
        let mainStartsBeforeStale = m5.startCount

        // Fire stale callback -> must be a complete no-op on the new generation's monitor!
        savedStaleCb(true)
        XCTAssertTrue(freshMonitor.isCapturing, "stale permission callback must never stop a newer barge-in monitor")
        XCTAssertEqual(freshMonitor.stopDiscardCount, freshDiscardsBefore)
        XCTAssertEqual(m5.startCount, mainStartsBeforeStale)
        XCTAssertEqual(s5.phase, .processing)

        // 2. Dictation during active permission check tears down the current monitor cleanly.
        holdPermission = true
        stalePermissionCb = nil
        freshMonitor.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        let cid7 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transports[1].sentLines.last))["cancel_id"] as? String)
        transports[1].emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cid7)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        dictationOn = true
        stalePermissionCb?(true)
        XCTAssertFalse(freshMonitor.isCapturing)
        XCTAssertEqual(s5.phase, .ready)
        XCTAssertEqual(m5.startCount, mainStartsBeforeStale)
        XCTAssertNotNil(VoiceOutputBarrier.recordingLock(root: dir))
        dictationOn = false
        s5.closeSession()

        // 3. Dictation active right at voice interrupt must immediately tear down the monitor and release O_SHLOCK.
        let t5 = FakeTransport()
        let m5b = FakeCapture()
        let b5 = FakeCapture()
        var dictOnInterrupt = false
        let s5b = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { t5 },
            makeCapture: { m5b },
            makeBargeInCapture: { b5 },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            isDictationActive: { dictOnInterrupt }
        )
        s5b.setHostVisible(UUID(), visible: true)
        s5b.toggleRecordOrSend()
        t5.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        s5b.toggleRecordOrSend()
        t5.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(b5.isCapturing)
        let sentBeforeDict = t5.sentLines.count
        dictOnInterrupt = true
        b5.callbacks?.onBargeInEvent?(.interrupt(rms: 0.25, durationSeconds: 0.40))
        XCTAssertFalse(b5.isCapturing, "dictation at interrupt must tear down active barge-in monitor")
        XCTAssertEqual(t5.sentLines.count, sentBeforeDict)
        XCTAssertEqual(m5b.startCount, 1)
        XCTAssertNotNil(VoiceOutputBarrier.recordingLock(root: dir), "shared barge-in lock must be released on dictation")
        s5b.closeSession()
    }

    func testSmartTurnAsyncEOTEarlyCommitExtendResumeTimeoutAndFallback() throws {
        let scheduler = VoiceTestScheduler()
        let transport = FakeTransport()
        let capture = FakeCapture()
        capture.snapshotPCMToReturn = Data(repeating: 0x11, count: 6_400) // 200 ms @ 16 kHz
        capture.speechRevisionToReturn = 1

        let service = VoiceModeService(
            reserveCapture: { .nullDevice },
            makeTransport: { transport },
            makeCapture: { capture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            scheduleTimer: scheduler.schedule,
            smartTurnProbeDelay: 0.42,
            eotTimeout: 0.35
        )
        service.setHostVisible(UUID(), visible: true)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false,"smart_turn_available":true}"#)
        XCTAssertEqual(service.phase, .recording)
        XCTAssertEqual(capture.callbacks?.smartTurnProbeDuration, 0.42)
        XCTAssertNotNil(capture.callbacks?.onEOTProbe)

        // 1. Complete thought: probability < 0.90 (0.899) or out-of-range keeps regular VAD;
        //    exact boundary 0.90 with matching request_id + smart_turn_used: true commits, and
        //    duplicate eot_result for the same request_id is ignored.
        capture.callbacks?.onEOTProbe?(0.42, 1)
        let probeLow = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(probeLow["cmd"] as? String, "check_eot")
        let reqLow = try XCTUnwrap(probeLow["request_id"] as? String)
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqLow)\",\"complete\":true,\"probability\":0.899,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording, "probability 0.899 below 0.90 gate must keep regular VAD")
        // Duplicate eot_result for already-cleared request_id must be ignored even with 0.99.
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqLow)\",\"complete\":true,\"probability\":0.99,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording, "duplicate eot_result must be ignored")

        // Out-of-range / malformed probabilities on complete=true (0.89996, 1.2, -0.2, missing, null,
        // string, bool) must clear only the matching pending probe and keep regular VAD; foreign IDs
        // must not clear the active pending probe.
        for probClause in [
            "\"probability\":0.89996,",
            "\"probability\":1.2,",
            "\"probability\":-0.2,",
            "",
            "\"probability\":null,",
            "\"probability\":\"0.95\",",
            "\"probability\":true,",
        ] {
            capture.callbacks?.onEOTProbe?(0.42, 1)
            let reqBad = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
            transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"foreign-id\",\"complete\":true,\(probClause)\"smart_turn_used\":true}")
            transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqBad)\",\"complete\":true,\(probClause)\"smart_turn_used\":true}")
            XCTAssertEqual(service.phase, .recording, "bad complete=true (\(probClause)) must keep regular VAD")
            // Pending probe was cleared for reqBad -> follow-up 0.99 with same id must be ignored.
            transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqBad)\",\"complete\":true,\"probability\":0.99,\"smart_turn_used\":true}")
            XCTAssertEqual(service.phase, .recording, "matching bad eot_result must clear pending probe")
        }

        capture.callbacks?.onEOTProbe?(0.42, 1)
        let probe1 = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(probe1["cmd"] as? String, "check_eot")
        let req1 = try XCTUnwrap(probe1["request_id"] as? String)
        // Foreign malformed or valid eot_result must NOT clear req1.
        transport.emitLine(#"{"type":"eot_result","request_id":"wrong-id","complete":true,"probability":null,"smart_turn_used":true}"#)
        transport.emitLine(#"{"type":"eot_result","request_id":"wrong-id","complete":true,"probability":0.95,"smart_turn_used":true}"#)
        XCTAssertEqual(service.phase, .recording)
        // Exact boundary 0.90 with matching request_id commits and sends cmd=audio.
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req1)\",\"complete\":true,\"probability\":0.90,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .processing)
        let audioCmd = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(audioCmd["cmd"] as? String, "audio")
        let sentCountAfterCommit = transport.sentLines.count
        // Duplicate eot_result after commit must be a no-op.
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req1)\",\"complete\":true,\"probability\":0.95,\"smart_turn_used\":true}")
        XCTAssertEqual(transport.sentLines.count, sentCountAfterCommit)

        // 2. Incomplete thought extends pause ONLY for valid probability in [0, 1] (including 0.0);
        //    malformed/out-of-range complete=false keeps regular VAD and clears only matching pending probe.
        transport.emitLine(#"{"type":"turn_done","user_text":"Привет","answer_text":"Слушаю","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false,"session_no_lookup":false}"#)
        scheduler.advance(by: 0.5)
        XCTAssertEqual(service.phase, .recording)
        capture.speechRevisionToReturn = 2
        for badIncompleteClause in [
            "",
            "\"probability\":null,",
            "\"probability\":\"0.18\",",
            "\"probability\":false,",
            "\"probability\":-0.2,",
            "\"probability\":1.2,",
        ] {
            capture.callbacks?.onEOTProbe?(0.42, 2)
            let reqBadInc = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
            transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqBadInc)\",\"complete\":false,\(badIncompleteClause)\"smart_turn_used\":true}")
            XCTAssertEqual(service.phase, .recording)
            XCTAssertTrue(capture.extendPauseRevisions.isEmpty, "malformed complete=false (\(badIncompleteClause)) must not extend pause")
            // Pending probe was cleared -> subsequent valid complete=false for same id must be ignored.
            transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqBadInc)\",\"complete\":false,\"probability\":0.0,\"smart_turn_used\":true}")
            XCTAssertTrue(capture.extendPauseRevisions.isEmpty)
        }
        capture.callbacks?.onEOTProbe?(0.42, 2)
        let reqZero = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
        // Foreign malformed complete=false must NOT clear reqZero.
        transport.emitLine(#"{"type":"eot_result","request_id":"foreign-id","complete":false,"probability":null,"smart_turn_used":true}"#)
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(reqZero)\",\"complete\":false,\"probability\":0.0,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording)
        XCTAssertEqual(capture.extendPauseRevisions, [2], "valid probability 0.0 on complete=false must extend pause")

        capture.callbacks?.onEOTProbe?(0.42, 2)
        let req2 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req2)\",\"complete\":false,\"probability\":0.18,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording)
        XCTAssertEqual(capture.extendPauseRevisions, [2, 2])

        // 3. Speech resumption invalidates in-flight check_eot so late complete=true never cuts off speech.
        capture.callbacks?.onEOTProbe?(0.42, 2)
        let req3 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
        capture.speechRevisionToReturn = 3
        capture.callbacks?.onSpeechResumed?(3)
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req3)\",\"complete\":true,\"probability\":0.92,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording, "late eot_result after speech resumed must never commit")

        // 4. Timeout drops pending probe and falls back cleanly to deterministic endpoint detector.
        capture.callbacks?.onEOTProbe?(0.42, 3)
        let req4 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
        scheduler.advance(by: 0.40) // past 0.35 s eotTimeout
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req4)\",\"complete\":true,\"probability\":0.99,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording, "timed-out eot_result must be discarded")

        // 5. smart_turn_used: false (fallback/error in Python) must NOT early-commit.
        capture.callbacks?.onEOTProbe?(0.42, 3)
        let req5 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req5)\",\"complete\":true,\"probability\":0.75,\"smart_turn_used\":false}")
        XCTAssertEqual(service.phase, .recording, "fallback eot_result without smart_turn_used must keep deterministic detector")

        // 6. Concurrent audio-thread resumption caught atomically inside stopAndTakePCMIfSpeechRevisionMatches
        //    must keep recording untouched without stopping capture or sending audio.
        capture.callbacks?.onEOTProbe?(0.42, 3)
        let req6 = try XCTUnwrap(try decodeCommand(try XCTUnwrap(transport.sentLines.last))["request_id"] as? String)
        let sentBeforeRace = transport.sentLines.count
        capture.atomicCommitReturnsNil = true
        transport.emitLine("{\"type\":\"eot_result\",\"request_id\":\"\(req6)\",\"complete\":true,\"probability\":0.96,\"smart_turn_used\":true}")
        XCTAssertEqual(service.phase, .recording, "atomic revision mismatch must leave recording running")
        XCTAssertTrue(capture.isCapturing)
        XCTAssertEqual(transport.sentLines.count, sentBeforeRace)
        capture.atomicCommitReturnsNil = false
        service.closeSession()

        // 7. When smart_turn_available is false, probing stays completely disabled.
        let offTransport = FakeTransport()
        let offCapture = FakeCapture()
        let offService = VoiceModeService(
            reserveCapture: { .nullDevice },
            makeTransport: { offTransport },
            makeCapture: { offCapture },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false }
        )
        offService.setHostVisible(UUID(), visible: true)
        offService.toggleRecordOrSend()
        offTransport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false,"smart_turn_available":false}"#)
        XCTAssertEqual(offCapture.callbacks?.smartTurnProbeDuration, 0.0)
        XCTAssertNil(offCapture.callbacks?.onEOTProbe)
        offService.closeSession()
    }

    func testVoiceBargeInNarrowTailRetentionExpiryReturnFalseReactionAndReset() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let clock = VoiceTestScheduler()
        let transport = FakeTransport()
        let mainCapture = FakeCapture()
        let bargeIn = FakeCapture()
        var micPermissionChecks = 0
        let service = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { transport },
            makeCapture: { mainCapture },
            makeBargeInCapture: { bargeIn },
            requestMicPermission: { cb in
                micPermissionChecks += 1
                cb(true)
            },
            isMeetingActive: { false },
            scheduleTimer: clock.schedule
        )
        service.setHostVisible(UUID(), visible: true)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        let mainStartsInit = mainCapture.startCount

        // 1. Quiet on speech_state(false) closes monitor immediately (no background tail in silence).
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(bargeIn.isCapturing)
        bargeIn.hasActiveBargeInSpeechCandidate = false
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertFalse(bargeIn.isCapturing, "silence on speech_state(false) must close monitor immediately")

        // 2. Live speech candidate retains monitor <= 2.57 s (2.50 s window + 0.07 s tap slack);
        //    repeated false does NOT extend the timer; real speech_state(true) resumes seamlessly AND
        //    protects the next true->false pair.
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        let bargeStartsBeforeResume = bargeIn.startCount
        bargeIn.hasActiveBargeInSpeechCandidate = true
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(bargeIn.isCapturing, "active speech candidate must keep bounded <=2.57s tail")
        clock.advance(by: 1.60)
        XCTAssertTrue(bargeIn.isCapturing, "candidate survives slow multi-burst phrase past 1.4 s")
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        clock.advance(by: 1.00)
        XCTAssertFalse(bargeIn.isCapturing, "repeated speech_state(false) must not extend tail past 2.57 s")

        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        let startsAfterRestart = bargeIn.startCount
        bargeIn.hasActiveBargeInSpeechCandidate = true
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        clock.advance(by: 1.00)
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertEqual(bargeIn.startCount, startsAfterRestart, "speech_state(true) must resume without restarting monitor")
        clock.advance(by: 2.70)
        XCTAssertTrue(bargeIn.isCapturing, "cancelled tail timer must not kill monitor after speech_state(true)")
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(bargeIn.isCapturing, "next true->false after real speech_state(true) must also be protected")
        XCTAssertEqual(bargeStartsBeforeResume + 1, startsAfterRestart)

        // 3. During tail, .backchannelEnded preserves candidate without barge_in (when not ducked);
        //    actual .candidateExpired closes immediately without waiting for the 2.57 s ceiling.
        let sentBeforeBackchannel = transport.sentLines.count
        bargeIn.callbacks?.onBargeInEvent?(.backchannelEnded(durationSeconds: 0.18))
        XCTAssertTrue(bargeIn.isCapturing, "backchannelEnded during tail must preserve candidate through pause")
        XCTAssertEqual(transport.sentLines.count, sentBeforeBackchannel)
        bargeIn.hasActiveBargeInSpeechCandidate = false
        bargeIn.callbacks?.onBargeInEvent?(.candidateExpired)
        XCTAssertFalse(bargeIn.isCapturing, "actual candidate expiry must close tail immediately before 2.57 s")

        // 4. On turn_done with continuous auto-listen eligible and active candidate, immediately re-checks
        //    mic permission and promotes the SAME AEC session (SH -> EX) into normal listening.
        transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        clock.advance(by: 0.35)
        XCTAssertEqual(service.phase, .recording)
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        bargeIn.hasActiveBargeInSpeechCandidate = true
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(bargeIn.isCapturing)
        let startsBeforeTurnDonePromote = mainCapture.startCount
        let promotesBefore = bargeIn.promoteCount
        let permBefore = micPermissionChecks
        transport.emitLine(#"{"type":"turn_done","user_text":"Тест","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .recording, "auto-listen turn_done with candidate promotes directly to recording")
        XCTAssertFalse(service.speechDetected, "unconfirmed candidate must wait for real speech before hearing state")
        XCTAssertEqual(micPermissionChecks, permBefore + 1, "turn_done handoff must re-verify mic permission")
        XCTAssertEqual(bargeIn.promoteCount, promotesBefore + 1, "turn_done handoff promotes same AEC session in place")
        XCTAssertEqual(mainCapture.startCount, startsBeforeTurnDonePromote, "turn_done handoff must not restart fresh capture")

        // 5. Farewell turn_done clears tail immediately without promoting.
        service.toggleRecordOrSend()
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        bargeIn.hasActiveBargeInSpeechCandidate = true
        transport.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(bargeIn.isCapturing)
        transport.emitLine(#"{"type":"turn_done","user_text":"Пока","answer_text":"До связи","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertEqual(service.phase, .ready)
        XCTAssertFalse(bargeIn.isCapturing, "farewell turn_done must close monitor immediately")
        XCTAssertEqual(mainCapture.startCount, mainStartsInit + 1)
        service.closeSession()
    }

    func testVoiceBargeInNarrowTailResetsOnBarriersAndIgnoresStaleTimer() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // 1. Stale tail timer from an older session/monitor must never stop a newer monitor.
        var savedTailActions: [@MainActor () -> Void] = []
        let tailCeiling = VoiceModeService.defaultBargeInConfig.multiBurstWindowDuration
            + VoiceBargeInDetector.Config.tapDeliverySlackDuration
        let scheduler: VoiceModeService.TimerScheduler = { delay, action in
            if abs(delay - tailCeiling) < 0.01 {
                savedTailActions.append(action)
            }
            return {}
        }
        var transports: [FakeTransport] = []
        var bargeIns: [FakeCapture] = []
        let hostId = UUID()
        var meetingActive = false
        var dictationActive = false
        let svc = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: {
                let t = FakeTransport()
                transports.append(t)
                return t
            },
            makeCapture: { FakeCapture() },
            makeBargeInCapture: {
                let b = FakeCapture()
                bargeIns.append(b)
                return b
            },
            requestMicPermission: { $0(true) },
            isMeetingActive: { meetingActive },
            isDictationActive: { dictationActive },
            scheduleTimer: scheduler
        )
        svc.setHostVisible(hostId, visible: true)
        svc.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        svc.toggleRecordOrSend()
        transports[0].emitLine(#"{"type":"speech_state","speaking":true}"#)
        bargeIns[0].hasActiveBargeInSpeechCandidate = true
        transports[0].emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertEqual(savedTailActions.count, 1)
        let staleTailFire = savedTailActions[0]

        // Close old session and open a fresh session + fresh monitor, then fire stale tail timer.
        svc.closeSession()
        svc.toggleRecordOrSend()
        transports[1].emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        svc.toggleRecordOrSend()
        transports[1].emitLine(#"{"type":"speech_state","speaking":true}"#)
        let freshMonitor = bargeIns[1]
        XCTAssertTrue(freshMonitor.isCapturing)
        staleTailFire()
        XCTAssertTrue(freshMonitor.isCapturing, "stale tail timer must never close a newer monitor")

        // 2. Active tail resets immediately on cancel, hide window, meeting, dictation, or continuousMode == false.
        freshMonitor.hasActiveBargeInSpeechCandidate = true
        transports[1].emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(freshMonitor.isCapturing)
        svc.cancelCurrent()
        XCTAssertFalse(freshMonitor.isCapturing, "cancelCurrent must clear active tail immediately")
        svc.closeSession()

        // Non-continuous mode: turn_done must NOT retain tail because auto-listen is disabled.
        let tNC = FakeTransport()
        let bNC = FakeCapture()
        let sNC = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { tNC },
            makeCapture: { FakeCapture() },
            makeBargeInCapture: { bNC },
            requestMicPermission: { $0(true) },
            isMeetingActive: { false },
            scheduleTimer: VoiceTestScheduler().schedule,
            continuousMode: false
        )
        sNC.setHostVisible(UUID(), visible: true)
        sNC.toggleRecordOrSend()
        tNC.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sNC.toggleRecordOrSend()
        tNC.emitLine(#"{"type":"speech_state","speaking":true}"#)
        bNC.hasActiveBargeInSpeechCandidate = true
        tNC.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(bNC.isCapturing)
        tNC.emitLine(#"{"type":"turn_done","user_text":"Привет","answer_text":"Ок","intent":"chitchat","error":"","interrupted":false,"paused_for_meeting":false}"#)
        XCTAssertFalse(bNC.isCapturing, "turn_done without auto-listen must clear tail immediately")
        sNC.closeSession()

        // Meeting start or host hide during active tail clears immediately.
        let tBar = FakeTransport()
        let bBar = FakeCapture()
        let hBar = UUID()
        let sBar = VoiceModeService(
            reserveCapture: { VoiceOutputBarrier.recordingLock(root: dir) },
            reserveBargeInLease: { VoiceOutputBarrier.sharedVoiceLease(root: dir) },
            makeTransport: { tBar },
            makeCapture: { FakeCapture() },
            makeBargeInCapture: { bBar },
            requestMicPermission: { $0(true) },
            isMeetingActive: { meetingActive },
            isDictationActive: { dictationActive },
            scheduleTimer: VoiceTestScheduler().schedule
        )
        sBar.setHostVisible(hBar, visible: true)
        sBar.toggleRecordOrSend()
        tBar.emitLine(#"{"type":"ready","state":"idle","meeting_active":false}"#)
        sBar.toggleRecordOrSend()
        tBar.emitLine(#"{"type":"speech_state","speaking":true}"#)
        bBar.hasActiveBargeInSpeechCandidate = true
        tBar.emitLine(#"{"type":"speech_state","speaking":false}"#)
        XCTAssertTrue(bBar.isCapturing)
        sBar.setHostVisible(hBar, visible: false)
        XCTAssertFalse(bBar.isCapturing, "hiding last host must clear active tail immediately")
        meetingActive = false
        dictationActive = false
    }

    // MARK: - Helpers

    private func decodeCommand(_ data: Data) throws -> [String: Any] {
        let body = data.last == 0x0A ? Data(data.dropLast()) : data
        return try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
    }
}

extension VoiceModeTests {
    final class TestWindow: NSWindow {
        var simulatedVisible = true
        var simulatedMiniaturized = false

        override var isVisible: Bool { simulatedVisible }
        override var isMiniaturized: Bool { simulatedMiniaturized }

        func setSimulatedVisible(_ visible: Bool) {
            willChangeValue(for: \.isVisible)
            simulatedVisible = visible
            didChangeValue(for: \.isVisible)
        }
    }

    // MARK: - Synthetic test doubles (no audio hardware, no subprocesses, no disk I/O)

    final class FakeTransport: VoiceProcessTransporting {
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

    final class FakeCapture: VoiceAudioCapturing {
        private(set) var isCapturing = false
        var aecEnabled = true
        var hasActiveBargeInSpeechCandidate = false
        var hasConfirmedBargeInInterrupt = false
        var startError: Error?
        var pcmToReturn = Data([0x01, 0x00, 0xFF, 0x7F])
        var snapshotPCMToReturn = Data()
        var extendPauseRevisions: [Int] = []
        var speechRevisionToReturn = 0
        var trimmedStartSampleToReturn = 0
        var lastFromSample: Int?
        var startCount = 0
        var promoteCount = 0
        var supportsInPlacePromotion = true
        var atomicCommitReturnsNil = false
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

        func promoteToRecording(callbacks: VoiceCaptureCallbacks) -> Bool {
            guard supportsInPlacePromotion, isCapturing, aecEnabled else { return false }
            promoteCount += 1
            self.onLimitReached = callbacks.onLimitReached
            self.callbacks = callbacks
            return true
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

        func stopAndTakePCMIfSpeechRevisionMatches(_ expectedRevision: Int) -> Data? {
            if atomicCommitReturnsNil || speechRevisionToReturn != expectedRevision {
                return nil
            }
            return stopAndTakePCM(fromSample: trimmedStartSampleToReturn)
        }

        func snapshotRecentPCM(maxSeconds: Double) -> Data {
            _ = maxSeconds
            return snapshotPCMToReturn
        }

        func extendCurrentPause(forRevision revision: Int) {
            extendPauseRevisions.append(revision)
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
}

#endif
