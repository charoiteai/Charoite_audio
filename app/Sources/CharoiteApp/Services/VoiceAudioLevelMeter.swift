import Foundation

#if os(macOS)

/// High-frequency audio level holder read directly by `VoiceOrbView`'s `Canvas`.
///
/// Intentionally NOT `@Published`: updating 30 times per second must never
/// trigger SwiftUI body invalidation on `WorkspaceView`, `TodayWorkspaceView`,
/// or `LocalChatView`. `VoiceOrbView` samples `displayLevel(at:)` inside a
/// `TimelineView` that pauses automatically when voice mode is idle.
@MainActor
final class VoiceAudioLevelMeter {
    private(set) var inputLevel: Double = 0.0
    private(set) var outputLevel: Double = 0.0
    private(set) var isSpeakingOutput: Bool = false
    private(set) var hasLiveOutputLevel: Bool = false

    private var smoothedLevel: Double = 0.0
    private var lastLiveOutputAt: TimeInterval = 0.0
    private var lastSampleTime: TimeInterval?

    func updateInputLevel(_ raw: Double) {
        let clamped = raw.isFinite ? max(0.0, min(1.0, raw)) : 0.0
        inputLevel = clamped
    }

    func setSpeakingOutput(_ speaking: Bool) {
        isSpeakingOutput = speaking
        if !speaking {
            outputLevel = 0.0
            hasLiveOutputLevel = false
        }
    }

    func updateOutputLevel(_ raw: Double, now: TimeInterval = ProcessInfo.processInfo.systemUptime) {
        let clamped = raw.isFinite ? max(0.0, min(1.0, raw)) : 0.0
        outputLevel = clamped
        hasLiveOutputLevel = true
        lastLiveOutputAt = now
    }

    func reset() {
        inputLevel = 0.0
        outputLevel = 0.0
        isSpeakingOutput = false
        hasLiveOutputLevel = false
        smoothedLevel = 0.0
        lastLiveOutputAt = 0.0
        lastSampleTime = nil
    }

    /// Returns a smooth visual energy value in `0...1` for the orb at `time`.
    /// When `macos_say` is speaking (no raw PCM callbacks), generates an organic
    /// syllable-cadence envelope strictly while `isSpeakingOutput == true`.
    func displayLevel(
        phase: VoiceModeService.Phase,
        speechDetected: Bool,
        at time: TimeInterval,
        now: TimeInterval = ProcessInfo.processInfo.systemUptime
    ) -> Double {
        let target: Double
        switch phase {
        case .recording:
            // Boost quiet microphone RMS perceptually (square-root curve) so normal speech animates clearly.
            let boosted = min(1.0, sqrt(max(0.0, inputLevel)) * 1.45)
            target = speechDetected ? max(0.18, boosted) : boosted * 0.65
        case .processing:
            if isSpeakingOutput {
                let liveFresh = hasLiveOutputLevel && (now - lastLiveOutputAt) < 0.35
                if liveFresh {
                    target = max(0.16, min(1.0, sqrt(max(0.0, outputLevel)) * 1.6))
                } else {
                    target = Self.syntheticSpeechEnvelope(at: time)
                }
            } else {
                // Calm rhythmic pulse while thinking / searching graph.
                target = 0.16 + 0.08 * (0.5 + 0.5 * sin(time * 3.1))
            }
        case .startingProcess, .requestingPermission:
            target = 0.12 + 0.06 * (0.5 + 0.5 * sin(time * 2.4))
        case .ready:
            target = 0.06 + 0.03 * (0.5 + 0.5 * sin(time * 1.4))
        case .idle, .pausedForMeeting, .error:
            target = 0.0
        }

        if let prev = lastSampleTime, abs(time - prev) < 0.015 {
            return max(0.0, min(1.0, smoothedLevel))
        }
        lastSampleTime = time

        // Fast attack, smooth decay for responsive Jarvis-like motion.
        let alpha = target > smoothedLevel ? 0.42 : 0.18
        smoothedLevel += (target - smoothedLevel) * alpha
        if smoothedLevel < 0.002 && target == 0.0 {
            smoothedLevel = 0.0
        }
        return max(0.0, min(1.0, smoothedLevel))
    }

    /// Organic multi-harmonic cadence used when `macos_say` speaks without PCM metering.
    static func syntheticSpeechEnvelope(at time: TimeInterval) -> Double {
        let syllable = 0.5 + 0.5 * sin(time * 11.3 + sin(time * 2.7))
        let phrase = 0.5 + 0.5 * sin(time * 3.8 + 0.9)
        let pauseGate = phrase > 0.14 ? 1.0 : 0.25
        let accent = 0.5 + 0.5 * sin(time * 6.9)
        let energy = (0.24 + 0.48 * syllable * accent) * pauseGate
        return max(0.10, min(0.92, energy))
    }
}

#endif
