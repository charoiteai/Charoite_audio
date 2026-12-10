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
/// `src/meeting_stamp.py` (`<stamp>_blackhole.wav`, `<stamp>_mic.wav`,
/// приоритет посекундного штампа из `.live.json`, отказ на неоднозначной минуте).
enum MeetingAudioResolver {
    private static let blockHeaderRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\*\*(.+?)\*\*\s*\[(\d{1,2}:\d{2}(?::\d{2})?)(?:\s*[–—-]\s*\d{1,2}:\d{2}(?::\d{2})?)?\]\s*:\s*$"#
    )
    private static let exactStampRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\d{4}-\d{2}-\d{2}_\d{6}$"#
    )
    private static let minuteStampRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"^\d{4}-\d{2}-\d{2}_\d{4}$"#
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
        if chars.count >= 17, let sec = Int(String(chars[15..<17])), (0...59).contains(sec) {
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
        let fm = FileManager.default
        guard fm.fileExists(atPath: recordingsDir.path) else { return nil }
        let stem = transcriptURL.deletingPathExtension().lastPathComponent
        let exact = exactStampFromSidecar(transcriptURL: transcriptURL)
            ?? (matches(exactStampRegex, meetingID) ? meetingID : nil)
            ?? (matches(exactStampRegex, stem) ? stem : nil)

        if let exact {
            return buildTracks(stamp: exact, recordingsDir: recordingsDir)
        }

        let minutePrefix = minutePrefixOf(meetingID) ?? minutePrefixOf(stem)
        guard let minutePrefix else { return nil }

        if let direct = buildTracks(stamp: minutePrefix, recordingsDir: recordingsDir) {
            return direct
        }

        guard let items = try? fm.contentsOfDirectory(atPath: recordingsDir.path) else { return nil }
        var candidates: Set<String> = []
        for name in items {
            guard name.hasPrefix(minutePrefix),
                  name.hasSuffix("_blackhole.wav") || name.hasSuffix("_mic.wav") else { continue }
            let base = name.hasSuffix("_blackhole.wav")
                ? String(name.dropLast("_blackhole.wav".count))
                : String(name.dropLast("_mic.wav".count))
            if matches(exactStampRegex, base) {
                candidates.insert(base)
            }
        }
        guard candidates.count == 1, let only = candidates.first else { return nil }
        let siblingTranscript = transcriptURL.deletingLastPathComponent()
            .appendingPathComponent("\(only).md")
        if siblingTranscript.standardizedFileURL != transcriptURL.standardizedFileURL,
           fm.fileExists(atPath: siblingTranscript.path) {
            return nil
        }
        return buildTracks(stamp: only, recordingsDir: recordingsDir)
    }

    static func preferredTrack(
        forSpeaker speaker: String,
        ownerName: String?,
        available: MeetingAudioTracks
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

    private static func exactStampFromSidecar(transcriptURL: URL) -> String? {
        let sidecar = transcriptURL.deletingPathExtension().appendingPathExtension("live.json")
        guard let values = try? sidecar.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
              values.isRegularFile == true, values.isSymbolicLink != true,
              let data = try? Data(contentsOf: sidecar), data.count <= 262_144,
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let raw = obj["stamp"] as? String else { return nil }
        return matches(exactStampRegex, raw) ? raw : nil
    }

    private static func minutePrefixOf(_ text: String) -> String? {
        guard text.count >= 15 else { return nil }
        let prefix = String(text.prefix(15))
        return matches(minuteStampRegex, prefix) ? prefix : nil
    }

    private static func matches(_ regex: NSRegularExpression?, _ text: String) -> Bool {
        guard let regex else { return false }
        let range = NSRange(location: 0, length: (text as NSString).length)
        return regex.firstMatch(in: text, range: range) != nil
    }
}

#endif
