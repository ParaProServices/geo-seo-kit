---
name: setup-open-source-mcp-and-dataset-release
description: "Prepare a privacy-reviewed GitHub, PyPI, official MCP Registry, Zenodo and Hugging Face dataset release with per-target verification."
---

# Release review

Confirm the owner, intended visibility, version, source commit, licenses and requested destinations. Mark inapplicable channels explicitly. Never send email, submit external web forms or publish as part of a review. The operator controls each irreversible action. If the interface, schema or CLI changed, consult current official docs and installed help before proceeding. Keep a private checklist of target, approved artifact digest, version, status and public evidence.

## Stop before publication

- Inventory tracked files, reachable history, contributor metadata, archives, CI output, notebooks, examples, dataset rows and generated previews. Review for secrets, private email addresses, personal identifiers, case details, internal URLs and identifying combinations. Inspect unpacked distributions and nested archives. Use synthetic examples. Never publish raw scanner output.
- Block release on unresolved findings, unclear redistribution rights or missing consent. Have the operator revoke exposed credentials and approve remediation. Rebuild from reviewed inputs and rescan. Record only counts and dispositions.
- Test installation, imports, CLI help and relevant offline tests in clean environments. For a server, verify initialization, tool listing and a harmless fixture call in a compatible client. An importable handler alone is insufficient for server publication.

## Prepare and verify each channel

1. **[GitHub](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)** — Review repository visibility, ownership, license, reproducible setup, contribution guidance and disclosure process. Prepare a draft release tied to the reviewed commit and tag with notes, assets and hashes. Have the operator check visibility and release automation before publishing. Verify the public tag, archive contents and hashes.
2. **[PyPI](https://packaging.python.org/en/latest/tutorials/packaging-projects/)** — Check project name ownership, version availability, metadata, dependencies and supported Python versions. Build the wheel and source distribution from the same clean revision. For an MCP package, include the exact `mcp-name: <server-name>` marker in the published README description before building. Verify both distributions and use the approved publishing workflow. Verify the public version and file digests, then test a fresh install.
3. **[Official MCP Registry](https://modelcontextprotocol.io/registry/quickstart)** — Confirm namespace ownership. In clean staging, generate a candidate `server.json` with `mcp-publisher init` and validate against its current official schema. Review name, description, version and [package metadata](https://modelcontextprotocol.io/registry/package-types). For PyPI, align `registryType` (`pypi`), identifier, available package version and actual transport. Match the README ownership marker exactly. For remote-only servers use documented `remotes` and verify the endpoint is intended for public access. Never embed credentials. After operator publication verify the registry entry and client startup.
4. **[Zenodo](https://help.zenodo.org/docs/deposit/create-new-upload/)** — Check existing DOI and automated archive integration to avoid duplicate deposits. Confirm creators, version, license, access, related identifiers and hashes. Have the operator reserve a DOI if needed and recheck any files changed to include it. After publication resolve the DOI and compare the landing metadata and files.
5. **[Hugging Face](https://huggingface.co/docs/hub/datasets-cards)** — Prepare the dataset repository's `README.md` Dataset Card with validated YAML metadata, provenance, license, fields, splits, collection methods, limitations, intended use, privacy review and citation. Check every split and preview for disclosure. Confirm access settings before upload. Verify the rendered card, revision, row counts and a clean sample load.

Reconcile links and versions across destinations. Report pending approvals and failed checks explicitly. On a partial release, pause dependent steps and prepare a documented correction for the affected channel.
