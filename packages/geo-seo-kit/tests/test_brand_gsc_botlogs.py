"""Unit tests for brand-audit, gsc, and bot-logs commands."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import bot_logs, brand_audit, cli, gsc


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
            self.assertTrue(list(csv.DictReader(score_csv.open(encoding="utf-8"))))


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
            self.assertTrue(list(csv.DictReader(out_csv.open(encoding="utf-8"))))


if __name__ == "__main__":
    unittest.main()
