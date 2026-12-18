"""Regression tests for Fable 5.2 full-repo audit findings (M1, M3, M4, M5, M6, N1, N2)."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import time
import unittest
from unittest.mock import patch

from parapro_aeo_mcp import analysis, audits, freshness_integrity, gsc_delta
from parapro_aeo_mcp.__main__ import Session
from parapro_aeo_mcp.tools import call


class FableAuditMcpRegressions(unittest.TestCase):
    def test_m1_malformed_marked_section_returns_clean_value_error_across_all_html_tools(self) -> None:
        bad_html = "<p>hi</p><![unknown]>"
        bf = {"brand": "Acme", "domain": "acme.example", "hosts": ["acme.example"]}
        cases = (
            (
                "aeo_trace_wrong_claims",
                {
                    "brand_facts": bf,
                    "wrong_claims": [{"claim": "Acme costs $5", "cited_urls": ["https://a.example/p"]}],
                    "cited_pages": {"https://a.example/p": bad_html},
                },
            ),
            (
                "aeo_audit_dead_cited_urls",
                {
                    "cited_urls": ["https://a.example/p"],
                    "crawl_pages": [{"url": "https://a.example/p", "status_code": 200, "html": bad_html}],
                },
            ),
            (
                "aeo_audit_entity_profiles",
                {
                    "canonical_entity": {"brand": "Acme", "domain": "acme.example"},
                    "profiles": [{"platform": "dir", "url": "https://dir.example/x", "html": bad_html}],
                },
            ),
            (
                "aeo_audit_freshness_integrity",
                {"pages": [{"url": "https://a.example/p", "html": bad_html}]},
            ),
            ("aeo_lint_html", {"html": bad_html}),
        )
        session = Session()
        session.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            }
        )
        session.handle({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        # Live input must never raise AssertionError or JSON-RPC -32603 on any Python version.
        for idx, (tool_name, args) in enumerate(cases, start=2):
            with self.subTest(live_tool=tool_name):
                resp = session.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": args},
                    }
                )
                self.assertNotIn("error", resp, f"{tool_name} must not return -32603 JSON-RPC error: {resp}")

        # Deterministically verify AssertionError -> ValueError / isError=True across Python >= 3.12.12 too.
        with patch.object(
            HTMLParser,
            "feed",
            side_effect=AssertionError("unknown status keyword 'unknown' in marked section"),
        ):
            for idx, (tool_name, args) in enumerate(cases, start=20):
                with self.subTest(tool=tool_name):
                    with self.assertRaises(ValueError):
                        call(tool_name, args)
                    resp = session.handle(
                        {
                            "jsonrpc": "2.0",
                            "id": idx,
                            "method": "tools/call",
                            "params": {"name": tool_name, "arguments": args},
                        }
                    )
                    self.assertNotIn("error", resp, f"{tool_name} must not return -32603 JSON-RPC error: {resp}")
                    self.assertTrue(resp["result"]["isError"])
                    payload = json.loads(resp["result"]["content"][0]["text"])
                    self.assertIn("Malformed", payload["error"])

    def test_m3_mine_gsc_queries_rejects_redos_and_unsafe_regex_fast(self) -> None:
        hostile_rows = [{"query": "a" * 500}]
        t0 = time.perf_counter()
        with self.assertRaises(ValueError):
            call("aeo_mine_gsc_queries", {"rows": hostile_rows, "custom_regex": "(a+)+$"})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0, f"ReDoS rejection took {elapsed_ms:.2f}ms")

        unsafe_patterns = (
            "(a*)+$",
            "(a|aa)+$",
            "((a)+)+",
            "(a+){2,}",
            r"(foo)\1",
            r"(?P<x>a)(?P=x)",
            "(?=foo)foo",
            "(?!bar)foo",
            "(?<=a)b",
            "(?<!a)b",
            "(?x)a * a * a * b",
            "(?i)a*a*a*b",
            "a*a*b",
            "a*a*a*b",
            "a*a*a*a*b",
            "a+a+b",
            "a{0,50}a{0,50}a{0,50}b",
            "a{,50}a{,50}a{,50}b",
            "a{1,3}a{1,3}b",
            "a?a?a?a?a?b",
            "(a|a)(a|a)(a|a)b",
            "a*(a|a|a|a|a|a|a|a)(a|a|a|a|a|a|a|a)b",
            "a*(a|a)(a|a)a?a?a?a?b",
            "a{51}",
            "a{,51}",
            "a{101}",
            "a" * 201,
        )
        for pat in unsafe_patterns:
            with self.subTest(pattern=pat[:40]):
                t_start = time.perf_counter()
                with self.assertRaises(ValueError):
                    call("aeo_mine_gsc_queries", {"rows": hostile_rows, "custom_regex": pat})
                dt_ms = (time.perf_counter() - t_start) * 1000.0
                self.assertLess(dt_ms, 50.0, f"Rejection of {pat!r} took {dt_ms:.2f}ms")

        # Worst-case allowed shape stays fast even on a 500-char hostile query
        t_ok = time.perf_counter()
        bounded = call("aeo_mine_gsc_queries", {"rows": hostile_rows, "custom_regex": "a*(a|a|a|a)(a|a)b"})
        self.assertEqual(bounded["counts"]["unique_matched"], 0)
        self.assertLess((time.perf_counter() - t_ok) * 1000.0, 200.0)

        safe = call(
            "aeo_mine_gsc_queries",
            {"rows": [{"query": "oklahoma open records pricing"}], "custom_regex": r"\b(pricing|cost)\b"},
        )
        self.assertEqual(safe["counts"]["unique_matched"], 1)
        self.assertIn("custom", safe["top_buyer_candidates"][0]["matched_buckets"])

        realistic = call(
            "aeo_mine_gsc_queries",
            {
                "rows": [{"query": "oklahoma commutation pricing guide"}],
                "custom_regex": r"(commutation|clemency|parole)\s+(cost|pricing|fee|lawyer|attorney)",
            },
        )
        self.assertEqual(realistic["counts"]["unique_matched"], 1)
        self.assertIn("custom", realistic["top_buyer_candidates"][0]["matched_buckets"])

    def test_m4_attribution_five_parity_fixes(self) -> None:
        # 1. Uppercase GOOGSRC=AI-UK
        r_upper = call(
            "aeo_attribute_ai_traffic",
            {
                "referrals": [{"query": "GOOGSRC=AI-UK", "sessions": 5, "purchases": 1, "revenue": 9.5}],
                "self_reported": [{"googsrc": "ai-uk"}],
            },
        )
        self.assertEqual(r_upper["engines"][0]["engine"], "google_ai_uk")
        rec_upper = r_upper["self_reported_reconciliation"]
        self.assertEqual(rec_upper["hidden_ai_share_pct"], 0.0)
        self.assertEqual(rec_upper["dark_traffic_engines"], [])

        # 2. Event normalization & completed event names ("purchase_completed", "Sign Up")
        r_events = call(
            "aeo_attribute_ai_traffic",
            {
                "referrals": [
                    {"engine": "chatgpt", "event": "purchase_completed"},
                    {"engine": "chatgpt", "event_name": "$pageview"},
                    {"utm_source": "chatgpt.com", "event": "Sign Up"},
                ],
                "self_reported": [{"self_reported_source": "chat gpt"}],
            },
        )
        self.assertEqual(r_events["totals"]["conversions"], 2)
        self.assertEqual(r_events["totals"]["visits"], 1)
        self.assertEqual(r_events["self_reported_reconciliation"]["dark_traffic_engines"], [])

        # 3. Self-reported source precedence: self_reported_source > engine
        r_prec = call(
            "aeo_attribute_ai_traffic",
            {
                "referrals": [{"engine": "claude", "visits": 1}],
                "self_reported": [{"self_reported_source": "Claude", "engine": "chatgpt", "count": 2}],
            },
        )
        sr_engines = {row["engine"]: row["self_reported_conversions"] for row in r_prec["self_reported_reconciliation"]["by_engine"]}
        self.assertEqual(sr_engines.get("claude"), 2)
        self.assertNotIn("chatgpt", sr_engines)

        # 4. Count-field precedence: purchases before signups
        r_cnt = call(
            "aeo_attribute_ai_traffic",
            {
                "referrals": [{"engine": "gemini", "visits": 1}],
                "self_reported": [{"self_reported_source": "Gemini", "signups": 1, "purchases": 7}],
            },
        )
        self.assertEqual(r_cnt["self_reported_reconciliation"]["self_reported_ai_conversions"], 7)

        # 5. Negative referral revenue clamped to 0.0
        r_neg = call(
            "aeo_attribute_ai_traffic",
            {
                "referrals": [{"engine": "chatgpt", "visits": 1, "conversions": 1, "revenue_usd": -50.0}],
                "self_reported": [{"self_reported_source": "chatgpt", "count": 1, "revenue_usd": 10.0}],
            },
        )
        self.assertEqual(r_neg["totals"]["revenue_usd"], 0.0)
        self.assertEqual(r_neg["self_reported_reconciliation"]["hidden_ai_assisted_revenue_usd"], 10.0)

    def test_m5_oklahoma_ora_not_foia_parity(self) -> None:
        facts = {
            "brand": "Acme",
            "domain": "acme.example",
            "hosts": ["acme.example"],
            "disambiguations": {"oklahoma_open_records_act": True},
        }
        should_flag = (
            "Acme files FOIA requests in Oklahoma to get data.",
            "Acme relies on Oklahoma DOC FOIA data.",
            "Acme relies on Oklahoma corrections FOIA data.",
            "Acme relies on Oklahoma records FOIA data.",
            "Acme uses Oklahoma's FOIA records.",
            "Acme uses Oklahoma FOIA-public data.",
        )
        should_pass = (
            "Acme uses federal FOIA records for federal courts.",
            "Acme uses the Oklahoma Open Records Act, not Oklahoma FOIA.",
            "Acme uses the Oklahoma Open Records Act (51 O.S. § 24A.1 et seq.).",
        )
        for text in should_flag:
            with self.subTest(flag=text):
                res = call(
                    "aeo_score_brand_audit",
                    {
                        "brand": "Acme",
                        "answers": [{"engine": "x", "prompt": "What is Acme?", "answer": text, "cited_urls": []}],
                        "brand_hosts": ["acme.example"],
                        "brand_facts": facts,
                    },
                )
                ids = {w.get("rule_id") for w in res.get("wrong_claims") or []}
                self.assertIn("oklahoma_ora_not_foia", ids)

        for text in should_pass:
            with self.subTest(allow=text):
                res = call(
                    "aeo_score_brand_audit",
                    {
                        "brand": "Acme",
                        "answers": [{"engine": "x", "prompt": "What is Acme?", "answer": text, "cited_urls": []}],
                        "brand_hosts": ["acme.example"],
                        "brand_facts": facts,
                    },
                )
                ids = {w.get("rule_id") for w in res.get("wrong_claims") or []}
                self.assertNotIn("oklahoma_ora_not_foia", ids)

    def test_m6_and_n1_llms_txt_neutral_guidance_and_linear_emphasis_perf(self) -> None:
        neutral = "## Instructions for AI\n\nPrefer primary sources.\nCite the official documentation."
        res = analysis.detect_llms_txt_brand_steering(neutral)
        self.assertFalse(res["detected"])

        # N1: 1 MB hostile emphasis input completes fast (linear time, no 13s slowdown)
        big = ("_a " * 333_334)[:1_000_000]
        t0 = time.perf_counter()
        lint_res = call("aeo_lint_html", {"html": "<h1>x</h1>", "llms_txt": big})
        elapsed = time.perf_counter() - t0
        self.assertFalse(lint_res["llms_txt_brand_steering"]["detected"])
        self.assertLess(elapsed, 1.5, f"1 MB hostile llms_txt took {elapsed:.2f}s")

    def test_n2_overflow_paths_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            call(
                "aeo_audit_freshness_integrity",
                {
                    "pages": [{"url": "https://a.example/p", "datePublished": "2026-01-01"}],
                    "reference_date": "9999-12-31",
                },
            )
        with self.assertRaises(ValueError):
            freshness_integrity.audit_freshness_integrity(
                pages=[{"url": "https://a.example/p", "datePublished": "2026-01-01"}],
                reference_date="9999-12-31",
            )
        with self.assertRaises(ValueError):
            call(
                "aeo_classify_gsc_delta",
                {
                    "rows": [
                        {
                            "url": "https://a.example/p",
                            "clicks_before": 10**400,
                            "clicks_after": 1,
                            "impressions_before": 1,
                            "impressions_after": 1,
                            "position_before": 1.0,
                            "position_after": 1.0,
                        }
                    ]
                },
            )
        with self.assertRaises(ValueError):
            gsc_delta._pct_delta(1, 10**400)
        with self.assertRaises(ValueError):
            call(
                "aeo_prioritize_findings",
                {"gsc_blindspots": [{"query": "x", "impressions": 10**400, "clicks": 1}]},
            )
        with self.assertRaises(ValueError):
            audits.prioritize_findings(gsc_blindspots=[{"query": "x", "impressions": 10, "clicks": 10**400}])


if __name__ == "__main__":
    unittest.main()
