"""Deterministic checks on captured text and a reviewed, offline source list."""

import re
from collections import Counter
from datetime import date
from hashlib import sha256
from pathlib import Path

from .common import emit, fields, read_json, report_options, require, strings
from .profile import pattern
from .tracker import load_ledger, normalize_url, read_answers

TITLE = "LLM Brand Accuracy & Hallucination Scorecard"
SEVERITIES = ("CRITICAL_LEGAL_RISK", "HIGH_ENTITY_DRIFT", "MEDIUM_UNSUPPORTED", "PASS")
STATUSES = (
    "supported_citation",
    "unsupported_mention",
    "hallucinated_claim",
    "omitted",
)
TEXT_FIELDS = (
    "answer",
    "answer_text",
    "response",
    "text",
    "answer_snippet",
    "snippet",
    "notes",
)
LINK = re.compile(r"""(?i)\bhttps?://[^\s<>"\])]+""")
NEGATIVE = re.compile(
    r"\b(?:no|never|neither|nor|cannot|without|not(?! only\b)|false that|incorrect that|"
    r"doesn't|isn't|aren't|can't|won't|don't|hasn't|shouldn't|wouldn't|didn't|"
    r"alternative to|instead of|rather than|unlike)\b"
)
_ADV = r"(?:(?:always|also|still|now|even|already|often|usually|sometimes|\w+ly)\s+)*"
CLAUSE = re.compile(
    r"[;,]|\b(?:but|however|whereas|instead(?! of))\b|"
    r"\band (?=(?:(?:it|we|they|this|that) )?"
    + _ADV
    + r"(?:is|are|has|have|does|do|can|will|provides?|predicts?|offers?|guarantees?|"
    r"reports?|shows?|says?|lists?|gives?|accepts?|supports?|enables?|allows?|"
    r"includes?|ships?|delivers?|promises?|ensures?|files?|submits?|acts?)\b)"
)
_STRUCTURAL_LINE = re.compile(
    r"^\s*(?:#{1,6}\s|[-*•]\s|\d+[.)]\s|(?:sources?|citations?)\s*:|https?://)",
    re.I,
)
FUTURE = re.compile(
    r"\b(?:will (?:soon )?be|may (?:be|become)|once|when|if|expects to be)\b"
)
LIMITED_ACCESS = re.compile(
    r"\b(?:waitlist|waiting list|landing page|preview page|coming soon page|private beta|"
    r"invitation only|invite only|early access)\b"
)

STATUTE = re.compile(
    r"\u00a7|\b(?:statutes?|statutory|title \d+|section \d+|law (?:requires|mandates|allows|prohibits)|legally required)\b"
)
QUANTITY = re.compile(
    r"(?<!\w)\d+(?:\.\d+)?(?!\w)|\b(?:half|quarter|one in \w+|"
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten) "
    r"(?:percent|years?|months?|days?|cases?|votes?|stages?))\b"
)
COMPARISON = re.compile(
    r"\b(?:unlike|compared (?:to|with)|comparison|versus|vs|differs from)\b"
)


def affirmative(pattern, clause):
    match = pattern.search(clause)
    return match is not None and not NEGATIVE.search(clause[: match.end()])


def has_retired_label(text, digest):
    """Check the retired label without storing it or reproducing it in reports."""
    return any(
        sha256(m.group().encode()).hexdigest() == digest
        for m in re.finditer(r"[a-z0-9]+", text)
    )


def _unwrap_soft_lines(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    merged = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            merged.append("")
            continue
        if (
            merged
            and merged[-1]
            and not re.search(r"[.!?:;]\s*$", merged[-1])
            and not _STRUCTURAL_LINE.match(merged[-1])
            and not _STRUCTURAL_LINE.match(stripped)
        ):
            merged[-1] = f"{merged[-1]} {stripped}"
        else:
            merged.append(stripped)
    return "\n".join(merged)


def sentences(text):
    """Keep a trailing source-only line with the preceding claim. Preserve URL case."""
    pending = None
    unwrapped = _unwrap_soft_lines(text)
    for sentence in re.split(r"(?i)(?<=[.!?])(?=\s|$)|\n+", unwrapped):
        links = [m.group().rstrip(".,;:!?") for m in LINK.finditer(sentence)]
        plain = LINK.sub(" ", sentence).lower().replace("’", "'")
        plain = re.sub(r"[*_\x60]|\[\d+\]|(?<=\d),(?=\d)", "", plain)
        plain = " ".join(re.sub(r"[-‐‑–—]", " ", plain).split())
        if pending and links and re.fullmatch(r"(?:sources?|citations?)?\W*", plain):
            pending[1].extend(links)
        elif plain or links:
            if pending:
                yield pending
            pending = (plain, links)
    if pending:
        yield pending


class Audit:
    def __init__(self, state, pack, normalize_url):
        self.prompts = {p["id"]: p["brand"] for p in state["prompts"]}
        self.held = {
            t["brand"]
            for t in state["outreach_targets"]
            if t.get("launch_gate") == "hold_until_public_launch"
        }

        self.held.update(b for b, s in pack["brands"].items() if s.get("held"))
        self.brands = pack["brands"]
        self.rules = pack["rules"]
        self.patterns = {k: pattern(v["pattern"]) for k, v in self.rules.items()}
        self.digest = pack.get("retired_label_sha256")
        self.alias = re.compile(
            r"(?<![\w.@])(?:"
            + "|".join(f"(?P<{b}>{spec['alias']})" for b, spec in self.brands.items())
            + r")(?![\w-]|\.\w)",
            re.I,
        )
        self.normalize = normalize_url
        self.primary = {
            b: {normalize_url(s): s for s in spec.get("primary_sources", [])}
            for b, spec in self.brands.items()
        }
        self.first = {
            b: {normalize_url(s): s for s in spec["sources"]}
            for b, spec in self.brands.items()
        }

    def source(self, brand, value, allow_primary):
        try:
            key = self.normalize(value)
        except ValueError:
            return None
        if key in self.first[brand]:
            return self.first[brand][key]
        if allow_primary:
            return self.primary[brand].get(key)
        return None

    def violations(self, brand, text):
        for clause in CLAUSE.split(text):
            for rule in self.brands[brand]["rules"]:
                if self.rules[rule].get("sentence_scope") or rule == "retired_active":
                    continue  # Checked across the sentence, including omitted brand names.
                if self.rules[rule].get("requires_hold"):
                    if (
                        brand not in self.held
                        or FUTURE.search(clause)
                        or LIMITED_ACCESS.search(clause)
                    ):
                        continue
                if affirmative(self.patterns[rule], clause):
                    yield rule

    def global_checks(self, brand, sentence, inline):
        for rule in self.brands[brand]["rules"]:
            spec = self.rules[rule]
            if spec.get("sentence_scope") and re.search(
                spec["sentence_scope"], sentence, re.I
            ):
                if not COMPARISON.search(sentence) and affirmative(
                    self.patterns[rule], sentence
                ):
                    yield rule
        if not self.digest or "retired_active" not in self.rules:
            return
        retired_link = any(
            has_retired_label(
                link.lower().split("://", 1)[1].split("/", 1)[0], self.digest
            )
            for link in inline
        )
        for clause in CLAUSE.split(sentence):
            if (
                (retired_link or has_retired_label(clause, self.digest))
                and not re.search(
                    r"\b(?:formerly|retired|discontinued|defunct|deprecated|shut down|was|used to)\b",
                    clause,
                )
                and affirmative(self.patterns["retired_active"], clause)
            ):
                yield "retired_active"

    def evaluate(self, brand, text, links):
        hits, sources, kinds, missing = set(), set(), set(), set()
        mentioned = False
        subject = None

        shared = {url for link in links if (url := self.source(brand, link, True))}
        for plain, inline in sentences(text):
            local = shared | {
                url for link in inline if (url := self.source(brand, link, True))
            }
            sources.update(local)
            question = plain.endswith("?")
            if not question:
                hits.update(self.global_checks(brand, plain, inline))
            names = list(self.alias.finditer(plain))
            # A reviewed first-party URL can itself be the grammatical subject.
            if names:
                subject = names[-1].lastgroup
            elif re.match(
                r"^(?:is|has|offers|provides|predicts|gives|guarantees|outputs|reports)\b",
                plain,
            ) and any(self.source(brand, link, False) for link in inline):
                subject = brand
            elif not re.match(
                r"^(?:it|its|this (?:tool|service|platform)|the (?:tool|service|platform))\b",
                plain,
            ):
                subject = None
            # Limit each predicate to its named subject, even in a comparison.
            parts = []
            for i, name in enumerate(names):
                if name.lastgroup == brand:
                    mentioned = True
                    end = names[i + 1].start() if i + 1 < len(names) else len(plain)
                    start = 0 if i == 0 else name.start()
                    parts.append(plain[start:end])
            if not names and subject == brand:
                parts.append(plain)
            if question:
                continue
            for part in parts:
                hits.update(self.violations(brand, part))
                for kind, matcher in (
                    ("statutory", STATUTE),
                    ("quantitative", QUANTITY),
                ):
                    if any(
                        affirmative(matcher, clause) for clause in CLAUSE.split(part)
                    ):
                        kinds.add(kind)
                        if not local:
                            missing.add(kind)

        direct = bool(sources.intersection(self.first[brand].values()))
        if hits:
            status = "hallucinated_claim"
        elif not mentioned and not direct:
            status = "omitted"
        elif missing or not sources:
            status = "unsupported_mention"
        else:
            status = "supported_citation"
        findings = {k: self.rules[k]["severity"] for k in hits}
        if missing:
            findings["missing_citation"] = "MEDIUM_UNSUPPORTED"
        severity = min(findings.values(), key=SEVERITIES.index, default="PASS")
        return {
            "severity": severity,
            "citation_status": status,
            "claim_types": sorted(kinds),
            "unsupported_claim_types": sorted(missing),
            "sources": sorted(sources),
            "findings": [
                {"rule": k, "severity": findings[k]} for k in sorted(findings)
            ],
        }

    def row(self, item, index):
        pid = item.get("prompt_id", "")
        meta = {k: item.get(k, "") for k in ("prompt_id", "engine", "run_date_utc")}
        if any(
            not isinstance(v, str) or (v and not re.fullmatch(r"[a-zA-Z0-9_.-]+", v))
            for v in meta.values()
        ):
            raise ValueError(f"answer {index}: invalid metadata")
        brand = item.get("brand", self.prompts.get(pid))
        if (
            not isinstance(brand, str)
            or brand not in self.brands
            or self.prompts.get(pid, brand) != brand
        ):
            raise ValueError(f"answer {index}: unknown or conflicting brand/prompt")
        links = item.get("cited_urls", item.get("citations", []))
        if not isinstance(links, list) or any(not isinstance(v, str) for v in links):
            raise ValueError(f"answer {index}: expected an array of URL strings")
        for link in links:
            self.normalize(link)
        if meta["run_date_utc"]:
            require(
                date.fromisoformat(meta["run_date_utc"]).isoformat()
                == meta["run_date_utc"],
                "Expected YYYY-MM-DD",
            )
        for key in TEXT_FIELDS:
            value = item.get(key)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"answer {index}: invalid {key}")
            if value and value.strip():
                break
        else:
            return None
        for key, field in meta.items():
            if has_retired_label(field.lower(), self.digest):
                meta[key] = "redacted"
        return {
            "index": index,
            "brand": brand,
            **meta,
            **self.evaluate(brand, value, links),
        }


def counts(results, field, values):
    totals = Counter(r[field] for r in results)
    return {k: totals[k] for k in values}


def scorecard(state, answers, pack, normalize_url):
    audit = Audit(state, pack, normalize_url)
    results = [row for i, item in enumerate(answers, 1) if (row := audit.row(item, i))]
    return {
        "title": TITLE,
        "version": pack["version"],
        "evaluated": len(results),
        "skipped_no_text": len(answers) - len(results),
        "held_brands": sorted(audit.held),
        "severity_counts": counts(results, "severity", SEVERITIES),
        "citation_counts": counts(results, "citation_status", STATUSES),
        "results": results,
    }


def markdown(score):
    lines = [
        f"# {TITLE}",
        "",
        f"Evaluated **{score['evaluated']}** answers. "
        f"Skipped **{score['skipped_no_text']}** without text.",
        "",
        "A citation match identifies a reviewed URL. Check the page to verify the claim.",
        "",
    ]
    for key in ("severity_counts", "citation_counts"):
        lines.append(" / ".join(f"{k} **{v}**" for k, v in score[key].items()))
        lines.append("")
    if score["results"]:
        lines.extend(
            [
                "| # | Brand | Prompt | Engine | Date | Severity | Citation | Findings |",
                "| ---: | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for row in score["results"]:
            reasons = ", ".join(f["rule"] for f in row["findings"])
            lines.append(
                f"| {row['index']} | {row['brand']} | {row['prompt_id']} | {row['engine']} | "
                f"{row['run_date_utc']} | {row['severity']} | {row['citation_status']} | "
                f"{reasons or '-'} |"
            )
    else:
        lines.append("No captured answers to evaluate.")
    return "\n".join(lines) + "\n"


def validate_pack(pack):
    fields(pack, ["version", "brands", "rules"], ["retired_label_sha256"], "rules file")
    require(
        type(pack["version"]) is int and pack["version"] == 1,
        "Expected accuracy rules version 1",
    )
    require(isinstance(pack["brands"], dict) and pack["brands"], "Missing brand rules")
    require(isinstance(pack["rules"], dict), "Expected rules object")
    if "retired_label_sha256" in pack:
        require(
            isinstance(pack["retired_label_sha256"], str)
            and re.fullmatch("[0-9a-f]{64}", pack["retired_label_sha256"]),
            "Invalid SHA-256",
        )
    for key, spec in pack["rules"].items():
        require(
            re.fullmatch(r"[a-z][a-z0-9_]*", key) and key != "missing_citation",
            "Invalid rule id",
        )
        fields(spec, ["pattern", "severity"], ["requires_hold", "sentence_scope"], key)
        require(spec["severity"] in SEVERITIES[:-1], "Invalid severity")
        pattern(spec["pattern"])
        require(type(spec.get("requires_hold", False)) is bool, "Invalid requires_hold")
        if "sentence_scope" in spec:
            pattern(spec["sentence_scope"])
            require(
                not spec.get("requires_hold"), "Sentence rules cannot depend on a hold"
            )
    for key, spec in pack["brands"].items():
        require(re.fullmatch("[a-z][a-z0-9_]*", key), "Invalid brand id")
        fields(spec, ["alias", "sources", "rules"], ["primary_sources", "held"], key)
        require(not pattern(spec["alias"]).groups, "Use non-capturing alias groups")
        try:
            re.compile(f"(?P<{key}>{spec['alias']})", re.I)
        except re.error as exc:
            raise ValueError(f"Invalid brand alias for {key}: {exc}") from exc
        require(type(spec.get("held", False)) is bool, "Invalid held flag")
        for rule in strings(spec["rules"], "rules"):
            require(rule in pack["rules"], "Unknown rule")
        urls = strings(spec["sources"], "sources") + strings(
            spec.get("primary_sources", []), "primary_sources"
        )
        require(
            len({normalize_url(url) for url in urls}) == len(urls),
            "Duplicate reviewed URL",
        )
    require(
        "retired_active" not in pack["rules"] or "retired_label_sha256" in pack,
        "Rule retired_active needs retired_label_sha256",
    )
    return pack


def configure(parser):
    parser.add_argument(
        "--rules", type=Path, required=True, help="Reviewed sources and rules JSON"
    )
    parser.add_argument(
        "--input", "--answers", type=Path, help="Answer captures in JSON or JSONL"
    )
    parser.add_argument(
        "--state", type=Path, help="Optional tracker ledger for prompts and snippets"
    )
    parser.add_argument("--config", type=Path, help="Brand profile when using --state")
    parser.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit 1 for findings or unsupported mentions",
    )
    report_options(parser)


def run(args):
    pack = validate_pack(read_json(args.rules))
    require(args.state or args.input, "Supply --input or --state")
    require(
        bool(args.config) == bool(args.state), "Supply --state and --config together"
    )
    if not args.state and any(
        spec.get("requires_hold") for spec in pack["rules"].values()
    ):
        require(
            any(brand.get("held") for brand in pack["brands"].values()),
            "A rule uses requires_hold, but no brand is marked held and no --state ledger was supplied",
        )
    state: dict = {"prompts": [], "outreach_targets": [], "weekly_runs": []}
    if args.state:
        state, hosts, _, _ = load_ledger(args)
        require(
            hosts.keys() == pack["brands"].keys(),
            "Brand ids differ between profile and rules",
        )
    answers = read_answers(args.input) if args.input else state["weekly_runs"]
    score = scorecard(state, answers, pack, normalize_url)
    emit(
        args,
        score,
        markdown(score),
        inputs=(args.rules, args.input, args.state, args.config),
    )
    return int(
        args.fail_on_error
        and any(
            row["findings"] or row["citation_status"] == "unsupported_mention"
            for row in score["results"]
        )
    )
