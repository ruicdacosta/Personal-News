"""Cross-process locking.

SQLite serialises individual statements, but collection, publication and manual
maintenance must not interleave as *workflows*. Advisory lock files next to the
database give us that guarantee without a daemon.

Locks are per operation, never held for the lifetime of the scheduler, so a
manual command can run between scheduled jobs and the container can restart
without leaving a stale lock behind.
"""

from __future__ import annotations

import errno
import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from daily_intelligence.errors import LockError


@contextmanager
def file_lock(
    path: Path, *, timeout_seconds: float = 0.0, purpose: str = "operation"
) -> Iterator[None]:
    """Acquire an exclusive advisory lock, or raise :class:`LockError`.

    ``timeout_seconds=0`` means "try once". The lock is released when the
    context exits, and the kernel releases it if the process dies.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.monotonic() + max(timeout_seconds, 0.0)
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise LockError(f"could not lock {path}: {exc.strerror}") from exc
                if time.monotonic() >= deadline:
                    raise LockError(
                        f"{purpose} is already running (lock held on {path}); "
                        "wait for it to finish or stop the container"
                    ) from exc
                time.sleep(0.2)
        os.truncate(descriptor, 0)
        os.write(descriptor, f"pid={os.getpid()}\n".encode())
        yield
    finally:
        if acquired:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def lock_directory(database_path: Path | str) -> Path:
    """Directory holding advisory lock files for one database."""
    return Path(database_path).expanduser().parent / "locks"


@contextmanager
def operation_lock(
    database_path: Path | str,
    operation: str,
    *,
    timeout_seconds: float = 0.0,
) -> Iterator[None]:
    """Serialize one named workflow (``collection``, ``publication``, ...)."""
    path = lock_directory(database_path) / f"{operation}.lock"
    with file_lock(path, timeout_seconds=timeout_seconds, purpose=operation):
        yield


__all__ = ["file_lock", "lock_directory", "operation_lock"]
