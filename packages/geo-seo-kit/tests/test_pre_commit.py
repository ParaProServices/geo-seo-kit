"""Pre-commit checks use only a disposable Git index and the installed Kit API."""

import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from parapro_aeo import cli, pre_commit

NOINDEX = "<meta name=robots content=noindex>"
CLEAN = '<html><head><link rel="canonical" href="https://example.org/"></head></html>'
LIMIT = 512 * 1024


class MarkupTests(unittest.TestCase):
    def test_guard_scan_budget(self):
        for token, size in (("<meta name=robots ", 65536), ("<!--", 131072)):
            with self.subTest(token=token):
                text = (token * (size // len(token) + 1))[:size]
                start = time.perf_counter()
                self.assertEqual(self.codes(text), [])
                self.assertLess(time.perf_counter() - start, 0.25)

    def test_malformed_prefix_does_not_hide_findings(self):
        for prefix in ("<!--", "<meta name=robots ", "<link rel=", "<script type=application/ld+json "):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.codes(prefix * 50 + NOINDEX), ["accidental_noindex"])
        nested = '<script type=application/ld+json>' + "[" * 200000 + "</script>"
        self.assertEqual(self.codes(nested), ["invalid_jsonld"])

    def test_sibling_scan_budgets(self):
        for name, token in (("page.tsx", "robots: { "), ("page.tsx", "alternates: { "),
                            ("index.html", "<script type=application/ld+json>"),
                            ("index.html", "<link rel=canonical "), ("next.config.js", "/* "),
                            ("_headers", "\n")):
            with self.subTest(token=token):
                prefix = "export const metadata = " if name == "page.tsx" else "<html>"
                text = prefix + token * (32768 // len(token))
                start = time.perf_counter()
                self.assertNotIn("accidental_noindex", self.codes(text, name))
                self.assertLess(time.perf_counter() - start, 0.25)

    def test_attribute_boundaries_and_multiple_scripts(self):
        self.assertEqual(self.codes('<meta data-name="robots" content=noindex>'), [])
        self.assertEqual(self.codes('<html><link data-rel=canonical>'), ["missing_canonical"])
        self.assertEqual(self.codes('<html><link rel="alternate CANONICAL">'), [])
        script = "<script type=application/ld+json>{}</script>"
        self.assertEqual(self.codes(script.format("{}") + script.format("broken")), ["invalid_jsonld"])

    def test_disk_read_is_bounded(self):
        with TemporaryDirectory() as tmp:
            page = Path(tmp) / "index.html"
            page.write_bytes(b"x" * (LIMIT + 50))
            with patch.object(Path, "open") as opened:
                stream = opened.return_value.__enter__.return_value
                stream.read.return_value = b"x" * (LIMIT + 1)
                report = pre_commit.check_files([str(page)])
                stream.read.assert_called_once_with(LIMIT + 1)
            self.assertEqual(report["oversized_files"][0]["size_bytes"], LIMIT + 50)

    def codes(self, content, name="index.html"):
        findings = pre_commit.inspect_markup(content, Path(name).suffix, filename=name)
        return [item["code"] for item in findings]

    def test_robots_directives_and_comments(self):
        for meta in (
            NOINDEX,
            '<meta name="robots" content="noindex, follow">',
            "<META content='NONE' name='googlebot'>",
            "<meta content=noindex,nofollow name=robots />",
        ):
            with self.subTest(meta=meta):
                self.assertEqual(self.codes(meta), ["accidental_noindex"])
                self.assertEqual(self.codes(f"<!--\n{meta}\n-->"), [])
        self.assertEqual(self.codes('<meta name="robots" content="index, max-image-preview:none">'), [])
        self.assertEqual(self.codes('<meta name="description" content="noindex">'), [])

    def test_headers(self):
        headers = {
            "_headers": "/*\n  X-Robots-Tag: googlebot: noindex",
            "vercel.json": '{"headers":[{"key":"X-Robots-Tag",\n"value":"none"}]}',
            "netlify.toml": '[headers.values]\nX-Robots-Tag = "noindex"',
            "next.config.js": "{key:'X-Robots-Tag', value:'noindex'}",
            "next.config.mjs": "{value:'googlebot: noindex', key:'X-Robots-Tag'}",
            "next.config.ts": "{key:'X-Robots-Tag', value:'none'}",
        }
        for name, content in headers.items():
            with self.subTest(name=name):
                self.assertEqual(self.codes(content, name), ["accidental_noindex"])
        for name in ("_headers", "netlify.toml"):
            self.assertEqual(self.codes("# X-Robots-Tag: noindex\nX-Robots-Tag: index # noindex", name), [])
        self.assertEqual(self.codes("// X-Robots-Tag: noindex\n/* X-Robots-Tag: none */", "next.config.js"), [])

    def test_next_metadata_and_jsonld(self):
        blocked = "export const metadata = { robots: { index: false } }"
        for suffix in ("tsx", "jsx", "ts"):
            self.assertEqual(self.codes(blocked, f"page.{suffix}"), ["accidental_noindex", "missing_canonical"])
        self.assertEqual(self.codes("export const metadata = { alternates: { canonical: '/' } }", "page.tsx"), [])
        script = '<script type="application/ld+json">{}</script>'
        for body in ("", "{broken"):
            self.assertEqual(self.codes(script.format(body)), ["invalid_jsonld"])
        self.assertEqual(self.codes(script.format("{}")), [])
        self.assertEqual(self.codes(script.format("{JSON.stringify(data)}"), "page.tsx"), [])


class StagedTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.enterContext(patch.dict(os.environ))
        for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
            os.environ.pop(key, None)
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, timeout=15)

    def stage(self, name, text):
        path = self.repo / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")
        self.git("update-index", "--add", "--", name)
        return path

    def test_index_wins_over_working_tree_in_both_directions(self):
        self.stage("bad.html", NOINDEX).write_text(CLEAN, encoding="utf-8")
        self.stage("good.htm", CLEAN).write_text(NOINDEX, encoding="utf-8")
        self.stage("ignore.txt", NOINDEX)
        data = pre_commit.check_staged_repo(self.repo, strict=True)
        self.assertEqual(data["checked_files"], ["bad.html", "good.htm"])
        self.assertEqual([(v["path"], v["code"]) for v in data["violations"]], [("bad.html", "accidental_noindex")])
        disk = pre_commit.check_files(["bad.html", "good.htm"], repo_dir=self.repo)
        self.assertEqual([v["path"] for v in disk["violations"]], ["good.htm"])

    def test_staged_markup_and_configuration(self):
        self.stage("comment.html", f"<!-- {NOINDEX} -->{CLEAN}")
        self.stage("page.html", '<meta name="robots" content="noindex">')
        self.stage("public/_headers", "/*\n X-Robots-Tag: noindex")
        self.stage("page.mdx", '<script type="application/ld+json">oops</script>')
        data = pre_commit.check_staged_repo(self.repo, strict=True)
        self.assertEqual({v["path"]: v["code"] for v in data["violations"]}, {
            "page.html": "accidental_noindex",
            "public/_headers": "accidental_noindex",
            "page.mdx": "invalid_jsonld",
        })

    def test_oversized_prefix_and_boundary(self):
        self.stage("limit.html", "x" * LIMIT)
        self.stage("big.html", "x" * LIMIT + NOINDEX)
        report = pre_commit.check_staged_repo(self.repo)
        self.assertTrue(report["ok"])
        self.assertEqual(report["warnings"], report["oversized_files"])
        warning, = report["warnings"]
        self.assertEqual(warning["status"], "truncated_with_warning")
        self.assertEqual(warning["size_bytes"], LIMIT + len(NOINDEX))
        self.assertEqual(warning["limit_bytes"], LIMIT)
        for flag in ("strict", "fail_on_oversized"):
            with self.subTest(flag=flag):
                result = pre_commit.check_staged_repo(self.repo, **{flag: True})
                self.assertFalse(result["ok"])
                violation, = result["violations"]
                self.assertEqual(violation["path"], "big.html")
                self.assertEqual(violation["code"], "oversized_staged_file")
                self.assertEqual(violation["status"], "blocked_oversized")
        self.stage("big.html", NOINDEX + "x" * LIMIT)
        self.assertEqual(pre_commit.check_staged_repo(self.repo)["violations"][0]["code"], "accidental_noindex")

    def test_strict_promotes_canonical_warning(self):
        self.stage("page.html", "<html><head></head></html>")
        report = pre_commit.check_staged_repo(self.repo)
        self.assertTrue(report["ok"])
        self.assertEqual(report["warnings"][0]["code"], "missing_canonical")
        self.assertEqual(pre_commit.check_staged_repo(self.repo, strict=True)["violations"][0]["code"],
                         "missing_canonical")

    def test_kit_dispatcher_with_dotfiles_and_leading_dash(self):
        # Exercise the Kit dispatcher independently of release-time command registration.
        self.enterContext(patch.dict(cli.COMMANDS, {"pre-commit": (pre_commit, "Inspect staged web files")}))
        base = ["pre-commit", "--repo", str(self.repo), "--staged", "--strict"]
        names = ["-x.html", ".well-known/x.html"]
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as status:
            cli.main(["pre-commit", "--help"])
        self.assertEqual(status.exception.code, 0)
        self.assertIn("--staged", output.getvalue())
        for content, expected in ((NOINDEX, 1), (CLEAN, 0)):
            for name in names:
                self.stage(name, content)
            with redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(cli.main(base), expected)
            if expected:
                for name in names:
                    self.assertIn(name, stderr.getvalue())
            for args, paths in (
                ([], names), (["--", "-x.html"], names[:1]), (["./-x.html"], names[:1]),
                ([".well-known/x.html"], names[1:]), (["./.well-known/x.html"], names[1:]),
                ([str(self.repo / names[1])], names[1:]),
            ):
                with self.subTest(args=args, expected=expected), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(cli.main([*base, "--json", *args]), expected)
                    report = json.loads(output.getvalue())
                    self.assertEqual(report["checked_files"], paths)
                    self.assertEqual([v["path"] for v in report["violations"]], paths if expected else [])

    def test_pre_commit_entry_point_skips_unrelated_audits(self):
        self.stage("index.html", NOINDEX)
        probe = (
            "import sys; from parapro_aeo.__main__ import main; "
            "rc = main(['pre-commit', '--staged', '--strict']); "
            "assert 'parapro_aeo.ctr_audit' not in sys.modules; sys.exit(rc)"
        )
        env = dict(os.environ, PYTHONPATH=str(Path(pre_commit.__file__).resolve().parents[1]))
        proc = subprocess.run([sys.executable, "-B", "-c", probe], cwd=self.repo, env=env,
                              capture_output=True, text=True, timeout=10)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("accidental_noindex", proc.stderr)

    def test_standalone_module_without_checkout_or_hook_package(self):
        script = shutil.copyfile(pre_commit.__file__, self.repo / "pre_commit.py")
        for content, expected in ((NOINDEX, 1), (CLEAN, 0)):
            self.stage("-x.html", content)
            self.stage(".well-known/x.html", content)
            for args in (["pre-commit", "--staged", "--strict"], ["--staged", "-x.html"],
                         ["--staged", "./.well-known/x.html"], ["-x.html"]):
                with self.subTest(args=args, expected=expected):
                    result = subprocess.run(
                        [sys.executable, "-I", "-B", script, *args, "--json"],
                        cwd=self.repo, text=True, capture_output=True, timeout=15,
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)
                    data = json.loads(result.stdout)
                    self.assertTrue(data["checked_files"])
                    self.assertEqual(data["ok"], not expected)


if __name__ == "__main__":
    unittest.main()
