"""Thread- and process-safety helpers for stateful application services.

``synchronized`` serializes one instance's methods inside a process.
:class:`InterprocessLock` serializes read-modify-write transactions on shared
files across threads *and* processes: several short-lived MCP processes (one
per host or agent) can share one tenant data directory, so a process-local
lock alone lets one process overwrite another's update.
"""

from __future__ import annotations

import errno
import importlib
import os
import threading
import time
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Concatenate, ParamSpec, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable

_InstanceT = TypeVar("_InstanceT")
_Params = ParamSpec("_Params")
_ResultT = TypeVar("_ResultT")

DEFAULT_LOCK_TIMEOUT_SECONDS = 30.0
_LOCK_POLL_SECONDS = 0.01
_PLATFORM_LOCK = importlib.import_module("msvcrt" if os.name == "nt" else "fcntl")


def synchronized(
    method: Callable[Concatenate[_InstanceT, _Params], _ResultT],
) -> Callable[Concatenate[_InstanceT, _Params], _ResultT]:
    """Run an instance method while holding its re-entrant ``_lock``."""

    @wraps(method)
    def wrapper(instance: _InstanceT, /, *args: _Params.args, **kwargs: _Params.kwargs) -> _ResultT:
        lock = getattr(instance, "_lock", None)
        if lock is None:
            msg = f"{type(instance).__name__} must define _lock before calling {method.__name__}"
            raise RuntimeError(msg)
        with lock:
            return method(instance, *args, **kwargs)

    return wrapper


def _try_platform_lock(file_descriptor: int) -> None:
    """Attempt a non-blocking exclusive lock, raising ``OSError`` when it is busy."""
    if os.name == "nt":
        os.lseek(file_descriptor, 0, os.SEEK_SET)
        _PLATFORM_LOCK.locking(file_descriptor, _PLATFORM_LOCK.LK_NBLCK, 1)
        return
    _PLATFORM_LOCK.flock(file_descriptor, _PLATFORM_LOCK.LOCK_EX | _PLATFORM_LOCK.LOCK_NB)


def _release_platform_lock(file_descriptor: int) -> None:
    """Release a lock acquired by :func:`_try_platform_lock`."""
    if os.name == "nt":
        os.lseek(file_descriptor, 0, os.SEEK_SET)
        _PLATFORM_LOCK.locking(file_descriptor, _PLATFORM_LOCK.LK_UNLCK, 1)
        return
    _PLATFORM_LOCK.flock(file_descriptor, _PLATFORM_LOCK.LOCK_UN)


class _PathLockState:
    """Process-wide state of one lock file; only the owning thread touches it."""

    __slots__ = ("depth", "file_descriptor", "thread_lock")

    def __init__(self) -> None:
        self.thread_lock = threading.RLock()
        self.depth = 0
        self.file_descriptor: int | None = None


_PATH_LOCKS: dict[Path, _PathLockState] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _state_for(path: Path) -> _PathLockState:
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(path, _PathLockState())


def _lock_file(lock_path: Path, deadline: float) -> int:
    """Open *lock_path* and hold its OS lock, polling until *deadline*."""
    file_descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt" and os.fstat(file_descriptor).st_size == 0:
            os.write(file_descriptor, b"\0")
            os.fsync(file_descriptor)
        while True:
            try:
                _try_platform_lock(file_descriptor)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                if time.monotonic() >= deadline:
                    msg = f"Timed out waiting for lock: {lock_path}"
                    raise TimeoutError(msg) from exc
                time.sleep(_LOCK_POLL_SECONDS)
            else:
                return file_descriptor
    except BaseException:
        os.close(file_descriptor)
        raise


class InterprocessLock:
    """A re-entrant exclusive lock on one lock file, shared by threads and processes.

    Inside a process a per-path re-entrant thread lock serializes threads, so
    nested transactions on the same file in one thread do not deadlock; the
    OS lock (``flock`` or ``msvcrt.locking``) is taken by the outermost entry
    and serializes processes. The OS releases it if the holder dies. The
    parent directory must exist. Instances are reusable, so one can serve as
    the ``_lock`` of a :func:`synchronized` class.
    """

    def __init__(self, lock_path: Path | str, *, timeout: float = DEFAULT_LOCK_TIMEOUT_SECONDS) -> None:
        self.path = Path(lock_path).resolve()
        self.timeout = timeout

    def acquire(self) -> None:
        """Block until this thread holds the lock, or raise ``TimeoutError``."""
        deadline = time.monotonic() + self.timeout
        state = _state_for(self.path)
        if not state.thread_lock.acquire(timeout=self.timeout):
            msg = f"Timed out waiting for lock: {self.path}"
            raise TimeoutError(msg)
        try:
            if state.depth == 0:
                state.file_descriptor = _lock_file(self.path, deadline)
            state.depth += 1
        except BaseException:
            state.thread_lock.release()
            raise

    def release(self) -> None:
        """Release one level; the outermost release frees the OS lock."""
        state = _state_for(self.path)
        state.depth -= 1
        try:
            if state.depth == 0 and state.file_descriptor is not None:
                file_descriptor, state.file_descriptor = state.file_descriptor, None
                try:
                    _release_platform_lock(file_descriptor)
                finally:
                    os.close(file_descriptor)
        finally:
            state.thread_lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_exc_info: object) -> None:
        self.release()


class LockGroup:
    """Enter several re-entrant locks in a fixed order; usable as a ``_lock``."""

    def __init__(self, *locks: threading.RLock | InterprocessLock) -> None:
        self._locks = locks

    def __enter__(self) -> None:
        entered: list[threading.RLock | InterprocessLock] = []
        try:
            for lock in self._locks:
                lock.acquire()
                entered.append(lock)
        except BaseException:
            for lock in reversed(entered):
                lock.release()
            raise

    def __exit__(self, *_exc_info: object) -> None:
        for lock in reversed(self._locks):
            lock.release()


__all__ = ["DEFAULT_LOCK_TIMEOUT_SECONDS", "InterprocessLock", "LockGroup", "synchronized"]
