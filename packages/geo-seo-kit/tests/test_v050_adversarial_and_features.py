"""Regression tests for v0.5.0 adversarial review fixes (B4, B5, B6, M4, M5, M6) and new features (freshness preset/changelog + history)."""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from parapro_aeo import bot_logs, freshness, gsc_delta, gsc_scoreboard, history, lint

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "parapro_aeo", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
    )


class BotLogsAdversarialTests(unittest.TestCase):
    def test_b4_ipv4_mapped_ipv6_verified_against_ipv4_cidr(self):
        ranges = {"GPTBot": ["20.15.240.0/24"]}
        lines = [
            json.dumps({"ip": "::ffff:20.15.240.1", "status": 200, "path": "/docs", "user_agent": "GPTBot/1.0"}),
            json.dumps({"ip": "20.15.240.1", "status": 200, "path": "/docs", "user_agent": "GPTBot/1.0"}),
            json.dumps({"ip": "::ffff:203.0.113.9", "status": 200, "path": "/docs", "user_agent": "GPTBot/1.0"}),
        ]
        rep = bot_logs.analyze_bot_logs(lines, ip_ranges=ranges)
        iv = rep["ip_verification"]
        self.assertEqual(iv["verified_hits"], 2)
        self.assertEqual(iv["spoofed_ip_hits"], 1)

    def test_b6_and_n5_overflow_infinity_and_bool_status_guarded(self):
        huge_ts = "9" * 400
        lines = [
            '{"ip": "20.15.240.1", "status": Infinity, "path": "/a", "user_agent": "GPTBot/1.0"}',
            f'{{"ip": "20.15.240.1", "status": 200, "path": "/b", "user_agent": "ChatGPT-User/1.0", "timestamp": {huge_ts}}}',
            json.dumps({"ip": "20.15.240.1", "status": True, "path": "/c", "user_agent": "GPTBot/1.0"}),
            json.dumps({"ip": "20.15.240.1", "status": 10**400, "path": "/d", "user_agent": "GPTBot/1.0"}),
        ]
        # Must never raise OverflowError
        rep = bot_logs.analyze_bot_logs(lines)
        self.assertGreaterEqual(rep["parsed_lines"], 3)
        # status=True must not be coerced to 1 (no 2xx/3xx/4xx/5xx or status=1)
        parsed_bool = bot_logs._parse_line(lines[2])
        self.assertEqual(parsed_bool["status"], 0)
        parsed_huge = bot_logs._parse_line(lines[3])
        self.assertEqual(parsed_huge["status"], 0)
        # bundle_sessions_ms=10**400 rejected cleanly as ValueError
        with self.assertRaises(ValueError):
            bot_logs.analyze_bot_logs(lines, bundle_sessions_ms=10**400)

    def test_m4_ip_ranges_dir_symlink_rejection_prefix_cap_and_malformed_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ip_dir = root / "ranges"
            ip_dir.mkdir()
            (ip_dir / "openai.json").write_text(json.dumps(["20.15.240.0/24"]), encoding="utf-8")

            # Reject symlink inside ip_ranges_dir (mocked is_linked for cross-platform reliability on Windows)
            with patch.object(bot_logs, "is_linked", side_effect=lambda p: p.name == "openai.json"):
                with self.assertRaises(ValueError):
                    bot_logs.load_ip_ranges_dir(ip_dir)

            # Reject path escaping root dir via resolve()
            outside = root / "outside_secret.json"
            outside.write_text(json.dumps(["20.15.240.0/24"]), encoding="utf-8")
            with patch.object(Path, "resolve", side_effect=[ip_dir, outside]):
                with self.assertRaises(ValueError):
                    bot_logs.load_ip_ranges_dir(ip_dir)

            # Enforce total prefix cap (<= MAX_IP_RANGE_PREFIXES)
            with patch.object(bot_logs, "MAX_IP_RANGE_PREFIXES", 2):
                (ip_dir / "openai.json").write_text(
                    json.dumps(["20.15.240.0/24", "20.15.241.0/24", "20.15.242.0/24"]),
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    bot_logs.load_ip_ranges_dir(ip_dir)

        # Malformed ip_ranges value types raise ValueError instead of being silently ignored
        for bad_ranges in (
            {"GPTBot": "20.15.240.0/24"},
            {"GPTBot": [12345]},
            {"GPTBot": [True]},
        ):
            with self.subTest(bad_ranges=bad_ranges):
                with self.assertRaises(ValueError):
                    bot_logs.analyze_bot_logs(
                        [json.dumps({"ip": "20.15.240.1", "status": 200, "path": "/", "user_agent": "GPTBot/1.0"})],
                        ip_ranges=bad_ranges,
                    )

    def test_m5_signature_agent_crlf_non_string_and_rfc9421_dict(self):
        self.assertIsNone(bot_logs._clean_signature_agent(True))
        self.assertIsNone(bot_logs._clean_signature_agent(["https://chatgpt.com"]))
        self.assertIsNone(bot_logs._clean_signature_agent({"a": "b"}))
        self.assertIsNone(bot_logs._clean_signature_agent("https://evil.invalid\r\nX-Injected: 1"))
        self.assertIsNone(bot_logs._clean_signature_agent('sig1="https://evil.invalid\nfoo"'))
        self.assertEqual(
            bot_logs._clean_signature_agent('sig1="https://chatgpt.com"'),
            "https://chatgpt.com",
        )
        self.assertEqual(
            bot_logs._clean_signature_agent('sig1="https://crawler.example/.well-known/http-message-signatures-directory";keyid="k1"'),
            "https://crawler.example/.well-known/http-message-signatures-directory",
        )


class LintB5Tests(unittest.TestCase):
    def test_b5_ai_grounding_and_ai_training_do_not_bypass_noindex_or_noarchive(self):
        html = (
            "<html><head><title>Valid Page Title Example</title>"
            '<link rel="canonical" href="https://example.invalid/"></head>'
            "<body><h1>Heading</h1><p>Content here.</p></body></html>"
        )
        for header, expected_code in (
            ("ai-grounding: no, noindex", "V02.noindex"),
            ("ai-grounding: no, noarchive", "V02.noarchive"),
            ("ai-training: no, noindex", "V02.noindex"),
            ("ai-training: no, noarchive", "V02.noarchive"),
        ):
            with self.subTest(header=header):
                doc = lint.Document(html)
                page = {"findings": []}
                lint.preflight(page, doc, "https://example.invalid/", [header])
                codes = {f["code"] for f in page["findings"]}
                self.assertIn(expected_code, codes)


class GscM6Tests(unittest.TestCase):
    def test_m6_gsc_delta_conflict_null_shadowing_includes_brand_and_csv_header(self):
        base_row = {
            "url": "https://example.invalid/p",
            "clicks_before": 100,
            "clicks_after": 90,
            "impressions_before": 1000,
            "impressions_after": 1000,
            "position_before": 3.0,
            "position_after": 3.0,
        }
        # Conflicting snake_case vs camelCase raises ValueError
        with self.assertRaises(ValueError):
            gsc_delta.classify_gsc_delta(
                [{**base_row, "branded_classification": "BRANDED", "brandedClassification": "NON_BRANDED"}]
            )

        # None snake_case does NOT shadow camelCase
        rep_null = gsc_delta.classify_gsc_delta(
            [{**base_row, "branded_classification": None, "brandedClassification": "NON_BRANDED"}]
        )
        self.assertEqual(rep_null["pages"][0]["branded_classification"], "NON_BRANDED")

        # includes_brand_searches = False when branded_classification == NON_BRANDED
        ai_row = {
            "url": "https://example.invalid/p",
            "clicks_before": 50,
            "clicks_after": 70,
            "impressions_before": 500,
            "impressions_after": 600,
        }
        rep_ai_nb = gsc_delta.classify_gsc_delta(
            [ai_row], scope="generativeAi", branded_classification="NON_BRANDED"
        )
        self.assertFalse(rep_ai_nb["includes_brand_searches"])
        self.assertFalse(rep_ai_nb["summary"]["includes_brand_searches"])

        rep_ai_all = gsc_delta.classify_gsc_delta([ai_row], scope="generativeAi")
        self.assertTrue(rep_ai_all["includes_brand_searches"])

        # CSV header "Branded Classification" recognized
        csv_text = (
            "Top pages,Last 28 days Clicks,Previous 28 days Clicks,"
            "Last 28 days Impressions,Previous 28 days Impressions,"
            "Last 28 days Position,Previous 28 days Position,Branded Classification\n"
            "https://example.invalid/guide,120,100,1200,1000,4.2,4.5,NON_BRANDED\n"
        )
        rows, _ = gsc_delta.parse_gsc_delta_csv(csv_text)
        self.assertEqual(rows[0]["branded_classification"], "NON_BRANDED")

    def test_m6_gsc_scoreboard_conflict_and_null_shadowing(self):
        # Conflicting keys raise ValueError
        weeks_conflict = [
            {
                "week": "2026-12-07..2026-12-13",
                "queries": [
                    {
                        "query": "example",
                        "clicks": 10,
                        "impressions": 100,
                        "position": 2.0,
                        "branded_classification": "BRANDED",
                        "brandedClassification": "NON_BRANDED",
                    }
                ],
            }
        ]
        with self.assertRaises(ValueError):
            gsc_scoreboard.compute_seo_scoreboard(weeks_conflict)

        # None snake_case does NOT shadow camelCase
        weeks_null = [
            {
                "week": "2026-12-07..2026-12-13",
                "queries": [
                    {
                        "query": "legal research tool",
                        "clicks": 25,
                        "impressions": 300,
                        "position": 3.5,
                        "branded_classification": None,
                        "brandedClassification": "NON_BRANDED",
                    }
                ],
            }
        ]
        rep = gsc_scoreboard.compute_seo_scoreboard(weeks_null)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["curve"]["weeks"][0]["non_brand_clicks"], 25)


class FreshnessOfficialDocsPresetAndChangelogTests(unittest.TestCase):
    def test_preset_loads_16_verified_sources_and_generates_offline_changelog_with_prefix_diff(self):
        sources = freshness.load_preset_sources("official-docs")
        self.assertEqual(len(sources), 16)
        ids = {s["id"] for s in sources}
        for required_id in (
            "google-search-status-incidents",
            "google-ai-optimization-guide",
            "bing-ai-preferences",
            "openai-bots-docs",
            "openai-searchbot-ips",
            "openai-gptbot-ips",
            "openai-chatgpt-user-ips",
            "openai-adsbot-ips",
            "anthropic-crawling-bots",
            "perplexity-bot-ips",
            "perplexity-user-ips",
            "apple-applebot-ips",
            "amazon-amazonbot-ips",
            "duckduckgo-duckassistbot-ips",
            "agent-skills-discovery-rfc",
            "mcp-registry-server-schema-2025-12-11",
        ):
            self.assertIn(required_id, ids)

        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            offline = cwd / "offline_std"
            offline.mkdir()
            # Populate valid offline fixtures for all 16 preset sources
            for s in sources:
                ext = freshness.EXT[s["scope"]]
                fp = offline / f"{s['id']}.{ext}"
                if s["scope"] == "json":
                    if "ips" in s["id"] or "crawling-bots" in s["id"]:
                        payload = {"prefixes": [{"ipv4Prefix": "20.15.240.0/24"}, {"ipv4Prefix": "20.15.241.0/24"}]}
                    else:
                        payload = {"version": "1.0", "id": s["id"], "items": ["initial"]}
                    fp.write_text(json.dumps(payload), encoding="utf-8")
                else:
                    marker_line = f"\n{s['marker']}\n" if s.get("marker") else "\n"
                    fp.write_text(f"# {s['title']}{marker_line}Line one stable.\nLine two original.\n", encoding="utf-8")

            ledger = cwd / "std_ledger.json"
            changelog = cwd / "CHANGELOG.md"

            # Baseline run via CLI (--preset official-docs --changelog-out)
            proc1 = _run_cli(
                "freshness",
                "--preset",
                "official-docs",
                "--offline-dir",
                str(offline),
                "--ledger",
                str(ledger),
                "--changelog-out",
                str(changelog),
                cwd=cwd,
            )
            self.assertEqual(proc1.returncode, 0, proc1.stderr)
            self.assertTrue(ledger.exists())
            self.assertTrue(changelog.exists())
            self.assertIn("Baseline captured for 16 source(s)", changelog.read_text(encoding="utf-8"))

            # Modify one IP range JSON (add + remove prefix) and one text doc
            (offline / "openai-searchbot-ips.json").write_text(
                json.dumps({"prefixes": [{"ipv4Prefix": "20.15.240.0/24"}, {"ipv4Prefix": "20.15.250.0/24"}]}),
                encoding="utf-8",
            )
            (offline / "openai-bots-docs.txt").write_text(
                "# OpenAI Crawlers Documentation (Markdown)\nLine one stable.\nLine two updated with OAI-AdsBot.\n",
                encoding="utf-8",
            )

            proc2 = _run_cli(
                "freshness",
                "--preset",
                "official-docs",
                "--offline-dir",
                str(offline),
                "--ledger",
                str(ledger),
                "--changelog-out",
                str(changelog),
                cwd=cwd,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            rep2 = json.loads(proc2.stdout)
            self.assertEqual(set(rep2["review_ids"]), {"openai-searchbot-ips", "openai-bots-docs"})
            md_changelog = changelog.read_text(encoding="utf-8")
            self.assertIn("+ 20.15.250.0/24", md_changelog)
            self.assertIn("- 20.15.241.0/24", md_changelog)
            self.assertIn("~~~~diff", md_changelog)
            self.assertIn("+Line two updated with OAI-AdsBot.", md_changelog)

            # Strictly opt-in: omitting both --sources and --preset fails with exit code 2
            proc_bad = _run_cli("freshness", "--ledger", str(ledger), cwd=cwd)
            self.assertEqual(proc_bad.returncode, 2)


class HistoryLedgerTests(unittest.TestCase):
    def test_history_record_upsert_trend_and_csv_injection_hardening(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            ledger = cwd / "visibility_history.json"

            # Period 1 inputs
            gsc1 = cwd / "gsc1.json"
            gsc1.write_text(
                json.dumps({"web_clicks": 1000, "web_impressions": 40000, "ai_clicks": 100, "ai_impressions": 5000, "ai_share_pct": 10.0}),
                encoding="utf-8",
            )
            bing1 = cwd / "bing1.json"
            bing1.write_text(json.dumps({"ai_citations": 200, "ai_cited_pages": 20}), encoding="utf-8")
            bots1 = cwd / "bots1.json"
            bots1.write_text(
                json.dumps({
                    "ai_search_bot_hits": 1500,
                    "bots": [{"bot": "OAI-SearchBot", "hits": 1500, "blocked_hits": 30}],
                    "fanout_sessions": {"session_count": 40, "multi_page_sessions": 15},
                }),
                encoding="utf-8",
            )
            brand1 = cwd / "brand1.json"
            brand1.write_text(
                json.dumps({
                    "overall": {
                        "mention_rate_pct": 60.0,
                        "recommendation_rate_pct": 40.0,
                        "first_pick_rate_pct": 20.0,
                        "link_rate_pct": 30.0,
                    }
                }),
                encoding="utf-8",
            )
            attr1 = cwd / "attr1.json"
            attr1.write_text(
                json.dumps({
                    "ai_referred_totals": {"visits": 300, "conversions": 10, "revenue_usd": 2000.0},
                    "self_reported_reconciliation": {"self_reported_ai_conversions": 18, "self_reported_ai_revenue_usd": 3600.0},
                }),
                encoding="utf-8",
            )

            r1 = _run_cli(
                "history", "record",
                "--ledger", str(ledger),
                "--date", "2026-10-01",
                "--brand", "Acme Legal",
                "--gsc-json", str(gsc1),
                "--bing-json", str(bing1),
                "--bot-logs-json", str(bots1),
                "--brand-audit-json", str(brand1),
                "--attribution-json", str(attr1),
                cwd=cwd,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertEqual(json.loads(r1.stdout)["action"], "appended")

            # Upsert same (date, brand) with updated Bing citations preserves other metrics
            bing1_fix = cwd / "bing1_fix.json"
            bing1_fix.write_text(json.dumps({"ai_citations": 250, "ai_cited_pages": 25}), encoding="utf-8")
            r1_up = _run_cli(
                "history", "record",
                "--ledger", str(ledger),
                "--date", "2026-10-01",
                "--brand", "Acme Legal",
                "--bing-json", str(bing1_fix),
                cwd=cwd,
            )
            self.assertEqual(r1_up.returncode, 0, r1_up.stderr)
            up_out = json.loads(r1_up.stdout)
            self.assertEqual(up_out["action"], "updated")
            self.assertEqual(up_out["total_entries"], 1)
            self.assertEqual(up_out["entry"]["metrics"]["bing_ai_citations"], 250)
            self.assertEqual(up_out["entry"]["metrics"]["gsc_web_clicks"], 1000)

            # Period 2 inputs (growth across channels)
            gsc2 = cwd / "gsc2.json"
            gsc2.write_text(
                json.dumps({"web_clicks": 1250, "web_impressions": 50000, "ai_clicks": 160, "ai_impressions": 7500, "ai_share_pct": 12.8}),
                encoding="utf-8",
            )
            bing2 = cwd / "bing2.json"
            bing2.write_text(json.dumps({"ai_citations": 400, "ai_cited_pages": 35}), encoding="utf-8")
            attr2 = cwd / "attr2.json"
            attr2.write_text(
                json.dumps({
                    "ai_referred_totals": {"visits": 450, "conversions": 15, "revenue_usd": 3500.0},
                    "self_reported_reconciliation": {"self_reported_ai_conversions": 28, "self_reported_ai_revenue_usd": 6000.0},
                }),
                encoding="utf-8",
            )
            r2 = _run_cli(
                "history", "record",
                "--ledger", str(ledger),
                "--date", "2026-11-01",
                "--brand", "Acme Legal",
                "--gsc-json", str(gsc2),
                "--bing-json", str(bing2),
                "--attribution-json", str(attr2),
                cwd=cwd,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)

            # Trend report (--json-out + --md-out)
            trend_json = cwd / "trend.json"
            trend_md = cwd / "trend.md"
            rt = _run_cli(
                "history", "trend",
                "--ledger", str(ledger),
                "--brand", "Acme Legal",
                "--json-out", str(trend_json),
                "--md-out", str(trend_md),
                cwd=cwd,
            )
            self.assertEqual(rt.returncode, 0, rt.stderr)
            trep = json.loads(trend_json.read_text(encoding="utf-8"))
            self.assertTrue(trep["ok"])
            self.assertEqual(trep["metrics"]["gsc_web_clicks"]["period_delta"], 250)
            self.assertEqual(trep["metrics"]["gsc_web_clicks"]["period_delta_pct"], 25.0)
            self.assertEqual(trep["metrics"]["gsc_ai_clicks"]["cumulative_delta"], 60)
            self.assertEqual(trep["metrics"]["bing_ai_citations"]["period_delta"], 150)
            self.assertEqual(trep["metrics"]["attributed_ai_revenue_usd"]["period_delta"], 1500.0)
            self.assertEqual(trep["metrics"]["self_reported_ai_conversions"]["cumulative_delta"], 10)
            self.assertIn("# Longitudinal AI & Search Visibility History Trend", trend_md.read_text(encoding="utf-8"))

            # Formula-injection-hardened CSV export
            for dangerous in ("=CMD|' /C calc'!A0", "+2+2", "-SUM(A1:A2)", "@SUM(1,2)"):
                r_inj = _run_cli(
                    "history", "record",
                    "--ledger", str(ledger),
                    "--date", "2026-12-01",
                    f"--brand={dangerous}",
                    "--bing-json", str(bing2),
                    cwd=cwd,
                )
                self.assertEqual(r_inj.returncode, 0, r_inj.stderr)

            csv_out = cwd / "history.csv"
            rexp = _run_cli(
                "history", "export",
                "--ledger", str(ledger),
                "--csv-out", str(csv_out),
                cwd=cwd,
            )
            self.assertEqual(rexp.returncode, 0, rexp.stderr)
            rows = list(csv.DictReader(io.StringIO(csv_out.read_text(encoding="utf-8"))))
            brands_in_csv = [row["brand"] for row in rows]
            self.assertIn("'=CMD|' /C calc'!A0", brands_in_csv)
            self.assertIn("'+2+2", brands_in_csv)
            self.assertIn("'-SUM(A1:A2)", brands_in_csv)
            self.assertIn("'@SUM(1,2)", brands_in_csv)

            # Direct csv_safe_cell check for TAB and CR prefixes
            self.assertEqual(history.csv_safe_cell("\t=1+1"), "'\t=1+1")
            self.assertEqual(history.csv_safe_cell("\r=1+1"), "'\r=1+1")

            # Validation rejects bad dates, non-finite/bool values, and control chars
            with self.assertRaises(ValueError):
                history.record_snapshot(
                    history.load_ledger(ledger),
                    snapshot_date="2026-02-30",
                    brand="Acme",
                    bing_data={"ai_citations": 5},
                )
            with self.assertRaises(ValueError):
                history.record_snapshot(
                    history.load_ledger(ledger),
                    snapshot_date="2026-12-02",
                    brand="Acme",
                    bing_data={"ai_citations": True},
                )
            with self.assertRaises(ValueError):
                history.record_snapshot(
                    history.load_ledger(ledger),
                    snapshot_date="2026-12-02",
                    brand="Acme\r\nBad",
                    bing_data={"ai_citations": 5},
                )


if __name__ == "__main__":
    unittest.main()
