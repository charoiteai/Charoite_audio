import Darwin
import Foundation

#if os(macOS)

/// Includes workers detached by Close while their in-band stop is still pending.
@MainActor
final class VoiceOutputBarrier {
    static let shared = VoiceOutputBarrier(reserve: { recordingLock(root: AppSettings.charoiteRoot) })

    private static let outputLockName = "voice-output.lock"
    private static let transitionLockName = "voice-output-transition.lock"

    /// Owns a shared barge-in lock together with the exact root directory it was acquired on,
    /// so SH -> EX promotion always targets the same root and verified descriptor under the
    /// non-blocking transition lock. Protects concurrent participants that follow this same
    /// lock protocol (do not run an older copy without the transition lock on the same root).
    @MainActor
    final class SharedVoiceLease {
        let root: URL
        private var handle: FileHandle?

        fileprivate init(root: URL, handle: FileHandle) {
            self.root = root
            self.handle = handle
        }

        func promoteToRecording(
            onTransitionAcquired: (() -> Void)? = nil,
            commit: (FileHandle) -> Bool,
            onFailure: () -> Void
        ) -> FileHandle? {
            VoiceOutputBarrier.promoteSharedLockToRecording(
                root: root,
                sharedLock: &handle,
                onTransitionAcquired: onTransitionAcquired,
                commit: commit,
                onFailure: onFailure
            )
        }

        func release() {
            try? handle?.close()
            handle = nil
        }
    }

    /// Keep the exclusive descriptor until recording teardown, including daemon
    /// startup. A worker orphaned during synthesis cannot start playback later.
    /// Every exclusive lock passes through the short non-blocking transition lock first
    /// so no concurrent process can steal EX while an AEC barge-in monitor promotes SH -> EX.
    static func recordingLock(root: URL) -> FileHandle? {
        openOutputLock(root: root, lockFlag: O_EXLOCK)
    }

    /// Shared lock used only by full-duplex AEC barge-in monitoring during TTS playback.
    /// Coexists with Python TTS (`LOCK_SH`), while still refusing to open the mic while
    /// a meeting recording holds `O_EXLOCK` or another instance is mid-promotion.
    static func sharedVoiceLock(root: URL) -> FileHandle? {
        openOutputLock(root: root, lockFlag: O_SHLOCK)
    }

    static func sharedVoiceLease(root: URL) -> SharedVoiceLease? {
        guard let handle = sharedVoiceLock(root: root) else { return nil }
        return SharedVoiceLease(root: root, handle: handle)
    }

    /// Atomically promotes an existing shared lock (`sharedLock`) on `root` to an exclusive
    /// recording lock without opening a cross-process window:
    /// 1. Verifies `sharedLock` still matches the `voice-output.lock` inode in `root/logs`.
    /// 2. Acquires the short non-blocking `voice-output-transition.lock` (`O_EXLOCK`) BEFORE
    ///    releasing `sharedLock`, holding it until EX + `commit` succeed or `onFailure` finishes.
    /// 3. On ANY failure (including early failures or busy transition), runs `onFailure` to stop
    ///    the monitor synchronously BEFORE releasing still-held locks (`SH`, `EX`, `transition`).
    static func promoteSharedLockToRecording(
        root: URL,
        sharedLock: inout FileHandle?,
        onTransitionAcquired: (() -> Void)? = nil,
        commit: (FileHandle) -> Bool,
        onFailure: () -> Void
    ) -> FileHandle? {
        func fail(exclusive: FileHandle? = nil) -> FileHandle? {
            // Stop the live capture synchronously BEFORE releasing any still-held locks.
            onFailure()
            try? exclusive?.close()
            try? sharedLock?.close()
            sharedLock = nil
            return nil
        }

        guard let existingFD = sharedLock?.fileDescriptor, existingFD >= 0 else {
            return fail()
        }
        var sharedStat = stat()
        guard fstat(existingFD, &sharedStat) == 0,
              (sharedStat.st_mode & S_IFMT) == S_IFREG,
              sharedStat.st_nlink == 1 else {
            return fail()
        }
        guard let logs = openLogsDirectory(root: root) else {
            return fail()
        }
        defer { Darwin.close(logs) }

        var pathStat = stat()
        guard fstatat(logs, outputLockName, &pathStat, AT_SYMLINK_NOFOLLOW) == 0,
              (pathStat.st_mode & S_IFMT) == S_IFREG,
              pathStat.st_nlink == 1,
              pathStat.st_dev == sharedStat.st_dev,
              pathStat.st_ino == sharedStat.st_ino else {
            return fail()
        }

        guard let transition = openLockFile(inLogsFD: logs, name: transitionLockName, lockFlag: O_EXLOCK) else {
            return fail()
        }
        defer { try? transition.close() }

        // Synchronously drop our SH lock while the transition lock blocks concurrent EX/SH callers.
        try? sharedLock?.close()
        sharedLock = nil
        onTransitionAcquired?()

        guard let exclusive = openLockFile(inLogsFD: logs, name: outputLockName, lockFlag: O_EXLOCK) else {
            return fail()
        }
        var exStat = stat()
        guard fstat(exclusive.fileDescriptor, &exStat) == 0,
              exStat.st_dev == sharedStat.st_dev,
              exStat.st_ino == sharedStat.st_ino else {
            return fail(exclusive: exclusive)
        }
        guard commit(exclusive) else {
            return fail(exclusive: exclusive)
        }
        return exclusive
    }

    private static func openOutputLock(root: URL, lockFlag: Int32) -> FileHandle? {
        guard let logs = openLogsDirectory(root: root) else { return nil }
        defer { Darwin.close(logs) }
        guard let transition = openLockFile(inLogsFD: logs, name: transitionLockName, lockFlag: O_EXLOCK) else {
            return nil
        }
        defer { try? transition.close() }
        return openLockFile(inLogsFD: logs, name: outputLockName, lockFlag: lockFlag)
    }

    private static func openLogsDirectory(root: URL) -> Int32? {
        let flags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK
        let path = root.appendingPathComponent("logs").path
        guard Darwin.mkdir(path, 0o700) == 0 || errno == EEXIST else { return nil }
        let logs = Darwin.open(path, flags | O_DIRECTORY)
        return logs >= 0 ? logs : nil
    }

    private static func openLockFile(inLogsFD logs: Int32, name: String, lockFlag: Int32) -> FileHandle? {
        let flags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK
        let fd = Darwin.openat(logs, name, flags | lockFlag | O_CREAT, 0o600)
        guard fd >= 0 else { return nil }
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG, info.st_nlink == 1 else {
            Darwin.close(fd)
            return nil
        }
        return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }

    private final class Group {
        let leaderRunning: () -> Bool
        var interrupted = false

        init(leaderRunning: @escaping () -> Bool) {
            self.leaderRunning = leaderRunning
        }
    }

    private var groups: [pid_t: Group] = [:]
    private let reserve: () -> FileHandle?
    private let groupOf: (pid_t) -> pid_t
    private let signalGroup: (pid_t) -> Bool

    init(
        reserve: @escaping () -> FileHandle?,
        groupOf: @escaping (pid_t) -> pid_t = { getpgid($0) },
        signalGroup: @escaping (pid_t) -> Bool = { Darwin.kill(-$0, SIGKILL) == 0 }
    ) {
        self.reserve = reserve
        self.groupOf = groupOf
        self.signalGroup = signalGroup
    }

    func register(pid: pid_t, leaderRunning: @escaping () -> Bool) throws {
        guard pid > 1, pid != getpgrp(), groupOf(pid) == pid, leaderRunning() else {
            throw POSIXError(.EPERM)
        }
        prune()
        groups[pid] = Group(leaderRunning: leaderRunning)
    }

    func prune() {
        // Never keep, signal or await a numeric group ID after its leader exits.
        // The inherited lock tracks the sound independently of PID reuse.
        groups = groups.filter { $0.value.leaderRunning() }
    }

    private func claim() -> FileHandle? { groups.isEmpty ? reserve() : nil }

    func interrupt(_ pid: pid_t) {
        guard let group = groups[pid], !group.interrupted, group.leaderRunning(),
              pid != getpgrp(), groupOf(pid) == pid else { return }
        // Stop the whole owned group in one signal. TERM could make Python exit
        // before its speech child, forfeiting our right to target the group.
        group.interrupted = signalGroup(pid)
    }

    func interruptAfterGrace(_ pid: pid_t, delay: Duration = .seconds(1.5)) {
        guard let group = groups[pid] else { return }
        Task { @MainActor [weak self, weak group] in
            try? await Task.sleep(for: delay)
            guard let self, let group, groups[pid] === group else { return }
            interrupt(pid)
        }
    }

    func interruptAll() {
        prune()
        for pid in groups.keys { interrupt(pid) }
    }

    /// The normal path with no voice session needs no dispatch or delay.
    func reserveRecording(
        timeout: Duration = .seconds(2.5),
        _ completion: @escaping @MainActor (FileHandle?) -> Void
    ) {
        interruptAll()
        if let lock = claim() {
            completion(lock)
            return
        }
        let deadline = ContinuousClock.now + timeout
        Task { @MainActor in
            while ContinuousClock.now < deadline {
                try? await Task.sleep(for: .milliseconds(15))
                prune()
                if let lock = claim() {
                    completion(lock)
                    return
                }
            }
            completion(nil)
        }
    }
}

#endif
