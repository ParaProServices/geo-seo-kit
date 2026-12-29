"""Exercise the offline dashboard command against the shared contract samples."""

import argparse
import base64
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import redirect_stderr, redirect_stdout
from html import escape
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import report_dashboard as dashboard
from parapro_aeo.contract_validator import (
    SUPPORTED_DASHBOARD_FAMILIES,
    ContractValidationError,
    validate_artifact,
)


FIXTURE = Path(__file__).parent / "fixtures" / "v060_contract_samples.json"


def required_fields(samples):
    """Each target specifies the sample, container path and required keys.

    An omitted key list sweeps the complete container in the canonical fixture.
    """
    metric = next(iter(samples["history-trend"]["brands"][0]["metrics"]))
    page_type = next(iter(samples["cro-audit"]["summary"]["by_page_type"]))
    return [
        ("history-trend", (), "schema brand_count total_snapshots brands"),
        ("history-trend", ("brands", 0), "brand first_date latest_date snapshot_count metrics snapshots"),
        (
            "history-trend",
            ("brands", 0, "metrics", metric),
            "observations baseline_value latest_value period_delta cumulative_delta direction",
        ),
        ("history-trend", ("brands", 0, "snapshots", 0), "date metrics"),
        ("scoreboard", (), "curve ai_search_trend known_search_updates"),
        ("scoreboard", ("curve",), "weeks"),
        ("scoreboard", ("tracks", "track_1"), "pages_count clicks impressions ctr_pct"),
        (
            "semantic-audit",
            (),
            "scoring_backend pca cannibalization_pairs broken_cluster_link_gaps semantic_outliers pages summary",
        ),
        (
            "semantic-audit",
            ("summary",),
            "total_pages cannibalization_pair_count broken_cluster_link_gap_count semantic_outlier_count anaphora_warning_count",
        ),
        ("semantic-audit", ("pca",), "coordinates"),
        ("semantic-audit", ("pca", "coordinates", 0), "url"),
        ("semantic-audit", ("pages", 0), "url"),
        ("bot-logs", (), "total_lines parsed_lines ai_search_bot_hits bots silent_block_alerts"),
        ("bot-logs", ("bots", 0), "hits"),
        ("watch", (), "as_of drop_threshold_pct window_days ok_count waiting_count anomaly_count items"),
        ("attribution", (), "conversion_metric ai_referred_totals engines top_landing_pages"),
        ("attribution", ("ai_referred_totals",), "crawler_hits visits leads conversions revenue_usd"),
        ("attribution", ("engines", 0), "engine crawler_hits visits leads conversions revenue_usd"),
        ("attribution", ("top_landing_pages", 0), "visits leads conversions revenue_usd"),
        ("prioritize", (), "top_n total_candidates by_bucket top_actions"),
        ("prioritize", ("top_actions", 0), "bucket"),
        ("ctr-audit", (), None),
        ("ctr-audit", ("pagination",), None),
        ("ctr-audit", ("summary",), None),
        ("ctr-audit", ("page_snippets", 0), "url canonical_url title snippet_flagged issues"),
        (
            "cro-audit",
            (),
            "schema ok crawl_status_applied disclaimer page_type_rules_version placement_model summary pages",
        ),
        ("cro-audit", ("summary",), None),
        ("cro-audit", ("summary", "by_page_type", page_type), "total passed failed"),
        ("cro-audit", ("pages", 0), "url page_type passed has_primary_cta opening_dom_cta findings"),
        ("cohort-retention", (), None),
        ("cohort-retention", ("overall",), None),
        ("cohort-retention", ("ai_engines_combined",), None),
        ("cohort-retention", ("engines", "chatgpt"), None),
        ("content-decay", (), None),
        ("content-decay", ("summary",), None),
        ("content-decay", ("thresholds",), None),
        (
            "content-decay",
            ("all_items", 0),
            "target status decay_flagged baseline_clicks mid_clicks latest_clicks cumulative_delta_pct "
            "step1_delta_pct step2_delta_pct step1_drop_ratio step2_drop_ratio stale_gt_threshold "
            "evaluated_windows window_clicks",
        ),
        ("bing-ai", (), None),
        ("bing-ai", ("summary",), None),
        ("bing-ai", ("queries", 0), None),
        ("bing-ai", ("pages", 0), None),
        ("bing-ai", ("daily", 0), None),
        ("bing-ai", ("topic_portfolio", 0), None),
        ("gsc-genai", (), None),
        ("gsc-genai", ("datasets", 0), None),
        ("gsc-genai", ("datasets", 0, "top", 0), None),
        ("gsc-genai", ("query_groups",), None),
        ("gsc-genai", ("query_groups", "ranges", 0), None),
        ("gsc-genai", ("branded", 0), None),
        ("gsc-genai", ("gap",), None),
        ("gsc-genai", ("gap", "summary"), None),
        ("gsc-genai", ("gap", "pages", 0), None),
    ]


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.root / "dashboard.html"
        self.parser = argparse.ArgumentParser(prog="geo-seo report")
        dashboard.configure(self.parser)
        samples = json.loads(FIXTURE.read_text(encoding="utf-8"))["samples"]
        self.samples = {s["label"]: s["payload"] for s in samples}
        self.families = {s["label"]: s["family"] for s in samples}

    def write(self, label, name=None):
        path = self.root / (name or f"{label}.json")
        path.write_text(json.dumps(self.samples[label]), encoding="utf-8")
        return path

    def invoke(self, *args, out=None, alias=False):
        argv = [str(arg) for arg in args] + ["--out" if alias else "--html-out", str(out or self.out)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = dashboard.run(self.parser.parse_args(argv))
        return rc, stdout.getvalue(), stderr.getvalue()

    def assertRejected(self, *args, out=None):
        target = out or self.out
        rc, stdout, stderr = self.invoke(*args, out=target)
        self.assertEqual(rc, 1, stdout)
        self.assertTrue(stderr.strip())
        self.assertEqual(stdout, "")
        self.assertFalse(target.exists(), f"Unexpected HTML output at {target}")
        return stderr

    def render(self, *args, alias=False):
        rc, stdout, stderr = self.invoke(*args, alias=alias)
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(stderr, "")
        self.assertTrue(json.loads(stdout)["ok"])
        doc = self.out.read_bytes().decode("utf-8")
        match = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', doc, re.S)
        self.assertIsNotNone(match)
        return doc, json.loads(match[1])

    def test_all_dashboard_families_and_history_ledger(self):
        for family in SUPPORTED_DASHBOARD_FAMILIES:
            self.write("history-trend" if family == "history" else family)
        _, bundle = self.render("--input", self.root)
        self.assertEqual(bundle["supplied_types"], list(SUPPORTED_DASHBOARD_FAMILIES))
        self.assertEqual(bundle["missing_types"], [])
        self.assertEqual(len(bundle["reports"]), 13)
        _, ledger = self.render("--input", self.write("history-ledger"), alias=True)
        self.assertEqual(ledger["supplied_types"], ["history"])
        self.assertEqual(len(ledger["missing_types"]), 12)
        self.assertEqual(ledger["reports"]["history"]["data"], bundle["reports"]["history"]["data"])

    def test_duplicate_policy_and_deterministic_expansion(self):
        first = self.write("history-ledger", "z.json")
        trend = self.samples["history-trend"]
        trend["brand"] = trend["brands"][0]["brand"] = "Second brand"
        last = self.write("history-trend", "a.json")
        inputs = ("--input", first, "--input", last)
        for options in ((), ("--on-duplicate", "error")):
            self.assertIn("Duplicate", self.assertRejected(*inputs, *options))
        for policy, expected in (("first", first), ("last", last)):
            with self.subTest(policy=policy):
                _, bundle = self.render(*inputs, "--on-duplicate", policy)
                history = bundle["reports"]["history"]
                self.assertEqual(history["source_file"], expected.name)
                brand = history["data"]["brands"][0]["brand"]
                self.assertEqual(
                    brand,
                    "Second brand"
                    if policy == "last"
                    else self.samples["history-ledger"]["entries"][0]["brand"],
                )
        _, bundle = self.render("--input", self.root, "--on-duplicate", "first")
        self.assertEqual(bundle["reports"]["history"]["source_file"], "a.json")

    def test_ignore_unrecognized_skips_only_unrelated_json(self):
        sidecar = self.write("cohort-history")
        args = ("--input", self.root, "--ignore-unrecognized")
        self.assertRejected(*args)
        self.write("watch")
        self.assertRejected("--input", self.root)
        _, bundle = self.render(*args)
        self.assertEqual(bundle["supplied_types"], ["watch"])
        self.out.unlink()
        sidecar.write_text("{", encoding="utf-8")
        self.assertRejected(*args)
        del self.samples["ctr-audit"]["pagination"]
        self.write("ctr-audit", sidecar.name)
        self.assertRejected(*args)

    def test_duplicate_policies_still_validate_discarded_inputs(self):
        good = self.write("watch")
        del self.samples["watch"]["ok_count"]
        bad = self.write("watch", "bad.json")
        for policy, a, b in (("first", good, bad), ("last", bad, good)):
            with self.subTest(policy=policy):
                self.assertRejected(
                    "--input", a, "--input", b, "--on-duplicate", policy, "--ignore-unrecognized"
                )

    def test_nonfinite_json_fails_even_when_ignoring_unrecognized_files(self):
        self.write("watch")
        for value in (float("inf"), float("-inf"), float("nan")):
            with self.subTest(value=value):
                self.samples["ctr-audit"]["summary"]["total_estimated_missed_clicks"] = value
                self.write("ctr-audit")
                self.assertRejected("--input", self.root, "--ignore-unrecognized")

    def test_byte_caps(self):
        a, b = self.write("watch"), self.write("bot-logs")
        size = a.stat().st_size
        total = size + b.stat().st_size
        args = self.parser.parse_args(["--input", str(a), "--out", str(self.out)])
        self.assertEqual((args.max_file_bytes, args.max_total_bytes), (5 * 1024**2, 20 * 1024**2))
        self.assertRejected("--input", a, "--max-file-bytes", size - 1)
        self.assertRejected("--input", self.root, "--max-total-bytes", total - 1)
        self.render("--input", a, "--max-file-bytes", size, "--max-total-bytes", size)

    def test_fable_m2_timestamp_overflow(self):
        for label, field in (("cohort-retention", "reference_ts_utc"), ("history-ledger", "updated_at_utc")):
            with self.subTest(label=label):
                self.samples[label][field] = "0001-01-01T00:00:00+01:00"
                self.assertRejected("--input", self.write(label))

    def test_r12_m2_watch_anomaly_relabeled_ok(self):
        watch = self.samples["watch"]
        self.assertEqual(watch["items"][0]["traffic_check"]["status"], "anomaly")
        watch.update(ok=True, ok_count=len(watch["items"]), anomaly_count=0)
        watch["items"][0].update(ok=True, status="ok", recommendation="keep_monitoring")
        self.assertRejected("--input", self.write("watch"))

    def test_r12_m1_mixed_decay_provenance(self):
        decay = self.samples["content-decay"]
        self.assertTrue(decay["windows_comparable"])
        decay["windows"][0].update(brand_filter_mode="brand_regex", brand_regex="acme", classifier_id=None)
        self.assertRejected("--input", self.write("content-decay"))

    def test_r12_b1_fabricated_ctr_opportunity(self):
        ctr = self.samples["ctr-audit"]
        opp = ctr["opportunities"][0]
        opp.update(
            clicks=0,
            impressions=5000,
            actual_ctr=0.0,
            ctr_gap=opp["expected_ctr"],
            estimated_missed_clicks=round(opp["expected_ctr"] * 5000, 2),
        )
        ctr["summary"]["total_estimated_missed_clicks"] = round(
            sum(o["estimated_missed_clicks"] for o in ctr["opportunities"]), 2
        )
        self.assertRejected("--input", self.write("ctr-audit"))

    def test_required_key_deletion_sweep_381(self):
        deleted = set()
        for label, path, fields in required_fields(self.samples):
            family = self.families[label]
            payload = self.samples[label]
            container = payload
            for part in path:
                container = container[part]
            for key in fields.split() if fields else list(container):
                with self.subTest(family=family, path=path, key=key):
                    value = container.pop(key)
                    try:
                        with self.assertRaises(ContractValidationError):
                            validate_artifact(family, payload)
                        self.assertRejected("--input", self.write(label))
                        deleted.add((family, path, key))
                    finally:
                        container[key] = value
        self.assertEqual({family for family, _, _ in deleted}, set(SUPPORTED_DASHBOARD_FAMILIES))
        self.assertEqual(len(deleted), 381)

    def test_failure_preserves_existing_output_and_inputs(self):
        path = self.write("watch")
        original = path.read_bytes()
        self.assertEqual(self.invoke("--input", path, out=path)[0], 1)
        self.assertEqual(path.read_bytes(), original)
        self.out.write_bytes(b"previous")
        self.samples["watch"]["ok_count"] = False
        rc, _, stderr = self.invoke("--input", self.write("watch"))
        self.assertEqual(rc, 1)
        self.assertTrue(stderr)
        self.assertEqual(self.out.read_bytes(), b"previous")

    def test_run_handles_overflow_and_io_errors(self):
        path = self.write("watch")
        for error in (OverflowError("overflow"), OSError("read error")):
            with self.subTest(error=error), patch.object(dashboard, "load_report_inputs", side_effect=error):
                self.assertIn(str(error), self.assertRejected("--input", path))

    def test_metadata_18_cases_and_protected_producer_values(self):
        nfd = unicodedata.normalize("NFD", "/équipe/élise/résumé.json")
        cases = [
            (nfd, "résumé.json"),
            ("/Users/O'Neil/draft.json", "draft.json"),
            ("/Users/R&D/draft.json", "draft.json"),
            ("/東京/顧客/報告.json", "報告.json"),
            (f"Loaded from {nfd}", "Loaded from résumé.json"),
            ("See (/Users/O'Neil/draft.json)", "See (draft.json)"),
            (
                "https://example.com/a loaded from /Users/R&D/draft.json",
                "https://example.com/a loaded from draft.json",
            ),
            ("Report /東京/顧客/報告.json ready", "Report 報告.json ready"),
            ("From /Users/Doe, Jane/draft report.json", "From draft report.json"),
            ("From /Users/Smith;Jane/file (v2).json", "From file (v2).json"),
            ("/vault/QA (East)/file(1).json", "file(1).json"),
            (r"C:\Private Data\Client A\weekly.json", "weekly.json"),
            (r"From C:\Private Data\Client A\weekly.json", "From weekly.json"),
            (r"\\server\share\team\report.json", "report.json"),
            ("//server/share/team/report.json", "report.json"),
            ("file:///Users/Private/report.json", "report.json"),
            ("From file:///C:/Users/Private/report.json", "From report.json"),
            ("/vault/private/", "[local-path]"),
        ]
        self.assertEqual(len(cases), 18)
        paths = ["/home/features", "/media/press-kit.pdf", "/dev/api-reference"]
        for item, path in zip(self.samples["bot-logs"]["top_crawled_paths"], paths, strict=True):
            item["path"] = path
        self.samples["attribution"]["top_landing_pages"][0]["path"] = "/home/pricing"
        query = "how to mount /dev/sda1 on /mnt/data"
        ctr = self.samples["ctr-audit"]
        opp = ctr["opportunities"][0]
        row = next(
            r
            for r in ctr["rows"]
            if r["query"] == opp["query"] and r["canonical_url"] == opp["canonical_url"]
        )
        row["query"] = opp["query"] = query
        ctr["curve_source"].update(loaded_from=nfd, private_note="DO_NOT_BUNDLE")
        ctr["widths_source"]["loaded_from"] = r"C:\Private Data\widths.json"
        for label in ("bot-logs", "attribution", "ctr-audit"):
            self.write(label)
        for raw, expected in cases:
            with self.subTest(title=raw):
                doc, bundle = self.render("--input", self.root, "--title", raw)
                self.assertEqual(bundle["title"], expected)
                self.assertIn(f"<title>{escape(expected)}</title>", doc)
                self.assertIn(f'<h1 id="dash-title">{escape(expected)}</h1>', doc)
                self.assertNotIn(raw, doc)
                self.assertNotIn("DO_NOT_BUNDLE", doc)
                reports = bundle["reports"]
                data = reports["ctr-audit"]["data"]
                self.assertEqual(data["curve_source"], {"loaded_from": "résumé.json"})
                self.assertEqual(data["widths_source"], {"loaded_from": "widths.json"})
                self.assertEqual(data["opportunities"][0]["query"], query)
                crawled = reports["bot-logs"]["data"]["top_crawled_paths"]
                self.assertEqual([item["path"] for item in crawled], paths)
                self.assertEqual(
                    reports["attribution"]["data"]["top_landing_pages"][0]["path"], "/home/pricing"
                )

    def test_source_file_metadata_and_wrapper_projection(self):
        entry = {
            "source_file": "/private/client/watch.json",
            "notes": "DO_NOT_BUNDLE",
            "data": self.samples["watch"],
        }
        doc, _ = dashboard.render_executive_dashboard_html({"watch": entry})
        self.assertIn("watch.json", doc)
        self.assertNotIn("/private/client", doc)
        self.assertNotIn("DO_NOT_BUNDLE", doc)

    def test_csp_hashes_match_published_bytes_and_json_is_inert(self):
        title = 'Report </script><script>alert(1)</script> & "Q4"\u2028\u2029'
        doc, bundle = self.render("--input", self.write("watch"), "--title", title)
        self.assertEqual(bundle["title"], title)
        self.assertNotIn("</script><script>alert", doc)
        self.assertNotIn("'unsafe-inline'", doc)
        self.assertNotIn("innerHTML", doc)
        self.assertNotIn("|| 0", doc)
        self.assertNotIn("<script src=", doc)
        csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', doc)[1]
        self.assertIn("default-src 'none'", csp)
        for tag in ("style", "script"):
            blocks = re.findall(rf"<{tag}>(.*?)</{tag}>", doc, re.S)
            self.assertEqual(len(blocks), 1)
            digest = base64.b64encode(hashlib.sha256(blocks[0].encode("utf-8")).digest()).decode("ascii")
            self.assertIn(f"{tag}-src 'sha256-{digest}'", csp.split("; "))

    def check_linked_ancestor(self, link, real):
        report = self.write("watch", "real/watch.json")
        self.assertIn("linked", self.assertRejected("--input", link / "watch.json"))
        self.assertIn("linked", self.assertRejected("--input", self.root))
        self.assertIn("linked", self.assertRejected("--input", report, out=link / "new" / "report.html"))
        self.assertFalse((real / "new").exists())

    def test_ancestor_symlink(self):
        real, link = self.root / "real", self.root / "link"
        real.mkdir()
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Directory symlink unavailable: {exc}")
        self.addCleanup(link.unlink)
        self.check_linked_ancestor(link, real)

    @unittest.skipUnless(sys.platform == "win32", "Windows junction")
    def test_ancestor_windows_junction(self):
        real, link = self.root / "real", self.root / "junction"
        real.mkdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], capture_output=True, check=True)
        self.addCleanup(link.rmdir)
        self.check_linked_ancestor(link, real)
