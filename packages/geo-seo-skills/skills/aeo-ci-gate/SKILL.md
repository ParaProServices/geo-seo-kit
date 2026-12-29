---
name: aeo-ci-gate
description: "Evaluate a CI audit gate against a saved baseline and prepare Next.js SEO templates for local review."
---

# Check a release and preview Next.js templates

## When to use

Use before a release to evaluate a local audit report or prepare a proposed change to robots, sitemap and metadata templates.

## Inputs

Use current and baseline audit JSON from comparable runs, agreed severity limits, a public origin, approved routes and an empty output location.

## CLI

The commands are independent. Omit `--baseline` for a first run. Confirm the example training policy with the site owner before using generated files.

```sh
geo-seo ci-gate current.json --baseline previous.json --require-complete --max-high 0 --json-out gate.json
geo-seo nextjs-scaffold --site-name Atlas --site-url https://example.org --description "Public walking guides" --route /guide --ai-train no --out-dir preview --json-out scaffold.json
```

## MCP

`ci-gate` and `nextjs-scaffold` are CLI operations. For a separate read-only check of captured HTML, confirm `aeo_lint_html` via `tools/list` on `geo-seo-mcp` and use `tools/call`. This check cannot decide the gate or write templates.

```json
{"name":"aeo_lint_html","arguments":{"html":"<main><h1>Walking guides</h1><p>Choose a route.</p></main>"}}
```

## Workflow

1. Compare report scope, coverage and input versions before applying a baseline.
2. Inspect `passed`, `failure_reasons` and `new_regressions`. Exit 1 signals a failed gate. Investigate input errors separately.
3. If templates are in scope, generate them in a fresh directory and diff against the app.
4. Review `app/robots.ts`, `app/sitemap.ts` and generated metadata against public routes. Supply dates only for evidenced changes.
5. After an approved local change, audit fresh output and rerun the gate with the same limits.

## Verification

- [ ] Check for explicit `audit_complete: false` or `crawl_truncated: true`. Missing coverage fields leave completeness unknown.
- [ ] Keep the baseline intact and identify the owner of every blocking finding.

## Failure modes

If the output directory conflicts with existing files, use a fresh location. An incompatible baseline or invalid report leaves the decision unresolved.

## Guardrails

Use primary sources for route ownership and dates. Never send build artifacts externally. Never submit a deployment or overwrite the app during review.

## Output

Return the gate decision, failure reasons, regression evidence, proposed file changes and the retest command.
