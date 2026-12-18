"""Unit tests for 14-day post-publish SEO & generativeAi watch guardrail (parapro_aeo.watch)."""

from __future__ import annotations

import argparse
import contextlib
import http.server
import io
import json
import socket
import tempfile
import threading
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import network, watch

VALID_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Oklahoma Clemency Guide | Acme Legal</title>
  <meta name="description" content="Step-by-step overview of post-conviction procedures and timelines.">
  <link rel="canonical" href="https://acme.example/guides/clemency">
  <script type="application/ld+json">
    {"@context": "https://schema.org", "@type": "Article", "headline": "Oklahoma Clemency Guide"}
  </script>
</head>
<body>
  <svg viewBox="0 0 16 16"><title>Logo Icon</title></svg>
  <h1>Oklahoma Clemency Guide</h1>
</body>
</html>
"""


class InspectHtmlTests(unittest.TestCase):
    def test_happy_path_and_expected_title_case_insensitive(self) -> None:
        res = watch.inspect_html(VALID_HTML, expected_title_substring="clemency guide")
        self.assertTrue(res["ok"])
        self.assertEqual(res["title"], "Oklahoma Clemency Guide | Acme Legal")
        self.assertTrue(res["has_title"])
        self.assertTrue(res["expected_title_match"])
        self.assertTrue(res["has_meta_description"])
        self.assertEqual(res["canonical"], "https://acme.example/guides/clemency")
        self.assertTrue(res["has_canonical"])
        self.assertEqual(res["json_ld_count"], 1)
        self.assertEqual(res["valid_json_ld"], 1)
        self.assertEqual(res["invalid_json_ld"], 0)
        self.assertEqual(res["issues"], [])

    def test_svg_title_ignored_before_and_without_document_title(self) -> None:
        svg_first = (
            "<html><head>"
            "<svg><g><svg><title>Nested Icon</title></svg><title>Outer Icon</title></g></svg>"
            "<svg /><title>Real Document Title</title>"
            '<meta name="description" content="Valid description text.">'
            '<link rel="canonical" href="https://acme.example/p">'
            "</head><body></body></html>"
        )
        res = watch.inspect_html(svg_first, expected_title_substring="Real Document")
        self.assertTrue(res["ok"])
        self.assertEqual(res["title"], "Real Document Title")

        svg_only = (
            "<html><body>"
            "<svg><title>Icon Only</title></svg>"
            '<meta name="description" content="Valid description text.">'
            '<link rel="canonical" href="https://acme.example/p">'
            "</body></html>"
        )
        res_only = watch.inspect_html(svg_only)
        self.assertFalse(res_only["ok"])
        self.assertFalse(res_only["has_title"])
        self.assertEqual(res_only["title"], "")
        self.assertTrue(any("<title>" in msg for msg in res_only["issues"]))

    def test_missing_title_meta_canonical_and_expected_title_mismatch(self) -> None:
        minimal = "<html><head><title>Other Heading</title></head><body></body></html>"
        res = watch.inspect_html(minimal, expected_title_substring="Expected Brand")
        self.assertFalse(res["ok"])
        self.assertFalse(res["expected_title_match"])
        self.assertFalse(res["has_meta_description"])
        self.assertFalse(res["has_canonical"])
        self.assertEqual(len(res["issues"]), 3)

    def test_json_ld_validation_and_invalid_count(self) -> None:
        html = (
            "<html><head>"
            "<title>Guide</title>"
            '<meta name="description" content="Description">'
            '<link rel="canonical" href="https://acme.example/guide">'
            '<script type="application/ld+json; charset=utf-8">{"@type": "WebPage"}</script>'
            '<script type="application/ld+json">{invalid json</script>'
            '<script type="application/ld+json">{"a": NaN}</script>'
            '<script type="application/ld+json"></script>'
            '<script type="text/javascript">const x = {not: json};</script>'
            "</head></html>"
        )
        res = watch.inspect_html(html)
        self.assertFalse(res["ok"])
        self.assertEqual(res["json_ld_count"], 4)
        self.assertEqual(res["valid_json_ld"], 1)
        self.assertEqual(res["invalid_json_ld"], 3)
        self.assertTrue(any("Invalid JSON-LD" in msg for msg in res["issues"]))

    def test_malformed_marked_section_raises_clean_value_error(self) -> None:
        from html.parser import HTMLParser

        bad_html = "<html><body><p>hello</p><![unknown]></body></html>"
        # Live input must never leak AssertionError on any Python version.
        try:
            watch.inspect_html(bad_html)
        except ValueError as exc:
            self.assertNotIsInstance(exc, AssertionError)
            self.assertIn("Malformed", str(exc))

        # Deterministically verify the AssertionError -> ValueError guard even
        # on Python >= 3.12.12 where HTMLParser no longer raises on <![unknown]>.
        with patch.object(
            HTMLParser,
            "feed",
            side_effect=AssertionError("unknown status keyword 'unknown' in marked section"),
        ):
            with self.assertRaises(ValueError) as ctx:
                watch.inspect_html(bad_html)
        self.assertNotIsInstance(ctx.exception, AssertionError)
        self.assertIn("Malformed", str(ctx.exception))

    def test_inspect_html_rejects_non_string_inputs(self) -> None:
        with self.assertRaises(ValueError):
            watch.inspect_html(123)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            watch.inspect_html(VALID_HTML, expected_title=123)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            watch.inspect_html(VALID_HTML, expected_title_substring=123)  # type: ignore[arg-type]

    def test_m21_json_ld_rejects_scalars_and_expected_title_exact_vs_substring(self) -> None:
        for scalar in ("42", '"just a string"', "true", "null"):
            with self.subTest(scalar=scalar):
                html = (
                    "<html><head><title>Guide</title>"
                    '<meta name="description" content="Desc">'
                    '<link rel="canonical" href="https://acme.example/g">'
                    f'<script type="application/ld+json">{scalar}</script>'
                    "</head></html>"
                )
                res = watch.inspect_html(html)
                self.assertFalse(res["ok"])
                self.assertEqual(res["valid_json_ld"], 0)
                self.assertEqual(res["invalid_json_ld"], 1)

        # JSON-LD list is still valid
        list_html = (
            "<html><head><title>Oklahoma   Clemency Guide</title>"
            '<meta name="description" content="Desc">'
            '<link rel="canonical" href="https://acme.example/g">'
            '<script type="application/ld+json">[{"@type": "Article"}]</script>'
            "</head></html>"
        )
        res_list = watch.inspect_html(list_html)
        self.assertTrue(res_list["ok"])
        self.assertEqual(res_list["valid_json_ld"], 1)

        # expected_title requires exact normalized case-insensitive match
        res_partial = watch.inspect_html(list_html, expected_title="Oklahoma Clemency")
        self.assertFalse(res_partial["ok"])
        self.assertFalse(res_partial["expected_title_match"])

        res_exact = watch.inspect_html(list_html, expected_title="  oklahoma clemency   guide ")
        self.assertTrue(res_exact["ok"])
        self.assertTrue(res_exact["expected_title_match"])

        # expected_title_substring matches case-insensitively as substring
        res_sub = watch.inspect_html(list_html, expected_title_substring="clemency")
        self.assertTrue(res_sub["ok"])
        self.assertTrue(res_sub["expected_title_match"])

        # Both expected_title and expected_title_substring together
        res_both = watch.inspect_html(
            list_html,
            expected_title="Oklahoma Clemency Guide",
            expected_title_substring="nonexistent",
        )
        self.assertFalse(res_both["ok"])
        self.assertFalse(res_both["expected_title_match"])


class SsrfAndLiveFetchTests(unittest.TestCase):
    def test_ssrf_blocked_without_connecting(self) -> None:
        blocked_urls = (
            "http://127.0.0.1/",
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
            "http://[::1]/",
            "http://localhost/admin",
        )
        with (
            patch.object(socket, "getaddrinfo") as mock_dns,
            patch.object(socket, "socket") as mock_sock,
        ):
            for url in blocked_urls:
                with self.subTest(url=url):
                    res = watch.check_live_url(url)
                    self.assertFalse(res["ok"])
                    self.assertTrue(res["error"])
            mock_dns.assert_not_called()
            mock_sock.assert_not_called()

    def test_dns_rebinding_to_private_ip_blocked_before_connect(self) -> None:
        with (
            patch.object(
                socket,
                "getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))],
            ),
            patch.object(socket, "socket") as mock_sock,
        ):
            res = watch.check_live_url("https://acme.org/guide")
            self.assertFalse(res["ok"])
            self.assertIn("public", res["error"].lower())
            mock_sock.assert_not_called()

    def test_live_fetch_happy_path_and_malformed_html_surface(self) -> None:
        ok_resp = network.Response(
            url="https://acme.org/guide",
            body=VALID_HTML,
            hops=[{"url": "https://acme.org/guide", "status": 200}],
            sha256="a" * 64,
        )
        with patch.object(network, "fetch", return_value=ok_resp):
            res = watch.check_live_url(
                "https://acme.org/guide", expected_title_substring="clemency"
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], 200)
            self.assertEqual(res["valid_json_ld"], 1)

        from html.parser import HTMLParser

        bad_resp = network.Response(
            url="https://acme.org/broken",
            body="<html><body><![unknown]></body></html>",
            hops=[{"url": "https://acme.org/broken", "status": 200}],
        )
        with (
            patch.object(network, "fetch", return_value=bad_resp),
            patch.object(
                HTMLParser,
                "feed",
                side_effect=AssertionError("unknown status keyword 'unknown' in marked section"),
            ),
        ):
            res_bad = watch.check_live_url("https://acme.org/broken")
            self.assertFalse(res_bad["ok"])
            self.assertIn("Malformed", res_bad["error"])

        not_found = network.Response(
            url="https://acme.org/gone",
            body="",
            hops=[{"url": "https://acme.org/gone", "status": 404}],
        )
        with patch.object(network, "fetch", return_value=not_found):
            res_404 = watch.check_live_url("https://acme.org/gone")
            self.assertFalse(res_404["ok"])
            self.assertEqual(res_404["status"], 404)

    def test_allow_private_opt_in_and_file_scheme_still_blocked(self) -> None:
        # Even with allow_private=True, non-HTTP(S) schemes remain blocked.
        res_file = watch.check_live_url("file:///etc/passwd", allow_private=True)
        self.assertFalse(res_file["ok"])

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                payload = VALID_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt: str, *args: object) -> None:
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}/guide"
            blocked = watch.check_live_url(url, allow_private=False)
            self.assertFalse(blocked["ok"])

            allowed = watch.check_live_url(
                url, expected_title_substring="Clemency", allow_private=True
            )
            self.assertTrue(allowed["ok"])
            self.assertEqual(allowed["status"], 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


class EvaluateRegressionTests(unittest.TestCase):
    def test_three_day_lag_waiting_day_1_through_9_and_alert_on_day_10(self) -> None:
        shipped = "2026-12-01"
        # Days 1..9 after ship: finalized_days = (as_of - 3 - shipped) in [-2..6] < 7 -> waiting_for_data
        for day_offset in range(1, 10):
            as_of = date(2026, 12, 1 + day_offset).isoformat()
            with self.subTest(day_offset=day_offset, as_of=as_of):
                res = watch.evaluate_regression(
                    baseline_clicks=50,
                    current_clicks=None,
                    baseline_impressions=500,
                    current_impressions=None,
                    shipped_at=shipped,
                    as_of=as_of,
                )
                self.assertEqual(res["status"], "waiting_for_data")
                self.assertFalse(res["anomaly"])
                self.assertEqual(res["recommendation"], "waiting_for_data")
                self.assertIsNone(res["current_clicks"])

        # Day 10 after ship (2026-12-11): finalized_days == 7 -> complete window; confirmed 0 triggers rollback!
        res_day10 = watch.evaluate_regression(
            baseline_clicks=50,
            current_clicks=0,
            baseline_impressions=500,
            current_impressions=0,
            shipped_at=shipped,
            as_of="2026-12-11",
        )
        self.assertEqual(res_day10["status"], "anomaly")
        self.assertTrue(res_day10["anomaly"])
        self.assertEqual(res_day10["recommendation"], "alert_owner_for_rollback")
        self.assertEqual(res_day10["finalized_days"], 7)
        self.assertEqual(len(res_day10["alerts"]), 2)

    def test_window_complete_false_and_short_current_window_days(self) -> None:
        res_flag = watch.evaluate_regression(
            baseline_clicks=50,
            current_clicks=0,
            baseline_impressions=500,
            current_impressions=0,
            window_complete=False,
        )
        self.assertEqual(res_flag["status"], "waiting_for_data")
        self.assertFalse(res_flag["anomaly"])
        self.assertEqual(res_flag["recommendation"], "waiting_for_data")

        res_days = watch.evaluate_regression(
            baseline_clicks=50,
            current_clicks=0,
            baseline_impressions=500,
            current_impressions=0,
            current_window_days=6,
            required_window_days=7,
        )
        self.assertEqual(res_days["status"], "waiting_for_data")
        self.assertFalse(res_days["anomaly"])

    def test_missing_counts_on_complete_window_raise_value_error(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            watch.evaluate_regression(
                baseline_clicks=50,
                current_clicks=None,
                baseline_impressions=500,
                current_impressions=None,
                window_complete=True,
            )
        self.assertIn("current_clicks", str(ctx.exception))
        self.assertIn("current_impressions", str(ctx.exception))

    def test_drop_threshold_boundary_and_small_baseline_suppression(self) -> None:
        # Exactly -25.0% triggers
        res_trigger = watch.evaluate_regression(
            baseline_clicks=100,
            current_clicks=75,
            baseline_impressions=1000,
            current_impressions=1000,
            window_complete=True,
        )
        self.assertEqual(res_trigger["status"], "anomaly")
        self.assertTrue(res_trigger["anomaly"])
        self.assertEqual(res_trigger["clicks_delta_pct"], -25.0)

        # -24.9% stays ok
        res_ok = watch.evaluate_regression(
            baseline_clicks=1000,
            current_clicks=751,
            baseline_impressions=1000,
            current_impressions=751,
            window_complete=True,
        )
        self.assertEqual(res_ok["status"], "ok")
        self.assertFalse(res_ok["anomaly"])
        self.assertEqual(res_ok["clicks_delta_pct"], -24.9)
        self.assertEqual(res_ok["impressions_delta_pct"], -24.9)

        # Small baseline (<10 clicks and <100 impressions) does not false-alert even at 0
        res_small = watch.evaluate_regression(
            baseline_clicks=9,
            current_clicks=0,
            baseline_impressions=99,
            current_impressions=0,
            window_complete=True,
        )
        self.assertEqual(res_small["status"], "ok")
        self.assertFalse(res_small["anomaly"])

        # Exact min baseline (10 clicks / 100 impressions) DOES alert at 0
        res_min = watch.evaluate_regression(
            baseline_clicks=10,
            current_clicks=0,
            baseline_impressions=100,
            current_impressions=0,
            window_complete=True,
        )
        self.assertEqual(res_min["status"], "anomaly")
        self.assertTrue(res_min["anomaly"])
        self.assertEqual(len(res_min["alerts"]), 2)

    def test_strict_validation_rejects_bad_types_nan_inf_negatives_and_dates(self) -> None:
        bad_calls = [
            dict(baseline_clicks=True, current_clicks=10, baseline_impressions=100, current_impressions=100),
            dict(baseline_clicks=10, current_clicks=-1, baseline_impressions=100, current_impressions=100),
            dict(baseline_clicks=10.5, current_clicks=10, baseline_impressions=100, current_impressions=100),
            dict(baseline_clicks=float("nan"), current_clicks=10, baseline_impressions=100, current_impressions=100),
            dict(baseline_clicks=float("inf"), current_clicks=10, baseline_impressions=100, current_impressions=100),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, drop_threshold_pct=float("nan")),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, drop_threshold_pct=float("inf")),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, drop_threshold_pct=0.0),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, drop_threshold_pct=True),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, window_complete=1),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, gsc_lag_days=-1),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, required_window_days=0),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, shipped_at="2026-13-01"),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, shipped_at="not-a-date"),
            dict(baseline_clicks=10, current_clicks=10, baseline_impressions=100, current_impressions=100, as_of=datetime(2026, 12, 11)),
        ]
        for kwargs in bad_calls:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                watch.evaluate_regression(**kwargs)


class AiTrafficAndBatchTests(unittest.TestCase):
    def test_ai_not_tracked_when_omitted(self) -> None:
        report = watch.evaluate_watch_batch(
            [
                {
                    "url": "https://acme.example/guide",
                    "shipped_at": "2026-12-01",
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 105,
                    "baseline_impr_7d": 1000,
                    "current_impr_7d": 1050,
                }
            ],
            as_of="2026-12-12",
            dry_run=True,
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["items"][0]["ai_traffic_check"], {"status": "not_tracked"})
        self.assertEqual(report["items"][0]["live_check"], {"skipped": True, "reason": "dry-run"})
        self.assertEqual(report["ok_count"], 1)

    def test_ai_drop_alerts_independently_of_healthy_overall_traffic(self) -> None:
        report = watch.evaluate_watch_batch(
            [
                {
                    "url": "https://acme.example/guide",
                    "shipped_at": "2026-12-01",
                    "baseline_clicks_7d": 200,
                    "current_clicks_7d": 210,
                    "baseline_impr_7d": 2000,
                    "current_impr_7d": 2050,
                    "baseline_ai_clicks_7d": 20,
                    "current_ai_clicks_7d": 12,
                    "baseline_ai_impr_7d": 200,
                    "current_ai_impr_7d": 190,
                }
            ],
            as_of="2026-12-12",
            dry_run=True,
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["anomaly_count"], 1)
        self.assertEqual(report["ai_anomaly_count"], 1)
        item = report["items"][0]
        self.assertEqual(item["traffic_check"]["status"], "ok")
        self.assertEqual(item["ai_traffic_check"]["status"], "anomaly")
        self.assertEqual(item["ai_traffic_check"]["recommendation"], "alert_owner_for_rollback")
        self.assertEqual(
            item["ai_traffic_check"]["alerts"],
            ["AI clicks dropped -40.0% (20 -> 12)"],
        )
        self.assertEqual(item["alerts"], ["AI clicks dropped -40.0% (20 -> 12)"])

    def test_gsc_error_traffic_ok_false_and_ai_gsc_error_fail_top_level_ok(self) -> None:
        items = [
            {
                "url": "https://acme.example/p1",
                "shipped_at": "2026-12-09",  # Even inside lag window, explicit error must not be masked
                "gsc_error": "GSC API 503 Service Unavailable",
            },
            {
                "url": "https://acme.example/p2",
                "shipped_at": "2026-12-01",
                "traffic_ok": False,
            },
            {
                "url": "https://acme.example/p3",
                "shipped_at": "2026-12-01",
                "baseline_clicks_7d": 50,
                "current_clicks_7d": 55,
                "baseline_impr_7d": 500,
                "current_impr_7d": 520,
                "ai_gsc_error": "scope=generativeAi quota exceeded",
            },
        ]
        report = watch.evaluate_watch_batch(items, as_of="2026-12-12", dry_run=True)
        self.assertFalse(report["ok"])
        self.assertEqual(report["data_error_count"], 3)
        self.assertEqual(report["ai_data_error_count"], 1)
        self.assertEqual(report["items"][0]["traffic_check"]["status"], "data_error")
        self.assertEqual(report["items"][1]["traffic_check"]["status"], "data_error")
        self.assertEqual(report["items"][2]["traffic_check"]["status"], "ok")
        self.assertEqual(report["items"][2]["ai_traffic_check"]["status"], "data_error")

    def test_missing_counts_and_ai_field_renaming_on_complete_window(self) -> None:
        report = watch.evaluate_watch_batch(
            [
                {
                    "url": "https://acme.example/p1",
                    "window_complete": True,
                    "baseline_clicks_7d": 50,
                    "current_clicks_7d": 50,
                    "baseline_impr_7d": 500,
                    "current_impr_7d": 500,
                    "baseline_ai_clicks_7d": 20,
                    "baseline_ai_impr_7d": 200,
                    # current_ai_clicks_7d and current_ai_impr_7d omitted!
                },
                {
                    "url": "https://acme.example/p2",
                    "window_complete": True,
                    "baseline_clicks_7d": 50,
                    "baseline_impr_7d": 500,
                    # current_clicks_7d and current_impr_7d omitted!
                },
            ],
            as_of="2026-12-12",
            dry_run=True,
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["data_error_count"], 2)
        self.assertEqual(report["ai_data_error_count"], 1)

        ai_err = report["items"][0]["ai_traffic_check"]
        self.assertEqual(ai_err["status"], "data_error")
        self.assertEqual(ai_err["recommendation"], "investigate_data_source")
        self.assertIn("current_ai_clicks_7d", ai_err["error"])
        self.assertIn("current_ai_impr_7d", ai_err["error"])
        self.assertNotIn("current_clicks,", ai_err["error"])

        overall_err = report["items"][1]["traffic_check"]
        self.assertEqual(overall_err["status"], "data_error")
        self.assertEqual(overall_err["recommendation"], "investigate_data_source")
        self.assertIn("current_clicks", overall_err["error"])

    def test_dry_run_skips_live_http_completely(self) -> None:
        with patch.object(network, "fetch") as mock_fetch:
            report = watch.evaluate_watch_batch(
                [
                    {
                        "url": "http://127.0.0.1/would-fail-if-fetched",
                        "shipped_at": "2026-12-10",
                    }
                ],
                as_of="2026-12-12",
                dry_run=True,
            )
            mock_fetch.assert_not_called()
        self.assertTrue(report["ok"])
        self.assertEqual(report["waiting_count"], 1)
        self.assertEqual(report["live_issue_count"], 0)
        self.assertEqual(report["items"][0]["live_check"], {"skipped": True, "reason": "dry-run"})

    def test_b03_publish_date_aliases_conflict_and_extreme_dates(self) -> None:
        base = {
            "url": "https://acme.example/new-post",
            "baseline_clicks_7d": 100,
            "current_clicks_7d": 0,
            "baseline_impr_7d": 1000,
            "current_impr_7d": 0,
        }
        # published_at and published_date both engage the lag guard
        for key in ("published_at", "published_date", "shipped_at"):
            with self.subTest(date_key=key):
                rep = watch.evaluate_watch_batch(
                    [{**base, key: "2026-06-14"}],
                    as_of="2026-06-15",
                    dry_run=True,
                )
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["items"][0]["status"], "waiting_for_data")
                self.assertEqual(rep["items"][0]["shipped_at"], "2026-06-14")

        # Conflicting publication dates -> data_error (and ValueError on direct call)
        conflict = watch.evaluate_watch_batch(
            [{**base, "shipped_at": "2026-06-01", "published_at": "2026-06-02"}],
            as_of="2026-06-15",
            dry_run=True,
        )
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["items"][0]["status"], "data_error")
        self.assertIn("Conflicting", conflict["items"][0]["traffic_check"]["error"])

        with self.assertRaises(ValueError):
            watch.evaluate_regression(
                100, 0, 1000, 0, shipped_at="2026-06-01", published_at="2026-06-02", as_of="2026-06-15"
            )

        # Extreme dates never raise OverflowError
        far_future = watch.evaluate_watch_batch(
            [{**base, "published_at": "9999-12-31"}],
            as_of="2026-06-15",
            dry_run=True,
        )
        self.assertEqual(far_future["items"][0]["status"], "waiting_for_data")

        with self.assertRaises(ValueError):
            watch.evaluate_regression(
                100, 0, 1000, 0, published_at="2026-06-01", as_of="0001-01-01", gsc_lag_days=3
            )

    def test_m17_watch_count_window_lag_bounds_and_overflow_rejection(self) -> None:
        # 10**400 count must raise ValueError, never return inf or OverflowError
        for kwargs in (
            dict(baseline_clicks=1, current_clicks=10**400, baseline_impressions=1, current_impressions=1),
            dict(baseline_clicks=10**15 + 1, current_clicks=1, baseline_impressions=1, current_impressions=1),
            dict(baseline_clicks=1, current_clicks=1, baseline_impressions=1, current_impressions=1, required_window_days=366),
            dict(baseline_clicks=1, current_clicks=1, baseline_impressions=1, current_impressions=1, gsc_lag_days=31),
            dict(baseline_clicks=1, current_clicks=1, baseline_impressions=1, current_impressions=1, drop_threshold_pct=10**400),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                watch.evaluate_regression(**kwargs)

        with self.assertRaises(ValueError):
            watch.evaluate_watch_batch([], window_days=366, dry_run=True)
        with self.assertRaises(ValueError):
            watch.evaluate_watch_batch([], gsc_lag_days=31, dry_run=True)

    def test_m20_watch_impressions_aliases_and_boolean_false_error_flags(self) -> None:
        item = {
            "url": "https://acme.example/guide",
            "shipped_at": "2026-06-01",
            "gsc_error": False,
            "traffic_error": False,
            "ai_gsc_error": False,
            "ai_traffic_error": False,
            "baseline_clicks_7d": 100,
            "current_clicks_7d": 100,
            "baseline_impressions_7d": 1000,
            "current_impressions_7d": 1000,
            "baseline_ai_clicks_7d": 20,
            "current_ai_clicks_7d": 10,
            "baseline_ai_impressions_7d": 200,
            "current_ai_impressions_7d": 200,
        }
        rep = watch.evaluate_watch_batch([item], as_of="2026-06-15", dry_run=True)
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["items"][0]["traffic_check"]["status"], "ok")
        self.assertEqual(rep["items"][0]["ai_traffic_check"]["status"], "anomaly")
        self.assertEqual(rep["ai_anomaly_count"], 1)

        # AI tracking detected even when ONLY *_ai_impressions_7d is present (missing clicks -> data_error)
        ai_impr_only = {
            "url": "https://acme.example/guide2",
            "shipped_at": "2026-06-01",
            "baseline_clicks_7d": 100,
            "current_clicks_7d": 100,
            "baseline_impr_7d": 1000,
            "current_impr_7d": 1000,
            "baseline_ai_impressions_7d": 200,
        }
        rep2 = watch.evaluate_watch_batch([ai_impr_only], as_of="2026-06-15", dry_run=True)
        self.assertFalse(rep2["ok"])
        self.assertEqual(rep2["items"][0]["ai_traffic_check"]["status"], "data_error")

        # gsc_ok=False and ai_gsc_ok=False remain data_error
        rep3 = watch.evaluate_watch_batch(
            [
                {"url": "https://acme.example/a", "gsc_ok": False},
                {
                    "url": "https://acme.example/b",
                    "shipped_at": "2026-06-01",
                    "baseline_clicks_7d": 50,
                    "current_clicks_7d": 50,
                    "baseline_impr_7d": 500,
                    "current_impr_7d": 500,
                    "ai_gsc_ok": False,
                },
            ],
            as_of="2026-06-15",
            dry_run=True,
        )
        self.assertEqual(rep3["items"][0]["traffic_check"]["status"], "data_error")
        self.assertEqual(rep3["items"][1]["ai_traffic_check"]["status"], "data_error")


class WatchCliTests(unittest.TestCase):
    def test_add_subparser_and_cmd_watch_json_pass_and_alert(self) -> None:
        parser = argparse.ArgumentParser(prog="geo-seo")
        subparsers = parser.add_subparsers(dest="command", required=True)
        watch.add_subparser(subparsers)

        with tempfile.TemporaryDirectory() as tmp:
            baseline_ok = Path(tmp) / "baseline_ok.json"
            baseline_ok.write_text(
                json.dumps(
                    {
                        "items": [
                            {
                                "url": "https://acme.example/guide",
                                "shipped_at": "2026-12-01",
                                "baseline_clicks_7d": 100,
                                "current_clicks_7d": 95,
                                "baseline_impr_7d": 1000,
                                "current_impr_7d": 980,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            json_out = Path(tmp) / "report.json"
            md_out = Path(tmp) / "report.md"

            args = parser.parse_args(
                [
                    "watch",
                    "--baseline",
                    str(baseline_ok),
                    "--dry-run",
                    "--as-of",
                    "2026-12-12",
                    "--drop-threshold",
                    "25",
                    "--window-days",
                    "7",
                    "--gsc-lag-days",
                    "3",
                    "--json",
                    "--json-out",
                    str(json_out),
                    "--md-out",
                    str(md_out),
                ]
            )
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = watch.cmd_watch(args)
            self.assertEqual(rc, 0)
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["as_of"], "2026-12-12")
            self.assertTrue(json_out.exists())
            self.assertTrue(md_out.exists())
            self.assertIn("PASS", md_out.read_text(encoding="utf-8"))

            baseline_alert = Path(tmp) / "baseline_alert.json"
            baseline_alert.write_text(
                json.dumps(
                    [
                        {
                            "url": "https://acme.example/guide",
                            "shipped_at": "2026-12-01",
                            "baseline_clicks_7d": 100,
                            "current_clicks_7d": 50,
                            "baseline_impr_7d": 1000,
                            "current_impr_7d": 900,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            args_alert = parser.parse_args(
                [
                    "watch",
                    "--baseline",
                    str(baseline_alert),
                    "--dry-run",
                    "--as-of",
                    "2026-12-12",
                    "--json",
                ]
            )
            stdout_alert = io.StringIO()
            with contextlib.redirect_stdout(stdout_alert):
                rc_alert = watch.cmd_watch(args_alert)
            self.assertEqual(rc_alert, 1)
            payload_alert = json.loads(stdout_alert.getvalue())
            self.assertFalse(payload_alert["ok"])
            self.assertEqual(payload_alert["anomaly_count"], 1)


if __name__ == "__main__":
    unittest.main()
