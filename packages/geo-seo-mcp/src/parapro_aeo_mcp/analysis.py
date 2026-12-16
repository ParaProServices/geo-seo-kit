"""Offline page and claim analysis. All supplied rules are literal strings."""

import json
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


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
                name = a.get("name", a.get("property", "")).lower()
                if name == "robots" or name.endswith("bot"):
                    self.robots.append(a.get("content", "").lower())
                if name in ("description", "og:title", "og:description"):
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
            self.stack.append((tag, hidden, a.get("type", "").lower().split(";")[0]))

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
                    self.jsonld.append(json.loads(data, parse_constant=reject_constant))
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
                isinstance(c, str) and c.rstrip("/") in ("https://schema.org", "http://schema.org")
                for c in many(root.get("@context"))
            ):
                issues.add("schema_context")
            nodes = root.get("@graph", [root])
            if not isinstance(nodes, list) or not nodes:
                issues.add("invalid_graph")
                continue
            for node in nodes:
                types = many(node.get("@type")) if isinstance(node, dict) else []
                if not types or not all(isinstance(t, str) and t.strip() for t in types):
                    issues.add("schema_type")
                    continue
                if "Article" in types and not node.get("headline"):
                    issues.add("article_headline")
                if "FAQPage" in types:
                    questions = many(node.get("mainEntity"))
                    if not questions:
                        issues.add("faq_question")
                    for q in questions:
                        if (
                            not isinstance(q, dict)
                            or q.get("@type") != "Question"
                            or not q.get("name")
                        ):
                            issues.add("faq_question")
                            continue
                        answer = q.get("acceptedAnswer")
                        if (
                            not isinstance(answer, dict)
                            or answer.get("@type") != "Answer"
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


def lint_html(html, canonical_url=None, headers=None):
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
    claims = sorted({risk for _, text in page.surfaces() for risk in risks(normalize_lines(text))})
    issues.extend(schema + claims)
    return {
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
        text = normalize_lines(text)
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
        url = answer[start:end].rstrip(".,;:")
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
    text = normalize_lines(answer)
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
