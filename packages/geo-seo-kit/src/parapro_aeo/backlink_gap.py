"""Offline Bing Webmaster Tools competitor backlink-gap CSV analyzer.

Analyzes exported Bing Webmaster Tools "Backlinks To Any Site" CSV files
(Referring Domains exports or Referring Pages / Backlinks exports) for your
own site and one or more competitors, strictly offline using Python stdlib.
Zero paid APIs, zero network calls, deterministic ranking, and Markdown/CSV
formula-injection safety.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import io
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    emit,
    md,
    read_text,
    require,
)

__all__ = [
    "BACKLINK_GAP_SCHEMA",
    "MCP_ANALYZE_BACKLINK_GAP_INPUT_SCHEMA",
    "MCP_BACKLINK_GAP_TOOL_NAME",
    "analyze_backlink_gap",
    "analyze_backlink_gap_mcp",
    "configure",
    "parse_bing_backlinks_csv",
    "render_csv",
    "render_markdown",
    "run",
]

BACKLINK_GAP_SCHEMA = "geo-seo-kit.backlink-gap.v1"
MCP_BACKLINK_GAP_TOOL_NAME = "aeo_analyze_backlink_gap"

MAX_CSV_CHARS = 1_000_000
MAX_ROWS_PER_CSV = 50_000
MAX_COMPETITORS = 10
MAX_EXCLUDE_DOMAINS = 100
MAX_TOP = 500
MAX_SAMPLES = 3
MAX_ANCHOR_SAMPLES = 5

_DOMAIN_HEADER_ALIASES = frozenset(
    {
        "referring domain",
        "domain",
        "source domain",
        "linking domain",
        "linking site",
        "referring site",
        "host",
        "site",
    }
)
_SOURCE_URL_HEADER_ALIASES = frozenset(
    {
        "source url",
        "referring page",
        "referring url",
        "linking page",
        "linking url",
        "page url",
        "source page",
        "source",
        "url",
    }
)
_TARGET_URL_HEADER_ALIASES = frozenset(
    {
        "target url",
        "target page",
        "destination url",
        "linked url",
        "target",
        "destination",
    }
)
_ANCHOR_HEADER_ALIASES = frozenset(
    {
        "anchor text",
        "anchor",
        "link text",
        "text",
    }
)
_LINKS_HEADER_ALIASES = frozenset(
    {
        "links",
        "backlinks",
        "link count",
        "referring pages",
        "linking pages",
        "pages",
        "count",
        "total links",
    }
)
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

MCP_ANALYZE_BACKLINK_GAP_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "own_csv": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_CSV_CHARS,
            "pattern": r"\S",
        },
        "competitors": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_COMPETITORS,
            "items": {
                "type": "object",
                "properties": {
                    "label": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 80,
                        "pattern": r"\S",
                    },
                    "csv": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_CSV_CHARS,
                        "pattern": r"\S",
                    },
                },
                "required": ["label", "csv"],
                "additionalProperties": False,
            },
        },
        "own_domain": {
            "type": "string",
            "minLength": 1,
            "maxLength": 253,
            "pattern": r"\S",
        },
        "min_competitors": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_COMPETITORS,
        },
        "top": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_TOP,
        },
        "exclude_domains": {
            "type": "array",
            "maxItems": MAX_EXCLUDE_DOMAINS,
            "items": {
                "type": "string",
                "minLength": 1,
                "maxLength": 253,
                "pattern": r"\S",
            },
        },
        "timeout_seconds": {
            "type": "number",
            "minimum": MIN_DEADLINE_S,
            "maximum": MAX_DEADLINE_S,
        },
    },
    "required": ["own_csv", "competitors"],
    "additionalProperties": False,
}


def _norm_header(name: str) -> str:
    cleaned = name.lstrip("\ufeff").strip().lower()
    cleaned = re.sub(r"[_\-]+", " ", cleaned)
    return " ".join(cleaned.split())


def _canonical_domain(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    candidate = text if "://" in text else f"https://{text}"
    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname
    except ValueError:
        return None
    if not host:
        return None
    dom = host.rstrip(".").lower()
    if dom.startswith("www.") and len(dom) > 4:
        dom = dom[4:]
    if len(dom) > 253 or not _HOST_RE.match(dom):
        return None
    return dom


def _clean_url(raw: str) -> str:
    text = " ".join((raw or "").split())
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return ""
    return text[:300]


def _clean_anchor(raw: str) -> str:
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", raw or "")
    return " ".join(text.split())[:140]


def _csv_safe(value: Any) -> str:
    text = str(value if value is not None else "")
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _parse_int_links(raw: str) -> int | None:
    cleaned = (raw or "").strip().replace(",", "").replace(" ", "")
    if not cleaned:
        return None
    if cleaned.isdigit():
        val = int(cleaned)
        return val if val >= 0 else None
    return None


def _detect_delimiter(header_line: str) -> str:
    counts = {sep: header_line.count(sep) for sep in (",", ";", "\t")}
    best = max(counts, key=lambda sep: (counts[sep], sep == ","))
    return best if counts[best] > 0 else ","


def _map_columns(headers: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    alias_groups = (
        ("domain", _DOMAIN_HEADER_ALIASES),
        ("source_url", _SOURCE_URL_HEADER_ALIASES),
        ("target_url", _TARGET_URL_HEADER_ALIASES),
        ("anchor", _ANCHOR_HEADER_ALIASES),
        ("links", _LINKS_HEADER_ALIASES),
    )
    for idx, raw_name in enumerate(headers):
        norm = _norm_header(raw_name)
        for key, aliases in alias_groups:
            if key not in mapping and norm in aliases:
                mapping[key] = idx
                break
    return mapping


def _record_row(
    row: list[str],
    col_map: dict[str, int],
    domains: dict[str, dict[str, Any]],
) -> tuple[bool, str | None]:
    def cell(key: str) -> str:
        idx = col_map.get(key)
        return row[idx].strip() if idx is not None and idx < len(row) else ""

    raw_dom = cell("domain")
    raw_src = cell("source_url")
    dom = _canonical_domain(raw_dom) if raw_dom else _canonical_domain(raw_src)
    if not dom:
        return False, None

    links_raw = cell("links")
    if links_raw:
        parsed_links = _parse_int_links(links_raw)
        if parsed_links is None:
            return False, None
        link_inc = parsed_links
    else:
        link_inc = 1

    entry = domains.setdefault(
        dom,
        {"links": 0, "source_urls": [], "target_urls": [], "anchors": []},
    )
    entry["links"] += link_inc

    src_url = _clean_url(raw_src)
    if src_url and src_url not in entry["source_urls"] and len(entry["source_urls"]) < MAX_SAMPLES:
        entry["source_urls"].append(src_url)

    tgt_url = _clean_url(cell("target_url"))
    if tgt_url and tgt_url not in entry["target_urls"] and len(entry["target_urls"]) < MAX_SAMPLES:
        entry["target_urls"].append(tgt_url)

    anchor = _clean_anchor(cell("anchor"))
    if anchor and len(entry["anchors"]) < 50:
        entry["anchors"].append(anchor)

    return True, _canonical_domain(tgt_url) if tgt_url else None


def parse_bing_backlinks_csv(
    csv_text: str,
    *,
    label: str = "export",
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Parse a Bing Webmaster Tools backlinks CSV string into per-domain aggregates."""
    if budget is not None:
        budget.check(f"Parsing Bing backlinks CSV '{label}'")
    require(isinstance(csv_text, str) and bool(csv_text.strip()), f"CSV for '{label}' must be non-empty")
    require(len(csv_text) <= MAX_CSV_CHARS, f"CSV for '{label}' exceeds {MAX_CSV_CHARS} characters")

    text = csv_text.lstrip("\ufeff")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    require(bool(lines), f"CSV for '{label}' contains no non-empty rows")
    delimiter = _detect_delimiter(lines[0])
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)

    header = next(reader, None)
    require(bool(header), f"CSV for '{label}' is missing a header row")
    col_map = _map_columns(header)
    require(
        "domain" in col_map or "source_url" in col_map,
        f"CSV for '{label}' must contain a Bing referring domain or source URL column",
    )
    export_format = "referring_pages" if "source_url" in col_map else "referring_domains"

    domains: dict[str, dict[str, Any]] = {}
    target_counts: Counter[str] = Counter()
    rows_read = 0
    skipped_rows = 0

    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        rows_read += 1
        require(rows_read <= MAX_ROWS_PER_CSV, f"CSV for '{label}' exceeds {MAX_ROWS_PER_CSV} rows")
        if budget is not None and rows_read % 1000 == 0:
            budget.check(f"Parsing Bing backlinks CSV '{label}'")
        ok_row, target_dom = _record_row(row, col_map, domains)
        if not ok_row:
            skipped_rows += 1
            continue
        if target_dom:
            target_counts[target_dom] += 1

    inferred_target = target_counts.most_common(1)[0][0] if target_counts else None
    return {
        "label": label,
        "format": export_format,
        "rows_read": rows_read,
        "skipped_rows": skipped_rows,
        "inferred_target_domain": inferred_target,
        "domains": domains,
    }


def _merge_domain_maps(parsed_list: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for parsed in parsed_list:
        for dom, info in parsed["domains"].items():
            entry = merged.setdefault(
                dom,
                {"links": 0, "source_urls": [], "target_urls": [], "anchors": []},
            )
            entry["links"] += info["links"]
            for url in info["source_urls"]:
                if url not in entry["source_urls"] and len(entry["source_urls"]) < MAX_SAMPLES:
                    entry["source_urls"].append(url)
            for url in info["target_urls"]:
                if url not in entry["target_urls"] and len(entry["target_urls"]) < MAX_SAMPLES:
                    entry["target_urls"].append(url)
            for anc in info["anchors"]:
                if len(entry["anchors"]) < 50:
                    entry["anchors"].append(anc)
    return merged


def _priority_tier(comp_linked: int, total_comps: int, total_links: int) -> str:
    if comp_linked >= 2 and (comp_linked * 2 >= total_comps or comp_linked >= 3):
        return "high"
    if comp_linked >= 2 or total_links >= 3:
        return "medium"
    return "standard"


def _build_gap_and_shared(
    own_domains: dict[str, dict[str, Any]],
    comp_maps: dict[str, dict[str, dict[str, Any]]],
    *,
    excluded: set[str],
    min_competitors: int,
    top: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], int]:
    comp_labels = sorted(comp_maps)
    total_comps = len(comp_labels)
    all_comp_domains: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for label in comp_labels:
        for dom, info in comp_maps[label].items():
            if dom not in excluded:
                all_comp_domains[dom][label] = info

    gap_rows: list[dict[str, Any]] = []
    shared_rows: list[dict[str, Any]] = []
    anchor_counter: Counter[str] = Counter()

    for dom, by_comp in all_comp_domains.items():
        linked_labels = sorted(by_comp)
        links_by_comp = {lbl: by_comp[lbl]["links"] for lbl in linked_labels}
        total_comp_links = sum(links_by_comp.values())
        if dom in own_domains:
            own_links = own_domains[dom]["links"]
            max_comp_links = max(links_by_comp.values())
            shared_rows.append(
                {
                    "domain": dom,
                    "own_links": own_links,
                    "competitors_linked": linked_labels,
                    "competitors_linked_count": len(linked_labels),
                    "total_competitor_links": total_comp_links,
                    "links_by_competitor": links_by_comp,
                    "competitor_link_advantage": max_comp_links - own_links,
                }
            )
            continue

        if len(linked_labels) < min_competitors:
            continue

        src_samples: list[str] = []
        tgt_samples: list[str] = []
        dom_anchors: Counter[str] = Counter()
        for lbl in linked_labels:
            for url in by_comp[lbl]["source_urls"]:
                if url not in src_samples and len(src_samples) < MAX_SAMPLES:
                    src_samples.append(url)
            for url in by_comp[lbl]["target_urls"]:
                if url not in tgt_samples and len(tgt_samples) < MAX_SAMPLES:
                    tgt_samples.append(url)
            for anc in by_comp[lbl]["anchors"]:
                norm_anc = anc.lower()
                dom_anchors[norm_anc] += 1
                anchor_counter[norm_anc] += 1

        gap_rows.append(
            {
                "domain": dom,
                "priority_tier": _priority_tier(len(linked_labels), total_comps, total_comp_links),
                "competitors_linked": linked_labels,
                "competitors_linked_count": len(linked_labels),
                "competitor_coverage_pct": round((len(linked_labels) / total_comps) * 100.0, 1),
                "total_competitor_links": total_comp_links,
                "links_by_competitor": links_by_comp,
                "sample_source_urls": src_samples,
                "sample_target_urls": tgt_samples,
                "sample_anchors": [a for a, _ in dom_anchors.most_common(MAX_ANCHOR_SAMPLES)],
            }
        )

    gap_rows.sort(key=lambda r: (-r["competitors_linked_count"], -r["total_competitor_links"], r["domain"]))
    shared_rows.sort(key=lambda r: (-r["competitor_link_advantage"], -r["competitors_linked_count"], r["domain"]))
    top_anchors = [{"anchor": anc, "count": cnt} for anc, cnt in anchor_counter.most_common(25)]
    return gap_rows[:top], shared_rows[:top], top_anchors, len(gap_rows)


def analyze_backlink_gap(
    own_csvs: list[str],
    competitors: list[dict[str, str]],
    *,
    own_domain: str | None = None,
    min_competitors: int = 1,
    top: int = 50,
    exclude_domains: list[str] | None = None,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Analyze offline Bing Webmaster Tools backlink CSV exports for competitor link gaps."""
    require(isinstance(own_csvs, list) and bool(own_csvs), "At least one own CSV export is required")
    require(
        isinstance(competitors, list) and 1 <= len(competitors) <= MAX_COMPETITORS,
        f"Provide between 1 and {MAX_COMPETITORS} competitor CSV exports",
    )
    require(
        isinstance(min_competitors, int) and not isinstance(min_competitors, bool) and 1 <= min_competitors <= len(competitors),
        f"min_competitors must be an integer between 1 and {len(competitors)}",
    )
    require(
        isinstance(top, int) and not isinstance(top, bool) and 1 <= top <= MAX_TOP,
        f"top must be an integer between 1 and {MAX_TOP}",
    )

    warnings: list[str] = []
    own_parsed = [
        parse_bing_backlinks_csv(text, label=f"own[{idx + 1}]", budget=budget)
        for idx, text in enumerate(own_csvs)
    ]
    own_merged = _merge_domain_maps(own_parsed)

    inferred_own = next((p["inferred_target_domain"] for p in own_parsed if p["inferred_target_domain"]), None)
    clean_own_domain: str | None = None
    if own_domain:
        clean_own_domain = _canonical_domain(own_domain)
        require(clean_own_domain is not None, f"Invalid own_domain: {own_domain!r}")
    else:
        clean_own_domain = inferred_own

    excluded: set[str] = set()
    if clean_own_domain:
        excluded.add(clean_own_domain)
    for raw_ex in exclude_domains or []:
        canon = _canonical_domain(raw_ex)
        if canon:
            excluded.add(canon)
        else:
            warnings.append(f"Ignored invalid exclude_domain: {raw_ex!r}")

    own_domains = {dom: info for dom, info in own_merged.items() if dom not in excluded}
    comp_maps: dict[str, dict[str, dict[str, Any]]] = {}
    comp_skipped = 0
    seen_labels: set[str] = set()

    for comp in competitors:
        label = str(comp.get("label", "")).strip()
        require(bool(label), "Each competitor entry must include a non-empty label")
        require(label not in seen_labels, f"Duplicate competitor label: {label!r}")
        seen_labels.add(label)
        parsed = parse_bing_backlinks_csv(str(comp.get("csv", "")), label=label, budget=budget)
        comp_skipped += parsed["skipped_rows"]
        if parsed["skipped_rows"]:
            warnings.append(f"Competitor '{label}' skipped {parsed['skipped_rows']} malformed or blank-domain row(s)")
        comp_maps[label] = parsed["domains"]

    own_skipped = sum(p["skipped_rows"] for p in own_parsed)
    if own_skipped:
        warnings.append(f"Own export skipped {own_skipped} malformed or blank-domain row(s)")

    gap_rows, shared_rows, anchor_themes, total_gap_count = _build_gap_and_shared(
        own_domains,
        comp_maps,
        excluded=excluded,
        min_competitors=min_competitors,
        top=top,
    )

    overlap_rows: list[dict[str, Any]] = []
    comp_union: set[str] = set()
    for label in sorted(comp_maps):
        c_doms = {d for d in comp_maps[label] if d not in excluded}
        comp_union |= c_doms
        shared_with_own = len(c_doms & set(own_domains))
        overlap_pct = round((shared_with_own / len(c_doms)) * 100.0, 1) if c_doms else 0.0
        overlap_rows.append(
            {
                "competitor": label,
                "referring_domains": len(c_doms),
                "total_links": sum(comp_maps[label][d]["links"] for d in c_doms),
                "shared_with_own": shared_with_own,
                "overlap_with_own_pct": overlap_pct,
                "gap_vs_own": len(c_doms - set(own_domains)),
            }
        )

    own_only_count = len(set(own_domains) - comp_union)
    report: dict[str, Any] = {
        "ok": True,
        "schema": BACKLINK_GAP_SCHEMA,
        "source": "bing_webmaster_tools_csv_offline",
        "own_domain": clean_own_domain,
        "summary": {
            "own_referring_domains": len(own_domains),
            "own_total_links": sum(v["links"] for v in own_domains.values()),
            "competitor_count": len(comp_maps),
            "competitor_union_domains": len(comp_union),
            "shared_domain_count": len(set(own_domains) & comp_union),
            "own_only_domain_count": own_only_count,
            "total_gap_domains": total_gap_count,
            "returned_gap_domains": len(gap_rows),
            "high_priority_gap_domains": sum(1 for r in gap_rows if r["priority_tier"] == "high"),
            "min_competitors": min_competitors,
            "skipped_rows": own_skipped + comp_skipped,
        },
        "competitor_overlap": overlap_rows,
        "gap_domains": gap_rows,
        "shared_domains": shared_rows,
        "anchor_themes": anchor_themes,
        "warnings": warnings,
    }
    return report


def render_markdown(report: dict[str, Any]) -> str:
    """Render a backlink-gap report as a Markdown summary."""
    summary = report["summary"]
    lines = [
        "# Bing Webmaster Tools Competitor Backlink-Gap Report",
        "",
        f"- **Own domain:** {md(report.get('own_domain') or '(not specified)')}",
        f"- **Own referring domains:** {summary['own_referring_domains']} ({summary['own_total_links']} links)",
        f"- **Competitors analyzed:** {summary['competitor_count']} ({summary['competitor_union_domains']} unique referring domains)",
        f"- **Gap domains (min {summary['min_competitors']} competitors, 0 own links):** {summary['total_gap_domains']} (showing {summary['returned_gap_domains']}, {summary['high_priority_gap_domains']} high priority)",
        f"- **Shared domains:** {summary['shared_domain_count']} | **Own-only domains:** {summary['own_only_domain_count']}",
        "",
        "## Competitor Overlap",
        "",
        "| Competitor | Referring Domains | Total Links | Shared w/ Own | Overlap % | Gap vs Own |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["competitor_overlap"]:
        lines.append(
            f"| {md(row['competitor'])} | {row['referring_domains']} | {row['total_links']} | "
            f"{row['shared_with_own']} | {row['overlap_with_own_pct']}% | {row['gap_vs_own']} |"
        )

    lines.extend(
        [
            "",
            "## Top Backlink-Gap Targets",
            "",
            "| Domain | Tier | Competitors Linked | Comp Links | Sample Anchors |",
            "| --- | --- | --- | ---: | --- |",
        ]
    )
    if report["gap_domains"]:
        for row in report["gap_domains"]:
            comps = ", ".join(row["competitors_linked"])
            anchors = ", ".join(row["sample_anchors"][:3]) or "-"
            lines.append(
                f"| {md(row['domain'])} | {md(row['priority_tier'])} | {md(comps)} | "
                f"{row['total_competitor_links']} | {md(anchors)} |"
            )
    else:
        lines.append("| (none) | - | - | 0 | - |")

    if report["warnings"]:
        lines.extend(["", "## Warnings", ""])
        for warning in report["warnings"]:
            lines.append(f"- {md(warning)}")

    return "\n".join(lines).rstrip() + "\n"


def render_csv(report: dict[str, Any]) -> str:
    """Render gap domains as a spreadsheet-safe CSV table."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "domain",
            "priority_tier",
            "competitors_linked_count",
            "competitor_coverage_pct",
            "total_competitor_links",
            "competitors_linked",
            "sample_anchors",
            "sample_source_urls",
        ]
    )
    for row in report["gap_domains"]:
        writer.writerow(
            [
                _csv_safe(row["domain"]),
                _csv_safe(row["priority_tier"]),
                row["competitors_linked_count"],
                row["competitor_coverage_pct"],
                row["total_competitor_links"],
                _csv_safe("; ".join(row["competitors_linked"])),
                _csv_safe("; ".join(row["sample_anchors"])),
                _csv_safe("; ".join(row["sample_source_urls"])),
            ]
        )
    return buf.getvalue()


def analyze_backlink_gap_mcp(
    *,
    own_csv: str,
    competitors: list[dict[str, Any]],
    own_domain: str | None = None,
    min_competitors: int = 1,
    top: int = 50,
    exclude_domains: list[str] | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Bounded offline MCP entrypoint for Bing Webmaster Tools backlink-gap analysis."""
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    report = analyze_backlink_gap(
        own_csvs=[own_csv],
        competitors=competitors,
        own_domain=own_domain,
        min_competitors=min_competitors,
        top=top,
        exclude_domains=exclude_domains,
        budget=budget,
    )
    budget.check("Rendering backlink-gap report")
    report["markdown_summary"] = render_markdown(report)
    return report


def _parse_competitor_arg(spec: str) -> tuple[str, Path]:
    require(bool(spec and spec.strip()), "Competitor specification must be non-empty")
    if "=" in spec:
        label, raw_path = spec.split("=", 1)
        label = label.strip()
        path = Path(raw_path.strip())
    else:
        path = Path(spec.strip())
        label = path.stem
    require(bool(label), f"Competitor label must be non-empty in {spec!r}")
    return label, path


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--own",
        action="append",
        required=True,
        type=Path,
        help="Path to your Bing Webmaster Tools backlinks CSV export (repeatable)",
    )
    parser.add_argument(
        "--competitor",
        action="append",
        required=True,
        help="Competitor CSV as LABEL=path.csv or path.csv (repeatable, up to 10)",
    )
    parser.add_argument(
        "--own-domain",
        default=None,
        help="Optional canonical own domain to exclude self-referrals (e.g. example.com)",
    )
    parser.add_argument(
        "--min-competitors",
        type=int,
        default=1,
        help="Minimum number of competitors linked to include a gap domain (default: 1)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=50,
        help="Maximum gap/shared domains to return (1-500, default: 50)",
    )
    parser.add_argument(
        "--exclude-domain",
        action="append",
        default=[],
        help="Domain to exclude from gap/shared results (repeatable)",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON report to path")
    parser.add_argument("--md-out", type=Path, default=None, help="Write Markdown report to path")
    parser.add_argument("--csv-out", type=Path, default=None, help="Write gap domains CSV to path")


def run(args: argparse.Namespace) -> int:
    input_paths: list[Path] = list(args.own)
    own_csvs = [read_text(p) for p in args.own]
    comp_entries: list[dict[str, str]] = []
    for spec in args.competitor:
        label, path = _parse_competitor_arg(spec)
        input_paths.append(path)
        comp_entries.append({"label": label, "csv": read_text(path)})

    report = analyze_backlink_gap(
        own_csvs=own_csvs,
        competitors=comp_entries,
        own_domain=args.own_domain,
        min_competitors=args.min_competitors,
        top=args.top,
        exclude_domains=list(args.exclude_domain or []),
    )
    emit(
        args,
        report,
        render_markdown(report),
        csv=render_csv(report),
        inputs=tuple(input_paths),
    )
    return 0
