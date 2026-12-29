"""Run the sibling kit against test-owned, local inputs only."""

import os
from pathlib import Path
import subprocess
import sys


def run_kit(*args: str | Path, expected: int = 0) -> bytes:
    src = Path(__file__).resolve().parents[2] / "geo-seo-kit/src"
    if not (src / "parapro_aeo/__main__.py").is_file():
        raise AssertionError(f"end-to-end tests require the sibling kit at {src}")
    result = subprocess.run(
        [sys.executable, "-B", "-m", "parapro_aeo", *args],
        env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True,
        timeout=60,
    )
    if result.returncode != expected:
        raise AssertionError(
            f"geo-seo {args[0]} exited {result.returncode}: {result.stderr!r}"
        )
    return result.stdout
