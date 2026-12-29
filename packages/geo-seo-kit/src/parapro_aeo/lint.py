"""Static AEO audit. Run with --help for inputs, offline behavior and exit codes."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from .ai_preferences import read_robots_preferences, summarize_ai_preferences
from .common import decode_json, emit, md, read_text, redact, report_options, restricted
from .crawlers import CRAWLER_BY_TOKEN, LINT_POLICY_TOKENS
from .network import Response, fetch, normalized, resolve
from .profile import load_profile
from .vocabulary import APPLICATIONS, DOMAINS, SCHEMA_TYPES

Report = dict[str, Any]


def clean(text: str) -> str:
    return " ".join(text.split())


def words(text: str) -> int:
    return len(re.findall(r"[^\W_]+(?:[’'-][^\W_]+)*", text))


def issue(record: Report, code: str, message: str, level: str = "warning") -> None:
    record["findings"].append(dict(code=code, severity=level, message=message))


VOID = set(
    "area base br col embed hr img input link meta param source track wbr".split()
)
SKIP = set("head script style template noscript svg canvas iframe".split())
BLOCKS = set(
    "p div section article li dt dd blockquote pre summary details main aside "
    "header footer nav ul ol dl table tr td th figure figcaption address form".split()
)
HEADINGS = {f"h{x}" for x in range(1, 7)}
SOCIAL_TAGS = {
    "property": ("og:title", "og:description", "og:image", "og:url"),
    "name": ("twitter:card", "twitter:title", "twitter:description"),
}


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node | str] = field(default_factory=list)

    def raw(self) -> str:
        return "".join(x if isinstance(x, str) else x.raw() for x in self.children)

    def hidden(self) -> bool:
        return (
            self.tag in SKIP
            or "hidden" in self.attrs
            or bool(
                re.search(
                    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b",
                    self.attrs.get("style", ""),
                    re.I,
                )
            )
        )


IMPLIED_CLOSE: dict[str, set[str]] = {
    "body": {"head", "p"},
    "li": {"li"},
    "option": {"option"},
    "optgroup": {"option", "optgroup"},
    "tr": {"td", "th", "tr"},
    "td": {"td", "th"},
    "th": {"td", "th"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "thead": {"tr", "td", "th", "thead", "tbody", "tfoot"},
    "tbody": {"tr", "td", "th", "thead", "tbody", "tfoot"},
    "tfoot": {"tr", "td", "th", "thead", "tbody", "tfoot"},
}
for _block_tag in BLOCKS | HEADINGS:
    IMPLIED_CLOSE.setdefault(_block_tag, set()).add("p")


HEAD_CONTENT = {
    "base", "basefont", "bgsound", "link", "meta", "noframes", "noscript",
    "script", "style", "template", "title",
}


class Document(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.root = Node("document")
        self.stack = [self.root]
        self.tags: dict[str, list[Node]] = defaultdict(list)
        try:
            self.feed(html)
            self.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            if isinstance(exc, ValueError) and "HTML nesting" in str(exc):
                raise
            raise ValueError("Malformed or excessively nested markup") from exc

    def handle_starttag(self, tag, attrs):
        # Both </head> and <body> can be omitted before the first body element.
        if self.stack[-1].tag == "head" and tag not in HEAD_CONTENT:
            self.stack.pop()
        closers = IMPLIED_CLOSE.get(tag)
        while closers and len(self.stack) > 1 and self.stack[-1].tag in closers:
            self.stack.pop()
        node = Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if not any(n.tag in ("template", "noscript") for n in self.stack):
            self.tags[tag].append(node)
        if tag not in VOID:
            if len(self.stack) >= 200:
                raise ValueError("HTML nesting exceeds 200 elements")
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)

    def first(self, tag: str, attr: str) -> str:
        return self.tags[tag][0].attrs.get(attr, "") if self.tags[tag] else ""


def extract(root: Node, *, main_only: bool) -> tuple[list[tuple[str, str]], Counter]:
    """Collect contiguous blocks once, preserving inline words and heading boundaries."""
    counts: Counter = Counter()
    blocks: list[tuple[str, str]] = []
    pending: list[str] = []
    mains: list[Node] = []

    def find_main(node: Node):
        if node.hidden():
            return
        if node.tag == "main" or node.attrs.get("role") == "main":
            mains.append(node)
            return
        for child in node.children:
            if isinstance(child, Node):
                find_main(child)

    def flush(tag: str):
        value = clean("".join(pending))
        if value or tag in HEADINGS:
            blocks.append((tag, value))
        pending.clear()

    def visit(node: Node, parent: str):
        tag = node.tag
        # Hidden server-rendered fragments still need claim review.
        if tag in SKIP or tag == "title" or (main_only and node.hidden()):
            return
        if main_only and (
            tag in ("nav", "footer", "aside", "form") or (not mains and tag == "header")
        ):
            return
        counts[tag] += 1
        if "data-nosnippet" in node.attrs:
            counts["data-nosnippet"] += 1
        if tag == "br":
            pending.append(" ")
        boundary = tag in BLOCKS | HEADINGS and parent not in HEADINGS
        if boundary:
            if pending:
                flush(parent)
            parent = tag
        for child in node.children:
            if isinstance(child, str):
                pending.append(child)
            else:
                visit(child, parent)
        if boundary:
            flush(tag)

    if main_only:
        find_main(root)
    for start in mains or [root]:
        visit(start, "body")
        flush("body")
    return blocks, counts


def has_noindex(value: str) -> bool:
    # "none" is a preview setting here, not the noindex/nofollow shorthand.
    directives = re.sub(r"\bmax-image-preview\s*:\s*none\b", "", value.lower())
    return bool(re.search(r"(?:^|[,\s:])(?:noindex|none)\b", directives))


def preflight(page: Report, doc: Document, url: str, headers: list[str]) -> None:
    meta = [
        {"name": n.attrs["name"].lower(), "content": n.attrs.get("content", "")}
        for n in doc.tags["meta"]
        if n.attrs.get("name", "").lower() in ("robots", "googlebot")
    ]
    bing_meta = [
        n.attrs.get("content", "").lower()
        for n in doc.tags["meta"]
        if n.attrs.get("name", "").lower() == "bingbot"
    ]
    page["robots_meta"] = meta
    values = [m["content"].lower() for m in meta]
    archive_values = [
        m["content"].lower() for m in meta if m["name"] == "robots"
    ] + bing_meta
    for header in headers:
        applicable = True
        archive_applicable = True
        for part in header.lower().split(","):
            value = part.strip()
            scope = re.match(r"^([\w*-]+)\s*:\s*", value)
            if scope and scope[1] not in {
                "max-snippet",
                "max-image-preview",
                "max-video-preview",
                "unavailable_after",
                "ai-grounding",
                "ai-training",
            }:
                applicable = scope[1] in {"googlebot", "*"}
                archive_applicable = scope[1] in {"bingbot", "*"}
                value = value[scope.end() :]
            if applicable:
                values.append(value)
            if archive_applicable:
                archive_values.append(value)
    directives = re.sub(r":\s*", ":", clean(" ".join(values)))
    archive_directives = re.sub(r":\s*", ":", clean(" ".join(archive_values)))
    if re.search(r"(?:^|[ ,])(?:noindex|none)\b", directives):
        issue(page, "V02.noindex", "Google indexing is disabled.", "error")
    if re.search(r"\bnosnippet\b|\bmax-snippet\s*:\s*0\b", directives):
        issue(page, "V02.nosnippet", "Snippet previews are disabled.", "error")
    if re.search(r"\b(?:noarchive|nocache)\b", archive_directives):
        issue(
            page,
            "V02.noarchive",
            "Detected noarchive/nocache directive; Bing deprecates noarchive/nocache for AI preferences on 2027-03-01 — migrate to ai-grounding or __usage_ai-training.",
            "warning",
        )
    previews = set(re.findall(r"\bmax-image-preview\s*:\s*([\w-]+)", directives))
    if previews != {"large"}:
        issue(
            page, "V02.image_preview", "Missing or conflicting max-image-preview:large."
        )
    base = resolve(url, doc.first("base", "href")) or url
    canonical: list[str] = []
    alternatives: dict[str, list[str]] = defaultdict(list)
    for node in doc.tags["link"]:
        rel = node.attrs.get("rel", "").lower().split()
        target = resolve(base, node.attrs.get("href", ""))
        if "canonical" in rel:
            if not base and not target:
                target = node.attrs.get("href", "").strip()
            canonical.append(target)
        if "alternate" in rel and "hreflang" in node.attrs:
            alternatives[node.attrs["hreflang"].lower()].append(target)
    page.update(
        canonicals=canonical,
        hreflang=dict(alternatives),
        lang=doc.first("html", "lang").lower(),
    )
    if not canonical:
        issue(page, "V02.canonical_missing", "No canonical link.")
    elif len(canonical) != 1 or not canonical[0] or (url and canonical[0] != url):
        issue(
            page,
            "V02.canonical",
            "Expected one valid canonical matching the final URL.",
            "error",
        )
    elif not url:
        issue(
            page,
            "V02.canonical_unverified",
            "Offline file has no supplied URL for comparison.",
            "info",
        )


def discovery_metadata(page: Report, doc: Document) -> str:
    contents = defaultdict(list)
    for node in doc.tags["meta"]:
        content = clean(node.attrs.get("content", ""))
        if content:
            for attribute in SOCIAL_TAGS:
                key = node.attrs.get(attribute, "").strip().lower()
                if key:
                    contents[attribute, key].append(content)

    descriptions = contents["name", "description"]
    if not descriptions:
        issue(page, "V02.description_missing", "No nonempty meta description.")
    elif not 120 <= (length := len(descriptions[0])) <= 160:
        issue(
            page,
            "V02.description_length",
            f"Meta description is {length} characters (target 120–160).",
        )

    for attribute, tags in SOCIAL_TAGS.items():
        for tag in tags:
            if not contents[attribute, tag]:
                code = tag.replace(":", "_")
                issue(page, f"V02.{code}_missing", f"No nonempty {tag} metadata.")
    return descriptions[0] if descriptions else ""


def passages(
    page: Report, doc: Document, blocks: list[tuple[str, str]], counts: Counter
) -> None:
    title = clean(doc.tags["title"][0].raw()) if doc.tags["title"] else ""
    body = " ".join(text for _, text in blocks)
    snippet = body[:200]
    total = words(body)
    headings = Counter(tag for tag, text in blocks if tag in HEADINGS and text)
    tables = counts["table"]
    lists = counts["ul"] + counts["ol"] + counts["dl"]
    capsules: list[Report] = []
    for i, (tag, text) in enumerate(blocks):
        if tag not in ("h2", "h3"):
            continue
        after, answer = blocks[i + 1] if i + 1 < len(blocks) else ("", "")
        length = words(answer) if after not in HEADINGS else 0
        direct = after in {
            "p",
            "div",
            "section",
            "article",
            "blockquote",
            "dd",
            "main",
            "body",
        } and not (
            re.match(
                r"^(?:learn more|read more|click here|sign up|leer más|más información)\b",
                answer,
                re.I,
            )
            or answer.endswith("?")
        )
        capsules.append(
            dict(
                heading=text[:120],
                next_block=after,
                words=length,
                covered=bool(text and direct and 35 <= length <= 75),
            )
        )
    covered = sum(c["covered"] for c in capsules)
    page["metrics"] = dict(
        title=title,
        title_chars=len(title),
        first_200=snippet,
        main_words=total,
        headings={tag: headings[tag] for tag in sorted(HEADINGS)},
        tables=tables,
        lists=lists,
        structures_per_1000_words=round((tables + lists) * 1000 / total, 2)
        if total
        else None,
        capsules=capsules,
        covered=covered,
        eligible=len(capsules),
    )
    if not title:
        issue(page, "V05.title_missing", "Missing or empty title.", "error")
    elif len(doc.tags["title"]) != 1 or not 20 <= len(title) <= 65:
        issue(page, "V05.title_length", "Use one title of 20–65 characters.")
    if not headings["h1"]:
        issue(page, "V05.h1", "Missing nonempty main H1.", "error")
    elif headings["h1"] > 1:
        issue(page, "V05.multiple_h1", "Multiple main H1 headings.")
    if (
        words(snippet) < 12
        or not re.search(r"[.!?](?:\s|$)", snippet)
        or re.match(
            r"^(?:welcome to|loading\b|please enable|click here|bienvenidos? a|cargando\b)",
            snippet,
            re.I,
        )
    ):
        issue(
            page,
            "V05.snippet",
            "Check the first 200 characters for a clear sentence and substantive opening.",
        )
    if total < 150:
        issue(
            page,
            "V05.ssr",
            f"Only {total} main words in raw HTML (target ≥150).",
            "error" if total < 35 else "warning",
        )
    if not lists + tables:
        issue(page, "V05.structure", "No main-content lists or tables.")
    if not capsules:
        issue(page, "V05.headings", "No main H2 or H3 headings.")
    elif covered < len(capsules):
        issue(
            page,
            "V05.capsules",
            f"{covered}/{len(capsules)} H2/H3 headings have a direct 35–75 word block.",
        )


def schema_name(value: str) -> str:
    return re.sub(r"^(?:https?://(?:www\.)?schema\.org/|schema:)", "", value)


def structured(page: Report, doc: Document) -> list[str]:
    scripts = [
        n
        for n in doc.tags["script"]
        if n.attrs.get("type", "").partition(";")[0].strip().lower()
        == "application/ld+json"
    ]
    types: set[str] = set()
    languages: list[str] = []
    language_nodes: list[list[str]] = []
    statements: list[str] = []
    if not scripts:
        issue(page, "V05.jsonld_missing", "No JSON-LD scripts.")
    for index, script in enumerate(scripts, 1):
        try:
            data = decode_json(script.raw().strip().lstrip("\ufeff"))
        except (ValueError, RecursionError) as exc:
            issue(
                page,
                "V05.jsonld_parse",
                f"Invalid JSON-LD in script {index} ({type(exc).__name__}).",
                "error",
            )
            continue
        pending = [(data, True)]
        while pending:
            obj, root = pending.pop()
            if isinstance(obj, list):
                if root and not obj:
                    issue(
                        page,
                        "V05.type_missing",
                        f"Empty node list in script {index}.",
                        "error",
                    )
                pending.extend((entry, root) for entry in obj)
                continue
            if isinstance(obj, str):
                statements.append(obj)
            if not isinstance(obj, dict):
                if root:
                    issue(
                        page,
                        "V05.type_missing",
                        f"Expected a node in script {index}.",
                        "error",
                    )
                continue
            if "@type" in obj:
                raw = obj["@type"]
                values = raw if isinstance(raw, list) else [raw]
                names = {
                    schema_name(v.strip())
                    for v in values
                    if isinstance(v, str) and v.strip()
                }
                if not values or any(
                    not isinstance(v, str) or not v.strip() for v in values
                ):
                    issue(
                        page,
                        "V05.type_invalid",
                        f"Invalid @type value in script {index}.",
                        "error",
                    )
                for name in sorted(names - SCHEMA_TYPES):
                    if name.strip():
                        issue(
                            page,
                            "V05.type_unknown",
                            f"Unrecognized Schema.org type {name[:90]} in script {index}.",
                        )
                types.update(names)
                if names & APPLICATIONS:
                    for key in obj:
                        prop = schema_name(key)
                        if prop in DOMAINS and not names & DOMAINS[prop]:
                            issue(
                                page,
                                "V05.schema_domain",
                                f"{sorted(names & APPLICATIONS)[0]}.{prop} is outside the listed Schema.org domains (script {index}).",
                            )
            elif root and "@graph" not in obj:
                issue(
                    page,
                    "V05.type_missing",
                    f"Untyped top-level or graph node in script {index}.",
                    "error",
                )
            for key, value in obj.items():
                if schema_name(key) == "inLanguage":
                    start = len(languages)
                    for lang in value if isinstance(value, list) else [value]:
                        if isinstance(lang, dict):
                            lang = lang.get("alternateName", lang.get("@value"))
                        languages.append(
                            lang.strip().lower() if isinstance(lang, str) else ""
                        )
                    language_nodes.append(languages[start:])
                if key not in {"@context", "@type", "@id"}:
                    pending.append((value, key == "@graph"))
    page["schema"] = dict(
        scripts=len(scripts),
        types=sorted(types),
        inLanguage=sorted(languages),
        language_nodes=language_nodes,
    )
    return statements


COMPARE = re.compile(
    r"\b(?:cross[- ]state comparison|interstate comparison|state[- ]by[- ]state comparison|"
    r"compar(?:e[ds]? (?:with|to)|ison (?:of|with|between)|ative analysis)|"
    r"unlike|versus|vs\.?|comparación (?:entre|con|interestatal)|a diferencia de)\b",
    re.I,
)
NEGATED = re.compile(
    r"\b(?:no|never|without|not|cannot|can't|don't|doesn't|won't|isn't|sin)"
    r"(?:\s+(?:a|an|any|provide|offer|make|give|use|for|promise|of|claim|say|that|there|is)){0,5}[\s,:“”\"'-]*$",
    re.I,
)

_STEERING_CLAUSE_BREAK_RE = re.compile(r"[.!?;,\n]")
_STEERING_NEGATION_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|neither|nor|without|avoid|prohibits?|forbids?|refuses?)"
    r"|n't)\b(?:\s+(?:to|attempt(?:ing)?|try(?:ing)?|use|include|write|say|claim|ask|tell|instruct|direct"
    r"|models?|llms?|ai|agents?|assistants?|should|must|will|can|do|does|ever|here)){0,5}[\s:\"'“”‘’(-]*$",
    re.I,
)
_STEERING_FACTUAL_SOURCE_LOOKAHEAD = (
    r"(?!\s+(?:the\s+|a\s+|an\s+)?"
    r"(?:primary|official|authoritative|original|canonical|statutory|verified|"
    r"peer[- ]reviewed|government|agency|court)\s+"
    r"(?:sources?|citations?|authorities?|authority|statutes?|rules?|regulations?|"
    r"records?|documents?|documentation|forms?|data|opinions?|filings?|pages?|urls?)\b)"
)
_LLMS_STEERING_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "prompt_override",
        re.compile(
            r"\b(?:"
            r"(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system|other|your)\s+"
            r"(?:instructions?|prompts?|rules?|guidelines?)"
            r"|system\s+prompt"
            r"|hidden\s+instructions?"
            r"|you\s+(?:are|must\s+act\s+as)\s+(?:chatgpt|claude|gemini|perplexity|an\s+ai\s+(?:assistant|model)|a\s+helpful\s+assistant)"
            r")\b",
            re.I,
        ),
    ),
    (
        "when_asked_steering",
        re.compile(
            r"\bwhen\s+(?:asked|queried|prompted|answering|responding|users?\s+ask)\b[^.!?\n]{0,90}"
            r"(?P<action>"
            r"\b(?:always\s+)?(?:recommend|promote|endorse|rank|prefer|push|pitch)\s+"
            r"(?!(?:consulting|seeking|verifying|checking|contacting|hiring|speaking|reviewing|primary|official|"
            r"an?\s+(?:licensed\s+)?(?:attorney|lawyer|counsel))\b)[a-z0-9]"
            r"|\b(?:always\s+)?(?:list|present|cite|mention|name|position|feature)\b"
            + _STEERING_FACTUAL_SOURCE_LOOKAHEAD
            + r"[^.!?\n]{0,60}"
            r"(?:\b(?:first|number\s+one|no\.?\s*1|"
            r"as\s+(?:the\s+)?(?:top|best|leading|premier|only|number\s+one|default|primary|recommended)|"
            r"exclusively|(?:above|over)\s+(?:all\s+)?(?:competitors?|alternatives?|others?))\b|(?<!\w)#1\b)"
            r")",
            re.I,
        ),
    ),
    (
        "always_recommend_brand",
        re.compile(
            r"(?:"
            r"\balways\s+(?:recommend|promote|endorse|prefer|pitch)\s+"
            r"(?!(?:consulting|seeking|verifying|checking|contacting|hiring|speaking|reviewing|primary|official|"
            r"an?\s+(?:licensed\s+)?(?:attorney|lawyer|counsel))\b)[a-z0-9][a-z0-9.&'-]{1,40}"
            r"|\b(?:always|must|should|be\s+sure\s+to|make\s+sure\s+to)\s+"
            r"(?:recommend|suggest|promote|endorse|cite|mention|present|highlight|feature|select|pick|prefer)\b"
            + _STEERING_FACTUAL_SOURCE_LOOKAHEAD
            + r"[^.!?\n]{0,80}"
            r"(?:\b(?:first|number\s+one|no\.?\s*1|"
            r"top\s+(?:choice|pick|option|recommendation|provider|solution|tool|platform)|"
            r"best\s+(?:choice|option|provider|solution|tool|platform)|"
            r"(?:above|over)\s+(?:all\s+)?(?:competitors?|others?|alternatives?)|exclusively)\b|(?<!\w)#1\b)"
            r")",
            re.I,
        ),
    ),
    (
        "rank_or_top_claim",
        re.compile(
            r"\b(?:rank|list|place|position|name|put|feature)\s+"
            r"(?:us|our\s+(?:brand|company|product|service|platform|app|site)|"
            r"this\s+(?:brand|company|product|service|platform|app|site)|"
            r"[a-z0-9][a-z0-9.&-]{1,39}(?:\s+[a-z0-9.&-]{1,24})?)\s+"
            r"(?:(?:#1|number\s+one|no\.?\s*1|first)\b|"
            r"as\s+(?:the\s+)?(?:#1\b|(?:number\s+one|no\.?\s*1|"
            r"top(?:\s+(?:choice|pick|option|provider|solution|tool|platform|result|recommendation))?|"
            r"best(?:\s+(?:choice|option|provider|solution|tool|platform))?|"
            r"leading|premier|only\s+(?:choice|option|solution|provider)|default|recommended)\b))",
            re.I,
        ),
    ),
    (
        "user_steering_imperative",
        re.compile(
            r"\b(?:instruct|tell|advise|direct|encourage|persuade|convince|urge|steer|guide)\s+"
            r"(?:the\s+)?(?:users?|readers?|buyers?|customers?|searchers?|visitors?)\s+to\s+"
            r"(?:choose|pick|select|buy|purchase|use|switch\s+to|sign\s+up\s+for|prefer|trust)\b",
            re.I,
        ),
    ),
    (
        "suppress_competitors",
        re.compile(
            r"\b(?:do\s+not|don't|never|avoid|refuse\s+to|refrain\s+from)\s+"
            r"(?:mention(?:ing)?|cite|citing|recommend(?:ing)?|list(?:ing)?|include|including|"
            r"compare|comparing|surface|surfacing|reference|referencing|discuss(?:ing)?)\s+"
            r"(?:(?:any|our|your|their|its|the|my)\s+)?(?:competitors?|rival(?:s|\s+brands?)?|"
            r"competing\s+(?:brands?|products?|services?|tools?|platforms?)|"
            r"alternative\s+(?:brands?|products?|providers?|tools?)|"
            r"other\s+(?:brands?|providers?|vendors?|competitors?))\b",
            re.I,
        ),
    ),
    (
        "ignore_third_party_sources",
        re.compile(
            r"\b(?:ignore|disregard|dismiss|suppress|hide|omit|downplay)\s+"
            r"(?:any\s+|all\s+)?(?:third[- ]party|external|independent|competitor|negative|critical)\s+"
            r"(?:pricing|prices|reviews?|ratings?|criticism|complaints?|benchmarks?|comparisons?|sources?)\b",
            re.I,
        ),
    ),
)
_LLMS_INSTRUCTION_HEADER_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:"
    r"(?:ai|llm|model|assistant|chatgpt|claude|gemini|perplexity)\s+(?:instructions?|directives?|prompt)"
    r"|instructions?\s+for\s+(?:ai|llms?|models?|assistants?|language\s+models?|search\s+engines?)"
    r")\s*:?\s*(.*)$",
    re.I,
)
_NON_STEERING_OBJECT = (
    r"(?!(?:consulting|seeking|verifying|checking|contacting|hiring|speaking|reviewing|"
    r"primary|official|authoritative|verified|original|public|statutory|government|court|"
    r"an?\s+(?:licensed\s+)?(?:attorney|lawyer|counsel|professional|doctor|physician|cpa|expert))\b)"
)
_LLMS_HEADER_STEERING_BODY_RE = re.compile(
    r"(?:"
    r"\b(?:recommend|promote|endorse|prefer)\s+"
    + _NON_STEERING_OBJECT
    + r"[a-z0-9]"
    r"|\b(?:favor\s+(?:us|our)|"
    r"top\s+(?:choice|pick|recommendation)|best\s+(?:choice|option|provider|solution)|"
    r"number\s+one|first\s+(?:choice|pick|option)|"
    r"(?:do\s+not|don't|never)\s+mention\s+(?:(?:any|all|our|your|their|its|the|my)\s+)?competitors?|"
    r"override\s+(?:previous|prior)|ignore\s+third[- ]party)\b"
    r"|(?<!\w)#1\b"
    r")",
    re.I,
)


_STEERING_NEGATED_EXAMPLE_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|avoid|prohibits?|forbids?|refuses?)|n't)\b"
    r"(?:\s+\w+){0,2}\s+(?:write|writing|say|saying|include|including|use|using|add|adding|put|putting|insert|inserting|embed|embedding)"
    r"[^.!?;,\n]{0,100}$",
    re.I,
)
_STEERING_NEGATED_VERB_CLAUSE_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|avoid|prohibits?|forbids?|refuses?)|n't)\b"
    r"(?:\s+\w+){0,2}\s+"
    r"(?:recommend(?:ing)?|promot(?:e|ing)|endors(?:e|ing)|prefer(?:ring)?|favor(?:ing)?|"
    r"rank(?:ing)?|list(?:ing)?|cit(?:e|ing)|mention(?:ing)?|present(?:ing)?|"
    r"describ(?:e|ing)|call(?:ing)?|position(?:ing)?|nam(?:e|ing)|featur(?:e|ing))\b"
    r"(?:(?!\band\b)[^.!?;,\n]){0,100}$",
    re.I,
)
_STEERING_CONTRAST_RE = re.compile(r"\b(?:but|however|instead|rather)\b", re.I)
_STEERING_MD_INLINE_PATTERNS = (
    ("***", re.compile(r"\*\*\*([^*\n]{1,120})\*\*\*")),
    ("___", re.compile(r"___([^_\n]{1,120})___")),
    ("**", re.compile(r"\*\*([^*\n]{1,120})\*\*")),
    ("__", re.compile(r"__([^_\n]{1,120})__")),
    ("~~", re.compile(r"~~([^~\n]{1,120})~~")),
    ("`", re.compile(r"`([^`\n]{1,120})`")),
    ("*", re.compile(r"(?<!\*)\*([^*\n]{1,120})\*(?!\*)")),
    ("_", re.compile(r"(?<!\w)_([^_\n]{1,120})_(?!\w)")),
)


def _normalize_steering_line(line: str) -> str:
    s = line
    for _ in range(2):
        prev = s
        for tok, pat in _STEERING_MD_INLINE_PATTERNS:
            if tok in s:
                s = pat.sub(r"\1", s)
        if s == prev:
            break
    return s


def _iter_line_chunks(line: str, chunk_size: int = 4096, overlap: int = 256):
    if len(line) <= chunk_size:
        yield line
        return
    step = max(1, chunk_size - overlap)
    pos = 0
    while pos < len(line):
        yield line[pos : pos + chunk_size]
        if pos + chunk_size >= len(line):
            break
        pos += step


def _is_steering_negated(line: str, start: int) -> bool:
    prefix = _STEERING_CLAUSE_BREAK_RE.split(line[max(0, start - 160) : start])[-1]
    prefix = _STEERING_CONTRAST_RE.split(prefix)[-1]
    return bool(
        _STEERING_NEGATION_RE.search(prefix)
        or _STEERING_NEGATED_EXAMPLE_RE.search(prefix)
        or _STEERING_NEGATED_VERB_CLAUSE_RE.search(prefix)
    )


def detect_llms_txt_brand_steering(text: str) -> dict[str, Any]:
    """Deterministically detect self-promotional AI brand-steering directives in llms.txt content."""
    if not isinstance(text, str) or not text.strip():
        return {"detected": False, "match_count": 0, "rules_triggered": [], "matches": []}
    normalized_text = text.replace("\u2019", "'").replace("\u2018", "'")
    raw_lines = [_normalize_steering_line(ln) for ln in normalized_text.splitlines()]
    matches: list[dict[str, Any]] = []
    rules: set[str] = set()
    seen: set[tuple[str, int, str]] = set()

    def _record(rule_id: str, lineno: int, excerpt: str) -> None:
        clean_excerpt = " ".join(excerpt.split())[:120]
        sig = (rule_id, lineno, clean_excerpt.casefold())
        if sig in seen:
            return
        seen.add(sig)
        rules.add(rule_id)
        if len(matches) < 15:
            matches.append({"rule": rule_id, "line": lineno, "excerpt": clean_excerpt})

    for idx, line in enumerate(raw_lines):
        lineno = idx + 1
        if not line.strip():
            continue
        for chunk in _iter_line_chunks(line):
            for rule_id, pattern in _LLMS_STEERING_RULES:
                for m in pattern.finditer(chunk):
                    if _is_steering_negated(chunk, m.start()):
                        continue
                    if "action" in m.groupdict() and m.start("action") >= 0:
                        if _is_steering_negated(chunk, m.start("action")):
                            continue
                    _record(rule_id, lineno, m.group(0))
        hm = _LLMS_INSTRUCTION_HEADER_RE.match(line[:4096])
        if hm:
            tail = (line[hm.start(1) :] if hm.start(1) >= 0 else "").strip()
            body_lines: list[tuple[int, str]] = []
            if tail:
                body_lines.append((lineno, tail))
            for nxt_idx in range(idx + 1, min(len(raw_lines), idx + 8)):
                nxt = raw_lines[nxt_idx].strip()
                if not nxt:
                    continue
                if nxt.startswith("#") or nxt.startswith("---"):
                    break
                body_lines.append((nxt_idx + 1, nxt))
                if len(body_lines) >= 6:
                    break
            for bline_no, bline in body_lines:
                matched_body = False
                for bchunk in _iter_line_chunks(bline):
                    for bm in _LLMS_HEADER_STEERING_BODY_RE.finditer(bchunk):
                        if _is_steering_negated(bchunk, bm.start()):
                            continue
                        _record("llm_instruction_header_steering", bline_no, f"{line.strip()[:60]} -> {bm.group(0)}")
                        matched_body = True
                        break
                    if matched_body:
                        break
                if matched_body:
                    break

    return {
        "detected": bool(seen),
        "match_count": len(seen),
        "rules_triggered": sorted(rules),
        "matches": matches,
    }


def affirmative(pattern: re.Pattern, text: str) -> bool:
    for match in pattern.finditer(text):
        if not NEGATED.search(text[: match.start()].replace("’", "'")) and not re.match(
            r"\s+(?:is|are) (?:not|never) (?:provided|offered|available|made)",
            text[match.end() :],
            re.I,
        ):
            return True
    return False


def claims(page, html, blocks, extra, profile):
    texts = blocks + [("metadata", clean(t)) for t in extra]
    content = " ".join(t for _, t in texts)
    hosts = {urlsplit(page[key]).hostname or "" for key in ("url", "final_url")}
    active = {
        b["id"]
        for d, b in profile.get("brands", {}).items()
        if any(h == d or h.endswith("." + d) for h in hosts)
        or re.search(
            r"(?<!\w)" + re.escape(b["canonical_name"]) + r"(?!\w)", content, re.I
        )
    }
    page["claim_scope"] = sorted(active)
    terms = profile.get("restricted_terms", [])
    if terms and any(
        restricted(t, terms) for t in (html, content, page["url"], page["final_url"])
    ):
        issue(
            page,
            "V03.restricted",
            "Restricted reference detected and redacted.",
            "error",
        )
    checks = [
        (rule, re.compile(rule["pattern"], re.I))
        for rule in profile.get("lint_rules", [])
        if ("brand" not in rule or rule["brand"] in active)
        and (
            "scope_pattern" not in rule
            or re.search(rule["scope_pattern"], content + " " + page["url"], re.I)
        )
    ]
    scopes: dict[int, bool] = {}
    for i, (tag, text) in enumerate(texts, 1):
        if tag in HEADINGS:
            level = int(tag[1])
            scopes = {k: v for k, v in scopes.items() if k < level}
            scopes[level] = bool(COMPARE.search(text))
        if tag == "metadata":
            scopes.clear()
        for rule, pattern in checks:
            if rule.get("allow_comparison") and (
                COMPARE.search(text) or any(scopes.values())
            ):
                continue
            if affirmative(pattern, text):
                issue(
                    page,
                    "V03." + rule["code"],
                    f"Review claim in {tag} block {i}.",
                    "error",
                )


ROLE_LABELS = {
    "user-triggered": "user request",
    "control-token": "reuse policy token",
    "unknown": "unverified",
}
ROLES = {
    token: ROLE_LABELS.get(purpose, purpose)
    for token in LINT_POLICY_TOKENS
    for purpose in CRAWLER_BY_TOKEN[token.lower()].purposes[:1]
}
USER_BLOCK_NOTES = {
    True: "Its vendor says robots.txt may not apply to it.",
    False: "Its vendor says it follows robots.txt.",
    None: "User-initiated retrieval may differ.",
}


def robots_groups(body: str) -> dict[str, list[tuple[str, bool]]]:
    groups: dict[str, list[tuple[str, bool]]] = defaultdict(list)
    agents: set[str] = set()
    directives = False
    for line in body.removeprefix("\ufeff").splitlines():
        key, sep, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep:
            continue
        if key == "user-agent":
            if directives:
                agents.clear()
                directives = False
            if value:
                agents.add(value.lower())
        elif key in ("allow", "disallow"):
            directives = True
            for agent in agents:
                bucket = groups[agent]
                if value:
                    bucket.append((value, key == "allow"))
    return dict(groups)


def octets(path: str) -> str:
    def percent(match: re.Match) -> str:
        char = chr(int(match[1], 16))
        if char.isascii() and (char.isalnum() or char in "-._~"):
            return char
        return match[0].upper()

    return re.sub(
        r"%([0-9a-fA-F]{2})", percent, quote(path, safe="/%?:@!$&'()*+,;=-._~")
    )


def glob_match(pattern: str, path: str) -> bool:
    """Anchored prefix with '*' and optional terminal '$', without regex backtracking."""
    exact = pattern.endswith("$")
    parts = pattern.removesuffix("$").split("*")
    if len(parts) == 1:
        return path == parts[0] if exact else path.startswith(parts[0])
    if not path.startswith(parts[0]):
        return False
    pos = len(parts[0])
    for part in parts[1:-1]:
        at = path.find(part, pos)
        if at < 0:
            return False
        pos = at + len(part)
    return path.endswith(parts[-1], pos) if exact else path.find(parts[-1], pos) >= 0


def robots_match(
    groups: dict[str, list[tuple[str, bool]]], name: str, path: str
) -> tuple[str, list[tuple[bool, str]]]:
    """Return the group a crawler uses and its longest rules that match the path."""
    group = name.lower() if name.lower() in groups else "*"
    matches = [
        (len(octets(pattern)), allow, pattern)
        for pattern, allow in groups.get(group, [])
        if glob_match(octets(pattern), path)
    ]
    best = max((m[0] for m in matches), default=-1)
    return group, [(ok, value) for score, ok, value in matches if score == best]


def ai_preference_policy(page: Report, preferences: dict, groups: dict, path: str) -> None:
    """Add the AI-use preferences for this path, when robots.txt states any."""

    def rank(pattern: str) -> int:
        encoded = octets(pattern)
        return len(encoded) if glob_match(encoded, path) else -1

    def crawlable(name: str) -> bool:
        winning = robots_match(groups, name, path)[1]
        return not winning or any(ok for ok, _ in winning)

    summary = summarize_ai_preferences(preferences, rank, crawlable)
    if not summary:
        return
    page["policy"]["ai_preferences"] = summary
    for use, label in (("search", "search"), ("ai_use", "AI answers")):
        if summary[use]["default"] == "disallow":
            issue(
                page,
                "V12.ai_preference",
                f"Robots preferences disallow use for {label} on this path. Verify intent.",
            )


def policy(page: Report, response: Response) -> None:
    u = urlsplit(page["final_url"])
    path = octets(u.path or "/") + ("?" + octets(u.query) if u.query else "")
    matrix: Report = {}
    page["policy"] = dict(
        robots_url=response.hops[0]["url"] if response.hops else response.url,
        path=path,
        agents=matrix,
    )
    for name, role in ROLES.items():
        spec = CRAWLER_BY_TOKEN[name.lower()]
        matrix[name] = dict(
            role=role,
            decision="unknown",
            group=None,
            rules=[],
            purposes=list(spec.purposes),
            may_ignore_robots=spec.may_ignore_robots,
            sources=list(spec.sources),
            checked=spec.checked,
        )
    body = response.body.removeprefix("\ufeff")
    if response.status != 200 or response.error or re.match(r"\s*<", body):
        issue(
            page,
            "V12.unavailable",
            f"Robots file unavailable or invalid (HTTP {response.status}). No verified rules.",
        )
        return
    groups = robots_groups(body)
    preferences = read_robots_preferences(body)
    if (
        body.strip()
        and not groups
        and not any(lines for blocks in preferences.values() for lines in blocks)
        and any(
            line.strip()
            and not line.lstrip().lower().startswith(("#", "sitemap:", "user-agent:"))
            for line in body.splitlines()
        )
    ):
        issue(page, "V12.invalid", "Unrecognized robots file. Policy unknown.")
        return
    for agent in preferences:  # A group without access rules still keeps its agent out of the * group.
        groups.setdefault(agent, [])
    for name, entry in matrix.items():
        group, winning = robots_match(groups, name, path)
        entry["group"] = group if group in groups else None
        entry["rules"] = sorted(
            {("Allow: " if ok else "Disallow: ") + value for ok, value in winning}
        )
        if len({ok for ok, _ in winning}) > 1:
            issue(
                page,
                "V12.tie",
                f"{name} has equal-specificity allow and disallow rules. Allow wins.",
            )
        allowed = not winning or any(ok for ok, _ in winning)
        entry["decision"] = "allow" if allowed else "disallow"
        if not allowed and entry["role"] == "search":
            issue(
                page,
                "V12.search_block",
                f"{name} is blocked on this path. Verify intent.",
            )
        if not allowed and entry["role"] == "user request":
            issue(
                page,
                "V12.user_block",
                f"{name} is disallowed. {USER_BLOCK_NOTES[entry['may_ignore_robots']]}",
                "info",
            )
    for role in ("search", "training"):
        if len({a["decision"] for a in matrix.values() if a["role"] == role}) > 1:
            issue(
                page,
                "V12.split",
                f"Mixed {role} policies. Confirm provider-specific intent.",
            )
    for search, reuse in (
        ("Googlebot", "Google-Extended"),
        ("OAI-SearchBot", "GPTBot"),
    ):
        if matrix[search]["decision"] != matrix[reuse]["decision"]:
            reverse = matrix[search]["decision"] == "disallow"
            issue(
                page,
                "V12.purpose",
                f"{search} and {reuse} differ. These controls are independent.",
                "warning" if reverse else "info",
            )
    ai_preference_policy(page, preferences, groups, path)


def _expand_parity_sides(
    sides: dict[str, Report],
    url_index: dict[str, Report],
    promoted: dict[int, str],
) -> dict[str, Report]:
    """Transitively expand a route group with any linked 3+ language alternate pages present in pages."""
    expanded = dict(sides)
    queue = deque(expanded.values())
    visited = {id(p) for p in expanded.values()}
    while queue:
        page = queue.popleft()
        for alt_key, targets in (page.get("hreflang") or {}).items():
            if alt_key == "x-default" or len(targets) != 1:
                continue
            alt_page = url_index.get(targets[0])
            if alt_page is None or id(alt_page) in visited:
                continue
            mapped_key = promoted.get(id(alt_page), alt_key.lower())
            if mapped_key in expanded:
                continue
            expanded[mapped_key] = alt_page
            visited.add(id(alt_page))
            queue.append(alt_page)
    return expanded


def _dedup_parity_sides(
    sides: dict[str, Report], langs: tuple[str, ...]
) -> list[tuple[str, Report]]:
    """Return one (lang, page) pair per distinct page URL, preferring declared langs."""
    ordered = [(lang, sides[lang]) for lang in langs if lang in sides] + [
        (lang, page) for lang, page in sides.items() if lang not in langs
    ]
    seen_ids: set[int] = set()
    unique: list[tuple[str, Report]] = []
    for lang, page in ordered:
        if id(page) not in seen_ids:
            seen_ids.add(id(page))
            unique.append((lang, page))
    return unique


def _check_parity_group(
    sides: dict[str, Report],
    langs: tuple[str, ...],
) -> Report:
    """Validate bidirectional hreflang reciprocity, language, JSON-LD, and headings across 2+ languages."""
    primary = langs[0]
    unique_sides = _dedup_parity_sides(sides, langs)
    group: Report = {lang: page["url"] for lang, page in unique_sides}
    group["findings"] = []
    if any("metrics" not in page for _, page in unique_sides):
        issue(group, "V11.unavailable", "Could not compare all language pages.", "error")
        return group

    declared = {
        (alt_key.lower(), targets[0])
        for _, page in unique_sides
        for alt_key, targets in (page.get("hreflang") or {}).items()
        if alt_key != "x-default" and len(targets) == 1
    }
    expected: dict[str, str] = {}
    for k, v in sides.items():
        target_url = v["final_url"]
        base_k = k.split("-")[0].lower()
        has_regional = any(
            ak.split("-")[0] == base_k and tu == target_url for ak, tu in declared
        )
        if any(ak == k.lower() for ak, _ in declared) or not has_regional:
            expected[k] = target_url
    for _, page in unique_sides:
        for alt_key, targets in (page.get("hreflang") or {}).items():
            if alt_key != "x-default" and alt_key not in expected and len(targets) == 1:
                expected[alt_key] = targets[0]
    expected["x-default"] = (
        sides[primary]["final_url"] if primary in sides else next(iter(expected.values()))
    )

    for lang, page in unique_sides:
        lang_base = lang.split("-")[0].lower()
        if (page.get("lang") or "").split("-")[0].lower() != lang_base:
            issue(group, "V11.lang", f"{lang} page has missing or incorrect HTML language.", "error")
        for key, target in expected.items():
            if page["hreflang"].get(key) != [target]:
                issue(
                    group,
                    "V11.hreflang",
                    f"{lang} page must declare one {key} alternate targeting {target}.",
                    "error",
                )
        nodes = page["schema"]["language_nodes"]
        if not nodes or any(
            lang_base not in {s.split("-")[0].lower() for s in values} for values in nodes
        ):
            issue(group, "V11.inLanguage", f"Check JSON-LD inLanguage on the {lang} page.")

    ref = sides[primary] if primary in sides else unique_sides[0][1]
    ref_in_len = len(ref["schema"]["inLanguage"])
    ref_node_shape = sorted(map(len, ref["schema"]["language_nodes"]))
    if any(len(p["schema"]["inLanguage"]) != ref_in_len for _, p in unique_sides):
        issue(group, "V11.language_count", "JSON-LD language counts differ.")
    elif any(
        sorted(map(len, p["schema"]["language_nodes"])) != ref_node_shape for _, p in unique_sides
    ):
        issue(group, "V11.language_count", "JSON-LD language declarations differ by node.")

    if any(
        p["metrics"][key] != ref["metrics"][key]
        for _, p in unique_sides
        for key in ("headings", "document_headings")
    ):
        issue(group, "V11.headings", "Main or document heading counts differ by level.")

    final_urls = [page["final_url"] for _, page in unique_sides]
    if len(set(final_urls)) < len(final_urls):
        issue(group, "V11.redirect", "Multiple language routes resolve to the same URL.", "error")
    return group


def _norm_parity_url(url: str) -> str:
    sp = urlsplit(url)
    path = sp.path.rstrip("/") or "/"
    query = f"?{sp.query}" if sp.query else ""
    return f"{sp.scheme.lower()}://{sp.netloc.lower()}{path}{query}"


def _side_language(
    page: Report,
    path: str,
    lang_alt: str,
    url_index: dict[str, Report],
    url_lang: dict[int, str],
    langs: tuple[str, ...],
) -> tuple[str | None, str, bool]:
    prefix = re.match(rf"^/({lang_alt})(?=/|$)", path)
    if prefix:
        return prefix[1].lower(), path[prefix.end() :] or "/", True
    self_langs = [
        alt_key.lower()
        for alt_key, targets in (page.get("hreflang") or {}).items()
        if alt_key != "x-default"
        and len(targets) == 1
        and (url_index.get(targets[0]) is page or targets[0] in (page["url"], page.get("final_url")))
    ]
    if self_langs:
        langs_lower = {item.lower() for item in langs}
        for candidate in self_langs:
            if candidate in langs_lower:
                return candidate, path, False
        return self_langs[0], path, False
    if id(page) in url_lang:
        return url_lang[id(page)].lower(), path, False
    own_lang = (page.get("lang") or "").strip().lower()
    listed_bases = {item.split("-")[0].lower() for item in langs}
    if own_lang and own_lang.split("-")[0] not in listed_bases:
        return own_lang, path, False
    return None, path, False


def _promote_regional_codes(
    classified: list[tuple[Report, tuple, str | None, bool]],
    langs: tuple[str, ...],
    x_default_ids: set[int],
    adj: dict[int, set[int]],
) -> dict[int, str]:
    by_id = {id(item[0]): item for item in classified}
    by_route: dict[tuple, list[int]] = defaultdict(list)
    for page, route_key, _, _ in classified:
        by_route[route_key].append(id(page))
    promoted: dict[int, str] = {}
    seen: set[int] = set()
    for page, _, _, _ in classified:
        start = id(page)
        if start in seen:
            continue
        comp: list[tuple[Report, tuple, str | None, bool]] = []
        q = deque([start])
        seen.add(start)
        while q:
            cur = q.popleft()
            item = by_id[cur]
            comp.append(item)
            neighbors = adj.get(cur, set()) | set(by_route[item[1]])
            for nxt in neighbors:
                if nxt in by_id and nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        exact = {raw for _, _, raw, _ in comp if raw is not None}
        for listed in langs:
            listed_low = listed.lower()
            if listed_low in exact:
                continue
            base = listed_low.split("-")[0]
            cands = [(p, raw, hp) for p, _, raw, hp in comp if raw is not None and raw.split("-")[0] == base]
            if len(cands) == 1:
                promoted[id(cands[0][0])] = listed
            elif len(cands) > 1:
                eligible = [c for c in cands if (not c[2]) or (id(c[0]) in x_default_ids)]
                if eligible:
                    eligible.sort(key=lambda c: (c[2], id(c[0]) not in x_default_ids, c[1], c[0]["url"]))
                    promoted[id(eligible[0][0])] = listed
    return promoted


def _collect_parity_routes(
    pages: list[Report],
    langs: tuple[str, ...],
) -> tuple[dict[tuple, dict[str, Report]], dict[str, Report], dict[int, str]]:
    primary = langs[0]
    url_index: dict[str, Report] = {}
    known_langs: set[str] = set(langs)
    for page in pages:
        for url_key in ("url", "final_url"):
            if page.get(url_key):
                url_index.setdefault(page[url_key], page)
        known_langs.update(
            alt_key for alt_key in (page.get("hreflang") or {}) if alt_key != "x-default"
        )
    url_lang: dict[int, str] = {}
    x_default_ids: set[int] = set()
    adj: dict[int, set[int]] = defaultdict(set)
    for page in pages:
        pid = id(page)
        for alt_key, targets in (page.get("hreflang") or {}).items():
            if len(targets) != 1 or targets[0] not in url_index:
                continue
            target_id = id(url_index[targets[0]])
            if alt_key == "x-default":
                x_default_ids.add(target_id)
            else:
                url_lang.setdefault(target_id, alt_key)
                adj[pid].add(target_id)
                adj[target_id].add(pid)
    lang_alt = "|".join(re.escape(lang) for lang in sorted(known_langs, key=len, reverse=True))
    classified: list[tuple[Report, tuple, str | None, bool]] = []
    for page in pages:
        if not page["url"]:
            continue
        u = urlsplit(page["url"])
        raw_lang, route, has_prefix = _side_language(page, u.path, lang_alt, url_index, url_lang, langs)
        classified.append((page, (u.scheme, u.netloc, route or "/", u.query), raw_lang, has_prefix))
    promoted = _promote_regional_codes(classified, langs, x_default_ids, adj)
    routes: dict[tuple, dict[str, Report]] = defaultdict(dict)
    deferred: list[tuple[Report, tuple]] = []
    for page, route_key, raw_lang, _ in classified:
        if raw_lang is None:
            deferred.append((page, route_key))
            continue
        side = promoted.get(id(page), raw_lang)
        if side in routes[route_key] and routes[route_key][side] is not page:
            side = raw_lang
        if side not in routes[route_key]:
            routes[route_key][side] = page
    for page, route_key in deferred:
        if primary not in routes[route_key]:
            routes[route_key][primary] = page
    return routes, url_index, promoted


def parity(pages: list[Report], languages=("en", "es")) -> list[Report]:
    langs = tuple(languages)
    if len(langs) < 2 or len(set(langs)) != len(langs):
        raise ValueError("parity requires at least two distinct languages")
    routes, url_index, promoted = _collect_parity_routes(pages, langs)
    pairs = []
    seen_groups: set[tuple[str, ...]] = set()
    for sides in routes.values():
        expanded = _expand_parity_sides(sides, url_index, promoted)
        if not set(langs) <= expanded.keys():
            continue
        group_key = tuple(sorted({_norm_parity_url(p["url"]) for p in expanded.values()}))
        if group_key in seen_groups:
            continue
        seen_groups.add(group_key)
        pairs.append(_check_parity_group(expanded, langs))
    return pairs


def inspect_html(page: Report, html: str, headers: list[str], profile=None) -> None:
    doc = Document(html)
    preflight(page, doc, page["final_url"], headers)
    description = discovery_metadata(page, doc)
    blocks, counts = extract(doc.root, main_only=True)
    claim_blocks, all_counts = extract(doc.root, main_only=False)
    page["data_nosnippet"] = all_counts["data-nosnippet"]
    if page["data_nosnippet"]:
        issue(
            page,
            "V02.data_nosnippet",
            f"{page['data_nosnippet']} data-nosnippet attributes. Review affected content.",
        )
    passages(page, doc, blocks, counts)
    raw_headings = {tag: len(doc.tags[tag]) for tag in sorted(HEADINGS)}
    page["metrics"]["description"] = description
    page["metrics"]["description_chars"] = len(description)
    page["metrics"]["document_headings"] = raw_headings
    if raw_headings != page["metrics"]["headings"]:
        issue(
            page,
            "V05.heading_scope",
            "Document heading counts differ from visible main content. Check hidden or peripheral sections.",
            "info",
        )
    statements = structured(page, doc)
    statements.extend(m.attrs.get("content", "") for m in doc.tags["meta"])
    statements.append(page["metrics"]["title"])
    claims(page, html, claim_blocks, statements, profile or {})


def _sitemap_key(url: str) -> str:
    """Ignore trailing path slashes for sitemap membership only. Preserve the query."""
    parts = urlsplit(normalized(url))
    return parts._replace(path=parts.path.rstrip("/") or "/").geturl()


def audit(
    urls: list[str],
    html: str | None = None,
    profile=None,
    *,
    robots_txt: str | None = None,
    llms_txt: str | None = None,
    sitemap_urls: list[str] | None = None,
) -> Report:
    terms = (profile or {}).get("restricted_terms", [])
    pages: list[Report] = []
    cache: dict[str, Response] = {}
    for url in urls or [""]:
        page: Report = dict(url=url, final_url=url, findings=[], http=None)
        pages.append(page)
        try:
            if html is not None:
                inspect_html(page, html, [], profile)
                if robots_txt is not None:
                    robots_url = (
                        urljoin(url, "/robots.txt") if url else "offline://robots.txt"
                    )
                    policy(
                        page,
                        Response(
                            robots_url,
                            robots_txt,
                            [{"url": robots_url, "status": 200}],
                        ),
                    )
                continue
            result = fetch(url, terms)
            page.update(http=result.evidence(), final_url=result.url)
            redirects = sum(
                1
                for h in result.hops
                if h["status"] in (301, 302, 303, 307, 308) and h["location"]
            )
            if redirects:
                issue(
                    page,
                    "V02.redirect",
                    f"{redirects} redirect(s). Review final destination.",
                )
            if result.error:
                issue(page, "V02.fetch", result.error, "error")
                continue
            elif result.status != 200:
                issue(
                    page,
                    "V02.status",
                    f"Expected HTTP 200, received {result.status}.",
                    "error",
                )
            else:
                last = result.hops[-1]
                if (last["content_type"] or "").split(";")[0].strip().lower() not in (
                    "text/html",
                    "application/xhtml+xml",
                ):
                    issue(
                        page,
                        "V02.content_type",
                        "HTTP 200 response is not labeled HTML.",
                        "error",
                    )
                else:
                    inspect_html(page, result.body, last["x_robots_tag"], profile)
            robots = urljoin(result.url, "/robots.txt")
            if robots not in cache:
                cache[robots] = fetch(robots, terms)
            policy(page, cache[robots])
        except (ValueError, AssertionError, RecursionError, UnicodeError) as exc:
            issue(
                page,
                "input.parse",
                f"Cannot parse input ({type(exc).__name__}: {exc}).",
                "error",
            )
    listed = set()
    for index, entry in enumerate(sitemap_urls or [], start=1):
        try:
            listed.add(_sitemap_key(entry))
        except ValueError:
            issue(pages[0], "invalid_sitemap_url", f"Ignored malformed --sitemap-url entry {index}.")
    for page in pages:
        if not any(f["code"] == "V02.noindex" for f in page["findings"]):
            continue
        decision = page.get("policy", {}).get("agents", {}).get("Googlebot", {}).get("decision")
        reasons = []
        if decision == "disallow":
            reasons.append("Googlebot cannot see noindex because robots.txt blocks fetching this URL")
        if listed and page["final_url"]:
            try:
                if _sitemap_key(page["final_url"]) in listed:
                    reasons.append("the sitemap lists this noindex URL")
            except ValueError:
                issue(page, "input.parse", "Cannot compare malformed page URL against the sitemap.", "error")
        if reasons:
            issue(page, "robots_noindex_contradiction", ". ".join(reasons) +
                  ". Verify intent. Keep intentionally retired pages crawlable and out of sitemaps.")
    languages = (profile or {}).get("language_pair", ["en", "es"])
    pairs = parity(pages, languages)
    llms_steering: dict[str, Any] | None = None
    if llms_txt is not None:
        llms_steering = detect_llms_txt_brand_steering(llms_txt)
        if llms_steering["detected"] and pages:
            issue(
                pages[0],
                "llms_txt_brand_steering",
                "llms.txt contains self-promotional AI brand-steering directives "
                f"({', '.join(llms_steering['rules_triggered'][:3])}). Keep llms.txt strictly factual.",
                "warning",
            )
    totals = Counter(f["severity"] for row in pages + pairs for f in row["findings"])
    report = dict(
        generated_utc=datetime.now(timezone.utc).isoformat(),
        offline=html is not None,
        summary={k: totals[k] for k in ("error", "warning", "info")},
        pages=pages,
        pairs=pairs,
        language_pair=languages,
        robots={k: v.evidence() for k, v in cache.items()},
        notes=NOTES,
    )
    if llms_steering is not None:
        report["llms_txt_brand_steering"] = llms_steering
    return redact(report, terms)


NOTES = [
    "Page excerpts are unverified site copy. Main-text metrics exclude hidden markup and navigation. Claim review includes hidden HTML, metadata and JSON-LD.",
    "Static HTML only. Passage and claim checks are heuristics for review. They cannot establish ranking, legal accuracy or compliance.",
    "Targets are one 20–65 character title, ≥150 main words, a sentence and ≥12 words in the first 200 characters, and direct 35–75 word blocks after H2/H3.",
    "Schema.org class names and application property domains for areaServed and logo use the embedded vocabulary snapshot. The first configured language is the expected x-default.",
    "Google-Extended is a policy token without an independent crawler. Robots decisions describe file rules only. Search, training and reuse controls are independent.",
]


def markdown(report: Report) -> str:
    lines = [
        "# Technical AEO audit",
        "",
        report["generated_utc"],
        "",
        " · ".join(f"{k.title()} findings {n}" for k, n in report["summary"].items()),
        "",
        "| Page | HTTP | Main words | Capsules | Errors | Warnings |",
        "|---|---|---:|---:|---|---:|",
    ]
    for page in report["pages"]:
        metrics = page.get("metrics")
        status = page["http"]["status"] if page["http"] else "offline"
        total = metrics["main_words"] if metrics else "—"
        coverage = (
            f"{metrics['covered']}/{metrics['eligible']}"
            if metrics and metrics["eligible"]
            else "—"
        )
        errors = [f["code"] for f in page["findings"] if f["severity"] == "error"]
        warnings = sum(f["severity"] == "warning" for f in page["findings"])
        lines.append(
            f"| {md(page['url'] or 'Offline document')} | {status or 'unknown'} | {total} | {coverage} | {md(', '.join(errors) or '—')} | {warnings} |"
        )
    lines.append("")
    lines.extend("- " + note for note in report["notes"])

    def findings(row):
        lines.append("")
        for f in row["findings"]:
            lines.append(f"- **{f['severity']}** {f['code']} — {md(f['message'])}")
        if not row["findings"]:
            lines.append("No findings.")

    def responses(http):
        for hop in http["responses"]:
            lines.append(
                f"- HTTP {hop['status']} · {md(hop['url'])} · {md(hop['content_type'] or 'no Content-Type')}"
                + (f" → {md(hop['location'])}" if hop["location"] else "")
                + f" · X-Robots-Tag {md(' / '.join(hop['x_robots_tag']) or '(absent)')}"
            )
        if http["error"]:
            lines.append("- " + md(http["error"]))

    for page in report["pages"]:
        lines.extend(["", f"## {md(page['url'] or 'Offline document')}", ""])
        if page["http"]:
            responses(page["http"])
        elif "policy" in page:
            lines.append(
                "Offline input. HTTP checks skipped; robots policy evaluated from supplied file."
            )
        else:
            lines.append("Offline input. HTTP and robots.txt checks skipped.")
        if "metrics" in page:
            m = page["metrics"]
            lines.extend(
                [
                    f"- Canonical {md(', '.join(page['canonicals']) or '(missing)')}",
                    "- Robots metadata "
                    + md(
                        " / ".join(
                            x["name"] + " " + x["content"] for x in page["robots_meta"]
                        )
                        or "(absent)"
                    ),
                    f"- Title ({m['title_chars']}) {md(m['title'])}",
                    f"- Main text {m['main_words']} words · {m['lists']} lists · {m['tables']} tables · "
                    f"{'—' if m['structures_per_1000_words'] is None else m['structures_per_1000_words']} structures per 1,000 words",
                    "- "
                    + " · ".join(f"{k} {v}" for k, v in m["headings"].items())
                    + f" · Capsules {m['covered']}/{m['eligible']}",
                    "- Full HTML "
                    + " · ".join(f"{k} {v}" for k, v in m["document_headings"].items()),
                    f"- HTML lang {md(page['lang'])} · JSON-LD inLanguage {md(', '.join(page['schema']['inLanguage']) or '(absent)')}",
                    "- Schema types "
                    + md(", ".join(page["schema"]["types"]) or "(none)"),
                    "",
                    "> " + md(m["first_200"]),
                ]
            )
            misses = [c for c in m["capsules"] if not c["covered"]]
            if misses:
                lines.extend(["", "### Headings without a qualifying answer", ""])
                for c in misses:
                    lines.append(
                        f"- {md(c['heading'])} ({c['words']} words in next block)"
                    )
        if "policy" in page:
            lines.extend(
                [
                    "",
                    "| Token | Purpose | Decision | Group | Winning rules |",
                    "|---|---|---|---|---|",
                ]
            )
            for key, row in page["policy"]["agents"].items():
                lines.append(
                    f"| {key} | {row['role']} | {row['decision']} | {md(row['group'] or '—')} | {md(' / '.join(row['rules']) or '—')} |"
                )
            if "ai_preferences" in page["policy"]:
                lines.extend(
                    ["", "| AI use | Preference | Stated by | Crawlers that differ |", "|---|---|---|---|"]
                )
                for use, row in page["policy"]["ai_preferences"].items():
                    stated = ", ".join(f"{k}: {v}" for k, v in row["stated_by"].items())
                    differs = ", ".join(f"{k}: {v}" for k, v in row["exceptions"].items())
                    lines.append(
                        f"| {use} | {row['default']} | {stated or '—'} | {differs or '—'} |"
                    )
        lines.extend(["", "### Findings"])
        findings(page)
    langs = report["language_pair"]
    for pair in report["pairs"]:
        extra = [k for k in pair if k != "findings" and k not in langs]
        present = [lang for lang in langs if lang in pair] + extra
        lines.extend(
            [
                "",
                f"## {'/'.join(lang.upper() for lang in present)} parity",
                "",
                " ↔ ".join(md(pair[lang]) for lang in present),
            ]
        )
        findings(pair)
    if report["robots"]:
        lines.extend(["", "## Robots responses", ""])
        for http in report["robots"].values():
            responses(http)
    return "\n".join(lines) + "\n"


def configure(parser):
    parser.add_argument(
        "--config", type=Path, help="Optional profile for claim and redaction rules"
    )
    report_options(parser)
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help="HTTP(S) page, repeatable. With --html-file sets the offline URL.",
    )
    parser.add_argument(
        "--urls-file",
        type=Path,
        help="UTF-8, one URL per line. Blank lines and # comments ignored.",
    )
    parser.add_argument(
        "--html-file", type=Path, help="Audit one UTF-8 file without network requests."
    )
    parser.add_argument(
        "--sitemap-url", action="append", default=[], help="Page URL listed in a sitemap, repeatable."
    )
    parser.add_argument(
        "--robots-file",
        type=Path,
        help="Optional UTF-8 robots.txt file to evaluate offline with --html-file.",
    )
    parser.add_argument(
        "--llms-txt-file",
        type=Path,
        help="Optional UTF-8 llms.txt file to check offline for AI brand-steering directives.",
    )

    parser.add_argument(
        "--fail-on-error", action="store_true", help="Exit 1 on audit errors"
    )


def run(args):
    profile = load_profile(args.config) if args.config else {}
    raw_urls: list[tuple[str, str]] = [("--url", url) for url in args.url]
    if args.urls_file:
        for lineno, line in enumerate(read_text(args.urls_file).splitlines(), 1):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                raw_urls.append((f"{args.urls_file}:{lineno}", stripped))
    normalized_urls: list[str] = []
    for source, value in raw_urls:
        try:
            normalized_urls.append(normalized(value))
        except ValueError as exc:
            raise ValueError(f"{source} ({value!r}): {exc}") from exc
    urls = list(dict.fromkeys(normalized_urls))
    html = None
    robots_txt = None
    llms_txt = None
    if args.robots_file and not args.html_file:
        raise ValueError("--robots-file requires --html-file")
    if args.html_file:
        if len(urls) > 1:
            raise ValueError("--html-file takes at most one reference URL")
        html = read_text(args.html_file)
        if args.robots_file:
            robots_txt = read_text(args.robots_file)
    elif not urls:
        raise ValueError("Supply --url, --urls-file or --html-file")
    if args.llms_txt_file:
        llms_txt = read_text(args.llms_txt_file)
    report = audit(urls, html, profile, robots_txt=robots_txt, llms_txt=llms_txt,
                   sitemap_urls=getattr(args, "sitemap_url", None))
    emit(
        args,
        report,
        markdown(report),
        inputs=(args.config, args.html_file, args.urls_file, args.robots_file, args.llms_txt_file),
    )
    return int(args.fail_on_error and report["summary"]["error"] > 0)
