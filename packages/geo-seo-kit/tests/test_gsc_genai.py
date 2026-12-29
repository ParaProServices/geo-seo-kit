"""Offline unit and CLI tests for Search Console generative AI exports and the page join."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from parapro_aeo import cli, gsc_genai
from parapro_aeo.contract_validator import ContractValidationError, validate_artifact

SITE = "https://example.com"
# Response body published in Google's 9 December 2026 announcement.
OFFICIAL_RESPONSE = {
    "rows": [
        {"keys": ["https://example.com/guide"], "clicks": 420, "impressions": 12500, "ctr": 0.0336},
        {"keys": ["https://example.com/overview"], "clicks": 185, "impressions": 5000, "ctr": 0.037},
    ],
    "responseAggregationType": "byPage",
}
OFFICIAL_REQUEST = {
    "startDate": "2026-11-01", "endDate": "2026-11-30", "type": "web",
    "scope": "generativeAi", "dimensions": ["page"], "rowLimit": 10,
}
AI_PAGES = f"""Page,Clicks,Impressions,CTR
{SITE}/both,5,100,5%
{SITE}/unclicked,0,80,0%
{SITE}/unknown,0,10,0%
"""
ORGANIC = f"""Top pages,Clicks,Impressions,CTR,Position
{SITE}/both,50,1000,5%,3.1
{SITE}/unclicked,0,400,0%,8
{SITE}/bing-only,0,30,0%,9
{SITE}/uncited,70,900,7.8%,2
"""
BING = f"""Page,Citations
{SITE}/both,20
{SITE}/bing-only,9
"""


def source(content, **extra):
    return {"content": content if isinstance(content, str) else json.dumps(content), **extra}


def analyze(genai, **kwargs):
    return gsc_genai.analyze_gsc_genai(genai, **kwargs)


def envelope(response=None, site=SITE + "/", **request):
    return {"siteUrl": site, "request": {**OFFICIAL_REQUEST, **request}, "response": response or OFFICIAL_RESPONSE}


class GenAiSourceTests(unittest.TestCase):
    def test_official_api_sample(self) -> None:
        report = analyze([source(OFFICIAL_RESPONSE, dimensions=["page"])])
        validate_artifact("gsc-genai", report)
        dataset, = report["datasets"]
        self.assertEqual((dataset["clicks"], dataset["impressions"], dataset["ctr_pct"]), (605, 17500, 3.46))
        self.assertEqual(dataset["search_type"], "web")
        self.assertEqual(dataset["top"][0], {"keys": ["https://example.com/guide"], "clicks": 420, "impressions": 12500, "ctr_pct": 3.36})
        self.assertFalse(report["gap"]["ran"])

    def test_raw_response_needs_dimensions(self) -> None:
        with self.assertRaisesRegex(ValueError, "dimensions"):
            analyze([source(OFFICIAL_RESPONSE)])

    def test_saved_request_and_response(self) -> None:
        dataset, = analyze([source(envelope())])["datasets"]
        self.assertEqual((dataset["start_date"], dataset["end_date"]), ("2026-11-01", "2026-11-30"))
        self.assertEqual((dataset["property"], dataset["property_type"]), (SITE + "/", "url_prefix"))

    def test_request_must_state_the_scope_and_supported_values(self) -> None:
        bad_scope = envelope()
        del bad_scope["request"]["scope"]
        cases = [bad_scope, envelope(scope="overall"), envelope(type="image"), envelope(dimensions=["query"]),
                 envelope(dimensions=["brandedClassification"]), envelope(dimensions=["page", "page"]),
                 envelope(startDate="2026-05-17"), envelope(startDate="2026-12-01"), envelope(site="ftp://example.com")]
        for case in cases:
            with self.subTest(case=case["request"]), self.assertRaises(ValueError):
                analyze([source(case)])
        with self.assertRaisesRegex(ValueError, "conflict"):
            analyze([source(envelope(), search_type="discover")])

    def test_malformed_api_rows(self) -> None:
        good = OFFICIAL_RESPONSE["rows"][0]
        rows = [{**good, "position": 3.0}, {**good, "keys": []}, {**good, "keys": [1]}, {**good, "clicks": 1.5},
                {**good, "clicks": -1}, {**good, "clicks": True}, {**good, "ctr": 3.36}, {**good, "extra": 1},
                {**good, "impressions": None}, {**good, "keys": ["not a url"]}, "row"]
        for row in rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                analyze([source({"rows": [row]}, dimensions=["page"])])
        for text in ("[]", "[" * 200_000, "{", '{"rows": [{"clicks": NaN}]}', '{"error": {"code": 403}}', '{"rows": {}}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                analyze([source(text, dimensions=["page"])])

    def test_no_rows_is_a_valid_answer(self) -> None:
        dataset, = analyze([source({"responseAggregationType": "byPage"}, dimensions=["page"])])["datasets"]
        self.assertEqual((dataset["rows"], dataset["impressions"], dataset["ctr_pct"]), (0, 0, None))

    def test_csv_dimensions_and_impressions_only_export(self) -> None:
        report = analyze([source("Countries,Impressions\nusa,10\n"), source("Date,Clicks,Impressions\n2026-12-01,1,4\n")])
        first, second = report["datasets"]
        self.assertEqual((first["dimensions"], first["clicks"], first["ctr_pct"]), (["country"], None, None))
        self.assertEqual((second["dimensions"], second["clicks"], second["ctr_pct"]), (["date"], 1, 25.0))

    def test_missing_metric_stays_unknown_without_rows(self) -> None:
        for text, clicks in (("Page,Impressions\n", None), ("Page,Clicks,Impressions\n", 0)):
            with self.subTest(text=text):
                report = analyze([source(text)])
                dataset, = report["datasets"]
                self.assertEqual((dataset["rows"], dataset["clicks"], dataset["impressions"]), (0, clicks, 0))
                validate_artifact("gsc-genai", report)
        for header, impressions in (("brandedClassification,Clicks", None), ("brandedClassification,Clicks,Impressions", 0)):
            with self.subTest(header=header):
                report = analyze([source(AI_PAGES)], organic=[source(header + "\n")])
                self.assertEqual([(b["clicks"], b["impressions"]) for b in report["branded"]], [(0, impressions)] * 2)
                validate_artifact("gsc-genai", report)

    def test_csv_that_is_not_generative_ai_is_refused(self) -> None:
        for text, message in (
            ("Page,Clicks,Impressions,Position\nhttps://example.com/,1,2,3\n", "position"),
            ("Query,Clicks,Impressions\nx,1,2\n", "query"),
            ("Page,brandedClassification,Impressions\nhttps://example.com/,BRANDED,2\n", "brandedClassification"),
            ("Page,Sessions,Impressions\nhttps://example.com/,1,2\n", "unrecognized column"),
            ("Clicks,Impressions\n1,2\n", "dimension"),
            ("Date,Impressions\n2026-05-17,2\n", "2026-05-18"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                analyze([source(text)])
        with self.assertRaisesRegex(ValueError, "position"):
            analyze([source("Page,Impressions,Position\nhttps://example.com/,2,3\n")],
                    column_map=[{"dataset": "genai", "field": "ignore", "header": "Position"}])

    def test_platform_properties(self) -> None:
        site = "sc-creator-profile:tiktok.com/user/xyz"
        sites = {"siteEntry": [
            {"siteUrl": site, "permissionLevel": "siteOwner", "platformProperty": {"platform": "tiktok", "handle": "@xyz"}},
            {"siteUrl": SITE + "/", "permissionLevel": "siteOwner"},
        ]}
        post = "Page,Clicks,Impressions\nhttps://www.tiktok.com/@xyz/video/1,1,20\n"
        report = analyze([source(post, property=site), source(AI_PAGES, property="sc-domain:example.com")],
                         sites_json=json.dumps(sites))
        first, second = report["datasets"]
        self.assertEqual((first["property_type"], first["platform"], first["handle"]), ("platform", "tiktok", "@xyz"))
        self.assertEqual((second["property_type"], second["platform"]), ("domain", None))
        self.assertTrue(any("sc-domain:example.com" in w for w in report["warnings"]))
        # Without sites.list the platform is not inferred from the identifier.
        self.assertIsNone(analyze([source(post, property=site)])["datasets"][0]["platform"])
        for bad in ({"siteEntry": [{"siteUrl": site, "platformProperty": {"platform": "myspace"}}]}, {"sites": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                analyze([source(post, property=site)], sites_json=json.dumps(bad))

    def test_query_groups_use_the_five_published_ranges(self) -> None:
        text = ("Query group,Impressions,Impression share\nsolar cost,500,0\u201320%\nsolar tax,300,0% - 20%\n"
                "heat pumps,200,80-100%\nrare,20,\n")
        report = analyze([source(AI_PAGES)], query_groups_csv=text)
        validate_artifact("gsc-genai", report)
        self.assertEqual(report["query_groups"]["groups"][0],
                         {"group": "solar cost", "impressions": 500, "impression_share_range": "0-20%"})
        self.assertEqual(report["query_groups"]["ranges"], [
            {"range": "0-20%", "groups": 2, "impressions": 800}, {"range": "20-40%", "groups": 0, "impressions": 0},
            {"range": "40-60%", "groups": 0, "impressions": 0}, {"range": "60-80%", "groups": 0, "impressions": 0},
            {"range": "80-100%", "groups": 1, "impressions": 200}, {"range": "not shown", "groups": 1, "impressions": 20},
        ])
        for share in ("15%", "0-25%", "20-0%"):
            with self.subTest(share=share), self.assertRaises(ValueError):
                analyze([source(AI_PAGES)], query_groups_csv=f"Query group,Impressions,Impression share\na,1,{share}\n")


class GapTests(unittest.TestCase):
    def report(self, **kwargs):
        kwargs = {"organic": [source(ORGANIC)], "bing_pages_csv": BING, **kwargs}
        report = analyze([source(AI_PAGES)], **kwargs)
        validate_artifact("gsc-genai", report)
        return report

    def test_every_page_gets_one_status(self) -> None:
        gap = self.report()["gap"]
        self.assertTrue(gap["ran"])
        self.assertEqual(gap["citation_sources"], ["bing_ai_citations", "gsc_generative_ai_impressions"])
        self.assertEqual({r["page"].rsplit("/", 1)[1]: r["status"] for r in gap["pages"]}, {
            "both": "cited_clicked", "unclicked": "cited_unclicked", "bing-only": "cited_unclicked",
            "unknown": "cited_clicks_unknown", "uncited": "uncited",
        })
        self.assertEqual(gap["summary"], {
            "cited_unclicked": 2, "uncited": 1, "cited_clicks_unknown": 1, "cited_clicked": 1,
        })
        by_page = {r["page"]: r for r in gap["pages"]}
        self.assertEqual(by_page[SITE + "/both"], {
            "page": SITE + "/both", "status": "cited_clicked", "action": "keep_and_monitor", "bing_citations": 20,
            "ai_impressions": 100, "ai_clicks": 5, "organic_clicks": 50, "organic_impressions": 1000,
        })
        # A page that is not listed has no value. It is not reported as zero.
        self.assertIsNone(by_page[SITE + "/unknown"]["organic_clicks"])
        self.assertIsNone(by_page[SITE + "/uncited"]["bing_citations"])
        self.assertEqual(by_page[SITE + "/uncited"]["action"], "review_grounding_and_content")
        self.assertEqual(by_page[SITE + "/unclicked"]["action"], "improve_brand_and_snippet")

    def test_threshold_and_single_source(self) -> None:
        gap = self.report(max_clicks=50, bing_pages_csv=None)["gap"]
        self.assertEqual(gap["citation_sources"], ["gsc_generative_ai_impressions"])
        self.assertEqual(gap["summary"]["cited_unclicked"], 2)
        self.assertEqual(gap["summary"]["uncited"], 2)

    def test_zero_counts_are_not_citations(self) -> None:
        report = analyze([source("Page,Impressions\nhttps://example.com/uncited,0\n")], organic=[source(ORGANIC)],
                         bing_pages_csv="Page,Citations\nhttps://example.com/both,0\n")
        self.assertEqual(report["gap"]["summary"]["uncited"], 4)

    def test_join_needs_page_level_clicks(self) -> None:
        self.assertFalse(self.report(organic=None)["gap"]["ran"])
        report = analyze([source("Device,Impressions\nMOBILE,3\n")], organic=[source(ORGANIC)])
        self.assertFalse(report["gap"]["ran"])
        for organic in ("Query,Clicks\nx,1\n", "Page,Query,Clicks\nhttps://example.com/,x,1\n", "Device,Clicks\nMOBILE,1\n"):
            with self.subTest(organic=organic), self.assertRaises(ValueError):
                self.report(organic=[source(organic)])

    def test_overlapping_page_files_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "counted twice"):
            analyze([source(AI_PAGES), source(AI_PAGES)], organic=[source(ORGANIC)])
        analyze([source(AI_PAGES), source(AI_PAGES, search_type="discover")], organic=[source(ORGANIC)])

    def test_window_and_overlap_warnings(self) -> None:
        overall = {"rows": [{"keys": ["https://other.example/"], "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 1.0}]}
        organic = envelope(overall, scope="overall", startDate="2026-10-01")
        warnings = " ".join(analyze([source(envelope())], organic=[source(organic)])["warnings"])
        self.assertIn("different date ranges", warnings)
        self.assertIn("no page in common", warnings)
        self.assertIn("could not be compared", " ".join(self.report()["warnings"]))

    def test_branded_split_comes_only_from_overall_data(self) -> None:
        text = "brandedClassification,Clicks,Impressions\nBRANDED,30,100\nNON_BRANDED,10,300\n"
        report = self.report(organic=[source(ORGANIC), source(text)])
        self.assertEqual(report["branded"], [
            {"source": "organic[2]", "classification": "BRANDED", "clicks": 30, "impressions": 100, "ctr_pct": 30.0},
            {"source": "organic[2]", "classification": "NON_BRANDED", "clicks": 10, "impressions": 300, "ctr_pct": 3.33},
        ])
        self.assertEqual(report["gap"]["summary"]["cited_clicked"], 1)
        with self.assertRaises(ValueError):
            self.report(organic=[source(ORGANIC), source(text.replace("NON_BRANDED", "OTHER"))])

    def test_partial_data_warnings(self) -> None:
        filters = [{"filters": [{"dimension": "country", "expression": "usa"}]}]
        filtered = analyze([source(envelope(dimensionFilterGroups=filters))])
        validate_artifact("gsc-genai", filtered)
        self.assertIn("genai[1]: the saved request has filters", " ".join(filtered["warnings"]))
        self.assertNotIn("has filters", " ".join(analyze([source(envelope())])["warnings"]))
        rows = {"rows": [{"keys": ["BRANDED"], "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 1.0}]}
        for start, partial in (("2026-02-20", True), ("2026-02-21", False)):
            with self.subTest(start=start):
                branded = envelope(rows, scope="overall", dimensions=["brandedClassification"], startDate=start)
                warnings = " ".join(analyze([source(envelope())], organic=[source(branded)])["warnings"])
                self.assertEqual("branded data starts on 2026-02-21" in warnings, partial)

    def test_validator_refuses_inconsistent_gap(self) -> None:
        for path, value in ((("gap", "summary", "uncited"), 9), (("gap", "pages", 0, "status"), "uncited"),
                            (("gap", "pages", 0, "action"), "keep_and_monitor"), (("extra",), 1)):
            report = self.report()
            target = report
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ContractValidationError):
                validate_artifact("gsc-genai", report)

    def test_validator_refuses_counts_without_pages(self) -> None:
        report = self.report()
        report["gap"]["pages"] = []
        with self.assertRaisesRegex(ContractValidationError, "no page is listed"):
            validate_artifact("gsc-genai", report)
        report["gap"]["summary"] = dict.fromkeys(report["gap"]["summary"], 0)
        validate_artifact("gsc-genai", report)

    def test_limits(self) -> None:
        for kwargs in ({"top": 0}, {"max_clicks": -1}, {"max_clicks": True}, {"organic": [source(ORGANIC)] * 11}):
            with self.subTest(kwargs=list(kwargs)), self.assertRaises(ValueError):
                self.report(**kwargs)
        with self.assertRaises(ValueError):
            analyze([])
        gap = self.report(top=1)["gap"]
        self.assertEqual((len(gap["pages"]), gap["summary"]["cited_unclicked"]), (4, 2))

    def test_outputs_neutralize_markup(self) -> None:
        report = analyze([source("Country,Impressions\n<b>|x,1\n")], query_groups_csv="Query group,Impressions\n=1+1,5\n")
        markdown = gsc_genai.render_markdown(report)
        self.assertNotIn("<b>", markdown)
        self.assertIn("&lt;b&gt;\\|x", markdown)
        self.assertIn(SITE + "/unclicked", gsc_genai.render_csv(self.report()))


class CliTests(unittest.TestCase):
    def test_cli_and_dashboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name, text in (("ai.csv", AI_PAGES), ("organic.csv", ORGANIC), ("bing.csv", BING),
                               ("envelope.json", json.dumps(envelope(type="discover"))),
                               ("groups.csv", "Query group,Impressions\n</script><img src=x>,5\n")):
                (root / name).write_text(text, encoding="utf-8")
            out, html = root / "genai.json", root / "report.html"
            argv = ["gsc-genai", "--genai", f"{SITE}/={root / 'ai.csv'}", "--genai", str(root / "envelope.json"),
                    "--organic", str(root / "organic.csv"), "--bing-pages", str(root / "bing.csv"),
                    "--query-groups", str(root / "groups.csv"),
                    "--json-out", str(out), "--md-out", str(root / "g.md"), "--csv-out", str(root / "g.csv")]
            self.assertEqual(cli.main(argv), 0)
            report = json.loads(out.read_text("utf-8"))
            self.assertEqual(report["datasets"][0]["property"], SITE + "/")
            self.assertEqual(report["datasets"][1]["search_type"], "discover")
            # Local file paths stay out of the report.
            self.assertNotIn(root.name, out.read_text("utf-8"))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["report", "--input", str(out), "--html-out", str(html)]), 0)
            page = html.read_text("utf-8")
            self.assertIn("cited_unclicked", page)
            self.assertNotIn("</script><img", page)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(cli.main(["gsc-genai", "--genai", str(root / "missing.csv")]), 2)
                self.assertEqual(cli.main(["gsc-genai", "--genai", str(root / "organic.csv")]), 2)
            self.assertNotIn("Traceback", stderr.getvalue())

    def run_cli(self, *argv) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = cli.main([str(arg) for arg in argv])
            except SystemExit as exc:  # argparse usage errors
                code = exc.code
        return code, stderr.getvalue()

    def test_search_type_and_dimensions_belong_to_one_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # The word "request" as a value must not make a raw response look like a saved request.
            raw = {"rows": [{"keys": ["request"], "clicks": 1, "impressions": 2, "ctr": 0.5}]}
            for name, text in (("ai.csv", AI_PAGES), ("organic.csv", ORGANIC), ("raw.json", json.dumps(raw)),
                               ("saved.json", json.dumps(envelope(type="discover")))):
                (root / name).write_text(text, encoding="utf-8")
            ai, organic, response, saved, out = (
                root / name for name in ("ai.csv", "organic.csv", "raw.json", "saved.json", "out.json")
            )
            code, stderr = self.run_cli(
                "gsc-genai", "--genai", ai, "--search-type", "web", "--genai", ai, "--search-type", "webMultimodal",
                "--genai", saved, "--genai", response, "--dimensions", "country", "--search-type", "web",
                "--genai", response, "--dimensions", "device", "--search-type", "discover",
                "--organic", organic, "--search-type", "discover", "--json-out", out,
            )
            self.assertEqual((code, stderr), (0, ""))
            report = json.loads(out.read_text("utf-8"))
            self.assertEqual(
                [(d["search_type"], d["dimensions"]) for d in report["datasets"]],
                [("web", ["page"]), ("webMultimodal", ["page"]), ("discover", ["page"]), ("web", ["country"]), ("discover", ["device"])],
            )
            self.assertIn("No overall clicks were supplied for search type(s): web, webMultimodal", report["warnings"])
            for argv, message in (
                (("--search-type", "discover", "--genai", ai), "must follow"),
                (("--genai", ai, "--search-type", "web", "--search-type", "discover"), "given twice"),
                (("--genai", ai, "--search-type", "discover", "--organic", organic), "organic[1]: --search-type describes only"),
                (("--genai", ai, "--genai", response, "--dimensions", "country", "--search-type", "web"), "genai[1]: --search-type"),
                (("--genai", ai, "--search-type", "image"), "not available for scope"),
                (("--genai", saved, "--search-type", "web"), "conflicts with the saved request"),
                (("--genai", response), "state the dimensions"),
            ):
                with self.subTest(message=message):
                    code, stderr = self.run_cli("gsc-genai", *argv)
                    self.assertEqual(code, 2)
                    self.assertIn(message, stderr)

    def test_linked_inputs_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real, link = root / "real", root / "link"
            real.mkdir()
            (real / "in.csv").write_text(AI_PAGES, encoding="utf-8")
            if sys.platform == "win32":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], capture_output=True, check=True)
            else:
                link.symlink_to(real, target_is_directory=True)
            commands = [("bing-ai", flag, link / "in.csv") for flag in ("--queries", "--pages", "--citations", "--topics")]
            commands += [("gsc-genai", "--genai", link / "in.csv")]
            commands += [("gsc-genai", "--genai", real / "in.csv", flag, link / "in.csv")
                         for flag in ("--organic", "--bing-pages", "--query-groups", "--sites")]
            for argv in commands:
                with self.subTest(argv=argv[:-1]):
                    code, stderr = self.run_cli(*argv)
                    self.assertEqual(code, 2)
                    self.assertIn("Refusing linked input", stderr)


if __name__ == "__main__":
    unittest.main()
