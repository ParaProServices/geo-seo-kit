---
name: aeo-md-parity
description: "Check HTML and Markdown parity for saved page variants, including heading drift, content negotiation and cache behavior."
---

# Compare HTML and Markdown responses

## When to use

Use when a Markdown mirror omits an answer, changes headings or serves the wrong variant from cache.

## Inputs

Pair the public HTML and Markdown for one URL, locale and revision. Save each response’s headers as a JSON object. Remove identifiers and cookies.

## CLI

Omit the header flags if you only have the bodies. Keep both file flags for offline mode.

```sh
geo-seo md-parity --url https://example.org/guide --html-file guide.html --md-file guide.md --html-headers-json html-headers.json --md-headers-json md-headers.json --json-out parity.json
```

## MCP

Check `aeo_check_md_parity` in `geo-seo-mcp` via `tools/list`. For `tools/call`, pass response text directly. Use `partial` for incomplete header captures.

```json
{"name":"aeo_check_md_parity","arguments":{"html":"<main><h1>Guide</h1><p>Open the map.</p></main>","markdown":"# Guide\n\nOpen the map.","canonical_url":"https://example.org/guide","header_mode":"partial"}}
```

## Workflow

1. Confirm both responses refer to the same public page and capture time.
2. Compare headings and `word_drift_pct`. Locate the first omitted answer or changed qualifier.
3. Check the captured content types, `Vary: Accept` and alternate `Link` targets against the serving design.
4. Review token estimates separately from substantive changes. A matching length can hide a changed claim.
5. Retest the pair after correcting the source template or cache rule.

## Verification

- [ ] Quote the affected heading with the corresponding text from both variants.
- [ ] Mark cache and cookie bypass behavior unknown without matching response evidence.

## Failure modes

Different revisions or locales invalidate the comparison. Recapture a matched pair before attributing a discrepancy to conversion.

## Guardrails

Use approved primary sources for disputed text. Never send session cookies or private pages. Never submit changes to the CDN.

## Output

Return the URL, capture IDs, missing or divergent passages, header evidence, severity and a concrete retest.
