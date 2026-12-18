"""Unit tests for v0.5.0 upgrades across bot_logs, gsc_delta, gsc_scoreboard, schema_audit, and lint."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from parapro_aeo import bot_logs, gsc_delta, gsc_scoreboard, lint, schema_audit

ROOT = Path(__file__).resolve().parents[1]


class BotLogsV050Tests(unittest.TestCase):
    def test_2026_official_bots_identified_and_applebot_ordering(self):
        cases = [
            ("Mozilla/5.0 (compatible; OAI-AdsBot/1.0)", ("OAI-AdsBot", "openai_ads")),
            ("Claude-Agent/1.0 (+https://anthropic.com)", ("Claude-Agent", "anthropic_agent")),
            ("Amzn-SearchBot/1.0", ("Amzn-SearchBot", "amazon_search")),
            ("Amzn-User/1.0", ("Amzn-User", "amazon_live_fetch")),
            ("Mozilla/5.0 AppleWebKit/537.36 (compatible; GoogleOther)", ("GoogleOther", "google_other")),
            ("Google-CloudVertexBot/1.0", ("Google-CloudVertexBot", "google_vertex_ai")),
            ("Applebot-Extended/0.1", ("Applebot-Extended", "apple_ai")),
            ("Mozilla/5.0 (compatible; Applebot/0.3)", ("Applebot", "apple_search")),
            ("msnbot/2.0b", ("MSNBot", "bing_legacy_search")),
            ("GrokBot/1.0 (+https://x.ai)", ("GrokBot", "xai_search")),
        ]
        for ua, expected in cases:
            with self.subTest(ua=ua):
                self.assertEqual(bot_logs.identify_bot(ua), expected)

    def test_ip_ranges_dir_cidr_verification_web_bot_auth_and_fanout_bundling(self):
        with tempfile.TemporaryDirectory() as tmp:
            ip_dir = Path(tmp) / "ip_ranges"
            ip_dir.mkdir()
            # Official Google prefixes format
            (ip_dir / "googlebot.json").write_text(
                json.dumps({"prefixes": [{"ipv4Prefix": "66.249.64.0/19"}, {"ipv6Prefix": "2001:4860:4801::/48"}]}),
                encoding="utf-8",
            )
            # ip_ranges list format for OpenAI vendor
            (ip_dir / "openai.json").write_text(
                json.dumps({"ip_ranges": ["23.98.142.176/28"]}),
                encoding="utf-8",
            )
            # Plain CIDR list format for Perplexity-User
            (ip_dir / "perplexity-user.json").write_text(
                json.dumps(["198.51.100.0/24"]),
                encoding="utf-8",
            )

            log_lines = [
                # Verified Googlebot IP
                json.dumps({
                    "ip": "66.249.66.1",
                    "path": "/guide",
                    "status": 200,
                    "user_agent": "Googlebot/2.1",
                    "timestamp": "2026-12-16T12:00:00.000Z",
                }),
                # Spoofed Googlebot IP (outside 66.249.64.0/19)
                json.dumps({
                    "ip": "203.0.113.55",
                    "path": "/pricing",
                    "status": 200,
                    "user_agent": "Googlebot/2.1",
                    "timestamp": "2026-12-16T12:00:01.000Z",
                }),
                # Verified ChatGPT-User + RFC 9421 Signature-Agent + 3 co-fetched pages within 500ms
                json.dumps({
                    "ip": "23.98.142.180",
                    "path": "/clemency",
                    "status": 200,
                    "user_agent": "ChatGPT-User/1.0",
                    "Signature-Agent": '"https://chatgpt.com"',
                    "timestamp": "2026-12-16T12:01:00.000Z",
                }),
                json.dumps({
                    "ip": "23.98.142.180",
                    "path": "/faq",
                    "status": 200,
                    "user_agent": "ChatGPT-User/1.0",
                    "headers": {"Signature-Agent": '"https://chatgpt.com"'},
                    "timestamp": "2026-12-16T12:01:00.200Z",
                }),
                json.dumps({
                    "ip": "23.98.142.180",
                    "path": "/pricing",
                    "status": 200,
                    "user_agent": "ChatGPT-User/1.0",
                    "timestamp": "2026-12-16T12:01:00.450Z",
                }),
                # Separate session (> 500ms later)
                json.dumps({
                    "ip": "23.98.142.180",
                    "path": "/about",
                    "status": 200,
                    "user_agent": "ChatGPT-User/1.0",
                    "timestamp": "2026-12-16T12:01:05.000Z",
                }),
                # Unknown bot (no range file loaded for Claude-Agent)
                json.dumps({
                    "ip": "192.0.2.10",
                    "path": "/docs",
                    "status": 200,
                    "user_agent": "Claude-Agent/1.0",
                    "timestamp": "2026-12-16T12:02:00.000Z",
                }),
                # Unverified hit (missing IP for Perplexity-User)
                json.dumps({
                    "path": "/docs",
                    "status": 200,
                    "user_agent": "Perplexity-User/1.0",
                    "timestamp": "2026-12-16T12:02:01.000Z",
                }),
            ]

            rep = bot_logs.analyze_bot_logs(log_lines, ip_ranges_dir=ip_dir, bundle_sessions_ms=500)
            iv = rep["ip_verification"]
            self.assertEqual(iv["verified_hits"], 5)
            self.assertEqual(iv["spoofed_ip_hits"], 1)
            self.assertEqual(iv["unknown_bot_hits"], 1)
            self.assertEqual(iv["unverified_hits"], 1)
            self.assertIn("Googlebot", iv["per_bot"])
            self.assertTrue(any(w["code"] == "spoofed_bot_ip_detected" for w in rep["warnings"]))

            # RFC 9421 Web Bot Auth
            self.assertEqual(rep["web_bot_auth_hits"], 2)
            self.assertEqual(rep["signature_agents"], {"https://chatgpt.com": 2})

            # Fan-out session bundling
            fs = rep["fanout_sessions"]
            self.assertEqual(fs["bundle_window_ms"], 500)
            self.assertEqual(fs["session_count"], 3)  # 2 ChatGPT-User sessions + 1 Claude-Agent session
            self.assertEqual(fs["multi_page_sessions"], 1)
            self.assertGreater(fs["avg_pages_per_session"], 1.0)
            pairs = {(p["path_a"], p["path_b"]) for p in fs["top_co_fetched_pairs"]}
            self.assertIn(("/clemency", "/faq"), pairs)
            self.assertIn(("/clemency", "/pricing"), pairs)

            # CLI smoke test
            log_file = Path(tmp) / "access.jsonl"
            log_file.write_text("\n".join(log_lines), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "parapro_aeo",
                    "bot-logs",
                    str(log_file),
                    "--ip-ranges-dir",
                    str(ip_dir),
                    "--bundle-sessions-ms",
                    "500",
                ],
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cli_data = json.loads(proc.stdout)
            self.assertEqual(cli_data["ip_verification"]["spoofed_ip_hits"], 1)
            self.assertEqual(cli_data["web_bot_auth_hits"], 2)


class GscDeltaAndScoreboardV050Tests(unittest.TestCase):
    def test_updated_google_core_update_timeline(self):
        by_id = {u["id"]: u for u in gsc_delta.BUILTIN_SEARCH_UPDATES}
        self.assertEqual(by_id["dec-2026-core"]["start_date"], "2026-12-02")
        self.assertEqual(by_id["dec-2026-core"]["end_date"], "2026-12-18")
        self.assertEqual(by_id["dec-2026-core"]["status"], "completed")
        self.assertIsNone(by_id["jan-2027-core"]["start_date"])
        self.assertEqual(by_id["jan-2027-core"]["announced_date"], "2026-12-16")
        self.assertEqual(by_id["jan-2027-core"]["status"], "preannounced")

    def test_gsc_delta_branded_classification_and_web_multimodal(self):
        rows = [
            {
                "url": "https://example.invalid/brand-home",
                "clicks_before": 500,
                "clicks_after": 480,
                "impressions_before": 5000,
                "impressions_after": 5100,
                "position_before": 1.2,
                "position_after": 1.3,
                "brandedClassification": "BRANDED",
            },
            {
                "url": "https://example.invalid/guide",
                "clicks_before": 200,
                "clicks_after": 120,
                "impressions_before": 4000,
                "impressions_after": 4200,
                "position_before": 3.0,
                "position_after": 3.1,
                "branded_classification": "NON_BRANDED",
            },
        ]
        rep = gsc_delta.classify_gsc_delta(rows, search_type="webMultimodal")
        self.assertEqual(rep["search_type"], "webMultimodal")
        self.assertEqual(rep["summary"]["search_type"], "webMultimodal")
        self.assertIn("branded_breakdown", rep["summary"])
        self.assertEqual(rep["summary"]["branded_breakdown"]["BRANDED"]["pages"], 1)
        self.assertEqual(rep["summary"]["branded_breakdown"]["NON_BRANDED"]["pages"], 1)
        self.assertEqual(rep["pages"][0]["branded_classification"], "BRANDED")

    def test_gsc_scoreboard_native_branded_classification_and_web_multimodal(self):
        weeks = [
            {
                "week": "2026-12-07..2026-12-13",
                "start_date": "2026-12-07",
                "end_date": "2026-12-13",
                "searchType": "webMultimodal",
                "queries": [
                    {"query": "example brand", "clicks": 100, "impressions": 500, "position": 1.0, "brandedClassification": "BRANDED"},
                    {"query": "legal citation tool", "clicks": 40, "impressions": 800, "position": 4.5, "branded_classification": "NON_BRANDED"},
                ],
            }
        ]
        # Native branded_classification allows brand_regex=None cleanly
        rep = gsc_scoreboard.compute_seo_scoreboard(weeks, search_type="webMultimodal")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["search_type"], "webMultimodal")
        w0 = rep["curve"]["weeks"][0]
        self.assertEqual(w0["brand_clicks"], 100)
        self.assertEqual(w0["non_brand_clicks"], 40)
        self.assertEqual(w0["search_type"], "webMultimodal")
        self.assertIn("dec-2026-core", w0["overlapping_search_updates"])


class SchemaAuditAndLintV050Tests(unittest.TestCase):
    def test_schema_audit_product_offer_localbusiness_event_and_faqpage_note(self):
        graph = {
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "Product"},  # missing required name
                {"@type": "Offer", "price": 0},  # price 0 valid; missing priceCurrency
                {"@type": "LocalBusiness", "name": "Law Clinic"},  # missing address
                {"@type": "Event", "name": "Workshop", "startDate": "2026-12-20"},  # missing location
                {
                    "@type": "FAQPage",
                    "name": "FAQ",
                    "url": "https://example.invalid/faq",
                    "mainEntity": [
                        {
                            "@type": "Question",
                            "name": "Q1?",
                            "acceptedAnswer": {"@type": "Answer", "text": "A1."},
                        }
                    ],
                },
            ],
        }
        rep = schema_audit.audit_schema(jsonld_blocks=[graph], url="https://example.invalid/faq")
        req_missing = [f["message"] for f in rep["findings"] if f["code"] == "schema_missing_required_field"]
        self.assertTrue(any("`Product`" in m and "`name`" in m for m in req_missing))
        self.assertTrue(any("`Offer`" in m and "`priceCurrency`" in m for m in req_missing))
        self.assertFalse(any("`Offer`" in m and "`price`" in m for m in req_missing))
        self.assertTrue(any("`LocalBusiness`" in m and "`address`" in m for m in req_missing))
        self.assertTrue(any("`Event`" in m and "`location`" in m for m in req_missing))

        # FAQPage info note
        faq_notes = [f for f in rep["findings"] if f["code"] == "schema_faqpage_google_rich_result_removed"]
        self.assertEqual(len(faq_notes), 1)
        self.assertEqual(faq_notes[0]["severity"], "info")
        self.assertIn("2026-05-07", faq_notes[0]["message"])

        # Clean FAQPage-only page stays ok=True with the info note
        clean_faq = {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "name": "FAQ",
            "url": "https://example.invalid/faq",
            "mainEntity": [
                {"@type": "Question", "name": "Q1?", "acceptedAnswer": {"@type": "Answer", "text": "A1."}}
            ],
        }
        clean_rep = schema_audit.audit_schema(jsonld_blocks=[clean_faq], url="https://example.invalid/faq")
        self.assertTrue(clean_rep["ok"])
        self.assertEqual(clean_rep["summary"]["info"], 1)

    def test_lint_emits_v02_noarchive_for_meta_and_header(self):
        html_meta = (
            '<html><head><title>Valid Page Title Example</title>'
            '<meta name="robots" content="index, follow, noarchive, max-image-preview:large">'
            '<link rel="canonical" href="https://example.invalid/"></head>'
            '<body><h1>Heading</h1><p>Content here.</p></body></html>'
        )
        doc = lint.Document(html_meta)
        page = {"findings": []}
        lint.preflight(page, doc, "https://example.invalid/", [])
        codes = {f["code"] for f in page["findings"]}
        self.assertIn("V02.noarchive", codes)
        msg = next(f["message"] for f in page["findings"] if f["code"] == "V02.noarchive")
        self.assertIn("2027-03-01", msg)
        self.assertIn("ai-grounding", msg)

        # Bingbot X-Robots-Tag nocache also triggers V02.noarchive
        html_clean = (
            '<html><head><title>Valid Page Title Example</title>'
            '<meta name="robots" content="index, follow, max-image-preview:large">'
            '<link rel="canonical" href="https://example.invalid/"></head>'
            '<body><h1>Heading</h1><p>Content here.</p></body></html>'
        )
        page2 = {"findings": []}
        lint.preflight(page2, lint.Document(html_clean), "https://example.invalid/", ["bingbot: nocache"])
        self.assertIn("V02.noarchive", {f["code"] for f in page2["findings"]})


if __name__ == "__main__":
    unittest.main()
