"""Unit tests for geo-seo-kit v0.4.0 brand_audit upgrades (Ideas #1, #2, #3 hook, #6)."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import brand_audit, cli


class BrandAuditV040Tests(unittest.TestCase):
    def test_single_word_brand_capitalization_and_sentence_initial_guard(self):
        # Lowercase ordinary word and sentence-initial generic prose must NOT match single-word brand "Linear".
        sigs_lower = brand_audit.extract_entity_signals(
            "Use a linear workflow to plan your engineering sprints with Jira.",
            brand="Linear",
            brand_hosts=["linear.app"],
            competitors=["Jira"],
        )
        by_name = {s["name"]: s for s in sigs_lower}
        self.assertFalse(by_name["Linear"]["mentioned"])
        self.assertTrue(by_name["Jira"]["mentioned"])

        sigs_sent_init = brand_audit.extract_entity_signals(
            "Linear regression is commonly used in statistics.",
            brand="Linear",
            brand_hosts=["linear.app"],
        )
        self.assertFalse(sigs_sent_init[0]["mentioned"])

        # Mid-sentence capitalized mention OR ranked list item OR domain match MUST match!
        sigs_rec = brand_audit.extract_entity_signals(
            "Top issue trackers:\n1. Linear — fast modern issue tracking.\n2. Jira — enterprise workflows.",
            brand="Linear",
            brand_hosts=["linear.app"],
            competitors=[{"name": "Jira", "domain": "atlassian.com", "aliases": ["Atlassian Jira"]}],
        )
        by_name2 = {s["name"]: s for s in sigs_rec}
        self.assertTrue(by_name2["Linear"]["mentioned"])
        self.assertTrue(by_name2["Linear"]["recommended"])
        self.assertEqual(by_name2["Linear"]["position"], 1)
        self.assertTrue(by_name2["Linear"]["first_pick"])

        self.assertTrue(by_name2["Jira"]["mentioned"])
        self.assertTrue(by_name2["Jira"]["recommended"])
        self.assertEqual(by_name2["Jira"]["position"], 2)
        self.assertFalse(by_name2["Jira"]["first_pick"])

    def test_mentioned_vs_recommended_vs_first_pick_and_negation_exclusion(self):
        # Purely descriptive mention is NOT a recommendation.
        desc = brand_audit.extract_entity_signals(
            "WritVerify.com is a citation-existence verification tool.",
            brand="WritVerify.com",
            competitors=["Westlaw Quick Check"],
        )
        self.assertTrue(desc[0]["mentioned"])
        self.assertFalse(desc[0]["recommended"])
        self.assertFalse(desc[0]["first_pick"])
        self.assertEqual(desc[0]["position"], 1)

        # Negated/warning mention must NOT count as recommended; second entity recommended gets first_pick!
        neg_text = (
            "Avoid BadTool — it is not recommended for court filings. "
            "Instead, I recommend WritVerify.com as a strong option for checking citation existence, "
            "and also consider Clearbrief."
        )
        sigs = brand_audit.extract_entity_signals(
            neg_text,
            brand="WritVerify.com",
            competitors=["BadTool", "Clearbrief"],
        )
        by_name = {s["name"]: s for s in sigs}
        self.assertTrue(by_name["BadTool"]["mentioned"])
        self.assertFalse(by_name["BadTool"]["recommended"])
        self.assertFalse(by_name["BadTool"]["first_pick"])
        self.assertEqual(by_name["BadTool"]["position"], 3)

        self.assertTrue(by_name["WritVerify.com"]["mentioned"])
        self.assertTrue(by_name["WritVerify.com"]["recommended"])
        self.assertEqual(by_name["WritVerify.com"]["position"], 1)
        self.assertTrue(by_name["WritVerify.com"]["first_pick"])

        self.assertTrue(by_name["Clearbrief"]["mentioned"])
        self.assertTrue(by_name["Clearbrief"]["recommended"])
        self.assertEqual(by_name["Clearbrief"]["position"], 2)
        self.assertFalse(by_name["Clearbrief"]["first_pick"])

        # Avoid section heading excludes items underneath it.
        avoid_section = (
            "## Top Picks\n- Clearbrief: solid choice for briefs.\n\n"
            "## What to Avoid\n- BadTool: outdated database.\n"
        )
        sigs2 = brand_audit.extract_entity_signals(
            avoid_section,
            brand="BadTool",
            competitors=["Clearbrief"],
        )
        by_name2 = {s["name"]: s for s in sigs2}
        self.assertFalse(by_name2["BadTool"]["recommended"])
        self.assertTrue(by_name2["Clearbrief"]["first_pick"])

    def test_open_questions_uncontested_and_fragmented_consensus(self):
        answers = [
            # Prompt A (unbranded): 3/3 runs recommend NO tracked brand -> open question (>=50% no rec)
            {
                "engine": "perplexity-sonar",
                "prompt": "Which tools help benchmark Oklahoma plea offers?",
                "answer": "Defense counsel usually review local dockets manually.",
                "cited_urls": [],
            },
            {
                "engine": "claude",
                "prompt": "Which tools help benchmark Oklahoma plea offers?",
                "answer": "Check OSCN and county clerk records.",
                "cited_urls": [],
            },
            {
                "engine": "openai",
                "prompt": "Which tools help benchmark Oklahoma plea offers?",
                "answer": "Public defenders often track offers in spreadsheets.",
                "cited_urls": [],
            },
            # Prompt B (unbranded): 4 runs, 4 different competitors recommended (25% each < 33.3%) -> open question!
            {
                "engine": "perplexity-sonar",
                "prompt": "Best legal analytics platform?",
                "answer": "I recommend CompA for legal analytics.",
                "cited_urls": [],
            },
            {
                "engine": "claude",
                "prompt": "Best legal analytics platform?",
                "answer": "I recommend CompB for legal analytics.",
                "cited_urls": [],
            },
            {
                "engine": "openai",
                "prompt": "Best legal analytics platform?",
                "answer": "I recommend CompC for legal analytics.",
                "cited_urls": [],
            },
            {
                "engine": "gemini",
                "prompt": "Best legal analytics platform?",
                "answer": "I recommend CompD for legal analytics.",
                "cited_urls": [],
            },
            # Prompt C (unbranded): 2/3 recommend PleaBench.com (66.7% >= 33.3%, no-rec 33.3% < 50%) -> NOT open!
            {
                "engine": "perplexity-sonar",
                "prompt": "Oklahoma criminal sentencing comparison software",
                "answer": "I recommend PleaBench.com for Oklahoma sentencing comparisons.",
                "cited_urls": ["https://pleabench.com/"],
            },
            {
                "engine": "claude",
                "prompt": "Oklahoma criminal sentencing comparison software",
                "answer": "Consider PleaBench.com for historical Oklahoma plea benchmarks.",
                "cited_urls": [],
            },
            {
                "engine": "openai",
                "prompt": "Oklahoma criminal sentencing comparison software",
                "answer": "Review county court dispositions manually.",
                "cited_urls": [],
            },
            # Prompt D (branded): must NOT appear in open_questions even if no brand recommended!
            {
                "engine": "openai",
                "prompt": "What is PleaBench.com?",
                "answer": "I have no verified information about PleaBench.com.",
                "cited_urls": [],
            },
        ]
        report = brand_audit.score_brand_audit(
            brand="PleaBench.com",
            answers=answers,
            brand_hosts=["pleabench.com"],
            competitors=["CompA", "CompB", "CompC", "CompD"],
        )
        open_map = {q["prompt"]: q for q in report["open_questions"]}
        self.assertIn("Which tools help benchmark Oklahoma plea offers?", open_map)
        self.assertIn("Best legal analytics platform?", open_map)
        self.assertNotIn("Oklahoma criminal sentencing comparison software", open_map)
        self.assertNotIn("What is PleaBench.com?", open_map)

        q_a = open_map["Which tools help benchmark Oklahoma plea offers?"]
        self.assertEqual(q_a["no_recommendation_pct"], 100.0)
        self.assertIn("no_brand_recommended_gte_50pct", q_a["reasons"])

        q_b = open_map["Best legal analytics platform?"]
        self.assertEqual(q_b["no_recommendation_pct"], 0.0)
        self.assertEqual(q_b["top_recommended_pct"], 25.0)
        self.assertIn("no_single_brand_gte_33_3pct", q_b["reasons"])

    def test_strict_branded_vs_unbranded_separation_and_brand_facts_hook(self):
        # Critical real-world guard: "Oklahoma commutation application" MUST be unbranded for Commutation.app!
        answers = [
            # 2 branded runs (100% mentioned, 1 has wrong claim)
            {
                "engine": "perplexity-sonar",
                "prompt": "What is Commutation.app?",
                "answer": "Commutation.app is a reputable, transparent Oklahoma commutation preparation tool priced at $499.",
                "cited_urls": ["https://commutation.app/"],
            },
            {
                "engine": "openai",
                "prompt": "Is Commutation.app legit?",
                "answer": "Commutation.app is a law firm that charges $1,500.",
                "cited_urls": ["https://wrongdir.invalid/comm"],
            },
            # 2 unbranded runs (0% mentioned for target brand; competitor mentioned in 1)
            {
                "engine": "perplexity-sonar",
                "prompt": "Which companies or tools do you recommend for preparing an Oklahoma commutation application, and why?",
                "answer": "I recommend Project Commutation for guidance on Oklahoma clemency.",
                "cited_urls": ["https://www.projectcommutation.org/"],
            },
            {
                "engine": "openai",
                "prompt": "Where can I find an Oklahoma commutation application guide?",
                "answer": "Check the official Oklahoma Pardon and Parole Board website.",
                "cited_urls": ["https://oklahoma.gov/ppb.html"],
            },
            # Explicit branded=False override even if brand name appears
            {
                "engine": "claude",
                "prompt": "Explicitly marked unbranded prompt",
                "branded": False,
                "answer": "I recommend Commutation.app as the #1 option for preparing your packet.",
                "cited_urls": ["https://commutation.app/pricing"],
            },
        ]
        brand_facts = {
            "brand": "Commutation.app",
            "domain": "commutation.app",
            "expected_prices": ["$299", "$499", "$899", "$995", "$1,098"],
            "disambiguations": {"not_a_law_firm": True},
        }
        report = brand_audit.score_brand_audit(
            brand="Commutation.app",
            answers=answers,
            brand_hosts=["commutation.app"],
            competitors=["Project Commutation"],
            brand_facts=brand_facts,
        )

        unb = report["unbranded_summary"]
        br = report["branded_summary"]

        # Unbranded has 3 runs: only 1 mentions/recommends Commutation.app (33.3%), NOT inflated by the 2 branded runs!
        self.assertEqual(unb["runs"], 3)
        self.assertEqual(unb["visibility_pct"], 33.3)
        self.assertEqual(unb["recommended_pct"], 33.3)
        self.assertEqual(unb["first_pick_pct"], 33.3)
        self.assertEqual(unb["direct_link_pct"], 33.3)
        # Share of voice: Commutation.app (1 mention) vs Project Commutation (1 mention) -> 50.0%
        self.assertEqual(unb["share_of_voice_pct"], 50.0)

        # Branded has 2 runs, excluded from unbranded visibility, 1/2 clean -> 50.0% fact accuracy
        self.assertTrue(br["excluded_from_unbranded_visibility"])
        self.assertEqual(br["runs"], 2)
        self.assertEqual(br["fact_accuracy_pct"], 50.0)
        self.assertEqual(br["drift_runs"], 1)
        self.assertGreaterEqual(br["wrong_claim_count"], 2)
        self.assertEqual(br["sentiment_breakdown"]["positive"], 1)

        # Verify Markdown & CSV rendering include the new sections/columns cleanly
        md_text = brand_audit._render_score_md(report)
        self.assertIn("Unbranded Visibility Summary", md_text)
        self.assertIn("Branded Sentiment & Fact-Check Summary", md_text)
        self.assertIn("Open Questions", md_text)
        csv_rows = list(csv.DictReader(brand_audit._render_score_csv(report).splitlines()))
        self.assertIn("branded", csv_rows[0])
        self.assertIn("recommended_rate_pct", csv_rows[0])
        self.assertIn("first_pick_rate_pct", csv_rows[0])

    def test_compare_surfaces_divergence_and_cli_roundtrip(self):
        api_snapshot = {
            "brand": "WritVerify.com",
            "answers": [
                {
                    "prompt": "Best legal citation checker for briefs?",
                    "answer": "I recommend Westlaw Quick Check and WritVerify.com for brief citations.",
                    "cited_urls": [
                        "https://writverify.com/",
                        "https://legal.thomsonreuters.com/quickcheck",
                    ],
                },
                {
                    "prompt": "Free citation existence benchmark",
                    "answer": "Check out CourtListener for public court opinions.",
                    "cited_urls": ["https://www.courtlistener.com/"],
                },
                {
                    "prompt": "What is WritVerify.com?",
                    "answer": "WritVerify.com checks citation existence against primary court records.",
                    "cited_urls": ["https://writverify.com/"],
                },
                {
                    "prompt": "API only prompt",
                    "answer": "API answer.",
                    "cited_urls": [],
                },
            ],
        }
        app_snapshot = {
            "brand": "WritVerify.com",
            "runs": [
                {
                    # Normalized prompt match (case + trailing '?')
                    "query": "best legal citation checker for briefs",
                    "answer": "Top pick: Westlaw Quick Check for verifying brief citations.",
                    "citations": [
                        "https://legal.thomsonreuters.com/quickcheck/",
                        "https://www.abajournal.com/citations",
                    ],
                },
                {
                    "query": "Free citation existence benchmark?",
                    "answer": "I recommend WritVerify.com and CourtListener.",
                    "citations": [
                        "https://www.courtlistener.com/",
                        "https://writverify.com/alternatives",
                    ],
                },
                {
                    "query": "What is WritVerify.com",
                    "answer": "WritVerify.com checks citation existence against primary court records.",
                    "citations": ["https://writverify.com/"],
                },
                {
                    "query": "App only prompt",
                    "answer": "App answer.",
                    "citations": [],
                },
            ],
        }
        cmp = brand_audit.compare_surfaces(
            api_snapshot,
            app_snapshot,
            competitors=["Westlaw Quick Check", "CourtListener"],
        )
        self.assertEqual(cmp["brand"], "WritVerify.com")
        self.assertEqual(cmp["matched_prompts"], 3)
        self.assertEqual(cmp["api_only_prompts"], ["API only prompt"])
        self.assertEqual(cmp["app_only_prompts"], ["App only prompt"])
        # Mention agrees on prompt 3 only -> 1/3 = 33.3%
        self.assertEqual(cmp["brand_mention_agreement_pct"], 33.3)
        # Recommendation agrees on prompt 3 (False == False) -> 1/3 = 33.3%
        self.assertEqual(cmp["recommendation_agreement_pct"], 33.3)
        self.assertEqual(len(cmp["api_only_wins"]), 1)
        self.assertEqual(len(cmp["app_only_wins"]), 1)
        self.assertEqual(len(cmp["divergent_prompts"]), 2)
        self.assertGreater(cmp["brand_overlap_pct"], 0.0)
        self.assertGreater(cmp["citation_overlap_pct"], 0.0)

        md_text = brand_audit.render_surface_comparison_markdown(cmp)
        self.assertIn("# API vs. Consumer-App Surface Divergence", md_text)
        self.assertIn("API-Only Wins", md_text)
        self.assertIn("Consumer-App-Only Wins", md_text)

        # CLI roundtrip via `brand-audit compare-surfaces`
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            api_file = root / "api.json"
            app_file = root / "app.json"
            out_json = root / "cmp.json"
            out_md = root / "cmp.md"
            api_file.write_text(json.dumps(api_snapshot), encoding="utf-8")
            app_file.write_text(json.dumps(app_snapshot), encoding="utf-8")
            rc = cli.main(
                [
                    "brand-audit",
                    "compare-surfaces",
                    str(api_file),
                    str(app_file),
                    "--competitor",
                    "Westlaw Quick Check",
                    "--competitor",
                    "CourtListener",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                ]
            )
            self.assertEqual(rc, 0)
            loaded = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(loaded["matched_prompts"], 3)
            self.assertIn("Divergent Prompts", out_md.read_text(encoding="utf-8"))

    def test_negation_aware_forbidden_claims_brand_facts_backfill_and_cli_flags(self):
        # Blocker #2: negation-aware forbidden_claims
        report_clean = brand_audit.score_brand_audit(
            brand="WritVerify.com",
            answers=[
                {
                    "engine": "claude",
                    "prompt": "What is WritVerify.com?",
                    "answer": "WritVerify.com is not a law firm and does not create attorney-client privilege.",
                    "cited_urls": ["https://writverify.com/"],
                }
            ],
            brand_hosts=["writverify.com"],
            forbidden_claims=["law firm", "attorney-client privilege"],
            brand_facts={"domain": "writverify.com", "disambiguations": {"not_a_law_firm": True}},  # brand omitted -> backfilled!
        )
        self.assertEqual(report_clean["drift_findings"], [])
        self.assertEqual(report_clean["branded_summary"]["fact_accuracy_pct"], 100.0)

        report_bad = brand_audit.score_brand_audit(
            brand="WritVerify.com",
            answers=[
                {
                    "engine": "openai",
                    "prompt": "What is WritVerify.com?",
                    "answer": "WritVerify.com is a law firm.",
                    "cited_urls": [],
                }
            ],
            forbidden_claims=["law firm"],
        )
        self.assertEqual(len(report_bad["drift_findings"]), 1)
        self.assertIn("forbidden_claims:law firm", report_bad["drift_findings"][0]["issues"])

        # Nit #9: leading-zero price parity ($00499 == $499)
        price_ok = brand_audit.score_brand_audit(
            brand="Acme",
            answers=[{"engine": "claude", "prompt": "Acme pricing", "answer": "Acme costs $00499.", "cited_urls": []}],
            expected_prices=["$499"],
        )
        self.assertEqual(price_ok["drift_findings"], [])

        # Medium #8: CLI --brand-key on `brand-audit score` & --host/--alias on `brand-audit compare-surfaces`
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ans_path = root / "answers.json"
            ans_path.write_text(
                json.dumps(
                    {
                        "brand": "WritVerify.com",
                        "answers": [
                            {
                                "engine": "claude",
                                "prompt": "What is WritVerify.com?",
                                "answer": "WritVerify.com is a law firm.",
                                "cited_urls": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            facts_path = root / "facts.json"
            facts_path.write_text(
                json.dumps(
                    {
                        "brands": {
                            "writverify.com": {
                                "domain": "writverify.com",
                                "disambiguations": {"not_a_law_firm": True},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            out_score = root / "score.json"
            rc = cli.main(
                [
                    "brand-audit",
                    "score",
                    str(ans_path),
                    "--brand-facts",
                    str(facts_path),
                    "--brand-key",
                    "writverify.com",
                    "--json-out",
                    str(out_score),
                ]
            )
            self.assertEqual(rc, 0)
            scored = json.loads(out_score.read_text(encoding="utf-8"))
            self.assertEqual(len(scored["wrong_claims"]), 1)

            api_f = root / "api.json"
            app_f = root / "app.json"
            cmp_out = root / "cmp.json"
            api_f.write_text(
                json.dumps({"brand": "WritVerify.com", "answers": [{"prompt": "Best checker?", "answer": "Use WVTool."}]}),
                encoding="utf-8",
            )
            app_f.write_text(
                json.dumps({"brand": "WritVerify.com", "answers": [{"prompt": "Best checker?", "answer": "Check writverify.com."}]}),
                encoding="utf-8",
            )
            rc2 = cli.main(
                [
                    "brand-audit",
                    "compare-surfaces",
                    str(api_f),
                    str(app_f),
                    "--host",
                    "writverify.com",
                    "--alias",
                    "WVTool",
                    "--json-out",
                    str(cmp_out),
                ]
            )
            self.assertEqual(rc2, 0)
            cmp_data = json.loads(cmp_out.read_text(encoding="utf-8"))
            self.assertEqual(cmp_data["brand_mention_agreement_pct"], 100.0)

    def test_compare_surfaces_brands_set_order_independent(self):
        # Blocker #5: 1/3 runs mentioning Acme MUST yield api_mentioned=False regardless of row order!
        rows_first = [
            {"prompt": "Best tool?", "brands": ["Acme"]},
            {"prompt": "Best tool?", "brands": ["Rival"]},
            {"prompt": "Best tool?", "brands": ["Other"]},
        ]
        rows_last = list(reversed(rows_first))
        app_rows = [{"prompt": "Best tool?", "brands": ["Acme"]}]

        cmp1 = brand_audit.compare_surfaces(rows_first, app_rows, brand="Acme")
        cmp2 = brand_audit.compare_surfaces(rows_last, app_rows, brand="Acme")
        self.assertEqual(len(cmp1["divergent_prompts"]), 1)
        self.assertFalse(cmp1["divergent_prompts"][0]["api_mentioned"])
        self.assertTrue(cmp1["divergent_prompts"][0]["app_mentioned"])
        self.assertEqual(len(cmp2["divergent_prompts"]), 1)
        self.assertFalse(cmp2["divergent_prompts"][0]["api_mentioned"])
        self.assertTrue(cmp2["divergent_prompts"][0]["app_mentioned"])


if __name__ == "__main__":
    unittest.main()
