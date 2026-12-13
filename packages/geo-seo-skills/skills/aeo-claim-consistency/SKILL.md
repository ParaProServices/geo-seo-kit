---
name: aeo-claim-consistency
description: "Use when launch status, capabilities, legal identity or publisher facts may disagree across HTML, machine-readable files and third-party directories."
---

# Reconcile public claims

## When to use

Run before a release or rebrand, after a capability change, or when two public surfaces disagree about the same entity.

## Inputs

Obtain a dated, approved fact set for each entity. Include public name, stable identifier, operator, jurisdiction, allowed capabilities, exclusions and explicit launch state. Inventory each authorized surface and capture time. Use only sanitized public facts in tools.

## CLI

1. Prepare `brand_profile.json` with `operator.name` and `brands` keyed by verified domain. Set `id`, `canonical_name` and `launch_status` explicitly. The sample ID is `atlas`. Replace it with the selected profile ID.
2. Save each surface separately under the following local input names. Add every other verified variant as another positional argument. Inspect per-source findings and errors.

```sh
aeo-kit claims --help
aeo-kit claims --config brand_profile.json --brand atlas page.html llms.txt entity.jsonld directory.txt --json-out claims.json
```

3. Exit 1 means findings. Exit 2 signals an input or execution problem. Preserve successful rows and rerun failed inputs.

## MCP

1. On `parapro-aeo-mcp` use `tools/list` to inspect `aeo_check_brand_claims`. Supply its own fact object. Map only verified states. An ambiguous preview state needs human review.
2. Use `tools/call` once per surface with plain text, HTML or a parsed JSON-LD object as `content`. Replace this synthetic example with approved values.

```json
{"name":"aeo_check_brand_claims","arguments":{"content":"Sample Atlas is a government agency.","facts":{"canonical_name":"Sample Atlas","launch_status":"live","forbidden_mischaracterizations":["government agency"]}}}
```

3. Inspect `findings` for launch and phrase matches. Verify operator links, ownership and omitted facts independently.

## Workflow

1. Build a truth table with one row per entity, locale, fact and effective date. Verify each row directly with the authoritative record. Never infer a live launch from a default, directory entry or working page.
2. Capture visible HTML and metadata, every published `/llms*.txt` variant, each JSON-LD node and each authorized directory listing. Discover real paths from the site inventory. The wildcard describes a family of files. Track missing surfaces separately.
3. Map nodes and listings by verified identifier, domain and operator. Keep the publisher separate from its product and from similarly named entities. Preserve exact text, negation, future tense and scope when comparing claims.
4. Classify each observation as supported, contradicted, omitted, stale or unresolved. Distinguish a missing statement from a denial. Flag unsupported availability, inflated scope and misleading affiliations first.
5. Draft one consistent correction for owned surfaces. Queue third-party discrepancies for review with evidence. Recheck each capture after public changes and retain open directory items until observed corrected.

## Verification

- [ ] Matched each entity to its primary evidence and release decision.
- [ ] Every conflict has a surface, timestamp, short public excerpt, fact reference and owner.
- [ ] Rechecked exceptions, negated statements and both locales where present.

## Failure modes

- Missing launch approval or conflicting primary records block a proposed live claim. Record both records and ask the owner to resolve it.
- For inaccessible listings or incomplete snapshots, mark coverage unknown. Never resolve a conflict by majority vote.

## Guardrails

Never send emails and never submit forms. Keep pre-launch details private. No invented endorsements or unverified professional status. Use only the matter's own jurisdiction's primary sources (for example, Oklahoma evidence only for Oklahoma matters). Refer disputed legal descriptions to qualified counsel.

## Output

Return a fact-by-surface matrix plus proposed replacement text, change owner, verification source, unresolved dependencies and retest date for each discrepancy.
