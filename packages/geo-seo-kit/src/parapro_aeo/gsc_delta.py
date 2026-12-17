"""GSC Core-Update Delta Classifier with Google Search Status Dashboard rollout overlay."""

from __future__ import annotations

import csv
from datetime import date, timedelta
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
REQUIRED_ROW_METRICS = (
    "clicks_before",
    "clicks_after",
    "impressions_before",
    "impressions_after",
    "position_before",
    "position_after",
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
        "end_date": None,
        "status": "rolling",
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
        require(val >= 0, f"{label} must be >= 0")
        return val
    if isinstance(val, float):
        require(
            math.isfinite(val) and val >= 0.0 and val.is_integer(),
            f"{label} must be a finite non-negative integer, got {val!r}",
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
    if not dec.is_finite() or dec < 0 or dec != dec.to_integral_value():
        raise ValueError(f"{label} must be a finite non-negative integer, got {val!r}")
    return int(dec)


def _parse_float(val: Any, label: str = "number") -> float:
    if val is None:
        raise ValueError(f"Missing required number for {label}")
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, (int, float)):
        fval = float(val)
        require(math.isfinite(fval) and fval >= 0.0, f"{label} must be a finite non-negative number")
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
    require(math.isfinite(fval) and fval >= 0.0, f"{label} must be a finite non-negative number")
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


def parse_gsc_delta_csv(text: str) -> tuple[list[dict[str, Any]], dict[str, str | None]]:
    """Parse a Google Search Console Compare Pages CSV export into normalized row dicts."""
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

    c_before, c_after, win_c = _select_before_after_cols(fieldnames, "clicks")
    i_before, i_after, win_i = _select_before_after_cols(fieldnames, "impressions")
    p_before, p_after, win_p = _select_before_after_cols(fieldnames, "position")
    ctr_before, ctr_after, _ = _select_before_after_cols(fieldnames, "ctr", optional=True)

    require(
        c_before is not None and c_after is not None,
        "CSV missing before/after Clicks comparison columns",
    )
    require(
        i_before is not None and i_after is not None,
        "CSV missing before/after Impressions comparison columns",
    )
    require(
        p_before is not None and p_after is not None,
        "CSV missing before/after Position comparison columns",
    )
    assert c_before is not None and c_after is not None
    assert i_before is not None and i_after is not None
    assert p_before is not None and p_after is not None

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
            "position_before": _parse_float(raw_cells[col_idx[p_before]], f"row {line_no} position_before"),
            "position_after": _parse_float(raw_cells[col_idx[p_after]], f"row {line_no} position_after"),
        }
        if ctr_before and raw_cells[col_idx[ctr_before]].strip():
            row["ctr_before"] = raw_cells[col_idx[ctr_before]].strip()
        if ctr_after and raw_cells[col_idx[ctr_after]].strip():
            row["ctr_after"] = raw_cells[col_idx[ctr_after]].strip()
        rows.append(row)
    require(len(rows) > 0, "CSV contains no data rows")
    return rows, inferred_window


def _normalize_row(item: dict[str, Any], idx: int) -> dict[str, Any]:
    require(isinstance(item, dict), f"Row {idx} must be a JSON object")
    url = str(item.get("url") or item.get("page") or item.get("Top pages") or "").strip()
    require(bool(url), f"Row {idx} missing url")
    for key in REQUIRED_ROW_METRICS:
        if key not in item or item[key] is None:
            raise ValueError(f"rows[{idx}] missing required field {key}")
    return {
        "url": url,
        "clicks_before": _parse_int(item["clicks_before"], f"rows[{idx}].clicks_before"),
        "clicks_after": _parse_int(item["clicks_after"], f"rows[{idx}].clicks_after"),
        "impressions_before": _parse_int(item["impressions_before"], f"rows[{idx}].impressions_before"),
        "impressions_after": _parse_int(item["impressions_after"], f"rows[{idx}].impressions_after"),
        "position_before": _parse_float(item["position_before"], f"rows[{idx}].position_before"),
        "position_after": _parse_float(item["position_after"], f"rows[{idx}].position_after"),
    }


def load_gsc_delta_file(path: Path) -> tuple[list[dict[str, Any]], dict[str, str | None]]:
    """Load GSC page comparison rows from CSV or JSON export."""
    if path.suffix.casefold() == ".json":
        payload = read_json(path)
        meta: dict[str, str | None] = {}
        if isinstance(payload, dict):
            raw_rows = payload.get("rows") if "rows" in payload else payload.get("pages")
            for k in ("baseline_start", "baseline_end", "compare_start", "compare_end"):
                if payload.get(k):
                    meta[k] = str(payload[k]).strip()
        else:
            raw_rows = payload
        require(isinstance(raw_rows, list), "Expected JSON list of GSC comparison rows")
        return [_normalize_row(item, i) for i, item in enumerate(raw_rows)], meta
    return parse_gsc_delta_csv(read_text(path))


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


def classify_page_delta(row: dict[str, Any], idx: int = 0) -> dict[str, Any]:
    """Deterministically classify one page's before/after GSC metrics."""
    norm = _normalize_row(row, idx)
    cb = norm["clicks_before"]
    ca = norm["clicks_after"]
    ib = norm["impressions_before"]
    ia = norm["impressions_after"]
    pb = norm["position_before"]
    pa = norm["position_after"]

    clicks_delta = ca - cb
    clicks_delta_pct = _pct_delta(cb, ca)
    impressions_delta = ia - ib
    impressions_delta_pct = _pct_delta(ib, ia)
    pos_delta_dec = Decimal(str(pa)) - Decimal(str(pb))
    position_delta = round(float(pos_delta_dec), 2)
    ctr_before_pct = round(100.0 * cb / ib, 2) if ib > 0 else None
    ctr_after_pct = round(100.0 * ca / ia, 2) if ia > 0 else None
    ctr_delta_pp = (
        round(ctr_after_pct - ctr_before_pct, 2)
        if ctr_before_pct is not None and ctr_after_pct is not None
        else None
    )
    ctr_declined = ib > 0 and ia > 0 and (ca * ib < cb * ia)

    has_both_pos = pb > 0.0 and pa > 0.0
    pos_worsened = has_both_pos and pos_delta_dec >= _POSITION_DROP_THRESHOLD_DEC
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

    return {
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


def _build_recommended_actions(
    bucket_counts: dict[str, int],
    bucket_click_deltas: dict[str, int],
    warnings: list[dict[str, Any]],
    active_or_upcoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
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
                "action": (
                    "Clicks dipped without a large position drop, >=20% demand drop, or measured CTR decline — "
                    "inspect query-level impression shifts in GSC before attributing losses to AI Overviews."
                ),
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
) -> dict[str, Any]:
    """Classify GSC page comparison deltas into deterministic buckets with rollout timeline overlay."""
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

    classified = [classify_page_delta(row, idx) for idx, row in enumerate(rows)]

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

    losing_pages = sorted(
        (p for p in classified if p["clicks_delta"] < 0),
        key=lambda p: (p["clicks_delta"], -p["clicks_before"], p["url"]),
    )[:top_n]

    recommended_actions = _build_recommended_actions(
        bucket_counts=bucket_counts,
        bucket_click_deltas=bucket_click_deltas,
        warnings=warnings,
        active_or_upcoming=overlay["active_or_upcoming_updates"],
    )

    return {
        "ok": True,
        "summary": {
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
        "timeline_overlay": overlay,
        "warnings": warnings,
        "top_losing_pages": losing_pages,
        "recommended_actions": recommended_actions,
        "pages": classified,
    }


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
        "",
    ]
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
            lines.append(
                f"| {md(p['url'])} | `{p['bucket']}` | {p['clicks_before']} | {p['clicks_after']} | "
                f"{p['clicks_delta']:+d} | {_fmt_pct(p['impressions_delta_pct'])} | "
                f"{p['position_before']:.1f} -> {p['position_after']:.1f} ({p['position_delta']:+.1f}) |"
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
        "--fetch-incidents",
        action="store_true",
        help="Optionally fetch live Google Search Status Dashboard incidents.json (offline by default)",
    )
    report_options(parser, csv=True)


def run(args) -> int:
    rows, inferred = load_gsc_delta_file(args.input_path)
    report = classify_gsc_delta(
        rows,
        baseline_start=args.baseline_start or inferred.get("baseline_start"),
        baseline_end=args.baseline_end or inferred.get("baseline_end"),
        compare_start=args.compare_start or inferred.get("compare_start"),
        compare_end=args.compare_end or inferred.get("compare_end"),
        top_n=args.top,
        fetch_incidents=args.fetch_incidents,
    )
    emit(
        args,
        report,
        _render_md(report),
        _render_csv(report),
        inputs=(args.input_path,),
    )
    return 0
