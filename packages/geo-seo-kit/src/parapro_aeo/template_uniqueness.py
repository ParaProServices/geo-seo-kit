"""Offline near-duplicate detection for batches of static landing pages."""

from __future__ import annotations

import argparse
import hashlib
import heapq
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from struct import Struct
from typing import Any

from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    emit,
    md,
    read_json,
    report_options,
    require,
    string,
    validate_no_linked_ancestors,
)
from .lint import Document, extract
from .semantic_audit import prescreen_html_markup

TEMPLATE_UNIQUENESS_SCHEMA = "geo-seo-kit.template-uniqueness.v1"
MCP_TEMPLATE_UNIQUENESS_TOOL_NAME = "aeo_analyze_template_uniqueness"
DEFAULT_THRESHOLD = 0.8
DEFAULT_SHINGLE_SIZE = 3
DEFAULT_SEED = 42
MAX_PAGES = 1_000
MAX_URL_CHARS = 2_048
MAX_PAGE_CHARS = 250_000
MAX_TOTAL_WORDS = 1_000_000
MAX_REPORTED_PAIRS = 200
SIGNATURE_SIZE = 128
_RANKS = Struct(f">{SIGNATURE_SIZE}Q")
_BAND_SIZE = 4

_COPY_INPUT = {"type": "string", "minLength": 1, "maxLength": MAX_PAGE_CHARS, "pattern": r"\S"}
MCP_ANALYZE_TEMPLATE_UNIQUENESS_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pages": {
            "type": "array",
            "description": "Pages to compare. Give each a distinct url label and its text or static html. Nothing is fetched.",
            "minItems": 2,
            "maxItems": MAX_PAGES,
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1, "maxLength": MAX_URL_CHARS, "pattern": r"\S"},
                    "text": _COPY_INPUT,
                    "html": _COPY_INPUT,
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
        "threshold": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
        "shingle_size": {"type": "integer", "minimum": 1, "maximum": 10},
        "seed": {"type": "integer", "minimum": 0, "maximum": 2**32 - 1},
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
    "required": ["pages"],
    "additionalProperties": False,
}


@dataclass
class _Page:
    url: str
    word_count: int
    shingle_count: int
    signature: tuple[int, ...]
    shared_mask: int = 0
    postings: list[list[int]] = field(default_factory=list)


def _check(budget: DeadlineBudget | None) -> None:
    if budget is not None:
        budget.check("Template uniqueness")


def _minhash(shingles: set[str], seed: int, budget: DeadlineBudget | None = None) -> tuple[int, ...]:
    """Take column minima over 128 seeded, byte-order-independent hash ranks."""
    prefix = seed.to_bytes(4, "big")
    minima = [2**64] * SIGNATURE_SIZE
    for shingle in shingles:
        _check(budget)
        # One SHAKE stream per shingle supplies a separate 64-bit rank per column.
        ranks = hashlib.shake_128(prefix + shingle.encode("utf-8")).digest(_RANKS.size)
        for i, rank in enumerate(_RANKS.unpack(ranks)):
            if rank < minima[i]:
                minima[i] = rank
    return tuple(minima)


def _page_words(page: dict[str, Any], label: str) -> list[str]:
    if page.get("text") is not None:
        text = string(page["text"], f"{label}.text")
        require("\x00" not in text, f"{label}.text must not contain NUL bytes")
        require(len(text) <= MAX_PAGE_CHARS, f"{label}.text exceeds {MAX_PAGE_CHARS} characters")
    else:
        html = string(page.get("html"), f"{label}.html or text")
        prescreen_html_markup(html, max_chars=MAX_PAGE_CHARS)
        blocks, _ = extract(Document(html).root, main_only=True)
        text = " ".join(value for _, value in blocks)
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())
    require(words, f"{label} has no words to compare")
    return words


def _prepare_pages(
    pages: list[dict[str, Any]], shingle_size: int, seed: int, budget: DeadlineBudget | None = None
) -> list[_Page]:
    """Assign IDs in URL order and index the distinct, literal word shingles."""
    require(
        isinstance(pages, list) and 2 <= len(pages) <= MAX_PAGES,
        f"pages must be a list of 2 to {MAX_PAGES} pages",
    )
    by_url = {}
    for i, page in enumerate(pages):
        label = f"pages[{i}]"
        require(isinstance(page, dict), f"{label} must be an object")
        url = string(page.get("url"), f"{label}.url").strip()
        require(
            url.isprintable() and len(url) <= MAX_URL_CHARS,
            f"{label}.url must have at most {MAX_URL_CHARS} printable characters",
        )
        require(url not in by_url, f"Duplicate page URL at {label}: {url}")
        by_url[url] = (page, label)

    prepared = []
    total_words = 0
    postings: dict[str, list[int]] = defaultdict(list)
    for i, url in enumerate(sorted(by_url)):
        _check(budget)
        page, label = by_url[url]
        words = _page_words(page, label)
        total_words += len(words)
        require(total_words <= MAX_TOTAL_WORDS, f"Batch exceeds {MAX_TOTAL_WORDS} words")
        # A short page still has one shingle, so identical short copies match.
        width = min(shingle_size, len(words))
        shingles = {" ".join(words[j : j + width]) for j in range(len(words) - width + 1)}
        prepared.append(_Page(url, len(words), len(shingles), _minhash(shingles, seed, budget)))
        for shingle in shingles:
            postings[shingle].append(i)

    # One bit per distinct shared shingle makes even dense intersections cheap.
    # Single-page shingles only contribute to the union via the full set sizes.
    for bit, members in enumerate(group for group in postings.values() if len(group) > 1):
        _check(budget)
        mask = 1 << bit
        for i in members:
            prepared[i].shared_mask |= mask
            prepared[i].postings.append(members)
    return prepared


def _bands(page: _Page) -> Iterator[tuple[int, tuple[int, ...]]]:
    for offset in range(0, SIGNATURE_SIZE, _BAND_SIZE):
        yield offset, page.signature[offset : offset + _BAND_SIZE]


def _jaccard(a: _Page, b: _Page) -> float:
    shared = (a.shared_mask & b.shared_mask).bit_count()
    return shared / (a.shingle_count + b.shingle_count - shared)


def _neighbor_scores(
    pages: list[_Page], threshold: float, budget: DeadlineBudget | None = None
) -> Iterator[tuple[int, dict[int, float]]]:
    """Verify MinHash hits first, then recover any possible misses exactly."""
    bands: dict[tuple[int, tuple[int, ...]], list[int]] = defaultdict(list)
    for i, page in enumerate(pages):
        for band in _bands(page):
            bands[band].append(i)

    for i, page in enumerate(pages):
        _check(budget)
        likely = {j for band in _bands(page) for j in bands[band] if i != j}
        scores = {j: _jaccard(page, pages[j]) for j in likely}
        # A match with Jaccard >= s must contain at least s * n of this
        # page's n shingles. We can skip fewer than that many common shingles
        # while still finding every threshold hit and nearest-neighbor tie.
        if len(likely) < len(pages) - 1:
            lower_bound = min(threshold, max(scores.values(), default=0.0))
            skip = int(lower_bound * page.shingle_count) - 1
            probe = sorted(page.postings, key=len)[:-skip] if skip > 0 else page.postings
            others = {j for members in probe for j in members} - likely - {i}
            for j in others:
                scores[j] = _jaccard(page, pages[j])
        yield i, scores


def _pair(a: _Page, b: _Page, score: float) -> dict[str, Any]:
    equal = sum(x == y for x, y in zip(a.signature, b.signature, strict=True))
    shared = (a.shared_mask & b.shared_mask).bit_count()
    return {
        "url_a": a.url,
        "url_b": b.url,
        "jaccard": score,
        "minhash_estimate": equal / SIGNATURE_SIZE,
        "shared_shingles": shared,
        "union_shingles": a.shingle_count + b.shingle_count - shared,
    }


def analyze_template_uniqueness(
    pages: list[dict[str, Any]],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    shingle_size: int = DEFAULT_SHINGLE_SIZE,
    seed: int = DEFAULT_SEED,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Score each page against its closest peer and report verified pairs."""
    require(type(threshold) in (int, float) and 0 < threshold <= 1, "threshold must be in (0, 1]")
    require(
        type(shingle_size) is int and 1 <= shingle_size <= 10, "shingle_size must be an integer from 1 to 10"
    )
    require(type(seed) is int and 0 <= seed < 2**32, "seed must be an unsigned 32-bit integer")
    docs = _prepare_pages(pages, shingle_size, seed, budget)
    rows = []
    top: list[tuple[float, int, int]] = []
    pair_count = 0
    for i, scores in _neighbor_scores(docs, threshold, budget):
        page = docs[i]
        best = max(scores.values(), default=0.0)
        nearest = min((j for j, score in scores.items() if score == best), default=None)
        rows.append(
            {
                "url": page.url,
                "word_count": page.word_count,
                "shingle_count": page.shingle_count,
                "nearest_url": docs[nearest].url if nearest is not None and best else None,
                "max_jaccard": best,
                "uniqueness_pct": round(100 * (1 - best), 2),
                "near_duplicate": best >= threshold,
            }
        )
        for j, score in scores.items():
            if i < j and score >= threshold:
                pair_count += 1
                # Retain the strongest pairs, breaking ties by ascending URL.
                if len(top) < MAX_REPORTED_PAIRS:
                    heapq.heappush(top, (score, -i, -j))
                else:
                    heapq.heappushpop(top, (score, -i, -j))

    return {
        "schema": TEMPLATE_UNIQUENESS_SCHEMA,
        "ok": pair_count == 0,
        "settings": {
            "shingle_size": shingle_size,
            "threshold": threshold,
            "seed": seed,
            "signature_size": SIGNATURE_SIZE,
        },
        "summary": {
            "total_pages": len(docs),
            "near_duplicate_pages": sum(row["near_duplicate"] for row in rows),
            "near_duplicate_pairs": pair_count,
            "pairs_truncated": pair_count > len(top),
        },
        "pages": rows,
        "near_duplicate_pairs": [
            _pair(docs[-i], docs[-j], score) for score, i, j in sorted(top, reverse=True)
        ],
    }


def analyze_template_uniqueness_mcp(
    *,
    pages: list[dict[str, Any]],
    threshold: float = DEFAULT_THRESHOLD,
    shingle_size: int = DEFAULT_SHINGLE_SIZE,
    seed: int = DEFAULT_SEED,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Bounded offline MCP entry point."""
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    return analyze_template_uniqueness(
        pages, threshold=threshold, shingle_size=shingle_size, seed=seed, budget=budget
    )


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    settings = report["settings"]
    lines = [
        "# Template uniqueness",
        "",
        f"{summary['near_duplicate_pages']} of {summary['total_pages']} pages have a match "
        f"at or above {settings['threshold']} exact Jaccard similarity.",
        f"Shingle size is {settings['shingle_size']}. MinHash uses {settings['signature_size']} "
        f"values with seed {settings['seed']}.",
        "",
        "| Page | Words | Uniqueness | Closest match | Jaccard | Near-duplicate |",
        "| --- | ---: | ---: | --- | ---: | --- |",
    ]
    for row in report["pages"]:
        lines.append(
            f"| {md(row['url'])} | {row['word_count']} | {row['uniqueness_pct']:.2f}% "
            f"| {md(row['nearest_url'] or '-')} | {row['max_jaccard']:.4f} "
            f"| {'Yes' if row['near_duplicate'] else 'No'} |"
        )
    pairs = report["near_duplicate_pairs"]
    if pairs:
        lines.extend(
            [
                "",
                "## Verified near-duplicates",
                "",
                f"Showing {len(pairs)} of {summary['near_duplicate_pairs']} pairs.",
                "",
                "| Page A | Page B | Shared / union | MinHash estimate | Exact Jaccard |",
                "| --- | --- | ---: | ---: | ---: |",
            ]
        )
        for pair in pairs:
            lines.append(
                f"| {md(pair['url_a'])} | {md(pair['url_b'])} "
                f"| {pair['shared_shingles']} / {pair['union_shingles']} "
                f"| {pair['minhash_estimate']:.4f} | {pair['jaccard']:.4f} |"
            )
    return "\n".join(lines) + "\n"


def configure(parser: argparse.ArgumentParser) -> None:
    parser.epilog = (
        "Uniqueness = 100 x (1 - highest exact Jaccard similarity to another page). "
        "URLs are labels and are never fetched."
    )
    parser.add_argument(
        "--pages",
        "--input",
        type=Path,
        required=True,
        help='Local JSON array or {"pages": [...]} with a distinct url and either text or html per page',
    )
    parser.add_argument(
        "--shingle-size",
        type=int,
        default=DEFAULT_SHINGLE_SIZE,
        help=f"Words per shingle, 1 to 10 (default {DEFAULT_SHINGLE_SIZE})",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help=f"Minimum exact Jaccard similarity in (0, 1] (default {DEFAULT_THRESHOLD})",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Unsigned 32-bit MinHash seed (default {DEFAULT_SEED})",
    )
    parser.add_argument(
        "--fail-on-duplicates", action="store_true", help="Exit 1 if any verified pair meets the threshold"
    )
    report_options(parser)


def run(args: argparse.Namespace) -> int:
    pages_path = validate_no_linked_ancestors(args.pages, role="input")
    if args.json_out:
        validate_no_linked_ancestors(args.json_out, role="output")
    if args.md_out:
        validate_no_linked_ancestors(args.md_out, role="output")
    data = read_json(pages_path)
    pages = data.get("pages", []) if isinstance(data, dict) else data
    report = analyze_template_uniqueness(
        pages,
        threshold=args.threshold,
        shingle_size=args.shingle_size,
        seed=args.seed,
    )
    emit(args, report, render_markdown(report), inputs=(pages_path,))
    return 1 if args.fail_on_duplicates and not report["ok"] else 0
