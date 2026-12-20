#!/usr/bin/env python3
"""Freeze deterministic v1.1.0 contract golden outputs without modifying v0.7.0 baselines.

Writes:
  tests/golden/v110_contract_manifest.json
  tests/golden/v110_contract.sha256
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import tomllib

REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = REPO_ROOT / "packages/geo-seo-site-verify"
V070_SHA = "7a45d4091b1713272ab200bb1d2f7addc54c252747611c251528d12991c72a89"


def _load_v070_runner(stage_dir: Path):
    config = tomllib.loads((SITE_DIR / "pyproject.toml").read_text("utf-8"))["tool"][
        "setuptools"
    ]
    for package, rel in config["package-dir"].items():
        shutil.copytree(SITE_DIR / rel, stage_dir / package)
    for path in (
        REPO_ROOT / "scripts",
        SITE_DIR,
        stage_dir,
        REPO_ROOT / "packages/geo-seo-kit/src",
        REPO_ROOT / "packages/geo-seo-mcp/src",
    ):
        s = str(path)
        if s not in sys.path:
            sys.path.insert(0, s)
    import freeze_v070_goldens as runner

    return runner


def build_v110_manifest() -> dict:
    with tempfile.TemporaryDirectory(prefix="v110-golden-stage-") as tmp:
        runner = _load_v070_runner(Path(tmp))
        kit = runner._capture_kit_goldens()
        mcp = runner._capture_mcp_goldens()
        site_verify = runner._capture_site_verify_goldens()
    return {
        "schema_version": "v1.1.0",
        "baseline_v070_sha256": V070_SHA,
        "kit": kit,
        "mcp": mcp,
        "site_verify": site_verify,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "tests/golden",
        help="Destination directory for v110_contract_manifest.json and .sha256",
    )
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    manifest = build_v110_manifest()
    payload = (
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    manifest_path = args.out_dir / "v110_contract_manifest.json"
    sha_path = args.out_dir / "v110_contract.sha256"
    manifest_path.write_text(payload, encoding="utf-8", newline="\n")
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    sha_path.write_text(
        f"{digest}  {manifest_path.name}\n", encoding="utf-8", newline="\n"
    )
    print(f"Wrote {manifest_path} ({len(payload)} bytes)")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
