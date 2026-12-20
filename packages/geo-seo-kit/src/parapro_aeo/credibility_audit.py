"""Score web credibility signals from supplied HTML and optional crawl data."""

from __future__ import annotations

import argparse
import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    decode_json,
    distinct,
    pretty,
    publish,
    validate_no_linked_ancestors,
)
from .cro_audit import (
    CRAWL_STATUS_SCHEMA,
    VOID_HTML_TAGS,
    _build_crawl_status_index,
    _canonicalize_crawl_url,
    _is_hidden_element,
    validate_json_schema,
)
from .schema_audit import _as_list, _types

CREDIBILITY_AUDIT_SCHEMA = "geo-seo-kit.credibility-audit.v1"
MCP_CREDIBILITY_AUDIT_TOOL_NAME = "aeo_audit_web_credibility"
PAGE_TYPES = (
    "landing",
    "pricing",
    "research",
    "article",
    "legal",
    "methodology",
    "docs",
    "about",
    "contact",
    "coming-soon",
)
SOURCE_PAGES = frozenset({"research", "article", "legal", "methodology"})
PILLARS = (
    "organization_contact",
    "verification_citations",
    "editorial_policy",
    "disclosure",
    "error_accessibility",
)
PENALTIES = {"high": 25, "medium": 15, "low": 5}
IDENTITY_TYPES = {"Organization", "LegalService", "Person"}
PUBLISHER_TYPES = {"Organization", "LegalService"}
CONTENT_TYPES = {
    "Article",
    "NewsArticle",
    "BlogPosting",
    "ScholarlyArticle",
    "TechArticle",
    "WebPage",
}
IDENTITY_FIELDS = ("sameAs", "contactPoint", "address")
EDITORIAL_FIELDS = (
    "publishingPrinciples",
    "correctionsPolicy",
    "actionableFeedbackPolicy",
    "ethicsPolicy",
)
REVIEW_FIELDS = ("reviewedBy", "lastReviewed", "dateModified")
LANDMARKS = {"main": "main", "nav": "navigation", "footer": "contentinfo"}
PRIMARY_DOMAINS = {
    "doi.org",
    "legislation.gov.uk",
    "bailii.org",
    "eur-lex.europa.eu",
    "curia.europa.eu",
    "iso.org",
    "iec.ch",
    "w3.org",
    "ietf.org",
}
CHROME = {"nav", "header", "footer"}
NON_VISIBLE = {"head", "script", "style", "template", "noscript", "title"}
CONTROLS = {"input", "select", "textarea"}
BUTTON_TYPES = {"hidden", "submit", "button", "reset", "image"}
POLICY_PATTERNS = {
    "privacy": r"\bprivacy\b",
    "terms": r"\bterms\b",
    "disclaimer": r"\bdisclaimer\b",
    "editorial_standards": r"\b(?:editorial (?:standards|policy|guidelines)|publishing principles)\b",
}
ABOUT = re.compile(r"\babout(?: us)?\b", re.I)
CONTACT = re.compile(r"\b(?:contact(?: us)?|get in touch)\b", re.I)
DIRECT_CONTACT = re.compile(
    r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|(?:\+\d[ .-]?)?(?:\(\d{3}\)|\b\d{3})[ .-]\d{3}[ .-]\d{4}\b",
    re.I,
)
POSTAL_ADDRESS = re.compile(
    r"\b\d{1,6}\s+(?:[\w.]+\s+){1,5}(?:st(?:reet)?|ave(?:nue)?|rd|road|blvd|boulevard|lane|drive|way)\b",
    re.I,
)
REVIEW_DATE = re.compile(
    r"\b(?:last\s+)?(?:reviewed|updated|modified)(?:\s+on)?[\s:–-]+(?:\d{4}-\d{2}-\d{2}|"
    r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|(?:\d{1,2}\s+)?"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,4}(?:,?\s+\d{4})?)\b",
    re.I,
)
PRICING = re.compile(
    r"(?:[$€£]\s*\d|\b\d[\d.,]*\s*(?:USD|EUR|GBP)\b|\b(?:free plan|free of charge|request a quote|contact (?:us |sales )?for (?:a quote|pricing))\b)",
    re.I,
)
REFUNDS = re.compile(
    r"\b(?:no refunds?|non[- ]refundable|refund policy|refunds? (?:are|within)|money[- ]back)\b",
    re.I,
)
CANCELLATION = re.compile(
    r"\b(?:cancellation policy|cancel(?:lation)? (?:anytime|any time|within|before|via|through|by|at|is)|no cancellations)\b",
    re.I,
)
OVERLAY = re.compile(r"(?:^|[\s_-])(?:modal|interstitial|pop-?up)(?:$|\s)", re.I)
TIMER = re.compile(r"\bcountdown\b|\b(?:offer|deal|sale) ends in\b", re.I)
SCARCITY = re.compile(
    r"\bonly\s+(?:\d+|one|two|three|four|five)\s+(?:(?:items?|seats?|spots?|units?|copies)\s+)?left\b",
    re.I,
)
CONFIRMSHAMING = re.compile(
    r"\b(?:no(?:,| thanks,?)?\s+i(?:['’]d rather| would rather| do not| don['’]t| want to)|"
    r"i(?:['’]d rather| would rather| want to))\s+(?:pay (?:more|full price)|(?:miss|lose) out|"
    r"waste (?:money|time)|(?:stay|remain)\s+\w+|(?:save|learn|protect)\b)",
    re.I,
)
ACCEPT = re.compile(r"\b(?:accept all|allow all|agree to all)\b", re.I)
DECLINE = re.compile(
    r"\b(?:reject(?: all)?|decline|deny|disagree|do not accept|no thanks|necessary only|only necessary|essential(?: cookies)? only)\b",
    re.I,
)


def _object(**properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_PAGE_INPUT = _object(
    url={"type": "string", "minLength": 1, "maxLength": 2048},
    html={"type": "string", "minLength": 1, "maxLength": 512_000},
    page_type={"type": "string", "enum": list(PAGE_TYPES)},
)
_PAGE_INPUT["required"] = ["url", "html"]
MCP_AUDIT_WEB_CREDIBILITY_INPUT_SCHEMA = _object(
    pages={"type": "array", "items": _PAGE_INPUT, "minItems": 1, "maxItems": 200},
    default_page_type={"type": "string", "enum": list(PAGE_TYPES)},
    crawl_status=CRAWL_STATUS_SCHEMA,
    timeout_seconds={
        "type": "number",
        "minimum": MIN_DEADLINE_S,
        "maximum": MAX_DEADLINE_S,
    },
)
MCP_AUDIT_WEB_CREDIBILITY_INPUT_SCHEMA["required"] = ["pages"]

_STRING = {"type": "string"}
_COUNT = {"type": "integer", "minimum": 0}
_SCORE = {"type": "integer", "minimum": 0, "maximum": 100}
_STRINGS = {"type": "array", "items": _STRING}
_FINDING = _object(
    id=_STRING,
    pillar={"type": "string", "enum": list(PILLARS)},
    severity={"type": "string", "enum": list(PENALTIES)},
    framework_ref=_STRING,
    message=_STRING,
    remediation=_STRING,
)
_PAGE_OUTPUT = _object(
    url=_STRING,
    page_type=_PAGE_INPUT["properties"]["page_type"],
    passed={"type": "boolean"},
    score=_SCORE,
    pillar_scores=_object(**dict.fromkeys(PILLARS, _SCORE)),
    signals=_object(
        about_present={"type": "boolean"},
        contact_section_present={"type": "boolean"},
        contact_pathways=_STRINGS,
        identity_fields=_STRINGS,
        primary_citation_count=_COUNT,
        jsonld_primary_citation_count=_COUNT,
        editorial_fields=_STRINGS,
        review_fields=_STRINGS,
        visible_review_date={"type": "boolean"},
        policy_links=_STRINGS,
        overlay_count=_COUNT,
        broken_link_count=_COUNT,
    ),
    findings={"type": "array", "items": _FINDING},
)
CREDIBILITY_AUDIT_REPORT_SCHEMA = _object(
    schema={"type": "string", "enum": [CREDIBILITY_AUDIT_SCHEMA]},
    ok={"type": "boolean"},
    crawl_status_applied={"type": "boolean"},
    summary=_object(
        total_pages=_COUNT,
        passed_pages=_COUNT,
        failed_pages=_COUNT,
        average_score={"type": "number", "minimum": 0, "maximum": 100},
        findings_by_severity=_object(**dict.fromkeys(PENALTIES, _COUNT)),
    ),
    pages={"type": "array", "items": _PAGE_OUTPUT, "minItems": 1, "maxItems": 200},
)


@dataclass
class _Element:
    tag: str
    attrs: dict[str, str]
    start: int
    end: int
    hidden: bool
    chrome: bool
    label: _Element | None
    jsonld: list[str] | None = None


@dataclass
class _Document(HTMLParser):
    budget: DeadlineBudget
    elements: list[_Element] = field(default_factory=list, init=False)
    stack: list[_Element] = field(default_factory=list, init=False)
    text: list[str] = field(default_factory=list, init=False)
    scripts: list[list[str]] = field(default_factory=list, init=False)
    overlay_count: int = field(default=0, init=False)
    lang: str = field(default="", init=False)

    def __post_init__(self) -> None:
        super().__init__(convert_charrefs=True)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.budget.check("credibility.parse")
        attributes = {key: value or "" for key, value in attrs}
        parent = self.stack[-1] if self.stack else None
        if tag == "html" and not self.lang:
            self.lang = attributes.get("lang", "").strip()
        hidden = (
            bool(parent and parent.hidden)
            or tag in NON_VISIBLE
            or _is_hidden_element(attributes)
        )
        if tag == "dialog" and "open" not in attributes:
            hidden = True
        chrome = bool(parent and parent.chrome) or tag in CHROME
        element = _Element(
            tag,
            attributes,
            len(self.text),
            len(self.text),
            hidden,
            chrome,
            parent.label if parent else None,
        )
        if tag == "label":
            element.label = element
        if (
            tag == "script"
            and attributes.get("type", "").split(";")[0].strip().lower()
            == "application/ld+json"
        ):
            element.jsonld = []
            self.scripts.append(element.jsonld)
        if not (parent and parent.hidden) and (
            tag == "dialog"
            or attributes.get("aria-modal", "").lower() == "true"
            or any(OVERLAY.search(attributes.get(key, "")) for key in ("id", "class"))
        ):
            self.overlay_count += 1
        if not hidden:
            self.elements.append(element)
        if tag not in VOID_HTML_TAGS:
            self.stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID_HTML_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        self.budget.check("credibility.parse")
        if tag in VOID_HTML_TAGS:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                self._close_from(index)
                return

    def handle_data(self, data: str) -> None:
        self.budget.check("credibility.parse")
        element = self.stack[-1] if self.stack else None
        if element and element.jsonld is not None:
            element.jsonld.append(data)
        elif not element or not element.hidden:
            if data.strip():
                self.text.append(data.strip())

    def _close_from(self, index: int) -> None:
        for element in self.stack[index:]:
            element.end = len(self.text)
        del self.stack[index:]

    def close(self) -> None:
        super().close()
        self._close_from(0)

    def text_of(self, element: _Element) -> str:
        return " ".join(
            self.text[element.start : min(element.end, element.start + 32)]
        )[:1024]


def _web_url(raw: str, base: str = "") -> str:
    if not raw.strip():
        return ""
    try:
        url = urljoin(base, raw.strip())
        parts = urlsplit(url)
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and not (parts.username or parts.password)
        ):
            return _canonicalize_crawl_url(url)
    except ValueError:
        pass
    return ""


def _route(raw: str) -> str:
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme and parts.scheme not in {"http", "https"}:
        return ""
    return (
        re.sub(r"[-_/]+", " ", unquote(f"{parts.path} {parts.fragment}"))
        .strip()
        .lower()
    )


def _primary_url(url: str, page_host: str) -> bool:
    host = urlsplit(url).hostname or ""
    if not host or host.removeprefix("www.") == page_host.removeprefix("www."):
        return False
    return (
        host.endswith((".gov", ".edu", ".org", ".gov.uk", ".gov.au", ".gc.ca"))
        or host in PRIMARY_DOMAINS
        or any(host.endswith("." + domain) for domain in PRIMARY_DOMAINS)
    )


def _has_value(value: Any) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and item.strip():
            return True
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def _jsonld_signals(
    doc: _Document, base: str, host: str
) -> tuple[set[str], set[str], set[str], set[str]]:
    identity, editorial, review, citations = set(), set(), set(), set()
    for script in doc.scripts:
        doc.budget.check("credibility.jsonld")
        try:
            pending = [
                decode_json("".join(script).lstrip().lstrip("\ufeff"), "JSON-LD")
            ]
        except (ValueError, RecursionError):
            continue
        while pending:
            doc.budget.check("credibility.jsonld")
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
            elif isinstance(node, dict):
                pending.extend(v for v in node.values() if isinstance(v, (list, dict)))
                types = set(_types(node))
                for applicable, fields, detected in (
                    (IDENTITY_TYPES, IDENTITY_FIELDS, identity),
                    (PUBLISHER_TYPES, EDITORIAL_FIELDS, editorial),
                    (CONTENT_TYPES, REVIEW_FIELDS, review),
                ):
                    if types & applicable:
                        detected.update(
                            key for key in fields if _has_value(node.get(key))
                        )
                for citation in _as_list(node.get("citation")):
                    values = [citation]
                    if isinstance(citation, dict):
                        values = [
                            v
                            for key in ("url", "@id", "sameAs")
                            for v in _as_list(citation.get(key))
                        ]
                    for value in values:
                        url = _web_url(value, base) if isinstance(value, str) else ""
                        if url and _primary_url(url, host):
                            citations.add(url)
    return identity, editorial, review, citations


def _accessible_name(
    element: _Element, doc: _Document, ids: dict[str, _Element], labels: set[str]
) -> bool:
    attrs = element.attrs
    if attrs.get("aria-label", "").strip() or (
        attrs.get("id") and attrs["id"] in labels
    ):
        return True
    if element.label and (
        "for" not in element.label.attrs
        or element.label.attrs["for"] == attrs.get("id")
    ):
        if doc.text_of(element.label):
            return True
    return any(
        ref in ids
        and (doc.text_of(ids[ref]) or ids[ref].attrs.get("aria-label", "").strip())
        for ref in attrs.get("aria-labelledby", "").split()
    )


def _audit_page(
    page: dict[str, Any],
    default: str | None,
    crawl: dict[str, int],
    budget: DeadlineBudget,
) -> dict[str, Any]:
    budget.check("credibility.page")
    doc = _Document(budget)
    doc.feed(page["html"])
    doc.close()
    url = page["url"]
    canonical_url = _web_url(url)
    base = url.strip() if canonical_url else ""
    host = urlsplit(canonical_url).hostname or ""
    page_type = (
        page.get("page_type")
        or default
        or next((kind for kind in _route(url).split() if kind in PAGE_TYPES), "landing")
    )
    text = " ".join(doc.text)
    identity, editorial, review, json_citations = _jsonld_signals(doc, base, host)
    links = [
        el for el in doc.elements if el.tag == "a" and el.attrs.get("href", "").strip()
    ]
    targets = [(el, _web_url(el.attrs["href"], base)) for el in links]
    link_labels = [
        " ".join((_route(el.attrs["href"]), doc.text_of(el))) for el, _ in targets
    ]
    reaches_about = page_type == "about" or any(
        ABOUT.search(label) for label in link_labels
    )
    pathways = set()
    if any(CONTACT.search(label) for label in link_labels):
        pathways.add("contact_page")
    contact_section = False
    for el in doc.elements:
        if el.tag in {"section", "h1", "h2", "h3"}:
            label = _route(el.attrs.get("id", ""))
            if el.tag != "section":
                label += " " + doc.text_of(el)
            reaches_about |= bool(ABOUT.search(label))
            contact_section |= bool(CONTACT.search(label))
    if any(
        el.tag == "form"
        and not re.search(
            r"\b(?:search|login|sign[ -]?in|newsletter|subscribe)\b",
            " ".join(
                el.attrs.get(key, "")
                for key in ("id", "class", "role", "action", "aria-label")
            ),
            re.I,
        )
        for el in doc.elements
    ):
        pathways.add("webform")
    if "contactPoint" in identity:
        pathways.add("structured_contact")
    if DIRECT_CONTACT.search(text) or any(
        re.match(r"^(?:mailto|tel):\S", el.attrs["href"].strip(), re.I) for el in links
    ):
        pathways.add("phone_or_email")
    if (
        "address" in identity
        or POSTAL_ADDRESS.search(text)
        or any(el.tag == "address" and doc.text_of(el) for el in doc.elements)
    ):
        pathways.add("address")
    policies = {
        name
        for name, pattern in POLICY_PATTERNS.items()
        if any(re.search(pattern, label, re.I) for label in link_labels)
    }
    html_citations = {
        target
        for el, target in targets
        if target and not el.chrome and _primary_url(target, host)
    }
    broken = {target for _, target in targets if crawl.get(target, 0) >= 400}
    visible_review = bool(REVIEW_DATE.search(text))
    signals = {
        "about_present": reaches_about,
        "contact_section_present": contact_section,
        "contact_pathways": sorted(pathways),
        "identity_fields": sorted(identity),
        "primary_citation_count": len(html_citations | json_citations),
        "jsonld_primary_citation_count": len(json_citations),
        "editorial_fields": sorted(editorial),
        "review_fields": sorted(review),
        "visible_review_date": visible_review,
        "policy_links": sorted(policies),
        "overlay_count": doc.overlay_count,
        "broken_link_count": len(broken),
    }
    findings: list[dict[str, str]] = []
    _organization_findings(findings, reaches_about, pathways, identity)
    _editorial_findings(findings, page_type, signals)
    _disclosure_findings(findings, page_type, doc, text, link_labels)
    _accessibility_findings(findings, doc, broken)
    scores = dict.fromkeys(PILLARS, 100)
    for item in findings:
        pillar = item["pillar"]
        scores[pillar] = max(0, scores[pillar] - PENALTIES[item["severity"]])
    budget.check("credibility.page.complete")
    return {
        "url": url,
        "page_type": page_type,
        "passed": not findings,
        "score": round(sum(scores.values()) / len(scores)),
        "pillar_scores": scores,
        "signals": signals,
        "findings": findings,
    }


def _finding(findings, pillar, identifier, severity, reference, message, remediation):
    findings.append(
        {
            "id": identifier,
            "pillar": pillar,
            "severity": severity,
            "framework_ref": reference,
            "message": message,
            "remediation": remediation,
        }
    )


def _organization_findings(findings, reaches_about, pathways, identity):
    pillar = "organization_contact"
    if not reaches_about:
        _finding(
            findings,
            pillar,
            "missing_about",
            "medium",
            "Stanford #2 and #4",
            "No visible About link or section was detected.",
            "Identify the publisher and relevant expertise on an About page or section.",
        )
    if not pathways:
        _finding(
            findings,
            pillar,
            "missing_contact",
            "high",
            "Stanford #5",
            "No contact pathway was detected.",
            "Provide a contact page, accessible webform, or public business contact details.",
        )
    if not identity and not pathways.intersection({"webform", "contact_page"}):
        _finding(
            findings,
            pillar,
            "missing_structured_identity_proof",
            "low",
            "Stanford #2 and #4",
            "No sameAs, contactPoint, or address was detected on a publisher or person entity.",
            "Describe a genuine public identifier or contact pathway in publisher JSON-LD when available.",
        )


def _editorial_findings(findings, page_type, signals):
    if page_type in SOURCE_PAGES and not signals["primary_citation_count"]:
        _finding(
            findings,
            "verification_citations",
            "missing_primary_citations",
            "high",
            "Stanford #1, NN/G #4, Trust Project #4",
            "No candidate primary-source URLs were detected in content links or JSON-LD citations.",
            "Place direct links to authoritative source documents alongside the claims they support.",
        )
    pillar = "editorial_policy"
    missing_policies = sorted(POLICY_PATTERNS.keys() - set(signals["policy_links"]))
    if missing_policies:
        _finding(
            findings,
            pillar,
            "missing_policy_links",
            "medium",
            "Trust Project #1 and #8, Google YMYL",
            f"Policy links were absent for {', '.join(missing_policies)}.",
            "Link applicable policies visibly using descriptive labels.",
        )
    if not signals["editorial_fields"]:
        _finding(
            findings,
            pillar,
            "missing_editorial_metadata",
            "low",
            "Trust Project #1 and #8",
            "Publisher JSON-LD exposes no editorial, corrections, feedback, or ethics policy.",
            "Describe published editorial policies on the publisher entity.",
        )
    if page_type in SOURCE_PAGES and not signals["review_fields"]:
        _finding(
            findings,
            pillar,
            "missing_review_metadata",
            "low",
            "Trust Project #3, Google YMYL",
            "Content JSON-LD exposes no reviewer, last review date, or modification date.",
            "Mark up the actual reviewer or substantive review or update date.",
        )
    if page_type in SOURCE_PAGES and not signals["visible_review_date"]:
        _finding(
            findings,
            pillar,
            "missing_visible_review_date",
            "medium",
            "Stanford #8, Google YMYL",
            "No visible review or update date was detected.",
            "Place a dated review or update label next to the affected content.",
        )


def _disclosure_findings(findings, page_type, doc, text, link_labels):
    pillar = "disclosure"
    if doc.overlay_count >= 3:
        _finding(
            findings,
            pillar,
            "overlay_overload",
            "medium",
            "Stanford #9, FTC",
            f"Found {doc.overlay_count} modal, interstitial, or popup markers.",
            "Reduce competing overlays and verify dismissal in a browser.",
        )
    has_timer = TIMER.search(text) or any(
        any("countdown" in key for key in el.attrs)
        or TIMER.search(
            " ".join(el.attrs.get(key, "") for key in ("id", "class", "aria-label"))
        )
        for el in doc.elements
    )
    if has_timer or SCARCITY.search(text):
        _finding(
            findings,
            pillar,
            "urgency_or_scarcity",
            "medium",
            "FTC, Stanford #9",
            "Countdown or limited-availability wording warrants verification.",
            "Confirm availability and expiration against actual inventory or terms and remove misleading cues.",
        )
    controls = [
        f"{doc.text_of(el)} {el.attrs.get('aria-label', '')} {el.attrs.get('value', '') if el.tag == 'input' else ''}"
        for el in doc.elements
        if el.tag in {"button", "a"}
        or el.tag == "input"
        and el.attrs.get("type") in BUTTON_TYPES
    ]
    if any(CONFIRMSHAMING.search(label) for label in controls):
        _finding(
            findings,
            pillar,
            "confirmshaming",
            "high",
            "FTC, Stanford #9",
            "An opt-out control contains pressure wording.",
            "Use clear neutral labels for accepting and declining.",
        )
    if any(ACCEPT.search(label) for label in controls) and not any(
        DECLINE.search(label) and not CONFIRMSHAMING.search(label) for label in controls
    ):
        _finding(
            findings,
            pillar,
            "asymmetric_opt_out",
            "medium",
            "FTC, NN/G #2",
            "An accept-all control has no explicit decline counterpart in supplied HTML.",
            "Offer an equally clear decline action in the same step.",
        )
    if page_type == "pricing":
        for key, present in (
            ("pricing", PRICING.search(text)),
            (
                "refund",
                REFUNDS.search(text)
                or any(
                    re.search(r"\brefunds?\b", label, re.I) for label in link_labels
                ),
            ),
            (
                "cancellation",
                CANCELLATION.search(text)
                or any(
                    re.search(r"\bcancellations?\b", label, re.I)
                    for label in link_labels
                ),
            ),
        ):
            if not present:
                _finding(
                    findings,
                    pillar,
                    f"missing_{key}_disclosure",
                    "medium",
                    "NN/G #2, FTC, Baymard",
                    f"No explicit {key} disclosure was detected on the pricing page.",
                    f"Show {key} terms before users commit, with a clearly labeled policy link when applicable.",
                )


def _accessibility_findings(findings, doc, broken):
    pillar = "error_accessibility"
    if broken:
        _finding(
            findings,
            pillar,
            "broken_links",
            "high",
            "Stanford #10",
            f"{len(broken)} unique link destination(s) returned HTTP 4xx or 5xx in supplied crawl data.",
            "Repair or replace links with verified working destinations.",
        )
    if not doc.lang:
        _finding(
            findings,
            pillar,
            "missing_html_lang",
            "medium",
            "WCAG 2.2 SC 3.1.1",
            "No non-empty document language was detected.",
            "Set the primary language using the html lang attribute.",
        )
    tags = {el.tag for el in doc.elements}
    roles = {el.attrs.get("role", "").strip().lower() for el in doc.elements}
    missing = [
        tag for tag, role in LANDMARKS.items() if tag not in tags and role not in roles
    ]
    if missing:
        _finding(
            findings,
            pillar,
            "missing_landmarks",
            "medium",
            "WCAG 2.2 SC 1.3.1 and 2.4.1",
            f"Missing landmarks for {', '.join(missing)}.",
            "Use semantic main, nav and page footer landmarks or their equivalent roles.",
        )
    images = sum(el.tag == "img" and "alt" not in el.attrs for el in doc.elements)
    if images:
        _finding(
            findings,
            pillar,
            "missing_image_alt",
            "medium",
            "WCAG 2.2 SC 1.1.1",
            f"{images} visible image(s) lack an alt attribute.",
            "Describe meaningful images and use empty alt text for purely decorative images.",
        )
    ids = {el.attrs["id"]: el for el in doc.elements if el.attrs.get("id")}
    labels = {
        el.attrs["for"]
        for el in doc.elements
        if el.tag == "label" and el.attrs.get("for") and doc.text_of(el)
    }
    unlabelled = 0
    for el in doc.elements:
        doc.budget.check("credibility.accessibility")
        if (
            el.tag in CONTROLS
            and el.attrs.get("type", "").strip().lower() not in BUTTON_TYPES
        ):
            unlabelled += not _accessible_name(el, doc, ids, labels)
    if unlabelled:
        _finding(
            findings,
            pillar,
            "unlabelled_form_controls",
            "high",
            "WCAG 2.2 SC 1.3.1 and 4.1.2",
            f"{unlabelled} visible form control(s) lack a resolved label.",
            "Associate each control with a descriptive label, aria-label, or valid aria-labelledby reference.",
        )


def audit_web_credibility_mcp(
    pages: list[dict[str, Any]],
    *,
    default_page_type: str | None = None,
    crawl_status: dict[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Validate a batch and score its pages without fetching any URL."""
    return _run_batch(
        pages,
        default_page_type,
        crawl_status,
        DeadlineBudget.from_seconds(timeout_seconds),
        timeout_seconds,
    )


def _run_batch(
    pages: list[dict[str, Any]],
    default_page_type: str | None,
    crawl_status: dict[str, Any] | None,
    budget: DeadlineBudget,
    timeout_seconds: float,
) -> dict[str, Any]:
    payload = {"pages": pages, "timeout_seconds": timeout_seconds}
    if default_page_type is not None:
        payload["default_page_type"] = default_page_type
    if crawl_status is not None:
        payload["crawl_status"] = crawl_status
    validate_json_schema(payload, MCP_AUDIT_WEB_CREDIBILITY_INPUT_SCHEMA)
    budget.check("credibility.input")
    crawl = _build_crawl_status_index(crawl_status)
    results = [_audit_page(page, default_page_type, crawl, budget) for page in pages]
    severities = Counter(
        item["severity"] for result in results for item in result["findings"]
    )
    passed = sum(result["passed"] for result in results)
    report = {
        "schema": CREDIBILITY_AUDIT_SCHEMA,
        "ok": True,
        "crawl_status_applied": crawl_status is not None,
        "summary": {
            "total_pages": len(results),
            "passed_pages": passed,
            "failed_pages": len(results) - passed,
            "average_score": round(
                sum(result["score"] for result in results) / len(results), 1
            ),
            "findings_by_severity": {
                severity: severities[severity] for severity in PENALTIES
            },
        },
        "pages": results,
    }
    validate_json_schema(report, CREDIBILITY_AUDIT_REPORT_SCHEMA)
    budget.check("credibility.complete")
    return report


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--input", required=True, help="HTML file or JSON batch of pages"
    )
    parser.add_argument(
        "--url", help="URL of the page in an HTML input, used to resolve relative links"
    )
    parser.add_argument(
        "--page-type",
        choices=PAGE_TYPES,
        help="Page type for an HTML input or default for untyped pages",
    )
    parser.add_argument(
        "--crawl-status-json", help="Optional geo-seo-kit.crawl-status.v1 input"
    )
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_DEADLINE_S)
    parser.add_argument(
        "--out", "--json-out", type=Path, help="Optional JSON output path"
    )


def run(args: argparse.Namespace) -> int:
    budget = DeadlineBudget.from_seconds(args.timeout_seconds)
    source = validate_no_linked_ancestors(args.input, role="input")
    crawl_path = (
        validate_no_linked_ancestors(args.crawl_status_json, role="crawl status")
        if args.crawl_status_json
        else None
    )
    if args.out is not None:
        output = validate_no_linked_ancestors(args.out)
        distinct(output, *(p for p in (source, crawl_path) if p is not None))
    raw = source.read_text(encoding="utf-8")
    if source.suffix.lower() in {".html", ".htm"}:
        page = {"url": args.url or source.name, "html": raw}
        if args.page_type is not None:
            page["page_type"] = args.page_type
        pages = [page]
    else:
        if args.url is not None:
            raise ValueError("--url is only supported for HTML input")
        pages = decode_json(raw, "page batch")
        if isinstance(pages, dict) and set(pages) == {"pages"}:
            pages = pages["pages"]
    crawl_status = (
        decode_json(crawl_path.read_text(encoding="utf-8"), "crawl status")
        if crawl_path is not None
        else None
    )
    if crawl_path is not None:
        validate_json_schema(crawl_status, CRAWL_STATUS_SCHEMA)
    budget.check("credibility.read")
    report = _run_batch(
        pages, args.page_type, crawl_status, budget, args.timeout_seconds
    )
    rendered = pretty(report)
    budget.check("credibility.output")
    if args.out is not None:
        publish({output: rendered})
    else:
        print(rendered, end="")
    return 0
