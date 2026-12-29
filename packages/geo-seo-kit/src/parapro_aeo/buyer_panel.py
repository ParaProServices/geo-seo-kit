"""Offline dual-cohort buyer-panel validation, scoring, competitor reverse-engineering, and recursive diffing.

Methodology acknowledges MIT-licensed openaeo (dual category vs. job-word cohorts,
mention/recommendation/citation separation, 5-label loss taxonomy, evidence-gated
action cards, and noise-floor/exact rerun significance).
"""

from __future__ import annotations

import argparse
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from . import brand_audit, panel_sampling
from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    decode_json,
    distinct,
    emit,
    md,
    pretty,
    publish,
    read_json,
    read_text,
    report_options,
    require,
    validate_deadline_seconds,
    validate_no_linked_ancestors,
)
from .cro_audit import validate_json_schema

BUYER_PANEL_SCHEMA = "geo-seo-kit.buyer-panel.v1"
MCP_BUYER_PANEL_TOOL_NAME = "aeo_audit_buyer_panel"

VALID_COHORTS = ("category", "job", "branded")
VALID_PROMPT_TYPES = ("best", "persona", "alternatives", "vs", "price", "howto", "branded")
COMMERCIAL_TYPES = frozenset({"best", "alternatives", "vs", "price"})
HEAD_TO_HEAD_TYPES = frozenset({"vs", "alternatives"})
LOSS_LABELS = (
    "wrong_facts",
    "open_ground",
    "cited_not_picked",
    "named_not_picked",
    "not_in_running",
)
TYPE_WEIGHTS = {
    "alternatives": 2.0,
    "vs": 2.0,
    "price": 2.0,
    "best": 1.5,
    "persona": 1.5,
    "howto": 1.0,
    "branded": 0.0,
}

MAX_PROMPTS = 500
MAX_ANSWERS = 5_000
MAX_ANSWER_CHARS = 100_000
MAX_COMPETITORS = 100
MAX_ALIASES = 32
MAX_CITED_URLS = 200
MAX_WRONG_CLAIMS = 50
MAX_BANNED_WORDS = 200
MAX_CAPABILITIES = 200
MAX_ERROR_REPLY_CHARS = 400

_MD_LINK_RE = re.compile(r"\[([^\[\]\n]{1,300})\]\((https?://[^\s)\]>\"'<]+)\)", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s)\]>\"'<]+", re.IGNORECASE)
_INLINE_LABEL_RE = re.compile(
    r"[(\[]\s*((?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})(?:/[^\s)\]]*)?\s*[)\]]",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_MODEL_SLUG_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_COLLECTION_ERROR_RE = re.compile(
    r"(?i)(?:^\s*error\s*:|sorry,\s+something\s+went\s+wrong|something\s+went\s+wrong\b|"
    r"i(?:'ll|\s+will)\s+need\s+your\s+permission|please\s+sign\s+in\s+to\s+continue|"
    r"\bhttp\s+429\b|\b429\s+too\s+many\s+requests\b|"
    r"\b(?:rate|usage|quota)\s+limit(?:ed|\s+reached|\s+exceeded|\s+hit)?\b|"
    r"too\s+many\s+requests|temporarily\s+unavailable|"
    r"an\s+error\s+occurred\s+while\s+generating|"
    r"hit\s+your\s+(?:weekly|daily|usage|message)\s+limit|"
    r"reached\s+your\s+(?:weekly|daily|usage|message)\s+limit|"
    r"quota\s+(?:has\s+been\s+)?exceeded)"
)
_COMMUNITY_HOSTS = frozenset(
    {
        "reddit.com",
        "youtube.com",
        "youtu.be",
        "news.ycombinator.com",
        "stackoverflow.com",
        "quora.com",
        "dev.to",
        "medium.com",
    }
)
_CANDIDATE_NAME_RE = re.compile(r"\b([A-Z][a-zA-Z0-9]+(?:\.[a-z]{2,6}|(?:\s+[A-Z][a-zA-Z0-9]+){0,2}))\b")
_STOP_CAP_WORDS = frozenset(
    {
        "The", "This", "That", "These", "Those", "Here", "There", "When", "Where",
        "What", "Which", "Why", "How", "Yes", "No", "Best", "Top", "For", "With",
        "From", "Into", "Summary", "Overview", "Conclusion", "Note", "Important",
        "Pricing", "Features", "Pros", "Cons", "Options", "Alternatives", "Step",
        "First", "Second", "Third", "However", "Additionally", "Finally", "Overall",
        "Key", "Main", "Other", "More", "Most", "Some", "Many", "Both", "Each",
        "United States", "Google", "ChatGPT", "Claude", "Gemini",
        "Perplexity", "Copilot", "Reddit", "YouTube", "GitHub", "LinkedIn",
    }
)
_TRACKING_QUERY_KEYS = frozenset({"gclid", "fbclid", "mc_cid", "mc_eid", "ref_src"})


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _reject_nonfinite(value: Any, path: str = "payload") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Non-finite number at {path}")
    if isinstance(value, dict):
        for k, v in value.items():
            _reject_nonfinite(v, f"{path}.{k}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _reject_nonfinite(item, f"{path}[{idx}]")


def _panel_str(value: Any, label: str, *, allow_empty: bool = False, max_len: int = 1000) -> str:
    require(isinstance(value, str), f"{label} must be a string")
    cleaned = value.strip()
    if not allow_empty:
        require(bool(cleaned), f"{label} must be a non-empty string")
    require(len(cleaned) <= max_len, f"{label} exceeds {max_len} chars")
    return cleaned


def _panel_str_list(value: Any, label: str, *, max_items: int, max_len: int = 200) -> list[str]:
    if value is None:
        return []
    require(isinstance(value, list), f"{label} must be an array of strings")
    require(len(value) <= max_items, f"{label} exceeds limit of {max_items}")
    out: list[str] = []
    for idx, item in enumerate(value):
        out.append(_panel_str(item, f"{label}[{idx}]", max_len=max_len))
    return out


def _norm_host(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    scheme_match = re.match(r"^([a-z][a-z0-9+.-]*):", raw, re.IGNORECASE)
    if scheme_match:
        if raw[scheme_match.end() : scheme_match.end() + 2] == "//":
            if scheme_match.group(1).lower() not in ("http", "https"):
                return ""
        else:
            # Allow bare host:port (e.g. "example.com:8080/path") while rejecting
            # non-HTTP schemes like "javascript:alert(1)" or "mailto:user@example.com".
            rest = raw[scheme_match.end() :]
            if not re.match(r"^\d+(?:[/?#]|$)", rest):
                return ""
            raw = "https://" + raw
    else:
        raw = "https://" + raw.lstrip("/")
    try:
        host = (urlparse(raw).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _canon_url(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return ""
    try:
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return ""
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port}"
    path = parts.path.rstrip("/") or "/"
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_KEYS
    ]
    kept_query.sort()
    query = urlencode(kept_query, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def _owned_by(domain: str, root: str) -> bool:
    return bool(domain and root) and (domain == root or domain.endswith("." + root))


def _is_community_host(domain: str) -> bool:
    return any(_owned_by(domain, host) for host in _COMMUNITY_HOSTS)


def _word_pattern(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w.])" + re.escape(term) + r"(?![\w])", re.IGNORECASE)


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_SPLIT_RE.finditer(text):
        spans.append((start, match.start()))
        start = match.end()
    spans.append((start, len(text)))
    return spans


def _parse_competitors(raw_comps: Any) -> dict[str, dict[str, Any]]:
    if raw_comps is None:
        return {}
    competitors: dict[str, dict[str, Any]] = {}
    seen_lower: set[str] = set()
    if isinstance(raw_comps, list):
        require(len(raw_comps) <= MAX_COMPETITORS, f"panel.competitors exceeds limit of {MAX_COMPETITORS}")
        for idx, item in enumerate(raw_comps):
            if isinstance(item, str):
                name = _panel_str(item, f"panel.competitors[{idx}]", max_len=200)
                key = name.casefold()
                require(key not in seen_lower, f"panel.competitors contains duplicate competitor {name!r}")
                seen_lower.add(key)
                competitors[name] = {"domain": "", "aliases": []}
            elif isinstance(item, dict):
                name = _panel_str(item.get("name"), f"panel.competitors[{idx}].name", max_len=200)
                key = name.casefold()
                require(key not in seen_lower, f"panel.competitors contains duplicate competitor {name!r}")
                seen_lower.add(key)
                dom = _norm_host(item.get("domain", "")) if item.get("domain") is not None else ""
                aliases = _panel_str_list(item.get("aliases"), f"panel.competitors[{idx}].aliases", max_items=MAX_ALIASES)
                competitors[name] = {"domain": dom, "aliases": aliases}
            else:
                raise ValueError(f"panel.competitors[{idx}] must be a string or object")
        return competitors
    require(isinstance(raw_comps, dict), "panel.competitors must be an object or array")
    require(len(raw_comps) <= MAX_COMPETITORS, f"panel.competitors exceeds limit of {MAX_COMPETITORS}")
    for name, val in raw_comps.items():
        clean = _panel_str(name, "panel.competitors key", max_len=200)
        key = clean.casefold()
        require(key not in seen_lower, f"panel.competitors contains duplicate competitor {clean!r}")
        seen_lower.add(key)
        if isinstance(val, dict):
            dom_raw = val.get("domain", "")
            require(dom_raw is None or isinstance(dom_raw, str), f"competitors[{clean}].domain must be a string")
            aliases = _panel_str_list(val.get("aliases"), f"competitors[{clean}].aliases", max_items=MAX_ALIASES)
            competitors[clean] = {"domain": _norm_host(dom_raw or ""), "aliases": aliases}
        elif isinstance(val, str):
            competitors[clean] = {"domain": _norm_host(val), "aliases": []}
        else:
            raise ValueError(f"panel.competitors[{clean!r}] must be a domain string or object")
    return competitors


def _parse_not_confused(raw_entries: Any) -> list[str]:
    if raw_entries is None:
        return []
    require(isinstance(raw_entries, list), "panel.not_confused_with must be an array")
    require(len(raw_entries) <= 100, "panel.not_confused_with exceeds limit of 100")
    terms: list[str] = []
    for idx, entry in enumerate(raw_entries):
        if isinstance(entry, str):
            terms.append(_panel_str(entry, f"not_confused_with[{idx}]", max_len=200).lower())
        elif isinstance(entry, dict):
            for key in ("name", "domain"):
                val = entry.get(key)
                if val is not None:
                    terms.append(_panel_str(val, f"not_confused_with[{idx}].{key}", max_len=200).lower())
            for term in _panel_str_list(entry.get("terms"), f"not_confused_with[{idx}].terms", max_items=MAX_ALIASES):
                terms.append(term.lower())
        else:
            raise ValueError(f"not_confused_with[{idx}] must be a string or object")
    return sorted(set(terms))


def _parse_capabilities(raw_caps: Any) -> list[str]:
    if raw_caps is None:
        return []
    require(isinstance(raw_caps, list), "panel.capabilities must be an array")
    require(len(raw_caps) <= MAX_CAPABILITIES, f"panel.capabilities exceeds limit of {MAX_CAPABILITIES}")
    out: list[str] = []
    for idx, cap in enumerate(raw_caps):
        if isinstance(cap, str):
            out.append(_panel_str(cap, f"capabilities[{idx}]", max_len=120))
        elif isinstance(cap, dict):
            out.append(_panel_str(cap.get("id"), f"capabilities[{idx}].id", max_len=120))
        else:
            raise ValueError(f"capabilities[{idx}] must be a string or object with 'id'")
    return list(dict.fromkeys(out))


def _parse_brand_config(panel: dict[str, Any]) -> dict[str, Any]:
    require(isinstance(panel, dict), "panel must be a JSON object")
    brand = _panel_str(panel.get("brand"), "panel.brand", max_len=200)
    dom_raw = panel.get("domain", "")
    require(dom_raw is None or isinstance(dom_raw, str), "panel.domain must be a string")
    domain = _norm_host(dom_raw or "")
    aliases = _panel_str_list(panel.get("aliases"), "panel.aliases", max_items=MAX_ALIASES)
    competitors = _parse_competitors(panel.get("competitors"))
    not_confused = _parse_not_confused(panel.get("not_confused_with"))
    capabilities = _parse_capabilities(panel.get("capabilities"))
    banned = _panel_str_list(panel.get("banned_job_words"), "panel.banned_job_words", max_items=MAX_BANNED_WORDS)
    locale_raw = panel.get("locale", "us-en")
    locale = _panel_str(locale_raw if locale_raw is not None else "us-en", "panel.locale", max_len=32)
    return {
        "brand": brand,
        "domain": domain,
        "aliases": aliases,
        "competitors": competitors,
        "not_confused_terms": not_confused,
        "capabilities": capabilities,
        "banned_job_words": banned,
        "locale": locale,
    }


def _parse_cluster(item: dict[str, Any], idx: int, cohort: str) -> tuple[str, str]:
    """Return the query cluster label and whether it was declared or taken from the cohort."""
    raw = item.get("cluster")
    if raw is None:
        return cohort, "cohort"
    return _panel_str(raw, f"prompts[{idx}].cluster", max_len=120), "declared"


def _parse_prompts(panel: dict[str, Any]) -> list[dict[str, Any]]:
    raw = panel.get("prompts")
    require(isinstance(raw, list) and len(raw) > 0, "panel.prompts must be a non-empty array")
    require(len(raw) <= MAX_PROMPTS, f"panel.prompts exceeds limit of {MAX_PROMPTS}")
    parsed: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        require(isinstance(item, dict), f"prompts[{idx}] must be an object")
        pid = _panel_str(item.get("id"), f"prompts[{idx}].id", max_len=120)
        text = _panel_str(item.get("prompt"), f"prompts[{idx}].prompt", max_len=2000)
        cohort = _panel_str(item.get("cohort"), f"prompts[{idx}].cohort", max_len=32).lower()
        type_raw = item.get("type")
        ptype = (
            ("branded" if cohort == "branded" else "best")
            if type_raw is None
            else _panel_str(type_raw, f"prompts[{idx}].type", max_len=32).lower()
        )
        require(cohort in VALID_COHORTS, f"prompts[{idx}].cohort must be one of {VALID_COHORTS}")
        require(ptype in VALID_PROMPT_TYPES, f"prompts[{idx}].type must be one of {VALID_PROMPT_TYPES}")
        require(
            (cohort == "branded") == (ptype == "branded"),
            f"prompts[{idx}]: cohort='branded' must pair with type='branded'",
        )
        caps = list(dict.fromkeys(_panel_str_list(item.get("cap_ids"), f"prompts[{idx}].cap_ids", max_items=50, max_len=120)))
        persona_raw = item.get("persona")
        persona = "" if persona_raw is None else _panel_str(persona_raw, f"prompts[{idx}].persona", allow_empty=True, max_len=120)
        samples_raw = item.get("samples", 1)
        require(
            _is_strict_int(samples_raw) and 1 <= samples_raw <= 20,
            f"prompts[{idx}].samples must be an integer between 1 and 20",
        )
        parsed.append(
            {
                "id": pid,
                "prompt": text,
                "cohort": cohort,
                "type": ptype,
                "cap_ids": caps,
                "persona": persona,
                "samples": samples_raw,
                "cluster": _parse_cluster(item, idx, cohort),
            }
        )
    return parsed


def _check_prior_freeze(
    prompts: list[dict[str, Any]],
    prior_panel: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    prior_prompts = _parse_prompts(prior_panel)
    prior_by_id = {p["id"]: p for p in prior_prompts}
    curr_ids = {p["id"] for p in prompts}
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for p in prompts:
        old = prior_by_id.get(p["id"])
        if old is None:
            continue
        if old["prompt"] != p["prompt"] or old["cohort"] != p["cohort"] or old["type"] != p["type"]:
            errors.append(
                {
                    "code": "frozen_prompt_mutated",
                    "prompt_id": p["id"],
                    "message": (
                        f"Prompt '{p['id']}' changed text, cohort, or type vs prior frozen panel; "
                        "assign a new prompt id instead of mutating existing ids."
                    ),
                }
            )
    removed = sorted(set(prior_by_id) - curr_ids)
    if removed:
        warnings.append(
            {
                "code": "frozen_prompts_removed",
                "prompt_ids": removed,
                "message": f"{len(removed)} prompt id(s) from prior panel were removed: {', '.join(removed[:10])}.",
            }
        )
    return errors, warnings


def _build_entity_matchers(
    cfg: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[re.Pattern[str]]], dict[str, str]]:
    tracked: dict[str, dict[str, Any]] = {
        cfg["brand"]: {"domain": cfg["domain"], "aliases": cfg["aliases"]}
    }
    canonical: dict[str, str] = {}

    def _register(entity_name: str, info: dict[str, Any]) -> None:
        keys = [entity_name, *info["aliases"], *([info["domain"]] if info["domain"] else [])]
        for raw_key in keys:
            norm_k = raw_key.strip().lower()
            if not norm_k:
                continue
            existing = canonical.get(norm_k)
            require(
                existing is None or existing == entity_name,
                f"Entity key collision on {raw_key!r} between {existing!r} and {entity_name!r}",
            )
            canonical[norm_k] = entity_name

    _register(cfg["brand"], tracked[cfg["brand"]])
    for name, info in cfg["competitors"].items():
        require(name.lower() != cfg["brand"].lower(), f"Competitor {name!r} collides with target brand")
        tracked[name] = {"domain": info["domain"], "aliases": info["aliases"]}
        _register(name, tracked[name])

    patterns: dict[str, list[re.Pattern[str]]] = {}
    for name, info in tracked.items():
        terms = list(dict.fromkeys([name, *info["aliases"], *([info["domain"]] if info["domain"] else [])]))
        patterns[name] = [_word_pattern(t) for t in terms if t]
    return tracked, patterns, canonical


def validate_buyer_panel(
    panel: dict[str, Any],
    *,
    prior_panel: dict[str, Any] | None = None,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Validate dual-cohort buyer panel gates (banned job words, capability pinning, frozen IDs)."""
    cfg = _parse_brand_config(panel)
    prompts = _parse_prompts(panel)
    _build_entity_matchers(cfg)
    if budget:
        budget.check("buyer_panel.validate.parse")

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    seen_ids: set[str] = set()
    brand_terms = [cfg["brand"], *cfg["aliases"], *([cfg["domain"]] if cfg["domain"] else [])]
    brand_res = [(t, _word_pattern(t)) for t in brand_terms if t]

    vendor_terms = list(brand_terms)
    for cname, cinfo in cfg["competitors"].items():
        vendor_terms.extend([cname, *cinfo["aliases"], *([cinfo["domain"]] if cinfo["domain"] else [])])
    banned_terms = list(dict.fromkeys([*cfg["banned_job_words"], *vendor_terms]))
    banned_res = [(t, _word_pattern(t)) for t in banned_terms if t]

    cohort_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    covered_caps: set[str] = set()
    discovery_count = 0
    h2h_count = 0

    for idx, p in enumerate(prompts):
        if budget and idx % 25 == 0:
            budget.check("buyer_panel.validate.loop")
        pid = p["id"]
        if pid in seen_ids:
            errors.append({"code": "duplicate_prompt_id", "prompt_id": pid, "message": f"Duplicate prompt id '{pid}'."})
        seen_ids.add(pid)
        cohort_counts[p["cohort"]] += 1
        type_counts[p["type"]] += 1

        if p["cohort"] == "branded":
            continue
        discovery_count += 1
        covered_caps.update(p["cap_ids"])
        if p["type"] in HEAD_TO_HEAD_TYPES:
            h2h_count += 1
        for term, pat in brand_res:
            if pat.search(p["prompt"]):
                errors.append(
                    {
                        "code": "brand_in_discovery_prompt",
                        "prompt_id": pid,
                        "term": term,
                        "message": f"Discovery prompt '{pid}' names target brand term '{term}'. Move to branded cohort.",
                    }
                )
                break
        if p["cohort"] == "job":
            leaked = [term for term, pat in banned_res if pat.search(p["prompt"])]
            if leaked:
                errors.append(
                    {
                        "code": "banned_word_in_job_prompt",
                        "prompt_id": pid,
                        "leaked_terms": leaked,
                        "message": f"Job-cohort prompt '{pid}' leaked banned category/vendor terms: {', '.join(leaked)}.",
                    }
                )
        if p["type"] in COMMERCIAL_TYPES and p["samples"] < 3:
            warnings.append(
                {
                    "code": "single_sample_noise_risk",
                    "prompt_id": pid,
                    "samples": p["samples"],
                    "message": (
                        f"Commercial prompt '{pid}' ({p['type']}) has samples={p['samples']}; "
                        "collect >=3 samples to separate real movement from search-grounding variance."
                    ),
                }
            )
        if cfg["capabilities"] and not p["cap_ids"]:
            warnings.append(
                {
                    "code": "unpinned_discovery_prompt",
                    "prompt_id": pid,
                    "message": f"Discovery prompt '{pid}' is not pinned to any capability id.",
                }
            )

    if prior_panel is not None:
        freeze_errs, freeze_warns = _check_prior_freeze(prompts, prior_panel)
        errors.extend(freeze_errs)
        warnings.extend(freeze_warns)

    unpinned_caps = [c for c in cfg["capabilities"] if c not in covered_caps]
    if unpinned_caps:
        warnings.append(
            {
                "code": "uncovered_capabilities",
                "capabilities": unpinned_caps,
                "message": f"{len(unpinned_caps)} declared capability(ies) have zero discovery prompts: {', '.join(unpinned_caps)}.",
            }
        )
    if cohort_counts["category"] == 0 or cohort_counts["job"] == 0:
        warnings.append(
            {
                "code": "missing_dual_cohort",
                "message": "Panel should include both 'category' and 'job' cohorts to measure the category-vs-buyer words gap.",
            }
        )
    if discovery_count > 0 and (h2h_count / discovery_count) > 0.25:
        warnings.append(
            {
                "code": "heavy_head_to_head_share",
                "ratio_pct": round(100.0 * h2h_count / discovery_count, 1),
                "message": "Head-to-head (vs/alternatives) prompts exceed 25% of discovery; report them separately from unbranded headline visibility.",
            }
        )

    if budget:
        budget.check("buyer_panel.validate.done")
    return {
        "schema": BUYER_PANEL_SCHEMA,
        "mode": "validate",
        "ok": len(errors) == 0,
        "brand": cfg["brand"],
        "locale": cfg["locale"],
        "summary": {
            "total_prompts": len(prompts),
            "discovery_prompts": discovery_count,
            "cohort_counts": {k: cohort_counts[k] for k in VALID_COHORTS},
            "type_counts": dict(sorted(type_counts.items())),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "uncovered_capabilities": unpinned_caps,
        },
        "errors": errors,
        "warnings": warnings,
    }


def _safe_fence(text: str) -> str:
    runs = [len(m.group(0)) for m in re.finditer(r"`+", text)]
    return "`" * max(3, (max(runs) + 1) if runs else 3)


def render_paste_pack(
    panel: dict[str, Any],
    *,
    engines: tuple[str, ...] = ("chatgpt", "gemini", "perplexity", "google_ai_mode", "copilot"),
    claude_model: str = "claude-opus-5-6",
) -> str:
    """Render consumer-app paste pack and isolated clean-folder Claude probe commands."""
    cfg = _parse_brand_config(panel)
    prompts = _parse_prompts(panel)
    model_clean = _panel_str(claude_model, "claude_model", max_len=128)
    require(bool(_MODEL_SLUG_RE.fullmatch(model_clean)), f"Invalid claude_model slug: {claude_model!r}")
    lines = [
        f"# Consumer-App Paste Pack — {cfg['brand']} ({cfg['locale']})",
        "",
        "## Collection Protocol",
        "",
        "1. Use the consumer app (not API) in a **Temporary Chat / incognito no-history session** so personal history does not steer answers.",
        f"2. Set location/VPN to `{cfg['locale']}` where supported.",
        "3. Copy each reply with the app's copy button (preserves citation URLs) and save raw text into `answers/<engine>/<id>.md` (or `-s2`, `-s3` for multi-sample commercial prompts).",
        "4. Target engines: " + ", ".join(engines) + ".",
        "",
        "## Clean-Folder Automated Claude Probe (Zero Local Repo Contamination)",
        "",
        "Run from an **empty temporary directory** with `--setting-sources \"\"` and `--strict-mcp-config` so local `CLAUDE.md` and workspace memory cannot leak your brand (note: for 100% blind brand-unaware probes, use an account whose email domain differs from the target brand):",
        "",
        "```bash",
        'CLEAN_DIR="$(mktemp -d)"',
        f"# Example for one prompt using {model_clean}:",
        f'(cd "$CLEAN_DIR" && claude -p --model {model_clean} --setting-sources "" --strict-mcp-config --allowedTools "WebSearch,WebFetch" "<PROMPT> Answer as you would for a user asking this. Search the web to give accurate, up-to-date answers. End with the exact URLs you used.")',
        "```",
        "",
        "## Frozen Prompt Panel",
        "",
    ]
    for p in prompts:
        sample_note = f" *(collect {p['samples']} samples)*" if p["samples"] > 1 else ""
        fence = _safe_fence(p["prompt"])
        lines.extend(
            [
                f"### `{p['id']}` — [{p['cohort']} / {p['type']}]{sample_note}",
                "",
                f"{fence}text",
                p["prompt"],
                fence,
                "",
            ]
        )
    return "\n".join(lines)


def _rank_quality(position_1_based: int) -> float:
    if position_1_based <= 0:
        return 0.0
    if position_1_based <= 10:
        return round(1.1 - 0.1 * position_1_based, 2)
    return 0.05


def _is_collection_error(text: str, explicit_flag: Any = None) -> bool:
    if explicit_flag is not None:
        require(isinstance(explicit_flag, bool), "collection_error must be a boolean")
        if explicit_flag:
            return True
    stripped = text.strip()
    if not stripped:
        return True
    if len(stripped) <= MAX_ERROR_REPLY_CHARS and _COLLECTION_ERROR_RE.search(stripped):
        return True
    return False


def _extract_urls_and_prose(
    text: str,
    explicit_urls: list[str],
    canonical_entities: dict[str, str],
) -> tuple[str, list[str], list[str], list[str], str, list[tuple[int, str, str]]]:
    """Extract ordered URLs/domains and clean prose while preserving Markdown link anchors for domain-named brands."""
    # Step 1: Parse Markdown [anchor](https://...) first so domain-named brand anchors like
    # [Example.app](https://example.app/) stay visible in prose while recording events
    # in the exact same `unlinked` offset coordinate space used by Step 2.
    inline_events: list[tuple[int, str, str]] = []
    out_parts: list[str] = []
    last = 0
    unlinked_len = 0
    for m in _MD_LINK_RE.finditer(text):
        prefix = text[last : m.start()]
        out_parts.append(prefix)
        unlinked_len += len(prefix)
        anchor, url = m.group(1), m.group(2).rstrip(".,;:!?)")
        host = _norm_host(url)
        if host:
            inline_events.append((unlinked_len, url, host))
        out_parts.append(anchor)
        unlinked_len += len(anchor)
        last = m.end()
    out_parts.append(text[last:])
    unlinked = "".join(out_parts)

    # Step 2: Scan bare URLs and inline citation labels "(domain.tld)" / "[domain.tld]" by `unlinked` offset.
    prose_chars = list(unlinked)
    for m in _URL_RE.finditer(unlinked):
        url = m.group(0).rstrip(".,;:!?)")
        host = _norm_host(url)
        if host:
            inline_events.append((m.start(), url, host))
        for i in range(m.start(), m.end()):
            prose_chars[i] = " "

    prose_after_urls = "".join(prose_chars)
    prose_chars = list(prose_after_urls)
    for m in _INLINE_LABEL_RE.finditer(prose_after_urls):
        label_raw = m.group(1).strip()
        host = _norm_host(label_raw)
        if host:
            inline_events.append((m.start(), "", host))
        # Preserve inline parentheticals/brackets that match a tracked brand/competitor name.
        if label_raw.lower() not in canonical_entities and host not in canonical_entities:
            for i in range(m.start(), m.end()):
                prose_chars[i] = " "

    prose = "".join(prose_chars)
    inline_events.sort(key=lambda e: e[0])

    # Build ordered citation domains (preserving explicit_urls order first if provided, else source offset order).
    ordered_domains: list[str] = []
    all_urls: list[str] = []
    seen_urls: set[str] = set()
    for raw_u in explicit_urls:
        clean = raw_u.strip()
        canon = _canon_url(clean)
        if not canon:
            continue
        if clean not in seen_urls:
            seen_urls.add(clean)
            all_urls.append(clean)
        h = _norm_host(canon)
        if h:
            ordered_domains.append(h)

    for _, url, host in inline_events:
        if url and url not in seen_urls:
            seen_urls.add(url)
            all_urls.append(url)
        if not explicit_urls and host:
            ordered_domains.append(host)
        elif host and host not in ordered_domains:
            ordered_domains.append(host)

    unique_domains = list(dict.fromkeys(ordered_domains))
    return prose, all_urls, unique_domains, ordered_domains, unlinked, inline_events


def _blank_confused_sentences(
    prose: str,
    target_patterns: list[re.Pattern[str]],
    not_me_patterns: list[re.Pattern[str]],
    *,
    raw_prose: str | None = None,
    inline_events: list[tuple[int, str, str]] | None = None,
) -> tuple[str, list[str]]:
    if not not_me_patterns:
        return prose, []
    spans = _sentence_spans(prose)
    chars = list(prose)
    skipped: list[str] = []
    events = inline_events or []
    for start, end in spans:
        sent = prose[start:end]
        if not sent.strip():
            continue
        if not any(p.search(sent) for p in target_patterns):
            continue
        raw_sent = raw_prose[start:end] if raw_prose is not None else sent
        sent_links = " ".join(f"{u} {h}" for pos, u, h in events if start <= pos < end)
        check_text = f"{sent} {raw_sent} {sent_links}"
        if any(np.search(check_text) for np in not_me_patterns):
            skipped.append(sent.strip()[:120])
            for i in range(start, end):
                chars[i] = " "
    return "".join(chars), skipped


def _resolve_recommendations(
    item: dict[str, Any],
    filtered_prose: str,
    cfg: dict[str, Any],
    canonical: dict[str, str],
) -> tuple[list[str], str, list[str]]:
    if "recommended" in item and item["recommended"] is not None:
        raw_rec = item["recommended"]
        require(isinstance(raw_rec, list), "answer.recommended must be an array of strings")
        require(len(raw_rec) <= 100, "answer.recommended exceeds limit of 100")
        matched: list[str] = []
        matched_keys: set[str] = set()
        unmatched: list[str] = []
        unmatched_keys: set[str] = set()
        for idx, entry in enumerate(raw_rec):
            val = _panel_str(entry, f"answer.recommended[{idx}]", max_len=200)
            canon = canonical.get(val.lower()) or canonical.get(_norm_host(val))
            if canon is None:
                uk = val.casefold()
                if uk not in unmatched_keys:
                    unmatched_keys.add(uk)
                    unmatched.append(val)
                canon_key = uk
                display = val
            else:
                canon_key = canon.casefold()
                display = canon
            if canon_key not in matched_keys:
                matched_keys.add(canon_key)
                matched.append(display)
        return matched, "labeled", unmatched

    comp_list = [
        {"name": cname, "domains": [cinfo["domain"]] if cinfo["domain"] else [], "aliases": cinfo["aliases"]}
        for cname, cinfo in cfg["competitors"].items()
    ]
    signals = brand_audit.extract_entity_signals(
        filtered_prose,
        brand=cfg["brand"],
        brand_hosts=[cfg["domain"]] if cfg["domain"] else (),
        brand_aliases=cfg["aliases"],
        competitors=comp_list,
    )
    recs = [
        sig["name"]
        for sig in sorted(
            (s for s in signals if s.get("recommended")),
            key=lambda s: (s.get("position") or 999, s["name"].lower()),
        )
    ]
    return recs, "inferred", []


def _classify_loss_label(
    *,
    brand_recommended: bool,
    brand_named: bool,
    own_site_cited: bool,
    recommended_list: list[str],
    wrong_claims: list[Any],
) -> str | None:
    if brand_recommended:
        return None
    if wrong_claims:
        return "wrong_facts"
    if not recommended_list:
        return "open_ground"
    if own_site_cited:
        return "cited_not_picked"
    if brand_named:
        return "named_not_picked"
    return "not_in_running"


def _aggregate_bucket(rows: list[dict[str, Any]], brand: str) -> dict[str, Any]:
    total = len(rows)
    if total == 0:
        return {
            "answers": 0,
            "mentioned": 0,
            "mention_rate_pct": None,
            "recommended": 0,
            "recommended_rate_pct": None,
            "first_place": 0,
            "first_place_rate_pct": None,
            "own_site_cited": 0,
            "citation_rate_pct": None,
            "vendorless": 0,
            "vendorless_rate_pct": None,
            "position_weighted_visibility": None,
        }
    mentioned = sum(1 for r in rows if r["brand_named"])
    recommended = sum(1 for r in rows if r["brand_recommended"])
    first_place = sum(1 for r in rows if r["recommended"][:1] == [brand])
    cited = sum(1 for r in rows if r["own_site_cited"])
    vendorless = sum(1 for r in rows if not r["recommended"])
    vis = round(100.0 * sum(r["citation_position_weight"] for r in rows) / total, 2)
    return {
        "answers": total,
        "mentioned": mentioned,
        "mention_rate_pct": round(100.0 * mentioned / total, 1),
        "recommended": recommended,
        "recommended_rate_pct": round(100.0 * recommended / total, 1),
        "first_place": first_place,
        "first_place_rate_pct": round(100.0 * first_place / total, 1),
        "own_site_cited": cited,
        "citation_rate_pct": round(100.0 * cited / total, 1),
        "vendorless": vendorless,
        "vendorless_rate_pct": round(100.0 * vendorless / total, 1),
        "position_weighted_visibility": vis,
    }


def _discover_untracked(
    discovery_rows: list[dict[str, Any]],
    tracked: dict[str, dict[str, Any]],
    min_answers: int,
) -> dict[str, Any]:
    tracked_lower = {k.lower() for k in tracked}
    for info in tracked.values():
        tracked_lower.update(a.lower() for a in info["aliases"])
        if info["domain"]:
            tracked_lower.add(info["domain"].lower())
    tracked_domains = [info["domain"] for info in tracked.values() if info["domain"]]

    unmatched_counts: Counter[str] = Counter()
    unmatched_display: dict[str, str] = {}
    prose_candidates: Counter[str] = Counter()
    third_party_domains: Counter[str] = Counter()

    for r in discovery_rows:
        for name in r["unmatched_recommended"]:
            key = name.casefold()
            unmatched_display.setdefault(key, name)
            unmatched_counts[key] += 1
        seen_names: set[str] = set()
        for match in _CANDIDATE_NAME_RE.finditer(r["_prose"]):
            cand = match.group(1).strip()
            if len(cand) < 3 or cand in _STOP_CAP_WORDS or cand.lower() in tracked_lower:
                continue
            seen_names.add(cand)
        for cand in seen_names:
            prose_candidates[cand] += 1
        for dom in r["cited_domains"]:
            if not any(_owned_by(dom, td) for td in tracked_domains):
                third_party_domains[dom] += 1

    return {
        "untracked_recommended_brands": [
            {"name": unmatched_display[k], "answers": cnt}
            for k, cnt in unmatched_counts.most_common(20)
            if cnt >= min_answers
        ],
        "recurring_prose_entities": [
            {"name": name, "answers": cnt}
            for name, cnt in prose_candidates.most_common(20)
            if cnt >= max(min_answers, 3)
        ],
        "top_third_party_domains": [
            {"domain": dom, "answers": cnt, "is_community": _is_community_host(dom)}
            for dom, cnt in third_party_domains.most_common(20)
        ],
    }


def _build_competitor_wins(
    discovery_rows: list[dict[str, Any]],
    brand: str,
    tracked: dict[str, dict[str, Any]],
    min_competitor_answers: int,
) -> list[dict[str, Any]]:
    tracked_domains = [info["domain"] for info in tracked.values() if info["domain"]]
    wins: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"display": "", "answers_ahead": 0, "prompt_ids": set(), "cited_urls": Counter(), "independent_domains": Counter()}
    )
    for r in discovery_rows:
        recs = r["recommended"]
        brand_pos = recs.index(brand) if brand in recs else len(recs)
        for rival in recs[:brand_pos]:
            key = rival.casefold()
            entry = wins[key]
            if not entry["display"]:
                entry["display"] = rival
            entry["answers_ahead"] += 1
            entry["prompt_ids"].add(r["prompt_id"])
            for u in r["cited_urls"]:
                entry["cited_urls"][u] += 1
            for dom in r["cited_domains"]:
                if not any(_owned_by(dom, td) for td in tracked_domains):
                    entry["independent_domains"][dom] += 1

    rows = []
    for data in sorted(wins.values(), key=lambda d: (-d["answers_ahead"], d["display"].lower())):
        if data["answers_ahead"] < min_competitor_answers:
            continue
        rows.append(
            {
                "competitor": data["display"],
                "answers_ahead_of_brand": data["answers_ahead"],
                "prompt_ids": sorted(data["prompt_ids"]),
                "top_cited_urls": [{"url": u, "count": c} for u, c in data["cited_urls"].most_common(8)],
                "top_independent_domains": [
                    {"domain": d, "count": c} for d, c in data["independent_domains"].most_common(8)
                ],
            }
        )
    return rows


def _build_rec_display_map(discovery_rows: list[dict[str, Any]]) -> dict[str, str]:
    display: dict[str, str] = {}
    for r in discovery_rows:
        for rec in r["recommended"]:
            key = rec.casefold()
            if key not in display:
                display[key] = rec
    return display


def _build_action_cards(
    discovery_rows: list[dict[str, Any]],
    brand: str,
    tracked: dict[str, dict[str, Any]],
    rec_display: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Produce evidence-gated Action Cards ranked by weighted distinct purchasing prompts movable."""
    tracked_domains = [info["domain"] for info in tracked.values() if info["domain"]]
    display_map = rec_display if rec_display is not None else _build_rec_display_map(discovery_rows)
    cards: list[dict[str, Any]] = []

    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in discovery_rows:
        if r["loss_label"]:
            by_label[r["loss_label"]].append(r)

    label_specs = {
        "wrong_facts": ("correct_source", "Fix inaccurate facts about brand at cited sources"),
        "cited_not_picked": ("page_edit_positioning", "Add positioning opener, pricing & comparison proof on already-cited pages"),
        "open_ground": ("new_buyer_answer_page", "Publish direct buyer-question answer pages for unclaimed open-ground prompts"),
        "named_not_picked": ("comparison_or_proof_page", "Publish sourced comparison/proof pages answering why rivals beat brand"),
        "not_in_running": ("third_party_list_outreach", "Earn placement on independent third-party lists/threads cited by winning answers"),
    }

    for label, rows in by_label.items():
        prompt_types = {r["prompt_id"]: r["type"] for r in rows}
        prompt_ids = sorted(prompt_types)
        weight = round(sum(TYPE_WEIGHTS.get(ptype, 1.0) for ptype in prompt_types.values()), 2)
        evidence_urls: Counter[str] = Counter()
        indep_domains: Counter[str] = Counter()
        rivals: Counter[str] = Counter()
        for r in rows:
            for u in r["cited_urls"]:
                evidence_urls[u] += 1
            for d in r["cited_domains"]:
                if not any(_owned_by(d, td) for td in tracked_domains):
                    indep_domains[d] += 1
            for rec in r["recommended"]:
                if rec != brand:
                    rivals[display_map.get(rec.casefold(), rec)] += 1

        action_type, headline = label_specs[label]
        top_urls = [u for u, _ in evidence_urls.most_common(8)]
        cards.append(
            {
                "action_type": action_type,
                "loss_label": label,
                "title": headline,
                "priority_score": weight,
                "affected_answers": len(rows),
                "affected_prompts": len(prompt_ids),
                "evidence_kind": "url_and_prompt" if top_urls else "prompt_only",
                "evidence_prompt_ids": prompt_ids,
                "top_winning_competitors": [{"name": n, "count": c} for n, c in rivals.most_common(5)],
                "top_independent_domains": [{"domain": d, "count": c} for d, c in indep_domains.most_common(5)],
                "evidence_urls": top_urls,
            }
        )

    cards.sort(key=lambda c: (-c["priority_score"], -c["affected_prompts"], c["loss_label"]))
    return cards


def _parse_answer_header(
    item: Any,
    idx: int,
    prompt_map: dict[str, dict[str, Any]],
    seen_samples: set[tuple[str, str, str, int]],
) -> tuple[str, str, str, int, str, dict[str, Any]]:
    require(isinstance(item, dict), f"answers[{idx}] must be an object")
    eng_raw = item.get("engine", "unknown")
    engine = _panel_str(eng_raw if eng_raw is not None else "unknown", f"answers[{idx}].engine", max_len=120).lower()
    surf_raw = item.get("surface", "unknown")
    surface = _panel_str(surf_raw if surf_raw is not None else "unknown", f"answers[{idx}].surface", max_len=120).lower()
    pid = _panel_str(item.get("prompt_id"), f"answers[{idx}].prompt_id", max_len=120)
    meta = prompt_map.get(pid)
    require(meta is not None, f"answers[{idx}].prompt_id '{pid}' is not in panel.prompts")
    sample_raw = item.get("sample_index", 1)
    require(
        _is_strict_int(sample_raw) and 1 <= sample_raw <= meta["samples"],
        f"answers[{idx}].sample_index must be an integer between 1 and {meta['samples']}",
    )
    sample_key = (engine, surface, pid, sample_raw)
    require(sample_key not in seen_samples, f"Duplicate sample {sample_key} at answers[{idx}]")
    seen_samples.add(sample_key)
    text_raw = item.get("text", "")
    require(isinstance(text_raw, str), f"answers[{idx}].text must be a string")
    require(len(text_raw) <= MAX_ANSWER_CHARS, f"answers[{idx}].text exceeds {MAX_ANSWER_CHARS} chars")
    return engine, surface, pid, sample_raw, text_raw, meta


def score_buyer_panel(
    panel: dict[str, Any],
    answers: list[dict[str, Any]],
    *,
    min_competitor_answers: int = 2,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Score raw multi-engine answers against a validated dual-cohort buyer panel with zero silent pooling."""
    validation = validate_buyer_panel(panel, budget=budget)
    if not validation["ok"]:
        first_err = validation["errors"][0]["message"]
        raise ValueError(f"Panel validation failed ({len(validation['errors'])} error(s)): {first_err}")

    cfg = _parse_brand_config(panel)
    prompts = _parse_prompts(panel)
    require(isinstance(answers, list), "answers must be an array")
    require(len(answers) <= MAX_ANSWERS, f"answers exceeds limit of {MAX_ANSWERS}")
    require(
        _is_strict_int(min_competitor_answers) and 1 <= min_competitor_answers <= 50,
        "min_competitor_answers must be an integer between 1 and 50",
    )

    prompt_map = {p["id"]: p for p in prompts}
    tracked, patterns, canonical = _build_entity_matchers(cfg)
    me = cfg["brand"]
    own_domain = cfg["domain"]
    not_me_patterns = [_word_pattern(t) for t in cfg["not_confused_terms"]]

    scored_rows: list[dict[str, Any]] = []
    collection_errors: list[dict[str, Any]] = []
    seen_samples: set[tuple[str, str, str, int]] = set()

    for idx, item in enumerate(answers):
        if budget:
            budget.check("buyer_panel.score.loop")
        engine, surface, pid, sample_idx, text, meta = _parse_answer_header(item, idx, prompt_map, seen_samples)
        if _is_collection_error(text, item.get("collection_error")):
            collection_errors.append(
                {"index": idx, "engine": engine, "surface": surface, "prompt_id": pid, "reason": "empty_or_error_response"}
            )
            continue

        explicit_urls_raw = _panel_str_list(item.get("cited_urls"), f"answers[{idx}].cited_urls", max_items=MAX_CITED_URLS, max_len=2048)
        explicit_urls: list[str] = []
        for u_idx, raw_u in enumerate(explicit_urls_raw):
            require(bool(_canon_url(raw_u)), f"answers[{idx}].cited_urls[{u_idx}] must be a valid http(s) URL")
            explicit_urls.append(raw_u)
        wrong_claims = _panel_str_list(item.get("wrong_claims"), f"answers[{idx}].wrong_claims", max_items=MAX_WRONG_CLAIMS, max_len=500)
        prose, urls, domains, ordered_domains, raw_unlinked, inline_events = _extract_urls_and_prose(
            text, explicit_urls, canonical
        )
        filtered_prose, skipped_confused = _blank_confused_sentences(
            prose,
            patterns[me],
            not_me_patterns,
            raw_prose=raw_unlinked,
            inline_events=inline_events,
        )

        firsts: dict[str, int] = {}
        for name, pats in patterns.items():
            haystack = filtered_prose if name == me else prose
            hits = [m.start() for pat in pats for m in pat.finditer(haystack)]
            if hits:
                firsts[name] = min(hits)

        named_order = sorted(firsts, key=firsts.__getitem__)
        brand_named = me in firsts
        own_positions = [i + 1 for i, d in enumerate(ordered_domains) if _owned_by(d, own_domain)]
        own_site_cited = bool(own_positions)
        citation_weight = _rank_quality(own_positions[0]) if own_positions else 0.0

        recommended, rec_source, unmatched_rec = _resolve_recommendations(item, filtered_prose, cfg, canonical)
        brand_recommended = me in recommended
        loss_label = (
            _classify_loss_label(
                brand_recommended=brand_recommended,
                brand_named=brand_named,
                own_site_cited=own_site_cited,
                recommended_list=recommended,
                wrong_claims=wrong_claims,
            )
            if meta["cohort"] != "branded"
            else None
        )

        scored_rows.append(
            {
                "engine": engine,
                "surface": surface,
                "prompt_id": pid,
                "prompt": meta["prompt"],
                "cohort": meta["cohort"],
                "type": meta["type"],
                "cap_ids": meta["cap_ids"],
                "sample_index": sample_idx,
                "named_in_order": named_order,
                "brand_named": brand_named,
                "recommended": recommended,
                "recommendation_source": rec_source,
                "unmatched_recommended": unmatched_rec,
                "brand_recommended": brand_recommended,
                "brand_recommended_position": (recommended.index(me) + 1) if brand_recommended else None,
                "own_site_cited": own_site_cited,
                "own_site_first_citation_pos": own_positions[0] if own_positions else None,
                "citation_position_weight": citation_weight,
                "cited_domains": domains,
                "cited_urls": urls,
                "searched": bool(urls or domains),
                "wrong_claims": wrong_claims,
                "loss_label": loss_label,
                "mentions_skipped_as_other_product": skipped_confused,
                "_prose": prose,
                "_site_cited": [
                    name for name, info in tracked.items() if any(_owned_by(d, info["domain"]) for d in domains)
                ],
            }
        )

    discovery = [r for r in scored_rows if r["cohort"] != "branded"]
    branded = [r for r in scored_rows if r["cohort"] == "branded"]

    by_cohort = {c: _aggregate_bucket([r for r in discovery if r["cohort"] == c], me) for c in ("category", "job")}
    cat_rate = by_cohort["category"]["recommended_rate_pct"]
    job_rate = by_cohort["job"]["recommended_rate_pct"]
    words_gap_pp = round(cat_rate - job_rate, 1) if (cat_rate is not None and job_rate is not None) else None

    by_engine = {eng: _aggregate_bucket([r for r in discovery if r["engine"] == eng], me) for eng in sorted({r["engine"] for r in discovery})}
    by_surface = {
        f"{eng}::{surf}": _aggregate_bucket([r for r in discovery if r["engine"] == eng and r["surface"] == surf], me)
        for eng, surf in sorted({(r["engine"], r["surface"]) for r in discovery})
    }
    by_type = {t: _aggregate_bucket([r for r in discovery if r["type"] == t], me) for t in sorted({r["type"] for r in discovery})}
    by_grounding = {
        "searched": _aggregate_bucket([r for r in discovery if r["searched"]], me),
        "from_memory": _aggregate_bucket([r for r in discovery if not r["searched"]], me),
    }

    cap_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in discovery:
        for cid in r["cap_ids"]:
            cap_groups[cid].append(r)
    all_caps = list(dict.fromkeys([*cfg["capabilities"], *sorted(cap_groups)]))
    by_capability = {cid: _aggregate_bucket(cap_groups.get(cid, []), me) for cid in all_caps}
    unconnected_capabilities = [
        cid for cid, stats in by_capability.items() if stats["answers"] > 0 and stats["recommended"] == 0
    ]

    rec_display = _build_rec_display_map(discovery)
    all_recs = Counter(rec_display.get(b.casefold(), b) for r in discovery for b in r["recommended"])
    total_recs = sum(all_recs.values())
    share_of_voice = {b: round(100.0 * cnt / total_recs, 1) for b, cnt in all_recs.most_common()} if total_recs else {}

    loss_counts = {lbl: sum(1 for r in discovery if r["loss_label"] == lbl) for lbl in LOSS_LABELS}
    overall = _aggregate_bucket(discovery, me)
    cited_engines = len({r["engine"] for r in discovery if r["own_site_cited"]})
    rank_blockers: list[str] = []
    if overall["answers"] < 30:
        rank_blockers.append(f"eligible_answers={overall['answers']}<30")
    if overall["own_site_cited"] < 3:
        rank_blockers.append(f"citing_answers={overall['own_site_cited']}<3")
    if overall["answers"] == 0 or (100 * overall["own_site_cited"] < 3 * overall["answers"]):
        rank_blockers.append(f"citation_rate_pct={overall['citation_rate_pct']}<3.0")
    if cited_engines < 2:
        rank_blockers.append(f"cited_engines={cited_engines}<2")

    untracked = _discover_untracked(discovery, tracked, min_competitor_answers)
    competitor_wins = _build_competitor_wins(discovery, me, tracked, min_competitor_answers)
    action_cards = _build_action_cards(discovery, me, tracked, rec_display=rec_display)
    discovery_wrong_claims = [
        {"engine": r["engine"], "prompt_id": r["prompt_id"], "brand_recommended": r["brand_recommended"], "wrong_claims": r["wrong_claims"], "cited_urls": r["cited_urls"]}
        for r in discovery
        if r["wrong_claims"]
    ]
    frozen_prompt_snapshot = {
        p["id"]: {"prompt": p["prompt"], "cohort": p["cohort"], "type": p["type"]} for p in prompts
    }

    public_answers = [{k: v for k, v in r.items() if not k.startswith("_")} for r in scored_rows]
    sampling, brand_seats = panel_sampling.summarize_runs(discovery, prompts, tracked, budget=budget)
    if budget:
        budget.check("buyer_panel.score.done")
    return {
        "schema": BUYER_PANEL_SCHEMA,
        "mode": "score",
        "ok": True,
        "brand": me,
        "domain": own_domain,
        "locale": cfg["locale"],
        "panel_warnings": validation["warnings"],
        "prompt_definitions": frozen_prompt_snapshot,
        "summary": {
            "discovery_overall": overall,
            "words_gap_recommended_pp": words_gap_pp,
            "headline_rank_eligible": len(rank_blockers) == 0,
            "headline_rank_blockers": rank_blockers,
            "collection_error_count": len(collection_errors),
            "branded_answers": len(branded),
            "branded_wrong_claim_answers": sum(1 for r in branded if r["wrong_claims"]),
            "discovery_wrong_claim_answers": len(discovery_wrong_claims),
            "share_of_voice_pct": share_of_voice,
            "loss_taxonomy": loss_counts,
            "unconnected_capabilities": unconnected_capabilities,
        },
        "by_cohort": by_cohort,
        "by_engine": by_engine,
        "by_surface": by_surface,
        "by_type": by_type,
        "by_capability": by_capability,
        "by_grounding": by_grounding,
        "branded_diagnostics": {
            "answers": len(branded),
            "own_site_cited": sum(1 for r in branded if r["own_site_cited"]),
            "wrong_claim_answers": [
                {"engine": r["engine"], "prompt_id": r["prompt_id"], "wrong_claims": r["wrong_claims"], "cited_urls": r["cited_urls"]}
                for r in branded
                if r["wrong_claims"]
            ],
        },
        "discovery_wrong_claims": discovery_wrong_claims,
        "untracked_discovery": untracked,
        "competitor_wins": competitor_wins,
        "action_cards": action_cards,
        "collection_errors": collection_errors,
        "answers": public_answers,
        "sampling": sampling,
        "brand_seats": brand_seats,
    }


def _fisher_two_sided_p(k1: int, n1: int, k2: int, n2: int) -> float:
    """Exact two-sided Fisher test (sum of hypergeometric probabilities <= observed)."""
    row1 = k1 + k2
    row2 = (n1 - k1) + (n2 - k2)
    total = n1 + n2
    denom = math.comb(total, n1)
    obs = math.comb(row1, k1) * math.comb(row2, n1 - k1) / denom
    lo = max(0, n1 - row2)
    hi = min(n1, row1)
    pval = sum(
        p
        for x in range(lo, hi + 1)
        if (p := math.comb(row1, x) * math.comb(row2, n1 - x) / denom) <= obs + 1e-12
    )
    return min(1.0, pval)


def _two_proportion_p_raw(k1: int, n1: int, k2: int, n2: int) -> tuple[float | None, str]:
    if n1 == 0 or n2 == 0:
        return None, "insufficient_data"
    p_pool = (k1 + k2) / (n1 + n2)
    if p_pool <= 0.0 or p_pool >= 1.0:
        return 1.0, "degenerate"
    expected_cells = (n1 * p_pool, n1 * (1.0 - p_pool), n2 * p_pool, n2 * (1.0 - p_pool))
    if min(expected_cells) < 5.0:
        return _fisher_two_sided_p(k1, n1, k2, n2), "fisher_exact"
    se = math.sqrt(p_pool * (1.0 - p_pool) * (1.0 / n1 + 1.0 / n2))
    z = abs((k2 / n2) - (k1 / n1)) / se
    return math.erfc(z / math.sqrt(2.0)), "z_test"


def _require_count(bucket: dict[str, Any], key: str, max_val: int, label: str) -> int:
    val = bucket.get(key, 0)
    require(_is_strict_int(val) and 0 <= val <= max_val, f"{label}.{key} must be an integer in 0..{max_val}")
    return val


def _compare_metric_bucket(
    base: dict[str, Any],
    curr: dict[str, Any],
    *,
    series_compatible: bool,
    label: str,
) -> dict[str, Any]:
    require(isinstance(base, dict) and isinstance(curr, dict), f"{label} buckets must be objects")
    n1 = _require_count(base, "answers", MAX_ANSWERS, f"baseline.{label}")
    n2 = _require_count(curr, "answers", MAX_ANSWERS, f"current.{label}")
    levels = (
        ("retrieval", "own_site_cited"),
        ("mention", "mentioned"),
        ("recommendation", "recommended"),
        ("first_place", "first_place"),
    )
    out: dict[str, Any] = {"baseline_answers": n1, "current_answers": n2, "levels": {}}
    for level, count_key in levels:
        k1 = _require_count(base, count_key, n1, f"baseline.{label}")
        k2 = _require_count(curr, count_key, n2, f"current.{label}")
        raw_r1 = (100.0 * k1 / n1) if n1 else None
        raw_r2 = (100.0 * k2 / n2) if n2 else None
        raw_delta = (raw_r2 - raw_r1) if (raw_r1 is not None and raw_r2 is not None) else None
        raw_p, test_used = _two_proportion_p_raw(k1, n1, k2, n2)
        if not series_compatible:
            status = "INCOMPATIBLE_SERIES"
        elif raw_delta is None or raw_p is None:
            status = "INSUFFICIENT_DATA"
        elif raw_p < 0.05 and abs(raw_delta) >= 5.0:
            status = "SIGNIFICANT_GAIN" if raw_delta > 0 else "SIGNIFICANT_DROP"
        else:
            status = "WITHIN_NOISE_FLOOR"
        out["levels"][level] = {
            "baseline_count": k1,
            "current_count": k2,
            "baseline_rate_pct": round(raw_r1, 1) if raw_r1 is not None else None,
            "current_rate_pct": round(raw_r2, 1) if raw_r2 is not None else None,
            "delta_pp": round(raw_delta, 1) if raw_delta is not None else None,
            "p_value": round(raw_p, 4) if raw_p is not None else None,
            "test_method": test_used,
            "status": status,
        }
    return out


def _validate_score_snapshot(snap: Any, label: str) -> dict[str, Any]:
    require(isinstance(snap, dict), f"{label} must be an object")
    require(snap.get("schema") == BUYER_PANEL_SCHEMA, f"{label}.schema must be {BUYER_PANEL_SCHEMA!r}")
    require(snap.get("mode") == "score", f"{label}.mode must be 'score'")
    require(snap.get("ok") is True, f"{label}.ok must be true")
    summary = snap.get("summary")
    require(isinstance(summary, dict), f"{label}.summary must be an object")
    require(isinstance(summary.get("discovery_overall"), dict), f"{label}.summary.discovery_overall must be an object")
    require(isinstance(snap.get("by_engine"), dict), f"{label}.by_engine must be an object")
    require(isinstance(snap.get("by_cohort"), dict), f"{label}.by_cohort must be an object")
    return snap


def _check_series_compatibility(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if _norm_host(baseline.get("domain", "")) != _norm_host(current.get("domain", "")):
        warnings.append(f"Domain changed ({baseline.get('domain')} -> {current.get('domain')}); incompatible series.")
    if baseline.get("locale") != current.get("locale"):
        warnings.append(f"Locale changed ({baseline.get('locale')} -> {current.get('locale')}); do not pool.")
    b_engines = sorted(baseline["by_engine"].keys())
    c_engines = sorted(current["by_engine"].keys())
    if b_engines != c_engines:
        warnings.append(f"Engine set changed ({b_engines} -> {c_engines}); treat before/after as separate series.")
    b_surf = sorted((baseline.get("by_surface") or {}).keys())
    c_surf = sorted((current.get("by_surface") or {}).keys())
    if b_surf and c_surf and b_surf != c_surf:
        warnings.append(f"Engine surface set changed ({b_surf} -> {c_surf}); series broken.")

    b_defs = baseline.get("prompt_definitions")
    c_defs = current.get("prompt_definitions")
    if isinstance(b_defs, dict) and isinstance(c_defs, dict):
        mutated = [pid for pid in set(b_defs) & set(c_defs) if b_defs[pid] != c_defs[pid]]
        if mutated:
            warnings.append(f"Frozen prompt definitions mutated for {sorted(mutated)[:10]}; series broken.")

    b_ans = baseline.get("answers")
    c_ans = current.get("answers")
    if isinstance(b_ans, list) and isinstance(c_ans, list):
        b_pids = {a.get("prompt_id") for a in b_ans if isinstance(a, dict) and a.get("cohort") != "branded"}
        c_pids = {a.get("prompt_id") for a in c_ans if isinstance(a, dict) and a.get("cohort") != "branded"}
        if b_pids != c_pids:
            warnings.append("Discovery prompt ID set changed between baseline and current; treat as separate series.")
    return warnings


def diff_buyer_panels(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    shipped: list[dict[str, Any]] | None = None,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Compare two scored buyer-panel snapshots with series-break checks and exact/z-test significance."""
    _validate_score_snapshot(baseline, "baseline")
    _validate_score_snapshot(current, "current")
    b_brand = _panel_str(baseline.get("brand"), "baseline.brand", max_len=200)
    c_brand = _panel_str(current.get("brand"), "current.brand", max_len=200)
    require(b_brand.lower() == c_brand.lower(), "baseline and current must score the same brand")
    if budget:
        budget.check("buyer_panel.diff.start")

    series_warnings = _check_series_compatibility(baseline, current)
    series_ok = len(series_warnings) == 0

    overall_diff = _compare_metric_bucket(
        baseline["summary"]["discovery_overall"],
        current["summary"]["discovery_overall"],
        series_compatible=series_ok,
        label="discovery_overall",
    )
    cohort_diffs = {
        c: _compare_metric_bucket(
            baseline["by_cohort"].get(c, {"answers": 0}),
            current["by_cohort"].get(c, {"answers": 0}),
            series_compatible=series_ok,
            label=f"by_cohort.{c}",
        )
        for c in ("category", "job")
    }

    b_sov = baseline["summary"].get("share_of_voice_pct") or {}
    c_sov = current["summary"].get("share_of_voice_pct") or {}
    require(isinstance(b_sov, dict) and isinstance(c_sov, dict), "share_of_voice_pct must be an object")
    competitor_movers = []
    for name in sorted(set(b_sov) | set(c_sov)):
        bv, cv = b_sov.get(name, 0.0), c_sov.get(name, 0.0)
        require(
            not isinstance(bv, bool) and isinstance(bv, (int, float)) and math.isfinite(float(bv)) and 0.0 <= float(bv) <= 100.0,
            f"Invalid baseline share_of_voice_pct for {name!r}",
        )
        require(
            not isinstance(cv, bool) and isinstance(cv, (int, float)) and math.isfinite(float(cv)) and 0.0 <= float(cv) <= 100.0,
            f"Invalid current share_of_voice_pct for {name!r}",
        )
        delta = round(float(cv) - float(bv), 1)
        if delta != 0.0:
            competitor_movers.append(
                {
                    "brand": name,
                    "baseline_sov_pct": float(bv),
                    "current_sov_pct": float(cv),
                    "delta_pp": delta,
                }
            )
    competitor_movers.sort(key=lambda m: (-abs(m["delta_pp"]), m["brand"].lower()))

    b_untracked = baseline.get("untracked_discovery") or {}
    c_untracked = current.get("untracked_discovery") or {}
    require(isinstance(b_untracked, dict) and isinstance(c_untracked, dict), "untracked_discovery must be an object")
    b_domains = {
        d["domain"]
        for d in (b_untracked.get("top_third_party_domains") or [])
        if isinstance(d, dict) and isinstance(d.get("domain"), str)
    }
    c_domains = {
        d["domain"]
        for d in (c_untracked.get("top_third_party_domains") or [])
        if isinstance(d, dict) and isinstance(d.get("domain"), str)
    }

    shipped_canon: set[str] = set()
    if shipped is not None:
        require(isinstance(shipped, list), "shipped must be an array")
        require(len(shipped) <= 500, "shipped exceeds limit of 500")
        for idx, item in enumerate(shipped):
            require(isinstance(item, dict), f"shipped[{idx}] must be an object")
            u = _panel_str(item.get("url"), f"shipped[{idx}].url", max_len=2048)
            cu = _canon_url(u)
            require(bool(cu), f"shipped[{idx}].url must be a valid HTTP(S) URL")
            shipped_canon.add(cu)

    cited_shipped: list[dict[str, Any]] = []
    if shipped_canon:
        curr_answers = current.get("answers")
        require(isinstance(curr_answers, list), "current.answers must be an array when shipped is provided")
        for idx, ans in enumerate(curr_answers):
            if budget and idx % 50 == 0:
                budget.check("buyer_panel.diff.shipped")
            if not isinstance(ans, dict) or ans.get("cohort") == "branded":
                continue
            hits = [
                str(u)
                for u in (ans.get("cited_urls") or [])
                if isinstance(u, str) and _canon_url(u) in shipped_canon
            ]
            if hits:
                cited_shipped.append(
                    {
                        "engine": ans.get("engine"),
                        "prompt_id": ans.get("prompt_id"),
                        "brand_recommended": bool(ans.get("brand_recommended")),
                        "shipped_urls_cited": hits,
                    }
                )

    if budget:
        budget.check("buyer_panel.diff.done")
    return {
        "schema": BUYER_PANEL_SCHEMA,
        "mode": "diff",
        "ok": True,
        "brand": c_brand,
        "series_compatible": series_ok,
        "series_warnings": series_warnings,
        "overall": overall_diff,
        "by_cohort": cohort_diffs,
        "competitor_sov_movers": competitor_movers,
        "new_third_party_domains": sorted(c_domains - b_domains),
        "dropped_third_party_domains": sorted(b_domains - c_domains),
        "shipped_url_citations": cited_shipped,
    }


def _fmt_pct(val: float | None) -> str:
    return f"{val}%" if val is not None else "N/A"


def _render_score_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    ov = s["discovery_overall"]
    cat = report["by_cohort"]["category"]
    job = report["by_cohort"]["job"]
    gap_str = f"{s['words_gap_recommended_pp']:+.1f} pp" if s["words_gap_recommended_pp"] is not None else "N/A"
    lines = [
        f"# Recursive Buyer-Panel AEO Audit — {report['brand']}",
        "",
        f"- **Discovery Answers:** {ov['answers']} (collection errors excluded: {s['collection_error_count']})",
        f"- **Recommended:** {ov['recommended']}/{ov['answers']} ({_fmt_pct(ov['recommended_rate_pct'])}) | "
        f"**First Place:** {ov['first_place']}/{ov['answers']} ({_fmt_pct(ov['first_place_rate_pct'])}) | "
        f"**Mentioned:** {ov['mentioned']}/{ov['answers']} ({_fmt_pct(ov['mention_rate_pct'])}) | "
        f"**Own Site Cited:** {ov['own_site_cited']}/{ov['answers']} ({_fmt_pct(ov['citation_rate_pct'])})",
        f"- **Category vs. Job Words Gap (Recommended):** {_fmt_pct(cat['recommended_rate_pct'])} vs. {_fmt_pct(job['recommended_rate_pct'])} ({gap_str})",
        f"- **Headline Rank Eligible:** {'YES' if s['headline_rank_eligible'] else 'NO (' + ', '.join(s['headline_rank_blockers']) + ')'}",
        "",
        "## 5-Label Loss Taxonomy",
        "",
        "| Label | Answers |",
        "| --- | ---: |",
    ]
    for lbl in LOSS_LABELS:
        lines.append(f"| `{lbl}` | {s['loss_taxonomy'][lbl]} |")
    lines.extend(["", "## Ranked Evidence-Gated Action Cards", ""])
    if report["action_cards"]:
        lines.extend(
            [
                "| Priority | Action Type | Loss Label | Prompts | Answers | Top Independent Domains |",
                "| ---: | --- | --- | ---: | ---: | --- |",
            ]
        )
        for card in report["action_cards"]:
            doms = ", ".join(f"{d['domain']} ({d['count']})" for d in card["top_independent_domains"][:3]) or "-"
            lines.append(
                f"| {card['priority_score']} | `{card['action_type']}` | `{card['loss_label']}` | "
                f"{card['affected_prompts']} | {card['affected_answers']} | {md(doms)} |"
            )
    else:
        lines.append("No loss-driven actions needed.")
    lines.extend(panel_sampling.render_markdown(report["sampling"], report["brand_seats"]))
    return "\n".join(lines) + "\n"


MCP_AUDIT_BUYER_PANEL_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["mode"],
    "properties": {
        "mode": {"type": "string", "enum": ["validate", "score", "diff"], "minLength": 1, "maxLength": 32},
        "panel": {"type": "object"},
        "prior_panel": {"type": "object"},
        "answers": {"type": "array", "items": {"type": "object"}, "maxItems": MAX_ANSWERS},
        "baseline": {"type": "object"},
        "current": {"type": "object"},
        "shipped": {"type": "array", "items": {"type": "object"}, "maxItems": 500},
        "min_competitor_answers": {"type": "integer", "minimum": 1, "maximum": 50},
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
}


def audit_buyer_panel_mcp(
    *,
    mode: str,
    panel: dict[str, Any] | None = None,
    prior_panel: dict[str, Any] | None = None,
    answers: list[dict[str, Any]] | None = None,
    baseline: dict[str, Any] | None = None,
    current: dict[str, Any] | None = None,
    shipped: list[dict[str, Any]] | None = None,
    min_competitor_answers: int = 2,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Thin bounded MCP entrypoint for buyer-panel validate/score/diff."""
    validate_deadline_seconds(timeout_seconds)
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    payload: dict[str, Any] = {
        "mode": mode,
        "min_competitor_answers": min_competitor_answers,
        "timeout_seconds": timeout_seconds,
    }
    for key, val in (
        ("panel", panel),
        ("prior_panel", prior_panel),
        ("answers", answers),
        ("baseline", baseline),
        ("current", current),
        ("shipped", shipped),
    ):
        if val is not None:
            payload[key] = val
    _reject_nonfinite(payload)
    validate_json_schema(payload, MCP_AUDIT_BUYER_PANEL_INPUT_SCHEMA)

    if mode == "validate":
        require(panel is not None, "panel is required when mode='validate'")
        return validate_buyer_panel(panel, prior_panel=prior_panel, budget=budget)
    if mode == "score":
        require(panel is not None and answers is not None, "panel and answers are required when mode='score'")
        return score_buyer_panel(panel, answers, min_competitor_answers=min_competitor_answers, budget=budget)
    require(baseline is not None and current is not None, "baseline and current are required when mode='diff'")
    return diff_buyer_panels(baseline, current, shipped=shipped, budget=budget)


def configure(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_val = sub.add_parser("validate", help="Validate dual-cohort buyer panel gates")
    p_val.add_argument("--panel", type=Path, required=True, help="Buyer panel JSON file")
    p_val.add_argument("--prior-panel", type=Path, help="Prior frozen buyer panel JSON file")
    p_val.add_argument("--out", "--json-out", type=Path, help="Optional JSON output path")

    p_pack = sub.add_parser("paste-pack", help="Render consumer-app paste pack and clean Claude probe commands")
    p_pack.add_argument("--panel", type=Path, required=True, help="Buyer panel JSON file")
    p_pack.add_argument("--claude-model", default="claude-opus-5-6", help="Claude model slug for clean probe commands")
    p_pack.add_argument("--out", "--md-out", type=Path, help="Optional Markdown output path")

    p_score = sub.add_parser("score", help="Score raw answers into split scoreboards, loss taxonomy & action cards")
    p_score.add_argument("--panel", type=Path, required=True, help="Buyer panel JSON file")
    p_score.add_argument("--answers", type=Path, required=True, help="Captured answers JSON file")
    p_score.add_argument("--min-competitor-answers", type=int, default=2)
    report_options(p_score)

    p_diff = sub.add_parser("diff", help="Diff baseline and current scored buyer panels with exact/z-test significance")
    p_diff.add_argument("--baseline", type=Path, required=True, help="Baseline score JSON file")
    p_diff.add_argument("--current", type=Path, required=True, help="Current score JSON file")
    p_diff.add_argument("--shipped", type=Path, help="Optional shipped fixes JSON array")
    p_diff.add_argument("--out", "--json-out", type=Path, help="Optional JSON output path")


def run(args: argparse.Namespace) -> int:
    if args.subcommand == "validate":
        panel_path = validate_no_linked_ancestors(args.panel, role="panel")
        prior_path = validate_no_linked_ancestors(args.prior_panel, role="prior panel") if args.prior_panel else None
        report = validate_buyer_panel(
            decode_json(read_text(panel_path), "panel"),
            prior_panel=decode_json(read_text(prior_path), "prior panel") if prior_path else None,
        )
        rendered = pretty(report)
        if args.out is not None:
            out = validate_no_linked_ancestors(args.out)
            distinct(out, *(p for p in (panel_path, prior_path) if p is not None))
            publish({out: rendered})
        else:
            print(rendered, end="")
        return 0 if report["ok"] else 1

    if args.subcommand == "paste-pack":
        panel_path = validate_no_linked_ancestors(args.panel, role="panel")
        rendered = render_paste_pack(
            decode_json(read_text(panel_path), "panel"),
            claude_model=args.claude_model,
        )
        if args.out is not None:
            out = validate_no_linked_ancestors(args.out)
            distinct(out, panel_path)
            publish({out: rendered})
        else:
            print(rendered, end="")
        return 0

    if args.subcommand == "score":
        panel_path = validate_no_linked_ancestors(args.panel, role="panel")
        ans_path = validate_no_linked_ancestors(args.answers, role="answers")
        raw_ans = read_json(ans_path)
        if isinstance(raw_ans, dict) and isinstance(raw_ans.get("answers"), list):
            raw_ans = raw_ans["answers"]
        report = score_buyer_panel(
            read_json(panel_path),
            raw_ans,
            min_competitor_answers=args.min_competitor_answers,
        )
        emit(args, report, _render_score_markdown(report), inputs=(panel_path, ans_path))
        return 0

    base_path = validate_no_linked_ancestors(args.baseline, role="baseline")
    curr_path = validate_no_linked_ancestors(args.current, role="current")
    ship_path = validate_no_linked_ancestors(args.shipped, role="shipped") if args.shipped else None
    report = diff_buyer_panels(
        read_json(base_path),
        read_json(curr_path),
        shipped=read_json(ship_path) if ship_path else None,
    )
    rendered = pretty(report)
    if args.out is not None:
        out = validate_no_linked_ancestors(args.out)
        distinct(out, *(p for p in (base_path, curr_path, ship_path) if p is not None))
        publish({out: rendered})
    else:
        print(rendered, end="")
    return 0
