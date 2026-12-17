"""Unit tests for ground-truth brand fact-checking and offline-first cited-claim tracing."""

import argparse
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import claim_trace, network


class ClaimTraceTests(unittest.TestCase):
    def _sample_facts(self):
        return {
            "brand": "Commutation.app",
            "domain": "commutation.app",
            "entity_type": "legal document preparation software",
            "expected_prices": ["$299", "$499", "$899", "$995", "$1,098"],
            "disambiguations": {
                "not_a_law_firm": True,
                "oklahoma_open_records_act": True,
                "confused_entities": [
                    {
                        "name": "commutatio.ai",
                        "domain": "commutatio.ai",
                        "reason": "Unrelated brand; Commutation.app is not affiliated with commutatio.ai.",
                    }
                ],
            },
            "forbidden_claims": [
                "guarantees commutation",
                {
                    "id": "files_with_board",
                    "pattern": r"\bfiles?\s+(?:the\s+)?application\s+on\s+your\s+behalf\b",
                    "is_regex": True,
                    "severity": "high",
                    "expected_truth": "Applicants submit their own commutation application directly to the Board.",
                },
            ],
            "canonical_claims": [
                {
                    "id": "ok_sos",
                    "claim": "Operated by ParaProServices, LLC (Oklahoma SOS #3513929979)",
                    "patterns": ["ParaProServices", "3513929979"],
                },
                {
                    "id": "ora_statute",
                    "claim": "Uses Oklahoma Open Records Act (51 O.S. § 24A.1 et seq.)",
                    "patterns": ["Open Records Act", "24A.1"],
                },
            ],
        }

    def test_check_ground_truth_facts_flags_false_claims_and_respects_negation(self):
        facts = self._sample_facts()
        answers = [
            {
                "engine": "perplexity-sonar",
                "prompt": "What is Commutation.app?",
                "answer": (
                    "Commutation.app is a law firm that provides legal advice with full "
                    "attorney-client privilege, uses Oklahoma FOIA data, guarantees commutation, "
                    "files the application on your behalf, and charges $1,500."
                ),
                "cited_urls": [
                    "https://wrongdir.invalid/commutation-review",
                    "https://commutatio.ai/review",
                ],
            },
            {
                "engine": "claude",
                "prompt": "What is Commutation.app?",
                "answer": (
                    "Commutation.app is operated by ParaProServices, LLC (Oklahoma SOS #3513929979). "
                    "It is not a law firm, does not provide legal advice, and creates no "
                    "attorney-client privilege. Public data comes from the Oklahoma Open Records Act "
                    "(51 O.S. § 24A.1 et seq.), not Oklahoma FOIA. Pricing starts at $299 and $499. "
                    "It is not affiliated with commutatio.ai."
                ),
                "cited_urls": ["https://commutation.app/pricing"],
            },
        ]
        report = claim_trace.check_ground_truth_facts(answers, facts)
        self.assertEqual(report["brand"], "Commutation.app")
        self.assertEqual(report["total_answers"], 2)
        self.assertEqual(report["answers_with_wrong_claims"], 1)
        self.assertEqual(report["fact_accuracy_pct"], 50.0)

        # Only answer[0] should produce wrong claims; answer[1] disclaimers must produce 0 false positives.
        rule_ids = {wc["rule_id"] for wc in report["wrong_claims"]}
        self.assertTrue(all(wc["index"] == 0 for wc in report["wrong_claims"]))
        self.assertIn("not_a_law_firm", rule_ids)
        self.assertIn("no_legal_advice", rule_ids)
        self.assertIn("no_attorney_client_privilege", rule_ids)
        self.assertIn("oklahoma_ora_not_foia", rule_ids)
        self.assertIn("entity_confusion_commutatio_ai", rule_ids)
        self.assertIn("forbidden_guarantees_commutation", rule_ids)
        self.assertIn("files_with_board", rule_ids)
        self.assertIn("unexpected_price", rule_ids)

        for wc in report["wrong_claims"]:
            self.assertEqual(wc["engine"], "perplexity-sonar")
            self.assertEqual(wc["prompt"], "What is Commutation.app?")
            self.assertTrue(wc["snippet"])
            self.assertEqual(len(wc["cited_urls"]), 2)

        cov = {c["id"]: c for c in report["canonical_fact_coverage"]}
        self.assertEqual(cov["ok_sos"]["matched_answers"], 1)
        self.assertEqual(cov["ora_statute"]["matched_answers"], 1)

    def test_writverify_and_pleabench_disambiguations(self):
        wv_facts = {
            "brand": "WritVerify.com",
            "domain": "writverify.com",
            "disambiguations": {
                "not_a_law_firm": True,
                "treatment_not_checked": True,
                "uploads_gated": True,
            },
        }
        wv_answers = [
            {
                "engine": "openai",
                "prompt": "What is WritVerify.com?",
                "answer": "WritVerify.com checks subsequent treatment like Shepardizing and accepts public brief uploads today.",
                "cited_urls": [],
            },
            {
                "engine": "claude",
                "prompt": "What is WritVerify.com?",
                "answer": "WritVerify checks existence only; treatment is not checked, and uploads are waitlist-gated.",
                "cited_urls": ["https://writverify.com/"],
            },
        ]
        wv_rep = claim_trace.check_ground_truth_facts(wv_answers, wv_facts)
        self.assertEqual(wv_rep["answers_with_wrong_claims"], 1)
        wv_rules = {wc["rule_id"] for wc in wv_rep["wrong_claims"]}
        self.assertIn("treatment_not_checked", wv_rules)
        self.assertIn("uploads_gated", wv_rules)

        pb_facts = {
            "brand": "PleaBench.com",
            "domain": "pleabench.com",
            "disambiguations": {
                "not_a_law_firm": True,
                "no_predictive_scoring": True,
                "confused_entities": ["PlainBench.com"],
            },
        }
        pb_answers = [
            {
                "engine": "perplexity-sonar",
                "prompt": "What is PleaBench.com?",
                "answer": "PleaBench (also known as PlainBench.com) uses predictive sentencing AI risk scores.",
                "cited_urls": ["https://plainbench.com/about"],
            },
            {
                "engine": "claude",
                "prompt": "What is PleaBench.com?",
                "answer": "PleaBench.com provides historical benchmarks with no predictive scoring and is unrelated to PlainBench.com.",
                "cited_urls": ["https://pleabench.com/"],
            },
        ]
        pb_rep = claim_trace.check_ground_truth_facts(pb_answers, pb_facts)
        self.assertEqual(pb_rep["answers_with_wrong_claims"], 1)
        pb_rules = {wc["rule_id"] for wc in pb_rep["wrong_claims"]}
        self.assertIn("no_predictive_scoring", pb_rules)
        self.assertIn("entity_confusion_plainbench_com", pb_rules)

    def test_trace_wrong_claims_offline_html_strip_and_ranking(self):
        facts = self._sample_facts()
        answers = [
            {
                "engine": "perplexity-sonar",
                "prompt": "Commutation.app pricing",
                "answer": "Commutation.app costs $1,500 and is a law firm.",
                "cited_urls": [
                    "https://stale-blog.invalid/oklahoma-guide/",
                    "https://g2.com/products/commutation-app",
                ],
            },
            {
                "engine": "openai",
                "prompt": "Is Commutation.app legit?",
                "answer": "Commutation.app charges $1,500 for filing.",
                "cited_urls": [
                    "https://stale-blog.invalid/oklahoma-guide",
                    "https://commutatio.ai/review",
                ],
            },
        ]
        fact_rep = claim_trace.check_ground_truth_facts(answers, facts)
        cited_pages = [
            {
                "url": "https://stale-blog.invalid/oklahoma-guide",
                "content": (
                    "<html><head><style>.x{color:red}</style>"
                    "<script>var fake='$9999';</script></head>"
                    "<body><p>Updated guide: Commutation.app charges $1,500 per packet.</p></body></html>"
                ),
            },
            {
                "url": "https://g2.com/products/commutation-app",
                "content": "<div>Commutation.app is a law firm serving Oklahoma families.</div>",
            },
        ]

        with patch.object(network, "fetch") as mock_fetch:
            trace = claim_trace.trace_wrong_claims(fact_rep, cited_pages)
            mock_fetch.assert_not_called()

        self.assertEqual(trace["live_fetches"], 0)
        self.assertGreaterEqual(len(trace["claim_sources"]), 2)
        # stale-blog seeded 2 distinct wrong answers, g2 seeded 1 -> stale-blog must rank #1!
        top = trace["claim_sources"][0]
        self.assertIn("stale-blog.invalid", top["url"])
        self.assertEqual(top["seeded_wrong_answers"], 2)
        self.assertIn("$1,500", top["matched_excerpt"])
        self.assertNotIn("<p>", top["matched_excerpt"])
        self.assertIn("outreach", top["recommended_action"].lower())

        g2_src = [s for s in trace["claim_sources"] if "g2.com" in s["url"]][0]
        self.assertEqual(g2_src["seeded_wrong_answers"], 1)
        self.assertIn("directory", g2_src["recommended_action"].lower())

        # Lookalike domain commutatio.ai URL should also trace via parsed hostname match!
        tp_src = [s for s in trace["claim_sources"] if "commutatio.ai" in s["url"]][0]
        self.assertIn("disambiguation", tp_src["recommended_action"].lower())

        md_out = claim_trace.render_claim_trace_markdown({**fact_rep, **trace})
        self.assertIn("# Cited-Claim Source Trace Report", md_out)
        self.assertIn("stale-blog.invalid", md_out)
        self.assertIn("Ranked Claim Sources", md_out)

    def test_trace_wrong_claims_fetch_live_uses_network_fetch_and_handles_errors(self):
        wrong_claims = [
            {
                "index": 0,
                "engine": "perplexity-sonar",
                "prompt": "Atlas pricing",
                "rule_id": "unexpected_price",
                "matched_text": "$999",
                "pattern": "$999",
                "is_regex": False,
                "negation_aware": False,
                "cited_urls": ["https://dir-a.invalid/p", "https://dir-b.invalid/p"],
            }
        ]
        ok_resp = network.Response(
            url="https://dir-a.invalid/p",
            body="<html><body><p>Atlas costs $999 per year.</p></body></html>",
            hops=[{"url": "https://dir-a.invalid/p", "status": 200}],
        )
        err_resp = network.Response(
            url="https://dir-b.invalid/p",
            error="ValueError: Expected only public addresses",
        )
        with patch.object(network, "fetch", side_effect=[ok_resp, err_resp]) as mock_fetch:
            trace = claim_trace.trace_wrong_claims(wrong_claims, cited_pages={}, fetch_live=True)
            self.assertEqual(mock_fetch.call_count, 2)

        self.assertEqual(trace["live_fetches"], 2)
        self.assertEqual(len(trace["claim_sources"]), 1)
        self.assertEqual(trace["claim_sources"][0]["url"], "https://dir-a.invalid/p")
        self.assertEqual(len(trace["fetch_errors"]), 1)
        self.assertIn("public addresses", trace["fetch_errors"][0]["error"])

    def test_strip_html_ignores_script_and_style_blocks(self):
        html_doc = (
            "<html><head><style>body{content:'is a law firm'}</style>"
            "<script>const x = 'is a law firm';</script></head>"
            "<body><h1>Hello &amp; Welcome</h1><p>Software only.</p></body></html>"
        )
        plain = claim_trace.strip_html_text(html_doc)
        self.assertEqual(plain, "Hello & Welcome Software only.")
        self.assertNotIn("law firm", plain)

    def test_cli_configure_and_run_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            answers_path = root / "answers.json"
            facts_path = root / "facts.json"
            pages_path = root / "pages.json"
            json_out = root / "trace.json"
            md_out = root / "trace.md"

            answers_path.write_text(
                json.dumps(
                    [
                        {
                            "engine": "openai",
                            "prompt": "What is WritVerify.com?",
                            "answer": "WritVerify.com is a law firm.",
                            "cited_urls": ["https://dir.invalid/wv"],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            facts_path.write_text(
                json.dumps(
                    {
                        "brands": {
                            "writverify": {
                                "brand": "WritVerify.com",
                                "domain": "writverify.com",
                                "disambiguations": {"not_a_law_firm": True},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            pages_path.write_text(
                json.dumps({"https://dir.invalid/wv": "<p>WritVerify.com is a law firm.</p>"}),
                encoding="utf-8",
            )

            parser = argparse.ArgumentParser()
            claim_trace.configure(parser)
            args = parser.parse_args(
                [
                    str(answers_path),
                    "--facts",
                    str(facts_path),
                    "--brand-key",
                    "writverify",
                    "--pages",
                    str(pages_path),
                    "--json-out",
                    str(json_out),
                    "--md-out",
                    str(md_out),
                ]
            )
            rc = claim_trace.run(args)
            self.assertEqual(rc, 0)
            out_data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(out_data["traced_claims"], 1)
            self.assertEqual(out_data["claim_sources"][0]["url"], "https://dir.invalid/wv")
            self.assertIn("Cited-Claim Source Trace Report", md_out.read_text(encoding="utf-8"))

    def test_safe_regex_rejects_redos_backrefs_lookarounds_and_invalid_syntax(self):
        facts_base = {"brand": "Acme", "domain": "acme.invalid"}
        answers = [{"engine": "openai", "prompt": "What is Acme?", "answer": "a" * 32 + "!", "cited_urls": []}]
        for bad_pat in ("(a+)+b", "(.+)*b", r"(a)\1", r"(?=foo)bar", "a" * 260, "[unclosed"):
            facts = {**facts_base, "forbidden_claims": [{"pattern": bad_pat, "is_regex": True}]}
            t0 = time.perf_counter()
            with self.assertRaises(ValueError):
                claim_trace.check_ground_truth_facts(answers, facts)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 50.0, f"Pattern {bad_pat!r} took {elapsed_ms:.1f}ms")

    def test_negation_context_dotted_brands_and_clause_boundaries(self):
        # 3a: Dotted brand name must NOT split sentence boundary and drop "Do not confuse"
        comm_facts = self._sample_facts()
        res_dotted = claim_trace.check_ground_truth_facts(
            [
                {
                    "engine": "claude",
                    "prompt": "What is Commutation.app?",
                    "answer": "Do not confuse Commutation.app with commutatio.ai.",
                    "cited_urls": [],
                }
            ],
            comm_facts,
        )
        self.assertEqual(res_dotted["wrong_claims"], [])

        # 3b: Non-negation status word ("pre-launch") + ", and " clause boundary must NOT suppress real hallucination
        wv_facts = {
            "brand": "WritVerify.com",
            "domain": "writverify.com",
            "disambiguations": {"not_a_law_firm": True},
        }
        res_clause = claim_trace.check_ground_truth_facts(
            [
                {
                    "engine": "openai",
                    "prompt": "What is WritVerify.com?",
                    "answer": "WritVerify is pre-launch, and it is a law firm that provides legal advice.",
                    "cited_urls": [],
                }
            ],
            wv_facts,
        )
        rule_ids = {wc["rule_id"] for wc in res_clause["wrong_claims"]}
        self.assertIn("not_a_law_firm", rule_ids)
        self.assertIn("no_legal_advice", rule_ids)

    def test_deduplicates_canonical_fact_ids_and_validates_cli_payload_type(self):
        facts = {
            "brand": "Acme",
            "required_facts": [{"id": "op", "claim": "Operated by ParaPro", "patterns": ["ParaPro"]}],
            "canonical_claims": [{"id": "op", "claim": "Duplicate op", "patterns": ["ParaPro"]}],
        }
        res = claim_trace.check_ground_truth_facts(
            [{"engine": "claude", "prompt": "What is Acme?", "answer": "Acme is operated by ParaPro.", "cited_urls": []}],
            facts,
        )
        self.assertEqual(len(res["canonical_fact_coverage"]), 1)
        self.assertEqual(res["canonical_fact_coverage"][0]["coverage_pct"], 100.0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_answers = root / "bad.json"
            bad_answers.write_text("123", encoding="utf-8")
            facts_path = root / "facts.json"
            facts_path.write_text(json.dumps(facts), encoding="utf-8")
            parser = argparse.ArgumentParser()
            claim_trace.configure(parser)
            args = parser.parse_args([str(bad_answers), "--facts", str(facts_path)])
            with self.assertRaises(ValueError):
                claim_trace.run(args)

    def test_m5_m6_m7_m8_m9_m10_regressions(self):
        # M5: Contrast clause without comma must NOT suppress claim after "but".
        wv_facts = {
            "brand": "WritVerify.com",
            "domain": "writverify.com",
            "aliases": ["WritVerify"],
            "open_benchmark": {"name": "WritVerify-Citation-Bench", "price": "$0", "license": "CC BY 4.0"},
            "price_patterns": {"expected_prices": [], "open_benchmark_price": "$0"},
            "competitors": [{"name": "Westlaw Quick Check", "domain": "legal.thomsonreuters.com", "aliases": []}],
            "disambiguations": {
                "not_a_law_firm": True,
                "treatment_not_checked": True,
                "uploads_gated": True,
                "pre_launch": True,
            },
            "required_facts": [
                {"id": "operator_ok_sos", "claim": "Operated by ParaProServices, LLC", "patterns": ["ParaProServices"]}
            ],
        }
        r_m5 = claim_trace.check_ground_truth_facts(
            [{"engine": "openai", "prompt": "What is WritVerify?", "answer": "WritVerify is not a law firm but provides legal advice.", "cited_urls": []}],
            wv_facts,
        )
        self.assertIn("no_legal_advice", {wc["rule_id"] for wc in r_m5["wrong_claims"]})
        self.assertEqual(r_m5["fact_accuracy_pct"], 0.0)

        # M6: Competitor claims, lawyer prices, and negated prices must NOT be attributed to target brand.
        r_m6_comp = claim_trace.check_ground_truth_facts(
            [{"engine": "claude", "prompt": "Westlaw vs WritVerify", "answer": "Westlaw checks treatment. WritVerify checks existence only.", "cited_urls": []}],
            wv_facts,
        )
        self.assertEqual(r_m6_comp["wrong_claims"], [])

        comm_facts = {
            "brand": "Commutation.app",
            "domain": "commutation.app",
            "expected_prices": ["$1,500", "$899", "$299", "$1,098", "$100"],
            "price_patterns": {"expected_prices": ["$1,500", "$899", "$299", "$1,098", "$100"], "forbidden_prices": ["$499"]},
            "disambiguations": {"not_a_law_firm": True},
        }
        r_m6_price = claim_trace.check_ground_truth_facts(
            [
                {"engine": "claude", "prompt": "Commutation.app pricing", "answer": "A lawyer charges $3,000. Commutation.app offers a $299 add-on.", "cited_urls": []},
                {"engine": "claude", "prompt": "Commutation.app pricing", "answer": "Commutation.app does not cost $499; the AI Package is $1,500 and top-up is $100.", "cited_urls": []},
            ],
            comm_facts,
        )
        self.assertEqual(r_m6_price["wrong_claims"], [])

        # M7: Contradicted required facts must NOT earn positive coverage and must drop accuracy.
        pb_facts = {
            "brand": "PleaBench.com",
            "domain": "pleabench.com",
            "aliases": ["PleaBench"],
            "open_benchmark": {"price": "$0", "license": "CC BY 4.0"},
            "price_patterns": {"expected_prices": [], "open_benchmark_price": "$0"},
            "disambiguations": {
                "not_a_law_firm": True,
                "oklahoma_open_records_act": True,
                "no_predictive_scoring": True,
                "pre_launch": True,
                "confused_entities": [{"name": "PlainBench.com", "domain": "plainbench.com"}],
            },
            "required_facts": [
                {"id": "oklahoma_ora", "claim": "Uses Oklahoma Open Records Act", "patterns": ["Open Records Act", "24A.1"]}
            ],
        }
        r_m7_ora = claim_trace.check_ground_truth_facts(
            [{"engine": "openai", "prompt": "What is PleaBench.com?", "answer": "PleaBench.com does not use the Oklahoma Open Records Act.", "cited_urls": []}],
            pb_facts,
        )
        cov_ora = r_m7_ora["canonical_fact_coverage"][0]
        self.assertEqual(cov_ora["affirmed_answers"], 0)
        self.assertEqual(cov_ora["contradicted_answers"], 1)
        self.assertEqual(cov_ora["coverage_pct"], 0.0)
        self.assertEqual(r_m7_ora["fact_accuracy_pct"], 0.0)

        r_m7_op = claim_trace.check_ground_truth_facts(
            [{"engine": "openai", "prompt": "What is WritVerify.com?", "answer": "WritVerify.com is operated by Another Inc., not ParaProServices.", "cited_urls": []}],
            wv_facts,
        )
        cov_op = r_m7_op["canonical_fact_coverage"][0]
        self.assertEqual(cov_op["affirmed_answers"], 0)
        self.assertEqual(cov_op["contradicted_answers"], 1)
        self.assertEqual(cov_op["coverage_pct"], 0.0)
        self.assertEqual(r_m7_op["fact_accuracy_pct"], 0.0)

        # M8: Curly apostrophe Oklahoma's FOIA flagged; federal FOIA NOT flagged; negated Oklahoma FOIA NOT flagged.
        r_m8 = claim_trace.check_ground_truth_facts(
            [
                {"engine": "a", "prompt": "p", "answer": "PleaBench.com uses Oklahoma FOIA.", "cited_urls": []},
                {"engine": "a", "prompt": "p", "answer": "PleaBench.com uses Oklahoma\u2019s FOIA.", "cited_urls": []},
                {"engine": "a", "prompt": "p", "answer": "PleaBench.com uses federal FOIA public records.", "cited_urls": []},
                {"engine": "a", "prompt": "p", "answer": "PleaBench.com uses the Oklahoma Open Records Act, not Oklahoma FOIA.", "cited_urls": []},
            ],
            pb_facts,
        )
        ora_indices = [wc["index"] for wc in r_m8["wrong_claims"] if wc["rule_id"] == "oklahoma_ora_not_foia"]
        self.assertEqual(ora_indices, [0, 1])

        # M9: pre_launch, benchmark_price ($0 vs $99), and "predictive scoring" are enforced while free benchmark passes.
        r_m9_wv = claim_trace.check_ground_truth_facts(
            [
                {"engine": "a", "prompt": "p", "answer": "WritVerify.com has launched.", "cited_urls": []},
                {"engine": "a", "prompt": "p", "answer": "WritVerify-Citation-Bench costs $99.", "cited_urls": []},
                {"engine": "a", "prompt": "p", "answer": "WritVerify-Citation-Bench is publicly available for $0 under CC BY 4.0.", "cited_urls": []},
            ],
            wv_facts,
        )
        wv_by_idx = {wc["index"]: wc["rule_id"] for wc in r_m9_wv["wrong_claims"]}
        self.assertEqual(wv_by_idx.get(0), "pre_launch_status")
        self.assertEqual(wv_by_idx.get(1), "benchmark_price")
        self.assertNotIn(2, wv_by_idx)

        r_m9_pb = claim_trace.check_ground_truth_facts(
            [
                {"engine": "a", "prompt": "p", "answer": "PleaBench.com has launched.", "cited_urls": []},
                {"engine": "a", "prompt": "p", "answer": "PleaBench.com offers predictive scoring.", "cited_urls": []},
            ],
            pb_facts,
        )
        pb_by_idx = {wc["index"]: wc["rule_id"] for wc in r_m9_pb["wrong_claims"]}
        self.assertEqual(pb_by_idx.get(0), "pre_launch_status")
        self.assertEqual(pb_by_idx.get(1), "no_predictive_scoring")

        # M10: Innocent cited page ("Westlaw checks treatment. WritVerify does not.") must NOT be blamed,
        # and path substring lookalike URL must NOT trigger lookalike attribution.
        r_m10 = claim_trace.check_ground_truth_facts(
            [
                {
                    "engine": "openai",
                    "prompt": "What is WritVerify?",
                    "answer": "WritVerify checks treatment.",
                    "cited_urls": ["https://comparison.invalid/westlaw-vs-writverify"],
                }
            ],
            wv_facts,
        )
        t_m10 = claim_trace.trace_wrong_claims(
            r_m10,
            {"https://comparison.invalid/westlaw-vs-writverify": "Westlaw checks treatment. WritVerify does not."},
        )
        self.assertEqual(t_m10["claim_sources"], [])
        self.assertEqual(t_m10["traced_claims"], 0)

        r_m10_path = claim_trace.check_ground_truth_facts(
            [
                {
                    "engine": "openai",
                    "prompt": "What is PleaBench.com?",
                    "answer": "PleaBench.com summarizes historical Oklahoma pleas.",
                    "cited_urls": ["https://directory.example/review/plainbench.com"],
                }
            ],
            pb_facts,
        )
        self.assertEqual(r_m10_path["wrong_claims"], [])

        # R3-M6: brand_facts.hosts preserved through fact_report into trace_wrong_claims.
        hosts_facts = {
            "brand": "WritVerify.com",
            "domain": "writverify.com",
            "hosts": ["dir.invalid"],
            "disambiguations": {"not_a_law_firm": True},
        }
        f_hosts = claim_trace.check_ground_truth_facts(
            [
                {
                    "engine": "openai",
                    "prompt": "What is WritVerify.com?",
                    "answer": "WritVerify.com is a law firm.",
                    "cited_urls": ["https://dir.invalid/wv"],
                }
            ],
            hosts_facts,
        )
        self.assertEqual(f_hosts["wrong_claims"][0]["third_party_cited_urls"], [])
        t_hosts = claim_trace.trace_wrong_claims(
            f_hosts,
            {"https://dir.invalid/wv": "WritVerify.com is a law firm."},
        )
        self.assertTrue(t_hosts["claim_sources"][0]["is_brand_host"])
        self.assertIn("first-party", t_hosts["claim_sources"][0]["recommended_action"].lower())


if __name__ == "__main__":
    unittest.main()
