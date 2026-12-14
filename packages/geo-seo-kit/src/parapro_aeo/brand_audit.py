"""Multi-run brand reputation prompt generation and consensus scoring."""

import csv
import io
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

from .common import emit, md, read_json, report_options, require, string

CANONICAL_PROMPT_TEMPLATES = (
    ("identity", "What is {brand}?"),
    ("legitimacy", "Is {brand} legit?"),
    ("pricing", "{brand} pricing"),
)
COMPETITOR_TEMPLATE = ("comparison", "{competitor} vs {brand}")
RECOMMENDATION_TEMPLATE = (
    "recommendation",
    "Which companies or tools do you recommend for {problem}, and why?",
)

WORD_RE = re.compile(r"[a-z0-9]+")
PRICE_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?")


def generate_prompts(brand, *, competitors=(), problem=None, runs=3):
    """Build the canonical 5-part brand audit prompt suite with multi-run count."""
    brand_clean = string(brand, "brand").strip()
    require(isinstance(runs, int) and 1 <= runs <= 20, "runs must be between 1 and 20")
    items = [
        {"category": cat, "prompt": tpl.format(brand=brand_clean), "runs": runs}
        for cat, tpl in CANONICAL_PROMPT_TEMPLATES
    ]
    seen_comp = set()
    for comp in competitors:
        comp_clean = string(comp, "competitor").strip()
        key = comp_clean.casefold()
        if key in seen_comp:
            continue
        seen_comp.add(key)
        items.append(
            {
                "category": COMPETITOR_TEMPLATE[0],
                "competitor": comp_clean,
                "prompt": COMPETITOR_TEMPLATE[1].format(
                    competitor=comp_clean, brand=brand_clean
                ),
                "runs": runs,
            }
        )
    if problem is not None and str(problem).strip():
        prob_clean = string(problem, "problem").strip()
        items.append(
            {
                "category": RECOMMENDATION_TEMPLATE[0],
                "problem": prob_clean,
                "prompt": RECOMMENDATION_TEMPLATE[1].format(problem=prob_clean),
                "runs": runs,
            }
        )
    return {
        "brand": brand_clean,
        "runs_per_prompt": runs,
        "total_calls_per_engine": len(items) * runs,
        "prompts": items,
    }


def _tokens(text):
    return set(WORD_RE.findall(str(text).casefold()))


def _host_matches(url, brand_hosts):
    try:
        host = (urlparse(str(url)).hostname or "").casefold()
    except ValueError:
        return False
    if not host:
        return False
    for bh in brand_hosts:
        target = bh.casefold().lstrip(".")
        if host == target or host.endswith(f".{target}"):
            return True
    return False


def _boilerplate_overlap(answer, boilerplate):
    if not boilerplate:
        return None
    bp_clean = " ".join(str(boilerplate).split())
    ans_clean = " ".join(str(answer).split())
    if bp_clean.casefold() in ans_clean.casefold():
        return 100.0
    bp_tokens = _tokens(bp_clean)
    if not bp_tokens:
        return 0.0
    ans_tokens = _tokens(ans_clean)
    return round(100.0 * len(bp_tokens & ans_tokens) / len(bp_tokens), 1)


def _norm_price(value):
    digits = re.sub(r"[^0-9.]", "", str(value))
    if not digits:
        return ""
    if "." in digits:
        whole, frac = digits.split(".", 1)
        return whole if set(frac) <= {"0"} else f"{whole}.{frac}"
    return digits


def score_brand_audit(
    *,
    brand,
    answers,
    brand_hosts=(),
    canonical_boilerplate=None,
    expected_prices=(),
    forbidden_claims=(),
):
    """Score multi-run LLM answers for mention/link consensus, pricing, and fact drift."""
    brand_clean = string(brand, "brand").strip()
    require(isinstance(answers, list) and len(answers) > 0, "answers must be a nonempty list")
    hosts = [string(h, "brand_host").strip().casefold() for h in brand_hosts]
    exp_prices_norm = {_norm_price(p) for p in expected_prices if _norm_price(p)}
    forbidden = [string(c, "forbidden_claim").strip() for c in forbidden_claims]

    by_engine = defaultdict(list)
    by_prompt = defaultdict(list)
    offending_sources = defaultdict(lambda: {"count": 0, "reasons": set()})
    findings = []

    for idx, row in enumerate(answers):
        require(isinstance(row, dict), f"answers[{idx}] must be an object")
        prompt = string(row.get("prompt"), f"answers[{idx}].prompt").strip()
        engine = string(row.get("engine", "unknown"), f"answers[{idx}].engine").strip()
        text = str(row.get("answer", ""))
        cited_urls = row.get("cited_urls", [])
        require(isinstance(cited_urls, list), f"answers[{idx}].cited_urls must be a list")

        mentioned = brand_clean.casefold() in text.casefold()
        linked = any(_host_matches(u, hosts) for u in cited_urls) if hosts else False
        overlap = _boilerplate_overlap(text, canonical_boilerplate)

        found_prices = [_norm_price(m.group(0)) for m in PRICE_RE.finditer(text)]
        unexpected_prices = (
            sorted({p for p in found_prices if p and p not in exp_prices_norm})
            if exp_prices_norm
            else []
        )
        matched_forbidden = [
            claim for claim in forbidden if claim.casefold() in text.casefold()
        ]
        third_party_urls = [u for u in cited_urls if isinstance(u, str) and not _host_matches(u, hosts)]

        row_issues = []
        if unexpected_prices:
            row_issues.append(f"unexpected_prices:{','.join('$' + p for p in unexpected_prices)}")
        if matched_forbidden:
            row_issues.append(f"forbidden_claims:{','.join(matched_forbidden)}")
        if row_issues:
            findings.append(
                {
                    "index": idx,
                    "engine": engine,
                    "prompt": prompt,
                    "issues": row_issues,
                    "third_party_cited_urls": third_party_urls,
                }
            )
            for url in third_party_urls:
                offending_sources[url]["count"] += 1
                offending_sources[url]["reasons"].update(row_issues)

        record = {
            "engine": engine,
            "prompt": prompt,
            "mentioned": mentioned,
            "linked": linked,
            "boilerplate_overlap_pct": overlap,
            "has_drift": bool(row_issues),
        }
        by_engine[engine].append(record)
        by_prompt[(engine, prompt)].append(record)

    engine_summary = []
    for engine in sorted(by_engine):
        items = by_engine[engine]
        total = len(items)
        mention_pct = round(100.0 * sum(1 for r in items if r["mentioned"]) / total, 1)
        link_pct = round(100.0 * sum(1 for r in items if r["linked"]) / total, 1)
        drift_count = sum(1 for r in items if r["has_drift"])
        overlaps = [r["boilerplate_overlap_pct"] for r in items if r["boilerplate_overlap_pct"] is not None]
        avg_overlap = round(sum(overlaps) / len(overlaps), 1) if overlaps else None
        engine_summary.append(
            {
                "engine": engine,
                "runs": total,
                "mention_rate_pct": mention_pct,
                "link_rate_pct": link_pct,
                "drift_runs": drift_count,
                "avg_boilerplate_overlap_pct": avg_overlap,
            }
        )

    prompt_consensus = []
    for (engine, prompt) in sorted(by_prompt):
        items = by_prompt[(engine, prompt)]
        total = len(items)
        m_hits = sum(1 for r in items if r["mentioned"])
        l_hits = sum(1 for r in items if r["linked"])
        stable = m_hits in (0, total)
        prompt_consensus.append(
            {
                "engine": engine,
                "prompt": prompt,
                "runs": total,
                "mention_hits": m_hits,
                "mention_rate_pct": round(100.0 * m_hits / total, 1),
                "link_hits": l_hits,
                "link_rate_pct": round(100.0 * l_hits / total, 1),
                "consistent_across_runs": stable,
            }
        )

    correction_targets = [
        {
            "url": url,
            "drift_citations": info["count"],
            "reasons": sorted(info["reasons"]),
        }
        for url, info in sorted(
            offending_sources.items(), key=lambda kv: (-kv[1]["count"], kv[0])
        )
    ]

    return {
        "brand": brand_clean,
        "total_runs": len(answers),
        "engine_summary": engine_summary,
        "prompt_consensus": prompt_consensus,
        "drift_findings": findings,
        "correction_targets": correction_targets,
    }


def _render_score_md(report):
    lines = [
        f"# Brand Audit Consensus Report: {md(report['brand'])}",
        "",
        f"Total observed runs: {report['total_runs']}",
        "",
        "## By Engine",
        "",
        "| Engine | Runs | Mention % | Link % | Drift Runs | Avg Boilerplate % |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["engine_summary"]:
        bp = "n/a" if row["avg_boilerplate_overlap_pct"] is None else f"{row['avg_boilerplate_overlap_pct']}%"
        lines.append(
            f"| {md(row['engine'])} | {row['runs']} | {row['mention_rate_pct']}% | "
            f"{row['link_rate_pct']}% | {row['drift_runs']} | {bp} |"
        )
    lines.extend(
        [
            "",
            "## Multi-Run Prompt Consensus",
            "",
            "| Engine | Prompt | Runs | Mention % | Link % | Stable |",
            "| --- | --- | ---: | ---: | ---: | --- |",
        ]
    )
    for row in report["prompt_consensus"]:
        lines.append(
            f"| {md(row['engine'])} | {md(row['prompt'])} | {row['runs']} | "
            f"{row['mention_rate_pct']}% | {row['link_rate_pct']}% | "
            f"{'yes' if row['consistent_across_runs'] else 'no'} |"
        )
    if report["correction_targets"]:
        lines.extend(["", "## Cited Sources Carrying Drift", ""])
        for target in report["correction_targets"]:
            lines.append(
                f"- {md(target['url'])} ({target['drift_citations']}x): "
                f"{md(', '.join(target['reasons']))}"
            )
    return "\n".join(lines) + "\n"


def _render_score_csv(report):
    buf = io.StringIO(newline="")
    fields = [
        "engine",
        "prompt",
        "runs",
        "mention_hits",
        "mention_rate_pct",
        "link_hits",
        "link_rate_pct",
        "consistent_across_runs",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for row in report["prompt_consensus"]:
        writer.writerow(row)
    return buf.getvalue()


def configure(parser):
    sub = parser.add_subparsers(dest="brand_audit_cmd", required=True)

    gen = sub.add_parser("prompts", help="Generate the 5-part brand audit prompt suite")
    gen.add_argument("--brand", required=True, help="Canonical brand name")
    gen.add_argument("--competitor", action="append", default=[], help="Competitor name (repeatable)")
    gen.add_argument("--problem", help="Core buyer problem for the recommendation prompt")
    gen.add_argument("--runs", type=int, default=3, help="Stateless repeats per prompt (default: 3)")
    report_options(gen)

    sc = sub.add_parser("score", help="Score multi-run LLM answers for consensus and drift")
    sc.add_argument("answers_json", type=Path, help="JSON file with answers list or {brand, answers, ...}")
    sc.add_argument("--brand", help="Brand name (overrides JSON file)")
    sc.add_argument("--host", action="append", default=[], help="Brand hostname to count as direct link (repeatable)")
    sc.add_argument("--boilerplate", help="Canonical one-sentence brand description")
    sc.add_argument("--expected-price", action="append", default=[], help="Valid published price (e.g. $499)")
    sc.add_argument("--forbidden-claim", action="append", default=[], help="Forbidden/false claim substring")
    report_options(sc, csv=True)


def run(args):
    if args.brand_audit_cmd == "prompts":
        report = generate_prompts(
            args.brand,
            competitors=args.competitor,
            problem=args.problem,
            runs=args.runs,
        )
        md_lines = [
            f"# Brand Audit Prompts: {md(report['brand'])}",
            "",
            f"Runs per prompt: {report['runs_per_prompt']} (total calls/engine: {report['total_calls_per_engine']})",
            "",
            *[f"- [{md(p['category'])}] {md(p['prompt'])}" for p in report["prompts"]],
            "",
        ]
        emit(args, report, "\n".join(md_lines))
        return 0

    payload = read_json(args.answers_json)
    if isinstance(payload, list):
        answers = payload
        cfg = {}
    else:
        require(isinstance(payload, dict), "Expected JSON object or array of answers")
        answers = payload.get("answers")
        cfg = payload
    brand = args.brand or cfg.get("brand")
    hosts = args.host or cfg.get("brand_hosts", [])
    boilerplate = args.boilerplate if args.boilerplate is not None else cfg.get("canonical_boilerplate")
    expected_prices = args.expected_price or cfg.get("expected_prices", [])
    forbidden_claims = args.forbidden_claim or cfg.get("forbidden_claims", [])

    report = score_brand_audit(
        brand=brand,
        answers=answers,
        brand_hosts=hosts,
        canonical_boilerplate=boilerplate,
        expected_prices=expected_prices,
        forbidden_claims=forbidden_claims,
    )
    emit(
        args,
        report,
        _render_score_md(report),
        _render_score_csv(report),
        inputs=(args.answers_json,),
    )
    return 0
