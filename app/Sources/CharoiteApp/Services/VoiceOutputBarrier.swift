import Darwin
import Foundation

#if os(macOS)

/// Includes workers detached by Close while their in-band stop is still pending.
@MainActor
final class VoiceOutputBarrier {
    static let shared = VoiceOutputBarrier()

    private final class Group {
        let leaderRunning: () -> Bool
        var interrupted = false

        init(leaderRunning: @escaping () -> Bool) {
            self.leaderRunning = leaderRunning
        }
    }

    private var groups: [pid_t: Group] = [:]
    private let groupExists: (pid_t) -> Bool
    private let groupOf: (pid_t) -> pid_t
    private let signalGroup: (pid_t) -> Bool

    init(
        groupExists: @escaping (pid_t) -> Bool = { Darwin.kill(-$0, 0) == 0 || errno != ESRCH },
        groupOf: @escaping (pid_t) -> pid_t = { getpgid($0) },
        signalGroup: @escaping (pid_t) -> Bool = { Darwin.kill(-$0, SIGKILL) == 0 }
    ) {
        self.groupExists = groupExists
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
        groups = groups.filter { pid, group in
            // An exited leader with a surviving child has a group, but no PID.
            // A new leader with the same number cannot belong to the old group.
            groupExists(pid) && (group.leaderRunning() || groupOf(pid) != pid)
        }
    }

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
    func whenSilent(timeout: Duration = .seconds(2.5), _ completion: @escaping @MainActor (Bool) -> Void) {
        interruptAll()
        guard !groups.isEmpty else {
            completion(true)
            return
        }
        let deadline = ContinuousClock.now + timeout
        Task { @MainActor in
            while !groups.isEmpty && ContinuousClock.now < deadline {
                try? await Task.sleep(for: .milliseconds(15))
                prune()
            }
            completion(groups.isEmpty)
        }
    }
}

#endif
