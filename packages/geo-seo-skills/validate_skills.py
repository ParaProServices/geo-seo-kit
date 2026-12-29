"""Offline release checks for this pack's deliberately narrow YAML and Markdown formats."""

import argparse
import hashlib
import html
import io
import json
import os
import posixpath
import re
import shlex
import stat
import sys
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
SUITE = "aeo-audit-suite"
SPECIALISTS = {
    "aeo-extractability-audit": (("lint",), ("aeo_lint_html",)),
    "aeo-claim-consistency": (("claims",), ("aeo_check_brand_claims",)),
    "aeo-llm-hallucination-audit": (("accuracy",), ("aeo_audit_llm_accuracy",)),
    "aeo-source-freshness-watch": (("freshness",), ("aeo_check_source_freshness",)),
    "aeo-citation-outreach-ops": (("tracker", "sov"), ("aeo_check_brand_claims",)),
    "aeo-web-credibility-trust": (("credibility",), ("aeo_audit_web_credibility",)),
    "aeo-recursive-buyer-panel": (("buyer-panel",), ("aeo_audit_buyer_panel",)),
    "aeo-md-parity": (("md-parity",), ("aeo_check_md_parity",)),
    "aeo-schema-audit": (("schema-audit",), ("aeo_audit_schema",)),
    "aeo-bot-logs": (("bot-logs",), ("aeo_analyze_bot_logs",)),
    "aeo-brand-audit": (("brand-audit",), ("aeo_score_brand_audit", "aeo_diff_brand_audits")),
    "aeo-gsc-analytics": (
        ("gsc", "join-gsc", "link-graph", "prioritize", "attribution", "cwv"),
        ("aeo_mine_gsc_queries", "aeo_join_gsc_ai", "aeo_analyze_link_graph",
         "aeo_prioritize_findings", "aeo_attribute_ai_traffic"),
    ),
    "aeo-ci-gate": (("ci-gate", "nextjs-scaffold"), ("aeo_lint_html",)),
}
SKILLS = (SUITE, *SPECIALISTS)
EXAMPLE_FIELDS = {
    "aeo_audit_buyer_panel": {"mode", "panel"},
    "aeo_audit_web_credibility": {"pages"},
    "aeo_lint_html": {"html"},
    "aeo_check_brand_claims": {"content", "facts"},
    "aeo_audit_llm_accuracy": {"answer", "rules"},
    "aeo_check_md_parity": {"html", "markdown", "canonical_url", "header_mode"},
    "aeo_audit_schema": {"jsonld"},
    "aeo_analyze_bot_logs": {"lines"},
    "aeo_score_brand_audit": {"brand", "brand_hosts", "answers"},
    "aeo_diff_brand_audits": {"brand", "baseline_prompts", "current_prompts"},
    "aeo_mine_gsc_queries": {"rows"},
    "aeo_join_gsc_ai": {"gsc_rows", "ai_prompts"},
    "aeo_analyze_link_graph": {"pages", "root_url"},
    "aeo_prioritize_findings": {"orphan_urls", "top_n"},
    "aeo_attribute_ai_traffic": {"referrals"},
}
FACT_KEYS = {"canonical_name", "launch_status", "forbidden_mischaracterizations"}
RULE_LIST_KEYS = {"forbidden_claims", "required_claims", "legal_risks", "sources"}
RULE_KEYS = RULE_LIST_KEYS | {"require_citation"}
HTTPS_URL = re.compile(r"^https://[^/\s?#]+(?:[/?#][^\s]*)?$")
SECTIONS = ("When to use", "Inputs", "CLI", "MCP", "Workflow", "Verification",
            "Failure modes", "Guardrails", "Output")
FILES = {"__init__.py", "install.py", "validate_skills.py", *(f"skills/{name}/SKILL.md" for name in SKILLS)}
if not __package__:
    FILES.update({"pyproject.toml", "MANIFEST.in", "README.md", "LICENSE", "fixtures/plugin_eval.json",
                  "test_validate_skills.py", "validate_plugin.py", "test_plugin_and_hooks.py"})
OPTIONAL_ROOT_FILES = {".gitignore", ".gitattributes"}
OPTIONAL_ROOT_DIRS = {".git", ".github"}
EGG_INFO = "geo_seo_skills.egg-info"
DIST_METADATA = {
    "PKG-INFO", "setup.cfg", f"{EGG_INFO}/PKG-INFO", f"{EGG_INFO}/SOURCES.txt",
    f"{EGG_INFO}/dependency_links.txt", f"{EGG_INFO}/entry_points.txt", f"{EGG_INFO}/top_level.txt",
}

# Populated only by external pre-release checks; never ship real blocked digests.
BLOCKED = {}
SENSITIVE = re.compile(
    r"[\w.+%-]+@[\w.-]+\.[a-z]{2,}|mailto[:]"
    r"|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|(?:gh[pousr]_|github_pat_|sk[-_]|xox[baprs]-|AIza|AKIA|ASIA)[\w-]{12,}"
    r"|\bbearer\s+[\w.~+/-]{8,}"
    r"|(?:password|passwd|api[_-]?key|token|secret|authorization)['\"]?\s*[:=]\s*['\"]?[^\s'\",}]+"
    r"|://[^/\s]+:[^/\s]+@|[A-Z]:[\\/]Users[\\/]",
    re.I,
)


def is_linked(path):
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if is_junction is not None:
        return bool(is_junction())
    if os.name == "nt" and isinstance(path, os.PathLike):
        try:
            st = os.lstat(path)
        except OSError:
            return False
        attrs = getattr(st, "st_file_attributes", 0)
        if not (attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            return False
        tag = getattr(st, "st_reparse_tag", None)
        if tag is None:
            return True
        return tag in (
            getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
            getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
        )
    return False


MAX_TEXT_LEN = 1_000_000
MAX_TERM_LEN = 200
MAX_URL_LEN = 4096
MAX_ARRAY_ITEMS = 64


def _non_empty_str(value, max_len=MAX_TEXT_LEN):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= max_len


def _str_list(value, pattern=None, *, max_len=MAX_TERM_LEN, max_items=MAX_ARRAY_ITEMS):
    return (
        isinstance(value, list)
        and len(value) <= max_items
        and all(
            _non_empty_str(item, max_len=max_len)
            and (pattern is None or bool(pattern.fullmatch(item)))
            for item in value
        )
    )


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(token):
    raise ValueError(f"Non-standard JSON constant: {token}")


def _fence_open(line):
    match = re.match(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
    if not match:
        return None
    marker, info = match.group(1), match.group(2)
    if marker[0] == "`" and "`" in info:
        return None
    return marker[0], len(marker)


def _fence_close(line, char, length):
    return bool(re.match(rf"^[ ]{{0,3}}{re.escape(char)}{{{length},}}[ \t]*$", line.rstrip("\r\n")))


def _strip_fenced_code(text):
    out = []
    fence = None
    for line in text.splitlines(keepends=True):
        if fence is None:
            opened = _fence_open(line)
            if opened is not None:
                fence = opened
                continue
            out.append(line)
        elif _fence_close(line, *fence):
            fence = None
    return "".join(out)


def leaks(value):
    normalized = unicodedata.normalize("NFKC", html.unescape(unquote(value))).casefold()
    if SENSITIVE.search(normalized):
        return True
    letters = re.sub("[^a-z]", "", normalized).encode("ascii")
    return any(hashlib.sha256(letters[i:i+n]).hexdigest() in hashes
               for n, hashes in BLOCKED.items() for i in range(len(letters) - n + 1))


def _code_blocks(text):
    """Yield fenced examples with language and first content line number."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        if fence is None:
            fence = _fence_open(line)
            if fence:
                info = line.strip()[fence[1]:].strip().lower()
                language = info.split()[0] if info else ""
                start = number + 1
                lines = []
        elif _fence_close(line, *fence):
            yield language, start, "\n".join(lines)
            fence = None
        else:
            lines.append(line)
    if fence:
        raise ValueError("unclosed code block")


def _request(sample, *, allow_other_json=False):
    request = json.loads(sample, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_json_constant)
    if allow_other_json and isinstance(request, dict) and not ({"name", "arguments"} & request.keys()):
        return None  # e.g. the site verification pack's Search Console request body
    if (not isinstance(request, dict) or set(request) != {"name", "arguments"}
            or not isinstance(request["name"], str) or not isinstance(request["arguments"], dict)):
        raise ValueError("expected tools/call name and arguments")
    return request["name"], request["arguments"]


def check_example(tool, section):
    """Check the pack's expected tools and example fields without requiring the MCP package."""
    expected = (tool,) if isinstance(tool, str) else tool
    try:
        requests = [_request(body) for lang, _, body in _code_blocks(section) if lang == "json"]
        return tuple(name for name, _ in requests) == expected and all(
            _check_fields(name, args) for name, args in requests
        )
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def _check_fields(tool, args):
    try:
        if set(args) != EXAMPLE_FIELDS[tool]:
            return False
        if "mode" in args and "panel" in args:
            panel = args["panel"]
            return (
                args["mode"] in {"validate", "score", "diff"}
                and isinstance(panel, dict)
                and _non_empty_str(panel.get("brand"), MAX_TERM_LEN)
                and isinstance(panel.get("prompts"), list)
                and 1 <= len(panel["prompts"]) <= 500
            )
        if tool == "aeo_audit_web_credibility":
            pages = args["pages"]
            return isinstance(pages, list) and 1 <= len(pages) <= 200 and all(
                isinstance(page, dict)
                and {"url", "html"} <= set(page) <= {"url", "html", "page_type"}
                and _non_empty_str(page["url"], 2048)
                and _non_empty_str(page["html"], 512_000)
                and ("page_type" not in page or _non_empty_str(page["page_type"], MAX_TERM_LEN))
                for page in pages
            )
        if "facts" in args:
            facts = args["facts"]
            content = args["content"]
            content_ok = (
                _non_empty_str(content, max_len=MAX_TEXT_LEN)
                or (isinstance(content, dict) and bool(content))
                or (
                    isinstance(content, list)
                    and 1 <= len(content) <= MAX_ARRAY_ITEMS
                    and all(isinstance(x, dict) for x in content)
                )
            )
            if (
                not content_ok
                or not isinstance(facts, dict)
                or not set(facts).issubset(FACT_KEYS)
                or not _non_empty_str(facts.get("canonical_name"), max_len=MAX_TERM_LEN)
                or facts.get("launch_status") not in {"live", "prelaunch"}
            ):
                return False
            if "forbidden_mischaracterizations" in facts and not _str_list(
                facts["forbidden_mischaracterizations"], max_len=MAX_TERM_LEN, max_items=MAX_ARRAY_ITEMS
            ):
                return False
            return True
        if "rules" in args:
            rules = args["rules"]
            if (
                not _non_empty_str(args["answer"], max_len=MAX_TEXT_LEN)
                or not isinstance(rules, dict)
                or not rules
                or not set(rules).issubset(RULE_KEYS)
            ):
                return False
            if "require_citation" in rules and not isinstance(rules["require_citation"], bool):
                return False
            for key in RULE_LIST_KEYS:
                if key in rules:
                    pattern = HTTPS_URL if key == "sources" else None
                    item_max_len = MAX_URL_LEN if key == "sources" else MAX_TERM_LEN
                    if not _str_list(
                        rules[key], pattern=pattern, max_len=item_max_len, max_items=MAX_ARRAY_ITEMS
                    ):
                        return False
            return True
        if "html" in args:
            return _non_empty_str(args["html"], max_len=MAX_TEXT_LEN)
        return all(args.values())
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def _cli_parser(cli):
    """Capture the actual parser built inside cli.main before it can dispatch a handler."""
    class ParserReady(Exception):
        pass

    def capture(parser, argv):
        raise ParserReady(parser)

    with patch.object(cli.argparse.ArgumentParser, "parse_args", capture):
        try:
            cli.main([])
        except ParserReady as ready:
            parser = ready.args[0]
        else:
            raise RuntimeError("CLI parser was not constructed")

    # Require the documented spelling, including on nested commands such as tracker report.
    pending = [parser]
    while pending:
        current = pending.pop()
        current.allow_abbrev = False
        for action in current._actions:
            if isinstance(action, argparse._SubParsersAction):
                pending.extend(action.choices.values())
    return parser


def _parse_cli(parser, command):
    argv = shlex.split(command, comments=True)[1:]
    diagnostics = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(diagnostics):
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            # Help/version exit before argparse reports any remaining invalid options.
            if exc.code == 0 and argv[-1] in ("-h", "--help", "--version") and not any(
                arg.startswith("-") for arg in argv[:-1]
            ):
                return
            lines = diagnostics.getvalue().splitlines()
            raise ValueError(lines[-1] if lines else "unexpected help/version arguments") from exc


_CLI_START = re.compile(r"^(?:geo-seo|aeo-kit)\s+")


def _examples(text):
    for language, start, body in _code_blocks(text):
        if language == "json" or (body.lstrip().startswith("{") and '"arguments"' in body):
            yield "MCP", start, body
            continue
        continuation = ""
        for number, line in enumerate(body.splitlines(), start):
            if not continuation:
                first_line = number
            command = continuation + line.strip().removeprefix("$ ")
            if command.endswith("\\"):
                continuation = command[:-1] + " "
                continue
            continuation = ""
            if _CLI_START.match(command):
                yield "CLI", first_line, command
        if _CLI_START.match(continuation):
            raise ValueError(f"unfinished CLI example at line {first_line}")
    # A prose reference like `geo-seo buyer-panel score` names a command without
    # supplying required inputs. Inline examples with flags must parse in full.
    for line in _strip_fenced_code(text).splitlines():
        command = line.strip().removeprefix("$ ")
        if _CLI_START.match(command):
            yield "CLI", None, command
            continue
        for snippet in re.findall(r"`([^`\n]+)`", line):
            if _CLI_START.match(snippet) and re.search(r"\s-", snippet):
                yield "CLI", None, snippet
            elif snippet.startswith("{") and '"arguments"' in snippet:
                yield "MCP", None, snippet


def validate_live(documents):
    """Check examples against local companion code. Never call a tool or run a command."""
    # Load only this validator's siblings, never code from a supplied plugin target.
    sources = [str(ROOT.parent / package / "src") for package in ("geo-seo-kit", "geo-seo-mcp")]
    with patch.object(sys, "path", [*sources, *sys.path]):
        from parapro_aeo import cli
        from parapro_aeo_mcp import tools

    parser = _cli_parser(cli)
    schemas = {tool["name"]: tool["inputSchema"] for tool in tools.catalogue()}
    counts = {"CLI": 0, "MCP": 0}
    errors = []
    for path, text in documents.items():
        if not path.endswith("/SKILL.md"):
            continue
        try:
            for kind, line, sample in _examples(text):
                try:
                    if kind == "CLI":
                        _parse_cli(parser, sample)
                    else:
                        request = _request(sample, allow_other_json="## MCP" not in text)
                        if request is None:
                            continue
                        name, args = request
                        if name not in schemas:
                            raise ValueError(f"unknown tool {name}")
                        tools.validate(args, schemas[name])
                    counts[kind] += 1
                except (ValueError, RecursionError) as exc:
                    location = f"{path}:{line}" if line else path
                    errors.append(f"{location} invalid {kind} example: {exc}")
        except ValueError as exc:
            errors.append(f"{path} {exc}")
    return errors, counts


def check_skill(name, content):
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    # Accept only two scalar lines. No YAML aliases, escapes, multiline values or duplicate keys.
    header = re.fullmatch(
        r'---\nname: ([a-z0-9]+(?:-[a-z0-9]+)*)\ndescription: "([^"\\<>\x00-\x1f]+)"\n---\n(.*)',
        content, re.S)
    if (not header or header[1] != name or len(name) > 64 or not header[2].isprintable()
            or not 1 <= len(header[2].strip()) <= 1024 or header[2] != header[2].strip()):
        return ["invalid YAML frontmatter or directory name"]
    body = header[3]
    errors = []
    titles = []
    sections = {}
    current = None
    fence = None
    buf = []
    for line in body.splitlines(keepends=True):
        if fence is None:
            opened = _fence_open(line)
            if opened is not None:
                fence = opened
            elif line.startswith("## "):
                if current is not None:
                    sections[current] = "".join(buf)
                current = line[3:].rstrip("\r\n")
                titles.append(current)
                buf = []
                continue
        elif _fence_close(line, *fence):
            fence = None
        if current is not None:
            buf.append(line)
    if fence is not None:
        errors.append("unclosed code block")
    if current is not None:
        sections[current] = "".join(buf)
    if tuple(titles) != SECTIONS:
        return errors + ["missing, duplicate or out-of-order section"]
    steps = re.findall(r"^(\d+)\. ", sections["Workflow"], re.M)
    count = {SUITE: len(SPECIALISTS), "aeo-citation-outreach-ops": 8}.get(name, 5)
    if steps != [str(i) for i in range(1, count + 1)]:
        errors.append("missing or unordered workflow steps")
    for title, section in sections.items():
        if not section.strip():
            errors.append(f"empty section {title}")
    checks = {
        "CLI": [("geo-seo", "aeo-kit")],
        "MCP": [("geo-seo-mcp", "parapro-aeo-mcp"), "tools/list", "tools/call"],
        "Verification": ["- [ ] "],
        "Guardrails": ["primary sources", "never send", "never submit"],
    }
    for specialist, (commands, tools) in SPECIALISTS.items():
        if name in (SUITE, specialist):
            checks["CLI"].extend((f"geo-seo {cmd}", f"aeo-kit {cmd}") for cmd in commands)
            checks["MCP"].extend(tools)
        if name == specialist and name != "aeo-source-freshness-watch" and not check_example(tools, sections["MCP"]):
            errors.append("invalid MCP example")
    if name == "aeo-source-freshness-watch":
        checks["Workflow"] = ["ETag", "Last-Modified", "SHA-256", "atomic"]
        checks["Guardrails"].append("dateModified")
    if name in (SUITE, "aeo-extractability-audit"):
        checks["MCP"].append("aeo_lint_url")
    if name in (SUITE, "aeo-citation-outreach-ops"):
        checks["Guardrails"].extend(["drafts only", "paid", "astroturf", "pre-launch"])
    # Any live freshness command (without --offline-dir) must be preceded by an explicit LIVE: label.
    cli_lines = sections["CLI"].splitlines()
    saw_live_label = False
    cli_fence = None
    live_label_re = re.compile(r"^\s*(?:[-*+]\s+|\d+\.\s+|>\s+)?(?:\*\*|__|\*|_)?LIVE:")
    for line in cli_lines:
        if cli_fence is None:
            opened = _fence_open(line)
            if opened is not None:
                cli_fence = opened
                continue
            if live_label_re.match(line):
                saw_live_label = True
        elif _fence_close(line, *cli_fence):
            cli_fence = None
            continue
        if (
            re.search(r"\b(?:geo-seo|aeo-kit)\s+freshness(?:\s|$)", line)
            and "--help" not in line
            and "--offline-dir" not in line
            and not saw_live_label
        ):
            errors.append("CLI live freshness command missing LIVE: warning label")
            break
    for title, terms in checks.items():
        lowered = sections[title].casefold()
        for term in terms:
            options = term if isinstance(term, tuple) else (term,)
            if not any(opt.casefold() in lowered for opt in options):
                errors.append(f"{title} missing {options[0]}")
    if name == SUITE:
        links = re.findall(r"\]\(\.\./([\w-]+)/SKILL\.md\)", sections["Workflow"])
        if links != list(SPECIALISTS):
            errors.append("suite must link all specialists in audit order")
    return errors


def check_links(path, content, documents):
    """Use relative inline links only. Resolve against exact manifest case on every OS."""
    errors = []
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"`[^`\n]+`", "", _strip_fenced_code(content))
    pattern = r"\[[^\]\n]*\]\(([^()\n]*)\)"
    remaining = re.sub(pattern, "", text)
    if re.search(
        r"\]\s*[\[(]|^\s*\[[^]]+\]:|<(?:a|img)\s|<(?:https?://|mailto[:])[^>\s]+>",
        remaining,
        re.M | re.I,
    ):
        errors.append("unsupported or malformed reference")
    for raw in re.findall(pattern, text):
        target, sep, anchor = unquote(raw).partition("#")
        dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), target)) if target else path
        if not raw or "\\" in target or dest not in documents:
            errors.append("broken or external reference")
        elif sep and not anchor:
            errors.append("broken heading reference")
        elif anchor:
            plain_dest = _strip_fenced_code(documents[dest].replace("\r\n", "\n").replace("\r", "\n"))
            headings = re.findall(r"^#{1,6} (.+)$", plain_dest, re.M)
            if anchor not in {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}:
                errors.append("broken heading reference")
    return errors


def validate(root=ROOT, *, strict=True, live=False):
    errors = []
    documents = {}
    seen_files = set()
    root = Path(root)
    if not root.is_dir():
        return ["cannot read release directory"]
    allowed_files = FILES | DIST_METADATA
    expected_dirs = {parent.as_posix() for path in allowed_files
                     for parent in Path(path).parents if parent != Path(".")}

    def read_known_file(path, item):
        seen_files.add(path)
        if is_linked(item) or not item.is_file():
            errors.append(f"linked or invalid entry: {path}")
            return
        try:
            data = item.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            errors.append(f"{path} cannot be read as UTF-8")
            return
        if (not data.strip() and path != f"{EGG_INFO}/dependency_links.txt") or "\0" in data:
            errors.append(f"{path} is empty or binary")
        if leaks(data):
            errors.append(f"{path} contains restricted content")
        documents[path] = data

    def visit(folder):
        for item in folder.iterdir():
            path = item.relative_to(root).as_posix()
            if is_linked(item):
                errors.append("linked entry in release")
                if path in FILES:
                    seen_files.add(path)
            elif path in OPTIONAL_ROOT_DIRS and item.is_dir():
                continue
            elif path in OPTIONAL_ROOT_FILES and item.is_file():
                continue
            elif path in expected_dirs and item.is_dir():
                visit(item)
            elif path in allowed_files and item.is_file():
                read_known_file(path, item)
            elif strict:
                errors.append("unexpected release entry (name withheld)")

    try:
        if strict:
            visit(root)
        else:
            for d in sorted(expected_dirs):
                dpath = root / d
                if is_linked(dpath):
                    errors.append("linked entry in release")
            for path in sorted(FILES):
                item = root / path
                if item.exists() or is_linked(item):
                    read_known_file(path, item)
    except OSError:
        errors.append("cannot read release directory")
    for path in sorted(FILES - seen_files):
        errors.append(f"missing {path}")
    for path, data in documents.items():
        if path.endswith(".md"):
            errors.extend(f"{path} {e}" for e in check_links(path, data, documents))
        if path.endswith("/SKILL.md"):
            errors.extend(f"{path} {e}" for e in check_skill(path.split("/")[1], data))
    if live and not errors:
        try:
            live_errors, _ = validate_live(documents)
            errors.extend(live_errors)
        except ImportError as exc:
            errors.append(f"Cannot check skill examples against CLI and MCP: {exc}")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Cross-check examples against the local CLI and MCP schemas offline")
    args = parser.parse_args(argv)
    # Installed packages may contain interpreter caches. Check every shipped file.
    issues = validate(strict=not __package__, live=args.live)
    if issues:
        print("\n".join(issues), file=sys.stderr)
        return 1
    print(f"PASS | {len(SKILLS)} skills | {len(FILES)} files | no validation errors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
