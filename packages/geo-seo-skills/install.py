"""Install the six skills into an existing project without replacing user files."""

import argparse
import os
import tempfile
from pathlib import Path

from validate_skills import ROOT, SKILLS, is_linked, validate

LOCATIONS = {
    "claude": ".claude/skills",
    "grok": ".grok/skills",
    "codex": ".agents/skills",
    "antigravity": ".agents/skills",
    "cursor": ".cursor/skills",
}
PROJECT_MARKERS = (
    ".git",
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    ".claude",
    ".grok",
    ".agents",
    ".cursor",
)


def _stage_file(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            staged.unlink(missing_ok=True)
            raise
    return staged


def _publish_all(files, created_dirs):
    """Stage all replacements and rollback snapshots first, commit atomically, restore on failure."""
    staged = {}
    rollbacks = {}
    committed = []
    try:
        for path, data in files.items():
            staged[path] = _stage_file(path, data)
            if path.is_file():
                rollbacks[path] = _stage_file(path, path.read_bytes())
        for path, temp in staged.items():
            os.replace(temp, path)
            committed.append(path)
    except BaseException:
        for path in reversed(committed):
            if path in rollbacks:
                os.replace(rollbacks[path], path)
            else:
                path.unlink(missing_ok=True)
        for temp in (*staged.values(), *rollbacks.values()):
            temp.unlink(missing_ok=True)
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
    finally:
        for temp in (*staged.values(), *rollbacks.values()):
            temp.unlink(missing_ok=True)


def install(client, project, *, force=False, upgrade=False, root=ROOT):
    root = Path(root).resolve(strict=True)
    project = Path(project).resolve(strict=True)
    if not project.is_dir() or project == root or root in project.parents:
        raise ValueError("Choose an existing project outside the release folder.")
    if not force and not any((project / marker).exists() for marker in PROJECT_MARKERS):
        raise ValueError(
            f"{project} does not look like a project root "
            "(no .git, package.json, pyproject.toml, or client config directory found; "
            "pass --force to install anyway)."
        )
    dest = project / LOCATIONS[client]
    pending = []
    for name in SKILLS:
        target = dest / name / "SKILL.md"
        backup_path = target.with_name("SKILL.md.bak")
        for path in (dest.parent, dest, target.parent, target, backup_path):
            if is_linked(path):
                raise ValueError(f"Refusing a linked destination: {path}")
        data = (root / "skills" / name / "SKILL.md").read_bytes()
        if target.parent.exists():
            if not target.parent.is_dir():
                raise ValueError(f"Destination path is not a directory: {target.parent}")
            if target.is_file() and target.read_bytes() == data:
                continue
            if not upgrade:
                raise ValueError(
                    f"Existing skill differs or is incomplete: {name}. "
                    f"Delete {target.parent} to reinstall, or pass --upgrade to replace it (a .bak copy is kept)."
                )
            pending.append((target, data, target.is_file()))
        else:
            pending.append((target, data, False))
    if not pending:
        return dest
    created_dirs = []
    files = {}
    for target, data, needs_backup in pending:
        for folder in (dest.parent, dest, target.parent):
            if not folder.exists():
                folder.mkdir()
                created_dirs.append(folder)
        if needs_backup:
            files[target.with_name("SKILL.md.bak")] = target.read_bytes()
        files[target] = data
    _publish_all(files, created_dirs)
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", choices=LOCATIONS)
    parser.add_argument("project", type=Path)
    parser.add_argument(
        "--force",
        action="store_true",
        help="Install even when the target directory has no project markers",
    )
    parser.add_argument(
        "--upgrade",
        action="store_true",
        help="Replace differing installed skills after writing a SKILL.md.bak backup",
    )
    args = parser.parse_args()
    issues = validate(strict=False)
    if issues:
        parser.error("\n".join(issues))
    try:
        destination = install(
            args.client, args.project, force=args.force, upgrade=args.upgrade
        )
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Verified all six skills in {destination.resolve()}")
    print("Next: open a fresh session in your project and confirm all six aeo-* skills appear.")


if __name__ == "__main__":
    main()
