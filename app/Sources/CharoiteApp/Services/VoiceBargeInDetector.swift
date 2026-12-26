#if os(macOS)
import Foundation

/// Deterministic voice barge-in detector over 16 kHz AEC-processed microphone frames.
///
/// Requires sustained energy above a stricter threshold than regular listening so
/// residual speaker bleed or brief impulses do not falsely cut off assistant speech.
struct VoiceBargeInDetector: Equatable {
    enum Event: Equatable {
        case none
        case duck(rms: Double, durationSeconds: Double)
        case backchannelEnded(durationSeconds: Double)
        case interrupt(rms: Double, durationSeconds: Double)
    }

    struct Config: Equatable {
        var sampleRate: Double = VoicePCMBuffer.targetSampleRate
        var initialNoiseFloor: Double = 0.008
        var maxNoiseFloor: Double = 0.040
        var minOnsetThreshold: Double = 0.032
        var minHoldThreshold: Double = 0.022
        var onsetMultiplier: Double = 2.8
        var holdMultiplier: Double = 2.0
        var ignoreInitialDuration: Double = 0.22
        var duckDuration: Double = 0.10
        var interruptDuration: Double = 0.36
        var gapTolerance: Double = 0.12
    }

    let config: Config
    private(set) var noiseFloor: Double
    private(set) var totalSamples: Int = 0
    private(set) var ducked: Bool = false
    private(set) var interrupted: Bool = false

    private var activeSpeechSamples: Int = 0
    private var gapSamples: Int = 0
    private var peakRMS: Double = 0.0

    init(config: Config = Config()) {
        self.config = config
        self.noiseFloor = max(0.002, min(config.maxNoiseFloor, config.initialNoiseFloor))
    }

    var onsetThreshold: Double {
        max(config.minOnsetThreshold, noiseFloor * config.onsetMultiplier)
    }

    var holdThreshold: Double {
        max(config.minHoldThreshold, noiseFloor * config.holdMultiplier)
    }

    mutating func ingest(rms rawRMS: Double, sampleCount: Int) -> Event {
        guard !interrupted, sampleCount > 0 else { return .none }
        totalSamples += sampleCount
        let rms = rawRMS.isFinite ? max(0.0, min(1.0, rawRMS)) : 0.0

        let ignoreSamples = Int(config.ignoreInitialDuration * config.sampleRate)
        if totalSamples <= ignoreSamples {
            adaptFloor(rms: rms)
            return .none
        }

        let threshold = activeSpeechSamples > 0 ? holdThreshold : onsetThreshold
        if rms >= threshold {
            activeSpeechSamples += sampleCount
            gapSamples = 0
            peakRMS = max(peakRMS, rms)
            let duration = Double(activeSpeechSamples) / config.sampleRate
            if activeSpeechSamples >= max(1, Int(config.interruptDuration * config.sampleRate)) {
                interrupted = true
                return .interrupt(rms: peakRMS, durationSeconds: duration)
            }
            if !ducked && activeSpeechSamples >= max(1, Int(config.duckDuration * config.sampleRate)) {
                ducked = true
                return .duck(rms: peakRMS, durationSeconds: duration)
            }
            return .none
        }

        if activeSpeechSamples > 0 {
            gapSamples += sampleCount
            let gapLimit = max(0, Int(config.gapTolerance * config.sampleRate))
            if gapSamples <= gapLimit {
                return .none
            }
            let duration = Double(activeSpeechSamples) / config.sampleRate
            let wasDucked = ducked
            activeSpeechSamples = 0
            gapSamples = 0
            peakRMS = 0.0
            ducked = false
            return wasDucked ? .backchannelEnded(durationSeconds: duration) : .none
        }

        adaptFloor(rms: rms)
        return .none
    }

    /// Consumes complete 10 ms 16 kHz Int16 frames from `storage` and drops consumed bytes
    /// immediately so barge-in monitoring stays O(1) in memory and never hits the 30 s cap.
    mutating func ingestInt16Stream(
        storage: inout Data,
        sampleCount: inout Int,
        cursor: inout Int
    ) -> Event {
        let frameLength = Int(config.sampleRate / 100)
        guard frameLength > 0 else { return .none }
        var latest = Event.none
        let event = storage.withUnsafeBytes { (bytes: UnsafeRawBufferPointer) -> Event in
            while cursor + frameLength <= sampleCount {
                var energy = 0.0
                let end = cursor + frameLength
                for index in cursor..<end {
                    let sample = bytes.loadUnaligned(fromByteOffset: index * 2, as: Int16.self)
                    let value = Double(Int16(littleEndian: sample)) / 32768.0
                    energy += value * value
                }
                cursor = end
                let step = ingest(rms: sqrt(energy / Double(frameLength)), sampleCount: frameLength)
                switch step {
                case .none: break
                case .duck, .backchannelEnded: latest = step
                case .interrupt: return step
                }
            }
            return latest
        }
        if cursor > 0 {
            let consumedBytes = cursor * MemoryLayout<Int16>.size
            if consumedBytes >= storage.count {
                storage.removeAll(keepingCapacity: true)
            } else {
                storage.removeFirst(consumedBytes)
            }
            sampleCount = max(0, sampleCount - cursor)
            cursor = 0
        }
        return event
    }

    private mutating func adaptFloor(rms: Double) {
        if rms < noiseFloor {
            noiseFloor += (rms - noiseFloor) * 0.15
        } else {
            noiseFloor += (rms - noiseFloor) * 0.01
        }
        noiseFloor = max(0.002, min(config.maxNoiseFloor, noiseFloor))
    }
}
#endif
