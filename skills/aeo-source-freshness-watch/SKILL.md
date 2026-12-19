---
name: aeo-source-freshness-watch
description: "Use to compare primary sources (such as official agency, standards or regulatory publications) with prior snapshots, verify substantive changes and prepare one coordinated update across affected public surfaces."
---

# Monitor primary-source changes

## When to use

Use during a scheduled evidence review, after a primary-source notice or when published guidance may be stale. A changed header is a reason to investigate.

## Inputs

Use an approved inventory of issuing publishers or agencies, official public document URLs, jurisdictions, affected claims and downstream locations. Keep the last verified snapshot, original content, retrieval time, final URL, representation, ETag, Last-Modified and SHA-256 when available. Preserve the tool and normalization version.

## CLI

1. Prepare `sources.json` as an array of objects with unique `id`, direct HTTPS `url`, `title` and `scope`. For HTML use `main` with a verified `marker` inside the main element. For PDFs use `pdf`. Copy the last approved ledger to `candidate.json` in an isolated run directory. Leave it absent for a first baseline.
2. Inspect a read-only comparison. This CLI expects a direct 200 response for live collection. A 304 from a separate conditional check requires independent review.

LIVE: sends one HTTPS GET per source; `--check` only skips saving.

```sh
geo-seo freshness --help
geo-seo freshness --sources sources.json --ledger candidate.json --check
```

3. To capture a candidate, rerun without `--check` against the working copy only. Review the new response again before approval. For local replay use a separate ledger with saved fixtures named by ID, such as `guide.html` for ID `guide`.

```sh
geo-seo freshness --sources sources.json --offline-dir snapshots --ledger replay.json
```

Keep offline and live ledgers separate. Inspect all source states and the diff, including additions, removals, reconfiguration and header changes.

## MCP

1. Use `tools/list` on `geo-seo-mcp` to verify `aeo_check_source_freshness`. Send `tools/call` with that name and an `arguments` object containing `url` set to one approved public HTTPS source. Save the returned `snapshot` as a candidate.
2. On subsequent calls add `prior` containing the verified MCP snapshot for that URL, including `sha256`. Inspect `changed`, `content_changed`, `headers_changed`, `diff`, `snapshot.normalization`, `snapshot.etag` and `snapshot.last_modified`. A first observation has no comparison. Do not interchange CLI and MCP fingerprints.

## Workflow

1. Confirm agency ownership, document identity and applicable jurisdiction. Verify effective dates in the document itself. Separate proposals, future changes and currently operative text.
2. Compare like representations using the same digest algorithm and normalization. On first observation record a baseline only. On a valid 304 retain the matching stored body and record the check. On 200 compare ETag, Last-Modified and SHA-256 independently. Missing validators stay unknown.
3. Review changed text against the last verified copy, even if headers are unchanged. Separate navigation, formatting and rotating timestamps from new requirements, amounts, deadlines or exceptions. Confirm substance against the primary document and cite the changed passage.
4. Trace confirmed deltas to visible EN/ES copy, citations, JSON-LD, machine-readable summaries, feeds and other affected surfaces. Stage all owned edits and the proposed new baseline together in one reviewable change set. List external dependencies separately.
5. Require reviewer sign-off, passing claim and extractability checks, and a rollback snapshot. Keep the update atomic. If any required edit or check fails, withhold the whole change set. After an authorized release, verify every public surface before promoting the new baseline. On partial publication request rollback of the entire release.

## Verification

- [ ] Preserved old and candidate fingerprints, retrieval evidence and the substantive diff.
- [ ] Confirmed jurisdiction, effective date and reviewer for each affected claim.
- [ ] All translations, summaries and visible facts agree. Documented a rollback and a post-release check.

## Failure modes

- On a moved URL, denial, transient outage, empty response or unreadable document, preserve the old snapshot and mark unknown. Reconfirm the official replacement before following it.
- If only headers or boilerplate changed, log the observation without changing editorial dates. If digest methods differ, rebaseline from the same approved copy before comparing.

## Guardrails

Never fake a `dateModified` bump. Change it only when the published content actually receives a substantive edit. Keep checks and source timestamps separate. Never send emails and never submit forms. Use only the matter's own jurisdiction's primary sources (for example, Oklahoma agency records only for Oklahoma matters). Escalate disputed interpretation to qualified counsel.

## Output

Provide a source ledger with previous and candidate evidence, change class, verified passage, affected claims, owner, review status and next check. Attach an atomic change plan or a documented no-change decision.
