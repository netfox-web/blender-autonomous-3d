import multiprocessing
from pathlib import Path
import threading
from typing import Any
from unittest.mock import patch

import pytest

from fox3d.storelock import _PROCESS_LOCK_ENTRIES, FileLock, process_lock


def _try_acquire_in_subprocess(path: str, ready: Any, acquired: Any) -> None:
    ready.wait()
    lock = FileLock(Path(path))
    ok = lock.try_acquire()
    if ok:
        lock.release()
    acquired.put(ok)


def test_acquire_and_release(tmp_path: Path) -> None:
    lock = FileLock(tmp_path / "lock")
    with lock:
        assert lock._fh is not None
        assert lock._acquired
    assert lock._fh is None
    assert not lock._acquired
    lock.release()
    lock.release()


def test_timeout_closes_file_and_lock_can_be_reacquired(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    first = FileLock(path)
    second = FileLock(path, timeout=0.05)
    with first:
        with pytest.raises(TimeoutError), second:
            pytest.fail("contended lock was acquired")
        assert second._fh is None
        assert not second._acquired
    with FileLock(path, timeout=0.05) as third:
        assert third._acquired


def test_blocked_marker_written_once(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    marker = tmp_path / "marker"
    with FileLock(path), patch.object(Path, "write_text", autospec=True) as write:
        with pytest.raises(TimeoutError):
            FileLock(path, timeout=0.05, blocked_marker=marker).acquire()
    write.assert_called_once_with(marker, "waiting", encoding="utf-8")


def test_unexpected_acquire_exception_closes_file(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    second = FileLock(path)
    with FileLock(path), patch("fox3d.storelock.time.sleep", side_effect=RuntimeError("failure")):
        with pytest.raises(RuntimeError, match="failure"):
            second.acquire()
    assert second._fh is None
    assert not second._acquired


def test_process_lock_is_reentrant_on_same_thread_and_cleans_up(tmp_path: Path) -> None:
    path = tmp_path / "shared.lock"
    with process_lock(path):
        assert not FileLock(path).try_acquire()
        with process_lock(path):
            assert not FileLock(path).try_acquire()
        assert not FileLock(path).try_acquire()
    assert not _PROCESS_LOCK_ENTRIES
    probe = FileLock(path)
    assert probe.try_acquire()
    probe.release()


def test_process_lock_excludes_other_threads_and_processes(tmp_path: Path) -> None:
    path = tmp_path / "shared.lock"
    events: list[str] = []
    t1_entered = threading.Event()
    t2_starting = threading.Event()
    t2_entered = threading.Event()
    allow_t1_exit = threading.Event()

    def first() -> None:
        with process_lock(path):
            events.append("t1_enter")
            t1_entered.set()
            assert allow_t1_exit.wait(timeout=10)
            events.append("t1_exit")

    def second() -> None:
        assert t1_entered.wait(timeout=10)
        t2_starting.set()
        with process_lock(path):
            events.append("t2_enter")
            t2_entered.set()

    th1 = threading.Thread(target=first)
    th2 = threading.Thread(target=second)
    th1.start()
    th2.start()
    assert t2_starting.wait(timeout=10)
    assert not t2_entered.wait(timeout=0.05)

    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Barrier(2)
    acquired = ctx.Queue()
    proc = ctx.Process(target=_try_acquire_in_subprocess, args=(str(path), ready, acquired))
    proc.start()
    ready.wait()
    proc.join()
    assert proc.exitcode == 0
    assert acquired.get() is False

    allow_t1_exit.set()
    th1.join()
    th2.join()
    assert t2_entered.is_set()
    assert events == ["t1_enter", "t1_exit", "t2_enter"]
    assert not _PROCESS_LOCK_ENTRIES


def test_process_lock_recovers_after_exception(tmp_path: Path) -> None:
    path = tmp_path / "shared.lock"
    with pytest.raises(RuntimeError, match="boom"):
        with process_lock(path):
            raise RuntimeError("boom")
    assert not _PROCESS_LOCK_ENTRIES
    with process_lock(path):
        assert not FileLock(path).try_acquire()
    assert not _PROCESS_LOCK_ENTRIES
