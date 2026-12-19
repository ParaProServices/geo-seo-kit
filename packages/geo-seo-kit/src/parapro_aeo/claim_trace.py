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
    r"(?:\.(?:\s|$)|[;!?\n]|,\s*(?:and|while|though|although)\b|\b(?:but|however|yet|whereas)\b)",
    re.IGNORECASE,
)
_SUFFIX_BOUNDARY_RE = re.compile(
    r"(?:\.(?:\s|$)|[;!?\n,]|\b(?:but|however|yet|whereas)\b)",
    re.IGNORECASE,
)
_INTRO_CONTRAST_RE = re.compile(r"(?i)^\s*(?:unlike|instead\s+of|rather\s+than)\b[^,]*,\s*")
_APOSTROPHE_TRANS = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u2032": "'"})
_DOUBLE_NEG_PREFIX_RE = re.compile(
    r"(?i)\b(?:false\s+that|not\s+true\s+that|incorrect\s+that|wrong\s+that|contrary\s+to\s+claims?\s+that)\b"
)
_COPULA_BEFORE_SUBJECT_RE = re.compile(
    r"(?i)\b(?:is|are|was|were|be|been|being|acts?\s+as|operates?\s+as|serves?\s+as|"
    r"functions?\s+as|like|as|versus|vs\.?|than)\s+(?:an?\s+|the\s+)?$"
)
_GENERIC_OTHER_SUBJECT_RE = re.compile(
    r"(?i)\b(?:an?\s+(?:(?:private|traditional|oklahoma|criminal|defense|commutation|licensed|local|appellate)\s+){0,2}"
    r"(?:attorney|lawyer|law\s+firm|legal\s+aid|competitor|rival|citator)"
    r"|(?:(?:private|traditional|oklahoma|criminal|defense|commutation|licensed|local|appellate)\s+){0,2}"
    r"(?:attorneys|lawyers|law\s+firms|competitors|rivals|citators)"
    r"|other\s+(?:tools?|platforms?|services?|providers?|apps?|software))\b"
)
_DEFAULT_LEGAL_COMPETITORS: tuple[str, ...] = (
    "Westlaw",
    "Westlaw Quick Check",
    "Lexis",
    "Lexis+",
    "LexisNexis",
    "Lexis Brief Analysis",
    "Shepard's",
    "KeyCite",
    "Clearbrief",
    "BriefCatch",
    "CourtListener",
    "CaseText",
    "CoCounsel",
    "vLex",
    "Fastcase",
    "Trellis",
    "UniCourt",
    "Lex Machina",
    "SentencingStats",
    "TLOxp",
    "IRBsearch",
    "Project Commutation",
)
_BENCHMARK_TERM_RE = re.compile(r"(?i)\b(?:open\s+benchmark|benchmark|dataset)\b")
_COMMERCIAL_PRODUCT_TERM_RE = re.compile(
    r"(?i)\b(?:web\s+(?:app|product)|commercial\s+(?:product|platform|app)|subscription|paid\s+plan)\b"
)
_CLAUSE_SPLIT_SUBJECT_RE = re.compile(
    r"(?:;\s*|,\s*(?:while|whereas|but|however|though|although)\b|\b(?:while|whereas|but|however|though|although)\b)",
    re.IGNORECASE,
)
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
    r"\b(?:oklahoma(?:'s)?|ok)\s+(?:(?:state|public|court|doc|corrections|records?)\s+){0,2}"
    r"(?:foia(?:[- ]public)?|freedom\s+of\s+information\s+act)\b"
    r"|\b(?:foia|freedom\s+of\s+information\s+act)\s+(?:requests?\s+)?(?:for|in|under)\s+oklahoma\b"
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
    r"|predictive\s+(?:(?:case|sentence|sentencing|risk|ai)\s+)?(?:scor(?:e|es|ing)|sentencing|ai|analytics|outcomes?))\b"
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
    try:
        parser.feed(raw)
        parser.close()
    except (AssertionError, RecursionError, ValueError) as exc:
        raise ValueError("Malformed or excessively nested markup") from exc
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


def _normalize_apostrophes(text: str) -> str:
    """1-to-1 apostrophe normalization preserving character offsets."""
    return str(text or "").translate(_APOSTROPHE_TRANS)


def _whole_word_pattern(term: str) -> re.Pattern[str]:
    cleaned = _normalize_apostrophes(term).strip()
    left = r"(?<!\w)" if re.match(r"^\w", cleaned) else ""
    right = r"(?!\w)" if re.search(r"\w$", cleaned) else ""
    return re.compile(left + re.escape(cleaned) + right, re.IGNORECASE)


def _is_brand_shaped_stem(stem: str) -> bool:
    """Return True for distinctive brand stems (CamelCase, ALLCAPS, hyphen/digit) vs plain English words."""
    if not stem:
        return False
    if not stem.isalpha():
        return True
    return any(ch.isupper() for ch in stem[1:])


def _build_subject_context(
    *,
    brand: str = "",
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
    benchmark_names: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Build compiled target-brand and non-target-subject patterns for clause-level attribution."""
    target_terms: list[str] = []
    target_cf: set[str] = set()

    def _add_target(term: str) -> None:
        t = _normalize_apostrophes(term).strip()
        if t and t.casefold() not in target_cf:
            target_cf.add(t.casefold())
            target_terms.append(t)

    if brand:
        _add_target(brand)
        if "." in brand and " " not in brand:
            stem = brand.split(".", 1)[0]
            if _is_brand_shaped_stem(stem):
                _add_target(stem)
    for h in brand_hosts:
        _add_target(str(h))
    for a in brand_aliases:
        _add_target(str(a))
    for b in benchmark_names:
        _add_target(str(b))

    comp_terms: list[str] = []
    comp_cf: set[str] = set()

    def _add_comp(term: str) -> None:
        t = _normalize_apostrophes(term).strip()
        if not t:
            return
        cf = t.casefold()
        if cf in target_cf or any(cf == tt or tt in cf for tt in target_cf):
            return
        if cf not in comp_cf:
            comp_cf.add(cf)
            comp_terms.append(t)

    for comp in competitors:
        if isinstance(comp, str):
            _add_comp(comp)
        elif isinstance(comp, dict):
            if comp.get("name"):
                _add_comp(str(comp["name"]))
            if comp.get("domain"):
                _add_comp(str(comp["domain"]))
            for dom in comp.get("domains") or ():
                _add_comp(str(dom))
            for al in comp.get("aliases") or ():
                _add_comp(str(al))
    for known in _DEFAULT_LEGAL_COMPETITORS:
        _add_comp(known)

    return {
        "target_patterns": [_whole_word_pattern(t) for t in target_terms],
        "competitor_patterns": [_whole_word_pattern(c) for c in comp_terms],
        "benchmark_patterns": [_whole_word_pattern(b) for b in benchmark_names if str(b).strip()],
    }


def _sentence_and_clause_bounds(text: str, start: int, end: int) -> tuple[int, int, int, int]:
    """Return (sent_start, sent_end, clause_start, clause_end) preserving dotted brand names."""
    sent_start = 0
    for m in SENTENCE_SPLIT_RE.finditer(text, 0, start):
        sent_start = m.end()
    sent_end = len(text)
    m_after = SENTENCE_SPLIT_RE.search(text, end)
    if m_after:
        sent_end = m_after.start()

    clause_start = sent_start
    for m in _CLAUSE_SPLIT_SUBJECT_RE.finditer(text, sent_start, start):
        clause_start = m.end()
    clause_end = sent_end
    m_cl_after = _CLAUSE_SPLIT_SUBJECT_RE.search(text, end, sent_end)
    if m_cl_after:
        clause_end = m_cl_after.start()
    return sent_start, sent_end, clause_start, clause_end


def _is_attributed_to_other_subject(
    text: str,
    start: int,
    end: int,
    subject_ctx: dict[str, Any] | None,
    *,
    rule_kind: str = "",
) -> bool:
    """Return True when the local clause attributes the matched claim/price to a non-target subject."""
    if not subject_ctx or rule_kind == "entity_confusion":
        return False
    norm_text = _normalize_apostrophes(text)
    _, _, clause_start, clause_end = _sentence_and_clause_bounds(norm_text, start, end)
    clause = norm_text[clause_start:clause_end]
    clause_before = norm_text[clause_start:start]

    target_pats = subject_ctx.get("target_patterns") or ()
    comp_pats = subject_ctx.get("competitor_patterns") or ()

    # If the target brand appears before the match in this clause, the claim targets the brand.
    if any(p.search(clause_before) for p in target_pats):
        return False

    # Check whether a competitor appears in subject position before the match.
    for cp in comp_pats:
        for cm in cp.finditer(clause_before):
            prefix_to_comp = clause_before[: cm.start()]
            if not _COPULA_BEFORE_SUBJECT_RE.search(prefix_to_comp):
                return True

    # Check whether a generic third-party human/provider subject ("a lawyer", "attorneys", "other tools")
    # appears in subject position before the match (and target brand is not mentioned in the clause).
    if not any(p.search(clause) for p in target_pats):
        for gm in _GENERIC_OTHER_SUBJECT_RE.finditer(clause_before):
            prefix_to_gen = clause_before[: gm.start()]
            if not _COPULA_BEFORE_SUBJECT_RE.search(prefix_to_gen):
                return True

    return False


def _is_benchmark_clause(
    text: str,
    start: int,
    end: int,
    subject_ctx: dict[str, Any] | None,
    *,
    has_benchmark_config: bool = False,
) -> bool:
    """Return True when the clause containing [start, end] refers to the open benchmark rather than commercial product."""
    norm_text = _normalize_apostrophes(text)
    _, _, clause_start, clause_end = _sentence_and_clause_bounds(norm_text, start, end)
    clause = norm_text[clause_start:clause_end]
    bench_pats = (subject_ctx or {}).get("benchmark_patterns") or ()
    if any(p.search(clause) for p in bench_pats):
        return True
    if has_benchmark_config and _BENCHMARK_TERM_RE.search(clause) and not _COMMERCIAL_PRODUCT_TERM_RE.search(clause):
        return True
    return False


def _is_negated_context(text: str, start: int, end: int) -> bool:
    """Return True when the matched span sits inside an explicit negation/disclaimer clause."""
    norm_text = _normalize_apostrophes(text)
    # Look back to the nearest sentence or clause boundary (max 80 chars), preserving dotted brand names.
    window_start = max(0, start - 80)
    prefix = norm_text[window_start:start]
    prefix = _CLAUSE_BOUNDARY_RE.split(prefix)[-1]
    prefix = _INTRO_CONTRAST_RE.sub("", prefix)
    if NEGATION_PREFIX_RE.search(prefix):
        return True
    # Also check immediate trailing negation like "treatment is not checked" or "uploads are unavailable".
    suffix = norm_text[end : min(len(norm_text), end + 45)]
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
    subject_ctx: dict[str, Any] | None = None,
    rule_kind: str = "",
    rule_id: str = "",
    has_benchmark_config: bool = False,
) -> re.Match[str] | None:
    """Find the first non-negated, target-attributed match for a regex or case-insensitive substring pattern."""
    if not text or not pattern:
        return None
    if is_regex:
        _validate_safe_regex(pattern)
    norm_text = _normalize_apostrophes(text)
    norm_pattern = pattern if is_regex else _normalize_apostrophes(pattern)
    try:
        if is_regex:
            compiled = re.compile(norm_pattern, re.IGNORECASE)
        else:
            # Whole-word boundaries when pattern begins/ends with word chars.
            left = r"(?<!\w)" if re.match(r"^\w", norm_pattern) else ""
            right = r"(?!\w)" if re.search(r"\w$", norm_pattern) else ""
            compiled = re.compile(left + re.escape(norm_pattern) + right, re.IGNORECASE)
    except (re.error, OverflowError) as exc:
        raise ValueError(f"Invalid claim pattern {pattern!r}: {exc}") from None
    for match in compiled.finditer(norm_text):
        if negation_aware and _is_negated_context(norm_text, match.start(), match.end()):
            continue
        if _is_attributed_to_other_subject(norm_text, match.start(), match.end(), subject_ctx, rule_kind=rule_kind):
            continue
        if (
            rule_id == "pre_launch_status"
            and has_benchmark_config
            and _is_benchmark_clause(norm_text, match.start(), match.end(), subject_ctx, has_benchmark_config=True)
            and not re.search(r"(?i)\bhas\s+(?:publicly\s+)?launched\b", match.group(0))
        ):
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

        pre_launch_flag = disamb.get("pre_launch")
        if pre_launch_flag is None:
            avail = str(brand_facts.get("availability_status") or "").casefold()
            pre_launch_flag = "pre-launch" in avail or "coming soon" in avail
        if pre_launch_flag:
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


def _parse_benchmark_spec(brand_facts: dict[str, Any]) -> tuple[list[str], str, str]:
    """Return (benchmark_names, benchmark_price_norm, benchmark_price_raw)."""
    names: list[str] = []
    raw_price = ""
    ob = brand_facts.get("open_benchmark")
    if isinstance(ob, dict):
        bname = str(ob.get("name") or "").strip()
        if bname:
            names.append(bname)
        if ob.get("price") is not None and str(ob.get("price")).strip():
            raw_price = str(ob.get("price")).strip()
    pp = brand_facts.get("price_patterns")
    if isinstance(pp, dict):
        pp_bp = pp.get("open_benchmark_price") if pp.get("open_benchmark_price") is not None else pp.get("benchmark_price")
        if pp_bp is not None and str(pp_bp).strip() and not raw_price:
            raw_price = str(pp_bp).strip()
    if not raw_price and brand_facts.get("benchmark_price") is not None:
        raw_price = str(brand_facts.get("benchmark_price")).strip()
    norm_price = _norm_price(raw_price) if raw_price else ""
    return names, norm_price, raw_price


def find_target_prices(
    text: str,
    *,
    subject_ctx: dict[str, Any] | None = None,
) -> list[tuple[re.Match[str], str]]:
    """Find non-negated, target-attributed price mentions in text."""
    norm_text = _normalize_apostrophes(text)
    out: list[tuple[re.Match[str], str]] = []
    for m in PRICE_RE.finditer(norm_text):
        norm_p = _norm_price(m.group(0))
        if not norm_p:
            continue
        if _is_negated_context(norm_text, m.start(), m.end()):
            continue
        if _is_attributed_to_other_subject(norm_text, m.start(), m.end(), subject_ctx):
            continue
        out.append((m, norm_p))
    return out


def _canonical_fact_specs(brand_facts):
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
    return canonical_specs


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

    aliases = [str(a).strip() for a in _require_list(brand_facts.get("aliases"), "brand_facts.aliases") if str(a).strip()]
    raw_competitors = _require_list(brand_facts.get("competitors"), "brand_facts.competitors")
    benchmark_names, benchmark_price_norm, benchmark_price_raw = _parse_benchmark_spec(brand_facts)
    has_benchmark_config = bool(benchmark_names or benchmark_price_norm)
    subject_ctx = _build_subject_context(
        brand=brand_clean,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=raw_competitors,
        benchmark_names=benchmark_names,
    )

    rules = _compile_rules(brand_facts)
    expected_prices_norm, expected_prices_raw, forbidden_prices_norm = _parse_price_spec(brand_facts)

    wrong_claims: list[dict[str, Any]] = []
    answers_with_wrong: set[int] = set()

    # Canonical claims / required facts coverage tracking (deduplicated by id, keeping first occurrence).
    canonical_specs = _canonical_fact_specs(brand_facts)
    canonical_affirmed = {spec["id"]: 0 for spec in canonical_specs}
    canonical_contradicted = {spec["id"]: 0 for spec in canonical_specs}

    measurable_answers = 0
    for idx, row in enumerate(answers):
        require(isinstance(row, dict), f"answers[{idx}] must be an object")
        prompt = string(row.get("prompt"), f"answers[{idx}].prompt").strip()
        engine = string(row.get("engine", "unknown"), f"answers[{idx}].engine").strip()
        text = str(row.get("answer", ""))
        if text.strip():
            measurable_answers += 1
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
                subject_ctx=subject_ctx,
                rule_kind=str(rule.get("kind") or ""),
                rule_id=str(rule["id"]),
                has_benchmark_config=has_benchmark_config,
            )
            url_hit = None
            if rule.get("kind") == "entity_confusion" and rule.get("confused_domain"):
                cdom = rule["confused_domain"]
                for u in cited_clean:
                    if _host_matches(u, [cdom]):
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

        # 2. Check prices against expected / forbidden / open_benchmark price patterns (subject- & negation-aware).
        if expected_prices_norm or forbidden_prices_norm or benchmark_price_norm:
            seen_bad_prices: set[str] = set()
            for m, norm_p in find_target_prices(text, subject_ctx=subject_ctx):
                if norm_p in seen_bad_prices:
                    continue
                is_bench = bool(benchmark_price_norm) and _is_benchmark_clause(
                    text, m.start(), m.end(), subject_ctx, has_benchmark_config=True
                )
                if is_bench:
                    if norm_p != benchmark_price_norm:
                        seen_bad_prices.add(norm_p)
                        answers_with_wrong.add(idx)
                        bname = benchmark_names[0] if benchmark_names else f"{brand_clean} open benchmark"
                        wrong_claims.append(
                            {
                                "index": idx,
                                "engine": engine,
                                "prompt": prompt,
                                "rule_id": "benchmark_price",
                                "severity": "high",
                                "matched_text": m.group(0),
                                "snippet": _extract_snippet(text, m.start(), m.end()),
                                "expected_truth": f"Open benchmark {bname} is {benchmark_price_raw}.",
                                "pattern": m.group(0),
                                "is_regex": False,
                                "negation_aware": True,
                                "confused_domain": "",
                                "cited_urls": cited_clean,
                                "third_party_cited_urls": third_party,
                            }
                        )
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
                            "negation_aware": True,
                            "confused_domain": "",
                            "cited_urls": cited_clean,
                            "third_party_cited_urls": third_party,
                        }
                    )

        # 3. Track canonical fact coverage across answers (negation-aware: affirmed vs contradicted vs absent).
        norm_text = _normalize_apostrophes(text)
        for spec in canonical_specs:
            affirmed = False
            contradicted_match: tuple[re.Match[str], str] | None = None
            for pat in spec["patterns"]:
                norm_pat = _normalize_apostrophes(pat)
                pat_re = _whole_word_pattern(norm_pat)
                pat_is_negative = bool(NEGATION_PREFIX_RE.search(norm_pat))
                for m in pat_re.finditer(norm_text):
                    if _is_attributed_to_other_subject(norm_text, m.start(), m.end(), subject_ctx):
                        continue
                    if pat_is_negative:
                        prefix_before = _CLAUSE_BOUNDARY_RE.split(norm_text[max(0, m.start() - 60) : m.start()])[-1]
                        if _DOUBLE_NEG_PREFIX_RE.search(prefix_before):
                            if contradicted_match is None:
                                contradicted_match = (m, pat)
                        else:
                            affirmed = True
                            break
                    else:
                        if _is_negated_context(norm_text, m.start(), m.end()):
                            if contradicted_match is None:
                                contradicted_match = (m, pat)
                        else:
                            affirmed = True
                            break
                if affirmed:
                    break
            if affirmed:
                canonical_affirmed[spec["id"]] += 1
            elif contradicted_match is not None:
                canonical_contradicted[spec["id"]] += 1
                cm, cpat = contradicted_match
                answers_with_wrong.add(idx)
                wrong_claims.append(
                    {
                        "index": idx,
                        "engine": engine,
                        "prompt": prompt,
                        "rule_id": f"contradicted_fact_{spec['id']}",
                        "severity": "high",
                        "matched_text": cm.group(0),
                        "snippet": _extract_snippet(text, cm.start(), cm.end()),
                        "expected_truth": spec["claim"],
                        "pattern": cpat,
                        "is_regex": False,
                        "negation_aware": False,
                        "confused_domain": "",
                        "cited_urls": cited_clean,
                        "third_party_cited_urls": third_party,
                    }
                )

    total = len(answers)
    accurate_answers = measurable_answers - len(answers_with_wrong)
    fact_accuracy_pct = round(100.0 * max(0, accurate_answers) / measurable_answers, 1) if measurable_answers else None

    coverage = [
        {
            "id": spec["id"],
            "claim": spec["claim"],
            "matched_answers": canonical_affirmed[spec["id"]],
            "affirmed_answers": canonical_affirmed[spec["id"]],
            "contradicted_answers": canonical_contradicted[spec["id"]],
            "absent_answers": max(0, total - canonical_affirmed[spec["id"]] - canonical_contradicted[spec["id"]]),
            "total_answers": total,
            "coverage_pct": round(100.0 * canonical_affirmed[spec["id"]] / total, 1) if total else 0.0,
        }
        for spec in canonical_specs
    ]

    return {
        "brand": brand_clean,
        "domain": domain,
        "brand_hosts": list(hosts),
        "brand_aliases": list(aliases),
        "competitors": list(raw_competitors),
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
    brand: str = "",
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
    timeout: float = 15.0,
    max_live_fetches: int = 10,
) -> dict[str, Any]:
    """Trace wrong claims back to the cited pages that seeded them (offline-first; optional SSRF-safe live fetch)."""
    brand_name = str(brand or "").strip()
    hosts = [str(h).strip().casefold() for h in brand_hosts if str(h).strip()]
    aliases = [str(a).strip() for a in brand_aliases if str(a).strip()]
    comp_list = list(competitors)
    if isinstance(wrong_claims, dict):
        if not brand_name:
            brand_name = str(wrong_claims.get("brand") or "").strip()
        dom = str(wrong_claims.get("domain") or "").strip().casefold()
        if dom and dom not in hosts:
            hosts.append(dom)
        raw_rep_hosts = (
            wrong_claims.get("brand_hosts")
            if wrong_claims.get("brand_hosts") is not None
            else wrong_claims.get("hosts")
        )
        for h in _require_list(raw_rep_hosts, "wrong_claims.brand_hosts"):
            hc = str(h).strip().casefold()
            if hc and hc not in hosts:
                hosts.append(hc)
        for a in _require_list(wrong_claims.get("brand_aliases") or wrong_claims.get("aliases"), "wrong_claims.brand_aliases"):
            ac = str(a).strip()
            if ac and ac not in aliases:
                aliases.append(ac)
        if not comp_list and wrong_claims.get("competitors"):
            comp_list = _require_list(wrong_claims.get("competitors"), "wrong_claims.competitors")
        claims_list = wrong_claims.get("wrong_claims", [])
    else:
        claims_list = wrong_claims
    require(isinstance(claims_list, list), "wrong_claims must be a list or check_ground_truth_facts report")

    subject_ctx = _build_subject_context(
        brand=brand_name,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=comp_list,
    )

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

            # Lookalike URL match uses parsed hostname exclusively (never path substring).
            is_lookalike_url = bool(confused_domain and _host_matches(u_str, [confused_domain]))
            if page_text is None and not is_lookalike_url:
                untraced_urls.add(u_str)
                continue

            inspected_urls.add(nk)
            excerpt: str | None = None
            rule_kind = "entity_confusion" if rule_id.startswith("entity_confusion_") else ""
            if page_text is not None:
                m = None
                if pattern:
                    m = _find_match(
                        page_text,
                        pattern,
                        is_regex=is_regex,
                        negation_aware=neg_aware,
                        subject_ctx=subject_ctx,
                        rule_kind=rule_kind,
                        rule_id=rule_id,
                    )
                if m is None and matched_text and matched_text != pattern:
                    m = _find_match(
                        page_text,
                        matched_text,
                        is_regex=False,
                        negation_aware=neg_aware,
                        subject_ctx=subject_ctx,
                        rule_kind=rule_kind,
                        rule_id=rule_id,
                    )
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
        acc_val = report["fact_accuracy_pct"]
        acc_disp = "n/a" if acc_val is None else f"{acc_val}%"
        lines.append(
            f"Fact accuracy: **{acc_disp}** "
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
        brand_hosts=fact_report.get("brand_hosts", ()),
        max_live_fetches=int(args.max_live_fetches),
    )
    combined = {**fact_report, **trace_report}
    inputs = [args.answers_json, args.facts] + ([args.pages] if args.pages else [])
    emit(args, combined, render_claim_trace_markdown(combined), inputs=tuple(inputs))
    return 0
