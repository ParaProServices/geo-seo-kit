"""Unit tests for cited_urls.py (offline-first + SSRF-safe live dead cited URL auditor)."""

from __future__ import annotations

import argparse
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import brand_audit, cited_urls, fanout, network


class ExtractDomainCitedUrlsTests(unittest.TestCase):
    def test_extracts_dedupes_normalizes_www_utm_and_text_fragments(self):
        sources = [
            # Brand-audit snapshot
            {
                "brand": "AtlasLegal",
                "answers": [
                    {
                        "engine": "chatgpt",
                        "prompt": "What is AtlasLegal?",
                        "cited_urls": [
                            "https://www.atlaslegal.invalid/pricing/?utm_source=chatgpt&utm_medium=ai#:~:text=flat%20fee",
                            "https://atlaslegal.invalid/pricing?plan=pro&utm_campaign=q4#details",
                            "https://thirdparty.invalid/review",
                        ],
                    },
                    {
                        "engine": "perplexity",
                        "prompt": "AtlasLegal pricing",
                        "cited_urls": [
                            "https://atlaslegal.invalid/pricing",
                            "https://docs.atlaslegal.invalid/api/v1/",
                        ],
                    },
                ],
            },
            # Fanout trace JSON
            {
                "traces": [
                    {
                        "engine": "gemini",
                        "cited_urls": [
                            "https://WWW.ATLASLEGAL.INVALID/pricing?utm_source=gemini",
                            "https://atlaslegal.invalid/old-guide#:~:text=statutory",
                        ],
                    }
                ]
            },
            # Raw URL list
            [
                "https://atlaslegal.invalid/old-guide",
                "https://unrelated.invalid/atlaslegal",
            ],
        ]

        extracted = cited_urls.extract_domain_cited_urls(sources, ["www.atlaslegal.invalid"])
        by_url = {row["url"]: row for row in extracted}

        self.assertNotIn("https://thirdparty.invalid/review", by_url)
        self.assertNotIn("https://unrelated.invalid/atlaslegal", by_url)

        # /pricing appeared 3 times across chatgpt, perplexity, gemini
        self.assertEqual(by_url["https://atlaslegal.invalid/pricing"]["citation_count"], 3)
        self.assertEqual(
            by_url["https://atlaslegal.invalid/pricing"]["engines"],
            ["chatgpt", "gemini", "perplexity"],
        )
        # Non-UTM query param ?plan=pro preserved separately from bare /pricing
        self.assertEqual(by_url["https://atlaslegal.invalid/pricing?plan=pro"]["citation_count"], 1)
        # Subdomain docs.atlaslegal.invalid matches target domain
        self.assertEqual(by_url["https://docs.atlaslegal.invalid/api/v1"]["citation_count"], 1)
        # /old-guide appeared twice (gemini + raw list)
        self.assertEqual(by_url["https://atlaslegal.invalid/old-guide"]["citation_count"], 2)
        self.assertEqual(by_url["https://atlaslegal.invalid/old-guide"]["engines"], ["gemini"])

        # Sorted by citation_count descending
        self.assertEqual(extracted[0]["url"], "https://atlaslegal.invalid/pricing")
        self.assertEqual(extracted[1]["url"], "https://atlaslegal.invalid/old-guide")

    def test_requires_nonempty_domains(self):
        with self.assertRaises(ValueError):
            cited_urls.extract_domain_cited_urls(["https://atlaslegal.invalid/"], [])


class AuditDeadCitedUrlsOfflineTests(unittest.TestCase):
    def test_offline_mode_zero_network_calls_and_all_finding_codes(self):
        cited = [
            {"url": "https://atlaslegal.invalid/deleted", "citation_count": 12, "engines": ["chatgpt", "perplexity"]},
            {"url": "https://atlaslegal.invalid/gone", "citation_count": 10, "engines": ["perplexity"]},
            {"url": "https://atlaslegal.invalid/crash", "citation_count": 9, "engines": ["gemini"]},
            {"url": "https://atlaslegal.invalid/blocked", "citation_count": 8, "engines": ["chatgpt"]},
            {"url": "https://atlaslegal.invalid/noindex-meta", "citation_count": 7, "engines": ["claude"]},
            {"url": "https://atlaslegal.invalid/noindex-header", "citation_count": 6, "engines": ["chatgpt"]},
            {"url": "https://atlaslegal.invalid/disallowed", "citation_count": 5, "engines": ["perplexity"]},
            {"url": "https://atlaslegal.invalid/wrong-canonical", "citation_count": 4, "engines": ["gemini"]},
            {"url": "https://atlaslegal.invalid/chain", "citation_count": 3, "engines": ["chatgpt"]},
            {"url": "https://atlaslegal.invalid/healthy", "citation_count": 2, "engines": ["chatgpt"]},
            {"url": "https://atlaslegal.invalid/uncrawled", "citation_count": 1, "engines": ["claude"]},
        ]
        crawl_pages = [
            {"url": "https://www.atlaslegal.invalid/deleted/", "status_code": 404},
            {"url": "https://atlaslegal.invalid/gone", "status_code": 410},
            {"url": "https://atlaslegal.invalid/crash", "status_code": 503},
            {"url": "https://atlaslegal.invalid/blocked", "status_code": 403},
            {"url": "https://atlaslegal.invalid/noindex-meta", "status_code": 200, "robots_meta": "noindex, follow"},
            {
                "url": "https://atlaslegal.invalid/noindex-header",
                "status_code": 200,
                "x_robots_tag": ["googlebot: noindex"],
            },
            {"url": "https://atlaslegal.invalid/disallowed", "status_code": 200, "robots_allowed": False},
            {
                "url": "https://atlaslegal.invalid/wrong-canonical",
                "status_code": 200,
                "canonical_url": "https://atlaslegal.invalid/other-page",
            },
            {
                "url": "https://atlaslegal.invalid/chain",
                "status_code": 200,
                "final_url": "https://atlaslegal.invalid/final",
                "redirect_chain": [
                    "https://atlaslegal.invalid/chain",
                    "https://atlaslegal.invalid/mid",
                    "https://atlaslegal.invalid/final",
                ],
                "canonical_url": "https://atlaslegal.invalid/final",
            },
            {
                "url": "https://atlaslegal.invalid/healthy",
                "status_code": 200,
                "robots_meta": "index, follow",
                "x_robots_tag": ["index"],
                "canonical_url": "https://www.atlaslegal.invalid/healthy/",
                "robots_allowed": True,
                "redirect_chain": ["https://atlaslegal.invalid/healthy"],
            },
        ]

        with patch.object(network, "fetch") as mock_fetch:
            report = cited_urls.audit_dead_cited_urls(cited, crawl_pages=crawl_pages, fetch_live=False)
            mock_fetch.assert_not_called()

        self.assertFalse(report["ok"])
        self.assertEqual(report["mode"], "offline")
        self.assertEqual(report["total_cited_urls"], 11)
        self.assertEqual(report["healthy_count"], 1)
        self.assertEqual(report["dead_count"], 3)
        self.assertEqual(report["blocked_count"], 1)
        self.assertEqual(report["issue_count"], 9)
        self.assertEqual(report["unchecked_count"], 1)

        by_url = {row["url"]: row for row in report["cited_urls"]}
        self.assertEqual([f["code"] for f in by_url["https://atlaslegal.invalid/deleted"]["findings"]], ["cited_url_dead"])
        self.assertEqual(by_url["https://atlaslegal.invalid/deleted"]["findings"][0]["severity"], "high")
        self.assertEqual([f["code"] for f in by_url["https://atlaslegal.invalid/gone"]["findings"]], ["cited_url_dead"])
        self.assertEqual([f["code"] for f in by_url["https://atlaslegal.invalid/crash"]["findings"]], ["cited_url_dead"])
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/blocked"]["findings"]],
            ["cited_url_blocked_or_auth"],
        )
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/noindex-meta"]["findings"]],
            ["cited_url_noindex"],
        )
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/noindex-header"]["findings"]],
            ["cited_url_noindex"],
        )
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/disallowed"]["findings"]],
            ["cited_url_robots_disallowed"],
        )
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/wrong-canonical"]["findings"]],
            ["cited_url_canonical_mismatch"],
        )
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/chain"]["findings"]],
            ["cited_url_redirect_chain"],
        )
        self.assertEqual(by_url["https://atlaslegal.invalid/healthy"]["health"], "healthy")
        self.assertEqual(by_url["https://atlaslegal.invalid/healthy"]["findings"], [])
        self.assertEqual(by_url["https://atlaslegal.invalid/uncrawled"]["health"], "unchecked")

        # Prioritized descending by citation_count
        counts = [row["citation_count"] for row in report["cited_urls"]]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertEqual(report["findings"][0]["url"], "https://atlaslegal.invalid/deleted")

        md_text = cited_urls.render_cited_urls_markdown(report)
        self.assertIn("# Dead & Broken Cited URLs Audit", md_text)
        self.assertIn("`cited_url_dead`", md_text)
        self.assertIn("`cited_url_redirect_chain`", md_text)

    def test_crawl_pages_dict_format_and_healthy_report(self):
        crawl_dict = {
            "https://atlaslegal.invalid/pricing": {
                "status_code": 200,
                "robots_meta": "index, follow",
                "canonical_url": "https://atlaslegal.invalid/pricing",
                "robots_allowed": True,
            }
        }
        report = cited_urls.audit_dead_cited_urls(
            ["https://www.atlaslegal.invalid/pricing/?utm_source=x"],
            crawl_pages=crawl_dict,
        )
        self.assertTrue(report["ok"])
        self.assertEqual(report["healthy_count"], 1)
        self.assertEqual(report["issue_count"], 0)


class AuditDeadCitedUrlsLiveAndSecurityTests(unittest.TestCase):
    def test_live_fetch_uses_network_fetch_and_inspects_html_headers_and_hops(self):
        live_resp = network.Response(
            url="https://atlaslegal.invalid/final",
            body=(
                "<html><head>"
                '<meta name="robots" content="noindex">'
                '<link rel="canonical" href="https://atlaslegal.invalid/other">'
                "</head><body>Hi</body></html>"
            ),
            hops=[
                {"url": "https://atlaslegal.invalid/old", "status": 301, "x_robots_tag": []},
                {"url": "https://atlaslegal.invalid/mid", "status": 302, "x_robots_tag": []},
                {"url": "https://atlaslegal.invalid/final", "status": 200, "x_robots_tag": ["all"]},
            ],
        )
        with patch.object(network, "fetch", return_value=live_resp) as mock_fetch:
            report = cited_urls.audit_dead_cited_urls(
                [{"url": "https://atlaslegal.invalid/old", "citation_count": 5, "engines": ["chatgpt"]}],
                fetch_live=True,
                timeout_s=5.0,
            )
            mock_fetch.assert_called_once_with("https://atlaslegal.invalid/old", timeout=5.0)

        self.assertFalse(report["ok"])
        codes = {f["code"] for f in report["findings"]}
        self.assertEqual(
            codes,
            {"cited_url_noindex", "cited_url_canonical_mismatch", "cited_url_redirect_chain"},
        )

    def test_live_fetch_ssrf_blocks_allow_private_and_loopback(self):
        with self.assertRaises(ValueError):
            cited_urls.audit_dead_cited_urls(
                ["https://atlaslegal.invalid/"],
                fetch_live=True,
                allow_private=True,
            )

        with patch.object(socket, "getaddrinfo") as dns_mock:
            report = cited_urls.audit_dead_cited_urls(
                ["http://127.0.0.1/admin"],
                fetch_live=True,
            )
            dns_mock.assert_not_called()
        self.assertEqual(report["dead_count"], 1)
        self.assertEqual(report["findings"][0]["code"], "cited_url_dead")

    def test_cli_configure_and_run_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources_path = root / "sources.json"
            sources_path.write_text(
                json.dumps(
                    {
                        "answers": [
                            {
                                "engine": "perplexity",
                                "cited_urls": ["https://atlaslegal.invalid/missing"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            crawl_path = root / "crawl.json"
            crawl_path.write_text(
                json.dumps([{"url": "https://atlaslegal.invalid/missing", "status_code": 404}]),
                encoding="utf-8",
            )
            out_json = root / "out.json"
            out_md = root / "out.md"

            parser = argparse.ArgumentParser()
            cited_urls.configure(parser)
            args = parser.parse_args(
                [
                    "--sources",
                    str(sources_path),
                    "--domain",
                    "atlaslegal.invalid",
                    "--crawl-pages",
                    str(crawl_path),
                    "--fail-on-issue",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                ]
            )
            rc = cited_urls.run(args)
            self.assertEqual(rc, 1)
            payload = json.loads(out_json.read_text("utf-8"))
            self.assertEqual(payload["dead_count"], 1)
            self.assertIn("Dead & Broken Cited URLs Audit", out_md.read_text("utf-8"))

    def test_invalid_port_malformed_ipv6_451_other_4xx_and_relative_canonical(self):
        # Medium #7: invalid port and malformed IPv6 URLs must NOT crash with uncaught ValueError
        self.assertEqual(cited_urls.normalize_cited_url("https://example.com:99999/a"), "")
        self.assertEqual(cited_urls.normalize_cited_url("https://example.com:abc/a"), "")
        self.assertEqual(cited_urls.normalize_cited_url("http://[::1/bad"), "")

        extracted = cited_urls.extract_domain_cited_urls(
            [
                "https://example.com:99999/a",
                "https://example.com:abc/a",
                "http://[::1/bad",
                "https://atlaslegal.invalid/ok",
            ],
            ["atlaslegal.invalid"],
        )
        self.assertEqual([e["url"] for e in extracted], ["https://atlaslegal.invalid/ok"])

        # Medium #8: 451 -> blocked, other 4xx (e.g. 400/422) -> dead, relative canonical resolves cleanly
        report = cited_urls.audit_dead_cited_urls(
            [
                "https://atlaslegal.invalid/legal-block",
                "https://atlaslegal.invalid/bad-req",
                "https://atlaslegal.invalid/rel-canon",
            ],
            crawl_pages=[
                {"url": "https://atlaslegal.invalid/legal-block", "status_code": 451},
                {"url": "https://atlaslegal.invalid/bad-req", "status_code": 400},
                {"url": "https://atlaslegal.invalid/rel-canon", "status_code": 200, "canonical_url": "/rel-canon"},
            ],
        )
        by_url = {r["url"]: r for r in report["cited_urls"]}
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/legal-block"]["findings"]],
            ["cited_url_blocked_or_auth"],
        )
        self.assertEqual(
            [f["code"] for f in by_url["https://atlaslegal.invalid/bad-req"]["findings"]],
            ["cited_url_dead"],
        )
        self.assertEqual(by_url["https://atlaslegal.invalid/rel-canon"]["health"], "healthy")
        self.assertEqual(by_url["https://atlaslegal.invalid/rel-canon"]["findings"], [])

    def test_b3_m13_r3_m2_m5_m7_fanout_precedence_status_strings_empty_and_order_determinism(self):
        # B3 + R3-M7: Scored brand-audit report preserves citations and NEVER double-counts drift_findings + correction_targets.
        scored = brand_audit.score_brand_audit(
            brand="WritVerify.com",
            answers=[
                {
                    "engine": "perplexity-sonar",
                    "prompt": "WritVerify.com pricing",
                    "answer": "WritVerify.com charges $999.",
                    "cited_urls": ["https://writverify.com/guide", "https://thirdparty.invalid/review"],
                }
            ],
            brand_hosts=["writverify.com"],
            expected_prices=["$0"],
        )
        first_party = cited_urls.extract_domain_cited_urls(scored, ["writverify.com"])
        self.assertEqual(len(first_party), 1)
        self.assertEqual(first_party[0]["citation_count"], 1)

        third_party = cited_urls.extract_domain_cited_urls(scored, ["thirdparty.invalid"])
        self.assertEqual(len(third_party), 1)
        self.assertEqual(third_party[0]["citation_count"], 1)

        # Legacy report without scored_runs having BOTH drift_findings and correction_targets must still count 1, not 2.
        legacy_scored = {
            "brand": "WritVerify.com",
            "drift_findings": scored["drift_findings"],
            "correction_targets": scored["correction_targets"],
        }
        legacy_tp = cited_urls.extract_domain_cited_urls(legacy_scored, ["thirdparty.invalid"])
        self.assertEqual(len(legacy_tp), 1)
        self.assertEqual(legacy_tp[0]["citation_count"], 1)

        # R3-M2: Full analyze_fanout() report traverses funnel.cited_urls.
        fanout_rep = fanout.analyze_fanout(
            [
                {
                    "engine": "chatgpt",
                    "prompt": "WritVerify pricing",
                    "search_queries": ["writverify pricing"],
                    "pulled_urls": ["https://writverify.com/pricing"],
                    "cited_urls": ["https://writverify.com/pricing"],
                    "answer_text": "WritVerify pricing info.",
                }
            ],
            brand="WritVerify.com",
            domain="writverify.com",
        )
        fanout_extracted = cited_urls.extract_domain_cited_urls(fanout_rep, ["writverify.com"])
        self.assertEqual([e["url"] for e in fanout_extracted], ["https://writverify.com/pricing"])
        fanout_audit = cited_urls.audit_dead_cited_urls(
            fanout_extracted,
            crawl_pages=[{"url": "https://writverify.com/pricing", "status_code": 404}],
        )
        self.assertFalse(fanout_audit["ok"])
        self.assertEqual(fanout_audit["dead_count"], 1)

        # M13 + R3-M5: Numeric string status codes ("404") -> dead; empty record ({}) -> unchecked (NOT healthy).
        rep_str_empty = cited_urls.audit_dead_cited_urls(
            ["https://writverify.com/str404", "https://writverify.com/empty"],
            crawl_pages={
                "https://writverify.com/str404": {"status_code": "404"},
                "https://writverify.com/empty": {},
            },
        )
        by_u = {r["url"]: r for r in rep_str_empty["cited_urls"]}
        self.assertEqual(by_u["https://writverify.com/str404"]["status_code"], 404)
        self.assertEqual(by_u["https://writverify.com/str404"]["health"], "dead")
        self.assertEqual(by_u["https://writverify.com/empty"]["health"], "unchecked")
        self.assertEqual(rep_str_empty["healthy_count"], 0)
        self.assertEqual(rep_str_empty["unchecked_count"], 1)
        self.assertEqual(rep_str_empty["dead_count"], 1)

        # M13: Exact URL variants retained and normalized collisions resolved deterministically regardless of input order.
        rec_www_404 = {"url": "https://www.writverify.com/guide/", "status_code": 404}
        rec_bare_200 = {"url": "https://writverify.com/guide", "status_code": 200}
        r_fwd = cited_urls.audit_dead_cited_urls(
            ["https://writverify.com/guide"],
            crawl_pages=[rec_www_404, rec_bare_200],
        )
        r_rev = cited_urls.audit_dead_cited_urls(
            ["https://writverify.com/guide"],
            crawl_pages=[rec_bare_200, rec_www_404],
        )
        self.assertEqual(r_fwd["cited_urls"][0]["health"], "healthy")
        self.assertEqual(r_rev["cited_urls"][0]["health"], "healthy")

        r_utm_fwd = cited_urls.audit_dead_cited_urls(
            ["https://writverify.com/guide?utm_source=test"],
            crawl_pages=[rec_www_404, rec_bare_200],
        )
        r_utm_rev = cited_urls.audit_dead_cited_urls(
            ["https://writverify.com/guide?utm_source=test"],
            crawl_pages=[rec_bare_200, rec_www_404],
        )
        self.assertEqual(r_utm_fwd["cited_urls"][0]["health"], r_utm_rev["cited_urls"][0]["health"])
        self.assertEqual(r_utm_fwd["cited_urls"][0]["health"], "dead")


if __name__ == "__main__":
    unittest.main()
