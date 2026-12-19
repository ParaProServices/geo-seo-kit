"""Reconcile supplied AI referrals with crawler counts and reported conversions."""

import math
import re
from collections import defaultdict
from urllib.parse import urlparse

from parapro_aeo.attribution import (
    _has_googsrc_ai_uk,
    _norm_event_name,
    _norm_technical_source,
    _row_has_googsrc_ai_uk,
)

_ENGINE_ALIASES = (
    ("chatgpt", ("chatgpt", "chat gpt", "openai", "oai-searchbot", "chatgpt-user", "gptbot")),
    ("perplexity", ("perplexity", "perplexitybot", "perplexity-user", "sonar")),
    ("claude", ("claude", "anthropic", "claudebot", "claude-searchbot", "claude-user", "claude-code")),
    ("google_ai_uk", ("google_ai_uk", "google-ai-uk", "google ai (uk)", "google ai uk", "google uk ai")),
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


_BOUNDED_ENGINE_ALIASES = frozenset(
    {
        "bing",
        "bard",
        "sonar",
        "xai",
        "x.ai",
        "grok",
        "chat gpt",
        "google_ai_uk",
        "google-ai-uk",
        "google ai (uk)",
        "google ai uk",
        "google uk ai",
        "ai_overview",
        "ai overviews",
        "ai overview",
        "ai mode",
        "google_ai",
        "google ai",
        "meta_ai",
        "meta-ai",
        "meta ai",
    }
)


_BOUNDED_ENGINE_PATTERNS = {
    alias: re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])")
    for alias in _BOUNDED_ENGINE_ALIASES
}




















_REFERRAL_SOURCE_KEYS = (
    "engine",
    "ai_referrer_engine",
    "source",
    "utm_source",
    "referrer",
    "$referrer",
    "googsrc",
    "landing_url",
    "landing_path",
    "landing_page",
    "ai_referrer_landing_path",
    "page_url",
    "url",
    "path",
    "query",
)


_COMPLETED_CONVERSION_EVENTS = frozenset(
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


_LEAD_EVENTS = frozenset(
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


def _engine_alias_matches(alias, text):
    pat = _BOUNDED_ENGINE_PATTERNS.get(alias)
    if pat is not None:
        return bool(pat.search(text))
    return alias in text


def _norm_engine(raw):
    text = (raw or "").strip().casefold()
    if not text:
        return "other"
    if _has_googsrc_ai_uk(text):
        return "google_ai_uk"
    if text.startswith(("http://", "https://")) and not any(ch.isspace() for ch in text):
        try:
            host = (urlparse(text).hostname or "").casefold()
        except ValueError:
            host = ""
        if host:
            for canonical, aliases in _ENGINE_ALIASES:
                if any(_engine_alias_matches(a, host) for a in aliases):
                    return canonical
        return "other"
    for canonical, aliases in _ENGINE_ALIASES:
        if any(_engine_alias_matches(a, text) for a in aliases):
            return canonical
    return "other"


def _first_present_int(row, keys, label):
    for key in keys:
        if key in row and row[key] is not None:
            raw_v = row[key]
            if isinstance(raw_v, bool) or not isinstance(raw_v, int) or raw_v < 0:
                raise ValueError(f"{label}.{key} must be a non-negative integer")
            return raw_v, True
    return 0, False


def _first_present_float(row, keys, label, *, non_negative=False):
    for key in keys:
        if key in row and row[key] is not None:
            raw_v = row[key]
            if isinstance(raw_v, bool) or not isinstance(raw_v, (int, float)):
                raise ValueError(f"{label}.{key} must be a finite number")
            try:
                fv = float(raw_v)
            except OverflowError as exc:
                raise ValueError(f"{label}.{key} out of range") from exc
            if not math.isfinite(fv) or (non_negative and fv < 0.0):
                kind = "non-negative number" if non_negative else "number"
                raise ValueError(f"{label}.{key} must be a finite {kind}")
            return fv, True
    return 0.0, False


def _reconcile_self_reported(by_engine, self_reported):
    sr_by_engine = defaultdict(lambda: {"conversions": 0, "revenue_usd": 0.0})
    misattributed_counts = defaultdict(int)
    misattributed_revenue = defaultdict(float)
    non_ai_conversions = 0

    for idx, entry in enumerate(self_reported):
        if not isinstance(entry, dict):
            raise ValueError(f"self_reported[{idx}] must be an object")
        raw_src = (
            entry.get("self_reported_source")
            or entry.get("discovery_source")
            or entry.get("engine")
            or entry.get("source")
            or ""
        )
        raw_src_str = str(raw_src).strip()
        if raw_src_str:
            eng = _norm_engine(raw_src_str)
        elif _row_has_googsrc_ai_uk(entry):
            eng = "google_ai_uk"
        else:
            raise ValueError(f"self_reported[{idx}] requires engine or self_reported_source")

        count_val, has_count = _first_present_int(
            entry, ("conversions", "purchases", "signups", "count"), f"self_reported[{idx}]"
        )
        if not has_count:
            count_val = 1

        rev_val, _ = _first_present_float(
            entry, ("revenue_usd", "revenue", "amount_usd"), f"self_reported[{idx}]", non_negative=True
        )

        if eng == "other":
            non_ai_conversions += count_val
            continue

        sr_by_engine[eng]["conversions"] += count_val
        sr_by_engine[eng]["revenue_usd"] += rev_val
        if not math.isfinite(sr_by_engine[eng]["revenue_usd"]):
            raise ValueError("Aggregate self_reported revenue_usd overflowed to non-finite value")

        raw_tech = (
            entry.get("technical_source")
            or entry.get("last_touch_source")
            or entry.get("ga_source")
            or entry.get("utm_source")
            or ""
        )
        if raw_tech and _norm_engine(str(raw_tech)) != eng:
            tech = _norm_technical_source(raw_tech)
            if tech:
                misattributed_counts[tech] += count_val
                misattributed_revenue[tech] += rev_val
                if not math.isfinite(misattributed_revenue[tech]):
                    raise ValueError("Aggregate misattributed revenue_usd overflowed to non-finite value")

    candidate_engines = {
        e
        for e, b in by_engine.items()
        if e != "other"
        and (b["conversions"] > 0 or b["revenue_usd"] > 0 or b["visits"] > 0 or b["leads"] > 0)
    } | set(sr_by_engine.keys())

    reconciled_by_engine = []
    for eng in sorted(candidate_engines):
        lt_bucket = by_engine.get(eng)
        lt_conv = lt_bucket["conversions"] if lt_bucket else 0
        lt_rev = round(lt_bucket["revenue_usd"], 2) if lt_bucket else 0.0
        sr_bucket = sr_by_engine.get(eng)
        sr_conv = sr_bucket["conversions"] if sr_bucket else 0
        sr_rev = round(sr_bucket["revenue_usd"], 2) if sr_bucket else 0.0
        hidden_conv = max(0, sr_conv - lt_conv)
        hidden_rev = round(max(0.0, sr_rev - lt_rev), 2)
        if sr_conv > 0:
            try:
                dark_ratio_pct = round((100 * hidden_conv) / sr_conv, 1)
            except OverflowError as exc:
                raise ValueError("dark_traffic_ratio_pct out of range") from exc
        else:
            dark_ratio_pct = 0.0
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
    hidden_total_conv = sum(r["hidden_assisted_conversions"] for r in reconciled_by_engine)
    net_hidden_total_conv = max(0, sr_total_conv - lt_total_conv)
    if sr_total_conv > 0:
        try:
            hidden_share_pct = round((100 * hidden_total_conv) / sr_total_conv, 1)
        except OverflowError as exc:
            raise ValueError("hidden_ai_share_pct out of range") from exc
    else:
        hidden_share_pct = 0.0

    sr_total_rev_raw = sum(r["self_reported_revenue_usd"] for r in reconciled_by_engine)
    lt_total_rev_raw = sum(r["last_touch_revenue_usd"] for r in reconciled_by_engine)
    hidden_total_rev_raw = sum(r["hidden_assisted_revenue_usd"] for r in reconciled_by_engine)
    if not (
        math.isfinite(sr_total_rev_raw)
        and math.isfinite(lt_total_rev_raw)
        and math.isfinite(hidden_total_rev_raw)
    ):
        raise ValueError("Aggregate reconciliation revenue_usd overflowed to non-finite value")
    sr_total_rev = round(sr_total_rev_raw, 2)
    lt_total_rev = round(lt_total_rev_raw, 2)
    hidden_total_rev = round(hidden_total_rev_raw, 2)
    net_hidden_total_rev = round(max(0.0, sr_total_rev - lt_total_rev), 2)

    misattributed_sorted = dict(sorted(misattributed_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    misattributed_rev_sorted = {k: round(misattributed_revenue[k], 2) for k in misattributed_sorted}

    return {
        "self_reported_ai_conversions": sr_total_conv,
        "last_touch_ai_conversions": lt_total_conv,
        "hidden_ai_assisted_conversions": hidden_total_conv,
        "net_hidden_ai_conversions": net_hidden_total_conv,
        "hidden_ai_share_pct": hidden_share_pct,
        "self_reported_ai_revenue_usd": sr_total_rev,
        "last_touch_ai_revenue_usd": lt_total_rev,
        "hidden_ai_assisted_revenue_usd": hidden_total_rev,
        "net_hidden_ai_revenue_usd": net_hidden_total_rev,
        "dark_traffic_engines": [r["engine"] for r in reconciled_by_engine if r["dark_traffic_only"]],
        "by_engine": reconciled_by_engine,
        "misattributed_technical_sources": misattributed_sorted,
        "misattributed_revenue_usd_by_technical_source": misattributed_rev_sorted,
        "non_ai_self_reported_conversions": non_ai_conversions,
    }


def attribute_ai_traffic(referrals, bot_counts=None, citation_rates=None, self_reported=None):
    """Join AI referral conversions with optional crawler hit counts, citation rates, and self-reported surveys offline."""
    by_engine = defaultdict(
        lambda: {
            "crawler_hits": 0,
            "crawler_blocked": 0,
            "mention_rate_pct": None,
            "link_rate_pct": None,
            "visits": 0,
            "leads": 0,
            "conversions": 0,
            "revenue_usd": 0.0,
        }
    )
    for b in bot_counts or []:
        eng = _norm_engine(b.get("bot") or b.get("engine") or "")
        by_engine[eng]["crawler_hits"] += int(b.get("hits", 0))
        by_engine[eng]["crawler_blocked"] += int(b.get("blocked_hits", 0))
    for c in citation_rates or []:
        eng = _norm_engine(c.get("engine") or "")
        if "mention_rate_pct" in c:
            mv = c["mention_rate_pct"]
            if isinstance(mv, bool) or not isinstance(mv, (int, float)) or not math.isfinite(float(mv)):
                raise ValueError("citation_rates.mention_rate_pct must be a finite number")
            by_engine[eng]["mention_rate_pct"] = float(mv)
        if "link_rate_pct" in c:
            lv = c["link_rate_pct"]
            if isinstance(lv, bool) or not isinstance(lv, (int, float)) or not math.isfinite(float(lv)):
                raise ValueError("citation_rates.link_rate_pct must be a finite number")
            by_engine[eng]["link_rate_pct"] = float(lv)
    for idx, r in enumerate(referrals):
        if not isinstance(r, dict):
            raise ValueError(f"referrals[{idx}] must be an object")
        if not any(str(r.get(k) or "").strip() for k in _REFERRAL_SOURCE_KEYS):
            raise ValueError(f"referrals[{idx}] requires engine, referrer, googsrc, or landing URL/path")
        if _row_has_googsrc_ai_uk(r):
            eng = "google_ai_uk"
        else:
            raw_eng = (
                r.get("ai_referrer_engine")
                or r.get("engine")
                or r.get("source")
                or r.get("utm_source")
                or r.get("referrer")
                or r.get("$referrer")
                or ""
            )
            eng = _norm_engine(str(raw_eng))
        visits, has_visits = _first_present_int(r, ("visits", "sessions"), f"referrals[{idx}]")
        leads, has_leads = _first_present_int(r, ("leads",), f"referrals[{idx}]")
        conversions, has_conv = _first_present_int(
            r, ("conversions", "purchases", "signups"), f"referrals[{idx}]"
        )
        revenue, has_rev = _first_present_float(
            r, ("revenue_usd", "revenue", "amount_usd"), f"referrals[{idx}]"
        )
        revenue = max(0.0, revenue)
        if not (has_visits or has_leads or has_conv):
            event_name = _norm_event_name(r.get("event") or r.get("event_name") or "")
            if event_name in _COMPLETED_CONVERSION_EVENTS:
                conversions = 1
            elif event_name in _LEAD_EVENTS:
                leads = 1
            elif event_name or not has_rev or revenue == 0.0:
                visits = 1
        b = by_engine[eng]
        b["visits"] += visits
        b["leads"] += leads
        b["conversions"] += conversions
        b["revenue_usd"] += revenue
        if not math.isfinite(b["revenue_usd"]):
            raise ValueError("Aggregate referral revenue_usd overflowed to non-finite value")

    engines = []
    tot_v = tot_l = tot_c = tot_h = 0
    tot_r = 0.0
    for eng in sorted(by_engine):
        b = by_engine[eng]
        tot_v += b["visits"]
        tot_l += b["leads"]
        tot_c += b["conversions"]
        tot_h += b["crawler_hits"]
        tot_r += b["revenue_usd"]
        if not math.isfinite(tot_r):
            raise ValueError("Aggregate total revenue_usd overflowed to non-finite value")
        if b["visits"]:
            try:
                lead_rate_pct = round((100 * b["leads"]) / b["visits"], 2)
            except OverflowError as exc:
                raise ValueError("lead_rate_pct out of range") from exc
        else:
            lead_rate_pct = None
        engines.append(
            {
                "engine": eng,
                "crawler_hits": b["crawler_hits"],
                "crawler_blocked": b["crawler_blocked"],
                "mention_rate_pct": b["mention_rate_pct"],
                "link_rate_pct": b["link_rate_pct"],
                "visits": b["visits"],
                "leads": b["leads"],
                "conversions": b["conversions"],
                "revenue_usd": round(b["revenue_usd"], 2),
                "lead_rate_pct": lead_rate_pct,
            }
        )
    result = {
        "ok": True,
        "totals": {
            "crawler_hits": tot_h,
            "visits": tot_v,
            "leads": tot_l,
            "conversions": tot_c,
            "revenue_usd": round(tot_r, 2),
        },
        "engines": engines,
    }
    if self_reported is not None:
        result["self_reported_reconciliation"] = _reconcile_self_reported(by_engine, self_reported)
    return result
