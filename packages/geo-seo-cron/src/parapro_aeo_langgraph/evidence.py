"""Project local geo-seo reports onto stable, comparable finding labels."""

import hashlib
import json
import re
from typing import Any

from .state import validated_url


def _records(raw: Any, field: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise ValueError(f"{field}: expected an array of objects")
    return raw


def _code(raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", raw):
        raise ValueError(f"{field}: invalid finding code")
    return raw


def lint_labels(page: dict[str, Any], url: str) -> set[str]:
    codes = {
        _code(item.get("code"), "lint.findings")
        for item in _records(page.get("findings", []), "lint.findings")
    }
    # A saved HTTP observation can survive even if its finding was stripped.
    # Never copy transport error text (which can contain request details).
    http = page.get("http")
    if http is not None:
        if not isinstance(http, dict):
            raise ValueError("lint.http: expected an object or null")
        error, status = http.get("error"), http.get("status")
        if error is not None and not isinstance(error, str):
            raise ValueError("lint.http.error: expected a string or null")
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError("lint.http.status: invalid HTTP status")
        if error:
            codes.add("V02.fetch")
        elif status is not None and status != 200:
            codes.add("V02.status")
    return {f"{url} {code}" for code in codes}


def pair_labels(report: dict[str, Any]) -> set[str]:
    pairs = _records(report.get("pairs", []), "lint.pairs")
    languages = report.get("language_pair", ["en", "es"])
    if (
        not isinstance(languages, list)
        or len(languages) != 2
        or not all(isinstance(lang, str) and lang for lang in languages)
    ):
        raise ValueError("lint.language_pair: expected two language names")
    labels = set()
    for pair in pairs:
        urls = [validated_url(pair.get(lang), "lint.pairs.url") for lang in languages]
        labels.update(lint_labels(pair, " ".join(urls)))
    return labels


def _page_audit(report: dict[str, Any], source: str) -> set[str]:
    labels = set()
    prefix = "schema_" if source == "schema-audit" else "md_"
    for item in _records(report.get("findings"), f"{source}.findings"):
        code = _code(item.get("code"), source)
        if not code.startswith(prefix):
            raise ValueError(f"{source}.findings: expected a {prefix} finding code")
        url = item.get("url", report.get("url"))
        if url is None:
            url = "offline://page"
        if url not in ("offline://page", "offline://page.md"):
            url = validated_url(url, f"{source}.url")
        labels.add(f"{url} {code}")
    if report.get("ok") is False and not labels:
        raise ValueError(f"{source}: unsuccessful report without findings")
    return labels


def _cwv(report: dict[str, Any]) -> set[str]:
    url = validated_url(report.get("url"), "cwv.url")
    template = _code(report.get("template"), "cwv.template")
    failures = report.get("failures")
    if not isinstance(failures, list) or not all(
        isinstance(item, str)
        and re.fullmatch(
            r"(lcp_ms|inp_ms|cls|ttfb_ms|html_bytes) (unknown|over budget|regression)",
            item,
        )
        for item in failures
    ):
        raise ValueError("cwv.failures: expected an array of metric failures")
    passed = not failures
    if "ok" in report and report["ok"] is not passed:
        raise ValueError("cwv.ok disagrees with failures")
    return {f"{url} {template} {item}" for item in failures}


def _brand(report: dict[str, Any]) -> set[str]:
    # Diff and trend already have a kit verdict. Only retain adverse results.
    for key in ("verdict", "cumulative_verdict"):
        if key in report:
            verdict = report[key]
            if verdict in ("REGRESSED", "MIXED", "INSUFFICIENT_DATA"):
                return {f"{key} {verdict}"}
            if verdict in ("VERIFIED_LIFT", "UNCHANGED", "NOISY"):
                return set()
            raise ValueError(f"brand-audit.{key}: unrecognized verdict")
    if "divergent_prompts" in report:
        field, reasons = "divergent_prompts", "divergence_reasons"
    else:
        field, reasons = "drift_findings", "issues"
    labels = set()
    for item in _records(report.get(field), f"brand-audit.{field}"):
        issues = item.get(reasons)
        if not isinstance(issues, list) or not issues:
            raise ValueError(f"brand-audit.{reasons}: expected nonempty issue list")
        for issue in issues:
            if not isinstance(issue, str):
                raise ValueError(f"brand-audit.{reasons}: expected strings")
            category = _code(issue.partition(":")[0], "brand-audit")
            # Retain per-prompt identity without copying the prompt, answer,
            # cited URLs, prices or forbidden claim text into either output.
            identity = [
                report.get("brand", ""),
                item.get("engine", ""),
                item.get("prompt", ""),
                issue,
            ]
            if not all(isinstance(value, str) for value in identity):
                raise ValueError(
                    "brand-audit: brand, engine and prompt must be strings"
                )
            ref = hashlib.sha256(
                json.dumps(identity, sort_keys=True).encode()
            ).hexdigest()[:16]
            labels.add(f"{category} [{ref}]")
    return labels


def audit_labels(source: str, report: Any) -> set[str]:
    if not isinstance(report, dict):
        raise ValueError(f"{source}: expected a report object")
    if source == "brand-audit":
        return _brand(report)
    if source == "cwv":
        return _cwv(report)
    return _page_audit(report, source)
