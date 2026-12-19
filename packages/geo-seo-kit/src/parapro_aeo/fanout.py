"""Offline Query Fan-Out Funnel Analyzer (ChatGPT SSE, OpenAI Responses, Gemini Grounding, Claude Web Search, Normalized)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .common import decode_json, emit, md, read_text, report_options, require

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
        "Supply --brand and/or --domain to classify brand performance across NOT_IN_FANOUT, "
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
    except ValueError:
        return ""
    if sp.scheme.lower() not in ("http", "https") or not sp.hostname:
        return ""
    host = sp.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port_num = sp.port
    except ValueError:
        return ""
    port = (
        f":{port_num}"
        if port_num
        and not (
            (sp.scheme.lower() == "https" and port_num == 443)
            or (sp.scheme.lower() == "http" and port_num == 80)
        )
        else ""
    )
    path = sp.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{sp.query}" if sp.query else ""
    return f"{sp.scheme.lower()}://{host}{port}{path}{query}"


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


def _dedupe_preserve(items: list[str], *, casefold: bool = False) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not item:
            continue
        key = item.casefold() if casefold else item
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _parse_trace_metadata(raw, idx, prompt, answer_chunks, engine, queries, pulled_urls, cited_urls):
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
    # Also inspect messages/mapping for ChatGPT conversation metadata
    meta_buckets: list[dict[str, Any]] = [raw]
    if isinstance(raw.get("metadata"), dict):
        meta_buckets.append(raw["metadata"])
    if isinstance(raw.get("messages"), list):
        for msg in raw["messages"]:
            if not isinstance(msg, dict):
                continue
            author = msg.get("author")
            if author is not None and not isinstance(author, dict):
                raise ValueError(f"Trace #{idx} messages.author must be a JSON object")
            role = str(msg.get("role") or (author or {}).get("role") or "").lower()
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
            author = msg.get("author")
            if author is not None and not isinstance(author, dict):
                raise ValueError(f"Trace #{idx} mapping.message.author must be a JSON object")
            role = str((author or {}).get("role") or "").lower()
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
    return fmt, engine, prompt


def _parse_grounding(raw, answer_chunks, queries, pulled_urls, cited_urls):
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
                        if (
                            isinstance(ci, int)
                            and not isinstance(ci, bool)
                            and 0 <= ci < len(chunk_urls)
                            and chunk_urls[ci]
                        ):
                            cited_urls.append(chunk_urls[ci])



def _parse_responses_output(raw, queries, pulled_urls, idx, answer_chunks, cited_urls):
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
            blocks = item.get("content")
            if blocks is not None and not isinstance(blocks, list):
                raise ValueError(f"Trace #{idx} output.message.content must be a list")
            for block in blocks or []:
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "")
                if btype in ("output_text", "text"):
                    if isinstance(block.get("text"), str) and block["text"].strip():
                        answer_chunks.append(block["text"].strip())
                    annotations = block.get("annotations")
                    if annotations is not None and not isinstance(annotations, list):
                        raise ValueError(f"Trace #{idx} output.message.content.annotations must be a list")
                    for ann in annotations or []:
                        if isinstance(ann, dict) and ann.get("type") == "url_citation":
                            cited_urls.extend(_extract_url_list(ann))


def _detect_and_parse_trace(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    require(isinstance(raw, dict), f"Trace #{idx} must be a JSON object")
    require(
        bool(set(raw.keys()) & _RECOGNIZED_TRACE_KEYS),
        f"Trace #{idx} does not match any supported fan-out trace format",
    )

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

    # 1. OpenAI Responses API trace
    if isinstance(raw.get("output"), list):
        fmt = "openai_responses"
        if not engine:
            engine = "openai_responses"
        _parse_responses_output(raw, queries, pulled_urls, idx, answer_chunks, cited_urls)

    # 2. Gemini Grounding trace
    elif isinstance(raw.get("candidates"), list) or "groundingMetadata" in raw or "grounding_metadata" in raw:
        fmt = "gemini_grounding"
        if not engine:
            engine = "gemini"
        _parse_grounding(raw, answer_chunks, queries, pulled_urls, cited_urls)
    # 3. Claude Web Search trace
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

    # 4. ChatGPT SSE / Frontshelf / Quentin Yacoub / Lorenzo Schiff JSON OR 5. Normalized schema
    else:
        fmt, engine, prompt = _parse_trace_metadata(
            raw=raw,
            idx=idx,
            prompt=prompt,
            answer_chunks=answer_chunks,
            engine=engine,
            queries=queries,
            pulled_urls=pulled_urls,
            cited_urls=cited_urls,
        )

    return {
        "index": idx,
        "format": fmt,
        "engine": engine or "unknown",
        "prompt": prompt,
        "queries": _dedupe_preserve(queries, casefold=True),
        "raw_queries": queries,
        "pulled_urls": _dedupe_preserve(pulled_urls),
        "cited_urls": _dedupe_preserve(cited_urls),
        "answer_text": "\n\n".join(_dedupe_preserve(answer_chunks)),
    }


def _build_brand_matchers(
    brand: str,
    domain: str,
    aliases: list[str] | None,
) -> tuple[set[str], list[re.Pattern[str]], set[str]]:
    brand_hosts: set[str] = set()
    terms: list[str] = []
    brand_tokens_cf: set[str] = set()

    if brand and brand.strip():
        b = _clean_space(brand)
        terms.append(b)
        brand_tokens_cf.add(b.casefold())

    if domain and domain.strip():
        h = _normalize_host(domain)
        if h:
            brand_hosts.add(h)
            terms.append(h)
            brand_tokens_cf.add(h)
            stem = h.split(".", 1)[0]
            if len(stem) >= 3 and stem not in _GENERIC_QUERY_TOKENS:
                terms.append(stem)
                brand_tokens_cf.add(stem)

    for alias in aliases or []:
        if not isinstance(alias, str) or not alias.strip():
            continue
        a = _clean_space(alias)
        terms.append(a)
        brand_tokens_cf.add(a.casefold())
        if "." in a and " " not in a:
            ah = _normalize_host(a)
            if ah:
                brand_hosts.add(ah)
                brand_tokens_cf.add(ah)

    patterns: list[re.Pattern[str]] = []
    seen_cf: set[str] = set()
    for term in terms:
        cf = term.casefold()
        if cf in seen_cf:
            continue
        seen_cf.add(cf)
        patterns.append(re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", re.I))
    return brand_hosts, patterns, brand_tokens_cf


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

    # 1. Explicit non-brand domains in query (e.g., site:rival.com or rival.io)
    for m in _HOST_IN_TEXT_RE.finditer(query):
        host = _normalize_host(m.group(1))
        if host and host not in _GENERIC_DOMAINS and not _is_brand_host(host, brand_hosts):
            _add(host)

    # 2. "X vs Y" comparisons
    if _VS_SPLIT_RE.search(query):
        parts = _VS_SPLIT_RE.split(query)
        for part in parts:
            tokens = [t for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.\-]*", part) if t.casefold() not in _GENERIC_QUERY_TOKENS]
            if not tokens:
                continue
            candidate = " ".join(tokens[:2])
            if not _matches_brand_text(candidate, brand_patterns):
                _add(candidate)

    # 3. "<competitor> alternatives" or "alternatives to <competitor>"
    for m in _ALT_TARGET_RE.finditer(query):
        raw_target = m.group(1) or m.group(2) or ""
        tokens = [t for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.\-]*", raw_target) if t.casefold() not in _GENERIC_QUERY_TOKENS]
        if tokens:
            candidate = " ".join(tokens[:2])
            if not _matches_brand_text(candidate, brand_patterns):
                _add(candidate)

    # 4. Non-brand domains observed in pulled/cited URLs whose stem appears in this query
    for stem, host in observed_non_brand_stems.items():
        if re.search(rf"(?<![a-z0-9]){re.escape(stem)}(?![a-z0-9])", query, re.I):
            _add(host)

    return found


def _check_cited_not_top_ranked(
    answer_text: str,
    brand_patterns: list[re.Pattern[str]],
    competitor_terms: list[str],
) -> bool:
    """Return True when a brand is cited in a trace but is not the top-ranked recommendation in answer_text."""
    if not answer_text or not brand_patterns:
        return False

    # If answer text does not mention the brand at all despite citing a brand URL
    brand_positions = [m.start() for p in brand_patterns for m in p.finditer(answer_text)]
    if not brand_positions:
        return True
    first_brand_pos = min(brand_positions)

    # 1. Explicit numbered ranking (1. ... 2. ...)
    numbered = _NUMBERED_ITEM_RE.findall(answer_text)
    if len(numbered) >= 2:
        first_item = numbered[0][1]
        if _matches_brand_text(first_item, brand_patterns):
            return False
        if any(_matches_brand_text(item_text, brand_patterns) for _, item_text in numbered[1:]):
            return True

    # 2. Bulleted list of options
    bullets = _BULLET_ITEM_RE.findall(answer_text)
    if len(bullets) >= 2:
        first_bullet_pos = answer_text.find(bullets[0])
        if first_brand_pos < first_bullet_pos or _matches_brand_text(bullets[0], brand_patterns):
            return False
        if any(_matches_brand_text(b, brand_patterns) for b in bullets[1:]):
            return True

    # 3. Prose check against known competitors appearing clearly earlier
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


def _aggregate_trace_domains(
    parsed_traces,
    formats_detected,
    engines_seen,
    all_pulled_urls,
    domain_pulled_urls,
    domain_pulled_hits,
    all_cited_urls,
    domain_cited_urls,
    domain_cited_hits,
):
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


def analyze_fanout(
    traces: dict[str, Any] | list[dict[str, Any]],
    *,
    brand: str = "",
    domain: str = "",
    aliases: list[str] | None = None,
    compact: bool = False,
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

    require(len(raw_list) > 0, "At least one trace object is required")

    parsed_traces = [_detect_and_parse_trace(item, idx) for idx, item in enumerate(raw_list, 1)]
    n_traces = len(parsed_traces)

    brand_clean = _clean_space(brand) if isinstance(brand, str) else ""
    domain_host = _normalize_host(domain) if isinstance(domain, str) else ""
    alias_clean = [_clean_space(a) for a in (aliases or []) if isinstance(a, str) and a.strip()]
    brand_hosts, brand_patterns, _ = _build_brand_matchers(brand_clean, domain_host, alias_clean)
    has_target = bool(brand_hosts or brand_patterns)

    # First pass: collect domain statistics across all traces
    all_pulled_urls: list[str] = []
    all_cited_urls: list[str] = []
    domain_pulled_urls: dict[str, set[str]] = defaultdict(set)
    domain_cited_urls: dict[str, set[str]] = defaultdict(set)
    domain_pulled_hits: Counter[str] = Counter()
    domain_cited_hits: Counter[str] = Counter()
    formats_detected: Counter[str] = Counter()
    engines_seen: set[str] = set()

    _aggregate_trace_domains(
        parsed_traces=parsed_traces,
        formats_detected=formats_detected,
        engines_seen=engines_seen,
        all_pulled_urls=all_pulled_urls,
        domain_pulled_urls=domain_pulled_urls,
        domain_pulled_hits=domain_pulled_hits,
        all_cited_urls=all_cited_urls,
        domain_cited_urls=domain_cited_urls,
        domain_cited_hits=domain_cited_hits,
    )

    # Non-brand domain stems observed in pulled/cited URLs to catch implicit competitor names in queries
    observed_non_brand_stems: dict[str, str] = {}
    for h in sorted(set(domain_pulled_urls) | set(domain_cited_urls)):
        if h in _GENERIC_DOMAINS or _is_brand_host(h, brand_hosts):
            continue
        stem = h.split(".", 1)[0]
        if len(stem) >= 3 and stem not in _GENERIC_QUERY_TOKENS and stem not in observed_non_brand_stems:
            observed_non_brand_stems[stem] = h

    # Second pass: aggregate queries, modifiers, competitors, and per-trace metrics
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
        trace_seen_cf: set[str] = set()
        for q in tr["queries"]:
            cf = q.casefold()
            if cf in trace_seen_cf:
                continue
            trace_seen_cf.add(cf)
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

    # Build query frequency list (sorted deterministically)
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
        entry = {
            "query": qtext,
            "count": count,
            "occurrences": query_occurrences[cf],
            "trace_share_pct": round(100.0 * count / n_traces, 1),
            "modifiers": mods,
            "mentions_brand": mentions_brand,
            "engines": sorted(query_engines[cf]),
        }
        unique_queries_report.append(entry)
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

    # Build funnel domain reports (read-only .get() prevents defaultdict auto-insertion)
    all_domains = sorted(
        set(domain_pulled_urls) | set(domain_cited_urls),
        key=lambda d: (
            -len(domain_cited_urls.get(d, set())),
            -len(domain_pulled_urls.get(d, set())),
            d,
        ),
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
    unmatched_cited_set = unique_cited_set - unique_pulled_set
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

    # Competitor summary (combine query-extracted competitors and non-brand pulled/cited domains)
    comp_canon: dict[str, str] = {}
    for comps in query_competitors.values():
        for c in comps:
            comp_canon.setdefault(c.casefold(), c)
    competitor_terms_for_rank = sorted(
        {
            *comp_canon.values(),
            *observed_non_brand_stems.keys(),
        }
    )

    competitors_summary: list[dict[str, Any]] = []
    for cf, q_hits in sorted(competitor_query_hits.items(), key=lambda kv: (-kv[1], kv[0])):
        cname = comp_canon.get(cf, cf)
        dom_match = _normalize_host(cname) if "." in cname else ""
        if not dom_match:
            dom_match = observed_non_brand_stems.get(cf, "")
        competitors_summary.append(
            {
                "name": cname,
                "query_mentions": q_hits,
                "pulled_urls": len(domain_pulled_urls.get(dom_match, set())) if dom_match else 0,
                "cited_urls": len(domain_cited_urls.get(dom_match, set())) if dom_match else 0,
            }
        )

    # Third pass: per-trace classification and top-rank warning check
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

    # Top Google & Bing verification queries (deduped exact fan-out strings)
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
            **({} if compact else {"unmatched_cited_urls": len(unmatched_cited_set)}),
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
            **({} if compact else {"unmatched_cited_urls": sorted(unmatched_cited_set)}),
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


def load_trace_file(path: Path) -> list[dict[str, Any]]:
    """Load one JSON or JSONL trace file into a list of trace dicts."""
    text = read_text(path).strip()
    require(bool(text), f"{path} is empty")
    try:
        parsed = decode_json(text, str(path))
    except ValueError:
        # Fallback: JSON Lines (one JSON object per non-empty line)
        rows: list[dict[str, Any]] = []
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped:
                continue
            item = decode_json(stripped, f"{path}:{lineno}")
            require(isinstance(item, dict), f"{path}:{lineno} must be a JSON object")
            rows.append(item)
        require(bool(rows), f"{path} contains no JSON trace objects")
        return rows

    if isinstance(parsed, list):
        require(bool(parsed), f"{path} contains an empty JSON array")
        for idx, item in enumerate(parsed, 1):
            require(isinstance(item, dict), f"{path}[{idx}] must be a JSON object")
        return parsed
    if isinstance(parsed, dict):
        if isinstance(parsed.get("traces"), list) and not (set(parsed.keys()) & _RECOGNIZED_TRACE_KEYS):
            items = parsed["traces"]
            require(bool(items), f"{path}.traces is empty")
            for idx, item in enumerate(items, 1):
                require(isinstance(item, dict), f"{path}.traces[{idx}] must be a JSON object")
            return items
        if isinstance(parsed.get("runs"), list) and not (set(parsed.keys()) & _RECOGNIZED_TRACE_KEYS):
            items = parsed["runs"]
            require(bool(items), f"{path}.runs is empty")
            for idx, item in enumerate(items, 1):
                require(isinstance(item, dict), f"{path}.runs[{idx}] must be a JSON object")
            return items
        return [parsed]
    raise ValueError(f"{path} must contain a JSON object or array of trace objects")


def _render_md(report: Report) -> str:
    s = report["summary"]
    c = report["classification"]
    target = report["target"]
    label = target.get("brand") or target.get("domain") or "All Brands"
    lines = [
        f"# Query Fan-Out Funnel Analysis: {md(label)}",
        "",
        f"- Bucket: `{c['bucket']}`",
        f"- Traces analyzed: {s['traces_analyzed']} (engines: {', '.join(s['engines']) or 'unknown'})",
        f"- Fan-out queries: {s['unique_queries']} unique ({s['recurring_queries']} recurring, {s['total_query_occurrences']} total occurrences)",
        f"- Funnel: {s['total_pulled_urls']} pulled URLs ({s['total_pulled_domains']} domains) -> {s['total_cited_urls']} cited URLs ({s['total_cited_domains']} domains) | Conversion: {s['pulled_to_cited_rate_pct'] if s['pulled_to_cited_rate_pct'] is not None else 'n/a'}%",
    ]
    if target.get("brand") or target.get("domain"):
        lines.append(
            f"- Brand funnel: {s['brand_fanout_queries']} fan-out queries | "
            f"{s['brand_pulled_urls']} pulled URLs -> {s['brand_cited_urls']} cited URLs | "
            f"Brand conversion: {s['brand_pulled_to_cited_rate_pct'] if s['brand_pulled_to_cited_rate_pct'] is not None else 'n/a'}% | "
            f"Citation share: {s['brand_citation_share_pct'] if s['brand_citation_share_pct'] is not None else 'n/a'}%"
        )
    lines.extend(["", "## Recommended Action", "", md(c["recommended_action"])])

    if c["warnings"]:
        lines.extend(["", "## Warnings", ""])
        for w in c["warnings"]:
            lines.append(f"- `[{w['severity'].upper()}] {w['code']}`: {md(w['message'])}")

    mods = {k: v for k, v in report["queries"]["modifier_counts"].items() if v > 0}
    if mods:
        lines.extend(["", "## Query Modifiers", ""])
        lines.append(", ".join(f"`{k}`: {v}" for k, v in mods.items()))

    if report["queries"]["unique"]:
        lines.extend(["", "## Top Fan-Out Queries (Google & Bing Verification)", ""])
        lines.append("| Query | Traces | Share | Modifiers | Brand |")
        lines.append("| --- | ---: | ---: | --- | --- |")
        for q in report["queries"]["unique"][:20]:
            mod_str = ", ".join(q["modifiers"]) if q["modifiers"] else "-"
            lines.append(
                f"| {md(q['query'])} | {q['count']} | {q['trace_share_pct']}% | {md(mod_str)} | {'yes' if q['mentions_brand'] else 'no'} |"
            )

    if report["competitor_queries"]:
        lines.extend(["", "## Competitor Queries", ""])
        for cq in report["competitor_queries"][:15]:
            lines.append(
                f"- {md(cq['query'])} -> competitors: {', '.join(md(x) for x in cq['competitors'])} (traces: {cq['count']})"
            )

    if report["funnel"]["pulled_domains"]:
        lines.extend(["", "## Domain Pulled -> Cited Funnel", ""])
        lines.append("| Domain | Pulled URLs | Cited URLs | Conversion | Brand |")
        lines.append("| --- | ---: | ---: | ---: | --- |")
        for d in report["funnel"]["pulled_domains"][:15]:
            rate = f"{d['pulled_to_cited_rate_pct']}%" if d["pulled_to_cited_rate_pct"] is not None else "n/a"
            lines.append(
                f"| {md(d['domain'])} | {d['pulled_urls']} | {d['cited_urls']} | {rate} | {'yes' if d['is_brand'] else 'no'} |"
            )

    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "--input",
        dest="inputs",
        action="append",
        type=Path,
        required=True,
        help="Path to an exported JSON or JSONL AI search trace file (repeatable)",
    )
    parser.add_argument("--brand", default="", help="Target brand name to classify in fan-out queries and answers")
    parser.add_argument("--domain", default="", help="Target brand domain (e.g., example.com) for pulled/cited URL matching")
    parser.add_argument(
        "--alias",
        dest="aliases",
        action="append",
        default=[],
        help="Additional brand alias or secondary domain (repeatable)",
    )
    parser.add_argument(
        "--fail-on-bucket",
        action="append",
        default=[],
        choices=list(VALID_BUCKETS),
        help="Exit 1 when the classified brand bucket matches this value (repeatable)",
    )
    report_options(parser)


def run(args) -> int:
    traces: list[dict[str, Any]] = []
    for path in args.inputs:
        traces.extend(load_trace_file(path))
    report = analyze_fanout(
        traces,
        brand=args.brand,
        domain=args.domain,
        aliases=list(args.aliases or []),
    )
    emit(args, report, _render_md(report), inputs=tuple(args.inputs))
    fail_buckets = set(args.fail_on_bucket or [])
    if fail_buckets and report["classification"]["bucket"] in fail_buckets:
        return 1
    return 0
