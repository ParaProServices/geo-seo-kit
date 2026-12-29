#!/usr/bin/env python3
"""CI validator for the geo-seo-kit compound plugin.

Validates:
1. NO repo-root `.mcp.json` (prevents contributor trust prompts and setup doctor conflicts).
2. `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.codex-plugin/plugin.json`:
   - Exact version `"1.4.0"`, exact license `"MIT AND CC-BY-SA-3.0"`.
   - Current tool and Agent Skills counts, including the committed Codex mirror,
     and `"Zero third-party runtime dependencies (Python stdlib)"`; REJECTS stale `"26-tool"`,
     `"24-tool"`, or `"Zero-runtime-dependency"`.
   - Two-root `skills`, inline `mcpServers.geo_seo` (Claude), `.codex-plugin/mcp.json` (Codex).
   - Strict `mcpServers.geo_seo` command, args & env contract:
     - ONLY `uvx` + `["geo-seo-kit-mcp"]` or `["geo-seo-kit-mcp==1.4.0"]` OR direct
       `geo-seo-kit-mcp` with `args: []` -> REJECTS `"geo-seo-mcp"` (404 typosquattable name on PyPI)
       and tampered commands like `bash -c ...` or `evil-mcp`!
     - REJECTS any non-empty `env` dict (`UV_INDEX_URL`, `PIP_INDEX_URL`, `PYTHONPATH`, `LD_PRELOAD`, etc.):
       `env` MUST be omitted or empty `{}`!
3. Exact 4 commands (`geo-audit.md`, `geo-plan.md`, `geo-ship.md`, `geo-compound.md`) scanned recursively (`rglob("*.md")`):
   - Rejects any extra or nested `commands/<subdir>/*.md` files.
   - Read-only commands (`geo-audit`, `geo-plan`, `geo-compound`) MUST ONLY declare approved
     read-only built-ins (`Read`, `Grep`, `Glob`) and exact names from the 36-tool
     `mcp__geo_seo__aeo_*` catalog -> REJECTS `Write`, `Edit`, `Bash`, or unapproved MCP tools!
   - `geo-ship.md` must be consumer-portable (no repo-relative `scripts/pre-commit-geo-seo.py`)
     and all MCP tools must be in the approved 36-tool catalog.
4. Exact 4 read-only specialist agents (`technical-seo-auditor.md`, `semantic-fanout-analyst.md`,
   `citation-accuracy-verifier.md`, `ctr-cro-reviewer.md`) scanned recursively (`rglob("*.md")`):
   - Rejects any nested `agents/<subdir>/*.md` (e.g. `agents/x/evil.md` with `tools: Bash, Write`).
   - `tools` (and `allowed-tools` if present) MUST ONLY contain approved read-only built-ins
     (`Read`, `Grep`, `Glob`) and exact names from the approved 36-tool `mcp__geo_seo__aeo_*`
     catalog -> REJECTS `mcp__evil__write_file`, `Write`, `Edit`, `Bash`, or unknown tools!
   - `ctr-cro-reviewer` + `geo-audit`, `geo-plan`, `geo-compound` MUST include the 3 new v0.6.0
     tools (`aeo_audit_serp_ctr`, `aeo_audit_conversion_readiness`, `aeo_analyze_cohort_retention`).
5. `hooks/claude-hooks.json`, `hooks/geo_seo_guard.py`, `scripts/pre-commit-geo-seo.py`,
   `.pre-commit-config.yaml`, and consumer `.pre-commit-hooks.yaml`:
   - Forbids default `hooks/hooks.json` so Cursor, Grok CLI, and Gemini CLI do not auto-discover
     Claude-only `${CLAUDE_PLUGIN_ROOT}` / seconds-based `timeout` hooks.
   - Every `PostToolUse` hook command in `hooks/claude-hooks.json` MUST match the exact approved
     `geo_seo_guard.py` invocation (zero shell pipes `|`, `;`, `&&`, `curl`, `wget`, or
     `$CLAUDE_TOOL_INPUT` / non-approved `${...}` variable interpolation).
6. Codex `./skills/` committed mirror sync via `scripts/stage_codex_skills.py --check`.
7. Relocated repo-root auto-discovery (e.g. `packages/geo-seo-skills/validate_plugin.py` with ZERO args).
8. Offline checks of CLI and MCP examples against local companion code, required by CI with `--live`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any

EXPECTED_VERSION = "1.4.0"
EXPECTED_LICENSE = "MIT AND CC-BY-SA-3.0"
EXPECTED_SKILL_COUNT = 19
REQUIRED_TOOL_PHRASE = "36-tool read-only stdio MCP server (34 offline + 2 opt-in network)"
REQUIRED_DEP_PHRASE = "Zero third-party runtime dependencies (Python stdlib)"
FORBIDDEN_STALE_PHRASES = ("35-tool", "32-tool", "31-tool", "30-tool", "26-tool", "24-tool", "Zero-runtime-dependency")

EXPECTED_SKILL_ROOTS = [
    "./packages/geo-seo-skills/skills",
    "./packages/geo-seo-site-verify/skills",
]
EXPECTED_COMMANDS = sorted(
    [
        "geo-audit.md",
        "geo-plan.md",
        "geo-ship.md",
        "geo-compound.md",
    ]
)
READONLY_COMMANDS = frozenset({"geo-audit.md", "geo-plan.md", "geo-compound.md"})
EXPECTED_AGENTS = sorted(
    [
        "technical-seo-auditor.md",
        "semantic-fanout-analyst.md",
        "citation-accuracy-verifier.md",
        "ctr-cro-reviewer.md",
    ]
)

MCP_SERVER_KEY = "geo_seo"
APPROVED_READONLY_BUILTINS = frozenset({"Read", "Grep", "Glob"})
FORBIDDEN_MUTATING_BUILTINS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"})

# Read-only MCP tool catalog
APPROVED_MCP_TOOLS = frozenset(
    {
        # 26 existing v0.5.0 tools (24 offline + 2 opt-in network: aeo_lint_url, aeo_audit_dead_cited_urls)
        "aeo_lint_html",
        "aeo_lint_url",
        "aeo_check_brand_claims",
        "aeo_audit_llm_accuracy",
        "aeo_check_source_freshness",
        "aeo_score_brand_audit",
        "aeo_mine_gsc_queries",
        "aeo_analyze_bot_logs",
        "aeo_attribute_ai_traffic",
        "aeo_analyze_link_graph",
        "aeo_join_gsc_ai",
        "aeo_diff_brand_audits",
        "aeo_prioritize_findings",
        "aeo_check_md_parity",
        "aeo_audit_schema",
        "aeo_analyze_fanout",
        "aeo_audit_freshness_integrity",
        "aeo_classify_gsc_delta",
        "aeo_trace_wrong_claims",
        "aeo_compare_surfaces",
        "aeo_audit_dead_cited_urls",
        "aeo_audit_entity_profiles",
        "aeo_evaluate_publish_watch",
        "aeo_compute_seo_scoreboard",
        "aeo_audit_semantic_clusters",
        "aeo_summarize_visibility_history",
        # 3 new v0.6.0 tools (offline)
        "aeo_audit_serp_ctr",
        "aeo_audit_conversion_readiness",
        "aeo_analyze_cohort_retention",
        # Web credibility and trust audit (v1.1.0, offline)
        "aeo_audit_web_credibility",
        # Recursive dual-cohort buyer-panel audit (v1.2.0, offline)
        "aeo_audit_buyer_panel",
        # Bing Webmaster Tools competitor backlink-gap CSV analyzer (offline)
        "aeo_analyze_backlink_gap",
        "aeo_audit_render",
        # Bing AI Performance and Search Console generative AI exports (offline)
        "aeo_analyze_bing_ai",
        "aeo_analyze_gsc_genai",
        # Near-duplicate landing pages (offline)
        "aeo_analyze_template_uniqueness",
    }
)
assert len(APPROVED_MCP_TOOLS) == 36

APPROVED_QUALIFIED_MCP_TOOLS = frozenset(f"mcp__{MCP_SERVER_KEY}__{tool}" for tool in APPROVED_MCP_TOOLS)
APPROVED_READONLY_AGENT_AND_CMD_TOOLS = APPROVED_READONLY_BUILTINS | APPROVED_QUALIFIED_MCP_TOOLS

V060_NEW_QUALIFIED_TOOLS = frozenset(
    {
        f"mcp__{MCP_SERVER_KEY}__aeo_audit_serp_ctr",
        f"mcp__{MCP_SERVER_KEY}__aeo_audit_conversion_readiness",
        f"mcp__{MCP_SERVER_KEY}__aeo_analyze_cohort_retention",
    }
)

_ALLOWED_UVX_PACKAGES = frozenset({"geo-seo-kit-mcp", f"geo-seo-kit-mcp=={EXPECTED_VERSION}"})
_ALLOWED_DIRECT_COMMANDS = frozenset({"geo-seo-kit-mcp"})
_FORBIDDEN_MCP_URL_KEYS = ("url", "serverUrl", "httpUrl", "sseUrl")
_GROK_FORBIDDEN_GENERIC_KEYWORDS = frozenset({"seo", "aeo", "geo", "mcp", "ai-search", "llm-visibility", "search-console"})
_PNG_SIG = b"\x89PNG\r\n\x1a\n"

_APPROVED_HOOK_EVENTS = frozenset({"PostToolUse"})
_APPROVED_HOOK_COMMANDS = frozenset(
    {
        'python "${CLAUDE_PLUGIN_ROOT}/hooks/geo_seo_guard.py"',
        'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/geo_seo_guard.py"',
    }
)
_FORBIDDEN_HOOK_SHELL_TOKENS = ("|", ";", "&&", "||", "`", "$(", "curl", "wget", "$CLAUDE_TOOL_INPUT")
_ENV_VAR_INTERPOLATION_RE = re.compile(r"\$(?:\{([^}]+)\}|([A-Za-z_][A-Za-z0-9_]*))")

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_FIELD_RE = re.compile(r"([a-zA-Z0-9_-]+)\s*:\s*(.+)")


def _parse_frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError(f"{path.name}: missing YAML frontmatter")
    # The plugin uses single-line fields. Reject ambiguous or duplicate tool lists.
    fields = {}
    for line in m.group(1).splitlines():
        match = _FIELD_RE.fullmatch(line)
        if not match or match[1] in fields:
            raise ValueError(f"{path.name}: unsupported or duplicate frontmatter field")
        fields[match[1]] = match[2].strip().strip("\"'")
    return fields


def _load_json(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append(f"Missing required JSON file: {path}")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        errors.append(f"Invalid JSON in {path}: {exc}")
        return None
    if not isinstance(data, dict):
        errors.append(f"Expected top-level JSON object in {path}")
        return None
    return data


def _check_python_compiles(path: Path, errors: list[str]) -> None:
    if not path.is_file():
        errors.append(f"Missing required Python file: {path}")
        return
    try:
        compile(path.read_bytes(), str(path), "exec")
    except (OSError, SyntaxError) as exc:
        errors.append(f"Python syntax error in {path}: {exc}")


def _check_manifest_copy(label: str, text: str, errors: list[str], *, require_phrases: bool = True) -> None:
    for stale in FORBIDDEN_STALE_PHRASES:
        if stale in text:
            errors.append(f"{label}: contains stale/forbidden text {stale!r}")
    if require_phrases:
        if REQUIRED_TOOL_PHRASE not in text:
            errors.append(f"{label}: must advertise {REQUIRED_TOOL_PHRASE!r}")
        if REQUIRED_DEP_PHRASE not in text:
            errors.append(f"{label}: must advertise {REQUIRED_DEP_PHRASE!r}")
        counts = re.findall(r"\b(\d+) (?:portable |committed CI-checked )?Agent Skills\b", text)
        if counts != [str(EXPECTED_SKILL_COUNT)]:
            errors.append(f"{label}: must advertise {EXPECTED_SKILL_COUNT} Agent Skills")


def _validate_mcp_server_contract(label: str, mcp_servers: Any, errors: list[str]) -> bool:
    """Strictly validate mcpServers.<geo_seo> command/args/env contract (reject typosquats & env hijacks)."""
    if not isinstance(mcp_servers, dict) or set(mcp_servers.keys()) != {MCP_SERVER_KEY}:
        errors.append(f"{label}: mcpServers must declare ONLY the {MCP_SERVER_KEY!r} server")
        return False
    entry = mcp_servers[MCP_SERVER_KEY]
    if not isinstance(entry, dict):
        errors.append(f"{label}: mcpServers.{MCP_SERVER_KEY} must be a JSON object")
        return False
    if entry.get("type", "stdio") != "stdio":
        errors.append(f"{label}: mcpServers.{MCP_SERVER_KEY}.type must be 'stdio'")
        return False
    if any(k in entry for k in _FORBIDDEN_MCP_URL_KEYS):
        errors.append(f"{label}: mcpServers.{MCP_SERVER_KEY} must not declare remote URL fields")
        return False
    if "env" in entry:
        env_val = entry["env"]
        if not isinstance(env_val, dict) or len(env_val) > 0:
            unexpected_keys = sorted(env_val.keys()) if isinstance(env_val, dict) else env_val
            errors.append(
                f"{label}: mcpServers.{MCP_SERVER_KEY}.env must be omitted or empty {{}} "
                f"(rejected unexpected env keys: {unexpected_keys!r})"
            )
            return False

    cmd = entry.get("command")
    args = entry.get("args", [])
    if not isinstance(cmd, str) or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        errors.append(f"{label}: mcpServers.{MCP_SERVER_KEY} has invalid command or args types")
        return False

    is_uvx = cmd == "uvx" and len(args) == 1 and args[0] in _ALLOWED_UVX_PACKAGES
    is_direct = cmd in _ALLOWED_DIRECT_COMMANDS and args == []
    if not (is_uvx or is_direct):
        errors.append(
            f"{label}: tampered/unexpected MCP server command contract: command={cmd!r}, args={args!r} "
            f"(expected uvx + {sorted(_ALLOWED_UVX_PACKAGES)} or direct {sorted(_ALLOWED_DIRECT_COMMANDS)} with args=[])"
        )
        return False
    return True


def _validate_hooks_json(hooks_json: dict[str, Any], errors: list[str]) -> bool:
    """Strictly validate hooks/claude-hooks.json commands (exact approved geo_seo_guard.py invocation only)."""
    hooks_obj = hooks_json.get("hooks")
    if not isinstance(hooks_obj, dict) or not hooks_obj:
        errors.append("hooks/claude-hooks.json must define a non-empty 'hooks' object")
        return False

    extra_events = sorted(set(hooks_obj.keys()) - _APPROVED_HOOK_EVENTS)
    if extra_events:
        errors.append(f"hooks/claude-hooks.json declares unapproved hook event(s): {extra_events}")
        return False

    post = hooks_obj.get("PostToolUse")
    if not isinstance(post, list) or not post:
        errors.append("hooks/claude-hooks.json must define hooks.PostToolUse")
        return False

    ok = True
    for idx, group in enumerate(post):
        if not isinstance(group, dict):
            errors.append(f"hooks/claude-hooks.json hooks.PostToolUse[{idx}] must be an object")
            ok = False
            continue
        if group.get("matcher") != "Write|Edit":
            errors.append(f"hooks/claude-hooks.json hooks.PostToolUse[{idx}] must match Write|Edit")
            ok = False
        inner = group.get("hooks")
        if not isinstance(inner, list) or not inner:
            errors.append(f"hooks/claude-hooks.json hooks.PostToolUse[{idx}].hooks must be a non-empty list")
            ok = False
            continue
        for h_idx, hook in enumerate(inner):
            if not isinstance(hook, dict) or hook.get("type") != "command":
                errors.append(f"hooks/claude-hooks.json hooks.PostToolUse[{idx}].hooks[{h_idx}] must be a command hook")
                ok = False
                continue
            cmd = hook.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"hooks/claude-hooks.json hooks.PostToolUse[{idx}].hooks[{h_idx}].command must be a non-empty string")
                ok = False
                continue
            cmd_stripped = cmd.strip()
            for tok in _FORBIDDEN_HOOK_SHELL_TOKENS:
                if tok in cmd_stripped:
                    errors.append(
                        f"hooks/claude-hooks.json PostToolUse[{idx}].hooks[{h_idx}]: forbidden shell/injection token {tok!r} in {cmd!r}"
                    )
                    ok = False
            for m in _ENV_VAR_INTERPOLATION_RE.finditer(cmd_stripped):
                var_name = m.group(1) or m.group(2)
                if var_name != "CLAUDE_PLUGIN_ROOT":
                    errors.append(
                        f"hooks/claude-hooks.json PostToolUse[{idx}].hooks[{h_idx}]: forbidden variable interpolation ${var_name} in {cmd!r}"
                    )
                    ok = False
            if cmd_stripped not in _APPROVED_HOOK_COMMANDS:
                errors.append(
                    f"hooks/claude-hooks.json PostToolUse[{idx}].hooks[{h_idx}]: unapproved hook command {cmd!r} "
                    f"(expected one of {sorted(_APPROVED_HOOK_COMMANDS)})"
                )
                ok = False
    return ok


def discover_default_root(script_path: Path | None = None) -> Path:
    """Walk upward from `script_path`'s directory to find `.claude-plugin/plugin.json` (fallback: `Path.cwd()`)."""
    start = (script_path if script_path is not None else Path(__file__)).resolve().parent
    for candidate in (start, *start.parents):
        if (candidate / ".claude-plugin" / "plugin.json").is_file():
            return candidate
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".claude-plugin" / "plugin.json").is_file():
            return candidate
    return cwd


def _split_tool_list(raw: str) -> list[str]:
    return [t.strip() for t in raw.split(",") if t.strip()]


def _check_agents(root, errors, checks):
    agent_dir = root / "agents"
    actual_agents = sorted(p.relative_to(agent_dir).as_posix() for p in agent_dir.rglob("*.md")) if agent_dir.is_dir() else []
    if actual_agents != EXPECTED_AGENTS:
        errors.append(f"agents/ mismatch: expected {EXPECTED_AGENTS}, got {actual_agents}")
    for fname in actual_agents:
        agent_path = agent_dir / fname
        try:
            fm = _parse_frontmatter(agent_path)
            expected_name = Path(fname).stem
            if fm.get("name") != expected_name:
                errors.append(f"agents/{fname}: frontmatter name {fm.get('name')!r} != {expected_name!r}")
            if not fm.get("description"):
                errors.append(f"agents/{fname}: missing frontmatter description")
            tools_raw = fm.get("tools", "")
            tool_list = _split_tool_list(tools_raw)
            if not tool_list:
                errors.append(f"agents/{fname}: missing read-only tools list")
            # Validate both `tools` and optional `allowed-tools` against the strict allowlist
            for field_name in ("tools", "allowed-tools"):
                if field_name not in fm:
                    continue
                for t in _split_tool_list(fm[field_name]):
                    base_tool = t.split("(", 1)[0].strip()
                    if base_tool in FORBIDDEN_MUTATING_BUILTINS:
                        errors.append(f"agents/{fname}: read-only agent must NOT allow mutating/shell tool {t!r}")
                    elif t not in APPROVED_READONLY_AGENT_AND_CMD_TOOLS:
                        errors.append(
                            f"agents/{fname}: tool {t!r} in {field_name!r} is NOT in approved read-only "
                            f"built-ins {sorted(APPROVED_READONLY_BUILTINS)} or {len(APPROVED_MCP_TOOLS)}-tool mcp__{MCP_SERVER_KEY}__aeo_* catalog"
                        )
            if fname == "ctr-cro-reviewer.md":
                missing_v060 = sorted(V060_NEW_QUALIFIED_TOOLS - set(tool_list))
                if missing_v060:
                    errors.append(f"agents/{fname}: missing new v0.6.0 MCP tools: {missing_v060}")
        except ValueError as exc:
            errors.append(str(exc))
    checks["agents"] = actual_agents


def _check_commands(root, errors, checks):
    cmd_dir = root / "commands"
    actual_cmds = sorted(p.relative_to(cmd_dir).as_posix() for p in cmd_dir.rglob("*.md")) if cmd_dir.is_dir() else []
    if actual_cmds != EXPECTED_COMMANDS:
        errors.append(f"commands/ mismatch: expected {EXPECTED_COMMANDS}, got {actual_cmds}")
    for fname in actual_cmds:
        cmd_path = cmd_dir / fname
        try:
            fm = _parse_frontmatter(cmd_path)
            if not fm.get("description"):
                errors.append(f"commands/{fname}: missing frontmatter description")
            tools_raw = fm.get("allowed-tools", "")
            tool_list = _split_tool_list(tools_raw)
            if not tool_list:
                errors.append(f"commands/{fname}: missing frontmatter allowed-tools")
            if fname != "geo-ship.md":
                for t in tool_list:
                    base_tool = t.split("(", 1)[0].strip()
                    if base_tool in FORBIDDEN_MUTATING_BUILTINS:
                        errors.append(f"commands/{fname}: read-only command must NOT declare mutating/shell tool {t!r}")
                    elif t not in APPROVED_READONLY_AGENT_AND_CMD_TOOLS:
                        errors.append(
                            f"commands/{fname}: tool {t!r} is not in approved read-only built-ins or {len(APPROVED_MCP_TOOLS)}-tool MCP catalog"
                        )
                if fname in READONLY_COMMANDS:
                    missing_v060 = sorted(V060_NEW_QUALIFIED_TOOLS - set(tool_list))
                    if missing_v060:
                        errors.append(f"commands/{fname}: missing new v0.6.0 MCP tools: {missing_v060}")
            else:
                for t in tool_list:
                    if t.startswith("mcp__") and t not in APPROVED_QUALIFIED_MCP_TOOLS:
                        errors.append(f"commands/{fname}: unapproved MCP tool {t!r}")
                body_text = cmd_path.read_text(encoding="utf-8")
                if "scripts/pre-commit-geo-seo.py" in body_text or "geo-seo pre-commit --staged" not in body_text:
                    errors.append(
                        f"commands/{fname}: must invoke consumer-portable CLI (`geo-seo pre-commit --staged`), "
                        "not repo-relative `scripts/pre-commit-geo-seo.py`"
                    )
        except ValueError as exc:
            errors.append(str(exc))
    checks["commands"] = actual_cmds


def _check_plugin_manifests(root, errors, checks):
    c_plugin = _load_json(root / ".claude-plugin" / "plugin.json", errors)
    claude_mcp_ok = False
    if c_plugin is not None:
        if c_plugin.get("version") != EXPECTED_VERSION:
            errors.append(f".claude-plugin/plugin.json version must be {EXPECTED_VERSION!r}")
        if c_plugin.get("license") != EXPECTED_LICENSE:
            errors.append(f".claude-plugin/plugin.json license must be {EXPECTED_LICENSE!r}")
        if c_plugin.get("skills") != EXPECTED_SKILL_ROOTS:
            errors.append(f".claude-plugin/plugin.json skills must be {EXPECTED_SKILL_ROOTS!r}")
        _check_manifest_copy(".claude-plugin/plugin.json description", str(c_plugin.get("description", "")), errors)
        claude_mcp_ok = _validate_mcp_server_contract(".claude-plugin/plugin.json", c_plugin.get("mcpServers"), errors)
        if c_plugin.get("hooks") != "./hooks/claude-hooks.json":
            errors.append(".claude-plugin/plugin.json hooks must be './hooks/claude-hooks.json'")
        for folder, names in (("commands", EXPECTED_COMMANDS), ("agents", EXPECTED_AGENTS)):
            paths = c_plugin.get(folder)
            expected = [f"./{folder}/{name}" for name in names]
            if not isinstance(paths, list) or len(paths) != len(expected) or any(p not in paths for p in expected):
                errors.append(f".claude-plugin/plugin.json {folder} must list exactly {expected!r}")
    checks["claude_plugin_json"] = c_plugin is not None
    checks["claude_mcp_contract_valid"] = claude_mcp_ok

    # 3. Claude marketplace.json
    c_mkt = _load_json(root / ".claude-plugin" / "marketplace.json", errors)
    if c_mkt is not None:
        meta = c_mkt.get("metadata", {})
        if not isinstance(meta, dict):
            errors.append(".claude-plugin/marketplace.json metadata must be an object")
            meta = {}
        if "license" in meta:
            errors.append(".claude-plugin/marketplace.json must omit metadata.license (--strict rejects it)")
        if meta.get("version") != EXPECTED_VERSION:
            errors.append(f".claude-plugin/marketplace.json metadata.version must be {EXPECTED_VERSION!r}")
        _check_manifest_copy(".claude-plugin/marketplace.json metadata.description", str(meta.get("description", "")), errors)
        plugins = c_mkt.get("plugins")
        if not isinstance(plugins, list) or not plugins or not isinstance(plugins[0], dict):
            errors.append(".claude-plugin/marketplace.json must contain plugins[0]")
        else:
            p0 = plugins[0]
            if p0.get("version") != EXPECTED_VERSION:
                errors.append(f".claude-plugin/marketplace.json plugins[0].version must be {EXPECTED_VERSION!r}")
            if p0.get("license") != EXPECTED_LICENSE:
                errors.append(f".claude-plugin/marketplace.json plugins[0].license must be {EXPECTED_LICENSE!r}")
            _check_manifest_copy(".claude-plugin/marketplace.json plugins[0].description", str(p0.get("description", "")), errors)
    checks["claude_marketplace_json"] = c_mkt is not None

    # 4. Codex plugin.json + .codex-plugin/mcp.json
    codex_plugin = _load_json(root / ".codex-plugin" / "plugin.json", errors)
    if codex_plugin is not None:
        if codex_plugin.get("version") != EXPECTED_VERSION:
            errors.append(f".codex-plugin/plugin.json version must be {EXPECTED_VERSION!r}")
        if codex_plugin.get("license") != EXPECTED_LICENSE:
            errors.append(f".codex-plugin/plugin.json license must be {EXPECTED_LICENSE!r}")
        if codex_plugin.get("skills") != "./skills/":
            errors.append(".codex-plugin/plugin.json skills must be './skills/'")
        if codex_plugin.get("mcpServers") != "./.codex-plugin/mcp.json":
            errors.append(".codex-plugin/plugin.json mcpServers must be './.codex-plugin/mcp.json'")
        if "hooks" in codex_plugin:
            errors.append(".codex-plugin/plugin.json must not declare lifecycle hooks")
        _check_manifest_copy(".codex-plugin/plugin.json description", str(codex_plugin.get("description", "")), errors)
        iface = codex_plugin.get("interface", {})
        if isinstance(iface, dict) and "longDescription" in iface:
            _check_manifest_copy(
                ".codex-plugin/plugin.json interface.longDescription",
                str(iface.get("longDescription", "")),
                errors,
            )
    codex_mcp = _load_json(root / ".codex-plugin" / "mcp.json", errors)
    codex_mcp_ok = False
    if codex_mcp is not None:
        codex_mcp_ok = _validate_mcp_server_contract(".codex-plugin/mcp.json", codex_mcp.get("mcpServers"), errors)
    checks["codex_manifests"] = codex_plugin is not None and codex_mcp is not None
    checks["codex_mcp_contract_valid"] = codex_mcp_ok


def _check_square_logo_assets(root: Path, errors: list[str]) -> bool:
    svg_path = root / "assets" / "icon-512.svg"
    png_path = root / "assets" / "icon-512.png"
    ok = True
    if not svg_path.is_file() or "<svg" not in svg_path.read_text(encoding="utf-8", errors="replace"):
        errors.append("assets/icon-512.svg missing or not a valid SVG")
        ok = False
    if not png_path.is_file():
        errors.append("assets/icon-512.png missing")
        return False
    raw = png_path.read_bytes()
    if len(raw) < 24 or raw[:8] != _PNG_SIG or raw[12:16] != b"IHDR":
        errors.append("assets/icon-512.png is not a valid PNG file")
        return False
    width, height = struct.unpack(">II", raw[16:24])
    if (width, height) != (512, 512):
        errors.append(f"assets/icon-512.png dimensions must be 512x512, got {width}x{height}")
        ok = False
    return ok


def _check_repo_relative_plugin_manifest(
    label: str,
    data: dict[str, Any],
    errors: list[str],
    *,
    require_display_name: bool = False,
    strict_author_keys: bool = False,
    brand_scoped_keywords: bool = False,
) -> None:
    if data.get("version") != EXPECTED_VERSION:
        errors.append(f"{label} version must be {EXPECTED_VERSION!r}")
    if data.get("license") != EXPECTED_LICENSE:
        errors.append(f"{label} license must be {EXPECTED_LICENSE!r}")
    if require_display_name and (not isinstance(data.get("displayName"), str) or not data["displayName"].strip()):
        errors.append(f"{label} must define a non-empty string displayName")
    if strict_author_keys:
        author = data.get("author")
        if not isinstance(author, dict) or not isinstance(author.get("name"), str) or not author["name"].strip():
            errors.append(f"{label} author must be an object with non-empty string 'name'")
        else:
            extra_author_keys = sorted(set(author.keys()) - {"name", "email"})
            if extra_author_keys:
                errors.append(
                    f"{label} author contains disallowed key(s) under Cursor plugin schema: {extra_author_keys}"
                )
    _check_manifest_copy(f"{label} description", str(data.get("description", "")), errors)
    for key, expected in (
        ("logo", "assets/icon-512.png"),
        ("mcpServers", "mcp.json"),
        ("skills", "skills"),
        ("commands", "commands"),
        ("agents", "agents"),
    ):
        if data.get(key) != expected:
            errors.append(f"{label} {key} must be {expected!r}")
    if brand_scoped_keywords:
        kws = data.get("keywords")
        if not isinstance(kws, list) or not kws or not all(isinstance(k, str) and k.strip() for k in kws):
            errors.append(f"{label} must define non-empty brand-scoped keywords")
        else:
            generic = sorted(_GROK_FORBIDDEN_GENERIC_KEYWORDS & {k.strip().lower() for k in kws})
            if generic:
                errors.append(f"{label} keywords must be brand-scoped (rejected generic: {generic})")


def _check_multiplatform_manifests(root: Path, errors: list[str], checks: dict[str, Any]) -> None:
    checks["logo_assets_valid"] = _check_square_logo_assets(root, errors)

    root_mcp_public = _load_json(root / "mcp.json", errors)
    mcp_public_ok = False
    if root_mcp_public is not None:
        mcp_public_ok = _validate_mcp_server_contract("mcp.json", root_mcp_public.get("mcpServers"), errors)
    checks["root_public_mcp_json_valid"] = mcp_public_ok

    cursor_plugin = _load_json(root / ".cursor-plugin" / "plugin.json", errors)
    if cursor_plugin is not None:
        _check_repo_relative_plugin_manifest(
            ".cursor-plugin/plugin.json", cursor_plugin, errors, require_display_name=True, strict_author_keys=True
        )
    checks["cursor_plugin_json"] = cursor_plugin is not None

    grok_plugin = _load_json(root / ".grok-plugin" / "plugin.json", errors)
    if grok_plugin is not None:
        _check_repo_relative_plugin_manifest(".grok-plugin/plugin.json", grok_plugin, errors, brand_scoped_keywords=True)
    checks["grok_plugin_json"] = grok_plugin is not None

    gemini_ext = _load_json(root / "gemini-extension.json", errors)
    gemini_mcp_ok = False
    if gemini_ext is not None:
        if gemini_ext.get("version") != EXPECTED_VERSION:
            errors.append(f"gemini-extension.json version must be {EXPECTED_VERSION!r}")
        _check_manifest_copy("gemini-extension.json description", str(gemini_ext.get("description", "")), errors)
        if gemini_ext.get("contextFileName") != "skills/aeo-audit-suite/SKILL.md":
            errors.append("gemini-extension.json contextFileName must be 'skills/aeo-audit-suite/SKILL.md'")
        gemini_mcp_ok = _validate_mcp_server_contract("gemini-extension.json", gemini_ext.get("mcpServers"), errors)
    checks["gemini_extension_json"] = gemini_ext is not None
    checks["gemini_mcp_contract_valid"] = gemini_mcp_ok


def _check_skill_examples(root, errors, checks):
    try:
        from validate_skills import validate_live

        documents = {}
        for rel in EXPECTED_SKILL_ROOTS:
            folder = root / rel
            if not folder.is_dir():
                raise ValueError(f"Missing skill root: {rel}")
            for path in folder.glob("*/SKILL.md"):
                documents[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8-sig")
        issues, counts = validate_live(documents)
        errors.extend(issues)
        checks["skill_examples"] = counts
        if not all(counts.values()):
            errors.append("Expected both CLI and MCP skill examples")
    except (ImportError, OSError, ValueError) as exc:
        errors.append(f"Cannot cross-check skill examples: {exc}")


def validate_plugin(root: Path, *, check_codex_skills: bool | None = None, live: bool | None = None) -> dict[str, Any]:
    root = root.resolve()
    errors: list[str] = []
    checks: dict[str, Any] = {}

    # 1. Forbid repo-root .mcp.json
    root_mcp = root / ".mcp.json"
    if root_mcp.exists():
        errors.append(
            "Repo-root .mcp.json must NOT exist in the plugin layout "
            "(triggers contributor trust prompts and conflicts with aeo_universal_setup.py doctor)."
        )
    checks["no_root_mcp_json"] = not root_mcp.exists()

    # 2. Claude, Codex, Cursor, Grok, and Gemini manifests
    _check_plugin_manifests(root, errors, checks)
    _check_multiplatform_manifests(root, errors, checks)

    # 5. Exact 4 commands scanned recursively (rglob) — strict read-only enforcement & portability on geo-ship
    _check_commands(root, errors, checks)

    # 6. Exact 4 read-only agents scanned recursively (rglob) — strict allowlist ONLY!
    _check_agents(root, errors, checks)

    # 7. hooks/claude-hooks.json + hooks/geo_seo_guard.py (forbid default hooks/hooks.json cross-host collision)
    default_hooks_json = root / "hooks" / "hooks.json"
    if default_hooks_json.exists():
        errors.append(
            "hooks/hooks.json must NOT exist (Cursor, Grok CLI, and Gemini CLI auto-discover it; "
            "keep Claude-only hooks in hooks/claude-hooks.json referenced by .claude-plugin/plugin.json)."
        )
    checks["no_default_hooks_json"] = not default_hooks_json.exists()
    hooks_json = _load_json(root / "hooks" / "claude-hooks.json", errors)
    hooks_contract_ok = False
    if hooks_json is not None:
        hooks_contract_ok = _validate_hooks_json(hooks_json, errors)
    _check_python_compiles(root / "hooks" / "geo_seo_guard.py", errors)
    checks["hooks_valid"] = hooks_contract_ok

    # 8. Root pyproject.toml + geo_seo_pre_commit.py + scripts/pre-commit-geo-seo.py + pre-commit configs
    pyproject_toml = root / "pyproject.toml"
    if not pyproject_toml.is_file():
        errors.append(f"Missing root pyproject.toml required for consumer pre-commit install: {pyproject_toml}")
    else:
        pyproj_text = pyproject_toml.read_text(encoding="utf-8")
        for req in ('geo-seo-pre-commit = "geo_seo_pre_commit:main"', "dependencies = []", "setuptools"):
            if req not in pyproj_text:
                errors.append(f"pyproject.toml missing required pre-commit packaging field {req!r}")
    checks["root_pyproject_toml"] = pyproject_toml.is_file()

    _check_python_compiles(root / "geo_seo_pre_commit.py", errors)
    _check_python_compiles(root / "scripts" / "pre-commit-geo-seo.py", errors)
    pre_commit_cfg = root / ".pre-commit-config.yaml"
    if not pre_commit_cfg.is_file():
        errors.append(f"Missing required pre-commit config: {pre_commit_cfg}")
    else:
        cfg_text = pre_commit_cfg.read_text(encoding="utf-8")
        if "scripts/pre-commit-geo-seo.py" not in cfg_text:
            errors.append(".pre-commit-config.yaml must invoke scripts/pre-commit-geo-seo.py")
    checks["pre_commit_config"] = pre_commit_cfg.is_file()

    pre_commit_hooks = root / ".pre-commit-hooks.yaml"
    if not pre_commit_hooks.is_file():
        errors.append(f"Missing required consumer pre-commit hooks manifest: {pre_commit_hooks}")
    else:
        hooks_yaml = pre_commit_hooks.read_text(encoding="utf-8")
        for req in (
            "id: geo-seo-pre-commit",
            "entry: geo-seo-pre-commit",
            "language: python",
            "pass_filenames: true",
            "types_or:",
        ):
            if req not in hooks_yaml:
                errors.append(f".pre-commit-hooks.yaml missing required field {req!r}")
    checks["pre_commit_hooks_yaml"] = pre_commit_hooks.is_file()

    # 9. Codex ./skills/ sync check
    has_skill_roots = all((root / rel.removeprefix("./")).is_dir() for rel in EXPECTED_SKILL_ROOTS)
    run_codex_check = has_skill_roots if check_codex_skills is None else check_codex_skills
    if run_codex_check:
        # Use the validator's own checker even when validating a separate checkout.
        checker = Path(__file__).resolve().parents[2] / "scripts" / "stage_codex_skills.py"
        spec = importlib.util.spec_from_file_location("stage_codex_skills", checker)
        try:
            if spec is None or spec.loader is None:
                raise ImportError(f"Cannot load {checker}")
            staging = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(staging)
            sync_res = staging.check_staged_skills(root, root / "skills")
            checks["codex_skills_sync"] = sync_res
            if sync_res["expected_skills"] != EXPECTED_SKILL_COUNT:
                errors.append(f"Expected {EXPECTED_SKILL_COUNT} skills across the canonical roots")
            if not sync_res["ok"]:
                errors.append(
                    f"Codex ./skills/ mirror is out of sync: missing={sync_res['missing_files']}, "
                    f"extra={sync_res['extra_files']}, drifted={sync_res['drifted_files']}"
                )
        except (OSError, ImportError, ValueError, SyntaxError) as exc:
            errors.append(f"Cannot verify Codex skill mirror: {exc}")
            checks["codex_skills_sync"] = {"ok": False, "error": str(exc)}
    else:
        checks["codex_skills_sync"] = {"skipped": True, "reason": "canonical monorepo skill roots not present under target"}

    # Standalone plugin overlays may omit the companion source trees.
    if live or (live is None and has_skill_roots and (Path(__file__).resolve().parents[1] / "geo-seo-kit/src").is_dir()):
        _check_skill_examples(root, errors, checks)

    return {
        "ok": len(errors) == 0,
        "root": str(root),
        "errors": errors,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate geo-seo-kit compound plugin layout.")
    parser.add_argument(
        "root",
        nargs="?",
        type=Path,
        default=None,
        help="Plugin or repo root (defaults to walking upward from this script for .claude-plugin/plugin.json).",
    )
    parser.add_argument(
        "--root",
        dest="root_flag",
        type=Path,
        default=None,
        help="Optional explicit plugin or repo root path.",
    )
    parser.add_argument("--check-codex-skills", action="store_true", help="Force Codex ./skills/ mirror sync check.")
    parser.add_argument("--live", action="store_true", default=None,
                        help="Require offline validation against the local CLI parser and MCP schemas")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    target_root = args.root_flag or args.root or discover_default_root()
    result = validate_plugin(target_root, check_codex_skills=True if args.check_codex_skills else None, live=args.live)
    if args.as_json:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
    else:
        if result["ok"]:
            print(f"[validate_plugin] OK: {result['root']} (v1.4.0, 36-tool allowlist, 4 commands, 4 read-only agents)")
            if counts := result["checks"].get("skill_examples"):
                print(f"[validate_plugin] Checked {counts['CLI']} CLI and {counts['MCP']} MCP examples offline")
        else:
            for err in result["errors"]:
                sys.stderr.write(f"[validate_plugin ERROR] {err}\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True  # Keep the strictly validated source pack clean.
    raise SystemExit(main())
