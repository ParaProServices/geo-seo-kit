"""Three-window non-brand decay and report contract regressions."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from parapro_aeo import content_decay as decay
from parapro_aeo.contract_validator import validate_artifact


REF = "2026-04-03"
URL = "https://example.com/guide"


def windows(counts=(100, 0, 0), modified=None):
    return [
        {
            "window_start": f"2026-03-{start:02d}",
            "window_end": f"2026-03-{start + 9:02d}",
            "window_days": 10,
            "finalized": True,
            "brand_filter_mode": "preclassified_verified",
            "classifier_id": "v1",
            "records": [{"url": URL, "non_brand_clicks": clicks, "date_modified": modified}],
        }
        for start, clicks in zip((1, 11, 21), counts)
    ]


class DecayTests(unittest.TestCase):
    def test_zero_collapse_and_stale_enrichment_only(self):
        for counts, status in (
            ((100, 0, 0), "decaying"),
            ((100, 0, 5), "recovered_blip"),
            ((100, 85, 85), "healthy"),
            ((100, None, 0), "insufficient_data"),
            ((100, 80, 50), "decaying"),
            ((5, 0, 0), "insufficient_baseline"),
        ):
            with self.subTest(counts=counts):
                report = decay.audit_content_decay(windows(counts, "2025-01-01"), reference_date=REF)
                validate_artifact("content-decay", report)
                (item,) = report["all_items"]
                self.assertEqual(item["status"], status)
                self.assertEqual(item["staleness_multiplier"], 1.5 if status == "decaying" else 1)
                self.assertEqual(report["flagged"], [item] if status == "decaying" else [])
        report = decay.audit_content_decay(windows(), reference_date=REF, crawl_metadata={URL: REF})
        self.assertEqual(report["flagged"][0]["staleness_multiplier"], 1)
        missing = windows()
        missing[1]["records"] = []
        report = decay.audit_content_decay(missing, reference_date=REF)
        self.assertEqual(report["all_items"][0]["status"], "insufficient_data")

    def test_window_cardinality_duration_overlap_lag_and_provenance(self):
        invalid = [windows()[:2]]
        for changes in (
            {"window_start": "2026-03-10", "window_end": "2026-03-19"},
            {"window_days": 9, "window_end": "2026-03-19"},
            {"window_days": 9},
            {"finalized": False},
            {"classifier_id": ""},
        ):
            data = windows()
            data[1].update(changes)
            invalid.append(data)
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                decay.audit_content_decay(data, reference_date=REF)
        for ref in ("2026-03-29", "2026-04-01"):
            with self.assertRaises(ValueError):
                decay.audit_content_decay(windows(), reference_date=ref)
        with self.assertRaises(ValueError):
            decay.audit_content_decay(windows(modified="2025-01-01T00:00:00Z"), reference_date=REF)

    def test_provenance_drift(self):
        for mismatch in ("classifier_id", "brand_filter_mode", "brand_regex"):
            data = windows()
            if mismatch == "classifier_id":
                data[1]["classifier_id"] = "v2"
            else:
                for win in data if mismatch == "brand_regex" else data[1:2]:
                    win.update(brand_filter_mode="brand_regex", brand_regex="Example", classifier_id=None)
                    win["records"] = [{"url": URL, "query": "guide", "clicks": 10}]
                data[1]["brand_regex"] = "Different"
            report = decay.audit_content_decay(data, reference_date=REF)
            self.assertFalse(report["windows_comparable"])
            self.assertEqual(report["flagged"], [])
            self.assertEqual(report["all_items"][0]["status"], "incomparable_windows")
            self.assertTrue(report["warnings"])
            report["windows_comparable"] = True
            with self.assertRaises(ValueError):
                validate_artifact("content-decay", report)

    def test_report_window_integrity(self):
        valid = decay.audit_content_decay(windows(), reference_date=REF)
        for change in (
            lambda r: r["windows"].pop(),
            lambda r: r["windows"].reverse(),
            lambda r: r["windows"][0].update(window_days=9),
            lambda r: r["windows"][1].update(classifier_id="v2"),
            lambda r: r["all_items"][0]["evaluated_windows"].reverse(),
        ):
            report = deepcopy(valid)
            change(report)
            with self.assertRaises(ValueError):
                validate_artifact("content-decay", report)

    def test_cli_from_archive(self):
        parser = argparse.ArgumentParser()
        decay.configure(parser)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "archive.json"
            out = Path(tmp) / "report.json"
            fixtures = Path(__file__).parent / "fixtures" / "v060_contract_samples.json"
            samples = json.loads(fixtures.read_text(encoding="utf-8"))["samples"]
            payload = next(s["payload"] for s in samples if s["label"] == "gsc-page-archive-partial")
            archive.write_text(json.dumps(payload), encoding="utf-8")
            args = parser.parse_args(
                ["--archive", str(archive), "--reference-date", "2026-12-31", "--out", str(out)]
            )
            self.assertEqual(decay.run(args), 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["schema"], decay.DECAY_REPORT_SCHEMA)
            self.assertEqual(report["summary"]["incomplete_window_count"], 1)
