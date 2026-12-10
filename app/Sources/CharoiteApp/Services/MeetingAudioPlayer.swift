import AVFoundation
import Foundation

#if os(macOS)

/// Контроллер встроенного аудиоплеера карточки встречи на `AVAudioPlayer` (№1210).
@MainActor
final class MeetingAudioPlayer: NSObject, ObservableObject, AVAudioPlayerDelegate {
    @Published private(set) var tracks: MeetingAudioTracks?
    @Published private(set) var activeTrack: MeetingAudioTrack?
    @Published private(set) var isPlaying = false
    @Published private(set) var currentTime: TimeInterval = 0
    @Published private(set) var duration: TimeInterval = 0
    @Published private(set) var activeCueLabel: String?
    @Published private(set) var activeCuePartIndex: Int?
    @Published private(set) var errorMessage: String?

    private var player: AVAudioPlayer?
    private var timer: Timer?
    private var loadedMeetingID: String?
    private var loadedTranscriptPath: String?
    private var loadedRoot: URL?
    private var loadedOwnerName: String?
    private var userSelectedTrack: MeetingAudioTrack?

    var hasAudio: Bool { tracks?.isEmpty == false }

    func load(meetingID: String, transcriptPath: String, root: URL) {
        if loadedMeetingID == meetingID,
           loadedTranscriptPath == transcriptPath,
           loadedRoot == root {
            return
        }
        let dir = MeetingAudioResolver.recordingsDir(root: root)
        let owner = MeetingAudioResolver.ownerName(root: root)
        let resolved = MeetingAudioResolver.resolveTracks(
            transcriptURL: URL(fileURLWithPath: transcriptPath),
            meetingID: meetingID,
            recordingsDir: dir)
        applyResolved(
            meetingID: meetingID,
            transcriptPath: transcriptPath,
            root: root,
            tracks: resolved,
            ownerName: owner)
    }

    func applyResolved(
        meetingID: String,
        transcriptPath: String,
        root: URL,
        tracks resolved: MeetingAudioTracks?,
        ownerName: String?
    ) {
        if loadedMeetingID == meetingID,
           loadedTranscriptPath == transcriptPath,
           loadedRoot == root,
           tracks == resolved {
            loadedOwnerName = ownerName
            return
        }
        stop()
        loadedMeetingID = meetingID
        loadedTranscriptPath = transcriptPath
        loadedRoot = root
        loadedOwnerName = ownerName
        tracks = resolved
        activeTrack = resolved?.availableTracks.first
        userSelectedTrack = nil
        currentTime = 0
        duration = 0
        activeCueLabel = nil
        activeCuePartIndex = nil
        errorMessage = nil
    }

    func playCue(_ cue: TranscriptCue, partIndex: Int? = nil, ownerName: String? = nil) {
        guard let tracks,
              let preferred = MeetingAudioResolver.preferredTrack(
                  forSpeaker: cue.speaker,
                  ownerName: ownerName ?? loadedOwnerName,
                  available: tracks,
                  userSelectedTrack: userSelectedTrack) else { return }
        activeCueLabel = "\(cue.speaker) [\(cue.timeLabel)]"
        activeCuePartIndex = partIndex
        guard prepareTrack(preferred) else { return }
        let target = MeetingAudioResolver.offsetSeconds(
            cueSeconds: cue.secondsOfDay,
            recordingStartSeconds: tracks.startSecondsOfDay,
            duration: duration)
        player?.currentTime = target
        currentTime = target
        startPlayback()
    }

    func togglePlayPause() {
        if isPlaying {
            player?.pause()
            isPlaying = false
            stopTimer()
            return
        }
        if player == nil {
            guard let track = activeTrack ?? tracks?.availableTracks.first,
                  prepareTrack(track) else { return }
        }
        startPlayback()
    }

    func seek(by delta: TimeInterval) {
        if player == nil, let track = activeTrack ?? tracks?.availableTracks.first {
            guard prepareTrack(track) else { return }
        }
        guard let player else { return }
        let base = player.isPlaying ? player.currentTime : currentTime
        let next = min(max(0, base + delta), max(0, duration))
        player.currentTime = next
        currentTime = next
    }

    func seek(to time: TimeInterval) {
        if player == nil, let track = activeTrack ?? tracks?.availableTracks.first {
            _ = prepareTrack(track)
        }
        guard let player else { return }
        let next = min(max(0, time), max(0, duration))
        player.currentTime = next
        currentTime = next
    }

    func switchTrack(to track: MeetingAudioTrack) {
        guard activeTrack != track, tracks?.url(for: track) != nil else { return }
        let wasPlaying = isPlaying
        let savedTime = wasPlaying ? (player?.currentTime ?? currentTime) : currentTime
        guard prepareTrack(track) else { return }
        userSelectedTrack = track
        let clamped = min(max(0, savedTime), max(0, duration))
        player?.currentTime = clamped
        currentTime = clamped
        if wasPlaying {
            startPlayback()
        }
    }

    func stop() {
        stopTimer()
        player?.stop()
        player?.delegate = nil
        player = nil
        isPlaying = false
        currentTime = 0
        activeCueLabel = nil
        activeCuePartIndex = nil
        errorMessage = nil
    }

    /// Синхронный сброс состояния и дорожек при смене встречи, чтобы панель
    /// и кнопки реплик новой встречи не воспроизводили аудио предыдущей.
    func reset() {
        stop()
        loadedMeetingID = nil
        loadedTranscriptPath = nil
        loadedRoot = nil
        loadedOwnerName = nil
        tracks = nil
        activeTrack = nil
        userSelectedTrack = nil
        duration = 0
    }

    private func prepareTrack(_ track: MeetingAudioTrack) -> Bool {
        guard let url = tracks?.url(for: track) else { return false }
        stopTimer()
        player?.stop()
        player?.delegate = nil
        player = nil
        isPlaying = false
        do {
            let next = try AVAudioPlayer(contentsOf: url)
            next.delegate = self
            next.prepareToPlay()
            player = next
            activeTrack = track
            duration = next.duration
            errorMessage = nil
            return true
        } catch {
            duration = 0
            currentTime = 0
            activeCueLabel = nil
            activeCuePartIndex = nil
            errorMessage = L.t(
                "Не удалось открыть аудиозапись: \(error.localizedDescription)",
                "Could not open recording: \(error.localizedDescription)",
                "无法打开录音：\(error.localizedDescription)")
            return false
        }
    }

    private func startPlayback() {
        guard let player else { return }
        if player.play() {
            isPlaying = true
            startTimer()
        } else {
            isPlaying = false
            errorMessage = L.t(
                "Не удалось начать воспроизведение записи.",
                "Could not start audio playback.",
                "无法开始播放录音。")
        }
    }

    private func startTimer() {
        stopTimer()
        timer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] t in
            guard self != nil else {
                t.invalidate()
                return
            }
            Task { @MainActor [weak self] in
                guard let self, let player = self.player else { return }
                self.currentTime = player.currentTime
                if !player.isPlaying && self.isPlaying {
                    self.isPlaying = false
                    self.stopTimer()
                }
            }
        }
    }

    private func stopTimer() {
        timer?.invalidate()
        timer = nil
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        let finishedID = ObjectIdentifier(player)
        Task { @MainActor [weak self] in
            guard let self,
                  let current = self.player,
                  ObjectIdentifier(current) == finishedID else { return }
            self.isPlaying = false
            self.stopTimer()
            if flag {
                self.currentTime = self.duration
            }
        }
    }
}

#endif
