"""Site verification cli."""

import argparse
import html
import json
import os
import re
import stat
from collections import Counter
from contextlib import ExitStack
from importlib import resources
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


def skills_dir(facade):
    """Return the filesystem directory containing the bundled setup-* Agent Skills."""
    try:
        pkg_files = resources.files("parapro_aeo_setup_skills")
        candidates = []
        raw_paths = getattr(pkg_files, "_paths", None)
        if raw_paths:
            candidates.extend(Path(p) for p in raw_paths)
        else:
            candidates.append(Path(str(pkg_files)))
        for pkg_root in candidates:
            if pkg_root.is_dir() and any(pkg_root.glob("setup-*/SKILL.md")):
                return pkg_root
    except (ModuleNotFoundError, TypeError, OSError):
        pass
    local = Path(facade.__file__).resolve().parent / "skills"
    if local.is_dir():
        return local
    raise facade.Refused("bundled skills directory not found")


def handle_tool(facade, name, arguments, *, allowed_hosts):
    """Synchronous MCP tools/call adapter. Keep the allowlist outside model input."""
    try:
        tool = next((t for t in facade.TOOLS if t["name"] == name), None)
        if (
            not tool
            or not isinstance(arguments, dict)
            or arguments.keys() - tool["inputSchema"]["properties"].keys()
        ):
            raise facade.Refused("unsupported tool or arguments")
        if isinstance(allowed_hosts, str):
            raise facade.Refused("unapproved host")
        try:
            normalized_hosts = {
                h.lower() for h in allowed_hosts if isinstance(h, str)
            }
        except TypeError:
            raise facade.Refused("unapproved host") from None
        if urlsplit(facade.clean_url(arguments.get("url"))).hostname not in normalized_hosts:
            raise facade.Refused("unapproved host")
        props = tool["inputSchema"]["properties"]
        for key, value in arguments.items():
            if props[key].get("type") == "boolean" and not isinstance(value, bool):
                raise facade.Refused(f"{key} must be a boolean")
            if props[key].get("type") == "string" and not isinstance(value, str):
                raise facade.Refused(f"{key} must be a string")
        result = (facade.crawl if name == "crawl" else facade.verify_setup)(**arguments)
    except (facade.Refused, TypeError, UnicodeError, RecursionError) as exc:
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": str(exc)
                    if isinstance(exc, facade.Refused)
                    else ("nesting depth exceeded" if isinstance(exc, RecursionError) else "invalid arguments"),
                }
            ],
        }
    return {
        "structuredContent": result,
        "content": [{"type": "text", "text": json.dumps(result)}],
        "isError": False,
    }


def _is_linked_entry(path):
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
    except OSError:
        return False
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse_flag and (getattr(st, "st_file_attributes", 0) & reparse_flag))


def _validate_output_path(path):
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("invalid report output path")
    candidate = Path(raw)
    if _is_linked_entry(candidate):
        raise ValueError("refusing linked report output path")
    parent = candidate.parent.resolve(strict=True)
    if not parent.is_dir():
        raise ValueError("output must be a regular file in an existing directory")
    resolved_target = parent / candidate.name
    if _is_linked_entry(resolved_target) or (resolved_target.exists() and not resolved_target.is_file()):
        raise ValueError("output must be a regular file in an existing directory")
    return resolved_target


def _check_paths(parser, json_out, md_out):
    try:
        checked = []
        for path in (json_out, md_out):
            if path is None:
                continue
            checked.append(_validate_output_path(path))
        if len(checked) == 2 and (
            checked[0] == checked[1]
            or (checked[0].exists() and checked[1].exists() and checked[0].samefile(checked[1]))
        ):
            parser.error("--json-out and --md-out must use different files")
    except (OSError, ValueError, RuntimeError):
        parser.error("invalid report output path")


def _rollback_reports(replaced):
    for abs_path, backup in reversed(replaced):
        try:
            if _is_linked_entry(abs_path):
                continue
            if backup is not None and backup.exists():
                backup.replace(abs_path)
            else:
                abs_path.unlink(missing_ok=True)
        except OSError:
            pass


def _write_reports(files):
    if not files:
        return
    # Prepare both files first. Close each temporary file before replacing on Windows.
    with ExitStack() as cleanup:
        pending = []
        last_index = len(files) - 1
        for index, (path, text) in enumerate(files):
            abs_path = _validate_output_path(path)
            backup = None
            if index < last_index and abs_path.exists():
                with NamedTemporaryFile("wb", dir=abs_path.parent, delete=False) as btmp:
                    backup = Path(btmp.name)
                    cleanup.callback(backup.unlink, missing_ok=True)
                    btmp.write(abs_path.read_bytes())
            with NamedTemporaryFile("w", dir=abs_path.parent, delete=False, encoding="utf-8", newline="\n") as tmp:
                temporary = Path(tmp.name)
                cleanup.callback(temporary.unlink, missing_ok=True)
                tmp.write(text + "\n")
            pending.append((temporary, abs_path, backup))
        replaced = []
        try:
            for temporary, abs_path, backup in pending:
                if _is_linked_entry(abs_path):
                    raise ValueError("refusing linked report output path")
                try:
                    if any(abs_path.samefile(prev) for prev, _ in replaced):
                        raise ValueError("--json-out and --md-out must use different files")
                except FileNotFoundError:
                    pass
                temporary.replace(abs_path)
                replaced.append((abs_path, backup))
        except (OSError, ValueError):
            _rollback_reports(replaced)
            raise


def _one_line(value):
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())


def _markdown_text(value):
    text = html.escape(_one_line(value), quote=False)
    return re.sub(r"([\\`*_{}\[\]#~])", r"\\\1", text)


def _overview(command, report):
    pages = report["pages"] if command == "crawl" else [report["page"]]
    seed = pages[0]
    findings = report.get("findings", [])
    counts = Counter(item["severity"] for item in findings)
    order = ("critical", "high", "medium", "low", "info")
    breakdown = ", ".join(f"{counts[label]} {label}" for label in order if counts[label])
    status = f"HTTP {seed['status']}" if seed["status"] else "no HTTP response"
    if seed.get("error"):
        status += f" ({seed['error']})"
    lines = [
        f"{command} | {report['host']}",
        f"Seed {status} | {seed.get('requested_url') or seed['url']}",
        f"Pages {len(pages)} | HTTP requests {report['http_requests']}",
        f"Findings {len(findings)}" + (f" ({breakdown})" if breakdown else ""),
    ]
    if report.get("sitemaps_checked"):
        lines.append(f"Sitemaps checked {len(report['sitemaps_checked'])} | URLs {report['sitemap_urls_count']}")
    if report.get("audit_complete") is False:
        lines.append("Incomplete audit | " + ", ".join(report.get("incomplete_reasons", [])))
    indexnow = report.get("indexnow", {})
    if indexnow.get("checked"):
        lines.append(
            f"IndexNow option {indexnow['option']} | Key matches {indexnow['matches']} "
            f"| Seed in scope {indexnow['in_scope']}"
        )
    preview = indexnow.get("dry_run")
    if preview:
        lines.append(f"IndexNow dry run | No submission sent | Ready {preview['ready']}")
        lines.extend(f"HTTP {code} | {meaning}" for code, meaning in preview["status_codes"].items())
    return lines


def _summary(command, report):
    lines = [_one_line(line) for line in _overview(command, report)]
    codes = Counter(f["code"] for f in report.get("findings", []))
    lines.extend(f"  {count} x {code}" for code, count in codes.most_common(10))
    if len(codes) > 10:
        lines.append(f"  and {len(codes) - 10} more finding types")
    return "\n".join(lines)


def _markdown_report(command, report):
    lines = ["# Site verification", ""]
    lines.extend(f"- {_markdown_text(line)}" for line in _overview(command, report))
    lines.extend(["", "## Findings", ""])
    if not report.get("findings"):
        lines.append("No findings reported.")
    for item in report.get("findings", []):
        lines.extend([
            f"### {item['severity'].upper()} · `{item['code']}`", "",
            _markdown_text(item["message"]), "",
            f"**Suggested fix**  {_markdown_text(item['fix'])}", "",
        ])
    return "\n".join(lines).rstrip()


def _emit_report(parser, command, report, output_format, json_out, md_out):
    files = []
    payload = json.dumps(report, indent=2) if json_out or output_format == "json" else ""
    if json_out:
        files.append((json_out, payload))
    if md_out:
        files.append((md_out, _markdown_report(command, report)))
    try:
        _write_reports(files)
    except (OSError, ValueError):
        parser.error("could not write report files")
    print(payload if output_format == "json" else _summary(command, report))


def main(facade, argv=None):
    parser = argparse.ArgumentParser(prog="geo-seo-site-verify", description=facade.__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for tool in facade.TOOLS:
        cmd = sub.add_parser(tool["name"], help=tool["description"], allow_abbrev=False)
        cmd.add_argument("url", help="public HTTPS URL, exact hostname only")
        cmd.add_argument(
            "--delay",
            type=float,
            default=1,
            help="seconds between GETs (0.25-30, default 1)",
        )
        cmd.add_argument(
            "--max-duration",
            type=float,
            default=facade.DEFAULT_BUDGET_SECONDS,
            help="total wall-clock budget in seconds (1-600, default 180)",
        )
        cmd.add_argument(
            "--strict",
            action="store_true",
            help="exit 1 for a non-info finding or incomplete coverage",
        )
        cmd.add_argument("--format", choices=("json", "summary"), default="json", help="stdout format (default json)")
        cmd.add_argument("--json-out", type=Path, help="also save the complete UTF-8 JSON report")
        cmd.add_argument("--md-out", type=Path, help="also save a Markdown report with findings and fixes")
        for name in ("max_sitemaps", "max_sitemap_urls"):
            option = facade.OPTIONS[name]
            cmd.add_argument(
                "--" + name.replace("_", "-"), type=int, default=option["default"],
                help=f"{option['description']} ({option['minimum']}-{option['maximum']}, default %(default)s)",
            )
        cmd.add_argument(
            "--allow-private",
            action="store_true",
            help="explicit opt-in for local/staging HTTP or private-IP audits (disables public-only SSRF guard)",
        )
        if tool["name"] == "crawl":
            cmd.add_argument(
                "--max-pages", type=int, default=10, help="1-100, default 10"
            )
            cmd.add_argument("--max-depth", type=int, default=2, help="0-10, default 2")
            cmd.add_argument(
                "--check-orphans",
                action="store_true",
                help="fetch sitemap and flag same-host URLs not linked from crawled HTML",
            )
            cmd.add_argument(
                "--check-sitemap-urls",
                action="store_true",
                help="probe unvisited same-host sitemap URLs for 4xx/5xx errors",
            )
        else:
            cmd.add_argument(
                "--html-limited-bots",
                help="compare a local Next.js regex literal such as '/GPTBot|ClaudeBot/i' against bot tokens",
            )
            cmd.add_argument(
                "--indexnow-key", help="check an IndexNow key file without submitting URLs"
            )
            cmd.add_argument(
                "--indexnow-key-location", metavar="URL",
                help="absolute same-origin option 2 keyLocation (requires --indexnow-key)",
            )
            cmd.add_argument(
                "--indexnow-dry-run", action="store_true",
                help="preview a redacted submission and explain HTTP 200/202/403/422 without sending it",
            )
            cmd.add_argument(
                "--check-markdown",
                action="store_true",
                help="probe Accept: text/markdown content negotiation and Vary: Accept",
            )
            cmd.add_argument(
                "--check-agent-ready",
                action="store_true",
                help="probe /index.md, /.well-known/* agent discovery endpoints (RFC v0.2.0 + SHA-256), and common agent-guessed URLs",
            )
            cmd.add_argument(
                "--check-ai-reachability",
                action="store_true",
                help="probe seed URL with OAI-SearchBot, Claude-SearchBot, PerplexityBot, and Googlebot UAs to detect silent CDN/WAF blocks",
            )
    sub.add_parser(
        "skills-dir",
        help="Print the path to bundled setup-* Agent Skills",
        allow_abbrev=False,
    )
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    if command == "skills-dir":
        try:
            print(facade.skills_dir())
            return 0
        except facade.Refused as exc:
            parser.error(str(exc))
    strict = args.pop("strict")
    output_format = args.pop("format")
    json_out, md_out = args.pop("json_out"), args.pop("md_out")
    _check_paths(parser, json_out, md_out)
    try:
        report = (facade.crawl if command == "crawl" else facade.verify_setup)(**args)
    except (facade.Refused, UnicodeError, RecursionError) as exc:
        parser.error("nesting depth exceeded" if isinstance(exc, RecursionError) else str(exc))
    _emit_report(parser, command, report, output_format, json_out, md_out)
    primary = report["pages"][0] if command == "crawl" else report["page"]
    ok = primary["status"] == 200 and not primary["error"]
    if strict and (
        any(f.get("severity") != "info" for f in (report.get("findings") or []))
        or report.get("audit_complete") is False
    ):
        ok = False
    return 0 if ok else 1
