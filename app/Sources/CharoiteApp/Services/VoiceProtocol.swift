import Foundation

#if os(macOS)

/// NDJSON commands sent from Swift to `src/voice.py --mode ndjson --force`.
enum VoiceCommand: Equatable {
    case audio(pcmS16LE: Data)
    case bargeIn(partialText: String = "", durationSeconds: Double, ended: Bool = false, micRMS: Double, vadSpeech: Bool = true)
    case checkEOT(requestId: String, silenceSeconds: Double, pcmS16LE: Data)
    case cancel
    case cancelBarrier(id: String)
    case stop
    case setSessionNoLookup

    /// Encodes one command as a single-line UTF-8 JSON object terminated by `\n`.
    func encodedLine() throws -> Data {
        let payload: [String: Any]
        switch self {
        case .audio(let pcm):
            payload = [
                "cmd": "audio",
                "pcm_s16le": pcm.base64EncodedString(),
            ]
        case .bargeIn(let partialText, let durationSeconds, let ended, let micRMS, let vadSpeech):
            let safeDuration = durationSeconds.isFinite ? max(0.0, durationSeconds) : 0.0
            let safeRMS = micRMS.isFinite ? max(0.0, min(1.0, micRMS)) : 0.0
            payload = [
                "cmd": "barge_in",
                "text": partialText,
                "duration_s": safeDuration,
                "ended": ended,
                "mic_rms": safeRMS,
                "vad_speech": vadSpeech,
            ]
        case .checkEOT(let requestId, let silenceSeconds, let pcm):
            let safeSilence = silenceSeconds.isFinite ? max(0.0, silenceSeconds) : 0.0
            payload = [
                "cmd": "check_eot",
                "request_id": requestId,
                "silence_s": safeSilence,
                "pcm_s16le": pcm.base64EncodedString(),
            ]
        case .cancel:
            payload = ["cmd": "cancel"]
        case .cancelBarrier(let id):
            payload = ["cmd": "cancel", "cancel_id": id]
        case .stop:
            payload = ["cmd": "stop"]
        case .setSessionNoLookup:
            payload = ["cmd": "set_session_no_lookup", "enabled": true]
        }
        var data = try JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys, .withoutEscapingSlashes])
        data.append(0x0A)
        return data
    }
}

/// Ephemeral turn outcome displayed temporarily in `LocalChatView` (never persisted to chat history).
struct VoiceTurnEntry: Identifiable, Equatable {
    let id: UUID
    var userText: String
    var answerText: String
    var sources: [MemoryScreenPolicy.Source]
    var intent: String
    var errorCode: String
    var error: String
    var interrupted: Bool
    var pausedForMeeting: Bool
    var sessionNoLookup: Bool

    init(
        id: UUID = UUID(),
        userText: String = "",
        answerText: String = "",
        sources: [MemoryScreenPolicy.Source] = [],
        intent: String = "",
        errorCode: String = "",
        error: String = "",
        interrupted: Bool = false,
        pausedForMeeting: Bool = false,
        sessionNoLookup: Bool = false
    ) {
        self.id = id
        self.userText = userText
        self.answerText = answerText
        self.sources = sources
        self.intent = intent
        self.errorCode = errorCode
        self.error = error
        self.interrupted = interrupted
        self.pausedForMeeting = pausedForMeeting
        self.sessionNoLookup = sessionNoLookup
    }
}

/// Events emitted by `src/voice.py --mode ndjson --force` on stdout.
enum VoiceEvent: Equatable {
    case ready(state: String, meetingActive: Bool, smartTurnAvailable: Bool = false)
    case answerReady(VoiceTurnEntry)
    case turnDone(VoiceTurnEntry)
    case speechState(speaking: Bool)
    case speechLevel(Double)
    case bargeIn(action: String, state: String, epoch: Int)
    case eotResult(requestId: String?, complete: Bool, probability: Double?, smartTurnUsed: Bool)
    case cancelled(cancelId: String?, audioStopped: Bool, sessionNoLookup: Bool)
    case sessionNoLookupConfirmed
    case error(String)
    case meetingPaused(reason: String, sessionNoLookup: Bool = false)
    case ignored(type: String)

    /// Returns a Bool only for true JSON booleans (rejects numbers like 0/1, strings, null).
    private static func strictBool(_ value: Any?) -> Bool? {
        guard let num = value as? NSNumber,
              CFGetTypeID(num) == CFBooleanGetTypeID() else {
            return nil
        }
        return num.boolValue
    }

    private static func explain(_ code: String) -> String {
        switch code {
        case "": return ""
        case "stt_unavailable":
            return L.t("Проверьте модель распознавания. Для русского языка выберите и загрузите GigaAM.",
                       "Check the installed speech recognition model. For Russian, select and download GigaAM.",
                       "请检查本地语音识别模型。识别俄语时，请选择并下载 GigaAM。")
        case "tts_unavailable":
            return L.t("Озвучка недоступна. Проверьте голос macOS или локальный сервер синтеза.",
                       "Speech output is unavailable. Check the macOS voice or local speech server.",
                       "无法播放语音。请检查 macOS 语音或本地语音合成服务。")
        case "empty_utterance":
            return L.t("Не удалось разобрать вопрос. Попробуйте ещё раз.",
                       "Could not hear the question. Try again.", "未能识别问题。请再试一次。")
        case "invalid_pcm":
            return L.t("Не удалось передать звук микрофона. Попробуйте ещё раз.",
                       "Could not transfer microphone audio. Try again.", "无法传输麦克风音频。请再试一次。")
        case "evidence_timeout", "retrieval_concurrency_limit":
            return L.t("Поиск по графу занял слишком много времени.",
                       "Graph search timed out.", "知识图谱搜索超时。")
        default:
            return L.t("Проверьте доступность Ollama и локальных моделей.",
                       "Check Ollama and the installed local models.", "请检查 Ollama 和本地模型。")
        }
    }

    static func parse(lineData: Data) -> VoiceEvent? {
        let trimmed = lineData.trimmingWhitespaceBytes()
        guard !trimmed.isEmpty else { return nil }
        guard let obj = try? JSONSerialization.jsonObject(with: trimmed, options: []) as? [String: Any],
              let type = obj["type"] as? String else {
            return .error(L.t(
                "Некорректный ответ голосового процесса",
                "Invalid response from voice process",
                "语音进程返回了无效响应"
            ))
        }
        switch type {
        case "ready":
            // Only the two startup states are valid. Unknown states must never arm the microphone.
            guard let state = obj["state"] as? String, state == "idle" || state == "paused_meeting",
                  let meetingActive = strictBool(obj["meeting_active"]) else {
                return .error(L.t(
                    "Некорректный сигнал готовности голосового процесса",
                    "Invalid ready handshake from voice process",
                    "语音进程就绪信号无效"
                ))
            }
            let smartTurnAvailable = strictBool(obj["smart_turn_available"]) ?? false
            return .ready(state: state, meetingActive: meetingActive, smartTurnAvailable: smartTurnAvailable)
        case "answer_ready", "turn_done":
            let paths = (obj["source_rels"] as? [String]) ?? []
            let sources = paths.prefix(2).compactMap { rel -> MemoryScreenPolicy.Source? in
                let parts = rel.components(separatedBy: "/")
                guard parts.count >= 2, GraphFolders.all.contains(parts[0]), rel.hasSuffix(".md"),
                      !parts.contains(where: { $0.isEmpty || $0.hasPrefix(".") }),
                      !rel.contains("\\"), rel.rangeOfCharacter(from: .controlCharacters) == nil,
                      !GraphFolders.isChatExcluded(rel) else { return nil }
                return MemoryScreenPolicy.Source(rel: rel, kind: MemoryScreenPolicy.kind(of: rel))
            }
            let errorCode = (obj["error"] as? String) ?? ""
            let entry = VoiceTurnEntry(
                userText: (obj["user_text"] as? String) ?? "",
                answerText: (obj["answer_text"] as? String) ?? "",
                sources: sources,
                intent: (obj["intent"] as? String) ?? "",
                errorCode: errorCode,
                error: explain(errorCode),
                interrupted: strictBool(obj["interrupted"]) ?? false,
                pausedForMeeting: strictBool(obj["paused_for_meeting"]) ?? false,
                sessionNoLookup: strictBool(obj["session_no_lookup"]) ?? false
            )
            return type == "answer_ready" ? .answerReady(entry) : .turnDone(entry)
        case "cancelled":
            let cancelId = obj["cancel_id"] as? String
            let audioStopped = strictBool(obj["audio_stopped"]) ?? false
            let noLookup = strictBool(obj["session_no_lookup"]) ?? false
            return .cancelled(cancelId: cancelId, audioStopped: audioStopped, sessionNoLookup: noLookup)
        case "session_no_lookup":
            guard strictBool(obj["enabled"]) == true else {
                return .ignored(type: type)
            }
            return .sessionNoLookupConfirmed
        case "speech_state":
            guard let speaking = strictBool(obj["speaking"]) else {
                return .ignored(type: type)
            }
            return .speechState(speaking: speaking)
        case "speech_level":
            guard let num = obj["level"] as? NSNumber,
                  CFGetTypeID(num) != CFBooleanGetTypeID() else {
                return .ignored(type: type)
            }
            let level = num.doubleValue
            guard level.isFinite else { return .ignored(type: type) }
            return .speechLevel(max(0.0, min(1.0, level)))
        case "barge_in":
            guard let action = obj["action"] as? String,
                  let state = obj["state"] as? String else {
                return .ignored(type: type)
            }
            let epoch = (obj["epoch"] as? NSNumber)?.intValue ?? 0
            return .bargeIn(action: action, state: state, epoch: epoch)
        case "eot_result":
            guard let complete = strictBool(obj["complete"]) else {
                return .ignored(type: type)
            }
            let requestId = obj["request_id"] as? String
            let smartTurnUsed = strictBool(obj["smart_turn_used"]) ?? false
            var probability: Double?
            if let num = obj["probability"] as? NSNumber,
               CFGetTypeID(num) != CFBooleanGetTypeID() {
                let raw = num.doubleValue
                if raw.isFinite {
                    probability = raw
                }
            }
            return .eotResult(
                requestId: requestId,
                complete: complete,
                probability: probability,
                smartTurnUsed: smartTurnUsed
            )
        case "error":
            let code = (obj["error"] as? String) ?? "unknown"
            if code == "meeting_active" { return .meetingPaused(reason: code) }
            return .error(explain(code))
        case "meeting_paused":
            let reason = (obj["reason"] as? String) ?? ""
            return .meetingPaused(reason: reason, sessionNoLookup: strictBool(obj["session_no_lookup"]) ?? false)
        default:
            return .ignored(type: type)
        }
    }
}

/// Incremental bounded UTF-8 NDJSON line splitter for streaming process stdout chunks.
struct VoiceNDJSONParser {
    /// Safety cap for a single stdout line (256 KiB).
    static let maxLineBytes = 256 * 1024

    private let lineLimit: Int
    private var buffer = Data()
    private var discardingOversizedLine = false

    init(maxLineBytes: Int = VoiceNDJSONParser.maxLineBytes) {
        self.lineLimit = max(64, maxLineBytes)
    }

    mutating func append(_ chunk: Data) -> [VoiceEvent] {
        guard !chunk.isEmpty else { return [] }
        var events: [VoiceEvent] = []
        var cursor = chunk.startIndex

        while cursor < chunk.endIndex {
            if discardingOversizedLine {
                if let nl = chunk[cursor...].firstIndex(of: 0x0A) {
                    discardingOversizedLine = false
                    cursor = chunk.index(after: nl)
                    continue
                }
                return events
            }

            if let nl = chunk[cursor...].firstIndex(of: 0x0A) {
                let sliceLen = chunk.distance(from: cursor, to: nl)
                if buffer.count + sliceLen > lineLimit {
                    buffer.removeAll(keepingCapacity: false)
                    events.append(oversizedError())
                } else {
                    buffer.append(chunk[cursor..<nl])
                    let line = buffer
                    buffer.removeAll(keepingCapacity: false)
                    if let event = VoiceEvent.parse(lineData: line) {
                        events.append(event)
                    }
                }
                cursor = chunk.index(after: nl)
            } else {
                let remaining = chunk.distance(from: cursor, to: chunk.endIndex)
                if buffer.count + remaining > lineLimit {
                    buffer.removeAll(keepingCapacity: false)
                    discardingOversizedLine = true
                    events.append(oversizedError())
                } else {
                    buffer.append(chunk[cursor..<chunk.endIndex])
                }
                break
            }
        }
        return events
    }

    mutating func flush() -> [VoiceEvent] {
        if discardingOversizedLine {
            discardingOversizedLine = false
            buffer.removeAll(keepingCapacity: false)
            return []
        }
        guard !buffer.isEmpty else { return [] }
        let tail = buffer
        buffer.removeAll(keepingCapacity: false)
        if let event = VoiceEvent.parse(lineData: tail) {
            return [event]
        }
        return []
    }

    mutating func reset() {
        buffer.removeAll(keepingCapacity: false)
        discardingOversizedLine = false
    }

    private func oversizedError() -> VoiceEvent {
        .error(L.t(
            "Слишком длинный ответ голосового процесса",
            "Voice process output line exceeded limit",
            "语音进程输出行超出限制"
        ))
    }
}

private extension Data {
    func trimmingWhitespaceBytes() -> Data {
        var start = startIndex
        var end = endIndex
        while start < end, isASCIIWhitespace(self[start]) {
            start = index(after: start)
        }
        while end > start, isASCIIWhitespace(self[index(before: end)]) {
            end = index(before: end)
        }
        return start == startIndex && end == endIndex ? self : Data(self[start..<end])
    }

    private func isASCIIWhitespace(_ b: UInt8) -> Bool {
        b == 0x20 || b == 0x09 || b == 0x0D || b == 0x0A
    }
}

#endif
