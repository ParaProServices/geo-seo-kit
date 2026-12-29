"""The template-uniqueness tool accepts page copy only and uses the Kit engine directly."""

import json
import unittest
from unittest.mock import patch

from parapro_aeo import template_uniqueness
from parapro_aeo_mcp.__main__ import Session
from parapro_aeo_mcp.tools import call, catalogue

NAME = "aeo_analyze_template_uniqueness"
SENTENCE = "{} bicycle repairs include a frame check and wheel alignment before we adjust the brakes and test every gear."
PAGES = [
    {"url": "/cedar", "text": SENTENCE.format("Cedar")},
    {"url": "/birch", "html": f"<nav>Book online</nav><main><p>{SENTENCE.format('Birch')}</p></main>"},
    {"url": "/routes", "text": "Meet beside the fountain for Saturday morning trail rides."},
]


class TemplateUniquenessTool(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS")))

    def test_catalogue_matches_kit_contract(self):
        (entry,) = (t for t in catalogue() if t["name"] == NAME)
        self.assertEqual(
            entry["annotations"],
            {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        )
        self.assertIs(entry["inputSchema"], template_uniqueness.MCP_ANALYZE_TEMPLATE_UNIQUENESS_INPUT_SCHEMA)

    def test_identical_kit_and_stdio_results(self):
        reply = self.invoke({"pages": PAGES})
        self.assertIs(reply["isError"], False)
        report = json.loads(reply["content"][0]["text"])
        self.assertEqual(report, template_uniqueness.analyze_template_uniqueness(PAGES))
        # 19 words give 17 three-word shingles. Only the first differs, so 16 of 18 are shared.
        self.assertFalse(report["ok"])
        (pair,) = report["near_duplicate_pairs"]
        self.assertEqual((pair["url_a"], pair["url_b"]), ("/birch", "/cedar"))
        self.assertEqual(pair["jaccard"], 16 / 18)
        self.assertEqual([p["uniqueness_pct"] for p in report["pages"]], [11.11, 11.11, 100])

    def test_options_reach_the_engine(self):
        report = call(NAME, {"pages": PAGES, "threshold": 0.9, "shingle_size": 2, "seed": 7})
        # 18 two-word shingles each, 17 shared: 17 of 19 is below 0.9.
        self.assertTrue(report["ok"])
        self.assertEqual(report["pages"][0]["max_jaccard"], 17 / 19)
        settings = report["settings"]
        self.assertEqual((settings["threshold"], settings["shingle_size"], settings["seed"]), (0.9, 2, 7))

    def test_refuses_file_fields_unknown_fields_and_invalid_values(self):
        for extra in (
            {"pages_file": "pages.json"},
            {"json_out": "report.json"},
            {"pages": "pages.json"},
            {"pages": PAGES[:1]},
            {"pages": PAGES * 334},
            {"pages": [PAGES[0], PAGES[0]]},
            {"pages": [PAGES[0], {"url": "/a", "html_file": "a.html"}]},
            {"pages": [PAGES[0], {"url": "/a"}]},
            {"pages": [PAGES[0], {"text": "no url"}]},
            {"pages": [PAGES[0], {"url": "/a", "text": " "}]},
            {"pages": [PAGES[0], {"url": "/a", "text": "x" * 250_001}]},
            {"threshold": 0},
            {"threshold": 1.1},
            {"shingle_size": 11},
            {"shingle_size": True},
            {"seed": -1},
            {"seed": 2**32},
            {"timeout_seconds": 0},
            {"timeout_seconds": 31},
        ):
            with self.subTest(extra=str(extra)[:80]):
                self.assertIs(self.invoke({"pages": PAGES, **extra})["isError"], True)
        with self.assertRaises(ValueError):
            call(NAME, {"threshold": 0.8})

    def test_page_urls_are_labels_and_never_opened(self):
        urls = ["../../secret.txt", "file:///etc/passwd", "https://example.invalid/page"]
        pages = [{**page, "url": url} for page, url in zip(PAGES, urls, strict=True)]
        refuse = AssertionError("Unexpected file access")
        with (
            patch("builtins.open", side_effect=refuse),
            patch("io.open", side_effect=refuse),
            patch("os.open", side_effect=refuse),
        ):
            report = call(NAME, {"pages": pages})
        self.assertEqual({page["url"] for page in report["pages"]}, set(urls))

    def test_deadline_returns_a_tool_error(self):
        with patch("parapro_aeo.common.time.monotonic", side_effect=[0, 31]):
            reply = self.invoke({"pages": PAGES})
        self.assertTrue(reply["isError"])
        self.assertEqual(json.loads(reply["content"][0]["text"])["error_type"], "DeadlineExceededError")

    def invoke(self, arguments):
        session = Session()
        session.state = "ready"
        response = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": NAME, "arguments": arguments},
            }
        )
        self.assertNotIn("error", response)
        return response["result"]


if __name__ == "__main__":
    unittest.main()
