"""Scheduled, offline audit with versioned local weekly reports."""

import argparse
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
import json
import os
import re
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from . import __version__
from .graph import run_audit
from .locking import MAX_TIMEOUT, dir_lock as _dir_lock, validate_timeout
from .state import (
    AeoAuditState,
    initial_state,
    parse_week,
    prior_week,
    read_baseline,
    usd_to_micros_floor,
)

WEEK_FILE_RE = re.compile(r"^([0-9]{4}-W[0-9]{2})(\.partial)?\.json$")
MAX_BYTES = 8 * 1024 * 1024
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
        raise ValueError("use local paths for configuration and output")
    resolved = path.resolve()
    res_raw, res_posix = str(resolved), resolved.as_posix()
    if res_posix.startswith(("//", "/??/")) or res_raw.startswith(("\\\\", "\\??\\")):
        raise ValueError("use local paths for configuration and output")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _reject_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant: {token}")


def _read(path: Path) -> Any:
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{path.name}: exceeds maximum input size ({MAX_BYTES} bytes)")
    return json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=_unique,
        parse_constant=_reject_constant,
    )


def digest(
    state: AeoAuditState,
    *,
    baseline_week: str | None = None,
    baseline_gap: bool = False,
) -> dict[str, Any]:
    omitted = {
        "previous",
        "pages",
        "source_findings",
        "expected_claims",
        "proposed_actions",
        "mentions",
        "total_mentions",
    }
    report = {k: v for k, v in state.items() if k not in omitted}
    if not state["audit_findings"]:
        report.pop("audit_findings")
    if baseline_week is None and state["previous"]:
        baseline_week = prior_week(state["week"])
    report["baseline_week"] = baseline_week
    report["baseline_gap"] = bool(baseline_gap)
    return report


def markdown(
    state: AeoAuditState,
    *,
    baseline_week: str | None = None,
    baseline_gap: bool = False,
    completed_exists: bool = False,
) -> str:
    completed = state["budget_steps_used"]
    lines = [
        f"# Weekly AEO audit | {state['week']}",
        "",
        f"**{state['status']}**",
        "",
        f"    Monitor: {state['monitor_id']}",
        f"    Run: {state['run_id']}",
        "",
        f"Pages: {len(state['target_urls'])}  ",
        f"Steps: {completed}/{state['max_steps']}  ",
        f"Cost (micros): {state['cost_micros_used']}/{state['max_cost_micros']}",
        "",
    ]
    if state["budget_exhausted"]:
        lines.extend(["**Incomplete audit. Budget exhausted.**", ""])
        if completed_exists:
            lines.extend(
                [
                    f"Note: a completed snapshot for {state['week']} already exists in this directory.",
                    "",
                ]
            )
    if baseline_gap and baseline_week:
        lines.extend(
            [
                f"**Baseline gap: {prior_week(state['week'])} missing; compared against latest completed snapshot {baseline_week}.**",
                "",
            ]
        )

    # Keep untrusted labels and URLs in indented code blocks, never inline Markdown.
    def section(name: str, items: list[str], empty: str = "None.") -> None:
        lines.extend([f"## {name}", ""])
        lines.extend([f"    {item}" for item in items] or [empty])
        lines.append("")

    section("Pending human approval", state["pending_approvals"])
    baseline = baseline_week if baseline_week is not None else (
        prior_week(state["week"]) if state["previous"] else None
    )
    no_comparison = (
        "Incomplete audit." if state["budget_exhausted"] else "No prior week."
    )
    section(
        "Regressions",
        state["regressions"],
        no_comparison if not baseline or state["budget_exhausted"] else "None.",
    )
    lines.extend(["## Share of voice", ""])
    sov = state["sov_summary"]
    points = sov["basis_points"]
    if state["budget_exhausted"]:
        lines.append("Not evaluated.")
    elif points is None:
        lines.append("No sample.")
    else:
        lines.append(
            f"{points // 100}.{points % 100:02d}% ({sov['mentions']}/{sov['total_mentions']})"
        )
    lines.append("")
    changes = [
        f"{kind}: {url}"
        for kind, urls in sorted(state["freshness_diff"].items())
        for url in urls
    ]
    section(
        f"Freshness vs {baseline}" if baseline else "Freshness",
        changes,
        "No prior week." if completed else "Not evaluated.",
    )
    for index, (name, findings) in enumerate(
        [
            ("Lint", state["lint_findings"]),
            ("Conflicting claims", state["claim_conflicts"]),
            ("Accuracy", state["accuracy_findings"]),
        ],
        start=2,
    ):
        section(name, findings, "None." if completed >= index else "Not evaluated.")
    for source, findings in state["audit_findings"].items():
        section(source, findings)
    return "\n".join(lines)


def _stage(directory: Path, contents: str) -> Path:
    data = contents.encode("utf-8")
    with NamedTemporaryFile(dir=directory, delete=False) as temp:
        staging = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            staging.unlink(missing_ok=True)
            raise
    return staging


def _serialize_digest(
    state: AeoAuditState,
    *,
    baseline_week: str | None = None,
    baseline_gap: bool = False,
    json_name: str,
) -> str:
    json_text = (
        json.dumps(
            digest(state, baseline_week=baseline_week, baseline_gap=baseline_gap),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
    if len(json_text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(
            f"{json_name}: serialized snapshot exceeds maximum size ({MAX_BYTES} bytes)"
        )
    return json_text


def _publish_pair(md_path: Path, md_contents: str, json_path: Path, json_contents: str) -> None:
    if len(json_contents.encode("utf-8")) > MAX_BYTES:
        raise ValueError(
            f"{json_path.name}: serialized snapshot exceeds maximum size ({MAX_BYTES} bytes)"
        )
    if _is_linked(md_path.parent):
        raise ValueError(f"refusing to write into linked directory {md_path.parent}")
    for target in (md_path, json_path):
        if _is_linked(target):
            raise ValueError(f"refusing to overwrite linked path {target}")
    md_stage = _stage(md_path.parent, md_contents)
    json_stage: Path | None = None
    md_backup: Path | None = None
    md_replaced = False
    preserve_md_backup = False
    try:
        json_stage = _stage(json_path.parent, json_contents)
        if md_path.exists():
            md_backup = _stage(md_path.parent, md_path.read_text(encoding="utf-8"))
        md_stage.replace(md_path)
        md_replaced = True
        json_stage.replace(json_path)
    except BaseException as exc:
        if md_replaced:
            try:
                if md_backup is not None and md_backup.exists():
                    md_backup.replace(md_path)
                else:
                    md_path.unlink(missing_ok=True)
            except OSError as rb_exc:
                if md_backup is not None and md_backup.exists():
                    preserve_md_backup = True
                    raise OSError(
                        f"Failed to publish {json_path.name} ({exc}) and failed to restore "
                        f"{md_path.name} ({rb_exc}); prior Markdown backup preserved at {md_backup}"
                    ) from exc
                raise OSError(
                    f"Failed to publish {json_path.name} ({exc}) and failed to remove "
                    f"newly written {md_path.name} ({rb_exc}); manual recovery required"
                ) from exc
        raise
    finally:
        md_stage.unlink(missing_ok=True)
        if json_stage is not None:
            json_stage.unlink(missing_ok=True)
        if md_backup is not None and not preserve_md_backup:
            md_backup.unlink(missing_ok=True)


def _check_directory_ownership(out_dir: Path, monitor_id: str) -> list[str]:
    """Ensure every existing week snapshot in out_dir belongs to monitor_id; return completed weeks."""
    completed_weeks: list[str] = []
    if not out_dir.exists():
        return completed_weeks
    if not out_dir.is_dir():
        raise OSError(f"output path {out_dir} is not a directory")
    for entry in sorted(out_dir.iterdir()):
        match = WEEK_FILE_RE.fullmatch(entry.name)
        if not match:
            continue
        if _is_linked(entry):
            raise ValueError(f"refusing to read linked snapshot {entry}")
        if not entry.is_file():
            continue
        week_label, is_partial = match.groups()
        data = _read(entry)
        if not isinstance(data, dict) or data.get("monitor_id") != monitor_id:
            raise ValueError(
                f"output directory belongs to another monitor ({entry.name} has monitor_id={data.get('monitor_id') if isinstance(data, dict) else None!r})"
            )
        if not is_partial:
            completed_weeks.append(week_label)
    return completed_weeks


def _load_baseline(
    out_dir: Path,
    state: AeoAuditState,
    week_key: tuple[int, int],
    previous: str,
) -> tuple[str | None, bool]:
    completed_weeks = _check_directory_ownership(out_dir, state["monitor_id"])
    baseline_week: str | None = None
    baseline_gap = False
    direct_prior = out_dir / f"{previous}.json"
    if _is_linked(direct_prior):
        raise ValueError(f"refusing to read linked snapshot {direct_prior}")
    if direct_prior.exists():
        baseline = _read(direct_prior)
        state["previous"] = read_baseline(baseline, state["monitor_id"], previous)
        baseline_week = previous
    else:
        earlier = [w for w in completed_weeks if parse_week(w) < week_key]
        if earlier:
            latest = max(earlier, key=parse_week)
            latest_path = out_dir / f"{latest}.json"
            if _is_linked(latest_path):
                raise ValueError(f"refusing to read linked snapshot {latest_path}")
            baseline = _read(latest_path)
            state["previous"] = read_baseline(baseline, state["monitor_id"], latest)
            baseline_week = latest
            baseline_gap = True
    return baseline_week, baseline_gap


def _exit_code(result: AeoAuditState) -> int:
    if result["budget_exhausted"]:
        return 4
    if result["pending_approvals"]:
        return 3
    return 5 if result["regressions"] else 0


def execute(
    config: Path,
    out_dir: Path,
    *,
    max_budget_usd: Decimal | str | int | float | None = None,
    dry_run: bool = False,
    json_output: bool = False,
    lock_timeout: float = 0,
    force_stale_lock: bool = False,
) -> int:
    if json_output and not dry_run:
        raise ValueError("--json requires --dry-run")
    validate_timeout(lock_timeout)
    for path in (config, out_dir):
        _reject_network_path(path)
    if _is_linked(config):
        raise ValueError(f"refusing to read linked configuration {config}")
    state = initial_state(_read(config))
    if max_budget_usd is not None:
        cap_micros = usd_to_micros_floor(max_budget_usd)
        state["max_cost_micros"] = min(state["max_cost_micros"], cap_micros)
    week = state["week"]
    week_key = parse_week(week)
    previous = prior_week(week)

    config_resolved = config.resolve()
    week_targets = {
        (out_dir / f"{week}{ext}").resolve()
        for ext in (".json", ".md", ".partial.json", ".partial.md")
    }
    if config_resolved in week_targets:
        raise ValueError("output would overwrite or remove input")

    if not dry_run:
        if _is_linked(out_dir):
            raise ValueError(f"refusing to use linked output directory {out_dir}")
        out_dir.mkdir(parents=True, exist_ok=True)
    lock = nullcontext() if dry_run else _dir_lock(
        out_dir, lock_timeout=lock_timeout, force_stale_lock=force_stale_lock
    )
    with lock:
        baseline_week, baseline_gap = _load_baseline(out_dir, state, week_key, previous)
        result = run_audit(state)
        suffix = ".partial" if result["budget_exhausted"] else ""
        stem = week + suffix
        json_path = out_dir / f"{stem}.json"
        md_path = out_dir / f"{stem}.md"
        if config_resolved in (json_path.resolve(), md_path.resolve()):
            raise ValueError("output would overwrite input")
        json_text = _serialize_digest(
            result,
            baseline_week=baseline_week,
            baseline_gap=baseline_gap,
            json_name=json_path.name,
        )
        code = _exit_code(result)
        summary = f"{week} {result['status']} regressions={len(result['regressions'])}"
        if json_output:
            print(json.dumps({
                "estimated_cost_micros": result["cost_micros_used"],
                "baseline_week": baseline_week,
                "baseline_gap": baseline_gap,
                "would_regress": bool(result["regressions"]),
                "exit_code": code,
            }, sort_keys=True))
            return code
        if dry_run:
            print(
                f"[dry-run] {summary} "
                f"cost_micros={result['cost_micros_used']}/{result['max_cost_micros']}"
            )
            return code
        md_text = markdown(
            result,
            baseline_week=baseline_week,
            baseline_gap=baseline_gap,
            completed_exists=(out_dir / f"{week}.json").exists(),
        )
        _publish_pair(md_path, md_text, json_path, json_text)
        if not result["budget_exhausted"]:
            for stale in (out_dir / f"{week}.partial.json", out_dir / f"{week}.partial.md"):
                if not _is_linked(stale) and stale.resolve() != config_resolved:
                    stale.unlink(missing_ok=True)
    print(summary)
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="geo-seo-cron-run", allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config", required=True, type=Path, help="local weekly input JSON"
    )
    parser.add_argument(
        "--out-dir", required=True, type=Path, help="local history for one monitor"
    )
    parser.add_argument(
        "--max-budget-usd",
        type=_parse_decimal_arg,
        default=None,
        help="optional invocation-time USD spend cap (fail-closed ceiling)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run audit and evaluate budget/regression gates without writing output files",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="print one machine-readable summary (requires --dry-run)",
    )
    parser.add_argument(
        "--lock-timeout", type=float, default=0, metavar="SECONDS",
        help=f"wait up to this many seconds for the directory lock (0-{MAX_TIMEOUT}, default 0)",
    )
    parser.add_argument(
        "--force-stale-lock", action="store_true",
        help="recover only a valid lock whose local owner is confirmed dead",
    )
    args = parser.parse_args(argv)
    try:
        return execute(
            args.config,
            args.out_dir,
            max_budget_usd=args.max_budget_usd,
            dry_run=args.dry_run,
            json_output=args.json,
            lock_timeout=args.lock_timeout,
            force_stale_lock=args.force_stale_lock,
        )
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"geo-seo-cron-run: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (ValueError, OverflowError, RecursionError)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
