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
        frac = frac.rstrip("0")
        return f"{whole}.{frac}" if frac else whole
    return digits


def _mention_pattern(brand):
    """Match the brand as a whole word: no letter, digit or underscore may touch either end."""
    return re.compile(r"(?<!\w)" + re.escape(brand.casefold()) + r"(?!\w)")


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
    for name, values in (
        ("brand_hosts", brand_hosts),
        ("expected_prices", expected_prices),
        ("forbidden_claims", forbidden_claims),
    ):
        require(isinstance(values, (list, tuple)), f"{name} must be an array")
    hosts = [string(h, "brand_host").strip().casefold() for h in brand_hosts]
    brand_re = _mention_pattern(brand_clean)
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

        mentioned = bool(brand_re.search(text.casefold()))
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


def weighted_rate(rows, field):
    """Pool reported percentages by observation count, omitting unavailable rates."""
    total = 0
    weighted = 0.0
    for row in rows:
        if row.get(field) is not None:
            runs = int(row.get("runs", 1))
            weighted += float(row[field]) * runs
            total += runs
    return round(weighted / total, 2) if total else None


def _noise_floor_pct(base_runs, curr_runs, min_delta_pct):
    """Single-run flip noise floor (+0.2 rounding slack) so 1-of-3 jitter is not misread as verified lift."""
    smallest = min(max(1, int(base_runs or 1)), max(1, int(curr_runs or 1)))
    return max(float(min_delta_pct), round(100.0 / smallest, 1) + 0.2)


def _classify_prompt_change(base_row, curr_row, min_delta_pct):
    m_delta = round(float(curr_row["mention_rate_pct"]) - float(base_row["mention_rate_pct"]), 1)
    l_delta = round(float(curr_row["link_rate_pct"]) - float(base_row["link_rate_pct"]), 1)
    base_stable = bool(base_row.get("consistent_across_runs", True))
    curr_stable = bool(curr_row.get("consistent_across_runs", True))
    noise_floor = _noise_floor_pct(base_row.get("runs", 1), curr_row.get("runs", 1), min_delta_pct)
    strong_signal = (abs(m_delta) > noise_floor) or (abs(l_delta) > noise_floor) or (base_stable and curr_stable)

    gain = max(m_delta, l_delta)
    loss = -min(m_delta, l_delta)
    if m_delta >= 0 and gain > 0 and gain >= min_delta_pct and (curr_stable or strong_signal):
        status = "VERIFIED_LIFT"
    elif loss > 0 and loss >= min_delta_pct and (curr_stable or strong_signal):
        status = "REGRESSED"
    elif not base_stable or not curr_stable:
        status = "NOISY"
    else:
        status = "UNCHANGED"
    return m_delta, l_delta, status


def diff_brand_audits(baseline_report, current_report, *, min_delta_pct=10.0):
    """Compare baseline and current brand-audit consensus reports to separate verified lift from run noise."""
    require(isinstance(baseline_report, dict), "baseline_report must be an object")
    require(isinstance(current_report, dict), "current_report must be an object")
    require(isinstance(min_delta_pct, (int, float)) and 0.0 <= min_delta_pct <= 100.0, "min_delta_pct must be 0..100")

    base_brand = str(baseline_report.get("brand") or "").strip()
    curr_brand = str(current_report.get("brand") or base_brand).strip()
    if base_brand and curr_brand and base_brand.casefold() != curr_brand.casefold():
        raise ValueError(f"Brand mismatch between baseline ({base_brand}) and current ({curr_brand})")

    base_prompts = {
        (str(r.get("engine", "unknown")), str(r.get("prompt", "")).strip()): r
        for r in (baseline_report.get("prompt_consensus") or [])
        if isinstance(r, dict)
    }
    curr_prompts = {
        (str(r.get("engine", "unknown")), str(r.get("prompt", "")).strip()): r
        for r in (current_report.get("prompt_consensus") or [])
        if isinstance(r, dict)
    }
    require(bool(base_prompts) and bool(curr_prompts), "Both baseline and current reports require prompt_consensus")

    prompt_diffs = []
    counts = defaultdict(int)
    for key in sorted(set(base_prompts) & set(curr_prompts)):
        b_row, c_row = base_prompts[key], curr_prompts[key]
        m_delta, l_delta, status = _classify_prompt_change(b_row, c_row, float(min_delta_pct))
        counts[status] += 1
        prompt_diffs.append(
            {
                "engine": key[0],
                "prompt": key[1],
                "baseline_runs": int(b_row.get("runs", 1)),
                "current_runs": int(c_row.get("runs", 1)),
                "baseline_mention_rate_pct": float(b_row.get("mention_rate_pct", 0.0)),
                "current_mention_rate_pct": float(c_row.get("mention_rate_pct", 0.0)),
                "mention_delta_pct": m_delta,
                "baseline_link_rate_pct": float(b_row.get("link_rate_pct", 0.0)),
                "current_link_rate_pct": float(c_row.get("link_rate_pct", 0.0)),
                "link_delta_pct": l_delta,
                "baseline_consistent": bool(b_row.get("consistent_across_runs", True)),
                "current_consistent": bool(c_row.get("consistent_across_runs", True)),
                "status": status,
            }
        )

    added = [{"engine": k[0], "prompt": k[1]} for k in sorted(set(curr_prompts) - set(base_prompts))]
    removed = [{"engine": k[0], "prompt": k[1]} for k in sorted(set(base_prompts) - set(curr_prompts))]

    base_engines = {
        str(r.get("engine", "unknown")): r
        for r in (baseline_report.get("engine_summary") or [])
        if isinstance(r, dict)
    }
    curr_engines = {
        str(r.get("engine", "unknown")): r
        for r in (current_report.get("engine_summary") or [])
        if isinstance(r, dict)
    }
    engine_deltas = []
    for engine in sorted(set(base_engines) | set(curr_engines)):
        b_e = base_engines.get(engine, {})
        c_e = curr_engines.get(engine, {})
        b_m = float(b_e.get("mention_rate_pct", 0.0))
        c_m = float(c_e.get("mention_rate_pct", 0.0))
        b_l = float(b_e.get("link_rate_pct", 0.0))
        c_l = float(c_e.get("link_rate_pct", 0.0))
        b_d = int(b_e.get("drift_runs", 0))
        c_d = int(c_e.get("drift_runs", 0))
        engine_deltas.append(
            {
                "engine": engine,
                "baseline_mention_rate_pct": b_m,
                "current_mention_rate_pct": c_m,
                "mention_delta_pct": round(c_m - b_m, 1),
                "baseline_link_rate_pct": b_l,
                "current_link_rate_pct": c_l,
                "link_delta_pct": round(c_l - b_l, 1),
                "drift_runs_delta": c_d - b_d,
            }
        )

    base_targets = {str(t.get("url")) for t in (baseline_report.get("correction_targets") or []) if isinstance(t, dict) and t.get("url")}
    curr_targets = {str(t.get("url")) for t in (current_report.get("correction_targets") or []) if isinstance(t, dict) and t.get("url")}

    lifted = counts["VERIFIED_LIFT"]
    regressed = counts["REGRESSED"]
    noisy = counts["NOISY"]
    if lifted > 0 and regressed == 0:
        verdict = "VERIFIED_LIFT"
    elif regressed > 0 and lifted == 0:
        verdict = "REGRESSED"
    elif lifted > 0 and regressed > 0:
        verdict = "MIXED"
    elif noisy > 0:
        verdict = "NOISY"
    else:
        verdict = "UNCHANGED"

    return {
        "ok": verdict != "REGRESSED",
        "brand": curr_brand or base_brand,
        "verdict": verdict,
        "min_delta_pct": float(min_delta_pct),
        "summary": {
            "compared_prompts": len(prompt_diffs),
            "verified_lift": lifted,
            "regressed": regressed,
            "noisy": noisy,
            "unchanged": counts["UNCHANGED"],
            "added_prompts": len(added),
            "removed_prompts": len(removed),
        },
        "engine_deltas": engine_deltas,
        "prompt_diffs": prompt_diffs,
        "added_prompts": added,
        "removed_prompts": removed,
        "drift_target_churn": {
            "resolved": sorted(base_targets - curr_targets),
            "new": sorted(curr_targets - base_targets),
            "persistent": sorted(base_targets & curr_targets),
        },
    }


def trend_brand_audits(snapshots, *, min_delta_pct=10.0):
    """Aggregate chronological scored brand-audit snapshots into a longitudinal measurement series."""
    require(isinstance(snapshots, list) and len(snapshots) >= 2, "Provide at least 2 chronological snapshots")
    ordered = sorted(snapshots, key=lambda s: str(s.get("label") or s.get("date") or ""))
    series = []
    for item in ordered:
        label = str(item.get("label") or item.get("date") or "snapshot")
        rep = item["report"]
        engines = {
            str(e.get("engine", "unknown")): {
                "runs": int(e.get("runs", 0)),
                "mention_rate_pct": float(e.get("mention_rate_pct", 0.0)),
                "link_rate_pct": float(e.get("link_rate_pct", 0.0)),
                "drift_runs": int(e.get("drift_runs", 0)),
            }
            for e in (rep.get("engine_summary") or [])
            if isinstance(e, dict)
        }
        series.append({"label": label, "total_runs": int(rep.get("total_runs", 0)), "engines": engines})

    step_diffs = []
    for prev_item, curr_item in zip(ordered, ordered[1:]):
        step = diff_brand_audits(prev_item["report"], curr_item["report"], min_delta_pct=min_delta_pct)
        step_diffs.append(
            {
                "from": str(prev_item.get("label") or prev_item.get("date") or "prev"),
                "to": str(curr_item.get("label") or curr_item.get("date") or "curr"),
                "verdict": step["verdict"],
                "summary": step["summary"],
            }
        )

    cumulative = diff_brand_audits(ordered[0]["report"], ordered[-1]["report"], min_delta_pct=min_delta_pct)
    return {
        "ok": cumulative["verdict"] != "REGRESSED",
        "brand": cumulative["brand"],
        "snapshot_count": len(ordered),
        "first_label": series[0]["label"],
        "latest_label": series[-1]["label"],
        "cumulative_verdict": cumulative["verdict"],
        "cumulative_summary": cumulative["summary"],
        "cumulative_engine_deltas": cumulative["engine_deltas"],
        "step_diffs": step_diffs,
        "series": series,
    }


def _render_diff_md(report):
    s = report["summary"]
    lines = [
        f"# Brand Audit Longitudinal Diff: {md(report['brand'])}",
        "",
        f"Verdict: **{report['verdict']}** "
        f"(compared={s['compared_prompts']}, verified_lift={s['verified_lift']}, "
        f"regressed={s['regressed']}, noisy={s['noisy']}, unchanged={s['unchanged']})",
        "",
        "## Engine Deltas",
        "",
        "| Engine | Mention (Base -> Curr) | Delta | Link (Base -> Curr) | Delta | Drift Delta |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for e in report["engine_deltas"]:
        lines.append(
            f"| {md(e['engine'])} | {e['baseline_mention_rate_pct']}% -> {e['current_mention_rate_pct']}% | "
            f"{e['mention_delta_pct']:+.1f}% | {e['baseline_link_rate_pct']}% -> {e['current_link_rate_pct']}% | "
            f"{e['link_delta_pct']:+.1f}% | {e['drift_runs_delta']:+d} |"
        )
    lines.extend(
        [
            "",
            "## Per-Prompt Measurement Verification",
            "",
            "| Engine | Prompt | Mention Delta | Link Delta | Status |",
            "| --- | --- | ---: | ---: | --- |",
        ]
    )
    for row in report["prompt_diffs"]:
        lines.append(
            f"| {md(row['engine'])} | {md(row['prompt'])} | {row['mention_delta_pct']:+.1f}% | "
            f"{row['link_delta_pct']:+.1f}% | {row['status']} |"
        )
    return "\n".join(lines) + "\n"


def _render_diff_csv(report):
    buf = io.StringIO(newline="")
    fields = [
        "engine",
        "prompt",
        "baseline_runs",
        "current_runs",
        "baseline_mention_rate_pct",
        "current_mention_rate_pct",
        "mention_delta_pct",
        "baseline_link_rate_pct",
        "current_link_rate_pct",
        "link_delta_pct",
        "status",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in report["prompt_diffs"]:
        writer.writerow(row)
    return buf.getvalue()


def _render_trend_md(report):
    lines = [
        f"# Brand Audit Trend ({report['first_label']} -> {report['latest_label']}): {md(report['brand'])}",
        "",
        f"Snapshots: {report['snapshot_count']} | Cumulative Verdict: **{report['cumulative_verdict']}**",
        "",
        "## Period-Over-Period Steps",
        "",
        "| Period | Verdict | Lift | Regressed | Noisy | Unchanged |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for step in report["step_diffs"]:
        s = step["summary"]
        lines.append(
            f"| {md(step['from'])} -> {md(step['to'])} | {step['verdict']} | "
            f"{s['verified_lift']} | {s['regressed']} | {s['noisy']} | {s['unchanged']} |"
        )
    return "\n".join(lines) + "\n"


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

    df = sub.add_parser("diff", help="Compare baseline vs current scored brand-audit reports to verify lift vs noise")
    df.add_argument("baseline_json", type=Path, help="Baseline scored brand-audit JSON")
    df.add_argument("current_json", type=Path, help="Current scored brand-audit JSON")
    df.add_argument("--min-delta-pct", type=float, default=10.0, help="Minimum percentage-point shift (default: 10.0)")
    report_options(df, csv=True)

    tr = sub.add_parser("trend", help="Build a longitudinal trend across chronological scored brand-audit JSON files")
    tr.add_argument("snapshots", nargs="+", type=Path, help="Two or more scored JSON files (or a directory of *.json)")
    tr.add_argument("--min-delta-pct", type=float, default=10.0, help="Minimum percentage-point shift (default: 10.0)")
    report_options(tr)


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

    if args.brand_audit_cmd == "diff":
        report = diff_brand_audits(
            read_json(args.baseline_json),
            read_json(args.current_json),
            min_delta_pct=args.min_delta_pct,
        )
        emit(
            args,
            report,
            _render_diff_md(report),
            _render_diff_csv(report),
            inputs=(args.baseline_json, args.current_json),
        )
        return 0

    if args.brand_audit_cmd == "trend":
        files = []
        for path in args.snapshots:
            if path.is_dir():
                files.extend(sorted(path.glob("*.json")))
            else:
                files.append(path)
        snaps = [{"label": p.stem, "report": read_json(p)} for p in files]
        report = trend_brand_audits(snaps, min_delta_pct=args.min_delta_pct)
        emit(args, report, _render_trend_md(report), inputs=tuple(files))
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
