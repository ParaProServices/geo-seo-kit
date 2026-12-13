"""Offline release checks for this pack's deliberately narrow YAML and Markdown formats."""

import hashlib
import html
import json
import posixpath
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
SUITE = "aeo-audit-suite"
SPECIALISTS = {
    "aeo-extractability-audit": ("lint", "aeo_lint_html"),
    "aeo-claim-consistency": ("claims", "aeo_check_brand_claims"),
    "aeo-llm-hallucination-audit": ("accuracy", "aeo_audit_llm_accuracy"),
    "aeo-source-freshness-watch": ("freshness", "aeo_check_source_freshness"),
    "aeo-citation-outreach-ops": ("tracker", "aeo_check_brand_claims"),
}
SKILLS = (SUITE, *SPECIALISTS)
EXAMPLE_FIELDS = {
    "aeo_lint_html": {"html"},
    "aeo_check_brand_claims": {"content", "facts"},
    "aeo_audit_llm_accuracy": {"answer", "rules"},
}
SECTIONS = ("When to use", "Inputs", "CLI", "MCP", "Workflow", "Verification",
            "Failure modes", "Guardrails", "Output")
FILES = {"README.md", "LICENSE", "validate_skills.py", "test_validate_skills.py",
         "install.py", *(f"skills/{name}/SKILL.md" for name in SKILLS)}
OPTIONAL_ROOT_FILES = {".gitignore", ".gitattributes"}
OPTIONAL_ROOT_DIRS = {".git", ".github"}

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
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def leaks(value):
    normalized = unicodedata.normalize("NFKC", html.unescape(unquote(value))).casefold()
    if SENSITIVE.search(normalized):
        return True
    letters = re.sub("[^a-z]", "", normalized).encode("ascii")
    return any(hashlib.sha256(letters[i:i+n]).hexdigest() in hashes
               for n, hashes in BLOCKED.items() for i in range(len(letters) - n + 1))


def check_example(tool, section):
    """Check the narrow offline examples shipped here against the companion's required keys."""
    samples = re.findall(r"^```json\n(.*?)\n```$", section, re.M | re.S)
    if len(samples) != 1:
        return False
    try:
        request = json.loads(samples[0])
        args = request["arguments"]
        if request["name"] != tool or not isinstance(args, dict) or set(args) != EXAMPLE_FIELDS[tool]:
            return False
        if "facts" in args:
            facts = args["facts"]
            return (isinstance(facts, dict) and bool(facts.get("canonical_name"))
                    and facts.get("launch_status") in {"live", "prelaunch"} and bool(args["content"]))
        if "rules" in args:
            return isinstance(args["rules"], dict) and bool(args["rules"]) and bool(args["answer"])
        return isinstance(args["html"], str) and bool(args["html"].strip())
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def check_skill(name, content):
    # Accept only two scalar lines. No YAML aliases, escapes, multiline values or duplicate keys.
    header = re.fullmatch(
        r'---\nname: ([a-z0-9]+(?:-[a-z0-9]+)*)\ndescription: "([^"\\<>\x00-\x1f]+)"\n---\n(.*)',
        content, re.S)
    if (not header or header[1] != name or len(name) > 64 or not header[2].isprintable()
            or not 1 <= len(header[2].strip()) <= 1024 or header[2] != header[2].strip()):
        return ["invalid YAML frontmatter or directory name"]
    body = header[3]
    errors = []
    if body.count("```") % 2:
        errors.append("unclosed code block")
    titles = []
    sections = {}
    current = None
    in_fence = False
    buf = []
    for line in body.splitlines(keepends=True):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and line.startswith("## "):
            if current is not None:
                sections[current] = "".join(buf)
            current = line[3:].rstrip("\r\n")
            titles.append(current)
            buf = []
            continue
        if current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "".join(buf)
    if tuple(titles) != SECTIONS:
        return errors + ["missing, duplicate or out-of-order section"]
    steps = re.findall(r"^(\d+)\. ", sections["Workflow"], re.M)
    count = 8 if name == "aeo-citation-outreach-ops" else 5
    if steps != [str(i) for i in range(1, count + 1)]:
        errors.append("missing or unordered workflow steps")
    for title, section in sections.items():
        if not section.strip():
            errors.append(f"empty section {title}")
    checks = {
        "CLI": ["aeo-kit"],
        "MCP": ["parapro-aeo-mcp", "tools/list", "tools/call"],
        "Verification": ["- [ ] "],
        "Guardrails": ["Oklahoma", "never send", "never submit"],
    }
    for specialist, (command, tool) in SPECIALISTS.items():
        if name in (SUITE, specialist):
            checks["CLI"].append(f"aeo-kit {command}")
            checks["MCP"].append(tool)
        if name == specialist and tool in EXAMPLE_FIELDS and not check_example(tool, sections["MCP"]):
            errors.append("invalid MCP example")
    if name == "aeo-source-freshness-watch":
        checks["Workflow"] = ["ETag", "Last-Modified", "SHA-256", "atomic"]
        checks["Guardrails"].append("dateModified")
    if name in (SUITE, "aeo-extractability-audit"):
        checks["MCP"].append("aeo_lint_url")
    if name in (SUITE, "aeo-citation-outreach-ops"):
        checks["CLI"].append("aeo-kit sov")
        checks["Guardrails"].extend(["drafts only", "paid", "astroturf", "pre-launch"])
    # Any live freshness command (without --offline-dir) must carry an explicit LIVE: label.
    for line in sections["CLI"].splitlines():
        if "aeo-kit freshness" in line and "--help" not in line and "--offline-dir" not in line:
            if "LIVE:" not in sections["CLI"]:
                errors.append("CLI live freshness command missing LIVE: warning label")
            break
    for title, terms in checks.items():
        for term in terms:
            if term.casefold() not in sections[title].casefold():
                errors.append(f"{title} missing {term}")
    if name == SUITE:
        links = re.findall(r"\]\(\.\./([\w-]+)/SKILL\.md\)", sections["Workflow"])
        if links != list(SPECIALISTS):
            errors.append("suite must link all five specialists in audit order")
    return errors


def check_links(path, content, documents):
    """Use relative inline links only. Resolve against exact manifest case on every OS."""
    errors = []
    text = re.sub(r"```.*?```|`[^`\n]+`", "", content, flags=re.S)
    pattern = r"\[[^\]\n]*\]\(([^()\n]*)\)"
    remaining = re.sub(pattern, "", text)
    if re.search(r"\]\s*[\[(]|^\s*\[[^]]+\]:|<(?:a|img)\s", remaining, re.M | re.I):
        errors.append("unsupported or malformed reference")
    for raw in re.findall(pattern, text):
        target, _, anchor = unquote(raw).partition("#")
        dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), target)) if target else path
        if not raw or "\\" in target or dest not in documents:
            errors.append("broken or external reference")
        elif anchor:
            plain_dest = re.sub(r"```.*?```", "", documents[dest], flags=re.S)
            headings = re.findall(r"^#{1,6} (.+)$", plain_dest, re.M)
            if anchor not in {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}:
                errors.append("broken heading reference")
    return errors


def validate(root=ROOT, *, strict=True):
    errors = []
    documents = {}
    root = Path(root)
    expected_dirs = {"skills", *(f"skills/{name}" for name in SKILLS)}

    def read_known_file(path, item):
        if is_linked(item) or not item.is_file():
            errors.append(f"linked or invalid entry: {path}")
            return
        data = item.read_text(encoding="utf-8")
        if not data.strip() or "\0" in data:
            errors.append(f"{path} is empty or binary")
        if leaks(data):
            errors.append(f"{path} contains restricted content")
        documents[path] = data

    def visit(folder):
        for item in folder.iterdir():
            path = item.relative_to(root).as_posix()
            if is_linked(item):
                errors.append("linked entry in release")
            elif path in OPTIONAL_ROOT_DIRS and item.is_dir():
                continue
            elif path in OPTIONAL_ROOT_FILES and item.is_file():
                continue
            elif path in expected_dirs and item.is_dir():
                visit(item)
            elif path in FILES and item.is_file():
                read_known_file(path, item)
            elif strict:
                errors.append("unexpected release entry (name withheld)")

    try:
        if strict:
            visit(root)
        else:
            for d in ("skills", *(f"skills/{name}" for name in SKILLS)):
                dpath = root / d
                if is_linked(dpath):
                    errors.append("linked entry in release")
            for path in sorted(FILES):
                item = root / path
                if item.exists() or is_linked(item):
                    read_known_file(path, item)
    except (OSError, UnicodeError):
        return ["cannot read release as UTF-8"]
    for path in sorted(FILES - documents.keys()):
        errors.append(f"missing {path}")
    for path, data in documents.items():
        if path.endswith(".md"):
            errors.extend(f"{path} {e}" for e in check_links(path, data, documents))
        if path.endswith("/SKILL.md"):
            errors.extend(f"{path} {e}" for e in check_skill(path.split("/")[1], data))
    return errors


if __name__ == "__main__":
    issues = validate()
    if issues:
        print("\n".join(issues), file=sys.stderr)
        sys.exit(1)
    print(f"PASS | {len(SKILLS)} skills | {len(FILES)} files | no validation errors")
