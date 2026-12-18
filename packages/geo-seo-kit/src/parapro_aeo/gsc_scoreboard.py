"""Multi-week non-brand SEO scoreboard and Google Search Console scope=generativeAi analytics."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from . import gsc
from .common import emit, md, pretty, read_json, report_options, require
from .gsc_delta import (
    ALLOWED_SEARCH_TYPES,
    BUILTIN_SEARCH_UPDATES,
    _norm_branded_classification,
    _norm_search_type,
    _window_overlaps_update,
)

# Google Search Console API scope="generativeAi" availability floor.
AI_DATA_START = "2026-05-18"
_AI_DATA_START_DATE = date(2026, 5, 18)

AI_SCOPE_NOTE = (
    "Google Search Console scope=generativeAi includes branded searches (no query-level brand "
    "filter is available) and returns clicks, impressions, and CTR only (no average position)."
)
AI_SCOPE_NON_BRANDED_NOTE = (
    "Google Search Console scope=generativeAi filtered to NON_BRANDED searches "
    "(excludes branded searches) and returns clicks, impressions, and CTR only (no average position)."
)


def _ai_scope_note(includes_brand_searches: bool) -> str:
    return AI_SCOPE_NOTE if includes_brand_searches else AI_SCOPE_NON_BRANDED_NOTE

DEFAULT_T1_REGEX = (
    r"^/(alternatives(/|$)|vs(/|$)|solutions(/|$)|"
    r"blog/[^/]*(-vs-|alternative|compared)[^/]*$)"
)
_DEFAULT_T1_RE = re.compile(DEFAULT_T1_REGEX, re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_MAX_SAFE_COUNT = 10**15
_MAX_SAFE_POSITION = 10_000.0
_MAX_SCOREBOARD_QUERY_LEN = 500
_MAX_SCOREBOARD_URL_LEN = 2048
_FORBIDDEN_AI_POSITION_KEYS = frozenset(
    {
        "position",
        "position_before",
        "position_after",
        "position_delta",
        "positionbefore",
        "positionafter",
        "positiondelta",
        "avg_position",
        "average_position",
        "averageposition",
        "avgposition",
        "avg_position_before",
        "avg_position_after",
        "average_position_before",
        "average_position_after",
        "pos",
    }
)
_FORBIDDEN_DIMENSION_KEYS = frozenset(
    {
        "page",
        "url",
        "query",
        "top pages",
        "top queries",
        "country",
        "device",
        "date",
        "searchappearance",
    }
)
_WEEK_START_KEYS = ("start_date", "week_start", "start")
_WEEK_END_KEYS = ("end_date", "week_end", "end")


class _AiScopeDataError(ValueError):
    """Internal marker for AI-scoped data validation errors."""


class _InputLengthError(ValueError):
    """Internal marker for oversized query/URL inputs rejected before regex evaluation."""


def _compile_brand_regex(pattern: str | None) -> re.Pattern[str]:
    require(
        isinstance(pattern, str) and bool(pattern.strip()),
        "brand_regex must be a non-empty regex string",
    )
    assert isinstance(pattern, str)
    return gsc._compile_safe_custom_regex(pattern)


def _compile_t1_regex(pattern: str | None) -> re.Pattern[str]:
    if pattern is None:
        return _DEFAULT_T1_RE
    require(
        isinstance(pattern, str) and bool(pattern.strip()),
        "t1_regex must be a non-empty regex string",
    )
    assert isinstance(pattern, str)
    if pattern == DEFAULT_T1_REGEX:
        return _DEFAULT_T1_RE
    return gsc._compile_safe_custom_regex(pattern)


def _parse_iso_date(value: Any, label: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        raise ValueError(f"{label} must be a YYYY-MM-DD date, not datetime")
    if isinstance(value, date):
        return value
    require(isinstance(value, str), f"{label} must be a YYYY-MM-DD string")
    text = value.strip()
    if not text:
        return None
    require(bool(_ISO_DATE_RE.match(text)), f"{label} must be YYYY-MM-DD")
    return date.fromisoformat(text)


def _parse_nonneg_int(val: Any, label: str) -> int:
    if val is None:
        raise ValueError(f"Missing required integer for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, int):
        if val < 0 or val > _MAX_SAFE_COUNT:
            raise ValueError(
                f"{label} must be between 0 and {_MAX_SAFE_COUNT}, got {val!r}"
            )
        return val
    if isinstance(val, float):
        if not math.isfinite(val) or val < 0.0 or val > _MAX_SAFE_COUNT or not val.is_integer():
            raise ValueError(
                f"{label} must be a finite non-negative integer <= {_MAX_SAFE_COUNT}, got {val!r}"
            )
        return int(val)
    if not isinstance(val, str):
        raise ValueError(f"Invalid integer for {label}: {val!r}")
    cleaned = val.strip().replace(",", "")
    if not cleaned:
        raise ValueError(f"Missing required integer for {label}")
    if cleaned.startswith("-"):
        raise ValueError(f"{label} must be >= 0, got {val!r}")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid integer for {label}: {val!r}") from exc
    if not dec.is_finite() or dec < 0 or dec > _MAX_SAFE_COUNT or dec != dec.to_integral_value():
        raise ValueError(
            f"{label} must be a finite non-negative integer <= {_MAX_SAFE_COUNT}, got {val!r}"
        )
    return int(dec)


def _parse_nonneg_float(
    val: Any,
    label: str,
    *,
    max_val: float = _MAX_SAFE_POSITION,
) -> float:
    if val is None:
        raise ValueError(f"Missing required number for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, (int, float)):
        try:
            fval = float(val)
        except OverflowError as exc:
            raise ValueError(
                f"{label} must be a finite number between 0 and {max_val}, got {val!r}"
            ) from exc
        if not math.isfinite(fval) or fval < 0.0 or fval > max_val:
            raise ValueError(
                f"{label} must be a finite number between 0 and {max_val}, got {val!r}"
            )
        return fval
    if not isinstance(val, str):
        raise ValueError(f"Invalid number for {label}: {val!r}")
    cleaned = val.strip().replace(",", "")
    if not cleaned:
        raise ValueError(f"Missing required number for {label}")
    try:
        fval = float(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid number for {label}: {val!r}") from exc
    if not math.isfinite(fval) or fval < 0.0 or fval > max_val:
        raise ValueError(
            f"{label} must be a finite number between 0 and {max_val}, got {val!r}"
        )
    return fval


def _pct(num: int, den: int) -> float:
    return round(100.0 * num / den, 2) if den > 0 else 0.0


def _pct_delta(before: int, after: int) -> float | None:
    if before <= 0:
        return None
    return round(100.0 * (after - before) / before, 1)


def _multiplier(current: int, baseline: int) -> float | None:
    if baseline <= 0:
        return None
    return round(current / baseline, 2)


def _normalize_page_path(raw: str) -> str:
    require(isinstance(raw, str) and raw.strip(), "Page URL or path must be a non-empty string")
    if len(raw) > _MAX_SCOREBOARD_URL_LEN:
        raise _InputLengthError(
            f"Page URL or path exceeds maximum length ({_MAX_SCOREBOARD_URL_LEN} characters)"
        )
    text = raw.strip()
    parsed = urlsplit(text)
    path = parsed.path
    if not path:
        return "/"
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1:
        path = path.rstrip("/")
        if not path:
            return "/"
    return path


def _normalize_page_identity(raw: str) -> tuple[str, str, str]:
    require(isinstance(raw, str) and raw.strip(), "Page URL or path must be a non-empty string")
    text = raw.strip()
    parsed = urlsplit(text)
    host = (parsed.hostname or "").casefold()
    path = _normalize_page_path(text)
    query = parsed.query
    return (host, path, query)


def _normalize_t2_paths(t2_paths: Any) -> list[str]:
    if t2_paths is None:
        return []
    require(
        isinstance(t2_paths, (list, tuple, set)),
        "t2_paths must be a list, tuple, or set of non-empty path strings",
    )
    normalized: set[str] = set()
    for idx, item in enumerate(t2_paths):
        require(
            isinstance(item, str) and bool(item.strip()),
            f"t2_paths[{idx}] must be a non-empty string",
        )
        normalized.add(_normalize_page_path(item))
    return sorted(normalized)


def _check_envelope_error(payload: dict[str, Any], label: str) -> str | None:
    if payload.get("ok") is False:
        err = payload.get("error") or payload.get("message")
        if isinstance(err, str) and err.strip():
            return err.strip()
        if err is not None and err is not False:
            return str(err).strip() or f"{label} returned ok=False"
        return f"{label} returned ok=False"
    raw_err = payload.get("error")
    if raw_err is not None and raw_err is not False:
        if isinstance(raw_err, str):
            if raw_err.strip():
                return raw_err.strip()
        else:
            return str(raw_err).strip() or f"{label} returned error"
    return None


def _check_dimensionless_dict(d: dict[str, Any], label: str) -> None:
    if "keys" in d and d["keys"] is not None:
        keys_val = d["keys"]
        if not isinstance(keys_val, list) or len(keys_val) > 0:
            raise ValueError(
                f"{label} must be dimensionless (property-level without keys), got keys={keys_val!r}"
            )
    for key in d:
        if isinstance(key, str) and key.strip().casefold() in _FORBIDDEN_DIMENSION_KEYS:
            raise ValueError(
                f"{label} must be dimensionless (property-level without '{key}' dimension)"
            )


def _norm_ai_key(key: str) -> str:
    return re.sub(r"[\s\-]+", "_", key.strip().casefold())


def _check_no_ai_position(row: dict[str, Any], label: str) -> None:
    for key in row:
        if isinstance(key, str) and _norm_ai_key(key) in _FORBIDDEN_AI_POSITION_KEYS:
            raise _AiScopeDataError(
                f"{label} contains '{key}'; Google Search Console returns no position metric "
                "for scope=generativeAi, which indicates a connector dropped the scope parameter "
                "and returned overall traffic."
            )


def _extract_gsc_rows(
    payload: Any,
    *,
    label: str,
    ai_scope: bool = False,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Unpack a raw GSC API dict, simplified row list, or error envelope.

    Returns (rows, error_message). Error envelopes return (None, error_message);
    structural corruption (missing rows without responseAggregationType, wrong types)
    raises ValueError (or _AiScopeDataError when ai_scope=True).
    """
    if isinstance(payload, dict):
        env_err = _check_envelope_error(payload, label)
        if env_err is not None:
            return None, env_err
        if ai_scope:
            _check_no_ai_position(payload, label)
        if "rows" in payload:
            raw_rows = payload["rows"]
            if not isinstance(raw_rows, list):
                raise ValueError(f"{label}.rows must be a list")
        else:
            agg = payload.get("responseAggregationType")
            if isinstance(agg, str) and agg.strip():
                return [], None
            raise ValueError(
                f"{label} is missing 'rows' and has no 'responseAggregationType' "
                "(cannot distinguish empty GSC response from malformed payload)"
            )
    elif isinstance(payload, list):
        raw_rows = payload
    else:
        raise ValueError(f"{label} must be a list of rows or a GSC API response dict")

    rows: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_rows):
        if not isinstance(item, dict):
            raise ValueError(f"{label}[{idx}] must be a dict")
        if ai_scope:
            _check_no_ai_position(item, f"{label}[{idx}]")
        rows.append(item)
    return rows, None


def _extract_dimensionless_totals(
    payload: Any,
    *,
    label: str,
    ai_scope: bool = False,
) -> tuple[dict[str, int] | None, str | None]:
    """Parse a dimensionless property-level totals payload (ai_totals or site_totals)."""
    if isinstance(payload, dict):
        env_err = _check_envelope_error(payload, label)
        if env_err is not None:
            return None, env_err
        if ai_scope:
            _check_no_ai_position(payload, label)
        if "rows" in payload or "responseAggregationType" in payload:
            rows, err = _extract_gsc_rows(payload, label=label, ai_scope=ai_scope)
            if err is not None:
                return None, err
            assert rows is not None
            if len(rows) == 0:
                return {"clicks": 0, "impressions": 0}, None
            if len(rows) > 1:
                raise ValueError(
                    f"{label} must be dimensionless (at most 1 property-level row), got {len(rows)} rows"
                )
            row = rows[0]
            _check_dimensionless_dict(row, f"{label}.rows[0]")
            clicks = _parse_nonneg_int(row.get("clicks"), f"{label}.clicks")
            impressions = _parse_nonneg_int(row.get("impressions"), f"{label}.impressions")
            return {"clicks": clicks, "impressions": impressions}, None
        if "clicks" in payload and "impressions" in payload:
            _check_dimensionless_dict(payload, label)
            clicks = _parse_nonneg_int(payload.get("clicks"), f"{label}.clicks")
            impressions = _parse_nonneg_int(payload.get("impressions"), f"{label}.impressions")
            return {"clicks": clicks, "impressions": impressions}, None
        raise ValueError(
            f"{label} is malformed: expected GSC API response (rows / responseAggregationType) "
            "or dimensionless {'clicks', 'impressions'} dict"
        )
    if isinstance(payload, list):
        if len(payload) == 0:
            return {"clicks": 0, "impressions": 0}, None
        if len(payload) > 1:
            raise ValueError(
                f"{label} must be dimensionless (at most 1 property-level row), got {len(payload)} rows"
            )
        row = payload[0]
        if not isinstance(row, dict):
            raise ValueError(f"{label}[0] must be a dict")
        if ai_scope:
            _check_no_ai_position(row, f"{label}[0]")
        _check_dimensionless_dict(row, f"{label}[0]")
        clicks = _parse_nonneg_int(row.get("clicks"), f"{label}[0].clicks")
        impressions = _parse_nonneg_int(row.get("impressions"), f"{label}[0].impressions")
        return {"clicks": clicks, "impressions": impressions}, None
    raise ValueError(f"{label} must be a dict or list")


def _extract_query_text(row: dict[str, Any], label: str) -> str:
    raw = row.get("query") or row.get("Query") or row.get("Top queries")
    if raw is None and isinstance(row.get("keys"), list) and row["keys"]:
        raw = row["keys"][0]
    require(isinstance(raw, str) and raw.strip(), f"{label} missing query string")
    assert isinstance(raw, str)
    if len(raw) > _MAX_SCOREBOARD_QUERY_LEN:
        raise _InputLengthError(
            f"{label} query exceeds maximum length ({_MAX_SCOREBOARD_QUERY_LEN} characters)"
        )
    return raw.strip()


def _extract_page_url(row: dict[str, Any], label: str) -> str:
    raw = row.get("page") or row.get("url") or row.get("Top pages")
    if raw is None and isinstance(row.get("keys"), list) and row["keys"]:
        raw = row["keys"][0]
    require(isinstance(raw, str) and raw.strip(), f"{label} missing page URL or path")
    assert isinstance(raw, str)
    if len(raw) > _MAX_SCOREBOARD_URL_LEN:
        raise _InputLengthError(
            f"{label} page URL exceeds maximum length ({_MAX_SCOREBOARD_URL_LEN} characters)"
        )
    return raw.strip()


def _extract_row_branded_classification(item: dict[str, Any], label: str) -> str | None:
    norm_snake = _norm_branded_classification(
        item.get("branded_classification"), f"{label}.branded_classification"
    )
    norm_camel = _norm_branded_classification(
        item.get("brandedClassification"), f"{label}.brandedClassification"
    )
    if norm_snake is not None and norm_camel is not None and norm_snake != norm_camel:
        raise ValueError(
            f"{label}: branded_classification ({norm_snake!r}) conflicts with "
            f"brandedClassification ({norm_camel!r})"
        )
    return norm_snake if norm_snake is not None else norm_camel


def _extract_optional_search_type(obj: dict[str, Any], label: str = "search_type") -> str | None:
    norm_snake = _norm_search_type(obj.get("search_type"), f"{label}.search_type")
    norm_camel = _norm_search_type(obj.get("searchType"), f"{label}.searchType")
    if norm_snake is not None and norm_camel is not None and norm_snake != norm_camel:
        raise ValueError(
            f"{label}: search_type ({norm_snake!r}) conflicts with "
            f"searchType ({norm_camel!r})"
        )
    return norm_snake if norm_snake is not None else norm_camel


def _matching_search_updates(start_dt: date | None, end_dt: date | None) -> list[dict[str, Any]]:
    if start_dt is None and end_dt is None:
        return []
    hits: list[dict[str, Any]] = []
    for upd in BUILTIN_SEARCH_UPDATES:
        raw_start = upd.get("start_date")
        if not raw_start or upd.get("status") not in ("completed", "rolling"):
            continue
        u_start = date.fromisoformat(raw_start)
        u_end = date.fromisoformat(upd["end_date"]) if upd.get("end_date") else None
        if _window_overlaps_update(start_dt, end_dt, u_start, u_end):
            hits.append(dict(upd))
    return hits


def _rows_have_explicit_branded_classification(rows: Any) -> bool:
    """Return True if rows is a non-empty list/dict of rows where every row specifies branded_classification."""
    if isinstance(rows, dict):
        raw_rows = rows.get("rows")
    elif isinstance(rows, list):
        raw_rows = rows
    else:
        return False
    if not isinstance(raw_rows, list) or len(raw_rows) == 0:
        return False
    for idx, item in enumerate(raw_rows):
        if not isinstance(item, dict):
            return False
        if _extract_row_branded_classification(item, f"queries[{idx}]") is None:
            return False
    return True


def summarize_queries(
    rows: Any,
    brand_regex: str | None = None,
    *,
    top_n: int = 10,
) -> dict[str, Any]:
    """Split GSC query rows into brand vs non-brand metrics and return top non-brand queries."""
    require(
        isinstance(top_n, int) and not isinstance(top_n, bool) and top_n >= 1,
        "top_n must be a positive integer",
    )
    has_explicit_branded = _rows_have_explicit_branded_classification(rows)
    if brand_regex is None and has_explicit_branded:
        brand_re = None
    else:
        brand_re = _compile_brand_regex(brand_regex)
    raw_rows, err = _extract_gsc_rows(rows, label="queries", ai_scope=False)
    if err is not None:
        return {
            "ok": False,
            "status": "data_error",
            "error": err,
            "brand_regex": brand_regex,
            "non_brand_clicks": None,
            "non_brand_impressions": None,
            "non_brand_ctr_pct": None,
            "non_brand_queries_with_clicks": None,
            "top_queries": [],
        }
    assert raw_rows is not None

    brand_clicks = 0
    brand_impressions = 0
    brand_queries = 0
    branded_cls_used = False
    nb_agg: dict[str, dict[str, Any]] = {}

    for idx, item in enumerate(raw_rows):
        q = _extract_query_text(item, f"queries[{idx}]")
        clicks = _parse_nonneg_int(item.get("clicks"), f"queries[{idx}].clicks")
        impressions = _parse_nonneg_int(item.get("impressions"), f"queries[{idx}].impressions")
        pos_val = item.get("position")
        pos = (
            _parse_nonneg_float(pos_val, f"queries[{idx}].position")
            if pos_val is not None
            else None
        )
        row_branded = _extract_row_branded_classification(item, f"queries[{idx}]")
        if row_branded is not None:
            branded_cls_used = True
            is_branded = row_branded == "BRANDED"
        else:
            is_branded = bool(brand_re is not None and brand_re.search(q))

        if is_branded:
            brand_clicks += clicks
            brand_impressions += impressions
            brand_queries += 1
            continue

        key = q.casefold()
        entry = nb_agg.get(key)
        if entry is None:
            nb_agg[key] = {
                "query": q,
                "clicks": clicks,
                "impressions": impressions,
                "pos_weighted_sum": (pos * impressions) if (pos is not None and impressions > 0) else 0.0,
                "pos_weight": impressions if (pos is not None and impressions > 0) else 0,
                "pos_fallback": pos,
            }
        else:
            entry["clicks"] += clicks
            entry["impressions"] += impressions
            if pos is not None and impressions > 0:
                entry["pos_weighted_sum"] += pos * impressions
                entry["pos_weight"] += impressions
            elif pos is not None and entry["pos_fallback"] is None:
                entry["pos_fallback"] = pos

    nb_rows: list[dict[str, Any]] = []
    for entry in nb_agg.values():
        c = entry["clicks"]
        impr = entry["impressions"]
        if entry["pos_weight"] > 0:
            avg_pos: float | None = round(entry["pos_weighted_sum"] / entry["pos_weight"], 2)
        elif entry["pos_fallback"] is not None:
            avg_pos = round(entry["pos_fallback"], 2)
        else:
            avg_pos = None
        nb_rows.append(
            {
                "query": entry["query"],
                "clicks": c,
                "impressions": impr,
                "ctr_pct": _pct(c, impr),
                "position": avg_pos,
            }
        )

    nb_rows.sort(key=lambda r: (-r["clicks"], -r["impressions"], r["query"].casefold()))
    nb_clicks = sum(r["clicks"] for r in nb_rows)
    nb_impressions = sum(r["impressions"] for r in nb_rows)
    nb_qwc = sum(1 for r in nb_rows if r["clicks"] > 0)

    out_summary: dict[str, Any] = {
        "ok": True,
        "status": "ok",
        "brand_regex": brand_regex,
        "total_queries": brand_queries + len(nb_rows),
        "brand_queries": brand_queries,
        "brand_clicks": brand_clicks,
        "brand_impressions": brand_impressions,
        "non_brand_queries": len(nb_rows),
        "non_brand_clicks": nb_clicks,
        "non_brand_impressions": nb_impressions,
        "non_brand_ctr_pct": _pct(nb_clicks, nb_impressions),
        "non_brand_queries_with_clicks": nb_qwc,
        "top_queries": nb_rows[:top_n],
    }
    if branded_cls_used:
        out_summary["branded_classification_used"] = True
    return out_summary


def _resolve_week_dates(raw_week: dict[str, Any], idx: int) -> tuple[date | None, date | None]:
    starts: list[tuple[str, date]] = []
    for key in _WEEK_START_KEYS:
        if key in raw_week and raw_week[key] is not None:
            dt = _parse_iso_date(raw_week[key], f"weeks[{idx}].{key}")
            if dt is not None:
                starts.append((key, dt))
    if len(starts) > 1:
        first_k, first_d = starts[0]
        for k, d in starts[1:]:
            if d != first_d:
                raise ValueError(
                    f"weeks[{idx}] has conflicting start dates: {first_k}={first_d.isoformat()} "
                    f"vs {k}={d.isoformat()}"
                )
    start_dt = starts[0][1] if starts else None

    ends: list[tuple[str, date]] = []
    for key in _WEEK_END_KEYS:
        if key in raw_week and raw_week[key] is not None:
            dt = _parse_iso_date(raw_week[key], f"weeks[{idx}].{key}")
            if dt is not None:
                ends.append((key, dt))
    if len(ends) > 1:
        first_k, first_d = ends[0]
        for k, d in ends[1:]:
            if d != first_d:
                raise ValueError(
                    f"weeks[{idx}] has conflicting end dates: {first_k}={first_d.isoformat()} "
                    f"vs {k}={d.isoformat()}"
                )
    end_dt = ends[0][1] if ends else None

    if start_dt is not None and end_dt is None:
        try:
            end_dt = start_dt + timedelta(days=6)
        except OverflowError as exc:
            raise ValueError(
                f"weeks[{idx}] start_date {start_dt.isoformat()} overflows 7-day week end"
            ) from exc

    if start_dt is not None and end_dt is not None:
        require(start_dt <= end_dt, f"weeks[{idx}].start_date must be <= end_date")
    return start_dt, end_dt


def _sort_weeks_chronologically(
    weeks: list[dict[str, Any]],
) -> list[tuple[int, dict[str, Any], date | None, date | None]]:
    prepared: list[tuple[int, dict[str, Any], date | None, date | None]] = []
    for idx, raw_week in enumerate(weeks):
        require(isinstance(raw_week, dict), f"weeks[{idx}] must be a dict")
        start_dt, end_dt = _resolve_week_dates(raw_week, idx)
        prepared.append((idx, raw_week, start_dt, end_dt))
    prepared.sort(
        key=lambda item: (
            0 if (item[2] is not None or item[3] is not None) else 1,
            item[2] if item[2] is not None else (item[3] if item[3] is not None else date.max),
            item[3] if item[3] is not None else date.max,
            item[0],
        )
    )
    return prepared


def _resolve_week_ai_inputs(week: dict[str, Any]) -> tuple[Any, Any, bool, str | None]:
    """Resolve (ai_totals_raw, ai_pages_raw, has_any_ai, error) from week keys."""
    if week.get("ai_ok") is False:
        err = week.get("ai_error") or "ai_ok is False"
        return None, None, True, str(err).strip() or "ai_ok is False"
    raw_ai_err = week.get("ai_error")
    if raw_ai_err is not None and raw_ai_err is not False:
        if isinstance(raw_ai_err, str):
            if raw_ai_err.strip():
                return None, None, True, raw_ai_err.strip()
        else:
            return None, None, True, str(raw_ai_err).strip() or "ai_error"

    ai_totals = week.get("ai_totals")
    row_sources = [
        (key, week[key])
        for key in ("ai_pages", "ai_queries", "ai_response")
        if key in week and week[key] is not None
    ]
    if len(row_sources) > 1:
        names = ", ".join(k for k, _ in row_sources)
        return (
            ai_totals,
            None,
            True,
            f"Conflicting simultaneous AI row inputs: {names}; supply only one AI row source.",
        )
    ai_pages = row_sources[0][1] if row_sources else None
    ai_alias = week.get("ai")
    has_any = (
        ("ai_totals" in week and ai_totals is not None)
        or (len(row_sources) > 0)
        or ("ai" in week and ai_alias is not None)
    )
    if ai_alias is None:
        return ai_totals, ai_pages, has_any, None

    if isinstance(ai_alias, dict):
        env_err = _check_envelope_error(ai_alias, "ai")
        if env_err is not None:
            return ai_totals, ai_pages, True, env_err
        # Check for leaked position directly on alias dict before unpacking
        try:
            _check_no_ai_position(ai_alias, "ai")
        except _AiScopeDataError as exc:
            return ai_totals, ai_pages, True, str(exc)
        if "totals" in ai_alias or "pages" in ai_alias:
            if ai_totals is not None and ai_alias.get("totals") is not None:
                return ai_totals, ai_pages, True, "Conflicting AI inputs: both 'ai_totals' and 'ai.totals' provided"
            if ai_pages is not None and ai_alias.get("pages") is not None:
                return ai_totals, ai_pages, True, "Conflicting AI inputs: both 'ai_pages' and 'ai.pages' provided"
            if ai_totals is None and ai_alias.get("totals") is not None:
                ai_totals = ai_alias.get("totals")
            if ai_pages is None and ai_alias.get("pages") is not None:
                ai_pages = ai_alias.get("pages")
            if ai_totals is None and ai_pages is None:
                return None, None, True, "AI payload contains neither totals nor pages"
            return ai_totals, ai_pages, True, None
        if "clicks" in ai_alias and "impressions" in ai_alias and "page" not in ai_alias and "url" not in ai_alias:
            if ai_totals is not None:
                return ai_totals, ai_pages, True, "Conflicting AI inputs: both 'ai_totals' and 'ai' totals provided"
            ai_totals = ai_alias
            return ai_totals, ai_pages, True, None
        # Raw GSC response or malformed dict under `ai`
        if ai_pages is not None:
            return ai_totals, ai_pages, True, "Conflicting simultaneous AI row inputs: 'ai_pages' and 'ai'"
        ai_pages = ai_alias
        return ai_totals, ai_pages, True, None

    if ai_pages is not None:
        return ai_totals, ai_pages, True, "Conflicting simultaneous AI row inputs: 'ai_pages' and 'ai'"
    ai_pages = ai_alias
    return ai_totals, ai_pages, True, None


def _evaluate_week_ai_search(
    week: dict[str, Any],
    *,
    week_label: str,
    start_dt: date | None,
    end_dt: date | None,
    branded_classification: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Evaluate per-week scope=generativeAi metrics with zero silent zeroes."""
    includes_brand = branded_classification != "NON_BRANDED"
    base_meta: dict[str, Any] = {
        "includes_brand_searches": includes_brand,
        "note": _ai_scope_note(includes_brand),
        "ai_data_start": AI_DATA_START,
    }
    if branded_classification is not None:
        base_meta["branded_classification"] = branded_classification

    ai_totals_raw, ai_pages_raw, has_any_ai, alias_err = _resolve_week_ai_inputs(week)
    site_totals_raw = week.get("site_totals")

    def _error_block(msg: str, *, partial: bool = False) -> tuple[dict[str, Any], str]:
        return (
            {
                **base_meta,
                "status": "data_error",
                "error": msg,
                "partial_window": partial,
                "totals_basis": None,
                "clicks": None,
                "impressions": None,
                "ctr_pct": None,
                "ai_share_of_site_impressions_pct": None,
                "share_status": "data_error",
            },
            msg,
        )

    raw_partial = week.get("partial_window")
    if raw_partial is not None and not isinstance(raw_partial, bool):
        return _error_block("partial_window must be a boolean", partial=False)
    explicit_partial = raw_partial is True

    is_pre_start = (
        (end_dt is not None and end_dt < _AI_DATA_START_DATE)
        or (end_dt is None and start_dt is not None and start_dt < _AI_DATA_START_DATE)
    )
    straddles_ai_start = bool(
        start_dt is not None
        and end_dt is not None
        and start_dt < _AI_DATA_START_DATE <= end_dt
    )
    is_short_week = bool(
        start_dt is not None
        and end_dt is not None
        and (end_dt - start_dt).days + 1 < 7
    )
    partial_window = bool(explicit_partial or straddles_ai_start or is_short_week)

    if alias_err is not None:
        return _error_block(alias_err, partial=partial_window)

    # Propagate explicit site_totals error envelopes even if ai_totals is absent.
    if isinstance(site_totals_raw, dict):
        site_env_err = _check_envelope_error(site_totals_raw, f"{week_label}.site_totals")
        if site_env_err is not None:
            return _error_block(f"site_totals error: {site_env_err}", partial=partial_window)

    # Even on pre-start windows, validate explicitly supplied AI payloads so position-leaks / ok:False surface.
    if is_pre_start:
        if has_any_ai:
            try:
                if ai_totals_raw is not None:
                    _, t_err = _extract_dimensionless_totals(
                        ai_totals_raw, label=f"{week_label}.ai_totals", ai_scope=True
                    )
                    if t_err is not None:
                        return _error_block(t_err, partial=False)
                if ai_pages_raw is not None:
                    _, p_err = _extract_gsc_rows(
                        ai_pages_raw, label=f"{week_label}.ai_pages", ai_scope=True
                    )
                    if p_err is not None:
                        return _error_block(p_err, partial=False)
            except ValueError as exc:
                return _error_block(str(exc), partial=False)
        return (
            {
                **base_meta,
                "status": "not_available",
                "reason": f"Week ends before Google scope=generativeAi availability ({AI_DATA_START}).",
                "partial_window": False,
                "totals_basis": None,
                "clicks": None,
                "impressions": None,
                "ctr_pct": None,
                "ai_share_of_site_impressions_pct": None,
                "share_status": "not_available",
            },
            None,
        )

    if not has_any_ai:
        return (
            {
                **base_meta,
                "status": "not_provided",
                "partial_window": partial_window,
                "totals_basis": None,
                "clicks": None,
                "impressions": None,
                "ctr_pct": None,
                "ai_share_of_site_impressions_pct": None,
                "share_status": "not_provided",
            },
            None,
        )

    # Validate ai_pages if provided (even when ai_totals is also provided, to catch position-leaks or errors).
    parsed_ai_pages: list[dict[str, Any]] | None = None
    if ai_pages_raw is not None:
        try:
            raw_ai_pages, p_err = _extract_gsc_rows(
                ai_pages_raw, label=f"{week_label}.ai_pages", ai_scope=True
            )
            if p_err is not None:
                return _error_block(p_err, partial=partial_window)
            assert raw_ai_pages is not None
            parsed_ai_pages = []
            for idx, r in enumerate(raw_ai_pages):
                clicks = _parse_nonneg_int(r.get("clicks"), f"{week_label}.ai_pages[{idx}].clicks")
                impressions = _parse_nonneg_int(
                    r.get("impressions"), f"{week_label}.ai_pages[{idx}].impressions"
                )
                parsed_ai_pages.append({"clicks": clicks, "impressions": impressions})
        except ValueError as exc:
            return _error_block(str(exc), partial=partial_window)

    def _partial_note() -> str | None:
        if not partial_window:
            return None
        if straddles_ai_start and end_dt is not None:
            return (
                f"Week starts before {AI_DATA_START}; AI search data only covers "
                f"{AI_DATA_START}..{end_dt.isoformat()} and is excluded from trend endpoints."
            )
        return "Partial or short (<7d) reporting window; excluded from full-week AI search trend."

    # Path A: dimensionless property-level ai_totals provided.
    if ai_totals_raw is not None:
        try:
            ai_tot, t_err = _extract_dimensionless_totals(
                ai_totals_raw, label=f"{week_label}.ai_totals", ai_scope=True
            )
            if t_err is not None:
                return _error_block(t_err, partial=partial_window)
            assert ai_tot is not None
        except ValueError as exc:
            return _error_block(str(exc), partial=partial_window)

        ai_clicks = ai_tot["clicks"]
        ai_impr = ai_tot["impressions"]
        share_pct: float | None = None
        share_status = "needs site_totals"

        if site_totals_raw is not None:
            try:
                site_tot, s_err = _extract_dimensionless_totals(
                    site_totals_raw, label=f"{week_label}.site_totals", ai_scope=False
                )
                if s_err is not None:
                    return _error_block(f"site_totals error: {s_err}", partial=partial_window)
                assert site_tot is not None
            except ValueError as exc:
                return _error_block(f"site_totals error: {exc}", partial=partial_window)
            site_impr = site_tot["impressions"]
            site_clicks = site_tot["clicks"]
            if ai_impr > site_impr:
                return _error_block(
                    f"AI impressions ({ai_impr}) exceed site_totals impressions ({site_impr}); "
                    "check that ai_totals and site_totals cover the same property and date range.",
                    partial=partial_window,
                )
            if ai_clicks > site_clicks:
                return _error_block(
                    f"AI clicks ({ai_clicks}) exceed site_totals clicks ({site_clicks}); "
                    "check that ai_totals and site_totals cover the same property and date range.",
                    partial=partial_window,
                )
            if site_impr > 0:
                share_pct = round(100.0 * ai_impr / site_impr, 2)
                share_status = "ok"
            else:
                share_pct = None
                share_status = "zero_site_impressions"

        block: dict[str, Any] = {
            **base_meta,
            "status": "ok",
            "partial_window": partial_window,
            "totals_basis": "ai_totals",
            "clicks": ai_clicks,
            "impressions": ai_impr,
            "ctr_pct": _pct(ai_clicks, ai_impr),
            "ai_share_of_site_impressions_pct": share_pct,
            "share_status": share_status,
        }
        p_note = _partial_note()
        if p_note is not None:
            block["partial_window_note"] = p_note
        return block, None

    # Path B: fallback to page_rows when ai_totals is absent.
    if parsed_ai_pages is None:
        return _error_block("AI payload contains neither totals nor pages", partial=partial_window)
    page_clicks = sum(r["clicks"] for r in parsed_ai_pages)
    page_impr = sum(r["impressions"] for r in parsed_ai_pages)
    block = {
        **base_meta,
        "status": "ok",
        "partial_window": partial_window,
        "totals_basis": "page_rows",
        "clicks": page_clicks,
        "impressions": page_impr,
        "ctr_pct": _pct(page_clicks, page_impr),
        "ai_share_of_site_impressions_pct": None,
        "share_status": "needs ai_totals",
    }
    p_note = _partial_note()
    if p_note is not None:
        block["partial_window_note"] = p_note
    return block, None


def _weeks_use_explicit_branded_classification(weeks: list[dict[str, Any]]) -> bool:
    if not isinstance(weeks, list) or not weeks:
        return False
    saw_queries = False
    for w in weeks:
        if not isinstance(w, dict):
            return False
        if "queries" in w and w["queries"] is not None:
            saw_queries = True
            if not _rows_have_explicit_branded_classification(w["queries"]):
                return False
    return saw_queries


def compute_linear_curve(
    weeks: list[dict[str, Any]],
    brand_regex: str | None = None,
    *,
    top_n: int = 10,
    search_type: str | None = None,
    branded_classification: str | None = None,
) -> dict[str, Any]:
    """Compute multi-week non-brand SEO linear growth curve and per-week scope=generativeAi metrics."""
    require(isinstance(weeks, list) and len(weeks) > 0, "weeks must be a non-empty list")
    require(
        isinstance(top_n, int) and not isinstance(top_n, bool) and top_n >= 1,
        "top_n must be a positive integer",
    )
    norm_search_type = _norm_search_type(search_type)
    norm_branded_cls = _norm_branded_classification(branded_classification)
    # Compile/validate brand_regex upfront unless every week supplies native GSC branded_classification.
    if not (brand_regex is None and _weeks_use_explicit_branded_classification(weeks)):
        _compile_brand_regex(brand_regex)
    sorted_weeks = _sort_weeks_chronologically(weeks)

    week_entries: list[dict[str, Any]] = []
    non_brand_errors: list[dict[str, str]] = []
    ai_errors: list[dict[str, str]] = []

    baseline_nb: dict[str, Any] | None = None
    prev_nb: dict[str, Any] | None = None
    prev_nb_start: date | None = None
    prev_nb_partial: bool = False
    latest_nb: dict[str, Any] | None = None

    for pos_idx, (orig_idx, raw_week, start_dt, end_dt) in enumerate(sorted_weeks):
        raw_label = raw_week.get("week") or raw_week.get("label")
        if isinstance(raw_label, str) and raw_label.strip():
            week_label = raw_label.strip()
        elif start_dt and end_dt:
            week_label = f"{start_dt.isoformat()}..{end_dt.isoformat()}"
        elif start_dt:
            week_label = start_dt.isoformat()
        else:
            week_label = f"week-{orig_idx + 1}"

        # Evaluate non-brand queries (if provided)
        if "queries" in raw_week and raw_week["queries"] is not None:
            q_summary = summarize_queries(
                raw_week["queries"],
                brand_regex=brand_regex,
                top_n=top_n,
            )
        else:
            q_summary = {
                "ok": False,
                "status": "data_error",
                "error": f"{week_label} missing queries payload",
                "non_brand_clicks": None,
                "non_brand_impressions": None,
                "non_brand_ctr_pct": None,
                "non_brand_queries_with_clicks": None,
                "top_queries": [],
            }

        week_search_type = _extract_optional_search_type(raw_week, f"{week_label}.search_type") or norm_search_type
        week_branded = _extract_row_branded_classification(raw_week, week_label)
        eff_week_branded = week_branded or norm_branded_cls

        ai_block, ai_err = _evaluate_week_ai_search(
            raw_week,
            week_label=week_label,
            start_dt=start_dt,
            end_dt=end_dt,
            branded_classification=eff_week_branded,
        )
        if ai_err is not None:
            ai_errors.append({"week": week_label, "error": ai_err})

        cur_nb_partial = bool(
            (raw_week.get("partial_window") is True)
            or (start_dt is not None and end_dt is not None and (end_dt - start_dt).days + 1 < 7)
        )

        overlapping_updates = _matching_search_updates(start_dt, end_dt)

        entry: dict[str, Any] = {
            "week": week_label,
            "start_date": start_dt.isoformat() if start_dt else None,
            "end_date": end_dt.isoformat() if end_dt else None,
            "status": q_summary["status"],
            "non_brand_clicks": q_summary["non_brand_clicks"],
            "non_brand_impressions": q_summary["non_brand_impressions"],
            "non_brand_ctr_pct": q_summary["non_brand_ctr_pct"],
            "non_brand_queries_with_clicks": q_summary["non_brand_queries_with_clicks"],
            "brand_clicks": q_summary.get("brand_clicks"),
            "brand_impressions": q_summary.get("brand_impressions"),
            "clicks_wow_delta": None,
            "clicks_wow_pct": None,
            "impressions_wow_delta": None,
            "impressions_wow_pct": None,
            "queries_with_clicks_wow_delta": None,
            "clicks_multiplier_vs_baseline": None,
            "impressions_multiplier_vs_baseline": None,
            "queries_multiplier_vs_baseline": None,
            "top_queries": q_summary["top_queries"],
            "ai_search": ai_block,
        }
        if week_search_type is not None:
            entry["search_type"] = week_search_type
        if week_branded is not None:
            entry["branded_classification"] = week_branded
        if overlapping_updates:
            entry["overlapping_search_updates"] = [u["id"] for u in overlapping_updates]

        if not q_summary["ok"]:
            entry["error"] = q_summary["error"]
            non_brand_errors.append({"week": week_label, "error": q_summary["error"]})
            prev_nb = None
            prev_nb_start = None
            prev_nb_partial = False
        else:
            if baseline_nb is None:
                baseline_nb = entry
            consecutive_comparable = (
                prev_nb is not None
                and not cur_nb_partial
                and not prev_nb_partial
                and (
                    (start_dt is None and prev_nb_start is None)
                    or (
                        start_dt is not None
                        and prev_nb_start is not None
                        and (start_dt - prev_nb_start).days == 7
                    )
                )
            )
            if consecutive_comparable and prev_nb is not None:
                entry["clicks_wow_delta"] = entry["non_brand_clicks"] - prev_nb["non_brand_clicks"]
                entry["clicks_wow_pct"] = _pct_delta(
                    prev_nb["non_brand_clicks"], entry["non_brand_clicks"]
                )
                entry["impressions_wow_delta"] = (
                    entry["non_brand_impressions"] - prev_nb["non_brand_impressions"]
                )
                entry["impressions_wow_pct"] = _pct_delta(
                    prev_nb["non_brand_impressions"], entry["non_brand_impressions"]
                )
                entry["queries_with_clicks_wow_delta"] = (
                    entry["non_brand_queries_with_clicks"]
                    - prev_nb["non_brand_queries_with_clicks"]
                )
            entry["clicks_multiplier_vs_baseline"] = _multiplier(
                entry["non_brand_clicks"], baseline_nb["non_brand_clicks"]
            )
            entry["impressions_multiplier_vs_baseline"] = _multiplier(
                entry["non_brand_impressions"], baseline_nb["non_brand_impressions"]
            )
            entry["queries_multiplier_vs_baseline"] = _multiplier(
                entry["non_brand_queries_with_clicks"],
                baseline_nb["non_brand_queries_with_clicks"],
            )
            prev_nb = entry
            prev_nb_start = start_dt
            prev_nb_partial = cur_nb_partial
            latest_nb = entry

        week_entries.append(entry)

    # Build AI search trend strictly from full (non-partial), valid ("ok") weeks.
    excluded_partial = [
        w["week"] for w in week_entries if w["ai_search"].get("partial_window") is True
    ]
    eligible_ai_indexed = [
        (idx, w)
        for idx, w in enumerate(week_entries)
        if w["ai_search"]["status"] == "ok" and not w["ai_search"].get("partial_window")
    ]
    eligible_ai = [w for _, w in eligible_ai_indexed]
    latest_week_idx = len(week_entries) - 1
    latest_week = week_entries[-1]

    if latest_week["ai_search"]["status"] == "data_error":
        trend_stale = True
        stale_reason: str | None = (
            f"Latest week ({latest_week['week']}) AI search data failed: "
            f"{latest_week['ai_search'].get('error', 'data_error')}"
        )
    elif eligible_ai_indexed and eligible_ai_indexed[-1][0] < latest_week_idx:
        trend_stale = True
        latest_ai_week = eligible_ai_indexed[-1][1]["week"]
        stale_reason = (
            f"Latest eligible AI observation ({latest_ai_week}) predates latest week "
            f"({latest_week['week']}, AI status={latest_week['ai_search']['status']})."
        )
    else:
        trend_stale = False
        stale_reason = None

    if norm_branded_cls is not None:
        trend_includes_brand = norm_branded_cls != "NON_BRANDED"
    elif eligible_ai:
        trend_includes_brand = any(w["ai_search"].get("includes_brand_searches", True) for w in eligible_ai)
    elif week_entries:
        trend_includes_brand = any(w["ai_search"].get("includes_brand_searches", True) for w in week_entries)
    else:
        trend_includes_brand = True

    bases = {w["ai_search"]["totals_basis"] for w in eligible_ai}
    if len(eligible_ai) >= 2 and len(bases) == 1:
        first_ai = eligible_ai[0]
        last_ai = eligible_ai[-1]
        fa = first_ai["ai_search"]
        la = last_ai["ai_search"]
        basis_summary = next(iter(bases))
        share_start = fa["ai_share_of_site_impressions_pct"]
        share_end = la["ai_share_of_site_impressions_pct"]
        share_delta = (
            round(share_end - share_start, 2)
            if (share_start is not None and share_end is not None)
            else None
        )
        ai_search_trend: dict[str, Any] = {
            "status": "ok",
            "stale": trend_stale,
            "stale_reason": stale_reason,
            "includes_brand_searches": trend_includes_brand,
            "note": _ai_scope_note(trend_includes_brand),
            "totals_basis": basis_summary,
            "start_week": first_ai["week"],
            "end_week": last_ai["week"],
            "eligible_weeks": len(eligible_ai),
            "excluded_partial_weeks": excluded_partial,
            "clicks_start": fa["clicks"],
            "clicks_end": la["clicks"],
            "clicks_delta": la["clicks"] - fa["clicks"],
            "clicks_delta_pct": _pct_delta(fa["clicks"], la["clicks"]),
            "impressions_start": fa["impressions"],
            "impressions_end": la["impressions"],
            "impressions_delta": la["impressions"] - fa["impressions"],
            "impressions_delta_pct": _pct_delta(fa["impressions"], la["impressions"]),
            "ai_share_start_pct": share_start,
            "ai_share_end_pct": share_end,
            "ai_share_delta_pp": share_delta,
        }
    else:
        mixed_bases = len(eligible_ai) >= 2 and len(bases) > 1
        ai_search_trend = {
            "status": "insufficient_data",
            "stale": trend_stale,
            "stale_reason": stale_reason,
            "includes_brand_searches": trend_includes_brand,
            "note": _ai_scope_note(trend_includes_brand),
            "totals_basis": (
                "mixed"
                if mixed_bases
                else (eligible_ai[0]["ai_search"]["totals_basis"] if len(eligible_ai) == 1 else None)
            ),
            "start_week": eligible_ai[0]["week"] if len(eligible_ai) == 1 else None,
            "end_week": eligible_ai[0]["week"] if len(eligible_ai) == 1 else None,
            "eligible_weeks": len(eligible_ai),
            "excluded_partial_weeks": excluded_partial,
            "clicks_start": None,
            "clicks_end": None,
            "clicks_delta": None,
            "clicks_delta_pct": None,
            "impressions_start": None,
            "impressions_end": None,
            "impressions_delta": None,
            "impressions_delta_pct": None,
            "ai_share_start_pct": None,
            "ai_share_end_pct": None,
            "ai_share_delta_pp": None,
        }
        if mixed_bases:
            ai_search_trend["reason"] = (
                "Eligible AI weeks mix incompatible measurement bases "
                f"({', '.join(sorted(str(b) for b in bases))}); cannot compute a comparable trend."
            )

    valid_nb_count = sum(1 for w in week_entries if w["status"] == "ok")
    curve_out: dict[str, Any] = {
        "ok": len(non_brand_errors) == 0,
        "brand_regex": brand_regex,
        "weeks_analyzed": len(week_entries),
        "valid_non_brand_weeks": valid_nb_count,
        "baseline_week": baseline_nb["week"] if baseline_nb else None,
        "latest_week": latest_nb["week"] if latest_nb else None,
        "clicks_multiplier": (
            _multiplier(latest_nb["non_brand_clicks"], baseline_nb["non_brand_clicks"])
            if (baseline_nb and latest_nb)
            else None
        ),
        "impressions_multiplier": (
            _multiplier(latest_nb["non_brand_impressions"], baseline_nb["non_brand_impressions"])
            if (baseline_nb and latest_nb)
            else None
        ),
        "queries_with_clicks_multiplier": (
            _multiplier(
                latest_nb["non_brand_queries_with_clicks"],
                baseline_nb["non_brand_queries_with_clicks"],
            )
            if (baseline_nb and latest_nb)
            else None
        ),
        "non_brand_errors": non_brand_errors,
        "ai_errors": ai_errors,
        "ai_search_trend": ai_search_trend,
        "weeks": week_entries,
    }
    if norm_search_type is not None:
        curve_out["search_type"] = norm_search_type
    return curve_out


def _aggregate_page_rows(
    raw_rows: list[dict[str, Any]],
    *,
    label: str,
    include_position: bool,
) -> list[dict[str, Any]]:
    agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for idx, row in enumerate(raw_rows):
        url = _extract_page_url(row, f"{label}[{idx}]")
        page_key = _normalize_page_identity(url)
        norm_path = page_key[1]
        clicks = _parse_nonneg_int(row.get("clicks"), f"{label}[{idx}].clicks")
        impressions = _parse_nonneg_int(row.get("impressions"), f"{label}[{idx}].impressions")
        pos: float | None = None
        if include_position and row.get("position") is not None:
            pos = _parse_nonneg_float(row.get("position"), f"{label}[{idx}].position")

        existing = agg.get(page_key)
        if existing is None:
            agg[page_key] = {
                "path": norm_path,
                "url": url,
                "clicks": clicks,
                "impressions": impressions,
                "pos_weighted_sum": (pos * impressions) if (pos is not None and impressions > 0) else 0.0,
                "pos_weight": impressions if (pos is not None and impressions > 0) else 0,
                "pos_fallback": pos,
            }
        else:
            existing["clicks"] += clicks
            existing["impressions"] += impressions
            if pos is not None and impressions > 0:
                existing["pos_weighted_sum"] += pos * impressions
                existing["pos_weight"] += impressions
            elif pos is not None and existing["pos_fallback"] is None:
                existing["pos_fallback"] = pos

    out: list[dict[str, Any]] = []
    for entry in agg.values():
        c = entry["clicks"]
        impr = entry["impressions"]
        item: dict[str, Any] = {
            "path": entry["path"],
            "url": entry["url"],
            "clicks": c,
            "impressions": impr,
            "ctr_pct": _pct(c, impr),
        }
        if include_position:
            if entry["pos_weight"] > 0:
                item["position"] = round(entry["pos_weighted_sum"] / entry["pos_weight"], 2)
            elif entry["pos_fallback"] is not None:
                item["position"] = round(entry["pos_fallback"], 2)
            else:
                item["position"] = None
        out.append(item)
    out.sort(key=lambda r: (-r["clicks"], -r["impressions"], r["path"], r["url"]))
    return out


def _summarize_track_bucket(pages: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    clicks = sum(p["clicks"] for p in pages)
    impressions = sum(p["impressions"] for p in pages)
    return {
        "pages_count": len(pages),
        "clicks": clicks,
        "impressions": impressions,
        "ctr_pct": _pct(clicks, impressions),
        **extra,
        "pages": pages,
    }


def classify_pages(
    pages: Any,
    *,
    t1_regex: str | None = None,
    t2_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    striking_min_pos: float = 4.0,
    striking_max_pos: float = 15.0,
) -> dict[str, Any]:
    """Classify overall GSC page rows into the 4 SEO tracks (T1, T2, T3, T4 striking distance)."""
    min_pos = _parse_nonneg_float(striking_min_pos, "striking_min_pos")
    max_pos = _parse_nonneg_float(striking_max_pos, "striking_max_pos")
    require(min_pos <= max_pos, "striking_min_pos must be <= striking_max_pos")
    t1_re = _compile_t1_regex(t1_regex)
    t2_list = _normalize_t2_paths(t2_paths)
    t2_set = set(t2_list)
    raw_rows, err = _extract_gsc_rows(pages, label="pages", ai_scope=False)
    if err is not None:
        return {
            "ok": False,
            "status": "data_error",
            "error": err,
            "t1_regex": t1_regex if t1_regex is not None else DEFAULT_T1_REGEX,
            "t2_paths": t2_list,
        }
    assert raw_rows is not None
    norm_pages = _aggregate_page_rows(raw_rows, label="pages", include_position=True)

    t1: list[dict[str, Any]] = []
    t2: list[dict[str, Any]] = []
    t3: list[dict[str, Any]] = []
    t4: list[dict[str, Any]] = []

    for p in norm_pages:
        path = p["path"]
        pos = p.get("position")
        if t1_re.search(path):
            t1.append(p)
        elif path in t2_set:
            t2.append(p)
        elif (
            path != "/"
            and pos is not None
            and min_pos <= pos <= max_pos
        ):
            t4.append(p)
        else:
            t3.append(p)

    return {
        "ok": True,
        "status": "ok",
        "total_pages": len(norm_pages),
        "t1_regex": t1_regex if t1_regex is not None else DEFAULT_T1_REGEX,
        "t2_paths": sorted(t2_set),
        "track_1": _summarize_track_bucket(t1, name="category_competitor"),
        "track_2": _summarize_track_bucket(t2, name="core_product"),
        "track_3": _summarize_track_bucket(t3, name="other_editorial"),
        "track_4": _summarize_track_bucket(
            t4,
            name="striking_distance",
            status="ok",
            position_range=[min_pos, max_pos],
        ),
    }


def classify_ai_pages(
    ai_pages: Any,
    *,
    overall_pages: Any = None,
    t1_regex: str | None = None,
    t2_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    striking_min_pos: float = 4.0,
    striking_max_pos: float = 15.0,
    branded_classification: str | None = None,
) -> dict[str, Any]:
    """Classify scope=generativeAi page rows into 4 tracks, joining overall_pages for Track 4."""
    min_pos = _parse_nonneg_float(striking_min_pos, "striking_min_pos")
    max_pos = _parse_nonneg_float(striking_max_pos, "striking_max_pos")
    require(min_pos <= max_pos, "striking_min_pos must be <= striking_max_pos")
    t1_re = _compile_t1_regex(t1_regex)
    t2_list = _normalize_t2_paths(t2_paths)
    t2_set = set(t2_list)
    norm_branded_cls = _norm_branded_classification(branded_classification)
    includes_brand = norm_branded_cls != "NON_BRANDED"
    scope_note = _ai_scope_note(includes_brand)

    try:
        raw_ai_rows, err = _extract_gsc_rows(ai_pages, label="ai_pages", ai_scope=True)
        if err is not None:
            return {
                "ok": False,
                "status": "data_error",
                "error": err,
                "includes_brand_searches": includes_brand,
                "note": scope_note,
            }
        assert raw_ai_rows is not None
        norm_ai = _aggregate_page_rows(raw_ai_rows, label="ai_pages", include_position=False)
    except _InputLengthError:
        raise
    except ValueError as exc:
        return {
            "ok": False,
            "status": "data_error",
            "error": str(exc),
            "includes_brand_searches": includes_brand,
            "note": scope_note,
        }

    overall_pos_map: dict[tuple[str, str, str], float] | None = None
    overall_err: str | None = None
    if overall_pages is not None:
        raw_overall, o_err = _extract_gsc_rows(
            overall_pages, label="overall_pages", ai_scope=False
        )
        if o_err is not None:
            overall_err = o_err
        else:
            assert raw_overall is not None
            norm_overall = _aggregate_page_rows(
                raw_overall, label="overall_pages", include_position=True
            )
            overall_pos_map = {
                _normalize_page_identity(p["url"]): p["position"]
                for p in norm_overall
                if p.get("position") is not None
            }

    t1: list[dict[str, Any]] = []
    t2: list[dict[str, Any]] = []
    t3: list[dict[str, Any]] = []
    t4: list[dict[str, Any]] = []
    candidate_t4_count = 0
    matched_t4_count = 0
    unmatched_t4_count = 0

    for p in norm_ai:
        path = p["path"]
        page_key = _normalize_page_identity(p["url"])
        if t1_re.search(path):
            t1.append(p)
        elif path in t2_set:
            t2.append(p)
        elif path == "/":
            t3.append(p)
        else:
            candidate_t4_count += 1
            if overall_pos_map is None:
                unmatched_t4_count += 1
                t3.append({**p, "overall_position": None})
            else:
                pos = overall_pos_map.get(page_key)
                if pos is None:
                    unmatched_t4_count += 1
                    t3.append({**p, "overall_position": None})
                else:
                    matched_t4_count += 1
                    enriched = {**p, "overall_position": pos}
                    if min_pos <= pos <= max_pos:
                        t4.append(enriched)
                    else:
                        t3.append(enriched)

    if overall_pos_map is None:
        t4_status = "unavailable"
        t4_reason = (
            f"overall_pages error ({overall_err}); cannot join positions for Track 4."
            if overall_err
            else "overall_pages not provided; scope=generativeAi returns no average position for Track 4."
        )
    elif unmatched_t4_count > 0:
        t4_status = "partial"
        t4_reason = (
            f"{unmatched_t4_count} of {candidate_t4_count} candidate AI page(s) lacked an overall "
            "position in overall_pages."
        )
    else:
        t4_status = "ok"
        t4_reason = None

    track_4_extra: dict[str, Any] = {
        "name": "striking_distance",
        "status": t4_status,
        "position_range": [min_pos, max_pos],
        "matched_pages": matched_t4_count,
        "unmatched_pages": unmatched_t4_count,
    }
    if t4_reason is not None:
        track_4_extra["reason"] = t4_reason

    out_ai_pages: dict[str, Any] = {
        "ok": True,
        "status": "ok",
        "includes_brand_searches": includes_brand,
        "note": scope_note,
        "total_pages": len(norm_ai),
        "t1_regex": t1_regex if t1_regex is not None else DEFAULT_T1_REGEX,
        "t2_paths": sorted(t2_set),
        "track_1": _summarize_track_bucket(t1, name="category_competitor"),
        "track_2": _summarize_track_bucket(t2, name="core_product"),
        "track_3": _summarize_track_bucket(t3, name="other_editorial"),
        "track_4": _summarize_track_bucket(t4, **track_4_extra),
    }
    if norm_branded_cls is not None:
        out_ai_pages["branded_classification"] = norm_branded_cls
    return out_ai_pages


def _extract_week_ai_pages_source(w: dict[str, Any]) -> Any:
    if w.get("ai_pages") is not None:
        return w["ai_pages"]
    alias = w.get("ai")
    if isinstance(alias, dict):
        if alias.get("pages") is not None:
            return alias["pages"]
        if (
            "rows" in alias
            or "responseAggregationType" in alias
            or alias.get("ok") is False
            or bool(alias.get("error"))
        ):
            return alias
    elif isinstance(alias, list):
        return alias
    return None


def compute_seo_scoreboard(
    weeks: list[dict[str, Any]],
    *,
    brand_regex: str | None = None,
    t1_regex: str | None = None,
    t2_paths: list[str] | tuple[str, ...] | set[str] | None = None,
    pages: Any = None,
    ai_pages: Any = None,
    top_n: int = 10,
    search_type: str | None = None,
    branded_classification: str | None = None,
) -> dict[str, Any]:
    """Compute the full 4-track non-brand SEO + scope=generativeAi multi-week scoreboard."""
    # Validate regexes and t2_paths up front even if pages/ai_pages are omitted.
    _compile_t1_regex(t1_regex)
    norm_search_type = _norm_search_type(search_type)
    norm_branded_cls = _norm_branded_classification(branded_classification)
    if not (brand_regex is None and _weeks_use_explicit_branded_classification(weeks)):
        _compile_brand_regex(brand_regex)
    norm_t2 = _normalize_t2_paths(t2_paths)

    curve = compute_linear_curve(
        weeks,
        brand_regex=brand_regex,
        top_n=top_n,
        search_type=norm_search_type,
        branded_classification=norm_branded_cls,
    )
    sorted_raw_weeks = [raw_w for _, raw_w, _, _ in _sort_weeks_chronologically(weeks)]

    effective_pages = pages
    effective_ai_pages = ai_pages
    selected_ai_week: dict[str, Any] | None = None
    if pages is None and ai_pages is None:
        # Select a SINGLE reporting window so Track 4 never joins overall and AI pages from different weeks.
        for w in reversed(sorted_raw_weeks):
            w_pages = w.get("pages")
            w_ai_pages = _extract_week_ai_pages_source(w)
            if w_pages is not None or w_ai_pages is not None:
                effective_pages = w_pages
                effective_ai_pages = w_ai_pages
                selected_ai_week = w
                break
    else:
        if effective_pages is None:
            for w in reversed(sorted_raw_weeks):
                if w.get("pages") is not None:
                    effective_pages = w["pages"]
                    break
        if effective_ai_pages is None:
            for w in reversed(sorted_raw_weeks):
                w_ai_pages = _extract_week_ai_pages_source(w)
                if w_ai_pages is not None:
                    effective_ai_pages = w_ai_pages
                    selected_ai_week = w
                    break

    eff_ai_pages_bc = (
        (_extract_row_branded_classification(selected_ai_week, "ai_pages") if selected_ai_week is not None else None)
        or norm_branded_cls
    )
    tracks = (
        classify_pages(effective_pages, t1_regex=t1_regex, t2_paths=norm_t2)
        if effective_pages is not None
        else None
    )
    tracks_ai = (
        classify_ai_pages(
            effective_ai_pages,
            overall_pages=effective_pages,
            t1_regex=t1_regex,
            t2_paths=norm_t2,
            branded_classification=eff_ai_pages_bc,
        )
        if effective_ai_pages is not None
        else None
    )

    ai_errors = list(curve["ai_errors"])
    if tracks_ai is not None and not tracks_ai.get("ok"):
        ai_errors.append({"week": "tracks_ai", "error": tracks_ai.get("error", "data_error")})

    tracks_ok = True if tracks is None else bool(tracks.get("ok"))
    overall_ok = bool(curve["ok"]) and tracks_ok

    out_report: dict[str, Any] = {
        "ok": overall_ok,
        "ai_ok": len(ai_errors) == 0,
        "ai_data_start": AI_DATA_START,
        "brand_regex": brand_regex,
        "t1_regex": t1_regex if t1_regex is not None else DEFAULT_T1_REGEX,
        "t2_paths": norm_t2,
        "known_search_updates": [dict(u) for u in BUILTIN_SEARCH_UPDATES],
        "curve": curve,
        "tracks": tracks,
        "tracks_ai": tracks_ai,
        "ai_search_trend": curve["ai_search_trend"],
        "ai_errors": ai_errors,
    }
    if norm_search_type is not None:
        out_report["search_type"] = norm_search_type
    if norm_branded_cls is not None:
        out_report["branded_classification"] = norm_branded_cls
    return out_report


def _render_md(report: dict[str, Any]) -> str:
    curve = report["curve"]
    trend = report["ai_search_trend"]
    trend_includes_brand = trend.get("includes_brand_searches", True)
    lines = [
        "# GSC 4-Track Non-Brand & AI Search Scoreboard",
        "",
        f"- Weeks analyzed: {curve['weeks_analyzed']} (valid non-brand: {curve['valid_non_brand_weeks']})",
        f"- Baseline week: `{curve['baseline_week']}` -> Latest week: `{curve['latest_week']}`",
        f"- Non-brand clicks multiplier: **{curve['clicks_multiplier']}x**"
        if curve["clicks_multiplier"] is not None
        else "- Non-brand clicks multiplier: n/a",
        f"- AI Search trend status: `{trend['status']}` (stale={trend['stale']}, includes_brand_searches={trend_includes_brand})",
        "",
        "## Weekly Non-Brand & AI Search Curve",
        "",
        "| Week | Non-Brand Clicks | Non-Brand Impr | Non-Brand CTR | Queries w/ Clicks | Clicks Mult | AI Status | AI Clicks | AI Impr | AI Share % |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |",
    ]
    for w in curve["weeks"]:
        ai = w["ai_search"]
        lines.append(
            f"| {md(w['week'])} | {w['non_brand_clicks'] if w['non_brand_clicks'] is not None else 'ERR'} | "
            f"{w['non_brand_impressions'] if w['non_brand_impressions'] is not None else 'ERR'} | "
            f"{str(w['non_brand_ctr_pct']) + '%' if w['non_brand_ctr_pct'] is not None else 'ERR'} | "
            f"{w['non_brand_queries_with_clicks'] if w['non_brand_queries_with_clicks'] is not None else 'ERR'} | "
            f"{str(w['clicks_multiplier_vs_baseline']) + 'x' if w['clicks_multiplier_vs_baseline'] is not None else 'n/a'} | "
            f"`{ai['status']}` | "
            f"{ai['clicks'] if ai['clicks'] is not None else 'n/a'} | "
            f"{ai['impressions'] if ai['impressions'] is not None else 'n/a'} | "
            f"{str(ai['ai_share_of_site_impressions_pct']) + '%' if ai['ai_share_of_site_impressions_pct'] is not None else ai.get('share_status', 'n/a')} |"
        )

    if curve.get("non_brand_errors"):
        lines.extend(["", "## Non-Brand Query Data Errors", ""])
        for err in curve["non_brand_errors"]:
            lines.append(f"- `{md(err['week'])}`: {md(err['error'])}")

    if report.get("tracks"):
        t = report["tracks"]
        lines.extend(["", "## 4-Track Page Breakdown (Overall)", ""])
        if t.get("ok"):
            lines.extend(
                [
                    "| Track | Pages | Clicks | Impressions | CTR |",
                    "| --- | ---: | ---: | ---: | ---: |",
                ]
            )
            for key, label in (
                ("track_1", "Track 1 (Category/Competitor)"),
                ("track_2", "Track 2 (Core Product)"),
                ("track_3", "Track 3 (Other/Editorial)"),
                ("track_4", "Track 4 (Striking Distance 4-15)"),
            ):
                b = t[key]
                lines.append(
                    f"| {label} | {b['pages_count']} | {b['clicks']} | {b['impressions']} | {b['ctr_pct']}% |"
                )
        else:
            lines.append(f"- Status: `{md(t.get('status', 'data_error'))}` — {md(t.get('error', 'data_error'))}")

    if report.get("tracks_ai"):
        tai = report["tracks_ai"]
        lines.extend(["", "## 4-Track Page Breakdown (AI Search — scope=generativeAi)", ""])
        if tai.get("ok"):
            lines.extend(
                [
                    "| Track | Pages | Clicks | Impressions | CTR |",
                    "| --- | ---: | ---: | ---: | ---: |",
                ]
            )
            for key, label in (
                ("track_1", "Track 1 (Category/Competitor)"),
                ("track_2", "Track 2 (Core Product)"),
                ("track_3", "Track 3 (Other/Editorial)"),
                ("track_4", "Track 4 (Striking Distance 4-15, joined via overall)"),
            ):
                b = tai[key]
                lines.append(
                    f"| {label} | {b['pages_count']} | {b['clicks']} | {b['impressions']} | {b['ctr_pct']}% |"
                )
            t4 = tai["track_4"]
            lines.append("")
            lines.append(
                f"- AI Track 4 status: `{md(t4.get('status', 'unknown'))}` "
                f"(matched: {t4.get('matched_pages', 0)}, unmatched: {t4.get('unmatched_pages', 0)})"
            )
            if t4.get("reason"):
                lines.append(f"- AI Track 4 reason: {md(t4['reason'])}")
        else:
            lines.append(f"- Status: `{md(tai.get('status', 'data_error'))}` — {md(tai.get('error', 'data_error'))}")

    if report.get("ai_errors"):
        lines.extend(["", "## AI Search Data Errors", ""])
        for err in report["ai_errors"]:
            lines.append(f"- `{md(err['week'])}`: {md(err['error'])}")

    note_text = trend.get("note") or _ai_scope_note(trend_includes_brand)
    lines.extend(["", f"> Note: {note_text}"])
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "--weeks",
        type=Path,
        required=True,
        help="Path to JSON file containing weekly GSC query/page/AI search snapshots",
    )
    parser.add_argument(
        "--brand-regex",
        dest="brand_regex",
        default=None,
        help="Safe regex matching branded queries to exclude from non-brand metrics",
    )
    parser.add_argument(
        "--t1-regex",
        dest="t1_regex",
        default=None,
        help="Optional safe regex for Track 1 category/competitor page paths",
    )
    parser.add_argument(
        "--t2-path",
        dest="t2_paths",
        action="append",
        default=None,
        help="Exact path for Track 2 core product pages (repeatable)",
    )
    parser.add_argument(
        "--search-type",
        choices=ALLOWED_SEARCH_TYPES,
        default=None,
        help="Optional GSC searchType metadata (e.g., web, webMultimodal, image, video, news, discover)",
    )
    parser.add_argument(
        "--json",
        dest="emit_json",
        action="store_true",
        help="Print JSON scoreboard to stdout",
    )
    report_options(parser)


def add_subparser(subparsers):
    parser = subparsers.add_parser(
        "scoreboard",
        help="Compute multi-week non-brand SEO 4-track scoreboard and scope=generativeAi trends",
    )
    configure(parser)
    parser.set_defaults(handler=cmd_scoreboard)
    return parser


def cmd_scoreboard(args) -> int:
    payload = read_json(args.weeks)
    if isinstance(payload, list):
        weeks = payload
        file_meta: dict[str, Any] = {}
    elif isinstance(payload, dict):
        weeks = payload.get("weeks")
        require(isinstance(weeks, list) and len(weeks) > 0, "JSON must contain a non-empty 'weeks' list")
        file_meta = payload
    else:
        raise ValueError("weeks JSON must be a list of weeks or an object containing 'weeks'")

    brand_regex = args.brand_regex if args.brand_regex is not None else file_meta.get("brand_regex")
    t1_regex = args.t1_regex if args.t1_regex is not None else file_meta.get("t1_regex")
    t2_paths = (
        args.t2_paths
        if args.t2_paths is not None
        else file_meta.get("t2_paths")
    )
    search_type = (
        getattr(args, "search_type", None)
        or _extract_optional_search_type(file_meta, "input")
    )
    branded_cls = _extract_row_branded_classification(file_meta, "input")
    report = compute_seo_scoreboard(
        weeks,
        brand_regex=brand_regex,
        t1_regex=t1_regex,
        t2_paths=t2_paths,
        pages=file_meta.get("pages"),
        ai_pages=file_meta.get("ai_pages"),
        search_type=search_type,
        branded_classification=branded_cls,
    )
    markdown = _render_md(report)
    has_file_out = bool(getattr(args, "json_out", None) or getattr(args, "md_out", None))
    if has_file_out:
        emit(args, report, markdown, inputs=(args.weeks,))
        if getattr(args, "emit_json", False):
            print(pretty(report), end="")
    elif getattr(args, "emit_json", False):
        print(pretty(report), end="")
    else:
        print(markdown, end="")
    return 0 if report["ok"] else 1


run = cmd_scoreboard
