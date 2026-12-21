"""Offline credibility audit, report, and CLI integration tests."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import cli, credibility_audit as audit
from parapro_aeo.common import DeadlineBudget, DeadlineExceededError, MAX_BYTES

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
    def audit_page(self, markup, url=URL):
        return audit.audit_web_credibility_mcp([{"url": url, "html": markup}])["pages"][
            0
        ]

    def test_optional_end_tags_keep_following_content_visible(self):
        for head_end in ("<body>", ""):
            with self.subTest(head_end=head_end):
                markup = (
                    '<html lang="en"><head><title>Guide</title>'
                    + head_end
                    + '<nav><a href="/about">About</a></nav><main>'
                    '<p hidden>Hidden<p><a href="mailto:help@example.org">Write</a>'
                    '<ul><li hidden>Hidden<li><a href="https://doi.org/10.1234/guide">Source</a></ul>'
                    "</main>" + POLICIES
                )
                page = self.audit_page(markup)
                signals = page["signals"]
                self.assertEqual(
                    (
                        signals["about_present"],
                        signals["contact_pathways"],
                        signals["primary_citation_count"],
                    ),
                    (True, ["phone_or_email"], 1),
                )
                self.assertNotIn("missing_landmarks", findings(page))

    def test_other_implied_end_tags_restore_siblings(self):
        for markup, visible_tag in (
            ("<dl><dt hidden>Hidden<dd>Visible</dl>", "dd"),
            ("<dl><dd hidden>Hidden<dt>Visible</dl>", "dt"),
            ("<select><option hidden>Hidden<option>Visible</select>", "option"),
            ("<table><tr hidden><td>Hidden<tr><td>Visible</table>", "td"),
            ("<table><tr><td hidden>Hidden<th>Visible</table>", "th"),
            ("<table><tr><th hidden>Hidden<td>Visible</table>", "td"),
        ):
            with self.subTest(markup=markup):
                doc = audit._Document(DeadlineBudget.from_seconds())
                doc.feed(markup)
                doc.close()
                self.assertEqual(
                    [doc.text_of(el) for el in doc.elements if el.tag == visible_tag],
                    ["Visible"],
                )
                self.assertEqual(doc.text, ["Visible"])

    def test_positive_opt_in_is_not_confirmshaming(self):
        for phrase in (
            "I want to learn more",
            "I want to save 20%",
            "Yes, I want to protect my family",
            "I want to stay updated",
        ):
            with self.subTest(phrase=phrase):
                self.assertNotIn(
                    "confirmshaming",
                    findings(self.audit_page(f"<button>{phrase}</button>")),
                )
        for phrase in (
            "I don't want to save",
            "I’d rather not learn",
            "No thanks, I want to stay uninformed",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(
                    "confirmshaming",
                    findings(self.audit_page(f"<button>{phrase}</button>")),
                )

    def test_street_like_prose_does_not_supply_a_contact_address(self):
        for phrase in (
            "3 easy steps to find your way",
            "5 reasons customers drive",
            "10 tips for the road",
        ):
            with self.subTest(phrase=phrase):
                page = self.audit_page(document(f"<p>{phrase}</p>", graph=None))
                self.assertEqual(page["signals"]["contact_pathways"], [])
                self.assertIn("missing_contact", findings(page))
        page = self.audit_page(
            document("<address>100 Sample Road, Example City</address>", graph=None)
        )
        self.assertEqual(page["signals"]["contact_pathways"], ["address"])

    def test_jsonld_type_and_context_placeholders_do_not_supply_contact(self):
        for field, kind in (
            ("contactPoint", "ContactPoint"),
            ("address", "PostalAddress"),
        ):
            with self.subTest(field=field):
                graph = {
                    "@type": "Organization",
                    field: [{"@type": kind, "@context": "https://schema.org"}],
                }
                page = self.audit_page(document(graph=graph))
                self.assertEqual(page["signals"]["identity_fields"], [])
                self.assertIn("missing_contact", findings(page))

    def test_jsonld_id_references_and_value_objects_count_as_populated(self):
        graph = [
            {
                "@type": "Organization",
                "contactPoint": {"@id": "https://example.org/#contact"},
                "address": {"@id": "https://example.org/#hq"},
                "publishingPrinciples": {"@id": "https://example.org/#editorial"},
                "correctionsPolicy": {"@list": ["https://example.org/corrections"]},
            },
            {
                "@type": "Article",
                "reviewedBy": {"@id": "#reviewer"},
                "lastReviewed": {"@value": "2026-01-10"},
                "citation": [
                    {"@type": "URL", "@value": "https://www.nist.gov/publication"},
                    {"url": {"@value": "https://doi.org/10.1234/ref"}},
                ],
            },
        ]
        page = self.audit_page(document(graph=graph))
        self.assertEqual(
            page["signals"]["identity_fields"], ["address", "contactPoint"]
        )
        self.assertEqual(
            page["signals"]["editorial_fields"],
            ["correctionsPolicy", "publishingPrinciples"],
        )
        self.assertEqual(
            page["signals"]["review_fields"], ["lastReviewed", "reviewedBy"]
        )
        self.assertEqual(page["signals"]["jsonld_primary_citation_count"], 2)
        self.assertTrue(
            {
                "missing_contact",
                "missing_editorial_metadata",
                "missing_review_metadata",
            }.isdisjoint(findings(page))
        )

    def test_related_jsonld_entities_do_not_supply_publisher_or_review_proof(self):
        related = {
            "@type": "ScholarlyArticle",
            "dateModified": "2026-01-05",
            "url": "https://doi.org/10.1234/cited",
            "publisher": {
                "@type": "Organization",
                "address": "Example City",
                "publishingPrinciples": "/ethics",
            },
        }
        missing = {
            "missing_contact",
            "missing_editorial_metadata",
            "missing_review_metadata",
        }
        for field in (
            "citation",
            "isBasedOn",
            "mentions",
            "about",
            "author",
            "reviewedBy",
        ):
            with self.subTest(field=field):
                # An actual reviewer can satisfy reviewedBy, but their details must stay separate.
                parent_type = "Organization" if field == "reviewedBy" else "Article"
                graph = {"@type": parent_type, field: related}
                page = self.audit_page(document(graph=graph))
                self.assertLessEqual(missing, findings(page))
                if field == "citation":
                    self.assertEqual(
                        page["signals"]["jsonld_primary_citation_count"], 1
                    )
        local = {"@type": "WebPage", "mainEntity": related}
        self.assertTrue(
            missing.isdisjoint(findings(self.audit_page(document(graph=local))))
        )

    def test_about_and_policies_require_site_links_and_about_labels(self):
        page = self.audit_page(
            document(
                '<a href="/pricing">Learn more about pricing</a><h2>Questions about refunds</h2>'
                '<a href="//example.com/about">About us</a>'
                '<a href="https://policies.google.com/privacy">Privacy</a><a href="//policies.google.com/terms">Terms</a>',
                nav="",
                footer="",
            )
        )
        self.assertEqual(page["signals"]["policy_links"], [])
        self.assertLessEqual({"missing_policy_links", "missing_about"}, findings(page))
        page = self.audit_page(
            document(
                '<a href="https://example.org/about-us">Meet the team</a>'
                '<a href="//example.org/privacy">Privacy</a><a href="/terms">Terms</a>',
                nav="",
                footer="",
            )
        )
        self.assertTrue(page["signals"]["about_present"])
        self.assertEqual(page["signals"]["policy_links"], ["privacy", "terms"])

    def test_contact_form_requires_contact_input_and_submit_and_excludes_other_forms(
        self,
    ):
        submit = "<button>Go</button>"
        for form in (
            "<form><input type=search>" + submit + "</form>",
            "<form><input type=SEARCH><input type=email>" + submit + "</form>",
            "<form><input type=password><textarea></textarea>" + submit + "</form>",
            "<form><input type=text>" + submit + "</form>",
            "<form><input type=email><button type=button>Go</button></form>",
            "<form><textarea></textarea></form><form>" + submit + "</form>",
            "<form action=/checkout><input type=email>" + submit + "</form>",
        ):
            with self.subTest(form=form):
                page = self.audit_page(document(form, graph=None))
                self.assertEqual(page["signals"]["contact_pathways"], [])
                self.assertLessEqual(
                    {"missing_contact", "missing_structured_identity_proof"},
                    findings(page),
                )
        page = self.audit_page(
            document("<form><input type=TEL><input type=SUBMIT></form>", graph=None)
        )
        self.assertEqual(page["signals"]["contact_pathways"], ["webform"])

    def test_article_footer_citations_and_site_landmark_scope(self):
        page = self.audit_page(
            document(
                '<article><footer><h2>References</h2><a href="https://doi.org/10.1234/guide">Guide</a>'
                "</footer></article>",
                footer="",
            )
        )
        self.assertEqual(page["signals"]["primary_citation_count"], 4)
        self.assertIn("missing_landmarks", findings(page))
        page = self.audit_page(
            document(
                '<article><footer><a href="https://doi.org/10.1234/guide">Guide</a></footer></article>',
                graph=None,
                footer='<footer><a href="https://www.nist.gov/">Site nav</a></footer>',
            )
        )
        self.assertEqual(page["signals"]["primary_citation_count"], 1)
        self.assertNotIn("missing_landmarks", findings(page))

    def test_policy_requirements_by_page_type(self):
        html = document(
            '<a href="/privacy">Privacy</a><a href="/terms">Terms</a>',
            graph=None,
            footer="",
        )
        for kind in (
            "coming-soon",
            "docs",
            "contact",
            "pricing",
            "research",
            "article",
            "legal",
            "methodology",
        ):
            with self.subTest(page_type=kind):
                page = self.audit_page(html, f"https://example.org/{kind}/")
                self.assertEqual(page["page_type"], kind)
                self.assertEqual(
                    "missing_editorial_metadata" in findings(page),
                    kind in audit.SOURCE_PAGES,
                )
                self.assertEqual(
                    "missing_policy_links" in findings(page), kind in audit.SOURCE_PAGES
                )

    def test_review_labels_require_real_month_names(self):
        for phrase in (
            "Updated: Marketing 101",
            "Reviewed: Decide 5",
            "Modified: Septemberish 17",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(
                    "missing_visible_review_date",
                    findings(self.audit_page(f"<p>{phrase}</p>")),
                )
        for date in (
            "Updated: March 5, 2026",
            "Reviewed: Sept. 2, 2026",
            "Modified: 2026-05-06",
        ):
            with self.subTest(date=date):
                self.assertNotIn(
                    "missing_visible_review_date",
                    findings(self.audit_page(f"<p>{date}</p>")),
                )

    def test_button_input_types_are_case_insensitive_and_exclude_hidden(self):
        self.assertNotIn(
            "asymmetric_opt_out",
            findings(self.audit_page('<input type=hidden value="Accept all">')),
        )
        self.assertIn(
            "asymmetric_opt_out",
            findings(self.audit_page('<input type=SUBMIT value="Accept all">')),
        )

    def test_template_jsonld_is_inert(self):
        graph = {"@type": "Organization", "address": "Example City"}
        script = f'<script type="application/ld+json">{json.dumps(graph)}</script>'
        for html, has_contact in (
            (script, True),
            (f"<template><div>{script}</div></template>", False),
        ):
            with self.subTest(html=html):
                page = self.audit_page(document(html, graph=None))
                self.assertEqual(bool(page["signals"]["contact_pathways"]), has_contact)

    def test_primary_citations_exclude_same_site_domains_and_subdomains(self):
        for domain in ("example.org", "example.gov.uk"):
            with self.subTest(domain=domain):
                graph = {
                    "@type": "Article",
                    "citation": f"https://api.{domain}/document",
                }
                page = self.audit_page(
                    document(
                        f'<a href="https://{domain}/report">Report</a><a href="https://docs.{domain}/guide">Guide</a>'
                        '<a href="https://different.gov.uk/paper">Paper</a>',
                        graph=graph,
                    ),
                    f"https://www.{domain}/research",
                )
                self.assertEqual(page["signals"]["primary_citation_count"], 1)
                self.assertEqual(page["signals"]["jsonld_primary_citation_count"], 0)

    def test_hidden_aria_labels_and_title_are_accessible_names(self):
        html = (
            '<input aria-labelledby="hidden-details"><span id="hidden-details" hidden>Details <b>here</b></span>'
            '<input aria-labelledby="aria-details"><span id="aria-details" aria-hidden="true" aria-label="Email"></span>'
            '<input type=search title="Search this site">'
        )
        self.assertNotIn(
            "unlabelled_form_controls", findings(self.audit_page(document(html)))
        )
        self.assertIn(
            "unlabelled_form_controls",
            findings(self.audit_page(document('<input title=" ">'))),
        )

    def test_elements_use_identity_even_with_self_referencing_labels(self):
        doc = audit._Document(DeadlineBudget.from_seconds())
        doc.feed("<label></label><label></label>")
        doc.close()
        first, second = doc.elements
        self.assertIs(first.label, first)
        self.assertNotEqual(first, second)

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
        signals = observed["pages"][0]["signals"]
        self.assertEqual(signals["broken_link_count"], 3)
        self.assertEqual(signals["crawl_matched_count"], 4)
        self.assertTrue(signals["base_url_resolved"])
        self.assertIn("broken_links", findings(observed["pages"][0]))
        unknown = audit.audit_web_credibility_mcp(pages)
        self.assertFalse(unknown["crawl_status_applied"])
        self.assertNotIn("broken_links", findings(unknown["pages"][0]))

    def test_deadline_checked_inside_parser(self):
        doc = audit._Document(DeadlineBudget(deadline=10, total_seconds=0.05))
        with (
            patch("parapro_aeo.common.time.monotonic", return_value=11),
            self.assertRaisesRegex(DeadlineExceededError, "credibility.parse"),
        ):
            doc.feed("<main>text</main>")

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
                encoding="utf-8-sig",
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
            valid_pages = json.dumps([{"url": URL, "html": document()}])
            batch.write_text('{"pages":' + valid_pages + "}", encoding="utf-8-sig")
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
            self.assert_cli_error(
                batch, "Choose distinct input and output paths", "--out", str(batch)
            )
            batch.write_text(
                '{"pages":' + valid_pages + ',"pages":' + valid_pages + "}",
                encoding="utf-8",
            )
            self.assert_cli_error(batch, "page batch has repeated JSON key")

    def assert_cli_error(self, source, message, *options):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertNotEqual(
                cli.main(["credibility", "--input", str(source), *options]), 0
            )
        self.assertIn(message, stderr.getvalue())

    def test_cli_filename_inference_and_relative_only_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "pricing.html"
            source.write_text(
                document(
                    '<a href="https://example.org/guide">Guide</a>'
                    '<a href="https://doi.org/10.1234/guide">Candidate source</a>'
                ),
                encoding="utf-8-sig",
            )
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                self.assertEqual(cli.main(["credibility", "--input", str(source)]), 0)
            (page,) = json.loads(buffer.getvalue())["pages"]
            self.assertEqual(page["page_type"], "pricing")
            self.assertFalse(page["signals"]["base_url_resolved"])
            self.assertEqual(page["signals"]["crawl_matched_count"], 0)
            self.assertEqual(page["signals"]["primary_citation_count"], 0)
            for url_options in ([], ["--url", "pricing.html"]):
                self.assert_cli_error(
                    source,
                    "--url with an absolute HTTP(S) URL is required",
                    "--crawl-status-json",
                    str(root / "crawl.json"),
                    *url_options,
                )

    def test_cli_caps_reads_and_rejects_nonfinite_timeouts_before_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            for filename, limit in (
                ("batch.json", MAX_BYTES),
                ("page.html", audit.MAX_HTML_CHARS * 4 + 3),
            ):
                with self.subTest(filename=filename):
                    source = Path(tmp) / filename
                    with source.open("wb") as handle:
                        handle.truncate(limit + 1)
                    self.assert_cli_error(source, "exceeds size limit")
            with patch.object(DeadlineBudget, "from_seconds") as from_seconds:
                for value in ("nan", "inf"):
                    with self.subTest(timeout=value):
                        self.assert_cli_error(
                            source,
                            "timeout_seconds must be a finite number",
                            "--timeout-seconds",
                            value,
                        )
                from_seconds.assert_not_called()
