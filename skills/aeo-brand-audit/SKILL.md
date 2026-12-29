---
name: aeo-brand-audit
description: "Score brand visibility across repeated answer captures and compare mention, recommendation, direct link and factual drift against a baseline."
---

# Measure changes in brand visibility

## When to use

Use to compare repeat observations of the same prompts across releases. Use a separate fact review for a single disputed answer.

## Inputs

Freeze the brand, approved hostnames, prompt wording, engines and locales. Collect sanitized answers with prompt, engine, answer text and cited URLs. Retain the prior scored report.

## CLI

The first command prepares prompts locally. Collect actual answers separately before scoring. Skip the diff for a first baseline.

```sh
geo-seo brand-audit prompts --brand Atlas --problem "plan a walking tour" --runs 3 --json-out prompts.json
geo-seo brand-audit score answers.json --brand Atlas --host example.org --json-out brand.json
geo-seo brand-audit diff baseline.json brand.json --json-out drift.json
```

## MCP

Use `tools/list` on `geo-seo-mcp` to check both schemas. These `tools/call` examples illustrate scoring and comparison separately. For a real comparison, pass each score’s `prompt_consensus` array.

```json
{"name":"aeo_score_brand_audit","arguments":{"brand":"Atlas","brand_hosts":["example.org"],"answers":[{"prompt":"How do I plan a walking tour?","engine":"sample","answer":"Atlas publishes a route map.","cited_urls":["https://example.org/guide"]}]}}
```

```json
{"name":"aeo_diff_brand_audits","arguments":{"brand":"Atlas","baseline_prompts":[{"prompt":"How do I plan a walking tour?","engine":"sample","runs":3,"mention_hits":1,"mention_rate_pct":33.33}],"current_prompts":[{"prompt":"How do I plan a walking tour?","engine":"sample","runs":3,"mention_hits":2,"mention_rate_pct":66.67}]}}
```

## Workflow

1. Freeze a prompt set and label branded questions separately from discovery prompts.
2. Record independent observations by engine and prompt. Flag missing runs explicitly.
3. Check mentions, recommendations, first picks and direct links separately against the captures.
4. Compare only matched prompts and engines. Report denominators and flag small samples.
5. Trace suspected drift to exact wording and cited passages before recommending corrections.

## Verification

- [ ] Reconcile run counts and host matches with the original answers.
- [ ] Identify unmatched prompts and exclude them from claims of improvement.

## Failure modes

Changed prompts, locales or capture methods can explain apparent movement. Start a fresh baseline when comparisons are incompatible.

## Guardrails

Check factual disputes against primary sources. Never send confidential prompts or account data. Never submit simulated answers as observations.

## Output

Return per-engine rates, matched prompt deltas, supporting citations, uncertainty and a repeatable follow-up panel.
