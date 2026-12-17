"""Unit tests for QRG Section 9.4 Freshness Integrity Audit in geo-seo-kit."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from parapro_aeo.freshness_integrity import (
    audit_freshness_integrity,
    parse_iso_calendar_date,
    valid_w3c_date,
)

ROOT = Path(__file__).resolve().parents[1]
REF_DATE = "2026-12-17"


class FreshnessIntegrityKitTests(unittest.TestCase):
    def test_honest_varied_dates_pass(self):
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://example.invalid/</loc><lastmod>2026-12-10</lastmod></url>"
            "<url><loc>https://example.invalid/a</loc><lastmod>2026-11-18</lastmod></url>"
            "<url><loc>https://example.invalid/b</loc><lastmod>2026-10-05</lastmod></url>"
            "<url><loc>https://example.invalid/c</loc><lastmod>2026-09-20</lastmod></url>"
            "<url><loc>https://example.invalid/d</loc><lastmod>2026-08-12</lastmod></url>"
            "</urlset>"
        )
        pages = [
            {
                "url": "https://example.invalid/",
                "datePublished": "2026-06-01",
                "dateModified": "2026-12-10",
            }
        ]
        rep = audit_freshness_integrity(sitemap_xml=xml, pages=pages, reference_date=REF_DATE)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["findings"], [])
        self.assertFalse(rep["sitemap"]["uniform_lastmod_suspected"])

    def test_uniform_build_date_flagged_and_small_sitemap_clean(self):
        uniform_xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://example.invalid/1</loc><lastmod>2026-12-16T01:00:01Z</lastmod></url>"
            "<url><loc>https://example.invalid/2</loc><lastmod>2026-12-16T01:00:02Z</lastmod></url>"
            "<url><loc>https://example.invalid/3</loc><lastmod>2026-12-16T01:00:03Z</lastmod></url>"
            "<url><loc>https://example.invalid/4</loc><lastmod>2026-12-16</lastmod></url>"
            "<url><loc>https://example.invalid/5</loc><lastmod>2026-11-01</lastmod></url>"
            "</urlset>"
        )
        rep = audit_freshness_integrity(sitemap_xml=uniform_xml, reference_date=REF_DATE)
        self.assertFalse(rep["ok"])
        self.assertTrue(rep["sitemap"]["uniform_lastmod_suspected"])
        self.assertEqual(rep["summary"]["sitemap_uniform_lastmod"], 1)
        f = rep["findings"][0]
        self.assertEqual(f["code"], "sitemap_uniform_lastmod")
        self.assertEqual(f["severity"], "medium")
        self.assertIn("Section 9.4", f["message"])

        small_xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://example.invalid/1</loc><lastmod>2026-12-16</lastmod></url>"
            "<url><loc>https://example.invalid/2</loc><lastmod>2026-12-16</lastmod></url>"
            "<url><loc>https://example.invalid/3</loc><lastmod>2026-12-16</lastmod></url>"
            "<url><loc>https://example.invalid/4</loc><lastmod>2026-12-16</lastmod></url>"
            "</urlset>"
        )
        small_rep = audit_freshness_integrity(sitemap_xml=small_xml, reference_date=REF_DATE)
        self.assertTrue(small_rep["ok"])
        self.assertEqual(small_rep["findings"], [])

    def test_future_dates_order_invalid_and_mismatch(self):
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://example.invalid/future</loc><lastmod>2026-12-20</lastmod></url>"
            "<url><loc>https://example.invalid/skew-ok</loc><lastmod>2026-12-18</lastmod></url>"
            "<url><loc>https://example.invalid/mismatch</loc><lastmod>2026-12-15</lastmod></url>"
            "</urlset>"
        )
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article",'
            '"datePublished":"2026-11-10","dateModified":"2026-10-01"}'
            "</script></head><body><h1>Test</h1></body></html>"
        )
        rep = audit_freshness_integrity(
            sitemap_xml=xml,
            pages=[{"url": "https://example.invalid/mismatch", "html": html}],
            reference_date=REF_DATE,
        )
        self.assertFalse(rep["ok"])
        codes = {f["code"] for f in rep["findings"]}
        self.assertEqual(
            codes,
            {"freshness_future_date", "schema_date_order_invalid", "schema_date_modified_mismatch"},
        )
        self.assertEqual(rep["summary"]["freshness_future_date"], 1)

    def test_cli_freshness_integrity_outputs_json_and_md_and_fail_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            sm = cwd / "sitemap.xml"
            sm.write_text(
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                + "".join(
                    f"<url><loc>https://example.invalid/p{i}</loc><lastmod>2026-12-15</lastmod></url>"
                    for i in range(5)
                )
                + "</urlset>",
                encoding="utf-8",
            )
            out_json = cwd / "out.json"
            out_md = cwd / "out.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "parapro_aeo",
                    "freshness-integrity",
                    "--sitemap",
                    str(sm),
                    "--reference-date",
                    REF_DATE,
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--fail-on-error",
                ],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["summary"]["sitemap_uniform_lastmod"], 1)
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("# QRG Section 9.4 Freshness Integrity Audit", md_text)
            self.assertIn("sitemap_uniform_lastmod", md_text)

    def test_m7_rejects_invalid_timezone_offset_minutes(self):
        bad_ts = "2026-12-18T23:00:00-00:75"
        self.assertFalse(valid_w3c_date(bad_ts))
        self.assertEqual(parse_iso_calendar_date(bad_ts), (None, None))
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>https://example.invalid/tz-bad</loc><lastmod>{bad_ts}</lastmod></url>"
            "</urlset>"
        )
        rep = audit_freshness_integrity(sitemap_xml=xml, reference_date=REF_DATE)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["findings"], [])

    def test_m8_deduplicates_sitemap_urls_before_uniform_lastmod(self):
        dup_xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(
                "<url><loc>https://example.invalid/same</loc><lastmod>2026-12-16</lastmod></url>"
                for _ in range(5)
            )
            + "</urlset>"
        )
        rep = audit_freshness_integrity(sitemap_xml=dup_xml, reference_date=REF_DATE)
        self.assertTrue(rep["ok"])
        self.assertFalse(rep["sitemap"]["uniform_lastmod_suspected"])
        self.assertEqual(rep["sitemap"]["distinct_lastmod_urls"], 1)
        self.assertEqual(rep["findings"], [])

    def test_m9_inline_page_sitemap_lastmod_future_validated_and_deduplicated(self):
        rep = audit_freshness_integrity(
            pages=[{"url": "https://example.invalid/inline", "sitemap_lastmod": "2026-12-25"}],
            reference_date=REF_DATE,
        )
        self.assertFalse(rep["ok"])
        future = [f for f in rep["findings"] if f["code"] == "freshness_future_date"]
        self.assertEqual(len(future), 1)
        self.assertEqual(future[0]["field"], "sitemap:lastmod")
        self.assertEqual(future[0]["severity"], "high")

        # Same future date in BOTH sitemap XML and inline page must deduplicate to 1 finding
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://example.invalid/inline</loc><lastmod>2026-12-25</lastmod></url>"
            "</urlset>"
        )
        dedup = audit_freshness_integrity(
            sitemap_xml=xml,
            pages=[{"url": "https://example.invalid/inline", "sitemap_lastmod": "2026-12-25"}],
            reference_date=REF_DATE,
        )
        self.assertEqual(dedup["summary"]["freshness_future_date"], 1)

        # CLI --fail-on-error must exit 1 for inline future sitemap_lastmod
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            pages_file = cwd / "pages.json"
            pages_file.write_text(
                json.dumps([{"url": "https://example.invalid/inline", "sitemap_lastmod": "2026-12-25"}]),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "parapro_aeo",
                    "freshness-integrity",
                    "--pages",
                    str(pages_file),
                    "--reference-date",
                    REF_DATE,
                    "--fail-on-error",
                ],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)

    def test_m10_foreign_vocab_graph_ignored_while_unspecified_and_schema_checked(self):
        foreign_html = (
            '<html><head><script type="application/ld+json">'
            '{"@context":{"@vocab":"https://other.invalid/vocab#"},'
            '"@graph":[{"@type":"Thing","dateModified":"2027-01-01"}]}'
            "</script></head><body><h1>Foreign</h1></body></html>"
        )
        rep_foreign = audit_freshness_integrity(
            pages=[{"url": "https://example.invalid/foreign", "html": foreign_html}],
            reference_date=REF_DATE,
        )
        self.assertTrue(rep_foreign["ok"])
        self.assertEqual(rep_foreign["findings"], [])

        schema_html = (
            '<html><head><script type="application/ld+json">'
            '{"@context":{"@vocab":"https://schema.org/"},'
            '"@graph":[{"@type":"Article","dateModified":"2027-01-01"}]}'
            "</script></head><body><h1>Schema</h1></body></html>"
        )
        rep_schema = audit_freshness_integrity(
            pages=[{"url": "https://example.invalid/schema", "html": schema_html}],
            reference_date=REF_DATE,
        )
        self.assertFalse(rep_schema["ok"])
        self.assertEqual(rep_schema["summary"]["freshness_future_date"], 1)

    def test_m11_jsonld_value_objects_extracted(self):
        val_obj_html = (
            '<html><head><script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article",'
            '"dateModified":{"@value":"2027-01-01","@type":"http://www.w3.org/2001/XMLSchema#date"}}'
            "</script></head><body><h1>ValObj</h1></body></html>"
        )
        rep = audit_freshness_integrity(
            pages=[{"url": "https://example.invalid/valobj", "html": val_obj_html}],
            reference_date=REF_DATE,
        )
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["summary"]["freshness_future_date"], 1)
        self.assertEqual(rep["findings"][0]["value"], "2027-01-01")

    def test_n1_mixed_date_only_and_same_day_positive_offset_not_false_inverted(self):
        rep_same_day = audit_freshness_integrity(
            pages=[
                {
                    "url": "https://example.invalid/n1",
                    "datePublished": "2026-12-10",
                    "dateModified": "2026-12-10T00:10:00+01:00",
                }
            ],
            reference_date=REF_DATE,
        )
        self.assertTrue(rep_same_day["ok"])
        self.assertEqual(rep_same_day["findings"], [])

        # Truly earlier day across both local and UTC still flagged
        rep_earlier = audit_freshness_integrity(
            pages=[
                {
                    "url": "https://example.invalid/n1-bad",
                    "datePublished": "2026-12-10",
                    "dateModified": "2026-12-09T23:50:00+01:00",
                }
            ],
            reference_date=REF_DATE,
        )
        self.assertFalse(rep_earlier["ok"])
        self.assertEqual(rep_earlier["summary"]["schema_date_order_invalid"], 1)


if __name__ == "__main__":
    unittest.main()
