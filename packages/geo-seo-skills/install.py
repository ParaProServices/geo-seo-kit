"""Install the skill pack into an existing project without replacing user files."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

if __package__:
    from .validate_skills import ROOT, SKILLS, is_linked, validate
else:
    from validate_skills import ROOT, SKILLS, is_linked, validate

LOCATIONS = {
    "claude": ".claude/skills",
    "grok": ".grok/skills",
    "codex": ".agents/skills",
    "antigravity": ".agents/skills",
    "cursor": ".agents/skills",
    "kimi": ".kimi-code/skills",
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
    ".kimi-code",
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
    if os.name != "nt":
        os.chmod(staged, 0o644)
    return staged


def _cleanup_dirs(created_dirs):
    for directory in reversed(created_dirs):
        try:
            directory.rmdir()
        except OSError:
            pass


def _publish_all(files, created_dirs):
    """Stage all replacements and rollback snapshots first, commit atomically, restore on failure."""
    staged = {}
    rollbacks = {}
    committed = []
    retained_rollbacks = set()
    try:
        for path, data in files.items():
            staged[path] = _stage_file(path, data)
            if path.is_file():
                rollbacks[path] = _stage_file(path, path.read_bytes())
        for path, temp in staged.items():
            os.replace(temp, path)
            committed.append(path)
    except BaseException as exc:
        rollback_errors = []
        for path in reversed(committed):
            try:
                if path in rollbacks:
                    os.replace(rollbacks[path], path)
                else:
                    path.unlink(missing_ok=True)
            except OSError as rb_exc:
                if path in rollbacks:
                    retained_rollbacks.add(rollbacks[path])
                    rollback_errors.append(
                        f"{path} (restore failed: {rb_exc}; backup preserved at {rollbacks[path]})"
                    )
                else:
                    rollback_errors.append(
                        f"{path} (cleanup failed: {rb_exc}; manual removal required)"
                    )
        for temp in (*staged.values(), *rollbacks.values()):
            if temp in retained_rollbacks:
                continue
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        _cleanup_dirs(created_dirs)
        if rollback_errors:
            raise OSError(
                f"Skill installation failed ({exc}); rollback incomplete — "
                f"manual recovery required for: {'; '.join(rollback_errors)}"
            ) from exc
        raise
    finally:
        for temp in (*staged.values(), *rollbacks.values()):
            if temp in retained_rollbacks:
                continue
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def install(client, project, *, force=False, upgrade=False, root=ROOT):
    if client not in LOCATIONS:
        raise ValueError(f"Unsupported client: {client}")
    root_path = Path(root)
    if is_linked(root_path):
        raise ValueError(f"Refusing a linked source root: {root_path}")
    root = root_path.resolve(strict=True)
    project = Path(project).resolve(strict=True)
    if not project.is_dir() or project == root or root in project.parents:
        raise ValueError("Choose an existing project outside the release folder.")
    if not force and not any((project / marker).exists() for marker in PROJECT_MARKERS):
        raise ValueError(
            f"{project} does not look like a project root "
            "(no .git, package.json, pyproject.toml, or client config directory found; "
            "pass --force to install anyway)."
        )
    skills_root = root / "skills"
    if is_linked(skills_root) or not skills_root.is_dir():
        raise ValueError(f"Refusing invalid or linked source directory: {skills_root}")
    dest = project / LOCATIONS[client]
    for container in (dest.parent, dest):
        if is_linked(container):
            raise ValueError(f"Refusing a linked destination: {container}")
        if container.exists() and not container.is_dir():
            raise ValueError(f"Destination path is not a directory: {container}")
    pending = []
    for name in SKILLS:
        src_dir = skills_root / name
        src_file = src_dir / "SKILL.md"
        if is_linked(src_dir) or is_linked(src_file) or not src_file.is_file():
            raise ValueError(f"Refusing invalid or linked source skill: {src_file}")
        target = dest / name / "SKILL.md"
        backup_path = target.with_name("SKILL.md.bak")
        for path in (target.parent, target, backup_path):
            if is_linked(path):
                raise ValueError(f"Refusing a linked destination: {path}")
        data = src_file.read_bytes()
        if target.parent.exists():
            if not target.parent.is_dir():
                raise ValueError(f"Destination path is not a directory: {target.parent}")
            if target.exists() and not target.is_file():
                raise ValueError(f"Destination path is not a regular file: {target}")
            if backup_path.exists() and not backup_path.is_file():
                raise ValueError(f"Backup path is not a regular file: {backup_path}")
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
    try:
        for target, data, needs_backup in pending:
            for folder in (dest.parent, dest, target.parent):
                if not folder.exists():
                    folder.mkdir()
                    created_dirs.append(folder)
            if needs_backup:
                files[target.with_name("SKILL.md.bak")] = target.read_bytes()
            files[target] = data
    except BaseException:
        _cleanup_dirs(created_dirs)
        raise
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
        print("\n".join(issues), file=sys.stderr)
        sys.exit(1)
    try:
        destination = install(
            args.client, args.project, force=args.force, upgrade=args.upgrade
        )
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    print(f"Verified all {len(SKILLS)} skills in {destination.resolve()}")
    print("Open a fresh session in your project and confirm the installed skills appear.")


if __name__ == "__main__":
    main()
