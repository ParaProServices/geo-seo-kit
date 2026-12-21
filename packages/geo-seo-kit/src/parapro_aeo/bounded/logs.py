"""Analyze bounded log batches with host-aware sitemap coverage and integer timestamps."""

import bisect
import ipaddress
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from parapro_aeo.crawlers import TRAINING_BOTS
from parapro_aeo.bot_logs import (
    _BOT_NAME_BY_KEY,
    _CONTROL_CHAR_RE,
    _VENDOR_BOT_GROUPS,
    BLOCK_STATUSES,
    BOT_PATTERNS,
    BROWSER_UA_RE,
    CF_AI_CATEGORY_RE,
    COMBINED_LOG_RE,
    DISCOVERY_CRITICAL_BOTS,
    LIVE_FETCHER_BOTS,
    SPOOFED_CHROME58_RE,
    _bundle_fanout_sessions,
    _first_present,
    _lookup_header,
    _norm_asn,
    _norm_bot_key,
    _parse_accept_q,
    _parse_bot_score,
    _parse_timestamp_ms,
)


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
    stamp = _parse_timestamp_ms(text)
    return int(round(stamp)) if stamp is not None else None
_SIG_AGENT_MEMBER_RE = re.compile(r'^(?:[A-Za-z0-9_.-]+\s*=\s*)?"([^"]+)"(?:\s*;.*)?$')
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


def _record_spoof_evidence(
    line_spoof_reasons,
    spoofed_reasons,
    asn,
    spoofed_asns,
    ip,
    spoofed_ips,
    spoofed_paths,
    path,
    ua,
    spoofed_uas,
):
    for reason in line_spoof_reasons:
        spoofed_reasons[reason] += 1
    if asn:
        spoofed_asns[asn] += 1
    if ip:
        spoofed_ips[ip] += 1
    spoofed_paths[path] += 1
    if ua:
        spoofed_uas.add(ua)


def _record_request_details(status, hallucinated_404s, path, e, asn, ip, accept_class):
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


def _record_status_coverage(
    path,
    has_path,
    cov_any_paths,
    rec_host,
    e,
    status,
    cov_2xx_paths,
    cov_3xx_paths,
    cov_err_paths,
):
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


def _classify_log_agent(ua, cf_cat, bot_score, accept_class):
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
    return bot, role, is_chrome_58, line_spoof_reasons


def _parse_log_record(s, sig_agent_key_truncated):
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
                or _lookup_header(obj, "user-agent", strings_only=True)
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
                or _lookup_header(obj, "host", strings_only=True)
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
            ) or _lookup_header(obj, "accept", strings_only=True)
            sig_agent_raw = _first_present(obj, *_SIGNATURE_AGENT_ALIASES)
            if sig_agent_raw is None:
                sig_agent_raw = _first_present(proxy, *_SIGNATURE_AGENT_ALIASES)
            if sig_agent_raw is None:
                sig_agent_raw = _lookup_header(obj, "signature-agent", strings_only=True)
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
    return rec, sig_agent_key_truncated


def _summarize_bot_stats(stats):
    bots_out, alerts, training_alerts, other_alerts = [], [], [], []
    totals = {
        "explicit_md": 0,
        "wildcard_only": 0,
        "other_with_wildcard": 0,
        "other_accept": 0,
        "missing_accept": 0,
        "s2xx": 0,
        "s3xx": 0,
        "s4xx": 0,
        "s5xx": 0,
        "blocked": 0,
    }
    for bot in sorted(stats, key=lambda b: (-stats[b]["hits"], b)):
        e = stats[bot]
        hits = e["hits"]
        bpct = round(100.0 * e["blocked"] / hits, 1) if hits else 0.0
        explicit_md = e["explicit_md"]
        explicit_md_pct = round(100.0 * explicit_md / hits, 1) if hits else 0.0
        wildcard_accept = e["wildcard_only"] + e["other_with_wildcard"]
        is_discovery = bot in DISCOVERY_CRITICAL_BOTS

        for key in totals:
            totals[key] += e[key]

        bots_out.append(
            {
                "bot": bot,
                "role": e["role"],
                "discovery_critical": is_discovery,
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
        if e["blocked"] > 0:
            block_alert = {
                "bot": bot,
                "role": e["role"],
                "blocked_hits": e["blocked"],
                "blocked_rate_pct": bpct,
                "severity": "error" if 4 * e["blocked"] >= hits else "warning",
            }
            if is_discovery:
                alerts.append(block_alert)
            elif bot in TRAINING_BOTS:
                training_alerts.append(block_alert)
            else:
                other_alerts.append(block_alert)
    return bots_out, alerts, training_alerts, other_alerts, totals


def analyze_bot_logs(lines, sitemap_urls=None, sitemap_xml=None, ip_ranges=None, bundle_sessions_ms=500, *, max_lines=5_000):
    if len(lines) > max_lines:
        raise ValueError("Invalid list size for arguments.lines")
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
        rec, sig_agent_key_truncated = _parse_log_record(s, sig_agent_key_truncated)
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

        bot, role, is_chrome_58, line_spoof_reasons = _classify_log_agent(
            ua,
            cf_cat,
            bot_score,
            accept_class,
        )

        if line_spoof_reasons:
            spoofed_hits += 1
            if is_chrome_58:
                chrome_58_hits += 1
            if any(r != "chrome_58_spoofed_ua" for r in line_spoof_reasons):
                disguised_browser_hits += 1
            _record_spoof_evidence(
                line_spoof_reasons,
                spoofed_reasons,
                asn,
                spoofed_asns,
                ip,
                spoofed_ips,
                spoofed_paths,
                path,
                ua,
                spoofed_uas,
            )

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
        _record_status_coverage(
            path,
            has_path,
            cov_any_paths,
            rec_host,
            e,
            status,
            cov_2xx_paths,
            cov_3xx_paths,
            cov_err_paths,
        )
        _record_request_details(status, hallucinated_404s, path, e, asn, ip, accept_class)

    bots_out, alerts, training_alerts, other_alerts, totals = _summarize_bot_stats(stats)
    total_explicit_md = totals["explicit_md"]
    total_wildcard_only = totals["wildcard_only"]
    total_other_with_wildcard = totals["other_with_wildcard"]
    total_other_accept = totals["other_accept"]
    total_missing_accept = totals["missing_accept"]
    obs_2xx = totals["s2xx"]
    obs_3xx = totals["s3xx"]
    obs_4xx = totals["s4xx"]
    obs_5xx = totals["s5xx"]
    obs_blocked = totals["blocked"]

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
        "fanout_sessions": _bundle_fanout_sessions(
            bot_events, bundle_sessions_ms=bundle_sessions_ms, top_pairs_limit=15,
            first_seen_limit=_MAX_COFETCH_PATHS_PER_SESSION,
        ),
        "bots": bots_out,
        "observed_status_counts": {
            "total_bot_hits": bot_hits,
            "status_2xx": obs_2xx,
            "status_3xx": obs_3xx,
            "status_4xx": obs_4xx,
            "status_5xx": obs_5xx,
            "blocked_hits": obs_blocked,
        },
        "silent_block_alerts": alerts,
        "training_bot_block_alerts": training_alerts,
        "other_bot_block_alerts": other_alerts,
        "heuristic_classifications": {
            "discovery_critical_alerts": alerts,
            "training_bot_block_alerts": training_alerts,
            "other_bot_block_alerts": other_alerts,
            "disguised_browser_evidence": {
                "detected": spoofed_hits > 0,
                "total_hits": spoofed_hits,
                "chrome_58_hits": chrome_58_hits,
                "disguised_browser_hits": disguised_browser_hits,
                "reasons": dict(sorted(spoofed_reasons.items())),
            },
        },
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
