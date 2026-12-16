from pathlib import Path
import sys
import unittest

from parapro_aeo_mcp.tools import call


class Issue27BrandAndSchemaTests(unittest.TestCase):
    def test_brand_mention_whole_word_boundaries(self):
        # #27 §3: brand mention must match whole words, not substrings like "Cart" or "Article"
        res = call(
            "aeo_score_brand_audit",
            {
                "brand": "Art",
                "answers": [
                    {"prompt": "p1", "engine": "e", "answer": "Cart costs $2.50"},
                ],
            },
        )
        self.assertEqual(res["engine_summary"][0]["mention_rate_pct"], 0.0)

        exact = call(
            "aeo_score_brand_audit",
            {
                "brand": "Art",
                "answers": [
                    {"prompt": "p1", "engine": "e", "answer": "Art costs $2"},
                    {"prompt": "p2", "engine": "e", "answer": "Try Art's tools today."},
                    {"prompt": "p3", "engine": "e", "answer": "Article about smart pricing."},
                ],
            },
        )
        # 2 of 3 answers mention "Art" as a whole word ("Article" and "smart" must not match)
        self.assertEqual(exact["engine_summary"][0]["mention_rate_pct"], 66.7)

    def test_schema_valid_subtype_restaurant_matches_kit_verdict(self):
        # #27 §4: valid Schema.org subtypes (e.g. Restaurant) must not be flagged schema_unknown_type,
        # and kit + MCP must agree on Restaurant and on a genuinely unknown type.
        node = {
            "@context": "https://schema.org",
            "@type": "Restaurant",
            "name": "Example Kitchen",
            "url": "https://demo.invalid/",
        }
        mcp_res = call(
            "aeo_audit_schema",
            {"jsonld": node, "canonical_url": "https://demo.invalid/"},
        )
        mcp_codes = {f["code"] for f in mcp_res["findings"]}
        self.assertNotIn("schema_unknown_type", mcp_codes)
        self.assertTrue(mcp_res["ok"], mcp_res["findings"])

        bogus_node = {
            "@context": "https://schema.org",
            "@type": "NotARealSchemaOrgType",
            "name": "Bogus",
        }
        mcp_bogus = call(
            "aeo_audit_schema",
            {"jsonld": bogus_node, "canonical_url": "https://demo.invalid/"},
        )
        self.assertIn("schema_unknown_type", {f["code"] for f in mcp_bogus["findings"]})
        self.assertFalse(mcp_bogus["ok"])

        kit_src = Path(__file__).resolve().parents[2] / "geo-seo-kit" / "src"
        if kit_src.is_dir():
            added = False
            if str(kit_src) not in sys.path:
                sys.path.insert(0, str(kit_src))
                added = True
            try:
                from parapro_aeo import schema_audit as kit_schema

                kit_res = kit_schema.audit_schema(jsonld_blocks=[node], url="https://demo.invalid/")
                kit_codes = {f["code"] for f in kit_res["findings"]}
                self.assertEqual("schema_unknown_type" in mcp_codes, "schema_unknown_type" in kit_codes)
                self.assertEqual(mcp_res["ok"], kit_res["ok"])

                kit_bogus = kit_schema.audit_schema(jsonld_blocks=[bogus_node], url="https://demo.invalid/")
                kit_bogus_codes = {f["code"] for f in kit_bogus["findings"]}
                self.assertEqual(
                    "schema_unknown_type" in {f["code"] for f in mcp_bogus["findings"]},
                    "schema_unknown_type" in kit_bogus_codes,
                )
            finally:
                if added:
                    sys.path.remove(str(kit_src))

    def test_link_graph_relative_page_url_uses_directory_root_url(self):
        # Relative page URL ("post") with directory root_url ("https://a.invalid/blog/")
        # must resolve under /blog/post, matching link "post" from root without creating a false orphan.
        res = call(
            "aeo_analyze_link_graph",
            {
                "root_url": "https://a.invalid/blog/",
                "pages": [
                    {"url": "https://a.invalid/blog/", "links": ["post"]},
                    {"url": "post", "links": []},
                ],
            },
        )
        self.assertEqual(res["orphans"], [])
        by_url = {row["url"]: row for row in res["pages"]}
        self.assertIn("https://a.invalid/blog/post", by_url)
        self.assertEqual(by_url["https://a.invalid/blog/post"]["click_depth"], 1)

        # Path-only graph with directory root_url resolves relative page URL under /blog/ as well
        path_only = call(
            "aeo_analyze_link_graph",
            {
                "root_url": "/blog/",
                "pages": [
                    {"url": "/blog/", "links": ["post"]},
                    {"url": "post", "links": []},
                ],
            },
        )
        self.assertEqual(path_only["orphans"], [])
        self.assertIn("/blog/post", {row["url"] for row in path_only["pages"]})

        # Slashless root_url matching a trailing-slash root page still resolves relative pages under /blog/
        slashless = call(
            "aeo_analyze_link_graph",
            {
                "root_url": "https://a.invalid/blog",
                "pages": [
                    {"url": "https://a.invalid/blog/", "links": ["post"]},
                    {"url": "post", "links": []},
                ],
            },
        )
        self.assertEqual(slashless["orphans"], [])
        self.assertIn("https://a.invalid/blog/post", {row["url"] for row in slashless["pages"]})

        # Scheme-relative root_url must never rebase relative pages onto a foreign origin
        scheme_rel = call(
            "aeo_analyze_link_graph",
            {
                "root_url": "//evil.invalid/blog/",
                "pages": [
                    {"url": "https://a.invalid/", "links": ["/post"]},
                    {"url": "post", "links": []},
                ],
            },
        )
        urls = {row["url"] for row in scheme_rel["pages"]}
        self.assertIn("https://a.invalid/post", urls)
        self.assertFalse(any("evil.invalid" in u for u in urls))


if __name__ == "__main__":
    unittest.main()
