#!/usr/bin/env python3
"""Mirror the kit modules that geo-seo-site-verify also ships.

The two packages install separately and site-verify has no dependencies, so both carry the same
file. ``python scripts/sync_shared_modules.py`` copies the kit files. ``--check`` changes nothing
and exits 1 when a copy is missing or differs.
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("packages/geo-seo-kit/src/parapro_aeo")
MIRROR = Path("packages/geo-seo-site-verify/parapro_aeo_site_verify")
MODULES = ("crawlers.py", "ai_preferences.py")


def drifted(root):
    """Name each mirrored module that is missing or differs, ignoring checkout line endings."""

    def content(path):
        return path.read_bytes().replace(b"\r\n", b"\n") if path.is_file() else None

    return [
        name
        for name in MODULES
        if content(root / SOURCE / name) is None
        or content(root / SOURCE / name) != content(root / MIRROR / name)
    ]


def main(argv, root=ROOT):
    if argv not in ([], ["--check"]):
        print("usage: sync_shared_modules.py [--check]", file=sys.stderr)
        return 2
    stale = drifted(root)
    if argv:
        for name in stale:
            print(f"{MIRROR.as_posix()}/{name} differs from {SOURCE.as_posix()}/{name}")
        return int(bool(stale))
    for name in stale:
        (root / MIRROR / name).write_bytes((root / SOURCE / name).read_bytes())
        print(f"copied {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
