"""Regression tests for Issue #15 Slice 1 (MD parity edge cases & GSC custom count)."""

from pathlib import Path
import unittest

from parapro_aeo import md_parity
from parapro_aeo_mcp.tools import call


class Issue15Slice1Tests(unittest.TestCase):
    def test_md_parity_multivalue_cache_control_cookie_probe(self):
        html = "<main><h1>Guide</h1><p>Alpha beta gamma delta epsilon.</p></main>"
        md = "# Guide\n\nAlpha beta gamma delta epsilon.\n"
        ok_report = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.com/guide",
                "cookie_probe_headers": {
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": ["max-age=0", "private, no-store"],
                },
            },
        )
        self.assertTrue(ok_report["summary"]["cookie_bypass_ok"])
        self.assertNotIn("md_cookie_bypass_cacheable", {f["code"] for f in ok_report["findings"]})

        # Same multi-value Cache-Control support in the Kit CLI md_parity engine.
        kit_report = md_parity.audit_md_parity(
            html=html,
            markdown=md,
            url="https://example.com/guide",
            cookie_probe_headers={
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": ["max-age=0", "private"],
            },
        )
        self.assertTrue(kit_report["summary"]["cookie_bypass_ok"])
        self.assertNotIn("md_cookie_bypass_cacheable", {f["code"] for f in kit_report["findings"]})

        # Multi-value Cache-Control without private/no-store still fails.
        bad_report = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.com/guide",
                "cookie_probe_headers": {
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": ["public", "max-age=60"],
                },
            },
        )
        self.assertFalse(bad_report["summary"]["cookie_bypass_ok"])
        self.assertIn("md_cookie_bypass_cacheable", {f["code"] for f in bad_report["findings"]})

    def test_md_parity_rfc8288_quoted_link_params(self):
        link_header = (
            '<https://example.com/guide.md>; title="One, Two"; rel="alternate"; type="text/markdown", '
            '<https://example.com/guide>; title="Canonical, \\"Main\\""; rel="canonical"'
        )
        parsed = md_parity._parse_rfc8288_links([link_header], "https://example.com/guide")
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["rel"], "alternate")
        self.assertEqual(parsed[0]["type"], "text/markdown")
        self.assertEqual(parsed[1]["rel"], "canonical")

        html = "<main><h1>Guide</h1><p>Alpha beta gamma delta epsilon.</p></main>"
        md = "# Guide\n\nAlpha beta gamma delta epsilon.\n"
        mcp_report = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.com/guide",
                "html_headers": {"Vary": "Accept", "Link": link_header},
                "md_headers": {
                    "Content-Type": "text/markdown; charset=utf-8",
                    "Vary": "Accept",
                    "X-Robots-Tag": "noindex",
                    "Link": '<https://example.com/guide>; title="Main, Docs"; rel="canonical"',
                    "Content-Signal": "ai-train=yes, search=yes, ai-input=yes",
                },
            },
        )
        self.assertTrue(mcp_report["summary"]["has_alternate_link"])
        self.assertTrue(mcp_report["summary"]["has_canonical_link"])

    def test_md_parity_commonmark_closing_fence_requires_no_info_string(self):
        md = (
            "# Title\n\n"
            "````markdown\n"
            "```python\n"
            "# Not A Heading Inside Fence\n"
            "```\n"
            "````\n\n"
            "```inline``` text on one line\n\n"
            "## Real Section\n\n"
            "Body paragraph words here.\n"
        )
        kit_struct = md_parity.extract_markdown_structure(md)
        self.assertEqual([h["text"] for h in kit_struct["headings"]], ["Title", "Real Section"])

        html = "<main><h1>Title</h1><h2>Real Section</h2><p>Body paragraph words here.</p></main>"
        mcp_report = call(
            "aeo_check_md_parity",
            {"html": html, "markdown": md, "canonical_url": "https://example.com/doc"},
        )
        self.assertEqual(mcp_report["summary"]["md_headings"], 2)
        self.assertEqual(mcp_report["summary"]["heading_coverage_pct"], 100.0)

    def test_mine_gsc_queries_custom_count_and_readme_docs(self):
        rows = [
            {"query": "oklahoma filing pricing guide", "clicks": 5, "impressions": 200, "position": 4.0},
            {"query": "how much does filing pricing cost", "clicks": 3, "impressions": 150, "position": 6.0},
            {"query": "unrelated term", "clicks": 1, "impressions": 10, "position": 20.0},
        ]
        without_custom = call("aeo_mine_gsc_queries", {"rows": rows})
        self.assertNotIn("custom", without_custom["counts"])

        with_custom = call("aeo_mine_gsc_queries", {"rows": rows, "custom_regex": r"\bpricing\b"})
        self.assertEqual(with_custom["counts"]["custom"], 2)
        self.assertEqual(with_custom["counts"]["unique_matched"], 2)
        self.assertEqual(with_custom["regexes"]["custom"], r"\bpricing\b")

        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        self.assertIn("custom_regex", readme)
        self.assertIn("counts.custom", readme)


if __name__ == "__main__":
    unittest.main()
