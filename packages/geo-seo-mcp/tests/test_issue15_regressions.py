"""Regression tests for Issue #15 Slice 1 (MD parity edge cases & GSC custom count)."""

from pathlib import Path
import unittest

from parapro_aeo import md_parity
from parapro_aeo_mcp.tools import call


class Issue15Slice1Tests(unittest.TestCase):
    def test_md_parity_multivalue_cache_control_cookie_probe(self):
        html = "<main><h1>Guide</h1><p>Alpha beta gamma delta epsilon.</p></main>"
        md = "# Guide\n\nAlpha beta gamma delta epsilon.\n"
        ok_report = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.com/guide",
                "cookie_probe_headers": {
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": ["max-age=0", "private, no-store"],
                },
            },
        )
        self.assertTrue(ok_report["summary"]["cookie_bypass_ok"])
        self.assertNotIn("md_cookie_bypass_cacheable", {f["code"] for f in ok_report["findings"]})

        # Same multi-value Cache-Control support in the Kit CLI md_parity engine.
        kit_report = md_parity.audit_md_parity(
            html=html,
            markdown=md,
            url="https://example.com/guide",
            cookie_probe_headers={
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": ["max-age=0", "private"],
            },
        )
        self.assertTrue(kit_report["summary"]["cookie_bypass_ok"])
        self.assertNotIn("md_cookie_bypass_cacheable", {f["code"] for f in kit_report["findings"]})

        # Multi-value Cache-Control without private/no-store still fails.
        bad_report = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.com/guide",
                "cookie_probe_headers": {
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": ["public", "max-age=60"],
                },
            },
        )
        self.assertFalse(bad_report["summary"]["cookie_bypass_ok"])
        self.assertIn("md_cookie_bypass_cacheable", {f["code"] for f in bad_report["findings"]})

    def test_md_parity_rfc8288_quoted_link_params(self):
        link_header = (
            '<https://example.com/guide.md>; title="One, Two"; rel="alternate"; type="text/markdown", '
            '<https://example.com/guide>; title="Canonical, \\"Main\\""; rel="canonical"'
        )
        parsed = md_parity._parse_rfc8288_links([link_header], "https://example.com/guide")
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["rel"], "alternate")
        self.assertEqual(parsed[0]["type"], "text/markdown")
        self.assertEqual(parsed[1]["rel"], "canonical")

        html = "<main><h1>Guide</h1><p>Alpha beta gamma delta epsilon.</p></main>"
        md = "# Guide\n\nAlpha beta gamma delta epsilon.\n"
        mcp_report = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.com/guide",
                "html_headers": {"Vary": "Accept", "Link": link_header},
                "md_headers": {
                    "Content-Type": "text/markdown; charset=utf-8",
                    "Vary": "Accept",
                    "X-Robots-Tag": "noindex",
                    "Link": '<https://example.com/guide>; title="Main, Docs"; rel="canonical"',
                    "Content-Signal": "ai-train=yes, search=yes, ai-input=yes",
                },
            },
        )
        self.assertTrue(mcp_report["summary"]["has_alternate_link"])
        self.assertTrue(mcp_report["summary"]["has_canonical_link"])

    def test_md_parity_commonmark_closing_fence_requires_no_info_string(self):
        md = (
            "# Title\n\n"
            "````markdown\n"
            "```python\n"
            "# Not A Heading Inside Fence\n"
            "```\n"
            "````\n\n"
            "```inline``` text on one line\n\n"
            "## Real Section\n\n"
            "Body paragraph words here.\n"
        )
        kit_struct = md_parity.extract_markdown_structure(md)
        self.assertEqual([h["text"] for h in kit_struct["headings"]], ["Title", "Real Section"])

        html = "<main><h1>Title</h1><h2>Real Section</h2><p>Body paragraph words here.</p></main>"
        mcp_report = call(
            "aeo_check_md_parity",
            {"html": html, "markdown": md, "canonical_url": "https://example.com/doc"},
        )
        self.assertEqual(mcp_report["summary"]["md_headings"], 2)
        self.assertEqual(mcp_report["summary"]["heading_coverage_pct"], 100.0)

    def test_mine_gsc_queries_custom_count_and_readme_docs(self):
        rows = [
            {"query": "oklahoma filing pricing guide", "clicks": 5, "impressions": 200, "position": 4.0},
            {"query": "how much does filing pricing cost", "clicks": 3, "impressions": 150, "position": 6.0},
            {"query": "unrelated term", "clicks": 1, "impressions": 10, "position": 20.0},
        ]
        without_custom = call("aeo_mine_gsc_queries", {"rows": rows})
        self.assertNotIn("custom", without_custom["counts"])

        with_custom = call("aeo_mine_gsc_queries", {"rows": rows, "custom_regex": r"\bpricing\b"})
        self.assertEqual(with_custom["counts"]["custom"], 2)
        self.assertEqual(with_custom["counts"]["unique_matched"], 2)
        self.assertEqual(with_custom["regexes"]["custom"], r"\bpricing\b")

        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        self.assertIn("custom_regex", readme)
        self.assertIn("counts.custom", readme)


class Issue15Slice2Tests(unittest.TestCase):
    def test_unified_crawler_registry_single_source_of_truth(self):
        from parapro_aeo import bot_logs, crawlers
        from parapro_aeo.bounded import https as bounded_https
        from parapro_aeo_mcp import audits as mcp_audits, network as mcp_network

        self.assertIs(bot_logs.BOT_PATTERNS, crawlers.BOT_PATTERNS)
        self.assertIs(bot_logs.DISCOVERY_CRITICAL_BOTS, crawlers.DISCOVERY_CRITICAL_BOTS)
        self.assertIs(bot_logs.LIVE_FETCHER_BOTS, crawlers.LIVE_FETCHER_BOTS)
        self.assertIs(bounded_https.AI_CRAWLERS, crawlers.ROBOTS_AI_CRAWLERS)
        self.assertIs(mcp_audits.BOT_PATTERNS, crawlers.BOT_PATTERNS)
        self.assertIs(mcp_network.AI_CRAWLERS, crawlers.ROBOTS_AI_CRAWLERS)

    def test_direct_end_to_end_tool_composability(self):
        brand_report = call(
            "aeo_score_brand_audit",
            {
                "brand": "ExampleCo",
                "brand_hosts": ["example.invalid"],
                "answers": [
                    {
                        "engine": "perplexity",
                        "prompt": "best oklahoma filing service",
                        "answer": "ExampleCo offers online filing at https://example.invalid/guide.",
                        "cited_urls": ["https://example.invalid/guide"],
                    },
                    {
                        "engine": "perplexity",
                        "prompt": "best oklahoma filing service",
                        "answer": "ExampleCo offers online filing without a direct link.",
                    },
                ],
            },
        )
        # Prompt consensus feeds directly into aeo_join_gsc_ai and aeo_diff_brand_audits.
        joined = call(
            "aeo_join_gsc_ai",
            {
                "gsc_rows": [
                    {"query": "best oklahoma filing service", "clicks": 10, "impressions": 400, "position": 4.0},
                    {"query": "oklahoma filing checklist", "clicks": 2, "impressions": 250, "position": 7.0},
                ],
                "ai_prompts": brand_report["prompt_consensus"],
            },
        )
        self.assertTrue(joined["ok"])

        diff = call(
            "aeo_diff_brand_audits",
            {
                "brand": "ExampleCo",
                "baseline_prompts": brand_report["prompt_consensus"],
                "current_prompts": brand_report["prompt_consensus"],
            },
        )
        self.assertTrue(diff["ok"])

        # Bot logs + brand engine_summary feed directly into aeo_attribute_ai_traffic.
        logs_report = call(
            "aeo_analyze_bot_logs",
            {
                "lines": [
                    '192.0.2.1 - - [14/Dec/2026:10:00:00 +0000] "GET /guide HTTP/1.1" 200 1234 "-" "PerplexityBot/1.0"',
                    '192.0.2.2 - - [14/Dec/2026:10:00:05 +0000] "GET /guide HTTP/1.1" 403 100 "-" "GPTBot/1.0"',
                ]
            },
        )
        attr = call(
            "aeo_attribute_ai_traffic",
            {
                "referrals": [
                    {"engine": "perplexity", "visits": 25, "leads": 5, "conversions": 2, "revenue_usd": 400.0}
                ],
                "bot_counts": logs_report["bots"],
                "citation_rates": brand_report["engine_summary"],
            },
        )
        self.assertTrue(attr["ok"])

        # Join blindspots + md parity findings feed directly into aeo_prioritize_findings.
        parity = call(
            "aeo_check_md_parity",
            {
                "html": "<main><h1>Guide</h1><p>One two three four five.</p></main>",
                "markdown": "# Different\n\nCompletely different text.\n",
                "canonical_url": "https://example.invalid/guide",
            },
        )
        prioritized = call(
            "aeo_prioritize_findings",
            {
                "site_findings": parity["findings"],
                "gsc_blindspots": joined["google_visible_ai_blindspots"],
                "top_n": 5,
            },
        )
        self.assertTrue(prioritized["ok"])
        self.assertGreaterEqual(len(prioritized["top_actions"]), 1)

    def test_shared_html_and_jsonld_extraction_parity(self):
        html = (
            "<html><head>"
            '<script type="application/ld+json; charset=utf-8">'
            '{"@context":{"@vocab":"https://schema.org/"},"@type":"Organization","name":"Example"}'
            "</script>"
            '<template><script type="application/ld+json">{invalid json inside template}</script></template>'
            "</head><body><main><p>Intro before implied close"
            "<h1>Main Heading</h1>"
            '<p style="display:none">Hidden text</p>'
            "<p>Visible body words for parity check across extractors.</p>"
            "</main></body></html>"
        )
        lint_res = call("aeo_lint_html", {"html": html})
        schema_res = call("aeo_audit_schema", {"html": html, "canonical_url": "https://example.invalid/"})
        self.assertEqual(lint_res["schema_issues"], [])
        self.assertEqual(schema_res["summary"]["blocks_found"], 1)
        self.assertNotIn("schema_jsonld_syntax_error", {f["code"] for f in schema_res["findings"]})

    def test_freshness_redirect_and_partial_snapshot_clarity(self):
        from unittest.mock import patch

        from parapro_aeo_mcp import network as mcp_network

        def fake_fetch(_url):
            resp = mcp_network.Response(
                url="https://example.invalid/source-v2",
                status=200,
                headers={
                    "content-type": "text/plain; charset=utf-8",
                    "etag": '"v2"',
                    "last-modified": "Sun, 20 Dec 2026 00:00:00 GMT",
                },
                body=b"Same normalized body text",
            )
            return resp, None

        with patch.object(mcp_network, "fetch", side_effect=fake_fetch):
            first = call("aeo_check_source_freshness", {"url": "https://example.invalid/source"})
            self.assertIsNone(first["redirect_changed"])
            self.assertIsNone(first["headers_changed"])
            self.assertEqual(first["compared_fields"], [])
            self.assertIn("etag", first["unavailable_comparisons"])

            # Prior omits etag and last_modified -> headers_changed MUST be None (not False).
            prior_no_headers = {
                "url": "https://example.invalid/source",
                "final_url": "https://example.invalid/source",
                "sha256": first["snapshot"]["sha256"],
            }
            second = call(
                "aeo_check_source_freshness",
                {"url": "https://example.invalid/source", "prior": prior_no_headers},
            )
            self.assertTrue(second["changed"])
            self.assertTrue(second["redirect_changed"])
            self.assertFalse(second["content_changed"])
            self.assertIsNone(second["headers_changed"])
            self.assertEqual(second["compared_fields"], ["final_url", "sha256"])
            self.assertEqual(second["unavailable_comparisons"], ["normalization", "etag", "last_modified"])

    def test_brand_consensus_uncertainty_and_bot_log_granularity(self):
        brand_report = call(
            "aeo_score_brand_audit",
            {
                "brand": "ExampleCo",
                "brand_hosts": ["example.invalid"],
                "answers": [
                    {
                        "engine": "perplexity",
                        "prompt": "What is ExampleCo?",
                        "answer": "ExampleCo is documented at https://example.invalid/docs.",
                        "cited_urls": ["https://example.invalid/docs"],
                    },
                    {
                        "engine": "perplexity",
                        "prompt": "What is ExampleCo?",
                        "answer": "ExampleCo is a documentation toolkit.",
                    },
                ],
            },
        )
        row = brand_report["prompt_consensus"][0]
        self.assertTrue(row["mention_consistent_across_runs"])
        self.assertFalse(row["link_consistent_across_runs"])
        self.assertEqual(row["sample_size"], 2)
        self.assertTrue(row["low_sample_size"])

        logs_report = call(
            "aeo_analyze_bot_logs",
            {
                "lines": [
                    '192.0.2.1 - - [14/Dec/2026:10:00:00 +0000] "GET /guide HTTP/1.1" 200 1234 "-" "PerplexityBot/1.0"',
                    '192.0.2.2 - - [14/Dec/2026:10:00:05 +0000] "GET /guide HTTP/1.1" 403 100 "-" "GPTBot/1.0"',
                ]
            },
        )
        # GPTBot (training) 403 does NOT flip ok=False or enter discovery silent_block_alerts.
        self.assertTrue(logs_report["ok"])
        self.assertEqual(logs_report["silent_block_alerts"], [])
        self.assertEqual(len(logs_report["training_bot_block_alerts"]), 1)
        self.assertEqual(logs_report["training_bot_block_alerts"][0]["bot"], "GPTBot")
        self.assertEqual(logs_report["observed_status_counts"]["status_2xx"], 1)
        self.assertEqual(logs_report["observed_status_counts"]["status_4xx"], 1)
        self.assertEqual(logs_report["observed_status_counts"]["blocked_hits"], 1)
        by_bot = {b["bot"]: b for b in logs_report["bots"]}
        self.assertTrue(by_bot["PerplexityBot"]["discovery_critical"])
        self.assertFalse(by_bot["GPTBot"]["discovery_critical"])
        self.assertFalse(logs_report["heuristic_classifications"]["disguised_browser_evidence"]["detected"])

    def test_md_parity_partial_header_mode_and_gsc_literal_substring(self):
        html = "<main><h1>Guide</h1><p>One two three four five six seven.</p></main>"
        md = "# Guide\n\nOne two three four five six seven.\n"
        partial = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.invalid/guide",
                "md_headers": {"Content-Type": "text/markdown; charset=utf-8"},
                "header_mode": "partial",
            },
        )
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["summary"]["header_mode"], "partial")
        self.assertEqual(partial["findings"], [])

        complete = call(
            "aeo_check_md_parity",
            {
                "html": html,
                "markdown": md,
                "canonical_url": "https://example.invalid/guide",
                "md_headers": {"Content-Type": "text/markdown; charset=utf-8"},
                "header_mode": "complete",
            },
        )
        self.assertFalse(complete["ok"])
        self.assertIn("md_missing_vary_accept", {f["code"] for f in complete["findings"]})

        # Literal substring filter handles regex metacharacters cleanly without escaping.
        rows = [
            {"query": "c++ [pricing] guide", "clicks": 4, "impressions": 120, "position": 5.0},
            {"query": "python docs", "clicks": 1, "impressions": 30, "position": 9.0},
        ]
        mined = call("aeo_mine_gsc_queries", {"rows": rows, "custom_substring": "c++ [pricing]"})
        self.assertEqual(mined["counts"]["custom"], 1)
        self.assertEqual(mined["regexes"]["custom_substring"], "c++ [pricing]")
        self.assertEqual(mined["top_buyer_candidates"][0]["query"], "c++ [pricing] guide")

        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        self.assertIn("custom_substring", readme)
        self.assertIn("header_mode", readme)
        self.assertIn("redirect_changed", readme)

    def test_bugbot_edge_cases_crawlers_and_composition_caps(self):
        from parapro_aeo import bot_logs
        from parapro_aeo.bounded import https as bounded_https

        # 1. Twitterbot is robots-only and must not be counted as an AI log bot.
        self.assertIn("Twitterbot", bounded_https.AI_CRAWLERS)
        self.assertNotIn("Twitterbot", {name for name, _, _ in bot_logs.BOT_PATTERNS})
        # 2. Non-training, non-discovery bot (OAI-AdsBot) blocks stay out of training_bot_block_alerts.
        logs_report = call(
            "aeo_analyze_bot_logs",
            {
                "lines": [
                    '192.0.2.1 - - [14/Dec/2026:10:00:00 +0000] "GET /guide HTTP/1.1" 200 1234 "-" "Twitterbot/1.0"',
                    '192.0.2.2 - - [14/Dec/2026:10:00:05 +0000] "GET /guide HTTP/1.1" 403 100 "-" "OAI-AdsBot/1.0"',
                    '192.0.2.3 - - [14/Dec/2026:10:00:06 +0000] "GET /guide HTTP/1.1" 403 100 "-" "GPTBot/1.0"',
                ]
            },
        )
        self.assertEqual(logs_report["ai_search_bot_hits"], 2)
        self.assertEqual([a["bot"] for a in logs_report["training_bot_block_alerts"]], ["GPTBot"])
        self.assertEqual([a["bot"] for a in logs_report["other_bot_block_alerts"]], ["OAI-AdsBot"])
        self.assertEqual(logs_report["silent_block_alerts"], [])

        # 3. Long H1 finding message is bounded to <= 1000 chars and composes into prioritize_findings.
        long_h1 = "A" * 1200
        parity = call(
            "aeo_check_md_parity",
            {
                "html": f"<main><h1>{long_h1}</h1><p>Body words one two three four.</p></main>",
                "markdown": "# Different Heading\n\nBody words one two three four.\n",
                "canonical_url": "https://example.invalid/long-h1",
            },
        )
        self.assertTrue(all(len(f["message"]) <= 1000 for f in parity["findings"]))
        prioritized = call("aeo_prioritize_findings", {"site_findings": parity["findings"]})
        self.assertGreaterEqual(len(prioritized["top_actions"]), 1)

        # 4. >50 distinct engines in engine_summary compose into aeo_attribute_ai_traffic.citation_rates.
        many_engine_answers = [
            {
                "engine": f"engine-{i:03d}",
                "prompt": "What is ExampleCo?",
                "answer": "ExampleCo is great.",
            }
            for i in range(55)
        ]
        many_brand = call(
            "aeo_score_brand_audit",
            {"brand": "ExampleCo", "brand_hosts": ["example.invalid"], "answers": many_engine_answers},
        )
        self.assertEqual(len(many_brand["engine_summary"]), 55)
        attr = call(
            "aeo_attribute_ai_traffic",
            {
                "citation_rates": many_brand["engine_summary"],
                "referrals": [{"engine": "engine-000", "visits": 5}],
            },
        )
        self.assertTrue(attr["ok"])
        self.assertGreaterEqual(len(attr["engines"]), 1)

        # 5. >500 unique cited_urls across runs cap prompt_consensus.cited_urls at 500 and compose into join_gsc_ai.
        many_url_answers = [
            {
                "engine": "perplexity",
                "prompt": "Compare ExampleCo",
                "answer": "ExampleCo overview.",
                "cited_urls": [f"https://example.invalid/p/{batch}-{idx}" for idx in range(50)],
            }
            for batch in range(12)
        ]
        capped_brand = call(
            "aeo_score_brand_audit",
            {"brand": "ExampleCo", "brand_hosts": ["example.invalid"], "answers": many_url_answers},
        )
        self.assertEqual(len(capped_brand["prompt_consensus"][0]["cited_urls"]), 500)
        joined = call(
            "aeo_join_gsc_ai",
            {
                "gsc_rows": [{"query": "Compare ExampleCo", "clicks": 5, "impressions": 100, "position": 4.0}],
                "ai_prompts": capped_brand["prompt_consensus"],
            },
        )
        self.assertTrue(joined["ok"])
        diff = call(
            "aeo_diff_brand_audits",
            {
                "brand": "ExampleCo",
                "baseline_prompts": capped_brand["prompt_consensus"],
                "current_prompts": capped_brand["prompt_consensus"],
            },
        )
        self.assertTrue(diff["ok"])

    def test_implied_close_preserves_template_and_hidden_boundaries_and_base_robots_set(self):
        from parapro_aeo.bounded import content as bounded_content
        from parapro_aeo.bounded import https as bounded_https

        cases = [
            (
                "<ul><li>a<template><li>TEMPLATE TEXT<h2>Tpl Heading</h2></template></ul>",
                "# x\n\na\n",
            ),
            (
                "<ul><li>a<section hidden><li>SECRET<h2>Secret Heading</h2></section></ul>",
                "# x\n\na\n",
            ),
            (
                "<table><tr><td>a<template><td>TPL CELL</template></table>",
                "# x\n\na\n",
            ),
        ]
        for html, md in cases:
            page = bounded_content.Page(html)
            self.assertEqual(page.visible, "a")
            parity = call(
                "aeo_check_md_parity",
                {"html": html, "markdown": md, "canonical_url": "https://example.invalid/boundary"},
            )
            self.assertEqual(parity["summary"]["html_words"], 1)
            self.assertNotIn("md_heading_drift", {f["code"] for f in parity["findings"]})

        # Unclosed <li> before <template> must also keep template JSON-LD skipped.
        tpl_jsonld_html = (
            '<ul><li>a<template><li><script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Article","headline":"Tpl"}'
            "</script></template></ul>"
        )
        schema_res = call("aeo_audit_schema", {"html": tpl_jsonld_html})
        self.assertEqual(schema_res["summary"]["blocks_found"], 0)
        self.assertEqual(len(bounded_content.Page(tpl_jsonld_html).jsonld), 0)

        # AI_CRAWLERS preserves the exact 26-member base robots.txt crawler set.
        expected_base_robots = {
            "Googlebot",
            "GPTBot",
            "OAI-SearchBot",
            "OAI-AdsBot",
            "ChatGPT-User",
            "PerplexityBot",
            "Perplexity-User",
            "ClaudeBot",
            "Claude-SearchBot",
            "Claude-User",
            "Claude-Code",
            "Claude-Agent",
            "Google-Extended",
            "Google-GeminiNotebook",
            "Bingbot",
            "Applebot-Extended",
            "Meta-ExternalFetcher",
            "DuckAssistBot",
            "Amzn-SearchBot",
            "Amzn-User",
            "Amazonbot",
            "ExaSearchBot",
            "CCBot",
            "xAI-Bot",
            "GrokAgent",
            "Twitterbot",
        }
        self.assertEqual(set(bounded_https.AI_CRAWLERS), expected_base_robots)
        self.assertEqual(len(bounded_https.AI_CRAWLERS), 26)


if __name__ == "__main__":
    unittest.main()
