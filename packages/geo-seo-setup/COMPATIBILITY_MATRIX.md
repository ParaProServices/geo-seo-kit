# GEO / SEO / AEO client compatibility

Checked against publisher documentation on December 12, 2026. The paths below are relative to the project root. Every skill lives in `<name>/SKILL.md` under the indicated directory. The installer leaves instruction files and rules under your control.

| Client | Generated MCP file | Installed skills | Project guidance |
| --- | --- | --- | --- |
| Claude Code | `.mcp.json` | `.claude/skills/` | `CLAUDE.md` |
| Grok CLI (Grok Build terminal) | `.grok/config.toml` | `.grok/skills/` | `AGENTS.md` |
| Codex CLI | `.codex/config.toml` | `.agents/skills/` | `AGENTS.md` |
| Antigravity CLI | `.agents/mcp_config.json` | `.agents/skills/` | `AGENTS.md` or `GEMINI.md` |
| Cursor | `.cursor/mcp.json` | `.agents/skills/` | `.cursor/rules/*.mdc` |
| Kimi Code | `.kimi-code/mcp.json` | `.kimi-code/skills/` | `AGENTS.md` |

The [setup one-liners](README.md) install both MCP registration and skills. Pick one registration method per client. The native commands below are alternatives for MCP only and can change client settings. Run project-scoped commands from the intended project root. Confirm the client can run `geo-seo-mcp` from PATH before connecting.

## Claude Code

[Claude Code MCP](https://code.claude.com/docs/en/mcp) uses a project-level `mcpServers` object. The `--scope project` option selects the shared file. The `--` separator introduces the executable. Review the project server approval prompt in Claude Code, then check its status.

```sh
claude mcp add --transport stdio --scope project geo_seo -- geo-seo-mcp
claude mcp list
```

The generated file has this shape, also used by Cursor.

```json
{
  "mcpServers": {
    "geo_seo": {
      "type": "stdio",
      "command": "geo-seo-mcp",
      "args": []
    }
  }
}
```

Keep reusable audit procedures in [project skills](https://code.claude.com/docs/en/skills) and standing guidance in [CLAUDE.md](https://code.claude.com/docs/en/memory). Open a project session and try `/aeo-audit-suite` after installing the pack.

## Grok CLI

The [Grok Build terminal MCP guide](https://docs.grok.com/build/features/mcp-servers) documents `grok mcp add <name> -- <command>`. Use the project scope below to match the installer. For a user registration in `~/.grok/config.toml`, the alternative is `grok mcp add geo_seo -- geo-seo-mcp`.

```sh
grok mcp add --scope project geo_seo -- geo-seo-mcp
grok --trust mcp doctor geo_seo
```

Run `grok --trust mcp doctor` to diagnose all configured servers, including connectivity. Grok also reads compatible Claude and Cursor configs at lower priority. `grok inspect` shows which source supplied a server.

Grok and Codex use this TOML registration.

```toml
[mcp_servers.geo_seo]
command = "geo-seo-mcp"
args = []
```

The terminal discovers [Grok skills](https://docs.grok.com/build/features/skills-plugins-marketplaces) under `.grok/skills/`. Put shared instructions in [AGENTS.md](https://docs.grok.com/build/features/project-rules). The terminal does not read Cursor’s `.mdc` rules.

## Codex CLI

[Codex MCP configuration](https://developers.openai.com/codex/mcp) uses `~/.codex/config.toml` by default. Project `.codex/config.toml` is loaded only for trusted projects. Review project trust before diagnosing an absent server. To register at user scope instead, run the first command below. Use the second to inspect registrations.

```sh
codex mcp add geo_seo -- geo-seo-mcp
codex mcp list
```

[Codex skills](https://developers.openai.com/codex/skills) use `.agents/skills/`. [AGENTS.md](https://developers.openai.com/codex/guides/agents-md) supplies project instructions.

## Google Antigravity CLI

[Antigravity MCP](https://antigravity.google/docs/cli/mcp/) supports workspace `.agents/mcp_config.json` and global `~/.gemini/config/mcp_config.json`. A command selects local stdio. The installer emits this object.

```json
{
  "mcpServers": {
    "geo_seo": {
      "command": "geo-seo-mcp",
      "args": []
    }
  }
}
```

To preview the global file layout under an explicit staging root, use the following command. Adding `--apply` creates or merges `./stage/.gemini/config/mcp_config.json`. The installer never chooses a home directory implicitly.

```sh
geo-seo-setup generate --platform antigravity --project-dir ./stage --antigravity-global
```

For native global registration and inspection, use the CLI directly.

```sh
agy mcp add --type stdio geo_seo geo-seo-mcp
agy mcp list
```

In a session, `/mcp` shows server status and `/skills` lists [discovered customizations](https://antigravity.google/docs/customization-discovery/). Global skills can live under `~/.gemini/config/skills/`.

Use `^[a-zA-Z0-9_-]{1,64}$` for tool names. Doctor checks declared names and, for Antigravity and AEO captures, the qualified form `mcp_<server>_<tool>`. The prefix `mcp_geo_seo_` leaves 52 characters. Use `aeo_lint_html` instead of dotted names. See the [Antigravity MCP documentation](https://antigravity.google/docs/mcp/) for client tool naming requirements. This is a client compatibility check, not a universal MCP limit.

## Cursor

[Cursor MCP](https://cursor.com/docs/context/mcp) reads the same JSON shape shown for Claude Code, from `.cursor/mcp.json` in the project or `~/.cursor/mcp.json` for the user. Open Customize to inspect configured servers. [Cursor skills](https://cursor.com/docs/context/skills) support both `.agents/skills/` and `.cursor/skills/`. The installer uses the shared directory to avoid duplicate copies. The Cursor documentation links now redirect to the Agents Window guides.

For an optional [Cursor project rule](https://cursor.com/docs/context/rules), save the following text in `.cursor/rules/aeo.mdc`. The description lets the agent select it for relevant tasks.

```markdown
---
description: Use for AEO audits of approved evidence.
alwaysApply: false
---

Start with the aeo-audit-suite skill. Keep drafts local and flag missing evidence.
```

## Kimi Code

[Kimi Code MCP](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html) reads `.kimi-code/mcp.json` at the project root. A `command` entry implies stdio; no `type` field is required.

```json
{
  "mcpServers": {
    "geo_seo": {
      "command": "geo-seo-mcp",
      "args": []
    }
  }
}
```

The user-level equivalent is `$KIMI_CODE_HOME/mcp.json`, defaulting to `~/.kimi-code/mcp.json` (`C:\Users\<name>\.kimi-code\mcp.json` on Windows). Project skills install under `.kimi-code/skills/`. User skills belong in `$KIMI_CODE_HOME/skills/`; the shared `~/.agents/skills/` directory is also scanned. Start a new session after changing MCP configuration and run `/mcp`; skill changes reload automatically.

For an isolated discovery check, [`--skills-dir`](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-command.html) replaces automatic user and project skill discovery. Repeat it to stack both packs:

```sh
kimi --skills-dir /path/to/geo-seo-skills/skills --skills-dir /path/to/geo-seo-site-verify/skills
```

Project stdio servers start at session launch, so enable them only in trusted repositories. Headless sessions also require `KIMI_CODE_TRUST_WORKSPACE=1` for the current trusted workspace.

## Verification scope

The offline suite checks generated schemas, preservation of existing settings, skill locations, repeat runs and doctor diagnostics. A successful offline run cannot establish live client connectivity or server availability. Confirm the expected tools with the client after approval. The [MCP tool discovery specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) defines the saved response format accepted by `doctor --tools-list`.
