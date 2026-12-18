"""GSC Core-Update Delta Classifier with Google Search Status Dashboard rollout overlay."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import io
import json
import math
from pathlib import Path
import re
from typing import Any

from .common import emit, invalid_constant, md, read_json, read_text, report_options, require
from .network import fetch as network_fetch

GOOGLE_STATUS_INCIDENTS_URL = "https://status.search.google.com/incidents.json"
POSITION_DROP_THRESHOLD = 1.5
_POSITION_DROP_THRESHOLD_DEC = Decimal("1.5")
DEMAND_DROP_RATIO = -0.20

BUCKETS = ("POSITION", "DEMAND", "CTR_AIO", "GAIN", "FLAT", "MIXED")
ALLOWED_SCOPES = ("overall", "generativeAi")
ALLOWED_SEARCH_TYPES = ("web", "webMultimodal", "image", "video", "news", "discover", "googleNews")
ALLOWED_BRANDED_CLASSIFICATIONS = ("BRANDED", "NON_BRANDED")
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
_AI_CSV_POSITION_COL_RE = re.compile(
    r"(?:^|[\s_\-.])(?:(?:avg\.?|average)[\s_\-]?)?position(?:[\s_\-]?(?:before|after|delta))?(?:$|[\s_\-.(])"
    r"|(?:^|[\s_\-.])pos(?:[\s_\-]?(?:before|after|delta))?(?:$|[\s_\-.(])",
    re.I,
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
_MAX_SAFE_COUNT = 10**15
_MAX_SAFE_POSITION = 10_000.0
REQUIRED_ROW_METRICS = (
    "clicks_before",
    "clicks_after",
    "impressions_before",
    "impressions_after",
    "position_before",
    "position_after",
)
AI_REQUIRED_ROW_METRICS = (
    "clicks_before",
    "clicks_after",
    "impressions_before",
    "impressions_after",
)

# Verified Google Search Status Dashboard timeline (offline default).
BUILTIN_SEARCH_UPDATES: tuple[dict[str, Any], ...] = (
    {
        "id": "nov-2026-core",
        "name": "November 2026 Core Update",
        "category": "core",
        "start_date": "2026-11-10",
        "end_date": "2026-11-24",
        "status": "completed",
        "announced_date": "2026-11-10",
        "source": "built_in",
    },
    {
        "id": "dec-2026-core",
        "name": "December 2026 Core Update",
        "category": "core",
        "start_date": "2026-12-02",
        "end_date": "2026-12-18",
        "status": "completed",
        "announced_date": "2026-12-02",
        "source": "built_in",
    },
    {
        "id": "dec-2026-spam",
        "name": "December 2026 Spam Update",
        "category": "spam",
        "start_date": "2026-12-08",
        "end_date": "2026-12-09",
        "status": "completed",
        "announced_date": "2026-12-08",
        "source": "built_in",
    },
    {
        "id": "jan-2027-core",
        "name": "January 2027 Core Update",
        "category": "core",
        "start_date": None,
        "end_date": None,
        "status": "preannounced",
        "announced_date": "2026-12-16",
        "source": "built_in",
    },
)

_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_DIFF_COL_RE = re.compile(r"(?:\b(?:difference|diff|delta|change|pct|percent|percentage)\b|%)", re.I)
_BEFORE_COL_RE = re.compile(r"\b(?:previous|prior|before|baseline|earlier|prev)\b", re.I)
_AFTER_COL_RE = re.compile(r"\b(?:last|current|after|recent|latest|compare)\b", re.I)


def _norm_branded_classification(val: Any, label: str = "branded_classification") -> str | None:
    if val is None:
        return None
    require(isinstance(val, str), f"{label} must be 'BRANDED' or 'NON_BRANDED'")
    cleaned = val.strip().upper().replace("-", "_").replace(" ", "_")
    if not cleaned:
        return None
    require(
        cleaned in ALLOWED_BRANDED_CLASSIFICATIONS,
        f"{label} must be one of {ALLOWED_BRANDED_CLASSIFICATIONS}, got {val!r}",
    )
    return cleaned


def _norm_search_type(val: Any, label: str = "search_type") -> str | None:
    if val is None:
        return None
    require(isinstance(val, str) and bool(val.strip()), f"{label} must be a non-empty string")
    cleaned = val.strip()
    require(
        cleaned in ALLOWED_SEARCH_TYPES,
        f"Unsupported {label} {val!r}; expected one of {ALLOWED_SEARCH_TYPES}",
    )
    return cleaned


def _resolve_branded_classification(
    item: dict[str, Any], label: str = "branded_classification"
) -> str | None:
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


def _resolve_search_type(item: dict[str, Any], label: str = "search_type") -> str | None:
    norm_snake = _norm_search_type(item.get("search_type"), f"{label}.search_type")
    norm_camel = _norm_search_type(item.get("searchType"), f"{label}.searchType")
    if norm_snake is not None and norm_camel is not None and norm_snake != norm_camel:
        raise ValueError(
            f"{label}: search_type ({norm_snake!r}) conflicts with "
            f"searchType ({norm_camel!r})"
        )
    return norm_snake if norm_snake is not None else norm_camel


def _pct_delta(before: int, after: int) -> float | None:
    if before <= 0:
        return None
    return round(100.0 * (after - before) / before, 1)


def _fmt_pct(value: float | None, *, fallback: str = "n/a") -> str:
    if value is None:
        return fallback
    return f"{value:+.1f}%"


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
    require(bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text)), f"{label} must be YYYY-MM-DD")
    return date.fromisoformat(text)


def _parse_int(val: Any, label: str = "number") -> int:
    if val is None:
        raise ValueError(f"Missing required integer for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, int):
        require(
            0 <= val <= _MAX_SAFE_COUNT,
            f"{label} must be between 0 and {_MAX_SAFE_COUNT}, got {val!r}",
        )
        return val
    if isinstance(val, float):
        require(
            math.isfinite(val) and 0.0 <= val <= _MAX_SAFE_COUNT and val.is_integer(),
            f"{label} must be a finite non-negative integer <= {_MAX_SAFE_COUNT}, got {val!r}",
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


def _parse_float(val: Any, label: str = "number") -> float:
    if val is None:
        raise ValueError(f"Missing required number for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, (int, float)):
        try:
            fval = float(val)
        except OverflowError as exc:
            raise ValueError(
                f"{label} must be a finite number between 0 and {_MAX_SAFE_POSITION}"
            ) from exc
        require(
            math.isfinite(fval) and 0.0 <= fval <= _MAX_SAFE_POSITION,
            f"{label} must be a finite number between 0 and {_MAX_SAFE_POSITION}",
        )
        return fval
    if not isinstance(val, str):
        raise ValueError(f"Invalid number for {label}: {val!r}")
    text = val.strip().replace(",", "")
    if not text:
        raise ValueError(f"Missing required number for {label}")
    try:
        fval = float(text)
    except ValueError as exc:
        raise ValueError(f"Invalid number for {label}: {val!r}") from exc
    require(
        math.isfinite(fval) and 0.0 <= fval <= _MAX_SAFE_POSITION,
        f"{label} must be a finite number between 0 and {_MAX_SAFE_POSITION}",
    )
    return fval


def _select_before_after_cols(
    fieldnames: list[str], metric: str, *, optional: bool = False
) -> tuple[str | None, str | None, dict[str, str | None]]:
    """Locate (before_col, after_col, inferred_window) for a GSC Compare metric."""
    lower_map = {name.strip().casefold(): name for name in fieldnames if name}
    norm_before = lower_map.get(f"{metric}_before")
    norm_after = lower_map.get(f"{metric}_after")
    if norm_before and norm_after:
        return norm_before, norm_after, {}

    metric_re = re.compile(rf"\b{re.escape(metric)}\b", re.I)
    candidates = [
        name
        for name in fieldnames
        if name and metric_re.search(name) and not _DIFF_COL_RE.search(name)
    ]
    if len(candidates) < 2:
        return None, None, {}
    if len(candidates) > 2:
        if optional:
            return None, None, {}
        raise ValueError(f"Ambiguous CSV columns for {metric}: {candidates}")
    c1, c2 = candidates[0], candidates[1]
    if c1.strip().casefold() == c2.strip().casefold():
        if optional:
            return None, None, {}
        raise ValueError(f"Duplicate CSV columns for {metric}: {candidates}")

    inferred: dict[str, str | None] = {}
    d1 = _ISO_DATE_RE.findall(c1)
    d2 = _ISO_DATE_RE.findall(c2)
    same_dates = False
    if d1 and d2:
        try:
            start1 = date.fromisoformat(d1[0])
            start2 = date.fromisoformat(d2[0])
        except ValueError:
            start1 = start2 = None
        if start1 and start2:
            if start1 < start2:
                inferred = {
                    "baseline_start": d1[0],
                    "baseline_end": d1[-1],
                    "compare_start": d2[0],
                    "compare_end": d2[-1],
                }
                return c1, c2, inferred
            if start2 < start1:
                inferred = {
                    "baseline_start": d2[0],
                    "baseline_end": d2[-1],
                    "compare_start": d1[0],
                    "compare_end": d1[-1],
                }
                return c2, c1, inferred
            same_dates = True

    b1 = bool(_BEFORE_COL_RE.search(c1))
    b2 = bool(_BEFORE_COL_RE.search(c2))
    a1 = bool(_AFTER_COL_RE.search(c1))
    a2 = bool(_AFTER_COL_RE.search(c2))
    if (b1 and b2) or (a1 and a2):
        if optional:
            return None, None, {}
        raise ValueError(f"Ambiguous before/after CSV columns for {metric}: {candidates}")
    if b1 and not b2:
        return c1, c2, inferred
    if b2 and not b1:
        return c2, c1, inferred
    if a1 and not a2:
        return c2, c1, inferred
    if a2 and not a1:
        return c1, c2, inferred
    if same_dates:
        if optional:
            return None, None, {}
        raise ValueError(f"Ambiguous identical-date CSV columns for {metric}: {candidates}")

    # Standard GSC Compare CSV order puts current ("Last N days") first, "Previous N days" second.
    return c2, c1, inferred


def parse_gsc_delta_csv(
    text: str,
    *,
    scope: str = "overall",
) -> tuple[list[dict[str, Any]], dict[str, str | None]]:
    """Parse a Google Search Console Compare Pages CSV export into normalized row dicts."""
    require(scope in ALLOWED_SCOPES, f"Unsupported scope {scope!r}; expected one of {ALLOWED_SCOPES}")
    require(isinstance(text, str) and text.strip(), "CSV content is empty")
    raw_reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        header = next(raw_reader)
    except StopIteration as exc:
        raise ValueError("Empty CSV header") from exc
    require(bool(header) and any(h.strip() for h in header), "Empty CSV header")
    fieldnames = [h for h in header]
    field_map = {name.strip().casefold(): name for name in fieldnames if name.strip()}

    url_col = (
        field_map.get("url")
        or field_map.get("top pages")
        or field_map.get("page")
        or field_map.get("pages")
    )
    require(url_col is not None, "CSV missing Top pages / Page / url column")
    assert url_col is not None

    if scope == "generativeAi":
        pos_cols = [
            name
            for name in fieldnames
            if name
            and (
                _norm_ai_key(name) in _FORBIDDEN_AI_POSITION_KEYS
                or bool(_AI_CSV_POSITION_COL_RE.search(name))
            )
        ]
        if pos_cols:
            raise ValueError(
                f"CSV contains position column(s) {pos_cols!r}; Google Search Console returns no "
                "position metric for scope=generativeAi, indicating a connector dropped the scope "
                "parameter and returned overall traffic (position_leak / data_error)."
            )

    c_before, c_after, win_c = _select_before_after_cols(fieldnames, "clicks")
    i_before, i_after, win_i = _select_before_after_cols(fieldnames, "impressions")
    p_before, p_after, win_p = _select_before_after_cols(
        fieldnames, "position", optional=(scope == "generativeAi")
    )
    ctr_before, ctr_after, _ = _select_before_after_cols(fieldnames, "ctr", optional=True)
    branded_col = (
        field_map.get("branded_classification")
        or field_map.get("brandedclassification")
        or field_map.get("branded classification")
    )

    require(
        c_before is not None and c_after is not None,
        "CSV missing before/after Clicks comparison columns",
    )
    require(
        i_before is not None and i_after is not None,
        "CSV missing before/after Impressions comparison columns",
    )
    if scope != "generativeAi":
        require(
            p_before is not None and p_after is not None,
            "CSV missing before/after Position comparison columns",
        )
    assert c_before is not None and c_after is not None
    assert i_before is not None and i_after is not None

    col_idx = {name: idx for idx, name in enumerate(fieldnames)}
    expected_len = len(fieldnames)
    inferred_window = win_c or win_i or win_p or {}
    rows: list[dict[str, Any]] = []
    for line_no, raw_cells in enumerate(raw_reader, start=2):
        if not raw_cells or all(not cell.strip() for cell in raw_cells):
            continue
        if len(raw_cells) < expected_len:
            raise ValueError(
                f"CSV row {line_no} is truncated: expected {expected_len} columns, got {len(raw_cells)}"
            )
        if len(raw_cells) > expected_len:
            raise ValueError(
                f"CSV row {line_no} has extra columns: expected {expected_len} columns, got {len(raw_cells)}"
            )
        url = raw_cells[col_idx[url_col]].strip()
        require(bool(url), f"CSV row {line_no} missing url")
        row: dict[str, Any] = {
            "url": url,
            "clicks_before": _parse_int(raw_cells[col_idx[c_before]], f"row {line_no} clicks_before"),
            "clicks_after": _parse_int(raw_cells[col_idx[c_after]], f"row {line_no} clicks_after"),
            "impressions_before": _parse_int(raw_cells[col_idx[i_before]], f"row {line_no} impressions_before"),
            "impressions_after": _parse_int(raw_cells[col_idx[i_after]], f"row {line_no} impressions_after"),
        }
        if scope != "generativeAi":
            assert p_before is not None and p_after is not None
            row["position_before"] = _parse_float(
                raw_cells[col_idx[p_before]], f"row {line_no} position_before"
            )
            row["position_after"] = _parse_float(
                raw_cells[col_idx[p_after]], f"row {line_no} position_after"
            )
        if ctr_before and raw_cells[col_idx[ctr_before]].strip():
            row["ctr_before"] = raw_cells[col_idx[ctr_before]].strip()
        if ctr_after and raw_cells[col_idx[ctr_after]].strip():
            row["ctr_after"] = raw_cells[col_idx[ctr_after]].strip()
        if branded_col and raw_cells[col_idx[branded_col]].strip():
            row["branded_classification"] = _norm_branded_classification(
                raw_cells[col_idx[branded_col]], f"row {line_no} branded_classification"
            )
        rows.append(row)
    require(len(rows) > 0, "CSV contains no data rows")
    return rows, inferred_window


def _norm_ai_key(key: str) -> str:
    return re.sub(r"[\s\-]+", "_", key.strip().casefold())


def _check_no_ai_position_keys(item: dict[str, Any], label: str) -> None:
    for key in item:
        if isinstance(key, str) and _norm_ai_key(key) in _FORBIDDEN_AI_POSITION_KEYS:
            raise ValueError(
                f"{label} contains '{key}'; Google Search Console returns no position metric for "
                "scope=generativeAi, indicating a connector dropped the scope parameter and "
                "returned overall traffic (position_leak / data_error)."
            )


def _require_dimensionless_dict(d: dict[str, Any], label: str) -> None:
    if "keys" in d and d["keys"] is not None:
        keys_val = d["keys"]
        if not isinstance(keys_val, list) or len(keys_val) > 0:
            raise ValueError(f"{label} must be dimensionless (no keys), got keys={keys_val!r}")
    for key in d:
        if isinstance(key, str) and key.strip().casefold() in _FORBIDDEN_DIMENSION_KEYS:
            raise ValueError(
                f"{label} must be dimensionless (property-level without '{key}' dimension)"
            )


def _check_totals_envelope_error(payload: dict[str, Any], label: str) -> None:
    if payload.get("ok") is False:
        err = payload.get("error") or payload.get("message") or f"{label} returned ok=False"
        raise ValueError(f"{label} data_error: {str(err).strip() or f'{label} returned ok=False'}")
    raw_err = payload.get("error")
    if raw_err is not None and raw_err is not False:
        if isinstance(raw_err, str):
            if raw_err.strip():
                raise ValueError(f"{label} data_error: {raw_err.strip()}")
        else:
            raise ValueError(f"{label} data_error: {str(raw_err).strip() or f'{label} returned error'}")


def _extract_totals_metrics(
    payload: Any,
    label: str,
    *,
    ai_scope: bool = False,
) -> tuple[int, int | None]:
    """Validate and extract (impressions, optional clicks) from a dimensionless totals payload."""
    if isinstance(payload, dict):
        _check_totals_envelope_error(payload, label)
        if ai_scope:
            _check_no_ai_position_keys(payload, label)
        if "rows" in payload:
            raw_rows = payload["rows"]
            require(isinstance(raw_rows, list), f"{label}.rows must be a list")
            if len(raw_rows) == 0:
                return 0, 0
            require(
                len(raw_rows) == 1,
                f"{label} must be dimensionless (at most 1 property-level row), got {len(raw_rows)}",
            )
            row = raw_rows[0]
            require(isinstance(row, dict), f"{label}.rows[0] must be a dict")
            if ai_scope:
                _check_no_ai_position_keys(row, f"{label}.rows[0]")
            _require_dimensionless_dict(row, f"{label}.rows[0]")
            impr = _parse_int(row.get("impressions"), f"{label}.rows[0].impressions")
            clicks: int | None = None
            if "clicks" in row and row["clicks"] is not None:
                clicks = _parse_int(row["clicks"], f"{label}.rows[0].clicks")
            return impr, clicks
        if "responseAggregationType" in payload:
            agg = payload.get("responseAggregationType")
            require(isinstance(agg, str) and agg.strip(), f"{label}.responseAggregationType must be non-empty")
            return 0, 0
        if "impressions" in payload:
            _require_dimensionless_dict(payload, label)
            impr = _parse_int(payload.get("impressions"), f"{label}.impressions")
            clicks = None
            if "clicks" in payload and payload["clicks"] is not None:
                clicks = _parse_int(payload["clicks"], f"{label}.clicks")
            return impr, clicks
        raise ValueError(
            f"{label} is malformed: expected dimensionless totals dict with 'impressions' or GSC response"
        )
    if isinstance(payload, list):
        if len(payload) == 0:
            return 0, 0
        require(
            len(payload) == 1,
            f"{label} must be dimensionless (at most 1 property-level row), got {len(payload)}",
        )
        row = payload[0]
        require(isinstance(row, dict), f"{label}[0] must be a dict")
        if ai_scope:
            _check_no_ai_position_keys(row, f"{label}[0]")
        _require_dimensionless_dict(row, f"{label}[0]")
        impr = _parse_int(row.get("impressions"), f"{label}[0].impressions")
        clicks = None
        if "clicks" in row and row["clicks"] is not None:
            clicks = _parse_int(row["clicks"], f"{label}[0].clicks")
        return impr, clicks
    raise ValueError(f"{label} must be a dict or list")


def _extract_totals_impressions(
    payload: Any,
    label: str,
    *,
    ai_scope: bool = False,
) -> int:
    """Validate and extract property-level impressions from a dimensionless totals payload."""
    impr, _ = _extract_totals_metrics(payload, label, ai_scope=ai_scope)
    return impr


def _normalize_row(item: dict[str, Any], idx: int, *, scope: str = "overall") -> dict[str, Any]:
    require(isinstance(item, dict), f"Row {idx} must be a JSON object")
    url = str(item.get("url") or item.get("page") or item.get("Top pages") or "").strip()
    require(bool(url), f"Row {idx} missing url")
    branded_cls = _resolve_branded_classification(item, f"rows[{idx}]")
    if scope == "generativeAi":
        _check_no_ai_position_keys(item, f"rows[{idx}]")
        for key in AI_REQUIRED_ROW_METRICS:
            if key not in item or item[key] is None:
                raise ValueError(f"rows[{idx}] missing required field {key}")
        out_ai: dict[str, Any] = {
            "url": url,
            "clicks_before": _parse_int(item["clicks_before"], f"rows[{idx}].clicks_before"),
            "clicks_after": _parse_int(item["clicks_after"], f"rows[{idx}].clicks_after"),
            "impressions_before": _parse_int(item["impressions_before"], f"rows[{idx}].impressions_before"),
            "impressions_after": _parse_int(item["impressions_after"], f"rows[{idx}].impressions_after"),
        }
        if branded_cls is not None:
            out_ai["branded_classification"] = branded_cls
        return out_ai
    for key in REQUIRED_ROW_METRICS:
        if key not in item or item[key] is None:
            raise ValueError(f"rows[{idx}] missing required field {key}")
    out_row: dict[str, Any] = {
        "url": url,
        "clicks_before": _parse_int(item["clicks_before"], f"rows[{idx}].clicks_before"),
        "clicks_after": _parse_int(item["clicks_after"], f"rows[{idx}].clicks_after"),
        "impressions_before": _parse_int(item["impressions_before"], f"rows[{idx}].impressions_before"),
        "impressions_after": _parse_int(item["impressions_after"], f"rows[{idx}].impressions_after"),
        "position_before": _parse_float(item["position_before"], f"rows[{idx}].position_before"),
        "position_after": _parse_float(item["position_after"], f"rows[{idx}].position_after"),
    }
    if branded_cls is not None:
        out_row["branded_classification"] = branded_cls
    return out_row


def load_gsc_delta_file(
    path: Path,
    *,
    scope: str = "overall",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load GSC page comparison rows from CSV or JSON export."""
    require(scope in ALLOWED_SCOPES, f"Unsupported scope {scope!r}; expected one of {ALLOWED_SCOPES}")
    if path.suffix.casefold() == ".json":
        payload = read_json(path)
        meta: dict[str, Any] = {}
        if isinstance(payload, dict):
            if scope == "generativeAi":
                _check_no_ai_position_keys(payload, "payload")
            raw_rows = payload.get("rows") if "rows" in payload else payload.get("pages")
            for k in ("baseline_start", "baseline_end", "compare_start", "compare_end"):
                if payload.get(k):
                    meta[k] = str(payload[k]).strip()
            for k in (
                "ai_totals_before",
                "ai_totals_after",
                "site_totals_before",
                "site_totals_after",
            ):
                if k in payload and payload[k] is not None:
                    meta[k] = payload[k]
            resolved_st = _resolve_search_type(payload, "payload")
            if resolved_st is not None:
                meta["search_type"] = resolved_st
            resolved_bc = _resolve_branded_classification(payload, "payload")
            if resolved_bc is not None:
                meta["branded_classification"] = resolved_bc
        else:
            raw_rows = payload
        require(isinstance(raw_rows, list), "Expected JSON list of GSC comparison rows")
        return [_normalize_row(item, i, scope=scope) for i, item in enumerate(raw_rows)], meta
    return parse_gsc_delta_csv(read_text(path), scope=scope)


def parse_google_incidents_payload(payload: Any) -> list[dict[str, Any]]:
    """Normalize Google Search Status Dashboard incidents.json entries into timeline items."""
    if not isinstance(payload, list):
        return []
    out: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        desc = str(item.get("external_desc") or "").strip()
        begin = str(item.get("begin") or "").strip()
        end = str(item.get("end") or "").strip()
        if not desc or not begin:
            continue
        begin_m = _ISO_DATE_RE.search(begin)
        if not begin_m:
            continue
        start_date = begin_m.group(1)
        try:
            start_dt = date.fromisoformat(start_date)
        except ValueError:
            continue
        end_m = _ISO_DATE_RE.search(end) if end else None
        end_date: str | None = None
        if end_m:
            candidate_end = end_m.group(1)
            try:
                if date.fromisoformat(candidate_end) >= start_dt:
                    end_date = candidate_end
            except ValueError:
                end_date = None
        low = desc.lower()
        if "spam" in low:
            category = "spam"
        elif "core" in low:
            category = "core"
        elif "ranking" in low:
            category = "ranking"
        else:
            # Skip non-ranking crawling/indexing outages unless they explicitly mention update/ranking
            if "update" not in low:
                continue
            category = "other"
        out.append(
            {
                "id": str(item.get("id") or f"live-{category}-{start_date}"),
                "name": desc[:140],
                "category": category,
                "start_date": start_date,
                "end_date": end_date,
                "status": "completed" if end_date else "rolling",
                "announced_date": start_date,
                "source": "live_status_dashboard",
            }
        )
    return out


def fetch_google_search_incidents(timeout: float = 15.0) -> tuple[list[dict[str, Any]], str | None]:
    """Optionally fetch live incidents.json from status.search.google.com."""
    resp = network_fetch(GOOGLE_STATUS_INCIDENTS_URL, timeout=timeout)
    if resp.error or resp.status != 200:
        return [], resp.error or f"HTTP {resp.status}"
    try:
        payload = json.loads(resp.body, parse_constant=invalid_constant)
    except ValueError as exc:
        return [], f"Invalid incidents JSON: {exc}"
    return parse_google_incidents_payload(payload), None


def _validated_end_date(start_raw: Any, end_raw: Any) -> str | None:
    if not isinstance(end_raw, str) or not end_raw.strip():
        return None
    try:
        end_dt = date.fromisoformat(end_raw.strip())
    except ValueError:
        return None
    if isinstance(start_raw, str) and start_raw.strip():
        try:
            if end_dt < date.fromisoformat(start_raw.strip()):
                return None
        except ValueError:
            return None
    return end_dt.isoformat()


def _merge_timeline(
    extra_updates: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    merged = [dict(u) for u in BUILTIN_SEARCH_UPDATES]
    for raw_upd in extra_updates or ():
        upd = dict(raw_upd)
        upd_id = str(upd.get("id") or "").strip()
        upd_cat = upd.get("category")
        upd_start = upd.get("start_date")
        upd_end = _validated_end_date(upd_start, upd.get("end_date"))
        upd["end_date"] = upd_end
        if upd_start:
            upd["status"] = "completed" if upd_end else "rolling"

        matched: dict[str, Any] | None = None
        for existing in merged:
            ex_id = str(existing.get("id") or "").strip()
            if upd_id and ex_id and upd_id == ex_id:
                matched = existing
                break
            if (
                upd_start
                and existing.get("start_date")
                and existing.get("category") == upd_cat
                and existing.get("start_date") == upd_start
            ):
                matched = existing
                break

        if matched is None:
            merged.append(upd)
            continue

        if upd_start and not matched.get("start_date"):
            matched["start_date"] = upd_start
            if matched.get("status") == "preannounced":
                matched["status"] = "completed" if upd_end else "rolling"

        valid_end = _validated_end_date(matched.get("start_date") or upd_start, upd_end)
        if valid_end is not None:
            matched["end_date"] = valid_end
            matched["status"] = "completed"
            in_source = str(upd.get("source") or "").strip()
            cur_source = str(matched.get("source") or "built_in").strip()
            if in_source and in_source not in cur_source.split("+"):
                matched["source"] = f"{cur_source}+{in_source}" if cur_source else in_source
        if upd_id and matched.get("id") and upd_id != matched.get("id"):
            matched["external_id"] = upd_id

    merged.sort(key=lambda u: (u.get("start_date") or u.get("announced_date") or "", u.get("name") or ""))
    return merged


def classify_page_delta(
    row: dict[str, Any],
    idx: int = 0,
    *,
    scope: str = "overall",
) -> dict[str, Any]:
    """Deterministically classify one page's before/after GSC metrics."""
    require(scope in ALLOWED_SCOPES, f"Unsupported scope {scope!r}; expected one of {ALLOWED_SCOPES}")
    norm = _normalize_row(row, idx, scope=scope)
    cb = norm["clicks_before"]
    ca = norm["clicks_after"]
    ib = norm["impressions_before"]
    ia = norm["impressions_after"]

    clicks_delta = ca - cb
    clicks_delta_pct = _pct_delta(cb, ca)
    impressions_delta = ia - ib
    impressions_delta_pct = _pct_delta(ib, ia)
    ctr_before_pct = round(100.0 * cb / ib, 2) if ib > 0 else None
    ctr_after_pct = round(100.0 * ca / ia, 2) if ia > 0 else None
    ctr_delta_pp = (
        round(ctr_after_pct - ctr_before_pct, 2)
        if ctr_before_pct is not None and ctr_after_pct is not None
        else None
    )
    ctr_declined = ib > 0 and ia > 0 and (ca * ib < cb * ia)
    demand_dropped = ib > 0 and (impressions_delta * 5 <= -ib)

    if scope == "generativeAi":
        if clicks_delta > 0:
            bucket = "GAIN"
            if clicks_delta_pct is not None:
                reason = f"[generativeAi] Clicks increased by +{clicks_delta} ({clicks_delta_pct:+.1f}%)."
            else:
                reason = f"[generativeAi] Clicks increased by +{clicks_delta} (from 0 baseline)."
        elif clicks_delta < 0:
            if demand_dropped:
                bucket = "DEMAND"
                reason = (
                    f"[generativeAi] Clicks dropped {clicks_delta} and impressions fell "
                    f"{_fmt_pct(impressions_delta_pct)} (<= -20%)."
                )
            elif ctr_declined:
                bucket = "CTR_AIO"
                reason = (
                    f"[generativeAi] Clicks dropped {clicks_delta} while impressions stayed > -20% "
                    f"({_fmt_pct(impressions_delta_pct)}) and CTR declined "
                    f"({ctr_before_pct:.2f}% -> {ctr_after_pct:.2f}%)."
                )
            else:
                bucket = "MIXED"
                ctr_note = (
                    f"measured CTR did not decline ({ctr_before_pct:.2f}% -> {ctr_after_pct:.2f}%)"
                    if ctr_before_pct is not None and ctr_after_pct is not None
                    else "measured CTR was unavailable for comparison"
                )
                reason = (
                    f"[generativeAi] Clicks dropped {clicks_delta}, impressions shifted "
                    f"{_fmt_pct(impressions_delta_pct)}, and {ctr_note}."
                )
        else:
            new_visibility = ib == 0 and ia > 0
            large_imp_shift = ib > 0 and abs(impressions_delta) * 5 >= ib
            if new_visibility:
                bucket = "MIXED"
                reason = (
                    f"[generativeAi] Clicks flat (0) with new AI search visibility: impressions grew "
                    f"from 0 to {ia} (+{impressions_delta})."
                )
            elif large_imp_shift:
                bucket = "MIXED"
                reason = (
                    f"[generativeAi] Clicks flat (0) while impressions "
                    f"({_fmt_pct(impressions_delta_pct)}) shifted materially."
                )
            else:
                bucket = "FLAT"
                reason = "[generativeAi] Clicks and impressions remained stable."

        res_ai: dict[str, Any] = {
            "url": norm["url"],
            "bucket": bucket,
            "clicks_before": cb,
            "clicks_after": ca,
            "clicks_delta": clicks_delta,
            "clicks_delta_pct": clicks_delta_pct,
            "impressions_before": ib,
            "impressions_after": ia,
            "impressions_delta": impressions_delta,
            "impressions_delta_pct": impressions_delta_pct,
            "ctr_before_pct": ctr_before_pct,
            "ctr_after_pct": ctr_after_pct,
            "ctr_delta_pp": ctr_delta_pp,
            "position_before": None,
            "position_after": None,
            "position_delta": None,
            "reason": reason,
        }
        if "branded_classification" in norm:
            res_ai["branded_classification"] = norm["branded_classification"]
        return res_ai

    pb = norm["position_before"]
    pa = norm["position_after"]
    pos_delta_dec = Decimal(str(pa)) - Decimal(str(pb))
    position_delta = round(float(pos_delta_dec), 2)

    has_both_pos = pb > 0.0 and pa > 0.0
    pos_worsened = has_both_pos and pos_delta_dec >= _POSITION_DROP_THRESHOLD_DEC

    if clicks_delta > 0:
        bucket = "GAIN"
        if clicks_delta_pct is not None:
            reason = f"Clicks increased by +{clicks_delta} ({clicks_delta_pct:+.1f}%)."
        else:
            reason = f"Clicks increased by +{clicks_delta} (from 0 baseline)."
    elif clicks_delta < 0:
        if pos_worsened:
            bucket = "POSITION"
            reason = (
                f"Clicks dropped {clicks_delta} ({_fmt_pct(clicks_delta_pct)}) and avg position worsened by "
                f"+{position_delta:.2f} spots ({pb:.1f} -> {pa:.1f}, >= {POSITION_DROP_THRESHOLD})."
            )
        elif demand_dropped:
            bucket = "DEMAND"
            reason = (
                f"Clicks dropped {clicks_delta} while position held within {POSITION_DROP_THRESHOLD} spots "
                f"({pb:.1f} -> {pa:.1f}), and impressions fell {_fmt_pct(impressions_delta_pct)} (<= -20%)."
            )
        elif ctr_declined:
            bucket = "CTR_AIO"
            reason = (
                f"Clicks dropped {clicks_delta} while position held within {POSITION_DROP_THRESHOLD} spots "
                f"({pb:.1f} -> {pa:.1f}), impressions stayed > -20% ({_fmt_pct(impressions_delta_pct)}), "
                f"and CTR declined ({ctr_before_pct:.2f}% -> {ctr_after_pct:.2f}%) — "
                "classic AI Overview / SERP feature click capture."
            )
        else:
            bucket = "MIXED"
            ctr_note = (
                f"measured CTR did not decline ({ctr_before_pct:.2f}% -> {ctr_after_pct:.2f}%)"
                if ctr_before_pct is not None and ctr_after_pct is not None
                else "measured CTR was unavailable for comparison"
            )
            reason = (
                f"Clicks dropped {clicks_delta} while position held within {POSITION_DROP_THRESHOLD} spots "
                f"({pb:.1f} -> {pa:.1f}), impressions shifted {_fmt_pct(impressions_delta_pct)}, and {ctr_note} — "
                "review query mix and modest demand shifts rather than assuming CTR/AI Overview capture."
            )
    else:
        new_visibility = ib == 0 and ia > 0
        large_imp_shift = ib > 0 and abs(impressions_delta) * 5 >= ib
        large_pos_shift = has_both_pos and abs(pos_delta_dec) >= _POSITION_DROP_THRESHOLD_DEC
        if new_visibility:
            bucket = "MIXED"
            reason = (
                f"Clicks flat (0) with new search visibility: impressions grew from 0 to {ia} "
                f"(+{impressions_delta})."
            )
        elif large_imp_shift or large_pos_shift:
            bucket = "MIXED"
            reason = (
                f"Clicks flat (0) while impressions ({_fmt_pct(impressions_delta_pct)}) "
                f"or position ({position_delta:+.2f}) shifted materially."
            )
        else:
            bucket = "FLAT"
            reason = "Clicks, impressions, and average position remained stable."

    res_overall: dict[str, Any] = {
        "url": norm["url"],
        "bucket": bucket,
        "clicks_before": cb,
        "clicks_after": ca,
        "clicks_delta": clicks_delta,
        "clicks_delta_pct": clicks_delta_pct,
        "impressions_before": ib,
        "impressions_after": ia,
        "impressions_delta": impressions_delta,
        "impressions_delta_pct": impressions_delta_pct,
        "ctr_before_pct": ctr_before_pct,
        "ctr_after_pct": ctr_after_pct,
        "ctr_delta_pp": ctr_delta_pp,
        "position_before": round(pb, 2),
        "position_after": round(pa, 2),
        "position_delta": position_delta,
        "reason": reason,
    }
    if "branded_classification" in norm:
        res_overall["branded_classification"] = norm["branded_classification"]
    return res_overall


def _window_overlaps_update(
    win_start: date | None,
    win_end: date | None,
    u_start: date,
    u_end: date | None,
) -> bool:
    if win_start is None and win_end is None:
        return False
    eff_start = win_start if win_start is not None else win_end
    eff_end = win_end if win_end is not None else win_start
    assert eff_start is not None and eff_end is not None
    return eff_end >= u_start and (u_end is None or eff_start <= u_end)


def _find_clean_baseline_end(
    candidate: date,
    intervals: list[tuple[date, date | None]],
) -> date:
    """Walk backward across adjacent or overlapping rollout windows until candidate is clean."""
    current = candidate
    changed = True
    while changed:
        changed = False
        for iv_start, iv_end in intervals:
            if current >= iv_start and (iv_end is None or current <= iv_end):
                current = iv_start - timedelta(days=1)
                changed = True
    return current


def _evaluate_timeline_overlay(
    *,
    timeline: list[dict[str, Any]],
    baseline_start: date | None,
    baseline_end: date | None,
    compare_start: date | None,
    compare_end: date | None,
    live_fetched: bool,
    live_fetch_error: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    overlapping_baseline: list[dict[str, Any]] = []
    overlapping_compare: list[dict[str, Any]] = []
    active_or_upcoming: list[dict[str, Any]] = []

    rollout_intervals: list[tuple[date, date | None]] = []
    for upd in timeline:
        status = upd.get("status")
        raw_start = upd.get("start_date")
        if raw_start and status in ("completed", "rolling"):
            u_start = date.fromisoformat(raw_start)
            u_end = date.fromisoformat(upd["end_date"]) if upd.get("end_date") else None
            rollout_intervals.append((u_start, u_end))

    for upd in timeline:
        status = upd.get("status")
        if status in ("rolling", "preannounced"):
            active_or_upcoming.append(upd)
        raw_start = upd.get("start_date")
        if not raw_start or status not in ("completed", "rolling"):
            continue
        u_start = date.fromisoformat(raw_start)
        u_end = date.fromisoformat(upd["end_date"]) if upd.get("end_date") else None

        # Symmetric baseline overlap check
        if _window_overlaps_update(baseline_start, baseline_end, u_start, u_end):
            overlapping_baseline.append(upd)
            clean_cutoff = _find_clean_baseline_end(u_start - timedelta(days=1), rollout_intervals).isoformat()
            end_label = upd.get("end_date") or "rolling"
            if baseline_start is not None and baseline_end is not None:
                base_label = f"Baseline window {baseline_start.isoformat()}..{baseline_end.isoformat()}"
            elif baseline_end is not None:
                base_label = f"Baseline end date {baseline_end.isoformat()}"
            else:
                assert baseline_start is not None
                base_label = f"Baseline start date {baseline_start.isoformat()}"
            warnings.append(
                {
                    "code": "baseline_overlaps_update_window",
                    "severity": "warning",
                    "update_id": upd["id"],
                    "update_name": upd["name"],
                    "update_status": status,
                    "update_start_date": raw_start,
                    "update_end_date": upd.get("end_date"),
                    "baseline_start": baseline_start.isoformat() if baseline_start else None,
                    "baseline_end": baseline_end.isoformat() if baseline_end else None,
                    "recommended_baseline_end": clean_cutoff,
                    "message": (
                        f"{base_label} falls inside or overlaps {upd['name']} ({raw_start}..{end_label}). "
                        f"Re-export a clean pre-update baseline ending on or before {clean_cutoff}."
                    ),
                }
            )

        # Symmetric compare window overlap check
        if _window_overlaps_update(compare_start, compare_end, u_start, u_end):
            overlapping_compare.append(upd)

    if live_fetch_error:
        warnings.append(
            {
                "code": "live_incidents_fetch_failed",
                "severity": "info",
                "message": (
                    f"Live fetch from {GOOGLE_STATUS_INCIDENTS_URL} failed ({live_fetch_error}); "
                    "fell back to built-in verified timeline."
                ),
            }
        )

    overlay = {
        "source": "built_in+live_status_dashboard" if (live_fetched and not live_fetch_error) else "built_in",
        "incidents_url": GOOGLE_STATUS_INCIDENTS_URL,
        "live_fetch_error": live_fetch_error,
        "baseline_window": {
            "start": baseline_start.isoformat() if baseline_start else None,
            "end": baseline_end.isoformat() if baseline_end else None,
        },
        "compare_window": {
            "start": compare_start.isoformat() if compare_start else None,
            "end": compare_end.isoformat() if compare_end else None,
        },
        "baseline_overlap_warnings": [w for w in warnings if w["code"] == "baseline_overlaps_update_window"],
        "updates_overlapping_baseline": overlapping_baseline,
        "updates_overlapping_compare": overlapping_compare,
        "active_or_upcoming_updates": active_or_upcoming,
        "known_updates": timeline,
    }
    return overlay, warnings


def _evaluate_ai_availability_warnings(
    *,
    baseline_start: date | None,
    baseline_end: date | None,
    compare_start: date | None,
    compare_end: date | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Check baseline and compare windows against Google's 2026-05-18 generativeAi floor."""
    ai_warnings: list[dict[str, Any]] = []
    any_unavailable = False
    for name, w_start, w_end in (
        ("baseline", baseline_start, baseline_end),
        ("compare", compare_start, compare_end),
    ):
        if w_start is None and w_end is None:
            continue
        if w_start is not None and w_end is not None:
            win_label = f"{w_start.isoformat()}..{w_end.isoformat()}"
        elif w_end is not None:
            win_label = f"ending {w_end.isoformat()}"
        else:
            assert w_start is not None
            win_label = f"starting {w_start.isoformat()}"

        if w_end is not None and w_end < _AI_DATA_START_DATE:
            any_unavailable = True
            ai_warnings.append(
                {
                    "code": f"ai_data_unavailable_{name}",
                    "severity": "warning",
                    "window": name,
                    "ai_data_start": AI_DATA_START,
                    "window_start": w_start.isoformat() if w_start else None,
                    "window_end": w_end.isoformat(),
                    "message": (
                        f"The {name} window ({win_label}) ends before Google scope=generativeAi "
                        f"availability ({AI_DATA_START}); AI search comparison is unavailable for this window."
                    ),
                }
            )
        elif w_start is not None and w_start < _AI_DATA_START_DATE:
            ai_warnings.append(
                {
                    "code": f"ai_data_partial_{name}",
                    "severity": "warning",
                    "window": name,
                    "ai_data_start": AI_DATA_START,
                    "window_start": w_start.isoformat(),
                    "window_end": w_end.isoformat() if w_end else None,
                    "message": (
                        f"The {name} window ({win_label}) straddles Google scope=generativeAi "
                        f"availability ({AI_DATA_START}); AI search metrics only cover {AI_DATA_START} onward."
                    ),
                }
            )
    return ai_warnings, any_unavailable


def _build_recommended_actions(
    bucket_counts: dict[str, int],
    bucket_click_deltas: dict[str, int],
    warnings: list[dict[str, Any]],
    active_or_upcoming: list[dict[str, Any]],
    *,
    scope: str = "overall",
    ai_window_unavailable: bool = False,
) -> list[dict[str, Any]]:
    if ai_window_unavailable:
        return [
            {
                "rank": 1,
                "bucket": "DATA_AVAILABILITY",
                "priority": "high",
                "title": f"Re-export scope=generativeAi windows on or after {AI_DATA_START}",
                "impacted_pages": sum(bucket_counts.values()),
                "click_delta": sum(bucket_click_deltas.values()),
                "action": (
                    f"At least one comparison window ends before Google scope=generativeAi data "
                    f"availability ({AI_DATA_START}). Re-export both windows on or after "
                    f"{AI_DATA_START} before acting on AI search delta buckets."
                ),
            }
        ]

    actions: list[dict[str, Any]] = []

    overlap_warnings = [w for w in warnings if w["code"] == "baseline_overlaps_update_window"]
    if overlap_warnings:
        earliest = min(overlap_warnings, key=lambda w: w["recommended_baseline_end"])
        actions.append(
            {
                "bucket": "BASELINE_HYGIENE",
                "priority": "high",
                "title": "Re-export clean pre-update baseline",
                "impacted_pages": sum(bucket_counts.values()),
                "click_delta": sum(bucket_click_deltas.values()),
                "action": (
                    f"Your baseline overlaps {earliest['update_name']} ({earliest['update_start_date']}). "
                    f"Re-export GSC Compare with baseline ending on or before {earliest['recommended_baseline_end']} "
                    "before making structural content changes."
                ),
            }
        )

    loss_buckets = [
        ("POSITION", bucket_counts["POSITION"], bucket_click_deltas["POSITION"]),
        ("CTR_AIO", bucket_counts["CTR_AIO"], bucket_click_deltas["CTR_AIO"]),
        ("DEMAND", bucket_counts["DEMAND"], bucket_click_deltas["DEMAND"]),
    ]
    loss_buckets.sort(key=lambda item: (item[2], -item[1], item[0]))

    if scope == "generativeAi":
        playbooks = {
            "CTR_AIO": (
                "Improve AI search click-through on CTR_AIO pages",
                "AI search impressions stayed within -20% while clicks and CTR declined — strengthen "
                "above-the-fold BLUF answer capsules, original data tables, clear citation cues, and "
                "entity Schema.org markup so AI search answers earn clicks.",
            ),
            "DEMAND": (
                "Verify AI search demand shifts before rewriting DEMAND-drop pages",
                "AI search impressions fell >=20% alongside clicks — confirm topic seasonality and "
                "AI visibility coverage before altering page copy, and expand into adjacent rising prompts.",
            ),
        }
        mixed_guidance = (
            "AI search clicks dipped without a >=20% impression drop or measured CTR decline — "
            "inspect page-level impression and CTR shifts alongside overall GSC traffic before making structural edits."
        )
    else:
        playbooks = {
            "POSITION": (
                "Audit core-update ranking drops on top POSITION losers",
                "Inspect top POSITION-bucket pages for intent mismatch, thin SSR copy, internal-link starvation, "
                "and QRG Section 9.4 freshness/lastmod integrity; avoid panic edits until rolling updates finish.",
            ),
            "CTR_AIO": (
                "Defend against AI Overview / SERP click capture on CTR_AIO pages",
                "Rankings held steady while CTR fell — strengthen above-the-fold BLUF answer capsules, original data "
                "tables, clear entity Schema.org markup, and track AI citation share alongside GSC clicks.",
            ),
            "DEMAND": (
                "Verify query seasonality before rewriting DEMAND-drop pages",
                "Positions held steady while impressions fell >=20% — confirm market/seasonal demand shifts in GSC "
                "Queries before altering high-ranking copy, and expand into adjacent rising queries.",
            ),
        }
        mixed_guidance = (
            "Clicks dipped without a large position drop, >=20% demand drop, or measured CTR decline — "
            "inspect query-level impression shifts in GSC before attributing losses to AI Overviews."
        )

    for bname, count, cdelta in loss_buckets:
        if count <= 0 or len(actions) >= 3 or bname not in playbooks:
            continue
        title, guidance = playbooks[bname]
        actions.append(
            {
                "bucket": bname,
                "priority": "high" if abs(cdelta) >= 100 or bname in ("POSITION", "CTR_AIO") else "medium",
                "title": title,
                "impacted_pages": count,
                "click_delta": cdelta,
                "action": guidance,
            }
        )

    if len(actions) < 3 and bucket_counts["MIXED"] > 0 and bucket_click_deltas["MIXED"] < 0:
        actions.append(
            {
                "bucket": "MIXED",
                "priority": "medium",
                "title": (
                    "Review AI traffic mix on MIXED click-loss pages"
                    if scope == "generativeAi"
                    else "Review query mix on MIXED click-loss pages"
                ),
                "impacted_pages": bucket_counts["MIXED"],
                "click_delta": bucket_click_deltas["MIXED"],
                "action": mixed_guidance,
            }
        )

    if len(actions) < 3 and bucket_counts["GAIN"] > 0:
        actions.append(
            {
                "bucket": "GAIN",
                "priority": "low",
                "title": "Reinforce winning GAIN templates",
                "impacted_pages": bucket_counts["GAIN"],
                "click_delta": bucket_click_deltas["GAIN"],
                "action": (
                    "Document structure, schema, and internal-link patterns on GAIN pages and replicate "
                    "them on lagging sibling URLs."
                ),
            }
        )

    if len(actions) < 3 and active_or_upcoming:
        names = ", ".join(f"{u['name']} ({u['status']})" for u in active_or_upcoming[:2])
        actions.append(
            {
                "bucket": "MONITORING",
                "priority": "low",
                "title": "Monitor active and preannounced Google updates",
                "impacted_pages": sum(bucket_counts.values()),
                "click_delta": sum(bucket_click_deltas.values()),
                "action": f"Re-run delta classification after stabilization for: {names}.",
            }
        )

    return [{"rank": idx + 1, **act} for idx, act in enumerate(actions[:3])]


def classify_gsc_delta(
    rows: list[dict[str, Any]],
    *,
    baseline_start: str | date | None = None,
    baseline_end: str | date | None = None,
    compare_start: str | date | None = None,
    compare_end: str | date | None = None,
    top_n: int = 20,
    fetch_incidents: bool = False,
    extra_incidents: list[dict[str, Any]] | None = None,
    scope: str = "overall",
    search_type: str | None = None,
    branded_classification: str | None = None,
    ai_totals_before: Any = None,
    ai_totals_after: Any = None,
    site_totals_before: Any = None,
    site_totals_after: Any = None,
) -> dict[str, Any]:
    """Classify GSC page comparison deltas into deterministic buckets with rollout timeline overlay."""
    require(scope in ALLOWED_SCOPES, f"Unsupported scope {scope!r}; expected one of {ALLOWED_SCOPES}")
    norm_search_type = _norm_search_type(search_type)
    norm_branded_cls = _norm_branded_classification(branded_classification)
    require(isinstance(rows, list) and len(rows) > 0, "rows must be a non-empty list")
    require(
        isinstance(top_n, int) and not isinstance(top_n, bool) and top_n >= 1,
        "top_n must be a positive integer",
    )

    b_start = _parse_iso_date(baseline_start, "baseline_start")
    b_end = _parse_iso_date(baseline_end, "baseline_end")
    c_start = _parse_iso_date(compare_start, "compare_start")
    c_end = _parse_iso_date(compare_end, "compare_end")
    if b_start and b_end:
        require(b_start <= b_end, "baseline_start must be <= baseline_end")
    if c_start and c_end:
        require(c_start <= c_end, "compare_start must be <= compare_end")

    classified = [classify_page_delta(row, idx, scope=scope) for idx, row in enumerate(rows)]

    ai_share_before_pct: float | None = None
    ai_share_after_pct: float | None = None
    ai_share_delta_pp: float | None = None
    if scope == "generativeAi":
        ai_before = (
            _extract_totals_metrics(ai_totals_before, "ai_totals_before", ai_scope=True)
            if ai_totals_before is not None
            else None
        )
        site_before = (
            _extract_totals_metrics(site_totals_before, "site_totals_before", ai_scope=False)
            if site_totals_before is not None
            else None
        )
        if ai_before is not None and site_before is not None:
            ai_ib, ai_cb = ai_before
            site_ib, site_cb = site_before
            if ai_ib > site_ib:
                raise ValueError(
                    f"ai_totals_before impressions ({ai_ib}) exceed site_totals_before impressions ({site_ib})"
                )
            if ai_cb is not None and site_cb is not None and ai_cb > site_cb:
                raise ValueError(
                    f"ai_totals_before clicks ({ai_cb}) exceed site_totals_before clicks ({site_cb})"
                )
            ai_share_before_pct = round(100.0 * ai_ib / site_ib, 2) if site_ib > 0 else None

        ai_after = (
            _extract_totals_metrics(ai_totals_after, "ai_totals_after", ai_scope=True)
            if ai_totals_after is not None
            else None
        )
        site_after = (
            _extract_totals_metrics(site_totals_after, "site_totals_after", ai_scope=False)
            if site_totals_after is not None
            else None
        )
        if ai_after is not None and site_after is not None:
            ai_ia, ai_ca = ai_after
            site_ia, site_ca = site_after
            if ai_ia > site_ia:
                raise ValueError(
                    f"ai_totals_after impressions ({ai_ia}) exceed site_totals_after impressions ({site_ia})"
                )
            if ai_ca is not None and site_ca is not None and ai_ca > site_ca:
                raise ValueError(
                    f"ai_totals_after clicks ({ai_ca}) exceed site_totals_after clicks ({site_ca})"
                )
            ai_share_after_pct = round(100.0 * ai_ia / site_ia, 2) if site_ia > 0 else None

        if ai_share_before_pct is not None and ai_share_after_pct is not None:
            ai_share_delta_pp = round(ai_share_after_pct - ai_share_before_pct, 2)

    bucket_counts = {b: 0 for b in BUCKETS}
    bucket_click_deltas = {b: 0 for b in BUCKETS}
    for page in classified:
        b = page["bucket"]
        bucket_counts[b] += 1
        bucket_click_deltas[b] += page["clicks_delta"]

    total_cb = sum(p["clicks_before"] for p in classified)
    total_ca = sum(p["clicks_after"] for p in classified)
    total_cd = total_ca - total_cb
    total_ib = sum(p["impressions_before"] for p in classified)
    total_ia = sum(p["impressions_after"] for p in classified)
    total_id = total_ia - total_ib

    loss_drivers = [
        (b, bucket_click_deltas[b])
        for b in ("POSITION", "CTR_AIO", "DEMAND")
        if bucket_click_deltas[b] < 0
    ]
    dominant_loss_driver = (
        min(loss_drivers, key=lambda item: (item[1], item[0]))[0]
        if loss_drivers
        else "NONE"
    )

    live_updates: list[dict[str, Any]] = []
    live_error: str | None = None
    if fetch_incidents:
        live_updates, live_error = fetch_google_search_incidents()
    if extra_incidents:
        live_updates.extend(parse_google_incidents_payload(extra_incidents))
    timeline = _merge_timeline(live_updates)

    overlay, warnings = _evaluate_timeline_overlay(
        timeline=timeline,
        baseline_start=b_start,
        baseline_end=b_end,
        compare_start=c_start,
        compare_end=c_end,
        live_fetched=bool(fetch_incidents or extra_incidents),
        live_fetch_error=live_error,
    )

    ai_window_unavailable = False
    if scope == "generativeAi":
        ai_avail_warnings, ai_window_unavailable = _evaluate_ai_availability_warnings(
            baseline_start=b_start,
            baseline_end=b_end,
            compare_start=c_start,
            compare_end=c_end,
        )
        warnings.extend(ai_avail_warnings)

    losing_pages = sorted(
        (p for p in classified if p["clicks_delta"] < 0),
        key=lambda p: (p["clicks_delta"], -p["clicks_before"], p["url"]),
    )[:top_n]

    recommended_actions = _build_recommended_actions(
        bucket_counts=bucket_counts,
        bucket_click_deltas=bucket_click_deltas,
        warnings=warnings,
        active_or_upcoming=overlay["active_or_upcoming_updates"],
        scope=scope,
        ai_window_unavailable=ai_window_unavailable,
    )

    summary: dict[str, Any] = {
        "total_pages": len(classified),
        "total_clicks_before": total_cb,
        "total_clicks_after": total_ca,
        "total_clicks_delta": total_cd,
        "total_clicks_delta_pct": _pct_delta(total_cb, total_ca),
        "total_impressions_before": total_ib,
        "total_impressions_after": total_ia,
        "total_impressions_delta": total_id,
        "total_impressions_delta_pct": _pct_delta(total_ib, total_ia),
        "bucket_counts": bucket_counts,
        "bucket_click_deltas": bucket_click_deltas,
        "dominant_loss_driver": dominant_loss_driver,
    }
    report: dict[str, Any] = {
        "ok": True,
        "summary": summary,
        "timeline_overlay": overlay,
        "warnings": warnings,
        "top_losing_pages": losing_pages,
        "recommended_actions": recommended_actions,
        "pages": classified,
    }
    if scope == "generativeAi":
        includes_brand = norm_branded_cls != "NON_BRANDED"
        summary["scope"] = "generativeAi"
        summary["includes_brand_searches"] = includes_brand
        summary["ai_share_before_pct"] = ai_share_before_pct
        summary["ai_share_after_pct"] = ai_share_after_pct
        summary["ai_share_delta_pp"] = ai_share_delta_pp
        report["scope"] = "generativeAi"
        report["includes_brand_searches"] = includes_brand
        report["ai_scope_note"] = _ai_scope_note(includes_brand)
        report["ai_share_before_pct"] = ai_share_before_pct
        report["ai_share_after_pct"] = ai_share_after_pct
        report["ai_share_delta_pp"] = ai_share_delta_pp
    if norm_search_type is not None:
        summary["search_type"] = norm_search_type
        report["search_type"] = norm_search_type
    if norm_branded_cls is not None:
        summary["branded_classification"] = norm_branded_cls
        report["branded_classification"] = norm_branded_cls
    if any("branded_classification" in p for p in classified):
        b_groups: dict[str, dict[str, int]] = {}
        for p in classified:
            cls_key = p.get("branded_classification") or "UNCLASSIFIED"
            g = b_groups.setdefault(
                cls_key,
                {
                    "pages": 0,
                    "clicks_before": 0,
                    "clicks_after": 0,
                    "clicks_delta": 0,
                    "impressions_before": 0,
                    "impressions_after": 0,
                },
            )
            g["pages"] += 1
            g["clicks_before"] += p["clicks_before"]
            g["clicks_after"] += p["clicks_after"]
            g["clicks_delta"] += p["clicks_delta"]
            g["impressions_before"] += p["impressions_before"]
            g["impressions_after"] += p["impressions_after"]
        summary["branded_breakdown"] = b_groups
    return report


def _render_md(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# GSC Core-Update Delta Classification",
        "",
        f"- Pages analyzed: {s['total_pages']}",
        f"- Clicks: {s['total_clicks_before']} -> {s['total_clicks_after']} ({s['total_clicks_delta']:+d}, {_fmt_pct(s['total_clicks_delta_pct'])})",
        f"- Impressions: {s['total_impressions_before']} -> {s['total_impressions_after']} ({s['total_impressions_delta']:+d}, {_fmt_pct(s['total_impressions_delta_pct'])})",
        f"- Dominant loss driver: **{s['dominant_loss_driver']}**",
        f"- Timeline source: `{report['timeline_overlay']['source']}`",
    ]
    if report.get("scope") == "generativeAi":
        before_s = (
            f"{report['ai_share_before_pct']:.2f}%"
            if report.get("ai_share_before_pct") is not None
            else "n/a"
        )
        after_s = (
            f"{report['ai_share_after_pct']:.2f}%"
            if report.get("ai_share_after_pct") is not None
            else "n/a"
        )
        delta_s = (
            f"{report['ai_share_delta_pp']:+.2f} pp"
            if report.get("ai_share_delta_pp") is not None
            else "n/a"
        )
        includes_brand = report.get("includes_brand_searches", True)
        brand_clause = (
            "includes branded searches"
            if includes_brand
            else "NON_BRANDED only (excludes branded searches)"
        )
        lines.append(f"- Scope: `generativeAi` ({brand_clause}; no position metric)")
        lines.append(f"- AI share of site impressions: {before_s} -> {after_s} ({delta_s})")
    lines.append("")
    if report["warnings"]:
        lines.append("## Warnings")
        lines.append("")
        for w in report["warnings"]:
            code_clean = str(w["code"]).replace("`", "")
            lines.append(f"- **[{md(str(w.get('severity', 'warning')).upper())}]** `{code_clean}`: {md(w['message'])}")
        lines.append("")

    lines.extend(
        [
            "## Bucket Summary",
            "",
            "| Bucket | Pages | Click Delta |",
            "| --- | ---: | ---: |",
        ]
    )
    for b in BUCKETS:
        lines.append(f"| {b} | {s['bucket_counts'][b]} | {s['bucket_click_deltas'][b]:+d} |")
    lines.append("")

    lines.append("## Top Losing Pages")
    lines.append("")
    if not report["top_losing_pages"]:
        lines.append("No pages lost clicks in this comparison window.")
    else:
        lines.extend(
            [
                "| URL | Bucket | Clicks Before | Clicks After | Click Delta | Impr Delta % | Pos Before -> After |",
                "| --- | --- | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for p in report["top_losing_pages"]:
            if p["position_before"] is not None and p["position_after"] is not None:
                pos_cell = f"{p['position_before']:.1f} -> {p['position_after']:.1f} ({p['position_delta']:+.1f})"
            else:
                pos_cell = "n/a (generativeAi)"
            lines.append(
                f"| {md(p['url'])} | `{p['bucket']}` | {p['clicks_before']} | {p['clicks_after']} | "
                f"{p['clicks_delta']:+d} | {_fmt_pct(p['impressions_delta_pct'])} | {pos_cell} |"
            )
    lines.append("")

    lines.append("## Top 3 Recommended Actions")
    lines.append("")
    for act in report["recommended_actions"]:
        lines.append(
            f"{act['rank']}. **[{md(act['bucket'])}]** {md(act['title'])} — {md(act['action'])}"
        )
    return "\n".join(lines) + "\n"


def _render_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO(newline="")
    fields = [
        "url",
        "bucket",
        "clicks_before",
        "clicks_after",
        "clicks_delta",
        "clicks_delta_pct",
        "impressions_before",
        "impressions_after",
        "impressions_delta",
        "impressions_delta_pct",
        "ctr_before_pct",
        "ctr_after_pct",
        "ctr_delta_pp",
        "position_before",
        "position_after",
        "position_delta",
        "reason",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in report["pages"]:
        writer.writerow(row)
    return buf.getvalue()


def configure(parser) -> None:
    parser.add_argument(
        "input_path",
        type=Path,
        help="GSC Compare Pages CSV export or normalized JSON file",
    )
    parser.add_argument("--baseline-start", help="Baseline window start date YYYY-MM-DD")
    parser.add_argument("--baseline-end", help="Baseline window end date YYYY-MM-DD")
    parser.add_argument("--compare-start", help="Comparison window start date YYYY-MM-DD")
    parser.add_argument("--compare-end", help="Comparison window end date YYYY-MM-DD")
    parser.add_argument(
        "--top",
        type=int,
        default=20,
        help="Max losing pages to include in top_losing_pages (default: 20)",
    )
    parser.add_argument(
        "--scope",
        choices=ALLOWED_SCOPES,
        default="overall",
        help="GSC traffic scope: overall (default) or generativeAi (no position metric)",
    )
    parser.add_argument(
        "--search-type",
        choices=ALLOWED_SEARCH_TYPES,
        default=None,
        help="Optional GSC searchType metadata (e.g., web, webMultimodal, image, video, news, discover)",
    )
    parser.add_argument(
        "--fetch-incidents",
        action="store_true",
        help="Optionally fetch live Google Search Status Dashboard incidents.json (offline by default)",
    )
    report_options(parser, csv=True)


def run(args) -> int:
    scope = getattr(args, "scope", "overall")
    rows, inferred = load_gsc_delta_file(args.input_path, scope=scope)
    report = classify_gsc_delta(
        rows,
        baseline_start=args.baseline_start or inferred.get("baseline_start"),
        baseline_end=args.baseline_end or inferred.get("baseline_end"),
        compare_start=args.compare_start or inferred.get("compare_start"),
        compare_end=args.compare_end or inferred.get("compare_end"),
        top_n=args.top,
        fetch_incidents=args.fetch_incidents,
        scope=scope,
        search_type=getattr(args, "search_type", None) or inferred.get("search_type"),
        branded_classification=inferred.get("branded_classification"),
        ai_totals_before=inferred.get("ai_totals_before"),
        ai_totals_after=inferred.get("ai_totals_after"),
        site_totals_before=inferred.get("site_totals_before"),
        site_totals_after=inferred.get("site_totals_after"),
    )
    emit(
        args,
        report,
        _render_md(report),
        _render_csv(report),
        inputs=(args.input_path,),
    )
    return 0
