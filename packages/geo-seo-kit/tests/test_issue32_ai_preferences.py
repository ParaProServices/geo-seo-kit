"""#32 row 10: Content-Signal and Content-Usage per group and path, one answer per AI use."""

import importlib.util
import sys
import unittest
from pathlib import Path

from parapro_aeo import ai_preferences, lint
from parapro_aeo.bounded import https
from parapro_aeo.network import Response

PACKAGES = Path(__file__).resolve().parents[2]
SITE_VERIFY = PACKAGES / "geo-seo-site-verify" / "aeo_site_setup_verifier.py"
# The site-verify package needs Python 3.12 and the monorepo checkout.
SITE_VERIFY_RUNS = SITE_VERIFY.is_file() and sys.version_info >= (3, 12)

# Figure 2 of draft-ietf-aipref-attach-05, with GPTBot in place of ExampleBot.
DRAFT_EXAMPLE = """User-Agent: *
Allow: /
Disallow: /never/
Content-Usage: train-ai=n
Content-Usage: /ai-ok/ train-ai=y

User-Agent: GPTBot
Allow: /
Content-Usage: train-ai=y
"""
CASES = {
    "draft example": DRAFT_EXAMPLE,
    "signal per path": (
        "User-agent: *\nContent-Signal: search=yes, ai-input=yes\n"
        "Content-Signal: /blog/ ai-input=no\nAllow: /\n"
    ),
    "sources disagree": (
        "User-agent: *\nContent-Signal: ai-train=yes\nContent-Usage: train-ai=n\nAllow: /\n"
    ),
    "own group without preferences": (
        "User-agent: *\nContent-Usage: ai-use=n\nAllow: /\n\nUser-agent: PerplexityBot\nAllow: /\n"
    ),
    "shared training token": (
        "User-agent: __usage_ai-training\nDisallow: /blog/\n\nUser-agent: ClaudeBot\nAllow: /\n"
    ),
    "wildcard path": "User-agent: *\nContent-Usage: /*/draft$ search=n\nAllow: /\n",
    "own group with preferences only": (
        "User-agent: *\nDisallow: /\n\nUser-agent: GPTBot\nContent-Usage: train-ai=n\n"
    ),
    # "*draft" and "/x/dra" have the same length, so the tie goes to the permissive one.
    "star path without a slash": (
        "User-agent: *\nContent-Usage: *draft train-ai=n\nContent-Usage: /x/dra train-ai=y\n"
        "Allow: /\n"
    ),
    "star path in the shared token": (
        "User-agent: __usage_ai-training\nDisallow: *draft\nAllow: /x/dra\n\n"
        "User-agent: ClaudeBot\nAllow: /\n"
    ),
}
PATHS = ("/", "/blog/post", "/ai-ok/a", "/never/a", "/x/draft")


def lint_page(robots, path="/"):
    url = "https://atlas.invalid" + path
    page = {"final_url": url, "findings": []}
    lint.policy(page, Response(url, robots, [{"url": url, "status": 200}]))
    return page


def summary(robots, path="/"):
    return lint_page(robots, path)["policy"].get("ai_preferences")


def defaults(robots, path="/"):
    return {use: row["default"] for use, row in summary(robots, path).items()}


class AiPreferenceTests(unittest.TestCase):
    def test_draft_example(self):
        self.assertEqual(
            summary(DRAFT_EXAMPLE, "/test")["training"],
            {
                "default": "disallow",
                "stated_by": {"content-usage": "disallow"},
                "exceptions": {"GPTBot": "allow"},
            },
        )
        self.assertEqual(defaults(DRAFT_EXAMPLE, "/ai-ok/a")["training"], "allow")
        never = summary(DRAFT_EXAMPLE, "/never/a")["training"]
        self.assertEqual((never["default"], never["exceptions"]), ("not_crawlable", {"GPTBot": "allow"}))
        self.assertEqual(defaults(DRAFT_EXAMPLE)["search"], "unknown")

    def test_nothing_stated_adds_no_summary(self):
        self.assertIsNone(summary("User-agent: *\nAllow: /\n"))
        self.assertIsNone(summary("User-agent: *\nContent-Usage: other=y\nAllow: /\n"))

    def test_content_signal_path_replaces_only_the_named_use(self):
        robots = CASES["signal per path"]
        self.assertEqual(
            defaults(robots, "/blog/post"), {"search": "allow", "ai_use": "disallow", "training": "unknown"}
        )
        self.assertEqual(defaults(robots, "/about")["ai_use"], "allow")

    def test_longest_content_usage_path_decides_alone(self):
        robots = "User-agent: *\nContent-Usage: train-ai=n, search=y\nContent-Usage: /b/ ai-use=n\nAllow: /\n"
        self.assertEqual(
            defaults(robots, "/b/1"), {"search": "unknown", "ai_use": "disallow", "training": "unknown"}
        )

    def test_disallow_wins_between_sources_and_between_equal_paths(self):
        row = summary(CASES["sources disagree"])["training"]
        self.assertEqual(row["default"], "disallow")
        self.assertEqual(row["stated_by"], {"content-signal": "allow", "content-usage": "disallow"})
        for order in (("y", "n"), ("n", "y")):
            robots = "User-agent: *\n" + "".join(f"Content-Usage: /a train-ai={v}\n" for v in order)
            self.assertEqual(defaults(robots, "/a")["training"], "disallow")

    def test_own_group_without_preferences_does_not_inherit(self):
        row = summary(CASES["own group without preferences"])["ai_use"]
        self.assertEqual((row["default"], row["exceptions"]), ("disallow", {"PerplexityBot": "unknown"}))

    def test_shared_training_token(self):
        robots = CASES["shared training token"]
        self.assertEqual(
            summary(robots, "/blog/post")["training"],
            {
                "default": "disallow",
                "stated_by": {"__usage_ai-training": "disallow"},
                "exceptions": {"ClaudeBot": "unknown"},
            },
        )
        self.assertEqual(defaults(robots, "/")["training"], "unknown")
        tie = "User-agent: __usage_ai-training\nDisallow: /\nAllow: /\n"
        self.assertEqual(defaults(tie)["training"], "allow")

    def test_token_rules_do_not_become_a_preference_of_a_crawler_in_the_same_group(self):
        robots = "User-agent: GPTBot\nUser-agent: __usage_ai-training\nDisallow: /private/\nAllow: /\n"
        row = summary(robots)["training"]
        self.assertEqual((row["default"], row["exceptions"]), ("allow", {"GPTBot": "unknown"}))

    def test_content_usage_syntax_is_strict(self):
        for value, expected in (
            ("train-ai=n", "disallow"),
            ('train-ai=n;note="a, b", search=y', "disallow"),
            ("train-ai=y, train-ai=n", "disallow"),
            ("train-ai=n, train-ai=maybe", None),
            ("train-ai=N", None),
            ("train-ai=no", None),
            ('train-ai="n"', None),
            ("train-ai", None),
            ("Train-AI=n", None),
            ("train-ai=n,", None),
            ("train-ai=n search=y", None),
        ):
            with self.subTest(value=value):
                found = summary(f"User-agent: *\nContent-Usage: {value}\nAllow: /\n")
                self.assertEqual(found and found["training"]["default"], expected)

    def test_lines_outside_a_group_and_comments_state_nothing(self):
        self.assertIsNone(summary("Content-Usage: train-ai=n\nUser-agent: *\nAllow: /\n"))
        self.assertIsNone(summary("User-agent: *\n# Content-Signal: ai-train=no\nAllow: /\n"))

    def test_agents_of_one_group_share_their_lines(self):
        # A long agent list with many lines must not be multiplied in memory.
        body = "".join(f"User-agent: a{i}\n" for i in range(50)) + "Content-Usage: train-ai=n\n" * 50
        groups = ai_preferences.read_robots_preferences(body)
        self.assertEqual(len(groups), 50)
        self.assertEqual(len({id(block) for blocks in groups.values() for block in blocks}), 1)

    def test_lint_warns_when_search_or_ai_answers_are_disallowed(self):
        def codes(robots):
            return [f["code"] for f in lint_page(robots)["findings"]]

        self.assertEqual(
            codes("User-agent: *\nContent-Signal: search=no, ai-input=no, ai-train=no\nAllow: /\n"),
            ["V12.ai_preference"] * 2,
        )
        self.assertEqual(codes("User-agent: *\nContent-Usage: train-ai=n\nAllow: /\n"), [])

    def test_a_file_with_only_preferences_is_valid(self):
        # Was V12.invalid: no Allow or Disallow line, so lint did not recognize the file.
        page = lint_page("User-agent: *\nContent-Signal: search=yes\n")
        self.assertEqual(page["findings"], [])
        self.assertEqual(page["policy"]["agents"]["Googlebot"]["decision"], "allow")
        self.assertEqual(https.classify_robots_policy("Content-Usage: search=y"), "checked")

    def test_a_group_with_only_preferences_does_not_use_the_star_group(self):
        robots = "User-agent: *\nDisallow: /\n\nUser-agent: OAI-SearchBot\nContent-Usage: train-ai=n\n"
        page = lint_page(robots)
        agent = page["policy"]["agents"]["OAI-SearchBot"]
        self.assertEqual(
            (agent["group"], agent["decision"], agent["rules"]), ("oai-searchbot", "allow", [])
        )
        self.assertEqual(page["policy"]["agents"]["Googlebot"]["decision"], "disallow")
        blocked = [f["message"] for f in page["findings"] if f["code"] == "V12.search_block"]
        self.assertFalse([text for text in blocked if text.startswith("OAI-SearchBot")])

    def test_markdown_report_has_one_row_per_use(self):
        report = lint.audit(
            ["https://atlas.invalid/test"], "<h1>Atlas</h1>", robots_txt=DRAFT_EXAMPLE
        )
        text = lint.markdown(report)
        self.assertIn("| training | disallow | content-usage: disallow | GPTBot: allow |", text)
        self.assertIn("| search | unknown | — | — |", text)


@unittest.skipUnless(SITE_VERIFY_RUNS, "needs Python 3.12 and the geo-seo-site-verify sibling")
class SiteVerifyAgreementTests(unittest.TestCase):
    def test_lint_and_site_verify_give_the_same_answer(self):
        spec = importlib.util.spec_from_file_location("_gsk_site_verify_32", SITE_VERIFY)
        verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verifier)
        for name, robots in CASES.items():
            site = verifier.Robots(robots)
            for path in PATHS:
                with self.subTest(case=name, path=path):
                    self.assertEqual(site.ai_preferences(path), summary(robots, path) or {})


if __name__ == "__main__":
    unittest.main()
