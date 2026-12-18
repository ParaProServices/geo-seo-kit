"""Deterministic CI regression gate for geo-seo and geo-seo-site-verify JSON reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import decode_json, emit, read_text, report_options


_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}
_RANK_TO_BUCKET = {0: "info", 1: "low", 2: "medium", 3: "high"}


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


def _extract_findings(report: Any) -> list[dict[str, Any]]:
    if not isinstance(report, dict):
        raise ValueError("Report must be a JSON object")
    items: list[dict[str, Any]] = []
    recognized = False

    if isinstance(report.get("findings"), list):
        recognized = True
        for f in report["findings"]:
            if isinstance(f, dict):
                _append_finding(
                    items,
                    code=str(f.get("code") or f.get("rule") or "unknown"),
                    severity=str(f.get("severity") or "medium").lower(),
                    url=str(f.get("url") or ""),
                    urls=f.get("urls"),
                    message=str(f.get("message") or ""),
                )

    for key in ("pages", "pairs"):
        if not isinstance(report.get(key), list):
            continue
        recognized = True
        for p in report[key]:
            if not isinstance(p, dict):
                continue
            p_url = str(p.get("url") or p.get("source") or "")
            if key == "pairs":
                languages = report.get("language_pair") or ["en", "es"]
                p_url = " ".join(str(p.get(lang, "")) for lang in languages).strip()
            for f in p.get("findings") or []:
                if isinstance(f, dict):
                    _append_finding(
                        items,
                        code=str(f.get("code") or f.get("rule") or "unknown"),
                        severity=str(f.get("severity") or "warning").lower(),
                        url=str(f.get("url") or p_url),
                        urls=f.get("urls"),
                        message=str(f.get("message") or ""),
                    )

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
        for a in report["silent_block_alerts"]:
            if isinstance(a, dict):
                items.append(
                    {
                        "code": "silent_ai_bot_block",
                        "severity": "high",
                        "url": str(a.get("bot") or ""),
                        "message": f"{a.get('bot')} blocked {a.get('blocked_hits')} times",
                    }
                )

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


def evaluate_gate(
    report: dict[str, Any],
    *,
    baseline: dict[str, Any] | None = None,
    max_high: int = 0,
    max_medium: int | None = None,
    max_total: int | None = None,
    require_complete: bool = False,
    ignore_codes: list[str] | None = None,
) -> dict[str, Any]:
    ignored = {c.strip() for c in (ignore_codes or []) if c.strip()}
    raw_findings = _extract_findings(report)
    findings = [f for f in raw_findings if f["code"] not in ignored]
    counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        counts[_severity_bucket(f["severity"])] += 1
    actionable_total = counts["high"] + counts["medium"] + counts["low"]

    reasons: list[str] = []
    if require_complete:
        if report.get("crawl_truncated") is True:
            reasons.append("crawl_truncated=true (incomplete audit)")
        if report.get("audit_complete") is False:
            reasons.append("audit_complete=false (robots-disallowed or truncated paths)")
    if counts["high"] > max_high:
        reasons.append(f"high findings {counts['high']} > max_high {max_high}")
    if max_medium is not None and counts["medium"] > max_medium:
        reasons.append(f"medium findings {counts['medium']} > max_medium {max_medium}")
    if max_total is not None and actionable_total > max_total:
        reasons.append(f"actionable findings {actionable_total} > max_total {max_total}")

    new_regressions: list[dict[str, Any]] = []
    resolved_count = 0
    if baseline is not None:
        base_findings = [f for f in _extract_findings(baseline) if f["code"] not in ignored]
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

    passed = not reasons
    return {
        "ok": passed,
        "passed": passed,
        "counts": counts,
        "actionable_total": actionable_total,
        "ignored_codes": sorted(ignored),
        "new_regressions": new_regressions,
        "resolved_since_baseline": resolved_count,
        "failure_reasons": reasons,
    }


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
    report_options(parser)


def run(args) -> int:
    report = decode_json(read_text(args.report), str(args.report))
    baseline = decode_json(read_text(args.baseline), str(args.baseline)) if args.baseline else None
    result = evaluate_gate(
        report,
        baseline=baseline,
        max_high=args.max_high,
        max_medium=args.max_medium,
        max_total=args.max_total,
        require_complete=args.require_complete,
        ignore_codes=args.ignore_code,
    )
    emit(args, result, _render_md(result), inputs=(args.report, args.baseline))
    return 0 if result["passed"] else 1
