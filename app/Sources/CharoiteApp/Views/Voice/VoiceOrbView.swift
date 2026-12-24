import SwiftUI

#if os(macOS)

/// Dynamic audio-reactive orb ("Jarvis-style" HUD core) for Charoite Voice.
///
/// Renders via `TimelineView` + `Canvas`, sampling `VoiceAudioLevelMeter` directly
/// without `@Published` high-frequency invalidations on surrounding views.
/// Pauses the timeline completely when idle (0% CPU) and respects `accessibilityReduceMotion`.
struct VoiceOrbView: View {
    enum Style {
        case compact   // 20–28 pt inside buttons / headers
        case stage     // 68–84 pt inside the live dialog dock
    }

    let phase: VoiceModeService.Phase
    let speechDetected: Bool
    let isSpeakingOutput: Bool
    let meter: VoiceAudioLevelMeter
    var style: Style = .stage
    var size: CGFloat?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var dimension: CGFloat {
        if let size { return size }
        switch style {
        case .compact: return 22
        case .stage: return 74
        }
    }

    private var shouldAnimate: Bool {
        switch phase {
        case .startingProcess, .requestingPermission, .ready, .recording, .processing:
            return true
        case .idle, .pausedForMeeting, .error:
            return false
        }
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30.0, paused: !shouldAnimate)) { timeline in
            let t = timeline.date.timeIntervalSinceReferenceDate
            let energy = shouldAnimate
                ? meter.displayLevel(phase: phase, speechDetected: speechDetected, at: t)
                : 0.0
            Canvas { context, canvasSize in
                drawOrb(in: &context, size: canvasSize, time: t, energy: energy)
            }
            .frame(width: dimension, height: dimension)
        }
        .accessibilityHidden(true)
    }

    // MARK: - Palette per voice state

    private var palette: (primary: Color, secondary: Color, glow: Color) {
        switch phase {
        case .idle:
            return (Theme.accent, Theme.violet, Theme.accent)
        case .startingProcess, .requestingPermission:
            return (Theme.accent, Theme.sky, Theme.accent)
        case .ready:
            return (Theme.accent, Theme.violet, Theme.accent)
        case .recording:
            return speechDetected
                ? (Theme.sky, Theme.accent, Theme.sky)
                : (Theme.accent, Theme.sky, Theme.accent)
        case .processing:
            return isSpeakingOutput
                ? (Theme.violet, Theme.sky, Theme.violet)
                : (Theme.violet, Theme.accent, Theme.violet)
        case .pausedForMeeting, .error:
            return (Theme.warning, Theme.warning.opacity(0.7), Theme.warning)
        }
    }

    // MARK: - Multi-layer reactor rendering

    private func drawOrb(in ctx: inout GraphicsContext, size: CGSize, time: TimeInterval, energy: Double) {
        let center = CGPoint(x: size.width * 0.5, y: size.height * 0.5)
        let minSide = min(size.width, size.height)
        let baseR = minSide * 0.34
        let colors = palette
        let motionScale: Double = reduceMotion ? 0.0 : 1.0
        let activeBoost = shouldAnimate ? (1.0 + energy * (style == .stage ? 0.24 : 0.18)) : 1.0

        // 1. Outer ambient halo reacting to audio energy.
        let haloRadius = minSide * (0.44 + 0.06 * energy)
        let haloOpacity = shouldAnimate ? (0.14 + 0.30 * energy) : 0.08
        let haloGrad = Gradient(colors: [
            colors.glow.opacity(haloOpacity),
            colors.secondary.opacity(haloOpacity * 0.35),
            .clear,
        ])
        ctx.fill(
            Path(ellipseIn: CGRect(
                x: center.x - haloRadius,
                y: center.y - haloRadius,
                width: haloRadius * 2,
                height: haloRadius * 2
            )),
            with: .radialGradient(haloGrad, center: center, startRadius: baseR * 0.2, endRadius: haloRadius)
        )

        // 2. Concentric segmented HUD arcs (counter-rotating Jarvis rings).
        if style == .stage {
            let outerSpeed: Double = {
                switch phase {
                case .processing where !isSpeakingOutput: return 1.55
                case .processing where isSpeakingOutput: return 0.95
                case .recording where speechDetected: return 0.85
                case .startingProcess, .requestingPermission: return 1.35
                default: return 0.35
                }
            }()

            let outerAngle = time * outerSpeed * motionScale
            let innerAngle = -time * (outerSpeed * 1.45) * motionScale

            drawArcRing(
                in: &ctx,
                center: center,
                radius: minSide * (0.43 + 0.03 * energy),
                segments: 4,
                gapRadians: 0.38,
                rotation: outerAngle,
                lineWidth: 1.5,
                color: colors.primary.opacity(shouldAnimate ? (0.35 + 0.45 * energy) : 0.28)
            )
            drawArcRing(
                in: &ctx,
                center: center,
                radius: minSide * (0.36 + 0.025 * energy),
                segments: 3,
                gapRadians: 0.62,
                rotation: innerAngle,
                lineWidth: 1.25,
                color: colors.secondary.opacity(shouldAnimate ? (0.40 + 0.45 * energy) : 0.22)
            )
        } else {
            // Compact mode: single crisp outer ring that expands with sound.
            let ringR = minSide * (0.42 + 0.04 * energy)
            let ringRect = CGRect(x: center.x - ringR, y: center.y - ringR, width: ringR * 2, height: ringR * 2)
            ctx.stroke(
                Path(ellipseIn: ringRect),
                with: .color(colors.primary.opacity(shouldAnimate ? (0.45 + 0.45 * energy) : 0.40)),
                lineWidth: 1.4
            )
        }

        // 3. Harmonic audio-reactive waveform contour around the core.
        let waveBase = baseR * activeBoost
        let waveAmp = (style == .stage ? minSide * 0.085 : minSide * 0.07) * energy * (reduceMotion ? 0.25 : 1.0)
        let wavePath = Self.waveformPath(
            center: center,
            baseRadius: waveBase,
            amplitude: waveAmp,
            phase: time * (isSpeakingOutput ? 5.2 : 3.8) * motionScale,
            points: style == .stage ? 48 : 24
        )
        ctx.stroke(
            wavePath,
            with: .linearGradient(
                Gradient(colors: [colors.primary, colors.secondary]),
                startPoint: CGPoint(x: center.x - waveBase, y: center.y - waveBase),
                endPoint: CGPoint(x: center.x + waveBase, y: center.y + waveBase)
            ),
            lineWidth: style == .stage ? (1.8 + 1.4 * energy) : 1.5
        )

        // 4. Glowing core orb scaling gently with voice energy.
        let coreR = baseR * (0.56 + 0.20 * energy)
        let coreRect = CGRect(x: center.x - coreR, y: center.y - coreR, width: coreR * 2, height: coreR * 2)
        let coreGrad = Gradient(colors: [
            Color.white.opacity(shouldAnimate ? (0.72 + 0.22 * energy) : 0.45),
            colors.primary.opacity(shouldAnimate ? 0.92 : 0.70),
            colors.secondary.opacity(shouldAnimate ? 0.78 : 0.45),
        ])
        ctx.fill(
            Path(ellipseIn: coreRect),
            with: .radialGradient(
                coreGrad,
                center: CGPoint(x: center.x - coreR * 0.22, y: center.y - coreR * 0.22),
                startRadius: 0,
                endRadius: coreR * 1.15
            )
        )
    }

    private func drawArcRing(
        in ctx: inout GraphicsContext,
        center: CGPoint,
        radius: CGFloat,
        segments: Int,
        gapRadians: Double,
        rotation: Double,
        lineWidth: CGFloat,
        color: Color
    ) {
        guard segments > 0, radius > 1 else { return }
        let slice = (2.0 * .pi) / Double(segments)
        let arcLen = max(0.15, slice - gapRadians)
        for i in 0..<segments {
            let start = rotation + Double(i) * slice
            let end = start + arcLen
            var path = Path()
            path.addArc(
                center: center,
                radius: radius,
                startAngle: .radians(start),
                endAngle: .radians(end),
                clockwise: false
            )
            ctx.stroke(path, with: .color(color), style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
        }
    }

    static func waveformPath(
        center: CGPoint,
        baseRadius: CGFloat,
        amplitude: CGFloat,
        phase: Double,
        points: Int
    ) -> Path {
        var path = Path()
        let count = max(8, points)
        for i in 0...count {
            let theta = (Double(i % count) / Double(count)) * 2.0 * .pi
            let harmonic = 0.55 * sin(theta * 3.0 + phase)
                + 0.30 * sin(theta * 5.0 - phase * 1.35)
                + 0.15 * cos(theta * 7.0 + phase * 0.8)
            let r = max(2.0, baseRadius + amplitude * CGFloat(harmonic))
            let pt = CGPoint(x: center.x + r * CGFloat(cos(theta)), y: center.y + r * CGFloat(sin(theta)))
            if i == 0 {
                path.move(to: pt)
            } else {
                path.addLine(to: pt)
            }
        }
        path.closeSubpath()
        return path
    }
}

#endif
