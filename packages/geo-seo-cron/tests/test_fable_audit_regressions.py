"""Regression tests for Fable 5.2 audit findings in geo-seo-cron (N3, N4)."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo_langgraph import cli, collect


class FableAuditCronRegressions(unittest.TestCase):
    def test_n3_invalid_max_budget_usd_exits_2_cleanly_without_traceback(self) -> None:
        for bad_val in ("abc", "not-a-number"):
            with self.subTest(target="cli", val=bad_val):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as ctx:
                        cli.main(["--config", "cfg.json", "--out-dir", "out", "--max-budget-usd", bad_val])
                self.assertEqual(ctx.exception.code, 2)
                self.assertNotIn("Traceback", stderr.getvalue())

            with self.subTest(target="collect", val=bad_val):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as ctx:
                        collect.main(
                            [
                                "--monitor-id",
                                "m",
                                "--week",
                                "2026-W50",
                                "--lint-json",
                                "lint.json",
                                "--out",
                                "out.json",
                                "--max-budget-usd",
                                bad_val,
                            ]
                        )
                self.assertEqual(ctx.exception.code, 2)
                self.assertNotIn("Traceback", stderr.getvalue())

    def test_n4_rejects_junction_or_linked_out_dir_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_dir = tmp_path / "real_out"
            target_dir.mkdir()
            example_cfg = Path(__file__).resolve().parents[1] / "examples" / "run_config.json"
            cfg_path = tmp_path / "run_config.json"
            cfg_path.write_text(example_cfg.read_text(encoding="utf-8"), encoding="utf-8")

            # 1. Mocked junction check works cross-platform
            with patch.object(cli, "_is_linked", return_value=True):
                with self.assertRaises(ValueError) as ctx:
                    cli.execute(cfg_path, target_dir)
                self.assertIn("linked", str(ctx.exception).lower())
            self.assertEqual(list(target_dir.iterdir()), [])

            # 2. On Windows, also verify against a real NTFS directory junction
            if sys.platform == "win32":
                junc_dir = tmp_path / "junc_out"
                proc = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(junc_dir), str(target_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode == 0 and junc_dir.exists():
                    try:
                        self.assertTrue(cli._is_linked(junc_dir))
                        with self.assertRaises(ValueError):
                            cli.execute(cfg_path, junc_dir)
                        self.assertEqual(list(target_dir.iterdir()), [])
                    finally:
                        os.rmdir(junc_dir)


if __name__ == "__main__":
    unittest.main()
