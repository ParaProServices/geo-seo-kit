"""Audit AI-cited domain URLs for 404/410/5xx dead links, auth blocks, noindex, robots, canonical drift, and redirect chains."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from . import network
from .common import emit, md, read_json, report_options, require

Report = dict[str, Any]

DEAD_STATUSES = frozenset({0, 404, 410})
BLOCKED_STATUSES = frozenset({401, 403, 429, 451})
MAX_CRAWL_PAGES = 500
SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}

_NOINDEX_RE = re.compile(r"(?:^|[ ,])(?:noindex|none)\b", re.I)
_DIRECTIVE_SCOPE_RE = re.compile(r"^([\w*-]+)\s*:\s*")
_NON_BOT_DIRECTIVES = frozenset(
    {
        "max-snippet",
        "max-image-preview",
        "max-video-preview",
        "unavailable_after",
    }
)
_RELEVANT_ROBOT_SCOPES = frozenset(
    {
        "*",
        "all",
        "googlebot",
        "bingbot",
        "oai-searchbot",
        "gptbot",
        "chatgpt-user",
        "perplexitybot",
        "perplexity-user",
        "claudebot",
        "claude-searchbot",
        "claude-user",
    }
)


def _normalize_domain(raw: str) -> str:
    text = str(raw or "").strip().casefold()
    if not text:
        return ""
    try:
        if "://" in text:
            host = (urlsplit(text).hostname or "").casefold()
        else:
            host = text.split("/", 1)[0].split(":", 1)[0]
    except ValueError:
        return ""
    host = host.lstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _safe_url_hostname(raw_url: str) -> str:
    try:
        return (urlsplit(str(raw_url or "")).hostname or "").casefold()
    except ValueError:
        return ""


def _safe_urljoin(base_url: str, href: str) -> str:
    try:
        return urljoin(base_url, href)
    except ValueError:
        return href


def _domain_matches(host: str, target_domains: list[str]) -> bool:
    clean = host.casefold().lstrip(".")
    if clean.startswith("www."):
        clean = clean[4:]
    if not clean:
        return False
    for dom in target_domains:
        if clean == dom or clean.endswith(f".{dom}"):
            return True
    return False


def normalize_cited_url(raw_url: str) -> str:
    """Normalize a cited URL: lowercase scheme/host, strip www., strip utm_* params and # fragments."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return ""

    host = parsed.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    if ":" in host:
        host = f"[{host}]"

    if port is not None and port != (443 if scheme == "https" else 80):
        netloc = f"{host}:{port}"
    else:
        netloc = host

    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    query = urlencode(kept_params, doseq=True)
    # Fragment (including #:~:text=... text-fragment anchors) is stripped.
    return urlunsplit((scheme, netloc, path, query, ""))


def _lookup_key(raw_url: str) -> str:
    """Normalized key for matching cited URLs against crawl_pages entries."""
    norm = normalize_cited_url(raw_url)
    if norm:
        return norm
    return str(raw_url or "").strip()


class _HeadSignalsParser(HTMLParser):
    """Extract <meta name='robots'> / googlebot and <link rel='canonical'> from HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.robots_meta: list[str] = []
        self.canonicals: list[str] = []
        self.base_href: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}
        if tag_l == "base" and not self.base_href and attr_map.get("href"):
            self.base_href = attr_map["href"]
        elif tag_l == "meta":
            name = attr_map.get("name", "").lower()
            content = attr_map.get("content", "")
            if name in ("robots", "googlebot", "oai-searchbot", "gptbot") and content:
                self.robots_meta.append(content)
        elif tag_l == "link":
            rel_tokens = attr_map.get("rel", "").lower().split()
            href = attr_map.get("href", "")
            if "canonical" in rel_tokens and href:
                self.canonicals.append(href)


def _extract_html_signals(html: str, base_url: str) -> dict[str, Any]:
    parser = _HeadSignalsParser()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, RecursionError, ValueError) as exc:
        raise ValueError("Malformed or excessively nested markup") from exc
    effective_base = network.resolve(base_url, parser.base_href) if parser.base_href else base_url
    canonical_url = ""
    if parser.canonicals:
        raw_canon = parser.canonicals[0]
        canonical_url = network.resolve(effective_base, raw_canon) or raw_canon
    return {
        "robots_meta": parser.robots_meta,
        "canonical_url": canonical_url,
    }


def _has_noindex_directive(robots_meta: Any, x_robots_tag: Any) -> bool:
    values: list[str] = []

    def _collect_meta(raw: Any) -> None:
        if raw is None:
            return
        if isinstance(raw, str):
            if raw.strip():
                values.append(raw.strip())
        elif isinstance(raw, dict):
            content = raw.get("content")
            if isinstance(content, str) and content.strip():
                values.append(content.strip())
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                _collect_meta(item)

    _collect_meta(robots_meta)

    header_list: list[str] = []
    if isinstance(x_robots_tag, str) and x_robots_tag.strip():
        header_list.append(x_robots_tag.strip())
    elif isinstance(x_robots_tag, (list, tuple)):
        for item in x_robots_tag:
            if isinstance(item, str) and item.strip():
                header_list.append(item.strip())

    for header in header_list:
        applicable = True
        for part in header.lower().split(","):
            token = part.strip()
            if not token:
                continue
            scope_match = _DIRECTIVE_SCOPE_RE.match(token)
            if scope_match and scope_match.group(1) not in _NON_BOT_DIRECTIVES:
                applicable = scope_match.group(1) in _RELEVANT_ROBOT_SCOPES
                token = token[scope_match.end() :].strip()
            if applicable and token:
                values.append(token)

    combined = " ".join(" ".join(v.split()) for v in values).lower()
    return bool(_NOINDEX_RE.search(combined))


def _parse_http_status(raw: Any) -> int | None:
    """Normalize integer or valid 3-digit HTTP status code string (or '0'); reject booleans and invalid values."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= 599 else None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned == "0":
            return 0
        if re.fullmatch(r"\d{3}", cleaned):
            num = int(cleaned)
            return num if 100 <= num <= 599 else None
    return None


def _collect_source_citations(
    source: Any,
    default_engine: str = "",
) -> list[tuple[str, str, int]]:
    """Recursively collect (raw_url, engine, weight) tuples with strict precedence to avoid double-counting."""
    out: list[tuple[str, str, int]] = []
    if source is None:
        return out
    if isinstance(source, str):
        text = source.strip()
        if text.lower().startswith(("http://", "https://")):
            out.append((text, default_engine, 1))
        return out
    if isinstance(source, (list, tuple)):
        for item in source:
            out.extend(_collect_source_citations(item, default_engine=default_engine))
        return out
    if not isinstance(source, dict):
        return out

    engine = str(source.get("engine") or default_engine or "").strip()

    # Priority 1: Authoritative per-run records (raw answers or scored_runs).
    # Never also traverse aggregate/subset projections (prompt_consensus, drift_findings, correction_targets).
    if isinstance(source.get("answers"), (list, tuple)):
        out.extend(_collect_source_citations(source["answers"], default_engine=engine))
        return out
    if isinstance(source.get("scored_runs"), (list, tuple)):
        out.extend(_collect_source_citations(source["scored_runs"], default_engine=engine))
        return out

    # Priority 2: Native analyze_fanout() report (`funnel.cited_urls` + summary `traces`).
    # If `traces` already carry raw citations, prefer `traces`; otherwise consume `funnel.cited_urls` once.
    if isinstance(source.get("funnel"), dict) and isinstance(source["funnel"].get("cited_urls"), (list, tuple)):
        trace_citations: list[tuple[str, str, int]] = []
        if isinstance(source.get("traces"), (list, tuple)):
            trace_citations = _collect_source_citations(source["traces"], default_engine=engine)
        if trace_citations:
            return trace_citations
        funnel_engine = engine
        if not funnel_engine and isinstance(source.get("summary"), dict):
            sum_engines = source["summary"].get("engines")
            if isinstance(sum_engines, (list, tuple)) and len(sum_engines) == 1 and str(sum_engines[0]).strip():
                funnel_engine = str(sum_engines[0]).strip()
        out.extend(_collect_source_citations(source["funnel"]["cited_urls"], default_engine=funnel_engine))
        return out

    # Priority 3: Scored brand-audit report without `scored_runs` (legacy snapshots).
    if isinstance(source.get("prompt_consensus"), (list, tuple)):
        pc_cites = _collect_source_citations(source["prompt_consensus"], default_engine=engine)
        if pc_cites:
            return pc_cites

    # Direct single citation entry: {"url": ..., "engine": ..., "engines": [...], "citation_count": ...}
    direct_url = source.get("url") or source.get("uri")
    if isinstance(direct_url, str) and direct_url.strip().lower().startswith(("http://", "https://")):
        raw_count = source.get("citation_count", source.get("drift_citations", 1))
        weight = int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0 else 1
        engines_val = source.get("engines")
        if isinstance(engines_val, (list, tuple)) and engines_val:
            clean_engines = [str(e).strip() for e in engines_val if str(e).strip()]
            if clean_engines:
                out.append((direct_url.strip(), clean_engines[0], weight))
                for extra_eng in clean_engines[1:]:
                    out.append((direct_url.strip(), extra_eng, 0))
            else:
                out.append((direct_url.strip(), engine, weight))
        else:
            out.append((direct_url.strip(), engine, weight))

    # URL lists commonly present in brand-audit snapshots, fanout traces, and normalized logs
    for key in (
        "cited_urls",
        "citations",
        "third_party_cited_urls",
        "urls",
        "sources",
        "links",
    ):
        val = source.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                out.extend(_collect_source_citations(item, default_engine=engine))

    # Strict precedence between drift_findings (per-finding detail) and correction_targets (aggregate):
    # never count both for the same report.
    has_drift = isinstance(source.get("drift_findings"), (list, tuple)) and len(source["drift_findings"]) > 0
    if has_drift:
        out.extend(_collect_source_citations(source["drift_findings"], default_engine=engine))
    elif isinstance(source.get("correction_targets"), (list, tuple)):
        out.extend(_collect_source_citations(source["correction_targets"], default_engine=engine))

    # Other nested containers in fanout JSON or OpenAI/Gemini/Claude traces
    for container_key in (
        "traces",
        "per_trace",
        "results",
        "entries",
        "items",
        "annotations",
        "grounding_chunks",
    ):
        val = source.get(container_key)
        if isinstance(val, (list, tuple, dict)):
            out.extend(_collect_source_citations(val, default_engine=engine))

    if isinstance(source.get("top_cited_pages"), dict):
        for val in source["top_cited_pages"].values():
            out.extend(_collect_source_citations(val, default_engine=engine))
    elif isinstance(source.get("top_cited_pages"), (list, tuple)):
        out.extend(_collect_source_citations(source["top_cited_pages"], default_engine=engine))

    # OpenAI Responses style nested url_citation object
    if isinstance(source.get("url_citation"), dict):
        out.extend(_collect_source_citations(source["url_citation"], default_engine=engine))
    if isinstance(source.get("web"), dict):
        out.extend(_collect_source_citations(source["web"], default_engine=engine))

    return out


def extract_domain_cited_urls(
    sources: Any,
    domains: str | list[str] | tuple[str, ...] | set[str],
) -> list[Report]:
    """Extract and deduplicate cited URLs matching target domains across snapshots, fanout JSON, or raw URL lists."""
    raw_domains = [domains] if isinstance(domains, str) else list(domains or ())
    norm_domains = sorted({_normalize_domain(d) for d in raw_domains if _normalize_domain(d)})
    require(bool(norm_domains), "domains must contain at least one valid domain")

    counts: Counter[str] = Counter()
    engines_by_url: dict[str, set[str]] = defaultdict(set)
    raw_variants: dict[str, set[str]] = defaultdict(set)

    for raw_url, engine, weight in _collect_source_citations(sources):
        norm_url = normalize_cited_url(raw_url)
        if not norm_url:
            continue
        host = _safe_url_hostname(norm_url)
        if not _domain_matches(host, norm_domains):
            continue
        counts[norm_url] += weight
        if engine:
            engines_by_url[norm_url].add(engine)
        raw_variants[norm_url].add(raw_url)

    extracted: list[Report] = []
    for url, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        extracted.append(
            {
                "url": url,
                "citation_count": count,
                "engines": sorted(engines_by_url[url]),
                "raw_urls": sorted(raw_variants[url]),
            }
        )
    return extracted


def _count_redirect_hops(record: dict[str, Any], original_url: str) -> int:
    raw_hops = record.get("redirect_hops")
    if isinstance(raw_hops, int) and not isinstance(raw_hops, bool) and raw_hops >= 0:
        return raw_hops
    chain = record.get("redirect_chain")
    if chain is None:
        chain = record.get("hops") or record.get("responses")
    if not isinstance(chain, (list, tuple)) or not chain:
        return 0
    if all(isinstance(item, dict) for item in chain):
        return sum(
            1
            for item in chain
            if (st := _parse_http_status(item.get("status", item.get("status_code")))) is not None
            and 300 <= st < 400
        )
    if all(isinstance(item, str) for item in chain):
        if _lookup_key(chain[0]) == _lookup_key(original_url):
            return max(0, len(chain) - 1)
        return len(chain)
    return 0


def _normalize_cited_entries(cited_entries: Any) -> list[Report]:
    require(isinstance(cited_entries, (list, tuple)), "cited_entries must be a list of URLs or citation dicts")
    merged_counts: Counter[str] = Counter()
    merged_engines: dict[str, set[str]] = defaultdict(set)
    merged_raw: dict[str, set[str]] = defaultdict(set)

    for idx, entry in enumerate(cited_entries):
        if isinstance(entry, str):
            raw_url = entry.strip()
            require(bool(raw_url), f"cited_entries[{idx}] must be non-empty")
            norm = normalize_cited_url(raw_url) or raw_url
            merged_counts[norm] += 1
            merged_raw[norm].add(raw_url)
        elif isinstance(entry, dict):
            raw_url = str(entry.get("url") or "").strip()
            require(bool(raw_url), f"cited_entries[{idx}].url must be non-empty")
            norm = normalize_cited_url(raw_url) or raw_url
            raw_c = entry.get("citation_count", 1)
            require(
                isinstance(raw_c, int) and not isinstance(raw_c, bool) and raw_c >= 0,
                f"cited_entries[{idx}].citation_count must be a non-negative integer",
            )
            merged_counts[norm] += raw_c
            merged_raw[norm].add(raw_url)
            engines_raw = entry.get("engines")
            if engines_raw is not None:
                require(isinstance(engines_raw, (list, tuple)), f"cited_entries[{idx}].engines must be a list of strings")
                for e_idx, eng in enumerate(engines_raw):
                    require(isinstance(eng, str), f"cited_entries[{idx}].engines[{e_idx}] must be a string")
                    if eng.strip():
                        merged_engines[norm].add(eng.strip())
            if entry.get("engine") is not None:
                require(isinstance(entry["engine"], str), f"cited_entries[{idx}].engine must be a string")
                if entry["engine"].strip():
                    merged_engines[norm].add(entry["engine"].strip())
            raw_urls_val = entry.get("raw_urls")
            if raw_urls_val is not None:
                require(isinstance(raw_urls_val, (list, tuple)), f"cited_entries[{idx}].raw_urls must be a list of strings")
                for v_idx, variant in enumerate(raw_urls_val):
                    require(isinstance(variant, str), f"cited_entries[{idx}].raw_urls[{v_idx}] must be a string")
                    if variant.strip():
                        merged_raw[norm].add(variant.strip())
        else:
            raise ValueError(f"cited_entries[{idx}] must be a URL string or dict")

    return [
        {
            "url": url,
            "citation_count": count,
            "engines": sorted(merged_engines[url]),
            "raw_urls": sorted(merged_raw[url]),
        }
        for url, count in sorted(merged_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def _record_priority_key(rec: dict[str, Any]) -> tuple[int, int, str]:
    """Deterministic ordering key for colliding crawl records: worst health first, independent of input order."""
    status_code = _parse_http_status(rec.get("status_code", rec.get("status")))
    error_msg = str(rec.get("error") or "").strip()
    url = str(rec.get("url") or "").strip()
    if error_msg or (
        status_code is not None
        and (status_code in DEAD_STATUSES or (400 <= status_code < 600 and status_code not in BLOCKED_STATUSES))
    ):
        rank = 0
    elif status_code in BLOCKED_STATUSES:
        rank = 1
    elif (
        _has_noindex_directive(rec.get("robots_meta"), rec.get("x_robots_tag"))
        or rec.get("robots_allowed") is False
        or _count_redirect_hops(rec, url) >= 2
    ):
        rank = 2
    elif status_code is not None:
        rank = 3
    else:
        rank = 4
    return (rank, status_code if status_code is not None else 999, url)


def _index_crawl_pages(crawl_pages: Any) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Build (exact_index, normalized_index) deterministically so reversed input order never changes results."""
    exact_index: dict[str, dict[str, Any]] = {}
    norm_index: dict[str, dict[str, Any]] = {}
    if crawl_pages is None:
        return exact_index, norm_index

    def _insert(raw_url: str, item: dict[str, Any]) -> None:
        exact_key = raw_url.strip()
        norm_key = _lookup_key(exact_key)
        cand_key = _record_priority_key(item)
        if exact_key not in exact_index or cand_key < _record_priority_key(exact_index[exact_key]):
            exact_index[exact_key] = item
        if norm_key not in norm_index or cand_key < _record_priority_key(norm_index[norm_key]):
            norm_index[norm_key] = item

    if isinstance(crawl_pages, dict):
        require(len(crawl_pages) <= MAX_CRAWL_PAGES, f"crawl_pages exceeds maximum of {MAX_CRAWL_PAGES} entries")
        for raw_url, rec in crawl_pages.items():
            require(isinstance(rec, dict), f"crawl_pages[{raw_url!r}] must be an object")
            item = dict(rec)
            item.setdefault("url", str(raw_url))
            _insert(str(item["url"]), item)
        return exact_index, norm_index

    require(isinstance(crawl_pages, (list, tuple)), "crawl_pages must be a list or dict")
    require(len(crawl_pages) <= MAX_CRAWL_PAGES, f"crawl_pages exceeds maximum of {MAX_CRAWL_PAGES} entries")
    for idx, rec in enumerate(crawl_pages):
        require(isinstance(rec, dict), f"crawl_pages[{idx}] must be an object")
        raw_url = str(rec.get("url") or "").strip()
        require(bool(raw_url), f"crawl_pages[{idx}].url must be non-empty")
        _insert(raw_url, dict(rec))
    return exact_index, norm_index


def _live_inspect_url(url: str, *, timeout_s: float) -> dict[str, Any]:
    resp = network.fetch(url, timeout=timeout_s)
    last_hop = resp.hops[-1] if resp.hops else {}
    x_robots = last_hop.get("x_robots_tag") or []
    html_signals = (
        _extract_html_signals(resp.body, resp.url or url)
        if resp.body
        else {"robots_meta": [], "canonical_url": ""}
    )
    redirect_hops = sum(
        1 for hop in resp.hops if isinstance(hop.get("status"), int) and 300 <= hop["status"] < 400
    )
    return {
        "url": url,
        "final_url": resp.url or url,
        "status_code": resp.status,
        "robots_meta": html_signals["robots_meta"],
        "x_robots_tag": x_robots,
        "canonical_url": html_signals["canonical_url"] or None,
        "robots_allowed": None,
        "redirect_hops": redirect_hops,
        "redirect_chain": [h.get("url") for h in resp.hops if h.get("url")],
        "error": resp.error or None,
    }


def audit_dead_cited_urls(
    cited_entries: list[str] | list[Report],
    crawl_pages: list[dict[str, Any]] | dict[str, dict[str, Any]] | None = None,
    *,
    fetch_live: bool = False,
    allow_private: bool = False,
    timeout_s: float = 15.0,
) -> Report:
    """Audit cited domain URLs offline against crawl_pages or live via SSRF-safe parapro_aeo.network."""
    require(
        isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool) and timeout_s > 0,
        "timeout_s must be a positive number",
    )
    if fetch_live:
        require(
            not allow_private,
            "allow_private=True is disabled by parapro_aeo.network SSRF policy; use offline crawl_pages fixtures for private targets.",
        )

    entries = _normalize_cited_entries(cited_entries)
    exact_crawl_index, norm_crawl_index = _index_crawl_pages(crawl_pages)

    results: list[Report] = []
    flat_findings: list[Report] = []
    finding_counts: Counter[str] = Counter()

    healthy_count = 0
    dead_count = 0
    blocked_count = 0
    issue_count = 0
    unchecked_count = 0

    for entry in entries:
        url = entry["url"]
        key = _lookup_key(url)
        exact_matches = [exact_crawl_index[ru] for ru in entry.get("raw_urls", ()) if ru in exact_crawl_index]
        if exact_matches:
            page_rec = min(exact_matches, key=_record_priority_key)
        else:
            page_rec = norm_crawl_index.get(key)
        checked_via = "crawl_pages"

        if page_rec is None:
            if fetch_live:
                page_rec = _live_inspect_url(url, timeout_s=float(timeout_s))
                checked_via = "live_fetch"
            else:
                unchecked_count += 1
                results.append(
                    {
                        "url": url,
                        "final_url": url,
                        "citation_count": entry["citation_count"],
                        "engines": entry["engines"],
                        "status_code": None,
                        "checked_via": "unchecked",
                        "health": "unchecked",
                        "redirect_hops": 0,
                        "canonical_url": None,
                        "robots_allowed": None,
                        "error": None,
                        "findings": [],
                    }
                )
                continue

        # Parse inline HTML if provided in offline crawl_pages
        robots_meta = page_rec.get("robots_meta")
        x_robots_tag = page_rec.get("x_robots_tag")
        canonical_url = page_rec.get("canonical_url", page_rec.get("canonical"))
        final_url = str(page_rec.get("final_url") or url).strip() or url
        if isinstance(page_rec.get("html"), str) and page_rec["html"].strip():
            parsed_html = _extract_html_signals(page_rec["html"], final_url)
            if not robots_meta:
                robots_meta = parsed_html["robots_meta"]
            if not canonical_url:
                canonical_url = parsed_html["canonical_url"]

        status_raw = page_rec.get("status_code", page_rec.get("status"))
        status_code = _parse_http_status(status_raw)

        error_msg = str(page_rec.get("error") or "").strip() or None
        robots_allowed = page_rec.get("robots_allowed")
        redirect_hops = _count_redirect_hops(page_rec, url)

        url_findings: list[Report] = []

        def _add_finding(code: str, severity: str, message: str, fix: str) -> None:
            finding = {
                "code": code,
                "severity": severity,
                "url": url,
                "citation_count": entry["citation_count"],
                "engines": entry["engines"],
                "message": message,
                "fix": fix,
            }
            url_findings.append(finding)
            flat_findings.append(finding)
            finding_counts[code] += 1

        is_dead = False
        is_blocked = False

        if error_msg:
            is_dead = True
            _add_finding(
                "cited_url_dead",
                "high",
                f"Cited URL {url} failed to fetch ({error_msg}).",
                "Restore the URL or serve a direct 301 redirect to the canonical live equivalent.",
            )
        elif status_code in BLOCKED_STATUSES:
            is_blocked = True
            _add_finding(
                "cited_url_blocked_or_auth",
                "high",
                f"Cited URL {url} returned HTTP {status_code} (blocked/auth/rate-limited).",
                "Allow public AI crawlers and retrieval bots to fetch this cited page without 401/403/429/451 blocks.",
            )
        elif status_code in DEAD_STATUSES or (status_code is not None and 400 <= status_code < 600):
            is_dead = True
            _add_finding(
                "cited_url_dead",
                "high",
                f"Cited URL {url} returned HTTP {status_code}.",
                "Restore the page (200 OK) or add a single-hop 301 redirect to the canonical replacement page.",
            )

        if _has_noindex_directive(robots_meta, x_robots_tag):
            _add_finding(
                "cited_url_noindex",
                "medium",
                f"Cited URL {url} emits a noindex/none robots directive.",
                "Remove noindex/none from meta robots and X-Robots-Tag so AI search engines keep indexing this cited page.",
            )

        if robots_allowed is False:
            _add_finding(
                "cited_url_robots_disallowed",
                "medium",
                f"Cited URL {url} is disallowed by robots.txt.",
                "Update robots.txt to permit discovery bots to crawl this actively cited URL.",
            )

        if isinstance(canonical_url, str) and canonical_url.strip():
            raw_canon = canonical_url.strip()
            resolved_canon = _safe_urljoin(final_url, raw_canon) or raw_canon
            canon_norm = _lookup_key(resolved_canon)
            expected_norm = _lookup_key(final_url)
            if canon_norm and expected_norm and canon_norm != expected_norm:
                _add_finding(
                    "cited_url_canonical_mismatch",
                    "medium",
                    f"Cited URL {url} declares canonical {raw_canon} (differs from {final_url}).",
                    "Align rel=canonical with the cited URL or 301 redirect the cited URL to the canonical target.",
                )

        if redirect_hops >= 2:
            _add_finding(
                "cited_url_redirect_chain",
                "low",
                f"Cited URL {url} traverses {redirect_hops} redirect hops before reaching {final_url}.",
                "Collapse multi-hop redirects into a single direct 301 redirect to the final URL.",
            )

        if is_dead:
            dead_count += 1
        if is_blocked:
            blocked_count += 1
        if url_findings:
            issue_count += 1
            health = "dead" if is_dead else ("blocked" if is_blocked else "issues")
        elif status_code is None:
            unchecked_count += 1
            health = "unchecked"
        else:
            healthy_count += 1
            health = "healthy"

        results.append(
            {
                "url": url,
                "final_url": final_url,
                "citation_count": entry["citation_count"],
                "engines": entry["engines"],
                "status_code": status_code,
                "checked_via": checked_via,
                "health": health,
                "redirect_hops": redirect_hops,
                "canonical_url": canonical_url.strip() if isinstance(canonical_url, str) and canonical_url.strip() else None,
                "robots_allowed": robots_allowed if isinstance(robots_allowed, bool) else None,
                "error": error_msg,
                "findings": url_findings,
            }
        )

    flat_findings.sort(
        key=lambda f: (
            -f["citation_count"],
            SEVERITY_RANK.get(f["severity"], 9),
            f["url"],
            f["code"],
        )
    )

    ok = issue_count == 0
    total_cited = len(results)
    return {
        "ok": ok,
        "mode": "live" if fetch_live else "offline",
        "total_cited_urls": total_cited,
        "healthy_count": healthy_count,
        "dead_count": dead_count,
        "blocked_count": blocked_count,
        "issue_count": issue_count,
        "total_findings": len(flat_findings),
        "unchecked_count": unchecked_count,
        "summary": {
            "total_cited_urls": total_cited,
            "healthy_count": healthy_count,
            "dead_count": dead_count,
            "blocked_count": blocked_count,
            "issue_count": issue_count,
            "total_findings": len(flat_findings),
            "unchecked_count": unchecked_count,
            "by_code": dict(sorted(finding_counts.items())),
        },
        "cited_urls": results,
        "findings": flat_findings,
    }


def render_cited_urls_markdown(report: Report) -> str:
    lines = [
        "# Dead & Broken Cited URLs Audit",
        "",
        f"- Mode: `{report.get('mode', 'offline')}`",
        f"- Status: **{'PASS' if report['ok'] else 'ISSUES FOUND'}**",
        f"- Total cited URLs: {report['total_cited_urls']}",
        f"- Healthy: {report['healthy_count']} | Dead (4xx/5xx/error): {report['dead_count']} | Blocked (401/403/429/451): {report.get('blocked_count', 0)} | URLs with issues: {report['issue_count']}",
        "",
    ]
    if report["cited_urls"]:
        lines.extend(
            [
                "| Cited URL | Citations | Engines | Status | Health | Findings |",
                "| --- | ---: | --- | ---: | --- | --- |",
            ]
        )
        for row in report["cited_urls"]:
            codes = ", ".join(f"`{f['code']}`" for f in row["findings"]) or "none"
            engines = ", ".join(row["engines"]) or "-"
            status_disp = str(row["status_code"]) if row["status_code"] is not None else "-"
            lines.append(
                f"| {md(row['url'])} | {row['citation_count']} | {md(engines)} | "
                f"{status_disp} | {md(row['health'])} | {codes} |"
            )
    if report["findings"]:
        lines.extend(
            [
                "",
                "## Prioritized Findings",
                "",
                "| Severity | Citations | Code | URL | Details | Fix |",
                "| --- | ---: | --- | --- | --- | --- |",
            ]
        )
        for f in report["findings"]:
            code_clean = str(f["code"]).replace("`", "")
            lines.append(
                f"| {md(str(f['severity']).upper())} | {f['citation_count']} | `{code_clean}` | "
                f"{md(f['url'])} | {md(f['message'])} | {md(f['fix'])} |"
            )
    else:
        lines.extend(["", "No dead, blocked, or misconfigured cited URLs detected."])
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "--sources",
        type=Path,
        required=True,
        help="JSON file of brand-audit snapshots, fanout traces, or raw cited URL list",
    )
    parser.add_argument(
        "--domain",
        action="append",
        dest="domains",
        required=True,
        help="Target domain to filter cited URLs (repeatable)",
    )
    parser.add_argument(
        "--crawl-pages",
        type=Path,
        default=None,
        help="Offline crawl JSON (list or dict of {url, status_code, robots_meta, x_robots_tag, canonical_url, robots_allowed})",
    )
    parser.add_argument(
        "--fetch-live",
        action="store_true",
        help="Inspect uncached URLs live via SSRF-safe parapro_aeo.network",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-URL live HTTP timeout in seconds (default: 15.0)",
    )
    parser.add_argument(
        "--fail-on-issue",
        action="store_true",
        help="Exit 1 if any cited URL has dead/blocked/indexing findings",
    )
    report_options(parser)


def run(args) -> int:
    sources_payload = read_json(args.sources)
    cited_entries = extract_domain_cited_urls(sources_payload, args.domains)
    crawl_pages = None
    if args.crawl_pages is not None:
        raw_crawl = read_json(args.crawl_pages)
        crawl_pages = raw_crawl.get("pages", raw_crawl) if isinstance(raw_crawl, dict) and "pages" in raw_crawl else raw_crawl
    report = audit_dead_cited_urls(
        cited_entries,
        crawl_pages=crawl_pages,
        fetch_live=bool(args.fetch_live),
        timeout_s=float(args.timeout),
    )
    inputs = (args.sources, args.crawl_pages) if args.crawl_pages else (args.sources,)
    emit(args, report, render_cited_urls_markdown(report), inputs=inputs)
    if args.fail_on_issue and not report["ok"]:
        return 1
    return 0
