"""Audit Search Console CTR deficits and estimate SERP snippet widths.

Pagination limits the double-serialized MCP JSON-RPC frame to 2_000_000 bytes
by default. All three result collections share one advancing cursor.
"""

from __future__ import annotations

import argparse
import csv
from decimal import Decimal, InvalidOperation
import html
import importlib.resources
import json
import math
import pathlib
import re
import sys
import unicodedata
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    DeadlineExceededError,
    distinct,
    pretty,
    publish,
    validate_no_linked_ancestors,
)
from .contract_validator import validate_artifact
from .gsc import query_warnings, transition_metadata

CTR_AUDIT_SCHEMA = "geo-seo-kit.ctr-audit.v1"
MCP_CTR_AUDIT_TOOL_NAME = "aeo_audit_serp_ctr"

__all__ = [
    "CTR_AUDIT_SCHEMA",
    "MCP_AUDIT_SERP_CTR_INPUT_SCHEMA",
    "run_ctr_audit",
    "audit_serp_ctr_mcp",
    "configure",
    "run",
    "DeadlineExceededError",
]

DEFAULT_LIMIT = 500
MIN_LIMIT = 1
MAX_LIMIT = 1000
DEFAULT_OFFSET = 0
DEFAULT_MAX_RESPONSE_BYTES = 2_000_000  # Measured on EXACT double-serialized ASCII MCP JSON-RPC wire frame (< 2,097,152 B)
MIN_RESPONSE_BYTES = 4_096
MIN_MAX_POSITION = 1.0
MAX_MAX_POSITION = 100.0


def _mcp_wire_frame_bytes(payload: dict[str, Any]) -> int:
    """Measure exact UTF-8 byte length of the double-serialized ASCII MCP JSON-RPC wire envelope.

    Reserves `"\\u0001" * 256` (256 UTF-8 bytes) for JSON-RPC `id`, which expands to
    `256 * 6 = 1,536` escaped ASCII content bytes under RFC 8259 / `ensure_ascii=True` — the
    mathematically proven 6x exact supremum across ALL possible 256-byte UTF-8 string IDs
    (1-byte ASCII control chars expand 6x, whereas 2/3/4-byte UTF-8 chars expand at most 3x:
    `"\\u00e9" * 128` [768 B], `"猫" * 85 + "a"` [511 B], `"x" * 256` [256 B]).
    """
    inner = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    envelope = {
        "jsonrpc": "2.0",
        "id": "\u0001" * 256,
        "result": {
            "content": [{"type": "text", "text": inner}],
            "isError": False,
        },
    }
    size = len(json.dumps(envelope, ensure_ascii=True, separators=(",", ":")))
    # The longer supported delimiter also covers newline-delimited clients.
    return size + len(f"Content-Length: {size}\r\n\r\n")


DEFAULT_MIN_IMPRESSIONS = 50
DEFAULT_MAX_POSITION = 20.0
DEFAULT_DEFICIT_RATIO = 0.65
DEFAULT_MIN_MISSED_CLICKS = 0.0
DEFAULT_INCLUDE_SNIPPET_ISSUES = True
CTR_MISMATCH_TOLERANCE = 0.01

DEFAULT_DESKTOP_TITLE_WARN_PX = 560.0
DEFAULT_DESKTOP_TITLE_TRUNCATE_PX = 600.0
DEFAULT_TITLE_TOO_SHORT_PX = 180.0
DEFAULT_DESKTOP_DESC_WARN_PX = 990.0
DEFAULT_DESKTOP_DESC_TRUNCATE_PX = 1050.0
DEFAULT_DESC_TOO_SHORT_PX = 320.0

TRACKING_PARAM_PREFIXES = ("utm_",)
TRACKING_PARAM_EXACT = frozenset({"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "ref"})

MCP_AUDIT_SERP_CTR_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "minItems": 1,
            "maxItems": 5_000,
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": ["string", "null"], "maxLength": 2048},
                    "query": {"type": ["string", "null"], "maxLength": 512},
                    "clicks": {"type": "number", "minimum": 0},
                    "impressions": {"type": "number", "minimum": 0},
                    "ctr": {"type": ["number", "string", "null"]},
                    "position": {"type": ["number", "null"], "minimum": 0},
                    "scope": {"type": ["string", "null"], "maxLength": 64},
                    "page_clicks": {"type": "integer", "minimum": 0},
                },
                "required": ["clicks", "impressions"],
                "additionalProperties": False,
            },
        },
        "pages": {
            "type": "array",
            "minItems": 0,
            "maxItems": 2_000,
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1, "maxLength": 2048},
                    "title": {"type": ["string", "null"], "maxLength": 1024},
                    "meta_description": {"type": ["string", "null"], "maxLength": 2048},
                    "html": {"type": ["string", "null"], "maxLength": 512_000},
                    "category": {"type": ["string", "null"], "maxLength": 128},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
        "transition_kind": {"type": "string", "enum": ["domain", "url"]},
        "pre_window_end": {"type": "string", "maxLength": 10},
        "post_window_start": {"type": "string", "maxLength": 10},
        "min_impressions": {"type": "integer", "minimum": 1, "maximum": 1_000_000},
        "max_position": {"type": "number", "minimum": 1.0, "maximum": 100.0},
        "deficit_ratio": {"type": "number", "minimum": 0.01, "maximum": 1.0},
        "min_missed_clicks": {"type": "number", "minimum": 0.0, "maximum": 1_000_000.0},
        "include_snippet_issues": {"type": "boolean"},
        "limit": {"type": "integer", "minimum": MIN_LIMIT, "maximum": MAX_LIMIT},
        "offset": {"type": "integer", "minimum": 0, "maximum": 100_000},
        "summary_only": {"type": "boolean"},
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
    "required": ["rows"],
    "additionalProperties": False,
}


class SchemaValidationError(ValueError):
    """Raised when an MCP tool payload violates its strict JSON Schema contract."""


def validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    """Strict pure-stdlib JSON Schema validator supporting additionalProperties: False."""
    expected_type = schema.get("type")
    if expected_type is not None:
        allowed_types = expected_type if isinstance(expected_type, list) else [expected_type]
        matched = False
        for t in allowed_types:
            if t == "null" and value is None:
                matched = True
            elif t == "boolean" and isinstance(value, bool):
                matched = True
            elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
                matched = True
            elif t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                if not math.isfinite(float(value)):
                    raise SchemaValidationError(f"{path}: non-finite number")
                matched = True
            elif t == "string" and isinstance(value, str):
                matched = True
            elif t == "array" and isinstance(value, list):
                matched = True
            elif t == "object" and isinstance(value, dict):
                matched = True
        if not matched:
            raise SchemaValidationError(f"{path}: expected type {expected_type!r}, got {type(value).__name__}")

    if value is None:
        return

    if "enum" in schema and value not in schema["enum"]:
        raise SchemaValidationError(f"{path}: value {value!r} not in enum {schema['enum']!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            raise SchemaValidationError(f"{path}: string length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            raise SchemaValidationError(f"{path}: string length {len(value)} > maxLength {schema['maxLength']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and float(value) < float(schema["minimum"]):
            raise SchemaValidationError(f"{path}: value {value} < minimum {schema['minimum']}")
        if "maximum" in schema and float(value) > float(schema["maximum"]):
            raise SchemaValidationError(f"{path}: value {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            raise SchemaValidationError(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise SchemaValidationError(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                validate_json_schema(item, item_schema, f"{path}[{idx}]")

    if isinstance(value, dict):
        props = schema.get("properties") or {}
        req = schema.get("required") or []
        for rkey in req:
            if rkey not in value:
                raise SchemaValidationError(f"{path}: missing required property {rkey!r}")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value.keys()) - set(props.keys()))
            if extra:
                raise SchemaValidationError(f"{path}: unexpected additionalProperties {extra}")
        for k, v in value.items():
            if k in props:
                validate_json_schema(v, props[k], f"{path}.{k}")


class _HeadMetaParser(HTMLParser):
    """Extract <title> and <meta name='description'> from raw HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._title_parts: list[str] = []
        self.meta_description: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "title" and not self._title_parts:
            self._in_title = True
        elif t == "meta" and not self.meta_description:
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if attr_map.get("name", "").strip(" \t\r\n\f\v").lower() == "description":
                self.meta_description = attr_map.get("content", "").strip(" \t\r\n\f\v")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)

    @property
    def title(self) -> str:
        return _normalize_serp_text("".join(self._title_parts))


def canonicalize_url(raw_url: str, *, normalize_scheme: bool = True) -> str:
    """Canonicalize a URL for deterministic GSC <-> pages join."""
    u = (raw_url or "").strip()
    if not u:
        return ""
    if u.startswith("/"):
        parsed = urlsplit(u)
        path = re.sub(r"/{2,}", "/", parsed.path or "/")
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return path
    parsed = urlsplit(u)
    orig_scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (orig_scheme == "https" and port == 443) or (orig_scheme == "http" and port == 80):
        port = None
    scheme = "https" if (normalize_scheme and orig_scheme == "http") else orig_scheme
    netloc = f"{host}:{port}" if port else host
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAM_EXACT
        and not any(k.lower().startswith(p) for p in TRACKING_PARAM_PREFIXES)
    ]
    filtered_q.sort()
    query = urlencode(filtered_q)
    return urlunsplit((scheme, netloc, path, query, ""))


def load_ctr_curve(path: pathlib.Path | str | None = None) -> dict[str, Any]:
    source = (
        validate_no_linked_ancestors(path, role="CTR curve")
        if path is not None
        else importlib.resources.files("parapro_aeo") / "data" / "ctr_curve_default.json"
    )
    data = json.loads(source.read_text(encoding="utf-8"))
    validate_artifact("ctr-curve.v1", data)
    return {**data, "_loaded_from": source.name}


def load_font_widths(path: pathlib.Path | str | None = None) -> dict[str, Any]:
    source = (
        validate_no_linked_ancestors(path, role="font widths")
        if path is not None
        else importlib.resources.files("parapro_aeo") / "data" / "serp_font_widths.json"
    )
    data = json.loads(source.read_text(encoding="utf-8"))
    validate_artifact("serp-font-widths.v1", data)
    return {**data, "_loaded_from": source.name}


def _extract_curve_ctr_fraction(entry: Any, key_label: str) -> float:
    """Normalize a curve position value to canonical [0.0, 1.0] fraction."""
    if isinstance(entry, dict):
        if "expected_ctr" in entry:
            val = float(entry["expected_ctr"])
        elif "expected_ctr_pct" in entry:
            val = float(entry["expected_ctr_pct"]) / 100.0
        else:
            raise ValueError(f"CTR curve position {key_label} missing 'expected_ctr'")
    elif isinstance(entry, (int, float)) and not isinstance(entry, bool):
        val = float(entry)
    else:
        raise ValueError(f"CTR curve position {key_label} must be number or object")
    if not math.isfinite(val) or val < 0.0 or val > 1.0:
        raise ValueError(f"CTR curve position {key_label} expected_ctr={val} out of canonical [0.0, 1.0] range")
    return val


def expected_ctr_for_position(position: float, curve: dict[str, Any]) -> float:
    """Return expected CTR as canonical [0.0, 1.0] fraction for a given average SERP position."""
    if position <= 0 or math.isnan(position) or math.isinf(position):
        raise ValueError(f"Invalid SERP position: {position}")
    pos_map: dict[int, float] = {}
    for k, v in curve["positions"].items():
        idx = int(k)
        pos_map[idx] = _extract_curve_ctr_fraction(v, str(k))
    if not pos_map:
        raise ValueError("CTR curve contains no position entries")
    min_p = min(pos_map)
    max_p = max(pos_map)
    if position <= min_p:
        return round(pos_map[min_p], 6)
    if position >= max_p:
        tail = curve.get("tail_beyond_20") or {}
        decay = float(tail.get("decay_per_position", 0.92))
        if "min_expected_ctr" in tail:
            floor = float(tail["min_expected_ctr"])
        elif "min_expected_ctr_pct" in tail:
            floor = float(tail["min_expected_ctr_pct"]) / 100.0
        else:
            floor = 0.0015
        return round(max(floor, pos_map[max_p] * (decay ** (position - max_p))), 6)
    lo = int(math.floor(position))
    hi = int(math.ceil(position))
    if lo == hi:
        return round(pos_map[lo], 6)
    while lo not in pos_map and lo > min_p:
        lo -= 1
    while hi not in pos_map and hi < max_p:
        hi += 1
    if lo == hi:
        return round(pos_map[lo], 6)
    frac = (position - lo) / (hi - lo)
    return round(pos_map[lo] + frac * (pos_map[hi] - pos_map[lo]), 6)


_ASCII_WS_RUN_RE = re.compile(r"[ \t\r\n\f\v]+")


def _normalize_serp_text(text: str) -> str:
    """Collapse HTML ASCII whitespace only, preserving exotic Unicode whitespace (U+3000, U+2003) for glyph checks."""
    return _ASCII_WS_RUN_RE.sub(" ", html.unescape(text or "")).strip(" \t\r\n\f\v")


def _is_calibrated_width_char(ch: str, table: dict[str, float]) -> bool:
    """Return True iff ch is explicitly present in the 111-glyph `serp_font_widths.json` table.

    Zero blanket script or East_Asian_Width ('W'/'F') shortcuts: ANY character outside the
    explicit calibrated glyph table (including CJK ideographs, Hangul, fullwidth forms like
    `猫`, `漢`, `龘`, `한`, `Ａ`, accented Latin, Arabic, Thai, Devanagari, Greek, and ZWJ/emoji)
    is marked uncalibrated (`width_confidence = "low"`).
    """
    return ch in table


def estimate_serp_width_detail(
    text: str,
    widths_cfg: dict[str, Any],
    *,
    kind: str = "title",
) -> dict[str, Any]:
    """Estimate approximate rendered SERP pixel width with explicit width_confidence ('high' | 'low')."""
    norm = _normalize_serp_text(text)
    if not norm:
        return {
            "width_px": 0.0,
            "width_confidence": "high",
            "uncalibrated_char_count": 0,
            "advisory_note": None,
        }
    table_key = "title_20px_arial" if kind == "title" else "desc_14px_arial"
    fallback_key = "title_20px" if kind == "title" else "desc_14px"
    table: dict[str, float] = widths_cfg[table_key]
    fb_cfg = widths_cfg.get("fallback_width_px") or {}
    fallback_px = float(fb_cfg.get(fallback_key, 11.11 if kind == "title" else 7.78))
    wide_mult = float(fb_cfg.get("wide_cjk_multiplier", 1.8))

    total = 0.0
    uncalibrated_count = 0
    for ch in norm:
        if not _is_calibrated_width_char(ch, table):
            uncalibrated_count += 1
        if ch in table:
            total += float(table[ch])
        else:
            eaw = unicodedata.east_asian_width(ch)
            total += fallback_px * wide_mult if eaw in ("W", "F") else fallback_px

    confidence = "low" if uncalibrated_count > 0 else "high"
    advisory_note = (
        f"Low width confidence for {kind}: {uncalibrated_count} character(s) are not explicitly calibrated "
        f"in serp_font_widths.json (e.g., CJK/Hangul/fullwidth, accented Latin, Arabic, Thai, Devanagari, Greek, or ZWJ/emoji); "
        f"verify truncation directly in a rendered browser."
        if confidence == "low"
        else None
    )
    return {
        "width_px": round(total, 2),
        "width_confidence": confidence,
        "uncalibrated_char_count": uncalibrated_count,
        "advisory_note": advisory_note,
    }


def estimate_serp_width_px(
    text: str,
    widths_cfg: dict[str, Any],
    *,
    kind: str = "title",
) -> float:
    """Estimate approximate rendered SERP pixel width using additive Arial glyph widths."""
    return float(estimate_serp_width_detail(text, widths_cfg, kind=kind)["width_px"])


def _parse_number(val: Any) -> float:
    if isinstance(val, bool):
        raise ValueError(f"Expected numeric value, got bool: {val!r}")
    if isinstance(val, (int, float)):
        f = float(val)
        if not math.isfinite(f):
            raise ValueError(f"Non-finite number: {val!r}")
        return f
    s = str(val or "").strip().replace(",", "")
    if not s:
        return 0.0
    if s.endswith("%"):
        return float(s[:-1].strip())
    f = float(s)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite number: {val!r}")
    return f


def _parse_supplied_ctr_decimal(raw_ctr: Any) -> Decimal | None:
    """Parse a supplied CTR into an exact Decimal in [0, 1] (accepts '12.5%' or 0.125)."""
    if raw_ctr is None:
        return None
    if isinstance(raw_ctr, bool):
        raise ValueError("Invalid CTR boolean value")
    if isinstance(raw_ctr, Decimal):
        val = raw_ctr
    elif isinstance(raw_ctr, (int, float)):
        if not math.isfinite(float(raw_ctr)):
            raise ValueError(f"Non-finite CTR value: {raw_ctr!r}")
        val = Decimal(str(raw_ctr))
    else:
        s = str(raw_ctr).strip()
        if not s:
            return None
        try:
            if s.endswith("%"):
                val = Decimal(s[:-1].strip()) / Decimal("100")
            else:
                val = Decimal(s)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid CTR value: {raw_ctr!r}") from exc
    if not val.is_finite() or val < Decimal("0") or val > Decimal("1"):
        raise ValueError(f"Parsed CTR {val} from {raw_ctr!r} is outside [0.0, 1.0]")
    return val


def parse_supplied_ctr_fraction(raw_ctr: Any) -> float | None:
    """Parse a supplied CTR into unrounded canonical [0.0, 1.0] fraction (accepts '12.5%' or 0.125)."""
    dec = _parse_supplied_ctr_decimal(raw_ctr)
    return float(dec) if dec is not None else None


def resolve_ctr_fraction(
    raw_ctr: Any,
    clicks: int,
    impressions: int,
    *,
    mismatch_tolerance: float = CTR_MISMATCH_TOLERANCE,
) -> tuple[float, float | None, dict[str, Any] | None]:
    """Compute canonical actual_ctr in [0.0, 1.0] and compare EXACT Decimal diff > Decimal(tolerance)."""
    supplied_dec = _parse_supplied_ctr_decimal(raw_ctr)
    supplied_out = round(float(supplied_dec), 6) if supplied_dec is not None else None
    if impressions <= 0:
        actual = supplied_out if supplied_out is not None else 0.0
        return actual, supplied_out, None

    computed_dec = min(Decimal("1"), max(Decimal("0"), Decimal(clicks) / Decimal(impressions)))
    computed_out = round(float(computed_dec), 6)
    warning: dict[str, Any] | None = None
    if supplied_dec is not None:
        tol_dec = Decimal(str(mismatch_tolerance))
        diff_dec = abs(computed_dec - supplied_dec)
        if diff_dec > tol_dec:
            warning = {
                "code": "ctr_mismatch",
                "supplied_ctr": supplied_out,
                "computed_ctr": computed_out,
                "abs_diff": round(float(diff_dec), 8),
                "tolerance": mismatch_tolerance,
                "message": (
                    f"Supplied CTR ({float(supplied_dec):.6f}) diverges from clicks/impressions ({float(computed_dec):.6f}) "
                    f"by {float(diff_dec):.6f} (> {mismatch_tolerance:.2f}); using clicks/impressions."
                ),
            }
    return computed_out, supplied_out, warning


def _normalize_gsc_record(r: dict[str, Any], *, default_scope: str | None = None) -> dict[str, Any]:
    url = str(r.get("url") or r.get("page") or r.get("top pages") or "").strip()
    query = str(r.get("query") or r.get("top queries") or "").strip()
    scope_raw = r.get("scope") if r.get("scope") not in (None, "") else default_scope
    scope = str(scope_raw).strip() if scope_raw not in (None, "") else None
    clicks = int(round(_parse_number(r.get("clicks", 0))))
    impressions = int(round(_parse_number(r.get("impressions", 0))))
    page_clicks = r.get("page_clicks", r.get("page clicks"))
    if isinstance(page_clicks, str):
        page_clicks = int(page_clicks.strip().replace(",", "")) if page_clicks.strip() else None
    raw_pos = r.get("position")
    position: float | None
    if raw_pos is None or str(raw_pos).strip() == "":
        position = None
    else:
        # Preserve unrounded float precision so boundary comparisons (e.g. 20.00001 <= 20.0) are exact.
        position = _parse_number(raw_pos)
    return {
        "url": url or None,
        "canonical_url": canonicalize_url(url) if url else None,
        "query": query or None,
        "scope": scope,
        **({"clicks_complete": False} if r.get("clicks") in (None, "") or r.get("clicks_complete") is False else {}),
        **({"page_clicks": page_clicks} if page_clicks is not None else {}),
        "clicks": clicks,
        "impressions": impressions,
        "ctr": r.get("ctr"),
        "position": position,
    }


def load_gsc_rows(path: pathlib.Path | str) -> list[dict[str, Any]]:
    """Load GSC rows from CSV or JSON into normalized dicts preserving scope & raw ctr."""
    p = validate_no_linked_ancestors(path, role="input")
    raw_rows: list[dict[str, Any]] = []
    default_scope: str | None = None

    if p.suffix.lower() == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                norm_row = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
                raw_rows.append(norm_row)
    else:
        payload = json.loads(p.read_text(encoding="utf-8"))
        items: Any = payload
        if isinstance(payload, dict):
            if payload.get("scope") not in (None, ""):
                default_scope = str(payload["scope"]).strip()
            for key in ("rows", "records", "data", "items"):
                if isinstance(payload.get(key), list):
                    items = payload[key]
                    break
        if not isinstance(items, list):
            raise ValueError(f"Unsupported GSC JSON structure in {p}")
        for item in items:
            if isinstance(item, dict):
                lower = {str(k).strip().lower(): v for k, v in item.items()}
                if "keys" in lower and isinstance(lower["keys"], list):
                    keys = lower["keys"]
                    if len(keys) == 1:
                        if str(keys[0]).startswith(("http://", "https://", "/")):
                            lower.setdefault("url", keys[0])
                        else:
                            lower.setdefault("query", keys[0])
                    elif len(keys) >= 2:
                        if str(keys[0]).startswith(("http://", "https://", "/")):
                            lower.setdefault("url", keys[0])
                            lower.setdefault("query", keys[1])
                        else:
                            lower.setdefault("query", keys[0])
                            lower.setdefault("url", keys[1])
                raw_rows.append(lower)
            elif isinstance(item, list) and len(item) >= 5:
                first = str(item[0]).strip()
                entry: dict[str, Any] = {
                    "clicks": item[1],
                    "impressions": item[2],
                    "ctr": item[3],
                    "position": item[4],
                }
                if first.startswith(("http://", "https://", "/")):
                    entry["url"] = first
                else:
                    entry["query"] = first
                raw_rows.append(entry)

    return [_normalize_gsc_record(r, default_scope=default_scope) for r in raw_rows]


def normalize_pages_metadata(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize a list of page dicts (explicit title/meta_description or extracted from raw HTML)."""
    pages: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_url = str(item.get("url") or "").strip()
        if not raw_url:
            continue
        raw_html = str(item.get("html") or "")
        parsed_title = ""
        parsed_desc = ""
        if raw_html:
            mp = _HeadMetaParser()
            mp.feed(raw_html)
            parsed_title = mp.title
            parsed_desc = _normalize_serp_text(mp.meta_description)
        title = _normalize_serp_text(str(item.get("title") or "")) or parsed_title
        if parsed_title and len(parsed_title) >= len(title):
            title = parsed_title
        meta_desc = _normalize_serp_text(
            str(item.get("meta_description") or item.get("description") or "")
        ) or parsed_desc
        pages.append(
            {
                "url": raw_url,
                "canonical_url": canonicalize_url(raw_url),
                "title": title,
                "meta_description": meta_desc,
                "category": item.get("category"),
            }
        )
    return pages


def load_pages_metadata(path: pathlib.Path | str) -> list[dict[str, Any]]:
    """Load pages JSON (explicit title/meta_description or extracted from raw HTML)."""
    p = validate_no_linked_ancestors(path, role="input")
    payload = json.loads(p.read_text(encoding="utf-8"))
    items = payload["pages"] if isinstance(payload, dict) and isinstance(payload.get("pages"), list) else payload
    if not isinstance(items, list):
        raise ValueError(f"Unsupported pages JSON structure in {p}")
    return normalize_pages_metadata(items)


def audit_page_snippet(page: dict[str, Any], widths_cfg: dict[str, Any]) -> dict[str, Any]:
    """Audit a page's title and meta description approximate SERP pixel widths."""
    th = widths_cfg["thresholds"]
    title_warn_px = float(th.get("desktop_title_warn_px", DEFAULT_DESKTOP_TITLE_WARN_PX))
    title_trunc_px = float(th.get("desktop_title_truncate_px", DEFAULT_DESKTOP_TITLE_TRUNCATE_PX))
    title_short_px = float(th.get("title_too_short_px", DEFAULT_TITLE_TOO_SHORT_PX))
    desc_warn_px = float(th.get("desktop_desc_warn_px", DEFAULT_DESKTOP_DESC_WARN_PX))
    desc_trunc_px = float(th.get("desktop_desc_truncate_px", DEFAULT_DESKTOP_DESC_TRUNCATE_PX))
    desc_short_px = float(th.get("desc_too_short_px", DEFAULT_DESC_TOO_SHORT_PX))

    title = page.get("title") or ""
    desc = page.get("meta_description") or ""
    title_est = estimate_serp_width_detail(title, widths_cfg, kind="title")
    desc_est = estimate_serp_width_detail(desc, widths_cfg, kind="description")
    title_px = float(title_est["width_px"])
    desc_px = float(desc_est["width_px"])
    title_conf = str(title_est["width_confidence"])
    desc_conf = str(desc_est["width_confidence"])
    overall_conf = "low" if (title_conf == "low" or desc_conf == "low") else "high"
    conf_notes = [n for n in (title_est["advisory_note"], desc_est["advisory_note"]) if n]
    width_confidence_note = " ".join(conf_notes) if conf_notes else None

    issues: list[dict[str, Any]] = []
    if not title:
        issues.append({"code": "title_missing", "severity": "high", "message": "Missing <title> tag."})
    elif title_px > title_trunc_px:
        issues.append(
            {
                "code": "title_truncated_desktop",
                "severity": "high",
                "message": f"Estimated title width {title_px}px exceeds ~{title_trunc_px}px desktop truncation heuristic.",
            }
        )
    elif title_px > title_warn_px:
        issues.append(
            {
                "code": "title_truncation_risk",
                "severity": "low",
                "message": f"Estimated title width {title_px}px is in the {title_warn_px}-{title_trunc_px}px advisory warning band.",
            }
        )
    elif title_px < title_short_px:
        issues.append(
            {
                "code": "title_too_short",
                "severity": "low",
                "message": f"Estimated title width {title_px}px is below {title_short_px}px; underuses SERP real estate.",
            }
        )

    if not desc:
        issues.append(
            {"code": "desc_missing", "severity": "medium", "message": "Missing <meta name='description'> tag."}
        )
    elif desc_px > desc_trunc_px:
        issues.append(
            {
                "code": "desc_truncated_desktop",
                "severity": "medium",
                "message": f"Estimated description width {desc_px}px exceeds ~{desc_trunc_px}px desktop truncation heuristic.",
            }
        )
    elif desc_px > desc_warn_px:
        issues.append(
            {
                "code": "desc_truncation_risk",
                "severity": "low",
                "message": f"Estimated description width {desc_px}px is in the {desc_warn_px}-{desc_trunc_px}px advisory warning band.",
            }
        )
    elif desc_px < desc_short_px:
        issues.append(
            {
                "code": "desc_too_short",
                "severity": "low",
                "message": f"Estimated description width {desc_px}px is below {desc_short_px}px.",
            }
        )

    if overall_conf == "low" and width_confidence_note is not None:
        issues.append(
            {
                "code": "width_estimate_low_confidence",
                "severity": "info",
                "message": width_confidence_note,
            }
        )

    actionable = any(i["severity"] in ("high", "medium") for i in issues)
    return {
        "url": page["url"],
        "canonical_url": page["canonical_url"],
        "title": title,
        "title_chars": len(title),
        "title_px": title_px,
        "title_width_confidence": title_conf,
        "meta_description": desc,
        "desc_chars": len(desc),
        "desc_px": desc_px,
        "desc_width_confidence": desc_conf,
        "width_confidence": overall_conf,
        "width_confidence_note": width_confidence_note,
        "snippet_flagged": actionable,
        "issues": issues,
    }


def _evaluate_ctr_rows(
    eligible_input_rows,
    budget,
    curve_cfg,
    pages_by_canon,
    min_impressions,
    deficit_ratio,
    min_missed_clicks,
    include_snippet_issues,
):
    evaluated_rows: list[dict[str, Any]] = []
    opportunities: list[dict[str, Any]] = []
    joined_matches = 0
    unmatched_gsc_urls = 0
    below_impressions_skipped = 0
    ctr_mismatch_warnings = 0

    for r in eligible_input_rows:
        if budget is not None:
            budget.check("run_ctr_audit.evaluate")
        pos = float(r["position"])
        imp = int(r["impressions"])
        clicks = int(r["clicks"])
        actual_ctr, supplied_ctr, mismatch_warning = resolve_ctr_fraction(r.get("ctr"), clicks, imp)
        if mismatch_warning is not None:
            ctr_mismatch_warnings += 1

        exp_ctr = expected_ctr_for_position(pos, curve_cfg)
        ctr_gap = round(exp_ctr - actual_ctr, 6)
        missed_clicks = round(max(0.0, (exp_ctr - actual_ctr) * imp), 2)

        canon = r.get("canonical_url")
        snippet = pages_by_canon.get(canon) if canon else None
        if canon:
            if snippet is not None:
                joined_matches += 1
            elif pages_by_canon:
                unmatched_gsc_urls += 1

        eligible_imp = imp >= min_impressions
        if not eligible_imp:
            below_impressions_skipped += 1

        ctr_underperforming = (
            eligible_imp
            and actual_ctr < (exp_ctr * deficit_ratio)
            and missed_clicks >= min_missed_clicks
        )

        snippet_issues = snippet["issues"] if snippet else []
        snippet_actionable = bool(snippet and snippet["snippet_flagged"])
        flagged = ctr_underperforming or (include_snippet_issues and eligible_imp and snippet_actionable)

        reasons: list[str] = []
        if ctr_underperforming:
            reasons.append("ctr_below_curve")
        if include_snippet_issues and eligible_imp and snippet_actionable:
            reasons.extend(i["code"] for i in snippet_issues if i["severity"] in ("high", "medium"))

        opportunity_score = round(
            missed_clicks + (10.0 if (include_snippet_issues and eligible_imp and snippet_actionable) else 0.0),
            4,
        )

        row_out = {
            "url": r.get("url"),
            "canonical_url": canon,
            "query": r.get("query"),
            "scope": r.get("scope") or "web",
            "clicks": clicks,
            "impressions": imp,
            "actual_ctr": actual_ctr,
            "supplied_ctr": supplied_ctr,
            "expected_ctr": exp_ctr,
            "ctr_gap": ctr_gap,
            "ctr_mismatch_warning": mismatch_warning,
            "estimated_missed_clicks": missed_clicks,
            "opportunity_score": opportunity_score,
            "position": pos,
            "ctr_underperforming": ctr_underperforming,
            "snippet_joined": snippet is not None,
            "title": snippet["title"] if snippet else None,
            "title_px": snippet["title_px"] if snippet else None,
            "title_width_confidence": snippet["title_width_confidence"] if snippet else None,
            "desc_px": snippet["desc_px"] if snippet else None,
            "desc_width_confidence": snippet["desc_width_confidence"] if snippet else None,
            "width_confidence": snippet["width_confidence"] if snippet else None,
            "width_confidence_note": snippet["width_confidence_note"] if snippet else None,
            "snippet_issues": snippet_issues,
            "flagged": flagged,
            "flag_reasons": reasons,
        }
        evaluated_rows.append(row_out)
        if flagged:
            opportunities.append(row_out)
    return below_impressions_skipped, ctr_mismatch_warnings, evaluated_rows, joined_matches, opportunities, unmatched_gsc_urls


def _ctr_join_mode(eligible_input_rows, pages_by_canon):
    has_gsc_urls = any(bool(r.get("canonical_url")) for r in eligible_input_rows)
    if has_gsc_urls and pages_by_canon:
        join_mode = "joined_by_canonical_url"
    elif has_gsc_urls:
        join_mode = "gsc_only_with_urls"
    elif pages_by_canon:
        join_mode = "query_only_unjoined"
    else:
        join_mode = "query_only_no_pages"
    return join_mode


def _prepare_ctr_rows(normalized_input_rows, budget, max_position):
    skipped_generative_ai_rows = 0
    skipped_invalid_rows = 0
    skipped_out_of_range_rows = 0
    eligible_input_rows: list[dict[str, Any]] = []
    for r in normalized_input_rows:
        if budget is not None:
            budget.check("run_ctr_audit.filter")
        if str(r.get("scope") or "").strip() == "generativeAi":
            skipped_generative_ai_rows += 1
            continue
        if r["impressions"] <= 0 or r["position"] is None:
            skipped_invalid_rows += 1
            continue
        pos_raw = float(r["position"])
        if pos_raw < 1.0 or pos_raw > max_position:
            skipped_out_of_range_rows += 1
            continue
        eligible_input_rows.append(r)

    # Deterministic, order-independent aggregation of duplicate (canonical_url, query) rows
    grouped_rows: dict[tuple[str | None, str | None], list[dict[str, Any]]] = {}
    for r in eligible_input_rows:
        gkey = (r.get("canonical_url"), r.get("query"))
        grouped_rows.setdefault(gkey, []).append(r)

    deduped_input_rows: list[dict[str, Any]] = []
    for gkey in sorted(grouped_rows.keys(), key=lambda k: (k[0] is None, k[0] or "", k[1] is None, k[1] or "")):
        grp = grouped_rows[gkey]
        if len(grp) == 1:
            deduped_input_rows.append(grp[0])
            continue
        ordered_grp = sorted(
            grp,
            key=lambda x: (
                str(x.get("url") or ""),
                int(x["clicks"]),
                int(x["impressions"]),
                float(x["position"]),
                str(x.get("scope") or ""),
                "" if x.get("ctr") is None else str(x.get("ctr")),
            ),
        )
        total_clicks = sum(int(x["clicks"]) for x in ordered_grp)
        total_imp = sum(int(x["impressions"]) for x in ordered_grp)
        # Eligible rows have positive impressions. Downstream missed-click
        # estimates require a representable total even with normalized weights.
        if total_imp > sys.float_info.max:
            raise ValueError("Combined impressions exceed the supported numeric range")
        weighted = sum(x["position"] * x["impressions"] for x in ordered_grp)
        if math.isfinite(weighted):
            merged_pos = weighted / total_imp
        else:
            merged_pos = math.fsum(x["position"] * (x["impressions"] / total_imp) for x in ordered_grp)
        canon_u = gkey[0]
        if canon_u is not None and any(x.get("url") == canon_u for x in ordered_grp):
            merged_url: str | None = canon_u
        else:
            raw_urls = sorted(str(x["url"]) for x in ordered_grp if x.get("url"))
            merged_url = raw_urls[0] if raw_urls else None
        scopes = sorted({str(x.get("scope") or "web") for x in ordered_grp})
        merged_scope = "web" if "web" in scopes else (scopes[0] if scopes else "web")
        deduped_input_rows.append(
            {
                "url": merged_url,
                "canonical_url": canon_u,
                "query": gkey[1],
                "scope": merged_scope,
                "clicks": total_clicks,
                "impressions": total_imp,
                "ctr": None,
                "position": merged_pos,
            }
        )
    eligible_input_rows = deduped_input_rows
    return eligible_input_rows, skipped_generative_ai_rows, skipped_invalid_rows, skipped_out_of_range_rows


def run_ctr_audit(
    gsc_rows: list[dict[str, Any]],
    *,
    pages: list[dict[str, Any]] | None = None,
    curve: dict[str, Any] | None = None,
    widths_cfg: dict[str, Any] | None = None,
    min_impressions: int = DEFAULT_MIN_IMPRESSIONS,
    max_position: float = DEFAULT_MAX_POSITION,
    deficit_ratio: float = DEFAULT_DEFICIT_RATIO,
    min_missed_clicks: float = DEFAULT_MIN_MISSED_CLICKS,
    include_snippet_issues: bool = DEFAULT_INCLUDE_SNIPPET_ISSUES,
    limit: int = DEFAULT_LIMIT,
    offset: int = DEFAULT_OFFSET,
    summary_only: bool = False,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    transition_kind: str | None = None,
    pre_window_end: str | None = None,
    post_window_start: str | None = None,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Run SERP CTR deficit and approximate pixel-width snippet audit.

    All thresholds are explicit parameters with zero hidden magic gates:
    - CTR values are canonical [0.0, 1.0] fractions (`actual_ctr`, `expected_ctr`, `ctr_gap`).
    - `scope == "generativeAi"` rows are explicitly skipped (`skipped_generative_ai_rows`).
    - Out-of-range rows (`position < 1.0` or unrounded `position > max_position`, where
      `max_position` defaults to `20.0` and is configurable up to `100.0` via `tail_beyond_20`
      extrapolation) are excluded from `evaluated_rows` and counted in `skipped_out_of_range_rows`.
    - Duplicate eligible rows that canonicalize to the same `(canonical_url, query)` are
      deterministically merged (order-independent) before CTR evaluation: summing `clicks` and
      `impressions` and computing impression-weighted average `position`.
    - Supplied `ctr` diverging from exact `Decimal(clicks) / Decimal(impressions)` by
      `> Decimal("0.01")` emits `ctr_mismatch_warning`.
    - Row `width_confidence` is explicitly typed `"high" | "low" | None` (`None` when unjoined).
    - Deterministic byte-aware pagination (`limit` in `1..1000`, default `500`; `offset >= 0`,
      default `0`; `summary_only: bool = False`; `max_response_bytes: int = 2_000_000`) sorts by
      `opportunity_score` descending (tie-broken by URL/query), slices `rows`, `opportunities`,
      and `page_snippets`, returns a clean non-truncated empty page (`returned_* == 0`,
      `truncated=False`, `next_offset=None`) when `offset` is past the end, and deterministically
      shrinks the page size via binary search whenever serialized UTF-8 JSON would exceed
      `max_response_bytes`.
    """
    if budget is not None:
        budget.check("run_ctr_audit")
    if (
        isinstance(max_position, bool)
        or not isinstance(max_position, (int, float))
        or not math.isfinite(float(max_position))
        or float(max_position) < MIN_MAX_POSITION
        or float(max_position) > MAX_MAX_POSITION
    ):
        raise ValueError(
            f"max_position must be a finite number in [{MIN_MAX_POSITION}, {MAX_MAX_POSITION}], got {max_position!r}"
        )
    max_position = float(max_position)
    if type(limit) is not int or limit < MIN_LIMIT or limit > MAX_LIMIT:
        raise ValueError(f"limit must be an integer in [{MIN_LIMIT}, {MAX_LIMIT}], got {limit!r}")
    if type(offset) is not int or offset < 0:
        raise ValueError(f"offset must be a non-negative integer, got {offset!r}")
    if not isinstance(summary_only, bool):
        raise ValueError(f"summary_only must be a bool, got {summary_only!r}")
    if type(max_response_bytes) is not int or max_response_bytes < MIN_RESPONSE_BYTES:
        raise ValueError(
            f"max_response_bytes must be an integer >= {MIN_RESPONSE_BYTES}, got {max_response_bytes!r}"
        )

    curve_cfg = curve or load_ctr_curve()
    width_cfg = widths_cfg or load_font_widths()

    normalized_pages = normalize_pages_metadata(pages) if pages else []
    pages_by_canon: dict[str, dict[str, Any]] = {}
    snippet_audits: list[dict[str, Any]] = []
    for p in normalized_pages:
        if budget is not None:
            budget.check("run_ctr_audit.snippets")
        sa = audit_page_snippet(p, width_cfg)
        snippet_audits.append(sa)
        pages_by_canon[sa["canonical_url"]] = sa

    normalized_input_rows = [_normalize_gsc_record(r) for r in gsc_rows]

    diagnostics = transition_metadata(transition_kind, pre_window_end, post_window_start)
    if any("page_clicks" in row for row in normalized_input_rows):
        warnings = query_warnings(
            (r["canonical_url"], r["query"], r["clicks"] if r.get("clicks_complete", True) else None,
             r.get("page_clicks"), r["url"])
            for r in normalized_input_rows if r["scope"] in (None, "web")
        )
        if warnings:
            diagnostics["query_warnings"] = warnings

    (
        eligible_input_rows,
        skipped_generative_ai_rows,
        skipped_invalid_rows,
        skipped_out_of_range_rows,
    ) = _prepare_ctr_rows(
        normalized_input_rows,
        budget,
        max_position,
    )

    join_mode = _ctr_join_mode(eligible_input_rows, pages_by_canon)

    (
        below_impressions_skipped,
        ctr_mismatch_warnings,
        evaluated_rows,
        joined_matches,
        opportunities,
        unmatched_gsc_urls,
    ) = _evaluate_ctr_rows(
        eligible_input_rows=eligible_input_rows,
        budget=budget,
        curve_cfg=curve_cfg,
        pages_by_canon=pages_by_canon,
        min_impressions=min_impressions,
        deficit_ratio=deficit_ratio,
        min_missed_clicks=min_missed_clicks,
        include_snippet_issues=include_snippet_issues,
    )

    def _sort_key(x: dict[str, Any]) -> tuple[Any, ...]:
        return (
            -x["opportunity_score"],
            -x["estimated_missed_clicks"],
            -x["impressions"],
            x["position"],
            str(x.get("canonical_url") or x.get("url") or ""),
            str(x.get("query") or ""),
        )

    evaluated_rows.sort(key=_sort_key)
    opportunities.sort(key=_sort_key)

    total_rows = len(evaluated_rows)
    total_opportunities = len(opportunities)
    total_page_snippets = len(snippet_audits)
    snippet_flagged_pages = [s for s in snippet_audits if s["snippet_flagged"]]

    base_envelope: dict[str, Any] = {
        **diagnostics,
        "ok": True,
        "schema": CTR_AUDIT_SCHEMA,
        "ctr_unit": "fraction_0_to_1",
        "width_confidence_values": ["high", "low", None],
        "join_contract": {
            "join_mode": join_mode,
            "canonicalization_rules": [
                "lowercase scheme & hostname",
                "strip default ports (:80 for http, :443 for https) before scheme normalization",
                "http normalized to https",
                "strip URL fragment and tracking params (utm_*, fbclid, gclid, ref)",
                "strip trailing slash on non-root paths",
            ],
            "gsc_rows_input": len(normalized_input_rows),
            "gsc_rows_evaluated": total_rows,
            "skipped_generative_ai_rows": skipped_generative_ai_rows,
            "skipped_out_of_range_rows": skipped_out_of_range_rows,
            "skipped_invalid_rows": skipped_invalid_rows,
            "pages_provided": total_page_snippets,
            "joined_matches": joined_matches,
            "unmatched_gsc_urls": unmatched_gsc_urls,
        },
        "curve_source": {
            "schema": curve_cfg.get("schema"),
            "version": curve_cfg.get("version"),
            "curve_name": curve_cfg.get("curve_name"),
            "source_note": curve_cfg.get("source_note"),
            "loaded_from": curve_cfg.get("_loaded_from"),
            "disclaimer": curve_cfg.get("disclaimer"),
        },
        "widths_source": {
            "schema": width_cfg.get("schema"),
            "version": width_cfg.get("version"),
            "loaded_from": width_cfg.get("_loaded_from"),
            "thresholds": width_cfg.get("thresholds"),
            "disclaimer": width_cfg.get("disclaimer"),
        },
        "thresholds": {
            "min_impressions": min_impressions,
            "max_position": max_position,
            "deficit_ratio": deficit_ratio,
            "min_missed_clicks": min_missed_clicks,
            "include_snippet_issues": include_snippet_issues,
            "ctr_mismatch_tolerance": CTR_MISMATCH_TOLERANCE,
            "desktop_title_warn_px": float(width_cfg["thresholds"].get("desktop_title_warn_px", DEFAULT_DESKTOP_TITLE_WARN_PX)),
            "desktop_title_truncate_px": float(width_cfg["thresholds"].get("desktop_title_truncate_px", DEFAULT_DESKTOP_TITLE_TRUNCATE_PX)),
        },
        "summary": {
            "total_gsc_rows": total_rows,
            "skipped_generative_ai_rows": skipped_generative_ai_rows,
            "skipped_out_of_range_rows": skipped_out_of_range_rows,
            "skipped_invalid_rows": skipped_invalid_rows,
            "ctr_mismatch_warnings": ctr_mismatch_warnings,
            "flagged_opportunities": total_opportunities,
            "ctr_underperforming_count": sum(1 for r in evaluated_rows if r["ctr_underperforming"]),
            "below_impressions_skipped": below_impressions_skipped,
            "total_estimated_missed_clicks": round(sum(o["estimated_missed_clicks"] for o in opportunities), 2),
            "pages_audited": total_page_snippets,
            "pages_with_snippet_issues": len(snippet_flagged_pages),
            "low_width_confidence_pages": sum(1 for s in snippet_audits if s["width_confidence"] == "low"),
            "titles_truncated_desktop": sum(
                1 for s in snippet_audits if any(i["code"] == "title_truncated_desktop" for i in s["issues"])
            ),
            "titles_truncation_risk": sum(
                1 for s in snippet_audits if any(i["code"] == "title_truncation_risk" for i in s["issues"])
            ),
            "descs_truncated_desktop": sum(
                1 for s in snippet_audits if any(i["code"] == "desc_truncated_desktop" for i in s["issues"])
            ),
        },
    }

    def _build_response(
        r_slice: list[dict[str, Any]],
        o_slice: list[dict[str, Any]],
        s_slice: list[dict[str, Any]],
        *,
        is_byte_capped: bool,
    ) -> dict[str, Any]:
        if summary_only:
            rows_truncated = False
            opps_truncated = False
            snippets_truncated = False
            truncated_flag = False
            next_off: int | None = None
        else:
            rows_truncated = (offset + len(r_slice)) < total_rows
            opps_truncated = (offset + len(o_slice)) < total_opportunities
            snippets_truncated = (offset + len(s_slice)) < total_page_snippets
            truncated_flag = rows_truncated or opps_truncated or snippets_truncated or is_byte_capped
            if rows_truncated:
                next_off = offset + len(r_slice)
            elif opps_truncated:
                next_off = offset + len(o_slice)
            elif snippets_truncated:
                next_off = offset + len(s_slice)
            else:
                next_off = None

        return {
            **base_envelope,
            "pagination": {
                "total_rows": total_rows,
                "returned_rows": len(r_slice),
                "total_opportunities": total_opportunities,
                "returned_opportunities": len(o_slice),
                "total_page_snippets": total_page_snippets,
                "returned_page_snippets": len(s_slice),
                "page_snippets_truncated": snippets_truncated,
                "offset": offset,
                "limit": limit,
                "next_offset": next_off,
                "byte_capped": is_byte_capped,
                "max_response_bytes": max_response_bytes,
                "truncated": truncated_flag,
                "summary_only": summary_only,
            },
            "opportunities": o_slice,
            "page_snippets": s_slice,
            "rows": r_slice,
        }

    if summary_only:
        result = _build_response([], [], [], is_byte_capped=False)
        if _mcp_wire_frame_bytes(result) > max_response_bytes:
            raise ValueError(
                f"CTR audit summary_only wire envelope exceeds max_response_bytes ({max_response_bytes} bytes)"
            )
    else:
        cand_rows = evaluated_rows[offset : offset + limit]
        cand_opps = opportunities[offset : offset + limit]
        cand_snippets = snippet_audits[offset : offset + limit]
        result = _build_response(cand_rows, cand_opps, cand_snippets, is_byte_capped=False)

        if _mcp_wire_frame_bytes(result) > max_response_bytes:
            cand_max = max(len(cand_rows), len(cand_opps), len(cand_snippets))
            best_doc: dict[str, Any] | None = None
            lo = 1
            hi = cand_max - 1
            while lo <= hi:
                if budget is not None:
                    budget.check("run_ctr_audit.paginate")
                mid = (lo + hi) // 2
                probe = _build_response(
                    cand_rows[:mid],
                    cand_opps[:mid],
                    cand_snippets[:mid],
                    is_byte_capped=True,
                )
                if _mcp_wire_frame_bytes(probe) <= max_response_bytes:
                    best_doc = probe
                    lo = mid + 1
                else:
                    hi = mid - 1

            if best_doc is None:
                raise ValueError("max_response_bytes is too small to serialize even 1 row")
            result = best_doc

        if result["pagination"]["truncated"]:
            next_cursor = result["pagination"]["next_offset"]
            if next_cursor is None or next_cursor <= offset:
                raise ValueError("max_response_bytes is too small to serialize even 1 row")

    validate_artifact(CTR_AUDIT_SCHEMA, result)
    if budget is not None:
        budget.check("run_ctr_audit.complete")

    return result


def audit_serp_ctr_mcp(
    rows: list[dict[str, Any]],
    *,
    pages: list[dict[str, Any]] | None = None,
    min_impressions: int = DEFAULT_MIN_IMPRESSIONS,
    max_position: float = DEFAULT_MAX_POSITION,
    deficit_ratio: float = DEFAULT_DEFICIT_RATIO,
    min_missed_clicks: float = DEFAULT_MIN_MISSED_CLICKS,
    include_snippet_issues: bool = DEFAULT_INCLUDE_SNIPPET_ISSUES,
    limit: int = DEFAULT_LIMIT,
    offset: int = DEFAULT_OFFSET,
    summary_only: bool = False,
    transition_kind: str | None = None,
    pre_window_end: str | None = None,
    post_window_start: str | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Thin MCP handler for `aeo_audit_serp_ctr` with explicit typed parameters matching `MCP_AUDIT_SERP_CTR_INPUT_SCHEMA`."""
    payload: dict[str, Any] = {
        "rows": rows,
        "min_impressions": min_impressions,
        "max_position": max_position,
        "deficit_ratio": deficit_ratio,
        "min_missed_clicks": min_missed_clicks,
        "include_snippet_issues": include_snippet_issues,
        "limit": limit,
        "offset": offset,
        "summary_only": summary_only,
        "timeout_seconds": timeout_seconds,
    }
    for name, value in (("transition_kind", transition_kind), ("pre_window_end", pre_window_end),
                        ("post_window_start", post_window_start)):
        if value is not None:
            payload[name] = value
    if pages is not None:
        payload["pages"] = pages
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    validate_json_schema(payload, MCP_AUDIT_SERP_CTR_INPUT_SCHEMA)
    budget.check("aeo_audit_serp_ctr")
    return run_ctr_audit(
        rows,
        pages=pages,
        transition_kind=transition_kind, pre_window_end=pre_window_end, post_window_start=post_window_start,
        min_impressions=int(min_impressions),
        max_position=float(max_position),
        deficit_ratio=float(deficit_ratio),
        min_missed_clicks=float(min_missed_clicks),
        include_snippet_issues=bool(include_snippet_issues),
        limit=int(limit),
        offset=int(offset),
        summary_only=bool(summary_only),
        budget=budget,
    )


def _parse_max_position_arg(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"--max-position must be a finite number in [{MIN_MAX_POSITION}, {MAX_MAX_POSITION}], got {raw!r}"
        ) from exc
    if not math.isfinite(val) or val < MIN_MAX_POSITION or val > MAX_MAX_POSITION:
        raise argparse.ArgumentTypeError(
            f"--max-position must be a finite number in [{MIN_MAX_POSITION}, {MAX_MAX_POSITION}], got {raw!r}"
        )
    return val


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--transition-kind", choices=("domain", "url"))
    parser.add_argument("--pre-window-end", help="Last day of pre-migration window (YYYY-MM-DD)")
    parser.add_argument("--post-window-start", help="First day of post-migration window (YYYY-MM-DD)")
    parser.add_argument("--gsc", required=True, help="Path to GSC CSV or JSON file")
    parser.add_argument("--pages-json", help="Optional path to pages JSON (with url, title/meta_description or html)")
    parser.add_argument("--curve-json", help="Optional path to custom CTR curve JSON")
    parser.add_argument("--widths-json", help="Optional path to custom SERP font widths JSON")
    parser.add_argument("--min-impressions", type=int, default=DEFAULT_MIN_IMPRESSIONS)
    parser.add_argument("--max-position", type=_parse_max_position_arg, default=DEFAULT_MAX_POSITION)
    parser.add_argument("--deficit-ratio", type=float, default=DEFAULT_DEFICIT_RATIO)
    parser.add_argument("--min-missed-clicks", type=float, default=DEFAULT_MIN_MISSED_CLICKS)
    parser.add_argument("--no-snippet-flags", action="store_true", help="Disable flagging rows solely for snippet issues")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--offset", type=int, default=DEFAULT_OFFSET)
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_DEADLINE_S)
    parser.add_argument("--out", "--json-out", type=pathlib.Path, help="Optional JSON output path")


def run(args: argparse.Namespace) -> int:
    budget = DeadlineBudget.from_seconds(args.timeout_seconds)
    if args.out is not None:
        output = validate_no_linked_ancestors(args.out)
        inputs = (args.gsc, args.pages_json, args.curve_json, args.widths_json)
        distinct(output, *(pathlib.Path(p) for p in inputs if p is not None))

    gsc_rows = load_gsc_rows(args.gsc)
    pages = load_pages_metadata(args.pages_json) if args.pages_json else None
    curve = load_ctr_curve(args.curve_json)
    widths = load_font_widths(args.widths_json)
    report = run_ctr_audit(
        gsc_rows,
        pages=pages,
        curve=curve,
        widths_cfg=widths,
        transition_kind=getattr(args, "transition_kind", None),
        pre_window_end=getattr(args, "pre_window_end", None),
        post_window_start=getattr(args, "post_window_start", None),
        min_impressions=args.min_impressions,
        max_position=args.max_position,
        deficit_ratio=args.deficit_ratio,
        min_missed_clicks=args.min_missed_clicks,
        include_snippet_issues=not args.no_snippet_flags,
        limit=args.limit,
        offset=args.offset,
        summary_only=args.summary_only,
        budget=budget,
    )
    rendered = pretty(report)
    budget.check("ctr-audit output")
    if args.out is not None:
        publish({output: rendered})
    else:
        print(rendered, end="")
    return 0
