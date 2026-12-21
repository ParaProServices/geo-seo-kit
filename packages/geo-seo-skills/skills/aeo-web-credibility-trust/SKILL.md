---
name: aeo-web-credibility-trust
description: "Use for a web credibility and trust review of contact proof, primary citations, editorial policies, pricing disclosures, dark-pattern signals and accessibility in captured public pages."
---

# Audit web credibility and trust

## When to use

Use for a public-site baseline, a release retest, or a review of legal, financial, health, or other pages where inaccurate guidance can cause harm. Include the templates people use to verify a claim, contact the publisher, or make a purchase.

## Inputs

Freeze authorized server HTML as `pages.json` with `url`, `html` and optional `page_type` per page. Tag research, article, legal, methodology and pricing pages explicitly when the path does not describe the page. Save a crawl-status artifact if you have observed responses. Record capture times, locales, approved facts, source documents and their effective dates, and dated answer captures if available.

## CLI

Use a local checkout or build that includes `geo-seo credibility`.

```sh
geo-seo credibility --input pages.json --crawl-status-json crawl-status.json --out credibility.json
geo-seo freshness-integrity --html-file page.html --url https://example.org/guide --sitemap sitemap.xml --reference-date 2026-01-15 --json-out freshness.json
geo-seo claim-trace answers.json --facts facts.json --pages cited-pages.json --json-out claim-trace.json
geo-seo cro-audit --input pricing.html --page-type pricing --out conversion.json
geo-seo schema-audit --html-file page.html --trust-advisories --json-out schema.json
geo-seo brand-audit score brand-answers.json --brand-facts facts.json --json-out brand-current.json
geo-seo brand-audit diff brand-baseline.json brand-current.json --json-out brand-diff.json
```

Omit the crawl-status option when observations are unavailable. Use `geo-seo brand-audit` to score approved multi-run captures and compare the result with a baseline collected using the same prompts, locales and methods.

## MCP

Initialize `geo-seo-mcp` over stdio and confirm `aeo_audit_web_credibility` in `tools/list`. Submit this params object with `tools/call`. Use the same captured HTML for CLI and MCP comparisons.

```json
{"name":"aeo_audit_web_credibility","arguments":{"pages":[{"url":"https://example.org/contact","page_type":"contact","html":"<html lang=\"en\"><body><nav><a href=\"/about\">About</a></nav><main><form><label>Question <textarea name=\"question\"></textarea></label><button>Send</button></form></main><footer></footer></body></html>"}]}}
```

Check `isError` separately from the report. Use `aeo_audit_freshness_integrity`, `aeo_trace_wrong_claims`, `aeo_audit_conversion_readiness`, `aeo_audit_schema`, and `aeo_score_brand_audit` with their own tool schemas. Use the Schema Audit CLI for optional trust field recommendations.

## Workflow

1. Run the credibility audit. Review publisher identity, contact, citations, policy and review signals before scoring the rendered experience. Apply Stanford's ten guidelines to the user journey and Fogg's Prominence–Interpretation Theory to check whether users notice the signal and interpret it as intended. Keep the privacy-first contact form when it provides a working path.
2. Verify candidate citations against primary sources and the applicable jurisdiction. Apply The Trust Project's indicators to check editorial practices, type of work, original references and feedback. Use Schema Audit to compare visible content with JSON-LD and Google E-E-A-T and YMYL guidance to prioritize demonstrable expertise, accountability and accuracy.
3. Run Freshness Integrity for Google QRG §9.4 and compare review claims with the actual source text and editorial records. Use Claim Trace to locate supporting or contradicted claims in saved citations. Use Brand Audit results to measure repeated errors and compare equivalent captures after remediation.
4. Run Conversion Readiness on pricing and conversion pages. Apply NN/g's upfront disclosure guidance, Stanford Legal Design Lab's user-centered disclosure techniques and Baymard's checkout research to check price, renewal, refunds and cancellation near the decision. Compare accept and decline in the rendered interaction and verify scarcity and countdowns against actual inventory and deadlines. Review relevant FTC guidance on manipulative interfaces.
5. Inspect broken destinations and test representative pages with a keyboard and assistive technology against WCAG 2.2. Rerun the same offline batches after fixes. Record manual checks for focus, landmark navigation, control names, readable contrast, and pricing or consent flows.

## Verification

- [ ] Retained evidence and fixed dates for a repeatable run.
- [ ] Confirmed each priority claim against the original source and recorded the actual review date.
- [ ] Verified that users can find policies and complete contact or cancellation without unnecessary disclosure.
- [ ] Recorded rendered and assistive-technology observations alongside the static findings.

Framework references include Stanford Web Credibility (`https://credibility.stanford.edu/guidelines/index.html`), Fogg (`https://credibility.stanford.edu/pdf/PITheory.pdf`), Stanford Legal Design Lab (`https://www.legaltechdesign.com/disclosure-design/`), NN/g (`https://www.nngroup.com/articles/trustworthy-design/`), Google Search Central (`https://developers.google.com/search/docs/fundamentals/creating-helpful-content`) and the Search Quality Evaluator Guidelines (§9.4), The Trust Project (`https://thetrustproject.org/trust-indicators/`), WCAG 2.2 (`https://www.w3.org/TR/WCAG22/`), Baymard (`https://baymard.com/blog/reduce-cart-abandonment`) and the FTC report `Bringing Dark Patterns to Light` (`https://www.ftc.gov/reports/bringing-dark-patterns-light`).

## Failure modes

- Mark link health unknown when the crawl artifact is absent or the destination was never crawled. Investigate transient 4xx or 5xx responses before replacing a citation.
- For client-rendered overlays, hidden content or controls, record static evidence and reproduce the actual interaction with a browser. Domain suffixes and structured metadata are candidates for verification.
- Escalate stale or disputed high-impact claims for qualified review. Keep historical content clearly dated and track verified substantive updates separately.

## Guardrails

Use approved captures and primary sources. Never send messages or outreach and never submit forms. Keep private contact details out of audit fixtures. Treat the score as a deterministic screening result. Confirm accessibility, source authority and legal obligations through review of the actual experience and applicable guidance.

## Output

Return evidence IDs, scope, page and pillar scores, finding IDs, verified observations, owner roles and retest criteria. Identify gaps in crawl, rendering, source or answer coverage for each affected template.
