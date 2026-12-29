"""Offline unit and CLI tests for the Bing AI Performance export analyzer."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from parapro_aeo import bing_ai, cli
from parapro_aeo.common import DeadlineExceededError
from parapro_aeo.contract_validator import validate_artifact

QUERIES = """\ufeffGrounding Query,Intent,Topic,Citations,Citation Share
solar panels,Commercial,Solar Energy,"1,200",12.5%
solar rebates,Research,Solar Energy,300,40%
heat pumps,,,50,-
"""
PAGES = """Page,Citations
https://Example.com/solar#top,900
https://example.com/solar,100
https://example.com/heat,50
"""
CITATIONS = """Date,Citations,Cited Pages
2026-12-02,30,4
2026-12-01,20,3
"""
TOPICS = """Topic,Topic Size,Sites Cited,Queries
Solar Energy,10K - 50K,100+,1K
"""


def analyze(**kwargs):
    return bing_ai.analyze_bing_ai(kwargs.pop("exports"), **kwargs)


class BingAiTests(unittest.TestCase):
    def test_all_four_exports_are_normalized(self) -> None:
        report = analyze(exports={"queries": QUERIES, "pages": PAGES, "citations": CITATIONS, "topics": TOPICS})
        validate_artifact("bing-ai", report)
        self.assertEqual(report["schema"], "geo-seo-kit.bing-ai.v1")
        self.assertEqual(
            report["summary"],
            {
                "grounding_queries": 3,
                "query_citations": 1550,
                "cited_pages": 2,
                "page_citations": 1050,
                "days": 2,
                "daily_citations": 50,
                "average_cited_pages": 3.5,
                "topics": 1,
            },
        )
        self.assertEqual(
            report["queries"][0],
            {
                "query": "solar panels",
                "citations": 1200,
                "intent": "Commercial",
                "topic": "Solar Energy",
                "citation_share_pct": 12.5,
            },
        )
        self.assertIsNone(report["queries"][2]["citation_share_pct"])
        self.assertIsNone(report["queries"][2]["intent"])
        # The host is case-insensitive and a fragment is not a separate page.
        self.assertEqual(report["pages"][0], {"page": "https://example.com/solar", "citations": 1000})
        self.assertEqual([d["date"] for d in report["daily"]], ["2026-12-01", "2026-12-02"])
        self.assertEqual(report["query_topics"][0], {"label": "Solar Energy", "queries": 2, "citations": 1500})
        # Approximate topic figures stay as displayed. They are never turned into numbers.
        self.assertEqual(
            report["topic_portfolio"],
            [{"topic": "Solar Energy", "topic_size": "10K - 50K", "sites_cited": "100+", "queries": "1K"}],
        )
        self.assertTrue(any("sample" in note for note in report["notes"]))

    def test_missing_exports_are_null_not_zero(self) -> None:
        summary = analyze(exports={"pages": PAGES})["summary"]
        self.assertEqual(summary["cited_pages"], 2)
        self.assertIsNone(summary["grounding_queries"])
        self.assertIsNone(summary["daily_citations"])
        self.assertIsNone(summary["topics"])

    def test_unknown_header_is_refused_and_can_be_mapped_or_ignored(self) -> None:
        text = "Cited URL,Anzahl,Region\nhttps://example.com/a,7,US\n"
        with self.assertRaisesRegex(ValueError, r"unrecognized column.*Cited URL.*--map"):
            analyze(exports={"pages": text})
        mapped = [
            {"dataset": "pages", "field": "page", "header": "Cited URL"},
            {"dataset": "pages", "field": "citations", "header": "anzahl"},
            {"dataset": "pages", "field": "ignore", "header": "Region"},
        ]
        report = analyze(exports={"pages": text}, column_map=mapped)
        self.assertEqual(report["pages"], [{"page": "https://example.com/a", "citations": 7}])
        self.assertEqual(
            report["columns"],
            [
                {"dataset": "pages", "field": "page", "header": "Cited URL"},
                {"dataset": "pages", "field": "citations", "header": "Anzahl"},
            ],
        )

    def test_bad_maps_are_refused(self) -> None:
        for entry in (
            {"dataset": "nope", "field": "page", "header": "Page"},
            {"dataset": "pages", "field": "nope", "header": "Page"},
            {"dataset": "pages", "field": "page", "header": "Absent"},
            {"dataset": "topics", "field": "topic", "header": "Topic"},
        ):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                analyze(exports={"pages": PAGES}, column_map=[entry])

    def test_malformed_files_fail_closed(self) -> None:
        cases = {
            "empty": "  \n",
            "duplicate column": "Page,Page,Citations\nhttps://example.com/,a,1\n",
            "missing column": "Page\nhttps://example.com/\n",
            "short row": "Page,Citations\nhttps://example.com/\n",
            "long row": "Page,Citations\nhttps://example.com/,1,2\n",
            "text count": "Page,Citations\nhttps://example.com/,many\n",
            "locale count": "Page,Citations\nhttps://example.com/,1.234\n",
            "misplaced comma": 'Page,Citations\nhttps://example.com/,"1,23"\n',
            "negative": "Page,Citations\nhttps://example.com/,-1\n",
            "huge": "Page,Citations\nhttps://example.com/," + "9" * 40 + "\n",
            "other digits": "Page,Citations\nhttps://example.com/,\u0661\u0662\n",
            "script URL": "Page,Citations\njavascript:alert(1),1\n",
            "credentials": "Page,Citations\nhttps://user:pw@example.com/,1\n",
            "bad port": "Page,Citations\nhttps://example.com:x/,1\n",
            "nul": "Page,Citations\nhttps://example.com/\x00,1\n",
            "unclosed quote": 'Page,Citations\n"https://example.com/,1\n',
            "xlsx": "PK\x03\x04rest",
            "too long": "Page,Citations\n" + "x" * 1_000_001,
        }
        for name, text in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                analyze(exports={"pages": text})
        with self.assertRaisesRegex(ValueError, "row 3"):
            analyze(exports={"pages": "Page,Citations\nhttps://example.com/,1\nhttps://example.com/b,x\n"})

    def test_row_limit(self) -> None:
        rows = "".join(f"https://example.com/{i},1\n" for i in range(50_001))
        with self.assertRaises(ValueError):
            analyze(exports={"pages": "Page,Citations\n" + rows})

    def test_citation_share_unit_is_never_guessed(self) -> None:
        text = "Grounding Query,Citations,Citation Share\na,1,0.5\n"
        with self.assertRaisesRegex(ValueError, "citation-share-unit"):
            analyze(exports={"queries": text})
        for unit, expected in (("percent", 0.5), ("fraction", 50.0)):
            with self.subTest(unit=unit):
                report = analyze(exports={"queries": text}, citation_share_unit=unit)
                self.assertEqual(report["queries"][0]["citation_share_pct"], expected)
        with self.assertRaises(ValueError):
            analyze(exports={"queries": text.replace("0.5", "101%")})

    def test_date_format_is_never_guessed(self) -> None:
        text = "Date,Citations\n03/04/2026,1\n"
        with self.assertRaisesRegex(ValueError, "date-format"):
            analyze(exports={"citations": text})
        report = analyze(exports={"citations": text}, date_format="%d/%m/%Y")
        self.assertEqual(report["daily"], [{"date": "2026-04-03", "citations": 1, "cited_pages": None}])
        with self.assertRaisesRegex(ValueError, "more than once"):
            analyze(exports={"citations": "Date,Citations\n2026-12-01,1\n2026-12-01,2\n"})

    def test_options_and_deadline(self) -> None:
        for kwargs in ({"top": 0}, {"top": True}, {"top": 501}, {"citation_share_unit": "x"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                analyze(exports={"pages": PAGES}, **kwargs)
        for exports in ({}, {"other": PAGES}):
            with self.subTest(exports=exports), self.assertRaises(ValueError):
                analyze(exports=exports)
        with self.assertRaises(DeadlineExceededError):
            budget = bing_ai.DeadlineBudget.from_seconds(0.05)
            while True:
                budget.check("test")
        report = analyze(exports={"pages": PAGES}, top=1)
        self.assertEqual((len(report["pages"]), report["summary"]["cited_pages"]), (1, 2))

    def test_outputs_neutralize_formulas_and_markup(self) -> None:
        hostile = 'Grounding Query,Intent,Citations\n"=HYPERLINK(""https://x.example"")",<script>|x,3\n'
        report = analyze(exports={"queries": hostile})
        self.assertIn("'=HYPERLINK", bing_ai.render_csv(report))
        markdown = bing_ai.render_markdown(report)
        self.assertNotIn("<script>", markdown)
        self.assertIn("&lt;script&gt;\\|x", markdown)

    def test_cli_writes_reports_and_dashboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name, text in (("q", QUERIES + "</script><img src=x>,,,1,\n"), ("p", PAGES), ("c", CITATIONS), ("t", TOPICS)):
                (root / f"{name}.csv").write_text(text, encoding="utf-8")
            out = root / "bing.json"
            argv = ["bing-ai", "--queries", str(root / "q.csv"), "--pages", str(root / "p.csv"),
                    "--citations", str(root / "c.csv"), "--topics", str(root / "t.csv"),
                    "--json-out", str(out), "--md-out", str(root / "b.md"), "--csv-out", str(root / "b.csv")]
            self.assertEqual(cli.main(argv), 0)
            self.assertEqual(json.loads(out.read_text("utf-8"))["summary"]["grounding_queries"], 4)
            html = root / "report.html"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["report", "--input", str(out), "--html-out", str(html)]), 0)
            page = html.read_text("utf-8")
            self.assertIn("solar panels", page)
            self.assertNotIn("</script><img", page)

    def test_cli_map_syntax_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "p.csv"
            src.write_text("a=b:c,Citations\nhttps://example.com/,2\n", encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(cli.main(["bing-ai", "--pages", str(src), "--map", "pages:page=a=b:c"]), 0)
                self.assertEqual(cli.main(["bing-ai", "--pages", str(src)]), 2)
                self.assertEqual(cli.main(["bing-ai", "--pages", str(src), "--map", "page"]), 2)
                self.assertEqual(cli.main(["bing-ai"]), 2)
            self.assertEqual(json.loads(stdout.getvalue())["pages"][0]["citations"], 2)
            self.assertNotIn("Traceback", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
