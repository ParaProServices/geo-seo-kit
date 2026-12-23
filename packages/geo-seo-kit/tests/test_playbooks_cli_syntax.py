"""Automated CLI-syntax and compliance guard for docs/playbooks/*.md.

Extracts every fenced shell command across docs/playbooks/*.md (including
backslash-continued multi-line commands) and validates its tokens directly
against the real ArgumentParser definitions in ``parapro_aeo.cli``,
``aeo_site_setup_verifier``, and ``aeo_universal_setup`` without executing
any command handlers or network I/O.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import re
import shlex
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import cli

REPO_ROOT = Path(__file__).resolve().parents[3]
PLAYBOOKS_DIR = REPO_ROOT / "docs" / "playbooks"
SITE_VERIFY_MODULE_PATH = (
    REPO_ROOT / "packages" / "geo-seo-site-verify" / "aeo_site_setup_verifier.py"
)
SETUP_MODULE_PATH = (
    REPO_ROOT / "packages" / "geo-seo-setup" / "aeo_universal_setup.py"
)

_SHELL_FENCE_LANGS = frozenset({"sh", "bash", "shell", "zsh", "console"})
_FENCE_OPEN_RE = re.compile(r"^\s*(?P<fence>`{3,}|~{3,})\s*(?P<info>.*)$")
_OKLAHOMA_FOIA_PATTERNS = (
    re.compile(r"\boklahoma\b[^\n]{0,40}\bfoia\b", re.IGNORECASE),
    re.compile(r"\bfoia\b[^\n]{0,40}\boklahoma\b", re.IGNORECASE),
    re.compile(
        r"\boklahoma\b[^\n]{0,40}\bfreedom\s+of\s+information\b", re.IGNORECASE
    ),
)


class _ParsedOnly(Exception):
    """Sentinel raised right after argparse succeeds inside site-verify main()."""


def _load_module_from_path(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module spec from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_geo_seo_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="geo-seo",
        description="Audit answer visibility and the evidence behind it.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {cli.__version__}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (module, description) in cli.COMMANDS.items():
        command = commands.add_parser(
            name, help=description, description=description
        )
        module.configure(command)
        command.set_defaults(handler=module.run)
    return parser


def _extract_shell_commands(markdown_text: str) -> list[tuple[int, str, list[str]]]:
    """Return ``(start_line, raw_command, argv_tokens)`` for fenced shell commands."""
    commands: list[tuple[int, str, list[str]]] = []
    lines = markdown_text.splitlines()
    in_fence = False
    fence_char = ""
    fence_len = 0
    is_shell_block = False
    buf_lines: list[str] = []
    buf_start_line: int | None = None

    def flush_buffer() -> None:
        nonlocal buf_lines, buf_start_line
        if not buf_lines or buf_start_line is None:
            buf_lines = []
            buf_start_line = None
            return
        joined = " ".join(part.strip() for part in buf_lines if part.strip()).strip()
        if joined.startswith("$ "):
            joined = joined[2:].strip()
        if joined:
            tokens = shlex.split(joined, posix=True)
            if tokens:
                commands.append((buf_start_line, joined, tokens))
        buf_lines = []
        buf_start_line = None

    for line_no, line in enumerate(lines, start=1):
        if not in_fence:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                fence = match.group("fence")
                info = match.group("info").strip().split()
                lang = info[0].lower() if info else ""
                in_fence = True
                fence_char = fence[0]
                fence_len = len(fence)
                is_shell_block = lang in _SHELL_FENCE_LANGS
            continue

        stripped = line.strip()
        if (
            stripped
            and set(stripped) == {fence_char}
            and len(stripped) >= fence_len
        ):
            flush_buffer()
            in_fence = False
            is_shell_block = False
            continue

        if not is_shell_block:
            continue

        if not stripped:
            flush_buffer()
            continue

        if not buf_lines and stripped.startswith("#"):
            continue

        if buf_start_line is None:
            buf_start_line = line_no

        rstrip_line = line.rstrip()
        if rstrip_line.endswith("\\") and not rstrip_line.endswith("\\\\"):
            buf_lines.append(rstrip_line[:-1])
        else:
            buf_lines.append(rstrip_line)
            flush_buffer()

    flush_buffer()
    return commands


def _parse_site_verify_argv(site_verify_mod, argv: list[str]) -> None:
    """Parse argv through aeo_site_setup_verifier.main() without executing handlers."""

    def _stop(*_args, **_kwargs):
        raise _ParsedOnly()

    err_buf = io.StringIO()
    out_buf = io.StringIO()
    with (
        patch.object(site_verify_mod, "verify_setup", side_effect=_stop),
        patch.object(site_verify_mod, "crawl", side_effect=_stop),
        patch.object(site_verify_mod, "skills_dir", side_effect=_stop),
        contextlib.redirect_stderr(err_buf),
        contextlib.redirect_stdout(out_buf),
    ):
        try:
            site_verify_mod.main(argv)
        except _ParsedOnly:
            return
        except SystemExit as exc:
            raise AssertionError(
                f"site-verify parser rejected {argv!r} (exit={exc.code}): "
                f"{err_buf.getvalue().strip()}"
            ) from exc
    raise AssertionError(
        f"site-verify parser did not dispatch handler for {argv!r}"
    )


class PlaybooksCliSyntaxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.playbook_files = sorted(PLAYBOOKS_DIR.glob("*.md"))
        cls.geo_seo_parser = _build_geo_seo_parser()
        cls.site_verify_mod = _load_module_from_path(
            "aeo_site_setup_verifier_playbook_test", SITE_VERIFY_MODULE_PATH
        )
        cls.setup_mod = (
            _load_module_from_path(
                "aeo_universal_setup_playbook_test", SETUP_MODULE_PATH
            )
            if sys.version_info >= (3, 12)
            else None
        )

    def test_playbooks_directory_has_markdown_files(self) -> None:
        self.assertTrue(PLAYBOOKS_DIR.is_dir(), f"Missing {PLAYBOOKS_DIR}")
        self.assertGreaterEqual(len(self.playbook_files), 5)
        readme = (PLAYBOOKS_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("OK 31 tools", readme)
        self.assertIn("31-tool read-only MCP server", readme)

    def test_all_geo_seo_playbook_commands_parse_cleanly(self) -> None:
        parsed_count = 0
        failures: list[str] = []

        for md_path in self.playbook_files:
            text = md_path.read_text(encoding="utf-8")
            for line_no, raw_cmd, tokens in _extract_shell_commands(text):
                if tokens[0] not in {"geo-seo", "aeo-kit"}:
                    continue
                parsed_count += 1
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    try:
                        ns = self.geo_seo_parser.parse_args(tokens[1:])
                    except SystemExit as exc:
                        failures.append(
                            f"{md_path.name}:{line_no}: {raw_cmd}\n"
                            f"  exit={exc.code} stderr={err_buf.getvalue().strip()}"
                        )
                        continue
                self.assertTrue(
                    callable(getattr(ns, "handler", None)),
                    f"{md_path.name}:{line_no}: missing handler for {raw_cmd}",
                )

        self.assertFalse(
            failures,
            "Broken geo-seo CLI example(s) in docs/playbooks/:\n"
            + "\n".join(failures),
        )
        self.assertGreaterEqual(
            parsed_count,
            15,
            f"Expected at least 15 geo-seo playbook commands, found {parsed_count}",
        )

    def test_web_credibility_skill_commands_parse_cleanly(self) -> None:
        skill = (
            REPO_ROOT / "packages" / "geo-seo-skills" / "skills"
            / "aeo-web-credibility-trust" / "SKILL.md"
        ).read_text(encoding="utf-8")
        commands = _extract_shell_commands(skill)
        self.assertEqual(len(commands), 7)
        self.assertNotIn("brand_audit.py", skill)
        for _, command, tokens in commands:
            with self.subTest(command=command):
                self.assertEqual(tokens[0], "geo-seo")
                args = self.geo_seo_parser.parse_args(tokens[1:])
                self.assertTrue(callable(args.handler))

    def test_all_site_verify_playbook_commands_parse_cleanly(self) -> None:
        parsed_count = 0
        failures: list[str] = []

        for md_path in self.playbook_files:
            text = md_path.read_text(encoding="utf-8")
            for line_no, raw_cmd, tokens in _extract_shell_commands(text):
                if tokens[0] not in {"geo-seo-site-verify", "aeo-site-verify"}:
                    continue
                parsed_count += 1
                try:
                    _parse_site_verify_argv(self.site_verify_mod, tokens[1:])
                except AssertionError as exc:
                    failures.append(f"{md_path.name}:{line_no}: {raw_cmd}\n  {exc}")

        self.assertFalse(
            failures,
            "Broken site-verify CLI example(s) in docs/playbooks/:\n"
            + "\n".join(failures),
        )
        self.assertGreaterEqual(
            parsed_count,
            2,
            f"Expected at least 2 site-verify commands, found {parsed_count}",
        )

    @unittest.skipIf(
        sys.version_info < (3, 12), "geo-seo-setup requires Python >=3.12"
    )
    def test_all_setup_playbook_commands_parse_cleanly(self) -> None:
        setup_parser = self.setup_mod.parser()
        parsed_count = 0
        failures: list[str] = []

        for md_path in self.playbook_files:
            text = md_path.read_text(encoding="utf-8")
            for line_no, raw_cmd, tokens in _extract_shell_commands(text):
                if tokens[0] != "geo-seo-setup":
                    continue
                parsed_count += 1
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    try:
                        setup_parser.parse_args(tokens[1:])
                    except SystemExit as exc:
                        failures.append(
                            f"{md_path.name}:{line_no}: {raw_cmd}\n"
                            f"  exit={exc.code} stderr={err_buf.getvalue().strip()}"
                        )

        self.assertFalse(
            failures,
            "Broken geo-seo-setup CLI example(s) in docs/playbooks/:\n"
            + "\n".join(failures),
        )
        self.assertGreaterEqual(parsed_count, 1)

    def test_backslash_line_continuation_extraction(self) -> None:
        sample = (
            "```sh\n"
            "# multi-line command\n"
            "geo-seo claim-trace answers.json \\\n"
            "  --facts brand_facts.json \\\n"
            "  --pages cited_pages.json \\\n"
            "  --json-out claim-trace.json\n"
            "```\n"
        )
        extracted = _extract_shell_commands(sample)
        self.assertEqual(len(extracted), 1)
        line_no, _raw, tokens = extracted[0]
        self.assertEqual(line_no, 3)
        self.assertEqual(
            tokens,
            [
                "geo-seo",
                "claim-trace",
                "answers.json",
                "--facts",
                "brand_facts.json",
                "--pages",
                "cited_pages.json",
                "--json-out",
                "claim-trace.json",
            ],
        )
        ns = self.geo_seo_parser.parse_args(tokens[1:])
        self.assertEqual(ns.command, "claim-trace")

    def test_parser_harness_rejects_previously_broken_examples(self) -> None:
        broken_geo_seo = [
            ["gsc", "--input", "gsc-queries.csv"],
            ["gsc-delta", "--csv", "compare-pages.csv"],
            ["brand-audit", "score", "--input", "answers.json", "--brand-hosts", "example.com"],
            ["bot-logs", "--log", "access.jsonl"],
            ["schema-audit", "--html-file", "page.html", "--canonical-url", "https://example.com/"],
            ["freshness-integrity", "--pages-dir", "./pages"],
            ["link-graph", "--input", "crawl-links.json"],
            ["ci-gate", "--report", "lint.json"],
        ]
        for argv in broken_geo_seo:
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf), self.assertRaises(SystemExit):
                self.geo_seo_parser.parse_args(argv)

        with self.assertRaises(AssertionError):
            _parse_site_verify_argv(
                self.site_verify_mod,
                ["verify-setup", "https://example.com/", "--check-orphans"],
            )

    def test_playbooks_have_zero_retired_brand_mentions(self) -> None:
        retired_sha256 = "562fbf85ded26f5f9f7a8039db0bbb876d5cddde991fa21daa910484e63afb22"
        offenders: list[str] = []
        for md_path in self.playbook_files:
            text = md_path.read_text(encoding="utf-8")
            for token in re.findall(r"[A-Za-z]+", text):
                if hashlib.sha256(token.lower().encode("utf-8")).hexdigest() == retired_sha256:
                    offenders.append(md_path.name)
                    break
        self.assertEqual(
            offenders,
            [],
            f"Unexpected retired-brand mention(s) in docs/playbooks/: {offenders}",
        )

    def test_playbooks_have_zero_oklahoma_foia_mislabels(self) -> None:
        offenders: list[str] = []
        for md_path in self.playbook_files:
            text = md_path.read_text(encoding="utf-8")
            for pattern in _OKLAHOMA_FOIA_PATTERNS:
                match = pattern.search(text)
                if match:
                    offenders.append(f"{md_path.name}: {match.group(0)!r}")
        self.assertEqual(
            offenders,
            [],
            f"Oklahoma FOIA mislabel(s) found in docs/playbooks/: {offenders}",
        )

    def test_playbooks_document_b03_date_contract_and_m10_four_track_contract(
        self,
    ) -> None:
        watch_md = (PLAYBOOKS_DIR / "post-publish-watch.md").read_text(
            encoding="utf-8"
        )
        for token in ("shipped_at", "published_at", "published_date", "geo-seo watch"):
            self.assertIn(token, watch_md)

        gsc_md = (PLAYBOOKS_DIR / "gsc-generative-ai-loop.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("4.0..15.0", gsc_md)
        self.assertNotIn("4.0..20.0", gsc_md)
        self.assertIn("/alternatives", gsc_md)
        self.assertIn("t2_paths", gsc_md)


if __name__ == "__main__":
    unittest.main()
