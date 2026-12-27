"""Operating-system locks for atomically replaced local storage."""

import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def sidecar_write_lock(path: Path):
    """Serialize a read/modify/replace transaction, including across local processes."""
    # The sidecar stays in place: unlinking it while another starter is waiting
    # would let a third process lock a different inode and replace the winner.
    lock_path = path.with_name(path.name + ".lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            # Windows permits locking a range extending beyond EOF.
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # Also releases the OS lock if a process exits abnormally.
