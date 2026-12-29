"""Site verification scoring."""

import re
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from urllib.parse import urlsplit

from . import DEFAULT_BUDGET_SECONDS, DEFAULT_MAX_SITEMAPS, DEFAULT_MAX_SITEMAP_URLS, indexnow, llms
from .crawlers import CRAWLER_BY_TOKEN


def _google_noindex(page):
    return (
        page.get("noindex_meta") or page.get("google_noindex_meta")
        or page.get("google_noindex_header", page.get("noindex_header"))
    )


def _indexing_context(facade, page, policy, listed_urls):
    if page.get("status") != 200 or not facade._google_noindex(page):
        return
    url = page["url"]
    page["sitemap_listed"] = url in listed_urls
    if policy is not None:
        page["googlebot_allowed"] = policy.allows(facade._url_path_query(url), "Googlebot")


def _noindex_contradictions(facade, page):
    """Only a Googlebot block or a sitemap listing conflicts with observed noindex."""
    if page.get("status") != 200 or not facade._google_noindex(page):
        return []
    reasons = []
    if page.get("googlebot_allowed") is False:
        reasons.append("Googlebot cannot see noindex because robots.txt blocks this path")
    if page.get("sitemap_listed"):
        reasons.append("the sitemap lists this noindex URL")
    if not reasons:
        return []
    return [{
        "code": "robots_noindex_contradiction", "severity": "medium", "url": page["url"],
        "message": ". ".join(reasons) + ".",
        "fix": "If indexing is intended, remove noindex. For soft retirement, allow crawling and remove sitemap entries.",
    }]


def _valid_retry_after(value):
    value = value.strip()
    if re.fullmatch(r"\d+", value, re.ASCII):
        return True
    if not re.fullmatch(r"[A-Z][a-z]{2}, \d\d [A-Z][a-z]{2} \d{4} \d\d:\d\d:\d\d GMT", value, re.ASCII):
        return False
    try:
        retry = parsedate_to_datetime(value)
        # Round-trip in English to check the weekday independently of the system locale.
        return format_datetime(retry, usegmt=True) == value and retry > datetime.now(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return False


def _removal_findings(facade, page):
    """Review observed HTTP signals without assuming the operator's intent."""
    status = page.get("status")
    if status == 200 and facade._google_noindex(page):
        page["removal_state"] = "soft_retirement"
        return []
    code, severity = "removal_state_mismatch", "medium"
    if status == 410:
        page["removal_state"] = "permanent_removal"
        code, severity = "page_removal_state", "info"
        fix = "Confirm permanent removal and update internal links and sitemaps."
    elif status == 503:
        page["removal_state"] = "temporary_outage"
        if facade._valid_retry_after(page.get("retry_after") or ""):
            code = "page_removal_state"
            fix = "Monitor the temporary outage and restore service promptly."
        else:
            severity = "high"
            fix = "Send Retry-After as delay seconds or a future HTTP date with HTTP 503. Restore service when ready."
    elif status == 404:
        page["removal_state"] = "review_removal"
        fix = ("Confirm the missing URL. Use 410 Gone for permanent removal or a crawlable "
               "200 + noindex for soft retirement. Restore unintended losses.")
    elif status == 500:
        page["removal_state"] = "review_outage"
        fix = "Investigate the server error. Use 503 + Retry-After for a temporary outage."
    else:
        return []
    return [{"code": code, "severity": severity, "url": page.get("url"), "removal_state": page["removal_state"],
             "message": f"Review HTTP {status} against the intended page state.", "fix": fix}]


def _page_findings(facade, report, findings):
    titles_by_norm = {}
    descs_by_norm = {}
    seen_final_urls = set()
    for page in report.get("pages", []):
        if page.get("error") == "robots denied":
            if page.get("depth", 0) == 0:
                findings.append(
                    {
                        "code": "seed_robots_denied",
                        "severity": "medium",
                        "message": f"Seed URL {page.get('url')} is disallowed by robots.txt.",
                        "fix": "Confirm whether the seed URL should be publicly crawlable in robots.txt.",
                    }
                )
            continue
        if page.get("redirect_hops", 0) > 1:
            chain_str = " -> ".join(
                [page["redirect_chain"][0]["from"], *(h["to"] for h in page["redirect_chain"])]
            )
            findings.append(
                {
                    "code": "redirect_chain",
                    "severity": "medium",
                    "url": page.get("requested_url") or page.get("url"),
                    "hops": page["redirect_hops"],
                    "message": f"Multi-hop redirect chain ({page['redirect_hops']} hops): {chain_str}.",
                    "fix": "Update internal links and server rules to point directly to the final canonical URL in a single hop.",
                }
            )
        findings.extend(facade._removal_findings(page))
        if page.get("status") in (410, 503) and not page.get("error"):
            continue
        if page.get("error") or page.get("status") != 200:
            findings.append(
                {
                    "code": "page_fetch_failed",
                    "severity": "high",
                    "url": page.get("url"),
                    "message": f"{page.get('url')} returned status={page.get('status')} error={page.get('error')}.",
                    "fix": "Confirm the intended page state. Restore HTTP 200 for active pages.",
                }
            )
            continue
        final_url = page.get("url") or ""
        if final_url and final_url in seen_final_urls:
            # Already audited this final canonical destination (e.g. reached again via redirect alias)
            continue
        if final_url:
            seen_final_urls.add(final_url)
        findings.extend(facade._noindex_contradictions(page))
        if page.get("noindex_meta") or page.get("google_noindex_meta"):
            agent = "robots" if page.get("noindex_meta") else "Googlebot"
            findings.append(
                {
                    "code": "page_noindex",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has a {agent} noindex meta tag.",
                    "fix": "Remove noindex if the page should be indexed, or confirm pre-launch hold.",
                }
            )
        if page.get("noindex_header"):
            findings.append(
                {
                    "code": "page_x_robots_noindex",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} sends HTTP X-Robots-Tag: {page.get('x_robots_tag')}.",
                    "fix": "Remove noindex/none from HTTP X-Robots-Tag header if the page should be indexed.",
                }
            )
        if page.get("noarchive_meta") or page.get("noarchive_header"):
            findings.append(
                {
                    "code": "bing_noarchive_deprecation",
                    "severity": "low",
                    "url": final_url,
                    "message": (
                        f"{final_url} uses noarchive/nocache directives; Bing deprecates noarchive/nocache "
                        "for AI preferences on 2027-03-01 in favor of ai-grounding or __usage_ai-training."
                    ),
                    "fix": "Migrate AI opt-out controls from noarchive/nocache to ai-grounding or robots.txt __usage_ai-training before 2027-03-01.",
                }
            )
        ag_candidates = [
            str(val).strip()
            for val in (page.get("ai_grounding_meta"), page.get("ai_grounding_header"))
            if val
        ]
        ag_disallow = next(
            (val for val in ag_candidates if val.lower() in facade._AI_GROUNDING_DISALLOW_VALUES),
            None,
        )
        ag_restricted = next(
            (val for val in ag_candidates if val.lower() in facade._AI_GROUNDING_RESTRICTED_VALUES),
            None,
        )
        if ag_disallow is not None:
            findings.append(
                {
                    "code": "bing_ai_grounding_blocked",
                    "severity": "low",
                    "url": final_url,
                    "value": ag_disallow,
                    "message": f"{final_url} disables Bing AI grounding via ai-grounding={ag_disallow}.",
                    "fix": "Confirm whether excluding this page from Bing AI grounding is intentional.",
                }
            )
        elif ag_restricted is not None:
            findings.append(
                {
                    "code": "bing_ai_grounding_restricted",
                    "severity": "low",
                    "url": final_url,
                    "value": ag_restricted,
                    "classification": "restricted_grounding",
                    "message": (
                        f"{final_url} restricts extended Bing AI grounding via ai-grounding={ag_restricted} "
                        "(distinct from full ai-grounding:disallow)."
                    ),
                    "fix": "Confirm whether restricting extended Bing AI grounding for this page is intentional.",
                }
            )
        _canonical_findings(facade, page, final_url, findings)
        if "title" in page and not (page.get("title") or "").strip():
            findings.append(
                {
                    "code": "missing_title",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} is missing a non-empty <title> tag.",
                    "fix": "Add a unique, descriptive <title> inside <head>.",
                }
            )
        if page.get("h1_count") == 0:
            findings.append(
                {
                    "code": "missing_h1",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has no visible <h1> heading.",
                    "fix": "Add one clear primary <h1> heading describing the page topic.",
                }
            )
        if page.get("has_viewport") is False:
            findings.append(
                {
                    "code": "missing_viewport",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} is missing <meta name='viewport'>.",
                    "fix": "Add <meta name='viewport' content='width=device-width, initial-scale=1'> inside <head>.",
                }
            )
        if page.get("missing_alt_count", 0) > 0:
            findings.append(
                {
                    "code": "missing_alt",
                    "severity": "medium",
                    "url": final_url,
                    "count": page["missing_alt_count"],
                    "message": f"{final_url} has {page['missing_alt_count']} <img> element(s) missing an alt attribute.",
                    "fix": "Add descriptive alt text to informative images or explicit alt='' to decorative images.",
                }
            )
        if page.get("searchinject_hits"):
            findings.append(
                {
                    "code": "searchinject_hidden_prompt_risk",
                    "severity": "high",
                    "url": final_url,
                    "matches": page["searchinject_hits"],
                    "message": f"{final_url} contains hidden-text prompt-injection patterns ({', '.join(page['searchinject_hits'][:3])}) that risk Google SearchInject exclusion.",
                    "fix": "Remove hidden LLM instructions or prompt-override strings from concealed DOM nodes.",
                }
            )
        if page.get("invalid_json_ld"):
            findings.append(
                {
                    "code": "invalid_json_ld",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has {page['invalid_json_ld']} invalid JSON-LD block(s).",
                    "fix": "Fix JSON syntax in <script type='application/ld+json'>.",
                }
            )
        if page.get("ssr", {}).get("review"):
            findings.append(
                {
                    "code": "ssr_review_needed",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has {page['ssr'].get('hidden_suspense', 0)} hidden Suspense container(s) or zero visible words.",
                    "fix": "Render primary content directly in initial server HTML outside Suspense fallbacks.",
                }
            )
        findings.extend(facade._page_freshness_findings(page))
        t_norm = " ".join((page.get("title") or "").split()).casefold()
        if t_norm and final_url:
            titles_by_norm.setdefault(t_norm, []).append(final_url)
        d_norm = " ".join((page.get("description") or "").split()).casefold()
        if d_norm and final_url:
            descs_by_norm.setdefault(d_norm, []).append(final_url)
    return titles_by_norm, descs_by_norm


def _canonical_findings(facade, page, final_url, findings):
    canon_decls = list(page.get("canonical_declarations") or [])
    if not canon_decls:
        for c_url in page.get("canonical") or []:
            canon_decls.append({"href": c_url, "source": "html", "valid": True})
        for d in page.get("discovery_links") or []:
            if "canonical" in d.get("rel", "").lower().split():
                canon_decls.append(
                    {
                        "href": d.get("url", ""),
                        "source": "http_link",
                        "valid": d.get("valid", True),
                        **({"error": d["error"]} if d.get("error") else {}),
                    }
                )
    if canon_decls and final_url:
        norm_self = facade._norm_canonical_url(final_url)
        invalid_canonicals = []
        comparable_targets = []
        seen_norm_targets = {}
        for decl in canon_decls:
            href = (decl.get("href") or "").strip()
            try:
                parts = urlsplit(href) if href else None
            except ValueError:
                parts = None
            if not href or not parts or parts.scheme not in ("http", "https") or not parts.netloc:
                invalid_canonicals.append(decl)
                continue
            norm_t = facade._norm_canonical_url(href)
            if norm_t not in seen_norm_targets:
                seen_norm_targets[norm_t] = href
                comparable_targets.append((norm_t, href, decl))
        if invalid_canonicals:
            findings.append(
                {
                    "code": "canonical_invalid",
                    "severity": "medium",
                    "url": final_url,
                    "declarations": invalid_canonicals[:10],
                    "message": f"{final_url} declares {len(invalid_canonicals)} invalid canonical target(s).",
                    "fix": "Use a single absolute HTTPS URL for rel='canonical' across HTML and HTTP Link headers.",
                }
            )
        if len(comparable_targets) > 1:
            findings.append(
                {
                    "code": "canonical_conflict",
                    "severity": "medium",
                    "url": final_url,
                    "canonicals": [href for _, href, _ in comparable_targets],
                    "message": (
                        f"{final_url} declares conflicting canonical targets: "
                        f"{', '.join(href for _, href, _ in comparable_targets[:5])}."
                    ),
                    "fix": "Emit a single consistent canonical URL across HTML <link rel='canonical'> and HTTP Link headers.",
                }
            )
        elif len(comparable_targets) == 1:
            norm_t, href, decl = comparable_targets[0]
            if norm_t != norm_self or decl.get("valid") is False:
                findings.append(
                    {
                        "code": "canonical_mismatch",
                        "severity": "medium",
                        "url": final_url,
                        "canonical": href,
                        "message": f"{final_url} declares canonical {href} instead of self.",
                        "fix": "Point rel='canonical' to the page's own canonical URL unless intentional consolidation.",
                    }
                )


def _relation_findings(report):
    findings = []
    for url in report.get("hreflang_missing_self", ()):
        findings.append({
            "code": "hreflang_missing_self", "severity": "medium", "url": url,
            "message": f"{url} declares hreflang alternates but omits itself.",
            "fix": "Add a self-referencing hreflang alternate for this page's language.",
        })
    for chain in report.get("canonical_chains", ()):
        findings.append({
            "code": "canonical_chain", "severity": "medium", "url": chain[0], "chain": chain,
            "message": f"Canonical chain follows {len(chain) - 1} links from {chain[0]} to {chain[-1]}.",
            "fix": "Point each version directly to the final indexable canonical URL.",
        })
    for loop in report.get("canonical_loops", ()):
        findings.append({
            "code": "canonical_loop", "severity": "high", "url": loop[0], "chain": loop,
            "message": f"Canonical links form a loop through {' -> '.join(loop)}.",
            "fix": "Choose one indexable canonical page and point all versions directly to it.",
        })
    for pair in report.get("canonical_to_noindex", ()):
        findings.append({
            "code": "canonical_to_noindex", "severity": "high",
            "url": pair["source"], "canonical": pair["target"],
            "message": f"{pair['source']} points its canonical at {pair['target']}, which declares noindex.",
            "fix": "Choose an indexable canonical URL or remove the unintended noindex directive on the target.",
        })
    return findings


def _crawl_findings(facade, report, *, is_setup=False):
    findings = []
    allowed = report.get("robots", {}).get("allowed_at_seed") or {}
    for bot in facade.AI_BOTS:
        if allowed.get(bot) is False:
            spec = CRAWLER_BY_TOKEN[bot.lower()]
            findings.append(
                {
                    "code": "robots_blocks_ai_bot",
                    "severity": "high",
                    "purposes": list(spec.purposes),
                    "may_ignore_robots": spec.may_ignore_robots,
                    "message": f"{bot} is disallowed at the seed path by robots.txt.",
                    "fix": f"Remove the Disallow rule or add an explicit Allow for {bot} if public indexing is intended.",
                }
            )
    rob_cs = report.get("robots", {}).get("content_signals") or {}
    rob_cu = report.get("robots", {}).get("content_usage") or {}
    if rob_cs.get("ai-input") == "no" or rob_cu.get("ai-use") == "n":
        findings.append(
            {
                "code": "content_signal_blocks_ai_input",
                "severity": "high",
                "message": "robots.txt Content-Signal/Content-Usage disables live AI grounding (ai-input=no or ai-use=n).",
                "fix": "Set ai-input=yes (and ai-use=y) for public pages if you want AI search citations.",
            }
        )
    elif rob_cs and "ai-input" not in rob_cs:
        findings.append(
            {
                "code": "content_signal_missing_ai_input",
                "severity": "low",
                "message": "robots.txt declares Content-Signal without an explicit ai-input value (scanner blank-switch trap).",
                "fix": "Explicitly declare ai-input=yes alongside search=yes in Content-Signal.",
            }
        )
    titles_by_norm, descs_by_norm = _page_findings(facade, report, findings)
    for t_norm, urls in sorted(titles_by_norm.items()):
        if len(urls) > 1:
            findings.append(
                {
                    "code": "duplicate_title",
                    "severity": "medium",
                    "urls": urls,
                    "message": f"Duplicate <title> shared across {len(urls)} pages: {', '.join(urls)}.",
                    "fix": "Give every indexable page a distinct <title> matching its primary intent.",
                }
            )
    for d_norm, urls in sorted(descs_by_norm.items()):
        if len(urls) > 1:
            findings.append(
                {
                    "code": "duplicate_description",
                    "severity": "medium",
                    "urls": urls,
                    "message": f"Duplicate meta description shared across {len(urls)} pages: {', '.join(urls)}.",
                    "fix": "Write a distinct meta description summarizing each page's unique answer.",
                }
            )
    for broken in report.get("broken_links") or []:
        if broken.get("found_on"):
            findings.append(
                {
                    "code": "broken_internal_link",
                    "severity": "high",
                    "url": broken.get("url"),
                    "found_on": broken.get("found_on"),
                    "message": f"Internal link {broken.get('url')} (from {broken.get('found_on')}) returned HTTP {broken.get('status')}.",
                    "fix": "Fix or remove the broken internal link, or restore the target route.",
                }
            )
    for broken_sm in report.get("broken_sitemap_urls") or []:
        findings.append(
            {
                "code": "sitemap_broken_url",
                "severity": "high",
                "url": broken_sm.get("url"),
                "message": f"Sitemap URL {broken_sm.get('url')} returned status={broken_sm.get('status')} error={broken_sm.get('error')}.",
                "fix": "Remove non-200 URLs from sitemap.xml or restore the route.",
            }
        )
    for dis_sm in report.get("sitemap_robots_disallowed") or []:
        findings.append(
            {
                "code": "robots_disallowed_in_sitemap",
                "severity": "high",
                "url": dis_sm,
                "message": f"Sitemap URL {dis_sm} is blocked by robots.txt (contradiction; page not audited).",
                "fix": "Either allow crawling in robots.txt or remove the blocked URL from sitemap.xml.",
            }
        )
    findings.extend(_relation_findings(report))
    for broken_hl in report.get("broken_hreflang_links") or []:
        findings.append(
            {
                "code": "hreflang_broken_target",
                "severity": "high",
                "url": broken_hl.get("url"),
                "hreflang": broken_hl.get("hreflang"),
                "found_on": broken_hl.get("found_on"),
                "message": (
                    f"hreflang='{broken_hl.get('hreflang')}' target {broken_hl.get('url')} "
                    f"(from {broken_hl.get('found_on')}) failed with "
                    f"{broken_hl.get('error') or 'HTTP ' + str(broken_hl.get('status'))}."
                ),
                "fix": "Fix or remove broken hreflang alternate URLs so every locale link resolves to HTTP 200.",
            }
        )
    for non_recip in report.get("non_reciprocal_hreflang") or []:
        findings.append(
            {
                "code": "hreflang_missing_return_link",
                "severity": "medium",
                "url": non_recip.get("target"),
                "source": non_recip.get("source"),
                "hreflang": non_recip.get("hreflang"),
                "message": (
                    f"hreflang='{non_recip.get('hreflang')}' target {non_recip.get('target')} "
                    f"does not link back to {non_recip.get('source')} (missing reciprocal return tag)."
                ),
                "fix": "Add a reciprocal rel='alternate' hreflang link on the target page pointing back to the source URL.",
            }
        )
    if not report.get("crawl_truncated") and report.get("orphan_sitemap_urls"):
        findings.append(
            {
                "code": "orphan_sitemap_page",
                "severity": "low",
                "urls": report["orphan_sitemap_urls"],
                "message": f"{len(report['orphan_sitemap_urls'])} sitemap URL(s) were not linked from any crawled HTML page.",
                "fix": "Add internal HTML links from hub or footer pages to each canonical sitemap URL.",
            }
        )
    for sm_err in report.get("sitemap_errors") or []:
        findings.append(
            {
                "code": "sitemap_invalid_or_incomplete",
                "severity": "medium",
                "url": sm_err.get("url"),
                "missing_locations": sm_err.get("missing_locations", 0),
                "rejected_locations": sm_err.get("rejected_locations", 0),
                "message": (
                    f"Sitemap {sm_err.get('url')} validation failed or was incomplete: "
                    f"{sm_err.get('error')}."
                ),
                "fix": (
                    "Raise the indicated sitemap limit within your time budget or use smaller sitemap indexes."
                    if sm_err.get("error") in ("max_sitemaps reached", "max_sitemap_urls reached")
                    else "Ensure every declared sitemap returns valid XML with absolute same-host HTTPS <loc> entries."
                ),
            }
        )
    not_audited = report.get("not_audited_robots_disallowed") or report.get("robots_skipped") or []
    if not_audited:
        findings.append(
            {
                "code": "robots_disallowed_paths",
                "severity": "info",
                "not_audited": True,
                "urls": not_audited,
                "message": f"{len(not_audited)} linked or sitemap path(s) are disallowed by robots.txt and were NOT audited: {', '.join(not_audited[:10])}.",
                "fix": "Verify these paths are intentionally blocked in robots.txt; do not assume disallowed pages are clean.",
            }
        )
    non_robots_incomplete = [
        r for r in (report.get("incomplete_reasons") or []) if r != "robots_disallowed_paths"
    ]
    if non_robots_incomplete:
        if is_setup:
            incomplete_msg = (
                f"Setup audit coverage was incomplete ({', '.join(non_robots_incomplete)}); "
                "unchecked sitemaps, files, or declarations cannot be assumed clean."
            )
            incomplete_fix = (
                "Raise sitemap or duration limits, or resolve sitemap/discovery errors so setup checks complete."
            )
        else:
            incomplete_msg = (
                f"Crawl coverage was incomplete ({', '.join(non_robots_incomplete)}); "
                "unvisited URLs or unchecked declarations cannot be assumed clean."
            )
            incomplete_fix = (
                "Increase crawl limits or resolve sitemap/discovery errors so the full site is audited."
            )
        findings.append(
            {
                "code": "audit_incomplete",
                "severity": "medium",
                "reasons": non_robots_incomplete,
                "message": incomplete_msg,
                "fix": incomplete_fix,
            }
        )
    freshness = report.get("freshness_integrity")
    if isinstance(freshness, dict):
        existing_sigs = {
            (
                f.get("code"),
                facade._safe_norm_url(f.get("url") or ""),
                f.get("field"),
                f.get("value"),
                f.get("datePublished"),
                f.get("dateModified"),
            )
            for f in findings
        }
        for ff in freshness.get("findings") or []:
            sig = (
                ff.get("code"),
                facade._safe_norm_url(ff.get("url") or ""),
                ff.get("field"),
                ff.get("value"),
                ff.get("datePublished"),
                ff.get("dateModified"),
            )
            if sig not in existing_sigs:
                existing_sigs.add(sig)
                findings.append(ff)
    return findings


def _setup_findings(facade, report):
    sm = report.get("sitemap", {})
    primary_failed = sm.get("error") or sm.get("status") != 200
    findings = facade._crawl_findings({
        **report, "pages": [report["page"]],
        "freshness_integrity": None,
        "sitemap_errors": [
            error for error in report.get("sitemap_errors", [])
            if not primary_failed or error["url"] != sm.get("url")
        ],
    }, is_setup=True)
    if primary_failed:
        findings.append(
            {
                "code": "sitemap_invalid_or_missing",
                "severity": "medium",
                "message": f"Sitemap check failed ({sm.get('url', '/sitemap.xml')}): status={sm.get('status')} error={sm.get('error')}.",
                "fix": "Publish a valid XML sitemap and declare its URL in robots.txt.",
            }
        )
    else:
        entries = sm.get("entries") or 0
        lastmod = sm.get("lastmod") or 0
        valid_lastmod = sm.get("valid_lastmod") or 0
        if entries > 0 and lastmod < entries:
            findings.append(
                {
                    "code": "sitemap_missing_lastmod",
                    "severity": "low",
                    "message": f"Sitemap has {entries} entries but only {lastmod} include <lastmod>.",
                    "fix": "Emit accurate ISO-8601 <lastmod> timestamps on sitemap entries (never fake date-bumping).",
                }
            )
        if lastmod > 0 and valid_lastmod < lastmod:
            findings.append(
                {
                    "code": "sitemap_invalid_lastmod",
                    "severity": "medium",
                    "message": f"Sitemap has {lastmod - valid_lastmod} invalid <lastmod> value(s).",
                    "fix": "Format every <lastmod> value as W3C ISO-8601 date or UTC timestamp.",
                }
            )
    freshness = report.get("freshness_integrity")
    freshness_findings = (
        freshness.get("findings", [])
        if isinstance(freshness, dict)
        else facade._sitemap_freshness_findings(sm)
    )
    existing_sigs = {
        (f.get("code"), f.get("url"), f.get("field"), f.get("value"), f.get("datePublished"), f.get("dateModified"))
        for f in findings
    }
    for ff in freshness_findings:
        sig = (
            ff.get("code"),
            ff.get("url"),
            ff.get("field"),
            ff.get("value"),
            ff.get("datePublished"),
            ff.get("dateModified"),
        )
        if sig not in existing_sigs:
            existing_sigs.add(sig)
            findings.append(ff)
    md = report.get("markdown_negotiation") or {}
    if md.get("checked") and md.get("served_markdown") and not md.get("vary_accept"):
        findings.append(
            {
                "code": "markdown_negotiation_missing_vary",
                "severity": "medium",
                "message": "Endpoint served text/markdown for Accept: text/markdown without Vary: Accept.",
                "fix": "Emit Vary: Accept on content-negotiated responses to prevent CDN cache poisoning.",
            }
        )
    findings.extend(llms.file_findings(report))
    ar = report.get("agent_readiness") or {}
    skills_ver = ar.get("agent_skills_verification")
    if isinstance(skills_ver, dict) and skills_ver.get("checked"):
        if not skills_ver.get("valid_schema"):
            findings.append(
                {
                    "code": "agent_skills_schema_invalid",
                    "severity": "medium",
                    "errors": skills_ver.get("schema_errors") or [],
                    "message": (
                        "/.well-known/agent-skills/index.json failed RFC v0.2.0 schema validation: "
                        + "; ".join((skills_ver.get("schema_errors") or [])[:3])
                    ),
                    "fix": (
                        f"Set '$schema' to '{facade.AGENT_SKILLS_SCHEMA_V020}', use type in ('skill-md', 'archive'), "
                        "and include a valid 'sha256:<64 lowercase hex>' digest for every skill."
                    ),
                }
            )
        for mm in skills_ver.get("digest_mismatches") or []:
            findings.append(
                {
                    "code": "agent_skills_digest_mismatch",
                    "severity": "high",
                    "url": mm.get("url"),
                    "skill": mm.get("name"),
                    "expected": mm.get("expected"),
                    "actual": mm.get("actual"),
                    "message": (
                        f"Agent Skill '{mm.get('name')}' ({mm.get('url')}) failed SHA-256 digest verification "
                        f"({mm.get('error')})."
                    ),
                    "fix": "Recompute the SHA-256 digest of the published skill artifact and update /.well-known/agent-skills/index.json.",
                }
            )
    reach = report.get("ai_reachability") or {}
    if reach.get("checked"):
        for bname in reach.get("blocked_bots") or ():
            p_info = (reach.get("probes") or {}).get(bname) or {}
            p_outcome = p_info.get("outcome") or (
                "server_error" if (p_info.get("status") or 0) >= 500 else "access_denied"
            )
            if p_outcome == "server_error":
                msg = (
                    f"AI/search bot UA '{bname}' received HTTP {p_info.get('status')} server error "
                    f"while baseline returned HTTP {reach.get('baseline_status')}."
                )
                fix_msg = (
                    f"Investigate origin or edge server errors triggered by {bname} User-Agent requests "
                    "so live AI/search retrieval succeeds."
                )
            else:
                msg = (
                    f"AI/search bot UA '{bname}' was denied at the edge "
                    f"(status={p_info.get('status')}) while baseline returned HTTP {reach.get('baseline_status')}."
                )
                fix_msg = (
                    f"Allow {bname} through CDN/WAF rules so live AI/search retrieval is not silently blocked."
                )
            findings.append(
                {
                    "code": "ai_bot_edge_blocked",
                    "severity": "high",
                    "bot": bname,
                    "status": p_info.get("status"),
                    "error": p_info.get("error"),
                    "block_type": p_outcome,
                    "message": msg,
                    "fix": fix_msg,
                }
            )
        for bname in reach.get("probe_failed_bots") or ():
            p_info = (reach.get("probes") or {}).get(bname) or {}
            findings.append(
                {
                    "code": "ai_bot_probe_inconclusive",
                    "severity": "info",
                    "bot": bname,
                    "status": p_info.get("status"),
                    "error": p_info.get("error"),
                    "outcome": "inconclusive",
                    "message": (
                        f"AI/search bot UA '{bname}' reachability probe was inconclusive due to a transport error "
                        f"({p_info.get('error') or 'no HTTP response'})."
                    ),
                    "fix": (
                        f"Retry the {bname} reachability probe to distinguish transient network/timeout issues "
                        "from intentional CDN/WAF filtering."
                    ),
                }
            )
    idx = report.get("indexnow", {})
    if idx.get("checked") and not idx.get("matches"):
        findings.append(
            {
                "code": "indexnow_key_mismatch",
                "severity": "high",
                "message": "The IndexNow file did not verify the supplied key.",
                "fix": "Serve only the UTF-8 key at the configured file URL with HTTP 200 and no redirect.",
            }
        )
    if idx.get("in_scope") is False:
        findings.append({
            "code": "indexnow_key_out_of_scope", "severity": "high",
            "message": "The seed URL is outside the IndexNow keyLocation directory.",
            "fix": "Host the key in a parent directory of the seed URL or use a root key file.",
        })
    dns = report.get("dns") or {}
    spf = dns.get("spf", {})
    if spf.get("permissive"):
        findings.append(
            {
                "code": "spf_permissive",
                "severity": "high",
                "message": f"SPF record uses permissive qualifier ({spf.get('all')}), allowing any host to send mail.",
                "fix": "Replace +all/all with ~all or -all after verifying authorized mail senders.",
            }
        )
    elif spf.get("state") == "multiple":
        findings.append(
            {
                "code": "spf_multiple",
                "severity": "medium",
                "message": "Multiple SPF TXT records detected (RFC 7208 PermError).",
                "fix": "Consolidate all authorized senders into a single v=spf1 TXT record.",
            }
        )
    elif spf.get("state") == "missing":
        findings.append(
            {
                "code": "spf_missing",
                "severity": "medium",
                "message": "No SPF TXT record found for the domain.",
                "fix": "Publish a single v=spf1 TXT record specifying authorized senders or v=spf1 -all.",
            }
        )
    dmarc = dns.get("dmarc", {})
    if dmarc.get("state") in ("missing", "malformed") or dmarc.get("weak"):
        findings.append(
            {
                "code": "dmarc_weak_or_missing",
                "severity": "medium",
                "message": f"DMARC state={dmarc.get('state')} policy={dmarc.get('policy')}.",
                "fix": "After operator DNS review, stage a valid DMARC record with rua reporting and enforcement.",
            }
        )
    return findings


def _check_agent_endpoints(facade, check_agent_ready, site):
    agent_readiness = {"checked": False}
    if check_agent_ready and not site.stopped:
        probes = {}
        skills_verification = None
        for probe_path in (
            "/index.md",
            "/.well-known/agent-skills/index.json",
            "/.well-known/api-catalog",
            "/.well-known/mcp.json",
        ):
            if site.stopped:
                break
            r_p = site.fetch(site.root + probe_path)
            probes[probe_path] = {"status": r_p.status or None, "ok": r_p.ok, "mime": r_p.mime or None}
            if probe_path == "/.well-known/agent-skills/index.json" and r_p.ok:
                skills_verification = facade._verify_agent_skills_v020(site, r_p)
        guessed = {}
        for gp in facade.AGENT_GUESS_PATHS:
            if site.stopped:
                break
            r_g = site.fetch(site.root + gp)
            guessed[gp] = {"status": r_g.status or None, "ok": r_g.ok, "final_url": r_g.url}
        agent_readiness = {
            "checked": True,
            "well_known_and_markdown": probes,
            "agent_url_guesses": guessed,
            "guessed_404_paths": [p for p, info in guessed.items() if info["status"] == 404],
        }
        if skills_verification is not None:
            agent_readiness["agent_skills_verification"] = skills_verification
    return agent_readiness


def verify_setup(facade,
    url,
    indexnow_key=None,
    delay=1.0,
    *,
    dns_fixtures=None,
    indexnow_key_location=None,
    indexnow_dry_run=False,
    html_limited_bots=None,
    max_duration=DEFAULT_BUDGET_SECONDS,
    max_sitemaps=DEFAULT_MAX_SITEMAPS,
    max_sitemap_urls=DEFAULT_MAX_SITEMAP_URLS,
    check_markdown=False,
    check_agent_ready=False,
    check_ai_reachability=False,
    allow_private=False,
):
    facade._validate_sitemap_limits(max_sitemaps, max_sitemap_urls)
    key_location = indexnow.validate(
        facade, url, indexnow_key, indexnow_key_location, indexnow_dry_run, allow_private=allow_private,
    )
    bots = facade.check_html_limited_bots(html_limited_bots)
    site = facade.Site(url, delay, max_duration=max_duration, allow_private=allow_private)
    page, relations, incomplete = facade._check_setup_page(site)
    markdown_negotiation = {"checked": False}
    if check_markdown and not site.stopped:
        md_resp = site.fetch(site.seed, accept="text/markdown, text/html;q=0.9")
        vary_tokens = [tok.strip().lower() for tok in (md_resp.vary or "").split(",") if tok.strip()]
        markdown_negotiation = {
            **md_resp.summary(),
            "checked": True,
            "mime": md_resp.mime or None,
            "served_markdown": md_resp.ok and md_resp.mime == "text/markdown",
            "vary_accept": "accept" in vary_tokens or "*" in vary_tokens,
            "x_markdown_tokens": md_resp.x_markdown_tokens or None,
            "content_signal_header": facade._parse_policy_kv(md_resp.content_signal),
            "content_usage_header": facade._parse_policy_kv(md_resp.content_usage),
        }
    agent_readiness = _check_agent_endpoints(facade, check_agent_ready, site)
    ai_reachability = {"checked": False}
    if check_ai_reachability and not site.stopped:
        baseline_status = page.get("status")
        ua_probes = {}
        blocked_bots = []
        access_denied_bots = []
        server_error_bots = []
        probe_failed_bots = []
        for bot_name, ua_str in facade.AI_REACHABILITY_UAS:
            if site.stopped:
                break
            r_ua = site.fetch(site.seed, user_agent=ua_str, stop_on_backoff=False)
            ua_status = r_ua.status or None
            is_access_denied = bool(
                ua_status is not None and ua_status in facade.AI_REACHABILITY_ACCESS_DENIED_STATUSES
            )
            is_server_error = bool(ua_status is not None and ua_status >= 500)
            is_inconclusive = bool(
                not is_access_denied and not is_server_error and (bool(r_ua.error) or ua_status is None)
            )
            if is_access_denied:
                outcome = "access_denied"
            elif is_server_error:
                outcome = "server_error"
            elif is_inconclusive:
                outcome = "inconclusive"
            elif r_ua.ok:
                outcome = "allowed"
            else:
                outcome = "other_http_error"
            is_blocked = bool(baseline_status == 200 and (is_access_denied or is_server_error))
            ua_probes[bot_name] = {
                "user_agent": ua_str,
                "status": ua_status,
                "ok": r_ua.ok,
                "error": r_ua.error or None,
                "outcome": outcome,
                "blocked": is_blocked,
                "inconclusive": is_inconclusive,
            }
            if is_blocked:
                blocked_bots.append(bot_name)
                if is_access_denied:
                    access_denied_bots.append(bot_name)
                elif is_server_error:
                    server_error_bots.append(bot_name)
            elif is_inconclusive:
                probe_failed_bots.append(bot_name)
        ai_reachability = {
            "checked": True,
            "baseline_status": baseline_status,
            "probes": ua_probes,
            "blocked_bots": blocked_bots,
            "access_denied_bots": access_denied_bots,
            "server_error_bots": server_error_bots,
            "probe_failed_bots": probe_failed_bots,
        }
    files, llms_incomplete = llms.inspect_files(facade, site, page)
    incomplete.extend(llms_incomplete)
    audit = facade._expand_sitemap_urls(
        site, max_sitemaps=max_sitemaps, max_sitemap_urls=max_sitemap_urls,
    )
    xml = audit.reports[0]
    facade._indexing_context(page, site.policy, audit.urls)
    freshness_integrity = facade.audit_freshness_integrity(
        sitemap_report=xml,
        pages=[page],
        sitemap_lastmod_by_url=audit.lastmod_by_url,
    )
    key_check = indexnow.check(facade, site, indexnow_key, key_location, indexnow_dry_run)
    dns_host = urlsplit(site.seed).hostname or site.host
    dns_applicable = True
    if site.allow_private:
        if dns_fixtures is None:
            dns_applicable = False
        else:
            try:
                dns_host = facade.domain(dns_host)
            except facade.Refused:
                dns_applicable = False
    if not dns_applicable:
        dns = {}
    else:
        try:
            dns = facade.dns_report(dns_host, dns_fixtures, deadline=site.deadline)
        except TypeError:
            dns = facade.dns_report(dns_host, dns_fixtures)
    report = {
        "host": site.host,
        "page": page,
        **relations,
        "robots": site.robot_report(),
        "sitemap": xml,
        "freshness_integrity": freshness_integrity,
        **files,
        "markdown_negotiation": markdown_negotiation,
        "agent_readiness": agent_readiness,
        "ai_reachability": ai_reachability,
        "indexnow": key_check,
        "htmlLimitedBots": bots,
        "dns": dns,
        "http_requests": site.requests,
    }
    if xml.get("kind") == "sitemapindex" or len(audit.reports) > 1 or audit.errors:
        report.update(
            sitemaps_checked=[item["url"] for item in audit.reports],
            sitemap_urls_count=len(set(audit.urls)),
            sitemap_errors=audit.errors,
        )
        if audit.errors:
            incomplete.append("sitemap_incomplete")
    if "sitemaps_checked" in report or relations or incomplete:
        report.update(audit_complete=not incomplete, incomplete_reasons=incomplete)
    report["findings"] = facade._setup_findings(report)
    return report
