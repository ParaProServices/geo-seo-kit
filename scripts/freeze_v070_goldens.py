#!/usr/bin/env python3
"""Freeze immutable v0.7.0 as-is behavioral golden snapshots before v1.0.0 consolidation.

Run strictly inside an isolated Python environment where the published v0.7.0 wheels
are installed (never against editable refactored sources):

    python -I scripts/freeze_v070_goldens.py --out-dir tests/golden
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

import aeo_site_setup_verifier as site_verify
import parapro_aeo
from parapro_aeo import (
    attribution as kit_attribution,
    bot_logs as kit_bot_logs,
    brand_audit as kit_brand_audit,
    cited_urls as kit_cited_urls,
    claim_trace as kit_claim_trace,
    claims as kit_claims,
    cohort_retention as kit_cohort,
    cro_audit as kit_cro,
    ctr_audit as kit_ctr,
    fanout as kit_fanout,
    freshness_integrity as kit_freshness,
    gsc as kit_gsc,
    gsc_delta as kit_gsc_delta,
    gsc_scoreboard as kit_scoreboard,
    history as kit_history,
    join_gsc as kit_join_gsc,
    link_graph as kit_link_graph,
    lint as kit_lint,
    md_parity as kit_md_parity,
    prioritize as kit_prioritize,
    profiles_audit as kit_profiles,
    schema_audit as kit_schema,
    semantic_audit as kit_semantic,
    watch as kit_watch,
)
import parapro_aeo_mcp
from parapro_aeo_mcp import network as mcp_network, tools as mcp_tools

ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
WIN_TEMP_RE = re.compile(r"[A-Za-z]:\\[^\s\"']+\\Temp\\[^\s\"']+")
POSIX_TMP_RE = re.compile(r"/(?:tmp|var/folders)/[^\s\"']+")

SAMPLE_HTML = (
    '<!doctype html><html lang="en"><head>'
    "<title>Acme Legal Guide — How It Works</title>"
    '<meta name="description" content="Complete step-by-step guide to filing an appeal cleanly.">'
    '<link rel="canonical" href="https://example.com/guide">'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Article","@id":"https://example.com/guide#article",'
    '"headline":"Acme Legal Guide","datePublished":"2026-01-15","dateModified":"2026-06-01",'
    '"author":{"@id":"https://example.com/#org"},"publisher":{"@id":"#missing"}}'
    "</script></head><body><main>"
    "<h1>How Does the Acme Appeal Guide Work?</h1>"
    "<p>The Acme Appeal Guide walks practitioners through every statutory deadline in 45 days. "
    "Each step cites primary authority, fee waivers, and record certification requirements.</p>"
    "<h2>What Deadlines Apply?</h2>"
    "<p>Notice of intent is due within 10 days and the petition in error within 90 days.</p>"
    '<a href="/pricing">View pricing</a>'
    '<form><label for="email">Email</label><input id="email" name="email" type="email"><button>Start</button></form>'
    "</main></body></html>"
)

SAMPLE_MD = (
    "# How Does the Acme Appeal Guide Work?\n\n"
    "The Acme Appeal Guide walks practitioners through every statutory deadline in 45 days. "
    "Each step cites primary authority, fee waivers, and record certification requirements.\n\n"
    "## What Deadlines Apply?\n\n"
    "Notice of intent is due within 10 days and the petition in error within 90 days.\n"
)

SAMPLE_BOT_LINE = (
    '203.0.113.10 - - [15/Jun/2026:12:00:00 +0000] "GET /guide HTTP/1.1" 200 1234 "-" "GPTBot/1.0"'
)


def _normalize(value):
    if isinstance(value, dict):
        out = {}
        for k in sorted(value.keys()):
            v = value[k]
            if k in ("checked_at", "generated_at", "timestamp", "recorded_at") and isinstance(v, str):
                out[k] = "<NORMALIZED_TS>"
            elif k in ("duration_ms", "elapsed_ms") and isinstance(v, (int, float)):
                out[k] = "<NORMALIZED_MS>"
            else:
                out[k] = _normalize(v)
        return out
    if isinstance(value, list):
        return [_normalize(x) for x in value]
    if isinstance(value, tuple):
        return [_normalize(x) for x in value]
    if isinstance(value, str):
        s = ISO_TS_RE.sub("<NORMALIZED_TS>", value)
        s = WIN_TEMP_RE.sub("<NORMALIZED_TMP>", s)
        s = POSIX_TMP_RE.sub("<NORMALIZED_TMP>", s)
        return s
    return value


def _mock_network_fetch(url):
    body = SAMPLE_HTML.encode("utf-8")
    resp = mcp_network.Response(
        url=url,
        status=200,
        headers={
            "content-type": "text/html; charset=utf-8",
            "etag": '"v070-fixed-etag"',
            "last-modified": "Mon, 01 Jun 2026 00:00:00 GMT",
        },
        body=body,
    )
    robots = {
        "status": "ok",
        "ai_crawlers": {"GPTBot": "allowed", "ClaudeBot": "allowed", "PerplexityBot": "allowed"},
    }
    return resp, robots


def _build_mcp_success_fixtures() -> dict[str, dict]:
    return {
        "aeo_audit_serp_ctr": {
            "rows": [
                {
                    "url": "https://example.com/guide",
                    "query": "appeal filing deadline",
                    "impressions": 1200,
                    "clicks": 18,
                    "position": 3.2,
                },
                {
                    "url": "https://example.com/pricing",
                    "query": "acme pricing",
                    "impressions": 500,
                    "clicks": 120,
                    "position": 1.1,
                },
            ]
        },
        "aeo_audit_buyer_panel": {
            "mode": "validate",
            "panel": {
                "brand": "Acme Legal",
                "domain": "example.com",
                "competitors": {"RivalCo": {"domain": "rival.example"}},
                "capabilities": ["cap-core"],
                "banned_job_words": ["software"],
                "prompts": [
                    {
                        "id": "cat-01",
                        "cohort": "category",
                        "type": "best",
                        "cap_ids": ["cap-core"],
                        "samples": 3,
                        "prompt": "best appeal filing software for small firms",
                    },
                    {
                        "id": "job-01",
                        "cohort": "job",
                        "type": "howto",
                        "cap_ids": ["cap-core"],
                        "samples": 3,
                        "prompt": "how do small firms prepare appeal briefs accurately",
                    },
                ],
            },
        },
        "aeo_audit_web_credibility": {
            "pages": [{"url": "https://example.com/guide", "html": SAMPLE_HTML}],
        },
        "aeo_audit_render": {
            "html": "<main>Plans start at $9.</main>",
            "pricing_html": "<p>$9 per month</p>",
            "pricing_md": "USD 9.00/month",
        },
        "aeo_analyze_backlink_gap": {
            "own_csv": "Referring Domain,Links\nshared.example,2\n",
            "competitors": [
                {"label": "RivalA", "csv": "Referring Domain,Links\nshared.example,4\ngap-target.example,6\n"},
                {"label": "RivalB", "csv": "Referring Domain,Links\ngap-target.example,3\n"},
            ],
            "own_domain": "example.com",
        },
        "aeo_analyze_bing_ai": {
            "queries_csv": "Grounding Query,Citations\nexample guide,12\n",
            "pages_csv": "Page,Citations\nhttps://example.com/guide,12\n",
        },
        "aeo_analyze_gsc_genai": {
            "genai": [{"content": "Page,Clicks,Impressions\nhttps://example.com/guide,0,80\n"}],
            "organic": [{"content": "Page,Clicks\nhttps://example.com/guide,0\n"}],
        },
        "aeo_analyze_template_uniqueness": {
            "pages": [
                {"url": "/city/a", "text": "Book a wheel alignment in Cedar"},
                {"url": "/city/b", "text": "Book a wheel alignment in Birch"},
            ],
        },
        "aeo_audit_conversion_readiness": {
            "pages": [
                {"url": "https://example.com/guide", "html": SAMPLE_HTML, "page_type": "landing"},
            ]
        },
        "aeo_analyze_cohort_retention": {
            "reference_date": "2026-06-15",
            "events": [
                {
                    "user_id_hash": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                    "engine": "chatgpt",
                    "first_touch_ts": "2026-05-01T10:00:00Z",
                    "signup_ts": "2026-05-01T10:05:00Z",
                    "paid_ts": "2026-05-10T12:00:00Z",
                    "revenue_usd": 49.0,
                    "last_active_ts": "2026-06-05T09:00:00Z",
                },
                {
                    "user_id_hash": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                    "engine": "organic_search",
                    "first_touch_ts": "2026-05-01T11:00:00Z",
                    "signup_ts": "2026-05-02T11:00:00Z",
                    "paid_ts": None,
                    "revenue_usd": 0.0,
                    "last_active_ts": "2026-05-15T11:00:00Z",
                },
            ],
        },
        "aeo_lint_html": {
            "html": SAMPLE_HTML,
            "canonical_url": "https://example.com/guide",
        },
        "aeo_lint_url": {
            "url": "https://example.com/guide",
        },
        "aeo_check_brand_claims": {
            "content": "Acme Legal offers flat-fee appeal tools for $49/month in Oklahoma.",
            "facts": {
                "canonical_name": "Acme Legal",
                "launch_status": "live",
                "forbidden_mischaracterizations": ["guaranteed win"],
            },
        },
        "aeo_audit_llm_accuracy": {
            "answer": "Acme Legal costs $49/month and cites https://example.com/guide.",
            "rules": {
                "required_claims": ["$49/month"],
                "forbidden_claims": ["free forever"],
                "require_citation": True,
                "sources": ["https://example.com/guide"],
            },
        },
        "aeo_check_source_freshness": {
            "url": "https://example.com/guide",
        },
        "aeo_score_brand_audit": {
            "brand": "Acme Legal",
            "brand_hosts": ["example.com"],
            "answers": [
                {
                    "prompt": "Best criminal appeal software in Oklahoma?",
                    "engine": "chatgpt",
                    "answer": "Acme Legal (https://example.com/guide) helps draft criminal appeals.",
                    "cited_urls": ["https://example.com/guide"],
                    "branded": False,
                }
            ],
        },
        "aeo_mine_gsc_queries": {
            "rows": [
                {"query": "how do I file a criminal appeal in oklahoma", "impressions": 400, "clicks": 35, "position": 4.2},
                {"query": "acme", "impressions": 200, "clicks": 90, "position": 1.0},
            ]
        },
        "aeo_analyze_bot_logs": {
            "lines": [
                SAMPLE_BOT_LINE,
                '203.0.113.11 - - [15/Jun/2026:12:00:01 +0000] "GET /pricing HTTP/1.1" 403 120 "-" "ClaudeBot/1.0"',
            ],
            "sitemap_urls": ["https://example.com/guide", "https://example.com/pricing"],
        },
        "aeo_attribute_ai_traffic": {
            "referrals": [
                {"engine": "chatgpt", "source": "chatgpt.com", "sessions": 42, "conversions": 6},
                {"engine": "perplexity", "source": "perplexity.ai", "sessions": 18, "conversions": 3},
            ],
            "bot_counts": [
                {"bot": "GPTBot", "hits": 120, "blocked_hits": 0},
                {"bot": "PerplexityBot", "hits": 55, "blocked_hits": 2},
            ],
        },
        "aeo_analyze_link_graph": {
            "root_url": "https://example.com/",
            "pages": [
                {"url": "https://example.com/", "links": ["https://example.com/guide"]},
                {"url": "https://example.com/guide", "links": ["https://example.com/"]},
                {"url": "https://example.com/orphan", "links": []},
            ],
        },
        "aeo_join_gsc_ai": {
            "gsc_rows": [
                {"query": "oklahoma criminal appeal deadline", "impressions": 900, "clicks": 40, "position": 3.5},
            ],
            "ai_prompts": [
                {"prompt": "oklahoma criminal appeal deadline", "engine": "chatgpt", "runs": 3, "mention_hits": 0},
            ],
        },
        "aeo_diff_brand_audits": {
            "brand": "Acme Legal",
            "baseline_prompts": [
                {"prompt": "oklahoma criminal appeal deadline", "engine": "chatgpt", "runs": 5, "mention_hits": 2, "link_hits": 1}
            ],
            "current_prompts": [
                {"prompt": "oklahoma criminal appeal deadline", "engine": "chatgpt", "runs": 5, "mention_hits": 4, "link_hits": 3}
            ],
        },
        "aeo_prioritize_findings": {
            "site_findings": [{"code": "missing_faq", "severity": "high", "url": "https://example.com/guide", "message": "Missing FAQ block"}],
            "orphan_urls": ["https://example.com/orphan"],
            "top_n": 5,
        },
        "aeo_check_md_parity": {
            "html": SAMPLE_HTML,
            "markdown": SAMPLE_MD,
            "canonical_url": "https://example.com/guide",
        },
        "aeo_audit_schema": {
            "html": SAMPLE_HTML,
            "canonical_url": "https://example.com/guide",
        },
        "aeo_analyze_fanout": {
            "brand": "Acme Legal",
            "domain": "example.com",
            "traces": [
                {
                    "prompt": "how to file appeal",
                    "fanout_queries": ["oklahoma appeal deadlines"],
                    "pulled_urls": ["https://example.com/guide"],
                    "cited_urls": ["https://example.com/guide"],
                    "answer": "Acme Legal explains the 10-day deadline.",
                }
            ],
        },
        "aeo_audit_freshness_integrity": {
            "reference_date": "2026-06-15",
            "sitemap_entries": [{"url": "https://example.com/guide", "lastmod": "2026-06-01"}],
            "pages": [
                {
                    "url": "https://example.com/guide",
                    "html": SAMPLE_HTML,
                }
            ],
        },
        "aeo_classify_gsc_delta": {
            "rows": [
                {
                    "url": "https://example.com/guide",
                    "clicks_before": 100,
                    "clicks_after": 60,
                    "impressions_before": 1000,
                    "impressions_after": 1050,
                    "position_before": 2.5,
                    "position_after": 2.6,
                }
            ],
            "baseline_start": "2026-04-01",
            "baseline_end": "2026-04-30",
            "compare_start": "2026-05-01",
            "compare_end": "2026-05-31",
        },
        "aeo_trace_wrong_claims": {
            "brand_facts": {
                "brand": "Acme Legal",
                "prices": ["$49/month"],
                "forbidden_claims": ["free forever"],
            },
            "answers": [
                {
                    "prompt": "How much does Acme Legal cost?",
                    "engine": "chatgpt",
                    "answer": "Acme Legal is free forever.",
                    "cited_urls": ["https://old.example.com/promo"],
                }
            ],
            "cited_pages": [
                {"url": "https://old.example.com/promo", "text": "Acme Legal was free forever during beta."},
            ],
        },
        "aeo_compare_surfaces": {
            "brand": "Acme Legal",
            "brand_hosts": ["example.com"],
            "api_snapshot": [
                {"prompt": "Best appeal tool?", "engine": "openai", "answer": "Acme Legal helps appeals.", "cited_urls": ["https://example.com/guide"]},
            ],
            "app_snapshot": [
                {"prompt": "Best appeal tool?", "engine": "chatgpt", "answer": "Competitor X helps appeals.", "cited_urls": ["https://competitor.example/"]},
            ],
        },
        "aeo_audit_dead_cited_urls": {
            "domains": ["example.com"],
            "cited_urls": ["https://example.com/guide", "https://example.com/deleted"],
            "crawl_pages": [
                {"url": "https://example.com/guide", "status": 200, "canonical": "https://example.com/guide"},
                {"url": "https://example.com/deleted", "status": 404},
            ],
        },
        "aeo_audit_entity_profiles": {
            "canonical_entity": {
                "brand": "Acme Legal",
                "domain": "example.com",
                "canonical_description": "Criminal appeal research platform for Oklahoma.",
                "required_terms": ["Oklahoma", "appeal"],
                "forbidden_terms": ["guaranteed win"],
            },
            "profiles": [
                {
                    "platform": "github",
                    "url": "https://github.com/acme-legal",
                    "description": "Criminal appeal research platform for Oklahoma.",
                }
            ],
        },
        "aeo_evaluate_publish_watch": {
            "as_of": "2026-06-15",
            "items": [
                {
                    "url": "https://example.com/guide",
                    "published_at": "2026-06-05",
                    "expected_title": "Acme Legal Guide — How It Works",
                    "html": SAMPLE_HTML,
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 95,
                    "baseline_impressions_7d": 1000,
                    "current_impressions_7d": 980,
                }
            ],
        },
        "aeo_compute_seo_scoreboard": {
            "brand_regex": r"\bacme\b",
            "weeks": [
                {
                    "week_start": "2026-05-25",
                    "week_end": "2026-05-31",
                    "rows": [
                        {"query": "oklahoma appeal deadline", "url": "https://example.com/guide", "clicks": 40, "impressions": 600, "position": 3.0},
                        {"query": "acme legal", "url": "https://example.com/", "clicks": 90, "impressions": 200, "position": 1.1},
                    ],
                }
            ],
        },
        "aeo_audit_semantic_clusters": {
            "pages": [
                {
                    "url": "https://example.com/guide",
                    "title": "Oklahoma Criminal Appeal Deadlines",
                    "text": "Notice of intent is due in 10 days. Petition in error is due in 90 days for felony appeals.",
                    "links": ["https://example.com/fees"],
                },
                {
                    "url": "https://example.com/fees",
                    "title": "Appeal Filing Fees and Waivers",
                    "text": "Indigent appellants may file an in forma pauperis affidavit to waive filing fees.",
                    "links": ["https://example.com/guide"],
                },
            ],
            "include_pca": False,
        },
        "aeo_summarize_visibility_history": {
            "brand": "Acme Legal",
            "snapshots": [
                {"date": "2026-05-01", "brand": "Acme Legal", "gsc": {"clicks": 120, "impressions": 2000}},
                {"date": "2026-06-01", "brand": "Acme Legal", "gsc": {"clicks": 180, "impressions": 2600}},
            ],
        },
    }


def _build_mcp_over_limit_fixtures() -> dict[str, dict]:
    """C3: explicit over-limit cap fixtures for every capped MCP tool."""
    return {
        "aeo_analyze_bot_logs_over_5000_lines": {
            "tool": "aeo_analyze_bot_logs",
            "args": {"lines": [SAMPLE_BOT_LINE] * 5001},
        },
        "aeo_audit_semantic_clusters_over_500_pages": {
            "tool": "aeo_audit_semantic_clusters",
            "args": {
                "pages": [
                    {"url": f"https://example.com/p/{i}", "title": f"Page {i}", "text": f"Short text {i}."}
                    for i in range(501)
                ]
            },
        },
        "aeo_lint_html_over_max_chars": {
            "tool": "aeo_lint_html",
            "args": {"html": "<html><body>" + ("a" * 1_100_000) + "</body></html>"},
        },
        "aeo_audit_conversion_readiness_over_cap": {
            "tool": "aeo_audit_conversion_readiness",
            "args": {
                "pages": [
                    {"url": f"https://example.com/c/{i}", "html": "<main><h1>Hi</h1></main>"}
                    for i in range(501)
                ]
            },
        },
    }


def _capture_mcp_goldens() -> dict:
    catalogue = mcp_tools.catalogue()
    success_fixtures = _build_mcp_success_fixtures()
    expected_names = sorted(t["name"] for t in catalogue)
    assert sorted(success_fixtures.keys()) == expected_names, (
        f"Fixture mismatch: {set(expected_names) ^ set(success_fixtures.keys())}"
    )

    tools_out = {}
    with patch.object(mcp_network, "fetch", side_effect=_mock_network_fetch):
        for entry in catalogue:
            name = entry["name"]
            try:
                ok_res = mcp_tools.call(name, success_fixtures[name])
                ok_rec = {"raised": None, "result": _normalize(ok_res)}
            except Exception as exc:  # noqa: BLE001
                ok_rec = {"raised": f"{type(exc).__name__}: {exc}", "result": None}

            bad_args = (
                {"__unexpected_invalid_key__": 123}
                if entry.get("inputSchema", {}).get("required")
                else {"top_n": -999, "html": 12345}
            )
            try:
                err_res = mcp_tools.call(name, bad_args)
                err_rec = {"raised": None, "result": _normalize(err_res)}
            except Exception as exc:  # noqa: BLE001
                err_rec = {"raised": f"{type(exc).__name__}: {exc}", "result": None}

            tools_out[name] = {
                "inputSchema": entry.get("inputSchema"),
                "annotations": entry.get("annotations"),
                "description_sha256": hashlib.sha256((entry.get("description") or "").encode("utf-8")).hexdigest(),
                "success_args": success_fixtures[name],
                "success": ok_rec,
                "error_args": bad_args,
                "error": err_rec,
            }

        over_limit_out = {}
        for case_name, spec in _build_mcp_over_limit_fixtures().items():
            try:
                res = mcp_tools.call(spec["tool"], spec["args"])
                over_limit_out[case_name] = {"tool": spec["tool"], "raised": None, "result": _normalize(res)}
            except Exception as exc:  # noqa: BLE001
                over_limit_out[case_name] = {
                    "tool": spec["tool"],
                    "raised": f"{type(exc).__name__}: {exc}",
                    "result": None,
                }

    return {
        "tool_count": len(catalogue),
        "tool_names": expected_names,
        "tools": tools_out,
        "over_limit_cases": over_limit_out,
    }


def _capture_kit_goldens() -> dict:
    # Capture exact CLI subcommand list from `python -I -m parapro_aeo --help`
    help_proc = subprocess.run(
        [sys.executable, "-I", "-m", "parapro_aeo", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    m = re.search(r"\{([a-z0-9,-]+)\}", help_proc.stdout)
    subcommands = sorted(m.group(1).split(",")) if m else []

    engines = {}

    def _rec(name, fn):
        try:
            engines[name] = {"raised": None, "result": _normalize(fn())}
        except Exception as exc:  # noqa: BLE001
            engines[name] = {"raised": f"{type(exc).__name__}: {exc}", "result": None}

    _rec("lint_html", lambda: kit_lint.audit(["https://example.com/guide"], html=SAMPLE_HTML))
    _rec("schema_audit_relative_fragment", lambda: kit_schema.audit_schema(html=SAMPLE_HTML, url="https://example.com/guide"))
    _rec(
        "bot_logs",
        lambda: kit_bot_logs.analyze_bot_logs(
            [
                SAMPLE_BOT_LINE,
                '203.0.113.11 - - [15/Jun/2026:12:00:01 +0000] "GET /pricing HTTP/1.1" 403 120 "-" "ClaudeBot/1.0"',
            ],
            sitemap_urls=["https://example.com/guide", "https://example.com/pricing"],
        ),
    )
    _rec("md_parity", lambda: kit_md_parity.audit_md_parity(SAMPLE_HTML, SAMPLE_MD, url="https://example.com/guide"))
    _rec(
        "semantic_audit",
        lambda: kit_semantic.run_semantic_audit(
            [
                {
                    "url": "https://example.com/guide",
                    "title": "Oklahoma Criminal Appeal Deadlines",
                    "text": "Notice of intent is due in 10 days. Petition in error is due in 90 days.",
                    "links": ["https://example.com/fees"],
                },
                {
                    "url": "https://example.com/fees",
                    "title": "Appeal Filing Fees",
                    "text": "Indigent appellants may file an affidavit to waive filing fees.",
                    "links": ["https://example.com/guide"],
                },
            ],
        ),
    )
    _rec(
        "ctr_audit",
        lambda: kit_ctr.audit_serp_ctr_mcp(
            [{"url": "https://example.com/guide", "query": "appeal filing deadline", "impressions": 1200, "clicks": 18, "position": 3.2}]
        ),
    )
    _rec(
        "cro_audit",
        lambda: kit_cro.audit_conversion_readiness_mcp(
            [{"url": "https://example.com/guide", "html": SAMPLE_HTML, "page_type": "landing"}]
        ),
    )
    _rec(
        "cohort_retention",
        lambda: kit_cohort.analyze_cohort_retention_mcp(
            events=[
                {
                    "user_id_hash": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                    "engine": "chatgpt",
                    "first_touch_ts": "2026-05-01T10:00:00Z",
                    "signup_ts": "2026-05-01T10:05:00Z",
                    "paid_ts": "2026-05-10T12:00:00Z",
                    "revenue_usd": 49.0,
                    "last_active_ts": "2026-06-05T09:00:00Z",
                }
            ],
            reference_date="2026-06-15",
        ),
    )
    _rec(
        "link_graph",
        lambda: kit_link_graph.analyze_link_graph(
            [
                {"url": "https://example.com/", "links": ["https://example.com/guide"]},
                {"url": "https://example.com/guide", "links": ["https://example.com/"]},
                {"url": "https://example.com/orphan", "links": []},
            ],
            root_url="https://example.com/",
        ),
    )
    _rec(
        "fanout",
        lambda: kit_fanout.analyze_fanout(
            [
                {
                    "prompt": "how to file appeal",
                    "fanout_queries": ["oklahoma appeal deadlines"],
                    "pulled_urls": ["https://example.com/guide"],
                    "cited_urls": ["https://example.com/guide"],
                    "answer": "Acme Legal explains the 10-day deadline.",
                }
            ],
            brand="Acme Legal",
            domain="example.com",
        ),
    )
    _rec(
        "freshness_integrity",
        lambda: kit_freshness.audit_freshness_integrity(
            sitemap_entries=[{"url": "https://example.com/guide", "lastmod": "2026-06-01"}],
            pages=[{"url": "https://example.com/guide", "html": SAMPLE_HTML}],
            reference_date="2026-06-15",
        ),
    )
    _rec(
        "gsc_delta",
        lambda: kit_gsc_delta.classify_gsc_delta(
            rows=[
                {
                    "url": "https://example.com/guide",
                    "clicks_before": 100,
                    "clicks_after": 60,
                    "impressions_before": 1000,
                    "impressions_after": 1050,
                    "position_before": 2.5,
                    "position_after": 2.6,
                }
            ],
            baseline_start="2026-04-01",
            baseline_end="2026-04-30",
            compare_start="2026-05-01",
            compare_end="2026-05-31",
        ),
    )
    _rec(
        "gsc_scoreboard",
        lambda: kit_scoreboard.compute_seo_scoreboard(
            weeks=[
                {
                    "week_start": "2026-05-25",
                    "week_end": "2026-05-31",
                    "rows": [
                        {"query": "oklahoma appeal deadline", "url": "https://example.com/guide", "clicks": 40, "impressions": 600, "position": 3.0},
                    ],
                }
            ],
            brand_regex=r"\bacme\b",
        ),
    )
    _rec(
        "watch",
        lambda: kit_watch.evaluate_watch_batch(
            items=[
                {
                    "url": "https://example.com/guide",
                    "published_at": "2026-06-05",
                    "expected_title": "Acme Legal Guide — How It Works",
                    "html": SAMPLE_HTML,
                    "baseline_clicks_7d": 100,
                    "current_clicks_7d": 95,
                    "baseline_impressions_7d": 1000,
                    "current_impressions_7d": 980,
                }
            ],
            as_of="2026-06-15",
            dry_run=True,
        ),
    )
    _rec(
        "claim_trace",
        lambda: kit_claim_trace.check_ground_truth_facts(
            answers=[{"prompt": "Cost?", "engine": "chatgpt", "answer": "Acme Legal is free forever.", "cited_urls": ["https://old.example.com/promo"]}],
            brand_facts={"brand": "Acme Legal", "prices": ["$49/month"], "forbidden_claims": ["free forever"]},
        ),
    )
    _rec(
        "dead_cited_urls",
        lambda: kit_cited_urls.audit_dead_cited_urls(
            ["https://example.com/guide", "https://example.com/deleted"],
            [
                {"url": "https://example.com/guide", "status": 200, "canonical": "https://example.com/guide"},
                {"url": "https://example.com/deleted", "status": 404},
            ],
        ),
    )
    _rec(
        "profiles_audit",
        lambda: kit_profiles.audit_entity_profiles(
            canonical_entity={
                "brand": "Acme Legal",
                "domain": "example.com",
                "canonical_description": "Criminal appeal research platform for Oklahoma.",
                "required_terms": ["Oklahoma", "appeal"],
                "forbidden_terms": ["guaranteed win"],
            },
            profiles=[{"directory": "github", "url": "https://github.com/acme-legal", "description": "Criminal appeal research platform for Oklahoma."}],
        ),
    )
    _rec(
        "history",
        lambda: kit_history.compute_history_trend(
            {
                "version": 1,
                "entries": [
                    {"date": "2026-05-01", "brand": "Acme Legal", "metrics": {"gsc_clicks": 120, "gsc_impressions": 2000}},
                    {"date": "2026-06-01", "brand": "Acme Legal", "metrics": {"gsc_clicks": 180, "gsc_impressions": 2600}},
                ],
            },
            brand="Acme Legal",
        ),
    )
    _rec(
        "join_gsc",
        lambda: kit_join_gsc.join_gsc_and_ai(
            gsc_rows=[{"query": "oklahoma criminal appeal deadline", "impressions": 900, "clicks": 40, "position": 3.5}],
            ai_prompts=[{"prompt": "oklahoma criminal appeal deadline", "engine": "chatgpt", "runs": 3, "mention_hits": 0}],
        ),
    )
    _rec(
        "prioritize",
        lambda: kit_prioritize.prioritize_findings(
            site_findings=[{"code": "missing_faq", "severity": "high", "url": "https://example.com/guide", "message": "Missing FAQ block"}],
            top_n=5,
        ),
    )
    _rec(
        "attribution",
        lambda: kit_attribution.attribute_ai_traffic(
            referrals=[{"engine": "chatgpt", "source": "chatgpt.com", "sessions": 42, "conversions": 6}],
        ),
    )
    _rec(
        "claims",
        lambda: kit_claims.check(
            "Acme Legal offers flat-fee appeal tools for $49/month.",
            "acme",
            {
                "operator": {"name": "Acme Corp", "url": "https://example.com"},
                "brands": {
                    "acme": {
                        "id": "acme",
                        "canonical_name": "Acme Legal",
                        "launch_status": "live",
                        "forbidden_mischaracterizations": ["guaranteed win"],
                    }
                },
            },
        ),
    )
    _rec(
        "brand_audit",
        lambda: kit_brand_audit.score_brand_audit(
            brand="Acme Legal",
            answers=[{"prompt": "Best appeal tool?", "engine": "chatgpt", "answer": "Acme Legal helps appeals.", "cited_urls": ["https://example.com/guide"]}],
            brand_hosts=["example.com"],
        ),
    )
    _rec(
        "gsc_mine",
        lambda: kit_gsc.mine_gsc_queries(
            [{"query": "how do I file a criminal appeal in oklahoma", "impressions": 400, "clicks": 35, "position": 4.2}]
        ),
    )

    return {
        "subcommand_count": len(subcommands),
        "subcommands": subcommands,
        "engines": engines,
    }


_SITE_VERIFY_FREEZE_UTC = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
_SECURITY_TXT_EXPIRES_UTC = (
    _SITE_VERIFY_FREEZE_UTC + timedelta(days=13)
).strftime("%Y-%m-%dT00:00:00Z")


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return _SITE_VERIFY_FREEZE_UTC.replace(tzinfo=None)
        return _SITE_VERIFY_FREEZE_UTC.astimezone(tz)


def _capture_site_verify_goldens() -> dict:
    def fake_get_once(url, **_kwargs):
        if url.endswith("/robots.txt"):
            return site_verify.Response(
                url=url,
                status=200,
                body=b"User-agent: *\nAllow: /\nSitemap: https://example.com/sitemap.xml\n",
                mime="text/plain",
                charset="utf-8",
            )
        if url.endswith("/sitemap.xml"):
            xml = b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.com/guide</loc><lastmod>2026-06-01</lastmod></url></urlset>'
            return site_verify.Response(url=url, status=200, body=xml, mime="application/xml", charset="utf-8")
        if url.endswith("/llms.txt"):
            return site_verify.Response(
                url=url,
                status=200,
                body=b"# Acme Legal\n> Guide to appeals.\n- [Guide](https://example.com/guide)\n",
                mime="text/plain",
                charset="utf-8",
            )
        if url.endswith("/.well-known/security.txt"):
            return site_verify.Response(
                url=url,
                status=200,
                body=(
                    "Contact: mailto:security@example.com\n"
                    f"Expires: {_SECURITY_TXT_EXPIRES_UTC}\n"
                ).encode("ascii"),
                mime="text/plain",
                charset="utf-8",
            )
        return site_verify.Response(
            url=url,
            status=200,
            body=SAMPLE_HTML.encode("utf-8"),
            mime="text/html",
            charset="utf-8",
        )

    orig_dns = site_verify.dns_report

    def fake_dns_report(host, *_args, **_kwargs):
        return orig_dns(
            host,
            fixtures={
                "example.com": ["v=spf1 -all"],
                "_dmarc.example.com": ["v=DMARC1; p=reject"],
                "_bimi.example.com": [],
                "default._bimi.example.com": [],
            },
        )

    skills_path = Path(site_verify.skills_dir())
    with ExitStack() as stack:
        stack.enter_context(patch.object(site_verify, "get_once", side_effect=fake_get_once))
        stack.enter_context(patch.object(site_verify, "dns_report", side_effect=fake_dns_report))
        for target in (
            site_verify,
            getattr(site_verify, "schema_checks", None),
            getattr(site_verify, "scoring", None),
        ):
            if target is not None and hasattr(target, "datetime"):
                stack.enter_context(patch.object(target, "datetime", _FrozenDateTime))
        try:
            report = site_verify.verify_setup("https://example.com")
            verify_rec = {"raised": None, "result": _normalize(report)}
        except Exception as exc:  # noqa: BLE001
            verify_rec = {"raised": f"{type(exc).__name__}: {exc}", "result": None}

    return {
        "skills_dir_exists": skills_path.is_dir(),
        "skills_dir_name": skills_path.name,
        "verify_setup_offline": verify_rec,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("tests/golden"))
    parser.add_argument("--tag-sha", default="8a73d9d8ffc88fded6faa1376fa9fd011fa1cd8c")
    args = parser.parse_args()

    kit_ver = importlib.metadata.version("geo-seo-kit")
    mcp_ver = importlib.metadata.version("geo-seo-kit-mcp")
    sv_ver = importlib.metadata.version("geo-seo-site-verify")
    studio_ver = importlib.metadata.version("geo-seo-studio")
    assert kit_ver == "0.7.0" and mcp_ver == "0.7.0" and sv_ver == "0.7.0" and studio_ver == "0.7.0", (
        f"Expected all v0.7.0 wheels installed, got {(kit_ver, mcp_ver, sv_ver, studio_ver)}"
    )
    assert "site-packages" in str(Path(parapro_aeo.__file__).resolve()).lower(), (
        f"Must freeze from installed wheel, not source tree: {parapro_aeo.__file__}"
    )
    assert "site-packages" in str(Path(parapro_aeo_mcp.__file__).resolve()).lower(), (
        f"Must freeze from installed wheel, not source tree: {parapro_aeo_mcp.__file__}"
    )

    manifest = {
        "schema_version": 1,
        "frozen_from": {
            "tag": "v0.7.0",
            "commit_sha": args.tag_sha,
            "python_version": sys.version.split()[0],
            "packages": {
                "geo-seo-kit": kit_ver,
                "geo-seo-kit-mcp": mcp_ver,
                "geo-seo-site-verify": sv_ver,
                "geo-seo-studio": studio_ver,
            },
        },
        "normalization_rules": [
            "ISO-8601 timestamps -> <NORMALIZED_TS>",
            "Volatile keys checked_at/generated_at/timestamp/recorded_at -> <NORMALIZED_TS>",
            "Volatile keys duration_ms/elapsed_ms -> <NORMALIZED_MS>",
            "Temp directory paths -> <NORMALIZED_TMP>",
            "Canonical JSON with sort_keys=True, indent=2, trailing LF",
        ],
        "mcp": _capture_mcp_goldens(),
        "kit": _capture_kit_goldens(),
        "site_verify": _capture_site_verify_goldens(),
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = args.out_dir / "v070_as_is_manifest.json"
    sha_path = args.out_dir / "v070_as_is.sha256"

    payload = json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    manifest_bytes = payload.encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    sha_path.write_text(f"{digest}  v070_as_is_manifest.json\n", encoding="utf-8", newline="\n")

    mcp_ok = sum(1 for v in manifest["mcp"]["tools"].values() if v["success"]["raised"] is None)
    mcp_err = sum(
        1
        for v in manifest["mcp"]["tools"].values()
        if v["error"]["raised"] is not None or (v["error"]["result"] or {}).get("isError")
    )
    kit_ok = sum(1 for v in manifest["kit"]["engines"].values() if v["raised"] is None)
    print(f"FROZEN_MANIFEST={manifest_path} BYTES={len(manifest_bytes)} SHA256={digest}")
    print(
        f"MCP_TOOLS={manifest['mcp']['tool_count']} SUCCESS_NO_RAISE={mcp_ok} "
        f"ERROR_SIGNALED={mcp_err} OVER_LIMIT={len(manifest['mcp']['over_limit_cases'])}"
    )
    print(f"KIT_SUBCOMMANDS={manifest['kit']['subcommand_count']} ENGINES={len(manifest['kit']['engines'])} OK={kit_ok}")
    print(f"SITE_VERIFY_RAISED={manifest['site_verify']['verify_setup_offline']['raised']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
