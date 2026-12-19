"""Gap 3: Next.js App Router SEO/AEO/GEO scaffold generator (robots, sitemap, llms.txt, JSON-LD, AI telemetry)."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .common import check_output_parents, distinct, emit, is_linked, publish, report_options, require

AI_CRAWLERS = (
    "OAI-SearchBot",
    "ChatGPT-User",
    "GPTBot",
    "PerplexityBot",
    "Perplexity-User",
    "Claude-SearchBot",
    "Claude-User",
    "ClaudeBot",
    "Google-Extended",
    "GrokAgent",
    "xAI-Bot",
)
# Tokens are emitted unescaped inside JS regex literals (htmlLimitedBots), so keep them to the
# character set that needs no escaping there and that the site verifier's literal check accepts.
assert all(re.fullmatch(r"[A-Za-z0-9-]+", b) for b in AI_CRAWLERS)


def _validate_site_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("site_url must be a public https:// origin (e.g. https://example.com)")
    return f"https://{parts.netloc.lower()}"


def _clean_routes(routes: list[str] | None) -> list[str]:
    cleaned = ["/"]
    for r in routes or []:
        p = r.strip()
        if not p:
            continue
        if not p.startswith("/"):
            p = "/" + p
        if p != "/" and p.endswith("/"):
            p = p.rstrip("/")
        if p not in cleaned:
            cleaned.append(p)
    return cleaned


def _clean_route_dates(route_dates: dict[str, str] | None, pub_routes: list[str]) -> dict[str, str]:
    """Validate caller-supplied per-route modification dates (YYYY-MM-DD)."""
    cleaned: dict[str, str] = {}
    for route, value in (route_dates or {}).items():
        path = _clean_routes([str(route)])[-1] if str(route).strip() else ""
        if path not in pub_routes:
            raise ValueError(f"route_dates names a route that is not published: {route!r}")
        text = str(value).strip()
        try:
            valid = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text)) and date.fromisoformat(text)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"route_dates[{route!r}] must be a YYYY-MM-DD date, got {value!r}")
        cleaned[path] = text
    return cleaned


def _sitemap_entry(route: str, dates: dict[str, str]) -> str:
    modified = f", lastModified: {_js_str(dates[route])}" if route in dates else ""
    return f"  {{ path: {_js_str(route)}{modified}, priority: {1.0 if route == '/' else 0.8} }},"


def _js_str(value: str) -> str:
    return json.dumps(value)


def generate_nextjs_files(
    *,
    site_name: str,
    site_url: str,
    description: str,
    routes: list[str] | None = None,
    disallow: list[str] | None = None,
    ai_train: bool = True,
    route_dates: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return relative-path -> file-content map of production Next.js App Router SEO/AEO files.

    ``route_dates`` maps a published route to its real last-modified date (YYYY-MM-DD).
    Routes without a supplied date get no ``lastModified`` field in the sitemap.
    """
    if not site_name.strip():
        raise ValueError("site_name must be non-empty")
    if not description.strip():
        raise ValueError("description must be non-empty")
    origin = _validate_site_url(site_url)
    pub_routes = _clean_routes(routes)
    dates = _clean_route_dates(route_dates, pub_routes)
    disallowed = [
        ("/" + d.strip().lstrip("/")) for d in (disallow or ["/api/", "/dashboard/", "/login"]) if d.strip()
    ]
    # `/A|B/i` (no group) is equivalent for `.test()` and is the shape site-verify can evaluate.
    bot_regex = "/" + "|".join(AI_CRAWLERS) + "/i"

    robots_ts = f"""import type {{ MetadataRoute }} from "next";

const SITE_URL = {_js_str(origin)};
const DISALLOW = {json.dumps(disallowed)};

export default function robots(): MetadataRoute.Robots {{
  return {{
    rules: [
      {{ userAgent: "*", allow: "/", disallow: DISALLOW }},
{chr(10).join(f'      {{ userAgent: {_js_str(b)}, allow: "/", disallow: DISALLOW }},' for b in AI_CRAWLERS)}
    ],
    sitemap: `${{SITE_URL}}/sitemap.xml`,
    host: SITE_URL,
  }};
}}
"""

    sitemap_ts = f"""import type {{ MetadataRoute }} from "next";

const SITE_URL = {_js_str(origin)};
const PUBLIC_ROUTES: Array<{{ path: string; lastModified?: string; priority: number }}> = [
{chr(10).join(_sitemap_entry(r, dates) for r in pub_routes)}
];

export default function sitemap(): MetadataRoute.Sitemap {{
  return PUBLIC_ROUTES.map((entry) => ({{
    url: entry.path === "/" ? `${{SITE_URL}}/` : `${{SITE_URL}}${{entry.path}}`,
    ...(entry.lastModified ? {{ lastModified: new Date(entry.lastModified) }} : {{}}),
    changeFrequency: entry.path === "/" ? "weekly" : "monthly",
    priority: entry.priority,
  }}));
}}
"""

    heading = _js_str("# " + site_name.strip())
    summary = _js_str("> " + description.strip())
    links = "\n".join(f'  {_js_str(f"- [{r}]({origin}{r})")},' for r in pub_routes)

    llms_route_ts = f"""import {{ NextResponse }} from "next/server";

const BODY = [
  {heading},
  "",
  {summary},
  "",
  "## Public Pages",
{links}
  "",
].join("\\n");

export async function GET() {{
  return new NextResponse(BODY, {{
    status: 200,
    headers: {{
      "Content-Type": "text/markdown; charset=utf-8",
      "Cache-Control": "public, max-age=3600, s-maxage=3600",
    }},
  }});
}}
"""

    jsonld_tsx = r"""import React from "react";

interface JsonLdProps {
  data: Record<string, unknown> | Array<Record<string, unknown>>;
}

export function JsonLd({ data }: JsonLdProps) {
  const safeJson = JSON.stringify(data).replace(/</g, "\\u003c");
  return (
    <script
      type="application/ld+json"
      dangerouslySetInnerHTML={{ __html: safeJson }}
    />
  );
}
"""

    ai_referrer_ts = """export type AiReferrerEngine =
  | "chatgpt"
  | "perplexity"
  | "claude"
  | "gemini"
  | "google_ai_uk"
  | "grok"
  | "copilot"
  | "meta_ai"
  | "deepseek";

const HOST_RULES: ReadonlyArray<readonly [string, AiReferrerEngine]> = [
  ["chatgpt.com", "chatgpt"],
  ["chat.openai.com", "chatgpt"],
  ["perplexity.ai", "perplexity"],
  ["claude.ai", "claude"],
  ["gemini.google.com", "gemini"],
  ["grok.com", "grok"],
  ["copilot.microsoft.com", "copilot"],
  ["meta.ai", "meta_ai"],
  ["chat.deepseek.com", "deepseek"],
];

/** Detect Google UK Search Generative AI click parameter (googsrc=ai-uk). */
export function hasGoogleAiUkParam(urlOrPath: string | null | undefined): boolean {
  if (!urlOrPath) return false;
  try {
    const parsed = new URL(urlOrPath, "https://local.invalid");
    return parsed.searchParams.get("googsrc")?.toLowerCase() === "ai-uk";
  } catch {
    return false;
  }
}

export function classifyAiReferrer(
  referrer: string,
  landingUrl?: string,
): { engine: AiReferrerEngine; host: string } | null {
  if (landingUrl && hasGoogleAiUkParam(landingUrl)) {
    let host = "google.co.uk";
    if (referrer) {
      try {
        const refParsed = new URL(referrer);
        if (refParsed.protocol === "https:" || refParsed.protocol === "http:") {
          host = refParsed.hostname.toLowerCase();
        }
      } catch {
        // Keep default google.co.uk when referrer is absent or malformed
      }
    }
    return { engine: "google_ai_uk", host };
  }
  if (!referrer) return null;
  try {
    const parsed = new URL(referrer);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return null;
    const host = parsed.hostname.toLowerCase();
    if (parsed.searchParams.get("googsrc")?.toLowerCase() === "ai-uk") {
      return { engine: "google_ai_uk", host };
    }
    for (const [domain, engine] of HOST_RULES) {
      if (host === domain || host.endsWith(`.${domain}`)) {
        return { engine, host: domain };
      }
    }
  } catch {
    return null;
  }
  return null;
}
"""

    ai_bot_telemetry_ts = f"""const AI_BOT_RULES: ReadonlyArray<readonly [string, RegExp]> = [
{chr(10).join(f'  [{_js_str(b)}, /{re.escape(b)}/i],' for b in AI_CRAWLERS)}
];

export interface AiBotHit {{
  bot: string;
  pathname: string;
  ts: string;
}}

/** Classify known AI crawlers without logging IPs, query strings, cookies, or PII. */
export function classifyAiBot(userAgent: string | null | undefined): string | null {{
  if (!userAgent) return null;
  for (const [name, pattern] of AI_BOT_RULES) {{
    if (pattern.test(userAgent)) return name;
  }}
  return null;
}}

export function buildAiBotLogEvent(userAgent: string | null | undefined, pathname: string): AiBotHit | null {{
  const bot = classifyAiBot(userAgent);
  if (!bot) return null;
  return {{
    bot,
    pathname: pathname.split("?")[0] || "/",
    ts: new Date().toISOString(),
  }};
}}
"""

    next_config_snippet = f"""// Add inside next.config.ts so Next.js streams full blocking SSR <head> metadata to AI crawlers:
// Ref: https://nextjs.org/docs/app/api-reference/config/next-config-js/htmlLimitedBots
export const htmlLimitedBots = {bot_regex};
"""

    metadata_ts = f"""import type {{ Metadata }} from "next";

export const SITE_URL = {_js_str(origin)};
export const SITE_NAME = {_js_str(site_name.strip())};

""" + r"""
type SearchParams = Record<string, string | string[] | undefined>;
const TRACKING = new Set(["fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "ref", "srsltid"]);
const FACETS = new Set(["filter", "filters", "sort", "sortby", "sort_by", "sortorder", "order", "orderby", "search", "q", "query"]);

function isFacet(key: string): boolean {
  const name = key.toLowerCase();
  return FACETS.has(name) || /^filters?(\[|_)/.test(name);
}

export function stripTrackingParams(params: URLSearchParams): URLSearchParams {
  const clean = new URLSearchParams();
  params.forEach((value, key) => {
    const name = key.toLowerCase();
    if (!name.startsWith("utm_") && !TRACKING.has(name)) clean.append(key, value);
  });
  clean.sort();
  return clean;
}

export function queryRobots(params: URLSearchParams): Metadata {
  let noindex = false;
  params.forEach((_, key) => { if (isFacet(key)) noindex = true; });
  return noindex ? { robots: { index: false, follow: true } } : {};
}

// In a page's generateMetadata, pass searchParams: await searchParams.
export function buildPageMetadata(input: {
  title: string;
  description: string;
  path: string;
  searchParams?: SearchParams;
  canonicalParams?: string[];
}): Metadata {
  const url = new URL(SITE_URL + "/" + input.path.replace(/^\/+/, ""));
  const pathname = url.pathname;
  let end = pathname.length;
  while (end > 1 && pathname[end - 1] === "/") end--;
  if (end < pathname.length) url.pathname = pathname.slice(0, end);
  url.hash = "";
  for (const [key, value] of Object.entries(input.searchParams ?? {})) {
    if (value === undefined) continue;
    url.searchParams.delete(key);
    for (const item of Array.isArray(value) ? value : [value]) url.searchParams.append(key, item);
  }
  const clean = stripTrackingParams(url.searchParams);
  const policy = queryRobots(clean);
  const allowed = new Set(input.canonicalParams ?? []);
  url.search = "";
  clean.forEach((value, key) => {
    if (allowed.has(key) && !isFacet(key)) url.searchParams.append(key, value);
  });
  const canonical = url.href;
  return {
    // A noindex facet gets a robots directive without a competing canonical link.
    ...policy,
    ...(policy.robots ? {} : { alternates: { canonical } }),
    title: input.title,
    description: input.description,
    openGraph: {
      title: input.title,
      description: input.description,
      url: canonical,
      siteName: SITE_NAME,
      type: "website",
    },
    twitter: {
      card: "summary_large_image",
      title: input.title,
      description: input.description,
    },
  };
}
"""

    train_sig = "yes" if ai_train else "no"
    train_cu = "y" if ai_train else "n"
    index_md_route_ts = f"""import {{ NextResponse }} from "next/server";

const SITE_URL = {_js_str(origin)};
const MARKDOWN = [
  {heading},
  "",
  {summary},
  "",
  "## Key Public Pages",
{links}
  "",
].join("\\n");

export async function GET() {{
  const approxTokens = Math.max(1, Math.ceil(MARKDOWN.length / 4));
  return new NextResponse(MARKDOWN, {{
    status: 200,
    headers: {{
      "Content-Type": "text/markdown; charset=utf-8",
      "Vary": "Accept",
      "x-markdown-tokens": String(approxTokens),
      "Content-Signal": "search=yes, ai-input=yes, ai-train={train_sig}",
      "Content-Usage": "search=y, ai-use=y, train-ai={train_cu}",
      "Link": `<${{SITE_URL}}/llms.txt>; rel="describedby"; type="text/markdown"`,
      "Cache-Control": "public, max-age=3600, s-maxage=3600",
    }},
  }});
}}
"""

    agent_skills_json = json.dumps(
        {
            "schema_version": "0.1",
            "site": origin,
            "name": site_name.strip(),
            "llms_txt": f"{origin}/llms.txt",
            "markdown_index": f"{origin}/index.md",
            "content_signal": f"search=yes, ai-input=yes, ai-train={train_sig}",
            "content_usage": f"search=y, ai-use=y, train-ai={train_cu}",
            "skills": [],
        },
        indent=2,
    ) + "\n"

    attribution_survey_tsx = """"use client";

import React from "react";

export const AI_DISCOVERY_CHANNELS = [
  { value: "chatgpt", label: "ChatGPT" },
  { value: "perplexity", label: "Perplexity" },
  { value: "gemini", label: "Google AI Overviews / AI Mode" },
  { value: "google_ai_uk", label: "Google AI (UK)" },
  { value: "claude", label: "Claude" },
  { value: "copilot", label: "Microsoft Copilot" },
  { value: "grok", label: "Grok" },
  { value: "google_search", label: "Google Search" },
  { value: "youtube", label: "YouTube" },
  { value: "referral", label: "Referral / Colleague" },
  { value: "other", label: "Other" },
] as const;

/** Query parameter observed on Google UK Search Generative AI referral clicks (googsrc=ai-uk). */
export const GOOGLE_AI_UK_QUERY_PARAM = "googsrc";
export const GOOGLE_AI_UK_QUERY_VALUE = "ai-uk";

export function detectTechnicalAiSource(referrer: string, searchParams?: URLSearchParams): string {
  if (searchParams?.get(GOOGLE_AI_UK_QUERY_PARAM)?.toLowerCase() === GOOGLE_AI_UK_QUERY_VALUE) {
    return "google_ai_uk";
  }
  return referrer ? referrer : "direct";
}

export function AiAttributionSurvey({
  value,
  onChange,
}: {
  value: string;
  onChange: (channel: string) => void;
}) {
  return (
    <label className="block text-sm">
      <span>How did you hear about us? (Optional)</span>
      <select
        name="discovery_source"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="mt-1 block w-full rounded border px-3 py-2"
      >
        <option value="">Select an option…</option>
        {AI_DISCOVERY_CHANNELS.map((channel) => (
          <option key={channel.value} value={channel.value}>
            {channel.label}
          </option>
        ))}
      </select>
    </label>
  );
}
"""

    return {
        "app/robots.ts": robots_ts,
        "app/sitemap.ts": sitemap_ts,
        "app/llms.txt/route.ts": llms_route_ts,
        "app/index.md/route.ts": index_md_route_ts,
        "public/.well-known/agent-skills/index.json": agent_skills_json,
        "components/JsonLd.tsx": jsonld_tsx,
        "components/AiAttributionSurvey.tsx": attribution_survey_tsx,
        "lib/ai-referrer.ts": ai_referrer_ts,
        "lib/ai-bot-telemetry.ts": ai_bot_telemetry_ts,
        "lib/metadata.ts": metadata_ts,
        "next.config.htmlLimitedBots.snippet.ts": next_config_snippet,
    }


def write_scaffold(
    out_dir: Path,
    *,
    site_name: str,
    site_url: str,
    description: str,
    routes: list[str] | None = None,
    disallow: list[str] | None = None,
    ai_train: bool = True,
    force: bool = False,
    report_paths: tuple[Path | None, ...] = (),
    route_dates: dict[str, str] | None = None,
) -> dict[str, Any]:
    require(not is_linked(out_dir), f"Refusing linked output directory: {out_dir}")
    if out_dir.exists():
        require(out_dir.is_dir(), f"Output path is not a directory: {out_dir}")
    files_map = generate_nextjs_files(
        site_name=site_name,
        site_url=site_url,
        description=description,
        routes=routes,
        disallow=disallow,
        ai_train=ai_train,
        route_dates=route_dates,
    )
    targets: dict[Path, str] = {}
    for rel, content in files_map.items():
        dest = out_dir / rel
        check_output_parents(out_dir, dest)
        if dest.exists() and not force:
            raise ValueError(f"Refusing to overwrite existing file (pass --force): {dest}")
        targets[dest] = content
    if report_paths:
        distinct(*targets, *report_paths)
    for dest in targets:
        dest.parent.mkdir(parents=True, exist_ok=True)
    publish(targets)
    return {
        "ok": True,
        "site_name": site_name.strip(),
        "site_url": _validate_site_url(site_url),
        "out_dir": str(out_dir.resolve()),
        "files_written": sorted(files_map.keys()),
    }


def configure(parser) -> None:
    parser.add_argument("--site-name", required=True, help="Canonical brand/site name")
    parser.add_argument("--site-url", required=True, help="Canonical HTTPS origin (https://example.com)")
    parser.add_argument("--description", required=True, help="One-sentence site summary for llms.txt & metadata")
    parser.add_argument("--route", action="append", default=[], help="Additional public route (repeatable, e.g. /pricing)")
    parser.add_argument("--disallow", action="append", default=[], help="Disallowed robots.txt prefix (repeatable)")
    parser.add_argument(
        "--lastmod",
        action="append",
        default=[],
        metavar="ROUTE=YYYY-MM-DD",
        help="Real last-modified date for a published route (repeatable). Routes without one get no sitemap lastModified",
    )
    parser.add_argument("--out-dir", required=True, type=Path, help="Destination directory for generated Next.js files")
    parser.add_argument(
        "--ai-train",
        choices=("yes", "no"),
        default="yes",
        help="Content-Signal ai-train / Content-Usage train-ai value for public pages (default: yes)",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite existing files in --out-dir")
    report_options(parser)


def _parse_lastmod(values: list[str]) -> dict[str, str]:
    dates: dict[str, str] = {}
    for item in values:
        route, sep, value = item.partition("=")
        require(bool(sep) and route.strip() and value.strip(), f"--lastmod expects ROUTE=YYYY-MM-DD, got {item!r}")
        dates[route.strip()] = value.strip()
    return dates


def run(args) -> int:
    res = write_scaffold(
        args.out_dir,
        site_name=args.site_name,
        site_url=args.site_url,
        description=args.description,
        routes=args.route or None,
        disallow=args.disallow or None,
        ai_train=(args.ai_train == "yes"),
        force=args.force,
        report_paths=(args.json_out, args.md_out),
        route_dates=_parse_lastmod(args.lastmod) or None,
    )
    md_lines = [
        f"# Next.js App Router GEO/SEO Scaffold ({res['site_name']})",
        "",
        f"Origin: `{res['site_url']}`",
        "",
        "## Files Written",
        *(f"- `{p}`" for p in res["files_written"]),
        "",
    ]
    emit(args, res, "\n".join(md_lines))
    return 0
