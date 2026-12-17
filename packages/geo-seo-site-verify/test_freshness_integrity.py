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

    def test_m7_rejects_invalid_timezone_offset_minutes(self):
        bad_ts = "2026-12-18T23:00:00-00:75"
        self.assertFalse(v.valid_date(bad_ts))
        self.assertEqual(v._parse_iso_calendar_date(bad_ts), (None, None))
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/tz-bad</loc><lastmod>{bad_ts}</lastmod></url>"
            "</urlset>"
        )
        res = v.audit_freshness_integrity(sitemap_xml=xml, reference_date=REF_DATE)
        self.assertTrue(res["ok"])
        self.assertEqual(res["findings"], [])

    def test_m8_deduplicates_sitemap_urls_before_uniform_lastmod(self):
        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(
                f"<url><loc>{ROOT}/dup</loc><lastmod>2026-12-16</lastmod></url>"
                for _ in range(5)
            )
            + "</urlset>"
        )
        sm = v.sitemap(_xml_response(xml), reference_date=REF_DATE)
        self.assertFalse(sm["uniform_lastmod_suspected"])
        self.assertEqual(sm["distinct_lastmod_urls"], 1)
        res = v.audit_freshness_integrity(sitemap_xml=xml, reference_date=REF_DATE)
        self.assertTrue(res["ok"])
        self.assertEqual(res["findings"], [])

    def test_m9_inline_page_sitemap_lastmod_future_validated_and_deduplicated(self):
        res = v.audit_freshness_integrity(
            pages=[{"url": ROOT + "/inline", "sitemap_lastmod": "2026-12-25"}],
            reference_date=REF_DATE,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["future_date_count"], 1)
        self.assertEqual(res["findings"][0]["field"], "sitemap:lastmod")
        self.assertEqual(res["findings"][0]["severity"], "high")

        xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{ROOT}/inline</loc><lastmod>2026-12-25</lastmod></url>"
            "</urlset>"
        )
        dedup = v.audit_freshness_integrity(
            sitemap_xml=xml,
            pages=[{"url": ROOT + "/inline", "sitemap_lastmod": "2026-12-25"}],
            reference_date=REF_DATE,
        )
        self.assertEqual(dedup["future_date_count"], 1)
        self.assertEqual(len([f for f in dedup["findings"] if f["code"] == "freshness_future_date"]), 1)

    def test_m10_and_m11_foreign_vocab_ignored_and_jsonld_value_objects_supported(self):
        foreign_html = (
            "<!doctype html><html><head><title>Foreign</title>"
            '<script type="application/ld+json">'
            '{"@context":{"@vocab":"https://other.invalid/vocab#"},'
            '"@graph":[{"@type":"Thing","dateModified":"2027-01-01"}]}'
            "</script></head><body><h1>Foreign</h1></body></html>"
        )
        p_foreign, _ = v.read_page(_html_response(foreign_html, url=ROOT + "/foreign"))
        res_foreign = v.audit_freshness_integrity(pages=[p_foreign], reference_date=REF_DATE)
        self.assertTrue(res_foreign["ok"])
        self.assertEqual(res_foreign["findings"], [])

        val_obj_html = (
            "<!doctype html><html><head><title>ValObj</title>"
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article",'
            '"dateModified":{"@value":"2027-01-01","@type":"http://www.w3.org/2001/XMLSchema#date"}}'
            "</script></head><body><h1>ValObj</h1></body></html>"
        )
        p_val, _ = v.read_page(_html_response(val_obj_html, url=ROOT + "/valobj"))
        res_val = v.audit_freshness_integrity(pages=[p_val], reference_date=REF_DATE)
        self.assertFalse(res_val["ok"])
        self.assertEqual(res_val["future_date_count"], 1)
        self.assertEqual(res_val["findings"][0]["value"], "2027-01-01")

    def test_m12_iso_string_reference_date_honored_and_invalid_rejected(self):
        res = v.audit_freshness_integrity(
            pages=[{"url": ROOT + "/old-ref", "dateModified": "2001-01-10"}],
            reference_date="2001-01-01",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["reference_date_utc"], "2001-01-01")
        self.assertEqual(res["future_date_count"], 1)

        with self.assertRaises(ValueError):
            v.audit_freshness_integrity(
                pages=[{"url": ROOT + "/bad-ref", "dateModified": "2026-12-01"}],
                reference_date="not-a-date",
            )

    def test_m13_full_evaluation_beyond_50_records_2000_urls_and_20_future_dates(self):
        # 1. Inverted JSON-LD pair at record #51 must be detected
        graph = [
            {"@type": "Article", "datePublished": "2026-01-01", "dateModified": "2026-06-01"}
            for _ in range(50)
        ]
        graph.append({"@type": "Article", "datePublished": "2026-11-15", "dateModified": "2026-10-01"})
        html_51 = (
            "<!doctype html><html><head><title>Many</title>"
            '<script type="application/ld+json">'
            + json.dumps({"@context": "https://schema.org", "@graph": graph})
            + "</script></head><body><h1>Many</h1></body></html>"
        )
        page_51, _ = v.read_page(_html_response(html_51, url=ROOT + "/many"))
        res_51 = v.audit_freshness_integrity(pages=[page_51], reference_date=REF_DATE)
        self.assertFalse(res_51["ok"])
        self.assertEqual(res_51["date_order_invalid_count"], 1)

        # 2. Seed URL at sitemap position #2001 must detect 136-day mismatch
        entries_2001 = [
            f"<url><loc>{ROOT}/u{i}</loc><lastmod>2026-{(i % 9) + 1:02d}-{(i % 20) + 1:02d}</lastmod></url>"
            for i in range(2000)
        ]
        entries_2001.append(f"<url><loc>{SEED}</loc><lastmod>2026-12-15</lastmod></url>")
        xml_2001 = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(entries_2001) + "</urlset>"
        seed_html = (
            "<!doctype html><html><head><title>Seed</title>"
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article",'
            '"datePublished":"2026-01-01","dateModified":"2026-08-01"}'
            "</script></head><body><h1>Seed</h1></body></html>"
        )
        seed_page, _ = v.read_page(_html_response(seed_html, url=SEED))
        res_2001 = v.audit_freshness_integrity(sitemap_xml=xml_2001, pages=[seed_page], reference_date=REF_DATE)
        self.assertFalse(res_2001["ok"])
        self.assertEqual(res_2001["date_mismatch_count"], 1)
        mismatches = [f for f in res_2001["findings"] if f["code"] == "schema_date_modified_mismatch"]
        self.assertEqual(mismatches[0]["drift_days"], 136)

        # 3. 21 future sitemap dates preserve exact future_date_count=21 and expose truncated=True
        xml_21 = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(
                f"<url><loc>{ROOT}/f{i}</loc><lastmod>2027-01-{(i % 28) + 1:02d}</lastmod></url>"
                for i in range(21)
            )
            + "</urlset>"
        )
        res_21 = v.audit_freshness_integrity(sitemap_xml=xml_21, reference_date=REF_DATE)
        self.assertFalse(res_21["ok"])
        self.assertEqual(res_21["future_date_count"], 21)
        self.assertTrue(res_21["truncated"])

    def test_m14_crawl_check_sitemap_urls_retains_lastmod_and_detects_mismatch(self):
        sm_xml = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{SEED}</loc><lastmod>2026-12-15</lastmod></url>"
            "</urlset>"
        )
        seed_html = (
            '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Home</title><link rel="canonical" href="{SEED}">'
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article",'
            '"datePublished":"2026-01-01","dateModified":"2026-08-01"}'
            "</script></head><body><h1>Home</h1><p>Substantive copy.</p></body></html>"
        )
        routes = {
            ROOT + "/robots.txt": _plain_response(
                f"User-agent: *\nAllow: /\nSitemap: {ROOT}/sitemap.xml\n", ROOT + "/robots.txt"
            ),
            SEED: _html_response(seed_html, url=SEED),
            ROOT + "/sitemap.xml": _xml_response(sm_xml),
        }
        with patch.object(v, "get_once", side_effect=lambda u, **_kw: routes[u]), patch.object(v.time, "sleep"):
            rep = v.crawl(SEED, max_pages=5, max_depth=1, delay=0.25, check_sitemap_urls=True)
        self.assertFalse(rep["freshness_integrity"]["ok"])
        self.assertEqual(rep["freshness_integrity"]["date_mismatch_count"], 1)
        mismatches = [f for f in rep["findings"] if f["code"] == "schema_date_modified_mismatch"]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["drift_days"], 136)

    def test_m15_malformed_sitemap_exposes_ok_false_and_sitemap_valid_false(self):
        malformed_xml = "<urlset><url></urlset>"
        res = v.audit_freshness_integrity(sitemap_xml=malformed_xml, reference_date=REF_DATE)
        self.assertFalse(res["ok"])
        self.assertFalse(res["sitemap_valid"])
        self.assertIn("sitemap_error", res)

    def test_n1_mixed_date_only_and_same_day_positive_offset_not_false_inverted(self):
        res_same_day = v.audit_freshness_integrity(
            pages=[
                {
                    "url": ROOT + "/n1",
                    "datePublished": "2026-12-10",
                    "dateModified": "2026-12-10T00:10:00+01:00",
                }
            ],
            reference_date=REF_DATE,
        )
        self.assertTrue(res_same_day["ok"])
        self.assertEqual(res_same_day["findings"], [])

        res_earlier = v.audit_freshness_integrity(
            pages=[
                {
                    "url": ROOT + "/n1-bad",
                    "datePublished": "2026-12-10",
                    "dateModified": "2026-12-09T23:50:00+01:00",
                }
            ],
            reference_date=REF_DATE,
        )
        self.assertFalse(res_earlier["ok"])
        self.assertEqual(res_earlier["date_order_invalid_count"], 1)


if __name__ == "__main__":
    unittest.main()
