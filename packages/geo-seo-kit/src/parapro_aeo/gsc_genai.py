"""Offline analyzer for Search Console generative AI performance data and the cited-versus-clicked join.

Reads saved Search Analytics API responses (``scope: generativeAi``) and CSV downloads. Google
documents the API fields and the report's metrics and dimensions, but not the CSV header row.
See docs/playbooks/ai-search-analytics.md in the repository for the sources.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import re
from typing import Any

from .ai_search_exports import (
    COLUMN_MAP_SCHEMA,
    MAX_EXPORT_CHARS,
    MAX_EXPORT_ROWS,
    MAX_TOP,
    canonical_page,
    check_top,
    csv_table,
    group_column_map,
    parse_count,
    parse_day,
    parse_map_argument,
    read_export,
    read_input,
    read_json,
    read_page_citations,
)
from .bing_ai import DATASETS as BING_DATASETS
from .bing_ai import markdown_table
from .bounded.gsc_delta import (
    _FORBIDDEN_AI_POSITION_CSV_RE,
    VALID_BRANDED_CLASSIFICATIONS,
    VALID_SEARCH_TYPES,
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
from .gsc_delta import AI_DATA_START

GSC_GENAI_SCHEMA = "geo-seo-kit.gsc-genai.v1"
MCP_GSC_GENAI_TOOL_NAME = "aeo_analyze_gsc_genai"
BRANDED_DATA_START = "2026-02-21"
MAX_SOURCES = 10
MAX_COUNT = 10**15
GENAI_SEARCH_TYPES = ("web", "webMultimodal", "discover")
GENAI_DIMENSIONS = ("page", "country", "device", "date")
ORGANIC_DIMENSIONS = (*GENAI_DIMENSIONS, "brandedClassification")
PLATFORM_PREFIX = "sc-creator-profile:"
PLATFORMS = ("youtube", "instagram", "tiktok", "x")
SHARE_RANGES = ("0-20%", "20-40%", "40-60%", "60-80%", "80-100%")
RANGE_NOT_SHOWN = "not shown"
STATUS_ACTIONS = {
    "cited_unclicked": "improve_brand_and_snippet",
    "uncited": "review_grounding_and_content",
    "cited_clicks_unknown": "supply_click_data",
    "cited_clicked": "keep_and_monitor",
}

_DIMENSION_NAMES = {
    # "Top pages" is accepted for consistency with gsc-delta and scoreboard. Google does not document it.
    "page": ("page", "pages", "top pages"),
    "country": ("country", "countries"),
    "device": ("device", "devices"),
    "date": ("date", "dates"),
}
_METRIC_NAMES = {"clicks": ("clicks",), "impressions": ("impressions",), "ctr": ("ctr",)}
DATASETS: dict[str, dict[str, tuple[str, ...]]] = {
    "genai": {**_DIMENSION_NAMES, **_METRIC_NAMES},
    "organic": {
        **_DIMENSION_NAMES,
        "brandedClassification": ("brandedclassification", "branded classification"),
        **_METRIC_NAMES,
        "position": ("position",),
    },
    "bing-pages": BING_DATASETS["pages"],
    "query-groups": {
        "group": ("query group", "query groups"),
        "impressions": ("impressions",),
        "impression_share": ("impression share",),
    },
}
NOTES = (
    "Google's overall performance data includes results from generative AI features, so organic clicks include AI clicks.",
    "Search Console returns top rows, not every row. A page missing from a file has an unknown value, not zero.",
    "Bing citations are a sample and are not clicks. Compare them with Google data as a direction, not as a ratio.",
    "Google's download replaces unavailable values (~ or -) with zeros.",
)

_SOURCE_SCHEMA = {
    "type": "object",
    "properties": {
        "content": {"type": "string", "minLength": 1, "maxLength": MAX_EXPORT_CHARS, "pattern": r"\S"},
        "property": {"type": "string", "minLength": 1, "maxLength": 500, "pattern": r"\S"},
        "search_type": {"type": "string", "enum": list(VALID_SEARCH_TYPES)},
        "dimensions": {
            "type": "array", "minItems": 1, "maxItems": len(ORGANIC_DIMENSIONS),
            "items": {"type": "string", "enum": list(ORGANIC_DIMENSIONS)},
        },
    },
    "required": ["content"],
    "additionalProperties": False,
}
_TEXT_INPUT = _SOURCE_SCHEMA["properties"]["content"]
MCP_ANALYZE_GSC_GENAI_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "genai": {"type": "array", "minItems": 1, "maxItems": MAX_SOURCES, "items": _SOURCE_SCHEMA},
        "organic": {"type": "array", "minItems": 1, "maxItems": MAX_SOURCES, "items": _SOURCE_SCHEMA},
        "bing_pages_csv": _TEXT_INPUT,
        "query_groups_csv": _TEXT_INPUT,
        "sites_json": _TEXT_INPUT,
        "column_map": COLUMN_MAP_SCHEMA,
        "max_clicks": {"type": "integer", "minimum": 0, "maximum": MAX_COUNT},
        "date_format": {"type": "string", "minLength": 2, "maxLength": 40},
        "top": {"type": "integer", "minimum": 1, "maximum": MAX_TOP},
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
    "required": ["genai"],
    "additionalProperties": False,
}


def _ctr_pct(clicks: int | None, impressions: int) -> float | None:
    return round(100.0 * clicks / impressions, 2) if clicks is not None and impressions else None


def _property_type(site: str | None) -> str | None:
    if site is None:
        return None
    for prefix, kind in ((PLATFORM_PREFIX, "platform"), ("sc-domain:", "domain"),
                         ("https://", "url_prefix"), ("http://", "url_prefix")):
        if site.startswith(prefix) and len(site) > len(prefix):
            return kind
    raise ValueError(f"Invalid Search Console property {site[:80]!r}; expected an http(s) URL, sc-domain: or {PLATFORM_PREFIX}")


def _read_sites(text: str | None) -> dict[str, dict[str, Any]] | None:
    """Read a saved ``sites.list`` response."""
    if text is None:
        return None
    data = read_json(text, "sites")
    entries = data.get("siteEntry") if isinstance(data, dict) else None
    require(isinstance(entries, list), "sites: expected a sites.list response with a siteEntry list")
    sites: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(entries):
        require(isinstance(entry, dict) and isinstance(entry.get("siteUrl"), str), f"sites entry {index + 1}: siteUrl is missing")
        platform = entry.get("platformProperty", {})
        require(isinstance(platform, dict), f"sites entry {index + 1}: platformProperty must be an object")
        name, handle = platform.get("platform"), platform.get("handle")
        require(name is None or name in PLATFORMS, f"sites entry {index + 1}: platform must be one of {PLATFORMS}")
        require(handle is None or isinstance(handle, str), f"sites entry {index + 1}: handle must be text")
        sites[entry["siteUrl"]] = {"platform": name, "handle": handle}
    return sites


def _check_dimensions(dimensions: Any, scope: str, label: str) -> list[str]:
    require(
        isinstance(dimensions, list) and bool(dimensions) and all(isinstance(d, str) for d in dimensions),
        f"{label}: state the dimensions of the saved API response, in request order",
    )
    require(len(set(dimensions)) == len(dimensions), f"{label}: dimensions must not repeat")
    allowed = GENAI_DIMENSIONS if scope == "generativeAi" else ORGANIC_DIMENSIONS
    unsupported = [d for d in dimensions if d not in allowed]
    require(not unsupported, f"{label}: unsupported dimension(s) {unsupported} for scope {scope}; use {list(allowed)}")
    return list(dimensions)


def _json_count(row: dict[str, Any], key: str, where: str) -> int:
    value = row.get(key)
    require(
        type(value) in (int, float) and 0 <= value <= MAX_COUNT and value == int(value),
        f"{where}: {key} must be a non-negative whole number",
    )
    return int(value)


def _dimension_value(name: str, raw: str, date_format: str, where: str) -> str:
    if name == "page":
        return canonical_page(raw, where)
    if name == "date":
        return parse_day(raw, date_format, where)
    if name == "brandedClassification":
        require(raw in VALID_BRANDED_CLASSIFICATIONS, f"{where}: brandedClassification must be one of {VALID_BRANDED_CLASSIFICATIONS}")
    require(bool(raw), f"{where}: {name} is empty")
    return " ".join(raw.split())


def _api_rows(response: Any, dimensions: list[str], scope: str, label: str) -> list[dict[str, Any]]:
    require(isinstance(response, dict), f"{label}: expected a Search Analytics API response object")
    extra = sorted(set(response) - {"rows", "responseAggregationType", "metadata"})
    require(not extra, f"{label}: unexpected response field(s) {extra}")
    rows = response.get("rows", [])
    require(isinstance(rows, list) and len(rows) <= MAX_EXPORT_ROWS, f"{label}: rows must be a list of at most {MAX_EXPORT_ROWS}")
    allowed = {"keys", "clicks", "impressions", "ctr"} | ({"position"} if scope == "overall" else set())
    out = []
    for number, row in enumerate(rows, start=1):
        where = f"{label} row {number}"
        require(isinstance(row, dict), f"{where}: expected an object")
        require(scope == "overall" or "position" not in row, f"{where}: position is never returned for scope generativeAi")
        require(set(row) <= allowed, f"{where}: unexpected field(s) {sorted(set(row) - allowed)}")
        keys = row.get("keys")
        require(
            isinstance(keys, list) and len(keys) == len(dimensions) and all(isinstance(k, str) for k in keys),
            f"{where}: keys must hold one text value per dimension",
        )
        ctr = row.get("ctr", 0)
        require(type(ctr) in (int, float) and 0 <= ctr <= 1, f"{where}: ctr must be between 0 and 1")
        out.append({"keys": keys, "clicks": _json_count(row, "clicks", where), "impressions": _json_count(row, "impressions", where), "where": where})
    return out


def _csv_rows(text: str, scope: str, label: str, mapping, budget) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    genai = scope == "generativeAi"
    if genai:
        header = text.lstrip("\ufeff\r\n").partition("\n")[0]
        for name, pattern in (("position", _FORBIDDEN_AI_POSITION_CSV_RE), ("query", re.compile(r"\b(?:top )?quer(?:y|ies)\b", re.I)),
                              ("brandedClassification", re.compile(r"branded[ _]?classification", re.I))):
            require(
                not any(pattern.search(cell.strip().strip('"')) for cell in re.split(r"[,;\t]", header)),
                f"{label}: Google does not provide {name} for generative AI performance. This looks like an overall export",
            )
    rows, columns = read_export(
        text, label=label, fields=DATASETS["genai" if genai else "organic"],
        required=("impressions",) if genai else ("clicks",), mapping=mapping, budget=budget,
    )
    dimensions = [name for name in columns if name in ORGANIC_DIMENSIONS]
    require(bool(dimensions), f"{label}: no dimension column (page, country, device or date)")
    out = []
    for number, row in rows:
        where = f"{label} row {number}"
        out.append(
            {
                "keys": [row[name] for name in dimensions],
                "clicks": parse_count(row["clicks"], where) if "clicks" in row else None,
                "impressions": parse_count(row["impressions"], where) if "impressions" in row else None,
                "where": where,
            }
        )
    return dimensions, [name for name in ("clicks", "impressions") if name in columns], out


def _read_request(data: dict[str, Any], scope: str, label: str) -> dict[str, Any]:
    request = data["request"]
    require(isinstance(request, dict) and set(data) <= {"siteUrl", "request", "response"}, f"{label}: expected siteUrl, request and response")
    # The API default is "overall", so a request without a scope is not generative AI data.
    actual = request.get("scope", "overall")
    require(actual == scope, f"{label}: the saved request has scope {actual!r}, expected {scope!r}")
    start, end = (
        parse_day(str(request.get(key)), "%Y-%m-%d", f"{label} {key}") for key in ("startDate", "endDate")
    )
    require(start <= end, f"{label}: startDate is after endDate")
    return {"property": data.get("siteUrl"), "search_type": request.get("type", "web"),
            "dimensions": request.get("dimensions"), "start_date": start, "end_date": end,
            "filtered": bool(request.get("dimensionFilterGroups"))}


def _is_json(content: str) -> bool:
    return content.lstrip("\ufeff \t\r\n")[:1] in ("{", "[")


def _has_request(content: str, label: str) -> bool:
    data = read_json(content, label) if _is_json(content) else None
    return isinstance(data, dict) and "request" in data


def _load_source(source: dict[str, Any], scope: str, label: str, mapping, date_format: str, budget) -> dict[str, Any]:
    content = source["content"]
    require(isinstance(content, str) and 0 < len(content) <= MAX_EXPORT_CHARS, f"{label}: supply 1 to {MAX_EXPORT_CHARS} characters")
    given = {key: source[key] for key in ("property", "search_type", "dimensions") if source.get(key) is not None}
    facts: dict[str, Any] = {"start_date": None, "end_date": None}
    if _is_json(content):
        data = read_json(content, label)
        require(isinstance(data, dict), f"{label}: expected a JSON object")
        response = data
        if "request" in data:
            facts = _read_request(data, scope, label)
            response = data.get("response")
        for key, value in given.items():
            require(facts.get(key) in (None, value), f"{label}: {key} {value!r} conflicts with the saved request ({facts.get(key)!r})")
            facts[key] = value
        dimensions = _check_dimensions(facts.get("dimensions"), scope, label)
        metrics = ["clicks", "impressions"]
        rows = _api_rows(response, dimensions, scope, label)
        date_format = "%Y-%m-%d"
    else:
        dimensions, metrics, rows = _csv_rows(content, scope, label, mapping, budget)
        require(given.get("dimensions") in (None, dimensions), f"{label}: the CSV header has dimensions {dimensions}")
        facts.update(given)
    search_type = facts.get("search_type") or "web"
    allowed = GENAI_SEARCH_TYPES if scope == "generativeAi" else VALID_SEARCH_TYPES
    require(search_type in allowed, f"{label}: search type {search_type!r} is not available for scope {scope}; use {list(allowed)}")
    site = facts.get("property")
    require(site is None or isinstance(site, str), f"{label}: the property must be text")
    for number, row in enumerate(rows):
        row["keys"] = [_dimension_value(n, k, date_format, row["where"]) for n, k in zip(dimensions, row["keys"])]
        if budget is not None and number % 1000 == 0:
            budget.check(f"Checking {label}")
    days = [row["keys"][dimensions.index("date")] for row in rows] if "date" in dimensions else []
    first = min([*days, *([facts["start_date"]] if facts["start_date"] else [])], default=None)
    require(
        scope != "generativeAi" or first is None or first >= AI_DATA_START,
        f"{label}: {first} is before {AI_DATA_START}, the first day of generative AI data",
    )
    return {"label": label, "property": site, "property_type": _property_type(site), "search_type": search_type,
            "dimensions": dimensions, "start_date": facts["start_date"], "end_date": facts["end_date"],
            "first_day": first, "filtered": facts.get("filtered", False),
            "metrics": metrics, "rows": rows}


def _sum(data: dict[str, Any], rows: list[dict[str, Any]], key: str) -> int | None:
    """Sum one metric. A metric the file does not have is unknown, also when the file has no rows."""
    return sum(row[key] for row in rows) if key in data["metrics"] else None


def _describe(data: dict[str, Any], sites: dict[str, dict[str, Any]] | None, top: int) -> dict[str, Any]:
    rows = sorted(data["rows"], key=lambda r: (-r["impressions"], r["keys"]))
    clicks, impressions = _sum(data, rows, "clicks"), _sum(data, rows, "impressions")
    info = (sites or {}).get(data["property"], {})
    return {
        **{key: data[key] for key in ("label", "property", "property_type")},
        "platform": info.get("platform"),
        "handle": info.get("handle"),
        **{key: data[key] for key in ("search_type", "dimensions", "start_date", "end_date")},
        "rows": len(rows),
        "clicks": clicks,
        "impressions": impressions,
        "ctr_pct": _ctr_pct(clicks, impressions),
        "top": [{"keys": r["keys"], "clicks": r["clicks"], "impressions": r["impressions"],
                 "ctr_pct": _ctr_pct(r["clicks"], r["impressions"])} for r in rows[:top]],
    }


def _by_page(datasets: list[dict[str, Any]], label: str) -> dict[str, dict[str, int | None]] | None:
    """Sum page rows across files, refusing two files that describe the same traffic."""
    used = [d for d in datasets if "page" in d["dimensions"] and "brandedClassification" not in d["dimensions"]]
    seen = Counter((d["property"], d["search_type"]) for d in used)
    require(
        all(count == 1 for count in seen.values()),
        f"{label}: two page files have the same property and search type, so pages would be counted twice. "
        "Keep one, or state the property and search type of each",
    )
    pages: dict[str, dict[str, int | None]] = {}
    for data in used:
        index = data["dimensions"].index("page")
        for row in data["rows"]:
            total = pages.setdefault(row["keys"][index], {"clicks": 0, "impressions": 0})
            for key in total:
                total[key] = None if total[key] is None or row[key] is None else total[key] + row[key]
    return pages if used else None


def _page_status(cited: bool, clicks: int | None, max_clicks: int) -> str:
    if not cited:
        return "uncited"
    if clicks is None:
        return "cited_clicks_unknown"
    return "cited_unclicked" if clicks <= max_clicks else "cited_clicked"


def join_cited_and_clicked(
    genai: dict[str, dict[str, int | None]] | None,
    bing: dict[str, int] | None,
    organic: dict[str, dict[str, int | None]] | None,
    *,
    max_clicks: int = 0,
    top: int = 50,
) -> dict[str, Any]:
    """Give every known page one status from its AI citations and its organic clicks."""
    sources = [name for name, data in (("bing_ai_citations", bing), ("gsc_generative_ai_impressions", genai)) if data is not None]
    ran = bool(sources) and organic is not None
    rows = []
    for page in sorted({*(genai or {}), *(bing or {}), *(organic or {})}) if ran else ():
        ai, clicks = (genai or {}).get(page, {}), (organic or {}).get(page, {})
        citations = (bing or {}).get(page)
        status = _page_status(bool(citations or ai.get("impressions")), clicks.get("clicks"), max_clicks)
        if status == "uncited" and page not in organic:
            continue  # Listed with zero citations and absent from the click data: there is nothing to act on.
        rows.append(
            {
                "page": page, "status": status, "action": STATUS_ACTIONS[status], "bing_citations": citations,
                "ai_impressions": ai.get("impressions"), "ai_clicks": ai.get("clicks"),
                "organic_clicks": clicks.get("clicks"), "organic_impressions": clicks.get("impressions"),
            }
        )
    counts = Counter(row["status"] for row in rows)
    rows.sort(key=lambda r: (-(r["bing_citations"] or 0), -(r["ai_impressions"] or 0), -(r["organic_impressions"] or 0), r["page"]))
    return {
        "ran": ran,
        "citation_sources": sources,
        "max_clicks": max_clicks,
        "summary": {status: counts[status] for status in STATUS_ACTIONS},
        "pages": [row for status in STATUS_ACTIONS for row in [r for r in rows if r["status"] == status][:top]],
    }


def _query_groups(text: str | None, mapping, budget, top: int) -> dict[str, Any] | None:
    """Summarize AI query groups copied from the Insights report."""
    if text is None:
        return None
    rows, _ = read_export(text, label="query-groups", fields=DATASETS["query-groups"],
                          required=("group", "impressions"), mapping=mapping, budget=budget)
    groups = []
    for number, row in rows:
        where = f"query-groups row {number}"
        require(bool(row["group"]), f"{where}: the query group is empty")
        raw = row.get("impression_share", "")
        share = re.sub(r"\s", "", raw).replace("\u2013", "-")
        share = re.sub(r"^([0-9]+)%-", r"\1-", share)
        require(share in ("", "-", *SHARE_RANGES), f"{where}: impression share {raw[:20]!r} is not one of the ranges {SHARE_RANGES}")
        groups.append({"group": row["group"], "impressions": parse_count(row["impressions"], where),
                       "impression_share_range": share if share in SHARE_RANGES else None})
    groups.sort(key=lambda g: (-g["impressions"], g["group"]))
    ranges = []
    for name in (*SHARE_RANGES, RANGE_NOT_SHOWN):
        members = [g for g in groups if (g["impression_share_range"] or RANGE_NOT_SHOWN) == name]
        ranges.append({"range": name, "groups": len(members), "impressions": sum(g["impressions"] for g in members)})
    return {"total": len(groups), "ranges": ranges, "groups": groups[:top]}


def _branded(organic: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for data in organic:
        if "brandedClassification" not in data["dimensions"]:
            continue
        index = data["dimensions"].index("brandedClassification")
        for name in VALID_BRANDED_CLASSIFICATIONS:
            rows = [row for row in data["rows"] if row["keys"][index] == name]
            clicks, impressions = _sum(data, rows, "clicks"), _sum(data, rows, "impressions")
            out.append({"source": data["label"], "classification": name, "clicks": clicks, "impressions": impressions,
                        "ctr_pct": _ctr_pct(clicks, impressions or 0)})
    return out


def _warnings(genai, organic, sites, gap, cited: set[str], clicked: set[str]) -> list[str]:
    out = []
    if sites is not None:
        absent = sorted({d["property"] for d in (*genai, *organic) if d["property"] and d["property"] not in sites})
        if absent:
            out.append(f"Not in the supplied sites.list response: {', '.join(absent)}")
    for data in (*genai, *organic):
        if data["filtered"]:
            out.append(f"{data['label']}: the saved request has filters, so its rows and totals cover only part of the property.")
        if "brandedClassification" in data["dimensions"] and data["first_day"] and data["first_day"] < BRANDED_DATA_START:
            out.append(f"{data['label']}: branded data starts on {BRANDED_DATA_START}, so the first part of this period is missing.")
    if not gap["ran"]:
        out.append("The cited-versus-clicked join did not run. It needs a page-level overall export and page-level citations or AI impressions.")
        return out
    windows = {(d["start_date"], d["end_date"]) for d in (*genai, *organic)}
    if len(windows - {(None, None)}) > 1:
        out.append("The files cover different date ranges, so citations and clicks are not from the same period.")
    elif "bing_ai_citations" in gap["citation_sources"] or (None, None) in windows:
        out.append("The date ranges could not be compared, because CSV files do not state theirs. Export the same period from every source.")
    if not cited & clicked:
        out.append("The citation and click files have no page in common. Check that they use the same host, protocol and URL form.")
    extra = sorted({d["search_type"] for d in genai} - {d["search_type"] for d in organic})
    if extra:
        out.append(f"No overall clicks were supplied for search type(s): {', '.join(extra)}")
    return out


def analyze_gsc_genai(
    genai: list[dict[str, Any]],
    *,
    organic: list[dict[str, Any]] | None = None,
    bing_pages_csv: str | None = None,
    query_groups_csv: str | None = None,
    sites_json: str | None = None,
    column_map: list[dict[str, str]] | None = None,
    max_clicks: int = 0,
    date_format: str = "%Y-%m-%d",
    top: int = 50,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Summarize generative AI performance files and join them with Bing citations and organic clicks.

    Each source is ``{"content": CSV or JSON text}`` with optional ``property``, ``search_type``
    and ``dimensions``.
    """
    organic = organic or []
    require(1 <= len(genai) <= MAX_SOURCES, f"Supply between 1 and {MAX_SOURCES} generative AI files")
    require(len(organic) <= MAX_SOURCES, f"Supply at most {MAX_SOURCES} organic files")
    require(type(max_clicks) is int and 0 <= max_clicks <= MAX_COUNT, "max_clicks must be a non-negative integer")
    check_top(top)
    optional = {"organic": organic, "bing-pages": bing_pages_csv, "query-groups": query_groups_csv}
    mapping = group_column_map(column_map, DATASETS, {"genai", *(name for name, value in optional.items() if value)})
    sites = _read_sites(sites_json)

    def load(sources, scope, name):
        return [_load_source(item, scope, f"{name}[{i}]", mapping.get(name, []), date_format, budget)
                for i, item in enumerate(sources, start=1)]

    ai_data, organic_data = load(genai, "generativeAi", "genai"), load(organic, "overall", "organic")
    for data in organic_data:
        require({"page", "brandedClassification"} & set(data["dimensions"]),
                f"{data['label']}: an organic file needs a page or brandedClassification dimension")
    bing = None
    if bing_pages_csv is not None:
        bing, _ = read_page_citations(bing_pages_csv, label="bing-pages", fields=DATASETS["bing-pages"],
                                      mapping=mapping.get("bing-pages", []), budget=budget)
    ai_pages, organic_pages = _by_page(ai_data, "genai"), _by_page(organic_data, "organic")
    gap = join_cited_and_clicked(ai_pages, bing, organic_pages, max_clicks=max_clicks, top=top)
    return {
        "ok": True,
        "schema": GSC_GENAI_SCHEMA,
        "source": "google_search_console_generative_ai_offline",
        "datasets": [_describe(data, sites, top) for data in ai_data],
        "query_groups": _query_groups(query_groups_csv, mapping.get("query-groups", []), budget, top),
        "branded": _branded(organic_data),
        "gap": gap,
        "warnings": _warnings(ai_data, organic_data, sites, gap, {*(ai_pages or {}), *(bing or {})}, set(organic_pages or {})),
        "notes": list(NOTES),
    }


def render_markdown(report: dict[str, Any]) -> str:
    gap, groups = report["gap"], report["query_groups"]
    lines = [
        "# Search Console Generative AI Report",
        *markdown_table(
            "Generative AI performance",
            ["Property", "Platform", "Search type", "Dimensions", "Clicks", "Impressions", "CTR %"],
            [[d["property"], d["platform"], d["search_type"], ", ".join(d["dimensions"]), d["clicks"], d["impressions"], d["ctr_pct"]]
             for d in report["datasets"]],
        ),
    ]
    for data in report["datasets"]:
        lines += markdown_table(
            f"Top rows of {data['label']}", [*data["dimensions"], "Clicks", "Impressions", "CTR %"],
            [[*r["keys"], r["clicks"], r["impressions"], r["ctr_pct"]] for r in data["top"]],
        )
    if groups:
        lines += markdown_table("AI query groups by impression share", ["Range", "Groups", "Impressions"],
                                [[r["range"], r["groups"], r["impressions"]] for r in groups["ranges"]])
        lines += markdown_table("Top AI query groups", ["Group", "Impressions", "Impression share"],
                                [[g["group"], g["impressions"], g["impression_share_range"]] for g in groups["groups"]])
    lines += markdown_table("Branded and non-branded (overall)", ["Class", "Clicks", "Impressions", "CTR %"],
                            [[b["classification"], b["clicks"], b["impressions"], b["ctr_pct"]] for b in report["branded"]])
    if gap["ran"]:
        lines += markdown_table("Cited versus clicked", ["Status", "Pages", "Next step"],
                                [[s, n, STATUS_ACTIONS[s]] for s, n in gap["summary"].items()])
        lines += markdown_table(
            "Pages", ["Page", "Status", "Bing citations", "AI impressions", "Organic clicks", "Organic impressions"],
            [[p["page"], p["status"], p["bing_citations"], p["ai_impressions"], p["organic_clicks"], p["organic_impressions"]]
             for p in gap["pages"]],
        )
    lines += ["", "## Notes", "", *(f"- {md(text)}" for text in (*report["warnings"], *report["notes"]))]
    return "\n".join(lines) + "\n"


def render_csv(report: dict[str, Any]) -> str:
    header = ["page", "status", "action", "bing_citations", "ai_impressions", "ai_clicks", "organic_clicks", "organic_impressions"]
    return csv_table(header, [[page[key] for key in header] for page in report["gap"]["pages"]])


def analyze_gsc_genai_mcp(
    *,
    genai: list[dict[str, Any]],
    organic: list[dict[str, Any]] | None = None,
    bing_pages_csv: str | None = None,
    query_groups_csv: str | None = None,
    sites_json: str | None = None,
    column_map: list[dict[str, str]] | None = None,
    max_clicks: int = 0,
    date_format: str = "%Y-%m-%d",
    top: int = 50,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Bounded offline MCP entry point."""
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    report = analyze_gsc_genai(
        genai, organic=organic, bing_pages_csv=bing_pages_csv, query_groups_csv=query_groups_csv,
        sites_json=sites_json, column_map=column_map, max_clicks=max_clicks, date_format=date_format, top=top, budget=budget,
    )
    budget.check("Rendering the generative AI report")
    return report


def _parse_source_argument(spec: str) -> tuple[Path, str | None]:
    """Read ``PATH`` or ``PROPERTY=PATH``."""
    if "=" in spec and spec.startswith(("https://", "http://", "sc-domain:", PLATFORM_PREFIX)):
        site, _, path = spec.rpartition("=")
        return Path(path), site
    return Path(spec), None


class _SourceAction(argparse.Action):
    """Start a source. The options that follow it describe that file only."""

    def __call__(self, parser, namespace, values, _option=None):
        path, site = _parse_source_argument(values)
        namespace.current_source = {"path": path, "property": site}
        setattr(namespace, self.dest, [*getattr(namespace, self.dest), namespace.current_source])


class _SourceDetailAction(argparse.Action):
    """Attach a value to the --genai or --organic file before it."""

    def __call__(self, parser, namespace, values, option_string=None):
        source = getattr(namespace, "current_source", None)
        if source is None:
            parser.error(f"{option_string} must follow the --genai or --organic file it describes")
        if self.dest in source:
            parser.error(f"{option_string} is given twice for one file")
        source[self.dest] = values


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--genai", action=_SourceAction, default=[], required=True, metavar="[PROPERTY=]PATH",
                        help="Generative AI CSV download or saved API JSON (repeatable)")
    parser.add_argument("--organic", action=_SourceAction, default=[], metavar="[PROPERTY=]PATH",
                        help="Overall Search Console CSV or saved API JSON with pages or brandedClassification (repeatable)")
    parser.add_argument("--bing-pages", type=Path, help="Bing AI Performance pages CSV export to join")
    parser.add_argument("--query-groups", type=Path, help="CSV you filled from the Insights report: Query group, Impressions, Impression share")
    parser.add_argument("--sites", type=Path, help="Saved sites.list API response, to name platform properties")
    parser.add_argument("--search-type", action=_SourceDetailAction, choices=VALID_SEARCH_TYPES, default=argparse.SUPPRESS,
                        help="Search type of the --genai or --organic file before it (default: the saved request, or web)")
    parser.add_argument("--dimensions", action=_SourceDetailAction, default=argparse.SUPPRESS,
                        help="Comma-separated dimensions of the saved API response before it, if it lacks its request")
    parser.add_argument("--map", action="append", default=[], metavar="DATASET:FIELD=HEADER",
                        help="Name a column the parser does not recognize, or drop it with DATASET:ignore=HEADER (repeatable)")
    parser.add_argument("--max-clicks", type=int, default=0, help="Highest click count still treated as unclicked (default: 0)")
    parser.add_argument("--date-format", default="%Y-%m-%d", help="strptime format of CSV dates (default: %%Y-%%m-%%d)")
    parser.add_argument("--top", type=int, default=50, help=f"Maximum rows per table and per status (1-{MAX_TOP}, default: 50)")
    report_options(parser, csv=True)


def run(args: argparse.Namespace) -> int:
    paths: list[Path] = []
    typed = any("search_type" in source for source in (*args.genai, *args.organic))

    def load(source: dict[str, Any], label: str) -> dict[str, Any]:
        paths.append(source["path"])
        content = read_input(source["path"])
        dimensions = source.get("dimensions")
        require(
            not typed or "search_type" in source or _has_request(content, label),
            f"{label}: --search-type describes only the file before it. State it for every file without a saved request",
        )
        return {"content": content, "property": source["property"], "search_type": source.get("search_type"),
                "dimensions": None if dimensions is None else [d.strip() for d in dimensions.split(",")]}

    def optional(path: Path | None) -> str | None:
        if path is None:
            return None
        paths.append(path)
        return read_input(path)

    report = analyze_gsc_genai(
        [load(source, f"genai[{i}]") for i, source in enumerate(args.genai, start=1)],
        organic=[load(source, f"organic[{i}]") for i, source in enumerate(args.organic, start=1)],
        bing_pages_csv=optional(args.bing_pages),
        query_groups_csv=optional(args.query_groups),
        sites_json=optional(args.sites),
        column_map=[parse_map_argument(spec) for spec in args.map],
        max_clicks=args.max_clicks,
        date_format=args.date_format,
        top=args.top,
    )
    emit(args, report, render_markdown(report), csv=render_csv(report), inputs=tuple(paths))
    return 0
