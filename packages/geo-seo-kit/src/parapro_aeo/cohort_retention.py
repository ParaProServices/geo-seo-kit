"""Conversion, ARPU and right-censored retention for anonymized user cohorts."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any
import unicodedata

from .common import (
    DEFAULT_DEADLINE_S,
    MIN_DEADLINE_S,
    MAX_DEADLINE_S,
    ConcurrentModificationError,
    DeadlineBudget,
    DeadlineExceededError,
    LockAcquisitionError,
    decode_json,
    distinct,
    locked_atomic_json_update,
    pretty,
    read_text,
    validate_no_linked_ancestors,
)
from .contract_validator import validate_artifact


__all__ = [
    "COHORT_RETENTION_SCHEMA",
    "MCP_ANALYZE_COHORT_RETENTION_INPUT_SCHEMA",
    "compute_cohort_metrics",
    "analyze_cohort_retention_mcp",
    "configure",
    "run",
]

COHORT_RETENTION_SCHEMA = "geo-seo-kit.cohort-retention.v1"
COHORT_SIDECAR_SCHEMA = "geo-seo-kit.cohort-history.v1"
COHORT_SIDECAR_VERSION = 1
_MAX_SAFE_USD = 1e12

ENGINE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("chatgpt", ("chatgpt", "chat gpt", "openai", "oai-searchbot", "chatgpt-user", "gptbot")),
    ("perplexity", ("perplexity", "perplexitybot", "perplexity-user", "sonar")),
    ("claude", ("claude", "anthropic", "claudebot", "claude-searchbot", "claude-user", "claude-code")),
    (
        "google_ai_uk",
        ("google_ai_uk", "google-ai-uk", "google ai (uk)", "google ai uk", "google uk ai"),
    ),
    (
        "gemini",
        (
            "gemini",
            "notebooklm",
            "google-extended",
            "ai_overview",
            "ai overviews",
            "ai overview",
            "ai mode",
            "google_ai",
            "google ai",
            "bard",
        ),
    ),
    ("grok", ("grok", "xai", "grokagent", "xai-bot", "x.ai")),
    ("copilot", ("copilot", "bing_ai", "bing ai")),
    ("meta_ai", ("meta_ai", "meta-ai", "meta ai", "meta.ai")),
    ("deepseek", ("deepseek", "deepseekbot")),
    # Non-AI comparison cohorts (so operators can benchmark AI vs organic/direct retention & ARPU)
    ("organic_search", ("organic_search", "organic", "google_organic", "bing_organic", "seo")),
    ("direct", ("direct", "(direct)", "none")),
    ("paid_search", ("paid_search", "cpc", "ppc", "sem")),
    ("referral", ("referral",)),
    ("other", ("other", "unknown")),
)

AI_ENGINES = frozenset(
    {"chatgpt", "perplexity", "claude", "google_ai_uk", "gemini", "grok", "copilot", "meta_ai", "deepseek"}
)

# Forbidden PII field names (fail-closed)
FORBIDDEN_PII_FIELDS = frozenset(
    {
        "email",
        "user_email",
        "email_address",
        "phone",
        "phone_number",
        "mobile",
        "telephone",
        "ssn",
        "social_security",
        "full_name",
        "first_name",
        "last_name",
        "name",
        "ip",
        "ip_address",
        "client_ip",
        "remote_addr",
        "address",
        "street_address",
        "dob",
        "date_of_birth",
    }
)

ALLOWED_COHORT_EVENT_FIELDS = frozenset(
    {
        "user_id_hash",
        "engine",
        "first_touch_ts",
        "signup_ts",
        "paid_ts",
        "revenue_usd",
        "last_active_ts",
    }
)

# Invisible/format characters + PII detection patterns
_INVISIBLE_RE = re.compile(
    r"[\u00AD\u034F\u061C\u115F\u1160\u17B4\u17B5\u180E\u200B-\u200F\u202A-\u202E\u2060-\u206F\uFEFF\uFFA0]"
)
_UNICODE_DASH_RE = re.compile(r"[\u2010-\u2015\u2212\uFE58\uFE63\uFF0D]")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SSN_RE = re.compile(r"(?<!\d)\d{3}[-.\s]+\d{2}[-.\s]+\d{4}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[-.\s]*)?\(?\d{3}\)?[-.\s]*\d{3}[-.\s]*\d{4}(?!\d)")

# Strict opaque-ID shapes:
# 1. Pure hex digest: 16..128 hex chars (must include >=1 [a-fA-F]; rejects all-decimal phone/SSN strings)
_USER_HASH_PURE_HEX_RE = re.compile(r"^[a-fA-F0-9]{16,128}$")
# 2. Prefixed pure hex digest: allowed prefix (case-insensitive, canonicalized to lowercase) + [_:-] + 12..128 hex chars (must include >=1 [a-fA-F])
_USER_HASH_PREFIXED_HEX_RE = re.compile(
    r"^(?i:sha256|sha512|blake2b|hmac|hash|u|usr|uid|anon)[_:-]([a-fA-F0-9]{12,128})$"
)
# 3. Canonical RFC 4122 / 9562 UUID: 8-4-[1-8]xxx-[89abAB]xxx-12 hex
_USER_HASH_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)
_HEX_LETTER_RE = re.compile(r"[a-fA-F]")
_LONG_DIGIT_RUN_RE = re.compile(r"\d{7,}")
_ISO_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_ISO_TIMESTAMP_RE = re.compile(
    r"\A([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]{1,9})?(Z|([+-])([0-9]{2}):([0-9]{2}))\Z"
)


def _bounded_pct(numerator: int, denominator: int, label: str) -> float | None:
    """Compute percentage with strict invariant assertion: 0 <= numerator <= denominator and 0.0 <= pct <= 100.0."""
    if denominator < 0:
        raise AssertionError(f"Negative denominator for {label}: {denominator}")
    if denominator == 0:
        return None
    if numerator < 0 or numerator > denominator:
        raise AssertionError(
            f"Percentage invariant violated for {label}: numerator={numerator} outside [0, {denominator}]"
        )
    pct = round(100.0 * numerator / denominator, 2)
    if not (0.0 <= pct <= 100.0):
        raise AssertionError(f"Percentage invariant violated for {label}: {pct} not in [0.0, 100.0]")
    return pct


def normalize_engine(raw: Any, label: str = "engine") -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty string")
    _reject_pii_text(raw, label)
    val = raw.strip().casefold()
    for canonical, aliases in ENGINE_ALIASES:
        if val == canonical or val in aliases:
            return canonical
    raise ValueError(
        f"{label} is not a recognized canonical engine or baseline cohort "
        f"(allowed: {', '.join(c for c, _ in ENGINE_ALIASES)})"
    )


def _reject_pii_text(value: str, label: str) -> None:
    norm = _UNICODE_DASH_RE.sub("-", _INVISIBLE_RE.sub("", unicodedata.normalize("NFKC", value)))
    if _EMAIL_RE.search(norm):
        raise ValueError(f"PII rejected in {label}: raw email address detected")
    if _SSN_RE.search(norm):
        raise ValueError(f"PII rejected in {label}: SSN-like pattern detected")
    if _PHONE_RE.search(norm):
        raise ValueError(f"PII rejected in {label}: phone-number-like pattern detected")


def _parse_utc_ts(raw: Any, label: str) -> datetime:
    """Parse a strict ISO-8601 date (`YYYY-MM-DD`) or bounded UTC/offset timestamp into UTC `datetime`."""
    if type(raw) is not str or not raw.strip():
        raise ValueError(f"{label} must be an ISO-8601 date or UTC timestamp string")
    if raw != raw.strip():
        raise ValueError(f"{label} must not contain leading or trailing whitespace")
    text = raw
    if _ISO_DATE_RE.fullmatch(text):
        try:
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{label} is not a valid calendar ISO-8601 date") from exc
    match = _ISO_TIMESTAMP_RE.fullmatch(text)
    if not match:
        raise ValueError(f"{label} must be a strict ISO-8601 UTC/offset timestamp (YYYY-MM-DDTHH:MM:SSZ)")
    date_part, hh_s, mm_s, ss_s, tz_part, _tz_sign, tz_hh_s, tz_mm_s = match.groups()
    hh, mm, ss = int(hh_s), int(mm_s), int(ss_s)
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        raise ValueError(f"{label} has out-of-range time component")
    if tz_part != "Z":
        tz_hh, tz_mm = int(tz_hh_s), int(tz_mm_s)
        if not (0 <= tz_hh <= 23 and 0 <= tz_mm <= 59):
            raise ValueError(f"{label} has invalid timezone offset component")
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        date.fromisoformat(date_part)
        parsed = datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            raise ValueError(f"{label} must include timezone (e.g. 'Z' or '+00:00')")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{label} is not a valid ISO-8601 UTC/offset timestamp") from exc


def _parse_reference_cutoff(raw: Any, label: str = "reference_date") -> tuple[datetime, datetime, str]:
    """Parse reference_date into (display_ts, ref_exclusive, cutoff_mode).

    Date-only `YYYY-MM-DD` maps to exclusive next-day UTC (`YYYY-MM-DDT00:00:00Z + 1 day`),
    so `2026-12-15T23:59:59.500Z` IS included (`ts < 2026-12-16T00:00:00Z`) and
    `2026-12-16T00:00:00Z` is excluded.
    Explicit UTC/offset timestamps map to inclusive `ts <= parsed_ts` via `ref_exclusive = parsed_ts + 1us`.
    """
    if type(raw) is not str or not raw.strip():
        raise ValueError(f"{label} must be an ISO-8601 date (YYYY-MM-DD) or UTC timestamp string")
    if raw != raw.strip():
        raise ValueError(f"{label} must not contain leading or trailing whitespace")
    text = raw
    if _ISO_DATE_RE.fullmatch(text):
        try:
            d = date.fromisoformat(text)
            ref_exclusive = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=timezone.utc) + timedelta(days=1)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{label} is not a valid calendar ISO-8601 date") from exc
        return ref_exclusive, ref_exclusive, "exclusive_next_day_utc"
    parsed = _parse_utc_ts(text, label)
    try:
        ref_exclusive = parsed + timedelta(microseconds=1)
    except OverflowError as exc:
        raise ValueError(f"{label} exceeds representable UTC timestamp range") from exc
    return parsed, ref_exclusive, "inclusive_timestamp_lt_plus_1us"


def validate_opaque_user_id(raw: Any, *, event_index: int | None = None) -> str:
    """Canonicalize opaque digests and UUIDs without exposing rejected values."""

    def _fail() -> None:
        loc = f" at event index {event_index}" if event_index is not None else ""
        raise ValueError(
            f"Invalid user_id_hash{loc}: failed opaque-ID validation "
            "(must be an opaque hex digest or canonical RFC 4122 UUID without email, readable names, or raw phone/SSN)"
        )

    if not isinstance(raw, str) or not raw.isascii() or len(raw) > 140:
        _fail()
    val = raw

    # 1. Canonical RFC 4122/9562 UUID (valid version [1-8] and variant [89abAB]) -> lowercase canonical identity
    if _USER_HASH_UUID_RE.fullmatch(val):
        return val.lower()

    # 2. Pure hex digest (16..128 hex chars, >=1 [a-fA-F]; rejects all-decimal strings) -> lowercase canonical identity
    if _USER_HASH_PURE_HEX_RE.fullmatch(val):
        if not _HEX_LETTER_RE.search(val):
            _fail()
        return val.lower()

    # 3. Prefixed pure hex digest (12..128 hex chars, >=1 [a-fA-F]; reject >=7-digit runs on short <32-char payloads)
    #    -> lowercase canonical identity
    m_pref = _USER_HASH_PREFIXED_HEX_RE.fullmatch(val)
    if m_pref is not None:
        body = m_pref.group(1)
        if not _HEX_LETTER_RE.search(body):
            _fail()
        if len(body) < 32 and _LONG_DIGIT_RUN_RE.search(body):
            _fail()
        return val.lower()

    _fail()
    raise AssertionError("unreachable")  # pragma: no cover


def _validate_revenue(raw: Any, label: str) -> float:
    if raw is None:
        return 0.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{label} must be a finite non-negative number")
    if not 0 <= raw <= _MAX_SAFE_USD:
        raise ValueError(f"{label} must be finite and in [0, {_MAX_SAFE_USD}]")
    return round(float(raw), 2)


def load_cohort_events(path: Path) -> list[dict[str, Any]]:
    """Load user-level cohort events from .json (list or {events/users: [...]}) or .jsonl."""
    text = read_text(validate_no_linked_ancestors(path, role="input"))
    if path.suffix.casefold() == ".jsonl":
        rows: list[dict[str, Any]] = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            item = decode_json(stripped, f"{path}:{lineno}")
            if not isinstance(item, dict):
                raise ValueError(f"{path}:{lineno} must be a JSON object")
            rows.append(item)
        return rows
    payload = decode_json(text, path)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("events", "users", "rows"):
            if isinstance(payload.get(key), list):
                return payload[key]
    raise ValueError(f"{path}: expected JSON array or object containing 'events'/'users'/'rows' list")


def validate_cohort_events(
    events: list[dict[str, Any]],
    *,
    budget: DeadlineBudget | None = None,
) -> list[dict[str, Any]]:
    """Validate user-level cohort records with strict PII rejection, duplicate rejection, and temporal invariants."""
    if budget is not None:
        budget.check("validate_cohort_events")
    if not isinstance(events, list) or not events:
        raise ValueError("events must be a non-empty list of user cohort objects")

    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(events):
        if budget is not None and (idx & 63) == 0:
            budget.check("validate_cohort_events")
        lbl = f"events[{idx}]"
        if not isinstance(row, dict):
            raise ValueError(f"{lbl} must be an object")

        # 1. Fail-closed PII field rejection before anything else
        for k in row:
            k_low = str(k).strip().casefold()
            if k_low in FORBIDDEN_PII_FIELDS:
                raise ValueError(f"PII rejected in {lbl}: forbidden field {k!r}")
        if not ALLOWED_COHORT_EVENT_FIELDS.issuperset(row):
            raise ValueError(f"{lbl} has unexpected fields")

        # 2. Validate & canonicalize user_id_hash FIRST (lowercase canonical UUID/hex identity)
        #    with strict opaque-ID gate and ZERO value disclosure
        uid = validate_opaque_user_id(row.get("user_id_hash"), event_index=idx)
        if uid in seen_ids:
            raise ValueError(f"Duplicate user_id_hash at event index {idx}")
        seen_ids.add(uid)

        # 3. Scan all other string values for raw email/phone/SSN patterns
        for k, v in row.items():
            if k != "user_id_hash" and isinstance(v, str):
                if len(v) > 64:
                    raise ValueError(f"{lbl}.{k} exceeds 64 characters")
                _reject_pii_text(v, f"{lbl}.{k}")

        engine = normalize_engine(row.get("engine"), f"{lbl}.engine")
        first_touch = _parse_utc_ts(row.get("first_touch_ts"), f"{lbl}.first_touch_ts")
        signup = (
            _parse_utc_ts(row["signup_ts"], f"{lbl}.signup_ts") if row.get("signup_ts") is not None else None
        )
        paid = _parse_utc_ts(row["paid_ts"], f"{lbl}.paid_ts") if row.get("paid_ts") is not None else None
        last_active = (
            _parse_utc_ts(row["last_active_ts"], f"{lbl}.last_active_ts")
            if row.get("last_active_ts") is not None
            else None
        )
        revenue = _validate_revenue(row.get("revenue_usd"), f"{lbl}.revenue_usd")

        # 4. Temporal & revenue consistency invariants
        if signup is not None and signup < first_touch:
            raise ValueError(f"{lbl}.signup_ts cannot precede first_touch_ts")
        if paid is not None and paid < first_touch:
            raise ValueError(f"{lbl}.paid_ts cannot precede first_touch_ts")
        if paid is not None and signup is not None and paid < signup:
            raise ValueError(f"{lbl}.paid_ts cannot precede signup_ts")
        if last_active is not None and last_active < first_touch:
            raise ValueError(f"{lbl}.last_active_ts cannot precede first_touch_ts")
        if revenue > 0.0 and paid is None:
            raise ValueError(f"{lbl}.revenue_usd > 0 requires paid_ts")

        cleaned.append(
            {
                "user_id_hash": uid,
                "engine": engine,
                "first_touch_ts": first_touch,
                "signup_ts": signup,
                "paid_ts": paid,
                "revenue_usd": revenue,
                "last_active_ts": last_active,
            }
        )
    return cleaned


def compute_cohort_metrics(
    events: list[dict[str, Any]],
    *,
    reference_date: str,
    budget: DeadlineBudget | None = None,
) -> dict[str, Any]:
    """Measure conversions and observed retention as of an exclusive UTC cutoff.

    Eligibility requires the entire D7 or D30 interval to have elapsed. A
    post-cutoff last activity remains in the denominator without contributing
    to the retained count. Direct payments are separate from signup conversions.
    """
    if budget is not None:
        budget.check("compute_cohort_metrics")
    validated = validate_cohort_events(events, budget=budget)
    ref_display, ref_exclusive, cutoff_mode = _parse_reference_cutoff(reference_date, "reference_date")
    try:
        d7_cutoff = ref_exclusive - timedelta(days=7)
        d30_cutoff = ref_exclusive - timedelta(days=30)
    except OverflowError as exc:
        raise ValueError("reference_date is too early to compute D7/D30 retention cutoffs") from exc

    by_engine_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    future_excluded = 0
    for idx, row in enumerate(validated):
        if budget is not None and (idx & 63) == 0:
            budget.check("compute_cohort_metrics")
        if row["first_touch_ts"] >= ref_exclusive:
            future_excluded += 1
            continue
        by_engine_rows[row["engine"]].append(row)

    def _agg(rows: list[dict[str, Any]], scope_label: str) -> dict[str, Any]:
        users_acquired = len(rows)
        signups = 0
        paid_users = 0
        paid_from_signups = 0
        direct_paid_users = 0
        post_ref_signups_excluded = 0
        post_ref_paid_excluded = 0
        post_ref_activity_excluded = 0
        post_ref_rev_excluded = 0.0
        total_rev = 0.0
        d7_eligible = 0
        d7_retained = 0
        d7_censored = 0
        d30_eligible = 0
        d30_retained = 0
        d30_censored = 0

        for idx, r in enumerate(rows):
            if budget is not None and (idx & 63) == 0:
                budget.check(f"compute_cohort_metrics:{scope_label}")
            ft = r["first_touch_ts"]
            su = r["signup_ts"]
            pd = r["paid_ts"]
            la = r["last_active_ts"]

            is_signup = su is not None and su < ref_exclusive
            is_paid = pd is not None and pd < ref_exclusive

            if su is not None and su >= ref_exclusive:
                post_ref_signups_excluded += 1
            if pd is not None and pd >= ref_exclusive:
                post_ref_paid_excluded += 1
                post_ref_rev_excluded += r["revenue_usd"]

            if is_signup:
                signups += 1
            if is_paid:
                paid_users += 1
                total_rev += r["revenue_usd"]
                if is_signup:
                    paid_from_signups += 1
                else:
                    direct_paid_users += 1

            # Strictly as-of reference_date: users active only after reference_date remain in the
            # eligible denominator as NOT retained as of reference_date (no timestamp substitution).
            if la is not None and la >= ref_exclusive:
                post_ref_activity_excluded += 1
                observed_la_as_of: datetime | None = None
            else:
                observed_la_as_of = la

            if ft < d7_cutoff:
                d7_eligible += 1
                if (
                    observed_la_as_of is not None
                    and (ft + timedelta(days=7)) <= observed_la_as_of < ref_exclusive
                ):
                    d7_retained += 1
            else:
                d7_censored += 1

            if ft < d30_cutoff:
                d30_eligible += 1
                if (
                    observed_la_as_of is not None
                    and (ft + timedelta(days=30)) <= observed_la_as_of < ref_exclusive
                ):
                    d30_retained += 1
            else:
                d30_censored += 1

        if paid_from_signups + direct_paid_users != paid_users:
            raise AssertionError(
                f"Funnel partition invariant failed for {scope_label}: "
                f"{paid_from_signups} + {direct_paid_users} != {paid_users}"
            )
        if paid_from_signups > signups:
            raise AssertionError(
                f"Signup funnel invariant failed for {scope_label}: "
                f"paid_from_signups={paid_from_signups} > signups={signups}"
            )

        total_rev = round(total_rev, 2)
        post_ref_rev_excluded = round(post_ref_rev_excluded, 2)

        visit_to_signup = _bounded_pct(signups, users_acquired, f"{scope_label}.visit_to_signup_pct")
        conv_rate = _bounded_pct(paid_users, users_acquired, f"{scope_label}.conversion_rate_pct")
        signup_to_paid = _bounded_pct(paid_from_signups, signups, f"{scope_label}.signup_to_paid_pct")
        arpu = round(total_rev / users_acquired, 2) if users_acquired > 0 else None
        arppu = round(total_rev / paid_users, 2) if paid_users > 0 else None
        d7_ret = _bounded_pct(d7_retained, d7_eligible, f"{scope_label}.d7_retention_pct")
        d30_ret = _bounded_pct(d30_retained, d30_eligible, f"{scope_label}.d30_retention_pct")

        return {
            "currency": "USD",
            "users": users_acquired,
            "users_acquired": users_acquired,
            "signups": signups,
            "paid_users": paid_users,
            "paid_from_signups": paid_from_signups,
            "direct_paid_users": direct_paid_users,
            "post_reference_signups_excluded": post_ref_signups_excluded,
            "post_reference_paid_excluded": post_ref_paid_excluded,
            "post_reference_activity_excluded": post_ref_activity_excluded,
            "post_reference_revenue_excluded_usd": post_ref_rev_excluded,
            "total_revenue_usd": total_rev,
            "visit_to_signup_pct": visit_to_signup,
            "conversion_rate_pct": conv_rate,
            "signup_to_paid_pct": signup_to_paid,
            "arpu_usd": arpu,
            "arppu_usd": arppu,
            "d7_eligible_users": d7_eligible,
            "d7_retained_users": d7_retained,
            "d7_right_censored_excluded": d7_censored,
            "d7_retention_pct": d7_ret,
            "d30_eligible_users": d30_eligible,
            "d30_retained_users": d30_retained,
            "d30_right_censored_excluded": d30_censored,
            "d30_retention_pct": d30_ret,
        }

    engines_detail = {eng: _agg(by_engine_rows[eng], f"engines.{eng}") for eng in sorted(by_engine_rows)}
    all_included = [r for rows in by_engine_rows.values() for r in rows]
    ai_included = [r for eng, rows in by_engine_rows.items() if eng in AI_ENGINES for r in rows]
    overall = _agg(all_included, "overall")
    ai_combined = _agg(ai_included, "ai_engines_combined")

    if budget is not None:
        budget.check("compute_cohort_metrics")

    warnings: list[str] = []
    if overall["post_reference_activity_excluded"] > 0:
        warnings.append(
            f"{overall['post_reference_activity_excluded']} user(s) had last_active_ts >= "
            f"{ref_exclusive.isoformat().replace('+00:00', 'Z')}: their post-reference activity was ignored "
            "and they remain in the eligible denominator as not retained as of reference_date "
            "(strict as-of causality: d7/d30 retention requires observed last_active_ts within "
            "[first_touch_ts + Nd, ref_exclusive))."
        )

    report = {
        "ok": True,
        "schema": COHORT_RETENTION_SCHEMA,
        "currency": "USD",
        "reference_ts_utc": ref_display.isoformat().replace("+00:00", "Z"),
        "reference_exclusive_utc": ref_exclusive.isoformat().replace("+00:00", "Z"),
        "cutoff_semantics": cutoff_mode,
        "d7_cutoff_utc": d7_cutoff.isoformat().replace("+00:00", "Z"),
        "d30_cutoff_utc": d30_cutoff.isoformat().replace("+00:00", "Z"),
        "total_input_users": len(validated),
        "included_users": len(all_included),
        "future_first_touch_excluded": future_excluded,
        "post_reference_signups_excluded": overall["post_reference_signups_excluded"],
        "post_reference_paid_excluded": overall["post_reference_paid_excluded"],
        "post_reference_activity_excluded": overall["post_reference_activity_excluded"],
        "post_reference_revenue_excluded_usd": overall["post_reference_revenue_excluded_usd"],
        "warnings": warnings,
        "overall": overall,
        "ai_engines_combined": ai_combined,
        "engines": engines_detail,
        # Flat FR-4 convenience maps keyed by engine
        "conversion_rate_by_engine": {eng: m["conversion_rate_pct"] for eng, m in engines_detail.items()},
        "signup_to_paid_pct_by_engine": {eng: m["signup_to_paid_pct"] for eng, m in engines_detail.items()},
        "direct_paid_users_by_engine": {eng: m["direct_paid_users"] for eng, m in engines_detail.items()},
        "arpu_by_engine": {eng: m["arpu_usd"] for eng, m in engines_detail.items()},
        "d7_retention_by_engine": {eng: m["d7_retention_pct"] for eng, m in engines_detail.items()},
        "d30_retention_by_engine": {eng: m["d30_retention_pct"] for eng, m in engines_detail.items()},
    }
    validate_artifact(COHORT_RETENTION_SCHEMA, report)
    if budget is not None:
        budget.check("compute_cohort_metrics")
    return report


def create_or_update_cohort_sidecar(
    sidecar_path: Path,
    *,
    snapshot_date: str,
    brand: str,
    cohort_report: dict[str, Any],
    visibility_ledger_path: Path | None = None,
    lock_timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Upsert an aggregate history entry by date and case-insensitive brand."""
    if not isinstance(snapshot_date, str) or not _ISO_DATE_RE.fullmatch(snapshot_date):
        raise ValueError("snapshot_date must be YYYY-MM-DD")
    date.fromisoformat(snapshot_date)
    if not isinstance(brand, str) or not brand.strip():
        raise ValueError("brand must be a non-empty string")
    brand = brand.strip()
    validate_no_linked_ancestors(sidecar_path)
    distinct(sidecar_path, visibility_ledger_path)
    validate_artifact(COHORT_RETENTION_SCHEMA, cohort_report)

    def merge(doc):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if doc is None:
            doc = {"version": COHORT_SIDECAR_VERSION, "schema": COHORT_SIDECAR_SCHEMA, "entries": []}
        else:
            validate_artifact(COHORT_SIDECAR_SCHEMA, doc)
        entry = {
            "date": snapshot_date,
            "brand": brand,
            "recorded_at_utc": now,
            "reference_ts_utc": cohort_report["reference_ts_utc"],
            "currency": "USD",
            "overall": cohort_report["overall"],
            "ai_engines_combined": cohort_report["ai_engines_combined"],
            "engine_cohorts": cohort_report["engines"],
        }

        def key(item):
            return item["date"], item["brand"].casefold()

        entries = [item for item in doc["entries"] if key(item) != key(entry)]
        doc["entries"] = sorted([*entries, entry], key=key)
        doc["updated_at_utc"] = now
        validate_artifact(COHORT_SIDECAR_SCHEMA, doc)
        return doc

    return locked_atomic_json_update(sidecar_path, merge, lock_timeout_s=lock_timeout_s)


MCP_COHORT_TOOL_NAME = "aeo_analyze_cohort_retention"
MCP_ANALYZE_COHORT_RETENTION_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "minItems": 1,
            "maxItems": 10_000,
            "items": {
                "type": "object",
                "properties": {
                    "user_id_hash": {"type": "string", "minLength": 14, "maxLength": 140},
                    "engine": {"type": "string", "minLength": 1, "maxLength": 64},
                    "first_touch_ts": {"type": "string", "minLength": 10, "maxLength": 64},
                    "signup_ts": {"type": ["string", "null"], "maxLength": 64},
                    "paid_ts": {"type": ["string", "null"], "maxLength": 64},
                    "revenue_usd": {"type": ["number", "null"], "minimum": 0, "maximum": 1_000_000_000_000},
                    "last_active_ts": {"type": ["string", "null"], "maxLength": 64},
                },
                "required": ["user_id_hash", "engine", "first_touch_ts"],
                "additionalProperties": False,
            },
        },
        "reference_date": {"type": "string", "minLength": 10, "maxLength": 64},
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
    "required": ["events", "reference_date"],
    "additionalProperties": False,
}


def analyze_cohort_retention_mcp(
    *,
    events: list[dict[str, Any]],
    reference_date: str,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict[str, Any]:
    """Run the in-memory cohort analysis under a cooperative deadline."""
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    if not isinstance(events, list) or len(events) > 10_000:
        raise ValueError("events must be a list of at most 10000 user cohort objects")
    return compute_cohort_metrics(events, reference_date=reference_date, budget=budget)


mcp_analyze_cohort_retention = analyze_cohort_retention_mcp


def configure(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="cohort_cmd", required=True)
    parser = commands.add_parser("analyze", help="Measure cohort conversion, ARPU and D7/D30 retention")
    parser.add_argument(
        "--events", required=True, type=Path, help="Path to user cohort events (.json or .jsonl)"
    )
    parser.add_argument(
        "--brand", required=True, type=str, help="Brand display name for cohort sidecar entry"
    )
    parser.add_argument(
        "--reference-date",
        required=True,
        type=str,
        help="As-of reference date (YYYY-MM-DD or UTC ISO-8601 timestamp)",
    )
    parser.add_argument(
        "--sidecar-out",
        required=False,
        default=None,
        type=Path,
        help="Optional distinct path for cohort sidecar output (e.g. cohort-history.json)",
    )
    parser.add_argument(
        "--visibility-ledger",
        required=False,
        default=None,
        type=Path,
        help="Optional path to visibility-history.json for explicit distinct-path collision check",
    )


def run(args: argparse.Namespace) -> int:
    distinct(args.events, args.sidecar_out, args.visibility_ledger)
    try:
        events = load_cohort_events(args.events)
        report = compute_cohort_metrics(events, reference_date=args.reference_date)
        if args.sidecar_out is not None:
            create_or_update_cohort_sidecar(
                args.sidecar_out,
                snapshot_date=args.reference_date[:10],
                brand=args.brand,
                cohort_report=report,
                visibility_ledger_path=args.visibility_ledger,
            )
    except (DeadlineExceededError, LockAcquisitionError, ConcurrentModificationError) as exc:
        raise ValueError(str(exc)) from exc
    print(pretty(report), end="")
    return 0
