"""Tests for geo-seo md-parity, geo-seo schema-audit, and extended network header capture."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import ci_gate, cli, md_parity, network, prioritize, schema_audit


class Reply(io.BytesIO):
    def __init__(self, body=b"", status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for k, v in headers.items():
            self.headers[k.replace("_", "-")] = v

    def getcode(self):
        return self.status

SAMPLE_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Guide to Parity</title>
  <link rel="canonical" href="https://example.invalid/guide">
  <link rel="alternate" type="text/markdown" href="https://example.invalid/guide.md">
</head>
<body>
  <header><nav><a href="/">Home</a><a href="/about">About</a></nav></header>
  <main>
    <h1>Guide to Parity</h1>
    <p>This guide explains how server-rendered HTML pages and their Markdown mirrors stay synchronized for automated crawlers and language model agents across public documentation routes.</p>
    <h2>Why Parity Matters</h2>
    <p>When a Markdown representation omits sections or alters core factual claims, retrieval pipelines return inconsistent answers compared with what human readers see in the browser.</p>
    <h2>Verification Steps</h2>
    <p>Compare visible headings, word counts, content negotiation headers, canonical link headers, token estimates, and fail-closed cookie bypass behavior before every production deployment.</p>
  </main>
  <footer>Copyright 2026</footer>
</body>
</html>
"""

SAMPLE_MD = """# Guide to Parity

This guide explains how server-rendered HTML pages and their Markdown mirrors stay synchronized for automated crawlers and language model agents across public documentation routes.

## Why Parity Matters

When a Markdown representation omits sections or alters core factual claims, retrieval pipelines return inconsistent answers compared with what human readers see in the browser.

## Verification Steps

Compare visible headings, word counts, content negotiation headers, canonical link headers, token estimates, and fail-closed cookie bypass behavior before every production deployment.
"""


class NetworkExtraHeadersTests(unittest.TestCase):
    def test_fetch_records_extended_headers_and_passes_extra_headers(self):
        captured = {}

        def fake_get(url, timeout=15.0, deadline=None, extra_headers=None):
            captured["url"] = url
            captured["extra_headers"] = extra_headers
            return Reply(
                b"# Hello\n",
                status=200,
                Content_Type="text/markdown; charset=utf-8",
                Link='<https://schema.org/guide>; rel="canonical"',
                Vary="Accept, Accept-Encoding",
                X_Robots_Tag="noindex, follow",
                x_markdown_tokens="12",
                Content_Signal="ai-train=yes, search=yes, ai-input=yes",
                Content_Usage="ai=y, search=y",
                Cache_Control="public, max-age=300",
            )

        with patch.object(network, "get", side_effect=fake_get):
            res = network.fetch(
                "https://schema.org/guide",
                extra_headers={"Accept": "text/markdown"},
            )
        self.assertEqual(res.error, "")
        self.assertEqual(captured["extra_headers"], {"Accept": "text/markdown"})
        hop = res.hops[-1]
        self.assertEqual(hop["vary"], ["Accept, Accept-Encoding"])
        self.assertEqual(hop["link"], ['<https://schema.org/guide>; rel="canonical"'])
        self.assertEqual(hop["x_markdown_tokens"], "12")
        self.assertEqual(hop["content_signal"], "ai-train=yes, search=yes, ai-input=yes")
        self.assertEqual(hop["content_usage"], "ai=y, search=y")
        self.assertEqual(hop["cache_control"], "public, max-age=300")

    def test_header_injection_rejected(self):
        with self.assertRaises(ValueError):
            with network.get("https://schema.org/", extra_headers={"Accept": "text/markdown\r\nX-Evil: 1"}):
                pass


class MdParityTests(unittest.TestCase):
    def test_clean_offline_parity_and_headers_pass(self):
        est_tokens = round(len(SAMPLE_MD) / 4)
        report = md_parity.audit_md_parity(
            SAMPLE_HTML,
            SAMPLE_MD,
            url="https://example.invalid/guide",
            md_url="https://example.invalid/guide.md",
            html_headers={
                "Content-Type": "text/html; charset=utf-8",
                "Vary": "Accept",
                "Link": '<https://example.invalid/guide.md>; rel="alternate"; type="text/markdown"',
                "Content-Signal": "ai-train=yes, search=yes, ai-input=yes",
            },
            md_headers={
                "Content-Type": "text/markdown; charset=utf-8",
                "Vary": "Accept",
                "Link": '<https://example.invalid/guide>; rel="canonical"',
                "X-Robots-Tag": "noindex, follow",
                "x-markdown-tokens": str(est_tokens),
                "Content-Signal": "ai-train=yes, search=yes, ai-input=yes",
            },
            cookie_probe_headers={
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": "private, no-store",
            },
            cookie_probe_status=200,
        )
        self.assertTrue(report["ok"], report["findings"])
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["summary"]["heading_coverage_pct"], 100.0)
        self.assertTrue(report["summary"]["cookie_bypass_ok"])
        self.assertTrue(report["summary"]["tokens_within_tolerance"])
        self.assertTrue(report["summary"]["x_robots_noindex"])

    def test_detects_drift_missing_headers_inaccurate_tokens_and_cookie_leak(self):
        drifted_md = "## Unrelated Section\n\nTiny stub.\n"
        report = md_parity.audit_md_parity(
            SAMPLE_HTML,
            drifted_md,
            url="https://example.invalid/guide",
            html_headers={"Content-Type": "text/html"},
            md_headers={
                "Content-Type": "text/plain",
                "Link": '<https://example.invalid/other>; rel="canonical"',
                "x-markdown-tokens": "9999",
            },
            cookie_probe_headers={
                "Content-Type": "text/markdown; charset=utf-8",
                "Cache-Control": "public, max-age=3600",
            },
            cookie_probe_status=200,
        )
        self.assertFalse(report["ok"])
        codes = {f["code"] for f in report["findings"]}
        self.assertTrue(
            {
                "md_word_parity_drift",
                "md_h1_missing",
                "md_heading_drift",
                "md_content_type_not_markdown",
                "md_missing_vary_accept",
                "md_canonical_link_mismatch",
                "md_missing_x_robots_noindex",
                "md_tokens_header_inaccurate",
                "md_missing_content_signal",
                "md_cookie_bypass_failed",
                "md_cookie_bypass_cacheable",
            }.issubset(codes),
            codes,
        )

        # Verify compatibility with ci-gate and prioritize
        gate = ci_gate.evaluate_gate(report, max_high=0)
        self.assertFalse(gate["passed"])
        self.assertGreater(gate["counts"]["high"], 0)
        prio = prioritize.prioritize_findings(site_findings=report, top_n=5)
        self.assertTrue(prio["ok"])
        self.assertEqual(len(prio["top_actions"]), 5)

    def test_online_mode_with_cookie_probe(self):
        est = round(len(SAMPLE_MD) / 4)

        def fake_fetch(url, terms=(), *, timeout=15.0, extra_headers=None):
            hdrs = extra_headers or {}
            if "Cookie" in hdrs:
                return network.Response(
                    url=url,
                    body=SAMPLE_HTML,
                    hops=[
                        {
                            "url": url,
                            "status": 200,
                            "content_type": "text/html; charset=utf-8",
                            "cache_control": "private, no-store",
                            "x_robots_tag": [],
                            "link": [],
                            "vary": ["Accept"],
                        }
                    ],
                )
            if "text/markdown" in hdrs.get("Accept", ""):
                return network.Response(
                    url=url,
                    body=SAMPLE_MD,
                    hops=[
                        {
                            "url": url,
                            "status": 200,
                            "content_type": "text/markdown; charset=utf-8",
                            "vary": ["Accept"],
                            "link": ['<https://example.invalid/guide>; rel="canonical"'],
                            "x_robots_tag": ["noindex"],
                            "x_markdown_tokens": str(est),
                            "content_signal": "search=yes, ai-input=yes",
                        }
                    ],
                )
            return network.Response(
                url=url,
                body=SAMPLE_HTML,
                hops=[
                    {
                        "url": url,
                        "status": 200,
                        "content_type": "text/html; charset=utf-8",
                        "vary": ["Accept"],
                        "link": ['<https://example.invalid/guide.md>; rel="alternate"; type="text/markdown"'],
                        "x_robots_tag": [],
                        "content_signal": "search=yes, ai-input=yes",
                    }
                ],
            )

        with patch.object(md_parity, "fetch", side_effect=fake_fetch):
            report = md_parity.audit_md_parity_online(
                "https://example.invalid/guide",
                cookie_probe=True,
            )
        self.assertTrue(report["ok"], report["findings"])
        self.assertEqual(report["mode"], "online")
        self.assertTrue(report["summary"]["served_markdown"])
        self.assertTrue(report["summary"]["cookie_bypass_ok"])

    def test_cli_offline_roundtrip_and_fail_on_error(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            html_p = d / "page.html"
            md_p = d / "page.md"
            hh_p = d / "html_headers.json"
            mh_p = d / "md_headers.json"
            out_json = d / "parity.json"
            out_md = d / "parity.md"

            html_p.write_text(SAMPLE_HTML, encoding="utf-8")
            md_p.write_text(SAMPLE_MD, encoding="utf-8")
            hh_p.write_text(
                json.dumps(
                    {
                        "Content-Type": "text/html",
                        "Vary": "Accept",
                        "Link": '<https://example.invalid/guide.md>; rel="alternate"; type="text/markdown"',
                        "Content-Signal": "search=yes, ai-input=yes",
                    }
                ),
                encoding="utf-8",
            )
            mh_p.write_text(
                json.dumps(
                    {
                        "Content-Type": "text/markdown",
                        "Vary": "Accept",
                        "Link": '<https://example.invalid/guide>; rel="canonical"',
                        "X-Robots-Tag": "noindex",
                        "x-markdown-tokens": str(round(len(SAMPLE_MD) / 4)),
                        "Content-Signal": "search=yes, ai-input=yes",
                    }
                ),
                encoding="utf-8",
            )

            rc = cli.main(
                [
                    "md-parity",
                    "--html-file",
                    str(html_p),
                    "--md-file",
                    str(md_p),
                    "--url",
                    "https://example.invalid/guide",
                    "--html-headers-json",
                    str(hh_p),
                    "--md-headers-json",
                    str(mh_p),
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--fail-on-error",
                ]
            )
            self.assertEqual(rc, 0)
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(data["ok"])
            self.assertTrue(out_md.read_text(encoding="utf-8").startswith("# HTML <-> Markdown Parity Audit:"))

            # Empty md triggers --fail-on-error -> exit 1
            md_p.write_text("", encoding="utf-8")
            rc_fail = cli.main(
                [
                    "md-parity",
                    "--html-file",
                    str(html_p),
                    "--md-file",
                    str(md_p),
                    "--json-out",
                    str(d / "fail.json"),
                    "--fail-on-error",
                ]
            )
            self.assertEqual(rc_fail, 1)


class SchemaAuditTests(unittest.TestCase):
    def test_clean_rich_graph_passes(self):
        graph = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "Organization",
                    "@id": "https://example.invalid/#org",
                    "name": "Example Org",
                    "url": "https://example.invalid/",
                    "logo": "https://example.invalid/logo.png",
                    "sameAs": ["https://github.com/example"],
                },
                {
                    "@type": "WebSite",
                    "@id": "https://example.invalid/#website",
                    "name": "Example Site",
                    "url": "https://example.invalid/",
                    "publisher": {"@id": "https://example.invalid/#org"},
                    "inLanguage": "en",
                },
                {
                    "@type": "WebPage",
                    "@id": "https://example.invalid/guide#webpage",
                    "name": "Research Guide",
                    "url": "https://example.invalid/guide",
                    "description": "Public research summary.",
                    "isPartOf": {"@id": "https://example.invalid/#website"},
                    "inLanguage": "en",
                },
                {
                    "@type": "Article",
                    "@id": "https://example.invalid/guide#article",
                    "headline": "Research Guide",
                    "author": {"@id": "https://example.invalid/#org"},
                    "publisher": {"@id": "https://example.invalid/#org"},
                    "datePublished": "2026-01-10",
                    "dateModified": "2026-02-01",
                    "image": "https://example.invalid/og.png",
                    "description": "Public research summary.",
                    "mainEntityOfPage": {"@id": "https://example.invalid/guide#webpage"},
                },
                {
                    "@type": "FAQPage",
                    "@id": "https://example.invalid/guide#faq",
                    "name": "Guide FAQ",
                    "url": "https://example.invalid/guide",
                    "mainEntity": [
                        {
                            "@type": "Question",
                            "name": "How is it verified?",
                            "acceptedAnswer": {"@type": "Answer", "text": "Deterministic checks."},
                        }
                    ],
                },
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {"@type": "ListItem", "position": 1, "name": "Home", "item": "https://example.invalid/"},
                        {"@type": "ListItem", "position": 2, "name": "Guide", "item": "https://example.invalid/guide"},
                    ],
                },
            ],
        }
        html = f'<html><head><script type="application/ld+json">{json.dumps(graph)}</script></head><body><h1>Guide</h1></body></html>'
        report = schema_audit.audit_schema(
            html=html,
            url="https://example.invalid/guide",
            noindex_urls=["https://example.invalid/admin"],
        )
        self.assertTrue(report["ok"], report["findings"])
        self.assertEqual(report["summary"]["high"], 0)
        self.assertEqual(report["summary"]["medium"], 0)
        self.assertEqual(report["id_graph"]["duplicate_ids"], [])
        self.assertEqual(report["id_graph"]["dangling_refs"], [])
        self.assertEqual(report["id_graph"]["cycles"], [])
        self.assertEqual(report["noindex_leakage"]["referenced_noindex_urls"], [])

    def test_detects_syntax_missing_fields_id_graph_and_noindex_leakage(self):
        broken_graph = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "Organization",
                    "@id": "https://example.invalid/#org",
                    "name": "Org One",
                    "parentOrganization": {"@id": "https://example.invalid/#parent"},
                    "sameAs": ["https://example.invalid/private-draft"],
                },
                {
                    "@type": "Organization",
                    "@id": "https://example.invalid/#org",
                    "name": "Org Duplicate",
                },
                {
                    "@type": "Organization",
                    "@id": "https://example.invalid/#parent",
                    "name": "Parent Org",
                    "subOrganization": {"@id": "https://example.invalid/#org"},
                },
                {
                    "@type": "Article",
                    "@id": "https://example.invalid/private-draft#article",
                    "publisher": {"@id": "https://example.invalid/#dangling"},
                    "url": "https://example.invalid/private-draft",
                },
                {
                    "@type": "MadeUpSchemaType",
                    "name": "Custom",
                },
            ],
        }
        html = (
            '<html><head>'
            '<meta name="robots" content="noindex, follow">'
            '<script type="application/ld+json">{bad json</script>'
            f'<script type="application/ld+json">{json.dumps(broken_graph)}</script>'
            "</head><body></body></html>"
        )
        report = schema_audit.audit_schema(
            html=html,
            url="https://example.invalid/post",
            x_robots_tags=["noindex"],
            noindex_urls=["https://example.invalid/private-draft"],
        )
        self.assertFalse(report["ok"])
        codes = {f["code"] for f in report["findings"]}
        self.assertTrue(
            {
                "schema_jsonld_syntax_error",
                "schema_duplicate_id",
                "schema_dangling_id_ref",
                "schema_id_cycle",
                "schema_missing_required_field",
                "schema_unknown_type",
                "schema_jsonld_on_noindex_page",
                "schema_references_noindex_url",
            }.issubset(codes),
            codes,
        )
        self.assertEqual(report["id_graph"]["duplicate_ids"], ["https://example.invalid/#org"])
        self.assertEqual(report["id_graph"]["dangling_refs"], ["https://example.invalid/#dangling"])
        self.assertEqual(len(report["id_graph"]["cycles"]), 1)
        self.assertTrue(report["noindex_leakage"]["page_is_noindex"])
        self.assertTrue(report["noindex_leakage"]["emits_jsonld_on_noindex_page"])
        self.assertGreaterEqual(len(report["noindex_leakage"]["referenced_noindex_urls"]), 2)

        # Compatibility with ci-gate and prioritize
        gate = ci_gate.evaluate_gate(report, max_high=0)
        self.assertFalse(gate["passed"])
        prio = prioritize.prioritize_findings(site_findings=report, top_n=5)
        self.assertTrue(prio["ok"])
        self.assertEqual(len(prio["top_actions"]), 5)

    def test_online_and_cli_jsonld_file_roundtrip(self):
        doc = {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "Oklahoma Public Data",
            "description": "Structured public records dataset.",
            "url": "https://example.invalid/data",
        }
        html = f'<html><head><script type="application/ld+json">{json.dumps(doc)}</script></head><body></body></html>'
        with patch.object(
            schema_audit,
            "fetch",
            return_value=network.Response(
                url="https://example.invalid/data",
                body=html,
                hops=[{"url": "https://example.invalid/data", "status": 200, "x_robots_tag": []}],
            ),
        ):
            online = schema_audit.audit_schema_online("https://example.invalid/data")
        self.assertTrue(online["ok"], online["findings"])
        self.assertEqual(online["summary"]["unique_types"], ["Dataset"])

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            j_path = d / "schema.json"
            out_json = d / "audit.json"
            out_md = d / "audit.md"
            j_path.write_text(json.dumps(doc), encoding="utf-8")
            rc = cli.main(
                [
                    "schema-audit",
                    "--jsonld-file",
                    str(j_path),
                    "--url",
                    "https://example.invalid/data",
                    "--noindex-url",
                    "https://example.invalid/data",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--fail-on-error",
                ]
            )
            self.assertEqual(rc, 1)
            res = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertFalse(res["ok"])
            self.assertTrue(res["noindex_leakage"]["page_is_noindex"])
            self.assertTrue(out_md.read_text(encoding="utf-8").startswith("# Schema.org JSON-LD Audit:"))

    def test_dataset_creator_type_flags_government_org_and_corporation_and_missing(self):
        gov_doc = {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "State Corrections Statistical Abstract",
            "description": "Public statistical dataset.",
            "url": "https://example.invalid/dataset",
            "creator": {
                "@type": "GovernmentOrganization",
                "name": "State Department of Corrections",
            },
        }
        report = schema_audit.audit_schema(jsonld_blocks=[gov_doc], url="https://example.invalid/dataset")
        self.assertFalse(report["ok"])
        creator_findings = [f for f in report["findings"] if f["code"] == "schema_dataset_creator_type"]
        self.assertEqual(len(creator_findings), 1)
        self.assertEqual(creator_findings[0]["severity"], "medium")
        self.assertIn("WNC-10030322", creator_findings[0]["message"])
        self.assertIn("http://schema.org/Person", creator_findings[0]["message"])
        self.assertIn("http://schema.org/Organization", creator_findings[0]["message"])
        self.assertIn("GovernmentOrganization", creator_findings[0]["message"])
        self.assertIn("Organization", creator_findings[0]["fix"])
        self.assertIn("Person", creator_findings[0]["fix"])

        corp_doc = {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "Market Dataset",
            "description": "Public market data.",
            "creator": {"@type": "Corporation", "name": "Example Corp"},
        }
        corp_report = schema_audit.audit_schema(jsonld_blocks=[corp_doc])
        self.assertFalse(corp_report["ok"])
        self.assertEqual(
            [f["code"] for f in corp_report["findings"] if f["code"] == "schema_dataset_creator_type"],
            ["schema_dataset_creator_type"],
        )

        missing_type_doc = {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "Untyped Creator Dataset",
            "description": "Public dataset with untyped creator object.",
            "creator": {"name": "Unnamed Org"},
        }
        missing_report = schema_audit.audit_schema(jsonld_blocks=[missing_type_doc])
        self.assertFalse(missing_report["ok"])
        self.assertIn("schema_dataset_creator_type", {f["code"] for f in missing_report["findings"]})

    def test_dataset_creator_plain_string_flagged(self):
        doc = {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "Plain String Creator Dataset",
            "description": "Dataset whose creator is a bare string.",
            "creator": "Example Research Institute",
        }
        report = schema_audit.audit_schema(jsonld_blocks=[doc])
        self.assertFalse(report["ok"])
        creator_findings = [f for f in report["findings"] if f["code"] == "schema_dataset_creator_type"]
        self.assertEqual(len(creator_findings), 1)
        self.assertEqual(creator_findings[0]["severity"], "medium")
        self.assertIn("str", creator_findings[0]["message"])

    def test_dataset_creator_organization_person_and_id_ref_pass(self):
        doc = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "Organization",
                    "@id": "https://example.invalid/#org",
                    "name": "Example Research Lab",
                    "url": "https://example.invalid/",
                },
                {
                    "@type": "Dataset",
                    "@id": "https://example.invalid/data#dataset",
                    "name": "Verified Public Dataset",
                    "description": "Dataset with Google-valid creators.",
                    "url": "https://example.invalid/data",
                    "creator": [
                        {"@type": "Organization", "name": "Example Research Lab"},
                        {"@type": "Person", "name": "Jane Researcher"},
                        {"@id": "https://example.invalid/#org"},
                    ],
                },
            ],
        }
        report = schema_audit.audit_schema(jsonld_blocks=[doc], url="https://example.invalid/data")
        self.assertTrue(report["ok"], report["findings"])
        self.assertNotIn("schema_dataset_creator_type", {f["code"] for f in report["findings"]})

    def test_dataset_creator_mixed_list_flags_only_invalid_entries(self):
        doc = {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "Mixed Creator Dataset",
            "description": "Dataset with both valid and invalid creator entries.",
            "creator": [
                {"@type": "Organization", "name": "Valid Org"},
                {"@type": "GovernmentOrganization", "name": "Invalid Gov Org"},
                {"@type": "Person", "name": "Valid Person"},
                "Invalid Bare String Creator",
            ],
        }
        report = schema_audit.audit_schema(jsonld_blocks=[doc])
        self.assertFalse(report["ok"])
        creator_findings = [f for f in report["findings"] if f["code"] == "schema_dataset_creator_type"]
        self.assertEqual(len(creator_findings), 2)
        self.assertTrue(all(f["severity"] == "medium" for f in creator_findings))
        self.assertIn("#2", creator_findings[0]["message"])
        self.assertIn("#4", creator_findings[1]["message"])


if __name__ == "__main__":
    unittest.main()
