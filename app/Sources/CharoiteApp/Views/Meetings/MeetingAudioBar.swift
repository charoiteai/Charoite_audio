import SwiftUI

#if os(macOS)

/// Компактная панель воспроизведения локальной аудиозаписи в карточке встречи (№1210).
/// Показывается только когда WAV-дорожки встречи ещё лежат в `recordings/`.
struct MeetingAudioBar: View {
    @ObservedObject var player: MeetingAudioPlayer

    var body: some View {
        if let tracks = player.tracks, !tracks.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Button {
                        player.seek(by: -10)
                    } label: {
                        Image(systemName: "gobackward.10")
                    }
                    .buttonStyle(.plain)
                    .disabled(player.duration <= 0)
                    .help(L.t("Назад на 10 секунд", "Back 10 seconds", "后退 10 秒"))
                    .accessibilityLabel(L.t("Назад на 10 секунд", "Back 10 seconds", "后退 10 秒"))

                    Button {
                        player.togglePlayPause()
                    } label: {
                        Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                            .frame(width: 14)
                    }
                    .charoite(.regular, .s)
                    .help(player.isPlaying
                          ? L.t("Пауза", "Pause", "暂停")
                          : L.t("Слушать запись", "Play recording", "播放录音"))
                    .accessibilityLabel(player.isPlaying
                                        ? L.t("Пауза", "Pause", "暂停")
                                        : L.t("Слушать запись", "Play recording", "播放录音"))

                    Button {
                        player.seek(by: 10)
                    } label: {
                        Image(systemName: "goforward.10")
                    }
                    .buttonStyle(.plain)
                    .disabled(player.duration <= 0)
                    .help(L.t("Вперёд на 10 секунд", "Forward 10 seconds", "前进 10 秒"))
                    .accessibilityLabel(L.t("Вперёд на 10 секунд", "Forward 10 seconds", "前进 10 秒"))

                    if player.duration > 0 {
                        Slider(
                            value: Binding(
                                get: { player.currentTime },
                                set: { player.seek(to: $0) }),
                            in: 0...max(player.duration, 0.1)
                        )
                        .controlSize(.small)
                        .accessibilityLabel(L.t("Позиция воспроизведения", "Playback position", "播放进度"))

                        Text("\(MeetingAudioResolver.formatTime(player.currentTime)) / \(MeetingAudioResolver.formatTime(player.duration))")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                    } else {
                        Text(L.t("Запись доступна — нажмите Play или реплику в стенограмме",
                                 "Recording available — press Play or click a transcript line",
                                 "录音可用——点按播放或在逐字稿中点击发言"))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                        Spacer(minLength: 4)
                    }

                    if tracks.availableTracks.count > 1, let active = player.activeTrack {
                        Picker("", selection: Binding(
                            get: { active },
                            set: { player.switchTrack(to: $0) })) {
                            ForEach(tracks.availableTracks) { track in
                                Text(track.title).tag(track)
                            }
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .fixedSize()
                        .accessibilityLabel(L.t("Дорожка записи", "Audio track", "音轨"))
                    }

                    if player.isPlaying || player.currentTime > 0 {
                        Button {
                            player.stop()
                        } label: {
                            Image(systemName: "stop.fill")
                                .font(.caption2)
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(.secondary)
                        .help(L.t("Остановить", "Stop", "停止"))
                        .accessibilityLabel(L.t("Остановить", "Stop", "停止"))
                    }
                }

                if let cue = player.activeCueLabel {
                    Text(cue)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                if let error = player.errorMessage, !error.isEmpty {
                    Text(error)
                        .font(.caption2)
                        .foregroundStyle(Theme.danger)
                        .lineLimit(2)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
        }
    }
}

#endif
