#!/usr/bin/env python3
"""Host-agnostic Git pre-commit guard script wrapper for repository-local invocations.

Delegates directly to root `geo_seo_pre_commit.py` so BOTH:
- installed consumer `pre-commit` (`geo-seo-pre-commit` console script), and
- direct repository execution (`python scripts/pre-commit-geo-seo.py --staged --strict`)
share the exact same stdlib-only implementation.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from geo_seo_pre_commit import check_files, check_staged_repo, main  # noqa: E402, F401

if __name__ == "__main__":
    raise SystemExit(main())
