"""Standalone offline audit helpers for geo-seo-mcp (brand consensus, GSC mining, AI bot logs)."""

import json
import re
from collections import Counter, defaultdict
from urllib.parse import urlparse, urlsplit

LONG_CONVERSATIONAL_REGEX = r"^(\S+\s){6,}\S+$"
QUESTION_PREFIX_REGEX = r"^(who|what|when|where|why|how|which|can|should|does|is|are)\b"

_LONG_RE = re.compile(LONG_CONVERSATIONAL_REGEX)
_QUESTION_RE = re.compile(QUESTION_PREFIX_REGEX, re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+")
_PRICE_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?")

BOT_PATTERNS = (
    ("OAI-SearchBot", "openai_search", re.compile(r"OAI-SearchBot", re.I)),
    ("ChatGPT-User", "openai_live_fetch", re.compile(r"ChatGPT-User", re.I)),
    ("GPTBot", "openai_training", re.compile(r"GPTBot", re.I)),
    ("Perplexity-User", "perplexity_live_fetch", re.compile(r"Perplexity-User", re.I)),
    ("PerplexityBot", "perplexity_search", re.compile(r"PerplexityBot", re.I)),
    ("Claude-SearchBot", "anthropic_search", re.compile(r"Claude-SearchBot", re.I)),
    ("Claude-User", "anthropic_live_fetch", re.compile(r"Claude-User", re.I)),
    ("ClaudeBot", "anthropic_crawler", re.compile(r"ClaudeBot|anthropic-ai", re.I)),
    ("Google-Extended", "google_ai", re.compile(r"Google-Extended", re.I)),
    ("Googlebot", "google_search", re.compile(r"Googlebot", re.I)),
    ("Bingbot", "bing_search", re.compile(r"bingbot", re.I)),
    ("Applebot-Extended", "apple_ai", re.compile(r"Applebot-Extended", re.I)),
    ("GrokAgent", "xai_live_fetch", re.compile(r"GrokAgent|xAI-Bot", re.I)),
    ("Meta-ExternalAgent", "meta_ai", re.compile(r"Meta-ExternalAgent", re.I)),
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
    "ClaudeBot",
    "Googlebot",
    "Bingbot",
    "GrokAgent",
}
COMBINED_LOG_RE = re.compile(
    r'"(?P<method>[A-Z]+)\s+(?P<path>\S+)\s+HTTP/[^"]+"\s+(?P<status>\d{3})\s+\S+\s+"[^"]*"\s+"(?P<ua>[^"]*)"'
)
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
        return whole if set(frac) <= {"0"} else f"{whole}.{frac}"
    return digits


def score_brand_audit(
    brand,
    answers,
    brand_hosts=None,
    canonical_boilerplate=None,
    expected_prices=None,
    forbidden_claims=None,
):
    hosts = [h.strip().casefold() for h in (brand_hosts or [])]
    exp_prices = {_norm_price(p) for p in (expected_prices or []) if _norm_price(p)}
    forbidden = list(forbidden_claims or [])

    by_engine = defaultdict(list)
    by_prompt = defaultdict(list)
    offending = defaultdict(lambda: {"count": 0, "reasons": set()})
    findings = []

    for idx, row in enumerate(answers):
        prompt = row["prompt"].strip()
        engine = row.get("engine", "unknown").strip()
        text = row.get("answer", "")
        cited = row.get("cited_urls", [])

        mentioned = brand.casefold() in text.casefold()
        linked = any(_host_matches(u, hosts) for u in cited) if hosts else False
        overlap = None
        if canonical_boilerplate:
            bp = " ".join(canonical_boilerplate.split())
            if bp.casefold() in " ".join(text.split()).casefold():
                overlap = 100.0
            else:
                bt = _tokens(bp)
                overlap = round(100.0 * len(bt & _tokens(text)) / len(bt), 1) if bt else 0.0

        found_prices = [_norm_price(m.group(0)) for m in _PRICE_RE.finditer(text)]
        bad_prices = sorted({p for p in found_prices if p and p not in exp_prices}) if exp_prices else []
        bad_claims = [c for c in forbidden if c.casefold() in text.casefold()]
        third_party = [u for u in cited if not _host_matches(u, hosts)]

        issues = []
        if bad_prices:
            issues.append(f"unexpected_prices:{','.join('$' + p for p in bad_prices)}")
        if bad_claims:
            issues.append(f"forbidden_claims:{','.join(bad_claims)}")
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

        rec = {
            "mentioned": mentioned,
            "linked": linked,
            "overlap": overlap,
            "has_drift": bool(issues),
        }
        by_engine[engine].append(rec)
        by_prompt[(engine, prompt)].append(rec)

    engine_summary = []
    for engine in sorted(by_engine):
        items = by_engine[engine]
        total = len(items)
        overlaps = [r["overlap"] for r in items if r["overlap"] is not None]
        engine_summary.append(
            {
                "engine": engine,
                "runs": total,
                "mention_rate_pct": round(100.0 * sum(r["mentioned"] for r in items) / total, 1),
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
        l_hits = sum(r["linked"] for r in items)
        prompt_consensus.append(
            {
                "engine": engine,
                "prompt": prompt,
                "runs": total,
                "mention_rate_pct": round(100.0 * m_hits / total, 1),
                "link_rate_pct": round(100.0 * l_hits / total, 1),
                "consistent_across_runs": m_hits in (0, total),
            }
        )

    return {
        "ok": not findings,
        "brand": brand,
        "total_runs": len(answers),
        "engine_summary": engine_summary,
        "prompt_consensus": prompt_consensus,
        "drift_findings": findings,
        "correction_targets": [
            {"url": u, "drift_citations": info["count"], "reasons": sorted(info["reasons"])}
            for u, info in sorted(offending.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
        ],
    }


def mine_gsc_queries(rows, custom_regex=None):
    custom_re = re.compile(custom_regex, re.IGNORECASE) if custom_regex else None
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

    key = lambda r: (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())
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
        "top_buyer_candidates": sorted(combined.values(), key=key)[:50],
    }


def analyze_bot_logs(lines):
    total = parsed = bot_hits = 0
    stats = defaultdict(
        lambda: {"role": "", "hits": 0, "s2xx": 0, "s3xx": 0, "s4xx": 0, "s5xx": 0, "blocked": 0, "paths": Counter()}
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
                ua = (
                    obj.get("user_agent")
                    or obj.get("userAgent")
                    or obj.get("requestUserAgent")
                    or (obj.get("proxy") or {}).get("userAgent")
                    or ""
                )
                status = int(obj.get("status") or obj.get("statusCode") or obj.get("responseStatusCode") or 0)
                path = urlsplit(str(obj.get("path") or obj.get("requestPath") or obj.get("url") or "/")).path or "/"
                rec = (path, status, str(ua))
        else:
            m = COMBINED_LOG_RE.search(s)
            if m:
                rec = (urlsplit(m.group("path")).path or "/", int(m.group("status")), m.group("ua"))
        if rec is None:
            continue
        parsed += 1
        path, status, ua = rec
        bot, role = None, None
        for bname, brole, pat in BOT_PATTERNS:
            if pat.search(ua):
                bot, role = bname, brole
                break
        if not bot:
            continue
        bot_hits += 1
        e = stats[bot]
        e["role"] = role
        e["hits"] += 1
        if 200 <= status < 300:
            e["s2xx"] += 1
        elif 300 <= status < 400:
            e["s3xx"] += 1
        elif 400 <= status < 500:
            e["s4xx"] += 1
        elif 500 <= status < 600:
            e["s5xx"] += 1
        if status in BLOCK_STATUSES:
            e["blocked"] += 1
        e["paths"][path] += 1

    bots_out, alerts = [], []
    for bot in sorted(stats, key=lambda b: (-stats[b]["hits"], b)):
        e = stats[bot]
        bpct = round(100.0 * e["blocked"] / e["hits"], 1) if e["hits"] else 0.0
        bots_out.append(
            {
                "bot": bot,
                "role": e["role"],
                "hits": e["hits"],
                "status_2xx": e["s2xx"],
                "status_3xx": e["s3xx"],
                "status_4xx": e["s4xx"],
                "status_5xx": e["s5xx"],
                "blocked_hits": e["blocked"],
                "blocked_rate_pct": bpct,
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
                    "severity": "error" if bpct >= 25.0 else "warning",
                }
            )
    return {
        "ok": not alerts,
        "total_lines": total,
        "parsed_lines": parsed,
        "ai_search_bot_hits": bot_hits,
        "bots": bots_out,
        "silent_block_alerts": alerts,
    }
