from pathlib import Path
import sys
import unittest

from parapro_aeo_mcp.tools import call


def _load_kit_schema_audit():
    kit_src = Path(__file__).resolve().parents[2] / "geo-seo-kit" / "src"
    if not kit_src.is_dir():
        return None
    added = False
    if str(kit_src) not in sys.path:
        sys.path.insert(0, str(kit_src))
        added = True
    try:
        from parapro_aeo import schema_audit as kit_schema

        return kit_schema
    finally:
        if added and str(kit_src) in sys.path:
            sys.path.remove(str(kit_src))


class Issue40PrefixedSchemaTypeTests(unittest.TestCase):
    def test_prefixed_schema_types_match_kit_unknown_verdict(self):
        kit_schema = _load_kit_schema_audit()
        cases = (
            "Restaurant",
            "schema:Restaurant",
            "https://schema.org/Restaurant",
            "http://schema.org/Restaurant",
            "https://www.schema.org/Restaurant",
            "http://www.schema.org/Restaurant",
            "schema:Organization",
        )
        for type_name in cases:
            with self.subTest(type_name=type_name):
                node = {
                    "@context": "https://schema.org",
                    "@type": type_name,
                    "name": "X",
                    "url": "https://demo.invalid/",
                }
                mcp_res = call(
                    "aeo_audit_schema",
                    {"jsonld": node, "canonical_url": "https://demo.invalid/"},
                )
                mcp_codes = {f["code"] for f in mcp_res["findings"]}
                self.assertNotIn("schema_unknown_type", mcp_codes)
                if kit_schema is not None:
                    kit_res = kit_schema.audit_schema(jsonld_blocks=[node], url="https://demo.invalid/")
                    kit_codes = {f["code"] for f in kit_res["findings"]}
                    self.assertEqual(
                        "schema_unknown_type" in mcp_codes,
                        "schema_unknown_type" in kit_codes,
                    )

    def test_prefixed_organization_gets_same_field_rules_as_bare(self):
        bare = {
            "@context": "https://schema.org",
            "@type": "Organization",
            "name": "X",
            "url": "https://demo.invalid/",
        }
        bare_res = call("aeo_audit_schema", {"jsonld": bare, "canonical_url": "https://demo.invalid/"})
        bare_codes = sorted(f["code"] for f in bare_res["findings"])
        self.assertIn("schema_missing_recommended_field", bare_codes)

        for prefixed_type in ("schema:Organization", "https://schema.org/Organization"):
            with self.subTest(prefixed_type=prefixed_type):
                node = {**bare, "@type": prefixed_type}
                res = call("aeo_audit_schema", {"jsonld": node, "canonical_url": "https://demo.invalid/"})
                self.assertEqual(sorted(f["code"] for f in res["findings"]), bare_codes)
                self.assertEqual(res["nodes"][0]["missing_recommended"], bare_res["nodes"][0]["missing_recommended"])
                self.assertEqual(res["nodes"][0]["missing_required"], bare_res["nodes"][0]["missing_required"])

        # Missing required fields are also enforced for prefixed Organization
        bare_min = {"@context": "https://schema.org", "@type": "Organization"}
        pref_min = {"@context": "https://schema.org", "@type": "schema:Organization"}
        bare_min_res = call("aeo_audit_schema", {"jsonld": bare_min, "canonical_url": "https://demo.invalid/"})
        pref_min_res = call("aeo_audit_schema", {"jsonld": pref_min, "canonical_url": "https://demo.invalid/"})
        self.assertEqual(
            sorted(f["code"] for f in pref_min_res["findings"]),
            sorted(f["code"] for f in bare_min_res["findings"]),
        )
        self.assertIn("schema_missing_required_field", {f["code"] for f in pref_min_res["findings"]})

        # Prefixed FAQPage + Question (inline and @id ref) are accepted without schema_faq_invalid_item
        faq_graph = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "schema:FAQPage",
                    "mainEntity": [
                        {
                            "@type": "schema:Question",
                            "name": "Q1",
                            "acceptedAnswer": {"@type": "schema:Answer", "text": "A1"},
                        },
                        {"@id": "https://demo.invalid/#q2"},
                    ],
                },
                {
                    "@id": "https://demo.invalid/#q2",
                    "@type": "https://schema.org/Question",
                    "name": "Q2",
                    "acceptedAnswer": {"@type": "https://schema.org/Answer", "text": "A2"},
                },
            ],
        }
        faq_res = call("aeo_audit_schema", {"jsonld": faq_graph, "canonical_url": "https://demo.invalid/"})
        faq_codes = {f["code"] for f in faq_res["findings"]}
        self.assertNotIn("schema_unknown_type", faq_codes)
        self.assertNotIn("schema_faq_invalid_item", faq_codes)

    def test_non_schema_org_iri_and_empty_prefix_stay_unknown(self):
        kit_schema = _load_kit_schema_audit()
        for bad_type in (
            "https://example.com/Restaurant",
            "schema:NotARealSchemaOrgType",
            "schema:",
            "https://schema.org/",
        ):
            with self.subTest(bad_type=bad_type):
                node = {
                    "@context": "https://schema.org",
                    "@type": bad_type,
                    "name": "X",
                    "url": "https://demo.invalid/",
                }
                mcp_res = call(
                    "aeo_audit_schema",
                    {"jsonld": node, "canonical_url": "https://demo.invalid/"},
                )
                mcp_codes = {f["code"] for f in mcp_res["findings"]}
                self.assertIn("schema_unknown_type", mcp_codes)
                if kit_schema is not None:
                    kit_res = kit_schema.audit_schema(jsonld_blocks=[node], url="https://demo.invalid/")
                    kit_codes = {f["code"] for f in kit_res["findings"]}
                    self.assertIn("schema_unknown_type", kit_codes)


if __name__ == "__main__":
    unittest.main()
