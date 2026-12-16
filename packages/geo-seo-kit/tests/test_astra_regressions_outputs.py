"""Offline CLI, publication and generated-file contracts."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from parapro_aeo import cli, gsc, nextjs_scaffold, tracker

EX = Path(__file__).resolve().parents[1] / "examples"
SITE = dict(site_name='Atlas "Guide"', site_url="https://example.invalid", description='Say "hello"')


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def invoke(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            rc = cli.main(list(map(str, args)))
        if rc == 2:
            self.assertTrue(err.getvalue())
        return rc

    def test_prioritize_input(self):
        path = self.root / "site.json"
        path.write_bytes(b'{"findings":[]}')
        self.assertEqual(self.invoke("prioritize", "--site-verify", path, "--json-out", path), 2)
        self.assertEqual(path.read_bytes(), b'{"findings":[]}')

    def test_archive_property(self):
        archive = self.root / "archive.json"
        rows = [{"query": "how much", "clicks": 1}]
        gsc.archive_gsc_snapshot(archive, rows, snapshot_date="2026-01-01", site="a.invalid")
        before = archive.read_bytes()
        rows[0]["clicks"] = 2
        with self.assertRaises(ValueError):
            gsc.archive_gsc_snapshot(archive, rows, snapshot_date="2026-01-01", site="b.invalid")
        self.assertEqual(archive.read_bytes(), before)

    def test_duplicate_snippet(self):
        state = tracker.defaults(tracker.SCHEMA["properties"])
        tracker.add_prompts(state, json.loads((EX / "prompts.json").read_bytes()))
        row = json.loads((EX / "runs.json").read_bytes())[1]
        for run in (row, {k: v for k, v in row.items() if k != "answer_snippet"}):
            tracker.record_runs(state, [run], {"atlas": "atlas.invalid"}, ["demo"])
        self.assertEqual(state["weekly_runs"][0].get("answer_snippet"), row["answer_snippet"])

    def test_failed_capture(self):
        args = ("tracker", "--config", EX / "brand_profile.json", "--state", self.root / "state.json")
        self.assertEqual(self.invoke(*args, "init", "--prompts", EX / "prompts.json"), 0)
        answer = self.root / "answer.txt"
        output = self.root / "capture.json"
        capture = (*args, "capture", "--prompt-id", "packing", "--engine", "demo",
                   "--answer-file", answer, "--not-recommended", "--run-date", "2026-01-05",
                   "--record", "--out", output)
        answer.write_text("Atlas", encoding="utf-8")
        self.assertEqual(self.invoke(*capture), 0)
        before = output.read_bytes()
        answer.write_text("No mention", encoding="utf-8")
        self.assertEqual(self.invoke(*capture), 2)
        self.assertEqual(output.read_bytes(), before)

    def linked_output(self, name):
        dest = self.root / "out"
        dest.mkdir()
        other = self.root / "other"
        other.mkdir()
        try:
            (dest / name).symlink_to(other, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")
        return dest, other

    def test_examples_subdir(self):
        dest, other = self.linked_output("offline")
        self.assertEqual(self.invoke("examples", dest), 2)
        self.assertFalse(list(other.iterdir()))

    def test_scaffold_subdir(self):
        dest, other = self.linked_output("app")
        with self.assertRaises(ValueError):
            nextjs_scaffold.write_scaffold(dest, **SITE)
        self.assertFalse(list(other.iterdir()))

    def test_scaffold_collision(self):
        rc = self.invoke("nextjs-scaffold", "--site-name", "Atlas", "--site-url", SITE["site_url"],
                         "--description", "Maps", "--out-dir", self.root,
                         "--json-out", self.root / "app/robots.ts")
        self.assertEqual(rc, 2)
        self.assertFalse(list(self.root.iterdir()))

    def test_scaffold_origin(self):
        with self.assertRaises(ValueError):
            nextjs_scaffold.generate_nextjs_files(**{**SITE, "site_url": "https://demo@example.invalid"})

    def test_scaffold_links(self):
        files = nextjs_scaffold.generate_nextjs_files(**SITE, routes=["/plans"])
        for path in ("app/llms.txt/route.ts", "app/index.md/route.ts"):
            self.assertIn("- [/plans](https://example.invalid/plans)", files[path])

    def test_scaffold_quotes(self):
        files = nextjs_scaffold.generate_nextjs_files(**SITE)
        for path in ("app/llms.txt/route.ts", "app/index.md/route.ts"):
            self.assertIn(json.dumps('# Atlas "Guide"'), files[path])
            self.assertIn(json.dumps('> Say "hello"'), files[path])

    def test_jsonld_escape(self):
        source = nextjs_scaffold.generate_nextjs_files(**SITE)["components/JsonLd.tsx"]
        self.assertIn(r'replace(/</g, "\\u003c")', source)

    def test_pair_errors(self):
        path = self.root / "lint.json"
        pair = {"en": "https://example.invalid/", "es": "https://example.invalid/es",
                "findings": [{"code": "V11.unavailable", "severity": "error"}]}
        path.write_text(json.dumps({"pages": [], "pairs": [pair], "language_pair": ["en", "es"]}))
        self.assertEqual(self.invoke("ci-gate", path), 1)

    def test_large_csv(self):
        path = self.root / "large.csv"
        path.write_bytes(b"Query\r\n" + b"a" * (csv.field_size_limit() + 1))
        self.assertEqual(self.invoke("gsc", "mine", path), 2)

    def test_null_options(self):
        path = self.root / "null.json"
        path.write_bytes(b"null")
        report = self.root / "report.json"
        url = "https://example.invalid/"
        report.write_text(json.dumps({
            "configSettings": {"formFactor": "mobile"}, "mainDocumentUrl": url,
            "audits": {
                "network-requests": {"details": {"items": [
                    {"url": url, "resourceType": "Document", "resourceSize": 10000},
                ]}},
                "metrics": {"details": {"items": [{"timeToFirstByte": 400}]}},
                "largest-contentful-paint": {"numericValue": 1700},
                "cumulative-layout-shift": {"numericValue": 0.055},
                "interaction-to-next-paint": {"numericValue": 100},
            },
        }))
        args = ("cwv", report, "--template", "research")
        self.assertEqual(self.invoke(*args), 0)
        for option in ("--baseline", "--budgets"):
            with self.subTest(option=option):
                self.assertEqual(self.invoke(*args, option, path), 2)

    def test_invalid_utf8(self):
        path = self.root / "invalid.csv"
        path.write_bytes(b"Query\n\xff")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["gsc", "mine", str(path)]), 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("UTF-8", err.getvalue())
