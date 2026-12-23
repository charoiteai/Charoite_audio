import Darwin
import Foundation

#if os(macOS)

/// Ordered, bounded, cancellable off-main stdin writer over a non-blocking pipe.
/// Never blocks `@MainActor`, even when writing ~1.28 MiB into a stalled 64 KiB pipe or closing it.
final class VoiceStdinWriter: @unchecked Sendable {
    static let maxQueuedWrites = 4
    static let maxPayloadBytes = 2 * 1024 * 1024
    static let defaultWriteTimeout: TimeInterval = 5.0

    private let handle: FileHandle
    private let fd: Int32
    private let queue = DispatchQueue(label: "ai.charoite.voice.stdin", qos: .userInitiated)
    private let lock = NSLock()
    private let maxQueueDepth: Int
    private let maxBytes: Int
    private var queuedCount = 0
    private var cancelled = false
    private var closing = false
    private var closedHandle = false

    init(
        handle: FileHandle,
        maxQueueDepth: Int = VoiceStdinWriter.maxQueuedWrites,
        maxPayloadBytes: Int = VoiceStdinWriter.maxPayloadBytes
    ) throws {
        self.handle = handle
        self.fd = handle.fileDescriptor
        self.maxQueueDepth = max(1, maxQueueDepth)
        self.maxBytes = max(64, maxPayloadBytes)
        let flags = fcntl(fd, F_GETFL)
        guard flags >= 0,
              fcntl(fd, F_SETFL, flags | O_NONBLOCK) >= 0,
              fcntl(fd, F_SETNOSIGPIPE, 1) >= 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
    }

    @discardableResult
    func enqueue(
        _ data: Data,
        timeout: TimeInterval = VoiceStdinWriter.defaultWriteTimeout,
        onFailure: @escaping @MainActor () -> Void
    ) -> Bool {
        guard !data.isEmpty, data.count <= maxBytes else { return false }
        lock.lock()
        guard !cancelled, !closing, queuedCount < maxQueueDepth else {
            lock.unlock()
            return false
        }
        queuedCount += 1
        lock.unlock()

        let deadline = ProcessInfo.processInfo.systemUptime + max(0.05, timeout)
        queue.async { [weak self] in
            guard let self else { return }
            let ok = self.writeAllNonBlocking(data, deadline: deadline)
            self.lock.lock()
            self.queuedCount = max(0, self.queuedCount - 1)
            let wasCancelled = self.cancelled
            self.lock.unlock()
            if !ok && !wasCancelled {
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        onFailure()
                    }
                }
            }
        }
        return true
    }

    /// Sends an optional final command in FIFO order (bounded by short timeout), then closes stdin off-main.
    func closeGracefully(trailingCommand: Data?, timeout: TimeInterval = 0.25) {
        lock.lock()
        guard !closing else {
            lock.unlock()
            return
        }
        closing = true
        lock.unlock()

        let deadline = ProcessInfo.processInfo.systemUptime + max(0.05, timeout)
        queue.async { [self] in
            if let trailingCommand, !trailingCommand.isEmpty, !self.isCancelled {
                _ = self.writeAllNonBlocking(trailingCommand, deadline: deadline)
            }
            self.closeHandleOnQueue()
        }
    }

    /// Immediately cancels any in-flight write (waking within <= 50 ms) and closes stdin off-main.
    func cancelAndCloseImmediately() {
        lock.lock()
        cancelled = true
        closing = true
        lock.unlock()

        queue.async { [self] in
            self.closeHandleOnQueue()
        }
    }

    private var isCancelled: Bool {
        lock.lock()
        defer { lock.unlock() }
        return cancelled
    }

    private func writeAllNonBlocking(_ data: Data, deadline: TimeInterval) -> Bool {
        var offset = 0
        let total = data.count
        let errorMask = Int16(POLLERR | POLLHUP | POLLNVAL)

        while offset < total {
            if isCancelled { return false }
            let remaining = total - offset
            let written = data.withUnsafeBytes { raw -> Int in
                guard let base = raw.baseAddress else { return 0 }
                return Darwin.write(fd, base.advanced(by: offset), remaining)
            }
            if written > 0 {
                offset += written
                continue
            }
            if written < 0 {
                let err = errno
                if err == EINTR { continue }
                if err == EAGAIN || err == EWOULDBLOCK {
                    let now = ProcessInfo.processInfo.systemUptime
                    if now >= deadline || isCancelled { return false }
                    let sliceMs = Int32(min(50.0, max(5.0, (deadline - now) * 1000.0)))
                    var pfd = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
                    let pr = Darwin.poll(&pfd, 1, sliceMs)
                    if pr < 0 && errno != EINTR { return false }
                    if pr > 0 && (pfd.revents & errorMask) != 0 { return false }
                    continue
                }
            }
            return false
        }
        return true
    }

    private func closeHandleOnQueue() {
        guard !closedHandle else { return }
        closedHandle = true
        try? handle.close()
    }
}

#endif
