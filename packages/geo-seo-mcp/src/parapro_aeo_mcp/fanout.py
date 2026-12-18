"""Self-contained offline Query Fan-Out Funnel Analyzer for geo-seo-mcp."""

from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import Any
from urllib.parse import urlsplit

Report = dict[str, Any]

VALID_BUCKETS = (
    "NOT_IN_FANOUT",
    "IN_FANOUT_NOT_PULLED",
    "PULLED_NOT_CITED",
    "CITED",
)

MODIFIER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pricing", re.compile(r"\b(?:pricing|price|prices|cost|costs|fee|fees|plans?|tiers?)\b", re.I)),
    ("official", re.compile(r"\b(?:official|homepage|website|site:|docs|documentation)\b", re.I)),
    ("vs", re.compile(r"\b(?:vs\.?|versus|compare|comparison|compared\s+to)\b", re.I)),
    ("alternatives", re.compile(r"\b(?:alternatives?|competitors?|instead\s+of|similar\s+to|replace)\b", re.I)),
    ("reviews", re.compile(r"\b(?:reviews?|ratings?|trustpilot|g2|capterra|reddit|worth\s+it|legit)\b", re.I)),
    ("best", re.compile(r"\b(?:best|top|recommended|leading)\b", re.I)),
    ("how_to", re.compile(r"\b(?:how\s+to|guide|tutorial|steps|walkthrough)\b", re.I)),
)

_HOST_IN_TEXT_RE = re.compile(
    r"(?:site:)?\b([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)\b",
    re.I,
)
_VS_SPLIT_RE = re.compile(r"\b(?:vs\.?|versus)\b", re.I)
_ALT_TARGET_RE = re.compile(
    r"(?:\balternatives?\s+to\s+([a-z0-9][a-z0-9.\- ]{1,40})|\b([a-z0-9][a-z0-9.\-]{1,30})\s+(?:alternatives?|competitors?)\b)",
    re.I,
)
_NUMBERED_ITEM_RE = re.compile(r"(?m)^\s*(\d+)[.)]\s+(.+)$")
_BULLET_ITEM_RE = re.compile(r"(?m)^\s*[-*•]\s+(.+)$")

_GENERIC_DOMAINS = frozenset(
    {
        "reddit.com",
        "youtube.com",
        "wikipedia.org",
        "g2.com",
        "capterra.com",
        "trustpilot.com",
        "github.com",
        "linkedin.com",
        "medium.com",
        "forbes.com",
        "quora.com",
        "x.com",
        "twitter.com",
        "news.ycombinator.com",
        "stackoverflow.com",
        "google.com",
        "bing.com",
        "amazon.com",
        "apple.com",
        "microsoft.com",
        "techradar.com",
        "pcmag.com",
        "zapier.com",
    }
)

_GENERIC_QUERY_TOKENS = frozenset(
    {
        "best",
        "top",
        "free",
        "paid",
        "cheap",
        "pricing",
        "price",
        "cost",
        "official",
        "website",
        "review",
        "reviews",
        "alternative",
        "alternatives",
        "competitor",
        "competitors",
        "compare",
        "comparison",
        "tool",
        "tools",
        "software",
        "platform",
        "app",
        "apps",
        "service",
        "services",
        "guide",
        "2024",
        "2025",
        "2026",
        "2027",
        "for",
        "the",
        "and",
        "with",
        "how",
        "what",
        "which",
        "is",
        "are",
        "to",
        "of",
        "in",
        "on",
        "a",
        "an",
    }
)

_RECOGNIZED_TRACE_KEYS = frozenset(
    {
        "prompt",
        "user_prompt",
        "engine",
        "model",
        "queries",
        "fanout_queries",
        "fan_out_queries",
        "search_model_queries",
        "search_result_groups",
        "pulled_urls",
        "opened_urls",
        "search_results",
        "results",
        "content_references",
        "cited_urls",
        "citations",
        "answer",
        "answer_text",
        "response",
        "response_text",
        "recommendations",
        "output",
        "candidates",
        "groundingMetadata",
        "grounding_metadata",
        "content",
        "messages",
        "mapping",
        "metadata",
    }
)

_BUCKET_ACTIONS: dict[str, str] = {
    "NOT_IN_FANOUT": (
        "Build third-party authority mentions, publish verifiable datasets, earn independent reviews, "
        "and ship a dedicated job-to-be-done page so models include your brand in fan-out queries."
    ),
    "IN_FANOUT_NOT_PULLED": (
        "Fix official /pricing and core product pages in plain SSR text matching exact fan-out language, "
        "and test the exact fan-out queries in Google and Bing to resolve indexation or ranking gaps."
    ),
    "PULLED_NOT_CITED": (
        "Add honest head-to-head comparison pages against co-searched competitors and strengthen "
        "structured BLUF answer blocks and verifiable facts on pulled pages so models cite rather than skip them."
    ),
    "CITED": (
        "Protect citation share by keeping cited pages fresh and verifiable, and strengthen top-of-answer "
        "differentiators and comparison proof."
    ),
    "UNSPECIFIED": (
        "Supply brand and/or domain to classify brand performance across NOT_IN_FANOUT, "
        "IN_FANOUT_NOT_PULLED, PULLED_NOT_CITED, and CITED."
    ),
}


def _clean_space(text: str) -> str:
    return " ".join(text.split()).strip()


def _normalize_host(raw: str) -> str:
    s = raw.strip().lower()
    if not s:
        return ""
    if "://" in s or "/" in s or " " in s or s.startswith("["):
        try:
            sp = urlsplit(s if "://" in s else f"https://{s}")
            host = (sp.hostname or "").lower()
        except ValueError:
            return ""
    elif s.count(":") > 1:
        host = s
    elif ":" in s:
        host = s.split(":", 1)[0]
    else:
        host = s
    if host.startswith("www."):
        host = host[4:]
    return host.rstrip(".")


def _normalize_url(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""
    try:
        sp = urlsplit(s)
        sp_port = sp.port
    except ValueError:
        return ""
    if sp.scheme.lower() not in ("http", "https") or not sp.hostname:
        return ""
    host = sp.hostname.lower()
    host_fmt = f"[{host}]" if ":" in host else host
    port = (
        f":{sp_port}"
        if sp_port
        and not ((sp.scheme.lower() == "https" and sp_port == 443) or (sp.scheme.lower() == "http" and sp_port == 80))
        else ""
    )
    path = sp.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{sp.query}" if sp.query else ""
    return f"{sp.scheme.lower()}://{host_fmt}{port}{path}{query}"


def _url_host(url: str) -> str:
    return _normalize_host(urlsplit(url).hostname or "")


def _extract_url_list(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        u = _normalize_url(value)
        if u:
            out.append(u)
    elif isinstance(value, dict):
        for key in ("url", "uri", "href", "link"):
            u = _normalize_url(value.get(key))
            if u:
                out.append(u)
        if isinstance(value.get("metadata"), dict):
            out.extend(_extract_url_list(value["metadata"]))
        for nested_key in ("items", "entries", "results", "sources", "safe_urls"):
            if nested_key in value:
                out.extend(_extract_url_list(value[nested_key]))
    elif isinstance(value, list):
        for item in value:
            out.extend(_extract_url_list(item))
    return out


def _extract_query_list(value: Any, label: str = "queries") -> list[str]:
    if value is None:
        return []
    out: list[str] = []
    if isinstance(value, str):
        q = _clean_space(value)
        if q:
            out.append(q)
        return out
    if isinstance(value, dict):
        if "queries" in value:
            return _extract_query_list(value["queries"], label)
        for key in ("query", "q", "text", "search_query"):
            if isinstance(value.get(key), str):
                q = _clean_space(value[key])
                if q:
                    out.append(q)
                return out
        return out
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                q = _clean_space(item)
                if q:
                    out.append(q)
            elif isinstance(item, dict):
                out.extend(_extract_query_list(item, label))
            else:
                raise ValueError(f"Invalid query entry in {label}: expected string or object")
        return out
    raise ValueError(f"Invalid {label}: expected list, object, or string")


def _extract_text_parts(value: Any) -> list[str]:
    if isinstance(value, str):
        t = value.strip()
        return [t] if t else []
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            parts.extend(_extract_text_parts(item))
        return parts
    if isinstance(value, dict):
        parts = []
        for key in ("text", "answer", "answer_text", "name", "title", "summary"):
            if isinstance(value.get(key), str) and value[key].strip():
                parts.append(value[key].strip())
        if "parts" in value:
            parts.extend(_extract_text_parts(value["parts"]))
        return parts
    return []


def _dedupe_preserve(items: list[str], *, case_insensitive: bool = False) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold() if case_insensitive else item
        if item and key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _detect_and_parse_trace(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"Trace #{idx} must be a JSON object")
    if not (set(raw.keys()) & _RECOGNIZED_TRACE_KEYS):
        raise ValueError(f"Trace #{idx} does not match any supported fan-out trace format")

    prompt = ""
    for pkey in ("prompt", "user_prompt"):
        if isinstance(raw.get(pkey), str) and raw[pkey].strip():
            prompt = _clean_space(raw[pkey])
            break
    if not prompt and isinstance(raw.get("input"), str) and raw["input"].strip():
        prompt = _clean_space(raw["input"])

    queries: list[str] = []
    pulled_urls: list[str] = []
    cited_urls: list[str] = []
    answer_chunks: list[str] = []
    fmt = "normalized"
    engine = str(raw.get("engine") or "").strip().lower()

    if isinstance(raw.get("output"), list):
        fmt = "openai_responses"
        if not engine:
            engine = "openai_responses"
        for item in raw["output"]:
            if not isinstance(item, dict):
                continue
            itype = str(item.get("type") or "")
            if itype == "web_search_call":
                action = item.get("action") if isinstance(item.get("action"), dict) else {}
                queries.extend(_extract_query_list(action.get("query"), "web_search_call.action.query"))
                queries.extend(_extract_query_list(action.get("queries"), "web_search_call.action.queries"))
                queries.extend(_extract_query_list(item.get("query"), "web_search_call.query"))
                queries.extend(_extract_query_list(item.get("queries"), "web_search_call.queries"))
                if "sources" in action:
                    pulled_urls.extend(_extract_url_list(action["sources"]))
                if action.get("url"):
                    pulled_urls.extend(_extract_url_list(action["url"]))
            elif itype == "message":
                raw_content = item.get("content")
                if raw_content is None:
                    content_blocks = []
                elif isinstance(raw_content, list):
                    content_blocks = raw_content
                else:
                    raise ValueError(f"Trace #{idx} output.message.content must be a list")
                for block in content_blocks:
                    if not isinstance(block, dict):
                        continue
                    btype = str(block.get("type") or "")
                    if btype in ("output_text", "text"):
                        if isinstance(block.get("text"), str) and block["text"].strip():
                            answer_chunks.append(block["text"].strip())
                        raw_annotations = block.get("annotations")
                        if raw_annotations is None:
                            annotations = []
                        elif isinstance(raw_annotations, list):
                            annotations = raw_annotations
                        else:
                            raise ValueError(f"Trace #{idx} output.message.content.annotations must be a list")
                        for ann in annotations:
                            if isinstance(ann, dict) and ann.get("type") == "url_citation":
                                cited_urls.extend(_extract_url_list(ann))
    elif isinstance(raw.get("candidates"), list) or "groundingMetadata" in raw or "grounding_metadata" in raw:
        fmt = "gemini_grounding"
        if not engine:
            engine = "gemini"
        candidates: list[dict[str, Any]] = []
        if isinstance(raw.get("candidates"), list):
            candidates.extend(c for c in raw["candidates"] if isinstance(c, dict))
        if "groundingMetadata" in raw or "grounding_metadata" in raw:
            candidates.append(raw)
        for cand in candidates:
            content = cand.get("content")
            if isinstance(content, dict) and isinstance(content.get("parts"), list):
                answer_chunks.extend(_extract_text_parts(content["parts"]))
            gm = cand.get("groundingMetadata") or cand.get("grounding_metadata")
            if not isinstance(gm, dict):
                continue
            queries.extend(_extract_query_list(gm.get("webSearchQueries"), "groundingMetadata.webSearchQueries"))
            queries.extend(_extract_query_list(gm.get("web_search_queries"), "grounding_metadata.web_search_queries"))
            chunks = gm.get("groundingChunks") or gm.get("grounding_chunks") or []
            chunk_urls: list[str] = []
            if isinstance(chunks, list):
                for ch in chunks:
                    uri = ""
                    if isinstance(ch, dict):
                        web = ch.get("web") if isinstance(ch.get("web"), dict) else {}
                        uri = _normalize_url(web.get("uri") or web.get("url") or ch.get("uri") or ch.get("url"))
                    chunk_urls.append(uri)
                    if uri:
                        pulled_urls.append(uri)
            supports = gm.get("groundingSupports") or gm.get("grounding_supports") or []
            if isinstance(supports, list):
                for sup in supports:
                    if not isinstance(sup, dict):
                        continue
                    indices = sup.get("groundingChunkIndices")
                    if indices is None:
                        indices = sup.get("grounding_chunk_indices")
                    if isinstance(indices, list):
                        for ci in indices:
                            if type(ci) is int and 0 <= ci < len(chunk_urls) and chunk_urls[ci]:
                                cited_urls.append(chunk_urls[ci])
    elif isinstance(raw.get("content"), list) and any(
        isinstance(b, dict)
        and (
            b.get("type") in ("server_tool_use", "web_search_tool_result")
            or (b.get("type") == "text" and "citations" in b)
        )
        for b in raw["content"]
    ):
        fmt = "claude_web_search"
        if not engine:
            engine = "claude"
        for block in raw["content"]:
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "")
            if btype == "server_tool_use" and block.get("name") == "web_search":
                inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                queries.extend(_extract_query_list(inp.get("query"), "server_tool_use.input.query"))
                queries.extend(_extract_query_list(inp.get("queries"), "server_tool_use.input.queries"))
            elif btype == "web_search_tool_result":
                pulled_urls.extend(_extract_url_list(block.get("content")))
            elif btype == "text":
                if isinstance(block.get("text"), str) and block["text"].strip():
                    answer_chunks.append(block["text"].strip())
                if isinstance(block.get("citations"), list):
                    cited_urls.extend(_extract_url_list(block["citations"]))
    else:
        is_chatgpt = any(
            k in raw
            for k in (
                "search_model_queries",
                "search_result_groups",
                "content_references",
                "opened_urls",
                "recommendations",
                "mapping",
                "metadata",
            )
        )
        meta_buckets: list[dict[str, Any]] = [raw]
        if isinstance(raw.get("metadata"), dict):
            meta_buckets.append(raw["metadata"])
        if isinstance(raw.get("messages"), list):
            for msg in raw["messages"]:
                if not isinstance(msg, dict):
                    continue
                raw_author = msg.get("author")
                if raw_author is not None and not isinstance(raw_author, dict):
                    raise ValueError(f"Trace #{idx} messages.author must be a JSON object")
                role = str(msg.get("role") or (raw_author or {}).get("role") or "").lower()
                if role == "user" and not prompt:
                    pt = " ".join(_extract_text_parts(msg.get("content")))
                    if pt:
                        prompt = _clean_space(pt)
                elif role == "assistant":
                    answer_chunks.extend(_extract_text_parts(msg.get("content")))
                if isinstance(msg.get("metadata"), dict):
                    meta_buckets.append(msg["metadata"])
                    if any(
                        k in msg["metadata"]
                        for k in ("search_model_queries", "search_result_groups", "content_references")
                    ):
                        is_chatgpt = True
        if isinstance(raw.get("mapping"), dict):
            is_chatgpt = True
            for node in raw["mapping"].values():
                if not isinstance(node, dict) or not isinstance(node.get("message"), dict):
                    continue
                msg = node["message"]
                raw_author = msg.get("author")
                if raw_author is not None and not isinstance(raw_author, dict):
                    raise ValueError(f"Trace #{idx} mapping.message.author must be a JSON object")
                role = str((raw_author or {}).get("role") or "").lower()
                if role == "user" and not prompt:
                    pt = " ".join(_extract_text_parts(msg.get("content")))
                    if pt:
                        prompt = _clean_space(pt)
                elif role == "assistant":
                    answer_chunks.extend(_extract_text_parts(msg.get("content")))
                if isinstance(msg.get("metadata"), dict):
                    meta_buckets.append(msg["metadata"])

        fmt = "chatgpt_sse" if is_chatgpt else "normalized"
        if not engine:
            engine = "chatgpt" if is_chatgpt else "unknown"

        for bucket in meta_buckets:
            for qkey in ("search_model_queries", "queries", "fanout_queries", "fan_out_queries"):
                if qkey in bucket and bucket[qkey] is not None:
                    queries.extend(_extract_query_list(bucket[qkey], qkey))
            for pkey in ("search_result_groups", "pulled_urls", "opened_urls", "search_results", "results"):
                if pkey in bucket and bucket[pkey] is not None:
                    pulled_urls.extend(_extract_url_list(bucket[pkey]))
            for ckey in ("content_references", "cited_urls", "citations"):
                if ckey in bucket and bucket[ckey] is not None:
                    cited_urls.extend(_extract_url_list(bucket[ckey]))

        for akey in ("answer_text", "answer", "response_text", "response", "recommendations"):
            if akey in raw and raw[akey] is not None:
                answer_chunks.extend(_extract_text_parts(raw[akey]))

    return {
        "index": idx,
        "format": fmt,
        "engine": engine or "unknown",
        "prompt": prompt,
        "queries": _dedupe_preserve(queries, case_insensitive=True),
        "raw_queries": queries,
        "pulled_urls": _dedupe_preserve(pulled_urls),
        "cited_urls": _dedupe_preserve(cited_urls),
        "answer_text": "\n\n".join(_dedupe_preserve(answer_chunks)),
    }


def _build_brand_matchers(
    brand: str,
    domain: str,
    aliases: list[str] | None,
) -> tuple[set[str], list[re.Pattern[str]]]:
    brand_hosts: set[str] = set()
    terms: list[str] = []

    if brand and brand.strip():
        terms.append(_clean_space(brand))

    if domain and domain.strip():
        h = _normalize_host(domain)
        if h:
            brand_hosts.add(h)
            terms.append(h)
            stem = h.split(".", 1)[0]
            if len(stem) >= 3 and stem not in _GENERIC_QUERY_TOKENS:
                terms.append(stem)

    for alias in aliases or []:
        if not isinstance(alias, str) or not alias.strip():
            continue
        a = _clean_space(alias)
        terms.append(a)
        if "." in a and " " not in a:
            ah = _normalize_host(a)
            if ah:
                brand_hosts.add(ah)

    patterns: list[re.Pattern[str]] = []
    seen_cf: set[str] = set()
    for term in terms:
        cf = term.casefold()
        if cf in seen_cf:
            continue
        seen_cf.add(cf)
        patterns.append(re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", re.I))
    return brand_hosts, patterns


def _is_brand_host(host: str, brand_hosts: set[str]) -> bool:
    if not host or not brand_hosts:
        return False
    return any(host == bh or host.endswith("." + bh) for bh in brand_hosts)


def _matches_brand_text(text: str, patterns: list[re.Pattern[str]]) -> bool:
    if not text or not patterns:
        return False
    return any(p.search(text) is not None for p in patterns)


def _detect_modifiers(query: str) -> list[str]:
    return [name for name, pat in MODIFIER_PATTERNS if pat.search(query) is not None]


def _extract_competitors_from_query(
    query: str,
    *,
    brand_hosts: set[str],
    brand_patterns: list[re.Pattern[str]],
    observed_non_brand_stems: dict[str, str],
) -> list[str]:
    found: list[str] = []

    def _add(cand: str) -> None:
        cleaned = _clean_space(cand).strip(".,:;!?()[]{}\"'")
        if not cleaned or len(cleaned) < 2:
            return
        low = cleaned.casefold()
        if low in _GENERIC_QUERY_TOKENS:
            return
        if _matches_brand_text(cleaned, brand_patterns):
            return
        if "." in low and _is_brand_host(_normalize_host(low), brand_hosts):
            return
        if low not in {f.casefold() for f in found}:
            found.append(cleaned)

    for m in _HOST_IN_TEXT_RE.finditer(query):
        host = _normalize_host(m.group(1))
        if host and host not in _GENERIC_DOMAINS and not _is_brand_host(host, brand_hosts):
            _add(host)

    if _VS_SPLIT_RE.search(query):
        for part in _VS_SPLIT_RE.split(query):
            tokens = [
                t
                for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.\-]*", part)
                if t.casefold() not in _GENERIC_QUERY_TOKENS
            ]
            if tokens:
                candidate = " ".join(tokens[:2])
                if not _matches_brand_text(candidate, brand_patterns):
                    _add(candidate)

    for m in _ALT_TARGET_RE.finditer(query):
        raw_target = m.group(1) or m.group(2) or ""
        tokens = [
            t
            for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.\-]*", raw_target)
            if t.casefold() not in _GENERIC_QUERY_TOKENS
        ]
        if tokens:
            candidate = " ".join(tokens[:2])
            if not _matches_brand_text(candidate, brand_patterns):
                _add(candidate)

    for stem, host in observed_non_brand_stems.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(stem)}(?![a-z0-9])", query, re.I):
            _add(host)

    return found


def _check_cited_not_top_ranked(
    answer_text: str,
    brand_patterns: list[re.Pattern[str]],
    competitor_terms: list[str],
) -> bool:
    if not answer_text or not brand_patterns:
        return False

    brand_positions = [m.start() for p in brand_patterns for m in p.finditer(answer_text)]
    if not brand_positions:
        return True
    first_brand_pos = min(brand_positions)

    numbered = _NUMBERED_ITEM_RE.findall(answer_text)
    if len(numbered) >= 2:
        if _matches_brand_text(numbered[0][1], brand_patterns):
            return False
        if any(_matches_brand_text(item_text, brand_patterns) for _, item_text in numbered[1:]):
            return True

    bullets = _BULLET_ITEM_RE.findall(answer_text)
    if len(bullets) >= 2:
        first_bullet_pos = answer_text.find(bullets[0])
        if first_brand_pos < first_bullet_pos or _matches_brand_text(bullets[0], brand_patterns):
            return False
        if any(_matches_brand_text(b, brand_patterns) for b in bullets[1:]):
            return True

    if competitor_terms:
        prefix_lower = answer_text[:first_brand_pos].lower()
        contrast_prefix = bool(
            re.search(r"\b(?:unlike|compared\s+to|instead\s+of|over|replacing|better\s+than)\b", prefix_lower)
        )
        if not contrast_prefix:
            for comp in competitor_terms:
                if not comp or len(comp) < 3:
                    continue
                cm = re.search(rf"(?<![a-z0-9]){re.escape(comp)}(?![a-z0-9])", answer_text, re.I)
                if cm and cm.start() < first_brand_pos:
                    return True

    return False


def _conversion_rate(pulled_set: set[str], cited_set: set[str]) -> float | None:
    if not pulled_set:
        return None
    return round(100.0 * len(pulled_set & cited_set) / len(pulled_set), 1)


def _classify_bucket(
    *,
    has_target: bool,
    brand_in_fanout: bool,
    brand_pulled_count: int,
    brand_cited_count: int,
) -> str:
    if not has_target:
        return "UNSPECIFIED"
    if brand_cited_count > 0:
        return "CITED"
    if brand_pulled_count > 0:
        return "PULLED_NOT_CITED"
    if brand_in_fanout:
        return "IN_FANOUT_NOT_PULLED"
    return "NOT_IN_FANOUT"


def analyze_fanout(
    traces: dict[str, Any] | list[dict[str, Any]],
    brand: str = "",
    domain: str = "",
    aliases: list[str] | None = None,
) -> Report:
    """Analyze exported AI search query fan-out traces offline and classify Rob Hallam funnel buckets."""
    raw_list: list[Any]
    if isinstance(traces, dict):
        if isinstance(traces.get("traces"), list) and not (set(traces.keys()) & _RECOGNIZED_TRACE_KEYS):
            raw_list = traces["traces"]
        elif isinstance(traces.get("runs"), list) and not (set(traces.keys()) & _RECOGNIZED_TRACE_KEYS):
            raw_list = traces["runs"]
        else:
            raw_list = [traces]
    elif isinstance(traces, list):
        raw_list = traces
    else:
        raise ValueError("traces must be a trace object or a non-empty list of trace objects")

    if not raw_list:
        raise ValueError("At least one trace object is required")

    parsed_traces = [_detect_and_parse_trace(item, idx) for idx, item in enumerate(raw_list, 1)]
    n_traces = len(parsed_traces)

    brand_clean = _clean_space(brand) if isinstance(brand, str) else ""
    domain_host = _normalize_host(domain) if isinstance(domain, str) else ""
    alias_clean = [_clean_space(a) for a in (aliases or []) if isinstance(a, str) and a.strip()]
    brand_hosts, brand_patterns = _build_brand_matchers(brand_clean, domain_host, alias_clean)
    has_target = bool(brand_hosts or brand_patterns)

    all_pulled_urls: list[str] = []
    all_cited_urls: list[str] = []
    domain_pulled_urls: dict[str, set[str]] = defaultdict(set)
    domain_cited_urls: dict[str, set[str]] = defaultdict(set)
    domain_pulled_hits: Counter[str] = Counter()
    domain_cited_hits: Counter[str] = Counter()
    formats_detected: Counter[str] = Counter()
    engines_seen: set[str] = set()

    for tr in parsed_traces:
        formats_detected[tr["format"]] += 1
        engines_seen.add(tr["engine"])
        for u in tr["pulled_urls"]:
            all_pulled_urls.append(u)
            h = _url_host(u)
            if h:
                domain_pulled_urls[h].add(u)
                domain_pulled_hits[h] += 1
        for u in tr["cited_urls"]:
            all_cited_urls.append(u)
            h = _url_host(u)
            if h:
                domain_cited_urls[h].add(u)
                domain_cited_hits[h] += 1

    observed_non_brand_stems: dict[str, str] = {}
    for h in sorted(set(domain_pulled_urls) | set(domain_cited_urls)):
        if h in _GENERIC_DOMAINS or _is_brand_host(h, brand_hosts):
            continue
        stem = h.split(".", 1)[0]
        if len(stem) >= 3 and stem not in _GENERIC_QUERY_TOKENS and stem not in observed_non_brand_stems:
            observed_non_brand_stems[stem] = h

    query_canon: dict[str, str] = {}
    query_trace_count: Counter[str] = Counter()
    query_occurrences: Counter[str] = Counter()
    query_engines: dict[str, set[str]] = defaultdict(set)
    query_competitors: dict[str, set[str]] = defaultdict(set)
    competitor_query_hits: Counter[str] = Counter()
    brand_queries_seen: list[str] = []
    brand_queries_cf: set[str] = set()
    total_query_occurrences = 0

    for tr in parsed_traces:
        total_query_occurrences += len(tr["raw_queries"])
        for q in tr["raw_queries"]:
            cf = q.casefold()
            query_canon.setdefault(cf, q)
            query_occurrences[cf] += 1
        for q in tr["queries"]:
            cf = q.casefold()
            query_canon.setdefault(cf, q)
            query_trace_count[cf] += 1
            query_engines[cf].add(tr["engine"])
            if has_target and _matches_brand_text(q, brand_patterns):
                if cf not in brand_queries_cf:
                    brand_queries_cf.add(cf)
                    brand_queries_seen.append(query_canon[cf])
            comps = _extract_competitors_from_query(
                q,
                brand_hosts=brand_hosts,
                brand_patterns=brand_patterns,
                observed_non_brand_stems=observed_non_brand_stems,
            )
            for comp in comps:
                query_competitors[cf].add(comp)
                competitor_query_hits[comp.casefold()] += 1

    modifier_counts: dict[str, int] = {name: 0 for name, _ in MODIFIER_PATTERNS}
    unique_queries_report: list[dict[str, Any]] = []
    competitor_queries_report: list[dict[str, Any]] = []

    for cf, count in sorted(
        query_trace_count.items(),
        key=lambda kv: (-kv[1], -query_occurrences[kv[0]], query_canon[kv[0]].casefold()),
    ):
        qtext = query_canon[cf]
        mods = _detect_modifiers(qtext)
        for mod in mods:
            modifier_counts[mod] += 1
        mentions_brand = has_target and _matches_brand_text(qtext, brand_patterns)
        unique_queries_report.append(
            {
                "query": qtext,
                "count": count,
                "occurrences": query_occurrences[cf],
                "trace_share_pct": round(100.0 * count / n_traces, 1),
                "modifiers": mods,
                "mentions_brand": mentions_brand,
                "engines": sorted(query_engines[cf]),
            }
        )
        comps = sorted(query_competitors.get(cf, ()))
        if comps:
            competitor_queries_report.append(
                {
                    "query": qtext,
                    "competitors": comps,
                    "modifiers": mods,
                    "count": count,
                }
            )

    recurring_queries = [q for q in unique_queries_report if q["count"] >= 2]

    all_domains = sorted(
        set(domain_pulled_urls) | set(domain_cited_urls),
        key=lambda d: (-len(domain_cited_urls.get(d, ())), -len(domain_pulled_urls.get(d, ())), d),
    )
    pulled_domains_report: list[dict[str, Any]] = []
    cited_domains_report: list[dict[str, Any]] = []
    for dom in all_domains:
        p_urls = domain_pulled_urls.get(dom, set())
        c_urls = domain_cited_urls.get(dom, set())
        row = {
            "domain": dom,
            "pulled_urls": len(p_urls),
            "cited_urls": len(c_urls),
            "pulled_hits": domain_pulled_hits.get(dom, 0),
            "cited_hits": domain_cited_hits.get(dom, 0),
            "pulled_to_cited_rate_pct": _conversion_rate(p_urls, c_urls),
            "is_brand": _is_brand_host(dom, brand_hosts),
        }
        if p_urls:
            pulled_domains_report.append(row)
        if c_urls:
            cited_domains_report.append(row)

    unique_pulled_set = set(all_pulled_urls)
    unique_cited_set = set(all_cited_urls)
    overall_rate = _conversion_rate(unique_pulled_set, unique_cited_set)

    brand_pulled_set = {u for u in unique_pulled_set if _is_brand_host(_url_host(u), brand_hosts)}
    brand_cited_set = {u for u in unique_cited_set if _is_brand_host(_url_host(u), brand_hosts)}
    brand_pulled_hits = sum(1 for u in all_pulled_urls if _is_brand_host(_url_host(u), brand_hosts))
    brand_cited_hits = sum(1 for u in all_cited_urls if _is_brand_host(_url_host(u), brand_hosts))
    brand_rate = _conversion_rate(brand_pulled_set, brand_cited_set)
    brand_citation_share = (
        round(100.0 * brand_cited_hits / len(all_cited_urls), 1)
        if has_target and all_cited_urls
        else (0.0 if has_target else None)
    )

    comp_canon: dict[str, str] = {}
    for comps in query_competitors.values():
        for c in comps:
            comp_canon.setdefault(c.casefold(), c)
    competitor_terms_for_rank = sorted({*comp_canon.values(), *observed_non_brand_stems.keys()})

    competitors_summary: list[dict[str, Any]] = []
    for cf, q_hits in sorted(competitor_query_hits.items(), key=lambda kv: (-kv[1], kv[0])):
        cname = comp_canon.get(cf, cf)
        dom_match = _normalize_host(cname) if "." in cname else observed_non_brand_stems.get(cf, "")
        competitors_summary.append(
            {
                "name": cname,
                "query_mentions": q_hits,
                "pulled_urls": len(domain_pulled_urls.get(dom_match, set())) if dom_match else 0,
                "cited_urls": len(domain_cited_urls.get(dom_match, set())) if dom_match else 0,
            }
        )

    per_trace_reports: list[dict[str, Any]] = []
    not_top_ranked_indices: list[int] = []
    cited_with_text_count = 0

    for tr in parsed_traces:
        tr_brand_in_fanout = has_target and any(_matches_brand_text(q, brand_patterns) for q in tr["queries"])
        tr_brand_pulled = [u for u in tr["pulled_urls"] if _is_brand_host(_url_host(u), brand_hosts)]
        tr_brand_cited = [u for u in tr["cited_urls"] if _is_brand_host(_url_host(u), brand_hosts)]
        tr_bucket = _classify_bucket(
            has_target=has_target,
            brand_in_fanout=tr_brand_in_fanout,
            brand_pulled_count=len(tr_brand_pulled),
            brand_cited_count=len(tr_brand_cited),
        )
        not_top = False
        if tr_bucket == "CITED" and tr["answer_text"]:
            cited_with_text_count += 1
            not_top = _check_cited_not_top_ranked(
                tr["answer_text"],
                brand_patterns,
                competitor_terms_for_rank,
            )
            if not_top:
                not_top_ranked_indices.append(tr["index"])
        per_trace_reports.append(
            {
                "index": tr["index"],
                "format": tr["format"],
                "engine": tr["engine"],
                "prompt": tr["prompt"] or None,
                "query_count": len(tr["queries"]),
                "pulled_count": len(tr["pulled_urls"]),
                "cited_count": len(tr["cited_urls"]),
                "bucket": tr_bucket,
                "brand_in_fanout": tr_brand_in_fanout,
                "brand_pulled_count": len(tr_brand_pulled),
                "brand_cited_count": len(tr_brand_cited),
                "cited_but_not_top_ranked": not_top,
            }
        )

    brand_in_fanout_any = bool(brand_queries_seen)
    overall_bucket = _classify_bucket(
        has_target=has_target,
        brand_in_fanout=brand_in_fanout_any,
        brand_pulled_count=len(brand_pulled_set),
        brand_cited_count=len(brand_cited_set),
    )

    warnings: list[dict[str, Any]] = []
    top_ranked_in_answers: bool | None = None
    if overall_bucket == "CITED" and cited_with_text_count > 0:
        top_ranked_in_answers = len(not_top_ranked_indices) == 0
        if not_top_ranked_indices:
            warnings.append(
                {
                    "code": "cited_not_top_ranked",
                    "severity": "medium",
                    "trace_indices": not_top_ranked_indices,
                    "message": (
                        f"Brand URL is cited, but the brand is not the top-ranked recommendation in answer text "
                        f"for {len(not_top_ranked_indices)}/{cited_with_text_count} cited trace(s) "
                        f"(traces {not_top_ranked_indices}). Citation does not equal top recommendation."
                    ),
                }
            )

    recommended_action = _BUCKET_ACTIONS[overall_bucket]
    if warnings:
        recommended_action = (
            "Brand URLs are cited but ranked below competitors in answer text: strengthen primary "
            "differentiators, concrete proof points, and head-to-head comparison pages to move to #1."
        )

    verification_entries = [
        {
            "query": q["query"],
            "count": q["count"],
            "modifiers": q["modifiers"],
            "mentions_brand": q["mentions_brand"],
        }
        for q in unique_queries_report[:25]
    ]
    verification_queries = [item["query"] for item in verification_entries]

    return {
        "ok": True,
        "mode": "offline",
        "target": {
            "brand": brand_clean or None,
            "domain": domain_host or None,
            "aliases": alias_clean,
            "brand_hosts": sorted(brand_hosts),
        },
        "summary": {
            "traces_analyzed": n_traces,
            "formats_detected": dict(sorted(formats_detected.items())),
            "engines": sorted(engines_seen),
            "total_query_occurrences": total_query_occurrences,
            "unique_queries": len(unique_queries_report),
            "recurring_queries": len(recurring_queries),
            "total_pulled_urls": len(unique_pulled_set),
            "total_pulled_domains": len(pulled_domains_report),
            "total_cited_urls": len(unique_cited_set),
            "total_cited_domains": len(cited_domains_report),
            "pulled_to_cited_rate_pct": overall_rate,
            "brand_bucket": overall_bucket,
            "brand_fanout_queries": len(brand_queries_seen),
            "brand_pulled_urls": len(brand_pulled_set),
            "brand_cited_urls": len(brand_cited_set),
            "brand_pulled_to_cited_rate_pct": brand_rate,
            "brand_citation_share_pct": brand_citation_share,
            "competitor_query_count": len(competitor_queries_report),
        },
        "classification": {
            "bucket": overall_bucket,
            "brand_in_fanout": brand_in_fanout_any,
            "brand_pulled": len(brand_pulled_set) > 0,
            "brand_cited": len(brand_cited_set) > 0,
            "brand_citation_share_pct": brand_citation_share,
            "top_ranked_in_answers": top_ranked_in_answers,
            "warnings": warnings,
            "recommended_action": recommended_action,
        },
        "queries": {
            "unique": unique_queries_report,
            "recurring": recurring_queries,
            "modifier_counts": modifier_counts,
            "brand_queries": brand_queries_seen,
        },
        "funnel": {
            "pulled_urls": sorted(unique_pulled_set),
            "cited_urls": sorted(unique_cited_set),
            "pulled_domains": pulled_domains_report,
            "cited_domains": cited_domains_report,
            "pulled_to_cited_rate_pct": overall_rate,
            "brand": {
                "pulled_urls": sorted(brand_pulled_set),
                "cited_urls": sorted(brand_cited_set),
                "pulled_hits": brand_pulled_hits,
                "cited_hits": brand_cited_hits,
                "pulled_to_cited_rate_pct": brand_rate,
                "citation_share_pct": brand_citation_share,
            },
        },
        "competitor_queries": competitor_queries_report,
        "competitors": competitors_summary,
        "verification_queries": verification_queries,
        "google_bing_verification": verification_entries,
        "traces": per_trace_reports,
    }
