---
name: aeo-bot-logs
description: "Analyze AI crawler logs offline for blocked requests, suspected user-agent spoofing and sitemap coverage gaps."
---

# Investigate crawler access from saved logs

## When to use

Use after a traffic change or access policy rollout to check which public routes returned blocks to identified crawlers.

## Inputs

Use a sanitized Combined access log or JSONL export with a defined UTC window. Keep the public path, status and user agent. Supply a local sitemap if available.

## CLI

Omit `--sitemap` if no matching inventory exists. `--fail-on-block` returns 1 on a silent block alert.

```sh
geo-seo bot-logs access.log --sitemap sitemap.xml --fail-on-block --json-out bots.json
```

## MCP

Inspect `aeo_analyze_bot_logs` via `tools/list` on `geo-seo-mcp`. Supply up to 5,000 sanitized lines per `tools/call`. This synthetic line uses a documentation address.

```json
{"name":"aeo_analyze_bot_logs","arguments":{"lines":["192.0.2.1 - - [14/Dec/2026:10:00:00 +0000] \"GET /guide HTTP/1.1\" 403 100 \"-\" \"PerplexityBot/1.0\""]}}
```

## Workflow

1. Reconcile `parsed_lines` against `total_lines` before using rates.
2. Group hits by bot and inspect `silent_block_alerts` for 401, 403, 429 or 451 responses.
3. Separate user-agent matches from verified identities. Use approved local range data only when the original network evidence is available.
4. Compare top paths with the sitemap. A missing hit only describes this observation window.
5. Check a suspected block against the intended policy and compare equivalent windows after an approved fix.

## Verification

- [ ] Report counts and denominators by bot, including unmatched lines.
- [ ] Distinguish expected exclusions from unintended blocks on public routes.

## Failure modes

An empty export, parser mismatch or redacted address limits coverage. Keep identity unverified after address replacement.

## Guardrails

Use the operator’s primary sources for access policy. Never send raw logs, identifiers or cookies. Never submit firewall changes or bypass restrictions.

## Output

Return the time window, coverage, blocked hits by bot, example public paths and a retest for each suspected policy error.
