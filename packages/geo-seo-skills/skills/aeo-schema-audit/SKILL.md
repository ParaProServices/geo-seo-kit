---
name: aeo-schema-audit
description: "Audit a JSON-LD graph in saved HTML or raw structured data for invalid syntax, missing fields, broken identifiers and noindex references."
---

# Trace structured data to visible evidence

## When to use

Use when a template emits conflicting entities or a public graph points at an excluded page.

## Inputs

Collect server HTML or the raw JSON-LD, the canonical URL, observed robots directives and a verified list of excluded URLs.

## CLI

Choose the command matching your capture. The second example assumes the draft URL is known to be excluded.

```sh
geo-seo schema-audit --html-file guide.html --trust-advisories --json-out schema.json
geo-seo schema-audit --jsonld-file graph.json --noindex-url https://example.org/draft --json-out graph-report.json
```

## MCP

Find `aeo_audit_schema` with `tools/list` on `geo-seo-mcp`. Use `tools/call` with `html` for embedded blocks or `jsonld` for a graph.

```json
{
  "name": "aeo_audit_schema",
  "arguments": {
    "jsonld": {
      "@context": "https://schema.org",
      "@type": "WebPage",
      "@id": "https://example.org/guide#page",
      "url": "https://example.org/guide",
      "name": "Guide"
    }
  }
}
```

## Workflow

1. Inventory the script blocks and repair syntax errors before interpreting graph coverage.
2. Map each `@id` definition to its references and inspect duplicates, dangling references and cycles.
3. Compare required and recommended fields with the visible entity and supporting records.
4. Check flagged URL references against the captured indexing policy. Keep optional trust advisories separate.
5. Propose the smallest template change and rerun on fresh HTML from the same route.

## Verification

- [ ] Identify the block, entity and field for each finding.
- [ ] Check that the proposed graph still describes what visitors can see.

## Failure modes

A raw graph cannot establish HTTP headers or page visibility. Record these as unknown when the corresponding evidence is absent.

## Guardrails

Use primary sources for entity facts. Never send private markup to external validators. Never submit fabricated ratings, dates or credentials.

## Output

Return a list of affected IDs, finding codes, supporting evidence, suggested corrections and unresolved indexing questions.
