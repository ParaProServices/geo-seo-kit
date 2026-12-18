"""Regression tests for GPT-6.3-Astra Review 8 findings on geo-seo-mcp (M7, M9, M11, M13, M14, M16-M20, M27, N1, N2)."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from parapro_aeo_mcp import audits, gsc_delta, history, parity_schema, semantic_audit, tools  # noqa: E402
from parapro_aeo_mcp.__main__ import Session  # noqa: E402


def _ready_session() -> Session:
    session = Session()
    session.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1.0"},
            },
        }
    )
    session.handle({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
    return session


class Review8McpRegressionsTests(unittest.TestCase):
    def test_m7_history_rejects_conflicting_and_mixed_brands(self) -> None:
        # Top-level brand conflicts with snapshot brand -> ValueError
        mixed_snaps = [
            {"date": "2026-01-01", "brand": "A", "gsc": {"clicks": 1}},
            {"date": "2026-01-02", "brand": "B", "gsc": {"clicks": 2}},
        ]
        with self.assertRaises(ValueError):
            history.summarize_visibility_history(mixed_snaps, brand="A")

        # Omitted top-level brand with multiple distinct snapshot brands -> ValueError
        with self.assertRaises(ValueError):
            history.summarize_visibility_history(mixed_snaps)

        # Case-insensitive matching brand is accepted without fabricating cross-brand trend
        same_brand_snaps = [
            {"date": "2026-01-01", "brand": "Acme", "gsc": {"clicks": 10}},
            {"date": "2026-01-02", "brand": "acme", "gsc": {"clicks": 20}},
        ]
        res_top = history.summarize_visibility_history(same_brand_snaps, brand="ACME")
        self.assertTrue(res_top["ok"])
        self.assertEqual(res_top["brand"], "ACME")

        res_inferred = history.summarize_visibility_history(same_brand_snaps)
        self.assertTrue(res_inferred["ok"])
        self.assertEqual(res_inferred["brand"], "Acme")

        # Single branded snapshot + unbranded snapshot accepted as same brand
        res_partial = history.summarize_visibility_history(
            [
                {"date": "2026-01-01", "brand": "Acme", "gsc": {"clicks": 10}},
                {"date": "2026-01-02", "gsc": {"clicks": 20}},
            ]
        )
        self.assertEqual(res_partial["brand"], "Acme")

        # JSON-RPC surfaces ValueError as tool error (isError=True), never -32603
        session = _ready_session()
        resp = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "aeo_summarize_visibility_history",
                    "arguments": {"brand": "A", "snapshots": mixed_snaps},
                },
            }
        )
        self.assertNotIn("error", resp, resp)
        self.assertTrue(resp["result"]["isError"], resp)

    def test_m9_resolve_bot_targets_official_vendor_filename_aliases(self) -> None:
        self.assertEqual(audits._resolve_bot_targets("searchbot"), ["OAI-SearchBot"])
        self.assertEqual(audits._resolve_bot_targets("adsbot"), ["OAI-AdsBot"])
        self.assertEqual(audits._resolve_bot_targets("amazonbot-ip-addresses"), ["Amazonbot"])
        self.assertEqual(audits._resolve_bot_targets("bots"), [])

        lines = [
            json.dumps({"user_agent": "OAI-SearchBot/1.0", "ip": "20.15.240.10", "status": 200, "path": "/a"}),
            json.dumps({"user_agent": "OAI-AdsBot/1.0", "ip": "20.15.241.10", "status": 200, "path": "/b"}),
            json.dumps({"user_agent": "Amazonbot/0.1", "ip": "54.239.2.10", "status": 200, "path": "/c"}),
        ]
        res = audits.analyze_bot_logs(
            lines,
            ip_ranges={
                "searchbot": ["20.15.240.0/24"],
                "adsbot": ["20.15.241.0/24"],
                "amazonbot-ip-addresses": ["54.239.2.0/24"],
            },
        )
        ipv = res["ip_verification"]
        self.assertEqual(ipv["verified_hits"], 3)
        self.assertEqual(ipv["unknown_bot_hits"], 0)
        self.assertEqual(ipv["per_bot"]["OAI-SearchBot"]["verified_hits"], 1)
        self.assertEqual(ipv["per_bot"]["OAI-AdsBot"]["verified_hits"], 1)
        self.assertEqual(ipv["per_bot"]["Amazonbot"]["verified_hits"], 1)

    def test_m11_and_n1_timestamp_sig_agent_aliases_and_fanout_pair_schema(self) -> None:
        for ts_alias in ("timestamp_ms", "timestampMs", "time_ms", "ts_ms", "@timestamp"):
            for sig_alias in ("signature_agent", "Signature-Agent", "http_signature_agent", "request_signature_agent"):
                with self.subTest(ts_alias=ts_alias, sig_alias=sig_alias):
                    ts_vals = (
                        ["2026-12-18T10:00:00.000Z", "2026-12-18T10:00:00.500Z"]
                        if ts_alias == "@timestamp"
                        else [1800000000000, 1800000000500]
                    )
                    lines = [
                        json.dumps(
                            {
                                "user_agent": "ChatGPT-User",
                                "ip": "192.0.2.1",
                                "status": 200,
                                "path": f"/{i}",
                                sig_alias: "https://example.org",
                                ts_alias: ts_vals[i],
                            }
                        )
                        for i in range(2)
                    ]
                    res = audits.analyze_bot_logs(lines)
                    self.assertEqual(res["signature_agents"], {"https://example.org": 2})
                    fs = res["fanout_sessions"]
                    self.assertEqual(fs["window_ms"], 500)
                    self.assertEqual(fs["bundle_window_ms"], 500)
                    self.assertEqual(fs["multi_page_sessions"], 1)
                    self.assertEqual(
                        fs["top_co_fetched_pairs"],
                        [{"paths": ["/0", "/1"], "path_a": "/0", "path_b": "/1", "count": 1, "co_fetches": 1}],
                    )

        # Proxy container aliases match top-level aliases
        proxy_lines = [
            json.dumps(
                {
                    "user_agent": "ChatGPT-User",
                    "ip": "192.0.2.2",
                    "status": 200,
                    "path": f"/p{i}",
                    "proxy": {
                        "request_signature_agent": "https://proxy.example.org",
                        "time_ms": 1800000000000 + 250 * i,
                    },
                }
            )
            for i in range(2)
        ]
        proxy_res = audits.analyze_bot_logs(proxy_lines)
        self.assertEqual(proxy_res["signature_agents"], {"https://proxy.example.org": 2})
        self.assertEqual(proxy_res["fanout_sessions"]["multi_page_sessions"], 1)

        # Default limit of 15 returned pairs preserved
        many_lines = [
            json.dumps(
                {
                    "user_agent": "ChatGPT-User",
                    "ip": "192.0.2.3",
                    "status": 200,
                    "path": f"/page-{i:02d}",
                    "timestamp_ms": 1800000000000 + 10 * i,
                }
            )
            for i in range(7)  # C(7, 2) = 21 pairs -> capped at 15
        ]
        many_res = audits.analyze_bot_logs(many_lines)
        self.assertEqual(len(many_res["fanout_sessions"]["top_co_fetched_pairs"]), 15)

    def test_m13_and_m14_gsc_delta_unclassified_breakdown_and_search_type(self) -> None:
        row = {
            "url": "https://example.org/a",
            "clicks_before": 1,
            "clicks_after": 2,
            "impressions_before": 10,
            "impressions_after": 20,
            "brandedClassification": "BRANDED",
        }
        rows = [
            row,
            dict(row, url="https://example.org/b", brandedClassification=None),
            {
                "url": "https://example.org/c",
                "clicks_before": 5,
                "clicks_after": 3,
                "impressions_before": 50,
                "impressions_after": 40,
            },
        ]
        args = {"rows": rows, "scope": "generativeAi", "search_type": "webMultimodal"}
        tools.validate(args, tools.TOOLS["aeo_classify_gsc_delta"][1])
        res = tools.call("aeo_classify_gsc_delta", args)

        # M14: search_type returned in both report and summary
        self.assertEqual(res["search_type"], "webMultimodal")
        self.assertEqual(res["summary"]["search_type"], "webMultimodal")

        # camelCase searchType also accepted
        camel_res = tools.call(
            "aeo_classify_gsc_delta",
            {"rows": rows, "scope": "generativeAi", "searchType": "web"},
        )
        self.assertEqual(camel_res["search_type"], "web")

        # Conflicting search_type vs searchType rejected
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta(rows=rows, scope="generativeAi", search_type="web", searchType="image")

        # Unsupported search_type rejected
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta(rows=rows, scope="generativeAi", search_type="invalidType")

        # M13: UNCLASSIFIED rows counted in page_counts, click_deltas, and per-group metrics
        bb = res["summary"]["branded_breakdown"]
        self.assertEqual(bb["page_counts"], {"BRANDED": 1, "NON_BRANDED": 0, "UNCLASSIFIED": 2})
        self.assertEqual(bb["click_deltas"], {"BRANDED": 1, "NON_BRANDED": 0, "UNCLASSIFIED": -1})
        self.assertEqual(
            bb["BRANDED"],
            {
                "pages": 1,
                "clicks_before": 1,
                "clicks_after": 2,
                "clicks_delta": 1,
                "impressions_before": 10,
                "impressions_after": 20,
            },
        )
        self.assertEqual(
            bb["UNCLASSIFIED"],
            {
                "pages": 2,
                "clicks_before": 6,
                "clicks_after": 5,
                "clicks_delta": -1,
                "impressions_before": 60,
                "impressions_after": 60,
            },
        )

    def test_m16_m17_m18_m19_m20_semantic_audit_parity(self) -> None:
        pages = [
            {"url": "https://example.org/a", "text": "blue sparrow"},
            {"url": "https://example.org/b", "text": "blue sparrow"},
        ]
        u, z = [p["url"] for p in pages]

        # M16: dual-model disagreement preserved with models_disagree=True, no auto-MERGE_CANDIDATE, mean link-gap=0
        vectors = {
            "one": {u: [1, 0], z: [1, 0]},
            "two": {u: [1, 0], z: [0, 1]},
        }
        r16 = semantic_audit.audit_semantic_clusters(pages, vectors=vectors)
        self.assertTrue(r16["ok"])
        self.assertEqual(len(r16["cannibalization_pairs"]), 1)
        pair = r16["cannibalization_pairs"][0]
        self.assertFalse(pair["both_models_agree"])
        self.assertTrue(pair["models_disagree"])
        self.assertEqual(r16["summary"]["consensus_cannibalization_pair_count"], 0)
        self.assertEqual(r16["summary"]["broken_cluster_link_gap_count"], 0)
        self.assertEqual(r16["summary"]["disposition_counts"]["MERGE_CANDIDATE"], 0)
        self.assertEqual(r16["summary"]["disposition_counts"]["KEEP"], 2)

        # M17: identical pages trigger consensus cannibalization -> ok=False
        r17 = semantic_audit.audit_semantic_clusters(pages)
        self.assertFalse(r17["ok"])
        self.assertEqual(r17["summary"]["consensus_cannibalization_pair_count"], 1)
        self.assertFalse(r17["cannibalization_pairs"][0]["models_disagree"])

        # M18: both relative ("chapter") and protocol-relative ("//example.org/guide/chapter") resolve cleanly
        unlinked_pages = [
            {"url": "https://example.org/guide/", "text": "blue sparrow"},
            {"url": "https://example.org/guide/chapter", "text": "blue sparrow"},
        ]
        self.assertEqual(
            semantic_audit.audit_semantic_clusters(unlinked_pages)["summary"]["broken_cluster_link_gap_count"],
            1,
        )
        for href in ("chapter", "//example.org/guide/chapter"):
            with self.subTest(href=href):
                linked_pages = [
                    {"url": "https://example.org/guide/", "text": "blue sparrow", "links": [href]},
                    {"url": "https://example.org/guide/chapter", "text": "blue sparrow"},
                ]
                r18 = semantic_audit.audit_semantic_clusters(linked_pages)
                self.assertEqual(r18["summary"]["broken_cluster_link_gap_count"], 0)

        # M19: target_query fallback yields fanout_coverage_pct=0.0 and EXPAND_FANOUT
        r19 = semantic_audit.audit_semantic_clusters([dict(pages[0], target_query="orange")])
        self.assertEqual(r19["summary"]["fanout_coverage_pct"], 0.0)
        self.assertEqual(r19["summary"]["disposition_counts"]["EXPAND_FANOUT"], 1)

        # M20: unrounded 0.84999 stays strictly below default 0.85 threshold
        x = 0.84999
        vec_m20 = {"v": {u: [1, 0], z: [x, math.sqrt(1.0 - x * x)]}}
        r20 = semantic_audit.audit_semantic_clusters(pages, vectors=vec_m20)
        self.assertEqual(len(r20["cannibalization_pairs"]), 0)

    def test_m27_and_n2_offer_price_specification_and_event_field_order(self) -> None:
        # M27: nested UnitPriceSpecification satisfies Offer price & priceCurrency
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
        res = parity_schema.audit_schema(jsonld=[product])
        high_msgs = [i["message"] for i in res["findings"] if i["severity"] == "high"]
        self.assertEqual(high_msgs, [])
        self.assertTrue(res["ok"])

        # M27: list of priceSpecification objects satisfies Offer requirements
        product_list = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Boot",
            "offers": {
                "@type": "Offer",
                "priceSpecification": [
                    {"@type": "PriceSpecification", "price": 25},
                    {"@type": "CompoundPriceSpecification", "priceCurrency": "USD"},
                ],
            },
        }
        res_list = parity_schema.audit_schema(jsonld=[product_list])
        self.assertEqual([i for i in res_list["findings"] if i["severity"] == "high"], [])

        # M27: invalid @type inside priceSpecification does NOT satisfy Offer requirements
        bad_spec = {
            "@context": "https://schema.org",
            "@type": "Offer",
            "priceSpecification": {"@type": "Person", "price": 10, "priceCurrency": "USD"},
        }
        res_bad = parity_schema.audit_schema(jsonld=[bad_spec])
        offer_node = next(n for n in res_bad["nodes"] if "Offer" in n["types"])
        self.assertEqual(offer_node["missing_required"], ["price", "priceCurrency"])

        # M27: partial priceSpecification still flags missing priceCurrency only
        partial_spec = {
            "@context": "https://schema.org",
            "@type": "Offer",
            "priceSpecification": {"@type": "UnitPriceSpecification", "price": 10},
        }
        res_partial = parity_schema.audit_schema(jsonld=[partial_spec])
        partial_offer = next(n for n in res_partial["nodes"] if "Offer" in n["types"])
        self.assertEqual(partial_offer["missing_required"], ["priceCurrency"])

        # N2: Event recommended fields order places "offers" before "organizer"
        event_recs = parity_schema.TYPE_FIELD_RULES["Event"][1]
        self.assertEqual(
            event_recs,
            ("endDate", "description", "image", "offers", "organizer", "eventStatus", "eventAttendanceMode"),
        )
        self.assertLess(event_recs.index("offers"), event_recs.index("organizer"))


if __name__ == "__main__":
    unittest.main()
