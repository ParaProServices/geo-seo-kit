"""Unit tests for v0.6.0 shared primitives in parapro_aeo.common."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

from parapro_aeo import common


class DeadlineBudgetTests(unittest.TestCase):
    def test_exact_constants(self) -> None:
        self.assertEqual(common.MIN_DEADLINE_S, 0.05)
        self.assertEqual(common.MAX_DEADLINE_S, 30.0)
        self.assertEqual(common.DEFAULT_DEADLINE_S, 10.0)
        self.assertTrue(issubclass(common.DeadlineExceededError, TimeoutError))

    def test_from_seconds_accepts_exact_bounds_and_default(self) -> None:
        default_budget = common.DeadlineBudget.from_seconds()
        self.assertEqual(default_budget.total_seconds, 10.0)
        self.assertGreater(default_budget.remaining(), 0.0)

        low = common.DeadlineBudget.from_seconds(0.05)
        self.assertEqual(low.total_seconds, 0.05)

        high = common.DeadlineBudget.from_seconds(30.0)
        self.assertEqual(high.total_seconds, 30.0)

        int_val = common.DeadlineBudget.from_seconds(2)
        self.assertEqual(int_val.total_seconds, 2.0)

    def test_from_seconds_rejects_out_of_bounds_bool_and_non_finite(self) -> None:
        bad_values = [
            0.049,
            30.001,
            0.0,
            -1.0,
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "10.0",
            None,
        ]
        for bad in bad_values:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    common.DeadlineBudget.from_seconds(bad)  # type: ignore[arg-type]

    def test_check_raises_deadline_exceeded_on_expiry(self) -> None:
        expired = common.DeadlineBudget(deadline=time.monotonic() - 0.01, total_seconds=0.05)
        self.assertLessEqual(expired.remaining(), 0.0)
        with self.assertRaisesRegex(common.DeadlineExceededError, "AuditStep"):
            expired.check("AuditStep")

        short = common.DeadlineBudget.from_seconds(0.05)
        self.assertGreater(short.check("ShortOp"), 0.0)
        self.assertLessEqual(short.capped_timeout(0.01, "ShortOp"), 0.01)
        time.sleep(0.07)
        with self.assertRaises(common.DeadlineExceededError):
            short.check("ShortOp")

    def test_dataclass_is_frozen_with_slots(self) -> None:
        budget = common.DeadlineBudget.from_seconds(1.0)
        with self.assertRaises(AttributeError):
            budget.total_seconds = 5.0  # type: ignore[misc]
        self.assertFalse(hasattr(budget, "__dict__"))


class LinkedPathDefenseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_is_linked_handles_nonexistent_and_fake_objects(self) -> None:
        nonexistent = self.root / "does-not-exist.json"
        self.assertFalse(common.is_linked(nonexistent))

        class FakePath:
            def is_symlink(self) -> bool:
                return False

        self.assertFalse(common.is_linked(FakePath()))

    def test_validate_no_linked_ancestors_accepts_clean_path(self) -> None:
        target = self.root / "nested" / "clean.json"
        checked = common.validate_no_linked_ancestors(target, role="output")
        self.assertEqual(checked, Path(os.path.abspath(os.fspath(target))))

    @unittest.skipUnless(sys.platform == "win32", "Windows junction test")
    def test_windows_junction_detected_and_rejected_before_mkdir(self) -> None:
        real_dir = self.root / "real_target"
        real_dir.mkdir()
        junction = self.root / "junc_dir"

        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(real_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"mklink /J failed: {proc.stdout} {proc.stderr}")

        def _cleanup_junction() -> None:
            if junction.exists() or common.is_linked(junction):
                try:
                    os.rmdir(junction)
                except OSError:
                    pass

        self.addCleanup(_cleanup_junction)

        # Verify direct reparse-point detection (works on both Python 3.11 and 3.12+)
        self.assertTrue(common.is_linked(junction))
        st = os.lstat(junction)
        self.assertTrue(bool(getattr(st, "st_file_attributes", 0) & 0x400))

        # Direct junction path rejected
        with self.assertRaisesRegex(ValueError, "Refusing linked output path"):
            common.validate_no_linked_ancestors(junction, role="output")

        # Nested non-existent path through junction rejected BEFORE creating dirs
        nested_through_junction = junction / "new_sub" / "state.json"
        with self.assertRaisesRegex(ValueError, "Refusing linked output directory/ancestor"):
            common.validate_no_linked_ancestors(nested_through_junction, role="output")
        with self.assertRaisesRegex(ValueError, "Refusing linked output directory/ancestor"):
            common.locked_atomic_json_update(
                nested_through_junction, lambda _doc: {"ok": True}
            )
        self.assertFalse((real_dir / "new_sub").exists())

    @unittest.skipIf(os.name == "nt", "POSIX symlink test")
    def test_posix_symlink_detected_and_rejected_before_mkdir(self) -> None:
        real_dir = self.root / "real_target"
        real_dir.mkdir()
        sym_dir = self.root / "sym_dir"
        os.symlink(real_dir, sym_dir)

        self.assertTrue(common.is_linked(sym_dir))
        with self.assertRaisesRegex(ValueError, "Refusing linked output path"):
            common.validate_no_linked_ancestors(sym_dir, role="output")

        nested = sym_dir / "new_sub" / "state.json"
        with self.assertRaisesRegex(ValueError, "Refusing linked output directory/ancestor"):
            common.validate_no_linked_ancestors(nested, role="output")
        with self.assertRaisesRegex(ValueError, "Refusing linked output directory/ancestor"):
            common.locked_atomic_json_update(nested, lambda _doc: {"ok": True})
        self.assertFalse((real_dir / "new_sub").exists())


class LockedAtomicJsonUpdateTests(unittest.TestCase):
    def test_replace_rechecks_snapshot_after_backoff(self) -> None:
        target = self.root / "archive.json"
        target.write_bytes(b"{}")
        with patch.object(common.os, "replace", side_effect=PermissionError()), \
                patch.object(common.time, "sleep", side_effect=lambda _: target.write_bytes(b'{"other":1}')):
            with self.assertRaises(common.ConcurrentModificationError):
                common.locked_atomic_json_update(target, lambda _: {"new": True})
        self.assertEqual(target.read_bytes(), b'{"other":1}')

    def test_replace_retries_transient_windows_errors(self) -> None:
        target = self.root / "archive.json"
        replace = os.replace
        for code in (None, 5, 32):
            error = PermissionError() if code is None else OSError()
            if code is not None:
                error.winerror = code
            with self.subTest(code=code), patch.object(common.time, "sleep") as sleep:
                def busy_then_free(src, dst):
                    if sleep.call_count < 25:
                        raise error
                    replace(src, dst)

                with patch.object(common.os, "replace", side_effect=busy_then_free):
                    common.locked_atomic_json_update(target, lambda _: {"code": code})
                self.assertEqual(json.loads(target.read_bytes()), {"code": code})
                delays = [call.args[0] for call in sleep.call_args_list]
                self.assertEqual(len(delays), 25)
                self.assertAlmostEqual(sum(delays), 1.2, delta=0.1)
                self.assertEqual(delays[:3], [delays[0], delays[0] * 2, delays[0] * 4])
                self.assertEqual(delays[-1], delays[-2])

    def test_replace_exhaustion_and_unrelated_errors_preserve_target(self) -> None:
        target = self.root / "archive.json"
        target.write_bytes(b"{}")
        for error, retries in ((PermissionError(), 25), (OSError("disk full"), 0)):
            with self.subTest(error=error), patch.object(common.time, "sleep") as sleep:
                with patch.object(common.os, "replace", side_effect=error) as replace:
                    with self.assertRaises(type(error)):
                        common.locked_atomic_json_update(target, lambda _: {"new": True})
                self.assertEqual(replace.call_count, retries + 1)
                self.assertEqual(sleep.call_count, retries)
                self.assertEqual(target.read_bytes(), b"{}")
                self.assertEqual(list(self.root.glob("*.tmp")), [])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_creates_and_updates_with_byte_exact_pretty_formatting(self) -> None:
        target = self.root / "sub" / "archive.json"
        payload = {"site": "https://example.com", "label": "café — résumé", "count": 1}

        result = common.locked_atomic_json_update(target, lambda doc: payload if doc is None else doc)
        self.assertEqual(result, payload)

        raw = target.read_bytes()
        expected = common.pretty(payload).encode("utf-8")
        self.assertEqual(raw, expected)
        self.assertTrue(raw.endswith(b"\n"))

        # Lock file is never unlinked and holds valid diagnostic metadata
        lock_file = target.parent / f"{target.name}.lock"
        self.assertTrue(lock_file.is_file())
        meta = json.loads(lock_file.read_text(encoding="utf-8"))
        self.assertEqual(meta["pid"], os.getpid())
        self.assertIn("token", meta)

        # Rejects non-finite floats (allow_nan=False via common.pretty)
        with self.assertRaises(ValueError):
            common.locked_atomic_json_update(target, lambda _doc: {"bad": float("nan")})
        # Original file remains intact
        self.assertEqual(target.read_bytes(), expected)

    def test_missing_ok_false_raises_file_not_found(self) -> None:
        target = self.root / "missing.json"
        with self.assertRaises(FileNotFoundError):
            common.locked_atomic_json_update(
                target,
                lambda doc: {"seen": doc},
                missing_ok=False,
            )
        self.assertFalse(target.exists())

    def test_rejects_trailing_dot_and_space_aliases(self) -> None:
        for bad_name in ("archive.json.", "archive.json ", "archive.json..", "archive.json  "):
            with self.subTest(bad_name=bad_name):
                bad_path = str(self.root / bad_name)
                with self.assertRaisesRegex(ValueError, "trailing dot or space"):
                    common.locked_atomic_json_update(bad_path, lambda _doc: {"ok": True})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_enforces_max_bytes_on_write_and_read(self) -> None:
        target = self.root / "capped.json"
        with self.assertRaisesRegex(ValueError, "exceeds size limit"):
            common.locked_atomic_json_update(
                target,
                lambda _doc: {"blob": "x" * 200},
                max_bytes=64,
            )
        self.assertFalse(target.exists())

        target.write_text(common.pretty({"blob": "x" * 200}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "exceeds size limit"):
            common.locked_atomic_json_update(
                target,
                lambda doc: doc or {},
                max_bytes=64,
            )

    def test_thread_contention_serializes_with_zero_lost_updates(self) -> None:
        target = self.root / "counter.json"
        thread_count = 8
        increments_per_thread = 10
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                for _ in range(increments_per_thread):
                    common.locked_atomic_json_update(
                        target,
                        lambda doc: {"count": (doc["count"] if doc else 0) + 1},
                        lock_timeout_s=5.0,
                    )
            except BaseException as exc:  # pragma: no cover - captured for assertion
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(thread_count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        final_doc = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(final_doc["count"], thread_count * increments_per_thread)
        # Zero leftover temp files
        tmp_leftovers = [p for p in self.root.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(tmp_leftovers, [])

    def test_in_process_lock_timeout_raises_lock_acquisition_error(self) -> None:
        target = self.root / "busy.json"
        entered = threading.Event()
        release = threading.Event()
        holder_errors: list[BaseException] = []

        def holder() -> None:
            try:
                def slow_updater(_doc):
                    entered.set()
                    release.wait(timeout=5.0)
                    return {"owner": "holder"}

                common.locked_atomic_json_update(target, slow_updater, lock_timeout_s=5.0)
            except BaseException as exc:  # pragma: no cover
                holder_errors.append(exc)

        t = threading.Thread(target=holder)
        t.start()
        self.assertTrue(entered.wait(timeout=3.0))
        try:
            with self.assertRaises(common.LockAcquisitionError):
                common.locked_atomic_json_update(
                    target,
                    lambda _doc: {"owner": "contender"},
                    lock_timeout_s=0.1,
                )
        finally:
            release.set()
            t.join(timeout=5.0)

        self.assertEqual(holder_errors, [])
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"owner": "holder"})

    def test_cross_process_os_kernel_lock_contention(self) -> None:
        """Verify real OS kernel lock contention (msvcrt.locking on Windows / fcntl.flock on POSIX)."""
        target = self.root / "cross_proc.json"
        lock_path = self.root / "cross_proc.json.lock"

        helper = textwrap.dedent(
            """
            import os, sys
            if os.name == "nt":
                import msvcrt
            else:
                import fcntl
            lock_path = sys.argv[1]
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b'{"pid": 999999, "token": "child"}\\n')
            os.fsync(fd)
            print("LOCKED", flush=True)
            sys.stdin.read()
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            """
        )

        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", helper, str(lock_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            ready = proc.stdout.readline().strip()
            if ready != "LOCKED":
                err = proc.stderr.read() if proc.stderr else ""
                self.fail(f"Child failed (ready={ready!r}): {err}")

            with self.assertRaises(common.LockAcquisitionError):
                common.locked_atomic_json_update(
                    target,
                    lambda _doc: {"should": "timeout"},
                    lock_timeout_s=0.15,
                )
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                proc.wait(timeout=5.0)
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

        # Once the child releases the kernel lock, update succeeds immediately
        updated = common.locked_atomic_json_update(
            target,
            lambda _doc: {"recovered": True},
            lock_timeout_s=2.0,
        )
        self.assertEqual(updated, {"recovered": True})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"recovered": True})

    def test_cas_detects_out_of_band_modification(self) -> None:
        target = self.root / "cas.json"
        common.locked_atomic_json_update(target, lambda _doc: {"version": 1})

        def rogue_during_update(doc):
            self.assertEqual(doc, {"version": 1})
            # Simulate an uncooperative external writer modifying target mid-update
            target.write_text(common.pretty({"version": 99, "external": True}), encoding="utf-8")
            return {"version": 2}

        with self.assertRaises(common.ConcurrentModificationError):
            common.locked_atomic_json_update(target, rogue_during_update)

        # External write was NOT clobbered, and temp files were cleaned up
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")),
            {"version": 99, "external": True},
        )
        tmp_leftovers = [p for p in self.root.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(tmp_leftovers, [])

    def test_cas_detects_out_of_band_creation_of_missing_file(self) -> None:
        target = self.root / "cas_new.json"

        def rogue_create(doc):
            self.assertIsNone(doc)
            target.write_text(common.pretty({"created_externally": True}), encoding="utf-8")
            return {"mine": True}

        with self.assertRaises(common.ConcurrentModificationError):
            common.locked_atomic_json_update(target, rogue_create)

        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")),
            {"created_externally": True},
        )


if __name__ == "__main__":
    unittest.main()
