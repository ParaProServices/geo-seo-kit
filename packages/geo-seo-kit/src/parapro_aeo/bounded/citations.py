"""Evaluate cited URLs against supplied crawl records without live fetches."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from parapro_aeo.bounded.claims import _feed_html
from parapro_aeo.cited_urls import (
    _domain_matches,
    _has_noindex_directive,
    _HeadSignalsParser,
    _normalize_domain,
    _safe_url_hostname,
    _safe_urljoin,
)
from parapro_aeo.common import require as _require

_DEAD_STATUSES = frozenset({0, 404, 410})
_MAX_CRAWL_PAGES = 500
_MAX_CRAWL_HTML_CHARS = 500_000
_MAX_CITED_ENTRIES = 500
_BLOCKED_STATUSES = frozenset({401, 403, 429, 451})
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}


def _normalize_cited_url(raw_url: str) -> str:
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
    return urlunsplit((scheme, netloc, path, query, ""))


def _cited_lookup_key(raw_url: str) -> str:
    norm = _normalize_cited_url(raw_url)
    return norm if norm else str(raw_url or "").strip()


def _extract_head_signals(html_text: str, base_url: str) -> dict[str, Any]:
    parser = _HeadSignalsParser()
    _feed_html(parser, html_text)
    effective_base = _safe_urljoin(base_url, parser.base_href) if parser.base_href else base_url
    canonical_url = ""
    if parser.canonicals:
        raw_canon = parser.canonicals[0]
        canonical_url = _safe_urljoin(effective_base, raw_canon) or raw_canon
    return {
        "robots_meta": parser.robots_meta,
        "canonical_url": canonical_url,
    }
_RECOGNIZED_CITED_SOURCE_KEYS = frozenset(
    {
        "url",
        "uri",
        "cited_urls",
        "citations",
        "third_party_cited_urls",
        "urls",
        "sources",
        "links",
        "funnel",
        "scored_runs",
        "answers",
        "runs",
        "traces",
        "per_trace",
        "prompt_consensus",
        "results",
        "entries",
        "drift_findings",
        "wrong_claims",
        "correction_targets",
        "claim_sources",
        "items",
        "annotations",
        "grounding_chunks",
        "top_cited_pages",
        "url_citation",
        "web",
    }
)


def _collect_wrong_claims_citations(
    claims: list[Any],
    default_engine: str = "",
) -> list[tuple[str, str, int]]:
    out: list[tuple[str, str, int]] = []
    seen_per_answer: set[tuple[Any, str, str, str]] = set()
    for c_idx, claim in enumerate(claims):
        if not isinstance(claim, dict):
            continue
        eng = str(claim.get("engine") or default_engine or "").strip()
        prompt = str(claim.get("prompt") or "")
        ans_id = claim.get("index", c_idx)
        raw_list = claim.get("cited_urls")
        if not isinstance(raw_list, (list, tuple)):
            raw_list = claim.get("third_party_cited_urls")
        if not isinstance(raw_list, (list, tuple)):
            continue
        for u in raw_list:
            if not isinstance(u, str):
                continue
            text = u.strip()
            if not text.lower().startswith(("http://", "https://")):
                continue
            dedup_key = (ans_id, eng, prompt, _cited_lookup_key(text))
            if dedup_key in seen_per_answer:
                continue
            seen_per_answer.add(dedup_key)
            out.append((text, eng, 1))
    return out


def _collect_source_citations(source: Any, default_engine: str = "") -> list[tuple[str, str, int]]:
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

    # 1. Explicit fan-out report handling (funnel.cited_urls) with zero double counting
    if isinstance(source.get("funnel"), dict):
        traces_val = source.get("traces")
        if isinstance(traces_val, list) and any(
            isinstance(t, dict)
            and (
                (isinstance(t.get("cited_urls"), list) and t["cited_urls"])
                or (isinstance(t.get("citations"), list) and t["citations"])
            )
            for t in traces_val
        ):
            return _collect_source_citations(traces_val, default_engine=engine)
        funnel_cited = source["funnel"].get("cited_urls")
        if isinstance(funnel_cited, (list, tuple)):
            return _collect_source_citations(funnel_cited, default_engine=engine)
        return out

    # 2. Direct single-URL object
    direct_url = source.get("url") or source.get("uri")
    if isinstance(direct_url, str) and direct_url.strip().lower().startswith(("http://", "https://")):
        raw_count = source.get("citation_count", source.get("drift_citations", 1))
        weight = (
            int(raw_count)
            if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0
            else 1
        )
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

    # 3. Authoritative per-run / per-trace containers take strict precedence over derived summaries
    if isinstance(source.get("scored_runs"), list):
        out.extend(_collect_source_citations(source["scored_runs"], default_engine=engine))
        return out

    tier1_present = [k for k in ("answers", "runs", "traces", "per_trace") if isinstance(source.get(k), list)]
    if tier1_present:
        for k in tier1_present:
            out.extend(_collect_source_citations(source[k], default_engine=engine))
        return out

    if isinstance(source.get("prompt_consensus"), list) and any(
        isinstance(row, dict) and isinstance(row.get("cited_urls"), list) and row["cited_urls"]
        for row in source["prompt_consensus"]
    ):
        out.extend(_collect_source_citations(source["prompt_consensus"], default_engine=engine))
        return out

    # 4. Direct URL list fields on a single record (prefer cited_urls over third_party_cited_urls subset)
    has_full_cited = isinstance(source.get("cited_urls"), (list, tuple))
    url_list_keys = (
        ("cited_urls", "citations", "urls", "sources", "links")
        if has_full_cited
        else ("cited_urls", "citations", "third_party_cited_urls", "urls", "sources", "links")
    )
    for key in url_list_keys:
        val = source.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                out.extend(_collect_source_citations(item, default_engine=engine))

    # 5. Strict precedence between detailed drift/claim findings and their aggregates (no double-counting)
    has_findings_containers = any(
        isinstance(source.get(k), (list, tuple))
        for k in ("drift_findings", "wrong_claims", "correction_targets", "claim_sources")
    )
    if has_findings_containers:
        df = source.get("drift_findings")
        wc = source.get("wrong_claims")
        ct = source.get("correction_targets")
        cs = source.get("claim_sources")
        if isinstance(df, (list, tuple)) and df:
            out.extend(_collect_source_citations(df, default_engine=engine))
        elif isinstance(wc, (list, tuple)) and wc:
            out.extend(_collect_wrong_claims_citations(list(wc), default_engine=engine))
        elif isinstance(ct, (list, tuple)) and ct:
            out.extend(_collect_source_citations(ct, default_engine=engine))
        elif isinstance(cs, (list, tuple)) and cs:
            out.extend(_collect_source_citations(cs, default_engine=engine))

    for container_key in (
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

    if isinstance(source.get("url_citation"), dict):
        out.extend(_collect_source_citations(source["url_citation"], default_engine=engine))
    if isinstance(source.get("web"), dict):
        out.extend(_collect_source_citations(source["web"], default_engine=engine))

    return out


def _normalize_cited_input(
    cited_urls: Any,
    domains: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    norm_domains: list[str] = []
    if domains is not None:
        raw_domains = [domains] if isinstance(domains, str) else list(domains)
        norm_domains = sorted({_normalize_domain(d) for d in raw_domains if _normalize_domain(d)})
        _require(bool(norm_domains), "domains must contain at least one valid domain")

    counts: Counter[str] = Counter()
    engines_by_url: dict[str, set[str]] = defaultdict(set)
    raw_variants: dict[str, set[str]] = defaultdict(set)

    if isinstance(cited_urls, dict):
        _require(
            any(k in _RECOGNIZED_CITED_SOURCE_KEYS for k in cited_urls),
            "Unsupported cited_urls object format; expected a URL list, brand-audit report, or fan-out report",
        )
        collected = _collect_source_citations(cited_urls)
        for raw_url, eng, weight in collected:
            norm = _normalize_cited_url(raw_url)
            if not norm:
                continue
            if norm_domains:
                host = _safe_url_hostname(norm)
                if not _domain_matches(host, norm_domains):
                    continue
            counts[norm] += weight
            if eng:
                engines_by_url[norm].add(eng)
            raw_variants[norm].add(raw_url)
    elif isinstance(cited_urls, (list, tuple)):
        _require(len(cited_urls) <= _MAX_CITED_ENTRIES, f"cited_urls exceeds maximum of {_MAX_CITED_ENTRIES} entries")
        for idx, entry in enumerate(cited_urls):
            if isinstance(entry, str):
                raw_url = entry.strip()
                _require(bool(raw_url), f"cited_urls[{idx}] must be non-empty")
                norm = _normalize_cited_url(raw_url) or raw_url
                if norm_domains:
                    host = _safe_url_hostname(norm) if "://" in norm else ""
                    if not _domain_matches(host, norm_domains):
                        continue
                counts[norm] += 1
                raw_variants[norm].add(raw_url)
            elif isinstance(entry, dict):
                if "url" in entry and isinstance(entry.get("url"), str) and entry["url"].strip():
                    raw_url = entry["url"].strip()
                    norm = _normalize_cited_url(raw_url) or raw_url
                    if norm_domains:
                        host = _safe_url_hostname(norm) if "://" in norm else ""
                        if not _domain_matches(host, norm_domains):
                            continue
                    raw_c = entry.get("citation_count", 1)
                    _require(
                        isinstance(raw_c, int) and not isinstance(raw_c, bool) and raw_c >= 0,
                        f"cited_urls[{idx}].citation_count must be a non-negative integer",
                    )
                    counts[norm] += raw_c
                    raw_variants[norm].add(raw_url)
                    engines_raw = entry.get("engines")
                    if engines_raw is not None:
                        _require(
                            isinstance(engines_raw, (list, tuple)),
                            f"cited_urls[{idx}].engines must be a list of strings",
                        )
                        for e_idx, eng in enumerate(engines_raw):
                            _require(isinstance(eng, str), f"cited_urls[{idx}].engines[{e_idx}] must be a string")
                            if eng.strip():
                                engines_by_url[norm].add(eng.strip())
                    if entry.get("engine") is not None:
                        _require(isinstance(entry["engine"], str), f"cited_urls[{idx}].engine must be a string")
                        if entry["engine"].strip():
                            engines_by_url[norm].add(entry["engine"].strip())
                    raw_urls_val = entry.get("raw_urls")
                    if raw_urls_val is not None:
                        _require(
                            isinstance(raw_urls_val, (list, tuple)),
                            f"cited_urls[{idx}].raw_urls must be a list of strings",
                        )
                        for v_idx, variant in enumerate(raw_urls_val):
                            _require(isinstance(variant, str), f"cited_urls[{idx}].raw_urls[{v_idx}] must be a string")
                            if variant.strip():
                                raw_variants[norm].add(variant.strip())
                else:
                    for raw_url, eng, weight in _collect_source_citations(entry):
                        norm = _normalize_cited_url(raw_url)
                        if not norm:
                            continue
                        if norm_domains:
                            host = _safe_url_hostname(norm)
                            if not _domain_matches(host, norm_domains):
                                continue
                        counts[norm] += weight
                        if eng:
                            engines_by_url[norm].add(eng)
                        raw_variants[norm].add(raw_url)
            else:
                raise ValueError(f"cited_urls[{idx}] must be a URL string or dict")
    else:
        raise ValueError("cited_urls must be a list of URLs/objects or a snapshot object")

    return [
        {
            "url": url,
            "citation_count": count,
            "engines": sorted(engines_by_url[url]),
            "raw_urls": sorted(raw_variants[url]),
        }
        for url, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def _parse_crawl_status_code(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Invalid HTTP status_code: {raw!r}")
    if isinstance(raw, int):
        if raw == 0 or 100 <= raw <= 599:
            return raw
        raise ValueError(f"Invalid HTTP status_code: {raw!r}")
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s == "0":
            return 0
        if re.fullmatch(r"\d{3}", s):
            code = int(s)
            if 100 <= code <= 599:
                return code
        raise ValueError(f"Invalid HTTP status_code: {raw!r}")
    raise ValueError(f"Invalid HTTP status_code: {raw!r}")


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
        hops = 0
        for item in chain:
            raw_st = item.get("status", item.get("status_code"))
            if raw_st is None:
                continue
            try:
                st = _parse_crawl_status_code(raw_st)
            except ValueError:
                st = None
            if st is not None and 300 <= st < 400:
                hops += 1
        return hops
    if all(isinstance(item, str) for item in chain):
        if _cited_lookup_key(chain[0]) == _cited_lookup_key(original_url):
            return max(0, len(chain) - 1)
        return len(chain)
    return 0


def _exact_crawl_key(raw_url: str) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return text
    if not parsed.scheme or not parsed.hostname:
        return text
    scheme = parsed.scheme.lower()
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        return text
    netloc = f"{host}:{port}" if (port is not None and port != (443 if scheme == "https" else 80)) else host
    return urlunsplit((scheme, netloc, parsed.path, parsed.query, ""))


def _index_crawl_pages(crawl_pages: Any) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    exact_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    norm_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if isinstance(crawl_pages, dict):
        if isinstance(crawl_pages.get("pages"), (list, dict)):
            if len(crawl_pages) == 1 or not any("://" in str(k) for k in crawl_pages):
                return _index_crawl_pages(crawl_pages["pages"])
        _require(len(crawl_pages) <= _MAX_CRAWL_PAGES, f"crawl_pages exceeds maximum of {_MAX_CRAWL_PAGES} entries")
        for raw_url, rec in crawl_pages.items():
            _require(isinstance(rec, dict), f"crawl_pages[{raw_url!r}] must be an object")
            if isinstance(rec.get("html"), str):
                _require(
                    len(rec["html"]) <= _MAX_CRAWL_HTML_CHARS,
                    f"crawl_pages[{raw_url!r}].html exceeds maximum of {_MAX_CRAWL_HTML_CHARS} characters",
                )
            item = dict(rec)
            item.setdefault("url", str(raw_url))
            item_url = str(item["url"])
            exact_index[_exact_crawl_key(item_url)].append(item)
            norm_index[_cited_lookup_key(item_url)].append(item)
        return exact_index, norm_index
    _require(isinstance(crawl_pages, (list, tuple)), "crawl_pages must be a list or dict")
    _require(len(crawl_pages) <= _MAX_CRAWL_PAGES, f"crawl_pages exceeds maximum of {_MAX_CRAWL_PAGES} entries")
    for idx, rec in enumerate(crawl_pages):
        _require(isinstance(rec, dict), f"crawl_pages[{idx}] must be an object")
        if isinstance(rec.get("html"), str):
            _require(
                len(rec["html"]) <= _MAX_CRAWL_HTML_CHARS,
                f"crawl_pages[{idx}].html exceeds maximum of {_MAX_CRAWL_HTML_CHARS} characters",
            )
        raw_url = str(rec.get("url") or "").strip()
        _require(bool(raw_url), f"crawl_pages[{idx}].url must be non-empty")
        item = dict(rec)
        exact_index[_exact_crawl_key(raw_url)].append(item)
        norm_index[_cited_lookup_key(raw_url)].append(item)
    return exact_index, norm_index
_HEALTH_PRIORITY = {"dead": 0, "blocked": 1, "issues": 2, "healthy": 3, "unchecked": 4}


def _evaluate_crawl_record(
    url: str,
    entry: dict[str, Any],
    page_rec: dict[str, Any],
) -> tuple[dict[str, Any], bool, bool]:
    robots_meta = page_rec.get("robots_meta")
    x_robots_tag = page_rec.get("x_robots_tag")
    canonical_url = page_rec.get("canonical_url", page_rec.get("canonical"))
    final_url = str(page_rec.get("final_url") or url).strip() or url
    if isinstance(page_rec.get("html"), str) and page_rec["html"].strip():
        parsed_html = _extract_head_signals(page_rec["html"], final_url)
        if not robots_meta:
            robots_meta = parsed_html["robots_meta"]
        if not canonical_url:
            canonical_url = parsed_html["canonical_url"]

    status_raw = page_rec.get("status_code", page_rec.get("status"))
    status_code = _parse_crawl_status_code(status_raw)

    error_msg = str(page_rec.get("error") or "").strip() or None
    robots_allowed = page_rec.get("robots_allowed")
    redirect_hops = _count_redirect_hops(page_rec, url)

    url_findings: list[dict[str, Any]] = []

    def _add_finding(code: str, severity: str, message: str, fix: str) -> None:
        url_findings.append(
            {
                "code": code,
                "severity": severity,
                "url": url,
                "citation_count": entry["citation_count"],
                "engines": entry["engines"],
                "message": message,
                "fix": fix,
            }
        )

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
    elif status_code in _BLOCKED_STATUSES:
        is_blocked = True
        _add_finding(
            "cited_url_blocked_or_auth",
            "high",
            f"Cited URL {url} returned HTTP {status_code} (blocked/auth/rate-limited).",
            "Allow public AI crawlers and retrieval bots to fetch this cited page without 401/403/429/451 blocks.",
        )
    elif status_code in _DEAD_STATUSES or (status_code is not None and 400 <= status_code < 600):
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
        canon_norm = _cited_lookup_key(resolved_canon)
        expected_norm = _cited_lookup_key(final_url)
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

    if url_findings:
        health = "dead" if is_dead else ("blocked" if is_blocked else "issues")
        checked_via = "crawl_pages"
    elif status_code is None:
        health = "unchecked"
        checked_via = "unchecked"
    else:
        health = "healthy"
        checked_via = "crawl_pages"

    record_out = {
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
    return record_out, is_dead, is_blocked


def audit_dead_cited_urls_mcp(
    cited_urls: list[Any] | dict[str, Any],
    crawl_pages: list[dict[str, Any]] | dict[str, Any],
    domains: list[str] | None = None,
) -> dict[str, Any]:
    """Audit AI-cited URLs offline against crawl_pages for dead, blocked, noindex, robots, canonical, and redirect issues."""
    entries = _normalize_cited_input(cited_urls, domains=domains)
    exact_index, norm_index = _index_crawl_pages(crawl_pages)

    results: list[dict[str, Any]] = []
    flat_findings: list[dict[str, Any]] = []
    finding_counts: Counter[str] = Counter()

    healthy_count = 0
    dead_count = 0
    blocked_count = 0
    issue_count = 0
    unchecked_count = 0

    for entry in entries:
        url = entry["url"]
        key = _cited_lookup_key(url)

        exact_candidates: list[dict[str, Any]] = []
        raw_urls = entry.get("raw_urls") or [url]
        all_raw_exact = bool(raw_urls)
        for raw_u in raw_urls:
            ek = _exact_crawl_key(raw_u)
            if ek in exact_index:
                exact_candidates.extend(exact_index[ek])
            else:
                all_raw_exact = False

        if all_raw_exact and exact_candidates:
            candidates = exact_candidates
        elif exact_candidates:
            candidates = exact_candidates
        else:
            candidates = norm_index.get(key, [])

        if not candidates:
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

        evaluated = [_evaluate_crawl_record(url, entry, rec) for rec in candidates]
        evaluated.sort(
            key=lambda item: (
                _HEALTH_PRIORITY.get(item[0]["health"], 9),
                -len(item[0]["findings"]),
                item[0]["status_code"] if item[0]["status_code"] is not None else 999,
                item[0]["final_url"],
            )
        )
        chosen, is_dead, is_blocked = evaluated[0]

        for finding in chosen["findings"]:
            flat_findings.append(finding)
            finding_counts[finding["code"]] += 1

        if is_dead:
            dead_count += 1
        if is_blocked:
            blocked_count += 1
        if chosen["findings"]:
            issue_count += 1
        elif chosen["health"] == "unchecked":
            unchecked_count += 1
        else:
            healthy_count += 1

        results.append(chosen)

    flat_findings.sort(
        key=lambda f: (
            -f["citation_count"],
            _SEVERITY_RANK.get(f["severity"], 9),
            f["url"],
            f["code"],
        )
    )

    ok = issue_count == 0
    total_cited = len(results)
    return {
        "ok": ok,
        "mode": "offline",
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
