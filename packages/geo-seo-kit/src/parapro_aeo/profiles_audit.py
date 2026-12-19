"""Cross-directory entity and profile consistency audit (offline-first with optional SSRF-safe live fetch)."""

from __future__ import annotations

import math
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import network
from .claim_trace import _is_negated_context
from .common import emit, md, read_json, report_options, require

Report = dict[str, Any]

MAX_IDENTIFIERS = 64

STATUS_ORDER = {
    "UNREACHABLE": 0,
    "CONFUSED": 1,
    "DRIFT": 2,
    "CONSISTENT": 3,
}

_WORD_RE = re.compile(r"[a-z0-9]+")
_SKIP_TAGS = frozenset({"head", "script", "style", "template", "noscript", "svg", "canvas", "iframe"})
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "with",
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


def _normalize_ws(text: str) -> str:
    return " ".join(str(text or "").split())


def _term_pattern(term: str) -> re.Pattern[str]:
    """Build a whitespace-flexible, boundary-aware case-insensitive regex for a term."""
    clean = _normalize_ws(term)
    parts = [re.escape(p) for p in clean.split(" ")]
    body = r"\s+".join(parts)
    prefix = r"(?<!\w)" if clean and clean[0].isalnum() else ""
    suffix = r"(?!\w)" if clean and clean[-1].isalnum() else ""
    return re.compile(prefix + body + suffix, re.I)


def _find_term_spans(text: str, terms: list[str]) -> dict[str, list[tuple[int, int]]]:
    spans: dict[str, list[tuple[int, int]]] = {}
    for term in terms:
        pat = _term_pattern(term)
        matches = [(m.start(), m.end()) for m in pat.finditer(text)]
        if matches:
            spans[term] = matches
    return spans


def _span_covered(span: tuple[int, int], covering_spans: list[tuple[int, int]]) -> bool:
    s0, s1 = span
    for c0, c1 in covering_spans:
        if c0 <= s0 and s1 <= c1:
            return True
    return False


def _content_tokens(text: str) -> list[str]:
    tokens = _WORD_RE.findall(str(text or "").casefold())
    filtered = [t for t in tokens if t not in _STOPWORDS]
    return filtered or tokens


def _cosine_similarity(tokens_a: list[str], tokens_b: list[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    ca = Counter(tokens_a)
    cb = Counter(tokens_b)
    dot = sum(ca[k] * cb[k] for k in ca.keys() & cb.keys())
    if dot == 0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in ca.values()))
    norm_b = math.sqrt(sum(v * v for v in cb.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return min(1.0, dot / (norm_a * norm_b))


def _token_similarity_pct(canonical_description: str, description: str, combined_text: str) -> float:
    canon_norm = _normalize_ws(canonical_description)
    if not canon_norm:
        return 0.0
    comb_norm = _normalize_ws(combined_text)
    if not comb_norm:
        return 0.0
    if canon_norm.casefold() in comb_norm.casefold():
        return 100.0
    canon_tokens = _content_tokens(canon_norm)
    scores = [_cosine_similarity(canon_tokens, _content_tokens(comb_norm))]
    desc_norm = _normalize_ws(description)
    if desc_norm:
        scores.append(_cosine_similarity(canon_tokens, _content_tokens(desc_norm)))
    return round(100.0 * max(scores), 1)


class _ProfileHtmlParser(HTMLParser):
    """Extract <title>, <meta name='description'>, visible body text, and <a href> links."""

    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self._skip_depth = 0
        self._title_parts: list[str] = []
        self._text_parts: list[str] = []
        self.meta_description = ""
        self.og_description = ""
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}
        if tag_l == "title":
            self._in_title = True
        elif tag_l == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "")
            if name == "description" and content and not self.meta_description:
                self.meta_description = content
            elif prop == "og:description" and content and not self.og_description:
                self.og_description = content
        elif tag_l == "a":
            href = attr_map.get("href", "")
            if href:
                self.links.append(href)
        if tag_l in _SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "title":
            self._in_title = False
        if tag_l in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        elif self._skip_depth == 0:
            self._text_parts.append(data)

    @property
    def title(self) -> str:
        return _normalize_ws("".join(self._title_parts))

    @property
    def description(self) -> str:
        return _normalize_ws(self.meta_description or self.og_description)

    @property
    def visible_text(self) -> str:
        return _normalize_ws(" ".join(self._text_parts))


def _extract_profile_html(html: str) -> dict[str, Any]:
    parser = _ProfileHtmlParser()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, RecursionError, ValueError) as exc:
        raise ValueError("Malformed or excessively nested markup") from exc
    return {
        "title": parser.title,
        "description": parser.description,
        "text": parser.visible_text,
        "links": parser.links,
    }


def _check_domain_linked(
    canonical_domain: str,
    *,
    profile_url: str,
    combined_text: str,
    links: list[str],
    website: str,
) -> bool:
    if not canonical_domain:
        return False
    # Check explicit URLs/links first
    for candidate in (profile_url, website, *links):
        if not candidate:
            continue
        host = _normalize_domain(candidate)
        if host == canonical_domain or host.endswith(f".{canonical_domain}"):
            return True
    # Check visible/profile text for domain mention
    dom_re = re.compile(
        r"(?<![a-z0-9.-])(?:www\.)?" + re.escape(canonical_domain) + r"(?![a-z0-9-])",
        re.I,
    )
    return bool(dom_re.search(combined_text))


def _normalize_string_list(raw: Any, label: str) -> list[str]:
    if raw is None:
        return []
    require(isinstance(raw, (list, tuple)), f"{label} must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        require(isinstance(item, str) and item.strip(), f"{label}[{idx}] must be a nonempty string")
        clean = _normalize_ws(item)
        key = clean.casefold()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _normalize_identifiers(raw: Any, *, max_identifiers: int | None = None) -> tuple[dict[str, str], list[str]]:
    if raw is None:
        return {}, []
    if isinstance(raw, dict):
        if max_identifiers is not None:
            require(len(raw) <= max_identifiers, f"canonical_entity.identifiers exceeds maximum of {max_identifiers} entries")
        id_map: dict[str, str] = {}
        values: list[str] = []
        seen: set[str] = set()
        for k, v in raw.items():
            key = str(k).strip()
            val = _normalize_ws(str(v or ""))
            if key and val:
                id_map[key] = val
                cf = val.casefold()
                if cf not in seen:
                    seen.add(cf)
                    values.append(val)
        return id_map, values
    if isinstance(raw, (list, tuple)):
        vals = _normalize_string_list(raw, "canonical_entity.identifiers")
        return {f"id_{i + 1}": v for i, v in enumerate(vals)}, vals
    raise ValueError("canonical_entity.identifiers must be a dict or list of strings")


def _build_recommended_copy(
    *,
    brand: str,
    domain: str,
    canonical_description: str,
    required_terms: list[str],
    identifiers_map: dict[str, str],
) -> Report:
    base_copy = _normalize_ws(canonical_description)
    if not base_copy:
        base_copy = f"{brand} ({domain})" if domain else brand

    additions: list[str] = []
    for term in required_terms:
        if not _term_pattern(term).search(base_copy):
            additions.append(term)
    for label, val in identifiers_map.items():
        if not _term_pattern(val).search(base_copy):
            additions.append(f"{label}: {val}")
    if domain and not re.search(re.escape(domain), base_copy, re.I):
        additions.append(f"Official website: https://{domain}")

    paste_ready = base_copy
    if additions:
        sep = " " if paste_ready.endswith((".", "!", "?")) else ". "
        paste_ready = paste_ready + sep + " | ".join(additions) + "."

    return {
        "brand": brand,
        "domain": domain or None,
        "canonical_description": base_copy,
        "required_terms": required_terms,
        "identifiers": identifiers_map,
        "paste_ready_paragraph": paste_ready,
    }


def audit_entity_profiles(
    canonical_entity: dict[str, Any],
    profiles: list[dict[str, Any]],
    *,
    max_identifiers: int | None = None,
    fetch_live: bool = False,
    allow_private: bool = False,
    timeout_s: float = 15.0,
) -> Report:
    """Audit external directory/social profiles against a canonical entity specification."""
    require(isinstance(canonical_entity, dict), "canonical_entity must be an object")
    require(isinstance(profiles, (list, tuple)), "profiles must be a list of profile objects")
    require(
        isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool) and timeout_s > 0,
        "timeout_s must be a positive number",
    )
    if fetch_live:
        require(
            not allow_private,
            "allow_private=True is disabled by parapro_aeo.network SSRF policy; use offline profile fixtures for private targets.",
        )

    brand = _normalize_ws(str(canonical_entity.get("brand") or ""))
    require(bool(brand), "canonical_entity.brand must be non-empty")
    domain = _normalize_domain(str(canonical_entity.get("domain") or ""))
    canonical_description = _normalize_ws(str(canonical_entity.get("canonical_description") or ""))
    required_terms = _normalize_string_list(canonical_entity.get("required_terms"), "canonical_entity.required_terms")
    forbidden_terms = _normalize_string_list(canonical_entity.get("forbidden_terms"), "canonical_entity.forbidden_terms")
    namesake_terms = _normalize_string_list(
        canonical_entity.get("namesake_confusion_terms"),
        "canonical_entity.namesake_confusion_terms",
    )
    identifiers_map, identifier_values = _normalize_identifiers(canonical_entity.get("identifiers"), max_identifiers=max_identifiers)

    brand_pattern = _term_pattern(brand)

    audited_profiles: list[Report] = []
    for idx, prof in enumerate(profiles):
        require(isinstance(prof, dict), f"profiles[{idx}] must be an object")
        platform = _normalize_ws(str(prof.get("platform") or f"profile_{idx + 1}"))
        url = str(prof.get("url") or "").strip()
        title = _normalize_ws(str(prof.get("title") or ""))
        description = _normalize_ws(str(prof.get("description") or ""))
        text = _normalize_ws(str(prof.get("text") or ""))
        website = str(prof.get("website") or "").strip()
        links = [str(lnk).strip() for lnk in (prof.get("links") or ()) if str(lnk).strip()]
        status_raw = prof.get("status_code")
        status_code = status_raw if (isinstance(status_raw, int) and not isinstance(status_raw, bool)) else None
        fetch_error = str(prof.get("error") or "").strip() or None
        reachable = prof.get("reachable")
        fetched_live = False

        # Offline inline HTML support
        if isinstance(prof.get("html"), str) and prof["html"].strip():
            parsed = _extract_profile_html(prof["html"])
            if not title:
                title = parsed["title"]
            if not description:
                description = parsed["description"]
            if not text:
                text = parsed["text"]
            links.extend(parsed["links"])

        # Optional live fetch via SSRF-safe parapro_aeo.network when text & description are missing
        if fetch_live and not description and not text and url and reachable is not False and not fetch_error:
            fetched_live = True
            resp = network.fetch(url, timeout=float(timeout_s))
            status_code = resp.status
            if resp.error:
                fetch_error = resp.error
            elif resp.status is None or resp.status >= 400:
                fetch_error = f"HTTP {resp.status}"
            else:
                parsed = _extract_profile_html(resp.body)
                if not title:
                    title = parsed["title"]
                description = parsed["description"]
                text = parsed["text"]
                links.extend(parsed["links"])

        combined_text = _normalize_ws(" ".join(p for p in (title, description, text) if p))
        is_unreachable = (
            reachable is False
            or fetch_error is not None
            or (status_code is not None and status_code >= 400)
            or not combined_text
        )

        if is_unreachable:
            audited_profiles.append(
                {
                    "platform": platform,
                    "url": url,
                    "status": "UNREACHABLE",
                    "consistency_score": 0.0,
                    "brand_mentioned": False,
                    "domain_linked": False,
                    "token_similarity_pct": 0.0,
                    "missing_required_terms": list(required_terms),
                    "forbidden_terms_found": [],
                    "namesake_confusion_hits": [],
                    "identifiers_found": [],
                    "missing_identifiers": list(identifier_values),
                    "fetched_live": fetched_live,
                    "status_code": status_code,
                    "error": fetch_error or ("Empty profile content" if not combined_text else None),
                }
            )
            continue

        brand_mentioned = bool(brand_pattern.search(combined_text))
        domain_linked = _check_domain_linked(
            domain,
            profile_url=url,
            combined_text=combined_text,
            links=links,
            website=website,
        )
        similarity_pct = _token_similarity_pct(canonical_description, description, combined_text)

        req_spans_by_term = _find_term_spans(combined_text, required_terms)
        all_req_spans = [sp for spans in req_spans_by_term.values() for sp in spans]
        missing_required = [t for t in required_terms if t not in req_spans_by_term]

        # Exclude forbidden-term occurrences fully contained inside a matched required term
        # (e.g. required "not a law firm" protects against false-positive forbidden "law firm").
        forb_spans_by_term = _find_term_spans(combined_text, forbidden_terms)
        forbidden_found: list[str] = []
        for term in forbidden_terms:
            spans = forb_spans_by_term.get(term, [])
            if any(not _span_covered(sp, all_req_spans) for sp in spans):
                forbidden_found.append(term)

        namesake_spans = _find_term_spans(combined_text, namesake_terms)
        namesake_hits: list[str] = []
        for term in namesake_terms:
            spans = namesake_spans.get(term, [])
            if any(
                not _span_covered(sp, all_req_spans)
                and not _is_negated_context(combined_text, sp[0], sp[1])
                for sp in spans
            ):
                namesake_hits.append(term)

        id_spans = _find_term_spans(combined_text, identifier_values)
        identifiers_found = [v for v in identifier_values if v in id_spans]
        missing_identifiers = [v for v in identifier_values if v not in id_spans]

        # Deterministic 0-100 scoring across configured positive signals + critical penalties
        total_weight = 0.0
        earned = 0.0
        if required_terms:
            total_weight += 35.0
            earned += 35.0 * (len(required_terms) - len(missing_required)) / len(required_terms)
        if canonical_description:
            total_weight += 30.0
            earned += 30.0 * (similarity_pct / 100.0)
        if domain:
            total_weight += 15.0
            earned += 15.0 if domain_linked else 0.0
        if brand:
            total_weight += 10.0
            earned += 10.0 if brand_mentioned else 0.0
        if identifier_values:
            total_weight += 10.0
            earned += 10.0 * len(identifiers_found) / len(identifier_values)

        base_score = (100.0 * earned / total_weight) if total_weight > 0 else 100.0
        penalty = 25.0 * len(forbidden_found) + 35.0 * len(namesake_hits)
        score = round(max(0.0, min(100.0, base_score - penalty)), 1)

        if namesake_hits:
            status = "CONFUSED"
        elif score >= 80.0 and not forbidden_found and not namesake_hits:
            status = "CONSISTENT"
        else:
            status = "DRIFT"

        audited_profiles.append(
            {
                "platform": platform,
                "url": url,
                "status": status,
                "consistency_score": score,
                "brand_mentioned": brand_mentioned,
                "domain_linked": domain_linked,
                "token_similarity_pct": similarity_pct,
                "missing_required_terms": missing_required,
                "forbidden_terms_found": forbidden_found,
                "namesake_confusion_hits": namesake_hits,
                "identifiers_found": identifiers_found,
                "missing_identifiers": missing_identifiers,
                "fetched_live": fetched_live,
                "status_code": status_code,
                "error": None,
            }
        )

    # Sort worst-first: lowest consistency_score first, then worst status severity, then platform/url
    audited_profiles.sort(
        key=lambda p: (
            p["consistency_score"],
            STATUS_ORDER.get(p["status"], 9),
            p["platform"].casefold(),
            p["url"],
        )
    )

    total = len(audited_profiles)
    mean_score = (
        round(sum(p["consistency_score"] for p in audited_profiles) / total, 1)
        if total
        else 0.0
    )
    consistent_count = sum(1 for p in audited_profiles if p["status"] == "CONSISTENT")
    drift_count = sum(1 for p in audited_profiles if p["status"] == "DRIFT")
    confused_count = sum(1 for p in audited_profiles if p["status"] == "CONFUSED")
    unreachable_count = sum(1 for p in audited_profiles if p["status"] == "UNREACHABLE")
    domain_linked_count = sum(1 for p in audited_profiles if p["domain_linked"])
    with_forbidden = sum(1 for p in audited_profiles if p["forbidden_terms_found"])
    with_namesake = sum(1 for p in audited_profiles if p["namesake_confusion_hits"])
    ok = drift_count == 0 and confused_count == 0 and unreachable_count == 0

    recommended_copy = _build_recommended_copy(
        brand=brand,
        domain=domain,
        canonical_description=canonical_description,
        required_terms=required_terms,
        identifiers_map=identifiers_map,
    )

    return {
        "ok": ok,
        "mode": "live" if fetch_live else "offline",
        "brand": brand,
        "domain": domain or None,
        "mean_consistency_score": mean_score,
        "summary": {
            "total_profiles": total,
            "consistent_count": consistent_count,
            "drift_count": drift_count,
            "confused_count": confused_count,
            "unreachable_count": unreachable_count,
            "domain_linked_count": domain_linked_count,
            "profiles_with_forbidden_terms": with_forbidden,
            "profiles_with_namesake_confusion": with_namesake,
            "mean_consistency_score": mean_score,
            "ok": ok,
        },
        "profiles": audited_profiles,
        "recommended_canonical_copy": recommended_copy,
    }


def render_profiles_audit_markdown(report: Report) -> str:
    s = report["summary"]
    lines = [
        f"# Cross-Directory Entity Profile Consistency Audit: {md(report['brand'])}",
        "",
        f"- Mode: `{report.get('mode', 'offline')}`",
        f"- Canonical domain: {md(report.get('domain') or '-')}",
        f"- Mean consistency score: **{report['mean_consistency_score']} / 100**",
        (
            f"- Profiles: {s['total_profiles']} total — "
            f"**{s['consistent_count']}** CONSISTENT, **{s['drift_count']}** DRIFT, "
            f"**{s['confused_count']}** CONFUSED, **{s['unreachable_count']}** UNREACHABLE"
        ),
        "",
        "| Platform | Status | Score | Similarity | Domain Linked | Missing Required | Forbidden Found | Namesake Hits |",
        "| --- | --- | ---: | ---: | --- | --- | --- | --- |",
    ]
    for p in report["profiles"]:
        missing_req = ", ".join(p["missing_required_terms"]) or "-"
        forb = ", ".join(p["forbidden_terms_found"]) or "-"
        namesake = ", ".join(p["namesake_confusion_hits"]) or "-"
        lines.append(
            f"| {md(p['platform'])} | **{md(p['status'])}** | {p['consistency_score']} | "
            f"{p['token_similarity_pct']}% | {'yes' if p['domain_linked'] else 'no'} | "
            f"{md(missing_req)} | {md(forb)} | {md(namesake)} |"
        )
    rec = report.get("recommended_canonical_copy") or {}
    if rec.get("paste_ready_paragraph"):
        lines.extend(
            [
                "",
                "## Recommended Canonical Copy",
                "",
                f"> {md(rec['paste_ready_paragraph'])}",
            ]
        )
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "--entity",
        type=Path,
        required=True,
        help="JSON file defining canonical_entity {brand, domain, canonical_description, required_terms, forbidden_terms, namesake_confusion_terms, identifiers}",
    )
    parser.add_argument(
        "--profiles",
        type=Path,
        required=True,
        help="JSON file containing list of profiles [{platform, url, title, description, text}]",
    )
    parser.add_argument(
        "--fetch-live",
        action="store_true",
        help="Fetch profiles missing text/description via SSRF-safe parapro_aeo.network",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-profile live HTTP timeout in seconds (default: 15.0)",
    )
    parser.add_argument(
        "--fail-on-drift",
        action="store_true",
        help="Exit 1 if any profile is DRIFT, CONFUSED, or UNREACHABLE",
    )
    report_options(parser)


def run(args) -> int:
    entity_payload = read_json(args.entity)
    canonical_entity = (
        entity_payload.get("canonical_entity", entity_payload)
        if isinstance(entity_payload, dict) and "canonical_entity" in entity_payload
        else entity_payload
    )
    profiles_payload = read_json(args.profiles)
    profiles = (
        profiles_payload.get("profiles", profiles_payload)
        if isinstance(profiles_payload, dict) and "profiles" in profiles_payload
        else profiles_payload
    )
    report = audit_entity_profiles(
        canonical_entity,
        profiles,
        fetch_live=bool(args.fetch_live),
        timeout_s=float(args.timeout),
    )
    emit(args, report, render_profiles_audit_markdown(report), inputs=(args.entity, args.profiles))
    if args.fail_on_drift and not report["ok"]:
        return 1
    return 0
