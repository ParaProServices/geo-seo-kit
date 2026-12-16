"""Measurement, threshold and report interoperability regressions."""

import tempfile
import unittest
from pathlib import Path

from parapro_aeo import attribution, bot_logs, brand_audit, gsc, join_gsc, link_graph, prioritize, tracker


class MeasurementTests(unittest.TestCase):
    def test_decimal_counts(self):
        row = {"query": "how much", "clicks": 2.0, "impressions": 8}
        result = gsc.mine_gsc_queries([row])["top_buyer_candidates"][0]
        self.assertEqual(result["ctr_pct"], 25.0)

    def test_missing_ctr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "queries.csv"
            path.write_bytes(b"\xef\xbb\xbfQuery,Clicks,Impressions\r\nhow much,2,8\r\n")
            report = gsc.mine_gsc_queries(gsc.load_gsc_rows(path))
            self.assertIn("| 25% |", gsc._render_mine_md(report))

    def test_spaced_query(self):
        rows = [{"query": "find  a good map for my trip"}]
        self.assertEqual(gsc.mine_gsc_queries(rows)["counts"]["long_conversational"], 1)

    def test_similarity(self):
        for threshold in (-0.1, 1.1, float("nan")):
            with self.subTest(threshold=threshold), self.assertRaises(ValueError):
                join_gsc.join_gsc_and_ai([{"query": "map"}], [{"prompt": "map"}], min_similarity=threshold)

    def test_same_prompt(self):
        prompts = [{"prompt": "map", "engine": name, "mention_rate_pct": rate}
                   for name, rate in (("demo", 0), ("reference", 100))]
        for order in (prompts, prompts[::-1]):
            result = join_gsc.join_gsc_and_ai([{"query": "map", "impressions": 10}], order)
            self.assertEqual(result["ai_only_not_in_gsc"], [])
            self.assertEqual(result["summary"]["google_and_ai_aligned"], 1)
            self.assertEqual(result["summary"]["blindspot_impressions_total"], 0)

    def test_block_threshold(self):
        blocked = ['{"user_agent":"Googlebot","status":403}'] * 125
        allowed = ['{"user_agent":"Googlebot","status":200}'] * 376
        for rows, expected in ((blocked + allowed[:-1], "error"), (blocked + allowed, "warning")):
            report = bot_logs.analyze_bot_logs(rows)
            self.assertEqual(report["silent_block_alerts"][0]["severity"], expected)

    def test_referrals_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "referrals.jsonl"
            path.write_bytes(b'\xef\xbb\xbf{"visits":1}\r\n\r\n{"visits":2}\r\n')
            self.assertEqual(attribution._load_analytics_rows(path), [{"visits": 1}, {"visits": 2}])

    def test_blocked_hits(self):
        logs = bot_logs.analyze_bot_logs(['{"user_agent":"GPTBot","status":403}'])
        report = attribution.attribute_ai_traffic(referrals=[], bot_log_report=logs)
        self.assertEqual(report["engines"][0]["crawler_blocked"], 1)

    def test_purchase(self):
        report = attribution.attribute_ai_traffic(referrals=[{"event": "purchase", "revenue_usd": 30}])
        self.assertEqual(report["totals"]["conversions"], 1)
        self.assertEqual(report["totals"]["revenue_usd"], 30)

    def test_zero_visits(self):
        report = attribution.attribute_ai_traffic(referrals=[{"visits": 0, "leads": 0}])
        self.assertEqual(report["totals"]["visits"], 0)
        self.assertFalse(report["engines"][0]["top_landing_pages"])

    def test_aliases(self):
        rows = [
            {"engine": "chatgpt", "runs": 1, "mention_rate_pct": 100, "link_rate_pct": 0},
            {"engine": "openai", "runs": 3, "mention_rate_pct": 0, "link_rate_pct": 100},
        ]
        for order in (rows, rows[::-1]):
            report = attribution.attribute_ai_traffic(referrals=[], brand_audit_report={"engine_summary": order})
            engine = report["engines"][0]
            self.assertEqual((engine["audit_runs"], engine["mention_rate_pct"], engine["link_rate_pct"]),
                             (4, 25, 75))

    def test_invalid_pages(self):
        with self.assertRaises(ValueError):
            link_graph.analyze_link_graph([{}], sitemap_urls=["/lost"])

    def test_relative_links(self):
        root = "https://example.invalid/"
        graph = link_graph.analyze_link_graph([
            {"url": root, "links": ["/guide/"]},
            {"url": root + "guide/", "links": ["pricing"]},
            {"url": root + "guide/pricing"},
        ])
        self.assertEqual(graph["summary"]["total_internal_edges"], 2)
        self.assertEqual(graph["orphans"], [])
        self.assertEqual(max(p["click_depth"] for p in graph["pages"]), 2)

    def test_deep_pages(self):
        graph = link_graph.analyze_link_graph([{"url": f"/{i}", "links": [f"/{i+1}"]} for i in range(4)])
        actions = prioritize.prioritize_findings(link_graph=graph)["top_actions"]
        self.assertIn(("excessive_click_depth", "/4", 4),
                      [(a["code"], a["target"], a["evidence"]["depth"]) for a in actions])

    def test_untracked(self):
        joined = join_gsc.join_gsc_and_ai([{"query": "map", "impressions": 10}], [])
        action = prioritize.prioritize_findings(gsc_join=joined)["top_actions"][0]
        self.assertNotIn("0%", action["why_it_matters"])
        self.assertIn("untracked", action["why_it_matters"].lower())

    def test_zero_delta(self):
        report = brand_audit.score_brand_audit(brand="Atlas", answers=[{"prompt": "p", "answer": "Atlas"}])
        diff = brand_audit.diff_brand_audits(report, report, min_delta_pct=0)
        self.assertEqual(diff["verdict"], "UNCHANGED")

    def test_price(self):
        report = brand_audit.score_brand_audit(
            brand="Atlas", answers=[{"prompt": "p", "answer": "Atlas costs $9.50"}], expected_prices=[9.5]
        )
        self.assertEqual(report["drift_findings"], [])

    def test_scalar_config(self):
        for field in ("forbidden_claims", "brand_hosts", "expected_prices"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                brand_audit.score_brand_audit(brand="Atlas", answers=[{"prompt": "p", "answer": "of"}],
                                              **{field: "foo"})

    def test_year_boundary(self):
        monday = tracker.week({"run_date_utc": "2025-12-29"})
        self.assertEqual(tracker.week({"run_date_utc": "2026-01-04"}), monday)
        self.assertEqual(tracker.week({"run_date_utc": "2026-01-05"}), monday + 7)
