"""Opt-in PostToolUse guard for Claude Code Write|Edit on web markup & config files.

Design invariants:
- Reads Claude Code hook JSON strictly from stdin (tool_input.file_path).
- Zero shell interpolation, zero subprocess calls, zero network I/O.
- Strips HTML comments (`<!-- ... -->`) before tag inspection so commented-out
  `<meta name="robots" content="noindex">` never triggers false positives.
- Detects quoted AND unquoted `<meta name=robots content=noindex>` (minified HTML),
  Next.js `robots: { index: false }`, and `X-Robots-Tag` noindex rules in web
  config files (`vercel.json`, `next.config.js/mjs/ts`, `_headers`, `netlify.toml`).
- Scans `.html`, `.htm`, `.tsx`, `.jsx`, `.ts`, `.mdx`, `.astro`, `.vue` plus
  web config filenames (`vercel.json`, `_headers`, `netlify.toml`, `next.config.*`).
- Opt-in only: exits 0 immediately unless GEO_SEO_HOOKS=1 or a nearby
  .geo-seo-hooks.json sets {"enabled": true}.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

_TARGET_SUFFIXES = frozenset({".html", ".htm", ".tsx", ".jsx", ".ts", ".mdx", ".astro", ".vue"})
_CONFIG_FILENAMES = frozenset(
    {
        "vercel.json",
        "_headers",
        "netlify.toml",
        "next.config.js",
        "next.config.mjs",
        "next.config.ts",
    }
)
_MAX_READ_BYTES = 512 * 1024
_MAX_CONTEXT_CHARS = 2048

_JS_LINE_COMMENT_RE = re.compile(r"(^|[^\S\r\n])//[^\r\n]*", re.MULTILINE)
_HASH_LINE_COMMENT_RE = re.compile(r"^[^\S\r\n]*#[^\r\n]*", re.MULTILINE)

# A failed tag cannot scan past the next '<'. Parse each complete body once,
# including long attributes, without restarting a search at every name.
_TAG_RE = re.compile(r"<(meta|link|script|/script)(?=[\s/>])([^<>]*)>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([^\s"'=/<>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?""")
_NOINDEX_TOKEN_RE = re.compile(r"(?:^|[,\s:])(?:noindex|none)\b", re.IGNORECASE)
_MAX_IMAGE_PREVIEW_NONE_RE = re.compile(r"\bmax-image-preview\s*:\s*none\b", re.IGNORECASE)
_ROBOTS_START_RE = re.compile(r"\brobots\s*:\s*\{", re.IGNORECASE)
_INDEX_FALSE_RE = re.compile(r"\bindex\s*:\s*false\b", re.IGNORECASE)
_ALTERNATES_START_RE = re.compile(r"\balternates\s*:\s*\{", re.IGNORECASE)
_CANONICAL_FIELD_RE = re.compile(r"\bcanonical\s*:", re.IGNORECASE)

_X_ROBOTS_LINE_RE = re.compile(
    r"\bX-Robots-Tag\b[^\r\n]*",
    re.IGNORECASE,
)
_X_ROBOTS_KV_RE = re.compile(
    r"(?:[\"']?key[\"']?\s*:\s*[\"']X-Robots-Tag[\"']\s*,\s*[\"']?value[\"']?\s*:\s*[\"']([^\"']*)[\"']"
    r"|[\"']?value[\"']?\s*:\s*[\"']([^\"']*)[\"']\s*,\s*[\"']?key[\"']?\s*:\s*[\"']X-Robots-Tag[\"'])",
    re.IGNORECASE | re.DOTALL,
)

_HTML_DOC_MARKER_RE = re.compile(r"<(?:!doctype\s+html|html\b|head\b)", re.IGNORECASE)
_NEXT_META_MARKER_RE = re.compile(r"\bexport\s+(?:const\s+metadata|async\s+function\s+generateMetadata)\b")


def is_target_path(path: Path | str) -> bool:
    """Return True if path is a supported web markup file or web-server header config."""
    p = Path(path)
    return p.suffix.lower() in _TARGET_SUFFIXES or p.name.lower() in _CONFIG_FILENAMES


def _strip_comments(text: str, opening: str, closing: str) -> str:
    """Skip complete comments once. Preserve an unterminated tail for inspection."""
    parts = []
    cursor = 0
    while (start := text.find(opening, cursor)) != -1:
        end = text.find(closing, start + len(opening))
        if end == -1:
            break
        parts.append(text[cursor:start])
        cursor = end + len(closing)
    parts.append(text[cursor:])
    return "".join(parts)


def strip_html_comments(text: str) -> str:
    return _strip_comments(text, "<!--", "-->")


def _has_next_field(text: str, opening: re.Pattern[str], field: re.Pattern[str]) -> bool:
    # All starts before the next closing brace share the same search boundary.
    cursor = 0
    while match := opening.search(text, cursor):
        end = text.find("}", match.end())
        if end == -1:
            return bool(field.search(text, match.end()))
        if field.search(text, match.end(), end):
            return True
        cursor = end + 1
    return False


def _attributes(body: str) -> dict[str, str]:
    attrs = {}
    for name, double, single, bare in _ATTR_RE.findall(body):
        attrs.setdefault(name.lower(), double or single or bare.removesuffix("/"))
    return attrs


def _strip_config_comments(text: str, filename: str) -> str:
    low = filename.lower()
    if low in ("_headers", "netlify.toml"):
        return _HASH_LINE_COMMENT_RE.sub("", text)
    if low.startswith("next.config."):
        cleaned = _strip_comments(text, "/*", "*/")
        return _JS_LINE_COMMENT_RE.sub(r"\1", cleaned)
    return text


def _has_noindex_directive(value: str) -> bool:
    cleaned = _MAX_IMAGE_PREVIEW_NONE_RE.sub("", value)
    return bool(_NOINDEX_TOKEN_RE.search(cleaned))


def _load_opt_in_config(cwd: Path) -> tuple[bool, bool]:
    """Return (enabled, strict) from GEO_SEO_HOOKS env var or nearest .geo-seo-hooks.json."""
    env_val = os.environ.get("GEO_SEO_HOOKS", "").strip()
    if env_val == "1":
        strict = os.environ.get("GEO_SEO_HOOKS_STRICT", "").strip() == "1"
        return True, strict
    if env_val == "0":
        return False, False

    cur = cwd
    for _ in range(16):
        cfg_path = cur / ".geo-seo-hooks.json"
        if cfg_path.is_file() and not cfg_path.is_symlink():
            try:
                with cfg_path.open("rb") as stream:
                    raw = stream.read(_MAX_READ_BYTES + 1)
                if len(raw) > _MAX_READ_BYTES:
                    return False, False
                data = json.loads(raw.decode("utf-8"))
            except (OSError, ValueError, RecursionError):
                return False, False
            if isinstance(data, dict) and data.get("enabled") is True:
                return True, data.get("strict") is True
            return False, False
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False, False


def _inspect_web_config(text: str, filename: str) -> list[dict[str, str]]:
    """Inspect vercel.json, next.config.*, _headers, netlify.toml for X-Robots-Tag noindex rules."""
    findings: list[dict[str, str]] = []
    uncommented = _strip_config_comments(text, filename)
    matched_values: list[str] = []

    # 1. Structured JSON/JS header objects: { "key": "X-Robots-Tag", "value": "noindex" }
    for kv_match in _X_ROBOTS_KV_RE.finditer(uncommented):
        val = kv_match.group(1) if kv_match.group(1) is not None else (kv_match.group(2) or "")
        if _has_noindex_directive(val):
            matched_values.append(val.strip())

    # 2. Single-line header syntax: `X-Robots-Tag: noindex`, `X-Robots-Tag = "noindex, nofollow"`, etc.
    if not matched_values:
        for line_match in _X_ROBOTS_LINE_RE.finditer(uncommented):
            snippet = line_match.group(0)
            # Strip trailing inline '#' comment on _headers / netlify.toml lines
            if filename.lower() in ("_headers", "netlify.toml") and "#" in snippet:
                snippet = snippet.split("#", 1)[0]
            after_key = re.sub(r"^X-Robots-Tag\s*[:=]?", "", snippet, flags=re.IGNORECASE).strip()
            after_key = after_key.strip("\"'")
            if _has_noindex_directive(after_key):
                matched_values.append(after_key)

    for val in matched_values:
        findings.append(
            {
                "code": "accidental_noindex",
                "severity": "high",
                "message": f"Detected X-Robots-Tag noindex rule in {filename}: {val!r}",
            }
        )
    return findings


def inspect_markup(text: str, suffix: str, *, filename: str = "") -> list[dict[str, str]]:
    """Inspect HTML/TSX/TS/MDX/Astro/Vue and web config files for SEO/AEO regressions."""
    findings: list[dict[str, str]] = []
    low_name = filename.lower()
    low_suffix = suffix.lower()

    # 0. Web config files (vercel.json, next.config.{js,mjs,ts}, _headers, netlify.toml)
    if low_name in _CONFIG_FILENAMES:
        findings.extend(_inspect_web_config(text, filename))
        if low_suffix not in _TARGET_SUFFIXES:
            return findings

    # Strip HTML comments so commented-out meta/script/link tags do not cause false positives.
    uncommented = strip_html_comments(text)
    has_canonical = False
    jsonld_start = None
    jsonld_bodies = []
    for match in _TAG_RE.finditer(uncommented):
        tag = match[1].lower()
        if tag == "/script":
            if jsonld_start is not None:
                jsonld_bodies.append(uncommented[jsonld_start:match.start()])
                jsonld_start = None
            continue
        attrs = _attributes(match[2])
        if tag == "script" and attrs.get("type", "").lower() == "application/ld+json":
            if jsonld_start is None:
                jsonld_start = match.end()
        elif tag == "link" and "canonical" in attrs.get("rel", "").lower().split():
            has_canonical = True
        elif tag == "meta" and attrs.get("name", "").lower() in ("robots", "googlebot"):
            content = attrs.get("content", "")
            if _has_noindex_directive(content):
                findings.append(
                    {
                        "code": "accidental_noindex",
                        "severity": "high",
                        "message": f"Detected robots meta noindex directive: {content.strip()!r}",
                    }
                )
    if low_suffix in (".tsx", ".jsx", ".ts") and _has_next_field(uncommented, _ROBOTS_START_RE, _INDEX_FALSE_RE):
        findings.append(
            {
                "code": "accidental_noindex",
                "severity": "high",
                "message": "Detected Next.js metadata robots.index = false",
            }
        )

    # 2. Invalid JSON-LD check
    for idx, body in enumerate(jsonld_bodies, 1):
        raw_body = body.strip()
        # Ignore dynamic framework expressions like {JSON.stringify(...)}
        if low_suffix in (".tsx", ".jsx", ".ts", ".mdx", ".astro", ".vue") and raw_body.startswith("{") and "JSON.stringify" in raw_body:
            continue
        if not raw_body:
            findings.append(
                {
                    "code": "invalid_jsonld",
                    "severity": "high",
                    "message": f"JSON-LD script block #{idx} is empty",
                }
            )
            continue
        try:
            json.loads(raw_body)
        except (ValueError, RecursionError) as exc:
            findings.append(
                {
                    "code": "invalid_jsonld",
                    "severity": "high",
                    "message": f"JSON-LD script block #{idx} failed JSON parsing: {exc}",
                }
            )

    # 3. Missing canonical on full HTML documents or Next.js metadata files
    is_full_html = low_suffix in (".html", ".htm") and bool(_HTML_DOC_MARKER_RE.search(uncommented))
    is_next_meta = low_suffix in (".tsx", ".jsx", ".ts") and bool(_NEXT_META_MARKER_RE.search(uncommented))
    if is_full_html and not has_canonical:
        findings.append(
            {
                "code": "missing_canonical",
                "severity": "medium",
                "message": 'HTML document is missing <link rel="canonical" href="...">',
            }
        )
    elif is_next_meta and not (has_canonical or _has_next_field(uncommented, _ALTERNATES_START_RE, _CANONICAL_FIELD_RE)):
        findings.append(
            {
                "code": "missing_canonical",
                "severity": "medium",
                "message": "Next.js metadata export is missing alternates.canonical",
            }
        )

    return findings


def main(stdin_text: str | None = None, cwd: Path | None = None) -> int:
    work_dir = cwd if cwd is not None else Path.cwd()
    enabled, strict = _load_opt_in_config(work_dir)
    if not enabled:
        return 0

    raw = stdin_text if stdin_text is not None else sys.stdin.read()
    if not raw or not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return 0
    if not isinstance(payload, dict):
        return 0

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0

    raw_path = tool_input.get("file_path") or tool_input.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        return 0

    try:
        target = Path(raw_path)
        suffix = target.suffix.lower()
        filename = target.name
    except (OSError, ValueError):
        return 0

    if not is_target_path(target):
        return 0

    try:
        if not target.is_file() or target.is_symlink():
            return 0
        with target.open("rb") as stream:
            raw_bytes = stream.read(_MAX_READ_BYTES + 1)
        truncated = len(raw_bytes) > _MAX_READ_BYTES
        text = raw_bytes[:_MAX_READ_BYTES].decode("utf-8", errors="replace")
    except OSError:
        return 0

    findings = inspect_markup(text, suffix, filename=filename)
    if truncated:
        findings.append(
            {
                "code": "oversized_file",
                "severity": "medium",
                "message": (
                    f"File exceeds {_MAX_READ_BYTES}-byte scan limit; "
                    "only the first 512 KiB was inspected."
                ),
            }
        )
    if not findings:
        return 0

    message = f"[geo-seo-guard] {len(findings)} issue(s) in {target.name}:"
    for item in findings:
        # Keep file-controlled header and meta values out of the model context.
        detail = "Detected noindex directive" if item["code"] == "accidental_noindex" else item["message"]
        line = f"\n- [{item['severity'].upper()}] {item['code']}: {detail}"
        if len(message) + len(line) > _MAX_CONTEXT_CHARS:
            message = message[:_MAX_CONTEXT_CHARS - 4] + "\n..."
            break
        message += line

    out = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": message,
        }
    }
    sys.stdout.write(json.dumps(out, ensure_ascii=True) + "\n")
    return 2 if strict and any(f["severity"] == "high" for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
