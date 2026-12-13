# GEO / SEO / AEO Universal Installer & Doctor

Use Python 3.12 to register the local `geo_seo` MCP server, copy the audit/setup skills and check the result offline. The installer uses only the standard library. **Preview is the default.** Only `generate --apply` and `install-skills --apply` write files.

The three layers can be used independently. The `geo-seo` command runs individual checks. The `geo-seo-mcp` executable exposes tools over stdio. The skills tell the agent when to use each check and how to review the evidence. Supply the companion executables separately and make the server available on the client’s PATH. Setup never downloads software, starts a server, contacts providers or edits project instructions.

## Install prerequisites

Install this installer (`geo-seo-setup`) and the companion MCP server (`geo-seo-mcp`) in the Python 3.12+ environment your AI client launches (use `python3` on macOS/Linux or `py -3.12` on Windows):

```sh
python -m pip install ./packages/geo-seo-setup ./packages/geo-seo-mcp
```

If `geo-seo-mcp` lives inside a virtualenv that GUI clients do not inherit on `PATH`, pass `--command /abs/path/to/geo-seo-mcp` to `generate`.

## Preview first

Run `geo-seo-setup` (or `python aeo_universal_setup.py` from this directory). The examples use the adjacent `geo-seo-skills` and `geo-seo-site-verify` sibling packages and a project named `aeo-project`. Replace every occurrence of `./aeo-project` with your intended project path. Quote paths containing spaces.

```sh
geo-seo-setup generate --platform all --project-dir ./aeo-project
geo-seo-setup install-skills --platform all --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --dry-run
geo-seo-setup install-skills --platform all --skills-src ../geo-seo-site-verify/skills --target-dir ./aeo-project --dry-run
```

Review the server command and proposed file paths. You can also pass the pack root or a single skill directory to `--skills-src`. Use a trusted source because the installer copies supporting files, including scripts.

## Set up one client or all six

These one-liners **apply changes** and then run doctor. Use PowerShell 7 or a shell supporting `&&`. Each command runs only if the preceding command succeeded. For native registration alternatives, client approval steps, global file locations and primary sources, see the [compatibility matrix](COMPATIBILITY_MATRIX.md).

**Claude Code**

```sh
geo-seo-setup generate --platform claude --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform claude --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

**Grok CLI**

```sh
geo-seo-setup generate --platform grok --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform grok --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

**Codex**

```sh
geo-seo-setup generate --platform codex --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform codex --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

**Antigravity**

```sh
geo-seo-setup generate --platform antigravity --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform antigravity --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

**Cursor**

```sh
geo-seo-setup generate --platform cursor --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform cursor --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

**Kimi Code**

```sh
geo-seo-setup generate --platform kimi --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform kimi --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

Start a new session after changing MCP configuration, then run `/mcp`. Kimi Code reloads skill changes automatically.

**All six (core + setup skills)**

```sh
geo-seo-setup generate --platform all --project-dir ./aeo-project --apply && geo-seo-setup install-skills --platform all --skills-src ../geo-seo-skills/skills --target-dir ./aeo-project --apply && geo-seo-setup install-skills --platform all --skills-src ../geo-seo-site-verify/skills --target-dir ./aeo-project --apply && geo-seo-setup doctor --project-dir ./aeo-project
```

## Verify the result

```sh
geo-seo-setup doctor --project-dir ./aeo-project
```

Doctor checks the supported files it finds and warns (without failing) if `geo-seo-mcp` is not yet on `PATH`. With all six configs and the six-skill core pack, expect **30 files** on a fresh project; adding the five `setup-*` skills from `geo-seo-site-verify/skills` brings the total to **50 files** across the four skill directories. A project with only skills or only configs is valid. An empty project returns an error.

- Config checks cover JSON or TOML parsing, duplicate keys, server maps, basic command and argument shapes, the `geo_seo` registration if present, and configured tool names.
- Secret screening flags common credential fields, recognizable key patterns, authorization headers, credential URLs and sensitive command arguments. Diagnostics withhold values. This is a heuristic. Review the actual diff for other sensitive material, including comments and unrelated files, before sharing.
- Skill checks cover `SKILL.md` frontmatter, matching directory names, descriptions, body text and tool names in fenced JSON call examples. Doctor also scans existing `.cursor/skills` directories.
- To check actual advertised names, save a local [MCP tools/list response](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) and pass it as shown below. Check each page if the response is paginated. The saved file may contain the whole response or its `result` object.

```sh
geo-seo-setup doctor --project-dir ./aeo-project --tools-list ./tools-list.json
```

Doctor checks files offline. A clean result does not establish executable availability, client trust, connectivity, tool behavior or complete secret detection. Open the project in the chosen client, review its permissions and confirm the server and skills are visible. Try asking the agent to use `aeo-audit-suite` on approved offline samples and report missing evidence.

## Merge and recovery behavior

Each invocation validates its entire plan before starting writes. Setup adds `geo_seo` beside existing servers, retains compatible registrations and skips byte-identical files. It stops on an incompatible registration, an edited destination skill file, an unsupported config shape or a linked destination. Review conflicts manually. It never deletes stale skills, resets disabled servers or replaces local instructions.

Writes use temporary files in the destination directory and `os.replace`. When merging into an existing config file, the original bytes are saved beside it as `<filename>.aeo-bak` with matching permissions (add `*.aeo-bak` to `.gitignore` if configs hold sensitive values). Atomicity applies to each file separately. An I/O failure can leave earlier files installed. Correct the cause and rerun the same command. Exit codes are `0` for success, `1` for a finding or file failure, and `2` for invalid arguments.

## Skill format and tests

Use an [Agent Skills](https://agentskills.io/specification) directory with a lowercase ASCII name, digits and single internal hyphens, up to 64 characters. The dependency-free validator accepts the pack’s flat YAML subset. Use `---` delimiters, a matching `name`, a nonempty `description` of up to 1,024 characters and Markdown instructions. Plain strings, single quotes, JSON-style double quotes and simple indented `|` or `>` blocks are supported. Nested metadata, YAML collections, anchors and tags are outside this profile.

```markdown
---
name: aeo-review
description: "Review a saved page for extractable answers."
---

List each supported claim and identify missing evidence.
```

Run the offline suite from this directory. Tests create and clean temporary projects here.

```sh
python -m unittest discover -s . -v
```
