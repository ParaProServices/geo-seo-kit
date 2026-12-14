"""Offline adapter that builds a validated run_config.json from aeo-kit outputs."""

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .state import initial_state, prior_week


def _reject_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant: {token}")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _read_json(path: Path) -> Any:
    return json.loads(
        path.read_text(encoding="utf-8-sig"),
        object_pairs_hook=_unique,
        parse_constant=_reject_constant,
    )


def _first_str(*values: Any) -> str:
    for val in values:
        if isinstance(val, str):
            return val
    return ""


def _page_from_lint(data: Any) -> list[dict[str, Any]]:
    """Convert an aeo-kit lint JSON report or page list into runner page records."""
    if isinstance(data, dict) and isinstance(data.get("pages"), list):
        items = data["pages"]
    elif isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = [data]
    else:
        raise ValueError("lint-json must be an aeo-kit report object or array of page objects")
    if not items:
        raise ValueError("lint-json contains no pages")
    pages: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("lint-json entries must be JSON objects")
        url = item.get("final_url") or item.get("url") or item.get("source")
        if not isinstance(url, str) or not url.strip():
            raise ValueError("lint-json entry is missing url/final_url")
        metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        title = _first_str(item.get("title"), metrics.get("title"), meta.get("title"))
        description = _first_str(
            item.get("description"), metrics.get("description"), meta.get("description")
        )
        # Preserve only real extracted text (e.g. aeo-kit metrics.first_200); never invent prose.
        text = _first_str(item.get("text"), metrics.get("first_200"), item.get("first_200"))
        claims = item.get("claims") if isinstance(item.get("claims"), dict) else {}
        pages.append(
            {
                "url": url.strip(),
                "title": title,
                "description": description,
                "text": text,
                "claims": {str(k): str(v) for k, v in claims.items()},
            }
        )
    return pages


def _sov_from_tracker(state: Any, brand: str, week: str) -> tuple[int, int]:
    """Compute (mentions, total_mentions) from a tracker state.json for one brand & ISO week."""
    if not isinstance(state, dict):
        raise ValueError("tracker state must be a JSON object")
    prompts = state.get("prompts", [])
    runs = state.get("weekly_runs", [])
    if not isinstance(prompts, list) or not isinstance(runs, list):
        raise ValueError("tracker state must contain prompts and weekly_runs arrays")
    brand_prompts = {
        p.get("id") for p in prompts if isinstance(p, dict) and p.get("brand") == brand
    }
    mentions = 0
    total = 0
    for run in runs:
        if not isinstance(run, dict) or run.get("prompt_id") not in brand_prompts:
            continue
        raw_date = run.get("run_date_utc")
        if not isinstance(raw_date, str):
            continue
        try:
            d = date.fromisoformat(raw_date)
        except ValueError:
            continue
        iso_year, iso_week, _ = d.isocalendar()
        if f"{iso_year:04d}-W{iso_week:02d}" != week:
            continue
        total += 1
        if run.get("brand_mentioned") is True:
            mentions += 1
    return mentions, total


def build_config(
    *,
    monitor_id: str,
    week: str,
    run_id: str | None = None,
    lint_files: list[Path] | None = None,
    expected_claims_file: Path | None = None,
    tracker_state_file: Path | None = None,
    brand: str | None = None,
    mentions: int | None = None,
    total_mentions: int | None = None,
    max_steps: int = 5,
    step_cost_micros: int = 0,
    max_cost_micros: int = 0,
    proposed_actions: list[str] | None = None,
) -> dict[str, Any]:
    prior_week(week)
    pages: list[dict[str, Any]] = []
    for path in lint_files or []:
        pages.extend(_page_from_lint(_read_json(path)))
    expected_claims: dict[str, str] = {}
    if expected_claims_file is not None:
        raw_claims = _read_json(expected_claims_file)
        if not isinstance(raw_claims, dict):
            raise ValueError("expected-claims JSON must be an object mapping claim names to strings")
        expected_claims = raw_claims
    if tracker_state_file is not None:
        if not brand:
            raise ValueError("--tracker-state requires --brand")
        t_mentions, t_total = _sov_from_tracker(_read_json(tracker_state_file), brand, week)
        if mentions is None:
            mentions = t_mentions
        if total_mentions is None:
            total_mentions = t_total
    cfg: dict[str, Any] = {
        "monitor_id": monitor_id,
        "week": week,
        "run_id": run_id or f"{monitor_id}-{week}",
        "pages": pages,
        "expected_claims": expected_claims,
        "mentions": 0 if mentions is None else mentions,
        "total_mentions": 0 if total_mentions is None else total_mentions,
        "max_steps": max_steps,
        "step_cost_micros": step_cost_micros,
        "max_cost_micros": max_cost_micros,
        "proposed_actions": list(proposed_actions or []),
    }
    # Validate through the exact runner boundary before returning.
    initial_state(cfg)
    return cfg


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staging = Path(temp.name)
        try:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        except Exception:
            temp.close()
            staging.unlink(missing_ok=True)
            raise
    try:
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="geo-seo-cron-collect",
        description="Build a validated run_config.json for geo-seo-cron-run from local geo-seo outputs.",
        allow_abbrev=False,
    )
    parser.add_argument("--monitor-id", required=True, help="Stable monitor identifier")
    parser.add_argument("--week", required=True, help="Target ISO week (YYYY-Www)")
    parser.add_argument("--run-id", help="Unique run identifier (defaults to <monitor-id>-<week>)")
    parser.add_argument(
        "--lint-json",
        type=Path,
        action="append",
        required=True,
        help="Path to geo-seo lint JSON output or page array (repeatable)",
    )
    parser.add_argument("--expected-claims", type=Path, help="JSON object of expected claims")
    parser.add_argument("--tracker-state", type=Path, help="Optional geo-seo tracker state.json for SOV counts")
    parser.add_argument("--brand", help="Brand ID in tracker state.json (required with --tracker-state)")
    parser.add_argument("--mentions", type=int, help="Override brand mention count")
    parser.add_argument("--total-mentions", type=int, help="Override total mention count")
    parser.add_argument("--max-steps", type=int, default=5)
    parser.add_argument("--step-cost-micros", type=int, default=0)
    parser.add_argument("--max-cost-micros", type=int, default=None)
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=None,
        help="Optional USD spend cap converted to max_cost_micros (mutually exclusive with --max-cost-micros)",
    )
    parser.add_argument("--proposed-action", action="append", default=[])
    parser.add_argument("--out", required=True, type=Path, help="Destination run_config.json path")
    args = parser.parse_args(argv)
    try:
        if args.max_budget_usd is not None and args.max_cost_micros is not None:
            raise ValueError("Pass either --max-budget-usd or --max-cost-micros, not both")
        if args.max_budget_usd is not None:
            if args.max_budget_usd < 0:
                raise ValueError("--max-budget-usd must be >= 0")
            max_cost_micros = int(round(args.max_budget_usd * 1_000_000))
        else:
            max_cost_micros = 0 if args.max_cost_micros is None else args.max_cost_micros
        inputs = [p.resolve() for p in (*args.lint_json, args.expected_claims, args.tracker_state) if p]
        if args.out.resolve() in inputs:
            raise ValueError("--out must not overwrite an input file")
        cfg = build_config(
            monitor_id=args.monitor_id,
            week=args.week,
            run_id=args.run_id,
            lint_files=args.lint_json,
            expected_claims_file=args.expected_claims,
            tracker_state_file=args.tracker_state,
            brand=args.brand,
            mentions=args.mentions,
            total_mentions=args.total_mentions,
            max_steps=args.max_steps,
            step_cost_micros=args.step_cost_micros,
            max_cost_micros=max_cost_micros,
            proposed_actions=args.proposed_action,
        )
        _write_json(args.out, cfg)
        print(f"wrote {args.out} ({len(cfg['pages'])} pages, week={cfg['week']})")
        return 0
    except (OSError, ValueError, RecursionError) as exc:
        print(f"aeo-cron-collect: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (ValueError, RecursionError)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
