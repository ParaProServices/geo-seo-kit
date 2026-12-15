"""Tests for longitudinal brand-audit measurement loop (diff/trend) and Top-N impact triage (prioritize)."""

import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import cli
from parapro_aeo.brand_audit import diff_brand_audits, score_brand_audit, trend_brand_audits
from parapro_aeo.prioritize import prioritize_findings


def _make_scored(brand, mention_map, link_map=None, runs=3, drift_urls=()):
    link_map = link_map or {}
    answers = []
    for prompt, m_hits in mention_map.items():
        l_hits = link_map.get(prompt, 0)
        for i in range(runs):
            text = f"{brand} helps with Oklahoma filings." if i < m_hits else "Try checking state agencies."
            if drift_urls and i == 0:
                text += " Price is $9999."
            cited = (["https://example.org/guide"] if i < l_hits else []) + list(drift_urls if i == 0 else [])
            answers.append(
                {
                    "engine": "perplexity",
                    "prompt": prompt,
                    "answer": text,
                    "cited_urls": cited,
                }
            )
    return score_brand_audit(
        brand=brand,
        answers=answers,
        brand_hosts=["example.org"],
        expected_prices=["$499"] if drift_urls else (),
    )


class TestMeasurementLoopAndPrioritize(unittest.TestCase):
    def test_diff_verifies_lift_and_separates_single_run_noise(self):
        base = _make_scored(
            "Commutation.app",
            {"oklahoma incarceration rate": 0, "is commutation legit": 3, "noisy query": 1},
            {"oklahoma incarceration rate": 0, "is commutation legit": 0, "noisy query": 0},
            runs=3,
            drift_urls=["https://stale-dir.example/old"],
        )
        curr = _make_scored(
            "Commutation.app",
            {"oklahoma incarceration rate": 3, "is commutation legit": 3, "noisy query": 2},
            {"oklahoma incarceration rate": 3, "is commutation legit": 3, "noisy query": 0},
            runs=3,
        )
        diff = diff_brand_audits(base, curr, min_delta_pct=10.0)
        self.assertTrue(diff["ok"])
        self.assertEqual(diff["verdict"], "VERIFIED_LIFT")
        by_p = {r["prompt"]: r for r in diff["prompt_diffs"]}
        self.assertEqual(by_p["oklahoma incarceration rate"]["status"], "VERIFIED_LIFT")
        self.assertEqual(by_p["oklahoma incarceration rate"]["mention_delta_pct"], 100.0)
        self.assertEqual(by_p["is commutation legit"]["status"], "VERIFIED_LIFT")
        self.assertEqual(by_p["is commutation legit"]["link_delta_pct"], 100.0)
        # 1/3 -> 2/3 is +33.3% (<= 1-run noise floor 33.3% and inconsistent), so flagged NOISY
        self.assertEqual(by_p["noisy query"]["status"], "NOISY")
        self.assertEqual(diff["drift_target_churn"]["resolved"], ["https://stale-dir.example/old"])

    def test_diff_flags_regression_and_brand_mismatch(self):
        base = _make_scored("WritVerify.com", {"what is writverify": 3}, {"what is writverify": 3}, runs=3)
        curr = _make_scored("WritVerify.com", {"what is writverify": 0}, {"what is writverify": 0}, runs=3)
        diff = diff_brand_audits(base, curr)
        self.assertFalse(diff["ok"])
        self.assertEqual(diff["verdict"], "REGRESSED")

        other = _make_scored("PleaBench.com", {"what is pleabench": 3}, runs=3)
        with self.assertRaises(ValueError):
            diff_brand_audits(base, other)

    def test_trend_tracks_multiple_weeks_and_cli_roundtrip(self):
        w1 = _make_scored("PleaBench.com", {"what is pleabench": 0}, {"what is pleabench": 0}, runs=3)
        w2 = _make_scored("PleaBench.com", {"what is pleabench": 2}, {"what is pleabench": 0}, runs=3)
        w3 = _make_scored("PleaBench.com", {"what is pleabench": 3}, {"what is pleabench": 3}, runs=3)
        trend = trend_brand_audits(
            [{"label": "2026-W50", "report": w1}, {"label": "2026-W51", "report": w2}, {"label": "2026-W52", "report": w3}]
        )
        self.assertEqual(trend["snapshot_count"], 3)
        self.assertEqual(trend["cumulative_verdict"], "VERIFIED_LIFT")
        self.assertEqual(len(trend["step_diffs"]), 2)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snaps = d / "snaps"
            snaps.mkdir()
            (snaps / "2026-W50.json").write_text(json.dumps(w1), encoding="utf-8")
            (snaps / "2026-W51.json").write_text(json.dumps(w2), encoding="utf-8")
            (snaps / "2026-W52.json").write_text(json.dumps(w3), encoding="utf-8")
            out_diff = d / "diff.json"
            out_diff_md = d / "diff.md"
            out_diff_csv = d / "diff.csv"
            out_trend = d / "trend.json"
            self.assertEqual(
                cli.main(
                    [
                        "brand-audit",
                        "diff",
                        str(snaps / "2026-W50.json"),
                        str(snaps / "2026-W52.json"),
                        "--json-out",
                        str(out_diff),
                        "--md-out",
                        str(out_diff_md),
                        "--csv-out",
                        str(out_diff_csv),
                    ]
                ),
                0,
            )
            self.assertEqual(
                cli.main(["brand-audit", "trend", str(snaps), "--json-out", str(out_trend)]),
                0,
            )
            self.assertEqual(json.loads(out_diff.read_text(encoding="utf-8"))["verdict"], "VERIFIED_LIFT")
            self.assertIn("VERIFIED_LIFT", out_diff_md.read_text(encoding="utf-8"))
            self.assertIn("VERIFIED_LIFT", out_diff_csv.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(out_trend.read_text(encoding="utf-8"))["cumulative_verdict"], "VERIFIED_LIFT")

    def test_prioritize_ranks_top_3_across_all_four_sources(self):
        site = {
            "findings": [
                {"code": "robots_blocks_ai_crawler", "severity": "critical", "url": "https://example.org/robots.txt", "message": "Blocks OAI-SearchBot"},
                {"code": "duplicate_description", "severity": "low", "url": "https://example.org/a", "message": "Dup desc"},
                {"code": "missing_h1", "severity": "medium", "url": "https://example.org/b", "message": "No H1"},
            ]
        }
        lg = {"orphans": [{"url": "https://example.org/orphan-page"}], "deep_pages": [{"url": "https://example.org/deep", "depth": 5}]}
        gsc = {
            "google_visible_ai_blindspots": [
                {"query": "oklahoma incarceration rate", "impressions": 500, "clicks": 10, "position": 8.2},
                {"query": "tiny query", "impressions": 2, "clicks": 0, "position": 40.0},
            ]
        }
        ba = _make_scored("Example", {"best legal tool": 0}, runs=3, drift_urls=["https://bad.example/p"])

        report = prioritize_findings(site_findings=site, link_graph=lg, gsc_join=gsc, brand_audit=ba, top_n=3)
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["top_actions"]), 3)
        self.assertEqual(report["top_actions"][0]["code"], "robots_blocks_ai_crawler")
        self.assertGreater(report["deferred_count"], 0)
        # Ensure descending priority order
        scores = [a["priority_score"] for a in report["top_actions"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "site.json").write_text(json.dumps(site), encoding="utf-8")
            (d / "gsc.json").write_text(json.dumps(gsc), encoding="utf-8")
            out_p = d / "top3.json"
            out_md = d / "top3.md"
            self.assertEqual(
                cli.main(
                    [
                        "prioritize",
                        "--site-verify",
                        str(d / "site.json"),
                        "--gsc-join",
                        str(d / "gsc.json"),
                        "--top",
                        "3",
                        "--json-out",
                        str(out_p),
                        "--md-out",
                        str(out_md),
                    ]
                ),
                0,
            )
            loaded = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(len(loaded["top_actions"]), 3)
            self.assertIn("robots\\_blocks\\_ai\\_crawler", out_md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
