---
name: setup-bing-webmaster-indexnow
description: "Guide Bing Webmaster Tools verification, root IndexNow key hosting, post-deploy checks and AI Performance evidence capture."
---

# Bing discovery and reporting

Use the owner-approved HTTPS origin and live production inventory. Never send email or submit external web forms. Keep dashboard mutations and production submission activation with the operator. If the interface changes, search current official Bing Webmaster and IndexNow documentation first. Record missing permissions or unavailable features and continue independent public checks.

1. Run `geo-seo-site-verify verify-setup <https-url>` (using the exact canonical hostname; install via `pip install geo-seo-site-verify`, legacy alias `aeo-site-verify`). Inspect final URL, canonical, robots, sitemap, and `findings` results. Confirm the launch policy before suggesting indexing.
2. Select an existing verified site. If absent, guide the operator through [Search Console import](https://blogs.bing.com/webmaster/2019/9/Import-sites-from-Search-Console-to-Bing-Webmaster-Tools/) after reviewing the access grant, or a currently offered manual proof method. Never remove existing ownership proofs. Check verified site identity and [sitemap processing](https://blogs.bing.com/webmaster/2025/7/Keeping-Content-Discoverable-with-Sitemaps-in-AI-Powered-Search/). Give the owner the missing sitemap URL if needed.
3. Follow the [IndexNow protocol](https://www.indexnow.org/documentation). Reuse an approved site key or have the operator generate one. Use a separate deployment variable and a UTF-8 root file `/<key>.txt` containing just the key. Never substitute an account credential. Keep values out of source and logs.
4. For a trusted production deployment only, verify the public file after routing and cache updates. In masked CI use `aeo-site-verify verify-setup <https-url> --indexnow-key <public-key> --strict` with substituted values. On shared runners call `verify_setup(url, indexnow_key=value)` in process to avoid argument logging. Require a successful page and `indexnow.checked`, status 200 and `matches` true. Exit status alone is insufficient without `--strict`. On failure check host, rewrites, redirects, stale caches and error-page fallbacks. Suppress notifications until fixed.

## Deployment rehearsal

Dry-run the changed URL list against the last successful release. Deduplicate public additions, updates and removals on the approved host. Exclude previews, private paths and tracking parameters. Skip empty sets. For root hosting, prepare JSON with `host`, `key` and `urlList` in batches of at most 10,000 per host. Confirm the endpoint and response meanings in the protocol before activation. Never submit from this audit. Have the operator review a redacted dry run and explicitly enable the job. Record batch size, release ID and response status after deployment. HTTP 200 acknowledges receipt only. Pause on rejection or rate limiting and inspect the documented cause before retrying.

## Reporting

Open [AI Performance](https://blogs.bing.com/webmaster/2026/2/Introducing-AI-Performance-in-Bing-Webmaster-Tools-Public-Preview/) for the verified property. Capture date range, active filters, total citations, average cited pages, sample grounding queries and page-level citations where available. Redact sensitive queries and identifiers. Distinguish unavailable data from measured zero. Compare identical periods and filters. Report verification, receipt and observed citations separately.
