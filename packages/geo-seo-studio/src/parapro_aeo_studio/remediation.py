"""Robots-only edits and verification of the exact UTF-8 export."""

import difflib
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .mcp_bridge import lint_html

MAX_HTML_CHARS = 1_000_000
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", re.I)
_ATTR = re.compile(r"""[ \t\r\n\f]+([^\s=/>"']+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'=<>]+))?""")
# A parameter and its first argument form a single token. In particular,
# 'none' in max-image-preview: none cannot be a bare directive.
_TOKEN = re.compile(r"[\w-]+\s*:\s*[^,\s]+|[^,\s]+")


def validate_filename(filename):
    if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+", filename):
        raise ValueError("Invalid relative filename")
    for part in filename.split("/"):
        if (
            not part
            or part.startswith("-")
            or part.endswith(".")
            or part.lower() == ".git"
            or _DEVICE.fullmatch(part)
        ):
            raise ValueError("Invalid path component")
    return filename


def _restrictions(content):
    return [m for m in _TOKEN.finditer(content) if m[0].lower() in ("noindex", "none")]


def _clean(content, unquoted):
    matches = _restrictions(content)
    if not matches:
        return None
    # Preserve parameters, including commas and internal spaces in dates.
    pieces = []
    pos = 0
    for match in matches:
        part = content[pos : match.start()].strip(", \r\n\t\f")
        if part:
            pieces.append(part)
        pos = match.end()
    tail = content[pos:].strip(", \r\n\t\f")
    if tail:
        pieces.append(tail)
    if not pieces:
        return "index" if unquoted else "index, follow"
    if not any(t[0].lower() == "index" for p in pieces for t in _TOKEN.finditer(p)):
        pieces.insert(0, "index")
    return ", ".join(pieces)


def _content_edit(raw, attrs):
    """Locate the exact value, refusing ambiguous or malformed attribute lists."""
    position = len("<meta")
    content = None
    for key, _ in attrs:
        match = _ATTR.match(raw, position)
        if not match or match[1].lower() != key:
            return None
        position = match.end()
        if key == "content" and match[2]:
            content = match
    if not content:
        return None
    value = content[2]
    quoted = value[0] in "\"'"
    quote = value[0] if quoted else '"'
    text = value[1:-1] if quoted else value
    if not quoted and text.endswith("/") and raw[content.end() :] == ">":
        text = text[:-1]
    cleaned = _clean(text, not quoted)
    if cleaned is None:
        return None
    return content.start(2), content.start(2) + len(text) + (2 if quoted else 0), quote + cleaned + quote


class _MetaTagSpanLocator(HTMLParser):
    CDATA_CONTENT_ELEMENTS = ("script", "style", "title", "textarea", "iframe", "xmp")

    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.edits = []
        self.restricted = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        names = [(v or "").strip().lower() for k, v in attrs if k == "name"]
        contents = [v or "" for k, v in attrs if k == "content"]
        if "robots" not in names:
            return
        if any(_restrictions(text) for text in contents):
            self.restricted = True
        if len(names) != 1 or len(contents) != 1:
            return
        edit = _content_edit(self.get_starttag_text(), attrs)
        if edit:
            line, col = self.getpos()
            offset = self.starts[line - 1] + col
            start, end, replacement = edit
            self.edits.append((offset + start, offset + end, replacement))


def _git_lines(text):
    # Git splits on LF alone. A lone CR is data, even at EOF.
    *lines, last = text.split("\n")
    return [line + "\n" for line in lines] + ([last] if last else [])


def _emit_git_unified_diff(original, remediated, *, filename):
    validate_filename(filename)
    lines = difflib.unified_diff(
        _git_lines(original), _git_lines(remediated), fromfile="a/" + filename, tofile="b/" + filename
    )
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines
    )


def _build_unified_patch(html, *, filename="page.html"):
    validate_filename(filename)
    output = []
    pos = 0
    for start, end, value in _MetaTagSpanLocator(html).edits:
        output.extend((html[pos:start], value))
        pos = end
    output.append(html[pos:])
    updated = "".join(output)
    if updated == html:
        return html, ""
    return updated, _emit_git_unified_diff(html, updated, filename=filename)


def _apply(proposal, audit):
    filename = validate_filename(proposal["filename"])
    git = shutil.which("git")
    if not git:
        raise FileNotFoundError("Git is required")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    patch = proposal["patch"].encode()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()

        def run(*args, data=None):
            return subprocess.run(
                [git, "-c", "core.autocrlf=false", *args],
                cwd=root,
                env=env,
                input=data,
                capture_output=True,
                timeout=15,
                check=True,
            ).returncode

        run("init", "--quiet")
        target = root / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(proposal["original_html_bytes"])
        audit["git_apply_check_rc"] = run("apply", "--check", "-", data=patch)
        audit["git_apply_rc"] = run("apply", "-", data=patch)
        files = {
            p
            for p in root.rglob("*")
            if ".git" not in p.relative_to(root).parts and (p.is_file() or p.is_symlink())
        }
        if files != {target} or target.is_symlink() or target.resolve() != target.absolute():
            raise ValueError("Unexpected patch target")
        return target.read_bytes()


def verify_patch(bridge, proposal):
    """Approval is opt-in only after all independent checks have succeeded."""
    audit = {"ok": False, "git_apply_check_rc": None, "git_apply_rc": None}
    try:
        original = proposal["original_html_bytes"].decode()
        if len(original) > MAX_HTML_CHARS:
            return audit
        applied = _apply(proposal, audit)
        html = applied.decode()
        audit["applied_bytes_match_expected"] = applied == proposal["expected_remediated_bytes"]
        if len(html) > MAX_HTML_CHARS:
            return audit
        issues = lint_html(bridge, html, proposal.get("canonical_url"))["issues"]
        audit["robots_restricted_in_lint"] = "robots_restricted" in issues
        audit["surviving_noindex_or_none"] = _MetaTagSpanLocator(html).restricted
        audit["ok"] = (
            audit["applied_bytes_match_expected"]
            and not audit["robots_restricted_in_lint"]
            and not audit["surviving_noindex_or_none"]
            and (html, proposal["patch"]) == _build_unified_patch(original, filename=proposal["filename"])
        )
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        RuntimeError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return audit
    return audit
