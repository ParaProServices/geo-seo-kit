"""Comprehensive tests for offline Query Fan-Out Funnel Analyzer (geo-seo fanout)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import cli, fanout


class FanoutFormatAndBucketTests(unittest.TestCase):
    def test_format_1_chatgpt_sse_and_pulled_not_cited_bucket(self):
        trace = {
            "prompt": "What are the best legal citation checkers for appellate briefs?",
            "search_model_queries": {
                "queries": [
                    "AcmeCite pricing official",
                    "AcmeCite vs RivalCite reviews",
                    "best appellate citation checker alternatives",
                ]
            },
            "search_result_groups": [
                {
                    "domain": "acmecite.invalid",
                    "entries": [
                        {"url": "https://www.acmecite.invalid/pricing/", "title": "AcmeCite Pricing"},
                        {"url": "https://acmecite.invalid/features", "title": "Features"},
                    ],
                },
                {
                    "domain": "rivalcite.invalid",
                    "entries": [
                        {"url": "https://rivalcite.invalid/compare", "title": "RivalCite Compare"},
                    ],
                },
            ],
            "content_references": [
                {
                    "items": [
                        {"url": "https://rivalcite.invalid/compare", "title": "RivalCite Compare"},
                    ]
                }
            ],
            "answer": "RivalCite is widely used for brief verification.",
        }
        report = fanout.analyze_fanout(
            trace,
            brand="AcmeCite",
            domain="https://www.acmecite.invalid",
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["formats_detected"], {"chatgpt_sse": 1})
        self.assertEqual(report["summary"]["engines"], ["chatgpt"])
        self.assertEqual(report["classification"]["bucket"], "PULLED_NOT_CITED")
        self.assertTrue(report["classification"]["brand_in_fanout"])
        self.assertTrue(report["classification"]["brand_pulled"])
        self.assertFalse(report["classification"]["brand_cited"])
        self.assertEqual(report["summary"]["brand_pulled_urls"], 2)
        self.assertEqual(report["summary"]["brand_cited_urls"], 0)
        self.assertEqual(report["summary"]["brand_pulled_to_cited_rate_pct"], 0.0)
        self.assertEqual(report["summary"]["pulled_to_cited_rate_pct"], 33.3)
        self.assertIn("comparison", report["classification"]["recommended_action"].lower())
        # Modifiers detected
        mods = report["queries"]["modifier_counts"]
        self.assertEqual(mods["pricing"], 1)
        self.assertEqual(mods["official"], 1)
        self.assertEqual(mods["vs"], 1)
        self.assertEqual(mods["reviews"], 1)
        self.assertEqual(mods["alternatives"], 1)
        # Competitor query detected
        self.assertGreaterEqual(len(report["competitor_queries"]), 1)
        comp_names = {c.lower() for cq in report["competitor_queries"] for c in cq["competitors"]}
        self.assertTrue(any("rivalcite" in c for c in comp_names), comp_names)

    def test_format_1_chatgpt_mapping_export(self):
        export_trace = {
            "mapping": {
                "node-1": {
                    "message": {
                        "author": {"role": "user"},
                        "content": {"parts": ["Compare AtlasDocs pricing"]},
                    }
                },
                "node-2": {
                    "message": {
                        "author": {"role": "assistant"},
                        "content": {"parts": ["1. AtlasDocs starts at $49/month.\n2. OtherDoc starts at $99/month."]},
                        "metadata": {
                            "search_model_queries": ["AtlasDocs official pricing"],
                            "search_result_groups": [
                                {"entries": [{"url": "https://atlasdocs.invalid/pricing"}]}
                            ],
                            "content_references": [
                                {"safe_urls": ["https://atlasdocs.invalid/pricing"]}
                            ],
                        },
                    }
                },
            }
        }
        report = fanout.analyze_fanout(export_trace, brand="AtlasDocs", domain="atlasdocs.invalid")
        self.assertEqual(report["summary"]["formats_detected"], {"chatgpt_sse": 1})
        self.assertEqual(report["classification"]["bucket"], "CITED")
        self.assertEqual(report["classification"]["warnings"], [])
        self.assertTrue(report["classification"]["top_ranked_in_answers"])
        self.assertEqual(report["traces"][0]["prompt"], "Compare AtlasDocs pricing")

    def test_format_2_openai_responses_api_and_cited_not_top_ranked_warning(self):
        trace = {
            "id": "resp_123",
            "model": "gpt-5",
            "input": "Which compliance audit toolkit should I pick?",
            "output": [
                {
                    "type": "web_search_call",
                    "action": {
                        "type": "search",
                        "query": "BestGuard vs AcmeAudit pricing",
                        "sources": [
                            {"type": "url", "url": "https://bestguard.invalid/plans"},
                            {"type": "url", "url": "https://acmeaudit.invalid/pricing"},
                        ],
                    },
                },
                {
                    "type": "web_search_call",
                    "action": {
                        "type": "open_page",
                        "url": "https://acmeaudit.invalid/docs",
                    },
                },
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": (
                                "Top choices for compliance teams:\n"
                                "1. BestGuard — enterprise automation with full SOC2 workflows.\n"
                                "2. AcmeAudit — lightweight self-hosted option with transparent pricing."
                            ),
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url": "https://bestguard.invalid/plans",
                                    "title": "BestGuard Plans",
                                },
                                {
                                    "type": "url_citation",
                                    "url": "https://acmeaudit.invalid/pricing",
                                    "title": "AcmeAudit Pricing",
                                },
                            ],
                        }
                    ],
                },
            ],
        }
        report = fanout.analyze_fanout(trace, brand="AcmeAudit", domain="acmeaudit.invalid")
        self.assertEqual(report["summary"]["formats_detected"], {"openai_responses": 1})
        self.assertEqual(report["summary"]["engines"], ["openai_responses"])
        self.assertEqual(report["classification"]["bucket"], "CITED")
        self.assertEqual(report["summary"]["brand_pulled_urls"], 2)
        self.assertEqual(report["summary"]["brand_cited_urls"], 1)
        self.assertEqual(report["summary"]["brand_pulled_to_cited_rate_pct"], 50.0)
        self.assertEqual(report["summary"]["brand_citation_share_pct"], 50.0)
        self.assertFalse(report["classification"]["top_ranked_in_answers"])
        self.assertEqual(
            [w["code"] for w in report["classification"]["warnings"]],
            ["cited_not_top_ranked"],
        )

    def test_format_3_gemini_grounding_and_in_fanout_not_pulled_bucket(self):
        trace = {
            "prompt": "Does NovaLex have an official pricing page?",
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Third-party directories mention NovaLex, though official pricing was not retrieved."}
                        ]
                    },
                    "groundingMetadata": {
                        "webSearchQueries": [
                            "NovaLex pricing official",
                            "NovaLex reviews",
                        ],
                        "groundingChunks": [
                            {"web": {"uri": "https://g2.com/products/novalex", "title": "G2"}},
                            {"web": {"uri": "https://reddit.com/r/legaltech/novalex", "title": "Reddit"}},
                        ],
                        "groundingSupports": [
                            {
                                "segment": {"text": "Third-party directories mention NovaLex"},
                                "groundingChunkIndices": [0],
                            }
                        ],
                    },
                }
            ],
        }
        report = fanout.analyze_fanout(trace, brand="NovaLex", domain="novalex.invalid")
        self.assertEqual(report["summary"]["formats_detected"], {"gemini_grounding": 1})
        self.assertEqual(report["summary"]["engines"], ["gemini"])
        self.assertEqual(report["classification"]["bucket"], "IN_FANOUT_NOT_PULLED")
        self.assertTrue(report["classification"]["brand_in_fanout"])
        self.assertFalse(report["classification"]["brand_pulled"])
        self.assertFalse(report["classification"]["brand_cited"])
        self.assertEqual(report["summary"]["total_pulled_urls"], 2)
        self.assertEqual(report["summary"]["total_cited_urls"], 1)
        self.assertEqual(report["summary"]["pulled_to_cited_rate_pct"], 50.0)
        self.assertIn("/pricing", report["classification"]["recommended_action"])
        self.assertIn("Google and Bing", report["classification"]["recommended_action"])

    def test_format_4_claude_web_search_and_cited_bucket(self):
        trace = {
            "id": "msg_abc",
            "role": "assistant",
            "content": [
                {
                    "type": "server_tool_use",
                    "id": "srvtoolu_1",
                    "name": "web_search",
                    "input": {"query": "VeriBrief official docs"},
                },
                {
                    "type": "web_search_tool_result",
                    "tool_use_id": "srvtoolu_1",
                    "content": [
                        {
                            "type": "web_search_result",
                            "url": "https://veribrief.invalid/docs",
                            "title": "VeriBrief Documentation",
                        },
                        {
                            "type": "web_search_result",
                            "url": "https://otherbrief.invalid/overview",
                            "title": "OtherBrief",
                        },
                    ],
                },
                {
                    "type": "text",
                    "text": "VeriBrief is the primary documented workflow for citation validation.",
                    "citations": [
                        {
                            "type": "web_search_result_location",
                            "url": "https://veribrief.invalid/docs",
                            "title": "VeriBrief Documentation",
                        }
                    ],
                },
            ],
        }
        report = fanout.analyze_fanout(
            trace,
            brand="VeriBrief",
            domain="veribrief.invalid",
            aliases=["VB"],
        )
        self.assertEqual(report["summary"]["formats_detected"], {"claude_web_search": 1})
        self.assertEqual(report["summary"]["engines"], ["claude"])
        self.assertEqual(report["classification"]["bucket"], "CITED")
        self.assertEqual(report["summary"]["brand_pulled_urls"], 1)
        self.assertEqual(report["summary"]["brand_cited_urls"], 1)
        self.assertEqual(report["summary"]["brand_pulled_to_cited_rate_pct"], 100.0)
        self.assertEqual(report["summary"]["brand_citation_share_pct"], 100.0)
        self.assertTrue(report["classification"]["top_ranked_in_answers"])
        self.assertEqual(report["classification"]["warnings"], [])

    def test_format_5_normalized_and_not_in_fanout_bucket(self):
        trace = {
            "prompt": "Best tools for Oklahoma commutation research",
            "engine": "perplexity",
            "queries": [
                "best oklahoma commutation guide 2026",
                "oklahoma pardon board alternatives",
            ],
            "pulled_urls": [
                "https://competitor-a.invalid/guide",
                "https://competitor-b.invalid/faq",
            ],
            "cited_urls": ["https://competitor-a.invalid/guide"],
            "answer_text": "Competitor A publishes an overview of Oklahoma commutation steps.",
        }
        report = fanout.analyze_fanout(
            trace,
            brand="MyBrand",
            domain="mybrand.invalid",
        )
        self.assertEqual(report["summary"]["formats_detected"], {"normalized": 1})
        self.assertEqual(report["classification"]["bucket"], "NOT_IN_FANOUT")
        self.assertFalse(report["classification"]["brand_in_fanout"])
        self.assertFalse(report["classification"]["brand_pulled"])
        self.assertFalse(report["classification"]["brand_cited"])
        self.assertIn("third-party authority", report["classification"]["recommended_action"].lower())

    def test_multi_run_frequency_aggregation_and_verification_queries(self):
        traces = [
            {
                "prompt": "Best citation tool",
                "engine": "chatgpt",
                "queries": ["AcmeTool pricing", "AcmeTool vs RivalX", "citation tool reviews"],
                "pulled_urls": ["https://acmetool.invalid/pricing", "https://rivalx.invalid/"],
                "cited_urls": ["https://acmetool.invalid/pricing"],
                "answer_text": "AcmeTool offers transparent pricing.",
            },
            {
                "prompt": "Best citation tool",
                "engine": "gemini",
                "queries": ["acmetool pricing", "AcmeTool official docs", "site:rivalx.invalid pricing"],
                "pulled_urls": ["https://acmetool.invalid/docs", "https://rivalx.invalid/pricing"],
                "cited_urls": ["https://acmetool.invalid/docs", "https://rivalx.invalid/pricing"],
                "answer_text": "AcmeTool is documented officially.",
            },
            {
                "prompt": "Best citation tool",
                "engine": "claude",
                "queries": ["AcmeTool pricing", "AcmeTool vs RivalX"],
                "pulled_urls": ["https://acmetool.invalid/pricing"],
                "cited_urls": [],
                "answer_text": "Consider AcmeTool.",
            },
        ]
        report = fanout.analyze_fanout(traces, brand="AcmeTool", domain="acmetool.invalid")
        self.assertEqual(report["summary"]["traces_analyzed"], 3)
        self.assertEqual(report["summary"]["recurring_queries"], 2)
        top_q = report["queries"]["unique"][0]
        self.assertEqual(top_q["query"], "AcmeTool pricing")
        self.assertEqual(top_q["count"], 3)
        self.assertEqual(top_q["trace_share_pct"], 100.0)
        self.assertEqual(top_q["engines"], ["chatgpt", "claude", "gemini"])
        self.assertEqual(report["verification_queries"][0], "AcmeTool pricing")
        self.assertEqual(report["verification_queries"][1], "AcmeTool vs RivalX")
        self.assertEqual(report["classification"]["bucket"], "CITED")

    def test_unspecified_target_still_computes_funnel(self):
        trace = {
            "queries": ["best widget pricing"],
            "pulled_urls": ["https://a.invalid/p", "https://b.invalid/p"],
            "cited_urls": ["https://a.invalid/p"],
        }
        report = fanout.analyze_fanout(trace)
        self.assertEqual(report["classification"]["bucket"], "UNSPECIFIED")
        self.assertEqual(report["summary"]["pulled_to_cited_rate_pct"], 50.0)

    def test_malformed_inputs_rejected(self):
        for bad in ([], {}, {"unrelated": 123}, "not-a-trace", 42, ["not-a-dict"], {"queries": 999}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                fanout.analyze_fanout(bad)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            empty_f = d / "empty.json"
            empty_f.write_text("   ", encoding="utf-8")
            with self.assertRaises(ValueError):
                fanout.load_trace_file(empty_f)

            bad_json = d / "bad.json"
            bad_json.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                fanout.load_trace_file(bad_json)

    def test_cli_roundtrip_repeatable_inputs_jsonl_and_fail_on_bucket(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            f1 = d / "trace1.json"
            f2 = d / "traces.jsonl"
            out_json = d / "report.json"
            out_md = d / "report.md"

            f1.write_text(
                json.dumps(
                    {
                        "prompt": "Check brand",
                        "engine": "chatgpt",
                        "search_model_queries": ["TargetCo pricing"],
                        "search_result_groups": [],
                        "content_references": [],
                    }
                ),
                encoding="utf-8",
            )
            f2.write_text(
                json.dumps(
                    {
                        "prompt": "Check brand again",
                        "engine": "gemini",
                        "queries": ["TargetCo pricing", "TargetCo reviews"],
                        "pulled_urls": ["https://g2.com/targetco"],
                        "cited_urls": ["https://g2.com/targetco"],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            rc = cli.main(
                [
                    "fanout",
                    "--input",
                    str(f1),
                    "--input",
                    str(f2),
                    "--brand",
                    "TargetCo",
                    "--domain",
                    "targetco.invalid",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                ]
            )
            self.assertEqual(rc, 0)
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["traces_analyzed"], 2)
            self.assertEqual(data["classification"]["bucket"], "IN_FANOUT_NOT_PULLED")
            md_text = out_md.read_text(encoding="utf-8")
            self.assertTrue(md_text.startswith("# Query Fan-Out Funnel Analysis:"))
            self.assertIn("IN_FANOUT_NOT_PULLED", md_text)

            rc_fail = cli.main(
                [
                    "fanout",
                    "--input",
                    str(f1),
                    "--brand",
                    "TargetCo",
                    "--domain",
                    "targetco.invalid",
                    "--fail-on-bucket",
                    "IN_FANOUT_NOT_PULLED",
                    "--json-out",
                    str(d / "fail.json"),
                ]
            )
            self.assertEqual(rc_fail, 1)


if __name__ == "__main__":
    unittest.main()
