# GEO / SEO / AEO Operational Playbooks

Concise, offline-first playbooks grounded strictly in `geo-seo-kit` CLI commands, `geo-seo-site-verify`, and the 36 read-only `geo-seo-mcp` tools (`uvx geo-seo-kit-mcp`, registry ID `io.github.ParaProServices/geo-seo-mcp`). No external API keys or paid SaaS platforms are required for any playbook or offline command (the optional `geo-seo exa-search` CLI command is off unless invoked with `EXA_API_KEY` and `--max-budget-usd`).

## Playbook Index

| Playbook | Focus | Primary CLI / MCP Tools |
| --- | --- | --- |
| [Executive Brief & Weekly Routine](executive-brief-and-weekly-routine.md) | 5-step Executive Brief (`01 Names`–`05 Proof Delta`), no-simulation capture template, 5-role weekly AEO routine & Grok Bot / multi-platform setup | `geo-seo buyer-panel`, `geo-seo sov`, `geo-seo lint`, `aeo_audit_buyer_panel`, `aeo_lint_html`, `aeo_check_brand_claims`, `aeo_prioritize_findings` |
| [Recursive Buyer-Panel Loop](recursive-buyer-panel-loop.md) | Dual category/job-word prompts, clean-room collection, 5-label loss taxonomy & z-test/Fisher rerun diffs | `geo-seo buyer-panel`, `aeo_audit_buyer_panel` |
| [Technical Foundation](technical-foundation.md) | SSR extractability, AI crawler access, Schema.org `@id` graph integrity, HTML <-> Markdown parity, QRG Section 9.4 freshness, internal link graph | `geo-seo-site-verify verify-setup`, `geo-seo-site-verify crawl`, `geo-seo lint`, `geo-seo schema-audit`, `geo-seo md-parity`, `geo-seo freshness-integrity`, `geo-seo link-graph`, `geo-seo bot-logs`, `geo-seo ci-gate`, `aeo_lint_html`, `aeo_audit_schema`, `aeo_check_md_parity`, `aeo_audit_freshness_integrity`, `aeo_analyze_link_graph`, `aeo_analyze_bot_logs` |
| [Citation Gap & Outreach](citation-gap-and-outreach.md) | Multi-run brand consensus, API vs consumer-app divergence, fan-out funnels, cited-claim tracing, dead AI-cited URLs, cross-directory entity profiles | `geo-seo brand-audit`, `geo-seo fanout`, `geo-seo claim-trace`, `geo-seo dead-cited-urls`, `geo-seo profiles`, `geo-seo join-gsc`, `geo-seo prioritize`, `aeo_score_brand_audit`, `aeo_diff_brand_audits`, `aeo_compare_surfaces`, `aeo_analyze_fanout`, `aeo_trace_wrong_claims`, `aeo_audit_dead_cited_urls`, `aeo_audit_entity_profiles`, `aeo_prioritize_findings` |
| [GSC `generativeAi` Loop](gsc-generative-ai-loop.md) | Weekly non-brand linear curve, GSC `scope=generativeAi` scoreboard (`AI_DATA_START = 2026-05-18`), position-leak protection, 4-track + `tracks_ai` reporting, core-update click-delta triage | `geo-seo gsc`, `geo-seo scoreboard`, `geo-seo gsc-delta`, `geo-seo join-gsc`, `aeo_mine_gsc_queries`, `aeo_classify_gsc_delta`, `aeo_compute_seo_scoreboard`, `aeo_join_gsc_ai` |
| [AI Search Analytics](ai-search-analytics.md) | Bing AI Performance exports, Search Console generative AI data, cited-versus-clicked pages, and what the vendors do not document | `geo-seo bing-ai`, `geo-seo gsc-genai`, `geo-seo report`, `aeo_analyze_bing_ai`, `aeo_analyze_gsc_genai` |
| [Post-Publish Watch](post-publish-watch.md) | Post-release HTML tag/JSON-LD verification, 3-day GSC lag handling (`waiting_for_data`), confirmed-zero rollback triggers, independent `generativeAi` alerts | `geo-seo watch`, `aeo_evaluate_publish_watch`, `aeo_lint_html`, `aeo_check_source_freshness`, `geo-seo ci-gate` |

## Quick MCP Setup

Install or run the 36-tool read-only MCP server without global side effects:

```sh
uvx geo-seo-kit-mcp --self-test
# Expected: OK 36 tools
```

Or generate client configs in preview mode first with `geo-seo-setup`:

```sh
geo-seo-setup generate --platform all --project-dir . --dry-run
```

## Copy-Paste Master Audit Prompt (Claude / Codex / Gemini / Grok / Kimi)

Paste the prompt below into any MCP-connected client (Claude Code, Codex, Gemini, Grok CLI, Cursor, Antigravity, or Kimi Code) alongside your approved public URLs, saved HTML captures, server logs, or GSC CSV/JSON exports:

```text
You are running a read-only, evidence-first SEO / AEO / GEO audit using the `geo_seo` MCP server (36 read-only `aeo_*` tools) and/or local `geo-seo` CLI outputs.

Hard rules:
1. Start offline on the files, exports, and HTML snapshots I provide. Only use `aeo_lint_url` or `aeo_check_source_freshness` on public HTTPS URLs I explicitly approve.
2. Never infer missing metrics, never treat missing or lagging GSC data as zero, and mark unavailable evidence as `unknown`.
3. Never mix Google Search Console `overall` (`web`) rows with `generativeAi` rows; reject any `generativeAi` payload containing a `position` field.
4. Keep outreach read-only: draft recommendations locally, never send email or submit forms.
5. For any jurisdiction-specific legal or public-records sources, stay strictly within that jurisdiction's primary law (for example, the Oklahoma Open Records Act, 51 O.S. § 24A.1 et seq., for Oklahoma public records).

Execute in order and return a prioritized action ledger:
1. Technical & Extractability: run `aeo_lint_html`, `aeo_audit_schema`, `aeo_check_md_parity` (if `.md` mirrors exist), `aeo_audit_freshness_integrity`, `aeo_analyze_link_graph`, and `aeo_analyze_bot_logs`.
2. Entity & AI Visibility: run `aeo_check_brand_claims`, `aeo_score_brand_audit`, `aeo_trace_wrong_claims`, `aeo_audit_dead_cited_urls`, `aeo_audit_entity_profiles`, and (if traces/app captures exist) `aeo_analyze_fanout` and `aeo_compare_surfaces`.
3. Search Demand & `generativeAi` Loop: run `aeo_mine_gsc_queries`, `aeo_join_gsc_ai`, `aeo_classify_gsc_delta` (both `overall` and `generativeAi` when exported), and `aeo_compute_seo_scoreboard`.
4. Post-Publish Guard: run `aeo_evaluate_publish_watch` on recently modified URLs (respecting `gsc_lag_days=3`).
5. Prioritization: pass all findings into `aeo_prioritize_findings` and return the Top 10 fixes with exact evidence, file/URL targets, and verification commands.
```
