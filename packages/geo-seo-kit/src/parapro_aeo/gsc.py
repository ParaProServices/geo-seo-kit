"""Google Search Console query mining (conversational & question regexes) and >16-month archiving."""

import csv
import io
import math
import re
from datetime import date
from pathlib import Path

from .common import (
    MAX_BYTES,
    decode_json,
    emit,
    md,
    pretty,
    publish,
    read_bytes,
    read_json,
    read_text,
    report_options,
    require,
    string,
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

    if archive_path.exists():
        archive = decode_json(
            read_bytes(archive_path, limit=max_bytes).decode("utf-8-sig"),
            archive_path,
        )
        require(isinstance(archive, dict) and isinstance(archive.get("records"), list), "Invalid archive file")
        require(archive.get("site") == site_clean, "Archive belongs to a different site")
    else:
        archive = {"site": site_clean, "snapshots": [], "records": []}

    existing = {
        (rec["snapshot_date"], rec["query"].casefold()): rec
        for rec in archive["records"]
    }
    added = 0
    updated = 0
    for row in rows:
        q = string(row.get("query"), "query").strip()
        key = (snapshot_date, q.casefold())
        rec = {
            "snapshot_date": snapshot_date,
            "site": site_clean,
            **_query_row(q, row.get("clicks"), row.get("impressions"), row.get("ctr"), row.get("position")),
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
    new_archive = {
        "site": site_clean,
        "snapshots": snapshots,
        "total_records": len(records),
        "records": records,
    }
    serialized = pretty(new_archive)
    serialized_size = len(serialized.encode("utf-8"))
    require(
        serialized_size <= max_bytes,
        f"Serialized archive ({serialized_size} bytes) exceeds size limit ({max_bytes} bytes); "
        "partition snapshots into separate archive files.",
    )
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    publish({archive_path: serialized})
    return {
        "archive": str(archive_path),
        "site": site_clean,
        "snapshot_date": snapshot_date,
        "added": added,
        "updated": updated,
        "total_records": len(records),
        "total_snapshots": len(snapshots),
    }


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

    arch = sub.add_parser("archive", help="Append a GSC CSV/JSON snapshot to a durable >16-month local archive")
    arch.add_argument("input_path", type=Path, help="GSC CSV or JSON query export")
    arch.add_argument("--archive", type=Path, required=True, help="Path to local JSON archive file")
    arch.add_argument("--site", required=True, help="Site property identifier (e.g. https://commutation.app)")
    arch.add_argument("--date", dest="snapshot_date", default=date.today().isoformat(), help="Snapshot date YYYY-MM-DD")


def run(args):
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
