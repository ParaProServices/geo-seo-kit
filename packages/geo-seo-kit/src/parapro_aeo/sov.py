"""Weekly share of voice by brand and engine."""

import csv
import io
from collections import Counter, defaultdict
from datetime import date

from .common import emit, report_options
from .common import md as markdown_cell
from .network import parse_url
from .tracker import belongs_to, ledger_options, load_ledger, week

SOV_METRICS = {
    "mention": "brand_mentioned",
    "recommendation": "brand_recommended",
    "direct_citation": "brand_cited_directly",
    "placed_url_citation": "placed_urls",
}
SOV_FIELDS = [
    "week_start_utc",
    "brand",
    "engine",
    "runs",
    "previous_runs",
    *(
        f"{metric}_{suffix}"
        for metric in SOV_METRICS
        for suffix in ("rate_pct", "delta_pp")
    ),
    "top_third_party_domains",
    "brand_top_third_party_domains",
    "common_prompt_count",
    "excluded_unmatched_prompts",
]


def top_domains(counts):
    ranked = sorted(counts, key=lambda host: (-counts[host], host))
    return ", ".join(f"{host} ({counts[host]})" for host in ranked[:5])


def _common_prompt_delta(current_prompts, prior_prompts):
    """Compare two weeks strictly across prompts observed in both weeks."""
    if not current_prompts or not prior_prompts:
        return set(), 0
    common = set(current_prompts) & set(prior_prompts)
    excluded = len(set(current_prompts) ^ set(prior_prompts))
    return common, excluded


def sov_report(changes, hosts, engines):
    """Aggregate validated observations, retaining repeat live placement matches."""
    rows = []
    totals: defaultdict[tuple, Counter] = defaultdict(Counter)
    prompt_metrics: defaultdict[tuple, dict] = defaultdict(dict)
    domains: defaultdict[tuple, Counter] = defaultdict(Counter)
    brand_domains: defaultdict[tuple, Counter] = defaultdict(Counter)
    weeks = set()
    for change in changes:
        monday, brand = week(change), change["brand"]
        weeks.add(monday)
        key = monday, brand, change["engine"]
        counts = totals[key]
        counts["runs"] += 1
        prompt_id = change.get("prompt_id")
        entry = prompt_metrics[key].setdefault(prompt_id, Counter()) if prompt_id is not None else None
        if entry is not None:
            entry["runs"] += 1
        for metric, field in SOV_METRICS.items():
            matched = bool(change[field])
            counts[metric] += matched
            if entry is not None:
                entry[metric] += matched
        cited_hosts = {
            parse_url(link).hostname for link in change["cited_urls"].split()
        }
        external = {
            h for h in cited_hosts if not any(belongs_to(h, b, hosts) for b in hosts)
        }
        domains[key].update(external)
        brand_domains[monday, brand].update(external)

    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=SOV_FIELDS)
    writer.writeheader()
    md = [
        "# Weekly share of voice",
        "",
        "Each percentage uses observed answers for that brand and engine. "
        "Placed includes repeat citations to same-brand placements live on the run date.",
        "Parentheses show change in percentage points from the preceding UTC week. "
        "n/a means missing evidence. "
        "Week-over-week delta_pp compares common prompts shared across both adjacent weeks, "
        "while each week's rate reflects all prompts observed that week.",
        "Top five external hosts by answers citing each, counted once per answer. "
        "All tracked domains and their subdomains are excluded.",
        "",
    ]

    if not weeks:
        md.extend(["No weekly observations yet.", ""])
    for monday in sorted(weeks, reverse=True) or [None]:
        start = date.fromordinal(monday).isoformat() if monday else ""
        if start:
            md.extend([f"## Week of {start} (UTC)", ""])
        for brand in hosts:
            leaders = top_domains(brand_domains[monday, brand])
            md.extend(
                [
                    f"### {hosts[brand]}",
                    "",
                    f"**Top third-party domains across engines**  {leaders or 'None observed'}",
                    "",
                    "| Engine | Runs | Mention | Recommendation | Direct | Placed | Top domains |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
                ]
            )
            for engine in engines:
                key = monday, brand, engine
                current = totals[key]
                prior_key = (monday - 7, brand, engine) if monday else None
                prior = totals[prior_key] if prior_key else Counter()
                curr_by_prompt = prompt_metrics.get(key, {})
                prev_by_prompt = prompt_metrics.get(prior_key, {}) if prior_key else {}
                has_prompt_ids = bool(curr_by_prompt and prev_by_prompt)
                common_prompts, excluded_prompts = _common_prompt_delta(curr_by_prompt, prev_by_prompt)
                n, previous = current["runs"], prior["runs"]
                row = {
                    "week_start_utc": start,
                    "brand": brand,
                    "engine": engine,
                    "runs": n,
                    "previous_runs": previous,
                    "common_prompt_count": len(common_prompts) if has_prompt_ids else 0,
                    "excluded_unmatched_prompts": excluded_prompts if has_prompt_ids else 0,
                    "top_third_party_domains": top_domains(domains[key]),
                    "brand_top_third_party_domains": leaders,
                }
                cells = [engine, n]
                for metric in SOV_METRICS:
                    rate = 100 * current[metric] / n if n else None
                    if has_prompt_ids:
                        if common_prompts:
                            cur_common_rate = (
                                100 * sum(curr_by_prompt[p][metric] / curr_by_prompt[p]["runs"] for p in common_prompts)
                                / len(common_prompts)
                            )
                            prev_common_rate = (
                                100 * sum(prev_by_prompt[p][metric] / prev_by_prompt[p]["runs"] for p in common_prompts)
                                / len(common_prompts)
                            )
                            delta = cur_common_rate - prev_common_rate
                        else:
                            delta = None
                    else:
                        delta = (
                            rate - 100 * prior[metric] / previous
                            if rate is not None and previous
                            else None
                        )
                    row[f"{metric}_rate_pct"] = f"{rate:.2f}" if n else ""
                    row[f"{metric}_delta_pp"] = (
                        f"{delta:.2f}" if delta is not None else ""
                    )
                    label = f"{delta:+.2f} pp" if delta is not None else "n/a"
                    cells.append(f"{rate:.2f}% ({label})" if n else "n/a")
                cells.append(row["top_third_party_domains"] or ("none" if n else "n/a"))
                md.append("| " + " | ".join(map(markdown_cell, cells)) + " |")
                writer.writerow(row)
                rows.append(row)
            md.append("")
    return rows, "\n".join(md), output.getvalue()


def configure(parser):
    ledger_options(parser)
    report_options(parser, csv=True)


def run(args):
    _, hosts, engines, changes = load_ledger(args)
    emit(args, *sov_report(changes, hosts, engines), inputs=(args.config, args.state))
    return 0
