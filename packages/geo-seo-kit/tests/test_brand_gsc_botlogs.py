"""Unit tests for brand-audit, gsc, and bot-logs commands."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import bot_logs, brand_audit, cli


class BrandAuditTests(unittest.TestCase):
    def test_generate_prompts_dedupes_competitors_and_counts_runs(self):
        res = brand_audit.generate_prompts(
            "AtlasLegal",
            competitors=["WestLawMock", "westlawmock", "DIY Forms"],
            problem="citation verification",
            runs=4,
        )
        self.assertEqual(res["brand"], "AtlasLegal")
        self.assertEqual(res["runs_per_prompt"], 4)
        self.assertEqual(len(res["prompts"]), 6)
        self.assertEqual(res["total_calls_per_engine"], 24)
        cats = [p["category"] for p in res["prompts"]]
        self.assertEqual(
            cats,
            ["identity", "legitimacy", "pricing", "comparison", "comparison", "recommendation"],
        )

    def test_score_brand_audit_consensus_drift_and_correction_targets(self):
        answers = [
            {
                "engine": "perplexity",
                "prompt": "What is AtlasLegal?",
                "answer": "AtlasLegal is an Oklahoma legal document tool priced at $499.",
                "cited_urls": ["https://atlaslegal.invalid/pricing"],
            },
            {
                "engine": "perplexity",
                "prompt": "What is AtlasLegal?",
                "answer": "AtlasLegal is a law firm charging $9999 for filing.",
                "cited_urls": ["https://wrongdir.invalid/atlas"],
            },
            {
                "engine": "chatgpt",
                "prompt": "Is AtlasLegal legit?",
                "answer": "Yes, AtlasLegal helps prepare legal documents transparently.",
                "cited_urls": ["https://www.atlaslegal.invalid/about"],
            },
        ]
        report = brand_audit.score_brand_audit(
            brand="AtlasLegal",
            answers=answers,
            brand_hosts=["atlaslegal.invalid"],
            canonical_boilerplate="AtlasLegal is an Oklahoma legal document tool",
            expected_prices=["$499"],
            forbidden_claims=["is a law firm"],
        )
        self.assertEqual(report["total_runs"], 3)
        self.assertEqual(len(report["drift_findings"]), 1)
        self.assertEqual(
            report["correction_targets"][0]["url"], "https://wrongdir.invalid/atlas"
        )
        by_eng = {r["engine"]: r for r in report["engine_summary"]}
        self.assertEqual(by_eng["perplexity"]["link_rate_pct"], 50.0)
        self.assertEqual(by_eng["chatgpt"]["link_rate_pct"], 100.0)

    def test_cli_brand_audit_prompts_and_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompts_out = root / "prompts.json"
            rc = cli.main(
                [
                    "brand-audit",
                    "prompts",
                    "--brand",
                    "AtlasLegal",
                    "--competitor",
                    "RivalCo",
                    "--problem",
                    "appeals research",
                    "--runs",
                    "3",
                    "--json-out",
                    str(prompts_out),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(prompts_out.read_text("utf-8"))["prompts"]), 5)

            answers_in = root / "answers.json"
            answers_in.write_text(
                json.dumps(
                    {
                        "brand": "AtlasLegal",
                        "brand_hosts": ["atlaslegal.invalid"],
                        "expected_prices": ["$299"],
                        "answers": [
                            {
                                "engine": "perplexity",
                                "prompt": "AtlasLegal pricing",
                                "answer": "AtlasLegal costs $299.",
                                "cited_urls": ["https://atlaslegal.invalid/pricing"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            score_json = root / "score.json"
            score_md = root / "score.md"
            score_csv = root / "score.csv"
            rc2 = cli.main(
                [
                    "brand-audit",
                    "score",
                    str(answers_in),
                    "--json-out",
                    str(score_json),
                    "--md-out",
                    str(score_md),
                    "--csv-out",
                    str(score_csv),
                ]
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(score_json.read_text("utf-8"))["drift_findings"], [])
            self.assertIn("# Brand Audit Consensus Report", score_md.read_text("utf-8"))
            with score_csv.open(encoding="utf-8") as fh:
                self.assertTrue(list(csv.DictReader(fh)))


class GscToolsTests(unittest.TestCase):
    def test_mine_gsc_queries_exact_regexes_and_archive_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "queries.csv"
            csv_path.write_text(
                "Query,Clicks,Impressions,CTR,Position\n"
                "how long does an oklahoma commutation take to process,3,120,2.5%,6.2\n"
                "what is a commutation hearing,1,45,2.2%,12.0\n"
                "oklahoma commutation,2,200,1.0%,18.0\n",
                encoding="utf-8",
            )
            out_json = root / "mined.json"
            out_md = root / "mined.md"
            out_csv = root / "mined.csv"
            rc = cli.main(
                [
                    "gsc",
                    "mine",
                    str(csv_path),
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--csv-out",
                    str(out_csv),
                ]
            )
            self.assertEqual(rc, 0)
            mined = json.loads(out_json.read_text("utf-8"))
            self.assertEqual(mined["counts"]["long_conversational"], 1)
            self.assertEqual(mined["counts"]["question_prefix"], 2)
            self.assertEqual(mined["counts"]["unique_matched"], 2)
            self.assertEqual(
                mined["top_buyer_candidates"][0]["query"],
                "how long does an oklahoma commutation take to process",
            )

            archive_path = root / "archive.json"
            rc_a1 = cli.main(
                [
                    "gsc",
                    "archive",
                    str(csv_path),
                    "--archive",
                    str(archive_path),
                    "--site",
                    "https://atlaslegal.invalid",
                    "--date",
                    "2026-12-14",
                ]
            )
            self.assertEqual(rc_a1, 0)
            rc_a2 = cli.main(
                [
                    "gsc",
                    "archive",
                    str(csv_path),
                    "--archive",
                    str(archive_path),
                    "--site",
                    "https://atlaslegal.invalid",
                    "--date",
                    "2026-12-14",
                ]
            )
            self.assertEqual(rc_a2, 0)
            arch = json.loads(archive_path.read_text("utf-8"))
            self.assertEqual(arch["total_records"], 3)
            self.assertEqual(arch["snapshots"], ["2026-12-14"])


class BotLogsTests(unittest.TestCase):
    def test_analyze_combined_and_jsonl_logs_and_silent_block_exit(self):
        sample = [
            '192.0.2.1 - - [14/Dec/2026:10:00:00 +0000] "GET /pricing HTTP/1.1" 200 1234 "-" "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0"',
            '192.0.2.2 - - [14/Dec/2026:10:01:00 +0000] "GET /llms.txt HTTP/1.1" 403 120 "-" "Mozilla/5.0 (compatible; OAI-SearchBot/1.0)"',
            json.dumps({"requestPath": "/research?utm_source=x", "statusCode": 200, "requestUserAgent": "PerplexityBot/1.0"}),
            json.dumps({"requestPath": "/", "statusCode": 200, "requestUserAgent": "Mozilla/5.0 Chrome/120.0"}),
            json.dumps({"requestPath": "/about", "statusCode": 403, "requestUserAgent": "Bytespider"}),
        ]
        report = bot_logs.analyze_bot_logs(sample)
        self.assertEqual(report["parsed_lines"], 5)
        self.assertEqual(report["ai_search_bot_hits"], 4)
        # Bytespider 403 is intentional, NOT a discovery-critical silent block alert!
        self.assertEqual(len(report["silent_block_alerts"]), 1)
        self.assertEqual(report["silent_block_alerts"][0]["bot"], "OAI-SearchBot")
        self.assertEqual(report["silent_block_alerts"][0]["severity"], "error")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_file = root / "access.log"
            log_file.write_text("\n".join(sample) + "\n", encoding="utf-8")
            out_json = root / "bots.json"
            out_md = root / "bots.md"
            out_csv = root / "bots.csv"
            rc = cli.main(
                [
                    "bot-logs",
                    str(log_file),
                    "--fail-on-block",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--csv-out",
                    str(out_csv),
                ]
            )
            self.assertEqual(rc, 1)
            self.assertIn("Silent Block Alerts", out_md.read_text("utf-8"))
            with out_csv.open(encoding="utf-8") as fh:
                self.assertTrue(list(csv.DictReader(fh)))

    def test_emerging_ai_crawlers_detected_without_collision(self):
        crawlers = [
            ("Claude-User", "Mozilla/5.0 (compatible; Claude-User/1.0; +Claude-User@anthropic.com)"),
            ("Claude-Code", "Claude-Code/2.1 (+https://claude.ai)"),
            ("Meta-ExternalFetcher", "meta-externalfetcher/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)"),
            ("YouBot", "Mozilla/5.0 (compatible; YouBot/1.0; +https://about.you.com/youbot/)"),
            ("DuckAssistBot", "DuckAssistBot/1.0 (+https://duckduckgo.com/duckassistbot)"),
            ("Google-NotebookLM", "Google-NotebookLM/1.0"),
            ("Amazonbot", "Mozilla/5.0 (compatible; Amazonbot/0.1; +https://developer.amazon.com/support/amazonbot)"),
            ("DeepSeek", "DeepSeekBot/1.0 (+https://deepseek.com)"),
            ("ExaSearchBot", "ExaSearchBot/1.0 (+https://exa.ai)"),
            ("ShapBot", "ShapBot/1.0"),
        ]
        lines = [
            json.dumps({"path": f"/doc/{idx}", "status": 200, "user_agent": ua, "asn": 13335, "ip": f"198.51.100.{idx + 1}"})
            for idx, (_, ua) in enumerate(crawlers)
        ]
        report = bot_logs.analyze_bot_logs(lines)
        self.assertEqual(report["ai_search_bot_hits"], len(crawlers))
        self.assertFalse(report["spoofed_ai_ua_detected"])
        detected = {b["bot"]: b for b in report["bots"]}
        for expected_name, _ in crawlers:
            self.assertIn(expected_name, detected)
            self.assertEqual(detected[expected_name]["hits"], 1)
            self.assertEqual(detected[expected_name]["top_asns"], [{"asn": "AS13335", "hits": 1}])
            self.assertEqual(detected[expected_name]["unique_ips"], 1)

    def test_spoofed_chrome58_disguised_browser_and_cf_bot_category_warnings(self):
        lines = [
            # Ramp finding: DeepSeek spoofs Chrome/58
            json.dumps(
                {
                    "path": "/pricing",
                    "status": 200,
                    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/58.0.3029.110 Safari/537.36",
                    "asn": 45090,
                    "ip": "203.0.113.10",
                    "bot_score": 12,
                }
            ),
            # Disguised browser UA with low bot_score=0
            json.dumps(
                {
                    "path": "/guide",
                    "status": 200,
                    "user_agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                    "asn": "as14618",
                    "ip": "203.0.113.11",
                    "bot_score": 0,
                }
            ),
            # Cloudflare AI Search present without AI Assistants
            json.dumps(
                {
                    "path": "/docs",
                    "status": 200,
                    "user_agent": "OAI-SearchBot/1.0",
                    "asn": "AS16509",
                    "ip": "203.0.113.12",
                    "cf_bot_category": "AI Search",
                }
            ),
            # Clean human browser — must NOT be flagged
            json.dumps(
                {
                    "path": "/",
                    "status": 200,
                    "user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                    "bot_score": 95,
                    "accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                }
            ),
        ]
        report = bot_logs.analyze_bot_logs(lines)
        self.assertTrue(report["spoofed_ai_ua_detected"])
        spoof = report["spoofed_ua_summary"]
        self.assertEqual(spoof["total_hits"], 2)
        self.assertEqual(spoof["chrome_58_hits"], 1)
        self.assertEqual(spoof["disguised_browser_hits"], 2)
        self.assertEqual(spoof["reasons"]["chrome_58_spoofed_ua"], 1)
        self.assertEqual(spoof["reasons"]["low_bot_score_browser_ua"], 2)
        self.assertEqual(
            {a["asn"] for a in spoof["top_asns"]},
            {"AS45090", "AS14618"},
        )
        self.assertEqual(
            {i["ip"] for i in spoof["top_ips"]},
            {"203.0.113.10", "203.0.113.11"},
        )
        warn_codes = {w["code"] for w in report["warnings"]}
        self.assertIn("spoofed_ai_ua_detected", warn_codes)
        self.assertIn("cf_bot_category_missing_ai_assistants", warn_codes)
        self.assertEqual(len(report["cf_bot_category_warnings"]), 1)

        # Adding an AI Assistants line clears the missing-AI-Assistants CF warning
        lines_with_assistants = [
            *lines,
            json.dumps(
                {
                    "path": "/docs",
                    "status": 200,
                    "user_agent": "Claude-User/1.0",
                    "cf_bot_category": "AI Assistants",
                }
            ),
        ]
        report_both = bot_logs.analyze_bot_logs(lines_with_assistants)
        self.assertEqual(report_both["cf_bot_category_warnings"], [])
        self.assertEqual(report_both["cf_bot_category_breakdown"]["AI Search"], 1)
        self.assertEqual(report_both["cf_bot_category_breakdown"]["AI Assistants"], 1)

    def test_explicit_markdown_accept_vs_wildcard_breakdown(self):
        lines = [
            # Claude-Code: 2 explicit text/markdown, 3 wildcard_only (including q=0 rejection), 1 other_with_wildcard
            json.dumps({"path": "/a", "status": 200, "user_agent": "Claude-Code/1.0", "accept": "text/markdown"}),
            json.dumps(
                {
                    "path": "/b",
                    "status": 200,
                    "user_agent": "Claude-Code/1.0",
                    "headers": {"Accept": "text/markdown, text/html;q=0.9, */*;q=0.8"},
                }
            ),
            json.dumps({"path": "/c", "status": 200, "user_agent": "Claude-Code/1.0", "accept": "*/*"}),
            json.dumps({"path": "/d", "status": 200, "user_agent": "Claude-Code/1.0", "accept": "*/*"}),
            json.dumps(
                {"path": "/e", "status": 200, "user_agent": "Claude-Code/1.0", "accept": "text/markdown;q=0, */*"}
            ),
            json.dumps(
                {"path": "/f", "status": 200, "user_agent": "Claude-Code/1.0", "accept": "text/html, */*;q=0.8"}
            ),
            # GPTBot: strictly */* wildcard — must report 0% explicit markdown!
            json.dumps({"path": "/a", "status": 200, "user_agent": "GPTBot/1.0", "accept": "*/*"}),
            json.dumps({"path": "/b", "status": 200, "user_agent": "GPTBot/1.0", "accept": "text/*"}),
        ]
        report = bot_logs.analyze_bot_logs(lines)
        by_bot = {b["bot"]: b for b in report["bots"]}

        cc = by_bot["Claude-Code"]
        self.assertEqual(cc["hits"], 6)
        self.assertEqual(cc["explicit_markdown_requests"], 2)
        self.assertEqual(cc["explicit_markdown_rate_pct"], 33.3)
        self.assertEqual(cc["wildcard_only_requests"], 3)
        self.assertEqual(cc["wildcard_accept_requests"], 4)
        self.assertEqual(cc["accept_breakdown"]["other_with_wildcard"], 1)

        gpt = by_bot["GPTBot"]
        self.assertEqual(gpt["hits"], 2)
        self.assertEqual(gpt["explicit_markdown_requests"], 0)
        self.assertEqual(gpt["explicit_markdown_rate_pct"], 0.0)
        self.assertEqual(gpt["wildcard_only_requests"], 2)
        self.assertEqual(gpt["wildcard_accept_requests"], 2)

        acc_sum = report["accept_negotiation_summary"]
        self.assertTrue(acc_sum["wildcard_excluded_from_markdown_rate"])
        self.assertEqual(acc_sum["explicit_markdown_requests"], 2)
        self.assertEqual(acc_sum["explicit_markdown_rate_pct"], 25.0)
        self.assertEqual(acc_sum["wildcard_accept_requests"], 6)
        self.assertIn(".md", acc_sum["guidance"])
        self.assertIn("rel=\"alternate\"", acc_sum["guidance"])
        self.assertIn("/llms.txt", acc_sum["guidance"])

        # Verify Markdown and CSV rendering include the new columns
        md_text = bot_logs._render_md(report)
        self.assertIn("Explicit MD (`text/markdown`)", md_text)
        csv_rows = list(csv.DictReader(bot_logs._render_csv(report).splitlines()))
        self.assertIn("explicit_markdown_requests", csv_rows[0])
        self.assertIn("explicit_markdown_rate_pct", csv_rows[0])
        self.assertIn("wildcard_accept_requests", csv_rows[0])

    def test_backward_compat_omits_sitemap_coverage_when_not_passed(self):
        lines = [
            json.dumps({"path": "/pricing", "status": 200, "user_agent": "OAI-SearchBot/1.0"}),
        ]
        report = bot_logs.analyze_bot_logs(lines)
        self.assertNotIn("sitemap_coverage", report)
        md_text = bot_logs.render_bot_logs_markdown(report)
        self.assertNotIn("## Sitemap AI Bot Coverage", md_text)

    def test_load_sitemap_urls_and_coverage_diff_2xx_vs_error_only_vs_unread(self):
        sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://atlaslegal.invalid/</loc></url>
          <url><loc>https://atlaslegal.invalid/pricing/</loc></url>
          <url><loc>https://atlaslegal.invalid/pricing?utm_source=dup</loc></url>
          <url><loc>https://atlaslegal.invalid/guides/oklahoma-commutation</loc></url>
          <url><loc>https://atlaslegal.invalid/private-beta</loc></url>
          <url><loc>https://atlaslegal.invalid/unread-page/</loc></url>
        </urlset>
        """
        urls = bot_logs.load_sitemap_urls(sitemap_xml)
        self.assertEqual(
            urls,
            [
                "https://atlaslegal.invalid/",
                "https://atlaslegal.invalid/pricing/",
                "https://atlaslegal.invalid/guides/oklahoma-commutation",
                "https://atlaslegal.invalid/private-beta",
                "https://atlaslegal.invalid/unread-page/",
            ],
        )
        self.assertEqual(
            bot_logs.load_sitemap_urls(sitemap_xml, normalize_paths=True),
            ["/", "/pricing", "/guides/oklahoma-commutation", "/private-beta", "/unread-page"],
        )

        # Reject DOCTYPE/ENTITY XML injection
        with self.assertRaises(ValueError):
            bot_logs.load_sitemap_urls('<!DOCTYPE foo><urlset><url><loc>https://atlaslegal.invalid/</loc></url></urlset>')
        with self.assertRaises(ValueError):
            bot_logs.load_sitemap_urls("<sitemapindex><sitemap><loc>https://atlaslegal.invalid/s1.xml</loc></sitemap></sitemapindex>")

        log_lines = [
            # Root crawled with 200 by OAI-SearchBot and PerplexityBot
            json.dumps({"path": "/", "status": 200, "user_agent": "OAI-SearchBot/1.0"}),
            json.dumps({"path": "/?ref=ai", "status": 200, "user_agent": "PerplexityBot/1.0"}),
            # /pricing crawled without trailing slash & with query -> matches /pricing/
            json.dumps({"path": "/pricing?utm_source=chatgpt", "status": 200, "user_agent": "OAI-SearchBot/1.0"}),
            # /guides/oklahoma-commutation got 403 then 200 -> counts as crawled (NOT error-only!)
            json.dumps({"path": "/guides/oklahoma-commutation/", "status": 403, "user_agent": "Claude-SearchBot/1.0"}),
            json.dumps({"path": "/guides/oklahoma-commutation", "status": 200, "user_agent": "Claude-SearchBot/1.0"}),
            # /private-beta ONLY got 403 and 500 -> error_only_by_ai_bots (NOT unread, NOT crawled 2xx!)
            json.dumps({"path": "/private-beta", "status": 403, "user_agent": "OAI-SearchBot/1.0"}),
            json.dumps({"path": "/private-beta/", "status": 500, "user_agent": "PerplexityBot/1.0"}),
            # Human browser hitting /unread-page/ must NOT count as an AI bot hit
            json.dumps({"path": "/unread-page/", "status": 200, "user_agent": "Mozilla/5.0 Chrome/126.0"}),
        ]

        report = bot_logs.analyze_bot_logs(log_lines, sitemap_urls=urls)
        cov = report["sitemap_coverage"]
        self.assertEqual(cov["sitemap_total_urls"], 5)
        self.assertEqual(cov["crawled_by_any_ai_bot_count"], 3)
        self.assertEqual(cov["coverage_pct"], 60.0)
        self.assertEqual(cov["unread_by_ai_bots"], ["https://atlaslegal.invalid/unread-page/"])
        self.assertEqual(cov["error_only_by_ai_bots"], ["https://atlaslegal.invalid/private-beta"])

        per_bot = {row["bot"]: row for row in cov["per_bot_coverage"]}
        self.assertEqual(per_bot["OAI-SearchBot"]["crawled_urls"], 2)
        self.assertEqual(per_bot["OAI-SearchBot"]["attempted_urls"], 3)
        self.assertEqual(per_bot["OAI-SearchBot"]["error_only_urls"], 1)
        self.assertEqual(per_bot["OAI-SearchBot"]["coverage_pct"], 40.0)
        self.assertEqual(per_bot["PerplexityBot"]["crawled_urls"], 1)
        self.assertEqual(per_bot["PerplexityBot"]["error_only_urls"], 1)
        self.assertEqual(per_bot["PerplexityBot"]["coverage_pct"], 20.0)
        self.assertEqual(per_bot["Claude-SearchBot"]["crawled_urls"], 1)
        self.assertEqual(per_bot["Claude-SearchBot"]["error_only_urls"], 0)

        md_text = bot_logs.render_bot_logs_markdown(report)
        self.assertIn("## Sitemap AI Bot Coverage", md_text)
        self.assertIn("### Unread by AI Bots", md_text)
        self.assertIn("https://atlaslegal.invalid/unread-page/", md_text)
        self.assertIn("### Error-Only by AI Bots", md_text)
        self.assertIn("https://atlaslegal.invalid/private-beta", md_text)

        # CLI --sitemap path integration
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sm_file = root / "sitemap.xml"
            sm_file.write_text(sitemap_xml, encoding="utf-8")
            log_file = root / "access.jsonl"
            log_file.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
            out_json = root / "report.json"
            out_md = root / "report.md"
            rc = cli.main(
                [
                    "bot-logs",
                    str(log_file),
                    "--sitemap",
                    str(sm_file),
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                ]
            )
            self.assertEqual(rc, 0)
            loaded = json.loads(out_json.read_text("utf-8"))
            self.assertEqual(loaded["sitemap_coverage"]["coverage_pct"], 60.0)
            self.assertIn("## Sitemap AI Bot Coverage", out_md.read_text("utf-8"))

    def test_malformed_ipv6_and_port_urls_and_accept_q0_parity(self):
        self.assertEqual(bot_logs.classify_accept_header("text/markdown;q=0"), "other")
        lines = [
            json.dumps({"path": "https://example.com:99999/a", "status": 200, "user_agent": "GPTBot/1.0"}),
            json.dumps({"path": "https://example.com:abc/a", "status": 200, "user_agent": "GPTBot/1.0"}),
            json.dumps({"path": "http://[::1/bad", "status": 200, "user_agent": "GPTBot/1.0"}),
        ]
        report = bot_logs.analyze_bot_logs(lines, sitemap_urls=["http://[::1/bad", "https://example.com:99999/a"])
        self.assertEqual(report["parsed_lines"], 3)
        self.assertEqual(report["ai_search_bot_hits"], 3)

    def test_m12_sitemap_coverage_excludes_missing_paths_and_foreign_hosts(self):
        sitemap = ["https://commutation.app/"]
        # Missing request path must NOT default to "/" and fabricate homepage coverage.
        rep_missing = bot_logs.analyze_bot_logs(
            [json.dumps({"user_agent": "GPTBot", "status": 200})],
            sitemap_urls=sitemap,
        )
        self.assertEqual(rep_missing["sitemap_coverage"]["coverage_pct"], 0.0)
        self.assertEqual(rep_missing["sitemap_coverage"]["crawled_by_any_ai_bot_count"], 0)

        # Foreign absolute URL host must NOT match target sitemap host.
        rep_foreign = bot_logs.analyze_bot_logs(
            [json.dumps({"user_agent": "GPTBot", "status": 200, "url": "https://other.example/"})],
            sitemap_urls=sitemap,
        )
        self.assertEqual(rep_foreign["sitemap_coverage"]["coverage_pct"], 0.0)
        self.assertEqual(rep_foreign["sitemap_coverage"]["crawled_by_any_ai_bot_count"], 0)

        # Matching host (including www.) counts toward coverage.
        rep_match = bot_logs.analyze_bot_logs(
            [json.dumps({"user_agent": "GPTBot", "status": 200, "url": "https://www.commutation.app/"})],
            sitemap_urls=sitemap,
        )
        self.assertEqual(rep_match["sitemap_coverage"]["coverage_pct"], 100.0)
        self.assertEqual(rep_match["sitemap_coverage"]["crawled_by_any_ai_bot_count"], 1)


if __name__ == "__main__":
    unittest.main()
