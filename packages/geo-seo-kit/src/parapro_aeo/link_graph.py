"""Internal link-graph equity analyzer: BFS click depth, orphans, PageRank equity, and link recommendations."""

from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from .common import decode_json, emit, read_text, report_options

HIGH_INTENT_TOKENS = (
    "/pricing",
    "/alternatives",
    "/vs/",
    "/how-it-works",
    "/faq",
    "/calculator",
    "/eligibility",
    "/compare",
    "/demo",
)


def _norm_url(u: str) -> str:
    raw = (u or "").strip().split("#", 1)[0].split("?", 1)[0]
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        parts = urlsplit(raw)
        path = parts.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return f"{parts.scheme}://{parts.netloc.lower()}{path}"
    path = raw if raw.startswith("/") else "/" + raw
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path


GENERIC_ANCHORS = {"read more", "learn more", "next", "previous", "home", "back", "click here", "more"}
MAX_ANCHOR_TARGETS = 50


TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "ref", "srsltid"}


def _edge_url(url: str) -> str:
    """Retain meaningful query variants for findings while preserving path-based equity scores."""
    query = [(key, value) for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMS]
    query.sort(key=lambda pair: pair[0])
    return _norm_url(url) + ("?" + urlencode(query) if query else "")


def _resolve_target(page_url: str, target: str) -> str:
    if not target.strip():
        return ""
    base = page_url if urlsplit(page_url).netloc else "/" + page_url.lstrip("/")
    resolved = urljoin(base, target.strip())
    parts = urlsplit(resolved)
    if parts.scheme not in ("http", "https") and (parts.scheme or parts.netloc):
        return ""
    return _edge_url(resolved)


def _path_of(u: str) -> str:
    if u.startswith("http://") or u.startswith("https://"):
        return urlsplit(u).path or "/"
    return u or "/"


def _is_high_intent(url: str) -> bool:
    p = _path_of(url).lower()
    return any(tok in p for tok in HIGH_INTENT_TOKENS)


def _collect_graph_links(pages, nodes, ordered_urls, noindex, canonicals, outbound, internal_links, anchors):
    for p in pages:
        if not isinstance(p, dict):
            continue
        page_url = str(p.get("url") or "").strip()
        u = _norm_url(page_url)
        if not u:
            continue
        if u not in nodes:
            ordered_urls.append(u)
        nodes.add(u)
        source = _edge_url(page_url)
        if any(p.get(key) is True for key in ("noindex", "noindex_meta", "noindex_header")):
            noindex.add(source)
        canonical = p.get("canonical_url") or p.get("canonical") or p.get("http_canonical")
        if isinstance(canonical, list) and len(canonical) == 1:
            canonical = canonical[0]
        if isinstance(canonical, str):
            canonicals[source] = _resolve_target(page_url, canonical) or source
        raw_links = p.get("outbound_links") or p.get("links") or []
        for link in raw_links:
            anchor = ""
            if isinstance(link, dict):
                text = link.get("anchor_text") or link.get("text") or link.get("anchor")
                anchor = " ".join(str(text or "").casefold().split())
                link = link.get("href") or link.get("url") or link.get("target")
            if not isinstance(link, str):
                continue
            t = _resolve_target(page_url, link)
            if not t or t == source:
                continue
            node = _norm_url(t)
            if node != u:
                outbound[u].add(node)
            if urlsplit(source)[:2] != urlsplit(t)[:2]:
                continue
            internal_links.add((source, t))
            if anchor and anchor not in GENERIC_ANCHORS:
                anchors[anchor].add(t)


def _shared_prefix_len(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    shared = 0
    for a, b in zip(left, right):
        if a != b:
            break
        shared += 1
    return shared


def _build_hub_index(
    sorted_nodes: list[str],
    depth: dict[str, int],
    outbound: dict[str, set[str]],
    inbound: dict[str, set[str]],
    noindex_nodes: set[str],
) -> tuple[list[str], dict[str, tuple[str, ...]], dict[tuple[str, ...], list[str]]]:
    reachable_hubs = sorted(
        (u for u in sorted_nodes if u in depth and u not in noindex_nodes),
        key=lambda u: (-(len(inbound.get(u, ())) + len(outbound.get(u, ()))), depth[u], u),
    )
    hub_parts = {h: tuple(p for p in urlsplit(h).path.split("/") if p) for h in reachable_hubs}
    prefix_index: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for h in reachable_hubs:
        parts = hub_parts[h]
        for end in range(len(parts) + 1):
            bucket = prefix_index[parts[:end]]
            if len(bucket) < 8:
                bucket.append(h)
    return reachable_hubs, hub_parts, prefix_index


def _rank_cluster_hubs(
    targets: list[str],
    outbound: dict[str, set[str]],
    depth: dict[str, int],
    inbound: dict[str, set[str]],
    hub_parts: dict[str, tuple[str, ...]],
    prefix_index: dict[tuple[str, ...], list[str]],
) -> list[str]:
    if not targets or () not in prefix_index:
        return []
    target_parts = [tuple(p for p in urlsplit(t).path.split("/") if p) for t in targets]
    candidates: list[str] = []
    seen_cands: set[str] = set()
    for parts in target_parts:
        for end in range(len(parts), -1, -1):
            for h in prefix_index.get(parts[:end], ()):
                if h not in seen_cands:
                    seen_cands.add(h)
                    candidates.append(h)
    filtered = [h for h in candidates if any(p not in outbound.get(h, ()) for p in targets)]
    filtered.sort(
        key=lambda h: (
            -max(_shared_prefix_len(hub_parts[h], tp) for tp in target_parts),
            -(len(inbound.get(h, ())) + len(outbound.get(h, ()))),
            depth[h],
            h,
        )
    )
    return filtered[:3]


def _cluster_unreachable(
    sorted_nodes: list[str],
    depth: dict[str, int],
    outbound: dict[str, set[str]],
    inbound: dict[str, set[str]],
    noindex_nodes: set[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Group unreachable pages into connected components and rank reachable hubs to link from."""
    reachable_hubs, hub_parts, prefix_index = _build_hub_index(
        sorted_nodes, depth, outbound, inbound, noindex_nodes
    )
    unreachable = {u for u in sorted_nodes if u not in depth}
    seen: set[str] = set()
    clusters: list[dict[str, Any]] = []
    for start in sorted(unreachable):
        if start in seen:
            continue
        comp: list[str] = []
        queue = deque([start])
        seen.add(start)
        while queue:
            cur = queue.popleft()
            comp.append(cur)
            neighbors = (outbound.get(cur, set()) | inbound.get(cur, set())) & unreachable
            for nxt in sorted(neighbors):
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        comp.sort()
        comp_set = set(comp)
        indexable_targets = [p for p in comp if p not in noindex_nodes]
        hubs = _rank_cluster_hubs(
            indexable_targets, outbound, depth, inbound, hub_parts, prefix_index
        )
        entries = [u for u in comp if not (inbound.get(u, set()) & comp_set)]
        clusters.append(
            {
                "pages": comp,
                "size": len(comp),
                "entry_points": entries or comp[:1],
                "suggested_hubs": hubs,
            }
        )
    clusters.sort(key=lambda c: (-c["size"], c["pages"][0]))
    return clusters, reachable_hubs[:5]


def analyze_link_graph(
    pages: list[dict[str, Any]],
    *,
    root_url: str | None = None,
    sitemap_urls: list[str] | None = None,
    damping: float = 0.85,
    iterations: int = 30,
) -> dict[str, Any]:
    """Compute click depth, inbound/outbound degrees, PageRank equity (0-100), orphans, and recommendations."""
    if not pages:
        raise ValueError("pages must be a non-empty list")

    nodes: set[str] = set()
    outbound: dict[str, set[str]] = defaultdict(set)
    inbound: dict[str, set[str]] = defaultdict(set)

    anchors: dict[str, set[str]] = defaultdict(set)
    internal_links: set[tuple[str, str]] = set()
    canonicals: dict[str, str] = {}
    noindex: set[str] = set()
    ordered_urls: list[str] = []
    _collect_graph_links(pages, nodes, ordered_urls, noindex, canonicals, outbound, internal_links, anchors)

    if not ordered_urls:
        raise ValueError("No valid page URLs found in input")

    for sm_u in sitemap_urls or []:
        t = _norm_url(str(sm_u))
        if t:
            nodes.add(t)

    # Keep only internal edges whose targets are known nodes (or add targets that share origin)
    first_origin = ""
    if ordered_urls and ordered_urls[0].startswith(("http://", "https://")):
        sp = urlsplit(ordered_urls[0])
        first_origin = f"{sp.scheme}://{sp.netloc.lower()}"

    for src, targets in list(outbound.items()):
        cleaned_targets: set[str] = set()
        for t in targets:
            if t in nodes or (first_origin and t.startswith(first_origin + "/")) or (not first_origin and t.startswith("/")):
                nodes.add(t)
                cleaned_targets.add(t)
                inbound[t].add(src)
        outbound[src] = cleaned_targets

    findings = []
    for anchor, urls in sorted(anchors.items()):
        targets = sorted({canonicals.get(t, t) for t in urls})
        if len(targets) > 1:
            finding = {"code": "duplicate_anchor_different_targets", "anchor": anchor,
                       "targets": targets[:MAX_ANCHOR_TARGETS]}
            if len(targets) > MAX_ANCHOR_TARGETS:
                finding.update(total_target_count=len(targets), truncated=True)
            findings.append(finding)
    for src, target in sorted(internal_links):
        if target in noindex:
            findings.append({"code": "internal_link_to_noindex", "source_url": src, "target_url": target})

    seed = _norm_url(root_url) if root_url else ""
    if not seed or seed not in nodes:
        # Prefer root "/" if present, else first page
        roots = [u for u in ordered_urls if _path_of(u) == "/"]
        seed = roots[0] if roots else ordered_urls[0]

    # BFS click depth from seed
    depth: dict[str, int] = {seed: 0}
    q = deque([seed])
    while q:
        cur = q.popleft()
        for nxt in sorted(outbound.get(cur, ())):
            if nxt not in depth:
                depth[nxt] = depth[cur] + 1
                q.append(nxt)

    # Iterative PageRank normalized to 100.0 equity points
    sorted_nodes = sorted(nodes)
    n = len(sorted_nodes)
    pr = {u: 1.0 / n for u in sorted_nodes}
    for _ in range(max(1, iterations)):
        dangling_sum = sum(pr[u] for u in sorted_nodes if not outbound.get(u))
        base = (1.0 - damping) / n + damping * dangling_sum / n
        nxt_pr = {u: base for u in sorted_nodes}
        for u in sorted_nodes:
            outs = outbound.get(u)
            if outs:
                share = damping * pr[u] / len(outs)
                for target in outs:
                    nxt_pr[target] += share
        pr = nxt_pr

    total_pr = sum(pr.values()) or 1.0
    equity = {u: round(100.0 * pr[u] / total_pr, 2) for u in sorted_nodes}
    avg_equity = round(100.0 / n, 2)

    node_rows = []
    orphans: list[str] = []
    deep_pages: list[str] = []
    for u in sorted_nodes:
        in_c = len(inbound.get(u, ()))
        out_c = len(outbound.get(u, ()))
        d = depth.get(u)
        is_orphan = (u != seed) and (in_c == 0)
        if is_orphan:
            orphans.append(u)
        if d is not None and d > 3:
            deep_pages.append(u)
        node_rows.append(
            {
                "url": u,
                "click_depth": d,
                "inbound_links": in_c,
                "outbound_links": out_c,
                "equity_score": equity[u],
                "is_orphan": is_orphan,
                "is_high_intent": _is_high_intent(u),
            }
        )

    node_rows.sort(key=lambda r: (-r["equity_score"], r["url"]))
    hub_candidates = [r["url"] for r in node_rows[:5]]

    recommendations: list[dict[str, Any]] = []
    # Recommendations share path-only equity nodes. Edge findings retain the exact variant.
    noindex_nodes = {_norm_url(url) for url in noindex}
    unreachable_clusters, suggested_hubs = _cluster_unreachable(
        sorted_nodes, depth, outbound, inbound, noindex_nodes
    )
    for r in node_rows:
        u = r["url"]
        if u == seed or u in noindex_nodes:
            continue
        reasons = []
        if r["is_orphan"]:
            reasons.append("orphan_zero_inbound_links")
        if r["click_depth"] is None:
            reasons.append("unreachable_from_root")
        elif r["click_depth"] > 3:
            reasons.append(f"deep_click_depth_{r['click_depth']}")
        if r["is_high_intent"] and (r["inbound_links"] <= 1 or r["equity_score"] < avg_equity):
            reasons.append("underlinked_high_intent_page")
        if not reasons:
            continue
        suggested_sources = [h for h in hub_candidates if h != u and u not in outbound.get(h, ())][:3]
        recommendations.append(
            {
                "target_url": u,
                "priority": "high" if (r["is_high_intent"] or r["is_orphan"]) else "medium",
                "reasons": reasons,
                "current_inbound": r["inbound_links"],
                "current_depth": r["click_depth"],
                "equity_score": r["equity_score"],
                "suggested_link_from": suggested_sources,
            }
        )

    recommendations.sort(
        key=lambda rec: (0 if rec["priority"] == "high" else 1, rec["current_inbound"], rec["target_url"])
    )

    edge_count = sum(len(v) for v in outbound.values())
    return {
        "ok": not orphans,
        "root_url": seed,
        "summary": {
            "total_nodes": n,
            "total_internal_edges": edge_count,
            "avg_equity_score": avg_equity,
            "orphan_count": len(orphans),
            "deep_pages_over_3_clicks": len(deep_pages),
            "unreachable_count": sum(1 for r in node_rows if r["click_depth"] is None),
        },
        "findings": findings,
        "orphans": orphans,
        "deep_pages": deep_pages,
        "unreachable_clusters": unreachable_clusters,
        "suggested_hubs": suggested_hubs,
        "pages": node_rows,
        "recommendations": recommendations[:25],
    }


def _render_md(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"# Internal Link-Graph Equity Analysis (`{report['root_url']}`)",
        "",
        f"- Pages (nodes): {s['total_nodes']}",
        f"- Internal directed edges: {s['total_internal_edges']}",
        f"- Orphans (0 inbound links): {s['orphan_count']}",
        f"- Pages > 3 clicks from root: {s['deep_pages_over_3_clicks']}",
        f"- Unreachable from root: {s['unreachable_count']}",
        "",
        "| URL | Depth | Inbound | Outbound | Equity | High-Intent |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in report["pages"][:30]:
        d = str(r["click_depth"]) if r["click_depth"] is not None else "∞"
        hi = "yes" if r["is_high_intent"] else ""
        lines.append(
            f"| {r['url']} | {d} | {r['inbound_links']} | {r['outbound_links']} | {r['equity_score']:.2f} | {hi} |"
        )
    if report.get("findings"):
        lines.extend(["", "## Link findings", ""])
        for finding in report["findings"]:
            if "anchor" in finding:
                detail = f"{finding['anchor']} -> {', '.join(finding['targets'])}"
            else:
                detail = f"{finding['source_url']} -> {finding['target_url']}"
            lines.append(f"- {finding['code']} {detail}")
    if report["recommendations"]:
        lines.extend(["", "## Link Equity Recommendations", ""])
        for rec in report["recommendations"]:
            srcs = ", ".join(rec["suggested_link_from"]) or "homepage/hub"
            lines.append(
                f"- **[{rec['priority']}]** `{rec['target_url']}` ({', '.join(rec['reasons'])}) — link from: {srcs}"
            )
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument(
        "crawl_json",
        type=Path,
        help="Path to JSON crawl output (from geo-seo-site-verify crawl or custom pages/links JSON)",
    )
    parser.add_argument("--root-url", help="Optional explicit root URL for BFS click-depth calculation")
    report_options(parser)


def run(args) -> int:
    data = decode_json(read_text(args.crawl_json), str(args.crawl_json))
    if isinstance(data, list):
        pages = data
        sm_urls = []
    elif isinstance(data, dict) and isinstance(data.get("pages"), list):
        pages = data["pages"]
        sm_urls = list(data.get("orphan_sitemap_urls") or [])
    else:
        raise ValueError("Input JSON must be a crawl report object containing 'pages' or a list of page objects")
    report = analyze_link_graph(pages, root_url=args.root_url, sitemap_urls=sm_urls)
    emit(args, report, _render_md(report), inputs=(args.crawl_json,))
    return 0
