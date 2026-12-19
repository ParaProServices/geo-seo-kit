"""Normalize brand terms for the structured answer and surface checks."""

from __future__ import annotations

import re
from typing import Any

from parapro_aeo.brand_audit import (
    _whole_word_regex,
)

_PRICE_RE = re.compile(r"\$\s?\d(?:[\d,]*\d)?(?:\.\d{1,2})?")
_MAX_SNAPSHOT_ROWS = 500


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _normalize_apostrophes(text: str) -> str:
    return str(text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def is_branded_prompt(
    prompt: str,
    *,
    brand: str,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    explicit_branded: Any = None,
) -> bool:
    """Determine whether a prompt is branded via explicit boolean or whole-word/domain brand match."""
    if isinstance(explicit_branded, bool):
        return explicit_branded
    prompt_str = str(prompt or "")
    if not prompt_str.strip():
        return False
    terms: list[str] = [brand.strip()]
    for h in brand_hosts:
        hs = str(h).strip()
        if hs and hs not in terms:
            terms.append(hs)
    for a in brand_aliases:
        as_ = str(a).strip()
        if as_ and as_ not in terms:
            terms.append(as_)
    for term in terms:
        if term and _whole_word_regex(term).search(prompt_str):
            return True
    return False
