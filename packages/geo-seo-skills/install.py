"""Install or remove the skill pack in an existing project."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

if __package__:
    from .validate_skills import ROOT, SKILLS, is_linked, validate
else:
    if __name__ == "__main__":
        sys.dont_write_bytecode = True  # A source-tree preview must also leave the pack untouched.
    from validate_skills import ROOT, SKILLS, is_linked, validate

LOCATIONS = {
    "claude": ".claude/skills",
    "grok": ".grok/skills",
    "codex": ".agents/skills",
    "antigravity": ".agents/skills",
    "cursor": ".agents/skills",
    "kimi": ".kimi-code/skills",
    "copilot": ".github/skills",
    "windsurf": ".windsurf/skills",
    "gemini": ".gemini/skills",
    "opencode": ".opencode/skills",
    "kiro": ".kiro/skills",
    "hermes": ".hermes/skills",
}
PROJECT_MARKERS = (
    ".git",
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    ".cursor",
    *(Path(location).parts[0] for location in sorted(set(LOCATIONS.values()))),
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


def _publish_all(files, created_dirs, *, uninstall=False):
    """Stage all replacements and rollback snapshots before modifying any skill."""
    staged = {}
    rollbacks = {}
    committed = []
    retained_rollbacks = set()
    try:
        for path, data in files.items():
            if uninstall:
                if path.read_bytes() != data:
                    raise ValueError(f"Refusing to remove a modified skill: {path}")
                rollbacks[path] = _stage_file(path, data)
                continue
            staged[path] = _stage_file(path, data)
            if path.is_file():
                rollbacks[path] = _stage_file(path, path.read_bytes())
        for path in files:
            if uninstall:
                path.unlink()
            else:
                os.replace(staged[path], path)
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
            action = "removal" if uninstall else "installation"
            raise OSError(
                f"Skill {action} failed ({exc}); rollback incomplete — "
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


def _plan_skill(skills_root, dest, name, *, upgrade, uninstall):
    src_file = skills_root / name / "SKILL.md"
    if is_linked(src_file.parent) or is_linked(src_file) or not src_file.is_file():
        raise ValueError(f"Refusing invalid or linked source skill: {src_file}")
    target = dest / name / "SKILL.md"
    backup = target.with_name("SKILL.md.bak")
    for path in (target.parent, target, backup):
        if is_linked(path):
            raise ValueError(f"Refusing a linked destination: {path}")
    if target.parent.exists() and not target.parent.is_dir():
        raise ValueError(f"Destination path is not a directory: {target.parent}")
    for path in (target, backup):
        if path.exists() and not path.is_file():
            raise ValueError(f"Destination path is not a regular file: {path}")

    data = src_file.read_bytes()
    exists = target.is_file()
    identical = exists and target.read_bytes() == data
    if uninstall:
        if not exists:
            return None
        if not identical:
            raise ValueError(f"Refusing to remove a modified skill: {target}")
    elif identical:
        return None
    elif target.parent.exists() and not upgrade:
        raise ValueError(
            f"Existing skill differs or is incomplete: {name}. "
            "Pass --upgrade to replace it (a .bak copy is kept)."
        )
    return target, data, exists and not uninstall


def _check_no_linked_ancestors(path, label):
    abs_path = Path(os.path.abspath(os.fspath(path)))
    parts = abs_path.parts
    if not parts:
        return
    cur = Path(parts[0])
    for part in parts[1:]:
        cur = cur / part
        if is_linked(cur):
            raise ValueError(f"Refusing a linked {label}: {cur}")


def install(client, project, *, force=False, upgrade=False, dry_run=False, uninstall=False, skill=None, root=ROOT):
    if client not in LOCATIONS:
        raise ValueError(f"Unsupported client: {client}")
    if skill is not None and skill not in SKILLS:
        raise ValueError(f"Unknown skill: {skill}")
    if upgrade and uninstall:
        raise ValueError("--upgrade and --uninstall are mutually exclusive")
    root_path = Path(root)
    _check_no_linked_ancestors(root_path, "source root")
    root = root_path.resolve(strict=True)
    _check_no_linked_ancestors(Path(project), "project root")
    project = Path(project).resolve(strict=True)
    if not project.is_dir() or project == root or root in project.parents:
        raise ValueError("Choose an existing project outside the release folder.")
    if not force and not any((project / marker).exists() for marker in PROJECT_MARKERS):
        raise ValueError(
            f"{project} does not look like a project root "
            "(no .git, package.json, pyproject.toml, or client config directory found; "
            "pass --force to proceed anyway)."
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
    for name in (skill,) if skill else SKILLS:
        change = _plan_skill(skills_root, dest, name, upgrade=upgrade, uninstall=uninstall)
        if change:
            pending.append(change)
    if dry_run:
        print(f"Dry run: {len(pending)} change(s) in {dest}")
        for target, _, needs_backup in pending:
            action = "remove" if uninstall else "upgrade with backup" if needs_backup else "install"
            print(f"Would {action}: {target}")
        return dest
    if not pending:
        return dest
    if uninstall:
        removals = {target: data for target, data, _ in pending}
        _publish_all(removals, [], uninstall=True)
        _cleanup_dirs([target.parent for target in removals])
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
    parser.add_argument("--skill", choices=SKILLS, help="Limit the operation to one named skill")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing files")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Proceed even when the target directory has no project markers",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove matching SKILL.md files, preserving backups and other files",
    )
    mode.add_argument(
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
            args.client, args.project, force=args.force, upgrade=args.upgrade,
            dry_run=args.dry_run, uninstall=args.uninstall, skill=args.skill,
        )
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    if not args.dry_run:
        selected = args.skill or f"all {len(SKILLS)} skills"
        action = "Verified removal of" if args.uninstall else "Verified"
        print(f"{action} {selected} in {destination}")


if __name__ == "__main__":
    main()
