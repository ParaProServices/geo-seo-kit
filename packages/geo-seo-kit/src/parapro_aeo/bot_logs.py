"""Server-log AI crawler and live retrieval bot analyzer (catches non-JS hits, silent blocks, spoofed UAs, and Accept negotiation)."""

from bisect import bisect_right
import csv
from datetime import datetime, timedelta, timezone
import io
import ipaddress
import json
import locale
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .common import emit, is_linked, md, read_json, read_text, report_options, require

MAX_IP_RANGE_PREFIXES = 50_000
MAX_IP_RANGE_FILES = 200
MAX_BUNDLE_SESSIONS_MS = 60_000
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

# Order matters: more specific tokens precede generic ones.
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

# Bots whose accidental 403/429 blocks harm AI/search discovery.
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

_VENDOR_BOT_GROUPS: dict[str, tuple[str, ...]] = {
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


def _lookup_header(obj, target_name, *, strings_only=False):
    target = target_name.lower()
    containers = [obj.get("headers"), obj.get("requestHeaders"), obj.get("request_headers")]
    proxy = obj.get("proxy")
    if isinstance(proxy, dict):
        containers.append(proxy.get("headers"))
    for container in containers:
        if not isinstance(container, dict):
            continue
        for k, v in container.items():
            if strings_only and not isinstance(v, str):
                continue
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


def _norm_bot_key(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(raw or "").lower())


_BOT_NAME_BY_KEY: dict[str, str] = {_norm_bot_key(name): name for name, _, _ in BOT_PATTERNS}

_BOT_FILENAME_ALIASES: dict[str, tuple[str, ...]] = {
    "searchbot": ("OAI-SearchBot",),
    "adsbot": ("OAI-AdsBot",),
    "amazonbotipaddresses": ("Amazonbot",),
}

_SIGNATURE_AGENT_KEYS: tuple[str, ...] = (
    "signature_agent",
    "Signature-Agent",
    "signatureAgent",
    "http_signature_agent",
    "request_signature_agent",
)

_TIMESTAMP_KEYS: tuple[str, ...] = (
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

DEFAULT_FANOUT_TOP_PAIRS = 15


def _resolve_bot_targets(raw_name: str) -> list[str]:
    key = _norm_bot_key(raw_name)
    if not key:
        return []
    if key in _BOT_NAME_BY_KEY:
        return [_BOT_NAME_BY_KEY[key]]
    if key in _BOT_FILENAME_ALIASES:
        return list(_BOT_FILENAME_ALIASES[key])
    for vendor, bots in _VENDOR_BOT_GROUPS.items():
        if (
            key == vendor
            or key.startswith(vendor + "ip")
            or key.startswith(vendor + "range")
            or key.startswith(vendor + "bot")
            or key.startswith(vendor + "crawling")
        ):
            return list(bots)
    # Match stem with common suffixes like "-ips", "-ranges", "-prefixes"
    for suffix in ("ips", "ipranges", "ranges", "prefixes", "cidrs", "cidr", "bots"):
        if key.endswith(suffix):
            trimmed = key[: -len(suffix)]
            if trimmed in _BOT_NAME_BY_KEY:
                return [_BOT_NAME_BY_KEY[trimmed]]
            if trimmed in _BOT_FILENAME_ALIASES:
                return list(_BOT_FILENAME_ALIASES[trimmed])
            if trimmed in _VENDOR_BOT_GROUPS:
                return list(_VENDOR_BOT_GROUPS[trimmed])
    return []


def _extract_cidrs_from_obj(obj: Any) -> list[str]:
    cidrs: list[str] = []
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, str) and item.strip():
                cidrs.append(item.strip())
            elif isinstance(item, dict):
                for key in ("ipv4Prefix", "ipv6Prefix", "cidr", "prefix", "ip_prefix"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip():
                        cidrs.append(val.strip())
    elif isinstance(obj, dict):
        for key in ("prefixes", "ip_ranges", "ipRanges", "cidrs", "ranges"):
            if key in obj:
                cidrs.extend(_extract_cidrs_from_obj(obj[key]))
    return cidrs


def _parse_networks(raw_cidrs: list[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in raw_cidrs:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            nets.append(ipaddress.ip_network(text, strict=False))
        except ValueError as exc:
            raise ValueError(f"Invalid CIDR in IP ranges: {text!r}") from exc
    return nets


def _invalid_json_constant(_value: str) -> None:
    raise ValueError("Nonstandard JSON number")


def _parse_status_code(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return raw if 0 <= raw <= 999 else 0
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return 0
        try:
            val = int(raw)
        except (OverflowError, ValueError):
            return 0
        return val if 0 <= val <= 999 else 0
    if isinstance(raw, str):
        text = raw.strip()
        if text.isdigit() and len(text) <= 4:
            val = int(text)
            return val if 0 <= val <= 999 else 0
    return 0


def load_ip_ranges_dir(
    ip_ranges_dir: Path | str,
    *,
    ignored_files: list[str] | None = None,
) -> dict[str, list[ipaddress.IPv4Network | ipaddress.IPv6Network]]:
    """Load official bot CIDR ranges from a local directory of JSON/TXT files (offline, stdlib only)."""
    root = Path(ip_ranges_dir)
    require(not is_linked(root), f"Refusing linked ip_ranges_dir: {root}")
    require(root.exists() and root.is_dir(), f"ip_ranges_dir must be an existing directory: {root}")
    base_dir = root.resolve()
    by_bot: dict[str, list[ipaddress.IPv4Network | ipaddress.IPv6Network]] = defaultdict(list)
    files_read = 0
    total_prefixes = 0
    skipped: list[str] = []

    def _add_nets(targets: list[str], nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> None:
        nonlocal total_prefixes
        total_prefixes += len(nets)
        require(
            total_prefixes <= MAX_IP_RANGE_PREFIXES,
            f"ip_ranges_dir exceeds maximum prefix limit ({MAX_IP_RANGE_PREFIXES})",
        )
        for bot_name in targets:
            by_bot[bot_name].extend(nets)

    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        require(not is_linked(entry), f"Refusing symlink/junction in ip_ranges_dir: {entry.name}")
        resolved = entry.resolve()
        require(
            resolved.is_relative_to(base_dir),
            f"Refusing path outside ip_ranges_dir: {entry.name}",
        )
        if not entry.is_file():
            continue
        suffix = entry.suffix.lower()
        if suffix not in (".json", ".txt", ".cidr", ".list"):
            continue
        files_read += 1
        require(
            files_read <= MAX_IP_RANGE_FILES,
            f"ip_ranges_dir exceeds maximum file limit ({MAX_IP_RANGE_FILES})",
        )
        if suffix == ".json":
            payload = read_json(entry)
            if isinstance(payload, dict) and not any(
                k in payload for k in ("prefixes", "ip_ranges", "ipRanges", "cidrs", "ranges")
            ):
                # Mapping of bot/vendor name -> CIDR list or prefixes object
                matched_any = False
                for raw_k, raw_v in payload.items():
                    targets = _resolve_bot_targets(str(raw_k))
                    if not targets:
                        continue
                    nets = _parse_networks(_extract_cidrs_from_obj(raw_v))
                    if nets:
                        matched_any = True
                    _add_nets(targets, nets)
                if not matched_any:
                    skipped.append(entry.name)
            else:
                explicit_bots: list[str] = []
                if isinstance(payload, dict):
                    raw_bot = payload.get("bot") or payload.get("bot_name") or payload.get("botName")
                    if isinstance(raw_bot, str):
                        explicit_bots.extend(_resolve_bot_targets(raw_bot))
                    raw_bots = payload.get("bots")
                    if isinstance(raw_bots, list):
                        for b in raw_bots:
                            if isinstance(b, str):
                                explicit_bots.extend(_resolve_bot_targets(b))
                targets = explicit_bots or _resolve_bot_targets(entry.stem)
                if not targets:
                    skipped.append(entry.name)
                    continue
                nets = _parse_networks(_extract_cidrs_from_obj(payload))
                _add_nets(targets, nets)
        elif suffix in (".txt", ".cidr", ".list"):
            targets = _resolve_bot_targets(entry.stem)
            if not targets:
                skipped.append(entry.name)
                continue
            raw_cidrs = [
                ln.split("#", 1)[0].strip()
                for ln in read_text(entry).splitlines()
                if ln.split("#", 1)[0].strip()
            ]
            nets = _parse_networks(raw_cidrs)
            _add_nets(targets, nets)

    if ignored_files is not None:
        ignored_files.extend(skipped)

    if total_prefixes == 0:
        detail = f" (ignored files: {', '.join(skipped)})" if skipped else ""
        raise ValueError(f"ip_ranges_dir loaded zero IP prefixes from {root}{detail}")

    return dict(by_bot)


def _normalize_ip_ranges_arg(
    ip_ranges_dir: Path | str | None,
    ip_ranges: dict[str, list[Any]] | None,
) -> tuple[dict[str, list[ipaddress.IPv4Network | ipaddress.IPv6Network]] | None, list[str]]:
    if ip_ranges_dir is None and ip_ranges is None:
        return None, []
    merged: dict[str, list[ipaddress.IPv4Network | ipaddress.IPv6Network]] = defaultdict(list)
    total_prefixes = 0
    ignored_files: list[str] = []
    if ip_ranges_dir is not None:
        for b, nets in load_ip_ranges_dir(ip_ranges_dir, ignored_files=ignored_files).items():
            merged[b].extend(nets)
            total_prefixes += len(nets)
    if ip_ranges is not None:
        require(isinstance(ip_ranges, dict), "ip_ranges must be a dict mapping bot/vendor -> CIDR list")
        for raw_k, raw_v in ip_ranges.items():
            require(
                isinstance(raw_k, str) and bool(raw_k.strip()),
                "ip_ranges keys must be non-empty strings",
            )
            targets = _resolve_bot_targets(raw_k) or [raw_k.strip()]
            nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
            if isinstance(raw_v, (list, tuple)):
                for idx, item in enumerate(raw_v):
                    if isinstance(item, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
                        nets.append(item)
                    elif isinstance(item, str):
                        text = item.strip()
                        require(
                            bool(text),
                            f"ip_ranges[{raw_k!r}][{idx}] must be a non-empty CIDR string",
                        )
                        try:
                            nets.append(ipaddress.ip_network(text, strict=False))
                        except ValueError as exc:
                            raise ValueError(f"Invalid CIDR in IP ranges: {text!r}") from exc
                    elif isinstance(item, dict):
                        extracted = _extract_cidrs_from_obj([item])
                        require(
                            bool(extracted),
                            f"ip_ranges[{raw_k!r}][{idx}] object missing CIDR prefix",
                        )
                        nets.extend(_parse_networks(extracted))
                    else:
                        raise ValueError(
                            f"ip_ranges[{raw_k!r}][{idx}] must be a CIDR string or prefix object"
                        )
            elif isinstance(raw_v, dict):
                nets.extend(_parse_networks(_extract_cidrs_from_obj(raw_v)))
            else:
                raise ValueError(
                    f"ip_ranges[{raw_k!r}] must be a list of CIDRs or prefix dict"
                )
            total_prefixes += len(nets)
            require(
                total_prefixes <= MAX_IP_RANGE_PREFIXES,
                f"ip_ranges exceeds maximum prefix limit ({MAX_IP_RANGE_PREFIXES})",
            )
            for b in targets:
                merged[b].extend(nets)
    return dict(merged), ignored_files


class _BotIpIndex:
    """Pre-indexed collapsed sorted integer intervals per IP version for O(log P) membership checks."""

    __slots__ = ("v4_starts", "v4_ends", "v6_starts", "v6_ends")

    def __init__(self, nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> None:
        v4_ivs: list[tuple[int, int]] = []
        v6_ivs: list[tuple[int, int]] = []
        for net in nets:
            start = int(net.network_address)
            end = start + (1 << (net.max_prefixlen - net.prefixlen)) - 1
            if net.version == 4:
                v4_ivs.append((start, end))
            else:
                v6_ivs.append((start, end))
        self.v4_starts, self.v4_ends = self._collapse_intervals(v4_ivs)
        self.v6_starts, self.v6_ends = self._collapse_intervals(v6_ivs)

    @staticmethod
    def _collapse_intervals(intervals: list[tuple[int, int]]) -> tuple[list[int], list[int]]:
        if not intervals:
            return [], []
        intervals.sort()
        starts: list[int] = []
        ends: list[int] = []
        for s, e in intervals:
            if starts and s <= ends[-1] + 1:
                if e > ends[-1]:
                    ends[-1] = e
            else:
                starts.append(s)
                ends.append(e)
        return starts, ends

    @staticmethod
    def _contains_int(starts: list[int], ends: list[int], val: int) -> bool:
        if not starts:
            return False
        idx = bisect_right(starts, val) - 1
        return idx >= 0 and val <= ends[idx]

    def contains(self, addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        if isinstance(addr, ipaddress.IPv4Address):
            return self._contains_int(self.v4_starts, self.v4_ends, int(addr))
        if self._contains_int(self.v6_starts, self.v6_ends, int(addr)):
            return True
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return self._contains_int(self.v4_starts, self.v4_ends, int(mapped))
        return False


_CLF_TIMESTAMP = re.compile(
    r"(\d{1,2})/([a-zA-Z]{3})/(\d{4}):(\d{1,2}):(\d{1,2}):(\d{1,2})"
    r"(?:(?:\.(\d{1,6}))?\s+([+-])([01]\d|2[0-3]):?([0-5]\d))?",
    re.ASCII,
)
_MONTH_NUMBER = {name: i for i, name in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1
)}


def _combined_timestamp(match):
    day, month, year, hour, minute, second, fraction, sign, hours, minutes = match.groups()
    month = _MONTH_NUMBER.get(month.lower())
    if not month or int(year) < 1970 or locale.setlocale(locale.LC_TIME) != "C":
        return None
    offset = int(hours or 0) * 60 + int(minutes or 0)
    zone = timezone(timedelta(minutes=-offset if sign == "-" else offset)) if offset else timezone.utc
    try:
        stamp = datetime(int(year), month, int(day), int(hour), int(minute), int(second),
                         int(fraction.ljust(6, "0")) if fraction else 0, zone)
    except ValueError:
        return None
    # Splitting seconds and microseconds into two floats changes exact window boundaries.
    return stamp.timestamp() * 1000.0


def _parse_timestamp_ms(raw_ts: Any) -> float | None:
    if raw_ts is None or isinstance(raw_ts, bool):
        return None
    if isinstance(raw_ts, (int, float)):
        try:
            val = float(raw_ts)
        except (OverflowError, TypeError, ValueError):
            return None
        if not math.isfinite(val) or val < 0.0:
            return None
        # Distinguish epoch nanoseconds, milliseconds, and seconds
        if val >= 1e14:
            return val / 1e6
        if val >= 1e11:
            return val
        return val * 1000.0
    text = str(raw_ts).strip()
    if not text:
        return None
    if "/" in text and (match := _CLF_TIMESTAMP.fullmatch(text)):
        if (stamp := _combined_timestamp(match)) is not None:
            return stamp
    # Numeric string
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        try:
            num = float(text)
        except (OverflowError, ValueError):
            return None
        return _parse_timestamp_ms(num)
    # ISO-8601 (e.g. 2026-12-16T10:15:30.250Z)
    try:
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() * 1000.0
    except (ValueError, OverflowError, OSError):
        pass
    # Combined log timestamp (e.g. 10/Oct/2026:13:55:36 +0000 or 10/Oct/2026:13:55:36.250 +0000)
    for fmt in ("%d/%b/%Y:%H:%M:%S.%f %z", "%d/%b/%Y:%H:%M:%S %z", "%d/%b/%Y:%H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp() * 1000.0
        except (ValueError, OverflowError, OSError):
            continue
    return None


def _clean_signature_agent(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    if _CONTROL_CHAR_RE.search(raw):
        return None
    text = raw.strip()
    if not text:
        return None
    # RFC 9421 structured field may look like `"https://chatgpt.com"` or `sig1="https://..."`
    m = re.match(r'^(?:[A-Za-z0-9_.*-]+\s*=\s*)?"([^"]+)"(?:\s*;.*)?$', text)
    if m:
        return m.group(1).strip() or None
    return text.strip('"').strip() or None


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
            obj = json.loads(stripped, parse_constant=_invalid_json_constant)
        except (json.JSONDecodeError, ValueError):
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
        sig_agent_raw = (
            _first_present(obj, *_SIGNATURE_AGENT_KEYS)
            or _first_present(proxy, *_SIGNATURE_AGENT_KEYS)
            or _lookup_header(obj, "signature-agent")
        )
        ts_raw = _first_present(obj, *_TIMESTAMP_KEYS)
        if ts_raw is None:
            ts_raw = _first_present(proxy, *_TIMESTAMP_KEYS)
        status = _parse_status_code(status_raw)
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
            "signature_agent": _clean_signature_agent(sig_agent_raw),
            "timestamp_ms": _parse_timestamp_ms(ts_raw),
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
        "signature_agent": None,
        "timestamp_ms": _parse_timestamp_ms(m.group("ts")),
    }


def _bundle_fanout_sessions(
    live_events: dict[tuple[str, str], list[tuple[float, str]]],
    *,
    bundle_sessions_ms: int,
    top_pairs_limit: int = DEFAULT_FANOUT_TOP_PAIRS,
    first_seen_limit: int | None = None,
) -> dict[str, Any]:
    """Group consecutive live-fetcher hits from the same (bot, ip) within bundle_sessions_ms."""
    sessions: list[list[str]] = []
    pair_counts: Counter[tuple[str, str]] = Counter()
    window = float(bundle_sessions_ms)

    def unique(paths):
        if first_seen_limit is not None:
            return list(dict.fromkeys(paths))
        return sorted(set(paths))

    for events in live_events.values():
        # Stable chronological order is significant for the first-seen cap.
        events = sorted(events, key=lambda item: item[0])
        current_paths: list[str] = []
        prev_ts: float | None = None
        for ts_ms, path in events:
            if prev_ts is not None and (ts_ms - prev_ts) > window:
                if current_paths:
                    sessions.append(unique(current_paths))
                current_paths = [path]
            else:
                current_paths.append(path)
            prev_ts = ts_ms
        if current_paths:
            sessions.append(unique(current_paths))

    multi_page = 0
    total_pages = 0
    for unique_paths in sessions:
        total_pages += len(unique_paths)
        if len(unique_paths) >= 2:
            multi_page += 1
            capped = sorted(unique_paths[:first_seen_limit]) if first_seen_limit is not None else unique_paths[:50]
            for i in range(len(capped)):
                for j in range(i + 1, len(capped)):
                    pair_counts[(capped[i], capped[j])] += 1

    session_count = len(sessions)
    avg_pages = round(total_pages / session_count, 2) if session_count else 0.0
    top_pairs = [
        {
            "paths": [a, b],
            "path_a": a,
            "path_b": b,
            "count": count,
            "co_fetches": count,
        }
        for (a, b), count in sorted(pair_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:top_pairs_limit]
    ]
    return {
        "window_ms": bundle_sessions_ms,
        "bundle_window_ms": bundle_sessions_ms,
        "session_count": session_count,
        "multi_page_sessions": multi_page,
        "avg_pages_per_session": avg_pages,
        "top_co_fetched_pairs": top_pairs,
    }


def _record_spoof_evidence(
    line_spoof_reasons,
    spoofed_reasons,
    asn,
    spoofed_asns,
    ip,
    spoofed_ips,
    has_path,
    path,
    spoofed_paths,
    ua,
    spoofed_uas,
):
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


def _cached_ip_verdict(bot, ip, ip_verify_cache, bot_index):
    cache_key = (bot, ip)
    verdict = ip_verify_cache.get(cache_key)
    if verdict is None:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            verdict = "unverified"
        else:
            verdict = "verified" if bot_index.contains(addr) else "spoofed"
        ip_verify_cache[cache_key] = verdict
    return verdict


def _record_request_details(
    status,
    has_path,
    path,
    hallucinated_404s,
    entry,
    asn,
    ip,
    accept_class,
    global_paths,
):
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


def _record_status_coverage(
    path,
    has_path,
    req_host,
    sitemap_hosts,
    sitemap_path_hosts,
    cov_any_paths,
    entry,
    status,
    cov_2xx_paths,
    cov_3xx_paths,
    cov_err_paths,
):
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


def _classify_log_agent(ua, agents, cf_cat, bot_score, accept_class):
    if ua in agents:
        bot, role = agents[ua]
    else:
        bot, role = identify_bot(ua)
        if len(agents) < 256 and len(ua) <= 1024:
            agents[ua] = (bot, role)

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


def analyze_bot_logs(
    lines,
    *,
    max_lines: int | None = 50_000,
    top_paths=10,
    sitemap_urls: list[str] | None = None,
    ip_ranges_dir: Path | str | None = None,
    ip_ranges: dict[str, list[Any]] | None = None,
    bundle_sessions_ms: int = 500,
):
    """Analyze Combined or JSONL server logs for AI crawlers, silent blocks, spoofed UAs, Accept negotiation, IP verification, Web Bot Auth, and fan-out sessions."""
    require(isinstance(top_paths, int) and not isinstance(top_paths, bool) and top_paths > 0, "top_paths must be positive")
    require(
        isinstance(bundle_sessions_ms, int)
        and not isinstance(bundle_sessions_ms, bool)
        and 0 <= bundle_sessions_ms <= MAX_BUNDLE_SESSIONS_MS,
        f"bundle_sessions_ms must be an integer between 0 and {MAX_BUNDLE_SESSIONS_MS}",
    )
    loaded_ip_ranges, ignored_ip_range_files = _normalize_ip_ranges_arg(ip_ranges_dir, ip_ranges)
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

    web_bot_auth_hits = 0
    signature_agents = Counter()
    live_events: dict[tuple[str, str], list[tuple[float, str]]] = defaultdict(list)

    ip_verified_hits = 0
    ip_unverified_hits = 0
    ip_spoofed_hits = 0
    ip_unknown_bot_hits = 0
    ip_per_bot: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "verified_hits": 0,
            "unverified_hits": 0,
            "spoofed_ip_hits": 0,
            "unknown_bot_hits": 0,
        }
    )
    bot_ip_indices: dict[str, _BotIpIndex | None] = {}
    ip_verify_cache: dict[tuple[str, str], str] = {}

    # Repeated agents need only one ordered scan of BOT_PATTERNS per batch.
    agents = {}
    for index, line in enumerate(lines):
        if max_lines is not None and index >= max_lines:
            raise ValueError(f"Log input exceeds {max_lines} lines")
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
        sig_agent = parsed["signature_agent"]
        ts_ms = parsed["timestamp_ms"]

        if sig_agent:
            web_bot_auth_hits += 1
            signature_agents[sig_agent] += 1

        if cf_cat:
            cf_categories[cf_cat] += 1

        bot, role, is_chrome_58, line_spoof_reasons = _classify_log_agent(
            ua,
            agents,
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
                has_path,
                path,
                spoofed_paths,
                ua,
                spoofed_uas,
            )

        if not bot:
            continue

        bot_hits += 1
        entry = stats[bot]
        entry["role"] = role
        entry["hits"] += 1
        _record_status_coverage(
            path,
            has_path,
            req_host,
            sitemap_hosts,
            sitemap_path_hosts,
            cov_any_paths,
            entry,
            status,
            cov_2xx_paths,
            cov_3xx_paths,
            cov_err_paths,
        )
        _record_request_details(
            status,
            has_path,
            path,
            hallucinated_404s,
            entry,
            asn,
            ip,
            accept_class,
            global_paths,
        )

        if bot in LIVE_FETCHER_BOTS and ip and ts_ms is not None and has_path and path is not None:
            live_events[(bot, ip)].append((ts_ms, path))

        if loaded_ip_ranges is not None:
            if bot not in bot_ip_indices:
                bot_nets = loaded_ip_ranges.get(bot)
                bot_ip_indices[bot] = _BotIpIndex(bot_nets) if bot_nets else None
            bot_index = bot_ip_indices[bot]
            pb = ip_per_bot[bot]
            if bot_index is None:
                ip_unknown_bot_hits += 1
                pb["unknown_bot_hits"] += 1
            elif not ip:
                ip_unverified_hits += 1
                pb["unverified_hits"] += 1
            else:
                verdict = _cached_ip_verdict(bot, ip, ip_verify_cache, bot_index)
                if verdict == "verified":
                    ip_verified_hits += 1
                    pb["verified_hits"] += 1
                elif verdict == "spoofed":
                    ip_spoofed_hits += 1
                    pb["spoofed_ip_hits"] += 1
                else:
                    ip_unverified_hits += 1
                    pb["unverified_hits"] += 1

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

    if loaded_ip_ranges is not None and ip_spoofed_hits > 0:
        warnings.append(
            {
                "code": "spoofed_bot_ip_detected",
                "severity": "warning",
                "hits": ip_spoofed_hits,
                "message": (
                    f"Detected {ip_spoofed_hits} bot hit(s) claiming an official bot User-Agent "
                    "from an IP address outside the loaded CIDR ranges."
                ),
            }
        )

    if loaded_ip_ranges is not None and ignored_ip_range_files:
        warnings.append(
            {
                "code": "ignored_ip_range_files",
                "severity": "warning",
                "ignored_files": list(ignored_ip_range_files),
                "message": (
                    f"Ignored {len(ignored_ip_range_files)} unrecognized IP range file(s): "
                    f"{', '.join(ignored_ip_range_files)}. Use vendor-qualified filenames or explicit bot metadata."
                ),
            }
        )

    total_wildcard_accept = total_wildcard_only + total_other_with_wildcard
    accept_observed = bot_hits - total_missing_accept
    fanout_sessions = _bundle_fanout_sessions(
        live_events,
        bundle_sessions_ms=bundle_sessions_ms,
    )

    report = {
        "total_lines": total_lines,
        "parsed_lines": parsed_lines,
        "ai_search_bot_hits": bot_hits,
        "spoofed_ai_ua_detected": spoofed_hits > 0,
        "web_bot_auth_hits": web_bot_auth_hits,
        "signature_agents": dict(sorted(signature_agents.items())),
        "fanout_sessions": fanout_sessions,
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

    if loaded_ip_ranges is not None:
        ip_ver_block: dict[str, Any] = {
            "verified_hits": ip_verified_hits,
            "unverified_hits": ip_unverified_hits,
            "spoofed_ip_hits": ip_spoofed_hits,
            "unknown_bot_hits": ip_unknown_bot_hits,
            "per_bot": {b: dict(ip_per_bot[b]) for b in sorted(ip_per_bot)},
        }
        if ignored_ip_range_files:
            ip_ver_block["ignored_files"] = list(ignored_ip_range_files)
        report["ip_verification"] = ip_ver_block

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
        f"- RFC 9421 Web Bot Auth (`Signature-Agent`) hits: {report.get('web_bot_auth_hits', 0)}",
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
    ip_ver = report.get("ip_verification")
    if isinstance(ip_ver, dict):
        lines.extend(
            [
                "",
                "## Official CIDR IP Verification",
                "",
                f"- Verified hits: {ip_ver['verified_hits']}",
                f"- Unverified hits: {ip_ver['unverified_hits']}",
                f"- Spoofed IP hits: {ip_ver['spoofed_ip_hits']}",
                f"- Unknown bot hits (no range loaded): {ip_ver['unknown_bot_hits']}",
            ]
        )
    fs = report.get("fanout_sessions")
    if isinstance(fs, dict) and fs.get("session_count", 0) > 0:
        lines.extend(
            [
                "",
                "## Query Fan-Out Session Bundling",
                "",
                f"- Window: {fs['bundle_window_ms']} ms",
                f"- Sessions: {fs['session_count']} (multi-page: {fs['multi_page_sessions']}, avg pages/session: {fs['avg_pages_per_session']})",
            ]
        )
        if fs.get("top_co_fetched_pairs"):
            lines.extend(["", "| Path A | Path B | Co-Fetches |", "| --- | --- | ---: |"])
            for pair in fs["top_co_fetched_pairs"]:
                lines.append(f"| {md(pair['path_a'])} | {md(pair['path_b'])} | {pair['co_fetches']} |")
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
        "--ip-ranges-dir",
        type=Path,
        default=None,
        help="Optional directory of official bot CIDR JSON/TXT files for offline IP verification",
    )
    parser.add_argument(
        "--bundle-sessions-ms",
        type=int,
        default=500,
        help="Time window in ms for bundling consecutive live-fetcher hits into fan-out sessions (default: 500)",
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
    ip_ranges_dir = getattr(args, "ip_ranges_dir", None)
    bundle_sessions_ms = getattr(args, "bundle_sessions_ms", 500)
    report = analyze_bot_logs(
        lines,
        max_lines=None,  # CLI files retain the existing byte limit.
        top_paths=args.top_paths,
        sitemap_urls=sitemap_urls,
        ip_ranges_dir=ip_ranges_dir,
        bundle_sessions_ms=bundle_sessions_ms,
    )
    inputs = tuple(p for p in (args.log_path, getattr(args, "sitemap", None)) if p is not None)
    emit(args, report, render_bot_logs_markdown(report), _render_csv(report), inputs=inputs)
    return 1 if args.fail_on_block and report["silent_block_alerts"] else 0
