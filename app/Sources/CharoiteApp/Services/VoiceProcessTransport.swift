import Darwin
import Foundation

#if os(macOS)

private final class VoiceProcessBox: @unchecked Sendable {
    let process: Process
    init(_ process: Process) { self.process = process }
}

/// Signal the isolated worker group only while its leader is still our live child.
/// This silences say even if Python is stuck in a native call during shutdown.
final class VoiceProcessReaper: @unchecked Sendable {
    typealias SignalFn = @Sendable (pid_t, Int32) -> Int32

    static let defaultSignal: SignalFn = { pid, sig in
        Darwin.kill(pid, sig) == 0 ? 0 : errno
    }

    private let lock = NSLock()
    private let isRunningCheck: @Sendable () -> Bool
    private let pidProvider: @Sendable () -> pid_t
    private let terminateProcess: @Sendable () -> Void
    private let signalFn: SignalFn
    private var exited = false
    private var termSent = false
    private var killSent = false
    private var termTimer: DispatchWorkItem?
    private var killTimer: DispatchWorkItem?

    init(process: Process, signal: @escaping SignalFn = VoiceProcessReaper.defaultSignal) {
        let box = VoiceProcessBox(process)
        self.isRunningCheck = { box.process.isRunning }
        self.pidProvider = { box.process.processIdentifier }
        let signalWorker: SignalFn = { pid, sig in
            guard pid > 1, box.process.isRunning, box.process.processIdentifier == pid,
                  getpgid(pid) == pid, pid != getpgrp() else { return ESRCH }
            return signal(-pid, sig)
        }
        self.terminateProcess = { _ = signalWorker(box.process.processIdentifier, SIGTERM) }
        self.signalFn = signalWorker
    }

    init(
        isRunning: @escaping @Sendable () -> Bool,
        pid: @escaping @Sendable () -> pid_t,
        terminate: @escaping @Sendable () -> Void,
        signal: @escaping SignalFn
    ) {
        self.isRunningCheck = isRunning
        self.pidProvider = pid
        self.terminateProcess = terminate
        self.signalFn = signal
    }

    /// Called strictly from `Process.terminationHandler` — cancels pending escalation timers atomically.
    func markExited() {
        lock.lock()
        exited = true
        let t = termTimer
        let k = killTimer
        termTimer = nil
        killTimer = nil
        lock.unlock()
        t?.cancel()
        k?.cancel()
    }

    /// Requests graceful `SIGTERM` (optionally delayed) followed by `SIGKILL` only if still our live child.
    func requestStop(termDelay: TimeInterval, killDelay: TimeInterval) {
        let effectiveKillDelay = max(killDelay, termDelay + 0.05)

        lock.lock()
        if exited {
            lock.unlock()
            return
        }
        let sendTermNow = termDelay <= 0 && !termSent
        if sendTermNow { termSent = true }

        termTimer?.cancel()
        termTimer = nil
        if termDelay > 0 && !termSent {
            let item = DispatchWorkItem { [weak self] in self?.fireTerm() }
            termTimer = item
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + termDelay, execute: item)
        }

        killTimer?.cancel()
        let kItem = DispatchWorkItem { [weak self] in self?.fireKill() }
        killTimer = kItem
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + effectiveKillDelay, execute: kItem)
        lock.unlock()

        if sendTermNow && isRunningCheck() {
            terminateProcess()
        }
    }

    private func fireTerm() {
        lock.lock()
        guard !exited, !termSent, isRunningCheck() else {
            lock.unlock()
            return
        }
        termSent = true
        lock.unlock()
        terminateProcess()
    }

    private func fireKill() {
        lock.lock()
        defer { lock.unlock() }
        guard !exited, !killSent, isRunningCheck() else { return }
        let pid = pidProvider()
        guard pid > 0 else { return }
        killSent = true
        _ = signalFn(pid, SIGKILL)
    }
}

/// Testable NDJSON process transport seam for `src/voice.py --mode ndjson --force`.
@MainActor
protocol VoiceProcessTransporting: AnyObject {
    func start(
        onOutput: @escaping @MainActor (Data) -> Void,
        onClosed: @escaping @MainActor (Int32?) -> Void,
        onSendFailed: @escaping @MainActor () -> Void
    ) throws
    @discardableResult
    func send(_ data: Data) -> Bool
    func stopGracefully()
    func terminateImmediately()
}

/// Launches `src/voice.py --mode ndjson --force` via `AppSettings.preparePython` with:
/// - zero disk/log output of user text or audio (`standardError = FileHandle.nullDevice`),
/// - ordered, bounded, non-blocking, cancellable off-main stdin writing (`VoiceStdinWriter`),
/// - isolated group `SIGTERM` -> grace -> `SIGKILL` teardown while the worker is live.
@MainActor
final class PythonVoiceTransport: VoiceProcessTransporting {
    /// Grace after `SIGTERM` so `voice.py` can catch the signal and cleanly stop its `say` subprocess.
    static let immediateKillGrace: TimeInterval = 1.5
    static let gracefulTermDelay: TimeInterval = 0.6
    static let gracefulKillGrace: TimeInterval = 2.0

    private let rootProvider: () -> URL
    private var process: Process?
    private var reaper: VoiceProcessReaper?
    private var stdinWriter: VoiceStdinWriter?
    private var stdoutHandle: FileHandle?
    private var detached = false
    private var exited = false
    private var reachedEOF = false
    private var exitStatus: Int32?
    private var onOutput: (@MainActor (Data) -> Void)?
    private var onClosed: (@MainActor (Int32?) -> Void)?
    private var onSendFailed: (@MainActor () -> Void)?

    init(rootProvider: @escaping () -> URL = { AppSettings.charoiteRoot }) {
        self.rootProvider = rootProvider
    }

    /// Builds a configured `Process` for `src/voice.py --mode ndjson --force` through `AppSettings.preparePython`.
    nonisolated static func makeProcess(root: URL) -> Process {
        let p = Process()
        p.arguments = ["src/voice.py", "--mode", "ndjson", "--force"]
        AppSettings.preparePython(p, root: root)
        p.standardError = FileHandle.nullDevice
        return p
    }

    func start(
        onOutput: @escaping @MainActor (Data) -> Void,
        onClosed: @escaping @MainActor (Int32?) -> Void,
        onSendFailed: @escaping @MainActor () -> Void
    ) throws {
        guard process == nil else { return }
        detached = false
        exited = false
        reachedEOF = false
        exitStatus = nil
        self.onOutput = onOutput
        self.onClosed = onClosed
        self.onSendFailed = onSendFailed

        let p = Self.makeProcess(root: rootProvider())
        let inPipe = Pipe()
        let outPipe = Pipe()
        p.standardInput = inPipe
        p.standardOutput = outPipe

        let writer = try VoiceStdinWriter(handle: inPipe.fileHandleForWriting)
        let procReaper = VoiceProcessReaper(process: p)
        let outFH = outPipe.fileHandleForReading

        outFH.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
            }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.handleStdout(data)
                }
            }
        }
        // Keep `procReaper` alive until the child actually exits so `markExited()` ALWAYS cancels timers.
        p.terminationHandler = { [weak self] proc in
            procReaper.markExited()
            proc.terminationHandler = nil
            let code = proc.terminationStatus
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.handleExit(code)
                }
            }
        }

        do {
            try p.run()
            let pid = p.processIdentifier
            try VoiceOutputBarrier.shared.register(pid: pid, group: getpgid(pid))
        } catch {
            if p.isRunning { p.terminate() }
            outFH.readabilityHandler = nil
            p.terminationHandler = nil
            writer.cancelAndCloseImmediately()
            try? outFH.close()
            self.onOutput = nil
            self.onClosed = nil
            self.onSendFailed = nil
            throw error
        }

        self.process = p
        self.reaper = procReaper
        self.stdinWriter = writer
        self.stdoutHandle = outFH
    }

    @discardableResult
    func send(_ data: Data) -> Bool {
        guard !detached, let writer = stdinWriter, process?.isRunning == true else { return false }
        return writer.enqueue(data) { [weak self] in
            guard let self, !self.detached else { return }
            self.onSendFailed?()
        }
    }

    func stopGracefully() {
        let writer = stdinWriter
        let procReaper = reaper
        detachCallbacksAndStdout()
        writer?.closeGracefully(trailingCommand: try? VoiceCommand.stop.encodedLine())
        procReaper?.requestStop(termDelay: Self.gracefulTermDelay, killDelay: Self.gracefulKillGrace)
    }

    func terminateImmediately() {
        let writer = stdinWriter
        let procReaper = reaper
        detachCallbacksAndStdout()
        // Cancel any blocked stdin write off-main immediately, then send SIGTERM with grace so `voice.py` stops `say`.
        writer?.cancelAndCloseImmediately()
        procReaper?.requestStop(termDelay: 0.0, killDelay: Self.immediateKillGrace)
    }

    private func handleStdout(_ data: Data) {
        guard !detached else { return }
        if data.isEmpty {
            reachedEOF = true
            if exited { finishClosed() }
        } else {
            onOutput?(data)
        }
    }

    private func handleExit(_ status: Int32) {
        guard !detached else { return }
        exited = true
        exitStatus = status
        if reachedEOF {
            finishClosed()
        } else {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                MainActor.assumeIsolated {
                    guard let self, !self.detached else { return }
                    self.finishClosed()
                }
            }
        }
    }

    private func finishClosed() {
        let callback = onClosed
        let status = exitStatus
        let writer = stdinWriter
        detachCallbacksAndStdout()
        writer?.cancelAndCloseImmediately()
        callback?(status)
    }

    private func detachCallbacksAndStdout() {
        guard !detached else { return }
        detached = true
        onOutput = nil
        onClosed = nil
        onSendFailed = nil
        stdoutHandle?.readabilityHandler = nil
        let outFH = stdoutHandle
        stdoutHandle = nil
        stdinWriter = nil
        reaper = nil
        process = nil
        if let outFH {
            DispatchQueue.global(qos: .utility).async {
                try? outFH.close()
            }
        }
    }
}

#endif
