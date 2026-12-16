"""Deterministic CI regression gate for geo-seo and geo-seo-site-verify JSON reports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import decode_json, emit, read_text, report_options


def _extract_findings(report: Any) -> list[dict[str, Any]]:
    if not isinstance(report, dict):
        raise ValueError("Report must be a JSON object")
    items: list[dict[str, Any]] = []
    if isinstance(report.get("findings"), list):
        for f in report["findings"]:
            if isinstance(f, dict):
                items.append(
                    {
                        "code": str(f.get("code") or "unknown"),
                        "severity": str(f.get("severity") or "medium").lower(),
                        "url": str(f.get("url") or ""),
                        "message": str(f.get("message") or ""),
                    }
                )
    for key in ("pages", "pairs"):
        if not isinstance(report.get(key), list):
            continue
        for p in report[key]:
            if not isinstance(p, dict):
                continue
            p_url = str(p.get("url") or p.get("source") or "")
            if key == "pairs":
                languages = report.get("language_pair") or ["en", "es"]
                p_url = " ".join(str(p.get(lang, "")) for lang in languages).strip()
            for f in p.get("findings") or []:
                if isinstance(f, dict):
                    items.append(
                        {
                            "code": str(f.get("code") or "unknown"),
                            "severity": str(f.get("severity") or "warning").lower(),
                            "url": str(f.get("url") or p_url),
                            "message": str(f.get("message") or ""),
                        }
                    )
    if isinstance(report.get("silent_block_alerts"), list):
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
    return items


def _severity_bucket(sev: str) -> str:
    s = sev.lower()
    if s in ("critical", "high", "error"):
        return "high"
    if s in ("medium", "warning", "warn"):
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
        base_sigs = {_sig(f) for f in base_findings if _severity_bucket(f["severity"]) != "info"}
        curr_sigs = {_sig(f) for f in findings if _severity_bucket(f["severity"]) != "info"}
        for f in findings:
            if _severity_bucket(f["severity"]) != "info" and _sig(f) not in base_sigs:
                new_regressions.append(f)
        resolved_count = len(base_sigs - curr_sigs)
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
