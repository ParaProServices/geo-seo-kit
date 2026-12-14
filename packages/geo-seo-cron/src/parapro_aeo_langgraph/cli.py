"""Scheduled, offline audit with versioned local weekly reports."""

import argparse
from contextlib import contextmanager
import json
import os
import re
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Iterator

from .graph import run_audit
from .state import AeoAuditState, initial_state, parse_week, prior_week, read_baseline

WEEK_FILE_RE = re.compile(r"^([0-9]{4}-W[0-9]{2})(\.partial)?\.json$")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _reject_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant: {token}")


def _read(path: Path) -> Any:
    return json.loads(
        path.read_text(encoding="utf-8-sig"),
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
        "expected_claims",
        "proposed_actions",
        "mentions",
        "total_mentions",
    }
    report = {k: v for k, v in state.items() if k not in omitted}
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
    return "\n".join(lines)


def _replace(path: Path, contents: str) -> None:
    data = contents.encode("utf-8")
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staging = Path(temp.name)
        try:
            temp.write(data)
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


@contextmanager
def _dir_lock(out_dir: Path) -> Iterator[None]:
    lock_path = out_dir / ".aeo-cron.lock"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(lock_path, flags, 0o600)
    except FileExistsError:
        raise OSError(
            f"lock file {lock_path} is held by another run; wait for it to finish or remove stale lock"
        ) from None
    try:
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
    finally:
        os.close(fd)
    try:
        yield
    finally:
        lock_path.unlink(missing_ok=True)


def _check_directory_ownership(out_dir: Path, monitor_id: str) -> list[str]:
    """Ensure every existing week snapshot in out_dir belongs to monitor_id; return completed weeks."""
    completed_weeks: list[str] = []
    if not out_dir.exists():
        return completed_weeks
    if not out_dir.is_dir():
        raise OSError(f"output path {out_dir} is not a directory")
    for entry in sorted(out_dir.iterdir()):
        match = WEEK_FILE_RE.fullmatch(entry.name)
        if not match or not entry.is_file():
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


def execute(
    config: Path,
    out_dir: Path,
    *,
    max_budget_usd: float | None = None,
    dry_run: bool = False,
) -> int:
    for path in (config, out_dir):
        if path.as_posix().startswith("//") or str(path).startswith("\\\\"):
            raise ValueError("use local paths for configuration and output")
    state = initial_state(_read(config))
    if max_budget_usd is not None:
        if max_budget_usd < 0:
            raise ValueError("--max-budget-usd must be >= 0")
        cap_micros = int(round(max_budget_usd * 1_000_000))
        state["max_cost_micros"] = min(state["max_cost_micros"], cap_micros) if state["max_cost_micros"] > 0 else cap_micros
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

    completed_weeks = _check_directory_ownership(out_dir, state["monitor_id"])
    baseline_week: str | None = None
    baseline_gap = False
    direct_prior = out_dir / f"{previous}.json"
    if direct_prior.exists():
        baseline = _read(direct_prior)
        state["previous"] = read_baseline(baseline, state["monitor_id"], previous)
        baseline_week = previous
    else:
        earlier = [w for w in completed_weeks if parse_week(w) < week_key]
        if earlier:
            latest = max(earlier, key=parse_week)
            baseline = _read(out_dir / f"{latest}.json")
            state["previous"] = read_baseline(baseline, state["monitor_id"], latest)
            baseline_week = latest
            baseline_gap = True

    result = run_audit(state)
    if dry_run:
        print(
            f"[dry-run] {week} {result['status']} regressions={len(result['regressions'])} "
            f"cost_micros={result['cost_micros_used']}/{result['max_cost_micros']}"
        )
        if result["budget_exhausted"]:
            return 4
        if result["pending_approvals"]:
            return 3
        return 5 if result["regressions"] else 0
    suffix = ".partial" if result["budget_exhausted"] else ""
    stem = week + suffix
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    if config_resolved in (json_path.resolve(), md_path.resolve()):
        raise ValueError("output would overwrite input")
    completed_exists = (out_dir / f"{week}.json").exists()
    with _dir_lock(out_dir):
        _replace(
            md_path,
            markdown(
                result,
                baseline_week=baseline_week,
                baseline_gap=baseline_gap,
                completed_exists=completed_exists,
            ),
        )
        _replace(
            json_path,
            json.dumps(
                digest(result, baseline_week=baseline_week, baseline_gap=baseline_gap),
                sort_keys=True,
                indent=2,
            )
            + "\n",
        )
        if not result["budget_exhausted"]:
            for stale in (out_dir / f"{week}.partial.json", out_dir / f"{week}.partial.md"):
                if stale.resolve() != config_resolved:
                    stale.unlink(missing_ok=True)
    print(f"{week} {result['status']} regressions={len(result['regressions'])}")
    if result["budget_exhausted"]:
        return 4
    if result["pending_approvals"]:
        return 3
    return 5 if result["regressions"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="geo-seo-cron-run", allow_abbrev=False)
    parser.add_argument(
        "--config", required=True, type=Path, help="local weekly input JSON"
    )
    parser.add_argument(
        "--out-dir", required=True, type=Path, help="local history for one monitor"
    )
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=None,
        help="optional invocation-time USD spend cap (fail-closed ceiling)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run audit and evaluate budget/regression gates without writing output files",
    )
    args = parser.parse_args(argv)
    try:
        return execute(
            args.config,
            args.out_dir,
            max_budget_usd=args.max_budget_usd,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError, RecursionError) as exc:
        print(f"aeo-cron-run: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, (ValueError, RecursionError)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
