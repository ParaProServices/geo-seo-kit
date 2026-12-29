---
name: aeo-gsc-analytics
description: "Join GSC query exports to brand visibility, internal links and referral evidence, prioritize gaps and check local mobile performance budgets."
---

# Prioritize search demand and visibility gaps

## When to use

Use to decide which pages merit investigation when search demand, answer mentions and referral traffic disagree.

## Inputs

Use sanitized query rows, a scored brand audit, crawl pages with links, aggregate referrals, a bot report and a mobile Lighthouse capture. Align the date window and property. Run only analyses with the required inputs.

## CLI

Join the original query export to the scored report. The performance check below assumes a homepage and prints JSON to stdout.

```sh
geo-seo gsc mine queries.csv --min-impressions 10 --json-out questions.json
geo-seo join-gsc --gsc queries.csv --brand-audit brand.json --min-impressions 10 --json-out gaps.json
geo-seo link-graph crawl.json --root-url https://example.org/ --json-out links.json
geo-seo prioritize --gsc-join gaps.json --link-graph links.json --brand-audit brand.json --top 3 --json-out actions.json
geo-seo attribution --referrals referrals.csv --bot-logs bots.json --brand-audit brand.json --json-out funnel.json
geo-seo cwv mobile.json --template home
```

## MCP

Check `tools/list` on `geo-seo-mcp`. Each `tools/call` takes rows or values. Map `prompt_consensus` to `ai_prompts`, `orphans` to `orphan_urls`, bot `bots` to `bot_counts` and brand `engine_summary` to `citation_rates`. Use the CLI for `cwv`.

```json
{"name":"aeo_mine_gsc_queries","arguments":{"rows":[{"query":"How do I plan a walking tour?","clicks":2,"impressions":120}]}}
```

```json
{"name":"aeo_join_gsc_ai","arguments":{"gsc_rows":[{"query":"How do I plan a walking tour?","clicks":2,"impressions":120}],"ai_prompts":[{"prompt":"How do I plan a walking tour?","mention_rate_pct":0,"runs":3}]}}
```

```json
{"name":"aeo_analyze_link_graph","arguments":{"pages":[{"url":"https://example.org/","links":[]},{"url":"https://example.org/guide","links":[]}],"root_url":"https://example.org/"}}
```

```json
{"name":"aeo_prioritize_findings","arguments":{"orphan_urls":["https://example.org/guide"],"top_n":3}}
```

```json
{"name":"aeo_attribute_ai_traffic","arguments":{"referrals":[{"engine":"perplexity","visits":12,"leads":2}]}}
```

## Workflow

1. Mine question queries and inspect the join’s prompt matches. Separate weak matches from observed zero mentions.
2. Confirm suspected orphans against crawl scope and inbound links before suggesting a link source.
3. Review `top_actions` against demand and severity. Record the evidence for each chosen page.
4. Compare bot hits, mentions and referred visits by engine. The aggregates cannot establish individual journeys.
5. Run the appropriate template budget. If INP is absent, supply a same-page mobile timespan via `--interaction`.

## Verification

- [ ] Match each action to the original query or crawl record and review the impression floor.
- [ ] Keep lab results separate from field percentiles and flag missing INP as blocked.

## Failure modes

A page-only export cannot support a query join. Report missing dimensions and avoid treating missing referrals as zero demand.

## Guardrails

Use authorized exports as primary sources. Never send personal queries or session IDs. Never submit sitemap, tracking or account changes.

## Output

Return a ranked page queue, supporting queries and links, referral context, performance blockers and one measurable retest per action.
