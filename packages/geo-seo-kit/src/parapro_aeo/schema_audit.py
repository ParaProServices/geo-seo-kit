"""Deep Schema.org JSON-LD audit: syntax, @type/field validation, @id graph integrity, and noindex leakage."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from .common import decode_json, emit, md, read_text, report_options, require
from .lint import Document, clean, has_noindex, schema_name
from .network import DEFAULT_TIMEOUT, fetch, normalized
from .vocabulary import DOMAINS, SCHEMA_TYPES

Report = dict[str, Any]

# (required_fields, recommended_fields) per Schema.org @type
TYPE_FIELD_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "Organization": (("name",), ("url", "logo", "sameAs")),
    "WebSite": (("name", "url"), ("publisher", "inLanguage")),
    "WebPage": (("name", "url"), ("description", "isPartOf", "inLanguage")),
    "AboutPage": (("name", "url"), ("description", "isPartOf")),
    "ContactPage": (("name", "url"), ("description", "isPartOf")),
    "CollectionPage": (("name", "url"), ("description", "isPartOf")),
    "ItemPage": (("name", "url"), ("description", "isPartOf")),
    "ProfilePage": (("name", "url"), ("mainEntity", "isPartOf")),
    "SearchResultsPage": (("name", "url"), ("isPartOf",)),
    "Article": (
        ("headline", "author", "datePublished"),
        ("publisher", "image", "dateModified", "mainEntityOfPage", "description"),
    ),
    "NewsArticle": (
        ("headline", "author", "datePublished"),
        ("publisher", "image", "dateModified", "mainEntityOfPage", "description"),
    ),
    "BlogPosting": (
        ("headline", "author", "datePublished"),
        ("publisher", "image", "dateModified", "mainEntityOfPage", "description"),
    ),
    "ScholarlyArticle": (
        ("headline", "author", "datePublished"),
        ("publisher", "dateModified", "mainEntityOfPage", "description"),
    ),
    "TechArticle": (
        ("headline", "author", "datePublished"),
        ("publisher", "dateModified", "mainEntityOfPage", "description"),
    ),
    "FAQPage": (("mainEntity",), ("name", "url")),
    "Question": (("name", "acceptedAnswer"), ()),
    "Answer": (("text",), ()),
    "Dataset": (("name", "description"), ("url", "creator", "license", "distribution", "dateModified")),
    "SoftwareApplication": (("name", "applicationCategory"), ("operatingSystem", "offers", "url", "description")),
    "WebApplication": (("name", "applicationCategory"), ("operatingSystem", "offers", "url", "description")),
    "MobileApplication": (("name", "applicationCategory"), ("operatingSystem", "offers", "url", "description")),
    "BreadcrumbList": (("itemListElement",), ()),
    "HowTo": (("name", "step"), ("description", "totalTime")),
    "Person": (("name",), ("url", "sameAs", "jobTitle")),
    "LegalService": (("name",), ("url", "areaServed", "description")),
    "Product": (("name",), ("image", "description", "offers", "brand", "sku", "aggregateRating")),
    "Offer": (("price", "priceCurrency"), ("availability", "url", "itemCondition", "seller")),
    "LocalBusiness": (
        ("name", "address"),
        ("telephone", "url", "openingHoursSpecification", "geo", "image", "priceRange"),
    ),
    "Event": (
        ("name", "startDate", "location"),
        ("endDate", "description", "image", "offers", "organizer", "eventStatus", "eventAttendanceMode"),
    ),
}

_PUBLISHER_TRUST_FIELDS = ("contactPoint", "publishingPrinciples", "correctionsPolicy", "actionableFeedbackPolicy")
_CONTENT_TRUST_FIELDS = ("reviewedBy", "lastReviewed", "citation")
TRUST_RECOMMENDED_FIELDS = {
    "Organization": (*_PUBLISHER_TRUST_FIELDS, "address"),
    "LegalService": _PUBLISHER_TRUST_FIELDS,
    "Person": ("affiliation", "knowsAbout", "hasCredential"),
    **dict.fromkeys(
        ("Article", "NewsArticle", "BlogPosting", "ScholarlyArticle", "TechArticle", "WebPage"),
        _CONTENT_TRUST_FIELDS,
    ),
}

_LEAKAGE_FIELDS = ("url", "@id", "sameAs", "mainEntityOfPage")
_PRICE_SPEC_TYPES = frozenset(
    {
        "PriceSpecification",
        "UnitPriceSpecification",
        "CompoundPriceSpecification",
        "DeliveryChargeSpecification",
        "PaymentChargeSpecification",
    }
)


def _offer_price_spec_has_field(node: dict[str, Any], field_name: str) -> bool:
    """Return True if Offer.priceSpecification supplies a non-empty pricing field."""
    for spec in _as_list(node.get("priceSpecification")):
        if not isinstance(spec, dict) or _is_id_only_ref(spec):
            continue
        spec_types = _types(spec)
        if spec_types and not any(st in _PRICE_SPEC_TYPES for st in spec_types):
            continue
        if _is_nonempty(spec.get(field_name)):
            return True
    return False


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _is_nonempty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _types(node: dict[str, Any]) -> list[str]:
    return [schema_name(t.strip()) for t in _as_list(node.get("@type")) if isinstance(t, str) and t.strip()]


def _is_schema_context(ctx: Any) -> bool:
    for item in _as_list(ctx):
        if isinstance(item, str) and item.strip().rstrip("/") in (
            "https://schema.org",
            "http://schema.org",
        ):
            return True
        if isinstance(item, dict):
            vocab = str(item.get("@vocab", "")).strip().rstrip("/")
            if vocab in ("https://schema.org", "http://schema.org"):
                return True
    return False


def _format_host_port(sp) -> str:
    host = (sp.hostname or "").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = sp.port
    except ValueError:
        port = None
    scheme = sp.scheme.lower()
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        return f"{host}:{port}"
    return host


def _validate_raw_http_ref(raw: str):
    raw_sp = urlsplit(raw)
    scheme = raw_sp.scheme.lower()
    if scheme in ("http", "https"):
        if not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc):
            raise ValueError("Invalid HTTP(S) URL")
        _ = raw_sp.port
    elif raw.startswith("//") and (not raw_sp.hostname or any(ch.isspace() for ch in raw_sp.netloc)):
        raise ValueError("Invalid scheme-relative URL")
    return raw_sp


def _norm_url_pair(url: str, base_url: str = "") -> tuple[str, str]:
    """Return (normalized_with_fragment, normalized_without_fragment) for reliable noindex matching."""
    raw = str(url or "").strip()
    if not raw:
        return ("", "")
    sp_raw = _validate_raw_http_ref(raw)
    if base_url and not sp_raw.scheme:
        _validate_raw_http_ref(str(base_url).strip())
        raw = urljoin(base_url, raw)
    sp = urlsplit(raw)
    scheme = sp.scheme.lower()
    if scheme in ("http", "https"):
        if not sp.hostname or any(ch.isspace() for ch in sp.netloc):
            raise ValueError("Invalid HTTP(S) URL")
        _ = sp.port
    if scheme not in ("http", "https") or not sp.hostname:
        return (raw.casefold(), raw.split("#", 1)[0].casefold())
    try:
        base = normalized(raw)
    except ValueError:
        path = sp.path or "/"
        base = f"{scheme}://{_format_host_port(sp)}{path}" + (f"?{sp.query}" if sp.query else "")
    bs = urlsplit(base)
    path = bs.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    no_frag = f"{bs.scheme.lower()}://{_format_host_port(bs)}{path}" + (
        f"?{bs.query}" if bs.query else ""
    )
    with_frag = f"{no_frag}#{sp.fragment}" if sp.fragment else no_frag
    return (with_frag, no_frag)


def _try_norm_url_pair(url: str, base_url: str = "") -> tuple[str, str] | None:
    try:
        return _norm_url_pair(url, base_url=base_url)
    except ValueError:
        return None


def _extract_noindex_signals(html: str | None, x_robots_tags: list[str]) -> tuple[bool, list[str]]:
    sources: list[str] = []
    if html:
        doc = Document(html)
        for node in doc.tags["meta"]:
            name = node.attrs.get("name", "").lower()
            if name in ("robots", "googlebot") or name.endswith("bot"):
                content = node.attrs.get("content", "").lower()
                if has_noindex(content):
                    sources.append(f"meta:{name}={clean(content)}")
    for hdr in x_robots_tags:
        low = str(hdr or "").lower()
        if has_noindex(low):
            sources.append(f"x-robots-tag:{clean(low)}")
    return (bool(sources), sources)


def _extract_jsonld_scripts(html: str) -> list[str]:
    doc = Document(html)
    raw_blocks: list[str] = []
    for node in doc.tags["script"]:
        kind = node.attrs.get("type", "").split(";", 1)[0].strip().lower()
        if kind == "application/ld+json":
            raw_blocks.append(node.raw())
    return raw_blocks


def _is_id_only_ref(obj: dict[str, Any]) -> bool:
    keys = set(obj.keys())
    return keys == {"@id"} and isinstance(obj.get("@id"), str) and bool(obj["@id"].strip())


def _extract_urls_from_value(value: Any) -> list[str]:
    urls: list[str] = []
    if isinstance(value, str):
        s = value.strip()
        if s:
            urls.append(s)
    elif isinstance(value, dict):
        for k in ("@id", "url"):
            v = value.get(k)
            if isinstance(v, str) and v.strip():
                urls.append(v.strip())
    elif isinstance(value, list):
        for item in value:
            urls.extend(_extract_urls_from_value(item))
    return urls


def _find_cycles(edges: dict[str, set[str]]) -> list[list[str]]:
    """Deterministic 3-color DFS cycle detector returning unique normalized cycles."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = defaultdict(int)
    path: list[str] = []
    seen_canonical: set[tuple[str, ...]] = set()
    cycles: list[list[str]] = []

    nodes = sorted(set(edges.keys()) | {t for targets in edges.values() for t in targets})

    # A flat @graph can contain chains longer than Python's call stack.
    for node in nodes:
        if color[node] != WHITE:
            continue
        color[node] = GRAY
        path.append(node)
        stack = [iter(sorted(edges.get(node, ())))]
        while stack:
            v = next(stack[-1], None)
            if v is None:
                stack.pop()
                color[path.pop()] = BLACK
                continue
            if color[v] == GRAY:
                idx = path.index(v)
                cyc = path[idx:]
                # Canonicalize rotation by lexicographically smallest node
                min_i = min(range(len(cyc)), key=lambda i: cyc[i])
                canon = tuple(cyc[min_i:] + cyc[:min_i])
                if canon not in seen_canonical:
                    seen_canonical.add(canon)
                    cycles.append([*canon, canon[0]])
            elif color[v] == WHITE:
                color[v] = GRAY
                path.append(v)
                stack.append(iter(sorted(edges.get(v, ()))))
    return cycles


def _walk_schema_documents(
    add_finding,
    _id_key,
    referenced_ids,
    edges,
    ref_sources,
    _check_leakage,
    defined_ids_by_key,
    raw_defined_ids,
    unique_types,
    pending_faq_refs,
    pending_dataset_creator_refs,
    _validate_dataset_creator_node,
    nodes_report,
    parsed_docs,
    trust_advisories=None,
):
    def _audit_node(
        node: dict[str, Any],
        block_num: int,
        parent_key: str | None = None,
        parent_raw_id: str | None = None,
        is_top_level: bool = False,
        depth: int = 0,
    ) -> None:
        if depth > 40:
            add_finding(
                "schema_excessive_nesting",
                "high",
                f"JSON-LD block #{block_num} exceeds maximum nesting depth (40).",
                "Flatten deeply nested JSON-LD using top-level `@graph` nodes linked by `@id`.",
            )
            return

        if _is_id_only_ref(node):
            ref_id = node["@id"].strip()
            ref_key = _id_key(ref_id)
            referenced_ids.add(ref_id)
            if parent_key:
                edges[parent_key].add(ref_key)
                ref_sources[ref_id].append(parent_raw_id or parent_key)
            else:
                ref_sources[ref_id].append(f"block#{block_num}")
            _check_leakage(node, ref_id, [])
            return

        node_id = node.get("@id", "").strip() if isinstance(node.get("@id"), str) else ""
        node_key = _id_key(node_id) if node_id else ""
        raw_types = _as_list(node.get("@type"))
        invalid_raw_types = [t for t in raw_types if not (isinstance(t, str) and t.strip())]
        types = _types(node)

        if parent_key and node_key:
            edges[parent_key].add(node_key)

        # Record @id definition if node defines a type or properties beyond @id/@context
        extra_keys = set(node.keys()) - {"@id", "@context"}
        if node_key and (types or extra_keys):
            defined_ids_by_key[node_key].append(
                {"block": block_num, "types": types, "raw_id": node_id, "node": node}
            )
            raw_defined_ids.add(node_id)

        if invalid_raw_types:
            add_finding(
                "schema_invalid_type",
                "high",
                f"JSON-LD node in block #{block_num} has invalid `@type` entry: {invalid_raw_types!r}.",
                "Use non-empty Schema.org class name strings in `@type`.",
            )

        if not types:
            # Top-level or nested node without @type and not an @id-only ref
            if not invalid_raw_types and (is_top_level or extra_keys):
                add_finding(
                    "schema_missing_type",
                    "high",
                    f"JSON-LD node in block #{block_num}"
                    + (f" (`@id`: {node_id})" if node_id else "")
                    + " is missing `@type`.",
                    "Declare a valid Schema.org `@type` on every structured-data entity definition.",
                )
        else:
            if trust_advisories is not None:
                missing_trust = sorted({
                    prop for kind in types for prop in TRUST_RECOMMENDED_FIELDS.get(kind, ())
                    if not _is_nonempty(node.get(prop))
                })
                if missing_trust:
                    trust_advisories.append({
                        "block": block_num, "id": node_id or None, "types": types,
                        "trust_recommended_missing": missing_trust,
                    })
            _audit_typed_node(
                types=types,
                unique_types=unique_types,
                add_finding=add_finding,
                block_num=block_num,
                node=node,
                node_id=node_id,
                pending_faq_refs=pending_faq_refs,
                _id_key=_id_key,
                pending_dataset_creator_refs=pending_dataset_creator_refs,
                _validate_dataset_creator_node=_validate_dataset_creator_node,
                nodes_report=nodes_report,
            )

        _check_leakage(node, node_id, types)

        # Recurse into nested dicts/lists
        current_key = node_key or parent_key
        current_raw_id = node_id or parent_raw_id
        for key, val in node.items():
            if key in ("@context", "@type", "@id"):
                continue
            if isinstance(val, dict):
                _audit_node(
                    val,
                    block_num,
                    parent_key=current_key,
                    parent_raw_id=current_raw_id,
                    is_top_level=False,
                    depth=depth + 1,
                )
            elif isinstance(val, list):
                for elem in val:
                    if isinstance(elem, dict):
                        _audit_node(
                            elem,
                            block_num,
                            parent_key=current_key,
                            parent_raw_id=current_raw_id,
                            is_top_level=False,
                            depth=depth + 1,
                        )

    for block_num, doc_obj in parsed_docs:
        if not doc_obj:
            add_finding(
                "schema_empty_block",
                "high",
                f"JSON-LD block #{block_num} is empty (`{{}}` or `[]`).",
                "Remove empty JSON-LD blocks or populate valid Schema.org entities.",
            )
            continue
        roots = _as_list(doc_obj)
        for root in roots:
            if not isinstance(root, dict):
                add_finding(
                    "schema_invalid_root",
                    "high",
                    f"JSON-LD block #{block_num} root entry must be a JSON object.",
                    "Ensure every top-level JSON-LD document is an object with `@context`.",
                )
                continue
            if not _is_schema_context(root.get("@context")):
                add_finding(
                    "schema_invalid_context",
                    "medium",
                    f"JSON-LD block #{block_num} is missing or has non-Schema.org `@context`.",
                    "Set `\"@context\": \"https://schema.org\"` on the root JSON-LD object.",
                )
            if "@graph" in root:
                graph = root["@graph"]
                if not isinstance(graph, list) or not graph:
                    add_finding(
                        "schema_invalid_graph",
                        "high",
                        f"JSON-LD block #{block_num} `@graph` must be a non-empty array.",
                        "Provide one or more typed Schema.org objects inside `@graph`.",
                    )
                    continue
                for gnode in graph:
                    if isinstance(gnode, dict):
                        _audit_node(gnode, block_num, parent_key=None, parent_raw_id=None, is_top_level=True, depth=0)
                    else:
                        add_finding(
                            "schema_invalid_graph_node",
                            "high",
                            f"JSON-LD block #{block_num} `@graph` contains a non-object entry.",
                            "Ensure every item inside `@graph` is a JSON object.",
                        )
            else:
                _audit_node(root, block_num, parent_key=None, parent_raw_id=None, is_top_level=True, depth=0)


def _audit_typed_node(
    types,
    unique_types,
    add_finding,
    block_num,
    node,
    node_id,
    pending_faq_refs,
    _id_key,
    pending_dataset_creator_refs,
    _validate_dataset_creator_node,
    nodes_report,
):
    missing_req: list[str] = []
    missing_rec: list[str] = []
    unknown_types: list[str] = []
    for t in types:
        unique_types.add(t)
        if t not in SCHEMA_TYPES:
            unknown_types.append(t)
            add_finding(
                "schema_unknown_type",
                "medium",
                f"Unknown Schema.org `@type`: `{t}` in block #{block_num}.",
                "Use a standard Schema.org class name (case-sensitive).",
            )
        if t in TYPE_FIELD_RULES:
            req_fields, rec_fields = TYPE_FIELD_RULES[t]
            for rf in req_fields:
                present = _is_nonempty(node.get(rf))
                if (
                    not present
                    and t == "Offer"
                    and rf in ("price", "priceCurrency")
                ):
                    present = _offer_price_spec_has_field(node, rf)
                if not present:
                    missing_req.append(rf)
                    add_finding(
                        "schema_missing_required_field",
                        "high",
                        f"`{t}` node"
                        + (f" (`@id`: {node_id})" if node_id else "")
                        + f" is missing required field `{rf}`.",
                        f"Add a non-empty `{rf}` property to the `{t}` JSON-LD node.",
                    )
            for recf in rec_fields:
                if not _is_nonempty(node.get(recf)):
                    missing_rec.append(recf)
                    add_finding(
                        "schema_missing_recommended_field",
                        "low",
                        f"`{t}` node"
                        + (f" (`@id`: {node_id})" if node_id else "")
                        + f" is missing recommended field `{recf}`.",
                        f"Consider adding `{recf}` to strengthen entity richness for `{t}`.",
                    )

    # Vocabulary property domain check
    valid_known = [t for t in types if t in SCHEMA_TYPES]
    if valid_known:
        for prop, allowed_types in DOMAINS.items():
            if prop in node and not any(t in allowed_types for t in valid_known):
                add_finding(
                    "schema_property_domain",
                    "medium",
                    f"Property `{prop}` is outside Schema.org domain for `@type` {valid_known}.",
                    f"Move `{prop}` onto an appropriate entity type or remove it.",
                )

    # Specialized nested validation: FAQPage, BreadcrumbList & Dataset
    if "FAQPage" in types and _is_nonempty(node.get("mainEntity")):
        questions = _as_list(node.get("mainEntity"))
        for q in questions:
            if isinstance(q, dict) and _is_id_only_ref(q):
                raw_ref = q["@id"].strip()
                pending_faq_refs.append((_id_key(raw_ref), raw_ref))
                continue
            if isinstance(q, dict) and "Question" in _types(q):
                continue
            add_finding(
                "schema_faq_invalid_item",
                "high",
                "FAQPage `mainEntity` entry must have `@type: Question`.",
                "Wrap each FAQ item as `@type: Question` with `name` and `acceptedAnswer`.",
            )
    if "BreadcrumbList" in types and _is_nonempty(node.get("itemListElement")):
        items = _as_list(node.get("itemListElement"))
        for pos_idx, item in enumerate(items, 1):
            if isinstance(item, dict) and (
                _is_id_only_ref(item) or (_is_nonempty(item.get("position")) and _is_nonempty(item.get("name")))
            ):
                continue
            add_finding(
                "schema_breadcrumb_invalid_item",
                "medium",
                f"BreadcrumbList item #{pos_idx} is missing `position` or `name`.",
                "Ensure each `ListItem` in `BreadcrumbList.itemListElement` has `position`, `name`, and `item` URL.",
            )
    if "Dataset" in types and _is_nonempty(node.get("creator")):
        creators = _as_list(node.get("creator"))
        for c_idx, creator in enumerate(creators, 1):
            if isinstance(creator, dict):
                if _is_id_only_ref(creator):
                    raw_ref = creator["@id"].strip()
                    pending_dataset_creator_refs.append((c_idx, _id_key(raw_ref), raw_ref))
                    continue
                _validate_dataset_creator_node(creator, c_idx)
            else:
                add_finding(
                    "schema_dataset_creator_type",
                    "medium",
                    f"Dataset `creator` entry #{c_idx} is a `{type(creator).__name__}` instead of a typed JSON-LD object. Google Search Console's Dataset validator only accepts `Organization` or `Person` objects for `Dataset.creator` (Supported types: [http://schema.org/Person, http://schema.org/Organization]) and rejects plain strings or subtypes like `GovernmentOrganization` (alert WNC-10030322).",
                    'Change `Dataset.creator.@type` to `"Organization"` or `"Person"` (wrap plain strings in `{"@type": "Organization", "name": "..."}`).',
                )

    nodes_report.append(
        {
            "block": block_num,
            "id": node_id or None,
            "types": types,
            "unknown_types": unknown_types,
            "missing_required": sorted(set(missing_req)),
            "missing_recommended": sorted(set(missing_rec)),
        }
    )


def _leakage_checker(valid_base, seen_bad_urls, add_finding, noindex_index, seen_leaks, leaked_refs):
    def _check_leakage(node: dict[str, Any], node_id: str, node_types: list[str]) -> None:
        for field_name in _LEAKAGE_FIELDS:
            if field_name not in node:
                continue
            for val in _extract_urls_from_value(node[field_name]):
                normed = _try_norm_url_pair(val, base_url=valid_base)
                if normed is None:
                    if (field_name, val) not in seen_bad_urls:
                        seen_bad_urls.add((field_name, val))
                        add_finding(
                            "schema_invalid_url",
                            "medium",
                            f"JSON-LD `{field_name}` contains malformed URL `{val}`.",
                            "Fix malformed URL syntax in JSON-LD.",
                        )
                    continue
                if not noindex_index:
                    continue
                wf, nf = normed
                matched = noindex_index.get(wf) or noindex_index.get(nf)
                if matched:
                    sig = (field_name, val, matched)
                    if sig not in seen_leaks:
                        seen_leaks.add(sig)
                        leaked_refs.append(
                            {
                                "field": field_name,
                                "value": val,
                                "matched_noindex_url": matched,
                                "node_id": node_id or None,
                                "node_types": node_types,
                            }
                        )
                        add_finding(
                            "schema_references_noindex_url",
                            "high",
                            f"JSON-LD `{field_name}` references noindex URL `{val}` (matches `{matched}`).",
                            "Remove noindex URLs from structured data (`url`, `@id`, `sameAs`, `mainEntityOfPage`) or make the target page indexable.",
                        )
    return _check_leakage


def _id_resolver(valid_base):
    def _id_key(value: str) -> str:
        raw = value.strip()
        if not raw:
            return ""
        # Resolve local fragments and relative paths against the document URL when available.
        try:
            sp_raw = urlsplit(raw)
        except ValueError:
            return raw
        key = urljoin(valid_base, raw) if valid_base and not sp_raw.scheme else raw
        # Canonicalize scheme, host, normalized non-default port, and empty root path
        # so `#org`, `https://site#org`, and `https://site/#org` map to one canonical key.
        try:
            parts = urlsplit(key)
        except ValueError:
            return key
        if parts.scheme.lower() in ("http", "https") and parts.hostname:
            host_port = _format_host_port(parts)
            path = parts.path or "/"
            frag = f"#{parts.fragment}" if parts.fragment else ""
            query = f"?{parts.query}" if parts.query else ""
            return f"{parts.scheme.lower()}://{host_port}{path}{query}{frag}"
        return key
    return _id_key


def _parse_schema_blocks(html, raw_jsonld_texts, add_finding, jsonld_blocks):
    parsed_docs: list[tuple[int, Any]] = []
    syntax_errors = 0
    raw_texts: list[str] = []
    if html is not None:
        raw_texts.extend(_extract_jsonld_scripts(html))
    if raw_jsonld_texts is not None:
        raw_texts.extend(raw_jsonld_texts)

    for idx, raw in enumerate(raw_texts):
        raw = raw.strip().lstrip("\ufeff")
        if not raw:
            syntax_errors += 1
            add_finding(
                "schema_jsonld_syntax_error",
                "high",
                f"JSON-LD block #{idx + 1} is empty.",
                "Remove empty <script type=\"application/ld+json\"> blocks or populate valid Schema.org JSON-LD.",
            )
            continue
        try:
            doc_obj = decode_json(raw, f"jsonld[{idx + 1}]")
            parsed_docs.append((idx + 1, doc_obj))
        except (ValueError, RecursionError) as exc:
            syntax_errors += 1
            add_finding(
                "schema_jsonld_syntax_error",
                "high",
                f"JSON-LD block #{idx + 1} failed JSON parsing: {exc}",
                "Fix invalid JSON syntax, duplicate keys, or trailing commas in the JSON-LD script block.",
            )

    if jsonld_blocks is not None:
        offset = len(raw_texts)
        for idx, obj in enumerate(jsonld_blocks):
            parsed_docs.append((offset + idx + 1, obj))

    total_blocks = len(raw_texts) + (len(jsonld_blocks) if jsonld_blocks is not None else 0)
    return parsed_docs, syntax_errors, total_blocks


def audit_schema(
    *,
    html: str | None = None,
    jsonld_blocks: list[Any] | None = None,
    raw_jsonld_texts: list[str] | None = None,
    url: str = "",
    x_robots_tags: list[str] | None = None,
    noindex_urls: list[str] | None = None,
    mode: str = "offline",
    include_trust_advisories: bool = False,
) -> Report:
    """Audit Schema.org JSON-LD syntax, types, required/recommended fields, @id graph integrity, and noindex leakage."""
    require(
        html is not None or jsonld_blocks is not None or raw_jsonld_texts is not None,
        "Provide HTML or JSON-LD content to audit",
    )
    target_url = url or "offline://page"
    findings: list[dict[str, Any]] = []

    def add_finding(code: str, severity: str, message: str, fix: str) -> None:
        findings.append(
            {
                "code": code,
                "severity": severity,
                "url": target_url,
                "message": message,
                "fix": fix,
            }
        )

    # 1. Extract raw JSON-LD blocks & parse
    parsed_docs, syntax_errors, total_blocks = _parse_schema_blocks(
        html,
        raw_jsonld_texts,
        add_finding,
        jsonld_blocks,
    )

    # 2. Detect page noindex status
    page_is_noindex, page_noindex_sources = _extract_noindex_signals(html, x_robots_tags or [])
    page_norm = _try_norm_url_pair(url) if url else None
    if url and page_norm is None:
        add_finding(
            "schema_invalid_canonical_url",
            "medium",
            f"Malformed canonical URL `{url}`.",
            "Provide a valid absolute HTTP(S) canonical URL.",
        )
    valid_base = url if page_norm is not None else ""

    noindex_index: dict[str, str] = {}
    noindex_urls_clean = [u.strip() for u in (noindex_urls or []) if str(u).strip()]
    for nu in noindex_urls_clean:
        normed_nu = _try_norm_url_pair(nu, base_url=valid_base)
        if normed_nu is None:
            add_finding(
                "schema_invalid_url",
                "medium",
                f"Malformed noindex URL `{nu}`.",
                "Provide valid absolute HTTP(S) URLs in noindex_urls.",
            )
            continue
        wf, nf = normed_nu
        if wf:
            noindex_index[wf] = nu
        if nf:
            noindex_index[nf] = nu
    if page_norm is not None:
        u_wf, u_nf = page_norm
        if u_wf in noindex_index or u_nf in noindex_index:
            page_is_noindex = True
            page_noindex_sources.append("noindex_urls_list")

    if total_blocks == 0 and not page_is_noindex:
        add_finding(
            "schema_missing_jsonld",
            "medium",
            "No JSON-LD structured data blocks found on indexable page.",
            "Add Schema.org JSON-LD (e.g., Organization, WebSite, WebPage, Article, FAQPage) matching visible SSR content.",
        )

    _id_key = _id_resolver(valid_base)

    # 3. Walk JSON-LD graph: collect nodes, @id definitions, @id references, edges, and noindex leaks
    nodes_report: list[dict[str, Any]] = []
    trust_advisories: list[dict[str, Any]] | None = [] if include_trust_advisories else None
    defined_ids_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    raw_defined_ids: set[str] = set()
    referenced_ids: set[str] = set()
    ref_sources: dict[str, list[str]] = defaultdict(list)
    edges: dict[str, set[str]] = defaultdict(set)
    leaked_refs: list[dict[str, Any]] = []
    seen_leaks: set[tuple[str, str, str]] = set()
    seen_bad_urls: set[tuple[str, str]] = set()
    unique_types: set[str] = set()
    pending_faq_refs: list[tuple[str, str]] = []
    pending_dataset_creator_refs: list[tuple[int, str, str]] = []

    def _validate_dataset_creator_node(creator: dict[str, Any], c_idx: int, ref_label: str | None = None) -> None:
        raw_c_types = _as_list(creator.get("@type"))
        c_types = _types(creator)
        invalid_c_types = [t for t in c_types if t not in {"Person", "Organization"}]
        if not c_types or len(c_types) != len(raw_c_types) or invalid_c_types:
            found_desc = (
                f"`@type`: {c_types[0] if len(c_types) == 1 else c_types}"
                if c_types and len(c_types) == len(raw_c_types)
                else (f"invalid `@type`: {raw_c_types!r}" if raw_c_types else "missing `@type`")
            )
            via_ref = f" (via `@id`: `{ref_label}`)" if ref_label else ""
            add_finding(
                "schema_dataset_creator_type",
                "medium",
                f"Dataset `creator` entry #{c_idx}{via_ref} has {found_desc}. Google Search Console's Dataset validator only accepts `Organization` or `Person` for `Dataset.creator` (Supported types: [http://schema.org/Person, http://schema.org/Organization]) and rejects subtypes like `GovernmentOrganization` (alert WNC-10030322).",
                'Change `Dataset.creator.@type` to `"Organization"` or `"Person"`.',
            )

    _check_leakage = _leakage_checker(
        valid_base,
        seen_bad_urls,
        add_finding,
        noindex_index,
        seen_leaks,
        leaked_refs,
    )

    _walk_schema_documents(
        add_finding=add_finding,
        _id_key=_id_key,
        referenced_ids=referenced_ids,
        edges=edges,
        ref_sources=ref_sources,
        _check_leakage=_check_leakage,
        defined_ids_by_key=defined_ids_by_key,
        raw_defined_ids=raw_defined_ids,
        unique_types=unique_types,
        pending_faq_refs=pending_faq_refs,
        pending_dataset_creator_refs=pending_dataset_creator_refs,
        _validate_dataset_creator_node=_validate_dataset_creator_node,
        nodes_report=nodes_report,
        parsed_docs=parsed_docs,
        trust_advisories=trust_advisories,
    )

    # 3b. Second pass: validate locally defined @id references for FAQPage.mainEntity & Dataset.creator
    for ref_key, raw_ref in pending_faq_refs:
        defs = defined_ids_by_key.get(ref_key)
        if not defs:
            continue
        if not any("Question" in d["types"] for d in defs):
            found_types = sorted({t for d in defs for t in d["types"]})
            add_finding(
                "schema_faq_invalid_item",
                "high",
                f"FAQPage `mainEntity` reference `{raw_ref}` resolves to `@type` {found_types or ['missing']} instead of `Question`.",
                "Ensure every FAQPage `mainEntity` `@id` reference resolves to a `@type: Question` node.",
            )

    for c_idx, ref_key, raw_ref in pending_dataset_creator_refs:
        defs = defined_ids_by_key.get(ref_key)
        if not defs:
            continue
        for d in defs:
            _validate_dataset_creator_node(d["node"], c_idx, ref_label=raw_ref)

    # 4. @id graph integrity checks (all canonicalized via _id_key)
    duplicate_ids = sorted(id_key for id_key, defs in defined_ids_by_key.items() if len(defs) > 1)
    for dup in duplicate_ids:
        defs = defined_ids_by_key[dup]
        blocks = [d["block"] for d in defs]
        raw_forms = sorted({d["raw_id"] for d in defs})
        forms_note = f" (forms {raw_forms})" if len(raw_forms) > 1 else ""
        add_finding(
            "schema_duplicate_id",
            "high",
            f"Duplicate `@id` definition `{dup}`{forms_note} appears {len(defs)} times (blocks {blocks}).",
            "Define each `@id` entity once and reference it elsewhere with `{\"@id\": \"...\"}`.",
        )

    defined_keys = set(defined_ids_by_key.keys())
    dangling_refs = sorted(ref_id for ref_id in referenced_ids if _id_key(ref_id) not in defined_keys)
    page_base_nf = page_norm[1] if page_norm is not None else ""
    for dref in dangling_refs:
        dref_norm = _try_norm_url_pair(dref, base_url=valid_base) if (page_base_nf and "#" in dref) else None
        is_local_frag = dref.startswith("#") or (dref_norm is not None and dref_norm[1] == page_base_nf)
        sev = "high" if is_local_frag else "medium"
        add_finding(
            "schema_dangling_id_ref",
            sev,
            f"Dangling `@id` reference `{dref}` is referenced (from {', '.join(sorted(set(ref_sources[dref]))[:3])}) but never defined in page JSON-LD.",
            f"Add the `{dref}` entity definition to `@graph` or fix the typo in the `@id` URI.",
        )

    cycles = _find_cycles(edges)
    for cyc in cycles:
        add_finding(
            "schema_id_cycle",
            "high",
            f"Cycle detected in JSON-LD `@id` graph: {' -> '.join(cyc)}.",
            "Break circular `@id` references so entities form a clean acyclic hierarchy (e.g., WebPage -> WebSite -> Organization).",
        )

    # 5. Noindex page emitting rich JSON-LD
    emits_jsonld_on_noindex = page_is_noindex and len(nodes_report) > 0
    if emits_jsonld_on_noindex:
        add_finding(
            "schema_jsonld_on_noindex_page",
            "medium",
            f"Page is marked noindex ({', '.join(page_noindex_sources)}) yet emits {len(nodes_report)} JSON-LD node(s) ({', '.join(sorted(unique_types))}).",
            "Suppress rich entity JSON-LD on noindex pages or remove the unintended noindex directive.",
        )

    # 6. Informational note for FAQPage (Google removed FAQPage rich results on 2026-05-07)
    if "FAQPage" in unique_types:
        add_finding(
            "schema_faqpage_google_rich_result_removed",
            "info",
            "FAQPage JSON-LD detected. Google removed FAQPage rich results from Search on 2026-05-07; keep FAQPage for entity/AI clarity rather than expecting Google SERP FAQ rich snippets.",
            "No urgent change required — FAQPage remains valid Schema.org for AI/entity clarity, though Google Search no longer displays FAQPage rich results (removed 2026-05-07).",
        )

    counts = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        sev = f["severity"]
        counts[sev if sev in counts else "info"] += 1

    ok = counts["high"] == 0 and counts["medium"] == 0

    return {
        "ok": ok,
        "mode": mode,
        "url": url or None,
        "summary": {
            **counts,
            "total_findings": len(findings),
            "blocks_found": total_blocks,
            "syntax_errors": syntax_errors,
            "nodes_audited": len(nodes_report),
            "unique_types": sorted(unique_types),
            "defined_ids": len(defined_ids_by_key),
            "duplicate_ids": len(duplicate_ids),
            "dangling_refs": len(dangling_refs),
            "cycles": len(cycles),
            "noindex_leakage_count": len(leaked_refs) + (1 if emits_jsonld_on_noindex else 0),
        },
        "nodes": nodes_report,
        "id_graph": {
            "defined_ids": sorted(defined_ids_by_key.keys()),
            "duplicate_ids": duplicate_ids,
            "referenced_ids": sorted(referenced_ids),
            "dangling_refs": dangling_refs,
            "cycles": cycles,
        },
        "noindex_leakage": {
            "page_is_noindex": page_is_noindex,
            "page_noindex_sources": page_noindex_sources,
            "emits_jsonld_on_noindex_page": emits_jsonld_on_noindex,
            "noindex_urls_checked": noindex_urls_clean,
            "referenced_noindex_urls": leaked_refs,
        },
        "findings": findings,
        **({"trust_advisories": trust_advisories} if trust_advisories is not None else {}),
    }


def audit_schema_online(
    url: str,
    *,
    noindex_urls: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    include_trust_advisories: bool = False,
) -> Report:
    """Fetch a public HTTPS page over SSRF-safe transport and run full Schema.org JSON-LD audit."""
    resp = fetch(
        url,
        timeout=timeout,
        extra_headers={"Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.8"},
    )
    if resp.error or resp.status != 200:
        err = resp.error or f"HTTP {resp.status}"
        return {
            "ok": False,
            "mode": "online",
            "url": resp.url,
            "summary": {"high": 1, "medium": 0, "low": 0, "info": 0, "total_findings": 1},
            "nodes": [],
            "id_graph": {
                "defined_ids": [],
                "duplicate_ids": [],
                "referenced_ids": [],
                "dangling_refs": [],
                "cycles": [],
            },
            "noindex_leakage": {
                "page_is_noindex": False,
                "page_noindex_sources": [],
                "emits_jsonld_on_noindex_page": False,
                "noindex_urls_checked": list(noindex_urls or []),
                "referenced_noindex_urls": [],
            },
            "findings": [
                {
                    "code": "schema_fetch_failed",
                    "severity": "high",
                    "url": resp.url,
                    "message": f"Failed to fetch {url}: {err}",
                    "fix": "Ensure the URL is publicly reachable and returns HTTP 200 text/html.",
                }
            ],
            **({"trust_advisories": []} if include_trust_advisories else {}),
        }
    hop = resp.hops[-1] if resp.hops else {}
    x_robots = hop.get("x_robots_tag") or []
    return audit_schema(
        html=resp.body,
        url=resp.url,
        x_robots_tags=x_robots,
        noindex_urls=noindex_urls,
        mode="online",
        include_trust_advisories=include_trust_advisories,
    )


def _render_md(report: Report) -> str:
    s = report.get("summary") or {}
    status = "PASS" if report.get("ok") else "FAIL"
    lines = [
        f"# Schema.org JSON-LD Audit: {status}",
        "",
        f"- Mode: `{report.get('mode')}`",
        f"- URL: {md(report.get('url') or 'offline')}",
        f"- Blocks: {s.get('blocks_found', 0)} (syntax errors: {s.get('syntax_errors', 0)})",
        f"- Nodes audited: {s.get('nodes_audited', 0)} | Types: {', '.join(s.get('unique_types') or []) or 'none'}",
        f"- `@id` graph: defined={s.get('defined_ids', 0)}, duplicates={s.get('duplicate_ids', 0)}, dangling={s.get('dangling_refs', 0)}, cycles={s.get('cycles', 0)}",
        f"- Noindex leakage: {s.get('noindex_leakage_count', 0)}",
        f"- Findings: high={s.get('high', 0)}, medium={s.get('medium', 0)}, low={s.get('low', 0)}, info={s.get('info', 0)}",
    ]
    findings = report.get("findings") or []
    if findings:
        lines.extend(["", "## Findings", ""])
        for f in findings:
            lines.append(
                f"- `[{f['severity'].upper()}] {f['code']}`: {md(f['message'])} — _{md(f.get('fix', ''))}_"
            )
    else:
        lines.extend(["", "No Schema.org JSON-LD issues detected."])
    if report.get("trust_advisories"):
        lines.extend(["", "## Trust Project and YMYL recommendations", ""])
        for item in report["trust_advisories"]:
            fields = ", ".join(f"`{name}`" for name in item["trust_recommended_missing"])
            lines.append(f"- Block {item['block']}, {md(', '.join(item['types']))}: consider {fields} where applicable.")
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument("--trust-advisories", action="store_true", help="Include optional Trust Project and YMYL field recommendations")
    parser.add_argument("--url", help="Public HTTPS URL (online mode) or reference page URL (offline mode)")
    parser.add_argument("--html-file", type=Path, help="Offline HTML file containing JSON-LD script blocks")
    parser.add_argument("--jsonld-file", type=Path, help="Offline raw JSON-LD file")
    parser.add_argument(
        "--x-robots-tag",
        action="append",
        default=[],
        help="Offline mode: X-Robots-Tag header value to evaluate for noindex leakage (repeatable)",
    )
    parser.add_argument(
        "--noindex-url",
        action="append",
        default=[],
        help="Known noindex URL to flag if referenced in JSON-LD url/@id/sameAs/mainEntityOfPage (repeatable)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Network timeout in seconds for online mode (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit 1 when any high-severity finding is detected",
    )
    report_options(parser)


def run(args) -> int:
    offline = args.html_file is not None or args.jsonld_file is not None
    if offline:
        html = read_text(args.html_file) if args.html_file else None
        raw_texts = [read_text(args.jsonld_file)] if args.jsonld_file else None
        report = audit_schema(
            html=html,
            raw_jsonld_texts=raw_texts,
            url=args.url or "",
            x_robots_tags=list(args.x_robots_tag or []),
            noindex_urls=list(args.noindex_url or []),
            mode="offline",
            include_trust_advisories=args.trust_advisories,
        )
        inputs = (args.html_file, args.jsonld_file)
    else:
        require(bool(args.url), "Provide --url (online) or --html-file / --jsonld-file (offline)")
        report = audit_schema_online(
            args.url,
            noindex_urls=list(args.noindex_url or []),
            timeout=args.timeout,
            include_trust_advisories=args.trust_advisories,
        )
        inputs = ()

    emit(args, report, _render_md(report), inputs=inputs)
    if args.fail_on_error and report.get("summary", {}).get("high", 0) > 0:
        return 1
    return 0
