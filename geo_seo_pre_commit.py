#!/usr/bin/env python3
"""Host-agnostic Git pre-commit guard for HTML/TSX/MDX/Astro/Vue & web-config SEO/AEO regressions.

Installable directly from repo root by `pre-commit` (`language: python`, zero third-party deps)
via `pyproject.toml` (`geo-seo-pre-commit = "geo_seo_pre_commit:main"`), and also runnable
directly from a repository checkout via `python scripts/pre-commit-geo-seo.py`.

Modes:
- Positional filenames (passed by `pre-commit` when `pass_filenames: true`, or CLI arguments):
  inspects the specified target files on disk (unless `--staged` is also passed, in which case
  staged Git blobs are inspected and filtered to those paths).
- `--staged` (or when NO positional filenames are supplied): inspects ONLY staged Git index
  blobs (`git diff --cached --name-only --diff-filter=ACMR -z` + `git show :<path>`).

Flags:
- `--strict`: blocks on high-severity findings (`accidental_noindex`, `invalid_jsonld`),
  medium-severity findings (`missing_canonical`), AND oversized files (> 512 KiB; implies
  `--fail-on-oversized`).
- `--fail-on-oversized`: blocks when a target file exceeds the 512 KiB scan limit.
- `--json`: emit machine-readable JSON report to stdout.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from _geo_seo_pre_commit_hooks.geo_seo_guard import (
        _MAX_READ_BYTES,
        inspect_markup,
        is_target_path,
    )
except ImportError:
    _HOOKS_DIR = Path(__file__).resolve().parent / "hooks"
    if str(_HOOKS_DIR) not in sys.path:
        sys.path.insert(0, str(_HOOKS_DIR))
    from geo_seo_guard import _MAX_READ_BYTES, inspect_markup, is_target_path  # noqa: E402


_KNOWN_FLAGS = frozenset({"--staged", "--strict", "--fail-on-oversized", "--json", "-h", "--help"})


def _strip_leading_dot_slash(posix_path: str) -> str:
    """Strip only repeated leading `./` segments; NEVER strip leading `.` from dotfiles like `.well-known/x.html`."""
    offset = 0
    while posix_path.startswith("./", offset):
        offset += 2
    return posix_path[offset:]


def _preprocess_argv(argv: list[str]) -> list[str]:
    """Place leading-dash target filenames (e.g. `-x.html`) after `--` so argparse never exits 2."""
    opts: list[str] = []
    files: list[str] = []
    idx = 0
    n = len(argv)
    while idx < n:
        tok = argv[idx]
        if tok == "--":
            files.extend(argv[idx + 1 :])
            break
        if tok in _KNOWN_FLAGS:
            opts.append(tok)
        elif tok == "--repo":
            opts.append(tok)
            if idx + 1 < n:
                idx += 1
                opts.append(argv[idx])
        elif tok.startswith("--repo="):
            opts.append(tok)
        elif tok.startswith("-"):
            if is_target_path(tok) or Path(tok).exists():
                files.append(tok)
            else:
                opts.append(tok)
        else:
            files.append(tok)
        idx += 1
    if files:
        return [*opts, "--", *files]
    return opts


def _git_staged_paths(repo_dir: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z", "--"],
        capture_output=True,
        check=True,
    )
    raw = proc.stdout
    if not raw:
        return []
    return [chunk.decode("utf-8", errors="surrogateescape") for chunk in raw.split(b"\x00") if chunk]


def _git_show_staged(repo_dir: Path, rel_path: str) -> tuple[bytes, int, bool]:
    """Return (scanned_bytes, total_size_bytes, is_oversized) for a staged Git blob (safe for leading `-` & dotfiles)."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "show", f":0:{rel_path}", "--"],
        capture_output=True,
        check=True,
    )
    raw = proc.stdout
    total_size = len(raw)
    is_oversized = total_size > _MAX_READ_BYTES
    return (raw[:_MAX_READ_BYTES] if is_oversized else raw), total_size, is_oversized


def _inspect_bytes_record(
    display_path: str,
    path_obj: Path,
    blob: bytes,
    total_size: int,
    is_oversized: bool,
    *,
    strict: bool,
    fail_on_oversized: bool,
    oversized_files: list[dict[str, Any]],
    violations: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    block_oversized = fail_on_oversized or strict
    if is_oversized:
        oversized_record: dict[str, Any] = {
            "path": display_path,
            "code": "oversized_staged_file",
            "severity": "high" if block_oversized else "warning",
            "size_bytes": total_size,
            "limit_bytes": _MAX_READ_BYTES,
            "status": "blocked_oversized" if block_oversized else "truncated_with_warning",
            "message": (
                f"File '{display_path}' is {total_size} bytes (> {_MAX_READ_BYTES} bytes / 512 KiB limit); "
                "only the first 512 KiB was scanned (pass --strict or --fail-on-oversized to block)."
            ),
        }
        oversized_files.append(oversized_record)
        if block_oversized:
            violations.append(oversized_record)
        else:
            warnings.append(oversized_record)

    text = blob.decode("utf-8", errors="replace")
    findings = inspect_markup(text, path_obj.suffix.lower(), filename=path_obj.name)
    for item in findings:
        record = {"path": display_path, **item}
        if item["severity"] == "high" or (strict and item["severity"] == "medium"):
            violations.append(record)
        else:
            warnings.append(record)


def _normalize_filter_set(repo_dir: Path, filter_paths: list[str] | None) -> set[str] | None:
    if not filter_paths:
        return None
    repo_resolved = repo_dir.resolve()
    normalized: set[str] = set()
    for raw in filter_paths:
        p = Path(raw)
        if p.is_absolute():
            try:
                rel = p.resolve().relative_to(repo_resolved).as_posix()
            except ValueError:
                rel = p.as_posix()
        else:
            rel = _strip_leading_dot_slash(p.as_posix())
        normalized.add(rel)
    return normalized


def check_staged_repo(
    repo_dir: Path,
    *,
    strict: bool = False,
    fail_on_oversized: bool = False,
    filter_paths: list[str] | None = None,
) -> dict[str, Any]:
    staged = _git_staged_paths(repo_dir)
    filter_set = _normalize_filter_set(repo_dir, filter_paths)
    checked_files: list[str] = []
    oversized_files: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for rel_path in staged:
        if filter_set is not None and rel_path not in filter_set:
            continue
        p = Path(rel_path)
        if not is_target_path(p):
            continue
        checked_files.append(rel_path)
        blob, total_size, is_oversized = _git_show_staged(repo_dir, rel_path)
        _inspect_bytes_record(
            rel_path,
            p,
            blob,
            total_size,
            is_oversized,
            strict=strict,
            fail_on_oversized=fail_on_oversized,
            oversized_files=oversized_files,
            violations=violations,
            warnings=warnings,
        )

    return {
        "ok": len(violations) == 0,
        "mode": "staged",
        "checked_files": checked_files,
        "oversized_files": oversized_files,
        "violations": violations,
        "warnings": warnings,
    }


def check_files(
    filenames: list[str],
    *,
    repo_dir: Path | None = None,
    strict: bool = False,
    fail_on_oversized: bool = False,
) -> dict[str, Any]:
    base_dir = repo_dir if repo_dir is not None else Path.cwd()
    checked_files: list[str] = []
    oversized_files: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for raw_name in filenames:
        p = Path(raw_name)
        resolved = p if p.is_absolute() else (base_dir / p)
        if not is_target_path(resolved):
            continue
        if not resolved.is_file() or resolved.is_symlink():
            continue
        display_path = _strip_leading_dot_slash(p.as_posix())
        checked_files.append(display_path)
        with resolved.open("rb") as stream:
            raw = stream.read(_MAX_READ_BYTES + 1)
        is_oversized = len(raw) > _MAX_READ_BYTES
        total_size = resolved.stat().st_size if is_oversized else len(raw)
        blob = raw[:_MAX_READ_BYTES]
        _inspect_bytes_record(
            display_path,
            resolved,
            blob,
            total_size,
            is_oversized,
            strict=strict,
            fail_on_oversized=fail_on_oversized,
            oversized_files=oversized_files,
            violations=violations,
            warnings=warnings,
        )

    return {
        "ok": len(violations) == 0,
        "mode": "files",
        "checked_files": checked_files,
        "oversized_files": oversized_files,
        "violations": violations,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect staged Git blobs or passed HTML/TSX/web-config files for GEO/SEO regressions."
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Optional filenames passed by pre-commit (defaults to inspecting staged Git blobs when omitted).",
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Path to Git repository root.")
    parser.add_argument(
        "--staged",
        action="store_true",
        help="Inspect staged Git index blobs via git diff --cached --diff-filter=ACMR -z (default when no filenames).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Strict mode: block on medium-severity findings (missing_canonical) and oversized files (> 512 KiB).",
    )
    parser.add_argument(
        "--fail-on-oversized",
        action="store_true",
        help="Block commits when a file exceeds the 512 KiB scan limit.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report to stdout.")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(_preprocess_argv(raw_argv))

    if args.staged or not args.filenames:
        result = check_staged_repo(
            args.repo,
            strict=args.strict,
            fail_on_oversized=args.fail_on_oversized,
            filter_paths=args.filenames or None,
        )
    else:
        result = check_files(
            args.filenames,
            repo_dir=args.repo,
            strict=args.strict,
            fail_on_oversized=args.fail_on_oversized,
        )

    if args.as_json:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
    else:
        for w in result["warnings"]:
            sys.stderr.write(f"[geo-seo pre-commit WARN] {w['path']}: {w['code']} - {w['message']}\n")
        for v in result["violations"]:
            sys.stderr.write(f"[geo-seo pre-commit BLOCK] {v['path']}: {v['code']} - {v['message']}\n")
        if not result["ok"]:
            sys.stderr.write(
                f"[geo-seo pre-commit] Blocked commit: {len(result['violations'])} blocking finding(s) "
                f"across {len(result['checked_files'])} checked file(s).\n"
            )

    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
