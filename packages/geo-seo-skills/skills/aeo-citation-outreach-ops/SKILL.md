---
name: aeo-citation-outreach-ops
description: "Use to plan ethical citation outreach, review unsent drafts and measure weekly Share-of-Voice from a fixed panel of captured answers."
---

# Plan citation outreach and measure visibility

## When to use

Use for editorial resource suggestions or weekly monitoring. Apply the launch gate in step 1 before using either interface. Keep outreach gated independently of measurement.

## Inputs

Collect public launch approval, verified public resources, relevant editorial policies, a fixed prompt panel, engine IDs, locales and sanitized observations. Use organization and page IDs only. Keep a working copy of the local ledger and the prior week's report.

## CLI

1. Use `brand_profile.json` with configured brands and engines. In a fresh local workspace initialize `state.json` once with a JSON array of prompts containing `id`, `brand`, `locale`, `category`, `prompt_text` and a positive integer `priority`. For ongoing weeks use the existing working copy.

```sh
geo-seo tracker --help
geo-seo tracker --config brand_profile.json --state state.json init --prompts prompts.json
```

2. Prepare `runs.json` as an array of observed runs with `run_date_utc` (YYYY-MM-DD), `engine`, `prompt_id`, `cited_urls` and booleans `brand_mentioned` and `brand_recommended`. Leave derived flags to the tracker. Record once, then generate fresh reports.

```sh
geo-seo tracker --config brand_profile.json --state state.json record-run runs.json
geo-seo tracker --config brand_profile.json --state state.json report --json-out tracker.json
geo-seo sov --config brand_profile.json --state state.json --csv-out weekly.csv
```

3. Cross-check placement evidence against the ledger. If placement history is incomplete, mark the placement metric unknown.

## MCP

1. Use `tools/list` on `geo-seo-mcp`. For eligible drafts run `tools/call` with `aeo_check_brand_claims`. Replace the synthetic values with approved facts and sanitized draft text.

```json
{"name":"aeo_check_brand_claims","arguments":{"content":"Sample Atlas publishes a public guide.","facts":{"canonical_name":"Sample Atlas","launch_status":"live"}}}
```

2. Inspect findings and manually confirm the proposed resource supports the description. The server has no outreach or weekly reporting tool. Use the local ledger and step 8 for aggregation. Do not dispatch anything.

## Workflow

1. **Gate launch.** Verify that the resource is officially public, stable and accurately described. Unknown or pre-launch status blocks targeting and drafting. Continue only aggregate measurement of public observations with no private launch details.
2. **Freeze the panel.** Assign each prompt a stable ID, locale, brand and intent. Keep engines and sampling policy constant and log gaps.
3. **Review citations.** From authorized captures, extract cited pages. Open each public source directly, inspect real `<a href>` HTML and `rel` attributes (`nofollow`, `sponsored`, `ugc`) before claiming a link or citation gap, and confirm publisher, topic, date, audience and actual claim support. Mark inaccessible pages `unverified`.
4. **Qualify pages.** Retain only genuine editorial fits where the resource fills a documented gap. Explicitly separate paid directories, sponsored placements and commercial listings from editorial resources. Check policies and prior opt-outs. Remove duplicate, paid, reciprocal and self-controlled targets.
5. **Prioritize.** Rank by reader benefit, evidence quality and frequency of the gap. Record a public page reference, published editorial contact route only (never scraped or private personal data), and rationale without contact details in the shared ledger.
6. **Draft locally.** Write concise unsent pitches (`<= 90` words) for human-only send. State affiliation and identify one precise gap. Explain the verified resource, its limits and its value to readers. Leave inclusion and wording entirely to the editor.
7. **Review and hold.** Check every draft claim against evidence and screen for pressure or misleading endorsements. Label it unsent. Record a placement only after independently verifying the public page and date.
8. **Measure weekly.** Group observed answers by brand, engine and UTC week starting Monday. Count one observation per prompt and engine per week. For each of mention, recommendation, direct citation and citation of a verified live third-party placement, divide qualifying observations by observed answers and multiply by 100. Report current minus prior rate in percentage points. Show coverage against planned runs and N/A for missing denominators.

## Verification

- [ ] Confirmed release and policy gates before targeting. No personal data entered the ledger.
- [ ] Verified actual `<a href>` HTML and `rel` attributes on cited public pages, separated paid listings from editorial resources, and marked inaccessible targets `unverified`.
- [ ] Every draft discloses affiliation, stays `<= 90` words, uses published editorial routes only for human-only send, and has a public evidence reference. No transmission occurred.
- [ ] Recomputed counts from captures. Two mentions in eight observed answers equal 25%. One in eight the prior week gives a change of +12.5 percentage points.

Methodology notes: real HTML `<a href>`/`rel` gap verification, editorial-vs-paid separation, and `<= 90` word human-only draft pitches acknowledge MIT-licensed `https://github.com/PolarRank/agent`.

## Failure modes

- With only aggregate counts or no tools, apply step 8 manually. Label supplied totals unverified. Never invent individual runs. Mark missing counts unknown and dependent rates or changes N/A. If the planned panel size is unknown, leave coverage unknown.
- If the tool returns empty rows despite observed runs or its counts differ, flag the report as invalid. Recompute from original observations and show the discrepancy.
- Hold drafts when permission, identity or evidence is uncertain. On panel drift separate cohorts. Never count an unavailable engine as a negative answer.

## Guardrails

**DRAFTS ONLY.** Never send emails, never submit forms and never automate follow-ups. Zero paid link placements, link exchanges, astroturfing, fake reviews or impersonation. No pre-launch outreach or private contact lists. Use only the matter's own jurisdiction's primary sources (for example, Oklahoma sources only for Oklahoma matters). Escalate legal claims for qualified review.

## Output

Deliver a launch decision, ranked public-page opportunities, local unsent drafts only where eligible, and a weekly Share-of-Voice table with numerator, denominator, rate, prior rate, change, missing runs and panel version. Avoid causal claims about placements.
