"""Offline project installer and diagnostics for the AEO skills and stdio server."""

import sys

if sys.version_info < (3, 12):
    sys.exit(
        f"aeo_universal_setup needs Python 3.12 or newer (found {sys.version_info.major}.{sys.version_info.minor})"
    )

import argparse
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib
from urllib.parse import unquote


CONFIGS = {
    "claude": ".mcp.json",
    "grok": ".grok/config.toml",
    "codex": ".codex/config.toml",
    "antigravity": ".agents/mcp_config.json",
    "cursor": ".cursor/mcp.json",
    "kimi": ".kimi-code/mcp.json",
}
GLOBAL_AGY = ".gemini/config/mcp_config.json"
SKILLS = {
    "claude": ".claude/skills",
    "grok": ".grok/skills",
    "codex": ".agents/skills",
    "antigravity": ".agents/skills",
    "cursor": ".agents/skills",
    "kimi": ".kimi-code/skills",
}
SERVER = "geo_seo"
COMMAND = "geo-seo-mcp"
COMMAND_ALIASES = (COMMAND, "geo-seo-kit-mcp", "parapro-aeo-mcp")
_COMMAND_ALIAS_BASES = frozenset(name + ext for name in COMMAND_ALIASES for ext in ("", ".exe"))
TOOL = re.compile(r"[a-zA-Z0-9_-]{1,64}")
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class Problem(Exception):
    """A diagnostic safe to print without including configuration values."""


def require(condition, message):
    if not condition:
        raise Problem(message)


def checked(path):
    """Reject redirection via symlinks or Windows junctions, even dangling ones."""
    is_junc = getattr(path, "is_junction", lambda: False)
    if path.is_symlink() or is_junc():
        raise Problem(f"{path}: refusing linked path (pass the real path)")
    return path


def root_dir(path):
    path = Path(os.path.realpath(path))
    require(not path.exists() or path.is_dir(), f"{path}: expected directory")
    return path


def under(root, relative):
    path = root
    for part in Path(relative).parts:
        require(not path.exists() or path.is_dir(), f"{path}: expected directory")
        path = checked(path / part)
    return path


def existing(path):
    checked(path)
    if not path.exists():
        return None
    require(path.is_file(), f"{path}: expected regular file")
    return path.read_bytes()


def _write_temp(parent, prefix, data, mode):
    fd, path_str = tempfile.mkstemp(dir=parent, prefix=prefix)
    try:
        try:
            stream = os.fdopen(fd, "wb")
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(path_str, mode)
    except BaseException:
        Path(path_str).unlink(missing_ok=True)
        raise
    return path_str


def _safe_print(text, *, file=None):
    stream = sys.stdout if file is None else file
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        print(text, file=stream)
    except UnicodeEncodeError:
        safe = text.encode(encoding, errors="backslashreplace").decode(encoding, errors="replace")
        print(safe, file=stream)


@dataclass
class Change:
    path: Path
    before: bytes | None
    after: bytes
    mode: int = 0o600
    backup: bool = False

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = _write_temp(self.path.parent, ".aeo-", self.after, self.mode)
        bak_path = None
        rtmp = None
        keep_rtmp = False
        bak_created = False
        bak_overwritten = False
        primary_replaced = False
        try:
            require(existing(self.path) == self.before,
                    f"{self.path}: file changed during setup")
            if self.backup and self.before is not None:
                bak_path = self.path.with_name(self.path.name + ".aeo-bak")
                prior_bak = existing(bak_path)
                if prior_bak != self.before:
                    if prior_bak is not None:
                        prior_mode = bak_path.stat().st_mode & 0o777
                        rtmp = _write_temp(self.path.parent, ".aeo-bak-restore-", prior_bak, prior_mode)
                    btmp = _write_temp(self.path.parent, ".aeo-bak-", self.before, self.mode)
                    try:
                        os.replace(btmp, bak_path)
                        if prior_bak is None:
                            bak_created = True
                        else:
                            bak_overwritten = True
                    finally:
                        Path(btmp).unlink(missing_ok=True)
            os.replace(temporary, self.path)
            primary_replaced = True
            return bak_path if (bak_created or bak_overwritten) else None
        except BaseException as exc:
            if not primary_replaced and bak_path is not None:
                try:
                    current_bak = existing(bak_path)
                except (Problem, OSError):
                    current_bak = None
                if bak_created and current_bak == self.before:
                    bak_path.unlink(missing_ok=True)
                elif bak_overwritten and rtmp is not None and current_bak == self.before:
                    try:
                        os.replace(rtmp, bak_path)
                        rtmp = None
                    except OSError as restore_exc:
                        keep_rtmp = True
                        raise Problem(
                            f"{self.path}: write failed and prior backup could not be restored "
                            f"(prior backup preserved at {rtmp})"
                        ) from (restore_exc if isinstance(exc, Problem) else exc)
            raise
        finally:
            Path(temporary).unlink(missing_ok=True)
            if rtmp is not None and not keep_rtmp:
                Path(rtmp).unlink(missing_ok=True)


def execute(plan, apply, *, next_steps=()):
    # Materialize first so a late validation failure cannot cause a partial install.
    changes = list(plan)
    print("APPLY" if apply else "DRY RUN (no writes)")
    report = {
        "mode": "apply" if apply else "dry_run",
        "created": [],
        "merged": [],
        "unchanged": [],
        "failed": [],
        "backups": [],
    }
    written = []
    for change in changes:
        if change.before == change.after:
            report["unchanged"].append(str(change.path))
            print("unchanged", change.path)
        else:
            action = "create" if change.before is None else "merge"
            try:
                bak = change.write() if apply else None
            except (Problem, OSError):
                report["failed"].append(str(change.path))
                _safe_print(
                    f"Summary: Created={len(report['created'])} Merged={len(report['merged'])} "
                    f"Unchanged={len(report['unchanged'])} Failed={len(report['failed'])} "
                    f"Backups={len(report['backups'])}",
                    file=sys.stderr,
                )
                _safe_print(
                    f"RECOVERY: partial install stopped at {change.path} "
                    f"({len(written)} file(s) already written).",
                    file=sys.stderr,
                )
                if report["backups"]:
                    _safe_print(
                        "RECOVERY: prior configs backed up at: " + ", ".join(report["backups"]),
                        file=sys.stderr,
                    )
                _safe_print(
                    "RECOVERY: fix the error and re-run with --apply (safe to retry), "
                    "or restore prior configs from *.aeo-bak.",
                    file=sys.stderr,
                )
                raise
            bucket = "created" if action == "create" else "merged"
            report[bucket].append(str(change.path))
            if apply:
                written.append(str(change.path))
            print(action, change.path)
            if bak is not None:
                report["backups"].append(str(bak))
                print("backup", bak)
    print(
        f"Summary: Created={len(report['created'])} Merged={len(report['merged'])} "
        f"Unchanged={len(report['unchanged'])} Failed=0 Backups={len(report['backups'])}"
    )
    if not apply:
        print("Nothing written; re-run with --apply to write changes.")
    else:
        for step in next_steps:
            _safe_print(f"Next: {step}")
    return report


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def reject_constant(_):
    raise Problem("invalid JSON numeric constant")


def parse(text, toml=False):
    try:
        data = (tomllib.loads(text) if toml else
                json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant))
    except (ValueError, RecursionError):
        hint = (
            "invalid TOML (check syntax; file was not modified)"
            if toml
            else "invalid JSON (check syntax or remove comments; file was not modified)"
        )
        raise Problem(hint) from None
    require(isinstance(data, dict), "expected a top-level object")
    return data


def servers_of(data, toml):
    key = "mcp_servers" if toml else "mcpServers"
    servers = data.get(key, {})
    require(isinstance(servers, dict), f"expected a mapping for {key}")
    return servers


def entry_for(platform, command=COMMAND):
    entry = {"command": command, "args": []}
    if platform in ("claude", "cursor"):
        entry["type"] = "stdio"
    return entry


def _is_aeo_command(value, expected=COMMAND):
    if not isinstance(value, str) or not value.strip():
        return False
    if value == expected:
        return True
    if expected == COMMAND:
        if value in COMMAND_ALIASES:
            return True
        if os.path.isabs(value):
            return os.path.basename(value).lower() in _COMMAND_ALIAS_BASES
    return False


def compatible(entry, command=COMMAND):
    if (not isinstance(entry, dict) or entry.get("type", "stdio") != "stdio"
            or any(k in entry for k in ("url", "serverUrl", "httpUrl", "sseUrl"))):
        return False
    cmd = entry.get("command")
    args = entry.get("args", [])
    if _is_aeo_command(cmd, command) and args == []:
        return True
    if command != COMMAND or not isinstance(cmd, str):
        return False
    executable = os.path.basename(cmd).lower() if os.path.isabs(cmd) else cmd
    return (executable in ("uvx", "uvx.exe") and entry.get("env", {}) == {}
            and args in (["geo-seo-kit-mcp"], ["geo-seo-kit-mcp==1.1.0"]))


def _validate_command(command):
    if not isinstance(command, str) or not command.strip() or "\n" in command or "\r" in command:
        raise Problem("invalid --command value")
    try:
        command.encode("utf-8")
    except UnicodeEncodeError:
        raise Problem("invalid --command value") from None
    return command


def _toml_string(value):
    # TOML basic strings allow UTF-8 directly and forbid UTF-16 surrogate pairs and bare U+007F.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Problem("invalid Unicode surrogate in command") from None
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _equal_toml_values(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        return (math.isnan(left) and math.isnan(right)) or left == right
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal_toml_values(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal_toml_values(a, b) for a, b in zip(left, right))
    return left == right


def merge_toml(text, servers, command=COMMAND):
    # Preserve all existing text, including comments, quoted keys and TOML dates.
    crlf = "\x0d\x0a"
    nl = crlf if crlf in text else "\n"
    encoded_cmd = _toml_string(command)
    addition = nl.join([f"[mcp_servers.{SERVER}]", f"command = {encoded_cmd}", "args = []", ""])
    candidate = text + (nl if text else "") + addition
    try:
        parsed = tomllib.loads(candidate)
        if _equal_toml_values(parsed.get("mcp_servers", {}).get(SERVER), entry_for("codex", command)):
            return candidate
    except tomllib.TOMLDecodeError:
        pass
    # An inline table is sealed. Only insert at a parsed mcp_servers boundary.
    item = f"{SERVER} = {{ command = {encoded_cmd}, args = [] }}"
    for match in re.finditer("}", text):
        i = match.start()
        try:
            prefix = tomllib.loads(text[:i + 1])
            if not _equal_toml_values(prefix.get("mcp_servers"), servers):
                continue
            candidate = text[:i] + (", " if servers else "") + item + text[i:]
            if _equal_toml_values(
                tomllib.loads(candidate)["mcp_servers"],
                {**servers, SERVER: entry_for("codex", command)},
            ):
                return candidate
        except tomllib.TOMLDecodeError:
            continue
    raise Problem(f"cannot safely extend mcp_servers (add [mcp_servers.{SERVER}] manually; see COMPATIBILITY_MATRIX.md)")


def merge_json(text, data, entry):
    if not data:
        return json.dumps({"mcpServers": {SERVER: entry}}, indent=2) + "\n"
    # Insert one member without re-serializing unrelated values (e.g. exact decimals).
    start = text.index("{") + 1
    if "mcpServers" not in data:
        member = '"mcpServers": ' + json.dumps({SERVER: entry})
        comma = ","
    else:
        decoder = json.JSONDecoder()
        pos = start
        while True:  # Input has already passed strict parsing and key uniqueness.
            pos += len(text[pos:]) - len(text[pos:].lstrip())
            key, pos = decoder.raw_decode(text, pos)
            pos = text.index(":", pos) + 1
            if key == "mcpServers":
                start = text.index("{", pos) + 1
                break
            pos += len(text[pos:]) - len(text[pos:].lstrip())
            _, pos = decoder.raw_decode(text, pos)
            pos = text.index(",", pos) + 1
        member = json.dumps(SERVER) + ": " + json.dumps(entry)
        comma = "," if data["mcpServers"] else ""
    return text[:start] + member + comma + text[start:]


def config_plan(root, platforms, global_agy, command=COMMAND):
    if command != COMMAND:
        _validate_command(command)
    for platform in platforms:
        rel = GLOBAL_AGY if global_agy and platform == "antigravity" else CONFIGS[platform]
        path = under(root, rel)
        before = existing(path)
        toml = path.suffix == ".toml"
        entry = entry_for(platform, command)
        try:
            text = before.decode("utf-8-sig") if before is not None else ("" if toml else "{}")
            data = parse(text, toml)
            servers = servers_of(data, toml)
            if SERVER in servers:
                require(
                    compatible(servers[SERVER], command),
                    f'conflict with existing {SERVER} server (remove or rename the existing "{SERVER}" entry, or skip this platform)',
                )
                after = before
            else:
                merged = merge_toml(text, servers, command) if toml else merge_json(text, data, entry)
                result = servers_of(parse(merged, toml), toml)
                require(result.get(SERVER) == entry and result.keys() == servers.keys() | {SERVER},
                        "could not safely merge servers")
                after = merged.encode("utf-8")
        except Problem as exc:
            raise Problem(f"{path}: {exc}") from None
        mode = path.stat().st_mode & 0o777 if before is not None else 0o600
        yield Change(path, before, after, mode, backup=True)


def _trailing_yaml_comment_ok(rest):
    return not rest or re.fullmatch(r"[ \t]+#.*", rest) is not None


def scalar(value, *, require_string):
    """Read the flat YAML string subset used by the AEO pack."""
    if value.startswith('"'):
        try:
            parsed, end = json.JSONDecoder().raw_decode(value)
        except ValueError:
            raise Problem("malformed quoted YAML string") from None
        require(isinstance(parsed, str) and _trailing_yaml_comment_ok(value[end:]),
                "malformed quoted YAML string")
        return parsed
    if value.startswith("'"):
        match = re.match(r"'((?:[^']|'')*)'(.*)", value)
        require(match is not None and _trailing_yaml_comment_ok(match.group(2)),
                "malformed quoted YAML string")
        return match.group(1).replace("''", "'")
    value = re.split(r"\s+#", value, maxsplit=1)[0]
    if require_string:
        require(not re.fullmatch(r"(?i:null|true|false|~|[-+]?\d+(?:\.\d+)?)", value),
                "name and description must be strings")
    require(value and value[0] not in "!&*#{}[]|>@%`," and not value.startswith(("- ", "? "))
            and value not in ("-", "?")
            and not re.search(r":(?:\s|$)", value), "unsupported YAML scalar")
    return value


def _iter_json_fences(lines):
    fence_char = None
    fence_len = 0
    buf = []
    for line in lines:
        if fence_char is None:
            m = re.match(r"^[ \t]*(`{3,}|~{3,})[ \t]*json[ \t]*$", line)
            if m:
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                buf = []
        else:
            close_pat = rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$"
            if re.match(close_pat, line):
                yield "\n".join(buf)
                fence_char = None
                fence_len = 0
                buf = []
            else:
                buf.append(line)


def validate_skill(path, content):
    lines = content.decode("utf-8-sig").splitlines()
    require(b"\0" not in content, "unexpected null byte in SKILL.md")
    require(lines and lines[0] == "---" and "---" in lines[1:], "missing YAML frontmatter")
    end = lines.index("---", 1)
    fields = {}
    i = 1
    while i < end:
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z][\w-]*):[ ]+(.*)", line)
        require(match, "unsupported YAML frontmatter field")
        key, value = match.groups()
        require(key not in fields, "duplicate YAML frontmatter field")
        value = value.strip()
        if re.fullmatch(r"[|>][-+]?", value):
            start = i
            indent = None
            while i < end and (lines[i].startswith(" ") or not lines[i].strip()):
                if lines[i].strip():
                    spaces = len(lines[i]) - len(lines[i].lstrip(" "))
                    if indent is None:
                        indent = spaces
                    require(spaces >= indent, "invalid YAML block indentation")
                i += 1
            value = "\n".join(lines[start:i]).strip()
        else:
            value = scalar(value, require_string=key in ("name", "description"))
        fields[key] = value
    name = fields.get("name", "")
    require(len(name) <= 64 and SKILL_NAME.fullmatch(name) and name == path.parent.name,
            "invalid or mismatched skill name")
    description = fields.get("description", "")
    require(description.strip() and len(description) <= 1024, "invalid skill description")
    require(any(line.strip() for line in lines[end + 1:]), "missing skill instructions")
    # Inspect the pack's fenced tools/call examples without executing instructions.
    for block in _iter_json_fences(lines[end + 1:]):
        if '"arguments"' not in block and '"tools/call"' not in block:
            continue
        example = parse(block)
        if example.get("method") == "tools/call":
            params = example.get("params")
            if isinstance(params, dict) and "name" in params:
                check_tools([params["name"]], SERVER)
        elif "arguments" in example and "name" in example:
            check_tools([example["name"]], SERVER)


def skill_dirs(base):
    require(base.is_dir(), f"{base}: expected skills directory")
    for directory in sorted(base.iterdir()):
        if directory.name == "__pycache__" or directory.name.startswith("."):
            continue
        checked(directory)
        if directory.is_dir():
            yield directory


def files_in(directory):
    for file in sorted(directory.iterdir()):
        if file.name == "__pycache__" or file.name.startswith(".") or file.suffix.lower() in (".pyc", ".pyo"):
            continue
        checked(file)
        if file.is_dir():
            yield from files_in(file)
        else:
            require(file.is_file(), f"{file}: expected regular file")
            yield file


def skill_plan(source, root, platforms):
    if not (source / "SKILL.md").exists() and (source / "skills").is_dir() and not (
            source / "skills" / "SKILL.md").is_file():
        source = checked(source / "skills")
    dirs = [source] if (source / "SKILL.md").is_file() else list(skill_dirs(source))
    require(dirs, "no skills found")
    destinations = list(dict.fromkeys(SKILLS[p] for p in platforms))
    for directory in dirs:
        manifest = directory / "SKILL.md"
        raw = existing(manifest)
        require(raw is not None, f"{manifest}: missing SKILL.md")
        try:
            validate_skill(manifest, raw)
        except Problem as exc:
            raise Problem(f"{manifest}: {exc}") from None
        for file in files_in(directory):
            content = raw if file == manifest else file.read_bytes()
            for base in destinations:
                dest = under(root, Path(base) / directory.name / file.relative_to(directory))
                require(not dest.is_relative_to(directory), "target is inside source skill")
                prior = existing(dest)
                require(
                    prior is None or prior == content,
                    f"{dest}: skill file conflict (destination differs from the pack; delete it to reinstall or keep your edit)",
                )
                yield Change(dest, prior, content, file.stat().st_mode & 0o777)


# Only report the file and problem class. A key, command line or parser exception
# can itself contain credentials.
SENSITIVE_KEY = re.compile(
    r"(?!.*_env(?:_var)?$)(?:api[_-]?key|access[_-]?key|password|passwd|pass(?![a-z])|"
    r"token(?![a-z])|secret|authorization|(?:^|[_-])auth(?![a-z])|"
    r"private[_-]?key|credentials?|cookies?|signature)(?:[_-][a-z0-9_-]*|[0-9]*$)", re.I)
REFERENCE = re.compile(
    r"(?:(?:Bearer|Basic)\s+)?(?:\$\{(?:env:)?[\w.-]+\}|\$[A-Z_][A-Z0-9_]*|%[\w]+%)"
)
LITERAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|://[^/\s@]+:[^/\s@]+@"
    r"|\b(?:gh[pousr]_|github_pat_|sk[-_]|xox[baprs]-|AIza|AKIA|ASIA)[\w-]{12,}"
    r"|\b(?:Bearer|Basic)\s+[a-z0-9._~+/=-]+"
    r"|(?:api[_-]?key|password|passwd|\bpass|token|secret|authorization|\bauth|signature)\s*[:=]\s*(?![\s$%])\S+",
    re.I)
NONSECRET_NUMERIC_KEY = re.compile(
    r"^(?:(?:max|min|default|target|prompt|context|output|input|response|total|cached)[_-])*"
    r"token(?:s|[_-](?:limit|budget|count|window|size|cap|quota|max|min|ttl|timeout))$",
    re.I,
)
AUTH_CLI_CONTEXT = {"-u", "--user", "--username", "--host", "-h", "mysql", "psql", "redis-cli", "mongo", "mongosh"}


def _has_auth_cli_context(items):
    for item in items:
        if not isinstance(item, str):
            continue
        low = item.lower()
        if low in AUTH_CLI_CONTEXT or low.startswith(("--user=", "--username=", "--host=")):
            return True
    return False


def secret(value, key=""):
    if isinstance(value, dict):
        return any(secret(v, k) for k, v in value.items())
    if isinstance(value, list):
        auth_ctx = _has_auth_cli_context(value)
        previous = key
        for item in value:
            if previous == "-p" and auth_ctx and isinstance(item, str):
                data = unquote(item).strip()
                if data and not data.isdigit() and not REFERENCE.fullmatch(data):
                    return True
            if secret(item, previous):
                return True
            previous = item if isinstance(item, str) and item.startswith("-") else key
        return False
    if isinstance(value, (bool, type(None))) or value == "":
        return False
    if isinstance(value, (int, float)) and NONSECRET_NUMERIC_KEY.fullmatch(key):
        return False
    data = unquote(str(value)).strip()
    if REFERENCE.fullmatch(data):
        return False
    return bool(SENSITIVE_KEY.search(key) or LITERAL.search(data))


def safe_tool(name, server=None):
    return (isinstance(name, str) and TOOL.fullmatch(name) is not None
            and (server is None or TOOL.fullmatch(f"mcp_{server}_{name}") is not None))


def tool_names(value):
    if isinstance(value, dict):
        return list(value)
    require(isinstance(value, list), "invalid tool list")
    return [item.get("name") if isinstance(item, dict) else item for item in value]


def check_tools(value, server=None):
    require(all(safe_tool(name, server) for name in tool_names(value)),
            "unsafe tool name or overlong qualified name")


def check_config(data, toml, platform, command=COMMAND):
    key = "mcp_servers" if toml else "mcpServers"
    require(key in data or (toml and "mcpServers" not in data), f"missing {key}")
    servers = servers_of(data, toml)
    if "tools" in data:
        check_tools(data["tools"])
    for name, spec in servers.items():
        require(isinstance(spec, dict), "invalid server entry")
        if platform == "antigravity":
            require(safe_tool("x", name), "unsafe MCP server name for qualified tools")
        if name == SERVER:
            require(compatible(spec, command), "unexpected aeo server definition")
        if "command" in spec:
            require(isinstance(spec["command"], str) and spec["command"].strip(),
                    "invalid server command")
            args = spec.get("args", [])
            require(isinstance(args, list) and all(isinstance(s, str) for s in args),
                    "invalid command arguments")
        elif not any(isinstance(spec.get(k), str) and spec[k].strip()
                     for k in ("url", "serverUrl", "httpUrl", "sseUrl")):
            raise Problem("missing server command or endpoint")
        for field in ("tools", "enabledTools", "disabledTools", "enabled_tools",
                      "disabled_tools", "allowed_tools", "excluded_tools", "tool_names"):
            if field in spec:
                check_tools(spec[field], name if platform == "antigravity" else None)


def _toml_comment(line):
    in_quote = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_quote == '"' and ch == "\\":
            escaped = True
            continue
        if ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None:
            return line[idx + 1:]
    return ""


def _command_path_warning(cmd=COMMAND):
    if os.path.isabs(cmd):
        resolved = cmd if (os.path.isfile(cmd) and (os.name == "nt" or os.access(cmd, os.X_OK))) else None
    else:
        resolved = shutil.which(cmd)
    if resolved is None:
        display_cmd = "<redacted command>" if secret(cmd) else cmd
        return (
            f"WARN {display_cmd} not found on PATH: run "
            '"python -m pip install geo-seo-kit-mcp==1.1.0" in the environment your client launches, '
            "or register an absolute path with --command."
        )
    return None


def _next_steps_for(platforms, command=COMMAND):
    steps = []
    if "claude" in platforms:
        steps.append("Claude Code: approve the project MCP server on first open, then run `claude mcp list`.")
    if "grok" in platforms:
        steps.append("Grok CLI: run `grok --trust mcp doctor geo_seo` (first time in a project) to verify stdio connectivity.")
    if "codex" in platforms:
        steps.append("Codex CLI: ensure this project is trusted so `.codex/config.toml` loads, then run `codex mcp list`.")
    if "antigravity" in platforms:
        steps.append("Antigravity CLI: restart session or run `/mcp` and `/skills` (or `agy mcp list`).")
    if "cursor" in platforms:
        steps.append("Cursor: restart or open Settings -> MCP to enable the `geo_seo` server.")
    if "kimi" in platforms:
        steps.append("Kimi Code: start a new session for MCP, then run `/mcp`; skill changes reload automatically.")
    warn = _command_path_warning(command)
    if warn:
        steps.append(warn)
    return steps


def doctor(root, capture, command=COMMAND):
    if command != COMMAND:
        _validate_command(command)
    errors = []
    notes = []
    warnings = []
    aeo_commands = []
    count = 0

    def inspect(path, operation):
        nonlocal count
        count += 1
        try:
            operation()
        except Problem as exc:
            errors.append(f"{path}: {exc}")
        except (OSError, UnicodeError, RecursionError):
            errors.append(f"{path}: cannot read file or invalid encoding")

    def config(path, platform):
        nonlocal count
        toml = path.suffix == ".toml"
        content = existing(path)
        require(content is not None, "missing configuration")
        raw = content.decode("utf-8-sig")
        data = parse(raw, toml)
        if platform == "plugin" and "mcpServers" not in data:
            # A skills-only plugin has no server configuration to diagnose.
            count -= 1
            return
        if secret(data) or (toml and any(LITERAL.search(_toml_comment(line)) for line in raw.splitlines())):
            errors.append(f"{path}: possible literal secret (value withheld)")
        check_config(data, toml, platform, command)
        servers = servers_of(data, toml)
        if SERVER in servers and isinstance(servers[SERVER], dict):
            cmd = servers[SERVER].get("command")
            if isinstance(cmd, str):
                aeo_commands.append(cmd)

    def skill(path):
        raw = existing(path)
        require(raw is not None, "missing SKILL.md")
        managed = path.parent.name.startswith(("aeo-", "setup-"))
        try:
            validate_skill(path, raw)
        except Problem as exc:
            if not managed and "unsupported YAML frontmatter" in str(exc):
                notes.append(f"NOTE {path}: unsupported frontmatter (not an AEO skill)")
                return
            raise

    def tools(path):
        raw = existing(path)
        require(raw is not None, "missing tools/list capture")
        data = parse(raw.decode("utf-8-sig"))
        result = data.get("result", data)
        require(isinstance(result, dict) and isinstance(result.get("tools"), list),
                "expected a tools/list result")
        require(all(isinstance(t, dict) for t in result["tools"]), "invalid tool entry")
        check_tools(result["tools"], SERVER)

    require(root.is_dir(), f"{root}: project directory does not exist")
    saw_mcp_config = False
    for platform, rel in [
        *CONFIGS.items(), ("antigravity", GLOBAL_AGY), ("plugin", ".claude-plugin/plugin.json")
    ]:
        try:
            path = under(root, rel)
        except Problem as exc:
            errors.append(str(exc))
            continue
        if path.exists():
            saw_mcp_config = True
            inspect(path, lambda p=path, pl=platform: config(p, pl))
    for rel in dict.fromkeys([*SKILLS.values(), ".cursor/skills"]):
        try:
            base = under(root, rel)
        except Problem as exc:
            errors.append(str(exc))
            continue
        if not base.exists():
            continue
        if not base.is_dir():
            errors.append(f"{base}: expected skills directory")
            continue
        for directory in sorted(base.iterdir()):
            try:
                checked(directory)
            except Problem as exc:
                errors.append(str(exc))
                continue
            if directory.is_dir() and not directory.name.startswith("."):
                path = directory / "SKILL.md"
                inspect(path, lambda p=path: skill(p))
    if not count:
        errors.append("no supported config or skills found")
    if capture:
        inspect(capture, lambda: tools(capture))
    commands_to_check = aeo_commands or ([command] if (saw_mcp_config or command != COMMAND) else [])
    for cmd in dict.fromkeys(commands_to_check):
        warn = _command_path_warning(cmd)
        if warn:
            warnings.append(warn)
    for note in notes:
        _safe_print(note)
    for warn in warnings:
        _safe_print(warn, file=sys.stderr)
    for error in errors:
        _safe_print(f"ERROR {error}", file=sys.stderr)
    print(f"doctor: {count} files checked, {len(errors)} errors")
    print("Note: offline doctor checks file structure only; confirm server startup and client trust in your AI client.")
    return int(bool(errors))


def parser():
    cli = argparse.ArgumentParser(prog="geo-seo-setup", description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="action", required=True)
    for name, description in (("generate", "Merge the AEO stdio registration"),
                              ("install-skills", "Install validated project skills")):
        sub = commands.add_parser(name, help=description, allow_abbrev=False)
        sub.add_argument("--platform", choices=[*CONFIGS, "all"], required=True)
        if name == "generate":
            sub.add_argument("--project-dir", "--target-dir", dest="project_dir", required=True, type=Path)
            sub.add_argument("--antigravity-global", action="store_true",
                             help="Stage .gemini/config/mcp_config.json under the supplied root")
            sub.add_argument("--command", default=COMMAND,
                             help=f"MCP executable name or absolute path (default: {COMMAND})")
        else:
            sub.add_argument("--skills-src", required=True, type=Path)
            sub.add_argument("--target-dir", "--project-dir", dest="target_dir", required=True, type=Path)
        mode = sub.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help="Write the previewed changes")
        mode.add_argument("--dry-run", action="store_true", help="Preview only (default)")
    check = commands.add_parser("doctor", help="Check installed files offline", allow_abbrev=False)
    check.add_argument("--project-dir", "--target-dir", dest="project_dir", default=Path.cwd(), type=Path)
    check.add_argument("--tools-list", type=Path, help="Saved AEO MCP tools/list JSON response")
    check.add_argument("--command", default=COMMAND,
                       help=f"Expected MCP executable name or absolute path (default: {COMMAND})")
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.action == "doctor":
            return doctor(root_dir(args.project_dir), args.tools_list, args.command)
        platforms = list(CONFIGS) if args.platform == "all" else [args.platform]
        if args.action == "generate":
            if args.antigravity_global and "antigravity" not in platforms:
                cli.error("--antigravity-global requires --platform antigravity or all")
            _validate_command(args.command)
            display_cmd = "<redacted command>" if secret(args.command) else args.command
            _safe_print(f"stdio {SERVER}: {display_cmd} (no arguments)")
            plan = config_plan(root_dir(args.project_dir), platforms, args.antigravity_global, args.command)
            next_steps = _next_steps_for(platforms, args.command)
        else:
            plan = skill_plan(root_dir(args.skills_src), root_dir(args.target_dir), platforms)
            next_steps = ["Run `geo-seo-setup doctor --project-dir <dir>` to verify installed skills and configs."]
        execute(plan, args.apply, next_steps=next_steps)
        return 0
    except Problem as exc:
        print(f"ERROR {exc}", file=sys.stderr)
    except (UnicodeError, RecursionError):
        print("ERROR invalid UTF-8 or excessive nesting", file=sys.stderr)
    except OSError as exc:
        print(f"ERROR {exc.strerror or 'file operation failed'}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
