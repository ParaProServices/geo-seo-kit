"""Standalone offline semantic cluster, cannibalization, fan-out passage, and 2D PCA audit for geo-seo-mcp."""

from collections import Counter, defaultdict
import heapq
from html.parser import HTMLParser
import math
from operator import mul
import re
import time
from urllib.parse import urljoin, urlsplit

_MAX_PAGES = 500
_MAX_URL_LEN = 2048
_MAX_TITLE_LEN = 500
_MAX_CATEGORY_LEN = 120
_MAX_PAGE_TEXT_LEN = 100_000
_MAX_PAGE_HTML_LEN = 100_000
_MAX_BATCH_CONTENT_LEN = 2_000_000
_MAX_LINKS_PER_PAGE = 500
_MAX_FANOUT_QUERIES = 50
_MAX_QUERY_LEN = 500
_MAX_VECTOR_MODELS = 4
_MAX_VECTOR_DIMS = 4096
_MAX_UNCLOSED_MARKUP_TOKENS = 64
_MAX_HTML_NESTING = 256
_MAX_PASSAGE_WORDS = 120
_MAX_RETURNED_PAIRS = 200
_SPARSE_EXACT_MAX_DOCS = 64
_SPARSE_MAX_POSTING_OPS = 15_000_000
_SPARSE_TO_DENSE_COST_RATIO = 8
_DENSE_MAX_OPS = 85_000_000
_SIM_MATRIX_BUDGET_SECONDS = 4.0
_SIM_BUDGET_ERROR = "Input exceeds semantic-audit exact compute budget; reduce page count or text length"

if hasattr(math, "sumprod"):
    _dot_seq = math.sumprod
else:

    def _dot_seq(v1, v2):
        return sum(map(mul, v1, v2))

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_WORD_MIN2_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_MD_H2_RE = re.compile(r"^\s{0,3}##\s+(.+?)\s*#*\s*$")
_CDATA_OPEN_RE = re.compile(r"<!\[cdata\[", re.IGNORECASE)
_ANAPHORA_RE = re.compile(r"""^[\s"'“‘(\[]*(It|This|They|That|These|Those)(?:\b|['’])""", re.IGNORECASE)

_VOID_TAGS = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_SKIP_TAGS = frozenset("head script style template noscript svg canvas iframe".split())
_BLOCK_TAGS = frozenset(
    "address article aside blockquote dd div dl dt figcaption figure footer form "
    "h1 h2 h3 h4 h5 h6 header li main nav ol p pre section table td th tr ul".split()
)

_STOPWORDS = frozenset(
    """
    a about above after again against all am an and any are aren as at be because been
    before being below between both but by can cannot could couldn did didn do does doesn
    doing don down during each few for from further had hadn has hasn have haven having he
    her here hers herself him himself his how i if in into is isn it its itself let me more
    most mustn my myself no nor not of off on once only or other ought our ours ourselves
    out over own same shan she should shouldn so some such than that the their theirs them
    themselves then there these they this those through to too under until up very was wasn
    we were weren what when where which while who whom why will with won would wouldn you
    your yours yourself yourselves
    """.split()
)

DISPOSITIONS = (
    "KEEP",
    "MERGE_CANDIDATE",
    "ADD_INTERNAL_LINKS",
    "EXPAND_FANOUT",
    "REWRITE_PASSAGE",
    "ISOLATED_OUTLIER",
)


def _clean_ws(text):
    return " ".join(str(text).split())


def _tokenize(text, *, drop_stopwords=True):
    raw = _WORD_MIN2_RE.findall(str(text).casefold())
    if not drop_stopwords:
        return raw
    filtered = [w for w in raw if w not in _STOPWORDS]
    return filtered if filtered else raw


def _norm_url_key(url, base_url=""):
    raw = str(url or "").strip()
    if not raw:
        return ""
    resolved = raw
    if base_url:
        try:
            sp_raw = urlsplit(raw)
            if not sp_raw.scheme:
                resolved = urljoin(base_url, raw)
        except ValueError:
            resolved = raw
    try:
        sp = urlsplit(resolved)
    except ValueError:
        return resolved.split("#", 1)[0].casefold()
    scheme = sp.scheme.casefold()
    host = (sp.hostname or "").casefold()
    path = sp.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/") or "/"
    if scheme in ("http", "https") and host:
        try:
            port = sp.port
        except ValueError:
            port = None
        default_port = 443 if scheme == "https" else 80
        netloc = f"[{host}]" if ":" in host else host
        if port is not None and port != default_port:
            netloc = f"{netloc}:{port}"
        return f"{scheme}://{netloc}{path}" + (f"?{sp.query}" if sp.query else "")
    return (path + (f"?{sp.query}" if sp.query else "")).casefold()


def _has_excessive_unclosed(segments, closer, limit=_MAX_UNCLOSED_MARKUP_TOKENS):
    unclosed = 0
    for seg in segments:
        if closer not in seg:
            unclosed += 1
            if unclosed > limit:
                return True
    return False


def _screen_hostile_html(html):
    """Fast O(N) pre-screen rejecting oversized or quadratically malformed HTML markup."""
    if len(html) > _MAX_PAGE_HTML_LEN:
        raise ValueError(f"html exceeds maximum length ({_MAX_PAGE_HTML_LEN} characters)")
    if "<" in html and _has_excessive_unclosed(html.split("<")[1:], ">"):
        raise ValueError("Malformed HTML: excessive unclosed '<' markup tokens")
    if "<!--" in html and _has_excessive_unclosed(html.split("<!--")[1:], "-->"):
        raise ValueError("Malformed HTML: excessive unclosed HTML comments")
    if "<![" in html and _has_excessive_unclosed(_CDATA_OPEN_RE.split(html)[1:], "]]>"):
        raise ValueError("Malformed HTML: excessive unclosed CDATA sections")


class _SemanticHtmlParser(HTMLParser):
    """Offline HTML extractor capturing title, H2 sections, paragraph blocks, and links."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self._stack = []
        self._svg_depth = 0
        self._in_title = False
        self._title_buf = []
        self._in_h1 = False
        self._h1_buf = []
        self._in_h2 = False
        self._h2_buf = []
        self._block_buf = []

        self.title = ""
        self.h1 = ""
        self.links = []
        # Each section is {"heading": str, "blocks": list[str]}
        self.sections = [{"heading": "", "blocks": []}]

        try:
            self.feed(html)
            self.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested HTML markup") from exc

    def _is_hidden(self):
        return any(entry[1] for entry in self._stack)

    def _flush_block(self):
        if self._block_buf:
            text = _clean_ws("".join(self._block_buf))
            self._block_buf = []
            if text:
                self.sections[-1]["blocks"].append(text)

    def _flush_title(self):
        if self._in_title:
            self._in_title = False
            text = _clean_ws("".join(self._title_buf))
            self._title_buf = []
            if text and not self.title:
                self.title = text

    def _flush_h1(self):
        if self._in_h1:
            self._in_h1 = False
            text = _clean_ws("".join(self._h1_buf))
            self._h1_buf = []
            if text and not self.h1:
                self.h1 = text
            if text:
                self.sections[-1]["blocks"].append(text)

    def _flush_h2(self):
        if self._in_h2:
            self._in_h2 = False
            text = _clean_ws("".join(self._h2_buf))
            self._h2_buf = []
            if text:
                self.sections.append({"heading": text, "blocks": []})

    def close(self):
        super().close()
        self._flush_title()
        self._flush_h1()
        self._flush_h2()
        self._flush_block()

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        a = {k.lower(): (v or "").strip() for k, v in attrs}
        if t == "svg":
            self._svg_depth += 1

        explicit_hidden = (
            "hidden" in a
            or a.get("aria-hidden", "").lower() == "true"
            or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", a.get("style", ""), re.I))
        )
        parent_hidden = self._is_hidden()

        if t == "title" and self._svg_depth == 0 and not explicit_hidden:
            self._in_title = True
            self._title_buf = []

        hidden = parent_hidden or t in _SKIP_TAGS or explicit_hidden

        if not hidden:
            if t == "a":
                href = a.get("href", "")
                if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                    self.links.append(href)
            if t in _BLOCK_TAGS:
                self._flush_block()
            if t == "h1":
                self._in_h1 = True
                self._h1_buf = []
            elif t == "h2":
                self._in_h2 = True
                self._h2_buf = []
            elif t == "br":
                self._block_buf.append(" ")

        if t not in _VOID_TAGS:
            if len(self._stack) >= _MAX_HTML_NESTING:
                raise ValueError("Excessively nested HTML")
            self._stack.append((t, hidden))

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "svg" and self._svg_depth > 0:
            self._svg_depth -= 1
        if t == "title":
            self._flush_title()
        elif t == "h1":
            self._flush_h1()
        elif t == "h2":
            self._flush_h2()
        elif t in _BLOCK_TAGS:
            self._flush_block()

        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == t:
                del self._stack[i:]
                break

    def handle_data(self, data):
        if self._in_title:
            self._title_buf.append(data)
            return
        if self._is_hidden():
            return
        if self._in_h1:
            self._h1_buf.append(data)
            return
        if self._in_h2:
            self._h2_buf.append(data)
            return
        self._block_buf.append(data)


def _sections_from_plain_text(text):
    """Extract H2 sections and paragraph blocks from plain or Markdown text."""
    sections = [{"heading": "", "blocks": []}]
    cur_lines = []

    def flush():
        if cur_lines:
            joined = _clean_ws(" ".join(cur_lines))
            cur_lines.clear()
            if joined:
                sections[-1]["blocks"].append(joined)

    for raw_line in str(text).splitlines():
        line = raw_line.strip()
        if not line:
            flush()
            continue
        m = _MD_H2_RE.match(raw_line)
        if m:
            flush()
            sections.append({"heading": _clean_ws(m.group(1)), "blocks": []})
            continue
        cur_lines.append(line)
    flush()
    return sections


def _split_sentences(block):
    cleaned = _clean_ws(block)
    if not cleaned:
        return []
    parts = [s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
    return parts if parts else [cleaned]


def _extract_primary_entity(title, h1, target_query):
    """Identify primary entity display string and significant entity tokens for anaphora detection."""
    seed = (target_query or "").strip() or (h1 or "").strip() or (title or "").strip()
    core = re.split(r"\s+[|\u2014\u2013-]\s+", seed, maxsplit=1)[0].strip() if seed else ""
    entity_label = core or seed
    tokens = set(_tokenize(entity_label))
    if not tokens and title:
        tokens = set(_tokenize(title))
    return entity_label, tokens


def _build_passages_and_anaphora(url, sections, entity_label="", entity_tokens=None):
    """Build sentence/H2-boundary-safe passages (never chopping mid-sentence) and detect H2 anaphora."""
    passages = []
    anaphora_warnings = []
    ent_tokens = set(entity_tokens) if entity_tokens else set()
    ent_label_cf = entity_label.casefold() if entity_label else ""

    for sec in sections:
        heading = sec["heading"]
        blocks = sec["blocks"]

        if heading and blocks:
            first_sentences = _split_sentences(blocks[0])
            opening = first_sentences[0] if first_sentences else blocks[0]
            m = _ANAPHORA_RE.match(opening)
            if m:
                pronoun = m.group(1)
                has_entity_phrase = bool(ent_label_cf) and ent_label_cf in opening.casefold()
                opening_tokens = set(_tokenize(opening))
                required_overlap = 1 if len(ent_tokens) <= 2 else 2
                has_entity_tokens = bool(ent_tokens) and len(opening_tokens & ent_tokens) >= required_overlap
                if not has_entity_phrase and not has_entity_tokens:
                    anaphora_warnings.append(
                        {
                            "url": url,
                            "heading": heading,
                            "pronoun": pronoun,
                            "opening_excerpt": opening[:160],
                            "message": (
                                f"H2 section '{heading}' opens with bare pronoun '{pronoun}'; "
                                "replace with an explicit subject/entity so the passage stands alone in RAG retrieval."
                            ),
                        }
                    )

        # Group complete sentences within the section without ever splitting mid-sentence.
        cur_sentences = []
        cur_words = 0
        for block in blocks:
            for sent in _split_sentences(block):
                wcount = len(_WORD_RE.findall(sent))
                if cur_sentences and cur_words + wcount > _MAX_PASSAGE_WORDS:
                    body = " ".join(cur_sentences)
                    passages.append(
                        {
                            "heading": heading,
                            "text": f"{heading}. {body}" if heading else body,
                            "excerpt": body[:200],
                        }
                    )
                    cur_sentences = [sent]
                    cur_words = wcount
                else:
                    cur_sentences.append(sent)
                    cur_words += wcount

        if cur_sentences:
            body = " ".join(cur_sentences)
            passages.append(
                {
                    "heading": heading,
                    "text": f"{heading}. {body}" if heading else body,
                    "excerpt": body[:200],
                }
            )
        elif heading:
            passages.append({"heading": heading, "text": heading, "excerpt": heading[:200]})

    return passages, anaphora_warnings


def _validate_threshold(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number between 0 and 1")
    try:
        fval = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be a finite number between 0 and 1") from exc
    if not math.isfinite(fval) or fval < 0.0 or fval > 1.0:
        raise ValueError(f"{name} must be a finite number between 0 and 1")
    return fval


def _validate_vectors(vectors, pages):
    if not isinstance(vectors, dict) or not vectors:
        raise ValueError("vectors must be a non-empty object mapping model_name -> {url: [floats]}")
    if len(vectors) > _MAX_VECTOR_MODELS:
        raise ValueError(f"vectors supports at most {_MAX_VECTOR_MODELS} models")

    page_urls = [p["url"] for p in pages]
    page_norms = [p["url_norm"] for p in pages]
    norm_to_indices = defaultdict(list)
    for idx, norm in enumerate(page_norms):
        norm_to_indices[norm].append(idx)

    model_names = []
    aligned = {}
    for raw_model, url_map in vectors.items():
        if not isinstance(raw_model, str) or not raw_model.strip() or len(raw_model) > 120:
            raise ValueError("vectors model names must be non-empty strings (<= 120 chars)")
        if not isinstance(url_map, dict) or not url_map:
            raise ValueError(f"vectors['{raw_model}'] must be a non-empty object mapping url -> vector")
        model_name = raw_model.strip()
        if model_name in aligned:
            raise ValueError(f"Duplicate vectors model name: '{model_name}'")

        expected_dim = None
        exact_vecs = {}
        norm_vecs = {}
        for raw_url, vec in url_map.items():
            if not isinstance(raw_url, str) or not raw_url.strip() or len(raw_url) > _MAX_URL_LEN:
                raise ValueError(f"vectors['{model_name}'] contains an invalid URL key")
            if not isinstance(vec, list) or not vec or len(vec) > _MAX_VECTOR_DIMS:
                raise ValueError(
                    f"vectors['{model_name}']['{raw_url}'] must be a list of 1..{_MAX_VECTOR_DIMS} finite numbers"
                )
            if expected_dim is None:
                expected_dim = len(vec)
            elif len(vec) != expected_dim:
                raise ValueError(
                    f"vectors['{model_name}'] has inconsistent dimensions ({len(vec)} != {expected_dim})"
                )
            floats = []
            max_abs = 0.0
            for coord in vec:
                if isinstance(coord, bool) or not isinstance(coord, (int, float)):
                    raise ValueError(f"vectors['{model_name}']['{raw_url}'] contains non-numeric value")
                try:
                    fv = float(coord)
                except OverflowError as exc:
                    raise ValueError(f"vectors['{model_name}']['{raw_url}'] number overflow") from exc
                if not math.isfinite(fv):
                    raise ValueError(f"vectors['{model_name}']['{raw_url}'] contains non-finite number")
                floats.append(fv)
                av = abs(fv)
                if av > max_abs:
                    max_abs = av
            if max_abs > 0.0:
                scaled = [c / max_abs for c in floats]
                norm = math.sqrt(sum(c * c for c in scaled))
                unit = [c / norm for c in scaled]
            else:
                unit = [0.0] * expected_dim
            exact_vecs[raw_url] = unit
            norm_vecs[_norm_url_key(raw_url)] = unit

        page_vecs = []
        matched = 0
        for idx, purl in enumerate(page_urls):
            vec = exact_vecs.get(purl)
            if vec is None:
                vec = norm_vecs.get(page_norms[idx])
            if vec is not None:
                matched += 1
            page_vecs.append(vec)
        if matched == 0:
            raise ValueError(f"vectors['{model_name}'] has no URLs matching any input page")
        model_names.append(model_name)
        aligned[model_name] = page_vecs

    return model_names, aligned


def _build_bm25_tfidf_vectors(docs_tokens, *, drop_unique_when_large=False):
    """Build L2-normalized sparse BM25-TF-IDF vectors with strictly positive smoothed IDF."""
    n_docs = len(docs_tokens)
    df = Counter()
    tfs = []
    lengths = []
    for toks in docs_tokens:
        lengths.append(len(toks))
        counts = Counter(toks)
        tfs.append(counts)
        df.update(counts.keys())
    avgdl = (sum(lengths) / n_docs) if n_docs else 1.0
    if avgdl <= 0.0:
        avgdl = 1.0

    k1 = 1.5
    b = 0.75
    k1_plus = k1 + 1.0
    log_num = n_docs + 1.0
    idf = {
        term: 1.0 + math.log(log_num / (freq + 1.0))
        for term, freq in df.items()
    }

    skip_unique = drop_unique_when_large and n_docs > _SPARSE_EXACT_MAX_DOCS
    sparse_vecs = []
    for tf_counts, dl in zip(tfs, lengths):
        if not tf_counts:
            sparse_vecs.append({})
            continue
        k1_norm = k1 * (1.0 - b + b * dl / avgdl)
        weights = {}
        sq_sum = 0.0
        for term, tf in tf_counts.items():
            w = ((tf * k1_plus) / (tf + k1_norm)) * idf[term]
            if w > 0.0:
                sq_sum += w * w
                if not skip_unique or df[term] >= 2:
                    weights[term] = w
        if sq_sum > 0.0:
            inv_norm = 1.0 / math.sqrt(sq_sum)
            sparse_vecs.append({t: w * inv_norm for t, w in weights.items()})
        else:
            sparse_vecs.append({})
    return sparse_vecs, idf


def _sparse_dot(v1, v2):
    if not v1 or not v2:
        return 0.0
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    total = 0.0
    for k, val in v1.items():
        other = v2.get(k)
        if other is not None:
            total += val * other
    return max(-1.0, min(1.0, total))


def _build_sparse_sim_matrix(sparse_vecs):
    """Build exact symmetric pairwise cosine similarity matrix over sparse unit vectors.

    Never hashes or projects terms: skips df == 1 terms (exact because they cannot
    overlap any other document), selects the faster exact algorithm (sparse
    inverted-index accumulation or dense row dot products), and fails closed with
    ValueError if exact compute or wall-clock budgets are exceeded.
    """
    n = len(sparse_vecs)
    sim_matrix = [[0.0] * n for _ in range(n)]
    for i in range(n):
        sim_matrix[i][i] = 1.0
    if n <= 1:
        return sim_matrix
    if n <= _SPARSE_EXACT_MAX_DOCS:
        for i in range(n):
            vi = sparse_vecs[i]
            row_i = sim_matrix[i]
            for j in range(i + 1, n):
                s = _sparse_dot(vi, sparse_vecs[j])
                row_i[j] = s
                sim_matrix[j][i] = s
        return sim_matrix

    inv = {}
    for idx, vec in enumerate(sparse_vecs):
        for term, w in vec.items():
            inv.setdefault(term, []).append((idx, w))

    df2_inv = {term: postings for term, postings in inv.items() if len(postings) >= 2}
    v_df2 = len(df2_inv)
    if v_df2 == 0:
        return sim_matrix

    n_pairs = n * (n - 1) // 2
    dense_ops = n_pairs * v_df2
    sparse_posting_ops = sum(len(postings) * (len(postings) - 1) // 2 for postings in df2_inv.values())
    deadline = time.monotonic() + _SIM_MATRIX_BUDGET_SECONDS

    sparse_within_budget = sparse_posting_ops <= _SPARSE_MAX_POSTING_OPS
    dense_within_budget = dense_ops <= _DENSE_MAX_OPS

    if sparse_within_budget and (
        sparse_posting_ops * _SPARSE_TO_DENSE_COST_RATIO <= dense_ops or not dense_within_budget
    ):
        # 100% exact sparse inverted-index accumulation.
        # Postings are strictly ascending in doc idx, so iterating i descending and
        # popping (i, wi) leaves exactly the j < i postings for each shared term.
        for i in range(n - 1, -1, -1):
            if (i & 15) == 0 and time.monotonic() > deadline:
                raise ValueError(_SIM_BUDGET_ERROR)
            row_i = sim_matrix[i]
            for term, wi in sparse_vecs[i].items():
                postings = df2_inv.get(term)
                if postings is not None:
                    postings.pop()
                    for j, wj in postings:
                        row_i[j] += wi * wj

        for i in range(n):
            row_i = sim_matrix[i]
            for j in range(i):
                v = row_i[j]
                if v < -1.0:
                    v = -1.0
                elif v > 1.0:
                    v = 1.0
                row_i[j] = v
                sim_matrix[j][i] = v
        return sim_matrix

    if dense_within_budget:
        # 100% exact dense row dot products over all v_df2 columns.
        dense_rows = [[0.0] * v_df2 for _ in range(n)]
        for col, postings in enumerate(df2_inv.values()):
            for idx, w in postings:
                dense_rows[idx][col] = w

        dot = _dot_seq
        for i in range(n):
            if (i & 15) == 0 and time.monotonic() > deadline:
                raise ValueError(_SIM_BUDGET_ERROR)
            ri = dense_rows[i]
            row_i = sim_matrix[i]
            for j in range(i + 1, n):
                v = dot(ri, dense_rows[j])
                if v < -1.0:
                    v = -1.0
                elif v > 1.0:
                    v = 1.0
                row_i[j] = v
                sim_matrix[j][i] = v
        return sim_matrix

    raise ValueError(_SIM_BUDGET_ERROR)


def _dense_dot(v1, v2):
    if v1 is None or v2 is None:
        return 0.0
    total = _dot_seq(v1, v2)
    return max(-1.0, min(1.0, total))


def _power_iteration_top2(gram):
    """Deterministic pure-Python power iteration with deflation for top-2 eigenpairs of PSD Gram matrix."""
    n = len(gram)
    if n <= 1:
        return [0.0] * n, [0.0] * n, 0.0, 0.0, 0.0

    total_var = sum(gram[i][i] for i in range(n))
    if total_var <= 1e-12:
        return [0.0] * n, [0.0] * n, 0.0, 0.0, 0.0

    def _matvec(mat, vec):
        return [sum(map(mul, row, vec)) for row in mat]

    def _orth_mean(vec):
        mean_v = sum(vec) / n
        return [v - mean_v for v in vec]

    def _normalize(vec):
        norm = math.sqrt(sum(v * v for v in vec))
        if norm <= 1e-12:
            return None
        return [v / norm for v in vec]

    def _canonical_sign(vec):
        best_idx = max(range(n), key=lambda idx: abs(vec[idx]))
        if vec[best_idx] < 0.0:
            return [-v for v in vec]
        return vec

    def _find_eigenpair(mat, prev_vec=None):
        seeds = (
            [math.sin(i + 1.0) + 0.5 * math.cos(2.0 * i + 0.5) for i in range(n)],
            [math.cos(1.7 * i + 0.3) - 0.3 * math.sin(3.1 * i + 1.1) for i in range(n)],
            [(1.0 if i == 0 else (-1.0 if i == 1 else 0.0)) for i in range(n)],
        )
        for seed in seeds:
            v = _orth_mean(seed)
            if prev_vec is not None:
                proj = sum(a * b for a, b in zip(v, prev_vec))
                v = [a - proj * b for a, b in zip(v, prev_vec)]
            v = _normalize(v)
            if v is None:
                continue
            for _ in range(80):
                w = _matvec(mat, v)
                w = _orth_mean(w)
                if prev_vec is not None:
                    proj = sum(a * b for a, b in zip(w, prev_vec))
                    w = [a - proj * b for a, b in zip(w, prev_vec)]
                w_norm = _normalize(w)
                if w_norm is None:
                    v = None
                    break
                diff = sum((a - b) * (a - b) for a, b in zip(v, w_norm))
                v = w_norm
                if diff < 1e-16:
                    break
            if v is None:
                continue
            mv = _matvec(mat, v)
            lam = sum(a * b for a, b in zip(v, mv))
            if lam > 1e-12:
                return lam, _canonical_sign(v)
        return 0.0, [0.0] * n

    lam1, u1 = _find_eigenpair(gram)
    if lam1 <= 1e-12:
        return [0.0] * n, [0.0] * n, 0.0, 0.0, 0.0

    # Deflate Gram matrix for PC2
    gram2 = [
        [gram[i][j] - lam1 * u1[i] * u1[j] for j in range(n)]
        for i in range(n)
    ]
    lam2, u2 = _find_eigenpair(gram2, prev_vec=u1)
    if lam2 < 0.0:
        lam2 = 0.0

    s1 = math.sqrt(lam1)
    s2 = math.sqrt(lam2)
    xs = [s1 * val for val in u1]
    ys = [s2 * val for val in u2]

    pc1_pct = round(min(100.0, 100.0 * lam1 / total_var), 2)
    pc2_pct = round(min(100.0 - pc1_pct, 100.0 * lam2 / total_var), 2) if lam2 > 0.0 else 0.0
    var_pct = round(min(100.0, 100.0 * (lam1 + lam2) / total_var), 2)
    return xs, ys, var_pct, pc1_pct, pc2_pct


def _compute_pca_2d(pages, sim_matrix):
    """Compute deterministic 2D PCA over the implicitly double-centered similarity/kernel matrix."""
    n = len(pages)
    if n == 0:
        return {
            "points": [],
            "variance_explained_pct": 0.0,
            "pc1_variance_pct": 0.0,
            "pc2_variance_pct": 0.0,
        }
    if n <= 1:
        xs, ys, var_pct, pc1_pct, pc2_pct = [0.0] * n, [0.0] * n, 0.0, 0.0, 0.0
    else:
        row_means = [sum(row) / n for row in sim_matrix]
        grand_mean = sum(row_means) / n
        total_var = sum(sim_matrix[i][i] for i in range(n)) - n * grand_mean
        if total_var <= 1e-12:
            xs, ys, var_pct, pc1_pct, pc2_pct = [0.0] * n, [0.0] * n, 0.0, 0.0, 0.0
        else:
            def _orth_mean(vec):
                mean_v = sum(vec) / n
                return [v - mean_v for v in vec]

            def _normalize(vec):
                norm = math.sqrt(_dot_seq(vec, vec))
                if norm <= 1e-12:
                    return None
                inv_n = 1.0 / norm
                return [v * inv_n for v in vec]

            def _canonical_sign(vec):
                best_idx = max(range(n), key=lambda idx: abs(vec[idx]))
                if vec[best_idx] < 0.0:
                    return [-v for v in vec]
                return vec

            max_iters = 12 if n > 200 else (40 if n > 100 else 80)
            tol = 1e-8 if n > 200 else (1e-12 if n > 100 else 1e-16)

            def _find_eigenpair(prev_vec=None, prev_lam=0.0):
                seeds = (
                    [math.sin(i + 1.0) + 0.5 * math.cos(2.0 * i + 0.5) for i in range(n)],
                    [math.cos(1.7 * i + 0.3) - 0.3 * math.sin(3.1 * i + 1.1) for i in range(n)],
                    [(1.0 if i == 0 else (-1.0 if i == 1 else 0.0)) for i in range(n)],
                )
                dot = _dot_seq
                for seed in seeds:
                    v = _orth_mean(seed)
                    if prev_vec is not None:
                        proj = dot(v, prev_vec)
                        v = [a - proj * b for a, b in zip(v, prev_vec)]
                    v = _normalize(v)
                    if v is None:
                        continue
                    for _ in range(max_iters):
                        # For any mean-zero vector v, _orth_mean(G @ v) == _orth_mean(S @ v).
                        w = [dot(row, v) for row in sim_matrix]
                        w = _orth_mean(w)
                        if prev_vec is not None:
                            proj = dot(w, prev_vec)
                            w = [a - proj * b for a, b in zip(w, prev_vec)]
                        w_norm = _normalize(w)
                        if w_norm is None:
                            v = None
                            break
                        diff = sum((a - b) * (a - b) for a, b in zip(v, w_norm))
                        v = w_norm
                        if diff < tol:
                            break
                    if v is None:
                        continue
                    mv = [dot(row, v) for row in sim_matrix]
                    lam = dot(v, mv)
                    if prev_vec is not None:
                        proj = dot(v, prev_vec)
                        lam -= prev_lam * proj * proj
                    if lam > 1e-12:
                        return lam, _canonical_sign(v)
                return 0.0, [0.0] * n

            lam1, u1 = _find_eigenpair()
            if lam1 <= 1e-12:
                xs, ys, var_pct, pc1_pct, pc2_pct = [0.0] * n, [0.0] * n, 0.0, 0.0, 0.0
            else:
                lam2, u2 = _find_eigenpair(prev_vec=u1, prev_lam=lam1)
                if lam2 < 0.0:
                    lam2 = 0.0
                s1 = math.sqrt(lam1)
                s2 = math.sqrt(lam2)
                xs = [s1 * val for val in u1]
                ys = [s2 * val for val in u2]
                pc1_pct = round(min(100.0, 100.0 * lam1 / total_var), 2)
                pc2_pct = round(min(100.0 - pc1_pct, 100.0 * lam2 / total_var), 2) if lam2 > 0.0 else 0.0
                var_pct = round(min(100.0, 100.0 * (lam1 + lam2) / total_var), 2)
    return {
        "points": [
            {
                "url": p["url"],
                "title": p["title"],
                "category": p["category"],
                "x": round(xs[i], 4),
                "y": round(ys[i], 4),
            }
            for i, p in enumerate(pages)
        ],
        "variance_explained_pct": var_pct,
        "pc1_variance_pct": pc1_pct,
        "pc2_variance_pct": pc2_pct,
    }


def _score_query_against_passages(query, passages, passage_tokens, idf_map):
    q_tokens = _tokenize(query)
    if not q_tokens:
        return 0.0, "", ""
    q_set = set(q_tokens)
    q_tf = Counter(q_tokens)
    q_weights = {t: tf * idf_map.get(t, 1.5) for t, tf in q_tf.items()}
    q_norm = math.sqrt(sum(w * w for w in q_weights.values()))
    q_unit = {t: w / q_norm for t, w in q_weights.items()} if q_norm > 0.0 else {}

    best_score = 0.0
    best_heading = ""
    best_excerpt = ""
    for passage, p_toks in zip(passages, passage_tokens):
        if not p_toks:
            continue
        p_set = set(p_toks)
        overlap = len(q_set & p_set)
        if overlap == 0:
            continue
        recall = overlap / len(q_set)
        p_tf = Counter(p_toks)
        p_weights = {t: (1.0 + math.log(tf)) * idf_map.get(t, 1.5) for t, tf in p_tf.items()}
        p_norm = math.sqrt(sum(w * w for w in p_weights.values()))
        cos = 0.0
        if p_norm > 0.0 and q_unit:
            cos = sum(q_unit[t] * (p_weights[t] / p_norm) for t in q_unit if t in p_weights)
        score = 0.5 * recall + 0.5 * max(0.0, min(1.0, cos))
        if score > best_score:
            best_score = score
            best_heading = passage["heading"]
            best_excerpt = passage["excerpt"]
    return best_score, best_heading, best_excerpt


def audit_semantic_clusters(
    pages,
    vectors=None,
    cannibal_threshold=0.85,
    link_gap_threshold=0.65,
    fanout_threshold=0.25,
    include_pca=True,
):
    """Audit site pages offline for semantic cannibalization, link gaps, outliers, fan-out coverage, and 2D PCA."""
    if not isinstance(pages, list) or not pages or len(pages) > _MAX_PAGES:
        raise ValueError(f"pages must be a list of 1..{_MAX_PAGES} page objects")
    if not isinstance(include_pca, bool):
        raise ValueError("include_pca must be a boolean")

    cannibal_t = _validate_threshold(cannibal_threshold, "cannibal_threshold")
    link_gap_t = _validate_threshold(link_gap_threshold, "link_gap_threshold")
    fanout_t = _validate_threshold(fanout_threshold, "fanout_threshold")

    total_content_chars = 0
    parsed_pages = []
    seen_url_norms = set()
    for idx, item in enumerate(pages):
        if not isinstance(item, dict):
            raise ValueError(f"pages[{idx}] must be an object")
        raw_url = item.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip() or len(raw_url) > _MAX_URL_LEN:
            raise ValueError(f"pages[{idx}].url must be a non-empty string (<= {_MAX_URL_LEN} chars)")
        url = raw_url.strip()

        raw_title = item.get("title")
        if raw_title is not None:
            if not isinstance(raw_title, str) or len(raw_title) > _MAX_TITLE_LEN:
                raise ValueError(f"pages[{idx}].title must be a string (<= {_MAX_TITLE_LEN} chars)")
            title = _clean_ws(raw_title)
        else:
            title = ""

        raw_cat = item.get("category")
        if raw_cat is not None:
            if not isinstance(raw_cat, str) or len(raw_cat) > _MAX_CATEGORY_LEN:
                raise ValueError(f"pages[{idx}].category must be a string (<= {_MAX_CATEGORY_LEN} chars)")
            category = _clean_ws(raw_cat) or None
        else:
            category = None

        raw_text = item.get("text")
        if raw_text is not None:
            if not isinstance(raw_text, str) or len(raw_text) > _MAX_PAGE_TEXT_LEN:
                raise ValueError(f"pages[{idx}].text must be a string (<= {_MAX_PAGE_TEXT_LEN} chars)")
            total_content_chars += len(raw_text)

        raw_html = item.get("html")
        if raw_html is not None:
            if not isinstance(raw_html, str) or len(raw_html) > _MAX_PAGE_HTML_LEN:
                raise ValueError(f"pages[{idx}].html must be a string (<= {_MAX_PAGE_HTML_LEN} chars)")
            total_content_chars += len(raw_html)

        if total_content_chars > _MAX_BATCH_CONTENT_LEN:
            raise ValueError(
                f"Total text/html batch size exceeds maximum ({_MAX_BATCH_CONTENT_LEN} characters)"
            )

        raw_links = item.get("links")
        explicit_links = []
        if raw_links is not None:
            if not isinstance(raw_links, list) or len(raw_links) > _MAX_LINKS_PER_PAGE:
                raise ValueError(f"pages[{idx}].links must be a list of at most {_MAX_LINKS_PER_PAGE} strings")
            for l_idx, lk in enumerate(raw_links):
                if not isinstance(lk, str) or not lk.strip() or len(lk) > _MAX_URL_LEN:
                    raise ValueError(f"pages[{idx}].links[{l_idx}] must be a non-empty string")
                explicit_links.append(lk.strip())

        raw_tq = item.get("target_query")
        if raw_tq is not None:
            if not isinstance(raw_tq, str) or len(raw_tq) > _MAX_QUERY_LEN:
                raise ValueError(f"pages[{idx}].target_query must be a string (<= {_MAX_QUERY_LEN} chars)")
            target_query = _clean_ws(raw_tq) or None
        else:
            target_query = None

        raw_fq = item.get("fanout_queries")
        fanout_queries = []
        if raw_fq is not None:
            if not isinstance(raw_fq, list) or len(raw_fq) > _MAX_FANOUT_QUERIES:
                raise ValueError(
                    f"pages[{idx}].fanout_queries must be a list of at most {_MAX_FANOUT_QUERIES} strings"
                )
            for q_idx, q in enumerate(raw_fq):
                if not isinstance(q, str) or not q.strip() or len(q) > _MAX_QUERY_LEN:
                    raise ValueError(
                        f"pages[{idx}].fanout_queries[{q_idx}] must be a non-empty string (<= {_MAX_QUERY_LEN} chars)"
                    )
                fanout_queries.append(_clean_ws(q))

        html_links = []
        html_h1 = ""
        sections = []
        if raw_html is not None and raw_html.strip():
            _screen_hostile_html(raw_html)
            parsed_html = _SemanticHtmlParser(raw_html)
            html_h1 = parsed_html.h1
            if not title:
                title = parsed_html.title or parsed_html.h1
            html_links = parsed_html.links
            sections.extend(parsed_html.sections)
        if raw_text is not None and raw_text.strip():
            sections.extend(_sections_from_plain_text(raw_text))

        entity_label, entity_tokens = _extract_primary_entity(title, html_h1, target_query)
        if not title:
            title = url

        passages, page_anaphora = _build_passages_and_anaphora(
            url, sections, entity_label=entity_label, entity_tokens=entity_tokens
        )
        body_text = " ".join(p["text"] for p in passages)
        # Weight title 2x for lexical topic signal; exclude category label so misfiled outliers are not masked
        doc_tokens = _tokenize(f"{title} {title} {body_text}")

        url_norm = _norm_url_key(url)
        if url_norm in seen_url_norms:
            raise ValueError(f"Duplicate normalized page URL: {url!r}")
        seen_url_norms.add(url_norm)
        link_norms = set()
        for lk in explicit_links + html_links:
            ln = _norm_url_key(lk, base_url=url)
            if ln and ln != url_norm:
                link_norms.add(ln)

        parsed_pages.append(
            {
                "url": url,
                "url_norm": url_norm,
                "title": title,
                "category": category,
                "target_query": target_query,
                "fanout_queries": fanout_queries,
                "link_norms": link_norms,
                "passages": passages,
                "anaphora_warnings": page_anaphora,
                "tokens": doc_tokens,
            }
        )

    n = len(parsed_pages)
    sparse_vecs, idf_map = _build_bm25_tfidf_vectors(
        [p["tokens"] for p in parsed_pages],
        drop_unique_when_large=(vectors is None),
    )

    vector_models = []
    aligned_vectors = None
    if vectors is not None:
        vector_models, aligned_vectors = _validate_vectors(vectors, parsed_pages)
        backend = "vectors"
    else:
        backend = "tfidf_bm25"

    # Compute pairwise similarity matrix & per-model similarities
    pair_model_scores = {}
    if backend == "vectors":
        sim_matrix = [[0.0] * n for _ in range(n)]
        for i in range(n):
            sim_matrix[i][i] = 1.0
            for j in range(i + 1, n):
                m_scores = {}
                for mname in vector_models:
                    vi = aligned_vectors[mname][i]
                    vj = aligned_vectors[mname][j]
                    if vi is not None and vj is not None:
                        m_scores[mname] = _dense_dot(vi, vj)
                if m_scores:
                    sim = sum(m_scores.values()) / len(m_scores)
                else:
                    sim = _sparse_dot(sparse_vecs[i], sparse_vecs[j])
                pair_model_scores[(i, j)] = m_scores
                sim_matrix[i][j] = sim
                sim_matrix[j][i] = sim
    else:
        sim_matrix = _build_sparse_sim_matrix(sparse_vecs)

    url_norms = [p["url_norm"] for p in parsed_pages]
    link_norms_list = [p["link_norms"] for p in parsed_pages]
    sorted_urls = sorted({p["url"] for p in parsed_pages})
    url_rank = {u: r for r, u in enumerate(sorted_urls)}
    page_url_rank = [url_rank[p["url"]] for p in parsed_pages]

    cannibal_heap = []
    cannibal_total = 0
    consensus_pair_count = 0
    consensus_cannibal_indices = set()
    gap_heap = []
    gap_total = 0
    link_gap_indices = set()

    is_dual = backend == "vectors" and len(vector_models) >= 2
    min_pair_threshold = min(cannibal_t, link_gap_t)
    for i in range(n):
        row_i = sim_matrix[i]
        u_norm_i = url_norms[i]
        links_i = link_norms_list[i]
        neg_rank_i = -page_url_rank[i]
        for j in range(i + 1, n):
            sim = row_i[j]
            if not is_dual and sim < min_pair_threshold:
                continue

            if is_dual:
                m_scores = pair_model_scores.get((i, j), {})
                if m_scores:
                    triggers_cannibal = any(s >= cannibal_t for s in m_scores.values())
                    both_agree = (
                        len(m_scores) == len(vector_models)
                        and all(s >= cannibal_t for s in m_scores.values())
                    )
                else:
                    triggers_cannibal = sim >= cannibal_t
                    both_agree = None
            else:
                triggers_cannibal = sim >= cannibal_t
                both_agree = None

            triggers_gap_sim = sim >= link_gap_t
            if not triggers_cannibal and not triggers_gap_sim:
                continue

            linked = (url_norms[j] in links_i) or (u_norm_i in link_norms_list[j])
            sim_r = round(sim, 4)

            if triggers_cannibal:
                cannibal_total += 1
                if (both_agree is True) or (both_agree is None):
                    consensus_pair_count += 1
                    consensus_cannibal_indices.add(i)
                    consensus_cannibal_indices.add(j)
                if len(cannibal_heap) < _MAX_RETURNED_PAIRS or sim_r >= cannibal_heap[0][0]:
                    cand = (sim_r, neg_rank_i, -page_url_rank[j], i, j, both_agree, linked)
                    if len(cannibal_heap) < _MAX_RETURNED_PAIRS:
                        heapq.heappush(cannibal_heap, cand)
                    elif cand > cannibal_heap[0]:
                        heapq.heapreplace(cannibal_heap, cand)

            if triggers_gap_sim and not linked:
                gap_total += 1
                link_gap_indices.add(i)
                link_gap_indices.add(j)
                if len(gap_heap) < _MAX_RETURNED_PAIRS or sim_r >= gap_heap[0][0]:
                    cand = (sim_r, neg_rank_i, -page_url_rank[j], i, j)
                    if len(gap_heap) < _MAX_RETURNED_PAIRS:
                        heapq.heappush(gap_heap, cand)
                    elif cand > gap_heap[0]:
                        heapq.heapreplace(gap_heap, cand)

    cannibalization_pairs = []
    for sim_r, _nri, _nrj, i, j, both_agree, linked in cannibal_heap:
        entry = {
            "url_a": parsed_pages[i]["url"],
            "url_b": parsed_pages[j]["url"],
            "title_a": parsed_pages[i]["title"],
            "title_b": parsed_pages[j]["title"],
            "similarity": sim_r,
            "both_models_agree": both_agree,
            "models_disagree": (not both_agree) if both_agree is not None else False,
            "linked": linked,
        }
        if backend == "vectors":
            m_scores = pair_model_scores.get((i, j), {})
            entry["model_similarities"] = {m: round(s, 4) for m, s in m_scores.items()}
        cannibalization_pairs.append(entry)

    broken_cluster_link_gaps = [
        {
            "url_a": parsed_pages[i]["url"],
            "url_b": parsed_pages[j]["url"],
            "title_a": parsed_pages[i]["title"],
            "title_b": parsed_pages[j]["title"],
            "similarity": sim_r,
            "same_category": (
                parsed_pages[i]["category"] is not None
                and parsed_pages[i]["category"] == parsed_pages[j]["category"]
            ),
            "recommendation": (
                f"Add an internal link between {parsed_pages[i]['url']} "
                f"and {parsed_pages[j]['url']} to reinforce cluster authority."
            ),
        }
        for sim_r, _nri, _nrj, i, j in gap_heap
    ]

    cannibalization_pairs.sort(key=lambda r: (-r["similarity"], r["url_a"], r["url_b"]))
    broken_cluster_link_gaps.sort(key=lambda r: (-r["similarity"], r["url_a"], r["url_b"]))

    # Leave-one-out centroid similarity for semantic outlier detection (O(N^2) precomputed group sums)
    cat_groups = defaultdict(list)
    for idx, p in enumerate(parsed_pages):
        if p["category"]:
            cat_groups[p["category"]].append(idx)

    group_cache = {}
    all_members = list(range(n))

    def _get_group_sums(group_key, members):
        cached = group_cache.get(group_key)
        if cached is not None:
            return cached
        if group_key == ("site", None):
            row_sums = {i: sum(sim_matrix[i]) for i in members}
        else:
            row_sums = {i: sum(sim_matrix[i][b] for b in members) for i in members}
        total_sum = sum(row_sums.values())
        cached = (total_sum, row_sums)
        group_cache[group_key] = cached
        return cached

    centroid_sims = [None] * n
    centroid_scopes = [None] * n
    group_members_for_page = {}

    for idx, p in enumerate(parsed_pages):
        cat = p["category"]
        if cat and len(cat_groups[cat]) >= 3:
            members = cat_groups[cat]
            scope = "category"
            group_key = ("category", cat)
        elif n >= 3:
            members = all_members
            scope = "site"
            group_key = ("site", None)
        else:
            continue
        # Cosine similarity to leave-one-out centroid using kernel identity in O(1) per page:
        # num = sum_{k in G, k != i} M[i][k] = R_G[i] - M[i][i]
        # denom_sq = sum_{a,b in G \ {i}} M[a][b] = S_G - 2 * R_G[i] + M[i][i]
        total_sum, row_sums = _get_group_sums(group_key, members)
        self_sim = sim_matrix[idx][idx]
        row_sum = row_sums[idx]
        num = row_sum - self_sim
        denom_sq = total_sum - 2.0 * row_sum + self_sim
        csim = (num / math.sqrt(denom_sq)) if denom_sq > 1e-12 else 0.0
        csim = max(-1.0, min(1.0, csim))
        centroid_sims[idx] = csim
        centroid_scopes[idx] = scope
        group_members_for_page[idx] = members

    abs_outlier_floor = 0.15 if backend == "vectors" else 0.08
    stat_outlier_cap = 0.45 if backend == "vectors" else 0.25
    semantic_outliers = []
    outlier_indices = set()
    for idx, csim in enumerate(centroid_sims):
        if csim is None:
            continue
        members = group_members_for_page[idx]
        group_vals = [centroid_sims[m] for m in members if centroid_sims[m] is not None]
        gmean = sum(group_vals) / len(group_vals) if group_vals else 0.0
        gvar = sum((v - gmean) ** 2 for v in group_vals) / len(group_vals) if group_vals else 0.0
        gstd = math.sqrt(gvar)
        is_outlier = (csim < abs_outlier_floor) or (
            gstd > 0.05 and csim < gmean - 1.25 * gstd and csim < stat_outlier_cap
        )
        if is_outlier:
            outlier_indices.add(idx)
            scope = centroid_scopes[idx]
            semantic_outliers.append(
                {
                    "url": parsed_pages[idx]["url"],
                    "title": parsed_pages[idx]["title"],
                    "category": parsed_pages[idx]["category"],
                    "centroid_scope": scope,
                    "centroid_similarity": round(csim, 4),
                    "group_mean_similarity": round(gmean, 4),
                    "reason": (
                        f"Low cosine similarity ({csim:.2f}) to {scope} centroid "
                        f"(group mean {gmean:.2f})."
                    ),
                }
            )
    semantic_outliers.sort(key=lambda r: (r["centroid_similarity"], r["url"]))

    # Fan-out passage coverage & H2 anaphora warnings
    all_covered = []
    all_missing = []
    all_anaphora = []
    fanout_pages = []
    expand_fanout_indices = set()
    anaphora_indices = set()

    for idx, p in enumerate(parsed_pages):
        p_anaphora = p["anaphora_warnings"]
        if p_anaphora:
            anaphora_indices.add(idx)
            all_anaphora.extend(p_anaphora)

        queries = list(p["fanout_queries"])
        if not queries and p["target_query"]:
            queries = [p["target_query"]]

        passages = p["passages"]
        passage_tokens = [_tokenize(psg["text"]) for psg in passages] if queries else []

        page_cov = []
        page_miss = []
        for q in queries:
            best_score, best_heading, best_excerpt = _score_query_against_passages(
                q, passages, passage_tokens, idf_map
            )
            if best_score >= fanout_t:
                rec = {
                    "url": p["url"],
                    "query": q,
                    "best_score": round(best_score, 4),
                    "best_heading": best_heading or None,
                    "passage_excerpt": best_excerpt,
                }
                page_cov.append(rec)
                all_covered.append(rec)
            else:
                rec = {
                    "url": p["url"],
                    "query": q,
                    "best_score": round(best_score, 4),
                }
                page_miss.append(rec)
                all_missing.append(rec)

        if page_miss:
            expand_fanout_indices.add(idx)

        q_total = len(queries)
        fanout_pages.append(
            {
                "url": p["url"],
                "passage_count": len(passages),
                "total_queries": q_total,
                "covered_queries": page_cov,
                "missing_queries": page_miss,
                "coverage_pct": round(100.0 * len(page_cov) / q_total, 1) if q_total else None,
                "anaphora_warnings": p_anaphora,
            }
        )

    total_fq = len(all_covered) + len(all_missing)
    overall_fanout_pct = round(100.0 * len(all_covered) / total_fq, 1) if total_fq else None

    fanout_coverage = {
        "total_queries": total_fq,
        "covered_count": len(all_covered),
        "missing_count": len(all_missing),
        "coverage_pct": overall_fanout_pct,
        "covered_queries": all_covered,
        "missing_queries": all_missing,
        "anaphora_warnings": all_anaphora,
        "pages": fanout_pages,
    }

    pca_2d = _compute_pca_2d(parsed_pages, sim_matrix) if include_pca else None

    # Per-page dispositions
    dispositions = []
    disp_counts = {d: 0 for d in DISPOSITIONS}
    for idx, p in enumerate(parsed_pages):
        triggered = []
        reasons = []
        if idx in consensus_cannibal_indices:
            triggered.append("MERGE_CANDIDATE")
            reasons.append("High semantic overlap with another page (>= cannibal_threshold).")
        if idx in outlier_indices:
            triggered.append("ISOLATED_OUTLIER")
            reasons.append("Low semantic similarity to category/site centroid.")
        if idx in expand_fanout_indices:
            triggered.append("EXPAND_FANOUT")
            reasons.append("One or more fan-out queries lack passage coverage.")
        if idx in anaphora_indices:
            triggered.append("REWRITE_PASSAGE")
            reasons.append("H2 opening starts with a context-dependent bare pronoun.")
        if idx in link_gap_indices:
            triggered.append("ADD_INTERNAL_LINKS")
            reasons.append("Semantically close sibling page has no internal link.")

        primary = triggered[0] if triggered else "KEEP"
        secondary = triggered[1:] if len(triggered) > 1 else []
        if primary == "KEEP":
            reasons.append("No cannibalization, link gap, outlier, or passage issues detected.")
        disp_counts[primary] += 1
        dispositions.append(
            {
                "url": p["url"],
                "title": p["title"],
                "category": p["category"],
                "disposition": primary,
                "secondary_actions": secondary,
                "reasons": reasons,
                "centroid_similarity": round(centroid_sims[idx], 4) if centroid_sims[idx] is not None else None,
            }
        )

    return {
        "ok": consensus_pair_count == 0 and len(semantic_outliers) == 0,
        "backend": backend,
        "vector_models": vector_models,
        "thresholds": {
            "cannibal_threshold": cannibal_t,
            "link_gap_threshold": link_gap_t,
            "fanout_threshold": fanout_t,
        },
        "cannibalization_pairs": cannibalization_pairs,
        "cannibalization_pairs_total": cannibal_total,
        "cannibalization_pairs_truncated": cannibal_total > len(cannibalization_pairs),
        "broken_cluster_link_gaps": broken_cluster_link_gaps,
        "broken_cluster_link_gaps_total": gap_total,
        "broken_cluster_link_gaps_truncated": gap_total > len(broken_cluster_link_gaps),
        "semantic_outliers": semantic_outliers,
        "fanout_coverage": fanout_coverage,
        "anaphora_warnings": all_anaphora,
        "pca_2d": pca_2d,
        "dispositions": dispositions,
        "summary": {
            "total_pages": n,
            "cannibalization_pair_count": cannibal_total,
            "consensus_cannibalization_pair_count": consensus_pair_count,
            "broken_cluster_link_gap_count": gap_total,
            "semantic_outlier_count": len(semantic_outliers),
            "anaphora_warning_count": len(all_anaphora),
            "fanout_coverage_pct": overall_fanout_pct,
            "disposition_counts": disp_counts,
        },
    }
