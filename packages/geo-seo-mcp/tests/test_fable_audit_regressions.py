"""Regression tests for Fable 5.2 full-repo audit findings (M1, M3, M4, M5, M6, N1, N2, F3, F10, R1, signature_agents)."""

from __future__ import annotations

from html.parser import HTMLParser
import json
from operator import mul
import random
import time
import unittest
from unittest.mock import patch

from parapro_aeo_mcp import analysis, audits, freshness_integrity, gsc_delta, semantic_audit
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

    def test_f3_semantic_audit_large_batch_speed_cap_and_truncation_fields(self) -> None:
        shared = " ".join(f"tok{k:03d}" for k in range(560))
        pages = [
            {
                "url": f"https://example.invalid/p/{i:03d}",
                "title": f"Guide Topic {i}",
                "category": "guides",
                "text": f"doc{i:03d} " + shared,
            }
            for i in range(500)
        ]
        t0 = time.perf_counter()
        res = call("aeo_audit_semantic_clusters", {"pages": pages, "include_pca": True})
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 5.0, f"500p x 560t semantic audit took {elapsed:.3f}s")

        payload_bytes = len(json.dumps(res).encode("utf-8"))
        self.assertLess(payload_bytes, 1_000_000, f"JSON payload too large: {payload_bytes} bytes")

        self.assertEqual(len(res["cannibalization_pairs"]), 200)
        self.assertGreater(res["cannibalization_pairs_total"], 200)
        self.assertTrue(res["cannibalization_pairs_truncated"])
        self.assertEqual(res["summary"]["cannibalization_pair_count"], res["cannibalization_pairs_total"])

        self.assertEqual(len(res["broken_cluster_link_gaps"]), 200)
        self.assertEqual(res["broken_cluster_link_gaps_total"], 500 * 499 // 2)
        self.assertTrue(res["broken_cluster_link_gaps_truncated"])
        self.assertEqual(res["summary"]["broken_cluster_link_gap_count"], 500 * 499 // 2)

        # Returned top-200 lists must remain deterministically sorted by (-similarity, url_a, url_b)
        gap_keys = [(-g["similarity"], g["url_a"], g["url_b"]) for g in res["broken_cluster_link_gaps"]]
        self.assertEqual(gap_keys, sorted(gap_keys))
        cannibal_keys = [(-c["similarity"], c["url_a"], c["url_b"]) for c in res["cannibalization_pairs"]]
        self.assertEqual(cannibal_keys, sorted(cannibal_keys))

        # Small batch: not truncated, totals match returned lengths
        small = call(
            "aeo_audit_semantic_clusters",
            {
                "pages": [
                    {"url": "https://example.invalid/a", "title": "API Auth", "text": "OAuth bearer token rotation guide"},
                    {"url": "https://example.invalid/b", "title": "API Auth", "text": "OAuth bearer token rotation guide"},
                ]
            },
        )
        self.assertEqual(small["cannibalization_pairs_total"], 1)
        self.assertFalse(small["cannibalization_pairs_truncated"])
        self.assertEqual(small["broken_cluster_link_gaps_total"], 1)
        self.assertFalse(small["broken_cluster_link_gaps_truncated"])

    def test_r1_semantic_audit_exact_parity_over_64_pages_topical_dense_and_random(self) -> None:
        def _naive_check(pages: list[dict[str, str]]) -> tuple[float, int, int, list[tuple[float, str, str]]]:
            tokens = []
            for p in pages:
                title = semantic_audit._clean_ws(p.get("title", ""))
                secs = semantic_audit._sections_from_plain_text(p.get("text", ""))
                psgs, _ = semantic_audit._build_passages_and_anaphora(p["url"], secs)
                body = " ".join(psg["text"] for psg in psgs)
                tokens.append(semantic_audit._tokenize(f"{title} {title} {body}"))
            full_vecs, _ = semantic_audit._build_bm25_tfidf_vectors(tokens, drop_unique_when_large=False)
            drop_vecs, _ = semantic_audit._build_bm25_tfidf_vectors(tokens, drop_unique_when_large=True)
            fast_mat = semantic_audit._build_sparse_sim_matrix(drop_vecs)
            n = len(pages)
            max_err = 0.0
            cannibal_pairs: list[tuple[float, str, str]] = []
            gap_total = 0
            for i in range(n):
                vi = full_vecs[i]
                for j in range(i + 1, n):
                    exact = semantic_audit._sparse_dot(vi, full_vecs[j])
                    err = abs(fast_mat[i][j] - exact)
                    if err > max_err:
                        max_err = err
                    if exact >= 0.85:
                        cannibal_pairs.append((round(exact, 4), pages[i]["url"], pages[j]["url"]))
                    if exact >= 0.65:
                        gap_total += 1
            cannibal_pairs.sort(key=lambda r: (-r[0], r[1], r[2]))
            return max_err, len(cannibal_pairs), gap_total, cannibal_pairs[:200]

        # 1. 100-page topical corpus (exercises exact sparse inverted-index path with > 48 shared terms)
        rng = random.Random(101)
        site_shared = [f"siteword{k:03d}" for k in range(60)]
        topic_vocabs = [[f"topic{t:02d}term{k:03d}" for k in range(70)] for t in range(10)]
        topical_pages = []
        for i in range(100):
            t = i % 10
            sub = (i // 10) % 4
            if sub < 2:
                words = topic_vocabs[t][:45] + site_shared[:15] + [f"uniq{i:03d}"]
            else:
                words = rng.sample(topic_vocabs[t], 35) + rng.sample(site_shared, 20) + [f"uniq{i:03d}"]
            topical_pages.append(
                {
                    "url": f"https://example.invalid/topical/{i:03d}",
                    "title": f"Topic {t:02d} Guide {sub}",
                    "category": f"cat_{t % 3}",
                    "text": " ".join(words),
                }
            )
        topical_res = call("aeo_audit_semantic_clusters", {"pages": topical_pages, "include_pca": False})
        max_err, exp_cannibal, exp_gaps, exp_top = _naive_check(topical_pages)
        self.assertLess(max_err, 1e-12)
        self.assertGreater(exp_cannibal, 0)
        self.assertEqual(topical_res["cannibalization_pairs_total"], exp_cannibal)
        self.assertEqual(topical_res["broken_cluster_link_gaps_total"], exp_gaps)
        got_top = [(p["similarity"], p["url_a"], p["url_b"]) for p in topical_res["cannibalization_pairs"]]
        self.assertEqual(got_top, exp_top)

        # 2. 100-page dense shared-vocab corpus (exercises exact dense path + Python 3.11 fallback)
        dense_shared = " ".join(f"dtok{k:03d}" for k in range(120))
        dense_pages = [
            {
                "url": f"https://example.invalid/dense/{i:03d}",
                "title": f"Dense {i}",
                "text": f"duniq{i:03d} " + dense_shared,
            }
            for i in range(100)
        ]
        dense_res = call("aeo_audit_semantic_clusters", {"pages": dense_pages, "include_pca": False})
        max_err_d, exp_c_d, exp_g_d, exp_top_d = _naive_check(dense_pages)
        self.assertLess(max_err_d, 1e-12)
        self.assertEqual(dense_res["cannibalization_pairs_total"], exp_c_d)
        self.assertEqual(dense_res["broken_cluster_link_gaps_total"], exp_g_d)
        got_top_d = [(p["similarity"], p["url_a"], p["url_b"]) for p in dense_res["cannibalization_pairs"]]
        self.assertEqual(got_top_d, exp_top_d)

        # Verify Python 3.11 sum(map(mul, ...)) fallback matches exact parity too
        with patch.object(semantic_audit, "_dot_seq", lambda a, b: sum(map(mul, a, b))):
            max_err_fb, _, _, _ = _naive_check(dense_pages)
            self.assertLess(max_err_fb, 1e-12)

        # 3. 100-page random corpus -> 0 false positives, max error < 1e-12
        rng_rand = random.Random(202)
        vocab = [f"randterm{k:04d}" for k in range(1000)]
        random_pages = [
            {
                "url": f"https://example.invalid/rand/{i:03d}",
                "title": f"Random {i}",
                "text": " ".join(rng_rand.choices(vocab, k=120)),
            }
            for i in range(100)
        ]
        rand_res = call("aeo_audit_semantic_clusters", {"pages": random_pages, "include_pca": False})
        max_err_r, exp_c_r, exp_g_r, _ = _naive_check(random_pages)
        self.assertLess(max_err_r, 1e-12)
        self.assertEqual(exp_c_r, 0)
        self.assertEqual(exp_g_r, 0)
        self.assertEqual(rand_res["cannibalization_pairs_total"], 0)
        self.assertEqual(rand_res["broken_cluster_link_gaps_total"], 0)

    def test_r1_semantic_audit_compute_budget_and_deadline_fail_closed(self) -> None:
        # 500 pages x 750 shared 2-char tokens (~1.16 MB, under 2M char limit):
        # v_df2 >= 750 -> dense_ops > 85M and sparse_posting_ops > 15M -> must fail closed cleanly.
        vocab750 = [f"{chr(97 + k // 26)}{chr(97 + k % 26)}" for k in range(676)] + [f"z{k}" for k in range(10, 84)]
        shared750 = " ".join(vocab750)
        pathological_pages = [
            {
                "url": f"https://example.invalid/budget/{i:03d}",
                "title": f"Budget {i}",
                "text": f"u{i:03d} " + shared750,
            }
            for i in range(500)
        ]
        t0 = time.perf_counter()
        with self.assertRaisesRegex(ValueError, "exact compute budget"):
            call("aeo_audit_semantic_clusters", {"pages": pathological_pages, "include_pca": False})
        self.assertLess(time.perf_counter() - t0, 2.0)

        # Verify MCP session returns isError=True with zero -32603 leak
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
        resp = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "aeo_audit_semantic_clusters",
                    "arguments": {"pages": pathological_pages, "include_pca": False},
                },
            }
        )
        self.assertNotIn("error", resp, f"Compute-budget refusal must not return -32603: {resp}")
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertIn("exact compute budget", payload["error"])

        # Wall-clock deadline refusal works on both sparse and dense paths
        sparse_vecs = [{f"t{i // 2}": 1.0} for i in range(70)]
        dense_vecs = [{f"t{k}": 0.1 for k in range(10)} for _ in range(70)]
        with patch.object(semantic_audit, "_SIM_MATRIX_BUDGET_SECONDS", -1.0):
            with self.assertRaisesRegex(ValueError, "exact compute budget"):
                semantic_audit._build_sparse_sim_matrix(sparse_vecs)
            with self.assertRaisesRegex(ValueError, "exact compute budget"):
                semantic_audit._build_sparse_sim_matrix(dense_vecs)

    def test_f10_bot_logs_cidr_indexed_lookup_ipv4_ipv6_mapped_and_speed(self) -> None:
        # 10,000 prefixes: 9,998 disjoint /32s + 1 /24 IPv4 + 1 /48 IPv6
        prefixes = [f"10.{(i >> 8) & 255}.{i & 255}.{(i * 2) % 254 + 1}/32" for i in range(9_998)] + [
            "203.0.113.0/24",
            "2001:db8:abcd::/48",
        ]
        lines = []
        for i in range(5_000):
            mod = i % 5
            if mod == 0:
                ip = f"203.0.113.{i % 256}"  # verified IPv4
            elif mod == 1:
                ip = f"::ffff:203.0.113.{i % 256}"  # verified IPv4-mapped IPv6
            elif mod == 2:
                ip = f"2001:db8:abcd::{i:x}"  # verified IPv6
            elif mod == 3:
                ip = f"198.51.100.{i % 256}"  # spoofed IPv4
            else:
                ip = f"::ffff:198.51.100.{i % 256}"  # spoofed IPv4-mapped IPv6
            lines.append(json.dumps({"ip": ip, "user_agent": "GPTBot/1.0", "status": 200, "path": f"/p/{i}"}))

        t0 = time.perf_counter()
        res = audits.analyze_bot_logs(lines, ip_ranges={"GPTBot": prefixes})
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 2.0, f"5,000 lines x 10,000 prefixes took {elapsed:.3f}s")

        ipv = res["ip_verification"]
        self.assertEqual(ipv["verified_hits"], 3_000)
        self.assertEqual(ipv["spoofed_ip_hits"], 2_000)
        self.assertEqual(ipv["unverified_hits"], 0)
        self.assertEqual(ipv["per_bot"]["GPTBot"]["verified_hits"], 3_000)
        self.assertEqual(ipv["per_bot"]["GPTBot"]["spoofed_ip_hits"], 2_000)

        # Boundary checks: exact network start/end, start-1, end+1, empty range list, invalid IP
        boundary_lines = [
            json.dumps({"ip": "203.0.112.255", "user_agent": "GPTBot/1.0", "status": 200, "path": "/"}),
            json.dumps({"ip": "203.0.113.0", "user_agent": "GPTBot/1.0", "status": 200, "path": "/"}),
            json.dumps({"ip": "203.0.113.255", "user_agent": "GPTBot/1.0", "status": 200, "path": "/"}),
            json.dumps({"ip": "203.0.114.0", "user_agent": "GPTBot/1.0", "status": 200, "path": "/"}),
            json.dumps({"ip": "not-an-ip", "user_agent": "GPTBot/1.0", "status": 200, "path": "/"}),
            json.dumps({"ip": "1.2.3.4", "user_agent": "ClaudeBot/1.0", "status": 200, "path": "/"}),
        ]
        bres = audits.analyze_bot_logs(
            boundary_lines,
            ip_ranges={"GPTBot": ["203.0.113.0/25", "203.0.113.128/25"], "ClaudeBot": []},
        )
        self.assertEqual(bres["ip_verification"]["per_bot"]["GPTBot"]["verified_hits"], 2)
        self.assertEqual(bres["ip_verification"]["per_bot"]["GPTBot"]["spoofed_ip_hits"], 2)
        self.assertEqual(bres["ip_verification"]["per_bot"]["GPTBot"]["unverified_hits"], 1)
        self.assertTrue(bres["ip_verification"]["per_bot"]["ClaudeBot"]["range_configured"])
        self.assertEqual(bres["ip_verification"]["per_bot"]["ClaudeBot"]["spoofed_ip_hits"], 1)

    def test_signature_agents_cap_truncation_and_flag(self) -> None:
        # 4,005 lines with 15 KB keys (top agent repeated 5 times, 4,000 unique)
        lines = [
            json.dumps(
                {
                    "user_agent": "GPTBot/1.0",
                    "status": 200,
                    "path": "/",
                    "signature_agent": "top-agent-" + "y" * 15_000,
                }
            )
            for _ in range(5)
        ]
        lines.extend(
            json.dumps(
                {
                    "user_agent": "GPTBot/1.0",
                    "status": 200,
                    "path": "/",
                    "signature_agent": f"agent-{i:04d}-" + "x" * 15_000,
                }
            )
            for i in range(4_000)
        )
        res = audits.analyze_bot_logs(lines)
        self.assertEqual(res["web_bot_auth_hits"], 4_005)
        self.assertTrue(res["signature_agents_truncated"])
        self.assertEqual(len(res["signature_agents"]), 100)
        self.assertTrue(all(len(k) <= 128 for k in res["signature_agents"]))
        first_key, first_count = next(iter(res["signature_agents"].items()))
        self.assertEqual(first_key, ("top-agent-" + "y" * 15_000)[:128])
        self.assertEqual(first_count, 5)
        self.assertLess(len(json.dumps(res["signature_agents"]).encode("utf-8")), 30_000)

        # Clean small input: not truncated
        clean = audits.analyze_bot_logs(
            [json.dumps({"user_agent": "GPTBot/1.0", "status": 200, "path": "/", "signature_agent": "https://bot.example"})]
        )
        self.assertFalse(clean["signature_agents_truncated"])
        self.assertEqual(clean["signature_agents"], {"https://bot.example": 1})

        # Single >128-char key sets truncated=True; CRLF after byte 128 is still rejected
        mixed = audits.analyze_bot_logs(
            [
                json.dumps({"user_agent": "GPTBot/1.0", "status": 200, "path": "/", "signature_agent": "a" * 200}),
                json.dumps({"user_agent": "GPTBot/1.0", "status": 200, "path": "/", "signature_agent": "b" * 200 + "\r\nX: 1"}),
            ]
        )
        self.assertTrue(mixed["signature_agents_truncated"])
        self.assertEqual(mixed["web_bot_auth_hits"], 1)
        self.assertEqual(mixed["signature_agents"], {"a" * 128: 1})


if __name__ == "__main__":
    unittest.main()
