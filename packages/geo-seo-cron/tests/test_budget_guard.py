"""Tests for USD budget cap and --dry-run fail-closed guard in geo-seo-cron."""

import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo_langgraph import cli, collect


class CronBudgetAndDryRunTests(unittest.TestCase):
    def test_collect_max_budget_usd_and_conflict_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            lint_p = Path(td) / "lint.json"
            lint_p.write_text(
                json.dumps(
                    {
                        "pages": [
                            {
                                "url": "https://example.invalid/",
                                "title": "Home",
                                "description": "Summary",
                                "text": "Public facts.",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            out_p = Path(td) / "cfg.json"
            rc = collect.main(
                [
                    "--monitor-id",
                    "m1",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_p),
                    "--max-budget-usd",
                    "0.25",
                    "--out",
                    str(out_p),
                ]
            )
            self.assertEqual(rc, 0)
            cfg = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(cfg["max_cost_micros"], 250_000)

            # Mutually exclusive flags must fail cleanly with code 2
            rc_bad = collect.main(
                [
                    "--monitor-id",
                    "m1",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_p),
                    "--max-budget-usd",
                    "0.25",
                    "--max-cost-micros",
                    "100",
                    "--out",
                    str(out_p),
                ]
            )
            self.assertEqual(rc_bad, 2)

    def test_cli_dry_run_and_invocation_budget_ceiling(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "run_config.json"
            cfg_p.write_text(
                json.dumps(
                    {
                        "monitor_id": "m2",
                        "week": "2026-W50",
                        "run_id": "m2-2026-W50",
                        "pages": [
                            {
                                "url": "https://example.invalid/",
                                "title": "Home",
                                "description": "Summary",
                                "text": "Clean text.",
                                "claims": {},
                            }
                        ],
                        "expected_claims": {},
                        "mentions": 1,
                        "total_mentions": 1,
                        "max_steps": 5,
                        "step_cost_micros": 100_000,
                        "max_cost_micros": 1_000_000,
                        "proposed_actions": [],
                    }
                ),
                encoding="utf-8",
            )
            out_dir = Path(td) / "history"
            # Dry-run with sufficient budget passes and writes zero files
            rc_dry = cli.main(["--config", str(cfg_p), "--out-dir", str(out_dir), "--dry-run"])
            self.assertEqual(rc_dry, 0)
            self.assertFalse(out_dir.exists())

            # Invocation-time --max-budget-usd ceiling forces budget exhaustion (exit 4)
            rc_cap = cli.main(
                [
                    "--config",
                    str(cfg_p),
                    "--out-dir",
                    str(out_dir),
                    "--max-budget-usd",
                    "0.15",
                    "--dry-run",
                ]
            )
            self.assertEqual(rc_cap, 4)
            self.assertFalse(out_dir.exists())

    def test_max_budget_usd_never_loosens_zero_config_cap_and_rejects_non_finite(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "zero_cap.json"
            cfg_p.write_text(
                json.dumps(
                    {
                        "monitor_id": "m3",
                        "week": "2026-W50",
                        "run_id": "m3-2026-W50",
                        "pages": [
                            {
                                "url": "https://example.invalid/",
                                "title": "Home",
                                "description": "Summary",
                                "text": "Clean text.",
                                "claims": {},
                            }
                        ],
                        "expected_claims": {},
                        "mentions": 1,
                        "total_mentions": 1,
                        "max_steps": 5,
                        "step_cost_micros": 100_000,
                        "max_cost_micros": 0,
                        "proposed_actions": [],
                    }
                ),
                encoding="utf-8",
            )
            out_dir = Path(td) / "history"
            # Explicit $0 config cap must stay $0 even when --max-budget-usd 1.0 is passed
            rc_zero = cli.main(
                [
                    "--config",
                    str(cfg_p),
                    "--out-dir",
                    str(out_dir),
                    "--max-budget-usd",
                    "1.0",
                    "--dry-run",
                ]
            )
            self.assertEqual(rc_zero, 4)

            # Non-finite --max-budget-usd must exit 2 cleanly (no uncaught OverflowError)
            for bad in ("inf", "nan", "-1"):
                with self.subTest(bad=bad):
                    rc_bad = cli.main(
                        [
                            "--config",
                            str(cfg_p),
                            "--out-dir",
                            str(out_dir),
                            "--max-budget-usd",
                            bad,
                            "--dry-run",
                        ]
                    )
                    self.assertEqual(rc_bad, 2)

            lint_p = Path(td) / "lint.json"
            lint_p.write_text(
                json.dumps([{"url": "https://example.invalid/", "title": "H", "description": "D", "text": "T"}]),
                encoding="utf-8",
            )
            for bad in ("inf", "nan"):
                with self.subTest(collect_bad=bad):
                    rc_cbad = collect.main(
                        [
                            "--monitor-id",
                            "m3",
                            "--week",
                            "2026-W50",
                            "--lint-json",
                            str(lint_p),
                            "--max-budget-usd",
                            bad,
                            "--out",
                            str(Path(td) / "out.json"),
                        ]
                    )
                    self.assertEqual(rc_cbad, 2)

    def test_m5_exact_decimal_budget_floor_never_rounds_up(self):
        from decimal import Decimal
        from parapro_aeo_langgraph.state import usd_to_micros_floor

        self.assertEqual(usd_to_micros_floor(Decimal("0.49999999999999999")), 499_999)
        self.assertEqual(usd_to_micros_floor("0.49999999999999999999999999999"), 499_999)

        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "five_stage.json"
            cfg_p.write_text(
                json.dumps(
                    {
                        "monitor_id": "m5",
                        "week": "2026-W50",
                        "run_id": "m5-2026-W50",
                        "pages": [
                            {
                                "url": "https://example.invalid/",
                                "title": "Home",
                                "description": "Summary",
                                "text": "Clean text.",
                                "claims": {},
                            }
                        ],
                        "expected_claims": {},
                        "mentions": 1,
                        "total_mentions": 1,
                        "max_steps": 5,
                        "step_cost_micros": 100_000,
                        "max_cost_micros": 1_000_000,
                        "proposed_actions": [],
                    }
                ),
                encoding="utf-8",
            )
            out_dir = Path(td) / "history"
            # 5 stages * 100_000 micros = 500_000 micros > 499_999 micros -> exit 4!
            rc_cli = cli.main(
                [
                    "--config",
                    str(cfg_p),
                    "--out-dir",
                    str(out_dir),
                    "--max-budget-usd",
                    "0.49999999999999999",
                    "--dry-run",
                ]
            )
            self.assertEqual(rc_cli, 4)

            lint_p = Path(td) / "lint.json"
            lint_p.write_text(
                json.dumps([{"url": "https://example.invalid/", "title": "H", "description": "D", "text": "T"}]),
                encoding="utf-8",
            )
            out_cfg = Path(td) / "collected.json"
            rc_col = collect.main(
                [
                    "--monitor-id",
                    "m5",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_p),
                    "--max-budget-usd",
                    "0.49999999999999999",
                    "--out",
                    str(out_cfg),
                ]
            )
            self.assertEqual(rc_col, 0)
            self.assertEqual(json.loads(out_cfg.read_text(encoding="utf-8"))["max_cost_micros"], 499_999)


if __name__ == "__main__":
    unittest.main()
