"""Optional Exa web search CLI command with strict spend guards and host pinning.

Exa returns web search results, not AI-generated answers. Output rows carry
``engine = "exa"`` and ``source_kind = "search"`` so downstream tools such as
``dead-cited-urls`` and ``brand-audit score`` can consume them without presenting
search hits as AI citations.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import sys
import time
import zlib
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .budget_guard import BudgetExceededError, SpendGuard
from .common import (
    decode_json,
    distinct,
    emit,
    md,
    read_json,
    read_text,
    report_options,
    require,
)
from .network import DEFAULT_TIMEOUT, post_json

EXA_SEARCH_URL = "https://api.exa.ai/search"
EXA_ALLOWED_HOSTS = frozenset({"api.exa.ai"})
EXA_API_KEY_ENV = "EXA_API_KEY"

PRICING_AS_OF = "2026-12-23"
PRICING_URL = "https://docs.exa.ai/reference/pricing.md"
PRICING_NOTICE = (
    f"Estimated using Exa published prices as of {PRICING_AS_OF}; "
    f"check {PRICING_URL} for current rates."
)
SEARCH_DISCLOSURE = (
    "Exa returns web search results, not AI-generated answers. "
    "Do not present brand-audit or citation outputs from this file as AI citations."
)

SEARCH_TYPES = (
    "auto",
    "lite",
    "deep-lite",
    "deep",
    "instant",
    "fast",
    "deep-reasoning",
)

# Verified against https://docs.exa.ai/reference/pricing.md on 2026-12-23.
BASE_COST_PER_REQUEST_USD: dict[str, float] = {
    "lite": 0.004,
    "instant": 0.004,
    "auto": 0.007,
    "fast": 0.007,
    "deep-lite": 0.012,
    "deep": 0.012,
    "deep-reasoning": 0.015,
}
# Per-type default timeouts (Exa documents 3-12s for deep and 12-40s for deep-reasoning).
DEFAULT_TIMEOUT_BY_TYPE: dict[str, float] = {
    "lite": DEFAULT_TIMEOUT,
    "instant": DEFAULT_TIMEOUT,
    "auto": DEFAULT_TIMEOUT,
    "fast": DEFAULT_TIMEOUT,
    "deep-lite": 30.0,
    "deep": 30.0,
    "deep-reasoning": 60.0,
}
EXTRA_RESULT_COST_USD = 0.001
BASE_INCLUDED_RESULTS = 10
MAX_NUM_RESULTS = 100
_FATAL_HTTP_STATUSES = frozenset({401, 402, 429})
_TRANSPORT_ERRORS = (
    OSError,
    zlib.error,
    http.client.HTTPException,
    ValueError,
    LookupError,
    EOFError,
    OverflowError,
)


def default_timeout_for_type(search_type: str) -> float:
    """Return the default per-request timeout in seconds for an Exa search type."""
    require(
        search_type in DEFAULT_TIMEOUT_BY_TYPE,
        f"Unsupported Exa search type: {search_type!r}",
    )
    return DEFAULT_TIMEOUT_BY_TYPE[search_type]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def estimate_request_cost_usd(search_type: str, num_results: int) -> float:
    """Return conservative estimated USD cost for one Exa /search request."""
    require(
        search_type in BASE_COST_PER_REQUEST_USD,
        f"Unsupported Exa search type: {search_type!r}",
    )
    require(
        not isinstance(num_results, bool)
        and isinstance(num_results, int)
        and 1 <= num_results <= MAX_NUM_RESULTS,
        f"num_results must be an integer between 1 and {MAX_NUM_RESULTS}",
    )
    extra = max(0, num_results - BASE_INCLUDED_RESULTS) * EXTRA_RESULT_COST_USD
    return round(BASE_COST_PER_REQUEST_USD[search_type] + extra, 6)


def normalize_domain(domain: str | None) -> str | None:
    """Normalize an optional host/domain target (scheme stripped, lowercased, no www.)."""
    if domain is None:
        return None
    raw = str(domain).strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else f"https://{raw}"
    host = (urlsplit(candidate).hostname or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    require(bool(host) and "." in host, f"Invalid domain: {domain!r}")
    return host


def host_matches_domain(url: str, target_domain: str) -> bool:
    """Return True when an http(s) URL belongs to target_domain or a subdomain."""
    try:
        parsed = urlsplit(str(url or "").strip())
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        _ = parsed.port
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    return bool(host) and (host == target_domain or host.endswith("." + target_domain))


def _coerce_question_item(item: Any, index: int) -> dict[str, str]:
    if isinstance(item, str):
        text = item.strip()
        require(bool(text), f"Question at index {index} is blank")
        return {"prompt": text}
    require(isinstance(item, dict), f"Question at index {index} must be a string or object")
    text = str(item.get("prompt") or item.get("question") or "").strip()
    require(bool(text), f"Question object at index {index} missing non-empty 'prompt' or 'question'")
    entry: dict[str, str] = {"prompt": text}
    prompt_id = item.get("id") or item.get("prompt_id")
    if isinstance(prompt_id, str) and prompt_id.strip():
        entry["prompt_id"] = prompt_id.strip()
    return entry


def _load_questions_from_file(path: Path) -> list[dict[str, str]]:
    if path.suffix.lower() == ".json":
        payload = read_json(path)
        if isinstance(payload, dict):
            raw_items = payload.get("prompts")
            if raw_items is None:
                raw_items = payload.get("questions")
            require(
                isinstance(raw_items, list),
                f"{path} JSON object must contain a 'prompts' or 'questions' list",
            )
        else:
            require(isinstance(payload, list), f"{path} JSON must be a list or object with 'prompts'")
            raw_items = payload
        return [_coerce_question_item(item, i) for i, item in enumerate(raw_items)]

    items: list[dict[str, str]] = []
    for raw_line in read_text(path).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        items.append({"prompt": line})
    return items


def load_questions(
    questions_file: Path | str | None,
    inline_questions: list[str] | None,
) -> list[dict[str, str]]:
    """Load questions from a .txt/.json file and/or inline --question flags."""
    questions: list[dict[str, str]] = []
    if questions_file is not None:
        questions.extend(_load_questions_from_file(Path(questions_file)))
    for raw in inline_questions or []:
        text = str(raw).strip()
        if text:
            questions.append({"prompt": text})
    require(bool(questions), "Provide at least one question via --questions-file or --question")
    return questions


def _redact_secret(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def _build_request_body(
    prompt: str,
    search_type: str,
    num_results: int | None,
    include_highlights: bool,
    *,
    objective: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "query": prompt,
        "type": search_type,
    }
    if objective is not None:
        clean_objective = objective.strip()
        if clean_objective:
            body["objective"] = clean_objective
    if num_results is not None:
        body["numResults"] = num_results
    if include_highlights:
        body["contents"] = {"highlights": True}
    return body


def _extract_reported_cost(payload: dict[str, Any]) -> float | None:
    cost_obj = payload.get("costDollars")
    if not isinstance(cost_obj, dict):
        return None
    total = cost_obj.get("total")
    if isinstance(total, bool) or not isinstance(total, (int, float)):
        return None
    if not math.isfinite(total) or total < 0:
        return None
    return float(total)


def _normalize_results(
    raw_results: list[Any],
    target_domain: str | None,
) -> tuple[list[dict[str, Any]], list[str], bool | None, int | None, list[str]]:
    normalized: list[dict[str, Any]] = []
    cited_urls: list[str] = []
    own_urls: list[str] = []
    own_position: int | None = None

    for idx, item in enumerate(raw_results, start=1):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        try:
            parsed = urlsplit(url)
            scheme = parsed.scheme.lower()
            _ = parsed.hostname
            _ = parsed.port
        except ValueError:
            continue
        if scheme not in ("http", "https"):
            continue
        entry: dict[str, Any] = {
            "position": idx,
            "url": url,
            "title": str(item.get("title") or "").strip(),
            "published_date": item.get("publishedDate"),
            "author": item.get("author"),
        }
        highlights = item.get("highlights")
        if isinstance(highlights, list):
            clean_hl = [str(h).strip() for h in highlights if isinstance(h, str) and h.strip()]
            if clean_hl:
                entry["highlights"] = clean_hl
        normalized.append(entry)
        cited_urls.append(url)
        if target_domain is not None and host_matches_domain(url, target_domain):
            if own_position is None:
                own_position = idx
            own_urls.append(url)

    own_found = (own_position is not None) if target_domain is not None else None
    return normalized, cited_urls, own_found, own_position, own_urls


def _format_search_summary(results: list[dict[str, Any]]) -> str:
    if not results:
        return "[Exa web search results — not an AI answer] No results returned."
    lines = ["[Exa web search results — not an AI answer]"]
    for item in results:
        label = item["title"] or item["url"]
        lines.append(f"{item['position']}. {label} ({item['url']})")
        for snippet in item.get("highlights", ())[:2]:
            lines.append(f"   - {snippet}")
    return "\n".join(lines)


def _parse_http_error(status: int, raw_body: str, secret: str) -> dict[str, Any]:
    tag = None
    message = f"Exa API returned HTTP {status}"
    try:
        data = decode_json(raw_body, source="exa-error")
        if isinstance(data, dict):
            tag = data.get("tag")
            detail = data.get("error") or data.get("message")
            if isinstance(detail, str) and detail.strip():
                message = f"Exa API HTTP {status}: {detail.strip()}"
    except ValueError:
        pass
    return {
        "code": f"http_{status}",
        "status": status,
        "tag": str(tag) if tag else None,
        "message": _redact_secret(message, secret),
    }


def _call_exa_once(
    item: dict[str, str],
    *,
    target_domain: str | None,
    search_type: str,
    num_results: int | None,
    include_highlights: bool,
    timeout: float,
    api_key: str,
    post_fn: Any,
    objective: str | None = None,
) -> tuple[dict[str, Any], float | None, bool]:
    """Execute one guarded Exa /search request with no automatic retries."""
    started = time.monotonic()
    searched_at = _utc_now()
    body = _build_request_body(
        item["prompt"],
        search_type,
        num_results,
        include_highlights,
        objective=objective,
    )
    base: dict[str, Any] = {
        "prompt": item["prompt"],
        "engine": "exa",
        "source_kind": "search",
        "search_type": search_type,
        "resolved_search_type": None,
        "searched_at": searched_at,
        "search_time_ms": None,
        "elapsed_ms": 0.0,
        "request_id": None,
        "cost_dollars": None,
        "own_domain_found": False if target_domain is not None else None,
        "own_domain_position": None,
        "own_domain_urls": [],
        "cited_urls": [],
        "search_results": [],
        "answer": "",
        "error": None,
    }
    if "prompt_id" in item:
        base["prompt_id"] = item["prompt_id"]

    try:
        response = post_fn(
            EXA_SEARCH_URL,
            body,
            timeout=timeout,
            extra_headers={"x-api-key": api_key},
            allowed_hosts=EXA_ALLOWED_HOSTS,
        )
    except TimeoutError as exc:
        base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
        base["error"] = {
            "code": "timeout",
            "status": None,
            "tag": None,
            "message": _redact_secret(str(exc) or "Request timed out", api_key),
        }
        return base, None, False
    except _TRANSPORT_ERRORS as exc:
        base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
        base["error"] = {
            "code": "transport_error",
            "status": None,
            "tag": None,
            "message": _redact_secret(f"{type(exc).__name__}: {exc}", api_key),
        }
        return base, None, False

    base["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
    if response.status != 200:
        base["error"] = _parse_http_error(response.status, response.body, api_key)
        return base, None, response.status in _FATAL_HTTP_STATUSES

    try:
        payload = decode_json(response.body, source="exa-search")
        require(isinstance(payload, dict), "Exa response must be a JSON object")
        raw_results = payload.get("results")
        require(isinstance(raw_results, list), "Exa response missing 'results' list")
    except ValueError as exc:
        base["error"] = {
            "code": "malformed_response",
            "status": response.status,
            "tag": None,
            "message": _redact_secret(str(exc), api_key),
        }
        return base, None, False

    results, cited_urls, own_found, own_pos, own_urls = _normalize_results(
        raw_results, target_domain
    )
    resolved = payload.get("resolvedSearchType")
    search_time = payload.get("searchTime")
    reported_cost = _extract_reported_cost(payload)

    base.update(
        {
            "resolved_search_type": str(resolved) if isinstance(resolved, str) and resolved else None,
            "search_time_ms": float(search_time)
            if isinstance(search_time, (int, float)) and not isinstance(search_time, bool)
            else None,
            "request_id": payload.get("requestId") if isinstance(payload.get("requestId"), str) else None,
            "cost_dollars": payload.get("costDollars") if isinstance(payload.get("costDollars"), dict) else None,
            "own_domain_found": own_found,
            "own_domain_position": own_pos,
            "own_domain_urls": own_urls,
            "cited_urls": cited_urls,
            "search_results": results,
            "answer": _format_search_summary(results),
        }
    )
    return base, reported_cost, False


MAX_OBJECTIVE_CHARS = 4096


def _classify_exa_error_code(err: dict[str, Any]) -> str:
    status = err.get("status")
    if status == 402:
        return "out_of_credits"
    if status in (401, 403):
        return "auth_error"
    if status == 429:
        return "rate_limited"
    if status in (400, 422):
        return "invalid_request"
    if isinstance(status, int) and status >= 500:
        return "service_unavailable"
    return str(err.get("code") or "exa_error")


def search_exa_once(
    *,
    query: str,
    objective: str | None = None,
    target_domain: str | None = None,
    search_type: str = "auto",
    num_results: int | None = None,
    include_highlights: bool = True,
    timeout: float | None = None,
    api_key: str,
    guard: SpendGuard,
    post_fn: Any = post_json,
) -> dict[str, Any]:
    """Execute one spend-guarded Exa /search call and return a normalized result dict.

    Reuses the same request builder, host-pinned HTTPS transport, error parser,
    secret redaction, and SpendGuard accounting as ``geo-seo exa-search``.
    Never performs automatic retries.
    """
    clean_query = str(query).strip() if isinstance(query, str) else ""
    require(bool(clean_query), "query must be a non-empty string")
    clean_objective: str | None = None
    if objective is not None:
        require(isinstance(objective, str), "objective must be a string")
        clean_objective = objective.strip()
        require(bool(clean_objective), "objective must not be blank")
        require(
            len(clean_objective) <= MAX_OBJECTIVE_CHARS,
            f"objective must be at most {MAX_OBJECTIVE_CHARS} characters",
        )
    require(search_type in SEARCH_TYPES, f"Unsupported Exa search type: {search_type!r}")
    if num_results is not None:
        require(
            not isinstance(num_results, bool)
            and isinstance(num_results, int)
            and 1 <= num_results <= MAX_NUM_RESULTS,
            f"num_results must be an integer between 1 and {MAX_NUM_RESULTS}",
        )
    effective_timeout = (
        default_timeout_for_type(search_type) if timeout is None else float(timeout)
    )
    require(
        math.isfinite(effective_timeout) and effective_timeout > 0,
        "timeout must be a positive number",
    )
    require(isinstance(api_key, str) and bool(api_key.strip()), f"{EXA_API_KEY_ENV} is required")
    clean_key = api_key.strip()
    clean_domain = normalize_domain(target_domain)

    effective_num_results = (
        num_results if num_results is not None else BASE_INCLUDED_RESULTS
    )
    estimated_cost = estimate_request_cost_usd(search_type, effective_num_results)

    try:
        guard.charge(action="exa_search", cost_usd=estimated_cost, requests=1, is_write=False)
    except BudgetExceededError as exc:
        return {
            "ok": False,
            "engine": "exa",
            "source_kind": "web_search",
            "is_ai_citation": False,
            "query": clean_query,
            "search_type": search_type,
            "resolved_search_type": None,
            "request_id": None,
            "search_time_ms": None,
            "elapsed_ms": 0.0,
            "estimated_cost_usd": estimated_cost,
            "cost_dollars": None,
            "target_domain": clean_domain,
            "own_domain_found": None,
            "own_domain_position": None,
            "own_domain_urls": [],
            "result_count": 0,
            "results": [],
            "pricing_as_of": PRICING_AS_OF,
            "pricing_url": PRICING_URL,
            "pricing_notice": PRICING_NOTICE,
            "disclosure": SEARCH_DISCLOSURE,
            "budget": guard.summary(),
            "error": {
                "code": "budget_exceeded",
                "http_status": None,
                "tag": None,
                "message": str(exc),
            },
        }

    row, reported_cost, _fatal = _call_exa_once(
        {"prompt": clean_query},
        target_domain=clean_domain,
        search_type=search_type,
        num_results=num_results,
        include_highlights=include_highlights,
        timeout=effective_timeout,
        api_key=clean_key,
        post_fn=post_fn,
        objective=clean_objective,
    )
    if reported_cost is not None and reported_cost > estimated_cost:
        overage = float(Decimal(str(reported_cost)) - Decimal(str(estimated_cost)))
        if overage > 0:
            guard.reconcile(action="exa_search_reconcile", additional_cost_usd=overage)

    raw_error = row["error"]
    error_out: dict[str, Any] | None = None
    if raw_error is not None:
        error_out = {
            "code": _classify_exa_error_code(raw_error),
            "http_status": raw_error.get("status"),
            "tag": raw_error.get("tag"),
            "message": raw_error.get("message"),
        }

    results = row["search_results"]
    return {
        "ok": error_out is None,
        "engine": "exa",
        "source_kind": "web_search",
        "is_ai_citation": False,
        "query": clean_query,
        "search_type": search_type,
        "resolved_search_type": row["resolved_search_type"],
        "request_id": row["request_id"],
        "search_time_ms": row["search_time_ms"],
        "elapsed_ms": row["elapsed_ms"],
        "estimated_cost_usd": estimated_cost,
        "cost_dollars": row["cost_dollars"],
        "target_domain": clean_domain,
        "own_domain_found": row["own_domain_found"],
        "own_domain_position": row["own_domain_position"],
        "own_domain_urls": row["own_domain_urls"],
        "result_count": len(results),
        "results": results,
        "pricing_as_of": PRICING_AS_OF,
        "pricing_url": PRICING_URL,
        "pricing_notice": PRICING_NOTICE,
        "disclosure": SEARCH_DISCLOSURE,
        "budget": guard.summary(),
        "error": error_out,
    }


def _build_summary(
    total_questions: int,
    answers: list[dict[str, Any]],
    skipped_count: int,
    target_domain: str | None,
) -> dict[str, Any]:
    succeeded = [row for row in answers if row["error"] is None]
    failed = [row for row in answers if row["error"] is not None]
    total_results = sum(len(row["search_results"]) for row in succeeded)
    times = [row["search_time_ms"] for row in succeeded if row["search_time_ms"] is not None]
    avg_time = round(sum(times) / len(times), 2) if times else None

    found_count: int | None = None
    found_rate: float | None = None
    avg_pos: float | None = None
    if target_domain is not None:
        found_rows = [row for row in succeeded if row["own_domain_found"]]
        found_count = len(found_rows)
        found_rate = round((found_count / len(succeeded)) * 100.0, 2) if succeeded else 0.0
        positions = [row["own_domain_position"] for row in found_rows if row["own_domain_position"] is not None]
        avg_pos = round(sum(positions) / len(positions), 2) if positions else None

    return {
        "total_questions": total_questions,
        "executed": len(answers),
        "succeeded": len(succeeded),
        "failed": len(failed),
        "skipped": skipped_count,
        "total_results": total_results,
        "own_domain_found_count": found_count,
        "own_domain_found_rate_pct": found_rate,
        "avg_own_domain_position": avg_pos,
        "avg_search_time_ms": avg_time,
    }


def _make_pricing_block(
    search_type: str,
    num_results: int,
    question_count: int,
    reported_total: float,
) -> dict[str, Any]:
    unit = estimate_request_cost_usd(search_type, num_results)
    extra = round(max(0, num_results - BASE_INCLUDED_RESULTS) * EXTRA_RESULT_COST_USD, 6)
    return {
        "base_cost_usd": BASE_COST_PER_REQUEST_USD[search_type],
        "extra_results_cost_usd": extra,
        "unit_cost_usd": unit,
        "estimated_total_usd": round(unit * question_count, 6),
        "reported_total_usd": round(reported_total, 6),
        "pricing_as_of": PRICING_AS_OF,
        "pricing_url": PRICING_URL,
        "pricing_notice": PRICING_NOTICE,
    }


def _resolve_api_key(explicit_key: str | None) -> str:
    key = (explicit_key if explicit_key is not None else os.environ.get(EXA_API_KEY_ENV, "")).strip()
    require(
        bool(key),
        f"{EXA_API_KEY_ENV} environment variable is required for live exa-search runs "
        "(never passed as a CLI flag; use --dry-run to preview cost without a key).",
    )
    return key


def _require_budget(max_budget_usd: float | None, estimated_total: float) -> float:
    if (
        max_budget_usd is None
        or isinstance(max_budget_usd, bool)
        or not isinstance(max_budget_usd, (int, float))
        or not math.isfinite(max_budget_usd)
        or max_budget_usd <= 0
    ):
        raise BudgetExceededError(
            f"Expected cost is ${estimated_total:.4f} ({PRICING_NOTICE}). "
            "Pass --max-budget-usd <amount> to authorize spending or use --dry-run."
        )
    return float(max_budget_usd)


def run_exa_search(
    questions: list[dict[str, str]],
    *,
    domain: str | None = None,
    search_type: str = "auto",
    num_results: int = 10,
    include_highlights: bool = False,
    max_budget_usd: float | None = None,
    max_requests: int | None = None,
    dry_run: bool = False,
    timeout: float | None = None,
    api_key: str | None = None,
    post_fn: Any = None,
) -> dict[str, Any]:
    """Run (or dry-run) guarded Exa web searches with per-call spend reservation."""
    require(bool(questions), "At least one question is required")
    if max_requests is not None:
        require(
            not isinstance(max_requests, bool)
            and isinstance(max_requests, int)
            and max_requests >= 1,
            "max_requests must be an integer >= 1",
        )
    effective_timeout = default_timeout_for_type(search_type) if timeout is None else timeout
    require(
        not isinstance(effective_timeout, bool)
        and isinstance(effective_timeout, (int, float))
        and math.isfinite(effective_timeout)
        and effective_timeout > 0,
        "timeout must be a finite number > 0",
    )
    target_domain = normalize_domain(domain)
    unit_cost = estimate_request_cost_usd(search_type, num_results)
    estimated_total = round(unit_cost * len(questions), 6)
    searched_at = _utc_now()

    if dry_run:
        return {
            "schema": "geo-seo-kit.exa-search.v1",
            "engine": "exa",
            "source_kind": "search",
            "search_disclosure": SEARCH_DISCLOSURE,
            "dry_run": True,
            "domain": target_domain,
            "search_type": search_type,
            "num_results": num_results,
            "include_highlights": include_highlights,
            "timeout_seconds": float(effective_timeout),
            "searched_at": searched_at,
            "pricing_estimate": _make_pricing_block(search_type, num_results, len(questions), 0.0),
            "budget": {
                "max_budget_usd": max_budget_usd,
                "cost_usd_used": 0.0,
                "remaining_usd": max_budget_usd,
                "max_requests": max_requests if max_requests is not None else len(questions),
                "requests_used": 0,
            },
            "stopped_reason": None,
            "stopped_message": None,
            "questions": [q["prompt"] for q in questions],
            "skipped_questions": [],
            "summary": _build_summary(len(questions), [], 0, target_domain),
            "answers": [],
        }

    budget_cap = _require_budget(max_budget_usd, estimated_total)
    resolved_key = _resolve_api_key(api_key)
    req_cap = max_requests if max_requests is not None else len(questions)
    guard = SpendGuard(max_budget_usd=budget_cap, max_requests=req_cap)
    sender = post_fn or post_json

    answers: list[dict[str, Any]] = []
    skipped: list[str] = []
    reported_total = 0.0
    stopped_reason: str | None = None
    stopped_message: str | None = None

    for idx, item in enumerate(questions):
        try:
            guard.charge(action=f"exa-search[{idx}]", cost_usd=unit_cost, requests=1)
        except BudgetExceededError as exc:
            if idx == 0:
                raise BudgetExceededError(f"{exc} ({PRICING_NOTICE})") from exc
            stopped_reason = "budget_exceeded"
            stopped_message = str(exc)
            skipped = [q["prompt"] for q in questions[idx:]]
            break

        row, reported_cost, fatal = _call_exa_once(
            item,
            target_domain=target_domain,
            search_type=search_type,
            num_results=num_results,
            include_highlights=include_highlights,
            timeout=float(effective_timeout),
            api_key=resolved_key,
            post_fn=sender,
        )
        if reported_cost is not None:
            reported_total += reported_cost
            if reported_cost > unit_cost:
                overage = float(Decimal(str(reported_cost)) - Decimal(str(unit_cost)))
                guard.reconcile(
                    action=f"exa-search[{idx}]:reported-overage",
                    additional_cost_usd=overage,
                )
        answers.append(row)
        if fatal:
            stopped_reason = row["error"]["code"]
            stopped_message = row["error"]["message"]
            skipped = [q["prompt"] for q in questions[idx + 1 :]]
            break

    return {
        "schema": "geo-seo-kit.exa-search.v1",
        "engine": "exa",
        "source_kind": "search",
        "search_disclosure": SEARCH_DISCLOSURE,
        "dry_run": False,
        "domain": target_domain,
        "search_type": search_type,
        "num_results": num_results,
        "include_highlights": include_highlights,
        "timeout_seconds": float(effective_timeout),
        "searched_at": searched_at,
        "pricing_estimate": _make_pricing_block(
            search_type, num_results, len(questions), reported_total
        ),
        "budget": guard.summary(),
        "stopped_reason": stopped_reason,
        "stopped_message": stopped_message,
        "skipped_questions": skipped,
        "summary": _build_summary(len(questions), answers, len(skipped), target_domain),
        "answers": answers,
    }


def render_markdown(report: dict[str, Any]) -> str:
    pricing = report["pricing_estimate"]
    summary = report["summary"]
    lines = [
        "# Exa Web Search Report",
        "",
        f"> **Note:** {report['search_disclosure']}",
        f"> **Pricing:** {pricing['pricing_notice']}",
        "",
        f"- Mode: `{'dry-run' if report['dry_run'] else 'live'}`",
        f"- Engine / Source kind: `{report['engine']}` / `{report['source_kind']}`",
        f"- Search type: `{report['search_type']}` (num_results={report['num_results']})",
        f"- Target domain: `{report['domain'] or 'none'}`",
        f"- Questions: {summary['total_questions']} (executed={summary['executed']}, "
        f"succeeded={summary['succeeded']}, failed={summary['failed']}, skipped={summary['skipped']})",
        f"- Estimated cost: `${pricing['estimated_total_usd']:.4f}` "
        f"(`${pricing['unit_cost_usd']:.4f}`/req; reported=`${pricing['reported_total_usd']:.4f}`; "
        f"guard spent=`${report['budget']['cost_usd_used']:.4f}`)",
    ]
    if report["domain"] is not None and not report["dry_run"]:
        lines.append(
            f"- Target domain found: {summary['own_domain_found_count']}/{summary['succeeded']} "
            f"({summary['own_domain_found_rate_pct']}%, avg position={summary['avg_own_domain_position']})"
        )
    if report["stopped_reason"]:
        lines.append(
            f"- Stopped early (`{report['stopped_reason']}`): {md(report['stopped_message'])}"
        )
    if report["answers"]:
        lines.extend(
            [
                "",
                "| # | Question | Results | Domain Pos | Status |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for idx, row in enumerate(report["answers"], start=1):
            status = "ok" if row["error"] is None else row["error"]["code"]
            pos = row["own_domain_position"] if row["own_domain_position"] is not None else "-"
            lines.append(
                f"| {idx} | {md(row['prompt'])} | {len(row['search_results'])} | {pos} | {md(status)} |"
            )
    return "\n".join(lines) + "\n"


def _validate_output_paths(args, inputs: list[Path]) -> None:
    out_paths = [p for p in (args.md_out, args.json_out) if p is not None]
    if not out_paths:
        return
    distinct(*out_paths)
    in_resolved = {p.resolve() for p in inputs if p is not None}
    require(
        all(p.resolve() not in in_resolved for p in out_paths),
        "Choose distinct input and output paths",
    )
    for path in out_paths:
        require(not path.is_dir(), f"Output path is a directory: {path}")
        parent = path.parent
        require(parent.exists() and parent.is_dir(), f"Output directory does not exist: {parent}")


def configure(parser) -> None:
    parser.add_argument(
        "--questions-file",
        type=Path,
        help="UTF-8 .txt (one question/line) or .json list / brand-audit prompts file",
    )
    parser.add_argument(
        "--question",
        action="append",
        default=[],
        help="Single search question (repeatable; combines with --questions-file)",
    )
    parser.add_argument(
        "--domain",
        help="Optional target domain (e.g. example.org) to check rank and presence in results",
    )
    parser.add_argument(
        "--type",
        dest="search_type",
        choices=SEARCH_TYPES,
        default="auto",
        help="Exa search type (default: auto)",
    )
    parser.add_argument(
        "--num-results",
        type=int,
        default=10,
        help="Number of web results per question (1-100, default: 10)",
    )
    parser.add_argument(
        "--include-highlights",
        action="store_true",
        help="Request Exa highlights snippets (never requests paid summary)",
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        help="Required USD spending limit for live runs (fail-closed if omitted)",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        help="Optional maximum number of Exa API requests to execute (>= 1)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print estimated cost and questions without network calls or EXA_API_KEY",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help=(
            "Per-request HTTPS timeout in seconds "
            "(default: 15 for auto/fast/lite/instant, 30 for deep/deep-lite, 60 for deep-reasoning)"
        ),
    )
    report_options(parser)


def run(args) -> int:
    questions = load_questions(args.questions_file, args.question)
    inputs = [args.questions_file] if args.questions_file is not None else []
    _validate_output_paths(args, inputs)
    unit_cost = estimate_request_cost_usd(args.search_type, args.num_results)
    estimated_total = round(unit_cost * len(questions), 6)
    print(
        f"exa-search estimate: {len(questions)} question(s) x ${unit_cost:.4f} "
        f"= ${estimated_total:.4f} USD ({PRICING_NOTICE})",
        file=sys.stderr,
    )
    report = run_exa_search(
        questions,
        domain=args.domain,
        search_type=args.search_type,
        num_results=args.num_results,
        include_highlights=args.include_highlights,
        max_budget_usd=args.max_budget_usd,
        max_requests=args.max_requests,
        dry_run=args.dry_run,
        timeout=args.timeout,
    )
    try:
        emit(args, report, render_markdown(report), inputs=inputs)
    except (OSError, ValueError) as exc:
        if not report["dry_run"]:
            print(json.dumps(report, indent=2, allow_nan=False))
            print(f"exa-search: failed to write output file ({exc}); wrote JSON report to stdout", file=sys.stderr)
            return 2
        raise
    if report["dry_run"]:
        return 0
    if report["stopped_reason"] or report["summary"]["failed"] > 0:
        return 1
    return 0
