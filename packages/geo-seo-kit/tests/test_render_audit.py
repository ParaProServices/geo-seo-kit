"""Synthetic first-response fixtures for the no-JS and pricing audit."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from parapro_aeo import cli
from parapro_aeo.common import DeadlineExceededError
from parapro_aeo.render_audit import MAX_CHARS, audit_render

ZERO_OFFER = '{"@type":"Offer","priceCurrency":"USD","price":0}'


def codes(report):
    return [finding["code"] for finding in report["findings"]]


def ld(value):
    return f'<script type="Application/LD+JSON; charset=UTF-8">{json.dumps(value)}</script>'


class RenderAudit(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS")))

    def test_three_kinds_on_two_pages(self):
        report = audit_render(
            html="""<main><h1>Plans</h1>
            <div role="tabpanel" hidden><p>Switch at any time.</p></div>
            <section class="accordion"><button aria-expanded="false" aria-controls="a">How?</button>
            <div id="a" style="display: NONE !important"><p>Choose a new plan.</p></div></section></main>""",
            pricing_html="""<dialog><table><tr><th>Plan<th>Monthly<tr><td>Basic<td>$12</table></dialog>""",
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["bots"], ["OAI-SearchBot", "PerplexityBot", "ClaudeBot"])
        self.assertEqual(report["summary"], {"high": 3, "medium": 0, "total_findings": 3})
        self.assertEqual(
            [(f["source"], f["line"], f["component"], f["code"]) for f in report["findings"]],
            [
                ("/", 2, "tab", "hidden_primary_answer"),
                ("/", 4, "accordion", "hidden_faq_body"),
                ("/pricing", 1, "modal", "hidden_comparison_table"),
            ],
        )
        self.assertEqual(report["pricing"]["sources"]["/pricing"]["prices"], [])
        self.assertNotIn("Switch at any time", json.dumps(report))

    def test_hidden_answer_signals(self):
        for body, expected in (
            ('<div class="primary-answer" hidden>Instant access.</div>', "hidden_primary_answer"),
            ('<div itemprop="acceptedAnswer" aria-hidden="TRUE">Check the guide.</div>', "hidden_faq_body"),
            ('<div class="faq-answer" style="visibility: hidden"><b>Details.</b></div>', "hidden_faq_body"),
            (
                '<div role="dialog" aria-hidden="true"><div role="table">Plan A</div></div>',
                "hidden_comparison_table",
            ),
            ('<div hidden id="S:1"><p>Streamed answer.</p></div>', "hidden_primary_answer"),
            (
                "<template><section data-primary-answer>Inert answer.</section></template>",
                "hidden_primary_answer",
            ),
            ("<p hidden>Hidden answer<p>Visible answer", "hidden_primary_answer"),
        ):
            with self.subTest(body=body):
                report = audit_render(html=body)
                self.assertEqual(codes(report), [expected])
                self.assertEqual(report["summary"]["high"], 1)

    def test_inactive_widgets_and_missing_content_are_review_signals(self):
        html = """<div role="tabpanel" data-state="inactive"><p>Check the guide.</p></div>
        <div class="accordion-collapse collapse">Check the guide.</div>
        <button aria-controls="pricing" aria-expanded="false">Price?</button>
        <div id="pricing">It costs $29.</div>
        <button role="tab" aria-controls="missing" aria-selected="false">More</button>
        <!--$?--><template id="B:1"></template><p>Loading...</p><!--/$-->
        <!--$!--><template data-dgst="BAILOUT_TO_CLIENT_SIDE_RENDERING"></template><!--/$-->
        <div data-client-only></div>"""
        report = audit_render(html=html)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["medium"], 7)
        self.assertCountEqual(
            codes(report),
            ["hidden_primary_answer", "hidden_faq_body", "hidden_faq_body", "missing_controlled_panel"]
            + ["client_only_shell"] * 3,
        )
        self.assertEqual(report["pricing"]["sources"]["/"]["prices"], [])

    def test_native_disclosures_visible_fallbacks_and_completed_boundaries(self):
        html = """<details><summary>Can I change plans?</summary><p>Yes.</p></details>
        <div role="tabpanel" class="tab-pane active"><p>Visible answer.</p></div>
        <dialog open><table><tr><td>Open</td></tr></table></dialog>
        <div class="accordion collapse show"><p>Visible FAQ.</p></div>
        <div role="tabpanel" hidden><span>It costs <b>$19</b>.</span></div>
        <noscript><p>It costs $19.</p></noscript>
        <div hidden class="faq"><p>Repeated copy.</p></div><p>Repeated copy.</p>
        <!--$--><p>Server content</p><!--/$-->
        <div data-client-only="false">Visible</div><div data-suspense="complete">Visible</div>"""
        report = audit_render(html=html)
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["pricing"]["sources"]["/"]["prices"][0]["amount"], "19")

    def test_unpopulated_panels_and_shells_have_no_invented_answers(self):
        report = audit_render(
            html="""
            <button aria-expanded="false" aria-controls="faq">How?</button><div id="faq" hidden></div>
            <div role="tabpanel" hidden>Loading...</div>
            <div data-suspense="pending">Loading...</div>
            <!--$?-->
            <template id="B:0"></template>Loading...<!--/$--><!--$!--><!--/$-->"""
        )
        self.assertEqual(codes(report), ["empty_interactive_panel"] * 2 + ["client_only_shell"] * 3)
        self.assertEqual(report["summary"]["high"], 0)
        report = audit_render(
            html='<section class="accordion" aria-expanded="false"><p>Answer.</p></section>'
        )
        self.assertEqual(codes(report), ["hidden_faq_body"])

    def test_no_script_execution_or_metadata_treated_as_visible_copy(self):
        html = """<title>Pricing coming soon</title>
        <style>.tab:after { content: "$55"; }</style>
        <script>document.write('<div role="tabpanel" hidden>$10</div>')</script>
        <script type="application/json">{"price":"$20"}</script>
        <nav><p hidden>Navigation</p></nav><div hidden><button>Open</button></div>
        <!-- <p hidden>Pricing coming soon</p> -->
        <p><del>$29</del> <strong>$19</strong></p>"""
        report = audit_render(html=html, pricing_html="$19")
        self.assertEqual(report["pages"]["/"], {"visible_words": 1, "jsonld_blocks": 0})
        self.assertEqual(codes(report), [])
        self.assertEqual(report["pricing"]["status"], "consistent")

    def test_incomplete_and_absent_surfaces(self):
        report = audit_render(html="<h1>Welcome</h1>", llms_txt="[Pricing](/pricing)")
        self.assertEqual(report["pricing"]["status"], "insufficient_evidence")
        self.assertEqual(set(report["pricing"]["sources"]), {"/", "/llms.txt"})
        self.assertIsNone(report["pricing"]["reference"])
        self.assertEqual(codes(report), [])
        report = audit_render(html="<p>Plans coming soon</p>", pricing_md="TBD")
        self.assertEqual(codes(report), [])
        self.assertEqual(report["pricing"]["status"], "insufficient_evidence")

    def test_stale_placeholders_and_drift_across_all_surfaces(self):
        report = audit_render(
            html="<main><h1>Coming soon</h1></main>"
            + ld({"@type": "Offer", "price": "12", "priceCurrency": "USD"}),
            pricing_html="<main><b>Pro</b><span>$19</span>/month</main>"
            + ld({"@type": "Product", "offers": [{"price": "Coming soon"}]}),
            pricing_md="Pro — USD 15 per month",
            llms_txt="- [Pricing](/pricing): **COMING SOON**",
        )
        self.assertEqual(report["pricing"]["status"], "drift")
        self.assertEqual(report["pricing"]["reference"], "/pricing")
        self.assertEqual({f["reference"] for f in report["findings"]}, {"/pricing"})
        self.assertEqual(
            {f["source"]: f["code"] for f in report["findings"]},
            {
                "/": "pricing_placeholder_conflict",
                "/#jsonld": "pricing_mismatch",
                "/pricing.md": "pricing_mismatch",
                "/llms.txt": "pricing_placeholder_conflict",
                "/pricing#jsonld": "pricing_placeholder_conflict",
            },
        )

    def test_equivalent_prices_nested_jsonld_partial_tiers_and_unrelated_launch(self):
        offers = [
            {
                "@graph": [
                    {
                        "@type": ["Thing", "https://schema.org/Product"],
                        "offers": [
                            {
                                "@type": "Offer",
                                "priceCurrency": "usd",
                                "priceSpecification": {"price": "1299.00", "unitCode": "MON"},
                            },
                            {"price": 9, "priceCurrency": "USD"},
                        ],
                    },
                    {"@type": "Article", "price": 99, "description": "Pricing coming soon"},
                ]
            }
        ]
        report = audit_render(
            html="<p>From $9 per month</p><p>New colors coming soon</p>",
            pricing_html="<p>Starter &#36;9.00/mo</p><p>Pro $1,299 a month</p>" + ld(offers),
            pricing_md="Starter 9 USD/mo\nPro USD 1,299.00/month",
            llms_txt="Plans from $9/month",
            jsonld=json.dumps({"@type": "Offer", "price": 9.0}),
        )
        self.assertEqual(report["pricing"]["status"], "consistent")
        self.assertEqual(codes(report), [])
        self.assertIn(
            {"amount": "1299", "currency": "USD", "period": "month"},
            report["pricing"]["sources"]["/pricing#jsonld"]["prices"],
        )

    def test_conflicting_currency_period_and_zero(self):
        for price in ("€10/month", "10 USD per year", "$0", "$10.01"):
            with self.subTest(price=price):
                report = audit_render(html="<p>$10/month</p>", pricing_md=price)
                self.assertEqual(codes(report), ["pricing_mismatch"])
        report = audit_render(html="$0", jsonld=ZERO_OFFER)
        self.assertEqual(report["pricing"]["status"], "consistent")

    def test_free_plan_and_free_trial_are_distinct(self):
        report = audit_render(html="Coming soon", pricing_html="<p>Free plan</p>", jsonld=ZERO_OFFER)
        self.assertEqual(codes(report), ["pricing_placeholder_conflict"])
        self.assertEqual(report["pricing"]["reference"], "/pricing")
        report = audit_render(html="Coming soon", pricing_html="<p>Free trial for 14 days</p>")
        self.assertEqual(report["pricing"]["status"], "insufficient_evidence")

    def test_bare_reference_cannot_mask_period_or_extra_price_drift(self):
        report = audit_render(html="$9/mo", pricing_html="$9", pricing_md="$9/year")
        self.assertEqual(codes(report), ["pricing_mismatch"])
        self.assertEqual(report["findings"][0]["reference"], "/")
        report = audit_render(html="$9", pricing_html="$9", pricing_md="$9 or $49")
        self.assertEqual(codes(report), ["pricing_mismatch"])
        report = audit_render(html="$9", pricing_html="From $9", pricing_md="$9 or $49")
        self.assertEqual(codes(report), [])

    def test_invalid_jsonld_is_reported_separately_from_price_signals(self):
        html = (
            "<p>$10</p>"
            + ld({"@type": "Article", "price": 42})
            + "<template>"
            + ld({"@type": "Offer", "price": 90})
            + "</template>"
            '<script type="application/ld+json">{"price":1,"price":2}</script>'
            '<script type="application/ld+json">{"price":NaN}</script>'
            '<script type="application/ld+json">{</script>'
        )
        report = audit_render(html=html, pricing_md="$10")
        self.assertEqual(codes(report), ["invalid_jsonld"])
        self.assertEqual(report["pages"]["/"]["jsonld_blocks"], 4)
        self.assertEqual(report["pricing"]["sources"]["/#jsonld"]["invalid_jsonld_blocks"], 3)
        self.assertEqual(report["pricing"]["status"], "insufficient_evidence")
        self.assertEqual(codes(audit_render(html='<script type="application/ld+json">{')), ["invalid_jsonld"])

    def test_bounded_and_cooperative(self):
        for value in (" ", None, True, "<div>" * 257, "x" * (MAX_CHARS + 1), "<a" * 30000):
            with self.assertRaises(ValueError):
                audit_render(html=value)
        with self.assertRaises(ValueError):
            audit_render(html="welcome", pricing_md=" ".join(f"\u0024{i}" for i in range(129)))
        with patch("parapro_aeo.common.time.monotonic", side_effect=[0, 40]):
            with self.assertRaises(DeadlineExceededError):
                audit_render(html="<p>Test</p>")
        report = audit_render(html="<dialog><p>Answer</p></dialog>" * 205)
        self.assertEqual(len(report["findings"]), 200)
        self.assertEqual(report["summary"]["high"], 205)
        self.assertEqual(report["omitted_findings"], 5)

    def test_cli_files_output_paths_and_exit_status(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = ["render-audit"]
        for flag, data in (
            ("--html-file", "<main>$9</main>"),
            ("--pricing-html", "<p>$9</p>"),
            ("--pricing-md", "USD 9"),
            ("--llms-txt", "Pricing coming soon"),
            ("--jsonld-file", ZERO_OFFER),
        ):
            path = root / flag[2:]
            path.write_text(data, encoding="utf-8")
            args.extend([flag, str(path)])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(cli.main(args), 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["schema"], "geo-seo-kit.render-audit.v1")
        self.assertFalse(report["ok"])
        output, markdown = root / "out.json", root / "out.md"
        self.assertEqual(
            cli.main(args + ["--fail-on-error", "--json-out", str(output), "--md-out", str(markdown)]), 1
        )
        self.assertEqual(json.loads(output.read_text("utf-8")), report)
        self.assertIn("pricing_placeholder_conflict", markdown.read_text("utf-8"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(args + ["--json-out", args[2]]), 2)
            self.assertEqual(cli.main(["render-audit", "--html-file", str(root / "missing")]), 2)
        self.assertEqual(Path(args[2]).read_text("utf-8"), "<main>$9</main>")

    def test_nul_bytes_rejected_in_text_and_jsonld_inputs(self):
        for field_name, payload in (
            ("pricing_md", "$9\x009/mo"),
            ("llms_txt", "Pricing com\x00ing soon"),
            ("jsonld", '{"@type":"Offer",\x00"price":9}'),
        ):
            with self.subTest(field=field_name), self.assertRaisesRegex(ValueError, "NUL"):
                audit_render(html="<main>$9</main>", **{field_name: payload})

    def test_cli_refuses_linked_input_and_output_ancestors(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        linked = root / "linked"
        linked.mkdir()
        plain = root / "plain.html"
        plain.write_text("<main>$9</main>", encoding="utf-8")
        linked_in = linked / "in.html"
        linked_in.write_text("<main>$9</main>", encoding="utf-8")
        linked_out = linked / "out.json"
        linked_md = linked / "out.md"

        def fake_is_linked(path):
            return Path(path) == linked

        with patch("parapro_aeo.common.is_linked", side_effect=fake_is_linked):
            for argv in (
                ["render-audit", "--html-file", str(linked_in)],
                ["render-audit", "--html-file", str(plain), "--pricing-md", str(linked_in)],
                ["render-audit", "--html-file", str(plain), "--json-out", str(linked_out)],
                ["render-audit", "--html-file", str(plain), "--md-out", str(linked_md)],
            ):
                with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(cli.main(argv), 2)
                self.assertIn("Refusing linked", err.getvalue())
        self.assertFalse(linked_out.exists())
        self.assertFalse(linked_md.exists())

    def test_generic_hidden_containers_capture_answer_text_and_skip_short_labels(self):
        for body in (
            "<div hidden>Switch plans anytime without cancellation fees.</div>",
            '<section style="display:none"><span>Annual billing saves twenty percent.</span></section>',
            "<template><li>Unlimited seats are included on every tier.</li></template>",
        ):
            with self.subTest(body=body):
                report = audit_render(html=body)
                self.assertEqual(codes(report), ["hidden_primary_answer"])
                self.assertEqual(report["summary"]["high"], 1)
        self.assertEqual(codes(audit_render(html="<div hidden>Close</div><div hidden>Beta badge</div>")), [])

    def test_block_split_billing_period_and_multi_tier_bare_reference_drift(self):
        report = audit_render(
            html="<div>$9</div><div>per month</div>",
            pricing_md="$9/year",
        )
        self.assertEqual(codes(report), ["pricing_mismatch"])
        self.assertEqual(
            report["pricing"]["sources"]["/"]["prices"],
            [{"amount": "9", "currency": "USD", "period": "month"}],
        )
        drift = audit_render(
            html="$9/mo\n$49/mo",
            pricing_html="<p>$9</p><p>$49</p>",
            pricing_md="$9/year\n$49/year",
        )
        self.assertEqual(codes(drift), ["pricing_mismatch"])
        self.assertEqual(drift["findings"][0]["reference"], "/")

    def test_panel_before_controlling_button_and_uppercase_aria_states(self):
        earlier = audit_render(
            html='<div id="later-panel">This answer precedes its toggle button.</div>'
            '<button aria-expanded="false" aria-controls="later-panel">Show</button>'
        )
        self.assertEqual(codes(earlier), ["hidden_faq_body"])
        self.assertEqual(earlier["pages"]["/"]["visible_words"], 0)
        upper = audit_render(
            html='<div role="TABPANEL" data-state="CLOSED"><p>Hidden tab answer.</p></div>'
            '<button role="TAB" aria-selected="FALSE" aria-controls="t1">Tab</button>'
            '<div id="t1"><p>Second hidden tab answer.</p></div>'
            '<div data-ssr="FALSE"></div>'
        )
        self.assertCountEqual(
            codes(upper),
            ["hidden_primary_answer", "hidden_primary_answer", "client_only_shell"],
        )

    def test_button_only_prices_participate_in_parity_without_counting_as_visible_prose(self):
        report = audit_render(
            html="<main><p>Choose a tier.</p><button>Start Pro for $29/mo</button></main>",
            pricing_md="Pro $19/mo",
        )
        self.assertEqual(report["pages"]["/"]["visible_words"], 3)
        self.assertEqual(codes(report), ["pricing_mismatch"])
        self.assertEqual(
            report["pricing"]["sources"]["/"]["prices"],
            [{"amount": "29", "currency": "USD", "period": "month"}],
        )
