"""Strict, offline readers shared by the Bing AI Performance and Search Console commands.

Neither vendor publishes the header row of its CSV download. The readers therefore accept only
listed names, refuse any other column by name, and let the user map or ignore a column explicitly.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .backlink_gap import _csv_safe, _detect_delimiter, _norm_header
from .common import DeadlineBudget, decode_json, read_text, require, validate_no_linked_ancestors

MAX_EXPORT_CHARS = 1_000_000
MAX_EXPORT_ROWS = 50_000
MAX_CELL_CHARS = 4_096
MAX_COLUMN_MAPS = 40
MAX_TOP = 500
IGNORE_FIELD = "ignore"

_COUNT_RE = re.compile(r"[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4}")
_DATE_FORMAT_HINT = "Use YYYY-MM-DD or pass --date-format (for example %m/%d/%Y)"

COLUMN_MAP_SCHEMA: dict[str, Any] = {
    "type": "array",
    "maxItems": MAX_COLUMN_MAPS,
    "items": {
        "type": "object",
        "properties": {
            "dataset": {"type": "string", "minLength": 1, "maxLength": 40},
            "field": {"type": "string", "minLength": 1, "maxLength": 40},
            "header": {"type": "string", "minLength": 1, "maxLength": 200, "pattern": r"\S"},
        },
        "required": ["dataset", "field", "header"],
        "additionalProperties": False,
    },
}


def parse_map_argument(spec: str) -> dict[str, str]:
    """Read one ``DATASET:FIELD=HEADER`` command-line value."""
    dataset, colon, rest = spec.partition(":")
    field, equals, header = rest.partition("=")
    require(
        all(part.strip() for part in (dataset, colon, field, equals, header)),
        f"--map expects DATASET:FIELD=HEADER, got {spec!r}",
    )
    return {"dataset": dataset.strip(), "field": field.strip(), "header": header.strip()}


def group_column_map(
    entries: list[dict[str, str]] | None, datasets: dict[str, dict[str, tuple[str, ...]]], supplied: set[str]
) -> dict[str, list[tuple[str, str]]]:
    """Check mapping entries and group them by dataset."""
    grouped: dict[str, list[tuple[str, str]]] = {}
    require(len(entries or []) <= MAX_COLUMN_MAPS, f"At most {MAX_COLUMN_MAPS} column mappings are allowed")
    for entry in entries or []:
        dataset, field = entry["dataset"], entry["field"]
        require(dataset in datasets, f"Unknown dataset {dataset!r} in column map; use one of {sorted(datasets)}")
        require(dataset in supplied, f"Column map names {dataset!r}, but that export was not supplied")
        require(
            field == IGNORE_FIELD or field in datasets[dataset],
            f"Unknown field {field!r} for {dataset!r}; use one of {sorted(datasets[dataset])} or {IGNORE_FIELD!r}",
        )
        grouped.setdefault(dataset, []).append((field, entry["header"]))
    return grouped


def _clean_cell(raw: str) -> str:
    return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", raw).split())


def _map_header(
    header: list[str], fields: dict[str, tuple[str, ...]], mapping: list[tuple[str, str]], label: str
) -> dict[str, int]:
    names = [_norm_header(name) for name in header]
    repeated = sorted({name for name in names if names.count(name) > 1})
    require(not repeated, f"{label}: column appears more than once: {repeated}")
    columns: dict[str, int] = {}
    ignored: set[int] = set()
    for field, wanted in mapping:
        key = _norm_header(wanted)
        require(key in names, f"{label}: mapped column {wanted!r} is not in the header {header}")
        if field == IGNORE_FIELD:
            ignored.add(names.index(key))
            continue
        require(field not in columns, f"{label}: field {field!r} is mapped more than once")
        columns[field] = names.index(key)
    unknown = []
    for index, name in enumerate(names):
        if index in ignored or index in columns.values():
            continue
        field = next((f for f, aliases in fields.items() if name in aliases), None)
        if field is None:
            unknown.append(header[index].strip())
            continue
        require(field not in columns, f"{label}: more than one column supplies {field!r}")
        columns[field] = index
    require(
        not unknown,
        f"{label}: unrecognized column(s) {unknown}. Recognized fields: {sorted(fields)}. "
        "Name the meaning with --map DATASET:FIELD=HEADER, or drop a column with --map DATASET:ignore=HEADER",
    )
    return columns


def read_export(
    text: str,
    *,
    label: str,
    fields: dict[str, tuple[str, ...]],
    required: tuple[str, ...],
    mapping: list[tuple[str, str]],
    budget: DeadlineBudget | None = None,
) -> tuple[list[tuple[int, dict[str, str]]], dict[str, str]]:
    """Return ``(numbered rows, {field: original header})`` for one CSV export."""
    require(isinstance(text, str) and bool(text.strip()), f"{label}: the file is empty")
    require(len(text) <= MAX_EXPORT_CHARS, f"{label}: the file exceeds {MAX_EXPORT_CHARS} characters")
    require(not text.startswith("PK\x03\x04"), f"{label}: this is an Excel or ZIP file. Export or extract the CSV")
    require("\x00" not in text, f"{label}: the file contains NUL characters")
    text = text.removeprefix("\ufeff").lstrip("\r\n")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_detect_delimiter(text.splitlines()[0]), strict=True)
    rows: list[tuple[int, dict[str, str]]] = []
    try:
        header = next(reader)
        columns = _map_header(header, fields, mapping, label)
        missing = [field for field in required if field not in columns]
        require(not missing, f"{label}: missing required field(s) {missing}; the header is {header}")
        for number, cells in enumerate(reader, start=2):
            if not any(cell.strip() for cell in cells):
                continue
            require(len(rows) < MAX_EXPORT_ROWS, f"{label}: the file exceeds {MAX_EXPORT_ROWS} rows")
            require(
                len(cells) == len(header),
                f"{label} row {number}: expected {len(header)} columns, got {len(cells)}",
            )
            require(max(map(len, cells)) <= MAX_CELL_CHARS, f"{label} row {number}: a cell is too long")
            rows.append((number, {field: _clean_cell(cells[index]) for field, index in columns.items()}))
            if budget is not None and number % 1000 == 0:
                budget.check(f"Reading {label}")
    except csv.Error as exc:
        raise ValueError(f"{label}: invalid CSV: {exc}") from exc
    return rows, {field: _clean_cell(header[index]) for field, index in columns.items()}


def read_input(path: Path) -> str:
    """Read one input file, refusing a linked file or directory like the other commands."""
    return read_text(validate_no_linked_ancestors(path, role="input"))


def read_json(text: str, label: str) -> Any:
    """Decode saved API JSON, turning excessive nesting into an ordinary input error."""
    require(len(text) <= MAX_EXPORT_CHARS, f"{label}: the file exceeds {MAX_EXPORT_CHARS} characters")
    try:
        return decode_json(text.removeprefix("\ufeff"), label)
    except RecursionError as exc:
        raise ValueError(f"{label}: the JSON is nested too deeply") from exc


def parse_count(raw: str, where: str) -> int:
    require(
        _COUNT_RE.fullmatch(raw) is not None,
        f"{where}: {raw[:40]!r} is not a whole number (digits, with optional comma thousands separators)",
    )
    return int(raw.replace(",", ""))


def parse_day(raw: str, date_format: str, where: str) -> str:
    try:
        day = dt.datetime.strptime(raw, date_format).date()
    except (ValueError, re.error) as exc:
        raise ValueError(f"{where}: {raw[:40]!r} does not match the date format {date_format!r}. {_DATE_FORMAT_HINT}") from exc
    # A format without a year silently yields 1900.
    require(day.year >= 2000, f"{where}: {raw[:40]!r} has no usable year. {_DATE_FORMAT_HINT}")
    return day.isoformat()


def canonical_page(raw: str, where: str) -> str:
    """Normalize scheme, host, default port and fragment. Path and query are left as exported."""
    try:
        parts = urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError as exc:
        raise ValueError(f"{where}: invalid page URL") from exc
    scheme = parts.scheme.lower()
    require(scheme in ("http", "https") and bool(host), f"{where}: expected an http(s) page URL, got {raw[:80]!r}")
    require("@" not in parts.netloc, f"{where}: page URL must not contain credentials")
    host = f"[{host}]" if ":" in host else host
    netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port}"
    return f"{scheme}://{netloc}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")


def check_top(top: int) -> None:
    require(type(top) is int and 1 <= top <= MAX_TOP, f"top must be an integer between 1 and {MAX_TOP}")


def read_page_citations(
    text: str, *, label: str, fields: dict[str, tuple[str, ...]], mapping: list[tuple[str, str]],
    budget: DeadlineBudget | None = None,
) -> tuple[dict[str, int], dict[str, str]]:
    """Read a Bing AI Performance page export into citations per normalized page."""
    rows, columns = read_export(
        text, label=label, fields=fields, required=("page", "citations"), mapping=mapping, budget=budget
    )
    pages: dict[str, int] = {}
    for number, row in rows:
        where = f"{label} row {number}"
        page = canonical_page(row["page"], where)
        pages[page] = pages.get(page, 0) + parse_count(row["citations"], where)
    return pages, columns


def csv_table(header: list[str], rows: list[list[Any]]) -> str:
    """Render CSV with formula cells neutralized."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    writer.writerows([[_csv_safe(cell) if isinstance(cell, str) else cell for cell in row] for row in rows])
    return buf.getvalue()
