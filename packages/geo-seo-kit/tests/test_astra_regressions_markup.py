"""Offline markup parser and audit regressions."""

import sys
import unittest
from pathlib import Path

from parapro_aeo import claims, lint, md_parity, schema_audit
from parapro_aeo.profile import load_profile


class MarkupTests(unittest.TestCase):
    def test_publisher_list(self):
        profile = load_profile(Path(__file__).resolve().parents[1] / "examples/brand_profile.json")
        hits = claims.check('{"publisher":[{"name":"Other"}]}', "atlas", profile)
        self.assertIn("entity", {h["code"] for h in hits})

    def test_omitted_head(self):
        html = "<head><title>Trail guide</title><main><h1>Guide</h1></main>"
        page = lint.audit([], html)["pages"][0]
        self.assertEqual(page["metrics"]["headings"]["h1"], 1)

    def test_preview_schema(self):
        report = schema_audit.audit_schema(
            html='<meta name="robots" content="max-image-preview: none">',
            x_robots_tags=["max-image-preview:none"],
        )
        self.assertFalse(report["noindex_leakage"]["page_is_noindex"])
        self.assertIn("schema_missing_jsonld", {f["code"] for f in report["findings"]})
        scoped = schema_audit.audit_schema(html="", x_robots_tags=["googlebot: none"])
        self.assertTrue(scoped["noindex_leakage"]["page_is_noindex"])

    def test_preview_markdown(self):
        report = md_parity.audit_md_parity("Guide", "Guide", md_headers={"X-Robots-Tag": "max-image-preview:none"})
        self.assertFalse(report["summary"]["x_robots_noindex"])
        self.assertIn("md_missing_x_robots_noindex", {f["code"] for f in report["findings"]})

    def test_script_bom(self):
        report = schema_audit.audit_schema(html='<script type="application/ld+json">\n\ufeff{"@type":"Thing"}</script>')
        self.assertEqual(report["summary"]["syntax_errors"], 0)
        self.assertEqual(report["summary"]["nodes_audited"], 1)

    def test_qualified_type(self):
        report = schema_audit.audit_schema(jsonld_blocks=[{"@type": "https://schema.org/Organization"}])
        codes = {f["code"] for f in report["findings"]}
        self.assertIn("schema_missing_required_field", codes)
        self.assertNotIn("schema_unknown_type", codes)

    def test_invalid_items(self):
        report = schema_audit.audit_schema(jsonld_blocks=[
            {"@type": "FAQPage", "mainEntity": ["text"]},
            {"@type": "BreadcrumbList", "itemListElement": [None]},
        ])
        codes = {f["code"] for f in report["findings"]}
        self.assertIn("schema_faq_invalid_item", codes)
        self.assertIn("schema_breadcrumb_invalid_item", codes)

    def test_deep_graph(self):
        graph = [{"@type": "Thing", "@id": f"#{i:05}", "next": {"@id": f"#{i+1:05}"}}
                 for i in range(sys.getrecursionlimit() + 2)]
        report = schema_audit.audit_schema(jsonld_blocks=[{"@graph": graph}])
        self.assertEqual(report["summary"]["cycles"], 0)
        self.assertEqual(report["summary"]["dangling_refs"], 1)

    def test_header_shape(self):
        for headers in ([1], [], False):
            with self.subTest(headers=headers), self.assertRaises(ValueError):
                md_parity.audit_md_parity("Guide", "Guide", md_headers=headers)

    def test_empty_frontmatter(self):
        doc = md_parity.extract_markdown_structure("---\r\n---\r\n# Guide\r\n\r\n---\r\n")
        self.assertEqual([h["text"] for h in doc["headings"]], ["Guide"])

    def test_mirror_type(self):
        report = md_parity.audit_md_parity(
            "Guide", "Guide", negotiated_markdown=True, md_url="https://example.invalid/guide.md",
            md_headers={"Content-Type": "text/html"},
        )
        self.assertIn("md_content_type_not_markdown", {f["code"] for f in report["findings"]})

    def test_scoped_robots(self):
        page = {"findings": []}
        lint.preflight(page, lint.Document(""), "", ["otherbot: noindex", "max-image-preview: none"])
        self.assertNotIn("V02.noindex", {f["code"] for f in page["findings"]})
