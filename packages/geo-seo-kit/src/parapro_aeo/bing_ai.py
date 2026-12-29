"""Offline analyzer for Bing Webmaster Tools AI Performance CSV exports.

Microsoft documents that the report can be downloaded, and what each metric means, but not the
header row of the files. Recognized names are the labels shown in the report and its help page.
See docs/playbooks/ai-search-analytics.md in the repository for the sources.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from .ai_search_exports import (
    COLUMN_MAP_SCHEMA,
    MAX_EXPORT_CHARS,
    MAX_TOP,
    check_top,
    csv_table,
    group_column_map,
    parse_count,
    parse_day,
    parse_map_argument,
    read_export,
    read_input,
    read_page_citations,
)
from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    emit,
    md,
    report_options,
    require,
)

BING_AI_SCHEMA = "geo-seo-kit.bing-ai.v1"
MCP_BING_AI_TOOL_NAME = "aeo_analyze_bing_ai"
MAX_DAYS = 1_100
SHARE_UNITS = ("percent", "fraction")

DATASETS: dict[str, dict[str, tuple[str, ...]]] = {
    "queries": {
        "query": ("grounding query", "grounding queries"),
        "citations": ("citations", "total citations"),
        "intent": ("intent",),
        "topic": ("topic",),
        "citation_share": ("citation share",),
    },
    "pages": {"page": ("page", "pages"), "citations": ("citations", "total citations")},
    "citations": {
        "date": ("date",),
        "citations": ("citations", "total citations"),
        "cited_pages": ("cited pages",),
    },
    "topics": {
        "topic": ("topic",),
        "topic_size": ("topic size",),
        "sites_cited": ("sites cited",),
        "queries": ("queries",),
    },
}
NOTES = (
    "Bing describes AI Performance as a sample of citation activity. Totals can differ between exports.",
    "A citation is not a click, a visit, a ranking or a quality score.",
    "Bing exports only the rows left by the filter that was active in the report.",
)

_CSV_INPUT = {"type": "string", "minLength": 1, "maxLength": MAX_EXPORT_CHARS, "pattern": r"\S"}
MCP_ANALYZE_BING_AI_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "queries_csv": _CSV_INPUT,
        "pages_csv": _CSV_INPUT,
        "citations_csv": _CSV_INPUT,
        "topics_csv": _CSV_INPUT,
        "column_map": COLUMN_MAP_SCHEMA,
        "citation_share_unit": {"type": "string", "enum": list(SHARE_UNITS)},
        "date_format": {"type": "string", "minLength": 2, "maxLength": 40},
        "top": {"type": "integer", "minimum": 1, "maximum": MAX_TOP},
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
    "required": [],
    "additionalProperties": False,
}


def _parse_share(raw: str, unit: str | None, where: str) -> float | None:
    if raw in ("", "-", "\u2014"):
        return None
    number = raw.removesuffix("%").strip()
    require(raw.endswith("%") or unit is not None, f"{where}: citation share {raw[:20]!r} has no % sign. Pass --citation-share-unit percent or fraction")
    require(number.isascii() and number.replace(".", "", 1).isdigit(), f"{where}: invalid citation share {raw[:20]!r}")
    share = float(number) * (100.0 if unit == "fraction" and not raw.endswith("%") else 1.0)
    require(share <= 100.0, f"{where}: citation share {raw[:20]!r} is above 100%")
    return round(share, 4)


def _query_rows(rows, unit) -> list[dict[str, Any]]:
    out = []
    for number, row in rows:
        where = f"queries row {number}"
        require(bool(row["query"]), f"{where}: the grounding query is empty")
        out.append(
            {
                "query": row["query"],
                "citations": parse_count(row["citations"], where),
                "intent": row.get("intent") or None,
                "topic": row.get("topic") or None,
                "citation_share_pct": _parse_share(row.get("citation_share", ""), unit, where),
            }
        )
    return sorted(out, key=lambda r: (-r["citations"], r["query"]))


def _daily_rows(rows, date_format) -> list[dict[str, Any]]:
    require(len(rows) <= MAX_DAYS, f"citations: at most {MAX_DAYS} days are supported")
    days: dict[str, dict[str, Any]] = {}
    for number, row in rows:
        where = f"citations row {number}"
        day = parse_day(row["date"], date_format, where)
        require(day not in days, f"{where}: {day} appears more than once")
        pages = row.get("cited_pages")
        days[day] = {
            "date": day,
            "citations": parse_count(row["citations"], where),
            "cited_pages": parse_count(pages, where) if pages else None,
        }
    return [days[day] for day in sorted(days)]


def _topic_rows(rows) -> list[dict[str, Any]]:
    out = []
    for number, row in rows:
        require(bool(row["topic"]), f"topics row {number}: the topic is empty")
        out.append({key: row.get(key) or None for key in ("topic", "topic_size", "sites_cited", "queries")})
    return out


def _group_queries(queries: list[dict[str, Any]], key: str, top: int) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in queries:
        if row[key]:
            group = groups.setdefault(row[key], {"label": row[key], "queries": 0, "citations": 0})
            group["queries"] += 1
            group["citations"] += row["citations"]
    return sorted(groups.values(), key=lambda g: (-g["citations"], g["label"]))[:top]


def _total(rows: list[dict[str, Any]] | None, key: str = "citations") -> int | None:
    return None if rows is None else sum(row[key] for row in rows)


def _size(rows: list[dict[str, Any]] | None) -> int | None:
    return None if rows is None else len(rows)


def analyze_bing_ai(
    exports: dict[str, str],
    *,
    column_map: list[dict[str, str]] | None = None,
    citation_share_unit: str | None = None,
    date_format: str = "%Y-%m-%d",
    top: int = 50,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Normalize one or more AI Performance exports. ``exports`` maps a dataset name to CSV text."""
    require(bool(exports), "Supply at least one AI Performance export: queries, pages, citations or topics")
    require(set(exports) <= set(DATASETS), f"Unknown export; use {sorted(DATASETS)}")
    require(citation_share_unit in (None, *SHARE_UNITS), f"citation_share_unit must be one of {SHARE_UNITS}")
    check_top(top)
    mapping = group_column_map(column_map, DATASETS, set(exports))
    columns: dict[str, dict[str, str]] = {}

    def read(name: str, required: tuple[str, ...]):
        rows, columns[name] = read_export(
            exports[name], label=name, fields=DATASETS[name], required=required,
            mapping=mapping.get(name, []), budget=budget,
        )
        return rows

    queries = pages = daily = topics = None
    if "queries" in exports:
        queries = _query_rows(read("queries", ("query", "citations")), citation_share_unit)
    if "pages" in exports:
        cited, columns["pages"] = read_page_citations(
            exports["pages"], label="pages", fields=DATASETS["pages"], mapping=mapping.get("pages", []), budget=budget
        )
        pages = [{"page": p, "citations": c} for p, c in sorted(cited.items(), key=lambda i: (-i[1], i[0]))]
    if "citations" in exports:
        daily = _daily_rows(read("citations", ("date", "citations")), date_format)
    if "topics" in exports:
        topics = _topic_rows(read("topics", ("topic", "topic_size")))

    warnings = []
    if queries and len({row["query"].casefold() for row in queries}) < len(queries):
        warnings.append("Some grounding queries appear more than once. Check that the file is a single export.")
    if topics and len({row["topic"].casefold() for row in topics}) < len(topics):
        warnings.append("Some topics appear more than once. Check that the file is a single export.")
    day_pages = [row["cited_pages"] for row in daily or [] if row["cited_pages"] is not None]
    return {
        "ok": True,
        "schema": BING_AI_SCHEMA,
        "source": "bing_webmaster_tools_ai_performance_csv_offline",
        "summary": {
            "grounding_queries": _size(queries),
            "query_citations": _total(queries),
            "cited_pages": _size(pages),
            "page_citations": _total(pages),
            "days": _size(daily),
            "daily_citations": _total(daily),
            "average_cited_pages": round(sum(day_pages) / len(day_pages), 2) if day_pages else None,
            "topics": _size(topics),
        },
        "queries": (queries or [])[:top],
        "pages": (pages or [])[:top],
        "daily": daily or [],
        "intents": _group_queries(queries or [], "intent", top),
        "query_topics": _group_queries(queries or [], "topic", top),
        "topic_portfolio": (topics or [])[:top],
        "columns": [
            {"dataset": name, "field": field, "header": header}
            for name, fields in columns.items()
            for field, header in fields.items()
        ],
        "warnings": warnings,
        "notes": list(NOTES),
    }


def _show(value: Any) -> str:
    return "-" if value is None else md(value)


def markdown_table(title: str, header: list[str], rows: list[list[Any]]) -> list[str]:
    """Return an escaped Markdown table, or nothing when there are no rows."""
    if not rows:
        return []
    return [
        "", f"## {title}", "", f"| {' | '.join(header)} |", "|" + " --- |" * len(header),
        *(f"| {' | '.join(_show(cell) for cell in row)} |" for row in rows),
    ]


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Bing AI Performance Report",
        "",
        f"- **Grounding queries:** {_show(s['grounding_queries'])} ({_show(s['query_citations'])} citations)",
        f"- **Cited pages:** {_show(s['cited_pages'])} ({_show(s['page_citations'])} citations)",
        f"- **Days:** {_show(s['days'])} ({_show(s['daily_citations'])} citations, {_show(s['average_cited_pages'])} cited pages per day)",
        f"- **Portfolio topics:** {_show(s['topics'])}",
        *markdown_table(
            "Grounding queries", ["Query", "Citations", "Intent", "Topic", "Citation share %"],
            [[r["query"], r["citations"], r["intent"], r["topic"], r["citation_share_pct"]] for r in report["queries"]],
        ),
        *markdown_table("Cited pages", ["Page", "Citations"], [[r["page"], r["citations"]] for r in report["pages"]]),
        *markdown_table(
            "Topics in the query export", ["Topic", "Queries", "Citations"],
            [[r["label"], r["queries"], r["citations"]] for r in report["query_topics"]],
        ),
        *markdown_table(
            "Topics Portfolio (approximate, as displayed by Bing)", ["Topic", "Topic size", "Sites cited", "Queries"],
            [[r["topic"], r["topic_size"], r["sites_cited"], r["queries"]] for r in report["topic_portfolio"]],
        ),
        "", "## Notes", "",
        *(f"- {md(text)}" for text in (*report["warnings"], *report["notes"])),
    ]
    return "\n".join(lines) + "\n"


def render_csv(report: dict[str, Any]) -> str:
    rows = [["query", r["query"], r["citations"], r["intent"], r["topic"], r["citation_share_pct"]] for r in report["queries"]]
    rows += [["page", r["page"], r["citations"], None, None, None] for r in report["pages"]]
    return csv_table(["kind", "value", "citations", "intent", "topic", "citation_share_pct"], rows)


def analyze_bing_ai_mcp(
    *,
    queries_csv: str | None = None,
    pages_csv: str | None = None,
    citations_csv: str | None = None,
    topics_csv: str | None = None,
    column_map: list[dict[str, str]] | None = None,
    citation_share_unit: str | None = None,
    date_format: str = "%Y-%m-%d",
    top: int = 50,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Bounded offline MCP entry point."""
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    exports = {"queries": queries_csv, "pages": pages_csv, "citations": citations_csv, "topics": topics_csv}
    report = analyze_bing_ai(
        {name: text for name, text in exports.items() if text is not None},
        column_map=column_map, citation_share_unit=citation_share_unit, date_format=date_format, top=top, budget=budget,
    )
    budget.check("Rendering the Bing AI report")
    return report


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--queries", type=Path, help="Grounding queries CSV export")
    parser.add_argument("--pages", type=Path, help="Pages CSV export")
    parser.add_argument("--citations", type=Path, help="Citations over time CSV export")
    parser.add_argument("--topics", type=Path, help="Topics Portfolio CSV export")
    parser.add_argument(
        "--map", action="append", default=[], metavar="DATASET:FIELD=HEADER",
        help="Name a column the parser does not recognize, or drop it with DATASET:ignore=HEADER (repeatable)",
    )
    parser.add_argument("--citation-share-unit", choices=SHARE_UNITS, help="Unit of citation share values without a %% sign")
    parser.add_argument("--date-format", default="%Y-%m-%d", help="strptime format of the date column (default: %%Y-%%m-%%d)")
    parser.add_argument("--top", type=int, default=50, help=f"Maximum rows per table (1-{MAX_TOP}, default: 50)")
    report_options(parser, csv=True)


def run(args: argparse.Namespace) -> int:
    paths = {name: getattr(args, name) for name in DATASETS if getattr(args, name) is not None}
    report = analyze_bing_ai(
        {name: read_input(path) for name, path in paths.items()},
        column_map=[parse_map_argument(spec) for spec in args.map],
        citation_share_unit=args.citation_share_unit,
        date_format=args.date_format,
        top=args.top,
    )
    emit(args, report, render_markdown(report), csv=render_csv(report), inputs=tuple(paths.values()))
    return 0
