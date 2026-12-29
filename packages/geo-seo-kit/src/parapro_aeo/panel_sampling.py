"""Repeated-run statistics and brand-seat counts for scored buyer panels.

The formulas, the definition of a brand seat and their limits are fixed in
``docs/buyer-panel-sampling.md``.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import math
from typing import Any
import unicodedata

from .common import DeadlineBudget, md

Z_95 = 1.959963984540054
MAX_LISTED_SEATS = 50

_MARKS = str.maketrans("", "", "™®©")
_EDGE_PUNCTUATION = " .,;:!?\"'()[]{}*_-–—“”‘’«»"
_LEGAL_FORMS = frozenset(
    {"inc", "incorporated", "llc", "llp", "ltd", "limited", "corp", "corporation", "gmbh", "plc"}
)
_EVIDENCE = ("recommended", "named", "site_cited")


def wilson_interval(share: float, n: int, *, z: float = Z_95) -> tuple[float, float]:
    """Two-sided Wilson score interval for a share observed in ``n`` independent units."""
    z2 = z * z
    scale = 1.0 + z2 / n
    centre = (share + z2 / (2.0 * n)) / scale
    half = z / scale * math.sqrt(share * (1.0 - share) / n + z2 / (4.0 * n * n))
    low = 0.0 if share <= 0.0 else max(0.0, centre - half)
    high = 1.0 if share >= 1.0 else min(1.0, centre + half)
    return low, high


def normalize_brand(name: str) -> str:
    """Reduce spelling variants of one brand name to a comparison key (no fuzzy matching)."""
    visible = "".join(ch for ch in name.translate(_MARKS) if unicodedata.category(ch) != "Cf")
    folded = " ".join(unicodedata.normalize("NFKC", visible).casefold().split())
    words = folded.strip(_EDGE_PUNCTUATION).split()
    while len(words) > 1 and words[-1].strip(_EDGE_PUNCTUATION).replace(".", "") in _LEGAL_FORMS:
        words.pop()
        words[-1] = words[-1].rstrip(_EDGE_PUNCTUATION) or words[-1]
    return " ".join(words) or name.casefold()


def _tracked_index(tracked: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Map normalized names, aliases and domains to a tracked brand, dropping ambiguous keys."""
    owners: dict[str, set[str]] = defaultdict(set)
    for name, info in tracked.items():
        for term in (name, *info["aliases"], info["domain"]):
            if term:
                owners[normalize_brand(term)].add(name)
    return {key: next(iter(names)) for key, names in owners.items() if len(names) == 1}


def _row_seats(
    row: dict[str, Any], tracked: dict[str, dict[str, Any]], index: dict[str, str]
) -> dict[tuple[bool, str], tuple[str, set[str]]]:
    """Return ``{(tracked, key): (display name, evidence kinds)}`` for one answer."""
    seats: dict[tuple[bool, str], tuple[str, set[str]]] = {}
    found = (row["recommended"], row["named_in_order"], row["_site_cited"])
    for kind, names in zip(_EVIDENCE, found):
        for name in names:
            normalized = normalize_brand(name)
            brand = name if name in tracked else index.get(normalized)
            key = (False, normalized) if brand is None else (True, brand)
            seats.setdefault(key, (brand or name, set()))[1].add(kind)
    return seats


def _mean(values: list[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


def _pct(value: float | None) -> float | None:
    return None if value is None else round(100.0 * value, 1)


def _interval_fields(share: float | None, n: int, status: str) -> dict[str, Any]:
    low, high = wilson_interval(share, n) if share is not None and status == "ok" else (None, None)
    return {"ci95_low_pct": _pct(low), "ci95_high_pct": _pct(high), "ci_status": status}


def _cell_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Statistics for all runs of one prompt on one engine and surface."""
    runs = len(rows)
    hits = sum(1 for row in rows if row["own_site_cited"])
    variance = agreement = overlap = None
    if runs > 1:
        variance = hits * (runs - hits) / (runs * (runs - 1))
        agreement = 1.0 - 2.0 * variance
        pairs = combinations([set(row["_seats"]) for row in rows], 2)
        overlap = _mean([len(a & b) / len(a | b) if a or b else 1.0 for a, b in pairs])
    return {
        "runs": runs,
        "hits": hits,
        "share": hits / runs,
        "variance": variance,
        "agreement": agreement,
        "overlap": overlap,
    }


def _group_stats(cells: dict[tuple[str, str, str], dict[str, Any]]) -> dict[str, Any]:
    """Statistics for a set of cells, with the prompt as the independent unit."""
    by_prompt: dict[str, list[float]] = defaultdict(list)
    for (pid, _, _), cell in cells.items():
        by_prompt[pid].append(cell["share"])
    share = _mean([math.fsum(shares) / len(shares) for shares in by_prompt.values()])
    repeated = {key: cell for key, cell in cells.items() if cell["runs"] > 1}
    if not cells:
        status = "no_answers"
    elif not repeated:
        status = "single_run"
    elif len(by_prompt) == 1:
        status = "single_prompt"
    else:
        status = "ok"
    variance = _mean([cell["variance"] for cell in repeated.values()])
    runs = [cell["runs"] for cell in cells.values()]
    return {
        "answers": sum(runs),
        "prompts": len(by_prompt),
        "prompts_with_repeated_runs": len({pid for pid, _, _ in repeated}),
        "min_runs": min(runs, default=0),
        "max_runs": max(runs, default=0),
        "mean_citation_share_pct": _pct(share),
        **_interval_fields(share, len(by_prompt), status),
        "within_prompt_variance": None if variance is None else round(variance, 4),
        "citation_agreement_pct": _pct(_mean([cell["agreement"] for cell in repeated.values()])),
        "brand_seat_overlap_pct": _pct(_mean([cell["overlap"] for cell in repeated.values()])),
        "prompts_with_mixed_results": len({pid for (pid, _, _), cell in repeated.items() if cell["variance"]}),
    }


def _seat_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Count distinct brand seats over a set of answers."""
    display: dict[tuple[bool, str], str] = {}
    counts: dict[tuple[bool, str], dict[str, int]] = {}
    for row in rows:
        for key, (name, kinds) in row["_seats"].items():
            display.setdefault(key, name)
            entry = counts.setdefault(key, dict.fromkeys(("answers", *_EVIDENCE), 0))
            entry["answers"] += 1
            for kind in kinds:
                entry[kind] += 1
    order = sorted(counts, key=lambda key: (-counts[key]["answers"], key[1].casefold(), key))
    return {
        "answers": len(rows),
        "prompts": len({row["prompt_id"] for row in rows}),
        "distinct_brand_seats": len(counts),
        **{f"{kind}_brand_seats": sum(1 for c in counts.values() if c[kind]) for kind in _EVIDENCE},
        "untracked_brand_seats": sum(1 for is_tracked, _ in counts if not is_tracked),
        "seats": [
            {
                "brand": display[key],
                "tracked": key[0],
                "answers": counts[key]["answers"],
                **{f"{kind}_answers": counts[key][kind] for kind in _EVIDENCE},
            }
            for key in order[:MAX_LISTED_SEATS]
        ],
        "seats_truncated": len(order) > MAX_LISTED_SEATS,
    }


def _clusters(prompts: list[dict[str, Any]]) -> dict[tuple[str, str], tuple[str, set[str]]]:
    """Group discovery prompt ids by query cluster, keeping the first spelling and panel order."""
    clusters: dict[tuple[str, str], tuple[str, set[str]]] = {}
    for prompt in prompts:
        if prompt["cohort"] == "branded":
            continue
        label, source = prompt["cluster"]
        key = (" ".join(label.casefold().split()), source)
        clusters.setdefault(key, (label, set()))[1].add(prompt["id"])
    return clusters


def summarize_runs(
    rows: list[dict[str, Any]],
    prompts: list[dict[str, Any]],
    tracked: dict[str, dict[str, Any]],
    *,
    budget: DeadlineBudget | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the ``sampling`` and ``brand_seats`` report sections from scored discovery answers."""
    index = _tracked_index(tracked)
    # A fixed order keeps the report independent of the order in the answers file.
    ordered = sorted(rows, key=lambda r: (r["prompt_id"], r["engine"], r["surface"], r["sample_index"]))
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for position, row in enumerate(ordered):
        if budget:
            budget.check("buyer_panel.sampling.loop")
        ordered[position] = row = {**row, "_seats": _row_seats(row, tracked, index)}
        grouped[(row["prompt_id"], row["engine"], row["surface"])].append(row)
    cells = {key: _cell_stats(cell_rows) for key, cell_rows in grouped.items()}
    surface_cells: dict[tuple[str, str], dict[tuple[str, str, str], dict[str, Any]]] = defaultdict(dict)
    for key, cell in cells.items():
        surface_cells[key[1:]][key] = cell

    sampling_clusters, seat_clusters = [], []
    for (_, source), (label, pids) in _clusters(prompts).items():
        if budget:
            budget.check("buyer_panel.sampling.clusters")
        head = {"cluster": label, "cluster_source": source}
        sampling_clusters.append({**head, **_group_stats({k: c for k, c in cells.items() if k[0] in pids})})
        seat_clusters.append({**head, **_seat_stats([row for row in ordered if row["prompt_id"] in pids])})

    sampling = {
        "confidence_level": 0.95,
        "interval_method": "wilson_score",
        "overall": _group_stats(cells),
        "by_engine_surface": {
            f"{engine}::{surface}": _group_stats(group) for (engine, surface), group in sorted(surface_cells.items())
        },
        "by_query_cluster": sampling_clusters,
        "by_prompt": [
            {
                "prompt_id": pid,
                "engine": engine,
                "surface": surface,
                "runs": cell["runs"],
                "citing_runs": cell["hits"],
                "citation_share_pct": _pct(cell["share"]),
                **_interval_fields(cell["share"], cell["runs"], "ok" if cell["runs"] > 1 else "single_run"),
                "citation_agreement_pct": _pct(cell["agreement"]),
                "brand_seat_overlap_pct": _pct(cell["overlap"]),
            }
            for (pid, engine, surface), cell in cells.items()
        ],
    }
    return sampling, {"overall": _seat_stats(ordered), "by_query_cluster": seat_clusters}


def _cell_text(value: float | None) -> str:
    return "N/A" if value is None else f"{value}%"


def _sampling_row(label: str, row: dict[str, Any]) -> str:
    interval = (
        f"{row['ci95_low_pct']}% to {row['ci95_high_pct']}%"
        if row["ci_status"] == "ok"
        else f"none (`{row['ci_status']}`)"
    )
    runs = str(row["min_runs"]) if row["min_runs"] == row["max_runs"] else f"{row['min_runs']}-{row['max_runs']}"
    return (
        f"| {md(label)} | {row['prompts']} | {runs} | {_cell_text(row['mean_citation_share_pct'])} | {interval} | "
        f"{_cell_text(row['citation_agreement_pct'])} | {_cell_text(row['brand_seat_overlap_pct'])} |"
    )


def _cluster_label(row: dict[str, Any]) -> str:
    return row["cluster"] if row["cluster_source"] == "declared" else f"{row['cluster']} (cohort)"


def render_markdown(sampling: dict[str, Any], brand_seats: dict[str, Any]) -> list[str]:
    """Render both sections as Markdown lines."""
    lines = [
        "",
        "## Repeated Runs",
        "",
        "Own-site citation share, one vote per prompt. The interval treats prompts, not runs, as independent.",
        "",
        "| Group | Prompts | Runs per Prompt | Mean Share | 95% Interval | Runs Agree | Same Brands |",
        "| --- | ---: | ---: | ---: | --- | ---: | ---: |",
        _sampling_row("All discovery prompts", sampling["overall"]),
    ]
    lines.extend(_sampling_row(name, row) for name, row in sampling["by_engine_surface"].items())
    lines.extend(_sampling_row(f"Cluster: {_cluster_label(row)}", row) for row in sampling["by_query_cluster"])
    lines.extend(
        [
            "",
            "## Brand Seats",
            "",
            "Distinct brands per query cluster. More answers find more brands, so compare clusters of similar size.",
            "",
            "| Query Cluster | Answers | Distinct | Recommended | Named | Own Site Cited | Most Frequent |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for row in brand_seats["by_query_cluster"]:
        top = ", ".join(f"{seat['brand']} ({seat['answers']})" for seat in row["seats"][:5]) or "-"
        lines.append(
            f"| {md(_cluster_label(row))} | {row['answers']} | {row['distinct_brand_seats']} | "
            f"{row['recommended_brand_seats']} | {row['named_brand_seats']} | {row['site_cited_brand_seats']} | {md(top)} |"
        )
    return lines
