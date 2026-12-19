"""Trace literal claim rules and cited evidence under tool input limits."""

from __future__ import annotations

import html
import re
from collections import defaultdict
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from parapro_aeo.bounded.entities import (
    _PRICE_RE,
    _normalize_apostrophes,
    _require_str,
)
from parapro_aeo.brand_audit import (
    _NEG_SENTIMENT_RE,
    _NEGATED_NEG_SENTIMENT_RE,
    _POS_SENTIMENT_RE,
    _norm_price,
    _whole_word_regex,
)
from parapro_aeo.claim_trace import (
    _BUILTIN_NO_LEGAL_ADVICE_PAT,
    _BUILTIN_NO_PRIVILEGE_PAT,
    _BUILTIN_NOT_A_LAW_FIRM_PAT,
    _BUILTIN_OK_ORA_PAT,
    _BUILTIN_PRE_LAUNCH_PAT,
    _BUILTIN_TREATMENT_PAT,
    _BUILTIN_UPLOADS_GATED_PAT,
    _extract_snippet,
    _host_matches,
    _normalize_cited_pages,
    _parse_price_spec,
    _recommend_outreach_action,
    _require_list,
    _slug,
    _url_host,
)
from parapro_aeo.common import require as _require

_CLAUSE_BOUNDARY_RE = re.compile(
    r"(?:\.(?:\s|$)|[;!?\n]|,\s*(?:and|while|though|yet)\b|\b(?:but|however|whereas)\b|(?<!\bnot\s)(?<!n't\s)\byet\b)",
    re.IGNORECASE,
)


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
_MCP_REGEX_DISALLOWED_MSG = "Regex patterns (is_regex=true) are disallowed in MCP tools; use literal substring matching."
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
