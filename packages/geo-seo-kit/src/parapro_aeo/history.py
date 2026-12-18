"""Unified append-only longitudinal visibility history ledger (GSC, Bing AI, bot logs, brand audit, attribution).

Preserves visibility history beyond short vendor retention windows (GSC 16m, Bing ~3m,
ChatGPT Business Hub 28d, server logs hours-30d) using zero runtime dependencies.
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
import io
import json
import math
from pathlib import Path
import re
from typing import Any
import unicodedata
from urllib.parse import urlsplit

from .common import distinct, emit, is_linked, md, pretty, publish, read_json, require

VERSION = 1
SCHEMA_ID = "geo-seo-kit.visibility-history.v1"
MAX_LEDGER_BYTES = 8 * 1024 * 1024
MAX_HISTORY_ENTRIES = 5_000
MAX_BRAND_LEN = 120
_MAX_SAFE_INT = 10**15
_MAX_SAFE_FLOAT = 1e15

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_SOURCE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CSV_FORMULA_CHARS = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")
_CSV_CONTROL_PREFIXES = ("\t", "\r", "\n")

METRIC_KEYS: tuple[str, ...] = (
    "gsc_web_clicks",
    "gsc_web_impressions",
    "gsc_ai_clicks",
    "gsc_ai_impressions",
    "gsc_ai_share_pct",
    "bing_ai_citations",
    "bing_ai_cited_pages",
    "bot_crawler_hits",
    "bot_blocked_hits",
    "bot_blocked_rate_pct",
    "bot_fanout_sessions",
    "bot_multi_page_fanout_sessions",
    "llm_mention_rate_pct",
    "llm_recommendation_rate_pct",
    "llm_first_pick_rate_pct",
    "llm_link_rate_pct",
    "attributed_ai_visits",
    "attributed_ai_conversions",
    "attributed_ai_revenue_usd",
    "self_reported_ai_conversions",
    "self_reported_ai_revenue_usd",
)

_INT_METRICS = frozenset(
    {
        "gsc_web_clicks",
        "gsc_web_impressions",
        "gsc_ai_clicks",
        "gsc_ai_impressions",
        "bing_ai_citations",
        "bing_ai_cited_pages",
        "bot_crawler_hits",
        "bot_blocked_hits",
        "bot_fanout_sessions",
        "bot_multi_page_fanout_sessions",
        "attributed_ai_visits",
        "attributed_ai_conversions",
        "self_reported_ai_conversions",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_iso_date(raw: Any, label: str = "date") -> str:
    require(isinstance(raw, str) and bool(_ISO_DATE_RE.fullmatch(raw.strip())), f"{label} must be YYYY-MM-DD")
    cleaned = raw.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid calendar date: {cleaned!r}") from exc
    return cleaned


def _validate_brand(raw: Any, label: str = "brand") -> str:
    require(isinstance(raw, str) and bool(raw.strip()), f"{label} must be a non-empty string")
    require(not _CONTROL_CHAR_RE.search(raw), f"{label} must not contain control characters")
    cleaned = " ".join(raw.split())
    require(len(cleaned) <= MAX_BRAND_LEN, f"{label} exceeds {MAX_BRAND_LEN} character limit")
    return cleaned


def _validate_nonneg_int(val: Any, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be a non-negative integer")
    if isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            raise ValueError(f"{label} must be a finite integer")
        if val < 0.0:
            raise ValueError(f"{label} must be >= 0")
        if val > _MAX_SAFE_FLOAT:
            raise ValueError(f"{label} must be <= {_MAX_SAFE_INT}")
        try:
            num = int(val)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"{label} must be a finite integer") from exc
    else:
        num = val
    if num < 0:
        raise ValueError(f"{label} must be >= 0")
    if num > _MAX_SAFE_INT:
        raise ValueError(f"{label} must be <= {_MAX_SAFE_INT}")
    return num


def _validate_nonneg_float(val: Any, label: str, *, max_val: float | None = None) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be a finite non-negative number")
    try:
        num = float(val)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite non-negative number") from exc
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{label} must be finite and >= 0")
    if num > _MAX_SAFE_FLOAT:
        raise ValueError(f"{label} must be <= {_MAX_SAFE_FLOAT}")
    if max_val is not None and num > max_val:
        raise ValueError(f"{label} must be <= {max_val}")
    return round(num, 2)


def _first_present(obj: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def _extract_gsc_metrics(payload: Any) -> dict[str, Any]:
    require(isinstance(payload, dict), "gsc JSON must be an object")
    out: dict[str, Any] = {}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    scope = str(payload.get("scope") or summary.get("scope") or "").strip()

    if scope == "generativeAi":
        c_ai = _first_present(summary, "total_clicks_after", "clicks_after", "clicks")
        if c_ai is None:
            c_ai = _first_present(payload, "gsc_ai_clicks", "ai_clicks", "generative_ai_clicks", "total_clicks", "clicks")
        i_ai = _first_present(summary, "total_impressions_after", "impressions_after", "impressions")
        if i_ai is None:
            i_ai = _first_present(
                payload, "gsc_ai_impressions", "ai_impressions", "generative_ai_impressions", "total_impressions", "impressions"
            )
        if c_ai is None and i_ai is None and isinstance(payload.get("rows"), list):
            c_sum = 0
            i_sum = 0
            has_c = False
            has_i = False
            for idx, r in enumerate(payload["rows"]):
                require(isinstance(r, dict), f"gsc.rows[{idx}] must be an object")
                if r.get("clicks") is not None:
                    c_sum += _validate_nonneg_int(r["clicks"], f"gsc.rows[{idx}].clicks")
                    has_c = True
                if r.get("impressions") is not None:
                    i_sum += _validate_nonneg_int(r["impressions"], f"gsc.rows[{idx}].impressions")
                    has_i = True
            if has_c:
                c_ai = c_sum
            if has_i:
                i_ai = i_sum
        if c_ai is not None:
            out["gsc_ai_clicks"] = _validate_nonneg_int(c_ai, "gsc.ai_clicks")
        if i_ai is not None:
            out["gsc_ai_impressions"] = _validate_nonneg_int(i_ai, "gsc.ai_impressions")
        share = _first_present(payload, "ai_share_after_pct")
        if share is None:
            share = _first_present(summary, "ai_share_after_pct", "ai_share_pct")
        if share is not None:
            out["gsc_ai_share_pct"] = _validate_nonneg_float(share, "gsc.ai_share_pct", max_val=100.0)
    else:
        c_web = _first_present(summary, "total_clicks_after", "clicks_after", "clicks")
        if c_web is None:
            c_web = _first_present(payload, "gsc_web_clicks", "web_clicks", "total_clicks", "clicks")
        i_web = _first_present(summary, "total_impressions_after", "impressions_after", "impressions")
        if i_web is None:
            i_web = _first_present(payload, "gsc_web_impressions", "web_impressions", "total_impressions", "impressions")
        if c_web is None and i_web is None and isinstance(payload.get("rows"), list):
            c_sum = 0
            i_sum = 0
            for idx, r in enumerate(payload["rows"]):
                require(isinstance(r, dict), f"gsc.rows[{idx}] must be an object")
                if r.get("clicks") is not None:
                    c_sum += _validate_nonneg_int(r["clicks"], f"gsc.rows[{idx}].clicks")
                if r.get("impressions") is not None:
                    i_sum += _validate_nonneg_int(r["impressions"], f"gsc.rows[{idx}].impressions")
            c_web = c_sum
            i_web = i_sum
        if c_web is not None:
            out["gsc_web_clicks"] = _validate_nonneg_int(c_web, "gsc.web_clicks")
        if i_web is not None:
            out["gsc_web_impressions"] = _validate_nonneg_int(i_web, "gsc.web_impressions")

    # Also accept explicit generativeAi fields alongside overall metrics
    c_ai_top = _first_present(payload, "gsc_ai_clicks", "ai_clicks", "generative_ai_clicks")
    i_ai_top = _first_present(payload, "gsc_ai_impressions", "ai_impressions", "generative_ai_impressions")
    share_top = _first_present(payload, "gsc_ai_share_pct", "ai_share_pct")
    if c_ai_top is not None:
        out["gsc_ai_clicks"] = _validate_nonneg_int(c_ai_top, "gsc.ai_clicks")
    if i_ai_top is not None:
        out["gsc_ai_impressions"] = _validate_nonneg_int(i_ai_top, "gsc.ai_impressions")
    if share_top is not None:
        out["gsc_ai_share_pct"] = _validate_nonneg_float(share_top, "gsc.ai_share_pct", max_val=100.0)

    return out


def _extract_scoreboard_metrics(payload: Any) -> dict[str, Any]:
    require(isinstance(payload, dict), "scoreboard JSON must be an object")
    out: dict[str, Any] = {}
    curve = payload.get("curve") if isinstance(payload.get("curve"), dict) else {}
    weeks = curve.get("weeks") if isinstance(curve.get("weeks"), list) else []
    latest = weeks[-1] if weeks and isinstance(weeks[-1], dict) else {}

    nb_clicks = latest.get("non_brand_clicks")
    b_clicks = latest.get("brand_clicks")
    if nb_clicks is not None or b_clicks is not None:
        total_c = (_validate_nonneg_int(nb_clicks, "scoreboard.non_brand_clicks") if nb_clicks is not None else 0) + (
            _validate_nonneg_int(b_clicks, "scoreboard.brand_clicks") if b_clicks is not None else 0
        )
        out["gsc_web_clicks"] = _validate_nonneg_int(total_c, "scoreboard.web_clicks")
    nb_impr = latest.get("non_brand_impressions")
    b_impr = latest.get("brand_impressions")
    if nb_impr is not None or b_impr is not None:
        total_i = (
            _validate_nonneg_int(nb_impr, "scoreboard.non_brand_impressions") if nb_impr is not None else 0
        ) + (_validate_nonneg_int(b_impr, "scoreboard.brand_impressions") if b_impr is not None else 0)
        out["gsc_web_impressions"] = _validate_nonneg_int(total_i, "scoreboard.web_impressions")

    ai = latest.get("ai_search") if isinstance(latest.get("ai_search"), dict) else {}
    ai_c = ai.get("clicks")
    if ai_c is None:
        ai_c = _first_present(latest, "ai_clicks", "generative_ai_clicks")
    ai_i = ai.get("impressions")
    if ai_i is None:
        ai_i = _first_present(latest, "ai_impressions", "generative_ai_impressions")
    if ai_c is not None:
        out["gsc_ai_clicks"] = _validate_nonneg_int(ai_c, "scoreboard.ai_clicks")
    if ai_i is not None:
        out["gsc_ai_impressions"] = _validate_nonneg_int(ai_i, "scoreboard.ai_impressions")

    trend = payload.get("ai_search_trend") if isinstance(payload.get("ai_search_trend"), dict) else {}
    share = ai.get("ai_share_of_site_impressions_pct")
    if share is None:
        share = _first_present(latest, "ai_share_pct")
    if share is None:
        share = _first_present(trend, "latest_ai_share_pct", "ai_share_pct", "ai_share_end_pct")
    if share is not None:
        out["gsc_ai_share_pct"] = _validate_nonneg_float(share, "scoreboard.ai_share_pct", max_val=100.0)
    return out


def _normalize_page_url(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        sp = urlsplit(text)
    except ValueError:
        no_frag = text.split("#", 1)[0].strip()
        return no_frag.casefold() or None
    scheme = sp.scheme.lower()
    if scheme in ("http", "https") and sp.hostname:
        host = sp.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = sp.port
        except ValueError:
            port = None
        if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            host_port = f"{host}:{port}"
        else:
            host_port = host
        path = sp.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        query = f"?{sp.query}" if sp.query else ""
        return f"{scheme}://{host_port}{path}{query}"
    no_frag = text.split("#", 1)[0].strip()
    if len(no_frag) > 1 and no_frag.endswith("/"):
        no_frag = no_frag.rstrip("/")
    return no_frag.casefold() or None


def _extract_bing_metrics(payload: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(payload, list):
        total_cit = 0
        cited_urls: set[str] = set()
        anon_cited_rows = 0
        for idx, row in enumerate(payload):
            require(isinstance(row, dict), f"bing[{idx}] must be an object")
            c = _first_present(row, "citations", "Citations", "ai_citations", "grounding_citations")
            if c is not None:
                val = _validate_nonneg_int(c, f"bing[{idx}].citations")
                total_cit += val
                if val > 0:
                    raw_url = _first_present(row, "url", "URL", "page", "Page", "page_url", "pageUrl", "uri", "URI")
                    norm_u = _normalize_page_url(raw_url)
                    if norm_u is not None:
                        cited_urls.add(norm_u)
                    else:
                        anon_cited_rows += 1
        out["bing_ai_citations"] = _validate_nonneg_int(total_cit, "bing.ai_citations")
        out["bing_ai_cited_pages"] = len(cited_urls) + anon_cited_rows
        return out

    require(isinstance(payload, dict), "bing JSON must be an object or list of page rows")
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    cit = _first_present(
        payload, "bing_ai_citations", "ai_citations", "total_citations", "citations", "grounding_citations", "TotalCitations"
    )
    if cit is None:
        cit = _first_present(summary, "bing_ai_citations", "ai_citations", "total_citations", "citations")
    pages_n = _first_present(
        payload, "bing_ai_cited_pages", "ai_cited_pages", "cited_pages", "CitedPages"
    )
    if pages_n is None:
        pages_n = _first_present(summary, "bing_ai_cited_pages", "ai_cited_pages", "cited_pages")

    if cit is None and isinstance(payload.get("rows"), list):
        return _extract_bing_metrics(payload["rows"])

    if cit is not None:
        out["bing_ai_citations"] = _validate_nonneg_int(cit, "bing.ai_citations")
    if pages_n is not None:
        out["bing_ai_cited_pages"] = _validate_nonneg_int(pages_n, "bing.ai_cited_pages")
    return out


def _extract_bot_logs_metrics(payload: Any) -> dict[str, Any]:
    require(isinstance(payload, dict), "bot-logs JSON must be an object")
    out: dict[str, Any] = {}
    hits = _first_present(payload, "ai_search_bot_hits", "bot_crawler_hits", "crawler_hits")
    if hits is not None:
        out["bot_crawler_hits"] = _validate_nonneg_int(hits, "bot_logs.ai_search_bot_hits")

    blocked = _first_present(payload, "bot_blocked_hits", "blocked_hits")
    if blocked is None and isinstance(payload.get("bots"), list):
        b_sum = 0
        for idx, b in enumerate(payload["bots"]):
            if isinstance(b, dict) and b.get("blocked_hits") is not None:
                b_sum += _validate_nonneg_int(b["blocked_hits"], f"bot_logs.bots[{idx}].blocked_hits")
        blocked = b_sum
    if blocked is not None:
        out["bot_blocked_hits"] = _validate_nonneg_int(blocked, "bot_logs.blocked_hits")

    if "bot_crawler_hits" in out and "bot_blocked_hits" in out:
        tot = out["bot_crawler_hits"]
        require(
            out["bot_blocked_hits"] <= tot,
            "bot_logs.blocked_hits cannot exceed total hits",
        )
        out["bot_blocked_rate_pct"] = round(100.0 * out["bot_blocked_hits"] / tot, 2) if tot > 0 else 0.0
    elif payload.get("bot_blocked_rate_pct") is not None:
        out["bot_blocked_rate_pct"] = _validate_nonneg_float(
            payload["bot_blocked_rate_pct"], "bot_logs.bot_blocked_rate_pct", max_val=100.0
        )

    fs = payload.get("fanout_sessions") if isinstance(payload.get("fanout_sessions"), dict) else {}
    sc = _first_present(fs, "session_count")
    if sc is None:
        sc = _first_present(payload, "bot_fanout_sessions")
    if sc is not None:
        out["bot_fanout_sessions"] = _validate_nonneg_int(sc, "bot_logs.fanout_sessions.session_count")

    mp = _first_present(fs, "multi_page_sessions")
    if mp is None:
        mp = _first_present(payload, "bot_multi_page_fanout_sessions")
    if mp is not None:
        out["bot_multi_page_fanout_sessions"] = _validate_nonneg_int(
            mp, "bot_logs.fanout_sessions.multi_page_sessions"
        )
    return out


def _extract_brand_audit_metrics(payload: Any) -> dict[str, Any]:
    require(isinstance(payload, dict), "brand-audit JSON must be an object")
    out: dict[str, Any] = {}
    overall = payload.get("overall") if isinstance(payload.get("overall"), dict) else {}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}

    def _pick(*keys: str) -> Any:
        for src in (overall, summary, payload):
            val = _first_present(src, *keys)
            if val is not None:
                return val
        return None

    m_rate = _pick("llm_mention_rate_pct", "mention_rate_pct")
    r_rate = _pick("llm_recommendation_rate_pct", "recommendation_rate_pct", "recommended_rate_pct")
    fp_rate = _pick("llm_first_pick_rate_pct", "first_pick_rate_pct", "first_pick_pct")
    l_rate = _pick("llm_link_rate_pct", "link_rate_pct")

    if all(x is None for x in (m_rate, r_rate, fp_rate, l_rate)) and isinstance(
        payload.get("engine_summary"), list
    ):
        rows = [e for e in payload["engine_summary"] if isinstance(e, dict)]
        if rows:
            weights = [
                _validate_nonneg_int(e["runs"], f"brand_audit.engine_summary[{i}].runs")
                if e.get("runs") is not None
                else 1
                for i, e in enumerate(rows)
            ]
            for out_k, cand_keys in (
                ("llm_mention_rate_pct", ("mention_rate_pct",)),
                ("llm_recommendation_rate_pct", ("recommendation_rate_pct", "recommended_rate_pct")),
                ("llm_first_pick_rate_pct", ("first_pick_rate_pct", "first_pick_pct")),
                ("llm_link_rate_pct", ("link_rate_pct",)),
            ):
                vals = [(_first_present(e, *cand_keys), w) for e, w in zip(rows, weights)]
                present = [(_validate_nonneg_float(v, f"brand_audit.{out_k}", max_val=100.0), w) for v, w in vals if v is not None]
                if present:
                    pw = sum(w for _, w in present) or len(present)
                    out[out_k] = round(sum(v * w for v, w in present) / pw, 2)
            return out

    if m_rate is not None:
        out["llm_mention_rate_pct"] = _validate_nonneg_float(m_rate, "brand_audit.mention_rate_pct", max_val=100.0)
    if r_rate is not None:
        out["llm_recommendation_rate_pct"] = _validate_nonneg_float(
            r_rate, "brand_audit.recommendation_rate_pct", max_val=100.0
        )
    if fp_rate is not None:
        out["llm_first_pick_rate_pct"] = _validate_nonneg_float(
            fp_rate, "brand_audit.first_pick_rate_pct", max_val=100.0
        )
    if l_rate is not None:
        out["llm_link_rate_pct"] = _validate_nonneg_float(l_rate, "brand_audit.link_rate_pct", max_val=100.0)
    return out


def _extract_attribution_metrics(payload: Any) -> dict[str, Any]:
    require(isinstance(payload, dict), "attribution JSON must be an object")
    out: dict[str, Any] = {}
    ai_tot = payload.get("ai_referred_totals") if isinstance(payload.get("ai_referred_totals"), dict) else {}
    sr = (
        payload.get("self_reported_reconciliation")
        if isinstance(payload.get("self_reported_reconciliation"), dict)
        else {}
    )

    visits = _first_present(ai_tot, "visits")
    if visits is None:
        visits = _first_present(payload, "attributed_ai_visits")
    conv = _first_present(ai_tot, "conversions")
    if conv is None:
        conv = _first_present(payload, "attributed_ai_conversions")
    rev = _first_present(ai_tot, "revenue_usd")
    if rev is None:
        rev = _first_present(payload, "attributed_ai_revenue_usd")

    sr_conv = _first_present(sr, "self_reported_ai_conversions")
    if sr_conv is None:
        sr_conv = _first_present(payload, "self_reported_ai_conversions")
    sr_rev = _first_present(sr, "self_reported_ai_revenue_usd")
    if sr_rev is None:
        sr_rev = _first_present(payload, "self_reported_ai_revenue_usd")

    if visits is not None:
        out["attributed_ai_visits"] = _validate_nonneg_int(visits, "attribution.ai_visits")
    if conv is not None:
        out["attributed_ai_conversions"] = _validate_nonneg_int(conv, "attribution.ai_conversions")
    if rev is not None:
        out["attributed_ai_revenue_usd"] = _validate_nonneg_float(rev, "attribution.ai_revenue_usd")
    if sr_conv is not None:
        out["self_reported_ai_conversions"] = _validate_nonneg_int(sr_conv, "attribution.self_reported_ai_conversions")
    if sr_rev is not None:
        out["self_reported_ai_revenue_usd"] = _validate_nonneg_float(
            sr_rev, "attribution.self_reported_ai_revenue_usd"
        )
    return out


def _validate_ledger(raw: Any, label: str = "history ledger") -> dict[str, Any]:
    require(isinstance(raw, dict), f"Invalid {label}: expected JSON object")
    require(type(raw.get("version")) is int and raw["version"] == VERSION, f"Unsupported {label} version")
    entries = raw.get("entries")
    require(isinstance(entries, list), f"Invalid {label}: entries must be a list")
    require(len(entries) <= MAX_HISTORY_ENTRIES, f"{label} exceeds {MAX_HISTORY_ENTRIES} entries")
    clean_entries: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for idx, entry in enumerate(entries):
        require(isinstance(entry, dict), f"{label}.entries[{idx}] must be an object")
        d = _validate_iso_date(entry.get("date"), f"{label}.entries[{idx}].date")
        b = _validate_brand(entry.get("brand"), f"{label}.entries[{idx}].brand")
        key = (d, b.casefold())
        require(key not in seen_keys, f"{label} contains duplicate snapshot for ({d}, {b!r})")
        seen_keys.add(key)
        raw_metrics = entry.get("metrics")
        require(isinstance(raw_metrics, dict), f"{label}.entries[{idx}].metrics must be an object")
        clean_metrics: dict[str, Any] = {}
        for mk in METRIC_KEYS:
            val = raw_metrics.get(mk)
            if val is None:
                clean_metrics[mk] = None
            elif mk in _INT_METRICS:
                clean_metrics[mk] = _validate_nonneg_int(val, f"{label}.entries[{idx}].metrics.{mk}")
            else:
                max_v = 100.0 if mk.endswith("_pct") else None
                clean_metrics[mk] = _validate_nonneg_float(val, f"{label}.entries[{idx}].metrics.{mk}", max_val=max_v)
        raw_sources = entry.get("sources")
        if raw_sources is None:
            raw_sources = []
        require(
            isinstance(raw_sources, list)
            and all(isinstance(s, str) and bool(_SOURCE_NAME_RE.fullmatch(s)) for s in raw_sources),
            f"{label}.entries[{idx}].sources must be a list of valid source identifiers",
        )
        clean_entries.append(
            {
                "date": d,
                "brand": b,
                "recorded_at_utc": str(entry.get("recorded_at_utc") or _utc_now()),
                "sources": sorted(set(raw_sources)),
                "metrics": clean_metrics,
            }
        )
    clean_entries.sort(key=lambda e: (e["date"], e["brand"].casefold()))
    return {
        "version": VERSION,
        "schema": SCHEMA_ID,
        "updated_at_utc": str(raw.get("updated_at_utc") or _utc_now()),
        "entries": clean_entries,
    }


def load_ledger(path: Path) -> dict[str, Any]:
    require(not is_linked(path), f"Refusing linked ledger path: {path}")
    if not path.exists():
        return {
            "version": VERSION,
            "schema": SCHEMA_ID,
            "updated_at_utc": _utc_now(),
            "entries": [],
        }
    return _validate_ledger(read_json(path), str(path))


def record_snapshot(
    ledger: dict[str, Any],
    *,
    snapshot_date: str,
    brand: str,
    gsc_data: Any = None,
    bing_data: Any = None,
    bot_logs_data: Any = None,
    brand_audit_data: Any = None,
    attribution_data: Any = None,
    scoreboard_data: Any = None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Append or upsert a normalized visibility snapshot into an in-memory history ledger."""
    clean_ledger = _validate_ledger(ledger)
    clean_date = _validate_iso_date(snapshot_date, "date")
    clean_brand = _validate_brand(brand, "brand")

    extracted: dict[str, Any] = {}
    sources_used: list[str] = []

    # Scoreboard first so explicit --gsc-json can supplement or override cleanly
    if scoreboard_data is not None:
        extracted.update(_extract_scoreboard_metrics(scoreboard_data))
        sources_used.append("scoreboard")
    if gsc_data is not None:
        extracted.update(_extract_gsc_metrics(gsc_data))
        sources_used.append("gsc")
    if bing_data is not None:
        extracted.update(_extract_bing_metrics(bing_data))
        sources_used.append("bing")
    if bot_logs_data is not None:
        extracted.update(_extract_bot_logs_metrics(bot_logs_data))
        sources_used.append("bot_logs")
    if brand_audit_data is not None:
        extracted.update(_extract_brand_audit_metrics(brand_audit_data))
        sources_used.append("brand_audit")
    if attribution_data is not None:
        extracted.update(_extract_attribution_metrics(attribution_data))
        sources_used.append("attribution")

    require(
        len(sources_used) > 0,
        "Provide at least one input JSON (--gsc-json, --bing-json, --bot-logs-json, --brand-audit-json, --attribution-json, or --scoreboard-json)",
    )
    require(
        any(v is not None for v in extracted.values()),
        "No recognizable visibility metrics could be extracted from the supplied input JSON(s)",
    )

    entries = list(clean_ledger["entries"])
    key = (clean_date, clean_brand.casefold())
    existing_idx = next(
        (i for i, e in enumerate(entries) if (e["date"], e["brand"].casefold()) == key),
        None,
    )

    if existing_idx is not None:
        prev = entries[existing_idx]
        merged_metrics = {mk: prev["metrics"].get(mk) for mk in METRIC_KEYS}
        for mk, mv in extracted.items():
            if mv is not None:
                merged_metrics[mk] = mv
        merged_sources = sorted(set(prev["sources"]) | set(sources_used))
        new_entry = {
            "date": clean_date,
            "brand": clean_brand,
            "recorded_at_utc": _utc_now(),
            "sources": merged_sources,
            "metrics": merged_metrics,
        }
        entries[existing_idx] = new_entry
        action = "updated"
    else:
        require(
            len(entries) < MAX_HISTORY_ENTRIES,
            f"History ledger exceeds maximum entry limit ({MAX_HISTORY_ENTRIES})",
        )
        new_entry = {
            "date": clean_date,
            "brand": clean_brand,
            "recorded_at_utc": _utc_now(),
            "sources": sorted(set(sources_used)),
            "metrics": {mk: extracted.get(mk) for mk in METRIC_KEYS},
        }
        entries.append(new_entry)
        action = "appended"

    entries.sort(key=lambda e: (e["date"], e["brand"].casefold()))
    updated = _validate_ledger(
        {
            "version": VERSION,
            "schema": SCHEMA_ID,
            "updated_at_utc": _utc_now(),
            "entries": entries,
        }
    )
    return updated, new_entry, action


def _delta_pair(before: int | float | None, after: int | float | None) -> tuple[float | int | None, float | None]:
    if before is None or after is None:
        return None, None
    raw_delta = after - before
    delta = raw_delta if isinstance(before, int) and isinstance(after, int) else round(float(raw_delta), 2)
    pct = round(100.0 * (after - before) / before, 1) if before > 0 else None
    return delta, pct


def _compute_brand_trend(brand_name: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(entries, key=lambda e: e["date"])
    metrics_trend: dict[str, dict[str, Any]] = {}

    for mk in METRIC_KEYS:
        series = [(e["date"], e["metrics"].get(mk)) for e in ordered if e["metrics"].get(mk) is not None]
        if not series:
            continue
        base_date, base_val = series[0]
        latest_date, latest_val = series[-1]
        prev_date, prev_val = series[-2] if len(series) >= 2 else (None, None)

        p_delta, p_pct = _delta_pair(prev_val, latest_val)
        c_delta, c_pct = _delta_pair(base_val, latest_val)

        if p_delta is None:
            direction = "baseline"
        elif p_delta > 0:
            direction = "up"
        elif p_delta < 0:
            direction = "down"
        else:
            direction = "flat"

        metrics_trend[mk] = {
            "observations": len(series),
            "baseline_date": base_date,
            "baseline_value": base_val,
            "previous_date": prev_date,
            "previous_value": prev_val,
            "latest_date": latest_date,
            "latest_value": latest_val,
            "period_delta": p_delta,
            "period_delta_pct": p_pct,
            "cumulative_delta": c_delta,
            "cumulative_delta_pct": c_pct,
            "direction": direction,
        }

    return {
        "brand": brand_name,
        "snapshot_count": len(ordered),
        "first_date": ordered[0]["date"],
        "latest_date": ordered[-1]["date"],
        "metrics": metrics_trend,
        "snapshots": ordered,
    }


def compute_history_trend(ledger: dict[str, Any], *, brand: str | None = None) -> dict[str, Any]:
    """Compute period-over-period and cumulative visibility deltas from a history ledger."""
    clean = _validate_ledger(ledger)
    entries = clean["entries"]
    if brand is not None:
        clean_brand = _validate_brand(brand, "brand")
        entries = [e for e in entries if e["brand"].casefold() == clean_brand.casefold()]
        require(len(entries) > 0, f"No history snapshots found for brand {clean_brand!r}")
    else:
        require(len(entries) > 0, "History ledger contains no snapshots")

    by_brand: dict[str, list[dict[str, Any]]] = {}
    display_name: dict[str, str] = {}
    for e in entries:
        bk = e["brand"].casefold()
        display_name[bk] = e["brand"]
        by_brand.setdefault(bk, []).append(e)

    brand_reports = [
        _compute_brand_trend(display_name[bk], by_brand[bk])
        for bk in sorted(by_brand)
    ]

    report: dict[str, Any] = {
        "ok": True,
        "schema": SCHEMA_ID,
        "brand_filter": brand,
        "brand_count": len(brand_reports),
        "total_snapshots": len(entries),
        "brands": brand_reports,
    }
    if len(brand_reports) == 1:
        report["brand"] = brand_reports[0]["brand"]
        report["first_date"] = brand_reports[0]["first_date"]
        report["latest_date"] = brand_reports[0]["latest_date"]
        report["metrics"] = brand_reports[0]["metrics"]
    return report


def render_trend_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Longitudinal AI & Search Visibility History Trend",
        "",
        f"- Brands tracked: {report['brand_count']}",
        f"- Total snapshots: {report['total_snapshots']}",
    ]
    for br in report["brands"]:
        lines.extend(
            [
                "",
                f"## {md(br['brand'])} ({br['first_date']} -> {br['latest_date']}, {br['snapshot_count']} snapshots)",
                "",
                "| Metric | Baseline | Previous | Latest | Period Delta | Cumulative Delta |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for mk, info in br["metrics"].items():
            prev_s = "-" if info["previous_value"] is None else str(info["previous_value"])
            if info["period_delta"] is None:
                pd_s = "-"
            else:
                pct = f" ({info['period_delta_pct']:+.1f}%)" if info["period_delta_pct"] is not None else ""
                pd_s = f"{info['period_delta']:+}{pct}"
            if info["cumulative_delta"] is None:
                cd_s = "-"
            else:
                cpct = f" ({info['cumulative_delta_pct']:+.1f}%)" if info["cumulative_delta_pct"] is not None else ""
                cd_s = f"{info['cumulative_delta']:+}{cpct}"
            lines.append(
                f"| `{mk}` | {info['baseline_value']} | {prev_s} | {info['latest_value']} | {pd_s} | {cd_s} |"
            )
    return "\n".join(lines) + "\n"


def _strip_leading_ignorable(text: str) -> str:
    idx = 0
    n = len(text)
    while idx < n:
        ch = text[idx]
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zs", "Zl", "Zp"):
            idx += 1
        else:
            break
    return text[idx:]


def csv_safe_cell(val: Any) -> Any:
    """Neutralize spreadsheet formula injection across ASCII/full-width prefixes and leading whitespace/control/zero-width chars."""
    if val is None:
        return ""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val
    text = str(val)
    if not text:
        return ""
    if text[0] in _CSV_CONTROL_PREFIXES or text[0] in _CSV_FORMULA_CHARS:
        return "'" + text
    stripped = _strip_leading_ignorable(text)
    if stripped and stripped[0] in _CSV_FORMULA_CHARS:
        return "'" + text
    return text


def export_history_csv(ledger: dict[str, Any], *, brand: str | None = None) -> str:
    """Export chronological visibility history to a formula-injection-hardened CSV string."""
    clean = _validate_ledger(ledger)
    entries = clean["entries"]
    if brand is not None:
        clean_brand = _validate_brand(brand, "brand")
        entries = [e for e in entries if e["brand"].casefold() == clean_brand.casefold()]

    buf = io.StringIO(newline="")
    fieldnames = ["date", "brand", "sources", *METRIC_KEYS]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for e in entries:
        safe_sources = "|".join(str(csv_safe_cell(src)) for src in e["sources"])
        row: dict[str, Any] = {
            "date": csv_safe_cell(e["date"]),
            "brand": csv_safe_cell(e["brand"]),
            "sources": csv_safe_cell(safe_sources),
        }
        for mk in METRIC_KEYS:
            row[mk] = csv_safe_cell(e["metrics"].get(mk))
        writer.writerow(row)
    return buf.getvalue()


def configure(parser) -> None:
    sub = parser.add_subparsers(dest="history_action", required=True)

    p_rec = sub.add_parser(
        "record",
        help="Append or upsert a dated visibility snapshot into the history ledger",
    )
    p_rec.add_argument("--ledger", type=Path, required=True, help="Path to longitudinal history JSON ledger")
    p_rec.add_argument("--date", required=True, help="Snapshot date (YYYY-MM-DD)")
    p_rec.add_argument("--brand", required=True, help="Brand display name")
    p_rec.add_argument("--gsc-json", type=Path, default=None, help="Optional GSC delta or totals JSON")
    p_rec.add_argument("--bing-json", type=Path, default=None, help="Optional Bing AI Performance JSON")
    p_rec.add_argument("--bot-logs-json", type=Path, default=None, help="Optional geo-seo bot-logs JSON report")
    p_rec.add_argument("--brand-audit-json", type=Path, default=None, help="Optional geo-seo brand-audit JSON report")
    p_rec.add_argument("--attribution-json", type=Path, default=None, help="Optional geo-seo attribution JSON report")
    p_rec.add_argument("--scoreboard-json", type=Path, default=None, help="Optional geo-seo scoreboard JSON report")

    p_trend = sub.add_parser(
        "trend",
        help="Compute period-over-period and cumulative visibility deltas",
    )
    p_trend.add_argument("--ledger", type=Path, required=True, help="Path to longitudinal history JSON ledger")
    p_trend.add_argument("--brand", default=None, help="Optional brand name filter")
    p_trend.add_argument("--json-out", type=Path, default=None, help="Write JSON trend report")
    p_trend.add_argument("--md-out", type=Path, default=None, help="Write Markdown trend report")

    p_exp = sub.add_parser(
        "export",
        help="Export longitudinal visibility history to formula-injection-hardened CSV",
    )
    p_exp.add_argument("--ledger", type=Path, required=True, help="Path to longitudinal history JSON ledger")
    p_exp.add_argument("--brand", default=None, help="Optional brand name filter")
    p_exp.add_argument("--csv-out", type=Path, required=True, help="Output CSV path")


def run(args) -> int:
    action = args.history_action
    if action == "record":
        input_paths = [
            p
            for p in (
                args.gsc_json,
                args.bing_json,
                args.bot_logs_json,
                args.brand_audit_json,
                args.attribution_json,
                args.scoreboard_json,
            )
            if p is not None
        ]
        require(len(input_paths) > 0, "Provide at least one input JSON file to record")
        require(not is_linked(args.ledger), f"Refusing linked ledger path: {args.ledger}")
        for inp in input_paths:
            require(
                inp.resolve() != args.ledger.resolve(),
                "Input JSON path must be distinct from --ledger",
            )
        ledger = load_ledger(args.ledger)
        updated, entry, op = record_snapshot(
            ledger,
            snapshot_date=args.date,
            brand=args.brand,
            gsc_data=read_json(args.gsc_json) if args.gsc_json else None,
            bing_data=read_json(args.bing_json) if args.bing_json else None,
            bot_logs_data=read_json(args.bot_logs_json) if args.bot_logs_json else None,
            brand_audit_data=read_json(args.brand_audit_json) if args.brand_audit_json else None,
            attribution_data=read_json(args.attribution_json) if args.attribution_json else None,
            scoreboard_data=read_json(args.scoreboard_json) if args.scoreboard_json else None,
        )
        serialized = pretty(updated)
        require(len(serialized.encode("utf-8")) <= MAX_LEDGER_BYTES, "History ledger exceeds size limit")
        args.ledger.parent.mkdir(parents=True, exist_ok=True)
        publish({args.ledger: serialized})
        print(
            json.dumps(
                {
                    "ok": True,
                    "action": op,
                    "ledger": str(args.ledger),
                    "total_entries": len(updated["entries"]),
                    "entry": entry,
                },
                indent=2,
                allow_nan=False,
            )
        )
        return 0

    if action == "trend":
        require(args.ledger.exists(), f"History ledger not found: {args.ledger}")
        ledger = load_ledger(args.ledger)
        report = compute_history_trend(ledger, brand=args.brand)
        emit(args, report, render_trend_markdown(report), inputs=(args.ledger,))
        return 0

    if action == "export":
        require(args.ledger.exists(), f"History ledger not found: {args.ledger}")
        distinct(args.ledger, args.csv_out)
        ledger = load_ledger(args.ledger)
        csv_text = export_history_csv(ledger, brand=args.brand)
        args.csv_out.parent.mkdir(parents=True, exist_ok=True)
        publish({args.csv_out: csv_text})
        print(
            json.dumps(
                {
                    "ok": True,
                    "csv_out": str(args.csv_out),
                    "rows_exported": max(0, len(csv_text.splitlines()) - 1),
                },
                indent=2,
                allow_nan=False,
            )
        )
        return 0

    raise ValueError(f"Unsupported history action: {action!r}")
