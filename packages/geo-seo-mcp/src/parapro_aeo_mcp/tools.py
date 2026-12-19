"""Tool catalogue and argument validation shared by both wire formats."""

import hashlib
import math
import re

from typing import Any

from parapro_aeo import cohort_retention, cro_audit, ctr_audit
from parapro_aeo.common import DEFAULT_DEADLINE_S

from . import network, schemas
from .ai_search_upgrades import (
    audit_dead_cited_urls_mcp,
    audit_entity_profiles_mcp,
    compare_surfaces_mcp,
    trace_wrong_claims_mcp,
)
from .analysis import Page, audit_llm_accuracy, check_brand_claims, lint_html, normalize
from .audits import (
    analyze_bot_logs,
    analyze_link_graph,
    attribute_ai_traffic,
    diff_brand_audits,
    join_gsc_ai,
    mine_gsc_queries,
    prioritize_findings,
    score_brand_audit,
)
from .fanout import analyze_fanout
from .freshness_integrity import audit_freshness_integrity
from .gsc_delta import classify_gsc_delta
from .history import summarize_visibility_history
from .parity_schema import audit_schema, check_md_parity
from .semantic_audit import audit_semantic_clusters
from .watch_scoreboard import compute_seo_scoreboard, evaluate_publish_watch


def lint_url(url):
    response, robots = network.fetch(url)
    if response.media not in {"text/html", "application/xhtml+xml"}:
        raise ValueError("Expected HTML")
    report = lint_html(response.text(), response.url, response.headers)
    if robots.get("status") in ("unavailable", "unrecognized"):
        report["issues"].append("robots_txt_unavailable")
    if any(status == "disallowed" for status in robots.get("ai_crawlers", {}).values()):
        report["issues"].append("ai_crawler_blocked")
    report["ok"] = not report["issues"]
    return {**report, "url": response.url, "robots_txt": robots}


def check_source_freshness(url, prior=None):
    if prior is not None and prior.get("url", url) != url:
        raise ValueError("Prior snapshot belongs to a different URL")
    response, robots = network.fetch(url)
    if response.media in {"text/html", "application/xhtml+xml"}:
        data = Page(response.text()).visible.encode()
        mode = "visible-html"
    elif response.media.startswith("text/") or response.media in {
        "application/json",
        "application/xml",
    }:
        data = normalize(response.text()).encode()
        mode = "text"
    elif response.media == "application/pdf":
        data = response.body
        if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
            raise ValueError("Incomplete PDF")
        mode = "binary-pdf"
    else:
        raise ValueError("Unsupported media type")
    if not data:
        raise ValueError("Source contains no extractable content")
    snapshot = {
        "url": url,
        "final_url": response.url,
        "normalization": mode,
        "sha256": hashlib.sha256(data).hexdigest(),
        "etag": response.headers.get("etag"),
        "last_modified": response.headers.get("last-modified"),
    }
    diff = {
        key: {"before": value, "after": snapshot[key]}
        for key, value in (prior or {}).items()
        if value != snapshot[key]
    }
    return {
        "snapshot": snapshot,
        "changed": bool(diff) if prior else None,
        "content_changed": ("sha256" in diff) if prior else None,
        "headers_changed": bool(set(diff) & {"etag", "last_modified"}) if prior else None,
        "diff": diff,
        "robots_txt": robots,
    }


def obj(properties, *required):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def string(limit=1_000_000):
    return {"type": "string", "minLength": 1, "maxLength": limit, "pattern": r"\S"}


def array(items, max_items=64):
    return {"type": "array", "items": items, "maxItems": max_items}


_SCOREBOARD_QUERY_ROW = {
    "type": "object",
    "minProperties": 1,
    "properties": {
        "query": {"type": "string", "maxLength": 500},
        "url": {"type": "string", "maxLength": 2048},
        "page": {"type": "string", "maxLength": 2048},
        "keys": array({"type": "string", "maxLength": 2048}, max_items=16),
    },
    "additionalProperties": True,
}
_SCOREBOARD_AI_QUERY_ROW = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "maxLength": 500},
        "url": {"type": "string", "maxLength": 2048},
        "page": {"type": "string", "maxLength": 2048},
        "keys": array({"type": "string", "maxLength": 2048}, max_items=16),
    },
    "additionalProperties": True,
}
_SCOREBOARD_PAGE_ROW = {
    "type": "object",
    "minProperties": 1,
    "properties": {
        "url": {"type": "string", "maxLength": 2048},
        "page": {"type": "string", "maxLength": 2048},
        "query": {"type": "string", "maxLength": 500},
        "keys": array({"type": "string", "maxLength": 2048}, max_items=16),
    },
    "additionalProperties": True,
}


_BRANDED_CLASSIFICATION_SCHEMA = {
    "type": ["string", "null"],
    "minLength": 1,
    "maxLength": 32,
    "pattern": r"^\s*(?:[Bb][Rr][Aa][Nn][Dd][Ee][Dd]|[Nn][Oo][Nn][ _-]+[Bb][Rr][Aa][Nn][Dd][Ee][Dd])\s*$",
}
_SEARCH_TYPE_SCHEMA = {
    "type": ["string", "null"],
    "minLength": 1,
    "maxLength": 32,
    "pattern": r"^(web|webMultimodal|image|video|news|discover|googleNews)$",
}
_HIST_COUNT = {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000}
_HIST_PCT = {"type": "number", "minimum": 0, "maximum": 100}
_HIST_USD = {"type": "number", "minimum": 0, "maximum": 1_000_000_000_000_000}


URL = {**string(4096), "pattern": r"^https://[^/\s?#]+(?:[/?#][^\s]*)?$"}
TERMS = array(string(200))
FACTS = obj(
    {
        "canonical_name": string(200),
        "launch_status": {**string(64), "description": "Use prelaunch or live."},
        "forbidden_mischaracterizations": TERMS,
    },
    "canonical_name",
    "launch_status",
)
RULES = {
    **obj(
        {
            "forbidden_claims": TERMS,
            "required_claims": TERMS,
            "legal_risks": TERMS,
            "require_citation": {"type": "boolean"},
            "sources": array(URL),
        }
    ),
    "minProperties": 1,
}
HEADER = {"type": ["string", "null"], "maxLength": 65536}
PRIOR = obj(
    {
        "url": URL,
        "final_url": URL,
        "normalization": string(32),
        "sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "etag": HEADER,
        "last_modified": HEADER,
    },
    "sha256",
)
CONSENSUS_ROW = obj(
    {
        "prompt": string(1000),
        "engine": string(100),
        "branded": {"type": "boolean"},
        "runs": {"type": "integer", "minimum": 1},
        "mention_hits": {"type": "integer", "minimum": 0},
        "mention_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
        "recommended_hits": {"type": "integer", "minimum": 0},
        "recommended_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
        "first_pick_hits": {"type": "integer", "minimum": 0},
        "first_pick_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
        "avg_position": {"type": ["number", "null"], "minimum": 1},
        "link_hits": {"type": "integer", "minimum": 0},
        "link_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
        "consistent_across_runs": {"type": "boolean"},
        "cited_urls": array(string(4096), max_items=500),
    },
    "prompt",
)

def handle_audit_serp_ctr(
    *,
    rows: list[dict[str, Any]],
    pages: list[dict[str, Any]] | None = None,
    transition_kind: str | None = None,
    pre_window_end: str | None = None,
    post_window_start: str | None = None,
    min_impressions: int = ctr_audit.DEFAULT_MIN_IMPRESSIONS,
    max_position: float = ctr_audit.DEFAULT_MAX_POSITION,
    deficit_ratio: float = ctr_audit.DEFAULT_DEFICIT_RATIO,
    min_missed_clicks: float = ctr_audit.DEFAULT_MIN_MISSED_CLICKS,
    include_snippet_issues: bool = ctr_audit.DEFAULT_INCLUDE_SNIPPET_ISSUES,
    limit: int = ctr_audit.DEFAULT_LIMIT,
    offset: int = ctr_audit.DEFAULT_OFFSET,
    summary_only: bool = False,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return ctr_audit.audit_serp_ctr_mcp(
        rows=rows, pages=pages, min_impressions=min_impressions,
        transition_kind=transition_kind, pre_window_end=pre_window_end, post_window_start=post_window_start,
        max_position=max_position, deficit_ratio=deficit_ratio,
        min_missed_clicks=min_missed_clicks, include_snippet_issues=include_snippet_issues,
        limit=limit, offset=offset, summary_only=summary_only, timeout_seconds=timeout_seconds,
    )


def handle_audit_conversion_readiness(
    *,
    pages: list[dict[str, Any]],
    default_page_type: str = "landing",
    opening_dom_max_chars: int = cro_audit.DEFAULT_OPENING_DOM_MAX_CHARS,
    max_form_fields: int = cro_audit.DEFAULT_MAX_FORM_FIELDS,
    crawl_status: dict[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return cro_audit.audit_conversion_readiness_mcp(
        pages=pages, default_page_type=default_page_type,
        opening_dom_max_chars=opening_dom_max_chars, max_form_fields=max_form_fields,
        crawl_status=crawl_status, timeout_seconds=timeout_seconds,
    )


def handle_analyze_cohort_retention(
    *, events: list[dict[str, Any]], reference_date: str, timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return cohort_retention.analyze_cohort_retention_mcp(
        events=events, reference_date=reference_date, timeout_seconds=timeout_seconds,
    )


TOOLS = {
    "aeo_audit_serp_ctr": (
        "Estimate missed clicks and check snippet widths from supplied GSC rows and optional pages.",
        schemas.MCP_AUDIT_SERP_CTR_INPUT_SCHEMA,
        handle_audit_serp_ctr,
    ),
    "aeo_audit_conversion_readiness": (
        "Check supplied static HTML for visible calls to action and conversion obstacles.",
        schemas.MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA,
        handle_audit_conversion_readiness,
    ),
    "aeo_analyze_cohort_retention": (
        "Measure conversion, revenue per user and D7/D30 retention by acquisition engine.",
        schemas.MCP_ANALYZE_COHORT_RETENTION_INPUT_SCHEMA,
        handle_analyze_cohort_retention,
    ),
    "aeo_lint_html": (
        "Check supplied HTML offline for SSR text, BLUF answers, JSON-LD, robots, risky claims, and optional llms.txt brand steering.",
        obj({"html": string(), "canonical_url": URL, "llms_txt": string()}, "html"),
        lint_html,
    ),
    "aeo_lint_url": (
        "Read a public HTTPS page subject to robots.txt and run HTML checks.",
        obj({"url": URL}, "url"),
        lint_url,
    ),
    "aeo_check_brand_claims": (
        "Compare one brand's HTML, plain text or parsed JSON-LD against facts and literal phrases.",
        obj(
            {
                "content": {
                    "anyOf": [
                        string(),
                        {"type": "object", "minProperties": 1},
                        {**array({"type": "object"}), "minItems": 1},
                    ]
                },
                "facts": FACTS,
            },
            "content",
            "facts",
        ),
        check_brand_claims,
    ),
    "aeo_audit_llm_accuracy": (
        "Flag affirmative false claims, legal risks and missing or unlisted citations offline.",
        obj({"answer": string(), "rules": RULES}, "answer", "rules"),
        audit_llm_accuracy,
    ),
    "aeo_check_source_freshness": (
        "Read one public HTTPS source. Compare normalized SHA-256 and headers with a prior snapshot.",
        obj({"url": URL, "prior": PRIOR}, "url"),
        check_source_freshness,
    ),
    "aeo_score_brand_audit": (
        "Score multi-run LLM brand answers offline for mention/recommendation/first-pick consensus, unbranded vs branded separation, open questions, pricing/fact drift, and offending cited URLs.",
        obj(
            {
                "brand": string(200),
                "answers": {
                    **array(
                        obj(
                            {
                                "prompt": string(1000),
                                "engine": string(100),
                                "answer": {"type": "string", "maxLength": 100_000},
                                "cited_urls": array(URL, max_items=100),
                                "branded": {"type": "boolean"},
                            },
                            "prompt",
                        ),
                        max_items=250,
                    ),
                    "minItems": 1,
                },
                "brand_hosts": array(string(255)),
                "canonical_boilerplate": string(1000),
                "expected_prices": array(string(64)),
                "forbidden_claims": TERMS,
                "competitors": array(
                    {
                        "anyOf": [
                            string(200),
                            {"type": "object", "minProperties": 1},
                        ]
                    },
                    max_items=64,
                ),
                "brand_aliases": array(string(200), max_items=64),
                "brand_facts": {"type": "object", "minProperties": 1},
            },
            "brand",
            "answers",
        ),
        score_brand_audit,
    ),
    "aeo_mine_gsc_queries": (
        "Filter exported Google Search Console query rows offline with conversational (7+ words) and question-prefix regexes.",
        obj(
            {
                "rows": {
                    **array(
                        obj(
                            {
                                "query": string(500),
                                "clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "position": {"type": "number", "minimum": 0},
                            },
                            "query",
                        ),
                        max_items=5000,
                    ),
                    "minItems": 1,
                },
                "custom_regex": string(200),
            },
            "rows",
        ),
        mine_gsc_queries,
    ),
    "aeo_analyze_bot_logs": (
        "Analyze Combined or JSONL server logs offline for 2026 AI crawlers, silent blocks, spoofed Chrome/58 or disguised-browser UAs, optional offline CIDR ip_ranges verification, RFC 9421 Signature-Agent Web Bot Auth, clean-room query fan-out session bundling, Cloudflare AI categories, explicit Accept: text/markdown vs */* wildcard breakdown, and optional sitemap AI bot coverage diff.",
        obj(
            {
                "lines": {**array({"type": "string", "maxLength": 16_384}, max_items=5000), "minItems": 1},
                "sitemap_urls": array(string(2048), max_items=5000),
                "sitemap_xml": string(),
                "ip_ranges": {"type": "object", "minProperties": 1},
                "bundle_sessions_ms": {"type": "integer", "minimum": 0, "maximum": 60_000},
            },
            "lines",
        ),
        analyze_bot_logs,
    ),
    "aeo_attribute_ai_traffic": (
        "Join AI-referred visits/leads/revenue with optional bot hit counts, citation rates, and self-reported dark-traffic survey reconciliation offline.",
        obj(
            {
                "referrals": {
                    **array(
                        {
                            **obj(
                                {
                                    "engine": string(100),
                                    "ai_referrer_engine": string(100),
                                    "source": string(200),
                                    "utm_source": string(200),
                                    "visits": {"type": "integer", "minimum": 0},
                                    "sessions": {"type": "integer", "minimum": 0},
                                    "leads": {"type": "integer", "minimum": 0},
                                    "signups": {"type": "integer", "minimum": 0},
                                    "conversions": {"type": "integer", "minimum": 0},
                                    "purchases": {"type": "integer", "minimum": 0},
                                    "revenue_usd": {"type": "number"},
                                    "revenue": {"type": "number"},
                                    "amount_usd": {"type": "number"},
                                    "referrer": string(2048),
                                    "$referrer": string(2048),
                                    "landing_url": string(2048),
                                    "landing_path": string(2048),
                                    "landing_page": string(2048),
                                    "ai_referrer_landing_path": string(2048),
                                    "page_url": string(2048),
                                    "url": string(2048),
                                    "path": string(2048),
                                    "query": string(2048),
                                    "googsrc": string(64),
                                    "event": string(100),
                                    "event_name": string(100),
                                }
                            ),
                            "minProperties": 1,
                        },
                        max_items=500,
                    ),
                    "minItems": 1,
                },
                "bot_counts": array(
                    obj(
                        {
                            "bot": string(100),
                            "hits": {"type": "integer", "minimum": 0},
                            "blocked_hits": {"type": "integer", "minimum": 0},
                        },
                        "bot",
                    ),
                    max_items=100,
                ),
                "citation_rates": array(
                    obj(
                        {
                            "engine": string(100),
                            "mention_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "link_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                        },
                        "engine",
                    ),
                    max_items=50,
                ),
                "self_reported": array(
                    {
                        **obj(
                            {
                                "engine": string(100),
                                "self_reported_source": string(200),
                                "discovery_source": string(200),
                                "source": string(200),
                                "signups": {"type": "integer", "minimum": 0},
                                "conversions": {"type": "integer", "minimum": 0},
                                "purchases": {"type": "integer", "minimum": 0},
                                "count": {"type": "integer", "minimum": 0},
                                "revenue_usd": {"type": "number", "minimum": 0},
                                "revenue": {"type": "number", "minimum": 0},
                                "amount_usd": {"type": "number", "minimum": 0},
                                "technical_source": string(100),
                                "last_touch_source": string(100),
                                "ga_source": string(100),
                                "utm_source": string(100),
                                "googsrc": string(64),
                                "landing_url": string(2048),
                                "landing_path": string(2048),
                                "landing_page": string(2048),
                                "page_url": string(2048),
                                "url": string(2048),
                                "path": string(2048),
                                "query": string(2048),
                                "referrer": string(2048),
                            }
                        ),
                        "minProperties": 1,
                    },
                    max_items=500,
                ),
            },
            "referrals",
        ),
        attribute_ai_traffic,
    ),
    "aeo_analyze_link_graph": (
        "Compute internal link-graph click depth, orphan pages, PageRank equity, and internal-link recommendations offline.",
        obj(
            {
                "pages": {
                    **array(
                        obj(
                            {
                                "url": string(2048),
                                "links": array(string(2048), max_items=500),
                            },
                            "url",
                        ),
                        max_items=500,
                    ),
                    "minItems": 1,
                },
                "root_url": string(2048),
                "sitemap_urls": array(string(2048), max_items=500),
            },
            "pages",
        ),
        analyze_link_graph,
    ),
    "aeo_join_gsc_ai": (
        "Join Google Search Console query rows with AI prompt consensus offline to surface AI blindspots.",
        obj(
            {
                "gsc_rows": {
                    **array(
                        obj(
                            {
                                "query": string(500),
                                "clicks": {"type": "integer", "minimum": 0},
                                "impressions": {"type": "integer", "minimum": 0},
                                "position": {"type": "number", "minimum": 0},
                            },
                            "query",
                        ),
                        max_items=5000,
                    ),
                    "minItems": 1,
                },
                "ai_prompts": {
                    **array(CONSENSUS_ROW, max_items=500),
                    "minItems": 1,
                },
                "min_similarity": {"type": "number", "minimum": 0, "maximum": 1},
            },
            "gsc_rows",
            "ai_prompts",
        ),
        join_gsc_ai,
    ),
    "aeo_diff_brand_audits": (
        "Compare baseline vs current multi-run brand-audit prompt consensus offline to verify lift vs run-to-run noise.",
        obj(
            {
                "brand": string(200),
                "baseline_prompts": {
                    **array(CONSENSUS_ROW, max_items=500),
                    "minItems": 1,
                },
                "current_prompts": {
                    **array(CONSENSUS_ROW, max_items=500),
                    "minItems": 1,
                },
                "min_delta_pct": {"type": "number", "exclusiveMinimum": 0, "maximum": 100},
            },
            "baseline_prompts",
            "current_prompts",
        ),
        diff_brand_audits,
    ),
    "aeo_prioritize_findings": (
        "Rank site-verifier findings, link-graph orphans, GSC blindspots, and zero-mention prompts into a Top-N action queue offline.",
        {
            **obj(
                {
                    "site_findings": array(
                        obj(
                            {
                                "code": string(128),
                                "severity": string(32),
                                "url": string(2048),
                                "message": string(1000),
                            },
                            "code",
                        ),
                        max_items=500,
                    ),
                    "orphan_urls": array(string(2048), max_items=500),
                    "gsc_blindspots": array(
                        obj(
                            {
                                "query": string(500),
                                "impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "gap_reason": string(128),
                            },
                            "query",
                        ),
                        max_items=500,
                    ),
                    "zero_mention_prompts": array(string(1000), max_items=200),
                    "top_n": {"type": "integer", "minimum": 1, "maximum": 50},
                }
            ),
            "minProperties": 1,
        },
        prioritize_findings,
    ),
    "aeo_check_md_parity": (
        "Audit HTML <-> Markdown heading/word parity, Vary: Accept, RFC 8288 Link, X-Robots-Tag, x-markdown-tokens, Content-Signal/Usage, and cookie bypass offline.",
        {
            **obj(
                {
                    "html": string(),
                    "markdown": string(),
                    "canonical_url": URL,
                    "html_headers": {"type": "object"},
                    "md_headers": {"type": "object"},
                    "cookie_probe_headers": {"type": "object"},
                    "max_word_drift_pct": {"type": "number", "exclusiveMinimum": 0},
                    "token_tolerance_pct": {"type": "number", "exclusiveMinimum": 0},
                },
                "html",
                "markdown",
            ),
            "minProperties": 1,
        },
        check_md_parity,
    ),
    "aeo_audit_schema": (
        "Audit Schema.org JSON-LD syntax, required/recommended fields, @id graph integrity (duplicates, dangling refs, cycles), and noindex leakage offline.",
        {
            **obj(
                {
                    "html": string(),
                    "jsonld": {
                        "anyOf": [
                            string(),
                            {"type": "object", "minProperties": 1},
                            {**array({"type": "object"}), "minItems": 1},
                        ]
                    },
                    "canonical_url": URL,
                    "x_robots_tag": string(1000),
                    "noindex_urls": array(URL, max_items=500),
                }
            ),
            "minProperties": 1,
        },
        audit_schema,
    ),
    "aeo_analyze_fanout": (
        "Analyze exported AI search query fan-out traces (ChatGPT SSE, OpenAI Responses, Gemini Grounding, Claude Web Search, or normalized JSON) offline for query frequency, modifiers, pulled-vs-cited funnel conversion, competitor queries, and Rob Hallam brand visibility buckets.",
        obj(
            {
                "traces": {
                    "anyOf": [
                        {"type": "object", "minProperties": 1},
                        {**array({"type": "object", "minProperties": 1}, max_items=200), "minItems": 1},
                    ]
                },
                "brand": string(200),
                "domain": string(255),
                "aliases": array(string(200), max_items=32),
            },
            "traces",
        ),
        analyze_fanout,
    ),
    "aeo_audit_freshness_integrity": (
        "Audit QRG Section 9.4 (Dec 10, 2026) freshness integrity offline across sitemap <lastmod> and page JSON-LD datePublished/dateModified (uniform build dates, future dates, inverted dates, >30-day mismatch).",
        {
            **obj(
                {
                    "sitemap_xml": string(),
                    "sitemap_entries": {
                        **array(
                            obj(
                                {
                                    "url": string(2048),
                                    "lastmod": {"type": "string", "maxLength": 64},
                                },
                                "url",
                            ),
                            max_items=5000,
                        ),
                        "minItems": 1,
                    },
                    "pages": {
                        **array(
                            obj(
                                {
                                    "url": string(2048),
                                    "html": string(),
                                    "jsonld": {
                                        "anyOf": [
                                            string(),
                                            {"type": "object", "minProperties": 1},
                                            {**array({"type": "object"}), "minItems": 1},
                                        ]
                                    },
                                    "datePublished": string(64),
                                    "dateModified": string(64),
                                    "sitemap_lastmod": string(64),
                                },
                                "url",
                            ),
                            max_items=500,
                        ),
                        "minItems": 1,
                    },
                    "reference_date": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                    "mismatch_threshold_days": {"type": "integer", "minimum": 0, "maximum": 3650},
                }
            ),
            "minProperties": 1,
        },
        audit_freshness_integrity,
    ),
    "aeo_classify_gsc_delta": (
        "Classify Google Search Console Compare Pages click deltas offline (scope=overall or scope=generativeAi with strict position-leak rejection and dimensionless AI share) into POSITION, DEMAND, CTR_AIO, GAIN, FLAT, or MIXED buckets with Google Search Status Dashboard rollout timeline overlay.",
        {
            **obj(
                {
                    "rows": {
                        **array(
                            obj(
                                {
                                    "url": string(2048),
                                    "clicks_before": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "clicks_after": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "impressions_before": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "impressions_after": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "position_before": {"type": ["number", "null"], "minimum": 0, "maximum": 10_000},
                                    "position_after": {"type": ["number", "null"], "minimum": 0, "maximum": 10_000},
                                    "position": {"type": ["number", "null"], "minimum": 0, "maximum": 10_000},
                                    "branded_classification": _BRANDED_CLASSIFICATION_SCHEMA,
                                    "brandedClassification": _BRANDED_CLASSIFICATION_SCHEMA,
                                },
                                "url",
                                "clicks_before",
                                "clicks_after",
                                "impressions_before",
                                "impressions_after",
                            ),
                            max_items=5000,
                        ),
                        "minItems": 1,
                    },
                    "csv_text": string(),
                    "baseline_start": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                    "baseline_end": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                    "compare_start": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                    "compare_end": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                    "top_n": {"type": "integer", "minimum": 1, "maximum": 500},
                    "incidents": array({"type": "object", "minProperties": 1}, max_items=200),
                    "scope": {**string(32), "pattern": r"^(overall|generativeAi)$"},
                    "ai_totals_before": {
                        **obj(
                            {
                                "clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "position": {"type": ["number", "null"]},
                            }
                        ),
                        "minProperties": 1,
                    },
                    "ai_totals_after": {
                        **obj(
                            {
                                "clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "position": {"type": ["number", "null"]},
                            }
                        ),
                        "minProperties": 1,
                    },
                    "site_totals_before": {
                        **obj(
                            {
                                "clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                            }
                        ),
                        "minProperties": 1,
                    },
                    "site_totals_after": {
                        **obj(
                            {
                                "clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                            }
                        ),
                        "minProperties": 1,
                    },
                    "branded_classification": _BRANDED_CLASSIFICATION_SCHEMA,
                    "brandedClassification": _BRANDED_CLASSIFICATION_SCHEMA,
                    "search_type": _SEARCH_TYPE_SCHEMA,
                    "searchType": _SEARCH_TYPE_SCHEMA,
                }
            ),
            "minProperties": 1,
        },
        classify_gsc_delta,
    ),
    "aeo_trace_wrong_claims": (
        "Check LLM answers against canonical brand_facts and trace observed wrong claims back to the offline cited_pages that seeded them.",
        obj(
            {
                "brand_facts": {"type": "object", "minProperties": 1},
                "answers": {
                    **array(
                        obj(
                            {
                                "prompt": string(1000),
                                "engine": string(100),
                                "answer": {"type": "string", "maxLength": 100_000},
                                "cited_urls": array(string(4096), max_items=100),
                                "branded": {"type": "boolean"},
                            },
                            "prompt",
                        ),
                        max_items=250,
                    ),
                    "minItems": 1,
                },
                "wrong_claims": {
                    **array({"type": "object", "minProperties": 1}, max_items=500),
                    "minItems": 1,
                },
                "cited_pages": {
                    "anyOf": [
                        {"type": "object", "minProperties": 1},
                        {**array({"type": "object", "minProperties": 1}, max_items=200), "minItems": 1},
                    ]
                },
            },
            "brand_facts",
        ),
        trace_wrong_claims_mcp,
    ),
    "aeo_compare_surfaces": (
        "Compare automated API brand-audit snapshots against signed-in consumer-app or fanout snapshots offline on matching prompts.",
        obj(
            {
                "api_snapshot": {
                    "anyOf": [
                        {"type": "object", "minProperties": 1},
                        {**array({"type": "object", "minProperties": 1}, max_items=500), "minItems": 1},
                    ]
                },
                "app_snapshot": {
                    "anyOf": [
                        {"type": "object", "minProperties": 1},
                        {**array({"type": "object", "minProperties": 1}, max_items=500), "minItems": 1},
                    ]
                },
                "brand": string(200),
                "brand_hosts": array(string(255), max_items=64),
                "brand_aliases": array(string(200), max_items=64),
                "competitors": array(
                    {
                        "anyOf": [
                            string(200),
                            {"type": "object", "minProperties": 1},
                        ]
                    },
                    max_items=64,
                ),
            },
            "api_snapshot",
            "app_snapshot",
        ),
        compare_surfaces_mcp,
    ),
    "aeo_audit_dead_cited_urls": (
        "Audit AI-cited URLs offline against crawl_pages for 404/410/5xx dead links, 401/403/429 blocks, noindex directives, robots.txt blocks, canonical mismatches, and redirect chains.",
        obj(
            {
                "cited_urls": {
                    "anyOf": [
                        {"type": "object", "minProperties": 1},
                        {
                            **array(
                                {
                                    "anyOf": [
                                        string(4096),
                                        {"type": "object", "minProperties": 1},
                                    ]
                                },
                                max_items=500,
                            ),
                            "minItems": 1,
                        },
                    ]
                },
                "crawl_pages": {
                    "anyOf": [
                        {"type": "object", "minProperties": 1},
                        {**array({"type": "object", "minProperties": 1}, max_items=500), "minItems": 1},
                    ]
                },
                "domains": array(string(255), max_items=64),
            },
            "cited_urls",
            "crawl_pages",
        ),
        audit_dead_cited_urls_mcp,
    ),
    "aeo_audit_entity_profiles": (
        "Audit external directory and social entity profiles offline against canonical brand specifications for consistency, drift, forbidden terms, and namesake confusion.",
        obj(
            {
                "canonical_entity": obj(
                    {
                        "brand": string(200),
                        "domain": string(255),
                        "canonical_description": string(2000),
                        "required_terms": array(string(200), max_items=64),
                        "forbidden_terms": array(string(200), max_items=64),
                        "namesake_confusion_terms": array(string(200), max_items=64),
                        "identifiers": {
                            "anyOf": [
                                {"type": "object", "minProperties": 1},
                                array(string(200), max_items=64),
                            ]
                        },
                    },
                    "brand",
                ),
                "profiles": {
                    **array(
                        {
                            **obj(
                                {
                                    "platform": string(100),
                                    "url": string(2048),
                                    "title": {"type": "string", "maxLength": 2000},
                                    "description": {"type": "string", "maxLength": 10_000},
                                    "text": {"type": "string", "maxLength": 200_000},
                                    "html": {"type": "string", "maxLength": 500_000},
                                    "website": {"type": "string", "maxLength": 2048},
                                    "links": array(string(2048), max_items=200),
                                    "status_code": {"type": ["integer", "null"], "minimum": 0, "maximum": 599},
                                    "error": {"type": ["string", "null"], "maxLength": 1000},
                                    "reachable": {"type": "boolean"},
                                }
                            ),
                            "minProperties": 1,
                        },
                        max_items=100,
                    ),
                    "minItems": 1,
                },
            },
            "canonical_entity",
            "profiles",
        ),
        audit_entity_profiles_mcp,
    ),
    "aeo_evaluate_publish_watch": (
        "Evaluate post-publish HTML health (title, meta description, canonical, JSON-LD, ignoring SVG titles) and overall + generativeAi traffic regressions offline with strict GSC 3-day lag waiting_for_data and confirmed-zero rollback alerts.",
        obj(
            {
                "items": {
                    **array(
                        obj(
                            {
                                "url": string(2048),
                                "shipped_at": string(64),
                                "published_at": string(64),
                                "published_date": string(64),
                                "expected_title": string(1000),
                                "expected_title_substring": string(1000),
                                "expected_canonical": string(2048),
                                "html": {"type": "string", "maxLength": 250_000},
                                "status_code": {"type": ["integer", "null"], "minimum": 0, "maximum": 599},
                                "window_days": {"type": "integer", "minimum": 1, "maximum": 365},
                                "gsc_lag_days": {"type": "integer", "minimum": 0, "maximum": 30},
                                "window_complete": {"type": "boolean"},
                                "baseline_clicks_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "current_clicks_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "baseline_impr_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "current_impr_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "baseline_impressions_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "current_impressions_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "gsc_error": {"type": ["string", "boolean", "null"], "maxLength": 1000},
                                "baseline_ai_clicks_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "current_ai_clicks_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "baseline_ai_impr_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "current_ai_impr_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "baseline_ai_impressions_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "current_ai_impressions_7d": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                "ai_gsc_error": {"type": ["string", "boolean", "null"], "maxLength": 1000},
                            },
                            "url",
                        ),
                        max_items=500,
                    ),
                    "minItems": 1,
                },
                "drop_threshold_pct": {"type": "number", "exclusiveMinimum": 0, "maximum": 100},
                "window_days": {"type": "integer", "minimum": 1, "maximum": 365},
                "gsc_lag_days": {"type": "integer", "minimum": 0, "maximum": 30},
                "as_of": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                "min_baseline_clicks": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
                "min_baseline_impressions": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000_000_000},
            },
            "items",
        ),
        evaluate_publish_watch,
    ),
    "aeo_compute_seo_scoreboard": (
        "Compute offline multi-week non-brand linear growth curves, generativeAi search scoreboards (with AI_DATA_START 2026-05-18, position-leak data_error guard, dimensionless AI share, partial_window/stale flags), and unified 4-track + tracks_ai views.",
        obj(
            {
                "weeks": {
                    **array(
                        {
                            **obj(
                                {
                                    "week_start": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                    "week_end": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                    "start_date": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                    "end_date": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                    "start": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                    "end": {**string(32), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                    "queries": {
                                        "anyOf": [
                                            array(_SCOREBOARD_QUERY_ROW, max_items=5000),
                                            {"type": "object"},
                                            {"type": "null"},
                                        ]
                                    },
                                    "rows": {
                                        "anyOf": [
                                            array(_SCOREBOARD_QUERY_ROW, max_items=5000),
                                            {"type": "object"},
                                            {"type": "null"},
                                        ]
                                    },
                                    "brand_clicks": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "brand_impressions": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "non_brand_clicks": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "non_brand_impressions": {"type": ["integer", "null"], "minimum": 0, "maximum": 1_000_000_000_000_000},
                                    "ai_queries": {
                                        "anyOf": [
                                            array(_SCOREBOARD_AI_QUERY_ROW, max_items=5000),
                                            {"type": "null"},
                                        ]
                                    },
                                    "ai_rows": {
                                        "anyOf": [
                                            array(_SCOREBOARD_AI_QUERY_ROW, max_items=5000),
                                            {"type": "null"},
                                        ]
                                    },
                                    "ai_response": {"type": ["object", "null"]},
                                    "ai_totals": {"type": ["object", "null"]},
                                    "site_totals": {"type": ["object", "null"]},
                                    "ai_error": {"type": ["string", "boolean", "null"], "maxLength": 1000},
                                    "ai_gsc_error": {"type": ["string", "boolean", "null"], "maxLength": 1000},
                                    "partial_window": {"type": "boolean"},
                                    "branded_classification": _BRANDED_CLASSIFICATION_SCHEMA,
                                    "brandedClassification": _BRANDED_CLASSIFICATION_SCHEMA,
                                    "search_type": _SEARCH_TYPE_SCHEMA,
                                    "searchType": _SEARCH_TYPE_SCHEMA,
                                }
                            ),
                            "minProperties": 1,
                        },
                        max_items=260,
                    ),
                    "minItems": 1,
                },
                "brand_regex": string(200),
                "pages": {
                    "anyOf": [
                        array(_SCOREBOARD_PAGE_ROW, max_items=5000),
                        {"type": "object"},
                    ]
                },
                "ai_pages": {
                    "anyOf": [
                        array(_SCOREBOARD_PAGE_ROW, max_items=5000),
                        {"type": "object"},
                    ]
                },
                "t1_regex": string(200),
                "t2_paths": array(string(1024), max_items=200),
                "allowed_hosts": array(string(255), max_items=64),
                "search_type": _SEARCH_TYPE_SCHEMA,
                "branded_classification": _BRANDED_CLASSIFICATION_SCHEMA,
                "brandedClassification": _BRANDED_CLASSIFICATION_SCHEMA,
            },
            "weeks",
        ),
        compute_seo_scoreboard,
    ),
    "aeo_audit_semantic_clusters": (
        "Audit pages offline for semantic cannibalization (TF-IDF/BM25 or single/dual-model vectors), broken cluster internal-link gaps, category/site semantic outliers, H2/sentence-safe fan-out passage coverage with bare-pronoun anaphora warnings, deterministic 2D PCA coordinates, and per-page dispositions.",
        obj(
            {
                "pages": {
                    **array(
                        obj(
                            {
                                "url": string(2048),
                                "title": {"type": "string", "maxLength": 500},
                                "category": {"type": "string", "maxLength": 120},
                                "text": {"type": "string", "maxLength": 100_000},
                                "html": {"type": "string", "maxLength": 100_000},
                                "links": array(string(2048), max_items=500),
                                "target_query": {"type": "string", "maxLength": 500},
                                "fanout_queries": array(string(500), max_items=50),
                            },
                            "url",
                        ),
                        max_items=500,
                    ),
                    "minItems": 1,
                },
                "vectors": {"type": "object", "minProperties": 1},
                "cannibal_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                "link_gap_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                "fanout_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                "include_pca": {"type": "boolean"},
            },
            "pages",
        ),
        audit_semantic_clusters,
    ),
    "aeo_summarize_visibility_history": (
        "Summarize longitudinal visibility snapshots offline across GSC, Bing AI, AI bot logs, brand audits, and attribution: computes sorted series, latest-vs-previous and latest-vs-baseline deltas, retention-cliff coverage (28d ChatGPT, 90d Bing, 16m GSC), and directional status (improving/stable/regressing/baseline_only).",
        obj(
            {
                "brand": string(120),
                "snapshots": {
                    **array(
                        obj(
                            {
                                "date": {**string(10), "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                                "brand": string(120),
                                "gsc": obj(
                                    {
                                        "clicks": _HIST_COUNT,
                                        "impressions": _HIST_COUNT,
                                        "ai_clicks": _HIST_COUNT,
                                        "ai_impressions": _HIST_COUNT,
                                    }
                                ),
                                "bing_ai": obj(
                                    {
                                        "citations": _HIST_COUNT,
                                        "cited_pages": _HIST_COUNT,
                                    }
                                ),
                                "bot_logs": obj(
                                    {
                                        "total_ai_hits": _HIST_COUNT,
                                        "blocked_hits": _HIST_COUNT,
                                        "multi_page_sessions": _HIST_COUNT,
                                    }
                                ),
                                "brand_audit": obj(
                                    {
                                        "mention_rate_pct": _HIST_PCT,
                                        "recommendation_rate_pct": _HIST_PCT,
                                        "first_pick_rate_pct": _HIST_PCT,
                                        "link_rate_pct": _HIST_PCT,
                                    }
                                ),
                                "attribution": obj(
                                    {
                                        "visits": _HIST_COUNT,
                                        "conversions": _HIST_COUNT,
                                        "revenue_usd": _HIST_USD,
                                        "self_reported_conversions": _HIST_COUNT,
                                    }
                                ),
                            },
                            "date",
                        ),
                        max_items=200,
                    ),
                    "minItems": 1,
                },
            },
            "snapshots",
        ),
        summarize_visibility_history,
    ),
}


def catalogue():
    return [
        {
            "name": name,
            "description": description,
            "inputSchema": schema,
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": handler in (lint_url, check_source_freshness),
            },
        }
        for name, (description, schema, handler) in TOOLS.items()
    ]


def _reject_nonfinite_nested(value, path):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Non-finite number for {path}")
    if isinstance(value, dict):
        for k, child in value.items():
            _reject_nonfinite_nested(child, f"{path}.{k}")
    elif isinstance(value, list):
        for child in value:
            _reject_nonfinite_nested(child, path)


def validate(value, schema, path="arguments"):
    """Validate only the JSON Schema keywords used in the catalogue."""
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                validate(value, option, path)
                return
            except ValueError:
                continue
        raise ValueError(f"Invalid {path}")
    types = {
        "object": dict,
        "array": list,
        "string": str,
        "boolean": bool,
        "null": type(None),
        "integer": int,
        "number": (int, float),
    }
    kind = schema["type"]
    names = [kind] if isinstance(kind, str) else kind
    allowed = tuple(
        t
        for n in names
        for t in (types[n] if isinstance(types[n], tuple) else (types[n],))
    )
    if type(value) not in allowed:
        raise ValueError(f"Invalid type for {path}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"Non-finite number for {path}")
        elif "number" in names:
            try:
                fval = float(value)
            except OverflowError as exc:
                raise ValueError(f"Number out of range for {path}") from exc
            if not math.isfinite(fval):
                raise ValueError(f"Non-finite number for {path}")
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"Value below minimum for {path}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise ValueError(f"Value not above exclusiveMinimum for {path}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"Value above maximum for {path}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            raise ValueError(f"Value not below exclusiveMaximum for {path}")
    if isinstance(value, dict):
        if len(value) < schema.get("minProperties", 0):
            raise ValueError(f"Empty {path}")
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"Missing {path}.{key}")
        if "properties" in schema:
            allow_extra = schema.get("additionalProperties", False) is True
            for key, child in value.items():
                if key not in schema["properties"]:
                    if not allow_extra:
                        raise ValueError(f"Unexpected field in {path}")
                    _reject_nonfinite_nested(child, f"{path}.{key}")
                else:
                    validate(child, schema["properties"][key], f"{path}.{key}")
        else:
            _reject_nonfinite_nested(value, path)
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema["maxItems"]:
            raise ValueError(f"Invalid list size for {path}")
        for child in value:
            validate(child, schema["items"], path)
    if isinstance(value, str):
        pattern = schema.get("pattern")
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 1_000_000):
            raise ValueError(f"Invalid string for {path}")
        if pattern is not None:
            matched = (
                re.fullmatch(pattern[1:-1], value)
                if pattern.startswith("^") and pattern.endswith("$")
                else re.search(pattern, value)
            )
            if not matched:
                raise ValueError(f"Invalid string for {path}")


def call(name, arguments):
    _, schema, handler = TOOLS[name]
    validate(arguments, schema)
    return handler(**arguments)
