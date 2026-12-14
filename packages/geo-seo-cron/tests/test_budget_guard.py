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


if __name__ == "__main__":
    unittest.main()
