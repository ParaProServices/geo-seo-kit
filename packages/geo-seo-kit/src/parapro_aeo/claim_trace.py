"""Ground-truth brand fact-checking and offline-first cited-claim source tracing."""

from __future__ import annotations

import html
import re
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import network
from .common import emit, md, read_json, report_options, require, string

PRICE_RE = re.compile(r"\$\s?\d(?:[\d,]*\d)?(?:\.\d{1,2})?")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSE_BOUNDARY_RE = re.compile(
    r"(?:\.(?:\s|$)|[;!?\n]|,\s*(?:and|but|while|though|yet)\b)",
    re.IGNORECASE,
)
_SUFFIX_BOUNDARY_RE = re.compile(r"(?:\.(?:\s|$)|[;!?\n,])")
NEGATION_PREFIX_RE = re.compile(
    r"(?i)\b(?:not|never|neither|nor|isn't|aren't|wasn't|weren't|"
    r"doesn't|don't|didn't|cannot|can't|won't|no|without|unlike|"
    r"distinct\s+from|separate\s+from|do\s+not\s+confuse|"
    r"not\s+to\s+be\s+confused|not\s+affiliated\s+with|unrelated\s+to|"
    r"rather\s+than|instead\s+of|does\s+not|do\s+not|is\s+not|are\s+not)\b"
)

MAX_USER_REGEX_LEN = 256
MAX_CITED_PAGES = 200
MAX_CITED_PAGE_CHARS = 200_000
MAX_BRAND_FACTS_LIST = 200

_BACKREF_RE = re.compile(r"(?<!\\)(?:\\\\)*(?:\\[1-9]|\(\?P=)")
_LOOKAROUND_RE = re.compile(r"(?<!\\)(?:\\\\)*\(\?(?:=|!|<=|<!)")

_BUILTIN_NOT_A_LAW_FIRM_PAT = (
    r"\b(?:is|acts?\s+as|operates?\s+as|serves?\s+as)\s+"
    r"(?:(?:an?|the|licensed|oklahoma|online|virtual|criminal|defense|legal)\s+){0,4}"
    r"(?:law\s+firm|law\s+office|attorneys?|lawyers?)\b"
    r"(?!\s+(?:tool|software|directory|resource|platform|service\s+for))"
)
_BUILTIN_NO_LEGAL_ADVICE_PAT = (
    r"\b(?:provides?|offers?|gives?|delivers?|dispenses?)\s+"
    r"(?:(?:free|direct|personalized|tailored|professional|expert|ai|case)\s+){0,3}"
    r"legal\s+(?:advice|counsel|representation)\b"
)
_BUILTIN_NO_PRIVILEGE_PAT = r"\battorney[- ]client\s+privilege\b"
_BUILTIN_OK_ORA_PAT = (
    r"\b(?:oklahoma(?:'s)?|ok)\s+(?:foia|freedom\s+of\s+information\s+act)\b"
    r"|\bfoia[- ]public\b"
)
_BUILTIN_TREATMENT_PAT = (
    r"\b(?:checks?|verifies?|tracks?|analyzes?|performs?|provides?|includes?)\s+"
    r"(?:(?:subsequent|negative|case|legal|citation)\s+){0,3}"
    r"(?:treatment|shepardizing|keycite|good\s+law(?:\s+status)?|overruled\s+status)\b"
    r"|\bfull\s+citator\b"
)
_BUILTIN_UPLOADS_GATED_PAT = (
    r"\b(?:accepts?|allows?|supports?|enables?)\s+"
    r"(?:(?:self[- ]?serve|public|open|direct|brief|document|pdf)\s+){0,3}uploads?\b"
    r"|\buploads?\s+(?:are|is)\s+(?:now\s+)?(?:open|live|available)\b"
)
_BUILTIN_PRE_LAUNCH_PAT = (
    r"\b(?:generally|currently|publicly|widely|already)\s+available\b"
    r"|\bopen\s+to\s+(?:the\s+)?(?:public|everyone)\b"
    r"|\bhas\s+(?:publicly\s+)?launched\b"
)
_BUILTIN_NO_PREDICTIVE_PAT = (
    r"\b(?:predicts?\s+(?:\w+\s+){0,3}(?:sentences?|sentencing|outcomes?|recidivism|risk)"
    r"|(?:ai\s+)?risk\s+scor(?:e|es|ing)"
    r"|predictive\s+(?:sentencing|ai|analytics|outcomes?))\b"
)
_BUILTIN_SAFE_PATTERNS = frozenset(
    {
        _BUILTIN_NOT_A_LAW_FIRM_PAT,
        _BUILTIN_NO_LEGAL_ADVICE_PAT,
        _BUILTIN_NO_PRIVILEGE_PAT,
        _BUILTIN_OK_ORA_PAT,
        _BUILTIN_TREATMENT_PAT,
        _BUILTIN_UPLOADS_GATED_PAT,
        _BUILTIN_PRE_LAUNCH_PAT,
        _BUILTIN_NO_PREDICTIVE_PAT,
    }
)

DIRECTORY_HOSTS = frozenset(
    {
        "trustpilot.com",
        "g2.com",
        "capterra.com",
        "crunchbase.com",
        "producthunt.com",
        "reddit.com",
        "wikipedia.org",
        "linkedin.com",
        "medium.com",
        "github.com",
        "lawnext.com",
        "alternativeto.net",
        "getapp.com",
        "softwareadvice.com",
    }
)


class _TextExtractor(HTMLParser):
    """Strip HTML tags safely while skipping script/style/template blocks."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})
    _BLOCK_TAGS = frozenset(
        {
            "p",
            "div",
            "li",
            "tr",
            "td",
            "th",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "br",
            "hr",
            "section",
            "article",
            "header",
            "footer",
            "blockquote",
            "dd",
            "dt",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and low in self._BLOCK_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and low in self._BLOCK_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def text(self) -> str:
        return " ".join(html.unescape("".join(self._parts)).split())


def strip_html_text(content: str) -> str:
    """Convert HTML or plain text into clean normalized plain text."""
    raw = str(content or "")
    if "<" not in raw or ">" not in raw:
        return " ".join(raw.split())
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return parser.text()


def _norm_price(value: Any) -> str:
    digits = re.sub(r"[^0-9.]", "", str(value))
    if not digits:
        return ""
    if "." in digits:
        whole, frac = digits.split(".", 1)
        whole = whole.lstrip("0") or "0"
        frac = frac.rstrip("0")
        return f"{whole}.{frac}" if frac else whole
    return digits.lstrip("0") or "0"


def _require_list(value: Any, label: str, *, max_items: int | None = MAX_BRAND_FACTS_LIST) -> list[Any]:
    if value is None:
        return []
    require(isinstance(value, (list, tuple)), f"{label} must be a list")
    if max_items is not None:
        require(len(value) <= max_items, f"{label} exceeds maximum of {max_items} items")
    return list(value)


def _parse_quantifier(pattern: str, pos: int) -> tuple[str | None, int, bool, int | None]:
    n = len(pattern)
    if pos >= n:
        return None, pos, False, None
    ch = pattern[pos]
    if ch in ("+", "*"):
        end = pos + 1
        if end < n and pattern[end] == "?":
            end += 1
        return ch, end, True, None
    if ch == "?":
        end = pos + 1
        if end < n and pattern[end] == "?":
            end += 1
        return "?", end, False, 1
    if ch == "{":
        m = re.match(r"\{(\d+)(?:,(\d*))?\}\??", pattern[pos:])
        if m:
            lo = int(m.group(1))
            hi_raw = m.group(2)
            if hi_raw is None:
                return "{}", pos + m.end(), False, lo
            if hi_raw == "":
                return "{}", pos + m.end(), True, None
            return "{}", pos + m.end(), False, int(hi_raw)
    return None, pos, False, None


def _has_nested_quantifier(pattern: str) -> bool:
    """Detect nested quantifiers such as (a+)+, (.+)*, (a*)+, (a+){2,}, (a|aa)+."""
    # [has_any_quantifier, has_alternation, has_nested_group_quant]
    stack: list[list[bool]] = [[False, False, False]]
    in_char_class = False
    i = 0
    n = len(pattern)
    prev_was_quant = False
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            prev_was_quant = False
            continue
        if in_char_class:
            if ch == "]":
                in_char_class = False
            i += 1
            continue
        if ch == "[":
            in_char_class = True
            prev_was_quant = False
            i += 1
            continue
        if ch == "(":
            stack.append([False, False, False])
            prev_was_quant = False
            i += 1
            if i < n and pattern[i] == "?":
                i += 1
                if i < n and pattern[i] == ":":
                    i += 1
            continue
        if ch == "|":
            stack[-1][1] = True
            prev_was_quant = False
            i += 1
            continue
        if ch == ")":
            group_flags = stack.pop() if len(stack) > 1 else [False, False, False]
            i += 1
            q_kind, q_end, is_unbounded, max_rep = _parse_quantifier(pattern, i)
            if q_kind is not None:
                if is_unbounded and (group_flags[0] or group_flags[1]):
                    return True
                if max_rep is not None and max_rep > 1:
                    if max_rep > 5 and (group_flags[0] or group_flags[1]):
                        return True
                    if group_flags[2]:
                        return True
                stack[-1][0] = True
                if is_unbounded or (max_rep is not None and max_rep > 1):
                    stack[-1][2] = True
                i = q_end
                prev_was_quant = True
            else:
                stack[-1][0] = stack[-1][0] or group_flags[0]
                stack[-1][2] = stack[-1][2] or group_flags[2]
                prev_was_quant = False
            continue
        q_kind, q_end, is_unbounded, max_rep = _parse_quantifier(pattern, i)
        if q_kind is not None:
            if prev_was_quant:
                return True
            stack[-1][0] = True
            i = q_end
            prev_was_quant = True
            continue
        prev_was_quant = False
        i += 1
    return False


def _validate_safe_regex(pattern: str) -> None:
    """Reject unsafe user-supplied regex patterns (length, backrefs, lookarounds, nested quantifiers)."""
    if pattern in _BUILTIN_SAFE_PATTERNS:
        return
    if len(pattern) > MAX_USER_REGEX_LEN:
        raise ValueError(f"Regex pattern exceeds maximum length of {MAX_USER_REGEX_LEN} characters")
    if _BACKREF_RE.search(pattern):
        raise ValueError(f"Regex backreferences are disallowed in claim pattern: {pattern!r}")
    if _LOOKAROUND_RE.search(pattern):
        raise ValueError(f"Regex lookarounds are disallowed in claim pattern: {pattern!r}")
    if _has_nested_quantifier(pattern):
        raise ValueError(f"Nested quantifiers are disallowed in claim pattern: {pattern!r}")


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(value).casefold()).strip("_")
    return cleaned[:48] or "rule"


def _url_host(url: str) -> str:
    try:
        return (urlparse(str(url)).hostname or "").casefold()
    except ValueError:
        return ""


def _host_matches(url: str, hosts: list[str] | tuple[str, ...]) -> bool:
    host = _url_host(url)
    if not host:
        return False
    for target in hosts:
        cleaned = str(target).strip().casefold().lstrip(".")
        if cleaned and (host == cleaned or host.endswith(f".{cleaned}")):
            return True
    return False


def _norm_url_key(url: str) -> str:
    raw = str(url).strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").casefold()
        path = parsed.path.rstrip("/") or "/"
        query = f"?{parsed.query}" if parsed.query else ""
        scheme = parsed.scheme.casefold() or "https"
        return f"{scheme}://{host}{path}{query}"
    except ValueError:
        return raw.rstrip("/")


def _extract_snippet(text: str, start: int, end: int, radius: int = 90) -> str:
    """Return a clean surrounding quote snippet for a matched span."""
    if not text:
        return ""
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    # Snap outward to word boundaries when possible without expanding excessively.
    if lo > 0:
        space = text.rfind(" ", max(0, lo - 20), lo)
        if space != -1:
            lo = space + 1
    if hi < len(text):
        space = text.find(" ", hi, min(len(text), hi + 20))
        if space != -1:
            hi = space
    excerpt = " ".join(text[lo:hi].split())
    prefix = "..." if lo > 0 else ""
    suffix = "..." if hi < len(text) else ""
    return f"{prefix}{excerpt}{suffix}"


def _is_negated_context(text: str, start: int, end: int) -> bool:
    """Return True when the matched span sits inside an explicit negation/disclaimer clause."""
    # Look back to the nearest sentence or clause boundary (max 80 chars), preserving dotted brand names.
    window_start = max(0, start - 80)
    prefix = text[window_start:start]
    prefix = _CLAUSE_BOUNDARY_RE.split(prefix)[-1]
    if NEGATION_PREFIX_RE.search(prefix):
        return True
    # Also check immediate trailing negation like "treatment is not checked" or "uploads are unavailable".
    suffix = text[end : min(len(text), end + 45)]
    suffix = _SUFFIX_BOUNDARY_RE.split(suffix)[0]
    return bool(
        re.search(
            r"(?i)^\s*(?:is|are|was|were)?\s*(?:not\s+(?:checked|available|open|supported|provided|offered|affiliated|created)|"
            r"unavailable|waitlist[- ]?gated|unchecked)",
            suffix,
        )
    )


def _find_match(
    text: str,
    pattern: str,
    *,
    is_regex: bool = False,
    negation_aware: bool = True,
) -> re.Match[str] | None:
    """Find the first non-negated match for a regex or case-insensitive substring pattern."""
    if not text or not pattern:
        return None
    if is_regex:
        _validate_safe_regex(pattern)
    try:
        if is_regex:
            compiled = re.compile(pattern, re.IGNORECASE)
        else:
            # Whole-word boundaries when pattern begins/ends with word chars.
            left = r"(?<!\w)" if re.match(r"^\w", pattern) else ""
            right = r"(?!\w)" if re.search(r"\w$", pattern) else ""
            compiled = re.compile(left + re.escape(pattern) + right, re.IGNORECASE)
    except (re.error, OverflowError) as exc:
        raise ValueError(f"Invalid claim pattern {pattern!r}: {exc}") from None
    for match in compiled.finditer(text):
        if negation_aware and _is_negated_context(text, match.start(), match.end()):
            continue
        return match
    return None


def _compile_rules(brand_facts: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand brand_facts disambiguations and forbidden_claims into structured check rules."""
    rules: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(rule: dict[str, Any]) -> None:
        base_id = str(rule["id"])
        rid = base_id
        n = 2
        while rid in seen_ids:
            rid = f"{base_id}_{n}"
            n += 1
        seen_ids.add(rid)
        rule["id"] = rid
        rules.append(rule)

    disamb = brand_facts.get("disambiguations")
    if disamb is not None:
        require(isinstance(disamb, dict), "brand_facts.disambiguations must be an object")
    else:
        disamb = {}
    if disamb:
        if disamb.get("not_a_law_firm"):
            _add(
                {
                    "id": "not_a_law_firm",
                    "pattern": _BUILTIN_NOT_A_LAW_FIRM_PAT,
                    "is_regex": True,
                    "severity": "critical",
                    "expected_truth": "Software publisher, not a law firm or licensed attorney.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )
            _add(
                {
                    "id": "no_legal_advice",
                    "pattern": _BUILTIN_NO_LEGAL_ADVICE_PAT,
                    "is_regex": True,
                    "severity": "critical",
                    "expected_truth": "Does not provide legal advice, counsel, or legal representation.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )
            _add(
                {
                    "id": "no_attorney_client_privilege",
                    "pattern": _BUILTIN_NO_PRIVILEGE_PAT,
                    "is_regex": True,
                    "severity": "critical",
                    "expected_truth": "Use does not create an attorney-client relationship or privilege.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )

        if disamb.get("oklahoma_open_records_act"):
            _add(
                {
                    "id": "oklahoma_ora_not_foia",
                    "pattern": _BUILTIN_OK_ORA_PAT,
                    "is_regex": True,
                    "severity": "high",
                    "expected_truth": "Oklahoma Open Records Act (51 O.S. § 24A.1 et seq.), never Oklahoma FOIA.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )

        if disamb.get("treatment_not_checked"):
            _add(
                {
                    "id": "treatment_not_checked",
                    "pattern": _BUILTIN_TREATMENT_PAT,
                    "is_regex": True,
                    "severity": "high",
                    "expected_truth": "Checks citation existence only; subsequent legal treatment is not checked.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )

        if disamb.get("uploads_gated"):
            _add(
                {
                    "id": "uploads_gated",
                    "pattern": _BUILTIN_UPLOADS_GATED_PAT,
                    "is_regex": True,
                    "severity": "high",
                    "expected_truth": "Pre-launch / early access; self-serve uploads are waitlist-gated.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )

        if disamb.get("pre_launch"):
            _add(
                {
                    "id": "pre_launch_status",
                    "pattern": _BUILTIN_PRE_LAUNCH_PAT,
                    "is_regex": True,
                    "severity": "high",
                    "expected_truth": "Pre-launch / early access; not yet generally available to the public.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )

        if disamb.get("no_predictive_scoring"):
            _add(
                {
                    "id": "no_predictive_scoring",
                    "pattern": _BUILTIN_NO_PREDICTIVE_PAT,
                    "is_regex": True,
                    "severity": "critical",
                    "expected_truth": "Descriptive historical benchmarks only; no predictive scoring or AI risk scores.",
                    "negation_aware": True,
                    "kind": "disambiguation",
                }
            )

        raw_confused = (
            disamb.get("confused_entities")
            if disamb.get("confused_entities") is not None
            else disamb.get("not_affiliated_with")
        )
        confused = _require_list(raw_confused, "brand_facts.disambiguations.confused_entities")
        for entry in confused:
            if isinstance(entry, str):
                name = entry.strip()
                domain = name.casefold() if "." in name else ""
                reason = f"Unrelated entity ({name}); not affiliated."
            elif isinstance(entry, dict):
                name = str(entry.get("name") or entry.get("domain") or "").strip()
                domain = str(entry.get("domain") or (name if "." in name else "")).strip().casefold()
                reason = str(entry.get("reason") or f"Unrelated entity ({name}); not affiliated.")
            else:
                continue
            if not name:
                continue
            _add(
                {
                    "id": f"entity_confusion_{_slug(name)}",
                    "pattern": name,
                    "is_regex": False,
                    "severity": "high",
                    "expected_truth": reason,
                    "negation_aware": True,
                    "kind": "entity_confusion",
                    "confused_domain": domain,
                }
            )

    for item in _require_list(brand_facts.get("forbidden_claims"), "brand_facts.forbidden_claims"):
        if isinstance(item, str):
            text_pat = item.strip()
            if not text_pat:
                continue
            _add(
                {
                    "id": f"forbidden_{_slug(text_pat)}",
                    "pattern": text_pat,
                    "is_regex": False,
                    "severity": "high",
                    "expected_truth": f"Must not claim: {text_pat}",
                    "negation_aware": True,
                    "kind": "forbidden_claim",
                }
            )
        elif isinstance(item, dict):
            pat = str(item.get("pattern") or item.get("text") or "").strip()
            if not pat:
                continue
            is_reg = bool(item.get("is_regex", False))
            if is_reg:
                _validate_safe_regex(pat)
            _add(
                {
                    "id": str(item.get("id") or f"forbidden_{_slug(pat)}"),
                    "pattern": pat,
                    "is_regex": is_reg,
                    "severity": str(item.get("severity") or "high"),
                    "expected_truth": str(
                        item.get("expected_truth")
                        or item.get("description")
                        or f"Must not claim: {pat}"
                    ),
                    "negation_aware": bool(item.get("negation_aware", True)),
                    "kind": "forbidden_claim",
                }
            )

    return rules


def _parse_price_spec(brand_facts: dict[str, Any]) -> tuple[set[str], list[str], set[str]]:
    """Return (expected_norm_prices, raw_expected, forbidden_norm_prices)."""
    raw_expected: list[str] = []
    forbidden_raw: list[str] = []

    pp = brand_facts.get("price_patterns")
    if pp is not None:
        if isinstance(pp, dict):
            exp_list = (
                pp.get("expected_prices")
                if pp.get("expected_prices") is not None
                else (pp.get("allowed_prices") if pp.get("allowed_prices") is not None else pp.get("expected"))
            )
            for p in _require_list(exp_list, "brand_facts.price_patterns.expected_prices"):
                raw_expected.append(str(p))
            forb_list = (
                pp.get("forbidden_prices") if pp.get("forbidden_prices") is not None else pp.get("forbidden")
            )
            for p in _require_list(forb_list, "brand_facts.price_patterns.forbidden_prices"):
                forbidden_raw.append(str(p))
        elif isinstance(pp, (list, tuple)):
            for p in _require_list(pp, "brand_facts.price_patterns"):
                raw_expected.append(str(p))
        else:
            raise ValueError("brand_facts.price_patterns must be an object or list")

    for p in _require_list(brand_facts.get("expected_prices"), "brand_facts.expected_prices"):
        if str(p) not in raw_expected:
            raw_expected.append(str(p))

    expected_norm = {_norm_price(p) for p in raw_expected if _norm_price(p)}
    forbidden_norm = {_norm_price(p) for p in forbidden_raw if _norm_price(p)}
    return expected_norm, raw_expected, forbidden_norm


def check_ground_truth_facts(
    answers: list[dict[str, Any]],
    brand_facts: dict[str, Any],
) -> dict[str, Any]:
    """Check LLM answers against canonical ground-truth brand facts and emit structured wrong_claims."""
    require(isinstance(answers, list), "answers must be a list")
    require(isinstance(brand_facts, dict), "brand_facts must be an object")
    brand_clean = string(brand_facts.get("brand"), "brand_facts.brand").strip()
    domain = str(brand_facts.get("domain") or "").strip().casefold()

    hosts: list[str] = []
    if domain:
        hosts.append(domain)
    raw_hosts = brand_facts.get("brand_hosts") if brand_facts.get("brand_hosts") is not None else brand_facts.get("hosts")
    for h in _require_list(raw_hosts, "brand_facts.hosts"):
        hc = str(h).strip().casefold()
        if hc and hc not in hosts:
            hosts.append(hc)

    rules = _compile_rules(brand_facts)
    expected_prices_norm, expected_prices_raw, forbidden_prices_norm = _parse_price_spec(brand_facts)

    wrong_claims: list[dict[str, Any]] = []
    answers_with_wrong: set[int] = set()

    # Canonical claims / required facts coverage tracking (deduplicated by id, keeping first occurrence).
    req_facts_list = _require_list(brand_facts.get("required_facts"), "brand_facts.required_facts")
    canon_claims_list = _require_list(brand_facts.get("canonical_claims"), "brand_facts.canonical_claims")
    canonical_specs: list[dict[str, Any]] = []
    seen_canonical_ids: set[str] = set()
    for raw_fact in req_facts_list + canon_claims_list:
        if isinstance(raw_fact, str) and raw_fact.strip():
            spec_id = _slug(raw_fact)
            if spec_id not in seen_canonical_ids:
                seen_canonical_ids.add(spec_id)
                canonical_specs.append(
                    {
                        "id": spec_id,
                        "claim": raw_fact.strip(),
                        "patterns": [raw_fact.strip()],
                    }
                )
        elif isinstance(raw_fact, dict):
            claim_txt = str(raw_fact.get("claim") or raw_fact.get("fact") or "").strip()
            raw_pats = _require_list(raw_fact.get("patterns"), "brand_facts.required_facts.patterns")
            pats = [str(p).strip() for p in raw_pats if str(p).strip()]
            if not pats and claim_txt:
                pats = [claim_txt]
            if claim_txt or pats:
                spec_id = str(raw_fact.get("id") or _slug(claim_txt or pats[0]))
                if spec_id not in seen_canonical_ids:
                    seen_canonical_ids.add(spec_id)
                    canonical_specs.append(
                        {
                            "id": spec_id,
                            "claim": claim_txt or pats[0],
                            "patterns": pats,
                        }
                    )
    canonical_hits = {spec["id"]: 0 for spec in canonical_specs}

    for idx, row in enumerate(answers):
        require(isinstance(row, dict), f"answers[{idx}] must be an object")
        prompt = string(row.get("prompt"), f"answers[{idx}].prompt").strip()
        engine = string(row.get("engine", "unknown"), f"answers[{idx}].engine").strip()
        text = str(row.get("answer", ""))
        cited_urls = row.get("cited_urls", [])
        require(isinstance(cited_urls, list), f"answers[{idx}].cited_urls must be a list")
        cited_clean = [str(u) for u in cited_urls if isinstance(u, str) and u.strip()]
        third_party = [u for u in cited_clean if not _host_matches(u, hosts)]

        # 1. Check compiled disambiguation + forbidden_claims rules.
        for rule in rules:
            match = _find_match(
                text,
                rule["pattern"],
                is_regex=rule["is_regex"],
                negation_aware=rule["negation_aware"],
            )
            url_hit = None
            if rule.get("kind") == "entity_confusion" and rule.get("confused_domain"):
                cdom = rule["confused_domain"]
                for u in cited_clean:
                    if _host_matches(u, [cdom]) or cdom in u.casefold():
                        url_hit = u
                        break

            if match is not None or url_hit is not None:
                answers_with_wrong.add(idx)
                if match is not None:
                    matched_text = match.group(0)
                    snippet = _extract_snippet(text, match.start(), match.end())
                else:
                    matched_text = str(rule["pattern"])
                    snippet = f"[Cited lookalike URL] {url_hit}"
                wrong_claims.append(
                    {
                        "index": idx,
                        "engine": engine,
                        "prompt": prompt,
                        "rule_id": rule["id"],
                        "severity": rule["severity"],
                        "matched_text": matched_text,
                        "snippet": snippet,
                        "expected_truth": rule["expected_truth"],
                        "pattern": rule["pattern"],
                        "is_regex": rule["is_regex"],
                        "negation_aware": rule["negation_aware"],
                        "confused_domain": rule.get("confused_domain", ""),
                        "cited_urls": cited_clean,
                        "third_party_cited_urls": third_party,
                    }
                )

        # 2. Check prices against expected / forbidden price patterns.
        if expected_prices_norm or forbidden_prices_norm:
            seen_bad_prices: set[str] = set()
            for m in PRICE_RE.finditer(text):
                norm_p = _norm_price(m.group(0))
                if not norm_p or norm_p in seen_bad_prices:
                    continue
                is_forbidden = norm_p in forbidden_prices_norm
                is_unexpected = bool(expected_prices_norm) and norm_p not in expected_prices_norm
                if is_forbidden or is_unexpected:
                    seen_bad_prices.add(norm_p)
                    answers_with_wrong.add(idx)
                    expected_desc = (
                        f"Published prices: {', '.join(expected_prices_raw)}"
                        if expected_prices_raw
                        else f"Price ${norm_p} is incorrect."
                    )
                    wrong_claims.append(
                        {
                            "index": idx,
                            "engine": engine,
                            "prompt": prompt,
                            "rule_id": "forbidden_price" if is_forbidden else "unexpected_price",
                            "severity": "high",
                            "matched_text": m.group(0),
                            "snippet": _extract_snippet(text, m.start(), m.end()),
                            "expected_truth": expected_desc,
                            "pattern": m.group(0),
                            "is_regex": False,
                            "negation_aware": False,
                            "confused_domain": "",
                            "cited_urls": cited_clean,
                            "third_party_cited_urls": third_party,
                        }
                    )

        # 3. Track canonical fact coverage across answers.
        text_low = text.casefold()
        for spec in canonical_specs:
            if any(p.casefold() in text_low for p in spec["patterns"]):
                canonical_hits[spec["id"]] += 1

    total = len(answers)
    accurate_answers = total - len(answers_with_wrong)
    fact_accuracy_pct = round(100.0 * accurate_answers / total, 1) if total else 100.0

    coverage = [
        {
            "id": spec["id"],
            "claim": spec["claim"],
            "matched_answers": canonical_hits[spec["id"]],
            "total_answers": total,
            "coverage_pct": round(100.0 * canonical_hits[spec["id"]] / total, 1) if total else 0.0,
        }
        for spec in canonical_specs
    ]

    return {
        "brand": brand_clean,
        "domain": domain,
        "entity_type": str(brand_facts.get("entity_type") or ""),
        "total_answers": total,
        "answers_with_wrong_claims": len(answers_with_wrong),
        "wrong_claim_count": len(wrong_claims),
        "fact_accuracy_pct": fact_accuracy_pct,
        "wrong_claims": wrong_claims,
        "canonical_fact_coverage": coverage,
    }


def _recommend_outreach_action(
    url: str,
    *,
    is_brand_host: bool,
    rule_ids: set[str],
) -> str:
    host = _url_host(url)
    if is_brand_host:
        return (
            "Update first-party page copy, JSON-LD, and llms.txt on this URL to fix or clarify the conflicting claim."
        )
    if any(rid.startswith("entity_confusion_") for rid in rule_ids):
        return (
            "Do not edit unrelated lookalike site; strengthen first-party disambiguation "
            "(Organization JSON-LD, sameAs, FAQ, llms.txt) and authoritative directory citations."
        )
    if any(host == d or host.endswith(f".{d}") for d in DIRECTORY_HOSTS):
        return (
            "Submit a factual profile/listing correction on this directory or review platform "
            "citing the canonical first-party source URL."
        )
    return (
        "Send a brief factual correction outreach note to the page editor with the exact "
        "inaccurate excerpt and canonical primary-source link."
    )


def _normalize_cited_pages(
    cited_pages: dict[str, str] | list[dict[str, Any]] | None,
) -> dict[str, str]:
    """Normalize dict or list-of-dicts cited_pages into {url: raw_content}."""
    pages: dict[str, str] = {}
    if cited_pages is None:
        return pages
    if isinstance(cited_pages, dict):
        require(len(cited_pages) <= MAX_CITED_PAGES, f"cited_pages exceeds maximum of {MAX_CITED_PAGES} entries")
        for k, v in cited_pages.items():
            if isinstance(k, str) and k.strip():
                require(v is None or isinstance(v, str), f"cited_pages[{k!r}] content must be a string")
                text = v or ""
                require(
                    len(text) <= MAX_CITED_PAGE_CHARS,
                    f"cited_pages[{k!r}] exceeds maximum of {MAX_CITED_PAGE_CHARS} characters",
                )
                pages[k.strip()] = text
        return pages
    if isinstance(cited_pages, list):
        require(len(cited_pages) <= MAX_CITED_PAGES, f"cited_pages exceeds maximum of {MAX_CITED_PAGES} entries")
        for idx, item in enumerate(cited_pages):
            require(isinstance(item, dict), f"cited_pages[{idx}] must be an object")
            u = str(item.get("url") or "").strip()
            if not u:
                continue
            body = item.get("content")
            if body is None:
                body = item.get("html")
            if body is None:
                body = item.get("text", "")
            require(body is None or isinstance(body, str), f"cited_pages[{idx}] content must be a string")
            text = body or ""
            require(
                len(text) <= MAX_CITED_PAGE_CHARS,
                f"cited_pages[{idx}] exceeds maximum of {MAX_CITED_PAGE_CHARS} characters",
            )
            pages[u] = text
        return pages
    raise ValueError("cited_pages must be a dict mapping url->content or a list of {url, content} objects")


def trace_wrong_claims(
    wrong_claims: list[dict[str, Any]] | dict[str, Any],
    cited_pages: dict[str, str] | list[dict[str, Any]] | None = None,
    *,
    fetch_live: bool = False,
    brand_hosts: list[str] | tuple[str, ...] = (),
    timeout: float = 15.0,
    max_live_fetches: int = 10,
) -> dict[str, Any]:
    """Trace wrong claims back to the cited pages that seeded them (offline-first; optional SSRF-safe live fetch)."""
    brand_name = ""
    hosts = [str(h).strip().casefold() for h in brand_hosts if str(h).strip()]
    if isinstance(wrong_claims, dict):
        brand_name = str(wrong_claims.get("brand") or "")
        dom = str(wrong_claims.get("domain") or "").strip().casefold()
        if dom and dom not in hosts:
            hosts.append(dom)
        claims_list = wrong_claims.get("wrong_claims", [])
    else:
        claims_list = wrong_claims
    require(isinstance(claims_list, list), "wrong_claims must be a list or check_ground_truth_facts report")

    raw_pages = _normalize_cited_pages(cited_pages)
    # Build normalized lookup table so minor trailing-slash differences match cached pages.
    norm_to_content: dict[str, str] = {}
    for u, content in raw_pages.items():
        norm_to_content[_norm_url_key(u)] = content

    # Optional SSRF-safe live fetching ONLY when explicitly enabled.
    live_fetches = 0
    fetch_errors: list[dict[str, str]] = []
    if fetch_live:
        missing_urls: list[str] = []
        seen_missing: set[str] = set()
        for c_idx, claim in enumerate(claims_list):
            require(isinstance(claim, dict), f"wrong_claims[{c_idx}] must be an object")
            for u in _require_list(claim.get("cited_urls"), f"wrong_claims[{c_idx}].cited_urls", max_items=None):
                u_str = str(u).strip()
                nk = _norm_url_key(u_str)
                if u_str and nk not in norm_to_content and nk not in seen_missing:
                    seen_missing.add(nk)
                    missing_urls.append(u_str)
        for u in missing_urls[: max(0, int(max_live_fetches))]:
            resp = network.fetch(u, timeout=timeout)
            live_fetches += 1
            if resp.error or resp.status != 200:
                fetch_errors.append(
                    {
                        "url": u,
                        "error": resp.error or f"HTTP {resp.status}",
                    }
                )
            else:
                raw_pages[u] = resp.body
                norm_to_content[_norm_url_key(u)] = resp.body

    stripped_cache: dict[str, str] = {}

    def _get_page_text(url: str) -> str | None:
        nk = _norm_url_key(url)
        if nk in stripped_cache:
            return stripped_cache[nk]
        raw = raw_pages.get(url)
        if raw is None:
            raw = norm_to_content.get(nk)
        if raw is None:
            return None
        stripped = strip_html_text(raw)
        stripped_cache[nk] = stripped
        return stripped

    url_agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "url": "",
            "answer_keys": set(),
            "matched_claims": 0,
            "rule_ids": set(),
            "engines": set(),
            "excerpts": [],
        }
    )
    inspected_urls: set[str] = set()
    untraced_urls: set[str] = set()
    traced_claim_indices: set[int] = set()

    for c_idx, claim in enumerate(claims_list):
        require(isinstance(claim, dict), f"wrong_claims[{c_idx}] must be an object")
        rule_id = str(claim.get("rule_id") or "unknown_rule")
        pattern = str(claim.get("pattern") or claim.get("matched_text") or "")
        matched_text = str(claim.get("matched_text") or "")
        is_regex = bool(claim.get("is_regex", False))
        if is_regex and pattern:
            _validate_safe_regex(pattern)
        neg_aware = bool(claim.get("negation_aware", True))
        confused_domain = str(claim.get("confused_domain") or "").strip().casefold()
        engine = str(claim.get("engine") or "unknown")
        prompt = str(claim.get("prompt") or "")
        raw_idx = claim.get("index", c_idx)
        if raw_idx is not None and (isinstance(raw_idx, bool) or not isinstance(raw_idx, (int, str))):
            raise ValueError(f"wrong_claims[{c_idx}].index must be an integer, string, or null")
        ans_key = (raw_idx if raw_idx is not None else c_idx, engine, prompt)

        claim_urls = _require_list(claim.get("cited_urls"), f"wrong_claims[{c_idx}].cited_urls", max_items=None)
        for url in claim_urls:
            u_str = str(url).strip()
            if not u_str:
                continue
            nk = _norm_url_key(u_str)
            page_text = _get_page_text(u_str)

            # Lookalike URL match works even if page content was not fetched.
            is_lookalike_url = bool(
                confused_domain and (_host_matches(u_str, [confused_domain]) or confused_domain in u_str.casefold())
            )
            if page_text is None and not is_lookalike_url:
                untraced_urls.add(u_str)
                continue

            inspected_urls.add(nk)
            excerpt: str | None = None
            if page_text is not None:
                m = None
                if pattern:
                    m = _find_match(page_text, pattern, is_regex=is_regex, negation_aware=neg_aware)
                if m is None and matched_text and matched_text != pattern:
                    m = _find_match(page_text, matched_text, is_regex=False, negation_aware=neg_aware)
                if m is not None:
                    excerpt = _extract_snippet(page_text, m.start(), m.end(), radius=100)
            if excerpt is None and is_lookalike_url:
                excerpt = f"[Lookalike domain cited directly] {u_str}"

            if excerpt is not None:
                traced_claim_indices.add(c_idx)
                bucket = url_agg[nk]
                if not bucket["url"]:
                    bucket["url"] = nk
                bucket["answer_keys"].add(ans_key)
                bucket["matched_claims"] += 1
                bucket["rule_ids"].add(rule_id)
                bucket["engines"].add(engine)
                if excerpt not in bucket["excerpts"] and len(bucket["excerpts"]) < 5:
                    bucket["excerpts"].append(excerpt)

    claim_sources: list[dict[str, Any]] = []
    for _nk, info in sorted(
        url_agg.items(),
        key=lambda kv: (-len(kv[1]["answer_keys"]), -kv[1]["matched_claims"], kv[1]["url"]),
    ):
        display_url = info["url"]
        is_brand = _host_matches(display_url, hosts) if hosts else False
        claim_sources.append(
            {
                "url": display_url,
                "host": _url_host(display_url),
                "is_brand_host": is_brand,
                "seeded_wrong_answers": len(info["answer_keys"]),
                "matched_claims": info["matched_claims"],
                "rule_ids": sorted(info["rule_ids"]),
                "engines_affected": sorted(info["engines"]),
                "matched_excerpt": info["excerpts"][0] if info["excerpts"] else "",
                "excerpts": info["excerpts"],
                "recommended_action": _recommend_outreach_action(
                    display_url, is_brand_host=is_brand, rule_ids=info["rule_ids"]
                ),
            }
        )

    return {
        "brand": brand_name,
        "total_wrong_claims": len(claims_list),
        "traced_claims": len(traced_claim_indices),
        "untraced_claims": len(claims_list) - len(traced_claim_indices),
        "pages_inspected": len(inspected_urls),
        "live_fetches": live_fetches,
        "fetch_errors": fetch_errors,
        "claim_sources": claim_sources,
        "untraced_urls": sorted(untraced_urls),
    }


def render_claim_trace_markdown(report: dict[str, Any]) -> str:
    """Render a human-readable Markdown report for claim_trace / ground-truth fact-checking."""
    brand = str(report.get("brand") or "Brand")
    lines = [
        f"# Cited-Claim Source Trace Report: {md(brand)}",
        "",
    ]
    if "fact_accuracy_pct" in report:
        lines.append(
            f"Fact accuracy: **{report['fact_accuracy_pct']}%** "
            f"({report.get('answers_with_wrong_claims', 0)}/{report.get('total_answers', 0)} answers with wrong claims)"
        )
    if "total_wrong_claims" in report:
        lines.append(
            f"Wrong claims traced: **{report.get('traced_claims', 0)}/{report.get('total_wrong_claims', 0)}** "
            f"(pages inspected: {report.get('pages_inspected', 0)}, live fetches: {report.get('live_fetches', 0)})"
        )
    lines.append("")

    sources = report.get("claim_sources") or []
    if sources:
        lines.extend(
            [
                "## Ranked Claim Sources",
                "",
                "| Source URL | Seeded Wrong Answers | Rules | Matched Excerpt | Recommended Action |",
                "| --- | ---: | --- | --- | --- |",
            ]
        )
        for src in sources:
            rules_str = ", ".join(src.get("rule_ids") or [])
            lines.append(
                f"| {md(src['url'])} | {src['seeded_wrong_answers']} | {md(rules_str)} | "
                f"{md(src.get('matched_excerpt', ''))} | {md(src.get('recommended_action', ''))} |"
            )
        lines.append("")
    else:
        lines.extend(["## Ranked Claim Sources", "", "No cited source pages matched the observed wrong claims.", ""])

    wrong_claims = report.get("wrong_claims") or []
    if wrong_claims:
        lines.extend(
            [
                "## Wrong Claims Detected",
                "",
                "| Engine | Prompt | Rule | Matched | Snippet |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for wc in wrong_claims:
            lines.append(
                f"| {md(wc.get('engine', ''))} | {md(wc.get('prompt', ''))} | {md(wc.get('rule_id', ''))} | "
                f"{md(wc.get('matched_text', ''))} | {md(wc.get('snippet', ''))} |"
            )
        lines.append("")

    if report.get("fetch_errors"):
        lines.extend(["## Live Fetch Errors", ""])
        for err in report["fetch_errors"]:
            lines.append(f"- {md(err.get('url', ''))}: {md(err.get('error', ''))}")
        lines.append("")

    return "\n".join(lines)


def configure(parser) -> None:
    """Attach CLI arguments for standalone claim-trace execution."""
    parser.add_argument("answers_json", type=Path, help="JSON file with answers list or {answers, ...}")
    parser.add_argument("--facts", type=Path, required=True, help="Canonical brand_facts JSON file")
    parser.add_argument("--brand-key", help="Optional key inside a multi-brand brand_facts JSON file")
    parser.add_argument("--pages", type=Path, help="Optional offline cited_pages JSON ({url: html} or [{url, content}])")
    parser.add_argument("--fetch-live", action="store_true", help="Allow SSRF-safe live HTTP GETs for missing cited URLs")
    parser.add_argument("--max-live-fetches", type=int, default=10, help="Max live fetches when --fetch-live is set")
    report_options(parser)


def run(args) -> int:
    payload = read_json(args.answers_json)
    require(isinstance(payload, (dict, list)), "answers_json must contain a JSON array or object")
    answers = payload if isinstance(payload, list) else payload.get("answers")
    facts_doc = read_json(args.facts)
    if args.brand_key:
        brands_map = facts_doc.get("brands", facts_doc) if isinstance(facts_doc, dict) else {}
        require(args.brand_key in brands_map, f"Brand key not found in facts file: {args.brand_key}")
        facts = brands_map[args.brand_key]
    else:
        facts = facts_doc
    fact_report = check_ground_truth_facts(answers, facts)
    cited_pages = read_json(args.pages) if args.pages else None
    trace_report = trace_wrong_claims(
        fact_report,
        cited_pages,
        fetch_live=bool(args.fetch_live),
        max_live_fetches=int(args.max_live_fetches),
    )
    combined = {**fact_report, **trace_report}
    inputs = [args.answers_json, args.facts] + ([args.pages] if args.pages else [])
    emit(args, combined, render_claim_trace_markdown(combined), inputs=tuple(inputs))
    return 0
