# Playbook 1: Technical Foundation (SSR, Crawlers, Schema, Parity, Freshness)

Verify that search engines and non-JS AI retrieval fetchers can crawl, extract, and trust your canonical pages before investing in new content.

## 1. Live Site & Crawler Policy Verification

Run the zero-false-claim site verifier against a live public root URL (or `--allow-private` on local staging):

```sh
geo-seo-site-verify verify-setup https://example.com/ --check-markdown
geo-seo-site-verify crawl https://example.com/ --check-orphans --check-sitemap-urls
```

Verify that `robots.txt` does not silently block discovery-critical AI search fetchers (`OAI-SearchBot`, `ChatGPT-User`, `PerplexityBot`, `Perplexity-User`, `Claude-SearchBot`, `Claude-User`, `Googlebot`, `Bingbot`).

Check server logs offline for silent `401`/`403`/`429`/`451` blocks, spoofed `Chrome/58.` user agents, explicit `Accept: text/markdown` requests, and sitemap coverage gaps:

```sh
geo-seo bot-logs access.jsonl --sitemap sitemap.xml --json-out bot-logs.json
```

MCP equivalent (offline): `aeo_analyze_bot_logs` with `lines` and optional `sitemap_xml` or `sitemap_urls`.

## 2. SSR Extractability & BLUF Capsules

Ensure primary answers render in initial HTML without client-side JavaScript execution and keep bottom-line-up-front (BLUF) capsules concise (35–75 words directly below H2/H3 headings):

```sh
geo-seo lint --html-file page.html --url https://example.com/guide --fail-on-error --json-out lint.json
```

MCP equivalents:
- `aeo_lint_html` (offline HTML + optional `canonical_url` and `llms_txt`)
- `aeo_lint_url` (approved public HTTPS URL with SSRF-pinned TLS and `robots.txt` check)

## 3. Schema.org JSON-LD `@id` Graph Integrity

Validate syntax, `@type` required/recommended fields, Google `Dataset.creator.@type` rules (`Organization` or `Person`), `@id` graph integrity (no duplicate definitions, dangling references, or cycles), and `noindex` URL leakage:

```sh
geo-seo schema-audit --html-file page.html --url https://example.com/guide --json-out schema.json
```

MCP equivalent (offline): `aeo_audit_schema`.

## 4. HTML <-> Markdown Mirror Parity (Optional)

If you publish `.md` mirrors or negotiate `Accept: text/markdown`, verify heading/word drift, `Vary: Accept`, RFC 8288 `Link` (`rel="alternate"` / `rel="canonical"`), `X-Robots-Tag: noindex`, `x-markdown-tokens`, `Content-Signal`, and cookie-bypass isolation:

```sh
geo-seo md-parity --html-file page.html --md-file page.md --url https://example.com/guide --json-out md-parity.json
```

MCP equivalent (offline): `aeo_check_md_parity`.

## 5. QRG Section 9.4 Freshness Integrity

Audit sitemap `<lastmod>` and page JSON-LD `datePublished`/`dateModified` for uniform build-date sitemaps (`>= 5` URLs with `>= 80%` sharing one calendar day), future dates, inverted dates (`dateModified < datePublished`), and `> 30`-day sitemap-vs-JSON-LD drift:

```sh
geo-seo freshness-integrity --sitemap sitemap.xml --pages pages.json --json-out freshness.json
```

MCP equivalent (offline): `aeo_audit_freshness_integrity`.

## 6. Internal Link Graph & CI Gate

Identify click-depth bottlenecks, orphan URLs, and PageRank equity distribution, then gate regressions in CI:

```sh
geo-seo link-graph crawl-links.json --root-url https://example.com/ --json-out link-graph.json
geo-seo ci-gate lint.json --max-high 0
```

MCP equivalent (offline): `aeo_analyze_link_graph`.
