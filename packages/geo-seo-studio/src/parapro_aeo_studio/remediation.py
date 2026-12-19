"""Robots-only edits and verification of the exact UTF-8 export."""

import difflib
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .mcp_bridge import lint_html

MAX_HTML_CHARS = 1_000_000
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", re.I)
_ATTR = re.compile(
    r"""[ \t\r\n\f]+([^\s=/<>"'`\x00]+)"""
    r"""(?:[ \t\r\n\f]*=[ \t\r\n\f]*("[^"]*"|'[^']*'|[^\s"'=<>`\x00]+))?"""
    r"(?=[ \t\r\n\f]|/?>)"
)
_TAG_END = re.compile(r"[ \t\r\n\f]*/?>")
_COMMENT_CLOSE = re.compile(r"--!?>")
_SAFE_UNQUOTED = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9,:_-]*[A-Za-z0-9])?")
_SUSPICIOUS_PREFIX = re.compile(r"""<[A-Za-z][^>]*["']|<[^\s>]*["']|<!--|<!\[""")
_HTML_INTEGRATION_POINTS = frozenset({"foreignobject", "desc", "annotation-xml"})
_FOREIGN_BREAKOUT = frozenset(
    {
        "b",
        "big",
        "blockquote",
        "body",
        "br",
        "center",
        "code",
        "dd",
        "div",
        "dl",
        "dt",
        "em",
        "embed",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "hr",
        "i",
        "img",
        "li",
        "listing",
        "menu",
        "meta",
        "nobr",
        "ol",
        "p",
        "pre",
        "ruby",
        "s",
        "small",
        "span",
        "strong",
        "strike",
        "sub",
        "sup",
        "table",
        "tt",
        "u",
        "ul",
        "var",
    }
)
_SCRIPT_TOKEN = re.compile(r"<!---*>|<!--|-->|</?script(?=[ \t\r\n\f/>])", re.I | re.ASCII)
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


def _content_attribute(raw, attrs):
    """Locate the exact value, refusing ambiguous or malformed attribute lists."""
    position = len("<meta")
    content = None
    seen = set()
    for key, _ in attrs:
        match = _ATTR.match(raw, position)
        if not match or match[1].lower() != key or key in seen:
            return None
        seen.add(key)
        position = match.end()
        if key == "content" and match[2]:
            content = match
    if not _TAG_END.fullmatch(raw, position):
        return None
    return content


def _content_edit(raw, content):
    value = content[2]
    quoted = value[0] in "\"'"
    text = value[1:-1] if quoted else value
    if not quoted and text.endswith("/") and raw[content.end() :] == ">":
        text = text[:-1]
    cleaned = _clean(text, not quoted)
    if cleaned is None:
        return None
    if not quoted:
        # Never add quotes or synthesize HTML comment/CDATA delimiters (e.g. --, --!, ]])
        # when rewriting an unquoted attribute value; fail closed to 422 otherwise.
        if not _SAFE_UNQUOTED.fullmatch(cleaned) or "--" in cleaned:
            return None
        return content.start(2), content.start(2) + len(text), cleaned
    quote = value[0]
    return content.start(2), content.start(2) + len(text) + 2, quote + cleaned + quote


def _script_end(html, start):
    # In double-escaped script data the first </script> only exits that
    # escape level. Let HTMLParser consume the actual closing tag.
    state = "data"
    for token in _SCRIPT_TOKEN.finditer(html, start):
        text = token[0].lower()
        if text == "</script":
            if state != "double":
                return token.start()
            state = "escaped"
        elif text.endswith(">"):
            # Includes the overlapping opener and closer in <!-->.
            state = "data"
        elif text == "<!--" and state == "data":
            state = "escaped"
        elif text == "<script" and state == "escaped":
            state = "double"
    return len(html)


class _MetaTagSpanLocator(HTMLParser):
    CDATA_CONTENT_ELEMENTS = ("style", "title", "textarea", "iframe", "xmp", "noembed", "noframes")

    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.edits = []
        self.restricted = False
        self.containers = []
        self.foreign = []
        self.integration_points = []
        self.suspicious_prefix = False
        self.feed(html)
        self.close()

    def set_cdata_mode(self, elem, *args, **kwargs):
        # Inside SVG/MathML foreign content (outside HTML integration points), HTML5 does not
        # switch to RCDATA/RAWTEXT for <title>/<style>/<textarea>, so nested <meta> stays live.
        if self.foreign and not self.integration_points:
            return
        super().set_cdata_mode(elem, *args, **kwargs)

    def handle_data(self, data):
        if not self.containers and not self.cdata_elem and _SUSPICIOUS_PREFIX.search(data):
            self.suspicious_prefix = True

    def parse_html_declaration(self, i):
        # In HTML namespace (outside SVG/MathML), <![CDATA[... is a bogus comment ending at first '>'.
        if self.rawdata.startswith("<![", i) and (not self.foreign or self.integration_points):
            gt = self.rawdata.find(">", i + 2)
            return gt + 1 if gt != -1 else -1
        return super().parse_html_declaration(i)

    def parse_marked_section(self, i, report=1):
        if not self.foreign or self.integration_points:
            gt = self.rawdata.find(">", i + 2)
            return gt + 1 if gt != -1 else -1
        return super().parse_marked_section(i, report)

    def parse_comment(self, i, report=True):
        for abrupt in ("<!-->", "<!--->"):
            if self.rawdata.startswith(abrupt, i):
                return i + len(abrupt)
        match = _COMMENT_CLOSE.search(self.rawdata, i + 4)
        if not match:
            return -1
        if report:
            self.handle_comment(self.rawdata[i + 4 : match.start()])
        return match.end()

    def parse_starttag(self, i):
        end = super().parse_starttag(i)
        if end >= 0 and (not self.foreign or self.integration_points):
            if self.lasttag == "plaintext":
                return len(self.rawdata)
            if self.lasttag == "script":
                return _script_end(self.rawdata, end)
        return end

    def handle_endtag(self, tag):
        if self.containers and tag == self.containers[-1]:
            self.containers.pop()
        if self.integration_points and tag == self.integration_points[-1]:
            self.integration_points.pop()
        if self.foreign and tag == self.foreign[-1]:
            self.foreign.pop()
            self.integration_points.clear()

    def handle_startendtag(self, tag, attrs):
        # In HTML a trailing slash does not close a non-void element.
        if tag == "template":
            self.handle_starttag(tag, attrs)
        elif tag in self.CDATA_CONTENT_ELEMENTS and not self.containers and (not self.foreign or self.integration_points):
            self.set_cdata_mode(tag)
        else:
            super().handle_startendtag(tag, attrs)

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.containers.append(tag)
            return
        if self.containers:
            return
        if tag in ("svg", "math"):
            self.foreign.append(tag)
            return
        if self.foreign and tag in _HTML_INTEGRATION_POINTS:
            self.integration_points.append(tag)
            return
        if self.foreign and not self.integration_points and tag in _FOREIGN_BREAKOUT:
            self.foreign.clear()
        if tag != "meta":
            return
        names = [(v or "").strip().lower() for k, v in attrs if k == "name"]
        contents = [v or "" for k, v in attrs if k == "content"]
        if "robots" not in names:
            return
        if any(_restrictions(text) for text in contents):
            self.restricted = True
        raw = self.get_starttag_text()
        content = _content_attribute(raw, attrs)
        if self.suspicious_prefix or len(names) != 1 or len(contents) != 1 or content is None:
            self.restricted = True
            return
        edit = _content_edit(raw, content)
        if edit is None and any(_restrictions(text) for text in contents):
            self.restricted = True
            return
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


def _build_unified_patch(html, *, filename="page.html", locator=None):
    validate_filename(filename)
    output = []
    pos = 0
    for start, end, value in (locator or _MetaTagSpanLocator(html)).edits:
        output.extend((html[pos:start], value))
        pos = end
    output.append(html[pos:])
    updated = "".join(output)
    if updated == html:
        return html, ""
    return updated, _emit_git_unified_diff(html, updated, filename=filename)


def _resolve_safe_git_executable():
    cwd = os.path.normcase(os.path.realpath(os.getcwd()))
    name = "git.exe" if os.name == "nt" else "git"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or entry == "." or not os.path.isabs(entry):
            continue
        # On Python 3.11/3.12 isabs also accepts paths relative to the current drive.
        if os.name == "nt" and not os.path.splitdrive(entry)[0]:
            continue
        directory = os.path.realpath(entry)
        if os.path.normcase(directory) == cwd:
            continue
        candidate = os.path.join(directory, name)
        if not os.path.isfile(candidate) or (os.name != "nt" and not os.access(candidate, os.X_OK)):
            continue
        resolved = os.path.realpath(candidate)
        if os.name == "nt" and not resolved.lower().endswith(".exe"):
            continue
        if os.path.normcase(os.path.dirname(resolved)) != cwd:
            return resolved
    return None


def _apply(proposal, audit):
    filename = validate_filename(proposal["filename"])
    git = _resolve_safe_git_executable()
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
        if len(original) > MAX_HTML_CHARS or not proposal["patch"]:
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
