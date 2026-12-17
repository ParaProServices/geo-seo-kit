"""Unit tests for QRG Section 9.4 Freshness Integrity Audit in geo-seo-site-verify."""

from datetime import date
import json
import unittest
from unittest.mock import patch

import aeo_site_setup_verifier as v

HOST = "example.invalid"
ROOT = "https://" + HOST
SEED = ROOT + "/"
REF_DATE = date(2026, 12, 17)


def _xml_response(xml_body, url=ROOT + "/sitemap.xml"):
    return v.Response(url, 200, xml_body.encode("utf-8"), "application/xml")


def _html_response(html_body, url=SEED):
    return v.Response(url, 200, html_body.encode("utf-8"), "text/html", "utf-8")


def _plain_response(text_body, url):
    return v.Response(url, 200, text_body.encode("utf-8"), "text/plain", "utf-8")


class FreshnessIntegrityTests(unittest.TestCase):
    def test_honest_varied_dates_pass(self):
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/</loc><lastmod>2026-12-10</lastmod></url>"
            f"<url><loc>{ROOT}/a</loc><lastmod>2026-11-28</lastmod></url>"
            f"<url><loc>{ROOT}/b</loc><lastmod>2026-10-15</lastmod></url>"
            f"<url><loc>{ROOT}/c</loc><lastmod>2026-09-02</lastmod></url>"
            f"<url><loc>{ROOT}/d</loc><lastmod>2026-08-19</lastmod></url>"
            "</urlset>"
        )
        page_html = (
            '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Home</title><link rel="canonical" href="{SEED}">'
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Guide",'
            '"datePublished":"2026-06-01","dateModified":"2026-12-10"}'
            "</script></head><body><h1>Home</h1><p>Substantive copy.</p></body></html>"
        )
        page_rep, _ = v.read_page(_html_response(page_html))
        res = v.audit_freshness_integrity(
            sitemap_xml=xml,
            pages=[page_rep],
            reference_date=REF_DATE,
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["uniform_lastmod_suspected"])
        self.assertEqual(res["findings"], [])

    def test_uniform_build_date_sitemap_flagged_at_80_pct_and_same_calendar_day(self):
        # 4 of 5 = exact 80% threshold, with distinct UTC seconds on the same YYYY-MM-DD build day
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/p1</loc><lastmod>2026-12-16T08:00:01Z</lastmod></url>"
            f"<url><loc>{ROOT}/p2</loc><lastmod>2026-12-16T08:00:02Z</lastmod></url>"
            f"<url><loc>{ROOT}/p3</loc><lastmod>2026-12-16T08:00:03Z</lastmod></url>"
            f"<url><loc>{ROOT}/p4</loc><lastmod>2026-12-16</lastmod></url>"
            f"<url><loc>{ROOT}/p5</loc><lastmod>2026-10-01</lastmod></url>"
            "</urlset>"
        )
        sm = v.sitemap(_xml_response(xml), reference_date=REF_DATE)
        self.assertTrue(sm["uniform_lastmod_suspected"])
        self.assertEqual(sm["uniform_lastmod_date"], "2026-12-16")
        self.assertEqual(sm["uniform_lastmod_share_pct"], 80.0)

        res = v.audit_freshness_integrity(sitemap_xml=xml, reference_date=REF_DATE)
        self.assertFalse(res["ok"])
        self.assertTrue(res["uniform_lastmod_suspected"])
        uniform = [f for f in res["findings"] if f["code"] == "sitemap_uniform_lastmod"]
        self.assertEqual(len(uniform), 1)
        self.assertEqual(uniform[0]["severity"], "medium")
        self.assertIn("Section 9.4", uniform[0]["message"])
        self.assertIn("Dec 10, 2026", uniform[0]["message"])

    def test_small_sitemap_under_5_urls_no_false_positive(self):
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/p1</loc><lastmod>2026-12-16</lastmod></url>"
            f"<url><loc>{ROOT}/p2</loc><lastmod>2026-12-16</lastmod></url>"
            f"<url><loc>{ROOT}/p3</loc><lastmod>2026-12-16</lastmod></url>"
            f"<url><loc>{ROOT}/p4</loc><lastmod>2026-12-16</lastmod></url>"
            "</urlset>"
        )
        sm = v.sitemap(_xml_response(xml), reference_date=REF_DATE)
        self.assertFalse(sm["uniform_lastmod_suspected"])
        res = v.audit_freshness_integrity(sitemap_xml=xml, reference_date=REF_DATE)
        self.assertTrue(res["ok"])
        self.assertEqual(res["findings"], [])

    def test_future_dates_flagged_with_one_day_timezone_grace(self):
        # REF_DATE is 2026-12-17 -> 2026-12-18 (today + 1) is allowed; 2026-12-19 (> today + 1) is HIGH
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/ok-skew</loc><lastmod>2026-12-18</lastmod></url>"
            f"<url><loc>{ROOT}/future-sm</loc><lastmod>2026-12-19</lastmod></url>"
            "</urlset>"
        )
        page_html = (
            "<!doctype html><html><head><title>Future</title>"
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Future",'
            '"datePublished":"2026-12-20","dateModified":"2026-12-25"}'
            "</script></head><body><h1>Future</h1><p>Body text.</p></body></html>"
        )
        page_rep, _ = v.read_page(_html_response(page_html, url=ROOT + "/future-page"))
        res = v.audit_freshness_integrity(
            sitemap_xml=xml,
            pages=[page_rep],
            reference_date=REF_DATE,
        )
        self.assertFalse(res["ok"])
        future = [f for f in res["findings"] if f["code"] == "freshness_future_date"]
        self.assertEqual(len(future), 3)
        self.assertTrue(all(f["severity"] == "high" for f in future))
        self.assertEqual(
            {f["field"] for f in future},
            {"sitemap:lastmod", "jsonld:datePublished", "jsonld:dateModified"},
        )
        # Ensure +1 day timezone skew was NOT flagged
        self.assertNotIn("2026-12-18", {f["value"] for f in future})

    def test_schema_date_order_invalid_flagged(self):
        page_html = (
            "<!doctype html><html><head><title>Reversed</title>"
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Reversed",'
            '"datePublished":"2026-11-15","dateModified":"2026-10-01"}'
            "</script></head><body><h1>Reversed</h1><p>Body text.</p></body></html>"
        )
        page_rep, _ = v.read_page(_html_response(page_html, url=ROOT + "/reversed"))
        res = v.audit_freshness_integrity(pages=[page_rep], reference_date=REF_DATE)
        self.assertFalse(res["ok"])
        order = [f for f in res["findings"] if f["code"] == "schema_date_order_invalid"]
        self.assertEqual(len(order), 1)
        self.assertEqual(order[0]["severity"], "medium")
        self.assertEqual(order[0]["datePublished"], "2026-11-15")
        self.assertEqual(order[0]["dateModified"], "2026-10-01")

    def test_schema_date_modified_mismatch_over_30_days_vs_within_30_days(self):
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/stale-schema</loc><lastmod>2026-12-15</lastmod></url>"
            f"<url><loc>{ROOT}/aligned-schema</loc><lastmod>2026-12-15</lastmod></url>"
            "</urlset>"
        )
        stale_html = (
            "<!doctype html><html><head><title>Stale</title>"
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Stale",'
            '"datePublished":"2026-01-01","dateModified":"2026-10-01"}'
            "</script></head><body><h1>Stale</h1><p>Copy.</p></body></html>"
        )
        aligned_html = (
            "<!doctype html><html><head><title>Aligned</title>"
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Aligned",'
            '"datePublished":"2026-01-01","dateModified":"2026-11-15"}'
            "</script></head><body><h1>Aligned</h1><p>Copy.</p></body></html>"
        )
        p_stale, _ = v.read_page(_html_response(stale_html, url=ROOT + "/stale-schema"))
        p_aligned, _ = v.read_page(_html_response(aligned_html, url=ROOT + "/aligned-schema"))
        res = v.audit_freshness_integrity(
            sitemap_xml=xml,
            pages=[p_stale, p_aligned],
            reference_date=REF_DATE,
        )
        mismatches = [f for f in res["findings"] if f["code"] == "schema_date_modified_mismatch"]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["url"], ROOT + "/stale-schema")
        self.assertEqual(mismatches[0]["severity"], "low")
        self.assertEqual(mismatches[0]["drift_days"], 75)

    def test_verify_setup_and_mcp_handle_tool_wire_freshness_findings_without_duplication(self):
        sm_xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{SEED}</loc><lastmod>2026-12-15</lastmod></url>"
            f"<url><loc>{ROOT}/p1</loc><lastmod>2026-12-15</lastmod></url>"
            f"<url><loc>{ROOT}/p2</loc><lastmod>2026-12-15</lastmod></url>"
            f"<url><loc>{ROOT}/p3</loc><lastmod>2026-12-15</lastmod></url>"
            f"<url><loc>{ROOT}/p4</loc><lastmod>2026-12-15</lastmod></url>"
            "</urlset>"
        )
        seed_html = (
            '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Home</title><link rel="canonical" href="{SEED}">'
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Home",'
            '"datePublished":"2026-09-10","dateModified":"2026-08-01"}'
            "</script></head><body><h1>Home</h1><p>Hello world.</p></body></html>"
        )
        routes = {
            ROOT + "/robots.txt": _plain_response(f"User-agent: *\nAllow: /\nSitemap: {ROOT}/sitemap.xml\n", ROOT + "/robots.txt"),
            SEED: _html_response(seed_html, url=SEED),
            ROOT + "/llms.txt": _plain_response("# Example\n", ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": _plain_response("# Example Full\n", ROOT + "/llms-full.txt"),
            ROOT + "/sitemap.xml": _xml_response(sm_xml),
        }
        dns_fix = {
            HOST: ["v=spf1 -all"],
            "_dmarc." + HOST: ["v=DMARC1; p=reject; rua=mailto:d@example.invalid"],
        }

        def fake_get_once(url, **_kwargs):
            return routes[url]

        with (
            patch.object(v, "get_once", side_effect=fake_get_once),
            patch.object(v, "dns_report", return_value=v.dns_report(HOST, dns_fix)),
        ):
            mcp_out = v.handle_tool(
                "verify-setup",
                {"url": SEED, "delay": 0.25},
                allowed_hosts=[HOST],
            )
        self.assertFalse(mcp_out["isError"])
        rep = json.loads(mcp_out["content"][0]["text"])
        self.assertIn("freshness_integrity", rep)
        codes = [f["code"] for f in rep["findings"]]
        self.assertEqual(codes.count("sitemap_uniform_lastmod"), 1)
        self.assertEqual(codes.count("schema_date_order_invalid"), 1)
        self.assertEqual(codes.count("schema_date_modified_mismatch"), 1)


if __name__ == "__main__":
    unittest.main()
