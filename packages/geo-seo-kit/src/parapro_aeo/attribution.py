"""Gap 1: End-to-end AI traffic attribution (bot crawls + AI citations + PostHog/GA4 referrals -> leads & revenue)."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .brand_audit import weighted_rate
from .common import decode_json, emit, read_text, report_options

ENGINE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("chatgpt", ("chatgpt", "openai", "oai-searchbot", "chatgpt-user", "gptbot")),
    ("perplexity", ("perplexity", "perplexitybot", "perplexity-user", "sonar")),
    ("claude", ("claude", "anthropic", "claudebot", "claude-searchbot", "claude-user")),
    ("gemini", ("gemini", "notebooklm", "google-extended", "googlebot", "ai_overview", "google_ai", "bard")),
    ("grok", ("grok", "xai", "grokagent", "xai-bot", "x.ai")),
    ("copilot", ("copilot", "bing", "bingbot")),
)


def normalize_engine(raw: str) -> str:
    text = (raw or "").strip().casefold()
    if not text:
        return "other"
    for canonical, aliases in ENGINE_ALIASES:
        if any(alias in text for alias in aliases):
            return canonical
    # Check URL hostname if a full referrer URL was supplied
    if "://" in text:
        host = (urlparse(text).hostname or "").casefold()
        for canonical, aliases in ENGINE_ALIASES:
            if any(alias in host for alias in aliases):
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
            for key in ("rows", "events", "results", "data"):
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
    try:
        return int(float(str(val).replace(",", "").strip()))
    except (TypeError, ValueError):
        return 0


def _as_float(val: Any) -> float:
    try:
        return float(str(val).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def attribute_ai_traffic(
    *,
    referrals: list[dict[str, Any]],
    bot_log_report: dict[str, Any] | None = None,
    brand_audit_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Join AI referral conversions with optional bot-logs and brand-audit citation reports."""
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
    for row in referrals:
        if not isinstance(row, dict):
            continue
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
        # Support both aggregated rows (visits/leads/revenue) and raw event rows
        event_name = str(row.get("event") or row.get("event_name") or "").casefold()
        visits = _as_int(row.get("visits") or row.get("sessions"))
        leads = _as_int(row.get("leads") or row.get("signups"))
        conversions = _as_int(row.get("conversions") or row.get("purchases"))
        revenue = _as_float(row.get("revenue_usd") or row.get("revenue") or row.get("amount_usd"))

        counts = ("visits", "sessions", "leads", "signups", "conversions", "purchases")
        if not any(row.get(key) not in (None, "") for key in counts):
            if any(k in event_name for k in ("purchase", "checkout", "paid", "convert")):
                conversions = 1
            elif any(k in event_name for k in ("lead", "signup", "intake", "submit")):
                leads = 1
            elif event_name or not revenue:
                visits = 1

        landing = str(
            row.get("ai_referrer_landing_path")
            or row.get("landing_path")
            or row.get("landing_page")
            or row.get("path")
            or "/"
        ).strip() or "/"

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

    return {
        "ok": True,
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


def _render_md(report: dict[str, Any]) -> str:
    t = report["totals"]
    lines = [
        "# AI Visibility -> Traffic -> Revenue Attribution",
        "",
        f"- Total AI crawler hits: {t['crawler_hits']}",
        f"- Total AI-referred visits: {t['visits']}",
        f"- Total leads: {t['leads']}",
        f"- Total conversions: {t['conversions']}",
        f"- Total attributed revenue: ${t['revenue_usd']:.2f}",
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
    report_options(parser)


def run(args) -> int:
    referrals = _load_analytics_rows(args.referrals)
    bot_report = decode_json(read_text(args.bot_logs), str(args.bot_logs)) if args.bot_logs else None
    audit_report = decode_json(read_text(args.brand_audit), str(args.brand_audit)) if args.brand_audit else None
    report = attribute_ai_traffic(
        referrals=referrals,
        bot_log_report=bot_report,
        brand_audit_report=audit_report,
    )
    emit(args, report, _render_md(report), inputs=(args.referrals, args.bot_logs, args.brand_audit))
    return 0
