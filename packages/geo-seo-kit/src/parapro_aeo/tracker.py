"""Local weekly citation ledger. All observations come from operator-supplied JSON."""

import csv
import io
import json
import re
from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

from .common import (
    decode_json,
    distinct,
    emit,
    pretty,
    publish,
    read_json,
    read_text,
    report_options,
    require,
)
from .common import md as markdown_cell
from .network import hostname, parse_url
from .profile import load_profile

FLAGS = ("brand_cited_directly", "newly_placed_url_cited")


SCHEMA = read_json(Path(__file__).with_name("schema.json"))
DEFS = SCHEMA["$defs"]
LAUNCH_GATE = DEFS["target"]["properties"]["launch_gate"]


def normalize_url(value):
    """Comparison key only. Preserve original observed URLs for reporting."""
    url = parse_url(value)
    host = url.hostname
    if url.port and url.port != {"https": 443, "http": 80}[url.scheme]:
        host += f":{url.port}"
    return url.scheme, host, url.path.rstrip("/"), query_key(url.query)


def query_key(query):
    parts = []
    for pair in query.split("&"):
        key = unquote_plus(pair.partition("=")[0]).lower()
        if pair and not key.startswith("utm_") and key not in {"gclid", "fbclid"}:
            parts.append(pair)
    return tuple(sorted(parts))


def belongs_to(host, brand, hosts):
    domain = hosts[brand]
    return host == domain or host.endswith("." + domain)


def third_party(url, hosts):
    host = parse_url(url).hostname
    require(
        not any(belongs_to(host, b, hosts) for b in hosts),
        "expected a third-party page",
    )
    return host


TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def validate(value, rule=SCHEMA, path="state"):
    """Validate the keywords used by the bundled schema, with strict date and URI checks."""
    if "$ref" in rule:
        validate(value, DEFS[rule["$ref"].split("/")[-1]], path)
        return
    kinds = rule["type"]
    if isinstance(kinds, str):
        kinds = [kinds]
    require(
        type(value) in [TYPES[k] for k in kinds],
        f"{path}: expected {' or '.join(kinds)}",
    )
    if value is None:
        return
    if "enum" in rule:
        require(value in rule["enum"], f"{path}: expected one of {rule['enum']}")
    if "minimum" in rule:
        require(value >= rule["minimum"], f"{path}: below minimum {rule['minimum']}")
    if isinstance(value, dict):
        fields = rule["properties"]
        for key in rule["required"]:
            require(key in value, f"{path}: missing {key}")
        for key, item in value.items():
            require(key in fields, f"{path}: unknown field {key}")
            validate(item, fields[key], f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            validate(item, rule["items"], f"{path}[{index}]")
        if rule.get("uniqueItems"):
            require(len(set(value)) == len(value), f"{path}: repeated item")
    elif isinstance(value, str):
        if "pattern" in rule:
            pat = rule["pattern"]
            if pat.endswith("$") and not pat.endswith(r"\$"):
                pat = pat[:-1] + r"\Z"
            require(re.search(pat, value), f"{path}: invalid string")
        try:
            if rule.get("format") == "date":
                require(
                    date.fromisoformat(value).isoformat() == value,
                    "expected YYYY-MM-DD",
                )
            elif rule.get("format") == "uri":
                parse_url(value)
            elif rule.get("format") == "hostname":
                hostname(value)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from exc


def defaults(fields):
    return {k: deepcopy(v["default"]) for k, v in fields.items() if "default" in v}


def rows(value, name):
    if isinstance(value, dict):
        value = value[name] if set(value) == {name} else [value]
    require(
        isinstance(value, list) and all(isinstance(x, dict) for x in value),
        f"expected {name} object or array",
    )
    return value


def add_prompts(state, items):
    prompts = {p["id"]: p for p in state["prompts"]}
    for item in items:
        validate(item, DEFS["prompt"], "prompt")
        old = prompts.setdefault(item["id"], item)
        require(old == item, f"prompt {item['id']} changed; assign a new id")
    state["prompts"] = list(prompts.values())


def target_key(target):
    require("brand" in target and "url" in target, "target requires brand and url")
    validate(target["brand"], DEFS["brand"], "target.brand")
    return target["brand"], normalize_url(target["url"])


def ranking_key(target):
    return target["brand"], -target["overlap_count"], normalize_url(target["url"])


def import_targets(state, items, hosts, *, replace=False):
    targets = {target_key(t): t for t in state["outreach_targets"]}
    for item in items:
        key = target_key(item)
        domain = third_party(item["url"], hosts)
        base = defaults(DEFS["target"]["properties"])
        old = targets.get(key, base)
        if replace:
            merged = {"domain": domain, **base, **item}
            validate(merged, DEFS["target"], "target")
            for field in ("prompt_ids", "followup_dates"):
                merged[field] = sorted(set(merged[field]))
            merged["overlap_count"] = max(
                merged["overlap_count"], len(merged["prompt_ids"])
            )
        else:
            if (
                key in targets
                and "overlap_count" in item
                and type(item["overlap_count"]) is int
                and item["overlap_count"] < old["overlap_count"]
            ):
                raise ValueError("use --replace to lower overlap_count")
            merged = {"domain": domain, **base, **old, **item}
            validate(merged, DEFS["target"], "target")
            for field in ("prompt_ids", "followup_dates"):
                merged[field] = sorted(set(old.get(field, [])) | set(merged[field]))
            # Aggregate counts may describe the very same prompts. Never add them.
            merged["overlap_count"] = max(
                old["overlap_count"], merged["overlap_count"], len(merged["prompt_ids"])
            )
        targets[key] = merged
    state["outreach_targets"] = sorted(targets.values(), key=ranking_key)


def check_target(t, prompts, hosts):
    require(
        t["domain"] == third_party(t["url"], hosts),
        "target domain must match URL hostname",
    )
    ids = t.get("prompt_ids", [])
    require(
        all(prompts.get(i) == t["brand"] for i in ids),
        "unknown or cross-brand overlap prompt",
    )
    require(t["overlap_count"] >= len(ids), "overlap_count smaller than prompt_ids")
    status, pitch, follow = t["status"], t["pitch_date"], t["followup_dates"]
    if status in ("pitched", "followed_up") or follow:
        require(pitch, "pitch_date required")
    if status == "followed_up":
        require(follow, "followup_dates required")
    if status in ("identified", "drafted"):
        require(not pitch, "pre-pitch status cannot have pitch_date")
    if follow:
        require(min(follow) >= pitch, "follow-up before pitch")
    if status == "placed":
        require(t["placed_date"] and t["placed_url"], "placement requires date and URL")
        third_party(t["placed_url"], hosts)
        require(
            t["placed_date"] >= max([pitch or "", *follow]),
            "placement precedes outreach",
        )
    else:
        require(
            t["placed_date"] is None and t["placed_url"] is None,
            "placement fields require placed status",
        )


def week(run):
    day = date.fromisoformat(run["run_date_utc"])
    return day.toordinal() - day.weekday()


def run_key(run):
    return run["prompt_id"], run["engine"], week(run)


def stage(run, matches):
    if run["brand_recommended"]:
        return "recommended"
    if run["brand_cited_directly"] or (matches and run["brand_mentioned"]):
        return "cited"
    return "mentioned" if run["brand_mentioned"] else "unmentioned"


def analyze(state, hosts, engines, *, refresh=False):
    """Check the entire ledger and derive transitions chronologically, including backfills."""
    validate(state)
    require(
        all(i["brand"] in hosts for i in state["prompts"] + state["outreach_targets"]),
        "Unknown brand",
    )
    require(all(r["engine"] in engines for r in state["weekly_runs"]), "Unknown engine")
    prompts = {p["id"]: p["brand"] for p in state["prompts"]}
    require(len(prompts) == len(state["prompts"]), "duplicate prompt id")
    placements = {}
    seen = set()
    for target in state["outreach_targets"]:
        check_target(target, prompts, hosts)
        key = target_key(target)
        require(key not in seen, "duplicate normalized target")
        seen.add(key)
        if target["status"] == "placed":
            key = target["brand"], normalize_url(target["placed_url"])
            require(key not in placements, "duplicate live placement for brand")
            placements[key] = target

    history: dict[tuple, dict] = {}
    changes = []
    for run in sorted(
        state["weekly_runs"], key=lambda r: (r["run_date_utc"], run_key(r))
    ):
        pid, engine, monday = run_key(run)
        brand = prompts.get(pid)
        require(brand, f"unknown prompt_id {pid}")
        require(run_key(run) not in history, "duplicate weekly snapshot")
        require(
            not run["brand_recommended"] or run["brand_mentioned"],
            "recommendation requires a mention",
        )
        previous = history.get((pid, engine, monday - 7))
        since = previous["run_date_utc"] if previous else None
        cited = {normalize_url(link) for link in run["cited_urls"]}
        require(len(cited) == len(run["cited_urls"]), "duplicate normalized citation")
        direct = any(
            belongs_to(parse_url(link).hostname, brand, hosts)
            for link in run["cited_urls"]
        )
        matches = []
        for url in sorted(cited):
            target = placements.get((brand, url))
            if target and target["placed_date"] <= run["run_date_utc"]:
                matches.append(target)
        window_start = date.fromisoformat(since).toordinal() + 1 if since else monday
        new = [
            t
            for t in matches
            if date.fromisoformat(t["placed_date"]).toordinal() >= window_start
        ]
        for field, expected in zip(FLAGS, (direct, bool(new))):
            if refresh:
                run[field] = expected
            require(
                run[field] == expected,
                f"{pid} {run['run_date_utc']}: inconsistent {field}",
            )
        current = stage(run, matches)
        prior = previous["stage"] if previous else "baseline"
        change = {
            "brand": brand,
            "run_date_utc": run["run_date_utc"],
            "engine": engine,
            "prompt_id": pid,
            "previous_date": since or "",
            "stage": current,
            "transition": f"{prior} -> {current}" if previous else "baseline",
            "brand_mentioned": run["brand_mentioned"],
            "brand_recommended": run["brand_recommended"],
            "brand_cited_directly": direct,
            "newly_placed_url_cited": bool(new),
            "cited_urls": " ".join(run["cited_urls"]),
            "placed_urls": " ".join(t["placed_url"] for t in matches),
            "placed_dates": " ".join(t["placed_date"] for t in matches),
            "new_placed_urls": " ".join(t["placed_url"] for t in new),
        }
        history[run_key(run)] = change
        changes.append(change)
    return changes


def record_runs(state, items, hosts, engines, replace=False):
    index = {run_key(r): r for r in state["weekly_runs"]}
    submitted = {}
    for item in items:
        run = {**dict.fromkeys(FLAGS, False), **item}
        validate(run, DEFS["run"], "run")
        links: dict[tuple, str] = {}
        for link in run["cited_urls"]:
            links.setdefault(normalize_url(link), link)
        run["cited_urls"] = list(links.values())
        key = run_key(run)
        require(key not in submitted, "duplicate weekly snapshot in input")
        if key in index and not replace:
            require(
                all(v == index[key].get(k) for k, v in run.items() if k not in FLAGS),
                "week already recorded; use --replace to correct it",
            )
        else:
            index[key] = run
        submitted[key] = item
    state["weekly_runs"] = sorted(
        index.values(), key=lambda r: (r["run_date_utc"], run_key(r))
    )
    changes = analyze(state, hosts, engines, refresh=True)
    for key, item in submitted.items():
        for field in FLAGS:
            if field in item:
                require(
                    item[field] == index[key][field],
                    f"supplied {field} contradicts evidence",
                )
    return [c for c in changes if run_key(c) in submitted]


def percent(numerator, denominator):
    return f"{numerator / denominator:.1%}" if denominator else "n/a"


def leaderboard(targets):
    ranks: defaultdict[str, int] = defaultdict(int)
    for t in sorted(targets, key=ranking_key):
        ranks[t["brand"]] += 1
        yield {
            "brand": t["brand"],
            "rank": ranks[t["brand"]],
            "url": t["url"],
            "overlap_count": t["overlap_count"],
            "status": t["status"],
            "launch_gate": t.get("launch_gate", LAUNCH_GATE["default"]),
            "placed_date": t["placed_date"] or "",
            "placed_url": t["placed_url"] or "",
        }


def funnel(targets, hosts, prompts=()):
    active = {p["brand"] for p in prompts}
    for brand in hosts:
        group = [t for t in targets if t["brand"] == brand]
        if not group and brand not in active:
            continue
        pitched = [t for t in group if t["pitch_date"]]
        won = sum(t["status"] == "placed" for t in pitched)
        placed = sum(t["status"] == "placed" for t in group)
        yield {
            "brand": brand,
            "targets": len(group),
            "identified": sum(t["status"] == "identified" for t in group),
            "drafted": sum(t["status"] == "drafted" for t in group),
            "pitched": len(pitched),
            "followed_up": sum(bool(t["followup_dates"]) for t in group),
            "placed": placed,
            "declined": sum(t["status"] == "declined" for t in group),
            "pitch_rate": percent(len(pitched), len(group)),
            "pitch_to_placed": percent(won, len(pitched)),
            "placement_rate": percent(placed, len(group)),
        }


CSV_FIELDS = (
    "section brand targets identified drafted pitched followed_up placed declined "
    "pitch_rate pitch_to_placed placement_rate rank url overlap_count status placed_date placed_url "
    "run_date_utc engine prompt_id previous_date stage transition brand_mentioned brand_recommended "
    "brand_cited_directly newly_placed_url_cited cited_urls placed_urls placed_dates new_placed_urls launch_gate"
).split()

HEADINGS = {
    "url": "Target URL",
    "placed_url": "Live URL",
    "placed_urls": "Matched live URLs",
    "run_date_utc": "Date (UTC)",
    "prompt_id": "Prompt ID",
    "overlap_count": "Overlap",
    "brand_cited_directly": "Direct citation",
    "newly_placed_url_cited": "New placement cited",
    "pitch_to_placed": "Pitch conversion",
    "followed_up": "Followed up",
}


def report(state, changes, hosts, search_baseline=None):
    targets = state["outreach_targets"]
    ranking = list(leaderboard(targets))
    columns = list(ranking[0]) if ranking else None
    sections = [
        (
            "funnel",
            "Outreach funnel",
            list(funnel(targets, hosts, state["prompts"])),
            None,
        ),
        ("overlap", "Overlap leaderboard", ranking, columns),
        (
            "weekly",
            "Weekly transitions and live placements",
            list(reversed(changes)),
            [
                "run_date_utc",
                "brand",
                "engine",
                "prompt_id",
                "stage",
                "transition",
                "brand_cited_directly",
                "newly_placed_url_cited",
                "placed_urls",
            ],
        ),
    ]
    md = [
        "# Weekly AI citations and live placements",
        "",
        "Pitch and follow-up counts use recorded dates. Identified and drafted are current statuses.",
        "Placement matches show co-occurrence only. A baseline has no previous-week observation.",
        "",
    ]
    fields = CSV_FIELDS
    if search_baseline:
        prompts = {p["id"]: p for p in state["prompts"]}
        require(
            len({item["prompt_id"] for item in search_baseline})
            == len(search_baseline),
            "duplicate search baseline prompt",
        )
        for item in search_baseline:
            prompt = prompts.get(item["prompt_id"])
            require(
                prompt
                and prompt["brand"] == item["brand"]
                and prompt["prompt_text"] == item["prompt_text"],
                "search baseline prompt mismatch",
            )
        reports = [r for r in search_baseline if r["report_cited_urls"] is not None]
        brand_results = sum(r["brand_result"] for r in search_baseline)
        mentions = sum(r["report_brand_mentioned"] for r in reports)
        citations = sum(r["report_brand_cited_directly"] for r in reports)
        target_fields = ["domain", "prompt_ids", "target_section"]
        for row, target in zip(ranking, sorted(targets, key=ranking_key)):
            row.update({k: target.get(k) for k in target_fields})
            row["prompt_ids"] = " ".join(row["prompt_ids"] or [])
        fields = fields + target_fields
        md[2:2] = [
            f"## Week 0 · {search_baseline[0]['run_date_utc']}",
            "",
            f"{len(search_baseline)} prompts and {len(targets)} targets. "
            "Search evidence is separate from weekly observations. "
            "Blank AI scores mean unknown.",
            "",
            "The search table counts distinct URLs after tracker normalization. "
            "It includes filtered searches and screened results, including exclusions. "
            "Coverage varies by source. A brand result means a first-party URL appeared. "
            "Report citations refer only to the provided study answers.",
            "",
            f"- A brand URL appeared in {brand_results} of {len(search_baseline)} search logs.",
            f"- Of {len(reports)} study answers, {mentions} named the brand "
            f"and {citations} cited its domain.",
            "",
        ]
        evidence = []
        for item in search_baseline:
            links = item["result_urls"]
            report_links = item["report_cited_urls"]
            evidence.append(
                {
                    "run_date_utc": item["run_date_utc"],
                    "prompt_id": item["prompt_id"],
                    "brand": item["brand"],
                    "result_count": len(links),
                    "brand_result": item["brand_result"],
                    "result_urls": " ".join(links),
                    "report_cited_urls": " ".join(report_links or []),
                    "report_citations": len(report_links)
                    if report_links is not None
                    else "—",
                    "report_brand_mentioned": item["report_brand_mentioned"],
                    "report_brand_cited_directly": item["report_brand_cited_directly"],
                    "prompt_text": item["prompt_text"],
                }
            )
        fields = fields + [key for key in evidence[0] if key not in fields]
        sections.append(
            (
                "search",
                "Week 0 search results",
                evidence,
                [
                    "brand",
                    "prompt_id",
                    "result_count",
                    "brand_result",
                    "report_citations",
                    "prompt_text",
                ],
            )
        )
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for section, title, data, columns in sections:
        md.extend([f"## {title}", ""])
        if not data:
            md.extend(["No observations yet.", ""])
            continue
        columns = columns or list(data[0])
        labels = [HEADINGS.get(k, k.replace("_", " ").capitalize()) for k in columns]
        md.append("| " + " | ".join(labels) + " |")
        md.append("| " + " | ".join("---" for k in columns) + " |")
        for row in data:
            md.append("| " + " | ".join(markdown_cell(row[k]) for k in columns) + " |")
            writer.writerow({"section": section, **row})
        md.append("")
    return {key: data for key, _, data, _ in sections}, "\n".join(md), output.getvalue()


def read_answers(path):
    text = read_text(path)
    if not text.strip():
        return []
    if path.suffix.lower() == ".jsonl":
        data = [
            decode_json(line, f"line {n}")
            for n, line in enumerate(text.splitlines(), 1)
            if line.strip()
        ]
    else:
        data = decode_json(text, path)
    return rows(data, "answers")


def ledger_options(parser):
    parser.add_argument(
        "--config", type=Path, required=True, help="Brand profile with engines"
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=Path("state.json"),
        help="Citation ledger (default state.json)",
    )


def load_ledger(args, init=False):
    distinct(args.config, args.state)
    profile = load_profile(args.config)
    hosts = {b["id"]: d for d, b in profile["brands"].items()}
    engines = profile.get("engines")
    require(engines, "Configure at least one engine")
    require(init or args.state.is_file(), "Run tracker init first or specify --state")
    state = (
        read_json(args.state) if args.state.exists() else defaults(SCHEMA["properties"])
    )
    return state, hosts, engines, analyze(state, hosts, engines)


def capture_run(
    profile,
    state,
    *,
    prompt_id,
    engine,
    answer_text,
    cited_urls,
    recommended,
    run_date_utc=None,
):
    prompts = {p["id"]: p["brand"] for p in state["prompts"]}
    brand_id = prompts.get(prompt_id)
    require(brand_id, f"unknown prompt_id {prompt_id}")
    require(engine in (profile.get("engines") or []), f"Unknown engine {engine}")
    domain_and_spec = [
        (d, b) for d, b in profile["brands"].items() if b["id"] == brand_id
    ]
    require(domain_and_spec, f"Unknown brand {brand_id}")
    domain, spec = domain_and_spec[0]
    cleaned = " ".join(answer_text.split())
    require(cleaned, "Answer text is empty")
    url_re = re.compile(r"""(?i)\bhttps?://[^\s<>"\])]+""")
    prose_only = url_re.sub(" ", cleaned)
    url_hosts = [
        (urlsplit(m.group().rstrip(".,;:!?")).hostname or "").lower()
        for m in url_re.finditer(cleaned)
    ]
    domain_lc = domain.lower()
    mentioned_in_prose = bool(
        re.search(
            r"(?<!\w)(?:"
            + re.escape(spec["canonical_name"])
            + r"|"
            + re.escape(domain)
            + r")(?!\w)",
            prose_only,
            re.I,
        )
    )
    mentioned_by_url_host = any(
        h == domain_lc or h.endswith("." + domain_lc) for h in url_hosts if h
    )
    mentioned = mentioned_in_prose or mentioned_by_url_host
    require(
        not recommended or mentioned,
        "Cannot mark --recommended when the brand is not mentioned in the answer",
    )
    day = run_date_utc or datetime.now(timezone.utc).date().isoformat()
    row = {
        "run_date_utc": day,
        "engine": engine,
        "prompt_id": prompt_id,
        "brand_mentioned": mentioned,
        "brand_recommended": bool(recommended),
        "answer_snippet": cleaned[:1000],
        "cited_urls": list(cited_urls),
    }
    validate({**dict.fromkeys(FLAGS, False), **row}, DEFS["run"], "run")
    return row


def configure(parser):
    ledger_options(parser)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init", help="Create or validate a ledger")
    init.add_argument("--prompts", type=Path)
    imp = commands.add_parser("import-targets", help="Merge third-party target JSON")
    imp.add_argument("file", type=Path)
    imp.add_argument(
        "--replace",
        action="store_true",
        help="Replace existing targets instead of merging",
    )
    record = commands.add_parser("record-run", help="Record one week or a batch")
    record.add_argument("file", type=Path)
    record.add_argument(
        "--replace", action="store_true", help="Correct an existing week"
    )
    cap = commands.add_parser(
        "capture",
        help="Build a run row from a saved answer file (derives brand_mentioned)",
    )
    cap.add_argument("--prompt-id", required=True, help="Registered prompt ID")
    cap.add_argument("--engine", required=True, help="Configured engine ID")
    cap.add_argument(
        "--answer-file", type=Path, required=True, help="Saved UTF-8 answer text"
    )
    cap.add_argument(
        "--cited-url",
        action="append",
        default=[],
        help="Cited HTTP(S) URL (repeatable)",
    )
    cap.add_argument(
        "--run-date", help="Observation UTC date YYYY-MM-DD (default today UTC)"
    )
    rec = cap.add_mutually_exclusive_group(required=True)
    rec.add_argument(
        "--recommended",
        action="store_true",
        help="Confirm the answer explicitly recommends the brand",
    )
    rec.add_argument(
        "--not-recommended",
        action="store_true",
        help="Confirm the answer does not recommend the brand",
    )
    cap.add_argument("--out", type=Path, help="Write the run row JSON array to a file")
    cap.add_argument(
        "--record",
        action="store_true",
        help="Record the captured row directly into --state",
    )
    cap.add_argument(
        "--replace",
        action="store_true",
        help="With --record, replace an existing observation for the same week",
    )
    summary = commands.add_parser(
        "report", help="Summarize observations and placements"
    )
    summary.add_argument("--search-baseline", type=Path)
    report_options(summary, csv=True)


def run(args):
    state, hosts, engines, changes = load_ledger(args, args.action == "init")
    if args.action == "capture":
        profile = load_profile(args.config)
        row = capture_run(
            profile,
            state,
            prompt_id=args.prompt_id,
            engine=args.engine,
            answer_text=read_text(args.answer_file),
            cited_urls=args.cited_url,
            recommended=args.recommended,
            run_date_utc=args.run_date,
        )
        outputs = {}
        if args.out:
            distinct(args.config, args.state, args.answer_file, args.out)
            outputs[args.out] = pretty([row])
        if args.record:
            record_runs(state, [row], hosts, engines, args.replace)
            analyze(state, hosts, engines, refresh=True)
            data = pretty(state)
            require(len(data.encode()) <= 8 * 1024 * 1024, "Ledger exceeds size limit")
            outputs[args.state] = data
        if outputs:
            publish(outputs)
        if not args.out:
            print(json.dumps(row, indent=2, allow_nan=False))
        return 0
    if args.action == "report":
        baseline = read_json(args.search_baseline) if args.search_baseline else None
        if baseline is not None:
            require(isinstance(baseline, list), "Expected search baseline array")
            for row in baseline:
                validate(row["run_date_utc"], DEFS["date"])
                for k in ("result_urls", "report_cited_urls"):
                    if k == "report_cited_urls" and row[k] is None:
                        continue
                    require(
                        isinstance(row[k], list)
                        and len(set(map(normalize_url, row[k]))) == len(row[k]),
                        "Invalid search URLs",
                    )
                    field = (
                        "brand_result"
                        if k == "result_urls"
                        else "report_brand_cited_directly"
                    )
                    require(
                        row[field]
                        is any(
                            belongs_to(parse_url(u).hostname, row["brand"], hosts)
                            for u in row[k]
                        ),
                        "Contradictory baseline",
                    )
                if row["report_cited_urls"] is not None:
                    require(
                        type(row["report_brand_mentioned"]) is bool, "Invalid mention"
                    )
        emit(
            args,
            *report(state, changes, hosts, baseline),
            inputs=(args.config, args.state, args.search_baseline),
        )
        return 0
    source = args.prompts if args.action == "init" else args.file
    distinct(args.state, args.config, source)
    if args.action == "init":
        if source:
            add_prompts(state, rows(read_json(source), "prompts"))
    elif args.action == "import-targets":
        import_targets(
            state,
            rows(read_json(source), "outreach_targets"),
            hosts,
            replace=args.replace,
        )
    else:
        record_runs(
            state, rows(read_json(source), "weekly_runs"), hosts, engines, args.replace
        )
    analyze(state, hosts, engines, refresh=True)
    if source or not args.state.exists():
        data = pretty(state)
        require(len(data.encode()) <= 8 * 1024 * 1024, "Ledger exceeds size limit")
        publish({args.state: data})
    print(json.dumps({key: len(value) for key, value in state.items()}))
    return 0
