import Darwin
import Foundation

#if os(macOS)

/// Includes workers detached by Close while their in-band stop is still pending.
@MainActor
final class VoiceOutputBarrier {
    static let shared = VoiceOutputBarrier(reserve: { recordingLock(root: AppSettings.charoiteRoot) })

    /// Keep the exclusive descriptor until recording teardown, including daemon
    /// startup. A worker orphaned during synthesis cannot start playback later.
    static func recordingLock(root: URL) -> FileHandle? {
        openVoiceLock(root: root, lockFlag: O_EXLOCK)
    }

    /// Shared lock used only by full-duplex AEC barge-in monitoring during TTS playback.
    /// Coexists with Python TTS (`LOCK_SH`), while still refusing to open the mic while
    /// a meeting recording holds `O_EXLOCK`.
    static func sharedVoiceLock(root: URL) -> FileHandle? {
        openVoiceLock(root: root, lockFlag: O_SHLOCK)
    }

    private static func openVoiceLock(root: URL, lockFlag: Int32) -> FileHandle? {
        let flags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK
        let path = root.appendingPathComponent("logs").path
        guard Darwin.mkdir(path, 0o700) == 0 || errno == EEXIST else { return nil }
        let logs = Darwin.open(path, flags | O_DIRECTORY)
        guard logs >= 0 else { return nil }
        defer { Darwin.close(logs) }
        let fd = Darwin.openat(logs, "voice-output.lock", flags | lockFlag | O_CREAT, 0o600)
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
