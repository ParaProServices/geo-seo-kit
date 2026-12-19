---
name: setup-dns-dmarc-bimi-trust
description: "Audit SPF, DKIM, DMARC and BIMI without changing DNS, then prepare an operator-gated rollout and rollback plan."
---

# Email trust review

**HARD STOP** — Never mutate live DNS MX/A/TXT records or any other DNS data without explicit operator confirmation of the exact zone, record set, before and after values, TTL and rollback. This audit is read-only. The operator performs approved changes. Never send email, submit external web forms, expose reporting addresses or request a private signing key.

## Observe

1. Confirm the sending domain and authorized senders from the operator's inventory. Distinguish the web host, visible From domain, envelope domain and signing domain. When they differ, check each relevant DNS owner independently. Never infer a parent policy from a missing host record.
2. Run `geo-seo-site-verify verify-setup <https-url>` (install via `pip install geo-seo-site-verify`, legacy alias `aeo-site-verify`) using the exact HTTPS hostname, and inspect the `dns` section and `findings`. Record time, resolver and redacted summaries. Retry unknown results later with an approved resolver. Compare authoritative and recursive answers before proposing changes. If provider labels or defaults differ, consult current provider docs and inspect the actual zone suffix and TTL units.
3. For [SPF](https://www.rfc-editor.org/rfc/rfc7208.html), concatenate TXT strings per record. Flag multiple SPF policies, permissive all mechanisms and missing approved senders. Trace includes and redirects against the RFC lookup limits before proposing a single reconciled policy. Preserve unrelated TXT records.
4. For [DKIM](https://www.rfc-editor.org/rfc/rfc6376.html), use authorized provider selectors or the `s=` and `d=` values of existing redacted signed headers. Inspect `<selector>._domainkey.<signing-domain>`, following the documented provider delegation. Confirm a nonempty public key and aligned passing signatures in existing evidence. Without a selector or signature evidence, report the gap. The verifier does not perform DKIM validation.
5. Review [DMARC](https://www.rfc-editor.org/rfc/rfc9989.html) at `_dmarc.<domain>`. Distinguish monitoring (`p=none`) from quarantine and reject. Check subdomain policy, alignment and organizational fallback separately. If `rua` is absent, flag missing aggregate visibility. Confirm authorized handling and external destination authorization under [aggregate reporting](https://www.rfc-editor.org/rfc/rfc9990.html).
6. Follow the [BIMI guide](https://bimigroup.org/implementation-guide/). Check `default._bimi.<domain>` or the documented selector. Record bare `_bimi.<domain>` separately. Verify enforcement prerequisites, logo format, HTTPS availability and provider certificate requirements before recommending publication. TXT presence alone cannot confirm logo display.

## Stage with the operator

Preserve the original record sets and TTLs privately. Prepare a per-stage diff, verification evidence, owner, observation window and rollback trigger. Require fresh confirmation before each live change, including rollback.

1. Reconcile SPF and validate DKIM for all legitimate streams. Retain working selectors during rotation.
2. Establish approved reporting and review representative traffic. Keep existing enforcement intact unless the operator separately approves a change.
3. Once legitimate flows align, stage quarantine, observe delivery and review forwarding effects. Consider reject only after validating DKIM and remaining exceptions. Pause on unexplained failures.
4. Stage BIMI once provider prerequisites hold. After each operator action, wait for cache expiry, reread DNS, repeat the audit and compare actual records. On regression present the saved restoration plan and stop.
