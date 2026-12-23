"""Meeting and playback locks shared by the voice engine and both audio players."""
from __future__ import annotations

import errno
import os
import pathlib
import stat
from collections.abc import Iterator
from contextlib import contextmanager

import file_locks
import live_gate


def fail_closed_meeting_probe(root: pathlib.Path) -> bool:
    """Check whether a live meeting daemon holds ``logs/daemon.lock`` (fail-closed on I/O error).

    - ``FileNotFoundError`` -> no lock file exists yet -> ``False`` (no live recording).
    - ``BlockingIOError`` / ``EAGAIN`` / ``EWOULDBLOCK`` -> lock held -> ``True``.
    - Any other ``OSError`` (permission denied, broken mount, unreadable directory)
      is intentionally NOT swallowed so ``MeetingGuard`` fails closed.
    """
    lock_path = live_gate.lock_path(root)
    if not root.is_dir() or lock_path.parent.is_symlink():
        raise OSError("invalid meeting lock directory")
    try:
        fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("invalid meeting lock")
        try:
            file_locks.flock(fd, file_locks.LOCK_SH | file_locks.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                return True
            raise
        file_locks.flock(fd, file_locks.LOCK_UN)
        return False
    finally:
        os.close(fd)


@contextmanager
def _speech_lock(root: pathlib.Path | None) -> Iterator[tuple[int, ...]]:
    """Exclude meeting capture through PCM drain or the last inherited say descriptor."""
    if root is None or os.name != "posix":
        yield ()
        return
    logs = root / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    directory = os.open(logs, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open("voice-output.lock", os.O_RDONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("invalid speech lock")
        file_locks.flock(fd, file_locks.LOCK_SH | file_locks.LOCK_NB)
        # Swift may have exited after taking the exclusive lock. Its recording
        # daemon can still own the microphone while it drains the EOF signal.
        # Recheck AFTER locking output, before opening either playback device.
        if fail_closed_meeting_probe(root):
            raise BlockingIOError(errno.EBUSY, "recording daemon still active")
        yield (fd,)
    finally:
        # Never LOCK_UN here. The shared open file description belongs to the
        # playback child until its last descriptor is closed.
        os.close(fd)
