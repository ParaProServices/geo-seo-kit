"""Google Search Console query mining and query or non-brand page archives.

Archive writers coordinate via the shared kernel lock. Stop older writers
before migrating an archive since the snapshot check only detects changes
that precede the final comparison.
"""

import argparse
import csv
import io
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .contract_validator import validate_search_diagnostics
from .common import (
    MAX_BYTES,
    distinct,
    emit,
    md,
    pretty,
    locked_atomic_json_update,
    read_json,
    read_text,
    report_options,
    require,
    string,
    validate_no_linked_ancestors,
)

# Verified GSC regexes for long AI-style conversational searches and buyer questions.
LONG_CONVERSATIONAL_REGEX = r"^(\S+\s+){6,}\S+$"
QUESTION_PREFIX_REGEX = r"^(who|what|when|where|why|how|which|can|should|does|is|are)\b"

_LONG_RE = re.compile(LONG_CONVERSATIONAL_REGEX)
_QUESTION_RE = re.compile(QUESTION_PREFIX_REGEX, re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_int(val):
    cleaned = str(val or "0").strip().replace(",", "")
    return int(re.sub(r"\.0+$", "", cleaned) or "0")


def _ctr_text(value, clicks, impressions):
    if value is not None and str(value).strip():
        return str(value).strip()
    return f"{round(100.0 * clicks / impressions, 2):g}%" if impressions > 0 else "0%"


def _parse_float(val):
    if isinstance(val, bool):
        raise ValueError(f"Invalid numeric value: {val!r}")
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        require(math.isfinite(num), f"Non-finite numeric value: {val!r}")
        return num
    cleaned = str(val).strip().replace(",", "").rstrip("%").strip()
    if not cleaned:
        return 0.0
    num = float(cleaned)
    require(math.isfinite(num), f"Non-finite numeric value: {val!r}")
    return num


def _query_row(query, clicks, impressions=0, ctr=None, position=0.0):
    clicks = _parse_int(clicks)
    impressions = _parse_int(impressions)
    return {
        "query": query,
        "clicks": clicks,
        "impressions": impressions,
        "ctr": _ctr_text(ctr, clicks, impressions),
        "position": _parse_float(position),
    }


def load_gsc_rows(path: Path):
    """Load GSC query rows from either CSV export or JSON export."""
    suffix = path.suffix.casefold()
    if suffix == ".json":
        payload = read_json(path)
        raw_rows = payload.get("rows", payload) if isinstance(payload, dict) else payload
        require(isinstance(raw_rows, list), "Expected list of GSC rows")
        rows = []
        for idx, item in enumerate(raw_rows):
            if isinstance(item, dict):
                q = str(item.get("query") or item.get("Query") or item.get("Top queries") or "").strip()
                if not q:
                    continue
                rows.append(
                    _query_row(
                        q,
                        item.get("clicks", item.get("Clicks")),
                        item.get("impressions", item.get("Impressions")),
                        item.get("ctr", item.get("CTR")),
                        item.get("position", item.get("Position")),
                    )
                )
            elif isinstance(item, list) and len(item) >= 2:
                q = str(item[0]).strip()
                if not q:
                    continue
                rows.append(_query_row(q, *item[1:5]))
            else:
                raise ValueError(f"Unsupported GSC row shape at index {idx}")
        return rows

    text = read_text(path)
    reader = csv.DictReader(io.StringIO(text))
    require(reader.fieldnames is not None, f"Empty CSV: {path}")
    field_map = {name.strip().casefold(): name for name in reader.fieldnames if name}
    q_col = field_map.get("query") or field_map.get("top queries")
    require(q_col is not None, "CSV missing Query / Top queries column")
    c_col = field_map.get("clicks")
    i_col = field_map.get("impressions")
    ctr_col = field_map.get("ctr")
    pos_col = field_map.get("position")

    rows = []
    for raw in reader:
        q = str(raw.get(q_col, "")).strip()
        if not q:
            continue
        rows.append(
            _query_row(
                q,
                raw.get(c_col) if c_col else 0,
                raw.get(i_col) if i_col else 0,
                raw.get(ctr_col) if ctr_col else None,
                raw.get(pos_col) if pos_col else 0.0,
            )
        )
    return rows


_MAX_CUSTOM_REGEX_LEN = 200
_MAX_CUSTOM_REGEX_REPEAT = 50
_MAX_CUSTOM_REGEX_WIDE_QUANTS = 1
_MAX_CUSTOM_REGEX_OPT_QUANTS = 4
_MAX_CUSTOM_REGEX_ALT_GROUPS = 2
_MAX_CUSTOM_REGEX_PIPES = 16
_MAX_CUSTOM_REGEX_BRANCH_PRODUCT = 64
_MAX_CUSTOM_REGEX_WIDE_COMBO = 16
_CUSTOM_BACKREF_RE = re.compile(r"(?<!\\)(?:\\\\)*(?:\\[1-9]|\\g<|\(\?P=)")
_CUSTOM_LOOKAROUND_RE = re.compile(r"(?<!\\)(?:\\\\)*\(\?(?:=|!|<=|<!|\(|#)")


def _parse_regex_quantifier(pattern, pos):
    n = len(pattern)
    if pos >= n:
        return None, pos, False, 0, None
    ch = pattern[pos]
    if ch == "*":
        end = pos + 1
        if end < n and pattern[end] in ("?", "+"):
            end += 1
        return ch, end, True, 0, None
    if ch == "+":
        end = pos + 1
        if end < n and pattern[end] in ("?", "+"):
            end += 1
        return ch, end, True, 1, None
    if ch == "?":
        end = pos + 1
        if end < n and pattern[end] in ("?", "+"):
            end += 1
        return "?", end, False, 0, 1
    if ch == "{":
        m = re.match(r"\{(?:(\d+)(?:,(\d*))?|,(\d*))\}[?+]?", pattern[pos:])
        if m:
            if m.group(3) is not None:
                if m.group(3) == "":
                    return "{}", pos + m.end(), True, 0, None
                hi = int(m.group(3))
                if hi > _MAX_CUSTOM_REGEX_REPEAT:
                    raise ValueError(
                        f"custom_regex repetition bound exceeds maximum ({_MAX_CUSTOM_REGEX_REPEAT})"
                    )
                return "{}", pos + m.end(), False, 0, hi
            lo = int(m.group(1))
            hi_raw = m.group(2)
            if lo > _MAX_CUSTOM_REGEX_REPEAT or (hi_raw and int(hi_raw) > _MAX_CUSTOM_REGEX_REPEAT):
                raise ValueError(
                    f"custom_regex repetition bound exceeds maximum ({_MAX_CUSTOM_REGEX_REPEAT})"
                )
            if hi_raw is None:
                return "{}", pos + m.end(), False, lo, lo
            if hi_raw == "":
                return "{}", pos + m.end(), True, lo, None
            return "{}", pos + m.end(), False, lo, int(hi_raw)
    return None, pos, False, 0, None


def _has_unsafe_quantifier_nesting(pattern):
    """Detect exponential or polynomial ReDoS shapes in custom_regex.

    Rejects nested quantifiers, quantified alternations, unsupported (?...)
    group extensions (such as inline flags like (?x) or lookarounds),
    >1 unbounded/wide quantifier (blocking polynomial backtracking like
    a*a*a*b or a{,50}a{,50}a{,50}b), >4 optional quantifiers, >2 parenthesized
    alternation groups, >16 pipes, or unbounded quantifiers combined with
    high alternation/optional branching.
    """
    stack = [[False, False, False, 0]]
    in_char_class = False
    i = 0
    n = len(pattern)
    prev_was_quant = False
    wide_quants = 0
    opt_quants = 0
    alt_groups = 0
    pipes = 0
    branch_product = 1
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            prev_was_quant = False
            continue
        if in_char_class:
            if ch == "]":
                in_char_class = False
            i += 1
            continue
        if ch == "[":
            in_char_class = True
            prev_was_quant = False
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            continue
        if ch == "(":
            stack.append([False, False, False, 0])
            prev_was_quant = False
            i += 1
            if i < n and pattern[i] == "?":
                i += 1
                if i < n and pattern[i] == ":":
                    i += 1
                elif i < n and pattern[i] == "P" and i + 1 < n and pattern[i + 1] == "<":
                    gt = pattern.find(">", i + 2)
                    if gt == -1:
                        return True
                    i = gt + 1
                else:
                    return True
            continue
        if ch == "|":
            stack[-1][1] = True
            stack[-1][3] += 1
            pipes += 1
            if pipes > _MAX_CUSTOM_REGEX_PIPES:
                return True
            prev_was_quant = False
            i += 1
            continue
        if ch == ")":
            group_flags = stack.pop() if len(stack) > 1 else [False, False, False, 0]
            if group_flags[3] > 0:
                alt_groups += 1
                branch_product *= group_flags[3] + 1
                if alt_groups > _MAX_CUSTOM_REGEX_ALT_GROUPS or branch_product > _MAX_CUSTOM_REGEX_BRANCH_PRODUCT:
                    return True
            i += 1
            q_kind, q_end, is_unbounded, lo, hi = _parse_regex_quantifier(pattern, i)
            if q_kind is not None:
                is_wide = is_unbounded or (hi is not None and hi - lo > 1)
                is_opt = (not is_unbounded) and (hi is not None and hi - lo == 1)
                if is_wide:
                    wide_quants += 1
                    if wide_quants > _MAX_CUSTOM_REGEX_WIDE_QUANTS:
                        return True
                elif is_opt:
                    opt_quants += 1
                    if opt_quants > _MAX_CUSTOM_REGEX_OPT_QUANTS:
                        return True
                if (is_unbounded or (hi is not None and hi > 1)) and (
                    group_flags[0] or group_flags[1] or group_flags[2]
                ):
                    return True
                stack[-1][0] = True
                if is_unbounded or (hi is not None and hi > 1):
                    stack[-1][2] = True
                i = q_end
                prev_was_quant = True
            else:
                stack[-1][0] = stack[-1][0] or group_flags[0]
                stack[-1][1] = stack[-1][1] or group_flags[1]
                stack[-1][2] = stack[-1][2] or group_flags[2]
                prev_was_quant = False
            continue
        q_kind, q_end, is_unbounded, lo, hi = _parse_regex_quantifier(pattern, i)
        if q_kind is not None:
            if prev_was_quant:
                return True
            is_wide = is_unbounded or (hi is not None and hi - lo > 1)
            is_opt = (not is_unbounded) and (hi is not None and hi - lo == 1)
            if is_wide:
                wide_quants += 1
                if wide_quants > _MAX_CUSTOM_REGEX_WIDE_QUANTS:
                    return True
            elif is_opt:
                opt_quants += 1
                if opt_quants > _MAX_CUSTOM_REGEX_OPT_QUANTS:
                    return True
            stack[-1][0] = True
            i = q_end
            prev_was_quant = True
            continue
        prev_was_quant = False
        i += 1
    if wide_quants > 0 and branch_product * (1 << opt_quants) > _MAX_CUSTOM_REGEX_WIDE_COMBO:
        return True
    return False


def _compile_safe_custom_regex(pattern):
    if not isinstance(pattern, str):
        raise ValueError("custom_regex must be a string")
    if len(pattern) > _MAX_CUSTOM_REGEX_LEN:
        raise ValueError(f"custom_regex exceeds maximum length ({_MAX_CUSTOM_REGEX_LEN} characters)")
    if _CUSTOM_BACKREF_RE.search(pattern):
        raise ValueError("Backreferences are disallowed in custom_regex")
    if _CUSTOM_LOOKAROUND_RE.search(pattern):
        raise ValueError("Lookarounds and advanced group extensions are disallowed in custom_regex")
    if _has_unsafe_quantifier_nesting(pattern):
        raise ValueError(
            "Unsafe backtracking pattern (nested quantifiers, multiple unbounded/wide quantifiers, or excessive alternation) is disallowed in custom_regex"
        )
    try:
        return re.compile(pattern, re.IGNORECASE)
    except (re.error, OverflowError) as exc:
        raise ValueError(f"Invalid custom_regex: {exc}") from None


def mine_gsc_queries(rows, *, custom_regex=None, top_n=50, min_impressions=0):
    """Filter GSC query rows into conversational (7+ word), question, custom, and high-CTR buckets."""
    require(isinstance(rows, list), "rows must be a list")
    require(isinstance(top_n, int) and top_n > 0, "top_n must be positive")
    require(isinstance(min_impressions, int) and min_impressions >= 0, "min_impressions must be >= 0")
    custom_re = _compile_safe_custom_regex(custom_regex) if custom_regex else None

    long_queries = []
    question_queries = []
    combined = {}
    ctr_candidates = []

    for row in rows:
        q = string(row.get("query"), "query").strip()
        clicks = _parse_int(row.get("clicks", 0))
        impressions = _parse_int(row.get("impressions", 0))
        if impressions < min_impressions:
            continue
        ctr = _ctr_text(row.get("ctr"), clicks, impressions)
        ctr_pct = round(100.0 * clicks / impressions, 2) if impressions > 0 else 0.0
        position = _parse_float(row.get("position", 0.0))

        is_long = bool(_LONG_RE.search(q))
        is_question = bool(_QUESTION_RE.search(q))
        is_custom = bool(custom_re.search(q)) if custom_re else False

        entry = {
            "query": q,
            "clicks": clicks,
            "impressions": impressions,
            "ctr": ctr,
            "ctr_pct": ctr_pct,
            "position": position,
            "word_count": len(q.split()),
            "matched_buckets": [
                name
                for name, flag in (
                    ("long_conversational", is_long),
                    ("question_prefix", is_question),
                    ("custom", is_custom),
                )
                if flag
            ],
        }
        if impressions > 0 and clicks > 0:
            ctr_candidates.append(entry)
        if is_long:
            long_queries.append(entry)
        if is_question:
            question_queries.append(entry)
        if entry["matched_buckets"]:
            key = q.casefold()
            existing = combined.get(key)
            if existing is None or impressions > existing["impressions"]:
                combined[key] = entry

    def rank_key(r):
        return (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())
    long_queries.sort(key=rank_key)
    question_queries.sort(key=rank_key)
    top_candidates = sorted(combined.values(), key=rank_key)[:top_n]
    high_ctr_winners = sorted(
        ctr_candidates,
        key=lambda r: (-r["ctr_pct"], -r["clicks"], -r["impressions"], r["query"].casefold()),
    )[:top_n]

    return {
        "total_input_queries": len(rows),
        "min_impressions": min_impressions,
        "regexes": {
            "long_conversational": LONG_CONVERSATIONAL_REGEX,
            "question_prefix": QUESTION_PREFIX_REGEX,
            **({"custom": custom_regex} if custom_regex else {}),
        },
        "counts": {
            "long_conversational": len(long_queries),
            "question_prefix": len(question_queries),
            "unique_matched": len(combined),
            "high_ctr_winners": len(high_ctr_winners),
        },
        "top_buyer_candidates": top_candidates,
        "high_ctr_winners": high_ctr_winners,
        "long_conversational": long_queries,
        "question_prefix": question_queries,
    }


def archive_gsc_snapshot(
    archive_path: Path,
    rows,
    *,
    snapshot_date: str,
    site: str,
    max_bytes: int = MAX_BYTES,
):
    """Merge a GSC snapshot into an append-only local archive (prevents 16-month data loss)."""
    site_clean = string(site, "site").strip()
    require(bool(_ISO_DATE_RE.match(snapshot_date)), "snapshot_date must be YYYY-MM-DD")
    date.fromisoformat(snapshot_date)
    require(isinstance(max_bytes, int) and max_bytes > 0, "max_bytes must be a positive integer")

    added = updated = 0

    def merge(archive):
        nonlocal added, updated
        if archive is None:
            archive = {"site": site_clean, "snapshots": [], "records": []}
        require(isinstance(archive.get("records"), list), "Invalid archive file")
        require(archive.get("site") == site_clean, "Archive belongs to a different site")
        existing = {(rec["snapshot_date"], rec["query"].casefold()): rec for rec in archive["records"]}
        for row in rows:
            q = string(row.get("query"), "query").strip()
            key = (snapshot_date, q.casefold())
            rec = {
                "snapshot_date": snapshot_date,
                "site": site_clean,
                **_query_row(
                    q, row.get("clicks"), row.get("impressions"), row.get("ctr"), row.get("position")
                ),
            }
            if key in existing:
                updated += 1
            else:
                added += 1
            existing[key] = rec

        snapshots = sorted(set(archive.get("snapshots", [])) | {snapshot_date})
        records = sorted(
            existing.values(),
            key=lambda r: (r["snapshot_date"], -r["impressions"], r["query"].casefold()),
        )
        return {
            "site": site_clean,
            "snapshots": snapshots,
            "total_records": len(records),
            "records": records,
        }

    archive = locked_atomic_json_update(archive_path, merge, max_bytes=max_bytes)
    return {
        "archive": str(archive_path),
        "site": site_clean,
        "snapshot_date": snapshot_date,
        "added": added,
        "updated": updated,
        "total_records": archive["total_records"],
        "total_snapshots": len(archive["snapshots"]),
    }


_ISO_TIMESTAMP_RE = re.compile(
    r"\A([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]{1,9})?(Z|([+-])([0-9]{2}):([0-9]{2}))\Z"
)

PAGE_ARCHIVE_VERSION = 1
PAGE_ARCHIVE_SCHEMA = "geo-seo-kit.gsc-page-archive.v1"
PAGE_ARCHIVE_REQUIRED_RECORD_KEYS: tuple[str, ...] = (
    "url",
    "clicks",
    "non_brand_clicks",
    "clicks_complete",
    "observed_clicks_partial",
    "impressions",
    "date_modified",
)
PAGE_ARCHIVE_ALLOWED_TOP_KEYS: frozenset[str] = frozenset(
    {"schema", "version", "granularity", "site", "updated_at_utc", "windows"}
)
PAGE_ARCHIVE_ALLOWED_WINDOW_KEYS: frozenset[str] = frozenset(
    {
        "site",
        "window_start",
        "window_end",
        "window_days",
        "finalized",
        "brand_filter_mode",
        "brand_regex",
        "classifier_id",
        "archived_at_utc",
        "records",
        "query_warnings",
        "transition_guard",
    }
)
PAGE_ARCHIVE_ALLOWED_RECORD_KEYS: frozenset[str] = frozenset(PAGE_ARCHIVE_REQUIRED_RECORD_KEYS)
GSC_FINALIZATION_LAG_DAYS = 3
ALLOWED_BRAND_FILTER_MODES = frozenset(
    {"gsc_branded_classification", "brand_regex", "preclassified_verified"}
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso_date(raw: Any, label: str) -> date:
    if type(raw) is not str or not _ISO_DATE_RE.fullmatch(raw):
        raise ValueError(f"{label} must be YYYY-MM-DD, got {raw!r}")
    return date.fromisoformat(raw)


def _parse_optional_iso_date(
    raw: Any,
    label: str,
    *,
    allow_empty_str: bool = False,
) -> str | None:
    if raw is None:
        return None
    if allow_empty_str and type(raw) is str and not raw.strip():
        return None
    if type(raw) is not str:
        raise ValueError(f"{label} must be YYYY-MM-DD or null, got {raw!r}")
    return _parse_iso_date(raw, label).isoformat()


def _validate_iso_timestamp_strict(val: Any, field_name: str) -> str:
    """Check literal T, bounded offset and UTC representability, preserving the input."""
    if type(val) is not str or not val.strip():
        raise ValueError(
            f"{field_name} must be a strict ISO-8601 UTC/offset timestamp (YYYY-MM-DDTHH:MM:SSZ), got {val!r}"
        )
    match = _ISO_TIMESTAMP_RE.fullmatch(val)
    if not match:
        raise ValueError(
            f"{field_name} must be a strict ISO-8601 UTC/offset timestamp (YYYY-MM-DDTHH:MM:SSZ), got {val!r}"
        )
    date_part, hh_s, mm_s, ss_s, tz_part, _tz_sign, tz_hh_s, tz_mm_s = match.groups()
    hh, mm, ss = int(hh_s), int(mm_s), int(ss_s)
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        raise ValueError(f"{field_name} has out-of-range time component: {val!r}")
    if tz_part != "Z":
        tz_hh, tz_mm = int(tz_hh_s), int(tz_mm_s)
        if not (0 <= tz_hh <= 23 and 0 <= tz_mm <= 59):
            raise ValueError(f"{field_name} has invalid timezone offset component: {val!r}")
    norm = val[:-1] + "+00:00" if val.endswith("Z") else val
    try:
        date.fromisoformat(date_part)
        parsed = datetime.fromisoformat(norm)
        if parsed.tzinfo is None:
            raise ValueError(f"{field_name} must include timezone offset or 'Z', got {val!r}")
        parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{field_name} is not a valid calendar ISO-8601 timestamp: {val!r}") from exc
    return val


def _normalize_url(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty URL string")
    text = raw.strip()
    sp = urlsplit(text)
    if sp.scheme.lower() in ("http", "https") and sp.hostname:
        scheme = sp.scheme.lower()
        host = sp.hostname.lower()
        path = sp.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        query = f"?{sp.query}" if sp.query else ""
        return f"{scheme}://{host}{path}{query}"
    return text.split("#", 1)[0].rstrip("/") or "/"


def _normalize_site(raw: Any, label: str = "site") -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty site URL or sc-domain property")
    text = raw.strip()
    if text.lower().startswith("sc-domain:"):
        domain = text.split(":", 1)[1].strip().lower().rstrip("/")
        if not domain:
            raise ValueError(f"{label} sc-domain property must include a domain")
        return f"sc-domain:{domain}"
    return _normalize_url(text, label).rstrip("/")


def _nonneg_int(val: Any, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be a non-negative integer")
    if isinstance(val, float) and (not math.isfinite(val) or not val.is_integer()):
        raise ValueError(f"{label} must be a finite integer")
    n = int(val)
    if n < 0:
        raise ValueError(f"{label} must be >= 0")
    return n


def _strict_nonneg_int(val: Any, label: str) -> int:
    """Strict integer >= 0 validator (rejects None, bool, float, str) for gsc-page-archive.v1 parity."""
    if type(val) is not int:
        raise ValueError(
            f"{label} must be a non-negative integer (not bool/float), got {type(val).__name__} ({val!r})"
        )
    if val < 0:
        raise ValueError(f"{label} must be >= 0, got {val!r}")
    return val


def _validate_brand_filter_mode(mode: Any, label: str) -> str:
    if type(mode) is not str or mode not in ALLOWED_BRAND_FILTER_MODES:
        raise ValueError(f"{label} must be one of {sorted(ALLOWED_BRAND_FILTER_MODES)}, got {mode!r}")
    return mode


def _normalize_brand_regex(raw: Any, label: str = "brand_regex") -> str | None:
    if raw is None:
        return None
    if type(raw) is not str or not raw.strip():
        raise ValueError(f"{label} must be a non-empty regex string when provided")
    norm = raw.strip()
    try:
        re.compile(norm, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"{label} is not a valid regex ({norm!r}): {exc}") from exc
    return norm


def _normalize_classifier_id(raw: Any, label: str = "classifier_id") -> str | None:
    if raw is None:
        return None
    if type(raw) is not str or not raw.strip():
        raise ValueError(f"{label} must be a non-empty string when provided")
    return raw.strip()


def _brand_provenance(mode, brand_regex, classifier_id, label):
    """Require exactly the evidence appropriate for the selected filter."""
    mode = _validate_brand_filter_mode(mode, f"{label}.brand_filter_mode")
    if (mode == "brand_regex") != (brand_regex is not None):
        raise ValueError(f"{label}: brand_regex is required only in brand_regex mode")
    if (mode == "preclassified_verified") != (classifier_id is not None):
        raise ValueError(f"{label}: classifier_id is required only in preclassified_verified mode")
    return (
        mode,
        _normalize_brand_regex(brand_regex, f"{label}.brand_regex"),
        _normalize_classifier_id(classifier_id, f"{label}.classifier_id"),
    )


def _validate_window_bounds(
    window_start: Any,
    window_end: Any,
    window_days: Any,
    label: str,
) -> tuple[date, date, int]:
    start_d = _parse_iso_date(window_start, f"{label}.window_start")
    end_d = _parse_iso_date(window_end, f"{label}.window_end")
    if end_d < start_d:
        raise ValueError(
            f"{label}: window_end ({end_d.isoformat()}) precedes window_start ({start_d.isoformat()})"
        )
    computed_days = (end_d - start_d).days + 1
    if window_days is None:
        raise ValueError(f"{label}.window_days is required (expected {computed_days})")
    if type(window_days) is not int or window_days < 1:
        raise ValueError(f"{label}.window_days must be a positive integer, got {window_days!r}")
    if window_days != computed_days:
        raise ValueError(
            f"{label}.window_days={window_days} does not match inclusive date span "
            f"[{start_d.isoformat()}..{end_d.isoformat()}] ({computed_days} days)"
        )
    return start_d, end_d, computed_days


def load_gsc_input_rows(path: Path) -> list[dict[str, Any]]:
    """Read page exports without coercing empty metric cells to zero."""
    path = validate_no_linked_ancestors(path, role="input")
    if path.suffix.casefold() == ".json":
        payload = read_json(path)
        if isinstance(payload, dict):
            payload = payload.get("rows", payload.get("pages"))
        require(isinstance(payload, list), "Expected a list of GSC page rows")
        return payload
    require(path.suffix.casefold() == ".csv", "Expected a .csv or .json GSC export")
    reader = csv.DictReader(io.StringIO(read_text(path)))
    require(bool(reader.fieldnames), f"Empty CSV: {path}")
    metrics = {"clicks", "impressions", "non_brand_clicks", "non_brand_impressions"}
    rows = []
    for raw in reader:
        row = {}
        for column, cell in raw.items():
            require(column is not None, "Unexpected extra CSV column")
            key = column.strip().casefold().replace(" ", "_")
            key = {"top_pages": "page", "top_queries": "query", "datemodified": "date_modified"}.get(key, key)
            value = cell.strip() if cell else None
            if key in metrics or key in {"observed_clicks_partial", "page_clicks"}:
                row[key] = _parse_int(value) if value else None
            elif key == "clicks_complete":
                require(
                    value and value.casefold() in {"true", "false"},
                    "Expected true or false for clicks_complete",
                )
                row[key] = value.casefold() == "true"
            elif value:
                row[key] = value
        rows.append(row)
    return rows


def _extract_provenanced_non_brand_row(
    row: dict[str, Any],
    *,
    brand_filter_mode: str,
    brand_re: re.Pattern[str] | None,
    label: str,
) -> tuple[str, int | None, int | None, str | None, bool]:
    """Extract (url, non_brand_clicks, impressions, date_modified, include_record) with strict provenance.

    Preserves `None` for BOTH clicks and explicit-null impressions so partial missing
    query observations NEVER silently manufacture decay!
    """
    url = _normalize_url(row.get("url") or row.get("page"), f"{label}.url")
    raw_mod = (
        row.get("date_modified")
        if "date_modified" in row
        else (row.get("dateModified") or row.get("lastmod"))
    )
    date_mod = _parse_optional_iso_date(raw_mod, f"{label}.date_modified", allow_empty_str=True)

    def _extract_impr(prefer_non_brand: bool = False) -> int | None:
        if prefer_non_brand and "non_brand_impressions" in row:
            raw_i = row["non_brand_impressions"]
            return None if raw_i is None else _nonneg_int(raw_i, f"{label}.non_brand_impressions")
        if "impressions" in row:
            raw_i = row["impressions"]
            return None if raw_i is None else _nonneg_int(raw_i, f"{label}.impressions")
        return 0

    if brand_filter_mode == "preclassified_verified":
        if "non_brand_clicks" not in row:
            raise ValueError(
                f"Unclassified aggregate clicks rejected in {label}: "
                "brand_filter_mode='preclassified_verified' requires explicit 'non_brand_clicks'"
            )
        impr = _extract_impr(prefer_non_brand=True)
        if row["non_brand_clicks"] is None:
            return url, None, impr, date_mod, True
        nb_clicks = _nonneg_int(row["non_brand_clicks"], f"{label}.non_brand_clicks")
        return url, nb_clicks, impr, date_mod, True

    if brand_filter_mode == "gsc_branded_classification":
        raw_bclass = row.get("branded_classification")
        if not isinstance(raw_bclass, str) or raw_bclass.strip().upper() not in ("BRANDED", "NON_BRANDED"):
            if "non_brand_clicks" in row:
                raise ValueError(
                    f"Unverified pre-labelled 'non_brand_clicks' rejected in {label} under "
                    "brand_filter_mode='gsc_branded_classification': supply 'branded_classification' "
                    "in {'BRANDED', 'NON_BRANDED'} or use --brand-filter-mode preclassified_verified"
                )
            raise ValueError(
                f"Unclassified aggregate clicks rejected in {label}: "
                "brand_filter_mode='gsc_branded_classification' requires 'branded_classification' "
                "in {'BRANDED', 'NON_BRANDED'}"
            )
        bclass = raw_bclass.strip().upper()
        if bclass == "BRANDED":
            return url, 0, 0, date_mod, False
        if "clicks" not in row:
            raise ValueError(f"{label} missing 'clicks' for NON_BRANDED row")
        impr = _extract_impr()
        if row["clicks"] is None:
            return url, None, impr, date_mod, True
        nb_clicks = _nonneg_int(row["clicks"], f"{label}.clicks")
        return url, nb_clicks, impr, date_mod, True

    if brand_filter_mode == "brand_regex":
        if brand_re is None:
            raise ValueError(
                f"Unclassified aggregate clicks rejected in {label}: "
                "brand_filter_mode='brand_regex' requires a non-empty brand_regex"
            )
        q = row.get("query")
        if not isinstance(q, str) or not q.strip():
            if "non_brand_clicks" in row:
                raise ValueError(
                    f"Unverified pre-labelled 'non_brand_clicks' rejected in {label} under "
                    "brand_filter_mode='brand_regex': supply per-row 'query' + 'clicks' "
                    "or use --brand-filter-mode preclassified_verified"
                )
            raise ValueError(
                f"Unclassified aggregate clicks rejected in {label}: "
                "brand_filter_mode='brand_regex' requires per-row 'query' + 'clicks' to prove brand-filter provenance"
            )
        if brand_re.search(q):
            return url, 0, 0, date_mod, False
        if "clicks" not in row:
            raise ValueError(f"{label} missing 'clicks' for query row")
        impr = _extract_impr()
        if row["clicks"] is None:
            return url, None, impr, date_mod, True
        nb_clicks = _nonneg_int(row["clicks"], f"{label}.clicks")
        return url, nb_clicks, impr, date_mod, True

    raise ValueError(f"Unsupported brand_filter_mode: {brand_filter_mode!r}")


def transition_metadata(kind, pre_window_end, post_window_start):
    """Use explicit migration boundaries only. Never infer a move from ordinary windows."""
    if kind is None and pre_window_end is None and post_window_start is None:
        return {}
    require(kind in ("domain", "url"), "transition_kind must be domain or url")
    before = _parse_iso_date(pre_window_end, "pre_window_end")
    after = _parse_iso_date(post_window_start, "post_window_start")
    days = (after - before).days
    require(days > 0, "post_window_start must follow pre_window_end")
    return {"transition_guard": {
        "kind": kind, "pre_window_end": pre_window_end, "post_window_start": post_window_start,
        "days_apart": days, "active": days < 90,
    }}


def query_warnings(observations):
    """Compare (URL, query, clicks, page total[, raw URL]) rows in one window and scope."""
    totals = {}
    visible = {}
    partial = set()
    for url, query, clicks, total, *variant in observations:
        if not url:
            continue
        if total is not None:
            total = _nonneg_int(total, "page_clicks")
            raw_url = variant[0] if variant else url
            totals.setdefault(url, set()).add((raw_url, total))
        if not isinstance(query, str) or not query.strip() or clicks is None or clicks < 0:
            partial.add(url)
        else:
            visible[url] = visible.get(url, 0) + clicks
    warnings = []
    for url, variants in sorted(totals.items()):
        values = {total for _, total in variants}
        if len(values) > 1:
            warnings.append({
                "code": "conflicting_page_clicks_variants", "url": url,
                "variants": [{"url": raw, "page_clicks": n} for raw, n in sorted(variants)],
            })
            continue
        total, = values
        # Anonymization is only one possible cause of a shortfall of at least one fifth.
        if url not in partial and total > 0 and visible[url] * 5 <= total * 4:
            warnings.append({"code": "gsc_anonymized_query_gap", "url": url, "page_clicks": total,
                             "visible_query_clicks": visible[url]})
    return warnings


def _aggregate_page_rows(
    rows: list[dict[str, Any]],
    *,
    brand_filter_mode: str,
    brand_re: re.Pattern[str] | None,
    row_label_prefix: str = "rows",
    query_observations: list | None = None,
) -> list[dict[str, Any]]:
    """Aggregate provenanced non-brand rows per URL without losing missing-observation completeness.

    If ANY non-brand observation for `(url, window)` has `clicks is None` OR `impressions is None`,
    the aggregated record records:
    - `clicks_complete = False`
    - `non_brand_clicks = None`
    - `clicks = None`
    - `observed_clicks_partial = <sum of non-None observed clicks>`
    """
    state: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"{row_label_prefix}[{idx}] must be an object")
        url, nb_clicks, impr, date_mod, include_rec = _extract_provenanced_non_brand_row(
            row,
            brand_filter_mode=brand_filter_mode,
            brand_re=brand_re,
            label=f"{row_label_prefix}[{idx}]",
        )
        if query_observations is not None:
            # Page totals include brand traffic. Never substitute a filtered aggregate for raw clicks.
            observed = row.get("clicks")
            if observed is not None:
                observed = _nonneg_int(observed, f"{row_label_prefix}[{idx}].clicks")
            if row.get("clicks_complete", True) is not True or row.get("impressions", 0) is None:
                observed = None
            if include_rec and observed is not None and (impr is None or nb_clicks is None or observed < nb_clicks):
                observed = None
            raw_url = (row.get("url") or row.get("page")).strip()
            query_observations.append((url, row.get("query"), observed, row.get("page_clicks"), raw_url))
        if not include_rec:
            continue
        if url not in state:
            state[url] = {
                "url": url,
                "clicks_complete": True,
                "impressions_complete": True,
                "observed_clicks_partial": 0,
                "observed_impressions_partial": 0,
                "date_modified": date_mod,
            }
        entry = state[url]
        # An upstream partial sum stays partial even if its numeric value is present.
        if "clicks_complete" in row:
            require(type(row["clicks_complete"]) is bool, "clicks_complete must be a boolean")
            if not row["clicks_complete"]:
                entry["clicks_complete"] = False
                if nb_clicks is None and row.get("observed_clicks_partial") is not None:
                    nb_clicks = _nonneg_int(row["observed_clicks_partial"], "observed_clicks_partial")
        if nb_clicks is None:
            entry["clicks_complete"] = False
        else:
            entry["observed_clicks_partial"] += nb_clicks
        if impr is None:
            entry["clicks_complete"] = False
            entry["impressions_complete"] = False
        else:
            entry["observed_impressions_partial"] += impr
        if date_mod is not None:
            if entry["date_modified"] is None or date_mod > entry["date_modified"]:
                entry["date_modified"] = date_mod

    records: list[dict[str, Any]] = []
    for u in sorted(state):
        st = state[u]
        complete = bool(st["clicks_complete"])
        if complete:
            records.append(
                {
                    "url": u,
                    "non_brand_clicks": st["observed_clicks_partial"],
                    "clicks": st["observed_clicks_partial"],
                    "clicks_complete": True,
                    "observed_clicks_partial": None,
                    "impressions": st["observed_impressions_partial"],
                    "date_modified": st["date_modified"],
                }
            )
        else:
            records.append(
                {
                    "url": u,
                    "non_brand_clicks": None,
                    "clicks": None,
                    "clicks_complete": False,
                    "observed_clicks_partial": st["observed_clicks_partial"],
                    "impressions": (
                        st["observed_impressions_partial"] if st["impressions_complete"] else None
                    ),
                    "date_modified": st["date_modified"],
                }
            )
    return records


def load_gsc_page_archive(archive_path: Path) -> dict[str, Any]:
    path = validate_no_linked_ancestors(archive_path, role="input")
    return validate_gsc_page_archive(read_json(path), source_label=str(path))


def validate_gsc_page_archive(doc: Any, *, source_label: str = "gsc_page_archive") -> dict[str, Any]:
    """Validate and normalize a page archive without synthesizing missing timestamps."""
    if not isinstance(doc, dict):
        raise ValueError(f"{source_label}: archive must be a JSON object")
    extra_top = sorted(set(doc.keys()) - PAGE_ARCHIVE_ALLOWED_TOP_KEYS)
    if extra_top:
        raise ValueError(f"{source_label}: unexpected top-level key(s) {extra_top!r}")
    if (
        doc.get("schema") != PAGE_ARCHIVE_SCHEMA
        or type(doc.get("version")) is not int
        or doc.get("version") != PAGE_ARCHIVE_VERSION
    ):
        raise ValueError(
            f"{source_label}: expected schema={PAGE_ARCHIVE_SCHEMA!r} and version={PAGE_ARCHIVE_VERSION}, "
            f"got schema={doc.get('schema')!r}, version={doc.get('version')!r}. "
            "If this is a v0.5.0 query-only gsc archive, regenerate with "
            "`geo-seo gsc archive <input_path> --archive <path> --site <url> --granularity page`."
        )
    if type(doc.get("granularity")) is not str or doc.get("granularity") != "page":
        raise ValueError(f"{source_label}: granularity must be 'page', got {doc.get('granularity')!r}")
    site = _normalize_site(doc.get("site"), f"{source_label}.site")
    raw_updated = doc.get("updated_at_utc")
    validated_updated: str | None = (
        None
        if raw_updated is None
        else _validate_iso_timestamp_strict(raw_updated, f"{source_label}.updated_at_utc")
    )
    raw_windows = doc.get("windows")
    if not isinstance(raw_windows, list):
        raise ValueError(f"{source_label}: 'windows' must be a list")

    validated_windows: list[dict[str, Any]] = []
    for widx, win in enumerate(raw_windows):
        wlbl = f"{source_label}.windows[{widx}]"
        if not isinstance(win, dict):
            raise ValueError(f"{wlbl} must be an object")
        extra_win = sorted(set(win.keys()) - PAGE_ARCHIVE_ALLOWED_WINDOW_KEYS)
        if extra_win:
            raise ValueError(f"{wlbl}: unexpected window key(s) {extra_win!r}")
        w_site = _normalize_site(win.get("site", site), f"{wlbl}.site")
        if w_site != site:
            raise ValueError(f"{wlbl}.site ({w_site}) does not match archive site ({site})")
        start_d, end_d, w_days = _validate_window_bounds(
            win.get("window_start"), win.get("window_end"), win.get("window_days"), wlbl
        )
        finalized = win.get("finalized")
        if type(finalized) is not bool:
            raise ValueError(f"{wlbl}.finalized must be a boolean, got {finalized!r}")
        mode, w_brand_regex, w_classifier_id = _brand_provenance(
            win.get("brand_filter_mode"), win.get("brand_regex"), win.get("classifier_id"), wlbl
        )
        raw_archived_at = win.get("archived_at_utc")
        validated_archived_at: str | None = (
            None
            if raw_archived_at is None
            else _validate_iso_timestamp_strict(raw_archived_at, f"{wlbl}.archived_at_utc")
        )
        records = win.get("records")
        if not isinstance(records, list):
            raise ValueError(f"{wlbl}.records must be a list")

        clean_records: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for ridx, rec in enumerate(records):
            rlbl = f"{wlbl}.records[{ridx}]"
            if not isinstance(rec, dict):
                raise ValueError(f"{rlbl} must be an object")
            if "non_brand_clicks" not in rec:
                raise ValueError(
                    f"Unclassified aggregate clicks rejected in {rlbl}: "
                    "archived page record must contain explicit 'non_brand_clicks'"
                )
            for req_key in PAGE_ARCHIVE_REQUIRED_RECORD_KEYS:
                if req_key not in rec:
                    raise ValueError(
                        f"{rlbl}: missing required record key {req_key!r} "
                        f"(all 7 keys {list(PAGE_ARCHIVE_REQUIRED_RECORD_KEYS)!r} are required)"
                    )
            extra_rec = sorted(set(rec.keys()) - PAGE_ARCHIVE_ALLOWED_RECORD_KEYS)
            if extra_rec:
                raise ValueError(f"{rlbl}: unexpected record key(s) {extra_rec!r}")
            url = _normalize_url(rec["url"], f"{rlbl}.url")
            if url in seen_urls:
                raise ValueError(f"{rlbl}: duplicate url {url!r} within the same window")
            seen_urls.add(url)

            raw_complete = rec["clicks_complete"]
            if type(raw_complete) is not bool:
                raise ValueError(f"{rlbl}.clicks_complete must be a boolean, got {raw_complete!r}")

            raw_clicks = rec["clicks"]
            raw_nb = rec["non_brand_clicks"]
            raw_partial = rec["observed_clicks_partial"]

            if raw_complete is True:
                if raw_clicks is None:
                    raise ValueError(
                        f"{rlbl}.clicks must be a non-negative integer when clicks_complete is True"
                    )
                clicks_val: int | None = _strict_nonneg_int(raw_clicks, f"{rlbl}.clicks")
                if raw_nb is None:
                    raise ValueError(
                        f"{rlbl}.non_brand_clicks must be a non-negative integer when clicks_complete is True"
                    )
                nb_val: int | None = _strict_nonneg_int(raw_nb, f"{rlbl}.non_brand_clicks")
                if nb_val > clicks_val:
                    raise ValueError(f"{rlbl}.non_brand_clicks must not exceed clicks")
                if raw_partial is not None:
                    raise ValueError(
                        f"{rlbl}.observed_clicks_partial must be None when clicks_complete is True, "
                        f"got {raw_partial!r}"
                    )
                partial_val: int | None = None
            else:
                if raw_clicks is not None:
                    raise ValueError(
                        f"{rlbl}.clicks must be None when clicks_complete is False, got {raw_clicks!r}"
                    )
                if raw_nb is not None:
                    raise ValueError(
                        f"{rlbl}.non_brand_clicks must be None when clicks_complete is False, got {raw_nb!r}"
                    )
                if raw_partial is None:
                    raise ValueError(
                        f"{rlbl}.observed_clicks_partial must be a non-negative integer when clicks_complete is False"
                    )
                clicks_val = None
                nb_val = None
                partial_val = _strict_nonneg_int(raw_partial, f"{rlbl}.observed_clicks_partial")

            raw_impr = rec["impressions"]
            impr = None if raw_impr is None else _strict_nonneg_int(raw_impr, f"{rlbl}.impressions")
            dmod = _parse_optional_iso_date(rec["date_modified"], f"{rlbl}.date_modified")
            clean_records.append(
                {
                    "url": url,
                    "non_brand_clicks": nb_val,
                    "clicks": clicks_val,
                    "clicks_complete": raw_complete,
                    "observed_clicks_partial": partial_val,
                    "impressions": impr,
                    "date_modified": dmod,
                }
            )

        validate_search_diagnostics(win, wlbl)
        validated_windows.append(
            {
                "site": w_site,
                "window_start": start_d.isoformat(),
                "window_end": end_d.isoformat(),
                "window_days": w_days,
                "finalized": finalized,
                "brand_filter_mode": mode,
                "brand_regex": w_brand_regex if mode == "brand_regex" else None,
                "classifier_id": w_classifier_id,
                "archived_at_utc": validated_archived_at,
                "records": clean_records,
                **{key: win[key] for key in ("query_warnings", "transition_guard") if key in win},
            }
        )

    validated_windows.sort(key=lambda w: (w["window_start"], w["window_end"]))
    return {
        "version": PAGE_ARCHIVE_VERSION,
        "schema": PAGE_ARCHIVE_SCHEMA,
        "granularity": "page",
        "site": site,
        "updated_at_utc": validated_updated,
        "windows": validated_windows,
    }


def archive_gsc_page_window(
    archive_path: Path,
    rows: list[dict[str, Any]],
    *,
    site: str,
    window_start: str,
    window_end: str,
    brand_filter_mode: str,
    reference_date: str | None = None,
    brand_regex: str | None = None,
    classifier_id: str | None = None,
    window_days: int | None = None,
    finalized: bool = True,
    allow_unfinalized: bool = False,
    lock_timeout_s: float = 10.0,
    transition_kind: str | None = None,
    pre_window_end: str | None = None,
) -> dict[str, Any]:
    """Aggregate non-brand observations and upsert one inclusive page window."""
    norm_site = _normalize_site(site)
    start = _parse_iso_date(window_start, "window_start")
    end = _parse_iso_date(window_end, "window_end")
    days = (end - start).days + 1
    require(days > 0, "window_end precedes window_start")
    if window_days is not None:
        require(type(window_days) is int and window_days == days, "window_days does not match date span")
    require(isinstance(finalized, bool), "finalized must be a boolean")
    require(isinstance(allow_unfinalized, bool), "allow_unfinalized must be a boolean")
    reference = (
        datetime.now(timezone.utc).date()
        if reference_date is None
        else _parse_iso_date(reference_date, "reference_date")
    )
    require(end <= reference, "Future GSC windows are not allowed")
    if finalized and (reference - end).days < GSC_FINALIZATION_LAG_DAYS:
        require(allow_unfinalized, "GSC 3-day finalization lag violated")
        finalized = False
    mode, pattern, classifier = _brand_provenance(brand_filter_mode, brand_regex, classifier_id, "window")
    require(isinstance(rows, list), "rows must be a list of GSC page rows")
    transition = transition_metadata(transition_kind, pre_window_end,
                                     window_start if transition_kind or pre_window_end else None)
    observations = [] if any(isinstance(r, dict) and r.get("page_clicks") is not None for r in rows) else None
    records = _aggregate_page_rows(
        rows,
        brand_filter_mode=mode,
        brand_re=re.compile(pattern, re.IGNORECASE) if pattern else None,
        query_observations=observations,
    )
    archived_urls = {record["url"] for record in records}
    warnings = query_warnings(obs for obs in (observations or ()) if obs[0] in archived_urls)

    def merge(doc):
        if doc is None:
            archive = {
                "version": PAGE_ARCHIVE_VERSION,
                "schema": PAGE_ARCHIVE_SCHEMA,
                "granularity": "page",
                "site": norm_site,
                "windows": [],
            }
        else:
            archive = validate_gsc_page_archive(doc, source_label=str(archive_path))
            require(archive["site"] == norm_site, "Archive belongs to a different site")
        now = _utc_now()
        window = {
            "site": norm_site,
            "window_start": window_start,
            "window_end": window_end,
            "window_days": days,
            "finalized": finalized,
            "brand_filter_mode": mode,
            "brand_regex": pattern,
            "classifier_id": classifier,
            "archived_at_utc": now,
            "records": records,
            **transition,
            **({"query_warnings": warnings} if warnings else {}),
        }

        def key(entry):
            return entry["window_start"], entry["window_end"]

        entries = [w for w in archive["windows"] if key(w) != key(window)]
        archive["windows"] = sorted([*entries, window], key=key)
        archive["updated_at_utc"] = now
        return archive

    return locked_atomic_json_update(archive_path, merge, lock_timeout_s=lock_timeout_s)


archive_gsc_page_snapshot = archive_gsc_page_window


def _render_mine_md(report):
    lines = [
        "# GSC Conversational & Question Query Mining",
        "",
        f"- Total input queries: {report['total_input_queries']}",
        f"- Long conversational (`{report['regexes']['long_conversational']}`): {report['counts']['long_conversational']}",
        f"- Question prefix (`{report['regexes']['question_prefix']}`): {report['counts']['question_prefix']}",
        f"- Unique matched candidates: {report['counts']['unique_matched']}",
        "",
        "| Query | Clicks | Impressions | CTR | Position | Buckets |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in report["top_buyer_candidates"]:
        lines.append(
            f"| {md(row['query'])} | {row['clicks']} | {row['impressions']} | "
            f"{md(row['ctr'])} | {row['position']} | {md(', '.join(row['matched_buckets']))} |"
        )
    return "\n".join(lines) + "\n"


def _render_mine_csv(report):
    buf = io.StringIO(newline="")
    fields = ["query", "clicks", "impressions", "ctr", "ctr_pct", "position", "word_count", "matched_buckets"]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for row in report["top_buyer_candidates"]:
        writer.writerow({**row, "matched_buckets": ",".join(row["matched_buckets"])})
    return buf.getvalue()


def configure(parser):
    sub = parser.add_subparsers(dest="gsc_cmd", required=True)

    mine = sub.add_parser("mine", help="Filter GSC CSV/JSON queries with AI-conversational and question regexes")
    mine.add_argument("input_path", type=Path, help="GSC CSV or JSON query export")
    mine.add_argument("--regex", dest="custom_regex", help="Optional extra regex filter")
    mine.add_argument("--top", type=int, default=50, help="Max ranked candidates to emit (default: 50)")
    mine.add_argument(
        "--min-impressions",
        type=int,
        default=0,
        help="Minimum impression floor to filter 1-impression CTR noise (default: 0)",
    )
    report_options(mine, csv=True)

    arch = sub.add_parser(
        "archive", help="Append a GSC CSV/JSON snapshot to a durable >16-month local archive"
    )
    arch.add_argument("input_path", type=Path, help="GSC CSV or JSON export")
    arch.add_argument("--archive", type=Path, required=True, help="Path to local JSON archive file")
    arch.add_argument("--site", required=True, help="Site property identifier (e.g. https://example.com)")
    arch.add_argument(
        "--date", dest="snapshot_date", default=date.today().isoformat(), help="Snapshot date YYYY-MM-DD"
    )
    arch.add_argument("--granularity", choices=("query", "page"), default="query")
    arch.add_argument("--transition-kind", choices=("domain", "url"))
    arch.add_argument("--pre-window-end", help="Last day before migration, compared with --window-start")
    arch.add_argument("--window-start")
    arch.add_argument("--window-end")
    arch.add_argument("--reference-date")
    arch.add_argument("--brand-filter-mode", choices=sorted(ALLOWED_BRAND_FILTER_MODES))
    arch.add_argument("--brand-regex")
    arch.add_argument("--classifier-id")
    arch.add_argument("--finalized", action=argparse.BooleanOptionalAction, default=True)
    arch.add_argument("--allow-unfinalized", action="store_true")
    arch.set_defaults(archive_parser=arch)


def run(args):
    if args.gsc_cmd == "archive" and getattr(args, "granularity", "query") == "page":
        missing = [
            "--" + name.replace("_", "-")
            for name in ("window_start", "window_end", "reference_date", "brand_filter_mode")
            if not getattr(args, name)
        ]
        if missing:
            args.archive_parser.error("--granularity page requires " + ", ".join(missing))
        distinct(args.input_path, args.archive)
        archive = archive_gsc_page_window(
            args.archive,
            load_gsc_input_rows(args.input_path),
            site=args.site,
            window_start=args.window_start,
            window_end=args.window_end,
            reference_date=args.reference_date,
            brand_filter_mode=args.brand_filter_mode,
            brand_regex=args.brand_regex,
            classifier_id=args.classifier_id,
            finalized=args.finalized,
            allow_unfinalized=args.allow_unfinalized,
            transition_kind=getattr(args, "transition_kind", None),
            pre_window_end=getattr(args, "pre_window_end", None),
        )
        print(pretty(archive), end="")
        return 0

    rows = load_gsc_rows(args.input_path)
    if args.gsc_cmd == "mine":
        report = mine_gsc_queries(
            rows,
            custom_regex=args.custom_regex,
            top_n=args.top,
            min_impressions=args.min_impressions,
        )
        emit(
            args,
            report,
            _render_mine_md(report),
            _render_mine_csv(report),
            inputs=(args.input_path,),
        )
        return 0

    summary = archive_gsc_snapshot(
        args.archive,
        rows,
        snapshot_date=args.snapshot_date,
        site=args.site,
    )
    print(pretty(summary), end="")
    return 0
