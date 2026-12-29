# geo-seo-kit

[![M8ven Score](https://m8ven.ai/badge/mcp/paraproservices-geo-seo-kit-kpm6mx?v=52518a336d513d9f5d496d52b6b4a8d0)](https://m8ven.ai/mcp/paraproservices-geo-seo-kit-kpm6mx?s=readme) [![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-paraproservices-geo-seo-kit-d824a077/badge.svg)](https://www.tensorblock.co/mcp/servers/github-paraproservices-geo-seo-kit-d824a077)

**Open-source SEO, AEO, GEO & LLM Visibility Toolkit** — Python CLIs with zero third-party runtime dependencies, an SSRF-hardened read-only MCP server, 19 portable Agent Skills, a universal multi-client installer, and an optional weekly LangGraph digest runner.

**Live Docs & Toolkit Portal:** [https://geoseokit.ai.studio](https://geoseokit.ai.studio)

Built by [ParaProServices, LLC](https://github.com/ParaProServices). Every package runs offline-first with Python's standard library, no required API keys, and strict SSRF/read-only safety bounds for live HTTPS checks.

## What Is Included

| Package | Path | Console Commands | Coverage |
|---|---|---|---|
| **Core CLI** | `packages/geo-seo-kit` | `geo-seo` (`aeo-kit` alias), `geo-seo-lint`, `geo-seo-claims`, `geo-seo-tracker`, `geo-seo-freshness`, `geo-seo-cwv` | **Technical SEO** (titles, meta descriptions, OG/Twitter cards, canonicals, robots, hreflang, `schema-audit` Schema.org JSON-LD `@id` graph integrity + `Product`/`Offer`/`LocalBusiness`/`Event` + Google Dataset `creator.@type` & `noindex` leakage auditor, `freshness-integrity` QRG Section 9.4 `<lastmod>`/`dateModified` auditor, `gsc-delta` Compare Pages click-delta classifier with `--scope generativeAi` & `brandedClassification` support, `watch` 14-day post-publish regression guardrail with 3-day GSC lag awareness and `generativeAi` alerts, `scoreboard` 4-track non-brand + `generativeAi` weekly growth scoreboard, `semantic-audit` zero-dep BM25/TF-IDF + dual-model vector clustering, cannibalization, broken-cluster link gaps, H2/sentence-safe fan-out coverage, anaphora warnings & offline 2D PCA HTML scatter plot, `history` append-only longitudinal visibility ledger `record`/`trend`/`export`, CWV budgets, `link-graph` PageRank/click-depth/orphan analyzer, `dead-cited-urls` AI-cited URL health auditor, `ci-gate` regression gate with unblended `technical_seo_health` vs `ai_visibility_readiness`, `prioritize` impact-ranked Top-N action queue with `OWN/CLAIM/EARN/CORRECT` buckets), **AEO** (non-JS SSR words, BLUF capsules, `md-parity` HTML <-> `.md` parity / `Accept: text/markdown` / `Vary: Accept` / RFC 8288 `Link` / `x-markdown-tokens` / `Content-Signal` / cookie-bypass auditor, `bot-logs` AI crawler/silent-block analyzer with `--sitemap` coverage diff, `--ip-ranges-dir` offline CIDR verification, RFC 9421 `Signature-Agent` Web Bot Auth, and 500ms query fan-out session bundling, `gsc` conversational query miner, `join-gsc` GSC×AI blindspot join), **GEO** (`fanout` offline AI query fan-out & pulled-vs-cited funnel analyzer, `brand-audit` multi-run consensus/drift + `diff`/`trend`/`compare-surfaces`, `claim-trace`, `profiles`, `claims`, `freshness` with opt-in `--preset official-docs` + `--changelog-out` diffs, `sov`, `attribution` AI→Lead→Revenue funnel with self-reported reconciliation, `nextjs-scaffold`, `budget_guard`), **LLM accuracy**, plus workflow playbooks in `docs/playbooks/` and Claude/Codex plugin manifests (`.claude-plugin/marketplace.json`, `.codex-plugin/plugin.json`) |
| **MCP Server** | `packages/geo-seo-mcp` | `geo-seo-mcp` (`parapro-aeo-mcp` alias) | 36 read-only stdio MCP tools (`aeo_lint_html`, `aeo_lint_url`, `aeo_check_brand_claims`, `aeo_audit_llm_accuracy`, `aeo_check_source_freshness`, `aeo_score_brand_audit`, `aeo_diff_brand_audits`, `aeo_prioritize_findings`, `aeo_mine_gsc_queries`, `aeo_analyze_bot_logs`, `aeo_attribute_ai_traffic`, `aeo_analyze_link_graph`, `aeo_join_gsc_ai`, `aeo_check_md_parity`, `aeo_audit_schema`, `aeo_analyze_fanout`, `aeo_audit_freshness_integrity`, `aeo_classify_gsc_delta`, `aeo_trace_wrong_claims`, `aeo_compare_surfaces`, `aeo_audit_dead_cited_urls`, `aeo_audit_entity_profiles`, `aeo_evaluate_publish_watch`, `aeo_compute_seo_scoreboard`, `aeo_audit_semantic_clusters`, `aeo_summarize_visibility_history`, `aeo_audit_serp_ctr`, `aeo_audit_conversion_readiness`, `aeo_audit_buyer_panel`, `aeo_audit_web_credibility`, `aeo_analyze_cohort_retention`, `aeo_analyze_backlink_gap`, `aeo_audit_render`, `aeo_analyze_bing_ai`, `aeo_analyze_gsc_genai`, `aeo_analyze_template_uniqueness`) — 34 offline + 2 network with IP-pinned TLS and RFC 9309 robots.txt checks across 26 AI/search crawlers |
| **Site Setup Verifier & Skills** | `packages/geo-seo-site-verify` | `geo-seo-site-verify` (`aeo-site-verify` alias) | Live diagnostics verified on an offline 9-page, 16-issue zero-false-claim benchmark (`16/16` detected, `0` false claims): SSR/Suspense, `robots.txt` coverage honesty (`audit_complete`, `not_audited_robots_disallowed`), meta/`X-Robots-Tag` noindex, canonical mismatches, missing title/H1/viewport/`alt` (never flagging decorative `alt=""`), redirect-deduplicated duplicate titles/descriptions, multi-hop `redirect_chain`, broken internal/sitemap/hreflang links, `--check-orphans`, `--check-sitemap-urls`, `--allow-private` staging opt-in, `/llms.txt`, RFC 8288 `Link`, `--check-markdown`, IndexNow, DNS SPF/DMARC/BIMI + 5 bundled `setup-*` Agent Skills |
| **Universal Client Installer** | `packages/geo-seo-setup` | `geo-seo-setup` (`aeo-setup` alias) | Safe dry-run-first MCP config merger, skill installer, and offline `doctor` for **Claude Code, Codex, Antigravity, Grok CLI, and Cursor** |
| **Core Agent Skills** | `packages/geo-seo-skills` | `geo-seo-skills-install`, `geo-seo-skills-validate` (`install.py`, `validate_skills.py`) | 14 portable `SKILL.md` playbooks for audit suites, extractability, claim consistency, LLM hallucination audits, source freshness, citation outreach operations, web credibility and trust, recursive buyer-panel AEO audits, Markdown parity, schema audits, bot logs, brand audits, search analytics, and CI gates |
| **[Studio](packages/geo-seo-studio/README.md)** | `packages/geo-seo-studio` | `geo-seo-studio serve` | Optional loopback workspace for offline HTML lint, robots patch review and verified Git exports (Python 3.11+) |
| **Weekly Cron Runner** | `packages/geo-seo-cron` | `geo-seo-cron-collect`, `geo-seo-cron-run` (`aeo-cron-*` aliases) | Read-only weekly audit digest generator with fail-closed `--max-budget-usd` / `--dry-run` spend and approval guards (pure-Python fallback + optional `langgraph` extra) |

> **Looking for the Oklahoma / Legal Research MCPs?** Those live in the companion repository [ParaProServices/open-legal-mcp](https://github.com/ParaProServices/open-legal-mcp).

## Multi-Platform Plugin & Grok Bot Support

Install or connect `geo-seo-kit` across Claude Code, Codex CLI, Cursor, Grok Bot, Grok Build, and Gemini CLI with zero hosted server or required API keys:

- **Claude Code:** `/plugin install geo-seo-kit --marketplace ParaProServices/geo-seo-kit` (`.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`)
- **Grok Bot (`Type: Command`):** `Connect apps -> Add custom connector -> Type: Command -> uvx geo-seo-kit-mcp` (runs the stdio server directly; plugin/marketplace installs read `.cursor-plugin/plugin.json` + `mcp.json`)
- **Cursor:** Native plugin manifest at `.cursor-plugin/plugin.json` + root `mcp.json` + square logo (`assets/icon-512.png` / `assets/icon-512.svg`)
- **Grok Build / CLI:** Native plugin manifest at `.grok-plugin/plugin.json` (brand-scoped keywords ready for `xai-org/plugin-marketplace`) + root `mcp.json`
- **Codex CLI:** Native plugin manifest at `.codex-plugin/plugin.json` + `.codex-plugin/mcp.json` + CI-verified `./skills/` mirror
- **Gemini CLI:** Native extension manifest at `gemini-extension.json`

See [docs/playbooks/executive-brief-and-weekly-routine.md](docs/playbooks/executive-brief-and-weekly-routine.md) for the 5-step Executive Brief format and 5-role weekly AEO routine.

## Quickstart

Version 1.4.0 includes [Studio](packages/geo-seo-studio/README.md). Install it with `python -m pip install geo-seo-studio==1.4.0`, then run `geo-seo-studio serve`.

The toolkit includes robots and noindex checks, internal link findings, query-aware Next.js metadata, optional brand context, fact-level freshness evidence, removal guidance and Search Console comparison warnings. See the [CLI input guide](packages/geo-seo-kit/README.md#optional-checks-in-070) and [site verifier](packages/geo-seo-site-verify/README.md#indexing-and-removal-review-in-070).

The CLI includes `report`, `ctr-audit`, `cro-audit`, `buyer-panel`, `credibility`, `cohort`, `backlink-gap`, `render-audit`, [`template-uniqueness`](packages/geo-seo-kit/README.md#check-landing-pages-for-near-duplicates), `bing-ai`, `gsc-genai`, `decay`, `snippet-telemetry`, `pre-commit` and optional `exa-search` for a total of 44 CLI commands. Kit, MCP and Cron support Python 3.11+. Setup and Site Verify require Python 3.12+. The MCP server depends on `geo-seo-kit==1.4.0`.

Audit contact proof, primary citations, editorial policies, disclosures and accessibility in saved HTML with `geo-seo credibility` or `aeo_audit_buyer_panel`, `aeo_audit_web_credibility`. The [Web Credibility and Trust skill](skills/aeo-web-credibility-trust/SKILL.md) ties the report to freshness, claim, conversion, schema and brand evidence.

Install the local packages from the checkout with Python 3.12+.

```bash
python -m pip install ./packages/geo-seo-kit
python -m pip install ./packages/geo-seo-mcp
python -m pip install ./packages/geo-seo-site-verify
python -m pip install ./packages/geo-seo-setup

geo-seo --version
geo-seo-mcp --self-test
geo-seo-site-verify verify-setup https://example.com/ --check-markdown
```

Or run the offline self-contained demo:

```bash
geo-seo examples demo && cd demo
geo-seo lint --html-file offline/guide.html --url https://atlas.invalid/guide --config brand_profile.json --fail-on-error
geo-seo render-audit --html-file offline/guide.html --fail-on-error
geo-seo claims --config brand_profile.json --brand atlas offline/guide.html
geo-seo accuracy --rules accuracy_rules.json --input answers.json --fail-on-error
geo-seo freshness --sources sources.json --offline-dir offline --check
```

To compare prices in saved HTML, Markdown, `llms.txt` and Product or Offer JSON-LD, see the [render-audit input guide](packages/geo-seo-kit/README.md#check-server-rendered-answers-and-pricing).

## Registering the MCP Server in Your AI Client

Use `geo-seo-setup` (preview by default; add `--apply` to write):

```bash
geo-seo-setup generate --platform claude --project-dir . --command geo-seo-mcp --dry-run
geo-seo-setup generate --platform codex --project-dir . --command geo-seo-mcp --dry-run
geo-seo-setup generate --platform antigravity --project-dir . --command geo-seo-mcp --dry-run
geo-seo-setup generate --platform grok --project-dir . --command geo-seo-mcp --dry-run
geo-seo-setup generate --platform cursor --project-dir . --command geo-seo-mcp --dry-run
```

## Security & Design Principles

- **Read-only by construction:** No tool sends outreach emails, submits web forms, mutates DNS, or writes to external services.
- **SSRF hardened:** Online tools resolve DNS once per hop, reject private/loopback/link-local/CGNAT/reserved IPv4 & IPv6 ranges (including IPv4-mapped and NAT64), pin TLS connections to the verified IP with SNI verification, cap redirects and response sizes, and enforce wall-clock deadlines.
- **No hidden tracking:** Zero telemetry. All offline commands and all 36 default MCP tools require no API keys.
- **Optional Exa web search (`geo-seo exa-search`):** Off by default and never called unless you explicitly run `geo-seo exa-search` with `EXA_API_KEY` set in your environment and a `--max-budget-usd` spending limit (or `--dry-run` for a zero-network cost preview). Exa returns web search results (`source_kind: "search"`), **not** AI-generated answers — do not present `exa-search` or downstream `brand-audit` rows from it as AI citations. Submitting questions sends their text to Exa (`https://api.exa.ai/search`); Exa's Terms of Service permit Exa to retain and use submitted queries to provide and improve its services, so do not enter private, confidential, or client information.

## License

MIT License (see `LICENSE`). Both `packages/geo-seo-kit` and `packages/geo-seo-mcp` are dual-licensed `MIT AND CC-BY-SA-3.0` due to bundled Schema.org vocabulary and attribution notices (see `packages/geo-seo-kit/NOTICE` and `packages/geo-seo-mcp/NOTICE`).
