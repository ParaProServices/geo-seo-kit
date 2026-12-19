import unittest
from unittest.mock import patch

import aeo_site_setup_verifier as verifier


URL = "https://example.org/guide"
META = b'<meta name="robots" content="noindex">'


def crawl(robots, body=b"", status=200, *, listed=True, **headers):
    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return verifier.Response(url, 200, robots.encode(), "text/plain")
        if url.endswith("/sitemap.xml"):
            xml = f"<urlset><url><loc>{URL}</loc></url></urlset>" if listed else "<urlset/>"
            return verifier.Response(url, 200, xml.encode(), "application/xml")
        return verifier.Response(url, status, body, "text/html", **headers)

    with patch.object(verifier, "get_once", side_effect=get), patch.object(verifier.time, "sleep"):
        return verifier.crawl(URL, delay=0.25, check_sitemap_urls=True)


class Indexing(unittest.TestCase):
    def test_policy_and_sitemap(self):
        for rules, body, header, reason in (
            ("User-agent: *\nAllow: /", META, "", "sitemap"),
            ("User-agent: *\nDisallow: /other", b"", "noindex", "sitemap"),
            ("User-agent: Googlebot\nDisallow: /guide", META, "", "cannot see"),
        ):
            with self.subTest(rules=rules):
                result = crawl(rules, body, x_robots_tag=header)
                finding, = [f for f in result["findings"] if f["code"] == "robots_noindex_contradiction"]
                self.assertIn(reason, finding["message"].lower())
                self.assertIn("sitemap", finding["message"].lower())
                self.assertNotIn("allows", finding["message"].lower())

    def test_unlisted_noindex_requires_googlebot_block(self):
        for rule, expected in (("Allow: /", 0), ("Disallow: /guide", 1)):
            report = crawl("User-agent: Googlebot\n" + rule, META, listed=False)
            codes = [f["code"] for f in report["findings"]]
            self.assertIn("page_noindex", codes)
            self.assertEqual(codes.count("robots_noindex_contradiction"), expected)

    def test_retry_after_requires_ascii_calendar_and_matching_weekday(self):
        for value in ("١٢٠", "Wed, ٢١ Oct 2037 07:28:00 GMT", "Thu, 21 Oct 2037 07:28:00 GMT",
                      "Wed, 31 Feb 2037 07:28:00 GMT", "Wed, 21 Oct 2015 07:28:00 GMT"):
            with self.subTest(value=value):
                self.assertFalse(verifier._valid_retry_after(value))

    def test_seed_removal_findings_without_sitemap(self):
        for status, retry, state, severity in (
            (410, "", "permanent_removal", "info"),
            (503, "120", "temporary_outage", "medium"),
            (503, "", "temporary_outage", "high"),
            (503, "invalid", "temporary_outage", "high"),
        ):
            with self.subTest(status=status, retry=retry):
                report = crawl("User-agent: *\nAllow: /", status=status, retry_after=retry, listed=False)
                finding, = [f for f in report["findings"] if f.get("url") == URL and "removal_state" in f]
                self.assertEqual(finding["removal_state"], state)
                self.assertEqual(finding["severity"], severity)
                self.assertEqual(finding["code"], "removal_state_mismatch" if severity == "high"
                                 else "page_removal_state")

    def test_bot_specific_opt_out_does_not_imply_google_retirement(self):
        report = crawl("User-agent: *\nAllow: /", x_robots_tag="GPTBot: noindex")
        self.assertNotIn("robots_noindex_contradiction", [f["code"] for f in report["findings"]])
        self.assertNotIn("removal_state", report["pages"][0])

    def test_sitemap_probe_only(self):
        def get(url, **kwargs):
            if url.endswith("/robots.txt"):
                return verifier.Response(url, 200, b"User-agent: *\nAllow: /", "text/plain")
            if url.endswith(".xml"):
                xml = f"<urlset><url><loc>{URL}</loc></url></urlset>"
                return verifier.Response(url, 200, xml.encode(), "application/xml")
            return verifier.Response(url, 200, META if url == URL else b"ok", "text/html")

        with patch.object(verifier, "get_once", side_effect=get), patch.object(verifier.time, "sleep"):
            reports = [verifier.crawl("https://example.org/", check_sitemap_urls=True),
                       verifier.verify_setup(URL, dns_fixtures={})]
        for report in reports:
            finding, = [f for f in report["findings"] if f["code"] == "robots_noindex_contradiction"]
            self.assertEqual(finding["url"], URL)
            self.assertIn("sitemap", finding["message"].lower())

    def test_no_inference_when_blocked_or_indexable(self):
        for rules in ("User-agent: *\nDisallow: /", "User-agent: *\nAllow: /"):
            self.assertNotIn("robots_noindex_contradiction", [f["code"] for f in crawl(rules)["findings"]])

    def test_retirement_and_outage_guidance(self):
        for status, body, retry, state, warning in (
            (410, b"", "", "permanent_removal", False),
            (200, META, "", "soft_retirement", False),
            (503, b"", "120", "temporary_outage", False),
            (503, b"", "Wed, 21 Oct 2037 07:28:00 GMT", "temporary_outage", False),
            (503, b"", "", "temporary_outage", True),
            (503, b"", "Wed, 21 Oct 2037 07:28:00 GMT trailing", "temporary_outage", True),
            (503, b"", "-1", "temporary_outage", True),
            (404, b"", "", "review_removal", True),
            (500, b"", "", "review_outage", True),
        ):
            with self.subTest(status=status, retry=retry):
                report = crawl("User-agent: *\nAllow: /", body, status, retry_after=retry)
                self.assertEqual(report["pages"][0]["removal_state"], state)
                codes = {f["code"] for f in report["findings"]}
                self.assertEqual("removal_state_mismatch" in codes, warning)
                if status in (410, 503):
                    self.assertNotIn("page_fetch_failed", codes)
