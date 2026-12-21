#!/usr/bin/env python3
"""Stage and CI-verify all 12 geo-seo-kit Agent Skills in `./skills/` for Codex CLI.

Codex CLI 0.177.4 `.codex-plugin/plugin.json` uses a single relative directory
string (`"skills": "./skills/"`) rather than Claude Code's multi-root array
(`["./packages/geo-seo-skills/skills", "./packages/geo-seo-site-verify/skills"]`).

In production `geo-seo-kit`, `./skills/` is a COMMITTED, CI-CHECKED mirror directory
so Codex marketplace installs work directly from Git with zero build step:
- `python scripts/stage_codex_skills.py` (zero-arg default: `repo_root = Path(__file__).parent.parent`,
  `dest_dir = repo_root / "skills"`) atomically populates/updates `./skills/` via a sibling
  staging directory + SHA-256 verification before swap.
- `python scripts/stage_codex_skills.py --check` (zero-arg default) verifies byte-for-byte
  parity in CI (exiting 0 when in sync, 1 on any missing, extra, or drifted file).
- Optional positional overrides `<repo_root>` and `<dest_dir>` are also supported.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

DEFAULT_SKILL_ROOTS = (
    "packages/geo-seo-skills/skills",
    "packages/geo-seo-site-verify/skills",
)

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_FIELD_RE = re.compile(r"^([a-zA-Z0-9_-]+)\s*:\s*(.+?)\s*$", re.MULTILINE)


def default_repo_root() -> Path:
    """Return the default repository root (parent directory of `scripts/`)."""
    return Path(__file__).resolve().parent.parent


def _parse_skill_frontmatter(skill_md: Path) -> dict[str, str]:
    text = skill_md.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError(f"{skill_md} is missing YAML frontmatter")
    fields = {k.strip(): v.strip().strip("\"'") for k, v in _FIELD_RE.findall(m.group(1))}
    if not fields.get("name") or not fields.get("description"):
        raise ValueError(f"{skill_md} frontmatter must define both 'name' and 'description'")
    return fields


def _collect_source_skills(
    repo_root: Path,
    skill_roots: tuple[str, ...] = DEFAULT_SKILL_ROOTS,
) -> tuple[list[tuple[str, str, Path, dict[str, str]]], dict[str, int]]:
    repo_root = repo_root.resolve()
    entries: list[tuple[str, str, Path, dict[str, str]]] = []
    seen_names: dict[str, str] = {}
    counts_by_root: dict[str, int] = {}

    for rel_root in skill_roots:
        src_root = repo_root / rel_root
        if not src_root.is_dir():
            raise FileNotFoundError(f"Skill root not found: {src_root}")
        count = 0
        for child in sorted(src_root.iterdir()):
            if not child.is_dir():
                continue
            skill_md = child / "SKILL.md"
            if not skill_md.is_file():
                continue
            meta = _parse_skill_frontmatter(skill_md)
            skill_dir_name = child.name
            if skill_dir_name in seen_names:
                raise ValueError(
                    f"Skill name collision for '{skill_dir_name}': "
                    f"{seen_names[skill_dir_name]} vs {rel_root}"
                )
            seen_names[skill_dir_name] = rel_root
            entries.append((skill_dir_name, rel_root, child, meta))
            count += 1
        counts_by_root[rel_root] = count
    return entries, counts_by_root


def _tree_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def _find_leftover_dirs(resolved_dest: Path) -> tuple[list[Path], list[Path]]:
    """Return `(backup_dirs, staging_dirs)` left beside `resolved_dest` by interrupted runs."""
    parent = resolved_dest.parent
    if not parent.is_dir():
        return [], []
    backup_prefix = f".{resolved_dest.name}.backup."
    staging_prefix = f".{resolved_dest.name}.staging."
    backups = sorted(p for p in parent.iterdir() if p.is_dir() and p.name.startswith(backup_prefix))
    stagings = sorted(p for p in parent.iterdir() if p.is_dir() and p.name.startswith(staging_prefix))
    return backups, stagings


def stage_skills(
    repo_root: Path | None = None,
    dest_dir: Path | None = None,
    skill_roots: tuple[str, ...] = DEFAULT_SKILL_ROOTS,
) -> dict[str, Any]:
    """Atomically stage all skills into `dest_dir` via a verified sibling temp directory.

    Any copy or SHA-256 verification failure removes ONLY the temporary staging directory
    and leaves an existing `dest_dir` (or any prior crash backup) 100% untouched.
    If a prior run terminated abruptly between the two renames (`dest_dir` absent while
    `.skills.backup.*` / `.skills.staging.*` exist), builds the fresh verified staging dir,
    swaps it into `dest_dir`, and prunes all leftover `.skills.backup.*` / `.skills.staging.*` dirs.
    """
    resolved_repo = (repo_root if repo_root is not None else default_repo_root()).resolve()
    resolved_dest = (dest_dir if dest_dir is not None else (resolved_repo / "skills")).resolve()
    entries, counts_by_root = _collect_source_skills(resolved_repo, skill_roots=skill_roots)

    # Pre-compute expected source tree SHA-256 digests before touching the filesystem.
    expected_hashes: dict[str, str] = {}
    for skill_dir_name, _rel_root, child, _meta in entries:
        for rel_file, digest in _tree_hashes(child).items():
            expected_hashes[f"{skill_dir_name}/{rel_file}"] = digest

    resolved_dest.parent.mkdir(parents=True, exist_ok=True)
    prior_backups, prior_stagings = _find_leftover_dirs(resolved_dest)
    recovered_from_interrupted_swap = (not resolved_dest.exists()) and bool(prior_backups or prior_stagings)

    token = f"{os.getpid()}.{uuid.uuid4().hex[:8]}"
    staging_dir = resolved_dest.parent / f".{resolved_dest.name}.staging.{token}"
    backup_dir = resolved_dest.parent / f".{resolved_dest.name}.backup.{token}"

    staging_dir.mkdir(parents=False, exist_ok=False)
    staged: list[dict[str, str]] = []
    swapped = False
    moved_existing_to_backup = False

    try:
        # 1. Populate fresh sibling staging directory first (existing dest_dir untouched).
        for skill_dir_name, rel_root, child, meta in entries:
            target = staging_dir / skill_dir_name
            shutil.copytree(
                child,
                target,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                copy_function=shutil.copy2,
            )
            staged.append(
                {
                    "dir": skill_dir_name,
                    "name": meta["name"],
                    "source_root": rel_root,
                    "staged_skill_md": str(resolved_dest / skill_dir_name / "SKILL.md"),
                }
            )

        # 2. Verify all SKILL.md files exist and full staging tree SHA-256 matches BEFORE swap.
        for skill_dir_name, _rel_root, _child, _meta in entries:
            staged_md = staging_dir / skill_dir_name / "SKILL.md"
            if not staged_md.is_file():
                raise RuntimeError(f"Missing staged SKILL.md prior to swap: {staged_md}")
        actual_staging_hashes = _tree_hashes(staging_dir)
        if actual_staging_hashes != expected_hashes:
            raise RuntimeError("Staging directory SHA-256 verification failed prior to swap")

        # 3. Atomic swap: move existing dest_dir -> backup, rename staging -> dest_dir.
        if resolved_dest.exists():
            resolved_dest.rename(backup_dir)
            moved_existing_to_backup = True
        try:
            staging_dir.rename(resolved_dest)
            swapped = True
        except Exception:
            if moved_existing_to_backup and backup_dir.exists() and not resolved_dest.exists():
                backup_dir.rename(resolved_dest)
                moved_existing_to_backup = False
            raise
    finally:
        if not swapped and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    # 4. Remove current backup AND prune any leftover crash backups/stagings ONLY after new mirror is live.
    if moved_existing_to_backup and backup_dir.exists():
        shutil.rmtree(backup_dir)

    pruned_leftovers: list[str] = []
    for stale_dir in [*prior_backups, *prior_stagings]:
        if stale_dir.exists():
            shutil.rmtree(stale_dir)
            pruned_leftovers.append(stale_dir.name)

    return {
        "mode": "stage",
        "dest_dir": str(resolved_dest),
        "total_skills": len(staged),
        "counts_by_root": counts_by_root,
        "skills": staged,
        "atomic_swap": True,
        "verified_files": len(expected_hashes),
        "recovered_from_interrupted_swap": recovered_from_interrupted_swap,
        "pruned_leftover_dirs": pruned_leftovers,
    }


def check_staged_skills(
    repo_root: Path | None = None,
    dest_dir: Path | None = None,
    skill_roots: tuple[str, ...] = DEFAULT_SKILL_ROOTS,
) -> dict[str, Any]:
    """Verify byte-for-byte sync between canonical skill roots and committed `./skills/` mirror."""
    resolved_repo = (repo_root if repo_root is not None else default_repo_root()).resolve()
    resolved_dest = (dest_dir if dest_dir is not None else (resolved_repo / "skills")).resolve()
    entries, counts_by_root = _collect_source_skills(resolved_repo, skill_roots=skill_roots)

    expected_hashes: dict[str, str] = {}
    for skill_dir_name, _rel_root, child, _meta in entries:
        for rel_file, digest in _tree_hashes(child).items():
            expected_hashes[f"{skill_dir_name}/{rel_file}"] = digest

    prior_backups, prior_stagings = _find_leftover_dirs(resolved_dest)
    interrupted_swap = (not resolved_dest.is_dir()) and bool(prior_backups)
    actual_hashes = _tree_hashes(resolved_dest) if resolved_dest.is_dir() else {}

    missing = sorted(k for k in expected_hashes if k not in actual_hashes)
    extra = sorted(k for k in actual_hashes if k not in expected_hashes)
    drifted = sorted(k for k in expected_hashes if k in actual_hashes and expected_hashes[k] != actual_hashes[k])

    result: dict[str, Any] = {
        "mode": "check",
        "ok": resolved_dest.is_dir() and not missing and not extra and not drifted,
        "dest_dir": str(resolved_dest),
        "expected_skills": len(entries),
        "counts_by_root": counts_by_root,
        "expected_files": len(expected_hashes),
        "actual_files": len(actual_hashes),
        "missing_files": missing,
        "extra_files": extra,
        "drifted_files": drifted,
        "interrupted_mirror_swap": interrupted_swap,
        "leftover_backups": [p.name for p in prior_backups],
        "leftover_stagings": [p.name for p in prior_stagings],
    }
    if interrupted_swap:
        result["error"] = (
            "interrupted_mirror_swap: skills/ missing while backup exists; "
            "run python scripts/stage_codex_skills.py to recover"
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage or CI-check all geo-seo-kit skills in committed ./skills/ for Codex."
    )
    parser.add_argument("--check", action="store_true", help="Verify ./skills/ matches canonical roots without writing.")
    parser.add_argument(
        "repo_root",
        nargs="?",
        type=Path,
        default=None,
        help="Path to geo-seo-kit repository root (defaults to parent of scripts/).",
    )
    parser.add_argument(
        "dest_dir",
        nargs="?",
        type=Path,
        default=None,
        help="Destination ./skills/ directory to stage or check (defaults to <repo_root>/skills).",
    )
    args = parser.parse_args(argv)

    repo_root = (args.repo_root if args.repo_root is not None else default_repo_root()).resolve()
    dest_dir = (args.dest_dir if args.dest_dir is not None else (repo_root / "skills")).resolve()

    if args.check:
        result = check_staged_skills(repo_root, dest_dir)
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
        if result.get("error"):
            sys.stderr.write(f"[stage_codex_skills ERROR] {result['error']}\n")
        return 0 if result["ok"] else 1

    result = stage_skills(repo_root, dest_dir)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
