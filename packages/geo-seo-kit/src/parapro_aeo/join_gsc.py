"""Join Google Search Console query performance with AI brand-audit / SOV citation results."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from .brand_audit import weighted_rate
from .common import decode_json, emit, read_text, report_options

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "i", "in", "is", "it", "of", "on", "or", "should", "that",
    "the", "to", "what", "when", "where", "which", "who", "why", "with", "you",
}


def _keywords(text: str) -> set[str]:
    toks = set(_WORD_RE.findall((text or "").casefold()))
    filtered = toks - _STOPWORDS
    return filtered or toks


def _similarity(query: str, prompt: str) -> float:
    q_norm = " ".join((query or "").casefold().split())
    p_norm = " ".join((prompt or "").casefold().split())
    if not q_norm or not p_norm:
        return 0.0
    if q_norm == p_norm:
        return 1.0
    q_tokens = _WORD_RE.findall(q_norm)
    p_tokens = _WORD_RE.findall(p_norm)
    if q_tokens and p_tokens:
        if q_tokens == p_tokens:
            return 1.0
        q_phrase = " ".join(q_tokens)
        p_phrase = " ".join(p_tokens)
        if f" {q_phrase} " in f" {p_phrase} " or f" {p_phrase} " in f" {q_phrase} ":
            return 0.85
    qk = _keywords(q_norm)
    pk = _keywords(p_norm)
    if not qk or not pk:
        return 0.0
    inter = len(qk & pk)
    if inter == 0:
        return 0.0
    return round(inter / len(qk | pk), 3)


def _load_gsc_rows(path: Path) -> list[dict[str, Any]]:
    raw = read_text(path)
    if path.suffix.lower() == ".csv":
        out = []
        for row in csv.DictReader(io.StringIO(raw)):
            low = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            q = low.get("query") or low.get("top queries") or low.get("queries") or ""
            if not q:
                continue
            out.append(
                {
                    "query": q,
                    "clicks": int(float((low.get("clicks") or "0").replace(",", ""))),
                    "impressions": int(float((low.get("impressions") or "0").replace(",", ""))),
                    "position": float((low.get("position") or "0").replace(",", "")),
                }
            )
        return out
    parsed = decode_json(raw, str(path))
    if isinstance(parsed, list):
        return [r for r in parsed if isinstance(r, dict) and r.get("query")]
    if isinstance(parsed, dict):
        for k in ("rows", "top_buyer_candidates", "queries"):
            if isinstance(parsed.get(k), list):
                return [r for r in parsed[k] if isinstance(r, dict) and r.get("query")]
    raise ValueError("GSC input must be CSV or JSON with query rows")


def _extract_ai_prompts(ai_report: Any) -> list[dict[str, Any]]:
    if isinstance(ai_report, dict) and isinstance(ai_report.get("prompt_consensus"), list):
        return [p for p in ai_report["prompt_consensus"] if isinstance(p, dict) and p.get("prompt")]
    if isinstance(ai_report, list):
        return [p for p in ai_report if isinstance(p, dict) and p.get("prompt")]
    raise ValueError("AI audit input must be a brand-audit JSON report (with 'prompt_consensus') or list of prompt records")


def join_gsc_and_ai(
    gsc_rows: list[dict[str, Any]],
    ai_prompts: list[dict[str, Any]],
    *,
    min_similarity: float = 0.25,
    min_impressions: int = 0,
) -> dict[str, Any]:
    """Cross-reference GSC search demand against AI citation/mention consensus."""
    if not gsc_rows:
        raise ValueError("gsc_rows must be non-empty")
    if min_impressions < 0:
        raise ValueError("min_impressions must be >= 0")

    if not 0 <= min_similarity <= 1:
        raise ValueError("min_similarity must be between 0 and 1")

    # Consensus is per engine. Count a matched query's impressions just once.
    by_prompt: dict[str, list[dict[str, Any]]] = {}
    for prompt in ai_prompts:
        by_prompt.setdefault(str(prompt.get("prompt") or ""), []).append(prompt)
    matched_prompts: set[str] = set()
    aligned: list[dict[str, Any]] = []
    ai_blindspots: list[dict[str, Any]] = []

    for row in gsc_rows:
        q = str(row.get("query") or "").strip()
        if not q:
            continue
        imp = int(row.get("impressions", 0))
        if imp < min_impressions:
            continue
        clicks = int(row.get("clicks", 0))
        pos = float(row.get("position", 0.0))

        best_prompt = ""
        best_sim = 0.0
        for prompt_text in by_prompt:
            sim = _similarity(q, prompt_text)
            if sim > best_sim:
                best_sim = sim
                best_prompt = prompt_text

        if best_prompt and best_sim >= min_similarity:
            matched_prompts.add(best_prompt)
            matches = by_prompt[best_prompt]
            mention_rate = weighted_rate(matches, "mention_rate_pct") or 0.0
            link_rate = weighted_rate(matches, "link_rate_pct") or 0.0
            entry = {
                "query": q,
                "impressions": imp,
                "clicks": clicks,
                "position": pos,
                "matched_prompt": best_prompt,
                "engine": ", ".join(sorted({str(p.get("engine", "unknown")) for p in matches})),
                "similarity": best_sim,
                "ai_mention_rate_pct": mention_rate,
                "ai_link_rate_pct": link_rate,
            }
            if mention_rate > 0.0:
                aligned.append(entry)
            else:
                ai_blindspots.append({**entry, "gap_reason": "matched_prompt_zero_ai_mentions"})
        else:
            ai_blindspots.append(
                {
                    "query": q,
                    "impressions": imp,
                    "clicks": clicks,
                    "position": pos,
                    "matched_prompt": None,
                    "similarity": 0.0,
                    "ai_mention_rate_pct": None,
                    "ai_link_rate_pct": None,
                    "gap_reason": "untracked_in_ai_audit",
                }
            )

    ai_only = [
        {
            "prompt": p.get("prompt"),
            "engine": p.get("engine", "unknown"),
            "ai_mention_rate_pct": float(p.get("mention_rate_pct", 0.0)),
            "ai_link_rate_pct": float(p.get("link_rate_pct", 0.0)),
        }
        for p in ai_prompts
        if str(p.get("prompt") or "") not in matched_prompts
    ]

    def sort_key(r):
        return (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())
    aligned.sort(key=sort_key)
    ai_blindspots.sort(key=sort_key)

    return {
        "ok": True,
        "summary": {
            "gsc_queries_total": len(gsc_rows),
            "ai_prompts_total": len(ai_prompts),
            "google_and_ai_aligned": len(aligned),
            "google_visible_ai_blindspots": len(ai_blindspots),
            "ai_only_not_in_gsc": len(ai_only),
            "blindspot_impressions_total": sum(r["impressions"] for r in ai_blindspots),
        },
        "google_visible_ai_blindspots": ai_blindspots[:50],
        "google_and_ai_aligned": aligned[:50],
        "ai_only_not_in_gsc": ai_only[:50],
    }


def _render_md(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# GSC Search Demand x AI Citation Join",
        "",
        f"- GSC queries analyzed: {s['gsc_queries_total']}",
        f"- AI audit prompts analyzed: {s['ai_prompts_total']}",
        f"- Google + AI aligned: {s['google_and_ai_aligned']}",
        f"- Google-visible AI blindspots: {s['google_visible_ai_blindspots']} ({s['blindspot_impressions_total']} impressions)",
        f"- AI prompts with no matching GSC query: {s['ai_only_not_in_gsc']}",
        "",
        "## Top Google-Visible AI Blindspots (Add to AI Audits & FAQ Capsules)",
        "",
        "| GSC Query | Impressions | Clicks | Avg Pos | Gap Reason |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for r in report["google_visible_ai_blindspots"][:20]:
        lines.append(
            f"| {r['query']} | {r['impressions']} | {r['clicks']} | {r['position']:.1f} | {r['gap_reason']} |"
        )
    if report["google_and_ai_aligned"]:
        lines.extend(
            [
                "",
                "## Google + AI Aligned Queries (Defend & Refresh)",
                "",
                "| GSC Query | Imp | Matched AI Prompt | Mention % | Link % |",
                "| --- | ---: | --- | ---: | ---: |",
            ]
        )
        for r in report["google_and_ai_aligned"][:20]:
            lines.append(
                f"| {r['query']} | {r['impressions']} | {r['matched_prompt']} | {r['ai_mention_rate_pct']}% | {r['ai_link_rate_pct']}% |"
            )
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument("--gsc", required=True, type=Path, help="Exported GSC CSV or JSON query file")
    parser.add_argument("--brand-audit", required=True, type=Path, help="JSON report from geo-seo brand-audit")
    parser.add_argument(
        "--min-similarity",
        type=float,
        default=0.25,
        help="Minimum keyword overlap threshold (0.0-1.0, default 0.25)",
    )
    parser.add_argument(
        "--min-impressions",
        type=int,
        default=0,
        help="Minimum GSC impression threshold to exclude 1-impression noise (default 0)",
    )
    report_options(parser)


def run(args) -> int:
    gsc_rows = _load_gsc_rows(args.gsc)
    ai_report = decode_json(read_text(args.brand_audit), str(args.brand_audit))
    ai_prompts = _extract_ai_prompts(ai_report)
    report = join_gsc_and_ai(
        gsc_rows,
        ai_prompts,
        min_similarity=args.min_similarity,
        min_impressions=args.min_impressions,
    )
    emit(args, report, _render_md(report), inputs=(args.gsc, args.brand_audit))
    return 0
