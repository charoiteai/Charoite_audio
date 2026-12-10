import Foundation

#if os(macOS)

enum MeetingAudioTrack: String, CaseIterable, Identifiable, Sendable {
    case blackhole
    case mic

    var id: String { rawValue }

    var title: String {
        switch self {
        case .blackhole: return L.t("Собеседник", "Others", "对方")
        case .mic: return L.t("Микрофон", "Mic", "麦克风")
        }
    }
}

struct MeetingAudioTracks: Equatable, Sendable {
    let stamp: String
    let startSecondsOfDay: Int?
    let blackhole: URL?
    let mic: URL?

    var availableTracks: [MeetingAudioTrack] {
        var out: [MeetingAudioTrack] = []
        if blackhole != nil { out.append(.blackhole) }
        if mic != nil { out.append(.mic) }
        return out
    }

    var isEmpty: Bool { blackhole == nil && mic == nil }

    func url(for track: MeetingAudioTrack) -> URL? {
        switch track {
        case .blackhole: return blackhole
        case .mic: return mic
        }
    }
}

struct TranscriptCue: Equatable, Sendable {
    let speaker: String
    let timeLabel: String
    let secondsOfDay: Int
}

/// Read-only поиск локальных WAV-записей встречи и расчёт позиции по таймкоду реплики (№1210).
///
/// Не изменяет и не удаляет файлы на диске; соблюдает контракт имён из
/// `src/meeting_stamp.py` и `src/live_sidecar.py` (`<stamp>_blackhole.wav`,
/// `<stamp>_mic.wav`, сайдкар `<имя>.md.live.json`, суффиксы `-N`, отказ на
/// симлинки и на чужую соседку в той же минуте).
enum MeetingAudioResolver {
    private static let blockHeaderRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\*\*(.+?)\*\*\s*\[(\d{1,2}:\d{2}(?::\d{2})?)(?:\s*[–—-]\s*\d{1,2}:\d{2}(?::\d{2})?)?\]\s*:\s*$"#
    )
    private static let exactStampRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\d{4}-\d{2}-\d{2}_\d{6}(?:-\d+)?$"#
    )
    private static let minuteStampRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\d{4}-\d{2}-\d{2}_\d{4}(?:-\d+)?$"#
    )
    private static let bareMinuteRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\d{4}-\d{2}-\d{2}_\d{4}$"#
    )
    private static let neutralSpeakerRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^(?:собеседник|speaker|участник|неизвестный|unknown|说话人)(?:\s+\d+)?$"#
    )

    static func parseUtteranceCue(from line: String) -> TranscriptCue? {
        let trimmed = line.trimmingCharacters(in: CharacterSet(charactersIn: "\r"))
        guard let regex = blockHeaderRegex else { return nil }
        let ns = trimmed as NSString
        let range = NSRange(location: 0, length: ns.length)
        guard let match = regex.firstMatch(in: trimmed, range: range),
              match.numberOfRanges >= 3 else { return nil }
        let speaker = ns.substring(with: match.range(at: 1)).trimmingCharacters(in: .whitespaces)
        let timeLabel = ns.substring(with: match.range(at: 2))
        guard !speaker.isEmpty, let seconds = parseClockSeconds(timeLabel) else { return nil }
        return TranscriptCue(speaker: speaker, timeLabel: timeLabel, secondsOfDay: seconds)
    }

    /// Карта «индекс строки в `fileParts` → реплика с таймкодом».
    /// Останавливается на хвосте `## Ко-мышление`, чтобы заметки модели не получали кнопок Play.
    static func cuesByPartIndex(for parts: [MeetingCardFilePart]) -> [Int: TranscriptCue] {
        var result: [Int: TranscriptCue] = [:]
        for (idx, part) in parts.enumerated() {
            guard case .markdown(let line) = part else { continue }
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.hasPrefix("## Ко-мышление") {
                break
            }
            if let cue = parseUtteranceCue(from: line) {
                result[idx] = cue
            }
        }
        return result
    }

    static func parseClockSeconds(_ label: String) -> Int? {
        let parts = label.split(separator: ":")
        guard parts.count == 2 || parts.count == 3,
              let hour = Int(parts[0]), let minute = Int(parts[1]),
              (0...23).contains(hour), (0...59).contains(minute) else { return nil }
        let second: Int
        if parts.count == 3 {
            guard let sec = Int(parts[2]), (0...59).contains(sec) else { return nil }
            second = sec
        } else {
            second = 0
        }
        return hour * 3600 + minute * 60 + second
    }

    static func parseStampSecondsOfDay(_ stamp: String) -> Int? {
        let chars = Array(stamp)
        guard chars.count >= 15, chars[10] == "_" else { return nil }
        let hourStr = String(chars[11..<13])
        let minStr = String(chars[13..<15])
        guard let hour = Int(hourStr), let minute = Int(minStr),
              (0...23).contains(hour), (0...59).contains(minute) else { return nil }
        var second = 0
        if chars.count >= 17,
           chars[15].isASCII, chars[15].isNumber,
           chars[16].isASCII, chars[16].isNumber,
           let sec = Int(String(chars[15..<17])), (0...59).contains(sec) {
            second = sec
        }
        return hour * 3600 + minute * 60 + second
    }

    static func offsetSeconds(
        cueSeconds: Int,
        recordingStartSeconds: Int?,
        duration: TimeInterval
    ) -> TimeInterval {
        guard let start = recordingStartSeconds else { return 0 }
        var delta = cueSeconds - start
        if delta < -12 * 3600 {
            delta += 24 * 3600
        }
        let clampedLow = max(0, Double(delta))
        if duration > 0 {
            return min(clampedLow, max(0, duration - 0.5))
        }
        return clampedLow
    }

    static func recordingsDir(root: URL) -> URL {
        let cfg = root.appendingPathComponent("config/config.yaml")
        if let text = try? String(contentsOf: cfg, encoding: .utf8),
           let raw = AppSettings.parseValue("recordings_dir", in: text),
           !raw.isEmpty {
            let expanded = (raw as NSString).expandingTildeInPath
            if expanded.hasPrefix("/") {
                return URL(fileURLWithPath: expanded, isDirectory: true)
            }
            return root.appendingPathComponent(expanded, isDirectory: true)
        }
        return root.appendingPathComponent("recordings", isDirectory: true)
    }

    static func ownerName(root: URL) -> String? {
        let cfg = root.appendingPathComponent("config/config.yaml")
        guard let text = try? String(contentsOf: cfg, encoding: .utf8) else { return nil }
        return AppSettings.parseValue("user_name", in: text)
    }

    static func resolveTracks(
        transcriptURL: URL,
        meetingID: String,
        recordingsDir: URL
    ) -> MeetingAudioTracks? {
        guard let dirValues = try? recordingsDir.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey]),
              dirValues.isDirectory == true,
              dirValues.isSymbolicLink != true else { return nil }

        let stem = transcriptURL.deletingPathExtension().lastPathComponent
        // Посекундный штамп из имени встречи/стенограммы авторитетен и не
        // переопределяется сайдкаром (контракт `src/live_sidecar.py:exact_stamp`).
        if let nameExact = exactStampPrefix(of: meetingID) ?? exactStampPrefix(of: stem) {
            return buildTracks(stamp: nameExact, recordingsDir: recordingsDir)
        }

        let directMinute = minuteStampPrefix(of: meetingID) ?? minuteStampPrefix(of: stem)
        let minutePrefix = bareMinutePrefix(of: meetingID) ?? bareMinutePrefix(of: stem)

        if let minutePrefix, directMinute == minutePrefix,
           let sidecarExact = exactStampFromSidecar(
               transcriptURL: transcriptURL,
               expectedMinute: minutePrefix) {
            return buildTracks(stamp: sidecarExact, recordingsDir: recordingsDir)
        }

        if let directMinute,
           let direct = buildTracks(stamp: directMinute, recordingsDir: recordingsDir) {
            return direct
        }

        guard let minutePrefix else { return nil }

        guard let items = try? FileManager.default.contentsOfDirectory(atPath: recordingsDir.path) else {
            return nil
        }
        var candidates: Set<String> = []
        for name in items where name.hasPrefix(minutePrefix) {
            for suffix in ["_blackhole.wav", "_mic.wav", "_blackhole.pcm", "_mic.pcm"] {
                if name.hasSuffix(suffix) {
                    let base = String(name.dropLast(suffix.count))
                    if matches(exactStampRegex, base) { candidates.insert(base) }
                } else if let range = name.range(of: "\(suffix).part") {
                    let base = String(name[..<range.lowerBound])
                    if matches(exactStampRegex, base) { candidates.insert(base) }
                }
            }
        }
        guard candidates.count == 1, let only = candidates.first else { return nil }
        if hasOtherOwner(forStamp: only, currentTranscript: transcriptURL) {
            return nil
        }
        return buildTracks(stamp: only, recordingsDir: recordingsDir)
    }

    static func preferredTrack(
        forSpeaker speaker: String,
        ownerName: String?,
        available: MeetingAudioTracks,
        userSelectedTrack: MeetingAudioTrack? = nil
    ) -> MeetingAudioTrack? {
        let tracks = available.availableTracks
        guard !tracks.isEmpty else { return nil }
        if tracks.count == 1 { return tracks[0] }
        let normalized = speaker.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let micLabels: Set<String> = ["вы", "you", "我", "микрофон", "mic", "я"]
        if micLabels.contains(normalized) { return .mic }
        if let owner = ownerName?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
           !owner.isEmpty,
           normalized == owner {
            return .mic
        }
        // Нейтральные метки (`Собеседник N`) в `rebuild_transcript.py` могут
        // принадлежать и микрофонному каналу: не перебиваем ручной выбор дорожки.
        if matches(neutralSpeakerRegex, normalized),
           let selected = userSelectedTrack,
           available.url(for: selected) != nil {
            return selected
        }
        return .blackhole
    }

    static func formatTime(_ seconds: TimeInterval) -> String {
        let total = max(0, Int(seconds.rounded(.down)))
        let hours = total / 3600
        let mins = (total % 3600) / 60
        let secs = total % 60
        if hours > 0 {
            return String(format: "%d:%02d:%02d", hours, mins, secs)
        }
        return String(format: "%02d:%02d", mins, secs)
    }

    /// Проверяет, принадлежит ли посекундный штамп `stamp` другой стенограмме или её сайдкару
    /// в каталоге `transcripts/` (по правилу `src/meeting_stamp.py:resolve_stamp`, Critical #1).
    private static func hasOtherOwner(forStamp stamp: String, currentTranscript: URL) -> Bool {
        let tdir = currentTranscript.deletingLastPathComponent()
        let currentStd = currentTranscript.standardizedFileURL
        let currentSidecarStd = sidecarURL(for: currentTranscript).standardizedFileURL
        guard let entries = try? FileManager.default.contentsOfDirectory(atPath: tdir.path) else {
            return true
        }
        for name in entries {
            let url = tdir.appendingPathComponent(name)
            if name.hasSuffix(".md") {
                guard url.standardizedFileURL != currentStd else { continue }
                let stem = String(name.dropLast(3))
                if stem == stamp || stem.hasPrefix(stamp + "_") {
                    return true
                }
            } else if name.hasSuffix(".md.live.json") {
                guard url.standardizedFileURL != currentSidecarStd else { continue }
                let neighborStem = String(name.dropLast(".md.live.json".count))
                guard let neighborMinute = bareMinutePrefix(of: neighborStem),
                      neighborMinute == bareMinutePrefix(of: stamp) else { continue }
                if readSidecarStamp(at: url) == stamp {
                    return true
                }
            }
        }
        return false
    }

    private static func buildTracks(stamp: String, recordingsDir: URL) -> MeetingAudioTracks? {
        let blackhole = regularWav(recordingsDir.appendingPathComponent("\(stamp)_blackhole.wav"))
        let mic = regularWav(recordingsDir.appendingPathComponent("\(stamp)_mic.wav"))
        guard blackhole != nil || mic != nil else { return nil }
        return MeetingAudioTracks(
            stamp: stamp,
            startSecondsOfDay: parseStampSecondsOfDay(stamp),
            blackhole: blackhole,
            mic: mic)
    }

    private static func regularWav(_ url: URL) -> URL? {
        guard let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
              values.isRegularFile == true,
              values.isSymbolicLink != true else { return nil }
        return url
    }

    /// Каноническое имя сайдкара (`src/live_sidecar.py:43,335`): `<имя>.md.live.json`.
    static func sidecarURL(for transcriptURL: URL) -> URL {
        transcriptURL.appendingPathExtension("live.json")
    }

    private static func exactStampFromSidecar(
        transcriptURL: URL,
        expectedMinute: String
    ) -> String? {
        guard let stamp = readSidecarStamp(at: sidecarURL(for: transcriptURL)),
              bareMinutePrefix(of: stamp) == expectedMinute else {
            return nil
        }
        return stamp
    }

    private static func readSidecarStamp(at sidecar: URL) -> String? {
        guard let values = try? sidecar.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
              values.isRegularFile == true, values.isSymbolicLink != true,
              let data = try? Data(contentsOf: sidecar), data.count <= 262_144,
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let raw = obj["stamp"] as? String else { return nil }
        return matches(exactStampRegex, raw) && parseStampSecondsOfDay(raw) != nil ? raw : nil
    }

    private static func exactStampPrefix(of text: String) -> String? {
        // Штамп может идти целиком («2026-08-03_113025-1») или с темой («2026-08-03_113025-1_Тема»).
        let parts = text.split(separator: "_", maxSplits: 2, omittingEmptySubsequences: false)
        guard parts.count >= 2 else { return nil }
        let candidate = "\(parts[0])_\(parts[1])"
        return matches(exactStampRegex, candidate) ? candidate : nil
    }

    private static func minuteStampPrefix(of text: String) -> String? {
        let parts = text.split(separator: "_", maxSplits: 2, omittingEmptySubsequences: false)
        guard parts.count >= 2 else { return nil }
        let candidate = "\(parts[0])_\(parts[1])"
        return matches(minuteStampRegex, candidate) ? candidate : nil
    }

    private static func bareMinutePrefix(of text: String) -> String? {
        guard text.count >= 15 else { return nil }
        let prefix = String(text.prefix(15))
        return matches(bareMinuteRegex, prefix) ? prefix : nil
    }

    private static func matches(_ regex: NSRegularExpression?, _ text: String) -> Bool {
        guard let regex else { return false }
        let range = NSRange(location: 0, length: (text as NSString).length)
        return regex.firstMatch(in: text, range: range) != nil
    }
}

#endif
