"""Exclusive local monitor lock with opt-in recovery of dead owners."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import errno
import json
import math
import os
from pathlib import Path
import socket
import stat
import sys
import time
from typing import Iterator


MAX_TIMEOUT = 3600
_MAX_METADATA = 4096
_BINARY = getattr(os, "O_BINARY", 0)


def validate_timeout(seconds: float) -> None:
    if not math.isfinite(seconds) or not 0 <= seconds <= MAX_TIMEOUT:
        raise ValueError(f"--lock-timeout must be between 0 and {MAX_TIMEOUT} seconds")


def _pid_gone(pid: int) -> bool:
    if sys.platform == "win32":
        # os.kill(pid, 0) can terminate a Windows process. Only request a
        # synchronization handle, treating access denied as an unknown owner.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER
        try:
            # A supervisor may still have the exited process open. A signaled
            # process handle proves termination even while its PID is retained.
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _stale(raw: bytes) -> bool:
    # Parse as pairs to reject duplicate fields, including conflicting PIDs.
    try:
        pairs = json.loads(raw.decode("utf-8"), object_pairs_hook=list)
        if not raw.lstrip().startswith(b"{") or len(pairs) != 3:
            return False
        owner = dict(pairs)
        pid = owner["pid"]
        created = datetime.fromisoformat(owner["created_utc"])
        return (
            type(pid) is int
            and 0 < pid <= 2**31 - 1
            and owner["hostname"] == socket.gethostname()
            and created.utcoffset() == timedelta(0)
            and created <= datetime.now(UTC)
            and _pid_gone(pid)
        )
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        # This includes old PID-only locks. Their host is unknown.
        return False


def _same_file(path: Path, opened: os.stat_result) -> bool:
    try:
        current = path.lstat()
    except FileNotFoundError:
        return False
    return current.st_nlink == 1 and os.path.samestat(current, opened)


def _recovery_fd(path: Path) -> int | None:
    """Allow one reclaimer to inspect/update the file without blocking owner cleanup."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        # The CRT's normal open denies deletion. Instead allow the owner to
        # read and unlink its lock, while denying a second recovery writer.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        handle = kernel.CreateFileW(
            str(path),
            0xC0000000,  # GENERIC_READ | GENERIC_WRITE
            0x00000005,  # FILE_SHARE_READ | FILE_SHARE_DELETE
            None,
            3,  # OPEN_EXISTING
            0x00200000,  # FILE_FLAG_OPEN_REPARSE_POINT
            None,
        )
        if handle == wintypes.HANDLE(-1).value:
            error = ctypes.get_last_error()
            if error == 32:  # ERROR_SHARING_VIOLATION
                return None
            raise ctypes.WinError(error)
        try:
            return msvcrt.open_osfhandle(handle, os.O_RDWR | _BINARY)
        except BaseException:
            kernel.CloseHandle(wintypes.HANDLE(handle))
            raise

    import fcntl

    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK
    fd = os.open(path, flags)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            return None
        raise
    return fd


def _open_stale(path: Path) -> int | None:
    # Never unlink an observed stale path then race another writer to create
    # its replacement. Reclaim the *same* regular file under a kernel lock.
    try:
        info = path.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not 0 < info.st_size <= _MAX_METADATA
        ):
            return None
        fd = _recovery_fd(path)
    except (FileNotFoundError, PermissionError):
        return None
    if fd is None:
        return None
    keep = False
    try:
        if not os.path.samestat(os.fstat(fd), info):
            return None
        raw = os.read(fd, _MAX_METADATA + 1)
        if len(raw) > _MAX_METADATA or not _stale(raw) or not _same_file(path, info):
            return None
        os.lseek(fd, 0, os.SEEK_SET)
        keep = True
        return fd
    finally:
        if not keep:
            os.close(fd)


def _release(path: Path, info: os.stat_result, data: bytes) -> None:
    if _same_file(path, info):
        with path.open("rb", buffering=0) as handle:
            ours = handle.read(len(data) + 1) == data
        if ours and _same_file(path, info):
            path.unlink(missing_ok=True)


def _acquire(path: Path, force: bool) -> tuple[os.stat_result, bytes] | None:
    new_file = True
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _BINARY, 0o600)
    except FileExistsError:
        if not force:
            return None
        stale_fd = _open_stale(path)
        if stale_fd is None:
            return None
        fd = stale_fd
        new_file = False

    info = None
    data = b""
    try:
        try:
            info = os.fstat(fd)
            metadata = {
                "pid": os.getpid(),
                "hostname": socket.gethostname(),
                "created_utc": datetime.now(UTC).isoformat(),
            }
            data = (json.dumps(metadata) + "\n").encode("ascii")
            if os.write(fd, data) != len(data):
                raise OSError("incomplete lock file write")
            if not new_file:
                os.ftruncate(fd, len(data))
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        if new_file and info is not None and _same_file(path, info):
            path.unlink(missing_ok=True)
        elif info is not None and data:
            _release(path, info, data)
        raise
    if not _same_file(path, info):
        raise OSError(f"lock file {path} changed during acquisition")
    return info, data


@contextmanager
def dir_lock(
    out_dir: Path, *, lock_timeout: float = 0, force_stale_lock: bool = False
) -> Iterator[None]:
    validate_timeout(lock_timeout)
    path = out_dir / ".aeo-cron.lock"
    deadline = time.monotonic() + lock_timeout
    while (owner := _acquire(path, force_stale_lock)) is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OSError(
                f"lock file {path} is held; --force-stale-lock requires a confirmed dead local owner"
            )
        time.sleep(min(0.1, remaining))
    try:
        yield
    finally:
        _release(path, *owner)
