"""Unit and JSON-RPC Session tests for publish_watch, seo_scoreboard, and generativeAi gsc_delta MCP tools."""

import json
import math
import time
import unittest

from parapro_aeo_mcp.__main__ import Session
from parapro_aeo_mcp.gsc_delta import classify_gsc_delta
from parapro_aeo_mcp.tools import TOOLS, call, catalogue
from parapro_aeo_mcp.watch_scoreboard import (
    AI_DATA_START,
    compute_seo_scoreboard,
    evaluate_publish_watch,
)


def _ready_session():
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


class PublishWatchMcpTests(unittest.TestCase):
    def test_html_tags_svg_title_ignored_and_jsonld_validation(self):
        html_ok = (
            "<html><head>"
            "<svg><title>SVG Icon Title Must Be Ignored</title></svg>"
            "<title>  Oklahoma ORA Guide  </title>"
            '<meta name="description" content="Public records under 51 O.S. 24A.1 et seq.">'
            '<link rel="canonical" href="https://example.invalid/ora-guide">'
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Article","headline":"Oklahoma ORA Guide"}</script>'
            "</head><body><svg><title>Another SVG</title></svg><h1>Oklahoma ORA Guide</h1></body></html>"
        )
        res = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-12-17",
                "items": [
                    {
                        "url": "https://example.invalid/ora-guide",
                        "published_at": "2026-12-01",
                        "expected_title": "Oklahoma ORA Guide",
                        "expected_canonical": "https://example.invalid/ora-guide",
                        "html": html_ok,
                        "baseline_clicks_7d": 100,
                        "current_clicks_7d": 110,
                        "baseline_impr_7d": 2000,
                        "current_impr_7d": 2100,
                    }
                ],
            },
        )
        self.assertTrue(res["ok"])
        item = res["items"][0]
        self.assertEqual(item["status"], "ok")
        self.assertEqual(item["html_check"]["title"], "Oklahoma ORA Guide")
        self.assertEqual(item["html_check"]["title_count"], 1)
        self.assertEqual(item["html_check"]["jsonld_valid_count"], 1)
        self.assertEqual(item["html_check"]["issues"], [])

        # Missing title (only <svg><title> present), missing meta description, missing canonical, bad JSON-LD
        html_bad = (
            "<html><head>"
            '<script type="application/ld+json">{not valid json}</script>'
            "</head><body><svg><title>Icon Only</title></svg><p>Body</p></body></html>"
        )
        res_bad = evaluate_publish_watch(
            [{"url": "https://example.invalid/broken", "html": html_bad}],
            as_of="2026-12-17",
        )
        self.assertFalse(res_bad["ok"])
        codes = {i["code"] for i in res_bad["items"][0]["html_check"]["issues"]}
        self.assertIn("missing_title", codes)
        self.assertIn("missing_meta_description", codes)
        self.assertIn("missing_canonical", codes)
        self.assertIn("invalid_jsonld", codes)

    def test_malformed_marked_section_returns_is_error_never_32603(self):
        from html.parser import HTMLParser
        from unittest.mock import patch

        bad_html = "<p>hello</p><![unknown]>"
        session = _ready_session()
        live_resp = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "aeo_evaluate_publish_watch",
                    "arguments": {
                        "items": [{"url": "https://example.invalid/bad", "html": bad_html}]
                    },
                },
            }
        )
        self.assertNotIn("error", live_resp, live_resp)

        with patch.object(
            HTMLParser,
            "feed",
            side_effect=AssertionError("unknown status keyword 'unknown' in marked section"),
        ):
            with self.assertRaises(ValueError) as ctx:
                evaluate_publish_watch([{"url": "https://example.invalid/bad", "html": bad_html}])
            self.assertIn("Malformed", str(ctx.exception))

            resp = session.handle(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "aeo_evaluate_publish_watch",
                        "arguments": {
                            "items": [{"url": "https://example.invalid/bad", "html": bad_html}]
                        },
                    },
                }
            )
            self.assertNotIn("error", resp, resp)
            self.assertTrue(resp["result"]["isError"])
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertIn("Malformed", payload["error"])

    def test_strict_gsc_3_day_lag_waiting_for_data_never_silent_zero(self):
        # Published 2026-12-01, window=7, lag=3 -> ready_date = 2026-12-11
        # On 2026-12-10 settled_days = 6 < 7 -> MUST be waiting_for_data even if current=0!
        res_wait = evaluate_publish_watch(
            [
                {
                    "url": "https://example.invalid/new-page",
                    "published_at": "2026-12-01",
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 0,
                    "baseline_impr_7d": 1000,
                    "current_impr_7d": 0,
                    "baseline_ai_clicks_7d": 20,
                    "current_ai_clicks_7d": 0,
                }
            ],
            window_days=7,
            gsc_lag_days=3,
            as_of="2026-12-10",
        )
        self.assertTrue(res_wait["ok"])
        item = res_wait["items"][0]
        self.assertEqual(item["status"], "waiting_for_data")
        self.assertFalse(item["window_complete"])
        self.assertEqual(item["ready_date"], "2026-12-11")
        self.assertEqual(item["traffic"]["status"], "waiting_for_data")
        self.assertEqual(item["ai_traffic"]["status"], "waiting_for_data")
        self.assertEqual(item["alerts"], [])

        # On 2026-12-11 settled_days = 7 >= 7 -> complete window confirmed zero triggers rollback alert!
        res_ready = evaluate_publish_watch(
            [
                {
                    "url": "https://example.invalid/new-page",
                    "published_at": "2026-12-01",
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 0,
                    "baseline_impr_7d": 1000,
                    "current_impr_7d": 0,
                }
            ],
            window_days=7,
            gsc_lag_days=3,
            as_of="2026-12-11",
        )
        self.assertFalse(res_ready["ok"])
        item_r = res_ready["items"][0]
        self.assertEqual(item_r["status"], "rollback_alert")
        self.assertTrue(item_r["window_complete"])
        self.assertTrue(item_r["traffic"]["rollback_recommended"])
        self.assertEqual(item_r["alerts"][0]["code"], "confirmed_zero_rollback")
        self.assertEqual(res_ready["summary"]["rollback_alert_count"], 1)

    def test_generative_ai_independent_alerts_and_data_error(self):
        # Overall traffic is healthy (+5%), while AI traffic drops 50% -> independent "AI " prefixed alert!
        res = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-12-17",
                "drop_threshold_pct": 25.0,
                "items": [
                    {
                        "url": "https://example.invalid/ai-drop",
                        "published_at": "2026-12-01",
                        "baseline_clicks_7d": 100,
                        "current_clicks_7d": 105,
                        "baseline_impr_7d": 1000,
                        "current_impr_7d": 1050,
                        "baseline_ai_clicks_7d": 40,
                        "current_ai_clicks_7d": 20,
                        "baseline_ai_impr_7d": 400,
                        "current_ai_impr_7d": 250,
                    },
                    {
                        "url": "https://example.invalid/ai-err",
                        "published_at": "2026-12-01",
                        "baseline_clicks_7d": 50,
                        "current_clicks_7d": 50,
                        "baseline_impr_7d": 500,
                        "current_impr_7d": 500,
                        "ai_gsc_error": "HTTP 429 quota exceeded",
                    },
                ],
            },
        )
        self.assertFalse(res["ok"])
        it0 = res["items"][0]
        self.assertEqual(it0["traffic"]["status"], "ok")
        self.assertEqual(it0["ai_traffic"]["status"], "alert")
        self.assertEqual(len(it0["alerts"]), 2)
        for alert in it0["alerts"]:
            self.assertEqual(alert["scope"], "generativeAi")
            self.assertTrue(alert["message"].startswith("AI "), alert["message"])

        it1 = res["items"][1]
        self.assertEqual(it1["status"], "data_error")
        self.assertEqual(it1["ai_traffic"]["status"], "data_error")
        self.assertTrue(it1["alerts"][0]["message"].startswith("AI "))
        self.assertEqual(res["summary"]["ai_data_error_count"], 1)

    def test_rejects_nonfinite_bool_negative_and_overflow_ints(self):
        bad_cases = [
            ({"items": [{"url": "https://ex.invalid", "baseline_clicks_7d": 10**400}]},),
            ({"items": [{"url": "https://ex.invalid", "baseline_clicks_7d": True}]},),
            ({"items": [{"url": "https://ex.invalid", "baseline_clicks_7d": -1}]},),
            ({"items": [{"url": "https://ex.invalid", "current_ai_impr_7d": 10**400}]},),
            ({"items": [{"url": "https://ex.invalid"}], "drop_threshold_pct": math.nan},),
            ({"items": [{"url": "https://ex.invalid"}], "drop_threshold_pct": math.inf},),
            ({"items": [{"url": "https://ex.invalid"}], "drop_threshold_pct": True},),
            ({"items": [{"url": "https://ex.invalid"}], "window_days": False},),
            ({"items": [{"url": "https://ex.invalid"}], "gsc_lag_days": -1},),
        ]
        for (kwargs,) in bad_cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    evaluate_publish_watch(**kwargs)


class SeoScoreboardMcpTests(unittest.TestCase):
    def test_brand_regex_redos_rejection_fast(self):
        base_weeks = [
            {
                "week_start": "2026-12-01",
                "queries": [{"query": "a" * 300, "clicks": 1, "impressions": 10}],
            }
        ]
        for bad_pat in ("(a+)+$", "a*a*a*b", "(?x)a * a * a * b", "a{,50}a{,50}a{,50}b"):
            with self.subTest(pattern=bad_pat):
                t0 = time.perf_counter()
                with self.assertRaises(ValueError):
                    compute_seo_scoreboard(base_weeks, brand_regex=bad_pat)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(dt_ms, 50.0, f"ReDoS rejection took {dt_ms:.2f}ms")

                t1 = time.perf_counter()
                with self.assertRaises(ValueError):
                    compute_seo_scoreboard(base_weeks, brand_regex=r"\bexample\b", t1_regex=bad_pat)
                dt_ms2 = (time.perf_counter() - t1) * 1000.0
                self.assertLess(dt_ms2, 50.0, f"t1_regex ReDoS rejection took {dt_ms2:.2f}ms")

    def test_position_leak_data_error_and_empty_response_aggregation_type(self):
        weeks = [
            {
                "week_start": "2026-12-01",
                "week_end": "2026-12-07",
                "queries": [{"query": "public records guide", "clicks": 10, "impressions": 100}],
                "ai_response": {"responseAggregationType": "byProperty"},
            },
            {
                "week_start": "2026-12-08",
                "week_end": "2026-12-14",
                "queries": [{"query": "public records guide", "clicks": 15, "impressions": 150}],
                "ai_queries": [
                    {"query": "public records guide", "clicks": 3, "impressions": 40, "position": 4.2}
                ],
            },
        ]
        res = call("aeo_compute_seo_scoreboard", {"weeks": weeks, "brand_regex": r"\bexample\b"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["ai_data_start"], AI_DATA_START)

        # Week 1: raw GSC responseAggregationType with omitted rows is valid empty, NOT data_error!
        w1_ai = res["weeks"][0]["ai_search"]
        self.assertEqual(w1_ai["status"], "ok")
        self.assertTrue(w1_ai["empty_rows"])
        self.assertEqual(w1_ai["response_aggregation_type"], "byProperty")
        self.assertEqual(w1_ai["ai_query_clicks"], 0)
        self.assertTrue(w1_ai["includes_brand_searches"])

        # Week 2: position leak -> data_error!
        w2_ai = res["weeks"][1]["ai_search"]
        self.assertEqual(w2_ai["status"], "data_error")
        self.assertEqual(w2_ai["error_code"], "position_leak")
        self.assertTrue(res["ai_trend"]["position_leak_detected"])
        self.assertEqual(res["ai_trend"]["data_error_weeks"], 1)
        # Latest week failed AI fetch -> stale trend!
        self.assertTrue(res["ai_trend"]["stale"])

        # Raw malformed ai_response without rows or responseAggregationType -> data_error!
        res_bad = compute_seo_scoreboard(
            [
                {
                    "week_start": "2026-12-01",
                    "week_end": "2026-12-07",
                    "queries": [{"query": "q", "clicks": 1, "impressions": 5}],
                    "ai_response": {"unexpected": 1},
                }
            ],
            brand_regex=r"\bexample\b",
        )
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["weeks"][0]["ai_search"]["status"], "data_error")

    def test_dimensionless_share_partial_window_stale_and_four_tracks_with_ai_join(self):
        weeks = [
            {
                # Straddles AI_DATA_START (2026-05-18) -> partial_window=True!
                "week_start": "2026-05-15",
                "week_end": "2026-05-21",
                "queries": [
                    {"query": "example brand", "clicks": 50, "impressions": 200},
                    {"query": "oklahoma ora request", "clicks": 10, "impressions": 200},
                ],
                "ai_totals": {"clicks": 10, "impressions": 200},
                "site_totals": {"clicks": 200, "impressions": 2000},
            },
            {
                "week_start": "2026-05-22",
                "week_end": "2026-05-28",
                "queries": [
                    {"query": "example brand", "clicks": 55, "impressions": 220},
                    {"query": "oklahoma ora request", "clicks": 20, "impressions": 400},
                ],
                "ai_totals": {"clicks": 20, "impressions": 450},
                "site_totals": {"clicks": 250, "impressions": 3000},
            },
            {
                "week_start": "2026-05-29",
                "week_end": "2026-06-04",
                "queries": [
                    {"query": "example brand", "clicks": 60, "impressions": 240},
                    {"query": "oklahoma ora request", "clicks": 30, "impressions": 600},
                ],
                "ai_totals": {"clicks": 30, "impressions": 600},
                "site_totals": {"clicks": 300, "impressions": 3000},
            },
        ]
        pages = [
            {"url": "https://example.invalid/guides/ora", "clicks": 30, "impressions": 500, "position": 6.5},
            {"url": "https://example.invalid/guides/top", "clicks": 80, "impressions": 800, "position": 1.8},
            {"url": "https://example.invalid/pricing", "clicks": 45, "impressions": 400, "position": 12.0},
            {"url": "https://example.invalid/blog/striking", "clicks": 25, "impressions": 600, "position": 8.5},
            {"url": "https://example.invalid/blog/deep", "clicks": 5, "impressions": 200, "position": 18.0},
            {"url": "https://example.invalid/", "clicks": 90, "impressions": 1000, "position": 6.0},
            {"url": "https://other-host.invalid/guides/off", "clicks": 999, "impressions": 9999, "position": 5.0},
        ]
        ai_pages = [
            {"url": "https://example.invalid/guides/ora/", "clicks": 8, "impressions": 150},
            {"url": "https://example.invalid/pricing", "clicks": 5, "impressions": 90},
            {"url": "https://example.invalid/blog/striking/", "clicks": 4, "impressions": 70},
            {"url": "https://example.invalid/unmatched-page", "clicks": 2, "impressions": 40},
            {"url": "https://other-host.invalid/guides/off", "clicks": 500, "impressions": 5000},
        ]
        res = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": weeks,
                "brand_regex": r"\bexample\b",
                "pages": pages,
                "ai_pages": ai_pages,
                "t1_regex": r"^/guides/",
                "t2_paths": ["/pricing"],
                "allowed_hosts": ["example.invalid"],
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["non_brand_curve"]["slope_clicks_per_week"], 10.0)
        self.assertEqual(res["non_brand_curve"]["clicks_direction"], "growing")
        self.assertEqual(res["non_brand_curve"]["slope_impressions_per_week"], 200.0)

        # Week 1 straddled 2026-05-18 -> partial_window=True, excluded from full-week AI trend
        self.assertTrue(res["weeks"][0]["ai_search"]["partial_window"])
        self.assertEqual(res["weeks"][0]["ai_search"]["ai_share_of_site_impressions_pct"], 10.0)
        self.assertEqual(res["weeks"][1]["ai_search"]["ai_share_of_site_impressions_pct"], 15.0)
        self.assertEqual(res["weeks"][2]["ai_search"]["ai_share_of_site_impressions_pct"], 20.0)
        self.assertTrue(res["ai_trend"]["partial_window"])
        self.assertEqual(res["ai_trend"]["eligible_weeks"], 2)
        self.assertFalse(res["ai_trend"]["stale"])
        self.assertEqual(res["ai_trend"]["latest_ai_share_of_site_impressions_pct"], 20.0)

        # Unified exclusive 4-track verification + host filtering:
        # T1: /guides/ora, /guides/top (2)
        # T2: /pricing (1)
        # T4 (non-homepage, non-T1/T2, pos 4.0..15.0): /blog/striking (1)
        # T3 (remaining): /blog/deep (pos 18 > 15), / (homepage excluded from T4) (2)
        self.assertEqual(res["tracks"]["excluded_off_host_pages"], 1)
        self.assertEqual(res["tracks"]["track_1"]["page_count"], 2)
        self.assertEqual(res["tracks"]["track_2"]["page_count"], 1)
        self.assertEqual(res["tracks"]["track_3"]["page_count"], 2)
        self.assertEqual(res["tracks"]["track_4"]["page_count"], 1)
        self.assertEqual(res["tracks"]["track_4"]["position_max"], 15.0)

        # Tracks AI: exclusive T1/T2/T4 (joined overall position 4..15)/T3
        self.assertEqual(res["tracks_ai"]["status"], "ok")
        self.assertEqual(res["tracks_ai"]["excluded_off_host_pages"], 1)
        self.assertEqual(res["tracks_ai"]["track_1"]["page_count"], 1)
        self.assertEqual(res["tracks_ai"]["track_2"]["page_count"], 1)
        self.assertEqual(res["tracks_ai"]["track_3"]["page_count"], 1)
        t4_ai = res["tracks_ai"]["track_4"]
        self.assertEqual(t4_ai["page_count"], 1)
        self.assertEqual(t4_ai["matched_overall_pages"], 1)
        self.assertEqual(t4_ai["unmatched_ai_pages"], 1)
        self.assertEqual(t4_ai["status"], "partial")
        joined_pos = {p["path"]: p["overall_position"] for p in t4_ai["top_pages"]}
        self.assertEqual(joined_pos["/blog/striking"], 8.5)

        # ai_pages position leak -> tracks_ai status=data_error and top-level ok=False
        res_leak = compute_seo_scoreboard(
            weeks,
            brand_regex=r"\bexample\b",
            pages=pages,
            ai_pages=[{"url": "https://example.invalid/pricing", "clicks": 5, "impressions": 90, "position": 4.0}],
        )
        self.assertFalse(res_leak["ok"])
        self.assertEqual(res_leak["tracks_ai"]["status"], "data_error")
        self.assertEqual(res_leak["tracks_ai"]["error_code"], "position_leak")

    def test_jsonrpc_session_roundtrip_and_annotations(self):
        self.assertEqual(len(TOOLS), 24)
        cat = {t["name"]: t for t in catalogue()}
        for name in ("aeo_evaluate_publish_watch", "aeo_compute_seo_scoreboard"):
            self.assertIn(name, cat)
            self.assertTrue(cat[name]["annotations"]["readOnlyHint"])
            self.assertFalse(cat[name]["annotations"]["destructiveHint"])
            self.assertFalse(cat[name]["annotations"]["openWorldHint"])

        session = _ready_session()
        resp = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "aeo_compute_seo_scoreboard",
                    "arguments": {
                        "weeks": [{"week_start": "2026-12-01", "non_brand_clicks": 10, "non_brand_impressions": 100}],
                        "brand_regex": "(a+)+$",
                    },
                },
            }
        )
        self.assertNotIn("error", resp)
        self.assertTrue(resp["result"]["isError"])


class GscDeltaGenerativeAiMcpTests(unittest.TestCase):
    def test_generative_ai_scope_classification_and_dimensionless_share(self):
        res = call(
            "aeo_classify_gsc_delta",
            {
                "scope": "generativeAi",
                "rows": [
                    {
                        "url": "https://example.invalid/ctr-loss",
                        "clicks_before": 100,
                        "clicks_after": 60,
                        "impressions_before": 1000,
                        "impressions_after": 1000,
                    },
                    {
                        "url": "https://example.invalid/demand-loss",
                        "clicks_before": 80,
                        "clicks_after": 40,
                        "impressions_before": 1000,
                        "impressions_after": 600,
                    },
                    {
                        "url": "https://example.invalid/gain",
                        "clicks_before": 20,
                        "clicks_after": 35,
                        "impressions_before": 400,
                        "impressions_after": 500,
                    },
                ],
                "baseline_start": "2026-11-01",
                "baseline_end": "2026-11-09",
                "compare_start": "2026-12-02",
                "compare_end": "2026-12-10",
                "ai_totals_before": {"clicks": 200, "impressions": 2400},
                "ai_totals_after": {"clicks": 135, "impressions": 2100},
                "site_totals_before": {"clicks": 2000, "impressions": 24000},
                "site_totals_after": {"clicks": 1800, "impressions": 21000},
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["scope"], "generativeAi")
        by_url = {p["url"]: p for p in res["pages"]}
        self.assertEqual(by_url["https://example.invalid/ctr-loss"]["bucket"], "CTR_AIO")
        self.assertIsNone(by_url["https://example.invalid/ctr-loss"]["position_before"])
        self.assertIsNone(by_url["https://example.invalid/ctr-loss"]["position_after"])
        self.assertEqual(by_url["https://example.invalid/demand-loss"]["bucket"], "DEMAND")
        self.assertEqual(by_url["https://example.invalid/gain"]["bucket"], "GAIN")
        self.assertEqual(res["summary"]["bucket_counts"]["POSITION"], 0)

        ai_sum = res["ai_totals_summary"]
        self.assertTrue(ai_sum["includes_brand_searches"])
        self.assertEqual(ai_sum["ai_share_of_site_impressions_before_pct"], 10.0)
        self.assertEqual(ai_sum["ai_share_of_site_impressions_after_pct"], 10.0)
        self.assertEqual(ai_sum["ai_share_of_site_impressions_delta_pp"], 0.0)
        self.assertEqual(ai_sum["ai_clicks_delta"], -65)

    def test_generative_ai_strict_position_leak_rejection_rows_csv_and_totals(self):
        # Row position_before leak
        with self.assertRaises(ValueError) as ctx:
            call(
                "aeo_classify_gsc_delta",
                {
                    "scope": "generativeAi",
                    "rows": [
                        {
                            "url": "https://example.invalid/p",
                            "clicks_before": 10,
                            "clicks_after": 5,
                            "impressions_before": 100,
                            "impressions_after": 100,
                            "position_before": 3.2,
                        }
                    ],
                },
            )
        self.assertIn("position_leak", str(ctx.exception))

        # ai_totals_before position leak
        with self.assertRaises(ValueError) as ctx2:
            call(
                "aeo_classify_gsc_delta",
                {
                    "scope": "generativeAi",
                    "rows": [
                        {
                            "url": "https://example.invalid/p",
                            "clicks_before": 10,
                            "clicks_after": 12,
                            "impressions_before": 100,
                            "impressions_after": 110,
                        }
                    ],
                    "ai_totals_before": {"clicks": 10, "impressions": 100, "position": 2.0},
                },
            )
        self.assertIn("position_leak", str(ctx2.exception))

        # CSV with Position columns rejected in generativeAi scope
        csv_with_pos = (
            "Top pages,Last 28 days Clicks,Previous 28 days Clicks,"
            "Last 28 days Impressions,Previous 28 days Impressions,"
            "Last 28 days Position,Previous 28 days Position\n"
            "https://example.invalid/p,10,20,200,200,3.0,3.1\n"
        )
        with self.assertRaises(ValueError) as ctx3:
            classify_gsc_delta(csv_text=csv_with_pos, scope="generativeAi")
        self.assertIn("position_leak", str(ctx3.exception))

        # CSV without Position columns accepted in generativeAi scope
        csv_ai = (
            "Top pages,Last 28 days Clicks,Previous 28 days Clicks,"
            "Last 28 days Impressions,Previous 28 days Impressions\n"
            "https://example.invalid/p,10,20,200,200\n"
        )
        res_csv = call("aeo_classify_gsc_delta", {"csv_text": csv_ai, "scope": "generativeAi"})
        self.assertEqual(res_csv["pages"][0]["bucket"], "CTR_AIO")
        self.assertIsNone(res_csv["pages"][0]["position_before"])


class AstraReviewRegressionTests(unittest.TestCase):
    """Comprehensive regression tests closing all GPT-6.3-Astra review findings for geo-seo-mcp."""

    def test_b01_b02_b03_watch_window_complete_missing_metrics_and_date_aliases(self):
        base = {
            "baseline_clicks_7d": 100,
            "current_clicks_7d": 0,
            "baseline_impr_7d": 1000,
            "current_impr_7d": 0,
        }
        # B01: explicit window_complete=False ALWAYS produces waiting_for_data even with old published_at
        res_b01 = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "items": [
                    {
                        "url": "https://x.test",
                        "published_at": "2026-06-01",
                        "window_complete": False,
                        **base,
                        "baseline_ai_clicks_7d": 20,
                        "current_ai_clicks_7d": 0,
                        "baseline_ai_impr_7d": 200,
                        "current_ai_impr_7d": 0,
                    }
                ],
            },
        )["items"][0]
        self.assertEqual(res_b01["status"], "waiting_for_data")
        self.assertFalse(res_b01["window_complete"])
        self.assertEqual(res_b01["traffic"]["status"], "waiting_for_data")
        self.assertEqual(res_b01["ai_traffic"]["status"], "waiting_for_data")

        # B02: missing current_impr_7d on complete window -> data_error (NEVER rollback_alert!)
        res_b02_a = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "items": [{"url": "https://x.test", **{**base, "current_impr_7d": None}}],
            },
        )["items"][0]
        self.assertEqual(res_b02_a["status"], "data_error")
        self.assertFalse(res_b02_a["traffic"]["rollback_recommended"])

        # B02: current-only without baseline -> data_error (NEVER ok!)
        res_b02_b = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "items": [{"url": "https://x.test", "current_clicks_7d": 12, "current_impr_7d": 100}],
            },
        )["items"][0]
        self.assertEqual(res_b02_b["status"], "data_error")

        # B02: missing metric on incomplete window -> waiting_for_data
        res_b02_c = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "items": [
                    {
                        "url": "https://x.test",
                        "window_complete": False,
                        **{**base, "current_impr_7d": None},
                    }
                ],
            },
        )["items"][0]
        self.assertEqual(res_b02_c["status"], "waiting_for_data")

        # B03: shipped_at, published_at, published_date aliases all work; conflicting values rejected
        for alias in ("shipped_at", "published_at", "published_date"):
            res_alias = call(
                "aeo_evaluate_publish_watch",
                {
                    "as_of": "2026-06-15",
                    "items": [{"url": "https://x.test", alias: "2026-06-14", **base}],
                },
            )["items"][0]
            self.assertEqual(res_alias["status"], "waiting_for_data", alias)
        with self.assertRaises(ValueError):
            call(
                "aeo_evaluate_publish_watch",
                {
                    "as_of": "2026-06-15",
                    "items": [
                        {
                            "url": "https://x.test",
                            "shipped_at": "2026-06-01",
                            "published_at": "2026-06-05",
                            **base,
                        }
                    ],
                },
            )

    def test_m19_m20_m21_watch_unrounded_threshold_suppression_aliases_and_html(self):
        # M19: 10000 -> 7501 is -24.99% (stays ok), 10000 -> 7500 is -25.00% (alerts)
        res_ok = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "drop_threshold_pct": 25.0,
                "items": [
                    {
                        "url": "https://x.test",
                        "baseline_clicks_7d": 10000,
                        "current_clicks_7d": 7501,
                        "baseline_impr_7d": 1000,
                        "current_impr_7d": 1000,
                    }
                ],
            },
        )["items"][0]
        self.assertEqual(res_ok["status"], "ok")

        res_alert = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "drop_threshold_pct": 25.0,
                "items": [
                    {
                        "url": "https://x.test",
                        "baseline_clicks_7d": 10000,
                        "current_clicks_7d": 7500,
                        "baseline_impr_7d": 1000,
                        "current_impr_7d": 1000,
                    }
                ],
            },
        )["items"][0]
        self.assertEqual(res_alert["status"], "alert")

        # M20: baseline suppression (1 click / 10 impr -> 0/0 suppressed by default 10/100)
        res_suppressed = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "items": [
                    {
                        "url": "https://x.test",
                        "baseline_clicks_7d": 1,
                        "current_clicks_7d": 0,
                        "baseline_impr_7d": 10,
                        "current_impr_7d": 0,
                        "gsc_error": False,
                        "ai_gsc_error": False,
                    }
                ],
            },
        )["items"][0]
        self.assertEqual(res_suppressed["status"], "ok")
        self.assertIsNone(res_suppressed["ai_traffic"])

        # M20: explicit min_baseline=0 enables rollback on small baseline; *_ai_impressions_7d detected
        res_unsuppressed = call(
            "aeo_evaluate_publish_watch",
            {
                "as_of": "2026-06-15",
                "min_baseline_clicks": 0,
                "min_baseline_impressions": 0,
                "items": [
                    {
                        "url": "https://x.test",
                        "baseline_clicks_7d": 1,
                        "current_clicks_7d": 0,
                        "baseline_impressions_7d": 10,
                        "current_impressions_7d": 0,
                        "baseline_ai_clicks_7d": 2,
                        "current_ai_clicks_7d": 1,
                        "baseline_ai_impressions_7d": 20,
                        "current_ai_impressions_7d": 20,
                    }
                ],
            },
        )["items"][0]
        self.assertEqual(res_unsuppressed["status"], "rollback_alert")
        self.assertEqual(res_unsuppressed["ai_traffic"]["status"], "alert")

        # M21: JSON-LD scalar 42 rejected; expected_title case-insensitive exact + expected_title_substring
        html = (
            "<html><head><title>Oklahoma Public Records Guide</title>"
            '<meta name="description" content="Guide">'
            '<link rel="canonical" href="https://x.test/guide">'
            '<script type="application/ld+json">42</script></head></html>'
        )
        res_html = call(
            "aeo_evaluate_publish_watch",
            {
                "items": [
                    {
                        "url": "https://x.test/guide",
                        "html": html,
                        "expected_title": "oklahoma public records guide",
                        "expected_title_substring": "public records",
                    }
                ]
            },
        )["items"][0]
        self.assertEqual(res_html["html_check"]["jsonld_valid_count"], 0)
        issue_codes = [i["code"] for i in res_html["html_check"]["issues"]]
        self.assertEqual(issue_codes, ["invalid_jsonld"])

        res_sub_fail = call(
            "aeo_evaluate_publish_watch",
            {
                "items": [
                    {
                        "url": "https://x.test/guide",
                        "html": (
                            "<html><head><title>Oklahoma Guide</title>"
                            '<meta name="description" content="Guide">'
                            '<link rel="canonical" href="https://x.test/guide"></head></html>'
                        ),
                        "expected_title_substring": "Nonexistent Phrase",
                    }
                ]
            },
        )["items"][0]
        self.assertIn("title_mismatch", [i["code"] for i in res_sub_fail["html_check"]["issues"]])

    def test_b04_b05_b06_b08_m02_m03_m04_m05_m06_scoreboard_invariants(self):
        def cnt(n):
            return {"clicks": n, "impressions": n * 10}

        def wk(day, n):
            return {
                "week_start": f"2026-06-{day:02d}",
                "queries": [{"query": "q", **cnt(n)}],
                "ai_totals": cnt(n),
            }

        # B04: week without GSC measurements is not_provided with None counts, NOT -100% decline
        res_b04 = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [wk(1, 10), {"week_start": "2026-06-08"}],
                "brand_regex": "acme",
            },
        )
        self.assertIsNone(res_b04["non_brand_curve"]["delta_clicks_pct"])
        self.assertEqual(res_b04["weeks"][1]["status"], "not_provided")
        self.assertIsNone(res_b04["weeks"][1]["non_brand_clicks"])

        # B04: genuinely empty queries=[] preserved as 0
        res_empty_q = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [wk(1, 10), {"week_start": "2026-06-08", "queries": []}],
                "brand_regex": "acme",
            },
        )
        self.assertEqual(res_empty_q["weeks"][1]["non_brand_clicks"], 0)
        self.assertEqual(res_empty_q["non_brand_curve"]["delta_clicks_pct"], -100.0)

        # B05: envelope errors, empty totals {}, ai_error=False without AI metrics, site_totals error
        for bad_week in (
            {**wk(1, 10), "ai_totals": {"ok": False}},
            {**wk(1, 10), "ai_totals": {}},
            {**wk(1, 10), "ai_totals": None, "ai_response": {"ok": False, "rows": []}},
            {**wk(1, 10), "site_totals": {"error": "quota"}},
        ):
            r = call("aeo_compute_seo_scoreboard", {"weeks": [bad_week], "brand_regex": "acme"})
            self.assertFalse(r["ok"], bad_week)
            self.assertEqual(r["weeks"][0]["ai_search"]["status"], "data_error", bad_week)
            self.assertIsNone(r["weeks"][0]["ai_search"]["ai_totals"], bad_week)

        r_false_err = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [{"week_start": "2026-06-01", "queries": [], "ai_error": False}],
                "brand_regex": "acme",
            },
        )
        self.assertEqual(r_false_err["weeks"][0]["ai_search"]["status"], "not_provided")
        self.assertEqual(r_false_err["ai_trend"]["eligible_weeks"], 0)

        # B06: ai_impressions > site_impressions and ai_clicks > site_clicks -> data_error; dimensioned totals rejected
        r_over_impr = call(
            "aeo_compute_seo_scoreboard",
            {"weeks": [{**wk(1, 10), "site_totals": cnt(5)}], "brand_regex": "acme"},
        )
        self.assertFalse(r_over_impr["ok"])
        self.assertEqual(r_over_impr["weeks"][0]["ai_search"]["status"], "data_error")
        self.assertIsNone(r_over_impr["weeks"][0]["ai_search"]["ai_share_of_site_impressions_pct"])

        r_over_clicks = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [{**wk(1, 10), "site_totals": {"clicks": 5, "impressions": 500}}],
                "brand_regex": "acme",
            },
        )
        self.assertFalse(r_over_clicks["ok"])
        self.assertEqual(r_over_clicks["weeks"][0]["ai_search"]["status"], "data_error")

        for dim_totals in (
            {"rows": [cnt(1), cnt(2)]},
            {"rows": [{"keys": ["foo"], **cnt(1)}]},
            {"page": "/p", **cnt(1)},
            {"rows": [None]},
        ):
            r_dim = call(
                "aeo_compute_seo_scoreboard",
                {"weeks": [{**wk(1, 10), "ai_totals": dim_totals}], "brand_regex": "acme"},
            )
            self.assertFalse(r_dim["ok"], dim_totals)
            self.assertEqual(r_dim["weeks"][0]["ai_search"]["status"], "data_error", dim_totals)

        # B08: presence-based case-insensitive position leak (Position: 5, position: None)
        for leak_totals in ({**cnt(3), "Position": 5}, {**cnt(3), "position": None}):
            r_leak = call(
                "aeo_compute_seo_scoreboard",
                {"weeks": [{**wk(1, 10), "ai_totals": leak_totals}], "brand_regex": "acme"},
            )
            self.assertFalse(r_leak["ok"], leak_totals)
            self.assertEqual(r_leak["weeks"][0]["ai_search"]["error_code"], "position_leak")

        # M03: start_date/end_date aliases + chronological sorting + contradiction rejection
        r_m03 = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [
                    {"start_date": "2026-06-08", "end_date": "2026-06-14", "queries": [{"query": "q", **cnt(20)}]},
                    {"start_date": "2026-06-01", "end_date": "2026-06-07", "queries": [{"query": "q", **cnt(10)}]},
                ],
                "brand_regex": "acme",
            },
        )
        self.assertEqual(r_m03["weeks"][0]["week_start"], "2026-06-01")
        self.assertEqual(r_m03["non_brand_curve"]["slope_clicks_per_week"], 10.0)
        with self.assertRaises(ValueError):
            call(
                "aeo_compute_seo_scoreboard",
                {
                    "weeks": [{"week_start": "2026-06-01", "start_date": "2026-06-02", "queries": []}],
                    "brand_regex": "acme",
                },
            )

        # M04: partial/short weeks excluded from slopes; stale=True when latest week has no AI
        r_m04_short = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [
                    wk(1, 10),
                    {**wk(8, 1), "week_end": "2026-06-08", "partial_window": True},
                ],
                "brand_regex": "acme",
            },
        )
        self.assertEqual(r_m04_short["ai_trend"]["eligible_weeks"], 1)
        self.assertIsNone(r_m04_short["ai_trend"]["slope_clicks_per_week"])
        self.assertIsNone(r_m04_short["non_brand_curve"]["slope_clicks_per_week"])

        r_m04_stale = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [wk(1, 10), wk(8, 20), {**wk(15, 30), "ai_totals": None}],
                "brand_regex": "acme",
            },
        )
        self.assertTrue(r_m04_stale["ai_trend"]["stale"])

        # M05: elapsed-weeks x-axis across failed middle week -> +10.0/week, NOT +20.0; WoW cleared
        r_m05 = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [
                    wk(1, 10),
                    {"week_start": "2026-06-08", "queries": {"ok": False, "error": "timeout"}},
                    wk(15, 30),
                ],
                "brand_regex": "acme",
            },
        )
        self.assertEqual(r_m05["non_brand_curve"]["slope_clicks_per_week"], 10.0)
        self.assertIsNone(r_m05["weeks"][2]["non_brand_clicks_wow_delta"])

        # M06: simultaneous ai_response + ai_queries -> data_error (no double-counting); mixed basis no slope
        r_m06_dup = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [
                    {
                        "week_start": "2026-06-01",
                        "queries": [],
                        "ai_response": {"rows": [cnt(3)]},
                        "ai_queries": [cnt(3)],
                    }
                ],
                "brand_regex": "acme",
            },
        )
        self.assertFalse(r_m06_dup["ok"])
        self.assertEqual(r_m06_dup["weeks"][0]["ai_search"]["status"], "data_error")

        r_m06_mix = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [
                    wk(1, 10),
                    {"week_start": "2026-06-08", "queries": [], "ai_queries": [cnt(20)]},
                ],
                "brand_regex": "acme",
            },
        )
        self.assertEqual(r_m06_mix["ai_trend"]["metric_source"], "mixed")
        self.assertIsNone(r_m06_mix["ai_trend"]["slope_clicks_per_week"])

    def test_m09_m10_m17_unified_four_tracks_order_independence_and_position_bounds(self):
        def cnt(n):
            return {"clicks": n, "impressions": n * 10}

        wk1 = {"week_start": "2026-06-01", "queries": [{"query": "q", **cnt(5)}]}
        # M09: duplicate page order independence ([1, 13] vs [13, 1] -> weighted avg 7.0 -> Track 4)
        p_fwd = [{"url": "https://a.test/p", "position": n, **cnt(3)} for n in (1, 13)]
        p_rev = list(reversed(p_fwd))
        ai_p = [{"url": "https://a.test/p", **cnt(1)}]
        r_fwd = call(
            "aeo_compute_seo_scoreboard",
            {"weeks": [wk1], "brand_regex": "acme", "pages": p_fwd, "ai_pages": ai_p},
        )
        r_rev = call(
            "aeo_compute_seo_scoreboard",
            {"weeks": [wk1], "brand_regex": "acme", "pages": p_rev, "ai_pages": ai_p},
        )
        self.assertEqual(r_fwd["tracks"]["track_4"]["page_count"], 1)
        self.assertEqual(r_rev["tracks"]["track_4"]["page_count"], 1)
        self.assertEqual(r_fwd["tracks_ai"]["track_4"]["page_count"], 1)
        self.assertEqual(r_rev["tracks_ai"]["track_4"]["page_count"], 1)
        self.assertEqual(r_fwd["tracks_ai"]["track_4"]["top_pages"][0]["overall_position"], 7.0)

        # M10: default T1 regex active, T2 exact path match (no descendant), pos 18 -> Track 3 not Track 4
        r_m10 = call(
            "aeo_compute_seo_scoreboard",
            {
                "weeks": [wk1],
                "brand_regex": "acme",
                "t2_paths": ["/pricing"],
                "pages": [
                    {"url": "https://a.test/alternatives/rival", "position": 6.0, **cnt(4)},
                    {"url": "https://a.test/pricing", "position": 8.0, **cnt(4)},
                    {"url": "https://a.test/pricing/faq", "position": 10.0, **cnt(4)},
                    {"url": "https://a.test/blog/far", "position": 18.0, **cnt(4)},
                    {"url": "https://a.test/", "position": 7.0, **cnt(4)},
                ],
            },
        )
        self.assertEqual(r_m10["tracks"]["track_1"]["page_count"], 1)
        self.assertEqual(r_m10["tracks"]["track_2"]["page_count"], 1)
        # /pricing/faq is NOT exact T2, pos 10 in 4..15 -> Track 4!
        self.assertEqual(r_m10["tracks"]["track_4"]["page_count"], 1)
        self.assertEqual(r_m10["tracks"]["track_4"]["top_pages"][0]["path"], "/pricing/faq")
        # /blog/far (pos 18) and / (homepage) -> Track 3!
        self.assertEqual(r_m10["tracks"]["track_3"]["page_count"], 2)

        # M17: position 1e308 rejected cleanly (no inf avg_position)
        with self.assertRaises(ValueError):
            call(
                "aeo_compute_seo_scoreboard",
                {
                    "weeks": [wk1],
                    "brand_regex": "acme",
                    "pages": [{"url": "https://a.test/p", "position": 1e308, **cnt(2)}],
                },
            )

    def test_m02_jsonrpc_session_never_returns_32603(self):
        session = _ready_session()
        cases = [
            (
                101,
                "aeo_compute_seo_scoreboard",
                {
                    "weeks": [
                        {
                            "week_start": "2026-06-01",
                            "queries": [{"query": "q", "clicks": 1, "impressions": 10}],
                            "ai_totals": {"rows": [None]},
                        }
                    ],
                    "brand_regex": "acme",
                },
                False,
            ),
            (
                102,
                "aeo_compute_seo_scoreboard",
                {"weeks": [{"week_start": "9999-12-31"}], "brand_regex": "acme"},
                True,
            ),
            (
                103,
                "aeo_evaluate_publish_watch",
                {"items": [{"url": "https://x.test", "published_at": "9999-12-31"}], "as_of": "2026-06-15"},
                True,
            ),
            (
                104,
                "aeo_classify_gsc_delta",
                {
                    "scope": "generativeAi",
                    "csv_text": (
                        "url,clicks_before,clicks_after,impressions_before,impressions_after\n"
                        "/p,0,1e400,100,90\n"
                    ),
                },
                True,
            ),
        ]
        for req_id, tool_name, args, expect_is_error in cases:
            resp = session.handle(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                }
            )
            self.assertNotIn("error", resp, f"JSON-RPC -32603 on {req_id}: {resp}")
            if expect_is_error:
                self.assertTrue(resp["result"]["isError"], resp)
            else:
                payload = json.loads(resp["result"]["content"][0]["text"])
                self.assertFalse(payload["ok"])

    def test_b06_b07_b08_m14_m15_m16_gsc_delta_invariants(self):
        row = {
            "url": "/p",
            "clicks_before": 10,
            "clicks_after": 5,
            "impressions_before": 100,
            "impressions_after": 90,
        }
        # B06: ai > site impressions or clicks raises ValueError (never returns 120.0%)
        with self.assertRaises(ValueError):
            call(
                "aeo_classify_gsc_delta",
                {
                    "scope": "generativeAi",
                    "rows": [row],
                    "ai_totals_before": {"impressions": 120},
                    "site_totals_before": {"impressions": 100},
                },
            )
        with self.assertRaises(ValueError):
            classify_gsc_delta(
                rows=[row],
                scope="generativeAi",
                ai_totals_after={"clicks": 50, "impressions": 100},
                site_totals_after={"clicks": 40, "impressions": 100},
            )
        # B06: dimensioned totals rejected directly
        for bad_tot in (
            {"keys": ["foo"], "impressions": 10},
            {"page": "/p", "impressions": 10},
            {"rows": [{"impressions": 10}, {"impressions": 20}]},
        ):
            with self.assertRaises(ValueError):
                classify_gsc_delta(rows=[row], scope="generativeAi", ai_totals_before=bad_tot)

        # B07: normalized position_before/position_after CSV columns rejected
        csv_norm_pos = (
            "url,clicks_before,clicks_after,impressions_before,impressions_after,"
            "position_before,position_after\n/p,10,5,100,90,2,6\n"
        )
        with self.assertRaises(ValueError) as ctx_b07:
            classify_gsc_delta(csv_text=csv_norm_pos, scope="generativeAi")
        self.assertIn("position_leak", str(ctx_b07.exception))

        # B08: presence-based position_before=None and Position=5 rejected
        with self.assertRaises(ValueError) as ctx_b08:
            call(
                "aeo_classify_gsc_delta",
                {"scope": "generativeAi", "rows": [{**row, "position_before": None}]},
            )
        self.assertIn("position_leak", str(ctx_b08.exception))
        with self.assertRaises(ValueError) as ctx_b08b:
            classify_gsc_delta(
                rows=[row], scope="generativeAi", ai_totals_before={"impressions": 10, "Position": None}
            )
        self.assertIn("position_leak", str(ctx_b08b.exception))

        # M14: generativeAi recommendations NEVER invent "Rankings held steady"
        r_m14 = call("aeo_classify_gsc_delta", {"scope": "generativeAi", "rows": [row]})
        for act in r_m14["recommended_actions"]:
            self.assertNotIn("Rankings held steady", act["action"])
            self.assertNotIn("Positions held steady", act["action"])

        # M15: pre-availability window (including baseline_end-only) warns and suppresses ordinary recs
        r_m15_end = call(
            "aeo_classify_gsc_delta",
            {"scope": "generativeAi", "rows": [row], "baseline_end": "2026-04-07"},
        )
        self.assertTrue(
            any(w["code"] == "ai_window_before_data_availability" for w in r_m15_end["warnings"])
        )
        self.assertEqual(r_m15_end["recommended_actions"][0]["bucket"], "AI_DATA_AVAILABILITY")
        self.assertEqual(len(r_m15_end["recommended_actions"]), 1)

        r_m15_straddle = call(
            "aeo_classify_gsc_delta",
            {
                "scope": "generativeAi",
                "rows": [row],
                "baseline_start": "2026-05-10",
                "baseline_end": "2026-05-24",
            },
        )
        self.assertTrue(any(w["code"] == "ai_data_before_start" for w in r_m15_straddle["warnings"]))

        # M16: CSV 1e307 / 1e400 and direct 10**400 rejected with ValueError (never inf CTR or OverflowError)
        for bad_num in ("1e307", "1e400"):
            csv_huge = (
                "url,clicks_before,clicks_after,impressions_before,impressions_after\n"
                f"/p,0,{bad_num},100,90\n"
            )
            with self.assertRaises(ValueError):
                classify_gsc_delta(csv_text=csv_huge, scope="generativeAi")
        with self.assertRaises(ValueError):
            classify_gsc_delta(
                rows=[{**row, "clicks_before": 10**400}],
                scope="generativeAi",
            )

    def test_m23_m24_n03_prioritize_parity_gap_reason_and_top_n(self):
        # M23: canonical_mismatch beats aaa (CORRECT, 81.0) matching Kit
        r_m23 = call(
            "aeo_prioritize_findings",
            {
                "site_findings": [
                    {"code": "canonical_mismatch", "severity": "medium", "url": "x"},
                    {"code": "aaa", "severity": "medium", "url": "x"},
                ],
                "top_n": 1,
            },
        )
        top0 = r_m23["top_actions"][0]
        self.assertEqual(top0["code"], "canonical_mismatch")
        self.assertEqual(top0["bucket"], "CORRECT")
        self.assertEqual(top0["priority_score"], 81.0)

        # M23: duplicate orphan across site_findings + orphan_urls deduplicates on (code, target) -> OWN=1
        r_dup = call(
            "aeo_prioritize_findings",
            {
                "site_findings": [
                    {"code": "orphan_sitemap_page", "severity": "medium", "url": "https://a.test/o"}
                ],
                "orphan_urls": ["https://a.test/o"],
                "top_n": 5,
            },
        )
        self.assertEqual(r_dup["by_bucket"]["OWN"], 1)
        self.assertEqual(r_dup["total_candidates"], 1)

        # M24: gap_reason="untracked_in_ai_audit" emits tracking guidance instead of "0% AI citations"
        r_m24 = call(
            "aeo_prioritize_findings",
            {
                "gsc_blindspots": [
                    {
                        "query": "oklahoma open records",
                        "impressions": 500,
                        "clicks": 20,
                        "gap_reason": "untracked_in_ai_audit",
                    }
                ],
                "top_n": 3,
            },
        )
        act = r_m24["top_actions"][0]
        self.assertNotIn("0% AI citations", act["why_it_matters"])
        self.assertIn("untracked", act["why_it_matters"].lower())
        self.assertIn("Track", act["recommended_action"])

        # N03: top_n must be int in [1, 50], never bool
        from parapro_aeo_mcp.audits import prioritize_findings

        for bad_n in (True, False, 0, 51, -1):
            with self.assertRaises(ValueError):
                prioritize_findings(orphan_urls=["/a"], top_n=bad_n)


if __name__ == "__main__":
    unittest.main()
