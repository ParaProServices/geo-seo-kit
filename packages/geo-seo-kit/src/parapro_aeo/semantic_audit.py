"""Zero-dependency semantic clustering, cannibalization, internal-link gap, and passage fan-out audit."""

from __future__ import annotations

from collections import Counter, defaultdict
import heapq
from html import escape as html_escape
from html.parser import HTMLParser
import json
import math
from operator import itemgetter, mul
from pathlib import Path
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from .common import distinct, md, pretty, publish, read_json, require

MAX_PAGES = 2000
MAX_PAGE_CHARS = 250_000
MAX_VECTOR_DIMS = 4096
MAX_HTML_NESTING = 200
MAX_PCA_LEXICAL_DIMS = 256
MAX_UNCLOSED_OPENERS = 64
MAX_ATTR_QUOTE_LEN = 16_384
MAX_REPORTED_PAIRS = 200
_EXACT_PAIRWISE_LIMIT = 150
_EXACT_SPARSE_POSTING_OPS_BUDGET = 15_000_000
_EXACT_DENSE_OPS_BUDGET = 85_000_000
_EXACT_BAYARDO_SCAN_BUDGET = 6_000_000
_EXACT_BAYARDO_SCORE_BUDGET = 80_000_000
_INDEX_TOP_K_TERMS = 48
_MAX_POSTING_LEN = 64
_MAX_CANDIDATES_PER_DOC = 24
_MAX_CANDIDATE_PAIRS = 4_000
_DENSE_INDEX_TOP_DIMS = 20

if hasattr(math, "sumprod"):
    _dot_seq = math.sumprod
else:

    def _dot_seq(v1, v2):
        return sum(map(mul, v1, v2))

DEFAULT_CANNIBAL_THRESHOLD = 0.85
DEFAULT_LINK_GAP_THRESHOLD = 0.65
DEFAULT_FANOUT_THRESHOLD = 0.25
DEFAULT_OUTLIER_THRESHOLD = 0.08
DEFAULT_DENSE_OUTLIER_THRESHOLD = 0.15

DISPOSITIONS = (
    "KEEP",
    "MERGE_CANDIDATE",
    "ADD_INTERNAL_LINKS",
    "EXPAND_FANOUT",
    "REWRITE_PASSAGE",
    "ISOLATED_OUTLIER",
)

_STOPWORDS = frozenset(
    """
    a about above after again against all am an and any are aren't as at be because been
    before being below between both but by can can't cannot could couldn't did didn't do does
    doesn't doing don't down during each few for from further had hadn't has hasn't have
    haven't having he he'd he'll he's her here here's hers herself him himself his how how's
    i i'd i'll i'm i've if in into is isn't it it's its itself let's me more most mustn't my
    myself no nor not of off on once only or other ought our ours ourselves out over own same
    shan't she she'd she'll she's should shouldn't so some such than that that's the their
    theirs them themselves then there there's these they they'd they'll they're they've this
    those through to too under until up very was wasn't we we'd we'll we're we've were
    weren't what what's when when's where where's which while who who's whom why why's will
    with won't would wouldn't you you'd you'll you're you've your yours yourself yourselves
    """.split()
)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:['-][a-z0-9]+)?")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(\[])")
_BARE_PRONOUN_PREFIXES = ("It ", "This ", "They ", "That ", "These ", "Those ")
_BARE_PRONOUN_RE = re.compile(r"^(It|This|They|That|These|Those)(?:\s|'s\b)")
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_RAW_TEXT_OPEN_PREFIXES = ("script", "style", "template")
_RAW_TEXT_CLOSE_RES = {
    "script": re.compile(r"</script\s*>", re.IGNORECASE),
    "style": re.compile(r"</style\s*>", re.IGNORECASE),
    "template": re.compile(r"</template\s*>", re.IGNORECASE),
}
_TAG_DELIMS = frozenset(" \t\r\n\f/>")

_VOID_TAGS = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)
_SKIP_TAGS = frozenset("head script style template noscript svg canvas iframe nav footer aside".split())
_BLOCK_TAGS = frozenset(
    "p div section article li dt dd blockquote pre summary details main header ul ol dl table tr td th figure figcaption".split()
)
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})


def _validate_finite_float(val: Any, label: str, *, lo: float | None = None, hi: float | None = None) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        num = float(val)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(num):
        raise ValueError(f"{label} must be finite")
    if lo is not None and num < lo:
        raise ValueError(f"{label} must be >= {lo}, got {num}")
    if hi is not None and num > hi:
        raise ValueError(f"{label} must be <= {hi}, got {num}")
    return num


def _normalize_url(raw: str, base_url: str = "") -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if base_url and "://" not in text and not text.startswith(("mailto:", "tel:", "javascript:", "#")):
        try:
            text = urljoin(base_url, text)
        except ValueError:
            pass
    try:
        sp = urlsplit(text)
    except ValueError:
        return text
    scheme = sp.scheme.lower()
    if scheme in ("http", "https") and sp.hostname:
        host = sp.hostname.lower()
        try:
            port = sp.port
        except ValueError:
            port = None
        if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            host_port = f"{host}:{port}"
        else:
            host_port = host
        path = sp.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        query = f"?{sp.query}" if sp.query else ""
        return f"{scheme}://{host_port}{path}{query}"
    if text.startswith("/"):
        no_frag = text.split("#", 1)[0]
        path, sep, query = no_frag.partition("?")
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return f"{path}?{query}" if sep else (path or "/")
    return text.split("#", 1)[0]


def _find_tag_end(html: str, lt: int, n: int) -> int:
    """Find the unquoted closing '>' for a tag starting at lt, or -1 if unclosed/malformed."""
    nxt = lt + 1
    if nxt >= n:
        return -1
    first = html[nxt]
    # Only HTML start tags (<tagname ...>) can carry quoted attributes.
    if not (first.isascii() and first.isalpha()):
        gt = html.find(">", nxt)
        if gt == -1 or html.find("<", nxt, gt) != -1:
            return -1
        return gt

    p = nxt
    while p < n:
        gt = html.find(">", p)
        if gt == -1:
            return -1
        dq = html.find('"', p, gt)
        sq = html.find("'", p, gt)
        if dq == -1 and sq == -1:
            if html.find("<", p, gt) != -1:
                return -1
            return gt
        if dq != -1 and (sq == -1 or dq < sq):
            q_pos, q_ch = dq, '"'
        else:
            q_pos, q_ch = sq, "'"
        if html.find("<", p, q_pos) != -1:
            return -1
        q_end = html.find(q_ch, q_pos + 1, min(n, q_pos + 1 + MAX_ATTR_QUOTE_LEN))
        if q_end == -1:
            return -1
        p = q_end + 1
    return -1


def prescreen_html_markup(html: str, *, max_chars: int = MAX_PAGE_CHARS) -> None:
    """Strict O(N) linear prescreen rejecting pathological unclosed HTML markup before HTMLParser.feed().

    Skips the body of closed <script>...</script>, <style>...</style>, and <template>...</template>
    elements so legitimate inlined JS/CSS/template payloads containing '<' operators pass cleanly,
    while still guarding unclosed raw-text elements and all malformed markup outside them.
    """
    require(isinstance(html, str), "HTML content must be a string")
    require(len(html) <= max_chars, f"HTML content exceeds {max_chars} character limit")
    require("\x00" not in html, "HTML content contains NUL bytes")

    n = len(html)
    unclosed_lt = 0
    unclosed_comment = 0
    unclosed_cdata = 0
    unclosed_marked = 0
    no_comment_close = False
    no_cdata_close = False
    no_marked_close = False
    no_gt = False
    no_raw_close: set[str] = set()

    pos = 0
    while pos < n:
        lt = html.find("<", pos)
        if lt == -1:
            break
        rem = n - lt

        # 1. HTML comments: <!-- ... -->
        if rem >= 4 and html[lt + 1] == "!" and html[lt + 2] == "-" and html[lt + 3] == "-":
            if not no_comment_close:
                end_c = html.find("-->", lt + 4)
                if end_c != -1:
                    pos = end_c + 3
                    continue
                no_comment_close = True
            unclosed_comment += 1
            if unclosed_comment > MAX_UNCLOSED_OPENERS:
                raise ValueError("Malformed HTML: excessive unclosed HTML comments")
            pos = lt + 4
            continue

        # 2. CDATA (<![CDATA[...]]>) and marked sections (<![...]>)
        if rem >= 3 and html[lt + 1] == "!" and html[lt + 2] == "[":
            if rem >= 9 and html[lt + 3 : lt + 9].lower() == "cdata[":
                if not no_cdata_close:
                    end_cd = html.find("]]>", lt + 9)
                    if end_cd != -1:
                        pos = end_cd + 3
                        continue
                    no_cdata_close = True
                unclosed_cdata += 1
                if unclosed_cdata > MAX_UNCLOSED_OPENERS:
                    raise ValueError("Malformed HTML: excessive unclosed CDATA sections")
                pos = lt + 9
                continue
            if not no_marked_close:
                end_m = html.find("]>", lt + 3)
                if end_m != -1:
                    pos = end_m + 2
                    continue
                no_marked_close = True
            unclosed_marked += 1
            if unclosed_marked > MAX_UNCLOSED_OPENERS:
                raise ValueError("Malformed HTML: excessive unclosed marked sections")
            pos = lt + 3
            continue

        # 3. Detect opening <script>, <style>, <template> tags at markup level
        raw_tag: str | None = None
        if rem >= 7:
            c1 = html[lt + 1]
            if c1 in "sStT":
                head = html[lt + 1 : lt + 10].lower()
                for candidate in _RAW_TEXT_OPEN_PREFIXES:
                    clen = len(candidate)
                    if head.startswith(candidate):
                        after_idx = lt + 1 + clen
                        if after_idx < n and html[after_idx] in _TAG_DELIMS:
                            raw_tag = candidate
                        break

        if no_gt:
            tag_end = -1
        else:
            tag_end = _find_tag_end(html, lt, n)
            if tag_end == -1 and html.find(">", lt + 1) == -1:
                no_gt = True

        if tag_end == -1:
            unclosed_lt += 1
            if unclosed_lt > MAX_UNCLOSED_OPENERS:
                raise ValueError("Malformed HTML: excessive unclosed '<' markup tokens")
            pos = lt + 1
            continue

        # Skip body of closed <script>...</script>, <style>...</style>, <template>...</template>
        if raw_tag is not None and html[tag_end - 1] != "/" and raw_tag not in no_raw_close:
            close_m = _RAW_TEXT_CLOSE_RES[raw_tag].search(html, tag_end + 1)
            if close_m is not None:
                pos = close_m.end()
                continue
            no_raw_close.add(raw_tag)

        pos = tag_end + 1


class _StructuredHTMLSplitter(HTMLParser):
    """Extract links, primary H1, and H2/H3/paragraph-boundary-safe passages from HTML."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.stack: list[tuple[str, bool]] = []
        self.skip_depth = 0
        self.current_heading = ""
        self.current_heading_level = 0
        self.in_heading: str | None = None
        self.heading_buf: list[str] = []
        self.block_buf: list[str] = []
        self.h1_text = ""
        self.links: list[str] = []
        self.passages: list[dict[str, Any]] = []
        self._section_first_para_seen: dict[tuple[int, str], bool] = {}

    def _flush_block(self) -> None:
        text = " ".join("".join(self.block_buf).split())
        self.block_buf.clear()
        if not text:
            return
        sec_key = (self.current_heading_level, self.current_heading)
        is_first = not self._section_first_para_seen.get(sec_key, False)
        self._section_first_para_seen[sec_key] = True
        self.passages.append(
            {
                "heading": self.current_heading,
                "heading_level": self.current_heading_level,
                "text": text,
                "word_count": len(text.split()),
                "first_sentence": _first_sentence(text),
                "is_section_opening": is_first,
            }
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "base" and attr_map.get("href"):
            self.base_url = urljoin(self.base_url, attr_map["href"].strip())

        pushed_skip = t in _SKIP_TAGS or "hidden" in attr_map
        if t not in _VOID_TAGS:
            if len(self.stack) >= MAX_HTML_NESTING:
                raise ValueError(f"HTML nesting exceeds {MAX_HTML_NESTING} elements")
            self.stack.append((t, pushed_skip))
            if pushed_skip:
                self.skip_depth += 1

        if pushed_skip or self.skip_depth > 0:
            return

        if t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "mailto:", "tel:", "javascript:")):
                self.links.append(_normalize_url(href, self.base_url))

        if t in _HEADING_TAGS:
            self._flush_block()
            self.in_heading = t
            self.heading_buf.clear()
        elif t in _BLOCK_TAGS:
            self._flush_block()
        elif t == "br":
            if self.in_heading is not None:
                self.heading_buf.append(" ")
            else:
                self.block_buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        # Pop matching tag from stack and decrement skip_depth for any hidden/skip entry removed
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == t:
                removed = self.stack[idx:]
                del self.stack[idx:]
                for _rem_tag, was_skip in removed:
                    if was_skip and self.skip_depth > 0:
                        self.skip_depth -= 1
                break

        if self.skip_depth > 0:
            return

        if self.in_heading == t:
            heading_text = " ".join("".join(self.heading_buf).split())
            self.heading_buf.clear()
            self.in_heading = None
            level = int(t[1]) if len(t) == 2 and t[1].isdigit() else 0
            if level == 1 and heading_text and not self.h1_text:
                self.h1_text = heading_text
            if level in (1, 2, 3) and heading_text:
                self.current_heading = heading_text
                self.current_heading_level = level
        elif t in _BLOCK_TAGS:
            self._flush_block()

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        if self.in_heading is not None:
            self.heading_buf.append(data)
        else:
            self.block_buf.append(data)

    def finish(self) -> None:
        self._flush_block()


def _first_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    parts = _SENTENCE_SPLIT_RE.split(cleaned, maxsplit=1)
    return parts[0].strip()


def split_passages_from_text(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Split plain/Markdown text strictly at H1/H2/H3 heading and paragraph boundaries."""
    require(isinstance(text, str), "Page text must be a string")
    require(len(text) <= MAX_PAGE_CHARS, f"Page text exceeds {MAX_PAGE_CHARS} character limit")

    passages: list[dict[str, Any]] = []
    h1_text = ""
    current_heading = ""
    current_level = 0
    section_first_seen: dict[tuple[int, str], bool] = {}
    para_lines: list[str] = []

    def _flush() -> None:
        if not para_lines:
            return
        joined = " ".join(" ".join(para_lines).split())
        para_lines.clear()
        if not joined:
            return
        sec_key = (current_level, current_heading)
        is_first = not section_first_seen.get(sec_key, False)
        section_first_seen[sec_key] = True
        passages.append(
            {
                "heading": current_heading,
                "heading_level": current_level,
                "text": joined,
                "word_count": len(joined.split()),
                "first_sentence": _first_sentence(joined),
                "is_section_opening": is_first,
            }
        )

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            _flush()
            continue
        hm = _MD_HEADING_RE.match(line)
        if hm:
            _flush()
            level = len(hm.group(1))
            heading = " ".join(hm.group(2).split())
            if level == 1 and heading and not h1_text:
                h1_text = heading
            current_heading = heading
            current_level = level
            continue
        para_lines.append(line)
    _flush()
    return h1_text, passages


def extract_page_passages_and_links(page: dict[str, Any], norm_url: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Extract H1, boundary-safe passages, and HTML links from a page entry."""
    html_raw = page.get("html")
    text_raw = page.get("text")
    extracted_links: list[str] = []
    h1_text = ""
    passages: list[dict[str, Any]] = []

    if html_raw is not None:
        require(isinstance(html_raw, str), f"Page {norm_url} html must be a string")
        prescreen_html_markup(html_raw)
        splitter = _StructuredHTMLSplitter(norm_url)
        try:
            splitter.feed(html_raw)
            splitter.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError(f"Malformed HTML on {norm_url}: {exc}") from exc
        splitter.finish()
        h1_text = splitter.h1_text
        passages = splitter.passages
        extracted_links = splitter.links

    if not passages and text_raw is not None:
        require(isinstance(text_raw, str), f"Page {norm_url} text must be a string")
        h1_t, text_passages = split_passages_from_text(text_raw)
        if not h1_text:
            h1_text = h1_t
        passages = text_passages
    elif text_raw is not None:
        require(isinstance(text_raw, str), f"Page {norm_url} text must be a string")
        require(len(text_raw) <= MAX_PAGE_CHARS, f"Page {norm_url} text exceeds {MAX_PAGE_CHARS} character limit")

    return h1_text, passages, extracted_links


def tokenize(text: str) -> list[str]:
    """Deterministic lowercase alphanumeric tokenizer with stopword filtering."""
    return [tok for tok in _TOKEN_RE.findall(str(text or "").lower()) if len(tok) > 1 and tok not in _STOPWORDS]


def _extract_primary_entity(title: str, h1: str, target_query: str) -> tuple[str, set[str]]:
    """Identify primary entity display string and significant entity tokens for anaphora detection."""
    seed = target_query.strip() or h1.strip() or title.strip()
    # Strip trailing site-brand separator (" | Site", " - Site", " — Site")
    core = re.split(r"\s+[|\u2014\u2013-]\s+", seed, maxsplit=1)[0].strip() if seed else ""
    entity_label = core or seed
    tokens = set(tokenize(entity_label))
    if not tokens and title:
        tokens = set(tokenize(title))
    return entity_label, tokens


def _check_passage_anaphora(
    url: str,
    passages: list[dict[str, Any]],
    entity_label: str,
    entity_tokens: set[str],
) -> list[dict[str, Any]]:
    """Flag H2 opening sentences starting with bare pronouns without naming the page's primary entity."""
    warnings: list[dict[str, Any]] = []
    for p in passages:
        if p.get("heading_level") != 2 or not p.get("is_section_opening"):
            continue
        opening = p.get("first_sentence") or ""
        if not opening:
            continue
        pm = _BARE_PRONOUN_RE.match(opening)
        if not pm:
            continue
        pronoun = pm.group(1)
        opening_tokens = set(tokenize(opening))
        # Entity is considered named if >= 50% (at least 1, or >=2 when entity has 3+ tokens) entity tokens appear
        # or if the full entity label appears case-insensitively in the opening sentence.
        has_entity_phrase = bool(entity_label) and entity_label.casefold() in opening.casefold()
        overlap = len(opening_tokens & entity_tokens)
        required_overlap = 1 if len(entity_tokens) <= 2 else 2
        if has_entity_phrase or (entity_tokens and overlap >= required_overlap):
            continue
        warnings.append(
            {
                "url": url,
                "heading": p.get("heading") or "",
                "pronoun": pronoun,
                "opening_sentence": opening[:240],
                "primary_entity": entity_label,
                "message": (
                    f"H2 section '{p.get('heading', '')}' opens with bare pronoun '{pronoun}' "
                    f"without naming primary entity '{entity_label}' (ghost-citation / anaphora risk)."
                ),
                "fix": (
                    f"Replace the opening bare pronoun '{pronoun}' with an explicit entity reference "
                    f"('{entity_label}') so the passage is self-contained when extracted standalone."
                ),
            }
        )
    return warnings


def _build_tfidf_and_bm25_corpus(docs_tokens: list[list[str]]) -> dict[str, Any]:
    """Build smooth TF-IDF unit vectors and BM25 statistics using stdlib only."""
    n = len(docs_tokens)
    df: Counter[str] = Counter()
    tfs: list[Counter[str]] = []
    doc_lens: list[int] = []
    for toks in docs_tokens:
        c = Counter(toks)
        tfs.append(c)
        doc_lens.append(len(toks))
        for term in c:
            df[term] += 1

    avgdl = (sum(doc_lens) / n) if n else 1.0
    if avgdl <= 0.0:
        avgdl = 1.0

    # Smooth strictly-positive IDF for both TF-IDF and Lucene-style BM25
    tfidf_idf: dict[str, float] = {}
    bm25_idf: dict[str, float] = {}
    for term, freq in df.items():
        tfidf_idf[term] = math.log((n + 1.0) / (freq + 1.0)) + 1.0
        bm25_idf[term] = math.log(1.0 + (n - freq + 0.5) / (freq + 0.5))

    tfidf_vecs: list[dict[str, float]] = []
    bm25_q_vecs: list[dict[str, float]] = []
    bm25_doc_vecs: list[dict[str, float]] = []
    bm25_self: list[float] = []
    k1 = 1.5
    b = 0.75
    for c, doc_len in zip(tfs, doc_lens):
        vec: dict[str, float] = {}
        q_vec: dict[str, float] = {}
        d_vec: dict[str, float] = {}
        norm_sq = 0.0
        self_score = 0.0
        denom_base = k1 * (1.0 - b + b * (doc_len / avgdl)) if doc_len > 0 else 1.0
        for term, cnt in c.items():
            q_w = 1.0 + math.log(cnt)
            w = q_w * tfidf_idf[term]
            vec[term] = w
            norm_sq += w * w
            if doc_len > 0:
                d_w = bm25_idf[term] * (cnt * (k1 + 1.0)) / (cnt + denom_base)
                q_vec[term] = q_w
                d_vec[term] = d_w
                self_score += q_w * d_w
        if norm_sq > 0.0:
            inv = 1.0 / math.sqrt(norm_sq)
            for term in vec:
                vec[term] *= inv
        tfidf_vecs.append(vec)
        bm25_q_vecs.append(q_vec)
        bm25_doc_vecs.append(d_vec)
        bm25_self.append(self_score)

    return {
        "n": n,
        "tfs": tfs,
        "doc_lens": doc_lens,
        "avgdl": avgdl,
        "tfidf_idf": tfidf_idf,
        "bm25_idf": bm25_idf,
        "tfidf_vecs": tfidf_vecs,
        "bm25_q_vecs": bm25_q_vecs,
        "bm25_doc_vecs": bm25_doc_vecs,
        "bm25_self": bm25_self,
    }


def _sparse_cosine(v1: dict[str, float], v2: dict[str, float]) -> float:
    if not v1 or not v2:
        return 0.0
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    dot = 0.0
    for term, w1 in v1.items():
        w2 = v2.get(term)
        if w2 is not None:
            dot += w1 * w2
    return max(0.0, min(1.0, dot))


def _bm25_raw_score(
    query_terms: Counter[str],
    doc_tf: Counter[str],
    doc_len: int,
    avgdl: float,
    bm25_idf: dict[str, float],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> float:
    if not query_terms or not doc_tf or doc_len <= 0:
        return 0.0
    score = 0.0
    denom_base = k1 * (1.0 - b + b * (doc_len / avgdl))
    if len(query_terms) <= len(doc_tf):
        for term, q_cnt in query_terms.items():
            tf = doc_tf.get(term, 0)
            if tf <= 0:
                continue
            idf = bm25_idf.get(term, 1.0)
            q_weight = 1.0 + math.log(q_cnt)
            score += q_weight * idf * (tf * (k1 + 1.0)) / (tf + denom_base)
    else:
        for term, tf in doc_tf.items():
            q_cnt = query_terms.get(term, 0)
            if q_cnt <= 0:
                continue
            idf = bm25_idf.get(term, 1.0)
            q_weight = 1.0 + math.log(q_cnt)
            score += q_weight * idf * (tf * (k1 + 1.0)) / (tf + denom_base)
    return score


def _symmetric_bm25_similarity(corpus: dict[str, Any], i: int, j: int) -> float:
    bm25_self = corpus.get("bm25_self")
    if bm25_self is not None:
        self_i = bm25_self[i]
        self_j = bm25_self[j]
        if self_i <= 0.0 or self_j <= 0.0:
            return 0.0
        q_i = corpus["bm25_q_vecs"][i]
        d_i = corpus["bm25_doc_vecs"][i]
        q_j = corpus["bm25_q_vecs"][j]
        d_j = corpus["bm25_doc_vecs"][j]
        raw_ij = 0.0
        raw_ji = 0.0
        if len(q_i) <= len(q_j):
            for term, qwi in q_i.items():
                dwj = d_j.get(term)
                if dwj is not None:
                    raw_ij += qwi * dwj
                    raw_ji += q_j[term] * d_i[term]
        else:
            for term, qwj in q_j.items():
                dwi = d_i.get(term)
                if dwi is not None:
                    raw_ji += qwj * dwi
                    raw_ij += q_i[term] * d_j[term]
        return max(0.0, min(1.0, 0.5 * (raw_ij / self_i + raw_ji / self_j)))

    tfs = corpus["tfs"]
    doc_lens = corpus["doc_lens"]
    avgdl = corpus["avgdl"]
    bm25_idf = corpus["bm25_idf"]
    if not tfs[i] or not tfs[j]:
        return 0.0
    self_i = _bm25_raw_score(tfs[i], tfs[i], doc_lens[i], avgdl, bm25_idf)
    self_j = _bm25_raw_score(tfs[j], tfs[j], doc_lens[j], avgdl, bm25_idf)
    if self_i <= 0.0 or self_j <= 0.0:
        return 0.0
    s_ij = _bm25_raw_score(tfs[i], tfs[j], doc_lens[j], avgdl, bm25_idf) / self_i
    s_ji = _bm25_raw_score(tfs[j], tfs[i], doc_lens[i], avgdl, bm25_idf) / self_j
    return max(0.0, min(1.0, 0.5 * (s_ij + s_ji)))


def _lexical_pair_similarity(corpus: dict[str, Any], i: int, j: int) -> tuple[float, float, float]:
    """Compute (tfidf_cosine, symmetric_bm25_similarity, blended_lexical_sim) using C-level sumprod over shared terms."""
    v1 = corpus["tfidf_vecs"][i]
    v2 = corpus["tfidf_vecs"][j]
    if not v1 or not v2:
        return 0.0, 0.0, 0.0
    common = v1.keys() & v2.keys()
    if not common:
        return 0.0, 0.0, 0.0

    dot = _dot_seq(map(v1.__getitem__, common), map(v2.__getitem__, common))
    tfidf_cos = max(0.0, min(1.0, dot))

    self_i = corpus["bm25_self"][i]
    self_j = corpus["bm25_self"][j]
    if self_i > 0.0 and self_j > 0.0:
        q_i = corpus["bm25_q_vecs"][i]
        d_i = corpus["bm25_doc_vecs"][i]
        q_j = corpus["bm25_q_vecs"][j]
        d_j = corpus["bm25_doc_vecs"][j]
        raw_ij = _dot_seq(map(q_i.__getitem__, common), map(d_j.__getitem__, common))
        raw_ji = _dot_seq(map(q_j.__getitem__, common), map(d_i.__getitem__, common))
        bm25_sim = max(0.0, min(1.0, 0.5 * (raw_ij / self_i + raw_ji / self_j)))
    else:
        bm25_sim = 0.0
    return tfidf_cos, bm25_sim, 0.5 * tfidf_cos + 0.5 * bm25_sim


def _dense_cosine(u: list[float], v: list[float]) -> float:
    return max(-1.0, min(1.0, _dot_seq(u, v)))


def _normalize_dense_vector(raw_vec: Any, label: str) -> list[float]:
    require(isinstance(raw_vec, list) and len(raw_vec) > 0, f"{label} must be a non-empty list of numbers")
    require(len(raw_vec) <= MAX_VECTOR_DIMS, f"{label} exceeds maximum dimension ({MAX_VECTOR_DIMS})")
    vec = [_validate_finite_float(x, f"{label}[{idx}]") for idx, x in enumerate(raw_vec)]
    scale = max(abs(x) for x in vec)
    if scale == 0.0:
        return [0.0] * len(vec)
    scaled = [x / scale for x in vec]
    norm = math.sqrt(sum(x * x for x in scaled))
    if norm <= 0.0 or not math.isfinite(norm):
        return [0.0] * len(vec)
    inv = 1.0 / norm
    return [x * inv for x in scaled]


def _load_and_validate_vectors(vectors: Any) -> dict[str, dict[str, list[float]]]:
    """Validate vectors mapping: model_name -> {normalized_url: unit_vector}."""
    if vectors is None:
        return {}
    require(isinstance(vectors, dict) and len(vectors) > 0, "vectors must be a non-empty object mapping model -> {url: [float]}")
    normalized_models: dict[str, dict[str, list[float]]] = {}
    for model_name, url_map in vectors.items():
        require(isinstance(model_name, str) and bool(model_name.strip()), "vector model name must be non-empty")
        require(isinstance(url_map, dict) and len(url_map) > 0, f"vectors[{model_name!r}] must map URL -> vector")
        clean_model = model_name.strip()
        expected_dim: int | None = None
        clean_map: dict[str, list[float]] = {}
        for raw_url, raw_vec in url_map.items():
            norm_u = _normalize_url(str(raw_url))
            require(bool(norm_u), f"vectors[{clean_model!r}] contains empty URL key")
            unit_v = _normalize_dense_vector(raw_vec, f"vectors[{clean_model!r}][{raw_url!r}]")
            if expected_dim is None:
                expected_dim = len(unit_v)
            else:
                require(
                    len(unit_v) == expected_dim,
                    f"vectors[{clean_model!r}] dimension mismatch for {raw_url!r}: expected {expected_dim}, got {len(unit_v)}",
                )
            clean_map[norm_u] = unit_v
        normalized_models[clean_model] = clean_map
    return normalized_models


def _parse_external_links(links_data: Any) -> dict[str, set[str]]:
    """Parse external links JSON ({source: [targets]} or [{source, target}] or {edges: [...]})."""
    graph: dict[str, set[str]] = defaultdict(set)
    if links_data is None:
        return graph
    if isinstance(links_data, dict):
        if "edges" in links_data and isinstance(links_data["edges"], list):
            links_data = links_data["edges"]
        else:
            for src, targets in links_data.items():
                raw_src = str(src).strip()
                norm_src = _normalize_url(raw_src)
                if not norm_src:
                    continue
                if isinstance(targets, list):
                    for tgt in targets:
                        norm_t = _normalize_url(str(tgt), raw_src)
                        if norm_t:
                            graph[norm_src].add(norm_t)
                elif isinstance(targets, str):
                    norm_t = _normalize_url(targets, raw_src)
                    if norm_t:
                        graph[norm_src].add(norm_t)
            return graph
    if isinstance(links_data, list):
        for idx, edge in enumerate(links_data):
            require(isinstance(edge, dict), f"links[{idx}] must be an object with source and target")
            src = edge.get("source") or edge.get("from")
            tgt = edge.get("target") or edge.get("to")
            if src and tgt:
                raw_src = str(src).strip()
                norm_src = _normalize_url(raw_src)
                norm_tgt = _normalize_url(str(tgt), raw_src)
                if norm_src and norm_tgt:
                    graph[norm_src].add(norm_tgt)
        return graph
    raise ValueError("links must be a dict of {source: [targets]} or a list of {source, target} objects")


def _parse_external_fanout(fanout_data: Any) -> tuple[list[str], dict[str, list[str]]]:
    """Parse external fan-out queries: list[str] (global), {url: [str]}, or {queries, by_url}."""
    global_queries: list[str] = []
    by_url: dict[str, list[str]] = defaultdict(list)
    if fanout_data is None:
        return global_queries, by_url
    if isinstance(fanout_data, list):
        for q in fanout_data:
            if isinstance(q, str) and q.strip():
                global_queries.append(q.strip())
            elif isinstance(q, dict):
                qtext = str(q.get("query") or "").strip()
                qurl = str(q.get("url") or "").strip()
                if qtext and qurl:
                    by_url[_normalize_url(qurl)].append(qtext)
                elif qtext:
                    global_queries.append(qtext)
        return global_queries, by_url
    if isinstance(fanout_data, dict):
        if "queries" in fanout_data and isinstance(fanout_data["queries"], list):
            for q in fanout_data["queries"]:
                if isinstance(q, str) and q.strip():
                    global_queries.append(q.strip())
        if "by_url" in fanout_data and isinstance(fanout_data["by_url"], dict):
            for u, qs in fanout_data["by_url"].items():
                norm_u = _normalize_url(str(u))
                if norm_u and isinstance(qs, list):
                    by_url[norm_u].extend(str(x).strip() for x in qs if isinstance(x, str) and x.strip())
        if "queries" not in fanout_data and "by_url" not in fanout_data:
            for u, qs in fanout_data.items():
                norm_u = _normalize_url(str(u))
                if norm_u and isinstance(qs, list):
                    by_url[norm_u].extend(str(x).strip() for x in qs if isinstance(x, str) and x.strip())
        return global_queries, by_url
    raise ValueError("fanout must be a list of queries or a mapping of {url: [queries]}")


def _power_iteration_pc(
    x_centered: list[list[float]],
    exclude_v: list[float] | None = None,
    max_iters: int = 40,
    tol: float = 1e-7,
) -> tuple[list[float], list[float], float]:
    """Deterministic power iteration on X^T X via implicit X_c @ (X_c^T @ v) products."""
    n = len(x_centered)
    if n == 0:
        return [], [], 0.0
    d = len(x_centered[0])
    if d == 0:
        return [], [0.0] * n, 0.0

    # Deterministic initialization: centered row with largest L2 norm (orthogonalized against exclude_v)
    best_row: list[float] | None = None
    best_norm_sq = -1.0
    for row in x_centered:
        if exclude_v is not None:
            proj = _dot_seq(row, exclude_v)
            rnorm_sq = _dot_seq(row, row) - proj * proj
            if rnorm_sq > best_norm_sq:
                best_norm_sq = rnorm_sq
                best_row = [a - proj * b for a, b in zip(row, exclude_v)]
        else:
            rnorm_sq = _dot_seq(row, row)
            if rnorm_sq > best_norm_sq:
                best_norm_sq = rnorm_sq
                best_row = list(row)

    best_norm = math.sqrt(max(0.0, best_norm_sq))
    if best_row is None or best_norm <= 1e-12:
        return [0.0] * d, [0.0] * n, 0.0

    v = [a / best_norm for a in best_row]
    x_cols = list(zip(*x_centered))
    u = [_dot_seq(row, v) for row in x_centered]
    prev_var = -1.0
    iters = min(max_iters, 20) if n > 500 else max_iters
    conv_tol = max(tol, 1e-6) if n > 500 else tol

    for _ in range(iters):
        # w = X_c^T @ u
        w = [_dot_seq(col, u) for col in x_cols]
        if exclude_v is not None:
            proj = _dot_seq(w, exclude_v)
            w = [wj - proj * evj for wj, evj in zip(w, exclude_v)]
        wnorm = math.sqrt(_dot_seq(w, w))
        if wnorm <= 1e-12:
            return [0.0] * d, [0.0] * n, 0.0
        inv_wnorm = 1.0 / wnorm
        v = [val * inv_wnorm for val in w]
        u = [_dot_seq(row, v) for row in x_centered]
        var = _dot_seq(u, u)
        if prev_var >= 0.0 and abs(var - prev_var) <= conv_tol * max(1.0, var):
            break
        prev_var = var

    # Deterministic sign convention: largest-magnitude component of v is positive
    max_idx = max(range(d), key=lambda idx: (abs(v[idx]), -idx))
    if v[max_idx] < 0.0:
        v = [-val for val in v]
        u = [-val for val in u]
    var = _dot_seq(u, u)
    return v, u, var


def compute_pca_2d(matrix: list[list[float]]) -> dict[str, Any]:
    """Pure-Python 2D PCA projection returning (x, y) per row and variance_explained_pct."""
    n = len(matrix)
    if n == 0:
        return {"coords": [], "pc1_variance_pct": 0.0, "pc2_variance_pct": 0.0, "variance_explained_pct": 0.0}
    d = len(matrix[0])
    if n == 1 or d == 0:
        return {
            "coords": [(0.0, 0.0) for _ in range(n)],
            "pc1_variance_pct": 0.0,
            "pc2_variance_pct": 0.0,
            "variance_explained_pct": 0.0,
        }

    means = [sum(col) / n for col in zip(*matrix)]
    x_centered = [[a - m for a, m in zip(row, means)] for row in matrix]
    total_var = sum(_dot_seq(row, row) for row in x_centered)
    if total_var <= 1e-12:
        return {
            "coords": [(0.0, 0.0) for _ in range(n)],
            "pc1_variance_pct": 0.0,
            "pc2_variance_pct": 0.0,
            "variance_explained_pct": 0.0,
        }

    v1, pc1_scores, var1 = _power_iteration_pc(x_centered)
    # Deflate matrix for PC2
    x_deflated = [
        [x_centered[i][j] - pc1_scores[i] * v1[j] for j in range(d)]
        for i in range(n)
    ]
    _, pc2_scores, var2 = _power_iteration_pc(x_deflated, exclude_v=v1)

    pc1_pct = round(min(100.0, 100.0 * var1 / total_var), 2)
    pc2_pct = round(min(100.0 - pc1_pct, 100.0 * var2 / total_var), 2)
    total_pct = round(min(100.0, pc1_pct + pc2_pct), 2)
    coords = [(round(pc1_scores[i], 4), round(pc2_scores[i], 4)) for i in range(n)]
    return {
        "coords": coords,
        "pc1_variance_pct": pc1_pct,
        "pc2_variance_pct": pc2_pct,
        "variance_explained_pct": total_pct,
    }


def _score_page_fanout(
    url: str,
    passages: list[dict[str, Any]],
    queries: list[str],
    site_idf: dict[str, float],
    fanout_threshold: float,
) -> dict[str, Any]:
    """Score fan-out queries against sentence/H2-boundary-safe passages of a single page."""
    clean_queries: list[str] = []
    seen_q: set[str] = set()
    for q in queries:
        qt = " ".join(str(q or "").split())
        if qt and qt.casefold() not in seen_q:
            seen_q.add(qt.casefold())
            clean_queries.append(qt)

    if not clean_queries:
        return {
            "url": url,
            "passage_count": len(passages),
            "query_count": 0,
            "covered_queries": [],
            "missing_queries": [],
            "coverage_pct": None,
        }

    # Build passage-level token representations
    p_tokens_list = [
        tokenize(f"{p.get('heading', '')} {p.get('text', '')}")
        for p in passages
    ]
    p_corpus = _build_tfidf_and_bm25_corpus(p_tokens_list) if passages else None

    covered: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []

    for query in clean_queries:
        q_toks = tokenize(query)
        q_tf = Counter(q_toks)
        if not q_tf or not passages or p_corpus is None:
            missing.append({"query": query, "best_score": 0.0, "best_heading": None})
            continue

        # Compute query TF-IDF unit vector using combined site + local IDF
        q_vec: dict[str, float] = {}
        q_norm_sq = 0.0
        q_idf_sum = 0.0
        for term, cnt in q_tf.items():
            idf = site_idf.get(term, p_corpus["tfidf_idf"].get(term, 1.5))
            q_idf_sum += idf
            w = (1.0 + math.log(cnt)) * idf
            q_vec[term] = w
            q_norm_sq += w * w
        if q_norm_sq > 0.0:
            inv = 1.0 / math.sqrt(q_norm_sq)
            for term in q_vec:
                q_vec[term] *= inv

        best_score = 0.0
        best_heading = ""
        for idx, p in enumerate(passages):
            p_tf = p_corpus["tfs"][idx]
            if not p_tf:
                continue
            # IDF-weighted query term recall (length-fair)
            matched_idf = sum(
                site_idf.get(term, p_corpus["tfidf_idf"].get(term, 1.5))
                for term in q_tf
                if term in p_tf
            )
            recall_score = (matched_idf / q_idf_sum) if q_idf_sum > 0.0 else 0.0
            # Passage TF-IDF cosine (precision-aware)
            cos_score = _sparse_cosine(q_vec, p_corpus["tfidf_vecs"][idx])
            blended = max(0.0, min(1.0, 0.65 * recall_score + 0.35 * cos_score))
            if blended > best_score:
                best_score = blended
                best_heading = p.get("heading") or ""

        if best_score >= fanout_threshold:
            covered.append(
                {
                    "query": query,
                    "best_score": round(best_score, 4),
                    "best_heading": best_heading or None,
                }
            )
        else:
            missing.append(
                {
                    "query": query,
                    "best_score": round(best_score, 4),
                    "best_heading": best_heading or None,
                }
            )

    cov_pct = round(100.0 * len(covered) / len(clean_queries), 1)
    return {
        "url": url,
        "passage_count": len(passages),
        "query_count": len(clean_queries),
        "covered_queries": covered,
        "missing_queries": missing,
        "coverage_pct": cov_pct,
    }


def _build_pca_feature_matrix(
    norm_urls: list[str],
    vector_models: dict[str, dict[str, list[float]]],
    tfidf_vecs: list[dict[str, float]],
) -> tuple[list[list[float]], str]:
    """Select dense embedding matrix when every page has vectors, else compact TF-IDF matrix."""
    n = len(norm_urls)
    if vector_models:
        covering_models = [
            m for m in sorted(vector_models) if all(u in vector_models[m] for u in norm_urls)
        ]
        if covering_models:
            # Concatenate all covering models' unit vectors (scaled by 1/sqrt(k)) for joint projection
            scale = 1.0 / math.sqrt(len(covering_models))
            mat = []
            for u in norm_urls:
                row: list[float] = []
                for m in covering_models:
                    row.extend(x * scale for x in vector_models[m][u])
                mat.append(row)
            return mat, "+".join(covering_models)

    # Compact TF-IDF matrix (top lexical terms by total squared weight)
    pca_dims = MAX_PCA_LEXICAL_DIMS if n <= 500 else 64
    term_energy: dict[str, float] = {}
    te_get = term_energy.get
    for vec in tfidf_vecs:
        for term, w in vec.items():
            term_energy[term] = te_get(term, 0.0) + w * w
    top_terms = [
        t
        for t, _ in heapq.nlargest(pca_dims, term_energy.items(), key=lambda kv: (kv[1], kv[0]))
    ]
    if not top_terms:
        return [[0.0] for _ in range(n)], "bm25_tfidf"
    mat = [[vec.get(term, 0.0) for term in top_terms] for vec in tfidf_vecs]
    return mat, "bm25_tfidf"


def _generate_candidate_pairs(
    n: int,
    norm_urls: list[str],
    corpus: dict[str, Any],
    vector_models: dict[str, dict[str, list[float]]],
    model_names: list[str],
    pair_min_th: float,
) -> list[tuple[int, int]]:
    """Pre-filter candidate pairs via top-K TF-IDF / signed-dense inverted indices so large sites run in O(N)."""
    candidate_set: set[tuple[int, int]] = set()
    tfidf_vecs = corpus["tfidf_vecs"]
    prefilter_th = 0.0 if pair_min_th <= 0.0 else max(0.05, 0.35 * pair_min_th)

    # 1. Lexical inverted index over unit-normalized top-K TF-IDF terms per document
    top_terms_per_doc: list[list[tuple[str, float]]] = []
    postings: dict[str, list[tuple[float, int]]] = defaultdict(list)
    sig_buckets: dict[tuple[str, ...], list[int]] = defaultdict(list)
    max_cands = 12 if n > 500 else _MAX_CANDIDATES_PER_DOC

    for i, vec in enumerate(tfidf_vecs):
        if not vec:
            top_terms_per_doc.append([])
            continue
        if len(vec) <= _INDEX_TOP_K_TERMS:
            raw_top = sorted(vec.items(), key=lambda kv: (-kv[1], kv[0]))
        else:
            raw_top = heapq.nlargest(_INDEX_TOP_K_TERMS, vec.items(), key=lambda kv: (kv[1], kv[0]))
        norm_sq = sum(w * w for _, w in raw_top)
        inv_norm = (1.0 / math.sqrt(norm_sq)) if norm_sq > 0.0 else 1.0
        top_k = [(t, w * inv_norm) for t, w in raw_top]
        top_terms_per_doc.append(top_k)
        sig_buckets[tuple(t for t, _ in top_k[:8])].append(i)
        for term, w in top_k:
            postings[term].append((w, i))

    # Connect near-identical signature buckets in O(N) so duplicate floods never blow up or get missed
    large_bucket_members: set[int] = set()
    for bucket in sig_buckets.values():
        blen = len(bucket)
        if blen < 2:
            continue
        if blen > 20:
            large_bucket_members.update(bucket[1:])
            # Ring connects every page in the duplicate flood in exactly blen edges
            for pos, i in enumerate(bucket):
                j = bucket[(pos + 1) % blen]
                candidate_set.add((i, j) if i < j else (j, i))
        else:
            neighbors = min(blen - 1, 6)
            for pos, i in enumerate(bucket):
                for step in range(1, neighbors + 1):
                    j = bucket[(pos + step) % blen]
                    candidate_set.add((i, j) if i < j else (j, i))

    # Cap ultra-common postings to the top-weighted documents per term
    capped_postings: dict[str, list[tuple[float, int]]] = {}
    for term, plist in postings.items():
        if len(plist) < 2:
            continue
        if len(plist) > _MAX_POSTING_LEN:
            plist = heapq.nlargest(_MAX_POSTING_LEN, plist, key=itemgetter(0))
        capped_postings[term] = plist

    scored_candidates: dict[tuple[int, int], float] = {}
    capped_get = capped_postings.get
    for i, top_k in enumerate(top_terms_per_doc):
        if not top_k or i in large_bucket_members:
            continue
        acc: dict[int, float] = {}
        acc_get = acc.get
        for term, wi in top_k:
            plist = capped_get(term)
            if plist is None:
                continue
            for wj, j in plist:
                if j != i:
                    acc[j] = acc_get(j, 0.0) + wi * wj
        if not acc:
            continue
        if prefilter_th > 0.0:
            filtered = [(score, j) for j, score in acc.items() if score >= prefilter_th]
        else:
            filtered = [(score, j) for j, score in acc.items()]
        if len(filtered) > max_cands:
            filtered = heapq.nlargest(max_cands, filtered, key=itemgetter(0))
        for score, j in filtered:
            pair = (i, j) if i < j else (j, i)
            if pair not in candidate_set:
                prev = scored_candidates.get(pair)
                if prev is None or score > prev:
                    scored_candidates[pair] = score

    budget = max(0, _MAX_CANDIDATE_PAIRS - len(candidate_set))
    if len(scored_candidates) > budget:
        for pair, _score in heapq.nlargest(budget, scored_candidates.items(), key=itemgetter(1)):
            candidate_set.add(pair)
    else:
        candidate_set.update(scored_candidates.keys())

    # 2. Dense vector inverted index over top signed coordinates (when dense embeddings supplied)
    for mname in model_names:
        mmap = vector_models[mname]
        dense_top: list[list[tuple[int, float]]] = [[] for _ in range(n)]
        dense_postings: dict[tuple[int, int], list[tuple[float, int]]] = defaultdict(list)
        for i, u in enumerate(norm_urls):
            vec = mmap.get(u)
            if vec is None:
                continue
            dim = len(vec)
            if dim <= _DENSE_INDEX_TOP_DIMS:
                top_dims = [(d_idx, val) for d_idx, val in enumerate(vec) if val != 0.0]
            else:
                top_dims = heapq.nlargest(
                    _DENSE_INDEX_TOP_DIMS,
                    ((d_idx, val) for d_idx, val in enumerate(vec) if val != 0.0),
                    key=lambda kv: abs(kv[1]),
                )
            dense_top[i] = top_dims
            for d_idx, val in top_dims:
                sign = 1 if val > 0.0 else -1
                dense_postings[(d_idx, sign)].append((abs(val), i))

        capped_dense: dict[tuple[int, int], list[tuple[float, int]]] = {}
        for key, plist in dense_postings.items():
            if len(plist) < 2:
                continue
            if len(plist) > _MAX_POSTING_LEN:
                plist = heapq.nlargest(_MAX_POSTING_LEN, plist, key=itemgetter(0))
            capped_dense[key] = plist

        for i, top_dims in enumerate(dense_top):
            if not top_dims:
                continue
            acc_d: dict[int, float] = {}
            for d_idx, val in top_dims:
                sign = 1 if val > 0.0 else -1
                plist = capped_dense.get((d_idx, sign))
                if plist is None:
                    continue
                abs_vi = abs(val)
                for abs_vj, j in plist:
                    if j != i:
                        acc_d[j] = acc_d.get(j, 0.0) + abs_vi * abs_vj
            if not acc_d:
                continue
            top_cands = (
                heapq.nlargest(_MAX_CANDIDATES_PER_DOC, acc_d.items(), key=itemgetter(1))
                if len(acc_d) > _MAX_CANDIDATES_PER_DOC
                else list(acc_d.items())
            )
            for j, _score in top_cands:
                candidate_set.add((i, j) if i < j else (j, i))

    return sorted(candidate_set)


class _PairHeapEntry:
    """Min-heap wrapper keeping the worst pair at index 0 for bounded top-K selection."""

    __slots__ = ("sim", "url_a", "url_b", "payload")

    def __init__(self, sim: float, url_a: str, url_b: str, payload: dict[str, Any]) -> None:
        self.sim = sim
        self.url_a = url_a
        self.url_b = url_b
        self.payload = payload

    def __lt__(self, other: _PairHeapEntry) -> bool:
        if self.sim != other.sim:
            return self.sim < other.sim
        if self.url_a != other.url_a:
            return self.url_a > other.url_a
        return self.url_b > other.url_b


def _push_top_pair(
    heap: list[_PairHeapEntry],
    max_size: int,
    sim_rounded: float,
    url_a: str,
    url_b: str,
    build_payload: Any,
) -> None:
    if len(heap) < max_size:
        heapq.heappush(heap, _PairHeapEntry(sim_rounded, url_a, url_b, build_payload()))
        return
    worst = heap[0]
    if sim_rounded > worst.sim or (
        sim_rounded == worst.sim and (url_a, url_b) < (worst.url_a, worst.url_b)
    ):
        heapq.heapreplace(heap, _PairHeapEntry(sim_rounded, url_a, url_b, build_payload()))


def _try_exact_lexical_pairs(
    n: int,
    corpus: dict[str, Any],
    min_th: float,
    on_pair: Any,
) -> bool:
    """Run 100% exact all-pairs lexical scoring when within sparse/dense op budgets.

    Returns True if exact scoring completed, or False if the corpus exceeds exact budgets
    and the caller should fall back to bounded candidate pre-filtering (approximate mode).
    """
    tfidf_vecs = corpus["tfidf_vecs"]
    q_vecs = corpus["bm25_q_vecs"]
    d_vecs = corpus["bm25_doc_vecs"]
    bm25_self = corpus["bm25_self"]

    df: Counter[str] = Counter()
    for vec in tfidf_vecs:
        for term in vec:
            df[term] += 1

    shared_list = [term for term, freq in df.items() if freq >= 2]
    shared_set = set(shared_list)
    total_pairs = n * (n - 1) // 2
    sparse_posting_ops = sum(freq * (freq - 1) // 2 for freq in df.values() if freq >= 2)
    dense_ops = total_pairs * len(shared_list)

    # Zero shared terms: if min_th > 0 no pair can reach threshold (exact in O(1))
    if not shared_list and min_th > 0.0:
        return True

    sumprod = _dot_seq
    tfidf_floor = (2.0 * min_th - 1.0 - 1e-9) if min_th > 0.0 else -1.0

    # Path A: Exact Bayardo prefix-filtered inverted index over df >= 2 terms when within sparse budget
    if min_th > 0.0 and shared_list and sparse_posting_ops <= _EXACT_SPARSE_POSTING_OPS_BUDGET:
        u_shared: list[dict[str, float]] = []
        q_shared: list[dict[str, float]] = []
        d_shared: list[dict[str, float]] = []
        max_u: dict[str, float] = {}
        max_d: dict[str, float] = {}
        max_qh: dict[str, float] = {}

        for i in range(n):
            v = tfidf_vecs[i]
            si = bm25_self[i]
            inv_si = (1.0 / si) if si > 0.0 else 0.0
            qv = q_vecs[i]
            dv = d_vecs[i]
            us: dict[str, float] = {}
            qs: dict[str, float] = {}
            ds: dict[str, float] = {}
            for t, u in v.items():
                if t not in shared_set:
                    continue
                us[t] = u
                if u > max_u.get(t, 0.0):
                    max_u[t] = u
                if si > 0.0:
                    q_val = qv[t]
                    d_val = dv[t]
                    qs[t] = q_val
                    ds[t] = d_val
                    qh = q_val * inv_si
                    if qh > max_qh.get(t, 0.0):
                        max_qh[t] = qh
                    if d_val > max_d.get(t, 0.0):
                        max_d[t] = d_val
            u_shared.append(us)
            q_shared.append(qs)
            d_shared.append(ds)

        # Descending df order drops high-frequency low-IDF boilerplate terms into the unindexed prefix first
        ordered_shared = sorted(shared_list, key=lambda t: (-df[t], t))
        term_rank = {t: r for r, t in enumerate(ordered_shared)}
        margin = min_th - 1e-9

        doc_terms: list[list[str]] = []
        doc_suffix: list[list[str]] = []
        idx_counts: Counter[str] = Counter()
        bayardo_scan_ops = 0
        bayardo_est_score_ops = 0

        for i in range(n):
            us = u_shared[i]
            if not us:
                doc_terms.append([])
                doc_suffix.append([])
                continue
            si = bm25_self[i]
            inv_si = (1.0 / si) if si > 0.0 else 0.0
            qs = q_shared[i]
            ds = d_shared[i]
            terms = sorted(us.keys(), key=term_rank.__getitem__)
            ubs = [
                0.5 * us[t] * max_u[t]
                + (
                    0.25 * (qs[t] * inv_si) * max_d.get(t, 0.0)
                    + 0.25 * ds[t] * max_qh.get(t, 0.0)
                    if si > 0.0
                    else 0.0
                )
                for t in terms
            ]
            if sum(ubs) < margin:
                doc_terms.append([])
                doc_suffix.append([])
                continue
            scan_i = sum(idx_counts[t] for t in terms)
            bayardo_scan_ops += scan_i
            bayardo_est_score_ops += min(i, scan_i) * len(terms)
            doc_terms.append(terms)
            acc_ub = 0.0
            suf: list[str] = []
            for k, ub in enumerate(ubs):
                if acc_ub + ub >= margin:
                    suf = terms[k:]
                    for t2 in suf:
                        idx_counts[t2] += 1
                    break
                acc_ub += ub
            doc_suffix.append(suf)

        within_sparse_budget = (
            (sparse_posting_ops <= _EXACT_SPARSE_POSTING_OPS_BUDGET or bayardo_scan_ops <= 2_000_000)
            and bayardo_scan_ops <= _EXACT_BAYARDO_SCAN_BUDGET
            and bayardo_est_score_ops <= _EXACT_BAYARDO_SCORE_BUDGET
        )
        if within_sparse_budget:
            postings: dict[str, list[int]] = defaultdict(list)
            for i in range(n):
                terms = doc_terms[i]
                if not terms:
                    continue
                seen: set[int] = set()
                for t in terms:
                    plist = postings.get(t)
                    if plist:
                        seen.update(plist)
                if seen:
                    ui_map = u_shared[i]
                    ui_keys = ui_map.keys()
                    ui_get = ui_map.__getitem__
                    qi_map = q_shared[i]
                    di_map = d_shared[i]
                    qi_get = qi_map.__getitem__
                    di_get = di_map.__getitem__
                    self_i = bm25_self[i]
                    for j in seen:
                        # j < i always because postings only contains earlier documents
                        uj_map = u_shared[j]
                        common = ui_keys & uj_map.keys()
                        if not common:
                            continue
                        dot = sumprod(map(ui_get, common), map(uj_map.__getitem__, common))
                        tfidf_cos = 0.0 if dot <= 0.0 else (1.0 if dot >= 1.0 else dot)
                        if tfidf_cos < tfidf_floor:
                            continue
                        self_j = bm25_self[j]
                        if self_i > 0.0 and self_j > 0.0:
                            raw_ji = sumprod(map(q_shared[j].__getitem__, common), map(di_get, common))
                            raw_ij = sumprod(map(qi_get, common), map(d_shared[j].__getitem__, common))
                            b_val = 0.5 * (raw_ji / self_j + raw_ij / self_i)
                            bm25_sim = 0.0 if b_val <= 0.0 else (1.0 if b_val >= 1.0 else b_val)
                        else:
                            bm25_sim = 0.0
                        lex_sim = 0.5 * tfidf_cos + 0.5 * bm25_sim
                        if lex_sim >= min_th:
                            on_pair(j, i, tfidf_cos, bm25_sim, lex_sim)
                for t2 in doc_suffix[i]:
                    postings[t2].append(i)
            return True

    # Path B: Exact dense math.sumprod over df >= 2 terms when within dense_ops budget
    if dense_ops <= _EXACT_DENSE_OPS_BUDGET and (min_th > 0.0 or total_pairs <= 50_000):
        u_dense = [[vec.get(t, 0.0) for t in shared_list] for vec in tfidf_vecs]
        q_dense = [[qv.get(t, 0.0) for t in shared_list] for qv in q_vecs]
        d_dense = [[dv.get(t, 0.0) for t in shared_list] for dv in d_vecs]
        for i in range(n):
            ui_vec = u_dense[i]
            qi_vec = q_dense[i]
            di_vec = d_dense[i]
            self_i = bm25_self[i]
            for j in range(i + 1, n):
                dot = sumprod(ui_vec, u_dense[j])
                tfidf_cos = 0.0 if dot <= 0.0 else (1.0 if dot >= 1.0 else dot)
                if tfidf_cos < tfidf_floor:
                    continue
                self_j = bm25_self[j]
                if self_i > 0.0 and self_j > 0.0:
                    raw_ij = sumprod(qi_vec, d_dense[j])
                    raw_ji = sumprod(q_dense[j], di_vec)
                    b_val = 0.5 * (raw_ij / self_i + raw_ji / self_j)
                    bm25_sim = 0.0 if b_val <= 0.0 else (1.0 if b_val >= 1.0 else b_val)
                else:
                    bm25_sim = 0.0
                lex_sim = 0.5 * tfidf_cos + 0.5 * bm25_sim
                if lex_sim >= min_th:
                    on_pair(i, j, tfidf_cos, bm25_sim, lex_sim)
        return True

    return False


def _compute_group_row_sums_fast(
    members: list[int],
    norm_urls: list[str],
    corpus: dict[str, Any],
    vector_models: dict[str, dict[str, list[float]]],
    model_names: list[str],
) -> tuple[float, dict[int, float]]:
    """Compute group kernel row sums and total in O(|G| * avg_terms) without an N x N matrix."""
    m_count = len(members)
    if m_count == 0:
        return 0.0, {}
    if m_count == 1:
        return 1.0, {members[0]: 1.0}

    # Dense fast path when at least one embedding model covers every member in this group
    covering_models = [
        m for m in model_names if all(norm_urls[idx] in vector_models[m] for idx in members)
    ]
    if covering_models:
        k = float(len(covering_models))
        model_sums: dict[str, list[float]] = {}
        for m in covering_models:
            mmap = vector_models[m]
            dim = len(mmap[norm_urls[members[0]]])
            acc = [0.0] * dim
            for idx in members:
                v = mmap[norm_urls[idx]]
                for d_i in range(dim):
                    acc[d_i] += v[d_i]
            model_sums[m] = acc
        row_sums: dict[int, float] = {}
        total_sum = 0.0
        for idx in members:
            u = norm_urls[idx]
            dot_sum = 0.0
            self_sum = 0.0
            for m in covering_models:
                v = vector_models[m][u]
                dot_sum += _dot_seq(v, model_sums[m])
                self_sum += _dot_seq(v, v)
            rs = (dot_sum - self_sum) / k + 1.0
            row_sums[idx] = rs
            total_sum += rs
        return total_sum, row_sums

    # Lexical (0.5 * tfidf_cos + 0.5 * symmetric_bm25) linear-time group sum
    tfidf_vecs = corpus["tfidf_vecs"]
    q_vecs = corpus["bm25_q_vecs"]
    d_vecs = corpus["bm25_doc_vecs"]
    bm25_self = corpus["bm25_self"]

    s_u: dict[str, float] = {}
    s_d: dict[str, float] = {}
    s_qh: dict[str, float] = {}
    su_get = s_u.get
    sd_get = s_d.get
    sqh_get = s_qh.get

    for idx in members:
        u_vec = tfidf_vecs[idx]
        if not u_vec:
            continue
        si = bm25_self[idx]
        if si > 0.0:
            inv_si = 1.0 / si
            q_vec = q_vecs[idx]
            d_vec = d_vecs[idx]
            for t, w in u_vec.items():
                s_u[t] = su_get(t, 0.0) + w
                s_qh[t] = sqh_get(t, 0.0) + q_vec[t] * inv_si
                s_d[t] = sd_get(t, 0.0) + d_vec[t]
        else:
            for t, w in u_vec.items():
                s_u[t] = su_get(t, 0.0) + w

    su_getitem = s_u.__getitem__
    sd_getitem = s_d.__getitem__
    sqh_getitem = s_qh.__getitem__

    row_sums = {}
    total_sum = 0.0
    max_rs = float(m_count)
    for idx in members:
        u_vec = tfidf_vecs[idx]
        if not u_vec:
            row_sums[idx] = 1.0
            total_sum += 1.0
            continue
        dot_u = _dot_seq(u_vec.values(), map(su_getitem, u_vec))
        si = bm25_self[idx]
        if si > 0.0:
            q_vec = q_vecs[idx]
            d_vec = d_vecs[idx]
            dot_qd = _dot_seq(q_vec.values(), map(sd_getitem, q_vec)) / si
            dot_dq = _dot_seq(d_vec.values(), map(sqh_getitem, d_vec))
            self_val = 1.0
        else:
            dot_qd = 0.0
            dot_dq = 0.0
            self_val = 0.5
        rs = (0.5 * dot_u + 0.25 * dot_qd + 0.25 * dot_dq) - self_val + 1.0
        if rs < 1.0:
            rs = 1.0
        elif rs > max_rs:
            rs = max_rs
        row_sums[idx] = rs
        total_sum += rs
    return total_sum, row_sums


def run_semantic_audit(
    pages: list[dict[str, Any]],
    *,
    max_pages: int = MAX_PAGES,
    vectors: dict[str, dict[str, list[float]]] | None = None,
    fanout: Any = None,
    links: Any = None,
    cannibal_threshold: float = DEFAULT_CANNIBAL_THRESHOLD,
    link_gap_threshold: float = DEFAULT_LINK_GAP_THRESHOLD,
    fanout_threshold: float = DEFAULT_FANOUT_THRESHOLD,
    outlier_threshold: float | None = None,
) -> dict[str, Any]:
    """Run offline stdlib semantic clustering, cannibalization, link-gap, outlier, and passage fan-out audit."""
    require(isinstance(pages, list) and len(pages) > 0, "pages must be a non-empty list")
    require(len(pages) <= max_pages, f"pages count ({len(pages)}) exceeds maximum ({max_pages})")

    cannibal_th = _validate_finite_float(cannibal_threshold, "cannibal_threshold", lo=0.0, hi=1.0)
    link_gap_th = _validate_finite_float(link_gap_threshold, "link_gap_threshold", lo=0.0, hi=1.0)
    fanout_th = _validate_finite_float(fanout_threshold, "fanout_threshold", lo=0.0, hi=1.0)
    explicit_outlier_th = (
        _validate_finite_float(outlier_threshold, "outlier_threshold", lo=0.0, hi=1.0)
        if outlier_threshold is not None
        else None
    )

    vector_models = _load_and_validate_vectors(vectors)
    ext_links = _parse_external_links(links)
    global_fanout, per_url_fanout = _parse_external_fanout(fanout)

    # 1. Normalize pages, parse HTML/text safely, collect link graph and passages
    norm_pages: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    link_graph: dict[str, set[str]] = defaultdict(set)

    for src, targets in ext_links.items():
        link_graph[src].update(targets)

    for idx, raw_page in enumerate(pages):
        require(isinstance(raw_page, dict), f"pages[{idx}] must be an object")
        raw_url = raw_page.get("url")
        require(isinstance(raw_url, str) and bool(raw_url.strip()), f"pages[{idx}] missing non-empty url")
        raw_url_clean = raw_url.strip()
        norm_url = _normalize_url(raw_url_clean)
        require(bool(norm_url), f"pages[{idx}] has invalid url")
        require(norm_url not in seen_urls, f"Duplicate normalized url in pages: {norm_url}")
        seen_urls.add(norm_url)

        raw_title = raw_page.get("title")
        if raw_title is not None:
            require(isinstance(raw_title, str), f"pages[{idx}].title must be a string")
        title = (raw_title or "").strip()

        raw_category = raw_page.get("category")
        if raw_category is not None:
            require(isinstance(raw_category, str), f"pages[{idx}].category must be a string")
        category = (raw_category or "").strip() or "uncategorized"

        raw_target_query = raw_page.get("target_query")
        if raw_target_query is not None:
            require(isinstance(raw_target_query, str), f"pages[{idx}].target_query must be a string")
        target_query = (raw_target_query or "").strip()

        h1_text, passages, html_links = extract_page_passages_and_links(raw_page, raw_url_clean)

        # Merge page-level declared links + HTML-extracted links
        raw_links = raw_page.get("links")
        if raw_links is not None:
            require(isinstance(raw_links, list), f"pages[{idx}].links must be a list")
            for l_idx, link_item in enumerate(raw_links):
                require(isinstance(link_item, str), f"pages[{idx}].links[{l_idx}] must be a string")
                if link_item.strip():
                    norm_t = _normalize_url(link_item, raw_url_clean)
                    if norm_t:
                        link_graph[norm_url].add(norm_t)
        for hl in html_links:
            if hl:
                link_graph[norm_url].add(hl)

        # Merge fanout queries for this page
        page_fanout: list[str] = []
        raw_fq = raw_page.get("fanout_queries")
        if raw_fq is not None:
            require(isinstance(raw_fq, list), f"pages[{idx}].fanout_queries must be a list")
            for q_idx, q in enumerate(raw_fq):
                require(isinstance(q, str), f"pages[{idx}].fanout_queries[{q_idx}] must be a string")
                if q.strip():
                    page_fanout.append(q.strip())
        if norm_url in per_url_fanout:
            page_fanout.extend(per_url_fanout[norm_url])
        if not page_fanout and global_fanout:
            page_fanout.extend(global_fanout)
        if not page_fanout and target_query:
            page_fanout = [target_query]

        passage_text = " ".join(
            f"{p.get('heading', '')} {p.get('text', '')}".strip() for p in passages
        )
        full_text = " ".join(part for part in (title, target_query, h1_text, passage_text) if part).strip()
        tokens = tokenize(full_text)
        entity_label, entity_tokens = _extract_primary_entity(title, h1_text, target_query)

        norm_pages.append(
            {
                "url": norm_url,
                "raw_url": raw_url.strip(),
                "title": title,
                "h1": h1_text,
                "category": category,
                "target_query": target_query,
                "passages": passages,
                "tokens": tokens,
                "fanout_queries": page_fanout,
                "entity_label": entity_label,
                "entity_tokens": entity_tokens,
            }
        )

    n = len(norm_pages)
    norm_urls = [p["url"] for p in norm_pages]
    corpus = _build_tfidf_and_bm25_corpus([p["tokens"] for p in norm_pages])
    model_names = sorted(vector_models.keys())

    # 2. Pairwise similarity + diagnostics 1 & 2 (cannibalization & internal-link gaps)
    use_exact_matrix = n <= _EXACT_PAIRWISE_LIMIT
    sim_matrix: list[list[float]] | None = None
    if use_exact_matrix:
        sim_matrix = [[0.0] * n for _ in range(n)]
        for i in range(n):
            sim_matrix[i][i] = 1.0

    cannibal_heap: list[_PairHeapEntry] = []
    link_gap_heap: list[_PairHeapEntry] = []
    cannibalization_pairs_found = 0
    broken_cluster_link_gaps_found = 0
    cannibal_urls: set[str] = set()
    link_gap_urls: set[str] = set()
    consensus_cannibalization_count = 0
    dense_pairs_scored = 0
    merge_cutoff = min(0.95, cannibal_th + 0.07)
    min_th = min(cannibal_th, link_gap_th)

    def _record_pair(
        i: int,
        j: int,
        tfidf_cos: float | None,
        bm25_sim: float | None,
        lexical_sim: float | None,
        model_scores: dict[str, float],
        sim: float,
        pair_backend: str,
    ) -> None:
        nonlocal cannibalization_pairs_found, broken_cluster_link_gaps_found, consensus_cannibalization_count
        pi = norm_pages[i]
        ui = pi["url"]
        pj = norm_pages[j]
        uj = pj["url"]

        triggers_cannibal = (
            any(s >= cannibal_th for s in model_scores.values())
            if model_scores
            else (sim >= cannibal_th)
        )
        triggers_link_gap = sim >= link_gap_th
        if not triggers_cannibal and not triggers_link_gap:
            return

        sim_rounded = round(sim, 4)
        same_category = pi["category"].casefold() == pj["category"].casefold()
        rounded_model_scores = {m: round(s, 4) for m, s in model_scores.items()} if model_scores else {}

        if triggers_cannibal:
            cannibalization_pairs_found += 1
            both_agree: bool | None = (
                all(s >= cannibal_th for s in model_scores.values())
                if len(model_scores) >= 2
                else None
            )
            if both_agree is not False:
                consensus_cannibalization_count += 1
                cannibal_urls.add(ui)
                cannibal_urls.add(uj)

            def _build_cannibal() -> dict[str, Any]:
                if tfidf_cos is None or bm25_sim is None or lexical_sim is None:
                    tc, bs, ls = _lexical_pair_similarity(corpus, i, j)
                else:
                    tc, bs, ls = tfidf_cos, bm25_sim, lexical_sim
                models_disagree = (not both_agree) if both_agree is not None else False
                same_target = (
                    bool(pi["target_query"])
                    and pi["target_query"].casefold() == pj["target_query"].casefold()
                )
                same_title = bool(pi["title"]) and pi["title"].casefold() == pj["title"].casefold()
                recommendation = (
                    "MERGE"
                    if (sim >= merge_cutoff or same_target or same_title)
                    else "DIFFERENTIATE"
                )
                return {
                    "url_a": ui,
                    "url_b": uj,
                    "title_a": pi["title"],
                    "title_b": pj["title"],
                    "similarity": sim_rounded,
                    "lexical_similarity": round(ls, 4),
                    "tfidf_cosine": round(tc, 4),
                    "bm25_similarity": round(bs, 4),
                    "backend": pair_backend,
                    "model_scores": rounded_model_scores,
                    "both_models_agree": both_agree,
                    "models_disagree": models_disagree,
                    "same_category": same_category,
                    "recommendation": recommendation,
                }

            _push_top_pair(cannibal_heap, MAX_REPORTED_PAIRS, sim_rounded, ui, uj, _build_cannibal)

        if triggers_link_gap:
            has_direct_link = (uj in link_graph.get(ui, ())) or (ui in link_graph.get(uj, ()))
            if not has_direct_link:
                broken_cluster_link_gaps_found += 1
                link_gap_urls.add(ui)
                link_gap_urls.add(uj)

                def _build_gap() -> dict[str, Any]:
                    both_agree_gap: bool | None = (
                        all(s >= link_gap_th for s in model_scores.values())
                        if len(model_scores) >= 2
                        else None
                    )
                    models_disagree_gap = (not both_agree_gap) if both_agree_gap is not None else False
                    return {
                        "url_a": ui,
                        "url_b": uj,
                        "title_a": pi["title"],
                        "title_b": pj["title"],
                        "similarity": sim_rounded,
                        "backend": pair_backend,
                        "model_scores": rounded_model_scores,
                        "both_models_agree": both_agree_gap,
                        "models_disagree": models_disagree_gap,
                        "same_category": same_category,
                        "recommendation": "ADD_INTERNAL_LINK",
                    }

                _push_top_pair(link_gap_heap, MAX_REPORTED_PAIRS, sim_rounded, ui, uj, _build_gap)

    def _score_pair_indices(pair_iter: Any) -> None:
        nonlocal dense_pairs_scored
        for i, j in pair_iter:
            ui = norm_urls[i]
            uj = norm_urls[j]

            tfidf_cos, bm25_sim, lexical_sim = _lexical_pair_similarity(corpus, i, j)

            model_scores: dict[str, float] = {}
            for mname in model_names:
                mmap = vector_models[mname]
                if ui in mmap and uj in mmap:
                    model_scores[mname] = _dense_cosine(mmap[ui], mmap[uj])

            if model_scores:
                dense_pairs_scored += 1
                sim = sum(model_scores.values()) / len(model_scores)
                pair_backend = "dense_vectors"
            else:
                sim = lexical_sim
                pair_backend = "bm25_tfidf"

            if sim_matrix is not None:
                sim_matrix[i][j] = sim
                sim_matrix[j][i] = sim

            _record_pair(i, j, tfidf_cos, bm25_sim, lexical_sim, model_scores, sim, pair_backend)

    approximate = False
    if use_exact_matrix:
        _score_pair_indices((i, j) for i in range(n) for j in range(i + 1, n))
    elif not vector_models:
        exact_ok = _try_exact_lexical_pairs(
            n,
            corpus,
            min_th,
            lambda i, j, tc, bs, ls: _record_pair(i, j, tc, bs, ls, {}, ls, "bm25_tfidf"),
        )
        if not exact_ok:
            approximate = True
            _score_pair_indices(
                _generate_candidate_pairs(n, norm_urls, corpus, vector_models, model_names, min_th)
            )
    else:
        # Dense vector models supplied for large N: exact all-pairs when covered and within budget
        vec_dense_ops = 0
        covering_any = False
        per_model_vecs: list[tuple[str, list[list[float] | None]]] = []
        for mname in model_names:
            mmap = vector_models[mname]
            arr = [mmap.get(u) for u in norm_urls]
            covered_cnt = sum(1 for v in arr if v is not None)
            if covered_cnt >= 2:
                dense_pairs_scored = 1
                first_v = next(v for v in arr if v is not None)
                vec_dense_ops += (covered_cnt * (covered_cnt - 1) // 2) * len(first_v)
            if covered_cnt == n:
                covering_any = True
            per_model_vecs.append((mname, arr))

        if covering_any and vec_dense_ops <= _EXACT_DENSE_OPS_BUDGET:
            sumprod = _dot_seq
            for i in range(n):
                for j in range(i + 1, n):
                    m_scores: dict[str, float] = {}
                    for mname, arr in per_model_vecs:
                        vi = arr[i]
                        vj = arr[j]
                        if vi is not None and vj is not None:
                            dot = sumprod(vi, vj)
                            m_scores[mname] = -1.0 if dot <= -1.0 else (1.0 if dot >= 1.0 else dot)
                    sim = sum(m_scores.values()) / len(m_scores)
                    if sim >= link_gap_th or any(s >= cannibal_th for s in m_scores.values()):
                        _record_pair(i, j, None, None, None, m_scores, sim, "dense_vectors")
        else:
            approximate = True
            _score_pair_indices(
                _generate_candidate_pairs(n, norm_urls, corpus, vector_models, model_names, min_th)
            )

    cannibalization_pairs = [entry.payload for entry in cannibal_heap]
    cannibalization_pairs.sort(key=lambda r: (-r["similarity"], r["url_a"], r["url_b"]))
    cannibalization_pairs_truncated = cannibalization_pairs_found > MAX_REPORTED_PAIRS

    broken_cluster_link_gaps = [entry.payload for entry in link_gap_heap]
    broken_cluster_link_gaps.sort(key=lambda r: (-r["similarity"], r["url_a"], r["url_b"]))
    broken_cluster_link_gaps_truncated = broken_cluster_link_gaps_found > MAX_REPORTED_PAIRS

    scoring_backend = "dense_vectors" if (vector_models and dense_pairs_scored > 0) else "bm25_tfidf"
    outlier_th = (
        explicit_outlier_th
        if explicit_outlier_th is not None
        else (DEFAULT_DENSE_OUTLIER_THRESHOLD if scoring_backend == "dense_vectors" else DEFAULT_OUTLIER_THRESHOLD)
    )
    stat_outlier_cap = 0.45 if scoring_backend == "dense_vectors" else 0.25

    # 3. Diagnostic 3: Outlier / Siloed Pages (exact leave-one-out centroid cosine)
    cat_indices: dict[str, list[int]] = defaultdict(list)
    for idx, p in enumerate(norm_pages):
        cat_indices[p["category"].casefold()].append(idx)

    # Precompute group kernel totals and row sums (exact matrix for small N, O(|G|*terms) for large N)
    group_cache: dict[str, tuple[float, dict[int, float]]] = {}

    def _get_group_sums(group_key: str, members: list[int]) -> tuple[float, dict[int, float]]:
        cached = group_cache.get(group_key)
        if cached is not None:
            return cached
        if sim_matrix is not None:
            row_sums: dict[int, float] = {}
            total_sum = 0.0
            for a in members:
                row_a = sim_matrix[a]
                rs = sum(row_a[b] for b in members)
                row_sums[a] = rs
                total_sum += rs
            res = (total_sum, row_sums)
        else:
            res = _compute_group_row_sums_fast(members, norm_urls, corpus, vector_models, model_names)
        group_cache[group_key] = res
        return res

    site_members = list(range(n))
    _site_total_sum, site_row_sums = _get_group_sums("site", site_members)
    site_avgs: list[float] = []
    for i in range(n):
        if n > 1:
            avg_site = (site_row_sums[i] - 1.0) / (n - 1)
        else:
            avg_site = 1.0
        site_avgs.append(avg_site)

    page_group_keys: list[tuple[str, str, list[int]]] = []
    centroid_sims_raw: list[float] = []
    avg_cats: list[float | None] = []

    for i, p in enumerate(norm_pages):
        cat_key = p["category"].casefold()
        cat_members = cat_indices[cat_key]
        if len(cat_members) > 1:
            _cat_total, cat_row_sums = _get_group_sums(f"cat:{cat_key}", cat_members)
            avg_cat: float | None = round((cat_row_sums[i] - 1.0) / (len(cat_members) - 1), 4)
        else:
            avg_cat = None
        avg_cats.append(avg_cat)
        if len(cat_members) >= 3:
            g_key = f"cat:{cat_key}"
            g_scope = "category"
            g_members = cat_members
        else:
            g_key = "site"
            g_scope = "site"
            g_members = site_members
        page_group_keys.append((g_key, g_scope, g_members))

        if len(g_members) >= 2:
            total_sum, row_sums = _get_group_sums(g_key, g_members)
            r_i = row_sums[i]
            s_ii = 1.0
            num = r_i - s_ii
            denom_sq = total_sum - 2.0 * r_i + s_ii
            csim = (num / math.sqrt(denom_sq)) if denom_sq > 1e-12 else 0.0
            csim = max(-1.0, min(1.0, csim))
        else:
            csim = 1.0
        centroid_sims_raw.append(csim)

    # Compute per-group mean and stddev of centroid similarities for statistical outlier detection
    group_stats: dict[str, tuple[float, float]] = {}
    for g_key, _g_scope, g_members in page_group_keys:
        if g_key not in group_stats:
            vals = [centroid_sims_raw[m] for m in g_members]
            gmean = (sum(vals) / len(vals)) if vals else 0.0
            gvar = (sum((v - gmean) ** 2 for v in vals) / len(vals)) if vals else 0.0
            group_stats[g_key] = (gmean, math.sqrt(gvar))

    semantic_outliers: list[dict[str, Any]] = []
    outlier_urls: set[str] = set()
    page_peer_metrics: dict[str, dict[str, Any]] = {}

    for i, p in enumerate(norm_pages):
        ui = p["url"]
        avg_site = round(site_avgs[i], 4)
        avg_cat = avg_cats[i]
        g_key, g_scope, _g_members = page_group_keys[i]
        csim_raw = centroid_sims_raw[i]
        centroid_sim = round(csim_raw, 4)
        gmean, gstd = group_stats[g_key]
        z_score_raw = ((csim_raw - gmean) / gstd) if gstd > 1e-9 else 0.0
        z_score = round(z_score_raw, 2)

        page_peer_metrics[ui] = {
            "avg_site_similarity": avg_site,
            "avg_category_similarity": avg_cat,
            "centroid_similarity": centroid_sim,
            "z_score": z_score,
        }

        if n >= 3 and (
            csim_raw < outlier_th
            or (gstd > 0.05 and z_score_raw <= -1.25 and csim_raw < stat_outlier_cap)
        ):
            outlier_urls.add(ui)
            semantic_outliers.append(
                {
                    "url": ui,
                    "title": p["title"],
                    "category": p["category"],
                    "centroid_similarity": centroid_sim,
                    "avg_site_similarity": avg_site,
                    "avg_category_similarity": avg_cat,
                    "z_score": z_score,
                    "reason": (
                        f"Low semantic cohesion with {g_scope} "
                        f"centroid ({centroid_sim:.3f}, z={z_score:+.2f})."
                    ),
                }
            )
    semantic_outliers.sort(key=lambda r: (r["centroid_similarity"], r["url"]))

    # 4. Diagnostic 4: Passage Fan-Out Coverage & Anaphora Check
    fanout_coverage: list[dict[str, Any]] = []
    anaphora_warnings: list[dict[str, Any]] = []
    anaphora_by_url: dict[str, list[dict[str, Any]]] = defaultdict(list)
    fanout_by_url: dict[str, dict[str, Any]] = {}

    for p in norm_pages:
        ui = p["url"]
        ana = _check_passage_anaphora(ui, p["passages"], p["entity_label"], p["entity_tokens"])
        if ana:
            anaphora_warnings.extend(ana)
            anaphora_by_url[ui].extend(ana)

        fc = _score_page_fanout(
            ui,
            p["passages"],
            p["fanout_queries"],
            corpus["tfidf_idf"],
            fanout_th,
        )
        fc["anaphora_warning_count"] = len(ana)
        fanout_by_url[ui] = fc
        if fc["query_count"] > 0 or ana:
            fanout_coverage.append(fc)

    # 5. Per-page actionable disposition (cannibal_urls & link_gap_urls accumulated during step 2)
    # 6. Pure-Python 2D PCA projection
    pca_matrix, pca_backend = _build_pca_feature_matrix(norm_urls, vector_models, corpus["tfidf_vecs"])
    pca_res = compute_pca_2d(pca_matrix)

    pages_out: list[dict[str, Any]] = []
    disposition_counts: Counter[str] = Counter()

    for idx, p in enumerate(norm_pages):
        ui = p["url"]
        fc = fanout_by_url[ui]
        ana = anaphora_by_url.get(ui, [])
        reasons: list[str] = []

        if ui in cannibal_urls:
            reasons.append("cannibalization_pair")
        if ui in outlier_urls:
            reasons.append("semantic_outlier")
        if fc["query_count"] > 0 and fc["coverage_pct"] is not None and fc["coverage_pct"] < 75.0:
            reasons.append(f"fanout_coverage_low ({fc['coverage_pct']}%)")
        if ana:
            reasons.append(f"anaphora_weak_h2 ({len(ana)})")
        if ui in link_gap_urls:
            reasons.append("missing_internal_link_in_cluster")

        if ui in cannibal_urls:
            disposition = "MERGE_CANDIDATE"
        elif ui in outlier_urls:
            disposition = "ISOLATED_OUTLIER"
        elif fc["query_count"] > 0 and fc["coverage_pct"] is not None and fc["coverage_pct"] < 75.0:
            disposition = "EXPAND_FANOUT"
        elif ana:
            disposition = "REWRITE_PASSAGE"
        elif ui in link_gap_urls:
            disposition = "ADD_INTERNAL_LINKS"
        else:
            disposition = "KEEP"

        disposition_counts[disposition] += 1
        x_coord, y_coord = pca_res["coords"][idx]
        peers_m = page_peer_metrics[ui]

        pages_out.append(
            {
                "url": ui,
                "title": p["title"],
                "category": p["category"],
                "target_query": p["target_query"] or None,
                "disposition": disposition,
                "reasons": reasons,
                "passage_count": len(p["passages"]),
                "fanout_coverage_pct": fc["coverage_pct"],
                "anaphora_warning_count": len(ana),
                "centroid_similarity": peers_m["centroid_similarity"],
                "avg_site_similarity": peers_m["avg_site_similarity"],
                "avg_category_similarity": peers_m["avg_category_similarity"],
                "pca": {"x": x_coord, "y": y_coord},
            }
        )

    total_fanout_queries = sum(fc["query_count"] for fc in fanout_by_url.values())
    total_fanout_covered = sum(len(fc["covered_queries"]) for fc in fanout_by_url.values())
    overall_fanout_pct = (
        round(100.0 * total_fanout_covered / total_fanout_queries, 1)
        if total_fanout_queries > 0
        else None
    )

    pca_coordinates = [
        {
            "url": row["url"],
            "title": row["title"],
            "category": row["category"],
            "disposition": row["disposition"],
            "x": row["pca"]["x"],
            "y": row["pca"]["y"],
        }
        for row in pages_out
    ]

    report_summary: dict[str, Any] = {
        "total_pages": n,
        "approximate": approximate,
        "cannibalization_pair_count": None if approximate else cannibalization_pairs_found,
        "broken_cluster_link_gap_count": None if approximate else broken_cluster_link_gaps_found,
        "semantic_outlier_count": len(semantic_outliers),
        "anaphora_warning_count": len(anaphora_warnings),
        "fanout_queries_evaluated": total_fanout_queries,
        "fanout_queries_covered": total_fanout_covered,
        "overall_fanout_coverage_pct": overall_fanout_pct,
        "dispositions": {d: disposition_counts.get(d, 0) for d in DISPOSITIONS},
    }
    if approximate:
        report_summary["cannibalization_pair_lower_bound"] = cannibalization_pairs_found
        report_summary["broken_cluster_link_gap_lower_bound"] = broken_cluster_link_gaps_found

    report: dict[str, Any] = {
        "ok": consensus_cannibalization_count == 0 and len(semantic_outliers) == 0,
        "scoring_backend": scoring_backend,
        "approximate": approximate,
        "vector_models": model_names,
        "thresholds": {
            "cannibal_threshold": cannibal_th,
            "link_gap_threshold": link_gap_th,
            "fanout_threshold": fanout_th,
            "outlier_threshold": outlier_th,
        },
        "summary": report_summary,
        "pca": {
            "backend": pca_backend,
            "pc1_variance_pct": pca_res["pc1_variance_pct"],
            "pc2_variance_pct": pca_res["pc2_variance_pct"],
            "variance_explained_pct": pca_res["variance_explained_pct"],
            "coordinates": pca_coordinates,
        },
        "cannibalization_pairs": cannibalization_pairs,
        "cannibalization_pairs_total": None if approximate else cannibalization_pairs_found,
        "cannibalization_pairs_truncated": cannibalization_pairs_truncated,
        "broken_cluster_link_gaps": broken_cluster_link_gaps,
        "broken_cluster_link_gaps_total": None if approximate else broken_cluster_link_gaps_found,
        "broken_cluster_link_gaps_truncated": broken_cluster_link_gaps_truncated,
        "semantic_outliers": semantic_outliers,
        "fanout_coverage": fanout_coverage,
        "anaphora_warnings": anaphora_warnings,
        "pages": pages_out,
    }
    if approximate:
        report["cannibalization_pairs_lower_bound"] = cannibalization_pairs_found
        report["broken_cluster_link_gaps_lower_bound"] = broken_cluster_link_gaps_found
    return report


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for inline HTML <script> tags without XSS breakouts."""
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_semantic_audit_html(report: dict[str, Any]) -> str:
    """Render a self-contained offline interactive SVG/vanilla-JS 2D PCA scatter plot (zero CDNs, XSS-safe)."""
    summary = report["summary"]
    pca = report["pca"]
    payload = {
        "coordinates": pca["coordinates"],
        "cannibalization_pairs": [
            {"url_a": p["url_a"], "url_b": p["url_b"], "similarity": p["similarity"], "recommendation": p["recommendation"]}
            for p in report["cannibalization_pairs"][:200]
        ],
        "link_gaps": [
            {"url_a": g["url_a"], "url_b": g["url_b"], "similarity": g["similarity"]}
            for g in report["broken_cluster_link_gaps"][:200]
        ],
        "pc1_pct": pca["pc1_variance_pct"],
        "pc2_pct": pca["pc2_variance_pct"],
        "var_pct": pca["variance_explained_pct"],
    }
    safe_json = _safe_json_for_script(payload)
    backend_esc = html_escape(str(report.get("scoring_backend", "bm25_tfidf")), quote=True)
    var_esc = html_escape(str(pca["variance_explained_pct"]), quote=True)
    pages_n = int(summary["total_pages"])
    is_approx = bool(report.get("approximate") or summary.get("approximate"))
    raw_cannibal = summary.get("cannibalization_pair_count")
    if raw_cannibal is None:
        raw_cannibal = summary.get(
            "cannibalization_pair_lower_bound",
            report.get("cannibalization_pairs_lower_bound", len(report.get("cannibalization_pairs", []))),
        )
    raw_gaps = summary.get("broken_cluster_link_gap_count")
    if raw_gaps is None:
        raw_gaps = summary.get(
            "broken_cluster_link_gap_lower_bound",
            report.get("broken_cluster_link_gaps_lower_bound", len(report.get("broken_cluster_link_gaps", []))),
        )
    cannibal_label = html_escape(
        f">={int(raw_cannibal)} (approx)" if is_approx else str(int(raw_cannibal)),
        quote=True,
    )
    gaps_label = html_escape(
        f">={int(raw_gaps)} (approx)" if is_approx else str(int(raw_gaps)),
        quote=True,
    )
    outliers_n = int(summary["semantic_outlier_count"])
    anaphora_n = int(summary["anaphora_warning_count"])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Semantic Audit 2D PCA Map</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 20px; background: #0f172a; color: #e2e8f0; }}
  h1 {{ margin: 0 0 8px 0; font-size: 20px; }}
  .meta {{ color: #94a3b8; font-size: 13px; margin-bottom: 16px; }}
  .grid {{ display: flex; flex-wrap: wrap; gap: 16px; align-items: flex-start; }}
  .panel {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 14px; }}
  svg {{ background: #0b1120; border-radius: 6px; display: block; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; font-size: 12px; }}
  .dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }}
  #details {{ width: 320px; font-size: 13px; line-height: 1.5; }}
  #details code {{ word-break: break-all; color: #93c5fd; }}
  .controls {{ margin-bottom: 10px; font-size: 13px; }}
  .controls label {{ margin-right: 14px; cursor: pointer; }}
</style>
</head>
<body>
<h1>Semantic Audit — 2D PCA Content Map</h1>
<div class="meta">
  Backend: <strong>{backend_esc}</strong> |
  Pages: <strong>{pages_n}</strong> |
  PCA Variance Explained: <strong>{var_esc}%</strong> |
  Cannibalization Pairs: <strong>{cannibal_label}</strong> |
  Link Gaps: <strong>{gaps_label}</strong> |
  Outliers: <strong>{outliers_n}</strong> |
  Anaphora Warnings: <strong>{anaphora_n}</strong>
</div>
<div class="grid">
  <div class="panel">
    <div class="controls">
      <label><input type="checkbox" id="toggleCannibal" checked> Show cannibalization edges</label>
      <label><input type="checkbox" id="toggleGaps" checked> Show link-gap edges</label>
    </div>
    <svg id="plot" width="760" height="500" viewBox="0 0 760 500" role="img" aria-label="2D PCA Semantic Cluster Scatter Plot"></svg>
    <div class="legend" id="legend"></div>
  </div>
  <div class="panel" id="details">
    <strong>Inspect Page</strong>
    <p id="detailHint">Hover or click any point on the PCA map to inspect its URL, category, coordinates, and disposition.</p>
    <div id="detailBody"></div>
  </div>
</div>
<script id="audit-data" type="application/json">{safe_json}</script>
<script>
(function () {{
  const data = JSON.parse(document.getElementById("audit-data").textContent);
  const svg = document.getElementById("plot");
  const detailBody = document.getElementById("detailBody");
  const detailHint = document.getElementById("detailHint");
  const legend = document.getElementById("legend");
  const toggleCannibal = document.getElementById("toggleCannibal");
  const toggleGaps = document.getElementById("toggleGaps");
  const ns = "http://www.w3.org/2000/svg";
  const colors = {{
    KEEP: "#22c55e",
    MERGE_CANDIDATE: "#ef4444",
    ADD_INTERNAL_LINKS: "#38bdf8",
    EXPAND_FANOUT: "#f59e0b",
    REWRITE_PASSAGE: "#a855f7",
    ISOLATED_OUTLIER: "#ec4899"
  }};
  Object.keys(colors).forEach(function (disp) {{
    const item = document.createElement("span");
    const swatch = document.createElement("span");
    swatch.className = "dot";
    swatch.style.background = colors[disp];
    item.appendChild(swatch);
    item.appendChild(document.createTextNode(disp));
    legend.appendChild(item);
  }});
  const coords = data.coordinates || [];
  const W = 760, H = 500, PAD = 48;
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  coords.forEach(function (c) {{
    if (c.x < minX) minX = c.x;
    if (c.x > maxX) maxX = c.x;
    if (c.y < minY) minY = c.y;
    if (c.y > maxY) maxY = c.y;
  }});
  if (!isFinite(minX)) {{ minX = -1; maxX = 1; minY = -1; maxY = 1; }}
  if (maxX === minX) {{ minX -= 1; maxX += 1; }}
  if (maxY === minY) {{ minY -= 1; maxY += 1; }}
  function sx(x) {{ return PAD + ((x - minX) / (maxX - minX)) * (W - 2 * PAD); }}
  function sy(y) {{ return H - PAD - ((y - minY) / (maxY - minY)) * (H - 2 * PAD); }}
  const byUrl = Object.create(null);
  coords.forEach(function (c) {{ byUrl[c.url] = c; }});
  function showDetails(c) {{
    detailHint.style.display = "none";
    while (detailBody.firstChild) detailBody.removeChild(detailBody.firstChild);
    const rows = [
      ["URL", c.url],
      ["Title", c.title || "(none)"],
      ["Category", c.category],
      ["Disposition", c.disposition],
      ["PC1 / PC2", c.x + " , " + c.y]
    ];
    rows.forEach(function (pair) {{
      const p = document.createElement("p");
      const b = document.createElement("strong");
      b.textContent = pair[0] + ": ";
      p.appendChild(b);
      if (pair[0] === "URL") {{
        const code = document.createElement("code");
        code.textContent = pair[1];
        p.appendChild(code);
      }} else {{
        p.appendChild(document.createTextNode(pair[1]));
      }}
      detailBody.appendChild(p);
    }});
  }}
  function render() {{
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const axisX = document.createElementNS(ns, "line");
    axisX.setAttribute("x1", PAD); axisX.setAttribute("x2", W - PAD);
    axisX.setAttribute("y1", H - PAD); axisX.setAttribute("y2", H - PAD);
    axisX.setAttribute("stroke", "#475569"); svg.appendChild(axisX);
    const axisY = document.createElementNS(ns, "line");
    axisY.setAttribute("x1", PAD); axisY.setAttribute("x2", PAD);
    axisY.setAttribute("y1", PAD); axisY.setAttribute("y2", H - PAD);
    axisY.setAttribute("stroke", "#475569"); svg.appendChild(axisY);
    const lblX = document.createElementNS(ns, "text");
    lblX.setAttribute("x", W / 2); lblX.setAttribute("y", H - 14);
    lblX.setAttribute("fill", "#94a3b8"); lblX.setAttribute("font-size", "12");
    lblX.setAttribute("text-anchor", "middle");
    lblX.textContent = "PC1 (" + data.pc1_pct + "% variance)";
    svg.appendChild(lblX);
    const lblY = document.createElementNS(ns, "text");
    lblY.setAttribute("x", 16); lblY.setAttribute("y", H / 2);
    lblY.setAttribute("fill", "#94a3b8"); lblY.setAttribute("font-size", "12");
    lblY.setAttribute("text-anchor", "middle");
    lblY.setAttribute("transform", "rotate(-90 16 " + (H / 2) + ")");
    lblY.textContent = "PC2 (" + data.pc2_pct + "% variance)";
    svg.appendChild(lblY);
    if (toggleGaps.checked) {{
      (data.link_gaps || []).forEach(function (g) {{
        const a = byUrl[g.url_a], b = byUrl[g.url_b];
        if (!a || !b) return;
        const line = document.createElementNS(ns, "line");
        line.setAttribute("x1", sx(a.x)); line.setAttribute("y1", sy(a.y));
        line.setAttribute("x2", sx(b.x)); line.setAttribute("y2", sy(b.y));
        line.setAttribute("stroke", "#38bdf8"); line.setAttribute("stroke-opacity", "0.35");
        line.setAttribute("stroke-dasharray", "4 3"); line.setAttribute("stroke-width", "1.5");
        svg.appendChild(line);
      }});
    }}
    if (toggleCannibal.checked) {{
      (data.cannibalization_pairs || []).forEach(function (p) {{
        const a = byUrl[p.url_a], b = byUrl[p.url_b];
        if (!a || !b) return;
        const line = document.createElementNS(ns, "line");
        line.setAttribute("x1", sx(a.x)); line.setAttribute("y1", sy(a.y));
        line.setAttribute("x2", sx(b.x)); line.setAttribute("y2", sy(b.y));
        line.setAttribute("stroke", "#ef4444"); line.setAttribute("stroke-opacity", "0.75");
        line.setAttribute("stroke-width", "2");
        svg.appendChild(line);
      }});
    }}
    coords.forEach(function (c) {{
      const circle = document.createElementNS(ns, "circle");
      circle.setAttribute("cx", sx(c.x));
      circle.setAttribute("cy", sy(c.y));
      circle.setAttribute("r", "6");
      circle.setAttribute("fill", colors[c.disposition] || "#94a3b8");
      circle.setAttribute("stroke", "#0f172a");
      circle.setAttribute("stroke-width", "1.5");
      circle.style.cursor = "pointer";
      const title = document.createElementNS(ns, "title");
      title.textContent = c.url + " [" + c.disposition + "]";
      circle.appendChild(title);
      circle.addEventListener("mouseenter", function () {{ showDetails(c); }});
      circle.addEventListener("click", function () {{ showDetails(c); }});
      svg.appendChild(circle);
    }});
  }}
  toggleCannibal.addEventListener("change", render);
  toggleGaps.addEventListener("change", render);
  render();
}})();
</script>
</body>
</html>
"""


def render_semantic_audit_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    pca = report["pca"]
    is_approx = bool(report.get("approximate") or s.get("approximate"))
    if is_approx and s.get("cannibalization_pair_count") is None:
        c_lb = s.get(
            "cannibalization_pair_lower_bound",
            report.get("cannibalization_pairs_lower_bound", len(report.get("cannibalization_pairs", []))),
        )
        cannibal_str = f">={c_lb} (approximate lower bound)"
    else:
        cannibal_str = str(s["cannibalization_pair_count"])
    if is_approx and s.get("broken_cluster_link_gap_count") is None:
        g_lb = s.get(
            "broken_cluster_link_gap_lower_bound",
            report.get("broken_cluster_link_gaps_lower_bound", len(report.get("broken_cluster_link_gaps", []))),
        )
        gaps_str = f">={g_lb} (approximate lower bound)"
    else:
        gaps_str = str(s["broken_cluster_link_gap_count"])

    lines = [
        "# Semantic Cluster, Cannibalization & Fan-Out Coverage Audit",
        "",
        f"- Scoring backend: `{md(report['scoring_backend'])}`",
        f"- Pages analyzed: {s['total_pages']}",
        f"- 2D PCA variance explained: {pca['variance_explained_pct']}% (PC1: {pca['pc1_variance_pct']}%, PC2: {pca['pc2_variance_pct']}%)",
        f"- Cannibalization pairs: {cannibal_str}",
        f"- Broken cluster internal-link gaps: {gaps_str}",
        f"- Semantic outliers: {s['semantic_outlier_count']}",
        f"- Anaphora-weak H2 openings: {s['anaphora_warning_count']}",
    ]
    if is_approx:
        lines.append("- Pairwise mode: `approximate` (bounded candidate pre-filter; counts are lower bounds)")
    if s["overall_fanout_coverage_pct"] is not None:
        lines.append(
            f"- Fan-out query coverage: {s['fanout_queries_covered']}/{s['fanout_queries_evaluated']} ({s['overall_fanout_coverage_pct']}%)"
        )

    lines.extend(["", "## Per-Page Dispositions", "", "| URL | Category | Disposition | Centroid Sim | Fan-Out % | Anaphora |", "| --- | --- | --- | ---: | ---: | ---: |"])
    for p in report["pages"]:
        cov_s = f"{p['fanout_coverage_pct']}%" if p["fanout_coverage_pct"] is not None else "n/a"
        lines.append(
            f"| {md(p['url'])} | {md(p['category'])} | `{p['disposition']}` | {p['centroid_similarity']} | {cov_s} | {p['anaphora_warning_count']} |"
        )

    if report["cannibalization_pairs"]:
        lines.extend(["", "## Semantic Cannibalization Pairs", "", "| URL A | URL B | Similarity | Both Models Agree | Recommendation |", "| --- | --- | ---: | --- | --- |"])
        for pair in report["cannibalization_pairs"][:25]:
            agree = "n/a" if pair["both_models_agree"] is None else str(pair["both_models_agree"])
            lines.append(
                f"| {md(pair['url_a'])} | {md(pair['url_b'])} | {pair['similarity']} | {agree} | `{pair['recommendation']}` |"
            )

    if report["broken_cluster_link_gaps"]:
        lines.extend(["", "## Semantic-vs-Internal-Link Gaps", "", "| URL A | URL B | Similarity | Recommendation |", "| --- | --- | ---: | --- |"])
        for gap in report["broken_cluster_link_gaps"][:25]:
            lines.append(
                f"| {md(gap['url_a'])} | {md(gap['url_b'])} | {gap['similarity']} | `{gap['recommendation']}` |"
            )

    if report["semantic_outliers"]:
        lines.extend(["", "## Semantic Outliers", ""])
        for out in report["semantic_outliers"]:
            lines.append(f"- {md(out['url'])} ({md(out['category'])}): {md(out['reason'])}")

    if report["anaphora_warnings"]:
        lines.extend(["", "## Anaphora-Weak H2 Opening Sentences", ""])
        for warn in report["anaphora_warnings"][:30]:
            lines.append(
                f"- {md(warn['url'])} — **{md(warn['heading'])}**: starts with `{md(warn['pronoun'])}` without naming `{md(warn['primary_entity'])}`"
            )

    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "--pages",
        type=Path,
        required=True,
        help="Path to pages JSON ([{url, title, category?, text?, html?, links?, target_query?, fanout_queries?}])",
    )
    parser.add_argument(
        "--vectors",
        type=Path,
        default=None,
        help="Optional precomputed embeddings JSON ({model_name: {url: [float, ...]}})",
    )
    parser.add_argument(
        "--fanout",
        type=Path,
        default=None,
        help="Optional fan-out queries JSON (list[str] or {url: [str]})",
    )
    parser.add_argument(
        "--links",
        type=Path,
        default=None,
        help="Optional internal link graph JSON ({source: [targets]} or [{source, target}])",
    )
    parser.add_argument(
        "--cannibal-threshold",
        type=float,
        default=DEFAULT_CANNIBAL_THRESHOLD,
        help=f"Similarity threshold for cannibalization pairs (default: {DEFAULT_CANNIBAL_THRESHOLD})",
    )
    parser.add_argument(
        "--link-gap-threshold",
        type=float,
        default=DEFAULT_LINK_GAP_THRESHOLD,
        help=f"Similarity threshold for internal-link gap detection (default: {DEFAULT_LINK_GAP_THRESHOLD})",
    )
    parser.add_argument(
        "--fanout-threshold",
        type=float,
        default=DEFAULT_FANOUT_THRESHOLD,
        help=f"Passage relevance threshold for fan-out query coverage (default: {DEFAULT_FANOUT_THRESHOLD})",
    )
    parser.add_argument("--json-out", type=Path, help="Write JSON report")
    parser.add_argument("--md-out", type=Path, help="Write Markdown report")
    parser.add_argument("--html-out", type=Path, help="Write offline interactive 2D PCA HTML scatter plot")


def run(args) -> int:
    inputs = [p for p in (args.pages, args.vectors, args.fanout, args.links) if p is not None]
    raw_out_paths = [p for p in (args.json_out, args.md_out, args.html_out) if p is not None]
    if raw_out_paths:
        distinct(*raw_out_paths)
        in_resolved = {p.resolve() for p in inputs}
        require(
            all(p.resolve() not in in_resolved for p in raw_out_paths),
            "Choose distinct input and output paths",
        )

    raw_pages = read_json(args.pages)
    if isinstance(raw_pages, dict) and isinstance(raw_pages.get("pages"), list):
        pages = raw_pages["pages"]
    else:
        pages = raw_pages
    vectors = read_json(args.vectors) if args.vectors else None
    fanout = read_json(args.fanout) if args.fanout else None
    links = read_json(args.links) if args.links else None

    report = run_semantic_audit(
        pages,
        vectors=vectors,
        fanout=fanout,
        links=links,
        cannibal_threshold=args.cannibal_threshold,
        link_gap_threshold=args.link_gap_threshold,
        fanout_threshold=args.fanout_threshold,
    )

    out_files: dict[Path, str] = {}
    if args.json_out:
        out_files[args.json_out] = pretty(report)
    if args.md_out:
        out_files[args.md_out] = render_semantic_audit_markdown(report)
    if args.html_out:
        out_files[args.html_out] = render_semantic_audit_html(report)

    if out_files:
        publish(out_files)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))
    return 0
