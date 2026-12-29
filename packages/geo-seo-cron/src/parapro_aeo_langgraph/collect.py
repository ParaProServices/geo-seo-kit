"""Offline adapter that builds a validated run_config.json from geo-seo outputs."""

import argparse
from decimal import Decimal, InvalidOperation
import json
import os
import re
import stat
import sys
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from . import __version__
from .evidence import audit_labels, lint_labels, pair_labels
from .state import AUDIT_SOURCES, initial_state, prior_week, usd_to_micros_floor

MAX_BYTES = 8 * 1024 * 1024
_ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_usd_to_micros_floor = usd_to_micros_floor


def _is_linked(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junc = getattr(path, "is_junction", None)
    if callable(is_junc) and is_junc():
        return True
    os_is_junc = getattr(os.path, "isjunction", None)
    if callable(os_is_junc) and os_is_junc(path):
        return True
    try:
        st = os.lstat(path)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_flag and (getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    except OSError:
        pass
    return False


def _parse_decimal_arg(raw: str) -> Decimal:
    try:
        return Decimal(raw)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"invalid decimal value: {raw!r}") from exc


def _reject_network_path(path: Path) -> None:
    raw, posix = str(path), path.as_posix()
    if posix.startswith(("//", "/??/")) or raw.startswith(("\\\\", "\\??\\")):
        raise ValueError("use local paths for inputs and output")
    resolved = path.resolve()
    res_raw, res_posix = str(resolved), resolved.as_posix()
    if res_posix.startswith(("//", "/??/")) or res_raw.startswith(("\\\\", "\\??\\")):
        raise ValueError("use local paths for inputs and output")


def _reject_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant: {token}")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _read_json(path: Path) -> Any:
    _reject_network_path(path)
    if _is_linked(path):
        raise ValueError(f"refusing to read linked input {path}")
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{path.name}: exceeds maximum input size ({MAX_BYTES} bytes)")
    return json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=_unique,
        parse_constant=_reject_constant,
    )


def _first_str(*values: Any) -> str:
    for val in values:
        if isinstance(val, str):
            return val
    return ""


def _parse_lint_pages(data: Any) -> tuple[list[dict[str, Any]], list[str], set[str]]:
    """Return pages, URLs missing explicit claims, and normalized lint findings."""
    findings: set[str] = set()
    if isinstance(data, dict) and isinstance(data.get("pages"), list):
        items = data["pages"]
        findings.update(pair_labels(data))
    elif isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = [data]
    else:
        raise ValueError("lint-json must be a geo-seo report object or array of page objects")
    if not items:
        raise ValueError("lint-json contains no pages")
    pages: list[dict[str, Any]] = []
    missing_claims_urls: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("lint-json entries must be JSON objects")
        url = item.get("final_url") or item.get("url") or item.get("source")
        if not isinstance(url, str) or not url.strip():
            raise ValueError("lint-json entry is missing url/final_url")
        clean_url = url.strip()
        findings.update(lint_labels(item, clean_url))
        metrics = item["metrics"] if isinstance(item.get("metrics"), dict) else {}
        meta = item["metadata"] if isinstance(item.get("metadata"), dict) else {}
        title = _first_str(item.get("title"), metrics.get("title"), meta.get("title"))
        description = _first_str(
            item.get("description"), metrics.get("description"), meta.get("description")
        )
        # Preserve only real extracted text (e.g. geo-seo metrics.first_200); never invent prose.
        text = _first_str(item.get("text"), metrics.get("first_200"), item.get("first_200"))
        raw_claims = item.get("claims")
        if raw_claims is None:
            missing_claims_urls.append(clean_url)
            claims: dict[str, str] = {}
        elif not isinstance(raw_claims, dict):
            raise ValueError("lint-json entry claims must be a JSON object mapping strings to strings")
        else:
            claims = {}
            for k, v in raw_claims.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise ValueError(f"lint-json entry claims[{k!r}] must be a string")
                claims[k] = v
        pages.append(
            {
                "url": clean_url,
                "title": title,
                "description": description,
                "text": text,
                "claims": claims,
            }
        )
    return pages, missing_claims_urls, findings


def _sov_from_tracker(state: Any, brand: str, week: str) -> tuple[int, int]:
    """Compute (mentions, total_mentions) from a tracker state.json for one brand & ISO week."""
    if not isinstance(state, dict):
        raise ValueError("tracker state must be a JSON object")
    if "prompts" not in state or "weekly_runs" not in state:
        raise ValueError("tracker state must contain prompts and weekly_runs arrays")
    prompts = state["prompts"]
    runs = state["weekly_runs"]
    if not isinstance(prompts, list) or not isinstance(runs, list):
        raise ValueError("tracker state must contain prompts and weekly_runs arrays")
    seen_prompt_ids: set[str] = set()
    brand_prompts: set[str] = set()
    for p in prompts:
        if not isinstance(p, dict):
            raise ValueError("tracker state prompts entries must be JSON objects")
        pid = p.get("id")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError("tracker state prompt entry is missing a nonempty string id")
        if pid in seen_prompt_ids:
            raise ValueError(f"tracker state contains duplicate prompt id {pid!r}")
        seen_prompt_ids.add(pid)
        if p.get("brand") == brand:
            brand_prompts.add(pid)
    if not brand_prompts:
        raise ValueError(f"tracker state contains no prompts for brand {brand!r}")
    seen_runs: set[tuple[str, str, str]] = set()
    mentions = 0
    total = 0
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("tracker state weekly_runs entries must be JSON objects")
        run_pid = run.get("prompt_id")
        if not isinstance(run_pid, str) or not run_pid.strip():
            raise ValueError("tracker state weekly_runs entry is missing a nonempty string prompt_id")
        engine = run.get("engine")
        if not isinstance(engine, str) or not engine.strip():
            raise ValueError("tracker state weekly_runs entry is missing a nonempty string engine")
        raw_date = run.get("run_date_utc")
        if not isinstance(raw_date, str) or not _ISO_DATE_RE.fullmatch(raw_date):
            raise ValueError(f"tracker state weekly_runs entry has invalid run_date_utc {raw_date!r}")
        d = date.fromisoformat(raw_date)
        iso_year, iso_week, _ = d.isocalendar()
        run_week = f"{iso_year:04d}-W{iso_week:02d}"
        mentioned = run.get("brand_mentioned")
        if type(mentioned) is not bool:
            raise ValueError("tracker state weekly_runs entry brand_mentioned must be a boolean")
        run_key = (run_pid, engine, run_week)
        if run_key in seen_runs:
            raise ValueError(
                f"tracker state contains duplicate weekly observation for ({run_pid!r}, {engine!r}, {run_week!r})"
            )
        seen_runs.add(run_key)
        if run_pid not in brand_prompts or run_week != week:
            continue
        total += 1
        if mentioned:
            mentions += 1
    return mentions, total


def build_config(
    *,
    monitor_id: str,
    week: str,
    run_id: str | None = None,
    lint_files: list[Path] | None = None,
    audit_files: dict[str, list[Path]] | None = None,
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
    missing_claims_urls: list[str] = []
    findings: set[str] = set()
    for path in lint_files or []:
        parsed_pages, missing_urls, labels = _parse_lint_pages(_read_json(path))
        pages.extend(parsed_pages)
        missing_claims_urls.extend(missing_urls)
        findings.update(labels)
    sources = {"lint": sorted(findings)} if findings else {}
    for source, paths in (audit_files or {}).items():
        if source not in AUDIT_SOURCES:
            raise ValueError(f"unknown audit source: {source}")
        if paths:
            sources[source] = sorted({
                label for path in paths for label in audit_labels(source, _read_json(path))
            })
    expected_claims: dict[str, str] = {}
    if expected_claims_file is not None:
        raw_claims = _read_json(expected_claims_file)
        if not isinstance(raw_claims, dict):
            raise ValueError("expected-claims JSON must be an object mapping claim names to strings")
        expected_claims = raw_claims
        if expected_claims and missing_claims_urls:
            sample = ", ".join(missing_claims_urls[:3])
            raise ValueError(
                f"--expected-claims requires every page entry to carry a 'claims' mapping "
                f"(missing on: {sample}); native geo-seo lint JSON does not extract claims "
                f"(supply page JSON objects containing a 'claims' dict or omit --expected-claims)"
            )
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
    if sources:
        cfg["source_findings"] = sources
    # Validate through the exact runner boundary before returning.
    initial_state(cfg)
    return cfg


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    _reject_network_path(path)
    if _is_linked(path):
        raise ValueError(f"refusing to write to linked path {path}")
    raw = (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError(
            f"{path.name}: serialized config exceeds maximum size ({MAX_BYTES} bytes)"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staging = Path(temp.name)
        try:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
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
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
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
    for source in AUDIT_SOURCES:
        parser.add_argument(
            f"--{source}-json", type=Path, action="append", default=[],
            help=f"Optional local geo-seo {source} report (repeatable)",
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
        type=_parse_decimal_arg,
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
            max_cost_micros = usd_to_micros_floor(args.max_budget_usd)
        else:
            max_cost_micros = 0 if args.max_cost_micros is None else args.max_cost_micros
        _reject_network_path(args.out)
        audit_files = {
            source: getattr(args, source.replace("-", "_") + "_json")
            for source in AUDIT_SOURCES
        }
        reports = [path for paths in audit_files.values() for path in paths]
        output = args.out.resolve()
        for path in (*args.lint_json, *reports, args.expected_claims, args.tracker_state):
            if path is not None:
                _reject_network_path(path)
                if path.resolve() == output:
                    raise ValueError("--out must not overwrite an input file")
        cfg = build_config(
            monitor_id=args.monitor_id,
            week=args.week,
            run_id=args.run_id,
            lint_files=args.lint_json,
            audit_files=audit_files,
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
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"geo-seo-cron-collect: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (ValueError, OverflowError, RecursionError)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
