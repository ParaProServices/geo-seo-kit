"""Measure reachability and depth in supplied link inventories."""

from collections import Counter, defaultdict, deque
from urllib.parse import urljoin, urlsplit

_HIGH_INTENT = ("/pricing", "/alternatives", "/vs/", "/how-it-works", "/faq", "/calculator", "/eligibility")


def _url_origin(u):
    if not u or not u.startswith(("http://", "https://")):
        return None
    try:
        sp = urlsplit(u)
        port = sp.port
    except ValueError:
        return None
    if not sp.hostname:
        return None
    scheme = sp.scheme.lower()
    host = sp.hostname.lower()
    default_port = 443 if scheme == "https" else 80
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != default_port:
        netloc = f"{netloc}:{port}"
    return (scheme, netloc)
_LOCAL_BASE_HOST = "local.invalid"


def _resolve_raw_url(u, base_url=None):
    raw = str(u or "").strip()
    if not raw or raw.startswith("#"):
        return ""
    try:
        raw_sp = urlsplit(raw)
    except ValueError:
        return ""
    if raw_sp.scheme:
        if raw_sp.scheme.lower() not in ("http", "https"):
            return ""
        return raw
    if base_url:
        base_str = str(base_url).strip()
        if base_str.lower().startswith(("http://", "https://")):
            try:
                return urljoin(base_str, raw)
            except ValueError:
                return ""
        else:
            synthetic_base = f"https://{_LOCAL_BASE_HOST}{base_str if base_str.startswith('/') else '/' + base_str}"
            try:
                joined = urljoin(synthetic_base, raw)
                jsp = urlsplit(joined)
            except ValueError:
                return ""
            if (jsp.hostname or "").lower() != _LOCAL_BASE_HOST:
                return ""
            return jsp.path or "/"
    return raw


def _norm_graph_url(u, base_url=None):
    raw = _resolve_raw_url(u, base_url=base_url)
    if not raw or raw.startswith("#"):
        return ""
    if raw.startswith("//"):
        return ""
    raw = raw.split("#", 1)[0].split("?", 1)[0]
    if not raw:
        return ""
    if raw.lower().startswith(("http://", "https://")):
        try:
            sp = urlsplit(raw)
            if not sp.hostname:
                return ""
            port = sp.port
        except ValueError:
            return ""
        scheme = sp.scheme.lower()
        host = sp.hostname.lower()
        default_port = 443 if scheme == "https" else 80
        netloc = f"[{host}]" if ":" in host else host
        if port is not None and port != default_port:
            netloc = f"{netloc}:{port}"
        path = sp.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return f"{scheme}://{netloc}{path}"
    if ":" in raw.split("/", 1)[0]:
        return ""
    path = raw if raw.startswith("/") else "/" + raw
    return path.rstrip("/") if path != "/" else "/"


def _origin_to_base_url(origin):
    scheme, netloc = origin
    return f"{scheme}://{netloc}/"


def _resolve_graph_origins(root_url, pages, warnings):
    explicit_root_raw = str(root_url or "").strip() if root_url else ""
    explicit_root_norm = _norm_graph_url(explicit_root_raw) if explicit_root_raw else ""
    explicit_root_origin = _url_origin(explicit_root_norm) if explicit_root_norm else None

    page_origin_counts = Counter()
    for p in pages:
        cand = str(p.get("url") or "").strip()
        cand_orig = _url_origin(_norm_graph_url(cand))
        if cand_orig:
            page_origin_counts[cand_orig] += 1

    if explicit_root_origin and explicit_root_origin in page_origin_counts:
        primary_origin = explicit_root_origin
    elif page_origin_counts:
        primary_origin = min(page_origin_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        if explicit_root_origin and explicit_root_origin not in page_origin_counts:
            warnings.append("root_url_origin_mismatch")
    elif explicit_root_origin:
        primary_origin = explicit_root_origin
    else:
        primary_origin = None

    internal_origins = set(page_origin_counts)
    if not internal_origins and explicit_root_origin:
        internal_origins.add(explicit_root_origin)
    base_origin_url = _origin_to_base_url(primary_origin) if primary_origin else None
    relative_base_url = base_origin_url
    if explicit_root_raw and not explicit_root_raw.startswith("//"):
        if explicit_root_origin == primary_origin and _norm_graph_url(explicit_root_raw):
            relative_base_url = explicit_root_raw
        elif explicit_root_origin is None and base_origin_url:
            cand_base = _resolve_raw_url(explicit_root_raw, base_url=base_origin_url)
            if cand_base and _url_origin(cand_base) == primary_origin and _norm_graph_url(cand_base):
                relative_base_url = cand_base
    if relative_base_url:
        norm_base = _norm_graph_url(relative_base_url)
        for p in pages:
            cand_raw = str(p.get("url") or "").strip()
            if not cand_raw or cand_raw.startswith("//"):
                continue
            cand_resolved = (
                _resolve_raw_url(cand_raw, base_url=base_origin_url)
                if (base_origin_url and not cand_raw.lower().startswith(("http://", "https://")))
                else cand_raw
            )
            if (
                cand_resolved
                and _norm_graph_url(cand_resolved) == norm_base
                and urlsplit(cand_resolved).path.endswith("/")
            ):
                relative_base_url = cand_resolved
                break
    return base_origin_url, explicit_root_raw, internal_origins, relative_base_url


def analyze_link_graph(pages, root_url=None, sitemap_urls=None):
    """Compute BFS click depth, orphan pages, PageRank equity (0-100), and link recommendations offline."""
    nodes = set()
    outbound = defaultdict(set)
    inbound = defaultdict(set)
    ordered = []
    warnings = []
    base_origin_url, explicit_root_raw, internal_origins, relative_base_url = _resolve_graph_origins(
        root_url,
        pages,
        warnings,
    )

    page_records = []
    for p in pages:
        raw_u = str(p["url"] or "").strip()
        resolved_u = (
            _resolve_raw_url(raw_u, base_url=relative_base_url)
            if (raw_u and not raw_u.lower().startswith(("http://", "https://")))
            else raw_u
        )
        u = _norm_graph_url(resolved_u)
        if not u:
            continue
        orig = _url_origin(u)
        if orig:
            internal_origins.add(orig)
        if u not in nodes:
            ordered.append(u)
        nodes.add(u)
        page_records.append((u, resolved_u, p.get("links", [])))
    base_for_sitemap = relative_base_url or (ordered[0] if ordered else None)
    for sm in sitemap_urls or []:
        t = _norm_graph_url(sm, base_url=base_for_sitemap)
        if t:
            orig = _url_origin(t)
            if not internal_origins or orig is None or orig in internal_origins:
                nodes.add(t)
    for u, raw_u, links in page_records:
        for target in links:
            t = _norm_graph_url(target, base_url=raw_u)
            if not t or t == u:
                continue
            orig = _url_origin(t)
            if internal_origins and orig is not None and orig not in internal_origins:
                continue
            outbound[u].add(t)
    for src, targets in list(outbound.items()):
        for t in targets:
            nodes.add(t)
            inbound[t].add(src)
    if not nodes:
        raise ValueError("No valid page URLs provided")
    seed = _norm_graph_url(explicit_root_raw, base_url=base_origin_url) if explicit_root_raw else ""
    if not seed or seed not in nodes:
        candidates = ordered or sorted(nodes)
        roots = [u for u in candidates if (urlsplit(u).path or "/") == "/"]
        seed = roots[0] if roots else candidates[0]
    depth = {seed: 0}
    q = deque([seed])
    while q:
        cur = q.popleft()
        for nxt in sorted(outbound.get(cur, ())):
            if nxt not in depth:
                depth[nxt] = depth[cur] + 1
                q.append(nxt)
    sorted_nodes = sorted(nodes)
    n = len(sorted_nodes)
    pr = {u: 1.0 / n for u in sorted_nodes}
    for _ in range(30):
        dangling = sum(pr[u] for u in sorted_nodes if not outbound.get(u))
        base = 0.15 / n + 0.85 * dangling / n
        nxt_pr = {u: base for u in sorted_nodes}
        for u in sorted_nodes:
            outs = outbound.get(u)
            if outs:
                share = 0.85 * pr[u] / len(outs)
                for t in outs:
                    nxt_pr[t] += share
        pr = nxt_pr
    tot = sum(pr.values()) or 1.0
    equity = {u: round(100.0 * pr[u] / tot, 2) for u in sorted_nodes}
    avg_eq = round(100.0 / n, 2)
    orphans = []
    rows = []
    for u in sorted_nodes:
        in_c = len(inbound.get(u, ()))
        is_orp = u != seed and in_c == 0
        if is_orp:
            orphans.append(u)
        path = urlsplit(u).path.lower() if u.startswith(("http://", "https://")) else u.lower()
        rows.append(
            {
                "url": u,
                "click_depth": depth.get(u),
                "inbound_links": in_c,
                "outbound_links": len(outbound.get(u, ())),
                "equity_score": equity[u],
                "is_orphan": is_orp,
                "is_high_intent": any(tok in path for tok in _HIGH_INTENT),
            }
        )
    rows.sort(key=lambda r: (-r["equity_score"], r["url"]))
    hubs = [r["url"] for r in rows[:5]]
    recs = []
    for r in rows:
        u = r["url"]
        if u == seed:
            continue
        reasons = []
        if r["is_orphan"]:
            reasons.append("orphan_zero_inbound_links")
        if r["click_depth"] is None:
            reasons.append("unreachable_from_root")
        elif r["click_depth"] > 3:
            reasons.append(f"deep_click_depth_{r['click_depth']}")
        if r["is_high_intent"] and (r["inbound_links"] <= 1 or r["equity_score"] < avg_eq):
            reasons.append("underlinked_high_intent_page")
        if reasons:
            recs.append(
                {
                    "target_url": u,
                    "priority": "high" if (r["is_high_intent"] or r["is_orphan"]) else "medium",
                    "reasons": reasons,
                    "suggested_link_from": [h for h in hubs if h != u and u not in outbound.get(h, ())][:3],
                }
            )
    result = {
        "ok": not orphans,
        "root_url": seed,
        "summary": {
            "total_nodes": n,
            "total_internal_edges": sum(len(v) for v in outbound.values()),
            "orphan_count": len(orphans),
            "avg_equity_score": avg_eq,
        },
        "orphans": orphans,
        "pages": rows,
        "recommendations": recs[:25],
    }
    if warnings:
        result["warnings"] = warnings
    return result
