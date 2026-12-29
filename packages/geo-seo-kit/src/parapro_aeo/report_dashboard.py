"""Build a self-contained executive dashboard from local geo-seo JSON reports."""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import pathlib
import re
import sys
import unicodedata
from html import escape
from typing import Any

from .common import distinct, is_linked, publish, validate_no_linked_ancestors
from .contract_validator import (
    SUPPORTED_DASHBOARD_FAMILIES,
    ContractValidationError,
    resolve_canonical_family,
    validate_artifact,
)
from .history import compute_history_trend
from .semantic_audit import _safe_json_for_script

DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 20 * 1024 * 1024
DEFAULT_TITLE = "GEO-SEO Executive Dashboard"
ALL_REPORT_TYPES = SUPPORTED_DASHBOARD_FAMILIES
DANGEROUS_KEYS = frozenset({"__proto__", "constructor", "prototype"})

# Only legacy reports without schema IDs need structural identification.
LEGACY_FINGERPRINTS = {
    "scoreboard": {"curve", "ai_search_trend", "known_search_updates"},
    "semantic-audit": {
        "scoring_backend",
        "pca",
        "cannibalization_pairs",
        "broken_cluster_link_gaps",
        "semantic_outliers",
        "pages",
    },
    "bot-logs": {"total_lines", "parsed_lines", "ai_search_bot_hits", "bots", "silent_block_alerts"},
    "watch": {"as_of", "drop_threshold_pct", "window_days", "anomaly_count", "items"},
    "attribution": {"conversion_metric", "ai_referred_totals", "engines", "top_landing_pages"},
    "prioritize": {"top_n", "total_candidates", "by_bucket", "top_actions"},
}


class ReportLoadError(ValueError):
    """Raised when an input JSON violates size limits, JSON rules, schema rules, or path safety."""


class UnrecognizedReportError(ReportLoadError):
    """Raised when an input JSON is well-formed but does not match any supported report type/schema."""


# Scrub only display metadata (source_file, --title and explicit file labels).
# Shared leaf pattern: matches either a multi-word filename with extension (e.g. `draft report.json`,
# `file (v2).json`, stopping cleanly before trailing prose like ` ready`), OR a single-word filename /
# directory token (preserving balanced parentheses like `file(1).json` while leaving outer prose `)`).
_LEAF_ATOM = r"[^\s/\\:<>\"|?*,;()\[\]]"
_LEAF_NOEXT_WORD = r"[^\s/\\:<>\"|?*,;()\[\].]+"
_LEAF_PAREN_GROUP = rf"\({_LEAF_ATOM}+(?:[ ]+{_LEAF_ATOM}+)*\)"
_EMBEDDED_LEAF_RE_PART = (
    rf"(?:(?:(?:{_LEAF_NOEXT_WORD}|{_LEAF_PAREN_GROUP})[ ]+)+"
    rf"(?:{_LEAF_NOEXT_WORD}|{_LEAF_PAREN_GROUP})\.[A-Za-z0-9]{{1,10}}"
    rf"|{_LEAF_ATOM}*(?:{_LEAF_PAREN_GROUP}{_LEAF_ATOM}*)*)"
)
# Directory segments allow `,`, `;`, `'`, `&`, `()`, Unicode, and spaces (single or repeated) inside
# multi-word directory names (e.g., `Doe, Jane`, `Smith;Jane`, `Client  East`, `QA (East)`),
# while refusing trailing `,` or `;` immediately before a path separator so adjacent comma/semicolon-separated
# paths do not merge across separators.
_DIR_TOKEN = r"[^\s/\\:<>\"|?*]+"
# 1) file:// URIs (Unix or Windows drive, supports spaces, commas, semicolons, apostrophes, ampersands, Unicode)
_FILE_URI_RE = re.compile(
    r"(?i)file://(?:localhost)?(?:/[A-Za-z]:)?/"
    rf"(?:{_DIR_TOKEN}(?:[ ]+{_DIR_TOKEN})*(?<![,;])[\\/])*"
    rf"{_EMBEDDED_LEAF_RE_PART}"
)
# 2) Windows drive paths (C:\... or C:/..., supports spaces, commas, semicolons, apostrophes, ampersands, Unicode)
_WIN_EMBEDDED_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_/\\])[A-Za-z]:(?:\\|/(?!/))"
    rf"(?:{_DIR_TOKEN}(?:[ ]+{_DIR_TOKEN})*(?<![,;])[\\/]+)*"
    rf"{_EMBEDDED_LEAF_RE_PART}"
)
# 3) UNC / SMB paths: BOTH \\fileserver\share\... AND //fileserver/share/... (never matches http://)
_UNC_BS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/\\])\\\\[^\\/\s\"<>\r\n\t]+[\\/]+"
    rf"(?:{_DIR_TOKEN}(?:[ ]+{_DIR_TOKEN})*(?<![,;])[\\/]+)*"
    rf"{_EMBEDDED_LEAF_RE_PART}"
)
_UNC_FS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/\\])//[^\\/\s\"<>\r\n\t]+/"
    rf"(?:{_DIR_TOKEN}(?:[ ]+{_DIR_TOKEN})*(?<![,;])/)*"
    rf"{_EMBEDDED_LEAF_RE_PART}"
)
# 4) Universal root-dir-agnostic Unix multi-segment path (NO allowlist of root dirs, NO https:// early return!)
# Matches ANY non-whitespace character except `/ \ : < > " | ? *` in directory segments (handling ALL Unicode
# word/combining chars, commas `Doe, Jane`, semicolons `Smith;Jane`, apostrophes `O'Neil`, ampersands `R&D`,
# parentheses `QA (East)`, CJK `東京/顧客/報告.json`, spaces `Client  East` / `Secret Client`, etc.) while
# stopping cleanly before trailing prose and preserving outer prose wrappers like `(see /Users/O'Neil/draft.json)`.
_UNIX_EMBEDDED_PATH_RE = re.compile(
    r"(?<![\w./-])/(?!/)"
    rf"(?:{_DIR_TOKEN}(?:[ ]+{_DIR_TOKEN})*(?<![,;])/)+"
    rf"{_EMBEDDED_LEAF_RE_PART}"
)
_FILE_BASENAME_EXT_RE = re.compile(r"^[^\\/]+?\.[A-Za-z0-9]{1,10}$")

# Standalone absolute path detectors (applied structurally after NFC normalization)
_STANDALONE_WIN_PATH_RE = re.compile(r"^[A-Za-z]:(?:\\|/(?!/))")
_STANDALONE_UNC_BS_RE = re.compile(r"^\\\\[^\\/\s]+[\\/]")
_STANDALONE_UNC_FS_RE = re.compile(r"^//[^\\/\s]+/")
_STANDALONE_UNIX_PATH_RE = re.compile(r"^/[^/\s]")
_STANDALONE_DISALLOWED_RE = re.compile(r"(?i)(?:https?://|[\r\n\t|<>\"?*])")
_STANDALONE_SECOND_PATH_RE = re.compile(r"(?:\s|[,;])(?:/|\\\\|[A-Za-z]:[\\/]|(?i:file://))")
_LEAF_EXT_FOLLOWED_BY_PROSE_RE = re.compile(r"\.[A-Za-z0-9]{1,10}\s")


def _is_standalone_local_path(text: str) -> bool:
    """Return True if `text` (already NFC-normalized and stripped) is a single standalone local path."""
    if not text or _STANDALONE_DISALLOWED_RE.search(text):
        return False
    if _STANDALONE_SECOND_PATH_RE.search(text):
        return False
    # Check that the final segment doesn't have prose trailing after a file extension (e.g. `draft.json (copy)`)
    leaf = re.split(r"[\\/]+", text.rstrip("/\\"))[-1]
    if _LEAF_EXT_FOLLOWED_BY_PROSE_RE.search(leaf):
        return False

    lower = text.lower()
    if lower.startswith("file://"):
        return "file://" not in lower[7:]
    if _STANDALONE_WIN_PATH_RE.match(text):
        return True
    if _STANDALONE_UNC_BS_RE.match(text):
        parts = [seg for seg in re.split(r"[\\/]+", text) if seg]
        return len(parts) >= 2
    if _STANDALONE_UNC_FS_RE.match(text):
        parts = [seg for seg in text.split("/") if seg]
        return len(parts) >= 2
    if _STANDALONE_UNIX_PATH_RE.match(text):
        parts = [seg for seg in text.split("/") if seg]
        return len(parts) >= 2
    return False


def _basename_from_path_str(raw: str) -> str:
    """Return a safe basename for a file path, or '[local-path]' for standalone directories."""
    s = raw.strip()
    if s.lower().startswith("file://"):
        s = re.sub(r"(?i)^file://(?:localhost)?", "", s)
    if not s or s.endswith(("/", "\\")):
        return "[local-path]"
    parts = [seg for seg in re.split(r"[\\/]+", s) if seg]
    if not parts:
        return "[local-path]"
    leaf = parts[-1]
    # Drive-only or bare directory without a file extension -> '[local-path]'
    if re.match(r"^[A-Za-z]:$", leaf):
        return "[local-path]"
    if _FILE_BASENAME_EXT_RE.match(leaf):
        return leaf
    return "[local-path]"


def _replace_embedded_local_path(m: re.Match[str]) -> str:
    raw = m.group(0)
    for trailing in (".", "'"):
        if raw.endswith(trailing) and _FILE_BASENAME_EXT_RE.match(re.split(r"[\\/]+", raw[:-1])[-1]):
            return _basename_from_path_str(raw[:-1]) + trailing
    return _basename_from_path_str(raw)


def _sanitize_local_path_value(val: str) -> str:
    """Universal, NFC-normalized, root-dir-agnostic path scrubber for display metadata fields ONLY.

    1. Normalizes Unicode input to NFC (`unicodedata.normalize("NFC", val)`) so NFD-decomposed
       paths (e.g. macOS HFS+/APFS `/équipe/élise/rapport.json`) normalize cleanly before path detection.
    2. When the metadata value IS a standalone absolute path (`file://...`, `C:\\...`, `\\\\server\\...`,
       `//server/...`, or leading `/` with `>= 2` segments and no `http(s)://`), extracts its basename
       structurally — handling ANY Unicode characters, commas (`Doe, Jane`), semicolons (`Smith;Jane`),
       apostrophes (`O'Neil`), ampersands (`R&D`), parentheses (`QA (East)`), and spaces.
    3. For embedded paths inside prose sentences (including mixed metadata like
       `https://example.com/a loaded from /Users/R&D/draft.json` or `Report /Users/Doe, Jane/draft.json ready`),
       replaces `file://` URIs, Windows drive paths, UNC/SMB paths, and ANY Unix multi-segment local path
       with its safe basename (or `[local-path]` for directories) while keeping `https://...` URLs intact.
    """
    if not isinstance(val, str):
        return val
    nfc = unicodedata.normalize("NFC", val)
    stripped = nfc.strip()
    if not stripped:
        return nfc
    if _is_standalone_local_path(stripped):
        return _basename_from_path_str(stripped)
    out = _FILE_URI_RE.sub(_replace_embedded_local_path, nfc)
    out = _WIN_EMBEDDED_PATH_RE.sub(_replace_embedded_local_path, out)
    out = _UNC_BS_PATH_RE.sub(_replace_embedded_local_path, out)
    out = _UNC_FS_PATH_RE.sub(_replace_embedded_local_path, out)
    out = _UNIX_EMBEDDED_PATH_RE.sub(_replace_embedded_local_path, out)
    return out


def _pick(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: row[key] for key in keys}


def _project_bing_ai(data):
    return {
        "summary": dict(data["summary"]),
        "queries": [_pick(r, "query", "citations", "intent", "topic", "citation_share_pct") for r in data["queries"]],
        "pages": [_pick(r, "page", "citations") for r in data["pages"]],
        "daily": [_pick(r, "date", "citations", "cited_pages") for r in data["daily"]],
        "topic_portfolio": [_pick(r, "topic", "topic_size", "sites_cited", "queries") for r in data["topic_portfolio"]],
        "warnings": list(data["warnings"]),
        "notes": list(data["notes"]),
    }


def _project_gsc_genai(data):
    metrics = ("clicks", "impressions", "ctr_pct")
    groups = data["query_groups"]
    return {
        "datasets": [_pick(d, "property", "platform", "search_type", "dimensions", *metrics) for d in data["datasets"]],
        "query_groups": groups and {
            "ranges": [_pick(r, "range", "groups", "impressions") for r in groups["ranges"]],
            "groups": [_pick(g, "group", "impressions", "impression_share_range") for g in groups["groups"]],
        },
        "branded": [_pick(b, "classification", *metrics) for b in data["branded"]],
        "gap": {
            "ran": data["gap"]["ran"],
            "summary": dict(data["gap"]["summary"]),
            "pages": [
                _pick(p, "page", "status", "action", "bing_citations", "ai_impressions", "organic_clicks", "organic_impressions")
                for p in data["gap"]["pages"]
            ],
        },
        "warnings": list(data["warnings"]),
        "notes": list(data["notes"]),
    }


def _project_decay(data):
    sm = data.get("summary")
    if not isinstance(sm, dict):
        raise ReportLoadError("content-decay missing required 'summary' object")
    for req_k in ("total_evaluated", "decay_flagged_count", "healthy_count"):
        if req_k not in sm or sm[req_k] is None:
            raise ReportLoadError(f"content-decay.summary missing required field {req_k!r}")
    if "reference_date" not in data or data["reference_date"] is None:
        raise ReportLoadError("content-decay missing required field 'reference_date'")
    if not isinstance(data.get("flagged"), list):
        raise ReportLoadError("content-decay missing required 'flagged' list")
    flagged_out = []
    for df in data["flagged"]:
        if not isinstance(df, dict):
            raise ReportLoadError("content-decay.flagged element must be an object")
        for req_df in ("target", "status", "baseline_clicks", "latest_clicks", "cumulative_delta_pct"):
            if req_df not in df or df[req_df] is None:
                raise ReportLoadError(f"content-decay.flagged element missing required field {req_df!r}")
        flagged_out.append(
            {
                k: df[k]
                for k in (
                    "target",
                    "url",
                    "status",
                    "baseline_clicks",
                    "latest_clicks",
                    "cumulative_delta_pct",
                    "click_change_pct",
                    "clicks_delta_pct",
                )
                if k in df
            }
        )
    return {
        "reference_date": data["reference_date"],
        "summary": {
            "total_evaluated": sm["total_evaluated"],
            "decay_flagged_count": sm["decay_flagged_count"],
            "healthy_count": sm["healthy_count"],
        },
        "flagged": flagged_out,
    }


def _project_retention(data):
    overall = data.get("overall")
    engs_raw = data.get("engines")
    if not isinstance(overall, dict) or not isinstance(engs_raw, dict):
        raise ReportLoadError("cohort-retention missing required 'overall' or 'engines' object")
    for req_top in ("reference_ts_utc", "included_users"):
        if req_top not in data or data[req_top] is None:
            raise ReportLoadError(f"cohort-retention missing required field {req_top!r}")
    for req_ov in ("users", "signups", "paid_users", "total_revenue_usd", "d7_retention_pct"):
        if req_ov not in overall:
            raise ReportLoadError(f"cohort-retention.overall missing required field {req_ov!r}")
    engs_out: dict[str, dict[str, Any]] = {}
    for ek, ev in engs_raw.items():
        if not isinstance(ev, dict):
            raise ReportLoadError(f"cohort-retention.engines[{ek!r}] must be an object")
        for req_ev in ("users", "signups", "paid_users", "total_revenue_usd", "d7_retention_pct"):
            if req_ev not in ev:
                raise ReportLoadError(
                    f"cohort-retention.engines[{ek!r}] missing required field {req_ev!r}"
                )
        engs_out[str(ek)] = {
            "users": ev["users"],
            "signups": ev["signups"],
            "paid_users": ev["paid_users"],
            "total_revenue_usd": ev["total_revenue_usd"],
            "d7_retention_pct": ev["d7_retention_pct"],
        }
    return {
        "reference_ts_utc": data["reference_ts_utc"],
        "included_users": data["included_users"],
        "overall": {
            "users": overall["users"],
            "signups": overall["signups"],
            "paid_users": overall["paid_users"],
            "total_revenue_usd": overall["total_revenue_usd"],
            "d7_retention_pct": overall["d7_retention_pct"],
        },
        "engines": engs_out,
    }


def _project_cro(data):
    sm = data.get("summary")
    if not isinstance(sm, dict):
        raise ReportLoadError("cro-audit missing required 'summary' object")
    for req_k in ("total_pages", "passed_pages", "failed_pages", "pass_rate_pct", "by_page_type"):
        if req_k not in sm or sm[req_k] is None:
            raise ReportLoadError(f"cro-audit.summary missing required field {req_k!r}")
    bpt_raw = sm["by_page_type"]
    if not isinstance(bpt_raw, dict):
        raise ReportLoadError("cro-audit.summary.by_page_type must be an object")
    bpt_out = {}
    for tk, tv in bpt_raw.items():
        if not isinstance(tv, dict):
            raise ReportLoadError(f"cro-audit.summary.by_page_type[{tk!r}] must be an object")
        for ik in ("total", "passed", "failed"):
            if ik not in tv or tv[ik] is None:
                raise ReportLoadError(
                    f"cro-audit.summary.by_page_type[{tk!r}] missing required field {ik!r}"
                )
        bpt_out[str(tk)] = {"total": tv["total"], "passed": tv["passed"], "failed": tv["failed"]}
    pages_out = [
        {
            "url": pg.get("url"),
            "page_type": pg.get("page_type"),
            "passed": pg.get("passed"),
            "findings": [
                {"code": fd["code"]}
                for fd in (pg.get("findings") or [])
                if isinstance(fd, dict) and "code" in fd
            ],
        }
        for pg in (data.get("pages") or [])
        if isinstance(pg, dict)
    ]
    return {
        "placement_model": data["placement_model"],
        "summary": {
            "total_pages": sm["total_pages"],
            "passed_pages": sm["passed_pages"],
            "failed_pages": sm["failed_pages"],
            "pass_rate_pct": sm["pass_rate_pct"],
            "by_page_type": bpt_out,
        },
        "pages": pages_out,
    }


def _project_ctr(data):
    jc = data.get("join_contract")
    sm = data.get("summary")
    if not isinstance(jc, dict) or not isinstance(sm, dict):
        raise ReportLoadError("ctr-audit missing required 'join_contract' or 'summary' object")
    for req_k in (
        "total_gsc_rows",
        "flagged_opportunities",
        "total_estimated_missed_clicks",
        "pages_audited",
        "pages_with_snippet_issues",
    ):
        if req_k not in sm or sm[req_k] is None:
            raise ReportLoadError(f"ctr-audit.summary missing required field {req_k!r}")
    cs = data.get("curve_source") or {}
    ws = data.get("widths_source") or {}
    opps_out = [
        {
            k: opp[k]
            for k in (
                "canonical_url",
                "query",
                "impressions",
                "actual_ctr",
                "actual_ctr_pct",
                "expected_ctr",
                "expected_ctr_pct",
                "estimated_missed_clicks",
                "flag_reasons",
            )
            if k in opp
        }
        for opp in (data.get("opportunities") or [])
        if isinstance(opp, dict)
    ]
    out_ctr: dict[str, Any] = {
        "join_contract": {"join_mode": jc["join_mode"]},
        "summary": {
            "total_gsc_rows": sm["total_gsc_rows"],
            "flagged_opportunities": sm["flagged_opportunities"],
            "total_estimated_missed_clicks": sm["total_estimated_missed_clicks"],
            "pages_audited": sm["pages_audited"],
            "pages_with_snippet_issues": sm["pages_with_snippet_issues"],
        },
        "opportunities": opps_out,
    }
    # Explicit file-path label metadata fields ONLY -> scrub with universal path scrubber.
    # Unknown nested fields (e.g. curve_source.private_note) are structurally DROPPED.
    if isinstance(cs.get("loaded_from"), str):
        out_ctr["curve_source"] = {"loaded_from": _sanitize_local_path_value(cs["loaded_from"])}
    if isinstance(ws.get("loaded_from"), str):
        out_ctr["widths_source"] = {"loaded_from": _sanitize_local_path_value(ws["loaded_from"])}
    return out_ctr


def _project_priorities(data):
    if not isinstance(data.get("by_bucket"), dict) or not isinstance(data.get("top_actions"), list):
        raise ReportLoadError("prioritize missing required 'by_bucket' or 'top_actions'")
    by_bucket = {str(k): v for k, v in data["by_bucket"].items()}
    actions_out = [
        {
            k: act[k]
            for k in (
                "bucket",
                "target",
                "code",
                "recommended_action",
                "title",
                "summary",
                "action",
                "why_it_matters",
                "priority_score",
                "score",
                "impact_score",
            )
            if k in act
        }
        for act in data["top_actions"]
        if isinstance(act, dict)
    ]
    return {
        "by_bucket": by_bucket,
        "top_actions": actions_out,
    }


def _project_attribution(data):
    if not isinstance(data.get("engines"), list) or not isinstance(data.get("top_landing_pages"), list):
        raise ReportLoadError("attribution missing required 'engines' or 'top_landing_pages' list")
    engines_out = []
    for eng in data["engines"]:
        if not isinstance(eng, dict):
            raise ReportLoadError("attribution.engines element must be an object")
        for req_k in ("engine", "crawler_hits", "visits", "leads", "conversions", "revenue_usd"):
            if req_k not in eng or eng[req_k] is None:
                raise ReportLoadError(f"attribution.engines element missing required field {req_k!r}")
        engines_out.append(
            {
                "engine": eng["engine"],
                "crawler_hits": eng["crawler_hits"],
                "visits": eng["visits"],
                "leads": eng["leads"],
                "conversions": eng["conversions"],
                "revenue_usd": eng["revenue_usd"],
            }
        )
    landing_out = []
    for lp in data["top_landing_pages"]:
        if not isinstance(lp, dict):
            raise ReportLoadError("attribution.top_landing_pages element must be an object")
        for req_k in ("visits", "leads", "conversions", "revenue_usd"):
            if req_k not in lp or lp[req_k] is None:
                raise ReportLoadError(
                    f"attribution.top_landing_pages element missing required field {req_k!r}"
                )
        lp_proj: dict[str, Any] = {
            "visits": lp["visits"],
            "leads": lp["leads"],
            "conversions": lp["conversions"],
            "revenue_usd": lp["revenue_usd"],
        }
        if "path" in lp:
            lp_proj["path"] = lp["path"]
        if "url" in lp:
            lp_proj["url"] = lp["url"]
        landing_out.append(lp_proj)
    return {
        "engines": engines_out,
        "top_landing_pages": landing_out,
    }


def _project_watch(data):
    for req_k in ("as_of", "ok_count", "waiting_count", "anomaly_count", "items"):
        if req_k not in data or data[req_k] is None:
            raise ReportLoadError(f"watch missing required field {req_k!r}")
    if not isinstance(data["items"], list):
        raise ReportLoadError("watch.items must be a list")
    items_out: list[dict[str, Any]] = []
    for it in data["items"]:
        if not isinstance(it, dict):
            continue
        row = {
            k: it[k]
            for k in ("url", "id", "status", "verdict", "clicks_delta_pct", "recommendation")
            if k in it
        }
        tc = it.get("traffic_check")
        if isinstance(tc, dict):
            row["traffic_check"] = {
                k: tc[k] for k in ("status", "clicks_delta_pct", "recommendation") if k in tc
            }
        items_out.append(row)
    return {
        "as_of": data["as_of"],
        "ok_count": data["ok_count"],
        "waiting_count": data["waiting_count"],
        "anomaly_count": data["anomaly_count"],
        "items": items_out,
    }


def _project_logs(data):
    for req_k in ("total_lines", "parsed_lines", "ai_search_bot_hits", "bots", "silent_block_alerts"):
        if req_k not in data or data[req_k] is None:
            raise ReportLoadError(f"bot-logs missing required field {req_k!r}")
    bots = data["bots"]
    if isinstance(bots, list):
        bots_out: Any = []
        for b in bots:
            if not isinstance(b, dict) or "hits" not in b or b["hits"] is None:
                raise ReportLoadError("bot-logs.bots element missing required 'hits'")
            b_proj = {k: b[k] for k in ("bot", "name", "role", "hits", "blocked_hits") if k in b}
            if isinstance(b.get("top_paths"), list):
                b_proj["top_paths"] = [
                    {"path": tp["path"], "hits": tp["hits"]}
                    for tp in b["top_paths"]
                    if isinstance(tp, dict) and "path" in tp and "hits" in tp
                ]
            bots_out.append(b_proj)
    elif isinstance(bots, dict):
        bots_out = {}
        for k, v in bots.items():
            if type(v) is int:
                bots_out[str(k)] = v
            elif isinstance(v, dict):
                if "hits" not in v or v["hits"] is None:
                    raise ReportLoadError(f"bot-logs.bots[{k!r}] missing required 'hits'")
                b_proj = {"hits": v["hits"]}
                if isinstance(v.get("top_paths"), list):
                    b_proj["top_paths"] = [
                        {"path": tp["path"], "hits": tp["hits"]}
                        for tp in v["top_paths"]
                        if isinstance(tp, dict) and "path" in tp and "hits" in tp
                    ]
                bots_out[str(k)] = b_proj
            else:
                raise ReportLoadError(f"bot-logs.bots[{k!r}] must be int or object")
    else:
        raise ReportLoadError("bot-logs.bots must be list or object")
    alerts_out = [
        al
        if isinstance(al, str)
        else {
            k: al[k]
            for k in (
                "bot",
                "role",
                "path",
                "reason",
                "message",
                "blocked_hits",
                "blocked_rate_pct",
                "severity",
            )
            if k in al
        }
        for al in data["silent_block_alerts"]
        if isinstance(al, (str, dict))
    ]
    top_crawled_out = [
        {"path": tp["path"], "hits": tp["hits"]}
        for tp in (data.get("top_crawled_paths") or [])
        if isinstance(tp, dict) and "path" in tp and "hits" in tp
    ]
    hallucinated_out = [
        hp if isinstance(hp, str) else {"path": hp["path"], "hits": hp["hits"]}
        for hp in (data.get("hallucinated_404_paths") or [])
        if isinstance(hp, str) or (isinstance(hp, dict) and "path" in hp and "hits" in hp)
    ]
    return {
        "total_lines": data["total_lines"],
        "parsed_lines": data["parsed_lines"],
        "ai_search_bot_hits": data["ai_search_bot_hits"],
        "bots": bots_out,
        "silent_block_alerts": alerts_out,
        "top_crawled_paths": top_crawled_out,
        "hallucinated_404_paths": hallucinated_out,
    }


def _project_semantic(data):
    sm = data.get("summary")
    pca = data.get("pca")
    if (
        not isinstance(sm, dict)
        or not isinstance(pca, dict)
        or not isinstance(pca.get("coordinates"), list)
    ):
        raise ReportLoadError("semantic-audit missing required 'summary' or 'pca.coordinates'")
    is_approx = data.get("approximate") is True or sm.get("approximate") is True
    for req_k in ("total_pages", "semantic_outlier_count"):
        if req_k not in sm or sm[req_k] is None:
            raise ReportLoadError(f"semantic-audit.summary missing required field {req_k!r}")
    for req_k in ("cannibalization_pair_count", "broken_cluster_link_gap_count"):
        if req_k not in sm or (not is_approx and sm[req_k] is None):
            raise ReportLoadError(f"semantic-audit.summary missing required field {req_k!r}")
    coords_out = [
        {k: c[k] for k in ("url", "title", "pc1", "pc2", "x", "y") if k in c}
        for c in pca["coordinates"]
        if isinstance(c, dict)
    ]
    outs_out = [
        {"url": o["url"]}
        for o in (data.get("semantic_outliers") or [])
        if isinstance(o, dict) and "url" in o
    ]
    pages_out = [
        {k: pg[k] for k in ("url", "category", "disposition") if k in pg}
        for pg in (data.get("pages") or [])
        if isinstance(pg, dict)
    ]
    return {
        "summary": {
            "total_pages": sm["total_pages"],
            "cannibalization_pair_count": sm["cannibalization_pair_count"],
            "broken_cluster_link_gap_count": sm["broken_cluster_link_gap_count"],
            "semantic_outlier_count": sm["semantic_outlier_count"],
        },
        "pca": {"coordinates": coords_out},
        "semantic_outliers": outs_out,
        "pages": pages_out,
    }


def _project_scoreboard(data):
    curve = data.get("curve")
    if not isinstance(curve, dict) or not isinstance(curve.get("weeks"), list):
        raise ReportLoadError("scoreboard missing required 'curve.weeks' list")
    weeks_out = [
        {k: wk[k] for k in ("week", "start_date", "non_brand_clicks", "clicks") if k in wk}
        for wk in curve["weeks"]
        if isinstance(wk, dict)
    ]
    out_sb: dict[str, Any] = {"curve": {"weeks": weeks_out}}
    tracks = data.get("tracks")
    if isinstance(tracks, dict):
        tr_out: dict[str, Any] = {}
        if "ok" in tracks:
            tr_out["ok"] = tracks["ok"]
        for tk in ("track_1", "track_2", "track_3", "track_4"):
            tb = tracks.get(tk)
            if isinstance(tb, dict):
                for req_tk in ("pages_count", "clicks", "impressions"):
                    if req_tk not in tb or tb[req_tk] is None:
                        raise ReportLoadError(f"scoreboard.tracks.{tk} missing required field {req_tk!r}")
                tr_out[tk] = {
                    k: tb[k] for k in ("pages_count", "clicks", "impressions", "ctr_pct") if k in tb
                }
        out_sb["tracks"] = tr_out
    return out_sb


def _project_history(data):
    brands_raw = data.get("brands")
    if not isinstance(brands_raw, list):
        raise ReportLoadError("history missing required 'brands' list")
    if "total_snapshots" not in data or data["total_snapshots"] is None:
        raise ReportLoadError("history missing required 'total_snapshots'")
    brands_out: list[dict[str, Any]] = []
    for br in brands_raw:
        if not isinstance(br, dict):
            raise ReportLoadError("history.brands element must be an object")
        if "snapshot_count" not in br or br["snapshot_count"] is None:
            raise ReportLoadError("history.brands element missing required 'snapshot_count'")
        metrics_out: dict[str, dict[str, Any]] = {}
        for mk, info in (br.get("metrics") or {}).items():
            if not isinstance(info, dict):
                continue
            metrics_out[str(mk)] = {
                k: info[k]
                for k in (
                    "observations",
                    "baseline_value",
                    "latest_value",
                    "period_delta",
                    "cumulative_delta",
                    "direction",
                )
                if k in info
            }
        snaps_out: list[dict[str, Any]] = []
        for s in br.get("snapshots") or []:
            if not isinstance(s, dict):
                continue
            sm = s.get("metrics")
            snaps_out.append(
                {
                    "date": s.get("date"),
                    "metrics": {str(k): v for k, v in sm.items()} if isinstance(sm, dict) else {},
                }
            )
        brands_out.append(
            {
                "brand": br["brand"],
                "first_date": br.get("first_date"),
                "latest_date": br.get("latest_date"),
                "snapshot_count": br["snapshot_count"],
                "metrics": metrics_out,
                "snapshots": snaps_out,
            }
        )
    return {
        "brand_count": len(brands_out),
        "total_snapshots": data["total_snapshots"],
        "brands": brands_out,
    }


def _project_for_dashboard(family: str, data: dict[str, Any]) -> dict[str, Any]:
    """Explicit per-family display-model projection containing ONLY allowlisted UI fields.

    Unknown nested fields (e.g., `curve_source.private_note`) are structurally dropped and
    NEVER serialized into HTML. Report payload data values (URLs, paths, queries, titles)
    are NOT passed through local-path regexes so legitimate web paths (`/home/features`,
    `/media/press-kit.pdf`, `/dev/api-reference`, `how to mount /dev/sda1 on /mnt/data`)
    render 100% uncorrupted.
    """
    if family == "history":
        return _project_history(data)

    if family == "scoreboard":
        return _project_scoreboard(data)

    if family == "semantic-audit":
        return _project_semantic(data)

    if family == "bot-logs":
        return _project_logs(data)

    if family == "watch":
        return _project_watch(data)

    if family == "attribution":
        return _project_attribution(data)

    if family == "prioritize":
        return _project_priorities(data)

    if family == "ctr-audit":
        return _project_ctr(data)

    if family == "cro-audit":
        return _project_cro(data)

    if family == "cohort-retention":
        return _project_retention(data)

    if family == "content-decay":
        return _project_decay(data)

    if family == "bing-ai":
        return _project_bing_ai(data)

    if family == "gsc-genai":
        return _project_gsc_genai(data)

    raise ReportLoadError(f"Unsupported report family for dashboard projection: {family!r}")


def _strip_dangerous_keys(obj: dict[str, Any]) -> dict[str, Any]:
    """JSON object hook applied to every dictionary, including nested objects."""
    for key in DANGEROUS_KEYS:
        obj.pop(key, None)
    return obj


def _reject_nan_constant(val: str) -> Any:
    raise ReportLoadError(f"Invalid JSON numeric constant: {val}")


def normalize_history_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert a validated ledger to the trend shape used by the dashboard."""
    if "brands" in payload:
        return payload
    if not payload["entries"]:
        return {
            "ok": True,
            "schema": payload["schema"],
            "brand_filter": None,
            "brand_count": 0,
            "total_snapshots": 0,
            "brands": [],
            "normalized_from_ledger": True,
        }
    trend = compute_history_trend(payload)
    trend["normalized_from_ledger"] = True
    return trend


def detect_report_type(payload: Any) -> str:
    """Identify and validate one report. Explicit schemas always take precedence."""
    if not isinstance(payload, dict):
        raise ReportLoadError(f"Expected top-level JSON object, got {type(payload).__name__}")

    if "schema" in payload:
        schema = payload["schema"]
        if not isinstance(schema, str) or not schema.strip():
            raise ReportLoadError(f"Invalid report schema: {schema!r}")
        try:
            family = resolve_canonical_family(schema)
        except ContractValidationError as exc:
            raise UnrecognizedReportError(f"Unsupported report schema {schema!r}") from exc
        if family not in SUPPORTED_DASHBOARD_FAMILIES:
            raise UnrecognizedReportError(f"Unsupported report schema {schema!r}")
    else:
        matches = [name for name, keys in LEGACY_FINGERPRINTS.items() if keys <= payload.keys()]
        if len(matches) > 1:
            raise ReportLoadError(f"Ambiguous report JSON matched multiple types: {matches}")
        if not matches:
            raise UnrecognizedReportError(
                f"Unrecognized report JSON structure (top keys: {sorted(payload)[:12]})"
            )
        family = matches[0]

    validate_artifact(family, payload)
    return family


def _walk_json_files_safe(root: pathlib.Path) -> list[pathlib.Path]:
    """Deterministically collect `.json` files under `root`, rejecting any symlink/junction BEFORE descending."""
    collected: list[pathlib.Path] = []

    def _visit(current: pathlib.Path) -> None:
        try:
            children = sorted(current.iterdir(), key=lambda x: x.name)
        except OSError as exc:
            raise ReportLoadError(f"Failed to list directory {current}: {exc}") from exc
        for child in children:
            if is_linked(child):
                raise ReportLoadError(f"Refusing linked path inside input directory: {child}")
            if child.is_dir():
                _visit(child)
            elif child.is_file() and child.suffix.lower() == ".json":
                collected.append(child)

    _visit(root)
    collected.sort(key=lambda x: x.relative_to(root).as_posix())
    return collected


def expand_input_paths(inputs: list[pathlib.Path | str]) -> list[pathlib.Path]:
    """Expand file and directory inputs into a deterministic sorted list of JSON files.

    Validates EVERY ancestor component from filesystem root down to each input path
    BEFORE checking `is_dir()`, traversing directories, or reading any file.
    """
    if not inputs:
        raise ReportLoadError("At least one input JSON file or directory is required")

    expanded: list[pathlib.Path] = []
    seen_resolved: set[pathlib.Path] = set()

    for raw in inputs:
        p = validate_no_linked_ancestors(raw, role="input")
        if p.is_dir():
            dir_jsons = _walk_json_files_safe(p)
            if not dir_jsons:
                raise ReportLoadError(f"Input directory contains no .json files: {p}")
            for jf in dir_jsons:
                res = jf.resolve()
                if res not in seen_resolved:
                    seen_resolved.add(res)
                    expanded.append(jf)
        elif p.is_file():
            res = p.resolve()
            if res not in seen_resolved:
                seen_resolved.add(res)
                expanded.append(p)
        else:
            raise ReportLoadError(f"Input path not found: {p}")

    return expanded


def load_report_inputs(
    paths: list[pathlib.Path | str],
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    on_duplicate: str = "error",
    ignore_unrecognized: bool = False,
) -> dict[str, dict[str, Any]]:
    """Expand files/directories, enforce size caps, sanitize, normalize, and detect report types.

    Args:
        paths: List of JSON files and/or directories to expand deterministically.
        max_file_bytes: Per-file byte cap checked before parsing (default 5 MiB).
        max_total_bytes: Total byte cap across all loaded files (default 20 MiB).
        on_duplicate: Duplicate report-type policy:
            - "error" (default): fail closed with ReportLoadError.
            - "first": keep first file in deterministic expanded order.
            - "last": keep last file in deterministic expanded order.
        ignore_unrecognized: If False (default), fail closed on unrecognized/incompatible
            JSON files (e.g. cohort-history.json). If True, skip them cleanly.
    """
    if on_duplicate not in ("error", "first", "last"):
        raise ValueError(
            f"Invalid on_duplicate policy {on_duplicate!r}; expected 'error', 'first', or 'last'"
        )

    expanded = expand_input_paths(paths)
    total_bytes = 0
    detected: dict[str, dict[str, Any]] = {}

    for p in expanded:
        size = p.stat().st_size
        if size > max_file_bytes:
            raise ReportLoadError(
                f"Input file {p.name} size ({size} bytes) exceeds per-file cap ({max_file_bytes} bytes)"
            )
        total_bytes += size
        if total_bytes > max_total_bytes:
            raise ReportLoadError(
                f"Total input size ({total_bytes} bytes) exceeds total cap ({max_total_bytes} bytes)"
            )

        # Bound the read even if the file grows after the size check.
        with p.open("rb") as stream:
            raw_bytes = stream.read(size + 1)
        if len(raw_bytes) != size:
            raise ReportLoadError(f"Input file {p.name} changed size while being read")
        try:
            cleaned = json.loads(
                raw_bytes.decode("utf-8"),
                parse_constant=_reject_nan_constant,
                object_hook=_strip_dangerous_keys,
            )
        except (ValueError, RecursionError) as exc:
            raise ReportLoadError(f"Failed to parse JSON in {p.name}: {exc}") from exc

        try:
            rtype = detect_report_type(cleaned)
        except UnrecognizedReportError:
            if ignore_unrecognized:
                continue
            raise

        if rtype == "history":
            cleaned = normalize_history_payload(cleaned)

        if rtype in detected:
            if on_duplicate == "error":
                raise ReportLoadError(
                    f"Duplicate report type {rtype!r} supplied "
                    f"(first: {detected[rtype]['source_file']}, second: {p.name})"
                )
            if on_duplicate == "first":
                continue
            # on_duplicate == "last" -> overwrite deterministically

        detected[rtype] = {
            "source_file": p.name,
            "size_bytes": len(raw_bytes),
            "data": cleaned,
        }

    if not detected:
        raise ReportLoadError("No recognized geo-seo report JSON files were loaded")

    return detected


def sha256_csp_hash(content: str) -> str:
    """Compute exact W3C CSP3 'sha256-<base64>' token over UTF-8 text."""
    digest = hashlib.sha256(content.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


def publish_file_atomic(
    out_path: pathlib.Path | str,
    content: str,
    *,
    input_paths: list[pathlib.Path | str] | tuple[pathlib.Path | str, ...] = (),
) -> pathlib.Path:
    """Check output ancestry and input collisions before staging any HTML."""
    target = validate_no_linked_ancestors(out_path, role="output")
    if target.is_dir():
        raise ReportLoadError(f"Output path is a directory: {target}")
    for raw in input_paths:
        source = validate_no_linked_ancestors(raw, role="input")
        distinct(source, target)
        if source.is_dir():
            for child in _walk_json_files_safe(source):
                distinct(child, target)

    target.parent.mkdir(parents=True, exist_ok=True)
    validate_no_linked_ancestors(target, role="output")
    publish({target: content})
    return target


DASHBOARD_CSS = """
:root {
  --bg: #0f172a;
  --surface: #1e293b;
  --surface-alt: #273449;
  --border: #334155;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --ok: #22c55e;
  --warn: #f59e0b;
  --danger: #ef4444;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
.wrap {
  max-width: 1200px;
  margin: 0 auto;
  padding: 24px 20px 48px;
}
.header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 12px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 16px;
  margin-bottom: 20px;
}
.header h1 { margin: 0; font-size: 1.5rem; letter-spacing: 0.01em; }
.meta { color: var(--muted); font-size: 0.875rem; }
.tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 20px;
}
.tab-btn {
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 12px;
  cursor: pointer;
  font-size: 0.85rem;
}
.tab-btn.missing {
  color: var(--muted);
  border-style: dashed;
}
.tab-btn.active {
  background: var(--accent);
  color: #0b1120;
  border-color: var(--accent);
  font-weight: 600;
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
  margin-bottom: 24px;
}
.kpi-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px;
}
.kpi-label { color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }
.kpi-value { font-size: 1.5rem; font-weight: 700; margin-top: 4px; }
.kpi-value.kpi-missing { font-size: 1.05rem; color: var(--muted); font-weight: 600; }
.section {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 18px;
  margin-bottom: 20px;
}
.section.section-missing {
  border-style: dashed;
  opacity: 0.88;
}
.section.hidden { display: none; }
.section h2 {
  margin: 0 0 12px;
  font-size: 1.12rem;
  display: flex;
  align-items: center;
  gap: 10px;
}
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 0.75rem;
  background: var(--surface-alt);
  color: var(--accent);
  border: 1px solid var(--border);
}
.badge.ok { color: var(--ok); }
.badge.warn { color: var(--warn); }
.badge.danger { color: var(--danger); }
.badge.not-supplied { color: var(--warn); border-color: var(--warn); }
.chart-box {
  background: #0b1220;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  margin: 12px 0;
  overflow-x: auto;
}
svg.chart { display: block; max-width: 100%; height: auto; }
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.86rem;
  margin-top: 10px;
}
th, td {
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
  word-break: break-word;
}
th { color: var(--muted); font-weight: 600; background: var(--surface-alt); }
.note { color: var(--muted); font-size: 0.84rem; margin: 6px 0; }
"""

DASHBOARD_JS = """
(function () {
  "use strict";
  var SVG_NS = document.getElementById("chart-template").content.firstElementChild.namespaceURI;
  var ALL_TYPES = __REPORT_TYPES__;
  var HISTORY_PRIORITY_METRICS = [
    { key: "gsc_web_clicks", label: "GSC Web Clicks" },
    { key: "llm_mention_rate_pct", label: "LLM Mention Rate (%)" },
    { key: "bot_crawler_hits", label: "AI Bot Crawler Hits" },
    { key: "bing_ai_citations", label: "Bing AI Citations" },
    { key: "gsc_ai_clicks", label: "GSC AI Clicks" },
    { key: "attributed_ai_visits", label: "Attributed AI Visits" }
  ];

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function svgEl(tag, attrs, text) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        node.setAttribute(keys[i], String(attrs[keys[i]]));
      }
    }
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function buildTable(headers, rows) {
    var table = el("table");
    var thead = el("thead");
    var htr = el("tr");
    for (var i = 0; i < headers.length; i++) {
      htr.appendChild(el("th", "", headers[i]));
    }
    thead.appendChild(htr);
    table.appendChild(thead);
    var tbody = el("tbody");
    for (var r = 0; r < rows.length; r++) {
      var tr = el("tr");
      for (var c = 0; c < rows[r].length; c++) {
        tr.appendChild(el("td", "", rows[r][c]));
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    return table;
  }

  function isFiniteNum(v) {
    return typeof v === "number" && isFinite(v);
  }

  function fmtNum(v) {
    return isFiniteNum(v) ? String(v) : "-";
  }

  function fmtPct(v) {
    return isFiniteNum(v) ? (String(v) + "%") : "-";
  }

  function appendTable(sec, headers, items, toRow) {
    if (items.length) sec.appendChild(buildTable(headers, items.map(toRow)));
  }

  function appendNotes(sec, d) {
    d.warnings.concat(d.notes).forEach(function (text) { sec.appendChild(el("p", "note", text)); });
  }

  function fmtUsd(v) {
    return isFiniteNum(v) ? ("$" + String(v)) : "-";
  }

  function buildBarChart(items, labelKey, valueKey, colorHex, titleText) {
    var validItems = [];
    for (var vi = 0; vi < items.length && validItems.length < 10; vi++) {
      var rawV = items[vi] ? items[vi][valueKey] : undefined;
      if (isFiniteNum(rawV)) validItems.push(items[vi]);
    }
    var w = 680;
    var barH = 22;
    var gap = 8;
    var topPad = 24;
    var leftPad = 190;
    var rightPad = 60;
    var count = validItems.length;
    var h = topPad + Math.max(count, 1) * (barH + gap) + 12;
    var svg = svgEl("svg", { class: "chart", viewBox: "0 0 " + w + " " + h, width: w, height: h, role: "img", "aria-label": titleText });
    svg.appendChild(svgEl("text", { x: 8, y: 16, fill: "#94a3b8", "font-size": 12 }, titleText));
    if (!count) {
      svg.appendChild(svgEl("text", { x: 16, y: topPad + 16, fill: "#94a3b8", "font-size": 11 }, "No numeric data points"));
    } else {
      var maxV = 1;
      for (var i = 0; i < count; i++) {
        var v = validItems[i][valueKey];
        if (v > maxV) maxV = v;
      }
      var plotW = w - leftPad - rightPad;
      for (var j = 0; j < count; j++) {
        var it = validItems[j];
        var val = it[valueKey];
        var y = topPad + j * (barH + gap);
        var lbl = String(it[labelKey] || "").slice(0, 28);
        svg.appendChild(svgEl("text", { x: leftPad - 8, y: y + 15, fill: "#e2e8f0", "font-size": 11, "text-anchor": "end" }, lbl));
        var bw = Math.max(2, Math.round((val / maxV) * plotW));
        svg.appendChild(svgEl("rect", { x: leftPad, y: y, width: bw, height: barH, rx: 3, fill: colorHex }));
        svg.appendChild(svgEl("text", { x: leftPad + bw + 6, y: y + 15, fill: "#cbd5e1", "font-size": 11 }, String(val)));
      }
    }
    var box = el("div", "chart-box");
    box.appendChild(svg);
    return box;
  }

  function buildLineChart(points, titleText) {
    var w = 680, h = 200, padL = 56, padR = 36, padT = 36, padB = 30;
    var svg = svgEl("svg", { class: "chart", viewBox: "0 0 " + w + " " + h, width: w, height: h, role: "img", "aria-label": titleText });
    svg.appendChild(svgEl("text", { x: 8, y: 16, fill: "#94a3b8", "font-size": 12 }, titleText));
    if (!points.length) {
      svg.appendChild(svgEl("text", { x: padL, y: 96, fill: "#94a3b8", "font-size": 12 }, "No time-series points"));
    } else {
      var minY = points[0].y, maxY = points[0].y;
      for (var i = 1; i < points.length; i++) {
        if (points[i].y < minY) minY = points[i].y;
        if (points[i].y > maxY) maxY = points[i].y;
      }
      var yFloor = minY === maxY ? Math.max(0, minY - 1) : minY;
      var yCeil = minY === maxY ? maxY + 1 : maxY;
      var plotW = w - padL - padR, plotH = h - padT - padB;
      svg.appendChild(svgEl("text", { x: padL - 8, y: padT + 4, fill: "#94a3b8", "font-size": 10, "text-anchor": "end" }, String(maxY)));
      svg.appendChild(svgEl("text", { x: padL - 8, y: padT + plotH + 4, fill: "#94a3b8", "font-size": 10, "text-anchor": "end" }, String(minY)));
      var dParts = [];
      for (var j = 0; j < points.length; j++) {
        var px = padL + (points.length === 1 ? plotW / 2 : (j / (points.length - 1)) * plotW);
        var py = padT + plotH - ((points[j].y - yFloor) / (yCeil - yFloor)) * plotH;
        dParts.push((j === 0 ? "M" : "L") + px.toFixed(1) + " " + py.toFixed(1));
        svg.appendChild(svgEl("circle", {
          cx: px.toFixed(1),
          cy: py.toFixed(1),
          r: 4,
          fill: "#38bdf8",
          "data-label": String(points[j].label),
          "data-value": String(points[j].y)
        }));
        svg.appendChild(svgEl("text", {
          class: "point-value",
          x: px.toFixed(1),
          y: Math.max(padT - 6, py - 9).toFixed(1),
          fill: "#e2e8f0",
          "font-size": 11,
          "text-anchor": "middle"
        }, String(points[j].y)));
        svg.appendChild(svgEl("text", {
          x: px.toFixed(1),
          y: h - 8,
          fill: "#94a3b8",
          "font-size": 10,
          "text-anchor": "middle"
        }, String(points[j].label).slice(0, 10)));
      }
      svg.insertBefore(svgEl("path", { d: dParts.join(" "), fill: "none", stroke: "#38bdf8", "stroke-width": 2 }), svg.childNodes[1]);
    }
    var box = el("div", "chart-box");
    box.appendChild(svg);
    return box;
  }

  function buildScatterChart(coords, titleText) {
    var w = 680, h = 220, pad = 34;
    var svg = svgEl("svg", { class: "chart", viewBox: "0 0 " + w + " " + h, width: w, height: h, role: "img", "aria-label": titleText });
    svg.appendChild(svgEl("text", { x: 8, y: 16, fill: "#94a3b8", "font-size": 12 }, titleText));
    if (coords.length) {
      var minX = coords[0].x, maxX = coords[0].x, minY = coords[0].y, maxY = coords[0].y;
      for (var i = 1; i < coords.length; i++) {
        if (coords[i].x < minX) minX = coords[i].x;
        if (coords[i].x > maxX) maxX = coords[i].x;
        if (coords[i].y < minY) minY = coords[i].y;
        if (coords[i].y > maxY) maxY = coords[i].y;
      }
      if (maxX === minX) maxX = minX + 1;
      if (maxY === minY) maxY = minY + 1;
      for (var j = 0; j < coords.length; j++) {
        var c = coords[j];
        var cx = pad + ((c.x - minX) / (maxX - minX)) * (w - 2 * pad);
        var cy = pad + (1 - (c.y - minY) / (maxY - minY)) * (h - 2 * pad);
        var circle = svgEl("circle", { cx: cx.toFixed(1), cy: cy.toFixed(1), r: 5, fill: c.outlier ? "#ef4444" : "#38bdf8", opacity: "0.85" });
        circle.appendChild(svgEl("title", null, String(c.label || "")));
        svg.appendChild(circle);
      }
    }
    var box = el("div", "chart-box");
    box.appendChild(svg);
    return box;
  }

  function formatCtrValue(row, fracKey, pctKey) {
    if (row[fracKey] !== undefined && row[fracKey] !== null) {
      return (Number(row[fracKey]) * 100).toFixed(2) + "%";
    }
    if (row[pctKey] !== undefined && row[pctKey] !== null) {
      return Number(row[pctKey]).toFixed(2) + "%";
    }
    return "-";
  }

  function renderMissingSection(type) {
    var sec = el("section", "section section-missing");
    sec.setAttribute("data-section", type);
    sec.setAttribute("data-status", "not-supplied");
    var h2 = el("h2", "", type);
    h2.appendChild(el("span", "badge not-supplied", "Not supplied"));
    sec.appendChild(h2);
    sec.appendChild(el("p", "note", "No " + type + " JSON artifact was supplied for this dashboard run. No metrics are available."));
    return sec;
  }

  function renderSection(type, entry) {
    var d = entry.data || {};
    var sec = el("section", "section");
    sec.setAttribute("data-section", type);
    sec.setAttribute("data-status", "supplied");
    var h2 = el("h2", "", type);
    h2.appendChild(el("span", "badge ok", entry.source_file || type));
    sec.appendChild(h2);

    if (type === "history") {
      var brands = d.brands || [];
      var primaryBrand = brands.length ? brands[0] : null;
      var snapshots = (primaryBrand && primaryBrand.snapshots) ? primaryBrand.snapshots : [];
      var chosenMetric = null;
      var pts = [];

      // Choose the first real parapro_aeo.history metric with non-null observations
      for (var mi = 0; mi < HISTORY_PRIORITY_METRICS.length; mi++) {
        var cand = HISTORY_PRIORITY_METRICS[mi];
        var candPts = [];
        for (var si = 0; si < snapshots.length; si++) {
          var s = snapshots[si];
          var m = s.metrics || {};
          if (m[cand.key] !== undefined && m[cand.key] !== null) {
            candPts.push({ label: s.date || ("#" + (si + 1)), y: Number(m[cand.key]) });
          }
        }
        if (candPts.length > 0) {
          chosenMetric = cand;
          pts = candPts;
          break;
        }
      }

      var chartTitle = "History Trend (" + (primaryBrand ? primaryBrand.brand : "ledger") + (chosenMetric ? " · " + chosenMetric.label : "") + ")";
      sec.appendChild(buildLineChart(pts, chartTitle));

      if (primaryBrand && primaryBrand.metrics) {
        var mRows = [];
        var mKeys = Object.keys(primaryBrand.metrics);
        for (var mkIdx = 0; mkIdx < mKeys.length; mkIdx++) {
          var mk = mKeys[mkIdx];
          var info = primaryBrand.metrics[mk];
          if (!info) continue;
          var pd = info.period_delta === null || info.period_delta === undefined ? "-" : String(info.period_delta);
          var cd = info.cumulative_delta === null || info.cumulative_delta === undefined ? "-" : String(info.cumulative_delta);
          mRows.push([mk, fmtNum(info.observations), fmtNum(info.baseline_value), fmtNum(info.latest_value), pd, cd, info.direction || "-"]);
        }
        if (mRows.length) {
          sec.appendChild(buildTable(["Metric", "Obs", "Baseline", "Latest", "Period Delta", "Cumulative Delta", "Direction"], mRows));
        }
      }

      var bRows = [];
      for (var b = 0; b < brands.length; b++) {
        bRows.push([brands[b].brand, brands[b].first_date || "-", brands[b].latest_date || "-", fmtNum(brands[b].snapshot_count)]);
      }
      if (bRows.length) sec.appendChild(buildTable(["Brand", "First Date", "Latest Date", "Snapshots"], bRows));
    } else if (type === "scoreboard") {
      var weeks = (d.curve && d.curve.weeks) ? d.curve.weeks : [];
      var chartRows = [];
      for (var w = 0; w < weeks.length; w++) {
        var wkClicks = isFiniteNum(weeks[w].non_brand_clicks) ? weeks[w].non_brand_clicks : (isFiniteNum(weeks[w].clicks) ? weeks[w].clicks : null);
        if (wkClicks !== null) {
          chartRows.push({ label: weeks[w].week || weeks[w].start_date || ("W" + (w + 1)), clicks: wkClicks });
        }
      }
      sec.appendChild(buildBarChart(chartRows, "label", "clicks", "#38bdf8", "Scoreboard Weekly Clicks"));
      var trRows = [];
      if (d.tracks && d.tracks.ok) {
        var tks = ["track_1", "track_2", "track_3", "track_4"];
        for (var t = 0; t < tks.length; t++) {
          var tb = d.tracks[tks[t]];
          if (tb) {
            var ctrTxt = isFiniteNum(tb.ctr_pct) ? (String(tb.ctr_pct) + "%") : "-";
            trRows.push([tks[t], fmtNum(tb.pages_count), fmtNum(tb.clicks), fmtNum(tb.impressions), ctrTxt]);
          }
        }
      }
      if (trRows.length) sec.appendChild(buildTable(["Track", "Pages", "Clicks", "Impressions", "CTR"], trRows));
    } else if (type === "semantic-audit") {
      var sum = d.summary || {};
      sec.appendChild(el("p", "note", "Pages: " + fmtNum(sum.total_pages) + " | Cannibalization pairs: " + fmtNum(sum.cannibalization_pair_count) + " | Link gaps: " + fmtNum(sum.broken_cluster_link_gap_count) + " | Outliers: " + fmtNum(sum.semantic_outlier_count)));
      var coordsRaw = (d.pca && d.pca.coordinates) ? d.pca.coordinates : [];
      var outlierUrls = Object.create(null);
      var outs = d.semantic_outliers || [];
      for (var o = 0; o < outs.length; o++) outlierUrls[String(outs[o].url || "")] = true;
      var pts2 = [];
      for (var p = 0; p < coordsRaw.length; p++) {
        var c = coordsRaw[p];
        var pxVal = isFiniteNum(c.pc1) ? c.pc1 : (isFiniteNum(c.x) ? c.x : null);
        var pyVal = isFiniteNum(c.pc2) ? c.pc2 : (isFiniteNum(c.y) ? c.y : null);
        if (pxVal !== null && pyVal !== null) {
          pts2.push({ x: pxVal, y: pyVal, label: c.title || c.url || "", outlier: !!outlierUrls[String(c.url || "")] });
        }
      }
      sec.appendChild(buildScatterChart(pts2, "Semantic Audit 2D PCA Cluster Map"));
      var semPages = d.pages || [];
      if (semPages.length) {
        var semRows = [];
        for (var sp = 0; sp < Math.min(semPages.length, 10); sp++) {
          semRows.push([semPages[sp].url || "-", semPages[sp].category || "-", semPages[sp].disposition || "-"]);
        }
        sec.appendChild(buildTable(["URL", "Category", "Disposition"], semRows));
      }
    } else if (type === "bot-logs") {
      var bots = d.bots || {};
      var botItems = [];
      var fallbackPathsMap = Object.create(null);
      if (Array.isArray(bots)) {
        for (var bi = 0; bi < bots.length; bi++) {
          var brow = bots[bi] || {};
          if (isFiniteNum(brow.hits)) {
            botItems.push({ bot: String(brow.bot || brow.name || ("bot-" + bi)), hits: brow.hits });
          }
          var bpaths = brow.top_paths || [];
          for (var bpi = 0; bpi < bpaths.length; bpi++) {
            var bp = bpaths[bpi];
            if (bp && bp.path && isFiniteNum(bp.hits)) {
              fallbackPathsMap[String(bp.path)] = (Object.prototype.hasOwnProperty.call(fallbackPathsMap, String(bp.path)) ? fallbackPathsMap[String(bp.path)] : 0) + bp.hits;
            }
          }
        }
      } else {
        var bkeys = Object.keys(bots);
        for (var bj = 0; bj < bkeys.length; bj++) {
          var bk = bkeys[bj];
          var bv = bots[bk];
          var hits = isFiniteNum(bv) ? bv : ((bv && isFiniteNum(bv.hits)) ? bv.hits : null);
          if (hits !== null) {
            botItems.push({ bot: bk, hits: hits });
          }
          if (bv && Array.isArray(bv.top_paths)) {
            for (var bpj = 0; bpj < bv.top_paths.length; bpj++) {
              var bp2 = bv.top_paths[bpj];
              if (bp2 && bp2.path && isFiniteNum(bp2.hits)) {
                fallbackPathsMap[String(bp2.path)] = (Object.prototype.hasOwnProperty.call(fallbackPathsMap, String(bp2.path)) ? fallbackPathsMap[String(bp2.path)] : 0) + bp2.hits;
              }
            }
          }
        }
      }
      botItems.sort(function (a, b) { return b.hits - a.hits; });
      sec.appendChild(buildBarChart(botItems, "bot", "hits", "#22c55e", "AI Search Bot Hits"));
      var alertsList = d.silent_block_alerts || [];
      sec.appendChild(el("p", "note", "Parsed lines: " + fmtNum(d.parsed_lines) + " / " + fmtNum(d.total_lines) + " | Silent block alerts: " + alertsList.length));
      var topPaths = (d.top_crawled_paths && d.top_crawled_paths.length) ? d.top_crawled_paths : [];
      if (!topPaths.length) {
        var fpKeys = Object.keys(fallbackPathsMap);
        for (var fpi = 0; fpi < fpKeys.length; fpi++) {
          topPaths.push({ path: fpKeys[fpi], hits: fallbackPathsMap[fpKeys[fpi]] });
        }
        topPaths.sort(function (a, b) { return b.hits - a.hits; });
      }
      if (topPaths.length) {
        var tpRows = [];
        for (var tpi = 0; tpi < Math.min(topPaths.length, 15); tpi++) {
          tpRows.push([topPaths[tpi].path || "-", fmtNum(topPaths[tpi].hits)]);
        }
        sec.appendChild(buildTable(["Top Crawled Path", "Hits"], tpRows));
      }
      var h404 = d.hallucinated_404_paths || [];
      if (h404.length) {
        var h404Rows = [];
        for (var hi = 0; hi < Math.min(h404.length, 10); hi++) {
          var hp = h404[hi];
          if (typeof hp === "string") h404Rows.push([hp, "-"]);
          else if (hp) h404Rows.push([hp.path || "-", fmtNum(hp.hits)]);
        }
        if (h404Rows.length) sec.appendChild(buildTable(["404 Path", "Hits"], h404Rows));
      }
      if (alertsList.length) {
        var alRows = [];
        for (var ali = 0; ali < Math.min(alertsList.length, 10); ali++) {
          var al = alertsList[ali];
          if (typeof al === "string") alRows.push(["-", al, "-"]);
          else if (al) alRows.push([al.bot || "-", al.path || al.message || al.reason || al.role || "-", al.blocked_hits !== undefined ? al.blocked_hits : (al.severity || "-")]);
        }
        if (alRows.length) sec.appendChild(buildTable(["Alert Bot", "Detail / Path", "Blocked / Severity"], alRows));
      }
    } else if (type === "watch") {
      sec.appendChild(el("p", "note", "As of: " + (d.as_of || "-") + " | OK: " + fmtNum(d.ok_count) + " | Waiting: " + fmtNum(d.waiting_count) + " | Anomalies: " + fmtNum(d.anomaly_count)));
      var wRows = [];
      var wItems = d.items || [];
      for (var wi = 0; wi < Math.min(wItems.length, 15); wi++) {
        var it = wItems[wi] || {};
        var tc = it.traffic_check || {};
        var wStatus = it.status || it.verdict || tc.status || "-";
        var rawDelta = (tc.clicks_delta_pct !== undefined && tc.clicks_delta_pct !== null) ? tc.clicks_delta_pct : it.clicks_delta_pct;
        var deltaTxt = (rawDelta !== undefined && rawDelta !== null && isFinite(Number(rawDelta))) ? (Number(rawDelta).toFixed(1) + "%") : "-";
        var wRec = it.recommendation || tc.recommendation || "-";
        wRows.push([it.url || it.id || "-", wStatus, deltaTxt, wRec]);
      }
      if (wRows.length) sec.appendChild(buildTable(["URL", "Status", "Clicks Delta", "Recommendation"], wRows));
    } else if (type === "attribution") {
      var engs = d.engines || [];
      sec.appendChild(buildBarChart(engs, "engine", "visits", "#f59e0b", "AI Engine Referred Visits"));
      var aRows = [];
      for (var ai = 0; ai < engs.length; ai++) {
        aRows.push([engs[ai].engine, fmtNum(engs[ai].crawler_hits), fmtNum(engs[ai].visits), fmtNum(engs[ai].leads), fmtNum(engs[ai].conversions), fmtUsd(engs[ai].revenue_usd)]);
      }
      if (aRows.length) sec.appendChild(buildTable(["Engine", "Crawls", "Visits", "Leads", "Conversions", "Revenue"], aRows));
      var lps = d.top_landing_pages || [];
      if (lps.length) {
        var lpRows = [];
        for (var li = 0; li < Math.min(lps.length, 15); li++) {
          var lp = lps[li] || {};
          lpRows.push([
            lp.path || lp.url || "-",
            isFiniteNum(lp.visits) ? String(lp.visits) : fmtNum(lp.events),
            fmtNum(lp.leads),
            fmtNum(lp.conversions),
            fmtUsd(lp.revenue_usd)
          ]);
        }
        sec.appendChild(buildTable(["Top Landing Page", "Visits", "Leads", "Conversions", "Revenue"], lpRows));
      }
    } else if (type === "prioritize") {
      var acts = d.top_actions || [];
      var bkt = d.by_bucket || {};
      var bItems = [];
      var bkKeys = Object.keys(bkt);
      for (var k = 0; k < bkKeys.length; k++) {
        if (isFiniteNum(bkt[bkKeys[k]])) bItems.push({ bucket: bkKeys[k], count: bkt[bkKeys[k]] });
      }
      sec.appendChild(buildBarChart(bItems, "bucket", "count", "#a855f7", "Prioritized Findings by Bucket"));
      var hasTarget = false;
      for (var ptIdx = 0; ptIdx < Math.min(acts.length, 10); ptIdx++) {
        if (acts[ptIdx] && acts[ptIdx].target) { hasTarget = true; break; }
      }
      var pRows = [];
      for (var pi = 0; pi < Math.min(acts.length, 10); pi++) {
        var act = acts[pi] || {};
        var actionLabel = act.recommended_action || act.title || act.summary || act.action || act.why_it_matters || act.code || "-";
        var rawScore = (act.priority_score !== undefined && act.priority_score !== null)
          ? act.priority_score
          : ((act.score !== undefined && act.score !== null) ? act.score : act.impact_score);
        var scoreTxt = (rawScore !== undefined && rawScore !== null && isFinite(Number(rawScore))) ? Number(rawScore).toFixed(1) : "-";
        if (hasTarget) {
          pRows.push([act.bucket || "-", act.target || act.code || "-", actionLabel, scoreTxt]);
        } else {
          pRows.push([act.bucket || "-", actionLabel, scoreTxt]);
        }
      }
      if (pRows.length) {
        sec.appendChild(buildTable(hasTarget ? ["Bucket", "Target", "Recommended Action", "Priority Score"] : ["Bucket", "Action", "Score"], pRows));
      }
    } else if (type === "ctr-audit") {
      var csum = d.summary || {};
      sec.appendChild(el("p", "note", "Join mode: " + ((d.join_contract && d.join_contract.join_mode) || "-") + " | Flagged opportunities: " + fmtNum(csum.flagged_opportunities) + " | Missed clicks est: " + fmtNum(csum.total_estimated_missed_clicks) + " | Pages w/ snippet issues: " + fmtNum(csum.pages_with_snippet_issues)));
      var opps = d.opportunities || [];
      var cItems = [];
      for (var ci = 0; ci < opps.length; ci++) {
        if (isFiniteNum(opps[ci].estimated_missed_clicks)) {
          cItems.push({ label: opps[ci].query || opps[ci].canonical_url || ("Row " + (ci + 1)), missed: opps[ci].estimated_missed_clicks });
        }
      }
      sec.appendChild(buildBarChart(cItems, "label", "missed", "#ef4444", "Top CTR Opportunities (Estimated Missed Clicks)"));
      var ctrRows = [];
      for (var cr = 0; cr < Math.min(opps.length, 10); cr++) {
        ctrRows.push([
          opps[cr].canonical_url || "-",
          opps[cr].query || "-",
          fmtNum(opps[cr].impressions),
          formatCtrValue(opps[cr], "actual_ctr", "actual_ctr_pct"),
          formatCtrValue(opps[cr], "expected_ctr", "expected_ctr_pct"),
          (opps[cr].flag_reasons || []).join(", ")
        ]);
      }
      if (ctrRows.length) sec.appendChild(buildTable(["URL", "Query", "Impr.", "Actual CTR", "Expected CTR", "Reasons"], ctrRows));
    } else if (type === "cro-audit") {
      var rsum = d.summary || {};
      sec.appendChild(el("p", "note", "Model: " + (d.placement_model || "-") + " | Passed: " + fmtNum(rsum.passed_pages) + " / " + fmtNum(rsum.total_pages) + " (" + fmtNum(rsum.pass_rate_pct) + "%)"));
      var byType = rsum.by_page_type || {};
      var tKeys = Object.keys(byType);
      var croItems = [];
      for (var ti = 0; ti < tKeys.length; ti++) {
        if (byType[tKeys[ti]] && isFiniteNum(byType[tKeys[ti]].passed)) {
          croItems.push({ type: tKeys[ti], passed: byType[tKeys[ti]].passed });
        }
      }
      sec.appendChild(buildBarChart(croItems, "type", "passed", "#22c55e", "CRO Passing Pages by Page Type"));
      var croRows = [];
      var cPages = d.pages || [];
      for (var cp = 0; cp < Math.min(cPages.length, 12); cp++) {
        var fcodes = [];
        var flist = cPages[cp].findings || [];
        for (var fi = 0; fi < flist.length; fi++) fcodes.push(flist[fi].code);
        croRows.push([cPages[cp].url || "-", cPages[cp].page_type || "-", cPages[cp].passed ? "PASS" : "FAIL", fcodes.join(", ") || "-"]);
      }
      if (croRows.length) sec.appendChild(buildTable(["URL", "Page Type", "Status", "Findings"], croRows));
    } else if (type === "cohort-retention") {
      var overall = d.overall || {};
      sec.appendChild(el("p", "note", "Reference: " + (d.reference_ts_utc || "-") + " | Included users: " + fmtNum(d.included_users) + " | Paid: " + fmtNum(overall.paid_users) + " | Revenue: " + fmtUsd(overall.total_revenue_usd)));
      var engMap = d.engines || {};
      var eKeys = Object.keys(engMap);
      var cohItems = [];
      var cohRows = [];
      for (var ei = 0; ei < eKeys.length; ei++) {
        var ek = eKeys[ei];
        var eb = engMap[ek] || {};
        if (isFiniteNum(eb.users)) {
          cohItems.push({ engine: ek, users: eb.users });
        }
        cohRows.push([
          ek,
          fmtNum(eb.users),
          fmtNum(eb.signups),
          fmtNum(eb.paid_users),
          fmtUsd(eb.total_revenue_usd),
          isFiniteNum(eb.d7_retention_pct) ? (String(eb.d7_retention_pct) + "%") : "-"
        ]);
      }
      sec.appendChild(buildBarChart(cohItems, "engine", "users", "#38bdf8", "Cohort Users by Engine"));
      if (cohRows.length) sec.appendChild(buildTable(["Engine", "Users", "Signups", "Paid", "Revenue", "D7 Retention"], cohRows));
    } else if (type === "content-decay") {
      var dsum = d.summary || {};
      sec.appendChild(el("p", "note", "Reference: " + (d.reference_date || "-") + " | Evaluated: " + fmtNum(dsum.total_evaluated) + " | Decay flagged: " + fmtNum(dsum.decay_flagged_count) + " | Healthy: " + fmtNum(dsum.healthy_count)));
      var flagged = d.flagged || [];
      var decItems = [];
      var decRows = [];
      for (var di = 0; di < Math.min(flagged.length, 10); di++) {
        var df = flagged[di] || {};
        var rawDeltaPct = isFiniteNum(df.cumulative_delta_pct)
          ? df.cumulative_delta_pct
          : (isFiniteNum(df.click_change_pct) ? df.click_change_pct : (isFiniteNum(df.clicks_delta_pct) ? df.clicks_delta_pct : null));
        if (rawDeltaPct !== null) {
          decItems.push({ target: df.target || df.url || ("Item " + (di + 1)), drop: Math.abs(rawDeltaPct) });
        }
        decRows.push([
          df.target || df.url || "-",
          df.status || "-",
          fmtNum(df.baseline_clicks),
          fmtNum(df.latest_clicks),
          rawDeltaPct !== null ? (rawDeltaPct.toFixed(1) + "%") : "-"
        ]);
      }
      sec.appendChild(buildBarChart(decItems, "target", "drop", "#ef4444", "Content Decay Click Drop (%)"));
      if (decRows.length) sec.appendChild(buildTable(["Target", "Status", "Baseline Clicks", "Latest Clicks", "Change (%)"], decRows));
    } else if (type === "bing-ai") {
      var bsum = d.summary;
      sec.appendChild(el("p", "note", "Grounding queries: " + fmtNum(bsum.grounding_queries) + " | Cited pages: " + fmtNum(bsum.cited_pages) + " | Page citations: " + fmtNum(bsum.page_citations) + " | Daily citations: " + fmtNum(bsum.daily_citations) + " | Portfolio topics: " + fmtNum(bsum.topics)));
      if (d.daily.length) {
        sec.appendChild(buildLineChart(d.daily.map(function (r) { return { label: r.date, y: r.citations }; }), "Bing AI Citations by Day"));
      }
      appendTable(sec, ["Grounding Query", "Citations", "Intent", "Topic", "Citation Share"], d.queries, function (r) {
        return [r.query, fmtNum(r.citations), r.intent || "-", r.topic || "-", fmtPct(r.citation_share_pct)];
      });
      appendTable(sec, ["Page", "Citations"], d.pages, function (r) { return [r.page, fmtNum(r.citations)]; });
      appendTable(sec, ["Portfolio Topic", "Topic Size", "Sites Cited", "Queries"], d.topic_portfolio, function (r) {
        return [r.topic, r.topic_size || "-", r.sites_cited || "-", r.queries || "-"];
      });
      appendNotes(sec, d);
    } else if (type === "gsc-genai") {
      appendTable(sec, ["Property", "Platform", "Search Type", "Dimensions", "Clicks", "Impressions", "CTR"], d.datasets, function (r) {
        return [r.property || "-", r.platform || "-", r.search_type, r.dimensions.join(", "), fmtNum(r.clicks), fmtNum(r.impressions), fmtPct(r.ctr_pct)];
      });
      if (d.gap.ran) {
        var statusRows = Object.keys(d.gap.summary).map(function (s) { return { status: s, pages: d.gap.summary[s] }; });
        sec.appendChild(buildBarChart(statusRows, "status", "pages", "#38bdf8", "Cited Versus Clicked Pages"));
        appendTable(sec, ["Page", "Status", "Next Step", "Bing Citations", "AI Impressions", "Organic Clicks", "Organic Impressions"], d.gap.pages, function (r) {
          return [r.page, r.status, r.action, fmtNum(r.bing_citations), fmtNum(r.ai_impressions), fmtNum(r.organic_clicks), fmtNum(r.organic_impressions)];
        });
      }
      if (d.query_groups) {
        appendTable(sec, ["Impression Share", "Query Groups", "Impressions"], d.query_groups.ranges, function (r) {
          return [r.range, fmtNum(r.groups), fmtNum(r.impressions)];
        });
        appendTable(sec, ["Query Group", "Impressions", "Impression Share"], d.query_groups.groups, function (r) {
          return [r.group, fmtNum(r.impressions), r.impression_share_range || "-"];
        });
      }
      appendTable(sec, ["Class (Overall Search)", "Clicks", "Impressions", "CTR"], d.branded, function (r) {
        return [r.classification, fmtNum(r.clicks), fmtNum(r.impressions), fmtPct(r.ctr_pct)];
      });
      appendNotes(sec, d);
    }
    return sec;
  }

  function main() {
    var dataNode = document.getElementById("report-data");
    if (!dataNode) return;
    var bundle = JSON.parse(dataNode.textContent || "{}");
    var reports = bundle.reports || {};
    var suppliedTypes = [];
    var missingTypes = [];
    for (var ti = 0; ti < ALL_TYPES.length; ti++) {
      var rt0 = ALL_TYPES[ti];
      if (Object.prototype.hasOwnProperty.call(reports, rt0)) suppliedTypes.push(rt0);
      else missingTypes.push(rt0);
    }

    var titleEl = document.getElementById("dash-title");
    if (titleEl && bundle.title) titleEl.textContent = String(bundle.title);
    var metaEl = document.getElementById("dash-meta");
    if (metaEl) {
      metaEl.textContent =
        "Generated " + String(bundle.generated_at_utc || "") +
        " · " + suppliedTypes.length + " / " + ALL_TYPES.length + " modules supplied" +
        " · " + missingTypes.length + " not supplied · Offline CSP-hashed";
    }

    var kpiGrid = document.getElementById("kpi-grid");
    var kpis = [
      { label: "Modules Supplied", value: String(suppliedTypes.length) + " / " + ALL_TYPES.length, missing: false },
      { label: "Modules Not Supplied", value: String(missingTypes.length) + " / " + ALL_TYPES.length, missing: false },
      { label: "Total Input KB", value: isFiniteNum(bundle.total_input_bytes) ? (String((bundle.total_input_bytes / 1024).toFixed(1)) + " KB") : "-", missing: false },
      {
        label: "CTR Opportunities",
        value: reports["ctr-audit"] ? ((reports["ctr-audit"].data.summary && isFiniteNum(reports["ctr-audit"].data.summary.flagged_opportunities)) ? String(reports["ctr-audit"].data.summary.flagged_opportunities) : "-") : "Not supplied",
        missing: !reports["ctr-audit"]
      },
      {
        label: "CRO Pass Rate",
        value: reports["cro-audit"] ? ((reports["cro-audit"].data.summary && isFiniteNum(reports["cro-audit"].data.summary.pass_rate_pct)) ? (String(reports["cro-audit"].data.summary.pass_rate_pct) + "%") : "-") : "Not supplied",
        missing: !reports["cro-audit"]
      },
      {
        label: "Watch Anomalies",
        value: reports["watch"] ? fmtNum(reports["watch"].data.anomaly_count) : "Not supplied",
        missing: !reports["watch"]
      }
    ];
    for (var k = 0; k < kpis.length; k++) {
      var card = el("div", "kpi-card");
      card.appendChild(el("div", "kpi-label", kpis[k].label));
      card.appendChild(el("div", kpis[k].missing ? "kpi-value kpi-missing" : "kpi-value", kpis[k].value));
      kpiGrid.appendChild(card);
    }

    var tabs = document.getElementById("tabs");
    var container = document.getElementById("sections");
    var sectionsByType = Object.create(null);

    function setFilter(selected) {
      var btns = tabs.querySelectorAll("button.tab-btn");
      for (var i = 0; i < btns.length; i++) {
        var b = btns[i];
        if (b.getAttribute("data-filter") === selected) b.classList.add("active");
        else b.classList.remove("active");
      }
      var sKeys = Object.keys(sectionsByType);
      for (var j = 0; j < sKeys.length; j++) {
        var sk = sKeys[j];
        var secNode = sectionsByType[sk];
        if (selected === "all") secNode.classList.remove("hidden");
        else if (selected === "supplied") {
          if (secNode.getAttribute("data-status") === "supplied") secNode.classList.remove("hidden");
          else secNode.classList.add("hidden");
        } else if (selected === sk) secNode.classList.remove("hidden");
        else secNode.classList.add("hidden");
      }
    }

    var allBtn = el("button", "tab-btn active", "All (" + ALL_TYPES.length + ")");
    allBtn.setAttribute("type", "button");
    allBtn.setAttribute("data-filter", "all");
    allBtn.addEventListener("click", function () { setFilter("all"); });
    tabs.appendChild(allBtn);

    var supBtn = el("button", "tab-btn", "Supplied (" + suppliedTypes.length + ")");
    supBtn.setAttribute("type", "button");
    supBtn.setAttribute("data-filter", "supplied");
    supBtn.addEventListener("click", function () { setFilter("supplied"); });
    tabs.appendChild(supBtn);

    for (var i = 0; i < ALL_TYPES.length; i++) {
      (function (rt) {
        var isSupplied = Object.prototype.hasOwnProperty.call(reports, rt);
        var btn = el("button", isSupplied ? "tab-btn" : "tab-btn missing", isSupplied ? rt : (rt + " (Not supplied)"));
        btn.setAttribute("type", "button");
        btn.setAttribute("data-filter", rt);
        btn.addEventListener("click", function () { setFilter(rt); });
        tabs.appendChild(btn);
        var sec = isSupplied ? renderSection(rt, reports[rt]) : renderMissingSection(rt);
        sectionsByType[rt] = sec;
        container.appendChild(sec);
      })(ALL_TYPES[i]);
    }
    window.__DASHBOARD_READY = {
      modulesLoaded: suppliedTypes.length,
      modulesMissing: missingTypes.length,
      types: suppliedTypes,
      missingTypes: missingTypes
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", main);
  } else {
    main();
  }
})();
""".replace("__REPORT_TYPES__", json.dumps(ALL_REPORT_TYPES))


def render_executive_dashboard_html(
    detected_reports: dict[str, dict[str, Any]],
    *,
    title: str = DEFAULT_TITLE,
    generated_at_utc: str | None = None,
) -> tuple[str, dict[str, str]]:
    """Render a self-contained offline HTML dashboard with strict SHA-256 hash CSP.

    Returns (html_text, csp_info) where csp_info contains style_hash, script_hash, and csp_content.
    """
    ts = generated_at_utc or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_title = _sanitize_local_path_value(title)
    total_bytes = sum(int(v.get("size_bytes", 0)) for v in detected_reports.values())
    # Apply strict schema validation + per-family display-model projection + metadata-only path scrubbing
    normalized_reports: dict[str, dict[str, Any]] = {}
    for rtype, entry in detected_reports.items():
        raw_data = entry.get("data")
        if not isinstance(raw_data, dict):
            raise ReportLoadError(f"Report entry for {rtype!r} must contain a dict 'data' payload")
        validate_artifact(rtype, raw_data)
        data_out = normalize_history_payload(raw_data) if rtype == "history" else raw_data
        projected_data = _project_for_dashboard(rtype, data_out)
        raw_sf = entry.get("source_file")
        safe_sf = (
            _sanitize_local_path_value(raw_sf.strip())
            if isinstance(raw_sf, str) and raw_sf.strip()
            else rtype
        )
        normalized_reports[rtype] = {
            "source_file": safe_sf,
            "size_bytes": int(entry.get("size_bytes", 0)),
            "data": projected_data,
        }

    supplied_types = [rt for rt in ALL_REPORT_TYPES if rt in normalized_reports]
    missing_types = [rt for rt in ALL_REPORT_TYPES if rt not in normalized_reports]

    bundle = {
        "title": clean_title,
        "generated_at_utc": ts,
        "total_input_bytes": total_bytes,
        "supplied_types": supplied_types,
        "missing_types": missing_types,
        "reports": normalized_reports,
    }
    safe_json = _safe_json_for_script(bundle)

    style_hash = sha256_csp_hash(DASHBOARD_CSS)
    script_hash = sha256_csp_hash(DASHBOARD_JS)
    csp_value = f"default-src 'none'; style-src {style_hash}; script-src {script_hash}; img-src data:;"

    safe_title = escape(clean_title)

    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp_value}">\n'
        f"<title>{safe_title}</title>\n"
        f"<style>{DASHBOARD_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '<template id="chart-template"><svg></svg></template>\n'
        '<div class="wrap">\n'
        '  <header class="header">\n'
        f'    <h1 id="dash-title">{safe_title}</h1>\n'
        '    <div class="meta" id="dash-meta">Loading offline dashboard...</div>\n'
        "  </header>\n"
        '  <div class="kpi-grid" id="kpi-grid"></div>\n'
        '  <nav class="tabs" id="tabs" aria-label="Report sections"></nav>\n'
        '  <main id="sections"></main>\n'
        "</div>\n"
        f'<script id="report-data" type="application/json">{safe_json}</script>\n'
        f"<script>{DASHBOARD_JS}</script>\n"
        "</body>\n"
        "</html>\n"
    )
    return doc, {
        "style_hash": style_hash,
        "script_hash": script_hash,
        "csp_content": csp_value,
    }


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--input",
        "-i",
        action="append",
        required=True,
        help="JSON report file or directory containing .json files (repeatable)",
    )
    parser.add_argument("--title", default=DEFAULT_TITLE)
    parser.add_argument("--html-out", "--out", dest="out", required=True, help="Output HTML file path")
    parser.add_argument(
        "--on-duplicate",
        choices=("error", "first", "last"),
        default="error",
        help="How to handle duplicate report types across inputs (default: error)",
    )
    parser.add_argument(
        "--ignore-unrecognized",
        action="store_true",
        help=(
            "Skip unrelated JSON files such as cohort-history.json. "
            "Invalid JSON and malformed reports with known schemas still fail."
        ),
    )
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES)
    parser.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)


def run(args: argparse.Namespace) -> int:
    try:
        detected = load_report_inputs(
            args.input,
            max_file_bytes=args.max_file_bytes,
            max_total_bytes=args.max_total_bytes,
            on_duplicate=args.on_duplicate,
            ignore_unrecognized=args.ignore_unrecognized,
        )
        html_out, csp_info = render_executive_dashboard_html(detected, title=args.title)
        out_path = publish_file_atomic(args.out, html_out, input_paths=args.input)
    except (ContractValidationError, ValueError, OverflowError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "out": str(out_path),
                "detected_types": list(detected.keys()),
                "missing_types": [rt for rt in ALL_REPORT_TYPES if rt not in detected],
                "csp": csp_info,
            },
            indent=2,
        )
    )
    return 0
