# ParaPro AEO Site Setup Verifier & Adaptive Setup Skills

Public HTTPS site diagnostics and portable Agent Skills (`skills/setup-*/SKILL.md`) for verifying Search Console readiness, Bing Webmaster / IndexNow key hosting, Next.js App Router SSR & structured data, DNS SPF/DMARC/BIMI publication, and open-source release hygiene. Python 3.12+, standard library only.

## Indexing and removal review in 1.3.0

The verifier reports `robots_noindex_contradiction` only when it observes `noindex` and Googlebot is blocked by robots.txt or the URL appears in a sitemap. A crawlable, unlisted page can serve `noindex` without a contradiction. The verifier respects its own crawl restrictions and never assumes a blocked page contains a tag.

| Observed response | Page `removal_state` | Operator action |
| --- | --- | --- |
| HTTP 410 | `permanent_removal` | Confirm permanent removal and update internal links and sitemaps. |
| HTTP 200 with noindex | `soft_retirement` | Keep the page crawlable while retiring it from search. |
| HTTP 503 | `temporary_outage` | Send `Retry-After` in seconds or as an HTTP date and restore service promptly. |
| HTTP 404 or 500 | `review_removal` or `review_outage` | Confirm intent before changing status. Investigate unexpected failures. |

Every crawled 410 or 503 has a URL-specific finding carrying the page's `removal_state`. A 410 emits `page_removal_state` at info severity. A 503 emits the same code at medium severity when `Retry-After` contains ASCII delay seconds or a future GMT HTTP date with a matching weekday. A missing, expired or malformed value produces a high-severity `removal_state_mismatch`. A 404 or 500 retains its medium-severity mismatch and high-severity fetch finding.

## Install

```sh
python -m pip install .
```

This installs the `geo-seo-site-verify` console command (and legacy alias `aeo-site-verify`). You can also run `python aeo_site_setup_verifier.py` directly from this directory.

To install the five `setup-*` Agent Skills into Claude Code, Grok CLI, Codex, Antigravity, Cursor, or Kimi Code (from a PyPI install or source checkout), use the companion installer with `geo-seo-site-verify skills-dir`:

```sh
# From an installed wheel (or pass ./skills from a source checkout)
geo-seo-setup install-skills --platform all --skills-src "$(geo-seo-site-verify skills-dir)" --target-dir /path/to/project --apply
```

## Commands

Both commands operate on a **single exact HTTPS hostname** on port 443. Each connection validates every DNS answer before attempting any public IP. Connection failures fall back to the remaining distinct IPv4 and then IPv6 addresses within one deadline. TLS 1.2+ uses the original hostname for SNI and certificate verification. A certificate failure stops the connection.

The verifier follows same-host redirects, respects robots.txt and caps both transferred and decoded bodies at 2 MiB (identity, gzip or deflate). Pass `--allow-private` only as an explicit CLI opt-in for local/staging HTTP or private-IP audits.

```sh
# Full public setup diagnostic (HTML/SSR, robots.txt, sitemap, llms.txt, DNS TXT)
geo-seo-site-verify verify-setup https://example.com/

# Fail with exit code 1 if any non-info structured finding is raised
geo-seo-site-verify verify-setup https://example.com/ --strict

# Optional local Next.js htmlLimitedBots regex check, IndexNow key, markdown negotiation, and agent readiness probes
geo-seo-site-verify verify-setup https://example.com/ --html-limited-bots '/GPTBot|ClaudeBot/i' --indexnow-key <public-key> --check-markdown --check-agent-ready

# Same-host bounded crawl for SSR, canonical, hreflang, JSON-LD, orphan sitemap pages, and broken sitemap URLs
geo-seo-site-verify crawl https://example.com/ --max-pages 10 --max-depth 2 --check-orphans --check-sitemap-urls
```

### Reports for CI

Both commands print JSON by default. Choose `--format summary` for a short console report. `--json-out` writes the full result and `--md-out` writes a Markdown overview with findings and suggested fixes. Use distinct regular files in existing directories. These CLI-only options also work when the seed fails or strict mode exits with 1.

```sh
geo-seo-site-verify crawl https://example.com/ --check-orphans --strict --format summary --json-out audit.json --md-out audit.md
```

### IndexNow ownership and submission preview

`verify-setup --indexnow-key` checks the UTF-8 root key file by default. For [IndexNow option 2](https://www.indexnow.org/documentation), provide an absolute same-origin file URL without a query or fragment. The verifier uses a GET without redirects. It checks the file contents (`matches`) and whether the seed falls under the key file's directory (`in_scope`) separately.

```sh
geo-seo-site-verify verify-setup https://example.com/catalog/item --indexnow-key "$INDEXNOW_KEY" --indexnow-key-location "$INDEXNOW_KEY_LOCATION" --indexnow-dry-run --format summary
```

`--indexnow-dry-run` adds a redacted POST preview and explains HTTP 200, 202, 403 and 422. The statuses describe possible responses. The verifier never sends the submission. Without a key, the preview reports `ready: false` and skips the key-file GET. Normal site checks still run. The MCP arguments are `indexnow_key`, `indexnow_key_location`, and `indexnow_dry_run`. On shared runners, call `verify_setup` in process to keep key arguments out of command logs.

### Markdown discovery

`verify-setup` checks the leading H1 and H2 file lists in `llms.txt` and applies the same checks to the optional `llms-full.txt`. A single top-section `Base URL:` must name an absolute directory on the audited origin, without credentials, query or fragment. A missing trailing slash is added. Without a directive, relative links resolve against the file's final URL. See the [llms.txt format](https://llmstxt.org/).

HTML and HTTP `rel="describedby"` links can advertise up to five additional same-host files, reported under `llms_discovered`. Markdown links across all files share 15 distinct probes, starting with the most specific applicable directory. The verifier checks HTTP 200 and noindex, retaining the existing exception for a noindex Markdown mirror with a valid HTML canonical Link header. Truncation and robots exclusions are reported as incomplete coverage.

### Canonical and language links

Both commands check HTML and HTTP `Link` alternates, including self references and reciprocal links across languages. They resolve known redirect aliases, preserve query strings, and check up to 30 distinct same-host hreflang relationships. An unavailable or unparsed target cannot establish a missing return link.

`crawl` also follows unambiguous same-host canonical links, with up to 30 additional target probes under the shared deadline. These probes do not add pages to the navigation crawl. Findings include `canonical_chain`, `canonical_loop`, `canonical_to_noindex`, `hreflang_missing_self` and `hreflang_missing_return_link`. Cross-host declarations never authorize a request.

### Sitemap limits

`verify-setup` checks declared same-host sitemaps (or `/sitemap.xml`) and expands one level of sitemap indexes. For `crawl`, enable `--check-orphans` or `--check-sitemap-urls` to read sitemaps. Both commands accept these limits.

| CLI option | MCP property | Default | Range | Scope |
| --- | --- | ---: | ---: | --- |
| `--max-sitemaps` | `max_sitemaps` | 10 | 1–100 | Distinct child sitemaps across all indexes |
| `--max-sitemap-urls` | `max_sitemap_urls` | 500 | 1–50,000 | Same-host page entries collected across all URL sets |

For example, `geo-seo-site-verify verify-setup https://example.com/ --max-sitemaps 25 --max-sitemap-urls 5000` permits 25 child files. The 20-declaration robots.txt limit, 50 extra page probes for `--check-sitemap-urls`, and shared time budget still apply. Index reports include `sitemaps_checked`, the distinct `sitemap_urls_count`, and `sitemap_errors`. Unprocessed entries make coverage incomplete and fail `--strict`.

### Exit codes

| Exit | Meaning |
| --- | --- |
| `0` | Seed page returned HTTP 200 without errors and any requested strict checks passed |
| `1` | Seed page failed or was blocked, or strict mode found incomplete coverage or a non-`info` finding |
| `2` | Invalid arguments, refused URL or host, or a report file error |

### Evaluated crawlers (`robots.allowed_at_seed`)

`robots.txt` access is evaluated at the seed path for `AEOSiteVerifier` plus the `SITE_VERIFY_TOKENS` in `parapro_aeo_site_verify/crawlers.py`. `Twitterbot` is retained intentionally for link-preview compatibility with existing `allowed_at_seed` consumers.

That file is the same dated registry that geo-seo-kit uses. Each entry gives the crawler's purposes, whether its vendor says it may ignore robots.txt, the vendor page and the date it was read. `unknown` and `null` mean that no vendor statement was found. A `robots_blocks_ai_bot` finding repeats `purposes` and `may_ignore_robots`, so a deliberate training opt-out can be told apart from a blocked search crawler.

### AI-use preferences (`ai_preferences`)

When robots.txt states AI-use preferences, `robots.ai_preferences` (seed path) and `ai_preferences` on each crawled page give one answer for `search`, `ai_use` and `training`. They combine `Content-Signal`, `Content-Usage` (`draft-ietf-aipref-vocab-09`, `draft-ietf-aipref-attach-05`) and the shared `__usage_ai-training` group. `default` applies to crawlers without their own group, and `exceptions` lists known crawlers whose group gives another answer. The answers are `allow`, `disallow`, `unknown` and `not_crawlable`. The key is absent when nothing is stated. `content_signals` and `content_usage` still hold the raw values for `*`. Preference headers on a page are reported separately and are not part of this summary.

### MCP adapter contract (`handle_tool`)

Embedding servers may register `TOOLS` and call `handle_tool(name, arguments, allowed_hosts=...)`. Always supply `allowed_hosts` from server configuration outside model input. Results are JSON data with structured `findings` (each containing `code`, `severity`, `message`, and `fix`).

## Bundled Adaptive Skills

- `skills/setup-google-search-console/SKILL.md`
- `skills/setup-bing-webmaster-indexnow/SKILL.md`
- `skills/setup-nextjs-aeo-ssr/SKILL.md`
- `skills/setup-dns-dmarc-bimi-trust/SKILL.md`
- `skills/setup-open-source-mcp-and-dataset-release/SKILL.md`

## Tests

Run offline unit tests (no live network requests):

```sh
python -B -m unittest discover -s . -v
```

Licensed under the [MIT License](LICENSE).
