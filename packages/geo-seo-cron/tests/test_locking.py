import io
import json
import os
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from parapro_aeo_langgraph import cli, locking

CONFIG = Path(__file__).resolve().parents[1] / "examples/run_config.json"


class LockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.lock = self.out / ".aeo-cron.lock"
        self.args = ["--config", str(CONFIG), "--out-dir", str(self.out)]
        self.owner = {
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "created_utc": "2000-01-01T00:00:00Z",
        }

    def invoke(self, expected, *flags):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(
                cli.main(self.args + list(flags)), expected, err.getvalue()
            )
        return err.getvalue()

    def test_metadata_and_live_owner_never_stolen(self):
        with cli._dir_lock(self.out):
            data = self.lock.read_bytes()
            meta = json.loads(data)
            self.assertEqual(set(meta), set(self.owner))
            self.assertEqual(meta["pid"], os.getpid())
            self.assertEqual(meta["hostname"], socket.gethostname())
            created = datetime.fromisoformat(meta["created_utc"])
            self.assertEqual(created.utcoffset(), timedelta(0))
            self.assertLessEqual(created, datetime.now(UTC))
            self.assertIn("lock file", self.invoke(1, "--force-stale-lock"))
            self.assertEqual(self.lock.read_bytes(), data)
        self.assertFalse(self.lock.exists())

    def test_crashed_process_needs_explicit_recovery(self):
        # Abrupt process exit skips the context manager's cleanup on both OSes.
        with subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                "import os, sys\nfrom pathlib import Path\n"
                "from parapro_aeo_langgraph.locking import dir_lock\n"
                "with dir_lock(Path(sys.argv[1])): os._exit(23)",
                str(self.out),
            ],
            stderr=subprocess.PIPE,
        ) as child:
            _, err = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 23, err)
            # Keep the supervisor's process handle open throughout recovery.
            old = self.lock.read_bytes()
            self.invoke(1)
            self.invoke(0, "--dry-run", "--force-stale-lock")
            self.assertEqual(self.lock.read_bytes(), old)
            self.assertEqual(list(self.out.iterdir()), [self.lock])
            self.invoke(0, "--force-stale-lock")
        self.assertFalse(self.lock.exists())
        self.assertTrue((self.out / "2026-W50.json").is_file())

    def test_refuse_ambiguous_locks_even_with_force(self):
        samples = [
            b"",
            b"{",
            b"99999\n",
            b"[]",
            b"\xff",
            b"x" * 4097,
            b'{"pid":2,"pid":3,"hostname":"x","created_utc":"2000-01-01T00:00:00Z"}',
        ]
        samples.extend(
            json.dumps(self.owner | change).encode()
            for change in (
                {"pid": True},
                {"pid": -1},
                {"pid": 0},
                {"pid": 2**48},
                {"hostname": "other.invalid"},
                {"created_utc": "yesterday"},
                {"created_utc": "2000-01-01"},
                {"created_utc": "9999-01-01T00:00:00Z"},
            )
        )
        with patch.object(locking, "_pid_gone", return_value=True) as probe:
            for sample in samples:
                with self.subTest(sample=sample[:32]):
                    self.lock.write_bytes(sample)
                    self.invoke(1, "--force-stale-lock")
                    self.assertEqual(self.lock.read_bytes(), sample)
            probe.assert_not_called()

    def test_force_refuses_linked_lock(self):
        other = self.out / "other"
        data = json.dumps(self.owner).encode()
        other.write_bytes(data)
        self.lock.hardlink_to(other)
        with patch.object(locking, "_pid_gone", return_value=True):
            self.invoke(1, "--force-stale-lock")
            self.assertEqual(other.read_bytes(), data)
            self.assertTrue(self.lock.samefile(other))
            if os.name != "nt":
                self.lock.unlink()
                self.lock.symlink_to(other)
                self.invoke(1, "--force-stale-lock")
                self.assertTrue(self.lock.is_symlink())
                self.assertEqual(other.read_bytes(), data)

    def test_parallel_recovery_cannot_take_same_lock(self):
        self.lock.write_text(json.dumps(self.owner), encoding="utf-8")
        with patch.object(locking, "_pid_gone", return_value=True):
            fd = locking._open_stale(self.lock)
            self.assertIsNotNone(fd)
            try:
                self.invoke(1, "--force-stale-lock")
            finally:
                os.close(fd)
            with cli._dir_lock(self.out, force_stale_lock=True):
                self.assertNotEqual(json.loads(self.lock.read_bytes()), self.owner)
        self.assertFalse(self.lock.exists())

    def test_release_leaves_replacement_alone(self):
        for replace in (True, False):
            with self.subTest(replace=replace), cli._dir_lock(self.out):
                if replace:
                    self.lock.unlink()
                self.lock.write_bytes(b"another owner")
            self.assertEqual(self.lock.read_bytes(), b"another owner")
            self.lock.unlink()

    def test_release_during_a_competing_recovery_probe(self):
        with ExitStack() as probe, cli._dir_lock(self.out):
            # Keep the inspector's descriptor open through the owner's release.
            fd = locking._recovery_fd(self.lock)
            self.assertIsNotNone(fd)
            probe.callback(os.close, fd)
        self.assertFalse(self.lock.exists())

    def test_timeout_is_bounded_and_can_wait_for_release(self):
        self.lock.write_bytes(b"held")
        with (
            patch.object(locking.time, "monotonic", side_effect=[0, 0, 0.05]),
            patch.object(locking.time, "sleep") as sleep,
            self.assertRaisesRegex(OSError, "lock file"),
            cli._dir_lock(self.out, lock_timeout=0.05),
        ):
            self.fail("lock must time out")
        sleep.assert_called_once_with(0.05)
        with patch.object(
            locking.time, "sleep", side_effect=lambda _: self.lock.unlink()
        ) as sleep:
            self.invoke(0, "--lock-timeout", "1")
        sleep.assert_called_once()
        self.assertFalse(self.lock.exists())

    def test_invalid_timeouts_rejected_before_writes(self):
        for value in ("-1", "nan", "inf", "3600.01"):
            with self.subTest(value=value):
                self.assertIn("--lock-timeout", self.invoke(2, "--lock-timeout", value))
                self.assertEqual(list(self.out.iterdir()), [])
