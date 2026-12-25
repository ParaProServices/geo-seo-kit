"""Offline unit, CLI, security, and MCP tests for Bing Webmaster Tools backlink-gap analyzer."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from parapro_aeo import backlink_gap, cli
from parapro_aeo.common import DeadlineExceededError


OWN_DOMAINS_CSV = """\ufeffReferring Domain,Links
www.shared-press.example,2
own-only-blog.example,5
brand.example,10
"""

RIVAL_A_DOMAINS_CSV = """Referring Domain,Links
shared-press.example,6
high-value-journal.example,4
rival-a-only.example,3
brand.example,1
"""

RIVAL_B_DOMAINS_CSV = """Referring Domain;Backlinks
HIGH-VALUE-JOURNAL.EXAMPLE;7
shared-press.example;3
rival-b-only.example;2
"""

OWN_PAGES_CSV = """Source Url,Target Url,Anchor Text
https://www.shared-guide.example/tools,https://brand.example/docs,brand docs
https://own-fan.example/post,https://brand.example/,homepage
"""

RIVAL_A_PAGES_CSV = """Source Url,Target Url,Anchor Text
https://industry-hub.example/benchmarks,https://rival-a.example/benchmark,2026 benchmark guide
https://industry-hub.example/resources,https://rival-a.example/pricing,pricing calculator
https://www.shared-guide.example/tools,https://rival-a.example/docs,rival docs
https://formula-host.example/page,https://rival-a.example/x,=HYPERLINK("https://evil.example")
"""

RIVAL_B_PAGES_CSV = """Source Url,Target Url,Anchor Text
https://industry-hub.example/roundup,https://rival-b.example/report,2026 benchmark guide
https://niche-dir.example/list,https://rival-b.example/compare,comparison matrix
not-a-valid-url,,broken row
"""


class BacklinkGapTests(unittest.TestCase):
    def test_referring_domains_csv_multi_competitor_ranking_and_bom_semicolon(self) -> None:
        report = backlink_gap.analyze_backlink_gap(
            own_csvs=[OWN_DOMAINS_CSV],
            competitors=[
                {"label": "RivalA", "csv": RIVAL_A_DOMAINS_CSV},
                {"label": "RivalB", "csv": RIVAL_B_DOMAINS_CSV},
            ],
            own_domain="https://www.brand.example/path",
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["schema"], backlink_gap.BACKLINK_GAP_SCHEMA)
        self.assertEqual(report["own_domain"], "brand.example")

        summary = report["summary"]
        self.assertEqual(summary["own_referring_domains"], 2)
        self.assertEqual(summary["own_only_domain_count"], 1)
        self.assertEqual(summary["shared_domain_count"], 1)
        self.assertEqual(summary["total_gap_domains"], 3)
        self.assertEqual(summary["high_priority_gap_domains"], 1)

        gaps = report["gap_domains"]
        self.assertEqual(gaps[0]["domain"], "high-value-journal.example")
        self.assertEqual(gaps[0]["priority_tier"], "high")
        self.assertEqual(gaps[0]["competitors_linked"], ["RivalA", "RivalB"])
        self.assertEqual(gaps[0]["competitors_linked_count"], 2)
        self.assertEqual(gaps[0]["competitor_coverage_pct"], 100.0)
        self.assertEqual(gaps[0]["total_competitor_links"], 11)
        self.assertEqual(gaps[0]["links_by_competitor"], {"RivalA": 4, "RivalB": 7})

        self.assertEqual(gaps[1]["domain"], "rival-a-only.example")
        self.assertEqual(gaps[1]["priority_tier"], "medium")
        self.assertEqual(gaps[2]["domain"], "rival-b-only.example")
        self.assertEqual(gaps[2]["priority_tier"], "standard")

        shared = report["shared_domains"]
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0]["domain"], "shared-press.example")
        self.assertEqual(shared[0]["own_links"], 2)
        self.assertEqual(shared[0]["competitor_link_advantage"], 4)

    def test_referring_pages_csv_infers_own_domain_anchors_and_csv_formula_safety(self) -> None:
        report = backlink_gap.analyze_backlink_gap(
            own_csvs=[OWN_PAGES_CSV],
            competitors=[
                {"label": "RivalA", "csv": RIVAL_A_PAGES_CSV},
                {"label": "RivalB", "csv": RIVAL_B_PAGES_CSV},
            ],
        )
        self.assertEqual(report["own_domain"], "brand.example")
        self.assertEqual(report["summary"]["skipped_rows"], 1)
        self.assertTrue(any("skipped 1 malformed" in w for w in report["warnings"]))

        top_gap = report["gap_domains"][0]
        self.assertEqual(top_gap["domain"], "industry-hub.example")
        self.assertEqual(top_gap["competitors_linked_count"], 2)
        self.assertEqual(top_gap["total_competitor_links"], 3)
        self.assertIn("2026 benchmark guide", top_gap["sample_anchors"])
        self.assertEqual(report["anchor_themes"][0], {"anchor": "2026 benchmark guide", "count": 2})

        csv_out = backlink_gap.render_csv(report)
        self.assertIn("'=hyperlink(", csv_out)
        md_out = backlink_gap.render_markdown(report)
        self.assertIn("industry-hub.example", md_out)
        self.assertIn("Bing Webmaster Tools Competitor Backlink-Gap Report", md_out)

    def test_min_competitors_top_and_exclude_domains_filtering(self) -> None:
        report = backlink_gap.analyze_backlink_gap(
            own_csvs=[OWN_DOMAINS_CSV],
            competitors=[
                {"label": "RivalA", "csv": RIVAL_A_DOMAINS_CSV},
                {"label": "RivalB", "csv": RIVAL_B_DOMAINS_CSV},
            ],
            own_domain="brand.example",
            min_competitors=2,
            top=1,
            exclude_domains=["rival-a-only.example", "not a domain!"],
        )
        self.assertEqual([r["domain"] for r in report["gap_domains"]], ["high-value-journal.example"])
        self.assertEqual(report["summary"]["total_gap_domains"], 1)
        self.assertTrue(any("Ignored invalid exclude_domain" in w for w in report["warnings"]))

    def test_validation_rejects_bad_inputs_and_duplicate_labels(self) -> None:
        with self.assertRaises(ValueError):
            backlink_gap.parse_bing_backlinks_csv("ColA,ColB\n1,2\n", label="bad")
        with self.assertRaises(ValueError):
            backlink_gap.analyze_backlink_gap(
                own_csvs=[OWN_DOMAINS_CSV],
                competitors=[
                    {"label": "Dup", "csv": RIVAL_A_DOMAINS_CSV},
                    {"label": "Dup", "csv": RIVAL_B_DOMAINS_CSV},
                ],
            )
        with self.assertRaises(ValueError):
            backlink_gap.analyze_backlink_gap(
                own_csvs=[OWN_DOMAINS_CSV],
                competitors=[{"label": "RivalA", "csv": RIVAL_A_DOMAINS_CSV}],
                min_competitors=2,
            )

    def test_cli_end_to_end_writes_json_md_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            own_path = root / "own.csv"
            rival_a_path = root / "rival_a.csv"
            rival_b_path = root / "rival_b.csv"
            own_path.write_text(OWN_DOMAINS_CSV, encoding="utf-8")
            rival_a_path.write_text(RIVAL_A_DOMAINS_CSV, encoding="utf-8")
            rival_b_path.write_text(RIVAL_B_DOMAINS_CSV, encoding="utf-8")

            json_out = root / "gap.json"
            md_out = root / "gap.md"
            csv_out = root / "gap.csv"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = cli.main(
                    [
                        "backlink-gap",
                        "--own",
                        str(own_path),
                        "--competitor",
                        f"RivalA={rival_a_path}",
                        "--competitor",
                        str(rival_b_path),
                        "--own-domain",
                        "brand.example",
                        "--json-out",
                        str(json_out),
                        "--md-out",
                        str(md_out),
                        "--csv-out",
                        str(csv_out),
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["gap_domains"][0]["domain"], "high-value-journal.example")
            self.assertEqual(payload["gap_domains"][0]["competitors_linked"], ["RivalA", "rival_b"])
            self.assertIn("high-value-journal.example", md_out.read_text(encoding="utf-8"))
            self.assertIn("high-value-journal.example,high,2,100.0,11", csv_out.read_text(encoding="utf-8"))

    def test_mcp_tool_dispatch_and_timeout_budget(self) -> None:
        mcp_src = str(Path(__file__).resolve().parents[2] / "geo-seo-mcp" / "src")
        if mcp_src not in sys.path:
            sys.path.insert(0, mcp_src)
        from parapro_aeo_mcp.tools import call, validate

        args = {
            "own_csv": OWN_PAGES_CSV,
            "competitors": [
                {"label": "RivalA", "csv": RIVAL_A_PAGES_CSV},
                {"label": "RivalB", "csv": RIVAL_B_PAGES_CSV},
            ],
            "min_competitors": 2,
        }
        validate(args, backlink_gap.MCP_ANALYZE_BACKLINK_GAP_INPUT_SCHEMA)
        result = call("aeo_analyze_backlink_gap", args)
        self.assertTrue(result["ok"])
        self.assertEqual(result["schema"], backlink_gap.BACKLINK_GAP_SCHEMA)
        self.assertEqual(result["gap_domains"][0]["domain"], "industry-hub.example")
        self.assertIn("markdown_summary", result)

        with self.assertRaises(ValueError):
            backlink_gap.analyze_backlink_gap_mcp(
                own_csv=OWN_DOMAINS_CSV,
                competitors=[{"label": "RivalA", "csv": RIVAL_A_DOMAINS_CSV}],
                timeout_seconds=0.0,
            )

        from parapro_aeo.common import DeadlineBudget

        expired = DeadlineBudget(deadline=0.0, total_seconds=0.05)
        with self.assertRaises(DeadlineExceededError):
            backlink_gap.analyze_backlink_gap(
                own_csvs=[OWN_DOMAINS_CSV],
                competitors=[{"label": "RivalA", "csv": RIVAL_A_DOMAINS_CSV}],
                budget=expired,
            )


if __name__ == "__main__":
    unittest.main()
