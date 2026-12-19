"""Extract page text and check HTML, answer claims and source snapshots."""

import hashlib
import json
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from parapro_aeo.lint import (
    _LLMS_INSTRUCTION_HEADER_RE,
    _NON_STEERING_OBJECT,
    _STEERING_CLAUSE_BREAK_RE,
    _STEERING_CONTRAST_RE,
    _STEERING_NEGATED_EXAMPLE_RE,
)


def normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).split())
_SENTENCE_END = re.compile(r"[.!?;:\u2026][\"')\]\u201d\u2019]*\Z")
_LINE_START_BREAK = re.compile(r"^(?:[0-9]|[-*+\u2022\u2013\u2014]|\s*#)")
_HTML_NEWLINE = re.compile(r"[\r\n\u2028\u2029]+")


def _is_hard_line_break(prev, nxt):
    if _SENTENCE_END.search(prev):
        return True
    lead = nxt.lstrip("\"'([\u201c\u2018")
    if (lead and lead[0].isupper()) or _LINE_START_BREAK.match(nxt):
        return True
    return False


def normalize_lines(text):
    raw_lines = unicodedata.normalize("NFC", text).splitlines()
    out = []
    saw_blank = False
    for raw in raw_lines:
        collapsed = " ".join(raw.split())
        if not collapsed:
            if out:
                saw_blank = True
            continue
        if not out:
            out.append(collapsed)
        elif saw_blank or _is_hard_line_break(out[-1], collapsed):
            out.append(collapsed)
        else:
            out[-1] = f"{out[-1]} {collapsed}"
        saw_blank = False
    return "\n".join(out)


def reject_constant(_):
    raise ValueError("Invalid JSON number")


def _unique_json_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated JSON key")
    return obj
_SCHEMA_TYPE_PREFIX_RE = re.compile(r"^(?:https?://(?:www\.)?schema\.org/|schema:)")


def _schema_name(value):
    return _SCHEMA_TYPE_PREFIX_RE.sub("", value.strip())


def strings(data):
    if isinstance(data, dict):
        for k, value in data.items():
            if k not in ("@id", "@context", "url"):
                yield from strings(value)
    elif isinstance(data, list):
        for value in data:
            yield from strings(value)
    elif isinstance(data, str):
        yield data


class Page(HTMLParser):
    VOID = set("area base br col embed hr img input link meta param source track wbr".split())
    BLOCK = set(
        "article aside div footer header section nav main h1 h2 h3 h4 h5 h6 li p blockquote td tr ul ol br".split()
    )
    CLAIM_BLOCK = BLOCK | set("dt dd th dl table caption figcaption summary address pre".split())
    P_CLOSERS = frozenset(
        "address article aside blockquote details div dl dt dd fieldset figcaption figure footer form "
        "h1 h2 h3 h4 h5 h6 header hgroup hr li main menu nav ol p pre section table ul".split()
    )

    def __init__(self, html):
        super().__init__()
        self.stack = []
        self.blocks = []
        self.buffer = []
        self.claim_blocks = []
        self._claim_buf = []
        self.has_markup = False
        self.tag = ""
        self.metadata = []
        self.meta_tags = {}
        self.robots = []
        self.canonicals = []
        self.jsonld = []
        self.invalid = 0
        self.nosnippet = False
        try:
            self.feed(html)
            self.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested markup") from exc
        self.flush()
        self.visible = normalize(" ".join(s for _, s in self.blocks))

    def flush_claims(self):
        raw = "".join(self._claim_buf)
        text = normalize_lines(raw)
        if text:
            self.claim_blocks.append(text)
        self._claim_buf.clear()

    def _flush_blocks_only(self):
        text = normalize("".join(self.buffer))
        if text:
            self.blocks.append((self.tag, text))
        self.buffer.clear()

    def flush(self):
        self._flush_blocks_only()
        self.flush_claims()

    def _close_open(self, targets, boundaries):
        for i in range(len(self.stack) - 1, -1, -1):
            open_tag, was_hidden, _ = self.stack[i]
            if open_tag in targets:
                if not was_hidden:
                    if open_tag in self.BLOCK:
                        self.flush()
                        self.tag = ""
                    elif open_tag in self.CLAIM_BLOCK:
                        self.flush_claims()
                del self.stack[i:]
                return
            if open_tag in boundaries:
                return

    def handle_starttag(self, tag, attrs):
        self.has_markup = True
        if tag == "li":
            self._close_open({"li"}, {"ul", "ol", "menu"})
        elif tag in {"dt", "dd"}:
            self._close_open({"dt", "dd"}, {"dl"})
        elif tag in {"td", "th"}:
            self._close_open({"td", "th"}, {"tr", "table"})
        elif tag == "tr":
            self._close_open({"tr", "td", "th"}, {"table"})
        elif tag == "option":
            self._close_open({"option"}, {"select", "optgroup"})
        if tag in self.P_CLOSERS:
            self._close_open({"p"}, {"table", "td", "th", "caption", "template", "svg"})
        a = {k: (v or "").strip() for k, v in attrs}
        hidden = bool(self.stack and self.stack[-1][1])
        if not hidden:
            if tag == "link" and "canonical" in a.get("rel", "").lower().split():
                self.canonicals.append(a.get("href", ""))
            if tag == "meta":
                content = normalize(a.get("content", ""))
                if content:
                    for attr_key in ("name", "property"):
                        key_val = a.get(attr_key, "").lower()
                        if key_val:
                            self.meta_tags.setdefault((attr_key, key_val), []).append(content)
                meta_names = {a.get("name", "").lower(), a.get("property", "").lower()} - {""}
                if any(mn == "robots" or mn.endswith("bot") for mn in meta_names):
                    self.robots.append(a.get("content", "").lower())
                if meta_names & {"description", "og:title", "og:description", "twitter:title", "twitter:description"}:
                    self.metadata.append(a.get("content", ""))
            if "data-nosnippet" in a:
                self.nosnippet = True
        hidden = (
            hidden
            or tag in {"script", "style", "template", "noscript", "svg"}
            or "hidden" in a
            or a.get("aria-hidden", "").lower() == "true"
            or bool(
                re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", a.get("style", ""), re.I)
            )
        )
        if not hidden:
            if tag == "br":
                if any(t in {"h1", "h2", "h3", "h4", "h5", "h6"} for t, _, _ in self.stack):
                    self.buffer.append(" ")
                else:
                    self._flush_blocks_only()
                    self.tag = tag
                self._claim_buf.append("\n")
            elif tag in self.BLOCK:
                self.flush()
                self.tag = tag
            elif tag in self.CLAIM_BLOCK:
                self.flush_claims()
        if tag not in self.VOID:
            if len(self.stack) >= 256:
                raise ValueError("Excessive nesting")
            self.stack.append((tag, hidden, a.get("type", "").split(";", 1)[0].strip().lower()))

    def handle_endtag(self, tag):
        self.has_markup = True
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if not self.stack[i][1]:
                    if tag in self.BLOCK:
                        self.flush()
                        self.tag = ""
                    elif tag in self.CLAIM_BLOCK:
                        self.flush_claims()
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.stack:
            tag, hidden, kind = self.stack[-1]
            if tag == "script" and kind == "application/ld+json":
                try:
                    self.jsonld.append(
                        json.loads(data, object_pairs_hook=_unique_json_pairs, parse_constant=reject_constant)
                    )
                except (ValueError, RecursionError):
                    self.invalid += 1
            if tag == "title":
                self.metadata.append(data)
                return
            if hidden:
                return
        self.buffer.append(data)
        if self.has_markup and not any(t == "pre" for t, _, _ in self.stack):
            self._claim_buf.append(_HTML_NEWLINE.sub(" ", data))
        else:
            self._claim_buf.append(data)

    def surfaces(self):
        yield "html", "\n\n".join(self.claim_blocks)
        yield "metadata", ". ".join(self.metadata)
        for obj in self.jsonld:
            yield "json_ld", ". ".join(strings(obj))


def many(obj):
    return obj if isinstance(obj, list) else [obj]


def schema_issues(page):
    issues = set()
    if page.invalid:
        issues.add("invalid_json_ld")
    if not page.jsonld and not page.invalid:
        issues.add("missing_json_ld")
    for document in page.jsonld:
        if not document:
            issues.add("empty_json_ld")
        for root in many(document):
            if not isinstance(root, dict):
                issues.add("invalid_json_ld_root")
                continue
            if not any(
                (isinstance(c, str) and c.strip().rstrip("/") in ("https://schema.org", "http://schema.org"))
                or (
                    isinstance(c, dict)
                    and str(c.get("@vocab", "")).strip().rstrip("/") in ("https://schema.org", "http://schema.org")
                )
                for c in many(root.get("@context"))
            ):
                issues.add("schema_context")
            nodes = root.get("@graph", [root])
            if not isinstance(nodes, list) or not nodes:
                issues.add("invalid_graph")
                continue
            for node in nodes:
                raw_types = many(node.get("@type")) if isinstance(node, dict) and "@type" in node else []
                if not raw_types or not all(isinstance(t, str) and t.strip() for t in raw_types):
                    issues.add("schema_type")
                    continue
                types = [_schema_name(t) for t in raw_types]
                if "Article" in types and not node.get("headline"):
                    issues.add("article_headline")
                if "FAQPage" in types:
                    questions = many(node.get("mainEntity")) if node.get("mainEntity") is not None else []
                    if not questions:
                        issues.add("faq_question")
                    for q in questions:
                        q_raw_types = many(q.get("@type")) if isinstance(q, dict) and "@type" in q else []
                        q_types = [_schema_name(t) for t in q_raw_types if isinstance(t, str) and t.strip()]
                        if (
                            not isinstance(q, dict)
                            or not q_raw_types
                            or len(q_types) != len(q_raw_types)
                            or "Question" not in q_types
                            or not q.get("name")
                        ):
                            issues.add("faq_question")
                            continue
                        answer = q.get("acceptedAnswer")
                        a_raw_types = many(answer.get("@type")) if isinstance(answer, dict) and "@type" in answer else []
                        a_types = [_schema_name(t) for t in a_raw_types if isinstance(t, str) and t.strip()]
                        if (
                            not isinstance(answer, dict)
                            or not a_raw_types
                            or len(a_types) != len(a_raw_types)
                            or "Answer" not in a_types
                            or not answer.get("text")
                        ):
                            issues.add("faq_answer")
    return sorted(issues)
RISK = {
    "law_firm": r"law firm|licensed (?:lawyer|attorney)",
    "legal_advice": r"(?:is|constitutes?|provides?|offers?|gives?|delivers?) (?:personalized )?legal advice",
    "guarantee": r"guarantee[sd]? (?:a |an |your )?(?:approval|success|outcomes?|results?|clemency|pardon|win)|100% accurate",
}
LAUNCH = r"(?:publicly |already )?(?:live|launched|available now)|now available|open to (?:the )?public|publicly available|sign up (?:today|now)"
NEGATION = re.compile(
    r"(?:\b(?:no|not(?! only\b)|never|without|neither|nor|cannot)|n't)\b(?: [\w'-]+){0,5} $"
)

DISCLAIMER_REFERRAL = re.compile(
    r"\b(?:consult(?:ing)?|contact(?:ing)?|hire|hiring|retain(?:ing)?|seek(?:ing)?|"
    r"speak(?:ing)? (?:to|with)|talk(?:ing)? (?:to|with)|ask(?:ing)?|"
    r"advice from|reviewed by|find(?:ing)?|refer(?:ral)? to)\b(?: [\w'-]+){0,4} $"
)

BREAK = re.compile(
    r"[.!?;,\n]|\b(?:but|however|instead|although)\b|(?<!not )\byet\b|\band (?:it |they |we )?(?:does |do |is |are )?$"
)


def _ws_pattern(pattern):
    out = []
    in_class = False
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            nxt = pattern[i + 1]
            if nxt == " " and not in_class:
                out.append(r"\s+")
            else:
                out.append(ch + nxt)
            i += 2
            continue
        if ch == "[":
            in_class = True
            out.append(ch)
        elif ch == "]" and in_class:
            in_class = False
            out.append(ch)
        elif ch == " ":
            out.append(r"\s" if in_class else r"\s+")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def affirmative(text, pattern, *, allow_referral=False):
    text = text.lower().replace("’", "'")
    compiled = r"(?<!\w)(?:" + _ws_pattern(pattern) + r")(?!\w)"
    for m in re.finditer(compiled, text):
        prefix = BREAK.split(text[max(0, m.start() - 120) : m.start()])[-1]
        if NEGATION.search(prefix):
            continue
        if allow_referral and DISCLAIMER_REFERRAL.search(prefix):
            continue
        if re.match(r"[ \t]+(?:is|are|was|were)\s+(?:not|never)\b", text[m.end() : m.end() + 20]):
            continue
        return True
    return False


def risks(text):
    return [
        code
        for code, pattern in RISK.items()
        if affirmative(text, pattern, allow_referral=(code == "law_firm"))
    ]


def _norm_canonical(url):
    p = urlsplit(url)
    scheme = p.scheme.lower()
    if scheme in ("http", "https"):
        if not p.hostname or any(ch.isspace() for ch in p.netloc):
            raise ValueError("Invalid HTTP(S) URL")
    host = (p.hostname or "").lower()
    port = p.port
    default_port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    netloc = f"[{host}]" if ":" in host else host
    if port and port != default_port:
        netloc = f"{netloc}:{port}"
    return p._replace(scheme=scheme, netloc=netloc, path=p.path or "/", fragment="").geturl()
SOCIAL_META_TAGS = (
    ("property", "og:title"),
    ("property", "og:description"),
    ("property", "og:image"),
    ("property", "og:url"),
    ("name", "twitter:card"),
    ("name", "twitter:title"),
    ("name", "twitter:description"),
)

_STEERING_NEGATION_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|neither|nor|without|avoid|prohibits?|forbids?|refuses?)"
    r"|n't)\b(?:\s+(?:to|attempt(?:ing)?|try(?:ing)?|use|include|write|say|claim|ask|tell|instruct|direct"
    r"|models?|llms?|ai|agents?|assistants?|should|must|will|can|do|does|ever|here|always)){0,5}[\s:\"'“”‘’(-]*$",
    re.I,
)

_STEERING_CLAUSE_NEGATED_VERB_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|avoid|prohibits?|forbids?|refuses?)|n't)\b"
    r"(?:\s+(?:to|ever|always)){0,2}\s+"
    r"(?:recommend(?:ing)?|promote|promoting|endorse|endorsing|rank(?:ing)?|list(?:ing)?|"
    r"place|placing|position(?:ing)?|prefer(?:ring)?|pitch(?:ing)?|cite|citing|mention(?:ing)?|"
    r"describe|describing|present(?:ing)?|feature|featuring|treat(?:ing)?|frame|framing)\b",
    re.I,
)

_MD_EMPHASIS_PATTERNS = (
    ("***", re.compile(r"\*\*\*([^*\n]{1,120})\*\*\*")),
    ("___", re.compile(r"___([^_\n]{1,120})___")),
    ("**", re.compile(r"\*\*([^*\n]{1,120})\*\*")),
    ("__", re.compile(r"__([^_\n]{1,120})__")),
    ("~~", re.compile(r"~~([^~\n]{1,120})~~")),
    ("`", re.compile(r"`([^`\n]{1,120})`")),
    ("*", re.compile(r"(?<!\*)\*([^*\n]{1,120})\*(?!\*)")),
    ("_", re.compile(r"(?<!\w)_([^_\n]{1,120})_(?!\w)")),
)

_STEERING_PREFILTER_RE = re.compile(
    r"\b(?:ignore|disregard|forget|override|system|hidden|you|when|always|must|should|be|make|"
    r"rank|list|place|position|name|put|feature|instruct|tell|advise|direct|encourage|"
    r"persuade|convince|urge|steer|guide|do|don't|never|avoid|refuse|refrain|"
    r"dismiss|suppress|hide|omit|downplay)\b",
    re.I,
)


def _strip_md_emphasis(text):
    out = text
    for _ in range(2):
        prev = out
        for tok, pat in _MD_EMPHASIS_PATTERNS:
            if tok in out:
                out = pat.sub(r"\1", out)
        if out == prev:
            break
    return out


def _iter_line_segments(raw_line, window=4096, overlap=512):
    n = len(raw_line)
    if n <= window:
        yield raw_line
        return
    step = window - overlap
    pos = 0
    while pos < n:
        yield raw_line[pos : pos + window]
        if pos + window >= n:
            break
        pos += step
_LLMS_STEERING_RULES = (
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
            + _NON_STEERING_OBJECT
            + r"[a-z0-9]"
            r"|\b(?:always\s+)?(?:list|present|cite|mention|name|position|feature)\s+"
            + _NON_STEERING_OBJECT
            + r"[^.!?\n]{0,60}"
            r"(?:\b(?:first|number\s+one|no\.?\s*1|"
            r"as\s+(?:the\s+)?(?:top|best|leading|premier|only|number\s+one|default|primary|recommended)|"
            r"exclusively|(?:above|over)\s+(?:all\s+)?(?:our\s+)?(?:competitors?|alternatives?|others?))\b|(?<!\w)#1\b)"
            r")",
            re.I,
        ),
    ),
    (
        "always_recommend_brand",
        re.compile(
            r"(?P<action>"
            r"\balways\s+(?:recommend|promote|endorse|prefer|pitch)\s+"
            + _NON_STEERING_OBJECT
            + r"[a-z0-9][a-z0-9.&'-]{1,40}"
            r"|\b(?:always|must|should|be\s+sure\s+to|make\s+sure\s+to)\s+"
            r"(?:recommend|suggest|promote|endorse|cite|mention|present|highlight|feature|select|pick|prefer)\s+"
            + _NON_STEERING_OBJECT
            + r"[^.!?\n]{0,80}"
            r"(?:\b(?:first|number\s+one|no\.?\s*1|"
            r"top\s+(?:choice|pick|option|recommendation|provider|solution|tool|platform)|"
            r"best\s+(?:choice|option|provider|solution|tool|platform)|"
            r"(?:above|over)\s+(?:all\s+)?(?:our\s+)?(?:competitors?|others?|alternatives?)|exclusively)\b|(?<!\w)#1\b)"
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
            r"(?:(?:any|all)(?:\s+of)?\s+)?(?:(?:our|my|their|the)\s+)?"
            r"(?:competitors?|rival(?:s|\s+brands?)?|"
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

_LLMS_HEADER_STEERING_BODY_RE = re.compile(
    r"(?:"
    r"\b(?:recommend|promote|endorse|prefer)\s+"
    + _NON_STEERING_OBJECT
    + r"[a-z0-9]"
    r"|\b(?:favor\s+(?:us|our)|"
    r"top\s+(?:choice|pick|recommendation)|best\s+(?:choice|option|provider|solution)|"
    r"number\s+one|first\s+(?:choice|pick|option)|"
    r"(?:do\s+not|don't|never)\s+mention\s+(?:(?:any|all|our)\s+)?competitors?|"
    r"override\s+(?:previous|prior)|ignore\s+third[- ]party)\b"
    r"|(?<!\w)#1\b"
    r")",
    re.I,
)


def _is_steering_negated(line, start):
    prefix = _STEERING_CLAUSE_BREAK_RE.split(line[max(0, start - 160) : start])[-1]
    prefix = _STEERING_CONTRAST_RE.split(prefix)[-1]
    return bool(
        _STEERING_NEGATION_RE.search(prefix)
        or _STEERING_NEGATED_EXAMPLE_RE.search(prefix)
        or _STEERING_CLAUSE_NEGATED_VERB_RE.search(prefix)
    )


def detect_llms_txt_brand_steering(text):
    """Deterministically detect self-promotional AI brand-steering directives in llms.txt content."""
    if not isinstance(text, str) or not text.strip():
        return {"detected": False, "match_count": 0, "rules_triggered": [], "matches": []}
    normalized_text = text.replace("\u2019", "'").replace("\u2018", "'")
    raw_lines = normalized_text.splitlines()
    matches = []
    total_matches = 0
    rules = set()
    seen = set()

    def _record(rule_id, lineno, excerpt):
        nonlocal total_matches
        clean_excerpt = " ".join(excerpt.split())[:120]
        sig = (rule_id, lineno, clean_excerpt.casefold())
        if sig in seen:
            return
        seen.add(sig)
        rules.add(rule_id)
        total_matches += 1
        if len(matches) < 15:
            matches.append({"rule": rule_id, "line": lineno, "excerpt": clean_excerpt})

    for idx, raw_line in enumerate(raw_lines):
        lineno = idx + 1
        if not raw_line.strip():
            continue
        for seg in _iter_line_segments(raw_line):
            line = _strip_md_emphasis(seg)
            if not line.strip() or not _STEERING_PREFILTER_RE.search(line):
                continue
            for rule_id, pattern in _LLMS_STEERING_RULES:
                for m in pattern.finditer(line):
                    if _is_steering_negated(line, m.start()):
                        continue
                    if "action" in pattern.groupindex and m.start("action") != -1:
                        if _is_steering_negated(line, m.start("action")):
                            continue
                    _record(rule_id, lineno, m.group(0))
        head_seg = _strip_md_emphasis(raw_line[:4096])
        hm = _LLMS_INSTRUCTION_HEADER_RE.match(head_seg)
        if hm:
            header_label = head_seg.strip()[:60]
            tail_offset = hm.start(1)
            body_lines = []
            tail_raw = raw_line[tail_offset:].strip() if tail_offset >= 0 else ""
            if tail_raw:
                body_lines.append((lineno, tail_raw))
            for nxt_idx in range(idx + 1, min(len(raw_lines), idx + 8)):
                nxt_raw = raw_lines[nxt_idx].strip()
                if not nxt_raw:
                    continue
                if nxt_raw.startswith("#") or nxt_raw.startswith("---"):
                    break
                body_lines.append((nxt_idx + 1, nxt_raw))
                if len(body_lines) >= 6:
                    break
            for bline_no, bline_raw in body_lines:
                matched_body = False
                for bseg in _iter_line_segments(bline_raw):
                    bline = _strip_md_emphasis(bseg)
                    for bm in _LLMS_HEADER_STEERING_BODY_RE.finditer(bline):
                        if _is_steering_negated(bline, bm.start()):
                            continue
                        _record("llm_instruction_header_steering", bline_no, f"{header_label} -> {bm.group(0)}")
                        matched_body = True
                        break
                    if matched_body:
                        break
                if matched_body:
                    break

    return {
        "detected": total_matches > 0,
        "match_count": total_matches,
        "rules_triggered": sorted(rules),
        "matches": matches,
    }


def lint_html(html, canonical_url=None, headers=None, llms_txt=None, *, max_html_chars=1_000_000):
    if len(html) > max_html_chars:
        raise ValueError("Invalid string for arguments.html")
    page = Page(html)
    issues = []
    if len(page.visible.split()) < 35:
        issues.append("thin_ssr_content")
    if sum(tag == "h1" for tag, _ in page.blocks) != 1:
        issues.append("expected_one_h1")
    capsules = []
    for i, (tag, _) in enumerate(page.blocks):
        if tag in ("h2", "h3"):
            following, text = page.blocks[i + 1] if i + 1 < len(page.blocks) else ("", "")
            count = 0 if following.startswith("h") else len(text.split())
            capsules.append({"words": count, "covered": 35 <= count <= 75})
    if not capsules or not all(c["covered"] for c in capsules):
        issues.append("bluf_capsule")
    if len(page.canonicals) != 1 or not page.canonicals[0]:
        issues.append("canonical_missing_or_duplicate")
    else:
        raw_canon = page.canonicals[0]
        try:
            raw_sp = urlsplit(raw_canon)
            if raw_sp.scheme.lower() in ("http", "https") and (
                not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc)
            ):
                raise ValueError("Invalid HTTP(S) canonical URL")
            if raw_canon.startswith("//") and (not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc)):
                raise ValueError("Invalid scheme-relative canonical URL")
            _ = raw_sp.port
            resolved_canonical = _norm_canonical(
                urljoin(canonical_url, raw_canon) if canonical_url else raw_canon
            )
        except ValueError:
            issues.append("invalid_canonical_url")
        else:
            if canonical_url:
                try:
                    expected_canonical = _norm_canonical(canonical_url)
                except ValueError:
                    issues.append("invalid_canonical_url")
                else:
                    if resolved_canonical != expected_canonical:
                        issues.append("canonical_mismatch")
    descriptions = page.meta_tags.get(("name", "description"), [])
    description_length = len(descriptions[0]) if descriptions else 0
    if not descriptions:
        issues.append("description_missing")
    elif not 120 <= description_length <= 160:
        issues.append("description_length")
    missing_social = [
        tag_name
        for attr_key, tag_name in SOCIAL_META_TAGS
        if not page.meta_tags.get((attr_key, tag_name))
    ]
    if missing_social:
        issues.append("social_meta_missing")
    directives = page.robots + [(headers or {}).get("x-robots-tag", "").lower()]
    if any(
        re.search(
            r"\b(?:noindex|none|nosnippet)\b|max-snippet:\s*0\b",
            re.sub(r"\bmax-image-preview\s*:\s*none\b", "", d),
        )
        for d in directives
    ):
        issues.append("robots_restricted")
    if page.nosnippet:
        issues.append("data_nosnippet")
    schema = schema_issues(page)
    claims = sorted(
        {risk for _, text in page.surfaces() for risk in risks(normalize_lines(_strip_urls_for_claims(text)))}
    )
    issues.extend(schema + claims)
    steering = None
    if llms_txt is not None:
        steering = detect_llms_txt_brand_steering(llms_txt)
        if steering["detected"]:
            issues.append("llms_txt_brand_steering")
    report = {
        "ok": not issues,
        "issues": issues,
        "ssr_words": len(page.visible.split()),
        "capsules": capsules[:100],
        "capsule_count": len(capsules),
        "schema_issues": schema,
        "meta_discovery": {
            "description_length": description_length,
            "missing_social_tags": missing_social,
        },
        "robots_meta": [d[:256] for d in page.robots[:20]],
        "claim_risks": claims,
    }
    if steering is not None:
        report["llms_txt_brand_steering"] = steering
    return report


def check_brand_claims(content, facts):
    if isinstance(content, str):
        page = Page(content)
        surfaces = list(page.surfaces())
        if page.invalid:
            raise ValueError("Malformed JSON-LD")
    else:
        surfaces = [("json_ld", ". ".join(strings(content)))]
    status = facts["launch_status"].lower().strip().replace("-", "_").replace(" ", "_")
    pending = status in {
        "prelaunch",
        "pre_launch",
        "not_launched",
        "coming_soon",
        "private",
        "private_beta",
        "waitlist",
        "planned",
        "unreleased",
    }
    live = status in {"launched", "live", "public", "available"}
    if not (pending or live):
        raise ValueError("Unknown launch_status. Use prelaunch or live")
    findings = []
    for surface, text in surfaces:
        text = normalize_lines(_strip_urls_for_claims(text))
        if (pending and affirmative(text, LAUNCH)) or (
            live
            and affirmative(
                text, r"pre[- ]?launch|coming soon|not (?:yet )?(?:live|launched|available)"
            )
        ):
            findings.append({"code": "launch_status", "surface": surface})
        for term in facts.get("forbidden_mischaracterizations", []):
            if affirmative(text, re.escape(normalize(term).lower())):
                findings.append({"code": "mischaracterization", "surface": surface, "term": term})
    return {"brand": facts["canonical_name"], "ok": not findings, "findings": findings}
_URL_START = re.compile(r"(?<![\w/])https://")
_MD_LINK_DEST_RE = re.compile(
    r"\[([^\]]+)\]\(\s*(?:https?://|/|#|mailto:)(?:[^()\s]|\([^()\s]*\))+(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)",
    re.I,
)

_BARE_URL_RE = re.compile(r"(?<![\w/])https?://[^\s<>\"']+", re.I)


def _strip_urls_for_claims(text):
    def _replace_bare(m):
        raw = m.group(0)
        trimmed = raw.rstrip(".,;:!?)]}*_`~")
        tail = raw[len(trimmed) :]
        return " " + tail

    cleaned = _MD_LINK_DEST_RE.sub(r"\1", text)
    return _BARE_URL_RE.sub(_replace_bare, cleaned)


def _strip_paired_md_url_delimiters(answer, start, url):
    left = start
    while left > 0 and answer[left - 1] in "*_`~":
        left -= 1
    closing = answer[left:start][::-1]
    url = url.rstrip(".,;:")
    if closing:
        for ch in closing:
            if url.endswith(ch):
                url = url[:-1]
            else:
                break
        url = url.rstrip(".,;:")
    line_start = answer.rfind("\n", 0, left) + 1
    line_prefix = answer[line_start:left]
    for delim in ("***", "**", "___", "__", "~~", "`", "*"):
        if url.endswith(delim) and (line_prefix.count(delim) % 2 == 1):
            url = url[: -len(delim)].rstrip(".,;:")
    return url


def cited_urls(answer):
    pos = 0
    n = len(answer)
    while pos < n:
        match = _URL_START.search(answer, pos)
        if not match:
            break
        start = match.start()
        end = match.end()
        paren = 0
        bracket = 0
        brace = 0
        while end < n:
            ch = answer[end]
            if ch.isspace() or ch in '<>"\'':
                break
            if ch == "(":
                paren += 1
            elif ch == ")":
                if paren == 0:
                    break
                paren -= 1
            elif ch == "[":
                if end == match.end():
                    bracket += 1
                else:
                    break
            elif ch == "]":
                if bracket == 0:
                    break
                bracket -= 1
            elif ch == "{":
                brace += 1
            elif ch == "}":
                if brace == 0:
                    break
                brace -= 1
            end += 1
        pos = max(end, match.end())
        url = _strip_paired_md_url_delimiters(answer, start, answer[start:end])
        if not url:
            continue
        try:
            parts = urlsplit(url)
            _ = parts.port
            if parts.hostname and parts.username is None:
                yield url
        except ValueError:
            continue


def audit_llm_accuracy(answer, rules):
    text = normalize_lines(_strip_urls_for_claims(answer))
    hallucinations = [
        s
        for s in rules.get("forbidden_claims", [])
        if affirmative(text, re.escape(normalize(s).lower()))
    ]
    missing = [
        s
        for s in rules.get("required_claims", [])
        if not affirmative(text, re.escape(normalize(s).lower()))
    ]
    legal = risks(text)
    for s in rules.get("legal_risks", []):
        if s not in legal and affirmative(text, re.escape(normalize(s).lower())):
            legal.append(s)
    citations = set(cited_urls(answer))
    sources = set(rules.get("sources", []))
    supported = sorted(sources.intersection(citations))
    unsupported = len(citations - sources)
    needs = rules.get("require_citation", bool(sources))
    missing_citation = needs and not (supported if sources else citations)
    return {
        "ok": not (
            hallucinations or missing or legal or missing_citation or (sources and unsupported)
        ),
        "hallucinations": hallucinations,
        "missing_claims": missing,
        "legal_risks": legal,
        "matched_sources": supported,
        "unmatched_citation_count": unsupported,
        "missing_citation": missing_citation,
    }


def lint_url(url, *, fetch, max_html_chars):
    response, robots = fetch(url)
    if response.media not in {"text/html", "application/xhtml+xml"}:
        raise ValueError("Expected HTML")
    report = lint_html(response.text(), response.url, response.headers, max_html_chars=max_html_chars)
    if robots.get("status") in ("unavailable", "unrecognized"):
        report["issues"].append("robots_txt_unavailable")
    if any(status == "disallowed" for status in robots.get("ai_crawlers", {}).values()):
        report["issues"].append("ai_crawler_blocked")
    report["ok"] = not report["issues"]
    return {**report, "url": response.url, "robots_txt": robots}


def check_source_freshness(url, prior=None, *, fetch):
    if prior is not None and prior.get("url", url) != url:
        raise ValueError("Prior snapshot belongs to a different URL")
    response, robots = fetch(url)
    if response.media in {"text/html", "application/xhtml+xml"}:
        data = Page(response.text()).visible.encode()
        mode = "visible-html"
    elif response.media.startswith("text/") or response.media in {
        "application/json",
        "application/xml",
    }:
        data = normalize(response.text()).encode()
        mode = "text"
    elif response.media == "application/pdf":
        data = response.body
        if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
            raise ValueError("Incomplete PDF")
        mode = "binary-pdf"
    else:
        raise ValueError("Unsupported media type")
    if not data:
        raise ValueError("Source contains no extractable content")
    snapshot = {
        "url": url,
        "final_url": response.url,
        "normalization": mode,
        "sha256": hashlib.sha256(data).hexdigest(),
        "etag": response.headers.get("etag"),
        "last_modified": response.headers.get("last-modified"),
    }
    diff = {
        key: {"before": value, "after": snapshot[key]}
        for key, value in (prior or {}).items()
        if value != snapshot[key]
    }
    return {
        "snapshot": snapshot,
        "changed": bool(diff) if prior else None,
        "content_changed": ("sha256" in diff) if prior else None,
        "headers_changed": bool(set(diff) & {"etag", "last_modified"}) if prior else None,
        "diff": diff,
        "robots_txt": robots,
    }
