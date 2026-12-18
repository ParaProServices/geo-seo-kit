"""Zero-dependency semantic clustering, cannibalization, internal-link gap, and passage fan-out audit."""

from __future__ import annotations

from collections import Counter, defaultdict
from html import escape as html_escape
from html.parser import HTMLParser
import json
import math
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
_CDATA_OPEN_RE = re.compile(r"<!\[cdata\[", re.IGNORECASE)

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


def prescreen_html_markup(html: str) -> None:
    """Strict O(N) linear Fable-M3 prescreen rejecting pathological unclosed HTML markup before HTMLParser.feed()."""
    require(isinstance(html, str), "HTML content must be a string")
    require(len(html) <= MAX_PAGE_CHARS, f"HTML content exceeds {MAX_PAGE_CHARS} character limit")
    require("\x00" not in html, "HTML content contains NUL bytes")

    if sum(1 for seg in html.split("<")[1:] if ">" not in seg) > MAX_UNCLOSED_OPENERS:
        raise ValueError("Malformed HTML: excessive unclosed '<' markup tokens")
    if sum(1 for seg in html.split("<!--")[1:] if "-->" not in seg) > MAX_UNCLOSED_OPENERS:
        raise ValueError("Malformed HTML: excessive unclosed HTML comments")
    if sum(1 for seg in _CDATA_OPEN_RE.split(html)[1:] if "]]>" not in seg) > MAX_UNCLOSED_OPENERS:
        raise ValueError("Malformed HTML: excessive unclosed CDATA sections")
    if sum(1 for seg in html.split("<![")[1:] if "]>" not in seg) > MAX_UNCLOSED_OPENERS:
        raise ValueError("Malformed HTML: excessive unclosed marked sections")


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


def _dense_cosine(u: list[float], v: list[float]) -> float:
    return max(-1.0, min(1.0, math.sumprod(u, v)))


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
    max_iters: int = 50,
    tol: float = 1e-9,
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
    best_norm = -1.0
    for row in x_centered:
        cand = list(row)
        if exclude_v is not None:
            proj = sum(a * b for a, b in zip(cand, exclude_v))
            cand = [a - proj * b for a, b in zip(cand, exclude_v)]
        rnorm = math.sqrt(sum(a * a for a in cand))
        if rnorm > best_norm:
            best_norm = rnorm
            best_row = cand

    if best_row is None or best_norm <= 1e-12:
        return [0.0] * d, [0.0] * n, 0.0

    v = [a / best_norm for a in best_row]
    u = [math.sumprod(row, v) for row in x_centered]
    prev_var = -1.0

    for _ in range(max_iters):
        # w = X_c^T @ u
        w = [0.0] * d
        for i in range(n):
            ui = u[i]
            if ui != 0.0:
                row = x_centered[i]
                for j in range(d):
                    w[j] += row[j] * ui
        if exclude_v is not None:
            proj = math.sumprod(w, exclude_v)
            for j in range(d):
                w[j] -= proj * exclude_v[j]
        wnorm = math.sqrt(math.sumprod(w, w))
        if wnorm <= 1e-12:
            return [0.0] * d, [0.0] * n, 0.0
        v = [val / wnorm for val in w]
        u = [math.sumprod(row, v) for row in x_centered]
        var = math.sumprod(u, u)
        if prev_var >= 0.0 and abs(var - prev_var) <= tol * max(1.0, var):
            break
        prev_var = var

    # Deterministic sign convention: largest-magnitude component of v is positive
    max_idx = max(range(d), key=lambda idx: (abs(v[idx]), -idx))
    if v[max_idx] < 0.0:
        v = [-val for val in v]
        u = [-val for val in u]
    var = math.sumprod(u, u)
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

    means = [sum(matrix[i][j] for i in range(n)) / n for j in range(d)]
    x_centered = [[matrix[i][j] - means[j] for j in range(d)] for i in range(n)]
    total_var = sum(val * val for row in x_centered for val in row)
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

    # Compact TF-IDF matrix (top MAX_PCA_LEXICAL_DIMS terms by total squared weight)
    term_energy: Counter[str] = Counter()
    for vec in tfidf_vecs:
        for term, w in vec.items():
            term_energy[term] += w * w
    top_terms = [t for t, _ in sorted(term_energy.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_PCA_LEXICAL_DIMS]]
    if not top_terms:
        return [[0.0] for _ in range(n)], "bm25_tfidf"
    mat = [[vec.get(term, 0.0) for term in top_terms] for vec in tfidf_vecs]
    return mat, "bm25_tfidf"


def run_semantic_audit(
    pages: list[dict[str, Any]],
    *,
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
    require(len(pages) <= MAX_PAGES, f"pages count ({len(pages)}) exceeds maximum ({MAX_PAGES})")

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

    # 2. Pairwise similarity matrix + diagnostics 1 & 2 (cannibalization & internal-link gaps)
    sim_matrix: list[list[float]] = [[0.0] * n for _ in range(n)]
    for i in range(n):
        sim_matrix[i][i] = 1.0

    cannibalization_pairs: list[dict[str, Any]] = []
    broken_cluster_link_gaps: list[dict[str, Any]] = []
    dense_pairs_scored = 0

    for i in range(n):
        pi = norm_pages[i]
        ui = pi["url"]
        for j in range(i + 1, n):
            pj = norm_pages[j]
            uj = pj["url"]

            tfidf_cos = _sparse_cosine(corpus["tfidf_vecs"][i], corpus["tfidf_vecs"][j])
            bm25_sim = _symmetric_bm25_similarity(corpus, i, j)
            lexical_sim = 0.5 * tfidf_cos + 0.5 * bm25_sim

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

            sim_matrix[i][j] = sim
            sim_matrix[j][i] = sim

            same_category = pi["category"].casefold() == pj["category"].casefold()
            rounded_model_scores = {m: round(s, 4) for m, s in model_scores.items()}

            triggers_cannibal = (
                any(s >= cannibal_th for s in model_scores.values())
                if model_scores
                else (sim >= cannibal_th)
            )
            if triggers_cannibal:
                both_agree: bool | None = (
                    all(s >= cannibal_th for s in model_scores.values())
                    if len(model_scores) >= 2
                    else None
                )
                models_disagree = (not both_agree) if both_agree is not None else False
                same_target = (
                    bool(pi["target_query"])
                    and pi["target_query"].casefold() == pj["target_query"].casefold()
                )
                same_title = bool(pi["title"]) and pi["title"].casefold() == pj["title"].casefold()
                merge_cutoff = min(0.95, cannibal_th + 0.07)
                recommendation = (
                    "MERGE"
                    if (sim >= merge_cutoff or same_target or same_title)
                    else "DIFFERENTIATE"
                )
                cannibalization_pairs.append(
                    {
                        "url_a": ui,
                        "url_b": uj,
                        "title_a": pi["title"],
                        "title_b": pj["title"],
                        "similarity": round(sim, 4),
                        "lexical_similarity": round(lexical_sim, 4),
                        "tfidf_cosine": round(tfidf_cos, 4),
                        "bm25_similarity": round(bm25_sim, 4),
                        "backend": pair_backend,
                        "model_scores": rounded_model_scores,
                        "both_models_agree": both_agree,
                        "models_disagree": models_disagree,
                        "same_category": same_category,
                        "recommendation": recommendation,
                    }
                )

            triggers_link_gap = sim >= link_gap_th
            if triggers_link_gap:
                has_direct_link = (uj in link_graph.get(ui, ())) or (ui in link_graph.get(uj, ()))
                if not has_direct_link:
                    both_agree_gap: bool | None = (
                        all(s >= link_gap_th for s in model_scores.values())
                        if len(model_scores) >= 2
                        else None
                    )
                    models_disagree_gap = (not both_agree_gap) if both_agree_gap is not None else False
                    broken_cluster_link_gaps.append(
                        {
                            "url_a": ui,
                            "url_b": uj,
                            "title_a": pi["title"],
                            "title_b": pj["title"],
                            "similarity": round(sim, 4),
                            "backend": pair_backend,
                            "model_scores": rounded_model_scores,
                            "both_models_agree": both_agree_gap,
                            "models_disagree": models_disagree_gap,
                            "same_category": same_category,
                            "recommendation": "ADD_INTERNAL_LINK",
                        }
                    )

    cannibalization_pairs.sort(key=lambda r: (-r["similarity"], r["url_a"], r["url_b"]))
    broken_cluster_link_gaps.sort(key=lambda r: (-r["similarity"], r["url_a"], r["url_b"]))

    scoring_backend = "dense_vectors" if (vector_models and dense_pairs_scored > 0) else "bm25_tfidf"
    outlier_th = (
        explicit_outlier_th
        if explicit_outlier_th is not None
        else (DEFAULT_DENSE_OUTLIER_THRESHOLD if scoring_backend == "dense_vectors" else DEFAULT_OUTLIER_THRESHOLD)
    )
    stat_outlier_cap = 0.45 if scoring_backend == "dense_vectors" else 0.25

    # 3. Diagnostic 3: Outlier / Siloed Pages (O(|G|^2) precomputed leave-one-out centroid cosine)
    cat_indices: dict[str, list[int]] = defaultdict(list)
    for idx, p in enumerate(norm_pages):
        cat_indices[p["category"].casefold()].append(idx)

    site_avgs: list[float] = []
    for i in range(n):
        if n > 1:
            avg_site = sum(sim_matrix[i][j] for j in range(n) if j != i) / (n - 1)
        else:
            avg_site = 1.0
        site_avgs.append(avg_site)

    # Precompute group kernel totals and row sums in O(|G|^2) for O(1) leave-one-out centroid cosine
    group_cache: dict[str, tuple[float, dict[int, float]]] = {}

    def _get_group_sums(group_key: str, members: list[int]) -> tuple[float, dict[int, float]]:
        cached = group_cache.get(group_key)
        if cached is not None:
            return cached
        row_sums: dict[int, float] = {}
        total_sum = 0.0
        for a in members:
            row_a = sim_matrix[a]
            rs = sum(row_a[b] for b in members)
            row_sums[a] = rs
            total_sum += rs
        group_cache[group_key] = (total_sum, row_sums)
        return total_sum, row_sums

    site_members = list(range(n))
    page_group_keys: list[tuple[str, str, list[int]]] = []
    centroid_sims_raw: list[float] = []
    avg_cats: list[float | None] = []

    for i, p in enumerate(norm_pages):
        cat_key = p["category"].casefold()
        cat_members = cat_indices[cat_key]
        peers = [j for j in cat_members if j != i]
        avg_cat = round(sum(sim_matrix[i][j] for j in peers) / len(peers), 4) if peers else None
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
            s_ii = sim_matrix[i][i]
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

    # 5. Per-page actionable disposition (require model consensus for automatic MERGE_CANDIDATE)
    cannibal_urls: set[str] = set()
    consensus_cannibalization_count = 0
    for pair in cannibalization_pairs:
        if pair.get("both_models_agree") is not False:
            consensus_cannibalization_count += 1
            cannibal_urls.add(pair["url_a"])
            cannibal_urls.add(pair["url_b"])

    link_gap_urls: set[str] = set()
    for gap in broken_cluster_link_gaps:
        link_gap_urls.add(gap["url_a"])
        link_gap_urls.add(gap["url_b"])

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

    return {
        "ok": consensus_cannibalization_count == 0 and len(semantic_outliers) == 0,
        "scoring_backend": scoring_backend,
        "vector_models": model_names,
        "thresholds": {
            "cannibal_threshold": cannibal_th,
            "link_gap_threshold": link_gap_th,
            "fanout_threshold": fanout_th,
            "outlier_threshold": outlier_th,
        },
        "summary": {
            "total_pages": n,
            "cannibalization_pair_count": len(cannibalization_pairs),
            "broken_cluster_link_gap_count": len(broken_cluster_link_gaps),
            "semantic_outlier_count": len(semantic_outliers),
            "anaphora_warning_count": len(anaphora_warnings),
            "fanout_queries_evaluated": total_fanout_queries,
            "fanout_queries_covered": total_fanout_covered,
            "overall_fanout_coverage_pct": overall_fanout_pct,
            "dispositions": {d: disposition_counts.get(d, 0) for d in DISPOSITIONS},
        },
        "pca": {
            "backend": pca_backend,
            "pc1_variance_pct": pca_res["pc1_variance_pct"],
            "pc2_variance_pct": pca_res["pc2_variance_pct"],
            "variance_explained_pct": pca_res["variance_explained_pct"],
            "coordinates": pca_coordinates,
        },
        "cannibalization_pairs": cannibalization_pairs,
        "broken_cluster_link_gaps": broken_cluster_link_gaps,
        "semantic_outliers": semantic_outliers,
        "fanout_coverage": fanout_coverage,
        "anaphora_warnings": anaphora_warnings,
        "pages": pages_out,
    }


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
    cannibal_n = int(summary["cannibalization_pair_count"])
    gaps_n = int(summary["broken_cluster_link_gap_count"])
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
  Cannibalization Pairs: <strong>{cannibal_n}</strong> |
  Link Gaps: <strong>{gaps_n}</strong> |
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
    lines = [
        "# Semantic Cluster, Cannibalization & Fan-Out Coverage Audit",
        "",
        f"- Scoring backend: `{md(report['scoring_backend'])}`",
        f"- Pages analyzed: {s['total_pages']}",
        f"- 2D PCA variance explained: {pca['variance_explained_pct']}% (PC1: {pca['pc1_variance_pct']}%, PC2: {pca['pc2_variance_pct']}%)",
        f"- Cannibalization pairs: {s['cannibalization_pair_count']}",
        f"- Broken cluster internal-link gaps: {s['broken_cluster_link_gap_count']}",
        f"- Semantic outliers: {s['semantic_outlier_count']}",
        f"- Anaphora-weak H2 openings: {s['anaphora_warning_count']}",
    ]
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

    inputs = [p for p in (args.pages, args.vectors, args.fanout, args.links) if p is not None]
    out_files: dict[Path, str] = {}
    if args.json_out:
        out_files[args.json_out] = pretty(report)
    if args.md_out:
        out_files[args.md_out] = render_semantic_audit_markdown(report)
    if args.html_out:
        out_files[args.html_out] = render_semantic_audit_html(report)

    if out_files:
        out_paths = list(out_files.keys())
        distinct(*out_paths)
        in_resolved = {p.resolve() for p in inputs}
        require(
            all(p.resolve() not in in_resolved for p in out_paths),
            "Choose distinct input and output paths",
        )
        publish(out_files)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))
    return 0
