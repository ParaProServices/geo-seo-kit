"""Standalone offline audit helpers for geo-seo-mcp (brand consensus, GSC mining, AI bot logs)."""

import json
import math
import re
from collections import Counter, defaultdict, deque
from urllib.parse import urljoin, urlparse, urlsplit

LONG_CONVERSATIONAL_REGEX = r"^\S+(?:\s+\S+){6,}$"
QUESTION_PREFIX_REGEX = r"^(who|what|when|where|why|how|which|can|should|does|is|are)\b"

_LONG_RE = re.compile(LONG_CONVERSATIONAL_REGEX)
_QUESTION_RE = re.compile(QUESTION_PREFIX_REGEX, re.IGNORECASE)
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_PRICE_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?")

BOT_PATTERNS = (
    ("OAI-SearchBot", "openai_search", re.compile(r"OAI-SearchBot", re.I)),
    ("ChatGPT-User", "openai_live_fetch", re.compile(r"ChatGPT-User", re.I)),
    ("GPTBot", "openai_training", re.compile(r"GPTBot", re.I)),
    ("Perplexity-User", "perplexity_live_fetch", re.compile(r"Perplexity-User", re.I)),
    ("PerplexityBot", "perplexity_search", re.compile(r"PerplexityBot", re.I)),
    ("Claude-SearchBot", "anthropic_search", re.compile(r"Claude-SearchBot", re.I)),
    ("Claude-User", "anthropic_live_fetch", re.compile(r"Claude-User", re.I)),
    ("Claude-Code", "anthropic_coding_agent", re.compile(r"Claude-Code|ClaudeCode", re.I)),
    ("ClaudeBot", "anthropic_crawler", re.compile(r"ClaudeBot|anthropic-ai", re.I)),
    # Google renamed the NotebookLM fetcher. Its user-triggered fetchers list (checked
    # 2026-12-16) names Google-GeminiNotebook and shows Google-NotebookLM as the "Former
    # agent (supported until August 2026)"; the old token stays so historical logs match.
    # https://developers.google.com/crawling/docs/crawlers-fetchers/google-user-triggered-fetchers
    ("Google-GeminiNotebook", "google_gemini_notebook", re.compile(r"Google-GeminiNotebook", re.I)),
    ("Google-NotebookLM", "google_notebooklm", re.compile(r"Google-NotebookLM", re.I)),
    ("Google-Extended", "google_ai", re.compile(r"Google-Extended", re.I)),
    ("Googlebot", "google_search", re.compile(r"Googlebot", re.I)),
    ("Bingbot", "bing_search", re.compile(r"bingbot", re.I)),
    ("Applebot-Extended", "apple_ai", re.compile(r"Applebot-Extended", re.I)),
    ("GrokAgent", "xai_live_fetch", re.compile(r"GrokAgent|xAI-Bot", re.I)),
    ("Meta-ExternalFetcher", "meta_live_fetch", re.compile(r"Meta-ExternalFetcher", re.I)),
    ("Meta-ExternalAgent", "meta_ai", re.compile(r"Meta-ExternalAgent", re.I)),
    ("YouBot", "you_search", re.compile(r"YouBot", re.I)),
    ("DuckAssistBot", "duckduckgo_ai", re.compile(r"DuckAssistBot", re.I)),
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
    "ClaudeBot",
    "Google-GeminiNotebook",
    "Google-NotebookLM",
    "Googlebot",
    "Bingbot",
    "GrokAgent",
    "Meta-ExternalFetcher",
    "YouBot",
    "DuckAssistBot",
    "ExaSearchBot",
}
COMBINED_LOG_RE = re.compile(
    r'(?:^(?P<ip>\S+)\s+\S+\s+\S+\s+\[[^\]]+\]\s+)?'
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


def score_brand_audit(
    brand,
    answers,
    brand_hosts=None,
    canonical_boilerplate=None,
    expected_prices=None,
    forbidden_claims=None,
):
    hosts = [h.strip().casefold() for h in (brand_hosts or [])]
    brand_clean = brand.strip()
    brand_re = _mention_pattern(brand_clean) if brand_clean else None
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

        mentioned = bool(brand_re.search(text.casefold())) if brand_re else False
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
    if custom_regex:
        try:
            custom_re = re.compile(custom_regex, re.IGNORECASE)
        except (re.error, OverflowError) as exc:
            raise ValueError(f"Invalid custom_regex: {exc}") from None
    else:
        custom_re = None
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
            if str(k).lower() == target and v is not None and str(v).strip():
                return str(v).strip()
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


def analyze_bot_logs(lines):
    total = parsed = bot_hits = 0
    hallucinated_404s = Counter()
    cf_categories = Counter()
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
                    or "/"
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
                rec = {
                    "path": _safe_log_path(path_raw),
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
                }
        else:
            m = COMBINED_LOG_RE.search(s)
            if m:
                trailing = (m.group("trailing") or "").strip()
                ip_val = (m.group("ip") or "").strip() or None
                if ip_val == "-":
                    ip_val = None
                rec = {
                    "path": _safe_log_path(m.group("path")),
                    "status": _parse_status_code(m.group("status")),
                    "ua": m.group("ua"),
                    "ip": ip_val,
                    "asn": None,
                    "bot_score": None,
                    "cf_bot_category": None,
                    "accept": trailing if "/" in trailing else None,
                }
        if rec is None:
            continue
        parsed += 1
        path = rec["path"]
        status = rec["status"]
        ua = rec["ua"]
        ip = rec["ip"]
        asn = rec["asn"]
        bot_score = rec["bot_score"]
        cf_cat = rec["cf_bot_category"]
        accept_class = _classify_accept(rec["accept"])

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
                    "severity": "error" if bpct >= 25.0 else "warning",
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

    return {
        "ok": not alerts,
        "total_lines": total,
        "parsed_lines": parsed,
        "ai_search_bot_hits": bot_hits,
        "spoofed_ai_ua_detected": spoofed_hits > 0,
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


_ENGINE_ALIASES = (
    ("chatgpt", ("chatgpt", "openai", "oai-searchbot", "chatgpt-user", "gptbot")),
    ("perplexity", ("perplexity", "perplexitybot", "perplexity-user", "sonar")),
    ("claude", ("claude", "anthropic", "claudebot", "claude-searchbot", "claude-user")),
    ("gemini", ("gemini", "notebooklm", "google-extended", "googlebot", "ai_overview", "google_ai")),
    ("grok", ("grok", "xai", "grokagent", "xai-bot", "x.ai")),
    ("copilot", ("copilot", "bing", "bingbot")),
)


def _norm_engine(raw):
    text = (raw or "").strip().casefold()
    if not text:
        return "other"
    for canonical, aliases in _ENGINE_ALIASES:
        if any(a in text for a in aliases):
            return canonical
    return "other"


def attribute_ai_traffic(referrals, bot_counts=None, citation_rates=None):
    """Join AI referral conversions with optional crawler hit counts and brand citation rates offline."""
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
            by_engine[eng]["mention_rate_pct"] = float(c["mention_rate_pct"])
        if "link_rate_pct" in c:
            by_engine[eng]["link_rate_pct"] = float(c["link_rate_pct"])
    for r in referrals:
        eng = _norm_engine(r.get("engine") or r.get("ai_referrer_engine") or r.get("referrer") or "")
        b = by_engine[eng]
        b["visits"] += int(r.get("visits", 0))
        b["leads"] += int(r.get("leads", 0))
        b["conversions"] += int(r.get("conversions", 0))
        b["revenue_usd"] += float(r.get("revenue_usd", 0.0))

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
    return {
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


_HIGH_INTENT = ("/pricing", "/alternatives", "/vs/", "/how-it-works", "/faq", "/calculator", "/eligibility")


def _url_origin(u):
    if not u or not u.startswith(("http://", "https://")):
        return None
    try:
        sp = urlsplit(u)
    except ValueError:
        return None
    if not sp.hostname:
        return None
    scheme = sp.scheme.lower()
    host = sp.hostname.lower()
    port = sp.port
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
    key = lambda r: (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())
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
        "google_visible_ai_blindspots": sorted(blindspots, key=key)[:50],
        "google_and_ai_aligned": sorted(aligned, key=key)[:50],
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
        b_m_raw, c_m_raw = b.get("mention_rate_pct"), c.get("mention_rate_pct")
        b_l_raw, c_l_raw = b.get("link_rate_pct"), c.get("link_rate_pct")
        m_delta = round(float(c_m_raw) - float(b_m_raw), 1) if (b_m_raw is not None and c_m_raw is not None) else None
        l_delta = round(float(c_l_raw) - float(b_l_raw), 1) if (b_l_raw is not None and c_l_raw is not None) else None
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
_EFFORT_MULT = {"low": 1.35, "medium": 1.0, "high": 0.70}


def prioritize_findings(
    site_findings=None,
    orphan_urls=None,
    gsc_blindspots=None,
    zero_mention_prompts=None,
    top_n=3,
):
    """Rank audit findings, orphan URLs, GSC blindspots, and zero-mention prompts into a Top-N action queue."""
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 1:
        raise ValueError("top_n must be a positive integer")
    by_key = {}

    def add(source, code, target, impact, effort, why):
        k = (source, code, target)
        imp = round(min(100.0, max(1.0, impact)), 1)
        entry = {
            "source": source,
            "code": code,
            "target": target,
            "impact_score": imp,
            "effort": effort,
            "priority_score": round(imp * _EFFORT_MULT.get(effort, 1.0), 1),
            "why_it_matters": why,
        }
        prev = by_key.get(k)
        if prev is None or (entry["priority_score"], entry["impact_score"]) > (
            prev["priority_score"],
            prev["impact_score"],
        ):
            by_key[k] = entry

    for f in site_findings or []:
        sev = str(f.get("severity", "medium")).lower()
        code = str(f.get("code", "site_finding"))
        target = str(f.get("url", "site"))
        effort = "low" if sev in ("critical", "high", "error") else "medium"
        add("site_verify", code, target, _SEV_SCORE.get(sev, 50.0) + 10.0, effort, str(f.get("message", code)))
    for url in orphan_urls or []:
        add("link_graph", "orphan_sitemap_page", str(url), 74.0, "low", "Sitemap URL has 0 internal links.")
    for row in gsc_blindspots or []:
        q = str(row["query"]).strip()
        imp = int(row.get("impressions", 0))
        clicks = int(row.get("clicks", 0))
        score = 52.0 + min(35.0, math.log10(max(1, imp) + 1) * 14.0) + min(10.0, clicks * 2.0)
        add("gsc_ai_join", "gsc_ai_blindspot", q, score, "medium", f"{imp} GSC impressions, {clicks} clicks, 0% AI citations.")
    for p in zero_mention_prompts or []:
        add("brand_audit", "zero_mention_buyer_prompt", str(p), 80.0, "medium", "0% AI mention rate on buyer prompt.")

    items = list(by_key.values())
    items.sort(key=lambda c: (-c["priority_score"], -c["impact_score"], c["source"], c["code"], c["target"]))
    top = [{"rank": idx + 1, **x} for idx, x in enumerate(items[:top_n])]
    return {
        "ok": True,
        "top_n": top_n,
        "total_candidates": len(items),
        "deferred_count": max(0, len(items) - len(top)),
        "top_actions": top,
    }
