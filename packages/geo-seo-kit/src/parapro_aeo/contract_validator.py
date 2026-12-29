#!/usr/bin/env python3
"""Independently Hand-Authored Shared Recursive Schema Validator for geo-seo-kit v0.6.0.

Covers ALL 20 artifact variants (13 P2 dashboard families, including both visibility-history
ledger & trend shapes = 14 dashboard variants + 6 non-dashboard v0.6.0 schemas):
  Dashboard families (13 families / 14 variants):
    - history (visibility-history.v1 raw ledger AND trend)
    - scoreboard
    - semantic-audit
    - bot-logs
    - watch
    - attribution
    - prioritize
    - ctr-audit (ctr-audit.v1)
    - cro-audit (cro-audit.v1)
    - cohort-retention (cohort-retention.v1)
    - content-decay (content-decay.v1)
    - bing-ai (bing-ai.v1)
    - gsc-genai (gsc-genai.v1)
  Non-dashboard v0.6.0 schemas (6 schemas):
    - ctr-curve.v1
    - serp-font-widths.v1
    - crawl-status.v1
    - cohort-history.v1
    - gsc-page-archive.v1 (complete AND partial records with cross-field consistency)
    - passage-telemetry.v1

Design invariants (Round 9 — Astra R9-B1 + R9-H2):
- Hand-authored from the v0.6.0 specification (never auto-generated from producer code).
- 100% EXHAUSTIVE recursive validation across EVERY nested object, EVERY list element (`[*]`),
  and EVERY scalar slot (`int`/`float`/`bool`/`str`/`None`) — ZERO scalar-to-`["wrong"]` escapes!
- Enforces ALL declared §4.0 literal constraints, strict SemVer §2 (no leading zeros) / calendar-valid
  ISO-date & ISO-datetime formats, requiredness, non-nullability, and universal cross-field consistency
  invariants across `ctr-audit.v1`, `cro-audit.v1`, `cohort-retention.v1`, `content-decay.v1`,
  `ctr-curve.v1`, `serp-font-widths.v1`, and `gsc-page-archive.v1`.
- Strict exact type checking: rejects `bool` as `int`/`float`, rejects `NaN`/`Inf`, rejects
  unexpected `list`/`dict` in any scalar slot, and enforces closed/typed field validation on
  every known nested object.
- Enforces 100% parity with P6 on `gsc-page-archive.v1`: `granularity == "page"`, inclusive window
  date span (`window_start <= window_end` & `window_days == (end - start).days + 1`), normalized
  window-to-archive `site` parity, unique canonical record `url` per window, strict `brand_filter_mode`
  provenance (`brand_regex` / `classifier_id`), strict date-only `YYYY-MM-DD` `date_modified`, all 7
  required record keys, and complete vs. partial record cross-field consistency (`clicks_complete`).
- Shared directly by both P2 (`report_proto.py`) and P1 (`verify_contracts.py`).
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any, Callable
from urllib.parse import urlsplit

SUPPORTED_DASHBOARD_FAMILIES: tuple[str, ...] = (
    "history",
    "scoreboard",
    "semantic-audit",
    "bot-logs",
    "watch",
    "attribution",
    "prioritize",
    "ctr-audit",
    "cro-audit",
    "cohort-retention",
    "content-decay",
    "bing-ai",
    "gsc-genai",
)

SUPPORTED_NON_DASHBOARD_SCHEMAS: tuple[str, ...] = (
    "ctr-curve.v1",
    "serp-font-widths.v1",
    "crawl-status.v1",
    "cohort-history.v1",
    "gsc-page-archive.v1",
    "passage-telemetry.v1",
)

SUPPORTED_ARTIFACTS: tuple[str, ...] = SUPPORTED_DASHBOARD_FAMILIES + SUPPORTED_NON_DASHBOARD_SCHEMAS

WIDTH_CONFIDENCE_ENUM: frozenset[str] = frozenset({"high", "low"})
COHORT_CUTOFF_SEMANTICS_ENUM: frozenset[str] = frozenset(
    {"exclusive_next_day_utc", "inclusive_timestamp_lt_plus_1us"}
)
COHORT_AI_ENGINES: frozenset[str] = frozenset(
    {"chatgpt", "perplexity", "claude", "google_ai_uk", "gemini", "grok", "copilot", "meta_ai", "deepseek"}
)
DECAY_STATUS_ENUM: frozenset[str] = frozenset(
    {
        "healthy",
        "decaying",
        "recovered_blip",
        "stabilized_after_drop",
        "single_window_drop_watch",
        "insufficient_baseline",
        "insufficient_data",
        "incomparable_windows",
    }
)
GSC_BRAND_FILTER_MODES: frozenset[str] = frozenset(
    {"gsc_branded_classification", "brand_regex", "preclassified_verified"}
)
WATCH_STATUS_RECOMMENDATION: dict[str, str] = {
    "anomaly": "alert_owner_for_rollback",
    "live_issue": "fix_live_page",
    "data_error": "investigate_data_source",
    "waiting_for_data": "waiting_for_data",
    "ok": "keep_monitoring",
}
WATCH_BAD_STATUSES: frozenset[str] = frozenset({"anomaly", "live_issue", "data_error"})
SEMVER_RE = re.compile(r"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
ISO_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
ISO_TIMESTAMP_RE = re.compile(
    r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)
ISO_DATETIME_RE = re.compile(
    r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?\Z"
)

FAMILY_ALIASES: dict[str, str] = {
    "visibility-history.v1": "history",
    "geo-seo-kit.visibility-history.v1": "history",
    "ctr-audit.v1": "ctr-audit",
    "geo-seo-kit.ctr-audit.v1": "ctr-audit",
    "cro-audit.v1": "cro-audit",
    "geo-seo-kit.cro-audit.v1": "cro-audit",
    "cohort-retention.v1": "cohort-retention",
    "geo-seo-kit.cohort-retention.v1": "cohort-retention",
    "content-decay.v1": "content-decay",
    "geo-seo-kit.content-decay.v1": "content-decay",
    "bing-ai.v1": "bing-ai",
    "geo-seo-kit.bing-ai.v1": "bing-ai",
    "gsc-genai.v1": "gsc-genai",
    "geo-seo-kit.gsc-genai.v1": "gsc-genai",
    "ctr-curve": "ctr-curve.v1",
    "geo-seo-kit.ctr-curve.v1": "ctr-curve.v1",
    "serp-font-widths": "serp-font-widths.v1",
    "geo-seo-kit.serp-font-widths.v1": "serp-font-widths.v1",
    "crawl-status": "crawl-status.v1",
    "geo-seo-kit.crawl-status.v1": "crawl-status.v1",
    "cohort-history": "cohort-history.v1",
    "geo-seo-kit.cohort-history.v1": "cohort-history.v1",
    "gsc-page-archive": "gsc-page-archive.v1",
    "geo-seo-kit.gsc-page-archive.v1": "gsc-page-archive.v1",
    "passage-telemetry": "passage-telemetry.v1",
    "geo-seo-kit.passage-telemetry.v1": "passage-telemetry.v1",
}


class ContractValidationError(ValueError):
    """Raised when an artifact payload violates its recursive v0.6.0 contract schema."""


# ---------------------------------------------------------------------------
# Strict scalar and container validation primitives
# ---------------------------------------------------------------------------


def _fail(path: str, msg: str) -> None:
    raise ContractValidationError(f"{path}: {msg}")


def _req_dict(val: Any, path: str) -> dict[str, Any]:
    if not isinstance(val, dict):
        _fail(path, f"expected object, got {type(val).__name__}")
    return val


def _req_list(val: Any, path: str) -> list[Any]:
    if not isinstance(val, list):
        _fail(path, f"expected list, got {type(val).__name__}")
    return val


def _req_list_of_dicts(val: Any, path: str) -> list[dict[str, Any]]:
    items = _req_list(val, path)
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            _fail(f"{path}[{idx}]", f"expected object, got {type(item).__name__}")
    return items


def _req_list_of_strs(val: Any, path: str, *, non_empty_items: bool = False) -> list[str]:
    items = _req_list(val, path)
    for idx, item in enumerate(items):
        _req_str(item, f"{path}[{idx}]", non_empty=non_empty_items)
    return items


def _req_list_of_nums(
    val: Any,
    path: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    exact_len: int | None = None,
) -> list[float]:
    items = _req_list(val, path)
    if exact_len is not None and len(items) != exact_len:
        _fail(path, f"expected list of length {exact_len}, got {len(items)}")
    out: list[float] = []
    for idx, item in enumerate(items):
        out.append(_req_num(item, f"{path}[{idx}]", min_val=min_val, max_val=max_val))
    return out


def _req_bool(val: Any, path: str) -> bool:
    if type(val) is not bool:
        _fail(path, f"expected boolean, got {type(val).__name__} ({val!r})")
    return val


def _opt_bool(d: dict[str, Any], key: str, path: str, *, nullable: bool = False) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_bool(val, f"{path}.{key}")


def _req_int(
    val: Any,
    path: str,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    if type(val) is not int:
        _fail(path, f"expected integer (not bool/float), got {type(val).__name__} ({val!r})")
    if min_val is not None and val < min_val:
        _fail(path, f"integer {val} < minimum {min_val}")
    if max_val is not None and val > max_val:
        _fail(path, f"integer {val} > maximum {max_val}")
    return val


def _opt_int(
    d: dict[str, Any],
    key: str,
    path: str,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
    nullable: bool = False,
) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_int(val, f"{path}.{key}", min_val=min_val, max_val=max_val)


def _req_num(
    val: Any,
    path: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    if type(val) not in (int, float):
        _fail(path, f"expected finite number (not bool), got {type(val).__name__} ({val!r})")
    f = float(val)
    if not math.isfinite(f):
        _fail(path, f"expected finite number, got {val!r}")
    if min_val is not None and f < min_val:
        _fail(path, f"number {f} < minimum {min_val}")
    if max_val is not None and f > max_val:
        _fail(path, f"number {f} > maximum {max_val}")
    return f


def _opt_num(
    d: dict[str, Any],
    key: str,
    path: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    nullable: bool = False,
) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_num(val, f"{path}.{key}", min_val=min_val, max_val=max_val)


def _req_str(val: Any, path: str, *, non_empty: bool = False) -> str:
    if type(val) is not str:
        _fail(path, f"expected string, got {type(val).__name__} ({val!r})")
    if non_empty and not val.strip():
        _fail(path, "expected non-empty string")
    return val


def _opt_str(
    d: dict[str, Any],
    key: str,
    path: str,
    *,
    non_empty: bool = False,
    nullable: bool = False,
) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_str(val, f"{path}.{key}", non_empty=non_empty)


def _req_enum(val: Any, allowed: frozenset[str], path: str) -> str:
    s = _req_str(val, path, non_empty=True)
    if s not in allowed:
        _fail(path, f"expected one of {sorted(allowed)!r}, got {s!r}")
    return s


def _opt_enum(
    d: dict[str, Any],
    key: str,
    allowed: frozenset[str],
    path: str,
    *,
    nullable: bool = False,
) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_enum(val, allowed, f"{path}.{key}")


def _req_literal(val: Any, expected: str, path: str) -> str:
    s = _req_str(val, path, non_empty=True)
    if s != expected:
        _fail(path, f"expected exact literal {expected!r}, got {s!r}")
    return s


def _req_semver(val: Any, path: str) -> str:
    s = _req_str(val, path, non_empty=True)
    if not SEMVER_RE.match(s):
        _fail(path, f"expected strict SemVer 2.0 'MAJOR.MINOR.PATCH' (no leading zeros), got {s!r}")
    return s


def _req_iso_date(val: Any, path: str) -> str:
    s = _req_str(val, path, non_empty=True)
    if not ISO_DATE_RE.match(s):
        _fail(path, f"expected ISO date '^\\d{{4}}-\\d{{2}}-\\d{{2}}$', got {s!r}")
    try:
        dt.date.fromisoformat(s)
    except ValueError:
        _fail(path, f"invalid calendar ISO date {s!r}")
    return s


def _opt_iso_date(d: dict[str, Any], key: str, path: str, *, nullable: bool = False) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_iso_date(val, f"{path}.{key}")


def _parse_iso_timestamp_utc(val: Any, path: str) -> dt.datetime:
    s = _req_str(val, path, non_empty=True)
    if not ISO_TIMESTAMP_RE.match(s):
        _fail(path, f"expected strict ISO-8601 UTC/offset timestamp (YYYY-MM-DDTHH:MM:SSZ), got {s!r}")
    if not s.endswith("Z"):
        off_h = int(s[-5:-3])
        off_m = int(s[-2:])
        if not (0 <= off_h <= 23 and 0 <= off_m <= 59):
            _fail(path, f"invalid UTC offset hours/minutes in ISO-8601 timestamp {s!r}")
    norm = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt.date.fromisoformat(s[:10])
        parsed = dt.datetime.fromisoformat(norm)
    except (ValueError, OverflowError):
        _fail(path, f"invalid calendar ISO-8601 timestamp {s!r}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _fail(path, f"ISO-8601 timestamp must include timezone offset or 'Z', got {s!r}")
    if abs(parsed.utcoffset()) >= dt.timedelta(hours=24):
        _fail(path, f"ISO-8601 timestamp UTC offset out of range (<24h): {s!r}")
    try:
        return parsed.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError):
        _fail(path, f"ISO-8601 timestamp UTC conversion overflow: {s!r}")
        raise  # unreachable


def _req_iso_timestamp(val: Any, path: str) -> str:
    _parse_iso_timestamp_utc(val, path)
    return str(val)


def _opt_iso_timestamp(d: dict[str, Any], key: str, path: str, *, nullable: bool = False) -> None:
    if key not in d:
        return
    val = d[key]
    if nullable and val is None:
        return
    _req_iso_timestamp(val, f"{path}.{key}")


def _req_iso_date_or_datetime(val: Any, path: str) -> str:
    s = _req_str(val, path, non_empty=True)
    if ISO_DATE_RE.match(s):
        try:
            dt.date.fromisoformat(s)
        except ValueError:
            _fail(path, f"invalid calendar ISO date {s!r}")
        return s
    if ISO_DATETIME_RE.match(s):
        if len(s) >= 6 and s[-6] in ("+", "-") and s[-3] == ":":
            off_h = int(s[-5:-3])
            off_m = int(s[-2:])
            if not (0 <= off_h <= 23 and 0 <= off_m <= 59):
                _fail(path, f"invalid UTC offset hours/minutes in ISO datetime {s!r}")
        norm = s[:-1] + "+00:00" if s.endswith("Z") else s
        try:
            dt.date.fromisoformat(s[:10])
            parsed = dt.datetime.fromisoformat(norm)
            if parsed.tzinfo is not None:
                if parsed.utcoffset() is None or abs(parsed.utcoffset()) >= dt.timedelta(hours=24):
                    _fail(path, f"ISO-8601 datetime UTC offset out of range (<24h): {s!r}")
                parsed.astimezone(dt.timezone.utc)
        except (ValueError, OverflowError):
            _fail(path, f"invalid calendar ISO datetime or UTC conversion overflow: {s!r}")
        return s
    _fail(path, f"expected strict ISO-8601 date (YYYY-MM-DD) or datetime, got {s!r}")
    return s


def _normalize_gsc_url(raw: str, path: str) -> str:
    """Canonical URL normalizer matching P6 `decay_and_telemetry_proto._normalize_url`."""
    text = raw.strip()
    if not text:
        _fail(path, "expected non-empty URL string")
    sp = urlsplit(text)
    if sp.scheme.lower() in ("http", "https") and sp.hostname:
        scheme = sp.scheme.lower()
        host = sp.hostname.lower()
        upath = sp.path or "/"
        if upath != "/" and upath.endswith("/"):
            upath = upath.rstrip("/")
        query = f"?{sp.query}" if sp.query else ""
        return f"{scheme}://{host}{upath}{query}"
    return text.split("#", 1)[0].rstrip("/") or "/"


def _normalize_gsc_site(raw: str, path: str) -> str:
    """Canonical site normalizer matching P6 `decay_and_telemetry_proto._normalize_site`."""
    text = raw.strip()
    if not text:
        _fail(path, "expected non-empty site URL or sc-domain property")
    if text.lower().startswith("sc-domain:"):
        domain = text.split(":", 1)[1].strip().lower().rstrip("/")
        if not domain:
            _fail(path, "sc-domain property must include a domain")
        return f"sc-domain:{domain}"
    return _normalize_gsc_url(text, path).rstrip("/")


def _req_scalar(val: Any, path: str, *, nullable: bool = True) -> None:
    """Validate a single JSON scalar (int/float/bool/str/None), rejecting list/dict and NaN/Inf."""
    if val is None:
        if nullable:
            return
        _fail(path, "expected non-null scalar, got None")
    if type(val) is bool or type(val) is int or type(val) is str:
        return
    if type(val) is float:
        if not math.isfinite(val):
            _fail(path, f"expected finite float, got {val!r}")
        return
    _fail(path, f"expected scalar (int/float/bool/str/None), got {type(val).__name__} ({val!r})")


def _req_key(d: dict[str, Any], key: str, path: str) -> Any:
    if key not in d:
        _fail(path, f"missing required key {key!r}")
    return d[key]


def _req_schema(d: dict[str, Any], expected: str, path: str) -> None:
    val = _req_key(d, "schema", path)
    if val != expected:
        _fail(f"{path}.schema", f"expected {expected!r}, got {val!r}")


def _reject_unexpected_keys(d: dict[str, Any], allowed: frozenset[str], path: str) -> None:
    extra = sorted(set(d.keys()) - allowed)
    if extra:
        _fail(path, f"unexpected key(s) {extra!r} not permitted by closed schema")


def _validate_extra_scalar_only_keys(d: dict[str, Any], known: frozenset[str], path: str) -> None:
    """For open metadata bags (e.g., curve_source, prioritize.evidence), reject list/dict in extra scalar slots."""
    for k, v in d.items():
        if k in known:
            continue
        _req_str(k, f"{path} key", non_empty=True)
        _req_scalar(v, f"{path}.{k}", nullable=True)


def _validate_str_or_scalar_dict_list(items: Any, path: str) -> None:
    """Validate a list whose items are non-empty strings or flat objects of strict scalars."""
    lst = _req_list(items, path)
    for idx, it in enumerate(lst):
        ip = f"{path}[{idx}]"
        if type(it) is str:
            _req_str(it, ip, non_empty=True)
        elif isinstance(it, dict):
            for k, v in it.items():
                _req_str(k, f"{ip} key", non_empty=True)
                _req_scalar(v, f"{ip}.{k}", nullable=True)
        else:
            _fail(ip, f"expected string or object, got {type(it).__name__}")


# ---------------------------------------------------------------------------
# Reusable nested-object validators
# ---------------------------------------------------------------------------


def _validate_snippet_issue(issue: Any, path: str) -> None:
    obj = _req_dict(issue, path)
    _req_str(_req_key(obj, "code", path), f"{path}.code", non_empty=True)
    _req_str(_req_key(obj, "severity", path), f"{path}.severity", non_empty=True)
    _req_str(_req_key(obj, "message", path), f"{path}.message", non_empty=True)
    _reject_unexpected_keys(obj, frozenset({"code", "severity", "message"}), path)


def _validate_ctr_mismatch_warning(mw_raw: Any, path: str) -> None:
    mw = _req_dict(mw_raw, path)
    _opt_str(mw, "code", path, non_empty=True)
    _opt_num(mw, "supplied_ctr", path, min_val=0.0, max_val=1.0, nullable=True)
    _opt_num(mw, "computed_ctr", path, min_val=0.0, max_val=1.0, nullable=True)
    _opt_num(mw, "abs_diff", path, min_val=0.0)
    _opt_num(mw, "tolerance", path, min_val=0.0, max_val=1.0)
    _opt_str(mw, "message", path, non_empty=True)
    _reject_unexpected_keys(
        mw,
        frozenset({"code", "supplied_ctr", "computed_ctr", "abs_diff", "tolerance", "message"}),
        path,
    )


def _check_cohort_ratio(
    actual: Any,
    numerator: float,
    denominator: int,
    *,
    scale: float,
    path: str,
    tol: float = 0.02,
) -> None:
    """Verify nullable rounded cohort ratio against exact producer formula `round(scale * num / den, 2)`."""
    if denominator == 0:
        if actual is not None:
            _fail(path, f"expected None when denominator is 0, got {actual!r}")
        return
    if actual is None:
        _fail(path, f"expected numeric ratio when denominator={denominator} > 0, got None")
    expected = round(scale * numerator / denominator, 2)
    if abs(float(actual) - expected) > tol:
        _fail(path, f"ratio {actual!r} inconsistent with expected {expected:.2f} (tol={tol})")


def _validate_cohort_metric_block(block: Any, path: str) -> None:
    obj = _req_dict(block, path)
    if not obj:
        _fail(path, "cohort metric block must not be empty")
    _req_literal(_req_key(obj, "currency", path), "USD", f"{path}.currency")
    users = _req_int(_req_key(obj, "users", path), f"{path}.users", min_val=0)
    int_keys = (
        "users_acquired",
        "signups",
        "paid_users",
        "direct_paid_users",
        "paid_from_signups",
        "d7_eligible_users",
        "d7_retained_users",
        "d7_right_censored_excluded",
        "d30_eligible_users",
        "d30_retained_users",
        "d30_right_censored_excluded",
        "post_reference_activity_excluded",
        "post_reference_paid_excluded",
        "post_reference_signups_excluded",
    )
    for int_k in int_keys:
        _req_int(_req_key(obj, int_k, path), f"{path}.{int_k}", min_val=0)
    pct_keys = (
        "d7_retention_pct",
        "d30_retention_pct",
        "conversion_rate_pct",
        "signup_to_paid_pct",
        "visit_to_signup_pct",
    )
    for pct_k in pct_keys:
        pv = _req_key(obj, pct_k, path)
        if pv is not None:
            _req_num(pv, f"{path}.{pct_k}", min_val=0.0, max_val=100.0)
    nonnull_money_keys = (
        "total_revenue_usd",
        "post_reference_revenue_excluded_usd",
    )
    for money_k in nonnull_money_keys:
        _req_num(_req_key(obj, money_k, path), f"{path}.{money_k}", min_val=0.0)
    nullable_money_keys = (
        "arpu_usd",
        "arppu_usd",
    )
    for money_k in nullable_money_keys:
        mv = _req_key(obj, money_k, path)
        if mv is not None:
            _req_num(mv, f"{path}.{money_k}", min_val=0.0)
    _reject_unexpected_keys(
        obj,
        frozenset({"users", "currency", *int_keys, *pct_keys, *nonnull_money_keys, *nullable_money_keys}),
        path,
    )

    # Cross-field population, funnel, censoring & exact ratio invariants (Astra R9-B1 + R10-B1 + R10-H1)
    if obj["users_acquired"] != users:
        _fail(f"{path}.users_acquired", f"users_acquired ({obj['users_acquired']}) != users ({users})")
    for bounded_k in (
        "signups",
        "paid_users",
        "direct_paid_users",
        "paid_from_signups",
        "d7_eligible_users",
        "d7_retained_users",
        "d7_right_censored_excluded",
        "d30_eligible_users",
        "d30_retained_users",
        "d30_right_censored_excluded",
    ):
        if obj[bounded_k] > users:
            _fail(f"{path}.{bounded_k}", f"{bounded_k} ({obj[bounded_k]}) > users ({users})")
    if obj["paid_from_signups"] + obj["direct_paid_users"] != obj["paid_users"]:
        _fail(
            f"{path}.paid_users",
            f"paid_from_signups ({obj['paid_from_signups']}) + direct_paid_users ({obj['direct_paid_users']}) != paid_users ({obj['paid_users']})",
        )
    if obj["paid_from_signups"] > obj["signups"]:
        _fail(
            f"{path}.paid_from_signups",
            f"paid_from_signups ({obj['paid_from_signups']}) > signups ({obj['signups']})",
        )
    if obj["d7_eligible_users"] + obj["d7_right_censored_excluded"] != users:
        _fail(
            f"{path}.d7_eligible_users",
            f"d7_eligible_users ({obj['d7_eligible_users']}) + d7_right_censored_excluded ({obj['d7_right_censored_excluded']}) != users ({users})",
        )
    if obj["d30_eligible_users"] + obj["d30_right_censored_excluded"] != users:
        _fail(
            f"{path}.d30_eligible_users",
            f"d30_eligible_users ({obj['d30_eligible_users']}) + d30_right_censored_excluded ({obj['d30_right_censored_excluded']}) != users ({users})",
        )
    # Cross-horizon population monotonicity: every D30-eligible user is necessarily D7-eligible (Astra R12-M2)
    if obj["d30_eligible_users"] > obj["d7_eligible_users"]:
        _fail(
            f"{path}.d30_eligible_users",
            f"d30_eligible_users ({obj['d30_eligible_users']}) > d7_eligible_users ({obj['d7_eligible_users']}); every D30-eligible user must be D7-eligible",
        )
    if obj["d7_retained_users"] > obj["d7_eligible_users"]:
        _fail(
            f"{path}.d7_retained_users",
            f"d7_retained_users ({obj['d7_retained_users']}) > d7_eligible_users ({obj['d7_eligible_users']})",
        )
    if obj["d30_retained_users"] > obj["d30_eligible_users"]:
        _fail(
            f"{path}.d30_retained_users",
            f"d30_retained_users ({obj['d30_retained_users']}) > d30_eligible_users ({obj['d30_eligible_users']})",
        )

    total_rev = float(obj["total_revenue_usd"])
    _check_cohort_ratio(obj["visit_to_signup_pct"], obj["signups"], users, scale=100.0, path=f"{path}.visit_to_signup_pct")
    _check_cohort_ratio(obj["conversion_rate_pct"], obj["paid_users"], users, scale=100.0, path=f"{path}.conversion_rate_pct")
    _check_cohort_ratio(
        obj["signup_to_paid_pct"], obj["paid_from_signups"], obj["signups"], scale=100.0, path=f"{path}.signup_to_paid_pct"
    )
    _check_cohort_ratio(
        obj["d7_retention_pct"], obj["d7_retained_users"], obj["d7_eligible_users"], scale=100.0, path=f"{path}.d7_retention_pct"
    )
    _check_cohort_ratio(
        obj["d30_retention_pct"], obj["d30_retained_users"], obj["d30_eligible_users"], scale=100.0, path=f"{path}.d30_retention_pct"
    )
    _check_cohort_ratio(obj["arpu_usd"], total_rev, users, scale=1.0, path=f"{path}.arpu_usd")
    _check_cohort_ratio(obj["arppu_usd"], total_rev, obj["paid_users"], scale=1.0, path=f"{path}.arppu_usd")


def _validate_history_metric_trend(entry: Any, path: str) -> None:
    obj = _req_dict(entry, path)
    _req_int(_req_key(obj, "observations", path), f"{path}.observations", min_val=0)
    req_nullable_num_keys = (
        "baseline_value",
        "latest_value",
        "period_delta",
        "cumulative_delta",
    )
    for num_k in req_nullable_num_keys:
        nv = _req_key(obj, num_k, path)
        if nv is not None:
            _req_num(nv, f"{path}.{num_k}")
    opt_num_keys = (
        "previous_value",
        "period_delta_pct",
        "cumulative_delta_pct",
    )
    for num_k in opt_num_keys:
        _opt_num(obj, num_k, path, nullable=True)
    date_keys = ("baseline_date", "previous_date", "latest_date")
    for dk in date_keys:
        _opt_iso_date(obj, dk, path, nullable=True)
    dir_val = _req_key(obj, "direction", path)
    if dir_val is not None:
        _req_str(dir_val, f"{path}.direction", non_empty=True)
    _reject_unexpected_keys(
        obj,
        frozenset({"observations", *req_nullable_num_keys, *opt_num_keys, *date_keys, "direction"}),
        path,
    )


def _validate_history_snapshot_metrics(metrics: Any, path: str) -> None:
    m = _req_dict(metrics, path)
    for mk, mv in m.items():
        _req_str(mk, f"{path} key", non_empty=True)
        if mv is not None:
            _req_num(mv, f"{path}[{mk!r}]")


def _validate_ai_search_trend(ast_raw: Any, path: str) -> None:
    ast = _req_dict(ast_raw, path)
    str_keys = ("status", "note", "start_week", "end_week", "stale_reason", "totals_basis")
    for sk in str_keys:
        _opt_str(ast, sk, path, nullable=True)
    _opt_int(ast, "eligible_weeks", path, min_val=0)
    _opt_bool(ast, "includes_brand_searches", path)
    _opt_bool(ast, "stale", path)
    if "excluded_partial_weeks" in ast and ast["excluded_partial_weeks"] is not None:
        _validate_str_or_scalar_dict_list(ast["excluded_partial_weeks"], f"{path}.excluded_partial_weeks")
    num_keys = (
        "ai_share_delta_pp",
        "ai_share_end_pct",
        "ai_share_start_pct",
        "clicks_delta",
        "clicks_delta_pct",
        "clicks_end",
        "clicks_start",
        "impressions_delta",
        "impressions_delta_pct",
        "impressions_end",
        "impressions_start",
    )
    for an in num_keys:
        _opt_num(ast, an, path, nullable=True)
    _reject_unexpected_keys(
        ast,
        frozenset(
            {
                *str_keys,
                "eligible_weeks",
                "includes_brand_searches",
                "stale",
                "excluded_partial_weeks",
                *num_keys,
            }
        ),
        path,
    )


def _validate_known_search_update(upd: Any, path: str) -> None:
    if type(upd) is str:
        _req_str(upd, path, non_empty=True)
        return
    obj = _req_dict(upd, path)
    str_keys = ("id", "name", "category", "status", "source", "note", "notes")
    date_keys = ("start_date", "end_date", "announced_date")
    for sk in str_keys:
        _opt_str(obj, sk, path, nullable=True)
    for dk in date_keys:
        _opt_iso_date(obj, dk, path, nullable=True)
    _reject_unexpected_keys(obj, frozenset(str_keys + date_keys), path)


def _validate_scoreboard_tracks_block(tracks_raw: Any, path: str) -> None:
    tracks = _req_dict(tracks_raw, path)
    _opt_bool(tracks, "ok", path)
    _opt_str(tracks, "status", path, nullable=True)
    _opt_int(tracks, "total_pages", path, min_val=0)
    _opt_str(tracks, "t1_regex", path, nullable=True)
    if "t2_paths" in tracks and tracks["t2_paths"] is not None:
        _req_list_of_strs(tracks["t2_paths"], f"{path}.t2_paths")
    _opt_str(tracks, "note", path, nullable=True)
    _opt_str(tracks, "totals_basis", path, nullable=True)
    _opt_bool(tracks, "includes_brand_searches", path)
    for tk in ("track_1", "track_2", "track_3", "track_4"):
        if tk in tracks and tracks[tk] is not None:
            tb = _req_dict(tracks[tk], f"{path}.{tk}")
            tp = f"{path}.{tk}"
            _req_int(_req_key(tb, "pages_count", tp), f"{tp}.pages_count", min_val=0)
            _req_int(_req_key(tb, "clicks", tp), f"{tp}.clicks", min_val=0)
            _req_int(_req_key(tb, "impressions", tp), f"{tp}.impressions", min_val=0)
            ctr_v = _req_key(tb, "ctr_pct", tp)
            if ctr_v is not None:
                _req_num(ctr_v, f"{tp}.ctr_pct")
            _opt_str(tb, "name", tp, nullable=True)
            _opt_str(tb, "status", tp, nullable=True)
            _opt_str(tb, "note", tp, nullable=True)
            if "position_range" in tb and tb["position_range"] is not None:
                _req_list_of_nums(tb["position_range"], f"{tp}.position_range", min_val=0.0, exact_len=2)
            if "pages" in tb and tb["pages"] is not None:
                tpages = _req_list_of_dicts(tb["pages"], f"{tp}.pages")
                for pidx, tpg in enumerate(tpages):
                    pp = f"{tp}.pages[{pidx}]"
                    _opt_str(tpg, "url", pp)
                    _opt_str(tpg, "path", pp)
                    _opt_int(tpg, "clicks", pp, min_val=0)
                    _opt_int(tpg, "impressions", pp, min_val=0)
                    _opt_num(tpg, "ctr_pct", pp, nullable=True)
                    _opt_num(tpg, "position", pp, nullable=True)
                    _reject_unexpected_keys(
                        tpg,
                        frozenset({"url", "path", "clicks", "impressions", "ctr_pct", "position"}),
                        pp,
                    )
            _reject_unexpected_keys(
                tb,
                frozenset(
                    {
                        "pages_count",
                        "clicks",
                        "impressions",
                        "ctr_pct",
                        "name",
                        "status",
                        "note",
                        "position_range",
                        "pages",
                    }
                ),
                tp,
            )
    _reject_unexpected_keys(
        tracks,
        frozenset(
            {
                "ok",
                "status",
                "total_pages",
                "t1_regex",
                "t2_paths",
                "note",
                "totals_basis",
                "includes_brand_searches",
                "track_1",
                "track_2",
                "track_3",
                "track_4",
            }
        ),
        path,
    )


def _validate_path_hit_list(items_raw: Any, path: str, *, allow_strings: bool = False) -> None:
    items = _req_list(items_raw, path)
    for idx, item in enumerate(items):
        ip = f"{path}[{idx}]"
        if allow_strings and type(item) is str:
            _req_str(item, ip, non_empty=True)
            continue
        obj = _req_dict(item, ip)
        _req_str(_req_key(obj, "path", ip), f"{ip}.path", non_empty=True)
        _req_int(_req_key(obj, "hits", ip), f"{ip}.hits", min_val=0)
        _opt_int(obj, "status_404_hits", ip, min_val=0)
        _opt_int(obj, "blocked_hits", ip, min_val=0)
        _reject_unexpected_keys(obj, frozenset({"path", "hits", "status_404_hits", "blocked_hits"}), ip)


def _validate_key_hits_list(items_raw: Any, path: str, key_name: str) -> None:
    items = _req_list(items_raw, path)
    for idx, item in enumerate(items):
        ip = f"{path}[{idx}]"
        if type(item) is str:
            _req_str(item, ip, non_empty=True)
            continue
        obj = _req_dict(item, ip)
        kv = _req_key(obj, key_name, ip)
        if type(kv) is int:
            _req_int(kv, f"{ip}.{key_name}", min_val=0)
        else:
            _req_str(kv, f"{ip}.{key_name}", non_empty=True)
        _req_int(_req_key(obj, "hits", ip), f"{ip}.hits", min_val=0)
        _reject_unexpected_keys(obj, frozenset({key_name, "hits"}), ip)


def _validate_watch_traffic_check(tc_raw: Any, path: str) -> None:
    tc = _req_dict(tc_raw, path)
    str_keys = ("status", "recommendation", "error", "note", "reason")
    for sk in str_keys:
        _opt_str(tc, sk, path, nullable=True)
    bool_keys = ("anomaly", "window_complete", "ok", "skipped")
    for bk in bool_keys:
        _opt_bool(tc, bk, path, nullable=True)
    num_keys = ("clicks_delta_pct", "impressions_delta_pct", "ctr_delta_pct")
    for nk in num_keys:
        _opt_num(tc, nk, path, nullable=True)
    int_keys = (
        "baseline_clicks",
        "current_clicks",
        "baseline_impressions",
        "current_impressions",
        "required_window_days",
        "current_window_days",
        "gsc_lag_days",
        "finalized_days",
    )
    for ik in int_keys:
        _opt_int(tc, ik, path, min_val=0, nullable=True)
    if "alerts" in tc and tc["alerts"] is not None:
        _req_list_of_strs(tc["alerts"], f"{path}.alerts")
    _reject_unexpected_keys(tc, frozenset({*str_keys, *bool_keys, *num_keys, *int_keys, "alerts"}), path)


def _validate_watch_live_check(lc_raw: Any, path: str) -> None:
    lc = _req_dict(lc_raw, path)
    bool_keys = ("skipped", "ok", "robots_noindex", "has_canonical", "has_h1", "has_title")
    for bk in bool_keys:
        _opt_bool(lc, bk, path, nullable=True)
    str_keys = ("reason", "status", "error", "final_url", "canonical_url", "title", "h1", "url")
    for sk in str_keys:
        _opt_str(lc, sk, path, nullable=True)
    int_keys = ("status_code", "http_status", "word_count")
    for ik in int_keys:
        _opt_int(lc, ik, path, min_val=0, nullable=True)
    if "issues" in lc and lc["issues"] is not None:
        _validate_str_or_scalar_dict_list(lc["issues"], f"{path}.issues")
    if "alerts" in lc and lc["alerts"] is not None:
        _validate_str_or_scalar_dict_list(lc["alerts"], f"{path}.alerts")
    _reject_unexpected_keys(lc, frozenset({*bool_keys, *str_keys, *int_keys, "issues", "alerts"}), path)


# ---------------------------------------------------------------------------
# Per-family / per-schema recursive validators (all 18 artifact variants)
# ---------------------------------------------------------------------------


def _validate_history(payload: Any) -> None:
    path = "history"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.visibility-history.v1", path)

    if "brands" in obj:
        # Trend payload shape (variant 1 of history)
        if "version" in obj:
            ver = _req_int(obj["version"], f"{path}.version")
            if ver != 1:
                _fail(f"{path}.version", f"Unsupported visibility-history trend version {ver!r} (expected 1)")
        _opt_bool(obj, "ok", path)
        _opt_bool(obj, "normalized_from_ledger", path)
        _opt_str(obj, "brand_filter", path, nullable=True)
        _opt_str(obj, "brand", path, non_empty=True, nullable=True)
        _opt_iso_date(obj, "first_date", path, nullable=True)
        _opt_iso_date(obj, "latest_date", path, nullable=True)
        if "metrics" in obj and obj["metrics"] is not None:
            top_m = _req_dict(obj["metrics"], f"{path}.metrics")
            for mk, mv in top_m.items():
                _req_str(mk, f"{path}.metrics key", non_empty=True)
                _validate_history_metric_trend(mv, f"{path}.metrics[{mk!r}]")

        brands = _req_list_of_dicts(_req_key(obj, "brands", path), f"{path}.brands")
        brand_count = _req_int(_req_key(obj, "brand_count", path), f"{path}.brand_count", min_val=0)
        if brand_count != len(brands):
            _fail(f"{path}.brand_count", f"brand_count ({brand_count}) != len(brands) ({len(brands)})")
        total_snapshots = _req_int(_req_key(obj, "total_snapshots", path), f"{path}.total_snapshots", min_val=0)

        snap_sum = 0
        for idx, br in enumerate(brands):
            bp = f"{path}.brands[{idx}]"
            _req_str(_req_key(br, "brand", bp), f"{bp}.brand", non_empty=True)
            fd_val = _req_key(br, "first_date", bp)
            if fd_val is not None:
                _req_iso_date(fd_val, f"{bp}.first_date")
            ld_val = _req_key(br, "latest_date", bp)
            if ld_val is not None:
                _req_iso_date(ld_val, f"{bp}.latest_date")
            sc = _req_int(_req_key(br, "snapshot_count", bp), f"{bp}.snapshot_count", min_val=0)
            br_metrics = _req_dict(_req_key(br, "metrics", bp), f"{bp}.metrics")
            for mk, mv in br_metrics.items():
                _req_str(mk, f"{bp}.metrics key", non_empty=True)
                _validate_history_metric_trend(mv, f"{bp}.metrics[{mk!r}]")
            snaps = _req_list_of_dicts(_req_key(br, "snapshots", bp), f"{bp}.snapshots")
            if len(snaps) != sc:
                _fail(f"{bp}.snapshot_count", f"snapshot_count ({sc}) != len(snapshots) ({len(snaps)})")
            for sidx, snap in enumerate(snaps):
                sp = f"{bp}.snapshots[{sidx}]"
                _req_iso_date(_req_key(snap, "date", sp), f"{sp}.date")
                _opt_str(snap, "brand", sp, non_empty=True)
                _opt_iso_timestamp(snap, "recorded_at_utc", sp, nullable=True)
                if "sources" in snap and snap["sources"] is not None:
                    _validate_str_or_scalar_dict_list(snap["sources"], f"{sp}.sources")
                _validate_history_snapshot_metrics(_req_key(snap, "metrics", sp), f"{sp}.metrics")
                _reject_unexpected_keys(snap, frozenset({"date", "brand", "recorded_at_utc", "sources", "metrics"}), sp)
            _reject_unexpected_keys(
                br,
                frozenset({"brand", "first_date", "latest_date", "snapshot_count", "metrics", "snapshots"}),
                bp,
            )
            snap_sum += sc

        if snap_sum != total_snapshots:
            _fail(f"{path}.total_snapshots", f"total_snapshots ({total_snapshots}) != sum(snapshot_count) ({snap_sum})")
        _reject_unexpected_keys(
            obj,
            frozenset(
                {
                    "schema",
                    "version",
                    "ok",
                    "normalized_from_ledger",
                    "brand_filter",
                    "brand",
                    "first_date",
                    "latest_date",
                    "metrics",
                    "brands",
                    "brand_count",
                    "total_snapshots",
                }
            ),
            path,
        )
        return

    # Raw ledger shape (variant 2 of history)
    ver = _req_int(_req_key(obj, "version", path), f"{path}.version")
    if ver != 1:
        _fail(f"{path}.version", f"Unsupported visibility-history ledger version {ver!r} (expected 1)")
    _opt_iso_timestamp(obj, "updated_at_utc", path, nullable=True)
    entries = _req_list_of_dicts(_req_key(obj, "entries", path), f"{path}.entries")
    for idx, entry in enumerate(entries):
        ep = f"{path}.entries[{idx}]"
        _req_str(_req_key(entry, "brand", ep), f"{ep}.brand", non_empty=True)
        _req_iso_date(_req_key(entry, "date", ep), f"{ep}.date")
        _opt_iso_timestamp(entry, "recorded_at_utc", ep, nullable=True)
        if "sources" in entry and entry["sources"] is not None:
            _validate_str_or_scalar_dict_list(entry["sources"], f"{ep}.sources")
        _validate_history_snapshot_metrics(_req_key(entry, "metrics", ep), f"{ep}.metrics")
        _reject_unexpected_keys(entry, frozenset({"brand", "date", "recorded_at_utc", "sources", "metrics"}), ep)
    _reject_unexpected_keys(obj, frozenset({"schema", "version", "updated_at_utc", "entries"}), path)


def _validate_scoreboard(payload: Any) -> None:
    path = "scoreboard"
    obj = _req_dict(payload, path)
    _opt_bool(obj, "ok", path)
    _opt_bool(obj, "ai_ok", path)
    _opt_iso_date(obj, "ai_data_start", path, nullable=True)
    _opt_str(obj, "brand_regex", path, nullable=True)
    _opt_str(obj, "t1_regex", path, nullable=True)
    if "ai_errors" in obj and obj["ai_errors"] is not None:
        _validate_str_or_scalar_dict_list(obj["ai_errors"], f"{path}.ai_errors")
    if "t2_paths" in obj and obj["t2_paths"] is not None:
        _req_list_of_strs(obj["t2_paths"], f"{path}.t2_paths")

    curve = _req_dict(_req_key(obj, "curve", path), f"{path}.curve")
    cp = f"{path}.curve"
    _opt_bool(curve, "ok", cp)
    _opt_int(curve, "weeks_analyzed", cp, min_val=0)
    _opt_int(curve, "valid_non_brand_weeks", cp, min_val=0)
    _opt_str(curve, "baseline_week", cp, nullable=True)
    _opt_str(curve, "latest_week", cp, nullable=True)
    _opt_str(curve, "brand_regex", cp, nullable=True)
    for mk in ("clicks_multiplier", "impressions_multiplier", "queries_with_clicks_multiplier"):
        _opt_num(curve, mk, cp, nullable=True)
    if "ai_errors" in curve and curve["ai_errors"] is not None:
        _validate_str_or_scalar_dict_list(curve["ai_errors"], f"{cp}.ai_errors")
    if "non_brand_errors" in curve and curve["non_brand_errors"] is not None:
        _validate_str_or_scalar_dict_list(curve["non_brand_errors"], f"{cp}.non_brand_errors")
    if "ai_search_trend" in curve and curve["ai_search_trend"] is not None:
        _validate_ai_search_trend(curve["ai_search_trend"], f"{cp}.ai_search_trend")
    weeks = _req_list_of_dicts(_req_key(curve, "weeks", cp), f"{cp}.weeks")
    week_num_keys = (
        "non_brand_clicks",
        "clicks",
        "non_brand_impressions",
        "non_brand_ctr_pct",
        "non_brand_queries_with_clicks",
        "brand_clicks",
        "brand_impressions",
        "clicks_wow_delta",
        "clicks_wow_pct",
        "impressions_wow_delta",
        "impressions_wow_pct",
        "queries_with_clicks_wow_delta",
        "clicks_multiplier_vs_baseline",
        "impressions_multiplier_vs_baseline",
        "queries_multiplier_vs_baseline",
    )
    for idx, wk in enumerate(weeks):
        wp = f"{cp}.weeks[{idx}]"
        has_lbl = (isinstance(wk.get("week"), str) and bool(wk["week"].strip())) or (
            isinstance(wk.get("start_date"), str) and bool(wk["start_date"].strip())
        )
        if not has_lbl:
            _fail(wp, "expected non-empty string 'week' or 'start_date'")
        if "non_brand_clicks" not in wk and "clicks" not in wk:
            _fail(wp, "missing required display click metric ('non_brand_clicks' or 'clicks')")
        _opt_str(wk, "week", wp, non_empty=True)
        _opt_iso_date(wk, "start_date", wp)
        _opt_iso_date(wk, "end_date", wp, nullable=True)
        _opt_str(wk, "status", wp, nullable=True)
        for num_k in week_num_keys:
            _opt_num(wk, num_k, wp, nullable=True)
        if "overlapping_search_updates" in wk and wk["overlapping_search_updates"] is not None:
            _req_list_of_strs(wk["overlapping_search_updates"], f"{wp}.overlapping_search_updates", non_empty_items=True)
        if "top_queries" in wk and wk["top_queries"] is not None:
            tqs = _req_list_of_dicts(wk["top_queries"], f"{wp}.top_queries")
            for qidx, tq in enumerate(tqs):
                qp = f"{wp}.top_queries[{qidx}]"
                _opt_str(tq, "query", qp)
                for qnum in ("clicks", "impressions", "ctr_pct", "position"):
                    _opt_num(tq, qnum, qp, nullable=True)
                _reject_unexpected_keys(tq, frozenset({"query", "clicks", "impressions", "ctr_pct", "position"}), qp)
        if "ai_search" in wk and wk["ai_search"] is not None:
            ais = _req_dict(wk["ai_search"], f"{wp}.ai_search")
            ap = f"{wp}.ai_search"
            _opt_bool(ais, "includes_brand_searches", ap)
            _opt_bool(ais, "partial_window", ap)
            _opt_iso_date(ais, "ai_data_start", ap, nullable=True)
            ais_str_keys = ("status", "note", "totals_basis", "share_status")
            for ak in ais_str_keys:
                _opt_str(ais, ak, ap, nullable=True)
            ais_num_keys = ("clicks", "impressions", "ctr_pct", "ai_share_of_site_impressions_pct")
            for an in ais_num_keys:
                _opt_num(ais, an, ap, nullable=True)
            _reject_unexpected_keys(
                ais,
                frozenset({"includes_brand_searches", "partial_window", "ai_data_start", *ais_str_keys, *ais_num_keys}),
                ap,
            )
        _reject_unexpected_keys(
            wk,
            frozenset(
                {
                    "week",
                    "start_date",
                    "end_date",
                    "status",
                    *week_num_keys,
                    "overlapping_search_updates",
                    "top_queries",
                    "ai_search",
                }
            ),
            wp,
        )
    _reject_unexpected_keys(
        curve,
        frozenset(
            {
                "ok",
                "weeks_analyzed",
                "valid_non_brand_weeks",
                "baseline_week",
                "latest_week",
                "brand_regex",
                "clicks_multiplier",
                "impressions_multiplier",
                "queries_with_clicks_multiplier",
                "ai_errors",
                "non_brand_errors",
                "ai_search_trend",
                "weeks",
            }
        ),
        cp,
    )

    _validate_ai_search_trend(_req_key(obj, "ai_search_trend", path), f"{path}.ai_search_trend")

    updates = _req_list(_req_key(obj, "known_search_updates", path), f"{path}.known_search_updates")
    for idx, upd in enumerate(updates):
        _validate_known_search_update(upd, f"{path}.known_search_updates[{idx}]")

    if "tracks" in obj and obj["tracks"] is not None:
        _validate_scoreboard_tracks_block(obj["tracks"], f"{path}.tracks")
    if "tracks_ai" in obj and obj["tracks_ai"] is not None:
        _validate_scoreboard_tracks_block(obj["tracks_ai"], f"{path}.tracks_ai")

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "ok",
                "ai_ok",
                "ai_data_start",
                "brand_regex",
                "t1_regex",
                "t2_paths",
                "ai_errors",
                "curve",
                "ai_search_trend",
                "known_search_updates",
                "tracks",
                "tracks_ai",
            }
        ),
        path,
    )


def _validate_semantic_pairs(obj, path, pair_str_keys, pair_num_keys, pair_bool_keys):
    for pair_list_k in ("cannibalization_pairs", "broken_cluster_link_gaps", "semantic_outliers"):
        items = _req_list_of_dicts(_req_key(obj, pair_list_k, path), f"{path}.{pair_list_k}")
        for idx, it in enumerate(items):
            ip = f"{path}.{pair_list_k}[{idx}]"
            if pair_list_k == "semantic_outliers":
                _req_str(_req_key(it, "url", ip), f"{ip}.url", non_empty=True)
            for sk in pair_str_keys:
                _opt_str(it, sk, ip, nullable=True)
            for nk in pair_num_keys:
                _opt_num(it, nk, ip, nullable=True)
            for bk in pair_bool_keys:
                _opt_bool(it, bk, ip, nullable=True)
            _reject_unexpected_keys(it, frozenset({*pair_str_keys, *pair_num_keys, *pair_bool_keys}), ip)


def _validate_semantic_audit(payload: Any) -> None:
    path = "semantic-audit"
    obj = _req_dict(payload, path)
    _opt_bool(obj, "ok", path)
    _opt_bool(obj, "approximate", path)
    _req_str(_req_key(obj, "scoring_backend", path), f"{path}.scoring_backend", non_empty=True)
    for int_k in ("broken_cluster_link_gaps_total", "cannibalization_pairs_total"):
        _opt_int(obj, int_k, path, min_val=0)
    for bool_k in ("broken_cluster_link_gaps_truncated", "cannibalization_pairs_truncated"):
        _opt_bool(obj, bool_k, path)
    if "vector_models" in obj and obj["vector_models"] is not None:
        _validate_str_or_scalar_dict_list(obj["vector_models"], f"{path}.vector_models")
    if "anaphora_warnings" in obj and obj["anaphora_warnings"] is not None:
        _validate_str_or_scalar_dict_list(obj["anaphora_warnings"], f"{path}.anaphora_warnings")
    if "fanout_coverage" in obj and obj["fanout_coverage"] is not None:
        fc_items = _req_list_of_dicts(obj["fanout_coverage"], f"{path}.fanout_coverage")
        for idx, fc in enumerate(fc_items):
            fp = f"{path}.fanout_coverage[{idx}]"
            for sk in ("query", "best_url", "best_title", "category", "status"):
                _opt_str(fc, sk, fp, nullable=True)
            _opt_bool(fc, "covered", fp, nullable=True)
            for nk in ("best_similarity", "similarity", "score", "threshold"):
                _opt_num(fc, nk, fp, nullable=True)
            _validate_extra_scalar_only_keys(
                fc,
                frozenset({"query", "best_url", "best_title", "category", "status", "covered", "best_similarity", "similarity", "score", "threshold"}),
                fp,
            )

    pca = _req_dict(_req_key(obj, "pca", path), f"{path}.pca")
    pcap = f"{path}.pca"
    _opt_str(pca, "backend", pcap, nullable=True)
    for pk in ("pc1_variance_pct", "pc2_variance_pct", "variance_explained_pct"):
        _opt_num(pca, pk, pcap, nullable=True)
    coords = _req_list_of_dicts(_req_key(pca, "coordinates", pcap), f"{pcap}.coordinates")
    for idx, coord in enumerate(coords):
        cp = f"{pcap}.coordinates[{idx}]"
        _req_str(_req_key(coord, "url", cp), f"{cp}.url", non_empty=True)
        for sk in ("title", "category", "disposition"):
            _opt_str(coord, sk, cp, nullable=True)
        has_pc = ("pc1" in coord and coord["pc1"] is not None) and ("pc2" in coord and coord["pc2"] is not None)
        has_xy = ("x" in coord and coord["x"] is not None) and ("y" in coord and coord["y"] is not None)
        if not (has_pc or has_xy):
            _fail(cp, "expected finite numeric 2D coordinates ('pc1'+'pc2' or 'x'+'y')")
        for ak in ("pc1", "pc2", "x", "y"):
            _opt_num(coord, ak, cp, nullable=True)
        _reject_unexpected_keys(coord, frozenset({"url", "title", "category", "disposition", "pc1", "pc2", "x", "y"}), cp)
    _reject_unexpected_keys(
        pca,
        frozenset({"backend", "pc1_variance_pct", "pc2_variance_pct", "variance_explained_pct", "coordinates"}),
        pcap,
    )

    pair_str_keys = (
        "url",
        "title",
        "url_a",
        "url_b",
        "title_a",
        "title_b",
        "source_url",
        "target_url",
        "source_title",
        "target_title",
        "category",
        "disposition",
        "reason",
        "recommendation",
    )
    pair_num_keys = (
        "similarity",
        "score",
        "centroid_similarity",
        "avg_site_similarity",
        "avg_category_similarity",
        "z_score",
    )
    pair_bool_keys = ("same_category", "links_missing")
    _validate_semantic_pairs(obj, path, pair_str_keys, pair_num_keys, pair_bool_keys)

    pages = _req_list_of_dicts(_req_key(obj, "pages", path), f"{path}.pages")
    for idx, pg in enumerate(pages):
        pp = f"{path}.pages[{idx}]"
        _req_str(_req_key(pg, "url", pp), f"{pp}.url", non_empty=True)
        for sk in ("title", "category", "disposition", "target_query"):
            _opt_str(pg, sk, pp, nullable=True)
        _opt_int(pg, "passage_count", pp, min_val=0)
        _opt_int(pg, "anaphora_warning_count", pp, min_val=0)
        for nk in ("avg_category_similarity", "avg_site_similarity", "centroid_similarity", "fanout_coverage_pct"):
            _opt_num(pg, nk, pp, nullable=True)
        if "pca" in pg and pg["pca"] is not None:
            pg_pca = _req_dict(pg["pca"], f"{pp}.pca")
            for ak in ("pc1", "pc2", "x", "y"):
                _opt_num(pg_pca, ak, f"{pp}.pca", nullable=True)
            _reject_unexpected_keys(pg_pca, frozenset({"pc1", "pc2", "x", "y"}), f"{pp}.pca")
        if "reasons" in pg and pg["reasons"] is not None:
            _req_list_of_strs(pg["reasons"], f"{pp}.reasons")
        _reject_unexpected_keys(
            pg,
            frozenset(
                {
                    "url",
                    "title",
                    "category",
                    "disposition",
                    "target_query",
                    "passage_count",
                    "anaphora_warning_count",
                    "avg_category_similarity",
                    "avg_site_similarity",
                    "centroid_similarity",
                    "fanout_coverage_pct",
                    "pca",
                    "reasons",
                }
            ),
            pp,
        )

    # Semantic-audit summary and all displayed summary counters are STRICTLY REQUIRED & reconciled (Astra R11-H1)
    sm = _req_dict(_req_key(obj, "summary", path), f"{path}.summary")
    sp = f"{path}.summary"
    is_approx = obj.get("approximate") is True or sm.get("approximate") is True
    total_pages_sem = _req_int(_req_key(sm, "total_pages", sp), f"{sp}.total_pages", min_val=0)
    if total_pages_sem != len(pages):
        _fail(f"{sp}.total_pages", f"summary.total_pages ({total_pages_sem}) != len(pages) ({len(pages)})")
    sem_outliers_cnt = _req_int(
        _req_key(sm, "semantic_outlier_count", sp), f"{sp}.semantic_outlier_count", min_val=0
    )
    if sem_outliers_cnt != len(obj["semantic_outliers"]):
        _fail(
            f"{sp}.semantic_outlier_count",
            f"summary.semantic_outlier_count ({sem_outliers_cnt}) != len(semantic_outliers) ({len(obj['semantic_outliers'])})",
        )
    cannibal_cnt_raw = _req_key(sm, "cannibalization_pair_count", sp)
    if is_approx and cannibal_cnt_raw is None:
        pass
    else:
        cannibal_cnt = _req_int(cannibal_cnt_raw, f"{sp}.cannibalization_pair_count", min_val=0)
        if obj.get("cannibalization_pairs_truncated") is not True and cannibal_cnt != len(obj["cannibalization_pairs"]):
            _fail(
                f"{sp}.cannibalization_pair_count",
                f"summary.cannibalization_pair_count ({cannibal_cnt}) != len(cannibalization_pairs) ({len(obj['cannibalization_pairs'])})",
            )
    gap_cnt_raw = _req_key(sm, "broken_cluster_link_gap_count", sp)
    if is_approx and gap_cnt_raw is None:
        pass
    else:
        gap_cnt = _req_int(gap_cnt_raw, f"{sp}.broken_cluster_link_gap_count", min_val=0)
        if obj.get("broken_cluster_link_gaps_truncated") is not True and gap_cnt != len(
            obj["broken_cluster_link_gaps"]
        ):
            _fail(
                f"{sp}.broken_cluster_link_gap_count",
                f"summary.broken_cluster_link_gap_count ({gap_cnt}) != len(broken_cluster_link_gaps) ({len(obj['broken_cluster_link_gaps'])})",
            )
    if "anaphora_warnings" in obj and obj["anaphora_warnings"] is not None:
        ana_cnt = _req_int(_req_key(sm, "anaphora_warning_count", sp), f"{sp}.anaphora_warning_count", min_val=0)
        if ana_cnt != len(obj["anaphora_warnings"]):
            _fail(
                f"{sp}.anaphora_warning_count",
                f"summary.anaphora_warning_count ({ana_cnt}) != len(anaphora_warnings) ({len(obj['anaphora_warnings'])})",
            )
    else:
        _opt_int(sm, "anaphora_warning_count", sp, min_val=0)
    for ik in (
        "fanout_queries_covered",
        "fanout_queries_evaluated",
        "cannibalization_pair_lower_bound",
        "broken_cluster_link_gap_lower_bound",
    ):
        _opt_int(sm, ik, sp, min_val=0)
    _opt_bool(sm, "approximate", sp)
    _opt_num(sm, "overall_fanout_coverage_pct", sp, nullable=True)
    if "dispositions" in sm and sm["dispositions"] is not None:
        disp = _req_dict(sm["dispositions"], f"{sp}.dispositions")
        for dk, dv in disp.items():
            _req_str(dk, f"{sp}.dispositions key", non_empty=True)
            _req_int(dv, f"{sp}.dispositions[{dk!r}]", min_val=0)
    _reject_unexpected_keys(
        sm,
        frozenset(
            {
                "total_pages",
                "cannibalization_pair_count",
                "broken_cluster_link_gap_count",
                "semantic_outlier_count",
                "anaphora_warning_count",
                "fanout_queries_covered",
                "fanout_queries_evaluated",
                "cannibalization_pair_lower_bound",
                "broken_cluster_link_gap_lower_bound",
                "approximate",
                "overall_fanout_coverage_pct",
                "dispositions",
            }
        ),
        sp,
    )

    if "thresholds" in obj and obj["thresholds"] is not None:
        th = _req_dict(obj["thresholds"], f"{path}.thresholds")
        for tk, tv in th.items():
            _req_str(tk, f"{path}.thresholds key", non_empty=True)
            if tk in ("cannibal_threshold", "link_gap_threshold", "fanout_threshold", "outlier_threshold"):
                _req_num(tv, f"{path}.thresholds.{tk}")
            else:
                _req_scalar(tv, f"{path}.thresholds.{tk}", nullable=True)

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "ok",
                "approximate",
                "scoring_backend",
                "broken_cluster_link_gaps_total",
                "cannibalization_pairs_total",
                "broken_cluster_link_gaps_truncated",
                "cannibalization_pairs_truncated",
                "anaphora_warnings",
                "fanout_coverage",
                "vector_models",
                "pca",
                "cannibalization_pairs",
                "broken_cluster_link_gaps",
                "semantic_outliers",
                "pages",
                "summary",
                "thresholds",
            }
        ),
        path,
    )


def _validate_bot_entry(entry: dict[str, Any], path: str, *, require_name: bool) -> None:
    if require_name:
        has_name = (isinstance(entry.get("bot"), str) and bool(entry["bot"].strip())) or (
            isinstance(entry.get("name"), str) and bool(entry["name"].strip())
        )
        if not has_name:
            _fail(path, "expected non-empty string 'bot' or 'name'")
    _opt_str(entry, "bot", path, non_empty=True)
    _opt_str(entry, "name", path, non_empty=True)
    _opt_str(entry, "role", path, nullable=True)
    _req_int(_req_key(entry, "hits", path), f"{path}.hits", min_val=0)
    int_keys = (
        "status_2xx",
        "status_3xx",
        "status_4xx",
        "status_5xx",
        "blocked_hits",
        "explicit_markdown_requests",
        "wildcard_accept_requests",
        "wildcard_only_requests",
        "other_accept_requests",
        "missing_accept_requests",
        "unique_ips",
    )
    for ik in int_keys:
        _opt_int(entry, ik, path, min_val=0)
    for nk in ("blocked_rate_pct", "explicit_markdown_rate_pct"):
        _opt_num(entry, nk, path, nullable=True)
    if "accept_breakdown" in entry and entry["accept_breakdown"] is not None:
        ab = _req_dict(entry["accept_breakdown"], f"{path}.accept_breakdown")
        for ak, av in ab.items():
            _req_str(ak, f"{path}.accept_breakdown key", non_empty=True)
            _req_int(av, f"{path}.accept_breakdown[{ak!r}]", min_val=0)
    if "top_asns" in entry and entry["top_asns"] is not None:
        _validate_key_hits_list(entry["top_asns"], f"{path}.top_asns", "asn")
    if "top_paths" in entry and entry["top_paths"] is not None:
        _validate_path_hit_list(entry["top_paths"], f"{path}.top_paths")
    _reject_unexpected_keys(
        entry,
        frozenset(
            {
                "bot",
                "name",
                "role",
                "hits",
                *int_keys,
                "blocked_rate_pct",
                "explicit_markdown_rate_pct",
                "accept_breakdown",
                "top_asns",
                "top_paths",
            }
        ),
        path,
    )


def _validate_spoof_summary(obj, path):
    if "spoofed_ua_summary" in obj and obj["spoofed_ua_summary"] is not None:
        su = _req_dict(obj["spoofed_ua_summary"], f"{path}.spoofed_ua_summary")
        sup = f"{path}.spoofed_ua_summary"
        _opt_bool(su, "detected", sup)
        for ik in ("total_hits", "chrome_58_hits", "disguised_browser_hits"):
            _opt_int(su, ik, sup, min_val=0)
        if "reasons" in su and su["reasons"] is not None:
            rmap = _req_dict(su["reasons"], f"{sup}.reasons")
            for rk, rv in rmap.items():
                _req_str(rk, f"{sup}.reasons key", non_empty=True)
                _req_int(rv, f"{sup}.reasons[{rk!r}]", min_val=0)
        if "top_asns" in su and su["top_asns"] is not None:
            _validate_key_hits_list(su["top_asns"], f"{sup}.top_asns", "asn")
        if "top_ips" in su and su["top_ips"] is not None:
            _validate_key_hits_list(su["top_ips"], f"{sup}.top_ips", "ip")
        if "top_paths" in su and su["top_paths"] is not None:
            _validate_path_hit_list(su["top_paths"], f"{sup}.top_paths")
        if "sample_user_agents" in su and su["sample_user_agents"] is not None:
            _req_list_of_strs(su["sample_user_agents"], f"{sup}.sample_user_agents")
        _reject_unexpected_keys(
            su,
            frozenset(
                {
                    "detected",
                    "total_hits",
                    "chrome_58_hits",
                    "disguised_browser_hits",
                    "reasons",
                    "top_asns",
                    "top_ips",
                    "top_paths",
                    "sample_user_agents",
                }
            ),
            sup,
        )


def _validate_bot_logs(payload: Any) -> None:
    path = "bot-logs"
    obj = _req_dict(payload, path)
    _req_int(_req_key(obj, "total_lines", path), f"{path}.total_lines", min_val=0)
    _req_int(_req_key(obj, "parsed_lines", path), f"{path}.parsed_lines", min_val=0)
    _req_int(_req_key(obj, "ai_search_bot_hits", path), f"{path}.ai_search_bot_hits", min_val=0)
    _opt_int(obj, "web_bot_auth_hits", path, min_val=0)
    _opt_bool(obj, "spoofed_ai_ua_detected", path)

    bots = _req_key(obj, "bots", path)
    if isinstance(bots, list):
        for idx, b in enumerate(bots):
            bp = f"{path}.bots[{idx}]"
            _validate_bot_entry(_req_dict(b, bp), bp, require_name=True)
    elif isinstance(bots, dict):
        for bk, bv in bots.items():
            _req_str(bk, f"{path}.bots key", non_empty=True)
            bp = f"{path}.bots[{bk!r}]"
            if isinstance(bv, dict):
                _validate_bot_entry(bv, bp, require_name=False)
            else:
                _req_int(bv, bp, min_val=0)
    else:
        _fail(f"{path}.bots", f"expected list or object, got {type(bots).__name__}")

    alerts = _req_list(_req_key(obj, "silent_block_alerts", path), f"{path}.silent_block_alerts")
    for idx, al in enumerate(alerts):
        ap = f"{path}.silent_block_alerts[{idx}]"
        if type(al) is str:
            _req_str(al, ap, non_empty=True)
        else:
            alo = _req_dict(al, ap)
            for sk in ("bot", "role", "path", "reason", "message", "severity"):
                _opt_str(alo, sk, ap, nullable=True)
            _opt_int(alo, "blocked_hits", ap, min_val=0)
            _opt_num(alo, "blocked_rate_pct", ap, min_val=0.0, max_val=100.0, nullable=True)
            _reject_unexpected_keys(
                alo,
                frozenset({"bot", "role", "path", "reason", "message", "severity", "blocked_hits", "blocked_rate_pct"}),
                ap,
            )

    if "accept_negotiation_summary" in obj and obj["accept_negotiation_summary"] is not None:
        ans = _req_dict(obj["accept_negotiation_summary"], f"{path}.accept_negotiation_summary")
        anp = f"{path}.accept_negotiation_summary"
        ans_ints = (
            "total_bot_hits",
            "accept_header_observed_hits",
            "explicit_markdown_requests",
            "wildcard_accept_requests",
            "wildcard_only_requests",
            "other_accept_requests",
            "missing_accept_requests",
        )
        for ik in ans_ints:
            _opt_int(ans, ik, anp, min_val=0)
        _opt_num(ans, "explicit_markdown_rate_pct", anp, min_val=0.0, max_val=100.0, nullable=True)
        _opt_bool(ans, "wildcard_excluded_from_markdown_rate", anp)
        _opt_str(ans, "guidance", anp, nullable=True)
        _reject_unexpected_keys(
            ans,
            frozenset({*ans_ints, "explicit_markdown_rate_pct", "wildcard_excluded_from_markdown_rate", "guidance"}),
            anp,
        )

    if "fanout_sessions" in obj and obj["fanout_sessions"] is not None:
        fs = _req_dict(obj["fanout_sessions"], f"{path}.fanout_sessions")
        fsp = f"{path}.fanout_sessions"
        for ik in ("window_ms", "bundle_window_ms", "session_count", "multi_page_sessions"):
            _opt_int(fs, ik, fsp, min_val=0)
        _opt_num(fs, "avg_pages_per_session", fsp, min_val=0.0)
        if "top_co_fetched_pairs" in fs and fs["top_co_fetched_pairs"] is not None:
            pairs = _req_list(fs["top_co_fetched_pairs"], f"{fsp}.top_co_fetched_pairs")
            for pidx, pr in enumerate(pairs):
                pp = f"{fsp}.top_co_fetched_pairs[{pidx}]"
                pro = _req_dict(pr, pp)
                if "pair" in pro and pro["pair"] is not None:
                    _req_list_of_strs(pro["pair"], f"{pp}.pair", non_empty_items=True)
                for sk in ("path_a", "path_b"):
                    _opt_str(pro, sk, pp, non_empty=True)
                for ik in ("sessions", "hits", "count"):
                    _opt_int(pro, ik, pp, min_val=0)
                _reject_unexpected_keys(pro, frozenset({"pair", "path_a", "path_b", "sessions", "hits", "count"}), pp)
        _reject_unexpected_keys(
            fs,
            frozenset({"window_ms", "bundle_window_ms", "session_count", "multi_page_sessions", "avg_pages_per_session", "top_co_fetched_pairs"}),
            fsp,
        )

    _validate_spoof_summary(obj, path)

    if "signature_agents" in obj and obj["signature_agents"] is not None:
        sa = _req_dict(obj["signature_agents"], f"{path}.signature_agents")
        for sk, sv in sa.items():
            _req_str(sk, f"{path}.signature_agents key", non_empty=True)
            _req_int(sv, f"{path}.signature_agents[{sk!r}]", min_val=0)

    if "cf_bot_category_breakdown" in obj and obj["cf_bot_category_breakdown"] is not None:
        cf = _req_dict(obj["cf_bot_category_breakdown"], f"{path}.cf_bot_category_breakdown")
        for ck, cv in cf.items():
            _req_str(ck, f"{path}.cf_bot_category_breakdown key", non_empty=True)
            if isinstance(cv, dict):
                cp = f"{path}.cf_bot_category_breakdown[{ck!r}]"
                for ik in ("hits", "blocked_hits", "status_2xx", "status_3xx", "status_4xx", "status_5xx"):
                    _opt_int(cv, ik, cp, min_val=0)
                _opt_num(cv, "blocked_rate_pct", cp, min_val=0.0, max_val=100.0, nullable=True)
                _reject_unexpected_keys(
                    cv,
                    frozenset({"hits", "blocked_hits", "status_2xx", "status_3xx", "status_4xx", "status_5xx", "blocked_rate_pct"}),
                    cp,
                )
            else:
                _req_int(cv, f"{path}.cf_bot_category_breakdown[{ck!r}]", min_val=0)

    if "cf_bot_category_warnings" in obj and obj["cf_bot_category_warnings"] is not None:
        _validate_str_or_scalar_dict_list(obj["cf_bot_category_warnings"], f"{path}.cf_bot_category_warnings")
    if "warnings" in obj and obj["warnings"] is not None:
        _validate_str_or_scalar_dict_list(obj["warnings"], f"{path}.warnings")
    if "hallucinated_404_paths" in obj and obj["hallucinated_404_paths"] is not None:
        _validate_path_hit_list(obj["hallucinated_404_paths"], f"{path}.hallucinated_404_paths", allow_strings=True)
    if "top_crawled_paths" in obj and obj["top_crawled_paths"] is not None:
        _validate_path_hit_list(obj["top_crawled_paths"], f"{path}.top_crawled_paths")

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "total_lines",
                "parsed_lines",
                "ai_search_bot_hits",
                "web_bot_auth_hits",
                "spoofed_ai_ua_detected",
                "bots",
                "silent_block_alerts",
                "accept_negotiation_summary",
                "cf_bot_category_breakdown",
                "fanout_sessions",
                "signature_agents",
                "spoofed_ua_summary",
                "cf_bot_category_warnings",
                "hallucinated_404_paths",
                "top_crawled_paths",
                "warnings",
            }
        ),
        path,
    )


def _validate_watch(payload: Any) -> None:
    path = "watch"
    obj = _req_dict(payload, path)
    _opt_bool(obj, "ok", path)
    _opt_bool(obj, "dry_run", path)
    _req_iso_date(_req_key(obj, "as_of", path), f"{path}.as_of")
    _req_num(_req_key(obj, "drop_threshold_pct", path), f"{path}.drop_threshold_pct")
    _req_int(_req_key(obj, "window_days", path), f"{path}.window_days", min_val=0)
    ok_count = _req_int(_req_key(obj, "ok_count", path), f"{path}.ok_count", min_val=0)
    waiting_count = _req_int(_req_key(obj, "waiting_count", path), f"{path}.waiting_count", min_val=0)
    anomaly_count = _req_int(_req_key(obj, "anomaly_count", path), f"{path}.anomaly_count", min_val=0)
    top_int_keys = (
        "gsc_lag_days",
        "total",
        "ai_anomaly_count",
        "ai_data_error_count",
        "data_error_count",
        "live_issue_count",
    )
    for ik in top_int_keys:
        _opt_int(obj, ik, path, min_val=0)

    items = _req_list_of_dicts(_req_key(obj, "items", path), f"{path}.items")
    for idx, it in enumerate(items):
        ip = f"{path}.items[{idx}]"
        has_target = (isinstance(it.get("url"), str) and bool(it["url"].strip())) or (
            isinstance(it.get("id"), str) and bool(it["id"].strip())
        )
        if not has_target:
            _fail(ip, "expected non-empty string 'url' or 'id'")
        has_status = (isinstance(it.get("status"), str) and bool(it["status"].strip())) or (
            isinstance(it.get("verdict"), str) and bool(it["verdict"].strip())
        )
        if not has_status:
            _fail(ip, "expected non-empty string 'status' or 'verdict'")
        _opt_str(it, "url", ip, non_empty=True)
        _opt_str(it, "id", ip, non_empty=True)
        _opt_str(it, "status", ip, non_empty=True)
        _opt_str(it, "verdict", ip, non_empty=True)
        _opt_iso_date(it, "shipped_at", ip, nullable=True)
        _opt_str(it, "recommendation", ip, nullable=True)
        _opt_num(it, "days_since_ship", ip, nullable=True)
        _opt_num(it, "clicks_delta_pct", ip, nullable=True)
        _opt_bool(it, "within_watch_horizon", ip, nullable=True)
        _opt_bool(it, "ok", ip, nullable=True)
        if "alerts" in it and it["alerts"] is not None:
            _validate_str_or_scalar_dict_list(it["alerts"], f"{ip}.alerts")
        if "live_check" in it and it["live_check"] is not None:
            _validate_watch_live_check(it["live_check"], f"{ip}.live_check")
        if "traffic_check" in it and it["traffic_check"] is not None:
            _validate_watch_traffic_check(it["traffic_check"], f"{ip}.traffic_check")
        if "ai_traffic_check" in it and it["ai_traffic_check"] is not None:
            _validate_watch_traffic_check(it["ai_traffic_check"], f"{ip}.ai_traffic_check")

        # Reconcile Watch item status/recommendation/ok and nested checks verbatim with watch.py:1178-1225 (Astra R12-M2)
        st = str(it.get("status") if isinstance(it.get("status"), str) and it["status"].strip() else it.get("verdict"))
        if st not in WATCH_STATUS_RECOMMENDATION:
            _fail(
                f"{ip}.status",
                f"expected status in {sorted(WATCH_STATUS_RECOMMENDATION)!r}, got {st!r}",
            )
        exp_rec_from_status = WATCH_STATUS_RECOMMENDATION[st]
        if "recommendation" in it and it["recommendation"] is not None and it["recommendation"] != exp_rec_from_status:
            _fail(
                f"{ip}.recommendation",
                f"recommendation ({it['recommendation']!r}) inconsistent with status={st!r} (expected {exp_rec_from_status!r})",
            )
        exp_ok_from_status = st not in WATCH_BAD_STATUSES
        if "ok" in it and it["ok"] is not None and it["ok"] is not exp_ok_from_status:
            _fail(
                f"{ip}.ok",
                f"ok ({it['ok']!r}) inconsistent with status={st!r} (expected {exp_ok_from_status!r})",
            )

        lc = it.get("live_check") if isinstance(it.get("live_check"), dict) else None
        tc = it.get("traffic_check") if isinstance(it.get("traffic_check"), dict) else None
        ac = it.get("ai_traffic_check") if isinstance(it.get("ai_traffic_check"), dict) else None
        if lc is not None or tc is not None or ac is not None:
            live_failed = isinstance(lc, dict) and (not bool(lc.get("skipped", False))) and (not bool(lc.get("ok", False)))
            t_status = tc.get("status") if isinstance(tc, dict) else None
            ai_status = ac.get("status") if isinstance(ac, dict) else None
            has_anomaly = (t_status == "anomaly") or (ai_status == "anomaly")
            has_data_error = (t_status == "data_error") or (ai_status == "data_error")
            is_waiting = (
                (not live_failed)
                and (not has_anomaly)
                and (not has_data_error)
                and (t_status == "waiting_for_data" or ai_status == "waiting_for_data")
            )
            if has_anomaly:
                exp_st, exp_rec = "anomaly", "alert_owner_for_rollback"
            elif live_failed:
                exp_st, exp_rec = "live_issue", "fix_live_page"
            elif has_data_error:
                exp_st, exp_rec = "data_error", "investigate_data_source"
            elif is_waiting:
                exp_st, exp_rec = "waiting_for_data", "waiting_for_data"
            else:
                exp_st, exp_rec = "ok", "keep_monitoring"
            exp_ok = (not live_failed) and (not has_anomaly) and (not has_data_error)
            if st != exp_st:
                _fail(
                    f"{ip}.status",
                    f"status ({st!r}) contradicts nested check results (expected {exp_st!r})",
                )
            if "recommendation" in it and it["recommendation"] is not None and it["recommendation"] != exp_rec:
                _fail(
                    f"{ip}.recommendation",
                    f"recommendation ({it['recommendation']!r}) contradicts nested check results (expected {exp_rec!r})",
                )
            if "ok" in it and it["ok"] is not None and it["ok"] is not exp_ok:
                _fail(
                    f"{ip}.ok",
                    f"ok ({it['ok']!r}) contradicts nested check results (expected {exp_ok!r})",
                )

        _reject_unexpected_keys(
            it,
            frozenset(
                {
                    "url",
                    "id",
                    "status",
                    "verdict",
                    "shipped_at",
                    "recommendation",
                    "days_since_ship",
                    "clicks_delta_pct",
                    "within_watch_horizon",
                    "ok",
                    "alerts",
                    "live_check",
                    "traffic_check",
                    "ai_traffic_check",
                }
            ),
            ip,
        )

    # Reconcile Watch summary counts against items[] statuses (Astra R11-H1)
    item_statuses = [str(it.get("status") or it.get("verdict") or "") for it in items]
    actual_ok = sum(1 for st in item_statuses if st == "ok")
    actual_waiting = sum(1 for st in item_statuses if st == "waiting_for_data")
    actual_anomaly = sum(1 for st in item_statuses if st == "anomaly")
    if ok_count != actual_ok:
        _fail(f"{path}.ok_count", f"ok_count ({ok_count}) != count(items[status=='ok']) ({actual_ok})")
    if waiting_count != actual_waiting:
        _fail(
            f"{path}.waiting_count",
            f"waiting_count ({waiting_count}) != count(items[status=='waiting_for_data']) ({actual_waiting})",
        )
    if anomaly_count != actual_anomaly:
        _fail(
            f"{path}.anomaly_count",
            f"anomaly_count ({anomaly_count}) != count(items[status=='anomaly']) ({actual_anomaly})",
        )
    if "total" in obj and obj["total"] != len(items):
        _fail(f"{path}.total", f"total ({obj['total']}) != len(items) ({len(items)})")
    if "ok" in obj:
        expected_overall_ok = (
            anomaly_count == 0
            and obj.get("live_issue_count", 0) == 0
            and obj.get("data_error_count", 0) == 0
            and obj.get("ai_anomaly_count", 0) == 0
            and obj.get("ai_data_error_count", 0) == 0
            and all(st not in WATCH_BAD_STATUSES for st in item_statuses)
        )
        if obj["ok"] is not expected_overall_ok:
            _fail(
                f"{path}.ok",
                f"ok ({obj['ok']!r}) inconsistent with Watch item statuses / issue counts (expected {expected_overall_ok!r})",
            )

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "ok",
                "dry_run",
                "as_of",
                "drop_threshold_pct",
                "window_days",
                "ok_count",
                "waiting_count",
                "anomaly_count",
                *top_int_keys,
                "items",
            }
        ),
        path,
    )


def _validate_prioritize_action(act: dict[str, Any], path: str) -> None:
    _req_str(_req_key(act, "bucket", path), f"{path}.bucket", non_empty=True)
    has_label = any(
        isinstance(act.get(k), str) and bool(act[k].strip())
        for k in ("recommended_action", "title", "summary", "action", "why_it_matters", "code")
    )
    if not has_label:
        _fail(path, "expected non-empty string in recommended_action/title/summary/action/why_it_matters/code")
    _opt_int(act, "rank", path, min_val=0)
    str_keys = ("source", "code", "effort", "target", "why_it_matters", "recommended_action", "title", "summary", "action")
    for sk in str_keys:
        _opt_str(act, sk, path, nullable=True)
    num_keys = ("impact_score", "priority_score", "score")
    if not any(nk in act and act[nk] is not None for nk in num_keys):
        _fail(path, "expected finite numeric 'priority_score', 'score', or 'impact_score'")
    for nk in num_keys:
        _opt_num(act, nk, path, nullable=True)
    if "evidence" in act and act["evidence"] is not None:
        ev = _req_dict(act["evidence"], f"{path}.evidence")
        evp = f"{path}.evidence"
        _opt_str(ev, "severity", evp, non_empty=True, nullable=True)
        _opt_str(ev, "url", evp, nullable=True)
        _opt_str(ev, "path", evp, nullable=True)
        _opt_str(ev, "bot", evp, nullable=True)
        _opt_str(ev, "engine", evp, nullable=True)
        _opt_str(ev, "status", evp, nullable=True)
        _opt_int(ev, "hits", evp, min_val=0, nullable=True)
        _opt_int(ev, "blocked_hits", evp, min_val=0, nullable=True)
        _opt_int(ev, "clicks", evp, min_val=0, nullable=True)
        _opt_int(ev, "impressions", evp, min_val=0, nullable=True)
        _opt_num(ev, "similarity", evp, nullable=True)
        _opt_num(ev, "blocked_rate_pct", evp, nullable=True)
        _opt_num(ev, "clicks_delta_pct", evp, nullable=True)
        _validate_extra_scalar_only_keys(
            ev,
            frozenset(
                {
                    "severity",
                    "url",
                    "path",
                    "bot",
                    "engine",
                    "status",
                    "hits",
                    "blocked_hits",
                    "clicks",
                    "impressions",
                    "similarity",
                    "blocked_rate_pct",
                    "clicks_delta_pct",
                }
            ),
            evp,
        )
    _reject_unexpected_keys(act, frozenset({"bucket", "rank", *str_keys, *num_keys, "evidence"}), path)


def _validate_prioritize(payload: Any) -> None:
    path = "prioritize"
    obj = _req_dict(payload, path)
    _opt_bool(obj, "ok", path)
    _req_int(_req_key(obj, "top_n", path), f"{path}.top_n", min_val=0)
    _req_int(_req_key(obj, "total_candidates", path), f"{path}.total_candidates", min_val=0)
    _opt_int(obj, "deferred_count", path, min_val=0)

    by_bucket = _req_dict(_req_key(obj, "by_bucket", path), f"{path}.by_bucket")
    for bk, bv in by_bucket.items():
        _req_str(bk, f"{path}.by_bucket key", non_empty=True)
        _req_int(bv, f"{path}.by_bucket[{bk!r}]", min_val=0)

    top_actions = _req_list_of_dicts(_req_key(obj, "top_actions", path), f"{path}.top_actions")
    for idx, act in enumerate(top_actions):
        _validate_prioritize_action(act, f"{path}.top_actions[{idx}]")

    if "actions" in obj and obj["actions"] is not None:
        actions = _req_list_of_dicts(obj["actions"], f"{path}.actions")
        for idx, act in enumerate(actions):
            _validate_prioritize_action(act, f"{path}.actions[{idx}]")

    _reject_unexpected_keys(
        obj,
        frozenset({"ok", "top_n", "total_candidates", "deferred_count", "by_bucket", "top_actions", "actions"}),
        path,
    )


def _validate_attribution(payload: Any) -> None:
    path = "attribution"
    obj = _req_dict(payload, path)
    _opt_bool(obj, "ok", path)

    cm = _req_key(obj, "conversion_metric", path)
    cmp = f"{path}.conversion_metric"
    if type(cm) is str:
        _req_str(cm, cmp, non_empty=True)
    elif isinstance(cm, dict):
        if "count_fields" in cm and cm["count_fields"] is not None:
            _req_list_of_strs(cm["count_fields"], f"{cmp}.count_fields", non_empty_items=True)
        if "completed_events" in cm and cm["completed_events"] is not None:
            _req_list_of_strs(cm["completed_events"], f"{cmp}.completed_events", non_empty_items=True)
        _opt_str(cm, "name", cmp, nullable=True)
        _opt_str(cm, "description", cmp, nullable=True)
        _reject_unexpected_keys(cm, frozenset({"count_fields", "completed_events", "name", "description"}), cmp)
    else:
        _fail(cmp, f"expected object or non-empty string, got {type(cm).__name__}")

    for tot_k in ("ai_referred_totals", "other_traffic_totals", "totals"):
        if tot_k == "ai_referred_totals":
            tot = _req_dict(_req_key(obj, tot_k, path), f"{path}.{tot_k}")
        elif tot_k in obj and obj[tot_k] is not None:
            tot = _req_dict(obj[tot_k], f"{path}.{tot_k}")
        else:
            continue
        tp = f"{path}.{tot_k}"
        tot_keys = ("crawler_hits", "visits", "leads", "conversions", "revenue_usd")
        for nk in tot_keys:
            _req_num(_req_key(tot, nk, tp), f"{tp}.{nk}", min_val=0.0)
        _reject_unexpected_keys(tot, frozenset(tot_keys), tp)

    engines = _req_list_of_dicts(_req_key(obj, "engines", path), f"{path}.engines")
    for idx, eng in enumerate(engines):
        ep = f"{path}.engines[{idx}]"
        _req_str(_req_key(eng, "engine", ep), f"{ep}.engine", non_empty=True)
        _req_int(_req_key(eng, "crawler_hits", ep), f"{ep}.crawler_hits", min_val=0)
        _req_num(_req_key(eng, "visits", ep), f"{ep}.visits", min_val=0.0)
        _req_int(_req_key(eng, "leads", ep), f"{ep}.leads", min_val=0)
        _req_int(_req_key(eng, "conversions", ep), f"{ep}.conversions", min_val=0)
        _req_num(_req_key(eng, "revenue_usd", ep), f"{ep}.revenue_usd", min_val=0.0)
        eng_opt_ints = ("crawler_blocked", "audit_runs")
        for ik in eng_opt_ints:
            _opt_int(eng, ik, ep, min_val=0)
        eng_opt_nums = ("lead_rate_pct", "conversion_rate_pct", "mention_rate_pct", "link_rate_pct")
        for nk in eng_opt_nums:
            _opt_num(eng, nk, ep, nullable=True)
        if "top_landing_pages" in eng and eng["top_landing_pages"] is not None:
            elps = _req_list_of_dicts(eng["top_landing_pages"], f"{ep}.top_landing_pages")
            for lidx, lp in enumerate(elps):
                lpp = f"{ep}.top_landing_pages[{lidx}]"
                has_lp = (isinstance(lp.get("path"), str) and bool(lp["path"].strip())) or (
                    isinstance(lp.get("url"), str) and bool(lp["url"].strip())
                )
                if not has_lp:
                    _fail(lpp, "expected non-empty string 'path' or 'url'")
                _opt_str(lp, "path", lpp, non_empty=True)
                _opt_str(lp, "url", lpp, non_empty=True)
                _opt_int(lp, "events", lpp, min_val=0)
                _opt_int(lp, "visits", lpp, min_val=0)
                _reject_unexpected_keys(lp, frozenset({"path", "url", "events", "visits"}), lpp)
        _reject_unexpected_keys(
            eng,
            frozenset(
                {
                    "engine",
                    "crawler_hits",
                    "visits",
                    "leads",
                    "conversions",
                    "revenue_usd",
                    *eng_opt_ints,
                    *eng_opt_nums,
                    "top_landing_pages",
                }
            ),
            ep,
        )

    landing_pages = _req_list_of_dicts(_req_key(obj, "top_landing_pages", path), f"{path}.top_landing_pages")
    for idx, lp in enumerate(landing_pages):
        lpp = f"{path}.top_landing_pages[{idx}]"
        has_lp = (isinstance(lp.get("path"), str) and bool(lp["path"].strip())) or (
            isinstance(lp.get("url"), str) and bool(lp["url"].strip())
        )
        if not has_lp:
            _fail(lpp, "expected non-empty string 'path' or 'url'")
        _opt_str(lp, "path", lpp, non_empty=True)
        _opt_str(lp, "url", lpp, non_empty=True)
        _req_num(_req_key(lp, "visits", lpp), f"{lpp}.visits", min_val=0.0)
        _req_int(_req_key(lp, "leads", lpp), f"{lpp}.leads", min_val=0)
        _req_int(_req_key(lp, "conversions", lpp), f"{lpp}.conversions", min_val=0)
        _opt_int(lp, "events", lpp, min_val=0)
        _req_num(_req_key(lp, "revenue_usd", lpp), f"{lpp}.revenue_usd", min_val=0.0)
        _reject_unexpected_keys(lp, frozenset({"path", "url", "visits", "leads", "conversions", "events", "revenue_usd"}), lpp)

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "ok",
                "conversion_metric",
                "ai_referred_totals",
                "other_traffic_totals",
                "totals",
                "engines",
                "top_landing_pages",
            }
        ),
        path,
    )


def _validate_ctr_row(
    row: dict[str, Any],
    path: str,
    *,
    max_position: float = 100.0,
    min_impressions: int | None = None,
) -> None:
    canon = _req_key(row, "canonical_url", path)
    if canon is not None:
        _req_str(canon, f"{path}.canonical_url")
    clicks = _req_int(_req_key(row, "clicks", path), f"{path}.clicks", min_val=0)
    impressions = _req_int(_req_key(row, "impressions", path), f"{path}.impressions", min_val=0)
    actual_ctr = _req_num(_req_key(row, "actual_ctr", path), f"{path}.actual_ctr", min_val=0.0, max_val=1.0)
    expected_ctr = _req_num(_req_key(row, "expected_ctr", path), f"{path}.expected_ctr", min_val=0.0, max_val=1.0)
    ctr_gap = _req_num(_req_key(row, "ctr_gap", path), f"{path}.ctr_gap")
    missed_clicks = _req_num(_req_key(row, "estimated_missed_clicks", path), f"{path}.estimated_missed_clicks", min_val=0.0)
    position = _req_num(_req_key(row, "position", path), f"{path}.position", min_val=1.0, max_val=max_position)
    _ = position
    flagged = _req_bool(_req_key(row, "flagged", path), f"{path}.flagged")
    issues = _req_list(_req_key(row, "snippet_issues", path), f"{path}.snippet_issues")
    for idx, issue in enumerate(issues):
        _validate_snippet_issue(issue, f"{path}.snippet_issues[{idx}]")

    # Flagged threshold eligibility enforcement (Astra R12-B1)
    if flagged and min_impressions is not None and impressions < min_impressions:
        _fail(
            f"{path}.impressions",
            f"flagged row/opportunity has impressions ({impressions}) < thresholds.min_impressions ({min_impressions})",
        )

    # Row-level CTR arithmetic reconciliation matching ctr_audit_proto.py (Astra R10-B1 + R12-B1)
    if impressions > 0:
        expected_actual = min(1.0, max(0.0, clicks / impressions))
        if abs(actual_ctr - expected_actual) > 1e-4:
            _fail(
                f"{path}.actual_ctr",
                f"actual_ctr ({actual_ctr}) inconsistent with clicks/impressions ({clicks}/{impressions} = {expected_actual:.6f})",
            )
    else:
        if actual_ctr != 0.0:
            _fail(f"{path}.actual_ctr", f"actual_ctr ({actual_ctr}) must be 0.0 when impressions == 0")
    if abs(ctr_gap - (expected_ctr - actual_ctr)) > 1e-4:
        _fail(
            f"{path}.ctr_gap",
            f"ctr_gap ({ctr_gap}) inconsistent with expected_ctr - actual_ctr ({expected_ctr - actual_ctr:.6f})",
        )
    expected_missed = round(max(0.0, (expected_ctr - actual_ctr) * impressions), 2)
    if abs(missed_clicks - expected_missed) > 1e-6:
        _fail(
            f"{path}.estimated_missed_clicks",
            f"estimated_missed_clicks ({missed_clicks}) inconsistent with exact producer formula round(max(0, (expected_ctr - actual_ctr) * impressions), 2) ({expected_missed:.2f})",
        )

    str_keys = ("url", "query", "scope", "title", "width_confidence_note")
    for sk in str_keys:
        _opt_str(row, sk, path, nullable=True)
    enum_keys = ("title_width_confidence", "desc_width_confidence", "width_confidence")
    for ek in enum_keys:
        _opt_enum(row, ek, WIDTH_CONFIDENCE_ENUM, path, nullable=True)
    num_keys = (
        "supplied_ctr",
        "opportunity_score",
        "title_px",
        "desc_px",
    )
    for nk in num_keys:
        _opt_num(row, nk, path, nullable=True)
    bool_keys = ("ctr_underperforming", "snippet_joined")
    for bk in bool_keys:
        _opt_bool(row, bk, path)
    if row.get("ctr_underperforming") is True and flagged is not True:
        _fail(f"{path}.flagged", "ctr_underperforming=True requires flagged=True")
    if "flag_reasons" in row and row["flag_reasons"] is not None:
        _req_list_of_strs(row["flag_reasons"], f"{path}.flag_reasons")
    if "ctr_mismatch_warning" in row and row["ctr_mismatch_warning"] is not None:
        _validate_ctr_mismatch_warning(row["ctr_mismatch_warning"], f"{path}.ctr_mismatch_warning")
    _reject_unexpected_keys(
        row,
        frozenset(
            {
                "canonical_url",
                "clicks",
                "impressions",
                "actual_ctr",
                "expected_ctr",
                "ctr_gap",
                "estimated_missed_clicks",
                "position",
                "flagged",
                "snippet_issues",
                *str_keys,
                *enum_keys,
                *num_keys,
                *bool_keys,
                "flag_reasons",
                "ctr_mismatch_warning",
            }
        ),
        path,
    )


def validate_search_diagnostics(obj: dict, path: str) -> None:
    """Optional v1 page-window and CTR diagnostics have the same arithmetic contract."""
    if "transition_guard" in obj:
        gp = f"{path}.transition_guard"
        guard = _req_dict(obj["transition_guard"], gp)
        _reject_unexpected_keys(guard, frozenset({
            "kind", "pre_window_end", "post_window_start", "days_apart", "active"
        }), gp)
        _req_enum(guard.get("kind"), frozenset({"domain", "url"}), f"{gp}.kind")
        start = _req_iso_date(guard.get("post_window_start"), f"{gp}.post_window_start")
        end = _req_iso_date(guard.get("pre_window_end"), f"{gp}.pre_window_end")
        days = _req_int(guard.get("days_apart"), f"{gp}.days_apart", min_val=1)
        active = _req_bool(guard.get("active"), f"{gp}.active")
        if start != obj.get("window_start", start) or days != (dt.date.fromisoformat(start) - dt.date.fromisoformat(end)).days:
            _fail(gp, "transition dates disagree with window or day count")
        if active != (days < 90):
            _fail(gp, "transition guard must be active for comparisons under 90 days")
    if "query_warnings" in obj:
        seen = set()
        records = {row["url"]: row["non_brand_clicks"] for row in obj.get("records", [])} if "records" in obj else None
        for idx, item in enumerate(_req_list_of_dicts(obj["query_warnings"], f"{path}.query_warnings")):
            wp = f"{path}.query_warnings[{idx}]"
            url = _req_str(item.get("url"), f"{wp}.url", non_empty=True)
            if url in seen or (records is not None and url not in records):
                _fail(wp, "duplicate or unknown query warning URL")
            seen.add(url)
            if item.get("code") == "conflicting_page_clicks_variants":
                _reject_unexpected_keys(item, frozenset({"code", "url", "variants"}), wp)
                pairs = []
                for i, variant in enumerate(_req_list_of_dicts(item.get("variants"), f"{wp}.variants")):
                    vp = f"{wp}.variants[{i}]"
                    _reject_unexpected_keys(variant, frozenset({"url", "page_clicks"}), vp)
                    raw = _req_str(variant.get("url"), f"{vp}.url", non_empty=True)
                    count = _req_int(variant.get("page_clicks"), f"{vp}.page_clicks", min_val=0)
                    pairs.append((raw, count))
                if pairs != sorted(set(pairs)) or len({n for _, n in pairs}) < 2:
                    _fail(wp, "expected unique sorted variants with conflicting page totals")
                continue
            _reject_unexpected_keys(item, frozenset({"code", "url", "page_clicks", "visible_query_clicks"}), wp)
            _req_literal(item.get("code"), "gsc_anonymized_query_gap", f"{wp}.code")
            total = _req_int(item.get("page_clicks"), f"{wp}.page_clicks", min_val=1)
            visible = _req_int(item.get("visible_query_clicks"), f"{wp}.visible_query_clicks", min_val=0)
            if visible * 5 > total * 4 or (records is not None and (records[url] is None or records[url] > visible)):
                _fail(wp, "inconsistent query gap")


def _validate_ctr_totals(
    opps,
    total_missed_clicks,
    smp,
    snips,
    sm,
    offset,
    ret_opps,
    total_opps,
    ret_snips,
    total_snips,
    returned_rows,
    total_rows,
    rows_by_key,
    path,
    rows,
    seen_opp_keys,
):
    returned_missed_sum = round(sum(float(o["estimated_missed_clicks"]) for o in opps), 2)
    if total_missed_clicks + 1e-6 < returned_missed_sum:
        _fail(
            f"{smp}.total_estimated_missed_clicks",
            f"total_estimated_missed_clicks ({total_missed_clicks}) < returned opportunities sum ({returned_missed_sum:.2f})",
        )
    returned_snip_flagged = sum(1 for s in snips if s["snippet_flagged"] is True)
    if sm["pages_with_snippet_issues"] < returned_snip_flagged:
        _fail(
            f"{smp}.pages_with_snippet_issues",
            f"pages_with_snippet_issues ({sm['pages_with_snippet_issues']}) < returned flagged page_snippets ({returned_snip_flagged})",
        )

    # Aggregate summary & full-population reconciliation when full slices are returned (Astra R11-B1 + R11-H1 + R12-B1)
    if offset == 0 and ret_opps == total_opps:
        if abs(total_missed_clicks - returned_missed_sum) > 1e-6:
            _fail(
                f"{smp}.total_estimated_missed_clicks",
                f"total_estimated_missed_clicks ({total_missed_clicks}) != exact two-decimal sum(opportunities.estimated_missed_clicks) ({returned_missed_sum:.2f})",
            )
    if offset == 0 and ret_snips == total_snips:
        if sm["pages_with_snippet_issues"] != returned_snip_flagged:
            _fail(
                f"{smp}.pages_with_snippet_issues",
                f"pages_with_snippet_issues ({sm['pages_with_snippet_issues']}) != count(page_snippets[snippet_flagged=True]) ({returned_snip_flagged})",
            )
        actual_low_wc = sum(1 for s in snips if s.get("width_confidence") == "low")
        if sm["low_width_confidence_pages"] != actual_low_wc:
            _fail(
                f"{smp}.low_width_confidence_pages",
                f"low_width_confidence_pages ({sm['low_width_confidence_pages']}) != count(width_confidence=='low') ({actual_low_wc})",
            )
        actual_t_trunc = sum(
            1 for s in snips if any(isinstance(i, dict) and i.get("code") == "title_truncated_desktop" for i in s["issues"])
        )
        if sm["titles_truncated_desktop"] != actual_t_trunc:
            _fail(
                f"{smp}.titles_truncated_desktop",
                f"titles_truncated_desktop ({sm['titles_truncated_desktop']}) != actual ({actual_t_trunc})",
            )
        actual_t_risk = sum(
            1 for s in snips if any(isinstance(i, dict) and i.get("code") == "title_truncation_risk" for i in s["issues"])
        )
        if sm["titles_truncation_risk"] != actual_t_risk:
            _fail(
                f"{smp}.titles_truncation_risk",
                f"titles_truncation_risk ({sm['titles_truncation_risk']}) != actual ({actual_t_risk})",
            )
        actual_d_trunc = sum(
            1 for s in snips if any(isinstance(i, dict) and i.get("code") == "desc_truncated_desktop" for i in s["issues"])
        )
        if sm["descs_truncated_desktop"] != actual_d_trunc:
            _fail(
                f"{smp}.descs_truncated_desktop",
                f"descs_truncated_desktop ({sm['descs_truncated_desktop']}) != actual ({actual_d_trunc})",
            )
    if offset == 0 and returned_rows == total_rows:
        for idx, opp in enumerate(opps):
            opp_key = (opp.get("canonical_url"), opp.get("query"))
            if opp_key not in rows_by_key:
                _fail(
                    f"{path}.opportunities[{idx}]",
                    f"opportunity {opp_key!r} not found in full rows population",
                )
        flagged_rows = [r for r in rows if r["flagged"] is True]
        actual_flagged_rows = len(flagged_rows)
        if actual_flagged_rows != total_opps:
            _fail(
                f"{smp}.flagged_opportunities",
                f"flagged_opportunities ({total_opps}) != count(rows[flagged=True]) ({actual_flagged_rows})",
            )
        if all("ctr_underperforming" in r for r in rows):
            actual_underperf = sum(1 for r in rows if r["ctr_underperforming"] is True)
            if sm["ctr_underperforming_count"] != actual_underperf:
                _fail(
                    f"{smp}.ctr_underperforming_count",
                    f"ctr_underperforming_count ({sm['ctr_underperforming_count']}) != count(rows[ctr_underperforming=True]) ({actual_underperf})",
                )
        if ret_opps == total_opps:
            flagged_row_keys = {(r.get("canonical_url"), r.get("query")) for r in flagged_rows}
            if seen_opp_keys != flagged_row_keys:
                _fail(
                    f"{path}.opportunities",
                    f"opportunities identity set {sorted(seen_opp_keys, key=str)!r} != rows[flagged=True] identity set {sorted(flagged_row_keys, key=str)!r}",
                )


def _validate_ctr_offsets(
    returned_rows,
    offset,
    total_rows,
    pp,
    ret_opps,
    total_opps,
    ret_snips,
    total_snips,
    snips_truncated,
    byte_capped,
    truncated,
    next_offset_raw,
    limit,
):
    if returned_rows > 0 and (offset >= total_rows or offset + returned_rows > total_rows):
        _fail(
            f"{pp}.offset",
            f"offset ({offset}) + returned_rows ({returned_rows}) exceeds total_rows ({total_rows})",
        )
    if ret_opps > 0 and (offset >= total_opps or offset + ret_opps > total_opps):
        _fail(
            f"{pp}.offset",
            f"offset ({offset}) + returned_opportunities ({ret_opps}) exceeds total_opportunities ({total_opps})",
        )
    if ret_snips > 0 and (offset >= total_snips or offset + ret_snips > total_snips):
        _fail(
            f"{pp}.offset",
            f"offset ({offset}) + returned_page_snippets ({ret_snips}) exceeds total_page_snippets ({total_snips})",
        )
    # Explicit past-end empty-page pagination semantics (Astra R12-M3)
    if offset >= total_rows and returned_rows != 0:
        _fail(
            f"{pp}.returned_rows",
            f"offset ({offset}) >= total_rows ({total_rows}) requires returned_rows=0, got {returned_rows}",
        )
    if offset >= total_opps and ret_opps != 0:
        _fail(
            f"{pp}.returned_opportunities",
            f"offset ({offset}) >= total_opportunities ({total_opps}) requires returned_opportunities=0, got {ret_opps}",
        )
    if offset >= total_snips and (ret_snips != 0 or snips_truncated is not False):
        _fail(
            f"{pp}.returned_page_snippets",
            f"offset ({offset}) >= total_page_snippets ({total_snips}) requires returned_page_snippets=0 and page_snippets_truncated=False",
        )
    if offset >= max(total_rows, total_opps, total_snips):
        if (
            returned_rows != 0
            or ret_opps != 0
            or ret_snips != 0
            or snips_truncated is not False
            or byte_capped is not False
            or truncated is not False
            or next_offset_raw is not None
        ):
            _fail(
                pp,
                f"out-of-range offset ({offset}) >= max collection size ({max(total_rows, total_opps, total_snips)}) requires empty non-truncated page with next_offset=None",
            )
    avail_rows = max(0, min(limit, total_rows - offset))
    avail_opps = max(0, min(limit, total_opps - offset))
    avail_snips = max(0, min(limit, total_snips - offset))
    if not byte_capped:
        if returned_rows != avail_rows:
            _fail(
                f"{pp}.returned_rows",
                f"returned_rows ({returned_rows}) != expected un-capped slice size ({avail_rows}) for offset={offset}, limit={limit}, total_rows={total_rows}",
            )
        if ret_opps != avail_opps:
            _fail(
                f"{pp}.returned_opportunities",
                f"returned_opportunities ({ret_opps}) != expected un-capped slice size ({avail_opps}) for offset={offset}, limit={limit}, total_opportunities={total_opps}",
            )
        if ret_snips != avail_snips:
            _fail(
                f"{pp}.returned_page_snippets",
                f"returned_page_snippets ({ret_snips}) != expected un-capped slice size ({avail_snips}) for offset={offset}, limit={limit}, total_page_snippets={total_snips}",
            )
    else:
        # Canonical shared-width byte-capped pagination consistency matching ctr_audit_proto.py:1137-1169 (Astra R11-H1)
        cand_max = max(avail_rows, avail_opps, avail_snips)
        if cand_max < 2:
            _fail(
                f"{pp}.byte_capped",
                f"byte_capped=True impossible when max available slice width cand_max={cand_max} < 2",
            )
        cap_width = max(returned_rows, ret_opps, ret_snips)
        if cap_width < 1 or cap_width >= cand_max:
            _fail(
                pp,
                f"byte_capped=True requires common capped slice width in [1, {cand_max - 1}], got max_returned={cap_width}",
            )
        if returned_rows != min(cap_width, avail_rows):
            _fail(
                f"{pp}.returned_rows",
                f"byte_capped=True inconsistent returned_rows ({returned_rows}) != min(cap_width={cap_width}, avail_rows={avail_rows})",
            )
        if ret_opps != min(cap_width, avail_opps):
            _fail(
                f"{pp}.returned_opportunities",
                f"byte_capped=True inconsistent returned_opportunities ({ret_opps}) != min(cap_width={cap_width}, avail_opps={avail_opps})",
            )
        if ret_snips != min(cap_width, avail_snips):
            _fail(
                f"{pp}.returned_page_snippets",
                f"byte_capped=True inconsistent returned_page_snippets ({ret_snips}) != min(cap_width={cap_width}, avail_snips={avail_snips})",
            )

    rows_trunc = (offset + returned_rows) < total_rows
    opps_trunc = (offset + ret_opps) < total_opps
    snips_trunc = (offset + ret_snips) < total_snips
    if snips_truncated != snips_trunc:
        _fail(
            f"{pp}.page_snippets_truncated",
            f"page_snippets_truncated ({snips_truncated}) != ((offset + returned_page_snippets) < total_page_snippets) ({snips_trunc})",
        )
    exp_truncated = rows_trunc or opps_trunc or snips_trunc or byte_capped
    if truncated != exp_truncated:
        _fail(
            f"{pp}.truncated",
            f"truncated ({truncated}) != expected ({exp_truncated}) given slice/total/byte_capped state",
        )
    if truncated:
        exp_next = (
            offset + returned_rows
            if rows_trunc
            else (
                offset + ret_opps
                if opps_trunc
                else (offset + ret_snips if snips_trunc else None)
            )
        )
        if next_offset_raw is None or next_offset_raw <= offset or next_offset_raw != exp_next:
            _fail(
                f"{pp}.next_offset",
                f"truncated=True requires next_offset == {exp_next!r} (> offset={offset}), got {next_offset_raw!r}",
            )
    else:
        if next_offset_raw is not None:
            _fail(f"{pp}.next_offset", f"truncated=False requires next_offset=None, got {next_offset_raw!r}")



def _validate_ctr_results(obj, path):
    th = _req_dict(_req_key(obj, "thresholds", path), f"{path}.thresholds")
    tp = f"{path}.thresholds"
    _opt_int(th, "min_impressions", tp, min_val=0)
    th_nums = (
        "max_position",
        "deficit_ratio",
        "min_missed_clicks",
        "ctr_mismatch_tolerance",
        "desktop_title_warn_px",
        "desktop_title_truncate_px",
    )
    for nk in th_nums:
        _opt_num(th, nk, tp)
    _opt_bool(th, "include_snippet_issues", tp)
    _reject_unexpected_keys(th, frozenset({"min_impressions", *th_nums, "include_snippet_issues"}), tp)
    th_min_imp: int | None = int(th["min_impressions"]) if "min_impressions" in th else None
    th_max_pos: float = 100.0
    if "max_position" in th:
        th_max_pos = _req_num(th["max_position"], f"{tp}.max_position", min_val=1.0, max_val=100.0)

    opps = _req_list_of_dicts(_req_key(obj, "opportunities", path), f"{path}.opportunities")
    seen_opp_keys: set[tuple[Any, Any]] = set()
    for idx, opp in enumerate(opps):
        _validate_ctr_row(opp, f"{path}.opportunities[{idx}]", max_position=th_max_pos, min_impressions=th_min_imp)
        if opp.get("flagged") is not True:
            _fail(
                f"{path}.opportunities[{idx}].flagged",
                f"every item in opportunities must have flagged=True, got {opp.get('flagged')!r}",
            )
        opp_key = (opp.get("canonical_url"), opp.get("query"))
        if opp_key in seen_opp_keys:
            _fail(
                f"{path}.opportunities[{idx}]",
                f"duplicate opportunity identity (canonical_url, query)={opp_key!r}",
            )
        seen_opp_keys.add(opp_key)

    rows = _req_list_of_dicts(_req_key(obj, "rows", path), f"{path}.rows")
    rows_by_key: dict[tuple[Any, Any], dict[str, Any]] = {}
    for idx, row in enumerate(rows):
        _validate_ctr_row(row, f"{path}.rows[{idx}]", max_position=th_max_pos, min_impressions=th_min_imp)
        row_key = (row.get("canonical_url"), row.get("query"))
        if row_key in rows_by_key:
            _fail(
                f"{path}.rows[{idx}]",
                f"duplicate row identity (canonical_url, query)={row_key!r}",
            )
        rows_by_key[row_key] = row

    # Opportunity-to-row exact value equality reconciliation (Astra R12-B1)
    for idx, opp in enumerate(opps):
        opp_key = (opp.get("canonical_url"), opp.get("query"))
        matched_row = rows_by_key.get(opp_key)
        if matched_row is not None:
            op = f"{path}.opportunities[{idx}]"
            if matched_row.get("flagged") is not True:
                _fail(
                    f"{op}.flagged",
                    f"opportunity {opp_key!r} corresponds to a row with flagged={matched_row.get('flagged')!r}",
                )
            for exact_k in ("url", "canonical_url", "query", "impressions", "clicks"):
                if opp.get(exact_k) != matched_row.get(exact_k):
                    _fail(
                        f"{op}.{exact_k}",
                        f"opportunity.{exact_k} ({opp.get(exact_k)!r}) != matching row.{exact_k} ({matched_row.get(exact_k)!r})",
                    )
            for opt_exact_k in ("scope", "ctr_underperforming", "snippet_joined"):
                if opt_exact_k in opp and opt_exact_k in matched_row and opp[opt_exact_k] != matched_row[opt_exact_k]:
                    _fail(
                        f"{op}.{opt_exact_k}",
                        f"opportunity.{opt_exact_k} ({opp[opt_exact_k]!r}) != matching row.{opt_exact_k} ({matched_row[opt_exact_k]!r})",
                    )
            for float_k in ("position", "actual_ctr", "expected_ctr", "ctr_gap", "estimated_missed_clicks"):
                ov_f = float(opp[float_k])
                rv_f = float(matched_row[float_k])
                if abs(ov_f - rv_f) > 1e-6:
                    _fail(
                        f"{op}.{float_k}",
                        f"opportunity.{float_k} ({ov_f!r}) != matching row.{float_k} ({rv_f!r})",
                    )

    snips = _req_list_of_dicts(_req_key(obj, "page_snippets", path), f"{path}.page_snippets")
    for idx, sn in enumerate(snips):
        snp = f"{path}.page_snippets[{idx}]"
        _req_str(_req_key(sn, "url", snp), f"{snp}.url")
        _req_str(_req_key(sn, "canonical_url", snp), f"{snp}.canonical_url")
        _req_str(_req_key(sn, "title", snp), f"{snp}.title")
        _opt_str(sn, "meta_description", snp, nullable=True)
        _opt_int(sn, "title_chars", snp, min_val=0)
        _opt_int(sn, "desc_chars", snp, min_val=0)
        _opt_num(sn, "title_px", snp, min_val=0.0)
        _opt_num(sn, "desc_px", snp, min_val=0.0)
        _opt_enum(sn, "title_width_confidence", WIDTH_CONFIDENCE_ENUM, snp, nullable=True)
        _opt_enum(sn, "desc_width_confidence", WIDTH_CONFIDENCE_ENUM, snp, nullable=True)
        _opt_enum(sn, "width_confidence", WIDTH_CONFIDENCE_ENUM, snp, nullable=True)
        _opt_str(sn, "width_confidence_note", snp, nullable=True)
        _req_bool(_req_key(sn, "snippet_flagged", snp), f"{snp}.snippet_flagged")
        sn_issues = _req_list(_req_key(sn, "issues", snp), f"{snp}.issues")
        for iidx, issue in enumerate(sn_issues):
            _validate_snippet_issue(issue, f"{snp}.issues[{iidx}]")
        _reject_unexpected_keys(
            sn,
            frozenset(
                {
                    "url",
                    "canonical_url",
                    "title",
                    "meta_description",
                    "title_chars",
                    "desc_chars",
                    "title_px",
                    "desc_px",
                    "title_width_confidence",
                    "desc_width_confidence",
                    "width_confidence",
                    "width_confidence_note",
                    "snippet_flagged",
                    "issues",
                }
            ),
            snp,
        )

    return opps, rows, rows_by_key, seen_opp_keys, snips


def _validate_ctr_sources(obj, path):
    wcv = _req_list(_req_key(obj, "width_confidence_values", path), f"{path}.width_confidence_values")
    for idx, item in enumerate(wcv):
        if item is not None:
            _req_enum(item, WIDTH_CONFIDENCE_ENUM, f"{path}.width_confidence_values[{idx}]")

    cs = _req_dict(_req_key(obj, "curve_source", path), f"{path}.curve_source")
    cs_known = ("schema", "version", "curve_name", "source_note", "loaded_from", "disclaimer")
    for sk in cs_known:
        _opt_str(cs, sk, f"{path}.curve_source", nullable=True)
    # Allow extra string-only metadata notes (dropped by P2 projection) while rejecting any non-scalar/list/dict
    _validate_extra_scalar_only_keys(cs, frozenset(cs_known), f"{path}.curve_source")

    ws = _req_dict(_req_key(obj, "widths_source", path), f"{path}.widths_source")
    wsp = f"{path}.widths_source"
    ws_str_keys = ("schema", "version", "loaded_from", "disclaimer")
    for sk in ws_str_keys:
        _opt_str(ws, sk, wsp, nullable=True)
    if "thresholds" in ws and ws["thresholds"] is not None:
        wst = _req_dict(ws["thresholds"], f"{wsp}.thresholds")
        for tk, tv in wst.items():
            _req_str(tk, f"{wsp}.thresholds key", non_empty=True)
            _req_num(tv, f"{wsp}.thresholds.{tk}", min_val=0.0)
    _reject_unexpected_keys(ws, frozenset({*ws_str_keys, "thresholds"}), wsp)

    jc = _req_dict(_req_key(obj, "join_contract", path), f"{path}.join_contract")
    jcp = f"{path}.join_contract"
    _req_str(_req_key(jc, "join_mode", jcp), f"{jcp}.join_mode", non_empty=True)
    if "canonicalization_rules" in jc:
        _req_list_of_strs(jc["canonicalization_rules"], f"{jcp}.canonicalization_rules", non_empty_items=True)
    jc_ints = (
        "gsc_rows_input",
        "gsc_rows_evaluated",
        "skipped_generative_ai_rows",
        "skipped_out_of_range_rows",
        "skipped_invalid_rows",
        "pages_provided",
        "joined_matches",
        "unmatched_gsc_urls",
    )
    for ik in jc_ints:
        _opt_int(jc, ik, jcp, min_val=0)
    _reject_unexpected_keys(jc, frozenset({"join_mode", "canonicalization_rules", *jc_ints}), jcp)


def _validate_ctr_audit(payload: Any) -> None:
    path = "ctr-audit"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.ctr-audit.v1", path)
    _req_bool(_req_key(obj, "ok", path), f"{path}.ok")
    _req_literal(_req_key(obj, "ctr_unit", path), "fraction_0_to_1", f"{path}.ctr_unit")
    _opt_str(obj, "source_path", path, nullable=True)
    _opt_str(obj, "file_path", path, nullable=True)
    _validate_ctr_sources(obj, path)

    sm = _req_dict(_req_key(obj, "summary", path), f"{path}.summary")
    smp = f"{path}.summary"
    sm_req_ints = (
        "total_gsc_rows",
        "skipped_generative_ai_rows",
        "skipped_out_of_range_rows",
        "skipped_invalid_rows",
        "ctr_mismatch_warnings",
        "flagged_opportunities",
        "ctr_underperforming_count",
        "below_impressions_skipped",
        "pages_audited",
        "pages_with_snippet_issues",
        "low_width_confidence_pages",
        "titles_truncated_desktop",
        "titles_truncation_risk",
        "descs_truncated_desktop",
    )
    for ik in sm_req_ints:
        _req_int(_req_key(sm, ik, smp), f"{smp}.{ik}", min_val=0)
    total_missed_clicks = _req_num(
        _req_key(sm, "total_estimated_missed_clicks", smp),
        f"{smp}.total_estimated_missed_clicks",
        min_val=0.0,
    )
    _reject_unexpected_keys(
        sm,
        frozenset({*sm_req_ints, "total_estimated_missed_clicks"}),
        smp,
    )

    # ALL 14 pagination fields are strictly REQUIRED on ctr-audit.v1 (Astra R10-B1 + R10-H1)
    pag = _req_dict(_req_key(obj, "pagination", path), f"{path}.pagination")
    pp = f"{path}.pagination"
    total_rows = _req_int(_req_key(pag, "total_rows", pp), f"{pp}.total_rows", min_val=0)
    returned_rows = _req_int(_req_key(pag, "returned_rows", pp), f"{pp}.returned_rows", min_val=0)
    total_opps = _req_int(_req_key(pag, "total_opportunities", pp), f"{pp}.total_opportunities", min_val=0)
    ret_opps = _req_int(_req_key(pag, "returned_opportunities", pp), f"{pp}.returned_opportunities", min_val=0)
    total_snips = _req_int(_req_key(pag, "total_page_snippets", pp), f"{pp}.total_page_snippets", min_val=0)
    ret_snips = _req_int(_req_key(pag, "returned_page_snippets", pp), f"{pp}.returned_page_snippets", min_val=0)
    snips_truncated = _req_bool(_req_key(pag, "page_snippets_truncated", pp), f"{pp}.page_snippets_truncated")
    offset = _req_int(_req_key(pag, "offset", pp), f"{pp}.offset", min_val=0)
    limit = _req_int(_req_key(pag, "limit", pp), f"{pp}.limit", min_val=1)
    next_offset_raw = _req_key(pag, "next_offset", pp)
    if next_offset_raw is not None:
        _req_int(next_offset_raw, f"{pp}.next_offset", min_val=0)
    byte_capped = _req_bool(_req_key(pag, "byte_capped", pp), f"{pp}.byte_capped")
    _req_int(_req_key(pag, "max_response_bytes", pp), f"{pp}.max_response_bytes", min_val=1)
    truncated = _req_bool(_req_key(pag, "truncated", pp), f"{pp}.truncated")
    summary_only = _req_bool(_req_key(pag, "summary_only", pp), f"{pp}.summary_only")
    _reject_unexpected_keys(
        pag,
        frozenset(
            {
                "total_rows",
                "returned_rows",
                "total_opportunities",
                "returned_opportunities",
                "total_page_snippets",
                "returned_page_snippets",
                "page_snippets_truncated",
                "offset",
                "limit",
                "next_offset",
                "byte_capped",
                "max_response_bytes",
                "truncated",
                "summary_only",
            }
        ),
        pp,
    )

    opps, rows, rows_by_key, seen_opp_keys, snips = _validate_ctr_results(obj, path)
    # Cross-field pagination, offset/slice/continuation & aggregate reconciliation (Astra R9-B1 + R10-B1 + R10-H1)
    if returned_rows != len(rows):
        _fail(f"{pp}.returned_rows", f"returned_rows ({returned_rows}) != len(rows) ({len(rows)})")
    if returned_rows > total_rows:
        _fail(f"{pp}.returned_rows", f"returned_rows ({returned_rows}) > total_rows ({total_rows})")
    if returned_rows > limit:
        _fail(f"{pp}.returned_rows", f"returned_rows ({returned_rows}) > limit ({limit})")
    if sm["total_gsc_rows"] != total_rows:
        _fail(f"{smp}.total_gsc_rows", f"total_gsc_rows ({sm['total_gsc_rows']}) != pagination.total_rows ({total_rows})")

    if total_opps > total_rows:
        _fail(f"{pp}.total_opportunities", f"total_opportunities ({total_opps}) > total_rows ({total_rows})")
    if sm["flagged_opportunities"] != total_opps:
        _fail(
            f"{smp}.flagged_opportunities",
            f"flagged_opportunities ({sm['flagged_opportunities']}) != pagination.total_opportunities ({total_opps})",
        )
    if ret_opps != len(opps):
        _fail(
            f"{pp}.returned_opportunities",
            f"returned_opportunities ({ret_opps}) != len(opportunities) ({len(opps)})",
        )
    if ret_opps > total_opps:
        _fail(
            f"{pp}.returned_opportunities",
            f"returned_opportunities ({ret_opps}) > total_opportunities ({total_opps})",
        )
    if ret_opps > limit:
        _fail(f"{pp}.returned_opportunities", f"returned_opportunities ({ret_opps}) > limit ({limit})")

    if ret_snips != len(snips):
        _fail(
            f"{pp}.returned_page_snippets",
            f"returned_page_snippets ({ret_snips}) != len(page_snippets) ({len(snips)})",
        )
    if ret_snips > total_snips:
        _fail(
            f"{pp}.returned_page_snippets",
            f"returned_page_snippets ({ret_snips}) > total_page_snippets ({total_snips})",
        )
    if ret_snips > limit:
        _fail(f"{pp}.returned_page_snippets", f"returned_page_snippets ({ret_snips}) > limit ({limit})")
    if sm["pages_audited"] != total_snips:
        _fail(
            f"{smp}.pages_audited",
            f"pages_audited ({sm['pages_audited']}) != pagination.total_page_snippets ({total_snips})",
        )
    # Snippet summary population bounds (unconditional, even when paginated or summary_only) (Astra R11-B1)
    for snip_cnt_k in (
        "pages_with_snippet_issues",
        "low_width_confidence_pages",
        "titles_truncated_desktop",
        "titles_truncation_risk",
        "descs_truncated_desktop",
    ):
        if sm[snip_cnt_k] > sm["pages_audited"]:
            _fail(
                f"{smp}.{snip_cnt_k}",
                f"{snip_cnt_k} ({sm[snip_cnt_k]}) > pages_audited ({sm['pages_audited']})",
            )
    if sm["ctr_underperforming_count"] > total_rows:
        _fail(
            f"{smp}.ctr_underperforming_count",
            f"ctr_underperforming_count ({sm['ctr_underperforming_count']}) > total_rows ({total_rows})",
        )

    if summary_only:
        if rows or opps or snips:
            _fail(pp, "summary_only=True requires empty rows, opportunities, and page_snippets")
        if snips_truncated is not False:
            _fail(f"{pp}.page_snippets_truncated", "summary_only=True requires page_snippets_truncated=False")
        if byte_capped is not False:
            _fail(f"{pp}.byte_capped", "summary_only=True requires byte_capped=False")
        if truncated is not False:
            _fail(f"{pp}.truncated", "summary_only=True requires truncated=False")
        if next_offset_raw is not None:
            _fail(f"{pp}.next_offset", "summary_only=True requires next_offset=None")
    else:
        _validate_ctr_offsets(
            returned_rows=returned_rows,
            offset=offset,
            total_rows=total_rows,
            pp=pp,
            ret_opps=ret_opps,
            total_opps=total_opps,
            ret_snips=ret_snips,
            total_snips=total_snips,
            snips_truncated=snips_truncated,
            byte_capped=byte_capped,
            truncated=truncated,
            next_offset_raw=next_offset_raw,
            limit=limit,
        )
        # Partial-page lower-bound invariants (even on paginated/byte-capped slices) (Astra R11-H1 + R12-B1)
        _validate_ctr_totals(
            opps=opps,
            total_missed_clicks=total_missed_clicks,
            smp=smp,
            snips=snips,
            sm=sm,
            offset=offset,
            ret_opps=ret_opps,
            total_opps=total_opps,
            ret_snips=ret_snips,
            total_snips=total_snips,
            returned_rows=returned_rows,
            total_rows=total_rows,
            rows_by_key=rows_by_key,
            path=path,
            rows=rows,
            seen_opp_keys=seen_opp_keys,
        )

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "schema",
                "ok",
                "ctr_unit",
                "source_path",
                "file_path",
                "query_warnings",
                "transition_guard",
                "width_confidence_values",
                "curve_source",
                "widths_source",
                "join_contract",
                "summary",
                "pagination",
                "thresholds",
                "opportunities",
                "rows",
                "page_snippets",
            }
        ),
        path,
    )
    validate_search_diagnostics(obj, path)


def _validate_cro_pages(pages, path):
    for idx, pg in enumerate(pages):
        pp = f"{path}.pages[{idx}]"
        _req_str(_req_key(pg, "url", pp), f"{pp}.url")
        _req_str(_req_key(pg, "page_type", pp), f"{pp}.page_type", non_empty=True)
        _req_bool(_req_key(pg, "passed", pp), f"{pp}.passed")
        _req_bool(_req_key(pg, "has_primary_cta", pp), f"{pp}.has_primary_cta")
        _opt_str(pg, "id", pp, nullable=True)
        _opt_bool(pg, "expected_pass", pp, nullable=True)
        if "expected_findings" in pg and pg["expected_findings"] is not None:
            _req_list_of_strs(pg["expected_findings"], f"{pp}.expected_findings", non_empty_items=True)
        _opt_str(pg, "scope_container", pp, non_empty=True)
        _opt_int(pg, "visible_chars", pp, min_val=0)
        _opt_int(pg, "h2_count", pp, min_val=0)

        odc = _req_dict(_req_key(pg, "opening_dom_cta", pp), f"{pp}.opening_dom_cta")
        odp = f"{pp}.opening_dom_cta"
        _req_bool(_req_key(odc, "found", odp), f"{odp}.found")
        _opt_int(odc, "count", odp, min_val=0)
        _opt_str(odc, "rule", odp, nullable=True)
        if "first_match" in odc and odc["first_match"] is not None:
            fm_obj = _req_dict(odc["first_match"], f"{odp}.first_match")
            fmp2 = f"{odp}.first_match"
            _opt_str(fm_obj, "tag", fmp2)
            _opt_str(fm_obj, "text", fmp2)
            _opt_str(fm_obj, "href", fmp2, nullable=True)
            _opt_int(fm_obj, "char_offset", fmp2, min_val=0)
            _opt_int(fm_obj, "h2_count_before", fmp2, min_val=0)
            _reject_unexpected_keys(fm_obj, frozenset({"tag", "text", "href", "char_offset", "h2_count_before"}), fmp2)
        _reject_unexpected_keys(odc, frozenset({"found", "count", "rule", "first_match"}), odp)

        if "signals" in pg and pg["signals"] is not None:
            sig = _req_dict(pg["signals"], f"{pp}.signals")
            sgp = f"{pp}.signals"
            _opt_str(sig, "cta_mode", sgp, non_empty=True)
            sig_ints = (
                "valid_cta_count",
                "broken_cta_count",
                "dead_cta_target_count",
                "excluded_unusable_cta_count",
                "conversion_form_count",
                "max_form_fields_observed",
            )
            for ik in sig_ints:
                _opt_int(sig, ik, sgp, min_val=0)
            sig_bools = ("has_trust_signal", "has_pricing_clarity", "has_source_credibility")
            for bk in sig_bools:
                _opt_bool(sig, bk, sgp)
            _reject_unexpected_keys(sig, frozenset({"cta_mode", *sig_ints, *sig_bools}), sgp)

        if "exemptions" in pg and pg["exemptions"] is not None:
            _req_list_of_strs(pg["exemptions"], f"{pp}.exemptions")

        findings = _req_list_of_dicts(_req_key(pg, "findings", pp), f"{pp}.findings")
        for fidx, fd in enumerate(findings):
            fp = f"{pp}.findings[{fidx}]"
            _req_str(_req_key(fd, "code", fp), f"{fp}.code", non_empty=True)
            _req_str(_req_key(fd, "severity", fp), f"{fp}.severity", non_empty=True)
            _opt_str(fd, "message", fp)
            if "examples" in fd and fd["examples"] is not None:
                exs = _req_list_of_dicts(fd["examples"], f"{fp}.examples")
                for eidx, ex in enumerate(exs):
                    ep = f"{fp}.examples[{eidx}]"
                    _opt_str(ex, "text", ep, nullable=True)
                    _opt_str(ex, "href", ep, nullable=True)
                    _opt_str(ex, "resolved_url", ep, nullable=True)
                    _opt_int(ex, "char_offset", ep, min_val=0, nullable=True)
                    _opt_int(ex, "status_code", ep, min_val=100, max_val=599, nullable=True)
                    _reject_unexpected_keys(ex, frozenset({"text", "href", "resolved_url", "char_offset", "status_code"}), ep)
            if "forms" in fd and fd["forms"] is not None:
                fms = _req_list_of_dicts(fd["forms"], f"{fp}.forms")
                for midx, fo in enumerate(fms):
                    fop = f"{fp}.forms[{midx}]"
                    _opt_int(fo, "form_index", fop, min_val=0)
                    _opt_int(fo, "visible_input_count", fop, min_val=0)
                    _opt_str(fo, "action", fop, nullable=True)
                    if "input_types" in fo and fo["input_types"] is not None:
                        _req_list_of_strs(fo["input_types"], f"{fop}.input_types", non_empty_items=True)
                    _reject_unexpected_keys(fo, frozenset({"form_index", "visible_input_count", "action", "input_types"}), fop)
            _reject_unexpected_keys(fd, frozenset({"code", "severity", "message", "examples", "forms"}), fp)

        # Exact CRO findings-to-passed parity matching cro_audit_proto.py:2063 (Astra R11-B1)
        expected_page_passed = len(findings) == 0
        if pg["passed"] is not expected_page_passed:
            _fail(
                f"{pp}.passed",
                f"passed ({pg['passed']!r}) inconsistent with findings count ({len(findings)}; expected passed={expected_page_passed!r})",
            )

        # Reconcile CRO opening_dom_cta, signals, has_primary_cta, page_type & findings (Astra R12-M2)
        odc_found = odc["found"]
        if "count" in odc:
            if odc_found is not (odc["count"] > 0):
                _fail(
                    f"{odp}.found",
                    f"opening_dom_cta.found ({odc_found!r}) inconsistent with opening_dom_cta.count ({odc['count']})",
                )
        if "first_match" in odc:
            if odc_found is not (odc["first_match"] is not None):
                _fail(
                    f"{odp}.first_match",
                    f"opening_dom_cta.first_match presence ({odc['first_match'] is not None!r}) inconsistent with opening_dom_cta.found ({odc_found!r})",
                )
        sig_obj = pg.get("signals") if isinstance(pg.get("signals"), dict) else None
        if sig_obj is not None and "valid_cta_count" in sig_obj:
            v_cnt = sig_obj["valid_cta_count"]
            if "count" in odc and odc["count"] > v_cnt:
                _fail(
                    f"{odp}.count",
                    f"opening_dom_cta.count ({odc['count']}) > signals.valid_cta_count ({v_cnt})",
                )
            if v_cnt == 0 and (odc_found or pg["has_primary_cta"]):
                _fail(
                    f"{pp}.has_primary_cta",
                    "signals.valid_cta_count == 0 requires opening_dom_cta.found=False and has_primary_cta=False",
                )
        finding_codes = {fd["code"] for fd in findings}
        pg_type = pg["page_type"]
        if pg_type in ("landing", "pricing", "coming-soon"):
            if pg["has_primary_cta"] is not odc_found:
                _fail(
                    f"{pp}.has_primary_cta",
                    f"page_type={pg_type!r} requires has_primary_cta ({pg['has_primary_cta']!r}) == opening_dom_cta.found ({odc_found!r})",
                )
            has_missing_open = "missing_opening_dom_cta" in finding_codes
            if has_missing_open is not (pg["has_primary_cta"] is False):
                _fail(
                    f"{pp}.findings",
                    f"page_type={pg_type!r} requires 'missing_opening_dom_cta' finding iff has_primary_cta=False (got has_primary_cta={pg['has_primary_cta']!r}, findings={sorted(finding_codes)!r})",
                )
        elif pg_type in ("research", "article", "docs"):
            if odc_found and pg["has_primary_cta"] is False:
                _fail(
                    f"{pp}.has_primary_cta",
                    f"opening_dom_cta.found=True requires has_primary_cta=True for page_type={pg_type!r}",
                )
            if sig_obj is not None and "valid_cta_count" in sig_obj:
                exp_has_cta = sig_obj["valid_cta_count"] > 0
                if pg["has_primary_cta"] is not exp_has_cta:
                    _fail(
                        f"{pp}.has_primary_cta",
                        f"page_type={pg_type!r} requires has_primary_cta ({pg['has_primary_cta']!r}) == (signals.valid_cta_count > 0) ({exp_has_cta!r})",
                    )
            expected_missing_code = "missing_docs_next_step_cta" if pg_type == "docs" else "missing_product_bridge_cta"
            has_missing_cta = expected_missing_code in finding_codes
            if has_missing_cta is not (pg["has_primary_cta"] is False):
                _fail(
                    f"{pp}.findings",
                    f"page_type={pg_type!r} requires {expected_missing_code!r} finding iff has_primary_cta=False (got has_primary_cta={pg['has_primary_cta']!r}, findings={sorted(finding_codes)!r})",
                )

        _reject_unexpected_keys(
            pg,
            frozenset(
                {
                    "url",
                    "page_type",
                    "passed",
                    "has_primary_cta",
                    "id",
                    "expected_pass",
                    "expected_findings",
                    "scope_container",
                    "visible_chars",
                    "h2_count",
                    "opening_dom_cta",
                    "signals",
                    "exemptions",
                    "findings",
                }
            ),
            pp,
        )


def _validate_cro_audit(payload: Any) -> None:
    path = "cro-audit"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.cro-audit.v1", path)
    _req_bool(_req_key(obj, "ok", path), f"{path}.ok")
    _req_bool(_req_key(obj, "crawl_status_applied", path), f"{path}.crawl_status_applied")
    _req_str(_req_key(obj, "disclaimer", path), f"{path}.disclaimer", non_empty=True)
    _req_semver(_req_key(obj, "page_type_rules_version", path), f"{path}.page_type_rules_version")
    _req_literal(_req_key(obj, "placement_model", path), "static_html_opening_dom", f"{path}.placement_model")

    # ALL 6 summary fields are strictly REQUIRED & non-null (Astra R10-B1 + R10-H1)
    sm = _req_dict(_req_key(obj, "summary", path), f"{path}.summary")
    smp = f"{path}.summary"
    _req_int(_req_key(sm, "total_pages", smp), f"{smp}.total_pages", min_val=0)
    _req_int(_req_key(sm, "passed_pages", smp), f"{smp}.passed_pages", min_val=0)
    _req_int(_req_key(sm, "failed_pages", smp), f"{smp}.failed_pages", min_val=0)
    _req_int(_req_key(sm, "excluded_unusable_ctas_total", smp), f"{smp}.excluded_unusable_ctas_total", min_val=0)
    _req_num(_req_key(sm, "pass_rate_pct", smp), f"{smp}.pass_rate_pct", min_val=0.0, max_val=100.0)
    bpt = _req_dict(_req_key(sm, "by_page_type", smp), f"{smp}.by_page_type")
    for tk, tv in bpt.items():
        _req_str(tk, f"{smp}.by_page_type key", non_empty=True)
        tp = f"{smp}.by_page_type[{tk!r}]"
        tvo = _req_dict(tv, tp)
        for ik in ("total", "passed", "failed"):
            _req_int(_req_key(tvo, ik, tp), f"{tp}.{ik}", min_val=0)
        _reject_unexpected_keys(tvo, frozenset({"total", "passed", "failed"}), tp)
    _reject_unexpected_keys(
        sm,
        frozenset({"total_pages", "passed_pages", "failed_pages", "excluded_unusable_ctas_total", "pass_rate_pct", "by_page_type"}),
        smp,
    )

    if "evaluation_metrics" in obj and obj["evaluation_metrics"] is not None:
        em = _req_dict(obj["evaluation_metrics"], f"{path}.evaluation_metrics")
        emp = f"{path}.evaluation_metrics"
        _opt_str(em, "positive_class", emp, non_empty=True)
        for ik in ("labelled_count", "tp", "fp", "tn", "fn"):
            _opt_int(em, ik, emp, min_val=0)
        for nk in ("precision", "recall", "f1", "accuracy"):
            _opt_num(em, nk, emp, min_val=0.0, max_val=1.0, nullable=True)
        if "per_page_type" in em and em["per_page_type"] is not None:
            ppt = _req_dict(em["per_page_type"], f"{emp}.per_page_type")
            for ptk, ptv in ppt.items():
                _req_str(ptk, f"{emp}.per_page_type key", non_empty=True)
                ptp = f"{emp}.per_page_type[{ptk!r}]"
                pto = _req_dict(ptv, ptp)
                for ik in ("tp", "fp", "tn", "fn"):
                    _opt_int(pto, ik, ptp, min_val=0)
                _reject_unexpected_keys(pto, frozenset({"tp", "fp", "tn", "fn"}), ptp)
        _reject_unexpected_keys(
            em,
            frozenset({"positive_class", "labelled_count", "tp", "fp", "tn", "fn", "precision", "recall", "f1", "accuracy", "per_page_type"}),
            emp,
        )

    if "finding_level_metrics" in obj and obj["finding_level_metrics"] is not None:
        fm = _req_dict(obj["finding_level_metrics"], f"{path}.finding_level_metrics")
        fmp = f"{path}.finding_level_metrics"
        for ik in ("labelled_pages", "exact_page_finding_matches", "tp", "fp", "tn", "fn"):
            _opt_int(fm, ik, fmp, min_val=0)
        for nk in ("precision", "recall", "f1", "exact_match_rate"):
            _opt_num(fm, nk, fmp, min_val=0.0, max_val=1.0, nullable=True)
        if "per_finding_code" in fm and fm["per_finding_code"] is not None:
            pfc = _req_dict(fm["per_finding_code"], f"{fmp}.per_finding_code")
            for fk, fv in pfc.items():
                _req_str(fk, f"{fmp}.per_finding_code key", non_empty=True)
                fkp = f"{fmp}.per_finding_code[{fk!r}]"
                fko = _req_dict(fv, fkp)
                for ik in ("tp", "fp", "fn"):
                    _opt_int(fko, ik, fkp, min_val=0)
                _reject_unexpected_keys(fko, frozenset({"tp", "fp", "fn"}), fkp)
        _reject_unexpected_keys(
            fm,
            frozenset(
                {
                    "labelled_pages",
                    "exact_page_finding_matches",
                    "tp",
                    "fp",
                    "tn",
                    "fn",
                    "precision",
                    "recall",
                    "f1",
                    "exact_match_rate",
                    "per_finding_code",
                }
            ),
            fmp,
        )

    pages = _req_list_of_dicts(_req_key(obj, "pages", path), f"{path}.pages")
    _validate_cro_pages(pages, path)

    # Cross-field CRO summary <-> pages consistency & exact rounding parity (Astra R9-B1 + R10-B1 + R10-H1)
    total_pages = sm["total_pages"]
    passed_pages = sm["passed_pages"]
    failed_pages = sm["failed_pages"]
    actual_passed = sum(1 for pg in pages if pg["passed"] is True)
    actual_failed = sum(1 for pg in pages if pg["passed"] is False)
    if total_pages != len(pages):
        _fail(f"{smp}.total_pages", f"total_pages ({total_pages}) != len(pages) ({len(pages)})")
    if passed_pages != actual_passed:
        _fail(f"{smp}.passed_pages", f"passed_pages ({passed_pages}) != count(pages[passed=True]) ({actual_passed})")
    if failed_pages != actual_failed:
        _fail(
            f"{smp}.failed_pages",
            f"failed_pages ({failed_pages}) != count(pages[passed=False]) ({actual_failed})",
        )
    if passed_pages + failed_pages != total_pages:
        _fail(
            smp,
            f"passed_pages ({passed_pages}) + failed_pages ({failed_pages}) != total_pages ({total_pages})",
        )
    pr = float(sm["pass_rate_pct"])
    if total_pages == 0:
        if pr != 0.0:
            _fail(f"{smp}.pass_rate_pct", f"pass_rate_pct ({pr}) must be 0.0 when total_pages == 0")
    else:
        # Exact producer rounding parity: cro_audit_proto.py:2047 uses round(100.0 * passed / total, 1)
        expected_pr = round(100.0 * passed_pages / total_pages, 1)
        if abs(pr - expected_pr) > 0.005:
            _fail(
                f"{smp}.pass_rate_pct",
                f"pass_rate_pct ({pr}) != exact producer rounded rate ({expected_pr:.1f}% for {passed_pages}/{total_pages})",
            )
    if all(isinstance(pg.get("signals"), dict) and "excluded_unusable_cta_count" in pg["signals"] for pg in pages):
        actual_excl = sum(pg["signals"]["excluded_unusable_cta_count"] for pg in pages)
        if sm["excluded_unusable_ctas_total"] != actual_excl:
            _fail(
                f"{smp}.excluded_unusable_ctas_total",
                f"excluded_unusable_ctas_total ({sm['excluded_unusable_ctas_total']}) != sum(pages[*].signals.excluded_unusable_cta_count) ({actual_excl})",
            )
    actual_by_type: dict[str, list[int]] = {}
    for pg in pages:
        pt = pg["page_type"]
        bucket = actual_by_type.setdefault(pt, [0, 0, 0])
        bucket[0] += 1
        if pg["passed"] is True:
            bucket[1] += 1
        else:
            bucket[2] += 1
    if set(bpt.keys()) != set(actual_by_type.keys()):
        _fail(
            f"{smp}.by_page_type",
            f"by_page_type keys {sorted(bpt.keys())!r} != page types in pages {sorted(actual_by_type.keys())!r}",
        )
    bpt_total_sum = 0
    for tk, tvo in bpt.items():
        exp_t, exp_p, exp_f = actual_by_type[tk]
        tp = f"{smp}.by_page_type[{tk!r}]"
        if tvo["total"] != exp_t:
            _fail(f"{tp}.total", f"total ({tvo['total']}) != actual {tk!r} page count ({exp_t})")
        bpt_total_sum += tvo["total"]
        if tvo["passed"] != exp_p:
            _fail(f"{tp}.passed", f"passed ({tvo['passed']}) != actual {tk!r} passed count ({exp_p})")
        if tvo["failed"] != exp_f:
            _fail(f"{tp}.failed", f"failed ({tvo['failed']}) != actual {tk!r} failed count ({exp_f})")
        if tvo["passed"] + tvo["failed"] != tvo["total"]:
            _fail(tp, f"passed ({tvo['passed']}) + failed ({tvo['failed']}) != total ({tvo['total']})")
    if bpt_total_sum != total_pages:
        _fail(f"{smp}.by_page_type", f"sum(by_page_type[*].total) ({bpt_total_sum}) != total_pages ({total_pages})")

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "schema",
                "ok",
                "crawl_status_applied",
                "disclaimer",
                "page_type_rules_version",
                "placement_model",
                "summary",
                "evaluation_metrics",
                "finding_level_metrics",
                "pages",
            }
        ),
        path,
    )


def _validate_engine_percentages(pct_engine_maps, obj, path, engine_keys, engines):
    for map_k, eng_field in pct_engine_maps:
        m = _req_dict(_req_key(obj, map_k, path), f"{path}.{map_k}")
        if set(m.keys()) != engine_keys:
            _fail(
                f"{path}.{map_k}",
                f"key set {sorted(m.keys())!r} != engines key set {sorted(engine_keys)!r}",
            )
        for ek, ev in m.items():
            _req_str(ek, f"{path}.{map_k} key", non_empty=True)
            if ev is not None:
                _req_num(ev, f"{path}.{map_k}[{ek!r}]", min_val=0.0, max_val=100.0)
            eng_val = engines[ek][eng_field]
            if (ev is None) != (eng_val is None) or (
                ev is not None and eng_val is not None and abs(float(ev) - float(eng_val)) > 1e-6
            ):
                _fail(
                    f"{path}.{map_k}[{ek!r}]",
                    f"value ({ev!r}) != engines[{ek!r}].{eng_field} ({eng_val!r})",
                )


def _validate_cohort_retention(payload: Any) -> None:
    path = "cohort-retention"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.cohort-retention.v1", path)
    _req_bool(_req_key(obj, "ok", path), f"{path}.ok")
    _req_literal(_req_key(obj, "currency", path), "USD", f"{path}.currency")
    cutoff_sem = _req_enum(
        _req_key(obj, "cutoff_semantics", path), COHORT_CUTOFF_SEMANTICS_ENUM, f"{path}.cutoff_semantics"
    )
    ts_keys = (
        "reference_ts_utc",
        "reference_exclusive_utc",
        "d7_cutoff_utc",
        "d30_cutoff_utc",
    )
    parsed_ts: dict[str, dt.datetime] = {}
    for tk in ts_keys:
        parsed_ts[tk] = _parse_iso_timestamp_utc(_req_key(obj, tk, path), f"{path}.{tk}")

    # Exact temporal cutoff reconciliation matching cohort_ledger_v2_proto.py:646-662,890-892 (Astra R11-B1)
    ref_display_dt = parsed_ts["reference_ts_utc"]
    ref_excl_dt = parsed_ts["reference_exclusive_utc"]
    d7_dt = parsed_ts["d7_cutoff_utc"]
    d30_dt = parsed_ts["d30_cutoff_utc"]
    try:
        if cutoff_sem == "exclusive_next_day_utc":
            if (ref_display_dt.hour, ref_display_dt.minute, ref_display_dt.second, ref_display_dt.microsecond) != (
                0,
                0,
                0,
                0,
            ):
                _fail(
                    f"{path}.reference_ts_utc",
                    f"cutoff_semantics='exclusive_next_day_utc' requires midnight UTC timestamp, got {obj['reference_ts_utc']!r}",
                )
            exp_ref_excl = ref_display_dt
        else:
            exp_ref_excl = ref_display_dt + dt.timedelta(microseconds=1)
        exp_d7 = exp_ref_excl - dt.timedelta(days=7)
        exp_d30 = exp_ref_excl - dt.timedelta(days=30)
    except OverflowError:
        _fail(f"{path}.reference_ts_utc", f"reference_ts_utc ({obj['reference_ts_utc']!r}) overflows cutoff arithmetic")
        raise  # unreachable
    if ref_excl_dt != exp_ref_excl:
        _fail(
            f"{path}.reference_exclusive_utc",
            f"reference_exclusive_utc ({obj['reference_exclusive_utc']!r}) != expected ({exp_ref_excl.isoformat().replace('+00:00', 'Z')!r}) for cutoff_semantics={cutoff_sem!r}",
        )
    if d7_dt != exp_d7:
        _fail(
            f"{path}.d7_cutoff_utc",
            f"d7_cutoff_utc ({obj['d7_cutoff_utc']!r}) != reference_exclusive_utc - 7d ({exp_d7.isoformat().replace('+00:00', 'Z')!r})",
        )
    if d30_dt != exp_d30:
        _fail(
            f"{path}.d30_cutoff_utc",
            f"d30_cutoff_utc ({obj['d30_cutoff_utc']!r}) != reference_exclusive_utc - 30d ({exp_d30.isoformat().replace('+00:00', 'Z')!r})",
        )
    int_keys = (
        "total_input_users",
        "included_users",
        "future_first_touch_excluded",
        "post_reference_signups_excluded",
        "post_reference_paid_excluded",
        "post_reference_activity_excluded",
    )
    for ik in int_keys:
        _req_int(_req_key(obj, ik, path), f"{path}.{ik}", min_val=0)
    included_users = obj["included_users"]
    total_input_users = obj["total_input_users"]
    future_excluded = obj["future_first_touch_excluded"]
    post_ref_rev = _req_num(
        _req_key(obj, "post_reference_revenue_excluded_usd", path),
        f"{path}.post_reference_revenue_excluded_usd",
        min_val=0.0,
    )
    _validate_str_or_scalar_dict_list(_req_key(obj, "warnings", path), f"{path}.warnings")

    engines = _req_dict(_req_key(obj, "engines", path), f"{path}.engines")
    for ek, ev in engines.items():
        _req_str(ek, f"{path}.engines key", non_empty=True)
        _validate_cohort_metric_block(ev, f"{path}.engines[{ek!r}]")

    engine_keys = set(engines.keys())

    # ALL 6 per-engine metric maps are REQUIRED, non-null dicts, exact engine key sets & exact value parity
    pct_engine_maps: tuple[tuple[str, str], ...] = (
        ("conversion_rate_by_engine", "conversion_rate_pct"),
        ("signup_to_paid_pct_by_engine", "signup_to_paid_pct"),
        ("d7_retention_by_engine", "d7_retention_pct"),
        ("d30_retention_by_engine", "d30_retention_pct"),
    )
    _validate_engine_percentages(pct_engine_maps, obj, path, engine_keys, engines)

    m_dp = _req_dict(_req_key(obj, "direct_paid_users_by_engine", path), f"{path}.direct_paid_users_by_engine")
    if set(m_dp.keys()) != engine_keys:
        _fail(
            f"{path}.direct_paid_users_by_engine",
            f"key set {sorted(m_dp.keys())!r} != engines key set {sorted(engine_keys)!r}",
        )
    for ek, ev in m_dp.items():
        _req_str(ek, f"{path}.direct_paid_users_by_engine key", non_empty=True)
        _req_int(ev, f"{path}.direct_paid_users_by_engine[{ek!r}]", min_val=0)
        if ev != engines[ek]["direct_paid_users"]:
            _fail(
                f"{path}.direct_paid_users_by_engine[{ek!r}]",
                f"value ({ev!r}) != engines[{ek!r}].direct_paid_users ({engines[ek]['direct_paid_users']!r})",
            )

    m_arpu = _req_dict(_req_key(obj, "arpu_by_engine", path), f"{path}.arpu_by_engine")
    if set(m_arpu.keys()) != engine_keys:
        _fail(
            f"{path}.arpu_by_engine",
            f"key set {sorted(m_arpu.keys())!r} != engines key set {sorted(engine_keys)!r}",
        )
    for ek, ev in m_arpu.items():
        _req_str(ek, f"{path}.arpu_by_engine key", non_empty=True)
        if ev is not None:
            _req_num(ev, f"{path}.arpu_by_engine[{ek!r}]", min_val=0.0)
        eng_val = engines[ek]["arpu_usd"]
        if (ev is None) != (eng_val is None) or (
            ev is not None and eng_val is not None and abs(float(ev) - float(eng_val)) > 1e-6
        ):
            _fail(
                f"{path}.arpu_by_engine[{ek!r}]",
                f"value ({ev!r}) != engines[{ek!r}].arpu_usd ({eng_val!r})",
            )

    ov = _req_dict(_req_key(obj, "overall", path), f"{path}.overall")
    _validate_cohort_metric_block(ov, f"{path}.overall")
    ai_comb = _req_dict(_req_key(obj, "ai_engines_combined", path), f"{path}.ai_engines_combined")
    _validate_cohort_metric_block(ai_comb, f"{path}.ai_engines_combined")

    # Cross-field population & aggregate-to-engine reconciliation (Astra R9-B1 + R10-B1 + R10-H1)
    if included_users > total_input_users:
        _fail(f"{path}.included_users", f"included_users ({included_users}) > total_input_users ({total_input_users})")
    if included_users + future_excluded != total_input_users:
        _fail(
            path,
            f"included_users ({included_users}) + future_first_touch_excluded ({future_excluded}) != total_input_users ({total_input_users})",
        )
    if ov["users"] != included_users:
        _fail(f"{path}.overall.users", f"overall.users ({ov['users']}) != included_users ({included_users})")
    if ai_comb["users"] > ov["users"]:
        _fail(f"{path}.ai_engines_combined.users", f"ai_engines_combined.users ({ai_comb['users']}) > overall.users ({ov['users']})")

    for sum_field in (
        "users",
        "signups",
        "paid_users",
        "paid_from_signups",
        "direct_paid_users",
        "d7_eligible_users",
        "d7_retained_users",
        "d7_right_censored_excluded",
        "d30_eligible_users",
        "d30_retained_users",
        "d30_right_censored_excluded",
        "post_reference_signups_excluded",
        "post_reference_paid_excluded",
        "post_reference_activity_excluded",
    ):
        eng_sum = sum(ev[sum_field] for ev in engines.values())
        if ov[sum_field] != eng_sum:
            _fail(
                f"{path}.overall.{sum_field}",
                f"overall.{sum_field} ({ov[sum_field]}) != sum(engines[*].{sum_field}) ({eng_sum})",
            )

    eng_rev_sum = sum(float(ev["total_revenue_usd"]) for ev in engines.values())
    if abs(float(ov["total_revenue_usd"]) - eng_rev_sum) > 0.02:
        _fail(
            f"{path}.overall.total_revenue_usd",
            f"overall.total_revenue_usd ({ov['total_revenue_usd']}) != sum(engines[*].total_revenue_usd) ({eng_rev_sum:.2f})",
        )
    eng_post_rev_sum = sum(float(ev["post_reference_revenue_excluded_usd"]) for ev in engines.values())
    if abs(float(ov["post_reference_revenue_excluded_usd"]) - eng_post_rev_sum) > 0.02:
        _fail(
            f"{path}.overall.post_reference_revenue_excluded_usd",
            f"overall.post_reference_revenue_excluded_usd ({ov['post_reference_revenue_excluded_usd']}) != sum(engines[*].post_reference_revenue_excluded_usd) ({eng_post_rev_sum:.2f})",
        )
    # Exact ai_engines_combined subset reconciliation against COHORT_AI_ENGINES (Astra R11-B1)
    ai_eng_blocks = [ev for ek, ev in engines.items() if ek in COHORT_AI_ENGINES]
    for sum_field in (
        "users",
        "users_acquired",
        "signups",
        "paid_users",
        "paid_from_signups",
        "direct_paid_users",
        "d7_eligible_users",
        "d7_retained_users",
        "d7_right_censored_excluded",
        "d30_eligible_users",
        "d30_retained_users",
        "d30_right_censored_excluded",
        "post_reference_signups_excluded",
        "post_reference_paid_excluded",
        "post_reference_activity_excluded",
    ):
        ai_eng_sum = sum(ev[sum_field] for ev in ai_eng_blocks)
        if ai_comb[sum_field] != ai_eng_sum:
            _fail(
                f"{path}.ai_engines_combined.{sum_field}",
                f"ai_engines_combined.{sum_field} ({ai_comb[sum_field]}) != sum(AI engines[*].{sum_field}) ({ai_eng_sum})",
            )
    ai_rev_sum = sum(float(ev["total_revenue_usd"]) for ev in ai_eng_blocks)
    if abs(float(ai_comb["total_revenue_usd"]) - ai_rev_sum) > 0.02:
        _fail(
            f"{path}.ai_engines_combined.total_revenue_usd",
            f"ai_engines_combined.total_revenue_usd ({ai_comb['total_revenue_usd']}) != sum(AI engines[*].total_revenue_usd) ({ai_rev_sum:.2f})",
        )
    ai_post_rev_sum = sum(float(ev["post_reference_revenue_excluded_usd"]) for ev in ai_eng_blocks)
    if abs(float(ai_comb["post_reference_revenue_excluded_usd"]) - ai_post_rev_sum) > 0.02:
        _fail(
            f"{path}.ai_engines_combined.post_reference_revenue_excluded_usd",
            f"ai_engines_combined.post_reference_revenue_excluded_usd ({ai_comb['post_reference_revenue_excluded_usd']}) != sum(AI engines[*].post_reference_revenue_excluded_usd) ({ai_post_rev_sum:.2f})",
        )

    for top_post_k in ("post_reference_signups_excluded", "post_reference_paid_excluded", "post_reference_activity_excluded"):
        if obj[top_post_k] != ov[top_post_k]:
            _fail(f"{path}.{top_post_k}", f"{top_post_k} ({obj[top_post_k]}) != overall.{top_post_k} ({ov[top_post_k]})")
    if abs(post_ref_rev - float(ov["post_reference_revenue_excluded_usd"])) > 0.02:
        _fail(
            f"{path}.post_reference_revenue_excluded_usd",
            f"post_reference_revenue_excluded_usd ({post_ref_rev}) != overall.post_reference_revenue_excluded_usd ({ov['post_reference_revenue_excluded_usd']})",
        )

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "schema",
                "ok",
                "currency",
                "cutoff_semantics",
                *ts_keys,
                *int_keys,
                "post_reference_revenue_excluded_usd",
                "warnings",
                "engines",
                *(mk for mk, _ in pct_engine_maps),
                "direct_paid_users_by_engine",
                "arpu_by_engine",
                "overall",
                "ai_engines_combined",
            }
        ),
        path,
    )


def _validate_decay_item(item: dict[str, Any], path: str) -> None:
    _req_str(_req_key(item, "target", path), f"{path}.target", non_empty=True)
    _req_enum(_req_key(item, "status", path), DECAY_STATUS_ENUM, f"{path}.status")
    _req_bool(_req_key(item, "decay_flagged", path), f"{path}.decay_flagged")
    req_nullable_int_keys = ("baseline_clicks", "mid_clicks", "latest_clicks")
    for ik in req_nullable_int_keys:
        iv = _req_key(item, ik, path)
        if iv is not None:
            _req_int(iv, f"{path}.{ik}", min_val=0)
    _opt_int(item, "days_since_modified", path, min_val=0, nullable=True)
    req_nullable_num_keys = (
        "cumulative_delta_pct",
        "step1_delta_pct",
        "step1_drop_ratio",
        "step2_delta_pct",
        "step2_drop_ratio",
    )
    for nk in req_nullable_num_keys:
        nv = _req_key(item, nk, path)
        if nv is not None:
            _req_num(nv, f"{path}.{nk}")
    opt_num_keys = (
        "click_change_pct",
        "clicks_delta_pct",
        "priority_score",
        "staleness_multiplier",
    )
    for nk in opt_num_keys:
        _opt_num(item, nk, path, nullable=True)
    _req_bool(_req_key(item, "stale_gt_threshold", path), f"{path}.stale_gt_threshold")
    str_keys = ("granularity", "priority_tier", "date_modified_source", "enrichment_note", "url")
    for sk in str_keys:
        _opt_str(item, sk, path, nullable=True)
    if "date_modified" in item and item["date_modified"] is not None:
        _req_iso_date(item["date_modified"], f"{path}.date_modified")
    eval_wins = _req_list_of_strs(_req_key(item, "evaluated_windows", path), f"{path}.evaluated_windows", non_empty_items=True)
    if len(eval_wins) != 3:
        _fail(f"{path}.evaluated_windows", f"expected exactly 3 evaluated_windows, got {len(eval_wins)}")
    wc = _req_dict(_req_key(item, "window_clicks", path), f"{path}.window_clicks")
    for wk, wv in wc.items():
        _req_str(wk, f"{path}.window_clicks key", non_empty=True)
        if wv is not None:
            _req_int(wv, f"{path}.window_clicks[{wk!r}]", min_val=0)
    _reject_unexpected_keys(
        item,
        frozenset(
            {
                "target",
                "status",
                "decay_flagged",
                *req_nullable_int_keys,
                "days_since_modified",
                *req_nullable_num_keys,
                *opt_num_keys,
                "stale_gt_threshold",
                *str_keys,
                "date_modified",
                "evaluated_windows",
                "window_clicks",
            }
        ),
        path,
    )


def _reconcile_decay_item_trajectory(
    item: dict[str, Any],
    *,
    path: str,
    windows_comparable: bool,
    window_ids: list[str],
    drop_threshold_pct: float,
    drop_threshold_ratio: float,
    min_baseline_clicks: int,
) -> None:
    """Reconcile click trajectory, window_clicks, step/cumulative deltas & status/flagged (Astra R11-B1 + R11-H1 + R12-M1)."""
    ew = item["evaluated_windows"]
    wc = item["window_clicks"]
    if len(window_ids) >= 3 and ew != window_ids[-3:]:
        _fail(f"{path}.evaluated_windows", f"evaluated_windows ({ew!r}) != last 3 window_ids ({window_ids[-3:]!r})")
    if set(wc.keys()) != set(window_ids):
        _fail(
            f"{path}.window_clicks",
            f"window_clicks keys {sorted(wc.keys())!r} != windows window_ids {sorted(window_ids)!r}",
        )
    c0 = item["baseline_clicks"]
    c1 = item["mid_clicks"]
    c2 = item["latest_clicks"]
    for win_id, click_val, field_name in (
        (ew[0], c0, "baseline_clicks"),
        (ew[1], c1, "mid_clicks"),
        (ew[2], c2, "latest_clicks"),
    ):
        if win_id not in wc:
            _fail(f"{path}.window_clicks", f"window_clicks missing evaluated window {win_id!r}")
        if wc[win_id] != click_val:
            _fail(
                f"{path}.{field_name}",
                f"{field_name} ({click_val!r}) != window_clicks[{win_id!r}] ({wc[win_id]!r})",
            )

    any_incomplete = c0 is None or c1 is None or c2 is None
    exp_drop1 = ((c0 - c1) / c0) if (not any_incomplete and c0 is not None and c1 is not None and c0 > 0) else None
    exp_drop2 = ((c1 - c2) / c1) if (not any_incomplete and c1 is not None and c2 is not None and c1 > 0) else None
    exp_step1 = round(100.0 * (c1 - c0) / c0, 2) if (not any_incomplete and c0 is not None and c1 is not None and c0 > 0) else None
    exp_step2 = round(100.0 * (c2 - c1) / c1, 2) if (not any_incomplete and c1 is not None and c2 is not None and c1 > 0) else None
    exp_cum = round(100.0 * (c2 - c0) / c0, 2) if (not any_incomplete and c0 is not None and c2 is not None and c0 > 0) else None

    for fld, exp_v, tol in (
        ("step1_drop_ratio", exp_drop1, 1e-4),
        ("step2_drop_ratio", exp_drop2, 1e-4),
        ("step1_delta_pct", exp_step1, 0.15),
        ("step2_delta_pct", exp_step2, 0.15),
        ("cumulative_delta_pct", exp_cum, 0.15),
    ):
        act_v = item[fld]
        if exp_v is None:
            if act_v is not None:
                _fail(f"{path}.{fld}", f"expected None for {fld}, got {act_v!r}")
        else:
            if act_v is None or abs(float(act_v) - exp_v) > tol:
                _fail(f"{path}.{fld}", f"{fld} ({act_v!r}) inconsistent with click trajectory (expected {exp_v:.4f}, tol={tol})")

    if not windows_comparable:
        exp_status = "incomparable_windows"
        exp_flagged = False
    elif any_incomplete:
        exp_status = "insufficient_data"
        exp_flagged = False
    else:
        assert c0 is not None and c1 is not None and c2 is not None
        step1_drop = exp_drop1 is not None and exp_drop1 > drop_threshold_ratio
        step2_drop = exp_drop2 is not None and exp_drop2 > drop_threshold_ratio
        sustained_zero_collapse = c0 > 0 and c1 == 0 and c2 == 0
        if c0 < min_baseline_clicks:
            exp_status = "insufficient_baseline"
            exp_flagged = False
        elif (step1_drop and step2_drop) or sustained_zero_collapse:
            exp_status = "decaying"
            exp_flagged = True
        elif step1_drop and c2 > c1:
            exp_status = "recovered_blip"
            exp_flagged = False
        elif step1_drop and not step2_drop:
            exp_status = "stabilized_after_drop"
            exp_flagged = False
        elif not step1_drop and step2_drop:
            exp_status = "single_window_drop_watch"
            exp_flagged = False
        else:
            exp_status = "healthy"
            exp_flagged = False

    if item["status"] != exp_status:
        _fail(f"{path}.status", f"status ({item['status']!r}) != expected ({exp_status!r}) from click trajectory")
    if item["decay_flagged"] is not exp_flagged:
        _fail(
            f"{path}.decay_flagged",
            f"decay_flagged ({item['decay_flagged']!r}) != expected ({exp_flagged!r}) for status={exp_status!r}",
        )
    if exp_status == "decaying":
        cum_val = item["cumulative_delta_pct"]
        if cum_val is None or float(cum_val) > -drop_threshold_pct:
            _fail(
                f"{path}.cumulative_delta_pct",
                f"status='decaying' requires cumulative_delta_pct <= -{drop_threshold_pct}, got {cum_val!r}",
            )


def _validate_decay_windows(obj, wins, path):
    ref_date = dt.date.fromisoformat(obj["reference_date"])
    top_window_days = obj["window_days"]
    prev_end_d: dt.date | None = None
    window_ids: list[str] = []
    for idx, w in enumerate(wins):
        wp = f"{path}.windows[{idx}]"
        ws_str = _req_iso_date(_req_key(w, "window_start", wp), f"{wp}.window_start")
        we_str = _req_iso_date(_req_key(w, "window_end", wp), f"{wp}.window_end")
        start_d = dt.date.fromisoformat(ws_str)
        end_d = dt.date.fromisoformat(we_str)
        if end_d < start_d:
            _fail(wp, f"window_end ({we_str}) precedes window_start ({ws_str})")
        if end_d > ref_date:
            _fail(f"{wp}.window_end", f"future window_end ({we_str}) exceeds reference_date ({obj['reference_date']})")
        if prev_end_d is not None and not (prev_end_d < start_d):
            _fail(
                wp,
                f"non-chronological or overlapping windows: previous window_end ({prev_end_d.isoformat()}) >= current window_start ({ws_str})",
            )
        prev_end_d = end_d

        expected_wid = f"{ws_str}..{we_str}"
        wid = _req_str(_req_key(w, "window_id", wp), f"{wp}.window_id", non_empty=True)
        if wid != expected_wid:
            _fail(f"{wp}.window_id", f"window_id ({wid!r}) != expected ({expected_wid!r})")
        window_ids.append(wid)

        w_days = _req_int(_req_key(w, "window_days", wp), f"{wp}.window_days", min_val=1)
        computed_days = (end_d - start_d).days + 1
        if w_days != computed_days:
            _fail(
                f"{wp}.window_days",
                f"window_days ({w_days}) != inclusive date span ({computed_days})",
            )
        if w_days != top_window_days:
            _fail(
                f"{wp}.window_days",
                f"window_days ({w_days}) != top-level window_days ({top_window_days})",
            )
        _req_bool(_req_key(w, "finalized", wp), f"{wp}.finalized")
        mode = _req_enum(_req_key(w, "brand_filter_mode", wp), GSC_BRAND_FILTER_MODES, f"{wp}.brand_filter_mode")
        _opt_str(w, "brand_regex", wp, nullable=True)
        _opt_str(w, "classifier_id", wp, nullable=True)
        raw_rx = w.get("brand_regex")
        raw_cid = w.get("classifier_id")
        if mode == "brand_regex":
            if not isinstance(raw_rx, str) or not raw_rx.strip():
                _fail(f"{wp}.brand_regex", "brand_filter_mode='brand_regex' requires non-empty 'brand_regex'")
            if raw_cid is not None:
                _fail(f"{wp}.classifier_id", f"brand_filter_mode='brand_regex' requires classifier_id=None, got {raw_cid!r}")
        elif mode == "preclassified_verified":
            if raw_rx is not None:
                _fail(f"{wp}.brand_regex", f"brand_filter_mode='preclassified_verified' requires brand_regex=None, got {raw_rx!r}")
            if not isinstance(raw_cid, str) or not raw_cid.strip():
                _fail(f"{wp}.classifier_id", "brand_filter_mode='preclassified_verified' requires non-empty 'classifier_id'")
        else:
            if raw_rx is not None:
                _fail(f"{wp}.brand_regex", f"brand_filter_mode='gsc_branded_classification' requires brand_regex=None, got {raw_rx!r}")
            if raw_cid is not None:
                _fail(f"{wp}.classifier_id", f"brand_filter_mode='gsc_branded_classification' requires classifier_id=None, got {raw_cid!r}")
        _reject_unexpected_keys(
            w,
            frozenset(
                {
                    "window_start",
                    "window_end",
                    "window_id",
                    "brand_filter_mode",
                    "brand_regex",
                    "classifier_id",
                    "window_days",
                    "finalized",
                }
            ),
            wp,
        )
    return window_ids


def _validate_content_decay(payload: Any) -> None:
    path = "content-decay"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.content-decay.v1", path)
    _req_bool(_req_key(obj, "ok", path), f"{path}.ok")
    _req_str(_req_key(obj, "granularity", path), f"{path}.granularity", non_empty=True)
    _req_iso_date(_req_key(obj, "reference_date", path), f"{path}.reference_date")
    _req_int(_req_key(obj, "window_days", path), f"{path}.window_days", min_val=1)
    _req_bool(_req_key(obj, "windows_comparable", path), f"{path}.windows_comparable")
    _validate_str_or_scalar_dict_list(_req_key(obj, "warnings", path), f"{path}.warnings")

    th = _req_dict(_req_key(obj, "thresholds", path), f"{path}.thresholds")
    tp = f"{path}.thresholds"
    min_baseline_clicks = _req_int(_req_key(th, "min_baseline_clicks", tp), f"{tp}.min_baseline_clicks", min_val=0)
    drop_threshold_pct = _req_num(_req_key(th, "drop_threshold_pct", tp), f"{tp}.drop_threshold_pct")
    drop_threshold_ratio = _req_num(_req_key(th, "drop_threshold_ratio", tp), f"{tp}.drop_threshold_ratio")
    if abs(drop_threshold_ratio - (drop_threshold_pct / 100.0)) > 1e-6:
        _fail(
            f"{tp}.drop_threshold_ratio",
            f"drop_threshold_ratio ({drop_threshold_ratio}) != drop_threshold_pct / 100 ({drop_threshold_pct / 100.0})",
        )
    th_ints = ("consecutive_windows_required", "gsc_finalization_lag_days", "stale_days_enrichment_only")
    for ik in th_ints:
        _req_int(_req_key(th, ik, tp), f"{tp}.{ik}", min_val=0)
    _req_str(_req_key(th, "comparison_mode", tp), f"{tp}.comparison_mode", non_empty=True)
    _reject_unexpected_keys(
        th,
        frozenset({"min_baseline_clicks", "drop_threshold_pct", "drop_threshold_ratio", *th_ints, "comparison_mode"}),
        tp,
    )

    sm = _req_dict(_req_key(obj, "summary", path), f"{path}.summary")
    smp = f"{path}.summary"
    sm_req_ints = (
        "total_evaluated",
        "decay_flagged_count",
        "healthy_count",
        "incomparable_windows_count",
        "incomplete_window_count",
        "insufficient_baseline_count",
        "recovered_blip_count",
        "single_window_drop_watch_count",
        "stabilized_after_drop_count",
        "stale_healthy_not_flagged_count",
    )
    for ik in sm_req_ints:
        _req_int(_req_key(sm, ik, smp), f"{smp}.{ik}", min_val=0)
    _reject_unexpected_keys(
        sm,
        frozenset(sm_req_ints),
        smp,
    )

    wins = _req_list_of_dicts(_req_key(obj, "windows", path), f"{path}.windows")
    # Decay window cardinality, chronology, duration & provenance reconciliation matching P6 (Astra R12-M1)
    if len(wins) < 3:
        _fail(f"{path}.windows", f"content-decay requires at least 3 windows, got {len(wins)}")
    window_ids = _validate_decay_windows(obj, wins, path)

    # Exact cross-window provenance comparability matching P6 decay_and_telemetry_proto.py:2443-2473 (Astra R12-M1)
    compared_wins = wins[-3:]
    compared_modes = [w["brand_filter_mode"] for w in compared_wins]
    if len(set(compared_modes)) != 1:
        provenance_comparable = False
    elif compared_modes[0] == "brand_regex":
        compared_rx = [w.get("brand_regex") for w in compared_wins]
        provenance_comparable = not (
            any(not isinstance(rx, str) or not rx.strip() for rx in compared_rx) or len(set(compared_rx)) != 1
        )
    elif compared_modes[0] == "preclassified_verified":
        compared_cids = [w.get("classifier_id") for w in compared_wins]
        provenance_comparable = not (
            any(not isinstance(cid, str) or not cid.strip() for cid in compared_cids) or len(set(compared_cids)) != 1
        )
    else:
        provenance_comparable = True

    windows_comparable = obj["windows_comparable"]
    if windows_comparable is not provenance_comparable:
        _fail(
            f"{path}.windows_comparable",
            f"windows_comparable ({windows_comparable!r}) contradicts evaluated windows provenance comparability ({provenance_comparable!r})",
        )

    all_items = _req_list_of_dicts(_req_key(obj, "all_items", path), f"{path}.all_items")
    all_by_target: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(all_items):
        ip = f"{path}.all_items[{idx}]"
        _validate_decay_item(item, ip)
        _reconcile_decay_item_trajectory(
            item,
            path=ip,
            windows_comparable=windows_comparable,
            window_ids=window_ids,
            drop_threshold_pct=drop_threshold_pct,
            drop_threshold_ratio=drop_threshold_ratio,
            min_baseline_clicks=min_baseline_clicks,
        )
        tgt = item["target"]
        if tgt in all_by_target:
            _fail(f"{ip}.target", f"duplicate target {tgt!r} in all_items")
        all_by_target[tgt] = item

    flagged = _req_list_of_dicts(_req_key(obj, "flagged", path), f"{path}.flagged")
    flagged_by_target: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(flagged):
        ip = f"{path}.flagged[{idx}]"
        _validate_decay_item(item, ip)
        _reconcile_decay_item_trajectory(
            item,
            path=ip,
            windows_comparable=windows_comparable,
            window_ids=window_ids,
            drop_threshold_pct=drop_threshold_pct,
            drop_threshold_ratio=drop_threshold_ratio,
            min_baseline_clicks=min_baseline_clicks,
        )
        if item["decay_flagged"] is not True:
            _fail(
                f"{ip}.decay_flagged",
                f"every item in flagged must have decay_flagged=True, got {item['decay_flagged']!r}",
            )
        tgt = item["target"]
        if tgt in flagged_by_target:
            _fail(f"{ip}.target", f"duplicate target {tgt!r} in flagged")
        flagged_by_target[tgt] = item

    if not windows_comparable:
        if flagged:
            _fail(f"{path}.flagged", "windows_comparable=False requires flagged=[]")
        if sm["decay_flagged_count"] != 0:
            _fail(f"{smp}.decay_flagged_count", f"windows_comparable=False requires decay_flagged_count=0, got {sm['decay_flagged_count']}")
        for idx, item in enumerate(all_items):
            if item["status"] != "incomparable_windows" or item["decay_flagged"] is not False:
                _fail(
                    f"{path}.all_items[{idx}]",
                    "windows_comparable=False requires status='incomparable_windows' and decay_flagged=False on all items",
                )

    # Exact flagged-subset identity & record equality invariants (Astra R9-B1 + R10-B1)
    expected_flagged_by_target = {tgt: item for tgt, item in all_by_target.items() if item["decay_flagged"] is True}
    if set(flagged_by_target.keys()) != set(expected_flagged_by_target.keys()):
        _fail(
            f"{path}.flagged",
            f"flagged target set {sorted(flagged_by_target.keys())!r} != all_items[decay_flagged=True] target set {sorted(expected_flagged_by_target.keys())!r}",
        )
    for tgt, f_item in flagged_by_target.items():
        if f_item != expected_flagged_by_target[tgt]:
            _fail(
                f"{path}.flagged",
                f"flagged record for target {tgt!r} does not match corresponding all_items record",
            )

    if sm["total_evaluated"] != len(all_items):
        _fail(f"{smp}.total_evaluated", f"total_evaluated ({sm['total_evaluated']}) != len(all_items) ({len(all_items)})")
    if sm["decay_flagged_count"] != len(flagged):
        _fail(
            f"{smp}.decay_flagged_count",
            f"decay_flagged_count ({sm['decay_flagged_count']}) != len(flagged) ({len(flagged)})",
        )
    actual_healthy = sum(1 for x in all_items if x["status"] == "healthy")
    if sm["healthy_count"] != actual_healthy:
        _fail(f"{smp}.healthy_count", f"healthy_count ({sm['healthy_count']}) != count(status=='healthy') ({actual_healthy})")
    status_count_map = (
        ("incomparable_windows_count", "incomparable_windows"),
        ("incomplete_window_count", "insufficient_data"),
        ("insufficient_baseline_count", "insufficient_baseline"),
        ("recovered_blip_count", "recovered_blip"),
        ("single_window_drop_watch_count", "single_window_drop_watch"),
        ("stabilized_after_drop_count", "stabilized_after_drop"),
    )
    for sm_key, status_val in status_count_map:
        actual_cnt = sum(1 for x in all_items if x["status"] == status_val)
        if sm[sm_key] != actual_cnt:
            _fail(f"{smp}.{sm_key}", f"{sm_key} ({sm[sm_key]}) != count(status=={status_val!r}) ({actual_cnt})")
    actual_stale_nf = sum(1 for x in all_items if not x["decay_flagged"] and x.get("stale_gt_threshold") is True)
    if sm["stale_healthy_not_flagged_count"] != actual_stale_nf:
        _fail(
            f"{smp}.stale_healthy_not_flagged_count",
            f"stale_healthy_not_flagged_count ({sm['stale_healthy_not_flagged_count']}) != actual ({actual_stale_nf})",
        )

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "schema",
                "ok",
                "granularity",
                "reference_date",
                "window_days",
                "windows_comparable",
                "warnings",
                "thresholds",
                "summary",
                "windows",
                "all_items",
                "flagged",
            }
        ),
        path,
    )


# ---------------------------------------------------------------------------
# Non-dashboard v0.6.0 schemas (6 schemas)
# ---------------------------------------------------------------------------


def _validate_ctr_curve(payload: Any) -> None:
    path = "ctr-curve.v1"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.ctr-curve.v1", path)
    _req_semver(_req_key(obj, "version", path), f"{path}.version")
    _req_literal(_req_key(obj, "ctr_unit", path), "fraction_0_to_1", f"{path}.ctr_unit")
    for sk in ("curve_name", "interpolation", "source_note", "disclaimer"):
        _opt_str(obj, sk, path)

    positions = _req_dict(_req_key(obj, "positions", path), f"{path}.positions")
    if not positions:
        _fail(f"{path}.positions", "must contain at least one position entry")
    for pk, pv in positions.items():
        _req_str(pk, f"{path}.positions key", non_empty=True)
        pp = f"{path}.positions[{pk!r}]"
        if isinstance(pv, dict):
            _req_num(_req_key(pv, "expected_ctr", pp), f"{pp}.expected_ctr", min_val=0.0, max_val=1.0)
            _opt_num(pv, "low_band", pp, min_val=0.0, max_val=1.0)
            _opt_num(pv, "high_band", pp, min_val=0.0, max_val=1.0)
            _reject_unexpected_keys(pv, frozenset({"expected_ctr", "low_band", "high_band"}), pp)
        else:
            _req_num(pv, pp, min_val=0.0, max_val=1.0)

    tail = _req_dict(_req_key(obj, "tail_beyond_20", path), f"{path}.tail_beyond_20")
    tp = f"{path}.tail_beyond_20"
    _req_num(_req_key(tail, "decay_per_position", tp), f"{tp}.decay_per_position", min_val=0.0, max_val=1.0)
    _req_num(_req_key(tail, "min_expected_ctr", tp), f"{tp}.min_expected_ctr", min_val=0.0, max_val=1.0)
    _reject_unexpected_keys(tail, frozenset({"decay_per_position", "min_expected_ctr"}), tp)

    _reject_unexpected_keys(
        obj,
        frozenset({"schema", "version", "ctr_unit", "curve_name", "interpolation", "source_note", "disclaimer", "positions", "tail_beyond_20"}),
        path,
    )


def _validate_serp_font_widths(payload: Any) -> None:
    path = "serp-font-widths.v1"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.serp-font-widths.v1", path)
    _req_semver(_req_key(obj, "version", path), f"{path}.version")
    for sk in ("calibration_method", "disclaimer"):
        _opt_str(obj, sk, path)

    th = _req_dict(_req_key(obj, "thresholds", path), f"{path}.thresholds")
    for rk in (
        "desktop_title_warn_px",
        "desktop_title_truncate_px",
        "title_too_short_px",
        "desktop_desc_warn_px",
        "desktop_desc_truncate_px",
        "desc_too_short_px",
    ):
        _req_num(_req_key(th, rk, f"{path}.thresholds"), f"{path}.thresholds.{rk}", min_val=0.0)
    for tk, tv in th.items():
        _req_str(tk, f"{path}.thresholds key", non_empty=True)
        _req_num(tv, f"{path}.thresholds.{tk}", min_val=0.0)

    fb = _req_dict(_req_key(obj, "fallback_width_px", path), f"{path}.fallback_width_px")
    for rk in ("title_20px", "desc_14px", "wide_cjk_multiplier"):
        _req_num(_req_key(fb, rk, f"{path}.fallback_width_px"), f"{path}.fallback_width_px.{rk}", min_val=0.0)
    _reject_unexpected_keys(fb, frozenset({"title_20px", "desc_14px", "wide_cjk_multiplier"}), f"{path}.fallback_width_px")

    for tbl_k in ("title_20px_arial", "desc_14px_arial"):
        tbl = _req_dict(_req_key(obj, tbl_k, path), f"{path}.{tbl_k}")
        if not tbl:
            _fail(f"{path}.{tbl_k}", "glyph table must not be empty")
        for gk, gv in tbl.items():
            _req_str(gk, f"{path}.{tbl_k} key")
            _req_num(gv, f"{path}.{tbl_k}[{gk!r}]", min_val=0.0)

    if "measured_error_summary" in obj and obj["measured_error_summary"] is not None:
        mes = _req_dict(obj["measured_error_summary"], f"{path}.measured_error_summary")
        mp = f"{path}.measured_error_summary"
        _opt_int(mes, "corpus_size", mp, min_val=0)
        _opt_str(mes, "font", mp, non_empty=True)
        mes_nums = (
            "p50_abs_err_px",
            "p95_abs_err_px",
            "max_abs_err_px",
            "kerning_counterexample_avatar_to_wear_err_px",
        )
        for nk in mes_nums:
            _opt_num(mes, nk, mp, min_val=0.0)
        _reject_unexpected_keys(mes, frozenset({"corpus_size", "font", *mes_nums}), mp)

    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "schema",
                "version",
                "calibration_method",
                "disclaimer",
                "thresholds",
                "fallback_width_px",
                "title_20px_arial",
                "desc_14px_arial",
                "measured_error_summary",
            }
        ),
        path,
    )


def _validate_crawl_status(payload: Any) -> None:
    path = "crawl-status.v1"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.crawl-status.v1", path)
    urls = _req_list_of_dicts(_req_key(obj, "urls", path), f"{path}.urls")
    for idx, row in enumerate(urls):
        rp = f"{path}.urls[{idx}]"
        _req_str(_req_key(row, "url", rp), f"{rp}.url", non_empty=True)
        _req_int(_req_key(row, "status_code", rp), f"{rp}.status_code", min_val=100, max_val=599)
        _opt_str(row, "final_url", rp, nullable=True)
        _reject_unexpected_keys(row, frozenset({"url", "status_code", "final_url"}), rp)
    _reject_unexpected_keys(obj, frozenset({"schema", "urls"}), path)


def _validate_cohort_history(payload: Any) -> None:
    path = "cohort-history.v1"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.cohort-history.v1", path)
    ver = _req_int(_req_key(obj, "version", path), f"{path}.version")
    if ver != 1:
        _fail(f"{path}.version", f"expected integer version 1, got {ver!r}")
    _req_iso_timestamp(_req_key(obj, "updated_at_utc", path), f"{path}.updated_at_utc")

    entries = _req_list_of_dicts(_req_key(obj, "entries", path), f"{path}.entries")
    for idx, entry in enumerate(entries):
        ep = f"{path}.entries[{idx}]"
        _req_iso_date(_req_key(entry, "date", ep), f"{ep}.date")
        _req_str(_req_key(entry, "brand", ep), f"{ep}.brand", non_empty=True)
        _req_literal(_req_key(entry, "currency", ep), "USD", f"{ep}.currency")
        _req_iso_timestamp(_req_key(entry, "recorded_at_utc", ep), f"{ep}.recorded_at_utc")
        _req_iso_timestamp(_req_key(entry, "reference_ts_utc", ep), f"{ep}.reference_ts_utc")
        _validate_cohort_metric_block(_req_key(entry, "overall", ep), f"{ep}.overall")
        _validate_cohort_metric_block(_req_key(entry, "ai_engines_combined", ep), f"{ep}.ai_engines_combined")
        engs = _req_dict(_req_key(entry, "engine_cohorts", ep), f"{ep}.engine_cohorts")
        for ek, ev in engs.items():
            _req_str(ek, f"{ep}.engine_cohorts key", non_empty=True)
            _validate_cohort_metric_block(ev, f"{ep}.engine_cohorts[{ek!r}]")
        _reject_unexpected_keys(
            entry,
            frozenset(
                {
                    "date",
                    "brand",
                    "currency",
                    "recorded_at_utc",
                    "reference_ts_utc",
                    "overall",
                    "ai_engines_combined",
                    "engine_cohorts",
                }
            ),
            ep,
        )
    _reject_unexpected_keys(obj, frozenset({"schema", "version", "updated_at_utc", "entries"}), path)


def _validate_gsc_page_archive(payload: Any) -> None:
    path = "gsc-page-archive.v1"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.gsc-page-archive.v1", path)
    ver = _req_int(_req_key(obj, "version", path), f"{path}.version")
    if ver != 1:
        _fail(f"{path}.version", f"expected integer version 1, got {ver!r}")
    _req_literal(_req_key(obj, "granularity", path), "page", f"{path}.granularity")
    raw_archive_site = _req_str(_req_key(obj, "site", path), f"{path}.site", non_empty=True)
    archive_site = _normalize_gsc_site(raw_archive_site, f"{path}.site")
    _opt_iso_timestamp(obj, "updated_at_utc", path, nullable=True)
    _reject_unexpected_keys(obj, frozenset({"schema", "version", "granularity", "site", "updated_at_utc", "windows"}), path)

    windows = _req_list_of_dicts(_req_key(obj, "windows", path), f"{path}.windows")
    for idx, win in enumerate(windows):
        wp = f"{path}.windows[{idx}]"
        ws_str = _req_iso_date(_req_key(win, "window_start", wp), f"{wp}.window_start")
        we_str = _req_iso_date(_req_key(win, "window_end", wp), f"{wp}.window_end")
        start_d = dt.date.fromisoformat(ws_str)
        end_d = dt.date.fromisoformat(we_str)
        if end_d < start_d:
            _fail(wp, f"window_end ({we_str}) precedes window_start ({ws_str})")
        w_days = _req_int(_req_key(win, "window_days", wp), f"{wp}.window_days", min_val=1)
        computed_days = (end_d - start_d).days + 1
        if w_days != computed_days:
            _fail(
                f"{wp}.window_days",
                f"window_days ({w_days}) does not match inclusive date span [{ws_str}..{we_str}] ({computed_days} days)",
            )
        _req_bool(_req_key(win, "finalized", wp), f"{wp}.finalized")
        mode = _req_enum(_req_key(win, "brand_filter_mode", wp), GSC_BRAND_FILTER_MODES, f"{wp}.brand_filter_mode")
        _opt_iso_timestamp(win, "archived_at_utc", wp, nullable=True)

        # Normalized site parity with archive site (Astra R9-H2)
        if "site" in win:
            raw_w_site = _req_str(win["site"], f"{wp}.site", non_empty=True)
            w_site = _normalize_gsc_site(raw_w_site, f"{wp}.site")
            if w_site != archive_site:
                _fail(f"{wp}.site", f"window site ({w_site!r}) does not match archive site ({archive_site!r})")

        # Strict brand_filter_mode provenance rules (100% parity with P6 — Astra R9-H2)
        _opt_str(win, "brand_regex", wp, nullable=True)
        _opt_str(win, "classifier_id", wp, nullable=True)
        raw_brand_regex = win.get("brand_regex")
        raw_classifier_id = win.get("classifier_id")
        if mode == "brand_regex":
            if raw_brand_regex is None or not raw_brand_regex.strip():
                _fail(f"{wp}.brand_regex", "brand_filter_mode='brand_regex' requires non-empty 'brand_regex'")
            try:
                re.compile(raw_brand_regex.strip(), re.IGNORECASE)
            except re.error as exc:
                _fail(f"{wp}.brand_regex", f"invalid regex {raw_brand_regex!r}: {exc}")
            if raw_classifier_id is not None:
                _fail(
                    f"{wp}.classifier_id",
                    f"brand_filter_mode='brand_regex' requires classifier_id=None, got {raw_classifier_id!r}",
                )
        elif mode == "gsc_branded_classification":
            if raw_brand_regex is not None:
                _fail(
                    f"{wp}.brand_regex",
                    f"brand_filter_mode='gsc_branded_classification' requires brand_regex=None, got {raw_brand_regex!r}",
                )
            if raw_classifier_id is not None:
                _fail(
                    f"{wp}.classifier_id",
                    f"brand_filter_mode='gsc_branded_classification' requires classifier_id=None, got {raw_classifier_id!r}",
                )
        elif mode == "preclassified_verified":
            if raw_brand_regex is not None:
                _fail(
                    f"{wp}.brand_regex",
                    f"brand_filter_mode='preclassified_verified' requires brand_regex=None, got {raw_brand_regex!r}",
                )
            if raw_classifier_id is None or not raw_classifier_id.strip():
                _fail(f"{wp}.classifier_id", "brand_filter_mode='preclassified_verified' requires non-empty 'classifier_id'")

        _reject_unexpected_keys(
            win,
            frozenset(
                {
                    "window_start",
                    "window_end",
                    "window_days",
                    "finalized",
                    "brand_filter_mode",
                    "archived_at_utc",
                    "site",
                    "brand_regex",
                    "classifier_id",
                    "records",
                    "query_warnings",
                    "transition_guard",
                }
            ),
            wp,
        )

        recs = _req_list_of_dicts(_req_key(win, "records", wp), f"{wp}.records")
        seen_urls: set[str] = set()
        for ridx, rec in enumerate(recs):
            rp = f"{wp}.records[{ridx}]"
            # ALL 7 canonical record keys are REQUIRED on every record (Astra R8 H-04):
            raw_url = _req_str(_req_key(rec, "url", rp), f"{rp}.url", non_empty=True)
            norm_url = _normalize_gsc_url(raw_url, f"{rp}.url")
            if norm_url in seen_urls:
                _fail(f"{rp}.url", f"duplicate canonical url {norm_url!r} within window")
            seen_urls.add(norm_url)
            clicks_val = _req_key(rec, "clicks", rp)
            nb_clicks_val = _req_key(rec, "non_brand_clicks", rp)
            clicks_complete = _req_bool(_req_key(rec, "clicks_complete", rp), f"{rp}.clicks_complete")
            partial_val = _req_key(rec, "observed_clicks_partial", rp)
            impressions_val = _req_key(rec, "impressions", rp)
            date_mod_val = _req_key(rec, "date_modified", rp)

            if impressions_val is not None:
                _req_int(impressions_val, f"{rp}.impressions", min_val=0)
            if date_mod_val is not None:
                _req_iso_date(date_mod_val, f"{rp}.date_modified")
            _reject_unexpected_keys(
                rec,
                frozenset(
                    {
                        "url",
                        "clicks",
                        "non_brand_clicks",
                        "clicks_complete",
                        "observed_clicks_partial",
                        "impressions",
                        "date_modified",
                    }
                ),
                rp,
            )

            # Strict cross-field consistency for complete vs. partial archive records (Astra R7 H-01 + R8 H-04):
            if clicks_complete is True:
                _req_int(clicks_val, f"{rp}.clicks", min_val=0)
                _req_int(nb_clicks_val, f"{rp}.non_brand_clicks", min_val=0)
                if nb_clicks_val > clicks_val:
                    _fail(f"{rp}.non_brand_clicks", "must not exceed clicks")
                if partial_val is not None:
                    _fail(
                        f"{rp}.observed_clicks_partial",
                        "must be None when clicks_complete is True",
                    )
            else:
                if clicks_val is not None:
                    _fail(f"{rp}.clicks", "must be None when clicks_complete is False")
                if nb_clicks_val is not None:
                    _fail(f"{rp}.non_brand_clicks", "must be None when clicks_complete is False")
                _req_int(partial_val, f"{rp}.observed_clicks_partial", min_val=0)
        validate_search_diagnostics(win, wp)


def _validate_passage_telemetry(payload: Any) -> None:
    path = "passage-telemetry.v1"
    obj = _req_dict(payload, path)
    _req_schema(obj, "geo-seo-kit.passage-telemetry.v1", path)
    if "visible_headings" in obj:
        _fail(f"{path}.visible_headings", "free-text 'visible_headings' is forbidden in passage-telemetry.v1")
    _req_str(_req_key(obj, "telemetry_mode", path), f"{path}.telemetry_mode", non_empty=True)
    bool_keys = (
        "capture_text_fragment_opt_in",
        "browser_exposed_nav_directive",
        "fallback_used",
        "consent_granted",
        "beacon_sent",
    )
    for bk in bool_keys:
        _req_bool(_req_key(obj, bk, path), f"{path}.{bk}")
    _req_str(_req_key(obj, "path", path), f"{path}.path")
    _req_int(_req_key(obj, "visible_heading_count", path), f"{path}.visible_heading_count", min_val=0)
    _req_list_of_strs(_req_key(obj, "visible_heading_ids", path), f"{path}.visible_heading_ids")
    opt_strs = (
        "text_fragment",
        "hash_anchor",
        "referrer_host",
        "ai_engine",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "beacon_blocked_reason",
    )
    for sk in opt_strs:
        _opt_str(obj, sk, path, nullable=True)
    _reject_unexpected_keys(
        obj,
        frozenset(
            {
                "schema",
                "telemetry_mode",
                *bool_keys,
                "path",
                "visible_heading_count",
                "visible_heading_ids",
                *opt_strs,
            }
        ),
        path,
    )


# ---------------------------------------------------------------------------
# AI search exports: bing-ai.v1 and gsc-genai.v1
# ---------------------------------------------------------------------------


def _closed(val: Any, path: str, checks: dict[str, Callable[[Any, str], Any]]) -> dict[str, Any]:
    """Require exactly the keys of ``checks`` and run each check on its value."""
    obj = _req_dict(val, path)
    _reject_unexpected_keys(obj, frozenset(checks), path)
    for key, check in checks.items():
        check(_req_key(obj, key, path), f"{path}.{key}")
    return obj


def _closed_rows(val: Any, path: str, checks: dict[str, Callable[[Any, str], Any]]) -> list[dict[str, Any]]:
    return [_closed(row, f"{path}[{idx}]", checks) for idx, row in enumerate(_req_list(val, path))]


def _nullable(check: Callable[[Any, str], Any]) -> Callable[[Any, str], Any]:
    return lambda val, path: None if val is None else check(val, path)


def _one_of(*allowed: str) -> Callable[[Any, str], Any]:
    return lambda val, path: _req_enum(val, frozenset(allowed), path)


def _is_true(val: Any, path: str) -> None:
    if val is not True:
        _fail(path, f"expected true, got {val!r}")


def _count(val: Any, path: str) -> int:
    return _req_int(val, path, min_val=0)


def _text(val: Any, path: str) -> str:
    return _req_str(val, path, non_empty=True)


def _check_listed_total(rows: list[dict[str, Any]], size: int | None, total: int | None, key: str, path: str) -> None:
    """Compare a list that may be cut to the first rows with the size and total of all rows."""
    listed = sum(row[key] for row in rows)
    if (size is None) != (total is None) or len(rows) > (size or 0) or listed > (total or 0):
        _fail(path, "listed rows do not match the summary")
    if len(rows) == size and listed != total:
        _fail(path, f"rows sum to {listed}, but the summary reports {total}")


def _check_ctr(row: dict[str, Any], path: str) -> None:
    clicks, impressions = row["clicks"], row["impressions"]
    expected = round(100.0 * clicks / impressions, 2) if clicks is not None and impressions else None
    if row["ctr_pct"] != expected:
        _fail(f"{path}.ctr_pct", f"expected {expected!r}, got {row['ctr_pct']!r}")


_BING_GROUP_ROW = {"label": _text, "queries": _count, "citations": _count}
_BING_SUMMARY = {
    **dict.fromkeys(("grounding_queries", "query_citations", "cited_pages", "page_citations"), _nullable(_count)),
    **dict.fromkeys(("days", "daily_citations", "topics"), _nullable(_count)),
    "average_cited_pages": _nullable(lambda val, path: _req_num(val, path, min_val=0)),
}
_BING_AI = {
    "ok": _is_true,
    "schema": _one_of("geo-seo-kit.bing-ai.v1"),
    "source": _one_of("bing_webmaster_tools_ai_performance_csv_offline"),
    "summary": lambda val, path: _closed(val, path, _BING_SUMMARY),
    "queries": lambda val, path: _closed_rows(val, path, {
        "query": _text, "citations": _count, "intent": _nullable(_text), "topic": _nullable(_text),
        "citation_share_pct": _nullable(lambda v, p: _req_num(v, p, min_val=0, max_val=100)),
    }),
    "pages": lambda val, path: _closed_rows(val, path, {"page": _text, "citations": _count}),
    "daily": lambda val, path: _closed_rows(val, path, {
        "date": _req_iso_date, "citations": _count, "cited_pages": _nullable(_count),
    }),
    "intents": lambda val, path: _closed_rows(val, path, _BING_GROUP_ROW),
    "query_topics": lambda val, path: _closed_rows(val, path, _BING_GROUP_ROW),
    "topic_portfolio": lambda val, path: _closed_rows(val, path, {
        "topic": _text, **dict.fromkeys(("topic_size", "sites_cited", "queries"), _nullable(_text)),
    }),
    "columns": lambda val, path: _closed_rows(val, path, {
        "dataset": _one_of("queries", "pages", "citations", "topics"), "field": _text, "header": _text,
    }),
    "warnings": _req_list_of_strs,
    "notes": _req_list_of_strs,
}


def _validate_bing_ai(payload: Any) -> None:
    path = "bing-ai"
    obj = _closed(payload, path, _BING_AI)
    summary, daily = obj["summary"], obj["daily"]
    for key, size, total in (("queries", "grounding_queries", "query_citations"), ("pages", "cited_pages", "page_citations"),
                             ("daily", "days", "daily_citations")):
        _check_listed_total(obj[key], summary[size], summary[total], "citations", f"{path}.{key}")
    if len(daily) != (summary["days"] or 0):
        _fail(f"{path}.daily", "every day must be listed")
    dates = [row["date"] for row in daily]
    if dates != sorted(set(dates)):
        _fail(f"{path}.daily", "dates must be unique and ascending")
    pages = [row["cited_pages"] for row in daily if row["cited_pages"] is not None]
    if summary["average_cited_pages"] != (round(sum(pages) / len(pages), 2) if pages else None):
        _fail(f"{path}.summary.average_cited_pages", "does not match the daily rows")
    if len(obj["topic_portfolio"]) > (summary["topics"] or 0):
        _fail(f"{path}.topic_portfolio", "lists more topics than the summary")
    for key in ("intents", "query_topics"):
        for idx, group in enumerate(obj[key]):
            if group["queries"] > (summary["grounding_queries"] or 0) or group["citations"] > (summary["query_citations"] or 0):
                _fail(f"{path}.{key}[{idx}]", "exceeds the summary")


_GENAI_STATUS_ACTIONS = {
    "cited_unclicked": "improve_brand_and_snippet",
    "uncited": "review_grounding_and_content",
    "cited_clicks_unknown": "supply_click_data",
    "cited_clicked": "keep_and_monitor",
}
_GENAI_RANGES = ("0-20%", "20-40%", "40-60%", "60-80%", "80-100%", "not shown")
_GENAI_METRICS = {
    "clicks": _nullable(_count),
    "impressions": _count,
    "ctr_pct": _nullable(lambda val, path: _req_num(val, path, min_val=0)),
}
_GENAI_DATASET = {
    "label": _text,
    "property": _nullable(_text),
    "property_type": _nullable(_one_of("url_prefix", "domain", "platform")),
    "platform": _nullable(_one_of("youtube", "instagram", "tiktok", "x")),
    "handle": _nullable(_req_str),
    "search_type": _one_of("web", "webMultimodal", "discover"),
    "dimensions": _req_list_of_strs,
    "start_date": _nullable(_req_iso_date),
    "end_date": _nullable(_req_iso_date),
    "rows": _count,
    **_GENAI_METRICS,
    "top": lambda val, path: _closed_rows(val, path, {"keys": _req_list_of_strs, **_GENAI_METRICS}),
}
_GENAI_QUERY_GROUPS = {
    "total": _count,
    "ranges": lambda val, path: _closed_rows(val, path, {
        "range": _one_of(*_GENAI_RANGES), "groups": _count, "impressions": _count,
    }),
    "groups": lambda val, path: _closed_rows(val, path, {
        "group": _text, "impressions": _count, "impression_share_range": _nullable(_one_of(*_GENAI_RANGES[:-1])),
    }),
}
_GENAI_GAP = {
    "ran": _req_bool,
    "citation_sources": lambda val, path: [
        _one_of("bing_ai_citations", "gsc_generative_ai_impressions")(item, f"{path}[{idx}]")
        for idx, item in enumerate(_req_list(val, path))
    ],
    "max_clicks": _count,
    "summary": lambda val, path: _closed(val, path, dict.fromkeys(_GENAI_STATUS_ACTIONS, _count)),
    "pages": lambda val, path: _closed_rows(val, path, {
        "page": _text, "status": _one_of(*_GENAI_STATUS_ACTIONS), "action": _one_of(*_GENAI_STATUS_ACTIONS.values()),
        **dict.fromkeys(
            ("bing_citations", "ai_impressions", "ai_clicks", "organic_clicks", "organic_impressions"), _nullable(_count)
        ),
    }),
}
_GSC_GENAI = {
    "ok": _is_true,
    "schema": _one_of("geo-seo-kit.gsc-genai.v1"),
    "source": _one_of("google_search_console_generative_ai_offline"),
    "datasets": lambda val, path: _closed_rows(val, path, _GENAI_DATASET),
    "query_groups": _nullable(lambda val, path: _closed(val, path, _GENAI_QUERY_GROUPS)),
    "branded": lambda val, path: _closed_rows(val, path, {
        "source": _text, "classification": _one_of("BRANDED", "NON_BRANDED"), **_GENAI_METRICS,
        "impressions": _nullable(_count),
    }),
    "gap": lambda val, path: _closed(val, path, _GENAI_GAP),
    "warnings": _req_list_of_strs,
    "notes": _req_list_of_strs,
}


def _validate_genai_dataset(data: dict[str, Any], path: str) -> None:
    dimensions, rows = data["dimensions"], data["top"]
    if not dimensions or len(set(dimensions)) != len(dimensions) or not set(dimensions) <= {"page", "country", "device", "date"}:
        _fail(f"{path}.dimensions", f"unsupported dimensions {dimensions!r}")
    if (data["property"] is None) != (data["property_type"] is None):
        _fail(f"{path}.property_type", "must be present exactly when the property is known")
    start, end = data["start_date"], data["end_date"]
    if (start is None) != (end is None) or (start is not None and not "2026-05-18" <= start <= end):
        _fail(f"{path}.start_date", f"invalid date range {start!r} to {end!r}")
    _check_ctr(data, path)
    for idx, row in enumerate(rows):
        if len(row["keys"]) != len(dimensions):
            _fail(f"{path}.top[{idx}].keys", "expected one value per dimension")
        _check_ctr(row, f"{path}.top[{idx}]")
    _check_listed_total(rows, data["rows"], data["impressions"], "impressions", f"{path}.top")
    if data["clicks"] is not None:
        if any(row["clicks"] is None for row in rows):
            _fail(f"{path}.top", "clicks are missing from a row")
        _check_listed_total(rows, data["rows"], data["clicks"], "clicks", f"{path}.top")


def _validate_genai_query_groups(data: dict[str, Any], path: str) -> None:
    ranges, groups = data["ranges"], data["groups"]
    if [row["range"] for row in ranges] != list(_GENAI_RANGES):
        _fail(f"{path}.ranges", "expected every published range once, in order")
    if sum(row["groups"] for row in ranges) != data["total"]:
        _fail(f"{path}.total", "does not match the ranges")
    _check_listed_total(groups, data["total"], sum(row["impressions"] for row in ranges), "impressions", f"{path}.groups")


def _genai_page_status(row: dict[str, Any], max_clicks: int) -> str:
    if not (row["bing_citations"] or row["ai_impressions"]):
        return "uncited"
    if row["organic_clicks"] is None:
        return "cited_clicks_unknown"
    return "cited_unclicked" if row["organic_clicks"] <= max_clicks else "cited_clicked"


def _validate_genai_gap(gap: dict[str, Any], path: str) -> None:
    pages, summary = gap["pages"], gap["summary"]
    if not gap["ran"] and (pages or any(summary.values())):
        _fail(path, "results are present although the join did not run")
    if gap["ran"] and not gap["citation_sources"]:
        _fail(f"{path}.citation_sources", "the join needs at least one citation source")
    if len({row["page"] for row in pages}) != len(pages):
        _fail(f"{path}.pages", "a page is listed more than once")
    listed = dict.fromkeys(summary, 0)
    for idx, row in enumerate(pages):
        expected = _genai_page_status(row, gap["max_clicks"])
        if row["status"] != expected or row["action"] != _GENAI_STATUS_ACTIONS[expected]:
            _fail(f"{path}.pages[{idx}].status", f"expected {expected!r} from the counts")
        listed[expected] += 1
    if not pages and any(summary.values()):
        _fail(f"{path}.summary", "counts pages, but no page is listed")
    # One row limit applies to every status, so the longest list shows the limit that was used.
    limit = max(listed.values())
    for status, count in summary.items():
        if listed[status] != min(count, limit):
            _fail(f"{path}.summary.{status}", f"{count} does not match the {listed[status]} listed pages")


def _validate_gsc_genai(payload: Any) -> None:
    path = "gsc-genai"
    obj = _closed(payload, path, _GSC_GENAI)
    if not obj["datasets"]:
        _fail(f"{path}.datasets", "at least one dataset is required")
    for idx, data in enumerate(obj["datasets"]):
        _validate_genai_dataset(data, f"{path}.datasets[{idx}]")
    if obj["query_groups"] is not None:
        _validate_genai_query_groups(obj["query_groups"], f"{path}.query_groups")
    for idx, row in enumerate(obj["branded"]):
        _check_ctr(row, f"{path}.branded[{idx}]")
    _validate_genai_gap(obj["gap"], f"{path}.gap")


_VALIDATORS = {
    "history": _validate_history,
    "scoreboard": _validate_scoreboard,
    "semantic-audit": _validate_semantic_audit,
    "bot-logs": _validate_bot_logs,
    "watch": _validate_watch,
    "attribution": _validate_attribution,
    "prioritize": _validate_prioritize,
    "ctr-audit": _validate_ctr_audit,
    "cro-audit": _validate_cro_audit,
    "cohort-retention": _validate_cohort_retention,
    "content-decay": _validate_content_decay,
    "bing-ai": _validate_bing_ai,
    "gsc-genai": _validate_gsc_genai,
    "ctr-curve.v1": _validate_ctr_curve,
    "serp-font-widths.v1": _validate_serp_font_widths,
    "crawl-status.v1": _validate_crawl_status,
    "cohort-history.v1": _validate_cohort_history,
    "gsc-page-archive.v1": _validate_gsc_page_archive,
    "passage-telemetry.v1": _validate_passage_telemetry,
}


def resolve_canonical_family(family: str) -> str:
    """Resolve a family name or schema ID to its canonical validator key."""
    if not isinstance(family, str) or not family.strip():
        raise ContractValidationError(f"Artifact family must be a non-empty string, got {family!r}")
    key = family.strip()
    if key in _VALIDATORS:
        return key
    if key in FAMILY_ALIASES:
        return FAMILY_ALIASES[key]
    raise ContractValidationError(
        f"Unknown artifact family/schema {family!r}; supported: {list(SUPPORTED_ARTIFACTS)}"
    )


def validate_artifact(family: str, payload: Any) -> None:
    """Recursively validate `payload` against the hand-authored v0.6.0 schema for `family`.

    Raises `ContractValidationError` on any missing required key, unexpected key, wrong
    scalar/container type (including `bool` passed for `int`/`float` or non-finite numbers),
    out-of-range value, invalid cross-field state, or corrupt nested list item (`[*]`).
    """
    canonical = resolve_canonical_family(family)
    _VALIDATORS[canonical](payload)
