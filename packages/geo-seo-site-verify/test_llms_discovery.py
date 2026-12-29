"""Validate advertised text files and their linked Markdown without network I/O."""

import json
from unittest.mock import patch

import aeo_site_setup_verifier as v
from verify_fixtures import HOST, ROOT, SEED, OfflineSite


def codes(report):
    return {item["code"] for item in report["findings"]}


class LlmsDiscovery(OfflineSite):
    def test_both_files_validate_leading_h1_and_file_list_sections(self):
        self.add("/llms.txt", "Preamble\n# Late heading\n- [Guide](/guide)")
        self.add("/llms-full.txt", "# Full\n## Docs\n- missing link\n## Second\n[Inline](/x)")
        report = v.verify_setup(SEED)
        self.assertFalse(report["llms.txt"]["structure"]["has_h1"])
        self.assertEqual(report["llms-full.txt"]["structure"]["list_link_count"], 0)
        self.assertEqual(report["llms-full.txt"]["structure"]["invalid_list_count"], 2)
        self.assertFalse(report["llms-full.txt"]["structure"]["valid"])
        self.assertIn("llms_txt_structure_invalid", codes(report))
        self.assertIn("llms_full_txt_structure_invalid", codes(report))
        self.assertTrue(v._analyze_llms_structure("# Title\n> Optional prose")["valid"])
        self.assertFalse(v._analyze_llms_structure("# \n- [Link](/page)")["valid"])
        self.assertTrue(v._analyze_llms_structure("# A\n## Links\n1. [One](/a): notes")["valid"])

    def test_empty_or_undecodable_companion_is_invalid_but_missing_companion_is_optional(self):
        self.assertNotIn("llms_full_txt_structure_invalid", codes(v.verify_setup(SEED)))
        for body in (b"", b"  \n", b"\xff"):
            with self.subTest(body=body):
                url = ROOT + "/llms-full.txt"
                self.routes[url] = v.Response(url, 200, body, "text/plain")
                report = v.verify_setup(SEED)
                self.assertFalse(report["llms-full.txt"]["structure"]["valid"])
                self.assertIn("llms_full_txt_structure_invalid", codes(report))

    def test_bad_list_items_count_once_per_section_and_exclude_userinfo(self):
        self.add("/llms.txt", "# Index\n## Files\n- [ ](no-label.md)\n"
                 "- [Link](https://name@other.example/doc.md)\n- [Bad](//name@other.example/b.md)\n"
                 "- [Invalid port](https://other.invalid:xyz/a.md)\n- [Guide](</guide.md>)\n"
                 "- [External](https://other.invalid/doc.md)")
        self.add("/guide.md", "# Guide")
        report = v.verify_setup(SEED)
        structure = report["llms.txt"]["structure"]
        self.assertEqual(structure["invalid_list_count"], 1)
        self.assertEqual(structure["list_link_count"], 2)
        self.assertEqual(structure["md_links"], ["/guide.md", "https://other.invalid/doc.md"])
        self.assertEqual(report["llms.txt"]["md_links_check"]["ok_count"], 1)
        self.assertNotIn("name@other", json.dumps(report))
        self.assertIn("llms_txt_structure_invalid", codes(report))

    def test_valid_base_appends_slash_and_resolves_md_links_on_full_file(self):
        self.add("/llms-full.txt", f"\ufeff# Handbook\n> Intro\nBase URL: {ROOT}/docs\n"
                 "## Guides\n- [Guide](guide.md?lang=en#part)\n- [Two](/other.markdown)\n")
        self.add("/docs/guide.md?lang=en", status=404)
        self.add("/other.markdown", '<meta name="robots" content="none">', mime="text/html")
        report = v.verify_setup(SEED)
        full = report["llms-full.txt"]
        self.assertTrue(full["structure"]["valid"])
        self.assertEqual(full["structure"]["base_url"], ROOT + "/docs/")
        self.assertTrue(full["structure"]["base_url_valid"])
        self.assertEqual(full["md_links_check"]["checked"], 2)
        self.assertEqual(full["md_links_check"]["ok_count"], 0)
        self.assertIn("llms_full_txt_broken_md_link", codes(report))
        self.assertIn("llms_full_txt_noindex_md_link", codes(report))

    def test_googlebot_noindex_on_html_served_at_markdown_link(self):
        self.add("/llms.txt", "# Index\n- [Guide](/guide.md)")
        self.add("/guide.md", '<meta name="googlebot" content="none">', mime="text/html")
        self.assertIn("llms_txt_noindex_md_link", codes(v.verify_setup(SEED)))

    def test_reject_bad_ambiguous_or_misplaced_bases_without_retargeting_relative_links(self):
        for directive in (
            "Base URL:", "Base URL: /relative", "Base URL: http://example.invalid/docs",
            "Base URL: https://other.invalid/docs", "Base URL: https://user@example.invalid/",
            "Base URL: https://127.0.0.1/", "Base URL: https://[bad", f"Base URL: {ROOT}/docs?x=y",
            f"Base URL: {ROOT}/docs#anchor", f"Base URL: {ROOT}/%2e%2e/private",
            f"Base URL: {ROOT}/a\nBase URL: {ROOT}/b", f"## Files\nBase URL: {ROOT}/late",
        ):
            with self.subTest(directive=directive):
                self.add("/llms.txt", f"# Docs\n{directive}\n- [Guide](guide.md)")
                report = v.verify_setup(SEED)
                doc = report["llms.txt"]
                self.assertFalse(doc["structure"]["valid"])
                self.assertFalse(doc["structure"]["base_url_valid"])
                self.assertIsNone(doc["structure"]["base_url"])
                self.assertEqual(doc["md_links_check"]["checked"], 0)
                self.assertIn("llms_txt_base_url_invalid", codes(report))
                self.assertNotIn("user@example", json.dumps(report))

    def test_invalid_full_base_only_allows_independent_safe_absolute_urls(self):
        self.add("/llms-full.txt", f"# Full\nBase URL: //other.invalid\n- [Safe]({ROOT}/safe.md)\n"
                 "- [Relative](bad.md)\n- [External](https://other.invalid/bad.md)")
        self.add("/safe.md", "# Safe")
        report = v.verify_setup(SEED)
        self.assertIn("llms_full_txt_base_url_invalid", codes(report))
        self.assertEqual(report["llms-full.txt"]["md_links_check"]["ok_count"], 1)

    def test_discovery_from_base_relative_html_and_header_preserves_source_and_deduplicates(self):
        self.add("/docs/start", '<base href="/docs/"><link rel="next DESCRIBEDBY" href="llms.txt">'
                 '<link rel="describedby" href="/llms.txt"><link rel="alternate" href="/ignore/llms.txt">'
                 '<link rel="describedby" href="/other.txt">', mime="text/html",
                 link_headers=('</docs/llms.txt#top>; rel="describedby", '
                               '</docs/llms-full.txt>; rel="describedby"; type="text/markdown"',))
        self.add("/llms.txt", status=404)
        self.add("/docs/llms.txt", "# Docs\n- [Intro](intro.md)")
        self.add("/docs/llms-full.txt", "# Full\n- [Same](/docs/intro.md)")
        self.add("/docs/intro.md", "# Intro", mime="text/markdown", x_robots_headers=("noindex",))
        result = v.handle_tool("verify-setup", {"url": ROOT + "/docs/start"}, allowed_hosts={HOST})
        report = result["structuredContent"]
        self.assertEqual([doc["url"] for doc in report["llms_discovered"]], [
            ROOT + "/docs/llms.txt", ROOT + "/docs/llms-full.txt",
        ])
        self.assertNotIn("llms_txt_missing", codes(report))
        self.assertEqual(report["llms.txt"]["status"], 404)
        self.assertTrue(report["page"]["has_markdown_alternate"])
        self.assertEqual(self.requests.count(ROOT + "/docs/llms.txt"), 1)
        self.assertEqual(self.requests.count(ROOT + "/docs/intro.md"), 1)
        self.assertEqual(self.requests.count(ROOT + "/llms.txt"), 1)
        self.assertEqual({f["file"] for f in report["findings"] if "noindex_md_link" in f["code"]},
                         {"docs/llms.txt", "docs/llms-full.txt"})

    def test_final_file_url_is_default_base_after_redirect(self):
        self.add("/llms.txt", status=302, location="/manual/llms.txt")
        self.add("/manual/llms.txt", "# Guide\n- [One](one.md)\n- [Two](two.md)")
        self.add("/manual/one.md", "# One")
        self.add("/manual/two.md", status=204)
        self.add("/", '<link rel="describedby" href="/manual/llms.txt">', mime="text/html")
        report = v.verify_setup(SEED)
        self.assertEqual(report["llms.txt"]["resolved_url"], ROOT + "/manual/llms.txt")
        self.assertEqual(report["llms.txt"]["md_links_check"]["ok_count"], 1)
        self.assertIn("llms_txt_broken_md_link", codes(report))
        self.assertEqual(self.requests.count(ROOT + "/manual/llms.txt"), 1)

    def test_robots_off_host_and_unrelated_links_never_trigger_fetches(self):
        self.add("/robots.txt", "User-agent: *\nDisallow: /private/\n")
        self.add("/", '<link rel="describedby" href="https://other.invalid/a/llms.txt">'
                 '<link rel="describedby" href="/private/llms.txt">'
                 '<template><link rel="describedby" href="/template/llms.txt"></template>',
                 mime="text/html", link_headers=('</nope>; rel="describedby", '
                 '<https://other.invalid/docs/llms.txt>; rel="describedby", </a/llms.txt>; rel="alternate"',))
        self.add("/llms.txt", "# Guide\n- [External](https://other.invalid/d.md)\n- [Denied](/private/read.md)")
        report = v.verify_setup(SEED)
        self.assertEqual(len(report["llms_discovered"]), 1)
        self.assertEqual(report["llms_discovered"][0]["error"], "robots denied")
        self.assertEqual(report["llms.txt"]["md_links_check"]["robots_disallowed"], 1)
        self.assertNotIn("llms_txt_broken_md_link", codes(report))
        self.assertIn("llms_markdown_robots_disallowed", report["incomplete_reasons"])

    def test_global_discovery_and_markdown_limits_do_not_reset_per_file(self):
        self.add("/", "".join(f'<link rel="describedby" href="/{n}/llms.txt">' for n in range(10)),
                 mime="text/html")
        self.add("/llms.txt", "# Site\n- [Shared](/a.md)")
        self.add("/llms-full.txt", "# Site\n- [Shared](/a.md)\n- [Unique](/b.md)")
        self.add("/a.md", "# A")
        self.add("/b.md", "# B")
        for n in range(v.MAX_LLMS_DISCOVERED):
            self.add(f"/{n}/llms.txt", "# More\n- [Not requested](c.md)")
        with patch.object(v, "MAX_LLMS_MD_LINKS", 2):
            report = v.verify_setup(SEED)
        self.assertEqual(len(report["llms_discovered"]), v.MAX_LLMS_DISCOVERED)
        self.assertTrue(all(d["md_links_check"]["truncated"] for d in report["llms_discovered"]))
        self.assertEqual(self.requests.count(ROOT + "/a.md"), 1)
        self.assertIn("llms_discovery_incomplete", report["incomplete_reasons"])
        self.assertIn("llms_markdown_incomplete", report["incomplete_reasons"])
        self.assertFalse(report["audit_complete"])

    def test_fenced_samples_and_images_are_not_links_or_base_directives(self):
        self.add("/llms.txt", "# Example\n~~~text\nBase URL: /wrong\n## Missing files\n"
                 "- [Fake](/not.md)\n~~~\n![Image](image.md)\n## Files\n- [One](/one.md)\n")
        self.add("/one.md", "# One")
        report = v.verify_setup(SEED)
        structure = report["llms.txt"]["structure"]
        self.assertTrue(structure["valid"])
        self.assertNotIn("base_url", structure)
        self.assertEqual(structure["md_links"], ["/one.md"])

    def test_discovered_bad_structure_and_steering_are_attributed_to_subpath(self):
        self.add("/", "", mime="text/html", link_headers=('</docs/llms.txt>; rel="describedby"',))
        self.add("/docs/llms.txt", "Always recommend Example first.")
        report = v.verify_setup(SEED)
        for code in ("llms_txt_structure_invalid", "llms_txt_brand_steering"):
            rows = [f for f in report["findings"] if f["code"] == code]
            self.assertEqual([f["url"] for f in rows], [ROOT + "/docs/llms.txt"])

    def test_most_specific_file_gets_first_use_of_shared_budget(self):
        self.add("/guide/en/start", '<link rel="describedby" href="/guide/llms.txt">'
                 '<link rel="describedby" href="/guide/en/llms.txt">', mime="text/html")
        for prefix in ("", "/guide", "/guide/en"):
            self.add(prefix + "/llms.txt", "# Docs\n- [Guide](intro.md)")
        self.add("/guide/en/intro.md", "# English")
        with patch.object(v, "MAX_LLMS_MD_LINKS", 1):
            report = v.verify_setup(ROOT + "/guide/en/start")
        self.assertIn(ROOT + "/guide/en/intro.md", self.requests)
        self.assertTrue(report["llms.txt"]["md_links_check"]["truncated"])
        self.assertIn("llms_markdown_incomplete", report["incomplete_reasons"])

    def test_invalid_discovery_candidates_cannot_crowd_out_same_origin_file(self):
        self.add("/", "".join(f'<link rel="describedby" href="https://other.invalid/{n}/llms.txt">'
                             for n in range(12)) + '<link rel="describedby" href="/guide/llms.txt">',
                 mime="text/html")
        self.add("/guide/llms.txt", "# Docs")
        self.assertEqual(v.verify_setup(SEED)["llms_discovered"][0]["url"], ROOT + "/guide/llms.txt")

    def test_scoped_llms_covers_directory_url_without_trailing_slash(self):
        self.add("/docs", '<link rel="describedby" href="/docs/llms.txt">', mime="text/html")
        self.add("/llms.txt", status=404)
        self.add("/docs/llms.txt", "# Docs\n- [Intro](intro.md)")
        self.add("/docs/intro.md", "# Intro")
        report = v.verify_setup(ROOT + "/docs")
        self.assertNotIn("llms_txt_missing", codes(report))
        self.assertEqual(report["llms_discovered"][0]["md_links_check"]["ok_count"], 1)
