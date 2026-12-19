"""Rank supplied findings and estimate remediation effort."""

import math

from parapro_aeo.prioritize import _CLAIM_CODES, _CORRECT_CODES, _EARN_CODES

_SEV_SCORE = {
    "critical": 90.0,
    "error": 85.0,
    "high": 75.0,
    "warning": 55.0,
    "medium": 50.0,
    "low": 25.0,
    "info": 15.0,
}
_CODE_EFFORT_AND_BOOST = {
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
    "schema_duplicate_id": ("low", 12.0, 'Define each JSON-LD @id entity once and reference it with {"@id": "..."}.'),
    "schema_dangling_id_ref": ("low", 10.0, "Add the missing entity definition for the dangling @id reference or fix the URI."),
    "schema_id_cycle": ("low", 12.0, "Break circular @id references in the JSON-LD graph."),
    "schema_references_noindex_url": ("low", 14.0, "Remove noindex URLs from JSON-LD url/@id/sameAs/mainEntityOfPage properties."),
    "schema_jsonld_on_noindex_page": ("low", 8.0, "Suppress rich JSON-LD on noindex pages or remove unintended noindex directives."),
    "schema_dataset_creator_type": ("low", 10.0, 'Change Dataset.creator.@type to "Organization" or "Person" for Google Search Console Dataset eligibility.'),
}
_EFFORT_MULT = {"low": 1.35, "medium": 1.0, "high": 0.70}
_ACTION_BUCKETS = ("OWN", "CLAIM", "EARN", "CORRECT")


def _classify_action_bucket(source, code):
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


def prioritize_findings(
    site_findings=None,
    orphan_urls=None,
    gsc_blindspots=None,
    zero_mention_prompts=None,
    top_n=3,
):
    """Rank audit findings, orphan URLs, GSC blindspots, and zero-mention prompts into a Top-N action queue."""
    if type(top_n) is not int or not (1 <= top_n <= 50):
        raise ValueError("top_n must be an integer between 1 and 50")
    by_key = {}

    def add(source, code, target, impact, effort, why, recommended_action=None, severity_rank=0.0):
        k = (code, target)
        imp = round(min(100.0, max(1.0, impact)), 1)
        priority_score = round(imp * _EFFORT_MULT.get(effort, 1.0), 1)
        entry = {
            "source": source,
            "code": code,
            "bucket": _classify_action_bucket(source, code),
            "target": target,
            "impact_score": imp,
            "effort": effort,
            "priority_score": priority_score,
            "why_it_matters": why,
            "_severity_rank": severity_rank,
        }
        if recommended_action is not None:
            entry["recommended_action"] = recommended_action
        prev = by_key.get(k)
        if prev is None or (entry["priority_score"], entry["impact_score"], severity_rank) > (
            prev["priority_score"],
            prev["impact_score"],
            prev["_severity_rank"],
        ):
            by_key[k] = entry

    for f in site_findings or []:
        raw_sev = str(f.get("severity") or "medium").strip().lower()
        sev = raw_sev if raw_sev in _SEV_SCORE else "medium"
        code = str(f.get("code") or "site_finding").strip()
        target = str(f.get("url") or "site").strip()
        effort, boost, default_action = _CODE_EFFORT_AND_BOOST.get(
            code,
            ("medium", 0.0, f"Resolve `{code}` on {target} and re-verify with geo-seo-site-verify."),
        )
        add(
            "site_verify",
            code,
            target,
            _SEV_SCORE[sev] + boost,
            effort,
            str(f.get("message", code)),
            recommended_action=default_action,
            severity_rank=_SEV_SCORE[sev],
        )
    for url in orphan_urls or []:
        u = str(url)
        add(
            "link_graph",
            "orphan_sitemap_page",
            u,
            74.0,
            "low",
            "Sitemap URL has 0 internal links.",
            recommended_action=f"Add contextual internal links from high-authority hub/footer pages to {u}.",
        )
    for row in gsc_blindspots or []:
        q = str(row["query"]).strip()
        raw_imp = row.get("impressions", 0)
        raw_clicks = row.get("clicks", 0)
        if isinstance(raw_imp, bool) or isinstance(raw_clicks, bool):
            raise ValueError("gsc_blindspots metric must be a non-negative integer")
        imp = int(raw_imp)
        clicks = int(raw_clicks)
        if imp < 0 or clicks < 0 or imp > 1_000_000_000_000_000 or clicks > 1_000_000_000_000_000:
            raise ValueError("gsc_blindspots metric out of range")
        try:
            score = 52.0 + min(35.0, math.log10(max(1, imp) + 1) * 14.0) + min(10.0, clicks * 2.0)
        except OverflowError as exc:
            raise ValueError("gsc_blindspots metric out of range") from exc
        gap_reason = str(row.get("gap_reason") or "").strip()
        untracked = gap_reason == "untracked_in_ai_audit"
        why = (
            f"{imp} GSC impressions, {clicks} clicks; untracked in AI audit."
            if untracked
            else f"{imp} GSC impressions, {clicks} clicks, 0% AI citations."
        )
        action = (
            f"Track '{q}' in the next brand audit to measure AI visibility."
            if untracked
            else f"Publish or strengthen a dedicated SSR answer block + HTML table + FAQPage targeting '{q}' and re-test across LLM engines."
        )
        add("gsc_ai_join", "gsc_ai_blindspot", q, score, "medium", why, recommended_action=action)
    for p in zero_mention_prompts or []:
        ps = str(p)
        add(
            "brand_audit",
            "zero_mention_buyer_prompt",
            ps,
            80.0,
            "medium",
            "0% AI mention rate on buyer prompt.",
            recommended_action=f"Create an authoritative SSR comparison/answer page directly answering '{ps}' and earn third-party citations.",
        )

    items = [
        {k: v for k, v in item.items() if k != "_severity_rank"}
        for item in by_key.values()
    ]
    items.sort(key=lambda c: (-c["priority_score"], -c["impact_score"], c["source"], c["code"], c["target"]))
    top = [{"rank": idx + 1, **x} for idx, x in enumerate(items[:top_n])]
    by_bucket = {b: 0 for b in _ACTION_BUCKETS}
    for item in items:
        b = item.get("bucket", "OWN")
        by_bucket[b] = by_bucket.get(b, 0) + 1
    return {
        "ok": True,
        "top_n": top_n,
        "total_candidates": len(items),
        "deferred_count": max(0, len(items) - len(top)),
        "by_bucket": by_bucket,
        "top_actions": top,
    }
