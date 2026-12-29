---
name: aeo-recursive-buyer-panel
description: "Use to run a recursive buyer-panel AEO audit: dual category vs. job-word prompts with banned-word gates, multi-engine collection, 5-label loss taxonomy, competitor reverse-engineering, evidence-gated action cards, and exact/z-test rerun diffs."
---

# Audit recursive buyer-panel visibility

## When to use

Use for a baseline AI recommendation audit, a competitive reverse-engineering sprint, or a scheduled rerun after shipping pages or third-party updates. Works across ChatGPT, Claude, Gemini, Perplexity, Copilot, and Google AI Mode without paid SaaS dashboards.

## Inputs

Freeze a dual-cohort prompt panel in `panel.json` containing `brand`, `domain`, `competitors`, `not_confused_with`, `capabilities`, `banned_job_words`, and `prompts` split across `category`, `job`, and `branded` cohorts. Collect raw multi-engine answers verbatim into `answers.json` (with `samples >= 3` on commercial prompts, each run numbered by `sample_index`) and record shipped URLs in `shipped.json`. Optionally give prompts a `cluster` label to group them into query clusters; otherwise the cohort is the cluster.

## CLI

Use a local checkout or build that includes `geo-seo buyer-panel`.

```sh
geo-seo buyer-panel validate --panel panel.json --out panel-validation.json
geo-seo buyer-panel paste-pack --panel panel.json --claude-model claude-opus-5-6 --out paste-pack.md
geo-seo buyer-panel score --panel panel.json --answers answers.json --json-out results-current.json --md-out report-current.md
geo-seo buyer-panel diff --baseline results-baseline.json --current results-current.json --shipped shipped.json --out diff-current.json
```

Keep prompt IDs and text byte-identical across reruns and pass `--prior-panel` on every panel update to catch accidental drift.

## MCP

Initialize `geo-seo-mcp` over stdio and confirm `aeo_audit_buyer_panel` in `tools/list`. Submit this params object with `tools/call`. Use the same `panel.json` and `answers.json` fixtures for CLI and MCP comparisons.

```json
{"name":"aeo_audit_buyer_panel","arguments":{"mode":"validate","panel":{"brand":"ExampleApp","domain":"exampleapp.org","competitors":{"RivalCo":"rivalco.example"},"capabilities":["cap-core"],"banned_job_words":["software"],"prompts":[{"id":"cat-01","cohort":"category","type":"best","cap_ids":["cap-core"],"samples":3,"prompt":"best compliance filing software for small teams"},{"id":"job-01","cohort":"job","type":"howto","cap_ids":["cap-core"],"samples":3,"prompt":"how do small teams prepare compliance filings accurately"}]}}}
```

Check `isError` separately from the report. Run `mode: "score"` for split scoreboards and action cards, and `mode: "diff"` for longitudinal comparisons.

## Workflow

1. Build and validate the dual-cohort panel with `geo-seo buyer-panel validate` so discovery prompts never name the brand and `job` prompts never leak category or vendor vocabulary.
2. Render the consumer-app paste pack and isolated clean-folder probe commands with `geo-seo buyer-panel paste-pack`, collecting raw answers in temporary chats or empty directories (`--setting-sources ""` and `--strict-mcp-config`) with at least three samples on high-intent commercial prompts.
3. Score the raw answers with `geo-seo buyer-panel score`, keeping Mention rate (`brand_mentioned / valid_observed`) strictly separate from Direct Citation rate (`brand_cited / valid_observed`), inspecting the `category` vs. `job` words gap, the 5-label loss taxonomy (`wrong_facts`, `open_ground`, `cited_not_picked`, `named_not_picked`, `not_in_running`), untracked competitors, and independent third-party domains. Read `sampling` for the mean citation share with its 95% interval and the agreement between repeated runs, and `brand_seats` for the distinct brands in each query cluster. Never simulate observations or claim knowledge of proprietary model weights; mark inaccessible cited pages `unverified`.
4. Prioritize fixes strictly from evidence-gated `action_cards`, matching each loss label to its remedy (source fact correction, positioning rewrite on already-cited pages, direct buyer-question answer pages, sourced comparison pages, or third-party outreach drafts). Before you deploy several answer pages built from one template, such as city or topic pages, run `geo-seo template-uniqueness --pages pages.json` or the MCP tool `aeo_analyze_template_uniqueness`, and read every flagged page. A flag shows repeated wording; it does not prove that a page is thin.
5. Rerun the identical frozen panel 2 to 4 weeks after shipping and run `geo-seo buyer-panel diff` with `shipped.json`, claiming movement only when series checks pass and exact Fisher or two-proportion z-tests clear the noise floor.

## Verification

- [ ] Zero validation errors on `panel.json`, zero banned words in the `job` cohort, and frozen IDs unchanged from prior runs.
- [ ] Every collection error, quota wall, or login screen excluded from valid denominators rather than scored as a miss, and every inaccessible cited URL marked `unverified`.
- [ ] Reported Mention rate and Direct Citation rate with explicit `numerator / denominator` counts and zero simulated answers or model-weight claims.
- [ ] Citation shares reported with their interval, or with the `ci_status` reason when there is none, and repeated runs never presented as extra prompts.
- [ ] Every factual claim on edited pages and comparison tables verified against live primary sources and current pricing.
- [ ] Movement reported at the exact level supported by the data (`retrieval`, `mention`, `recommendation`, or `first_place`).

Methodology acknowledges MIT-licensed openaeo (`https://github.com/wespreadjam/openaeo`) for the dual category/job-word cohort split, 5-label loss taxonomy, and evidence-gated action card discipline, and MIT-licensed `https://github.com/PolarRank/agent` for strict mention-vs-citation denominators and no-simulation capture discipline.

## Failure modes

- Single-sample web-grounded runs flip top recommendations frequently; treat single-run deltas as directional noise until replicated. A `single_run` share has no interval; report it as one observation.
- Adding runs steadies each prompt's share but does not narrow the group interval; add prompts for that. Distinct brand seats grow with the number of answers, so compare only clusters of similar size.
- Switching engines, locales, or consumer apps vs. APIs breaks series compatibility; start a fresh baseline instead of pooling.
- An automated CLI probe running under an account whose email matches the brand domain can still introduce subtle search bias; confirm headline findings in unaffiliated consumer Temporary Chats.

## Guardrails

Verify all facts against primary sources and live product pages. Never send outreach emails or directory submissions automatically and never submit public forms without explicit human approval. Keep private account identifiers out of committed answer fixtures.

## Output

Return the validated panel summary, split scoreboards (`by_cohort`, `by_engine`, `by_type`, `by_capability`, `by_grounding`), 5-label loss counts, `sampling` intervals and run agreement, `brand_seats` per query cluster, untracked competitors, evidence-gated `action_cards`, and longitudinal diff verdicts tied to `shipped.json`.
