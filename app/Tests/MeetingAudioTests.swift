import XCTest
@testable import CharoiteApp

#if os(macOS)
@MainActor
final class MeetingAudioTests: XCTestCase {
    private func writeSilentWav(to url: URL, seconds: Double, sampleRate: UInt32 = 16_000) throws {
        let numSamples = UInt32(Double(sampleRate) * seconds)
        let dataSize = numSamples * 2
        var data = Data()
        func appendU32(_ v: UInt32) {
            var le = v.littleEndian
            data.append(Data(bytes: &le, count: 4))
        }
        func appendU16(_ v: UInt16) {
            var le = v.littleEndian
            data.append(Data(bytes: &le, count: 2))
        }
        data.append(contentsOf: "RIFF".utf8)
        appendU32(36 + dataSize)
        data.append(contentsOf: "WAVE".utf8)
        data.append(contentsOf: "fmt ".utf8)
        appendU32(16)
        appendU16(1) // PCM
        appendU16(1) // mono
        appendU32(sampleRate)
        appendU32(sampleRate * 2)
        appendU16(2)
        appendU16(16)
        data.append(contentsOf: "data".utf8)
        appendU32(dataSize)
        data.append(Data(count: Int(dataSize)))
        try data.write(to: url, options: .atomic)
    }

    func testParseUtteranceCueSupportsCanonicalAndRejectsNoise() {
        let simple = MeetingAudioResolver.parseUtteranceCue(from: "**Собеседник 1** [11:30]:")
        XCTAssertEqual(simple, TranscriptCue(speaker: "Собеседник 1", timeLabel: "11:30", secondsOfDay: 11 * 3600 + 30 * 60))

        let range = MeetingAudioResolver.parseUtteranceCue(from: "**Участник А** [09:05–09:08]:")
        XCTAssertEqual(range, TranscriptCue(speaker: "Участник А", timeLabel: "09:05", secondsOfDay: 9 * 3600 + 5 * 60))

        let withSeconds = MeetingAudioResolver.parseUtteranceCue(from: "**Вы** [23:59:45]:")
        XCTAssertEqual(withSeconds, TranscriptCue(speaker: "Вы", timeLabel: "23:59:45", secondsOfDay: 23 * 3600 + 59 * 60 + 45))

        XCTAssertNil(MeetingAudioResolver.parseUtteranceCue(from: "**Собеседник 1** [25:99]:"))
        XCTAssertNil(MeetingAudioResolver.parseUtteranceCue(from: "> [11:30] заметка модели"))
        XCTAssertNil(MeetingAudioResolver.parseUtteranceCue(from: "Обычный текст реплики [11:30]."))

        // cuesByPartIndex обязан останавливаться на хвосте «## Ко-мышление»
        let parts: [MeetingCardFilePart] = [
            .markdown("# Встреча 2026-12-09_1130"),
            .markdown("**Собеседник 1** [11:30]:"),
            .markdown("Текст реплики."),
            .markdown("---"),
            .markdown("## Ко-мышление (📌 КТ · 💎 факты · 💭 мысли)"),
            .markdown("**Собеседник 1** [11:35]:"),
        ]
        let cues = MeetingAudioResolver.cuesByPartIndex(for: parts)
        XCTAssertEqual(Array(cues.keys), [1])
        XCTAssertEqual(cues[1]?.timeLabel, "11:30")
    }

    func testOffsetSecondsHandlesFirstMinuteMidnightAndDurationClamp() {
        // Первая минута: запись стартовала в 14:30:25, реплика [14:30] → 0 с
        let start = MeetingAudioResolver.parseStampSecondsOfDay("2026-12-09_143025")
        XCTAssertEqual(start, 14 * 3600 + 30 * 60 + 25)
        XCTAssertEqual(
            MeetingAudioResolver.offsetSeconds(cueSeconds: 14 * 3600 + 30 * 60, recordingStartSeconds: start, duration: 300),
            0)

        // Обычное смещение: 14:32:00 - 14:30:25 = 95 с
        XCTAssertEqual(
            MeetingAudioResolver.offsetSeconds(cueSeconds: 14 * 3600 + 32 * 60, recordingStartSeconds: start, duration: 300),
            95)

        // Переход через полночь: старт 23:55:00, реплика 00:05:00 → 600 с
        let nightStart = MeetingAudioResolver.parseStampSecondsOfDay("2026-12-09_235500")
        XCTAssertEqual(
            MeetingAudioResolver.offsetSeconds(cueSeconds: 5 * 60, recordingStartSeconds: nightStart, duration: 1200),
            600)

        // Клампинг к концу файла
        XCTAssertEqual(
            MeetingAudioResolver.offsetSeconds(cueSeconds: 15 * 3600, recordingStartSeconds: start, duration: 120),
            119.5)

        // Минутный штамп с суффиксом коллизии (-1) не должен парсить "-1" как секунды
        XCTAssertEqual(
            MeetingAudioResolver.parseStampSecondsOfDay("2026-12-09_1430-1"),
            14 * 3600 + 30 * 60)
        XCTAssertEqual(
            MeetingAudioResolver.parseStampSecondsOfDay("2026-12-09_143025-1"),
            14 * 3600 + 30 * 60 + 25)
    }

    func testResolveTracksUsesSidecarRejectsSymlinksAndAmbiguousMinute() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-audio-\(UUID().uuidString)", isDirectory: true)
        let tdir = root.appendingPathComponent("transcripts", isDirectory: true)
        let rdir = root.appendingPathComponent("recordings", isDirectory: true)
        let cfgDir = root.appendingPathComponent("config", isDirectory: true)
        try FileManager.default.createDirectory(at: tdir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: rdir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: cfgDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        try "log:\n  recordings_dir: recordings\n".write(
            to: cfgDir.appendingPathComponent("config.yaml"),
            atomically: true,
            encoding: .utf8)
        XCTAssertEqual(MeetingAudioResolver.recordingsDir(root: root).standardizedFileURL, rdir.standardizedFileURL)

        let tr = tdir.appendingPathComponent("2026-12-09_1430_Созвон.md")
        try "**Собеседник 1** [14:30]:\nПривет.\n".write(to: tr, atomically: true, encoding: .utf8)
        let sidecar = tdir.appendingPathComponent("2026-12-09_1430_Созвон.md.live.json")
        try #"{"stamp":"2026-12-09_143025"}"#.write(to: sidecar, atomically: true, encoding: .utf8)

        let bh = rdir.appendingPathComponent("2026-12-09_143025_blackhole.wav")
        let mic = rdir.appendingPathComponent("2026-12-09_143025_mic.wav")
        try writeSilentWav(to: bh, seconds: 2.0)
        try writeSilentWav(to: mic, seconds: 2.0)
        // Даже при наличии второй записи в ту же минуту сайдкар .md.live.json точно выбирает нашу.
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143050_blackhole.wav"), seconds: 1.0)

        let resolved = MeetingAudioResolver.resolveTracks(
            transcriptURL: tr,
            meetingID: "2026-12-09_1430",
            recordingsDir: rdir)
        XCTAssertEqual(resolved?.stamp, "2026-12-09_143025")
        XCTAssertEqual(resolved?.availableTracks, [.blackhole, .mic])

        // Предпочтительная дорожка: владелец/«Вы» → mic, собеседник → blackhole
        if let resolved {
            XCTAssertEqual(
                MeetingAudioResolver.preferredTrack(forSpeaker: "Владелец", ownerName: "Владелец", available: resolved),
                .mic)
            XCTAssertEqual(
                MeetingAudioResolver.preferredTrack(forSpeaker: "Вы", ownerName: "Владелец", available: resolved),
                .mic)
            XCTAssertEqual(
                MeetingAudioResolver.preferredTrack(forSpeaker: "Собеседник 1", ownerName: "Владелец", available: resolved),
                .blackhole)
        }

        // Симлинк на внешний файл обязан отклоняться
        let outside = root.appendingPathComponent("outside.wav")
        try writeSilentWav(to: outside, seconds: 1.0)
        try FileManager.default.removeItem(at: mic)
        try FileManager.default.createSymbolicLink(at: mic, withDestinationURL: outside)
        let noSymlink = MeetingAudioResolver.resolveTracks(
            transcriptURL: tr,
            meetingID: "2026-12-09_1430",
            recordingsDir: rdir)
        XCTAssertNil(noSymlink?.mic)
        XCTAssertNotNil(noSymlink?.blackhole)

        // Симлинк на каталог recordingsDir обязан отклоняться целиком
        let symDir = root.appendingPathComponent("recordings_link")
        try FileManager.default.createSymbolicLink(at: symDir, withDestinationURL: rdir)
        XCTAssertNil(MeetingAudioResolver.resolveTracks(
            transcriptURL: tr,
            meetingID: "2026-12-09_1430",
            recordingsDir: symDir))

        // Без сайдкара, если в ту же минуту есть две записи — отказ (неоднозначность)
        try FileManager.default.removeItem(at: sidecar)
        XCTAssertNil(MeetingAudioResolver.resolveTracks(
            transcriptURL: tr,
            meetingID: "2026-12-09_1430",
            recordingsDir: rdir))

        // Единственный кандидат в ту же минуту, но у него есть озаглавленная соседка — отказ (Critical #1)
        try FileManager.default.removeItem(at: rdir.appendingPathComponent("2026-12-09_143050_blackhole.wav"))
        let titledSibling = tdir.appendingPathComponent("2026-12-09_143025_Чужая.md")
        try "соседка".write(to: titledSibling, atomically: true, encoding: .utf8)
        XCTAssertNil(MeetingAudioResolver.resolveTracks(
            transcriptURL: tr,
            meetingID: "2026-12-09_1430",
            recordingsDir: rdir))

        // Соседка удалена, но остался её сайдкар .md.live.json со stamp кандидата — тоже отказ
        try FileManager.default.removeItem(at: titledSibling)
        let siblingSidecar = tdir.appendingPathComponent("2026-12-09_143025_Чужая.md.live.json")
        try #"{"stamp":"2026-12-09_143025"}"#.write(to: siblingSidecar, atomically: true, encoding: .utf8)
        XCTAssertNil(MeetingAudioResolver.resolveTracks(
            transcriptURL: tr,
            meetingID: "2026-12-09_1430",
            recordingsDir: rdir))

        // Штамп с суффиксом коллизии (-1) поддерживается
        let suffixedTr = tdir.appendingPathComponent("2026-12-09_160025-1.md")
        try "**Собеседник 1** [16:00]:\nРаз.\n".write(to: suffixedTr, atomically: true, encoding: .utf8)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_160025-1_blackhole.wav"), seconds: 1.0)
        let suffixed = MeetingAudioResolver.resolveTracks(
            transcriptURL: suffixedTr,
            meetingID: "2026-12-09_160025-1",
            recordingsDir: rdir)
        XCTAssertEqual(suffixed?.stamp, "2026-12-09_160025-1")
    }

    func testPlayerSeeksSwitchesTracksAndStopsOnMeetingSwitch() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-player-\(UUID().uuidString)", isDirectory: true)
        let tdir = root.appendingPathComponent("transcripts", isDirectory: true)
        let rdir = root.appendingPathComponent("recordings", isDirectory: true)
        try FileManager.default.createDirectory(at: tdir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: rdir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let tr = tdir.appendingPathComponent("2026-12-09_143000.md")
        try "**Собеседник 1** [14:30:01]:\nРаз.\n".write(to: tr, atomically: true, encoding: .utf8)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143000_blackhole.wav"), seconds: 5.0)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143000_mic.wav"), seconds: 5.0)

        let player = MeetingAudioPlayer()
        defer { player.stop() }
        player.load(meetingID: "2026-12-09_143000", transcriptPath: tr.path, root: root)
        XCTAssertTrue(player.hasAudio)
        XCTAssertEqual(player.activeTrack, .blackhole)

        player.seek(to: 2.0)
        XCTAssertEqual(player.duration, 5.0, accuracy: 0.2)
        XCTAssertEqual(player.currentTime, 2.0, accuracy: 0.2)

        player.seek(by: 10.0)
        XCTAssertEqual(player.currentTime, 5.0, accuracy: 0.2)

        player.seek(by: -10.0)
        XCTAssertEqual(player.currentTime, 0.0, accuracy: 0.2)

        player.seek(to: 1.5)
        player.switchTrack(to: .mic)
        XCTAssertEqual(player.activeTrack, .mic)
        XCTAssertEqual(player.currentTime, 1.5, accuracy: 0.2)

        // Ошибка открытия удалённого WAV обязана сбросить duration и currentTime в 0
        try FileManager.default.removeItem(at: rdir.appendingPathComponent("2026-12-09_143000_blackhole.wav"))
        player.switchTrack(to: .blackhole)
        XCTAssertEqual(player.duration, 0)
        XCTAssertEqual(player.currentTime, 0)
        XCTAssertNotNil(player.errorMessage)

        // Смена встречи останавливает плеер и очищает дорожки, если у новой встречи нет WAV
        let tr2 = tdir.appendingPathComponent("2026-12-09_150000.md")
        try "**Вы** [15:00]:\nПусто.\n".write(to: tr2, atomically: true, encoding: .utf8)
        player.load(meetingID: "2026-12-09_150000", transcriptPath: tr2.path, root: root)
        XCTAssertFalse(player.hasAudio)
        XCTAssertFalse(player.isPlaying)
        XCTAssertEqual(player.currentTime, 0)
    }

    func testStaleSidecarIgnoredAndSecondsNameAuthoritative() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-sidecar-stale-\(UUID().uuidString)", isDirectory: true)
        let tdir = root.appendingPathComponent("transcripts", isDirectory: true)
        let rdir = root.appendingPathComponent("recordings", isDirectory: true)
        try FileManager.default.createDirectory(at: tdir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: rdir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        // 1. Устаревший сайдкар чужой минуты не должен подставлять чужой WAV
        let trMinute = tdir.appendingPathComponent("2026-12-09_1430_Тема.md")
        try "**Собеседник 1** [14:30]:\nРаз.\n".write(to: trMinute, atomically: true, encoding: .utf8)
        let staleSidecar = tdir.appendingPathComponent("2026-12-09_1430_Тема.md.live.json")
        try #"{"stamp":"2026-12-09_150025"}"#.write(to: staleSidecar, atomically: true, encoding: .utf8)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_150025_blackhole.wav"), seconds: 1.0)

        XCTAssertNil(MeetingAudioResolver.resolveTracks(
            transcriptURL: trMinute,
            meetingID: "2026-12-09_1430",
            recordingsDir: rdir))

        // 2. Посекундное имя стенограммы авторитетно и не переопределяется сайдкаром
        let trExact = tdir.appendingPathComponent("2026-12-09_143025_Встреча.md")
        try "**Собеседник 1** [14:30:25]:\nРаз.\n".write(to: trExact, atomically: true, encoding: .utf8)
        let exactSidecar = tdir.appendingPathComponent("2026-12-09_143025_Встреча.md.live.json")
        try #"{"stamp":"2026-12-09_143010"}"#.write(to: exactSidecar, atomically: true, encoding: .utf8)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143010_blackhole.wav"), seconds: 1.0)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143025_blackhole.wav"), seconds: 1.0)

        let resolved = MeetingAudioResolver.resolveTracks(
            transcriptURL: trExact,
            meetingID: "2026-12-09_143025",
            recordingsDir: rdir)
        XCTAssertEqual(resolved?.stamp, "2026-12-09_143025")
    }

    func testSeekByAfterStopResetAndManualTrackForNeutralSpeaker() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("charoite-player-edge-\(UUID().uuidString)", isDirectory: true)
        let tdir = root.appendingPathComponent("transcripts", isDirectory: true)
        let rdir = root.appendingPathComponent("recordings", isDirectory: true)
        try FileManager.default.createDirectory(at: tdir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: rdir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let tr = tdir.appendingPathComponent("2026-12-09_143000.md")
        try "**Собеседник 2** [14:30:01]:\nРаз.\n".write(to: tr, atomically: true, encoding: .utf8)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143000_blackhole.wav"), seconds: 5.0)
        try writeSilentWav(to: rdir.appendingPathComponent("2026-12-09_143000_mic.wav"), seconds: 5.0)

        let player = MeetingAudioPlayer()
        defer { player.stop() }
        player.load(meetingID: "2026-12-09_143000", transcriptPath: tr.path, root: root)

        // После stop() seek(by:) должен снова подготовить плеер и сдвинуть позицию
        player.seek(to: 1.5)
        player.stop()
        XCTAssertGreaterThan(player.duration, 0)
        XCTAssertEqual(player.currentTime, 0)
        player.seek(by: 2.0)
        XCTAssertEqual(player.currentTime, 2.0, accuracy: 0.2)

        // Ручной выбор Mic сохраняется при клике по нейтральному «Собеседник 2»
        player.switchTrack(to: .mic)
        XCTAssertEqual(player.activeTrack, .mic)
        let neutralCue = TranscriptCue(speaker: "Собеседник 2", timeLabel: "14:30:01", secondsOfDay: 14 * 3600 + 30 * 60 + 1)
        player.playCue(neutralCue, partIndex: 0, ownerName: "Иван")
        XCTAssertEqual(player.activeTrack, .mic)
        player.stop()

        // Явный владелец всегда переключает на Mic даже при ручном выборе Собеседника
        player.switchTrack(to: .blackhole)
        let ownerCue = TranscriptCue(speaker: "Иван", timeLabel: "14:30:02", secondsOfDay: 14 * 3600 + 30 * 60 + 2)
        player.playCue(ownerCue, partIndex: 1, ownerName: "Иван")
        XCTAssertEqual(player.activeTrack, .mic)

        // reset() синхронно очищает tracks/activeTrack/duration до асинхронной загрузки следующей встречи
        player.reset()
        XCTAssertFalse(player.hasAudio)
        XCTAssertNil(player.tracks)
        XCTAssertNil(player.activeTrack)
        XCTAssertEqual(player.duration, 0)
        XCTAssertEqual(player.currentTime, 0)
    }
}
#endif
