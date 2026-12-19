"""Regression tests for CTR production, validation and transport."""

import argparse
import importlib.resources
import inspect
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from zipfile import Path as ZipPath, ZipFile

from parapro_aeo import ctr_audit as ctr
from parapro_aeo.common import DeadlineBudget, DeadlineExceededError
from parapro_aeo.contract_validator import ContractValidationError, validate_artifact


ROWS = [
    dict(url="https://example.com/a", query="a", clicks=10, impressions=1000, position=1),
    dict(url="https://example.com/b", query="b", clicks=7, impressions=1000, position=2),
]
COLLECTIONS = ("rows", "opportunities", "page_snippets")


def wire_bytes(report):
    def encode(obj):
        return json.dumps(obj, ensure_ascii=True, separators=(",", ":"))

    content = [{"type": "text", "text": encode(report)}]
    frame = {"jsonrpc": "2.0", "id": "\x01" * 256, "result": {"content": content, "isError": False}}
    return len(encode(frame).encode("utf-8"))


class CtrAuditTests(unittest.TestCase):
    def test_duplicate_impressions_beyond_float_range(self):
        rows = [dict(ROWS[0], impressions=1e308, position=p) for p in (2, 3)]
        with self.assertRaisesRegex(ValueError, "impressions"):
            ctr.run_ctr_audit(rows)

    def test_duplicate_large_but_representable_total(self):
        rows = [dict(ROWS[0], impressions=5e307, position=p) for p in (2, 3)]
        report = ctr.run_ctr_audit(rows)
        self.assertEqual(report["rows"][0]["position"], 2.5)
        json.dumps(report, allow_nan=False)

    def test_r12_b1_opportunities_match_flagged_rows_one_to_one(self):
        rows = ROWS + [dict(ROWS[0], query="below threshold", impressions=49, clicks=0)]
        # Round-trip to separate row and opportunity objects before tampering.
        report = json.loads(json.dumps(ctr.run_ctr_audit(rows)))
        self.assertEqual(2, len(report["opportunities"]))
        self.assertEqual([r for r in report["rows"] if r["flagged"]], report["opportunities"])
        validate_artifact("ctr-audit", report)
        opp = report["opportunities"][0]
        opp.update(clicks=0, impressions=5000, actual_ctr=0, ctr_gap=opp["expected_ctr"],
                   estimated_missed_clicks=round(5000 * opp["expected_ctr"], 2))
        report["summary"]["total_estimated_missed_clicks"] = round(
            sum(o["estimated_missed_clicks"] for o in report["opportunities"]), 2
        )
        with self.assertRaisesRegex(ContractValidationError, "matching row"):
            validate_artifact("ctr-audit", report)

    def test_r12_b1_duplicate_identities_and_low_impressions_rejected(self):
        for key in ("rows", "opportunities"):
            report = ctr.run_ctr_audit(ROWS)
            report[key][1] = report[key][0].copy()
            with self.subTest(key=key), self.assertRaisesRegex(ContractValidationError, "duplicate"):
                validate_artifact("ctr-audit", report)
        report = ctr.run_ctr_audit(ROWS)
        report["thresholds"]["min_impressions"] = 1001
        with self.assertRaisesRegex(ContractValidationError, "min_impressions"):
            validate_artifact("ctr-audit", report)

    def test_r12_b1_position_eligibility_and_rounding(self):
        rows = [dict(ROWS[0], query=str(pos), position=pos, impressions=1003, clicks=0)
                for pos in (0.5, 1, 2, 2.00001)]
        report = ctr.run_ctr_audit(rows, max_position=2)
        self.assertEqual([1, 2], [r["position"] for r in report["rows"]])
        self.assertEqual(2, report["summary"]["skipped_out_of_range_rows"])
        total = round(sum(r["estimated_missed_clicks"] for r in report["opportunities"]), 2)
        self.assertEqual(total, report["summary"]["total_estimated_missed_clicks"])
        validate_artifact("ctr-audit", report)
        for invalid in (0.5, 999999):
            with self.subTest(position=invalid):
                for key in ("rows", "opportunities"):
                    report[key][0]["position"] = invalid
                with self.assertRaises(ContractValidationError):
                    validate_artifact("ctr-audit", report)

    def test_r12_h1_merge_is_order_independent_and_query_specific(self):
        first = dict(ROWS[0], position=4, clicks=3, impressions=240)
        second = dict(first, url=first["url"] + "?utm_source=abc", position=6, clicks=5, impressions=160)
        report = ctr.run_ctr_audit([first, second])
        self.assertEqual(report, ctr.run_ctr_audit([second, first]))
        self.assertEqual(1, report["pagination"]["total_rows"])
        self.assertEqual(1, len(report["opportunities"]))
        row, = report["rows"]
        self.assertEqual(first["url"], row["canonical_url"])
        self.assertEqual(first["url"], row["url"])
        self.assertEqual((8, 400, 4.8), (row["clicks"], row["impressions"], row["position"]))
        validate_artifact("ctr-audit", report)
        separate = ctr.run_ctr_audit([first, dict(second, query="different")])
        self.assertEqual(2, len(separate["rows"]))

    def test_r12_m3_exact_total_rejects_drift(self):
        report = ctr.run_ctr_audit(ROWS)
        self.assertEqual(417.00, report["summary"]["total_estimated_missed_clicks"])
        validate_artifact("ctr-audit", report)
        for drift in (417.01, 417.09):
            report["summary"]["total_estimated_missed_clicks"] = drift
            with self.subTest(total=drift), self.assertRaises(ContractValidationError):
                validate_artifact("ctr-audit", report)

    def test_r12_m3_explicit_empty_page_at_and_beyond_end(self):
        for offset in (2, 100):
            report = ctr.run_ctr_audit(ROWS, pages=[{"url": ROWS[0]["url"]}], offset=offset)
            page = report["pagination"]
            self.assertEqual(offset, page["offset"])
            self.assertEqual(2, page["total_rows"])
            for key in COLLECTIONS:
                self.assertEqual([], report[key])
                self.assertEqual(0, page["returned_" + key])
            for key in ("truncated", "page_snippets_truncated", "byte_capped", "summary_only"):
                self.assertIs(False, page[key])
            self.assertIsNone(page["next_offset"])
            validate_artifact("ctr-audit", report)
            page.update(truncated=True, next_offset=offset + 1)
            with self.assertRaises(ContractValidationError):
                validate_artifact("ctr-audit", report)

    def test_r12_n1_default_response_size_matches_documentation(self):
        self.assertEqual(2_000_000, ctr.DEFAULT_MAX_RESPONSE_BYTES)
        self.assertEqual(2_000_000, ctr.run_ctr_audit(ROWS)["pagination"]["max_response_bytes"])
        self.assertIn("2_000_000", ctr.run_ctr_audit.__doc__)
        self.assertNotIn("1_800_000", ctr.run_ctr_audit.__doc__)

    def test_assets_load_from_non_filesystem_package_resources(self):
        data = importlib.resources.files("parapro_aeo") / "data"
        with ZipFile(io.BytesIO(), "w") as archive:
            for name in ("ctr_curve_default.json", "serp_font_widths.json"):
                archive.writestr("data/" + name, (data / name).read_bytes())
            with patch.object(importlib.resources, "files", return_value=ZipPath(archive)) as files:
                report = ctr.run_ctr_audit(ROWS)
            files.assert_called_with("parapro_aeo")
        self.assertEqual("ctr_curve_default.json", report["curve_source"]["loaded_from"])
        self.assertEqual("serp_font_widths.json", report["widths_source"]["loaded_from"])
        self.assertEqual(0.276, report["rows"][0]["expected_ctr"])

    def test_extraction_strips_only_ascii_whitespace(self):
        html = ('<title> \t\u3000A   B\u2003\n</title>'
                '<meta name=" description " content=" \t\u3000C  D\u2003\n">')
        report = ctr.run_ctr_audit(ROWS, pages=[{"url": ROWS[0]["url"], "html": html}])
        snippet, = report["page_snippets"]
        self.assertEqual("\u3000A B\u2003", snippet["title"])
        self.assertEqual("\u3000C D\u2003", snippet["meta_description"])
        for key in ("title_width_confidence", "desc_width_confidence", "width_confidence"):
            self.assertEqual("low", snippet[key])
            self.assertEqual("low", report["rows"][0][key])
            self.assertIsNone(report["rows"][1][key])

    def test_decimal_tolerance_includes_exact_boundary(self):
        for supplied in (0.10, "10%", "0.08"):
            with self.subTest(ctr=supplied):
                _, _, warning = ctr.resolve_ctr_fraction(supplied, clicks=9, impressions=100)
                self.assertIsNone(warning)
        _, _, warning = ctr.resolve_ctr_fraction("10.01%", clicks=9, impressions=100)
        self.assertEqual("ctr_mismatch", warning["code"])
        self.assertEqual(0.0101, warning["abs_diff"])

    def test_shared_width_byte_cap_preserves_all_three_collections(self):
        rows = [dict(ROWS[0], url=f"https://example.com/{i}", clicks=0 if i < 8 else 400)
                for i in range(13)]
        pages = [{"url": f"https://example.com/{i}", "title": '\u732b"' * 40} for i in range(18)]
        options = dict(pages=pages, include_snippet_issues=False)
        full = ctr.run_ctr_audit(rows, **options)
        self.assertEqual([13, 8, 18], [len(full[k]) for k in COLLECTIONS])
        cap = 16_000
        offset = 0
        while True:
            report = ctr.run_ctr_audit(rows, offset=offset, max_response_bytes=cap, **options)
            validate_artifact("ctr-audit", report)
            self.assertLessEqual(wire_bytes(report), cap)
            page = report["pagination"]
            if offset == 0:
                self.assertTrue(page["byte_capped"])
                uneven = json.loads(json.dumps(report))
                uneven["page_snippets"].pop()
                uneven["pagination"]["returned_page_snippets"] -= 1
                with self.assertRaises(ContractValidationError):
                    validate_artifact("ctr-audit", uneven)
            end = page["next_offset"] if page["truncated"] else 18
            self.assertGreater(end, offset)
            for key in COLLECTIONS:
                self.assertEqual(full[key][offset:end], report[key])
            if not page["truncated"]:
                self.assertIsNone(page["next_offset"])
                break
            offset = end
        with self.assertRaisesRegex(ValueError, "even 1 row"):
            ctr.run_ctr_audit(rows, max_response_bytes=4096, **options)

    def test_shared_deadline_stops_evaluation(self):
        expired = DeadlineBudget(deadline=float("-inf"), total_seconds=0.05)
        with self.assertRaises(DeadlineExceededError):
            ctr.run_ctr_audit(ROWS, budget=expired)

    def test_mcp_signature_timeout_and_schema(self):
        handler = ctr.audit_serp_ctr_mcp
        props = ctr.MCP_AUDIT_SERP_CTR_INPUT_SCHEMA["properties"]
        signature = inspect.signature(handler)
        self.assertEqual(set(props), set(signature.parameters))
        self.assertEqual(10.0, signature.parameters["timeout_seconds"].default)
        self.assertEqual("geo-seo-kit.ctr-audit.v1", ctr.CTR_AUDIT_SCHEMA)
        for seconds in (0.05, 30.0):
            self.assertEqual(ctr.CTR_AUDIT_SCHEMA, handler(rows=ROWS, timeout_seconds=seconds)["schema"])
        for seconds in (True, 0.049, 30.01, float("nan")):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                handler(rows=ROWS, timeout_seconds=seconds)

    def test_cli_stdout(self):
        parser = argparse.ArgumentParser()
        ctr.configure(parser)
        args = parser.parse_args(["--gsc", "rows.json", "--limit", "1"])
        with patch.object(ctr, "load_gsc_rows", return_value=ROWS), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, ctr.run(args))
        report = json.loads(out.getvalue())
        validate_artifact("ctr-audit", report)
        self.assertEqual(1, report["pagination"]["next_offset"])
