"""Comprehensive tests for geo-seo-mcp v0.6.0 upgrades (30-tool parity + adversarial regressions)."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import math
import time
import unittest
from unittest.mock import patch

from parapro_aeo_mcp import gsc_delta, history, network, semantic_audit, watch_scoreboard
from parapro_aeo_mcp.__main__ import Session, self_test
from parapro_aeo_mcp.tools import TOOLS, call, catalogue


def _ready_session() -> Session:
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
    return session


class SemanticAuditMcpTests(unittest.TestCase):
    def test_29_tools_catalogue_annotations_and_self_test(self) -> None:
        self.assertEqual(len(TOOLS), 32)
        cat = {t["name"]: t for t in catalogue()}
        for tool_name in ("aeo_audit_semantic_clusters", "aeo_summarize_visibility_history"):
            self.assertIn(tool_name, cat)
            ann = cat[tool_name]["annotations"]
            self.assertTrue(ann["readOnlyHint"])
            self.assertFalse(ann["destructiveHint"])
            self.assertTrue(ann["idempotentHint"])
            self.assertFalse(ann["openWorldHint"])

        ok, msg = self_test()
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "OK 32 tools")

    def test_tfidf_bm25_cannibalization_link_gaps_outliers_and_pca(self) -> None:
        pages = [
            {
                "url": "https://example.invalid/commutation-guide",
                "title": "Oklahoma Commutation Application Guide",
                "category": "clemency",
                "html": (
                    "<h1>Oklahoma Commutation Application Guide</h1>"
                    "<h2>Eligibility Rules</h2>"
                    "<p>Oklahoma commutation applications are reviewed by the Pardon and Parole Board "
                    "across two docket stages before the Governor decides.</p>"
                    "<h2>Filing Fees</h2>"
                    "<p>The Oklahoma Pardon and Parole Board charges no filing fee for a commutation petition.</p>"
                ),
                "links": [],
                "fanout_queries": [
                    "oklahoma commutation filing fee",
                    "governor veto turnaround statistics",
                ],
            },
            {
                "url": "https://example.invalid/commutation-steps",
                "title": "Oklahoma Commutation Application Guide",
                "category": "clemency",
                "html": (
                    "<h1>Oklahoma Commutation Application Guide</h1>"
                    "<h2>Eligibility Rules</h2>"
                    "<p>Oklahoma commutation applications are reviewed by the Pardon and Parole Board "
                    "across two docket stages before the Governor decides.</p>"
                    "<h2>Filing Fees</h2>"
                    "<p>The Oklahoma Pardon and Parole Board charges no filing fee for a commutation petition.</p>"
                ),
                "links": [],
            },
            {
                "url": "https://example.invalid/parole-docket",
                "title": "Oklahoma Parole Board Hearing Docket Schedule",
                "category": "clemency",
                "html": (
                    "<h1>Oklahoma Parole Board Hearing Docket Schedule</h1>"
                    "<h2>Monthly Dockets</h2>"
                    "<p>The Oklahoma Pardon and Parole Board publishes monthly hearing dockets for commutation "
                    "and parole applicants in advance of each session.</p>"
                ),
                "links": ["https://example.invalid/commutation-guide"],
            },
            {
                "url": "https://example.invalid/pasta-recipes",
                "title": "Homemade Italian Pasta Carbonara Recipe",
                "category": "clemency",
                "text": (
                    "Boil spaghetti in salted water, whisk egg yolks with pecorino cheese and black pepper, "
                    "and toss with crisp guanciale until creamy."
                ),
                "links": [],
            },
        ]
        res = call("aeo_audit_semantic_clusters", {"pages": pages})
        self.assertEqual(res["backend"], "tfidf_bm25")
        self.assertEqual(res["vector_models"], [])
        self.assertFalse(res["ok"])

        # Cannibalization pair detected between the two near-identical commutation pages
        cannibal_urls = {(p["url_a"], p["url_b"]) for p in res["cannibalization_pairs"]}
        self.assertIn(
            ("https://example.invalid/commutation-guide", "https://example.invalid/commutation-steps"),
            cannibal_urls,
        )
        self.assertIsNone(res["cannibalization_pairs"][0]["both_models_agree"])

        # Broken cluster link gap detected because those two pages do not link to each other
        gap_urls = {(g["url_a"], g["url_b"]) for g in res["broken_cluster_link_gaps"]}
        self.assertIn(
            ("https://example.invalid/commutation-guide", "https://example.invalid/commutation-steps"),
            gap_urls,
        )

        # Semantic outlier detected for the pasta page inside the clemency category
        outlier_urls = {o["url"] for o in res["semantic_outliers"]}
        self.assertIn("https://example.invalid/pasta-recipes", outlier_urls)

        # Fan-out coverage: 1 covered, 1 missing -> 50.0%
        fc = res["fanout_coverage"]
        self.assertEqual(fc["total_queries"], 2)
        self.assertEqual(fc["covered_count"], 1)
        self.assertEqual(fc["missing_count"], 1)
        self.assertEqual(fc["coverage_pct"], 50.0)
        self.assertEqual(fc["covered_queries"][0]["query"], "oklahoma commutation filing fee")
        self.assertEqual(fc["missing_queries"][0]["query"], "governor veto turnaround statistics")

        # 2D PCA deterministic coordinates and variance explained
        pca = res["pca_2d"]
        self.assertIsNotNone(pca)
        self.assertEqual(len(pca["points"]), 4)
        self.assertGreater(pca["variance_explained_pct"], 0.0)
        self.assertLessEqual(pca["variance_explained_pct"], 100.0)
        res_repeat = call("aeo_audit_semantic_clusters", {"pages": pages})
        self.assertEqual(res["pca_2d"], res_repeat["pca_2d"])

        # Dispositions reflect MERGE_CANDIDATE and ISOLATED_OUTLIER
        disp_map = {d["url"]: d for d in res["dispositions"]}
        self.assertEqual(disp_map["https://example.invalid/commutation-guide"]["disposition"], "MERGE_CANDIDATE")
        self.assertEqual(disp_map["https://example.invalid/pasta-recipes"]["disposition"], "ISOLATED_OUTLIER")
        self.assertIn("EXPAND_FANOUT", disp_map["https://example.invalid/commutation-guide"]["secondary_actions"])
        self.assertEqual(res["summary"]["disposition_counts"]["MERGE_CANDIDATE"], 2)
        self.assertEqual(res["summary"]["disposition_counts"]["ISOLATED_OUTLIER"], 1)

        # include_pca=False suppresses pca_2d
        res_no_pca = call("aeo_audit_semantic_clusters", {"pages": pages, "include_pca": False})
        self.assertIsNone(res_no_pca["pca_2d"])

    def test_dual_model_vector_consensus_and_link_gap_resolution(self) -> None:
        pages = [
            {"url": "https://a.invalid/p1", "title": "Page 1", "links": []},
            {"url": "https://a.invalid/p2", "title": "Page 2", "links": ["https://a.invalid/p1"]},
            {"url": "https://a.invalid/p3", "title": "Page 3", "links": []},
        ]
        # minilm says p1~p2 (agree) AND p1~p3 (disagree); bge says p1~p2 (agree) ONLY
        vectors = {
            "minilm": {
                "https://a.invalid/p1": [1.0, 0.0, 0.0, 0.0],
                "https://a.invalid/p2": [0.99, 0.14, 0.0, 0.0],
                "https://a.invalid/p3": [0.98, 0.2, 0.0, 0.0],
            },
            "bge": {
                "https://a.invalid/p1": [1.0, 0.0, 0.0],
                "https://a.invalid/p2": [0.97, 0.24, 0.0],
                "https://a.invalid/p3": [0.0, 0.0, 1.0],
            },
        }
        res = call("aeo_audit_semantic_clusters", {"pages": pages, "vectors": vectors})
        self.assertEqual(res["backend"], "vectors")
        self.assertEqual(res["vector_models"], ["minilm", "bge"])

        pairs_by_urls = {(p["url_a"], p["url_b"]): p for p in res["cannibalization_pairs"]}
        p12 = pairs_by_urls[("https://a.invalid/p1", "https://a.invalid/p2")]
        p13 = pairs_by_urls[("https://a.invalid/p1", "https://a.invalid/p3")]
        self.assertTrue(p12["both_models_agree"])
        self.assertTrue(p12["linked"])
        self.assertFalse(p13["both_models_agree"])
        self.assertIn("minilm", p12["model_similarities"])
        self.assertIn("bge", p12["model_similarities"])

        # p1 and p2 are linked -> NOT in broken_cluster_link_gaps
        gap_urls = {(g["url_a"], g["url_b"]) for g in res["broken_cluster_link_gaps"]}
        self.assertNotIn(("https://a.invalid/p1", "https://a.invalid/p2"), gap_urls)

        # Only consensus pair triggers MERGE_CANDIDATE (p3 disagreed on bge -> not MERGE_CANDIDATE)
        disp_map = {d["url"]: d["disposition"] for d in res["dispositions"]}
        self.assertEqual(disp_map["https://a.invalid/p1"], "MERGE_CANDIDATE")
        self.assertEqual(disp_map["https://a.invalid/p2"], "MERGE_CANDIDATE")
        self.assertNotEqual(disp_map["https://a.invalid/p3"], "MERGE_CANDIDATE")

        # Huge finite coordinates (1e200) normalize safely without OverflowError
        big_res = call(
            "aeo_audit_semantic_clusters",
            {
                "pages": pages[:2],
                "vectors": {
                    "minilm": {
                        "https://a.invalid/p1": [1e200, 0.0],
                        "https://a.invalid/p2": [0.0, 1e200],
                    }
                },
            },
        )
        self.assertEqual(big_res["cannibalization_pairs"], [])

    def test_h2_anaphora_warnings_and_sentence_boundary_preservation(self) -> None:
        long_sentence = (
            "Oklahoma statutes require the Pardon and Parole Board to notify victims and district attorneys "
            + " ".join(f"clause{i}" for i in range(140))
            + " finalterm."
        )
        html = (
            "<h1>Commutation Overview</h1>"
            "<h2>Filing Timeline</h2>"
            "<p>It takes between six and twelve months to complete review.</p>"
            "<h2>Statutory Notice</h2>"
            f"<p>{long_sentence}</p>"
            "<h2>Eligibility Criteria</h2>"
            "<p>This applies to nonviolent offenses under Oklahoma law.</p>"
            "<h2>Board Composition</h2>"
            "<p>They meet monthly in Oklahoma City.</p>"
            "<h2>Governor Action</h2>"
            "<p>That decision is final once signed.</p>"
            "<h2>Supporting Exhibits</h2>"
            "<p>These should include certified court dockets.</p>"
            "<h2>Prior Denials</h2>"
            "<p>Those must wait before reapplication.</p>"
            "<h2>Itemized Checklist</h2>"
            "<p>Itemized records and their supporting certificates help reviewers verify dates.</p>"
        )
        res = call(
            "aeo_audit_semantic_clusters",
            {
                "pages": [
                    {
                        "url": "https://example.invalid/overview",
                        "title": "Commutation Overview",
                        "html": html,
                        "fanout_queries": ["oklahoma statutes notify victims finalterm"],
                    }
                ]
            },
        )
        # All 6 bare pronouns detected; "Itemized..." NOT falsely flagged
        warnings = res["fanout_coverage"]["anaphora_warnings"]
        detected_pronouns = [w["pronoun"] for w in warnings]
        self.assertEqual(detected_pronouns, ["It", "This", "They", "That", "These", "Those"])
        self.assertEqual(res["anaphora_warnings"], warnings)

        # Long 150-word sentence was NOT chopped mid-sentence, so both start & end tokens live in same passage
        self.assertEqual(res["fanout_coverage"]["covered_count"], 1)
        self.assertEqual(res["fanout_coverage"]["coverage_pct"], 100.0)
        self.assertEqual(res["dispositions"][0]["disposition"], "REWRITE_PASSAGE")

        # Verify passage builder directly keeps entire long sentence intact in one passage
        parser = semantic_audit._SemanticHtmlParser(html)
        passages, _ = semantic_audit._build_passages_and_anaphora("https://example.invalid/overview", parser.sections)
        statutory = [p for p in passages if p["heading"] == "Statutory Notice"]
        self.assertEqual(len(statutory), 1)
        self.assertIn("Oklahoma statutes require", statutory[0]["text"])
        self.assertIn("finalterm.", statutory[0]["text"])

    def test_malformed_html_prescreen_batch_cap_and_zero_32603_leaks(self) -> None:
        hostile_cases = (
            "<a" * 30_000,
            "<!--" * 2_000,
            "<![CDATA[" * 2_000,
            "<div>" * 300 + "x" + "</div>" * 300,
        )
        session = _ready_session()
        for idx, bad_html in enumerate(hostile_cases, start=10):
            with self.subTest(case=idx):
                t0 = time.perf_counter()
                with self.assertRaises(ValueError):
                    call(
                        "aeo_audit_semantic_clusters",
                        {"pages": [{"url": "https://a.invalid/x", "title": "X", "html": bad_html}]},
                    )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(elapsed_ms, 50.0, f"Malformed HTML prescreen took {elapsed_ms:.2f}ms")

                resp = session.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {
                            "name": "aeo_audit_semantic_clusters",
                            "arguments": {"pages": [{"url": "https://a.invalid/x", "title": "X", "html": bad_html}]},
                        },
                    }
                )
                self.assertNotIn("error", resp)
                self.assertTrue(resp["result"]["isError"])

        # Deterministically verify AssertionError inside HTMLParser.feed never leaks -32603
        with patch.object(HTMLParser, "feed", side_effect=AssertionError("bad marked section")):
            resp = session.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {
                        "name": "aeo_audit_semantic_clusters",
                        "arguments": {
                            "pages": [{"url": "https://a.invalid/x", "title": "X", "html": "<p>hi</p><![unknown]>"}]
                        },
                    },
                }
            )
            self.assertNotIn("error", resp)
            self.assertTrue(resp["result"]["isError"])

        # Batch text/HTML cap (> 2,000,000 chars) rejected cleanly
        oversized_pages = [
            {"url": f"https://a.invalid/p{i}", "title": f"P{i}", "text": "x" * 90_000}
            for i in range(23)
        ]
        with self.assertRaisesRegex(ValueError, "2000000"):
            call("aeo_audit_semantic_clusters", {"pages": oversized_pages})

        # Vector validation guards: >4 models, >4096 dims, bool, mismatched dims, unmatched URLs
        p_min = [{"url": "https://a.invalid/p1", "title": "P1"}]
        for bad_vectors in (
            {f"m{i}": {"https://a.invalid/p1": [1.0]} for i in range(5)},
            {"m1": {"https://a.invalid/p1": [1.0] * 4097}},
            {"m1": {"https://a.invalid/p1": [True, 1.0]}},
            {"m1": {"https://a.invalid/other": [1.0, 2.0]}},
        ):
            with self.subTest(bad_vectors=list(bad_vectors.keys())), self.assertRaises(ValueError):
                call("aeo_audit_semantic_clusters", {"pages": p_min, "vectors": bad_vectors})


class BotLogsNetworkGscSchemaUpgradesTests(unittest.TestCase):
    def test_2026_bots_cidr_ip_verification_web_bot_auth_and_fanout_sessions(self) -> None:
        lines = [
            # 2026 bots + verified OpenAI CIDR + RFC 9421 Signature-Agent + 500ms live-fetcher fan-out burst
            json.dumps(
                {
                    "timestamp": "2026-12-18T10:00:00.000Z",
                    "path": "/pricing",
                    "status": 200,
                    "user_agent": "ChatGPT-User/1.0",
                    "ip": "20.15.240.65",
                    "Signature-Agent": '"https://chatgpt.com"',
                }
            ),
            json.dumps(
                {
                    "timestamp": "2026-12-18T10:00:00.250Z",
                    "path": "/guides/commutation",
                    "status": 200,
                    "user_agent": "ChatGPT-User/1.0",
                    "ip": "20.15.240.65",
                    "signature_agent": 'sig1="https://chatgpt.com"',
                }
            ),
            # Spoofed IP claiming Claude-Agent outside configured CIDR
            json.dumps(
                {
                    "timestamp": "2026-12-18T10:00:05.000Z",
                    "path": "/api",
                    "status": 200,
                    "user_agent": "Claude-Agent/1.0",
                    "ip": "198.51.100.99",
                    "headers": {"Signature-Agent": "https://claude.ai"},
                }
            ),
            # Unverified hit (no IP present) for configured bot -> must NOT be bundled into fanout_sessions
            json.dumps(
                {
                    "timestamp": "2026-12-18T10:00:06.000Z",
                    "path": "/docs",
                    "status": 200,
                    "user_agent": "Claude-Agent/1.0",
                }
            ),
            # Batch crawler with timestamps -> must NOT be bundled into live-fetcher fanout_sessions
            json.dumps({"timestamp": "2026-12-18T10:00:30.000Z", "path": "/ads", "status": 200, "user_agent": "OAI-AdsBot/1.0", "ip": "20.15.240.66"}),
            # Live fetcher burst on Amzn-User
            json.dumps({"timestamp": "2026-12-18T10:01:00.000Z", "path": "/a", "status": 200, "user_agent": "Amzn-User/1.0", "ip": "54.239.1.1"}),
            json.dumps({"timestamp": "2026-12-18T10:01:00.300Z", "path": "/b", "status": 200, "user_agent": "Amzn-User/1.0", "ip": "54.239.1.1"}),
            # Remaining 2026 bots (no ip_ranges configured -> unknown_bot_hits)
            json.dumps({"path": "/c", "status": 200, "user_agent": "Amzn-SearchBot/1.0"}),
            json.dumps({"path": "/d", "status": 200, "user_agent": "GoogleOther/1.0"}),
            json.dumps({"path": "/e", "status": 200, "user_agent": "Google-CloudVertexBot/1.0"}),
            json.dumps({"path": "/f", "status": 200, "user_agent": "Applebot/0.3"}),
            json.dumps({"path": "/g", "status": 200, "user_agent": "Applebot-Extended/0.1"}),
            json.dumps({"path": "/h", "status": 200, "user_agent": "msnbot/2.0b"}),
            json.dumps({"path": "/i", "status": 200, "user_agent": "GrokBot/1.0"}),
        ]
        res = call(
            "aeo_analyze_bot_logs",
            {
                "lines": lines,
                "ip_ranges": {
                    "openai": [{"ipv4Prefix": "20.15.240.64/28"}],
                    "Claude-Agent": ["160.79.104.0/23"],
                },
                "bundle_sessions_ms": 500,
            },
        )
        self.assertEqual(res["ai_search_bot_hits"], 14)
        bots_by_name = {b["bot"]: b for b in res["bots"]}
        for expected_bot in (
            "ChatGPT-User",
            "OAI-AdsBot",
            "Claude-Agent",
            "Amzn-SearchBot",
            "Amzn-User",
            "GoogleOther",
            "Google-CloudVertexBot",
            "Applebot",
            "Applebot-Extended",
            "MSNBot",
            "GrokBot",
        ):
            self.assertIn(expected_bot, bots_by_name)

        # Offline CIDR verification (vendor key "openai" covers both ChatGPT-User and OAI-AdsBot)
        ipv = res["ip_verification"]
        self.assertEqual(ipv["verified_hits"], 3)
        self.assertEqual(ipv["spoofed_ip_hits"], 1)
        self.assertEqual(ipv["unverified_hits"], 1)
        self.assertEqual(ipv["unknown_bot_hits"], 9)
        self.assertEqual(ipv["per_bot"]["ChatGPT-User"]["verified_hits"], 2)
        self.assertEqual(ipv["per_bot"]["OAI-AdsBot"]["verified_hits"], 1)
        self.assertEqual(ipv["per_bot"]["Claude-Agent"]["spoofed_ip_hits"], 1)
        self.assertIn("spoofed_bot_ip_detected", {w["code"] for w in res["warnings"]})

        # RFC 9421 Web Bot Auth (both quoted and sig1="..." member syntax unwrapped)
        self.assertEqual(res["web_bot_auth_hits"], 3)
        self.assertEqual(res["signature_agents"], {"https://chatgpt.com": 2, "https://claude.ai": 1})

        # Clean-room Query Fan-Out Session Bundling (500ms window, LIVE_FETCHER_BOTS + non-empty IP ONLY)
        fs = res["fanout_sessions"]
        self.assertEqual(fs["window_ms"], 500)
        self.assertEqual(fs["session_count"], 3)
        self.assertEqual(fs["multi_page_sessions"], 2)
        self.assertEqual(fs["avg_pages_per_session"], 1.67)
        pair_list = [tuple(p["paths"]) for p in fs["top_co_fetched_pairs"]]
        self.assertIn(("/guides/commutation", "/pricing"), pair_list)
        self.assertIn(("/a", "/b"), pair_list)

        # Invalid CIDR rejected cleanly with ValueError
        with self.assertRaises(ValueError):
            call(
                "aeo_analyze_bot_logs",
                {"lines": lines[:1], "ip_ranges": {"OAI-AdsBot": ["not-a-cidr"]}},
            )

    def test_network_ai_crawlers_expansion(self) -> None:
        expected_new = (
            "Google-GeminiNotebook",
            "Applebot-Extended",
            "Meta-ExternalFetcher",
            "DuckAssistBot",
            "Claude-Code",
            "Claude-Agent",
            "OAI-AdsBot",
            "Amzn-SearchBot",
            "Amzn-User",
            "Amazonbot",
            "ExaSearchBot",
            "CCBot",
        )
        for bot in expected_new:
            self.assertIn(bot, network.AI_CRAWLERS)
        status = network.ai_crawler_status("User-agent: OAI-AdsBot\nDisallow: /\nUser-agent: *\nAllow: /\n", "/pricing")
        self.assertEqual(status["OAI-AdsBot"], "disallowed")
        self.assertEqual(status["Amzn-SearchBot"], "allowed")
        self.assertEqual(status["Claude-Agent"], "allowed")

    def test_gsc_delta_dec_2026_completed_jan_2027_and_branded_classification(self) -> None:
        by_id = {u["id"]: u for u in gsc_delta.BUILTIN_SEARCH_UPDATES}
        self.assertEqual(by_id["dec-2026-core"]["start_date"], "2026-12-02")
        self.assertEqual(by_id["dec-2026-core"]["end_date"], "2026-12-18")
        self.assertEqual(by_id["dec-2026-core"]["status"], "completed")
        self.assertEqual(by_id["jan-2027-core"]["announced_date"], "2026-12-16")
        self.assertEqual(by_id["jan-2027-core"]["status"], "preannounced")

        res = call(
            "aeo_classify_gsc_delta",
            {
                "scope": "generativeAi",
                "brandedClassification": "NON_BRANDED",
                "rows": [
                    {
                        "url": "https://example.invalid/guide",
                        "clicks_before": 100,
                        "clicks_after": 60,
                        "impressions_before": 2000,
                        "impressions_after": 2100,
                        "branded_classification": "NON_BRANDED",
                    },
                    {
                        "url": "https://example.invalid/about",
                        "clicks_before": 50,
                        "clicks_after": 65,
                        "impressions_before": 800,
                        "impressions_after": 900,
                        "brandedClassification": "BRANDED",
                    },
                ],
                "ai_totals_before": {"clicks": 150, "impressions": 2800},
                "ai_totals_after": {"clicks": 125, "impressions": 3000},
                "site_totals_before": {"clicks": 1000, "impressions": 20000},
                "site_totals_after": {"clicks": 1000, "impressions": 20000},
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["branded_classification"], "NON_BRANDED")
        self.assertEqual(res["summary"]["branded_classification"], "NON_BRANDED")
        self.assertEqual(
            res["summary"]["branded_breakdown"]["page_counts"],
            {"BRANDED": 1, "NON_BRANDED": 1, "UNCLASSIFIED": 0},
        )
        self.assertEqual(
            res["summary"]["branded_breakdown"]["click_deltas"],
            {"BRANDED": 15, "NON_BRANDED": -40, "UNCLASSIFIED": 0},
        )
        self.assertFalse(res["ai_totals_summary"]["includes_brand_searches"])

        # Conflicting snake_case vs camelCase rejected cleanly
        with self.assertRaises(ValueError):
            call(
                "aeo_classify_gsc_delta",
                {
                    "rows": [
                        {
                            "url": "https://example.invalid/x",
                            "clicks_before": 10,
                            "clicks_after": 10,
                            "impressions_before": 100,
                            "impressions_after": 100,
                            "position_before": 3.0,
                            "position_after": 3.0,
                        }
                    ],
                    "branded_classification": "BRANDED",
                    "brandedClassification": "NON_BRANDED",
                },
            )

    def test_schema_product_offer_localbusiness_event_and_faqpage_info_note(self) -> None:
        graph = {
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "Product", "description": "Missing name"},
                {"@type": "Offer", "price": "29.00"},
                {"@type": "LocalBusiness", "name": "Example Shop"},
                {"@type": "Event", "name": "Annual Summit", "startDate": "2027-02-01"},
            ],
        }
        res = call("aeo_audit_schema", {"jsonld": graph, "canonical_url": "https://example.invalid/"})
        self.assertFalse(res["ok"])
        nodes_by_type = {n["types"][0]: n for n in res["nodes"]}
        self.assertEqual(nodes_by_type["Product"]["missing_required"], ["name"])
        self.assertIn("offers", nodes_by_type["Product"]["missing_recommended"])
        self.assertEqual(nodes_by_type["Offer"]["missing_required"], ["priceCurrency"])
        self.assertEqual(nodes_by_type["LocalBusiness"]["missing_required"], ["address"])
        self.assertEqual(nodes_by_type["Event"]["missing_required"], ["location"])

        # FAQPage emits info-level schema_faqpage_google_rich_result_removed (2026-05-07) while keeping ok=True
        faq = {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "name": "Commutation FAQ",
            "url": "https://example.invalid/faq",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": "Is there a filing fee?",
                    "acceptedAnswer": {"@type": "Answer", "text": "No filing fee is charged."},
                }
            ],
        }
        faq_res = call("aeo_audit_schema", {"jsonld": faq, "canonical_url": "https://example.invalid/faq"})
        self.assertTrue(faq_res["ok"])
        info_notes = [f for f in faq_res["findings"] if f["code"] == "schema_faqpage_google_rich_result_removed"]
        self.assertEqual(len(info_notes), 1)
        self.assertEqual(info_notes[0]["severity"], "info")
        self.assertIn("2026-05-07", info_notes[0]["message"])


class AdversarialReviewRegressionsTests(unittest.TestCase):
    def test_b2_semantic_audit_500_pages_under_one_second(self) -> None:
        pages = [
            {
                "url": f"https://example.invalid/p{i}",
                "title": f"Guide {i % 10} topic",
                "category": "guides",
                "text": f"Article about topic {i % 10} covering cluster signals alpha beta gamma delta {i}.",
            }
            for i in range(500)
        ]
        t0 = time.perf_counter()
        res_no_pca = call("aeo_audit_semantic_clusters", {"pages": pages, "include_pca": False})
        dt_no_pca = time.perf_counter() - t0
        self.assertEqual(res_no_pca["summary"]["total_pages"], 500)
        self.assertLess(dt_no_pca, 1.0, f"N=500 (include_pca=False) took {dt_no_pca:.3f}s")

        t1 = time.perf_counter()
        res_pca = call("aeo_audit_semantic_clusters", {"pages": pages, "include_pca": True})
        dt_pca = time.perf_counter() - t1
        self.assertEqual(len(res_pca["pca_2d"]["points"]), 500)
        self.assertLess(dt_pca, 1.0, f"N=500 (include_pca=True) took {dt_pca:.3f}s")

    def test_m1_invalid_port_links_and_urls_never_crash_semantic_audit(self) -> None:
        pages = [
            {
                "url": "https://example.invalid/p1",
                "title": "Port Resilience",
                "html": (
                    "<h1>Port Resilience</h1>"
                    '<a href="https://example.invalid:99999/bad">Out of range port</a>'
                    '<a href="https://example.invalid:abc/bad2">Alpha port</a>'
                    "<p>Valid body text remains extractable.</p>"
                ),
            }
        ]
        res = call("aeo_audit_semantic_clusters", {"pages": pages})
        self.assertEqual(res["summary"]["total_pages"], 1)
        self.assertTrue(res["ok"])

    def test_m2_duplicate_urls_entity_anaphora_outliers_dual_model_and_rsc_script(self) -> None:
        # 1. Duplicate normalized URLs rejected cleanly (no self-cannibalizing pair)
        with self.assertRaisesRegex(ValueError, "Duplicate normalized"):
            call(
                "aeo_audit_semantic_clusters",
                {
                    "pages": [
                        {"url": "https://example.invalid/dup", "title": "Dup A", "text": "alpha beta"},
                        {"url": "https://example.invalid/dup/", "title": "Dup B", "text": "alpha beta"},
                    ]
                },
            )

        # 2. Entity-aware anaphora: explicit entity in H2 opening is NOT falsely flagged
        html_entity = (
            "<h1>Kubernetes Autoscaling Guide</h1>"
            "<h2>Cluster Overview</h2>"
            "<p>This Kubernetes Autoscaling Guide explains horizontal pod autoscaler metrics.</p>"
            "<h2>Tuning</h2>"
            "<p>It adjusts replica counts automatically every fifteen seconds.</p>"
        )
        ana_res = call(
            "aeo_audit_semantic_clusters",
            {
                "pages": [
                    {
                        "url": "https://example.invalid/k8s-hpa",
                        "title": "Kubernetes Autoscaling Guide",
                        "html": html_entity,
                    }
                ]
            },
        )
        self.assertEqual(len(ana_res["anaphora_warnings"]), 1)
        self.assertEqual(ana_res["anaphora_warnings"][0]["heading"], "Tuning")

        # 3. 3-related + 1-unrelated corpus flags ONLY the real outlier (/sourdough)
        corpus = [
            {
                "url": "https://example.invalid/k8s-hpa",
                "title": "Kubernetes Horizontal Pod Autoscaling",
                "category": "devops",
                "text": "Kubernetes horizontal pod autoscaling adjusts cluster deployment replicas using CPU and memory metrics.",
            },
            {
                "url": "https://example.invalid/k8s-vpa",
                "title": "Kubernetes Vertical Pod Autoscaling",
                "category": "devops",
                "text": "Kubernetes vertical pod autoscaling tunes container CPU and memory requests across cluster deployments.",
            },
            {
                "url": "https://example.invalid/k8s-ca",
                "title": "Kubernetes Cluster Autoscaler Nodes",
                "category": "devops",
                "text": "Kubernetes cluster autoscaler provisions worker nodes when pod scheduling requests exceed cluster capacity.",
            },
            {
                "url": "https://example.invalid/sourdough",
                "title": "Artisan Sourdough Bread Baking",
                "category": "devops",
                "text": "Ferment wild yeast levain with stoneground flour, fold hydrated dough, and bake in a preheated Dutch oven.",
            },
        ]
        out_res = call("aeo_audit_semantic_clusters", {"pages": corpus})
        self.assertEqual([o["url"] for o in out_res["semantic_outliers"]], ["https://example.invalid/sourdough"])

        # 4. Dual-model disagreement (model_a=0.95, model_b=0.70, mean=0.825 < 0.85) still surfaces pair with both_models_agree=False
        # cos([1,0], [0.95, sqrt(1-0.95^2)]) = 0.95; cos([1,0], [0.70, sqrt(1-0.70^2)]) = 0.70
        dm_res = call(
            "aeo_audit_semantic_clusters",
            {
                "pages": [
                    {"url": "https://example.invalid/a", "title": "A"},
                    {"url": "https://example.invalid/b", "title": "B"},
                ],
                "vectors": {
                    "model_a": {
                        "https://example.invalid/a": [1.0, 0.0],
                        "https://example.invalid/b": [0.95, math.sqrt(1.0 - 0.95**2)],
                    },
                    "model_b": {
                        "https://example.invalid/a": [1.0, 0.0],
                        "https://example.invalid/b": [0.70, math.sqrt(1.0 - 0.70**2)],
                    },
                },
            },
        )
        self.assertEqual(len(dm_res["cannibalization_pairs"]), 1)
        self.assertFalse(dm_res["cannibalization_pairs"][0]["both_models_agree"])
        self.assertEqual(dm_res["summary"]["consensus_cannibalization_pair_count"], 0)

        # 5. Single unclosed <script> (Next.js RSC payload snippet) must NOT false-fail prescreen
        rsc_html = '<h1>Next App</h1><p>Visible content for indexing.</p><script>self.__next_f.push([1,"chunk"])'
        rsc_res = call(
            "aeo_audit_semantic_clusters",
            {"pages": [{"url": "https://example.invalid/rsc", "title": "Next App", "html": rsc_html}]},
        )
        self.assertTrue(rsc_res["ok"])

    def test_b4_and_m5_ipv4_mapped_ipv6_vendor_keys_live_sessions_and_sig_agent(self) -> None:
        lines = [
            # B4: IPv4-mapped IPv6 matches IPv4 CIDR
            json.dumps({"ip": "::ffff:20.15.240.1", "status": 200, "path": "/docs", "user_agent": "GPTBot/1.0", "timestamp": "2026-12-18T10:00:00.000Z"}),
            json.dumps({"ip": "20.15.240.1", "status": 200, "path": "/docs2", "user_agent": "GPTBot/1.0", "timestamp": "2026-12-18T10:00:00.100Z"}),
            # B4: IPv4-mapped IPv6 outside CIDR is still flagged as spoofed
            json.dumps({"ip": "::ffff:198.51.100.7", "status": 200, "path": "/docs", "user_agent": "OAI-SearchBot/1.0"}),
            # M5: vendor keys for google, anthropic, perplexity, apple, amazon, duckduckgo
            json.dumps({"ip": "66.249.66.1", "status": 200, "path": "/g", "user_agent": "Googlebot/2.1"}),
            json.dumps({"ip": "160.79.104.5", "status": 200, "path": "/c", "user_agent": "Claude-SearchBot/1.0"}),
            json.dumps({"ip": "18.97.9.10", "status": 200, "path": "/p", "user_agent": "PerplexityBot/1.0"}),
            json.dumps({"ip": "17.58.100.1", "status": 200, "path": "/ap", "user_agent": "Applebot/0.3"}),
            json.dumps({"ip": "54.239.2.1", "status": 200, "path": "/az", "user_agent": "Amzn-SearchBot/1.0"}),
            json.dumps({"ip": "52.142.26.1", "status": 200, "path": "/ddg", "user_agent": "DuckAssistBot/1.0", "timestamp": "2026-12-18T10:05:00.000Z"}),
            json.dumps({"ip": "52.142.26.1", "status": 200, "path": "/ddg2", "user_agent": "DuckAssistBot/1.0", "timestamp": "2026-12-18T10:05:00.200Z"}),
            # M5: IP-less live fetcher hits must NOT be bundled together
            json.dumps({"status": 200, "path": "/noip1", "user_agent": "ChatGPT-User/1.0", "timestamp": "2026-12-18T10:06:00.000Z"}),
            json.dumps({"status": 200, "path": "/noip2", "user_agent": "ChatGPT-User/1.0", "timestamp": "2026-12-18T10:06:00.100Z"}),
            # M5: RFC 9421 Dictionary unwrap + CRLF rejection + non-string rejection
            json.dumps({"status": 200, "path": "/s1", "user_agent": "ChatGPT-User/1.0", "Signature-Agent": 'sig1="https://chatgpt.com"'}),
            json.dumps({"status": 200, "path": "/s2", "user_agent": "ChatGPT-User/1.0", "Signature-Agent": "https://evil.invalid\r\nX-Injected: 1"}),
            json.dumps({"status": 200, "path": "/s3", "user_agent": "ChatGPT-User/1.0", "Signature-Agent": True}),
            json.dumps({"status": 200, "path": "/s4", "user_agent": "ChatGPT-User/1.0", "Signature-Agent": ["https://list.invalid"]}),
            json.dumps({"status": 200, "path": "/s5", "user_agent": "ChatGPT-User/1.0", "headers": {"Signature-Agent": ["https://hdrlist.invalid"]}}),
        ]
        res = call(
            "aeo_analyze_bot_logs",
            {
                "lines": lines,
                "ip_ranges": {
                    "openai": ["20.15.240.0/24"],
                    "google": ["66.249.64.0/19"],
                    "anthropic": ["160.79.104.0/23"],
                    "perplexity": ["18.97.9.0/24"],
                    "apple": ["17.58.0.0/16"],
                    "amazon": ["54.239.0.0/16"],
                    "duckduckgo": ["52.142.26.0/24"],
                },
            },
        )
        ipv = res["ip_verification"]
        self.assertEqual(ipv["per_bot"]["GPTBot"]["verified_hits"], 2)
        self.assertEqual(ipv["per_bot"]["GPTBot"]["spoofed_ip_hits"], 0)
        self.assertEqual(ipv["per_bot"]["OAI-SearchBot"]["spoofed_ip_hits"], 1)
        for bname in ("Googlebot", "Claude-SearchBot", "PerplexityBot", "Applebot", "Amzn-SearchBot", "DuckAssistBot"):
            self.assertGreaterEqual(ipv["per_bot"][bname]["verified_hits"], 1, bname)
        self.assertEqual(ipv["unknown_bot_hits"], 0)

        # Only DuckAssistBot (live fetcher WITH IP) bundled; GPTBot (batch crawler) & IP-less ChatGPT-User excluded
        fs = res["fanout_sessions"]
        self.assertEqual(fs["session_count"], 1)
        self.assertEqual(fs["multi_page_sessions"], 1)
        self.assertEqual(
            fs["top_co_fetched_pairs"],
            [{"paths": ["/ddg", "/ddg2"], "path_a": "/ddg", "path_b": "/ddg2", "count": 1, "co_fetches": 1}],
        )

        # Signature-Agent: only valid RFC 9421 sig1="..." counted; CRLF and non-strings ignored
        self.assertEqual(res["web_bot_auth_hits"], 1)
        self.assertEqual(res["signature_agents"], {"https://chatgpt.com": 1})

    def test_m6_gsc_delta_and_scoreboard_branded_classification_and_search_type(self) -> None:
        # Relaxed case-insensitive/hyphenated/spaced branded_classification + null snake_case not shadowing camelCase
        delta_res = call(
            "aeo_classify_gsc_delta",
            {
                "scope": "generativeAi",
                "branded_classification": None,
                "brandedClassification": "non-branded",
                "rows": [
                    {
                        "url": "https://example.invalid/a",
                        "clicks_before": 100,
                        "clicks_after": 80,
                        "impressions_before": 1000,
                        "impressions_after": 1100,
                        "branded_classification": "non branded",
                    },
                    {
                        "url": "https://example.invalid/b",
                        "clicks_before": 50,
                        "clicks_after": 60,
                        "impressions_before": 500,
                        "impressions_after": 520,
                        "branded_classification": None,
                        "brandedClassification": "branded",
                    },
                ],
                "ai_totals_before": {"clicks": 150, "impressions": 1500},
                "ai_totals_after": {"clicks": 140, "impressions": 1620},
            },
        )
        self.assertEqual(delta_res["branded_classification"], "NON_BRANDED")
        self.assertFalse(delta_res["ai_totals_summary"]["includes_brand_searches"])
        self.assertEqual(
            delta_res["summary"]["branded_breakdown"]["page_counts"],
            {"BRANDED": 1, "NON_BRANDED": 1, "UNCLASSIFIED": 0},
        )

        # Scoreboard: branded_classification (without brand_regex!), camelCase fallback, search_type, includes_brand_searches=False
        sb_weeks = [
            {
                "week_start": "2026-12-01",
                "week_end": "2026-12-07",
                "queries": [
                    {"query": "brand term", "clicks": 40, "impressions": 200, "branded_classification": "branded"},
                    {"query": "how to file", "clicks": 20, "impressions": 400, "branded_classification": None, "brandedClassification": "non-branded"},
                ],
                "ai_totals": {"clicks": 10, "impressions": 300},
                "site_totals": {"clicks": 100, "impressions": 2000},
            },
            {
                "week_start": "2026-12-08",
                "week_end": "2026-12-14",
                "queries": [
                    {"query": "brand term", "clicks": 42, "impressions": 210, "branded_classification": "BRANDED"},
                    {"query": "how to file", "clicks": 30, "impressions": 500, "brandedClassification": "NON_BRANDED"},
                ],
                "ai_totals": {"clicks": 15, "impressions": 450},
                "site_totals": {"clicks": 120, "impressions": 2400},
            },
        ]
        sb_res = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": sb_weeks,
                "search_type": "webMultimodal",
                "branded_classification": None,
                "brandedClassification": "non-branded",
            },
        )
        self.assertTrue(sb_res["ok"])
        self.assertEqual(sb_res["search_type"], "webMultimodal")
        self.assertEqual(sb_res["branded_classification"], "NON_BRANDED")
        self.assertFalse(sb_res["ai_trend"]["includes_brand_searches"])
        self.assertFalse(sb_res["tracks_ai"]["includes_brand_searches"])
        self.assertFalse(sb_res["weeks"][0]["ai_search"]["includes_brand_searches"])
        self.assertTrue(sb_res["weeks"][0]["branded_classification_used"])
        self.assertEqual(sb_res["weeks"][0]["brand_clicks"], 40)
        self.assertEqual(sb_res["weeks"][0]["non_brand_clicks"], 20)

        # Conflicting branded_classification vs brandedClassification rejected in scoreboard
        with self.assertRaises(ValueError):
            call(
                "aeo_compute_seo_scoreboard",
                {
                    "weeks": sb_weeks,
                    "branded_classification": "BRANDED",
                    "brandedClassification": "NON_BRANDED",
                },
            )
        # Invalid search_type rejected
        with self.assertRaises(ValueError):
            call("aeo_compute_seo_scoreboard", {"weeks": sb_weeks, "search_type": "invalidType"})
        # Direct call conflict check on watch_scoreboard
        with self.assertRaises(ValueError):
            watch_scoreboard.compute_seo_scoreboard(
                sb_weeks, branded_classification="BRANDED", brandedClassification="NON_BRANDED"
            )

    def test_m8_offer_includes_item_condition_matching_kit(self) -> None:
        offer = {"@context": "https://schema.org", "@type": "Offer", "price": 0, "priceCurrency": "USD"}
        res = call("aeo_audit_schema", {"jsonld": offer})
        self.assertTrue(res["ok"])
        self.assertEqual(
            res["nodes"][0]["missing_recommended"],
            ["availability", "itemCondition", "seller", "url"],
        )
        self.assertEqual(res["summary"]["low"], 4)


class VisibilityHistoryMcpTests(unittest.TestCase):
    def test_longitudinal_sorting_deltas_retention_cliffs_and_directions(self) -> None:
        # Out-of-order snapshots spanning > 16 months (> 487 days)
        snaps = [
            {
                "date": "2026-12-15",
                "gsc": {"clicks": 600, "impressions": 15000, "ai_clicks": 90, "ai_impressions": 2200},
                "bing_ai": {"citations": 40, "cited_pages": 15},
                "bot_logs": {"total_ai_hits": 500, "blocked_hits": 0, "multi_page_sessions": 30},
                "brand_audit": {
                    "mention_rate_pct": 80.0,
                    "recommendation_rate_pct": 60.0,
                    "first_pick_rate_pct": 35.0,
                    "link_rate_pct": 70.0,
                },
                "attribution": {
                    "visits": 150,
                    "conversions": 10,
                    "revenue_usd": 2990.0,
                    "self_reported_conversions": 6,
                },
            },
            {
                "date": "2025-07-01",
                "gsc": {"clicks": 300, "impressions": 10000, "ai_clicks": 20, "ai_impressions": 800},
                "bing_ai": {"citations": 10, "cited_pages": 4},
                "bot_logs": {"total_ai_hits": 200, "blocked_hits": 25, "multi_page_sessions": 8},
                "brand_audit": {
                    "mention_rate_pct": 30.0,
                    "recommendation_rate_pct": 20.0,
                    "first_pick_rate_pct": 5.0,
                    "link_rate_pct": 25.0,
                },
                "attribution": {
                    "visits": 40,
                    "conversions": 2,
                    "revenue_usd": 598.0,
                    "self_reported_conversions": 1,
                },
            },
            {
                "date": "2026-11-01",
                "gsc": {"clicks": 500, "impressions": 14000, "ai_clicks": 70, "ai_impressions": 1800},
                "bing_ai": {"citations": 30, "cited_pages": 12},
                "bot_logs": {"total_ai_hits": 420, "blocked_hits": 5, "multi_page_sessions": 22},
                "brand_audit": {
                    "mention_rate_pct": 70.0,
                    "recommendation_rate_pct": 50.0,
                    "first_pick_rate_pct": 25.0,
                    "link_rate_pct": 60.0,
                },
                "attribution": {
                    "visits": 110,
                    "conversions": 7,
                    "revenue_usd": 2093.0,
                    "self_reported_conversions": 4,
                },
            },
        ]
        res = call("aeo_summarize_visibility_history", {"brand": "Acme", "snapshots": snaps})
        self.assertTrue(res["ok"])
        self.assertEqual(res["brand"], "Acme")
        self.assertEqual([s["date"] for s in res["series"]], ["2025-07-01", "2026-11-01", "2026-12-15"])

        rc = res["retention_coverage"]
        self.assertEqual(rc["span_days"], 532)
        self.assertTrue(rc["exceeds_chatgpt_28d"])
        self.assertTrue(rc["exceeds_bing_90d"])
        self.assertTrue(rc["exceeds_gsc_16m"])

        self.assertEqual(res["direction"], "improving")
        self.assertEqual(res["latest_vs_previous"]["gsc"]["clicks"]["delta"], 100)
        self.assertEqual(res["latest_vs_baseline"]["gsc"]["clicks"]["delta"], 300)
        self.assertEqual(res["latest_vs_baseline"]["gsc"]["clicks"]["delta_pct"], 100.0)
        # Inverted polarity on blocked_hits: 25 -> 0 is improving
        self.assertEqual(res["latest_vs_baseline"]["bot_logs"]["blocked_hits"]["delta"], -25)
        self.assertEqual(res["latest_vs_baseline"]["bot_logs"]["blocked_hits"]["direction"], "improving")
        self.assertEqual(res["latest_vs_baseline"]["brand_audit"]["mention_rate_pct"]["delta_pp"], 50.0)
        self.assertEqual(res["latest_vs_baseline"]["attribution"]["revenue_usd"]["delta"], 2392.0)

        # Single snapshot -> baseline_only, all retention flags False
        single = call("aeo_summarize_visibility_history", {"snapshots": [snaps[1]]})
        self.assertEqual(single["direction"], "baseline_only")
        self.assertEqual(single["retention_coverage"]["span_days"], 0)
        self.assertFalse(single["retention_coverage"]["exceeds_chatgpt_28d"])
        self.assertFalse(single["retention_coverage"]["exceeds_bing_90d"])
        self.assertFalse(single["retention_coverage"]["exceeds_gsc_16m"])

        # Regressing direction (30-day span: exceeds 28d only)
        reg = call(
            "aeo_summarize_visibility_history",
            {
                "snapshots": [
                    {"date": "2026-11-01", "gsc": {"clicks": 500}, "bot_logs": {"total_ai_hits": 200, "blocked_hits": 2}},
                    {"date": "2026-12-01", "gsc": {"clicks": 200}, "bot_logs": {"total_ai_hits": 100, "blocked_hits": 50}},
                ]
            },
        )
        self.assertEqual(reg["direction"], "regressing")
        self.assertTrue(reg["retention_coverage"]["exceeds_chatgpt_28d"])
        self.assertFalse(reg["retention_coverage"]["exceeds_bing_90d"])

        # Stable direction (95-day span: exceeds 28d & 90d, not 16m)
        stb = call(
            "aeo_summarize_visibility_history",
            {
                "snapshots": [
                    {"date": "2026-09-01", "gsc": {"clicks": 500}, "brand_audit": {"mention_rate_pct": 50.0}},
                    {"date": "2026-12-05", "gsc": {"clicks": 510}, "brand_audit": {"mention_rate_pct": 50.5}},
                ]
            },
        )
        self.assertEqual(stb["direction"], "stable")
        self.assertTrue(stb["retention_coverage"]["exceeds_chatgpt_28d"])
        self.assertTrue(stb["retention_coverage"]["exceeds_bing_90d"])
        self.assertFalse(stb["retention_coverage"]["exceeds_gsc_16m"])

    def test_hostile_inputs_return_tool_error_never_32603(self) -> None:
        session = _ready_session()
        hostile_args = [
            {"snapshots": [{"date": "2026-12-01", "attribution": {"revenue_usd": float("nan")}}]},
            {"snapshots": [{"date": "2026-12-01", "attribution": {"revenue_usd": float("inf")}}]},
            {"snapshots": [{"date": "2026-12-01", "attribution": {"revenue_usd": 10**400}}]},
            {"snapshots": [{"date": "2026-12-01", "gsc": {"clicks": 10**400}}]},
            {"snapshots": [{"date": "2026-12-01", "gsc": {"clicks": True}}]},
            {"snapshots": [{"date": "2026-12-01", "gsc": {"clicks": -5}}]},
            {"snapshots": [{"date": "2026-12-01", "brand_audit": {"mention_rate_pct": True}}]},
            {"snapshots": [{"date": "2026-12-01", "brand_audit": {"mention_rate_pct": 101.0}}]},
            {"snapshots": [{"date": "2026-02-30", "gsc": {"clicks": 10}}]},
            {"snapshots": [{"date": "2026-12-01", "gsc": {"clicks": 10}}, {"date": "2026-12-01", "gsc": {"clicks": 20}}]},
            {"snapshots": [{"date": "2026-12-01", "bot_logs": {"total_ai_hits": 10, "blocked_hits": 20}}]},
            {"snapshots": [{"date": "2026-12-01", "unexpected": 1}]},
        ]
        for idx, args in enumerate(hostile_args, start=50):
            with self.subTest(case=idx):
                with self.assertRaises(ValueError):
                    history.summarize_visibility_history(**args)
                resp = session.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": "aeo_summarize_visibility_history", "arguments": args},
                    }
                )
                self.assertNotIn("error", resp, resp)
                self.assertTrue(resp["result"]["isError"], resp)


if __name__ == "__main__":
    unittest.main()
