import Foundation

#if os(macOS)

/// Pure, deterministic streaming Voice Activity / End-of-Turn detector over 16 kHz PCM chunks.
///
/// Tracks an adaptive room noise floor (fast drop, slow capped rise on non-speech frames),
/// detects speech onset with hysteresis, keeps a pre-roll start sample so the opening syllable
/// is never clipped, commits automatically after sustained post-speech silence, and signals
/// `idleTimeout` if no speech arrives within the listen window.
struct VoiceSpeechEndpoint: Equatable {
    enum Event: Equatable {
        case none
        case speechStarted
        case speechResumed(speechRevision: Int)
        case speechCancelled
        case probeEndOfTurn(silenceSeconds: Double, speechRevision: Int)
        case commit(startSample: Int)
        case idleTimeout
    }

    struct Config: Equatable {
        var sampleRate: Double = VoicePCMBuffer.targetSampleRate
        var initialNoiseFloor: Double = 0.004
        var maxNoiseFloor: Double = 0.035
        var minOnsetThreshold: Double = 0.012
        var minHoldThreshold: Double = 0.008
        var onsetMultiplier: Double = 2.6
        var holdMultiplier: Double = 1.8
        var onsetDuration: Double = 0.10
        var steadyNoiseDuration: Double = 1.0
        // A softened initial consonant can leave only 110 ms of the vowel above threshold.
        // Require one 10 ms frame beyond a single 100 ms impulse.
        var minSpeechDuration: Double = 0.11
        var onsetGapTolerance: Double = 0.09
        var silenceCommitDuration: Double = 1.15
        var smartTurnProbeDuration: Double = 0.0
        var smartTurnCommitDuration: Double = 0.96
        var extendedSilenceCommitDuration: Double = 2.0
        var preRollDuration: Double = 0.35
        var idleTimeoutDuration: Double = 25.0
        var ignoreInitialDuration: Double = 0.0
    }

    /// Unconfirmed barge-in prefix handed over at `turn_done` when continuous auto-listen
    /// promotes an already-open AEC session in place. Requires a real burst reaching
    /// `confirmSamples` (either continuing the opening burst or starting within
    /// `linkLimitSamples`) before committing the carried-over prefix; expires back to
    /// normal listening after longer silence and trims past the old prefix.
    struct PromotedCandidate: Equatable {
        var activeBurstSamples: Int
        var gapSamples: Int
        var silenceSinceLastSpeechSamples: Int
        var lastSpeechEndSample: Int
        var previousBurstEndSample: Int
        var currentBurstStartSample: Int?
        var prefixStartSample: Int
        var minLinkedSamples: Int
        var confirmSamples: Int
        var gapLimitSamples: Int
        var linkLimitSamples: Int
        var minSubstantiveSamples: Int
        var multiBurstMinCount: Int
        var multiBurstActiveSamples: Int
        var multiBurstWindowSamples: Int
        var phraseBurstWindow: VoicePhraseBurstWindow
    }

    let config: Config
    private let idleBaselineSamples: Int
    private(set) var noiseFloor: Double
    private(set) var speechDetected: Bool = false
    private(set) var speechOnsetSample: Int?
    private(set) var totalSamples: Int = 0
    private(set) var speechRevision: Int = 0

    private var candidateSpeechSamples: Int = 0
    private var candidateStartSample: Int?
    private var candidateGapSamples: Int = 0
    private var candidatePeak: Double = 0
    private var candidateMinimum: Double = 0
    private var confirmedSpeechSamples: Int = 0
    private var trailingSilenceSamples: Int = 0
    private var probeSentForCurrentPause: Bool = false
    private var currentPauseCommitDuration: Double?
    private var minTrimmedStartSample: Int = 0
    private var promotedCandidate: PromotedCandidate?
    private var finished: Bool = false

    init(
        config: Config = Config(),
        seededSpeechDetected: Bool = false,
        initialSampleOffset: Int = 0,
        promotedCandidate: PromotedCandidate? = nil
    ) {
        self.config = config
        self.noiseFloor = max(0.001, min(config.maxNoiseFloor, config.initialNoiseFloor))
        self.totalSamples = max(0, initialSampleOffset)
        self.idleBaselineSamples = self.totalSamples
        if seededSpeechDetected {
            self.speechDetected = true
            self.speechOnsetSample = 0
            self.confirmedSpeechSamples = max(1, Int(config.minSpeechDuration * config.sampleRate))
            self.speechRevision = 1
        } else {
            self.promotedCandidate = promotedCandidate
            self.minTrimmedStartSample = max(0, promotedCandidate?.phraseBurstWindow.minRetainedSample ?? 0)
        }
    }

    /// Extends the active silence commit threshold when Smart Turn reports an incomplete thought.
    /// Ignored if speech already resumed (revision changed), ended, or was not probed.
    mutating func extendCurrentPause(forRevision revision: Int) {
        guard !finished, speechDetected, probeSentForCurrentPause, revision == speechRevision else {
            return
        }
        currentPauseCommitDuration = max(config.silenceCommitDuration, config.extendedSilenceCommitDuration)
    }

    /// Atomically applies a confirmed Smart Turn completion only if speech has not resumed
    /// (`speechRevision == expectedRevision`) and the endpoint has not already finished.
    ///
    /// Commits immediately once continuous trailing silence has reached
    /// `min(smartTurnCommitDuration, silenceCommitDuration)` (0.96 s by default). If the
    /// result arrives earlier, persists `currentPauseCommitDuration` on `self` and returns `nil`
    /// so the next audio `ingest` commits cleanly without timers or early teardown.
    mutating func tryCommitProbedPause(expectedRevision: Int) -> Int? {
        guard !finished,
              speechDetected,
              probeSentForCurrentPause,
              speechRevision == expectedRevision else {
            return nil
        }
        let targetDuration = min(config.smartTurnCommitDuration, config.silenceCommitDuration)
        let minConfirmSamples = max(1, Int(targetDuration * config.sampleRate))
        if trailingSilenceSamples < minConfirmSamples {
            currentPauseCommitDuration = targetDuration
            return nil
        }
        finished = true
        probeSentForCurrentPause = false
        currentPauseCommitDuration = nil
        return trimmedStartSample
    }

    var onsetThreshold: Double {
        max(config.minOnsetThreshold, noiseFloor * config.onsetMultiplier)
    }

    var holdThreshold: Double {
        max(config.minHoldThreshold, noiseFloor * config.holdMultiplier)
    }

    /// Lower sample bound past any expired unconfirmed barge-in prefix (0 in normal listening).
    var expiredPrefixFloorSample: Int {
        minTrimmedStartSample
    }

    /// Suggested buffer start sample preserving pre-roll before speech onset (clamped past any expired prefix).
    var trimmedStartSample: Int {
        guard let onset = speechOnsetSample else { return minTrimmedStartSample }
        let preRoll = Int(config.preRollDuration * config.sampleRate)
        return max(minTrimmedStartSample, max(0, onset - preRoll))
    }

    mutating func ingest(rms rawRMS: Double, sampleCount: Int) -> Event {
        guard !finished, sampleCount > 0 else { return .none }
        let chunkStart = totalSamples
        totalSamples += sampleCount

        let rms = rawRMS.isFinite ? max(0.0, min(1.0, rawRMS)) : 0.0
        let elapsedSinceStart = totalSamples - idleBaselineSamples
        let ignoreSamples = Int(config.ignoreInitialDuration * config.sampleRate)
        if elapsedSinceStart <= ignoreSamples {
            adaptNoiseFloor(rms: rms)
            return .none
        }

        let gapLimit = max(0, Int(config.onsetGapTolerance * config.sampleRate))
        if !speechDetected {
            let idleLimit = Int(config.idleTimeoutDuration * config.sampleRate)
            if idleLimit > 0 && elapsedSinceStart >= idleLimit {
                finished = true
                return .idleTimeout
            }
            if promotedCandidate != nil {
                return ingestPromotedCandidate(rms: rms, sampleCount: sampleCount)
            }
            let needed = max(1, Int(config.onsetDuration * config.sampleRate))
            if rms >= (candidateStartSample == nil ? onsetThreshold : holdThreshold) {
                if candidateStartSample == nil {
                    candidateStartSample = chunkStart
                    candidateMinimum = rms
                    candidatePeak = rms
                }
                candidateMinimum = min(candidateMinimum, rms)
                candidatePeak = max(candidatePeak, rms)
                candidateGapSamples = 0
                candidateSpeechSamples += sampleCount
                guard candidateSpeechSamples >= needed else { return .none }
                // A quiet vowel can be as steady as background over the first 100 ms.
                // Keep the onset until we hear modulation, a pause or sustained noise.
                let continuous = totalSamples - (candidateStartSample ?? chunkStart) == candidateSpeechSamples
                if continuous && candidatePeak <= config.maxNoiseFloor && candidatePeak < 1.5 * candidateMinimum {
                    if candidateSpeechSamples >= Int(config.steadyNoiseDuration * config.sampleRate) {
                        noiseFloor = max(noiseFloor, candidateMinimum)
                        candidateSpeechSamples = 0
                        candidateStartSample = nil
                    }
                    return .none
                }
                return startSpeech(through: totalSamples, gapLimit: gapLimit)
            }
            if candidateSpeechSamples >= needed,
               candidateSpeechSamples >= Int(config.minSpeechDuration * config.sampleRate) {
                // A short quiet word ended before it could be classified as steady noise.
                return startSpeech(through: chunkStart, gapLimit: gapLimit)
            }
            if candidateSpeechSamples > 0 {
                candidateGapSamples += sampleCount
                if candidateGapSamples <= gapLimit { return .none }
                candidateSpeechSamples = 0
                candidateStartSample = nil
                candidateGapSamples = 0
            }
            adaptNoiseFloor(rms: rms)
            return .none
        }

        // Speech already active.
        if rms >= holdThreshold {
            if trailingSilenceSamples <= gapLimit { confirmedSpeechSamples += trailingSilenceSamples }
            confirmedSpeechSamples += sampleCount
            trailingSilenceSamples = 0
            if probeSentForCurrentPause {
                probeSentForCurrentPause = false
                currentPauseCommitDuration = nil
                speechRevision &+= 1
                return .speechResumed(speechRevision: speechRevision)
            }
            return .none
        }

        trailingSilenceSamples += sampleCount
        let minSpeech = Int(config.minSpeechDuration * config.sampleRate)
        let activeCommitDuration = currentPauseCommitDuration ?? config.silenceCommitDuration
        let commitSilence = max(1, Int(activeCommitDuration * config.sampleRate))
        if trailingSilenceSamples >= commitSilence {
            probeSentForCurrentPause = false
            currentPauseCommitDuration = nil
            if confirmedSpeechSamples >= minSpeech {
                finished = true
                return .commit(startSample: trimmedStartSample)
            }
            // Short noise burst (onsetDuration ..< minSpeechDuration): reset speech state
            // so the detector never wedges in `speechDetected = true` until the 30s cap.
            speechDetected = false
            speechOnsetSample = nil
            candidateSpeechSamples = 0
            candidateStartSample = nil
            candidateGapSamples = 0
            confirmedSpeechSamples = 0
            trailingSilenceSamples = 0
            let idleLimit = Int(config.idleTimeoutDuration * config.sampleRate)
            if idleLimit > 0 && elapsedSinceStart >= idleLimit {
                finished = true
                return .idleTimeout
            }
            return .speechCancelled
        }
        if config.smartTurnProbeDuration > 0,
           !probeSentForCurrentPause,
           confirmedSpeechSamples >= minSpeech {
            let probeSamples = max(1, Int(config.smartTurnProbeDuration * config.sampleRate))
            if trailingSilenceSamples >= probeSamples {
                probeSentForCurrentPause = true
                return .probeEndOfTurn(
                    silenceSeconds: Double(trailingSilenceSamples) / config.sampleRate,
                    speechRevision: speechRevision
                )
            }
        }
        return .none
    }

    private mutating func applyPromotedWindowRoll(
        _ cand: inout PromotedCandidate,
        currentBurstStart: Int?
    ) -> Bool {
        switch cand.phraseBurstWindow.rollIfWindowExpired(
            nowSample: totalSamples,
            currentBurstStart: currentBurstStart,
            minLinkedSamples: cand.minLinkedSamples,
            minSubstantiveSamples: cand.minSubstantiveSamples,
            windowLimitSamples: cand.multiBurstWindowSamples,
            linkLimitSamples: cand.linkLimitSamples
        ) {
        case .notExpired:
            return false
        case .rolled(let onset, let floor, let keepCurrentBurst):
            minTrimmedStartSample = max(minTrimmedStartSample, floor)
            cand.prefixStartSample = onset
            if !keepCurrentBurst, let latest = cand.phraseBurstWindow.latestLinkedBurst {
                cand.silenceSinceLastSpeechSamples = max(0, totalSamples - latest.endSample)
            }
            return false
        case .expiredCompletely(let floor):
            minTrimmedStartSample = max(minTrimmedStartSample, floor)
            promotedCandidate = nil
            return true
        }
    }

    private mutating func ingestPromotedCandidate(rms: Double, sampleCount: Int) -> Event {
        guard var cand = promotedCandidate else { return .none }
        let chunkStart = max(0, totalSamples - sampleCount)
        let threshold = cand.activeBurstSamples > 0 ? holdThreshold : onsetThreshold
        if rms >= threshold {
            if cand.activeBurstSamples == 0 {
                if cand.silenceSinceLastSpeechSamples > cand.linkLimitSamples
                    || applyPromotedWindowRoll(&cand, currentBurstStart: chunkStart) {
                    minTrimmedStartSample = max(minTrimmedStartSample, cand.lastSpeechEndSample)
                    promotedCandidate = nil
                    // Current frame begins fresh normal listening after expiry.
                    totalSamples -= sampleCount
                    return ingest(rms: rms, sampleCount: sampleCount)
                }
                cand.currentBurstStartSample = chunkStart
            } else if cand.gapSamples > 0 {
                cand.activeBurstSamples += cand.gapSamples
            }
            let burstStart = cand.currentBurstStartSample ?? chunkStart
            if cand.activeBurstSamples > 0,
               applyPromotedWindowRoll(&cand, currentBurstStart: burstStart) {
                // Expired while non-linked (<30 ms): fall through as fresh normal listening from current burst.
                promotedCandidate = nil
                totalSamples -= sampleCount
                return ingest(rms: rms, sampleCount: sampleCount)
            }
            cand.activeBurstSamples += sampleCount
            cand.gapSamples = 0
            cand.lastSpeechEndSample = totalSamples
            cand.phraseBurstWindow.recordVoicedFrame(sampleCount: sampleCount, burstStartSample: burstStart)
            // Only clear prior pause silence once this burst reaches minLinkedSamples (<30 ms clicks never reset pause).
            if cand.phraseBurstWindow.currentBurstVoicedSamples >= cand.minLinkedSamples {
                cand.silenceSinceLastSpeechSamples = 0
            }
            let multiConfirmed = cand.phraseBurstWindow.meetsMultiBurstThreshold(
                nowSample: totalSamples,
                minBurstSamples: cand.minSubstantiveSamples,
                minBurstCount: cand.multiBurstMinCount,
                minTotalVoicedSamples: cand.multiBurstActiveSamples,
                windowLimitSamples: cand.multiBurstWindowSamples
            )
            if cand.activeBurstSamples >= cand.confirmSamples || multiConfirmed {
                promotedCandidate = nil
                speechDetected = true
                speechOnsetSample = cand.prefixStartSample
                speechRevision &+= 1
                probeSentForCurrentPause = false
                currentPauseCommitDuration = nil
                confirmedSpeechSamples = max(
                    max(cand.activeBurstSamples, cand.phraseBurstWindow.completedVoicedSamples + cand.phraseBurstWindow.currentBurstVoicedSamples),
                    Int(config.minSpeechDuration * config.sampleRate)
                )
                trailingSilenceSamples = 0
                return .speechStarted
            }
            promotedCandidate = cand
            return .none
        }
        if cand.activeBurstSamples > 0 {
            cand.gapSamples += sampleCount
            let reachedMinLinked = cand.phraseBurstWindow.currentBurstVoicedSamples >= cand.minLinkedSamples
            let burstStart = cand.currentBurstStartSample ?? max(0, totalSamples - cand.activeBurstSamples - cand.gapSamples)
            if !reachedMinLinked {
                if cand.silenceSinceLastSpeechSamples + cand.activeBurstSamples + cand.gapSamples > cand.linkLimitSamples
                    || applyPromotedWindowRoll(&cand, currentBurstStart: burstStart) {
                    minTrimmedStartSample = max(minTrimmedStartSample, cand.lastSpeechEndSample)
                    promotedCandidate = nil
                    adaptNoiseFloor(rms: rms)
                    return .none
                }
            }
            if cand.gapSamples <= cand.gapLimitSamples {
                if reachedMinLinked, applyPromotedWindowRoll(&cand, currentBurstStart: burstStart) {
                    adaptNoiseFloor(rms: rms)
                    return .none
                }
                promotedCandidate = cand
                return .none
            }
            let burstEnd = max(burstStart, cand.lastSpeechEndSample)
            cand.phraseBurstWindow.closeBurst(
                startSample: burstStart,
                endSample: burstEnd,
                minLinkedSamples: cand.minLinkedSamples,
                minSubstantiveSamples: cand.minSubstantiveSamples
            )
            if reachedMinLinked {
                cand.previousBurstEndSample = burstEnd
                cand.silenceSinceLastSpeechSamples = cand.gapSamples
            } else {
                cand.silenceSinceLastSpeechSamples += cand.activeBurstSamples + cand.gapSamples
            }
            cand.activeBurstSamples = 0
            cand.gapSamples = 0
            cand.currentBurstStartSample = nil
        } else {
            cand.silenceSinceLastSpeechSamples += sampleCount
        }
        if cand.silenceSinceLastSpeechSamples > cand.linkLimitSamples
            || applyPromotedWindowRoll(&cand, currentBurstStart: nil) {
            minTrimmedStartSample = max(minTrimmedStartSample, cand.lastSpeechEndSample)
            promotedCandidate = nil
        } else {
            promotedCandidate = cand
        }
        adaptNoiseFloor(rms: rms)
        return .none
    }

    private mutating func startSpeech(through end: Int, gapLimit: Int) -> Event {
        let onset = candidateStartSample ?? (end - candidateSpeechSamples)
        speechDetected = true
        speechOnsetSample = onset
        speechRevision &+= 1
        probeSentForCurrentPause = false
        currentPauseCommitDuration = nil
        // Count a short gap between syllables only after speech resumes.
        confirmedSpeechSamples = candidateSpeechSamples + min(gapLimit, end - onset - candidateSpeechSamples)
        trailingSilenceSamples = totalSamples - end
        return .speechStarted
    }

    private mutating func adaptNoiseFloor(rms: Double) {
        if rms < noiseFloor {
            noiseFloor += (rms - noiseFloor) * 0.20
        } else {
            noiseFloor += (rms - noiseFloor) * 0.015
        }
        noiseFloor = max(0.001, min(config.maxNoiseFloor, noiseFloor))
    }
}

#endif
