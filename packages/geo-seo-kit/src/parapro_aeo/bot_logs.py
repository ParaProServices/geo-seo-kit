"""Server-log AI crawler and live retrieval bot analyzer (catches non-JS hits, silent blocks, spoofed UAs, and Accept negotiation)."""

import csv
import io
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from .common import emit, md, read_text, report_options, require

# Order matters: more specific tokens precede generic ones.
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

# Bots whose accidental 403/429 blocks harm AI/search discovery.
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


def identify_bot(user_agent):
    ua = str(user_agent or "")
    for name, role, pattern in BOT_PATTERNS:
        if pattern.search(ua):
            return name, role
    return None, None


def _normalize_path(raw_path):
    raw = str(raw_path or "").strip()
    if not raw:
        return "/"
    try:
        return urlsplit(raw).path or "/"
    except ValueError:
        cleaned = raw.split("#", 1)[0].split("?", 1)[0]
        return cleaned or "/"


def normalize_sitemap_path(raw_url_or_path: str) -> str:
    """Normalize a sitemap URL or request path to canonical path (no scheme/host/query/trailing slash)."""
    raw = str(raw_url_or_path or "").strip()
    if not raw:
        return "/"
    path = _normalize_path(raw)
    if not path.startswith("/"):
        path = "/" + path
    if path != "/":
        path = path.rstrip("/") or "/"
    return path


def load_sitemap_urls(sitemap_xml_or_path: str | Path, *, normalize_paths: bool = False) -> list[str]:
    """Load deduplicated URLs (or canonical paths) from a standard <urlset> sitemap XML or file path."""
    if isinstance(sitemap_xml_or_path, Path):
        xml_text = read_text(sitemap_xml_or_path)
    elif isinstance(sitemap_xml_or_path, str):
        stripped = sitemap_xml_or_path.lstrip("\ufeff").strip()
        require(bool(stripped), "sitemap_xml_or_path must be non-empty")
        if stripped.startswith("<"):
            xml_text = sitemap_xml_or_path
        else:
            xml_text = read_text(Path(stripped))
    else:
        raise ValueError("sitemap_xml_or_path must be an XML string or Path")

    require(
        not re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml_text, re.I) and "\x00" not in xml_text,
        "Refusing XML with DOCTYPE, ENTITY, or NUL bytes",
    )
    try:
        tree = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError as exc:
        raise ValueError(f"Invalid sitemap XML: {exc}") from None

    kind = tree.tag.split("}")[-1]
    require(kind == "urlset", f"Unsupported sitemap root tag: {kind} (expected urlset)")

    urls: list[str] = []
    seen_paths: set[str] = set()
    for node in tree.findall("{*}url"):
        loc = (node.findtext("{*}loc") or "").strip()
        if not loc:
            continue
        norm_path = normalize_sitemap_path(loc)
        if norm_path in seen_paths:
            continue
        seen_paths.add(norm_path)
        urls.append(norm_path if normalize_paths else loc)
    return urls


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


def classify_accept_header(accept_header):
    """Classify HTTP Accept header without ever counting */* wildcard as explicit text/markdown.

    Returns one of: 'explicit_markdown', 'wildcard_only', 'other_with_wildcard', 'other', 'missing'.
    """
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


def _extract_normalized_host(raw: str | None) -> str | None:
    """Extract normalized lowercase hostname (without www.) from a URL or host header, safely handling malformed URLs."""
    text = str(raw or "").strip()
    if not text:
        return None
    if "://" in text:
        try:
            host = (urlsplit(text).hostname or "").casefold()
        except ValueError:
            return None
    else:
        host = text.split("/", 1)[0].split(":", 1)[0].casefold()
    host = host.lstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


def _parse_line(line):
    stripped = line.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict):
            return None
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
        if status_raw is None:
            status_raw = 0
        path_raw = (
            _first_present(obj, "path", "requestPath", "url", "ClientRequestURI")
            or _first_present(proxy, "path")
        )
        has_path = path_raw is not None and bool(str(path_raw).strip())
        host_val: str | None = None
        if has_path and "://" in str(path_raw):
            host_val = _extract_normalized_host(str(path_raw))
        if host_val is None:
            raw_host = (
                _first_present(obj, "host", "hostname", "requestHost", "ClientRequestHost")
                or _first_present(proxy, "host", "hostname")
                or _lookup_header(obj, "host")
            )
            if raw_host is not None:
                host_val = _extract_normalized_host(str(raw_host))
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
        accept_raw = _first_present(obj, "accept", "Accept", "request_accept", "requestAccept") or _lookup_header(
            obj, "accept"
        )
        try:
            status = int(status_raw)
        except (TypeError, ValueError):
            status = 0
        return {
            "path": _normalize_path(path_raw) if has_path else None,
            "has_path": has_path,
            "host": host_val,
            "status": status,
            "ua": str(ua),
            "ip": str(ip_raw).strip() if ip_raw is not None and str(ip_raw).strip() else None,
            "asn": _norm_asn(asn_raw),
            "bot_score": _parse_bot_score(bot_score_raw),
            "cf_bot_category": str(cf_cat_raw).strip() if cf_cat_raw is not None and str(cf_cat_raw).strip() else None,
            "accept": str(accept_raw).strip() if accept_raw is not None and str(accept_raw).strip() else None,
        }

    m = COMBINED_LOG_RE.search(stripped)
    if not m:
        return None
    trailing = (m.group("trailing") or "").strip()
    accept_val = trailing if "/" in trailing else None
    ip_val = (m.group("ip") or "").strip() or None
    if ip_val == "-":
        ip_val = None
    raw_combined_path = m.group("path")
    has_path = bool(raw_combined_path and raw_combined_path.strip())
    host_val = _extract_normalized_host(raw_combined_path) if has_path and "://" in raw_combined_path else None
    return {
        "path": _normalize_path(raw_combined_path) if has_path else None,
        "has_path": has_path,
        "host": host_val,
        "status": int(m.group("status")),
        "ua": m.group("ua"),
        "ip": ip_val,
        "asn": None,
        "bot_score": None,
        "cf_bot_category": None,
        "accept": accept_val,
    }


def analyze_bot_logs(lines, *, top_paths=10, sitemap_urls: list[str] | None = None):
    """Analyze Combined or JSONL server logs for AI crawlers, silent blocks, spoofed UAs, and Accept negotiation."""
    require(isinstance(top_paths, int) and top_paths > 0, "top_paths must be positive")
    sitemap_map: dict[str, str] = {}
    sitemap_hosts: set[str] = set()
    sitemap_path_hosts: dict[str, set[str]] = defaultdict(set)
    if sitemap_urls is not None:
        require(isinstance(sitemap_urls, (list, tuple)), "sitemap_urls must be a list or tuple of URLs/paths")
        for idx, raw_entry in enumerate(sitemap_urls):
            require(isinstance(raw_entry, str) and raw_entry.strip(), f"sitemap_urls[{idx}] must be a nonempty string")
            exact = raw_entry.strip()
            norm_p = normalize_sitemap_path(exact)
            sitemap_map.setdefault(norm_p, exact)
            if "://" in exact:
                h = _extract_normalized_host(exact)
                if h:
                    sitemap_hosts.add(h)
                    sitemap_path_hosts[norm_p].add(h)
    total_lines = 0
    parsed_lines = 0
    bot_hits = 0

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
            "cov_any_paths": set(),
            "cov_2xx_paths": set(),
            "cov_3xx_paths": set(),
            "cov_err_paths": set(),
        }
    )
    global_paths = Counter()
    hallucinated_404s = Counter()
    cf_categories = Counter()
    cov_any_paths: set[str] = set()
    cov_2xx_paths: set[str] = set()
    cov_3xx_paths: set[str] = set()
    cov_err_paths: set[str] = set()

    spoofed_hits = 0
    chrome_58_hits = 0
    disguised_browser_hits = 0
    spoofed_reasons = Counter()
    spoofed_asns = Counter()
    spoofed_ips = Counter()
    spoofed_paths = Counter()
    spoofed_uas = set()

    for line in lines:
        if not str(line).strip():
            continue
        total_lines += 1
        parsed = _parse_line(str(line))
        if parsed is None:
            continue
        parsed_lines += 1
        path = parsed["path"]
        has_path = parsed["has_path"]
        req_host = parsed["host"]
        status = parsed["status"]
        ua = parsed["ua"]
        ip = parsed["ip"]
        asn = parsed["asn"]
        bot_score = parsed["bot_score"]
        cf_cat = parsed["cf_bot_category"]
        accept_class = classify_accept_header(parsed["accept"])

        if cf_cat:
            cf_categories[cf_cat] += 1

        bot, role = identify_bot(ua)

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
            if has_path and path is not None:
                spoofed_paths[path] += 1
            if ua:
                spoofed_uas.add(ua)

        if not bot:
            continue

        bot_hits += 1
        entry = stats[bot]
        entry["role"] = role
        entry["hits"] += 1
        cov_path = normalize_sitemap_path(path) if (has_path and path is not None) else None
        host_matches_sitemap = True
        if cov_path is not None and req_host is not None and sitemap_hosts:
            allowed_hosts = sitemap_path_hosts.get(cov_path) or sitemap_hosts
            host_matches_sitemap = req_host in allowed_hosts
        count_for_cov = cov_path is not None and host_matches_sitemap
        if count_for_cov:
            cov_any_paths.add(cov_path)
            entry["cov_any_paths"].add(cov_path)
        if 200 <= status < 300:
            entry["s2xx"] += 1
            if count_for_cov:
                cov_2xx_paths.add(cov_path)
                entry["cov_2xx_paths"].add(cov_path)
        elif 300 <= status < 400:
            entry["s3xx"] += 1
            if count_for_cov:
                cov_3xx_paths.add(cov_path)
                entry["cov_3xx_paths"].add(cov_path)
        elif 400 <= status < 500:
            entry["s4xx"] += 1
            if count_for_cov:
                cov_err_paths.add(cov_path)
                entry["cov_err_paths"].add(cov_path)
        elif 500 <= status < 600:
            entry["s5xx"] += 1
            if count_for_cov:
                cov_err_paths.add(cov_path)
                entry["cov_err_paths"].add(cov_path)
        if status == 404 and has_path and path is not None:
            hallucinated_404s[path] += 1
        if status in BLOCK_STATUSES:
            entry["blocked"] += 1
        if has_path and path is not None:
            entry["paths"][path] += 1
        if asn:
            entry["asns"][asn] += 1
        if ip:
            entry["ips"].add(ip)

        if accept_class == "explicit_markdown":
            entry["explicit_md"] += 1
        elif accept_class == "wildcard_only":
            entry["wildcard_only"] += 1
        elif accept_class == "other_with_wildcard":
            entry["other_with_wildcard"] += 1
        elif accept_class == "other":
            entry["other_accept"] += 1
        else:
            entry["missing_accept"] += 1

        if has_path and path is not None:
            global_paths[path] += 1

    bots_out = []
    silent_blocks = []
    total_explicit_md = 0
    total_wildcard_only = 0
    total_other_with_wildcard = 0
    total_other_accept = 0
    total_missing_accept = 0

    for bot in sorted(stats, key=lambda b: (-stats[b]["hits"], b)):
        e = stats[bot]
        hits = e["hits"]
        blocked_pct = round(100.0 * e["blocked"] / hits, 1) if hits else 0.0
        explicit_md = e["explicit_md"]
        explicit_md_pct = round(100.0 * explicit_md / hits, 1) if hits else 0.0
        wildcard_accept = e["wildcard_only"] + e["other_with_wildcard"]

        total_explicit_md += explicit_md
        total_wildcard_only += e["wildcard_only"]
        total_other_with_wildcard += e["other_with_wildcard"]
        total_other_accept += e["other_accept"]
        total_missing_accept += e["missing_accept"]

        row = {
            "bot": bot,
            "role": e["role"],
            "hits": hits,
            "status_2xx": e["s2xx"],
            "status_3xx": e["s3xx"],
            "status_4xx": e["s4xx"],
            "status_5xx": e["s5xx"],
            "blocked_hits": e["blocked"],
            "blocked_rate_pct": blocked_pct,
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
                for a, c in sorted(e["asns"].items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
            ],
            "top_paths": [
                {"path": p, "hits": c}
                for p, c in sorted(e["paths"].items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
            ],
        }
        bots_out.append(row)
        if bot in DISCOVERY_CRITICAL_BOTS and e["blocked"] > 0:
            silent_blocks.append(
                {
                    "bot": bot,
                    "role": e["role"],
                    "blocked_hits": e["blocked"],
                    "blocked_rate_pct": blocked_pct,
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

    report = {
        "total_lines": total_lines,
        "parsed_lines": parsed_lines,
        "ai_search_bot_hits": bot_hits,
        "spoofed_ai_ua_detected": spoofed_hits > 0,
        "bots": bots_out,
        "silent_block_alerts": silent_blocks,
        "warnings": warnings,
        "spoofed_ua_summary": {
            "detected": spoofed_hits > 0,
            "total_hits": spoofed_hits,
            "chrome_58_hits": chrome_58_hits,
            "disguised_browser_hits": disguised_browser_hits,
            "reasons": dict(sorted(spoofed_reasons.items())),
            "top_asns": [
                {"asn": a, "hits": c}
                for a, c in sorted(spoofed_asns.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
            ],
            "top_ips": [
                {"ip": addr, "hits": c}
                for addr, c in sorted(spoofed_ips.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
            ],
            "top_paths": [
                {"path": p, "hits": c}
                for p, c in sorted(spoofed_paths.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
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
            for p, c in sorted(hallucinated_404s.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
        ],
        "top_crawled_paths": [
            {"path": p, "hits": c}
            for p, c in sorted(global_paths.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
        ],
    }

    if sitemap_urls is not None:
        sitemap_path_set = set(sitemap_map)
        sitemap_total = len(sitemap_path_set)
        crawled_2xx_set = sitemap_path_set & cov_2xx_paths
        unread_list = sorted(sitemap_map[p] for p in sitemap_path_set if p not in cov_any_paths)
        error_only_list = sorted(
            sitemap_map[p]
            for p in sitemap_path_set
            if p in cov_err_paths and p not in cov_2xx_paths and p not in cov_3xx_paths
        )
        per_bot_coverage = []
        for bot in sorted(stats, key=lambda b: (-len(sitemap_path_set & stats[b]["cov_2xx_paths"]), b)):
            e = stats[bot]
            bot_2xx = sitemap_path_set & e["cov_2xx_paths"]
            bot_any = sitemap_path_set & e["cov_any_paths"]
            bot_err_only = (sitemap_path_set & e["cov_err_paths"]) - e["cov_2xx_paths"] - e["cov_3xx_paths"]
            per_bot_coverage.append(
                {
                    "bot": bot,
                    "role": e["role"],
                    "crawled_urls": len(bot_2xx),
                    "attempted_urls": len(bot_any),
                    "error_only_urls": len(bot_err_only),
                    "coverage_pct": round(100.0 * len(bot_2xx) / sitemap_total, 1) if sitemap_total else 0.0,
                }
            )

        report["sitemap_coverage"] = {
            "sitemap_total_urls": sitemap_total,
            "crawled_by_any_ai_bot_count": len(crawled_2xx_set),
            "coverage_pct": round(100.0 * len(crawled_2xx_set) / sitemap_total, 1) if sitemap_total else 0.0,
            "unread_by_ai_bots": unread_list,
            "error_only_by_ai_bots": error_only_list,
            "per_bot_coverage": per_bot_coverage,
        }

    return report


def render_bot_logs_markdown(report):
    accept_sum = report["accept_negotiation_summary"]
    spoof = report["spoofed_ua_summary"]
    lines = [
        "# Server-Log AI & Search Bot Analysis",
        "",
        f"- Parsed lines: {report['parsed_lines']} / {report['total_lines']}",
        f"- Matched AI/search bot hits: {report['ai_search_bot_hits']}",
        f"- Silent block alerts: {len(report['silent_block_alerts'])}",
        f"- Spoofed / disguised AI UA hits: {spoof['total_hits']} (detected: {report['spoofed_ai_ua_detected']})",
        f"- Explicit `Accept: text/markdown` hits: {accept_sum['explicit_markdown_requests']} ({accept_sum['explicit_markdown_rate_pct']}% — `*/*` wildcards excluded: {accept_sum['wildcard_accept_requests']})",
        "",
        "| Bot | Role | Hits | 2xx | 3xx | 4xx | 5xx | Blocked (401/403/429/451) | Explicit MD (`text/markdown`) | Wildcard (`*/*`) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for b in report["bots"]:
        lines.append(
            f"| {md(b['bot'])} | {md(b['role'])} | {b['hits']} | {b['status_2xx']} | "
            f"{b['status_3xx']} | {b['status_4xx']} | {b['status_5xx']} | "
            f"{b['blocked_hits']} ({b['blocked_rate_pct']}%) | "
            f"{b['explicit_markdown_requests']} ({b['explicit_markdown_rate_pct']}%) | "
            f"{b['wildcard_accept_requests']} |"
        )
    if report["silent_block_alerts"]:
        lines.extend(["", "## Silent Block Alerts", ""])
        for alert in report["silent_block_alerts"]:
            lines.append(
                f"- **{md(alert['severity'].upper())}** {md(alert['bot'])} ({md(alert['role'])}): "
                f"{alert['blocked_hits']} blocked hits ({alert['blocked_rate_pct']}%)"
            )
    if report["warnings"]:
        lines.extend(["", "## Telemetry & Spoofing Warnings", ""])
        for warn in report["warnings"]:
            lines.append(
                f"- **{md(warn['severity'].upper())}** `{md(warn['code'])}`: {md(warn['message'])}"
            )
    cov = report.get("sitemap_coverage")
    if isinstance(cov, dict):
        lines.extend(
            [
                "",
                "## Sitemap AI Bot Coverage",
                "",
                f"- Sitemap URLs: {cov['sitemap_total_urls']}",
                f"- Crawled by any AI bot (2xx): {cov['crawled_by_any_ai_bot_count']} ({cov['coverage_pct']}%)",
                f"- Unread by AI bots (0 hits): {len(cov['unread_by_ai_bots'])}",
                f"- Error-only by AI bots (4xx/5xx only): {len(cov['error_only_by_ai_bots'])}",
            ]
        )
        if cov.get("per_bot_coverage"):
            lines.extend(
                [
                    "",
                    "| Bot | Role | Crawled (2xx) | Attempted | Error-Only | Coverage % |",
                    "| --- | --- | ---: | ---: | ---: | ---: |",
                ]
            )
            for row in cov["per_bot_coverage"]:
                lines.append(
                    f"| {md(row['bot'])} | {md(row['role'])} | {row['crawled_urls']} | "
                    f"{row['attempted_urls']} | {row['error_only_urls']} | {row['coverage_pct']}% |"
                )
        if cov["unread_by_ai_bots"]:
            lines.extend(["", "### Unread by AI Bots", ""])
            for u in cov["unread_by_ai_bots"]:
                lines.append(f"- {md(u)}")
        if cov["error_only_by_ai_bots"]:
            lines.extend(["", "### Error-Only by AI Bots (4xx/5xx Only)", ""])
            for u in cov["error_only_by_ai_bots"]:
                lines.append(f"- {md(u)}")
    return "\n".join(lines) + "\n"


_render_md = render_bot_logs_markdown


def _render_csv(report):
    buf = io.StringIO(newline="")
    fields = [
        "bot",
        "role",
        "hits",
        "status_2xx",
        "status_3xx",
        "status_4xx",
        "status_5xx",
        "blocked_hits",
        "blocked_rate_pct",
        "explicit_markdown_requests",
        "explicit_markdown_rate_pct",
        "wildcard_accept_requests",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for b in report["bots"]:
        writer.writerow({k: b[k] for k in fields})
    return buf.getvalue()


def configure(parser):
    parser.add_argument("log_path", type=Path, help="Combined access log or JSONL/Vercel server log")
    parser.add_argument("--top-paths", type=int, default=10, help="Top paths per bot (default: 10)")
    parser.add_argument(
        "--sitemap",
        type=Path,
        default=None,
        help="Optional local sitemap.xml (<urlset>) to compute AI bot coverage diff",
    )
    parser.add_argument(
        "--fail-on-block",
        action="store_true",
        help="Exit 1 if any discovery-critical AI or search bot received 401/403/429/451 responses",
    )
    report_options(parser, csv=True)


def run(args):
    lines = read_text(args.log_path).splitlines()
    sitemap_urls = load_sitemap_urls(args.sitemap) if getattr(args, "sitemap", None) else None
    report = analyze_bot_logs(lines, top_paths=args.top_paths, sitemap_urls=sitemap_urls)
    inputs = (args.log_path, args.sitemap) if getattr(args, "sitemap", None) else (args.log_path,)
    emit(args, report, render_bot_logs_markdown(report), _render_csv(report), inputs=inputs)
    return 1 if args.fail_on_block and report["silent_block_alerts"] else 0
