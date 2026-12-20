"""Offline credibility audit, report, and CLI integration tests."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import cli, credibility_audit as audit
from parapro_aeo.common import DeadlineExceededError

URL = "https://example.org/research"
POLICIES = """
<footer><a href="/privacy">Privacy</a><a href="/terms-of-use">Terms</a>
<a href="/disclaimer">Disclaimer</a><a href="/editorial-standards">Standards</a></footer>
"""
GRAPH = {
    "@context": "https://schema.org",
    "@graph": [
        {
            "@type": "schema:Organization",
            "publishingPrinciples": "/editorial-standards",
            "correctionsPolicy": "/corrections",
            "actionableFeedbackPolicy": "/contact",
            "ethicsPolicy": "/ethics",
            "sameAs": ["https://example.com/public-profile"],
        },
        {
            "@type": ["https://schema.org/ScholarlyArticle", "WebPage"],
            "reviewedBy": {"@type": "Person", "name": "Sample Author"},
            "lastReviewed": "2026-01-10",
            "dateModified": "2026-01-05",
            "citation": [
                {"@type": "CreativeWork", "url": "https://www.nist.gov/publication"},
                {"@id": "https://eur-lex.europa.eu/document"},
                "https://doi.org/10.1234/example",
            ],
        },
    ],
}


def document(
    content="",
    *,
    graph=GRAPH,
    nav='<nav><a href="/about-us">About</a></nav>',
    footer=POLICIES,
):
    script = (
        f'<script type="application/ld+json">{json.dumps(graph)}</script>'
        if graph
        else ""
    )
    return f'<html lang="en"><head>{script}</head><body>{nav}<main>{content}</main>{footer}</body></html>'


def findings(page):
    return {item["id"] for item in page["findings"]}


class CredibilityTests(unittest.TestCase):
    def test_clean_webform_only_research_page_and_unique_citations(self):
        markup = document(
            '<p>Last reviewed <time datetime="2026-01-10">January 10, 2026</time></p><h2>Contact</h2>'
            '<a href="https://www.nist.gov/publication#intro">Original research</a>'
            '<a href="https://university.edu/study">Dataset</a>'
            '<a href="https://example.org/local">Internal article</a>'
            "<form><label>Question <textarea></textarea></label><button>Send</button></form>"
        )
        args = [{"url": URL, "html": markup}]
        with patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")):
            report = audit.audit_web_credibility_mcp(args)
            self.assertEqual(report, audit.audit_web_credibility_mcp(args))
        (page,) = report["pages"]
        self.assertEqual(report["schema"], "geo-seo-kit.credibility-audit.v1")
        self.assertEqual(report["summary"]["passed_pages"], 1)
        self.assertTrue(page["passed"], page["findings"])
        self.assertEqual(page["score"], 100)
        self.assertEqual(set(page["pillar_scores"]), set(audit.PILLARS))
        signals = page["signals"]
        self.assertEqual(signals["contact_pathways"], ["webform"])
        self.assertTrue(signals["contact_section_present"])
        self.assertEqual(signals["primary_citation_count"], 4)
        self.assertEqual(signals["jsonld_primary_citation_count"], 3)
        self.assertEqual(signals["identity_fields"], ["sameAs"])
        self.assertEqual(signals["editorial_fields"], sorted(audit.EDITORIAL_FIELDS))
        self.assertEqual(signals["review_fields"], sorted(audit.REVIEW_FIELDS))
        self.assertTrue(signals["visible_review_date"])

    def test_missing_signals_span_all_pillars_and_hidden_blocks_do_not_count(self):
        markup = """
        <a href='https://primary.gov.evidence.example/'>Lookalike host</a>
        <nav hidden><a href='/about'>About</a><a href='/contact'>Contact</a></nav>
        <template><form></form><a href='https://primary.gov/'>Hidden source</a></template>
        <form role='search'><label>Search <input type='search'></label></form>
        <script type='application/ld+json'>{invalid}</script>
        <div aria-hidden='true'>Last reviewed January 12, 2026</div>
        <button>No, I want to pay more</button>
        <img src='photo.png'><input name='email' placeholder='Email'>
        """
        (page,) = audit.audit_web_credibility_mcp([{"url": URL, "html": markup}])[
            "pages"
        ]
        self.assertEqual(
            {item["pillar"] for item in page["findings"]}, set(audit.PILLARS)
        )
        self.assertTrue(
            {
                "missing_about",
                "missing_contact",
                "missing_structured_identity_proof",
                "missing_primary_citations",
                "missing_policy_links",
                "missing_editorial_metadata",
                "missing_review_metadata",
                "missing_visible_review_date",
                "confirmshaming",
                "missing_html_lang",
                "missing_landmarks",
                "missing_image_alt",
                "unlabelled_form_controls",
            }
            <= findings(page)
        )
        self.assertEqual(page["score"], round(sum(page["pillar_scores"].values()) / 5))
        self.assertEqual(page["pillar_scores"]["error_accessibility"], 30)

    def test_contact_routes_and_direct_contact(self):
        for content, expected in (
            ("<a href='/contact'>Get help</a>", "contact_page"),
            ("<a href='tel:+12025550100'>Call</a>", "phone_or_email"),
            ("<p>202-555-0100</p>", "phone_or_email"),
            ("<address>10 Example Avenue</address>", "address"),
        ):
            with self.subTest(content=content):
                html = document(content, nav="", footer=POLICIES).replace(
                    "<main>", "<main><section id='about-us'></section>"
                )
                (page,) = audit.audit_web_credibility_mcp(
                    [{"url": "https://example.org/", "html": html}]
                )["pages"]
                self.assertIn(expected, page["signals"]["contact_pathways"])
                self.assertNotIn("missing_contact", findings(page))
                self.assertNotIn("missing_about", findings(page))

    def test_structured_contact_identity_for_person_and_legal_service(self):
        graph = [
            {
                "@type": ["LegalService", "Person"],
                "sameAs": ["https://example.com/public"],
                "contactPoint": {
                    "@type": "ContactPoint",
                    "url": "https://example.org/contact",
                },
                "address": {
                    "@type": "PostalAddress",
                    "addressLocality": "Example City",
                },
            }
        ]
        (page,) = audit.audit_web_credibility_mcp(
            [{"url": URL, "html": document(graph=graph)}]
        )["pages"]
        self.assertEqual(
            page["signals"]["identity_fields"], ["address", "contactPoint", "sameAs"]
        )
        self.assertEqual(
            page["signals"]["contact_pathways"], ["address", "structured_contact"]
        )

    def test_dark_pattern_flags_and_disclosures(self):
        bad = document(
            '<div class="modal"></div><div id="interstitial"></div><dialog></dialog>'
            '<div data-countdown="30">Only 2 seats left</div><button>Accept all</button>'
            "<button>No thanks, I would rather pay more</button><button>No, I want to pay full price</button>"
        )
        good = document(
            "<dialog open><button>Accept all</button><button>Reject all</button></dialog>"
            "<p>$12 per month. No refunds. Cancel anytime.</p>"
        )
        broken, clean = audit.audit_web_credibility_mcp(
            [
                {"url": "https://example.org/pricing", "html": bad},
                {
                    "url": "https://example.org/plans",
                    "html": good,
                    "page_type": "pricing",
                },
            ]
        )["pages"]
        self.assertTrue(
            {
                "overlay_overload",
                "urgency_or_scarcity",
                "confirmshaming",
                "missing_pricing_disclosure",
                "missing_refund_disclosure",
                "missing_cancellation_disclosure",
            }
            <= findings(broken)
        )
        self.assertEqual(clean["pillar_scores"]["disclosure"], 100)
        for html in (
            '<div class="countdown-widget"></div>',
            "<p>Only 3 left</p>",
            "<button>Accept all</button>",
        ):
            with self.subTest(html=html):
                (page,) = audit.audit_web_credibility_mcp([{"url": URL, "html": html}])[
                    "pages"
                ]
                expected = (
                    "asymmetric_opt_out" if "Accept" in html else "urgency_or_scarcity"
                )
                self.assertIn(expected, findings(page))

    def test_label_associations_landmark_roles_and_hidden_fields(self):
        markup = """
        <html lang="en"><div role="navigation"></div><div role="main">
        <form><input id="given"><label for="given">Given name</label>
        <label>Message <textarea></textarea></label>
        <select aria-label="Country"><option>Example</option></select>
        <input aria-labelledby="missing details"><span id="details">Details</span>
        <input type="hidden"><div style="display: none"><input><img src="hidden.png"></div>
        <input aria-labelledby="empty"><span id="empty"></span>
        <label for="different">Unassociated <input></label>
        <button type="submit">Send</button></form><img src="decoration.png" alt="">
        </div><div role="contentinfo"></div>
        """
        (page,) = audit.audit_web_credibility_mcp([{"url": URL, "html": markup}])[
            "pages"
        ]
        issues = [
            item for item in page["findings"] if item["pillar"] == "error_accessibility"
        ]
        self.assertEqual([item["id"] for item in issues], ["unlabelled_form_controls"])
        self.assertIn("2 visible form control", issues[0]["message"])

    def test_resolved_crawl_status_deduplicates_and_ignores_unknown(self):
        html = document(
            '<a href="../removed#part">Old</a><a href="/removed/">Duplicate</a><a href="stale">Stale</a>'
            '<a href="/busy">Busy</a><a href="/moved">Moved</a><a href="/unknown">Unknown</a>'
            '<a href="http://[bad">Malformed</a><a href="tel:+12025550100">Phone</a>'
        )
        crawl = {
            "schema": "geo-seo-kit.crawl-status.v1",
            "urls": [
                {"url": "https://example.org/removed", "status_code": 404},
                {"url": "https://example.org/busy", "status_code": 503},
                {"url": "https://example.org/research/stale", "status_code": 400},
                {
                    "url": "https://example.org/moved",
                    "status_code": 301,
                    "final_url": "https://example.org/about",
                },
            ],
        }
        pages = [{"url": URL + "/", "html": html}]
        observed = audit.audit_web_credibility_mcp(pages, crawl_status=crawl)
        self.assertTrue(observed["crawl_status_applied"])
        self.assertEqual(observed["pages"][0]["signals"]["broken_link_count"], 3)
        self.assertIn("broken_links", findings(observed["pages"][0]))
        unknown = audit.audit_web_credibility_mcp(pages)
        self.assertFalse(unknown["crawl_status_applied"])
        self.assertNotIn("broken_links", findings(unknown["pages"][0]))

    def test_deadline_checked_inside_parser(self):
        with patch("parapro_aeo.common.time.monotonic", side_effect=[10, 10, 10, 11]):
            with self.assertRaisesRegex(DeadlineExceededError, "credibility.parse"):
                audit.audit_web_credibility_mcp(
                    [{"url": URL, "html": "<main>text</main>"}], timeout_seconds=0.05
                )

    def test_strict_input_and_output_schema(self):
        page = {"url": URL, "html": "<main>Text</main>"}
        for invalid_pages in (
            [],
            [page] * 201,
            [dict(page, html="")],
            [dict(page, html="x" * 512_001)],
            [dict(page, page_type="bogus")],
            [dict(page, extra=True)],
            [{"html": "text"}],
        ):
            with self.subTest(length=len(invalid_pages)), self.assertRaises(ValueError):
                audit.audit_web_credibility_mcp(invalid_pages)
        for crawl in (
            {"schema": "wrong", "urls": []},
            {
                "schema": "geo-seo-kit.crawl-status.v1",
                "urls": [{"url": URL, "status_code": True}],
            },
            {"schema": "geo-seo-kit.crawl-status.v1", "urls": [], "extra": True},
        ):
            with self.subTest(crawl=crawl), self.assertRaises(ValueError):
                audit.audit_web_credibility_mcp([page], crawl_status=crawl)
        report = audit.audit_web_credibility_mcp([page])
        report["pages"][0]["findings"][0]["extra"] = True
        with self.assertRaises(ValueError):
            audit.validate_json_schema(report, audit.CREDIBILITY_AUDIT_REPORT_SCHEMA)

    def test_cli_outputs_file_and_rejects_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "page.html", root / "report.json"
            source.write_text(document('<a href="/lost">Lost</a>'), encoding="utf-8")
            crawl = root / "crawl.json"
            crawl.write_text(
                json.dumps(
                    {
                        "schema": "geo-seo-kit.crawl-status.v1",
                        "urls": [
                            {"url": "https://example.org/lost", "status_code": 404}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                cli.main(
                    [
                        "credibility",
                        "--input",
                        str(source),
                        "--url",
                        URL,
                        "--crawl-status-json",
                        str(crawl),
                        "--out",
                        str(output),
                    ]
                ),
                0,
            )
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertIn("broken_links", findings(result["pages"][0]))
            batch = root / "batch.json"
            batch.write_text(
                json.dumps({"pages": [{"url": URL, "html": document()}]}),
                encoding="utf-8",
            )
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                self.assertEqual(
                    cli.main(
                        ["credibility", "--input", str(batch), "--page-type", "article"]
                    ),
                    0,
                )
            self.assertEqual(
                json.loads(buffer.getvalue())["pages"][0]["page_type"], "article"
            )
            with redirect_stderr(io.StringIO()):
                self.assertNotEqual(
                    cli.main(
                        ["credibility", "--input", str(batch), "--out", str(batch)]
                    ),
                    0,
                )
                batch.write_text('{"pages":[],"pages":[]}', encoding="utf-8")
                self.assertNotEqual(cli.main(["credibility", "--input", str(batch)]), 0)
