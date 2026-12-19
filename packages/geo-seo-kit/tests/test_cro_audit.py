"""Regression tests for static HTML conversion readiness."""

import argparse
import inspect
import io
import json
import re
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from parapro_aeo import cro_audit as cro
from parapro_aeo.common import DeadlineBudget, DeadlineExceededError
from parapro_aeo.contract_validator import ContractValidationError, validate_artifact


CORPUS = Path(__file__).parent / "fixtures" / "cro_corpus_36.json"
SUBMITTERS = (
    '<button type="submit" {}>Get Started</button>',
    '<input type="submit" {} value="Get Started">',
)
FORM = '<form id="dest" action="/signup"></form>' + SUBMITTERS[0].format('form="dest"')


def landing(content, before="", after=""):
    return (
        f"<html><body>{before}<main><h1>Platform</h1>"
        "<p>Trusted by verified teams with SOC 2 encryption and 30-day money-back guarantee.</p>"
        f"{content}</main>{after}</body></html>"
    )


class CroAuditTests(unittest.TestCase):
    def assert_landing(self, html, expected):
        result = cro.audit_html_cro(html, page_type="landing")
        self.assertEqual((expected, expected), (result["has_primary_cta"], result["passed"]))

    def test_r12_h4_external_search_across_document(self):
        search = '<input type="search" form="dest">'
        cases = {
            "header": landing(FORM, before=f"<header>{search}</header>"),
            "nav": landing(FORM, before=f"<nav>{search}</nav>"),
            "aside": landing(FORM, before=f"<aside>{search}</aside>"),
            "footer": landing(FORM, after=f"<footer>{search}</footer>"),
            "before main": landing(FORM, before=search),
            "inside main": landing(search + FORM),
            "query name": landing(FORM, before='<header><input name="q" form="dest"></header>'),
            "placeholder": landing(FORM, before='<nav><input placeholder="Search docs" form="dest"></nav>'),
        }
        for location, html in cases.items():
            with self.subTest(location=location):
                self.assert_landing(html, False)
        self.assert_landing(landing(FORM, before=f"<template>{search}</template>"), True)
        self.assert_landing(landing(FORM, before='<header><input type="search"></header>'), True)

    def test_r12_m2_primary_cta_and_passed_are_consistent(self):
        pages = [{"url": f"https://example.com/{i}", "html": landing(content)}
                 for i, content in enumerate((FORM, ""))]
        report = cro.audit_conversion_readiness_mcp(pages=pages)
        validate_artifact("cro-audit", report)
        for i, page in enumerate(report["pages"]):
            self.assertIs(page["has_primary_cta"], page["opening_dom_cta"]["found"])
            self.assertIs(page["passed"], len(page["findings"]) == 0)
            for key in ("has_primary_cta", "passed"):
                corrupted = deepcopy(report)
                corrupted["pages"][i][key] = not page[key]
                with self.subTest(page=i, key=key), self.assertRaises(ContractValidationError):
                    validate_artifact("cro-audit", corrupted)

    def test_fable_n1_encoded_and_normalized_destinations(self):
        for target in ("/%6Cogin", "/%256Cogin", "/signup/../login", "/./login",
                       "/auth/%6Cogin", "/%70rivacy.html", "/%2573earch",
                       "/signup?next=%2Flogin&utm_source=search"):
            expected = target.startswith("/signup?")
            for control in (
                f'<a href="{target}">Start free trial</a>',
                f'<form action="/signup"><button formaction="{target}">Start free trial</button></form>',
            ):
                with self.subTest(control=control):
                    self.assert_landing(landing(control), expected)

    def test_matrix_parameters_on_cta_destinations(self):
        for target in ("/login;jsessionid=1", "/auth;x/login%3Bsession=1/next",
                       "/signup/..;foo/search;id=1", "/login%253Bjsessionid=1"):
            with self.subTest(target=target):
                self.assert_landing(landing(f'<a href="{target}">Start free trial</a>'), False)
                self.assert_landing(landing(FORM.replace("/signup", target)), False)
        self.assert_landing(landing(FORM.replace("/signup", "/signup;id=login?ref=search")), True)

    def test_six_signup_formaction_overrides(self):
        for parent in ("/search", "/register?ref=search", "/signup?utm_source=search"):
            for template in SUBMITTERS:
                with self.subTest(parent=parent, template=template):
                    submit = template.format('formaction="/signup"')
                    self.assert_landing(landing(f'<form action="{parent}"><input type="email">{submit}</form>'), True)

    def test_twenty_excluded_formaction_overrides(self):
        controls = SUBMITTERS + (
            '<button {}>Get Started</button>',
            '<input type="image" {} alt="Get Started" src="/btn.png">',
        )
        for target in ("/privacy.html", "/legal.html", "/terms.pdf", "/cookie.php", "/consent.aspx"):
            for template in controls:
                with self.subTest(target=target, template=template):
                    submit = template.format(f'formaction="{target}"')
                    self.assert_landing(landing(f'<form action="/signup"><input type="email">{submit}</form>'), False)

    def test_six_external_form_owners(self):
        for target in ("/search", "/privacy.html", "/signup"):
            for template in SUBMITTERS:
                with self.subTest(target=target, template=template):
                    submit = template.format('form="dest"')
                    html = landing(f'<form id="dest" action="{target}"></form>{submit}')
                    self.assert_landing(html, target == "/signup")

    def test_corpus_domains_and_36_exact_finding_sets(self):
        raw = CORPUS.read_text(encoding="utf-8")
        for host in set(re.findall(r"https?://([^/:'\"\s]+)", raw, re.I)):
            self.assertRegex(host, r"^(?:[\w-]+\.)*example\.(?:com|org|net)$")
        pages = json.loads(raw)["pages"]
        self.assertEqual(36, len(pages))
        report = cro.run_cro_audit_batch(pages)
        validate_artifact("cro-audit", report)
        for case, result in zip(pages, report["pages"], strict=True):
            with self.subTest(case=case["id"]):
                self.assertIs(case["expected_pass"], result["passed"])
                self.assertIs(result["passed"], len(result["findings"]) == 0)
                self.assertCountEqual(case["expected_findings"], [f["code"] for f in result["findings"]])
        self.assertEqual(1.0, report["evaluation_metrics"]["f1"])
        metrics = report["finding_level_metrics"]
        self.assertEqual(36, metrics["exact_page_finding_matches"])
        self.assertEqual(1.0, metrics["exact_match_rate"])
        self.assertEqual(1.0, metrics["f1"])

    def test_saved_crawl_status_blocks_dead_target(self):
        pages = [{"url": "https://example.org/", "html": landing('<a href="/signup">Get Started</a>')}]
        status = {
            "schema": "geo-seo-kit.crawl-status.v1",
            "urls": [{"url": "https://example.org/signup", "status_code": 404}],
        }
        report = cro.audit_conversion_readiness_mcp(pages=pages, crawl_status=status)
        page, = report["pages"]
        self.assertEqual(1, page["signals"]["dead_cta_target_count"])
        self.assertFalse(page["passed"])

    def test_shared_deadline_stops_parsing(self):
        expired = DeadlineBudget(deadline=float("-inf"), total_seconds=0.05)
        with self.assertRaises(DeadlineExceededError):
            cro.audit_html_cro(landing(FORM), page_type="landing", budget=expired)

    def test_mcp_signature_timeout_and_schema(self):
        handler = cro.audit_conversion_readiness_mcp
        props = cro.MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA["properties"]
        signature = inspect.signature(handler)
        self.assertEqual(set(props), set(signature.parameters))
        self.assertEqual(10.0, signature.parameters["timeout_seconds"].default)
        self.assertEqual("geo-seo-kit.cro-audit.v1", cro.CRO_AUDIT_SCHEMA)
        pages = [{"url": "https://example.org/", "html": landing(FORM)}]
        for seconds in (0.05, 30.0):
            self.assertEqual(cro.CRO_AUDIT_SCHEMA, handler(pages=pages, timeout_seconds=seconds)["schema"])
        for seconds in (True, 0.049, 30.01, float("inf")):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                handler(pages=pages, timeout_seconds=seconds)

    def test_cli_stdout(self):
        parser = argparse.ArgumentParser()
        cro.configure(parser)
        args = parser.parse_args(["--input", str(CORPUS)])
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, cro.run(args))
        report = json.loads(out.getvalue())
        validate_artifact("cro-audit", report)
        self.assertEqual(36, report["summary"]["total_pages"])
