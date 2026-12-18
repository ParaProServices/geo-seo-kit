"""Self-contained offline Markdown parity and Schema.org JSON-LD graph audits for geo-seo-mcp."""

from collections import defaultdict
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit

from .vocabulary import SCHEMA_PROPERTY_DOMAINS, SCHEMA_TYPES as KNOWN_SCHEMA_TYPES

_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n(?:---|\.\.\.)(?:\r?\n|\Z)", re.S)
_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_SETEXT_H1_RE = re.compile(r"^\s{0,3}=+\s*$")
_SETEXT_H2_RE = re.compile(r"^\s{0,3}-+\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_LINK_ENTRY_RE = re.compile(r"<([^>]+)>\s*((?:;\s*[^,]+)*)")
_LINK_PARAM_RE = re.compile(r';\s*([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^;\s,]+))')
_WORD_RE = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")

_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_SKIP = frozenset("head script style template noscript svg canvas iframe".split())
_CHROME = frozenset("nav footer aside form".split())
_HEADINGS = frozenset(f"h{i}" for i in range(1, 7))

TYPE_FIELD_RULES = {
    "Organization": (("name",), ("url", "logo", "sameAs")),
    "WebSite": (("name", "url"), ("publisher", "inLanguage")),
    "WebPage": (("name", "url"), ("description", "isPartOf", "inLanguage")),
    "AboutPage": (("name", "url"), ("description", "isPartOf")),
    "ContactPage": (("name", "url"), ("description", "isPartOf")),
    "CollectionPage": (("name", "url"), ("description", "isPartOf")),
    "ItemPage": (("name", "url"), ("description", "isPartOf")),
    "ProfilePage": (("name", "url"), ("mainEntity", "isPartOf")),
    "SearchResultsPage": (("name", "url"), ("isPartOf",)),
    "Article": (
        ("headline", "author", "datePublished"),
        ("publisher", "image", "dateModified", "mainEntityOfPage", "description"),
    ),
    "NewsArticle": (
        ("headline", "author", "datePublished"),
        ("publisher", "image", "dateModified", "mainEntityOfPage", "description"),
    ),
    "BlogPosting": (
        ("headline", "author", "datePublished"),
        ("publisher", "image", "dateModified", "mainEntityOfPage", "description"),
    ),
    "ScholarlyArticle": (
        ("headline", "author", "datePublished"),
        ("publisher", "dateModified", "mainEntityOfPage", "description"),
    ),
    "TechArticle": (
        ("headline", "author", "datePublished"),
        ("publisher", "dateModified", "mainEntityOfPage", "description"),
    ),
    "FAQPage": (("mainEntity",), ("name", "url")),
    "Question": (("name", "acceptedAnswer"), ()),
    "Answer": (("text",), ()),
    "Dataset": (("name", "description"), ("url", "creator", "license", "distribution", "dateModified")),
    "SoftwareApplication": (("name", "applicationCategory"), ("operatingSystem", "offers", "url", "description")),
    "WebApplication": (("name", "applicationCategory"), ("operatingSystem", "offers", "url", "description")),
    "MobileApplication": (("name", "applicationCategory"), ("operatingSystem", "offers", "url", "description")),
    "BreadcrumbList": (("itemListElement",), ()),
    "HowTo": (("name", "step"), ("description", "totalTime")),
    "Person": (("name",), ("url", "sameAs", "jobTitle")),
    "LegalService": (("name",), ("url", "areaServed", "description")),
    "Product": (("name",), ("image", "description", "offers", "brand", "sku", "aggregateRating")),
    "Offer": (("price", "priceCurrency"), ("availability", "url", "itemCondition", "seller")),
    "LocalBusiness": (
        ("name", "address"),
        ("telephone", "url", "openingHoursSpecification", "geo", "image", "priceRange"),
    ),
    "Event": (
        ("name", "startDate", "location"),
        ("endDate", "description", "image", "offers", "organizer", "eventStatus", "eventAttendanceMode"),
    ),
}

_LEAKAGE_FIELDS = ("url", "@id", "sameAs", "mainEntityOfPage")
_PRICE_SPEC_TYPES = frozenset(
    {
        "PriceSpecification",
        "CompoundPriceSpecification",
        "DeliveryChargeSpecification",
        "PaymentChargeSpecification",
        "UnitPriceSpecification",
    }
)


def _clean(text):
    return " ".join(str(text).split())


def _words(text):
    return len(_WORD_RE.findall(str(text)))


def _strip_md_inline(text):
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", s)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"(\*\*|__|~~|\*|_)", "", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return _clean(s)


def _norm_heading(text):
    cleaned = _strip_md_inline(text).casefold()
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return " ".join(cleaned.split())


class _HtmlExtractor(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.stack = []
        self.has_main = False
        self.main_headings = []
        self.non_chrome_headings = []
        self.all_headings = []
        self.main_chunks = []
        self.non_chrome_chunks = []
        self.all_chunks = []
        self._heading_buf = None
        self._heading_level = 0
        self._heading_in_main = False
        self._heading_in_chrome = False
        self.alt_md_links = []
        self.robots_meta = []
        self.jsonld_raw = []
        self._jsonld_buf = None
        try:
            self.feed(html)
            self.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested markup") from exc

    def _is_hidden(self):
        return any(entry[1] for entry in self.stack)

    def _is_meta_hidden(self):
        return any(entry[4] for entry in self.stack)

    def _in_main(self):
        return any(entry[2] for entry in self.stack)

    def _in_chrome(self):
        return any(entry[3] for entry in self.stack)

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "").strip() for k, v in attrs}
        explicit_hidden = (
            "hidden" in a
            or a.get("aria-hidden", "").lower() == "true"
            or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", a.get("style", ""), re.I))
        )
        if not self._is_meta_hidden():
            if tag == "link":
                rels = set(a.get("rel", "").lower().split())
                ltype = a.get("type", "").split(";", 1)[0].strip().lower()
                href = a.get("href", "")
                if "alternate" in rels and ltype == "text/markdown" and href:
                    self.alt_md_links.append(href)
            elif tag == "meta":
                name = a.get("name", "").lower()
                if name in ("robots", "googlebot") or name.endswith("bot"):
                    content = a.get("content", "").lower()
                    if content:
                        self.robots_meta.append((name, content))

        if tag == "script" and a.get("type", "").split(";", 1)[0].strip().lower() == "application/ld+json":
            self._jsonld_buf = []

        hidden = self._is_hidden() or tag in _SKIP or explicit_hidden
        meta_hidden = self._is_meta_hidden() or (tag in _SKIP and tag != "head")
        is_main = tag == "main" or a.get("role", "").lower() == "main"
        if is_main and not hidden:
            self.has_main = True
        is_chrome = tag in _CHROME or (tag == "header" and not self._in_main())

        if not hidden and tag in _HEADINGS and self._heading_buf is None:
            self._heading_buf = []
            self._heading_level = int(tag[1])
            self._heading_in_main = self._in_main() or is_main
            self._heading_in_chrome = self._in_chrome()

        if tag not in _VOID:
            if len(self.stack) >= 256:
                raise ValueError("Excessively nested HTML")
            self.stack.append((tag, hidden, is_main, is_chrome, meta_hidden))

    def handle_endtag(self, tag):
        if tag == "script" and self._jsonld_buf is not None:
            self.jsonld_raw.append("".join(self._jsonld_buf))
            self._jsonld_buf = None
        if tag in _HEADINGS and self._heading_buf is not None and int(tag[1]) == self._heading_level:
            text = _clean("".join(self._heading_buf))
            if text:
                entry = {"level": self._heading_level, "text": text, "norm": _norm_heading(text)}
                self.all_headings.append(entry)
                if self._heading_in_main:
                    self.main_headings.append(entry)
                if not self._heading_in_chrome:
                    self.non_chrome_headings.append(entry)
            self._heading_buf = None
            self._heading_level = 0
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)
            return
        if self._is_hidden():
            return
        if self._heading_buf is not None:
            self._heading_buf.append(data)
        self.all_chunks.append(data)
        if self._in_main():
            self.main_chunks.append(data)
        if not self._in_chrome():
            self.non_chrome_chunks.append(data)


def _extract_markdown(markdown):
    body = _FRONTMATTER_RE.sub("", markdown, count=1)
    headings = []
    plain = []
    lines = body.splitlines()
    in_fence = False
    fence_char = ""
    fence_len = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char, fence_len = marker[0], len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            i += 1
            continue
        if in_fence:
            plain.append(line)
            i += 1
            continue
        atx = _ATX_HEADING_RE.match(line)
        if atx:
            text = _strip_md_inline(atx.group(2))
            if text:
                headings.append({"level": len(atx.group(1)), "text": text, "norm": _norm_heading(text)})
                plain.append(text)
            i += 1
            continue
        if line.strip() and not re.match(r"^\s*[-*+>]|\s*\d+\.\s|\s*\|", line) and i + 1 < len(lines):
            nxt = lines[i + 1]
            if _SETEXT_H1_RE.match(nxt) or _SETEXT_H2_RE.match(nxt):
                text = _strip_md_inline(line)
                if text:
                    headings.append(
                        {"level": 1 if _SETEXT_H1_RE.match(nxt) else 2, "text": text, "norm": _norm_heading(text)}
                    )
                    plain.append(text)
                i += 2
                continue
        if re.match(r"^\s{0,3}\[[^\]]+\]:\s+\S+", line):
            i += 1
            continue
        if re.match(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$", line):
            i += 1
            continue
        cleaned = re.sub(r"^\s{0,3}(?:>\s*)+", "", line)
        cleaned = re.sub(r"^\s{0,3}(?:[-*+]|\d+\.)\s+", "", cleaned)
        cleaned = _strip_md_inline(cleaned.replace("|", " "))
        if cleaned:
            plain.append(cleaned)
        i += 1
    return {
        "headings": headings,
        "words": _words(" ".join(plain)),
        "estimated_tokens": max(1, round(len(markdown) / 4)) if markdown.strip() else 0,
    }


def _has_noindex(value, *, allow_agent_prefix=False):
    text = str(value or "").strip().lower()
    if not text:
        return False
    cleaned = re.sub(r"\bmax-image-preview\s*:\s*none\b", "", text)
    pattern = r"(?:^|[,\s:])(?:noindex|none)\b" if allow_agent_prefix else r"(?:^|[,\s])(?:noindex|none)\b"
    return bool(re.search(pattern, cleaned))


def _norm_headers(raw):
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Headers must be a JSON object")
    out = {}
    for k, v in raw.items():
        if v is None:
            continue
        key = str(k).strip().lower()
        if isinstance(v, list):
            vals = [str(x).strip() for x in v if x is not None and str(x).strip()]
        else:
            s = str(v).strip()
            vals = [s] if s else []
        if vals:
            out.setdefault(key, []).extend(vals)
    return out


def _first_hdr(hdrs, name):
    vals = hdrs.get(name.lower()) or []
    return vals[0] if vals else ""


def _safe_urljoin(base_url, href):
    if not base_url:
        return href
    try:
        return urljoin(base_url, href)
    except ValueError:
        return href


def _parse_links(values, base_url=""):
    out = []
    for raw in values:
        for m in _LINK_ENTRY_RE.finditer(raw):
            href = m.group(1).strip()
            params = {}
            for pm in _LINK_PARAM_RE.finditer(m.group(2) or ""):
                pname = pm.group(1).strip().lower()
                pval = (pm.group(2) if pm.group(2) is not None else pm.group(3) or "").strip()
                params[pname] = pval
            if base_url:
                try:
                    raw_sp = _validate_raw_http_ref(href)
                    resolved = href if raw_sp.scheme else _safe_urljoin(base_url, href)
                except ValueError:
                    resolved = href
            else:
                resolved = href
            out.append(
                {
                    "href": resolved,
                    "raw_href": href,
                    "rel": params.get("rel", "").lower(),
                    "type": params.get("type", "").split(";", 1)[0].strip().lower(),
                }
            )
    return out


def _parse_kv(value):
    out = {}
    for part in value.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        kc = k.strip().lower()
        if kc:
            out[kc] = v.strip().lower().strip('"')
    return out


def _validate_raw_http_ref(raw):
    raw_sp = urlsplit(raw)
    scheme = raw_sp.scheme.lower()
    if scheme in ("http", "https"):
        if not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc):
            raise ValueError("Invalid HTTP(S) URL")
        _ = raw_sp.port
    elif raw.startswith("//") and (not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc)):
        raise ValueError("Invalid scheme-relative URL")
    return raw_sp


def _norm_url(url, base_url=""):
    raw = str(url or "").strip()
    if not raw:
        return ("", "")
    raw_sp = _validate_raw_http_ref(raw)
    if raw_sp.scheme:
        resolved = raw
    elif base_url:
        _validate_raw_http_ref(str(base_url).strip())
        resolved = urljoin(base_url, raw)
    else:
        resolved = raw
    sp = urlsplit(resolved)
    scheme = sp.scheme.lower()
    if scheme in ("http", "https"):
        if not sp.hostname or any(ch.isspace() for ch in sp.netloc):
            raise ValueError("Invalid HTTP(S) URL")
    if scheme not in ("http", "https") or not sp.hostname:
        return (resolved.casefold(), resolved.split("#", 1)[0].casefold())
    host = sp.hostname.lower()
    port = sp.port
    default_port = 443 if scheme == "https" else 80
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != default_port:
        netloc = f"{netloc}:{port}"
    path = sp.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    nf = f"{scheme}://{netloc}{path}" + (f"?{sp.query}" if sp.query else "")
    wf = f"{nf}#{sp.fragment}" if sp.fragment else nf
    return (wf, nf)


def _try_norm_url(url, base_url=""):
    try:
        return _norm_url(url, base_url=base_url)
    except ValueError:
        return None


def _norm_id(raw_id, base_url=""):
    cleaned = str(raw_id or "").strip()
    if not cleaned or cleaned.startswith("_:"):
        return cleaned
    try:
        raw_sp = _validate_raw_http_ref(cleaned)
        if raw_sp.scheme and raw_sp.scheme.lower() not in ("http", "https"):
            return cleaned
        if raw_sp.scheme:
            resolved = cleaned
        elif base_url:
            _validate_raw_http_ref(str(base_url).strip())
            resolved = urljoin(base_url, cleaned)
        else:
            resolved = cleaned
        sp = urlsplit(resolved)
        scheme = sp.scheme.lower()
        if scheme not in ("http", "https") or not sp.hostname:
            return resolved
        host = sp.hostname.lower()
        port = sp.port
        default_port = 443 if scheme == "https" else 80
        netloc = f"[{host}]" if ":" in host else host
        if port is not None and port != default_port:
            netloc = f"{netloc}:{port}"
        path = sp.path or "/"
        nf = f"{scheme}://{netloc}{path}" + (f"?{sp.query}" if sp.query else "")
        return f"{nf}#{sp.fragment}" if sp.fragment else nf
    except ValueError:
        return cleaned


def _headings_match(h_norm, candidates):
    if not h_norm:
        return False
    if h_norm in candidates:
        return True
    ht = set(h_norm.split())
    if not ht:
        return False
    for c in candidates:
        ct = set(c.split())
        if not ct:
            continue
        if (h_norm in c or c in h_norm) and len(ht & ct) / max(len(ht), len(ct)) >= 0.7:
            return True
        if len(ht & ct) / len(ht | ct) >= 0.75:
            return True
    return False


def check_md_parity(
    html,
    markdown,
    canonical_url=None,
    html_headers=None,
    md_headers=None,
    cookie_probe_headers=None,
    max_word_drift_pct=45.0,
    token_tolerance_pct=40.0,
):
    """Audit HTML <-> Markdown heading/word parity, negotiation headers, RFC 8288 links, tokens, signals, and cookie bypass offline."""
    if max_word_drift_pct <= 0 or token_tolerance_pct <= 0:
        raise ValueError("Drift and token tolerances must be positive")
    url = canonical_url or ""
    target_url = url or "offline://page"
    ext = _HtmlExtractor(html)
    if ext.has_main:
        html_headings = ext.main_headings
        html_words = _words(" ".join(ext.main_chunks))
    else:
        non_chrome_words = _words(" ".join(ext.non_chrome_chunks))
        if non_chrome_words > 0 or ext.non_chrome_headings:
            html_headings = ext.non_chrome_headings
            html_words = non_chrome_words
        else:
            html_headings = ext.all_headings
            html_words = _words(" ".join(ext.all_chunks))
    md_info = _extract_markdown(markdown)
    md_headings = md_info["headings"]
    md_words = md_info["words"]
    est_tokens = md_info["estimated_tokens"]

    h_hdrs = _norm_headers(html_headers)
    m_hdrs = _norm_headers(md_headers)
    c_hdrs = _norm_headers(cookie_probe_headers)

    findings = []

    def add(code, severity, message, fix):
        findings.append({"code": code, "severity": severity, "url": target_url, "message": message, "fix": fix})

    word_ratio = round(md_words / html_words, 3) if html_words > 0 else None
    word_drift_pct = (
        round(abs(md_words - html_words) / html_words * 100.0, 1)
        if html_words > 0
        else (0.0 if md_words == 0 else 100.0)
    )
    if html_words > 0 and md_words == 0:
        add("md_empty_body", "high", f"Markdown has 0 words vs HTML {html_words} words.", "Render main content to Markdown.")
    elif html_words == 0 and md_words > 0:
        add("md_html_empty_body", "high", f"HTML has 0 visible SSR words vs Markdown {md_words} words.", "Render primary content in SSR HTML, not only in Markdown.")
    elif html_words >= 30:
        if word_ratio is not None and (word_ratio < 0.35 or word_ratio > 2.5):
            add(
                "md_word_parity_drift",
                "high",
                f"Severe word drift: HTML {html_words} vs Markdown {md_words} (ratio {word_ratio}x).",
                "Align the Markdown serializer with primary SSR HTML content.",
            )
        elif word_drift_pct > max_word_drift_pct:
            add(
                "md_word_parity_drift",
                "medium",
                f"Word drift {word_drift_pct}% exceeds {max_word_drift_pct}% (HTML {html_words} vs Markdown {md_words}).",
                "Review excluded or duplicated sections between HTML and Markdown.",
            )

    md_norms = [h["norm"] for h in md_headings if h["norm"]]
    html_norms = [h["norm"] for h in html_headings if h["norm"]]
    html_h1s = [h for h in html_headings if h["level"] == 1]
    md_h1s = [h for h in md_headings if h["level"] == 1]
    h1_match = None
    if html_h1s and not md_h1s:
        h1_match = False
        add("md_h1_missing", "high", f"HTML has H1 '{html_h1s[0]['text']}' but Markdown lacks an H1.", "Add a matching `# ` H1.")
    elif html_h1s and md_h1s:
        h1_match = _headings_match(html_h1s[0]["norm"], [h["norm"] for h in md_h1s])
        if not h1_match:
            add(
                "md_h1_mismatch",
                "medium",
                f"HTML H1 '{html_h1s[0]['text']}' does not match Markdown H1 '{md_h1s[0]['text']}'.",
                "Synchronize the Markdown H1 with the HTML H1.",
            )

    matched = [h["text"] for h in html_headings if _headings_match(h["norm"], md_norms)]
    html_only = [h["text"] for h in html_headings if not _headings_match(h["norm"], md_norms)]
    md_only = [h["text"] for h in md_headings if not _headings_match(h["norm"], html_norms)]
    cov = round(100.0 * len(matched) / len(html_headings), 1) if html_headings else 100.0
    if html_headings and cov < 40.0:
        add("md_heading_drift", "high", f"Only {cov}% of HTML headings appear in Markdown.", "Preserve H1-H3 headings in Markdown.")
    elif html_headings and cov < 70.0:
        add("md_heading_drift", "medium", f"Heading coverage is {cov}%; missing: {', '.join(html_only[:5])}.", "Include missing HTML headings.")

    md_media = _first_hdr(m_hdrs, "content-type").split(";", 1)[0].strip().lower()
    served_markdown = None
    if m_hdrs and "content-type" in m_hdrs:
        served_markdown = md_media == "text/markdown"
        if not served_markdown:
            add("md_content_type_not_markdown", "high", f"Markdown Content-Type is '{md_media}', not 'text/markdown'.", "Return text/markdown; charset=utf-8.")

    vary_accept = None
    if m_hdrs:
        vary_accept = any(
            any(tok.strip().lower() in ("accept", "*") for tok in v.split(","))
            for v in m_hdrs.get("vary", [])
        )
        if not vary_accept:
            add("md_missing_vary_accept", "high", "Markdown response missing `Vary: Accept`.", "Emit `Vary: Accept` to prevent CDN cache poisoning.")

    html_vary_accept = None
    if h_hdrs:
        html_vary_accept = any(
            any(tok.strip().lower() in ("accept", "*") for tok in v.split(","))
            for v in h_hdrs.get("vary", [])
        )
        if not html_vary_accept and served_markdown:
            add(
                "md_html_missing_vary_accept",
                "medium",
                "HTML response on a Markdown-negotiated endpoint is missing `Vary: Accept`.",
                "Emit `Vary: Accept` on the HTML response as well so shared caches separate HTML and Markdown variants.",
            )

    url_norm = _try_norm_url(url) if url else None
    if url and url_norm is None:
        add("md_invalid_canonical_url", "high", f"Supplied canonical_url `{url}` is malformed.", "Provide a valid http(s) canonical_url.")
    valid_base = url if url_norm is not None else ""

    html_http_links = _parse_links(h_hdrs.get("link", []), base_url=valid_base)
    md_http_links = _parse_links(m_hdrs.get("link", []), base_url=valid_base)
    http_alt_md = [lk["href"] for lk in html_http_links if "alternate" in lk["rel"].split() and lk["type"] == "text/markdown"]
    html_alt_md = [_safe_urljoin(valid_base, h) if valid_base else h for h in ext.alt_md_links]
    for raw_alt in ext.alt_md_links:
        if _try_norm_url(raw_alt, base_url=valid_base) is None:
            add("md_invalid_link_url", "medium", f"Malformed Markdown alternate link `{raw_alt}`.", "Fix malformed href syntax on alternate link.")
    for lk in html_http_links + md_http_links:
        raw_lk = lk.get("raw_href", lk["href"])
        if _try_norm_url(raw_lk, base_url=valid_base) is None:
            add("md_invalid_link_url", "medium", f"Malformed HTTP Link header URL `{raw_lk}`.", "Fix malformed URL syntax in Link header.")
    has_alt = bool(http_alt_md or html_alt_md) if (h_hdrs or html_alt_md) else None
    if h_hdrs and not http_alt_md and not html_alt_md:
        add("md_missing_alternate_link", "medium", "Missing RFC 8288 Link or HTML <link> rel=\"alternate\" type=\"text/markdown\".", "Advertise Markdown alternate via Link header.")
    elif h_hdrs and not http_alt_md and html_alt_md:
        add("md_missing_http_alternate_link", "low", "HTML <link rel=\"alternate\" type=\"text/markdown\"> present, but HTTP Link header missing.", "Add HTTP RFC 8288 Link header.")

    md_canon_links = [lk for lk in md_http_links if "canonical" in lk["rel"].split()]
    md_canonicals = [lk["href"] for lk in md_canon_links]
    has_canonical = None
    if m_hdrs:
        has_canonical = bool(md_canonicals)
        if not md_canonicals:
            add("md_missing_canonical_link", "medium", "Markdown response missing RFC 8288 Link rel=\"canonical\".", "Emit `Link: <canonical-url>; rel=\"canonical\"`.")
        elif url_norm is not None and not any(
            (cn := _try_norm_url(lk.get("raw_href", lk["href"]), base_url=valid_base)) is not None and cn[1] == url_norm[1]
            for lk in md_canon_links
        ):
            add("md_canonical_link_mismatch", "high", f"Markdown canonical Link ({md_canonicals[0]}) mismatches {url}.", "Match Link rel=\"canonical\" to the canonical URL.")

    x_robots_noindex = None
    if m_hdrs:
        x_robots_noindex = any(_has_noindex(v, allow_agent_prefix=True) for v in m_hdrs.get("x-robots-tag", []))
        if not x_robots_noindex:
            add("md_missing_x_robots_noindex", "medium", "Markdown response missing `X-Robots-Tag: noindex`.", "Emit `X-Robots-Tag: noindex, follow` on Markdown responses.")

    reported_tokens_raw = _first_hdr(m_hdrs, "x-markdown-tokens") if m_hdrs else ""
    reported_tokens = None
    tokens_ok = None
    if m_hdrs:
        if not reported_tokens_raw:
            add("md_missing_tokens_header", "low", f"Missing `x-markdown-tokens` header (estimated ~{est_tokens}).", "Emit `x-markdown-tokens` header.")
        elif not re.fullmatch(r"\d+", reported_tokens_raw):
            add("md_invalid_tokens_header", "medium", f"Invalid `x-markdown-tokens`: {reported_tokens_raw!r}.", "Emit a positive integer token count.")
        else:
            reported_tokens = int(reported_tokens_raw)
            allowed = max(50.0, est_tokens * (token_tolerance_pct / 100.0))
            tokens_ok = (reported_tokens > 0 or est_tokens == 0) and abs(reported_tokens - est_tokens) <= allowed
            if not tokens_ok:
                add("md_tokens_header_inaccurate", "medium", f"`x-markdown-tokens` ({reported_tokens}) diverges from ~{est_tokens} (len(md)/4).", "Compute `x-markdown-tokens` from the actual Markdown.")

    sig = _parse_kv(_first_hdr(m_hdrs, "content-signal") or _first_hdr(h_hdrs, "content-signal"))
    usage = _parse_kv(_first_hdr(m_hdrs, "content-usage") or _first_hdr(h_hdrs, "content-usage"))
    has_sig = None
    if m_hdrs or h_hdrs:
        has_sig = bool(sig or usage)
        if not has_sig:
            add("md_missing_content_signal", "low", "Missing `Content-Signal` / `Content-Usage` header.", "Add `Content-Signal: ai-train=yes, search=yes, ai-input=yes`.")
        elif (
            sig.get("search") in ("no", "n")
            or sig.get("ai-input") in ("no", "n")
            or usage.get("search") in ("n", "no")
            or usage.get("ai-input") in ("n", "no")
            or usage.get("ai-use") in ("n", "no")
        ):
            add("md_content_signal_restrictive", "medium", "Content-Signal/Content-Usage restricts search, ai-input, or ai-use.", "Confirm policy on public Markdown mirrors.")

    cookie_checked = bool(c_hdrs)
    cookie_ok = None
    cookie_media = _first_hdr(c_hdrs, "content-type").split(";", 1)[0].strip().lower()
    cookie_cc = _first_hdr(c_hdrs, "cache-control")
    if cookie_checked:
        cc_tokens = {t.strip().lower().split("=", 1)[0] for t in cookie_cc.split(",") if t.strip()}
        md_leaked = cookie_media == "text/markdown"
        has_priv = bool(cc_tokens & {"private", "no-store"})
        cookie_ok = (not md_leaked) and has_priv
        if md_leaked:
            add("md_cookie_bypass_failed", "high", "Cookie probe returned `text/markdown` instead of failing closed to `text/html`.", "Bypass Markdown negotiation when Cookie header is present.")
        if not has_priv:
            add("md_cookie_bypass_cacheable", "medium", f"Cookie probe Cache-Control ({cookie_cc or 'missing'}) lacks `private`/`no-store`.", "Emit `Cache-Control: private, no-store` on cookie requests.")

    counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        counts[f["severity"]] += 1

    return {
        "ok": counts["high"] == 0 and counts["medium"] == 0,
        "summary": {
            **counts,
            "total_findings": len(findings),
            "html_words": html_words,
            "md_words": md_words,
            "word_ratio": word_ratio,
            "word_drift_pct": word_drift_pct,
            "html_headings": len(html_headings),
            "md_headings": len(md_headings),
            "heading_coverage_pct": cov,
            "h1_match": h1_match,
            "estimated_tokens": est_tokens,
            "reported_tokens": reported_tokens,
            "tokens_within_tolerance": tokens_ok,
            "served_markdown": served_markdown,
            "vary_accept": vary_accept,
            "html_vary_accept": html_vary_accept,
            "has_alternate_link": has_alt,
            "has_canonical_link": has_canonical,
            "x_robots_noindex": x_robots_noindex,
            "has_content_signal_or_usage": has_sig,
            "cookie_bypass_checked": cookie_checked,
            "cookie_bypass_ok": cookie_ok,
        },
        "parity": {
            "html_headings": [h["text"] for h in html_headings],
            "md_headings": [h["text"] for h in md_headings],
            "html_only_headings": html_only,
            "md_only_headings": md_only,
        },
        "cookie_probe": {
            "checked": cookie_checked,
            "content_type": cookie_media or None,
            "cache_control": cookie_cc or None,
            "passed": cookie_ok,
        },
        "findings": findings,
    }


def _decode_strict_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Repeated JSON key")
        return obj

    def bad_const(_):
        raise ValueError("Invalid JSON number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=bad_const)


def _as_list(val):
    if val is None:
        return []
    return val if isinstance(val, list) else [val]


def _nonempty(val):
    if val is None:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (list, dict)):
        return bool(val)
    return True


def _is_id_ref(obj):
    return set(obj.keys()) == {"@id"} and isinstance(obj.get("@id"), str) and bool(obj["@id"].strip())


_SCHEMA_TYPE_PREFIX_RE = re.compile(r"^(?:https?://(?:www\.)?schema\.org/|schema:)")


def _schema_name(value):
    return _SCHEMA_TYPE_PREFIX_RE.sub("", value)


def _node_types(node):
    return [_schema_name(t.strip()) for t in _as_list(node.get("@type")) if isinstance(t, str) and t.strip()]


def _offer_has_required_field(node, field):
    if _nonempty(node.get(field)):
        return True
    if field not in ("price", "priceCurrency"):
        return False
    for spec in _as_list(node.get("priceSpecification")):
        if not isinstance(spec, dict) or _is_id_ref(spec):
            continue
        raw_spec_types = _as_list(spec.get("@type"))
        spec_types = _node_types(spec)
        if len(spec_types) != len(raw_spec_types):
            continue
        if spec_types and not any(st in _PRICE_SPEC_TYPES for st in spec_types):
            continue
        if _nonempty(spec.get(field)):
            return True
    return False


def _extract_urls(val):
    out = []
    if isinstance(val, str) and val.strip():
        out.append(val.strip())
    elif isinstance(val, dict):
        for k in ("@id", "url"):
            v = val.get(k)
            if isinstance(v, str) and v.strip():
                out.append(v.strip())
    elif isinstance(val, list):
        for item in val:
            out.extend(_extract_urls(item))
    return out


def _find_cycles(edges):
    color = defaultdict(int)
    seen = set()
    cycles = []
    nodes = sorted(set(edges) | {t for ts in edges.values() for t in ts})

    for start in nodes:
        if color[start] != 0:
            continue
        color[start] = 1
        path = [start]
        stack = [(start, iter(sorted(edges.get(start, ()))))]
        while stack:
            u, it = stack[-1]
            try:
                v = next(it)
            except StopIteration:
                stack.pop()
                path.pop()
                color[u] = 2
                continue
            if color[v] == 1:
                cyc = path[path.index(v) :]
                mi = min(range(len(cyc)), key=lambda idx: cyc[idx])
                canon = tuple(cyc[mi:] + cyc[:mi])
                if canon not in seen:
                    seen.add(canon)
                    cycles.append([*canon, canon[0]])
            elif color[v] == 0:
                color[v] = 1
                path.append(v)
                stack.append((v, iter(sorted(edges.get(v, ())))))
    return cycles


def audit_schema(
    html=None,
    jsonld=None,
    canonical_url=None,
    x_robots_tag=None,
    noindex_urls=None,
):
    """Audit Schema.org JSON-LD syntax, @type/field completeness, @id graph integrity, and noindex leakage offline."""
    if html is None and jsonld is None:
        raise ValueError("Provide at least one of html or jsonld")
    url = canonical_url or ""
    target_url = url or "offline://page"
    findings = []

    def add(code, severity, message, fix):
        findings.append({"code": code, "severity": severity, "url": target_url, "message": message, "fix": fix})

    raw_texts = []
    robots_sources = []
    if html is not None:
        ext = _HtmlExtractor(html)
        raw_texts.extend(ext.jsonld_raw)
        for rname, rcontent in ext.robots_meta:
            if _has_noindex(rcontent, allow_agent_prefix=False):
                robots_sources.append(f"meta:{rname}={_clean(rcontent)}")
    if x_robots_tag and _has_noindex(x_robots_tag, allow_agent_prefix=True):
        robots_sources.append(f"x-robots-tag:{_clean(x_robots_tag.lower())}")

    parsed_docs = []
    syntax_errors = 0
    if isinstance(jsonld, str):
        raw_texts.append(jsonld)
    for idx, raw in enumerate(raw_texts, 1):
        if not raw.strip():
            syntax_errors += 1
            add("schema_jsonld_syntax_error", "high", f"JSON-LD block #{idx} is empty.", "Remove empty JSON-LD script blocks.")
            continue
        try:
            parsed_docs.append((idx, _decode_strict_json(raw)))
        except (ValueError, RecursionError) as exc:
            syntax_errors += 1
            add("schema_jsonld_syntax_error", "high", f"JSON-LD block #{idx} syntax error: {exc}", "Fix invalid JSON syntax.")
    if jsonld is not None and not isinstance(jsonld, str):
        parsed_docs.append((len(raw_texts) + 1, jsonld))

    page_norm = _try_norm_url(url) if url else None
    if url and page_norm is None:
        add(
            "schema_invalid_canonical_url",
            "medium",
            f"Malformed canonical_url `{url}`.",
            "Provide a valid absolute HTTP(S) canonical_url.",
        )
    valid_base = url if page_norm is not None else ""

    noindex_clean = [u.strip() for u in (noindex_urls or []) if str(u).strip()]
    noindex_index = {}
    for nu in noindex_clean:
        normed_nu = _try_norm_url(nu, base_url=valid_base)
        if normed_nu is None:
            add("schema_invalid_url", "medium", f"Malformed noindex_urls entry `{nu}`.", "Provide valid absolute HTTP(S) URLs in noindex_urls.")
            continue
        wf, nf = normed_nu
        if wf:
            noindex_index[wf] = nu
        if nf:
            noindex_index[nf] = nu
    page_is_noindex = bool(robots_sources)
    if page_norm is not None:
        uwf, unf = page_norm
        if uwf in noindex_index or unf in noindex_index:
            page_is_noindex = True
            robots_sources.append("noindex_urls_list")

    total_blocks = len(raw_texts) + (1 if (jsonld is not None and not isinstance(jsonld, str)) else 0)
    if total_blocks == 0 and not page_is_noindex:
        add("schema_missing_jsonld", "medium", "No JSON-LD blocks found on indexable page.", "Add Schema.org JSON-LD matching visible SSR copy.")

    nodes_out = []
    defined_ids = defaultdict(list)
    defined_nodes = defaultdict(list)
    faq_id_refs = []
    breadcrumb_id_refs = []
    dataset_creator_id_refs = []
    referenced_ids = set()
    edges = defaultdict(set)
    unique_types = set()
    leaked_refs = []
    seen_leaks = set()
    seen_bad_urls = set()

    def check_leak(node, nid, ntypes):
        for fld in _LEAKAGE_FIELDS:
            if fld not in node:
                continue
            for val in _extract_urls(node[fld]):
                normed = _try_norm_url(val, base_url=valid_base)
                if normed is None:
                    if (fld, val) not in seen_bad_urls:
                        seen_bad_urls.add((fld, val))
                        add("schema_invalid_url", "medium", f"JSON-LD `{fld}` contains malformed URL `{val}`.", "Fix malformed URL syntax in JSON-LD.")
                    continue
                if not noindex_index:
                    continue
                wf, nf = normed
                matched = noindex_index.get(wf) or noindex_index.get(nf)
                if matched and (fld, val, matched) not in seen_leaks:
                    seen_leaks.add((fld, val, matched))
                    leaked_refs.append({"field": fld, "value": val, "matched_noindex_url": matched, "node_id": nid or None, "node_types": ntypes})
                    add("schema_references_noindex_url", "high", f"JSON-LD `{fld}` references noindex URL `{val}`.", "Remove noindex URLs from JSON-LD.")

    def walk(node, bnum, parent_id=None, top=False, depth=0):
        if depth > 40:
            add("schema_excessive_nesting", "high", f"JSON-LD block #{bnum} exceeds nesting limit.", "Flatten JSON-LD with `@graph`.")
            return
        if _is_id_ref(node):
            ref_raw = node["@id"].strip()
            ref = _norm_id(ref_raw, base_url=valid_base)
            referenced_ids.add(ref)
            if parent_id:
                edges[parent_id].add(ref)
            check_leak(node, ref, [])
            return

        nid_raw = node.get("@id", "").strip() if isinstance(node.get("@id"), str) else ""
        nid = _norm_id(nid_raw, base_url=valid_base) if nid_raw else ""
        raw_types = _as_list(node.get("@type"))
        invalid_raw_types = [t for t in raw_types if not (isinstance(t, str) and t.strip())]
        types = _node_types(node)
        if parent_id and nid:
            edges[parent_id].add(nid)
        extra = set(node.keys()) - {"@id", "@context"}
        if nid and (types or extra):
            defined_ids[nid].append({"block": bnum, "types": types})
            defined_nodes[nid].append(node)

        if invalid_raw_types:
            add(
                "schema_invalid_type",
                "high",
                f"JSON-LD node in block #{bnum} has invalid `@type` entry: {invalid_raw_types!r}.",
                "Use non-empty Schema.org class name strings in `@type`.",
            )

        if not types:
            if not invalid_raw_types and (top or extra):
                add("schema_missing_type", "high", f"JSON-LD node in block #{bnum} is missing `@type`.", "Declare a Schema.org `@type`.")
        else:
            missing_req, missing_rec, unknown = [], [], []
            for t in types:
                unique_types.add(t)
                if t not in KNOWN_SCHEMA_TYPES:
                    unknown.append(t)
                    add("schema_unknown_type", "medium", f"Unrecognized Schema.org `@type`: `{t}`.", "Verify `@type` against schema.org.")
                if t in TYPE_FIELD_RULES:
                    reqs, recs = TYPE_FIELD_RULES[t]
                    for rf in reqs:
                        has_req = _offer_has_required_field(node, rf) if t == "Offer" else _nonempty(node.get(rf))
                        if not has_req:
                            missing_req.append(rf)
                            add("schema_missing_required_field", "high", f"`{t}` node missing required field `{rf}`.", f"Add `{rf}` to `{t}`.")
                    for recf in recs:
                        if not _nonempty(node.get(recf)):
                            missing_rec.append(recf)
                            add("schema_missing_recommended_field", "low", f"`{t}` node missing recommended field `{recf}`.", f"Consider adding `{recf}`.")
            valid_known = [t for t in types if t in KNOWN_SCHEMA_TYPES]
            if valid_known:
                for prop, allowed_types in SCHEMA_PROPERTY_DOMAINS.items():
                    if prop in node and not any(t in allowed_types for t in valid_known):
                        add(
                            "schema_property_domain",
                            "medium",
                            f"Property `{prop}` is outside Schema.org domain for `@type` {valid_known}.",
                            f"Move `{prop}` onto an appropriate entity type or remove it.",
                        )
            if "FAQPage" in types and _nonempty(node.get("mainEntity")):
                for q in _as_list(node.get("mainEntity")):
                    if isinstance(q, dict) and _is_id_ref(q):
                        faq_id_refs.append(_norm_id(q["@id"], base_url=valid_base))
                    elif not isinstance(q, dict) or "Question" not in _node_types(q):
                        add("schema_faq_invalid_item", "high", "FAQPage `mainEntity` item must be `@type: Question`.", "Use Question/Answer items.")
            if "BreadcrumbList" in types and _nonempty(node.get("itemListElement")):
                for item in _as_list(node.get("itemListElement")):
                    if isinstance(item, dict) and _is_id_ref(item):
                        breadcrumb_id_refs.append(_norm_id(item["@id"], base_url=valid_base))
                    elif not isinstance(item, dict) or (
                        not _nonempty(item.get("position")) or not _nonempty(item.get("name"))
                    ):
                        add("schema_breadcrumb_invalid_item", "medium", "BreadcrumbList item missing `position` or `name`.", "Include position and name on ListItem.")
            if "Dataset" in types and _nonempty(node.get("creator")):
                for c_idx, creator in enumerate(_as_list(node.get("creator")), 1):
                    if isinstance(creator, dict):
                        if _is_id_ref(creator):
                            dataset_creator_id_refs.append((c_idx, _norm_id(creator["@id"], base_url=valid_base)))
                            continue
                        raw_c_types = _as_list(creator.get("@type"))
                        c_types = _node_types(creator)
                        invalid_c_types = [t for t in c_types if t not in {"Person", "Organization"}]
                        if not c_types or len(c_types) != len(raw_c_types) or invalid_c_types:
                            found_desc = (
                                f"`@type`: {c_types[0] if len(c_types) == 1 else c_types}"
                                if c_types and len(c_types) == len(raw_c_types)
                                else (f"invalid `@type`: {raw_c_types!r}" if raw_c_types else "missing `@type`")
                            )
                            add(
                                "schema_dataset_creator_type",
                                "medium",
                                f"Dataset `creator` entry #{c_idx} has {found_desc}. Google Search Console's Dataset validator only accepts `Organization` or `Person` for `Dataset.creator` (Supported types: [http://schema.org/Person, http://schema.org/Organization]) and rejects subtypes like `GovernmentOrganization` (alert WNC-10030322).",
                                'Change `Dataset.creator.@type` to `"Organization"` or `"Person"`.',
                            )
                    else:
                        add(
                            "schema_dataset_creator_type",
                            "medium",
                            f"Dataset `creator` entry #{c_idx} is a `{type(creator).__name__}` instead of a typed JSON-LD object. Google Search Console's Dataset validator only accepts `Organization` or `Person` objects for `Dataset.creator` (Supported types: [http://schema.org/Person, http://schema.org/Organization]) and rejects plain strings or subtypes like `GovernmentOrganization` (alert WNC-10030322).",
                            'Change `Dataset.creator.@type` to `"Organization"` or `"Person"` (wrap plain strings in `{"@type": "Organization", "name": "..."}`).',
                        )
            nodes_out.append(
                {
                    "block": bnum,
                    "id": nid or None,
                    "types": types,
                    "unknown_types": unknown,
                    "missing_required": sorted(set(missing_req)),
                    "missing_recommended": sorted(set(missing_rec)),
                }
            )
        check_leak(node, nid, types)
        cur = nid or parent_id
        for k, v in node.items():
            if k in ("@context", "@type", "@id"):
                continue
            if isinstance(v, dict):
                walk(v, bnum, parent_id=cur, top=False, depth=depth + 1)
            elif isinstance(v, list):
                for el in v:
                    if isinstance(el, dict):
                        walk(el, bnum, parent_id=cur, top=False, depth=depth + 1)

    for bnum, doc in parsed_docs:
        if not doc:
            add("schema_empty_block", "high", f"JSON-LD block #{bnum} is empty.", "Populate valid Schema.org JSON-LD.")
            continue
        for root in _as_list(doc):
            if not isinstance(root, dict):
                add("schema_invalid_root", "high", f"JSON-LD block #{bnum} root must be a JSON object.", "Use a JSON object root.")
                continue
            ctx_ok = any(
                (isinstance(c, str) and c.strip().rstrip("/") in ("https://schema.org", "http://schema.org"))
                or (isinstance(c, dict) and str(c.get("@vocab", "")).strip().rstrip("/") in ("https://schema.org", "http://schema.org"))
                for c in _as_list(root.get("@context"))
            )
            if not ctx_ok:
                add("schema_invalid_context", "medium", f"JSON-LD block #{bnum} missing Schema.org `@context`.", 'Set `"@context": "https://schema.org"`.')
            if "@graph" in root:
                g = root["@graph"]
                if not isinstance(g, list) or not g:
                    add("schema_invalid_graph", "high", f"JSON-LD block #{bnum} `@graph` must be a non-empty array.", "Supply typed nodes in `@graph`.")
                    continue
                for gnode in g:
                    if isinstance(gnode, dict):
                        walk(gnode, bnum, top=True)
                    else:
                        add("schema_invalid_graph_node", "high", f"JSON-LD block #{bnum} `@graph` has non-object entry.", "Use objects in `@graph`.")
            else:
                walk(root, bnum, top=True)

    for ref_id in faq_id_refs:
        targets = defined_nodes.get(ref_id)
        if targets and not any("Question" in _node_types(t) for t in targets):
            add("schema_faq_invalid_item", "high", f"FAQPage `mainEntity` reference `{ref_id}` does not resolve to `@type: Question`.", "Use Question/Answer items.")

    for ref_id in breadcrumb_id_refs:
        targets = defined_nodes.get(ref_id)
        if targets and not any(_nonempty(t.get("position")) and _nonempty(t.get("name")) for t in targets):
            add("schema_breadcrumb_invalid_item", "medium", f"BreadcrumbList reference `{ref_id}` missing `position` or `name`.", "Include position and name on ListItem.")

    for c_idx, ref_id in dataset_creator_id_refs:
        targets = defined_nodes.get(ref_id)
        if not targets:
            continue
        for target in targets:
            raw_c_types = _as_list(target.get("@type"))
            c_types = _node_types(target)
            invalid_c_types = [t for t in c_types if t not in {"Person", "Organization"}]
            if not c_types or len(c_types) != len(raw_c_types) or invalid_c_types:
                found_desc = (
                    f"`@type`: {c_types[0] if len(c_types) == 1 else c_types}"
                    if c_types and len(c_types) == len(raw_c_types)
                    else (f"invalid `@type`: {raw_c_types!r}" if raw_c_types else "missing `@type`")
                )
                add(
                    "schema_dataset_creator_type",
                    "medium",
                    f"Dataset `creator` entry #{c_idx} reference `{ref_id}` resolves to {found_desc}. Google Search Console's Dataset validator only accepts `Organization` or `Person` for `Dataset.creator` (Supported types: [http://schema.org/Person, http://schema.org/Organization]) and rejects subtypes like `GovernmentOrganization` (alert WNC-10030322).",
                    'Change `Dataset.creator.@type` to `"Organization"` or `"Person"`.',
                )
                break

    dup_ids = sorted(k for k, v in defined_ids.items() if len(v) > 1)
    for d in dup_ids:
        add("schema_duplicate_id", "high", f"Duplicate `@id` definition `{d}`.", "Define each `@id` once and reference with `{\"@id\": \"...\"}`.")

    dangling = sorted(r for r in referenced_ids if r not in defined_ids)
    page_nf = page_norm[1] if page_norm is not None else ""
    for r in dangling:
        r_norm = _try_norm_url(r, base_url=valid_base)
        local = r.startswith("#") or (page_nf and "#" in r and r_norm is not None and r_norm[1] == page_nf)
        add("schema_dangling_id_ref", "high" if local else "medium", f"Dangling `@id` reference `{r}`.", "Define the referenced `@id` node.")

    cycles = _find_cycles(edges)
    for c in cycles:
        add("schema_id_cycle", "high", f"Cycle in `@id` graph: {' -> '.join(c)}.", "Break circular `@id` references.")

    emits_on_noindex = page_is_noindex and bool(nodes_out)
    if emits_on_noindex:
        add("schema_jsonld_on_noindex_page", "medium", f"Noindex page emits {len(nodes_out)} JSON-LD node(s).", "Suppress JSON-LD on noindex pages or remove noindex.")

    if "FAQPage" in unique_types:
        add(
            "schema_faqpage_google_rich_result_removed",
            "info",
            "FAQPage structured data is present; note that Google removed FAQPage rich results on 2026-05-07 (keep FAQPage only as clean semantic/AI-citation markup if visible on page).",
            "Do not expect Google SERP FAQ rich results; ensure all FAQ Q&A text remains visible in SSR HTML.",
        )

    counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        counts[f["severity"]] += 1

    return {
        "ok": counts["high"] == 0 and counts["medium"] == 0,
        "summary": {
            **counts,
            "total_findings": len(findings),
            "blocks_found": total_blocks,
            "syntax_errors": syntax_errors,
            "nodes_audited": len(nodes_out),
            "unique_types": sorted(unique_types),
            "defined_ids": len(defined_ids),
            "duplicate_ids": len(dup_ids),
            "dangling_refs": len(dangling),
            "cycles": len(cycles),
            "noindex_leakage_count": len(leaked_refs) + (1 if emits_on_noindex else 0),
        },
        "nodes": nodes_out,
        "id_graph": {
            "defined_ids": sorted(defined_ids),
            "duplicate_ids": dup_ids,
            "referenced_ids": sorted(referenced_ids),
            "dangling_refs": dangling,
            "cycles": cycles,
        },
        "noindex_leakage": {
            "page_is_noindex": page_is_noindex,
            "page_noindex_sources": robots_sources,
            "emits_jsonld_on_noindex_page": emits_on_noindex,
            "noindex_urls_checked": noindex_clean,
            "referenced_noindex_urls": leaked_refs,
        },
        "findings": findings,
    }
