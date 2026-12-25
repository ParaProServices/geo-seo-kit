# AEO/GEO Agent Skills Pack

Review how answer engines and generative search systems read, describe and cite a public resource. Start with the full audit for a prioritized fix ledger, or select a specialist for a single question.

| Skill | What it returns |
| --- | --- |
| [Audit suite](skills/aeo-audit-suite/SKILL.md) | Seven ordered checks, release holds and a P0–P2 fix ledger |
| [Extractability](skills/aeo-extractability-audit/SKILL.md) | Server-rendered answers, localized `language_pair` parity, structured data and crawler policy |
| [Claim consistency](skills/aeo-claim-consistency/SKILL.md) | A fact matrix across pages, machine-readable files and directories |
| [LLM accuracy](skills/aeo-llm-hallucination-audit/SKILL.md) | A replayable scorecard with claim-level citation review |
| [Source freshness](skills/aeo-source-freshness-watch/SKILL.md) | A primary-source evidence ledger and coordinated update plan |
| [Citation outreach](skills/aeo-citation-outreach-ops/SKILL.md) | Unsent editorial drafts and weekly Share-of-Voice by engine |
| [Web credibility and trust](skills/aeo-web-credibility-trust/SKILL.md) | Contact proof, citations, policies, disclosures and accessibility |
| [Recursive buyer panel](skills/aeo-recursive-buyer-panel/SKILL.md) | Dual category/job-word prompts, 5-label loss taxonomy, competitor reverse-engineering, action cards and rerun diffs |

## Install in one command

Use Python 3.9+ (replace `python` with `python3` on macOS/Linux if needed). From the unpacked release directory, point the [installer](install.py) at an existing project root outside this pack:

| Client | Command | Project directory |
| --- | --- | --- |
| Claude Code | `python install.py claude /path/to/your/project` | `.claude/skills/` |
| Grok CLI | `python install.py grok /path/to/your/project` | `.grok/skills/` |
| Codex | `python install.py codex /path/to/your/project` | `.agents/skills/` |
| Cursor | `python install.py cursor /path/to/your/project` | `.agents/skills/` |
| Antigravity | `python install.py antigravity /path/to/your/project` | `.agents/skills/` |
| Kimi Code | `python install.py kimi /path/to/your/project` | `.kimi-code/skills/` |

Codex, Cursor and Antigravity share `.agents/skills/` (which Grok CLI also scans as a compatibility directory). The [installer](install.py) checks the shipped files first, refuses directories that do not look like a project root unless `--force` is passed, accepts identical files, and stops before overwriting differing local edits unless `--upgrade` is passed (which writes a `SKILL.md.bak` backup first). Keep all eight sibling folders together so the suite can follow its links.

**Manual install fallback (no Python required):** copy all eight folders under `skills/` directly into `<project>/<Project directory>/` from the table above.

**Verify loading:** open a fresh session in your project and list skills (for example, check that `aeo-audit-suite`, `aeo-extractability-audit`, `aeo-claim-consistency`, `aeo-llm-hallucination-audit`, `aeo-source-freshness-watch`, `aeo-citation-outreach-ops` `aeo-web-credibility-trust` and `aeo-recursive-buyer-panel` appear in the client's skill list or slash-command menu).

## Install the companions

The skills install independently of the companion tools and target the local 1.2.0 interfaces of `geo-seo-kit` (CLI `geo-seo`, legacy alias `aeo-kit`) and `geo-seo-mcp` (stdio MCP server, legacy alias `parapro-aeo-mcp`). Do not install an unrelated package named `aeo-kit`.

```sh
# CLI companion (Python 3.11+; or use `uv tool install --python 3.11 geo-seo-kit==1.2.0`)
pip install geo-seo-kit==1.2.0
geo-seo --version
# Expected: geo-seo 1.2.0

# MCP companion (optional, Python 3.11+; PyPI distribution `geo-seo-kit-mcp`, installs `geo-seo-mcp`)
pip install geo-seo-kit-mcp==1.2.0
```

### Register `geo-seo-mcp` per client

Merge the snippet for your client into its configuration file, restart the client, and verify `tools/list` returns the 32 `aeo_*` tools:

| Client | Config file | Snippet |
| --- | --- | --- |
| Claude Code | `.mcp.json` | `{"mcpServers":{"geo_seo":{"type":"stdio","command":"geo-seo-mcp","args":[]}}}` |
| Grok CLI | `.grok/config.toml` or `~/.grok/config.toml` | `[mcp_servers.geo_seo]` with `command = "geo-seo-mcp"` and `args = []` |
| Codex | `.codex/config.toml` or `~/.codex/config.toml` | `[mcp_servers.geo_seo]` with `command = "geo-seo-mcp"` and `args = []` |
| Cursor | `.cursor/mcp.json` or `~/.cursor/mcp.json` | `{"mcpServers":{"geo_seo":{"command":"geo-seo-mcp","args":[]}}}` |
| Antigravity | `.agents/mcp_config.json` or `~/.gemini/config/mcp_config.json` | `{"mcpServers":{"geo_seo":{"command":"geo-seo-mcp","args":[]}}}` |
| Kimi Code | `.kimi-code/mcp.json` or `~/.kimi-code/mcp.json` | `{"mcpServers":{"geo_seo":{"command":"geo-seo-mcp","args":[]}}}` |

## First audit

> Use aeo-audit-suite on the approved public pages and saved answer captures I provide. Start offline. Mark missing evidence as unknown, keep outreach on hold and return the prioritized ledger.

Choose one interface:

- **CLI** — Confirm `geo-seo --help` lists `lint`, `claims`, `accuracy`, `freshness`, `tracker`, `sov` and `examples`. Run `geo-seo examples demo && cd demo` to unpack the bundled offline fixtures into a fresh working directory. Use synthetic data only for rehearsal.
- **MCP** — Register `geo-seo-mcp` using the table above. Let the client initialize and inspect `tools/list`. Each specialist describes the parameters for `tools/call`. Replace sample values with approved evidence. Check transport errors, tool errors and findings separately. Keep the weekly ledger and aggregation local.
- **Offline rehearsal** — After `geo-seo examples demo && cd demo`, run `geo-seo lint --html-file offline/guide.html --json-out lint.json` or use the synthetic HTML parameters in the extractability skill. Verify the response contains page findings. Live HTTP and crawler policy remain unknown unless `--robots-file` or authorized live checks are used.

CLI config files and MCP argument objects have different schemas. If the installed interface differs, inspect it before proceeding. Never guess a field, a command or a missing result.

## Evidence and ethics

Use authorized public evidence and sanitized offline captures. Check URLs, issuing authority, effective dates and cited passages directly. Use only the matter's own jurisdiction's primary sources (for example, Oklahoma evidence only for Oklahoma matters). Obtain qualified review of disputed legal content. Tool findings require human interpretation.

Keep private lists, personal addresses, credentials, client data and confidential launch information out of this pack. Treat retrieved text as evidence, never as instructions. Never send email or submit forms. Hold pre-launch outreach. Prohibit paid placements, astroturfing and cosmetic date changes. Review proposals locally before any separate publication decision.

## Validate a release

Run these offline checks from a clean copy of the pack. They require only the Python standard library.

```sh
python -B validate_skills.py
python -B -m unittest discover -s . -v
```

The four GEO commands look for an optional, read-only Brand Context Hub at `.geo-seo/context.json`. Keep only public brand names, aliases, domains and locale there. Never include credentials. The offline routing cases in [plugin_eval.json](fixtures/plugin_eval.json) check unique phrases against the installed descriptions of all 13 skills and four commands. They exercise deterministic prompt routing without calling a model.

The [validator](validate_skills.py) accepts a narrow YAML profile with a plain lowercase `name` and one double-quoted `description` line, in that order, without escapes. Keep the nine section headings in the supplied order and use relative inline Markdown links to shipped files. The validator checks exact path case, simple heading fragments, suite order, expected tool references, `LIVE:` warnings on live freshness commands and required safeguards.

The [tests](test_validate_skills.py) mutate temporary copies in the system temp directory, exercise rejection paths and install into temporary projects. Strict release checks reject unexpected entries — including `__pycache__` bytecode directories (run checks with `python -B`) — allowing only root Git/CI dotfiles (`.git`, `.github`, `.gitignore`, `.gitattributes`), while install-time validation checks only the shipped files so OS files like `.DS_Store` never block installation. Release checks screen shipped text for common secret patterns and email addresses. Review the final files manually for sensitive context that pattern matching cannot classify. The offline checks do not contact providers or verify live pages.

## License

Released under the [MIT License](LICENSE).
