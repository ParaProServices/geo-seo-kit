"""Site verification cli."""

import argparse
import json
from importlib import resources
from pathlib import Path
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
            help="exit 1 if any non-info structured finding is reported",
        )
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
                "--indexnow-key", help="check the root key file without submitting URLs"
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
    try:
        report = (facade.crawl if command == "crawl" else facade.verify_setup)(**args)
    except (facade.Refused, UnicodeError, RecursionError) as exc:
        parser.error("nesting depth exceeded" if isinstance(exc, RecursionError) else str(exc))
    print(json.dumps(report, indent=2))
    primary = report["pages"][0] if command == "crawl" else report["page"]
    ok = primary["status"] == 200 and not primary["error"]
    if strict and (
        any(f.get("severity") != "info" for f in (report.get("findings") or []))
        or report.get("audit_complete") is False
    ):
        ok = False
    return 0 if ok else 1
