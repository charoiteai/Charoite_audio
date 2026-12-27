#if os(macOS)
import Foundation

/// Shared phrase-window state used by both `VoiceBargeInDetector` and
/// `VoiceSpeechEndpoint.PromotedCandidate`.
///
/// Separates:
/// - **Linked onset retention** (`>= minLinkedBurstDuration`, 30 ms): retains opening words
///   including 30–79 ms beginnings across pauses `<= phraseLinkGapDuration` (0.65 s).
/// - **Multi-burst confirmation** (`>= minSubstantiveBurstDuration`, 80 ms): requires `>= 3`
///   substantive bursts and `>= 0.60` s of voiced speech (never adding silence) within
///   `multiBurstWindowDuration` (2.50 s).
/// - **Unified sample-based window roll (`rollIfWindowExpired`)**: drops older bursts cleanly,
///   raises `minRetainedSample` so dropped bursts never leak back into pre-roll/promotion,
///   and carries forward the latest valid linked burst + any in-flight non-substantive speech
///   without losing or double-counting voiced samples.
struct VoicePhraseBurstWindow: Equatable {
    struct LinkedBurst: Equatable {
        var startSample: Int
        var endSample: Int
        var voicedSamples: Int
        var isSubstantive: Bool
    }

    enum RollResult: Equatable {
        case notExpired
        case rolled(onsetSample: Int, minRetainedSample: Int, keepCurrentBurst: Bool)
        case expiredCompletely(minRetainedSample: Int)
    }

    var completedSubstantiveBursts: Int = 0
    var completedVoicedSamples: Int = 0
    var currentBurstVoicedSamples: Int = 0
    var windowStartSample: Int?
    var latestLinkedBurst: LinkedBurst?
    var priorLinkedBurstEndSample: Int?
    var minRetainedSample: Int = 0

    mutating func reset(preservingFloor floor: Int = 0) {
        completedSubstantiveBursts = 0
        completedVoicedSamples = 0
        currentBurstVoicedSamples = 0
        windowStartSample = nil
        latestLinkedBurst = nil
        priorLinkedBurstEndSample = nil
        minRetainedSample = max(minRetainedSample, max(0, floor))
    }

    mutating func recordVoicedFrame(sampleCount: Int, burstStartSample: Int) {
        if windowStartSample == nil {
            windowStartSample = burstStartSample
        }
        currentBurstVoicedSamples += sampleCount
    }

    func meetsMultiBurstThreshold(
        nowSample: Int,
        minBurstSamples: Int,
        minBurstCount: Int,
        minTotalVoicedSamples: Int,
        windowLimitSamples: Int
    ) -> Bool {
        guard currentBurstVoicedSamples >= minBurstSamples else { return false }
        if let start = windowStartSample, nowSample - start > windowLimitSamples {
            return false
        }
        return (completedSubstantiveBursts + 1) >= minBurstCount
            && (completedVoicedSamples + currentBurstVoicedSamples) >= minTotalVoicedSamples
    }

    mutating func closeBurst(
        startSample: Int,
        endSample: Int,
        minLinkedSamples: Int,
        minSubstantiveSamples: Int
    ) {
        if currentBurstVoicedSamples >= minLinkedSamples {
            let substantive = currentBurstVoicedSamples >= minSubstantiveSamples
            if let prev = latestLinkedBurst {
                priorLinkedBurstEndSample = max(priorLinkedBurstEndSample ?? 0, prev.endSample)
            }
            latestLinkedBurst = LinkedBurst(
                startSample: startSample,
                endSample: max(startSample, endSample),
                voicedSamples: currentBurstVoicedSamples,
                isSubstantive: substantive
            )
            if substantive {
                completedSubstantiveBursts += 1
                completedVoicedSamples += currentBurstVoicedSamples
            }
        } else if latestLinkedBurst == nil {
            windowStartSample = nil
        }
        currentBurstVoicedSamples = 0
    }

    /// Unified sample-based window roll for both idle/closing silence (`currentBurstStart == nil`)
    /// and mid-burst expiry (`currentBurstStart != nil`).
    mutating func rollIfWindowExpired(
        nowSample: Int,
        currentBurstStart: Int?,
        minLinkedSamples: Int,
        minSubstantiveSamples: Int,
        windowLimitSamples: Int,
        linkLimitSamples: Int
    ) -> RollResult {
        guard let oldStart = windowStartSample, nowSample - oldStart > windowLimitSamples else {
            return .notExpired
        }
        // 1. Active burst is already a standalone substantive word -> drop everything before it.
        if let burstStart = currentBurstStart, currentBurstVoicedSamples >= minSubstantiveSamples {
            let droppedEnd = latestLinkedBurst?.endSample ?? priorLinkedBurstEndSample ?? 0
            minRetainedSample = max(minRetainedSample, min(burstStart, droppedEnd))
            completedSubstantiveBursts = 0
            completedVoicedSamples = 0
            windowStartSample = burstStart
            latestLinkedBurst = nil
            priorLinkedBurstEndSample = nil
            return .rolled(onsetSample: burstStart, minRetainedSample: minRetainedSample, keepCurrentBurst: true)
        }
        // 2. Carry forward the latest completed linked burst (pause measured to start of new speech or now).
        let pauseRef = currentBurstStart ?? nowSample
        if let latest = latestLinkedBurst,
           latest.startSample > oldStart,
           pauseRef - latest.endSample <= linkLimitSamples,
           nowSample - latest.startSample <= windowLimitSamples {
            let droppedEnd = priorLinkedBurstEndSample ?? 0
            minRetainedSample = max(minRetainedSample, min(latest.startSample, droppedEnd))
            completedSubstantiveBursts = latest.isSubstantive ? 1 : 0
            completedVoicedSamples = latest.isSubstantive ? latest.voicedSamples : 0
            windowStartSample = latest.startSample
            priorLinkedBurstEndSample = nil
            return .rolled(
                onsetSample: latest.startSample,
                minRetainedSample: minRetainedSample,
                keepCurrentBurst: currentBurstStart != nil
            )
        }
        // 3. Cannot carry latestLinkedBurst: drop completed bursts, keep current burst if >= minLinked.
        let droppedEnd = latestLinkedBurst?.endSample ?? priorLinkedBurstEndSample ?? 0
        if let burstStart = currentBurstStart, currentBurstVoicedSamples >= minLinkedSamples {
            minRetainedSample = max(minRetainedSample, min(burstStart, droppedEnd))
            completedSubstantiveBursts = 0
            completedVoicedSamples = 0
            windowStartSample = burstStart
            latestLinkedBurst = nil
            priorLinkedBurstEndSample = nil
            return .rolled(onsetSample: burstStart, minRetainedSample: minRetainedSample, keepCurrentBurst: true)
        }
        reset(preservingFloor: droppedEnd)
        return .expiredCompletely(minRetainedSample: minRetainedSample)
    }

    /// Re-bases all sample coordinates into the promoted buffer's coordinate space so elapsed
    /// window age, burst boundaries, and `minRetainedSample` stay identical across `turn_done`.
    func rebasedForPromotion(detectorTotalSamples: Int, promotedSampleOffset: Int) -> VoicePhraseBurstWindow {
        let delta = promotedSampleOffset - detectorTotalSamples
        var copy = self
        if let start = windowStartSample {
            copy.windowStartSample = start + delta
        }
        if var latest = latestLinkedBurst {
            latest.startSample = max(0, latest.startSample + delta)
            latest.endSample = max(latest.startSample, latest.endSample + delta)
            copy.latestLinkedBurst = latest
        }
        if let prior = priorLinkedBurstEndSample {
            copy.priorLinkedBurstEndSample = max(0, prior + delta)
        }
        copy.minRetainedSample = max(0, minRetainedSample + delta)
        return copy
    }
}

/// Deterministic voice barge-in detector over 16 kHz AEC-processed microphone frames.
///
/// Requires sustained energy above a stricter threshold than regular listening so
/// residual speaker bleed or brief impulses do not falsely cut off assistant speech.
struct VoiceBargeInDetector: Equatable {
    enum Event: Equatable {
        case none
        case duck(rms: Double, durationSeconds: Double)
        case backchannelEnded(durationSeconds: Double)
        case candidateExpired
        case interrupt(rms: Double, durationSeconds: Double)
    }

    struct Config: Equatable {
        /// Bounded technological slack (<= 70 ms) covering one 1024-sample tap block (64 ms @ 16 kHz)
        /// so a confirmation landing at the 2.50 s window edge arrives before tail timer expiry.
        static let tapDeliverySlackDuration: TimeInterval = 0.07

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
        var phraseLinkGapDuration: Double = 0.65
        var minLinkedBurstDuration: Double = 0.03
        var minSubstantiveBurstDuration: Double = 0.08
        var multiBurstMinCount: Int = 3
        var multiBurstActiveDuration: Double = 0.60
        var multiBurstWindowDuration: Double = 2.50
        var ringBufferDuration: Double = 2.0
        var postInterruptCapDuration: Double = 3.0
        var preRollDuration: Double = 0.55
    }

    let config: Config
    private(set) var noiseFloor: Double
    private(set) var totalSamples: Int = 0
    private(set) var speechOnsetSample: Int?
    private(set) var ducked: Bool = false
    private(set) var interrupted: Bool = false
    private(set) var preRollFrozen: Bool = false
    private(set) var postInterruptOverflowed: Bool = false

    private var activeSpeechSamples: Int = 0
    private var gapSamples: Int = 0
    private var currentBurstStartSample: Int?
    private var lastActiveSpeechEndSample: Int = 0
    private var linkedOnsetSample: Int?
    private var silenceSinceLastSpeechSamples: Int = 0
    private var phraseBurstWindow = VoicePhraseBurstWindow()
    private var frozenPreRollSampleCount: Int = 0
    private var peakRMS: Double = 0.0

    /// True when a user speech burst is in progress, inside a linked intra-phrase pause,
    /// or when an interrupt was already captured on the audio thread (frozen pre-roll)
    /// without overflowing. Never true in plain silence or after linked-pause expiry.
    var hasActiveSpeechCandidate: Bool {
        if postInterruptOverflowed { return false }
        if interrupted { return true }
        return activeSpeechSamples > 0 || linkedOnsetSample != nil
    }

    /// True when the audio thread already crossed `interruptDuration` without overflowing,
    /// even if its main-actor callback has not yet executed.
    var hasConfirmedInterrupt: Bool {
        interrupted && !postInterruptOverflowed
    }

    /// Builds the unconfirmed post-`turn_done` handoff state for `VoiceSpeechEndpoint`
    /// so a carried-over opening word survives a comma pause while a short backchannel
    /// followed by silence never auto-commits on its own.
    func promotedCandidateState(sampleOffset: Int) -> VoiceSpeechEndpoint.PromotedCandidate? {
        guard !interrupted, !postInterruptOverflowed, hasActiveSpeechCandidate else {
            return nil
        }
        let trailingSilence = activeSpeechSamples > 0 ? gapSamples : silenceSinceLastSpeechSamples
        let lastSpeechEnd = max(0, sampleOffset - trailingSilence)
        let activeBurstStart: Int? = activeSpeechSamples > 0
            ? max(0, sampleOffset - activeSpeechSamples - gapSamples)
            : nil
        return VoiceSpeechEndpoint.PromotedCandidate(
            activeBurstSamples: activeSpeechSamples,
            gapSamples: activeSpeechSamples > 0 ? gapSamples : 0,
            silenceSinceLastSpeechSamples: silenceSinceLastSpeechSamples,
            lastSpeechEndSample: lastSpeechEnd,
            previousBurstEndSample: activeSpeechSamples > 0 ? (activeBurstStart ?? lastSpeechEnd) : lastSpeechEnd,
            currentBurstStartSample: activeBurstStart,
            prefixStartSample: 0,
            minLinkedSamples: max(1, Int(config.minLinkedBurstDuration * config.sampleRate)),
            confirmSamples: max(1, Int(config.interruptDuration * config.sampleRate)),
            gapLimitSamples: max(0, Int(config.gapTolerance * config.sampleRate)),
            linkLimitSamples: max(0, Int(config.phraseLinkGapDuration * config.sampleRate)),
            minSubstantiveSamples: max(1, Int(config.minSubstantiveBurstDuration * config.sampleRate)),
            multiBurstMinCount: max(2, config.multiBurstMinCount),
            multiBurstActiveSamples: max(1, Int(config.multiBurstActiveDuration * config.sampleRate)),
            multiBurstWindowSamples: max(1, Int(config.multiBurstWindowDuration * config.sampleRate)),
            phraseBurstWindow: phraseBurstWindow.rebasedForPromotion(
                detectorTotalSamples: totalSamples,
                promotedSampleOffset: sampleOffset
            )
        )
    }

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

    var maxRingSamples: Int {
        max(1, Int(config.ringBufferDuration * config.sampleRate))
    }

    var preRollSampleCount: Int {
        max(0, Int(config.preRollDuration * config.sampleRate))
    }

    /// Bounded live retention ceiling while an unconfirmed candidate is active:
    /// holds `preRollDuration + multiBurstWindowDuration + tapDeliverySlackDuration`
    /// (0.55 + 2.50 + 0.07 = 3.12 s) without expanding the passive 2.0 s silence ring.
    var maxCandidateRetainSamples: Int {
        let tapSlack = max(1, Int(Config.tapDeliverySlackDuration * config.sampleRate))
        let windowSpan = Int((config.preRollDuration + config.multiBurstWindowDuration) * config.sampleRate) + tapSlack
        return max(maxRingSamples, windowSpan)
    }

    /// Hard upper bound on samples retained while waiting for cancel ACK/permission after interrupt.
    /// Keeps full `postInterruptCapDuration` (3.0 s) headroom on top of the frozen pre-roll+phrase
    /// (up to `maxCandidateRetainSamples`) while staying within `ringBuffer + postInterruptCap`
    /// for normal short interrupts.
    var maxPostInterruptSamples: Int {
        let postWait = max(0, Int(config.postInterruptCapDuration * config.sampleRate))
        let frozenBase = preRollFrozen ? frozenPreRollSampleCount : maxRingSamples
        let base = min(maxCandidateRetainSamples, max(maxRingSamples, frozenBase))
        return max(maxRingSamples, base + postWait)
    }

    mutating func ingest(rms rawRMS: Double, sampleCount: Int) -> Event {
        guard !interrupted, sampleCount > 0 else { return .none }
        let chunkStart = totalSamples
        totalSamples += sampleCount
        let rms = rawRMS.isFinite ? max(0.0, min(1.0, rawRMS)) : 0.0

        let ignoreSamples = Int(config.ignoreInitialDuration * config.sampleRate)
        if totalSamples <= ignoreSamples {
            adaptFloor(rms: rms)
            return .none
        }

        let linkLimit = max(0, Int(config.phraseLinkGapDuration * config.sampleRate))
        let minLinked = max(1, Int(config.minLinkedBurstDuration * config.sampleRate))
        let minSubstantive = max(1, Int(config.minSubstantiveBurstDuration * config.sampleRate))
        let multiActiveLimit = max(1, Int(config.multiBurstActiveDuration * config.sampleRate))
        let multiWindowLimit = max(1, Int(config.multiBurstWindowDuration * config.sampleRate))
        let threshold = activeSpeechSamples > 0 ? holdThreshold : onsetThreshold
        if rms >= threshold {
            if activeSpeechSamples == 0 {
                currentBurstStartSample = chunkStart
                if linkedOnsetSample != nil {
                    if silenceSinceLastSpeechSamples > linkLimit
                        || applyWindowRoll(currentBurstStart: chunkStart, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                        clearCandidateState(preservingFloor: max(lastActiveSpeechEndSample, phraseBurstWindow.minRetainedSample))
                    }
                }
                if let prevOnset = linkedOnsetSample {
                    speechOnsetSample = prevOnset
                } else {
                    speechOnsetSample = chunkStart
                    silenceSinceLastSpeechSamples = 0
                    phraseBurstWindow.reset(preservingFloor: phraseBurstWindow.minRetainedSample)
                }
            } else if gapSamples > 0 {
                // Count brief intra-word plosive dips (<= gapTolerance) only once speech resumes.
                activeSpeechSamples += gapSamples
            }
            let burstStart = currentBurstStartSample ?? chunkStart
            if activeSpeechSamples > 0,
               applyWindowRoll(currentBurstStart: burstStart, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                linkedOnsetSample = nil
                speechOnsetSample = burstStart
                silenceSinceLastSpeechSamples = 0
            }
            activeSpeechSamples += sampleCount
            gapSamples = 0
            lastActiveSpeechEndSample = totalSamples
            peakRMS = max(peakRMS, rms)
            phraseBurstWindow.recordVoicedFrame(sampleCount: sampleCount, burstStartSample: burstStart)
            // Only clear prior pause silence once this burst reaches minLinkedBurstDuration,
            // so brief <30 ms clicks can never reset the pause timer or resurrect an old "угу".
            if phraseBurstWindow.currentBurstVoicedSamples >= minLinked {
                silenceSinceLastSpeechSamples = 0
            }
            let duration = Double(activeSpeechSamples) / config.sampleRate
            let multiConfirmed = phraseBurstWindow.meetsMultiBurstThreshold(
                nowSample: totalSamples,
                minBurstSamples: minSubstantive,
                minBurstCount: max(2, config.multiBurstMinCount),
                minTotalVoicedSamples: multiActiveLimit,
                windowLimitSamples: multiWindowLimit
            )
            if activeSpeechSamples >= max(1, Int(config.interruptDuration * config.sampleRate)) || multiConfirmed {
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
            let reachedMinLinked = phraseBurstWindow.currentBurstVoicedSamples >= minLinked
            let burstStart = currentBurstStartSample ?? max(0, totalSamples - activeSpeechSamples - gapSamples)
            if !reachedMinLinked, linkedOnsetSample != nil {
                if silenceSinceLastSpeechSamples + activeSpeechSamples + gapSamples > linkLimit
                    || applyWindowRoll(currentBurstStart: burstStart, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                    clearCandidateState(preservingFloor: max(lastActiveSpeechEndSample, phraseBurstWindow.minRetainedSample))
                    adaptFloor(rms: rms)
                    return .candidateExpired
                }
            }
            if gapSamples <= gapLimit {
                if reachedMinLinked,
                   applyWindowRoll(currentBurstStart: burstStart, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                    linkedOnsetSample = nil
                    speechOnsetSample = burstStart
                }
                return .none
            }
            let duration = Double(activeSpeechSamples) / config.sampleRate
            let wasDucked = ducked
            let burstEnd = max(burstStart, lastActiveSpeechEndSample)
            phraseBurstWindow.closeBurst(
                startSample: burstStart,
                endSample: burstEnd,
                minLinkedSamples: minLinked,
                minSubstantiveSamples: minSubstantive
            )
            var expired = false
            if reachedMinLinked {
                linkedOnsetSample = speechOnsetSample
                silenceSinceLastSpeechSamples = gapSamples
                if applyWindowRoll(currentBurstStart: nil, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                    clearCandidateState(preservingFloor: max(burstEnd, phraseBurstWindow.minRetainedSample))
                    expired = true
                }
            } else if linkedOnsetSample != nil {
                silenceSinceLastSpeechSamples += activeSpeechSamples + gapSamples
                if silenceSinceLastSpeechSamples > linkLimit
                    || applyWindowRoll(currentBurstStart: nil, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                    clearCandidateState(preservingFloor: max(burstEnd, phraseBurstWindow.minRetainedSample))
                    expired = true
                }
            } else {
                clearCandidateState(preservingFloor: max(burstEnd, phraseBurstWindow.minRetainedSample))
                expired = true
            }
            activeSpeechSamples = 0
            gapSamples = 0
            currentBurstStartSample = nil
            peakRMS = 0.0
            ducked = false
            // Never drop duck termination even if the candidate expired on the same frame.
            if wasDucked {
                return .backchannelEnded(durationSeconds: duration)
            }
            return expired ? .candidateExpired : .none
        }

        if linkedOnsetSample != nil {
            silenceSinceLastSpeechSamples += sampleCount
            if silenceSinceLastSpeechSamples > linkLimit
                || applyWindowRoll(currentBurstStart: nil, minLinked: minLinked, minSubstantive: minSubstantive, windowLimit: multiWindowLimit, linkLimit: linkLimit) {
                clearCandidateState(preservingFloor: max(lastActiveSpeechEndSample, phraseBurstWindow.minRetainedSample))
                adaptFloor(rms: rms)
                return .candidateExpired
            }
        }
        adaptFloor(rms: rms)
        return .none
    }

    /// Consumes complete 10 ms 16 kHz Int16 frames from `storage`.
    /// - Before interrupt: maintains an O(1) sliding ring buffer (`ringBufferDuration`, default 2.0 s).
    /// - At interrupt: freezes the start at `preRollDuration` before the first linked onset and
    ///   appends continuously through the cancel barrier up to `maxPostInterruptSamples` without
    ///   evicting opening words.
    mutating func ingestInt16Stream(
        storage: inout Data,
        sampleCount: inout Int,
        cursor: inout Int,
        ringStartSample: inout Int
    ) -> Event {
        let frameLength = Int(config.sampleRate / 100)
        guard frameLength > 0 else { return .none }
        var latest = Event.none
        let event = storage.withUnsafeBytes { (bytes: UnsafeRawBufferPointer) -> Event in
            while cursor + frameLength <= sampleCount {
                let end = cursor + frameLength
                if interrupted {
                    cursor = end
                    continue
                }
                var energy = 0.0
                for index in cursor..<end {
                    let sample = bytes.loadUnaligned(fromByteOffset: index * 2, as: Int16.self)
                    let value = Double(Int16(littleEndian: sample)) / 32768.0
                    energy += value * value
                }
                cursor = end
                let step = ingest(rms: sqrt(energy / Double(frameLength)), sampleCount: frameLength)
                switch step {
                case .none:
                    if latest == .candidateExpired && hasActiveSpeechCandidate {
                        latest = .none
                    }
                case .duck, .backchannelEnded:
                    latest = step
                case .candidateExpired:
                    // Never lose an earlier backchannelEnded (un-duck) inside the same audio block.
                    if case .backchannelEnded = latest {
                        break
                    }
                    latest = step
                case .interrupt:
                    return step
                }
            }
            return latest
        }
        if interrupted {
            if !preRollFrozen {
                freezePreRoll(
                    storage: &storage,
                    sampleCount: &sampleCount,
                    cursor: &cursor,
                    ringStartSample: &ringStartSample
                )
            }
            let capSamples = max(frameLength, maxPostInterruptSamples)
            if sampleCount > capSamples {
                postInterruptOverflowed = true
                let keepBytes = capSamples * MemoryLayout<Int16>.size
                if storage.count > keepBytes {
                    storage.removeLast(storage.count - keepBytes)
                }
                sampleCount = capSamples
            }
            cursor = sampleCount
            return event
        }
        let ringLimit = max(frameLength, maxRingSamples)
        let targetLimit: Int
        if hasActiveSpeechCandidate, let onset = speechOnsetSample ?? linkedOnsetSample {
            let floorSample = max(ringStartSample, phraseBurstWindow.minRetainedSample)
            let keepFrom = max(floorSample, onset - preRollSampleCount)
            let neededForOnset = max(0, (ringStartSample + sampleCount) - keepFrom)
            targetLimit = min(max(frameLength, maxCandidateRetainSamples), max(ringLimit, neededForOnset))
        } else {
            targetLimit = ringLimit
        }
        let excess = min(cursor, max(0, sampleCount - targetLimit))
        if excess > 0 {
            let dropBytes = excess * MemoryLayout<Int16>.size
            if dropBytes >= storage.count {
                storage.removeAll(keepingCapacity: true)
            } else {
                storage.removeFirst(dropBytes)
            }
            sampleCount = max(0, sampleCount - excess)
            cursor = max(0, cursor - excess)
            ringStartSample += excess
        }
        return event
    }

    /// Returns the even byte offset within the current buffer to begin the preserved pre-roll slice.
    /// Once frozen at interrupt, offset is always 0 so opening words are never evicted during cancel.
    func preRollByteOffset(ringStartSample: Int, availableBytes: Int) -> Int {
        let evenAvailable = availableBytes & ~1
        guard evenAvailable > 0 else { return 0 }
        if preRollFrozen {
            return 0
        }
        if let onset = speechOnsetSample ?? linkedOnsetSample {
            let maxBytes = max(2, maxCandidateRetainSamples * MemoryLayout<Int16>.size) & ~1
            let minOffset = max(0, evenAvailable - maxBytes)
            let floorSample = max(ringStartSample, phraseBurstWindow.minRetainedSample)
            let desiredSample = max(floorSample, onset - preRollSampleCount)
            let desiredByte = max(0, desiredSample - ringStartSample) * MemoryLayout<Int16>.size
            if desiredByte < evenAvailable {
                return max(minOffset, desiredByte)
            }
            return minOffset
        }
        let maxBytes = max(2, maxRingSamples * MemoryLayout<Int16>.size) & ~1
        return max(0, evenAvailable - maxBytes)
    }

    private mutating func freezePreRoll(
        storage: inout Data,
        sampleCount: inout Int,
        cursor: inout Int,
        ringStartSample: inout Int
    ) {
        let availableBytes = min(storage.count, sampleCount * MemoryLayout<Int16>.size) & ~1
        let offset = preRollByteOffset(ringStartSample: ringStartSample, availableBytes: availableBytes)
        if offset > 0 {
            if offset >= storage.count {
                storage.removeAll(keepingCapacity: true)
                sampleCount = 0
                cursor = 0
            } else {
                storage.removeFirst(offset)
                let droppedSamples = offset / MemoryLayout<Int16>.size
                sampleCount = max(0, sampleCount - droppedSamples)
                cursor = max(0, cursor - droppedSamples)
                ringStartSample += droppedSamples
            }
        }
        frozenPreRollSampleCount = sampleCount
        preRollFrozen = true
    }

    private mutating func applyWindowRoll(
        currentBurstStart: Int?,
        minLinked: Int,
        minSubstantive: Int,
        windowLimit: Int,
        linkLimit: Int
    ) -> Bool {
        switch phraseBurstWindow.rollIfWindowExpired(
            nowSample: totalSamples,
            currentBurstStart: currentBurstStart,
            minLinkedSamples: minLinked,
            minSubstantiveSamples: minSubstantive,
            windowLimitSamples: windowLimit,
            linkLimitSamples: linkLimit
        ) {
        case .notExpired:
            return false
        case .rolled(let onset, _, let keepCurrentBurst):
            speechOnsetSample = onset
            if let latest = phraseBurstWindow.latestLinkedBurst {
                linkedOnsetSample = onset
                if !keepCurrentBurst {
                    silenceSinceLastSpeechSamples = max(0, totalSamples - latest.endSample)
                }
            } else {
                linkedOnsetSample = nil
            }
            return false
        case .expiredCompletely:
            return true
        }
    }

    private mutating func clearCandidateState(preservingFloor floor: Int = 0) {
        linkedOnsetSample = nil
        speechOnsetSample = nil
        silenceSinceLastSpeechSamples = 0
        activeSpeechSamples = 0
        gapSamples = 0
        currentBurstStartSample = nil
        lastActiveSpeechEndSample = 0
        peakRMS = 0.0
        ducked = false
        phraseBurstWindow.reset(preservingFloor: floor)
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
