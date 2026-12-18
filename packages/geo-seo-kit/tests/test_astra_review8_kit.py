"""Regression tests for GPT-6.3-Astra Review 8 findings folded into packages/geo-seo-kit.

Covers: B1, B2, B3, M1, M2, M3, M4, M5, M6, M8, M9, M10, M11, M12, M15, M16, M17, M18, M19, M20, M21, M27, N1.
"""

from __future__ import annotations

import email.message
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from parapro_aeo import (
    bot_logs,
    freshness,
    gsc_delta,
    gsc_scoreboard,
    history,
    lint,
    schema_audit,
    semantic_audit,
)

ROOT = Path(__file__).resolve().parents[1]


class _FakeHTTPResponse:
    def __init__(self, body: bytes, *, status: int = 200, content_type: str = "application/json") -> None:
        self._buf = io.BytesIO(body)
        self.status = status
        msg = email.message.Message()
        msg["Content-Type"] = content_type
        self.headers = msg

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *_args) -> None:
        return None


class Review8FreshnessTests(unittest.TestCase):
    def test_b1_and_m1_official_docs_preset_entries_and_byte_identical_registries(self) -> None:
        top_reg = ROOT / "examples" / "official_standards_sources.json"
        pkg_reg = ROOT / "src" / "parapro_aeo" / "examples" / "official_standards_sources.json"
        self.assertEqual(top_reg.read_bytes(), pkg_reg.read_bytes())

        sources = freshness.load_preset_sources("official-docs")
        self.assertEqual(len(sources), 16)
        by_id = {s["id"]: s for s in sources}

        # B1: replaced opaque non-resolvable schema URI with official RFC README.md
        self.assertNotIn("agent-skills-discovery-v020-schema", by_id)
        rfc = by_id["agent-skills-discovery-rfc"]
        self.assertEqual(
            rfc["url"],
            "https://raw.githubusercontent.com/cloudflare/agent-skills-discovery-rfc/main/README.md",
        )
        self.assertEqual(rfc["scope"], "text")
        self.assertEqual(rfc["marker"], "0.2.0")
        self.assertEqual(rfc["category"], "standards")

        # M1: replaced empty Bing SPA shell with server-rendered announcement + ai-grounding marker
        bing = by_id["bing-ai-preferences"]
        self.assertEqual(
            bing["url"],
            "https://blogs.bing.com/search/2026/10/your-content-your-choice-clearer-preferences-for-training-and-grounding/",
        )
        self.assertEqual(bing["scope"], "text")
        self.assertEqual(bing["marker"], "ai-grounding")

    def test_b2_json_accepts_application_octet_stream_with_strict_json_validation(self) -> None:
        self.assertIn("application/octet-stream", freshness.ACCEPTED_MIMES["json"])
        source = {
            "id": "openai-chatgpt-user-ips",
            "title": "OpenAI ChatGPT-User IP Ranges",
            "url": "https://openai.com/chatgpt-user.json",
            "scope": "json",
        }
        valid_body = json.dumps({"prefixes": [{"ipv4Prefix": "23.98.142.176/28"}]}).encode("utf-8")
        with patch.object(
            freshness,
            "get",
            return_value=_FakeHTTPResponse(valid_body, content_type="application/octet-stream"),
        ):
            row = freshness.fetch(source, store_snapshot=True)
        self.assertNotIn("error", row)
        self.assertEqual(row["http_status"], 200)
        self.assertEqual(row["snapshot_prefixes"], ["23.98.142.176/28"])

        # Non-JSON bytes served as application/octet-stream must still fail strict JSON decoding
        with patch.object(
            freshness,
            "get",
            return_value=_FakeHTTPResponse(b"\x89PNG\r\nnot-json", content_type="application/octet-stream"),
        ):
            bad_row = freshness.fetch(source)
        self.assertIn("error", bad_row)

    def test_m2_truncated_snapshot_persists_flag_and_changelog_distinguishes_cause(self) -> None:
        source = {"id": "long-doc", "title": "Long Doc", "url": "https://example.org/doc", "scope": "text"}
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "long-doc.txt").write_text("a" * 240 + "b", encoding="utf-8")
            before = freshness.fetch(source, d, store_snapshot=True)
            self.assertTrue(before["snapshot_truncated"])

            (d / "long-doc.txt").write_text("a" * 240 + "c", encoding="utf-8")
            after = freshness.fetch(source, d, store_snapshot=True)
            self.assertTrue(after["snapshot_truncated"])
            self.assertNotEqual(before["sha256"], after["sha256"])

            diff = freshness._compute_source_diff(before, after)
            self.assertTrue(diff.get("change_outside_retained_snapshot"))
            self.assertTrue(diff.get("snapshot_truncated"))

            # Full capture + render_changelog must NOT falsely claim "No prior text snapshot was stored"
            base_report = freshness.capture([source], None, d, store_snapshots=True)
            (d / "long-doc.txt").write_text("a" * 240 + "d", encoding="utf-8")
            cmp_report = freshness.capture([source], base_report, d, store_snapshots=True)
            md_text = freshness.render_changelog(cmp_report)
            self.assertIn("outside retained snapshot window", md_text)
            self.assertNotIn("No prior text snapshot was stored", md_text)

            # Untruncated short doc sets snapshot_truncated=False
            (d / "long-doc.txt").write_text("short line", encoding="utf-8")
            short_row = freshness.fetch(source, d, store_snapshot=True)
            self.assertFalse(short_row["snapshot_truncated"])

    def test_m3_json_prefixes_reject_mime_types_urls_and_non_cidrs(self) -> None:
        self.assertEqual(
            freshness._extract_json_prefixes(["image/png", "https://example.org", "not/a/cidr", "192.0.2.1"]),
            [],
        )
        mixed = {
            "properties": {
                "contentType": ["image/png", "application/json"],
                "examples": ["https://example.org/mcp"],
            },
            "prefixes": [
                {"ipv4Prefix": "20.15.240.0/24"},
                {"ipv6Prefix": "2001:db8::/32"},
                {"prefix": "https://example.org/bad"},
            ],
        }
        self.assertEqual(freshness._extract_json_prefixes(mixed), ["20.15.240.0/24", "2001:db8::/32"])

    def test_m4_empty_prefix_collection_preserved_for_last_prefix_removal(self) -> None:
        _, _, empty_prefixes = freshness._extract_canonical_and_snapshot({"scope": "json"}, b'{"prefixes":[]}')
        self.assertEqual(empty_prefixes, [])

        _, _, non_prefix_doc = freshness._extract_canonical_and_snapshot({"scope": "json"}, b'{"version":"1.0"}')
        self.assertIsNone(non_prefix_doc)

        before = {"id": "feed", "sha256": "0" * 64, "snapshot_prefixes": ["20.15.240.0/24"], "snapshot_lines": []}
        after = {"id": "feed", "sha256": "1" * 64, "snapshot_prefixes": [], "snapshot_lines": []}
        diff = freshness._compute_source_diff(before, after)
        self.assertEqual(diff["prefixes_removed"], ["20.15.240.0/24"])
        self.assertEqual(diff["prefixes_removed_total"], 1)


class Review8HistoryTests(unittest.TestCase):
    def test_b3_rejects_blocked_hits_exceeding_total_hits_and_validates_before_return(self) -> None:
        with self.assertRaises(ValueError):
            history.record_snapshot(
                {"version": 1, "entries": []},
                snapshot_date="2026-12-01",
                brand="A",
                bot_logs_data={"ai_search_bot_hits": 1, "blocked_hits": 2},
            )

    def test_m5_scoreboard_extraction_reads_nested_ai_search_metrics(self) -> None:
        w = {
            "start_date": "2026-12-07",
            "end_date": "2026-12-13",
            "queries": [
                {"query": "test", "clicks": 10, "impressions": 100, "brandedClassification": "NON_BRANDED"}
            ],
            "ai_totals": {"clicks": 2, "impressions": 25},
            "site_totals": {"clicks": 10, "impressions": 100},
        }
        report = gsc_scoreboard.compute_seo_scoreboard([w])
        extracted = history._extract_scoreboard_metrics(report)
        self.assertEqual(extracted["gsc_web_clicks"], 10)
        self.assertEqual(extracted["gsc_web_impressions"], 100)
        self.assertEqual(extracted["gsc_ai_clicks"], 2)
        self.assertEqual(extracted["gsc_ai_impressions"], 25)
        self.assertEqual(extracted["gsc_ai_share_pct"], 25.0)

    def test_m6_generative_ai_top_level_and_rows_extracted_and_empty_snapshot_rejected(self) -> None:
        top = history._extract_gsc_metrics({"scope": "generativeAi", "clicks": 3, "impressions": 20})
        self.assertEqual(top, {"gsc_ai_clicks": 3, "gsc_ai_impressions": 20})

        rows_m = history._extract_gsc_metrics(
            {"scope": "generativeAi", "rows": [{"clicks": 1, "impressions": 5}, {"clicks": 2, "impressions": 15}]}
        )
        self.assertEqual(rows_m, {"gsc_ai_clicks": 3, "gsc_ai_impressions": 20})

        with self.assertRaises(ValueError):
            history.record_snapshot(
                {"version": 1, "entries": []},
                snapshot_date="2026-12-01",
                brand="A",
                gsc_data={"scope": "generativeAi", "unrelated": 123},
            )

    def test_m8_bing_cited_pages_deduplicates_normalized_urls_with_row_fallback(self) -> None:
        deduped = history._extract_bing_metrics(
            [
                {"url": "https://example.org/a", "citations": 1},
                {"url": "https://EXAMPLE.ORG/a/", "citations": 2},
                {"url": "https://example.org/b", "citations": 0},
            ]
        )
        self.assertEqual(deduped, {"bing_ai_citations": 3, "bing_ai_cited_pages": 1})

        no_urls = history._extract_bing_metrics([{"citations": 1}, {"citations": 2}])
        self.assertEqual(no_urls, {"bing_ai_citations": 3, "bing_ai_cited_pages": 2})


class Review8BotLogsTests(unittest.TestCase):
    def test_m9_official_vendor_filenames_ignored_files_and_empty_dir_error(self) -> None:
        self.assertEqual(bot_logs._resolve_bot_targets("searchbot"), ["OAI-SearchBot"])
        self.assertEqual(bot_logs._resolve_bot_targets("adsbot"), ["OAI-AdsBot"])
        self.assertEqual(bot_logs._resolve_bot_targets("amazonbot-ip-addresses"), ["Amazonbot"])
        self.assertEqual(bot_logs._resolve_bot_targets("bots"), [])
        self.assertIn("ClaudeBot", bot_logs._resolve_bot_targets("anthropic-crawling-bots"))

        with tempfile.TemporaryDirectory() as tmp:
            ip_dir = Path(tmp)
            # Ambiguous bots.json alone must raise ValueError (zero ranges loaded)
            (ip_dir / "bots.json").write_text(json.dumps({"prefixes": [{"ipv4Prefix": "192.0.2.0/24"}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                bot_logs.load_ip_ranges_dir(ip_dir)

            # Adding recognized official vendor files succeeds AND reports ignored bots.json
            (ip_dir / "searchbot.json").write_text(
                json.dumps({"prefixes": [{"ipv4Prefix": "20.15.240.0/24"}]}), encoding="utf-8"
            )
            (ip_dir / "adsbot.json").write_text(
                json.dumps({"prefixes": [{"ipv4Prefix": "20.15.241.0/24"}]}), encoding="utf-8"
            )
            (ip_dir / "amazonbot-ip-addresses.json").write_text(
                json.dumps({"prefixes": [{"ipv4Prefix": "20.15.242.0/24"}]}), encoding="utf-8"
            )
            ignored: list[str] = []
            loaded = bot_logs.load_ip_ranges_dir(ip_dir, ignored_files=ignored)
            self.assertIn("OAI-SearchBot", loaded)
            self.assertIn("OAI-AdsBot", loaded)
            self.assertIn("Amazonbot", loaded)
            self.assertEqual(ignored, ["bots.json"])

            rep = bot_logs.analyze_bot_logs(
                [json.dumps({"user_agent": "OAI-SearchBot", "ip": "20.15.240.5", "status": 200, "path": "/a"})],
                ip_ranges_dir=ip_dir,
            )
            self.assertEqual(rep["ip_verification"]["verified_hits"], 1)
            self.assertEqual(rep["ip_verification"]["ignored_files"], ["bots.json"])
            self.assertTrue(any(w["code"] == "ignored_ip_range_files" for w in rep["warnings"]))

    def test_m10_ipv4_mapped_ipv6_matches_both_ipv4_and_ipv6_cidrs(self) -> None:
        lines = [
            json.dumps({"user_agent": "ChatGPT-User", "ip": "::ffff:192.0.2.1", "status": 200, "path": "/a"})
        ]
        r_v6 = bot_logs.analyze_bot_logs(lines, ip_ranges={"ChatGPT-User": ["::ffff:192.0.2.0/120"]})
        self.assertEqual(r_v6["ip_verification"]["verified_hits"], 1)

        r_v4 = bot_logs.analyze_bot_logs(lines, ip_ranges={"ChatGPT-User": ["192.0.2.0/24"]})
        self.assertEqual(r_v4["ip_verification"]["verified_hits"], 1)

    def test_m11_and_n1_aliases_and_fanout_session_schema_alignment(self) -> None:
        for ts_alias in ("timestamp_ms", "timestampMs", "time_ms", "ts_ms", "@timestamp"):
            for sig_alias in ("signature_agent", "Signature-Agent", "http_signature_agent", "request_signature_agent"):
                lines = [
                    json.dumps(
                        {
                            "user_agent": "ChatGPT-User",
                            "ip": "192.0.2.1",
                            "status": 200,
                            "path": f"/{i}",
                            sig_alias: "https://example.org",
                            ts_alias: (
                                f"2026-12-18T10:00:00.{500 * i:03d}Z"
                                if ts_alias == "@timestamp"
                                else 1800000000000 + 500 * i
                            ),
                        }
                    )
                    for i in range(2)
                ]
                r = bot_logs.analyze_bot_logs(lines)
                self.assertEqual(r["signature_agents"], {"https://example.org": 2}, (ts_alias, sig_alias))
                fs = r["fanout_sessions"]
                self.assertEqual(fs["multi_page_sessions"], 1, (ts_alias, sig_alias))
                self.assertEqual(fs["window_ms"], 500)
                self.assertEqual(fs["bundle_window_ms"], 500)
                pair = fs["top_co_fetched_pairs"][0]
                self.assertEqual(pair["paths"], ["/0", "/1"])
                self.assertEqual(pair["path_a"], "/0")
                self.assertEqual(pair["path_b"], "/1")
                self.assertEqual(pair["count"], 1)
                self.assertEqual(pair["co_fetches"], 1)

        # Default limit is 15 pairs (7 unique paths -> 21 pairs -> capped at 15)
        lines_many = [
            json.dumps(
                {
                    "user_agent": "ChatGPT-User",
                    "ip": "192.0.2.1",
                    "status": 200,
                    "path": f"/p{i}",
                    "timestamp_ms": 1800000000000 + 10 * i,
                }
            )
            for i in range(7)
        ]
        r_many = bot_logs.analyze_bot_logs(lines_many)
        self.assertEqual(len(r_many["fanout_sessions"]["top_co_fetched_pairs"]), 15)


class Review8GscTests(unittest.TestCase):
    def test_m12_non_branded_propagates_to_scoreboard_and_delta_markdown(self) -> None:
        w = {
            "start_date": "2026-12-07",
            "end_date": "2026-12-13",
            "queries": [
                {"query": "test", "clicks": 10, "impressions": 100, "brandedClassification": "NON_BRANDED"}
            ],
            "ai_totals": {"clicks": 2, "impressions": 25},
            "site_totals": {"clicks": 10, "impressions": 100},
            "ai_pages": [{"url": "https://example.org/guide", "clicks": 2, "impressions": 25}],
        }
        rep = gsc_scoreboard.compute_seo_scoreboard([w], branded_classification="NON_BRANDED")
        self.assertFalse(rep["curve"]["weeks"][0]["ai_search"]["includes_brand_searches"])
        self.assertFalse(rep["ai_search_trend"]["includes_brand_searches"])
        self.assertFalse(rep["tracks_ai"]["includes_brand_searches"])
        md_sb = gsc_scoreboard._render_md(rep)
        self.assertIn("includes_brand_searches=False", md_sb)
        self.assertNotIn("includes branded searches", md_sb.lower())

        delta_rep = gsc_delta.classify_gsc_delta(
            [
                {
                    "url": "https://example.org/a",
                    "clicks_before": 10,
                    "clicks_after": 12,
                    "impressions_before": 100,
                    "impressions_after": 120,
                }
            ],
            scope="generativeAi",
            branded_classification="NON_BRANDED",
        )
        self.assertFalse(delta_rep["includes_brand_searches"])
        self.assertNotIn("includes branded searches", delta_rep["ai_scope_note"].lower())
        md_delta = gsc_delta._render_md(delta_rep)
        self.assertNotIn("includes branded searches", md_delta.lower())

    def test_m15_jan_2027_core_start_date_is_none(self) -> None:
        self.assertIsNone(gsc_delta.BUILTIN_SEARCH_UPDATES[-1]["start_date"])


class Review8SemanticAuditTests(unittest.TestCase):
    def test_m16_and_m17_dual_model_disagreement_and_ok_contract(self) -> None:
        pages = [
            {"url": "https://example.org/a", "text": "blue sparrow"},
            {"url": "https://example.org/b", "text": "blue sparrow"},
        ]
        u, z = [p["url"] for p in pages]
        vectors = {
            "one": {u: [1, 0], z: [1, 0]},
            "two": {u: [1, 0], z: [0, 1]},
        }
        rep = semantic_audit.run_semantic_audit(pages, vectors=vectors)
        self.assertEqual(rep["summary"]["cannibalization_pair_count"], 1)
        self.assertEqual(rep["summary"]["broken_cluster_link_gap_count"], 0)
        self.assertEqual(rep["summary"]["dispositions"]["MERGE_CANDIDATE"], 0)
        self.assertEqual(rep["summary"]["dispositions"]["KEEP"], 2)
        # Disagreement-only pair without consensus cannibalization or outliers -> ok=True
        self.assertTrue(rep["ok"])

        # Consensus identical-page cannibalization -> ok=False
        rep_dup = semantic_audit.run_semantic_audit(pages)
        self.assertFalse(rep_dup["ok"])

    def test_m18_relative_and_protocol_relative_links_avoid_false_gaps(self) -> None:
        for href in ("chapter", "//example.org/guide/chapter"):
            pages = [
                {"url": "https://example.org/guide/", "text": "blue sparrow", "links": [href]},
                {"url": "https://example.org/guide/chapter", "text": "blue sparrow"},
            ]
            rep = semantic_audit.run_semantic_audit(pages)
            self.assertEqual(rep["summary"]["broken_cluster_link_gap_count"], 0, href)

    def test_m19_target_query_fallback_when_no_fanout_queries(self) -> None:
        pages = [{"url": "https://example.org/a", "text": "blue sparrow", "target_query": "orange"}]
        rep = semantic_audit.run_semantic_audit(pages)
        self.assertEqual(rep["summary"]["overall_fanout_coverage_pct"], 0.0)
        self.assertEqual(rep["summary"]["dispositions"]["EXPAND_FANOUT"], 1)

    def test_m20_no_premature_rounding_before_threshold_comparison(self) -> None:
        pages = [
            {"url": "https://example.org/a", "text": "blue sparrow"},
            {"url": "https://example.org/b", "text": "blue sparrow"},
        ]
        u, z = [p["url"] for p in pages]
        x = 0.84999
        vec = {"v": {u: [1.0, 0.0], z: [x, (1.0 - x * x) ** 0.5]}}
        rep = semantic_audit.run_semantic_audit(pages, vectors=vec)
        self.assertEqual(len(rep["cannibalization_pairs"]), 0)


class Review8LintAndSchemaTests(unittest.TestCase):
    def test_m21_googlebot_noarchive_does_not_trigger_bing_v02_noarchive(self) -> None:
        page_meta = {"findings": []}
        lint.preflight(
            page_meta,
            lint.Document('<meta name="googlebot" content="noarchive">'),
            "https://example.org/",
            [],
        )
        self.assertNotIn("V02.noarchive", [i["code"] for i in page_meta["findings"]])

        page_hdr = {"findings": []}
        lint.preflight(
            page_hdr,
            lint.Document("<html><head></head><body></body></html>"),
            "https://example.org/",
            ["Googlebot: noarchive"],
        )
        self.assertNotIn("V02.noarchive", [i["code"] for i in page_hdr["findings"]])

        # Bingbot & generic robots still fire V02.noarchive
        for html, hdrs in (
            ('<meta name="robots" content="noarchive">', []),
            ('<meta name="bingbot" content="noarchive">', []),
            ("<html></html>", ["Bingbot: noarchive"]),
            ("<html></html>", ["noarchive"]),
        ):
            p = {"findings": []}
            lint.preflight(p, lint.Document(html), "https://example.org/", hdrs)
            self.assertIn("V02.noarchive", [i["code"] for i in p["findings"]])

    def test_m27_offer_accepts_nested_price_specification(self) -> None:
        product = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Shoe",
            "offers": {
                "@type": "Offer",
                "priceSpecification": {
                    "@type": "UnitPriceSpecification",
                    "price": 10,
                    "priceCurrency": "USD",
                },
            },
        }
        rep = schema_audit.audit_schema(jsonld_blocks=[product])
        high_msgs = [i["message"] for i in rep["findings"] if i["severity"] == "high"]
        self.assertEqual(high_msgs, [])

        # List of priceSpecifications also satisfies Offer pricing
        product_list = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Shoe",
            "offers": {
                "@type": "Offer",
                "priceSpecification": [
                    {"@type": "UnitPriceSpecification", "price": 10, "priceCurrency": "USD"}
                ],
            },
        }
        rep_list = schema_audit.audit_schema(jsonld_blocks=[product_list])
        self.assertEqual([i["message"] for i in rep_list["findings"] if i["severity"] == "high"], [])

        # Invalid priceSpecification type does NOT satisfy Offer pricing
        product_bad = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Shoe",
            "offers": {
                "@type": "Offer",
                "priceSpecification": {
                    "@type": "Person",
                    "name": "Wrong Type",
                    "price": 10,
                    "priceCurrency": "USD",
                },
            },
        }
        rep_bad = schema_audit.audit_schema(jsonld_blocks=[product_bad])
        offer_missing = [
            i["message"]
            for i in rep_bad["findings"]
            if i["code"] == "schema_missing_required_field" and "`Offer`" in i["message"]
        ]
        self.assertEqual(len(offer_missing), 2)


if __name__ == "__main__":
    unittest.main()
