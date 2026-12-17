"""Unit tests for GSC Core-Update Delta Classifier in geo-seo-kit."""

import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from parapro_aeo.gsc_delta import (
    BUILTIN_SEARCH_UPDATES,
    classify_gsc_delta,
    load_gsc_delta_file,
    parse_gsc_delta_csv,
)
from parapro_aeo.network import Response as NetResponse

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_GSC_COMPARE_CSV = """Top pages,Last 7 days Clicks,Previous 7 days Clicks,Last 7 days Impressions,Previous 7 days Impressions,Last 7 days CTR,Previous 7 days CTR,Last 7 days Position,Previous 7 days Position
https://example.invalid/position-drop,120,300,2000,2500,6.0%,12.0%,8.4,4.2
https://example.invalid/demand-drop,80,150,700,1000,11.4%,15.0%,3.1,3.0
https://example.invalid/ctr-aio-drop,110,240,5100,5000,2.16%,4.8%,2.4,2.2
https://example.invalid/gain-page,420,260,6000,4500,7.0%,5.78%,2.1,3.5
https://example.invalid/flat-page,50,50,1000,1050,5.0%,4.76%,4.2,4.5
https://example.invalid/mixed-page,50,50,1500,1000,3.33%,5.0%,6.8,4.0
"""


class GscDeltaTests(unittest.TestCase):
    def test_csv_parsing_and_all_buckets(self):
        rows, inferred = parse_gsc_delta_csv(SAMPLE_GSC_COMPARE_CSV)
        self.assertEqual(len(rows), 6)
        self.assertEqual(inferred, {})

        report = classify_gsc_delta(rows, baseline_end="2026-12-01", compare_start="2026-12-02", compare_end="2026-12-16")
        self.assertTrue(report["ok"])
        by_url = {p["url"]: p for p in report["pages"]}
        self.assertEqual(by_url["https://example.invalid/position-drop"]["bucket"], "POSITION")
        self.assertEqual(by_url["https://example.invalid/demand-drop"]["bucket"], "DEMAND")
        self.assertEqual(by_url["https://example.invalid/ctr-aio-drop"]["bucket"], "CTR_AIO")
        self.assertEqual(by_url["https://example.invalid/gain-page"]["bucket"], "GAIN")
        self.assertEqual(by_url["https://example.invalid/flat-page"]["bucket"], "FLAT")
        self.assertEqual(by_url["https://example.invalid/mixed-page"]["bucket"], "MIXED")

        self.assertEqual(report["summary"]["bucket_counts"]["POSITION"], 1)
        self.assertEqual(report["summary"]["bucket_counts"]["DEMAND"], 1)
        self.assertEqual(report["summary"]["bucket_counts"]["CTR_AIO"], 1)
        self.assertEqual(report["summary"]["bucket_counts"]["GAIN"], 1)
        self.assertEqual(report["summary"]["bucket_counts"]["FLAT"], 1)
        self.assertEqual(report["summary"]["bucket_counts"]["MIXED"], 1)
        self.assertEqual(report["summary"]["dominant_loss_driver"], "POSITION")
        # Clean baseline_end 2026-12-01 (before Dec 2 Core) -> no baseline overlap warning
        self.assertEqual(report["warnings"], [])
        self.assertEqual(len(report["top_losing_pages"]), 3)
        self.assertEqual(report["top_losing_pages"][0]["url"], "https://example.invalid/position-drop")
        self.assertEqual(len(report["recommended_actions"]), 3)

    def test_dated_csv_headers_infer_windows_and_ignore_difference_columns(self):
        dated_csv = (
            "Page,Clicks (2026-12-03 - 2026-12-16),Clicks (2026-11-25 - 2026-12-01),Clicks Difference,"
            "Impressions (2026-12-03 - 2026-12-16),Impressions (2026-11-25 - 2026-12-01),"
            "Position (2026-12-03 - 2026-12-16),Position (2026-11-25 - 2026-12-01)\n"
            "https://example.invalid/guide,90,200,-110,4000,4100,2.5,2.3\n"
        )
        rows, inferred = parse_gsc_delta_csv(dated_csv)
        self.assertEqual(rows[0]["clicks_before"], 200)
        self.assertEqual(rows[0]["clicks_after"], 90)
        self.assertEqual(inferred["baseline_start"], "2026-11-25")
        self.assertEqual(inferred["baseline_end"], "2026-12-01")
        self.assertEqual(inferred["compare_start"], "2026-12-03")
        self.assertEqual(inferred["compare_end"], "2026-12-16")

    def test_json_parsing_and_exact_bucket_boundaries(self):
        rows = [
            # Exact +1.5 position drop -> POSITION
            {
                "url": "https://example.invalid/pos-boundary",
                "clicks_before": 100,
                "clicks_after": 80,
                "impressions_before": 1000,
                "impressions_after": 950,
                "position_before": 4.0,
                "position_after": 5.5,
            },
            # Position worsened by 1.4 (< 1.5) and impressions fell exactly 20% -> DEMAND
            {
                "url": "https://example.invalid/demand-boundary",
                "clicks_before": 100,
                "clicks_after": 80,
                "impressions_before": 1000,
                "impressions_after": 800,
                "position_before": 4.0,
                "position_after": 5.4,
            },
            # Position worsened by 1.4 (< 1.5) and impressions fell 19.9% (> -20%) -> CTR_AIO
            {
                "url": "https://example.invalid/aio-boundary",
                "clicks_before": 100,
                "clicks_after": 80,
                "impressions_before": 1000,
                "impressions_after": 801,
                "position_before": 4.0,
                "position_after": 5.4,
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "delta.json"
            p.write_text(json.dumps({"rows": rows, "baseline_end": "2026-12-01"}), encoding="utf-8")
            loaded_rows, meta = load_gsc_delta_file(p)
        self.assertEqual(meta["baseline_end"], "2026-12-01")
        rep = classify_gsc_delta(loaded_rows, baseline_end=meta["baseline_end"])
        by_url = {r["url"]: r["bucket"] for r in rep["pages"]}
        self.assertEqual(by_url["https://example.invalid/pos-boundary"], "POSITION")
        self.assertEqual(by_url["https://example.invalid/demand-boundary"], "DEMAND")
        self.assertEqual(by_url["https://example.invalid/aio-boundary"], "CTR_AIO")

    def test_baseline_overlap_warning_for_dec_2026_core_and_builtin_timeline(self):
        # Verify built-in timeline contains all 4 verified updates
        ids = {u["id"] for u in BUILTIN_SEARCH_UPDATES}
        self.assertEqual(ids, {"nov-2026-core", "dec-2026-core", "dec-2026-spam", "jan-2027-core"})

        rows = [
            {
                "url": "https://example.invalid/a",
                "clicks_before": 200,
                "clicks_after": 120,
                "impressions_before": 4000,
                "impressions_after": 4100,
                "position_before": 3.0,
                "position_after": 3.2,
            }
        ]
        # baseline_end = 2026-12-05 falls inside Dec 2026 Core Update (started 2026-12-02, rolling)
        rep = classify_gsc_delta(rows, baseline_start="2026-11-28", baseline_end="2026-12-05")
        warn_codes = [w["code"] for w in rep["warnings"]]
        self.assertIn("baseline_overlaps_update_window", warn_codes)
        dec_warns = [w for w in rep["warnings"] if w.get("update_id") == "dec-2026-core"]
        self.assertEqual(len(dec_warns), 1)
        self.assertEqual(dec_warns[0]["recommended_baseline_end"], "2026-12-01")
        # Baseline hygiene should be Action #1 when baseline is contaminated
        self.assertEqual(rep["recommended_actions"][0]["bucket"], "BASELINE_HYGIENE")

    def test_optional_fetch_incidents_offline_default_and_live_mock(self):
        rows = [
            {
                "url": "https://example.invalid/a",
                "clicks_before": 100,
                "clicks_after": 60,
                "impressions_before": 2000,
                "impressions_after": 2000,
                "position_before": 2.0,
                "position_after": 2.1,
            }
        ]
        # Default offline: network_fetch must NOT be called
        with patch("parapro_aeo.gsc_delta.network_fetch", side_effect=AssertionError("unexpected network")):
            rep_offline = classify_gsc_delta(rows)
        self.assertEqual(rep_offline["timeline_overlay"]["source"], "built_in")

        # Live fetch enabled: mocked incidents.json merges cleanly
        fake_incidents = [
            {
                "id": "live-test-2026",
                "external_desc": "December 2026 Ranking Systems Test Update",
                "begin": "2026-12-15T10:00:00Z",
                "end": "2026-12-16T18:00:00Z",
            }
        ]
        fake_resp = NetResponse(
            url="https://status.search.google.com/incidents.json",
            body=json.dumps(fake_incidents),
            hops=[{"url": "https://status.search.google.com/incidents.json", "status": 200}],
        )
        with patch("parapro_aeo.gsc_delta.network_fetch", return_value=fake_resp):
            rep_live = classify_gsc_delta(rows, fetch_incidents=True)
        self.assertEqual(rep_live["timeline_overlay"]["source"], "built_in+live_status_dashboard")
        self.assertTrue(
            any(u["id"] == "live-test-2026" for u in rep_live["timeline_overlay"]["known_updates"])
        )

    def test_cli_gsc_delta_json_md_csv_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            csv_path = cwd / "gsc_compare.csv"
            csv_path.write_text(SAMPLE_GSC_COMPARE_CSV, encoding="utf-8")
            out_json = cwd / "delta.json"
            out_md = cwd / "delta.md"
            out_csv = cwd / "delta.csv"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "parapro_aeo",
                    "gsc-delta",
                    str(csv_path),
                    "--baseline-end",
                    "2026-12-05",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--csv-out",
                    str(out_csv),
                ],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["total_pages"], 6)
            self.assertEqual(len(payload["recommended_actions"]), 3)
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("# GSC Core-Update Delta Classification", md_text)
            self.assertIn("## Top Losing Pages", md_text)
            self.assertIn("## Top 3 Recommended Actions", md_text)
            self.assertIn("baseline_overlaps_update_window", md_text)
            with out_csv.open(encoding="utf-8", newline="") as fh:
                csv_rows = list(csv.DictReader(fh))
            self.assertEqual(len(csv_rows), 6)

    def test_b1_decimal_position_threshold_avoids_float_subtraction_error(self):
        # 4.1 - 2.6 == 1.4999999999999996 in binary float, but exact Decimal delta is 1.5
        rows = [
            {
                "url": "https://example.invalid/loss-pos",
                "clicks_before": 100,
                "clicks_after": 90,
                "impressions_before": 1000,
                "impressions_after": 1000,
                "position_before": 2.6,
                "position_after": 4.1,
            },
            {
                "url": "https://example.invalid/flat-clicks-pos-shift",
                "clicks_before": 100,
                "clicks_after": 100,
                "impressions_before": 1000,
                "impressions_after": 1000,
                "position_before": 2.6,
                "position_after": 4.1,
            },
        ]
        rep = classify_gsc_delta(rows)
        by_url = {p["url"]: p for p in rep["pages"]}
        self.assertEqual(by_url["https://example.invalid/loss-pos"]["position_delta"], 1.5)
        self.assertEqual(by_url["https://example.invalid/loss-pos"]["bucket"], "POSITION")
        self.assertEqual(by_url["https://example.invalid/flat-clicks-pos-shift"]["position_delta"], 1.5)
        self.assertEqual(by_url["https://example.invalid/flat-clicks-pos-shift"]["bucket"], "MIXED")

    def test_b2_completed_incident_supersedes_builtin_rolling_update(self):
        rows = [
            {
                "url": "https://example.invalid/a",
                "clicks_before": 100,
                "clicks_after": 80,
                "impressions_before": 1000,
                "impressions_after": 1000,
                "position_before": 3.0,
                "position_after": 3.1,
            }
        ]
        completed_dec_core = [
            {
                "id": "dec-2026-core",
                "external_desc": "December 2026 Core Update",
                "begin": "2026-12-02T00:00:00Z",
                "end": "2026-12-12T12:00:00Z",
            }
        ]
        fake_resp = NetResponse(
            url="https://status.search.google.com/incidents.json",
            body=json.dumps(completed_dec_core),
            hops=[{"url": "https://status.search.google.com/incidents.json", "status": 200}],
        )
        with patch("parapro_aeo.gsc_delta.network_fetch", return_value=fake_resp):
            rep = classify_gsc_delta(
                rows,
                baseline_start="2026-12-13",
                baseline_end="2026-12-14",
                compare_start="2026-12-15",
                compare_end="2026-12-16",
                fetch_incidents=True,
            )
        dec_entries = [u for u in rep["timeline_overlay"]["known_updates"] if u["id"] == "dec-2026-core"]
        self.assertEqual(len(dec_entries), 1)
        self.assertEqual(dec_entries[0]["status"], "completed")
        self.assertEqual(dec_entries[0]["end_date"], "2026-12-12")
        self.assertIn("built_in", dec_entries[0]["source"])
        self.assertIn("live_status_dashboard", dec_entries[0]["source"])
        self.assertEqual(rep["timeline_overlay"]["updates_overlapping_baseline"], [])
        self.assertEqual(rep["timeline_overlay"]["updates_overlapping_compare"], [])
        self.assertEqual(rep["warnings"], [])
        self.assertNotEqual(rep["recommended_actions"][0]["bucket"], "BASELINE_HYGIENE")

        # Also verify matching by (category, start_date) when incoming uses a different external ID
        diff_id_incident = [
            {
                "id": "google-incident-20261202",
                "external_desc": "December 2026 Core Update",
                "begin": "2026-12-02T00:00:00Z",
                "end": "2026-12-12T12:00:00Z",
            }
        ]
        rep_extra = classify_gsc_delta(
            rows,
            baseline_start="2026-12-13",
            baseline_end="2026-12-14",
            compare_start="2026-12-15",
            compare_end="2026-12-16",
            extra_incidents=diff_id_incident,
        )
        dec_extra = [u for u in rep_extra["timeline_overlay"]["known_updates"] if u["id"] == "dec-2026-core"]
        self.assertEqual(len(dec_extra), 1)
        self.assertEqual(dec_extra[0]["status"], "completed")
        self.assertEqual(dec_extra[0]["end_date"], "2026-12-12")
        self.assertEqual(dec_extra[0]["external_id"], "google-incident-20261202")
        self.assertEqual(rep_extra["warnings"], [])

    def test_b3_rejects_truncated_csv_extra_columns_and_incomplete_json(self):
        truncated_csv = (
            "url,clicks_before,clicks_after,impressions_before,impressions_after,position_before,position_after\n"
            "https://example.invalid/,100,90\n"
        )
        with self.assertRaises(ValueError):
            parse_gsc_delta_csv(truncated_csv)

        extra_col_csv = (
            "url,clicks_before,clicks_after,impressions_before,impressions_after,position_before,position_after\n"
            "https://example.invalid/,100,90,1000,1000,3.0,3.0,EXTRA\n"
        )
        with self.assertRaises(ValueError):
            parse_gsc_delta_csv(extra_col_csv)

        # CLI must exit non-zero on truncated CSV and incomplete JSON
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            bad_csv = cwd / "truncated.csv"
            bad_csv.write_text(truncated_csv, encoding="utf-8")
            proc_csv = subprocess.run(
                [sys.executable, "-B", "-m", "parapro_aeo", "gsc-delta", str(bad_csv)],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
            )
            self.assertNotEqual(proc_csv.returncode, 0)

            bad_json = cwd / "incomplete.json"
            bad_json.write_text(json.dumps([{"url": "https://example.invalid/"}]), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_gsc_delta_file(bad_json)
            proc_json = subprocess.run(
                [sys.executable, "-B", "-m", "parapro_aeo", "gsc-delta", str(bad_json)],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
            )
            self.assertNotEqual(proc_json.returncode, 0)

    def test_m1_ctr_aio_requires_measured_ctr_decline(self):
        rows = [
            {
                "url": "https://example.invalid/ctr-up",
                "clicks_before": 100,
                "clicks_after": 95,
                "impressions_before": 1000,
                "impressions_after": 900,
                "position_before": 3.0,
                "position_after": 3.0,
            }
        ]
        rep = classify_gsc_delta(rows)
        page = rep["pages"][0]
        self.assertGreater(page["ctr_after_pct"], page["ctr_before_pct"])
        self.assertEqual(page["bucket"], "MIXED")
        self.assertNotEqual(page["bucket"], "CTR_AIO")
        self.assertTrue(all(a["bucket"] != "CTR_AIO" for a in rep["recommended_actions"]))

    def test_m2_zero_baseline_pct_is_none_and_new_visibility_not_flat(self):
        gain_rows = [
            {
                "url": "https://example.invalid/new-clicks",
                "clicks_before": 0,
                "clicks_after": 10,
                "impressions_before": 0,
                "impressions_after": 200,
                "position_before": 0.0,
                "position_after": 6.5,
            }
        ]
        gain_rep = classify_gsc_delta(gain_rows)
        self.assertIsNone(gain_rep["pages"][0]["clicks_delta_pct"])
        self.assertEqual(gain_rep["pages"][0]["clicks_delta"], 10)
        self.assertIsNone(gain_rep["summary"]["total_clicks_delta_pct"])
        self.assertEqual(gain_rep["summary"]["total_clicks_delta"], 10)
        self.assertIsNone(gain_rep["pages"][0]["impressions_delta_pct"])
        self.assertIsNone(gain_rep["summary"]["total_impressions_delta_pct"])

        vis_rows = [
            {
                "url": "https://example.invalid/new-visibility",
                "clicks_before": 0,
                "clicks_after": 0,
                "impressions_before": 0,
                "impressions_after": 1000,
                "position_before": 0.0,
                "position_after": 8.0,
            }
        ]
        vis_rep = classify_gsc_delta(vis_rows)
        self.assertEqual(vis_rep["pages"][0]["bucket"], "MIXED")
        self.assertEqual(vis_rep["pages"][0]["impressions_delta"], 1000)
        self.assertIsNone(vis_rep["pages"][0]["impressions_delta_pct"])
        self.assertIn("new search visibility", vis_rep["pages"][0]["reason"].lower())

    def test_m3_clicks_percent_column_ignored_and_ambiguous_rejected(self):
        csv_with_pct = (
            "Top pages,Last 7 days Clicks,Clicks %,Previous 7 days Clicks,"
            "Last 7 days Impressions,Previous 7 days Impressions,"
            "Last 7 days Position,Previous 7 days Position\n"
            "https://example.invalid/pct-test,90,10,100,1000,1000,3.0,3.0\n"
        )
        rows, _ = parse_gsc_delta_csv(csv_with_pct)
        self.assertEqual(rows[0]["clicks_before"], 100)
        self.assertEqual(rows[0]["clicks_after"], 90)
        rep = classify_gsc_delta(rows)
        self.assertEqual(rep["pages"][0]["bucket"], "CTR_AIO")

        ambiguous_csv = (
            "Top pages,Last 7 days Clicks,Other Clicks,Previous 7 days Clicks,"
            "Last 7 days Impressions,Previous 7 days Impressions,"
            "Last 7 days Position,Previous 7 days Position\n"
            "https://example.invalid/ambig,90,50,100,1000,1000,3.0,3.0\n"
        )
        with self.assertRaises(ValueError):
            parse_gsc_delta_csv(ambiguous_csv)

    def test_m4_rejects_fractional_negative_and_nonfinite_counts(self):
        for bad_val in ("-0.4", "0.6", -0.4, 0.6, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                classify_gsc_delta(
                    [
                        {
                            "url": "https://example.invalid/bad-count",
                            "clicks_before": bad_val,
                            "clicks_after": 10,
                            "impressions_before": 100,
                            "impressions_after": 100,
                            "position_before": 3.0,
                            "position_after": 3.0,
                        }
                    ]
                )

    def test_m5_symmetric_start_only_window_overlap_detection(self):
        rows = [
            {
                "url": "https://example.invalid/a",
                "clicks_before": 100,
                "clicks_after": 80,
                "impressions_before": 1000,
                "impressions_after": 1000,
                "position_before": 3.0,
                "position_after": 3.1,
            }
        ]
        rep_base = classify_gsc_delta(rows, baseline_start="2026-11-15")
        self.assertTrue(
            any(u["id"] == "nov-2026-core" for u in rep_base["timeline_overlay"]["updates_overlapping_baseline"])
        )
        self.assertTrue(
            any(w["code"] == "baseline_overlaps_update_window" for w in rep_base["warnings"])
        )

        rep_cmp = classify_gsc_delta(rows, compare_start="2026-11-16")
        self.assertTrue(
            any(u["id"] == "nov-2026-core" for u in rep_cmp["timeline_overlay"]["updates_overlapping_compare"])
        )

    def test_m6_adjacent_incidents_walk_backward_for_clean_baseline_end(self):
        rows = [
            {
                "url": "https://example.invalid/a",
                "clicks_before": 100,
                "clicks_after": 80,
                "impressions_before": 1000,
                "impressions_after": 1000,
                "position_before": 3.0,
                "position_after": 3.1,
            }
        ]
        adjacent = [
            {
                "id": "sep-2026-core",
                "external_desc": "September 2026 Core Update",
                "begin": "2026-09-28T00:00:00Z",
                "end": "2026-10-03T00:00:00Z",
            },
            {
                "id": "oct-2026-spam",
                "external_desc": "October 2026 Spam Update",
                "begin": "2026-10-04T00:00:00Z",
                "end": "2026-10-08T00:00:00Z",
            },
        ]
        rep = classify_gsc_delta(
            rows,
            baseline_start="2026-10-05",
            baseline_end="2026-10-06",
            extra_incidents=adjacent,
        )
        overlaps = [w for w in rep["warnings"] if w["code"] == "baseline_overlaps_update_window"]
        self.assertEqual(len(overlaps), 1)
        self.assertEqual(overlaps[0]["recommended_baseline_end"], "2026-09-27")
        self.assertIn("2026-09-27", rep["recommended_actions"][0]["action"])


if __name__ == "__main__":
    unittest.main()
