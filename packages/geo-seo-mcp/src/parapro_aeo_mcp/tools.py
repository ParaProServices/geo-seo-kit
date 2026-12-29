"""Tool catalogue and argument validation shared by both wire formats."""

import math
import re
from typing import Any

from parapro_aeo import (
    backlink_gap,
    bing_ai,
    buyer_panel,
    cohort_retention,
    credibility_audit,
    cro_audit,
    ctr_audit,
    fanout,
    freshness_integrity,
    gsc_genai,
    profiles_audit,
    render_audit,
    template_uniqueness,
)
from parapro_aeo.bounded import (
    brand,
    citations,
    claims,
    content,
    gsc_delta,
    history,
    join,
    links,
    logs,
    markup,
    monitoring,
    priorities,
    queries,
    surfaces,
    traffic,
)
from parapro_aeo.common import DEFAULT_DEADLINE_S

from . import network, schemas
from .semantic_audit import audit_semantic_clusters

MAX_LOG_LINES = 5_000
MAX_HTML_CHARS = 1_000_000


def handle_lint_html(**arguments):
    return content.lint_html(max_html_chars=MAX_HTML_CHARS, **arguments)


def handle_audit_render(
    *,
    html: str,
    pricing_html: str | None = None,
    pricing_md: str | None = None,
    llms_txt: str | None = None,
    jsonld: str | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return render_audit.audit_render(
        html=html, pricing_html=pricing_html, pricing_md=pricing_md,
        llms_txt=llms_txt, jsonld=jsonld, timeout_seconds=timeout_seconds,
    )


def handle_lint_url(**arguments):
    return content.lint_url(fetch=network.fetch, max_html_chars=MAX_HTML_CHARS, **arguments)


def handle_check_brand_claims(**arguments):
    return content.check_brand_claims(**arguments)


def handle_audit_llm_accuracy(**arguments):
    return content.audit_llm_accuracy(**arguments)


def handle_check_source_freshness(**arguments):
    return content.check_source_freshness(fetch=network.fetch, **arguments)


def handle_score_brand_audit(**arguments):
    return brand.score_brand_audit(**arguments)


def handle_mine_gsc_queries(**arguments):
    return queries.mine_gsc_queries(**arguments)


def handle_analyze_bot_logs(**arguments):
    return logs.analyze_bot_logs(max_lines=MAX_LOG_LINES, **arguments)


def handle_attribute_ai_traffic(**arguments):
    return traffic.attribute_ai_traffic(**arguments)


def handle_analyze_link_graph(**arguments):
    return links.analyze_link_graph(**arguments)


def handle_join_gsc_ai(**arguments):
    return join.join_gsc_ai(**arguments)


def handle_diff_brand_audits(**arguments):
    return brand.diff_brand_audits(**arguments)


def handle_prioritize_findings(**arguments):
    return priorities.prioritize_findings(**arguments)


def handle_check_md_parity(**arguments):
    return markup.check_md_parity(**arguments)


def handle_audit_schema(**arguments):
    return markup.audit_schema(**arguments)


def handle_analyze_fanout(**arguments):
    return fanout.analyze_fanout(compact=True, **arguments)


def handle_audit_freshness_integrity(**arguments):
    return freshness_integrity.audit_freshness_integrity(**arguments)


def handle_classify_gsc_delta(**arguments):
    return gsc_delta.classify_gsc_delta(**arguments)


def handle_trace_wrong_claims(**arguments):
    return claims.trace_wrong_claims_mcp(**arguments)


def handle_compare_surfaces(**arguments):
    return surfaces.compare_surfaces_mcp(**arguments)


def handle_audit_dead_cited_urls(**arguments):
    return citations.audit_dead_cited_urls_mcp(**arguments)


def handle_audit_entity_profiles(**arguments):
    return profiles_audit.audit_entity_profiles(max_identifiers=profiles_audit.MAX_IDENTIFIERS, **arguments)


def handle_evaluate_publish_watch(**arguments):
    return monitoring.evaluate_publish_watch(**arguments)


def handle_compute_seo_scoreboard(**arguments):
    return monitoring.compute_seo_scoreboard(**arguments)


def handle_summarize_visibility_history(**arguments):
    return history.summarize_visibility_history(**arguments)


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
        "mention_consistent_across_runs": {"type": "boolean"},
        "link_consistent_across_runs": {"type": "boolean"},
        "sample_size": {"type": "integer", "minimum": 1},
        "low_sample_size": {"type": "boolean"},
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


def handle_analyze_backlink_gap(
    *,
    own_csv: str,
    competitors: list[dict[str, Any]],
    own_domain: str | None = None,
    min_competitors: int = 1,
    top: int = 50,
    exclude_domains: list[str] | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return backlink_gap.analyze_backlink_gap_mcp(
        own_csv=own_csv,
        competitors=competitors,
        own_domain=own_domain,
        min_competitors=min_competitors,
        top=top,
        exclude_domains=exclude_domains,
        timeout_seconds=timeout_seconds,
    )


def handle_analyze_bing_ai(
    *,
    queries_csv: str | None = None,
    pages_csv: str | None = None,
    citations_csv: str | None = None,
    topics_csv: str | None = None,
    column_map: list[dict[str, str]] | None = None,
    citation_share_unit: str | None = None,
    date_format: str = "%Y-%m-%d",
    top: int = 50,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return bing_ai.analyze_bing_ai_mcp(
        queries_csv=queries_csv,
        pages_csv=pages_csv,
        citations_csv=citations_csv,
        topics_csv=topics_csv,
        column_map=column_map,
        citation_share_unit=citation_share_unit,
        date_format=date_format,
        top=top,
        timeout_seconds=timeout_seconds,
    )


def handle_analyze_gsc_genai(
    *,
    genai: list[dict[str, Any]],
    organic: list[dict[str, Any]] | None = None,
    bing_pages_csv: str | None = None,
    query_groups_csv: str | None = None,
    sites_json: str | None = None,
    column_map: list[dict[str, str]] | None = None,
    max_clicks: int = 0,
    date_format: str = "%Y-%m-%d",
    top: int = 50,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return gsc_genai.analyze_gsc_genai_mcp(
        genai=genai,
        organic=organic,
        bing_pages_csv=bing_pages_csv,
        query_groups_csv=query_groups_csv,
        sites_json=sites_json,
        column_map=column_map,
        max_clicks=max_clicks,
        date_format=date_format,
        top=top,
        timeout_seconds=timeout_seconds,
    )


def handle_analyze_template_uniqueness(
    *,
    pages: list[dict[str, Any]],
    threshold: float = template_uniqueness.DEFAULT_THRESHOLD,
    shingle_size: int = template_uniqueness.DEFAULT_SHINGLE_SIZE,
    seed: int = template_uniqueness.DEFAULT_SEED,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return template_uniqueness.analyze_template_uniqueness_mcp(
        pages=pages,
        threshold=threshold,
        shingle_size=shingle_size,
        seed=seed,
        timeout_seconds=timeout_seconds,
    )


def handle_analyze_cohort_retention(
    *, events: list[dict[str, Any]], reference_date: str, timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return cohort_retention.analyze_cohort_retention_mcp(
        events=events, reference_date=reference_date, timeout_seconds=timeout_seconds,
    )


def handle_audit_buyer_panel(
    *,
    mode: str,
    panel: dict[str, Any] | None = None,
    prior_panel: dict[str, Any] | None = None,
    answers: list[dict[str, Any]] | None = None,
    baseline: dict[str, Any] | None = None,
    current: dict[str, Any] | None = None,
    shipped: list[dict[str, Any]] | None = None,
    min_competitor_answers: int = 2,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return buyer_panel.audit_buyer_panel_mcp(
        mode=mode,
        panel=panel,
        prior_panel=prior_panel,
        answers=answers,
        baseline=baseline,
        current=current,
        shipped=shipped,
        min_competitor_answers=min_competitor_answers,
        timeout_seconds=timeout_seconds,
    )


def handle_audit_web_credibility(
    *,
    pages: list[dict[str, Any]],
    default_page_type: str | None = None,
    crawl_status: dict[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    return credibility_audit.audit_web_credibility_mcp(
        pages=pages,
        default_page_type=default_page_type,
        crawl_status=crawl_status,
        timeout_seconds=timeout_seconds,
    )


TOOLS = {
    buyer_panel.MCP_BUYER_PANEL_TOOL_NAME: (
        "Validate dual-cohort buyer panels, score answers with 5-label loss taxonomy and action cards, or diff recursive reruns with z-test significance offline.",
        schemas.MCP_AUDIT_BUYER_PANEL_INPUT_SCHEMA,
        handle_audit_buyer_panel,
    ),
    credibility_audit.MCP_CREDIBILITY_AUDIT_TOOL_NAME: (
        "Score supplied static HTML for contact proof, citations, editorial policies, disclosures and accessibility.",
        schemas.MCP_AUDIT_WEB_CREDIBILITY_INPUT_SCHEMA,
        handle_audit_web_credibility,
    ),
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
    backlink_gap.MCP_BACKLINK_GAP_TOOL_NAME: (
        "Analyze offline Bing Webmaster Tools competitor backlink-gap CSV exports to find referring domains linking to rivals but not your site.",
        schemas.MCP_ANALYZE_BACKLINK_GAP_INPUT_SCHEMA,
        handle_analyze_backlink_gap,
    ),
    "aeo_audit_render": (
        "Check raw server HTML for hidden answers and compare pricing across supplied pages, Markdown, llms.txt and JSON-LD offline.",
        schemas.MCP_AUDIT_RENDER_INPUT_SCHEMA,
        handle_audit_render,
    ),
    bing_ai.MCP_BING_AI_TOOL_NAME: (
        "Normalize offline Bing Webmaster Tools AI Performance CSV exports: grounding queries, cited pages, citations over time and Topics Portfolio.",
        schemas.MCP_ANALYZE_BING_AI_INPUT_SCHEMA,
        handle_analyze_bing_ai,
    ),
    gsc_genai.MCP_GSC_GENAI_TOOL_NAME: (
        "Analyze offline Search Console generative AI data and join AI citations with organic clicks to separate cited-but-unclicked pages from uncited pages.",
        schemas.MCP_ANALYZE_GSC_GENAI_INPUT_SCHEMA,
        handle_analyze_gsc_genai,
    ),
    template_uniqueness.MCP_TEMPLATE_UNIQUENESS_TOOL_NAME: (
        "Compare supplied landing pages offline and flag near-duplicate city, topic or other template pages by exact shingle similarity. A flag shows repeated wording, not proof of thin content.",
        schemas.MCP_ANALYZE_TEMPLATE_UNIQUENESS_INPUT_SCHEMA,
        handle_analyze_template_uniqueness,
    ),
    "aeo_lint_html": (
        "Check supplied HTML offline for SSR text, BLUF answers, JSON-LD, robots, risky claims, and optional llms.txt brand steering.",
        obj({"html": string(MAX_HTML_CHARS), "canonical_url": URL, "llms_txt": string()}, "html"),
        handle_lint_html,
    ),
    "aeo_lint_url": (
        "Read a public HTTPS page subject to robots.txt and run HTML checks.",
        obj({"url": URL}, "url"),
        handle_lint_url,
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
        handle_check_brand_claims,
    ),
    "aeo_audit_llm_accuracy": (
        "Flag affirmative false claims, legal risks and missing or unlisted citations offline.",
        obj({"answer": string(), "rules": RULES}, "answer", "rules"),
        handle_audit_llm_accuracy,
    ),
    "aeo_check_source_freshness": (
        "Read one public HTTPS source. Compare normalized SHA-256 and headers with a prior snapshot.",
        obj({"url": URL, "prior": PRIOR}, "url"),
        handle_check_source_freshness,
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
        handle_score_brand_audit,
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
                "custom_substring": string(200),
            },
            "rows",
        ),
        handle_mine_gsc_queries,
    ),
    "aeo_analyze_bot_logs": (
        "Analyze Combined or JSONL server logs offline for 2026 AI crawlers, silent blocks, spoofed Chrome/58 or disguised-browser UAs, optional offline CIDR ip_ranges verification, RFC 9421 Signature-Agent Web Bot Auth, clean-room query fan-out session bundling, Cloudflare AI categories, explicit Accept: text/markdown vs */* wildcard breakdown, and optional sitemap AI bot coverage diff.",
        obj(
            {
                "lines": {**array({"type": "string", "maxLength": 16_384}, max_items=MAX_LOG_LINES), "minItems": 1},
                "sitemap_urls": array(string(2048), max_items=5000),
                "sitemap_xml": string(),
                "ip_ranges": {"type": "object", "minProperties": 1},
                "bundle_sessions_ms": {"type": "integer", "minimum": 0, "maximum": 60_000},
            },
            "lines",
        ),
        handle_analyze_bot_logs,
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
                            "role": string(100),
                            "discovery_critical": {"type": "boolean"},
                            "hits": {"type": "integer", "minimum": 0},
                            "status_2xx": {"type": "integer", "minimum": 0},
                            "status_3xx": {"type": "integer", "minimum": 0},
                            "status_4xx": {"type": "integer", "minimum": 0},
                            "status_5xx": {"type": "integer", "minimum": 0},
                            "blocked_hits": {"type": "integer", "minimum": 0},
                            "blocked_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "explicit_markdown_requests": {"type": "integer", "minimum": 0},
                            "explicit_markdown_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "wildcard_accept_requests": {"type": "integer", "minimum": 0},
                            "wildcard_only_requests": {"type": "integer", "minimum": 0},
                            "other_accept_requests": {"type": "integer", "minimum": 0},
                            "missing_accept_requests": {"type": "integer", "minimum": 0},
                            "accept_breakdown": {"type": "object"},
                            "unique_ips": {"type": "integer", "minimum": 0},
                            "top_asns": array({"type": "object"}, max_items=50),
                            "top_paths": array({"type": "object"}, max_items=50),
                        },
                        "bot",
                    ),
                    max_items=100,
                ),
                "citation_rates": array(
                    obj(
                        {
                            "engine": string(100),
                            "runs": {"type": "integer", "minimum": 0},
                            "mention_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "recommended_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "first_pick_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "avg_position": {"type": ["number", "null"], "minimum": 1},
                            "link_rate_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "drift_runs": {"type": "integer", "minimum": 0},
                            "avg_boilerplate_overlap_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                        },
                        "engine",
                    ),
                    max_items=250,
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
        handle_attribute_ai_traffic,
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
        handle_analyze_link_graph,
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
        handle_join_gsc_ai,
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
        handle_diff_brand_audits,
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
                                "fix": string(1000),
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
                                "position": {"type": ["number", "null"], "minimum": 0},
                                "matched_prompt": {"type": ["string", "null"], "maxLength": 1000},
                                "similarity": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                                "ai_mention_rate_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                                "ai_link_rate_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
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
        handle_prioritize_findings,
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
                    "header_mode": {"type": "string", "pattern": "^(complete|partial)$"},
                },
                "html",
                "markdown",
            ),
            "minProperties": 1,
        },
        handle_check_md_parity,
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
        handle_audit_schema,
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
        handle_analyze_fanout,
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
        handle_audit_freshness_integrity,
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
        handle_classify_gsc_delta,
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
        handle_trace_wrong_claims,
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
        handle_compare_surfaces,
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
        handle_audit_dead_cited_urls,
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
        handle_audit_entity_profiles,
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
        handle_evaluate_publish_watch,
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
        handle_compute_seo_scoreboard,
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
        handle_summarize_visibility_history,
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
                "openWorldHint": handler in (handle_lint_url, handle_check_source_freshness),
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


_JSON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
    "integer": int,
    "number": (int, float),
}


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
    kind = schema["type"]
    names = [kind] if isinstance(kind, str) else kind
    allowed = tuple(
        t
        for n in names
        for t in (_JSON_TYPES[n] if isinstance(_JSON_TYPES[n], tuple) else (_JSON_TYPES[n],))
    )
    if type(value) not in allowed:
        raise ValueError(f"Invalid type for {path}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        _validate_number(value, schema, names, path)
    elif isinstance(value, (dict, list)):
        _validate_container(value, schema, path)
    elif isinstance(value, str):
        _validate_string(value, schema, path)


def _validate_string(value, schema, path):
    if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 1_000_000):
        raise ValueError(f"Invalid string for {path}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"Invalid enum value for {path}")
    pattern = schema.get("pattern")
    if pattern is not None:
        matched = (
            re.fullmatch(pattern[1:-1], value)
            if pattern.startswith("^") and pattern.endswith("$")
            else re.search(pattern, value)
        )
        if not matched:
            raise ValueError(f"Invalid string for {path}")


def _validate_number(value, schema, names, path):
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


def _validate_container(value, schema, path):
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


def call(name, arguments):
    _, schema, handler = TOOLS[name]
    validate(arguments, schema)
    return handler(**arguments)
