"""Standalone offline AI-search audit upgrades for geo-seo-mcp (stdlib-only, zero network)."""

from __future__ import annotations

import html
import math
import re
from collections import Counter, defaultdict
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# Shared validation & text helpers
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[a-z0-9]+")
_PRICE_RE = re.compile(r"\$\s?\d(?:[\d,]*\d)?(?:\.\d{1,2})?")
_MAX_CITED_PAGES = 200
_MAX_CITED_PAGE_CHARS = 200_000
_MAX_CRAWL_PAGES = 500
_MAX_CRAWL_HTML_CHARS = 500_000
_MAX_BRAND_FACTS_LIST = 200
_MAX_SNAPSHOT_ROWS = 500
_MAX_CITED_ENTRIES = 500
_MAX_IDENTIFIERS = 64

_MCP_REGEX_DISALLOWED_MSG = "Regex patterns (is_regex=true) are disallowed in MCP tools; use literal substring matching."


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_list(value: Any, label: str, *, max_items: int | None = _MAX_BRAND_FACTS_LIST) -> list[Any]:
    if value is None:
        return []
    _require(isinstance(value, (list, tuple)), f"{label} must be a list")
    if max_items is not None:
        _require(len(value) <= max_items, f"{label} exceeds maximum of {max_items} items")
    return list(value)


def _parse_finite_pct(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} must be a finite number")
    return num


def _safe_url_hostname(raw_url: str) -> str:
    try:
        return (urlsplit(str(raw_url or "")).hostname or "").casefold()
    except ValueError:
        return ""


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


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(value).casefold()).strip("_")
    return cleaned[:48] or "rule"


def _normalize_ws(text: str) -> str:
    return " ".join(str(text or "").split())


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


def _whole_word_regex(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Entity extraction, recommendation/rank classification & branded detection
# ---------------------------------------------------------------------------

_LIST_ITEM_RE = re.compile(r"^\s*(?:(?:\d{1,2}[.)]|[-*•])\s+|#{1,4}\s+)")
_AVOID_HEADING_RE = re.compile(
    r"(?i)^\s*(?:#{1,4}\s+|\*\*|\d+[.)]\s+)?(?:what\s+to\s+avoid|not\s+recommended|avoid|"
    r"cons|drawbacks|limitations|warnings?|red\s+flags?)\b"
)
_POS_HEADING_RE = re.compile(
    r"(?i)^\s*(?:#{1,4}\s+|\*\*)"
    r"(?:top|best|recommended|alternatives?|options?|tools?|picks?|pros|summary|overview)\b"
)
_RECOMMEND_CUE_RE = re.compile(
    r"(?i)\b(?:recommend(?:ed|s|ing)?|top\s+(?:pick|choice|option|tool)|"
    r"best\s+(?:option|choice|tool|pick|overall|for)|great\s+(?:option|choice|tool|pick|for)|"
    r"strong\s+(?:option|choice|pick)|solid\s+(?:option|choice|pick)|good\s+(?:option|choice|fit)|"
    r"standout|worth\s+(?:considering|trying|looking\s+into)|consider\s+(?:using\s+)?|"
    r"try\s+|check\s+out|look\s+into|go\s+with|ideal\s+for|well[- ]suited\s+for|"
    r"leading\s+(?:option|tool|platform|choice|provider)|popular\s+(?:option|choice|tool)|"
    r"preferred\s+(?:option|choice|tool)|favorite|first\s+choice|number\s+one|#1|"
    r"you\s+(?:can|should)\s+use|start\s+with)\b"
)
_UNKNOWN_BRAND_RE = re.compile(
    r"(?i)\b(?:do\s+not|don't|cannot|can't|unable\s+to|no\s+verified|little\s+public|"
    r"not\s+familiar\s+with|no\s+information\s+(?:about|on)|could\s+not\s+find)\b"
)
_NEG_PRE_ENTITY_RE = re.compile(
    r"(?i)(?:\b(?:avoid|skip|steer\s+clear\s+of|stay\s+away\s+from|beware\s+of|watch\s+out\s+for|"
    r"do\s+not\s+use|don't\s+use|never\s+use|not\s+use|"
    r"(?:do\s+not|don't|would\s+not|wouldn't|cannot|can't|never)\s+recommend(?:ing)?|"
    r"not\s+recommend(?:ing|ed)?|instead\s+of|rather\s+than|unlike|as\s+opposed\s+to|in\s+contrast\s+to)\s+(?:using\s+)?(?:the\s+)?|,\s*not\s+)$"
)
_NEG_POST_ENTITY_RE = re.compile(
    r"(?i)^(?:\s*,?\s*(?:which|that))?\s*(?:is|are|was|were|would\s+be|may\s+be|appears?\s+to\s+be|seems?\s+to\s+be)?\s*"
    r"(?:not\s+recommended|not\s+ideal|not\s+suitable|not\s+worth|not\s+a\s+good\s+(?:choice|fit|option)|"
    r"to\s+be\s+avoided|should\s+be\s+avoided|a\s+scam|fraudulent|unreliable|untrustworthy|"
    r"outdated|suspicious|falls?\s+short|poor\s+choice|worst\s+option)\b"
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_POS_SENTIMENT_RE = re.compile(
    r"(?i)\b(?:legit(?:imate)?|reputable|transparent|credible|helpful|verified|"
    r"reliable|trustworthy|trusted|well[- ]regarded|recommended|strong\s+option|solid\s+choice)\b"
)
_NEG_SENTIMENT_RE = re.compile(
    r"(?i)\b(?:scam|fraud(?:ulent)?|unreliable|untrustworthy|suspicious|misleading|"
    r"not\s+recommended|avoid|fake|sketchy|unverified\s+scam)\b"
)
_NEGATED_NEG_SENTIMENT_RE = re.compile(
    r"(?i)\b(?:not\s+a\s+scam|no\s+evidence\s+of\s+(?:a\s+)?(?:scam|fraud)|not\s+fraudulent|not\s+fake)\b"
)
_SENTENCE_INITIAL_PRODUCT_FOLLOW_RE = re.compile(
    r"^(?:\s*[:—–]|\s+-\s+|\s*\(|\s+(?:costs?|pricing|prices?|plans?|offers?|provides?|helps?|"
    r"supports?|features?|integrates?|is\s+(?:a|an|the)\s+(?:\w+\s+){0,3}"
    r"(?:tool|app|application|platform|software|service|company|startup|product|solution|provider|benchmark|database|checker)))",
    re.IGNORECASE,
)


def _is_plain_single_word(term: str) -> bool:
    cleaned = term.strip()
    if not cleaned or not cleaned.isalpha():
        return False
    if any(ch.isupper() for ch in cleaned[1:]):
        return False
    return True


def _is_prose_sentence_start(text: str, pos: int) -> bool:
    if pos == 0:
        return True
    before = text[:pos]
    if before.endswith(("**", "__", "`", "[")):
        return False
    line_start = before.rfind("\n") + 1
    line_prefix = before[line_start:]
    if _LIST_ITEM_RE.match(line_prefix):
        return False
    if not line_prefix.strip():
        return True
    return bool(re.search(r"[.!?]\s+$", line_prefix))


def _normalize_entities(
    brand: str,
    *,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add_entity(
        name: str,
        *,
        domains: list[str],
        aliases: list[str],
        is_target: bool,
    ) -> None:
        clean_name = name.strip()
        if not clean_name:
            return
        key = clean_name.casefold()
        if key in seen:
            return
        seen.add(key)
        clean_domains = []
        for d in domains:
            ds = str(d).strip().casefold().lstrip(".")
            if ds and ds not in clean_domains:
                clean_domains.append(ds)
        if "." in clean_name and " " not in clean_name:
            nd = clean_name.casefold()
            if nd not in clean_domains:
                clean_domains.append(nd)
        clean_aliases = []
        for a in aliases:
            as_ = str(a).strip()
            if as_ and as_.casefold() != key and as_ not in clean_aliases:
                clean_aliases.append(as_)
        entities.append(
            {
                "name": clean_name,
                "domain": clean_domains[0] if clean_domains else "",
                "domains": clean_domains,
                "aliases": clean_aliases,
                "is_target": is_target,
            }
        )

    _add_entity(
        brand,
        domains=[str(h) for h in brand_hosts],
        aliases=[str(a) for a in brand_aliases],
        is_target=True,
    )

    for idx, comp in enumerate(competitors):
        if isinstance(comp, str):
            _add_entity(comp, domains=[], aliases=[], is_target=False)
        elif isinstance(comp, dict):
            cname = _require_str(comp.get("name"), f"competitors[{idx}].name").strip()
            cdomains: list[str] = []
            if comp.get("domain"):
                cdomains.append(str(comp["domain"]))
            for d in _require_list(comp.get("domains"), f"competitors[{idx}].domains"):
                cdomains.append(str(d))
            caliases = [str(a) for a in _require_list(comp.get("aliases"), f"competitors[{idx}].aliases")]
            _add_entity(cname, domains=cdomains, aliases=caliases, is_target=False)
        else:
            raise ValueError(f"competitors[{idx}] must be a string or object")

    return entities


def _find_entity_spans(
    text: str,
    entity: dict[str, Any],
    *,
    strict_single_word_case: bool = True,
) -> list[tuple[int, int, str]]:
    if not text:
        return []

    unambiguous_terms: list[str] = []
    plain_single_terms: list[str] = []

    for dom in entity["domains"]:
        if dom not in unambiguous_terms:
            unambiguous_terms.append(dom)

    for term in [entity["name"], *entity["aliases"]]:
        if strict_single_word_case and _is_plain_single_word(term):
            if term not in plain_single_terms:
                plain_single_terms.append(term)
        else:
            if term not in unambiguous_terms:
                unambiguous_terms.append(term)

    strong_spans: list[tuple[int, int, str]] = []
    for term in unambiguous_terms:
        for m in _whole_word_regex(term).finditer(text):
            strong_spans.append((m.start(), m.end(), m.group(0)))

    sentence_initial_candidates: list[tuple[int, int, str]] = []
    for term in plain_single_terms:
        for m in _whole_word_regex(term).finditer(text):
            tok = m.group(0)
            if not any(ch.isupper() for ch in tok):
                continue
            is_title_only = tok[0].isupper() and (len(tok) == 1 or tok[1:].islower())
            if is_title_only and _is_prose_sentence_start(text, m.start()):
                trailing = text[m.end() : min(len(text), m.end() + 80)]
                if _SENTENCE_INITIAL_PRODUCT_FOLLOW_RE.match(trailing):
                    strong_spans.append((m.start(), m.end(), tok))
                else:
                    sentence_initial_candidates.append((m.start(), m.end(), tok))
            else:
                strong_spans.append((m.start(), m.end(), tok))

    all_spans = list(strong_spans)
    if strong_spans and sentence_initial_candidates:
        all_spans.extend(sentence_initial_candidates)

    all_spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    deduped: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, tok in all_spans:
        if start >= last_end:
            deduped.append((start, end, tok))
            last_end = end
    return deduped


def _avoid_line_flags(lines: list[str]) -> list[bool]:
    flags: list[bool] = []
    in_avoid = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            flags.append(in_avoid)
            continue
        if _AVOID_HEADING_RE.match(stripped) and (
            stripped.startswith("#") or stripped.endswith(":") or stripped.startswith("**")
        ):
            in_avoid = True
        elif _POS_HEADING_RE.match(stripped):
            in_avoid = False
        flags.append(in_avoid)
    return flags


def _normalize_apostrophes(text: str) -> str:
    return str(text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _normalize_markdown_links(text: str) -> str:
    """Normalize Markdown links [label](url) so label/URL pairs don't skew span ranking or negation."""
    def _repl(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        url = match.group(2).strip()
        host = _safe_url_hostname(url)
        host_stem = host[4:] if host.startswith("www.") else host
        host_stem = host_stem.split(".", 1)[0] if "." in host_stem else host_stem
        low_label = label.casefold()
        if label and (
            (host and host in low_label)
            or (host_stem and len(host_stem) >= 3 and host_stem in low_label)
        ):
            return label
        return f"{label} ({url})" if label else url

    return _MD_LINK_RE.sub(_repl, text)


def _clause_around(text: str, start: int, end: int) -> tuple[str, str, str]:
    left_bound = 0
    for sep in (". ", "! ", "? ", "; ", "\n"):
        pos = text.rfind(sep, 0, start)
        if pos != -1:
            left_bound = max(left_bound, pos + len(sep))
    for pivot in (
        ", but ",
        " but ",
        ", however, ",
        " however ",
        ", though ",
        ", although ",
        ", instead ",
        " whereas ",
        " while ",
    ):
        pos = text.casefold().rfind(pivot, left_bound, start)
        if pos != -1:
            left_bound = max(left_bound, pos + len(pivot))

    right_bound = len(text)
    for sep in (". ", "! ", "? ", "; ", "\n"):
        pos = text.find(sep, end)
        if pos != -1:
            right_bound = min(right_bound, pos)
    for pivot in (
        ", but ",
        " but ",
        ", however, ",
        " however ",
        ", though ",
        ", although ",
        ", instead ",
        " whereas ",
        " while ",
    ):
        pos = text.casefold().find(pivot, end, right_bound)
        if pos != -1:
            right_bound = min(right_bound, pos)

    return text[left_bound:start], text[left_bound:right_bound], text[end:right_bound]


def _classify_span(
    text: str,
    lines: list[str],
    line_starts: list[int],
    avoid_flags: list[bool],
    start: int,
    end: int,
) -> tuple[bool, bool]:
    line_idx = 0
    for idx, ls in enumerate(line_starts):
        if ls <= start:
            line_idx = idx
        else:
            break
    line_text = lines[line_idx] if line_idx < len(lines) else ""
    in_avoid = avoid_flags[line_idx] if line_idx < len(avoid_flags) else False
    col = start - line_starts[line_idx]

    before, clause, after = _clause_around(text, start, end)

    if in_avoid:
        return False, True
    if _NEG_PRE_ENTITY_RE.search(before.rstrip(" *\"'`(:—-[") + " "):
        return False, True
    if re.search(
        r"(?i)\b(?:do\s+not|don't|would\s+not|wouldn't|cannot|can't|never)\s+recommend\b(?:[^.!?\n;]|\.(?=\w)){0,60}$",
        before,
    ):
        return False, True
    if re.search(
        r"(?i)\b(?:avoid|skip|steer\s+clear\s+of|stay\s+away\s+from|do\s+not\s+use|don't\s+use|never\s+use)\b(?:[^.!?\n;,]|\.(?=\w)){0,60}$",
        before,
    ):
        return False, True
    if _NEG_POST_ENTITY_RE.match(after.lstrip(" *\"'`) ]")):
        return False, True
    if re.search(
        r"(?i)\b(?:prefer|choose|pick|recommend|use)\s+(?:[^.;!?\n]|\.(?=\w)){1,60}\s+over\s+$",
        before.rstrip(" *\"'`([") + " ",
    ):
        return False, True

    if _UNKNOWN_BRAND_RE.search(clause):
        return False, False

    if _RECOMMEND_CUE_RE.search(clause):
        return True, False
    if _LIST_ITEM_RE.match(line_text) and col <= 90:
        return True, False

    return False, False


def extract_entity_signals(
    text: str,
    *,
    brand: str,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
    strict_single_word_case: bool = True,
) -> list[dict[str, Any]]:
    """Extract deterministic mention, recommendation, rank position, and first_pick across tracked entities."""
    entities = _normalize_entities(
        brand,
        brand_hosts=brand_hosts,
        brand_aliases=brand_aliases,
        competitors=competitors,
    )
    raw = _normalize_markdown_links(_normalize_apostrophes(str(text or "")))
    lines = raw.splitlines() or [""]
    line_starts: list[int] = []
    offset = 0
    for line in raw.splitlines(keepends=True):
        line_starts.append(offset)
        offset += len(line)
    if not line_starts:
        line_starts = [0]
    avoid_flags = _avoid_line_flags(lines)

    results: list[dict[str, Any]] = []
    for ent in entities:
        spans = _find_entity_spans(raw, ent, strict_single_word_case=strict_single_word_case)
        mentioned = bool(spans)
        rec_offsets: list[int] = []
        neg_count = 0
        for s, e, _ in spans:
            is_rec, is_neg = _classify_span(raw, lines, line_starts, avoid_flags, s, e)
            if is_rec:
                rec_offsets.append(s)
            if is_neg:
                neg_count += 1
        recommended = bool(rec_offsets)
        first_mention_offset = spans[0][0] if spans else None
        first_rec_offset = rec_offsets[0] if rec_offsets else None
        negative_only = mentioned and (neg_count == len(spans)) and not recommended
        results.append(
            {
                "name": ent["name"],
                "domain": ent["domain"],
                "is_target": ent["is_target"],
                "mentioned": mentioned,
                "recommended": recommended,
                "negative_only": negative_only,
                "position": None,
                "first_pick": False,
                "first_mention_offset": first_mention_offset,
                "first_rec_offset": first_rec_offset,
            }
        )

    present = [r for r in results if r["mentioned"]]
    present.sort(
        key=lambda r: (
            0 if r["recommended"] else 1,
            r["first_rec_offset"] if r["recommended"] else r["first_mention_offset"],
            r["name"].casefold(),
        )
    )
    for rank, item in enumerate(present, start=1):
        item["position"] = rank
        item["first_pick"] = rank == 1 and item["recommended"]

    return results


def is_branded_prompt(
    prompt: str,
    *,
    brand: str,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    explicit_branded: Any = None,
) -> bool:
    """Determine whether a prompt is branded via explicit boolean or whole-word/domain brand match."""
    if isinstance(explicit_branded, bool):
        return explicit_branded
    prompt_str = str(prompt or "")
    if not prompt_str.strip():
        return False
    terms: list[str] = [brand.strip()]
    for h in brand_hosts:
        hs = str(h).strip()
        if hs and hs not in terms:
            terms.append(hs)
    for a in brand_aliases:
        as_ = str(a).strip()
        if as_ and as_ not in terms:
            terms.append(as_)
    for term in terms:
        if term and _whole_word_regex(term).search(prompt_str):
            return True
    return False


def classify_branded_sentiment(text: str, target_signal: dict[str, Any]) -> str:
    """Classify branded answer sentiment deterministically into positive, negative, or neutral."""
    raw = _normalize_apostrophes(str(text or ""))
    if target_signal.get("negative_only"):
        return "negative"
    has_pos = bool(target_signal.get("recommended"))
    has_neg = False
    for m in _POS_SENTIMENT_RE.finditer(raw):
        if _is_negated_context(raw, m.start(), m.end()):
            has_neg = True
        else:
            has_pos = True
    for m in _NEG_SENTIMENT_RE.finditer(raw):
        window = raw[max(0, m.start() - 25) : min(len(raw), m.end() + 10)]
        if _NEGATED_NEG_SENTIMENT_RE.search(window):
            continue
        if _is_negated_context(raw, m.start(), m.end()):
            continue
        has_neg = True
    if has_neg and not has_pos:
        return "negative"
    if has_pos and not has_neg:
        return "positive"
    return "neutral"


# ---------------------------------------------------------------------------
# Tool 1: aeo_trace_wrong_claims (ground-truth fact-check + cited-page trace)
# ---------------------------------------------------------------------------

_CLAUSE_BOUNDARY_RE = re.compile(
    r"(?:\.(?:\s|$)|[;!?\n]|,\s*(?:and|while|though|yet)\b|\b(?:but|however|whereas)\b|(?<!\bnot\s)(?<!n't\s)\byet\b)",
    re.IGNORECASE,
)
_SUFFIX_BOUNDARY_RE = re.compile(r"(?:\.(?:\s|$)|[;!?\n,])")
_NEGATION_PREFIX_RE = re.compile(
    r"(?i)\b(?:not|never|neither|nor|isn't|aren't|wasn't|weren't|"
    r"doesn't|don't|didn't|cannot|can't|won't|no|without|unlike|"
    r"distinct\s+from|separate\s+from|do\s+not\s+confuse|"
    r"not\s+to\s+be\s+confused|not\s+affiliated\s+with|unrelated\s+to|"
    r"rather\s+than|instead\s+of|does\s+not|do\s+not|is\s+not|are\s+not)\b"
)
_SUBJECT_CLAUSE_BOUNDARY_RE = re.compile(
    r"(?:\.(?:\s+|$)|[;!?\n]|,\s*(?:and|while|though|yet)\b|\b(?:but|however|whereas|while)\b|(?<!\bnot\s)(?<!n't\s)\byet\b)",
    re.IGNORECASE,
)
_ANAPHORA_START_RE = re.compile(
    r"(?i)^\s*(?:it|its|they|their|this|that|these|those|"
    r"the\s+(?:tool|app|application|platform|service|software|product|site|website|company|provider|publisher|benchmark|system|offering|pricing|plan|package)|"
    r"pricing|prices?|priced|cost|costs|plans?|packages?|uploads?|citations?|treatment|records?|"
    r"unlike|although|though|additionally|furthermore|moreover|also|overall|note)\b"
)
_THIRD_PARTY_SUBJECT_RE = re.compile(
    r"(?i)\b(?:(?:a|an|the|private|criminal|defense|hired|typical|traditional|local|licensed|oklahoma)\s+)?"
    r"(?:lawyers?|attorneys?|law\s+firms?|legal\s+counsel|competitors?|rivals?|consultants?|paralegals?|"
    r"westlaw|lexis(?:nexis)?|casetext|cocounsel|clearbrief|vlex|fastcase|harvey|paxton|justia|findlaw)\b"
)
_CAP_SUBJECT_START_RE = re.compile(r"^\s*([A-Z][A-Za-z0-9.-]{1,40})\b")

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
    r"|predictive\s+(?:sentencing|ai|analytics|outcomes?|scor(?:e|es|ing)))\b"
)
_BUILTIN_RULE_PATTERNS_BY_ID: dict[str, str] = {
    "not_a_law_firm": _BUILTIN_NOT_A_LAW_FIRM_PAT,
    "no_legal_advice": _BUILTIN_NO_LEGAL_ADVICE_PAT,
    "no_attorney_client_privilege": _BUILTIN_NO_PRIVILEGE_PAT,
    "oklahoma_ora_not_foia": _BUILTIN_OK_ORA_PAT,
    "treatment_not_checked": _BUILTIN_TREATMENT_PAT,
    "uploads_gated": _BUILTIN_UPLOADS_GATED_PAT,
    "pre_launch_status": _BUILTIN_PRE_LAUNCH_PAT,
    "no_predictive_scoring": _BUILTIN_NO_PREDICTIVE_PAT,
}
_BUILTIN_FACT_PATTERNS = frozenset(_BUILTIN_RULE_PATTERNS_BY_ID.values())

_DIRECTORY_HOSTS = frozenset(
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


class _ClaimTextExtractor(HTMLParser):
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


def _feed_html(parser: HTMLParser, html_text: str) -> None:
    try:
        parser.feed(html_text)
        parser.close()
    except (AssertionError, RecursionError, ValueError) as exc:
        raise ValueError("Malformed or excessively nested markup") from exc


def _strip_html_text(content: str) -> str:
    raw = str(content or "")
    if "<" not in raw or ">" not in raw:
        return " ".join(raw.split())
    parser = _ClaimTextExtractor()
    _feed_html(parser, raw)
    return parser.text()


def _norm_trace_url_key(url: str) -> str:
    raw = str(url).strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").casefold()
        path = parsed.path.rstrip("/") or "/"
        query = f"?{parsed.query}" if parsed.query else ""
        scheme = parsed.scheme.casefold() or "https"
        if host:
            return f"{scheme}://{host}{path}{query}"
    except ValueError:
        pass
    return raw.rstrip("/")


def _extract_snippet(text: str, start: int, end: int, radius: int = 90) -> str:
    if not text:
        return ""
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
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
    norm = _normalize_apostrophes(text)
    window_start = max(0, start - 80)
    prefix = norm[window_start:start]
    prefix = _CLAUSE_BOUNDARY_RE.split(prefix)[-1]
    if _NEGATION_PREFIX_RE.search(prefix):
        return True
    suffix = norm[end : min(len(norm), end + 45)]
    suffix = _SUFFIX_BOUNDARY_RE.split(suffix)[0]
    return bool(
        re.search(
            r"(?i)^\s*(?:is|are|was|were)?\s*(?:not\s+(?:checked|available|open|supported|provided|offered|affiliated|created)|"
            r"unavailable|waitlist[- ]?gated|unchecked)",
            suffix,
        )
    )


def _build_target_subject_terms(
    brand: str,
    *,
    hosts: list[str] | tuple[str, ...] = (),
    aliases: list[str] | tuple[str, ...] = (),
) -> list[str]:
    terms: list[str] = []

    def _add(term: str) -> None:
        cleaned = str(term or "").strip()
        if cleaned and cleaned.casefold() not in {t.casefold() for t in terms}:
            terms.append(cleaned)
        if "." in cleaned and " " not in cleaned:
            stem = cleaned.split(".", 1)[0]
            if len(stem) >= 3 and stem.casefold() not in {t.casefold() for t in terms}:
                terms.append(stem)

    _add(brand)
    for h in hosts:
        h_clean = str(h or "").strip()
        if h_clean.casefold().startswith("www."):
            h_clean = h_clean[4:]
        _add(h_clean)
    for a in aliases:
        _add(str(a))
    return terms


def _extract_competitor_terms(competitors: list[Any] | tuple[Any, ...] = ()) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        cleaned = str(term or "").strip()
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            terms.append(cleaned)

    for comp in competitors:
        if isinstance(comp, str):
            _add(comp)
        elif isinstance(comp, dict):
            if comp.get("name"):
                _add(str(comp["name"]))
            if comp.get("domain"):
                _add(str(comp["domain"]))
            for d in comp.get("domains") or ():
                _add(str(d))
            for a in comp.get("aliases") or ():
                _add(str(a))
    return terms


def is_attributed_to_other_subject(
    text: str,
    start: int,
    end: int,
    *,
    target_terms: list[str] | tuple[str, ...] = (),
    competitor_terms: list[str] | tuple[str, ...] = (),
) -> bool:
    """Return True when the local clause clearly attributes the match to another subject, not target."""
    if not text or not target_terms:
        return False
    norm = _normalize_apostrophes(text)

    # Locate local clause boundaries around [start, end)
    left_bound = 0
    for m in _SUBJECT_CLAUSE_BOUNDARY_RE.finditer(norm, 0, start):
        left_bound = m.end()
    right_bound = len(norm)
    m_right = _SUBJECT_CLAUSE_BOUNDARY_RE.search(norm, end)
    if m_right is not None:
        right_bound = m_right.start()

    clause = norm[left_bound:right_bound]
    clause_before = norm[left_bound:start]

    target_in_clause = any(_whole_word_regex(t).search(clause) for t in target_terms if t)
    if target_in_clause:
        return False

    if competitor_terms and any(_whole_word_regex(c).search(clause_before) for c in competitor_terms if c):
        return True

    if _ANAPHORA_START_RE.match(clause_before):
        return False

    if _THIRD_PARTY_SUBJECT_RE.search(clause_before):
        return True

    m_cap = _CAP_SUBJECT_START_RE.match(clause_before)
    if m_cap is not None:
        target_elsewhere = any(_whole_word_regex(t).search(norm) for t in target_terms if t)
        if target_elsewhere:
            return True

    return False


def find_claim_match(
    text: str,
    pattern: str,
    *,
    is_regex: bool = False,
    negation_aware: bool = True,
    target_terms: list[str] | tuple[str, ...] = (),
    competitor_terms: list[str] | tuple[str, ...] = (),
) -> re.Match[str] | None:
    if not text or not pattern:
        return None
    if is_regex and pattern not in _BUILTIN_FACT_PATTERNS:
        raise ValueError(_MCP_REGEX_DISALLOWED_MSG)
    norm_text = _normalize_apostrophes(text)
    norm_pattern = pattern if is_regex else _normalize_apostrophes(pattern)
    try:
        if is_regex:
            compiled = re.compile(norm_pattern, re.IGNORECASE)
        else:
            left = r"(?<!\w)" if re.match(r"^\w", norm_pattern) else ""
            right = r"(?!\w)" if re.search(r"\w$", norm_pattern) else ""
            compiled = re.compile(left + re.escape(norm_pattern) + right, re.IGNORECASE)
    except (re.error, OverflowError) as exc:
        raise ValueError(f"Invalid claim pattern {pattern!r}: {exc}") from None
    for match in compiled.finditer(norm_text):
        if negation_aware and _is_negated_context(norm_text, match.start(), match.end()):
            continue
        if target_terms and is_attributed_to_other_subject(
            norm_text,
            match.start(),
            match.end(),
            target_terms=target_terms,
            competitor_terms=competitor_terms,
        ):
            continue
        return match
    return None


_find_claim_match = find_claim_match


def _compile_fact_rules(brand_facts: dict[str, Any]) -> list[dict[str, Any]]:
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
        _require(isinstance(disamb, dict), "brand_facts.disambiguations must be an object")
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
            if item.get("is_regex"):
                raise ValueError(_MCP_REGEX_DISALLOWED_MSG)
            pat = str(item.get("pattern") or item.get("text") or "").strip()
            if not pat:
                continue
            _add(
                {
                    "id": str(item.get("id") or f"forbidden_{_slug(pat)}"),
                    "pattern": pat,
                    "is_regex": False,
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
    """Check LLM answers against canonical brand_facts offline and emit structured wrong_claims."""
    _require(isinstance(answers, list), "answers must be a list")
    _require(isinstance(brand_facts, dict), "brand_facts must be an object")
    brand_clean = _require_str(brand_facts.get("brand"), "brand_facts.brand").strip()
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
    competitor_terms = _extract_competitor_terms(
        _require_list(brand_facts.get("competitors"), "brand_facts.competitors")
    )
    target_terms = _build_target_subject_terms(brand_clean, hosts=hosts, aliases=aliases)

    rules = _compile_fact_rules(brand_facts)
    expected_prices_norm, expected_prices_raw, forbidden_prices_norm = _parse_price_spec(brand_facts)

    wrong_claims: list[dict[str, Any]] = []
    answers_with_wrong: set[int] = set()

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
    canonical_contradictions = {spec["id"]: 0 for spec in canonical_specs}

    for idx, row in enumerate(answers):
        _require(isinstance(row, dict), f"answers[{idx}] must be an object")
        prompt = _require_str(row.get("prompt"), f"answers[{idx}].prompt").strip()
        engine = _require_str(row.get("engine", "unknown"), f"answers[{idx}].engine").strip()
        text = str(row.get("answer", ""))
        cited_urls = row.get("cited_urls", [])
        _require(isinstance(cited_urls, list), f"answers[{idx}].cited_urls must be a list")
        cited_clean = [str(u) for u in cited_urls if isinstance(u, str) and u.strip()]
        third_party = [u for u in cited_clean if not _host_matches(u, hosts)]

        for rule in rules:
            is_entity_confusion = rule.get("kind") == "entity_confusion"
            match = _find_claim_match(
                text,
                rule["pattern"],
                is_regex=rule["is_regex"],
                negation_aware=rule["negation_aware"],
                target_terms=() if is_entity_confusion else target_terms,
                competitor_terms=() if is_entity_confusion else competitor_terms,
            )
            url_hit = None
            if is_entity_confusion and rule.get("confused_domain"):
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

        if expected_prices_norm or forbidden_prices_norm:
            seen_bad_prices: set[str] = set()
            norm_text = _normalize_apostrophes(text)
            for m in _PRICE_RE.finditer(norm_text):
                if _is_negated_context(norm_text, m.start(), m.end()):
                    continue
                if is_attributed_to_other_subject(
                    norm_text,
                    m.start(),
                    m.end(),
                    target_terms=target_terms,
                    competitor_terms=competitor_terms,
                ):
                    continue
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
                            "negation_aware": True,
                            "confused_domain": "",
                            "cited_urls": cited_clean,
                            "third_party_cited_urls": third_party,
                        }
                    )

        for spec in canonical_specs:
            affirmed_match = None
            contradicted_match = None
            for p in spec["patterns"]:
                aff = _find_claim_match(
                    text,
                    p,
                    is_regex=False,
                    negation_aware=True,
                    target_terms=target_terms,
                    competitor_terms=competitor_terms,
                )
                if aff is not None:
                    affirmed_match = aff
                    break
                if contradicted_match is None and not _NEGATION_PREFIX_RE.match(p.strip()):
                    raw_m = _find_claim_match(
                        text,
                        p,
                        is_regex=False,
                        negation_aware=False,
                        target_terms=target_terms,
                        competitor_terms=competitor_terms,
                    )
                    if raw_m is not None and _is_negated_context(text, raw_m.start(), raw_m.end()):
                        contradicted_match = raw_m
            if affirmed_match is not None:
                canonical_hits[spec["id"]] += 1
            elif contradicted_match is not None:
                canonical_contradictions[spec["id"]] += 1
                answers_with_wrong.add(idx)
                wrong_claims.append(
                    {
                        "index": idx,
                        "engine": engine,
                        "prompt": prompt,
                        "rule_id": f"contradicted_fact_{spec['id']}",
                        "severity": "high",
                        "matched_text": contradicted_match.group(0),
                        "snippet": _extract_snippet(text, contradicted_match.start(), contradicted_match.end()),
                        "expected_truth": spec["claim"],
                        "pattern": contradicted_match.group(0),
                        "is_regex": False,
                        "negation_aware": False,
                        "confused_domain": "",
                        "cited_urls": cited_clean,
                        "third_party_cited_urls": third_party,
                    }
                )

    total = len(answers)
    accurate_answers = total - len(answers_with_wrong)
    fact_accuracy_pct = round(100.0 * accurate_answers / total, 1) if total else None

    coverage = [
        {
            "id": spec["id"],
            "claim": spec["claim"],
            "matched_answers": canonical_hits[spec["id"]],
            "affirmed_answers": canonical_hits[spec["id"]],
            "contradicted_answers": canonical_contradictions[spec["id"]],
            "absent_answers": total - canonical_hits[spec["id"]] - canonical_contradictions[spec["id"]],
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
    if any(host == d or host.endswith(f".{d}") for d in _DIRECTORY_HOSTS):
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
    pages: dict[str, str] = {}
    if cited_pages is None:
        return pages
    if isinstance(cited_pages, dict):
        _require(len(cited_pages) <= _MAX_CITED_PAGES, f"cited_pages exceeds maximum of {_MAX_CITED_PAGES} entries")
        for k, v in cited_pages.items():
            if isinstance(k, str) and k.strip():
                _require(v is None or isinstance(v, str), f"cited_pages[{k!r}] content must be a string")
                text = v or ""
                _require(
                    len(text) <= _MAX_CITED_PAGE_CHARS,
                    f"cited_pages[{k!r}] exceeds maximum of {_MAX_CITED_PAGE_CHARS} characters",
                )
                pages[k.strip()] = text
        return pages
    if isinstance(cited_pages, list):
        _require(len(cited_pages) <= _MAX_CITED_PAGES, f"cited_pages exceeds maximum of {_MAX_CITED_PAGES} entries")
        for idx, item in enumerate(cited_pages):
            _require(isinstance(item, dict), f"cited_pages[{idx}] must be an object")
            u = str(item.get("url") or "").strip()
            if not u:
                continue
            body = item.get("content")
            if body is None:
                body = item.get("html")
            if body is None:
                body = item.get("text", "")
            _require(body is None or isinstance(body, str), f"cited_pages[{idx}] content must be a string")
            text = body or ""
            _require(
                len(text) <= _MAX_CITED_PAGE_CHARS,
                f"cited_pages[{idx}] exceeds maximum of {_MAX_CITED_PAGE_CHARS} characters",
            )
            pages[u] = text
        return pages
    raise ValueError("cited_pages must be a dict mapping url->content or a list of {url, content} objects")


def trace_wrong_claims_mcp(
    brand_facts: dict[str, Any],
    answers: list[dict[str, Any]] | None = None,
    wrong_claims: list[dict[str, Any]] | None = None,
    cited_pages: dict[str, str] | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Check answers against canonical brand_facts and trace wrong claims to offline cited_pages."""
    _require(isinstance(brand_facts, dict) and bool(brand_facts), "brand_facts must be a non-empty object")
    _require(
        answers is not None or wrong_claims is not None,
        "Provide at least one of 'answers' or 'wrong_claims'",
    )

    brand_name = str(brand_facts.get("brand") or "").strip()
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
    competitor_terms = _extract_competitor_terms(
        _require_list(brand_facts.get("competitors"), "brand_facts.competitors")
    )

    fact_report: dict[str, Any] | None = None
    claims_list: list[dict[str, Any]] = []
    if answers is not None:
        fact_report = check_ground_truth_facts(answers, brand_facts)
        brand_name = fact_report["brand"]
        claims_list.extend(fact_report["wrong_claims"])
    target_terms = _build_target_subject_terms(brand_name, hosts=hosts, aliases=aliases)

    if wrong_claims is not None:
        _require(isinstance(wrong_claims, list), "wrong_claims must be a list")
        for w_idx, wc in enumerate(wrong_claims):
            _require(isinstance(wc, dict), f"wrong_claims[{w_idx}] must be an object")
            normalized_wc = dict(wc)
            rid = str(normalized_wc.get("rule_id") or normalized_wc.get("rule") or "").strip()
            builtin_pat = _BUILTIN_RULE_PATTERNS_BY_ID.get(rid)
            caller_pat = str(normalized_wc.get("pattern") or "")
            if normalized_wc.get("is_regex"):
                if builtin_pat is not None and (not caller_pat or caller_pat == builtin_pat):
                    normalized_wc["rule_id"] = rid
                    normalized_wc["pattern"] = builtin_pat
                    normalized_wc["is_regex"] = True
                else:
                    raise ValueError(_MCP_REGEX_DISALLOWED_MSG)
            elif (
                builtin_pat is not None
                and not caller_pat
                and not str(normalized_wc.get("matched_text") or "").strip()
                and normalized_wc.get("is_regex") is not False
            ):
                normalized_wc["rule_id"] = rid
                normalized_wc["pattern"] = builtin_pat
                normalized_wc["is_regex"] = True
            claims_list.append(normalized_wc)

    raw_pages = _normalize_cited_pages(cited_pages)
    norm_to_content: dict[str, str] = {}
    for u, content in raw_pages.items():
        norm_to_content[_norm_trace_url_key(u)] = content

    stripped_cache: dict[str, str] = {}

    def _get_page_text(url: str) -> str | None:
        nk = _norm_trace_url_key(url)
        if nk in stripped_cache:
            return stripped_cache[nk]
        raw = raw_pages.get(url)
        if raw is None:
            raw = norm_to_content.get(nk)
        if raw is None:
            return None
        stripped = _strip_html_text(raw)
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
        _require(isinstance(claim, dict), f"wrong_claims[{c_idx}] must be an object")
        rule_id = str(claim.get("rule_id") or "unknown_rule")
        pattern = str(claim.get("pattern") or claim.get("matched_text") or "")
        matched_text = str(claim.get("matched_text") or "")
        is_regex = bool(claim.get("is_regex", False))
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
            nk = _norm_trace_url_key(u_str)
            page_text = _get_page_text(u_str)

            is_lookalike_url = bool(confused_domain and _host_matches(u_str, [confused_domain]))
            if page_text is None and not is_lookalike_url:
                untraced_urls.add(u_str)
                continue

            inspected_urls.add(nk)
            excerpt: str | None = None
            is_entity_confusion_rule = rule_id.startswith("entity_confusion_")
            scope_targets = () if is_entity_confusion_rule else target_terms
            scope_comps = () if is_entity_confusion_rule else competitor_terms
            if page_text is not None:
                m = None
                if pattern:
                    m = _find_claim_match(
                        page_text,
                        pattern,
                        is_regex=is_regex,
                        negation_aware=neg_aware,
                        target_terms=scope_targets,
                        competitor_terms=scope_comps,
                    )
                if m is None and matched_text and matched_text != pattern:
                    m = _find_claim_match(
                        page_text,
                        matched_text,
                        is_regex=False,
                        negation_aware=neg_aware,
                        target_terms=scope_targets,
                        competitor_terms=scope_comps,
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

    total_wrong = len(claims_list)
    traced_count = len(traced_claim_indices)
    summary: dict[str, Any] = {
        "total_wrong_claims": total_wrong,
        "traced_claims": traced_count,
        "untraced_claims": total_wrong - traced_count,
        "pages_inspected": len(inspected_urls),
        "claim_source_count": len(claim_sources),
    }
    if fact_report is not None:
        summary["total_answers"] = fact_report["total_answers"]
        summary["answers_with_wrong_claims"] = fact_report["answers_with_wrong_claims"]
        summary["fact_accuracy_pct"] = fact_report["fact_accuracy_pct"]

    return {
        "ok": total_wrong == 0,
        "brand": brand_name,
        "domain": domain,
        "wrong_claims": claims_list,
        "claim_sources": claim_sources,
        "untraced_urls": sorted(untraced_urls),
        "canonical_fact_coverage": fact_report["canonical_fact_coverage"] if fact_report else [],
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# Tool 2: aeo_compare_surfaces (API vs consumer-app / fanout divergence)
# ---------------------------------------------------------------------------


def _normalize_prompt_key(prompt: str) -> str:
    cleaned = " ".join(str(prompt or "").strip().casefold().split())
    return cleaned.rstrip("?.!")


def _normalize_citation_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        p = urlparse(raw)
        scheme = p.scheme.casefold() or "https"
        host = (p.hostname or "").casefold()
        path = p.path.rstrip("/") or "/"
        query = f"?{p.query}" if p.query else ""
        if host:
            return f"{scheme}://{host}{path}{query}"
    except ValueError:
        pass
    return raw.rstrip("/")


def _extract_snapshot_brand_meta(
    snapshot: Any,
) -> tuple[str, list[str], list[str]]:
    if not isinstance(snapshot, dict):
        return "", [], []
    brand = str(snapshot.get("brand") or "").strip()
    hosts: list[str] = []
    aliases: list[str] = []
    target = snapshot.get("target")
    if isinstance(target, dict):
        if not brand and target.get("brand"):
            brand = str(target["brand"]).strip()
        if target.get("domain"):
            d = str(target["domain"]).strip().casefold()
            if d and d not in hosts:
                hosts.append(d)
        if isinstance(target.get("brand_hosts"), list):
            for h in target["brand_hosts"]:
                hs = str(h).strip().casefold()
                if hs and hs not in hosts:
                    hosts.append(hs)
        if isinstance(target.get("aliases"), list):
            for a in target["aliases"]:
                as_ = str(a).strip()
                if as_ and as_ not in aliases:
                    aliases.append(as_)
    return brand, hosts, aliases


def _extract_surface_rows(
    snapshot: Any,
    *,
    brand: str | None = None,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
) -> tuple[str, dict[str, dict[str, Any]]]:
    snap_brand = str(brand or "").strip()
    eff_hosts = list(brand_hosts)
    eff_aliases = list(brand_aliases)
    rows_raw: list[dict[str, Any]] = []
    is_fanout_report = False
    fanout_funnel_citations: list[str] = []
    fanout_top_ranked: bool | None = None

    if isinstance(snapshot, list):
        rows_raw = snapshot
    elif isinstance(snapshot, dict):
        meta_brand, meta_hosts, meta_aliases = _extract_snapshot_brand_meta(snapshot)
        if not snap_brand and meta_brand:
            snap_brand = meta_brand
        for h in meta_hosts:
            if h not in eff_hosts:
                eff_hosts.append(h)
        for a in meta_aliases:
            if a not in eff_aliases:
                eff_aliases.append(a)

        is_fanout_report = isinstance(snapshot.get("funnel"), dict) and isinstance(snapshot.get("traces"), list)
        if is_fanout_report:
            raw_fc = snapshot["funnel"].get("cited_urls")
            if isinstance(raw_fc, list):
                fanout_funnel_citations = [str(u) for u in raw_fc if isinstance(u, str) and u.strip()]
            cls = snapshot.get("classification")
            if isinstance(cls, dict) and isinstance(cls.get("top_ranked_in_answers"), bool):
                fanout_top_ranked = cls["top_ranked_in_answers"]

        if isinstance(snapshot.get("answers"), list):
            rows_raw = snapshot["answers"]
        elif isinstance(snapshot.get("scored_runs"), list):
            rows_raw = snapshot["scored_runs"]
        elif isinstance(snapshot.get("runs"), list):
            rows_raw = snapshot["runs"]
        elif isinstance(snapshot.get("traces"), list):
            rows_raw = snapshot["traces"]
        elif isinstance(snapshot.get("prompts"), list):
            rows_raw = snapshot["prompts"]
        elif isinstance(snapshot.get("prompt_consensus"), list):
            rows_raw = snapshot["prompt_consensus"]
        else:
            raise ValueError(
                "Snapshot must contain 'answers', 'scored_runs', 'runs', 'traces', 'prompts', or 'prompt_consensus' list"
            )
    else:
        raise ValueError("Snapshot must be a JSON object or list of prompt records")

    _require(len(rows_raw) <= _MAX_SNAPSHOT_ROWS, f"snapshot exceeds maximum of {_MAX_SNAPSHOT_ROWS} rows")
    target_keys = {t.casefold() for t in _build_target_subject_terms(snap_brand, hosts=eff_hosts, aliases=eff_aliases)}

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    display_prompt: dict[str, str] = {}

    for idx, row in enumerate(rows_raw):
        _require(isinstance(row, dict), f"snapshot[{idx}] must be an object")
        prompt_text = str(row.get("prompt") or row.get("query") or "").strip()
        _require(bool(prompt_text), f"snapshot[{idx}] missing prompt/query")
        pkey = _normalize_prompt_key(prompt_text)
        display_prompt.setdefault(pkey, prompt_text)
        grouped[pkey].append(row)

    out: dict[str, dict[str, Any]] = {}
    for pkey, items in grouped.items():
        total_weight = 0
        mention_hits_total = 0.0
        rec_hits_total = 0.0
        brands_set: set[str] = set()
        citations_set: set[str] = set()

        for row in items:
            row_brands: set[str] = set()
            row_rec_brands: set[str] = set()
            row_has_urls = False
            for url_field in ("cited_urls", "citations", "urls", "sources"):
                raw_urls = row.get(url_field)
                if isinstance(raw_urls, list):
                    row_has_urls = True
                    for u in raw_urls:
                        if isinstance(u, str):
                            nu = _normalize_citation_url(u)
                            if nu:
                                citations_set.add(nu)
                        elif isinstance(u, dict) and u.get("url"):
                            nu = _normalize_citation_url(str(u["url"]))
                            if nu:
                                citations_set.add(nu)

            if is_fanout_report and not row_has_urls and len(rows_raw) == 1 and fanout_funnel_citations:
                for u in fanout_funnel_citations:
                    nu = _normalize_citation_url(u)
                    if nu:
                        citations_set.add(nu)

            for bfield in ("brands", "mentioned_brands", "recommended_brands", "entities"):
                raw_b = row.get(bfield)
                if isinstance(raw_b, list):
                    for b in raw_b:
                        if isinstance(b, str) and b.strip():
                            bc = b.strip().casefold()
                            row_brands.add(bc)
                            if bfield == "recommended_brands":
                                row_rec_brands.add(bc)
                        elif isinstance(b, dict) and b.get("name"):
                            bc = str(b["name"]).strip().casefold()
                            if b.get("mentioned", True):
                                row_brands.add(bc)
                            if b.get("recommended") is True or bfield == "recommended_brands":
                                row_rec_brands.add(bc)

            if "link_rate_pct" in row:
                _parse_finite_pct(row["link_rate_pct"], "snapshot.link_rate_pct")

            raw_runs = row.get("runs")
            if raw_runs is not None:
                if isinstance(raw_runs, bool) or not isinstance(raw_runs, int) or raw_runs < 1:
                    raise ValueError("snapshot.runs must be a positive integer")
                row_runs = raw_runs
            else:
                row_runs = 1

            has_answer_field = ("answer" in row and row.get("answer") is not None) or (
                "answer_text" in row and row.get("answer_text") is not None
            )
            raw_answer = row.get("answer") if row.get("answer") is not None else row.get("answer_text")

            if has_answer_field and snap_brand:
                sigs = extract_entity_signals(
                    str(raw_answer or ""),
                    brand=snap_brand,
                    brand_hosts=eff_hosts,
                    brand_aliases=eff_aliases,
                    competitors=competitors,
                    strict_single_word_case=True,
                )
                target_sig = sigs[0]
                m_val = bool(row["mentioned"]) if isinstance(row.get("mentioned"), bool) else target_sig["mentioned"]
                if isinstance(row.get("recommended"), bool):
                    r_val = row["recommended"]
                elif row_rec_brands and any(tk in row_rec_brands for tk in target_keys):
                    r_val = True
                else:
                    r_val = target_sig["recommended"]
                for sig in sigs:
                    if sig["mentioned"]:
                        row_brands.add(sig["name"].casefold())
                m_hits = float(row_runs) if m_val else 0.0
                r_hits = float(row_runs) if r_val else 0.0
            else:
                is_fanout_summary_row = (
                    "bucket" in row or "brand_cited_count" in row or "cited_but_not_top_ranked" in row
                )
                if isinstance(row.get("mentioned"), bool):
                    m_hits = float(row_runs) if row["mentioned"] else 0.0
                elif isinstance(row.get("brand_mentioned"), bool):
                    m_hits = float(row_runs) if row["brand_mentioned"] else 0.0
                elif "mention_hits" in row and not isinstance(row.get("mention_hits"), bool) and isinstance(
                    row.get("mention_hits"), (int, float)
                ):
                    m_hits = _parse_finite_pct(row["mention_hits"], "snapshot.mention_hits")
                elif "mention_rate_pct" in row:
                    pct = _parse_finite_pct(row["mention_rate_pct"], "snapshot.mention_rate_pct")
                    m_hits = row_runs * (pct / 100.0)
                elif is_fanout_summary_row:
                    cited_cnt = row.get("brand_cited_count")
                    fanout_mentioned = (
                        (isinstance(cited_cnt, int) and not isinstance(cited_cnt, bool) and cited_cnt > 0)
                        or str(row.get("bucket") or "").upper() == "CITED"
                    )
                    m_hits = float(row_runs) if fanout_mentioned else 0.0
                else:
                    m_bool = bool(target_keys and (target_keys & row_brands))
                    m_hits = float(row_runs) if m_bool else 0.0

                if isinstance(row.get("recommended"), bool):
                    r_hits = float(row_runs) if row["recommended"] else 0.0
                elif isinstance(row.get("brand_recommended"), bool):
                    r_hits = float(row_runs) if row["brand_recommended"] else 0.0
                elif "recommended_hits" in row and not isinstance(row.get("recommended_hits"), bool) and isinstance(
                    row.get("recommended_hits"), (int, float)
                ):
                    r_hits = _parse_finite_pct(row["recommended_hits"], "snapshot.recommended_hits")
                elif "recommended_rate_pct" in row:
                    pct = _parse_finite_pct(row["recommended_rate_pct"], "snapshot.recommended_rate_pct")
                    r_hits = row_runs * (pct / 100.0)
                elif row_rec_brands:
                    r_bool = bool(target_keys and (target_keys & row_rec_brands))
                    r_hits = float(row_runs) if r_bool else 0.0
                elif is_fanout_summary_row:
                    fanout_rec = (
                        m_hits > 0.0
                        and row.get("cited_but_not_top_ranked") is False
                        and fanout_top_ranked is True
                    )
                    r_hits = float(row_runs) if fanout_rec else 0.0
                else:
                    r_hits = 0.0

                if m_hits > 0.0 and snap_brand:
                    row_brands.add(snap_brand.casefold())

            total_weight += row_runs
            mention_hits_total += m_hits
            rec_hits_total += r_hits
            brands_set.update(row_brands)

        mentioned_consensus = (mention_hits_total / total_weight) >= (0.5 - 1e-9) if total_weight else False
        recommended_consensus = (rec_hits_total / total_weight) >= (0.5 - 1e-9) if total_weight else False
        out[pkey] = {
            "prompt": display_prompt[pkey],
            "runs": total_weight,
            "mentioned": mentioned_consensus,
            "recommended": recommended_consensus,
            "brands": brands_set,
            "citations": citations_set,
        }

    return snap_brand, out


def compare_surfaces_mcp(
    api_snapshot: dict[str, Any] | list[dict[str, Any]],
    app_snapshot: dict[str, Any] | list[dict[str, Any]],
    brand: str | None = None,
    brand_hosts: list[str] | None = None,
    brand_aliases: list[str] | None = None,
    competitors: list[Any] | None = None,
) -> dict[str, Any]:
    """Compare automated API runs against signed-in consumer-app / fanout snapshots on matching prompts offline."""
    api_meta_brand, api_meta_hosts, api_meta_aliases = _extract_snapshot_brand_meta(api_snapshot)
    app_meta_brand, app_meta_hosts, app_meta_aliases = _extract_snapshot_brand_meta(app_snapshot)

    inferred_brand = str(brand or "").strip() or api_meta_brand or app_meta_brand
    _require(
        bool(inferred_brand),
        "Target brand is required; pass 'brand' or include 'brand' (or 'target.brand') in a snapshot.",
    )

    merged_hosts: list[str] = []
    for h in [*(brand_hosts or ()), *api_meta_hosts, *app_meta_hosts]:
        hc = str(h).strip().casefold()
        if hc and hc not in merged_hosts:
            merged_hosts.append(hc)
    merged_aliases: list[str] = []
    for a in [*(brand_aliases or ()), *api_meta_aliases, *app_meta_aliases]:
        ac = str(a).strip()
        if ac and ac not in merged_aliases:
            merged_aliases.append(ac)

    hosts = tuple(merged_hosts)
    aliases = tuple(merged_aliases)
    comps = tuple(competitors or ())

    api_brand, api_map = _extract_surface_rows(
        api_snapshot,
        brand=inferred_brand,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=comps,
    )
    app_brand, app_map = _extract_surface_rows(
        app_snapshot,
        brand=inferred_brand or api_brand,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=comps,
    )
    resolved_brand = str(inferred_brand or api_brand or app_brand or "").strip()

    matched_keys = sorted(set(api_map) & set(app_map))
    api_only_prompts = [api_map[k]["prompt"] for k in sorted(set(api_map) - set(app_map))]
    app_only_prompts = [app_map[k]["prompt"] for k in sorted(set(app_map) - set(api_map))]

    mention_agreements = 0
    rec_agreements = 0
    brand_jaccards: list[float] = []
    cite_jaccards: list[float] = []
    api_only_wins: list[dict[str, Any]] = []
    app_only_wins: list[dict[str, Any]] = []
    divergent_prompts: list[dict[str, Any]] = []

    for key in matched_keys:
        a = api_map[key]
        b = app_map[key]
        if a["mentioned"] == b["mentioned"]:
            mention_agreements += 1
        if a["recommended"] == b["recommended"]:
            rec_agreements += 1

        b_union = a["brands"] | b["brands"]
        b_inter = a["brands"] & b["brands"]
        b_overlap = round(100.0 * len(b_inter) / len(b_union), 1) if b_union else None
        if b_overlap is not None:
            brand_jaccards.append(b_overlap)

        c_union = a["citations"] | b["citations"]
        c_inter = a["citations"] & b["citations"]
        c_overlap = round(100.0 * len(c_inter) / len(c_union), 1) if c_union else None
        if c_overlap is not None:
            cite_jaccards.append(c_overlap)

        api_win = (a["recommended"] and not b["recommended"]) or (a["mentioned"] and not b["mentioned"])
        app_win = (b["recommended"] and not a["recommended"]) or (b["mentioned"] and not a["mentioned"])

        if api_win:
            api_only_wins.append(
                {
                    "prompt": a["prompt"],
                    "api_mentioned": a["mentioned"],
                    "api_recommended": a["recommended"],
                    "app_mentioned": b["mentioned"],
                    "app_recommended": b["recommended"],
                }
            )
        if app_win:
            app_only_wins.append(
                {
                    "prompt": a["prompt"],
                    "api_mentioned": a["mentioned"],
                    "api_recommended": a["recommended"],
                    "app_mentioned": b["mentioned"],
                    "app_recommended": b["recommended"],
                }
            )

        reasons = []
        if a["mentioned"] != b["mentioned"]:
            reasons.append("mention_mismatch")
        if a["recommended"] != b["recommended"]:
            reasons.append("recommendation_mismatch")
        if b_overlap is not None and b_overlap < 100.0:
            reasons.append("brand_set_divergence")
        if c_overlap is not None and c_overlap < 100.0:
            reasons.append("citation_set_divergence")

        if reasons:
            divergent_prompts.append(
                {
                    "prompt": a["prompt"],
                    "api_mentioned": a["mentioned"],
                    "app_mentioned": b["mentioned"],
                    "api_recommended": a["recommended"],
                    "app_recommended": b["recommended"],
                    "brand_overlap_pct": b_overlap,
                    "citation_overlap_pct": c_overlap,
                    "api_only_brands": sorted(a["brands"] - b["brands"]),
                    "app_only_brands": sorted(b["brands"] - a["brands"]),
                    "api_only_citations": sorted(a["citations"] - b["citations"]),
                    "app_only_citations": sorted(b["citations"] - a["citations"]),
                    "divergence_reasons": reasons,
                }
            )

    n = len(matched_keys)
    return {
        "ok": True,
        "brand": resolved_brand,
        "matched_prompts": n,
        "api_only_prompts": api_only_prompts,
        "app_only_prompts": app_only_prompts,
        "brand_mention_agreement_pct": round(100.0 * mention_agreements / n, 1) if n else 0.0,
        "recommendation_agreement_pct": round(100.0 * rec_agreements / n, 1) if n else 0.0,
        "brand_overlap_pct": round(sum(brand_jaccards) / len(brand_jaccards), 1) if brand_jaccards else 0.0,
        "citation_overlap_pct": round(sum(cite_jaccards) / len(cite_jaccards), 1) if cite_jaccards else 0.0,
        "api_only_wins": api_only_wins,
        "app_only_wins": app_only_wins,
        "divergent_prompts": divergent_prompts,
    }


# ---------------------------------------------------------------------------
# Tool 3: aeo_audit_dead_cited_urls (offline cited URL health audit)
# ---------------------------------------------------------------------------

_DEAD_STATUSES = frozenset({0, 404, 410})
_BLOCKED_STATUSES = frozenset({401, 403, 429, 451})
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}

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


class _HeadSignalsParser(HTMLParser):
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


def _safe_urljoin(base_url: str, href: str) -> str:
    try:
        return urljoin(base_url, href)
    except ValueError:
        return href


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


# ---------------------------------------------------------------------------
# Tool 4: aeo_audit_entity_profiles (offline cross-directory consistency audit)
# ---------------------------------------------------------------------------

_PROFILE_STATUS_ORDER = {
    "UNREACHABLE": 0,
    "CONFUSED": 1,
    "DRIFT": 2,
    "CONSISTENT": 3,
}
_PROFILE_SKIP_TAGS = frozenset({"head", "script", "style", "template", "noscript", "svg", "canvas", "iframe"})
_PROFILE_STOPWORDS = frozenset(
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


def _term_pattern(term: str) -> re.Pattern[str]:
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
    filtered = [t for t in tokens if t not in _PROFILE_STOPWORDS]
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
        if tag_l in _PROFILE_SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "title":
            self._in_title = False
        if tag_l in _PROFILE_SKIP_TAGS and self._skip_depth > 0:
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


def _extract_profile_html(html_text: str) -> dict[str, Any]:
    parser = _ProfileHtmlParser()
    _feed_html(parser, html_text)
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
    for candidate in (profile_url, website, *links):
        if not candidate:
            continue
        host = _normalize_domain(candidate)
        if host == canonical_domain or host.endswith(f".{canonical_domain}"):
            return True
    dom_re = re.compile(
        r"(?<![a-z0-9.-])(?:www\.)?" + re.escape(canonical_domain) + r"(?![a-z0-9-])",
        re.I,
    )
    return bool(dom_re.search(combined_text))


def _normalize_string_list(raw: Any, label: str) -> list[str]:
    if raw is None:
        return []
    _require(isinstance(raw, (list, tuple)), f"{label} must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        _require(isinstance(item, str) and item.strip(), f"{label}[{idx}] must be a nonempty string")
        clean = _normalize_ws(item)
        key = clean.casefold()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _normalize_identifiers(raw: Any) -> tuple[dict[str, str], list[str]]:
    if raw is None:
        return {}, []
    if isinstance(raw, dict):
        _require(len(raw) <= _MAX_IDENTIFIERS, f"canonical_entity.identifiers exceeds maximum of {_MAX_IDENTIFIERS} entries")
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
) -> dict[str, Any]:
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


def audit_entity_profiles_mcp(
    canonical_entity: dict[str, Any],
    profiles: list[dict[str, Any]],
) -> dict[str, Any]:
    """Audit external directory/social profiles offline against a canonical entity specification."""
    _require(isinstance(canonical_entity, dict), "canonical_entity must be an object")
    _require(isinstance(profiles, (list, tuple)) and len(profiles) > 0, "profiles must be a non-empty list")

    brand = _normalize_ws(str(canonical_entity.get("brand") or ""))
    _require(bool(brand), "canonical_entity.brand must be non-empty")
    domain = _normalize_domain(str(canonical_entity.get("domain") or ""))
    canonical_description = _normalize_ws(str(canonical_entity.get("canonical_description") or ""))
    required_terms = _normalize_string_list(canonical_entity.get("required_terms"), "canonical_entity.required_terms")
    forbidden_terms = _normalize_string_list(canonical_entity.get("forbidden_terms"), "canonical_entity.forbidden_terms")
    namesake_terms = _normalize_string_list(
        canonical_entity.get("namesake_confusion_terms"),
        "canonical_entity.namesake_confusion_terms",
    )
    identifiers_map, identifier_values = _normalize_identifiers(canonical_entity.get("identifiers"))

    brand_pattern = _term_pattern(brand)

    audited_profiles: list[dict[str, Any]] = []
    for idx, prof in enumerate(profiles):
        _require(isinstance(prof, dict), f"profiles[{idx}] must be an object")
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

        if isinstance(prof.get("html"), str) and prof["html"].strip():
            parsed = _extract_profile_html(prof["html"])
            if not title:
                title = parsed["title"]
            if not description:
                description = parsed["description"]
            if not text:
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
                    "fetched_live": False,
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

        # Required-term span protection: e.g. required "not a law firm" protects against forbidden "law firm".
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
                "fetched_live": False,
                "status_code": status_code,
                "error": None,
            }
        )

    audited_profiles.sort(
        key=lambda p: (
            p["consistency_score"],
            _PROFILE_STATUS_ORDER.get(p["status"], 9),
            p["platform"].casefold(),
            p["url"],
        )
    )

    total = len(audited_profiles)
    mean_score = round(sum(p["consistency_score"] for p in audited_profiles) / total, 1) if total else 0.0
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
        "mode": "offline",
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
