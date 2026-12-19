"""Find consecutive drops in non-brand clicks across comparable page windows."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, timedelta
import math
from pathlib import Path
import re
from typing import Any

from .common import distinct, pretty, publish, read_json, validate_no_linked_ancestors
from .contract_validator import validate_artifact
from .gsc import (
    GSC_FINALIZATION_LAG_DAYS,
    _aggregate_page_rows,
    _brand_provenance,
    _normalize_url,
    _parse_iso_date,
    _validate_window_bounds,
    load_gsc_page_archive,
    validate_gsc_page_archive,
)


DECAY_REPORT_SCHEMA = "geo-seo-kit.content-decay.v1"


def _extract_crawl_dates(crawl_metadata: Any) -> dict[str, date]:
    """Extract normalized URL -> dateModified mapping from dict or list of page metadata objects."""
    out: dict[str, date] = {}
    if crawl_metadata is None:
        return out
    if isinstance(crawl_metadata, dict):
        if "pages" in crawl_metadata and isinstance(crawl_metadata["pages"], list):
            return _extract_crawl_dates(crawl_metadata["pages"])
        for raw_url, raw_date in crawl_metadata.items():
            if raw_date is None:
                continue
            url = _normalize_url(raw_url, "crawl_metadata key")
            if isinstance(raw_date, dict):
                dt_str = (
                    raw_date.get("dateModified")
                    if "dateModified" in raw_date
                    else (
                        raw_date.get("date_modified")
                        if "date_modified" in raw_date
                        else raw_date.get("lastmod")
                    )
                )
            else:
                dt_str = raw_date
            if dt_str is not None and not (type(dt_str) is str and not dt_str.strip()):
                out[url] = _parse_iso_date(dt_str, f"crawl_metadata[{raw_url}].dateModified")
        return out
    if isinstance(crawl_metadata, list):
        for idx, item in enumerate(crawl_metadata):
            if not isinstance(item, dict):
                raise ValueError(f"crawl_metadata[{idx}] must be an object")
            raw_url = item.get("url") or item.get("page")
            dt_str = (
                item.get("dateModified")
                if "dateModified" in item
                else (item.get("date_modified") if "date_modified" in item else item.get("lastmod"))
            )
            if raw_url and dt_str is not None and not (type(dt_str) is str and not dt_str.strip()):
                out[_normalize_url(raw_url, f"crawl_metadata[{idx}].url")] = _parse_iso_date(
                    dt_str, f"crawl_metadata[{idx}].dateModified"
                )
        return out
    raise ValueError("crawl_metadata must be a dict or list of page metadata objects")


def _ingest_validated_page_windows(
    source: Path | dict[str, Any] | list[dict[str, Any]],
    *,
    reference_date: date,
    brand_regex: str | None = None,
    allow_unfinalized: bool = False,
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, tuple[int | None, bool]]],
    dict[str, date],
    list[str],
    bool,
]:
    """Validate and normalize page-window inputs for `audit_content_decay()`.

    Returns `(normalized_windows, series_by_url_with_completeness, inline_dates, warnings, windows_comparable)`.
    """
    normalized_windows: list[dict[str, Any]] = []
    warnings: list[str] = []

    if isinstance(source, (Path, dict)):
        archive = (
            load_gsc_page_archive(source)
            if isinstance(source, Path)
            else validate_gsc_page_archive(source, source_label="gsc_source")
        )
        for win in archive["windows"]:
            normalized_windows.append(
                {
                    "window_id": f"{win['window_start']}..{win['window_end']}",
                    "window_start": _parse_iso_date(win["window_start"], "window_start"),
                    "window_end": _parse_iso_date(win["window_end"], "window_end"),
                    "window_days": win["window_days"],
                    "finalized": win["finalized"],
                    "brand_filter_mode": win["brand_filter_mode"],
                    "brand_regex": win.get("brand_regex"),
                    "classifier_id": win.get("classifier_id"),
                    "records": win["records"],
                }
            )
    elif isinstance(source, list):
        if not source:
            raise ValueError("gsc_source window list cannot be empty")
        for widx, win_obj in enumerate(source):
            wlbl = f"windows[{widx}]"
            if not isinstance(win_obj, dict):
                raise ValueError(f"{wlbl} must be an object")
            start_d, end_d, w_days = _validate_window_bounds(
                win_obj.get("window_start"),
                win_obj.get("window_end"),
                win_obj.get("window_days"),
                wlbl,
            )
            finalized = win_obj.get("finalized")
            if not isinstance(finalized, bool):
                raise ValueError(f"{wlbl}.finalized must be a boolean, got {finalized!r}")
            mode, norm_win_regex, win_classifier_id = _brand_provenance(
                win_obj.get("brand_filter_mode"),
                win_obj.get("brand_regex", brand_regex),
                win_obj.get("classifier_id"),
                wlbl,
            )
            brand_re = re.compile(norm_win_regex, re.IGNORECASE) if norm_win_regex else None

            raw_rows = win_obj.get("records") if "records" in win_obj else win_obj.get("pages")
            if not isinstance(raw_rows, list):
                raise ValueError(f"{wlbl} must contain a 'records' or 'pages' list")

            agg_records = _aggregate_page_rows(
                raw_rows,
                brand_filter_mode=mode,
                brand_re=brand_re,
                row_label_prefix=f"{wlbl}.records",
            )
            normalized_windows.append(
                {
                    "window_id": f"{start_d.isoformat()}..{end_d.isoformat()}",
                    "window_start": start_d,
                    "window_end": end_d,
                    "window_days": w_days,
                    "finalized": finalized,
                    "brand_filter_mode": mode,
                    "brand_regex": norm_win_regex if mode == "brand_regex" else None,
                    "classifier_id": win_classifier_id,
                    "records": agg_records,
                }
            )
    else:
        raise ValueError(
            "Unsupported GSC input: expected Path to gsc-page-archive.v1, validated gsc-page-archive.v1 dict, "
            "or list of validated page window dicts"
        )

    # 1. All windows must be non-future (window_end <= reference_date)
    for w in normalized_windows:
        if w["window_end"] > reference_date:
            raise ValueError(
                f"Future window rejected ({w['window_id']}): window_end={w['window_end'].isoformat()} "
                f"exceeds reference_date={reference_date.isoformat()}"
            )
    # 2. All windows must be finalized & satisfy GSC 3-day finalization lag unless allow_unfinalized=True
    try:
        max_finalized_end = reference_date - timedelta(days=GSC_FINALIZATION_LAG_DAYS)
    except OverflowError as exc:
        raise ValueError("reference_date is too early for the GSC finalization lag") from exc
    for w in normalized_windows:
        if w["finalized"] is not True:
            if not allow_unfinalized:
                raise ValueError(
                    f"Unfinalized window rejected ({w['window_id']}): all evaluated decay windows must have finalized=True"
                )
            warnings.append(f"Window {w['window_id']} is unfinalized (allowed via allow_unfinalized=True).")
        if w["window_end"] > max_finalized_end:
            if not allow_unfinalized:
                raise ValueError(
                    f"GSC 3-day finalization lag violated ({w['window_id']}): window_end={w['window_end'].isoformat()} "
                    f"exceeds {max_finalized_end.isoformat()} "
                    f"(reference_date={reference_date.isoformat()} - {GSC_FINALIZATION_LAG_DAYS} days); "
                    "pass allow_unfinalized=True to override"
                )
            warnings.append(
                f"Window {w['window_id']} is within GSC {GSC_FINALIZATION_LAG_DAYS}-day finalization lag "
                "(allowed via allow_unfinalized=True)."
            )
    # 3. Require >= 3 windows
    if len(normalized_windows) < 3:
        raise ValueError(
            f"At least 3 finalized windows are required to audit 2 consecutive drops; got {len(normalized_windows)}"
        )

    normalized_windows.sort(key=lambda w: (w["window_start"], w["window_end"]))

    # 4. Require non-overlapping windows (prev.window_end < curr.window_start)
    for prev_w, curr_w in zip(normalized_windows, normalized_windows[1:]):
        if not (prev_w["window_end"] < curr_w["window_start"]):
            raise ValueError(
                f"Overlapping or duplicate windows rejected: {prev_w['window_id']} overlaps {curr_w['window_id']} "
                "(strict prev.window_end < curr.window_start required)"
            )

    # 5. Require equal-duration windows (identical window_days)
    durations = sorted({w["window_days"] for w in normalized_windows})
    if len(durations) != 1:
        raise ValueError(
            f"Unequal window durations rejected: found window_days={durations}; all windows must have equal duration"
        )

    # Provenance is already normalized and validated for each window.
    # Only the latest three contribute to the decision.
    compared_windows = normalized_windows[-3:]
    mismatches = [
        field
        for field in ("brand_filter_mode", "brand_regex", "classifier_id")
        if len({w[field] for w in compared_windows}) > 1
    ]
    windows_comparable = not mismatches
    if mismatches:
        warnings.append(
            f"Incomparable windows (mismatched {', '.join(mismatches)}). No pages were flagged for decay."
        )

    # Build sparse per-URL observation map preserving completeness (clicks, clicks_complete)
    series_by_url: dict[str, dict[str, tuple[int | None, bool]]] = defaultdict(dict)
    inline_dates: dict[str, date] = {}
    for w in normalized_windows:
        wid = w["window_id"]
        for rec in w["records"]:
            url = rec["url"]
            nb = rec["non_brand_clicks"]
            complete = bool(rec.get("clicks_complete", nb is not None)) and (nb is not None)
            series_by_url[url][wid] = (nb if complete else None, complete)
            if rec.get("date_modified"):
                inline_dates[url] = _parse_iso_date(rec["date_modified"], f"{wid}.{url}.date_modified")

    return (
        normalized_windows,
        {u: dict(m) for u, m in series_by_url.items()},
        inline_dates,
        warnings,
        windows_comparable,
    )


def audit_content_decay(
    gsc_source: Path | dict[str, Any] | list[dict[str, Any]],
    *,
    reference_date: str,
    crawl_metadata: Any = None,
    brand_regex: str | None = None,
    drop_threshold_pct: float = 15.0,
    min_baseline_clicks: int = 20,
    stale_days_threshold: int = 90,
    allow_unfinalized: bool = False,
) -> dict[str, Any]:
    """Compare the latest three windows, preserving gaps and incomplete observations.

    Staleness can increase an already decaying page's priority. It cannot
    produce a decay flag by itself.
    """
    ref_d = _parse_iso_date(reference_date, "reference_date")
    if not isinstance(allow_unfinalized, bool):
        raise ValueError("allow_unfinalized must be a boolean")
    if type(drop_threshold_pct) not in (int, float) or not 0 < drop_threshold_pct < 100:
        raise ValueError("drop_threshold_pct must be in (0, 100)")
    if type(min_baseline_clicks) is not int or min_baseline_clicks < 1:
        raise ValueError("min_baseline_clicks must be >= 1")
    if type(stale_days_threshold) is not int or stale_days_threshold < 1:
        raise ValueError("stale_days_threshold must be >= 1")

    threshold_ratio = drop_threshold_pct / 100.0
    windows, series_map, inline_dates, warnings, windows_comparable = _ingest_validated_page_windows(
        gsc_source,
        reference_date=ref_d,
        brand_regex=brand_regex,
        allow_unfinalized=allow_unfinalized,
    )
    override_dates = _extract_crawl_dates(crawl_metadata)
    merged_dates: dict[str, date] = {**inline_dates, **override_dates}

    window_ids = [w["window_id"] for w in windows]
    evaluated_ids = window_ids[-3:]
    window_days = windows[0]["window_days"]

    items: list[dict[str, Any]] = []
    incomplete_window_count = 0

    for url in sorted(series_map):
        win_obs = series_map[url]
        obs_list: list[tuple[int | None, bool]] = [win_obs.get(wid, (None, False)) for wid in window_ids]
        counts: list[int | None] = [c if comp else None for c, comp in obs_list]
        (c0, comp0), (c1, comp1), (c2, comp2) = obs_list[-3], obs_list[-2], obs_list[-1]
        any_incomplete = (
            (not comp0) or (not comp1) or (not comp2) or (c0 is None) or (c1 is None) or (c2 is None)
        )

        mod_date = merged_dates.get(url)
        date_source = (
            "crawl_metadata_override"
            if url in override_dates
            else ("archive_inline" if url in inline_dates else None)
        )
        days_since_mod = (ref_d - mod_date).days if mod_date is not None else None
        stale_gt_threshold = days_since_mod is not None and days_since_mod > stale_days_threshold

        drop1_ratio = (
            ((c0 - c1) / c0)
            if (not any_incomplete and c0 is not None and c1 is not None and c0 > 0)
            else None
        )
        drop2_ratio = (
            ((c1 - c2) / c1)
            if (not any_incomplete and c1 is not None and c2 is not None and c1 > 0)
            else None
        )
        step1_pct = (
            round(100.0 * (c1 - c0) / c0, 2)
            if (not any_incomplete and c0 is not None and c1 is not None and c0 > 0)
            else None
        )
        step2_pct = (
            round(100.0 * (c2 - c1) / c1, 2)
            if (not any_incomplete and c1 is not None and c2 is not None and c1 > 0)
            else None
        )
        cum_pct = (
            round(100.0 * (c2 - c0) / c0, 2)
            if (not any_incomplete and c0 is not None and c2 is not None and c0 > 0)
            else None
        )

        if not windows_comparable:
            decay_flagged = False
            status = "incomparable_windows"
        elif any_incomplete:
            decay_flagged = False
            status = "insufficient_data"
            incomplete_window_count += 1
        else:
            assert c0 is not None and c1 is not None and c2 is not None
            step1_drop = drop1_ratio is not None and drop1_ratio > threshold_ratio
            step2_drop = drop2_ratio is not None and drop2_ratio > threshold_ratio
            sustained_zero_collapse = c0 > 0 and c1 == 0 and c2 == 0

            if c0 < min_baseline_clicks:
                decay_flagged = False
                status = "insufficient_baseline"
            elif (step1_drop and step2_drop) or sustained_zero_collapse:
                decay_flagged = True
                status = "decaying"
            elif step1_drop and c2 > c1:
                decay_flagged = False
                status = "recovered_blip"
            elif step1_drop and not step2_drop:
                decay_flagged = False
                status = "stabilized_after_drop"
            elif not step1_drop and step2_drop:
                decay_flagged = False
                status = "single_window_drop_watch"
            else:
                decay_flagged = False
                status = "healthy"

        if decay_flagged:
            assert c0 is not None and cum_pct is not None
            base_score = abs(cum_pct) * math.log1p(c0)
            mult = 1.5 if stale_gt_threshold else 1.0
            priority_score = round(base_score * mult, 2)
            priority_tier = "critical" if (stale_gt_threshold or cum_pct <= -40.0) else "high"
            if c1 == 0 and c2 == 0 and not stale_gt_threshold:
                enrichment_note = "sustained_zero_collapse"
            else:
                enrichment_note = (
                    "decay_accelerated_by_stale_content"
                    if stale_gt_threshold
                    else "active_decay_recent_content"
                )
        else:
            mult = 1.0
            priority_score = 0.0
            priority_tier = "none"
            if status == "incomparable_windows":
                enrichment_note = "incomparable_brand_filter_across_windows"
            elif status == "insufficient_data":
                enrichment_note = "incomplete_or_missing_window_observation_not_coerced_to_zero"
            elif stale_gt_threshold and status == "healthy":
                enrichment_note = "evergreen_healthy_not_flagged"
            else:
                enrichment_note = None

        items.append(
            {
                "target": url,
                "granularity": "page",
                "evaluated_windows": evaluated_ids,
                "window_clicks": dict(zip(window_ids, counts)),
                "baseline_clicks": c0 if comp0 else None,
                "mid_clicks": c1 if comp1 else None,
                "latest_clicks": c2 if comp2 else None,
                "step1_drop_ratio": drop1_ratio,
                "step2_drop_ratio": drop2_ratio,
                "step1_delta_pct": step1_pct,
                "step2_delta_pct": step2_pct,
                "cumulative_delta_pct": cum_pct,
                "date_modified": mod_date.isoformat() if mod_date else None,
                "date_modified_source": date_source,
                "days_since_modified": days_since_mod,
                "stale_gt_threshold": stale_gt_threshold,
                "decay_flagged": decay_flagged,
                "status": status,
                "enrichment_note": enrichment_note,
                "staleness_multiplier": mult,
                "priority_score": priority_score,
                "priority_tier": priority_tier,
            }
        )

    flagged = sorted(
        [i for i in items if i["decay_flagged"]],
        key=lambda x: (-x["priority_score"], x["target"]),
    )
    report = {
        "ok": True,
        "schema": DECAY_REPORT_SCHEMA,
        "granularity": "page",
        "reference_date": ref_d.isoformat(),
        "window_days": window_days,
        "windows_comparable": windows_comparable,
        "windows": [
            {
                "window_id": w["window_id"],
                "window_start": w["window_start"].isoformat(),
                "window_end": w["window_end"].isoformat(),
                "window_days": w["window_days"],
                "finalized": w["finalized"],
                "brand_filter_mode": w["brand_filter_mode"],
                "brand_regex": w.get("brand_regex"),
                "classifier_id": w.get("classifier_id"),
            }
            for w in windows
        ],
        "thresholds": {
            "drop_threshold_pct": drop_threshold_pct,
            "drop_threshold_ratio": threshold_ratio,
            "comparison_mode": "unrounded_float_strict_gt",
            "consecutive_windows_required": 2,
            "min_baseline_clicks": min_baseline_clicks,
            "stale_days_enrichment_only": stale_days_threshold,
            "gsc_finalization_lag_days": GSC_FINALIZATION_LAG_DAYS,
        },
        "warnings": warnings,
        "summary": {
            "total_evaluated": len(items),
            "decay_flagged_count": len(flagged),
            "healthy_count": sum(1 for i in items if i["status"] == "healthy"),
            "recovered_blip_count": sum(1 for i in items if i["status"] == "recovered_blip"),
            "stabilized_after_drop_count": sum(1 for i in items if i["status"] == "stabilized_after_drop"),
            "single_window_drop_watch_count": sum(
                1 for i in items if i["status"] == "single_window_drop_watch"
            ),
            "insufficient_baseline_count": sum(1 for i in items if i["status"] == "insufficient_baseline"),
            "incomplete_window_count": incomplete_window_count,
            "incomparable_windows_count": sum(1 for i in items if i["status"] == "incomparable_windows"),
            "stale_healthy_not_flagged_count": sum(
                1 for i in items if not i["decay_flagged"] and i["stale_gt_threshold"]
            ),
        },
        "flagged": flagged,
        "all_items": items,
    }
    validate_artifact(DECAY_REPORT_SCHEMA, report)
    return report


detect_content_decay = audit_content_decay


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--archive", required=True, type=Path, help="Path to gsc-page-archive.v1 JSON file")
    parser.add_argument("--reference-date", required=True, type=str, help="Reference date (YYYY-MM-DD)")
    parser.add_argument(
        "--crawl-metadata",
        default=None,
        type=Path,
        help="Optional JSON file with URL -> dateModified overrides",
    )
    parser.add_argument(
        "--drop-threshold-pct", default=15.0, type=float, help="Strict drop threshold in percent (default 15.0)"
    )
    parser.add_argument(
        "--min-baseline-clicks", default=20, type=int, help="Min baseline non-brand clicks (default 20)"
    )
    parser.add_argument(
        "--stale-days-threshold", default=90, type=int, help="Staleness enrichment days (default 90)"
    )
    parser.add_argument(
        "--allow-unfinalized",
        action="store_true",
        default=False,
        help="Allow auditing windows marked unfinalized or within the 3-day GSC finalization lag",
    )
    parser.add_argument("--out", default=None, type=Path, help="Optional JSON output path")


def run(args: argparse.Namespace) -> int:
    distinct(args.archive, args.crawl_metadata, args.out)
    crawl_meta = None
    if args.crawl_metadata is not None:
        crawl_meta = read_json(validate_no_linked_ancestors(args.crawl_metadata, role="input"))
    report = audit_content_decay(
        args.archive,
        reference_date=args.reference_date,
        crawl_metadata=crawl_meta,
        drop_threshold_pct=args.drop_threshold_pct,
        min_baseline_clicks=args.min_baseline_clicks,
        stale_days_threshold=args.stale_days_threshold,
        allow_unfinalized=bool(args.allow_unfinalized),
    )
    if args.out is None:
        print(pretty(report), end="")
    else:
        path = validate_no_linked_ancestors(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        publish({path: pretty(report)})
    return 0
