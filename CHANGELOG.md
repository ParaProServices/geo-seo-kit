# Changelog

All notable changes to `geo-seo-kit` and its companion packages are documented here.

## [1.4.0] - 2026-12-29

### Highlights
- **Monorepo release alignment:** Bumped all 8 distributions (`geo-seo-kit`, `geo-seo-kit-mcp`, `geo-seo-cron`, `geo-seo-setup`, `geo-seo-site-verify`, `geo-seo-skills`, `geo-seo-studio`, `geo-seo-pre-commit-hooks`), all 6 host plugin manifests, and `packages/geo-seo-mcp/server.json` to `1.4.0`.
- **MCP & CLI surface:** 36 default read-only stdio MCP tools (34 offline + 2 opt-in network), plus opt-in `aeo_web_search_exa` (37 tools when enabled with `--online` and `--max-budget-usd`), 44 CLI commands, and 19 CI-validated Agent Skills.

### Added
- **Shared AI/search crawler registry & AI-use preferences (`#32`, `#72`):**
  - Unified dated crawler metadata (`vendor`, `purposes`, `may_ignore_robots`, `sources`, `checked`) in `parapro_aeo/crawlers.py` across kit lint, Next.js scaffold, bounded HTTPS checks, MCP, and `geo-seo-site-verify` (with CI drift enforcement via `scripts/sync_shared_modules.py --check`).
  - Added per-path and per-use (`search`, `ai_use`, `training`) AI-preference summaries combining `Content-Signal`, RFC 9651 `Content-Usage` (`draft-ietf-aipref-vocab-09` and `draft-ietf-aipref-attach-05`), and the shared `__usage_ai-training` group in both kit lint (`V12.ai_preference`) and `geo-seo-site-verify`.
- **Template near-duplicate detection (`#61`, `#63`, `#70`):**
  - Added standalone offline `geo-seo template-uniqueness` MinHash + exact Jaccard detector CLI command and matching `aeo_analyze_template_uniqueness` read-only MCP tool.
- **Recursive buyer-panel variance & brand seats (`#61`, `#68`):**
  - Added repeated-run citation shares with confidence intervals and brand-seat breakdowns to `buyer-panel` (`aeo_audit_buyer_panel`) and updated the `aeo-recursive-buyer-panel` Agent Skill.
- **Offline Bing AI Performance & GSC generative AI exports (`#59`, `#69`):**
  - Added `geo-seo bing-ai` (`aeo_analyze_bing_ai`) and `geo-seo gsc-genai` (`aeo_analyze_gsc_genai`) offline analyzers with cited-versus-clicked joins.
- **Offline render-audit & pricing parity (`#60`, `#62`, `#65`):**
  - Added `geo-seo render-audit` (`aeo_audit_render`) for hidden-answer and 5-surface pricing parity checks, plus nightly cold-install smoke CI.
- **Packaged `geo-seo-skills` distribution (`#10`, `#64`):**
  - Packaged `geo-seo-skills` with `geo-seo-skills-install` (12-client scoped preview & rollback-safe removal), `geo-seo-skills-validate`, 6 offline audit playbooks (19 total Agent Skills), and live offline CLI/MCP example validation.
- **Site-verify diagnostics & llms.txt / IndexNow validation (`#21`, `#32`, `#66`):**
  - Added live `site-verify` CLI/MCP checks, Markdown/JSON reports, `llms.txt` / `llms-full.txt` structural validation, and IndexNow `keyLocation` + dry-run diagnostics.
- **Four analysis enhancements & expanded CI matrix (`#32`, `#71`):**
  - Added per-source freshness change reasons (`status_changed`, `fetch_failed`), unreachable link-graph clustering and hub suggestions (excluding `noindex` targets), common-prompt week-over-week SoV deltas, and 3+ language reciprocal `hreflang` parity checks.
  - Expanded GitHub Actions CI matrix across Ubuntu and Windows on Python 3.11, 3.12, and 3.13.
- **Cron runner hardening (`#4`, `#67`):**
  - Hardened `geo-seo-cron` lock recovery, digest templates, and dual pure-Python / LangGraph CI matrix testing.

## [1.3.0] - 2026-12-25

- Offline Bing Webmaster Tools competitor backlink-gap CSV analyzer (`backlink-gap` / `aeo_analyze_backlink_gap`), opt-in budget-guarded Exa web search (`exa-search` / `aeo_web_search_exa`), and multi-platform plugin manifests.
