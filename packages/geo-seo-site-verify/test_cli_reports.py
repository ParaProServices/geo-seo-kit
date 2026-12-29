"""Both verifier CLI commands produce consistent local artifacts."""

import io
import json
import os
import stat
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import aeo_site_setup_verifier as v
from parapro_aeo_site_verify import cli as site_cli
from verify_fixtures import HOST, SEED, OfflineSite


class CliReports(OfflineSite):
    def setUp(self):
        super().setUp()
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.json = self.directory / "report file.json"
        self.md = self.directory / "report file.md"
        self.outputs = ["--json-out", str(self.json), "--md-out", str(self.md)]

    def test_default_json_stdout_and_both_artifacts_even_on_strict_failure(self):
        for command in ("crawl", "verify-setup"):
            code, stdout = self.cli(command, SEED, "--strict", *self.outputs)
            self.assertEqual(code, 1)
            self.assertEqual(stdout, self.json.read_text("utf-8"))
            report = json.loads(stdout)
            markdown = self.md.read_text("utf-8")
            self.assertTrue(markdown.startswith("# Site verification\n"))
            self.assertIn(command, markdown)
            self.assertIn("Seed HTTP 200", markdown)
            self.assertIn("Suggested fix", markdown)
            for finding in report["findings"]:
                self.assertIn(finding["code"], markdown)
                self.assertIn(finding["severity"].upper(), markdown)
        self.assertEqual(set(self.directory.iterdir()), {self.json, self.md})

    def test_summary_is_stdout_only_and_preserves_json_payload(self):
        code, baseline = self.cli("verify-setup", SEED, "--format", "json")
        self.assertEqual(code, 0)
        code, summary = self.cli("verify-setup", SEED, "--format", "summary", *self.outputs)
        self.assertEqual(code, 0)
        self.assertEqual(self.json.read_text("utf-8"), baseline)
        self.assertIn(HOST, summary)
        self.assertIn("missing_viewport", summary)
        self.assertIn("Findings 2", summary)
        self.assertNotIn('"host"', summary)
        self.assertIn("## Findings", self.md.read_text("utf-8"))

    def test_clean_summary_and_seed_error(self):
        self.add("/", '<title>Example</title><meta name="viewport" content="width=device-width">'
                 '<h1>Example</h1><p>Example content.</p>', mime="text/html")
        code, summary = self.cli("crawl", SEED, "--strict", "--format", "summary", "--md-out", str(self.md))
        self.assertEqual(code, 0)
        self.assertIn("Findings 0", summary)
        self.assertIn("No findings reported.", self.md.read_text("utf-8"))
        self.assertFalse(self.json.exists())
        self.add("/", status=404)
        code, summary = self.cli("crawl", SEED, "--format", "summary", "--json-out", str(self.json))
        self.assertEqual(code, 1)
        self.assertIn("Seed HTTP 404", summary)
        self.assertEqual(json.loads(self.json.read_text("utf-8"))["pages"][0]["status"], 404)

    def test_incomplete_audit_and_sitemap_coverage_are_visible(self):
        self.add("/", '<a href="/next">next page</a>', mime="text/html")
        code, summary = self.cli(
            "crawl", SEED, "--format", "summary", "--max-pages", "1", "--check-orphans", "--strict",
        )
        self.assertEqual(code, 1)
        self.assertIn("Incomplete audit", summary)
        self.assertIn("crawl_limit_reached", summary)
        self.assertIn("Sitemaps checked 1", summary)

    def test_escapes_untrusted_markdown_and_html_preserves_utf8_and_json(self):
        report = v.crawl(SEED)
        message = "Café\n# Surprise\n<script>bad</script> ![x](https://other.invalid) \x1b[31m ¡sí!"
        report["findings"][0]["message"] = message
        with patch.object(v, "crawl", return_value=report):
            code, _ = self.cli("crawl", SEED, *self.outputs)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.json.read_text("utf-8"))["findings"][0]["message"], message)
        markdown = self.md.read_text("utf-8")
        self.assertIn("Café", markdown)
        self.assertIn("¡sí!", markdown)
        for value in ("\n# Surprise", "<script>", "![x](", "\x1b"):
            self.assertNotIn(value, markdown)

    def test_bad_output_paths_fail_before_audit(self):
        for options in (
            ["--md-out", str(self.json), "--json-out", str(self.json)],
            ["--json-out", str(self.directory)],
            ["--md-out", str(self.directory / "missing" / "report.md")],
            ["--format", "csv"],
        ):
            with self.subTest(options=options), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                self.cli("crawl", SEED, *options)
            self.assertEqual(exc.exception.code, 2)
        self.assertEqual(self.requests, [])

    def test_write_failure_does_not_truncate_previous_report_or_leave_temp_files(self):
        self.json.write_text("previous", encoding="utf-8")
        with (
            patch.object(Path, "replace", side_effect=PermissionError),
            redirect_stderr(io.StringIO()) as err,
            self.assertRaises(SystemExit) as exc,
        ):
            self.cli("verify-setup", SEED, *self.outputs)
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("could not write report files", err.getvalue())
        self.assertEqual(self.json.read_text("utf-8"), "previous")
        self.assertEqual(list(self.directory.iterdir()), [self.json])

    def test_allows_linked_parent_dir_but_rejects_linked_leaf_and_windows_reparse_target(self):
        with (
            patch.object(site_cli, "_is_linked_entry", side_effect=lambda p: p == self.json),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exc,
        ):
            self.cli("crawl", SEED, "--json-out", str(self.json))
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(self.requests, [])

        # Linked ancestor/parent directories (e.g. macOS /tmp -> /private/tmp, /var -> /private/var) succeed.
        with patch.object(site_cli, "_is_linked_entry", side_effect=lambda p: p == self.directory):
            code, _ = self.cli("verify-setup", SEED, "--json-out", str(self.json))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.json.read_text("utf-8"))["host"], HOST)
        self.json.unlink()

        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        with (
            patch.object(stat, "FILE_ATTRIBUTE_REPARSE_POINT", reparse_flag, create=True),
            patch.object(Path, "is_symlink", return_value=False),
            patch.object(Path, "is_junction", return_value=False, create=True),
            patch.object(os, "lstat", return_value=SimpleNamespace(st_file_attributes=reparse_flag)),
        ):
            self.assertTrue(site_cli._is_linked_entry(self.json))

    def test_write_reports_rechecks_links_and_rolls_back_first_file_on_second_failure(self):
        calls = {"n": 0}
        resolved_json = self.directory.resolve(strict=True) / self.json.name

        def flip_linked(path):
            if path in (self.json, resolved_json):
                calls["n"] += 1
                return calls["n"] > 2
            return False

        with (
            patch.object(site_cli, "_is_linked_entry", side_effect=flip_linked),
            redirect_stderr(io.StringIO()) as err,
            self.assertRaises(SystemExit) as exc,
        ):
            self.cli("verify-setup", SEED, *self.outputs)
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("could not write report files", err.getvalue())
        self.assertEqual(list(self.directory.iterdir()), [])

        orig_replace = Path.replace

        def fail_md(self_path, dst):
            if Path(dst).name == self.md.name:
                raise PermissionError("locked")
            return orig_replace(self_path, dst)

        with (
            patch.object(Path, "replace", fail_md),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exc,
        ):
            self.cli("verify-setup", SEED, *self.outputs)
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(list(self.directory.iterdir()), [])

        self.json.write_text("previous", encoding="utf-8")
        with (
            patch.object(Path, "replace", fail_md),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exc,
        ):
            self.cli("verify-setup", SEED, *self.outputs)
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(self.json.read_text("utf-8"), "previous")
        self.assertEqual(list(self.directory.iterdir()), [self.json])

        # Case-variant collision on case-insensitive POSIX filesystems rolls back the first write.
        self.json.unlink()
        with (
            patch.object(Path, "samefile", return_value=True),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exc,
        ):
            self.cli("verify-setup", SEED, *self.outputs)
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_mcp_never_accepts_files_or_cli_formats(self):
        for command in ("crawl", "verify-setup"):
            for key in ("format", "md_out", "json_out"):
                result = v.handle_tool(command, {"url": SEED, key: str(self.json)}, allowed_hosts={HOST})
                self.assertTrue(result["isError"])
        self.assertEqual(self.requests, [])
        self.assertFalse(self.json.exists())
