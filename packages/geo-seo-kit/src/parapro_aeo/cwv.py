"""Offline mobile Lighthouse budget checks.

Local lab limits are LCP 2500 ms, INP 200 ms, CLS 0.1 and TTFB 800 ms.
Decoded HTML limits in KiB are home 150, research 300, faq 180 and es 200.
These starting budgets are configurable and do not establish field performance.
Example override for one template in a --budgets JSON file:
{"home":{"lcp_ms":2400,"inp_ms":180,"cls":0.1,"ttfb_ms":750,"html_bytes":153600}}
"""

from decimal import Decimal
import json
import math
from pathlib import Path
from urllib.parse import urldefrag, urlsplit


# Local starting budgets. HTML means decoded main-document bytes, excluding frames.
BUDGETS = {
    template: dict(lcp_ms=2500, inp_ms=200, cls=0.1, ttfb_ms=800, html_bytes=kib * 1024)
    for template, kib in {"home": 150, "research": 300, "faq": 180, "es": 200}.items()
}


def number(value, name):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"invalid {name}")
    return value


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _reject_constant(token):
    raise ValueError(f"invalid JSON constant: {token}")


def read(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8-sig"),
        object_pairs_hook=unique,
        parse_constant=_reject_constant,
    )


def mobile(report):
    report = report.get("lighthouseResult", report)
    if report.get("runtimeError") or report["configSettings"]["formFactor"] != "mobile":
        raise ValueError("requires a successful mobile Lighthouse run")
    url = (
        report.get("mainDocumentUrl")
        or report.get("finalDisplayedUrl")
        or report.get("finalUrl")
    )
    if (
        not isinstance(url, str)
        or urlsplit(url).scheme not in ("http", "https")
        or not urlsplit(url).hostname
    ):
        raise ValueError("missing document URL")
    return urldefrag(url)[0], report["audits"]


def audit(audits, key):
    item = audits[key]
    if item.get("errorMessage") or item.get("scoreDisplayMode") == "error":
        raise ValueError(f"failed audit {key}")
    return item


def measure(report, interaction=None):
    url, audits = mobile(report)
    documents = [
        r
        for r in audit(audits, "network-requests")["details"]["items"]
        if isinstance(r, dict)
        and r.get("resourceType") == "Document"
        and isinstance(r.get("url"), str)
        and urldefrag(r["url"])[0] == url
        and r.get("experimentalFromMainFrame", True) is True
    ]
    if len(documents) != 1:
        raise ValueError("need one matching main document")
    doc = documents[0]
    mime = doc.get("mimeType", "text/html")
    mime_base = mime.split(";", 1)[0].strip().lower() if isinstance(mime, str) else ""
    if (
        doc.get("statusCode", 200) != 200
        or mime_base != "text/html"
        or doc.get("finished", True) is not True
    ):
        raise ValueError("expected successful HTML document")
    size = number(doc["resourceSize"], "html_bytes")
    if type(size) is not int or size == 0:
        raise ValueError("expected positive integer resourceSize")
    metrics = audit(audits, "metrics")["details"]["items"][0]
    values = {
        "lcp_ms": number(
            audit(audits, "largest-contentful-paint")["numericValue"], "LCP"
        ),
        "cls": number(audit(audits, "cumulative-layout-shift")["numericValue"], "CLS"),
        "ttfb_ms": number(metrics["timeToFirstByte"], "TTFB"),
        "html_bytes": size,
    }
    if interaction is not None:
        other_url, audits = mobile(interaction)
        if other_url != url:
            raise ValueError("interaction URL mismatch")
    key = "interaction-to-next-paint"
    inp = audit(audits, key) if key in audits else {}
    raw = inp.get("numericValue")
    values["inp_ms"] = None if raw is None else number(raw, "INP")
    return url, values


def check(
    template,
    report,
    baseline=None,
    *,
    interaction=None,
    baseline_interaction=None,
    tolerance_pct=0,
    budgets=None,
):
    limits = BUDGETS[template] if budgets is None else budgets[template]
    if not isinstance(limits, dict) or limits.keys() != BUDGETS[template].keys():
        raise ValueError("provide all five budget metrics for the selected template")
    for name, limit in limits.items():
        number(limit, name)
    number(tolerance_pct, "regression tolerance")
    url, values = measure(report, interaction)
    old = {}
    if baseline is not None:
        previous_url, old = measure(baseline, baseline_interaction)
        if previous_url != url:
            raise ValueError("baseline URL mismatch")
    elif baseline_interaction is not None:
        raise ValueError("baseline interaction needs a baseline")
    failures, rows = [], {}
    for name, limit in limits.items():
        value, before = values[name], old.get(name)
        delta = None if before is None or value is None else value - before
        if value is None or (old and before is None):
            failures.append(f"{name} unknown")
        if value is not None and value > limit:
            failures.append(f"{name} over budget")
        if delta is not None and Decimal(str(value)) > Decimal(str(before)) * (
            Decimal(1) + Decimal(str(tolerance_pct)) / Decimal(100)
        ):
            failures.append(f"{name} regression")
        rows[name] = dict(current=value, limit=limit, baseline=before, delta=delta)
    return dict(
        template=template,
        url=url,
        lab=rows,
        field_p75="unknown",
        failures=failures,
        ok=not failures,
    )


def configure(parser):
    parser.epilog = (
        "Use a same-page mobile timespan report for INP if absent in navigation. "
        "Missing INP blocks approval. Field p75 is separate. "
        "Exit 0 pass, 1 blocked, 2 invalid input."
    )
    parser.add_argument("report", type=Path, help="Local mobile Lighthouse or PSI JSON")
    parser.add_argument("--template", choices=BUDGETS, required=True)
    parser.add_argument(
        "--budgets",
        type=Path,
        help="JSON limits by template, keys: lcp_ms, inp_ms, cls, ttfb_ms, html_bytes",
    )
    for arg in ("baseline", "interaction", "baseline-interaction"):
        parser.add_argument("--" + arg, type=Path)
    parser.add_argument(
        "--tolerance-pct",
        type=float,
        default=0,
        help="per-metric increase allowed vs baseline, default zero",
    )


def run(args):
    inputs = {
        name: read(path)
        for name in ("report", "budgets", "baseline", "interaction", "baseline_interaction")
        if (path := getattr(args, name)) is not None
    }
    if any(not isinstance(value, dict) for value in inputs.values()):
        raise ValueError("Expected a JSON object for each Lighthouse input")
    try:
        result = check(args.template, tolerance_pct=args.tolerance_pct, **inputs)
    except (AttributeError, IndexError) as exc:
        raise ValueError("Invalid Lighthouse report structure") from exc
    print(json.dumps(result, indent=2, allow_nan=False))
    return int(not result["ok"])
