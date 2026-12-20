"""Strict inputs, cooperative deadlines, locked atomic updates, and publication."""

from __future__ import annotations

from argparse import ArgumentParser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import unquote
import uuid

if os.name == "nt":
    import msvcrt
else:
    import fcntl

MAX_BYTES = 8 * 1024 * 1024

MIN_DEADLINE_S = 0.05
MAX_DEADLINE_S = 30.0
DEFAULT_DEADLINE_S = 10.0

_WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_WIN_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


class DeadlineExceededError(TimeoutError):
    """Raised when a cooperative DeadlineBudget expires."""


def validate_deadline_seconds(seconds: float) -> None:
    if (
        not isinstance(seconds, (int, float))
        or isinstance(seconds, bool)
        or isinstance(seconds, float) and not math.isfinite(seconds)
    ):
        raise ValueError("timeout_seconds must be a finite number")
    if not MIN_DEADLINE_S <= seconds <= MAX_DEADLINE_S:
        raise ValueError(
            f"timeout_seconds must be within [{MIN_DEADLINE_S}, {MAX_DEADLINE_S}]"
        )


@dataclass(frozen=True, slots=True)
class DeadlineBudget:
    """Cooperative monotonic wall-clock deadline shared across CLI and MCP operations."""

    deadline: float
    total_seconds: float

    @classmethod
    def from_seconds(cls, seconds: float = DEFAULT_DEADLINE_S) -> DeadlineBudget:
        validate_deadline_seconds(seconds)
        val = float(seconds)
        return cls(deadline=time.monotonic() + val, total_seconds=val)

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def check(self, label: str = "Operation") -> float:
        rem = self.remaining()
        if rem <= 0:
            raise DeadlineExceededError(
                f"{label} exceeded wall-clock budget ({self.total_seconds:g}s)"
            )
        return rem

    def capped_timeout(self, cap: float, label: str = "Operation") -> float:
        return min(float(cap), self.check(label))


class LockAcquisitionError(TimeoutError):
    """Raised when an exclusive OS-kernel lock held by a live owner cannot be acquired within timeout."""


class ConcurrentModificationError(RuntimeError):
    """Raised when optimistic CAS detects out-of-band file modification or lost lock ownership."""


@dataclass(frozen=True, slots=True)
class LockLease:
    """Ownership token for an active OS-kernel-locked exclusive file lock."""

    lock_path: Path
    token: str
    pid: int
    fd: int

    def read_metadata(self) -> dict[str, Any] | None:
        """Read owner metadata directly through the held locked file descriptor."""
        try:
            os.lseek(self.fd, 0, os.SEEK_SET)
            raw = os.read(self.fd, 65536).decode("utf-8")
            if not raw.strip():
                return None
            doc = json.loads(raw)
            return doc if isinstance(doc, dict) else None
        except (OSError, ValueError):
            return None

    def verify_ownership(self) -> bool:
        """Return True iff our locked fd still points to lock_path and contains our exact pid + token."""
        try:
            st_fd = os.fstat(self.fd)
            st_path = os.stat(self.lock_path)
            if (
                st_fd.st_ino
                and st_path.st_ino
                and (st_fd.st_ino != st_path.st_ino or st_fd.st_dev != st_path.st_dev)
            ):
                return False
        except OSError:
            return False
        doc = self.read_metadata()
        return (
            isinstance(doc, dict)
            and doc.get("token") == self.token
            and doc.get("pid") == self.pid
        )


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(obj, required, optional=(), label="object"):
    require(isinstance(obj, dict), f"Expected {label} object")
    missing = set(required) - obj.keys()
    extra = obj.keys() - set(required) - set(optional)
    require(not missing, f"{label} missing {sorted(missing)}")
    require(not extra, f"{label} unknown fields {sorted(extra)}")


def string(value, label):
    require(isinstance(value, str) and value.strip(), f"Expected nonempty {label}")
    return value


def strings(values, label):
    require(isinstance(values, list), f"Expected array for {label}")
    for item in values:
        string(item, label)
    require(len(set(values)) == len(values), f"Duplicate values for {label}")
    return values


def read_bytes(path, limit=MAX_BYTES):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, f"{path} exceeds size limit")
    return data


def read_text(path):
    try:
        return read_bytes(path).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{path} is not UTF-8. Re-save it as UTF-8 "
            "(PowerShell: `... | Out-File -Encoding utf8 FILE`)."
        ) from exc


def invalid_constant(value):
    raise ValueError("Nonstandard JSON number")


def finite_float(value):
    num = float(value)
    require(math.isfinite(num), "Nonstandard JSON number")
    return num


def decode_json(text, source="input"):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"{source} has repeated JSON key")
        return obj

    return json.loads(
        text,
        object_pairs_hook=unique,
        parse_constant=invalid_constant,
        parse_float=finite_float,
    )


def read_json(path):
    return decode_json(read_text(path), path)


def pretty(report):
    return json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def distinct(*paths):
    resolved = [p.resolve() for p in paths if p is not None]
    require(
        len(resolved) == len(set(resolved)), "Choose distinct input and output paths"
    )


def stage(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            staged.unlink(missing_ok=True)
            raise
    return staged


def _is_reparse_point_win32(path) -> bool:
    """Detect Windows reparse points (junctions/symlinks) on both Python 3.11 and 3.12+."""
    try:
        st = os.lstat(path)
        if getattr(st, "st_file_attributes", 0) & _WIN_FILE_ATTRIBUTE_REPARSE_POINT:
            return True
    except (OSError, TypeError):
        pass
    if sys.platform == "win32" and isinstance(path, (str, os.PathLike)):
        try:
            import ctypes

            get_attrs = ctypes.windll.kernel32.GetFileAttributesW  # type: ignore[attr-defined]
            get_attrs.argtypes = [ctypes.c_wchar_p]
            get_attrs.restype = ctypes.c_uint32
            raw_attrs = int(get_attrs(os.fspath(path)))
            if raw_attrs != _WIN_INVALID_FILE_ATTRIBUTES and (
                raw_attrs & _WIN_FILE_ATTRIBUTE_REPARSE_POINT
            ):
                return True
        except (OSError, TypeError, AttributeError):
            pass
    return False


def is_linked(path) -> bool:
    symlink_fn = getattr(path, "is_symlink", None)
    if callable(symlink_fn):
        try:
            if symlink_fn():
                return True
        except OSError:
            pass
    elif isinstance(path, (str, bytes, os.PathLike)):
        try:
            if os.path.islink(path):
                return True
        except OSError:
            pass
    junction_fn = getattr(path, "is_junction", None)
    if callable(junction_fn):
        try:
            if junction_fn():
                return True
        except OSError:
            pass
    if sys.platform == "win32":
        return _is_reparse_point_win32(path)
    return False


def validate_no_linked_ancestors(path: Path | str, *, role: str = "output") -> Path:
    """Validate every ancestor component from filesystem root down to target path.

    Uses ``os.path.abspath`` (never ``resolve()``) so intermediate symlinks and
    Windows directory junctions (``FILE_ATTRIBUTE_REPARSE_POINT``) are inspected
    intact — including when nested non-existent subdirectories would otherwise
    be created through a linked directory.
    """
    raw = os.fspath(path)
    require(isinstance(raw, str) and bool(raw.strip()), f"Invalid {role} path: {path!r}")
    abs_path = Path(os.path.abspath(raw))
    parts = abs_path.parts
    if not parts:
        return abs_path

    cur = Path(parts[0])
    for idx, part in enumerate(parts[1:], start=1):
        cur = cur / part
        if is_linked(cur):
            if idx == len(parts) - 1:
                raise ValueError(f"Refusing linked {role} path: {cur}")
            raise ValueError(f"Refusing linked {role} directory/ancestor: {cur}")
    return abs_path


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_target_filename(target_path: Path | str) -> str:
    """Reject trailing-dot or trailing-space target filenames (Windows alias bypass guard)."""
    raw_str = os.fspath(target_path)
    if not isinstance(raw_str, str) or not raw_str.strip():
        raise ValueError("Invalid target filename")
    if raw_str.endswith((".", " ")):
        raise ValueError("Invalid target filename with trailing dot or space")
    raw_name = Path(raw_str).name
    if not raw_name or raw_name.endswith((".", " ")):
        raise ValueError("Invalid target filename with trailing dot or space")
    return raw_name


def _canonicalize_lock_path(target_path: Path) -> tuple[Path, str]:
    """Resolve canonical parent (incl. Windows 8.3 short names) via realpath + normcase."""
    raw_name = _validate_target_filename(target_path)
    if target_path.exists():
        resolved_target = Path(os.path.realpath(str(target_path)))
        canonical_parent = resolved_target.parent
        canonical_name = resolved_target.name
    else:
        canonical_parent = Path(os.path.realpath(str(target_path.parent)))
        canonical_name = raw_name
    lock_path = canonical_parent / f"{canonical_name}.lock"
    thread_key = os.path.normcase(os.path.realpath(str(lock_path)))
    return lock_path, thread_key


def _get_process_thread_lock(lock_path: Path, *, lock_key: str | None = None) -> threading.Lock:
    """Return a process-wide threading.Lock keyed by canonical realpath + normcase lockfile path."""
    key = lock_key if lock_key is not None else os.path.normcase(os.path.realpath(str(lock_path)))
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _THREAD_LOCKS[key] = lk
        return lk


def _snapshot_file(path: Path) -> tuple[bool, int | None, str | None]:
    """Return optimistic CAS snapshot ``(exists, mtime_ns, sha256)`` for ``path``."""
    try:
        st = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return (True, st.st_mtime_ns, digest)
    except FileNotFoundError:
        return (False, None, None)


def _try_acquire_os_lock(fd: int) -> bool:
    """Non-blocking OS kernel exclusive lock on byte 0 (Windows msvcrt.locking / POSIX fcntl.flock)."""
    if os.name == "nt":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except (PermissionError, BlockingIOError):
            return False
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return False
            raise
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                return False
            raise


def _release_os_lock(fd: int) -> None:
    """Release OS kernel exclusive lock on byte 0 before closing ``fd``."""
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def _exclusive_file_lock(
    target_path: Path,
    *,
    timeout_s: float = 5.0,
    retry_initial_s: float = 0.005,
    retry_max_s: float = 0.05,
) -> Iterator[LockLease]:
    """Zero-TOCTOU never-unlinked OS kernel exclusive lock (``<target>.lock``).

    Combines an in-process per-canonical-path ``threading.Lock`` with a cross-process
    OS kernel lock (``msvcrt.locking`` on Windows / ``fcntl.flock`` on POSIX). Never
    unlinks the ``.lock`` file so the OS kernel cleanly releases ownership on process exit.
    """
    lock_path, thread_key = _canonicalize_lock_path(target_path)
    require(not is_linked(lock_path), f"Refusing linked lockfile path: {lock_path}")
    deadline = time.monotonic() + timeout_s
    delay = retry_initial_s
    token = uuid.uuid4().hex
    my_pid = os.getpid()

    tlock = _get_process_thread_lock(lock_path, lock_key=thread_key)
    rem = deadline - time.monotonic()
    if rem <= 0 or not tlock.acquire(timeout=rem):
        raise LockAcquisitionError(
            f"Timed out acquiring in-process lock for {lock_path} after {timeout_s:g}s"
        )

    fd: int | None = None
    kernel_locked = False
    try:
        require(not is_linked(lock_path), f"Refusing linked lockfile path: {lock_path}")
        open_flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            open_flags |= os.O_NOFOLLOW
        fd = os.open(str(lock_path), open_flags, 0o600)
        while True:
            if _try_acquire_os_lock(fd):
                kernel_locked = True
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise LockAcquisitionError(
                    f"Timed out acquiring OS kernel lockfile {lock_path} after {timeout_s:g}s (held by active owner)"
                )
            time.sleep(min(delay, rem))
            delay = min(retry_max_s, delay * 1.5)

        payload = json.dumps(
            {
                "pid": my_pid,
                "token": token,
                "acquired_at_utc": _utc_now_iso(),
                "epoch": time.time(),
            }
        ).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload)
        os.ftruncate(fd, len(payload))
        os.fsync(fd)

        lease = LockLease(lock_path=lock_path, token=token, pid=my_pid, fd=fd)
        yield lease
    finally:
        if kernel_locked and fd is not None:
            try:
                _release_os_lock(fd)
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        tlock.release()


def locked_atomic_json_update(
    target_path: Path | str,
    updater: Callable[[dict[str, Any] | None], dict[str, Any]],
    *,
    max_bytes: int = MAX_BYTES,
    lock_timeout_s: float = 5.0,
    missing_ok: bool = True,
) -> dict[str, Any]:
    """Atomically read-modify-write a JSON object under a never-unlinked OS kernel lock and CAS.

    Guarantees:
    1. Rejects trailing-dot/space Windows alias filenames and any symlink/junction ancestor
       before creating parent directories or opening lock files.
    2. Serializes same-process threads (per-canonical-path ``threading.Lock``) and
       cooperating processes (``msvcrt.locking`` on Windows / ``fcntl.flock`` on POSIX).
    3. Captures pre-update ``(exists, mtime_ns, sha256)`` and re-verifies both lock lease
       ownership and target snapshot immediately before ``os.replace``, raising
       ``ConcurrentModificationError`` on any out-of-band drift.
    4. Serializes via ``pretty()`` (``ensure_ascii=False, indent=2, allow_nan=False`` + ``\\n``),
       enforces ``max_bytes`` on both read and write, ``fsync``s the same-directory temp file,
       and atomically replaces ``target_path``.
    """
    if (
        not isinstance(max_bytes, int)
        or isinstance(max_bytes, bool)
        or max_bytes < 2
    ):
        raise ValueError("max_bytes must be an integer >= 2")
    if (
        not isinstance(lock_timeout_s, (int, float))
        or isinstance(lock_timeout_s, bool)
        or not math.isfinite(float(lock_timeout_s))
        or float(lock_timeout_s) <= 0
    ):
        raise ValueError("lock_timeout_s must be a positive finite number")

    _validate_target_filename(target_path)
    checked_target = validate_no_linked_ancestors(target_path, role="output")
    require(not checked_target.is_dir(), f"Output path is a directory: {checked_target}")
    checked_target.parent.mkdir(parents=True, exist_ok=True)
    validate_no_linked_ancestors(checked_target, role="output")

    with _exclusive_file_lock(checked_target, timeout_s=float(lock_timeout_s)) as lease:
        require(not is_linked(checked_target), f"Refusing linked output path: {checked_target}")
        require(not checked_target.is_dir(), f"Output path is a directory: {checked_target}")

        if checked_target.exists():
            st_before = checked_target.stat()
            raw_bytes = read_bytes(checked_target, limit=max_bytes)
            initial_snapshot: tuple[bool, int | None, str | None] = (
                True,
                st_before.st_mtime_ns,
                hashlib.sha256(raw_bytes).hexdigest(),
            )
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"{checked_target} is not UTF-8. Re-save it as UTF-8 "
                    "(PowerShell: `... | Out-File -Encoding utf8 FILE`)."
                ) from exc
            current_doc = decode_json(text, checked_target)
            require(
                isinstance(current_doc, dict),
                f"Expected JSON object in {checked_target}",
            )
        else:
            if not missing_ok:
                raise FileNotFoundError(f"Target JSON file does not exist: {checked_target}")
            initial_snapshot = (False, None, None)
            current_doc = None

        updated_doc = updater(current_doc)
        require(
            isinstance(updated_doc, dict),
            f"updater must return a JSON object dict, got {type(updated_doc).__name__}",
        )
        serialized = pretty(updated_doc).encode("utf-8")
        require(
            len(serialized) <= max_bytes,
            f"{checked_target} exceeds size limit ({len(serialized)} > {max_bytes} bytes)",
        )

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(checked_target.parent),
                prefix=f".{checked_target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())

            # Windows readers can briefly deny replacement. Repeat the ownership
            # and snapshot checks after each wait, including the last retry.
            retries = 25
            delay = 0.010
            for attempt in range(retries + 1):
                if not lease.verify_ownership():
                    raise ConcurrentModificationError(
                        "Concurrent modification detected: lock ownership lost"
                    )
                require(not is_linked(checked_target), f"Refusing linked output path: {checked_target}")
                if _snapshot_file(checked_target) != initial_snapshot:
                    raise ConcurrentModificationError(
                        f"Concurrent modification detected on {checked_target}"
                    )
                try:
                    os.replace(tmp_path, checked_target)
                    break
                except OSError as exc:
                    transient = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32)
                    if not transient or attempt == retries:
                        raise
                    time.sleep(delay)
                    delay = min(0.050, delay * 2)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        return updated_doc


def check_output_parents(root, path):
    """Reject linked directories below the chosen destination before creating files."""
    current = root
    for part in path.relative_to(root).parent.parts:
        current /= part
        require(not is_linked(current), f"Refusing linked output directory: {current}")


def publish(files):
    """Stage all outputs, commit in order, restore previous files on failure."""
    staged, backups, committed = {}, {}, []
    for path in files:
        require(not is_linked(path), f"Refusing linked output path: {path}")
        require(not path.is_dir(), f"Output path is a directory: {path}")
    try:
        for path, data in files.items():
            staged[path] = stage(path, data.encode("utf-8"))
            if path.exists():
                backups[path] = stage(path, path.read_bytes())
        for path, temp in staged.items():
            os.replace(temp, path)
            committed.append(path)
    except BaseException:
        for path in reversed(committed):
            if path in backups:
                os.replace(backups[path], path)
            else:
                path.unlink(missing_ok=True)
        raise
    finally:
        for temp in (*staged.values(), *backups.values()):
            temp.unlink(missing_ok=True)


def report_options(parser: ArgumentParser, csv=False):
    parser.add_argument("--json-out", type=Path, help="Write a JSON report")
    parser.add_argument("--md-out", type=Path, help="Write a Markdown report")
    if csv:
        parser.add_argument("--csv-out", type=Path, help="Write a CSV report")


def emit(args, report, markdown, csv=None, *, inputs=()):
    outputs = [
        (args.md_out, markdown),
        (getattr(args, "csv_out", None), csv),
        (args.json_out, pretty(report)),
    ]
    out_paths = [p for p, _ in outputs if p is not None]
    distinct(*out_paths)
    in_resolved = {p.resolve() for p in inputs if p is not None}
    require(
        all(p.resolve() not in in_resolved for p in out_paths),
        "Choose distinct input and output paths",
    )
    files = {p: content for p, content in outputs if p}
    if files:
        publish(files)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))


def md(value):
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(value))
    value = (
        " ".join(cleaned.split())
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return re.sub(r"([\\|*_\x60\[\]])", r"\\\1", value)


def restricted(value, terms):
    import unicodedata
    from html import unescape

    value = unicodedata.normalize("NFKC", unescape(unquote(value))).casefold()
    return any(unicodedata.normalize("NFKC", t).casefold() in value for t in terms)


def redact(value, terms):
    if not terms:
        return value
    if isinstance(value, str):
        return "[redacted]" if restricted(value, terms) else value
    if isinstance(value, dict):
        # Preserve schema keys even when a term happens to match a field name.
        return {
            (
                redact(k, terms)
                if k.lower().startswith(("https://", "http://"))
                else k
            ): redact(v, terms)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v, terms) for v in value]
    return value
