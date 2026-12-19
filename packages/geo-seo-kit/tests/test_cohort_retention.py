"""Cohort timing, privacy, retention denominators and history writes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from inspect import signature
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from parapro_aeo import cohort_retention as cohort
from parapro_aeo import common
from parapro_aeo.contract_validator import validate_artifact


def event(n=1, **values):
    return dict(
        {"user_id_hash": f"abcdefab{n:08x}", "engine": "chatgpt", "first_touch_ts": "2026-01-01"}, **values
    )


class CohortRetentionTests(unittest.TestCase):
    def test_raw_timestamps_strict_before_normalization(self):
        for bad in (
            "2026-01-10T00:00:00+00:99",
            "2026-01-10T00:00:00-00:60",
            "2026-01-10 00:00:00Z",
            "0001-01-01T00:00:00+01:00",
            "9999-12-31T23:59:59-23:59",
            "2026-01-10T00:00:00+24:00",
            "2026-01-10T00:00:00",
            "2026-02-29",
            " 2026-01-10",
        ):
            for key in ("reference_date", "first_touch_ts", "signup_ts", "paid_ts", "last_active_ts"):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    cohort.analyze_cohort_retention_mcp(
                        events=[event() if key == "reference_date" else event(**{key: bad})],
                        reference_date=bad if key == "reference_date" else "2026-01-31",
                    )

    def test_censoring_funnel_revenue_and_future_activity(self):
        rows = [
            event(last_active_ts="2026-01-31", signup_ts="2026-01-01", paid_ts="2026-01-02", revenue_usd=30),
            event(
                2,
                first_touch_ts="2026-01-24",
                last_active_ts="2026-02-01",
                paid_ts="2026-02-01",
                revenue_usd=100,
            ),
            event(3, engine="direct", first_touch_ts="2026-01-25", paid_ts="2026-01-25"),
            event(4, first_touch_ts="2026-02-01"),
        ]
        report = cohort.compute_cohort_metrics(rows, reference_date="2026-01-31")
        validate_artifact("cohort-retention", report)
        for block in [report["overall"], report["ai_engines_combined"], *report["engines"].values()]:
            self.assertLessEqual(block["d30_eligible_users"], block["d7_eligible_users"])
            self.assertLessEqual(block["d7_eligible_users"], block["users"])
        metrics = report["overall"]
        self.assertEqual(
            [metrics[k] for k in ("users", "d7_eligible_users", "d30_eligible_users")], [3, 2, 1]
        )
        self.assertEqual(metrics["d7_retention_pct"], 50)
        self.assertEqual(metrics["d30_retention_pct"], 100)
        self.assertEqual(metrics["direct_paid_users"], 1)
        self.assertEqual(metrics["arpu_usd"], 10)
        self.assertEqual(metrics["post_reference_revenue_excluded_usd"], 100)
        self.assertEqual(report["future_first_touch_excluded"], 1)
        self.assertNotIn("user_id_hash", json.dumps(report))

    def test_impossible_eligibility_even_when_censored_counts_reconcile(self):
        report = cohort.compute_cohort_metrics(
            [event(first_touch_ts="2026-01-31")], reference_date="2026-01-31"
        )
        for key in ("overall", "ai_engines_combined"):
            report[key].update(d30_eligible_users=1, d30_right_censored_excluded=0, d30_retention_pct=0)
        report["engines"]["chatgpt"].update(report["overall"])
        report["d30_retention_by_engine"]["chatgpt"] = 0
        with self.assertRaisesRegex(ValueError, "d30_eligible"):
            validate_artifact("cohort-retention", report)

    def test_duplicates_and_invalid_identifiers_never_echo(self):
        for uid in ("abcdefab12345678", "uid_abcde12345ff", "550e8400-e29b-41d4-a716-446655440000"):
            self.assertEqual(cohort.validate_opaque_user_id(uid.upper()), uid)
            with self.assertRaisesRegex(ValueError, "Duplicate") as caught:
                cohort.compute_cohort_metrics(
                    [event(user_id_hash=uid), event(user_id_hash=uid.upper())], reference_date="2026-01-31"
                )
            self.assertNotIn(uid, str(caught.exception).lower())
        for uid in ("visitor@example.com", "1234567890123456", "uid_5551234567ab", "readable_name"):
            with self.assertRaises(ValueError) as caught:
                cohort.compute_cohort_metrics([event(user_id_hash=uid)], reference_date="2026-01-31")
            self.assertNotIn(uid, str(caught.exception))

    def test_mcp_schema_and_timeout(self):
        handler = cohort.analyze_cohort_retention_mcp
        params = signature(handler).parameters
        self.assertEqual(set(params), set(cohort.MCP_ANALYZE_COHORT_RETENTION_INPUT_SCHEMA["properties"]))
        self.assertEqual(params["timeout_seconds"].default, 10.0)
        for value in (0.049, 30.1, True, float("nan"), None):
            with self.assertRaises(ValueError):
                handler(events=[event()], reference_date="2026-01-31", timeout_seconds=value)
        for value in (0.05, 30.0):
            report = handler(
                events=[event()], reference_date="2026-01-01T02:00:00+02:00", timeout_seconds=value
            )
            self.assertEqual(report["included_users"], 1)
            self.assertEqual(report["reference_exclusive_utc"], "2026-01-01T00:00:00.000001Z")
        with self.assertRaises(common.DeadlineExceededError):
            cohort.compute_cohort_metrics(
                [event()], reference_date="2026-01-31", budget=common.DeadlineBudget(0, 1)
            )

    def test_cli_history_and_cooperating_writers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            events = Path(tmp) / "events.jsonl"
            events.write_text(json.dumps(event()), encoding="utf-8")
            parser = argparse.ArgumentParser()
            cohort.configure(parser)
            args = parser.parse_args(
                [
                    "analyze",
                    "--brand",
                    "Example",
                    "--reference-date",
                    "2026-01-31",
                    "--events",
                    str(events),
                    "--sidecar-out",
                    str(path),
                ]
            )
            with redirect_stdout(StringIO()) as stdout:
                self.assertEqual(cohort.run(args), 0)
            report = json.loads(stdout.getvalue())
            validate_artifact("cohort-retention", report)

            def write_entry(n):
                cohort.create_or_update_cohort_sidecar(
                    path, snapshot_date="2026-01-31", brand=f"Example {n}", cohort_report=report
                )

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(write_entry, range(8)))
            write_entry(1)
            doc = common.read_json(path)
            validate_artifact("cohort-history", doc)
            self.assertEqual(len(doc["entries"]), 9)
            self.assertTrue(path.with_suffix(".json.lock").exists())
            with self.assertRaises(ValueError):
                cohort.create_or_update_cohort_sidecar(
                    path,
                    snapshot_date="2026-01-31",
                    brand="Example",
                    cohort_report=report,
                    visibility_ledger_path=path,
                )
