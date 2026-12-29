"""Offline cross-page canonical and hreflang verification."""

import aeo_site_setup_verifier as v
from verify_fixtures import HOST, ROOT, SEED, OfflineSite


def canonical(target):
    return f'<link rel="canonical" href="{target}">'


def alternate(lang, target):
    return f'<link rel="alternate" hreflang="{lang}" href="{target}">'


def findings(report, code):
    return [f for f in report["findings"] if f["code"] == code]


class PageRelations(OfflineSite):
    def page(self, path, links, **kwargs):
        self.add(path, f"<html><head>{links}</head><body></body></html>", mime="text/html", **kwargs)

    def test_chain_from_html_and_link_headers_preserves_query_and_checks_noindex(self):
        self.page("/", '<base href="/guide/">' + canonical("item?v=1"))
        self.page("/guide/item?v=1", "", link_headers=('<?v=2>; rel="canonical"',))
        self.page("/guide/item?v=2", canonical("?v=2") + '<meta name="robots" content="noindex">')
        report = v.crawl(SEED, max_pages=1, max_depth=0)
        path = [SEED, ROOT + "/guide/item?v=1", ROOT + "/guide/item?v=2"]
        self.assertEqual(self.requests, [ROOT + "/robots.txt", *path])
        self.assertEqual(len(report["pages"]), 1)
        self.assertEqual(report["canonical_chains"], [path])
        self.assertEqual(findings(report, "canonical_chain")[0]["chain"], path)
        self.assertEqual(report["canonical_loops"], [])
        self.assertEqual(report["canonical_to_noindex"], [{"source": path[1], "target": path[2]}])
        self.assertEqual(findings(report, "canonical_to_noindex")[0]["canonical"], path[2])

    def test_cycle_including_header_noindex_emitted_once_from_any_alias(self):
        self.page("/", canonical("/old") + '<a href="/old">Go</a><a href="/c">C</a>')
        self.add("/old", status=301, location="/b")
        self.page("/b", canonical("/c"), x_robots_headers=("googlebot: noindex",))
        self.page("/c", "", link_headers=('</>; rel="canonical"',))
        report = v.crawl(SEED)
        loop = [SEED, ROOT + "/b", ROOT + "/c", SEED]
        self.assertEqual(report["canonical_loops"], [loop])
        self.assertEqual(len(findings(report, "canonical_loop")), 1)
        self.assertEqual(report["canonical_chains"], [])
        self.assertEqual(report["canonical_to_noindex"], [{"source": SEED, "target": ROOT + "/b"}])
        self.assertEqual(self.requests.count(ROOT + "/b"), 1)
        self.assertEqual(self.requests.count(ROOT + "/c"), 1)

    def test_canonical_target_respects_scoped_googlebot_meta(self):
        self.page("/", canonical("/b") + '<a href="/b">Target</a>')
        for agent, directive, expected in (("Googlebot", "NOINDEX", True), ("googlebot", "none", True),
                                           ("bingbot", "noindex", False), ("googlebot", "index", False)):
            with self.subTest(agent=agent, directive=directive):
                self.page("/b", f'<meta name="{agent}" content="{directive}">')
                report = v.crawl(SEED)
                self.assertEqual(bool(findings(report, "canonical_to_noindex")), expected)
                self.assertEqual(bool(findings(report, "page_noindex")), expected)
                self.assertFalse(report["pages"][1]["noindex_meta"])
                self.assertEqual(report["pages"][1].get("google_noindex_meta", False), expected)

    def test_two_page_loop_and_an_independent_chain(self):
        self.page("/", canonical("/b") + '<a href="/start">Start</a>')
        self.page("/b", canonical("/"))
        self.page("/start", canonical("/middle"))
        self.page("/middle", canonical("/end"))
        self.page("/end", canonical("/end"))
        report = v.crawl(SEED)
        self.assertEqual(report["canonical_loops"], [[SEED, ROOT + "/b", SEED]])
        self.assertEqual(report["canonical_chains"], [[ROOT + path for path in ("/start", "/middle", "/end")]])

    def test_conflicting_invalid_and_off_host_canonicals_are_never_followed(self):
        for links in (canonical("/a") + canonical("/b"), canonical("https://other.invalid/out"),
                      canonical("http://example.invalid/down"), canonical("https://[bad"), canonical("/")):
            with self.subTest(links=links):
                self.page("/", links)
                report = v.crawl(SEED)
                self.assertEqual(report["canonical_chains"], [])
                self.assertEqual(report["canonical_loops"], [])
                self.assertEqual(report["canonical_to_noindex"], [])
        self.assertEqual(set(self.requests), {ROOT + "/robots.txt", SEED})

    def test_canonical_probes_respect_robots_backoff_and_bad_responses(self):
        self.add("/robots.txt", "User-agent: *\nDisallow: /hidden\n")
        self.page("/", canonical("/hidden"))
        report = v.crawl(SEED)
        self.assertEqual(report["robots_skipped"], [ROOT + "/hidden"])
        self.assertNotIn(ROOT + "/hidden", self.requests)
        self.page("/", canonical("/busy"))
        self.add("/busy", status=503, x_robots_tag="noindex")
        report = v.crawl(SEED)
        self.assertIn("crawl_stopped:server backoff", report["incomplete_reasons"])
        self.assertIn("canonical_target_unverified", report["incomplete_reasons"])
        self.assertEqual(report["canonical_to_noindex"], [])
        self.assertEqual(report["canonical_chains"], [])

    def test_canonical_probes_have_a_shared_bound(self):
        self.page("/", canonical("/1"))
        for i in range(1, 31):
            self.page(f"/{i}", canonical(f"/{i + 1}"))
        report = v.crawl(SEED, max_pages=1)
        self.assertFalse(report["audit_complete"])
        self.assertIn("canonical_limit_reached", report["incomplete_reasons"])
        self.assertNotIn(ROOT + "/31", self.requests)
        self.assertEqual(report["canonical_chains"][0][-1], ROOT + "/30")

    def test_self_missing_on_source_and_target_return_link_is_present(self):
        self.page("/", alternate("es", "/es") + alternate("es", "/es"))
        self.page("/es", "", link_headers=('</>; rel="alternate"; hreflang="en"',))
        for command in (v.crawl, v.verify_setup):
            report = command(SEED)
            self.assertEqual(report["hreflang_missing_self"], [SEED, ROOT + "/es"])
            self.assertEqual([f["url"] for f in findings(report, "hreflang_missing_self")], [SEED, ROOT + "/es"])
            self.assertEqual(report["non_reciprocal_hreflang"], [])
        self.assertEqual(self.requests.count(ROOT + "/es"), 2)

    def test_three_languages_reuse_probes_and_check_returns_between_alternates(self):
        self.page("/", alternate("en", "/") + alternate("es", "/es") + alternate("fr", "/fr"))
        self.page("/es", alternate("es", "/es") + alternate("en", "/") + alternate("fr", "/fr"))
        self.page("/fr", alternate("fr", "/fr") + alternate("en", "/"))
        result = v.handle_tool("verify-setup", {"url": SEED}, allowed_hosts={HOST})
        report = result["structuredContent"]
        self.assertEqual(report["hreflang_missing_self"], [])
        self.assertEqual(report["non_reciprocal_hreflang"], [
            {"source": ROOT + "/es", "target": ROOT + "/fr", "hreflang": "fr"},
        ])
        self.assertEqual(len(findings(report, "hreflang_missing_return_link")), 1)
        self.assertEqual(self.requests.count(ROOT + "/es"), 1)
        self.assertEqual(self.requests.count(ROOT + "/fr"), 1)

    def test_alias_discovered_late_resolves_self_and_return_links(self):
        self.add("/start", status=301, location="/")
        self.page("/", alternate("es", "/es") + alternate("en", "/start"))
        self.page("/es", alternate("es", "/es") + alternate("en", "/en"))
        self.add("/en", status=302, location="/")
        report = v.crawl(ROOT + "/start")
        self.assertEqual(report["hreflang_missing_self"], [])
        self.assertEqual(report["non_reciprocal_hreflang"], [])
        self.assertEqual(report["broken_hreflang_links"], [])
        self.assertEqual(self.requests.count(ROOT + "/start"), 1)

    def test_invalid_ineligible_and_unparsed_alternates_do_not_claim_missing_return(self):
        self.add("/robots.txt", "User-agent: *\nDisallow: /blocked\n")
        self.page("/", alternate("en", "/") + alternate("fr", "/blocked") + alternate("de", "/file")
                  + alternate("es", "https://other.invalid/") + alternate("bad lang", "/bad"))
        self.add("/file", "not HTML")
        report = v.crawl(SEED)
        self.assertEqual(report["hreflang_missing_self"], [])
        self.assertEqual(report["non_reciprocal_hreflang"], [])
        self.assertEqual(report["broken_hreflang_links"], [])
        self.assertEqual(report["robots_skipped"], [ROOT + "/blocked"])
        self.assertIn("hreflang_target_unverified", report["incomplete_reasons"])

    def test_truncated_declarations_do_not_establish_missing_self_or_canonical_target(self):
        self.page("/", alternate("fr", "/fr") * 50 + alternate("en", "/")
                  + canonical("/first") * 10 + canonical("/another"))
        self.page("/fr", alternate("en", "/") + alternate("fr", "/fr"))
        report = v.crawl(SEED)
        self.assertIn("hreflang_limit_reached", report["incomplete_reasons"])
        self.assertIn("canonical_limit_reached", report["incomplete_reasons"])
        self.assertEqual(report["hreflang_missing_self"], [])
        self.assertEqual(report["non_reciprocal_hreflang"], [])
        self.assertNotIn(ROOT + "/first", self.requests)

    def test_canonical_alternate_and_sitemap_share_one_target_fetch(self):
        self.page("/", alternate("en", "/") + alternate("es", "/es") + canonical("/es"))
        self.page("/es", alternate("es", "/es") + alternate("en", "/"), x_robots_tag="noindex")
        self.add("/sitemap.xml", f"<urlset><url><loc>{ROOT}/es</loc></url></urlset>")
        report = v.crawl(SEED, check_sitemap_urls=True)
        self.assertEqual(self.requests.count(ROOT + "/es"), 1)
        self.assertEqual(report["canonical_to_noindex"], [{"source": SEED, "target": ROOT + "/es"}])
        self.assertEqual(len(findings(report, "robots_noindex_contradiction")), 1)
        self.assertEqual(report["non_reciprocal_hreflang"], [])
        self.assertEqual(report["hreflang_missing_self"], [])

    def test_verify_setup_does_not_emit_incidental_canonical_relations(self):
        self.page("/", alternate("en", "/") + alternate("es", "/es") + canonical("/es"))
        self.page("/es", alternate("es", "/es") + alternate("en", "/"), x_robots_tag="noindex")
        setup_report = v.verify_setup(SEED)
        for key in ("canonical_chains", "canonical_loops", "canonical_to_noindex"):
            self.assertNotIn(key, setup_report)
        self.assertEqual(findings(setup_report, "canonical_to_noindex"), [])

    def test_unresolved_hreflang_aliases_after_budget_do_not_claim_missing_self_or_return(self):
        # 30 alternates exhaust the relation budget before /en-self and /es-return can be resolved.
        extras = "".join(alternate(f"x-{i}", f"/p{i}") for i in range(30))
        self.page("/", extras + alternate("en", "/en-self"))
        for i in range(30):
            self.page(f"/p{i}", alternate(f"x-{i}", f"/p{i}") + alternate("en", "/en-self"))
        self.add("/en-self", status=301, location="/")
        report = v.verify_setup(SEED)
        self.assertIn("hreflang_limit_reached", report["incomplete_reasons"])
        self.assertIn("hreflang_target_unverified", report["incomplete_reasons"])
        self.assertEqual(report["hreflang_missing_self"], [])
        self.assertEqual(report["non_reciprocal_hreflang"], [])
        self.assertEqual(findings(report, "hreflang_missing_self"), [])
        self.assertEqual(findings(report, "hreflang_missing_return_link"), [])
        incomplete = findings(report, "audit_incomplete")
        self.assertEqual(len(incomplete), 1)
        self.assertIn("Setup audit coverage was incomplete", incomplete[0]["message"])
        self.assertNotIn("Crawl coverage", incomplete[0]["message"])
