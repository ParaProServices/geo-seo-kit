"""Impact-ranked Top-N action triage across site audits, link graph, GSC joins, and brand audits."""

import csv
import io
import math
from pathlib import Path
from typing import Any

from .common import emit, md, read_json, report_options, require

SEVERITY_BASE = {
    "critical": 90.0,
    "error": 85.0,
    "high": 75.0,
    "warning": 55.0,
    "medium": 50.0,
    "low": 25.0,
    "info": 15.0,
}

# Higher-leverage discovery blockers get a deterministic boost over cosmetic findings.
CODE_EFFORT_AND_BOOST: dict[str, tuple[str, float, str]] = {
    "robots_blocks_ai_crawler": ("low", 15.0, "Allow discovery AI crawlers in robots.txt and verify with a live probe."),
    "ai_crawler_blocked": ("low", 15.0, "Allow discovery AI crawlers in robots.txt and verify with a live probe."),
    "hidden_suspense_shell": ("medium", 15.0, "Render primary above-the-fold H1 and body copy in the initial SSR HTML shell."),
    "ssr_empty_body": ("medium", 15.0, "Move critical content out of client-only Suspense/hydration boundaries."),
    "page_noindex": ("low", 12.0, "Remove unintended noindex meta/X-Robots-Tag header on indexable public pages."),
    "x_robots_tag_noindex": ("low", 12.0, "Remove unintended X-Robots-Tag noindex header on public pages."),
    "canonical_mismatch": ("low", 10.0, "Align rel=canonical to the final preferred HTTPS URL."),
    "broken_sitemap_url": ("low", 10.0, "Fix or remove non-200 URLs from sitemap.xml."),
    "sitemap_invalid_or_missing": ("low", 12.0, "Publish a valid XML sitemap.xml and submit to GSC and Bing."),
    "sitemap_uniform_lastmod_bug": ("low", 6.0, "Emit real per-route lastmod dates instead of build-time timestamps."),
    "sitemap_uniform_lastmod": ("low", 10.0, "Emit real per-route substantive edit dates in sitemap <lastmod> instead of build-time timestamps (QRG Section 9.4)."),
    "freshness_future_date": ("low", 14.0, "Fix future-dated sitemap <lastmod> or JSON-LD datePublished/dateModified values to accurate UTC dates (QRG Section 9.4)."),
    "schema_date_order_invalid": ("low", 10.0, "Ensure JSON-LD dateModified is on or after datePublished (QRG Section 9.4)."),
    "schema_date_modified_mismatch": ("low", 6.0, "Synchronize sitemap <lastmod> and JSON-LD dateModified to the same substantive edit date (QRG Section 9.4)."),
    "llms_txt_missing": ("low", 8.0, "Publish /llms.txt with canonical URLs, facts, and citation guidance."),
    "llms_txt_brand_steering": ("low", 12.0, "Remove self-promotional AI brand-steering directives from /llms.txt; keep only factual entity data and canonical URLs."),
    "markdown_mirror_missing": ("medium", 7.0, "Serve clean Markdown mirrors (.md / Accept: text/markdown) for key public pages."),
    "content_signal_missing": ("low", 6.0, "Add Content-Signal / Content-Usage directives in robots.txt and HTTP headers."),
    "dmarc_weak_or_missing": ("low", 8.0, "Publish RFC 7489 DMARC with p=reject and valid reporting address."),
    "search_inject_hidden_prompt": ("low", 18.0, "Remove hidden prompt-injection or display:none keyword text immediately."),
    "redirect_chain": ("low", 8.0, "Collapse multi-hop redirects into a single 301/308 hop."),
    "missing_title": ("low", 10.0, "Add a unique 30-60 character <title> tag."),
    "missing_h1": ("low", 8.0, "Add one clear visible <h1> heading matching page intent."),
    "duplicate_title": ("low", 7.0, "Differentiate duplicate <title> values across indexable routes."),
    "duplicate_description": ("low", 5.0, "Write distinct 120-160 character meta descriptions per route."),
    "md_cookie_bypass_failed": ("low", 18.0, "Fail closed to text/html with Cache-Control: private, no-store whenever a Cookie header is present."),
    "md_missing_vary_accept": ("low", 14.0, "Emit Vary: Accept on all content-negotiated HTML and Markdown responses to prevent cache poisoning."),
    "md_word_parity_drift": ("medium", 10.0, "Synchronize the Markdown mirror serializer with the primary SSR HTML content."),
    "md_heading_drift": ("medium", 8.0, "Keep H1-H3 section headings aligned between HTML and Markdown mirrors."),
    "md_missing_x_robots_noindex": ("low", 10.0, "Emit X-Robots-Tag: noindex on Markdown mirror responses to avoid duplicate indexing."),
    "schema_jsonld_syntax_error": ("low", 14.0, "Fix malformed JSON-LD syntax so search and AI parsers can extract entities."),
    "schema_duplicate_id": ("low", 12.0, "Define each JSON-LD @id entity once and reference it with {\"@id\": \"...\"}."),
    "schema_dangling_id_ref": ("low", 10.0, "Add the missing entity definition for the dangling @id reference or fix the URI."),
    "schema_id_cycle": ("low", 12.0, "Break circular @id references in the JSON-LD graph."),
    "schema_references_noindex_url": ("low", 14.0, "Remove noindex URLs from JSON-LD url/@id/sameAs/mainEntityOfPage properties."),
    "schema_jsonld_on_noindex_page": ("low", 8.0, "Suppress rich JSON-LD on noindex pages or remove unintended noindex directives."),
    "schema_dataset_creator_type": ("low", 10.0, 'Change Dataset.creator.@type to "Organization" or "Person" for Google Search Console Dataset eligibility.'),
}

EFFORT_MULTIPLIER = {
    "low": 1.35,
    "medium": 1.0,
    "high": 0.70,
}

ACTION_BUCKETS = ("OWN", "CLAIM", "EARN", "CORRECT")

_CORRECT_CODES = frozenset(
    {
        "brand_fact_drift_source",
        "wrong_claim",
        "llms_txt_brand_steering",
        "search_inject_hidden_prompt",
        "freshness_future_date",
        "schema_date_order_invalid",
        "schema_date_modified_mismatch",
        "md_word_parity_drift",
        "md_heading_drift",
        "canonical_mismatch",
        "broken_sitemap_url",
        "schema_jsonld_syntax_error",
        "schema_duplicate_id",
        "schema_dangling_id_ref",
        "schema_id_cycle",
        "schema_references_noindex_url",
        "schema_dataset_creator_type",
    }
)
_CLAIM_CODES = frozenset({"dmarc_weak_or_missing", "mentioned_without_link"})
_EARN_CODES = frozenset({"zero_mention_buyer_prompt", "gsc_ai_blindspot"})


def classify_action_bucket(source: str, code: str) -> str:
    """Classify an action into OWN, CLAIM, EARN, or CORRECT."""
    norm_code = str(code or "").strip().lower()
    if norm_code in _CORRECT_CODES or "drift" in norm_code or "wrong_claim" in norm_code:
        return "CORRECT"
    if norm_code in _CLAIM_CODES or any(
        tok in norm_code for tok in ("profile", "directory", "listing", "sameas", "entity_consistency")
    ):
        return "CLAIM"
    if norm_code in _EARN_CODES or source == "gsc_ai_join":
        return "EARN"
    return "OWN"


def _effort_mult(effort: str) -> float:
    return EFFORT_MULTIPLIER.get(effort, 1.0)


def _norm_severity(raw: Any) -> str:
    s = str(raw or "medium").strip().lower()
    return s if s in SEVERITY_BASE else "medium"


def _extract_site_findings(site_payload: Any) -> list[dict[str, Any]]:
    if site_payload is None:
        return []
    if isinstance(site_payload, list):
        return [f for f in site_payload if isinstance(f, dict)]
    if isinstance(site_payload, dict):
        out: list[dict[str, Any]] = []
        items = site_payload.get("findings")
        if isinstance(items, list):
            out.extend(f for f in items if isinstance(f, dict))
        for key in ("pages", "pairs"):
            container = site_payload.get(key)
            if not isinstance(container, list):
                continue
            for entry in container:
                if not isinstance(entry, dict):
                    continue
                if key == "pairs":
                    languages = site_payload.get("language_pair") or ["en", "es"]
                    parent_url = " ".join(str(entry.get(lang, "")) for lang in languages).strip()
                else:
                    parent_url = str(
                        entry.get("url") or entry.get("final_url") or entry.get("source") or ""
                    ).strip()
                for f in entry.get("findings") or []:
                    if not isinstance(f, dict):
                        continue
                    if parent_url and not (f.get("url") or f.get("path") or f.get("target")):
                        out.append({**f, "url": parent_url})
                    else:
                        out.append(f)
        return out
    return []


def prioritize_findings(
    *,
    site_findings: Any = None,
    link_graph: dict[str, Any] | None = None,
    gsc_join: dict[str, Any] | None = None,
    brand_audit: dict[str, Any] | None = None,
    top_n: int = 3,
) -> dict[str, Any]:
    """Combine audit findings, link-graph orphans, GSC blindspots, and brand drift into a Top-N action queue."""
    require(type(top_n) is int and 1 <= top_n <= 50, "top_n must be between 1 and 50")

    candidates_by_key: dict[tuple[str, str], dict[str, Any]] = {}

    def _add(
        *,
        source: str,
        code: str,
        target: str,
        impact_score: float,
        effort: str,
        why_it_matters: str,
        recommended_action: str,
        evidence: dict[str, Any] | None = None,
    ) -> None:
        key = (code, target)
        clamped_impact = round(min(100.0, max(1.0, impact_score)), 1)
        priority_score = round(clamped_impact * _effort_mult(effort), 1)
        candidate = {
            "source": source,
            "code": code,
            "bucket": classify_action_bucket(source, code),
            "target": target,
            "impact_score": clamped_impact,
            "effort": effort,
            "priority_score": priority_score,
            "why_it_matters": why_it_matters,
            "recommended_action": recommended_action,
            "evidence": evidence or {},
        }
        existing = candidates_by_key.get(key)
        if existing is not None:
            new_sev = SEVERITY_BASE.get(str(candidate["evidence"].get("severity") or ""), 0.0)
            old_sev = SEVERITY_BASE.get(str(existing["evidence"].get("severity") or ""), 0.0)
            if (priority_score, clamped_impact, new_sev) <= (
                existing["priority_score"],
                existing["impact_score"],
                old_sev,
            ):
                return
        candidates_by_key[key] = candidate

    # 1. Site verifier / crawl findings
    for f in _extract_site_findings(site_findings):
        code = str(f.get("code") or f.get("check") or "site_finding").strip()
        sev = _norm_severity(f.get("severity"))
        target = str(f.get("url") or f.get("path") or f.get("target") or "site").strip()
        msg = str(f.get("message") or f.get("detail") or code).strip()
        effort, boost, default_action = CODE_EFFORT_AND_BOOST.get(
            code,
            ("medium", 0.0, f"Resolve `{code}` on {target} and re-verify with geo-seo-site-verify."),
        )
        _add(
            source="site_verify",
            code=code,
            target=target,
            impact_score=SEVERITY_BASE[sev] + boost,
            effort=effort,
            why_it_matters=f"[{sev.upper()}] {msg}",
            recommended_action=default_action,
            evidence={"severity": sev},
        )

    # 2. Internal link-graph orphans & deep pages
    if isinstance(link_graph, dict):
        orphans = link_graph.get("orphans") or []
        if isinstance(orphans, list):
            for entry in orphans:
                url = entry.get("url") if isinstance(entry, dict) else str(entry)
                if not url:
                    continue
                _add(
                    source="link_graph",
                    code="orphan_sitemap_page",
                    target=str(url),
                    impact_score=74.0,
                    effort="low",
                    why_it_matters="Page is in sitemap.xml but receives 0 internal links from crawled pages, starving crawl equity and AI discovery.",
                    recommended_action=f"Add contextual internal links from high-authority hub/footer pages to {url}.",
                    evidence={"in_degree": 0},
                )
        deep_pages = link_graph.get("deep_pages") or []
        if isinstance(deep_pages, list):
            depths = {
                p.get("url"): p.get("click_depth")
                for p in link_graph.get("pages") or [] if isinstance(p, dict)
            }
            for entry in deep_pages:
                if isinstance(entry, str):
                    url = entry
                    depth = int(depths.get(url) or 0)
                elif isinstance(entry, dict):
                    url = str(entry.get("url") or "").strip()
                    depth = int(entry.get("depth") or 0)
                else:
                    continue
                if not url or depth <= 3:
                    continue
                _add(
                    source="link_graph",
                    code="excessive_click_depth",
                    target=url,
                    impact_score=55.0 + min(20.0, (depth - 3) * 5.0),
                    effort="low",
                    why_it_matters=f"Page sits {depth} clicks from root (>3), reducing bot crawl frequency and PageRank flow.",
                    recommended_action=f"Link {url} from a top-level hub or navigation section to reach depth <= 3.",
                    evidence={"depth": depth},
                )

    # 3. GSC x AI blindspots (proven Google demand with 0% or low AI visibility)
    if isinstance(gsc_join, dict):
        blindspots = (
            gsc_join.get("google_visible_ai_blindspots")
            or gsc_join.get("blindspots")
            or gsc_join.get("ai_blindspots")
            or []
        )
        if isinstance(blindspots, list):
            for row in blindspots:
                if not isinstance(row, dict):
                    continue
                query = str(row.get("query") or "").strip()
                if not query:
                    continue
                impressions = int(row.get("impressions") or 0)
                clicks = int(row.get("clicks") or 0)
                pos = float(row.get("position") or 0.0)
                # Log-scale demand so 100+ impression blindspots outrank trivial cosmetic warnings
                demand_bonus = min(35.0, math.log10(max(1, impressions) + 1) * 14.0)
                click_bonus = min(10.0, clicks * 2.0)
                untracked = row.get("gap_reason") == "untracked_in_ai_audit"
                _add(
                    source="gsc_ai_join",
                    code="gsc_ai_blindspot",
                    target=query,
                    impact_score=52.0 + demand_bonus + click_bonus,
                    effort="medium",
                    why_it_matters=(
                        f"Proven Google demand ({impressions} impressions, {clicks} clicks, avg pos {pos:.1f}) "
                        + ("is untracked in the AI audit." if untracked else "with 0% AI mentions.")
                    ),
                    recommended_action=(
                        f"Track '{query}' in the next brand audit to measure AI visibility."
                        if untracked else
                        f"Publish or strengthen a dedicated SSR answer block + HTML table + FAQPage targeting '{query}' "
                        "and re-test across LLM engines."
                    ),
                    evidence={"impressions": impressions, "clicks": clicks, "position": pos},
                )

    # 4. Brand audit drift & zero-mention buyer prompts
    if isinstance(brand_audit, dict):
        for target in brand_audit.get("correction_targets") or []:
            if not isinstance(target, dict):
                continue
            url = str(target.get("url") or "").strip()
            if not url:
                continue
            count = int(target.get("drift_citations") or 1)
            reasons = target.get("reasons") or []
            _add(
                source="brand_audit",
                code="brand_fact_drift_source",
                target=url,
                impact_score=78.0 + min(18.0, count * 4.0),
                effort="medium",
                why_it_matters=f"Cited {count}x in LLM answers carrying brand fact/price drift ({', '.join(map(str, reasons))}).",
                recommended_action=f"Publish explicit first-party disambiguation and request a factual correction on {url}.",
                evidence={"drift_citations": count, "reasons": list(reasons)},
            )
        for row in brand_audit.get("prompt_consensus") or []:
            if not isinstance(row, dict):
                continue
            raw_mention = row.get("mention_rate_pct")
            raw_link = row.get("link_rate_pct")
            mention_pct: float | None = None
            if isinstance(raw_mention, (int, float)) and not isinstance(raw_mention, bool):
                try:
                    m_val = float(raw_mention)
                except OverflowError:
                    m_val = float("nan")
                if math.isfinite(m_val):
                    mention_pct = m_val
            link_pct: float | None = None
            if isinstance(raw_link, (int, float)) and not isinstance(raw_link, bool):
                try:
                    l_val = float(raw_link)
                except OverflowError:
                    l_val = float("nan")
                if math.isfinite(l_val):
                    link_pct = l_val
            prompt = str(row.get("prompt") or "").strip()
            engine = str(row.get("engine") or "unknown").strip()
            if not prompt or mention_pct is None:
                continue
            if mention_pct == 0.0:
                _add(
                    source="brand_audit",
                    code="zero_mention_buyer_prompt",
                    target=f"[{engine}] {prompt}",
                    impact_score=80.0,
                    effort="medium",
                    why_it_matters=f"0% mention rate on buyer prompt '{prompt}' in {engine}.",
                    recommended_action=f"Create an authoritative SSR comparison/answer page directly answering '{prompt}' and earn third-party citations.",
                    evidence={"engine": engine, "mention_rate_pct": mention_pct, "link_rate_pct": link_pct},
                )
            elif mention_pct >= 50.0 and link_pct == 0.0:
                _add(
                    source="brand_audit",
                    code="mentioned_without_link",
                    target=f"[{engine}] {prompt}",
                    impact_score=68.0,
                    effort="low",
                    why_it_matters=f"{mention_pct:.1f}% mention rate on '{prompt}' in {engine}, but 0% direct link citations.",
                    recommended_action="Strengthen canonical URL entity binding (Organization JSON-LD, /llms.txt, /alternatives, and sibling cross-links).",
                    evidence={"engine": engine, "mention_rate_pct": mention_pct, "link_rate_pct": link_pct},
                )

    candidates = list(candidates_by_key.values())
    candidates.sort(
        key=lambda c: (-c["priority_score"], -c["impact_score"], c["source"], c["code"], c["target"])
    )
    ranked = [
        {"rank": idx + 1, **item}
        for idx, item in enumerate(candidates[:top_n])
    ]

    by_bucket = {b: 0 for b in ACTION_BUCKETS}
    for item in candidates:
        b = item.get("bucket", "OWN")
        by_bucket[b] = by_bucket.get(b, 0) + 1

    return {
        "ok": True,
        "top_n": top_n,
        "total_candidates": len(candidates),
        "deferred_count": max(0, len(candidates) - len(ranked)),
        "by_bucket": by_bucket,
        "top_actions": ranked,
    }


def _render_md(report: dict[str, Any]) -> str:
    lines = [
        f"# Top-{report['top_n']} Impact-Ranked AEO / SEO Action Queue",
        "",
        f"Evaluated {report['total_candidates']} unique findings/signals; surfacing top {len(report['top_actions'])} "
        f"({report['deferred_count']} lower-leverage items deferred).",
        "",
    ]
    if not report["top_actions"]:
        lines.append("No actionable findings detected across supplied inputs.")
        return "\n".join(lines) + "\n"

    lines.extend(
        [
            "| Rank | Bucket | Priority | Impact | Effort | Source | Code | Target | Why It Matters | Next Action |",
            "| ---: | --- | ---: | ---: | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for item in report["top_actions"]:
        lines.append(
            f"| #{item['rank']} | {md(item.get('bucket', 'OWN'))} | {item['priority_score']} | {item['impact_score']} | {md(item['effort'])} | "
            f"{md(item['source'])} | {md(item['code'])} | {md(item['target'])} | "
            f"{md(item['why_it_matters'])} | {md(item['recommended_action'])} |"
        )
    return "\n".join(lines) + "\n"


def _render_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO(newline="")
    fields = [
        "rank",
        "bucket",
        "priority_score",
        "impact_score",
        "effort",
        "source",
        "code",
        "target",
        "why_it_matters",
        "recommended_action",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in report["top_actions"]:
        writer.writerow(row)
    return buf.getvalue()


def configure(parser) -> None:
    parser.add_argument(
        "--site-verify",
        type=Path,
        help="JSON output from geo-seo-site-verify (verify-setup or crawl)",
    )
    parser.add_argument(
        "--link-graph",
        type=Path,
        help="JSON output from geo-seo link-graph",
    )
    parser.add_argument(
        "--gsc-join",
        type=Path,
        help="JSON output from geo-seo join-gsc",
    )
    parser.add_argument(
        "--brand-audit",
        type=Path,
        help="JSON output from geo-seo brand-audit score",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=3,
        help="Number of top impact-ranked actions to emit (default: 3)",
    )
    report_options(parser, csv=True)


def run(args) -> int:
    require(
        any([args.site_verify, args.link_graph, args.gsc_join, args.brand_audit]),
        "Provide at least one input: --site-verify, --link-graph, --gsc-join, or --brand-audit",
    )
    report = prioritize_findings(
        site_findings=read_json(args.site_verify) if args.site_verify else None,
        link_graph=read_json(args.link_graph) if args.link_graph else None,
        gsc_join=read_json(args.gsc_join) if args.gsc_join else None,
        brand_audit=read_json(args.brand_audit) if args.brand_audit else None,
        top_n=args.top,
    )
    emit(
        args, report, _render_md(report), _render_csv(report),
        inputs=(args.site_verify, args.link_graph, args.gsc_join, args.brand_audit),
    )
    return 0
