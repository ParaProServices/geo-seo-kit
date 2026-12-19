"""Audit conversion readiness using static HTML and optional saved crawl data.

The parser tracks visible content, form ownership and CTA placement in the
opening DOM. Page-specific rules produce findings without network requests.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import pathlib
import posixpath
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    DeadlineExceededError,
    distinct,
    pretty,
    publish,
    validate_no_linked_ancestors,
)
from .contract_validator import validate_artifact

CRO_AUDIT_SCHEMA = "geo-seo-kit.cro-audit.v1"
CRAWL_STATUS_SCHEMA_ID = "geo-seo-kit.crawl-status.v1"
MCP_CRO_AUDIT_TOOL_NAME = "aeo_audit_conversion_readiness"

__all__ = [
    "CRO_AUDIT_SCHEMA",
    "MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA",
    "audit_html_cro",
    "run_cro_audit_batch",
    "audit_conversion_readiness_mcp",
    "configure",
    "run",
    "DeadlineExceededError",
]

PAGE_TYPE_RULES_VERSION = "1.1.0"
DEFAULT_OPENING_DOM_MAX_CHARS = 1200
DEFAULT_OPENING_DOM_MAX_H2_BEFORE = 2  # Strictly before the 2nd <h2> (0 or 1 seen)
DEFAULT_MAX_FORM_FIELDS = 5

PAGE_TYPES: tuple[str, ...] = ("landing", "pricing", "research", "article", "docs", "coming-soon")

VOID_HTML_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)

CRAWL_STATUS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "schema": {"type": "string", "enum": [CRAWL_STATUS_SCHEMA_ID]},
        "urls": {
            "type": "array",
            "minItems": 0,
            "maxItems": 10_000,
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1, "maxLength": 2048},
                    "status_code": {"type": "integer", "minimum": 100, "maximum": 599},
                    "final_url": {"type": ["string", "null"], "maxLength": 2048},
                },
                "required": ["url", "status_code"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["schema", "urls"],
    "additionalProperties": False,
}

MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pages": {
            "type": "array",
            "minItems": 1,
            "maxItems": 200,
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1, "maxLength": 2048},
                    "html": {"type": "string", "minLength": 1, "maxLength": 512_000},
                    "page_type": {"type": "string", "enum": list(PAGE_TYPES)},
                },
                "required": ["url", "html"],
                "additionalProperties": False,
            },
        },
        "default_page_type": {"type": "string", "enum": list(PAGE_TYPES)},
        "opening_dom_max_chars": {"type": "integer", "minimum": 100, "maximum": 20_000},
        "max_form_fields": {"type": "integer", "minimum": 1, "maximum": 50},
        "crawl_status": CRAWL_STATUS_SCHEMA,
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
    "required": ["pages"],
    "additionalProperties": False,
}


class SchemaValidationError(ValueError):
    """Raised when crawl_status or MCP input violates its strict JSON Schema."""


def validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    """Strict pure-stdlib JSON Schema validator supporting additionalProperties: False."""
    expected_type = schema.get("type")
    if expected_type is not None:
        allowed_types = expected_type if isinstance(expected_type, list) else [expected_type]
        matched = False
        for t in allowed_types:
            if t == "null" and value is None:
                matched = True
            elif t == "boolean" and isinstance(value, bool):
                matched = True
            elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
                matched = True
            elif t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                if not math.isfinite(float(value)):
                    raise SchemaValidationError(f"{path}: non-finite number")
                matched = True
            elif t == "string" and isinstance(value, str):
                matched = True
            elif t == "array" and isinstance(value, list):
                matched = True
            elif t == "object" and isinstance(value, dict):
                matched = True
        if not matched:
            raise SchemaValidationError(f"{path}: expected type {expected_type!r}, got {type(value).__name__}")

    if value is None:
        return

    if "enum" in schema and value not in schema["enum"]:
        raise SchemaValidationError(f"{path}: value {value!r} not in enum {schema['enum']!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            raise SchemaValidationError(f"{path}: string length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            raise SchemaValidationError(f"{path}: string length {len(value)} > maxLength {schema['maxLength']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and float(value) < float(schema["minimum"]):
            raise SchemaValidationError(f"{path}: value {value} < minimum {schema['minimum']}")
        if "maximum" in schema and float(value) > float(schema["maximum"]):
            raise SchemaValidationError(f"{path}: value {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            raise SchemaValidationError(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise SchemaValidationError(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                validate_json_schema(item, item_schema, f"{path}[{idx}]")

    if isinstance(value, dict):
        props = schema.get("properties") or {}
        req = schema.get("required") or []
        for rkey in req:
            if rkey not in value:
                raise SchemaValidationError(f"{path}: missing required property {rkey!r}")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value.keys()) - set(props.keys()))
            if extra:
                raise SchemaValidationError(f"{path}: unexpected additionalProperties {extra}")
        for k, v in value.items():
            if k in props:
                validate_json_schema(v, props[k], f"{path}.{k}")


PAGE_TYPE_RULES: dict[str, dict[str, Any]] = {
    "landing": {
        "description": "Primary product/service landing page",
        "require_opening_dom_cta": True,
        "cta_mode": "primary",
        "require_trust_signal": True,
        "require_pricing_clarity": False,
        "require_source_credibility": False,
        "max_form_fields": DEFAULT_MAX_FORM_FIELDS,
        "forbid_broken_cta_href": True,
        "exemptions": ["pricing_table_optional"],
    },
    "pricing": {
        "description": "Pricing / plans comparison page",
        "require_opening_dom_cta": True,
        "cta_mode": "primary",
        "require_trust_signal": True,
        "require_pricing_clarity": True,
        "require_source_credibility": False,
        "max_form_fields": DEFAULT_MAX_FORM_FIELDS,
        "forbid_broken_cta_href": True,
        "exemptions": ["research_citations_not_required"],
    },
    "research": {
        "description": "Data study, empirical report, or legal/policy research page",
        "require_opening_dom_cta": False,
        "cta_mode": "bridge",
        "require_trust_signal": False,
        "require_pricing_clarity": False,
        "require_source_credibility": True,
        "max_form_fields": DEFAULT_MAX_FORM_FIELDS,
        "forbid_broken_cta_href": True,
        "exemptions": ["opening_dom_sales_cta_exempt", "pricing_table_exempt"],
    },
    "article": {
        "description": "Editorial guide, explainer, or blog article",
        "require_opening_dom_cta": False,
        "cta_mode": "bridge",
        "require_trust_signal": False,
        "require_pricing_clarity": False,
        "require_source_credibility": False,
        "max_form_fields": DEFAULT_MAX_FORM_FIELDS,
        "forbid_broken_cta_href": True,
        "exemptions": ["opening_dom_sales_cta_exempt", "pricing_table_exempt"],
    },
    "docs": {
        "description": "Technical / API / developer documentation page",
        "require_opening_dom_cta": False,
        "cta_mode": "docs_next_step",
        "require_trust_signal": False,
        "require_pricing_clarity": False,
        "require_source_credibility": False,
        "max_form_fields": DEFAULT_MAX_FORM_FIELDS,
        "forbid_broken_cta_href": True,
        "exemptions": ["opening_dom_sales_cta_exempt", "sales_pricing_cta_exempt", "testimonials_exempt"],
    },
    "coming-soon": {
        "description": "Pre-launch / teaser / waitlist page",
        "require_opening_dom_cta": True,
        "cta_mode": "waitlist_or_contact",
        "require_trust_signal": False,
        "require_pricing_clarity": False,
        "require_source_credibility": False,
        "max_form_fields": DEFAULT_MAX_FORM_FIELDS,
        "forbid_broken_cta_href": True,
        "exemptions": ["pricing_cta_exempt", "checkout_flow_exempt", "testimonials_exempt"],
    },
}

DEFAULT_CTA_PATTERNS: dict[str, list[str]] = {
    "primary": [
        r"\b(get\s+started|start\s+(now|free|your|application|trial|building)|sign\s*up|create\s+account)\b",
        r"\b(try\s+(it|now|free|for\s+free)|book\s+a?\s*demo|request\s+a?\s*(demo|consultation)|schedule\s+a?\s*(call|demo|consultation))\b",
        r"\b(buy\s+now|subscribe|choose\s+plan|select\s+plan|pick\s+plan|checkout|upgrade|apply\s+now|begin\s+now)\b",
        r"\b(contact\s+sales|check\s+eligibility|estimate\s+cost|calculate|launch\s+app|open\s+app|download(\s+(the\s+)?(now|guide|checklist|template|kit|pdf|ebook|report))?)\b",
    ],
    "waitlist_or_contact": [
        r"\b(join\s+(the\s+)?waitlist|waitlist|notify\s+me|get\s+notified|early\s+access|request\s+access)\b",
        r"\b(join\s+(the\s+)?beta|reserve\s+(my\s+)?spot|sign\s*up\s+for\s+updates|subscribe\s+for\s+launch)\b",
        r"\b(contact\s+us|get\s+in\s+touch|request\s+invite|pre-?register)\b",
    ],
    "bridge": [
        r"\b(get\s+started|start\s+(your|now|free|application)|try\s+(it|now|free|our)|see\s+pricing|view\s+pricing)\b",
        r"\b(check\s+eligibility|view\s+sample|inspect\s+sample|compare\s+options|explore\s+the\s+tool|use\s+our)\b",
        r"\b(sign\s*up|subscribe|join\s+(the\s+)?(newsletter|waitlist)|book\s+a?\s*demo|request\s+a?\s*(demo|consultation)|contact\s+us|apply\s+now)\b",
        r"\b(download\s+(the\s+)?(guide|checklist|template|kit|pdf)|calculator|interactive\s+explorer)\b",
    ],
    "docs_next_step": [
        r"\b(quickstart|quick\s+start|get\s+api\s+key|create\s+api\s+key|open\s+playground|try\s+in\s+sandbox)\b",
        r"\b(install\s+(sdk|cli|package)|next\s*[:\->]|continue\s+to|run\s+your\s+first|view\s+examples)\b",
        r"\b(github|open\s+issue|contact\s+support|api\s+reference|authentication\s+guide|get\s+started)\b",
    ],
}

BRIDGE_HREF_RE = re.compile(
    r"^(/|https?://[^/]+/)(pricing|start|signup|sign-up|register|apply|app|demo|waitlist|contact|alternatives|resources/sample|calculator|tools?|get-started|checkout|trial)\b",
    re.I,
)
DOCS_HREF_RE = re.compile(
    r"(^(/|https?://[^/]+/)(docs|quickstart|guides?|api|playground|sandbox|sdk|examples?|support|tutorials?)\b|github\.com/)",
    re.I,
)

# Cookie / consent attribute token detector on id/class/name (NEVER bare 'privacy'/'cookie' on CTA labels!)
CONSENT_ATTR_TOKEN_RE = re.compile(
    r"(?:^|[^a-z])(?:cookie-?banner|cookie-?modal|cookie-?notice|cookie-?settings|cookie-?consent|cookie-?preferences|"
    r"consent-?banner|consent-?modal|consent-?notice|consent-?settings|gdpr|"
    r"privacy-?banner|privacy-?modal|privacy-?notice|privacy-?settings)(?:[^a-z]|$)",
    re.I,
)

# Non-conversion form attribute token detector on id/class/name (explicitly NOT bare 'auth' so /auth/signup passes!)
NON_CONVERSION_FORM_TOKEN_RE = re.compile(
    r"(?:^|[^a-z])(?:search|consent|cookie|cookies|login|signin|sign-in|log-in|logout|signout|gdpr)(?:[^a-z]|$)",
    re.I,
)

SEARCH_FORM_TOKEN_RE = re.compile(r"(?:^|[^a-z])search(?:[^a-z]|$)", re.I)

# Part 1: Unconditional destination-path exclusion for nav/auth-login/search/legal/consent targets.
# True segment-prefix wildcard `(?:cookie|consent|privacy|legal|terms)[^/?#]*(?:/|$)` covers both
# hyphenated slugs (`/privacy-policy`) and file extensions (`/privacy.html`, `/terms.pdf`, `/cookie.php`).
# Explicitly does NOT exclude /auth/signup, /auth/sign-up, /auth/register, /signup, /register, /trial, /flights, /docs/auth!
EXCLUDED_DEST_PATH_RE = re.compile(
    r"(?:^|/)(?:"
    r"login|signin|sign-in|log-in|logout|signout|sign-out|log-out"
    r"|forgot-password|reset-password"
    r"|search|site-search"
    r"|(?:cookie|consent|privacy|legal|terms)[^/?#]*"
    r"|auth/(?:login|signin|sign-in|logout|signout|sso|oauth|callback)"
    r"|sso/login"
    r")(?:/|$)",
    re.I,
)

# Punctuation stripped when normalizing utility/auth/search/generic control labels
_CONTROL_PUNCT_RE = re.compile(r"[!.?:,;…→»«]+")

# Part 2a: Exact normalized non-conversion utility/auth/search/consent control labels
EXCLUDED_UTILITY_LABELS: frozenset[str] = frozenset(
    {
        "accept all",
        "accept cookies",
        "accept all cookies",
        "reject",
        "reject all",
        "decline",
        "decline all",
        "decline cookies",
        "only essential",
        "necessary only",
        "essential only",
        "opt out",
        "cookie settings",
        "cookie preferences",
        "manage cookies",
        "manage preferences",
        "save preferences",
        "allow all",
        "deny all",
        "i agree",
        "agree",
        "got it",
        "sign in",
        "signin",
        "log in",
        "login",
        "logout",
        "log out",
        "sign out",
        "signout",
        "my account",
        "iniciar sesión",
        "iniciar sesion",
        "search",
        "search now",
        "search site",
        "search this site",
        "search our site",
        "search docs",
        "site search",
        "quick search",
        "find",
        "find it",
        "find now",
        "filter",
        "filter results",
        "back to top",
        "load more",
        "submit",
        "go",
        "browse",
        "reset",
        "reset form",
        "clear",
        "clear form",
        "close",
        "cancel",
        "dismiss",
        "back",
        "next",
        "previous",
        "prev",
        "ok",
        "okay",
        "yes",
        "no",
        "menu",
        "toggle",
        "home",
        "about",
        "about us",
        "privacy",
        "privacy policy",
        "terms",
        "terms of service",
        "cookie policy",
        "skip to content",
        "read more",
        "continue",
    }
)

# Phrase-scoped consent exclusion (NEVER bare 'privacy', 'cookie', or 'accept'!)
COOKIE_CONSENT_PHRASE_RE = re.compile(
    r"\b(?:"
    r"accept\s+(?:all\s+)?cookies?(?:\s+and\s+continue)?"
    r"|accept\s+all"
    r"|reject\s+(?:all|cookies?)"
    r"|decline\s+(?:all|cookies?)"
    r"|only\s+essential|necessary\s+only|essential\s+only"
    r"|opt[\s-]?out"
    r"|cookie\s+(?:settings|preferences|policy|notice|consent)"
    r"|manage\s+(?:cookies?|preferences)"
    r"|save\s+preferences|allow\s+all|deny\s+all"
    r"|i\s+agree|got\s+it"
    r")\b",
    re.I,
)

# Authentication / account-access phrase detector
AUTH_LABEL_RE = re.compile(
    r"\b(?:"
    r"sign[\s-]?in(?:\s+(?:with|to|now|here|using)\b)?"
    r"|log[\s-]?in(?:\s+(?:with|to|now|here|using)\b)?"
    r"|sign[\s-]?out"
    r"|log[\s-]?out"
    r"|member\s+log[\s-]?in"
    r"|account\s+log[\s-]?in"
    r"|client\s+log[\s-]?in"
    r"|user\s+log[\s-]?in"
    r"|customer\s+log[\s-]?in"
    r"|portal\s+log[\s-]?in"
    r"|forgot\s+(?:your\s+)?password"
    r"|reset\s+(?:your\s+)?password"
    r"|my\s+account"
    r"|iniciar\s+sesi[oó]n"
    r")\b",
    re.I,
)

# Provider SSO continuation labels ("Continue with Google/Apple/GitHub/SSO/Microsoft/Facebook")
AUTH_PROVIDER_CONTINUE_RE = re.compile(
    r"\bcontinue\s+with\s+(?:google|apple|github|microsoft|sso|okta|saml|email|facebook|linkedin)\b",
    re.I,
)

# Anchored search/filter/nav utility phrases (anchored so "Try Site Search free" is NOT excluded!)
SEARCH_UTILITY_PHRASE_RE = re.compile(
    r"^(?:"
    r"search(?:\s+(?:now|site|this\s+site|our\s+site|docs|documentation|articles|blog|catalog|products|help|knowledge\s+base|here|for|all))?"
    r"|(?:site|quick|instant|global|docs|full[\s-]?text)\s+search"
    r"|find(?:\s+(?:it|now))?"
    r"|filter(?:\s+results)?"
    r"|back\s+to\s+top"
    r"|load\s+more"
    r"|browse(?:\s+all)?"
    r")$",
    re.I,
)

# Part 2b: Explicit positive conversion-intent pattern for candidate CTAs
POSITIVE_CONVERSION_INTENT_RE = re.compile(
    r"\b(?:"
    r"start\s+(?:now|free|for\s+free|your|my|a\s+|application|trial|building|today|here|using|with)"
    r"|get\s+started|get\s+your"
    r"|try|book|schedule|request"
    r"|sign[\s-]?up|create\s+account|register|pre-?register"
    r"|subscribe|join|buy|purchase|order|upgrade|download|claim|apply"
    r"|contact|talk\s+to|demo|trial|quote|pricing|plans?|free"
    r"|audit|assessment|consultation|enroll|waitlist|notify\s+me|get\s+notified|early\s+access"
    r"|checkout|add\s+to\s+cart|choose\s+plan|select\s+plan|pick\s+plan"
    r"|check\s+eligibility|estimate\s+cost|calculate|calculator"
    r")\b",
    re.I,
)


# Leading "Sign in to <conversion CTA>" / "Log in to <conversion CTA>" prefix on non-login targets
_SIGNIN_TO_PREFIX_RE = re.compile(r"^(?:sign[\s-]?in|log[\s-]?in)\s+to\s+", re.I)

# Vertical inventory-search CTAs ("Search flights", "Search hotels", etc.) on non-/search destinations,
# explicitly excluding generic/site/docs/help/articles/blog/now search utility controls.
VERTICAL_SEARCH_CTA_RE = re.compile(
    r"^search\s+(?!(?:now|site|this\s+site|our\s+site|docs|documentation|help|articles|blog|catalog|products|knowledge\s+base|here|for|all)\b)[a-z][a-z0-9\s-]{1,40}$",
    re.I,
)


def _normalize_control_label(text: str) -> str:
    stripped = _CONTROL_PUNCT_RE.sub(" ", (text or "").lower())
    return " ".join(stripped.split())


_SEARCH_PLACEHOLDER_RE = re.compile(r"^\s*search\b", re.I)


def _is_structural_search_form(form_role: str, elem_id: str, elem_class: str, elem_name: str) -> bool:
    """Detect structural search forms ONLY from role/id/class/name (never URL action or query params)."""
    if (form_role or "").strip().lower() == "search":
        return True
    form_meta_blob = f"{elem_id} {elem_class} {elem_name}"
    return bool(SEARCH_FORM_TOKEN_RE.search(form_meta_blob))


def _is_structural_search_input(amap: dict[str, str]) -> bool:
    """Detect structural search inputs: type='search', name='q', or search-prefixed placeholder."""
    itype = (amap.get("type") or "text").strip().lower()
    if itype == "search":
        return True
    if itype in ("text", ""):
        name_low = (amap.get("name") or "").strip().lower()
        if name_low == "q":
            return True
        placeholder = (amap.get("placeholder") or "").strip()
        if placeholder and _SEARCH_PLACEHOLDER_RE.match(placeholder):
            return True
    return False


def _is_excluded_destination_path(target: str | None) -> bool:
    """Part 1: Unconditional destination-path exclusion for login/search/cookie*/consent*/privacy*/legal*/terms*.

    Inspects ONLY `urllib.parse.urlsplit(raw).path`, preserving legitimate acquisition query parameters
    such as `?utm_source=search` or `?ref=search`.
    Decodes up to 2 passes of percent-encoding (`urllib.parse.unquote`) and normalizes dot-segments
    (`posixpath.normpath`) so `/%6Cogin`, `/%256Cogin`, and `/signup/../login` are excluded.
    """
    if not target:
        return False
    raw = target.strip()
    if not raw or raw.startswith(("#", "javascript:", "mailto:", "tel:")):
        return False
    parsed = urlsplit(raw)
    path = parsed.path or ""
    if not path:
        return False
    decoded = path
    for _ in range(2):
        unq = unquote(decoded)
        if unq == decoded:
            break
        decoded = unq
    # Remove matrix parameters before resolving dot segments, including "..;id=1".
    decoded = "/".join(part.partition(";")[0] for part in decoded.replace("\\", "/").split("/"))
    had_leading_slash = decoded.startswith("/")
    norm_path = posixpath.normpath(decoded)
    if had_leading_slash and not norm_path.startswith("/"):
        norm_path = "/" + norm_path
    if norm_path.startswith("//"):
        norm_path = "/" + norm_path.lstrip("/")
    return bool(EXCLUDED_DEST_PATH_RE.search(norm_path))


def _is_excluded_cta_text(text: str) -> bool:
    """Return True if label matches phrase-scoped consent, auth, search, or utility exclusions."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return False
    norm = _normalize_control_label(cleaned)
    if norm in EXCLUDED_UTILITY_LABELS:
        return True
    if COOKIE_CONSENT_PHRASE_RE.search(cleaned):
        return True
    if AUTH_LABEL_RE.search(cleaned):
        # Allow explicit conversion-intent phrases prefixed by "Sign in to ..." / "Log in to ..."
        # (e.g. "Sign in to start free trial" on /trial); login destinations are already rejected in Part 1.
        if _SIGNIN_TO_PREFIX_RE.match(cleaned):
            remainder = _SIGNIN_TO_PREFIX_RE.sub("", cleaned, count=1).strip()
            if (
                remainder
                and POSITIVE_CONVERSION_INTENT_RE.search(remainder)
                and not AUTH_LABEL_RE.search(remainder)
                and not COOKIE_CONSENT_PHRASE_RE.search(remainder)
            ):
                pass
            else:
                return True
        else:
            return True
    if AUTH_PROVIDER_CONTINUE_RE.search(cleaned):
        return True
    if SEARCH_UTILITY_PHRASE_RE.search(norm):
        return True
    return False


def _is_excluded_cta_item(item: "_CTAItem", forms_by_idx: dict[int, "_FormInfo"]) -> bool:
    """Return True if CTA item is excluded by destination path, consent context, non-conversion form, or utility phrase."""
    if item.tag == "button" and item.button_type == "reset":
        return True
    if item.in_consent_context:
        return True
    is_submit_control = item.tag in ("input[submit]", "input[image]") or (
        item.tag == "button" and item.button_type in ("", "submit")
    )
    # HTML5 form-ownership rule: <input type="submit"|"image"> without a form owner, or a submit <button>
    # with an explicit `form="..."` attribute whose target id does not resolve to a <form>, cannot submit.
    if item.tag in ("input[submit]", "input[image]") and (not item.in_form or item.form_index is None):
        return True
    if is_submit_control and item.has_form_attr and (not item.in_form or item.form_index is None):
        return True
    form: _FormInfo | None = None
    if item.in_form and item.form_index is not None:
        form = forms_by_idx.get(item.form_index)
        if form is None and (item.tag in ("input[submit]", "input[image]") or item.has_form_attr):
            return True
        if form:
            if form.is_search_form or form.is_structural_non_conversion_form:
                return True
            if is_submit_control:
                effective_dest = (item.formaction or "").strip() or (form.action or "").strip()
                if _is_excluded_destination_path(effective_dest):
                    return True
            else:
                if form.is_non_conversion_form or _is_excluded_destination_path(form.action):
                    return True
    if is_submit_control and item.formaction and _is_excluded_destination_path(item.formaction):
        return True
    if _is_excluded_destination_path(item.href):
        return True
    if _is_excluded_cta_text(item.text):
        return True
    if item.aria_label and _is_excluded_cta_text(item.aria_label):
        return True
    for attr_val in (item.elem_id, item.elem_class, item.elem_name):
        if attr_val and CONSENT_ATTR_TOKEN_RE.search(attr_val):
            return True
    return False

TRUST_SIGNAL_RE = re.compile(
    r"\b(verified|testimonial|customers?\s+say|trusted\s+by|rated\s+\d|★|soc\s*2|hipaa|gdpr|encrypted|end-to-end|"
    r"confidential|zero-pii|attorney-reviewed|money-back|refund\s+guarantee|guarantee|no\s+credit\s+card|"
    r"cancel\s+anytime|no\s+hidden\s+fees|transparent\s+pricing|one-time\s+fee|free\s+trial|security\s+audited|"
    r"case\s+study|backed\s+by)\b",
    re.I,
)

PRICING_CLARITY_RE = re.compile(
    r"(\$\s?\d+|\b\d+\s*/\s*(mo|month|yr|year)\b|\bone-time\b|\bfree\s+tier\b|\bfree\s+plan\b|\bper\s+month\b|\bper\s+application\b|\benterprise\s+pricing\b)",
    re.I,
)

SOURCE_CREDIBILITY_RE = re.compile(
    r"\b(methodology|sources?|references?|footnotes?|dataset|bureau\s+of\s+justice\s+statistics|bjs|odoc|"
    r"department\s+of\s+corrections|census|doi:|o\.s\.\s*§|statute|oac\s+\d+|peer-reviewed|citations?|appendix)\b",
    re.I,
)

BROKEN_HREF_EXACT = frozenset({"", "#", "#todo", "#placeholder", "javascript:void(0)", "javascript:void(0);", "javascript:;"})


def _is_broken_href(href: str | None) -> bool:
    if href is None:
        return True
    cleaned = href.strip().lower()
    if cleaned in BROKEN_HREF_EXACT:
        return True
    if cleaned.startswith("javascript:"):
        return True
    return False


def _has_hidden_inline_style(style_attr: str) -> bool:
    """Return True if inline CSS style sets display:none or visibility:hidden/collapse (any case/whitespace/!important)."""
    if not style_attr:
        return False
    cleaned_style = re.sub(r"/\*.*?\*/", "", style_attr, flags=re.S)
    for decl in cleaned_style.split(";"):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop_clean = prop.strip().lower()
        val_clean = re.sub(r"\s*!\s*important\s*$", "", val.strip(), flags=re.I).strip().lower()
        if prop_clean == "display" and val_clean == "none":
            return True
        if prop_clean == "visibility" and val_clean in ("hidden", "collapse"):
            return True
    return False


def _is_hidden_element(amap: dict[str, str]) -> bool:
    """Return True if element carries hidden, aria-hidden='true', or display:none/visibility:hidden."""
    if "hidden" in amap:
        return True
    if amap.get("aria-hidden", "").strip().lower() == "true":
        return True
    if _has_hidden_inline_style(amap.get("style", "")):
        return True
    return False


def _is_disabled_element(amap: dict[str, str]) -> bool:
    """Return True if element carries disabled, inert, or aria-disabled='true'."""
    if "disabled" in amap or "inert" in amap:
        return True
    if amap.get("aria-disabled", "").strip().lower() == "true":
        return True
    return False


def _canonicalize_crawl_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    sp = urlsplit(u)
    orig_scheme = (sp.scheme or "https").lower()
    host = (sp.hostname or "").lower()
    port = sp.port
    if (orig_scheme == "https" and port == 443) or (orig_scheme == "http" and port == 80):
        port = None
    scheme = "https" if orig_scheme == "http" else orig_scheme
    netloc = f"{host}:{port}" if port else host
    path = re.sub(r"/{2,}", "/", sp.path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, sp.query, ""))


def _build_crawl_status_index(crawl_status: dict[str, Any] | None) -> dict[str, int]:
    if crawl_status is None:
        return {}
    validate_json_schema(crawl_status, CRAWL_STATUS_SCHEMA, "$crawl_status")
    idx: dict[str, int] = {}
    for row in crawl_status["urls"]:
        canon = _canonicalize_crawl_url(row["url"])
        if canon:
            idx[canon] = int(row["status_code"])
    return idx


@dataclass
class _CTAItem:
    tag: str
    text: str
    href: str | None
    role: str
    data_cta: str | None
    char_offset: int
    h2_count_before: int
    in_form: bool
    form_index: int | None
    button_type: str = ""
    broken_href: bool = False
    aria_label: str = ""
    elem_id: str = ""
    elem_class: str = ""
    elem_name: str = ""
    in_consent_context: bool = False
    formaction: str | None = None
    has_form_attr: bool = False
    form_attr: str | None = None


@dataclass
class _FormInfo:
    index: int
    action: str
    role: str
    char_offset: int
    h2_count_before: int
    visible_input_count: int = 0
    input_types: list[str] = field(default_factory=list)
    submit_texts: list[str] = field(default_factory=list)
    is_search_form: bool = False
    is_non_conversion_form: bool = False
    is_structural_non_conversion_form: bool = False
    elem_id: str = ""


_WS_RUN_RE = re.compile(r"\s+")

BLOCK_BOUNDARY_TAGS = frozenset(
    {
        "p",
        "div",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "ul",
        "ol",
        "section",
        "article",
        "main",
        "blockquote",
        "tr",
        "td",
        "th",
        "br",
        "hr",
        "pre",
        "dt",
        "dd",
        "figcaption",
        "address",
        "form",
        "table",
        "fieldset",
        "dl",
        "figure",
        "details",
        "summary",
        "dialog",
        "body",
        "header",
        "footer",
        "nav",
        "aside",
    }
)

_P_AUTO_CLOSE_TRIGGERS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "details",
        "dialog",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hgroup",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    }
)
_P_AUTO_CLOSE_BARRIERS = frozenset({"table", "td", "th", "caption", "template", "button", "object", "body", "main"})
_LI_BARRIERS = frozenset({"ul", "ol", "menu", "table", "template"})
_DT_DD_BARRIERS = frozenset({"dl", "table", "template"})
_CELL_BARRIERS = frozenset({"tr", "table", "thead", "tbody", "tfoot", "template"})
_TR_BARRIERS = frozenset({"table", "thead", "tbody", "tfoot", "template"})

_F_IGNORED = 1 << 0
_F_CHROME = 1 << 1
_F_HIDDEN = 1 << 2
_F_DISABLED = 1 << 3
_F_MAIN = 1 << 4
_F_HEAD = 1 << 5
_F_BODY = 1 << 6
_F_CONSENT = 1 << 7
_F_SVG = 1 << 8
_F_WAS_IGNORED = 1 << 9
_F_FORM = 1 << 10
_F_INTERACTIVE = 1 << 11
_F_DOC_FORM = 1 << 12

_CONSENT_CONTAINER_TAGS = frozenset({"div", "section", "aside", "dialog", "form", "article"})


class _ScopeAccumulator:
    """O(1)-per-chunk visible text & signal accumulator with inline vs block whitespace normalization."""

    __slots__ = (
        "text_parts",
        "visible_chars",
        "pending_space",
        "has_any_text",
        "h2_count",
        "has_cite_or_table",
        "has_trust_attr",
        "excluded_unusable_cta_count",
        "ctas",
        "forms",
    )

    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.visible_chars: int = 0
        self.pending_space: bool = False
        self.has_any_text: bool = False
        self.h2_count: int = 0
        self.has_cite_or_table: bool = False
        self.has_trust_attr: bool = False
        self.excluded_unusable_cta_count: int = 0
        self.ctas: list[_CTAItem] = []
        self.forms: list[_FormInfo] = []

    def on_block_boundary(self) -> None:
        if self.has_any_text:
            self.pending_space = True

    def add_data(self, data: str) -> None:
        if not data:
            return
        collapsed = _WS_RUN_RE.sub(" ", data)
        if collapsed == " ":
            if self.has_any_text:
                self.pending_space = True
            return
        leading_ws = collapsed.startswith(" ")
        trailing_ws = collapsed.endswith(" ")
        core = collapsed.strip()
        if not core:
            return
        if self.has_any_text and (self.pending_space or leading_ws):
            self.text_parts.append(" ")
            self.visible_chars += 1
        self.text_parts.append(core)
        self.visible_chars += len(core)
        self.has_any_text = True
        self.pending_space = trailing_ws

    def full_text(self) -> str:
        return "".join(self.text_parts)


def _element_flags(
    elem_ignored,
    elem_chrome,
    elem_hidden,
    elem_disabled,
    elem_main,
    elem_head,
    elem_body,
    elem_consent,
    t,
):
    base_flags = 0
    if elem_ignored:
        base_flags |= _F_IGNORED
    if elem_chrome:
        base_flags |= _F_CHROME
    if elem_hidden:
        base_flags |= _F_HIDDEN
    if elem_disabled:
        base_flags |= _F_DISABLED
    if elem_main:
        base_flags |= _F_MAIN
    if elem_head:
        base_flags |= _F_HEAD
    if elem_body:
        base_flags |= _F_BODY
    if elem_consent:
        base_flags |= _F_CONSENT
    if t == "svg":
        base_flags |= _F_SVG
    return base_flags


class _StaticDOMExtractor(HTMLParser):
    """Provably O(N) amortized static-HTML extractor with parser-tracked <main>,
    strict <head>/<title> exclusion, inline vs block whitespace normalization,
    HTML5 optional end-tag auto-closing, and cooperative in-parse DeadlineBudget checks.
    """

    IGNORED_TEXT_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "textarea", "iframe", "title"})
    CHROME_TAGS = frozenset({"header", "nav", "footer", "aside"})
    NON_USER_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image"})
    DEADLINE_CHECK_STRIDE = 128

    def __init__(self, *, budget: DeadlineBudget | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self._budget = budget
        self._event_counter = 0

        # Compact stack of (tag, bitmask_flags)
        self._tag_stack: list[tuple[str, int]] = []
        self._tag_counts: dict[str, int] = {}

        # O(1) integer depth counters
        self.ignored_depth = 0
        self.chrome_depth = 0
        self.hidden_depth = 0
        self.disabled_depth = 0
        self.main_depth = 0
        self.head_depth = 0
        self.body_depth = 0
        self.consent_depth = 0
        self._svg_depth = 0

        self.has_real_main = False
        self.has_seen_body = False

        # O(1) barrier-scoped optional end-tag stacks
        self._p_scope: list[int] = [0]
        self._li_scope: list[int] = [0]
        self._dtdd_scope: list[int] = [0]
        self._cell_scope: list[int] = [0]
        self._tr_scope: list[int] = [0]

        # Dual accumulators in a single O(N) pass: select _main_state iff has_real_main
        self._body_state = _ScopeAccumulator()
        self._main_state = _ScopeAccumulator()

        # Stacks of active forms (tuple of (body_form, main_form)) and interactive controls
        self._form_stack: list[tuple[_FormInfo | None, _FormInfo | None]] = []
        self._interactive_stack: list[dict[str, Any]] = []

        # Document-wide HTML5 form ID registry (first element in tree order with given id wins)
        self._seen_doc_ids: set[str] = set()
        self.doc_forms_by_id: dict[str, _FormInfo] = {}
        self._doc_form_stack: list[_FormInfo] = []
        self._doc_form_peers: dict[int, list[_FormInfo]] = {}
        self._external_inputs: list[tuple[str, str, bool]] = []

    def _tick_budget(self) -> None:
        self._event_counter += 1
        if self._budget is not None and (
            self._event_counter == 1 or (self._event_counter & (self.DEADLINE_CHECK_STRIDE - 1)) == 0
        ):
            self._budget.check("audit_html_cro.parse")

    def _in_body_visible(self) -> bool:
        if self.head_depth > 0 or self.ignored_depth > 0 or self.chrome_depth > 0 or self.hidden_depth > 0:
            return False
        if self.body_depth > 0:
            return True
        # Bare HTML fragments without explicit <body>/<head>
        return not self.has_seen_body

    def _in_main_visible(self) -> bool:
        return (
            self.main_depth > 0
            and self.head_depth == 0
            and self.ignored_depth == 0
            and self.chrome_depth == 0
            and self.hidden_depth == 0
        )

    def _active_scopes(self) -> tuple[_ScopeAccumulator, ...]:
        in_b = self._in_body_visible()
        in_m = self._in_main_visible()
        if in_b and in_m:
            return (self._body_state, self._main_state)
        if in_b:
            return (self._body_state,)
        if in_m:
            return (self._main_state,)
        return ()

    def _push_frame(self, tag: str, flags: int) -> None:
        self._tag_stack.append((tag, flags))
        self._tag_counts[tag] = self._tag_counts.get(tag, 0) + 1

        if flags & _F_IGNORED:
            self.ignored_depth += 1
        if flags & _F_CHROME:
            self.chrome_depth += 1
        if flags & _F_HIDDEN:
            self.hidden_depth += 1
        if flags & _F_DISABLED:
            self.disabled_depth += 1
        if flags & _F_MAIN:
            self.main_depth += 1
        if flags & _F_HEAD:
            self.head_depth += 1
        if flags & _F_BODY:
            self.body_depth += 1
        if flags & _F_CONSENT:
            self.consent_depth += 1
        if flags & _F_SVG:
            self._svg_depth += 1

        # Update O(1) barrier-scoped optional end-tag counters
        if tag == "p":
            self._p_scope[-1] += 1
        if tag in _P_AUTO_CLOSE_BARRIERS:
            self._p_scope.append(0)
        if tag == "li":
            self._li_scope[-1] += 1
        if tag in _LI_BARRIERS:
            self._li_scope.append(0)
        if tag in ("dt", "dd"):
            self._dtdd_scope[-1] += 1
        if tag in _DT_DD_BARRIERS:
            self._dtdd_scope.append(0)
        if tag in ("td", "th"):
            self._cell_scope[-1] += 1
        if tag in _CELL_BARRIERS:
            self._cell_scope.append(0)
        if tag == "tr":
            self._tr_scope[-1] += 1
        if tag in _TR_BARRIERS:
            self._tr_scope.append(0)

    def _finalize_interactive(self, item: dict[str, Any]) -> None:
        raw_text = "".join(item["text_parts"])
        text = " ".join(raw_text.split()) or item["aria_label"]
        broken = _is_broken_href(item["href"]) if item["tag"] == "a" else False
        is_submit_button = item["tag"] == "button" and item["type"] in ("", "submit")
        raw_formaction = (item.get("formaction") or "").strip() or None
        has_form_attr = bool(item.get("has_form_attr"))
        form_attr = item.get("form_attr")

        if item["started_in_body"]:
            body_form = item["body_form"]
            if not has_form_attr and body_form is not None and is_submit_button and text:
                body_form.submit_texts.append(text)
            if is_submit_button:
                effective_href = (
                    raw_formaction
                    or ("" if has_form_attr else ((body_form.action or "").strip() if body_form is not None else ""))
                    or None
                )
            else:
                effective_href = item["href"]
            self._body_state.ctas.append(
                _CTAItem(
                    tag=item["tag"],
                    text=text,
                    href=effective_href,
                    role=item["role"],
                    data_cta=item["data_cta"],
                    char_offset=item["body_offset"],
                    h2_count_before=item["body_h2"],
                    in_form=body_form is not None,
                    form_index=body_form.index if body_form is not None else None,
                    button_type=item["type"],
                    broken_href=broken,
                    aria_label=item["aria_label"],
                    elem_id=item["elem_id"],
                    elem_class=item["elem_class"],
                    elem_name=item["elem_name"],
                    in_consent_context=item["in_consent_context"],
                    formaction=raw_formaction if is_submit_button else None,
                    has_form_attr=has_form_attr,
                    form_attr=form_attr,
                )
            )
        if item["started_in_main"]:
            main_form = item["main_form"]
            if not has_form_attr and main_form is not None and is_submit_button and text:
                main_form.submit_texts.append(text)
            if is_submit_button:
                effective_href = (
                    raw_formaction
                    or ("" if has_form_attr else ((main_form.action or "").strip() if main_form is not None else ""))
                    or None
                )
            else:
                effective_href = item["href"]
            self._main_state.ctas.append(
                _CTAItem(
                    tag=item["tag"],
                    text=text,
                    href=effective_href,
                    role=item["role"],
                    data_cta=item["data_cta"],
                    char_offset=item["main_offset"],
                    h2_count_before=item["main_h2"],
                    in_form=main_form is not None,
                    form_index=main_form.index if main_form is not None else None,
                    button_type=item["type"],
                    broken_href=broken,
                    aria_label=item["aria_label"],
                    elem_id=item["elem_id"],
                    elem_class=item["elem_class"],
                    elem_name=item["elem_name"],
                    in_consent_context=item["in_consent_context"],
                    formaction=raw_formaction if is_submit_button else None,
                    has_form_attr=has_form_attr,
                    form_attr=form_attr,
                )
            )

    def _finalize_form_pair(self, pair: tuple[_FormInfo | None, _FormInfo | None]) -> None:
        for finfo in pair:
            if finfo is not None and finfo.visible_input_count == 1 and finfo.input_types == ["search"]:
                finfo.is_search_form = True
                finfo.is_non_conversion_form = True
                finfo.is_structural_non_conversion_form = True

    def _pop_one_frame(self) -> tuple[str, int]:
        ftag, flags = self._tag_stack.pop()
        cnt = self._tag_counts.get(ftag, 0)
        if cnt <= 1:
            self._tag_counts.pop(ftag, None)
        else:
            self._tag_counts[ftag] = cnt - 1

        # Exact mirror of barrier-scoped optional end-tag updates
        if ftag in _TR_BARRIERS:
            self._tr_scope.pop()
        if ftag == "tr":
            self._tr_scope[-1] -= 1
        if ftag in _CELL_BARRIERS:
            self._cell_scope.pop()
        if ftag in ("td", "th"):
            self._cell_scope[-1] -= 1
        if ftag in _DT_DD_BARRIERS:
            self._dtdd_scope.pop()
        if ftag in ("dt", "dd"):
            self._dtdd_scope[-1] -= 1
        if ftag in _LI_BARRIERS:
            self._li_scope.pop()
        if ftag == "li":
            self._li_scope[-1] -= 1
        if ftag in _P_AUTO_CLOSE_BARRIERS:
            self._p_scope.pop()
        if ftag == "p":
            self._p_scope[-1] -= 1

        if flags & _F_INTERACTIVE and self._interactive_stack:
            self._finalize_interactive(self._interactive_stack.pop())
        if flags & _F_FORM and self._form_stack:
            self._finalize_form_pair(self._form_stack.pop())
        if flags & _F_DOC_FORM and self._doc_form_stack:
            df = self._doc_form_stack.pop()
            if df.visible_input_count == 1 and df.input_types == ["search"]:
                df.is_search_form = True
                df.is_non_conversion_form = True
                df.is_structural_non_conversion_form = True

        if flags & _F_IGNORED and self.ignored_depth > 0:
            self.ignored_depth -= 1
        if flags & _F_CHROME and self.chrome_depth > 0:
            self.chrome_depth -= 1
        if flags & _F_HIDDEN and self.hidden_depth > 0:
            self.hidden_depth -= 1
        if flags & _F_DISABLED and self.disabled_depth > 0:
            self.disabled_depth -= 1
        if flags & _F_MAIN and self.main_depth > 0:
            self.main_depth -= 1
        if flags & _F_HEAD and self.head_depth > 0:
            self.head_depth -= 1
        if flags & _F_BODY and self.body_depth > 0:
            self.body_depth -= 1
        if flags & _F_CONSENT and self.consent_depth > 0:
            self.consent_depth -= 1
        if flags & _F_SVG and self._svg_depth > 0:
            self._svg_depth -= 1
        return ftag, flags

    def _pop_frame_to(self, target_tag: str) -> None:
        # O(1) guard: if target_tag is not currently open on stack, do ZERO scanning!
        if self._tag_counts.get(target_tag, 0) <= 0:
            return
        while self._tag_stack:
            ftag, _ = self._pop_one_frame()
            if ftag == target_tag:
                return

    def _pop_until_any(self, targets: frozenset[str]) -> None:
        while self._tag_stack:
            ftag, _ = self._pop_one_frame()
            if ftag in targets:
                return

    def _auto_close_optional_tags(self, tag: str) -> None:
        """O(1) amortized HTML5 optional end-tag auto-closing using barrier-scoped depth stacks."""
        if tag == "li" and self._li_scope[-1] > 0:
            self._pop_until_any(frozenset({"li"}))
        elif tag in ("dt", "dd") and self._dtdd_scope[-1] > 0:
            self._pop_until_any(frozenset({"dt", "dd"}))
        elif tag in ("td", "th") and self._cell_scope[-1] > 0:
            self._pop_until_any(frozenset({"td", "th"}))
        elif tag == "tr" and self._tr_scope[-1] > 0:
            self._pop_until_any(frozenset({"tr"}))
        if tag in _P_AUTO_CLOSE_TRIGGERS and self._p_scope[-1] > 0:
            self._pop_until_any(frozenset({"p"}))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        # In HTML5, trailing '/>' only self-closes void HTML tags and foreign (SVG) tags.
        # Non-void HTML elements like <div hidden/> remain open start tags until explicitly closed.
        if t in VOID_HTML_TAGS or t == "svg" or self._svg_depth > 0:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)
        else:
            self.handle_starttag(tag, attrs)

    def _start_interactive(
        self,
        amap,
        t,
        base_flags,
        elem_aria_label,
        elem_id,
        elem_class,
        elem_name,
        in_b,
        in_m,
    ):
        btype = amap.get("type", "").strip().lower() if t == "button" else ""
        if t == "button" and btype == "reset":
            self._push_frame(t, base_flags)
            return
        bf_cur, mf_cur = self._form_stack[-1] if self._form_stack else (None, None)
        btn_has_form_attr = t == "button" and ("form" in amap)
        btn_form_attr = amap.get("form", "") if btn_has_form_attr else None
        self._interactive_stack.append(
            {
                "tag": t,
                "href": amap.get("href") if "href" in amap else None,
                "formaction": (amap.get("formaction") or "").strip() if (t == "button" and "formaction" in amap) else None,
                "has_form_attr": btn_has_form_attr,
                "form_attr": btn_form_attr,
                "role": amap.get("role", "").strip().lower(),
                "data_cta": amap.get("data-cta") if "data-cta" in amap else None,
                "aria_label": elem_aria_label,
                "elem_id": elem_id,
                "elem_class": elem_class,
                "elem_name": elem_name,
                "in_consent_context": self.consent_depth > 0,
                "type": btype,
                "started_in_body": in_b,
                "body_offset": self._body_state.visible_chars,
                "body_h2": self._body_state.h2_count,
                "body_form": bf_cur,
                "started_in_main": in_m,
                "main_offset": self._main_state.visible_chars,
                "main_h2": self._main_state.h2_count,
                "main_form": mf_cur,
                "text_parts": [],
            }
        )
        self._push_frame(t, base_flags | _F_INTERACTIVE)

    def _start_select(self, amap, t, in_b, in_m, base_flags):
        has_form_attr = "form" in amap
        form_attr = amap.get("form", "") if has_form_attr else None
        if has_form_attr:
            if form_attr:
                self._external_inputs.append((form_attr, t, True))
        elif self._form_stack:
            bf, mf = self._form_stack[-1]
            if in_b and bf is not None:
                bf.visible_input_count += 1
                bf.input_types.append(t)
            if in_m and mf is not None:
                mf.visible_input_count += 1
                mf.input_types.append(t)
            if self._doc_form_stack:
                self._doc_form_stack[-1].visible_input_count += 1
                self._doc_form_stack[-1].input_types.append(t)
        self._push_frame(t, base_flags)

    def _start_input(self, amap, elem_aria_label, in_b, elem_id, elem_class, elem_name, in_m):
        bf, mf = self._form_stack[-1] if self._form_stack else (None, None)
        has_form_attr = "form" in amap
        form_attr = amap.get("form", "") if has_form_attr else None
        itype = (amap.get("type") or "text").strip().lower()
        if itype in ("submit", "image"):
            if self._form_stack or has_form_attr:
                raw_formaction = (amap.get("formaction") or "").strip() or None
                if itype == "submit":
                    label = (amap.get("value") or elem_aria_label or "Submit").strip()
                    cta_tag = "input[submit]"
                else:
                    label = (amap.get("alt") or elem_aria_label or amap.get("value") or "").strip()
                    cta_tag = "input[image]"
                in_consent = self.consent_depth > 0
                if itype == "submit" or label or ("data-cta" in amap):
                    if in_b and (bf is not None or has_form_attr):
                        if not has_form_attr and bf is not None and label:
                            bf.submit_texts.append(label)
                        eff_dest_b = (
                            raw_formaction
                            or ("" if has_form_attr else ((bf.action or "").strip() if bf is not None else ""))
                            or None
                        )
                        self._body_state.ctas.append(
                            _CTAItem(
                                tag=cta_tag,
                                text=label,
                                href=eff_dest_b,
                                role=amap.get("role", "").strip().lower(),
                                data_cta=amap.get("data-cta") if "data-cta" in amap else None,
                                char_offset=self._body_state.visible_chars,
                                h2_count_before=self._body_state.h2_count,
                                in_form=bf is not None,
                                form_index=bf.index if bf is not None else None,
                                button_type="submit",
                                broken_href=False,
                                aria_label=elem_aria_label,
                                elem_id=elem_id,
                                elem_class=elem_class,
                                elem_name=elem_name,
                                in_consent_context=in_consent,
                                formaction=raw_formaction,
                                has_form_attr=has_form_attr,
                                form_attr=form_attr,
                            )
                        )
                    if in_m and (mf is not None or has_form_attr):
                        if not has_form_attr and mf is not None and label:
                            mf.submit_texts.append(label)
                        eff_dest_m = (
                            raw_formaction
                            or ("" if has_form_attr else ((mf.action or "").strip() if mf is not None else ""))
                            or None
                        )
                        self._main_state.ctas.append(
                            _CTAItem(
                                tag=cta_tag,
                                text=label,
                                href=eff_dest_m,
                                role=amap.get("role", "").strip().lower(),
                                data_cta=amap.get("data-cta") if "data-cta" in amap else None,
                                char_offset=self._main_state.visible_chars,
                                h2_count_before=self._main_state.h2_count,
                                in_form=mf is not None,
                                form_index=mf.index if mf is not None else None,
                                button_type="submit",
                                broken_href=False,
                                aria_label=elem_aria_label,
                                elem_id=elem_id,
                                elem_class=elem_class,
                                elem_name=elem_name,
                                in_consent_context=in_consent,
                                formaction=raw_formaction,
                                has_form_attr=has_form_attr,
                                form_attr=form_attr,
                            )
                        )
        elif itype not in self.NON_USER_INPUT_TYPES:
            if has_form_attr:
                if form_attr:
                    self._external_inputs.append((form_attr, itype, True))
            elif self._form_stack:
                if in_b and bf is not None:
                    bf.visible_input_count += 1
                    bf.input_types.append(itype)
                if in_m and mf is not None:
                    mf.visible_input_count += 1
                    mf.input_types.append(itype)
                if self._doc_form_stack:
                    self._doc_form_stack[-1].visible_input_count += 1
                    self._doc_form_stack[-1].input_types.append(itype)

    def _start_form(
        self,
        amap,
        elem_id,
        elem_class,
        elem_name,
        elem_consent,
        in_b,
        in_m,
        doc_form,
        t,
        base_flags,
    ):
        form_role = amap.get("role", "").strip().lower()
        form_action = amap.get("action", "")
        form_meta_blob = f"{elem_id} {elem_class} {elem_name}"
        is_search = _is_structural_search_form(form_role, elem_id, elem_class, elem_name)
        is_structural_non_conv = (
            is_search
            or elem_consent
            or self.consent_depth > 0
            or bool(NON_CONVERSION_FORM_TOKEN_RE.search(form_meta_blob))
        )
        is_non_conv = is_structural_non_conv or _is_excluded_destination_path(form_action)
        bf: _FormInfo | None = None
        mf: _FormInfo | None = None
        if in_b:
            bf = _FormInfo(
                index=len(self._body_state.forms),
                action=form_action,
                role=form_role,
                char_offset=self._body_state.visible_chars,
                h2_count_before=self._body_state.h2_count,
                is_search_form=is_search,
                is_non_conversion_form=is_non_conv,
                is_structural_non_conversion_form=is_structural_non_conv,
                elem_id=elem_id,
            )
            self._body_state.forms.append(bf)
        if in_m:
            mf = _FormInfo(
                index=len(self._main_state.forms),
                action=form_action,
                role=form_role,
                char_offset=self._main_state.visible_chars,
                h2_count_before=self._main_state.h2_count,
                is_search_form=is_search,
                is_non_conversion_form=is_non_conv,
                is_structural_non_conversion_form=is_structural_non_conv,
                elem_id=elem_id,
            )
            self._main_state.forms.append(mf)
        if doc_form is not None:
            peers = [f for f in (bf, mf) if f is not None]
            if peers:
                self._doc_form_peers[id(doc_form)] = peers
        self._form_stack.append((bf, mf))
        self._push_frame(t, base_flags | _F_FORM)

    def _record_visible_elements(self, elem_class, amap, in_b, in_m, t):
        cls_low = elem_class.lower()
        if "data-trust" in amap or any(tok in cls_low for tok in ("testimonial", "trust-badge", "social-proof")):
            if in_b:
                self._body_state.has_trust_attr = True
            if in_m:
                self._main_state.has_trust_attr = True
        if t in ("cite", "table"):
            if in_b:
                self._body_state.has_cite_or_table = True
            if in_m:
                self._main_state.has_cite_or_table = True

    def _track_document_form(
        self,
        elem_ignored,
        elem_head,
        t,
        amap,
        elem_id,
        elem_class,
        elem_name,
        elem_consent,
        base_flags,
    ):
        doc_form: _FormInfo | None = None
        if self.ignored_depth == 0 and not elem_ignored and self.head_depth == 0 and not elem_head:
            if t == "form":
                df_role = amap.get("role", "").strip().lower()
                df_action = amap.get("action", "")
                df_meta_blob = f"{elem_id} {elem_class} {elem_name}"
                df_is_search = _is_structural_search_form(df_role, elem_id, elem_class, elem_name)
                df_is_struct_nc = (
                    df_is_search
                    or elem_consent
                    or self.consent_depth > 0
                    or bool(NON_CONVERSION_FORM_TOKEN_RE.search(df_meta_blob))
                )
                df_is_nc = df_is_struct_nc or _is_excluded_destination_path(df_action)
                doc_form = _FormInfo(
                    index=-1,
                    action=df_action,
                    role=df_role,
                    char_offset=0,
                    h2_count_before=0,
                    is_search_form=df_is_search,
                    is_non_conversion_form=df_is_nc,
                    is_structural_non_conversion_form=df_is_struct_nc,
                    elem_id=elem_id,
                )
                if elem_id and elem_id not in self._seen_doc_ids:
                    self._seen_doc_ids.add(elem_id)
                    self.doc_forms_by_id[elem_id] = doc_form
                self._doc_form_stack.append(doc_form)
                base_flags |= _F_DOC_FORM
            else:
                if elem_id and elem_id not in self._seen_doc_ids:
                    self._seen_doc_ids.add(elem_id)
                # Document-wide structural search input registration (works inside <header>/<nav>/<aside>/<footer>/hidden
                # and outside/before/after <form> via HTML5 form="id"; inert <template>/<script>/<style>/<noscript>
                # already returned at ignored_depth > 0).
                if t == "input" and _is_structural_search_input(amap):
                    if "form" in amap:
                        d_form_attr = amap.get("form", "")
                        if d_form_attr:
                            self._external_inputs.append((d_form_attr, "search", False))
                    elif self._doc_form_stack:
                        cur_df = self._doc_form_stack[-1]
                        for tf in (cur_df, *self._doc_form_peers.get(id(cur_df), ())):
                            tf.is_search_form = True
                            tf.is_non_conversion_form = True
                            tf.is_structural_non_conversion_form = True
        return doc_form, base_flags

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tick_budget()
        t = tag.lower()

        # Fast-path inside raw/embedded content (<script>, <style>, <textarea>, <iframe>, <noscript>, <template>, <svg>, <title>)
        if self.ignored_depth > 0:
            if t not in VOID_HTML_TAGS:
                flags = _F_WAS_IGNORED
                if t in self.IGNORED_TEXT_TAGS:
                    flags |= _F_IGNORED
                if t == "svg":
                    flags |= _F_SVG
                self._push_frame(t, flags)
            return

        # HTML5: <body> implicitly closes unclosed <head>
        if t == "body" and self.head_depth > 0:
            self._pop_frame_to("head")

        # Apply O(1)-amortized HTML5 optional end-tag auto-closing BEFORE pushing
        self._auto_close_optional_tags(t)

        amap = {k.lower(): (v if v is not None else "") for k, v in attrs} if attrs else {}

        elem_ignored = t in self.IGNORED_TEXT_TAGS
        elem_chrome = t in self.CHROME_TAGS
        elem_hidden = _is_hidden_element(amap) if amap else False
        elem_disabled = _is_disabled_element(amap) if amap else False
        elem_head = t == "head"
        elem_body = t == "body"
        elem_main = (t == "main") and (self.head_depth == 0)

        if elem_body:
            self.has_seen_body = True
        if elem_main:
            self.has_real_main = True

        elem_id = amap.get("id", "")
        elem_class = amap.get("class", "")
        elem_aria_label = amap.get("aria-label", "").strip()
        elem_name = amap.get("name", "")

        elem_consent = False
        if t in _CONSENT_CONTAINER_TAGS and (elem_id or elem_class or elem_aria_label or amap.get("data-testid")):
            combined_attr = f"{elem_id} {elem_class} {elem_aria_label} {amap.get('data-testid', '')}"
            if CONSENT_ATTR_TOKEN_RE.search(combined_attr):
                elem_consent = True

        # Emit block boundary BEFORE text inside this block element
        if t in BLOCK_BOUNDARY_TAGS and not elem_head and not elem_ignored and not elem_chrome and not elem_hidden:
            for st in self._active_scopes():
                st.on_block_boundary()

        # Count visible <textarea> as a form input field BEFORE marking its inner text as ignored
        if t == "textarea" and self._form_stack and not elem_hidden:
            bf, mf = self._form_stack[-1]
            if bf is not None and self._in_body_visible():
                bf.visible_input_count += 1
                bf.input_types.append("textarea")
            if mf is not None and self._in_main_visible():
                mf.visible_input_count += 1
                mf.input_types.append("textarea")

        # Check primary content area BEFORE pushing frame (for void vs non-void unusable CTA counting)
        in_body_primary = self.head_depth == 0 and self.ignored_depth == 0 and self.chrome_depth == 0 and (
            self.body_depth > 0 or not self.has_seen_body
        )
        in_main_primary = (
            self.main_depth > 0 and self.head_depth == 0 and self.ignored_depth == 0 and self.chrome_depth == 0
        )

        base_flags = _element_flags(
            elem_ignored=elem_ignored,
            elem_chrome=elem_chrome,
            elem_hidden=elem_hidden,
            elem_disabled=elem_disabled,
            elem_main=elem_main,
            elem_head=elem_head,
            elem_body=elem_body,
            elem_consent=elem_consent,
            t=t,
        )

        # Document-wide HTML5 id & <form id="..."> tracking (active document tree outside ignored tags)
        doc_form, base_flags = self._track_document_form(
            elem_ignored=elem_ignored,
            elem_head=elem_head,
            t=t,
            amap=amap,
            elem_id=elem_id,
            elem_class=elem_class,
            elem_name=elem_name,
            elem_consent=elem_consent,
            base_flags=base_flags,
        )

        if elem_ignored or elem_chrome or elem_main or elem_head or elem_body:
            if t not in VOID_HTML_TAGS:
                self._push_frame(t, base_flags)
            return

        effectively_hidden = self.hidden_depth > 0 or elem_hidden
        effectively_disabled = self.disabled_depth > 0 or elem_disabled

        # Count unusable CTA controls excluded by visibility/operability rules
        if effectively_hidden or effectively_disabled:
            if t not in VOID_HTML_TAGS:
                self._push_frame(t, base_flags)
            if t == "a" or (t == "button" and (amap.get("type") or "").strip().lower() != "reset") or (
                t == "input" and (amap.get("type") or "").strip().lower() == "submit"
            ):
                if in_body_primary:
                    self._body_state.excluded_unusable_cta_count += 1
                if in_main_primary:
                    self._main_state.excluded_unusable_cta_count += 1
            return

        in_b = self._in_body_visible()
        in_m = self._in_main_visible()
        if not in_b and not in_m:
            if t not in VOID_HTML_TAGS:
                self._push_frame(t, base_flags)
            return

        self._record_visible_elements(elem_class, amap, in_b, in_m, t)

        if t == "h2":
            if in_b:
                self._body_state.h2_count += 1
            if in_m:
                self._main_state.h2_count += 1
            self._push_frame(t, base_flags)
            return

        if t == "form":
            self._start_form(
                amap=amap,
                elem_id=elem_id,
                elem_class=elem_class,
                elem_name=elem_name,
                elem_consent=elem_consent,
                in_b=in_b,
                in_m=in_m,
                doc_form=doc_form,
                t=t,
                base_flags=base_flags,
            )
            return

        if t == "input":
            self._start_input(amap, elem_aria_label, in_b, elem_id, elem_class, elem_name, in_m)
            return

        if t == "select":
            self._start_select(amap, t, in_b, in_m, base_flags)
            return

        if t in ("a", "button"):
            self._start_interactive(
                amap=amap,
                t=t,
                base_flags=base_flags,
                elem_aria_label=elem_aria_label,
                elem_id=elem_id,
                elem_class=elem_class,
                elem_name=elem_name,
                in_b=in_b,
                in_m=in_m,
            )
            return

        if t not in VOID_HTML_TAGS:
            self._push_frame(t, base_flags)

    def handle_endtag(self, tag: str) -> None:
        self._tick_budget()
        t = tag.lower()
        if t in VOID_HTML_TAGS:
            return
        was_block = t in BLOCK_BOUNDARY_TAGS
        was_in_b = self._in_body_visible()
        was_in_m = self._in_main_visible()
        self._pop_frame_to(t)
        if was_block:
            if was_in_b:
                self._body_state.on_block_boundary()
            if was_in_m:
                self._main_state.on_block_boundary()

    def handle_data(self, data: str) -> None:
        self._tick_budget()
        scopes = self._active_scopes()
        if not scopes:
            return
        if self._interactive_stack:
            self._interactive_stack[-1]["text_parts"].append(data)
        for st in scopes:
            st.add_data(data)

    def close(self) -> None:
        super().close()
        # Flush any unclosed interactive controls / forms cleanly at EOF
        while self._tag_stack:
            self._pop_one_frame()

    def selected_state(self) -> tuple[str, _ScopeAccumulator]:
        if self.has_real_main:
            return "main", self._main_state
        return "body", self._body_state


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, re.I) for p in patterns)


def _is_explicit_cta(item: _CTAItem, forms_by_idx: dict[int, _FormInfo]) -> bool:
    """Explicit developer-annotated CTA (`data-cta` only); `<a role='button'>` requires positive intent."""
    if _is_excluded_cta_item(item, forms_by_idx):
        return False
    if item.data_cta is not None and item.data_cta.strip().lower() not in ("false", "0", "no"):
        return True
    return False


def _is_lead_capture_form(form: _FormInfo | None) -> bool:
    """Return True iff form is a genuine multi-field or email lead-capture conversion form."""
    if form is None or form.is_search_form or form.is_non_conversion_form:
        return False
    return ("email" in form.input_types) or (form.visible_input_count >= 2)


def _cta_matches_mode(
    item: _CTAItem,
    mode: str,
    forms_by_idx: dict[int, _FormInfo],
    cta_patterns: dict[str, list[str]],
) -> bool:
    if _is_excluded_cta_item(item, forms_by_idx):
        return False

    text = (item.text or "").strip()
    norm_text = _normalize_control_label(text)
    has_positive_intent = bool(
        text and (POSITIVE_CONVERSION_INTENT_RE.search(text) or VERTICAL_SEARCH_CTA_RE.match(norm_text))
    )
    form = forms_by_idx.get(item.form_index) if (item.in_form and item.form_index is not None) else None

    if mode == "primary":
        if _is_explicit_cta(item, forms_by_idx):
            return True
        if item.in_form and text:
            if item.tag in ("input[submit]", "input[image]") or (item.tag == "button" and item.button_type in ("", "submit")):
                if _is_lead_capture_form(form):
                    return True
                return bool(has_positive_intent or _matches_any(text, cta_patterns["primary"]))
        return bool(text and (has_positive_intent or _matches_any(text, cta_patterns["primary"])))

    if mode == "waitlist_or_contact":
        if item.data_cta is not None and item.data_cta.strip().lower() in ("waitlist", "early-access", "contact", "true", "1", "primary"):
            return True
        if item.in_form and form is not None:
            if not form.is_search_form and not form.is_structural_non_conversion_form and ("email" in form.input_types or form.visible_input_count >= 1):
                if item.tag in ("input[submit]", "input[image]") or (item.tag == "button" and item.button_type in ("", "submit")):
                    if text and (_matches_any(text, cta_patterns["waitlist_or_contact"]) or _matches_any(text, [r"\b(send|join|notify|subscribe|request)\b"])):
                        return True
        return bool(text and _matches_any(text, cta_patterns["waitlist_or_contact"]))

    if mode == "bridge":
        if _is_explicit_cta(item, forms_by_idx):
            return True
        if text and (
            _matches_any(text, cta_patterns["bridge"])
            or _matches_any(text, cta_patterns["primary"])
            or has_positive_intent
        ):
            return True
        if item.href and BRIDGE_HREF_RE.search(item.href.strip()) and text:
            return True
        return False

    if mode == "docs_next_step":
        if _is_explicit_cta(item, forms_by_idx):
            return True
        if text and _matches_any(text, cta_patterns["docs_next_step"]):
            return True
        if item.href and DOCS_HREF_RE.search(item.href.strip()) and text:
            return True
        return False

    return False


HTML_FEED_CHUNK_CHARS = 4096
HTML_MAX_UNCLOSED_RAWDATA = 16_384
HTML_MULTI_UNCLOSED_MIN_RAWDATA = 2048
HTML_MULTI_UNCLOSED_LT_THRESHOLD = 8


def _feed_html_bounded(
    parser: _StaticDOMExtractor,
    raw_html: str,
    budget: DeadlineBudget | None,
) -> None:
    """Feed HTML in bounded 4096-char chunks with cooperative deadline checks and unclosed-tag rawdata guard.

    Prevents CPython 3.12 `HTMLParser` stalls on pathological unclosed tags (e.g. `"<a b='" * 100000`
    or `"<a\\n" * 170000`) while keeping legitimate large `<script>`, comments, and normal attributes intact.
    """
    n = len(raw_html)
    pos = 0
    while pos < n:
        if budget is not None:
            budget.check("audit_html_cro.parse_chunk")
        chunk = raw_html[pos : pos + HTML_FEED_CHUNK_CHARS]
        pos += HTML_FEED_CHUNK_CHARS
        parser.feed(chunk)
        rd = parser.rawdata
        if rd and parser.cdata_elem is None and rd.startswith("<") and not rd.startswith(("<!--", "<!", "<?")):
            if (
                (len(rd) > HTML_MULTI_UNCLOSED_MIN_RAWDATA and rd.count("<") > HTML_MULTI_UNCLOSED_LT_THRESHOLD)
                or len(rd) > HTML_MAX_UNCLOSED_RAWDATA
            ):
                parser.rawdata = ""
                if budget is not None:
                    budget.check("audit_html_cro.parse_unclosed_guard")
    if budget is not None:
        budget.check("audit_html_cro.parse_close")
    parser.close()


def _classify_ctas(state, parser):
    forms_by_idx: dict[int, _FormInfo] = {f.index: f for f in state.forms}
    state_form_ids = {id(f): f.index for f in state.forms}
    next_ext_idx = -1
    ext_idx_by_doc_form: dict[int, int] = {}

    for c in state.ctas:
        if not c.has_form_attr:
            continue
        if c.tag not in ("input[submit]", "input[image]", "button"):
            continue
        owner_df = parser.doc_forms_by_id.get(c.form_attr or "") if c.form_attr else None
        is_submit_ctrl = c.tag in ("input[submit]", "input[image]") or (
            c.tag == "button" and c.button_type in ("", "submit")
        )
        if owner_df is None:
            c.in_form = False
            c.form_index = None
            if is_submit_ctrl:
                c.href = None
            continue
        owner_idx: int | None = None
        for peer in parser._doc_form_peers.get(id(owner_df), ()):
            if id(peer) in state_form_ids:
                owner_idx = state_form_ids[id(peer)]
                break
        if owner_idx is None:
            if id(owner_df) not in ext_idx_by_doc_form:
                ext_idx_by_doc_form[id(owner_df)] = next_ext_idx
                forms_by_idx[next_ext_idx] = owner_df
                next_ext_idx -= 1
            owner_idx = ext_idx_by_doc_form[id(owner_df)]
        owner_form = forms_by_idx[owner_idx]
        c.in_form = True
        c.form_index = owner_idx
        if is_submit_ctrl:
            c.href = (c.formaction or "").strip() or (owner_form.action or "").strip() or None
            if c.text:
                owner_form.submit_texts.append(c.text)
    return forms_by_idx


def audit_html_cro(
    raw_html: str,
    *,
    page_type: str,
    url: str = "",
    opening_dom_max_chars: int = DEFAULT_OPENING_DOM_MAX_CHARS,
    opening_dom_max_h2_before: int = DEFAULT_OPENING_DOM_MAX_H2_BEFORE,
    max_form_fields: int | None = None,
    custom_cta_patterns: dict[str, list[str]] | None = None,
    crawl_status: dict[str, Any] | None = None,
    _crawl_index: dict[str, int] | None = None,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Audit a single static HTML page for deterministic CRO signals."""
    if budget is not None:
        budget.check("audit_html_cro")
    if page_type not in PAGE_TYPE_RULES:
        raise ValueError(f"Unknown page_type {page_type!r}; expected one of {PAGE_TYPES}")

    rules = PAGE_TYPE_RULES[page_type]
    eff_max_fields = max_form_fields if max_form_fields is not None else int(rules["max_form_fields"])
    patterns = custom_cta_patterns or DEFAULT_CTA_PATTERNS
    crawl_idx = _crawl_index if _crawl_index is not None else _build_crawl_status_index(crawl_status)

    parser = _StaticDOMExtractor(budget=budget)
    _feed_html_bounded(parser, raw_html, budget)

    if budget is not None:
        budget.check("audit_html_cro.post_parse")

    scope_container, state = parser.selected_state()
    full_text = html.unescape(state.full_text())

    # Resolve HTML5 explicit `form="id"` ownership (works for controls before/after or outside <form>)
    for fid, itype, is_user_input in parser._external_inputs:
        target_df = parser.doc_forms_by_id.get(fid)
        if target_df is None:
            continue
        targets = [target_df, *parser._doc_form_peers.get(id(target_df), ())]
        if itype == "search":
            for tf in targets:
                tf.is_search_form = True
                tf.is_non_conversion_form = True
                tf.is_structural_non_conversion_form = True
        elif is_user_input:
            for tf in targets:
                tf.visible_input_count += 1
                tf.input_types.append(itype)
    for df in parser.doc_forms_by_id.values():
        if df.visible_input_count == 1 and df.input_types == ["search"]:
            for tf in (df, *parser._doc_form_peers.get(id(df), ())):
                tf.is_search_form = True
                tf.is_non_conversion_form = True
                tf.is_structural_non_conversion_form = True

    forms_by_idx = _classify_ctas(state, parser)

    conversion_forms = [f for f in state.forms if not f.is_search_form and not f.is_non_conversion_form]

    cta_mode = str(rules["cta_mode"])
    matched_ctas = [c for c in state.ctas if _cta_matches_mode(c, cta_mode, forms_by_idx, patterns)]

    # Check optional crawl_status for dead (>=400) CTA link targets
    dead_target_ctas: list[dict[str, Any]] = []
    live_matched_ctas: list[_CTAItem] = []
    for c in matched_ctas:
        if c.broken_href:
            continue
        is_dead = False
        if crawl_idx and c.tag == "a" and c.href:
            resolved = urljoin(url, c.href) if url else c.href
            canon_target = _canonicalize_crawl_url(resolved)
            code = crawl_idx.get(canon_target)
            if code is not None and code >= 400:
                is_dead = True
                dead_target_ctas.append(
                    {"text": c.text, "href": c.href, "resolved_url": resolved, "status_code": code}
                )
        if not is_dead:
            live_matched_ctas.append(c)

    valid_ctas = live_matched_ctas
    opening_dom_ctas = [
        c
        for c in valid_ctas
        if c.char_offset <= opening_dom_max_chars and c.h2_count_before < opening_dom_max_h2_before
    ]

    broken_ctas = [
        c
        for c in state.ctas
        if c.broken_href
        and (
            _is_explicit_cta(c, forms_by_idx)
            or _cta_matches_mode(c, cta_mode, forms_by_idx, patterns)
            or _cta_matches_mode(c, "primary", forms_by_idx, patterns)
        )
    ]

    high_friction_forms = [f for f in conversion_forms if f.visible_input_count > eff_max_fields]

    has_trust = state.has_trust_attr or bool(TRUST_SIGNAL_RE.search(full_text))
    has_pricing_clarity = bool(PRICING_CLARITY_RE.search(full_text))
    has_source_credibility = state.has_cite_or_table or bool(SOURCE_CREDIBILITY_RE.search(full_text))

    findings: list[dict[str, Any]] = []

    if rules["forbid_broken_cta_href"] and broken_ctas:
        findings.append(
            {
                "code": "broken_cta_href",
                "severity": "high",
                "message": f"{len(broken_ctas)} CTA link(s) have empty, missing, '#', or javascript: href.",
                "examples": [{"text": c.text, "href": c.href, "char_offset": c.char_offset} for c in broken_ctas[:5]],
            }
        )

    if dead_target_ctas:
        findings.append(
            {
                "code": "dead_cta_target",
                "severity": "high",
                "message": f"{len(dead_target_ctas)} CTA link(s) resolve to HTTP >= 400 in supplied crawl_status.",
                "examples": dead_target_ctas[:5],
            }
        )

    if rules["require_opening_dom_cta"]:
        if not opening_dom_ctas:
            if valid_ctas:
                first = valid_ctas[0]
                findings.append(
                    {
                        "code": "missing_opening_dom_cta",
                        "severity": "high",
                        "message": (
                            f"No valid visible/operable {cta_mode} CTA in opening DOM (<= {opening_dom_max_chars} chars and before 2nd <h2>). "
                            f"First valid CTA '{first.text}' appears at char {first.char_offset} after {first.h2_count_before} <h2> tag(s)."
                        ),
                    }
                )
            else:
                findings.append(
                    {
                        "code": "missing_opening_dom_cta",
                        "severity": "high",
                        "message": f"No valid visible/operable {cta_mode} CTA found in static HTML primary content.",
                    }
                )
    else:
        if not valid_ctas:
            code_map = {
                "bridge": "missing_product_bridge_cta",
                "docs_next_step": "missing_docs_next_step_cta",
            }
            findings.append(
                {
                    "code": code_map.get(cta_mode, "missing_cta"),
                    "severity": "medium",
                    "message": f"No valid visible/operable {cta_mode} CTA found in primary content for page_type={page_type!r}.",
                }
            )

    if high_friction_forms:
        findings.append(
            {
                "code": "form_high_friction",
                "severity": "medium",
                "message": f"{len(high_friction_forms)} form(s) exceed max_form_fields={eff_max_fields} (max observed={max(f.visible_input_count for f in high_friction_forms)}).",
                "forms": [
                    {"form_index": f.index, "visible_input_count": f.visible_input_count, "input_types": f.input_types}
                    for f in high_friction_forms
                ],
            }
        )

    if rules["require_trust_signal"] and not has_trust:
        findings.append(
            {
                "code": "missing_trust_signal",
                "severity": "medium",
                "message": f"No deterministic trust/proof/risk-reversal signal detected for page_type={page_type!r}.",
            }
        )

    if rules["require_pricing_clarity"] and not has_pricing_clarity:
        findings.append(
            {
                "code": "missing_pricing_clarity",
                "severity": "medium",
                "message": "Pricing page lacks explicit price/tier/billing indicators.",
            }
        )

    if rules["require_source_credibility"] and not has_source_credibility:
        findings.append(
            {
                "code": "missing_source_credibility",
                "severity": "medium",
                "message": "Research page lacks explicit source, methodology, dataset, or citation cues.",
            }
        )

    if budget is not None:
        budget.check("audit_html_cro.complete")

    passed = len(findings) == 0
    return {
        "url": url,
        "page_type": page_type,
        "passed": passed,
        "has_primary_cta": len(opening_dom_ctas) > 0 if rules["require_opening_dom_cta"] else len(valid_ctas) > 0,
        "scope_container": scope_container,
        "visible_chars": state.visible_chars,
        "h2_count": state.h2_count,
        "opening_dom_cta": {
            "found": len(opening_dom_ctas) > 0,
            "count": len(opening_dom_ctas),
            "rule": f"char_offset <= {opening_dom_max_chars} AND h2_count_before < {opening_dom_max_h2_before}",
            "first_match": (
                {
                    "tag": opening_dom_ctas[0].tag,
                    "text": opening_dom_ctas[0].text,
                    "href": opening_dom_ctas[0].href,
                    "char_offset": opening_dom_ctas[0].char_offset,
                    "h2_count_before": opening_dom_ctas[0].h2_count_before,
                }
                if opening_dom_ctas
                else None
            ),
        },
        "signals": {
            "cta_mode": cta_mode,
            "valid_cta_count": len(valid_ctas),
            "broken_cta_count": len(broken_ctas),
            "dead_cta_target_count": len(dead_target_ctas),
            "excluded_unusable_cta_count": state.excluded_unusable_cta_count,
            "conversion_form_count": len(conversion_forms),
            "max_form_fields_observed": max((f.visible_input_count for f in conversion_forms), default=0),
            "has_trust_signal": has_trust,
            "has_pricing_clarity": has_pricing_clarity,
            "has_source_credibility": has_source_credibility,
        },
        "exemptions": list(rules["exemptions"]),
        "findings": findings,
    }


audit_page = audit_html_cro


def run_cro_audit_batch(
    pages: list[dict[str, Any]],
    *,
    max_pages: int | None = None,
    max_html_chars: int | None = None,
    default_page_type: str = "landing",
    opening_dom_max_chars: int = DEFAULT_OPENING_DOM_MAX_CHARS,
    max_form_fields: int = DEFAULT_MAX_FORM_FIELDS,
    crawl_status: dict[str, Any] | None = None,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Run CRO audit over a list of page dicts ({url, html, page_type?, expected_pass?, expected_findings?})."""
    if budget is not None:
        budget.check("run_cro_audit_batch")
    if max_pages is not None and len(pages) > max_pages:
        raise ValueError("Invalid list size for arguments.pages")
    crawl_idx = _build_crawl_status_index(crawl_status)
    results: list[dict[str, Any]] = []
    by_type: dict[str, dict[str, int]] = {}

    for p in pages:
        if budget is not None:
            budget.check("run_cro_audit_batch.page")
        if max_html_chars is not None and len(p["html"]) > max_html_chars:
            raise ValueError("Invalid string for arguments.pages.html")
        pt = str(p.get("page_type") or default_page_type)
        res = audit_html_cro(
            str(p.get("html") or ""),
            page_type=pt,
            url=str(p.get("url") or p.get("id") or ""),
            opening_dom_max_chars=opening_dom_max_chars,
            max_form_fields=max_form_fields,
            _crawl_index=crawl_idx,
            budget=budget,
        )
        if "id" in p:
            res["id"] = p["id"]
        if "expected_pass" in p:
            res["expected_pass"] = bool(p["expected_pass"])
        if "expected_findings" in p and isinstance(p["expected_findings"], list):
            res["expected_findings"] = sorted(str(x) for x in p["expected_findings"])
        results.append(res)
        bt = by_type.setdefault(pt, {"total": 0, "passed": 0, "failed": 0})
        bt["total"] += 1
        if res["passed"]:
            bt["passed"] += 1
        else:
            bt["failed"] += 1

    # Page-level precision/recall/F1 on defect detection (positive class = FAIL)
    labelled = [r for r in results if "expected_pass" in r]
    metrics: dict[str, Any] | None = None
    if labelled:
        tp = fp = tn = fn = 0
        per_type_cm: dict[str, dict[str, int]] = {}
        for r in labelled:
            actual_defect = not r["expected_pass"]
            pred_defect = not r["passed"]
            pt = r["page_type"]
            cm = per_type_cm.setdefault(pt, {"tp": 0, "fp": 0, "tn": 0, "fn": 0})
            if actual_defect and pred_defect:
                tp += 1
                cm["tp"] += 1
            elif not actual_defect and pred_defect:
                fp += 1
                cm["fp"] += 1
            elif not actual_defect and not pred_defect:
                tn += 1
                cm["tn"] += 1
            else:
                fn += 1
                cm["fn"] += 1
        precision = round(tp / (tp + fp), 4) if (tp + fp) else 1.0
        recall = round(tp / (tp + fn), 4) if (tp + fn) else 1.0
        f1 = round(2 * precision * recall / (precision + recall), 4) if (precision + recall) else 0.0
        accuracy = round((tp + tn) / len(labelled), 4)
        metrics = {
            "positive_class": "cro_defect_detected (passed == False)",
            "labelled_count": len(labelled),
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "accuracy": accuracy,
            "per_page_type": per_type_cm,
        }

    # Finding-level precision/recall/F1 (micro-averaged across (page, finding_code) pairs)
    finding_labelled = [r for r in results if "expected_findings" in r]
    finding_metrics: dict[str, Any] | None = None
    if finding_labelled:
        f_tp = f_fp = f_fn = exact_matches = 0
        per_code: dict[str, dict[str, int]] = {}
        for r in finding_labelled:
            exp_set = set(r["expected_findings"])
            pred_set = {f["code"] for f in r["findings"]}
            if exp_set == pred_set:
                exact_matches += 1
            for code in exp_set | pred_set:
                cstats = per_code.setdefault(code, {"tp": 0, "fp": 0, "fn": 0})
                if code in exp_set and code in pred_set:
                    f_tp += 1
                    cstats["tp"] += 1
                elif code in pred_set and code not in exp_set:
                    f_fp += 1
                    cstats["fp"] += 1
                else:
                    f_fn += 1
                    cstats["fn"] += 1
        f_prec = round(f_tp / (f_tp + f_fp), 4) if (f_tp + f_fp) else 1.0
        f_rec = round(f_tp / (f_tp + f_fn), 4) if (f_tp + f_fn) else 1.0
        f_f1 = round(2 * f_prec * f_rec / (f_prec + f_rec), 4) if (f_prec + f_rec) else 0.0
        finding_metrics = {
            "labelled_pages": len(finding_labelled),
            "exact_page_finding_matches": exact_matches,
            "exact_match_rate": round(exact_matches / len(finding_labelled), 4),
            "tp": f_tp,
            "fp": f_fp,
            "fn": f_fn,
            "precision": f_prec,
            "recall": f_rec,
            "f1": f_f1,
            "per_finding_code": dict(sorted(per_code.items())),
        }

    report = {
        "ok": True,
        "schema": CRO_AUDIT_SCHEMA,
        "page_type_rules_version": PAGE_TYPE_RULES_VERSION,
        "placement_model": "static_html_opening_dom",
        "crawl_status_applied": crawl_status is not None,
        "disclaimer": (
            f"The opening DOM covers up to {opening_dom_max_chars:,} visible characters inside <main> or "
            "<body> before the second <h2>. The audit excludes hidden and disabled controls, page chrome, "
            "consent prompts, authentication, search and utility controls. Destination status comes only "
            "from supplied crawl data. The audit makes no network requests."
        ),
        "summary": {
            "total_pages": len(results),
            "passed_pages": sum(1 for r in results if r["passed"]),
            "failed_pages": sum(1 for r in results if not r["passed"]),
            "pass_rate_pct": round(100.0 * sum(1 for r in results if r["passed"]) / len(results), 1) if results else 0.0,
            "excluded_unusable_ctas_total": sum(r["signals"]["excluded_unusable_cta_count"] for r in results),
            "by_page_type": by_type,
        },
        "evaluation_metrics": metrics,
        "finding_level_metrics": finding_metrics,
        "pages": results,
    }
    validate_artifact(CRO_AUDIT_SCHEMA, report)
    if budget is not None:
        budget.check("run_cro_audit_batch.complete")
    return report


def audit_conversion_readiness_mcp(
    pages: list[dict[str, Any]],
    *,
    default_page_type: str = "landing",
    opening_dom_max_chars: int = DEFAULT_OPENING_DOM_MAX_CHARS,
    max_form_fields: int = DEFAULT_MAX_FORM_FIELDS,
    crawl_status: dict[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Thin MCP handler for `aeo_audit_conversion_readiness` with explicit typed parameters matching `MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA`."""
    payload: dict[str, Any] = {
        "pages": pages,
        "default_page_type": default_page_type,
        "opening_dom_max_chars": opening_dom_max_chars,
        "max_form_fields": max_form_fields,
        "timeout_seconds": timeout_seconds,
    }
    if crawl_status is not None:
        payload["crawl_status"] = crawl_status
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    validate_json_schema(payload, MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA)
    budget.check("aeo_audit_conversion_readiness")
    limits = MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA["properties"]["pages"]
    return run_cro_audit_batch(
        pages,
        max_pages=limits["maxItems"],
        max_html_chars=limits["items"]["properties"]["html"]["maxLength"],
        default_page_type=str(default_page_type),
        opening_dom_max_chars=int(opening_dom_max_chars),
        max_form_fields=int(max_form_fields),
        crawl_status=crawl_status,
        budget=budget,
    )


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", required=True, help="Path to HTML file or JSON list of pages")
    parser.add_argument("--page-type", default="landing", choices=PAGE_TYPES, help="Default page type for HTML or untyped pages")
    parser.add_argument("--opening-dom-max-chars", type=int, default=DEFAULT_OPENING_DOM_MAX_CHARS)
    parser.add_argument("--max-form-fields", type=int, default=DEFAULT_MAX_FORM_FIELDS)
    parser.add_argument("--crawl-status-json", help="Optional crawl_status JSON (geo-seo-kit.crawl-status.v1)")
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_DEADLINE_S)
    parser.add_argument("--out", "--json-out", type=pathlib.Path, help="Optional JSON output path")


def run(args: argparse.Namespace) -> int:
    budget = DeadlineBudget.from_seconds(args.timeout_seconds)
    if args.out is not None:
        output = validate_no_linked_ancestors(args.out)
        inputs = (args.input, args.crawl_status_json)
        distinct(output, *(pathlib.Path(p) for p in inputs if p is not None))

    in_path = validate_no_linked_ancestors(args.input, role="input")
    if in_path.suffix.lower() in (".html", ".htm"):
        pages = [{"url": in_path.name, "page_type": args.page_type, "html": in_path.read_text(encoding="utf-8")}]
    else:
        raw = json.loads(in_path.read_text(encoding="utf-8"))
        pages = raw["pages"] if isinstance(raw, dict) and isinstance(raw.get("pages"), list) else raw

    if not isinstance(pages, list) or not all(isinstance(page, dict) for page in pages):
        raise ValueError("Expected a JSON array of page objects or an object containing a pages array")

    crawl_status = None
    if args.crawl_status_json:
        crawl_path = validate_no_linked_ancestors(args.crawl_status_json, role="crawl status")
        crawl_status = json.loads(crawl_path.read_text(encoding="utf-8"))
        validate_artifact(CRAWL_STATUS_SCHEMA_ID, crawl_status)
    report = run_cro_audit_batch(
        pages,
        default_page_type=args.page_type,
        opening_dom_max_chars=args.opening_dom_max_chars,
        max_form_fields=args.max_form_fields,
        crawl_status=crawl_status,
        budget=budget,
    )
    rendered = pretty(report)
    budget.check("cro-audit output")
    if args.out is not None:
        publish({output: rendered})
    else:
        print(rendered, end="")
    return 0
