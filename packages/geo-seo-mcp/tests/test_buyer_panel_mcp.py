"""MCP tests for aeo_audit_buyer_panel."""

import unittest

from parapro_aeo_mcp.tools import call, catalogue


def _panel():
    return {
        "brand": "ExampleApp",
        "domain": "exampleapp.org",
        "locale": "us-en",
        "competitors": {"RivalCo": {"domain": "rivalco.example"}},
        "capabilities": ["cap-core"],
        "banned_job_words": ["exampleapp", "software"],
        "prompts": [
            {
                "id": "cat-01",
                "cohort": "category",
                "type": "best",
                "cap_ids": ["cap-core"],
                "samples": 3,
                "prompt": "best compliance filing software for small teams",
            },
            {
                "id": "job-01",
                "cohort": "job",
                "type": "howto",
                "cap_ids": ["cap-core"],
                "samples": 3,
                "prompt": "how do small teams prepare compliance filings without errors",
            },
        ],
    }


class TestBuyerPanelMCP(unittest.TestCase):
    def test_tool_registered_and_read_only(self):
        entry = [t for t in catalogue() if t["name"] == "aeo_audit_buyer_panel"]
        self.assertEqual(len(entry), 1)
        self.assertTrue(entry[0]["annotations"]["readOnlyHint"])
        self.assertFalse(entry[0]["annotations"]["openWorldHint"])

    def test_validate_score_and_diff_via_mcp(self):
        panel = _panel()
        val = call("aeo_audit_buyer_panel", {"mode": "validate", "panel": panel})
        self.assertTrue(val["ok"])

        scored = call(
            "aeo_audit_buyer_panel",
            {
                "mode": "score",
                "panel": panel,
                "answers": [
                    {
                        "engine": "claude",
                        "prompt_id": "cat-01",
                        "text": "ExampleApp is recommended for compliance filings at https://exampleapp.org/guide.",
                        "recommended": ["ExampleApp"],
                        "cited_urls": ["https://exampleapp.org/guide"],
                    },
                    {
                        "engine": "perplexity",
                        "prompt_id": "job-01",
                        "text": "RivalCo helps teams prepare filings cleanly at https://rivalco.example/start.",
                        "recommended": ["RivalCo"],
                        "cited_urls": ["https://rivalco.example/start"],
                    },
                ],
            },
        )
        self.assertEqual(scored["summary"]["words_gap_recommended_pp"], 100.0)
        self.assertEqual(scored["summary"]["loss_taxonomy"]["not_in_running"], 1)

        diff = call("aeo_audit_buyer_panel", {"mode": "diff", "baseline": scored, "current": scored})
        self.assertTrue(diff["series_compatible"])
        self.assertEqual(diff["overall"]["levels"]["recommendation"]["status"], "WITHIN_NOISE_FLOOR")

    def test_score_reports_repeated_runs_and_brand_seats(self):
        panel = _panel()
        panel["prompts"][0]["cluster"] = "filing tools"
        answers = [
            {
                "engine": "claude",
                "prompt_id": pid,
                "sample_index": run,
                "text": "Compare the options before choosing.",
                "recommended": ["RivalCo", "NewCo Inc."],
                "cited_urls": [url],
            }
            for pid, urls in (
                ("cat-01", ["https://exampleapp.org/guide"] * 3),
                ("job-01", ["https://reviews.example/list"] * 3),
            )
            for run, url in enumerate(urls, 1)
        ]
        scored = call("aeo_audit_buyer_panel", {"mode": "score", "panel": panel, "answers": answers})
        overall = scored["sampling"]["overall"]
        # Shares 1 and 0 over two prompts: limits 1/2 -+ z / (2 sqrt(2 + z^2)).
        self.assertEqual(
            (overall["mean_citation_share_pct"], overall["ci95_low_pct"], overall["ci95_high_pct"]),
            (50.0, 9.5, 90.5),
        )
        self.assertEqual(
            [(r["cluster"], r["distinct_brand_seats"]) for r in scored["brand_seats"]["by_query_cluster"]],
            [("filing tools", 3), ("job", 2)],
        )

    def test_rejects_missing_mode_or_missing_payload(self):
        with self.assertRaises(ValueError):
            call("aeo_audit_buyer_panel", {})
        with self.assertRaises(ValueError):
            call("aeo_audit_buyer_panel", {"mode": "validate"})


if __name__ == "__main__":
    unittest.main()
