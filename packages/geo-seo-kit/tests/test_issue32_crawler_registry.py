"""#32 row 3: every package reads one dated crawler registry and gives the same answer."""

import datetime
import importlib.util
import re
import sys
import unittest
from dataclasses import fields
from pathlib import Path
from typing import get_args

from parapro_aeo import bot_logs, crawlers, lint, nextjs_scaffold
from parapro_aeo.bounded import https
from parapro_aeo.network import Response

URL = "https://atlas.invalid/guide"
PACKAGES = Path(__file__).resolve().parents[2]
SITE_VERIFY = PACKAGES / "geo-seo-site-verify"
MIRROR = SITE_VERIFY / "parapro_aeo_site_verify" / "crawlers.py"
MCP_SRC = PACKAGES / "geo-seo-mcp" / "src"
# The cross-package tests need the monorepo siblings; an sdist of this package alone lacks them.
MONOREPO = MIRROR.is_file() and (MCP_SRC / "parapro_aeo_mcp" / "network.py").is_file()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def facts(registry):
    names = [f.name for f in fields(registry.CrawlerSpec) if f.name != "pattern"]
    return {
        spec.name: (*(getattr(spec, n) for n in names), spec.pattern.pattern, spec.pattern.flags)
        for spec in registry.CRAWLER_REGISTRY
    }


def lint_policy(robots):
    page = {"final_url": URL, "findings": []}
    lint.policy(page, Response(URL, robots, [{"url": URL, "status": 200}]))
    return page


class RegistryTests(unittest.TestCase):
    def test_every_entry_is_dated_and_sourced_or_unknown(self):
        self.assertEqual(len(facts(crawlers)), len(crawlers.CRAWLER_REGISTRY))
        for spec in crawlers.CRAWLER_REGISTRY:
            with self.subTest(crawler=spec.name):
                self.assertTrue(spec.vendor)
                self.assertTrue(spec.purposes)
                self.assertLessEqual(set(spec.purposes), set(get_args(crawlers.Purpose)))
                self.assertIn(spec.may_ignore_robots, (True, False, None))
                datetime.date.fromisoformat(spec.checked)
                self.assertTrue(all(u.startswith("https://") for u in spec.sources))
                # No vendor page: nothing may be claimed. A vendor page: a purpose was read on it.
                self.assertEqual(spec.sources == (), spec.purposes == ("unknown",))
                if not spec.sources:
                    self.assertIsNone(spec.may_ignore_robots)

    def test_vendor_statements_that_differ_between_user_fetchers(self):
        said = {n: crawlers.CRAWLER_BY_TOKEN[n.lower()] for n in (
            "ChatGPT-User", "Perplexity-User", "Meta-ExternalFetcher", "Amzn-User", "Claude-User",
            "Claude-Agent",
        )}
        self.assertEqual({s.purposes for s in said.values()}, {("user-triggered",)})
        self.assertEqual(
            {n: s.may_ignore_robots for n, s in said.items()},
            {"ChatGPT-User": True, "Perplexity-User": True, "Meta-ExternalFetcher": True,
             "Amzn-User": True, "Claude-User": False, "Claude-Agent": None},
        )

    def test_consumer_lists_only_hold_registered_tokens(self):
        self.assertIs(nextjs_scaffold.AI_CRAWLERS, crawlers.SCAFFOLD_TOKENS)
        self.assertEqual(tuple(lint.ROLES), crawlers.LINT_POLICY_TOKENS)
        self.assertIs(https.AI_CRAWLERS, crawlers.ROBOTS_AI_CRAWLERS)
        for tokens in (
            crawlers.LINT_POLICY_TOKENS, crawlers.SCAFFOLD_TOKENS, crawlers.SITE_VERIFY_TOKENS,
            crawlers.ROBOTS_AI_CRAWLERS,
        ):
            self.assertEqual(len(tokens), len(set(tokens)))
            for token in tokens:
                spec = crawlers.CRAWLER_BY_TOKEN[token.lower()]
                self.assertIn(token, (spec.name, *spec.aliases, *spec.robots_tokens))

    def test_own_name_wins_over_an_alias(self):
        for token in ("Google-NotebookLM", "Google-GeminiNotebook"):
            self.assertEqual(crawlers.CRAWLER_BY_TOKEN[token.lower()].name, token)
        self.assertEqual(crawlers.CRAWLER_BY_TOKEN["anthropic-ai"].name, "ClaudeBot")

    def test_shared_training_token_is_not_a_log_crawler(self):
        self.assertNotIn(crawlers.SHARED_TRAINING_TOKEN, {n for n, _, _ in bot_logs.BOT_PATTERNS})
        self.assertNotIn(crawlers.SHARED_TRAINING_TOKEN, crawlers.ROBOTS_AI_CRAWLERS)

    def test_log_vendor_groups_match_the_registry(self):
        renamed = {"claude": "anthropic", "bing": "microsoft", "grok": "xai"}
        for group, bots in bot_logs._VENDOR_BOT_GROUPS.items():
            with self.subTest(group=group):
                vendor = renamed.get(group, group)
                self.assertEqual(
                    set(bots),
                    {s.name for s in crawlers.CRAWLER_REGISTRY if s.vendor == vendor and s.log_track},
                )

    def test_lint_roles_keep_their_labels(self):
        self.assertEqual(lint.ROLES["GPTBot"], "training")
        self.assertEqual(lint.ROLES["OAI-SearchBot"], "search")
        self.assertEqual(lint.ROLES["Claude-User"], "user request")
        self.assertEqual(lint.ROLES["Google-Extended"], "reuse policy token")
        self.assertEqual(lint.ROLES["xAI-Bot"], "unverified")

    def test_lint_reports_the_registry_facts(self):
        for token, note in (
            ("ChatGPT-User", "may not apply"),
            ("Claude-User", "follows robots.txt"),
        ):
            with self.subTest(token=token):
                page = lint_policy(f"User-agent: {token}\nDisallow: /\n")
                row = page["policy"]["agents"][token]
                spec = crawlers.CRAWLER_BY_TOKEN[token.lower()]
                self.assertEqual(row["purposes"], ["user-triggered"])
                self.assertIs(row["may_ignore_robots"], spec.may_ignore_robots)
                self.assertEqual((row["sources"], row["checked"]), (list(spec.sources), spec.checked))
                (finding,) = [f for f in page["findings"] if f["code"] == "V12.user_block"]
                self.assertIn(note, finding["message"])


@unittest.skipUnless(MONOREPO, "needs the sibling packages")
class PackageAgreementTests(unittest.TestCase):
    def test_site_verify_copy_states_the_same_facts(self):
        mirror = load("_gsk_site_crawlers", MIRROR)
        self.assertEqual(facts(mirror), facts(crawlers))
        self.assertEqual(mirror.SITE_VERIFY_TOKENS, crawlers.SITE_VERIFY_TOKENS)
        self.assertEqual(
            MIRROR.read_bytes().replace(b"\r\n", b"\n"),
            Path(crawlers.__file__).read_bytes().replace(b"\r\n", b"\n"),
        )

    def test_mcp_uses_the_kit_registry(self):
        if str(MCP_SRC) not in sys.path:
            sys.path.insert(0, str(MCP_SRC))
        from parapro_aeo_mcp import audits, network

        self.assertIs(network.AI_CRAWLERS, crawlers.ROBOTS_AI_CRAWLERS)
        self.assertIs(audits.BOT_PATTERNS, crawlers.BOT_PATTERNS)

    def test_no_package_keeps_its_own_crawler_tuple(self):
        # A literal list of three or more crawler names outside the registry can drift from it.
        # The exceptions are the registry and the vendor groups checked above.
        allowed = {"crawlers.py", "bot_logs.py"}
        names = "|".join(
            re.escape(token)
            for spec in crawlers.CRAWLER_REGISTRY
            for token in (spec.name, *spec.aliases, *spec.robots_tokens)
        )
        literal = re.compile(rf"(?:[\"'](?:{names})[\"']\s*,\s*){{3,}}")
        files = [
            SITE_VERIFY / "aeo_site_setup_verifier.py",
            *(SITE_VERIFY / "parapro_aeo_site_verify").glob("*.py"),
            *Path(crawlers.__file__).parent.rglob("*.py"),
            *(MCP_SRC / "parapro_aeo_mcp").glob("*.py"),
        ]
        self.assertTrue(literal.search('"GPTBot", "ClaudeBot",\n "CCBot",'))
        found = [
            str(path.relative_to(PACKAGES))
            for path in files
            if path.name not in allowed and literal.search(path.read_text("utf-8"))
        ]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
