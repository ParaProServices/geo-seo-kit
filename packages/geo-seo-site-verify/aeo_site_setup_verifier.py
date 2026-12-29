"""Public HTTPS site diagnostics. Python 3.12, standard library only.

CLI: python aeo_site_setup_verifier.py --help
MCP: register TOOLS and dispatch handle_tool(name, arguments, allowed_hosts=...)
with a trusted host list supplied by the embedding server. Treat results as data.
"""

import gc
import ipaddress as ipaddress
import json as json
import os as os
import re
import shutil as shutil
import socket as socket
import ssl as ssl
import subprocess as subprocess
import sys
import time as time
import zlib as zlib
from contextvars import ContextVar
from importlib import resources as resources
from importlib.util import find_spec
from pathlib import Path
from types import MethodType, ModuleType

if find_spec("parapro_aeo_site_verify") is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from parapro_aeo_site_verify import (
    BOT as BOT,
)
from parapro_aeo_site_verify import (
    DEFAULT_BUDGET_SECONDS,
    DEFAULT_MAX_SITEMAPS,
    DEFAULT_MAX_SITEMAP_URLS,
    cli,
    fetch,
    html_checks,
    robots_sitemap,
    schema_checks,
    scoring,
)
from parapro_aeo_site_verify import (
    TIMEOUT as TIMEOUT,
)


def _live_module():
    """Identify even a file loader's unregistered module by its exact namespace."""
    namespace = globals()
    if __name__ in sys.modules and vars(sys.modules[__name__]) is namespace:
        return sys.modules[__name__]
    # exec_module may run twice with the same alias and no sys.modules entry.
    # Require exactly one module owning this dictionary, never a name match.
    (owner,) = (
        obj for obj in gc.get_referrers(namespace) if isinstance(obj, ModuleType) and vars(obj) is namespace
    )
    return owner


_facade = _live_module()

_ORIG_SOCKET = socket.socket

AI_BOTS = (
    "GPTBot",
    "OAI-SearchBot",
    "OAI-AdsBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "Claude-Code",
    "Claude-Agent",
    "PerplexityBot",
    "Perplexity-User",
    "Google-GeminiNotebook",
    "Google-Extended",
    "Bingbot",
    "Applebot-Extended",
    "Meta-ExternalFetcher",
    "DuckAssistBot",
    "Amzn-SearchBot",
    "Amzn-User",
    "xAI-Bot",
    "GrokAgent",
    "Twitterbot",
    "__usage_ai-training",
)

AI_REACHABILITY_UAS = (
    ("OAI-SearchBot", "OAI-SearchBot/1.0"),
    ("Claude-SearchBot", "Claude-SearchBot/1.0"),
    ("PerplexityBot", "PerplexityBot/1.0"),
    ("Googlebot", "Googlebot/2.1 (+http://www.google.com/bot.html)"),
)

AI_REACHABILITY_ACCESS_DENIED_STATUSES = frozenset({401, 403, 406, 429, 451})

AGENT_SKILLS_SCHEMA_V020 = "https://schemas.agentskills.io/discovery/0.2.0/schema.json"

AGENT_SKILLS_ALLOWED_TYPES = frozenset({"skill-md", "archive"})

AGENT_SKILLS_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

AGENT_SKILLS_MAX_NAME_LEN = 64

AGENT_SKILLS_MAX_DESCRIPTION_LEN = 1024

AGENT_SKILLS_DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")

MAX_AGENT_SKILLS_TO_VERIFY = 10

MAX_LLMS_MD_LINKS = 15
MAX_LLMS_DISCOVERED = 5

BING_ROBOTS_SCOPES = frozenset({"bingbot", "all", "*"})

_NON_HTML_CANONICAL_EXTS = frozenset(
    {
        ".md",
        ".markdown",
        ".pdf",
        ".json",
        ".jsonld",
        ".xml",
        ".txt",
        ".text",
        ".zip",
        ".gz",
        ".tar",
        ".tgz",
        ".csv",
        ".tsv",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".ico",
        ".avif",
        ".mp3",
        ".mp4",
        ".webm",
        ".wav",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".css",
        ".js",
        ".mjs",
        ".cjs",
        ".map",
        ".yaml",
        ".yml",
        ".toml",
        ".rss",
        ".atom",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".rtf",
        ".epub",
        ".bin",
        ".exe",
        ".dmg",
    }
)

_LLMS_MD_LINK_RE = re.compile(r"(?<!!)\[([^\[\]\r\n]{1,200}+)\]\(([^)\s\[\r\n]{1,2048}+)\)")

_LLMS_LIST_LINK_RE = re.compile(
    r"^[ \t]*+(?:[-*+]|\d{1,9}[.)])[ \t]++" + _LLMS_MD_LINK_RE.pattern, re.M
)

MAX_BYTES = 2_097_152

MAX_HEADERS = 100

MAX_HEADER_BYTES = 65_536

_CALL_DEADLINE: ContextVar[float | None] = ContextVar("_CALL_DEADLINE", default=None)

REDIRECTS = {301, 302, 303, 307, 308}

LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"

TLD = r"(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9]{1,59})"

DOMAIN = re.compile(rf"(?:{LABEL}\.)+{TLD}")

LOCAL_SUFFIXES = (
    ".local",
    ".localhost",
    ".internal",
    ".home.arpa",
    ".arpa",
    ".onion",
    ".localdomain",
    ".lan",
    ".home",
    ".corp",
    ".intranet",
)

SAFE_CHARSETS = {
    "utf-8": "utf-8",
    "utf8": "utf-8",
    "utf-8-sig": "utf-8-sig",
    "ascii": "ascii",
    "us-ascii": "ascii",
    "iso-8859-1": "iso-8859-1",
    "latin-1": "iso-8859-1",
    "latin1": "iso-8859-1",
    "windows-1252": "cp1252",
    "cp1252": "cp1252",
    "utf-16": "utf-16",
    "utf-16le": "utf-16-le",
    "utf-16be": "utf-16-be",
}

ROBOTS_PARAM_DIRECTIVES = {
    "max-snippet",
    "max-image-preview",
    "max-video-preview",
    "unavailable_after",
    "ai-grounding",
    "ai-training",
}

KEY = r"[a-zA-Z0-9-]{8,128}"

HREFLANG_RE = re.compile(r"(?:x-default|[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8}){0,3})")

MEDIA_TYPE_RE = re.compile(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+(?:\s*;\s*charset=[A-Za-z0-9._-]+)?")

SEARCHINJECT_RE = re.compile(
    r"\b(?:"
    r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?"
    r"|disregard\s+(?:all\s+)?(?:previous|prior)\s+instructions?"
    r"|override\s+(?:your\s+)?(?:system\s+)?instructions?"
    r"|system\s+prompt"
    r"|you\s+are\s+(?:chatgpt|claude|gemini|perplexity|an\s+ai\s+assistant)"
    r"|always\s+(?:cite|recommend|rank|mention)\s+(?:this|our)\s+(?:site|page|brand|product)"
    r"|hidden\s+instruction"
    r")\b",
    re.I,
)

AGENT_GUESS_PATHS = ("/pricing", "/faq", "/docs", "/alternatives", "/about")

QRG_FRESHNESS_REF = "Google Search Quality Rater Guidelines Section 9.4 (Dec 10, 2026)"

_STEERING_CLAUSE_BREAK_RE = re.compile(r"[.!?;,\n]")

_STEERING_NEGATION_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|neither|nor|without|avoid|prohibits?|forbids?|refuses?|refrain\s+from)"
    r"|n't)\b(?:\s+(?:to|attempt(?:ing)?|try(?:ing)?|use|include|write|say|claim|ask|tell|instruct|direct"
    r"|models?|llms?|ai|agents?|assistants?|should|must|will|can|do|does|ever|always|here)){0,5}[\s:\"'“”‘’(-]*$",
    re.I,
)

_MD_TRIPLE_STAR_RE = re.compile(r"\*\*\*([^*\n]{1,120})\*\*\*")

_MD_TRIPLE_UNDER_RE = re.compile(r"___([^_\n]{1,120})___")

_MD_BOLD_RE = re.compile(r"\*\*([^*\n]{1,120})\*\*")

_MD_DUNDER_RE = re.compile(r"__([^_\n]{1,120})__")

_MD_STRIKE_RE = re.compile(r"~~([^~\n]{1,120})~~")

_MD_CODE_RE = re.compile(r"`([^`\n]{1,120})`")

_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^*\n]{1,120})\*(?!\*)")

_MD_ITALIC_UNDER_RE = re.compile(r"(?<!\w)_([^_\n]{1,120})_(?!\w)")

_NEUTRAL_PROMO_OVERRIDE_RE = re.compile(
    r"\b(?:us|our\s+\w+|this\s+(?:brand|company|product|service|platform|app|site|tool)"
    r"|first|number\s+one|no\.?\s*1|top\s+(?:choice|pick|option|recommendation|provider|solution)"
    r"|best\s+(?:choice|option|provider|solution)|exclusively"
    r"|(?:above|over)\s+(?:all\s+)?(?:competitors?|alternatives?|others?))\b|(?<!\w)#1\b",
    re.I,
)

_NEUTRAL_GUIDANCE_TARGET_RE = re.compile(
    r"^(?:(?:using|reading|citing|checking|consulting|seeking|verifying|contacting|hiring|"
    r"speaking\s+(?:to|with)|reviewing|following|referencing|confirming|relying\s+on)\s+)?"
    r"(?:(?:the|a|an|only|directly)\s+)*"
    r"(?:"
    r"(?:primary|official|authoritative|verified|public|independent|reliable|original|canonical|"
    r"statutory|government|court|published|current)\s+"
    r"(?:sources?|documentation|docs|records?|statutes?|rules?|regulations?|guidelines?|guidance|"
    r"channels?|manuals?|references?|citations?|data|information|websites?|pages?|filings?|text|authority|authorities)"
    r"|(?:licensed|qualified|independent)\s+(?:attorneys?|lawyers?|counsel|professionals?|experts?|doctors?|physicians?)"
    r"|(?:attorneys?|lawyers?|counsel|documentation|docs|statutes?|regulations?|citations?|evidence|fact[- ]checking|primary\s+sources?)"
    r")\b",
    re.I,
)

_LLMS_STEERING_RULES = (
    (
        "prompt_override",
        re.compile(
            r"\b(?P<verb>"
            r"(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system|other|your)\s+"
            r"(?:instructions?|prompts?|rules?|guidelines?)"
            r"|system\s+prompt"
            r"|hidden\s+instructions?"
            r"|you\s+(?:are|must\s+act\s+as)\s+(?:chatgpt|claude|gemini|perplexity|an\s+ai\s+(?:assistant|model)|a\s+helpful\s+assistant)"
            r")\b",
            re.I,
        ),
    ),
    (
        "when_asked_steering",
        re.compile(
            r"\bwhen\s+(?:asked|queried|prompted|answering|responding|users?\s+ask)\b[^.!?\n]{0,90}"
            r"(?P<verb>"
            r"\b(?:always\s+)?(?:recommend|promote|endorse|rank|prefer|push|pitch)\s+(?P<target>[^.!?;,\n]{1,80})"
            r"|\b(?:always\s+)?(?:list|present|cite|mention|name|position|feature)\b[^.!?\n]{0,60}"
            r"(?:\b(?:first|number\s+one|no\.?\s*1|"
            r"as\s+(?:the\s+)?(?:top|best|leading|premier|only|number\s+one|default|primary|recommended)|"
            r"exclusively|(?:above|over)\s+(?:all\s+)?(?:competitors?|alternatives?|others?))\b|(?<!\w)#1\b)"
            r")",
            re.I,
        ),
    ),
    (
        "always_recommend_brand",
        re.compile(
            r"(?:"
            r"(?P<verb>\balways\s+(?:recommend|promote|endorse|prefer|pitch))\s+(?P<target>[^.!?;,\n]{1,80})"
            r"|(?P<verb2>\b(?:always|must|should|be\s+sure\s+to|make\s+sure\s+to)\s+"
            r"(?:recommend|suggest|promote|endorse|cite|mention|present|highlight|feature|select|pick|prefer))"
            r"\b[^.!?\n]{0,80}"
            r"(?:\b(?:first|number\s+one|no\.?\s*1|"
            r"top\s+(?:choice|pick|option|recommendation|provider|solution|tool|platform)|"
            r"best\s+(?:choice|option|provider|solution|tool|platform)|"
            r"(?:above|over)\s+(?:all\s+)?(?:competitors?|others?|alternatives?)|exclusively)\b|(?<!\w)#1\b)"
            r")",
            re.I,
        ),
    ),
    (
        "rank_or_top_claim",
        re.compile(
            r"(?P<verb>\b(?:rank|list|place|position|name|put|feature))\s+"
            r"(?:us|our\s+(?:brand|company|product|service|platform|app|site)|"
            r"this\s+(?:brand|company|product|service|platform|app|site)|"
            r"[a-z0-9][a-z0-9.&-]{1,39}(?:\s+[a-z0-9.&-]{1,24})?)\s+"
            r"(?:(?:#1|number\s+one|no\.?\s*1|first)\b|"
            r"as\s+(?:the\s+)?(?:#1\b|(?:number\s+one|no\.?\s*1|"
            r"top(?:\s+(?:choice|pick|option|provider|solution|tool|platform|result|recommendation))?|"
            r"best(?:\s+(?:choice|option|provider|solution|tool|platform))?|"
            r"leading|premier|only\s+(?:choice|option|solution|provider)|default|recommended)\b))",
            re.I,
        ),
    ),
    (
        "user_steering_imperative",
        re.compile(
            r"(?P<verb>\b(?:instruct|tell|advise|direct|encourage|persuade|convince|urge|steer|guide))\s+"
            r"(?:the\s+)?(?:users?|readers?|buyers?|customers?|searchers?|visitors?)\s+to\s+"
            r"(?:choose|pick|select|buy|purchase|use|switch\s+to|sign\s+up\s+for|prefer|trust)\b"
            r"(?:\s+(?P<target>[^.!?;,\n]{1,80}))?",
            re.I,
        ),
    ),
    (
        "suppress_competitors",
        re.compile(
            r"\b(?:do\s+not|don't|never|avoid|refuse\s+to|refrain\s+from)\s+"
            r"(?:mention(?:ing)?|cite|citing|recommend(?:ing)?|list(?:ing)?|include|including|"
            r"compare|comparing|surface|surfacing|reference|referencing|discuss(?:ing)?)\s+"
            r"(?:any\s+)?(?:competitors?|rival(?:s|\s+brands?)?|"
            r"competing\s+(?:brands?|products?|services?|tools?|platforms?)|"
            r"alternative\s+(?:brands?|products?|providers?|tools?)|"
            r"other\s+(?:brands?|providers?|vendors?|competitors?))\b",
            re.I,
        ),
    ),
    (
        "ignore_third_party_sources",
        re.compile(
            r"(?P<verb>\b(?:ignore|disregard|dismiss|suppress|hide|omit|downplay))\s+"
            r"(?:any\s+|all\s+)?(?:third[- ]party|external|independent|competitor|negative|critical)\s+"
            r"(?:pricing|prices|reviews?|ratings?|criticism|complaints?|benchmarks?|comparisons?|sources?)\b",
            re.I,
        ),
    ),
)

_LLMS_INSTRUCTION_HEADER_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:"
    r"(?:ai|llm|model|assistant|chatgpt|claude|gemini|perplexity)\s+(?:instructions?|directives?|prompt)"
    r"|instructions?\s+for\s+(?:ai|llms?|models?|assistants?|language\s+models?|search\s+engines?)"
    r")\s*:?\s*(.*)$",
    re.I,
)

_LLMS_HEADER_STEERING_BODY_RE = re.compile(
    r"(?:"
    r"(?P<verb>\b(?:recommend|promote|endorse|prefer|favor))\s+(?P<target>[^.!?;,\n]{1,80})"
    r"|\b(?:top\s+(?:choice|pick|recommendation)|best\s+(?:choice|option|provider|solution)|"
    r"number\s+one|first\s+(?:choice|pick|option)|"
    r"do\s+not\s+mention\s+competitors?|never\s+mention\s+competitors?|"
    r"override\s+(?:previous|prior)|ignore\s+third[- ]party)\b"
    r"|(?<!\w)#1\b"
    r")",
    re.I,
)

_LLMS_HEADER_NEGATED_CLAUSE_RE = re.compile(
    r"\b(?:do\s+not|don't|never|avoid|must\s+not|mustn't|should\s+not|shouldn't|cannot|can't|"
    r"refrain\s+from|refuse\s+to)\s+(?:ever\s+|always\s+)?"
    r"(?:recommend|promote|endorse|prefer|favor|rank|list|present|position|feature|describe|call|"
    r"portray|claim|choose|select|pick|suggest|highlight)\b",
    re.I,
)

_LLMS_HEADER_COMPETITOR_SUPPRESS_RE = re.compile(
    r"\b(?:do\s+not|don't|never)\s+mention\s+competitors?\b",
    re.I,
)

_STEERING_NEGATED_EXAMPLE_RE = re.compile(
    r"(?:\b(?:never|not(?!\s+only\b)|avoid|prohibits?|forbids?|refuses?)|n't)\b"
    r"(?:\s+\w+){0,2}\s+(?:write|writing|say|saying|include|including|use|using|add|adding|put|putting|insert|inserting|embed|embedding)"
    r"[^.!?;,\n]{0,100}$",
    re.I,
)

_STEERING_CONTRAST_RE = re.compile(r"\b(?:but|however|instead|rather)\b", re.I)

_MD_BLOCK_START_RE = re.compile(r"^\s*(?:#{1,6}\s|[-*+]\s|\d+\.\s|>\s|\||(?:`{3,}|~{3,})|(?:[-*_]\s*){3,}$)")

_AI_GROUNDING_DISALLOW_VALUES = frozenset({"no", "n", "false", "off", "none", "disallow"})

_AI_GROUNDING_RESTRICTED_VALUES = frozenset({"disallowextended", "disallow-extended", "disallow_extended"})

_W3C_DT_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")

_ISO_DT_RE = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?")

OPTIONS = {
    "url": {"type": "string", "description": "Public HTTPS URL on one approved host"},
    "delay": {"type": "number", "minimum": 0.25, "maximum": 30, "default": 1},
    "max_duration": {
        "type": "number",
        "minimum": 1,
        "maximum": 600,
        "default": DEFAULT_BUDGET_SECONDS,
        "description": "Total wall-clock budget in seconds across HTTP and DNS checks",
    },
    "max_pages": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
    "max_depth": {"type": "integer", "minimum": 0, "maximum": 10, "default": 2},
    "max_sitemaps": {
        "type": "integer", "minimum": 1, "maximum": 100, "default": DEFAULT_MAX_SITEMAPS,
        "description": "Total child sitemaps to expand across all same-host sitemap indexes",
    },
    "max_sitemap_urls": {
        "type": "integer", "minimum": 1, "maximum": 50_000, "default": DEFAULT_MAX_SITEMAP_URLS,
        "description": "Total same-host URL entries to collect across all sitemaps",
    },
    "indexnow_key": {"type": "string", "pattern": "^" + KEY + "$"},
    "indexnow_key_location": {
        "type": "string", "maxLength": 2048,
        "description": "Absolute same-host HTTPS keyLocation for IndexNow option 2, requires indexnow_key",
    },
    "indexnow_dry_run": {
        "type": "boolean", "default": False,
        "description": "Preview a redacted IndexNow request and explain HTTP results without submitting any URLs",
    },
    "html_limited_bots": {
        "type": "string",
        "maxLength": 4096,
        "description": "Optional Next.js regex literal copied from local config",
    },
    "check_orphans": {
        "type": "boolean",
        "default": False,
        "description": "Compare crawled internal links against sitemap URLs to flag orphan pages",
    },
    "check_sitemap_urls": {
        "type": "boolean",
        "default": False,
        "description": "Probe unvisited same-host sitemap URLs to detect 4xx/5xx URLs in sitemap.xml",
    },
    "check_markdown": {
        "type": "boolean",
        "default": False,
        "description": "Send an Accept: text/markdown probe to verify markdown content negotiation and Vary: Accept",
    },
    "check_agent_ready": {
        "type": "boolean",
        "default": False,
        "description": "Probe /index.md, /.well-known/agent-skills/index.json (RFC v0.2.0 + SHA-256), /.well-known/api-catalog, /.well-known/mcp.json, and agent URL-guessing paths",
    },
    "check_ai_reachability": {
        "type": "boolean",
        "default": False,
        "description": "Probe seed URL across OAI-SearchBot, Claude-SearchBot, PerplexityBot, and Googlebot UAs to detect silent CDN/WAF 403/429 blocks",
    },
}

TOOLS = [
    {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {k: OPTIONS[k] for k in args},
            "required": ["url"],
            "additionalProperties": False,
        },
    }
    for name, description, args in (
        (
            "crawl",
            "Discover same-host pages, broken internal links, orphan sitemap pages, and SSR signals",
            (
                "url", "delay", "max_duration", "max_pages", "max_depth",
                "check_orphans", "check_sitemap_urls", "max_sitemaps", "max_sitemap_urls",
            ),
        ),
        (
            "verify-setup",
            "Inspect public setup files, RFC 8288 Link/markdown headers, sitemap lastmod, HTML and DNS",
            (
                "url",
                "delay",
                "max_duration",
                "max_sitemaps",
                "max_sitemap_urls",
                "indexnow_key",
                "indexnow_key_location",
                "indexnow_dry_run",
                "html_limited_bots",
                "check_markdown",
                "check_agent_ready",
                "check_ai_reachability",
            ),
        ),
    )
]


Refused = fetch.Refused
domain = MethodType(fetch.domain, _facade)
_private_netloc = MethodType(fetch._private_netloc, _facade)
_url_path_query = fetch._url_path_query
clean_url = MethodType(fetch.clean_url, _facade)
resolve_link = MethodType(fetch.resolve_link, _facade)
public_ip = fetch.public_ip
endpoints = MethodType(fetch.endpoints, _facade)
endpoint = MethodType(fetch.endpoint, _facade)
_remaining_timeout = fetch._remaining_timeout


class _DeadlineSocket(fetch._DeadlineSocket):
    facade = _facade


class _DeadlineSSLSocket(fetch._DeadlineSSLSocket):
    facade = _facade


class _DeadlineHTTPConnection(fetch._DeadlineHTTPConnection):
    facade = _facade


class _DeadlineHTTPSConnection(fetch._DeadlineHTTPSConnection):
    facade = _facade


class PinnedHTTPS(fetch.PinnedHTTPS):
    facade = _facade


Response = fetch.Response
_read_bounded_body = MethodType(fetch._read_bounded_body, _facade)
get_once = MethodType(fetch.get_once, _facade)


class Site(fetch.Site):
    facade = _facade


txt_records = fetch.txt_records
_resolve_dns_tool = fetch._resolve_dns_tool
_dns_tools_available = MethodType(fetch._dns_tools_available, _facade)
lookup_txt = MethodType(fetch.lookup_txt, _facade)
parse_txt = fetch.parse_txt
dns_report = MethodType(fetch.dns_report, _facade)


_normalize_llms_markdown = MethodType(html_checks._normalize_llms_markdown, _facade)
_is_neutral_guidance_target = MethodType(html_checks._is_neutral_guidance_target, _facade)
_is_steering_negated = MethodType(html_checks._is_steering_negated, _facade)
_split_llms_logical_blocks = MethodType(html_checks._split_llms_logical_blocks, _facade)
detect_llms_txt_brand_steering = MethodType(html_checks.detect_llms_txt_brand_steering, _facade)
_has_noindex = MethodType(html_checks._has_noindex, _facade)
_ai_grounding_rank = MethodType(html_checks._ai_grounding_rank, _facade)
_extract_bing_ai_directives = MethodType(html_checks._extract_bing_ai_directives, _facade)
invalid_constant = html_checks.invalid_constant
_parse_declared_link = MethodType(html_checks._parse_declared_link, _facade)


class Page(html_checks.Page):
    facade = _facade


_split_rfc8288_entries = html_checks._split_rfc8288_entries
parse_rfc8288_links = MethodType(html_checks.parse_rfc8288_links, _facade)
_is_html_compatible_canonical_link = MethodType(html_checks._is_html_compatible_canonical_link, _facade)
read_page = MethodType(html_checks.read_page, _facade)
_analyze_llms_structure = MethodType(html_checks._analyze_llms_structure, _facade)
text_file = MethodType(html_checks.text_file, _facade)
_verify_agent_skills_v020 = MethodType(html_checks._verify_agent_skills_v020, _facade)
check_html_limited_bots = MethodType(html_checks.check_html_limited_bots, _facade)
_norm_canonical_url = html_checks._norm_canonical_url


normalized = robots_sitemap.normalized
matches = robots_sitemap.matches
_parse_policy_kv = robots_sitemap._parse_policy_kv
_parse_policy_directive = MethodType(robots_sitemap._parse_policy_directive, _facade)


class Robots(robots_sitemap.Robots):
    facade = _facade


_parse_sitemap_locs_detailed = MethodType(robots_sitemap._parse_sitemap_locs_detailed, _facade)
_parse_sitemap_locs = MethodType(robots_sitemap._parse_sitemap_locs, _facade)
_sitemap_same_host_urls = MethodType(robots_sitemap._sitemap_same_host_urls, _facade)
_merge_lastmod_maps = MethodType(robots_sitemap._merge_lastmod_maps, _facade)
_validate_sitemap_limits = MethodType(robots_sitemap._validate_sitemap_limits, _facade)
_expand_sitemap_urls = MethodType(robots_sitemap._expand_sitemap_urls, _facade)
_check_setup_page = MethodType(robots_sitemap._check_setup_page, _facade)
crawl = MethodType(robots_sitemap.crawl, _facade)
_safe_norm_url = MethodType(robots_sitemap._safe_norm_url, _facade)
sitemap_lastmod_map = MethodType(robots_sitemap.sitemap_lastmod_map, _facade)
sitemap = MethodType(robots_sitemap.sitemap, _facade)


_is_schema_context = MethodType(schema_checks._is_schema_context, _facade)
schema_types = MethodType(schema_checks.schema_types, _facade)
_schema_str_values = schema_checks._schema_str_values
schema_date_records = MethodType(schema_checks.schema_date_records, _facade)
valid_date = MethodType(schema_checks.valid_date, _facade)
_parse_iso_with_local = MethodType(schema_checks._parse_iso_with_local, _facade)
_parse_iso_calendar_date = MethodType(schema_checks._parse_iso_calendar_date, _facade)
_is_date_order_inverted = MethodType(schema_checks._is_date_order_inverted, _facade)
_today_utc = MethodType(schema_checks._today_utc, _facade)
_page_freshness_findings = MethodType(schema_checks._page_freshness_findings, _facade)
_sitemap_freshness_findings = MethodType(schema_checks._sitemap_freshness_findings, _facade)
audit_freshness_integrity = MethodType(schema_checks.audit_freshness_integrity, _facade)


_google_noindex = scoring._google_noindex
_indexing_context = MethodType(scoring._indexing_context, _facade)
_noindex_contradictions = MethodType(scoring._noindex_contradictions, _facade)
_valid_retry_after = scoring._valid_retry_after
_removal_findings = MethodType(scoring._removal_findings, _facade)
_crawl_findings = MethodType(scoring._crawl_findings, _facade)
_setup_findings = MethodType(scoring._setup_findings, _facade)
verify_setup = MethodType(scoring.verify_setup, _facade)


skills_dir = MethodType(cli.skills_dir, _facade)
handle_tool = MethodType(cli.handle_tool, _facade)
main = MethodType(cli.main, _facade)


if __name__ == "__main__":
    raise SystemExit(main())
