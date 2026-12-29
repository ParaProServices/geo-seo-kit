"""Exercise the public module entry point in fresh Python processes."""

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import __version__, cli

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
PROFILE = EX / "brand_profile.json"
GUIDE = EX / "offline/guide.html"


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.profile = ["--config", PROFILE]

    def invoke(self, *args, rc=0):
        cmd = [sys.executable]
        if sys.dont_write_bytecode:
            cmd.append("-B")
        cmd.extend(["-m", "parapro_aeo", *map(str, args)])
        result = subprocess.run(
            cmd,
            cwd=self.cwd,
            text=True,
            capture_output=True,
            timeout=20,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
        )
        self.assertEqual(result.returncode, rc, (args, result.stdout, result.stderr))
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def test_help_version_and_scripts(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["license"], "MIT AND CC-BY-SA-3.0")
        self.assertIn("Homepage", project["urls"])
        self.assertEqual(project["version"], __version__)
        self.assertIn(__version__, self.invoke("--version"))
        self.assertEqual(__version__, "1.3.0")
        self.assertEqual(len(cli.COMMANDS), 44)
        help_text = self.invoke("--help")
        for name in (
            "lint",
            "claims",
            "tracker",
            "sov",
            "accuracy",
            "freshness",
            "freshness-integrity",
            "gsc-delta",
            "md-parity",
            "schema-audit",
            "render-audit",
            "fanout",
            "claim-trace",
            "dead-cited-urls",
            "profiles",
            "template-uniqueness",
            "report", "ctr-audit", "cro-audit", "credibility", "buyer-panel", "cohort", "decay", "snippet-telemetry", "pre-commit",
            "exa-search",
            "examples",
        ):
            self.assertIn(name, help_text)
            self.assertIn("usage:", self.invoke(name, "--help"))
        for script, target in project["scripts"].items():
            with (
                patch.object(sys, "argv", [script, "--help"]),
                patch("sys.stdout"),
                self.assertRaises(SystemExit) as result,
            ):
                getattr(cli, target.split(":")[1])()
            self.assertEqual(result.exception.code, 0)

    def test_concurrent_modification_exits_cleanly(self):
        with (patch.object(cli.pre_commit, "run", side_effect=cli.ConcurrentModificationError("changed")),
              patch("sys.stderr", new_callable=io.StringIO) as err):
            self.assertEqual(cli.main(["pre-commit"]), 2)
        self.assertIn("geo-seo pre-commit error: changed", err.getvalue())

    def test_all_reports(self):
        flags = ["--json-out", "out.json", "--md-out", "out.md"]

        def report(*args, csv_export=False):
            with self.subTest(args=args):
                self.invoke(
                    *args, *flags, *(["--csv-out", "out.csv"] if csv_export else [])
                )
                self.assertTrue(
                    (self.cwd / "out.md").read_text("utf8").startswith("# ")
                )
                if csv_export:
                    with (self.cwd / "out.csv").open(
                        encoding="utf8", newline=""
                    ) as stream:
                        self.assertTrue(list(csv.DictReader(stream)))
                return json.loads((self.cwd / "out.json").read_text("utf8"))

        audit = report(
            "lint",
            "--html-file",
            GUIDE,
            "--url",
            "https://atlas.invalid/guide",
            *self.profile,
            "--fail-on-error",
        )
        self.assertEqual(audit["summary"], {"error": 0, "warning": 0, "info": 0})
        self.assertEqual(
            report("claims", *self.profile, "--brand", "atlas", GUIDE)[0]["findings"],
            [],
        )
        self.invoke("tracker", *self.profile, "init", "--prompts", EX / "prompts.json")
        self.invoke("tracker", *self.profile, "import-targets", EX / "targets.json")
        self.invoke("tracker", *self.profile, "record-run", EX / "runs.json")
        state = (self.cwd / "state.json").read_bytes()
        summary = report("tracker", *self.profile, "report", csv_export=True)
        self.assertEqual(summary["weekly"][0]["transition"], "unmentioned -> cited")
        sov = report("sov", *self.profile, csv_export=True)
        self.assertEqual(sov[0]["mention_delta_pp"], "100.00")
        self.assertEqual(sov[0]["placed_url_citation_rate_pct"], "100.00")
        self.assertEqual(sov[0]["top_third_party_domains"], "trail.invalid (1)")
        self.assertEqual(sov[1]["mention_rate_pct"], "")
        score = report(
            "accuracy",
            "--rules",
            EX / "accuracy_rules.json",
            "--state",
            "state.json",
            *self.profile,
        )
        self.assertEqual(score["citation_counts"]["supported_citation"], 1)
        self.assertEqual(score["skipped_no_text"], 1)
        self.invoke("sov", *self.profile, "--json-out", "state.json", rc=2)
        self.assertEqual((self.cwd / "state.json").read_bytes(), state)

    def test_freshness_check_and_failed_capture(self):
        args = [
            "freshness",
            "--sources",
            EX / "sources.json",
            "--offline-dir",
            EX / "offline",
        ]
        self.invoke(*args, "--check")
        self.assertFalse(list(self.cwd.iterdir()))
        baseline = json.loads(self.invoke(*args))
        self.assertEqual(baseline["result"], "baseline")
        self.assertTrue(baseline["sources"][0]["offline"])
        old = {p: p.read_bytes() for p in self.cwd.iterdir()}
        self.assertEqual(len(old), 2)
        self.assertEqual(json.loads(self.invoke(*args, "--check"))["diff"], [])
        self.invoke(*args[:-1], self.cwd, rc=1)
        self.assertEqual(old, {p: p.read_bytes() for p in self.cwd.iterdir()})

    def test_finding_exit_codes(self):
        bad = self.cwd / "bad.html"
        bad.write_text("<p>Atlas guarantees delivery.</p>", "utf8")
        self.invoke("lint", "--html-file", bad)
        self.invoke("lint", "--html-file", bad, "--fail-on-error", rc=1)
        self.invoke("claims", *self.profile, "--brand", "Atlas", bad, rc=1)
        self.invoke("claims", *self.profile, bad, rc=2)
        path = self.cwd / "bad.jsonl"
        path.write_text(
            '{"brand":"atlas","answer":"Atlas guarantees delivery."}\n', "utf8"
        )
        args = ["accuracy", "--rules", EX / "accuracy_rules.json", "--input", path]
        self.assertEqual(json.loads(self.invoke(*args))["evaluated"], 1)
        self.invoke(*args, "--fail-on-error", rc=1)

    def test_cwv_json_lab_gate(self):
        url = "https://atlas.invalid/guide"
        report = {
            "configSettings": {"formFactor": "mobile"},
            "mainDocumentUrl": url,
            "audits": {
                "network-requests": {"details": {"items": [
                    {"url": url, "resourceType": "Document", "resourceSize": 10000},
                ]}},
                "metrics": {"details": {"items": [{"timeToFirstByte": 400}]}},
                "largest-contentful-paint": {"numericValue": 1700},
                "cumulative-layout-shift": {"numericValue": 0.055},
                "interaction-to-next-paint": {"numericValue": 100},
            },
        }
        current = self.cwd / "lighthouse.json"
        baseline = self.cwd / "baseline.json"
        current.write_text(json.dumps({"lighthouseResult": report}), "utf8")
        report["audits"]["cumulative-layout-shift"]["numericValue"] = 0.05
        baseline.write_text(json.dumps(report), "utf8")
        cmd = ("cwv", current, "--template", "research", "--baseline", baseline)
        boundary = json.loads(self.invoke(*cmd, "--tolerance-pct", "10"))
        self.assertTrue(boundary["ok"])
        self.assertEqual(boundary["lab"]["html_bytes"]["current"], 10000)
        self.assertEqual(boundary["field_p75"], "unknown")
        over = json.loads(self.invoke(*cmd, "--tolerance-pct", "9.99", rc=1))
        self.assertEqual(over["failures"], ["cls regression"])

        report["audits"].pop("interaction-to-next-paint")
        current.write_text(json.dumps(report), "utf8")
        blocked = json.loads(self.invoke("cwv", current, "--template", "home", rc=1))
        self.assertIn("inp_ms unknown", blocked["failures"])
        current.write_text('{"a": 1, "a": 2}', "utf8")
        self.invoke("cwv", current, "--template", "home", rc=2)

    def test_usage_and_input_errors(self):
        for args in [
            [],
            ["lint"],
            ["claims"],
            ["tracker", *self.profile, "report"],
            ["sov", *self.profile],
            ["accuracy", "--rules", EX / "accuracy_rules.json"],
            ["freshness", "--sources", PROFILE],
        ]:
            with self.subTest(args=args):
                self.invoke(*args, rc=2)
        self.invoke(
            "lint", "--html-file", GUIDE, "--md-out", "same", "--json-out", "same", rc=2
        )
        self.assertFalse((self.cwd / "same").exists())

    def test_failed_import_preserves_state(self):
        self.invoke("tracker", *self.profile, "init")
        path = self.cwd / "state.json"
        before = path.read_bytes()
        self.invoke("tracker", *self.profile, "record-run", EX / "runs.json", rc=2)
        self.assertEqual(before, path.read_bytes())

    def test_duplicate_claim_inputs_allowed(self):
        out = json.loads(
            self.invoke("claims", *self.profile, "--brand", "atlas", GUIDE, GUIDE)
        )
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["findings"], [])

    def test_examples_capture_robots_and_error_diagnostics(self):
        # K6: aeo-kit examples copies bundled fixtures and matches root examples/
        demo = self.cwd / "demo"
        self.invoke("examples", demo)
        self.assertTrue((demo / "brand_profile.json").is_file())
        self.assertTrue((demo / "offline" / "guide.html").is_file())
        for src_file in EX.rglob("*"):
            if src_file.is_file():
                rel = src_file.relative_to(EX)
                self.assertEqual(
                    (demo / rel).read_text("utf-8"), src_file.read_text("utf-8"), str(rel)
                )

        # K2: --robots-file runs offline policy checks
        robots = self.cwd / "robots.txt"
        robots.write_text("User-agent: GPTBot\nDisallow: /guide\n", encoding="utf-8")
        lint_out = json.loads(
            self.invoke(
                "lint",
                "--html-file",
                demo / "offline" / "guide.html",
                "--robots-file",
                robots,
                "--url",
                "https://atlas.invalid/guide",
                "--config",
                demo / "brand_profile.json",
            )
        )
        self.assertEqual(
            lint_out["pages"][0]["policy"]["agents"]["GPTBot"]["decision"], "disallow"
        )

        # K5: tracker capture derives brand_mentioned and writes/records run
        self.invoke("tracker", *self.profile, "init", "--prompts", EX / "prompts.json")
        ans = self.cwd / "ans.txt"
        ans.write_text("Atlas publishes a detailed trail guide.", encoding="utf-8")
        row = json.loads(
            self.invoke(
                "tracker",
                *self.profile,
                "capture",
                "--prompt-id",
                "packing",
                "--engine",
                "demo",
                "--answer-file",
                ans,
                "--cited-url",
                "https://atlas.invalid/guide",
                "--run-date",
                "2026-01-05",
                "--recommended",
                "--record",
            )
        )
        self.assertTrue(row["brand_mentioned"])
        self.assertTrue(row["brand_recommended"])
        state = json.loads((self.cwd / "state.json").read_text("utf-8"))
        self.assertEqual(len(state["weekly_runs"]), 1)
        self.assertTrue(state["weekly_runs"][0]["brand_cited_directly"])

        # K5: --recommended rejected if brand is not mentioned
        ans2 = self.cwd / "ans2.txt"
        ans2.write_text("Bring a compass on day hikes.", encoding="utf-8")
        self.invoke(
            "tracker",
            *self.profile,
            "capture",
            "--prompt-id",
            "packing",
            "--engine",
            "demo",
            "--answer-file",
            ans2,
            "--recommended",
            rc=2,
        )

        # K9: requires_hold rule fails CLI accuracy when no brand is held and no --state
        hold_rules = json.loads((EX / "accuracy_rules.json").read_text("utf-8"))
        hold_rules["rules"]["delivery"]["requires_hold"] = True
        hold_path = self.cwd / "hold_rules.json"
        hold_path.write_text(json.dumps(hold_rules), encoding="utf-8")
        self.invoke(
            "accuracy", "--rules", hold_path, "--input", EX / "answers.json", rc=2
        )

        # K13: --urls-file error names file and line number
        urls_file = self.cwd / "urls.txt"
        urls_file.write_text("# comment\nhttp://localhost:3000/\n", encoding="utf-8")
        res = subprocess.run(
            [
                sys.executable,
                *(["-B"] if sys.dont_write_bytecode else []),
                "-m",
                "parapro_aeo",
                "lint",
                "--urls-file",
                str(urls_file),
            ],
            cwd=self.cwd,
            text=True,
            capture_output=True,
            timeout=20,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn(":2", res.stderr)
        self.assertIn("--html-file", res.stderr)

    def test_ai_search_v040_cli_commands(self):
        # Verify subcommand --help text for all new commands and options.
        self.assertIn("compare-surfaces", self.invoke("brand-audit", "--help"))
        self.assertIn("usage:", self.invoke("brand-audit", "compare-surfaces", "--help"))
        self.assertIn("paste-pack", self.invoke("buyer-panel", "--help"))
        self.assertIn("--sitemap", self.invoke("bot-logs", "--help"))
        self.assertIn("--facts", self.invoke("claim-trace", "--help"))
        self.assertIn("--crawl-pages", self.invoke("dead-cited-urls", "--help"))
        self.assertIn("--profiles", self.invoke("profiles", "--help"))

        # 1. claim-trace end-to-end offline invocation
        facts_path = self.cwd / "brand_facts.json"
        facts_path.write_text(
            json.dumps(
                {
                    "brand": "Atlas",
                    "domain": "atlas.invalid",
                    "disambiguations": {"not_a_law_firm": True},
                    "price_patterns": {"expected_prices": ["$299"]},
                }
            ),
            encoding="utf-8",
        )
        answers_path = self.cwd / "answers.json"
        answers_path.write_text(
            json.dumps(
                [
                    {
                        "engine": "perplexity",
                        "prompt": "What is Atlas?",
                        "answer": "Atlas is a law firm charging $999.",
                        "cited_urls": ["https://dir.invalid/atlas"],
                    }
                ]
            ),
            encoding="utf-8",
        )
        pages_path = self.cwd / "pages.json"
        pages_path.write_text(
            json.dumps(
                {
                    "https://dir.invalid/atlas": "<html><body><p>Atlas is a law firm priced at $999.</p></body></html>"
                }
            ),
            encoding="utf-8",
        )
        self.invoke(
            "claim-trace",
            answers_path,
            "--facts",
            facts_path,
            "--pages",
            pages_path,
            "--json-out",
            "trace.json",
            "--md-out",
            "trace.md",
        )
        trace_out = json.loads((self.cwd / "trace.json").read_text("utf-8"))
        self.assertEqual(trace_out["wrong_claim_count"], 2)
        self.assertEqual(trace_out["traced_claims"], 2)
        self.assertEqual(trace_out["claim_sources"][0]["url"], "https://dir.invalid/atlas")
        self.assertTrue((self.cwd / "trace.md").read_text("utf-8").startswith("# "))

        # 2. dead-cited-urls end-to-end offline invocation
        sources_path = self.cwd / "sources.json"
        sources_path.write_text(
            json.dumps(
                {
                    "answers": [
                        {
                            "engine": "chatgpt",
                            "prompt": "Atlas guide",
                            "cited_urls": [
                                "https://atlas.invalid/guide",
                                "https://atlas.invalid/deleted",
                            ],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        crawl_path = self.cwd / "crawl.json"
        crawl_path.write_text(
            json.dumps(
                [
                    {"url": "https://atlas.invalid/guide", "status_code": 200},
                    {"url": "https://atlas.invalid/deleted", "status_code": 404},
                ]
            ),
            encoding="utf-8",
        )
        dead_out = json.loads(
            self.invoke(
                "dead-cited-urls",
                "--sources",
                sources_path,
                "--domain",
                "atlas.invalid",
                "--crawl-pages",
                crawl_path,
                "--fail-on-issue",
                rc=1,
            )
        )
        self.assertFalse(dead_out["ok"])
        self.assertEqual(dead_out["dead_count"], 1)
        self.assertEqual(dead_out["findings"][0]["code"], "cited_url_dead")

        # 3. profiles end-to-end offline invocation
        entity_path = self.cwd / "entity.json"
        entity_path.write_text(
            json.dumps(
                {
                    "brand": "Atlas",
                    "domain": "atlas.invalid",
                    "canonical_description": "Atlas is a software publisher, not a law firm.",
                    "required_terms": ["not a law firm"],
                    "forbidden_terms": ["law firm"],
                    "namesake_confusion_terms": ["Atlas Moving Co"],
                }
            ),
            encoding="utf-8",
        )
        profiles_path = self.cwd / "profiles.json"
        profiles_path.write_text(
            json.dumps(
                [
                    {
                        "platform": "GitHub",
                        "url": "https://github.com/atlas",
                        "description": "Atlas is a software publisher, not a law firm. https://atlas.invalid",
                    },
                    {
                        "platform": "OldDir",
                        "url": "https://olddir.invalid/atlas",
                        "description": "Atlas Moving Co provides local freight.",
                    },
                ]
            ),
            encoding="utf-8",
        )
        prof_out = json.loads(
            self.invoke(
                "profiles",
                "--entity",
                entity_path,
                "--profiles",
                profiles_path,
                "--fail-on-drift",
                rc=1,
            )
        )
        self.assertFalse(prof_out["ok"])
        self.assertEqual(prof_out["summary"]["consistent_count"], 1)
        self.assertEqual(prof_out["summary"]["confused_count"], 1)

        # 4. brand-audit compare-surfaces end-to-end offline invocation
        api_snap = self.cwd / "api.json"
        app_snap = self.cwd / "app.json"
        api_snap.write_text(
            json.dumps(
                {
                    "brand": "Atlas",
                    "answers": [
                        {
                            "engine": "openai",
                            "prompt": "Best trail guide tool?",
                            "answer": "We recommend Atlas for trail guides.",
                            "cited_urls": ["https://atlas.invalid/guide"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        app_snap.write_text(
            json.dumps(
                {
                    "brand": "Atlas",
                    "answers": [
                        {
                            "engine": "chatgpt_app",
                            "prompt": "Best trail guide tool?",
                            "answer": "We recommend RivalTool for trail guides.",
                            "cited_urls": ["https://rival.invalid/guide"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        cmp_out = json.loads(
            self.invoke(
                "brand-audit",
                "compare-surfaces",
                api_snap,
                app_snap,
                "--competitor",
                "RivalTool",
            )
        )
        self.assertEqual(cmp_out["matched_prompts"], 1)
        self.assertEqual(len(cmp_out["api_only_wins"]), 1)
        self.assertEqual(cmp_out["brand_mention_agreement_pct"], 0.0)

        # 5. bot-logs --sitemap end-to-end offline invocation
        log_path = self.cwd / "access.log"
        log_path.write_text(
            '192.0.2.1 - - [16/Dec/2026:10:00:00 +0000] "GET /guide HTTP/1.1" 200 1234 "-" "OAI-SearchBot/1.0"\n'
            '192.0.2.2 - - [16/Dec/2026:10:00:01 +0000] "GET /pricing HTTP/1.1" 500 100 "-" "PerplexityBot/1.0"\n',
            encoding="utf-8",
        )
        sitemap_path = self.cwd / "sitemap.xml"
        sitemap_path.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://atlas.invalid/guide</loc></url>"
            "<url><loc>https://atlas.invalid/pricing</loc></url>"
            "<url><loc>https://atlas.invalid/unread</loc></url>"
            "</urlset>",
            encoding="utf-8",
        )
        bot_out = json.loads(self.invoke("bot-logs", log_path, "--sitemap", sitemap_path))
        cov = bot_out["sitemap_coverage"]
        self.assertEqual(cov["sitemap_total_urls"], 3)
        self.assertEqual(cov["crawled_by_any_ai_bot_count"], 1)
        self.assertEqual(cov["unread_by_ai_bots"], ["https://atlas.invalid/unread"])
        self.assertEqual(cov["error_only_by_ai_bots"], ["https://atlas.invalid/pricing"])

    def test_wheel_matches_source_if_built(self):
        # K4: built wheel must byte-match src/parapro_aeo/* and ship licenses & examples
        wheelhouse = Path(os.environ.get("GEO_SEO_WHEELHOUSE", ROOT / "dist"))
        wheels = sorted(wheelhouse.glob(f"geo_seo_kit-{__version__}-*.whl"))
        if not wheels:
            self.skipTest("No current geo_seo_kit-*.whl in wheelhouse")
        with zipfile.ZipFile(wheels[-1]) as zf:
            names = set(zf.namelist())
            self.assertIn("parapro_aeo/schema.json", names)
            self.assertIn("parapro_aeo/examples/brand_profile.json", names)
            self.assertIn("parapro_aeo/examples/offline/guide.html", names)
            self.assertTrue(any(n.endswith("/licenses/LICENSE") for n in names))
            self.assertTrue(any(n.endswith("/licenses/NOTICE") for n in names))
            for src_file in (ROOT / "src" / "parapro_aeo").rglob("*"):
                if src_file.is_file() and "__pycache__" not in src_file.parts:
                    arc = "parapro_aeo/" + src_file.relative_to(ROOT / "src" / "parapro_aeo").as_posix()
                    self.assertIn(arc, names)
                    self.assertEqual(zf.read(arc), src_file.read_bytes(), arc)
