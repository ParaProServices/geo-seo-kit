"""Regression tests for Fable 5.2 delta audit findings (M1-M4, N1, N2, N5, N9, N10, N11)."""

from __future__ import annotations

import json
import socket
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import gsc, gsc_delta, gsc_scoreboard, network, watch

REPO_ROOT = Path(__file__).resolve().parents[3]


class FableDeltaAuditRegressions(unittest.TestCase):
    # ------------------------------------------------------------------
    # M1: Regex screener {,} quantifier & nested alternation propagation
    # ------------------------------------------------------------------
    def test_m1_regex_screener_blocks_brace_comma_and_nested_alternation_redos(self) -> None:
        hostile_patterns = (
            "(a{,}){,}b",
            "(a{,}a{,}){,}b",
            "((a{,}))+b",
            "a{,}a{,}b",
            "((a|aa))+b",
            "(?:(a|aa))+b",
            "(?:(?:a|aa))*b",
            "((a|aa)){2,}b",
            r"((\w|\w\w))+$",
        )
        rows = [{"query": "a" * 500, "clicks": 1, "impressions": 10, "position": 2.0}]
        pages = [{"page": "/" + "a" * 499, "clicks": 1, "impressions": 10, "position": 5.0}]
        weeks = [{"start_date": "2026-06-01", "queries": rows, "pages": pages}]

        for pat in hostile_patterns:
            with self.subTest(pattern=pat):
                t0 = time.perf_counter()
                with self.assertRaises(ValueError):
                    gsc.mine_gsc_queries(rows, custom_regex=pat)
                with self.assertRaises(ValueError):
                    gsc_scoreboard.summarize_queries(rows, brand_regex=pat)
                with self.assertRaises(ValueError):
                    gsc_scoreboard.classify_pages(pages, t1_regex=pat)
                with self.assertRaises(ValueError):
                    gsc_scoreboard.compute_seo_scoreboard(weeks, brand_regex=pat)
                with self.assertRaises(ValueError):
                    gsc_scoreboard.compute_seo_scoreboard(
                        weeks, brand_regex=r"\bacme\b", t1_regex=pat
                    )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(elapsed_ms, 50.0, f"M1 rejection for {pat!r} took {elapsed_ms:.2f}ms")

        # Benign unquantified nested alternation and single {,} remain permitted.
        ok_nested = gsc_scoreboard.summarize_queries(
            [{"query": "ac", "clicks": 2, "impressions": 20}],
            brand_regex="((a|b)c)",
        )
        self.assertEqual(ok_nested["brand_queries"], 1)

        ok_single_wide = gsc_scoreboard.summarize_queries(
            [{"query": "aaab", "clicks": 2, "impressions": 20}],
            brand_regex="a{,}b",
        )
        self.assertEqual(ok_single_wide["brand_queries"], 1)

    # ------------------------------------------------------------------
    # M2: Scoreboard query (500) and URL (2048) length bounds
    # ------------------------------------------------------------------
    def test_m2_scoreboard_bounds_query_and_url_length_before_regex(self) -> None:
        long_query_row = [{"query": "a" * 60_000, "clicks": 1, "impressions": 10}]
        t0 = time.perf_counter()
        with self.assertRaises(ValueError):
            gsc_scoreboard.summarize_queries(long_query_row, brand_regex="a*b")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0, f"60k query rejection took {elapsed_ms:.2f}ms")

        # Boundary: 500 allowed, 501 rejected
        ok_500 = gsc_scoreboard.summarize_queries(
            [{"query": "a" * 500, "clicks": 1, "impressions": 10}], brand_regex="a*b"
        )
        self.assertEqual(ok_500["non_brand_queries"], 1)
        with self.assertRaises(ValueError):
            gsc_scoreboard.summarize_queries(
                [{"query": "a" * 501, "clicks": 1, "impressions": 10}], brand_regex="a*b"
            )

        # URL length bound: 2048 allowed, 2049 and 60,000 rejected fast in classify_pages & classify_ai_pages
        long_page = [{"page": "/" + "a" * 60_000, "clicks": 1, "impressions": 10, "position": 5.0}]
        t1 = time.perf_counter()
        with self.assertRaises(ValueError):
            gsc_scoreboard.classify_pages(long_page, t1_regex="a*b")
        self.assertLess((time.perf_counter() - t1) * 1000.0, 50.0)

        long_ai_page = [{"page": "/" + "a" * 60_000, "clicks": 1, "impressions": 10}]
        t2 = time.perf_counter()
        with self.assertRaises(ValueError):
            gsc_scoreboard.classify_ai_pages(long_ai_page, t1_regex="a*b")
        self.assertLess((time.perf_counter() - t2) * 1000.0, 50.0)

        ok_2048 = gsc_scoreboard.classify_pages(
            [{"page": "/" + "a" * 2047, "clicks": 1, "impressions": 10, "position": 5.0}],
            t1_regex="a*b",
        )
        self.assertTrue(ok_2048["ok"])
        with self.assertRaises(ValueError):
            gsc_scoreboard.classify_pages(
                [{"page": "/" + "a" * 2048, "clicks": 1, "impressions": 10, "position": 5.0}],
                t1_regex="a*b",
            )

    # ------------------------------------------------------------------
    # M3: O(N) HTML pre-screen defeats quadratic HTMLParser DoS
    # ------------------------------------------------------------------
    def test_m3_watch_html_prescreen_blocks_all_malformed_shapes_fast(self) -> None:
        hostile_tokens = (
            "<x",
            "<!--",
            "<!-- >",
            "<?",
            "</",
            "<![CDATA[",
            "<![CDATA[ >",
            "<!",
            "<![INCLUDE[ >",
        )
        for size in (100_000, 500_000):
            for tok in hostile_tokens:
                payload = (tok * (size // len(tok) + 1))[:size]
                with self.subTest(token=tok, size=size):
                    t0 = time.perf_counter()
                    with self.assertRaises(ValueError) as ctx:
                        watch.inspect_html(payload)
                    elapsed = time.perf_counter() - t0
                    self.assertIn("Malformed HTML", str(ctx.exception))
                    self.assertLess(
                        elapsed, 0.1, f"{tok!r} at {size} chars took {elapsed:.4f}s"
                    )

        # Oversized HTML (>500,000 chars) rejected cleanly
        oversized = (
            "<html><head><title>T</title>"
            '<meta name="description" content="D">'
            '<link rel="canonical" href="https://acme.example/p">'
            "</head><body>"
            + ("x" * 500_001)
            + "</body></html>"
        )
        with self.assertRaises(ValueError) as ctx:
            watch.inspect_html(oversized)
        self.assertIn("500000", str(ctx.exception))

        # check_live_url surfaces oversized/malformed HTML as ok=False without raising
        resp = network.Response(
            url="https://acme.example/huge",
            body="<x" * 50_000,
            hops=[{"url": "https://acme.example/huge", "status": 200}],
        )
        with patch.object(network, "fetch", return_value=resp):
            live_res = watch.check_live_url("https://acme.example/huge")
        self.assertFalse(live_res["ok"])
        self.assertIn("Malformed HTML", live_res["error"])

    # ------------------------------------------------------------------
    # M4: Fail-closed lag guard without publish date & strict item allowlist
    # ------------------------------------------------------------------
    def test_m4_missing_publish_date_fails_closed_and_unknown_keys_rejected(self) -> None:
        # Direct evaluate_regression without publish date or explicit window_complete=True -> waiting_for_data
        reg = watch.evaluate_regression(
            baseline_clicks=100,
            current_clicks=0,
            baseline_impressions=1000,
            current_impressions=0,
            as_of="2026-06-02",
        )
        self.assertEqual(reg["status"], "waiting_for_data")
        self.assertFalse(reg["anomaly"])
        self.assertEqual(reg["recommendation"], "waiting_for_data")
        self.assertFalse(reg["window_complete"])
        self.assertIn("publish date", reg["reason"].lower())

        # Batch without publish date -> waiting_for_data, ok=True, never rollback alert
        batch = watch.evaluate_watch_batch(
            [
                {
                    "url": "https://acme.example/post",
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 0,
                    "baseline_impr_7d": 1000,
                    "current_impr_7d": 0,
                }
            ],
            as_of="2026-06-02",
            dry_run=True,
        )
        self.assertTrue(batch["ok"])
        self.assertEqual(batch["waiting_count"], 1)
        self.assertEqual(batch["anomaly_count"], 0)
        self.assertEqual(batch["items"][0]["status"], "waiting_for_data")
        self.assertTrue(batch["items"][0]["ok"])
        self.assertEqual(batch["items"][0]["recommendation"], "waiting_for_data")

        # Misspelled publish date key (ship_date) rejected with ValueError
        with self.assertRaises(ValueError) as ctx_typo:
            watch.evaluate_watch_batch(
                [
                    {
                        "url": "https://acme.example/post",
                        "ship_date": "2026-06-01",
                        "baseline_clicks_7d": 100,
                        "current_clicks_7d": 0,
                        "baseline_impr_7d": 1000,
                        "current_impr_7d": 0,
                    }
                ],
                as_of="2026-06-02",
                dry_run=True,
            )
        self.assertIn("ship_date", str(ctx_typo.exception))

        # Option smuggling (allow_private inside item) rejected with ValueError & ZERO connections
        with (
            patch.object(network, "fetch") as mock_fetch,
            patch.object(socket, "socket") as mock_sock,
        ):
            with self.assertRaises(ValueError) as ctx_smuggle:
                watch.evaluate_watch_batch(
                    [
                        {
                            "url": "http://127.0.0.1/admin",
                            "shipped_at": "2026-06-01",
                            "allow_private": True,
                        }
                    ],
                    as_of="2026-06-02",
                    dry_run=False,
                )
            self.assertIn("allow_private", str(ctx_smuggle.exception))
            mock_fetch.assert_not_called()
            mock_sock.assert_not_called()

        # Legitimate MCP-compatible keys remain accepted
        mcp_compat = watch.evaluate_watch_batch(
            [
                {
                    "url": "https://acme.example/post",
                    "shipped_at": "2026-06-01",
                    "expected_canonical": "https://acme.example/post",
                    "expected_json_ld_types": ["Article"],
                    "html": "<html><head><title>Post</title></head></html>",
                    "status": 200,
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 100,
                    "baseline_impr_7d": 1000,
                    "current_impr_7d": 1000,
                }
            ],
            as_of="2026-06-15",
            dry_run=True,
        )
        self.assertTrue(mcp_compat["ok"])

    # ------------------------------------------------------------------
    # N1: classify_pages / classify_ai_pages accept string numeric bounds
    # ------------------------------------------------------------------
    def test_n1_classify_pages_uses_converted_float_striking_bounds(self) -> None:
        pages = [
            {"page": "https://acme.example/guides/a", "clicks": 10, "impressions": 200, "position": 4.0},
            {"page": "https://acme.example/guides/b", "clicks": 8, "impressions": 150, "position": 15.0},
            {"page": "https://acme.example/guides/c", "clicks": 5, "impressions": 100, "position": 20.0},
        ]
        res = gsc_scoreboard.classify_pages(
            pages, striking_min_pos="4", striking_max_pos="15"  # type: ignore[arg-type]
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["track_4"]["pages_count"], 2)
        self.assertEqual(res["track_4"]["position_range"], [4.0, 15.0])

        ai_pages = [
            {"page": "https://acme.example/guides/a", "clicks": 3, "impressions": 50},
            {"page": "https://acme.example/guides/c", "clicks": 1, "impressions": 20},
        ]
        ai_res = gsc_scoreboard.classify_ai_pages(
            ai_pages,
            overall_pages=pages,
            striking_min_pos="4",  # type: ignore[arg-type]
            striking_max_pos="15",  # type: ignore[arg-type]
        )
        self.assertTrue(ai_res["ok"])
        self.assertEqual(ai_res["track_4"]["pages_count"], 1)
        self.assertEqual(ai_res["track_4"]["position_range"], [4.0, 15.0])

    # ------------------------------------------------------------------
    # N2: Expanded generativeAi position-leak field detection
    # ------------------------------------------------------------------
    def test_n2_expanded_generative_ai_position_leak_detection(self) -> None:
        leaked_keys = (
            "avg_position",
            "average_position",
            "averagePosition",
            "avgPosition",
            "pos",
            "position_delta",
            "avg_position_before",
            "avg_position_after",
            "Avg Position",
            "average-position",
        )
        for key in leaked_keys:
            with self.subTest(module="scoreboard", key=key):
                rep = gsc_scoreboard.compute_linear_curve(
                    [
                        {
                            "start_date": "2026-06-01",
                            "queries": [{"query": "oklahoma guide", "clicks": 5, "impressions": 50}],
                            "ai_pages": [{"page": "/g", "clicks": 2, "impressions": 20, key: 3.5}],
                        }
                    ],
                    brand_regex=r"\bacme\b",
                )
                self.assertEqual(rep["weeks"][0]["ai_search"]["status"], "data_error")
                self.assertTrue(rep["ai_errors"])

                tracks_ai = gsc_scoreboard.classify_ai_pages(
                    [{"page": "https://acme.example/g", "clicks": 2, "impressions": 20, key: 3.5}]
                )
                self.assertFalse(tracks_ai["ok"])
                self.assertEqual(tracks_ai["status"], "data_error")

            with self.subTest(module="gsc_delta_json", key=key):
                with self.assertRaises(ValueError):
                    gsc_delta.classify_gsc_delta(
                        [
                            {
                                "url": "https://acme.example/g",
                                "clicks_before": 10,
                                "clicks_after": 8,
                                "impressions_before": 100,
                                "impressions_after": 90,
                                key: 4.2,
                            }
                        ],
                        scope="generativeAi",
                    )

        # CSV column detection in gsc_delta
        for col_pair in (
            ("avg_position_before", "avg_position_after"),
            ("averagePosition", "avgPosition"),
            ("pos", "position_delta"),
        ):
            csv_text = (
                f"Top pages,clicks_before,clicks_after,impressions_before,impressions_after,{col_pair[0]},{col_pair[1]}\n"
                "https://acme.example/g,10,8,100,90,4.0,5.0\n"
            )
            with self.subTest(module="gsc_delta_csv", cols=col_pair):
                with self.assertRaises(ValueError):
                    gsc_delta.parse_gsc_delta_csv(csv_text, scope="generativeAi")

        # Non-position words containing 'pos' (e.g. Proposal) are NOT false-flagged
        benign_csv = (
            "Top pages,clicks_before,clicks_after,impressions_before,impressions_after,Proposal\n"
            "https://acme.example/g,10,8,100,90,yes\n"
        )
        parsed_rows, _ = gsc_delta.parse_gsc_delta_csv(benign_csv, scope="generativeAi")
        self.assertEqual(len(parsed_rows), 1)

    # ------------------------------------------------------------------
    # N9: Self-closing <title/> before real <title> & unclosed <title> flush
    # ------------------------------------------------------------------
    def test_n9_self_closing_empty_title_and_unclosed_title_close_flush(self) -> None:
        html_self_close = (
            "<html><head>"
            "<title/>"
            "<title>Real</title>"
            '<meta name="description" content="Valid description.">'
            '<link rel="canonical" href="https://acme.example/p">'
            "</head><body></body></html>"
        )
        res = watch.inspect_html(html_self_close)
        self.assertTrue(res["ok"])
        self.assertEqual(res["title"], "Real")
        self.assertTrue(res["has_title"])
        self.assertEqual(res["issues"], [])

        # Empty <title/> alone still flags missing title
        html_empty_only = (
            "<html><head>"
            "<title/>"
            '<meta name="description" content="Valid description.">'
            '<link rel="canonical" href="https://acme.example/p">'
            "</head><body></body></html>"
        )
        res_empty = watch.inspect_html(html_empty_only)
        self.assertFalse(res_empty["ok"])
        self.assertFalse(res_empty["has_title"])
        self.assertEqual(res_empty["title"], "")

        # Unclosed <title>Foo flushes cleanly on close()
        html_unclosed = (
            "<html><head>"
            '<meta name="description" content="Valid description.">'
            '<link rel="canonical" href="https://acme.example/p">'
            "<title>Foo"
        )
        res_unclosed = watch.inspect_html(html_unclosed)
        self.assertTrue(res_unclosed["ok"])
        self.assertEqual(res_unclosed["title"], "Foo")

    # ------------------------------------------------------------------
    # N10: Empty or whitespace-only t1_regex / brand_regex rejected
    # ------------------------------------------------------------------
    def test_n10_empty_and_whitespace_regex_rejected(self) -> None:
        pages = [{"page": "https://acme.example/blog", "clicks": 5, "impressions": 50, "position": 6.0}]
        weeks = [
            {
                "start_date": "2026-06-01",
                "queries": [{"query": "legal guide", "clicks": 5, "impressions": 50}],
                "pages": pages,
            }
        ]
        for bad in ("", "   ", "\t\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    gsc_scoreboard.classify_pages(pages, t1_regex=bad)
                with self.assertRaises(ValueError):
                    gsc_scoreboard.classify_ai_pages(
                        [{"page": "https://acme.example/blog", "clicks": 2, "impressions": 20}],
                        t1_regex=bad,
                    )
                with self.assertRaises(ValueError):
                    gsc_scoreboard.compute_seo_scoreboard(
                        weeks, brand_regex=r"\bacme\b", t1_regex=bad
                    )
                with self.assertRaises(ValueError):
                    gsc_scoreboard.summarize_queries(
                        [{"query": "legal guide", "clicks": 5, "impressions": 50}],
                        brand_regex=bad,
                    )

        # None remains default for t1_regex
        ok_default = gsc_scoreboard.classify_pages(pages, t1_regex=None)
        self.assertEqual(ok_default["t1_regex"], gsc_scoreboard.DEFAULT_T1_REGEX)

    # ------------------------------------------------------------------
    # N5 & N11: Playbook status table accuracy & dual-license manifests
    # ------------------------------------------------------------------
    def test_n5_playbook_and_n11_plugin_manifest_licenses(self) -> None:
        playbook = (REPO_ROOT / "docs" / "playbooks" / "post-publish-watch.md").read_text(
            encoding="utf-8"
        )
        wait_line = next(
            line for line in playbook.splitlines() if line.startswith("| `waiting_for_data` |")
        )
        err_line = next(
            line for line in playbook.splitlines() if line.startswith("| `data_error` |")
        )
        self.assertNotIn("current metrics omitted", wait_line.lower())
        self.assertIn("window_complete", wait_line)
        self.assertIn("omitted", err_line.lower())

        marketplace = json.loads(
            (REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
        )
        self.assertEqual(marketplace["metadata"]["license"], "MIT AND CC-BY-SA-3.0")
        self.assertEqual(marketplace["plugins"][0]["license"], "MIT AND CC-BY-SA-3.0")

        codex_plugin = json.loads(
            (REPO_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        self.assertEqual(codex_plugin["license"], "MIT AND CC-BY-SA-3.0")


if __name__ == "__main__":
    unittest.main()
