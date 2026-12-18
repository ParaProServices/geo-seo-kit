"""Unit tests for P1 (scope=generativeAi + position-leak guard) and P3 (4-track scoreboard + unblended CI gate)."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from parapro_aeo import ci_gate, cli, gsc_delta, prioritize
from parapro_aeo.gsc_scoreboard import (
    AI_DATA_START,
    AI_SCOPE_NOTE,
    _render_md as scoreboard_render_md,
    add_subparser,
    classify_ai_pages,
    classify_pages,
    cmd_scoreboard,
    compute_linear_curve,
    compute_seo_scoreboard,
    summarize_queries,
)


def _sample_query_rows(clicks_mult: int = 1) -> dict:
    return {
        "responseAggregationType": "byProperty",
        "rows": [
            {
                "keys": ["acme legal"],
                "clicks": 500 * clicks_mult,
                "impressions": 2000 * clicks_mult,
                "ctr": 0.25,
                "position": 1.1,
            },
            {
                "keys": ["acme pricing"],
                "clicks": 100 * clicks_mult,
                "impressions": 400 * clicks_mult,
                "ctr": 0.25,
                "position": 1.4,
            },
            {
                "keys": ["case law citation checker"],
                "clicks": 20 * clicks_mult,
                "impressions": 400 * clicks_mult,
                "ctr": 0.05,
                "position": 5.2,
            },
            {
                "keys": ["brief verification software"],
                "clicks": 10 * clicks_mult,
                "impressions": 200 * clicks_mult,
                "ctr": 0.05,
                "position": 8.0,
            },
            {
                "keys": ["zero click legal query"],
                "clicks": 0,
                "impressions": 150 * clicks_mult,
                "ctr": 0.0,
                "position": 12.0,
            },
        ],
    }


class GscScoreboardRegexAndNumericTests(unittest.TestCase):
    def test_brand_regex_filtering_and_top_queries(self):
        res = summarize_queries(_sample_query_rows(1), brand_regex=r"\bacme\b")
        self.assertTrue(res["ok"])
        self.assertEqual(res["brand_queries"], 2)
        self.assertEqual(res["brand_clicks"], 600)
        self.assertEqual(res["non_brand_queries"], 3)
        self.assertEqual(res["non_brand_clicks"], 30)
        self.assertEqual(res["non_brand_impressions"], 750)
        self.assertEqual(res["non_brand_ctr_pct"], 4.0)
        self.assertEqual(res["non_brand_queries_with_clicks"], 2)
        self.assertEqual(len(res["top_queries"]), 3)
        self.assertEqual(res["top_queries"][0]["query"], "case law citation checker")

    def test_top_queries_capped_at_10(self):
        rows = [
            {"query": f"nonbrand query {i}", "clicks": 20 - i, "impressions": 100, "position": 5.0}
            for i in range(15)
        ]
        res = summarize_queries(rows, brand_regex=r"\bacme\b")
        self.assertEqual(len(res["top_queries"]), 10)
        self.assertEqual(res["non_brand_queries_with_clicks"], 15)

    def test_redos_patterns_rejected_for_brand_and_t1_regex(self):
        unsafe_patterns = [
            r"(a+)+b",
            r"a*a*a*b",
            r"a{,50}a{,50}b",
            r"(?x)acme",
            r"(?=acme)acme",
            r"(acme)\1",
            "a" * 201,
        ]
        for pat in unsafe_patterns:
            with self.subTest(pattern=pat):
                with self.assertRaises(ValueError):
                    summarize_queries([], brand_regex=pat)
                with self.assertRaises(ValueError):
                    classify_pages([], t1_regex=pat)
                with self.assertRaises(ValueError):
                    compute_seo_scoreboard(
                        [{"week": "2026-06-01", "queries": []}],
                        brand_regex=r"\bacme\b",
                        t1_regex=pat,
                    )

    def test_raw_empty_gsc_vs_malformed_vs_error_envelope(self):
        # Genuine zero rows: absent `rows` with `responseAggregationType`
        empty = summarize_queries({"responseAggregationType": "byProperty"}, brand_regex=r"\bacme\b")
        self.assertTrue(empty["ok"])
        self.assertEqual(empty["non_brand_clicks"], 0)
        self.assertEqual(empty["non_brand_impressions"], 0)

        # Malformed dict missing `rows` AND `responseAggregationType` -> ValueError
        with self.assertRaises(ValueError):
            summarize_queries({"foo": "bar"}, brand_regex=r"\bacme\b")
        with self.assertRaises(ValueError):
            summarize_queries({}, brand_regex=r"\bacme\b")

        # Error envelope -> data_error, never coerced to 0
        err = summarize_queries(
            {"ok": False, "error": "GSC 429 quota exceeded"},
            brand_regex=r"\bacme\b",
        )
        self.assertFalse(err["ok"])
        self.assertEqual(err["status"], "data_error")
        self.assertIsNone(err["non_brand_clicks"])
        self.assertIn("429", err["error"])

    def test_rejects_negative_nan_inf_bool_overflow_counts(self):
        bad_values = [-1, float("nan"), float("inf"), float("-inf"), True, False, 10**18, 1e300, 1.5, None]
        for val in bad_values:
            with self.subTest(bad_val=val):
                with self.assertRaises(ValueError):
                    summarize_queries(
                        [{"query": "legal search", "clicks": val, "impressions": 10}],
                        brand_regex=r"\bacme\b",
                    )
                with self.assertRaises(ValueError):
                    summarize_queries(
                        [{"query": "legal search", "clicks": 1, "impressions": val}],
                        brand_regex=r"\bacme\b",
                    )


class GscScoreboardCurveAndAiScopeTests(unittest.TestCase):
    def test_multi_week_linear_curve_and_ai_share_from_dimensionless_totals(self):
        weeks = [
            {
                "week": "2026-06-01",
                "start_date": "2026-06-01",
                "end_date": "2026-06-07",
                "queries": _sample_query_rows(1),
                "site_totals": {"rows": [{"clicks": 1000, "impressions": 10000}], "responseAggregationType": "byProperty"},
                "ai_totals": {"rows": [{"clicks": 40, "impressions": 500}], "responseAggregationType": "byProperty"},
            },
            {
                "week": "2026-06-08",
                "start_date": "2026-06-08",
                "end_date": "2026-06-14",
                "queries": _sample_query_rows(2),
                "site_totals": {"clicks": 1500, "impressions": 20000},
                "ai_totals": {"clicks": 100, "impressions": 2000},
            },
            {
                "week": "2026-06-15",
                "start_date": "2026-06-15",
                "end_date": "2026-06-21",
                "queries": _sample_query_rows(3),
                "site_totals": {"clicks": 2000, "impressions": 25000},
                "ai_totals": {"clicks": 150, "impressions": 3000},
            },
        ]
        curve = compute_linear_curve(weeks, brand_regex=r"\bacme\b")
        self.assertTrue(curve["ok"])
        self.assertEqual(curve["clicks_multiplier"], 3.0)
        self.assertEqual(curve["impressions_multiplier"], 3.0)
        self.assertEqual(curve["weeks"][0]["clicks_multiplier_vs_baseline"], 1.0)
        self.assertEqual(curve["weeks"][1]["clicks_multiplier_vs_baseline"], 2.0)
        self.assertEqual(curve["weeks"][1]["clicks_wow_delta"], 30)
        self.assertEqual(curve["weeks"][1]["clicks_wow_pct"], 100.0)
        self.assertEqual(curve["ai_errors"], [])

        ai0 = curve["weeks"][0]["ai_search"]
        self.assertEqual(ai0["status"], "ok")
        self.assertEqual(ai0["totals_basis"], "ai_totals")
        self.assertEqual(ai0["ai_share_of_site_impressions_pct"], 5.0)
        self.assertEqual(ai0["share_status"], "ok")
        self.assertTrue(ai0["includes_brand_searches"])
        self.assertEqual(ai0["note"], AI_SCOPE_NOTE)

        trend = curve["ai_search_trend"]
        self.assertEqual(trend["status"], "ok")
        self.assertFalse(trend["stale"])
        self.assertEqual(trend["start_week"], "2026-06-01")
        self.assertEqual(trend["end_week"], "2026-06-15")
        self.assertEqual(trend["clicks_delta"], 110)
        self.assertEqual(trend["ai_share_start_pct"], 5.0)
        self.assertEqual(trend["ai_share_end_pct"], 12.0)
        self.assertEqual(trend["ai_share_delta_pp"], 7.0)
        self.assertTrue(trend["includes_brand_searches"])

    def test_position_leak_rejected_as_data_error_without_failing_non_brand_curve(self):
        weeks = [
            {
                "week": "2026-06-01",
                "start_date": "2026-06-01",
                "end_date": "2026-06-07",
                "queries": _sample_query_rows(1),
                "ai_totals": {"clicks": 40, "impressions": 500, "position": 3.4},
            },
            {
                "week": "2026-06-08",
                "start_date": "2026-06-08",
                "end_date": "2026-06-14",
                "queries": _sample_query_rows(2),
                "ai_pages": [
                    {"page": "https://example.invalid/vs/other", "clicks": 12, "impressions": 200, "position": 4.1}
                ],
            },
            {
                "week": "2026-06-15",
                "start_date": "2026-06-15",
                "end_date": "2026-06-21",
                "queries": _sample_query_rows(3),
                "ai": {"rows": [{"keys": ["https://example.invalid/a"], "clicks": 5, "impressions": 80, "position": 2.0}]},
            },
        ]
        curve = compute_linear_curve(weeks, brand_regex=r"\bacme\b")
        # Non-brand curve remains completely valid!
        self.assertTrue(curve["ok"])
        self.assertEqual(curve["clicks_multiplier"], 3.0)
        # All three AI blocks flagged as data_error due to position leak
        self.assertEqual(len(curve["ai_errors"]), 3)
        for w in curve["weeks"]:
            ai = w["ai_search"]
            self.assertEqual(ai["status"], "data_error")
            self.assertIsNone(ai["clicks"])
            self.assertIn("position", ai["error"].lower())
            self.assertIn("generativeai", ai["error"].lower())
            self.assertTrue(ai["includes_brand_searches"])
        # Latest week failed -> trend is stale
        self.assertTrue(curve["ai_search_trend"]["stale"])

    def test_page_rows_fallback_needs_ai_totals_and_ai_gt_site_is_data_error(self):
        weeks = [
            {
                "week": "2026-06-01",
                "start_date": "2026-06-01",
                "end_date": "2026-06-07",
                "queries": _sample_query_rows(1),
                "site_totals": {"clicks": 500, "impressions": 10000},
                "ai_pages": [
                    {"page": "https://example.invalid/guide", "clicks": 15, "impressions": 300},
                    {"page": "https://example.invalid/vs/beta", "clicks": 10, "impressions": 200},
                ],
            },
            {
                "week": "2026-06-08",
                "start_date": "2026-06-08",
                "end_date": "2026-06-14",
                "queries": _sample_query_rows(2),
                "site_totals": {"clicks": 500, "impressions": 1000},
                "ai_totals": {"clicks": 200, "impressions": 1500},
            },
        ]
        curve = compute_linear_curve(weeks, brand_regex=r"\bacme\b")
        self.assertTrue(curve["ok"])
        w0_ai = curve["weeks"][0]["ai_search"]
        self.assertEqual(w0_ai["status"], "ok")
        self.assertEqual(w0_ai["totals_basis"], "page_rows")
        self.assertEqual(w0_ai["clicks"], 25)
        self.assertEqual(w0_ai["impressions"], 500)
        self.assertIsNone(w0_ai["ai_share_of_site_impressions_pct"])
        self.assertEqual(w0_ai["share_status"], "needs ai_totals")
        self.assertTrue(w0_ai["includes_brand_searches"])

        w1_ai = curve["weeks"][1]["ai_search"]
        self.assertEqual(w1_ai["status"], "data_error")
        self.assertIn("exceed", w1_ai["error"].lower())
        self.assertEqual(len(curve["ai_errors"]), 1)
        self.assertTrue(curve["ai_search_trend"]["stale"])

    def test_pre_ai_start_not_available_partial_window_excluded_and_stale_trend(self):
        self.assertEqual(AI_DATA_START, "2026-05-18")
        weeks = [
            {
                "week": "2026-05-04..2026-05-10",
                "start_date": "2026-05-04",
                "end_date": "2026-05-10",
                "queries": _sample_query_rows(1),
            },
            {
                "week": "2026-05-14..2026-05-20",
                "start_date": "2026-05-14",
                "end_date": "2026-05-20",
                "queries": _sample_query_rows(2),
                "ai_totals": {"clicks": 5, "impressions": 100},
                "site_totals": {"clicks": 500, "impressions": 5000},
            },
            {
                "week": "2026-05-21..2026-05-27",
                "start_date": "2026-05-21",
                "end_date": "2026-05-27",
                "queries": _sample_query_rows(3),
                "ai_totals": {"clicks": 40, "impressions": 1000},
                "site_totals": {"clicks": 600, "impressions": 10000},
            },
            {
                "week": "2026-05-28..2026-06-03",
                "start_date": "2026-05-28",
                "end_date": "2026-06-03",
                "queries": _sample_query_rows(4),
                "ai_totals": {"clicks": 60, "impressions": 1500},
                "site_totals": {"clicks": 700, "impressions": 10000},
            },
            {
                "week": "2026-06-04..2026-06-10",
                "start_date": "2026-06-04",
                "end_date": "2026-06-10",
                "queries": _sample_query_rows(5),
                "ai_totals": {"ok": False, "error": "GSC API 503 backend timeout"},
            },
        ]
        curve = compute_linear_curve(weeks, brand_regex=r"\bacme\b")
        self.assertTrue(curve["ok"])
        self.assertEqual(curve["weeks"][0]["ai_search"]["status"], "not_available")
        self.assertFalse(curve["weeks"][0]["ai_search"]["partial_window"])

        # Spanning week is marked partial_window=True and NOT used as trend start endpoint
        self.assertEqual(curve["weeks"][1]["ai_search"]["status"], "ok")
        self.assertTrue(curve["weeks"][1]["ai_search"]["partial_window"])

        # Trend uses weeks[2] and weeks[3], excludes partial weeks[1], and marks stale=True due to weeks[4] error
        trend = curve["ai_search_trend"]
        self.assertEqual(trend["status"], "ok")
        self.assertTrue(trend["stale"])
        self.assertEqual(trend["start_week"], "2026-05-21..2026-05-27")
        self.assertEqual(trend["end_week"], "2026-05-28..2026-06-03")
        self.assertEqual(trend["excluded_partial_weeks"], ["2026-05-14..2026-05-20"])
        self.assertEqual(trend["clicks_delta"], 20)
        self.assertEqual(trend["ai_share_delta_pp"], 5.0)
        self.assertEqual(len(curve["ai_errors"]), 1)
        self.assertIn("503", curve["ai_errors"][0]["error"])


class GscScoreboardTracksTests(unittest.TestCase):
    def test_four_track_classification_overall(self):
        pages = [
            {"page": "https://example.invalid/", "clicks": 500, "impressions": 5000, "position": 6.0},
            {"page": "https://example.invalid/vs/competitor-a/", "clicks": 80, "impressions": 1000, "position": 4.5},
            {"page": "https://example.invalid/alternatives/legacy-tool", "clicks": 40, "impressions": 600, "position": 7.0},
            {"page": "https://example.invalid/solutions/appeals", "clicks": 30, "impressions": 400, "position": 5.0},
            {"page": "https://example.invalid/blog/acme-vs-beta", "clicks": 25, "impressions": 500, "position": 9.0},
            {"page": "https://example.invalid/pricing/", "clicks": 120, "impressions": 1200, "position": 5.5},
            {"page": "https://example.invalid/guides/striking-a", "clicks": 15, "impressions": 900, "position": 4.0},
            {"page": "https://example.invalid/guides/striking-b", "clicks": 10, "impressions": 800, "position": 15.0},
            {"page": "https://example.invalid/guides/already-top", "clicks": 200, "impressions": 1000, "position": 2.1},
            {"page": "https://example.invalid/guides/deep-page", "clicks": 1, "impressions": 300, "position": 18.5},
        ]
        tracks = classify_pages(pages, t2_paths=["/pricing", "/features"])
        self.assertTrue(tracks["ok"])
        self.assertEqual(tracks["track_1"]["pages_count"], 4)
        self.assertEqual(tracks["track_2"]["pages_count"], 1)
        self.assertEqual(tracks["track_2"]["pages"][0]["path"], "/pricing")
        # Homepage at pos 6.0 MUST NOT be in Track 4; striking-a (4.0) and striking-b (15.0) MUST be
        t4_paths = {p["path"] for p in tracks["track_4"]["pages"]}
        self.assertEqual(t4_paths, {"/guides/striking-a", "/guides/striking-b"})
        t3_paths = {p["path"] for p in tracks["track_3"]["pages"]}
        self.assertEqual(t3_paths, {"/", "/guides/already-top", "/guides/deep-page"})

    def test_tracks_ai_overall_join_unavailable_partial_ok_and_position_leak(self):
        ai_pages = [
            {"page": "https://example.invalid/vs/competitor-a", "clicks": 10, "impressions": 200},
            {"page": "https://example.invalid/pricing", "clicks": 8, "impressions": 150},
            {"page": "https://example.invalid/guides/striking-a", "clicks": 5, "impressions": 120},
            {"page": "https://example.invalid/guides/unmatched-ai", "clicks": 3, "impressions": 90},
        ]
        # 1. No overall_pages -> Track 4 status="unavailable"
        unavail = classify_ai_pages(ai_pages, t2_paths=["/pricing"])
        self.assertTrue(unavail["ok"])
        self.assertTrue(unavail["includes_brand_searches"])
        self.assertEqual(unavail["track_1"]["pages_count"], 1)
        self.assertEqual(unavail["track_2"]["pages_count"], 1)
        self.assertEqual(unavail["track_4"]["status"], "unavailable")
        self.assertEqual(unavail["track_4"]["unmatched_pages"], 2)

        # 2. Partial overall_pages -> Track 4 status="partial" with unmatched_pages=1
        overall_partial = [
            {"page": "https://example.invalid/guides/striking-a", "clicks": 20, "impressions": 800, "position": 8.5},
        ]
        partial = classify_ai_pages(ai_pages, overall_pages=overall_partial, t2_paths=["/pricing"])
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["track_4"]["status"], "partial")
        self.assertEqual(partial["track_4"]["pages_count"], 1)
        self.assertEqual(partial["track_4"]["pages"][0]["path"], "/guides/striking-a")
        self.assertEqual(partial["track_4"]["pages"][0]["overall_position"], 8.5)
        self.assertEqual(partial["track_4"]["unmatched_pages"], 1)

        # 3. Complete overall_pages -> Track 4 status="ok"
        overall_full = [
            {"page": "https://example.invalid/guides/striking-a", "clicks": 20, "impressions": 800, "position": 8.5},
            {"page": "https://example.invalid/guides/unmatched-ai", "clicks": 40, "impressions": 900, "position": 2.0},
        ]
        full = classify_ai_pages(ai_pages, overall_pages=overall_full, t2_paths=["/pricing"])
        self.assertEqual(full["track_4"]["status"], "ok")
        self.assertEqual(full["track_4"]["unmatched_pages"], 0)
        self.assertEqual(full["track_4"]["pages_count"], 1)

        # 4. Position leak in ai_pages -> data_error
        leaked = classify_ai_pages(
            [{"page": "https://example.invalid/a", "clicks": 5, "impressions": 50, "position": 3.0}]
        )
        self.assertFalse(leaked["ok"])
        self.assertEqual(leaked["status"], "data_error")
        self.assertIn("position", leaked["error"].lower())

    def test_add_subparser_and_cmd_scoreboard_cli(self):
        payload = {
            "brand_regex": r"\bacme\b",
            "t2_paths": ["/pricing"],
            "weeks": [
                {
                    "week": "2026-06-01",
                    "start_date": "2026-06-01",
                    "end_date": "2026-06-07",
                    "queries": _sample_query_rows(1),
                    "ai_totals": {"clicks": 20, "impressions": 400},
                    "site_totals": {"clicks": 800, "impressions": 8000},
                },
                {
                    "week": "2026-06-08",
                    "start_date": "2026-06-08",
                    "end_date": "2026-06-14",
                    "queries": _sample_query_rows(2),
                    "ai_totals": {"clicks": 40, "impressions": 1000},
                    "site_totals": {"clicks": 1000, "impressions": 10000},
                },
            ],
            "pages": [
                {"page": "https://example.invalid/vs/beta", "clicks": 30, "impressions": 500, "position": 4.2},
                {"page": "https://example.invalid/pricing", "clicks": 50, "impressions": 600, "position": 3.0},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            weeks_file = Path(tmp) / "weeks.json"
            weeks_file.write_text(json.dumps(payload), encoding="utf-8")

            root_parser = argparse.ArgumentParser(prog="geo-seo")
            subs = root_parser.add_subparsers(dest="cmd", required=True)
            add_subparser(subs)

            args = root_parser.parse_args(["scoreboard", "--weeks", str(weeks_file), "--json"])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cmd_scoreboard(args)
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["curve"]["clicks_multiplier"], 2.0)
            self.assertEqual(parsed["ai_search_trend"]["ai_share_delta_pp"], 5.0)
            self.assertEqual(parsed["tracks"]["track_1"]["pages_count"], 1)


class GscDeltaGenerativeAiTests(unittest.TestCase):
    def test_generative_ai_delta_buckets_and_share_computation(self):
        rows = [
            {
                "url": "https://example.invalid/gain",
                "clicks_before": 10,
                "clicks_after": 25,
                "impressions_before": 200,
                "impressions_after": 350,
            },
            {
                "url": "https://example.invalid/demand-drop",
                "clicks_before": 40,
                "clicks_after": 20,
                "impressions_before": 1000,
                "impressions_after": 700,
            },
            {
                "url": "https://example.invalid/ctr-drop",
                "clicks_before": 50,
                "clicks_after": 25,
                "impressions_before": 1000,
                "impressions_after": 1050,
            },
            {
                "url": "https://example.invalid/flat",
                "clicks_before": 10,
                "clicks_after": 10,
                "impressions_before": 200,
                "impressions_after": 205,
            },
            {
                "url": "https://example.invalid/mixed",
                "clicks_before": 0,
                "clicks_after": 0,
                "impressions_before": 0,
                "impressions_after": 120,
            },
        ]
        rep = gsc_delta.classify_gsc_delta(
            rows,
            scope="generativeAi",
            ai_totals_before={"clicks": 110, "impressions": 2000},
            site_totals_before={"clicks": 2000, "impressions": 40000},
            ai_totals_after={"clicks": 80, "impressions": 3000},
            site_totals_after={"clicks": 2200, "impressions": 30000},
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["scope"], "generativeAi")
        self.assertTrue(rep["includes_brand_searches"])
        self.assertEqual(rep["summary"]["bucket_counts"]["POSITION"], 0)
        by_url = {p["url"]: p for p in rep["pages"]}
        self.assertEqual(by_url["https://example.invalid/gain"]["bucket"], "GAIN")
        self.assertEqual(by_url["https://example.invalid/demand-drop"]["bucket"], "DEMAND")
        self.assertEqual(by_url["https://example.invalid/ctr-drop"]["bucket"], "CTR_AIO")
        self.assertEqual(by_url["https://example.invalid/flat"]["bucket"], "FLAT")
        self.assertEqual(by_url["https://example.invalid/mixed"]["bucket"], "MIXED")
        for p in rep["pages"]:
            self.assertIsNone(p["position_before"])
            self.assertIsNone(p["position_after"])
            self.assertIsNone(p["position_delta"])

        self.assertEqual(rep["ai_share_before_pct"], 5.0)
        self.assertEqual(rep["ai_share_after_pct"], 10.0)
        self.assertEqual(rep["ai_share_delta_pp"], 5.0)
        # Markdown rendering must handle None positions cleanly
        md_out = gsc_delta._render_md(rep)
        self.assertIn("n/a (generativeAi)", md_out)

    def test_generative_ai_delta_rejects_position_leak_and_ai_gt_site(self):
        base_row = {
            "url": "https://example.invalid/a",
            "clicks_before": 10,
            "clicks_after": 5,
            "impressions_before": 100,
            "impressions_after": 100,
        }
        for bad_key in ("position", "position_before", "position_after"):
            with self.subTest(leaked_key=bad_key):
                with self.assertRaises(ValueError) as ctx:
                    gsc_delta.classify_gsc_delta([{**base_row, bad_key: 4.2}], scope="generativeAi")
                self.assertIn("generativeAi", str(ctx.exception))

        # Position leak inside ai_totals_before
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta(
                [base_row],
                scope="generativeAi",
                ai_totals_before={"clicks": 10, "impressions": 100, "position": 3.0},
                site_totals_before={"clicks": 100, "impressions": 1000},
            )

        # ai_impressions > site_impressions -> ValueError
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta(
                [base_row],
                scope="generativeAi",
                ai_totals_before={"clicks": 10, "impressions": 2000},
                site_totals_before={"clicks": 100, "impressions": 1000},
            )

        # CSV with position column under scope="generativeAi" -> ValueError
        csv_with_pos = (
            "Top pages,Last 7 days Clicks,Previous 7 days Clicks,"
            "Last 7 days Impressions,Previous 7 days Impressions,"
            "Last 7 days Position,Previous 7 days Position\n"
            "https://example.invalid/a,10,20,100,200,3.0,4.0\n"
        )
        with self.assertRaises(ValueError):
            gsc_delta.parse_gsc_delta_csv(csv_with_pos, scope="generativeAi")

        # CSV without position column under scope="generativeAi" -> valid
        csv_no_pos = (
            "Top pages,Last 7 days Clicks,Previous 7 days Clicks,"
            "Last 7 days Impressions,Previous 7 days Impressions\n"
            "https://example.invalid/a,25,10,300,200\n"
        )
        parsed_rows, _ = gsc_delta.parse_gsc_delta_csv(csv_no_pos, scope="generativeAi")
        self.assertEqual(len(parsed_rows), 1)
        self.assertNotIn("position_before", parsed_rows[0])

    def test_overall_scope_default_backwards_compatible(self):
        rows = [
            {
                "url": "https://example.invalid/a",
                "clicks_before": 100,
                "clicks_after": 60,
                "impressions_before": 1000,
                "impressions_after": 1000,
                "position_before": 2.0,
                "position_after": 5.0,
            }
        ]
        rep = gsc_delta.classify_gsc_delta(rows)
        self.assertNotIn("scope", rep)
        self.assertNotIn("includes_brand_searches", rep)
        self.assertEqual(rep["pages"][0]["bucket"], "POSITION")


class CiGateUnblendedSummaryTests(unittest.TestCase):
    def test_unblended_summary_without_brand_audit(self):
        tech_report = {
            "score": 96.5,
            "findings": [
                {"code": "minor_hint", "severity": "info", "url": "https://example.invalid/"},
            ],
        }
        res = ci_gate.evaluate_ci_gate(tech_report, max_high=0)
        # Backwards-compatible keys preserved
        self.assertTrue(res["ok"])
        self.assertTrue(res["passed"])
        self.assertEqual(res["counts"]["high"], 0)
        self.assertEqual(res["actionable_total"], 0)

        ub = res["unblended_summary"]
        self.assertFalse(ub["blended"])
        self.assertEqual(ub["technical_seo_health"]["status"], "pass")
        self.assertTrue(ub["technical_seo_health"]["passed"])
        self.assertEqual(ub["technical_seo_health"]["score"], 96.5)
        self.assertEqual(ub["technical_seo_health"]["counts"]["info"], 1)

        ai = ub["ai_visibility_readiness"]
        self.assertEqual(ai["status"], "not_measured")
        self.assertIsNone(ai["mention_rate"])
        self.assertIsNone(ai["link_rate"])
        self.assertIsNone(ai["fact_accuracy_pct"])
        self.assertIn("never masks", ai["note"].lower())

        md_out = ci_gate._render_md(res)
        self.assertIn("Unblended Summary", md_out)
        self.assertIn("not_measured", md_out)

    def test_unblended_summary_with_brand_audit_and_zero_citations_warning(self):
        tech_report = {"findings": [], "score": 100}
        brand_audit_zero = {
            "brand": "Acme Legal",
            "unbranded_summary": {
                "runs": 12,
                "mention_rate_pct": 0.0,
                "direct_link_pct": 0.0,
            },
            "branded_summary": {
                "runs": 6,
                "fact_accuracy_pct": 83.3,
            },
        }
        res = ci_gate.evaluate_gate(tech_report, brand_audit=brand_audit_zero)
        # Exit / pass decision stays backwards-compatible (technical SEO passed)
        self.assertTrue(res["passed"])
        ai = res["unblended_summary"]["ai_visibility_readiness"]
        self.assertEqual(ai["status"], "evaluated")
        self.assertEqual(ai["brand"], "Acme Legal")
        self.assertEqual(ai["mention_rate"], 0.0)
        self.assertEqual(ai["link_rate"], 0.0)
        self.assertEqual(ai["fact_accuracy_pct"], 83.3)
        self.assertTrue(ai["zero_citations_warning"])
        self.assertIn("never masks", ai["note"].lower())

        # Positive brand_audit metrics
        brand_audit_good = {
            "brand": "Acme Legal",
            "mention_rate": 66.7,
            "link_rate": 33.3,
            "fact_accuracy_pct": 95.0,
        }
        res_good = ci_gate.evaluate_gate(tech_report, brand_audit=brand_audit_good)
        ai_good = res_good["unblended_summary"]["ai_visibility_readiness"]
        self.assertEqual(ai_good["status"], "evaluated")
        self.assertEqual(ai_good["mention_rate"], 66.7)
        self.assertEqual(ai_good["link_rate"], 33.3)
        self.assertEqual(ai_good["fact_accuracy_pct"], 95.0)
        self.assertFalse(ai_good["zero_citations_warning"])

        # Empty brand_audit stub with no metrics must remain not_measured
        res_empty = ci_gate.evaluate_gate(tech_report, brand_audit={})
        self.assertEqual(res_empty["unblended_summary"]["ai_visibility_readiness"]["status"], "not_measured")

    def test_ci_gate_cli_brand_audit_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            rep_path = cwd / "tech.json"
            ba_path = cwd / "brand_audit.json"
            out_path = cwd / "gate.json"
            rep_path.write_text(json.dumps({"findings": [], "score": 98}), encoding="utf-8")
            ba_path.write_text(
                json.dumps(
                    {
                        "brand": "Acme",
                        "unbranded_summary": {"runs": 6, "mention_rate_pct": 50.0, "direct_link_pct": 16.7},
                        "branded_summary": {"runs": 3, "fact_accuracy_pct": 100.0},
                    }
                ),
                encoding="utf-8",
            )
            parser = argparse.ArgumentParser()
            ci_gate.configure(parser)
            args = parser.parse_args(
                [str(rep_path), "--brand-audit", str(ba_path), "--json-out", str(out_path)]
            )
            rc = ci_gate.run(args)
            self.assertEqual(rc, 0)
            written = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(
                written["unblended_summary"]["ai_visibility_readiness"]["mention_rate"], 50.0
            )
            self.assertEqual(
                written["unblended_summary"]["ai_visibility_readiness"]["fact_accuracy_pct"], 100.0
            )


class AstraReview7KitRegressionTests(unittest.TestCase):
    @staticmethod
    def _cnt(n: int) -> dict[str, int]:
        return {"clicks": n, "impressions": n * 10}

    def _kw(self, day: int, n: int) -> dict:
        return {
            "start_date": f"2026-06-{day:02d}",
            "end_date": f"2026-06-{day + 6:02d}",
            "queries": [{"query": "legal query", **self._cnt(n)}],
            "ai_totals": self._cnt(n),
        }

    def test_b05_envelope_errors_empty_totals_and_site_totals_propagation(self):
        # Truthy error alongside empty rows -> data_error, never 0
        r1 = compute_seo_scoreboard(
            [{**self._kw(1, 10), "ai_totals": {"error": "quota", "rows": []}}],
            brand_regex="acme",
        )
        ai1 = r1["curve"]["weeks"][0]["ai_search"]
        self.assertEqual(ai1["status"], "data_error")
        self.assertIsNone(ai1["clicks"])
        self.assertIn("quota", ai1["error"])

        # Empty {} totals -> data_error
        r2 = compute_seo_scoreboard(
            [{**self._kw(1, 10), "ai_totals": {}}],
            brand_regex="acme",
        )
        self.assertEqual(r2["curve"]["weeks"][0]["ai_search"]["status"], "data_error")

        # site_totals error propagated even when ai_totals is omitted
        r3 = compute_seo_scoreboard(
            [{**self._kw(1, 10), "ai_totals": None, "site_totals": {"error": "site quota"}}],
            brand_regex="acme",
        )
        ai3 = r3["curve"]["weeks"][0]["ai_search"]
        self.assertEqual(ai3["status"], "data_error")
        self.assertIn("site quota", ai3["error"])

        # ai_error=False without AI metrics remains not_provided (not ok)
        r4 = compute_seo_scoreboard(
            [{**self._kw(1, 10), "ai_totals": None, "ai_error": False}],
            brand_regex="acme",
        )
        self.assertEqual(r4["curve"]["weeks"][0]["ai_search"]["status"], "not_provided")

    def test_b06_dimensionless_totals_invariants_scoreboard_and_delta(self):
        # Explicit dimension key on simplified totals -> data_error
        for bad_totals in (
            {"clicks": 5, "impressions": 50, "page": "/p"},
            {"clicks": 5, "impressions": 50, "url": "https://a.test/p"},
            {"clicks": 5, "impressions": 50, "query": "q"},
            {"rows": [{"clicks": 5, "impressions": 50, "keys": ["foo"]}]},
            {"rows": [{"clicks": 5, "impressions": 50}, {"clicks": 1, "impressions": 10}]},
        ):
            with self.subTest(bad_totals=bad_totals):
                rep = compute_seo_scoreboard(
                    [{**self._kw(1, 10), "ai_totals": bad_totals}],
                    brand_regex="acme",
                )
                self.assertEqual(rep["curve"]["weeks"][0]["ai_search"]["status"], "data_error")

        # ai_clicks > site_clicks -> data_error
        rep_clicks = compute_seo_scoreboard(
            [
                {
                    **self._kw(1, 10),
                    "ai_totals": {"clicks": 12, "impressions": 50},
                    "site_totals": {"clicks": 10, "impressions": 100},
                }
            ],
            brand_regex="acme",
        )
        self.assertEqual(rep_clicks["curve"]["weeks"][0]["ai_search"]["status"], "data_error")
        self.assertIn("clicks", rep_clicks["curve"]["weeks"][0]["ai_search"]["error"].lower())

        # Zero site denominator returns None share (not division error or 100%)
        rep_zero = compute_seo_scoreboard(
            [
                {
                    **self._kw(1, 10),
                    "ai_totals": {"clicks": 0, "impressions": 0},
                    "site_totals": {"clicks": 0, "impressions": 0},
                }
            ],
            brand_regex="acme",
        )
        ai_zero = rep_zero["curve"]["weeks"][0]["ai_search"]
        self.assertEqual(ai_zero["status"], "ok")
        self.assertIsNone(ai_zero["ai_share_of_site_impressions_pct"])

        # Same invariants on gsc_delta
        row = {
            "url": "/p",
            "clicks_before": 10,
            "clicks_after": 5,
            "impressions_before": 100,
            "impressions_after": 90,
        }
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta(
                [row],
                scope="generativeAi",
                ai_totals_before={"clicks": 20, "impressions": 50},
                site_totals_before={"clicks": 10, "impressions": 100},
            )
        for bad_tot in (
            {"impressions": 50, "page": "/p"},
            {"impressions": 50, "url": "/p"},
            {"impressions": 50, "query": "q"},
            {"rows": [{"impressions": 50, "keys": ["k"]}]},
            {"rows": [{"impressions": 50}, {"impressions": 10}]},
        ):
            with self.subTest(delta_bad_tot=bad_tot), self.assertRaises(ValueError):
                gsc_delta.classify_gsc_delta(
                    [row],
                    scope="generativeAi",
                    ai_totals_before=bad_tot,
                    site_totals_before={"impressions": 100},
                )

    def test_b07_b08_position_leak_headers_envelopes_case_insensitive_and_none(self):
        # B07: normalized position_before/position_after headers in AI CSV
        csv_text = (
            "url,clicks_before,clicks_after,impressions_before,impressions_after,"
            "position_before,position_after\n"
            "/p,10,5,100,90,2,6\n"
        )
        with self.assertRaises(ValueError) as ctx:
            gsc_delta.parse_gsc_delta_csv(csv_text, scope="generativeAi")
        self.assertIn("position", str(ctx.exception).lower())

        # B08: presence-based case-insensitive & None checks on envelopes, totals, rows
        for bad_key in ("Position", "position", "POSITION_BEFORE", "position_after"):
            with self.subTest(bad_key=bad_key):
                rep = compute_seo_scoreboard(
                    [
                        {
                            **self._kw(1, 10),
                            "ai_totals": {**self._cnt(3), bad_key: None},
                        }
                    ],
                    brand_regex="acme",
                )
                self.assertEqual(rep["curve"]["weeks"][0]["ai_search"]["status"], "data_error")

                with self.assertRaises(ValueError):
                    gsc_delta.classify_gsc_delta(
                        [
                            {
                                "url": "/p",
                                "clicks_before": 10,
                                "clicks_after": 5,
                                "impressions_before": 100,
                                "impressions_after": 90,
                                bad_key: None,
                            }
                        ],
                        scope="generativeAi",
                    )

        # Envelope-level position on ai_pages rejected BEFORE unpacking clean rows
        rep_env = compute_seo_scoreboard(
            [
                {
                    **self._kw(1, 10),
                    "ai_totals": None,
                    "ai_pages": {
                        "position": 5,
                        "rows": [{"page": "https://a.test/p", **self._cnt(2)}],
                    },
                }
            ],
            brand_regex="acme",
        )
        self.assertEqual(rep_env["curve"]["weeks"][0]["ai_search"]["status"], "data_error")

        tracks_ai_env = classify_ai_pages(
            {"position": None, "rows": [{"page": "https://a.test/p", **self._cnt(2)}]}
        )
        self.assertFalse(tracks_ai_env["ok"])
        self.assertEqual(tracks_ai_env["status"], "data_error")

        # Envelope-level position in gsc_delta JSON file rejected BEFORE unpacking
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "leaked.json"
            p.write_text(
                json.dumps(
                    {
                        "Position": None,
                        "rows": [
                            {
                                "url": "/p",
                                "clicks_before": 10,
                                "clicks_after": 5,
                                "impressions_before": 100,
                                "impressions_after": 90,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                gsc_delta.load_gsc_delta_file(p, scope="generativeAi")

    def test_m01_malformed_ai_alias_returns_data_error_not_assertion_error(self):
        rep = compute_seo_scoreboard(
            [{"queries": [], "ai": {"totals": None, "pages": None}}],
            brand_regex="acme",
        )
        ai = rep["curve"]["weeks"][0]["ai_search"]
        self.assertEqual(ai["status"], "data_error")
        self.assertIn("neither totals nor pages", ai["error"].lower())

    def test_m03_week_date_aliases_conflicts_overflow_and_chronological_sort(self):
        # week_start pre-availability respected -> not_available
        pre = compute_seo_scoreboard(
            [{"week_start": "2026-04-01", "queries": [], "ai_totals": self._cnt(3)}],
            brand_regex="acme",
        )
        self.assertEqual(pre["curve"]["weeks"][0]["ai_search"]["status"], "not_available")
        self.assertEqual(pre["curve"]["weeks"][0]["end_date"], "2026-04-07")

        # Out-of-order weeks sorted chronologically
        unsorted = compute_seo_scoreboard(
            [
                {"week_start": "2026-06-15", "queries": [{"query": "q", **self._cnt(30)}], "ai_totals": self._cnt(30)},
                {"start": "2026-06-01", "end": "2026-06-07", "queries": [{"query": "q", **self._cnt(10)}], "ai_totals": self._cnt(10)},
                {"start_date": "2026-06-08", "week_end": "2026-06-14", "queries": [{"query": "q", **self._cnt(20)}], "ai_totals": self._cnt(20)},
            ],
            brand_regex="acme",
        )
        starts = [w["start_date"] for w in unsorted["curve"]["weeks"]]
        self.assertEqual(starts, ["2026-06-01", "2026-06-08", "2026-06-15"])
        self.assertEqual(unsorted["curve"]["clicks_multiplier"], 3.0)

        # Conflicting start/end date aliases -> ValueError
        with self.assertRaises(ValueError):
            compute_seo_scoreboard(
                [{"start_date": "2026-06-01", "week_start": "2026-06-02", "queries": []}],
                brand_regex="acme",
            )

        # 9999-12-31 + 6d overflow -> ValueError (not OverflowError)
        with self.assertRaises(ValueError):
            compute_seo_scoreboard(
                [{"week_start": "9999-12-31", "queries": []}],
                brand_regex="acme",
            )

    def test_m04_m05_m06_partial_window_stale_wow_gaps_and_mixed_bases(self):
        # M04: partial/short week excluded from eligible_weeks
        rep_partial = compute_seo_scoreboard(
            [
                self._kw(1, 10),
                {**self._kw(8, 1), "end_date": "2026-06-08", "partial_window": True},
            ],
            brand_regex="acme",
        )
        self.assertEqual(rep_partial["ai_search_trend"]["eligible_weeks"], 1)
        self.assertTrue(rep_partial["ai_search_trend"]["stale"])

        # Short week (<7d) even without explicit partial_window=True is partial
        rep_short = compute_seo_scoreboard(
            [
                self._kw(1, 10),
                {**self._kw(8, 5), "end_date": "2026-06-10"},
            ],
            brand_regex="acme",
        )
        self.assertTrue(rep_short["curve"]["weeks"][1]["ai_search"]["partial_window"])
        self.assertEqual(rep_short["ai_search_trend"]["eligible_weeks"], 1)

        # M04: latest week missing ai_totals -> stale=True
        rep_stale = compute_seo_scoreboard(
            [self._kw(1, 10), self._kw(8, 20), {**self._kw(15, 30), "ai_totals": None}],
            brand_regex="acme",
        )
        self.assertTrue(rep_stale["ai_search_trend"]["stale"])
        self.assertIn("predates", rep_stale["ai_search_trend"]["stale_reason"].lower())

        # M05: failed middle week clears prev_nb; non-consecutive 14d gap suppresses WoW
        rep_gap_fail = compute_seo_scoreboard(
            [
                self._kw(1, 10),
                {**self._kw(8, 20), "queries": {"ok": False, "error": "timeout"}},
                self._kw(15, 30),
            ],
            brand_regex="acme",
        )
        self.assertIsNone(rep_gap_fail["curve"]["weeks"][2]["clicks_wow_delta"])
        self.assertIsNone(rep_gap_fail["curve"]["weeks"][2]["clicks_wow_pct"])

        rep_gap_skip = compute_seo_scoreboard(
            [self._kw(1, 10), self._kw(15, 30)],
            brand_regex="acme",
        )
        self.assertIsNone(rep_gap_skip["curve"]["weeks"][1]["clicks_wow_delta"])
        self.assertIsNone(rep_gap_skip["curve"]["weeks"][1]["clicks_wow_pct"])

        # M06: simultaneous conflicting AI row inputs -> data_error
        rep_conflict = compute_seo_scoreboard(
            [
                {
                    "week_start": "2026-06-01",
                    "queries": [],
                    "ai_response": {"rows": [self._cnt(3)]},
                    "ai_queries": [self._cnt(3)],
                }
            ],
            brand_regex="acme",
        )
        self.assertEqual(rep_conflict["curve"]["weeks"][0]["ai_search"]["status"], "data_error")

        # M06: mixed totals_basis (ai_totals + page_rows) -> insufficient_data, no fake delta
        rep_mixed = compute_seo_scoreboard(
            [
                self._kw(1, 10),
                {
                    **self._kw(8, 20),
                    "ai_totals": None,
                    "ai_pages": [{"page": "https://a.test/p", **self._cnt(20)}],
                },
            ],
            brand_regex="acme",
        )
        self.assertEqual(rep_mixed["ai_search_trend"]["status"], "insufficient_data")
        self.assertEqual(rep_mixed["ai_search_trend"]["totals_basis"], "mixed")
        self.assertIsNone(rep_mixed["ai_search_trend"]["clicks_delta"])

    def test_m07_m08_host_query_identity_and_single_window_page_extraction(self):
        # M07: different hosts and different query strings must NOT join in Track 4
        rep_host = compute_seo_scoreboard(
            [self._kw(1, 10)],
            brand_regex="acme",
            pages=[
                {"url": "https://a.test/p", "position": 8.0, **self._cnt(2)},
                {"url": "https://a.test/q?tab=1", "position": 7.0, **self._cnt(2)},
            ],
            ai_pages=[
                {"url": "https://b.test/p", **self._cnt(1)},
                {"url": "https://a.test/q?tab=2", **self._cnt(1)},
            ],
        )
        self.assertEqual(rep_host["tracks_ai"]["track_4"]["pages_count"], 0)
        self.assertEqual(rep_host["tracks_ai"]["track_4"]["unmatched_pages"], 2)

        # Matching host + path + query DOES join with impression-weighted position
        rep_match = compute_seo_scoreboard(
            [self._kw(1, 10)],
            brand_regex="acme",
            pages=[
                {"url": "https://A.TEST/p/", "position": 1.0, **self._cnt(3)},
                {"url": "https://a.test/p", "position": 13.0, **self._cnt(3)},
            ],
            ai_pages=[{"url": "https://a.test/p", **self._cnt(1)}],
        )
        self.assertEqual(rep_match["tracks_ai"]["track_4"]["pages_count"], 1)
        self.assertEqual(rep_match["tracks_ai"]["track_4"]["pages"][0]["overall_position"], 7.0)

        # M08: single reporting window prevents joining week 1 pages with week 2 ai_pages
        rep_win = compute_seo_scoreboard(
            [
                {**self._kw(1, 10), "pages": [{"url": "/p", "position": 7.0, **self._cnt(2)}]},
                {**self._kw(8, 10), "ai_pages": [{"url": "/p", **self._cnt(1)}]},
            ],
            brand_regex="acme",
        )
        self.assertEqual(rep_win["tracks_ai"]["track_4"]["status"], "unavailable")

    def test_m11_m12_m17_n01_n02_n05_scoreboard_verdict_brand_regex_cli_and_md(self):
        # M12: empty or None brand_regex rejected
        for bad_brand in (None, "", "   "):
            with self.subTest(brand_regex=bad_brand):
                with self.assertRaises(ValueError):
                    summarize_queries([{"query": "Acme", **self._cnt(2)}], brand_regex=bad_brand)
                with self.assertRaises(ValueError):
                    compute_seo_scoreboard([self._kw(1, 10)], brand_regex=bad_brand)

        # M17: 10**400 position raises ValueError (not OverflowError)
        with self.assertRaises(ValueError):
            summarize_queries(
                [{"query": "q", "position": 10**400, **self._cnt(2)}],
                brand_regex="acme",
            )

        # N02: bare string t2_paths rejected
        with self.assertRaises(ValueError):
            compute_seo_scoreboard([self._kw(1, 10)], brand_regex="acme", t2_paths="/pricing")  # type: ignore[arg-type]

        # M11 + N05: failed overall tracks sets ok=False, renders error in MD, and CLI returns 1
        rep_bad_tracks = compute_seo_scoreboard(
            [self._kw(1, 10)],
            brand_regex="acme",
            pages={"ok": False, "error": "GSC pages 503"},
            ai_pages=[{"url": "https://a.test/vs/b", **self._cnt(2)}],
        )
        self.assertFalse(rep_bad_tracks["ok"])
        self.assertTrue(rep_bad_tracks["ai_ok"])
        md_text = scoreboard_render_md(rep_bad_tracks)
        self.assertIn("GSC pages 503", md_text)
        self.assertIn("4-Track Page Breakdown (AI Search", md_text)
        self.assertIn("AI Track 4 status:", md_text)

        # N01 + M11 CLI: --json alongside --md-out still prints JSON to stdout, and exit code matches ok
        with tempfile.TemporaryDirectory() as tmp:
            ok_file = Path(tmp) / "ok.json"
            ok_file.write_text(
                json.dumps({"brand_regex": "acme", "weeks": [self._kw(1, 10)]}),
                encoding="utf-8",
            )
            fail_file = Path(tmp) / "fail.json"
            fail_file.write_text(
                json.dumps(
                    {
                        "brand_regex": "acme",
                        "weeks": [self._kw(1, 10)],
                        "pages": {"ok": False, "error": "pages boom"},
                    }
                ),
                encoding="utf-8",
            )
            md_out = Path(tmp) / "out.md"

            root_parser = argparse.ArgumentParser(prog="geo-seo")
            subs = root_parser.add_subparsers(dest="cmd", required=True)
            add_subparser(subs)

            args_ok = root_parser.parse_args(
                ["scoreboard", "--weeks", str(ok_file), "--json", "--md-out", str(md_out)]
            )
            buf_ok = io.StringIO()
            with redirect_stdout(buf_ok):
                rc_ok = cmd_scoreboard(args_ok)
            self.assertEqual(rc_ok, 0)
            self.assertTrue(md_out.exists())
            self.assertTrue(json.loads(buf_ok.getvalue())["ok"])

            args_fail = root_parser.parse_args(["scoreboard", "--weeks", str(fail_file), "--json"])
            buf_fail = io.StringIO()
            with redirect_stdout(buf_fail):
                rc_fail = cmd_scoreboard(args_fail)
            self.assertEqual(rc_fail, 1)
            self.assertFalse(json.loads(buf_fail.getvalue())["ok"])

    def test_m13_m14_m15_m16_gsc_delta_cli_totals_ai_recs_floor_and_bounds(self):
        row = {
            "url": "https://a.test/p",
            "clicks_before": 10,
            "clicks_after": 5,
            "impressions_before": 100,
            "impressions_after": 90,
        }
        # M13: CLI preserves and forwards totals metadata and renders AI share in Markdown
        with tempfile.TemporaryDirectory() as tmp:
            in_path = Path(tmp) / "delta.json"
            out_json = Path(tmp) / "out.json"
            out_md = Path(tmp) / "out.md"
            in_path.write_text(
                json.dumps(
                    {
                        "rows": [row],
                        "ai_totals_before": {"clicks": 10, "impressions": 10},
                        "site_totals_before": {"clicks": 100, "impressions": 100},
                        "ai_totals_after": {"clicks": 15, "impressions": 20},
                        "site_totals_after": {"clicks": 100, "impressions": 100},
                    }
                ),
                encoding="utf-8",
            )
            parser = argparse.ArgumentParser()
            gsc_delta.configure(parser)
            args = parser.parse_args(
                [str(in_path), "--scope", "generativeAi", "--json-out", str(out_json), "--md-out", str(out_md)]
            )
            rc = gsc_delta.run(args)
            self.assertEqual(rc, 0)
            written = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(written["ai_share_before_pct"], 10.0)
            self.assertEqual(written["ai_share_after_pct"], 20.0)
            self.assertEqual(written["ai_share_delta_pp"], 10.0)
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("10.00%", md_text)
            self.assertIn("+10.00 pp", md_text)

        # M14: AI recommendations never invent ranking/position evidence
        for test_row in (
            row,  # CTR_AIO
            {"url": "/d", "clicks_before": 20, "clicks_after": 10, "impressions_before": 1000, "impressions_after": 500},  # DEMAND
            {"url": "/m", "clicks_before": 10, "clicks_after": 9, "impressions_before": 100, "impressions_after": 85},  # MIXED
        ):
            rep = gsc_delta.classify_gsc_delta([test_row], scope="generativeAi")
            for act in rep["recommended_actions"]:
                self.assertNotIn("ranking", act["action"].lower())
                self.assertNotIn("position", act["action"].lower())

        # M15: pre-2026-05-18 availability floor warnings & suppressed delta recs
        rep_unavail = gsc_delta.classify_gsc_delta(
            [row],
            scope="generativeAi",
            baseline_start="2026-04-01",
            baseline_end="2026-04-07",
        )
        self.assertTrue(any(w["code"] == "ai_data_unavailable_baseline" for w in rep_unavail["warnings"]))
        self.assertEqual(len(rep_unavail["recommended_actions"]), 1)
        self.assertEqual(rep_unavail["recommended_actions"][0]["bucket"], "DATA_AVAILABILITY")

        rep_end_only = gsc_delta.classify_gsc_delta(
            [row],
            scope="generativeAi",
            baseline_end="2026-04-07",
        )
        self.assertTrue(any(w["code"] == "ai_data_unavailable_baseline" for w in rep_end_only["warnings"]))

        rep_straddle = gsc_delta.classify_gsc_delta(
            [row],
            scope="generativeAi",
            compare_start="2026-05-10",
            compare_end="2026-05-24",
        )
        self.assertTrue(any(w["code"] == "ai_data_partial_compare" for w in rep_straddle["warnings"]))

        # M16: count bounds enforced in classifier and CSV (10**400 / 1e307 / 1e400 -> ValueError)
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta([{**row, "clicks_before": 10**400}], scope="generativeAi")
        for huge in ("1e307", "1e400", str(10**15 + 1)):
            csv_huge = (
                "url,clicks_before,clicks_after,impressions_before,impressions_after\n"
                f"/p,0,{huge},100,90\n"
            )
            with self.subTest(huge=huge), self.assertRaises(ValueError):
                gsc_delta.parse_gsc_delta_csv(csv_huge, scope="generativeAi")

    def test_m18_m22_n04_ci_gate_bounds_unblended_tech_health_and_md_na(self):
        # M18: bool runs, out-of-range rates, overflow score -> ValueError
        for bad_ba in (
            {"unbranded_summary": {"runs": True, "mention_rate_pct": 50}},
            {"unbranded_summary": {"runs": 5, "mention_rate_pct": 101}},
            {"branded_summary": {"runs": True, "fact_accuracy_pct": 90}},
            {"runs": False, "mention_rate_pct": 50},
            {"engine_summary": [{"runs": 10**400, "mention_rate_pct": 50}]},
            {"mention_rate_pct": -1},
        ):
            with self.subTest(bad_ba=bad_ba), self.assertRaises(ValueError):
                ci_gate.evaluate_gate({"findings": []}, brand_audit=bad_ba)

        with self.assertRaises(ValueError):
            ci_gate.evaluate_gate({"findings": [], "score": 10**400})

        # M22: drift_findings alone must NOT fail technical_seo_health (status="not_measured")
        res_drift = ci_gate.evaluate_gate({"drift_findings": [{"prompt": "test"}]})
        self.assertFalse(res_drift["passed"])  # Overall gate stays backwards-compatible
        tech = res_drift["unblended_summary"]["technical_seo_health"]
        self.assertEqual(tech["status"], "not_measured")
        self.assertIsNone(tech["passed"])
        self.assertEqual(tech["counts"]["high"], 0)
        self.assertEqual(res_drift["unblended_summary"]["ai_visibility_readiness"]["status"], "not_measured")

        # N04: None optional AI metrics render as n/a (never None% or None)
        res_partial_ai = ci_gate.evaluate_gate(
            {"findings": []},
            brand_audit={"mention_rate_pct": 10},
        )
        md_out = ci_gate._render_md(res_partial_ai)
        self.assertNotIn("None", md_out)
        self.assertIn("mention_rate: 10.0%", md_out)
        self.assertIn("link_rate: n/a", md_out)
        self.assertIn("fact_accuracy_pct: n/a", md_out)

    def test_m24_n03_n06_prioritize_and_cli_error_prefix(self):
        # M24: missing mention_rate_pct must NOT fabricate zero_mention_buyer_prompt
        prio = prioritize.prioritize_findings(
            brand_audit={"prompt_consensus": [{"prompt": "best legal ai"}]}
        )
        self.assertEqual(prio["by_bucket"], {"OWN": 0, "CLAIM": 0, "EARN": 0, "CORRECT": 0})
        self.assertEqual(prio["top_actions"], [])

        # N03: boolean top_n rejected
        with self.assertRaises(ValueError):
            prioritize.prioritize_findings(top_n=True)

        # N06: CLI error prefix uses geo-seo (not legacy aeo-kit)
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc = cli.main(["prioritize"])
        self.assertEqual(rc, 2)
        self.assertIn("geo-seo prioritize error:", err_buf.getvalue())
        self.assertNotIn("aeo-kit", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
