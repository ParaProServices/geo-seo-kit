import json
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import claims, lint
from parapro_aeo.network import Response
from parapro_aeo.profile import load_profile
from parapro_aeo.vocabulary import DOMAINS, SCHEMA_TYPES

EX = Path(__file__).resolve().parents[1] / "examples"
URL = "https://atlas.invalid/guide"


class PageTests(unittest.TestCase):
    def setUp(self):
        self.profile = load_profile(EX / "brand_profile.json")

    def page(self, html):
        with patch.object(
            lint, "fetch", side_effect=AssertionError("offline network")
        ) as fetch:
            report = lint.audit([URL], html, self.profile)
            fetch.assert_not_called()
        page = report["pages"][0]
        self.codes = {f["code"] for f in page["findings"]}
        return page

    def test_metrics_capsules_and_exclusions(self):
        page = self.page((EX / "offline/guide.html").read_text("utf8"))
        self.assertFalse(self.codes)
        self.assertEqual(page["metrics"]["covered"], 3)
        self.assertGreaterEqual(page["metrics"]["main_words"], 150)
        page = self.page(
            "<nav>ignore</nav><main><h1>Alpha</h1><p>in<b>line</b></p><div hidden>Atlas guarantees delivery</div></main>"
        )
        self.assertEqual(page["metrics"]["main_words"], 2)
        self.assertIn("V03.promise", self.codes)

    def test_redaction_and_comparison_scope(self):
        page = self.page(
            "<title>legacy-retired-example%2Einvalid</title><h1>Atlas</h1>"
        )
        self.assertIn("V03.restricted", self.codes)
        self.assertNotIn("legacy-retired", json.dumps(page))
        self.profile["lint_rules"][0]["allow_comparison"] = True
        self.page("<h2>Comparison of options</h2><p>Atlas guarantees delivery</p>")
        self.assertNotIn("V03.promise", self.codes)
        self.page(
            "<h2>Comparison of options</h2><h2>Terms</h2><p>Atlas guarantees delivery</p>"
        )
        self.assertIn("V03.promise", self.codes)

    def test_jsonld_and_metadata(self):
        self.assertEqual(len(SCHEMA_TYPES), 939)
        self.assertTrue(
            {"Date", "Time", "DateTime", "Quantity", "Text", "Number", "Boolean"}
            <= SCHEMA_TYPES
        )
        self.assertIn("Organization", DOMAINS["logo"])
        page = self.page("""<meta name="robots" content="noindex,max-snippet:0">
        <link rel="canonical" href="/other"><script type="application/ld+json">
        {"@graph":[{"@type":"SoftwareApplication","areaServed":"Local"},{"@type":"MadeUpType"},{}]}
        </script><script type="application/ld+json">{"x":NaN}</script>""")
        self.assertTrue(
            {
                "V02.noindex",
                "V02.nosnippet",
                "V02.canonical",
                "V05.type_missing",
                "V05.type_unknown",
                "V05.jsonld_parse",
                "V05.schema_domain",
            }
            <= self.codes
        )
        self.assertEqual(page["schema"]["scripts"], 2)

    def test_description_and_social_metadata(self):
        self.page('''<meta NAME="Description" content="Short &amp; clear">
        <meta property="og:title" content="  ">
        <meta property="og:image" content="https://atlas.invalid/card.png">
        <template><meta name="twitter:card" content="summary"></template>
        <meta name="twitter:title" content="Atlas">''')
        expected = {
            "V02.description_length", "V02.og_title_missing",
            "V02.og_description_missing", "V02.og_url_missing",
            "V02.twitter_card_missing", "V02.twitter_description_missing",
        }
        self.assertTrue(expected <= self.codes)
        self.assertNotIn("V02.og_image_missing", self.codes)
        self.assertNotIn("V02.twitter_title_missing", self.codes)
        for size in (119, 120, 160, 161):
            with self.subTest(size=size):
                self.page(f'<meta name="description" content=" {"é" * size} ">')
                self.assertEqual("V02.description_length" in self.codes, size in (119, 161))
        self.page('<meta name="description" content=" &nbsp; ">')
        self.assertIn("V02.description_missing", self.codes)

    def test_language_pair_and_depth(self):
        page = self.page("<div>" * 201)
        self.assertIn("input.parse", self.codes)
        other = dict(page, url="https://atlas.invalid/es/guide")
        self.assertEqual(
            lint.parity([page, other])[0]["findings"][0]["code"], "V11.unavailable"
        )

    def test_custom_language_pair(self):
        urls = {"fr": URL, "de": "https://atlas.invalid/de/guide"}
        sides = []
        for lang, url in urls.items():
            page = self.page("<html lang='" + lang + "'><h1>Atlas</h1></html>")
            page.update(
                url=url,
                final_url=url,
                hreflang={k: [v] for k, v in {**urls, "x-default": URL}.items()},
            )
            page["schema"].update(inLanguage=[lang], language_nodes=[[lang]])
            sides.append(page)
        pair = lint.parity(sides, ["fr", "de"])[0]
        self.assertEqual(pair, dict(**urls, findings=[]))
        sides[1]["lang"] = "en"
        self.assertEqual(
            lint.parity(sides, ["fr", "de"])[0]["findings"][0]["code"], "V11.lang"
        )

    def test_multi_language_hreflang_reciprocity_matrix(self):
        urls = {
            "en": "https://atlas.invalid/en/guide",
            "es": "https://atlas.invalid/es/guide",
            "fr": "https://atlas.invalid/fr/guide",
        }
        sides = []
        for lang, url in urls.items():
            page = self.page(f"<html lang='{lang}'><h1>Atlas</h1></html>")
            page.update(
                url=url,
                final_url=url,
                hreflang={k: [v] for k, v in {**urls, "x-default": urls["en"]}.items()},
            )
            page["schema"].update(inLanguage=[lang], language_nodes=[[lang]])
            sides.append(page)
        self.assertEqual(lint.parity(sides, ("en", "es", "fr"))[0]["findings"], [])
        self.assertEqual(lint.parity(sides)[0]["findings"], [])
        # Breaking reciprocity on the 3rd language must be caught by both explicit 3-lang and auto-matrix checks.
        sides[2]["hreflang"].pop("es")
        codes_3 = [f["code"] for f in lint.parity(sides, ("en", "es", "fr"))[0]["findings"]]
        codes_auto = [f["code"] for f in lint.parity(sides)[0]["findings"]]
        self.assertIn("V11.hreflang", codes_3)
        self.assertIn("V11.hreflang", codes_auto)

        with self.assertRaises(ValueError):
            lint.parity(sides, ("en", "en"))

        # Transitive 4-language expansion (en/es -> fr -> de) + cluster deduplication.
        de_url = "https://atlas.invalid/de/anleitung"
        de_page = self.page("<html lang='de'><h1>Atlas</h1></html>")
        de_page.update(
            url=de_url,
            final_url=de_url,
            hreflang={k: [v] for k, v in {**urls, "de": de_url, "x-default": urls["en"]}.items()},
        )
        de_page["schema"].update(inLanguage=["de"], language_nodes=[["de"]])
        sides[2]["hreflang"]["es"] = [urls["es"]]
        sides[2]["hreflang"]["de"] = [de_url]
        groups = lint.parity([*sides, de_page])
        self.assertEqual(len(groups), 1)
        self.assertIn("V11.hreflang", [f["code"] for f in groups[0]["findings"]])

        # Multiple hreflang codes pointing to the same URL (e.g. en + en-us -> /en/guide) must pass cleanly.
        alias_hrefs = {
            "en": [urls["en"]],
            "en-us": [urls["en"]],
            "es": [urls["es"]],
            "x-default": [urls["en"]],
        }
        alias_sides = []
        for lang in ("en", "es"):
            p = self.page(f"<html lang='{lang}'><h1>Atlas</h1></html>")
            p.update(url=urls[lang], final_url=urls[lang], hreflang=dict(alias_hrefs))
            p["schema"].update(inLanguage=[lang], language_nodes=[[lang]])
            alias_sides.append(p)
        self.assertEqual(lint.parity(alias_sides)[0]["findings"], [])

        # Regional subtags (pt-br) with matching html lang="pt-br" and reciprocal hreflang="pt-br" must pass cleanly.
        pt_urls = {
            "en": "https://atlas.invalid/en/guide",
            "es": "https://atlas.invalid/es/guide",
            "pt-br": "https://atlas.invalid/pt-br/guide",
        }
        pt_hrefs = {k: [v] for k, v in {**pt_urls, "x-default": pt_urls["en"]}.items()}
        pt_sides = []
        for lang, url in pt_urls.items():
            p = self.page(f"<html lang='{lang}'><h1>Atlas</h1></html>")
            p.update(url=url, final_url=url, hreflang=dict(pt_hrefs))
            p["schema"].update(inLanguage=[lang], language_nodes=[[lang]])
            pt_sides.append(p)
        self.assertEqual(lint.parity(pt_sides, ("en", "es", "pt-br"))[0]["findings"], [])
        self.assertEqual(lint.parity(pt_sides)[0]["findings"], [])

        # Root "/" + "/es" with only regional hreflang codes ("en-us", "es-mx") must still pair and compare.
        reg_urls = {"en-us": "https://atlas.invalid/", "es-mx": "https://atlas.invalid/es"}
        reg_hrefs = {**{k: [v] for k, v in reg_urls.items()}, "x-default": [reg_urls["en-us"]]}
        reg_root = self.page("<html lang='en-US'><h1>Atlas</h1></html>")
        reg_root.update(url=reg_urls["en-us"], final_url=reg_urls["en-us"], hreflang=dict(reg_hrefs))
        reg_root["schema"].update(inLanguage=["en"], language_nodes=[["en"]])
        reg_es = self.page("<html lang='es-MX'><h1>Atlas</h1></html>")
        reg_es.update(url=reg_urls["es-mx"], final_url=reg_urls["es-mx"], hreflang=dict(reg_hrefs))
        reg_es["schema"].update(inLanguage=["es"], language_nodes=[["es"]])
        self.assertEqual(len(lint.parity([reg_root, reg_es])), 1)

        # Root "/" + "/es" without hreflang where root has wrong html lang="es" must still pair and report errors.
        bad_root = self.page("<html lang='es'><h1>Atlas</h1></html>")
        bad_root.update(url="https://atlas.invalid/", final_url="https://atlas.invalid/", hreflang={})
        bad_root["schema"].update(inLanguage=["es"], language_nodes=[["es"]])
        plain_es = self.page("<html lang='es'><h1>Atlas</h1></html>")
        plain_es.update(url="https://atlas.invalid/es", final_url="https://atlas.invalid/es", hreflang={})
        plain_es["schema"].update(inLanguage=["es"], language_nodes=[["es"]])
        bad_groups = lint.parity([bad_root, plain_es])
        self.assertEqual(len(bad_groups), 1)
        bad_codes = {f["code"] for f in bad_groups[0]["findings"]}
        self.assertTrue({"V11.lang", "V11.hreflang"} <= bad_codes)

        # Competing regional pages + markdown expanded-language headings in both page orders.
        for label, site_map in (
            ("exact_en_en_gb_es", {"en": "/x", "en-gb": "/en-gb/x", "es": "/es/x"}),
            ("exact_en_uk_es", {"en": "/x", "en-gb": "/uk/x", "es": "/es/x"}),
            ("regional_en_us_en_gb_es", {"en-us": "/x", "en-gb": "/en-gb/x", "es": "/es/x"}),
        ):
            site_pages = []
            default_url = "https://atlas.invalid" + next(iter(site_map.values()))
            site_hrefs = {
                **{k: ["https://atlas.invalid" + v] for k, v in site_map.items()},
                "x-default": [default_url],
            }
            for code, path in site_map.items():
                page = self.page(f"<html lang='{code}'><h1>Atlas</h1></html>")
                u = "https://atlas.invalid" + path
                page.update(url=u, final_url=u, hreflang=dict(site_hrefs))
                page["schema"].update(inLanguage=[code], language_nodes=[[code]])
                site_pages.append(page)
            for ordered in (site_pages, list(reversed(site_pages))):
                with self.subTest(label=label, reversed=ordered[0] is site_pages[-1]):
                    res = lint.parity(ordered)
                    self.assertEqual(len(res), 1)
                    self.assertEqual(
                        {v for k, v in res[0].items() if k != "findings"},
                        {"https://atlas.invalid" + p for p in site_map.values()},
                    )
                    self.assertEqual(res[0]["findings"], [])

        # Markdown parity heading must include expanded languages beyond language_pair.
        md_text = lint.markdown(
            {
                "generated_utc": "2026-01-01T00:00:00Z",
                "summary": {"error": 0, "warning": 0, "info": 0},
                "notes": [],
                "pages": [],
                "pairs": [
                    {
                        "en": "https://atlas.invalid/en/guide",
                        "es": "https://atlas.invalid/es/guide",
                        "fr": "https://atlas.invalid/fr/guide",
                        "findings": [],
                    }
                ],
                "robots": {},
                "language_pair": ("en", "es"),
            }
        )
        self.assertIn("## EN/ES/FR parity", md_text)
        self.assertIn("https://atlas.invalid/fr/guide", md_text)

        # Multi-route sites must scope regional promotion per linked group in both page orders.
        multi_sites = (
            ("regional_two_routes", [{"en-us": "/", "es-mx": "/es"}, {"en-us": "/about", "es-mx": "/es/about"}]),
            ("exact_plus_regional_route", [{"en": "/x", "es": "/es/x"}, {"en-us": "/y", "es-mx": "/es/y"}]),
            (
                "en_us_en_gb_two_routes",
                [
                    {"en-us": "/x", "en-gb": "/en-gb/x", "es": "/es/x"},
                    {"en-us": "/y", "en-gb": "/en-gb/y", "es": "/es/y"},
                ],
            ),
            (
                "exact_two_routes",
                [
                    {"en": "/x", "en-gb": "/en-gb/x", "es": "/es/x"},
                    {"en": "/y", "en-gb": "/en-gb/y", "es": "/es/y"},
                ],
            ),
        )
        for label, route_maps in multi_sites:
            multi_pages = []
            for rm in route_maps:
                default_url = "https://atlas.invalid" + next(iter(rm.values()))
                rm_hrefs = {**{k: ["https://atlas.invalid" + v] for k, v in rm.items()}, "x-default": [default_url]}
                for code, path in rm.items():
                    page = self.page(f"<html lang='{code}'><h1>Atlas</h1></html>")
                    u = "https://atlas.invalid" + path
                    page.update(url=u, final_url=u, hreflang=dict(rm_hrefs))
                    page["schema"].update(inLanguage=[code], language_nodes=[[code]])
                    multi_pages.append(page)
            for ordered in (multi_pages, list(reversed(multi_pages))):
                with self.subTest(label=label, reversed=ordered[0] is multi_pages[-1]):
                    res = lint.parity(ordered)
                    self.assertEqual(len(res), len(route_maps))
                    for grp, rm in zip(
                        sorted(res, key=lambda r: min(v for k, v in r.items() if k != "findings")),
                        sorted(route_maps, key=lambda r: min("https://atlas.invalid" + v for v in r.values())),
                    ):
                        self.assertEqual(
                            {v for k, v in grp.items() if k != "findings"},
                            {"https://atlas.invalid" + v for v in rm.values()},
                        )
                        self.assertEqual(grp["findings"], [])

    def test_robots_wildcard_specific_and_tie(self):
        page = {"final_url": URL, "findings": []}
        response = Response(
            URL,
            "User-agent: *\nDisallow: /gui*\nUser-agent: GPTBot\nAllow: /guide$\nDisallow: /guide$",
            [{"url": URL, "status": 200}],
        )
        lint.policy(page, response)
        agents = page["policy"]["agents"]
        self.assertEqual(agents["GPTBot"]["decision"], "allow")
        self.assertEqual(agents["Googlebot"]["decision"], "disallow")
        self.assertIn("V12.tie", {f["code"] for f in page["findings"]})
        self.assertFalse(lint.glob_match("/guide$", "/guides"))

    def test_http_robots_cache_and_headers(self):
        def fetch(url, terms):
            robots = url.endswith("robots.txt")
            return Response(
                url,
                "User-agent: *\nAllow: /" if robots else "<h1>A</h1>",
                [
                    {
                        "url": url,
                        "status": 200,
                        "content_type": "text/html",
                        "x_robots_tag": ["noindex"],
                        "location": None,
                    }
                ],
            )

        with patch.object(lint, "fetch", side_effect=fetch) as request:
            report = lint.audit([URL, URL + "/two"])
        self.assertEqual(request.call_count, 3)
        self.assertIn("V02.noindex", lint.markdown(report))

    def hits(self, source):
        return {h["code"] for h in claims.check(source, "atlas", self.profile)}

    def test_claims_surfaces_and_negation(self):
        self.assertFalse(self.hits("Atlas never guarantees delivery."))
        self.assertIn(
            "forbidden",
            self.hits("Atlas never ships worldwide, but it guarantees delivery."),
        )
        self.assertIn(
            "forbidden", self.hits('<img alt="Atlas ships worldwide"><p>Guide</p>')
        )
        self.assertIn(
            "entity", self.hits('<meta property="og:site_name" content="Other">')
        )
        self.assertIn("entity", self.hits("Operated by Other Workshop"))
        self.assertFalse(self.hits("Operated by Example Workshop"))
        with self.assertRaises(ValueError):
            self.hits('<script type="application/ld+json">{')

    def test_structured_identity_and_launch(self):
        self.profile["operator"].update(filing_number="123", publisher_id=URL + "#org")
        self.profile["brands"]["atlas.invalid"].update(
            allowed_areas=["Local"],
            excluded_hosts=["trail.invalid"],
            launch_status="preview",
        )
        data = {
            "@graph": [
                {
                    "@type": "Organization",
                    "name": "Other",
                    "identifier": "999",
                    "@id": URL,
                    "sameAs": "https://trail.invalid/notes",
                },
                {"@type": "Product", "areaServed": "Remote", "availability": "InStock"},
            ]
        }
        self.assertTrue(
            {"entity", "filing", "publisher", "identity", "scope", "launch"}
            <= self.hits(json.dumps(data))
        )
        self.assertFalse(self.hits("Atlas is not available."))
        self.assertIn("launch", self.hits("Atlas is now available."))

    def test_graph_siblings_and_metadata(self):
        self.profile["brands"]["trail.invalid"] = {
            "id": "trail",
            "canonical_name": "Trail",
        }
        graph = {
            "@graph": [
                {"@id": URL, "@type": "WebSite", "name": "Atlas"},
                {
                    "@id": "https://trail.invalid/notes",
                    "@type": "Brand",
                    "name": "Trail",
                },
            ]
        }
        self.assertFalse(self.hits(json.dumps(graph)))
        graph["@graph"].pop(0)
        self.assertIn("entity", self.hits(json.dumps(graph)))

    def test_claims_malformed_inputs_and_edge_cases(self):
        # Unhashable @type and malformed IPv6 URLs must not crash claims.check
        for payload in (
            '{"@type": {"bad": 1}, "name": "Atlas"}',
            '{"@type": [{"bad": 1}], "name": "Atlas"}',
            '{"@graph": [{"@id": "https://atlas.invalid/", "@type": [{"bad": 1}]}]}',
            '<link rel="canonical" href="http://[::1"><p>Atlas guide</p>',
            '<script type="application/ld+json">{"@type":"WebPage","sameAs":"http://[::1"}</script><p>Atlas</p>',
            '<script type="application/ld+json">\ufeff{"@type":"WebPage","name":"Atlas"}</script><p>Atlas</p>',
        ):
            with self.subTest(payload=payload[:40]):
                self.assertIsInstance(claims.check(payload, "atlas", self.profile), list)

        # Nested hidden elements must not leak hidden text into visible body
        self.assertFalse(
            self.hits(
                "<svg><svg></svg>Atlas guarantees delivery</svg><p>Atlas guide</p>"
            )
        )

        # Non-word forbidden phrases and trailing-slash operator_links_under_review
        self.profile["brands"]["atlas.invalid"]["forbidden_mischaracterizations"].extend(
            ["$0 fee", "(guaranteed)", "100%"]
        )
        self.profile["brands"]["atlas.invalid"]["operator_links_under_review"] = [
            "https://partner.invalid/"
        ]
        found = claims.check(
            '<p>Atlas offers a $0 fee.</p><p>Atlas is 100% free.</p><p>Atlas is (guaranteed).</p><a href="https://partner.invalid/">p</a>',
            "atlas",
            self.profile,
        )
        codes = [h["code"] for h in found]
        self.assertEqual(codes.count("forbidden"), 3)
        self.assertIn("operator_link", codes)

        # Missing operator raises ValueError instead of KeyError
        no_op = {k: v for k, v in self.profile.items() if k != "operator"}
        with self.assertRaises(ValueError):
            claims.check("<p>Atlas</p>", "atlas", no_op)

    def test_lint_bom_robots_empty_type_and_error_skip(self):
        page = {"final_url": URL, "findings": []}
        lint.policy(
            page,
            Response(
                "https://atlas.invalid/robots.txt",
                "\ufeff# comment\nUser-agent: *\n",
                [{"url": "https://atlas.invalid/robots.txt", "status": 200}],
            ),
        )
        self.assertEqual(page["findings"], [])

        html_robots = {"final_url": URL, "findings": []}
        lint.policy(
            html_robots,
            Response(
                "https://atlas.invalid/robots.txt",
                "\ufeff<html>error</html>",
                [{"url": "https://atlas.invalid/robots.txt", "status": 200}],
            ),
        )
        self.assertEqual(html_robots["findings"][0]["code"], "V12.unavailable")

        rep = lint.audit(
            [URL],
            '<script type="application/ld+json">{"@type": ""}</script><h1>Atlas</h1>',
            self.profile,
        )
        self.assertEqual(rep["pages"][0]["schema"]["types"], [])

        # Empty main text must render em-dash rather than literal 'None structures'
        empty_md = lint.markdown(lint.audit([URL], "", self.profile))
        self.assertNotIn("None structures", empty_md)

        # When page fetch fails with error, /robots.txt must not be fetched
        with patch.object(
            lint, "fetch", return_value=Response(URL, error="ValueError: Reserved hostname")
        ) as req:
            err_report = lint.audit([URL])
        req.assert_called_once()
        self.assertEqual(err_report["robots"], {})
        self.assertNotIn("policy", err_report["pages"][0])

    def test_optional_end_tags_and_offline_robots_file(self):
        # K1: valid HTML with optional end tags omitted must not hit the 200-deep cap
        select_html = "<h1>S</h1><select>" + "".join(
            f"<option value='{i}'>{i}" for i in range(250)
        ) + "</select>"
        table_html = "<h1>T</h1><table>" + "".join(
            f"<tr><td>a{i}<td>b{i}" for i in range(110)
        ) + "</table>"
        dl_html = "<h1>D</h1><dl>" + "".join(
            f"<dt>k{i}<dd>v{i}" for i in range(105)
        ) + "</dl>"
        for html in (select_html, table_html, dl_html):
            with self.subTest(html=html[:25]):
                page = self.page(html)
                self.assertNotIn("input.parse", {f["code"] for f in page["findings"]})

        # K1: parse error message includes the underlying exception detail
        deep = self.page("<div>" * 201)
        parse_msg = [f["message"] for f in deep["findings"] if f["code"] == "input.parse"][0]
        self.assertIn("200", parse_msg)

        # K2: offline audit with supplied robots_txt evaluates policy
        rep = lint.audit(
            [URL],
            "<h1>Atlas</h1>",
            self.profile,
            robots_txt="User-agent: GPTBot\nDisallow: /guide\n",
        )
        self.assertEqual(rep["pages"][0]["policy"]["agents"]["GPTBot"]["decision"], "disallow")
        self.assertIn("supplied file", lint.markdown(rep))
