"""#26 ACs 3-5: crawler log tokens stay vendor-sourced and identical across kit and MCP."""

import json
import sys
import unittest
from pathlib import Path

from parapro_aeo import bot_logs

PACKAGES = Path(__file__).resolve().parents[2]
MCP_SRC = PACKAGES / "geo-seo-mcp" / "src"
# The parity test needs the monorepo sibling; an sdist of this package alone lacks it.
MONOREPO = (MCP_SRC / "parapro_aeo_mcp" / "audits.py").is_file()


def load_mcp_audits():
    if str(MCP_SRC) not in sys.path:
        sys.path.insert(0, str(MCP_SRC))
    from parapro_aeo_mcp import audits

    return audits


def table(patterns):
    return [(name, role, p.pattern, p.flags) for name, role, p in patterns]


# Quoted from Google's "List of Google user-triggered fetchers", checked 2026-12-16:
# https://developers.google.com/crawling/docs/crawlers-fetchers/google-user-triggered-fetchers
GEMINI_NOTEBOOK_UAS = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/138.0.0.0 Mobile Safari/537.36 (compatible; Google-GeminiNotebook; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-gemininotebook)",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/137.0.0.0 Safari/537.36 (compatible; Google-GeminiNotebook; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-gemininotebook)",
)


class GeminiNotebookTests(unittest.TestCase):
    def test_current_gemini_notebook_agents_are_identified(self):
        for ua in GEMINI_NOTEBOOK_UAS:
            with self.subTest(ua=ua[:40]):
                self.assertEqual(
                    bot_logs.identify_bot(ua),
                    ("Google-GeminiNotebook", "google_gemini_notebook"),
                )

    def test_former_notebooklm_token_still_matches_historical_logs(self):
        self.assertEqual(
            bot_logs.identify_bot("Google-NotebookLM/1.0"),
            ("Google-NotebookLM", "google_notebooklm"),
        )

    def test_gemini_notebook_is_discovery_critical_and_counted(self):
        self.assertIn("Google-GeminiNotebook", bot_logs.DISCOVERY_CRITICAL_BOTS)
        lines = [
            json.dumps({"path": "/a", "status": 200, "user_agent": GEMINI_NOTEBOOK_UAS[1]}),
            json.dumps({"path": "/b", "status": 403, "user_agent": GEMINI_NOTEBOOK_UAS[0]}),
        ]
        report = bot_logs.analyze_bot_logs(lines)
        detected = {b["bot"]: b for b in report["bots"]}
        self.assertEqual(detected["Google-GeminiNotebook"]["hits"], 2)
        self.assertEqual(report["ai_search_bot_hits"], 2)


class NotebookEngineTests(unittest.TestCase):
    # PR #39 Bugbot: the renamed fetcher must not split across engines in mixed logs.
    TOKENS = ("Google-GeminiNotebook", "Google-NotebookLM", GEMINI_NOTEBOOK_UAS[1])

    def test_kit_attribution_maps_both_notebook_tokens_to_gemini(self):
        from parapro_aeo import attribution

        for token in self.TOKENS:
            with self.subTest(token=token[:40]):
                self.assertEqual(attribution.normalize_engine(token), "gemini")

    @unittest.skipUnless(MONOREPO, "needs the geo-seo-mcp sibling package")
    def test_mcp_attribution_maps_both_notebook_tokens_to_gemini(self):
        audits = load_mcp_audits()
        for token in self.TOKENS:
            with self.subTest(token=token[:40]):
                self.assertEqual(audits._norm_engine(token), "gemini")


@unittest.skipUnless(MONOREPO, "needs the geo-seo-mcp sibling package")
class KitMcpParityTests(unittest.TestCase):
    def test_bot_patterns_are_identical(self):
        audits = load_mcp_audits()
        self.assertEqual(table(bot_logs.BOT_PATTERNS), table(audits.BOT_PATTERNS))

    def test_discovery_critical_bots_are_identical(self):
        audits = load_mcp_audits()
        self.assertEqual(
            set(bot_logs.DISCOVERY_CRITICAL_BOTS), set(audits.DISCOVERY_CRITICAL_BOTS)
        )


if __name__ == "__main__":
    unittest.main()
