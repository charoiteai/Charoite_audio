import Darwin
import Foundation

#if os(macOS)

/// Keep track of detached sessions too. Closing the panel and immediately starting a
/// meeting must wait for both the worker and its speech child to release audio.
@MainActor
final class VoiceOutputBarrier {
    static let shared = VoiceOutputBarrier()
    private var groups = Set<pid_t>()
    private let groupExists: (pid_t) -> Bool

    init(groupExists: @escaping (pid_t) -> Bool = { Darwin.kill(-$0, 0) == 0 || errno != ESRCH }) {
        self.groupExists = groupExists
    }

    func register(pid: pid_t, group: pid_t) throws {
        // Never target the application's group, an unverified group or a special kill(2) ID.
        guard pid > 1, group == pid, group != getpgrp() else { throw POSIXError(.EPERM) }
        prune()
        groups.insert(group)
    }

    private func prune() {
        groups = groups.filter(groupExists)
    }

    /// The normal path with no voice session needs no dispatch or delay.
    func whenSilent(timeout: Duration = .seconds(2.5), _ completion: @escaping @MainActor (Bool) -> Void) {
        prune()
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
