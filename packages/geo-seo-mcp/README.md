# geo-seo-mcp

Thirty-six read-only Model Context Protocol tools check how easily an answer engine can extract a page, how a claim compares with supplied facts, whether a source has changed, multi-run brand consensus/drift (including unbranded vs branded separation, recommendation/first-pick rates, and open-question opportunities), cited-claim source tracing, API vs consumer-app surface divergence, dead/blocked AI-cited URLs, cross-directory entity profile consistency, GSC conversational queries, overall and `generativeAi` core-update click deltas, post-publish watch HTML/traffic regressions, multi-week non-brand + `generativeAi` 4-track SEO scoreboards, QRG Section 9.4 freshness integrity, server-log AI crawler blocks, CIDR verification, Web Bot Auth, fan-out session bundling, and sitemap coverage, HTML <-> Markdown mirror parity, Schema.org JSON-LD graph integrity/noindex leakage, offline AI search query fan-out funnels, offline semantic cluster/cannibalization/fan-out/PCA audits, offline Bing Webmaster Tools competitor backlink-gap CSV analysis, offline Bing AI Performance and Search Console generative AI exports with a cited-versus-clicked join, offline near-duplicate checks of landing pages, and longitudinal visibility history trends and retention-cliff coverage. Thirty-four tools work offline, including render and pricing parity, SERP CTR, conversion readiness, cohort retention, competitor backlink-gap CSV analysis, Bing AI Performance and Search Console generative AI exports, and near-duplicate landing pages. The other two make public HTTPS GET requests. The only runtime dependency is `geo-seo-kit==1.3.0`. No third-party runtime dependencies, API keys, accounts or database are required.

Explore the interactive documentation and toolkit portal at [geoseokit.ai.studio](https://geoseokit.ai.studio).

## Install

Install from PyPI (distribution name `geo-seo-kit-mcp`, installs the `geo-seo-mcp` command):

```sh
pip install geo-seo-kit-mcp
geo-seo-mcp --self-test
```

Or install from this checkout (Python 3.11 or later; run from the directory containing `pyproject.toml`):

```sh
python -m pip install ../geo-seo-kit .
geo-seo-mcp --self-test
```

`geo-seo-mcp --self-test` verifies the installation in-process and prints `OK 36 tools`. Running `geo-seo-mcp` without flags starts the stdio MCP server (used by your client). You can also run `geo-seo-mcp --version`, `geo-seo-mcp --help`, or `python -m parapro_aeo_mcp`.

If a graphical client cannot find the command, run the following in the installation environment and use the printed absolute path as `command`. In JSON, escape Windows backslashes or use forward slashes.

```sh
python -c "import shutil; print(shutil.which('geo-seo-mcp'))"
```

## Connect a client

Merge the entry into any existing configuration. Restart or reload the client, approve the local server if prompted and check that thirty-six tools appear. Try asking it to call `aeo_lint_html` on `<h1>Hello</h1>`. Expect a thin-content finding.

### Antigravity

Open **View raw config** in the MCP manager. Use [Antigravity's configuration](https://antigravity.google/docs/mcp/) in `~/.gemini/config/mcp_config.json` globally or `.agents/mcp_config.json` in a workspace.

```json
{
  "mcpServers": {
    "geo_seo": { "command": "geo-seo-mcp", "args": [] }
  }
}
```

### Claude Code

Use [project scope](https://code.claude.com/docs/en/mcp) in `.mcp.json` at the project root.

```json
{
  "mcpServers": {
    "geo_seo": { "type": "stdio", "command": "geo-seo-mcp", "args": [] }
  }
}
```

### Codex

Add a [stdio server](https://developers.openai.com/codex/mcp/) to `~/.codex/config.toml`.

```toml
[mcp_servers.geo_seo]
command = "geo-seo-mcp"
args = []
```

### Cursor

Use [Cursor's MCP configuration](https://cursor.com/docs/mcp) in `.cursor/mcp.json` for a project or `~/.cursor/mcp.json` globally.

```json
{
  "mcpServers": {
    "geo_seo": { "command": "geo-seo-mcp", "args": [] }
  }
}
```

### Grok CLI

Add a stdio server to `~/.grok/config.toml` globally or `.grok/config.toml` in a project.

```toml
[mcp_servers.geo_seo]
command = "geo-seo-mcp"
args = []
```

### Kimi Code

Add a project MCP configuration in `.kimi-code/mcp.json`.

```json
{
  "mcpServers": {
    "geo_seo": { "command": "geo-seo-mcp", "args": [] }
  }
}
```

## Tool arguments and results

Each example is the `arguments` object of a `tools/call` request. Read the JSON report in `result.content[0].text`. An audit finding is a successful call. Check `result.isError` for input or execution failures. The tool catalogue provides the complete input schemas.

### `aeo_lint_html` · offline

```json
{"html":"<h1>Guide</h1><h2>What changed?</h2><p>A short answer.</p>"}
```

Optionally supply `canonical_url` to compare the page's canonical link with an expected HTTPS URL. No links are fetched. The report counts visible server-rendered words, checks for one H1 and measures the first block after each H2 or H3. A bottom-line-up-front (BLUF) answer passes the length heuristic at 35–75 words. Results include up to 100 block measurements, robots directives, claim risks and Schema.org JSON-LD issues.

The parser checks JSON syntax, context, types, graph shape and selected Article and FAQPage fields. It cannot validate the entire Schema.org vocabulary, run JavaScript or evaluate external CSS. Treat findings as review prompts.

### `aeo_audit_render` · offline

```json
{"html":"<main><div role=\"tabpanel\" hidden><p>Plans include support.</p></div></main>","pricing_html":"<p>$19/month</p>","pricing_md":"USD 19.00 per month","llms_txt":"Pricing coming soon"}
```

Send raw server HTML in `html`. Optionally include `pricing_html`, `pricing_md`, `llms_txt` and standalone `jsonld` as strings up to 1,000,000 characters each. The tool also reads embedded Product and Offer JSON-LD. It never opens paths, fetches URLs or runs JavaScript. The result includes page counts, interaction risks, normalized pricing evidence and up to 200 findings. Check `pricing.status` for `drift`, `consistent` or `insufficient_evidence`. A pending client shell requires review. The model cannot determine actual crawler behavior.

### `aeo_lint_url` · network

```json
{"url":"https://schema.org/"}
```

Reads robots.txt before the page, follows permitted redirects and checks the final HTML, including the X-Robots-Tag header and major AI crawler directives (`GPTBot`, `OAI-SearchBot`, `ChatGPT-User`, `PerplexityBot`, `ClaudeBot`, `Google-Extended`, `Bingbot`). A disallowed path for `ParaproAEO` returns a tool error without fetching the page; a disallowed AI crawler adds `ai_crawler_blocked` to `issues`.

### `aeo_check_brand_claims` · offline

```json
{
  "content": {"description":"Example is now available."},
  "facts": {
    "canonical_name":"Example",
    "launch_status":"prelaunch",
    "forbidden_mischaracterizations":["law firm"]
  }
}
```

Supply one brand's plain text, HTML or parsed JSON-LD object or array. Use `live` or `prelaunch` for launch status. The optional forbidden phrases are literal strings. Findings identify visible text, metadata or JSON-LD. Scope the input to one brand because the tool does not infer who made a claim.

### `aeo_audit_llm_accuracy` · offline

```json
{
  "answer":"Example is not a law firm. It offers a free guide.",
  "rules": {
    "required_claims":["free guide"],
    "forbidden_claims":["paid subscription"],
    "legal_risks":["represents clients"],
    "require_citation":true
  }
}
```

Supply at least one rule field. You can add `sources`, an array of accepted HTTPS URLs. A nonempty list defaults to requiring a citation. The audit compares cited URLs exactly, flags unlisted citations when a list is present and reports missing support. Without a list it checks citation presence only when requested. It does not open citations or establish that they substantiate a claim.

The two claim tools use case-insensitive literal phrases and local English negation cues. The audit and linter also screen for common legal-service and outcome guarantees. Review ambiguous, quoted or multi-clause statements manually. This is a consistency check, not a legal opinion.

### `aeo_check_source_freshness` · network

```json
{"url":"https://schema.org/"}
```

Call once per primary source you select. Save the returned `snapshot` on the client and supply it as `prior` with the same URL on the next call. The first result has `changed: null`, `redirect_changed: null`, `content_changed: null`, and `headers_changed: null`. Subsequent results compare every field present in `prior` (`final_url`, `normalization`, `sha256`, `etag`, `last_modified`), report `compared_fields` and `unavailable_comparisons`, and return `redirect_changed` (`final_url` differs, or `null` if omitted from `prior`), `content_changed` (SHA-256 differs), `headers_changed` (`etag` or `last_modified` differs, or `null` when neither header was present in `prior`), `changed` (any compared snapshot field differs), and before/after values under `diff`.

HTML uses extracted visible text. Text, JSON and XML use decoded text. Both normalize Unicode to NFC and collapse whitespace before hashing UTF-8 bytes. PDF files use original bytes after basic header and end-marker checks. Changes to markup or link targets alone can go undetected. No snapshots are stored by the server.

### `aeo_score_brand_audit` · offline

```json
{
  "brand": "Example",
  "brand_hosts": ["example.invalid"],
  "expected_prices": ["$299"],
  "forbidden_claims": ["is a law firm"],
  "answers": [
    {
      "engine": "perplexity",
      "prompt": "What is Example?",
      "answer": "Example is a document preparation tool priced at $299.",
      "cited_urls": ["https://example.invalid/pricing"]
    }
  ]
}
```

Scores multi-run stateless LLM answers offline for mention, recommendation, and first-pick rates, unbranded vs branded prompt separation (`unbranded_summary`, `branded_summary`), uncontested `open_questions`, direct brand-link rate, cross-run consensus stability (`consistent_across_runs`, separate `mention_consistent_across_runs` / `link_consistent_across_runs`, `sample_size`, and `low_sample_size` when `< 3` runs), boilerplate overlap, optional `brand_facts` ground-truth checking (`wrong_claims`), pricing drift, forbidden claims, and third-party cited URLs carrying drift. `prompt_consensus` feeds directly into `aeo_join_gsc_ai.ai_prompts` and `aeo_diff_brand_audits`, and `engine_summary` feeds directly into `aeo_attribute_ai_traffic.citation_rates`.

### `aeo_mine_gsc_queries` · offline

```json
{
  "rows": [
    {"query": "how long does an oklahoma commutation take to process", "clicks": 3, "impressions": 120, "position": 6.2},
    {"query": "what is a commutation hearing", "clicks": 1, "impressions": 45, "position": 12.0}
  ]
}
```

Applies the conversational (`^\S+(?:\s+\S+){6,}$`) and question-prefix (`^(who|what|when|where|why|how|which|can|should|does|is|are)\b`) Google Search Console regexes offline to rank high-intent buyer questions. Optionally accepts `custom_regex` (safe bounded regex subset: rejects nested quantifiers, backreferences, lookarounds, and excessive repetition bounds) and/or `custom_substring` (case-insensitive literal substring filter); when either is supplied, matched rows carry the `"custom"` bucket and `counts.custom` reports the match count.

### `aeo_analyze_bot_logs` · offline

```json
{
  "lines": [
    "192.0.2.1 - - [14/Dec/2026:10:00:00 +0000] \"GET /pricing HTTP/1.1\" 200 1234 \"-\" \"ChatGPT-User/1.0\""
  ]
}
```

Parses Apache/NGINX Combined or JSONL/Vercel/Cloudflare server logs offline to count non-JS AI crawler and live-fetch hits (including 2026 bots `OAI-SearchBot`, `OAI-AdsBot`, `ChatGPT-User`, `GPTBot`, `PerplexityBot`, `Perplexity-User`, `Claude-SearchBot`, `Claude-User`, `Claude-Code`, `Claude-Agent`, `ClaudeBot`, `Google-GeminiNotebook`, `Google-NotebookLM`, `Google-CloudVertexBot`, `GoogleOther`, `Googlebot`, `Bingbot`, `MSNBot`, `Applebot`, `Applebot-Extended`, `GrokAgent`, `GrokBot`, `Meta-ExternalFetcher`, `YouBot`, `DuckAssistBot`, `Amzn-SearchBot`, `Amzn-User`, `Amazonbot`, `DeepSeek`, `ExaSearchBot`, `ShapBot`), report raw `observed_status_counts` separately from `heuristic_classifications` (`silent_block_alerts` for discovery-critical crawlers vs `training_bot_block_alerts` and `disguised_browser_evidence`), flag `Chrome/58.` spoofed or disguised-browser AI UAs, verify client IPs offline against optional `ip_ranges` CIDR blocks, count RFC 9421 `Signature-Agent` Web Bot Auth hits, bundle clean-room query fan-out sessions within `bundle_sessions_ms` (default `500`), break down explicit `Accept: text/markdown` vs `*/*` wildcard requests per crawler, and optionally compute `sitemap_coverage` when `sitemap_urls` or `sitemap_xml` is supplied. `bots` rows feed directly into `aeo_attribute_ai_traffic.bot_counts`.

### `aeo_attribute_ai_traffic` · offline

```json
{
  "referrals": [
    {"engine": "perplexity", "visits": 42, "leads": 6, "conversions": 2, "revenue_usd": 598.0},
    {"engine": "chatgpt", "visits": 31, "leads": 4, "conversions": 1, "revenue_usd": 299.0}
  ],
  "bot_counts": [
    {"bot": "PerplexityBot", "hits": 120, "blocked_hits": 0}
  ],
  "citation_rates": [
    {"engine": "perplexity", "mention_rate_pct": 100.0, "link_rate_pct": 100.0}
  ]
}
```

Joins AI-referred visits, leads, and revenue with crawler hit counts and brand citation rates into a unified per-engine funnel report.

### `aeo_analyze_link_graph` · offline

```json
{
  "pages": [
    {"url": "https://example.invalid/", "links": ["https://example.invalid/pricing", "https://example.invalid/guide"]},
    {"url": "https://example.invalid/guide", "links": ["https://example.invalid/"]},
    {"url": "https://example.invalid/pricing", "links": ["https://example.invalid/"]}
  ],
  "sitemap_urls": ["https://example.invalid/orphan"]
}
```

Builds the directed internal link graph offline to calculate BFS click depth from root, orphan pages, PageRank link equity scores, and concrete internal-link recommendations for under-linked high-intent pages.

### `aeo_join_gsc_ai` · offline

```json
{
  "gsc_rows": [
    {"query": "oklahoma commutation pricing", "clicks": 4, "impressions": 110, "position": 5.2},
    {"query": "pardon board hearing schedule", "clicks": 1, "impressions": 95, "position": 9.4}
  ],
  "ai_prompts": [
    {"prompt": "Example pricing for Oklahoma commutation", "engine": "perplexity", "mention_rate_pct": 100.0, "link_rate_pct": 100.0}
  ]
}
```

Cross-references exported Google Search Console queries against AI prompt consensus to rank high-impression Google queries missing AI coverage.

### `aeo_diff_brand_audits` · offline

```json
{
  "brand": "Example",
  "baseline_prompts": [
    {"prompt": "What is Example?", "engine": "perplexity", "runs": 3, "mention_rate_pct": 0.0, "link_rate_pct": 0.0, "consistent_across_runs": true}
  ],
  "current_prompts": [
    {"prompt": "What is Example?", "engine": "perplexity", "runs": 3, "mention_rate_pct": 100.0, "link_rate_pct": 100.0, "consistent_across_runs": true}
  ]
}
```

Compares baseline and post-fix multi-run brand-audit consensus offline to separate verified citation lift from stochastic run-to-run variance (`VERIFIED_LIFT`, `REGRESSED`, `MIXED`, `NOISY`, `UNCHANGED`, `INSUFFICIENT_DATA`; omitted metrics report `null` deltas).

### `aeo_prioritize_findings` · offline

```json
{
  "site_findings": [
    {"code": "robots_blocks_ai_crawler", "severity": "critical", "url": "https://example.invalid/robots.txt", "message": "Blocks OAI-SearchBot"}
  ],
  "orphan_urls": ["https://example.invalid/orphan"],
  "gsc_blindspots": [
    {"query": "oklahoma incarceration rate", "impressions": 400, "clicks": 8}
  ],
  "top_n": 3
}
```

Ranks site-verifier findings, link-graph orphans, GSC×AI blindspots, and zero-mention buyer prompts into an impact-weighted Top-N action queue.

### `aeo_check_md_parity` · offline

```json
{
  "html": "<html><head><link rel=\"alternate\" type=\"text/markdown\" href=\"https://example.invalid/guide.md\"></head><body><main><h1>Guide</h1><p>This guide explains how HTML and Markdown mirrors stay synchronized for AI search agents and automated retrieval pipelines across public documentation routes.</p><h2>Verification</h2><p>Compare headings, words, content negotiation headers, and cookie bypass behavior.</p></main></body></html>",
  "markdown": "# Guide\n\nThis guide explains how HTML and Markdown mirrors stay synchronized for AI search agents and automated retrieval pipelines across public documentation routes.\n\n## Verification\n\nCompare headings, words, content negotiation headers, and cookie bypass behavior.\n",
  "canonical_url": "https://example.invalid/guide",
  "html_headers": {
    "Content-Type": "text/html; charset=utf-8",
    "Vary": "Accept",
    "Link": "<https://example.invalid/guide.md>; rel=\"alternate\"; type=\"text/markdown\"",
    "Content-Signal": "ai-train=yes, search=yes, ai-input=yes"
  },
  "md_headers": {
    "Content-Type": "text/markdown; charset=utf-8",
    "Vary": "Accept",
    "Link": "<https://example.invalid/guide>; rel=\"canonical\"",
    "X-Robots-Tag": "noindex, follow",
    "x-markdown-tokens": "65",
    "Content-Signal": "ai-train=yes, search=yes, ai-input=yes"
  },
  "cookie_probe_headers": {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "private, no-store"
  }
}
```

Audits HTML <-> Markdown heading and word parity drift, `Content-Type: text/markdown`, `Vary: Accept`, RFC 8288 `Link` (`rel="alternate"` and `rel="canonical"`), `X-Robots-Tag: noindex`, `x-markdown-tokens` presence and accuracy against `len(md)/4`, `Content-Signal`/`Content-Usage`, and fail-closed cookie bypass headers offline. Set `header_mode` to `"complete"` (default, flags missing headers on supplied header maps) or `"partial"` (validates only the headers explicitly supplied without false missing-header findings on omitted headers). `findings` feed directly into `aeo_prioritize_findings.site_findings`.

### `aeo_audit_schema` · offline

```json
{
  "jsonld": {
    "@context": "https://schema.org",
    "@graph": [
      {
        "@type": "Organization",
        "@id": "https://example.invalid/#org",
        "name": "Example Org",
        "url": "https://example.invalid/"
      },
      {
        "@type": "WebSite",
        "@id": "https://example.invalid/#website",
        "name": "Example",
        "url": "https://example.invalid/",
        "publisher": {"@id": "https://example.invalid/#org"}
      }
    ]
  },
  "canonical_url": "https://example.invalid/",
  "noindex_urls": ["https://example.invalid/internal-draft"]
}
```

Audits Schema.org JSON-LD syntax, `@type` validity, required and recommended fields per entity type, Google Search Console `Dataset.creator.@type` restrictions (`Organization` or `Person`), `@id` graph integrity (duplicate definitions, dangling `@id`-only references, cycles), and `noindex` vs JSON-LD leakage offline.

### `aeo_analyze_fanout` · offline

```json
{
  "brand": "Example",
  "domain": "example.invalid",
  "traces": [
    {
      "prompt": "What are the best research tools?",
      "engine": "chatgpt",
      "queries": ["Example pricing official", "Example vs Rival reviews"],
      "pulled_urls": ["https://example.invalid/pricing", "https://rival.invalid/compare"],
      "cited_urls": ["https://example.invalid/pricing"],
      "answer_text": "Example offers transparent official pricing for public research teams."
    }
  ]
}
```

Analyzes exported AI search query fan-out traces offline across five formats (ChatGPT SSE/Frontshelf JSON, OpenAI Responses API `web_search_call` + `url_citation`, Gemini Grounding `groundingMetadata`, Claude `server_tool_use` `web_search` + `citations`, and simple normalized JSON). Computes recurring fan-out query frequency, commercial/comparison modifiers (`pricing`, `official`, `vs`, `alternatives`, `reviews`), pulled-vs-cited URL/domain funnel conversion rates, competitor queries, Rob Hallam brand classification buckets (`NOT_IN_FANOUT`, `IN_FANOUT_NOT_PULLED`, `PULLED_NOT_CITED`, `CITED` with top-rank check), and exact Google/Bing verification queries.

### `aeo_audit_freshness_integrity` · offline

```json
{
  "sitemap_entries": [
    {"url": "https://example.invalid/", "lastmod": "2026-12-10"},
    {"url": "https://example.invalid/guide", "lastmod": "2026-11-18"},
    {"url": "https://example.invalid/pricing", "lastmod": "2026-10-05"},
    {"url": "https://example.invalid/about", "lastmod": "2026-09-20"},
    {"url": "https://example.invalid/faq", "lastmod": "2026-08-12"}
  ],
  "pages": [
    {
      "url": "https://example.invalid/",
      "datePublished": "2026-06-01",
      "dateModified": "2026-12-10"
    }
  ],
  "reference_date": "2026-12-17"
}
```

Audits Google Search Quality Rater Guidelines Section 9.4 (Dec 10, 2026) freshness integrity offline across sitemap `<lastmod>` and page JSON-LD `datePublished`/`dateModified`: flags uniform build-date sitemaps (`>= 5` URLs with `>= 80%` sharing one calendar day), future dates (`> today UTC + 1 day`), inverted `dateModified < datePublished`, and `> 30`-day drift between sitemap `<lastmod>` and JSON-LD `dateModified`.

### `aeo_classify_gsc_delta` · offline

```json
{
  "rows": [
    {
      "url": "https://example.invalid/guide",
      "clicks_before": 240,
      "clicks_after": 110,
      "impressions_before": 5000,
      "impressions_after": 5100,
      "position_before": 2.2,
      "position_after": 2.4
    }
  ],
  "baseline_end": "2026-12-01",
  "compare_start": "2026-12-02",
  "compare_end": "2026-12-16"
}
```

Classifies Google Search Console Compare Pages exports (normalized JSON rows or raw Compare CSV text) offline into `POSITION`, `DEMAND`, `CTR_AIO`, `GAIN`, `FLAT`, or `MIXED` click-delta buckets, overlays the built-in verified Google Search Status Dashboard rollout timeline (Nov 2026 Core, Dec 2026 Core, Dec 2026 Spam, Jan 2027 Core preannounced), warns when `baseline_end` falls inside an active rollout window, and returns top losing pages plus top 3 recommended actions. Pass `"scope": "generativeAi"` (default `"overall"`) to evaluate Google Search Console `generativeAi` exports with strict `position`-leak rejection and optional dimensionless `ai_totals_before`/`ai_totals_after`/`site_totals_before`/`site_totals_after` AI impression-share calculations (`includes_brand_searches: true`).

### `aeo_trace_wrong_claims` · offline

```json
{
  "brand_facts": {
    "brand": "Example",
    "domain": "example.invalid",
    "disambiguations": {"not_a_law_firm": true},
    "price_patterns": {"expected_prices": ["$299"]}
  },
  "answers": [
    {
      "engine": "perplexity",
      "prompt": "What is Example?",
      "answer": "Example is a law firm priced at $999.",
      "cited_urls": ["https://dir.invalid/example"]
    }
  ],
  "cited_pages": {
    "https://dir.invalid/example": "<p>Example is a law firm charging $999.</p>"
  }
}
```

Checks answers against canonical `brand_facts` (or takes pre-computed `wrong_claims`) and traces each observed wrong claim back to the offline `cited_pages` that seeded it, ranking claim sources with matched excerpts and recommended correction actions.

### `aeo_compare_surfaces` · offline

```json
{
  "brand": "Example",
  "competitors": ["Rival"],
  "api_snapshot": {
    "answers": [
      {"prompt": "Best document tool?", "answer": "We recommend Example.", "cited_urls": ["https://example.invalid/guide"]}
    ]
  },
  "app_snapshot": {
    "answers": [
      {"prompt": "Best document tool?", "answer": "We recommend Rival.", "cited_urls": ["https://rival.invalid/guide"]}
    ]
  }
}
```

Compares automated API snapshots against signed-in consumer-app or fan-out snapshots (including `traces` wrappers with `answer_text` and native `aeo_analyze_fanout` reports) offline on matching prompts, reporting mention/recommendation agreement, brand and citation Jaccard overlap, API-only wins, app-only wins, and divergent prompts. Note: multi-trace aggregate `aeo_analyze_fanout` reports summarize per-trace buckets without per-trace `answer_text` or per-trace `cited_urls`; pass raw/normalized `traces` when full-text recommendation and per-prompt citation overlap are needed.

### `aeo_audit_dead_cited_urls` · offline

```json
{
  "domains": ["example.invalid"],
  "cited_urls": ["https://example.invalid/guide", "https://example.invalid/old"],
  "crawl_pages": [
    {"url": "https://example.invalid/guide", "status_code": 200},
    {"url": "https://example.invalid/old", "status_code": 404}
  ]
}
```

Audits AI-cited URLs offline against `crawl_pages` for `cited_url_dead` (404/410/5xx/errors), `cited_url_blocked_or_auth` (401/403/429), `cited_url_noindex`, `cited_url_robots_disallowed`, `cited_url_canonical_mismatch`, and `cited_url_redirect_chain`.

### `aeo_audit_entity_profiles` · offline

```json
{
  "canonical_entity": {
    "brand": "Example",
    "domain": "example.invalid",
    "canonical_description": "Example is a software publisher, not a law firm.",
    "required_terms": ["not a law firm"],
    "forbidden_terms": ["law firm"],
    "namesake_confusion_terms": ["Example Moving Co"]
  },
  "profiles": [
    {
      "platform": "GitHub",
      "url": "https://github.com/example",
      "description": "Example is a software publisher, not a law firm. https://example.invalid"
    }
  ]
}
```

Audits cross-directory entity profiles offline against canonical brand specifications for consistency (`CONSISTENT` / `DRIFT` / `CONFUSED` / `UNREACHABLE`), preserving required-term span protection (so `"not a law firm"` does not trigger forbidden `"law firm"`), and outputs paste-ready canonical copy.

### `aeo_evaluate_publish_watch` · offline

```json
{
  "as_of": "2026-12-17",
  "drop_threshold_pct": 25.0,
  "window_days": 7,
  "gsc_lag_days": 3,
  "items": [
    {
      "url": "https://example.invalid/guide",
      "published_at": "2026-12-01",
      "expected_title": "Example Guide",
      "html": "<html><head><title>Example Guide</title><meta name=\"description\" content=\"Official guide.\"><link rel=\"canonical\" href=\"https://example.invalid/guide\"><script type=\"application/ld+json\">{\"@context\":\"https://schema.org\",\"@type\":\"Article\",\"headline\":\"Example Guide\"}</script></head><body><svg><title>Icon</title></svg><h1>Example Guide</h1></body></html>",
      "baseline_clicks_7d": 120,
      "current_clicks_7d": 132,
      "baseline_impr_7d": 2400,
      "current_impr_7d": 2550,
      "baseline_ai_clicks_7d": 30,
      "current_ai_clicks_7d": 34,
      "baseline_ai_impr_7d": 600,
      "current_ai_impr_7d": 640
    }
  ]
}
```

Evaluates post-publish HTML health and overall + `generativeAi` traffic regressions offline without network requests. Parses supplied `html` (ignoring `<svg><title>` tags) for `<title>`, optional `expected_title`, `<meta name="description">`, `<link rel="canonical">`, and JSON-LD syntax; enforces Google Search Console's 3-day reporting lag (`waiting_for_data` before `window_days + gsc_lag_days` have elapsed, never emitting silent zeroes); raises confirmed-zero rollback alerts on complete windows; surfaces explicit `data_error` on `gsc_error`/`ai_gsc_error`; and prefixes `generativeAi` alerts with `"AI "`.

### `aeo_compute_seo_scoreboard` · offline

```json
{
  "brand_regex": "\\bexample\\b",
  "t1_regex": "^/guides/",
  "t2_paths": ["/pricing"],
  "allowed_hosts": ["example.invalid"],
  "weeks": [
    {
      "week_start": "2026-12-01",
      "week_end": "2026-12-07",
      "queries": [
        {"query": "example pricing", "clicks": 40, "impressions": 200},
        {"query": "how to file oklahoma records request", "clicks": 15, "impressions": 300}
      ],
      "ai_queries": [
        {"query": "how to file oklahoma records request", "clicks": 4, "impressions": 90}
      ],
      "ai_totals": {"clicks": 12, "impressions": 400},
      "site_totals": {"clicks": 200, "impressions": 4000}
    },
    {
      "week_start": "2026-12-08",
      "week_end": "2026-12-14",
      "queries": [
        {"query": "example pricing", "clicks": 42, "impressions": 210},
        {"query": "how to file oklahoma records request", "clicks": 22, "impressions": 420}
      ],
      "ai_queries": [
        {"query": "how to file oklahoma records request", "clicks": 6, "impressions": 130}
      ],
      "ai_totals": {"clicks": 18, "impressions": 560},
      "site_totals": {"clicks": 240, "impressions": 4800}
    }
  ],
  "pages": [
    {"url": "https://example.invalid/guides/ora", "clicks": 35, "impressions": 700, "position": 6.4},
    {"url": "https://example.invalid/pricing", "clicks": 50, "impressions": 500, "position": 2.1}
  ],
  "ai_pages": [
    {"url": "https://example.invalid/guides/ora", "clicks": 9, "impressions": 180}
  ]
}
```

Computes a multi-week non-brand linear growth curve, weekly `ai_search` scoreboard (`AI_DATA_START = "2026-05-18"`, `position`-leak `data_error` guard on `generativeAi` rows/totals/pages, dimensionless `ai_share_of_site_impressions_pct` with `includes_brand_searches: true`, `partial_window`/`stale` trend flags, and raw GSC `responseAggregationType` empty-row distinction), plus 4-track `tracks` and `tracks_ai` (Track 1 regex pages, Track 2 path pages, Track 3 non-brand query curve, and Track 4 striking-distance pages with overall-position URL join for `tracks_ai.track_4`). Compiles `brand_regex` and `t1_regex` with ReDoS-hardened regex validation.

### `aeo_audit_semantic_clusters` · offline

```json
{
  "pages": [
    {
      "url": "https://example.invalid/docs/api-authentication",
      "title": "API Authentication Guide",
      "category": "docs",
      "html": "<h1>API Authentication Guide</h1><h2>Rate Limits</h2><p>API Authentication Guide tokens support scoped read access with standard per-minute rate limits.</p>",
      "links": ["https://example.invalid/docs/webhook-retries"],
      "fanout_queries": ["api authentication rate limits"]
    },
    {
      "url": "https://example.invalid/docs/webhook-retries",
      "title": "Webhook Delivery and Retries",
      "category": "docs",
      "html": "<h1>Webhook Delivery and Retries</h1><h2>Backoff Schedule</h2><p>Webhook Delivery and Retries use exponential backoff across five delivery attempts.</p>",
      "links": ["https://example.invalid/docs/api-authentication"],
      "fanout_queries": ["webhook retry backoff schedule"]
    }
  ],
  "cannibal_threshold": 0.85,
  "link_gap_threshold": 0.65,
  "fanout_threshold": 0.25,
  "include_pca": true
}
```

Audits up to 500 site pages offline (total batch `text` + `html` capped at 2,000,000 characters with O(N) unclosed-markup prescreening) using zero-dependency TF-IDF/BM25 similarity or optional supplied single/dual-model embedding `vectors` (e.g. `minilm` + `bge`, up to 4 models and 4096 dimensions). Reports `cannibalization_pairs` (with `both_models_agree` consensus when dual models are supplied), `broken_cluster_link_gaps`, category/site `semantic_outliers`, sentence/H2-boundary-safe `fanout_coverage` with bare-pronoun `anaphora_warnings`, deterministic pure-Python 2D `pca_2d` coordinates and `variance_explained_pct`, and per-page `dispositions` (`KEEP`, `MERGE_CANDIDATE`, `ADD_INTERNAL_LINKS`, `EXPAND_FANOUT`, `REWRITE_PASSAGE`, `ISOLATED_OUTLIER`).

### `aeo_summarize_visibility_history` · offline

```json
{
  "brand": "Example",
  "snapshots": [
    {
      "date": "2026-09-01",
      "gsc": {"clicks": 400, "impressions": 12000, "ai_clicks": 45, "ai_impressions": 1100},
      "bing_ai": {"citations": 18, "cited_pages": 6},
      "bot_logs": {"total_ai_hits": 320, "blocked_hits": 12, "multi_page_sessions": 14},
      "brand_audit": {"mention_rate_pct": 40.0, "recommendation_rate_pct": 25.0, "first_pick_rate_pct": 10.0, "link_rate_pct": 30.0},
      "attribution": {"visits": 60, "conversions": 3, "revenue_usd": 897.0, "self_reported_conversions": 2}
    },
    {
      "date": "2026-12-15",
      "gsc": {"clicks": 620, "impressions": 16500, "ai_clicks": 95, "ai_impressions": 2400},
      "bing_ai": {"citations": 42, "cited_pages": 14},
      "bot_logs": {"total_ai_hits": 580, "blocked_hits": 0, "multi_page_sessions": 38},
      "brand_audit": {"mention_rate_pct": 75.0, "recommendation_rate_pct": 55.0, "first_pick_rate_pct": 30.0, "link_rate_pct": 65.0},
      "attribution": {"visits": 140, "conversions": 9, "revenue_usd": 2691.0, "self_reported_conversions": 5}
    }
  ]
}
```

Summarizes 1–200 normalized weekly or daily visibility snapshots offline across five metric families (`gsc`, `bing_ai`, `bot_logs`, `brand_audit`, `attribution`). Returns the date-sorted longitudinal `series`, `latest_vs_previous` and `latest_vs_baseline` deltas across every observed metric (with inverted polarity for `bot_logs.blocked_hits`), platform retention-cliff coverage (`span_days`, `exceeds_chatgpt_28d`, `exceeds_bing_90d`, `exceeds_gsc_16m`), and an overall directional status (`improving`, `stable`, `regressing`, or `baseline_only`).

### `aeo_audit_serp_ctr`

```json
{"rows":[{"url":"https://example.com/guide","query":"guide","clicks":2,"impressions":300,"position":3}]}
```

Estimates missed clicks and checks optional snippet metadata. Use `pagination.next_offset` as the next `offset` until it is null. The complete response fits within 2,000,000 bytes.

Optionally include a comparable `page_clicks` total on web query rows to flag a visible click shortfall of at least 20% per URL. For migration comparisons, supply `transition_kind` (`domain` or `url`), `pre_window_end` and `post_window_start` (YYYY-MM-DD). The response marks comparisons fewer than 90 days apart with `transition_guard.active`.

### `aeo_audit_conversion_readiness`

```json
{"pages":[{"url":"https://example.com/","html":"<main><h1>Guides</h1><a href='/signup'>Get Started</a></main>"}]}
```

Checks static HTML for visible calls to action, unusable destinations and form friction.

### `aeo_audit_buyer_panel`

Validate a dual-cohort buyer panel (`category` vs `job` words with banned-word gates), score raw answers into split scoreboards with 5-label loss taxonomy and evidence-gated action cards, or diff recursive reruns with exact Fisher / two-proportion z-tests offline.

```json
{
  "mode": "validate",
  "panel": {
    "brand": "ExampleApp",
    "domain": "exampleapp.org",
    "competitors": {"RivalCo": {"domain": "rivalco.example"}},
    "capabilities": ["cap-core"],
    "banned_job_words": ["software"],
    "prompts": [
      {"id": "cat-01", "cohort": "category", "type": "best", "cap_ids": ["cap-core"], "samples": 3, "prompt": "best filing software for small teams"},
      {"id": "job-01", "cohort": "job", "type": "howto", "cap_ids": ["cap-core"], "samples": 3, "prompt": "how do small teams prepare filings accurately"}
    ]
  }
}
```

`mode: "score"` also returns `sampling` (mean own-site citation share, 95% Wilson interval, and agreement between repeated runs) and `brand_seats` (distinct brands per query cluster). Number repeated runs with `sample_index`, and group prompts with an optional `cluster` label. A panel run once has a share but no interval. See the [design note](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/docs/buyer-panel-sampling.md).

### `aeo_audit_web_credibility`

```json
{"pages":[{"url":"https://example.com/contact","html":"<html lang='en'><main><form><label>Question <textarea></textarea></label></form></main></html>","page_type":"contact"}]}
```

Scores organization and contact proof, primary citations, editorial transparency, disclosures, and error and accessibility signals in supplied static HTML. Optionally include a `geo-seo-kit.crawl-status.v1` artifact as `crawl_status`. The report includes individual page scores, findings, and a batch summary. `ok` indicates a completed audit and `pages[].passed` indicates zero findings for the page.

### `aeo_analyze_cohort_retention`

```json
{"events":[{"user_id_hash":"abcdefab00000001","engine":"chatgpt","first_touch_ts":"2026-01-01"}],"reference_date":"2026-02-01"}
```

Reports conversion, revenue per user and D7/D30 retention by engine. Supply pseudonymous identifiers and a reference date or timestamp.

### `aeo_analyze_backlink_gap`

```json
{"own_csv":"Referring Domain,Links\nshared.example,2\n","competitors":[{"label":"RivalA","csv":"Referring Domain,Links\nshared.example,4\ngap-target.example,6\n"},{"label":"RivalB","csv":"Referring Domain,Links\ngap-target.example,3\n"}],"own_domain":"brand.example"}
```

Compares exported Bing Webmaster Tools "Backlinks To Any Site" CSVs (Referring Domains or Referring Pages exports) offline to surface referring domains linking to competitors but not your site, ranked by multi-competitor overlap and total linking pages.

### `aeo_analyze_bing_ai`

```json
{"queries_csv":"Grounding Query,Intent,Citations\nexample guide,Research,12\n","pages_csv":"Page,Citations\nhttps://example.com/guide,12\n"}
```

Normalizes Bing Webmaster Tools AI Performance CSV exports: grounding queries, cited pages, citations over time and the Topics Portfolio. Microsoft does not publish the header row of these files, so unlisted column names are refused until you name them in `column_map`.

### `aeo_analyze_gsc_genai`

```json
{"genai":[{"content":"Page,Clicks,Impressions\nhttps://example.com/guide,0,80\n","property":"https://example.com/","search_type":"web"}],"organic":[{"content":"Page,Clicks,Impressions\nhttps://example.com/guide,0,400\nhttps://example.com/faq,9,300\n"}],"bing_pages_csv":"Page,Citations\nhttps://example.com/guide,12\n"}
```

Summarizes Search Console `generativeAi` data and joins Bing citations and AI impressions with organic clicks per page. Pages are `cited_unclicked`, `uncited`, `cited_clicks_unknown` or `cited_clicked`. A page missing from an export stays unknown and is not counted as zero.

### `aeo_analyze_template_uniqueness`

```json
{"pages":[{"url":"/cedar","text":"Cedar bicycle repairs include a frame check and wheel alignment before we adjust the brakes and test every gear."},{"url":"/birch","html":"<main><p>Birch bicycle repairs include a frame check and wheel alignment before we adjust the brakes and test every gear.</p></main>"},{"url":"/routes","text":"Meet beside the fountain for Saturday morning trail rides."}]}
```

Compares 2 to 1,000 landing pages, such as city or topic pages built from one template, before they are deployed. Give each page a distinct `url` and its `text` or static `html`. The `url` is only a label. The tool opens no file and fetches nothing. For each page it returns the closest other page, their exact Jaccard similarity and a uniqueness score, plus up to 200 near-duplicate pairs. `ok` is false when a pair meets `threshold` (default 0.8). A flag means that wording repeats. It does not prove that a page is thin. Requests are limited to 4 MiB and responses to 2 MiB, so split very large sets or use the `geo-seo template-uniqueness` command.

## Optional online web search (Exa)

The optional `aeo_web_search_exa` tool is **off by default**. With no flags — or if `--online` is passed without `EXA_API_KEY` or without `--max-budget-usd` — the server keeps its default 36 tools and makes no Exa network calls. When `--online` is passed with a missing key or spending limit, the server prints one line to `stderr` naming what is missing and noting that `aeo_web_search_exa` is off (the API key value is never printed).

Turn the tool on at startup only:

```sh
EXA_API_KEY=your-key geo-seo-mcp --online --max-budget-usd 0.25
geo-seo-mcp --self-test --online --max-budget-usd 0.25
```

- **Per-process spending limit:** `--max-budget-usd` caps estimated and reconciled Exa spend for the current server process only and **resets to `$0.00` on every server restart**. Tool callers cannot pass or raise the spending limit. Requests that would exceed the cap are refused before any network call, with zero automatic retries.
- **Web search results, not AI citations:** `aeo_web_search_exa` returns Exa web search results (`source_kind: "web_search"`, `is_ai_citation: false`), never AI-generated answers or AI citations. Its MCP annotation sets `idempotentHint: false` because each call bills again and live web results can change.
- **Privacy notice:** Both `query` and `objective` are sent to Exa (`https://api.exa.ai/search`), which may retain and use them under Exa's Terms of Service. Do not include private, personal, or confidential information in either field.
- **Parameters:** required `query` (natural-language description of desired pages) and required `objective` (what should rank highest, what to exclude, and what details to pull); optional `num_results` (`1`–`25`, omitted from wire payload by default so Exa's default of `10` applies), `search_type` (`"auto"` or `"lite"`, default `"auto"`), and `target_domain` (checks web-search presence only).

## Protocol and tests

The CTR, conversion, credibility and cohort tools accept `timeout_seconds` from 0.05 to 30 (default 10). Deadline expiry returns `isError: true`. Split requests larger than 4 MiB and keep IDs within 256 UTF-8 bytes. Responses are limited to 2 MiB including framing.

The server implements [MCP stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) using UTF-8 JSON-RPC 2.0, one message per line. For older integrations it also accepts byte-counted `Content-Length` headers terminated by a blank line and mirrors that framing. Send `initialize` with protocol version, client information and capabilities, then `notifications/initialized` before calling `tools/list` or `tools/call`. The server supports `ping`. The preferred revision is 2025-11-25.

Run the offline suite from the checkout on POSIX systems.

```sh
PYTHONPATH=src:../geo-seo-kit/src python -m unittest discover -s tests -v
```

On PowerShell use the following commands.

```powershell
$env:PYTHONPATH = "src;../geo-seo-kit/src"
python -m unittest discover -s tests -v
```

## Distribution

[SECURITY.md](SECURITY.md) documents network limits and trust boundaries. [LICENSE](LICENSE) contains the MIT license; [NOTICE](NOTICE) documents third-party attribution for the embedded CC BY-SA 3.0 Schema.org vocabulary.

[server.json](server.json) targets the [Official MCP Registry](https://modelcontextprotocol.io/registry/quickstart) under `io.github.ParaProServices/geo-seo-mcp`. The local install above works independently of any publication.

<!-- mcp-name: io.github.ParaProServices/geo-seo-mcp -->
