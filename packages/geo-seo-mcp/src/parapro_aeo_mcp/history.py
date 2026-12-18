"""Standalone offline longitudinal visibility history trend and delta analyzer for geo-seo-mcp."""

from datetime import date
import math
import re

_MAX_SNAPSHOTS = 200
_MAX_BRAND_LEN = 120
_MAX_SAFE_INT = 1_000_000_000_000_000
_MAX_SAFE_FLOAT = 1e15
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CHATGPT_RETENTION_DAYS = 28
BING_RETENTION_DAYS = 90
GSC_RETENTION_DAYS = 487

_SNAPSHOT_ALLOWED_KEYS = frozenset(
    {"date", "brand", "gsc", "bing_ai", "bot_logs", "brand_audit", "attribution"}
)

# family -> tuple of (field_name, kind, higher_is_better)
# kind is "int" | "pct" | "float"
METRIC_FAMILIES = {
    "gsc": (
        ("clicks", "int", True),
        ("impressions", "int", True),
        ("ai_clicks", "int", True),
        ("ai_impressions", "int", True),
    ),
    "bing_ai": (
        ("citations", "int", True),
        ("cited_pages", "int", True),
    ),
    "bot_logs": (
        ("total_ai_hits", "int", True),
        ("blocked_hits", "int", False),
        ("multi_page_sessions", "int", True),
    ),
    "brand_audit": (
        ("mention_rate_pct", "pct", True),
        ("recommendation_rate_pct", "pct", True),
        ("first_pick_rate_pct", "pct", True),
        ("link_rate_pct", "pct", True),
    ),
    "attribution": (
        ("visits", "int", True),
        ("conversions", "int", True),
        ("revenue_usd", "float", True),
        ("self_reported_conversions", "int", True),
    ),
}

_FAMILY_FIELD_SPECS = {
    family: {name: (kind, higher_is_better) for name, kind, higher_is_better in fields}
    for family, fields in METRIC_FAMILIES.items()
}


def _parse_brand(value, label):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_BRAND_LEN:
        raise ValueError(f"{label} must be a non-empty string (<= {_MAX_BRAND_LEN} characters)")
    return " ".join(value.split())


def _parse_iso_date(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a YYYY-MM-DD date string")
    text = value.strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ValueError(f"{label} must be formatted as YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date for {label}: {text!r}") from exc


def _parse_nonneg_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be a non-negative integer")
    if value < 0:
        raise ValueError(f"{label} must be >= 0")
    if value > _MAX_SAFE_INT:
        raise ValueError(f"{label} exceeds maximum safe integer ({_MAX_SAFE_INT})")
    return value


def _parse_nonneg_float(value, label, *, max_val=_MAX_SAFE_FLOAT):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite non-negative number")
    try:
        fval = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} number overflow") from exc
    if not math.isfinite(fval):
        raise ValueError(f"{label} must be a finite number")
    if fval < 0.0:
        raise ValueError(f"{label} must be >= 0")
    if fval > max_val:
        raise ValueError(f"{label} must be <= {max_val}")
    return round(fval, 4)


def _pct_delta(before, after):
    if before is None or after is None or before <= 0:
        return None
    try:
        pct = 100.0 * (after - before) / before
    except OverflowError as exc:
        raise ValueError("Metric overflow during percentage delta calculation") from exc
    if not math.isfinite(pct):
        raise ValueError("Non-finite percentage delta calculation")
    return round(pct, 1)


def _classify_metric_direction(baseline, latest, kind, higher_is_better):
    delta = latest - baseline
    if kind == "pct":
        if abs(delta) < 1.0:
            return "stable"
        improved = delta > 0.0 if higher_is_better else delta < 0.0
        return "improving" if improved else "regressing"
    if baseline == 0:
        if latest == 0:
            return "stable"
        return "improving" if higher_is_better else "regressing"
    pct = 100.0 * delta / baseline
    if abs(pct) < 5.0:
        return "stable"
    improved = delta > 0 if higher_is_better else delta < 0
    return "improving" if improved else "regressing"


def _compute_delta(before, after, kind):
    if before is None or after is None:
        return None
    diff = after - before
    return diff if kind == "int" else round(diff, 2)


def _validate_family_block(raw_block, family, label):
    if not isinstance(raw_block, dict):
        raise ValueError(f"{label} must be an object")
    specs = _FAMILY_FIELD_SPECS[family]
    unknown = sorted(k for k in raw_block if k not in specs)
    if unknown:
        raise ValueError(f"{label} has unexpected field(s): {', '.join(unknown)}")
    cleaned = {}
    for key, (kind, _) in specs.items():
        if key not in raw_block:
            continue
        val = raw_block[key]
        if kind == "int":
            cleaned[key] = _parse_nonneg_int(val, f"{label}.{key}")
        elif kind == "pct":
            cleaned[key] = _parse_nonneg_float(val, f"{label}.{key}", max_val=100.0)
        else:
            cleaned[key] = _parse_nonneg_float(val, f"{label}.{key}", max_val=_MAX_SAFE_FLOAT)
    if (
        family == "bot_logs"
        and "blocked_hits" in cleaned
        and "total_ai_hits" in cleaned
        and cleaned["blocked_hits"] > cleaned["total_ai_hits"]
    ):
        raise ValueError(f"{label}.blocked_hits cannot exceed total_ai_hits")
    return cleaned


def summarize_visibility_history(snapshots, brand=None):
    """Summarize longitudinal visibility snapshots offline across GSC, Bing AI, bot logs, brand audits, and attribution."""
    top_brand = _parse_brand(brand, "brand") if brand is not None else None
    if not isinstance(snapshots, list) or not snapshots or len(snapshots) > _MAX_SNAPSHOTS:
        raise ValueError(f"snapshots must be a list of 1..{_MAX_SNAPSHOTS} snapshot objects")

    parsed = []
    seen_dates = set()
    snapshot_brands = {}

    for idx, item in enumerate(snapshots):
        if not isinstance(item, dict):
            raise ValueError(f"snapshots[{idx}] must be an object")
        unknown = sorted(k for k in item if k not in _SNAPSHOT_ALLOWED_KEYS)
        if unknown:
            raise ValueError(f"snapshots[{idx}] has unexpected field(s): {', '.join(unknown)}")
        if "date" not in item:
            raise ValueError(f"snapshots[{idx}] missing required field date")
        dt = _parse_iso_date(item["date"], f"snapshots[{idx}].date")
        dt_iso = dt.isoformat()
        if dt_iso in seen_dates:
            raise ValueError(f"Duplicate snapshot date: {dt_iso}")
        seen_dates.add(dt_iso)

        snap_brand = None
        if "brand" in item:
            snap_brand = _parse_brand(item["brand"], f"snapshots[{idx}].brand")
            if snap_brand is not None:
                if top_brand is not None and snap_brand.casefold() != top_brand.casefold():
                    raise ValueError(
                        f"snapshots[{idx}].brand ({snap_brand!r}) conflicts with top-level brand ({top_brand!r})"
                    )
                snapshot_brands.setdefault(snap_brand.casefold(), snap_brand)

        entry = {"date": dt_iso, "_date": dt}
        if snap_brand is not None:
            entry["brand"] = snap_brand

        for family in METRIC_FAMILIES:
            if family in item:
                cleaned = _validate_family_block(item[family], family, f"snapshots[{idx}].{family}")
                if cleaned:
                    entry[family] = cleaned

        parsed.append(entry)

    if top_brand is None and len(snapshot_brands) > 1:
        distinct = ", ".join(repr(b) for b in sorted(snapshot_brands.values()))
        raise ValueError(
            f"snapshots contain multiple distinct brands ({distinct}); "
            "provide single-brand snapshots per call or specify a matching top-level brand"
        )

    parsed.sort(key=lambda s: s["_date"])

    resolved_brand = top_brand
    if resolved_brand is None and len(snapshot_brands) == 1:
        resolved_brand = next(iter(snapshot_brands.values()))

    first_date = parsed[0]["_date"]
    latest_date = parsed[-1]["_date"]
    span_days = (latest_date - first_date).days

    retention_coverage = {
        "first_date": first_date.isoformat(),
        "latest_date": latest_date.isoformat(),
        "snapshot_count": len(parsed),
        "span_days": span_days,
        "exceeds_chatgpt_28d": span_days > CHATGPT_RETENTION_DAYS,
        "exceeds_bing_90d": span_days > BING_RETENTION_DAYS,
        "exceeds_gsc_16m": span_days > GSC_RETENTION_DAYS,
    }

    latest_vs_previous = {}
    latest_vs_baseline = {}
    improving_metrics = []
    stable_metrics = []
    regressing_metrics = []
    baseline_only_metrics = []
    family_directions = {}

    for family, field_specs in METRIC_FAMILIES.items():
        fam_prev = {}
        fam_base = {}
        fam_imp = 0
        fam_reg = 0
        fam_stb = 0
        fam_obs_multi = 0

        for field_name, kind, higher_is_better in field_specs:
            obs = [
                (snap["date"], snap[family][field_name])
                for snap in parsed
                if family in snap and field_name in snap[family]
            ]
            if not obs:
                continue

            base_dt, base_val = obs[0]
            lat_dt, lat_val = obs[-1]
            metric_key = f"{family}.{field_name}"

            if len(obs) >= 2:
                prev_dt, prev_val = obs[-2]
                prev_delta = _compute_delta(prev_val, lat_val, kind)
                prev_delta_pct = _pct_delta(prev_val, lat_val) if kind != "pct" else None
                base_delta = _compute_delta(base_val, lat_val, kind)
                base_delta_pct = _pct_delta(base_val, lat_val) if kind != "pct" else None
                m_dir = _classify_metric_direction(base_val, lat_val, kind, higher_is_better)
                fam_obs_multi += 1
                if m_dir == "improving":
                    improving_metrics.append(metric_key)
                    fam_imp += 1
                elif m_dir == "regressing":
                    regressing_metrics.append(metric_key)
                    fam_reg += 1
                else:
                    stable_metrics.append(metric_key)
                    fam_stb += 1
            else:
                prev_dt = None
                prev_val = None
                prev_delta = None
                prev_delta_pct = None
                base_delta = None
                base_delta_pct = None
                m_dir = "baseline_only"
                baseline_only_metrics.append(metric_key)

            prev_rec = {
                "previous_date": prev_dt,
                "latest_date": lat_dt,
                "previous": prev_val,
                "latest": lat_val,
                "delta": prev_delta,
                "observations": len(obs),
            }
            base_rec = {
                "baseline_date": base_dt,
                "latest_date": lat_dt,
                "baseline": base_val,
                "latest": lat_val,
                "delta": base_delta,
                "observations": len(obs),
                "direction": m_dir,
            }
            if kind == "pct":
                prev_rec["delta_pp"] = prev_delta
                base_rec["delta_pp"] = base_delta
            else:
                prev_rec["delta_pct"] = prev_delta_pct
                base_rec["delta_pct"] = base_delta_pct

            fam_prev[field_name] = prev_rec
            fam_base[field_name] = base_rec

        if fam_prev:
            latest_vs_previous[family] = fam_prev
            latest_vs_baseline[family] = fam_base
            if fam_obs_multi == 0:
                family_directions[family] = "baseline_only"
            elif fam_imp > fam_reg:
                family_directions[family] = "improving"
            elif fam_reg > fam_imp:
                family_directions[family] = "regressing"
            else:
                family_directions[family] = "stable"

    if len(parsed) < 2 or (not improving_metrics and not regressing_metrics and not stable_metrics):
        overall_direction = "baseline_only"
    elif len(improving_metrics) > len(regressing_metrics):
        overall_direction = "improving"
    elif len(regressing_metrics) > len(improving_metrics):
        overall_direction = "regressing"
    else:
        overall_direction = "stable"

    clean_series = [{k: v for k, v in s.items() if not k.startswith("_")} for s in parsed]

    return {
        "ok": True,
        "brand": resolved_brand,
        "snapshot_count": len(clean_series),
        "date_range": {
            "first_date": first_date.isoformat(),
            "latest_date": latest_date.isoformat(),
            "span_days": span_days,
        },
        "retention_coverage": retention_coverage,
        "direction": overall_direction,
        "directional_summary": {
            "direction": overall_direction,
            "improving_count": len(improving_metrics),
            "stable_count": len(stable_metrics),
            "regressing_count": len(regressing_metrics),
            "baseline_only_count": len(baseline_only_metrics),
            "improving_metrics": improving_metrics,
            "stable_metrics": stable_metrics,
            "regressing_metrics": regressing_metrics,
            "baseline_only_metrics": baseline_only_metrics,
            "by_family": family_directions,
        },
        "latest_vs_previous": latest_vs_previous,
        "latest_vs_baseline": latest_vs_baseline,
        "series": clean_series,
    }
