"""Standalone offline audit helpers for geo-seo-mcp (brand consensus, GSC mining, AI bot logs)."""

import bisect
from datetime import datetime, timezone
import ipaddress
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from urllib.parse import parse_qs, urljoin, urlparse, urlsplit

from .ai_search_upgrades import (
    _build_target_subject_terms,
    _extract_competitor_terms,
    _is_negated_context,
    _normalize_apostrophes,
    check_ground_truth_facts,
    classify_branded_sentiment,
    extract_entity_signals,
    find_claim_match,
    is_attributed_to_other_subject,
    is_branded_prompt,
)

LONG_CONVERSATIONAL_REGEX = r"^\S+(?:\s+\S+){6,}$"
QUESTION_PREFIX_REGEX = r"^(who|what|when|where|why|how|which|can|should|does|is|are)\b"

_LONG_RE = re.compile(LONG_CONVERSATIONAL_REGEX)
_QUESTION_RE = re.compile(QUESTION_PREFIX_REGEX, re.IGNORECASE)
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_PRICE_RE = re.compile(r"\$\s?\d(?:[\d,]*\d)?(?:\.\d{1,2})?")

BOT_PATTERNS = (
    ("OAI-SearchBot", "openai_search", re.compile(r"OAI-SearchBot", re.I)),
    ("OAI-AdsBot", "openai_ads", re.compile(r"OAI-AdsBot", re.I)),
    ("ChatGPT-User", "openai_live_fetch", re.compile(r"ChatGPT-User", re.I)),
    ("GPTBot", "openai_training", re.compile(r"GPTBot", re.I)),
    ("Perplexity-User", "perplexity_live_fetch", re.compile(r"Perplexity-User", re.I)),
    ("PerplexityBot", "perplexity_search", re.compile(r"PerplexityBot", re.I)),
    ("Claude-SearchBot", "anthropic_search", re.compile(r"Claude-SearchBot", re.I)),
    ("Claude-User", "anthropic_live_fetch", re.compile(r"Claude-User", re.I)),
    ("Claude-Code", "anthropic_coding_agent", re.compile(r"Claude-Code|ClaudeCode", re.I)),
    ("Claude-Agent", "anthropic_agent", re.compile(r"Claude-Agent", re.I)),
    ("ClaudeBot", "anthropic_crawler", re.compile(r"ClaudeBot|anthropic-ai", re.I)),
    # Google renamed the NotebookLM fetcher. Its user-triggered fetchers list (checked
    # 2026-12-16) names Google-GeminiNotebook and shows Google-NotebookLM as the "Former
    # agent (supported until August 2026)"; the old token stays so historical logs match.
    # https://developers.google.com/crawling/docs/crawlers-fetchers/google-user-triggered-fetchers
    ("Google-GeminiNotebook", "google_gemini_notebook", re.compile(r"Google-GeminiNotebook", re.I)),
    ("Google-NotebookLM", "google_notebooklm", re.compile(r"Google-NotebookLM", re.I)),
    ("Google-CloudVertexBot", "google_vertex_ai", re.compile(r"Google-CloudVertexBot", re.I)),
    ("Google-Extended", "google_ai", re.compile(r"Google-Extended", re.I)),
    ("GoogleOther", "google_other", re.compile(r"GoogleOther", re.I)),
    ("Googlebot", "google_search", re.compile(r"Googlebot", re.I)),
    ("Bingbot", "bing_search", re.compile(r"bingbot", re.I)),
    ("MSNBot", "bing_legacy_search", re.compile(r"msnbot", re.I)),
    ("Applebot-Extended", "apple_ai", re.compile(r"Applebot-Extended", re.I)),
    ("Applebot", "apple_search", re.compile(r"Applebot(?!-Extended)", re.I)),
    ("GrokAgent", "xai_live_fetch", re.compile(r"GrokAgent|xAI-Bot", re.I)),
    ("GrokBot", "xai_search", re.compile(r"GrokBot", re.I)),
    ("Meta-ExternalFetcher", "meta_live_fetch", re.compile(r"Meta-ExternalFetcher", re.I)),
    ("Meta-ExternalAgent", "meta_ai", re.compile(r"Meta-ExternalAgent", re.I)),
    ("YouBot", "you_search", re.compile(r"YouBot", re.I)),
    ("DuckAssistBot", "duckduckgo_ai", re.compile(r"DuckAssistBot", re.I)),
    ("Amzn-SearchBot", "amazon_search", re.compile(r"Amzn-SearchBot", re.I)),
    ("Amzn-User", "amazon_live_fetch", re.compile(r"Amzn-User", re.I)),
    ("Amazonbot", "amazon_ai", re.compile(r"Amazonbot", re.I)),
    ("DeepSeek", "deepseek_ai", re.compile(r"DeepSeek", re.I)),
    ("ExaSearchBot", "exa_search", re.compile(r"ExaSearchBot", re.I)),
    ("ShapBot", "shap_ai", re.compile(r"ShapBot", re.I)),
    ("Bytespider", "bytedance", re.compile(r"Bytespider", re.I)),
    ("CCBot", "common_crawl", re.compile(r"CCBot", re.I)),
)
DISCOVERY_CRITICAL_BOTS = {
    "OAI-SearchBot",
    "ChatGPT-User",
    "PerplexityBot",
    "Perplexity-User",
    "Claude-SearchBot",
    "Claude-User",
    "Claude-Code",
    "Claude-Agent",
    "ClaudeBot",
    "Google-GeminiNotebook",
    "Google-NotebookLM",
    "Googlebot",
    "Bingbot",
    "Applebot",
    "GrokAgent",
    "GrokBot",
    "Meta-ExternalFetcher",
    "YouBot",
    "DuckAssistBot",
    "Amzn-SearchBot",
    "Amzn-User",
    "ExaSearchBot",
}
LIVE_FETCHER_BOTS = {
    "ChatGPT-User",
    "Perplexity-User",
    "Claude-User",
    "Claude-Code",
    "Claude-Agent",
    "GrokAgent",
    "Meta-ExternalFetcher",
    "Google-GeminiNotebook",
    "Google-NotebookLM",
    "Amzn-User",
    "DuckAssistBot",
}
_VENDOR_BOT_GROUPS = {
    "openai": ("OAI-SearchBot", "OAI-AdsBot", "ChatGPT-User", "GPTBot"),
    "google": (
        "Googlebot",
        "Google-Extended",
        "GoogleOther",
        "Google-GeminiNotebook",
        "Google-NotebookLM",
        "Google-CloudVertexBot",
    ),
    "anthropic": ("ClaudeBot", "Claude-SearchBot", "Claude-User", "Claude-Code", "Claude-Agent"),
    "claude": ("ClaudeBot", "Claude-SearchBot", "Claude-User", "Claude-Code", "Claude-Agent"),
    "perplexity": ("PerplexityBot", "Perplexity-User"),
    "apple": ("Applebot", "Applebot-Extended"),
    "bing": ("Bingbot", "MSNBot"),
    "microsoft": ("Bingbot", "MSNBot"),
    "amazon": ("Amazonbot", "Amzn-SearchBot", "Amzn-User"),
    "meta": ("Meta-ExternalAgent", "Meta-ExternalFetcher"),
    "xai": ("GrokAgent", "GrokBot"),
    "grok": ("GrokAgent", "GrokBot"),
    "duckduckgo": ("DuckAssistBot",),
}
COMBINED_LOG_RE = re.compile(
    r'(?:^(?P<ip>\S+)\s+\S+\s+\S+\s+\[(?P<ts>[^\]]+)\]\s+)?'
    r'"(?P<method>[A-Z]+)\s+(?P<path>\S+)\s+HTTP/[^"]+"\s+(?P<status>\d{3})\s+\S+\s+"[^"]*"\s+"(?P<ua>[^"]*)"'
    r'(?:\s+"(?P<trailing>[^"]*)")?'
)
SPOOFED_CHROME58_RE = re.compile(r"Chrome/58(?:\.\d+|\b)", re.I)
BROWSER_UA_RE = re.compile(r"(?:Mozilla/5\.0|Chrome/|Safari/|Firefox/|Edg/)", re.I)
CF_AI_CATEGORY_RE = re.compile(r"\bai\b", re.I)
BLOCK_STATUSES = {401, 403, 429, 451}


def _tokens(text):
    return set(_WORD_RE.findall(str(text).casefold()))


def _host_matches(url, brand_hosts):
    try:
        host = (urlparse(str(url)).hostname or "").casefold()
    except ValueError:
        return False
    if not host:
        return False
    return any(
        host == h.casefold().lstrip(".") or host.endswith(f".{h.casefold().lstrip('.')}")
        for h in brand_hosts
    )


def _norm_price(value):
    digits = re.sub(r"[^0-9.]", "", str(value))
    if not digits:
        return ""
    if "." in digits:
        whole, frac = digits.split(".", 1)
        whole = whole.lstrip("0") or "0"
        frac = frac.rstrip("0")
        return whole if not frac else f"{whole}.{frac}"
    return digits.lstrip("0") or "0"


def _mention_pattern(brand):
    """Match the brand as a whole word: no letter, digit or underscore may touch either end."""
    return re.compile(r"(?<!\w)" + re.escape(brand.strip().casefold()) + r"(?!\w)")


def _build_unbranded_summary(records):
    total = len(records)
    prompt_count = len({r["prompt"] for r in records})
    if total == 0:
        return {
            "prompt_count": 0,
            "runs": 0,
            "visibility_pct": 0.0,
            "mention_rate_pct": 0.0,
            "recommended_pct": 0.0,
            "first_pick_pct": 0.0,
            "direct_link_pct": 0.0,
            "share_of_voice_pct": 0.0,
            "recommended_share_of_voice_pct": 0.0,
            "by_engine": [],
            "competitor_breakdown": [],
        }

    vis_hits = sum(1 for r in records if r["strict_mentioned"])
    rec_hits = sum(1 for r in records if r["recommended"])
    fp_hits = sum(1 for r in records if r["first_pick"])
    link_hits = sum(1 for r in records if r["linked"])

    total_entity_mentions = 0
    target_entity_mentions = 0
    total_entity_recs = 0
    target_entity_recs = 0

    ent_agg = {}
    for r in records:
        for sig in r["entity_signals"]:
            key = sig["name"]
            if key not in ent_agg:
                ent_agg[key] = {
                    "name": sig["name"],
                    "domain": sig["domain"],
                    "is_target": sig["is_target"],
                    "mention_runs": 0,
                    "recommended_runs": 0,
                    "first_pick_runs": 0,
                    "positions": [],
                }
            if sig["mentioned"]:
                ent_agg[key]["mention_runs"] += 1
                total_entity_mentions += 1
                if sig["is_target"]:
                    target_entity_mentions += 1
                if sig["position"] is not None:
                    ent_agg[key]["positions"].append(sig["position"])
            if sig["recommended"]:
                ent_agg[key]["recommended_runs"] += 1
                total_entity_recs += 1
                if sig["is_target"]:
                    target_entity_recs += 1
            if sig["first_pick"]:
                ent_agg[key]["first_pick_runs"] += 1

    sov_pct = round(100.0 * target_entity_mentions / total_entity_mentions, 1) if total_entity_mentions else 0.0
    rec_sov_pct = round(100.0 * target_entity_recs / total_entity_recs, 1) if total_entity_recs else 0.0

    by_eng = defaultdict(list)
    for r in records:
        by_eng[r["engine"]].append(r)

    by_engine = []
    for eng in sorted(by_eng):
        er = by_eng[eng]
        et = len(er)
        e_vis = round(100.0 * sum(1 for r in er if r["strict_mentioned"]) / et, 1)
        e_rec = round(100.0 * sum(1 for r in er if r["recommended"]) / et, 1)
        e_fp = round(100.0 * sum(1 for r in er if r["first_pick"]) / et, 1)
        e_link = round(100.0 * sum(1 for r in er if r["linked"]) / et, 1)
        e_tot_m = sum(1 for r in er for s in r["entity_signals"] if s["mentioned"])
        e_tgt_m = sum(1 for r in er for s in r["entity_signals"] if s["mentioned"] and s["is_target"])
        e_sov = round(100.0 * e_tgt_m / e_tot_m, 1) if e_tot_m else 0.0
        by_engine.append(
            {
                "engine": eng,
                "runs": et,
                "visibility_pct": e_vis,
                "recommended_pct": e_rec,
                "first_pick_pct": e_fp,
                "direct_link_pct": e_link,
                "share_of_voice_pct": e_sov,
            }
        )

    competitor_breakdown = []
    for info in sorted(
        ent_agg.values(),
        key=lambda x: (-x["recommended_runs"], -x["mention_runs"], not x["is_target"], x["name"].casefold()),
    ):
        pos_list = info["positions"]
        competitor_breakdown.append(
            {
                "name": info["name"],
                "domain": info["domain"],
                "is_target": info["is_target"],
                "mention_runs": info["mention_runs"],
                "mention_rate_pct": round(100.0 * info["mention_runs"] / total, 1),
                "recommended_runs": info["recommended_runs"],
                "recommended_rate_pct": round(100.0 * info["recommended_runs"] / total, 1),
                "first_pick_runs": info["first_pick_runs"],
                "first_pick_rate_pct": round(100.0 * info["first_pick_runs"] / total, 1),
                "avg_position": round(sum(pos_list) / len(pos_list), 2) if pos_list else None,
                "share_of_voice_pct": (
                    round(100.0 * info["mention_runs"] / total_entity_mentions, 1)
                    if total_entity_mentions
                    else 0.0
                ),
            }
        )

    vis_pct = round(100.0 * vis_hits / total, 1)
    return {
        "prompt_count": prompt_count,
        "runs": total,
        "visibility_pct": vis_pct,
        "mention_rate_pct": vis_pct,
        "recommended_pct": round(100.0 * rec_hits / total, 1),
        "first_pick_pct": round(100.0 * fp_hits / total, 1),
        "direct_link_pct": round(100.0 * link_hits / total, 1),
        "share_of_voice_pct": sov_pct,
        "recommended_share_of_voice_pct": rec_sov_pct,
        "by_engine": by_engine,
        "competitor_breakdown": competitor_breakdown,
    }


def _build_branded_summary(records):
    total = len(records)
    prompt_count = len({r["prompt"] for r in records})
    if total == 0:
        return {
            "excluded_from_unbranded_visibility": True,
            "prompt_count": 0,
            "runs": 0,
            "mention_rate_pct": 0.0,
            "recommended_pct": 0.0,
            "direct_link_pct": 0.0,
            "sentiment_breakdown": {"positive": 0, "neutral": 0, "negative": 0},
            "positive_sentiment_pct": 0.0,
            "fact_accuracy_pct": None,
            "drift_runs": 0,
            "wrong_claim_count": 0,
            "by_engine": [],
        }

    sentiment_counts = {"positive": 0, "neutral": 0, "negative": 0}
    for r in records:
        s = r.get("sentiment") or "neutral"
        sentiment_counts[s] = sentiment_counts.get(s, 0) + 1

    drift_runs = sum(1 for r in records if r["has_drift"])
    wrong_claim_count = sum(int(r.get("wrong_claim_count", 0)) for r in records)
    fact_accuracy_pct = round(100.0 * (total - drift_runs) / total, 1)

    by_eng = defaultdict(list)
    for r in records:
        by_eng[r["engine"]].append(r)

    by_engine = []
    for eng in sorted(by_eng):
        er = by_eng[eng]
        et = len(er)
        e_drift = sum(1 for r in er if r["has_drift"])
        e_pos = sum(1 for r in er if r.get("sentiment") == "positive")
        by_engine.append(
            {
                "engine": eng,
                "runs": et,
                "direct_link_pct": round(100.0 * sum(1 for r in er if r["linked"]) / et, 1),
                "fact_accuracy_pct": round(100.0 * (et - e_drift) / et, 1),
                "drift_runs": e_drift,
                "positive_sentiment_pct": round(100.0 * e_pos / et, 1),
            }
        )

    return {
        "excluded_from_unbranded_visibility": True,
        "prompt_count": prompt_count,
        "runs": total,
        "mention_rate_pct": round(100.0 * sum(1 for r in records if r["mentioned"]) / total, 1),
        "recommended_pct": round(100.0 * sum(1 for r in records if r["recommended"]) / total, 1),
        "direct_link_pct": round(100.0 * sum(1 for r in records if r["linked"]) / total, 1),
        "sentiment_breakdown": sentiment_counts,
        "positive_sentiment_pct": round(100.0 * sentiment_counts["positive"] / total, 1),
        "fact_accuracy_pct": fact_accuracy_pct,
        "drift_runs": drift_runs,
        "wrong_claim_count": wrong_claim_count,
        "by_engine": by_engine,
    }


def score_brand_audit(
    brand,
    answers,
    brand_hosts=None,
    canonical_boilerplate=None,
    expected_prices=None,
    forbidden_claims=None,
    competitors=None,
    brand_aliases=None,
    brand_facts=None,
):
    hosts = [h.strip().casefold() for h in (brand_hosts or []) if str(h).strip()]
    aliases = [str(a).strip() for a in (brand_aliases or []) if str(a).strip()]
    comps = list(competitors or [])
    brand_clean = brand.strip()
    if brand_facts:
        if not isinstance(brand_facts, dict):
            raise ValueError("brand_facts must be an object")
        bf_domain = str(brand_facts.get("domain") or "").strip().casefold()
        if bf_domain and bf_domain not in hosts:
            hosts.append(bf_domain)
        raw_bf_hosts = (
            brand_facts.get("brand_hosts") if brand_facts.get("brand_hosts") is not None else brand_facts.get("hosts")
        )
        if raw_bf_hosts is not None:
            if not isinstance(raw_bf_hosts, (list, tuple)) or len(raw_bf_hosts) > 200:
                raise ValueError("brand_facts.hosts must be a list of at most 200 items")
            for h in raw_bf_hosts:
                hc = str(h).strip().casefold()
                if hc and hc not in hosts:
                    hosts.append(hc)
        raw_bf_aliases = brand_facts.get("aliases")
        if raw_bf_aliases is not None:
            if not isinstance(raw_bf_aliases, (list, tuple)) or len(raw_bf_aliases) > 200:
                raise ValueError("brand_facts.aliases must be a list of at most 200 items")
            for a in raw_bf_aliases:
                ac = str(a).strip()
                if ac and ac not in aliases:
                    aliases.append(ac)
        if not comps and brand_facts.get("competitors") is not None:
            raw_bf_comps = brand_facts.get("competitors")
            if not isinstance(raw_bf_comps, (list, tuple)) or len(raw_bf_comps) > 64:
                raise ValueError("brand_facts.competitors must be a list of at most 64 items")
            comps = list(raw_bf_comps)

    brand_re = _mention_pattern(brand_clean) if brand_clean else None
    exp_prices = {_norm_price(p) for p in (expected_prices or []) if _norm_price(p)}
    forbidden = list(forbidden_claims or [])
    use_strict_mention = bool(comps or aliases or brand_facts)
    target_terms = _build_target_subject_terms(brand_clean, hosts=hosts, aliases=aliases)
    competitor_terms = _extract_competitor_terms(comps)

    gt_report = None
    wrong_claims_by_index = defaultdict(list)
    if brand_facts:
        bf_eff = dict(brand_facts)
        if not str(bf_eff.get("brand") or "").strip():
            bf_eff["brand"] = brand_clean
        gt_report = check_ground_truth_facts(answers, bf_eff)
        for wc in gt_report["wrong_claims"]:
            wrong_claims_by_index[int(wc["index"])].append(wc)

    by_engine = defaultdict(list)
    by_prompt = defaultdict(list)
    all_records = []
    unbranded_records = []
    branded_records = []
    unbranded_by_prompt = defaultdict(list)
    offending = defaultdict(lambda: {"count": 0, "reasons": set()})
    findings = []

    for idx, row in enumerate(answers):
        prompt = row["prompt"].strip()
        engine = row.get("engine", "unknown").strip()
        text = row.get("answer", "")
        cited = row.get("cited_urls", [])

        signals = extract_entity_signals(
            text,
            brand=brand_clean,
            brand_hosts=hosts,
            brand_aliases=aliases,
            competitors=comps,
            strict_single_word_case=True,
        )
        target_signal = signals[0]

        mentioned = (
            target_signal["mentioned"]
            if use_strict_mention
            else (bool(brand_re.search(text.casefold())) if brand_re else False)
        )
        recommended = target_signal["recommended"]
        position = target_signal["position"]
        first_pick = target_signal["first_pick"]
        linked = any(_host_matches(u, hosts) for u in cited) if hosts else False
        branded = is_branded_prompt(
            prompt,
            brand=brand_clean,
            brand_hosts=hosts,
            brand_aliases=aliases,
            explicit_branded=row.get("branded"),
        )
        overlap = None
        if canonical_boilerplate:
            bp = " ".join(canonical_boilerplate.split())
            if bp.casefold() in " ".join(text.split()).casefold():
                overlap = 100.0
            else:
                bt = _tokens(bp)
                overlap = round(100.0 * len(bt & _tokens(text)) / len(bt), 1) if bt else 0.0

        norm_text = _normalize_apostrophes(text)
        found_prices = [
            _norm_price(m.group(0))
            for m in _PRICE_RE.finditer(norm_text)
            if not _is_negated_context(norm_text, m.start(), m.end())
            and not is_attributed_to_other_subject(
                norm_text,
                m.start(),
                m.end(),
                target_terms=target_terms,
                competitor_terms=competitor_terms,
            )
        ]
        bad_prices = sorted({p for p in found_prices if p and p not in exp_prices}) if exp_prices else []
        bad_claims = [
            c
            for c in forbidden
            if find_claim_match(
                text,
                c,
                is_regex=False,
                negation_aware=True,
                target_terms=target_terms,
                competitor_terms=competitor_terms,
            )
            is not None
        ]
        cited_clean = [str(u).strip() for u in cited if isinstance(u, str) and str(u).strip()]
        third_party = [u for u in cited_clean if not _host_matches(u, hosts)]

        issues = []
        if bad_prices:
            issues.append(f"unexpected_prices:{','.join('$' + p for p in bad_prices)}")
        if bad_claims:
            issues.append(f"forbidden_claims:{','.join(bad_claims)}")
        row_wrong_claims = wrong_claims_by_index.get(idx, [])
        if row_wrong_claims:
            gt_rule_ids = sorted({str(wc["rule_id"]) for wc in row_wrong_claims})
            issues.append(f"wrong_claims:{','.join(gt_rule_ids)}")
        if issues:
            findings.append(
                {
                    "index": idx,
                    "engine": engine,
                    "prompt": prompt,
                    "issues": issues,
                    "third_party_cited_urls": third_party,
                }
            )
            for u in third_party:
                offending[u]["count"] += 1
                offending[u]["reasons"].update(issues)

        sentiment = classify_branded_sentiment(text, target_signal) if branded else None
        rec = {
            "engine": engine,
            "prompt": prompt,
            "branded": branded,
            "mentioned": mentioned,
            "strict_mentioned": target_signal["mentioned"],
            "recommended": recommended,
            "position": position,
            "first_pick": first_pick,
            "linked": linked,
            "cited_urls": cited_clean,
            "overlap": overlap,
            "has_drift": bool(issues),
            "wrong_claim_count": len(row_wrong_claims),
            "sentiment": sentiment,
            "entity_signals": signals,
        }
        all_records.append(rec)
        by_engine[engine].append(rec)
        by_prompt[(engine, prompt)].append(rec)
        if branded:
            branded_records.append(rec)
        else:
            unbranded_records.append(rec)
            unbranded_by_prompt[prompt].append(rec)

    engine_summary = []
    for engine in sorted(by_engine):
        items = by_engine[engine]
        total = len(items)
        overlaps = [r["overlap"] for r in items if r["overlap"] is not None]
        positions = [r["position"] for r in items if r["position"] is not None]
        engine_summary.append(
            {
                "engine": engine,
                "runs": total,
                "mention_rate_pct": round(100.0 * sum(r["mentioned"] for r in items) / total, 1),
                "recommended_rate_pct": round(100.0 * sum(r["recommended"] for r in items) / total, 1),
                "first_pick_rate_pct": round(100.0 * sum(r["first_pick"] for r in items) / total, 1),
                "avg_position": round(sum(positions) / len(positions), 2) if positions else None,
                "link_rate_pct": round(100.0 * sum(r["linked"] for r in items) / total, 1),
                "drift_runs": sum(r["has_drift"] for r in items),
                "avg_boilerplate_overlap_pct": (
                    round(sum(overlaps) / len(overlaps), 1) if overlaps else None
                ),
            }
        )

    prompt_consensus = []
    for (engine, prompt) in sorted(by_prompt):
        items = by_prompt[(engine, prompt)]
        total = len(items)
        m_hits = sum(r["mentioned"] for r in items)
        rec_hits = sum(r["recommended"] for r in items)
        fp_hits = sum(r["first_pick"] for r in items)
        l_hits = sum(r["linked"] for r in items)
        positions = [r["position"] for r in items if r["position"] is not None]
        prompt_cited_urls = sorted({u for r in items for u in r["cited_urls"]})
        prompt_consensus.append(
            {
                "engine": engine,
                "prompt": prompt,
                "branded": items[0]["branded"],
                "runs": total,
                "mention_hits": m_hits,
                "mention_rate_pct": round(100.0 * m_hits / total, 1),
                "recommended_hits": rec_hits,
                "recommended_rate_pct": round(100.0 * rec_hits / total, 1),
                "first_pick_hits": fp_hits,
                "first_pick_rate_pct": round(100.0 * fp_hits / total, 1),
                "avg_position": round(sum(positions) / len(positions), 2) if positions else None,
                "link_hits": l_hits,
                "link_rate_pct": round(100.0 * l_hits / total, 1),
                "consistent_across_runs": m_hits in (0, total),
                "cited_urls": prompt_cited_urls,
            }
        )

    open_questions = []
    for prompt in sorted(unbranded_by_prompt):
        items = unbranded_by_prompt[prompt]
        total = len(items)
        engines = sorted({r["engine"] for r in items})
        no_rec_runs = sum(1 for r in items if not any(sig["recommended"] for sig in r["entity_signals"]))
        no_rec_pct = round(100.0 * no_rec_runs / total, 1)

        rec_counts_by_entity = defaultdict(int)
        target_rec_runs = 0
        for r in items:
            for sig in r["entity_signals"]:
                if sig["recommended"]:
                    rec_counts_by_entity[sig["name"]] += 1
                    if sig["is_target"]:
                        target_rec_runs += 1

        if rec_counts_by_entity:
            top_brand, top_count = sorted(
                rec_counts_by_entity.items(), key=lambda kv: (-kv[1], kv[0].casefold())
            )[0]
            top_brand_pct = round(100.0 * top_count / total, 1)
        else:
            top_brand = None
            top_brand_pct = 0.0

        reasons = []
        if no_rec_pct >= 50.0:
            reasons.append("no_brand_recommended_gte_50pct")
        if top_brand_pct < 33.3:
            reasons.append("no_single_brand_gte_33_3pct")
        if reasons:
            open_questions.append(
                {
                    "prompt": prompt,
                    "runs": total,
                    "engines": engines,
                    "no_recommendation_runs": no_rec_runs,
                    "no_recommendation_pct": no_rec_pct,
                    "top_recommended_brand": top_brand,
                    "top_recommended_pct": top_brand_pct,
                    "target_brand_recommended_pct": round(100.0 * target_rec_runs / total, 1),
                    "reasons": reasons,
                }
            )
    open_questions.sort(key=lambda q: (-q["no_recommendation_pct"], q["top_recommended_pct"], q["prompt"]))

    total_runs = len(all_records)
    overall_rec_pct = round(100.0 * sum(1 for r in all_records if r["recommended"]) / total_runs, 1) if total_runs else 0.0
    overall_fp_pct = round(100.0 * sum(1 for r in all_records if r["first_pick"]) / total_runs, 1) if total_runs else 0.0

    scored_runs = [
        {
            "index": idx,
            "engine": r["engine"],
            "prompt": r["prompt"],
            "branded": r["branded"],
            "mentioned": r["mentioned"],
            "recommended": r["recommended"],
            "first_pick": r["first_pick"],
            "position": r["position"],
            "linked": r["linked"],
            "cited_urls": list(r["cited_urls"]),
        }
        for idx, r in enumerate(all_records)
    ]

    result = {
        "ok": not findings,
        "brand": brand,
        "total_runs": total_runs,
        "recommended_pct": overall_rec_pct,
        "first_pick_pct": overall_fp_pct,
        "engine_summary": engine_summary,
        "prompt_consensus": prompt_consensus,
        "scored_runs": scored_runs,
        "unbranded_summary": _build_unbranded_summary(unbranded_records),
        "branded_summary": _build_branded_summary(branded_records),
        "open_questions": open_questions,
        "drift_findings": findings,
        "wrong_claims": gt_report["wrong_claims"] if gt_report else [],
        "correction_targets": [
            {"url": u, "drift_citations": info["count"], "reasons": sorted(info["reasons"])}
            for u, info in sorted(offending.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
        ],
    }
    if gt_report is not None:
        result["ground_truth_check"] = gt_report
    return result


_MAX_CUSTOM_REGEX_LEN = 200
_MAX_CUSTOM_REGEX_REPEAT = 50
_MAX_CUSTOM_REGEX_WIDE_QUANTS = 1
_MAX_CUSTOM_REGEX_OPT_QUANTS = 4
_MAX_CUSTOM_REGEX_ALT_GROUPS = 2
_MAX_CUSTOM_REGEX_PIPES = 16
_MAX_CUSTOM_REGEX_BRANCH_PRODUCT = 64
_MAX_CUSTOM_REGEX_WIDE_COMBO = 16
_CUSTOM_BACKREF_RE = re.compile(r"(?<!\\)(?:\\\\)*(?:\\[1-9]|\\g<|\(\?P=)")
_CUSTOM_LOOKAROUND_RE = re.compile(r"(?<!\\)(?:\\\\)*\(\?(?:=|!|<=|<!|\(|#)")


def _parse_regex_quantifier(pattern, pos):
    n = len(pattern)
    if pos >= n:
        return None, pos, False, 0, None
    ch = pattern[pos]
    if ch == "*":
        end = pos + 1
        if end < n and pattern[end] in ("?", "+"):
            end += 1
        return ch, end, True, 0, None
    if ch == "+":
        end = pos + 1
        if end < n and pattern[end] in ("?", "+"):
            end += 1
        return ch, end, True, 1, None
    if ch == "?":
        end = pos + 1
        if end < n and pattern[end] in ("?", "+"):
            end += 1
        return "?", end, False, 0, 1
    if ch == "{":
        m = re.match(r"\{(?:(\d+)(?:,(\d*))?|,(\d*))\}[?+]?", pattern[pos:])
        if m:
            if m.group(3) is not None:
                if m.group(3) == "":
                    # Python re compiles `{,}` as `{0,}` (unbounded wide quantifier).
                    return "{}", pos + m.end(), True, 0, None
                hi = int(m.group(3))
                if hi > _MAX_CUSTOM_REGEX_REPEAT:
                    raise ValueError(
                        f"custom_regex repetition bound exceeds maximum ({_MAX_CUSTOM_REGEX_REPEAT})"
                    )
                return "{}", pos + m.end(), False, 0, hi
            lo = int(m.group(1))
            hi_raw = m.group(2)
            if lo > _MAX_CUSTOM_REGEX_REPEAT or (hi_raw and int(hi_raw) > _MAX_CUSTOM_REGEX_REPEAT):
                raise ValueError(
                    f"custom_regex repetition bound exceeds maximum ({_MAX_CUSTOM_REGEX_REPEAT})"
                )
            if hi_raw is None:
                return "{}", pos + m.end(), False, lo, lo
            if hi_raw == "":
                return "{}", pos + m.end(), True, lo, None
            return "{}", pos + m.end(), False, lo, int(hi_raw)
    return None, pos, False, 0, None


def _has_unsafe_quantifier_nesting(pattern):
    """Detect exponential or polynomial ReDoS shapes in custom_regex.

    Rejects nested quantifiers, quantified alternations, unsupported (?...)
    group extensions (such as inline flags like (?x) or lookarounds),
    >1 unbounded/wide quantifier (blocking polynomial backtracking like
    a*a*a*b or a{,50}a{,50}a{,50}b), >4 optional quantifiers, >2 parenthesized
    alternation groups, >16 pipes, or unbounded quantifiers combined with
    high alternation/optional branching.
    """
    # [has_any_quantifier, has_direct_alt, has_nested_group_quant, group_pipes, has_any_alt]
    stack = [[False, False, False, 0, False]]
    in_char_class = False
    i = 0
    n = len(pattern)
    prev_was_quant = False
    wide_quants = 0
    opt_quants = 0
    alt_groups = 0
    pipes = 0
    branch_product = 1
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            prev_was_quant = False
            continue
        if in_char_class:
            if ch == "]":
                in_char_class = False
            i += 1
            continue
        if ch == "[":
            in_char_class = True
            prev_was_quant = False
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            continue
        if ch == "(":
            stack.append([False, False, False, 0, False])
            prev_was_quant = False
            i += 1
            if i < n and pattern[i] == "?":
                i += 1
                if i < n and pattern[i] == ":":
                    i += 1
                elif i < n and pattern[i] == "P" and i + 1 < n and pattern[i + 1] == "<":
                    gt = pattern.find(">", i + 2)
                    if gt == -1:
                        return True
                    i = gt + 1
                else:
                    return True
            continue
        if ch == "|":
            stack[-1][1] = True
            stack[-1][3] += 1
            stack[-1][4] = True
            pipes += 1
            if pipes > _MAX_CUSTOM_REGEX_PIPES:
                return True
            prev_was_quant = False
            i += 1
            continue
        if ch == ")":
            group_flags = stack.pop() if len(stack) > 1 else [False, False, False, 0, False]
            if group_flags[1]:
                alt_groups += 1
                branch_product *= group_flags[3] + 1
                if alt_groups > _MAX_CUSTOM_REGEX_ALT_GROUPS or branch_product > _MAX_CUSTOM_REGEX_BRANCH_PRODUCT:
                    return True
            i += 1
            q_kind, q_end, is_unbounded, lo, hi = _parse_regex_quantifier(pattern, i)
            if q_kind is not None:
                is_wide = is_unbounded or (hi is not None and hi - lo > 1)
                is_opt = (not is_unbounded) and (hi is not None and hi - lo == 1)
                if is_wide:
                    wide_quants += 1
                    if wide_quants > _MAX_CUSTOM_REGEX_WIDE_QUANTS:
                        return True
                elif is_opt:
                    opt_quants += 1
                    if opt_quants > _MAX_CUSTOM_REGEX_OPT_QUANTS:
                        return True
                if (is_unbounded or (hi is not None and hi > 1)) and (
                    group_flags[0] or group_flags[1] or group_flags[2] or group_flags[4]
                ):
                    return True
                stack[-1][0] = True
                if is_unbounded or (hi is not None and hi > 1):
                    stack[-1][2] = True
                stack[-1][4] = stack[-1][4] or group_flags[4]
                i = q_end
                prev_was_quant = True
            else:
                stack[-1][0] = stack[-1][0] or group_flags[0]
                stack[-1][2] = stack[-1][2] or group_flags[2]
                stack[-1][4] = stack[-1][4] or group_flags[4]
                prev_was_quant = False
            continue
        q_kind, q_end, is_unbounded, lo, hi = _parse_regex_quantifier(pattern, i)
        if q_kind is not None:
            if prev_was_quant:
                return True
            is_wide = is_unbounded or (hi is not None and hi - lo > 1)
            is_opt = (not is_unbounded) and (hi is not None and hi - lo == 1)
            if is_wide:
                wide_quants += 1
                if wide_quants > _MAX_CUSTOM_REGEX_WIDE_QUANTS:
                    return True
            elif is_opt:
                opt_quants += 1
                if opt_quants > _MAX_CUSTOM_REGEX_OPT_QUANTS:
                    return True
            stack[-1][0] = True
            i = q_end
            prev_was_quant = True
            continue
        prev_was_quant = False
        i += 1
    if wide_quants > 0 and branch_product * (1 << opt_quants) > _MAX_CUSTOM_REGEX_WIDE_COMBO:
        return True
    return False


def _compile_safe_custom_regex(pattern):
    if not isinstance(pattern, str):
        raise ValueError("custom_regex must be a string")
    if len(pattern) > _MAX_CUSTOM_REGEX_LEN:
        raise ValueError(f"custom_regex exceeds maximum length ({_MAX_CUSTOM_REGEX_LEN} characters)")
    if _CUSTOM_BACKREF_RE.search(pattern):
        raise ValueError("Backreferences are disallowed in custom_regex")
    if _CUSTOM_LOOKAROUND_RE.search(pattern):
        raise ValueError("Lookarounds and advanced group extensions are disallowed in custom_regex")
    if _has_unsafe_quantifier_nesting(pattern):
        raise ValueError(
            "Unsafe backtracking pattern (nested quantifiers, multiple unbounded/wide quantifiers, or excessive alternation) is disallowed in custom_regex"
        )
    try:
        return re.compile(pattern, re.IGNORECASE)
    except (re.error, OverflowError) as exc:
        raise ValueError(f"Invalid custom_regex: {exc}") from None


def mine_gsc_queries(rows, custom_regex=None):
    custom_re = _compile_safe_custom_regex(custom_regex) if custom_regex else None
    long_q, quest_q, combined = [], [], {}
    for row in rows:
        q = row["query"].strip()
        impressions = int(row.get("impressions", 0))
        clicks = int(row.get("clicks", 0))
        position = float(row.get("position", 0.0))
        is_long = bool(_LONG_RE.search(q))
        is_quest = bool(_QUESTION_RE.search(q))
        is_custom = bool(custom_re.search(q)) if custom_re else False
        buckets = [
            name
            for name, flag in (
                ("long_conversational", is_long),
                ("question_prefix", is_quest),
                ("custom", is_custom),
            )
            if flag
        ]
        entry = {
            "query": q,
            "clicks": clicks,
            "impressions": impressions,
            "position": position,
            "word_count": len(q.split()),
            "matched_buckets": buckets,
        }
        if is_long:
            long_q.append(entry)
        if is_quest:
            quest_q.append(entry)
        if buckets:
            k = q.casefold()
            if k not in combined or impressions > combined[k]["impressions"]:
                combined[k] = entry

    def _sort_key(r):
        return (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())

    return {
        "ok": True,
        "total_input_queries": len(rows),
        "regexes": {
            "long_conversational": LONG_CONVERSATIONAL_REGEX,
            "question_prefix": QUESTION_PREFIX_REGEX,
            **({"custom": custom_regex} if custom_regex else {}),
        },
        "counts": {
            "long_conversational": len(long_q),
            "question_prefix": len(quest_q),
            "unique_matched": len(combined),
        },
        "top_buyer_candidates": sorted(combined.values(), key=_sort_key)[:50],
    }


def _norm_asn(raw_asn):
    if raw_asn is None or isinstance(raw_asn, bool):
        return None
    if isinstance(raw_asn, int):
        return f"AS{raw_asn}" if raw_asn > 0 else None
    text = str(raw_asn).strip()
    if not text:
        return None
    if text.isdigit():
        num = int(text)
        return f"AS{num}" if num > 0 else None
    if re.fullmatch(r"AS\d+", text, re.I):
        return text.upper()
    return text


def _parse_bot_score(raw_score):
    if raw_score is None or isinstance(raw_score, bool) or raw_score == "":
        return None
    try:
        val = float(raw_score)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return int(val) if val.is_integer() else round(val, 2)


def _first_present(mapping, *keys):
    for key in keys:
        if key in mapping and mapping[key] is not None and mapping[key] != "":
            return mapping[key]
    return None


def _lookup_header(obj, target_name):
    target = target_name.lower()
    containers = [obj.get("headers"), obj.get("requestHeaders"), obj.get("request_headers")]
    proxy = obj.get("proxy")
    if isinstance(proxy, dict):
        containers.append(proxy.get("headers"))
    for container in containers:
        if not isinstance(container, dict):
            continue
        for k, v in container.items():
            if str(k).lower() == target and isinstance(v, str) and v.strip():
                return v.strip()
    return None


def _parse_accept_q(params_str):
    for param in params_str.split(";"):
        k, sep, v = param.partition("=")
        if sep and k.strip().lower() == "q":
            try:
                return float(v.strip())
            except ValueError:
                return 1.0
    return 1.0


def _safe_log_path(raw_path):
    raw = str(raw_path or "").strip()
    if not raw:
        return "/"
    try:
        return urlsplit(raw).path or "/"
    except ValueError:
        cleaned = raw.split("#", 1)[0].split("?", 1)[0]
        return cleaned or "/"


def _parse_status_code(raw):
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return raw if 100 <= raw <= 599 else 0
    if isinstance(raw, float):
        if math.isfinite(raw) and raw.is_integer():
            code = int(raw)
            return code if 100 <= code <= 599 else 0
        return 0
    if isinstance(raw, str):
        s = raw.strip()
        if re.fullmatch(r"\d{3}", s):
            code = int(s)
            return code if 100 <= code <= 599 else 0
    return 0


def _classify_accept(accept_header):
    """Classify HTTP Accept header without ever counting */* wildcard as explicit text/markdown."""
    raw = str(accept_header or "").strip()
    if not raw:
        return "missing"
    has_explicit_md = False
    has_wildcard = False
    has_other_concrete = False
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        media_type, _, params = token.partition(";")
        media_type = media_type.strip().lower()
        q = _parse_accept_q(params)
        if q <= 0.0:
            continue
        if media_type in ("text/markdown", "text/x-markdown"):
            has_explicit_md = True
        elif media_type in ("*/*", "text/*"):
            has_wildcard = True
        elif "/" in media_type:
            has_other_concrete = True
    if has_explicit_md:
        return "explicit_markdown"
    if has_wildcard and not has_other_concrete:
        return "wildcard_only"
    if has_wildcard:
        return "other_with_wildcard"
    if has_other_concrete:
        return "other"
    return "other"


def _extract_log_host(raw_path, explicit_host=None):
    if raw_path is not None:
        raw = str(raw_path).strip()
        if raw.lower().startswith(("http://", "https://")):
            try:
                host = (urlsplit(raw).hostname or "").casefold()
                if host:
                    return host[4:] if host.startswith("www.") else host
            except ValueError:
                pass
    if explicit_host is not None:
        host = str(explicit_host).strip().casefold()
        if host:
            if "://" in host:
                try:
                    host = (urlsplit(host).hostname or "").casefold()
                except ValueError:
                    host = ""
            else:
                host = host.split("/", 1)[0].split(":", 1)[0]
            if host:
                return host[4:] if host.startswith("www.") else host
    return None


def _cov_path_hit(cov_map, norm_path, entry_host):
    hosts_seen = cov_map.get(norm_path)
    if not hosts_seen:
        return False
    if entry_host is None or None in hosts_seen:
        return True
    return entry_host in hosts_seen


def _normalize_sitemap_path(raw_url_or_path):
    raw = str(raw_url_or_path or "").strip()
    if not raw:
        return "/"
    path = _safe_log_path(raw)
    if not path.startswith("/"):
        path = "/" + path
    if path != "/":
        path = path.rstrip("/") or "/"
    return path


def _parse_sitemap_xml_urls(sitemap_xml):
    if not isinstance(sitemap_xml, str) or not sitemap_xml.strip():
        raise ValueError("sitemap_xml must be a non-empty XML string")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", sitemap_xml, re.I) or "\x00" in sitemap_xml:
        raise ValueError("Refusing XML with DOCTYPE, ENTITY, or NUL bytes")
    try:
        tree = ET.fromstring(sitemap_xml.lstrip("\ufeff"))
    except ET.ParseError as exc:
        raise ValueError(f"Invalid sitemap XML: {exc}") from None
    kind = tree.tag.split("}")[-1]
    if kind != "urlset":
        raise ValueError(f"Unsupported sitemap root tag: {kind} (expected urlset)")
    urls = []
    seen_paths = set()
    for node in tree.findall("{*}url"):
        loc = (node.findtext("{*}loc") or "").strip()
        if not loc:
            continue
        norm_p = _normalize_sitemap_path(loc)
        if norm_p in seen_paths:
            continue
        seen_paths.add(norm_p)
        urls.append(loc)
    return urls


_MAX_IP_RANGE_BOTS = 64
_MAX_IP_RANGE_PREFIXES = 10_000
_MAX_BUNDLE_SESSIONS_MS = 60_000
_MAX_COFETCH_PATHS_PER_SESSION = 50
_MAX_SIGNATURE_AGENTS = 100
_MAX_SIGNATURE_AGENT_LEN = 128


def _parse_log_timestamp_ms(raw):
    """Parse ISO-8601, Apache/NGINX CLF, or epoch s/ms/ns timestamps to integer UTC milliseconds."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        try:
            fval = float(raw)
        except OverflowError:
            return None
        if not math.isfinite(fval) or fval <= 0.0:
            return None
        if fval >= 1e15:
            return int(round(fval / 1e6))
        if fval >= 1e11:
            return int(round(fval))
        if fval >= 1e8:
            return int(round(fval * 1000.0))
        return None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    # Pure numeric string
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        try:
            return _parse_log_timestamp_ms(float(text))
        except (ValueError, OverflowError):
            return None
    # ISO-8601
    iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    except ValueError:
        pass
    # Apache / NGINX Combined Log Format: 14/Dec/2026:10:00:00 +0000 (with optional .fff)
    for fmt in ("%d/%b/%Y:%H:%M:%S.%f %z", "%d/%b/%Y:%H:%M:%S %z", "%d/%b/%Y:%H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(round(dt.timestamp() * 1000.0))
        except ValueError:
            continue
    return None


_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_SIG_AGENT_MEMBER_RE = re.compile(r'^(?:[A-Za-z0-9_.-]+\s*=\s*)?"([^"]+)"(?:\s*;.*)?$')


def _norm_bot_key(raw):
    return re.sub(r"[^a-z0-9]+", "", str(raw or "").lower())


_BOT_NAME_BY_KEY = {_norm_bot_key(name): name for name, _, _ in BOT_PATTERNS}
_BOT_TARGET_ALIASES = {
    "searchbot": ("OAI-SearchBot",),
    "adsbot": ("OAI-AdsBot",),
    "amazonbotipaddresses": ("Amazonbot",),
}
_TIMESTAMP_ALIASES = (
    "timestamp_ms",
    "timestampMs",
    "time_ms",
    "ts_ms",
    "timestamp",
    "time",
    "ts",
    "date",
    "@timestamp",
    "datetime",
    "EdgeStartTimestamp",
    "requestTime",
)
_SIGNATURE_AGENT_ALIASES = (
    "signature_agent",
    "Signature-Agent",
    "signatureAgent",
    "http_signature_agent",
    "request_signature_agent",
)


def _resolve_bot_targets(raw_name):
    key = _norm_bot_key(raw_name)
    if not key:
        return []
    if key in _BOT_TARGET_ALIASES:
        return list(_BOT_TARGET_ALIASES[key])
    if key in _BOT_NAME_BY_KEY:
        return [_BOT_NAME_BY_KEY[key]]
    for vendor, bots in _VENDOR_BOT_GROUPS.items():
        if key == vendor or key.startswith(vendor + "ip") or key.startswith(vendor + "range"):
            return list(bots)
    for suffix in ("ips", "ipranges", "ranges", "prefixes", "cidrs", "cidr"):
        if key.endswith(suffix):
            trimmed = key[: -len(suffix)]
            if trimmed in _BOT_TARGET_ALIASES:
                return list(_BOT_TARGET_ALIASES[trimmed])
            if trimmed in _BOT_NAME_BY_KEY:
                return [_BOT_NAME_BY_KEY[trimmed]]
            if trimmed in _VENDOR_BOT_GROUPS:
                return list(_VENDOR_BOT_GROUPS[trimmed])
    return []


def _clean_signature_agent_checked(raw):
    if not isinstance(raw, str):
        return None, False
    text = raw.strip()
    if not text or _CONTROL_CHAR_RE.search(text):
        return None, False
    if '"' in text:
        m = _SIG_AGENT_MEMBER_RE.match(text)
        if m:
            text = m.group(1).strip()
        elif len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            text = text[1:-1].strip()
        if not text or _CONTROL_CHAR_RE.search(text):
            return None, False
    if len(text) > _MAX_SIGNATURE_AGENT_LEN:
        return text[:_MAX_SIGNATURE_AGENT_LEN], True
    return text, False


def _clean_signature_agent(raw):
    cleaned, _ = _clean_signature_agent_checked(raw)
    return cleaned


def _ip_in_intervals(ip_int, starts, ends):
    if not starts:
        return False
    idx = bisect.bisect_right(starts, ip_int) - 1
    return idx >= 0 and ip_int <= ends[idx]


def _verify_ip_against_index(ip, indexed_ranges):
    v4_starts, v4_ends, v6_starts, v6_ends = indexed_ranges
    try:
        parsed_ip = ipaddress.ip_address(ip)
    except ValueError:
        return "unverified"
    if isinstance(parsed_ip, ipaddress.IPv4Address):
        return "verified" if _ip_in_intervals(int(parsed_ip), v4_starts, v4_ends) else "spoofed"
    if _ip_in_intervals(int(parsed_ip), v6_starts, v6_ends):
        return "verified"
    mapped_ip = parsed_ip.ipv4_mapped
    if mapped_ip is not None and _ip_in_intervals(int(mapped_ip), v4_starts, v4_ends):
        return "verified"
    return "spoofed"


def _merge_ip_intervals(intervals):
    """Sort and coalesce overlapping or adjacent integer [start, end] IP intervals."""
    if not intervals:
        return [], []
    intervals.sort()
    starts = []
    ends = []
    cur_s, cur_e = intervals[0]
    for s, e in intervals[1:]:
        if s <= cur_e + 1:
            if e > cur_e:
                cur_e = e
        else:
            starts.append(cur_s)
            ends.append(cur_e)
            cur_s, cur_e = s, e
    starts.append(cur_s)
    ends.append(cur_e)
    return starts, ends


def _compile_ip_ranges(ip_ranges):
    """Compile optional dict[bot_or_vendor, list[cidr_or_prefix_obj]] into coalesced O(log P) interval indexes."""
    if ip_ranges is None:
        return None
    if not isinstance(ip_ranges, dict) or not ip_ranges:
        raise ValueError("ip_ranges must be a non-empty object mapping bot_name -> list of CIDR/prefix entries")
    if len(ip_ranges) > _MAX_IP_RANGE_BOTS:
        raise ValueError(f"ip_ranges supports at most {_MAX_IP_RANGE_BOTS} bot entries")

    raw_by_bot = {}
    total_prefixes = 0
    for raw_bot, entries in ip_ranges.items():
        if not isinstance(raw_bot, str) or not raw_bot.strip() or len(raw_bot) > 120:
            raise ValueError("ip_ranges bot keys must be non-empty strings (<= 120 chars)")
        if isinstance(entries, dict) and isinstance(entries.get("prefixes"), list):
            entry_list = entries["prefixes"]
        elif isinstance(entries, (list, tuple)):
            entry_list = entries
        else:
            raise ValueError(f"ip_ranges['{raw_bot}'] must be a list of CIDR strings or prefix objects")

        parsed_v4 = []
        parsed_v6 = []
        for idx, item in enumerate(entry_list):
            if isinstance(item, str):
                raw_cidr = item.strip()
            elif isinstance(item, dict):
                raw_cidr = (
                    item.get("ipv4Prefix")
                    or item.get("ipv6Prefix")
                    or item.get("cidr")
                    or item.get("prefix")
                    or ""
                )
                if not isinstance(raw_cidr, str):
                    raise ValueError(f"ip_ranges['{raw_bot}'][{idx}] prefix value must be a string")
                raw_cidr = raw_cidr.strip()
            else:
                raise ValueError(f"ip_ranges['{raw_bot}'][{idx}] must be a CIDR string or prefix object")
            if not raw_cidr:
                raise ValueError(f"ip_ranges['{raw_bot}'][{idx}] missing CIDR/prefix string")
            total_prefixes += 1
            if total_prefixes > _MAX_IP_RANGE_PREFIXES:
                raise ValueError(f"ip_ranges exceeds maximum total prefixes ({_MAX_IP_RANGE_PREFIXES})")
            try:
                net = ipaddress.ip_network(raw_cidr, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid CIDR/prefix in ip_ranges['{raw_bot}'][{idx}]: {raw_cidr!r}") from exc
            start_int = int(net.network_address)
            end_int = start_int + net.num_addresses - 1
            if net.version == 4:
                parsed_v4.append((start_int, end_int))
            else:
                parsed_v6.append((start_int, end_int))

        targets = [b.casefold() for b in _resolve_bot_targets(raw_bot)] or [raw_bot.strip().casefold()]
        for bot_key in targets:
            bucket = raw_by_bot.setdefault(bot_key, ([], []))
            bucket[0].extend(parsed_v4)
            bucket[1].extend(parsed_v6)

    compiled = {}
    for bot_key, (v4_intervals, v6_intervals) in raw_by_bot.items():
        v4_starts, v4_ends = _merge_ip_intervals(v4_intervals)
        v6_starts, v6_ends = _merge_ip_intervals(v6_intervals)
        compiled[bot_key] = (v4_starts, v4_ends, v6_starts, v6_ends)
    return compiled


def _bundle_fanout_sessions(bot_events, window_ms):
    """Bundle timestamped AI bot hits within window_ms into clean-room query fan-out sessions."""
    sessions = []
    co_pairs = Counter()
    for _key, events in bot_events.items():
        if not events:
            continue
        events_sorted = sorted(events, key=lambda ev: ev[0])
        cur_paths = [events_sorted[0][1]]
        prev_ts = events_sorted[0][0]
        for ts_ms, pth in events_sorted[1:]:
            if ts_ms - prev_ts <= window_ms:
                cur_paths.append(pth)
            else:
                sessions.append(list(dict.fromkeys(cur_paths)))
                cur_paths = [pth]
            prev_ts = ts_ms
        sessions.append(list(dict.fromkeys(cur_paths)))

    session_count = len(sessions)
    multi_page = 0
    total_pages = 0
    for uniq_paths in sessions:
        n_paths = len(uniq_paths)
        total_pages += n_paths
        if n_paths >= 2:
            multi_page += 1
            capped = sorted(uniq_paths[:_MAX_COFETCH_PATHS_PER_SESSION])
            for i in range(len(capped)):
                for j in range(i + 1, len(capped)):
                    co_pairs[(capped[i], capped[j])] += 1

    return {
        "window_ms": window_ms,
        "bundle_window_ms": window_ms,
        "session_count": session_count,
        "multi_page_sessions": multi_page,
        "avg_pages_per_session": round(total_pages / session_count, 2) if session_count else 0.0,
        "top_co_fetched_pairs": [
            {
                "paths": [p1, p2],
                "path_a": p1,
                "path_b": p2,
                "count": cnt,
                "co_fetches": cnt,
            }
            for (p1, p2), cnt in sorted(co_pairs.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:15]
        ],
    }


def analyze_bot_logs(lines, sitemap_urls=None, sitemap_xml=None, ip_ranges=None, bundle_sessions_ms=500):
    if isinstance(bundle_sessions_ms, bool) or not isinstance(bundle_sessions_ms, int):
        raise ValueError("bundle_sessions_ms must be an integer between 0 and 60000")
    if bundle_sessions_ms < 0 or bundle_sessions_ms > _MAX_BUNDLE_SESSIONS_MS:
        raise ValueError(f"bundle_sessions_ms must be between 0 and {_MAX_BUNDLE_SESSIONS_MS}")

    compiled_ip_ranges = _compile_ip_ranges(ip_ranges)

    combined_sitemap_entries = None
    if sitemap_urls is not None or sitemap_xml is not None:
        combined_sitemap_entries = []
        if sitemap_xml is not None:
            combined_sitemap_entries.extend(_parse_sitemap_xml_urls(sitemap_xml))
        if sitemap_urls is not None:
            if not isinstance(sitemap_urls, (list, tuple)):
                raise ValueError("sitemap_urls must be a list of URLs/paths")
            for idx, entry in enumerate(sitemap_urls):
                if not isinstance(entry, str) or not entry.strip():
                    raise ValueError(f"sitemap_urls[{idx}] must be a non-empty string")
                combined_sitemap_entries.append(entry.strip())

    total = parsed = bot_hits = 0
    hallucinated_404s = Counter()
    cf_categories = Counter()
    web_bot_auth_hits = 0
    signature_agents = Counter()
    sig_agent_key_truncated = False
    bot_events = defaultdict(list)
    ip_verdict_cache = {}
    ip_verified_hits = ip_unverified_hits = ip_spoofed_hits = ip_unknown_bot_hits = 0
    per_bot_ip = defaultdict(
        lambda: {
            "verified_hits": 0,
            "unverified_hits": 0,
            "spoofed_ip_hits": 0,
            "unknown_bot_hits": 0,
            "range_configured": False,
        }
    )
    cov_any_paths = defaultdict(set)
    cov_2xx_paths = defaultdict(set)
    cov_3xx_paths = defaultdict(set)
    cov_err_paths = defaultdict(set)
    spoofed_hits = chrome_58_hits = disguised_browser_hits = 0
    spoofed_reasons = Counter()
    spoofed_asns = Counter()
    spoofed_ips = Counter()
    spoofed_paths = Counter()
    spoofed_uas = set()
    stats = defaultdict(
        lambda: {
            "role": "",
            "hits": 0,
            "s2xx": 0,
            "s3xx": 0,
            "s4xx": 0,
            "s5xx": 0,
            "blocked": 0,
            "paths": Counter(),
            "asns": Counter(),
            "ips": set(),
            "explicit_md": 0,
            "wildcard_only": 0,
            "other_with_wildcard": 0,
            "other_accept": 0,
            "missing_accept": 0,
            "cov_any_paths": defaultdict(set),
            "cov_2xx_paths": defaultdict(set),
            "cov_3xx_paths": defaultdict(set),
            "cov_err_paths": defaultdict(set),
        }
    )
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        total += 1
        rec = None
        if s.startswith("{"):
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                obj = None
            if isinstance(obj, dict):
                proxy = obj.get("proxy") if isinstance(obj.get("proxy"), dict) else {}
                ua = (
                    _first_present(obj, "user_agent", "userAgent", "requestUserAgent", "ClientRequestUserAgent")
                    or _first_present(proxy, "userAgent", "user_agent")
                    or _lookup_header(obj, "user-agent")
                    or ""
                )
                status_raw = _first_present(obj, "status", "statusCode", "responseStatusCode", "EdgeResponseStatus")
                if status_raw is None:
                    status_raw = _first_present(proxy, "statusCode", "status")
                status = _parse_status_code(status_raw)
                path_raw = (
                    _first_present(obj, "path", "requestPath", "url", "ClientRequestURI")
                    or _first_present(proxy, "path")
                )
                has_path = path_raw is not None and bool(str(path_raw).strip())
                host_raw = (
                    _first_present(obj, "host", "hostname", "ClientRequestHost", "requestHost")
                    or _first_present(proxy, "host", "hostname")
                    or _lookup_header(obj, "host")
                )
                ip_raw = _first_present(obj, "ip", "client_ip", "clientIp", "ClientIP", "remote_addr", "remoteAddr")
                if ip_raw is None:
                    ip_raw = _first_present(proxy, "clientIp", "ip")
                asn_raw = _first_present(obj, "asn", "client_asn", "clientAsn", "ClientASN", "asNumber", "as_number")
                bot_score_raw = _first_present(obj, "bot_score", "botScore", "BotScore", "cf_bot_score")
                cf_cat_raw = _first_present(
                    obj,
                    "cf_bot_category",
                    "cfBotCategory",
                    "bot_category",
                    "botCategory",
                    "verified_bot_category",
                    "VerifiedBotCategory",
                )
                accept_raw = _first_present(
                    obj, "accept", "Accept", "request_accept", "requestAccept"
                ) or _lookup_header(obj, "accept")
                sig_agent_raw = _first_present(obj, *_SIGNATURE_AGENT_ALIASES)
                if sig_agent_raw is None:
                    sig_agent_raw = _first_present(proxy, *_SIGNATURE_AGENT_ALIASES)
                if sig_agent_raw is None:
                    sig_agent_raw = _lookup_header(obj, "signature-agent")
                ts_raw = _first_present(obj, *_TIMESTAMP_ALIASES)
                if ts_raw is None:
                    ts_raw = _first_present(proxy, *_TIMESTAMP_ALIASES)
                sig_cleaned, sig_trunc = _clean_signature_agent_checked(sig_agent_raw)
                if sig_trunc:
                    sig_agent_key_truncated = True
                rec = {
                    "path": _safe_log_path(path_raw) if has_path else "/",
                    "has_path": has_path,
                    "host": _extract_log_host(path_raw, explicit_host=host_raw),
                    "status": status,
                    "ua": str(ua),
                    "ip": str(ip_raw).strip() if ip_raw is not None and str(ip_raw).strip() else None,
                    "asn": _norm_asn(asn_raw),
                    "bot_score": _parse_bot_score(bot_score_raw),
                    "cf_bot_category": (
                        str(cf_cat_raw).strip() if cf_cat_raw is not None and str(cf_cat_raw).strip() else None
                    ),
                    "accept": (
                        str(accept_raw).strip() if accept_raw is not None and str(accept_raw).strip() else None
                    ),
                    "signature_agent": sig_cleaned,
                    "ts_ms": _parse_log_timestamp_ms(ts_raw),
                }
        else:
            m = COMBINED_LOG_RE.search(s)
            if m:
                trailing = (m.group("trailing") or "").strip()
                ip_val = (m.group("ip") or "").strip() or None
                if ip_val == "-":
                    ip_val = None
                raw_req_path = m.group("path")
                has_path = bool((raw_req_path or "").strip())
                rec = {
                    "path": _safe_log_path(raw_req_path),
                    "has_path": has_path,
                    "host": _extract_log_host(raw_req_path),
                    "status": _parse_status_code(m.group("status")),
                    "ua": m.group("ua"),
                    "ip": ip_val,
                    "asn": None,
                    "bot_score": None,
                    "cf_bot_category": None,
                    "accept": trailing if "/" in trailing else None,
                    "signature_agent": None,
                    "ts_ms": _parse_log_timestamp_ms(m.group("ts")),
                }
        if rec is None:
            continue
        parsed += 1
        path = rec["path"]
        has_path = rec["has_path"]
        rec_host = rec["host"]
        status = rec["status"]
        ua = rec["ua"]
        ip = rec["ip"]
        asn = rec["asn"]
        bot_score = rec["bot_score"]
        cf_cat = rec["cf_bot_category"]
        accept_class = _classify_accept(rec["accept"])
        sig_agent = rec["signature_agent"]
        ts_ms = rec["ts_ms"]

        if sig_agent:
            web_bot_auth_hits += 1
            signature_agents[sig_agent] += 1

        if cf_cat:
            cf_categories[cf_cat] += 1

        bot, role = None, None
        for bname, brole, pat in BOT_PATTERNS:
            if pat.search(ua):
                bot, role = bname, brole
                break

        is_chrome_58 = bool(SPOOFED_CHROME58_RE.search(ua))
        line_spoof_reasons = []
        if is_chrome_58:
            line_spoof_reasons.append("chrome_58_spoofed_ua")
        if not bot:
            if cf_cat and CF_AI_CATEGORY_RE.search(cf_cat):
                line_spoof_reasons.append("cf_ai_category_disguised_ua")
            if bot_score is not None and bot_score < 30 and BROWSER_UA_RE.search(ua):
                line_spoof_reasons.append("low_bot_score_browser_ua")
            if accept_class == "explicit_markdown" and BROWSER_UA_RE.search(ua):
                line_spoof_reasons.append("browser_ua_explicit_markdown")

        if line_spoof_reasons:
            spoofed_hits += 1
            if is_chrome_58:
                chrome_58_hits += 1
            if any(r != "chrome_58_spoofed_ua" for r in line_spoof_reasons):
                disguised_browser_hits += 1
            for reason in line_spoof_reasons:
                spoofed_reasons[reason] += 1
            if asn:
                spoofed_asns[asn] += 1
            if ip:
                spoofed_ips[ip] += 1
            spoofed_paths[path] += 1
            if ua:
                spoofed_uas.add(ua)

        if not bot:
            continue

        bot_hits += 1
        if bot in LIVE_FETCHER_BOTS and ip and ts_ms is not None and has_path:
            bot_events[(bot, ip)].append((ts_ms, path))

        if compiled_ip_ranges is not None:
            bot_key = bot.casefold()
            indexed_nets = compiled_ip_ranges.get(bot_key)
            pb = per_bot_ip[bot]
            if indexed_nets is None:
                ip_unknown_bot_hits += 1
                pb["unknown_bot_hits"] += 1
            else:
                pb["range_configured"] = True
                if not ip:
                    verdict = "unverified"
                else:
                    cache_key = (bot_key, ip)
                    verdict = ip_verdict_cache.get(cache_key)
                    if verdict is None:
                        verdict = _verify_ip_against_index(ip, indexed_nets)
                        ip_verdict_cache[cache_key] = verdict
                if verdict == "unverified":
                    ip_unverified_hits += 1
                    pb["unverified_hits"] += 1
                elif verdict == "verified":
                    ip_verified_hits += 1
                    pb["verified_hits"] += 1
                else:
                    ip_spoofed_hits += 1
                    pb["spoofed_ip_hits"] += 1

        e = stats[bot]
        e["role"] = role
        e["hits"] += 1
        cov_path = _normalize_sitemap_path(path) if has_path else None
        if cov_path is not None:
            cov_any_paths[cov_path].add(rec_host)
            e["cov_any_paths"][cov_path].add(rec_host)
        if 200 <= status < 300:
            e["s2xx"] += 1
            if cov_path is not None:
                cov_2xx_paths[cov_path].add(rec_host)
                e["cov_2xx_paths"][cov_path].add(rec_host)
        elif 300 <= status < 400:
            e["s3xx"] += 1
            if cov_path is not None:
                cov_3xx_paths[cov_path].add(rec_host)
                e["cov_3xx_paths"][cov_path].add(rec_host)
        elif 400 <= status < 500:
            e["s4xx"] += 1
            if cov_path is not None:
                cov_err_paths[cov_path].add(rec_host)
                e["cov_err_paths"][cov_path].add(rec_host)
        elif 500 <= status < 600:
            e["s5xx"] += 1
            if cov_path is not None:
                cov_err_paths[cov_path].add(rec_host)
                e["cov_err_paths"][cov_path].add(rec_host)
        if status == 404:
            hallucinated_404s[path] += 1
        if status in BLOCK_STATUSES:
            e["blocked"] += 1
        e["paths"][path] += 1
        if asn:
            e["asns"][asn] += 1
        if ip:
            e["ips"].add(ip)

        if accept_class == "explicit_markdown":
            e["explicit_md"] += 1
        elif accept_class == "wildcard_only":
            e["wildcard_only"] += 1
        elif accept_class == "other_with_wildcard":
            e["other_with_wildcard"] += 1
        elif accept_class == "other":
            e["other_accept"] += 1
        else:
            e["missing_accept"] += 1

    bots_out, alerts = [], []
    total_explicit_md = total_wildcard_only = total_other_with_wildcard = 0
    total_other_accept = total_missing_accept = 0

    for bot in sorted(stats, key=lambda b: (-stats[b]["hits"], b)):
        e = stats[bot]
        hits = e["hits"]
        bpct = round(100.0 * e["blocked"] / hits, 1) if hits else 0.0
        explicit_md = e["explicit_md"]
        explicit_md_pct = round(100.0 * explicit_md / hits, 1) if hits else 0.0
        wildcard_accept = e["wildcard_only"] + e["other_with_wildcard"]

        total_explicit_md += explicit_md
        total_wildcard_only += e["wildcard_only"]
        total_other_with_wildcard += e["other_with_wildcard"]
        total_other_accept += e["other_accept"]
        total_missing_accept += e["missing_accept"]

        bots_out.append(
            {
                "bot": bot,
                "role": e["role"],
                "hits": hits,
                "status_2xx": e["s2xx"],
                "status_3xx": e["s3xx"],
                "status_4xx": e["s4xx"],
                "status_5xx": e["s5xx"],
                "blocked_hits": e["blocked"],
                "blocked_rate_pct": bpct,
                "explicit_markdown_requests": explicit_md,
                "explicit_markdown_rate_pct": explicit_md_pct,
                "wildcard_accept_requests": wildcard_accept,
                "wildcard_only_requests": e["wildcard_only"],
                "other_accept_requests": e["other_accept"],
                "missing_accept_requests": e["missing_accept"],
                "accept_breakdown": {
                    "explicit_markdown": explicit_md,
                    "wildcard_only": e["wildcard_only"],
                    "other_with_wildcard": e["other_with_wildcard"],
                    "other": e["other_accept"],
                    "missing": e["missing_accept"],
                },
                "unique_ips": len(e["ips"]),
                "top_asns": [
                    {"asn": a, "hits": c}
                    for a, c in sorted(e["asns"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]
                ],
                "top_paths": [
                    {"path": p, "hits": c}
                    for p, c in sorted(e["paths"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]
                ],
            }
        )
        if bot in DISCOVERY_CRITICAL_BOTS and e["blocked"] > 0:
            alerts.append(
                {
                    "bot": bot,
                    "role": e["role"],
                    "blocked_hits": e["blocked"],
                    "blocked_rate_pct": bpct,
                    "severity": "error" if 4 * e["blocked"] >= hits else "warning",
                }
            )

    warnings = []
    cf_category_warnings = []
    if spoofed_hits > 0:
        warnings.append(
            {
                "code": "spoofed_ai_ua_detected",
                "severity": "warning",
                "hits": spoofed_hits,
                "message": (
                    f"Detected {spoofed_hits} spoofed or disguised AI user-agent hit(s) "
                    "(e.g., Chrome/58 UA spoofing or automated browser traffic); "
                    "verify ASN/IP and bot_score telemetry rather than relying solely on User-Agent."
                ),
            }
        )
    if ip_spoofed_hits > 0:
        warnings.append(
            {
                "code": "spoofed_bot_ip_detected",
                "severity": "warning",
                "hits": ip_spoofed_hits,
                "message": (
                    f"Detected {ip_spoofed_hits} AI bot hit(s) whose client IP fell outside "
                    "the supplied official CIDR ip_ranges for that bot."
                ),
            }
        )

    has_ai_search = any(cat.casefold() == "ai search" for cat in cf_categories)
    has_ai_assistants = any(cat.casefold() == "ai assistants" for cat in cf_categories)
    if has_ai_search and not has_ai_assistants:
        cf_warn = {
            "code": "cf_bot_category_missing_ai_assistants",
            "severity": "warning",
            "observed_categories": sorted(cf_categories),
            "message": (
                "cf_bot_category telemetry contains 'AI Search' but zero 'AI Assistants' hits; "
                "verify WAF and log filters do not rely only on Cloudflare's 'AI Search' category "
                "and accidentally miss live 'AI Assistants' traffic."
            ),
        }
        cf_category_warnings.append(cf_warn)
        warnings.append(cf_warn)

    total_wildcard_accept = total_wildcard_only + total_other_with_wildcard
    accept_observed = bot_hits - total_missing_accept

    sorted_sig_agents = sorted(signature_agents.items(), key=lambda kv: (-kv[1], kv[0]))
    sig_agents_truncated = sig_agent_key_truncated or (len(sorted_sig_agents) > _MAX_SIGNATURE_AGENTS)
    capped_sig_agents = dict(sorted_sig_agents[:_MAX_SIGNATURE_AGENTS])

    report = {
        "ok": not alerts,
        "total_lines": total,
        "parsed_lines": parsed,
        "ai_search_bot_hits": bot_hits,
        "spoofed_ai_ua_detected": spoofed_hits > 0,
        "web_bot_auth_hits": web_bot_auth_hits,
        "signature_agents": capped_sig_agents,
        "signature_agents_truncated": sig_agents_truncated,
        "fanout_sessions": _bundle_fanout_sessions(bot_events, bundle_sessions_ms),
        "bots": bots_out,
        "silent_block_alerts": alerts,
        "warnings": warnings,
        "spoofed_ua_summary": {
            "detected": spoofed_hits > 0,
            "total_hits": spoofed_hits,
            "chrome_58_hits": chrome_58_hits,
            "disguised_browser_hits": disguised_browser_hits,
            "reasons": dict(sorted(spoofed_reasons.items())),
            "top_asns": [
                {"asn": a, "hits": c}
                for a, c in sorted(spoofed_asns.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
            ],
            "top_ips": [
                {"ip": addr, "hits": c}
                for addr, c in sorted(spoofed_ips.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
            ],
            "top_paths": [
                {"path": p, "hits": c}
                for p, c in sorted(spoofed_paths.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
            ],
            "sample_user_agents": sorted(spoofed_uas)[:10],
        },
        "cf_bot_category_breakdown": dict(sorted(cf_categories.items())),
        "cf_bot_category_warnings": cf_category_warnings,
        "accept_negotiation_summary": {
            "total_bot_hits": bot_hits,
            "accept_header_observed_hits": accept_observed,
            "explicit_markdown_requests": total_explicit_md,
            "explicit_markdown_rate_pct": round(100.0 * total_explicit_md / bot_hits, 1) if bot_hits else 0.0,
            "wildcard_accept_requests": total_wildcard_accept,
            "wildcard_only_requests": total_wildcard_only,
            "other_accept_requests": total_other_accept,
            "missing_accept_requests": total_missing_accept,
            "wildcard_excluded_from_markdown_rate": True,
            "guidance": (
                "Wildcard */* Accept headers are never counted as explicit Markdown preference; "
                "pair Accept: text/markdown negotiation with explicit .md URLs, "
                '<link rel="alternate" type="text/markdown">, and /llms.txt.'
            ),
        },
        "hallucinated_404_paths": [
            {"path": p, "hits": c}
            for p, c in sorted(hallucinated_404s.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        ],
    }

    if compiled_ip_ranges is not None:
        report["ip_verification"] = {
            "verified_hits": ip_verified_hits,
            "unverified_hits": ip_unverified_hits,
            "spoofed_ip_hits": ip_spoofed_hits,
            "unknown_bot_hits": ip_unknown_bot_hits,
            "per_bot": {b: dict(per_bot_ip[b]) for b in sorted(per_bot_ip)},
        }

    if combined_sitemap_entries is not None:
        sitemap_map = {}
        for exact in combined_sitemap_entries:
            norm_p = _normalize_sitemap_path(exact)
            entry_host = _extract_log_host(exact)
            sitemap_map.setdefault((entry_host, norm_p), exact)
        sitemap_items = list(sitemap_map.items())
        sitemap_total = len(sitemap_items)
        crawled_2xx_count = sum(
            1 for (eh, np), _ in sitemap_items if _cov_path_hit(cov_2xx_paths, np, eh)
        )
        unread_list = sorted(
            exact for (eh, np), exact in sitemap_items if not _cov_path_hit(cov_any_paths, np, eh)
        )
        error_only_list = sorted(
            exact
            for (eh, np), exact in sitemap_items
            if _cov_path_hit(cov_err_paths, np, eh)
            and not _cov_path_hit(cov_2xx_paths, np, eh)
            and not _cov_path_hit(cov_3xx_paths, np, eh)
        )
        per_bot_coverage = []
        for bot in sorted(
            stats,
            key=lambda b: (
                -sum(1 for (eh, np), _ in sitemap_items if _cov_path_hit(stats[b]["cov_2xx_paths"], np, eh)),
                b,
            ),
        ):
            e = stats[bot]
            bot_2xx_cnt = sum(1 for (eh, np), _ in sitemap_items if _cov_path_hit(e["cov_2xx_paths"], np, eh))
            bot_any_cnt = sum(1 for (eh, np), _ in sitemap_items if _cov_path_hit(e["cov_any_paths"], np, eh))
            bot_err_only_cnt = sum(
                1
                for (eh, np), _ in sitemap_items
                if _cov_path_hit(e["cov_err_paths"], np, eh)
                and not _cov_path_hit(e["cov_2xx_paths"], np, eh)
                and not _cov_path_hit(e["cov_3xx_paths"], np, eh)
            )
            per_bot_coverage.append(
                {
                    "bot": bot,
                    "role": e["role"],
                    "crawled_urls": bot_2xx_cnt,
                    "attempted_urls": bot_any_cnt,
                    "error_only_urls": bot_err_only_cnt,
                    "coverage_pct": round(100.0 * bot_2xx_cnt / sitemap_total, 1) if sitemap_total else 0.0,
                }
            )
        report["sitemap_coverage"] = {
            "sitemap_total_urls": sitemap_total,
            "crawled_by_any_ai_bot_count": crawled_2xx_count,
            "coverage_pct": round(100.0 * crawled_2xx_count / sitemap_total, 1) if sitemap_total else 0.0,
            "unread_by_ai_bots": unread_list,
            "error_only_by_ai_bots": error_only_list,
            "per_bot_coverage": per_bot_coverage,
        }

    return report


_ENGINE_ALIASES = (
    ("chatgpt", ("chatgpt", "chat gpt", "openai", "oai-searchbot", "chatgpt-user", "gptbot")),
    ("perplexity", ("perplexity", "perplexitybot", "perplexity-user", "sonar")),
    ("claude", ("claude", "anthropic", "claudebot", "claude-searchbot", "claude-user", "claude-code")),
    ("google_ai_uk", ("google_ai_uk", "google-ai-uk", "google ai (uk)", "google ai uk", "google uk ai")),
    (
        "gemini",
        (
            "gemini",
            "notebooklm",
            "google-extended",
            "googlebot",
            "ai_overview",
            "ai overviews",
            "ai overview",
            "ai mode",
            "google_ai",
            "google ai",
            "bard",
        ),
    ),
    ("grok", ("grok", "xai", "grokagent", "xai-bot", "x.ai")),
    ("copilot", ("copilot", "bingbot", "bing")),
    ("meta_ai", ("meta_ai", "meta-ai", "meta ai", "meta.ai", "meta-externalfetcher", "meta-externalagent")),
    ("deepseek", ("deepseek", "deepseekbot")),
)

_BOUNDED_ENGINE_ALIASES = frozenset(
    {
        "bing",
        "bard",
        "sonar",
        "xai",
        "x.ai",
        "grok",
        "chat gpt",
        "google_ai_uk",
        "google-ai-uk",
        "google ai (uk)",
        "google ai uk",
        "google uk ai",
        "ai_overview",
        "ai overviews",
        "ai overview",
        "ai mode",
        "google_ai",
        "google ai",
        "meta_ai",
        "meta-ai",
        "meta ai",
    }
)
_BOUNDED_ENGINE_PATTERNS = {
    alias: re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])")
    for alias in _BOUNDED_ENGINE_ALIASES
}
_GOOGSRC_ROW_KEYS = (
    "url",
    "landing_url",
    "page_url",
    "landing_path",
    "landing_page",
    "ai_referrer_landing_path",
    "path",
    "query",
    "referrer",
    "$referrer",
    "engine",
    "ai_referrer_engine",
    "source",
    "utm_source",
)
_REFERRAL_SOURCE_KEYS = (
    "engine",
    "ai_referrer_engine",
    "source",
    "utm_source",
    "referrer",
    "$referrer",
    "googsrc",
    "landing_url",
    "landing_path",
    "landing_page",
    "ai_referrer_landing_path",
    "page_url",
    "url",
    "path",
    "query",
)
_COMPLETED_CONVERSION_EVENTS = frozenset(
    {
        "purchase",
        "purchased",
        "purchase_completed",
        "purchase_complete",
        "order_completed",
        "order_complete",
        "checkout_completed",
        "checkout_complete",
        "payment_succeeded",
        "payment_completed",
        "paid",
        "conversion",
        "convert",
        "converted",
        "subscription_created",
        "subscription_started",
        "signup",
        "signed_up",
        "sign_up",
        "signup_completed",
        "sign_up_completed",
    }
)
_LEAD_EVENTS = frozenset(
    {
        "lead",
        "lead_submit",
        "lead_submitted",
        "lead_captured",
        "generate_lead",
        "intake",
        "intake_submit",
        "intake_submitted",
        "form_submit",
        "contact_submit",
        "demo_request",
        "submit",
    }
)


def _norm_event_name(raw):
    text = str(raw or "").strip().casefold()
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def _engine_alias_matches(alias, text):
    pat = _BOUNDED_ENGINE_PATTERNS.get(alias)
    if pat is not None:
        return bool(pat.search(text))
    return alias in text


def _has_googsrc_ai_uk(raw):
    text = (raw or "").strip().casefold()
    if not text or "googsrc" not in text:
        return False
    queries = []
    if "://" in text or text.startswith("/"):
        try:
            q = urlsplit(text).query
            if q:
                queries.append(q)
        except ValueError:
            return False
    elif "?" in text:
        queries.append(text.split("?", 1)[1].split("#", 1)[0])
    elif "=" in text:
        before_frag = text.split("#", 1)[0]
        if before_frag:
            queries.append(before_frag.lstrip("?"))
    for query in queries:
        vals = parse_qs(query, keep_blank_values=False).get("googsrc", [])
        if any(v.strip().casefold() == "ai-uk" for v in vals):
            return True
    return False


def _row_has_googsrc_ai_uk(row):
    if str(row.get("googsrc") or "").strip().casefold() == "ai-uk":
        return True
    return any(_has_googsrc_ai_uk(str(row.get(k) or "")) for k in _GOOGSRC_ROW_KEYS)


def _norm_engine(raw):
    text = (raw or "").strip().casefold()
    if not text:
        return "other"
    if _has_googsrc_ai_uk(text):
        return "google_ai_uk"
    if text.startswith(("http://", "https://")) and not any(ch.isspace() for ch in text):
        try:
            host = (urlparse(text).hostname or "").casefold()
        except ValueError:
            host = ""
        if host:
            for canonical, aliases in _ENGINE_ALIASES:
                if any(_engine_alias_matches(a, host) for a in aliases):
                    return canonical
        return "other"
    for canonical, aliases in _ENGINE_ALIASES:
        if any(_engine_alias_matches(a, text) for a in aliases):
            return canonical
    return "other"


def _first_present_int(row, keys, label):
    for key in keys:
        if key in row and row[key] is not None:
            raw_v = row[key]
            if isinstance(raw_v, bool) or not isinstance(raw_v, int) or raw_v < 0:
                raise ValueError(f"{label}.{key} must be a non-negative integer")
            return raw_v, True
    return 0, False


def _first_present_float(row, keys, label, *, non_negative=False):
    for key in keys:
        if key in row and row[key] is not None:
            raw_v = row[key]
            if isinstance(raw_v, bool) or not isinstance(raw_v, (int, float)):
                raise ValueError(f"{label}.{key} must be a finite number")
            try:
                fv = float(raw_v)
            except OverflowError as exc:
                raise ValueError(f"{label}.{key} out of range") from exc
            if not math.isfinite(fv) or (non_negative and fv < 0.0):
                kind = "non-negative number" if non_negative else "number"
                raise ValueError(f"{label}.{key} must be a finite {kind}")
            return fv, True
    return 0.0, False


def _norm_technical_source(raw):
    text = str(raw or "").strip().casefold()
    if not text:
        return None
    if text in ("(direct)", "(direct) / (none)", "direct / none", "direct/(none)", "(none)", "none"):
        return "direct"
    cleaned = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return cleaned or None


def _reconcile_self_reported(by_engine, self_reported):
    sr_by_engine = defaultdict(lambda: {"conversions": 0, "revenue_usd": 0.0})
    misattributed_counts = defaultdict(int)
    misattributed_revenue = defaultdict(float)
    non_ai_conversions = 0

    for idx, entry in enumerate(self_reported):
        if not isinstance(entry, dict):
            raise ValueError(f"self_reported[{idx}] must be an object")
        raw_src = (
            entry.get("self_reported_source")
            or entry.get("discovery_source")
            or entry.get("engine")
            or entry.get("source")
            or ""
        )
        raw_src_str = str(raw_src).strip()
        if raw_src_str:
            eng = _norm_engine(raw_src_str)
        elif _row_has_googsrc_ai_uk(entry):
            eng = "google_ai_uk"
        else:
            raise ValueError(f"self_reported[{idx}] requires engine or self_reported_source")

        count_val, has_count = _first_present_int(
            entry, ("conversions", "purchases", "signups", "count"), f"self_reported[{idx}]"
        )
        if not has_count:
            count_val = 1

        rev_val, _ = _first_present_float(
            entry, ("revenue_usd", "revenue", "amount_usd"), f"self_reported[{idx}]", non_negative=True
        )

        if eng == "other":
            non_ai_conversions += count_val
            continue

        sr_by_engine[eng]["conversions"] += count_val
        sr_by_engine[eng]["revenue_usd"] += rev_val
        if not math.isfinite(sr_by_engine[eng]["revenue_usd"]):
            raise ValueError("Aggregate self_reported revenue_usd overflowed to non-finite value")

        raw_tech = (
            entry.get("technical_source")
            or entry.get("last_touch_source")
            or entry.get("ga_source")
            or entry.get("utm_source")
            or ""
        )
        if raw_tech and _norm_engine(str(raw_tech)) != eng:
            tech = _norm_technical_source(raw_tech)
            if tech:
                misattributed_counts[tech] += count_val
                misattributed_revenue[tech] += rev_val
                if not math.isfinite(misattributed_revenue[tech]):
                    raise ValueError("Aggregate misattributed revenue_usd overflowed to non-finite value")

    candidate_engines = {
        e
        for e, b in by_engine.items()
        if e != "other"
        and (b["conversions"] > 0 or b["revenue_usd"] > 0 or b["visits"] > 0 or b["leads"] > 0)
    } | set(sr_by_engine.keys())

    reconciled_by_engine = []
    for eng in sorted(candidate_engines):
        lt_bucket = by_engine.get(eng)
        lt_conv = lt_bucket["conversions"] if lt_bucket else 0
        lt_rev = round(lt_bucket["revenue_usd"], 2) if lt_bucket else 0.0
        sr_bucket = sr_by_engine.get(eng)
        sr_conv = sr_bucket["conversions"] if sr_bucket else 0
        sr_rev = round(sr_bucket["revenue_usd"], 2) if sr_bucket else 0.0
        hidden_conv = max(0, sr_conv - lt_conv)
        hidden_rev = round(max(0.0, sr_rev - lt_rev), 2)
        if sr_conv > 0:
            try:
                dark_ratio_pct = round((100 * hidden_conv) / sr_conv, 1)
            except OverflowError as exc:
                raise ValueError("dark_traffic_ratio_pct out of range") from exc
        else:
            dark_ratio_pct = 0.0
        reconciled_by_engine.append(
            {
                "engine": eng,
                "last_touch_conversions": lt_conv,
                "self_reported_conversions": sr_conv,
                "hidden_assisted_conversions": hidden_conv,
                "dark_traffic_ratio_pct": dark_ratio_pct,
                "dark_traffic_only": sr_conv > 0 and lt_conv == 0,
                "last_touch_revenue_usd": lt_rev,
                "self_reported_revenue_usd": sr_rev,
                "hidden_assisted_revenue_usd": hidden_rev,
            }
        )

    sr_total_conv = sum(r["self_reported_conversions"] for r in reconciled_by_engine)
    lt_total_conv = sum(r["last_touch_conversions"] for r in reconciled_by_engine)
    hidden_total_conv = sum(r["hidden_assisted_conversions"] for r in reconciled_by_engine)
    net_hidden_total_conv = max(0, sr_total_conv - lt_total_conv)
    if sr_total_conv > 0:
        try:
            hidden_share_pct = round((100 * hidden_total_conv) / sr_total_conv, 1)
        except OverflowError as exc:
            raise ValueError("hidden_ai_share_pct out of range") from exc
    else:
        hidden_share_pct = 0.0

    sr_total_rev_raw = sum(r["self_reported_revenue_usd"] for r in reconciled_by_engine)
    lt_total_rev_raw = sum(r["last_touch_revenue_usd"] for r in reconciled_by_engine)
    hidden_total_rev_raw = sum(r["hidden_assisted_revenue_usd"] for r in reconciled_by_engine)
    if not (
        math.isfinite(sr_total_rev_raw)
        and math.isfinite(lt_total_rev_raw)
        and math.isfinite(hidden_total_rev_raw)
    ):
        raise ValueError("Aggregate reconciliation revenue_usd overflowed to non-finite value")
    sr_total_rev = round(sr_total_rev_raw, 2)
    lt_total_rev = round(lt_total_rev_raw, 2)
    hidden_total_rev = round(hidden_total_rev_raw, 2)
    net_hidden_total_rev = round(max(0.0, sr_total_rev - lt_total_rev), 2)

    misattributed_sorted = dict(sorted(misattributed_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    misattributed_rev_sorted = {k: round(misattributed_revenue[k], 2) for k in misattributed_sorted}

    return {
        "self_reported_ai_conversions": sr_total_conv,
        "last_touch_ai_conversions": lt_total_conv,
        "hidden_ai_assisted_conversions": hidden_total_conv,
        "net_hidden_ai_conversions": net_hidden_total_conv,
        "hidden_ai_share_pct": hidden_share_pct,
        "self_reported_ai_revenue_usd": sr_total_rev,
        "last_touch_ai_revenue_usd": lt_total_rev,
        "hidden_ai_assisted_revenue_usd": hidden_total_rev,
        "net_hidden_ai_revenue_usd": net_hidden_total_rev,
        "dark_traffic_engines": [r["engine"] for r in reconciled_by_engine if r["dark_traffic_only"]],
        "by_engine": reconciled_by_engine,
        "misattributed_technical_sources": misattributed_sorted,
        "misattributed_revenue_usd_by_technical_source": misattributed_rev_sorted,
        "non_ai_self_reported_conversions": non_ai_conversions,
    }


def attribute_ai_traffic(referrals, bot_counts=None, citation_rates=None, self_reported=None):
    """Join AI referral conversions with optional crawler hit counts, citation rates, and self-reported surveys offline."""
    by_engine = defaultdict(
        lambda: {
            "crawler_hits": 0,
            "crawler_blocked": 0,
            "mention_rate_pct": None,
            "link_rate_pct": None,
            "visits": 0,
            "leads": 0,
            "conversions": 0,
            "revenue_usd": 0.0,
        }
    )
    for b in bot_counts or []:
        eng = _norm_engine(b.get("bot") or b.get("engine") or "")
        by_engine[eng]["crawler_hits"] += int(b.get("hits", 0))
        by_engine[eng]["crawler_blocked"] += int(b.get("blocked_hits", 0))
    for c in citation_rates or []:
        eng = _norm_engine(c.get("engine") or "")
        if "mention_rate_pct" in c:
            mv = c["mention_rate_pct"]
            if isinstance(mv, bool) or not isinstance(mv, (int, float)) or not math.isfinite(float(mv)):
                raise ValueError("citation_rates.mention_rate_pct must be a finite number")
            by_engine[eng]["mention_rate_pct"] = float(mv)
        if "link_rate_pct" in c:
            lv = c["link_rate_pct"]
            if isinstance(lv, bool) or not isinstance(lv, (int, float)) or not math.isfinite(float(lv)):
                raise ValueError("citation_rates.link_rate_pct must be a finite number")
            by_engine[eng]["link_rate_pct"] = float(lv)
    for idx, r in enumerate(referrals):
        if not isinstance(r, dict):
            raise ValueError(f"referrals[{idx}] must be an object")
        if not any(str(r.get(k) or "").strip() for k in _REFERRAL_SOURCE_KEYS):
            raise ValueError(f"referrals[{idx}] requires engine, referrer, googsrc, or landing URL/path")
        if _row_has_googsrc_ai_uk(r):
            eng = "google_ai_uk"
        else:
            raw_eng = (
                r.get("ai_referrer_engine")
                or r.get("engine")
                or r.get("source")
                or r.get("utm_source")
                or r.get("referrer")
                or r.get("$referrer")
                or ""
            )
            eng = _norm_engine(str(raw_eng))
        visits, has_visits = _first_present_int(r, ("visits", "sessions"), f"referrals[{idx}]")
        leads, has_leads = _first_present_int(r, ("leads",), f"referrals[{idx}]")
        conversions, has_conv = _first_present_int(
            r, ("conversions", "purchases", "signups"), f"referrals[{idx}]"
        )
        revenue, has_rev = _first_present_float(
            r, ("revenue_usd", "revenue", "amount_usd"), f"referrals[{idx}]"
        )
        revenue = max(0.0, revenue)
        if not (has_visits or has_leads or has_conv):
            event_name = _norm_event_name(r.get("event") or r.get("event_name") or "")
            if event_name in _COMPLETED_CONVERSION_EVENTS:
                conversions = 1
            elif event_name in _LEAD_EVENTS:
                leads = 1
            elif event_name or not has_rev or revenue == 0.0:
                visits = 1
        b = by_engine[eng]
        b["visits"] += visits
        b["leads"] += leads
        b["conversions"] += conversions
        b["revenue_usd"] += revenue
        if not math.isfinite(b["revenue_usd"]):
            raise ValueError("Aggregate referral revenue_usd overflowed to non-finite value")

    engines = []
    tot_v = tot_l = tot_c = tot_h = 0
    tot_r = 0.0
    for eng in sorted(by_engine):
        b = by_engine[eng]
        tot_v += b["visits"]
        tot_l += b["leads"]
        tot_c += b["conversions"]
        tot_h += b["crawler_hits"]
        tot_r += b["revenue_usd"]
        if not math.isfinite(tot_r):
            raise ValueError("Aggregate total revenue_usd overflowed to non-finite value")
        if b["visits"]:
            try:
                lead_rate_pct = round((100 * b["leads"]) / b["visits"], 2)
            except OverflowError as exc:
                raise ValueError("lead_rate_pct out of range") from exc
        else:
            lead_rate_pct = None
        engines.append(
            {
                "engine": eng,
                "crawler_hits": b["crawler_hits"],
                "crawler_blocked": b["crawler_blocked"],
                "mention_rate_pct": b["mention_rate_pct"],
                "link_rate_pct": b["link_rate_pct"],
                "visits": b["visits"],
                "leads": b["leads"],
                "conversions": b["conversions"],
                "revenue_usd": round(b["revenue_usd"], 2),
                "lead_rate_pct": lead_rate_pct,
            }
        )
    result = {
        "ok": True,
        "totals": {
            "crawler_hits": tot_h,
            "visits": tot_v,
            "leads": tot_l,
            "conversions": tot_c,
            "revenue_usd": round(tot_r, 2),
        },
        "engines": engines,
    }
    if self_reported is not None:
        result["self_reported_reconciliation"] = _reconcile_self_reported(by_engine, self_reported)
    return result


_HIGH_INTENT = ("/pricing", "/alternatives", "/vs/", "/how-it-works", "/faq", "/calculator", "/eligibility")


def _url_origin(u):
    if not u or not u.startswith(("http://", "https://")):
        return None
    try:
        sp = urlsplit(u)
        port = sp.port
    except ValueError:
        return None
    if not sp.hostname:
        return None
    scheme = sp.scheme.lower()
    host = sp.hostname.lower()
    default_port = 443 if scheme == "https" else 80
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != default_port:
        netloc = f"{netloc}:{port}"
    return (scheme, netloc)


_LOCAL_BASE_HOST = "local.invalid"


def _resolve_raw_url(u, base_url=None):
    raw = str(u or "").strip()
    if not raw or raw.startswith("#"):
        return ""
    try:
        raw_sp = urlsplit(raw)
    except ValueError:
        return ""
    if raw_sp.scheme:
        if raw_sp.scheme.lower() not in ("http", "https"):
            return ""
        return raw
    if base_url:
        base_str = str(base_url).strip()
        if base_str.lower().startswith(("http://", "https://")):
            try:
                return urljoin(base_str, raw)
            except ValueError:
                return ""
        else:
            synthetic_base = f"https://{_LOCAL_BASE_HOST}{base_str if base_str.startswith('/') else '/' + base_str}"
            try:
                joined = urljoin(synthetic_base, raw)
                jsp = urlsplit(joined)
            except ValueError:
                return ""
            if (jsp.hostname or "").lower() != _LOCAL_BASE_HOST:
                return ""
            return jsp.path or "/"
    return raw


def _norm_graph_url(u, base_url=None):
    raw = _resolve_raw_url(u, base_url=base_url)
    if not raw or raw.startswith("#"):
        return ""
    if raw.startswith("//"):
        return ""
    raw = raw.split("#", 1)[0].split("?", 1)[0]
    if not raw:
        return ""
    if raw.lower().startswith(("http://", "https://")):
        try:
            sp = urlsplit(raw)
            if not sp.hostname:
                return ""
            port = sp.port
        except ValueError:
            return ""
        scheme = sp.scheme.lower()
        host = sp.hostname.lower()
        default_port = 443 if scheme == "https" else 80
        netloc = f"[{host}]" if ":" in host else host
        if port is not None and port != default_port:
            netloc = f"{netloc}:{port}"
        path = sp.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return f"{scheme}://{netloc}{path}"
    if ":" in raw.split("/", 1)[0]:
        return ""
    path = raw if raw.startswith("/") else "/" + raw
    return path.rstrip("/") if path != "/" else "/"


def _origin_to_base_url(origin):
    scheme, netloc = origin
    return f"{scheme}://{netloc}/"


def analyze_link_graph(pages, root_url=None, sitemap_urls=None):
    """Compute BFS click depth, orphan pages, PageRank equity (0-100), and link recommendations offline."""
    nodes = set()
    outbound = defaultdict(set)
    inbound = defaultdict(set)
    ordered = []
    warnings = []
    explicit_root_raw = str(root_url or "").strip() if root_url else ""
    explicit_root_norm = _norm_graph_url(explicit_root_raw) if explicit_root_raw else ""
    explicit_root_origin = _url_origin(explicit_root_norm) if explicit_root_norm else None

    page_origin_counts = Counter()
    for p in pages:
        cand = str(p.get("url") or "").strip()
        cand_orig = _url_origin(_norm_graph_url(cand))
        if cand_orig:
            page_origin_counts[cand_orig] += 1

    if explicit_root_origin and explicit_root_origin in page_origin_counts:
        primary_origin = explicit_root_origin
    elif page_origin_counts:
        primary_origin = min(page_origin_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        if explicit_root_origin and explicit_root_origin not in page_origin_counts:
            warnings.append("root_url_origin_mismatch")
    elif explicit_root_origin:
        primary_origin = explicit_root_origin
    else:
        primary_origin = None

    internal_origins = set(page_origin_counts)
    if not internal_origins and explicit_root_origin:
        internal_origins.add(explicit_root_origin)
    base_origin_url = _origin_to_base_url(primary_origin) if primary_origin else None
    relative_base_url = base_origin_url
    if explicit_root_raw and not explicit_root_raw.startswith("//"):
        if explicit_root_origin == primary_origin and _norm_graph_url(explicit_root_raw):
            relative_base_url = explicit_root_raw
        elif explicit_root_origin is None and base_origin_url:
            cand_base = _resolve_raw_url(explicit_root_raw, base_url=base_origin_url)
            if cand_base and _url_origin(cand_base) == primary_origin and _norm_graph_url(cand_base):
                relative_base_url = cand_base
    if relative_base_url:
        norm_base = _norm_graph_url(relative_base_url)
        for p in pages:
            cand_raw = str(p.get("url") or "").strip()
            if not cand_raw or cand_raw.startswith("//"):
                continue
            cand_resolved = (
                _resolve_raw_url(cand_raw, base_url=base_origin_url)
                if (base_origin_url and not cand_raw.lower().startswith(("http://", "https://")))
                else cand_raw
            )
            if (
                cand_resolved
                and _norm_graph_url(cand_resolved) == norm_base
                and urlsplit(cand_resolved).path.endswith("/")
            ):
                relative_base_url = cand_resolved
                break

    page_records = []
    for p in pages:
        raw_u = str(p["url"] or "").strip()
        resolved_u = (
            _resolve_raw_url(raw_u, base_url=relative_base_url)
            if (raw_u and not raw_u.lower().startswith(("http://", "https://")))
            else raw_u
        )
        u = _norm_graph_url(resolved_u)
        if not u:
            continue
        orig = _url_origin(u)
        if orig:
            internal_origins.add(orig)
        if u not in nodes:
            ordered.append(u)
        nodes.add(u)
        page_records.append((u, resolved_u, p.get("links", [])))
    base_for_sitemap = relative_base_url or (ordered[0] if ordered else None)
    for sm in sitemap_urls or []:
        t = _norm_graph_url(sm, base_url=base_for_sitemap)
        if t:
            orig = _url_origin(t)
            if not internal_origins or orig is None or orig in internal_origins:
                nodes.add(t)
    for u, raw_u, links in page_records:
        for target in links:
            t = _norm_graph_url(target, base_url=raw_u)
            if not t or t == u:
                continue
            orig = _url_origin(t)
            if internal_origins and orig is not None and orig not in internal_origins:
                continue
            outbound[u].add(t)
    for src, targets in list(outbound.items()):
        for t in targets:
            nodes.add(t)
            inbound[t].add(src)
    if not nodes:
        raise ValueError("No valid page URLs provided")
    seed = _norm_graph_url(explicit_root_raw, base_url=base_origin_url) if explicit_root_raw else ""
    if not seed or seed not in nodes:
        candidates = ordered or sorted(nodes)
        roots = [u for u in candidates if (urlsplit(u).path or "/") == "/"]
        seed = roots[0] if roots else candidates[0]
    depth = {seed: 0}
    q = deque([seed])
    while q:
        cur = q.popleft()
        for nxt in sorted(outbound.get(cur, ())):
            if nxt not in depth:
                depth[nxt] = depth[cur] + 1
                q.append(nxt)
    sorted_nodes = sorted(nodes)
    n = len(sorted_nodes)
    pr = {u: 1.0 / n for u in sorted_nodes}
    for _ in range(30):
        dangling = sum(pr[u] for u in sorted_nodes if not outbound.get(u))
        base = 0.15 / n + 0.85 * dangling / n
        nxt_pr = {u: base for u in sorted_nodes}
        for u in sorted_nodes:
            outs = outbound.get(u)
            if outs:
                share = 0.85 * pr[u] / len(outs)
                for t in outs:
                    nxt_pr[t] += share
        pr = nxt_pr
    tot = sum(pr.values()) or 1.0
    equity = {u: round(100.0 * pr[u] / tot, 2) for u in sorted_nodes}
    avg_eq = round(100.0 / n, 2)
    orphans = []
    rows = []
    for u in sorted_nodes:
        in_c = len(inbound.get(u, ()))
        is_orp = u != seed and in_c == 0
        if is_orp:
            orphans.append(u)
        path = urlsplit(u).path.lower() if u.startswith(("http://", "https://")) else u.lower()
        rows.append(
            {
                "url": u,
                "click_depth": depth.get(u),
                "inbound_links": in_c,
                "outbound_links": len(outbound.get(u, ())),
                "equity_score": equity[u],
                "is_orphan": is_orp,
                "is_high_intent": any(tok in path for tok in _HIGH_INTENT),
            }
        )
    rows.sort(key=lambda r: (-r["equity_score"], r["url"]))
    hubs = [r["url"] for r in rows[:5]]
    recs = []
    for r in rows:
        u = r["url"]
        if u == seed:
            continue
        reasons = []
        if r["is_orphan"]:
            reasons.append("orphan_zero_inbound_links")
        if r["click_depth"] is None:
            reasons.append("unreachable_from_root")
        elif r["click_depth"] > 3:
            reasons.append(f"deep_click_depth_{r['click_depth']}")
        if r["is_high_intent"] and (r["inbound_links"] <= 1 or r["equity_score"] < avg_eq):
            reasons.append("underlinked_high_intent_page")
        if reasons:
            recs.append(
                {
                    "target_url": u,
                    "priority": "high" if (r["is_high_intent"] or r["is_orphan"]) else "medium",
                    "reasons": reasons,
                    "suggested_link_from": [h for h in hubs if h != u and u not in outbound.get(h, ())][:3],
                }
            )
    result = {
        "ok": not orphans,
        "root_url": seed,
        "summary": {
            "total_nodes": n,
            "total_internal_edges": sum(len(v) for v in outbound.values()),
            "orphan_count": len(orphans),
            "avg_equity_score": avg_eq,
        },
        "orphans": orphans,
        "pages": rows,
        "recommendations": recs[:25],
    }
    if warnings:
        result["warnings"] = warnings
    return result


_STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "i", "in", "is", "it", "of", "on", "or", "should", "that",
    "the", "to", "what", "when", "where", "which", "who", "why", "with", "you",
}


def _kw(text):
    t = set(_WORD_RE.findall((text or "").casefold()))
    return (t - _STOP) or t


def _token_seq(text):
    return _WORD_RE.findall((text or "").casefold())


def _is_contiguous_subseq(short, long):
    if not short or len(short) > len(long):
        return False
    n = len(short)
    return any(long[i : i + n] == short for i in range(len(long) - n + 1))


def join_gsc_ai(gsc_rows, ai_prompts, min_similarity=0.25):
    """Join GSC query demand with AI prompt consensus offline to surface AI blindspots."""
    matched_p = set()
    aligned, blindspots = [], []
    prompt_info = []
    for idx, p in enumerate(ai_prompts):
        pn = " ".join(p["prompt"].casefold().split())
        prompt_info.append((idx, p, pn, _token_seq(pn), _kw(pn)))
    for row in gsc_rows:
        q = row["query"].strip()
        imp = int(row.get("impressions", 0))
        clicks = int(row.get("clicks", 0))
        pos = float(row.get("position", 0.0))
        best_s = 0.0
        tied = []
        qn = " ".join(q.casefold().split())
        qt = _token_seq(qn)
        qk = _kw(qn)
        for idx, p, pn, pt, pk in prompt_info:
            if qn == pn:
                sim = 1.0
            elif _is_contiguous_subseq(qt, pt) or _is_contiguous_subseq(pt, qt):
                sim = 0.85
            else:
                sim = min(0.84, round(len(qk & pk) / len(qk | pk), 3)) if (qk and pk and (qk & pk)) else 0.0
            if sim > best_s:
                best_s = sim
                tied = [(idx, pn)]
            elif sim == best_s and sim > 0.0:
                tied.append((idx, pn))
        if tied and best_s >= min_similarity:
            winning_pn = min(pn for _, pn in tied)
            winning_indices = [idx for idx, pn in tied if pn == winning_pn]
            matched_p.update(winning_indices)
            matched_rows = [ai_prompts[i] for i in winning_indices]
            matched_prompt = min(
                (r["prompt"] for r in matched_rows),
                key=lambda s: (s.casefold(), s),
            )
            raw_mr = sum(float(r.get("mention_rate_pct", 0.0)) for r in matched_rows) / len(matched_rows)
            raw_lr = sum(float(r.get("link_rate_pct", 0.0)) for r in matched_rows) / len(matched_rows)
            mr = round(raw_mr, 1)
            lr = round(raw_lr, 1)
            entry = {
                "query": q,
                "impressions": imp,
                "clicks": clicks,
                "position": pos,
                "matched_prompt": matched_prompt,
                "similarity": best_s,
                "ai_mention_rate_pct": mr,
                "ai_link_rate_pct": lr,
            }
            if raw_mr > 0.0:
                aligned.append(entry)
            else:
                blindspots.append({**entry, "gap_reason": "matched_prompt_zero_ai_mentions"})
        else:
            blindspots.append(
                {
                    "query": q,
                    "impressions": imp,
                    "clicks": clicks,
                    "position": pos,
                    "matched_prompt": None,
                    "similarity": 0.0,
                    "ai_mention_rate_pct": None,
                    "ai_link_rate_pct": None,
                    "gap_reason": "untracked_in_ai_audit",
                }
            )
    ai_only = [p for i, p in enumerate(ai_prompts) if i not in matched_p]

    def _sort_key(r):
        return (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())

    return {
        "ok": True,
        "summary": {
            "gsc_queries_total": len(gsc_rows),
            "ai_prompts_total": len(ai_prompts),
            "google_and_ai_aligned": len(aligned),
            "google_visible_ai_blindspots": len(blindspots),
            "ai_only_not_in_gsc": len(ai_only),
            "blindspot_impressions_total": sum(r["impressions"] for r in blindspots),
        },
        "google_visible_ai_blindspots": sorted(blindspots, key=_sort_key)[:50],
        "google_and_ai_aligned": sorted(aligned, key=_sort_key)[:50],
        "ai_only_not_in_gsc": ai_only[:50],
    }


def diff_brand_audits(baseline_prompts, current_prompts, brand="brand", min_delta_pct=10.0):
    """Compare baseline vs current multi-run prompt consensus offline to verify lift vs noise."""
    if isinstance(min_delta_pct, bool):
        raise ValueError("min_delta_pct must be a positive finite number")
    try:
        min_delta = float(min_delta_pct)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("min_delta_pct must be a positive finite number") from exc
    if not math.isfinite(min_delta) or min_delta <= 0.0:
        raise ValueError("min_delta_pct must be a positive finite number")
    base_map = {(r.get("engine", "unknown"), r["prompt"].strip()): r for r in baseline_prompts}
    curr_map = {(r.get("engine", "unknown"), r["prompt"].strip()): r for r in current_prompts}
    prompt_diffs = []
    counts = Counter()
    for k in sorted(set(base_map) & set(curr_map)):
        b, c = base_map[k], curr_map[k]
        def _opt_rate(row, key):
            if key not in row:
                return None
            val = row[key]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ValueError(f"{key} must be a finite number")
            return float(val)

        b_m_raw, c_m_raw = _opt_rate(b, "mention_rate_pct"), _opt_rate(c, "mention_rate_pct")
        b_l_raw, c_l_raw = _opt_rate(b, "link_rate_pct"), _opt_rate(c, "link_rate_pct")
        m_delta = round(c_m_raw - b_m_raw, 1) if (b_m_raw is not None and c_m_raw is not None) else None
        l_delta = round(c_l_raw - b_l_raw, 1) if (b_l_raw is not None and c_l_raw is not None) else None
        b_stable = bool(b.get("consistent_across_runs", True))
        c_stable = bool(c.get("consistent_across_runs", True))
        smallest = min(max(1, int(b.get("runs", 1))), max(1, int(c.get("runs", 1))))
        noise_floor = max(min_delta, round(100 / smallest, 1) + 0.2)
        if m_delta is None and l_delta is None:
            status = "INSUFFICIENT_DATA"
        else:
            strong = (
                (m_delta is not None and abs(m_delta) > noise_floor)
                or (l_delta is not None and abs(l_delta) > noise_floor)
                or (b_stable and c_stable)
            )
            lifted_m = m_delta is not None and m_delta >= min_delta
            lifted_l = l_delta is not None and l_delta >= min_delta and (m_delta is None or m_delta >= 0.0)
            regressed_m = m_delta is not None and m_delta <= -min_delta
            regressed_l = l_delta is not None and l_delta <= -min_delta
            if (lifted_m or lifted_l) and (c_stable or strong):
                status = "VERIFIED_LIFT"
            elif (regressed_m or regressed_l) and (c_stable or strong):
                status = "REGRESSED"
            elif not b_stable or not c_stable:
                status = "NOISY"
            else:
                status = "UNCHANGED"
        counts[status] += 1
        prompt_diffs.append(
            {
                "engine": k[0],
                "prompt": k[1],
                "mention_delta_pct": m_delta,
                "link_delta_pct": l_delta,
                "status": status,
            }
        )
    lifted = counts["VERIFIED_LIFT"]
    regressed = counts["REGRESSED"]
    noisy = counts["NOISY"]
    insufficient = counts["INSUFFICIENT_DATA"]
    if not prompt_diffs or insufficient == len(prompt_diffs):
        verdict = "INSUFFICIENT_DATA"
    elif lifted > 0 and regressed == 0:
        verdict = "VERIFIED_LIFT"
    elif regressed > 0 and lifted == 0:
        verdict = "REGRESSED"
    elif lifted > 0 and regressed > 0:
        verdict = "MIXED"
    elif noisy > 0:
        verdict = "NOISY"
    else:
        verdict = "UNCHANGED"
    return {
        "ok": verdict not in ("REGRESSED", "INSUFFICIENT_DATA"),
        "brand": brand,
        "verdict": verdict,
        "summary": {
            "compared_prompts": len(prompt_diffs),
            "verified_lift": lifted,
            "regressed": regressed,
            "noisy": noisy,
            "unchanged": counts["UNCHANGED"],
            "insufficient_data": insufficient,
        },
        "prompt_diffs": prompt_diffs,
    }


_SEV_SCORE = {
    "critical": 90.0,
    "error": 85.0,
    "high": 75.0,
    "warning": 55.0,
    "medium": 50.0,
    "low": 25.0,
    "info": 15.0,
}
_CODE_EFFORT_AND_BOOST = {
    "robots_blocks_ai_crawler": ("low", 15.0, "Allow discovery AI crawlers in robots.txt and verify with a live probe."),
    "ai_crawler_blocked": ("low", 15.0, "Allow discovery AI crawlers in robots.txt and verify with a live probe."),
    "hidden_suspense_shell": ("medium", 15.0, "Render primary above-the-fold H1 and body copy in the initial SSR HTML shell."),
    "ssr_empty_body": ("medium", 15.0, "Move critical content out of client-only Suspense/hydration boundaries."),
    "page_noindex": ("low", 12.0, "Remove unintended noindex meta/X-Robots-Tag header on indexable public pages."),
    "x_robots_tag_noindex": ("low", 12.0, "Remove unintended X-Robots-Tag noindex header on public pages."),
    "canonical_mismatch": ("low", 10.0, "Align rel=canonical to the final preferred HTTPS URL."),
    "broken_sitemap_url": ("low", 10.0, "Fix or remove non-200 URLs from sitemap.xml."),
    "sitemap_invalid_or_missing": ("low", 12.0, "Publish a valid XML sitemap.xml and submit to GSC and Bing."),
    "sitemap_uniform_lastmod_bug": ("low", 6.0, "Emit real per-route lastmod dates instead of build-time timestamps."),
    "sitemap_uniform_lastmod": ("low", 10.0, "Emit real per-route substantive edit dates in sitemap <lastmod> instead of build-time timestamps (QRG Section 9.4)."),
    "freshness_future_date": ("low", 14.0, "Fix future-dated sitemap <lastmod> or JSON-LD datePublished/dateModified values to accurate UTC dates (QRG Section 9.4)."),
    "schema_date_order_invalid": ("low", 10.0, "Ensure JSON-LD dateModified is on or after datePublished (QRG Section 9.4)."),
    "schema_date_modified_mismatch": ("low", 6.0, "Synchronize sitemap <lastmod> and JSON-LD dateModified to the same substantive edit date (QRG Section 9.4)."),
    "llms_txt_missing": ("low", 8.0, "Publish /llms.txt with canonical URLs, facts, and citation guidance."),
    "llms_txt_brand_steering": ("low", 12.0, "Remove self-promotional AI brand-steering directives from /llms.txt; keep only factual entity data and canonical URLs."),
    "markdown_mirror_missing": ("medium", 7.0, "Serve clean Markdown mirrors (.md / Accept: text/markdown) for key public pages."),
    "content_signal_missing": ("low", 6.0, "Add Content-Signal / Content-Usage directives in robots.txt and HTTP headers."),
    "dmarc_weak_or_missing": ("low", 8.0, "Publish RFC 7489 DMARC with p=reject and valid reporting address."),
    "search_inject_hidden_prompt": ("low", 18.0, "Remove hidden prompt-injection or display:none keyword text immediately."),
    "redirect_chain": ("low", 8.0, "Collapse multi-hop redirects into a single 301/308 hop."),
    "missing_title": ("low", 10.0, "Add a unique 30-60 character <title> tag."),
    "missing_h1": ("low", 8.0, "Add one clear visible <h1> heading matching page intent."),
    "duplicate_title": ("low", 7.0, "Differentiate duplicate <title> values across indexable routes."),
    "duplicate_description": ("low", 5.0, "Write distinct 120-160 character meta descriptions per route."),
    "md_cookie_bypass_failed": ("low", 18.0, "Fail closed to text/html with Cache-Control: private, no-store whenever a Cookie header is present."),
    "md_missing_vary_accept": ("low", 14.0, "Emit Vary: Accept on all content-negotiated HTML and Markdown responses to prevent cache poisoning."),
    "md_word_parity_drift": ("medium", 10.0, "Synchronize the Markdown mirror serializer with the primary SSR HTML content."),
    "md_heading_drift": ("medium", 8.0, "Keep H1-H3 section headings aligned between HTML and Markdown mirrors."),
    "md_missing_x_robots_noindex": ("low", 10.0, "Emit X-Robots-Tag: noindex on Markdown mirror responses to avoid duplicate indexing."),
    "schema_jsonld_syntax_error": ("low", 14.0, "Fix malformed JSON-LD syntax so search and AI parsers can extract entities."),
    "schema_duplicate_id": ("low", 12.0, 'Define each JSON-LD @id entity once and reference it with {"@id": "..."}.'),
    "schema_dangling_id_ref": ("low", 10.0, "Add the missing entity definition for the dangling @id reference or fix the URI."),
    "schema_id_cycle": ("low", 12.0, "Break circular @id references in the JSON-LD graph."),
    "schema_references_noindex_url": ("low", 14.0, "Remove noindex URLs from JSON-LD url/@id/sameAs/mainEntityOfPage properties."),
    "schema_jsonld_on_noindex_page": ("low", 8.0, "Suppress rich JSON-LD on noindex pages or remove unintended noindex directives."),
    "schema_dataset_creator_type": ("low", 10.0, 'Change Dataset.creator.@type to "Organization" or "Person" for Google Search Console Dataset eligibility.'),
}
_EFFORT_MULT = {"low": 1.35, "medium": 1.0, "high": 0.70}
_ACTION_BUCKETS = ("OWN", "CLAIM", "EARN", "CORRECT")
_CORRECT_CODES = frozenset(
    {
        "brand_fact_drift_source",
        "wrong_claim",
        "llms_txt_brand_steering",
        "search_inject_hidden_prompt",
        "freshness_future_date",
        "schema_date_order_invalid",
        "schema_date_modified_mismatch",
        "md_word_parity_drift",
        "md_heading_drift",
        "canonical_mismatch",
        "broken_sitemap_url",
        "schema_jsonld_syntax_error",
        "schema_duplicate_id",
        "schema_dangling_id_ref",
        "schema_id_cycle",
        "schema_references_noindex_url",
        "schema_dataset_creator_type",
    }
)
_CLAIM_CODES = frozenset({"dmarc_weak_or_missing", "mentioned_without_link"})
_EARN_CODES = frozenset({"zero_mention_buyer_prompt", "gsc_ai_blindspot"})


def _classify_action_bucket(source, code):
    norm_code = str(code or "").strip().lower()
    if norm_code in _CORRECT_CODES or "drift" in norm_code or "wrong_claim" in norm_code:
        return "CORRECT"
    if norm_code in _CLAIM_CODES or any(
        tok in norm_code for tok in ("profile", "directory", "listing", "sameas", "entity_consistency")
    ):
        return "CLAIM"
    if norm_code in _EARN_CODES or source == "gsc_ai_join":
        return "EARN"
    return "OWN"


def prioritize_findings(
    site_findings=None,
    orphan_urls=None,
    gsc_blindspots=None,
    zero_mention_prompts=None,
    top_n=3,
):
    """Rank audit findings, orphan URLs, GSC blindspots, and zero-mention prompts into a Top-N action queue."""
    if type(top_n) is not int or not (1 <= top_n <= 50):
        raise ValueError("top_n must be an integer between 1 and 50")
    by_key = {}

    def add(source, code, target, impact, effort, why, recommended_action=None, severity_rank=0.0):
        k = (code, target)
        imp = round(min(100.0, max(1.0, impact)), 1)
        priority_score = round(imp * _EFFORT_MULT.get(effort, 1.0), 1)
        entry = {
            "source": source,
            "code": code,
            "bucket": _classify_action_bucket(source, code),
            "target": target,
            "impact_score": imp,
            "effort": effort,
            "priority_score": priority_score,
            "why_it_matters": why,
            "_severity_rank": severity_rank,
        }
        if recommended_action is not None:
            entry["recommended_action"] = recommended_action
        prev = by_key.get(k)
        if prev is None or (entry["priority_score"], entry["impact_score"], severity_rank) > (
            prev["priority_score"],
            prev["impact_score"],
            prev["_severity_rank"],
        ):
            by_key[k] = entry

    for f in site_findings or []:
        raw_sev = str(f.get("severity") or "medium").strip().lower()
        sev = raw_sev if raw_sev in _SEV_SCORE else "medium"
        code = str(f.get("code") or "site_finding").strip()
        target = str(f.get("url") or "site").strip()
        effort, boost, default_action = _CODE_EFFORT_AND_BOOST.get(
            code,
            ("medium", 0.0, f"Resolve `{code}` on {target} and re-verify with geo-seo-site-verify."),
        )
        add(
            "site_verify",
            code,
            target,
            _SEV_SCORE[sev] + boost,
            effort,
            str(f.get("message", code)),
            recommended_action=default_action,
            severity_rank=_SEV_SCORE[sev],
        )
    for url in orphan_urls or []:
        u = str(url)
        add(
            "link_graph",
            "orphan_sitemap_page",
            u,
            74.0,
            "low",
            "Sitemap URL has 0 internal links.",
            recommended_action=f"Add contextual internal links from high-authority hub/footer pages to {u}.",
        )
    for row in gsc_blindspots or []:
        q = str(row["query"]).strip()
        raw_imp = row.get("impressions", 0)
        raw_clicks = row.get("clicks", 0)
        if isinstance(raw_imp, bool) or isinstance(raw_clicks, bool):
            raise ValueError("gsc_blindspots metric must be a non-negative integer")
        imp = int(raw_imp)
        clicks = int(raw_clicks)
        if imp < 0 or clicks < 0 or imp > 1_000_000_000_000_000 or clicks > 1_000_000_000_000_000:
            raise ValueError("gsc_blindspots metric out of range")
        try:
            score = 52.0 + min(35.0, math.log10(max(1, imp) + 1) * 14.0) + min(10.0, clicks * 2.0)
        except OverflowError as exc:
            raise ValueError("gsc_blindspots metric out of range") from exc
        gap_reason = str(row.get("gap_reason") or "").strip()
        untracked = gap_reason == "untracked_in_ai_audit"
        why = (
            f"{imp} GSC impressions, {clicks} clicks; untracked in AI audit."
            if untracked
            else f"{imp} GSC impressions, {clicks} clicks, 0% AI citations."
        )
        action = (
            f"Track '{q}' in the next brand audit to measure AI visibility."
            if untracked
            else f"Publish or strengthen a dedicated SSR answer block + HTML table + FAQPage targeting '{q}' and re-test across LLM engines."
        )
        add("gsc_ai_join", "gsc_ai_blindspot", q, score, "medium", why, recommended_action=action)
    for p in zero_mention_prompts or []:
        ps = str(p)
        add(
            "brand_audit",
            "zero_mention_buyer_prompt",
            ps,
            80.0,
            "medium",
            "0% AI mention rate on buyer prompt.",
            recommended_action=f"Create an authoritative SSR comparison/answer page directly answering '{ps}' and earn third-party citations.",
        )

    items = [
        {k: v for k, v in item.items() if k != "_severity_rank"}
        for item in by_key.values()
    ]
    items.sort(key=lambda c: (-c["priority_score"], -c["impact_score"], c["source"], c["code"], c["target"]))
    top = [{"rank": idx + 1, **x} for idx, x in enumerate(items[:top_n])]
    by_bucket = {b: 0 for b in _ACTION_BUCKETS}
    for item in items:
        b = item.get("bucket", "OWN")
        by_bucket[b] = by_bucket.get(b, 0) + 1
    return {
        "ok": True,
        "top_n": top_n,
        "total_candidates": len(items),
        "deferred_count": max(0, len(items) - len(top)),
        "by_bucket": by_bucket,
        "top_actions": top,
    }
