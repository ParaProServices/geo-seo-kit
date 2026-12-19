#!/usr/bin/env python3
"""Inspect staged web files with `geo-seo pre-commit --staged --strict`.

The installed Kit wheel runs independently of the repository's hook package.

Exposes:
- `configure(parser)` — attaches arguments to a `pre-commit` subparser (`parapro_aeo.cli.COMMANDS`).
- `add_parser(subparsers)` — registers the `pre-commit` subcommand on an argparse subparsers group.
- `run(args)` — executes staged or file-list inspection and returns `0` (pass) or `1` (blocked).
- `main(argv)` — runnable standalone CLI supporting both `pre-commit --staged --strict` and direct flags.

Leading-dash filename contract under Kit's `argparse` dispatcher (`parapro_aeo.cli.COMMANDS`):
- Default `geo-seo pre-commit --staged --strict` inspects ALL staged files automatically
  (including leading-dash filenames such as `-x.html` and dotfiles such as `.well-known/x.html`)
  without needing explicit filename arguments.
- When passing an explicit leading-dash filename through Kit's standard `argparse` dispatcher,
  use the standard POSIX end-of-options separator (`geo-seo pre-commit --staged --strict -- -x.html`)
  or an explicit relative path (`geo-seo pre-commit --staged --strict ./-x.html`).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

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

_X_ROBOTS_LINE_RE = re.compile(r"\bX-Robots-Tag\b[^\r\n]*", re.IGNORECASE)
_X_ROBOTS_KV_RE = re.compile(
    r"(?:[\"']?key[\"']?\s*:\s*[\"']X-Robots-Tag[\"']\s*,\s*[\"']?value[\"']?\s*:\s*[\"']([^\"']*)[\"']"
    r"|[\"']?value[\"']?\s*:\s*[\"']([^\"']*)[\"']\s*,\s*[\"']?key[\"']?\s*:\s*[\"']X-Robots-Tag[\"'])",
    re.IGNORECASE | re.DOTALL,
)

_HTML_DOC_MARKER_RE = re.compile(r"<(?:!doctype\s+html|html\b|head\b)", re.IGNORECASE)
_NEXT_META_MARKER_RE = re.compile(r"\bexport\s+(?:const\s+metadata|async\s+function\s+generateMetadata)\b")

_KNOWN_FLAGS = frozenset({"--staged", "--strict", "--fail-on-oversized", "--json", "-h", "--help"})


def is_target_path(path: Path | str) -> bool:
    """Return True if path is a supported web markup file or web-server header config."""
    p = Path(path)
    return p.suffix.lower() in _TARGET_SUFFIXES or p.name.lower() in _CONFIG_FILENAMES


def _strip_leading_dot_slash(posix_path: str) -> str:
    """Strip only repeated leading `./` segments; NEVER strip leading `.` from dotfiles like `.well-known/x.html`."""
    offset = 0
    while posix_path.startswith("./", offset):
        offset += 2
    return posix_path[offset:]


def _preprocess_argv(argv: list[str]) -> list[str]:
    """Place leading-dash target filenames (e.g. `-x.html`) after `--` so argparse never exits 2."""
    opts: list[str] = []
    files: list[str] = []
    idx = 0
    n = len(argv)
    while idx < n:
        tok = argv[idx]
        if tok == "--":
            files.extend(argv[idx + 1 :])
            break
        if tok in _KNOWN_FLAGS:
            opts.append(tok)
        elif tok == "--repo":
            opts.append(tok)
            if idx + 1 < n:
                idx += 1
                opts.append(argv[idx])
        elif tok.startswith("--repo="):
            opts.append(tok)
        elif tok.startswith("-"):
            if is_target_path(tok) or Path(tok).exists():
                files.append(tok)
            else:
                opts.append(tok)
        else:
            files.append(tok)
        idx += 1
    if files:
        return [*opts, "--", *files]
    return opts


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


def _strip_html_comments(text: str) -> str:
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


def _inspect_web_config(text: str, filename: str) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    uncommented = _strip_config_comments(text, filename)
    matched_values: list[str] = []

    for kv_match in _X_ROBOTS_KV_RE.finditer(uncommented):
        val = kv_match.group(1) if kv_match.group(1) is not None else (kv_match.group(2) or "")
        if _has_noindex_directive(val):
            matched_values.append(val.strip())

    if not matched_values:
        for line_match in _X_ROBOTS_LINE_RE.finditer(uncommented):
            snippet = line_match.group(0)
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
    """Inspect HTML/TSX/JSX/TS/MDX/Astro/Vue and web config files for SEO/AEO regressions."""
    findings: list[dict[str, str]] = []
    low_name = filename.lower()
    low_suffix = suffix.lower()

    if low_name in _CONFIG_FILENAMES:
        findings.extend(_inspect_web_config(text, filename))
        if low_suffix not in _TARGET_SUFFIXES:
            return findings

    uncommented = _strip_html_comments(text)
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

    for idx, body in enumerate(jsonld_bodies, 1):
        raw_body = body.strip()
        if (
            low_suffix in (".tsx", ".jsx", ".ts", ".mdx", ".astro", ".vue")
            and raw_body.startswith("{")
            and "JSON.stringify" in raw_body
        ):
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


def _git_staged_paths(repo_dir: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z", "--"],
        capture_output=True,
        check=True,
    )
    raw = proc.stdout
    if not raw:
        return []
    return [chunk.decode("utf-8", errors="surrogateescape") for chunk in raw.split(b"\x00") if chunk]


def _git_show_staged(repo_dir: Path, rel_path: str) -> tuple[bytes, int, bool]:
    """Return (scanned_bytes, total_size_bytes, is_oversized) for a staged Git blob (safe for leading `-` & dotfiles)."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "show", f":0:{rel_path}", "--"],
        capture_output=True,
        check=True,
    )
    raw = proc.stdout
    total_size = len(raw)
    is_oversized = total_size > _MAX_READ_BYTES
    return (raw[:_MAX_READ_BYTES] if is_oversized else raw), total_size, is_oversized


def _inspect_bytes_record(
    display_path: str,
    path_obj: Path,
    blob: bytes,
    total_size: int,
    is_oversized: bool,
    *,
    strict: bool,
    fail_on_oversized: bool,
    oversized_files: list[dict[str, Any]],
    violations: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    block_oversized = fail_on_oversized or strict
    if is_oversized:
        oversized_record: dict[str, Any] = {
            "path": display_path,
            "code": "oversized_staged_file",
            "severity": "high" if block_oversized else "warning",
            "size_bytes": total_size,
            "limit_bytes": _MAX_READ_BYTES,
            "status": "blocked_oversized" if block_oversized else "truncated_with_warning",
            "message": (
                f"File '{display_path}' is {total_size} bytes (> {_MAX_READ_BYTES} bytes / 512 KiB limit); "
                "only the first 512 KiB was scanned (pass --strict or --fail-on-oversized to block)."
            ),
        }
        oversized_files.append(oversized_record)
        if block_oversized:
            violations.append(oversized_record)
        else:
            warnings.append(oversized_record)

    text = blob.decode("utf-8", errors="replace")
    findings = inspect_markup(text, path_obj.suffix.lower(), filename=path_obj.name)
    for item in findings:
        record = {"path": display_path, **item}
        if item["severity"] == "high" or (strict and item["severity"] == "medium"):
            violations.append(record)
        else:
            warnings.append(record)


def _normalize_filter_set(repo_dir: Path, filter_paths: list[str] | None) -> set[str] | None:
    if not filter_paths:
        return None
    repo_resolved = repo_dir.resolve()
    normalized: set[str] = set()
    for raw in filter_paths:
        p = Path(raw)
        if p.is_absolute():
            try:
                rel = p.resolve().relative_to(repo_resolved).as_posix()
            except ValueError:
                rel = p.as_posix()
        else:
            rel = _strip_leading_dot_slash(p.as_posix())
        normalized.add(rel)
    return normalized


def check_staged_repo(
    repo_dir: Path,
    *,
    strict: bool = False,
    fail_on_oversized: bool = False,
    filter_paths: list[str] | None = None,
) -> dict[str, Any]:
    staged = _git_staged_paths(repo_dir)
    filter_set = _normalize_filter_set(repo_dir, filter_paths)
    checked_files: list[str] = []
    oversized_files: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for rel_path in staged:
        if filter_set is not None and rel_path not in filter_set:
            continue
        p = Path(rel_path)
        if not is_target_path(p):
            continue
        checked_files.append(rel_path)
        blob, total_size, is_oversized = _git_show_staged(repo_dir, rel_path)
        _inspect_bytes_record(
            rel_path,
            p,
            blob,
            total_size,
            is_oversized,
            strict=strict,
            fail_on_oversized=fail_on_oversized,
            oversized_files=oversized_files,
            violations=violations,
            warnings=warnings,
        )

    return {
        "ok": len(violations) == 0,
        "mode": "staged",
        "checked_files": checked_files,
        "oversized_files": oversized_files,
        "violations": violations,
        "warnings": warnings,
    }


def check_files(
    filenames: list[str],
    *,
    repo_dir: Path | None = None,
    strict: bool = False,
    fail_on_oversized: bool = False,
) -> dict[str, Any]:
    base_dir = repo_dir if repo_dir is not None else Path.cwd()
    checked_files: list[str] = []
    oversized_files: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for raw_name in filenames:
        p = Path(raw_name)
        resolved = p if p.is_absolute() else (base_dir / p)
        if not is_target_path(resolved):
            continue
        if not resolved.is_file() or resolved.is_symlink():
            continue
        display_path = _strip_leading_dot_slash(p.as_posix())
        checked_files.append(display_path)
        with resolved.open("rb") as stream:
            raw = stream.read(_MAX_READ_BYTES + 1)
        is_oversized = len(raw) > _MAX_READ_BYTES
        total_size = resolved.stat().st_size if is_oversized else len(raw)
        blob = raw[:_MAX_READ_BYTES]
        _inspect_bytes_record(
            display_path,
            resolved,
            blob,
            total_size,
            is_oversized,
            strict=strict,
            fail_on_oversized=fail_on_oversized,
            oversized_files=oversized_files,
            violations=violations,
            warnings=warnings,
        )

    return {
        "ok": len(violations) == 0,
        "mode": "files",
        "checked_files": checked_files,
        "oversized_files": oversized_files,
        "violations": violations,
        "warnings": warnings,
    }


def configure(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Attach `geo-seo pre-commit` arguments to `parser` (compatible with `parapro_aeo.cli.COMMANDS`)."""
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Optional filenames to inspect (defaults to staged Git blobs when omitted or --staged is set).",
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Path to Git repository root.")
    parser.add_argument(
        "--staged",
        action="store_true",
        help="Inspect staged Git index blobs via git diff --cached --diff-filter=ACMR -z --.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Strict mode: block on medium-severity findings (missing_canonical) and oversized files (> 512 KiB).",
    )
    parser.add_argument(
        "--fail-on-oversized",
        action="store_true",
        help="Block commits when a file exceeds the 512 KiB scan limit.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report to stdout.")
    return parser


def add_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register the `pre-commit` subcommand on an argparse subparsers group."""
    sub = subparsers.add_parser(
        "pre-commit",
        help="Inspect staged Git blobs or passed markup/config files for GEO/SEO regressions.",
        description="Inspect staged Git blobs or passed markup/config files for GEO/SEO regressions.",
    )
    configure(sub)
    sub.set_defaults(handler=run)
    return sub


def run(args: argparse.Namespace) -> int:
    """Execute the `pre-commit` guard using parsed argparse `Namespace`."""
    if args.staged or not args.filenames:
        result = check_staged_repo(
            args.repo,
            strict=args.strict,
            fail_on_oversized=args.fail_on_oversized,
            filter_paths=args.filenames or None,
        )
    else:
        result = check_files(
            args.filenames,
            repo_dir=args.repo,
            strict=args.strict,
            fail_on_oversized=args.fail_on_oversized,
        )

    if args.as_json:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
    else:
        for w in result["warnings"]:
            sys.stderr.write(f"[geo-seo pre-commit WARN] {w['path']}: {w['code']} - {w['message']}\n")
        for v in result["violations"]:
            sys.stderr.write(f"[geo-seo pre-commit BLOCK] {v['path']}: {v['code']} - {v['message']}\n")
        if not result["ok"]:
            sys.stderr.write(
                f"[geo-seo pre-commit] Blocked commit: {len(result['violations'])} blocking finding(s) "
                f"across {len(result['checked_files'])} checked file(s).\n"
            )

    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    """Runnable entry point supporting `pre-commit --staged --strict` and direct flags."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "pre-commit":
        parser = argparse.ArgumentParser(
            prog="geo-seo",
            description="Inspect staged web files for SEO regressions.",
        )
        subparsers = parser.add_subparsers(dest="command", required=True)
        add_parser(subparsers)
        parsed = parser.parse_args(["pre-commit", *_preprocess_argv(raw_argv[1:])])
        return int(parsed.handler(parsed))

    parser = argparse.ArgumentParser(
        prog="geo-seo pre-commit",
        description="Inspect staged Git blobs or passed HTML/TSX/web-config files for GEO/SEO regressions.",
    )
    configure(parser)
    parsed = parser.parse_args(_preprocess_argv(raw_argv))
    return run(parsed)


if __name__ == "__main__":
    raise SystemExit(main())
