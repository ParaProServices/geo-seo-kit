# geo-seo-kit

**Open-source SEO, AEO, GEO & LLM Visibility Toolkit** — zero-runtime-dependency Python CLIs, an SSRF-hardened read-only MCP server, 11 portable Agent Skills, a universal multi-client installer, and an optional weekly LangGraph digest runner.

Built by [ParaProServices, LLC](https://github.com/ParaProServices). Every package runs offline-first with Python's standard library, no required API keys, and strict SSRF/read-only safety bounds for live HTTPS checks.

## What Is Included

| Package | Path | Console Commands | Coverage |
|---|---|---|---|
| **Core CLI** | `packages/geo-seo-kit` | `geo-seo` (`aeo-kit` alias), `geo-seo-lint`, `geo-seo-claims`, `geo-seo-tracker`, `geo-seo-freshness`, `geo-seo-cwv` | **Technical SEO** (titles, meta descriptions, OG/Twitter cards, canonicals, robots, hreflang, Schema.org JSON-LD, Core Web Vitals mobile lab budgets), **AEO** (non-JS SSR words, BLUF answer capsules), **GEO** (brand claim consistency, primary-source drift, multi-engine Share of Voice), **LLM accuracy** (deterministic hallucination checks) |
| **MCP Server** | `packages/geo-seo-mcp` | `geo-seo-mcp` (`parapro-aeo-mcp` alias) | 5 read-only stdio MCP tools (`aeo_lint_html`, `aeo_lint_url`, `aeo_check_brand_claims`, `aeo_audit_llm_accuracy`, `aeo_check_source_freshness`) with IP-pinned TLS, RFC 9309 robots.txt checks across 10 AI/search crawlers (OpenAI, Claude, Perplexity, Google, Bing, xAI/Grok, Twitterbot), and RFC 3986 canonical normalization |
| **Site Setup Verifier & Skills** | `packages/geo-seo-site-verify` | `geo-seo-site-verify` (`aeo-site-verify` alias) | Live public diagnostics: SSR/Suspense streaming, `robots.txt`, XML `sitemap.xml` `<lastmod>`, broken internal links (`4xx`/`5xx`), `--check-orphans` sitemap orphan detection, `/llms.txt` & `/llms-full.txt`, RFC 8288 `Link` headers, `--check-markdown` (`Accept: text/markdown` + `Vary: Accept`), IndexNow root key, DNS SPF/DMARC/BIMI + 5 bundled `setup-*` Agent Skills |
| **Universal Client Installer** | `packages/geo-seo-setup` | `geo-seo-setup` (`aeo-setup` alias) | Safe dry-run-first MCP config merger, skill installer, and offline `doctor` for **Claude Code, Codex, Antigravity, Grok CLI, and Cursor** |
| **Core Agent Skills** | `packages/geo-seo-skills` | `install.py`, `validate_skills.py` | 6 portable `SKILL.md` playbooks for audit suites, extractability, claim consistency, LLM hallucination audits, source freshness, and citation outreach operations |
| **Weekly Cron Runner** | `packages/geo-seo-cron` | `geo-seo-cron-collect`, `geo-seo-cron-run` (`aeo-cron-*` aliases) | Read-only weekly audit digest generator (pure-Python fallback + optional `langgraph` extra) |

> **Looking for the Oklahoma / Legal Research MCPs?** Those live in the companion repository [ParaProServices/open-legal-mcp](https://github.com/ParaProServices/open-legal-mcp).

## Quickstart

Install any package directly from a checkout (Python 3.12+ recommended; zero runtime dependencies):

```bash
python -m pip install --no-deps ./packages/geo-seo-kit
python -m pip install --no-deps ./packages/geo-seo-mcp
python -m pip install --no-deps ./packages/geo-seo-site-verify
python -m pip install --no-deps ./packages/geo-seo-setup

geo-seo --version
geo-seo-mcp --self-test
geo-seo-site-verify verify-setup https://example.com/ --check-markdown
```

Or run the offline self-contained demo:

```bash
geo-seo examples demo && cd demo
geo-seo lint --html-file offline/guide.html --url https://atlas.invalid/guide --config brand_profile.json --fail-on-error
geo-seo claims --config brand_profile.json --brand atlas offline/guide.html
geo-seo accuracy --rules accuracy_rules.json --input answers.json --fail-on-error
geo-seo freshness --sources sources.json --offline-dir offline --check
```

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
- **No hidden tracking:** Zero telemetry, zero external API keys required.

## License

MIT License (see `LICENSE`). `packages/geo-seo-kit` is dual-licensed `MIT AND CC-BY-SA-3.0` due to bundled schema/attribution notices (see `packages/geo-seo-kit/NOTICE`).
