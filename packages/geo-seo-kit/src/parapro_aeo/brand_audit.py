"""Multi-run brand reputation prompt generation, consensus scoring, and surface divergence."""

from __future__ import annotations

import csv
import io
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import claim_trace
from .common import emit, md, read_json, report_options, require, string

CANONICAL_PROMPT_TEMPLATES = (
    ("identity", "What is {brand}?"),
    ("legitimacy", "Is {brand} legit?"),
    ("pricing", "{brand} pricing"),
)
COMPETITOR_TEMPLATE = ("comparison", "{competitor} vs {brand}")
RECOMMENDATION_TEMPLATE = (
    "recommendation",
    "Which companies or tools do you recommend for {problem}, and why?",
)

WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
PRICE_RE = re.compile(r"\$\s?\d(?:[\d,]*\d)?(?:\.\d{1,2})?")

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
    r"(?i)\b(?:avoid|skip|steer\s+clear\s+of|stay\s+away\s+from|beware\s+of|watch\s+out\s+for|"
    r"do\s+not\s+use|don't\s+use|never\s+use|not\s+use|"
    r"(?:do\s+not|don't|would\s+not|wouldn't|cannot|can't|never)\s+recommend(?:ing)?|"
    r"not\s+recommend(?:ing|ed)?|instead\s+of|rather\s+than)\s+(?:using\s+)?(?:the\s+)?$"
)
_COMPARATIVE_EXCL_PRE_RE = re.compile(
    r"(?i)\b(?:unlike|as\s+opposed\s+to|compared\s+(?:to|with)|"
    r"(?:better|stronger|more\s+(?:accurate|reliable)|superior)\s+than)\s+(?:the\s+)?$"
)
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_SUBORD_LEAD_RE = re.compile(r"(?i)^\s*(?:unlike|while|although|though|whereas|instead\s+of|rather\s+than)\b")
_NEG_POST_ENTITY_RE = re.compile(
    r"(?i)^(?:\s*,?\s*(?:which|that))?\s*(?:is|are|was|were|would\s+be|may\s+be|appears?\s+to\s+be|seems?\s+to\s+be)?\s*"
    r"(?:not\s+recommended|not\s+ideal|not\s+suitable|not\s+worth|not\s+a\s+good\s+(?:choice|fit|option)|"
    r"to\s+be\s+avoided|should\s+be\s+avoided|a\s+scam|fraudulent|unreliable|untrustworthy|"
    r"outdated|suspicious|falls?\s+short|poor\s+choice|worst\s+option)\b"
)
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
    r"supports?|features?|integrates?|vs\.?|versus|reviews?|alternatives?|competitors?|legit|"
    r"is\s+(?:a|an|the)\s+(?:\w+\s+){0,3}"
    r"(?:tool|app|application|platform|software|service|company|startup|product|solution|provider|benchmark|database|checker)))",
    re.IGNORECASE,
)


def generate_prompts(brand, *, competitors=(), problem=None, runs=3):
    """Build the canonical 5-part brand audit prompt suite with multi-run count."""
    brand_clean = string(brand, "brand").strip()
    require(isinstance(runs, int) and 1 <= runs <= 20, "runs must be between 1 and 20")
    items = [
        {"category": cat, "prompt": tpl.format(brand=brand_clean), "runs": runs}
        for cat, tpl in CANONICAL_PROMPT_TEMPLATES
    ]
    seen_comp = set()
    for comp in competitors:
        comp_clean = string(comp, "competitor").strip()
        key = comp_clean.casefold()
        if key in seen_comp:
            continue
        seen_comp.add(key)
        items.append(
            {
                "category": COMPETITOR_TEMPLATE[0],
                "competitor": comp_clean,
                "prompt": COMPETITOR_TEMPLATE[1].format(
                    competitor=comp_clean, brand=brand_clean
                ),
                "runs": runs,
            }
        )
    if problem is not None and str(problem).strip():
        prob_clean = string(problem, "problem").strip()
        items.append(
            {
                "category": RECOMMENDATION_TEMPLATE[0],
                "problem": prob_clean,
                "prompt": RECOMMENDATION_TEMPLATE[1].format(problem=prob_clean),
                "runs": runs,
            }
        )
    return {
        "brand": brand_clean,
        "runs_per_prompt": runs,
        "total_calls_per_engine": len(items) * runs,
        "prompts": items,
    }


def _tokens(text):
    return set(WORD_RE.findall(str(text).casefold()))


def _host_matches(url, brand_hosts):
    try:
        host = (urlparse(str(url)).hostname or "").casefold()
    except ValueError:
        return False
    if not host:
        return False
    for bh in brand_hosts:
        target = bh.casefold().lstrip(".")
        if host == target or host.endswith(f".{target}"):
            return True
    return False


def _boilerplate_overlap(answer, boilerplate):
    if not boilerplate:
        return None
    bp_clean = " ".join(str(boilerplate).split())
    ans_clean = " ".join(str(answer).split())
    if bp_clean.casefold() in ans_clean.casefold():
        return 100.0
    bp_tokens = _tokens(bp_clean)
    if not bp_tokens:
        return 0.0
    ans_tokens = _tokens(ans_clean)
    return round(100.0 * len(bp_tokens & ans_tokens) / len(bp_tokens), 1)


def _norm_price(value):
    digits = re.sub(r"[^0-9.]", "", str(value))
    if not digits:
        return ""
    if "." in digits:
        whole, frac = digits.split(".", 1)
        whole = whole.lstrip("0") or "0"
        frac = frac.rstrip("0")
        return f"{whole}.{frac}" if frac else whole
    return digits.lstrip("0") or "0"


def _parse_finite_pct(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} must be a finite number")
    return num


def _mention_pattern(brand):
    """Match the brand as a whole word: no letter, digit or underscore may touch either end."""
    return re.compile(r"(?<!\w)" + re.escape(brand.casefold()) + r"(?!\w)")


def _whole_word_regex(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.IGNORECASE)


def _is_plain_single_word(term: str) -> bool:
    """True when term is a single alphabetic word without dots, spaces, hyphens, or internal caps."""
    cleaned = term.strip()
    if not cleaned or not cleaned.isalpha():
        return False
    # CamelCase / PascalMixed (AtlasLegal, WritVerify) and ALLCAPS acronyms (OSCN) are brand-shaped.
    if any(ch.isupper() for ch in cleaned[1:]):
        return False
    return True


def _is_prose_sentence_start(text: str, pos: int) -> bool:
    """Return True when pos begins a prose sentence (not a list bullet, heading, or bold brand label)."""
    if pos == 0:
        return True
    before = text[:pos]
    # Markdown bold/link/quote prefix immediately before the word marks an explicit brand highlight.
    if before.endswith(("**", "__", "`", "[")):
        return False
    line_start = before.rfind("\n") + 1
    line_prefix = before[line_start:]
    if _LIST_ITEM_RE.match(line_prefix):
        return False
    stripped_prefix = line_prefix.strip()
    if not stripped_prefix:
        return True
    return bool(re.search(r"[.!?]\s+$", line_prefix))


def _normalize_entities(
    brand: str,
    *,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    """Build normalized tracked-entity descriptors for target brand + competitors."""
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
            cname = string(comp.get("name"), f"competitors[{idx}].name").strip()
            cdomains: list[str] = []
            if comp.get("domain"):
                cdomains.append(str(comp["domain"]))
            raw_cdomains = comp.get("domains")
            if raw_cdomains is not None:
                require(isinstance(raw_cdomains, (list, tuple)), f"competitors[{idx}].domains must be a list")
                for d in raw_cdomains:
                    cdomains.append(str(d))
            raw_caliases = comp.get("aliases")
            if raw_caliases is not None:
                require(isinstance(raw_caliases, (list, tuple)), f"competitors[{idx}].aliases must be a list")
                caliases = [str(a) for a in raw_caliases]
            else:
                caliases = []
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
    """Return sorted matched (start, end, matched_text) spans for an entity in text."""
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
            # Single-word brand names require capitalization.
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

    # Sentence-initial TitleCase plain words only count when corroborated by a domain/alias or mid-sentence match.
    all_spans = list(strong_spans)
    if strong_spans and sentence_initial_candidates:
        all_spans.extend(sentence_initial_candidates)

    # Deduplicate overlapping spans, keeping earliest / longest.
    all_spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    deduped: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, tok in all_spans:
        if start >= last_end:
            deduped.append((start, end, tok))
            last_end = end
    return deduped


def _avoid_line_flags(lines: list[str]) -> list[bool]:
    """Track which lines sit under a negative/avoid heading."""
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


def _strip_markdown_links(text: str) -> str:
    """Replace [label](https://...) with label (or URL if label is blank) before ranking."""
    return _MARKDOWN_LINK_RE.sub(lambda m: m.group(1) if m.group(1).strip() else m.group(2), text)


def _clause_around(text: str, start: int, end: int) -> tuple[str, str, str]:
    """Return (clause_before, full_clause, clause_after) around [start, end], preserving dotted domains."""
    left_bound = 0
    for sep in (". ", "! ", "? ", "; ", "\n"):
        pos = text.rfind(sep, 0, start)
        if pos != -1:
            left_bound = max(left_bound, pos + len(sep))
    sent_left = left_bound

    # Also break on contrast / independent-clause pivots so "Avoid X, but try Y" isolates each clause.
    for pivot in (
        ", and ",
        ", but ",
        " but ",
        ", however, ",
        " however, ",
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
    sent_right = right_bound

    for pivot in (
        ", and ",
        ", but ",
        " but ",
        ", however, ",
        " however, ",
        ", though ",
        ", although ",
        ", instead ",
        " whereas ",
        " while ",
    ):
        pos = text.casefold().find(pivot, end, right_bound)
        if pos != -1:
            right_bound = min(right_bound, pos)

    # Isolate leading subordinate contrast clauses like "Unlike WritVerify, I recommend Clearbrief."
    sent_slice = text[sent_left:sent_right]
    if _SUBORD_LEAD_RE.match(sent_slice):
        comma_pos = text.find(", ", sent_left, sent_right)
        if comma_pos != -1:
            if end <= comma_pos:
                right_bound = min(right_bound, comma_pos)
            elif start >= comma_pos + 2:
                left_bound = max(left_bound, comma_pos + 2)

    return text[left_bound:start], text[left_bound:right_bound], text[end:right_bound]


def _classify_span(
    text: str,
    lines: list[str],
    line_starts: list[int],
    avoid_flags: list[bool],
    start: int,
    end: int,
) -> tuple[bool, bool]:
    """Return (is_recommended, is_negative) for one entity span."""
    # Locate containing line index.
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
    before_clean = before.rstrip(" *\"'`([:—-") + " "

    # Check direct negation/warning targeting this entity.
    if in_avoid:
        return False, True
    if _NEG_PRE_ENTITY_RE.search(before_clean):
        return False, True
    if re.search(
        r"(?i)\b(?:do\s+not|don't|would\s+not|wouldn't|cannot|can't|never)\s+recommend\b(?:(?!\.\s)[^!?\n;]){0,60}$",
        before,
    ):
        return False, True
    if _NEG_POST_ENTITY_RE.match(after.lstrip(" *\"'`])")):
        return False, True
    if re.search(
        r"(?i)\b(?:prefer|choose|pick|recommend|use|try|go\s+with|select)\s+(?:(?!\.\s)[^;!?\n]){1,80}\s+(?:over|instead\s+of|rather\s+than)\s+$",
        before.rstrip(" *\"'`([") + " ",
    ):
        return False, True
    if _COMPARATIVE_EXCL_PRE_RE.search(before_clean):
        return False, False

    # Unknown/unverifiable disclaimer is neutral (neither recommended nor negative).
    if _UNKNOWN_BRAND_RE.search(clause):
        return False, False

    # Positive recommendation check: explicit endorsement cue OR ranked/bulleted list item lead.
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
    raw = _strip_markdown_links(str(text or ""))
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

    # Assign 1-based rank position among mentioned tracked entities:
    # recommended entities first by earliest recommendation offset, then non-recommended mentions by first mention.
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
    """Determine whether a prompt is branded using the same strict single-word ambiguity rules as answer extraction."""
    if isinstance(explicit_branded, bool):
        return explicit_branded
    prompt_str = str(prompt or "")
    if not prompt_str.strip():
        return False
    entities = _normalize_entities(
        brand,
        brand_hosts=brand_hosts,
        brand_aliases=brand_aliases,
    )
    if not entities:
        return False
    return bool(_find_entity_spans(prompt_str, entities[0], strict_single_word_case=True))


def _classify_branded_sentiment(text: str, target_signal: dict[str, Any]) -> str:
    """Classify branded answer sentiment deterministically into positive, negative, or neutral."""
    raw = str(text or "")
    if target_signal.get("negative_only"):
        return "negative"
    has_neg = False
    for m in _NEG_SENTIMENT_RE.finditer(raw):
        if _NEGATED_NEG_SENTIMENT_RE.search(raw[max(0, m.start() - 25) : m.end() + 5]):
            continue
        if claim_trace._is_negated_context(raw, m.start(), m.end()):
            continue
        has_neg = True
        break

    has_pos = bool(target_signal.get("recommended"))
    for m in _POS_SENTIMENT_RE.finditer(raw):
        if claim_trace._is_negated_context(raw, m.start(), m.end()):
            has_neg = True
        else:
            has_pos = True

    if has_neg and not has_pos:
        return "negative"
    if has_pos and not has_neg:
        return "positive"
    return "neutral"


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


def score_brand_audit(
    *,
    brand,
    answers,
    brand_hosts=(),
    canonical_boilerplate=None,
    expected_prices=(),
    forbidden_claims=(),
    competitors=(),
    brand_aliases=(),
    brand_facts=None,
    strict_entity_matching=None,
):
    """Score multi-run LLM answers for mention/recommendation/rank consensus, branded separation, and fact drift."""
    brand_clean = string(brand, "brand").strip()
    require(isinstance(answers, list) and len(answers) > 0, "answers must be a nonempty list")
    for name, values in (
        ("brand_hosts", brand_hosts),
        ("expected_prices", expected_prices),
        ("forbidden_claims", forbidden_claims),
        ("competitors", competitors),
        ("brand_aliases", brand_aliases),
    ):
        require(isinstance(values, (list, tuple)), f"{name} must be an array")
    if brand_facts is not None:
        require(isinstance(brand_facts, dict), "brand_facts must be an object")

    hosts = [string(h, "brand_host").strip().casefold() for h in brand_hosts]
    aliases = [string(a, "brand_alias").strip() for a in brand_aliases]
    if brand_facts:
        bf_domain = str(brand_facts.get("domain") or "").strip().casefold()
        if bf_domain and bf_domain not in hosts:
            hosts.append(bf_domain)
        raw_bf_hosts = (
            brand_facts.get("brand_hosts") if brand_facts.get("brand_hosts") is not None else brand_facts.get("hosts")
        )
        if raw_bf_hosts is not None:
            require(isinstance(raw_bf_hosts, (list, tuple)), "brand_facts.hosts must be a list")
            for h in raw_bf_hosts:
                hc = str(h).strip().casefold()
                if hc and hc not in hosts:
                    hosts.append(hc)
        raw_bf_aliases = brand_facts.get("aliases")
        if raw_bf_aliases is not None:
            require(isinstance(raw_bf_aliases, (list, tuple)), "brand_facts.aliases must be a list")
            for a in raw_bf_aliases:
                ac = str(a).strip()
                if ac and ac not in aliases:
                    aliases.append(ac)
        if not competitors and brand_facts.get("competitors") is not None:
            raw_bf_comps = brand_facts.get("competitors")
            require(isinstance(raw_bf_comps, (list, tuple)), "brand_facts.competitors must be a list")
            competitors = list(raw_bf_comps)

    brand_re = _mention_pattern(brand_clean)
    exp_prices_norm = {_norm_price(p) for p in expected_prices if _norm_price(p)}
    forbidden = [string(c, "forbidden_claim").strip() for c in forbidden_claims]
    subject_ctx = claim_trace._build_subject_context(
        brand=brand_clean,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=competitors,
    )

    # Preserve 100% backward compatibility with legacy case-insensitive mention matching
    # unless strict_entity_matching=True or competitors/brand_aliases/brand_facts are supplied.
    use_strict_mention = (
        bool(strict_entity_matching)
        if strict_entity_matching is not None
        else bool(competitors or aliases or brand_facts)
    )

    # Optional Idea #3 ground-truth fact check hook (backfill brand if omitted in brand_facts).
    gt_report = None
    if brand_facts:
        bf_eff = dict(brand_facts)
        if not str(bf_eff.get("brand") or "").strip():
            bf_eff["brand"] = brand_clean
        gt_report = claim_trace.check_ground_truth_facts(answers, bf_eff)
    wrong_claims_by_index: dict[int, list[dict[str, Any]]] = defaultdict(list)
    if gt_report:
        for wc in gt_report["wrong_claims"]:
            wrong_claims_by_index[int(wc["index"])].append(wc)

    by_engine = defaultdict(list)
    by_prompt = defaultdict(list)
    unbranded_records: list[dict[str, Any]] = []
    branded_records: list[dict[str, Any]] = []
    unbranded_by_prompt: dict[str, list[dict[str, Any]]] = defaultdict(list)
    offending_sources = defaultdict(lambda: {"count": 0, "reasons": set()})
    findings = []

    for idx, row in enumerate(answers):
        require(isinstance(row, dict), f"answers[{idx}] must be an object")
        prompt = string(row.get("prompt"), f"answers[{idx}].prompt").strip()
        engine = string(row.get("engine", "unknown"), f"answers[{idx}].engine").strip()
        text = str(row.get("answer", ""))
        cited_urls = row.get("cited_urls", [])
        require(isinstance(cited_urls, list), f"answers[{idx}].cited_urls must be a list")

        signals = extract_entity_signals(
            text,
            brand=brand_clean,
            brand_hosts=hosts,
            brand_aliases=aliases,
            competitors=competitors,
            strict_single_word_case=True,
        )
        target_signal = signals[0]

        mentioned = target_signal["mentioned"] if use_strict_mention else bool(brand_re.search(text.casefold()))
        recommended = target_signal["recommended"]
        position = target_signal["position"]
        first_pick = target_signal["first_pick"]
        linked = any(_host_matches(u, hosts) for u in cited_urls) if hosts else False
        overlap = _boilerplate_overlap(text, canonical_boilerplate)
        branded = is_branded_prompt(
            prompt,
            brand=brand_clean,
            brand_hosts=hosts,
            brand_aliases=aliases,
            explicit_branded=row.get("branded"),
        )

        found_prices = [norm_p for _, norm_p in claim_trace.find_target_prices(text, subject_ctx=subject_ctx)]
        unexpected_prices = (
            sorted({p for p in found_prices if p and p not in exp_prices_norm})
            if exp_prices_norm
            else []
        )
        matched_forbidden = [
            claim
            for claim in forbidden
            if claim_trace._find_match(
                text, claim, is_regex=False, negation_aware=True, subject_ctx=subject_ctx
            )
            is not None
        ]
        third_party_urls = [u for u in cited_urls if isinstance(u, str) and not _host_matches(u, hosts)]

        row_issues = []
        if unexpected_prices:
            row_issues.append(f"unexpected_prices:{','.join('$' + p for p in unexpected_prices)}")
        if matched_forbidden:
            row_issues.append(f"forbidden_claims:{','.join(matched_forbidden)}")
        row_wrong_claims = wrong_claims_by_index.get(idx, [])
        if row_wrong_claims:
            gt_rule_ids = sorted({str(wc["rule_id"]) for wc in row_wrong_claims})
            row_issues.append(f"wrong_claims:{','.join(gt_rule_ids)}")

        if row_issues:
            findings.append(
                {
                    "index": idx,
                    "engine": engine,
                    "prompt": prompt,
                    "issues": row_issues,
                    "third_party_cited_urls": third_party_urls,
                }
            )
            for url in third_party_urls:
                offending_sources[url]["count"] += 1
                offending_sources[url]["reasons"].update(row_issues)

        sentiment = _classify_branded_sentiment(text, target_signal) if branded else None

        record = {
            "index": idx,
            "engine": engine,
            "prompt": prompt,
            "branded": branded,
            "is_empty": not text.strip(),
            "mentioned": mentioned,
            "strict_mentioned": target_signal["mentioned"],
            "recommended": recommended,
            "position": position,
            "first_pick": first_pick,
            "linked": linked,
            "boilerplate_overlap_pct": overlap,
            "has_drift": bool(row_issues),
            "wrong_claim_count": len(row_wrong_claims),
            "sentiment": sentiment,
            "entity_signals": signals,
            "cited_urls": [str(u) for u in cited_urls if isinstance(u, str)],
        }
        by_engine[engine].append(record)
        by_prompt[(engine, prompt)].append(record)
        if branded:
            branded_records.append(record)
        else:
            unbranded_records.append(record)
            unbranded_by_prompt[prompt].append(record)

    engine_summary = []
    for engine in sorted(by_engine):
        items = by_engine[engine]
        total = len(items)
        mention_pct = round(100.0 * sum(1 for r in items if r["mentioned"]) / total, 1)
        rec_pct = round(100.0 * sum(1 for r in items if r["recommended"]) / total, 1)
        fp_pct = round(100.0 * sum(1 for r in items if r["first_pick"]) / total, 1)
        link_pct = round(100.0 * sum(1 for r in items if r["linked"]) / total, 1)
        drift_count = sum(1 for r in items if r["has_drift"])
        overlaps = [r["boilerplate_overlap_pct"] for r in items if r["boilerplate_overlap_pct"] is not None]
        avg_overlap = round(sum(overlaps) / len(overlaps), 1) if overlaps else None
        positions = [r["position"] for r in items if r["position"] is not None]
        avg_pos = round(sum(positions) / len(positions), 2) if positions else None
        engine_summary.append(
            {
                "engine": engine,
                "runs": total,
                "mention_rate_pct": mention_pct,
                "recommended_rate_pct": rec_pct,
                "first_pick_rate_pct": fp_pct,
                "avg_position": avg_pos,
                "link_rate_pct": link_pct,
                "drift_runs": drift_count,
                "avg_boilerplate_overlap_pct": avg_overlap,
            }
        )

    prompt_consensus = []
    for (engine, prompt) in sorted(by_prompt):
        items = by_prompt[(engine, prompt)]
        total = len(items)
        m_hits = sum(1 for r in items if r["mentioned"])
        rec_hits = sum(1 for r in items if r["recommended"])
        fp_hits = sum(1 for r in items if r["first_pick"])
        l_hits = sum(1 for r in items if r["linked"])
        stable = m_hits in (0, total)
        positions = [r["position"] for r in items if r["position"] is not None]
        avg_pos = round(sum(positions) / len(positions), 2) if positions else None
        consensus_cited = sorted({u for r in items for u in r["cited_urls"] if u})
        prompt_consensus.append(
            {
                "engine": engine,
                "prompt": prompt,
                "branded": items[0]["branded"],
                "runs": total,
                "mention_hits": m_hits,
                "mention_rate_pct": round(100.0 * m_hits / total, 1),
                "recommended_hits": rec_hits,
                "recommended_rate_pct": round(100.0 * rec_hits / total, 1),
                "first_pick_hits": fp_hits,
                "first_pick_rate_pct": round(100.0 * fp_hits / total, 1),
                "avg_position": avg_pos,
                "link_hits": l_hits,
                "link_rate_pct": round(100.0 * l_hits / total, 1),
                "consistent_across_runs": stable,
                "cited_urls": consensus_cited,
            }
        )

    # Idea #1: open_questions on unbranded prompts.
    open_questions = []
    for prompt in sorted(unbranded_by_prompt):
        items = unbranded_by_prompt[prompt]
        total = len(items)
        engines = sorted({r["engine"] for r in items})
        no_rec_runs = sum(
            1 for r in items if not any(sig["recommended"] for sig in r["entity_signals"])
        )
        no_rec_pct = round(100.0 * no_rec_runs / total, 1)

        rec_counts_by_entity: dict[str, int] = defaultdict(int)
        target_rec_runs = 0
        for r in items:
            for sig in r["entity_signals"]:
                if sig["recommended"]:
                    rec_counts_by_entity[sig["name"]] += 1
                    if sig["is_target"]:
                        target_rec_runs += 1

        if rec_counts_by_entity:
            top_brand, top_count = sorted(
                rec_counts_by_entity.items(), key=lambda kv: (-kv[1], kv[0].casefold())
            )[0]
            top_brand_pct = round(100.0 * top_count / total, 1)
        else:
            top_brand = None
            top_brand_pct = 0.0

        reasons = []
        if no_rec_pct >= 50.0:
            reasons.append("no_brand_recommended_gte_50pct")
        if top_brand_pct < 33.3:
            reasons.append("no_single_brand_gte_33_3pct")
        if reasons:
            open_questions.append(
                {
                    "prompt": prompt,
                    "runs": total,
                    "engines": engines,
                    "no_recommendation_runs": no_rec_runs,
                    "no_recommendation_pct": no_rec_pct,
                    "top_recommended_brand": top_brand,
                    "top_recommended_pct": top_brand_pct,
                    "target_brand_recommended_pct": round(100.0 * target_rec_runs / total, 1),
                    "reasons": reasons,
                }
            )
    open_questions.sort(key=lambda q: (-q["no_recommendation_pct"], q["top_recommended_pct"], q["prompt"]))

    # Idea #2: strict unbranded_summary (brand visibility & SOV strictly on unbranded prompts).
    unbranded_summary = _build_unbranded_summary(unbranded_records)
    # Idea #2: strict branded_summary (sentiment & fact-check accuracy strictly on branded prompts).
    branded_summary = _build_branded_summary(branded_records)

    correction_targets = [
        {
            "url": url,
            "drift_citations": info["count"],
            "reasons": sorted(info["reasons"]),
        }
        for url, info in sorted(
            offending_sources.items(), key=lambda kv: (-kv[1]["count"], kv[0])
        )
    ]

    scored_runs = [
        {
            "index": r["index"],
            "engine": r["engine"],
            "prompt": r["prompt"],
            "branded": r["branded"],
            "mentioned": r["mentioned"],
            "recommended": r["recommended"],
            "first_pick": r["first_pick"],
            "position": r["position"],
            "linked": r["linked"],
            "has_drift": r["has_drift"],
            "cited_urls": r["cited_urls"],
        }
        for r in sorted(
            (rec for recs in by_engine.values() for rec in recs),
            key=lambda x: x["index"],
        )
    ]

    report = {
        "brand": brand_clean,
        "total_runs": len(answers),
        "engine_summary": engine_summary,
        "prompt_consensus": prompt_consensus,
        "scored_runs": scored_runs,
        "unbranded_summary": unbranded_summary,
        "branded_summary": branded_summary,
        "open_questions": open_questions,
        "drift_findings": findings,
        "wrong_claims": gt_report["wrong_claims"] if gt_report else [],
        "correction_targets": correction_targets,
    }
    if gt_report is not None:
        report["ground_truth_check"] = gt_report
    _attach_source_kind_metadata(report, answers)
    return report


def _attach_source_kind_metadata(report: dict[str, Any], answers: list[dict[str, Any]]) -> None:
    """Propagate explicit source_kind (e.g. 'search') so search hits are never shown as AI citations."""
    kinds_by_index: dict[int, str] = {}
    for idx, row in enumerate(answers):
        if isinstance(row, dict):
            kind = str(row.get("source_kind") or "").strip().lower()
            if kind:
                kinds_by_index[idx] = kind
    if not kinds_by_index:
        return
    for run in report["scored_runs"]:
        kind = kinds_by_index.get(run["index"])
        if kind:
            run["source_kind"] = kind
    unique_kinds = sorted(set(kinds_by_index.values()))
    report["source_kinds"] = unique_kinds
    search_count = sum(1 for k in kinds_by_index.values() if k == "search")
    if search_count:
        report["search_result_rows"] = search_count
        report["search_result_notice"] = (
            f"Includes {search_count} web search result row(s) (source_kind='search', "
            "not AI-generated answers). Do not present search rows as AI citations."
        )


def _build_unbranded_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    prompt_count = len({r["prompt"] for r in records})
    if total == 0:
        return {
            "prompt_count": 0,
            "runs": 0,
            "visibility_pct": 0.0,
            "mention_rate_pct": 0.0,
            "recommended_pct": 0.0,
            "first_pick_pct": 0.0,
            "direct_link_pct": 0.0,
            "share_of_voice_pct": 0.0,
            "recommended_share_of_voice_pct": 0.0,
            "by_engine": [],
            "competitor_breakdown": [],
        }

    vis_hits = sum(1 for r in records if r["strict_mentioned"])
    rec_hits = sum(1 for r in records if r["recommended"])
    fp_hits = sum(1 for r in records if r["first_pick"])
    link_hits = sum(1 for r in records if r["linked"])

    total_entity_mentions = 0
    target_entity_mentions = 0
    total_entity_recs = 0
    target_entity_recs = 0

    ent_agg: dict[str, dict[str, Any]] = {}
    for r in records:
        for sig in r["entity_signals"]:
            key = sig["name"]
            if key not in ent_agg:
                ent_agg[key] = {
                    "name": sig["name"],
                    "domain": sig["domain"],
                    "is_target": sig["is_target"],
                    "mention_runs": 0,
                    "recommended_runs": 0,
                    "first_pick_runs": 0,
                    "positions": [],
                }
            if sig["mentioned"]:
                ent_agg[key]["mention_runs"] += 1
                total_entity_mentions += 1
                if sig["is_target"]:
                    target_entity_mentions += 1
                if sig["position"] is not None:
                    ent_agg[key]["positions"].append(sig["position"])
            if sig["recommended"]:
                ent_agg[key]["recommended_runs"] += 1
                total_entity_recs += 1
                if sig["is_target"]:
                    target_entity_recs += 1
            if sig["first_pick"]:
                ent_agg[key]["first_pick_runs"] += 1

    sov_pct = round(100.0 * target_entity_mentions / total_entity_mentions, 1) if total_entity_mentions else 0.0
    rec_sov_pct = round(100.0 * target_entity_recs / total_entity_recs, 1) if total_entity_recs else 0.0

    by_eng: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_eng[r["engine"]].append(r)

    by_engine = []
    for eng in sorted(by_eng):
        er = by_eng[eng]
        et = len(er)
        e_vis = round(100.0 * sum(1 for r in er if r["strict_mentioned"]) / et, 1)
        e_rec = round(100.0 * sum(1 for r in er if r["recommended"]) / et, 1)
        e_fp = round(100.0 * sum(1 for r in er if r["first_pick"]) / et, 1)
        e_link = round(100.0 * sum(1 for r in er if r["linked"]) / et, 1)
        e_tot_m = sum(1 for r in er for s in r["entity_signals"] if s["mentioned"])
        e_tgt_m = sum(1 for r in er for s in r["entity_signals"] if s["mentioned"] and s["is_target"])
        e_sov = round(100.0 * e_tgt_m / e_tot_m, 1) if e_tot_m else 0.0
        by_engine.append(
            {
                "engine": eng,
                "runs": et,
                "visibility_pct": e_vis,
                "recommended_pct": e_rec,
                "first_pick_pct": e_fp,
                "direct_link_pct": e_link,
                "share_of_voice_pct": e_sov,
            }
        )

    competitor_breakdown = []
    for info in sorted(
        ent_agg.values(),
        key=lambda x: (-x["recommended_runs"], -x["mention_runs"], not x["is_target"], x["name"].casefold()),
    ):
        pos_list = info["positions"]
        competitor_breakdown.append(
            {
                "name": info["name"],
                "domain": info["domain"],
                "is_target": info["is_target"],
                "mention_runs": info["mention_runs"],
                "mention_rate_pct": round(100.0 * info["mention_runs"] / total, 1),
                "recommended_runs": info["recommended_runs"],
                "recommended_rate_pct": round(100.0 * info["recommended_runs"] / total, 1),
                "first_pick_runs": info["first_pick_runs"],
                "first_pick_rate_pct": round(100.0 * info["first_pick_runs"] / total, 1),
                "avg_position": round(sum(pos_list) / len(pos_list), 2) if pos_list else None,
                "share_of_voice_pct": (
                    round(100.0 * info["mention_runs"] / total_entity_mentions, 1)
                    if total_entity_mentions
                    else 0.0
                ),
            }
        )

    vis_pct = round(100.0 * vis_hits / total, 1)
    return {
        "prompt_count": prompt_count,
        "runs": total,
        "visibility_pct": vis_pct,
        "mention_rate_pct": vis_pct,
        "recommended_pct": round(100.0 * rec_hits / total, 1),
        "first_pick_pct": round(100.0 * fp_hits / total, 1),
        "direct_link_pct": round(100.0 * link_hits / total, 1),
        "share_of_voice_pct": sov_pct,
        "recommended_share_of_voice_pct": rec_sov_pct,
        "by_engine": by_engine,
        "competitor_breakdown": competitor_breakdown,
    }


def _build_branded_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    prompt_count = len({r["prompt"] for r in records})
    if total == 0:
        return {
            "excluded_from_unbranded_visibility": True,
            "prompt_count": 0,
            "runs": 0,
            "empty_runs": 0,
            "mention_rate_pct": 0.0,
            "recommended_pct": 0.0,
            "direct_link_pct": 0.0,
            "sentiment_breakdown": {"positive": 0, "neutral": 0, "negative": 0},
            "positive_sentiment_pct": 0.0,
            "fact_accuracy_pct": None,
            "drift_runs": 0,
            "wrong_claim_count": 0,
            "by_engine": [],
        }

    sentiment_counts = {"positive": 0, "neutral": 0, "negative": 0}
    for r in records:
        s = r.get("sentiment") or "neutral"
        sentiment_counts[s] = sentiment_counts.get(s, 0) + 1

    empty_runs = sum(1 for r in records if r.get("is_empty"))
    measurable = [r for r in records if not r.get("is_empty")]
    drift_runs = sum(1 for r in measurable if r["has_drift"])
    wrong_claim_count = sum(int(r.get("wrong_claim_count", 0)) for r in records)
    fact_accuracy_pct = (
        round(100.0 * (len(measurable) - drift_runs) / len(measurable), 1)
        if measurable
        else None
    )

    by_eng: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_eng[r["engine"]].append(r)

    by_engine = []
    for eng in sorted(by_eng):
        er = by_eng[eng]
        et = len(er)
        e_measurable = [r for r in er if not r.get("is_empty")]
        e_drift = sum(1 for r in e_measurable if r["has_drift"])
        e_pos = sum(1 for r in er if r.get("sentiment") == "positive")
        e_acc = (
            round(100.0 * (len(e_measurable) - e_drift) / len(e_measurable), 1)
            if e_measurable
            else None
        )
        by_engine.append(
            {
                "engine": eng,
                "runs": et,
                "direct_link_pct": round(100.0 * sum(1 for r in er if r["linked"]) / et, 1),
                "fact_accuracy_pct": e_acc,
                "drift_runs": e_drift,
                "positive_sentiment_pct": round(100.0 * e_pos / et, 1),
            }
        )

    return {
        "excluded_from_unbranded_visibility": True,
        "prompt_count": prompt_count,
        "runs": total,
        "empty_runs": empty_runs,
        "mention_rate_pct": round(100.0 * sum(1 for r in records if r["mentioned"]) / total, 1),
        "recommended_pct": round(100.0 * sum(1 for r in records if r["recommended"]) / total, 1),
        "direct_link_pct": round(100.0 * sum(1 for r in records if r["linked"]) / total, 1),
        "sentiment_breakdown": sentiment_counts,
        "positive_sentiment_pct": round(100.0 * sentiment_counts["positive"] / total, 1),
        "fact_accuracy_pct": fact_accuracy_pct,
        "drift_runs": drift_runs,
        "wrong_claim_count": wrong_claim_count,
        "by_engine": by_engine,
    }


def _snapshot_brand_meta(snapshot: Any) -> tuple[str, list[str], list[str]]:
    """Extract (brand, hosts, aliases) metadata from a scored snapshot or native fanout report."""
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
            hosts.append(str(target["domain"]).strip().casefold())
        for h in target.get("brand_hosts") or ():
            hc = str(h).strip().casefold()
            if hc and hc not in hosts:
                hosts.append(hc)
        for a in target.get("aliases") or ():
            ac = str(a).strip()
            if ac and ac not in aliases:
                aliases.append(ac)
    return brand, hosts, aliases


def _surface_votes(
    row,
    snap_brand,
    eff_hosts,
    eff_aliases,
    competitors,
    row_brands,
    mention_hits_total,
    rec_hits_total,
    weight_total,
    target_names_cf,
    row_rec_brands,
):
    if "link_rate_pct" in row:
        _parse_finite_pct(row["link_rate_pct"], "snapshot.link_rate_pct")

    # Determine mention/recommendation on this row (supporting weighted consensus rows + answer_text + fanout traces).
    answer_val = row.get("answer") if "answer" in row else row.get("answer_text")
    is_aggregated = (
        answer_val is None
        and isinstance(row.get("runs"), int)
        and not isinstance(row.get("runs"), bool)
        and row["runs"] > 0
        and (
            "mention_hits" in row
            or "mention_rate_pct" in row
            or "recommended_hits" in row
            or "recommended_rate_pct" in row
        )
    )

    if answer_val is not None and snap_brand:
        sigs = extract_entity_signals(
            str(answer_val or ""),
            brand=snap_brand,
            brand_hosts=eff_hosts,
            brand_aliases=eff_aliases,
            competitors=competitors,
            strict_single_word_case=True,
        )
        target_sig = sigs[0]
        m_val = bool(row["mentioned"]) if isinstance(row.get("mentioned"), bool) else target_sig["mentioned"]
        r_val = (
            bool(row["recommended"]) if isinstance(row.get("recommended"), bool) else target_sig["recommended"]
        )
        for sig in sigs:
            if sig["mentioned"]:
                row_brands.add(sig["name"].casefold())
        mention_hits_total += 1.0 if m_val else 0.0
        rec_hits_total += 1.0 if r_val else 0.0
        weight_total += 1
    elif is_aggregated:
        w = int(row["runs"])
        if isinstance(row.get("mention_hits"), int) and not isinstance(row.get("mention_hits"), bool):
            m_hits = float(row["mention_hits"])
        elif "mention_rate_pct" in row:
            m_hits = _parse_finite_pct(row["mention_rate_pct"], "snapshot.mention_rate_pct") * w / 100.0
        else:
            m_hits = float(w) if bool(row_brands & target_names_cf) else 0.0

        if isinstance(row.get("recommended_hits"), int) and not isinstance(row.get("recommended_hits"), bool):
            r_hits = float(row["recommended_hits"])
        elif "recommended_rate_pct" in row:
            r_hits = _parse_finite_pct(row["recommended_rate_pct"], "snapshot.recommended_rate_pct") * w / 100.0
        else:
            r_hits = float(w) if bool(row_rec_brands & target_names_cf) else 0.0

        if m_hits > 0 and snap_brand:
            row_brands.add(snap_brand.casefold())
        mention_hits_total += m_hits
        rec_hits_total += r_hits
        weight_total += w
    else:
        if isinstance(row.get("mentioned"), bool):
            m_val = row["mentioned"]
        elif isinstance(row.get("brand_mentioned"), bool):
            m_val = row["brand_mentioned"]
        elif "mention_rate_pct" in row:
            m_val = _parse_finite_pct(row["mention_rate_pct"], "snapshot.mention_rate_pct") >= 50.0
        elif "bucket" in row and ("brand_cited_count" in row or "brand_in_fanout" in row):
            m_val = bool(int(row.get("brand_cited_count") or 0) > 0 or row.get("bucket") == "CITED")
        else:
            m_val = bool(row_brands & target_names_cf)

        if isinstance(row.get("recommended"), bool):
            r_val = row["recommended"]
        elif isinstance(row.get("brand_recommended"), bool):
            r_val = row["brand_recommended"]
        elif "recommended_rate_pct" in row:
            r_val = _parse_finite_pct(row["recommended_rate_pct"], "snapshot.recommended_rate_pct") >= 50.0
        elif row_rec_brands:
            r_val = bool(row_rec_brands & target_names_cf)
        elif "bucket" in row and "cited_but_not_top_ranked" in row:
            r_val = bool(m_val and not row.get("cited_but_not_top_ranked"))
        else:
            r_val = False

        if m_val and snap_brand:
            row_brands.add(snap_brand.casefold())
        mention_hits_total += 1.0 if m_val else 0.0
        rec_hits_total += 1.0 if r_val else 0.0
        weight_total += 1
    return mention_hits_total, rec_hits_total, weight_total


def _surface_entities(row, citations_set, funnel_cited_urls, grouped):
    row_brands: set[str] = set()
    row_rec_brands: set[str] = set()
    row_has_cites = False
    # Collect cited URLs from multiple common shapes (brand_audit, fanout, consumer capture).
    for url_field in ("cited_urls", "citations", "urls", "sources"):
        raw_urls = row.get(url_field)
        if isinstance(raw_urls, list):
            for u in raw_urls:
                if isinstance(u, str):
                    nu = _normalize_citation_url(u)
                    if nu:
                        citations_set.add(nu)
                        row_has_cites = True
                elif isinstance(u, dict) and u.get("url"):
                    nu = _normalize_citation_url(str(u["url"]))
                    if nu:
                        citations_set.add(nu)
                        row_has_cites = True

    # Fallback for native single-prompt analyze_fanout() reports where URLs live under funnel.cited_urls.
    if not row_has_cites and funnel_cited_urls and len(grouped) == 1:
        for u in funnel_cited_urls:
            nu = _normalize_citation_url(u)
            if nu:
                citations_set.add(nu)

    # Collect explicit brand lists for the current row only (order-independent consensus).
    for bfield in ("brands", "mentioned_brands", "recommended_brands", "entities"):
        raw_b = row.get(bfield)
        if isinstance(raw_b, list):
            for b in raw_b:
                if isinstance(b, str) and b.strip():
                    bcf = b.strip().casefold()
                    row_brands.add(bcf)
                    if bfield == "recommended_brands":
                        row_rec_brands.add(bcf)
                elif isinstance(b, dict) and b.get("name"):
                    bcf = str(b["name"]).strip().casefold()
                    if b.get("mentioned", True):
                        row_brands.add(bcf)
                    if b.get("recommended") is True or bfield == "recommended_brands":
                        row_rec_brands.add(bcf)
    return row_brands, row_rec_brands


def _extract_surface_rows(
    snapshot: Any,
    *,
    brand: str | None = None,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Normalize an API or consumer-app/fanout snapshot into per-prompt comparison records."""
    meta_brand, meta_hosts, meta_aliases = _snapshot_brand_meta(snapshot)
    snap_brand = str(brand or "").strip() or meta_brand
    eff_hosts = list(brand_hosts)
    for h in meta_hosts:
        if h not in eff_hosts:
            eff_hosts.append(h)
    eff_aliases = list(brand_aliases)
    for a in meta_aliases:
        if a not in eff_aliases:
            eff_aliases.append(a)

    rows_raw: list[dict[str, Any]] = []
    funnel_cited_urls: list[str] = []

    if isinstance(snapshot, list):
        rows_raw = snapshot
    elif isinstance(snapshot, dict):
        if isinstance(snapshot.get("answers"), list):
            rows_raw = snapshot["answers"]
        elif isinstance(snapshot.get("runs"), list):
            rows_raw = snapshot["runs"]
        elif isinstance(snapshot.get("scored_runs"), list):
            rows_raw = snapshot["scored_runs"]
        elif isinstance(snapshot.get("traces"), list):
            rows_raw = snapshot["traces"]
            funnel = snapshot.get("funnel")
            if isinstance(funnel, dict) and isinstance(funnel.get("cited_urls"), list):
                funnel_cited_urls = [str(u) for u in funnel["cited_urls"] if isinstance(u, str)]
        elif isinstance(snapshot.get("prompts"), list):
            rows_raw = snapshot["prompts"]
        elif isinstance(snapshot.get("prompt_consensus"), list):
            rows_raw = snapshot["prompt_consensus"]
        else:
            raise ValueError(
                "Snapshot must contain 'answers', 'runs', 'scored_runs', 'traces', 'prompts', or 'prompt_consensus' list"
            )
    else:
        raise ValueError("Snapshot must be a JSON object or list of prompt records")

    target_names_cf: set[str] = set()
    if snap_brand:
        target_names_cf.add(snap_brand.casefold())
    for a in eff_aliases:
        if str(a).strip():
            target_names_cf.add(str(a).strip().casefold())
    for h in eff_hosts:
        if str(h).strip():
            target_names_cf.add(str(h).strip().casefold())

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    display_prompt: dict[str, str] = {}

    for idx, row in enumerate(rows_raw):
        require(isinstance(row, dict), f"snapshot[{idx}] must be an object")
        prompt_text = str(row.get("prompt") or row.get("query") or "").strip()
        require(bool(prompt_text), f"snapshot[{idx}] missing prompt/query")
        pkey = _normalize_prompt_key(prompt_text)
        display_prompt.setdefault(pkey, prompt_text)
        grouped[pkey].append(row)

    out: dict[str, dict[str, Any]] = {}
    for pkey, items in grouped.items():
        mention_hits_total = 0.0
        rec_hits_total = 0.0
        weight_total = 0
        brands_set: set[str] = set()
        citations_set: set[str] = set()

        for row in items:
            row_brands, row_rec_brands = _surface_entities(row, citations_set, funnel_cited_urls, grouped)

            mention_hits_total, rec_hits_total, weight_total = _surface_votes(
                row=row,
                snap_brand=snap_brand,
                eff_hosts=eff_hosts,
                eff_aliases=eff_aliases,
                competitors=competitors,
                row_brands=row_brands,
                mention_hits_total=mention_hits_total,
                rec_hits_total=rec_hits_total,
                weight_total=weight_total,
                target_names_cf=target_names_cf,
                row_rec_brands=row_rec_brands,
            )

            brands_set.update(row_brands)

        mentioned_consensus = (mention_hits_total / weight_total) >= 0.5 if weight_total else False
        recommended_consensus = (rec_hits_total / weight_total) >= 0.5 if weight_total else False
        out[pkey] = {
            "prompt": display_prompt[pkey],
            "runs": weight_total,
            "mentioned": mentioned_consensus,
            "recommended": recommended_consensus,
            "brands": brands_set,
            "citations": citations_set,
        }

    return snap_brand, out


def compare_surfaces(
    api_snapshot,
    app_snapshot,
    *,
    brand=None,
    brand_hosts=(),
    brand_aliases=(),
    competitors=(),
) -> dict[str, Any]:
    """Compare automated API runs against signed-in consumer-app / fanout snapshots on matching prompts."""
    api_meta_brand, api_meta_hosts, api_meta_aliases = _snapshot_brand_meta(api_snapshot)
    app_meta_brand, app_meta_hosts, app_meta_aliases = _snapshot_brand_meta(app_snapshot)
    explicit_brand = str(brand or "").strip()
    if (
        not explicit_brand
        and api_meta_brand
        and app_meta_brand
        and api_meta_brand.casefold() != app_meta_brand.casefold()
    ):
        raise ValueError(
            f"Brand mismatch between API snapshot ({api_meta_brand}) and app snapshot ({app_meta_brand})"
        )
    inferred_brand = explicit_brand or api_meta_brand or app_meta_brand
    require(
        bool(inferred_brand),
        "compare_surfaces requires a non-empty brand (pass brand/--brand or include 'brand' / 'target.brand' in snapshot)",
    )

    merged_hosts = list(brand_hosts)
    for h in (*api_meta_hosts, *app_meta_hosts):
        if h not in merged_hosts:
            merged_hosts.append(h)
    merged_aliases = list(brand_aliases)
    for a in (*api_meta_aliases, *app_meta_aliases):
        if a not in merged_aliases:
            merged_aliases.append(a)

    api_brand, api_map = _extract_surface_rows(
        api_snapshot,
        brand=inferred_brand,
        brand_hosts=merged_hosts,
        brand_aliases=merged_aliases,
        competitors=competitors,
    )
    app_brand, app_map = _extract_surface_rows(
        app_snapshot,
        brand=inferred_brand or api_brand,
        brand_hosts=merged_hosts,
        brand_aliases=merged_aliases,
        competitors=competitors,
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


def render_surface_comparison_markdown(report: dict[str, Any]) -> str:
    """Render a Markdown report comparing API vs consumer-app / fanout surface outputs."""
    brand = str(report.get("brand") or "Brand")
    lines = [
        f"# API vs. Consumer-App Surface Divergence: {md(brand)}",
        "",
        f"- Matched prompts: **{report.get('matched_prompts', 0)}**",
        f"- Brand mention agreement: **{report.get('brand_mention_agreement_pct', 0.0)}%**",
        f"- Recommendation agreement: **{report.get('recommendation_agreement_pct', 0.0)}%**",
        f"- Brand overlap (Jaccard): **{report.get('brand_overlap_pct', 0.0)}%**",
        f"- Citation overlap (Jaccard): **{report.get('citation_overlap_pct', 0.0)}%**",
        f"- API-only wins: **{len(report.get('api_only_wins') or [])}** | "
        f"App-only wins: **{len(report.get('app_only_wins') or [])}**",
        "",
    ]

    if report.get("api_only_wins"):
        lines.extend(["## API-Only Wins", ""])
        for w in report["api_only_wins"]:
            lines.append(
                f"- {md(w['prompt'])} (API mentioned={w['api_mentioned']}, rec={w['api_recommended']} "
                f"vs App mentioned={w['app_mentioned']}, rec={w['app_recommended']})"
            )
        lines.append("")

    if report.get("app_only_wins"):
        lines.extend(["## Consumer-App-Only Wins", ""])
        for w in report["app_only_wins"]:
            lines.append(
                f"- {md(w['prompt'])} (App mentioned={w['app_mentioned']}, rec={w['app_recommended']} "
                f"vs API mentioned={w['api_mentioned']}, rec={w['api_recommended']})"
            )
        lines.append("")

    divergent = report.get("divergent_prompts") or []
    lines.extend(["## Divergent Prompts", ""])
    if divergent:
        lines.extend(
            [
                "| Prompt | API (Mention/Rec) | App (Mention/Rec) | Brand Overlap | Citation Overlap | Reasons |",
                "| --- | --- | --- | ---: | ---: | --- |",
            ]
        )
        for row in divergent:
            bo = "n/a" if row.get("brand_overlap_pct") is None else f"{row['brand_overlap_pct']}%"
            co = "n/a" if row.get("citation_overlap_pct") is None else f"{row['citation_overlap_pct']}%"
            reasons = ", ".join(row.get("divergence_reasons") or [])
            lines.append(
                f"| {md(row['prompt'])} | {row['api_mentioned']}/{row['api_recommended']} | "
                f"{row['app_mentioned']}/{row['app_recommended']} | {bo} | {co} | {md(reasons)} |"
            )
    else:
        lines.append("No divergent prompts detected across matched pairs.")
    lines.append("")
    return "\n".join(lines)


def _render_score_md(report):
    lines = [
        f"# Brand Audit Consensus Report: {md(report['brand'])}",
        "",
    ]
    if report.get("search_result_notice"):
        lines.extend([f"> **Note:** {report['search_result_notice']}", ""])
    lines.extend(
        [
            f"Total observed runs: {report['total_runs']}",
            "",
            "## By Engine",
            "",
            "| Engine | Runs | Mention % | Recommended % | First-Pick % | Link % | Drift Runs | Avg Boilerplate % |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in report["engine_summary"]:
        bp = "n/a" if row["avg_boilerplate_overlap_pct"] is None else f"{row['avg_boilerplate_overlap_pct']}%"
        lines.append(
            f"| {md(row['engine'])} | {row['runs']} | {row['mention_rate_pct']}% | "
            f"{row.get('recommended_rate_pct', 0.0)}% | {row.get('first_pick_rate_pct', 0.0)}% | "
            f"{row['link_rate_pct']}% | {row['drift_runs']} | {bp} |"
        )

    unbranded = report.get("unbranded_summary")
    if unbranded and unbranded.get("runs", 0) > 0:
        lines.extend(
            [
                "",
                "## Unbranded Visibility Summary (Branded Prompts Excluded)",
                "",
                f"- Prompts: {unbranded['prompt_count']} | Runs: {unbranded['runs']}",
                f"- Visibility: {unbranded['visibility_pct']}% | Share of Voice: {unbranded['share_of_voice_pct']}%",
                f"- Recommended: {unbranded['recommended_pct']}% | First Pick: {unbranded['first_pick_pct']}% | "
                f"Direct Link: {unbranded['direct_link_pct']}%",
            ]
        )

    branded = report.get("branded_summary")
    if branded and branded.get("runs", 0) > 0:
        sb = branded["sentiment_breakdown"]
        acc_disp = "n/a" if branded.get("fact_accuracy_pct") is None else f"{branded['fact_accuracy_pct']}%"
        lines.extend(
            [
                "",
                "## Branded Sentiment & Fact-Check Summary (Excluded from Visibility)",
                "",
                f"- Prompts: {branded['prompt_count']} | Runs: {branded['runs']}",
                f"- Fact Accuracy: {acc_disp} | Drift Runs: {branded['drift_runs']} | "
                f"Wrong Claims: {branded['wrong_claim_count']}",
                f"- Sentiment: positive={sb['positive']}, neutral={sb['neutral']}, negative={sb['negative']}",
            ]
        )

    if report.get("open_questions"):
        lines.extend(
            [
                "",
                "## Open Questions (Uncontested Opportunities)",
                "",
                "| Prompt | Runs | No-Rec % | Top Brand | Top Rec % | Reasons |",
                "| --- | ---: | ---: | --- | ---: | --- |",
            ]
        )
        for oq in report["open_questions"]:
            top_b = md(oq["top_recommended_brand"]) if oq["top_recommended_brand"] else "none"
            lines.append(
                f"| {md(oq['prompt'])} | {oq['runs']} | {oq['no_recommendation_pct']}% | "
                f"{top_b} | {oq['top_recommended_pct']}% | {md(', '.join(oq['reasons']))} |"
            )

    lines.extend(
        [
            "",
            "## Multi-Run Prompt Consensus",
            "",
            "| Engine | Prompt | Branded | Runs | Mention % | Rec % | First-Pick % | Link % | Stable |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for row in report["prompt_consensus"]:
        lines.append(
            f"| {md(row['engine'])} | {md(row['prompt'])} | {'yes' if row.get('branded') else 'no'} | "
            f"{row['runs']} | {row['mention_rate_pct']}% | {row.get('recommended_rate_pct', 0.0)}% | "
            f"{row.get('first_pick_rate_pct', 0.0)}% | {row['link_rate_pct']}% | "
            f"{'yes' if row['consistent_across_runs'] else 'no'} |"
        )
    if report["correction_targets"]:
        lines.extend(["", "## Cited Sources Carrying Drift", ""])
        for target in report["correction_targets"]:
            lines.append(
                f"- {md(target['url'])} ({target['drift_citations']}x): "
                f"{md(', '.join(target['reasons']))}"
            )
    return "\n".join(lines) + "\n"


def _render_score_csv(report):
    buf = io.StringIO(newline="")
    fields = [
        "engine",
        "prompt",
        "branded",
        "runs",
        "mention_hits",
        "mention_rate_pct",
        "recommended_hits",
        "recommended_rate_pct",
        "first_pick_hits",
        "first_pick_rate_pct",
        "avg_position",
        "link_hits",
        "link_rate_pct",
        "consistent_across_runs",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in report["prompt_consensus"]:
        writer.writerow(row)
    return buf.getvalue()


def weighted_rate(rows, field):
    """Pool reported percentages by observation count, omitting unavailable rates."""
    total = 0
    weighted = 0.0
    for row in rows:
        if row.get(field) is not None:
            runs = int(row.get("runs", 1))
            weighted += float(row[field]) * runs
            total += runs
    return round(weighted / total, 2) if total else None


def _noise_floor_pct(base_runs, curr_runs, min_delta_pct):
    """Single-run flip noise floor (+0.2 rounding slack) so 1-of-3 jitter is not misread as verified lift."""
    smallest = min(max(1, int(base_runs or 1)), max(1, int(curr_runs or 1)))
    return max(float(min_delta_pct), round(100.0 / smallest, 1) + 0.2)


def _classify_prompt_change(base_row, curr_row, min_delta_pct):
    m_delta = round(float(curr_row["mention_rate_pct"]) - float(base_row["mention_rate_pct"]), 1)
    l_delta = round(float(curr_row["link_rate_pct"]) - float(base_row["link_rate_pct"]), 1)
    base_stable = bool(base_row.get("consistent_across_runs", True))
    curr_stable = bool(curr_row.get("consistent_across_runs", True))
    noise_floor = _noise_floor_pct(base_row.get("runs", 1), curr_row.get("runs", 1), min_delta_pct)
    strong_signal = (abs(m_delta) > noise_floor) or (abs(l_delta) > noise_floor) or (base_stable and curr_stable)

    gain = max(m_delta, l_delta)
    loss = -min(m_delta, l_delta)
    if m_delta >= 0 and gain > 0 and gain >= min_delta_pct and (curr_stable or strong_signal):
        status = "VERIFIED_LIFT"
    elif loss > 0 and loss >= min_delta_pct and (curr_stable or strong_signal):
        status = "REGRESSED"
    elif not base_stable or not curr_stable:
        status = "NOISY"
    else:
        status = "UNCHANGED"
    return m_delta, l_delta, status


def diff_brand_audits(baseline_report, current_report, *, min_delta_pct=10.0):
    """Compare baseline and current brand-audit consensus reports to separate verified lift from run noise."""
    require(isinstance(baseline_report, dict), "baseline_report must be an object")
    require(isinstance(current_report, dict), "current_report must be an object")
    require(isinstance(min_delta_pct, (int, float)) and 0.0 <= min_delta_pct <= 100.0, "min_delta_pct must be 0..100")

    base_brand = str(baseline_report.get("brand") or "").strip()
    curr_brand = str(current_report.get("brand") or base_brand).strip()
    if base_brand and curr_brand and base_brand.casefold() != curr_brand.casefold():
        raise ValueError(f"Brand mismatch between baseline ({base_brand}) and current ({curr_brand})")

    base_prompts = {
        (str(r.get("engine", "unknown")), str(r.get("prompt", "")).strip()): r
        for r in (baseline_report.get("prompt_consensus") or [])
        if isinstance(r, dict)
    }
    curr_prompts = {
        (str(r.get("engine", "unknown")), str(r.get("prompt", "")).strip()): r
        for r in (current_report.get("prompt_consensus") or [])
        if isinstance(r, dict)
    }
    require(bool(base_prompts) and bool(curr_prompts), "Both baseline and current reports require prompt_consensus")

    prompt_diffs = []
    counts = defaultdict(int)
    for key in sorted(set(base_prompts) & set(curr_prompts)):
        b_row, c_row = base_prompts[key], curr_prompts[key]
        m_delta, l_delta, status = _classify_prompt_change(b_row, c_row, float(min_delta_pct))
        counts[status] += 1
        prompt_diffs.append(
            {
                "engine": key[0],
                "prompt": key[1],
                "baseline_runs": int(b_row.get("runs", 1)),
                "current_runs": int(c_row.get("runs", 1)),
                "baseline_mention_rate_pct": float(b_row.get("mention_rate_pct", 0.0)),
                "current_mention_rate_pct": float(c_row.get("mention_rate_pct", 0.0)),
                "mention_delta_pct": m_delta,
                "baseline_link_rate_pct": float(b_row.get("link_rate_pct", 0.0)),
                "current_link_rate_pct": float(c_row.get("link_rate_pct", 0.0)),
                "link_delta_pct": l_delta,
                "baseline_consistent": bool(b_row.get("consistent_across_runs", True)),
                "current_consistent": bool(c_row.get("consistent_across_runs", True)),
                "status": status,
            }
        )

    added = [{"engine": k[0], "prompt": k[1]} for k in sorted(set(curr_prompts) - set(base_prompts))]
    removed = [{"engine": k[0], "prompt": k[1]} for k in sorted(set(base_prompts) - set(curr_prompts))]

    base_engines = {
        str(r.get("engine", "unknown")): r
        for r in (baseline_report.get("engine_summary") or [])
        if isinstance(r, dict)
    }
    curr_engines = {
        str(r.get("engine", "unknown")): r
        for r in (current_report.get("engine_summary") or [])
        if isinstance(r, dict)
    }
    engine_deltas = []
    for engine in sorted(set(base_engines) | set(curr_engines)):
        b_e = base_engines.get(engine, {})
        c_e = curr_engines.get(engine, {})
        b_m = float(b_e.get("mention_rate_pct", 0.0))
        c_m = float(c_e.get("mention_rate_pct", 0.0))
        b_l = float(b_e.get("link_rate_pct", 0.0))
        c_l = float(c_e.get("link_rate_pct", 0.0))
        b_d = int(b_e.get("drift_runs", 0))
        c_d = int(c_e.get("drift_runs", 0))
        engine_deltas.append(
            {
                "engine": engine,
                "baseline_mention_rate_pct": b_m,
                "current_mention_rate_pct": c_m,
                "mention_delta_pct": round(c_m - b_m, 1),
                "baseline_link_rate_pct": b_l,
                "current_link_rate_pct": c_l,
                "link_delta_pct": round(c_l - b_l, 1),
                "drift_runs_delta": c_d - b_d,
            }
        )

    base_targets = {str(t.get("url")) for t in (baseline_report.get("correction_targets") or []) if isinstance(t, dict) and t.get("url")}
    curr_targets = {str(t.get("url")) for t in (current_report.get("correction_targets") or []) if isinstance(t, dict) and t.get("url")}

    lifted = counts["VERIFIED_LIFT"]
    regressed = counts["REGRESSED"]
    noisy = counts["NOISY"]
    if len(prompt_diffs) == 0:
        verdict = "INSUFFICIENT_DATA"
    elif lifted > 0 and regressed == 0:
        verdict = "VERIFIED_LIFT"
    elif regressed > 0 and lifted == 0:
        verdict = "REGRESSED"
    elif lifted > 0 and regressed > 0:
        verdict = "MIXED"
    elif noisy > 0:
        verdict = "NOISY"
    else:
        verdict = "UNCHANGED"

    return {
        "ok": verdict not in ("REGRESSED", "INSUFFICIENT_DATA"),
        "brand": curr_brand or base_brand,
        "verdict": verdict,
        "min_delta_pct": float(min_delta_pct),
        "summary": {
            "compared_prompts": len(prompt_diffs),
            "verified_lift": lifted,
            "regressed": regressed,
            "noisy": noisy,
            "unchanged": counts["UNCHANGED"],
            "added_prompts": len(added),
            "removed_prompts": len(removed),
        },
        "engine_deltas": engine_deltas,
        "prompt_diffs": prompt_diffs,
        "added_prompts": added,
        "removed_prompts": removed,
        "drift_target_churn": {
            "resolved": sorted(base_targets - curr_targets),
            "new": sorted(curr_targets - base_targets),
            "persistent": sorted(base_targets & curr_targets),
        },
    }


def trend_brand_audits(snapshots, *, min_delta_pct=10.0):
    """Aggregate chronological scored brand-audit snapshots into a longitudinal measurement series."""
    require(isinstance(snapshots, list) and len(snapshots) >= 2, "Provide at least 2 chronological snapshots")
    ordered = sorted(snapshots, key=lambda s: str(s.get("label") or s.get("date") or ""))
    series = []
    for item in ordered:
        label = str(item.get("label") or item.get("date") or "snapshot")
        rep = item["report"]
        engines = {
            str(e.get("engine", "unknown")): {
                "runs": int(e.get("runs", 0)),
                "mention_rate_pct": float(e.get("mention_rate_pct", 0.0)),
                "link_rate_pct": float(e.get("link_rate_pct", 0.0)),
                "drift_runs": int(e.get("drift_runs", 0)),
            }
            for e in (rep.get("engine_summary") or [])
            if isinstance(e, dict)
        }
        series.append({"label": label, "total_runs": int(rep.get("total_runs", 0)), "engines": engines})

    step_diffs = []
    for prev_item, curr_item in zip(ordered, ordered[1:]):
        step = diff_brand_audits(prev_item["report"], curr_item["report"], min_delta_pct=min_delta_pct)
        step_diffs.append(
            {
                "from": str(prev_item.get("label") or prev_item.get("date") or "prev"),
                "to": str(curr_item.get("label") or curr_item.get("date") or "curr"),
                "verdict": step["verdict"],
                "summary": step["summary"],
            }
        )

    cumulative = diff_brand_audits(ordered[0]["report"], ordered[-1]["report"], min_delta_pct=min_delta_pct)
    return {
        "ok": cumulative["verdict"] not in ("REGRESSED", "INSUFFICIENT_DATA"),
        "brand": cumulative["brand"],
        "snapshot_count": len(ordered),
        "first_label": series[0]["label"],
        "latest_label": series[-1]["label"],
        "cumulative_verdict": cumulative["verdict"],
        "cumulative_summary": cumulative["summary"],
        "cumulative_engine_deltas": cumulative["engine_deltas"],
        "step_diffs": step_diffs,
        "series": series,
    }


def _render_diff_md(report):
    s = report["summary"]
    lines = [
        f"# Brand Audit Longitudinal Diff: {md(report['brand'])}",
        "",
        f"Verdict: **{report['verdict']}** "
        f"(compared={s['compared_prompts']}, verified_lift={s['verified_lift']}, "
        f"regressed={s['regressed']}, noisy={s['noisy']}, unchanged={s['unchanged']})",
        "",
        "## Engine Deltas",
        "",
        "| Engine | Mention (Base -> Curr) | Delta | Link (Base -> Curr) | Delta | Drift Delta |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for e in report["engine_deltas"]:
        lines.append(
            f"| {md(e['engine'])} | {e['baseline_mention_rate_pct']}% -> {e['current_mention_rate_pct']}% | "
            f"{e['mention_delta_pct']:+.1f}% | {e['baseline_link_rate_pct']}% -> {e['current_link_rate_pct']}% | "
            f"{e['link_delta_pct']:+.1f}% | {e['drift_runs_delta']:+d} |"
        )
    lines.extend(
        [
            "",
            "## Per-Prompt Measurement Verification",
            "",
            "| Engine | Prompt | Mention Delta | Link Delta | Status |",
            "| --- | --- | ---: | ---: | --- |",
        ]
    )
    for row in report["prompt_diffs"]:
        lines.append(
            f"| {md(row['engine'])} | {md(row['prompt'])} | {row['mention_delta_pct']:+.1f}% | "
            f"{row['link_delta_pct']:+.1f}% | {row['status']} |"
        )
    return "\n".join(lines) + "\n"


def _render_diff_csv(report):
    buf = io.StringIO(newline="")
    fields = [
        "engine",
        "prompt",
        "baseline_runs",
        "current_runs",
        "baseline_mention_rate_pct",
        "current_mention_rate_pct",
        "mention_delta_pct",
        "baseline_link_rate_pct",
        "current_link_rate_pct",
        "link_delta_pct",
        "status",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in report["prompt_diffs"]:
        writer.writerow(row)
    return buf.getvalue()


def _render_trend_md(report):
    lines = [
        f"# Brand Audit Trend ({report['first_label']} -> {report['latest_label']}): {md(report['brand'])}",
        "",
        f"Snapshots: {report['snapshot_count']} | Cumulative Verdict: **{report['cumulative_verdict']}**",
        "",
        "## Period-Over-Period Steps",
        "",
        "| Period | Verdict | Lift | Regressed | Noisy | Unchanged |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for step in report["step_diffs"]:
        s = step["summary"]
        lines.append(
            f"| {md(step['from'])} -> {md(step['to'])} | {step['verdict']} | "
            f"{s['verified_lift']} | {s['regressed']} | {s['noisy']} | {s['unchanged']} |"
        )
    return "\n".join(lines) + "\n"


def configure(parser):
    sub = parser.add_subparsers(dest="brand_audit_cmd", required=True)

    gen = sub.add_parser("prompts", help="Generate the 5-part brand audit prompt suite")
    gen.add_argument("--brand", required=True, help="Canonical brand name")
    gen.add_argument("--competitor", action="append", default=[], help="Competitor name (repeatable)")
    gen.add_argument("--problem", help="Core buyer problem for the recommendation prompt")
    gen.add_argument("--runs", type=int, default=3, help="Stateless repeats per prompt (default: 3)")
    report_options(gen)

    sc = sub.add_parser("score", help="Score multi-run LLM answers for consensus and drift")
    sc.add_argument("answers_json", type=Path, help="JSON file with answers list or {brand, answers, ...}")
    sc.add_argument("--brand", help="Brand name (overrides JSON file)")
    sc.add_argument("--host", action="append", default=[], help="Brand hostname to count as direct link (repeatable)")
    sc.add_argument("--alias", action="append", default=[], help="Brand alias (repeatable)")
    sc.add_argument("--competitor", action="append", default=[], help="Competitor name (repeatable)")
    sc.add_argument("--boilerplate", help="Canonical one-sentence brand description")
    sc.add_argument("--expected-price", action="append", default=[], help="Valid published price (e.g. $499)")
    sc.add_argument("--forbidden-claim", action="append", default=[], help="Forbidden/false claim substring")
    sc.add_argument("--brand-facts", type=Path, help="Optional canonical brand_facts JSON file for fact-checking")
    sc.add_argument("--brand-key", help="Optional key inside a multi-brand brand_facts JSON file")
    report_options(sc, csv=True)

    df = sub.add_parser("diff", help="Compare baseline vs current scored brand-audit reports to verify lift vs noise")
    df.add_argument("baseline_json", type=Path, help="Baseline scored brand-audit JSON")
    df.add_argument("current_json", type=Path, help="Current scored brand-audit JSON")
    df.add_argument("--min-delta-pct", type=float, default=10.0, help="Minimum percentage-point shift (default: 10.0)")
    report_options(df, csv=True)

    tr = sub.add_parser("trend", help="Build a longitudinal trend across chronological scored brand-audit JSON files")
    tr.add_argument("snapshots", nargs="+", type=Path, help="Two or more scored JSON files (or a directory of *.json)")
    tr.add_argument("--min-delta-pct", type=float, default=10.0, help="Minimum percentage-point shift (default: 10.0)")
    report_options(tr)

    cs = sub.add_parser(
        "compare-surfaces",
        help="Compare API brand-audit snapshot against signed-in consumer-app or fanout snapshot",
    )
    cs.add_argument("api_json", type=Path, help="API snapshot JSON (scored report or answers list)")
    cs.add_argument("app_json", type=Path, help="Consumer-app / fanout snapshot JSON")
    cs.add_argument("--brand", help="Brand name (optional; inferred from snapshots when omitted)")
    cs.add_argument("--host", action="append", default=[], help="Brand hostname (repeatable)")
    cs.add_argument("--alias", action="append", default=[], help="Brand alias (repeatable)")
    cs.add_argument("--competitor", action="append", default=[], help="Tracked competitor name (repeatable)")
    report_options(cs)


def run(args):
    if args.brand_audit_cmd == "prompts":
        report = generate_prompts(
            args.brand,
            competitors=args.competitor,
            problem=args.problem,
            runs=args.runs,
        )
        md_lines = [
            f"# Brand Audit Prompts: {md(report['brand'])}",
            "",
            f"Runs per prompt: {report['runs_per_prompt']} (total calls/engine: {report['total_calls_per_engine']})",
            "",
            *[f"- [{md(p['category'])}] {md(p['prompt'])}" for p in report["prompts"]],
            "",
        ]
        emit(args, report, "\n".join(md_lines))
        return 0

    if args.brand_audit_cmd == "diff":
        report = diff_brand_audits(
            read_json(args.baseline_json),
            read_json(args.current_json),
            min_delta_pct=args.min_delta_pct,
        )
        emit(
            args,
            report,
            _render_diff_md(report),
            _render_diff_csv(report),
            inputs=(args.baseline_json, args.current_json),
        )
        return 0

    if args.brand_audit_cmd == "trend":
        files = []
        for path in args.snapshots:
            if path.is_dir():
                files.extend(
                    sorted(p for p in path.glob("*.json") if not p.name.endswith(".summary.json"))
                )
            else:
                files.append(path)
        snaps = [{"label": p.stem, "report": read_json(p)} for p in files]
        report = trend_brand_audits(snaps, min_delta_pct=args.min_delta_pct)
        emit(args, report, _render_trend_md(report), inputs=tuple(files))
        return 0

    if args.brand_audit_cmd == "compare-surfaces":
        report = compare_surfaces(
            read_json(args.api_json),
            read_json(args.app_json),
            brand=args.brand,
            brand_hosts=args.host,
            brand_aliases=args.alias,
            competitors=args.competitor,
        )
        emit(
            args,
            report,
            render_surface_comparison_markdown(report),
            inputs=(args.api_json, args.app_json),
        )
        return 0

    payload = read_json(args.answers_json)
    if isinstance(payload, list):
        answers = payload
        cfg = {}
    else:
        require(isinstance(payload, dict), "Expected JSON object or array of answers")
        answers = payload.get("answers")
        cfg = payload
    brand = args.brand or cfg.get("brand")
    hosts = args.host or cfg.get("brand_hosts", [])
    aliases = args.alias or cfg.get("brand_aliases", [])
    competitors = args.competitor or cfg.get("competitors", [])
    boilerplate = args.boilerplate if args.boilerplate is not None else cfg.get("canonical_boilerplate")
    expected_prices = args.expected_price or cfg.get("expected_prices", [])
    forbidden_claims = args.forbidden_claim or cfg.get("forbidden_claims", [])
    brand_facts = read_json(args.brand_facts) if args.brand_facts else cfg.get("brand_facts")
    if getattr(args, "brand_key", None):
        require(isinstance(brand_facts, dict), "--brand-key requires a JSON object brand_facts file")
        brands_map = brand_facts.get("brands", brand_facts)
        require(
            isinstance(brands_map, dict) and args.brand_key in brands_map,
            f"Brand key not found in brand_facts file: {args.brand_key}",
        )
        brand_facts = brands_map[args.brand_key]

    report = score_brand_audit(
        brand=brand,
        answers=answers,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=competitors,
        canonical_boilerplate=boilerplate,
        expected_prices=expected_prices,
        forbidden_claims=forbidden_claims,
        brand_facts=brand_facts,
    )
    inputs = (args.answers_json, args.brand_facts) if args.brand_facts else (args.answers_json,)
    emit(
        args,
        report,
        _render_score_md(report),
        _render_score_csv(report),
        inputs=inputs,
    )
    return 0
