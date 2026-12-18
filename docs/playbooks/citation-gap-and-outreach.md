# Playbook 2: Citation Gap, Claim Tracing & Read-Only Outreach Prep

Measure how answer engines describe your brand across unbranded and branded prompts, isolate the exact third-party or first-party URLs seeding wrong claims, fix broken cited pages, and prepare evidence-backed correction drafts locally.

## 1. Score Multi-Run Brand Consensus (Unbranded vs Branded)

Run stateless multi-run prompt captures and score mention, recommendation, first-pick, direct-link rates, cross-run consensus, and uncontested `open_questions`:

```sh
geo-seo brand-audit score answers.json --brand "Example" --host example.com --json-out brand-audit.json
```

Compare baseline vs post-fix runs to separate real lift from stochastic run-to-run noise (`VERIFIED_LIFT`, `REGRESSED`, `MIXED`, `NOISY`, `UNCHANGED`, `INSUFFICIENT_DATA`):

```sh
geo-seo brand-audit diff baseline-audit.json brand-audit.json --json-out diff.json
```

MCP equivalents (offline): `aeo_score_brand_audit`, `aeo_diff_brand_audits`, `aeo_check_brand_claims`, `aeo_audit_llm_accuracy`.

## 2. Compare Automated API vs Signed-In App Surfaces

API endpoints and signed-in consumer apps can diverge on search retrieval and citations. Compare matching prompts offline:

```sh
geo-seo brand-audit compare-surfaces api-snapshot.json app-snapshot.json --brand "Example" --json-out surfaces.json
```

MCP equivalent (offline): `aeo_compare_surfaces`.

## 3. Analyze Query Fan-Out & Pulled-vs-Cited Funnels

Inspect exported fan-out traces (ChatGPT SSE, OpenAI Responses `web_search_call`, Gemini Grounding `groundingMetadata`, Claude `web_search`, or normalized JSON) to classify brand buckets (`NOT_IN_FANOUT`, `IN_FANOUT_NOT_PULLED`, `PULLED_NOT_CITED`, `CITED`):

```sh
geo-seo fanout --input traces.json --brand "Example" --domain example.com --json-out fanout.json
```

MCP equivalent (offline): `aeo_analyze_fanout`.

## 4. Trace Wrong Claims Back to Cited Pages

Match observed factual drift (pricing, availability, forbidden mischaracterizations) against canonical `brand_facts` and trace each wrong claim to the exact `cited_pages` that seeded it:

```sh
geo-seo claim-trace answers.json --facts brand_facts.json --pages cited_pages.json --json-out claim-trace.json
```

MCP equivalent (offline): `aeo_trace_wrong_claims`.

## 5. Repair Dead or Blocked AI-Cited URLs

AI engines frequently cite legacy slugs, redirected paths, or blocked endpoints. Audit every cited URL on your domain against crawl status codes, `noindex`, `robots.txt`, and canonicals:

```sh
geo-seo dead-cited-urls --sources cited.json --crawl-pages crawl.json --domain example.com --json-out dead-cited.json
```

MCP equivalent (offline): `aeo_audit_dead_cited_urls`.

## 6. Audit External Directory & Entity Profiles

Check third-party profiles (GitHub, PyPI, LinkedIn, directories) for description drift, forbidden terms (with required-term span protection so `"not a law firm"` does not trigger `"law firm"`), and namesake confusion:

```sh
geo-seo profiles --entity canonical_entity.json --profiles profiles.json --json-out profiles-audit.json
```

MCP equivalent (offline): `aeo_audit_entity_profiles`.

## 7. Prioritize Fixes & Draft Unsent Outreach

Merge site findings, orphan URLs, GSC×AI blindspots, and zero-mention prompts into one impact-ranked queue:

```sh
geo-seo prioritize --site-verify site.json --link-graph link-graph.json --gsc-join join-gsc.json --top 10 --json-out priorities.json
```

MCP equivalent (offline): `aeo_prioritize_findings` (and `aeo_attribute_ai_traffic` to reconcile AI referrals with bot hits and dark-traffic surveys). Keep all editorial correction drafts local until a human reviews and sends them manually.
