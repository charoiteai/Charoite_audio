import Darwin
import Foundation

#if os(macOS)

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
/// - in-band stop on Close and immediate isolated group teardown on interruption.
@MainActor
final class PythonVoiceTransport: VoiceProcessTransporting {
    private let rootProvider: () -> URL
    private var process: Process?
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
        p.terminationHandler = { [weak self] proc in
            proc.terminationHandler = nil
            let code = proc.terminationStatus
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    VoiceOutputBarrier.shared.prune()
                    self?.handleExit(code)
                }
            }
        }

        do {
            try p.run()
            let pid = p.processIdentifier
            try VoiceOutputBarrier.shared.register(pid: pid) { p.isRunning && p.processIdentifier == pid }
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
        let worker = process
        detachCallbacksAndStdout()
        writer?.closeGracefully(trailingCommand: try? VoiceCommand.stop.encodedLine())
        if let worker { VoiceOutputBarrier.shared.interruptAfterGrace(worker.processIdentifier) }
    }

    func terminateImmediately() {
        // Interrupt before closing pipes. EOF could already have released the leader.
        if let process { VoiceOutputBarrier.shared.interrupt(process.processIdentifier) }
        let writer = stdinWriter
        detachCallbacksAndStdout()
        writer?.cancelAndCloseImmediately()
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
        process = nil
        if let outFH {
            DispatchQueue.global(qos: .utility).async {
                try? outFH.close()
            }
        }
    }
}

#endif
