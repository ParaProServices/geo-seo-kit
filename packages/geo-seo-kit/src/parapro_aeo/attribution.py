"""Gap 1: End-to-end AI traffic attribution (bot crawls + AI citations + PostHog/GA4 referrals -> leads & revenue)."""

from __future__ import annotations

import csv
import io
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, urlsplit

from .brand_audit import weighted_rate
from .common import decode_json, emit, read_text, report_options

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
            "googlebot",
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
    ("copilot", ("copilot", "bingbot", "bing")),
    ("meta_ai", ("meta_ai", "meta-ai", "meta ai", "meta.ai", "meta-externalfetcher", "meta-externalagent")),
    ("deepseek", ("deepseek", "deepseekbot")),
)

_BOUNDED_ALIASES = frozenset(
    {
        "bing",
        "bard",
        "sonar",
        "xai",
        "x.ai",
        "grok",
        "chat gpt",
        "ai mode",
        "ai overview",
        "ai overviews",
        "google ai",
        "google ai uk",
        "google uk ai",
        "google ai (uk)",
        "meta ai",
    }
)
_BOUNDED_PATTERNS = {
    alias: re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])")
    for alias in _BOUNDED_ALIASES
}
_LANDING_FIELD_KEYS: tuple[str, ...] = (
    "ai_referrer_landing_path",
    "landing_path",
    "landing_page",
    "landing_url",
    "page_url",
    "url",
    "path",
)
_GOOGSRC_ROW_KEYS: tuple[str, ...] = (
    *_LANDING_FIELD_KEYS,
    "query",
    "referrer",
    "$referrer",
    "engine",
    "ai_referrer_engine",
    "source",
    "utm_source",
)

CONVERSION_COUNT_FIELDS: tuple[str, ...] = ("conversions", "purchases", "signups")
SELF_REPORTED_COUNT_FIELDS: tuple[str, ...] = (*CONVERSION_COUNT_FIELDS, "count")
VISIT_COUNT_FIELDS: tuple[str, ...] = ("visits", "sessions")
REVENUE_FIELDS: tuple[str, ...] = ("revenue_usd", "revenue", "amount_usd")

COMPLETED_CONVERSION_EVENTS: frozenset[str] = frozenset(
    {
        "purchase",
        "purchased",
        "purchase_completed",
        "purchase_complete",
        "order_completed",
        "order_complete",
        "checkout_completed",
        "checkout_complete",
        "payment_succeeded",
        "payment_completed",
        "paid",
        "conversion",
        "convert",
        "converted",
        "subscription_created",
        "subscription_started",
        "signup",
        "signed_up",
        "sign_up",
        "signup_completed",
        "sign_up_completed",
    }
)
LEAD_EVENTS: frozenset[str] = frozenset(
    {
        "lead",
        "lead_submit",
        "lead_submitted",
        "lead_captured",
        "generate_lead",
        "intake",
        "intake_submit",
        "intake_submitted",
        "form_submit",
        "contact_submit",
        "demo_request",
        "submit",
    }
)


def _alias_matches(alias: str, text: str) -> bool:
    pat = _BOUNDED_PATTERNS.get(alias)
    if pat is not None:
        return bool(pat.search(text))
    return alias in text


def _has_googsrc_ai_uk(raw: str) -> bool:
    text = (raw or "").strip().casefold()
    if not text or "googsrc" not in text:
        return False
    queries: list[str] = []
    if "://" in text or text.startswith("/"):
        try:
            q = urlsplit(text).query
            if q:
                queries.append(q)
        except ValueError:
            return False
    elif "?" in text:
        queries.append(text.split("?", 1)[1].split("#", 1)[0])
    elif "=" in text:
        before_frag = text.split("#", 1)[0]
        if before_frag:
            queries.append(before_frag.lstrip("?"))
    for query in queries:
        vals = parse_qs(query, keep_blank_values=False).get("googsrc", [])
        if any(v.strip().casefold() == "ai-uk" for v in vals):
            return True
    return False


def _row_has_googsrc_ai_uk(row: dict[str, Any]) -> bool:
    if str(row.get("googsrc") or "").strip().casefold() == "ai-uk":
        return True
    return any(_has_googsrc_ai_uk(str(row.get(k) or "")) for k in _GOOGSRC_ROW_KEYS)


def _extract_landing_path(row: dict[str, Any]) -> str:
    for key in _LANDING_FIELD_KEYS:
        raw = str(row.get(key) or "").strip()
        if not raw:
            continue
        if "://" in raw:
            try:
                path = urlsplit(raw).path
            except ValueError:
                path = ""
            return path or "/"
        path = urlsplit(raw).path
        return path or "/"
    return "/"


def _first_present(row: dict[str, Any], keys: tuple[str, ...]) -> tuple[str | None, Any]:
    for key in keys:
        val = row.get(key)
        if val is not None and val != "":
            return key, val
    return None, None


def _norm_event_name(raw: Any) -> str:
    text = str(raw or "").strip().casefold()
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def normalize_engine(raw: str) -> str:
    text = (raw or "").strip().casefold()
    if not text:
        return "other"
    if _has_googsrc_ai_uk(text):
        return "google_ai_uk"
    # If a full URL was supplied (as opposed to a User-Agent containing +https://...),
    # classify strictly by hostname (never path/query substrings).
    if text.startswith(("http://", "https://")) and not any(ch.isspace() for ch in text):
        host = (urlparse(text).hostname or "").casefold()
        if not host:
            return "other"
        for canonical, aliases in ENGINE_ALIASES:
            if any(_alias_matches(alias, host) for alias in aliases):
                return canonical
        return "other"
    for canonical, aliases in ENGINE_ALIASES:
        if any(_alias_matches(alias, text) for alias in aliases):
            return canonical
    return "other"


def _load_analytics_rows(path: Path) -> list[dict[str, Any]]:
    raw = read_text(path)
    if path.suffix.lower() == ".csv":
        rows: list[dict[str, Any]] = []
        for r in csv.DictReader(io.StringIO(raw)):
            rows.append({k.strip().lower(): (v or "").strip() for k, v in r.items() if k})
        return rows
    stripped = raw.strip()
    if not stripped:
        return []
    if path.suffix.lower() != ".jsonl" and stripped.startswith(("[", "{")):
        parsed = decode_json(raw, str(path))
        if isinstance(parsed, list):
            return [r for r in parsed if isinstance(r, dict)]
        if isinstance(parsed, dict):
            for key in ("rows", "events", "results", "data", "responses", "self_reported"):
                if isinstance(parsed.get(key), list):
                    return [r for r in parsed[key] if isinstance(r, dict)]
            return [parsed]
        return []
    # JSONL
    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        obj = decode_json(s, str(path))
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _as_int(val: Any) -> int:
    if isinstance(val, bool):
        return 0
    try:
        num = float(str(val).replace(",", "").strip())
        if not math.isfinite(num):
            return 0
        return int(num)
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_float(val: Any) -> float:
    if isinstance(val, bool):
        return 0.0
    try:
        num = float(str(val).replace("$", "").replace(",", "").strip())
        return num if math.isfinite(num) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _norm_technical_source(raw: Any) -> str | None:
    text = str(raw or "").strip().casefold()
    if not text:
        return None
    if text in ("(direct)", "(direct) / (none)", "direct / none", "direct/(none)", "(none)", "none"):
        return "direct"
    cleaned = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return cleaned or None


def _reconcile_self_reported(
    by_engine: dict[str, dict[str, Any]],
    self_reported: list[dict[str, Any]],
    *,
    conversion_metric: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile self-reported AI discovery surveys against last-touch technical referrals."""
    sr_by_engine: dict[str, dict[str, Any]] = defaultdict(lambda: {"conversions": 0, "revenue_usd": 0.0})
    misattributed_counts: dict[str, int] = defaultdict(int)
    misattributed_revenue: dict[str, float] = defaultdict(float)
    non_ai_conversions = 0

    for entry in self_reported:
        if not isinstance(entry, dict):
            continue
        # Explicit survey answers always take precedence over technical metadata/URL params.
        raw_src = (
            entry.get("self_reported_source")
            or entry.get("discovery_source")
            or entry.get("engine")
            or entry.get("source")
            or ""
        )
        raw_src_str = str(raw_src).strip()
        if raw_src_str:
            eng = normalize_engine(raw_src_str)
        else:
            eng = "google_ai_uk" if _row_has_googsrc_ai_uk(entry) else "other"

        count_key, raw_count = _first_present(entry, SELF_REPORTED_COUNT_FIELDS)
        if count_key is not None:
            count_val = max(0, _as_int(raw_count))
        else:
            count_val = 1

        rev_key, raw_rev = _first_present(entry, REVENUE_FIELDS)
        rev_val = max(0.0, _as_float(raw_rev)) if rev_key is not None else 0.0

        if eng == "other":
            non_ai_conversions += count_val
            continue

        sr_by_engine[eng]["conversions"] += count_val
        sr_by_engine[eng]["revenue_usd"] += rev_val

        raw_tech = (
            entry.get("technical_source")
            or entry.get("last_touch_source")
            or entry.get("ga_source")
            or entry.get("utm_source")
            or ""
        )
        if raw_tech and normalize_engine(str(raw_tech)) != eng:
            tech = _norm_technical_source(raw_tech)
            if tech:
                misattributed_counts[tech] += count_val
                misattributed_revenue[tech] += rev_val

    candidate_engines = {
        e
        for e, b in by_engine.items()
        if e != "other"
        and (b["conversions"] > 0 or b["revenue_usd"] > 0 or b["visits"] > 0 or b["leads"] > 0)
    } | set(sr_by_engine.keys())

    reconciled_by_engine: list[dict[str, Any]] = []
    for eng in sorted(candidate_engines):
        lt_bucket = by_engine.get(eng)
        lt_conv = lt_bucket["conversions"] if lt_bucket else 0
        lt_rev = round(lt_bucket["revenue_usd"], 2) if lt_bucket else 0.0
        sr_bucket = sr_by_engine.get(eng)
        sr_conv = sr_bucket["conversions"] if sr_bucket else 0
        sr_rev = round(sr_bucket["revenue_usd"], 2) if sr_bucket else 0.0
        hidden_conv = max(0, sr_conv - lt_conv)
        hidden_rev = round(max(0.0, sr_rev - lt_rev), 2)
        dark_ratio_pct = round(100.0 * hidden_conv / sr_conv, 1) if sr_conv > 0 else 0.0
        reconciled_by_engine.append(
            {
                "engine": eng,
                "last_touch_conversions": lt_conv,
                "self_reported_conversions": sr_conv,
                "hidden_assisted_conversions": hidden_conv,
                "dark_traffic_ratio_pct": dark_ratio_pct,
                "dark_traffic_only": sr_conv > 0 and lt_conv == 0,
                "last_touch_revenue_usd": lt_rev,
                "self_reported_revenue_usd": sr_rev,
                "hidden_assisted_revenue_usd": hidden_rev,
            }
        )

    sr_total_conv = sum(r["self_reported_conversions"] for r in reconciled_by_engine)
    lt_total_conv = sum(r["last_touch_conversions"] for r in reconciled_by_engine)
    # Sum of positive per-engine hidden gaps (agrees with per-engine rows)
    hidden_total_conv = sum(r["hidden_assisted_conversions"] for r in reconciled_by_engine)
    hidden_share_pct = round(100.0 * hidden_total_conv / sr_total_conv, 1) if sr_total_conv > 0 else 0.0
    # Aggregate net gap (SR - LT across all AI engines combined)
    net_hidden_conv = max(0, sr_total_conv - lt_total_conv)
    net_hidden_share_pct = round(100.0 * net_hidden_conv / sr_total_conv, 1) if sr_total_conv > 0 else 0.0

    sr_total_rev = round(sum(r["self_reported_revenue_usd"] for r in reconciled_by_engine), 2)
    lt_total_rev = round(sum(r["last_touch_revenue_usd"] for r in reconciled_by_engine), 2)
    hidden_total_rev = round(sum(r["hidden_assisted_revenue_usd"] for r in reconciled_by_engine), 2)
    net_hidden_rev = round(max(0.0, sr_total_rev - lt_total_rev), 2)

    misattributed_sorted = dict(sorted(misattributed_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    misattributed_rev_sorted = {k: round(misattributed_revenue[k], 2) for k in misattributed_sorted}

    out: dict[str, Any] = {
        "self_reported_ai_conversions": sr_total_conv,
        "last_touch_ai_conversions": lt_total_conv,
        "hidden_ai_assisted_conversions": hidden_total_conv,
        "hidden_ai_share_pct": hidden_share_pct,
        "net_hidden_ai_conversions": net_hidden_conv,
        "net_hidden_ai_share_pct": net_hidden_share_pct,
        "self_reported_ai_revenue_usd": sr_total_rev,
        "last_touch_ai_revenue_usd": lt_total_rev,
        "hidden_ai_assisted_revenue_usd": hidden_total_rev,
        "net_hidden_ai_revenue_usd": net_hidden_rev,
        "dark_traffic_engines": [r["engine"] for r in reconciled_by_engine if r["dark_traffic_only"]],
        "by_engine": reconciled_by_engine,
        "misattributed_technical_sources": misattributed_sorted,
        "misattributed_revenue_usd_by_technical_source": misattributed_rev_sorted,
        "non_ai_self_reported_conversions": non_ai_conversions,
    }
    if conversion_metric is not None:
        out["conversion_metric"] = conversion_metric
    return out


def attribute_ai_traffic(
    *,
    referrals: list[dict[str, Any]],
    bot_log_report: dict[str, Any] | None = None,
    brand_audit_report: dict[str, Any] | None = None,
    self_reported: list[dict[str, Any]] | None = None,
    conversion_events: set[str] | frozenset[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Join AI referral conversions with optional bot-logs, brand-audit, and self-reported survey reports."""
    active_conversion_events = (
        frozenset(_norm_event_name(e) for e in conversion_events if _norm_event_name(e))
        if conversion_events is not None
        else COMPLETED_CONVERSION_EVENTS
    )
    conversion_metric = {
        "count_fields": list(CONVERSION_COUNT_FIELDS),
        "completed_events": sorted(active_conversion_events),
    }

    by_engine: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "crawler_hits": 0,
            "crawler_blocked": 0,
            "audit_runs": 0,
            "mention_rate_pct": None,
            "link_rate_pct": None,
            "visits": 0,
            "leads": 0,
            "conversions": 0,
            "revenue_usd": 0.0,
            "landing_pages": defaultdict(int),
        }
    )

    # 1. Fold bot-logs report (if provided)
    if isinstance(bot_log_report, dict):
        for entry in bot_log_report.get("bots") or []:
            if not isinstance(entry, dict):
                continue
            eng = normalize_engine(str(entry.get("bot") or entry.get("role") or ""))
            by_engine[eng]["crawler_hits"] += _as_int(entry.get("hits"))
            by_engine[eng]["crawler_blocked"] += _as_int(
                entry.get("blocked_hits", entry.get("blocked_401_403_429_451") or entry.get("blocked"))
            )

    # 2. Fold brand-audit / SOV report (if provided)
    if isinstance(brand_audit_report, dict):
        summaries = defaultdict(list)
        for entry in brand_audit_report.get("engine_summary") or []:
            if not isinstance(entry, dict):
                continue
            eng = normalize_engine(str(entry.get("engine") or ""))
            by_engine[eng]["audit_runs"] += _as_int(entry.get("runs"))
            summaries[eng].append(entry)
        for eng, entries in summaries.items():
            for field in ("mention_rate_pct", "link_rate_pct"):
                by_engine[eng][field] = weighted_rate(entries, field)

    # 3. Fold referral / PostHog / GA4 events or aggregated rows
    page_totals: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"visits": 0, "leads": 0, "conversions": 0, "revenue_usd": 0.0}
    )
    all_count_keys = ("visits", "sessions", "leads", "signups", "conversions", "purchases")
    for row in referrals:
        if not isinstance(row, dict):
            continue
        if _row_has_googsrc_ai_uk(row):
            eng = "google_ai_uk"
        else:
            raw_eng = (
                row.get("ai_referrer_engine")
                or row.get("engine")
                or row.get("source")
                or row.get("utm_source")
                or row.get("referrer")
                or row.get("$referrer")
                or ""
            )
            eng = normalize_engine(str(raw_eng))
        # Support both aggregated rows (visits/leads/conversions/revenue) and raw event rows.
        # Use _first_present so explicit numeric 0 in JSON matches CSV "0".
        event_name = _norm_event_name(row.get("event") or row.get("event_name") or "")
        visit_key, raw_visits = _first_present(row, VISIT_COUNT_FIELDS)
        visits = max(0, _as_int(raw_visits)) if visit_key is not None else 0

        conv_key, raw_conv = _first_present(row, CONVERSION_COUNT_FIELDS)
        conversions = max(0, _as_int(raw_conv)) if conv_key is not None else 0

        lead_key, raw_leads = _first_present(row, ("leads",))
        if lead_key is not None:
            leads = max(0, _as_int(raw_leads))
        elif conv_key != "signups" and row.get("signups") not in (None, ""):
            leads = max(0, _as_int(row.get("signups")))
        else:
            leads = 0

        rev_key, raw_rev = _first_present(row, REVENUE_FIELDS)
        revenue = max(0.0, _as_float(raw_rev)) if rev_key is not None else 0.0

        if not any(row.get(key) not in (None, "") for key in all_count_keys):
            if event_name in active_conversion_events:
                conversions = 1
            elif event_name in LEAD_EVENTS:
                leads = 1
            elif event_name or not revenue:
                visits = 1

        landing = _extract_landing_path(row)

        bucket = by_engine[eng]
        bucket["visits"] += visits
        bucket["leads"] += leads
        bucket["conversions"] += conversions
        bucket["revenue_usd"] += revenue
        events = max(visits, leads, conversions)
        if events:
            bucket["landing_pages"][landing] += events

        pb = page_totals[landing]
        pb["visits"] += visits
        pb["leads"] += leads
        pb["conversions"] += conversions
        pb["revenue_usd"] += revenue

    engine_rows = []
    tot_visits = tot_leads = tot_conv = tot_crawls = 0
    tot_rev = 0.0
    ai_visits = ai_leads = ai_conv = ai_crawls = 0
    ai_rev = 0.0
    other_visits = other_leads = other_conv = other_crawls = 0
    other_rev = 0.0
    for eng in sorted(by_engine):
        b = by_engine[eng]
        visits = b["visits"]
        leads = b["leads"]
        conv = b["conversions"]
        rev = round(b["revenue_usd"], 2)
        tot_visits += visits
        tot_leads += leads
        tot_conv += conv
        tot_rev += rev
        tot_crawls += b["crawler_hits"]
        if eng == "other":
            other_visits += visits
            other_leads += leads
            other_conv += conv
            other_rev += rev
            other_crawls += b["crawler_hits"]
        else:
            ai_visits += visits
            ai_leads += leads
            ai_conv += conv
            ai_rev += rev
            ai_crawls += b["crawler_hits"]
        lead_rate = round(100.0 * leads / visits, 2) if visits > 0 else None
        conv_rate = round(100.0 * conv / visits, 2) if visits > 0 else None
        top_pages = [
            {"path": p, "events": c}
            for p, c in sorted(b["landing_pages"].items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        ]
        engine_rows.append(
            {
                "engine": eng,
                "crawler_hits": b["crawler_hits"],
                "crawler_blocked": b["crawler_blocked"],
                "audit_runs": b["audit_runs"],
                "mention_rate_pct": b["mention_rate_pct"],
                "link_rate_pct": b["link_rate_pct"],
                "visits": visits,
                "leads": leads,
                "conversions": conv,
                "revenue_usd": rev,
                "lead_rate_pct": lead_rate,
                "conversion_rate_pct": conv_rate,
                "top_landing_pages": top_pages,
            }
        )

    top_landing_pages = [
        {
            "path": p,
            "visits": d["visits"],
            "leads": d["leads"],
            "conversions": d["conversions"],
            "revenue_usd": round(d["revenue_usd"], 2),
        }
        for p, d in sorted(
            page_totals.items(),
            key=lambda kv: (-kv[1]["revenue_usd"], -kv[1]["conversions"], -kv[1]["leads"], -kv[1]["visits"], kv[0]),
        )[:20]
    ]

    result: dict[str, Any] = {
        "ok": True,
        "conversion_metric": conversion_metric,
        "ai_referred_totals": {
            "crawler_hits": ai_crawls,
            "visits": ai_visits,
            "leads": ai_leads,
            "conversions": ai_conv,
            "revenue_usd": round(ai_rev, 2),
        },
        "other_traffic_totals": {
            "crawler_hits": other_crawls,
            "visits": other_visits,
            "leads": other_leads,
            "conversions": other_conv,
            "revenue_usd": round(other_rev, 2),
        },
        "totals": {
            "crawler_hits": tot_crawls,
            "visits": tot_visits,
            "leads": tot_leads,
            "conversions": tot_conv,
            "revenue_usd": round(tot_rev, 2),
        },
        "engines": engine_rows,
        "top_landing_pages": top_landing_pages,
    }
    if self_reported is not None:
        result["self_reported_reconciliation"] = _reconcile_self_reported(
            by_engine,
            self_reported,
            conversion_metric=conversion_metric,
        )
    return result


def _render_md(report: dict[str, Any]) -> str:
    ai = report.get("ai_referred_totals") or report["totals"]
    other = report.get("other_traffic_totals") or {
        "crawler_hits": 0,
        "visits": 0,
        "leads": 0,
        "conversions": 0,
        "revenue_usd": 0.0,
    }
    t = report["totals"]
    lines = [
        "# AI Visibility -> Traffic -> Revenue Attribution",
        "",
        f"- Total AI crawler hits: {ai['crawler_hits']}",
        f"- Total AI-referred visits: {ai['visits']}",
        f"- Total AI-referred leads: {ai['leads']}",
        f"- Total AI-referred conversions: {ai['conversions']}",
        f"- Total AI-referred revenue: ${ai['revenue_usd']:.2f}",
        f"- Non-AI / other traffic: {other['visits']} visits, {other['leads']} leads, "
        f"{other['conversions']} conversions, ${other['revenue_usd']:.2f} revenue",
        f"- All traffic combined: {t['visits']} visits, {t['leads']} leads, "
        f"{t['conversions']} conversions, ${t['revenue_usd']:.2f} revenue",
        "",
        "| Engine | Crawls | Blocked | Mention % | Link % | Visits | Leads | Conv | Revenue (USD) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for e in report["engines"]:
        m = f"{e['mention_rate_pct']}%" if e["mention_rate_pct"] is not None else "—"
        lk = f"{e['link_rate_pct']}%" if e["link_rate_pct"] is not None else "—"
        lines.append(
            f"| {e['engine']} | {e['crawler_hits']} | {e['crawler_blocked']} | {m} | {lk} | "
            f"{e['visits']} | {e['leads']} | {e['conversions']} | ${e['revenue_usd']:.2f} |"
        )
    rec = report.get("self_reported_reconciliation")
    if isinstance(rec, dict):
        lines.extend(
            [
                "",
                "## Self-Reported Attribution Reconciliation (Dark AI Traffic)",
                "",
                f"- Self-reported AI conversions: {rec['self_reported_ai_conversions']}",
                f"- Last-touch AI conversions: {rec['last_touch_ai_conversions']}",
                f"- Hidden AI-assisted conversions (sum of engine gaps): "
                f"{rec['hidden_ai_assisted_conversions']} ({rec['hidden_ai_share_pct']}%)",
                f"- Net hidden AI conversions (aggregate SR - LT): "
                f"{rec['net_hidden_ai_conversions']} ({rec['net_hidden_ai_share_pct']}%)",
                f"- Self-reported AI revenue: ${rec['self_reported_ai_revenue_usd']:.2f}",
                f"- Last-touch AI revenue: ${rec['last_touch_ai_revenue_usd']:.2f}",
                f"- Hidden AI-assisted revenue (sum of engine gaps): ${rec['hidden_ai_assisted_revenue_usd']:.2f}",
                f"- Net hidden AI revenue (aggregate SR - LT): ${rec['net_hidden_ai_revenue_usd']:.2f}",
                "",
                "| Engine | Last-Touch Conv | Self-Reported Conv | Hidden Assisted | Dark Traffic % |",
                "| --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in rec["by_engine"]:
            lines.append(
                f"| {row['engine']} | {row['last_touch_conversions']} | {row['self_reported_conversions']} | "
                f"{row['hidden_assisted_conversions']} | {row['dark_traffic_ratio_pct']}% |"
            )
        if rec["misattributed_technical_sources"]:
            lines.extend(["", "### Misattributed Technical Sources", ""])
            for src, count in rec["misattributed_technical_sources"].items():
                lines.append(f"- `{src}`: {count} conversion(s)")
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "--referrals",
        required=True,
        type=Path,
        help="CSV, JSON, or JSONL export of AI-referred visits/leads/revenue (PostHog/GA4)",
    )
    parser.add_argument("--bot-logs", type=Path, help="Optional JSON report from geo-seo bot-logs")
    parser.add_argument("--brand-audit", type=Path, help="Optional JSON report from geo-seo brand-audit")
    parser.add_argument(
        "--self-reported",
        type=Path,
        help="Optional CSV, JSON, or JSONL export of self-reported AI attribution survey responses",
    )
    report_options(parser)


def run(args) -> int:
    referrals = _load_analytics_rows(args.referrals)
    bot_report = decode_json(read_text(args.bot_logs), str(args.bot_logs)) if args.bot_logs else None
    audit_report = decode_json(read_text(args.brand_audit), str(args.brand_audit)) if args.brand_audit else None
    self_reported = _load_analytics_rows(args.self_reported) if args.self_reported else None
    report = attribute_ai_traffic(
        referrals=referrals,
        bot_log_report=bot_report,
        brand_audit_report=audit_report,
        self_reported=self_reported,
    )
    emit(
        args,
        report,
        _render_md(report),
        inputs=(args.referrals, args.bot_logs, args.brand_audit, args.self_reported),
    )
    return 0
