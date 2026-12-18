"""Standalone offline GSC Core-Update Delta Classifier for geo-seo-mcp."""

import csv
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import io
import math
import re

POSITION_DROP_THRESHOLD = 1.5
_POSITION_DROP_THRESHOLD_DEC = Decimal("1.5")
DEMAND_DROP_RATIO = -0.20
BUCKETS = ("POSITION", "DEMAND", "CTR_AIO", "GAIN", "FLAT", "MIXED")
VALID_SCOPES = ("overall", "generativeAi")
VALID_SEARCH_TYPES = ("web", "webMultimodal", "image", "video", "news", "discover", "googleNews")
ALLOWED_SEARCH_TYPES = VALID_SEARCH_TYPES
VALID_BRANDED_CLASSIFICATIONS = ("BRANDED", "NON_BRANDED")
AI_DATA_START = "2026-05-18"
_AI_DATA_START_DATE = date(2026, 5, 18)
_MAX_SAFE_INT = 1_000_000_000_000_000
_MAX_SAFE_POSITION = 10_000.0
_FORBIDDEN_AI_POSITION_KEYS = frozenset(
    {
        "position",
        "position_before",
        "position_after",
        "position_delta",
        "avg_position",
        "average_position",
        "averageposition",
        "avgposition",
        "pos",
        "pos_before",
        "pos_after",
        "avg_position_before",
        "avg_position_after",
        "average_position_before",
        "average_position_after",
    }
)
_FORBIDDEN_AI_POSITION_CSV_RE = re.compile(
    r"(?:^|[\s_-])(?:(?:avg|average)[\s_-]*)?position(?:[\s_-]*(?:before|after|delta))?(?:$|[\s_-])"
    r"|(?:^|[\s_-])pos(?:[\s_-]*(?:before|after|delta))?(?:$|[\s_-])",
    re.I,
)
_DIMENSION_KEYS = frozenset({"page", "url", "query"})
REQUIRED_ROW_METRICS = (
    "clicks_before",
    "clicks_after",
    "impressions_before",
    "impressions_after",
    "position_before",
    "position_after",
)
REQUIRED_AI_ROW_METRICS = (
    "clicks_before",
    "clicks_after",
    "impressions_before",
    "impressions_after",
)
GOOGLE_STATUS_INCIDENTS_URL = "https://status.search.google.com/incidents.json"

BUILTIN_SEARCH_UPDATES = (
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


def _pct_delta(before, after):
    if before <= 0:
        return None
    try:
        return round(100.0 * (after - before) / before, 1)
    except OverflowError as exc:
        raise ValueError("Metric value out of range for percentage calculation") from exc


def _fmt_pct(value, fallback="n/a"):
    if value is None:
        return fallback
    return f"{value:+.1f}%"


def _parse_iso_date(value, label):
    if value is None:
        return None
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{label} must be YYYY-MM-DD")
    text = value.strip()
    if not text:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError(f"{label} must be YYYY-MM-DD")
    return date.fromisoformat(text)


def _parse_int(val, label):
    if val is None:
        raise ValueError(f"Missing required integer for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, int):
        if val < 0:
            raise ValueError(f"{label} must be >= 0")
        if val > _MAX_SAFE_INT:
            raise ValueError(f"{label} exceeds maximum safe integer ({_MAX_SAFE_INT})")
        return val
    if isinstance(val, float):
        if not math.isfinite(val) or val < 0.0 or not val.is_integer():
            raise ValueError(f"{label} must be a finite non-negative integer, got {val!r}")
        if val > _MAX_SAFE_INT:
            raise ValueError(f"{label} exceeds maximum safe integer ({_MAX_SAFE_INT})")
        return int(val)
    if not isinstance(val, str):
        raise ValueError(f"Invalid integer for {label}")
    cleaned = val.strip().replace(",", "")
    if not cleaned:
        raise ValueError(f"Missing required integer for {label}")
    if cleaned.startswith("-"):
        raise ValueError(f"{label} must be >= 0")
    try:
        dec = Decimal(cleaned)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError(f"Invalid integer for {label}") from exc
    if not dec.is_finite() or dec < 0 or dec > _MAX_SAFE_INT:
        raise ValueError(f"{label} must be a finite non-negative integer <= {_MAX_SAFE_INT}")
    if dec != dec.to_integral_value():
        raise ValueError(f"{label} must be a finite non-negative integer")
    return int(dec)


def _parse_float(val, label):
    if val is None:
        raise ValueError(f"Missing required number for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, (int, float)):
        try:
            fval = float(val)
        except OverflowError as exc:
            raise ValueError(f"{label} number overflow") from exc
        if not math.isfinite(fval) or fval < 0.0 or fval > _MAX_SAFE_POSITION:
            raise ValueError(f"{label} must be a finite number between 0 and {_MAX_SAFE_POSITION}")
        return fval
    if not isinstance(val, str):
        raise ValueError(f"Invalid number for {label}")
    text = val.strip().replace(",", "")
    if not text:
        raise ValueError(f"Missing required number for {label}")
    try:
        fval = float(text)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid number for {label}") from exc
    if not math.isfinite(fval) or fval < 0.0 or fval > _MAX_SAFE_POSITION:
        raise ValueError(f"{label} must be a finite number between 0 and {_MAX_SAFE_POSITION}")
    return fval


def _select_before_after_cols(fieldnames, metric, optional=False):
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

    inferred = {}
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
    return c2, c1, inferred


def _normalize_branded_classification(value, label="branded_classification"):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be one of {VALID_BRANDED_CLASSIFICATIONS}")
    cleaned = re.sub(r"[\s-]+", "_", value.strip().upper())
    if not cleaned:
        return None
    if cleaned not in VALID_BRANDED_CLASSIFICATIONS:
        raise ValueError(f"{label} must be one of {VALID_BRANDED_CLASSIFICATIONS}")
    return cleaned


def _resolve_branded_classification(mapping, label=""):
    has_snake = "branded_classification" in mapping and mapping["branded_classification"] is not None
    has_camel = "brandedClassification" in mapping and mapping["brandedClassification"] is not None
    prefix = f"{label}." if label else ""
    v_snake = (
        _normalize_branded_classification(mapping["branded_classification"], f"{prefix}branded_classification")
        if has_snake
        else None
    )
    v_camel = (
        _normalize_branded_classification(mapping["brandedClassification"], f"{prefix}brandedClassification")
        if has_camel
        else None
    )
    if v_snake is not None and v_camel is not None and v_snake != v_camel:
        raise ValueError(
            f"{prefix}branded_classification ({v_snake}) conflicts with {prefix}brandedClassification ({v_camel})"
        )
    return v_snake if v_snake is not None else v_camel


def _parse_csv(text, scope="overall"):
    raw_reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        header = next(raw_reader)
    except StopIteration as exc:
        raise ValueError("Empty CSV header") from exc
    if not header or not any(h.strip() for h in header):
        raise ValueError("Empty CSV header")
    fieldnames = [h for h in header]
    field_map = {name.strip().casefold(): name for name in fieldnames if name.strip()}
    url_col = (
        field_map.get("url")
        or field_map.get("top pages")
        or field_map.get("page")
        or field_map.get("pages")
    )
    if not url_col:
        raise ValueError("CSV missing Top pages / Page / url column")

    c_before, c_after, win_c = _select_before_after_cols(fieldnames, "clicks")
    i_before, i_after, win_i = _select_before_after_cols(fieldnames, "impressions")
    if scope == "generativeAi":
        pos_cols = [
            name
            for name in fieldnames
            if name and (_is_forbidden_ai_position_key(name) or _FORBIDDEN_AI_POSITION_CSV_RE.search(name))
        ]
        if pos_cols:
            raise ValueError(
                f"position_leak: generativeAi CSV must not contain position columns: {pos_cols}"
            )
        p_before = p_after = None
        win_p = {}
        if not (c_before and c_after and i_before and i_after):
            raise ValueError("CSV missing before/after Clicks or Impressions columns")
    else:
        p_before, p_after, win_p = _select_before_after_cols(fieldnames, "position")
        if not (c_before and c_after and i_before and i_after and p_before and p_after):
            raise ValueError("CSV missing before/after Clicks, Impressions, or Position columns")

    col_idx = {name: idx for idx, name in enumerate(fieldnames)}
    bc_col = (
        field_map.get("branded_classification")
        or field_map.get("brandedclassification")
        or field_map.get("branded classification")
    )
    expected_len = len(fieldnames)
    inferred = win_c or win_i or win_p or {}
    rows = []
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
        if not url:
            raise ValueError(f"CSV row {line_no} missing url")
        entry = {
            "url": url,
            "clicks_before": _parse_int(raw_cells[col_idx[c_before]], f"row {line_no} clicks_before"),
            "clicks_after": _parse_int(raw_cells[col_idx[c_after]], f"row {line_no} clicks_after"),
            "impressions_before": _parse_int(raw_cells[col_idx[i_before]], f"row {line_no} impressions_before"),
            "impressions_after": _parse_int(raw_cells[col_idx[i_after]], f"row {line_no} impressions_after"),
        }
        if scope != "generativeAi":
            entry["position_before"] = _parse_float(
                raw_cells[col_idx[p_before]], f"row {line_no} position_before"
            )
            entry["position_after"] = _parse_float(
                raw_cells[col_idx[p_after]], f"row {line_no} position_after"
            )
        if bc_col is not None:
            bc_val = _normalize_branded_classification(
                raw_cells[col_idx[bc_col]], f"row {line_no} branded_classification"
            )
            if bc_val is not None:
                entry["branded_classification"] = bc_val
        rows.append(entry)
    if not rows:
        raise ValueError("CSV contains no data rows")
    return rows, inferred


def _validated_end_date(start_raw, end_raw):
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


def _parse_incidents(payload):
    if not isinstance(payload, list):
        return []
    out = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        desc = str(item.get("external_desc") or "").strip()
        begin = str(item.get("begin") or "").strip()
        end = str(item.get("end") or "").strip()
        if not desc or not begin:
            continue
        bm = _ISO_DATE_RE.search(begin)
        if not bm:
            continue
        start_date = bm.group(1)
        try:
            start_dt = date.fromisoformat(start_date)
        except ValueError:
            continue
        em = _ISO_DATE_RE.search(end) if end else None
        end_date = None
        if em:
            candidate_end = em.group(1)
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
        elif "update" in low:
            category = "other"
        else:
            continue
        out.append(
            {
                "id": str(item.get("id") or f"live-{category}-{start_date}"),
                "name": desc[:140],
                "category": category,
                "start_date": start_date,
                "end_date": end_date,
                "status": "completed" if end_date else "rolling",
                "announced_date": start_date,
                "source": "supplied_incidents",
            }
        )
    return out


def _merge_timeline(extra_updates=None):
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

        matched = None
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


def _window_overlaps_update(win_start, win_end, u_start, u_end):
    if win_start is None and win_end is None:
        return False
    eff_start = win_start if win_start is not None else win_end
    eff_end = win_end if win_end is not None else win_start
    return eff_end >= u_start and (u_end is None or eff_start <= u_end)


def _find_clean_baseline_end(candidate, intervals):
    current = candidate
    changed = True
    while changed:
        changed = False
        for iv_start, iv_end in intervals:
            if current >= iv_start and (iv_end is None or current <= iv_end):
                current = iv_start - timedelta(days=1)
                changed = True
    return current


def _is_forbidden_ai_position_key(key):
    if not isinstance(key, str):
        return False
    norm = re.sub(r"[\s\-]+", "_", key.strip().casefold())
    return norm in _FORBIDDEN_AI_POSITION_KEYS


def _find_position_leak_key(obj):
    if not isinstance(obj, dict):
        return None
    for key in obj:
        if _is_forbidden_ai_position_key(key):
            return key
    return None


def _check_dimensionless_obj(obj, label):
    if "keys" in obj and obj["keys"] is not None:
        raw_keys = obj["keys"]
        if not isinstance(raw_keys, list) or len(raw_keys) > 0:
            raise ValueError(f"{label} must be dimensionless property totals (non-empty keys disallowed)")
    for key in obj:
        if isinstance(key, str) and key.strip().casefold() in _DIMENSION_KEYS:
            raise ValueError(f"{label} must be dimensionless property totals (dimension key {key!r} disallowed)")


def _parse_totals_obj(val, label, *, reject_position=False):
    if val is None:
        return None
    if not isinstance(val, dict):
        raise ValueError(f"{label} must be an object")
    if val.get("ok") is False or (val.get("error") is not None and val.get("error") is not False and str(val.get("error")).strip()):
        raise ValueError(f"{label} contains an upstream GSC error")
    if reject_position:
        leak_key = _find_position_leak_key(val)
        if leak_key is not None:
            raise ValueError(
                f"position_leak: {label} must not contain '{leak_key}' for scope=generativeAi"
            )
    _check_dimensionless_obj(val, label)

    if "rows" in val:
        rows = val["rows"]
        if not isinstance(rows, list):
            raise ValueError(f"{label}.rows must be a list")
        if len(rows) == 0:
            return {"clicks": 0, "impressions": 0}
        if len(rows) > 1:
            raise ValueError(
                f"{label} must be dimensionless (at most 1 property-level row), got {len(rows)} rows"
            )
        row = rows[0]
        if not isinstance(row, dict):
            raise ValueError(f"{label}.rows[0] must be an object")
        if reject_position:
            leak_key = _find_position_leak_key(row)
            if leak_key is not None:
                raise ValueError(
                    f"position_leak: {label}.rows[0] must not contain '{leak_key}' for scope=generativeAi"
                )
        _check_dimensionless_obj(row, f"{label}.rows[0]")
        has_clicks = "clicks" in row and row["clicks"] is not None
        has_impr = "impressions" in row and row["impressions"] is not None
        if not has_clicks and not has_impr:
            raise ValueError(f"{label}.rows[0] must include clicks and/or impressions")
        clicks = _parse_int(row["clicks"], f"{label}.rows[0].clicks") if has_clicks else None
        impr = _parse_int(row["impressions"], f"{label}.rows[0].impressions") if has_impr else None
        return {"clicks": clicks, "impressions": impr}

    has_clicks = "clicks" in val and val["clicks"] is not None
    has_impr = "impressions" in val and val["impressions"] is not None
    if not has_clicks and not has_impr:
        raise ValueError(f"{label} must include clicks and/or impressions")
    clicks = _parse_int(val["clicks"], f"{label}.clicks") if has_clicks else None
    impr = _parse_int(val["impressions"], f"{label}.impressions") if has_impr else None
    return {"clicks": clicks, "impressions": impr}


def _safe_share_pct(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    try:
        val = 100.0 * numerator / denominator
    except OverflowError as exc:
        raise ValueError("Metric value out of range for share calculation") from exc
    if not math.isfinite(val):
        raise ValueError("Non-finite share percentage")
    return round(val, 2)


def _classify_ai_window_availability(win_start, win_end):
    if win_start is None and win_end is None:
        return "unknown"
    if win_end is not None and win_end < _AI_DATA_START_DATE:
        return "unavailable"
    if win_start is not None and win_start < _AI_DATA_START_DATE:
        return "straddling"
    return "available"


def _classify_row(item, idx, scope="overall"):
    if not isinstance(item, dict):
        raise ValueError(f"rows[{idx}] must be an object")
    url = str(item.get("url") or "").strip()
    if not url:
        raise ValueError(f"rows[{idx}] missing url")

    if scope == "generativeAi":
        leak_key = _find_position_leak_key(item)
        if leak_key is not None:
            raise ValueError(
                f"position_leak: rows[{idx}] contains '{leak_key}', "
                "which is invalid for scope=generativeAi"
            )
        for key in REQUIRED_AI_ROW_METRICS:
            if key not in item or item[key] is None:
                raise ValueError(f"rows[{idx}] missing required field {key}")
    else:
        for key in REQUIRED_ROW_METRICS:
            if key not in item or item[key] is None:
                raise ValueError(f"rows[{idx}] missing required field {key}")

    cb = _parse_int(item["clicks_before"], f"rows[{idx}].clicks_before")
    ca = _parse_int(item["clicks_after"], f"rows[{idx}].clicks_after")
    ib = _parse_int(item["impressions_before"], f"rows[{idx}].impressions_before")
    ia = _parse_int(item["impressions_after"], f"rows[{idx}].impressions_after")

    if scope == "generativeAi":
        pb = None
        pa = None
        pos_delta_dec = None
        position_delta = None
        has_both_pos = False
        pos_worsened = False
    else:
        pb = _parse_float(item["position_before"], f"rows[{idx}].position_before")
        pa = _parse_float(item["position_after"], f"rows[{idx}].position_after")
        pos_delta_dec = Decimal(str(pa)) - Decimal(str(pb))
        position_delta = round(float(pos_delta_dec), 2)
        has_both_pos = pb > 0.0 and pa > 0.0
        pos_worsened = has_both_pos and pos_delta_dec >= _POSITION_DROP_THRESHOLD_DEC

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
            if scope == "generativeAi":
                reason = (
                    f"AI search clicks dropped {clicks_delta} ({_fmt_pct(clicks_delta_pct)}) "
                    f"and impressions fell {_fmt_pct(impressions_delta_pct)} (<= -20%)."
                )
            else:
                reason = (
                    f"Clicks dropped {clicks_delta} while position held within {POSITION_DROP_THRESHOLD} spots "
                    f"({pb:.1f} -> {pa:.1f}), and impressions fell {_fmt_pct(impressions_delta_pct)} (<= -20%)."
                )
        elif ctr_declined:
            bucket = "CTR_AIO"
            if scope == "generativeAi":
                reason = (
                    f"AI search clicks dropped {clicks_delta} while impressions stayed > -20% "
                    f"({_fmt_pct(impressions_delta_pct)}) and CTR declined "
                    f"({ctr_before_pct:.2f}% -> {ctr_after_pct:.2f}%)."
                )
            else:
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
            if scope == "generativeAi":
                reason = (
                    f"AI search clicks dropped {clicks_delta} while impressions shifted "
                    f"{_fmt_pct(impressions_delta_pct)} and {ctr_note}."
                )
            else:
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
            if scope == "generativeAi":
                reason = (
                    f"AI search clicks flat (0) while impressions ({_fmt_pct(impressions_delta_pct)}) "
                    "shifted materially."
                )
            else:
                reason = (
                    f"Clicks flat (0) while impressions ({_fmt_pct(impressions_delta_pct)}) "
                    f"or position ({position_delta:+.2f}) shifted materially."
                )
        else:
            bucket = "FLAT"
            reason = (
                "AI search clicks and impressions remained stable."
                if scope == "generativeAi"
                else "Clicks, impressions, and average position remained stable."
            )

    row_bc = _resolve_branded_classification(item, f"rows[{idx}]")
    out = {
        "url": url,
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
        "position_before": round(pb, 2) if pb is not None else None,
        "position_after": round(pa, 2) if pa is not None else None,
        "position_delta": position_delta,
        "reason": reason,
    }
    if row_bc is not None:
        out["branded_classification"] = row_bc
    return out


def _norm_search_type(val, label="search_type"):
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{label} must be one of {VALID_SEARCH_TYPES}")
    cleaned = val.strip()
    if cleaned not in VALID_SEARCH_TYPES:
        raise ValueError(f"Unsupported {label} {val!r}; expected one of {VALID_SEARCH_TYPES}")
    return cleaned


def _resolve_search_type(mapping, label=""):
    has_snake = "search_type" in mapping and mapping["search_type"] is not None
    has_camel = "searchType" in mapping and mapping["searchType"] is not None
    prefix = f"{label}." if label else ""
    v_snake = _norm_search_type(mapping["search_type"], f"{prefix}search_type") if has_snake else None
    v_camel = _norm_search_type(mapping["searchType"], f"{prefix}searchType") if has_camel else None
    if v_snake is not None and v_camel is not None and v_snake != v_camel:
        raise ValueError(f"{prefix}search_type ({v_snake}) conflicts with {prefix}searchType ({v_camel})")
    return v_snake if v_snake is not None else v_camel


def classify_gsc_delta(
    rows=None,
    csv_text=None,
    baseline_start=None,
    baseline_end=None,
    compare_start=None,
    compare_end=None,
    top_n=20,
    incidents=None,
    scope="overall",
    search_type=None,
    searchType=None,
    ai_totals_before=None,
    ai_totals_after=None,
    site_totals_before=None,
    site_totals_after=None,
    branded_classification=None,
    brandedClassification=None,
):
    """Classify GSC Compare Pages click deltas offline with Google Search Status Dashboard overlay."""
    if not isinstance(scope, str) or scope not in VALID_SCOPES:
        raise ValueError(f"scope must be one of {VALID_SCOPES}")
    top_search_type = _resolve_search_type(
        {
            "search_type": search_type,
            "searchType": searchType,
        }
    )
    top_bc = _resolve_branded_classification(
        {
            "branded_classification": branded_classification,
            "brandedClassification": brandedClassification,
        }
    )
    if rows is None and csv_text is None:
        raise ValueError("Provide either rows or csv_text")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 1:
        raise ValueError("top_n must be a positive integer")

    ai_tb = _parse_totals_obj(ai_totals_before, "ai_totals_before", reject_position=True)
    ai_ta = _parse_totals_obj(ai_totals_after, "ai_totals_after", reject_position=True)
    site_tb = _parse_totals_obj(site_totals_before, "site_totals_before", reject_position=False)
    site_ta = _parse_totals_obj(site_totals_after, "site_totals_after", reject_position=False)

    for period, ai_t, site_t in (("before", ai_tb, site_tb), ("after", ai_ta, site_ta)):
        if ai_t is not None and site_t is not None:
            if (
                ai_t["impressions"] is not None
                and site_t["impressions"] is not None
                and ai_t["impressions"] > site_t["impressions"]
            ):
                raise ValueError(
                    f"ai_totals_{period}.impressions ({ai_t['impressions']}) exceeds "
                    f"site_totals_{period}.impressions ({site_t['impressions']})"
                )
            if (
                ai_t["clicks"] is not None
                and site_t["clicks"] is not None
                and ai_t["clicks"] > site_t["clicks"]
            ):
                raise ValueError(
                    f"ai_totals_{period}.clicks ({ai_t['clicks']}) exceeds "
                    f"site_totals_{period}.clicks ({site_t['clicks']})"
                )

    inferred = {}
    input_rows = []
    if csv_text is not None:
        parsed_rows, inferred = _parse_csv(csv_text, scope=scope)
        input_rows.extend(parsed_rows)
    if rows is not None:
        input_rows.extend(rows)
    if not input_rows:
        raise ValueError("No GSC comparison rows provided")

    b_start = _parse_iso_date(baseline_start or inferred.get("baseline_start"), "baseline_start")
    b_end = _parse_iso_date(baseline_end or inferred.get("baseline_end"), "baseline_end")
    c_start = _parse_iso_date(compare_start or inferred.get("compare_start"), "compare_start")
    c_end = _parse_iso_date(compare_end or inferred.get("compare_end"), "compare_end")
    if b_start and b_end and b_start > b_end:
        raise ValueError("baseline_start must be <= baseline_end")
    if c_start and c_end and c_start > c_end:
        raise ValueError("compare_start must be <= compare_end")

    classified = [_classify_row(r, i, scope=scope) for i, r in enumerate(input_rows)]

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

    supplied = _parse_incidents(incidents) if incidents else []
    timeline = _merge_timeline(supplied)

    warnings = []
    overlapping_baseline = []
    overlapping_compare = []
    active_or_upcoming = []

    rollout_intervals = []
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

        if _window_overlaps_update(b_start, b_end, u_start, u_end):
            overlapping_baseline.append(upd)
            clean_cutoff = _find_clean_baseline_end(u_start - timedelta(days=1), rollout_intervals).isoformat()
            end_label = upd.get("end_date") or "rolling"
            if b_start is not None and b_end is not None:
                base_label = f"Baseline window {b_start.isoformat()}..{b_end.isoformat()}"
            elif b_end is not None:
                base_label = f"Baseline end date {b_end.isoformat()}"
            else:
                base_label = f"Baseline start date {b_start.isoformat()}"
            warnings.append(
                {
                    "code": "baseline_overlaps_update_window",
                    "severity": "warning",
                    "update_id": upd["id"],
                    "update_name": upd["name"],
                    "update_status": status,
                    "update_start_date": raw_start,
                    "update_end_date": upd.get("end_date"),
                    "baseline_start": b_start.isoformat() if b_start else None,
                    "baseline_end": b_end.isoformat() if b_end else None,
                    "recommended_baseline_end": clean_cutoff,
                    "message": (
                        f"{base_label} falls inside or overlaps {upd['name']} ({raw_start}..{end_label}). "
                        f"Re-export a clean pre-update baseline ending on or before {clean_cutoff}."
                    ),
                }
            )

        if _window_overlaps_update(c_start, c_end, u_start, u_end):
            overlapping_compare.append(upd)

    ai_unavailable_windows = []
    ai_straddling_windows = []
    if scope == "generativeAi":
        b_avail = _classify_ai_window_availability(b_start, b_end)
        c_avail = _classify_ai_window_availability(c_start, c_end)
        if b_avail == "unavailable":
            ai_unavailable_windows.append("baseline")
        elif b_avail == "straddling":
            ai_straddling_windows.append("baseline")
        if c_avail == "unavailable":
            ai_unavailable_windows.append("compare")
        elif c_avail == "straddling":
            ai_straddling_windows.append("compare")

        if ai_unavailable_windows:
            win_list = ", ".join(ai_unavailable_windows)
            warnings.append(
                {
                    "code": "ai_window_before_data_availability",
                    "severity": "warning",
                    "ai_data_start": AI_DATA_START,
                    "affected_windows": list(ai_unavailable_windows),
                    "message": (
                        f"The {win_list} window(s) fall entirely before GSC generativeAi data availability "
                        f"({AI_DATA_START}); ordinary change recommendations are suppressed."
                    ),
                }
            )
        elif ai_straddling_windows:
            win_list = ", ".join(ai_straddling_windows)
            warnings.append(
                {
                    "code": "ai_data_before_start",
                    "severity": "warning",
                    "ai_data_start": AI_DATA_START,
                    "affected_windows": list(ai_straddling_windows),
                    "message": (
                        f"The {win_list} window(s) straddle GSC generativeAi data availability "
                        f"({AI_DATA_START}); baseline/compare totals may be partial."
                    ),
                }
            )

    actions = []
    overlap_warnings = [w for w in warnings if w["code"] == "baseline_overlaps_update_window"]
    if ai_unavailable_windows:
        win_list = ", ".join(ai_unavailable_windows)
        actions.append(
            {
                "bucket": "AI_DATA_AVAILABILITY",
                "priority": "high",
                "title": "Re-export generativeAi windows on or after 2026-05-18",
                "impacted_pages": len(classified),
                "click_delta": total_cd,
                "action": (
                    f"The {win_list} window(s) end before GSC generativeAi availability ({AI_DATA_START}). "
                    f"Re-export both baseline and compare windows starting on or after {AI_DATA_START} "
                    "before acting on AI search delta recommendations."
                ),
            }
        )
    else:
        if overlap_warnings:
            earliest = min(overlap_warnings, key=lambda w: w["recommended_baseline_end"])
            actions.append(
                {
                    "bucket": "BASELINE_HYGIENE",
                    "priority": "high",
                    "title": "Re-export clean pre-update baseline",
                    "impacted_pages": len(classified),
                    "click_delta": total_cd,
                    "action": (
                        f"Your baseline overlaps {earliest['update_name']} ({earliest['update_start_date']}). "
                        f"Re-export GSC Compare with baseline ending on or before {earliest['recommended_baseline_end']} "
                        "before making structural content changes."
                    ),
                }
            )

        if scope == "generativeAi":
            playbooks = {
                "POSITION": (
                    "Audit ranking drops on top POSITION losers",
                    "Inspect top POSITION-bucket pages.",
                ),
                "CTR_AIO": (
                    "Defend AI search CTR on CTR_AIO pages",
                    "AI search clicks and CTR declined while AI impressions held within -20% "
                    "(scope=generativeAi reports clicks, impressions, and CTR only, without average position) — "
                    "strengthen above-the-fold BLUF answer capsules, original data tables, clear entity Schema.org "
                    "markup, and track AI citation share alongside GSC clicks.",
                ),
                "DEMAND": (
                    "Verify AI search impression demand before rewriting DEMAND-drop pages",
                    "AI search impressions fell >=20% alongside clicks (scope=generativeAi reports no average "
                    "position) — confirm seasonal or query-mix demand shifts in AI search before altering copy, "
                    "and expand into adjacent rising queries.",
                ),
            }
            mixed_action = (
                "AI search clicks dipped without a >=20% impression drop or measured CTR decline "
                "(scope=generativeAi reports clicks, impressions, and CTR only) — inspect AI query-level "
                "impression shifts before making structural rewrites."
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
            mixed_action = (
                "Clicks dipped without a large position drop, >=20% demand drop, or measured CTR decline — "
                "inspect query-level impression shifts in GSC before attributing losses to AI Overviews."
            )

        loss_buckets = [
            ("POSITION", bucket_counts["POSITION"], bucket_click_deltas["POSITION"]),
            ("CTR_AIO", bucket_counts["CTR_AIO"], bucket_click_deltas["CTR_AIO"]),
            ("DEMAND", bucket_counts["DEMAND"], bucket_click_deltas["DEMAND"]),
        ]
        loss_buckets.sort(key=lambda item: (item[2], -item[1], item[0]))
        for bname, count, cdelta in loss_buckets:
            if count <= 0 or len(actions) >= 3:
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
                    "title": "Review query mix on MIXED click-loss pages",
                    "impacted_pages": bucket_counts["MIXED"],
                    "click_delta": bucket_click_deltas["MIXED"],
                    "action": mixed_action,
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
                    "impacted_pages": len(classified),
                    "click_delta": total_cd,
                    "action": f"Re-run delta classification after stabilization for: {names}.",
                }
            )

    losing_pages = sorted(
        (p for p in classified if p["clicks_delta"] < 0),
        key=lambda p: (p["clicks_delta"], -p["clicks_before"], p["url"]),
    )[:top_n]

    branded_counts = {"BRANDED": 0, "NON_BRANDED": 0, "UNCLASSIFIED": 0}
    branded_click_deltas = {"BRANDED": 0, "NON_BRANDED": 0, "UNCLASSIFIED": 0}
    branded_groups = {}
    has_row_bc = any("branded_classification" in page for page in classified)
    if has_row_bc:
        for page in classified:
            pbc = page.get("branded_classification") or "UNCLASSIFIED"
            branded_counts[pbc] += 1
            branded_click_deltas[pbc] += page["clicks_delta"]
            grp = branded_groups.setdefault(
                pbc,
                {
                    "pages": 0,
                    "clicks_before": 0,
                    "clicks_after": 0,
                    "clicks_delta": 0,
                    "impressions_before": 0,
                    "impressions_after": 0,
                },
            )
            grp["pages"] += 1
            grp["clicks_before"] += page["clicks_before"]
            grp["clicks_after"] += page["clicks_after"]
            grp["clicks_delta"] += page["clicks_delta"]
            grp["impressions_before"] += page["impressions_before"]
            grp["impressions_after"] += page["impressions_after"]

    result = {
        "ok": True,
        "scope": scope,
        "summary": {
            "scope": scope,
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
        },
        "timeline_overlay": {
            "source": "built_in+supplied_incidents" if supplied else "built_in",
            "incidents_url": GOOGLE_STATUS_INCIDENTS_URL,
            "baseline_window": {
                "start": b_start.isoformat() if b_start else None,
                "end": b_end.isoformat() if b_end else None,
            },
            "compare_window": {
                "start": c_start.isoformat() if c_start else None,
                "end": c_end.isoformat() if c_end else None,
            },
            "baseline_overlap_warnings": overlap_warnings,
            "updates_overlapping_baseline": overlapping_baseline,
            "updates_overlapping_compare": overlapping_compare,
            "active_or_upcoming_updates": active_or_upcoming,
            "known_updates": timeline,
        },
        "warnings": warnings,
        "top_losing_pages": losing_pages,
        "recommended_actions": [{"rank": idx + 1, **act} for idx, act in enumerate(actions[:3])],
        "pages": classified,
    }
    if top_search_type is not None:
        result["search_type"] = top_search_type
        result["summary"]["search_type"] = top_search_type
    if top_bc is not None:
        result["branded_classification"] = top_bc
        result["summary"]["branded_classification"] = top_bc
    if has_row_bc:
        result["summary"]["branded_breakdown"] = {
            "page_counts": branded_counts,
            "click_deltas": branded_click_deltas,
            **branded_groups,
        }

    if scope == "generativeAi" or any(v is not None for v in (ai_tb, ai_ta, site_tb, site_ta)):
        ai_impr_share_before = (
            _safe_share_pct(ai_tb["impressions"], site_tb["impressions"])
            if ai_tb and site_tb
            else None
        )
        ai_impr_share_after = (
            _safe_share_pct(ai_ta["impressions"], site_ta["impressions"])
            if ai_ta and site_ta
            else None
        )
        ai_impr_share_delta_pp = (
            round(ai_impr_share_after - ai_impr_share_before, 2)
            if ai_impr_share_before is not None and ai_impr_share_after is not None
            else None
        )
        ai_clicks_share_before = (
            _safe_share_pct(ai_tb["clicks"], site_tb["clicks"])
            if ai_tb and site_tb
            else None
        )
        ai_clicks_share_after = (
            _safe_share_pct(ai_ta["clicks"], site_ta["clicks"])
            if ai_ta and site_ta
            else None
        )
        ai_clicks_share_delta_pp = (
            round(ai_clicks_share_after - ai_clicks_share_before, 2)
            if ai_clicks_share_before is not None and ai_clicks_share_after is not None
            else None
        )
        ai_clicks_delta = (
            ai_ta["clicks"] - ai_tb["clicks"]
            if ai_tb and ai_ta and ai_tb["clicks"] is not None and ai_ta["clicks"] is not None
            else None
        )
        ai_impr_delta = (
            ai_ta["impressions"] - ai_tb["impressions"]
            if ai_tb and ai_ta and ai_tb["impressions"] is not None and ai_ta["impressions"] is not None
            else None
        )
        result["ai_totals_summary"] = {
            "ai_data_start": AI_DATA_START,
            "includes_brand_searches": top_bc != "NON_BRANDED",
            **({"branded_classification": top_bc} if top_bc is not None else {}),
            "ai_totals_before": ai_tb,
            "ai_totals_after": ai_ta,
            "site_totals_before": site_tb,
            "site_totals_after": site_ta,
            "ai_clicks_delta": ai_clicks_delta,
            "ai_clicks_delta_pct": (
                _pct_delta(ai_tb["clicks"], ai_ta["clicks"])
                if ai_tb and ai_ta and ai_tb["clicks"] is not None and ai_ta["clicks"] is not None
                else None
            ),
            "ai_impressions_delta": ai_impr_delta,
            "ai_impressions_delta_pct": (
                _pct_delta(ai_tb["impressions"], ai_ta["impressions"])
                if ai_tb and ai_ta and ai_tb["impressions"] is not None and ai_ta["impressions"] is not None
                else None
            ),
            "ai_share_of_site_impressions_before_pct": ai_impr_share_before,
            "ai_share_of_site_impressions_after_pct": ai_impr_share_after,
            "ai_share_of_site_impressions_delta_pp": ai_impr_share_delta_pp,
            "ai_share_of_site_clicks_before_pct": ai_clicks_share_before,
            "ai_share_of_site_clicks_after_pct": ai_clicks_share_after,
            "ai_share_of_site_clicks_delta_pp": ai_clicks_share_delta_pp,
        }

    return result
