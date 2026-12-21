"""Audit HTML <-> Markdown mirror parity, content negotiation, RFC 8288 Link, tokens, signals, and cookie bypass."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from .common import emit, md, read_json, read_text, report_options, require
from .lint import Document, clean, extract, has_noindex, words
from .network import DEFAULT_TIMEOUT, Response, fetch, normalized, resolve

Report = dict[str, Any]

_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?^(?:---|\.\.\.)(?:\r?\n|\Z)", re.S | re.M)
_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_SETEXT_H1_RE = re.compile(r"^\s{0,3}=+\s*$")
_SETEXT_H2_RE = re.compile(r"^\s{0,3}-+\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_LINK_ENTRY_RE = re.compile(r'<([^>]+)>((?:[^,"]|"(?:\\.|[^"\\])*")*)')
_LINK_PARAM_RE = re.compile(r';\s*([a-zA-Z0-9_-]+)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^;\s,]+))')


def _norm_heading(text: str) -> str:
    cleaned = _strip_md_inline(text).casefold()
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return " ".join(cleaned.split())


def _strip_md_inline(text: str) -> str:
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", s)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"(\*\*|__|~~|\*|_)", "", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return clean(s)


def extract_html_structure(html: str, base_url: str = "") -> dict[str, Any]:
    """Extract main-content headings, word count, and HTML <link> tags."""
    doc = Document(html)
    blocks, _ = extract(doc.root, main_only=True)
    headings = [
        {"level": int(tag[1]), "text": text, "norm": _norm_heading(text)}
        for tag, text in blocks
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and text.strip()
    ]
    if not headings:
        full_blocks, _ = extract(doc.root, main_only=False)
        headings = [
            {"level": int(tag[1]), "text": text, "norm": _norm_heading(text)}
            for tag, text in full_blocks
            if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and text.strip()
        ]
    visible_text = " ".join(text for _, text in blocks if text)
    word_count = words(visible_text)

    effective_base = resolve(base_url, doc.first("base", "href")) or base_url
    html_alt_md_links: list[str] = []
    html_alt_md_raw_hrefs: list[str] = []
    html_canonicals: list[str] = []
    for node in doc.tags["link"]:
        rels = set(node.attrs.get("rel", "").lower().split())
        href = node.attrs.get("href", "").strip()
        if not href:
            continue
        target = resolve(effective_base, href) if effective_base else href
        if not target:
            target = href
        if "canonical" in rels:
            html_canonicals.append(target)
        link_type = node.attrs.get("type", "").split(";", 1)[0].strip().lower()
        if "alternate" in rels and link_type == "text/markdown":
            html_alt_md_links.append(target)
            html_alt_md_raw_hrefs.append(href)

    return {
        "headings": headings,
        "words": word_count,
        "html_alt_md_links": html_alt_md_links,
        "html_alt_md_raw_hrefs": html_alt_md_raw_hrefs,
        "html_canonicals": html_canonicals,
    }


def extract_markdown_structure(markdown: str) -> dict[str, Any]:
    """Extract headings, word count, and token estimate from Markdown text."""
    body = _FRONTMATTER_RE.sub("", markdown, count=1)
    headings: list[dict[str, Any]] = []
    plain_lines: list[str] = []
    lines = body.splitlines()
    in_fence = False
    fence_char = ""
    fence_len = 0

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            trailing = line[fence_match.end() :].strip()
            if not in_fence:
                if marker[0] != "`" or "`" not in trailing:
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    idx += 1
                    continue
            elif marker[0] == fence_char and len(marker) >= fence_len and not trailing:
                in_fence = False
                idx += 1
                continue

        if in_fence:
            plain_lines.append(line)
            idx += 1
            continue

        atx = _ATX_HEADING_RE.match(line)
        if atx:
            level = len(atx.group(1))
            text = _strip_md_inline(atx.group(2))
            if text:
                headings.append({"level": level, "text": text, "norm": _norm_heading(text)})
                plain_lines.append(text)
            idx += 1
            continue

        # Setext heading check (non-empty text line followed by === or ---)
        if (
            line.strip()
            and not re.match(r"^\s*[-*+>]|\s*\d+\.\s|\s*\|", line)
            and idx + 1 < len(lines)
        ):
            nxt = lines[idx + 1]
            if _SETEXT_H1_RE.match(nxt) or _SETEXT_H2_RE.match(nxt):
                level = 1 if _SETEXT_H1_RE.match(nxt) else 2
                text = _strip_md_inline(line)
                if text:
                    headings.append({"level": level, "text": text, "norm": _norm_heading(text)})
                    plain_lines.append(text)
                idx += 2
                continue

        # Reference link definitions: [label]: https://...
        if re.match(r"^\s{0,3}\[[^\]]+\]:\s+\S+", line):
            idx += 1
            continue

        # Table separator row: | --- | :---: |
        if re.match(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$", line):
            idx += 1
            continue

        cleaned = re.sub(r"^\s{0,3}(?:>\s*)+", "", line)
        cleaned = re.sub(r"^\s{0,3}(?:[-*+]|\d+\.)\s+", "", cleaned)
        cleaned = cleaned.replace("|", " ")
        cleaned = _strip_md_inline(cleaned)
        if cleaned:
            plain_lines.append(cleaned)
        idx += 1

    word_count = words(" ".join(plain_lines))
    estimated_tokens = max(1, round(len(markdown) / 4)) if markdown.strip() else 0
    return {
        "headings": headings,
        "words": word_count,
        "chars": len(markdown),
        "estimated_tokens": estimated_tokens,
    }


def _normalize_headers(raw: dict[str, Any] | None) -> dict[str, list[str]]:
    """Normalize HTTP headers from JSON dict or network.Response hop dict."""
    if raw is None:
        return {}
    require(isinstance(raw, dict), "Expected a JSON object for HTTP headers")
    out: dict[str, list[str]] = {}
    alias = {
        "content_type": "content-type",
        "x_robots_tag": "x-robots-tag",
        "x_markdown_tokens": "x-markdown-tokens",
        "content_signal": "content-signal",
        "content_usage": "content-usage",
        "cache_control": "cache-control",
    }
    for key, value in raw.items():
        if value is None:
            continue
        k = alias.get(str(key).strip().lower(), str(key).strip().lower())
        if isinstance(value, list):
            vals = [str(v).strip() for v in value if v is not None and str(v).strip()]
        else:
            s = str(value).strip()
            vals = [s] if s else []
        if vals:
            out.setdefault(k, []).extend(vals)
    return out


def _first_header(headers: dict[str, list[str]], name: str) -> str:
    vals = headers.get(name.lower()) or []
    return vals[0] if vals else ""


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower() if content_type else ""


def _parse_rfc8288_links(link_values: list[str], base_url: str = "") -> list[dict[str, str]]:
    parsed: list[dict[str, str]] = []
    for raw in link_values:
        for match in _LINK_ENTRY_RE.finditer(raw):
            href = match.group(1).strip()
            params_raw = match.group(2) or ""
            params: dict[str, str] = {}
            for pm in _LINK_PARAM_RE.finditer(params_raw):
                pname = pm.group(1).strip().lower()
                raw_val = re.sub(r"\\(.)", r"\1", pm.group(2)) if pm.group(2) is not None else (pm.group(3) or "")
                params[pname] = raw_val.strip()
            try:
                resolved = urljoin(base_url, href) if base_url else href
            except ValueError:
                resolved = href
            try:
                if resolved.startswith(("http://", "https://")):
                    resolved = normalized(resolved)
            except ValueError:
                pass
            parsed.append(
                {
                    "href": resolved,
                    "raw_href": href,
                    "rel": params.get("rel", "").lower(),
                    "type": params.get("type", "").split(";", 1)[0].strip().lower(),
                }
            )
    return parsed


def _parse_policy_kv(value: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in value.split(","):
        item = part.strip()
        if not item or "=" not in item:
            continue
        k, v = item.split("=", 1)
        k_clean = k.strip().lower()
        v_clean = v.strip().lower().strip('"')
        if k_clean:
            out[k_clean] = v_clean
    return out


def _has_vary_accept(headers: dict[str, list[str]]) -> bool:
    for val in headers.get("vary", []):
        tokens = [t.strip().lower() for t in val.split(",") if t.strip()]
        if "accept" in tokens or "*" in tokens:
            return True
    return False


def _has_x_robots_noindex(headers: dict[str, list[str]]) -> bool:
    return any(has_noindex(val) for val in headers.get("x-robots-tag", []))


def _format_host_port(sp) -> str:
    host = (sp.hostname or "").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = sp.port
    except ValueError:
        port = None
    scheme = sp.scheme.lower()
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        return f"{host}:{port}"
    return host


def _validate_raw_http_ref(raw: str):
    raw_sp = urlsplit(raw)
    scheme = raw_sp.scheme.lower()
    if scheme in ("http", "https"):
        if not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc):
            raise ValueError("Invalid HTTP(S) URL")
        _ = raw_sp.port
    elif raw.startswith("//") and (not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc)):
        raise ValueError("Invalid scheme-relative URL")
    return raw_sp


def _norm_compare_url(url: str, base_url: str = "") -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    raw_sp = _validate_raw_http_ref(raw)
    if base_url and not raw_sp.scheme:
        _validate_raw_http_ref(str(base_url).strip())
        raw = urljoin(base_url, raw)
    try:
        u = normalized(raw)
    except ValueError:
        u = raw
    sp = urlsplit(u)
    scheme = sp.scheme.lower()
    if scheme in ("http", "https"):
        if not sp.hostname or any(ch.isspace() for ch in sp.netloc):
            raise ValueError("Invalid HTTP(S) URL")
        _ = sp.port
    path = sp.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{sp.query}" if sp.query else ""
    if scheme not in ("http", "https") or not sp.hostname:
        return f"{path}{query}"
    return f"{scheme}://{_format_host_port(sp)}{path}{query}"


def _try_norm_compare_url(url: str, base_url: str = "") -> str | None:
    try:
        return _norm_compare_url(url, base_url=base_url)
    except ValueError:
        return None


def _headings_match(h_norm: str, candidates: list[str]) -> bool:
    if not h_norm:
        return False
    if h_norm in candidates:
        return True
    h_tokens = set(h_norm.split())
    if not h_tokens:
        return False
    for cand in candidates:
        if h_norm in cand or cand in h_norm:
            c_tokens = set(cand.split())
            overlap = len(h_tokens & c_tokens) / max(len(h_tokens), len(c_tokens))
            if overlap >= 0.7:
                return True
        c_tokens = set(cand.split())
        if c_tokens:
            jaccard = len(h_tokens & c_tokens) / len(h_tokens | c_tokens)
            if jaccard >= 0.75:
                return True
    return False


def _check_cookie_probe(c_hdrs, cookie_probe_status, add_finding, target_url):
    cookie_probe_checked = bool(c_hdrs) or cookie_probe_status is not None
    cookie_bypass_ok: bool | None = None
    cookie_media = _media_type(_first_header(c_hdrs, "content-type"))
    cookie_cc = ", ".join(c_hdrs.get("cache-control") or [])
    cookie_cc_tokens = {
        tok.strip().lower().split("=", 1)[0]
        for tok in cookie_cc.split(",")
        if tok.strip()
    }
    if cookie_probe_checked:
        served_md_with_cookie = cookie_media == "text/markdown"
        has_private_or_no_store = bool(cookie_cc_tokens & {"private", "no-store"})
        cookie_bypass_ok = (not served_md_with_cookie) and has_private_or_no_store
        if served_md_with_cookie:
            add_finding(
                "md_cookie_bypass_failed",
                "high",
                "Cookie probe (`Cookie: session=probe` + `Accept: text/markdown`) returned `text/markdown` instead of failing closed to `text/html`.",
                "Bypass Markdown content negotiation whenever a Cookie header is present and return `text/html` with `Cache-Control: private, no-store`.",
                target_url,
            )
        if not has_private_or_no_store:
            add_finding(
                "md_cookie_bypass_cacheable",
                "medium",
                f"Cookie probe response `Cache-Control` ({cookie_cc or 'missing'}) lacks `private` or `no-store`.",
                "Emit `Cache-Control: private, no-store` when handling requests carrying a Cookie header.",
                target_url,
            )
    return cookie_bypass_ok, cookie_cc, cookie_media, cookie_probe_checked


def _check_token_header(md_struct, m_hdrs, add_finding, md_target_url, token_tolerance_pct):
    estimated_tokens = md_struct["estimated_tokens"]
    reported_tokens_raw = _first_header(m_hdrs, "x-markdown-tokens") if m_hdrs else ""
    reported_tokens: int | None = None
    tokens_within_tolerance: bool | None = None
    if m_hdrs:
        if not reported_tokens_raw:
            add_finding(
                "md_missing_tokens_header",
                "low",
                f"Markdown response is missing `x-markdown-tokens` header (estimated ~{estimated_tokens} tokens).",
                "Emit `x-markdown-tokens: <int>` approximating token budget (~len(markdown)/4) for agent context planning.",
                md_target_url,
            )
        elif not re.fullmatch(r"\d+", reported_tokens_raw.strip()):
            add_finding(
                "md_invalid_tokens_header",
                "medium",
                f"Invalid non-integer `x-markdown-tokens` header value: {reported_tokens_raw!r}.",
                "Set `x-markdown-tokens` to a positive integer token count.",
                md_target_url,
            )
        else:
            reported_tokens = int(reported_tokens_raw.strip())
            if reported_tokens <= 0 and estimated_tokens > 0:
                tokens_within_tolerance = False
                add_finding(
                    "md_tokens_header_inaccurate",
                    "medium",
                    f"`x-markdown-tokens` is {reported_tokens}, but Markdown body estimates ~{estimated_tokens} tokens.",
                    "Compute `x-markdown-tokens` dynamically from the rendered Markdown response.",
                    md_target_url,
                )
            else:
                allowed_delta = max(50.0, estimated_tokens * (token_tolerance_pct / 100.0))
                delta = abs(reported_tokens - estimated_tokens)
                tokens_within_tolerance = delta <= allowed_delta
                if not tokens_within_tolerance:
                    add_finding(
                        "md_tokens_header_inaccurate",
                        "medium",
                        f"`x-markdown-tokens` ({reported_tokens}) diverges from len(md)/4 estimate ({estimated_tokens}) by {delta} tokens (> {token_tolerance_pct:.0f}% / 50-token tolerance).",
                        "Recalculate `x-markdown-tokens` from the actual Markdown payload.",
                        md_target_url,
                    )
    return estimated_tokens, reported_tokens, reported_tokens_raw, tokens_within_tolerance


def _check_canonical_header(
    md_http_links,
    m_hdrs,
    add_finding,
    url,
    md_target_url,
    expected_norm,
    md_valid_base,
):
    md_canon_entries = [lk for lk in md_http_links if "canonical" in lk["rel"].split()]
    md_canonical_links = [lk["href"] for lk in md_canon_entries]
    has_canonical_link: bool | None = None
    canonical_matches_url: bool | None = None
    if m_hdrs:
        has_canonical_link = bool(md_canonical_links)
        if not md_canonical_links:
            add_finding(
                "md_missing_canonical_link",
                "medium",
                "Markdown response is missing RFC 8288 `Link: <canonical-url>; rel=\"canonical\"` header.",
                "Emit `Link: <https://your-site/page>; rel=\"canonical\"` on Markdown responses.",
                md_target_url,
            )
        elif expected_norm is not None:
            canonical_matches_url = any(
                (cn := _try_norm_compare_url(lk.get("raw_href", lk["href"]), base_url=md_valid_base)) is not None
                and cn == expected_norm
                for lk in md_canon_entries
            )
            if not canonical_matches_url:
                add_finding(
                    "md_canonical_link_mismatch",
                    "high",
                    f"Markdown RFC 8288 canonical Link ({md_canonical_links[0]}) does not match page URL ({url}).",
                    "Point the Markdown Link rel=\"canonical\" header to the exact canonical HTML URL.",
                    md_target_url,
                )
    return canonical_matches_url, has_canonical_link, md_canonical_links


def _check_declared_links(
    html_struct,
    valid_base,
    add_finding,
    target_url,
    html_http_links,
    md_http_links,
    md_valid_base,
    md_target_url,
):
    for raw_alt in html_struct.get("html_alt_md_raw_hrefs", []):
        if _try_norm_compare_url(raw_alt, base_url=valid_base) is None:
            add_finding(
                "md_invalid_link_url",
                "medium",
                f"Malformed Markdown alternate link `{raw_alt}`.",
                "Fix malformed href syntax on alternate link.",
                target_url,
            )
    for lk in html_http_links:
        raw_lk = lk.get("raw_href", lk["href"])
        if _try_norm_compare_url(raw_lk, base_url=valid_base) is None:
            add_finding(
                "md_invalid_link_url",
                "medium",
                f"Malformed HTTP Link header URL `{raw_lk}`.",
                "Fix malformed URL syntax in Link header.",
                target_url,
            )
    for lk in md_http_links:
        raw_lk = lk.get("raw_href", lk["href"])
        if _try_norm_compare_url(raw_lk, base_url=md_valid_base) is None:
            add_finding(
                "md_invalid_link_url",
                "medium",
                f"Malformed HTTP Link header URL `{raw_lk}`.",
                "Fix malformed URL syntax in Link header.",
                md_target_url,
            )


def audit_md_parity(
    html: str,
    markdown: str,
    *,
    url: str = "",
    md_url: str = "",
    html_headers: dict[str, Any] | None = None,
    md_headers: dict[str, Any] | None = None,
    cookie_probe_headers: dict[str, Any] | None = None,
    cookie_probe_status: int | None = None,
    negotiated_markdown: bool | None = None,
    max_word_drift_pct: float = 45.0,
    token_tolerance_pct: float = 40.0,
    mode: str = "offline",
) -> Report:
    """Audit HTML <-> Markdown content parity, negotiation headers, RFC 8288 links, tokens, signals, and cookie bypass."""
    require(isinstance(html, str), "Expected HTML string")
    require(isinstance(markdown, str), "Expected Markdown string")
    require(max_word_drift_pct > 0, "max_word_drift_pct must be positive")
    require(token_tolerance_pct > 0, "token_tolerance_pct must be positive")

    target_url = url or "offline://page"
    md_target_url = md_url or url or "offline://page.md"

    html_struct = extract_html_structure(html, base_url=url)
    md_struct = extract_markdown_structure(markdown)

    h_hdrs = _normalize_headers(html_headers)
    m_hdrs = _normalize_headers(md_headers)
    c_hdrs = _normalize_headers(cookie_probe_headers)

    findings: list[dict[str, Any]] = []

    def add_finding(code: str, severity: str, message: str, fix: str, f_url: str | None = None) -> None:
        findings.append(
            {
                "code": code,
                "severity": severity,
                "url": f_url or target_url,
                "message": message,
                "fix": fix,
            }
        )

    # 1. Word parity drift
    html_words = html_struct["words"]
    md_words = md_struct["words"]
    word_ratio = round(md_words / html_words, 3) if html_words > 0 else None
    if html_words > 0:
        word_drift_pct = round(abs(md_words - html_words) / html_words * 100.0, 1)
    else:
        word_drift_pct = 0.0 if md_words == 0 else 100.0

    if html_words > 0 and md_words == 0:
        add_finding(
            "md_empty_body",
            "high",
            f"Markdown mirror has 0 words while HTML main content has {html_words} words.",
            "Render the full primary article/body content into the Markdown mirror.",
            md_target_url,
        )
    elif html_words == 0 and md_words > 0:
        add_finding(
            "md_empty_html_body",
            "high",
            f"HTML main content has 0 words while Markdown mirror has {md_words} words.",
            "Ensure the SSR HTML renders primary content (avoid empty client-only shells) matching the Markdown mirror.",
            target_url,
        )
    elif html_words >= 30:
        if word_ratio is not None and (word_ratio < 0.35 or word_ratio > 2.5):
            add_finding(
                "md_word_parity_drift",
                "high",
                f"Severe HTML <-> Markdown word drift: HTML has {html_words} words vs Markdown {md_words} words (ratio {word_ratio}x, drift {word_drift_pct}%).",
                "Align the Markdown serializer with the primary SSR HTML content so agents see the same facts.",
                md_target_url,
            )
        elif word_drift_pct > max_word_drift_pct:
            add_finding(
                "md_word_parity_drift",
                "medium",
                f"HTML <-> Markdown word drift {word_drift_pct}% exceeds threshold {max_word_drift_pct}% (HTML {html_words} vs Markdown {md_words}).",
                "Review excluded sections or duplicated boilerplate between HTML and Markdown.",
                md_target_url,
            )

    # 2. Heading parity drift
    html_headings = html_struct["headings"]
    md_headings = md_struct["headings"]
    md_norms = [h["norm"] for h in md_headings if h["norm"]]
    html_norms = [h["norm"] for h in html_headings if h["norm"]]

    html_h1s = [h for h in html_headings if h["level"] == 1]
    md_h1s = [h for h in md_headings if h["level"] == 1]
    h1_match: bool | None = None
    if html_h1s and not md_h1s:
        h1_match = False
        add_finding(
            "md_h1_missing",
            "high",
            f"HTML has H1 '{html_h1s[0]['text']}' but Markdown has no `# ` H1 heading.",
            "Emit a top-level `# Title` heading matching the page H1.",
            md_target_url,
        )
    elif html_h1s and md_h1s:
        h1_match = _headings_match(html_h1s[0]["norm"], [h["norm"] for h in md_h1s])
        if not h1_match:
            add_finding(
                "md_h1_mismatch",
                "medium",
                f"HTML H1 '{html_h1s[0]['text']}' does not match Markdown H1 '{md_h1s[0]['text']}'.",
                "Keep the Markdown H1 synchronized with the HTML H1.",
                md_target_url,
            )

    matched_html = [h["text"] for h in html_headings if _headings_match(h["norm"], md_norms)]
    html_only_headings = [h["text"] for h in html_headings if not _headings_match(h["norm"], md_norms)]
    md_only_headings = [h["text"] for h in md_headings if not _headings_match(h["norm"], html_norms)]
    heading_coverage_pct: float | None = (
        round(100.0 * len(matched_html) / len(html_headings), 1)
        if html_headings
        else (None if (html_words == 0 and (md_words > 0 or md_headings)) else 100.0)
    )
    if html_headings and heading_coverage_pct < 40.0:
        add_finding(
            "md_heading_drift",
            "high",
            f"Only {heading_coverage_pct}% of HTML headings ({len(matched_html)}/{len(html_headings)}) appear in Markdown.",
            "Preserve H1-H3 section structure in the Markdown mirror so RAG chunkers align with HTML sections.",
            md_target_url,
        )
    elif html_headings and heading_coverage_pct < 70.0:
        add_finding(
            "md_heading_drift",
            "medium",
            f"Heading coverage is {heading_coverage_pct}% ({len(matched_html)}/{len(html_headings)}); missing: {', '.join(html_only_headings[:5])}.",
            "Ensure key HTML section headings are reflected in the Markdown output.",
            md_target_url,
        )

    # 3. Accept: text/markdown negotiation & Vary: Accept
    md_media = _media_type(_first_header(m_hdrs, "content-type"))
    html_media = _media_type(_first_header(h_hdrs, "content-type"))
    served_markdown: bool | None = None
    if negotiated_markdown is not None:
        served_markdown = negotiated_markdown
        if not negotiated_markdown:
            add_finding(
                "md_negotiation_not_markdown",
                "high",
                f"Requesting Accept: text/markdown on {target_url} did not return text/markdown.",
                "Serve text/markdown when Accept prefers text/markdown (or verify proxy/CDN Accept handling).",
                target_url,
            )
    if "content-type" in m_hdrs:
        if negotiated_markdown is None:
            served_markdown = md_media == "text/markdown"
        if md_media != "text/markdown":
            add_finding(
                "md_content_type_not_markdown",
                "high",
                f"Markdown response Content-Type is '{md_media}' instead of 'text/markdown'.",
                "Return Content-Type: text/markdown; charset=utf-8 for Markdown responses.",
                md_target_url,
            )

    md_vary_accept = _has_vary_accept(m_hdrs) if m_hdrs else None
    html_vary_accept = _has_vary_accept(h_hdrs) if h_hdrs else None
    if m_hdrs and not md_vary_accept:
        add_finding(
            "md_missing_vary_accept",
            "high",
            "Markdown response is missing 'Vary: Accept' header (CDN cache-poisoning risk).",
            "Emit Vary: Accept on all content-negotiated HTML and Markdown responses.",
            md_target_url,
        )
    if h_hdrs and not html_vary_accept and (served_markdown or negotiated_markdown):
        add_finding(
            "md_html_missing_vary_accept",
            "medium",
            "HTML response on a Markdown-negotiated endpoint is missing 'Vary: Accept'.",
            "Emit Vary: Accept on the HTML response as well so shared caches separate HTML and Markdown variants.",
            target_url,
        )

    # 4. RFC 8288 Link (rel="alternate" on HTML, rel="canonical" on MD)
    expected_norm = _try_norm_compare_url(url) if url else None
    if url and expected_norm is None:
        add_finding(
            "md_invalid_canonical_url",
            "high",
            f"Supplied canonical URL `{url}` is malformed.",
            "Provide a valid absolute HTTP(S) canonical URL.",
            target_url,
        )
    valid_base = url if expected_norm is not None else ""
    md_base_candidate = md_url or valid_base
    md_valid_base = (
        md_base_candidate
        if (md_base_candidate and _try_norm_compare_url(md_base_candidate) is not None)
        else ""
    )

    html_http_links = _parse_rfc8288_links(h_hdrs.get("link", []), base_url=valid_base)
    md_http_links = _parse_rfc8288_links(m_hdrs.get("link", []), base_url=md_valid_base)

    _check_declared_links(
        html_struct=html_struct,
        valid_base=valid_base,
        add_finding=add_finding,
        target_url=target_url,
        html_http_links=html_http_links,
        md_http_links=md_http_links,
        md_valid_base=md_valid_base,
        md_target_url=md_target_url,
    )

    http_alt_md = [
        lk["href"]
        for lk in html_http_links
        if "alternate" in lk["rel"].split() and lk["type"] == "text/markdown"
    ]
    html_tag_alt_md = html_struct["html_alt_md_links"]
    has_alternate_link: bool | None = None
    if h_hdrs or mode == "online":
        has_alternate_link = bool(http_alt_md or html_tag_alt_md)
        if not http_alt_md and not html_tag_alt_md:
            add_finding(
                "md_missing_alternate_link",
                "medium",
                "Neither HTTP Link header nor HTML <link> advertises rel=\"alternate\" type=\"text/markdown\".",
                "Add HTTP `Link: <...>; rel=\"alternate\"; type=\"text/markdown\"` and/or HTML `<link rel=\"alternate\" type=\"text/markdown\" href=\"...\">`.",
                target_url,
            )
        elif not http_alt_md and html_tag_alt_md:
            add_finding(
                "md_missing_http_alternate_link",
                "low",
                "HTML <link rel=\"alternate\" type=\"text/markdown\"> is present, but HTTP RFC 8288 Link header is absent.",
                "Add HTTP `Link: <...>; rel=\"alternate\"; type=\"text/markdown\"` so HEAD/preflight agents discover the mirror without parsing HTML.",
                target_url,
            )
    elif html_tag_alt_md:
        has_alternate_link = True

    canonical_matches_url, has_canonical_link, md_canonical_links = _check_canonical_header(
        md_http_links,
        m_hdrs,
        add_finding,
        url,
        md_target_url,
        expected_norm,
        md_valid_base,
    )

    # 5. X-Robots-Tag: noindex on Markdown response
    x_robots_noindex: bool | None = None
    if m_hdrs:
        x_robots_noindex = _has_x_robots_noindex(m_hdrs)
        if not x_robots_noindex:
            add_finding(
                "md_missing_x_robots_noindex",
                "medium",
                "Markdown response is missing `X-Robots-Tag: noindex` (risk of raw Markdown being indexed as duplicate content).",
                "Add `X-Robots-Tag: noindex, follow` (or `noindex`) to Markdown mirror responses.",
                md_target_url,
            )

    # 6. x-markdown-tokens presence and accuracy
    estimated_tokens, reported_tokens, reported_tokens_raw, tokens_within_tolerance = _check_token_header(
        md_struct,
        m_hdrs,
        add_finding,
        md_target_url,
        token_tolerance_pct,
    )

    # 7. Content-Signal / Content-Usage
    md_signal = _parse_policy_kv(_first_header(m_hdrs, "content-signal"))
    md_usage = _parse_policy_kv(_first_header(m_hdrs, "content-usage"))
    html_signal = _parse_policy_kv(_first_header(h_hdrs, "content-signal"))
    html_usage = _parse_policy_kv(_first_header(h_hdrs, "content-usage"))
    effective_signal = md_signal or html_signal
    effective_usage = md_usage or html_usage
    has_signal_or_usage: bool | None = None
    if m_hdrs or h_hdrs:
        has_signal_or_usage = bool(effective_signal or effective_usage)
        if not has_signal_or_usage:
            add_finding(
                "md_missing_content_signal",
                "low",
                "Neither `Content-Signal` nor `Content-Usage` header is set on HTML/Markdown responses.",
                "Add `Content-Signal: ai-train=yes, search=yes, ai-input=yes` (or `Content-Usage`) to declare machine-readable AI usage preferences.",
                md_target_url,
            )
        else:
            if effective_signal.get("search") == "no" or effective_signal.get("ai-input") == "no":
                add_finding(
                    "md_content_signal_restrictive",
                    "medium",
                    f"`Content-Signal` restricts search/ai-input ({effective_signal}).",
                    "Verify whether blocking search/ai-input on a public Markdown mirror is intentional.",
                    md_target_url,
                )
            elif (
                effective_usage.get("search") == "n"
                or effective_usage.get("ai-use") == "n"
                or effective_usage.get("ai-input") == "n"
            ):
                add_finding(
                    "md_content_signal_restrictive",
                    "medium",
                    f"`Content-Usage` restricts search/ai-use ({effective_usage}).",
                    "Verify whether blocking search/ai-use on a public Markdown mirror is intentional.",
                    md_target_url,
                )

    # 8. Fail-closed cookie bypass probe
    cookie_bypass_ok, cookie_cc, cookie_media, cookie_probe_checked = _check_cookie_probe(
        c_hdrs,
        cookie_probe_status,
        add_finding,
        target_url,
    )

    counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        sev = f["severity"]
        counts[sev if sev in counts else "info"] += 1

    ok = counts["high"] == 0 and counts["medium"] == 0

    return {
        "ok": ok,
        "mode": mode,
        "url": url or None,
        "md_url": md_url or None,
        "summary": {
            **counts,
            "total_findings": len(findings),
            "html_words": html_words,
            "md_words": md_words,
            "word_ratio": word_ratio,
            "word_drift_pct": word_drift_pct,
            "html_headings": len(html_headings),
            "md_headings": len(md_headings),
            "heading_coverage_pct": heading_coverage_pct,
            "h1_match": h1_match,
            "estimated_tokens": estimated_tokens,
            "reported_tokens": reported_tokens,
            "tokens_within_tolerance": tokens_within_tolerance,
            "served_markdown": served_markdown,
            "vary_accept": md_vary_accept,
            "html_vary_accept": html_vary_accept,
            "has_alternate_link": has_alternate_link,
            "has_canonical_link": has_canonical_link,
            "canonical_matches_url": canonical_matches_url,
            "x_robots_noindex": x_robots_noindex,
            "has_content_signal_or_usage": has_signal_or_usage,
            "cookie_bypass_checked": cookie_probe_checked,
            "cookie_bypass_ok": cookie_bypass_ok,
        },
        "parity": {
            "html_words": html_words,
            "md_words": md_words,
            "word_ratio": word_ratio,
            "word_drift_pct": word_drift_pct,
            "html_headings": [h["text"] for h in html_headings],
            "md_headings": [h["text"] for h in md_headings],
            "html_only_headings": html_only_headings,
            "md_only_headings": md_only_headings,
            "heading_coverage_pct": heading_coverage_pct,
            "h1_match": h1_match,
        },
        "headers": {
            "html_content_type": html_media or None,
            "md_content_type": md_media or None,
            "md_vary": m_hdrs.get("vary", []),
            "html_vary": h_hdrs.get("vary", []),
            "http_alternate_markdown_links": http_alt_md,
            "html_alternate_markdown_links": html_tag_alt_md,
            "md_canonical_links": md_canonical_links,
            "md_x_robots_tag": m_hdrs.get("x-robots-tag", []),
            "x_markdown_tokens": reported_tokens_raw or None,
            "estimated_tokens": estimated_tokens,
            "content_signal": effective_signal,
            "content_usage": effective_usage,
        },
        "cookie_probe": {
            "checked": cookie_probe_checked,
            "status": cookie_probe_status,
            "content_type": cookie_media or None,
            "cache_control": cookie_cc or None,
            "passed": cookie_bypass_ok,
        },
        "findings": findings,
    }


def _hop_headers(resp: Response) -> dict[str, Any]:
    if not resp.hops:
        return {}
    return dict(resp.hops[-1])


def audit_md_parity_online(
    url: str,
    *,
    md_url: str | None = None,
    cookie_probe: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    max_word_drift_pct: float = 45.0,
    token_tolerance_pct: float = 40.0,
) -> Report:
    """Fetch HTML and Markdown variants over SSRF-safe transport and run full parity audit."""
    html_resp = fetch(
        url,
        timeout=timeout,
        extra_headers={"Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.8"},
    )
    if html_resp.error or html_resp.status != 200:
        err = html_resp.error or f"HTTP {html_resp.status}"
        return {
            "ok": False,
            "mode": "online",
            "url": html_resp.url,
            "md_url": md_url,
            "summary": {"high": 1, "medium": 0, "low": 0, "info": 0, "total_findings": 1},
            "parity": {},
            "headers": {},
            "cookie_probe": {"checked": False, "passed": None},
            "findings": [
                {
                    "code": "md_html_fetch_failed",
                    "severity": "high",
                    "url": html_resp.url,
                    "message": f"Failed to fetch HTML URL {url}: {err}",
                    "fix": "Ensure the URL is publicly reachable and returns HTTP 200 text/html.",
                }
            ],
        }

    final_html_url = html_resp.url
    html_headers = _hop_headers(html_resp)

    # Probe Accept: text/markdown on the canonical HTML URL
    neg_resp = fetch(
        final_html_url,
        timeout=timeout,
        extra_headers={"Accept": "text/markdown, text/html;q=0.9"},
    )
    neg_headers = _hop_headers(neg_resp)
    neg_media = _media_type(str(neg_headers.get("content_type") or ""))
    negotiated_ok = (not neg_resp.error) and neg_resp.status == 200 and neg_media == "text/markdown"

    # Choose the Markdown response to compare
    resolved_md_url = md_url or ""
    md_resp: Response | None = None
    if md_url:
        md_resp = fetch(
            md_url,
            timeout=timeout,
            extra_headers={"Accept": "text/markdown, text/plain;q=0.9, */*;q=0.1"},
        )
        resolved_md_url = md_resp.url
    elif negotiated_ok:
        md_resp = neg_resp
        resolved_md_url = neg_resp.url
    else:
        # Try discovering an explicit alternate markdown URL from HTTP Link or HTML <link>
        h_norm = _normalize_headers(html_headers)
        http_alts = [
            lk["href"]
            for lk in _parse_rfc8288_links(h_norm.get("link", []), base_url=final_html_url)
            if "alternate" in lk["rel"].split() and lk["type"] == "text/markdown"
        ]
        html_struct = extract_html_structure(html_resp.body, base_url=final_html_url)
        candidates = http_alts + html_struct["html_alt_md_links"]
        sp = urlsplit(final_html_url)
        if sp.path and sp.path != "/" and not sp.path.endswith(".md"):
            candidates.append(
                f"{sp.scheme}://{sp.netloc}{sp.path.rstrip('/')}.md"
            )
        for cand in candidates:
            probe = fetch(
                cand,
                timeout=timeout,
                extra_headers={"Accept": "text/markdown, text/plain;q=0.9, */*;q=0.1"},
            )
            if not probe.error and probe.status == 200:
                p_media = _media_type(str(_hop_headers(probe).get("content_type") or ""))
                if p_media in ("text/markdown", "text/plain"):
                    md_resp = probe
                    resolved_md_url = probe.url
                    break

    md_body = md_resp.body if (md_resp and not md_resp.error and md_resp.status == 200) else ""
    md_headers = _hop_headers(md_resp) if md_resp else neg_headers

    cookie_headers: dict[str, Any] | None = None
    cookie_status: int | None = None
    if cookie_probe:
        c_resp = fetch(
            final_html_url,
            timeout=timeout,
            extra_headers={
                "Accept": "text/markdown, text/html;q=0.9",
                "Cookie": "session=probe",
            },
        )
        cookie_status = c_resp.status
        cookie_headers = _hop_headers(c_resp)

    report = audit_md_parity(
        html_resp.body,
        md_body,
        url=final_html_url,
        md_url=resolved_md_url,
        html_headers=html_headers,
        md_headers=md_headers,
        cookie_probe_headers=cookie_headers,
        cookie_probe_status=cookie_status,
        negotiated_markdown=negotiated_ok,
        max_word_drift_pct=max_word_drift_pct,
        token_tolerance_pct=token_tolerance_pct,
        mode="online",
    )
    if md_url and md_resp and (md_resp.error or md_resp.status != 200):
        err = md_resp.error or f"HTTP {md_resp.status}"
        report["findings"].insert(
            0,
            {
                "code": "md_url_fetch_failed",
                "severity": "high",
                "url": md_url,
                "message": f"Failed to fetch Markdown URL {md_url}: {err}",
                "fix": "Ensure the Markdown mirror URL returns HTTP 200 text/markdown.",
            },
        )
        report["summary"]["high"] += 1
        report["summary"]["total_findings"] += 1
        report["ok"] = False
    return report


def _render_md(report: Report) -> str:
    s = report.get("summary") or {}
    status = "PASS" if report.get("ok") else "FAIL"
    lines = [
        f"# HTML <-> Markdown Parity Audit: {status}",
        "",
        f"- Mode: `{report.get('mode')}`",
        f"- URL: {md(report.get('url') or 'offline')}",
        f"- Markdown URL: {md(report.get('md_url') or 'negotiated / offline')}",
        f"- Findings: high={s.get('high', 0)}, medium={s.get('medium', 0)}, low={s.get('low', 0)}, info={s.get('info', 0)}",
        f"- Words: HTML={s.get('html_words', 0)}, Markdown={s.get('md_words', 0)} (drift={s.get('word_drift_pct', 0)}%)",
        f"- Headings: HTML={s.get('html_headings', 0)}, Markdown={s.get('md_headings', 0)} (coverage={'n/a' if s.get('heading_coverage_pct') is None else str(s.get('heading_coverage_pct')) + '%'})",
        f"- Tokens: estimated={s.get('estimated_tokens', 0)}, reported={s.get('reported_tokens')}",
        f"- Negotiation: served_markdown={s.get('served_markdown')}, vary_accept={s.get('vary_accept')}, x_robots_noindex={s.get('x_robots_noindex')}",
        f"- Cookie bypass: checked={s.get('cookie_bypass_checked')}, ok={s.get('cookie_bypass_ok')}",
    ]
    findings = report.get("findings") or []
    if findings:
        lines.extend(["", "## Findings", ""])
        for f in findings:
            lines.append(
                f"- `[{f['severity'].upper()}] {f['code']}` ({md(f['url'])}): {md(f['message'])} — _{md(f.get('fix', ''))}_"
            )
    else:
        lines.extend(["", "No parity or content-negotiation findings."])
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument("--url", help="Public HTTPS URL (online mode) or reference canonical URL (offline mode)")
    parser.add_argument("--md-url", help="Optional explicit Markdown mirror URL for online mode")
    parser.add_argument("--html-file", type=Path, help="Offline HTML file path")
    parser.add_argument("--md-file", type=Path, help="Offline Markdown file path")
    parser.add_argument(
        "--html-headers-json",
        type=Path,
        help="Optional JSON file of HTTP headers for the offline HTML response",
    )
    parser.add_argument(
        "--md-headers-json",
        type=Path,
        help="Optional JSON file of HTTP headers for the offline Markdown response",
    )
    parser.add_argument(
        "--cookie-probe",
        action="store_true",
        help="Online mode: send synthetic benign `Cookie: session=probe` + `Accept: text/markdown` to verify fail-closed HTML/private,no-store bypass",
    )
    parser.add_argument(
        "--cookie-probe-headers-json",
        type=Path,
        help="Offline mode: optional JSON file of HTTP headers returned for a cookie bypass probe",
    )
    parser.add_argument(
        "--max-word-drift-pct",
        type=float,
        default=45.0,
        help="Maximum allowed HTML vs Markdown word drift percentage before warning (default: 45.0)",
    )
    parser.add_argument(
        "--token-tolerance-pct",
        type=float,
        default=40.0,
        help="Tolerance percentage for `x-markdown-tokens` vs len(md)/4 (default: 40.0)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Network timeout in seconds for online mode (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit 1 when any high-severity finding is detected",
    )
    report_options(parser)


def run(args) -> int:
    offline = args.html_file is not None or args.md_file is not None
    if offline:
        require(
            args.html_file is not None and args.md_file is not None,
            "Offline mode requires both --html-file and --md-file",
        )
        html = read_text(args.html_file)
        markdown = read_text(args.md_file)
        html_headers = read_json(args.html_headers_json) if args.html_headers_json else None
        md_headers = read_json(args.md_headers_json) if args.md_headers_json else None
        cookie_headers = (
            read_json(args.cookie_probe_headers_json)
            if args.cookie_probe_headers_json
            else None
        )
        report = audit_md_parity(
            html,
            markdown,
            url=args.url or "",
            md_url=args.md_url or "",
            html_headers=html_headers,
            md_headers=md_headers,
            cookie_probe_headers=cookie_headers,
            max_word_drift_pct=args.max_word_drift_pct,
            token_tolerance_pct=args.token_tolerance_pct,
            mode="offline",
        )
        inputs = (
            args.html_file,
            args.md_file,
            args.html_headers_json,
            args.md_headers_json,
            args.cookie_probe_headers_json,
        )
    else:
        require(bool(args.url), "Provide --url (online) or --html-file and --md-file (offline)")
        report = audit_md_parity_online(
            args.url,
            md_url=args.md_url,
            cookie_probe=args.cookie_probe,
            timeout=args.timeout,
            max_word_drift_pct=args.max_word_drift_pct,
            token_tolerance_pct=args.token_tolerance_pct,
        )
        inputs = ()

    emit(args, report, _render_md(report), inputs=inputs)
    if args.fail_on_error and report.get("summary", {}).get("high", 0) > 0:
        return 1
    return 0
