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
        // 1. With hardware AEC enabled: speech_state(true) starts barge-in monitor,
        //    duck/backchannel send cmd=barge_in, sustained speech interrupts and re-opens mic.
        let transport = FakeTransport()
        let mainCapture = FakeCapture()
        let bargeInCapture = FakeCapture()
        let service = VoiceModeService(
            reserveCapture: { .nullDevice },
            reserveBargeInCapture: { .nullDevice },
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
        XCTAssertFalse(bargeInCapture.isCapturing, "barge-in monitor must close immediately on interrupt")
        let cancelPayload = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(cancelPayload["cmd"] as? String, "cancel")
        let cancelId = try XCTUnwrap(cancelPayload["cancel_id"] as? String)

        transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(cancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(service.phase, .recording)
        XCTAssertTrue(mainCapture.isCapturing)

        // Server-side barge_in interrupt event must also close monitor and transition to cancel+listen.
        service.toggleRecordOrSend()
        XCTAssertEqual(service.phase, .processing)
        XCTAssertFalse(mainCapture.isCapturing)
        transport.emitLine(#"{"type":"speech_state","speaking":true}"#)
        XCTAssertTrue(bargeInCapture.isCapturing)
        transport.emitLine(#"{"type":"barge_in","action":"interrupt","state":"interrupted","epoch":3}"#)
        XCTAssertFalse(bargeInCapture.isCapturing)
        let srvCancel = try decodeCommand(try XCTUnwrap(transport.sentLines.last))
        XCTAssertEqual(srvCancel["cmd"] as? String, "cancel")
        let srvCancelId = try XCTUnwrap(srvCancel["cancel_id"] as? String)
        XCTAssertNotEqual(srvCancelId, cancelId)
        transport.emitLine("{\"type\":\"cancelled\",\"cancel_id\":\"\(srvCancelId)\",\"audio_stopped\":true,\"session_no_lookup\":false}")
        XCTAssertEqual(service.phase, .recording)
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
            reserveCapture: { .nullDevice },
            reserveBargeInCapture: { .nullDevice },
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
            reserveCapture: { .nullDevice },
            reserveBargeInCapture: { .nullDevice },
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

    // MARK: - Helpers

    private func decodeCommand(_ data: Data) throws -> [String: Any] {
        let body = data.last == 0x0A ? Data(data.dropLast()) : data
        return try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
    }
}

private extension VoiceModeTests {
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
}

#endif
