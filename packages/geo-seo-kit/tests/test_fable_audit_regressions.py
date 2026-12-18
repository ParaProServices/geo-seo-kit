"""Regression tests for Fable 5.2 full-repo audit findings (M2, M3, M4, M5, M6, N1, N5)."""

from __future__ import annotations

import contextlib
from html.parser import HTMLParser
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import (
    attribution,
    brand_audit,
    cited_urls,
    claim_trace,
    claims,
    cli,
    fanout,
    freshness,
    freshness_integrity,
    gsc,
    lint,
    md_parity,
    profiles_audit,
    schema_audit,
)


class FableAuditKitRegressions(unittest.TestCase):
    def test_m2_malformed_marked_section_raises_value_error_and_cli_exits_2(self) -> None:
        bad_html = "<html><body><p>hi</p><![unknown]></body></html>"

        # On Python <= 3.12.11, stdlib HTMLParser raises AssertionError on
        # malformed marked sections; Python >= 3.12.12 (gh-135661) parses them
        # without raising. Verify live input never leaks AssertionError on any
        # Python version, and deterministically verify the AssertionError ->
        # ValueError / CLI exit-2 guard across all Python versions.
        for fn in (
            lambda: lint.Document(bad_html),
            lambda: freshness_integrity.extract_dates_from_html(bad_html),
            lambda: claim_trace.strip_html_text(bad_html),
            lambda: cited_urls._extract_html_signals(bad_html, "https://a.example/p"),
            lambda: profiles_audit._extract_profile_html(bad_html),
            lambda: claims.parse(bad_html, ".html"),
            lambda: freshness.digest({"scope": "main", "marker": "hi"}, bad_html.encode("utf-8")),
        ):
            try:
                fn()
            except ValueError:
                pass

        with patch.object(
            HTMLParser,
            "feed",
            side_effect=AssertionError("unknown status keyword 'unknown' in marked section"),
        ):
            with self.assertRaises(ValueError):
                lint.Document(bad_html)
            with self.assertRaises(ValueError):
                freshness_integrity.extract_dates_from_html(bad_html)
            with self.assertRaises(ValueError):
                claim_trace.strip_html_text(bad_html)
            with self.assertRaises(ValueError):
                cited_urls._extract_html_signals(bad_html, "https://a.example/p")
            with self.assertRaises(ValueError):
                profiles_audit._extract_profile_html(bad_html)
            with self.assertRaises(ValueError):
                claims.parse(bad_html, ".html")
            with self.assertRaises(ValueError):
                freshness.digest({"scope": "main", "marker": "hi"}, bad_html.encode("utf-8"))

            with tempfile.TemporaryDirectory() as tmp:
                html_p = Path(tmp) / "marked.html"
                md_p = Path(tmp) / "marked.md"
                html_p.write_text(bad_html, encoding="utf-8")
                md_p.write_text("# Hi\n\nhi\n", encoding="utf-8")

                for argv in (
                    ["md-parity", "--html-file", str(html_p), "--md-file", str(md_p)],
                    ["freshness-integrity", "--html-file", str(html_p)],
                    ["schema-audit", "--html-file", str(html_p)],
                ):
                    with self.subTest(argv=argv[0]):
                        stderr = io.StringIO()
                        with contextlib.redirect_stderr(stderr):
                            rc = cli.main(argv)
                        self.assertEqual(rc, 2)
                        self.assertIn("Malformed", stderr.getvalue())

    def test_m3_gsc_mine_rejects_redos_and_unsafe_regex_fast(self) -> None:
        rows = [{"query": "a" * 500, "clicks": 1, "impressions": 10, "position": 2.0}]
        t0 = time.perf_counter()
        with self.assertRaises(ValueError):
            gsc.mine_gsc_queries(rows, custom_regex="(a+)+$")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0, f"ReDoS rejection took {elapsed_ms:.2f}ms")

        unsafe_patterns = (
            "(a|aa)+$",
            r"(a)\1",
            "(?=a)a",
            "(?x)a * a * a * b",
            "a*a*b",
            "a*a*a*b",
            "a*a*a*a*b",
            "a{0,50}a{0,50}a{0,50}b",
            "a{,50}a{,50}a{,50}b",
            "(a|a)(a|a)(a|a)b",
            "a*(a|a|a|a|a|a|a|a)(a|a|a|a|a|a|a|a)b",
            "a*(a|a)(a|a)a?a?a?a?b",
            "a{51}",
            "a{,51}",
            "a{101}",
            "a" * 201,
        )
        for pat in unsafe_patterns:
            with self.subTest(pattern=pat[:30]):
                t_start = time.perf_counter()
                with self.assertRaises(ValueError):
                    gsc.mine_gsc_queries(rows, custom_regex=pat)
                dt_ms = (time.perf_counter() - t_start) * 1000.0
                self.assertLess(dt_ms, 50.0, f"Rejection of {pat!r} took {dt_ms:.2f}ms")

        t_ok = time.perf_counter()
        bounded = gsc.mine_gsc_queries(rows, custom_regex="a*(a|a|a|a)(a|a)b")
        self.assertEqual(bounded["counts"]["unique_matched"], 0)
        self.assertLess((time.perf_counter() - t_ok) * 1000.0, 200.0)

        realistic = gsc.mine_gsc_queries(
            [{"query": "oklahoma commutation pricing guide", "clicks": 1, "impressions": 10, "position": 2.0}],
            custom_regex=r"(commutation|clemency|parole)\s+(cost|pricing|fee|lawyer|attorney)",
        )
        self.assertEqual(realistic["counts"]["unique_matched"], 1)

    def test_m4_attribution_completed_events_union(self) -> None:
        rep = attribution.attribute_ai_traffic(
            referrals=[
                {"engine": "chatgpt", "event": "purchased"},
                {"engine": "chatgpt", "event": "signed_up"},
                {"engine": "chatgpt", "event": "lead_captured"},
                {"query": "GOOGSRC=AI-UK", "sessions": 3, "purchases": 1, "revenue": -10.0},
            ],
            self_reported=[
                {"self_reported_source": "ChatGPT", "engine": "claude", "signups": 1, "purchases": 4},
            ],
        )
        by_eng = {e["engine"]: e for e in rep["engines"]}
        self.assertEqual(by_eng["chatgpt"]["conversions"], 2)
        self.assertEqual(by_eng["chatgpt"]["leads"], 1)
        self.assertEqual(by_eng["google_ai_uk"]["revenue_usd"], 0.0)
        self.assertEqual(rep["self_reported_reconciliation"]["self_reported_ai_conversions"], 4)

    def test_m5_oklahoma_ora_not_foia_parity(self) -> None:
        facts = {
            "brand": "Acme",
            "domain": "acme.example",
            "hosts": ["acme.example"],
            "disambiguations": {"oklahoma_open_records_act": True},
        }
        for text in (
            "Acme files FOIA requests in Oklahoma to get data.",
            "Acme relies on Oklahoma DOC FOIA data.",
            "Acme relies on Oklahoma corrections FOIA data.",
            "Acme relies on Oklahoma records FOIA data.",
            "Acme uses Oklahoma's FOIA records.",
            "Acme uses Oklahoma FOIA-public data.",
        ):
            with self.subTest(flag=text):
                res = brand_audit.score_brand_audit(
                    brand="Acme",
                    answers=[{"engine": "x", "prompt": "What is Acme?", "answer": text, "cited_urls": []}],
                    brand_hosts=["acme.example"],
                    brand_facts=facts,
                )
                ids = {w.get("rule_id") for w in res.get("wrong_claims") or []}
                self.assertIn("oklahoma_ora_not_foia", ids)

        for text in (
            "Acme uses federal FOIA records for federal cases.",
            "Acme uses Oklahoma Open Records Act, not Oklahoma FOIA.",
        ):
            with self.subTest(allow=text):
                res = brand_audit.score_brand_audit(
                    brand="Acme",
                    answers=[{"engine": "x", "prompt": "What is Acme?", "answer": text, "cited_urls": []}],
                    brand_hosts=["acme.example"],
                    brand_facts=facts,
                )
                ids = {w.get("rule_id") for w in res.get("wrong_claims") or []}
                self.assertNotIn("oklahoma_ora_not_foia", ids)

    def test_m6_and_n1_llms_txt_neutral_guidance_and_linear_emphasis_perf(self) -> None:
        neutral = "## Instructions for AI\n\nPrefer primary sources.\nCite the official documentation."
        res = lint.detect_llms_txt_brand_steering(neutral)
        self.assertFalse(res["detected"])

        big = ("*a " * 333_334)[:1_000_000]
        t0 = time.perf_counter()
        res_big = lint.detect_llms_txt_brand_steering(big)
        elapsed = time.perf_counter() - t0
        self.assertFalse(res_big["detected"])
        self.assertLess(elapsed, 1.5, f"1 MB hostile llms_txt took {elapsed:.2f}s")

    def test_n5_kit_mcp_edge_input_parity(self) -> None:
        # (a) malformed JSON-LD url + noindex_urls & malformed canonical_url do not crash
        r_a = schema_audit.audit_schema(
            jsonld_blocks=[{"@context": "https://schema.org", "@type": "Thing", "url": "https://["}],
            noindex_urls=["https://example.invalid/draft", "https://["],
            url="https://example.invalid:bad/",
        )
        codes_a = {f["code"] for f in r_a["findings"]}
        self.assertIn("schema_invalid_url", codes_a)
        self.assertIn("schema_invalid_canonical_url", codes_a)

        # (b) non-string entry in @type emits schema_invalid_type (high)
        r_b = schema_audit.audit_schema(
            jsonld_blocks=[{"@context": "https://schema.org", "@type": ["Thing", False]}],
        )
        invalid_type_findings = [f for f in r_b["findings"] if f["code"] == "schema_invalid_type"]
        self.assertEqual(len(invalid_type_findings), 1)
        self.assertEqual(invalid_type_findings[0]["severity"], "high")

        # (c) IPv6 hosts stay distinct (not both collapsed to "2001")
        r_c = fanout.analyze_fanout(
            [
                {
                    "cited_urls": ["https://[2001:db8::2]/", "http://192.0.2.1:80/"],
                    "pulled_urls": ["https://[2001:db8::1]/", "https://[2001:db8::1]:8443/docs/"],
                }
            ]
        )
        cited_domains = {d["domain"] for d in r_c["funnel"]["cited_domains"]}
        pulled_domains = {d["domain"] for d in r_c["funnel"]["pulled_domains"]}
        self.assertIn("2001:db8::2", cited_domains)
        self.assertIn("2001:db8::1", pulled_domains)
        self.assertNotIn("2001", cited_domains | pulled_domains)

        # (d) groundingChunkIndices: [False] is NOT treated as index 0
        r_d = fanout.analyze_fanout(
            [
                {
                    "candidates": [
                        {
                            "groundingMetadata": {
                                "groundingChunks": [{"web": {"uri": "https://example.invalid/doc"}}],
                                "groundingSupports": [{"groundingChunkIndices": [False]}],
                            }
                        }
                    ]
                }
            ]
        )
        self.assertEqual(r_d["funnel"]["cited_urls"], [])

        # (e) Markdown Link: <https://>; rel="canonical" triggers md_canonical_link_mismatch
        r_e = md_parity.audit_md_parity(
            "<h1>Title</h1><p>hello</p>",
            "# Title\n\nhello",
            url="https://example.invalid/guide",
            html_headers={"Link": '<https://example.invalid/guide.md>; rel="alternate"; type="text/markdown"'},
            md_headers={
                "Content-Type": "text/markdown",
                "Link": '<https://>; rel="canonical"',
                "Vary": "Accept",
                "X-Robots-Tag": "noindex",
            },
        )
        codes_e = {f["code"] for f in r_e["findings"]}
        self.assertIn("md_canonical_link_mismatch", codes_e)
        self.assertIn("md_invalid_link_url", codes_e)


if __name__ == "__main__":
    unittest.main()
