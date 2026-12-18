"""Deterministic CI regression gate for geo-seo and geo-seo-site-verify JSON reports."""

from __future__ import annotations

from decimal import Decimal
import math
from pathlib import Path
from typing import Any

from .common import decode_json, emit, read_text, report_options


_MAX_SAFE_COUNT = 10**15
_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}
_RANK_TO_BUCKET = {0: "info", 1: "low", 2: "medium", 3: "high"}
_UNBLENDED_NOTE = (
    "Technical SEO health and AI visibility readiness are reported separately; "
    "clean technical SEO never masks unmeasured or zero AI citations."
)


def _append_finding(
    items: list[dict[str, Any]],
    *,
    code: str,
    severity: str,
    url: str,
    urls: Any = None,
    message: str = "",
) -> None:
    if not url and isinstance(urls, list):
        expanded = [str(u).strip() for u in urls if str(u).strip()]
        if expanded:
            for item_url in expanded:
                items.append(
                    {
                        "code": code,
                        "severity": severity,
                        "url": item_url,
                        "message": message,
                    }
                )
            return
    items.append(
        {
            "code": code,
            "severity": severity,
            "url": url,
            "message": message,
        }
    )


def _is_accuracy_results_report(report: dict[str, Any]) -> bool:
    results = report.get("results")
    if not isinstance(results, list):
        return False
    if "severity_counts" in report or "citation_counts" in report:
        return True
    if results and all(isinstance(r, dict) and ("findings" in r or "citation_status" in r) for r in results):
        return True
    return False


def _extract_findings_split(report: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    if not isinstance(report, dict):
        raise ValueError("Report must be a JSON object")
    items: list[dict[str, Any]] = []
    tech_items: list[dict[str, Any]] = []
    recognized = False
    has_technical = False

    if isinstance(report.get("findings"), list):
        recognized = True
        has_technical = True
        for f in report["findings"]:
            if isinstance(f, dict):
                before_len = len(items)
                _append_finding(
                    items,
                    code=str(f.get("code") or f.get("rule") or "unknown"),
                    severity=str(f.get("severity") or "medium").lower(),
                    url=str(f.get("url") or ""),
                    urls=f.get("urls"),
                    message=str(f.get("message") or ""),
                )
                tech_items.extend(items[before_len:])

    for key in ("pages", "pairs"):
        if not isinstance(report.get(key), list):
            continue
        recognized = True
        has_technical = True
        for p in report[key]:
            if not isinstance(p, dict):
                continue
            p_url = str(p.get("url") or p.get("source") or "")
            if key == "pairs":
                languages = report.get("language_pair") or ["en", "es"]
                p_url = " ".join(str(p.get(lang, "")) for lang in languages).strip()
            for f in p.get("findings") or []:
                if isinstance(f, dict):
                    before_len = len(items)
                    _append_finding(
                        items,
                        code=str(f.get("code") or f.get("rule") or "unknown"),
                        severity=str(f.get("severity") or "warning").lower(),
                        url=str(f.get("url") or p_url),
                        urls=f.get("urls"),
                        message=str(f.get("message") or ""),
                    )
                    tech_items.extend(items[before_len:])

    if _is_accuracy_results_report(report):
        recognized = True
        for idx, row in enumerate(report["results"], 1):
            if not isinstance(row, dict):
                continue
            target_parts = [
                str(row.get("brand") or "").strip(),
                str(row.get("prompt_id") or "").strip(),
                str(row.get("engine") or "").strip(),
                f"#{row.get('index', idx)}",
            ]
            target = ":".join(p for p in target_parts if p)
            row_findings = [f for f in (row.get("findings") or []) if isinstance(f, dict)]
            row_status = str(row.get("citation_status") or "").strip().lower()
            row_sev = str(row.get("severity") or "medium").lower()
            emitted_codes: set[str] = set()
            for rf in row_findings:
                code = str(rf.get("code") or rf.get("rule") or "accuracy_finding")
                sev = str(rf.get("severity") or row_sev or "high").lower()
                msg = str(rf.get("message") or (f"{row_status}: {code}" if row_status else code))
                emitted_codes.add(code)
                _append_finding(
                    items,
                    code=code,
                    severity=sev,
                    url=str(rf.get("url") or target),
                    urls=rf.get("urls"),
                    message=msg,
                )
            if row_status == "unsupported_mention" and "missing_citation" not in emitted_codes:
                _append_finding(
                    items,
                    code="unsupported_mention",
                    severity="medium_unsupported",
                    url=target,
                    message=f"Unsupported mention for {row.get('brand') or 'brand'}",
                )
            elif row_status == "hallucinated_claim" and not row_findings:
                _append_finding(
                    items,
                    code="hallucinated_claim",
                    severity=row_sev if row_sev and row_sev != "pass" else "high_entity_drift",
                    url=target,
                    message=f"Hallucinated claim for {row.get('brand') or 'brand'}",
                )

    if isinstance(report.get("silent_block_alerts"), list):
        recognized = True
        has_technical = True
        for a in report["silent_block_alerts"]:
            if isinstance(a, dict):
                finding = {
                    "code": "silent_ai_bot_block",
                    "severity": "high",
                    "url": str(a.get("bot") or ""),
                    "message": f"{a.get('bot')} blocked {a.get('blocked_hits')} times",
                }
                items.append(finding)
                tech_items.append(finding)

    if isinstance(report.get("drift_findings"), list):
        recognized = True
        for d in report["drift_findings"]:
            if isinstance(d, dict):
                items.append(
                    {
                        "code": "brand_audit_drift",
                        "severity": "high",
                        "url": str(d.get("prompt") or ""),
                        "message": ", ".join(str(x) for x in d.get("issues") or []),
                    }
                )

    if not recognized:
        raise ValueError(
            "Unsupported or unrecognized report format: expected findings, pages, pairs, "
            "accuracy results, silent_block_alerts, or drift_findings"
        )
    return items, tech_items, has_technical


def _extract_findings(report: Any) -> list[dict[str, Any]]:
    items, _, _ = _extract_findings_split(report)
    return items


def _severity_bucket(sev: str) -> str:
    s = sev.strip().lower()
    if s in (
        "critical",
        "high",
        "error",
        "critical_legal_risk",
        "high_entity_drift",
        "hallucinated_claim",
    ):
        return "high"
    if s in ("medium", "warning", "warn", "medium_unsupported"):
        return "medium"
    if s == "low":
        return "low"
    return "info"


def _sig(f: dict[str, Any]) -> tuple[str, str]:
    return (f["code"], f["url"])


def _require_nonneg_runs(val: Any, label: str, *, default: int = 0) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val > _MAX_SAFE_COUNT:
        raise ValueError(f"{label} must be a non-negative integer <= {_MAX_SAFE_COUNT}")
    return val


def _optional_finite_number(
    val: Any,
    label: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        num = float(val)
    except OverflowError as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(num):
        raise ValueError(f"{label} must be a finite number")
    if min_val is not None and num < min_val:
        raise ValueError(f"{label} must be >= {min_val}")
    if max_val is not None and num > max_val:
        raise ValueError(f"{label} must be <= {max_val}")
    return round(num, 2)


def _optional_pct(val: Any, label: str) -> float | None:
    return _optional_finite_number(val, label, min_val=0.0, max_val=100.0)


def _extract_technical_score(report: dict[str, Any]) -> float | None:
    candidates: list[Any] = [
        report.get("score"),
        report.get("overall_score"),
        report.get("average_score"),
    ]
    summary = report.get("summary")
    if isinstance(summary, dict):
        candidates.extend(
            [
                summary.get("score"),
                summary.get("overall_score"),
                summary.get("average_score"),
            ]
        )
    for raw in candidates:
        if raw is None:
            continue
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            try:
                num = float(raw)
            except OverflowError as exc:
                raise ValueError("technical score must be a finite number") from exc
            if not math.isfinite(num):
                raise ValueError("technical score must be a finite number")
            return round(num, 2)
    return None


def _weighted_engine_metric(engine_summary: Any, field: str) -> float | None:
    if not isinstance(engine_summary, list) or not engine_summary:
        return None
    weighted_sum = Decimal(0)
    total_runs = 0
    for idx, row in enumerate(engine_summary):
        if not isinstance(row, dict):
            continue
        val = _optional_pct(row.get(field), f"engine_summary[{idx}].{field}")
        if val is None:
            continue
        raw_runs = _require_nonneg_runs(
            row.get("runs", 1), f"engine_summary[{idx}].runs", default=1
        )
        weight = raw_runs if raw_runs > 0 else 0
        weighted_sum += Decimal(str(val)) * Decimal(weight)
        total_runs += weight
    if total_runs <= 0:
        return None
    avg = float(weighted_sum / Decimal(total_runs))
    if not math.isfinite(avg):
        raise ValueError(f"engine_summary weighted {field} must be finite")
    return round(avg, 2)


def _extract_ai_visibility_readiness(
    brand_audit: dict[str, Any] | None,
    report: dict[str, Any],
    *,
    technical_passed: bool,
) -> dict[str, Any]:
    source: dict[str, Any] | None = None
    if brand_audit is not None:
        if not isinstance(brand_audit, dict):
            raise ValueError("brand_audit must be a JSON object")
        source = brand_audit
    elif isinstance(report.get("unbranded_summary"), dict) or isinstance(
        report.get("engine_summary"), list
    ):
        source = report

    if source is None:
        return {
            "status": "not_measured",
            "mention_rate": None,
            "link_rate": None,
            "fact_accuracy_pct": None,
            "zero_citations_warning": False,
            "note": (
                "AI visibility was not measured in this run. Clean technical SEO never masks "
                "unmeasured or zero AI citations — run `geo-seo brand-audit` and pass "
                "`--brand-audit` to measure AI mention, link, and fact accuracy rates."
            ),
        }

    if "runs" in source and source["runs"] is not None:
        _require_nonneg_runs(source["runs"], "brand_audit.runs")

    unbranded = source.get("unbranded_summary") if isinstance(source.get("unbranded_summary"), dict) else None
    branded = source.get("branded_summary") if isinstance(source.get("branded_summary"), dict) else None
    engine_summary = source.get("engine_summary")

    unbranded_runs = (
        _require_nonneg_runs(unbranded.get("runs"), "brand_audit.unbranded_summary.runs", default=0)
        if unbranded is not None
        else 0
    )
    branded_runs = (
        _require_nonneg_runs(branded.get("runs"), "brand_audit.branded_summary.runs", default=0)
        if branded is not None
        else 0
    )

    mention_rate: float | None = None
    if unbranded is not None and unbranded_runs > 0:
        mention_rate = _optional_pct(
            unbranded.get("mention_rate_pct", unbranded.get("visibility_pct")),
            "brand_audit.unbranded_summary.mention_rate_pct",
        )
    if mention_rate is None:
        raw_m = source.get("mention_rate_pct", source.get("mention_rate"))
        if raw_m is not None:
            mention_rate = _optional_pct(raw_m, "brand_audit.mention_rate")
    if mention_rate is None:
        mention_rate = _weighted_engine_metric(engine_summary, "mention_rate_pct")
    if mention_rate is None and branded is not None and branded_runs > 0:
        mention_rate = _optional_pct(
            branded.get("mention_rate_pct"), "brand_audit.branded_summary.mention_rate_pct"
        )

    link_rate: float | None = None
    if unbranded is not None and unbranded_runs > 0:
        link_rate = _optional_pct(
            unbranded.get("direct_link_pct", unbranded.get("link_rate_pct")),
            "brand_audit.unbranded_summary.direct_link_pct",
        )
    if link_rate is None:
        raw_l = source.get("link_rate_pct", source.get("link_rate", source.get("direct_link_pct")))
        if raw_l is not None:
            link_rate = _optional_pct(raw_l, "brand_audit.link_rate")
    if link_rate is None:
        link_rate = _weighted_engine_metric(engine_summary, "link_rate_pct")
    if link_rate is None and branded is not None and branded_runs > 0:
        link_rate = _optional_pct(
            branded.get("direct_link_pct", branded.get("link_rate_pct")),
            "brand_audit.branded_summary.direct_link_pct",
        )

    fact_accuracy_pct: float | None = None
    if branded is not None and branded.get("fact_accuracy_pct") is not None:
        fact_accuracy_pct = _optional_pct(
            branded.get("fact_accuracy_pct"), "brand_audit.branded_summary.fact_accuracy_pct"
        )
    if fact_accuracy_pct is None:
        raw_fa = source.get("fact_accuracy_pct", source.get("fact_accuracy"))
        if raw_fa is not None:
            fact_accuracy_pct = _optional_pct(raw_fa, "brand_audit.fact_accuracy_pct")

    if mention_rate is None and link_rate is None and fact_accuracy_pct is None:
        return {
            "status": "not_measured",
            "mention_rate": None,
            "link_rate": None,
            "fact_accuracy_pct": None,
            "zero_citations_warning": False,
            "note": (
                "AI visibility was not measured in this run (no brand-audit visibility metrics "
                "present). Clean technical SEO never masks unmeasured or zero AI citations."
            ),
        }

    zero_vis = (mention_rate is not None and mention_rate == 0.0) or (
        link_rate is not None and link_rate == 0.0
    )
    if technical_passed and zero_vis:
        note = (
            "Technical SEO passed, but AI mention_rate or link_rate is 0%. "
            "Clean technical SEO never masks unmeasured or zero AI citations."
        )
    else:
        note = (
            "AI visibility readiness evaluated independently from technical SEO health. "
            "Clean technical SEO never masks unmeasured or zero AI citations."
        )

    out: dict[str, Any] = {
        "status": "evaluated",
        "mention_rate": mention_rate,
        "link_rate": link_rate,
        "fact_accuracy_pct": fact_accuracy_pct,
        "zero_citations_warning": zero_vis,
        "note": note,
    }
    if isinstance(source.get("brand"), str) and source["brand"].strip():
        out["brand"] = source["brand"].strip()
    return out


def evaluate_gate(
    report: dict[str, Any],
    *,
    baseline: dict[str, Any] | None = None,
    max_high: int = 0,
    max_medium: int | None = None,
    max_total: int | None = None,
    require_complete: bool = False,
    ignore_codes: list[str] | None = None,
    brand_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ignored = {c.strip() for c in (ignore_codes or []) if c.strip()}
    raw_findings, raw_tech_findings, has_technical_audit = _extract_findings_split(report)
    findings = [f for f in raw_findings if f["code"] not in ignored]
    tech_findings = [f for f in raw_tech_findings if f["code"] not in ignored]
    counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        counts[_severity_bucket(f["severity"])] += 1
    actionable_total = counts["high"] + counts["medium"] + counts["low"]

    tech_counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in tech_findings:
        tech_counts[_severity_bucket(f["severity"])] += 1
    tech_actionable_total = tech_counts["high"] + tech_counts["medium"] + tech_counts["low"]

    reasons: list[str] = []
    tech_reasons: list[str] = []
    if require_complete:
        if report.get("crawl_truncated") is True:
            reasons.append("crawl_truncated=true (incomplete audit)")
            tech_reasons.append("crawl_truncated=true (incomplete audit)")
        if report.get("audit_complete") is False:
            reasons.append("audit_complete=false (robots-disallowed or truncated paths)")
            tech_reasons.append("audit_complete=false (robots-disallowed or truncated paths)")
    if counts["high"] > max_high:
        reasons.append(f"high findings {counts['high']} > max_high {max_high}")
    if max_medium is not None and counts["medium"] > max_medium:
        reasons.append(f"medium findings {counts['medium']} > max_medium {max_medium}")
    if max_total is not None and actionable_total > max_total:
        reasons.append(f"actionable findings {actionable_total} > max_total {max_total}")

    if has_technical_audit:
        if tech_counts["high"] > max_high:
            tech_reasons.append(f"high findings {tech_counts['high']} > max_high {max_high}")
        if max_medium is not None and tech_counts["medium"] > max_medium:
            tech_reasons.append(f"medium findings {tech_counts['medium']} > max_medium {max_medium}")
        if max_total is not None and tech_actionable_total > max_total:
            tech_reasons.append(f"actionable findings {tech_actionable_total} > max_total {max_total}")

    new_regressions: list[dict[str, Any]] = []
    resolved_count = 0
    if baseline is not None:
        base_all, base_tech_raw, base_has_tech = _extract_findings_split(baseline)
        base_findings = [f for f in base_all if f["code"] not in ignored]
        base_ranks: dict[tuple[str, str], int] = {}
        for f in base_findings:
            rank = _SEVERITY_RANK[_severity_bucket(f["severity"])]
            if rank > 0:
                sig = _sig(f)
                if rank > base_ranks.get(sig, 0):
                    base_ranks[sig] = rank
        curr_ranks: dict[tuple[str, str], int] = {}
        seen_reg_sigs: set[tuple[str, str]] = set()
        for f in findings:
            rank = _SEVERITY_RANK[_severity_bucket(f["severity"])]
            if rank <= 0:
                continue
            sig = _sig(f)
            if rank > curr_ranks.get(sig, 0):
                curr_ranks[sig] = rank
            prev_rank = base_ranks.get(sig)
            if prev_rank is None:
                if sig not in seen_reg_sigs:
                    seen_reg_sigs.add(sig)
                    new_regressions.append(f)
            elif rank > prev_rank and sig not in seen_reg_sigs:
                seen_reg_sigs.add(sig)
                new_regressions.append(
                    {
                        **f,
                        "regression_type": "severity_worsened",
                        "baseline_severity": _RANK_TO_BUCKET[prev_rank],
                    }
                )
        resolved_count = len(set(base_ranks) - set(curr_ranks))
        if new_regressions:
            reasons.append(f"{len(new_regressions)} new regression finding(s) vs baseline")

        if has_technical_audit and base_has_tech:
            base_tech_findings = [f for f in base_tech_raw if f["code"] not in ignored]
            base_tech_ranks: dict[tuple[str, str], int] = {}
            for f in base_tech_findings:
                rank = _SEVERITY_RANK[_severity_bucket(f["severity"])]
                if rank > 0:
                    sig = _sig(f)
                    if rank > base_tech_ranks.get(sig, 0):
                        base_tech_ranks[sig] = rank
            tech_reg_sigs: set[tuple[str, str]] = set()
            for f in tech_findings:
                rank = _SEVERITY_RANK[_severity_bucket(f["severity"])]
                if rank <= 0:
                    continue
                sig = _sig(f)
                prev_rank = base_tech_ranks.get(sig)
                if prev_rank is None or rank > prev_rank:
                    tech_reg_sigs.add(sig)
            if tech_reg_sigs:
                tech_reasons.append(f"{len(tech_reg_sigs)} new technical regression finding(s) vs baseline")

    passed = not reasons
    technical_score = _extract_technical_score(report) if has_technical_audit else None
    tech_passed = (not tech_reasons) if has_technical_audit else False
    ai_visibility = _extract_ai_visibility_readiness(
        brand_audit, report, technical_passed=tech_passed
    )
    if has_technical_audit:
        technical_seo_health: dict[str, Any] = {
            "status": "pass" if tech_passed else "fail",
            "passed": tech_passed,
            "counts": dict(tech_counts),
            "actionable_total": tech_actionable_total,
            "score": technical_score,
        }
    else:
        technical_seo_health = {
            "status": "not_measured",
            "passed": None,
            "counts": {"high": 0, "medium": 0, "low": 0, "info": 0},
            "actionable_total": 0,
            "score": None,
        }
    unblended_summary = {
        "blended": False,
        "note": _UNBLENDED_NOTE,
        "technical_seo_health": technical_seo_health,
        "ai_visibility_readiness": ai_visibility,
    }
    return {
        "ok": passed,
        "passed": passed,
        "counts": counts,
        "actionable_total": actionable_total,
        "ignored_codes": sorted(ignored),
        "new_regressions": new_regressions,
        "resolved_since_baseline": resolved_count,
        "failure_reasons": reasons,
        "unblended_summary": unblended_summary,
    }


evaluate_ci_gate = evaluate_gate


def _fmt_opt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value}%"


def _render_md(result: dict[str, Any]) -> str:
    status = "PASS" if result["passed"] else "FAIL"
    lines = [
        f"# GEO/SEO CI Regression Gate: {status}",
        "",
        f"- High: {result['counts']['high']}",
        f"- Medium: {result['counts']['medium']}",
        f"- Low: {result['counts']['low']}",
        f"- Info: {result['counts']['info']}",
        f"- Actionable total: {result['actionable_total']}",
    ]
    unblended = result.get("unblended_summary")
    if isinstance(unblended, dict):
        tech = unblended.get("technical_seo_health") or {}
        ai_vis = unblended.get("ai_visibility_readiness") or {}
        tech_status = str(tech.get("status", status))
        tech_display = "`not_measured`" if tech_status == "not_measured" else f"**{tech_status.upper()}**"
        lines.extend(
            [
                "",
                "## Unblended Summary (Technical SEO vs AI Visibility)",
                "",
                f"- Technical SEO health: {tech_display}"
                + (f" (score: {tech['score']})" if tech.get("score") is not None else ""),
                f"- AI visibility readiness: `{ai_vis.get('status', 'not_measured')}`"
                + (
                    f" (mention_rate: {_fmt_opt_pct(ai_vis.get('mention_rate'))}, "
                    f"link_rate: {_fmt_opt_pct(ai_vis.get('link_rate'))}, "
                    f"fact_accuracy_pct: {_fmt_opt_pct(ai_vis.get('fact_accuracy_pct'))})"
                    if ai_vis.get("status") == "evaluated"
                    else ""
                ),
                f"- Note: {ai_vis.get('note', _UNBLENDED_NOTE)}",
            ]
        )
    if result["failure_reasons"]:
        lines.append("")
        lines.append("## Failure Reasons")
        for r in result["failure_reasons"]:
            lines.append(f"- {r}")
    if result["new_regressions"]:
        lines.append("")
        lines.append("## New Regressions vs Baseline")
        for f in result["new_regressions"]:
            lines.append(f"- `[{f['severity']}] {f['code']}` {f['url']} — {f['message']}")
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument("report", type=Path, help="Path to JSON report from geo-seo or geo-seo-site-verify")
    parser.add_argument("--baseline", type=Path, help="Optional baseline JSON report for regression diff")
    parser.add_argument("--max-high", type=int, default=0, help="Maximum allowed high/error findings (default 0)")
    parser.add_argument("--max-medium", type=int, help="Optional maximum allowed medium/warning findings")
    parser.add_argument("--max-total", type=int, help="Optional maximum allowed non-info findings")
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="Fail if audit_complete is false or crawl_truncated is true",
    )
    parser.add_argument(
        "--ignore-code",
        action="append",
        default=[],
        help="Finding code to ignore (repeatable)",
    )
    parser.add_argument(
        "--brand-audit",
        type=Path,
        help="Optional brand-audit JSON report for unblended AI visibility readiness summary",
    )
    report_options(parser)


def run(args) -> int:
    report = decode_json(read_text(args.report), str(args.report))
    baseline = decode_json(read_text(args.baseline), str(args.baseline)) if args.baseline else None
    brand_audit = (
        decode_json(read_text(args.brand_audit), str(args.brand_audit))
        if getattr(args, "brand_audit", None)
        else None
    )
    result = evaluate_gate(
        report,
        baseline=baseline,
        max_high=args.max_high,
        max_medium=args.max_medium,
        max_total=args.max_total,
        require_complete=args.require_complete,
        ignore_codes=args.ignore_code,
        brand_audit=brand_audit,
    )
    emit(args, result, _render_md(result), inputs=(args.report, args.baseline, getattr(args, "brand_audit", None)))
    return 0 if result["passed"] else 1
