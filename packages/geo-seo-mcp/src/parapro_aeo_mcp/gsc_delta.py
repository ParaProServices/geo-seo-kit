"""Standalone offline GSC Core-Update Delta Classifier for geo-seo-mcp."""

import csv
from datetime import date, timedelta
import io
import math
import re

POSITION_DROP_THRESHOLD = 1.5
DEMAND_DROP_RATIO = -0.20
BUCKETS = ("POSITION", "DEMAND", "CTR_AIO", "GAIN", "FLAT", "MIXED")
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
_DIFF_COL_RE = re.compile(r"\b(?:difference|diff|delta|change|%)\b", re.I)
_BEFORE_COL_RE = re.compile(r"\b(?:previous|prior|before|baseline|earlier|prev)\b", re.I)
_AFTER_COL_RE = re.compile(r"\b(?:last|current|after|recent|latest|compare)\b", re.I)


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
    if val is None or val == "":
        return 0
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, int):
        if val < 0:
            raise ValueError(f"{label} must be >= 0")
        return val
    if isinstance(val, float):
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"{label} must be a finite non-negative number")
        return int(round(val))
    cleaned = str(val).strip().replace(",", "")
    if cleaned in ("", "-", "--", "N/A", "n/a"):
        return 0
    cleaned = re.sub(r"\.0+$", "", cleaned)
    try:
        parsed = int(cleaned)
    except ValueError:
        try:
            fval = float(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid integer for {label}") from exc
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite number for {label}")
        parsed = int(round(fval))
    if parsed < 0:
        raise ValueError(f"{label} must be >= 0")
    return parsed


def _parse_float(val, label):
    if val is None or val == "":
        return 0.0
    if isinstance(val, bool):
        raise ValueError(f"Invalid boolean for {label}")
    if isinstance(val, (int, float)):
        fval = float(val)
        if not math.isfinite(fval) or fval < 0.0:
            raise ValueError(f"{label} must be a finite non-negative number")
        return fval
    text = str(val).strip().replace(",", "").replace("%", "")
    if text in ("", "-", "--", "N/A", "n/a"):
        return 0.0
    try:
        fval = float(text)
    except ValueError as exc:
        raise ValueError(f"Invalid number for {label}") from exc
    if not math.isfinite(fval) or fval < 0.0:
        raise ValueError(f"{label} must be a finite non-negative number")
    return fval


def _select_before_after_cols(fieldnames, metric):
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
    c1, c2 = candidates[0], candidates[1]

    inferred = {}
    d1 = _ISO_DATE_RE.findall(c1)
    d2 = _ISO_DATE_RE.findall(c2)
    if d1 and d2:
        try:
            start1 = date.fromisoformat(d1[0])
            start2 = date.fromisoformat(d2[0])
        except ValueError:
            start1 = start2 = None
        if start1 and start2 and start1 != start2:
            if start1 < start2:
                inferred = {
                    "baseline_start": d1[0],
                    "baseline_end": d1[-1],
                    "compare_start": d2[0],
                    "compare_end": d2[-1],
                }
                return c1, c2, inferred
            inferred = {
                "baseline_start": d2[0],
                "baseline_end": d2[-1],
                "compare_start": d1[0],
                "compare_end": d1[-1],
            }
            return c2, c1, inferred

    b1 = bool(_BEFORE_COL_RE.search(c1))
    b2 = bool(_BEFORE_COL_RE.search(c2))
    a1 = bool(_AFTER_COL_RE.search(c1))
    a2 = bool(_AFTER_COL_RE.search(c2))
    if b1 and not b2:
        return c1, c2, inferred
    if b2 and not b1:
        return c2, c1, inferred
    if a1 and not a2:
        return c2, c1, inferred
    if a2 and not a1:
        return c1, c2, inferred
    return c2, c1, inferred


def _parse_csv(text):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("Empty CSV header")
    fieldnames = [name for name in reader.fieldnames if name is not None]
    field_map = {name.strip().casefold(): name for name in fieldnames}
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
    p_before, p_after, win_p = _select_before_after_cols(fieldnames, "position")
    if not (c_before and c_after and i_before and i_after and p_before and p_after):
        raise ValueError("CSV missing before/after Clicks, Impressions, or Position columns")

    inferred = win_c or win_i or win_p or {}
    rows = []
    for raw in reader:
        url = str(raw.get(url_col) or "").strip()
        if not url:
            continue
        rows.append(
            {
                "url": url,
                "clicks_before": _parse_int(raw.get(c_before), "clicks_before"),
                "clicks_after": _parse_int(raw.get(c_after), "clicks_after"),
                "impressions_before": _parse_int(raw.get(i_before), "impressions_before"),
                "impressions_after": _parse_int(raw.get(i_after), "impressions_after"),
                "position_before": _parse_float(raw.get(p_before), "position_before"),
                "position_after": _parse_float(raw.get(p_after), "position_after"),
            }
        )
    return rows, inferred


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
        em = _ISO_DATE_RE.search(end) if end else None
        end_date = em.group(1) if em else None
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


def _classify_row(item, idx):
    url = str(item.get("url") or "").strip()
    if not url:
        raise ValueError(f"rows[{idx}] missing url")
    cb = _parse_int(item.get("clicks_before"), "clicks_before")
    ca = _parse_int(item.get("clicks_after"), "clicks_after")
    ib = _parse_int(item.get("impressions_before"), "impressions_before")
    ia = _parse_int(item.get("impressions_after"), "impressions_after")
    pb = _parse_float(item.get("position_before"), "position_before")
    pa = _parse_float(item.get("position_after"), "position_after")

    clicks_delta = ca - cb
    clicks_delta_pct = round(100.0 * clicks_delta / cb, 1) if cb > 0 else (0.0 if ca == 0 else 100.0)
    impressions_delta = ia - ib
    imp_ratio = (impressions_delta / ib) if ib > 0 else None
    impressions_delta_pct = (
        round(100.0 * imp_ratio, 1)
        if imp_ratio is not None
        else (0.0 if ia == 0 else 100.0)
    )
    position_delta = round(pa - pb, 2)
    ctr_before_pct = round(100.0 * cb / ib, 2) if ib > 0 else 0.0
    ctr_after_pct = round(100.0 * ca / ia, 2) if ia > 0 else 0.0
    ctr_delta_pp = round(ctr_after_pct - ctr_before_pct, 2)

    has_both_pos = pb > 0.0 and pa > 0.0
    pos_worsened = has_both_pos and (pa - pb) >= POSITION_DROP_THRESHOLD

    if clicks_delta > 0:
        bucket = "GAIN"
        reason = f"Clicks increased by +{clicks_delta} ({clicks_delta_pct:+.1f}%)."
    elif clicks_delta < 0:
        if pos_worsened:
            bucket = "POSITION"
            reason = (
                f"Clicks dropped {clicks_delta} ({clicks_delta_pct:.1f}%) and avg position worsened by "
                f"+{position_delta:.2f} spots ({pb:.1f} -> {pa:.1f}, >= {POSITION_DROP_THRESHOLD})."
            )
        elif imp_ratio is not None and imp_ratio <= DEMAND_DROP_RATIO:
            bucket = "DEMAND"
            reason = (
                f"Clicks dropped {clicks_delta} while position held within {POSITION_DROP_THRESHOLD} spots "
                f"({pb:.1f} -> {pa:.1f}), and impressions fell {impressions_delta_pct:.1f}% (<= -20%)."
            )
        else:
            bucket = "CTR_AIO"
            reason = (
                f"Clicks dropped {clicks_delta} while position held within {POSITION_DROP_THRESHOLD} spots "
                f"({pb:.1f} -> {pa:.1f}) and impressions stayed > -20% ({impressions_delta_pct:+.1f}%) — "
                "classic AI Overview / SERP feature click capture."
            )
    else:
        large_imp_shift = imp_ratio is not None and abs(imp_ratio) >= abs(DEMAND_DROP_RATIO)
        large_pos_shift = has_both_pos and abs(pa - pb) >= POSITION_DROP_THRESHOLD
        if large_imp_shift or large_pos_shift:
            bucket = "MIXED"
            reason = (
                f"Clicks flat (0) while impressions ({impressions_delta_pct:+.1f}%) "
                f"or position ({position_delta:+.2f}) shifted materially."
            )
        else:
            bucket = "FLAT"
            reason = "Clicks, impressions, and average position remained stable."

    return {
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
        "position_before": round(pb, 2),
        "position_after": round(pa, 2),
        "position_delta": position_delta,
        "reason": reason,
    }


def classify_gsc_delta(
    rows=None,
    csv_text=None,
    baseline_start=None,
    baseline_end=None,
    compare_start=None,
    compare_end=None,
    top_n=20,
    incidents=None,
):
    """Classify GSC Compare Pages click deltas offline with Google Search Status Dashboard overlay."""
    if rows is None and csv_text is None:
        raise ValueError("Provide either rows or csv_text")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 1:
        raise ValueError("top_n must be a positive integer")

    inferred = {}
    input_rows = []
    if csv_text is not None:
        parsed_rows, inferred = _parse_csv(csv_text)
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

    classified = [_classify_row(r, i) for i, r in enumerate(input_rows)]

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

    timeline = [dict(u) for u in BUILTIN_SEARCH_UPDATES]
    seen = {(u.get("category"), u.get("start_date")) for u in timeline if u.get("start_date")}
    supplied = _parse_incidents(incidents) if incidents else []
    for upd in supplied:
        key = (upd.get("category"), upd.get("start_date"))
        if upd.get("start_date") and key in seen:
            continue
        if upd.get("start_date"):
            seen.add(key)
        timeline.append(upd)
    timeline.sort(key=lambda u: (u.get("start_date") or u.get("announced_date") or "", u.get("name") or ""))

    warnings = []
    overlapping_baseline = []
    overlapping_compare = []
    active_or_upcoming = []

    for upd in timeline:
        status = upd.get("status")
        if status in ("rolling", "preannounced"):
            active_or_upcoming.append(upd)
        raw_start = upd.get("start_date")
        if not raw_start or status not in ("completed", "rolling"):
            continue
        u_start = date.fromisoformat(raw_start)
        u_end = date.fromisoformat(upd["end_date"]) if upd.get("end_date") else None

        end_in_window = b_end is not None and b_end >= u_start and (u_end is None or b_end <= u_end)
        range_overlaps = (
            b_start is not None
            and b_end is not None
            and b_end >= u_start
            and (u_end is None or b_start <= u_end)
        )
        if end_in_window or range_overlaps:
            overlapping_baseline.append(upd)
            clean_cutoff = (u_start - timedelta(days=1)).isoformat()
            end_label = upd.get("end_date") or "rolling"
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
                        f"Baseline end date {b_end.isoformat() if b_end else 'unknown'} "
                        f"falls inside or overlaps {upd['name']} ({raw_start}..{end_label}). "
                        f"Re-export a clean pre-update baseline ending on or before {clean_cutoff}."
                    ),
                }
            )

        c_end_in = c_end is not None and c_end >= u_start and (u_end is None or c_end <= u_end)
        c_range = (
            c_start is not None
            and c_end is not None
            and c_end >= u_start
            and (u_end is None or c_start <= u_end)
        )
        if c_end_in or c_range:
            overlapping_compare.append(upd)

    actions = []
    overlap_warnings = [w for w in warnings if w["code"] == "baseline_overlaps_update_window"]
    if overlap_warnings:
        first = overlap_warnings[0]
        actions.append(
            {
                "bucket": "BASELINE_HYGIENE",
                "priority": "high",
                "title": "Re-export clean pre-update baseline",
                "impacted_pages": len(classified),
                "click_delta": total_cd,
                "action": (
                    f"Your baseline overlaps {first['update_name']} ({first['update_start_date']}). "
                    f"Re-export GSC Compare with baseline ending on or before {first['recommended_baseline_end']} "
                    "before making structural content changes."
                ),
            }
        )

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

    return {
        "ok": True,
        "summary": {
            "total_pages": len(classified),
            "total_clicks_before": total_cb,
            "total_clicks_after": total_ca,
            "total_clicks_delta": total_cd,
            "total_clicks_delta_pct": round(100.0 * total_cd / total_cb, 1) if total_cb > 0 else 0.0,
            "total_impressions_before": total_ib,
            "total_impressions_after": total_ia,
            "total_impressions_delta": total_id,
            "total_impressions_delta_pct": round(100.0 * total_id / total_ib, 1) if total_ib > 0 else 0.0,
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
