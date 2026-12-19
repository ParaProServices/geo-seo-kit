import unittest
from unittest.mock import patch

from parapro_aeo import lint


URL = "https://example.org/guide"
META = '<meta name="robots" content="noindex, follow">'


class RobotsContradiction(unittest.TestCase):
    def contradictions(self, report):
        return [f["message"] for f in report["pages"][0]["findings"]
                if f["code"] == "robots_noindex_contradiction"]

    def test_explicit_default_and_blocked(self):
        for rule, reason in (("Allow: /guide", None), ("Disallow: /other", None),
                             ("Allow: /\nDisallow: /guide", "cannot see")):
            with self.subTest(rule=rule):
                report = lint.audit([URL], META, robots_txt="User-agent: *\n" + rule)
                if reason is None:
                    self.assertFalse(self.contradictions(report))
                    continue
                message, = self.contradictions(report)
                self.assertIn(reason, message.lower())

    def test_sitemap_ignores_trailing_path_slashes_only(self):
        for page, listed in ((URL, URL + "/"), (URL + "/?x=1", URL + "?x=1")):
            self.assertTrue(self.contradictions(lint.audit([page], META, sitemap_urls=[listed])))
        self.assertFalse(self.contradictions(lint.audit([URL], META, sitemap_urls=[URL + "?x=1"])))

    def test_malformed_sitemap_entry_warns_and_keeps_valid_entries(self):
        report = lint.audit([URL], META, sitemap_urls=["https://[", URL])
        warning, = [f for f in report["pages"][0]["findings"] if f["code"] == "invalid_sitemap_url"]
        self.assertEqual(warning["severity"], "warning")
        self.assertTrue(self.contradictions(report))

    def test_sitemap_requires_exact_membership_or_known_policy(self):
        for urls, expected in (([URL], 1), ([URL + "-other"], 0), ([], 0)):
            self.assertEqual(len(self.contradictions(lint.audit([URL], META, sitemap_urls=urls))), expected)
        self.assertFalse(self.contradictions(lint.audit([URL], "<p>ok</p>", robots_txt="User-agent: *\nAllow: /")))

    def test_header_scope(self):
        for tag, expected in (("noindex", 1), ("otherbot: noindex", 0), ("max-image-preview: none", 0)):
            page = lint.Response(URL, "", [dict(url=URL, status=200, location=None,
                                                content_type="text/html", x_robots_tag=[tag])])
            robots = lint.Response(URL, "User-agent: *\nAllow: /", [dict(url=URL, status=200)])
            with patch.object(lint, "fetch", side_effect=[page, robots]):
                self.assertEqual(len(self.contradictions(lint.audit([URL], sitemap_urls=[URL]))), expected)
