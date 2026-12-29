"""Offline integration tests for geo-seo report ingestion and weekly diffing."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from kit_cli import run_kit
from parapro_aeo_langgraph import cli, collect, graph
from parapro_aeo_langgraph.state import initial_state, read_baseline

URL = "https://example.invalid/guide"
PAGE = {
    "url": URL,
    "title": "Guide",
    "description": "Overview",
    "text": "Store pickup.",
}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lint = self.write("lint.json", {"pages": [PAGE]})
        self.config = self.root / "config.json"
        self.out = self.root / "digests"

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def collect(self, week, *flags, expected=0, output=None):
        args = [
            "--monitor-id",
            "demo",
            "--week",
            week,
            "--lint-json",
            str(self.lint),
            "--out",
            str(output or self.config),
            *map(str, flags),
        ]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(collect.main(args), expected, err.getvalue())
        return err.getvalue()

    def publish(self, week, expected, *flags):
        self.collect(week, *flags)
        args = ["--config", str(self.config), "--out-dir", str(self.out)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(args), expected, err.getvalue())
        stem = week + (".partial" if expected == 4 else "")
        return json.loads((self.out / f"{stem}.json").read_bytes())

    def kit_reports(self):
        html = self.root / "page.html"
        html.write_text(
            '<html><head><script type="application/ld+json">{"@type": "Product"}</script>'
            "</head><body><main><h1>Guide</h1><p>Store pickup.</p></main></body></html>",
            encoding="utf-8",
        )
        mirror = self.root / "mirror.md"
        mirror.write_text("# Different heading", encoding="utf-8")
        schema = self.root / "schema.json"
        parity = self.root / "parity.json"
        run_kit("schema-audit", "--html-file", html, "--url", URL, "--json-out", schema)
        run_kit(
            "md-parity",
            "--html-file",
            html,
            "--md-file",
            mirror,
            "--url",
            URL,
            "--json-out",
            parity,
        )
        answers = self.write(
            "answers.json",
            {
                "brand": "DemoShop",
                "answers": [
                    {
                        "engine": "test",
                        "prompt": "How does DemoShop work?",
                        "answer": "DemoShop offers instant pickup.",
                    }
                ],
            },
        )
        brand = self.root / "brand.json"
        run_kit(
            "brand-audit",
            "score",
            answers,
            "--forbidden-claim",
            "instant pickup",
            "--json-out",
            brand,
        )
        lighthouse = self.write(
            "mobile.json",
            {
                "configSettings": {"formFactor": "mobile"},
                "finalUrl": URL,
                "audits": {
                    "network-requests": {
                        "details": {
                            "items": [
                                {
                                    "resourceType": "Document",
                                    "url": URL,
                                    "resourceSize": 501,
                                },
                            ]
                        }
                    },
                    "metrics": {"details": {"items": [{"timeToFirstByte": 216}]}},
                    "largest-contentful-paint": {"numericValue": 2600},
                    "cumulative-layout-shift": {"numericValue": 0.02},
                },
            },
        )
        cwv = self.root / "cwv.json"
        cwv.write_bytes(run_kit("cwv", lighthouse, "--template", "home", expected=1))
        return [
            "--brand-audit-json",
            brand,
            "--schema-audit-json",
            schema,
            "--md-parity-json",
            parity,
            "--cwv-json",
            cwv,
            "--schema-audit-json",
            schema,
        ]

    def test_real_kit_reports_regress_once_without_changing_page_content(self):
        first = self.publish("2026-W50", 0)
        self.assertNotIn("audit_findings", first)  # Existing version 1 baseline.
        flags = self.kit_reports()
        current = self.publish("2026-W51", 5, *flags)
        self.assertEqual(current["freshness_diff"]["unchanged"], [URL])
        self.assertEqual(current["budget_steps_used"], 5)
        self.assertNotIn("source_findings", current)
        audits = current["audit_findings"]
        self.assertEqual(
            set(audits), {"brand-audit", "schema-audit", "md-parity", "cwv"}
        )
        self.assertRegex(
            audits["brand-audit"][0], r"^forbidden_claims \[[0-9a-f]{16}\]$"
        )
        self.assertIn(f"{URL} schema_missing_required_field", audits["schema-audit"])
        self.assertIn(f"{URL} md_h1_mismatch", audits["md-parity"])
        self.assertEqual(
            audits["cwv"],
            [f"{URL} home inp_ms unknown", f"{URL} home lcp_ms over budget"],
        )
        md = (self.out / "2026-W51.md").read_text(encoding="utf-8")
        for source, labels in audits.items():
            self.assertEqual(labels, sorted(set(labels)))
            self.assertIn(f"## {source}", md)
            for label in labels:
                self.assertIn(f"{source}: {label}", current["regressions"])
                self.assertIn(f"    {source}: {label}", md)
        for raw in (
            "Different heading",
            "instant pickup",
            "How does DemoShop",
            "Product",
        ):
            self.assertNotIn(
                raw, self.config.read_text(encoding="utf-8") + md + json.dumps(current)
            )
        self.assertEqual(self.publish("2026-W52", 0, *flags)["regressions"], [])
        partial = self.publish("2026-W53", 4, *flags, "--max-steps", "1")
        self.assertNotIn("audit_findings", partial)
        self.assertNotIn("source_findings", partial)
        self.assertEqual(partial["regressions"], [])

    def test_lint_http_and_pair_evidence_is_deduplicated_without_raw_errors(self):
        other = "https://example.invalid/es/guide"
        self.write(
            "lint.json",
            {
                "pages": [
                    PAGE
                    | {
                        "http": {"error": "synthetic transport detail", "status": None},
                        "findings": [
                            {
                                "code": "V02.fetch",
                                "message": "synthetic transport detail",
                            }
                        ],
                    },
                    PAGE | {"url": other, "http": {"status": 503}},
                ],
                "pairs": [
                    {"en": URL, "es": other, "findings": [{"code": "V11.unavailable"}]}
                ],
            },
        )
        result = self.publish("2026-W50", 0)
        self.assertEqual(
            result["lint_findings"],
            sorted(
                [
                    f"{URL} V02.fetch",
                    f"{other} V02.status",
                    f"{URL} {other} V11.unavailable",
                ]
            ),
        )
        self.assertNotIn(
            "synthetic transport detail", self.config.read_text(encoding="utf-8")
        )
        self.write(
            "lint.json",
            {
                "pages": [
                    PAGE | {"http": {"error": "failed"}},
                    PAGE | {"url": other, "http": {"error": "failed"}},
                ]
            },
        )
        self.assertEqual(
            self.publish("2026-W51", 5)["regressions"], [f"Lint: {other} V02.fetch"]
        )

    def test_unavailable_html_does_not_imply_missing_page_content(self):
        self.publish("2026-W50", 0)
        for code, http in (
            ("V02.fetch", {"error": "synthetic failure", "status": None}),
            ("V02.status", {"status": 503}),
            ("V02.content_type", {"status": 200}),
        ):
            with self.subTest(code=code):
                page = {"url": URL, "http": http, "findings": [{"code": code}]}
                self.write("lint.json", {"pages": [page]})
                digest = self.publish("2026-W51", 5)
                self.assertEqual(digest["lint_findings"], [f"{URL} {code}"])
                self.assertEqual(digest["regressions"], [f"Lint: {URL} {code}"])
        self.write("lint.json", {"pages": [{"url": URL, "http": {"status": 200}}]})
        self.assertEqual(
            self.publish("2026-W51", 5)["lint_findings"],
            [f"{URL} missing {field}" for field in ("title", "description", "text")],
        )

    def test_extra_findings_share_the_graph_budget_and_baseline_validation(self):
        flags = [
            "--schema-audit-json",
            self.write(
                "report.json",
                {
                    "findings": [
                        {"code": "schema_missing_jsonld", "url": "offline://page"},
                    ]
                },
            ),
        ]
        self.collect("2026-W50", *flags)
        state = initial_state(json.loads(self.config.read_bytes()))
        result = graph.run_audit(state)
        self.assertEqual(result, graph.LocalStateRunner().invoke(state))
        self.assertEqual(
            result["audit_findings"],
            {"schema-audit": ["offline://page schema_missing_jsonld"]},
        )
        for invalid in (
            None,
            {"unknown": []},
            {"schema-audit": "bad"},
            {"cwv": ["x\ny"]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                read_baseline(
                    cli.digest(result) | {"audit_findings": invalid}, "demo", "2026-W50"
                )
            data = json.loads(self.config.read_bytes())
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                initial_state(data | {"source_findings": invalid})

    def test_brand_verdicts_and_surface_differences_are_stable_across_input_order(self):
        report = {
            "verdict": "UNCHANGED",
            "brand": "DemoShop",
        }
        diff = self.write("diff.json", report)
        flags = ["--brand-audit-json", diff]
        first = self.publish("2026-W50", 0, *flags)
        self.assertEqual(first["audit_findings"], {"brand-audit": []})
        self.write("diff.json", report | {"verdict": "REGRESSED"})
        trend = self.write("trend.json", {"cumulative_verdict": "MIXED"})
        surfaces = self.write(
            "surfaces.json",
            {
                "divergent_prompts": [
                    {
                        "prompt": "Which shop?",
                        "divergence_reasons": ["mention_mismatch"],
                    }
                ]
            },
        )
        flags.extend(["--brand-audit-json", trend, "--brand-audit-json", surfaces])
        second = self.publish("2026-W51", 5, *flags)
        self.assertEqual(len(second["regressions"]), 3)
        self.assertIn("brand-audit: verdict REGRESSED", second["regressions"])
        self.assertIn("brand-audit: cumulative_verdict MIXED", second["regressions"])
        self.assertIn("mention_mismatch", json.dumps(second))
        self.assertNotIn("Which shop?", json.dumps(second))
        third = self.publish("2026-W52", 0, *flags[2:], *flags[:2])
        self.assertEqual(second["audit_findings"], third["audit_findings"])

    def test_optional_reports_share_local_strict_json_boundary(self):
        path = self.root / "bad.json"
        for raw in (
            b'{"findings": [], "findings": []}',
            b'{"findings": [], "ok": NaN}',
        ):
            path.write_bytes(raw)
            self.collect("2026-W50", "--schema-audit-json", path, expected=2)
            self.assertFalse(self.config.exists())
        err = self.collect(
            "2026-W50", "--cwv-json", "//example.invalid/share/cwv.json", expected=2
        )
        self.assertIn("local paths", err)
        self.assertFalse(self.config.exists())

    def test_malformed_reports_and_input_collisions_never_write(self):
        for source, report in (
            ("schema-audit", {"findings": [{"code": "x\ny"}]}),
            ("schema-audit", {"findings": [{"code": "md_heading_drift"}]}),
            ("schema-audit", {"findings": [], "ok": False}),
            ("md-parity", {"findings": "bad"}),
            (
                "md-parity",
                {"findings": [{"code": "md_x", "url": "https://user@example.invalid"}]},
            ),
            ("brand-audit", {"drift_findings": [{"issues": [False]}]}),
            ("brand-audit", {"answers": []}),
            ("cwv", {"url": URL, "template": "home", "failures": [], "ok": False}),
            ("cwv", {"url": URL, "template": "home", "failures": ["arbitrary prose"]}),
        ):
            with self.subTest(source=source, report=report):
                path = self.write("audit.json", report)
                self.collect("2026-W50", f"--{source}-json", path, expected=2)
                self.assertFalse(self.config.exists())
                err = self.collect(
                    "2026-W50", f"--{source}-json", path, expected=2, output=path
                )
                self.assertIn("overwrite", err)
                self.assertEqual(json.loads(path.read_bytes()), report)
        for invalid in (
            {"findings": None},
            {"findings": [{}]},
            {"http": {"status": True}},
        ):
            self.write("lint.json", {"pages": [PAGE | invalid]})
            self.collect("2026-W50", expected=2)
            self.assertFalse(self.config.exists())
