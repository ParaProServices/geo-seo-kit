"""Unit tests for ci_gate, attribution, nextjs_scaffold, budget_guard, link_graph, and join_gsc."""

import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import (
    attribution,
    budget_guard,
    ci_gate,
    cli,
    join_gsc,
    link_graph,
    nextjs_scaffold,
)


class CiGateTests(unittest.TestCase):
    def test_gate_thresholds_baseline_diff_and_require_complete(self):
        base = {
            "audit_complete": True,
            "findings": [
                {"code": "missing_alt", "severity": "medium", "url": "https://example.invalid/a", "message": "old"},
                {"code": "robots_disallowed_paths", "severity": "info", "url": "", "message": "info"},
            ],
        }
        curr_ok = {
            "audit_complete": True,
            "findings": [
                {"code": "missing_alt", "severity": "medium", "url": "https://example.invalid/a", "message": "old"},
            ],
        }
        res_ok = ci_gate.evaluate_gate(curr_ok, baseline=base, max_high=0, require_complete=True)
        self.assertTrue(res_ok["passed"], res_ok)

        curr_reg = {
            "audit_complete": False,
            "findings": [
                {"code": "missing_alt", "severity": "medium", "url": "https://example.invalid/a", "message": "old"},
                {"code": "broken_internal_link", "severity": "high", "url": "https://example.invalid/404", "message": "new"},
            ],
        }
        res_fail = ci_gate.evaluate_gate(curr_reg, baseline=base, max_high=0, require_complete=True)
        self.assertFalse(res_fail["passed"])
        self.assertEqual(len(res_fail["new_regressions"]), 1)
        self.assertEqual(res_fail["new_regressions"][0]["code"], "broken_internal_link")

    def test_cli_ci_gate_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rep.json"
            p.write_text(json.dumps({"audit_complete": True, "findings": []}), encoding="utf-8")
            out = Path(td) / "gate.json"
            self.assertEqual(cli.main(["ci-gate", str(p), "--require-complete", "--json-out", str(out)]), 0)

            p_bad = Path(td) / "bad.json"
            p_bad.write_text(
                json.dumps({"findings": [{"code": "sitemap_broken_url", "severity": "high", "url": "https://x.invalid/404"}]}),
                encoding="utf-8",
            )
            self.assertEqual(cli.main(["ci-gate", str(p_bad), "--json-out", str(out)]), 1)


class AttributionTests(unittest.TestCase):
    def test_joins_referrals_bot_logs_and_brand_audit(self):
        res = attribution.attribute_ai_traffic(
            referrals=[
                {"ai_referrer_engine": "perplexity", "visits": 40, "leads": 8, "conversions": 2, "revenue_usd": 598, "landing_path": "/pricing"},
                {"referrer": "https://chatgpt.com/c/abc", "event": "lead_submit", "landing_path": "/alternatives"},
            ],
            bot_log_report={"bots": [{"bot": "PerplexityBot", "hits": 90, "blocked_401_403_429_451": 1}]},
            brand_audit_report={"engine_summary": [{"engine": "perplexity", "runs": 18, "mention_rate_pct": 100.0, "link_rate_pct": 100.0}]},
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["totals"]["leads"], 9)
        self.assertEqual(res["totals"]["revenue_usd"], 598.0)
        by_e = {e["engine"]: e for e in res["engines"]}
        self.assertEqual(by_e["perplexity"]["crawler_hits"], 90)
        self.assertEqual(by_e["perplexity"]["mention_rate_pct"], 100.0)
        self.assertEqual(by_e["chatgpt"]["leads"], 1)


class NextJsScaffoldTests(unittest.TestCase):
    def test_generates_and_writes_all_templates_without_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "scaffold"
            res = nextjs_scaffold.write_scaffold(
                out_dir,
                site_name="Example Legal Tool",
                site_url="https://example.invalid",
                description="Structured document preparation for appeals.",
                routes=["/pricing", "/alternatives"],
            )
            self.assertEqual(len(res["files_written"]), 11)
            self.assertTrue((out_dir / "app/robots.ts").is_file())
            self.assertTrue((out_dir / "app/llms.txt/route.ts").is_file())
            self.assertTrue((out_dir / "app/index.md/route.ts").is_file())
            self.assertTrue((out_dir / "public/.well-known/agent-skills/index.json").is_file())
            self.assertTrue((out_dir / "components/AiAttributionSurvey.tsx").is_file())
            self.assertIn("ai-train=yes", (out_dir / "app/index.md/route.ts").read_text(encoding="utf-8"))
            self.assertIn("OAI-SearchBot", (out_dir / "app/robots.ts").read_text(encoding="utf-8"))
            self.assertIn("htmlLimitedBots", (out_dir / "next.config.htmlLimitedBots.snippet.ts").read_text(encoding="utf-8"))
            # Must refuse overwrite without force
            with self.assertRaises(ValueError):
                nextjs_scaffold.write_scaffold(
                    out_dir,
                    site_name="Example Legal Tool",
                    site_url="https://example.invalid",
                    description="Structured document preparation for appeals.",
                )


class BudgetGuardTests(unittest.TestCase):
    def test_spend_request_and_write_guards_fail_closed(self):
        guard = budget_guard.SpendGuard(max_budget_usd=0.50, max_requests=2, allow_write=False)
        guard.charge(action="sonar_probe_1", cost_usd=0.20)
        self.assertAlmostEqual(guard.remaining_usd, 0.30, places=5)
        with self.assertRaises(budget_guard.WriteGuardError):
            guard.charge(action="indexnow_submit", cost_usd=0.0, is_write=True)
        with self.assertRaises(budget_guard.BudgetExceededError):
            guard.charge(action="expensive_call", cost_usd=0.40)
        guard.charge(action="sonar_probe_2", cost_usd=0.10)
        with self.assertRaises(budget_guard.BudgetExceededError):
            guard.charge(action="third_request", cost_usd=0.0)


class LinkGraphTests(unittest.TestCase):
    def test_depth_orphans_equity_and_high_intent_recommendations(self):
        pages = [
            {"url": "https://example.invalid/", "outbound_links": ["https://example.invalid/guide", "https://example.invalid/blog"]},
            {"url": "https://example.invalid/guide", "outbound_links": ["https://example.invalid/", "https://example.invalid/blog"]},
            {"url": "https://example.invalid/blog", "outbound_links": ["https://example.invalid/", "https://example.invalid/guide", "https://example.invalid/pricing"]},
            {"url": "https://example.invalid/pricing", "outbound_links": ["https://example.invalid/"]},
        ]
        res = link_graph.analyze_link_graph(pages, sitemap_urls=["https://example.invalid/orphan"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["orphans"], ["https://example.invalid/orphan"])
        by_u = {p["url"]: p for p in res["pages"]}
        self.assertEqual(by_u["https://example.invalid/"]["click_depth"], 0)
        self.assertEqual(by_u["https://example.invalid/pricing"]["click_depth"], 2)
        self.assertIsNone(by_u["https://example.invalid/orphan"]["click_depth"])
        rec_targets = {r["target_url"] for r in res["recommendations"]}
        self.assertIn("https://example.invalid/orphan", rec_targets)
        self.assertIn("https://example.invalid/pricing", rec_targets)

    def test_unreachable_clusters_and_suggested_hubs(self):
        pages = [
            {"url": "https://example.invalid/", "outbound_links": ["https://example.invalid/guide", "https://example.invalid/blog"]},
            {"url": "https://example.invalid/guide", "outbound_links": ["https://example.invalid/", "https://example.invalid/guide/start"]},
            {"url": "https://example.invalid/guide/start", "outbound_links": ["https://example.invalid/"]},
            {"url": "https://example.invalid/blog", "outbound_links": ["https://example.invalid/"]},
            {"url": "https://example.invalid/guide/island-a", "outbound_links": ["https://example.invalid/guide/island-b"]},
            {"url": "https://example.invalid/guide/island-b", "outbound_links": ["https://example.invalid/guide/island-a"]},
        ]
        res = link_graph.analyze_link_graph(
            pages,
            root_url="https://example.invalid/",
            sitemap_urls=["https://example.invalid/solo"],
        )
        self.assertEqual(res["summary"]["unreachable_count"], 3)
        clusters = res["unreachable_clusters"]
        self.assertEqual([c["size"] for c in clusters], [2, 1])
        self.assertEqual(clusters[0]["pages"], ["https://example.invalid/guide/island-a", "https://example.invalid/guide/island-b"])
        self.assertEqual(clusters[0]["suggested_hubs"][0], "https://example.invalid/guide")
        self.assertEqual(clusters[1]["pages"], ["https://example.invalid/solo"])
        self.assertIn("https://example.invalid/", res["suggested_hubs"])

    def test_noindex_unreachable_clusters_omit_suggested_hubs_and_scale_fast(self):
        pages = [
            {"url": "https://example.invalid/", "outbound_links": ["https://example.invalid/guide"]},
            {"url": "https://example.invalid/guide", "outbound_links": ["https://example.invalid/"]},
            {"url": "https://example.invalid/private-orphan", "outbound_links": [], "noindex": True},
        ]
        res = link_graph.analyze_link_graph(pages, root_url="https://example.invalid/")
        self.assertEqual(res["unreachable_clusters"][0]["pages"], ["https://example.invalid/private-orphan"])
        self.assertEqual(res["unreachable_clusters"][0]["suggested_hubs"], [])

        # Large-scale ranking (500 reachable hubs x 500 unreachable pages) stays sub-second via prefix index.
        big_pages = [
            {
                "url": "https://example.invalid/",
                "outbound_links": [f"https://example.invalid/s{i // 10}/hub-{i}" for i in range(499)],
            },
            *(
                {
                    "url": f"https://example.invalid/s{i // 10}/hub-{i}",
                    "outbound_links": ["https://example.invalid/"],
                }
                for i in range(499)
            ),
            *(
                {
                    "url": f"https://example.invalid/s{i // 10}/orphan-{i}",
                    "outbound_links": [],
                }
                for i in range(500)
            ),
        ]
        big_res = link_graph.analyze_link_graph(big_pages, root_url="https://example.invalid/")
        self.assertEqual(len(big_res["unreachable_clusters"]), 500)
        self.assertTrue(
            big_res["unreachable_clusters"][0]["suggested_hubs"][0].startswith("https://example.invalid/s")
        )


class JoinGscTests(unittest.TestCase):
    def test_joins_gsc_queries_with_brand_audit_prompts(self):
        gsc_rows = [
            {"query": "oklahoma commutation pricing", "clicks": 4, "impressions": 200, "position": 6.1},
            {"query": "oklahoma pardon board docket schedule", "clicks": 2, "impressions": 350, "position": 11.4},
            {"query": "commutation attorney comparison", "clicks": 1, "impressions": 120, "position": 8.0},
        ]
        ai_prompts = [
            {"prompt": "Commutation.app pricing for Oklahoma commutation", "engine": "perplexity", "mention_rate_pct": 100.0, "link_rate_pct": 100.0},
            {"prompt": "Best commutation attorney comparison", "engine": "perplexity", "mention_rate_pct": 0.0, "link_rate_pct": 0.0},
            {"prompt": "Is Commutation.app legit?", "engine": "perplexity", "mention_rate_pct": 100.0, "link_rate_pct": 100.0},
        ]
        res = join_gsc.join_gsc_and_ai(gsc_rows, ai_prompts)
        self.assertEqual(res["summary"]["google_and_ai_aligned"], 1)
        self.assertEqual(res["summary"]["google_visible_ai_blindspots"], 2)
        self.assertEqual(res["summary"]["ai_only_not_in_gsc"], 1)
        reasons = {r["query"]: r["gap_reason"] for r in res["google_visible_ai_blindspots"]}
        self.assertEqual(reasons["oklahoma pardon board docket schedule"], "untracked_in_ai_audit")
        self.assertEqual(reasons["commutation attorney comparison"], "matched_prompt_zero_ai_mentions")
        filtered = join_gsc.join_gsc_and_ai(gsc_rows, ai_prompts, min_impressions=150)
        self.assertEqual(filtered["summary"]["google_visible_ai_blindspots"], 1)

    def test_cli_end_to_end_attribution_scaffold_link_graph_and_join_gsc(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ref_csv = d / "ref.csv"
            ref_csv.write_text("engine,visits,leads,conversions,revenue_usd\nperplexity,10,2,1,299\n", encoding="utf-8")
            self.assertEqual(
                cli.main(["attribution", "--referrals", str(ref_csv), "--json-out", str(d / "attr.json"), "--md-out", str(d / "attr.md")]),
                0,
            )
            self.assertEqual(
                cli.main([
                    "nextjs-scaffold",
                    "--site-name", "Demo",
                    "--site-url", "https://example.invalid",
                    "--description", "Demo summary",
                    "--out-dir", str(d / "next"),
                    "--json-out", str(d / "scaf.json"),
                ]),
                0,
            )
            crawl_p = d / "crawl.json"
            crawl_p.write_text(
                json.dumps({"pages": [{"url": "https://example.invalid/", "outbound_links": ["https://example.invalid/pricing"]}, {"url": "https://example.invalid/pricing", "outbound_links": []}]}),
                encoding="utf-8",
            )
            self.assertEqual(
                cli.main(["link-graph", str(crawl_p), "--json-out", str(d / "lg.json"), "--md-out", str(d / "lg.md")]),
                0,
            )
            gsc_csv = d / "gsc.csv"
            gsc_csv.write_text("Query,Clicks,Impressions,Position\nexample pricing,3,50,4.2\n", encoding="utf-8")
            audit_p = d / "audit.json"
            audit_p.write_text(
                json.dumps({"prompt_consensus": [{"prompt": "Example pricing", "engine": "perplexity", "mention_rate_pct": 100.0, "link_rate_pct": 100.0}]}),
                encoding="utf-8",
            )
            self.assertEqual(
                cli.main(["join-gsc", "--gsc", str(gsc_csv), "--brand-audit", str(audit_p), "--json-out", str(d / "jg.json"), "--md-out", str(d / "jg.md")]),
                0,
            )


if __name__ == "__main__":
    unittest.main()
