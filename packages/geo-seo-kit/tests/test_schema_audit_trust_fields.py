"""Trust field advisories preserve the historical Schema Audit contract."""

import json
import tempfile
import unittest
from pathlib import Path

from parapro_aeo import cli, schema_audit


class SchemaTrustFieldsTests(unittest.TestCase):
    def test_schema_document_walker_accepts_legacy_arguments(self):
        findings, nodes = [], []
        schema_audit._walk_schema_documents(
            add_finding=lambda *finding: findings.append(finding),
            _id_key=str,
            referenced_ids=set(),
            edges={},
            ref_sources={},
            _check_leakage=lambda *_: None,
            defined_ids_by_key={},
            raw_defined_ids=set(),
            unique_types=set(),
            pending_faq_refs=[],
            pending_dataset_creator_refs=[],
            _validate_dataset_creator_node=lambda *_: None,
            nodes_report=nodes,
            parsed_docs=[(1, {"@type": "Organization", "name": "Example"})],
        )
        (node,) = nodes
        self.assertEqual(node["types"], ["Organization"])
        self.assertNotIn("trust_recommended_missing", node)

    def test_all_supported_types_and_preserved_strict_output(self):
        publishers = {
            "contactPoint",
            "publishingPrinciples",
            "correctionsPolicy",
            "actionableFeedbackPolicy",
        }
        people = {"affiliation", "knowsAbout", "hasCredential"}
        content = {"reviewedBy", "lastReviewed", "citation"}
        expected = {
            "Organization": publishers | {"address"},
            "LegalService": publishers,
            "Person": people,
            **dict.fromkeys(
                (
                    "Article",
                    "NewsArticle",
                    "BlogPosting",
                    "ScholarlyArticle",
                    "TechArticle",
                    "WebPage",
                ),
                content,
            ),
        }
        for kind, fields in expected.items():
            with self.subTest(kind=kind):
                node = {"@type": f"https://schema.org/{kind}", "@id": "#entity"}
                plain = schema_audit.audit_schema(jsonld_blocks=[node])
                report = schema_audit.audit_schema(
                    jsonld_blocks=[node], include_trust_advisories=True
                )
                (advice,) = report.pop("trust_advisories")
                self.assertEqual(
                    advice,
                    {
                        "block": 1,
                        "id": "#entity",
                        "types": [kind],
                        "trust_recommended_missing": sorted(fields),
                    },
                )
                self.assertEqual(report, plain)
                self.assertTrue(
                    any(
                        item["code"] == "schema_missing_required_field"
                        for item in plain["findings"]
                    )
                )

    def test_present_nested_properties_and_empty_values(self):
        graph = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "Organization",
                    "name": "Example Publisher",
                    "contactPoint": {"@id": "#contact"},
                    "publishingPrinciples": "https://example.org/editorial",
                    "correctionsPolicy": "https://example.org/corrections",
                    "actionableFeedbackPolicy": "https://example.org/feedback",
                    "address": "10 Example Avenue",
                },
                {
                    "@type": "ContactPoint",
                    "@id": "#contact",
                    "url": "https://example.org/contact",
                },
                {
                    "@type": ["schema:Article", "BlogPosting"],
                    "headline": "Guide",
                    "author": {"@id": "#reviewer"},
                    "datePublished": "2026-01-02",
                    "reviewedBy": {"@id": "#reviewer"},
                    "lastReviewed": "2026-01-10",
                    "citation": ["https://www.nist.gov/"],
                },
                {
                    "@type": "Person",
                    "@id": "#reviewer",
                    "name": "Example Reviewer",
                    "affiliation": {},
                    "knowsAbout": ["Public documents"],
                    "hasCredential": "   ",
                },
            ],
        }
        report = schema_audit.audit_schema(
            jsonld_blocks=[graph], include_trust_advisories=True
        )
        self.assertTrue(report["ok"], report["findings"])
        (advice,) = report["trust_advisories"]
        self.assertEqual(advice["id"], "#reviewer")
        self.assertEqual(
            advice["trust_recommended_missing"], ["affiliation", "hasCredential"]
        )
        self.assertFalse(report["id_graph"]["dangling_refs"])

    def test_cli_opt_in_json_markdown_and_fail_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, output, markdown = (
                Path(tmp) / name for name in ("org.json", "report.json", "report.md")
            )
            source.write_text(
                '{"@type":"Organization","name":"Example Publisher"}', encoding="utf-8"
            )
            command = [
                "schema-audit",
                "--jsonld-file",
                str(source),
                "--json-out",
                str(output),
                "--md-out",
                str(markdown),
                "--fail-on-error",
            ]
            self.assertEqual(cli.main(command), 0)
            self.assertNotIn(
                "trust_advisories", json.loads(output.read_text(encoding="utf-8"))
            )
            self.assertEqual(cli.main(command + ["--trust-advisories"]), 0)
            self.assertIn(
                "trust_advisories", json.loads(output.read_text(encoding="utf-8"))
            )
            self.assertIn(
                "`publishingPrinciples`", markdown.read_text(encoding="utf-8")
            )
