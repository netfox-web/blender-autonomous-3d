"""Narrow cross-platform file lock for durable lot/journal writes.

Not a database. Compatible with GitHub Actions Windows and Linux.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
import sys
import threading
import time
from pathlib import Path
from typing import IO


class CrashInjected(RuntimeError):
    """Test hook: simulated process death before durable commit."""


class StaleGeneration(PermissionError):
    """CAS failure: a newer store generation already exists."""


class FileLock:
    def __init__(
        self,
        path: Path,
        timeout: float = 30.0,
        *,
        blocked_marker: Path | None = None,
    ) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self._blocked_marker = blocked_marker
        self._blocked_marked = False
        self._fh: IO[bytes] | None = None
        self._acquired = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        try:
            deadline = time.time() + self.timeout
            while True:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        self._fh.seek(0)
                        if self._fh.read(1) == b"":
                            self._fh.write(b"\0")
                            self._fh.flush()
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._acquired = True
                    return
                except OSError:
                    if (
                        not self._blocked_marked
                        and self._blocked_marker is not None
                    ):
                        try:
                            self._blocked_marker.parent.mkdir(parents=True, exist_ok=True)
                            self._blocked_marker.write_text("waiting", encoding="utf-8")
                        except OSError:
                            pass
                        self._blocked_marked = True
                    if time.time() >= deadline:
                        raise TimeoutError(f"lock timeout: {self.path}")
                    time.sleep(0.02)
        except BaseException:
            self.release()
            raise

    def try_acquire(self) -> bool:
        """Take the lock if it is free. Never waits. False means another holder owns it."""
        if self._acquired:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                self._fh.seek(0)
                if self._fh.read(1) == b"":
                    self._fh.write(b"\0")
                    self._fh.flush()
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._acquired = True
            return True
        except OSError:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
            self._acquired = False
            return False

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if self._acquired:
                if sys.platform == "win32":
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._acquired = False
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@dataclass
class _ProcessLockEntry:
    thread_lock: threading.RLock = field(default_factory=threading.RLock)
    depth: int = 0
    users: int = 0
    file_lock: FileLock | None = None


_PROCESS_LOCK_GUARD = threading.Lock()
_PROCESS_LOCK_ENTRIES: dict[Path, _ProcessLockEntry] = {}


@contextmanager
def process_lock(path: Path, timeout: float = 30.0) -> Iterator[None]:
    """Re-entrant cross-thread and cross-process lock backed by FileLock."""
    key = Path(os.path.realpath(path))
    with _PROCESS_LOCK_GUARD:
        entry = _PROCESS_LOCK_ENTRIES.get(key)
        if entry is None:
            entry = _ProcessLockEntry()
            _PROCESS_LOCK_ENTRIES[key] = entry
        entry.users += 1
    try:
        with entry.thread_lock:
            if entry.depth == 0:
                flock = FileLock(key, timeout=timeout)
                flock.acquire()
                entry.file_lock = flock
            entry.depth += 1
            try:
                yield
            finally:
                entry.depth -= 1
                if entry.depth == 0:
                    held = entry.file_lock
                    entry.file_lock = None
                    if held is not None:
                        held.release()
    finally:
        with _PROCESS_LOCK_GUARD:
            entry.users -= 1
            if entry.users == 0 and _PROCESS_LOCK_ENTRIES.get(key) is entry:
                _PROCESS_LOCK_ENTRIES.pop(key, None)
