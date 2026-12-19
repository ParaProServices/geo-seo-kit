"""Public HTTPS site diagnostics. Python 3.12, standard library only.

CLI: python aeo_site_setup_verifier.py --help
MCP: register TOOLS and dispatch handle_tool(name, arguments, allowed_hosts=...)
with a trusted host list supplied by the embedding server. Treat results as data.
"""

import argparse
from collections import Counter, deque
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import http.client
from importlib import resources
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from urllib.parse import quote, urljoin, urlsplit
import xml.etree.ElementTree as ET
import zlib

_ORIG_SOCKET = socket.socket

BOT = "AEOSiteVerifier"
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
_LLMS_MD_LINK_RE = re.compile(r"\[([^\[\]\r\n]{1,200}+)\]\(([^)\s\[\r\n]{1,2048}+)\)")
_LLMS_LIST_LINK_RE = re.compile(r"^[ \t]*+[-*+][ \t]++\[([^\[\]\r\n]{1,200}+)\]\(([^)\s\[\r\n]{1,2048}+)\)", re.M)
MAX_BYTES = 2_097_152
MAX_HEADERS = 100
MAX_HEADER_BYTES = 65_536
TIMEOUT = 10
DEFAULT_BUDGET_SECONDS = 180.0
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
MEDIA_TYPE_RE = re.compile(
    r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+(?:\s*;\s*charset=[A-Za-z0-9._-]+)?"
)


class Refused(ValueError):
    """Fixed messages only. Avoid echoing user input and server data."""


def domain(value):
    if not isinstance(value, str) or len(value) > 253 or not DOMAIN.fullmatch(value):
        raise Refused("expected a fully qualified ASCII DNS name")
    name = value.lower()
    if name.endswith(LOCAL_SUFFIXES):
        raise Refused("local or special-use domain")
    return name


def _private_netloc(parts):
    host = parts.hostname
    if not host:
        raise Refused("invalid host")
    try:
        ip = ipaddress.ip_address(host)
        host_repr = f"[{ip}]" if ip.version == 6 else str(ip)
    except ValueError:
        name = host.lower()
        if not re.fullmatch(rf"(?:localhost|(?:{LABEL}\.)*{LABEL})", name):
            raise Refused("invalid host")
        host_repr = name
    try:
        port = parts.port
    except ValueError:
        raise Refused("invalid port") from None
    default_port = 443 if parts.scheme == "https" else 80
    if port is not None and not (1 <= port <= 65535):
        raise Refused("invalid port")
    if port is None or port == default_port:
        return host_repr
    return f"{host_repr}:{port}"


def _url_path_query(url):
    parts = urlsplit(url)
    path = parts.path or "/"
    return path + ("?" + parts.query if parts.query else "")


def clean_url(value, host=None, *, allow_private=False, expected_scheme=None):
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or re.search(r"[\s\\\x00-\x1f\x7f]", value)
    ):
        raise Refused("invalid URL")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise Refused("invalid HTTPS host") from None
    if allow_private:
        if (
            parts.scheme not in ("http", "https")
            or parts.username
            or parts.password
            or "@" in parts.netloc
        ):
            raise Refused("only HTTP/HTTPS without credentials")
        if expected_scheme is not None and parts.scheme != expected_scheme:
            raise Refused("scheme mismatch")
        netloc = _private_netloc(parts)
        if host is not None and netloc != host:
            raise Refused("off host")
        origin = f"{parts.scheme}://{netloc}"
    else:
        try:
            name = domain(parts.hostname)
        except ValueError:
            raise Refused("invalid HTTPS host") from None
        if parts.scheme != "https" or parts.netloc.lower() not in (name, name + ":443"):
            raise Refused("only HTTPS on port 443 without credentials")
        if host is not None and name != host:
            raise Refused("off host")
        origin = "https://" + name
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if any(part in (".", "..") for part in normalized(path).split("/")):
        raise Refused("ambiguous dot segment")
    query = quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
    url = origin + path + ("?" + query if query else "")
    if len(url) > 2048 or re.search(r"%(?![0-9A-Fa-f]{2})", url):
        raise Refused("invalid URL encoding")
    return url


def resolve_link(base, href, host=None, *, allow_private=False, expected_scheme=None):
    if not isinstance(href, str):
        raise Refused("invalid link")
    href = href.strip(" \t")
    if not href or re.search(r"[\x00-\x1f\\\x7f]", href):
        raise Refused("invalid link")
    joined = urljoin(base, href)
    try:
        return clean_url(
            joined,
            host,
            allow_private=allow_private,
            expected_scheme=expected_scheme,
        )
    except (ValueError, UnicodeError):
        if host is not None and not allow_private:
            try:
                parts = urlsplit(joined)
                other = domain(parts.hostname)
            except ValueError:
                other = None
            if other and other != host and parts.scheme == "https":
                raise Refused(
                    f"invalid off-host redirect to {other}; rerun with that exact hostname"
                ) from None
        raise Refused("invalid or off-host link") from None


def public_ip(address):
    ip = ipaddress.ip_address(address)
    # Include platform services and transition ranges even on older 3.12 patches.
    if not ip.is_global or ip.is_multicast or ip.is_reserved or "%" in address:
        return False
    if ip.version == 4:
        return (
            address != "168.63.129.16"
            and ip not in ipaddress.ip_network("192.0.0.0/24")
            and ip not in ipaddress.ip_network("192.88.99.0/24")
        )
    return ip in ipaddress.ip_network("2000::/3") and not any(
        ip in ipaddress.ip_network(block)
        for block in ("2001::/23", "2002::/16", "3fff::/20")
    )


def endpoint(host):
    answers = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)
    if not answers:
        raise Refused("no addresses")
    for family, _, _, _, addr in answers:
        if family not in (socket.AF_INET, socket.AF_INET6) or not public_ip(addr[0]):
            raise Refused("non-public address")
    # Prefer IPv4 when both are available. Never resolve the name again on connect.
    chosen = min(answers, key=lambda item: item[0] != socket.AF_INET)
    return chosen[0], chosen[4][0]


def _remaining_timeout(deadline, cap=TIMEOUT):
    if deadline is None:
        return cap
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise TimeoutError("time budget")
    return min(cap, max(0.05, rem))


class _DeadlineSocket(socket.socket):
    def __init__(self, *args, deadline=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline = deadline

    def recv(self, bufsize, flags=0):
        self.settimeout(_remaining_timeout(self._deadline))
        return super().recv(bufsize, flags)

    def recv_into(self, buffer, nbytes=0, flags=0):
        self.settimeout(_remaining_timeout(self._deadline))
        return super().recv_into(buffer, nbytes, flags)


class _DeadlineSSLSocket(ssl.SSLSocket):
    _deadline = None

    def recv(self, buflen=1024, flags=0):
        self.settimeout(_remaining_timeout(self._deadline))
        return super().recv(buflen, flags)

    def recv_into(self, buffer, nbytes=None, flags=0):
        self.settimeout(_remaining_timeout(self._deadline))
        return super().recv_into(buffer, nbytes, flags)


class _DeadlineHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, timeout=TIMEOUT, deadline=None):
        super().__init__(host, port=port, timeout=timeout)
        self._deadline = deadline

    def connect(self):
        answers = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not answers:
            raise OSError("no addresses")
        last_exc = None
        for family, socktype, proto, _, sockaddr in answers:
            sock = None
            try:
                if socket.socket is _ORIG_SOCKET:
                    sock = _DeadlineSocket(family, socktype, proto, deadline=self._deadline)
                else:
                    sock = socket.socket(family, socktype, proto)
                sock.settimeout(_remaining_timeout(self._deadline))
                sock.connect(sockaddr)
                sock.settimeout(_remaining_timeout(self._deadline))
                self.sock = sock
                return
            except OSError as exc:
                last_exc = exc
                if sock is not None:
                    sock.close()
        if last_exc is not None:
            raise last_exc


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, timeout=TIMEOUT, deadline=None):
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if isinstance(ctx, ssl.SSLContext):
            ctx.sslsocket_class = _DeadlineSSLSocket
        super().__init__(host, port=port, timeout=timeout, context=ctx)
        self._deadline = deadline

    def connect(self):
        answers = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not answers:
            raise OSError("no addresses")
        last_exc = None
        for family, socktype, proto, _, sockaddr in answers:
            raw = None
            try:
                if socket.socket is _ORIG_SOCKET:
                    raw = _DeadlineSocket(family, socktype, proto, deadline=self._deadline)
                else:
                    raw = socket.socket(family, socktype, proto)
                raw.settimeout(_remaining_timeout(self._deadline))
                raw.connect(sockaddr)
                raw.settimeout(_remaining_timeout(self._deadline))
                wrapped = self._context.wrap_socket(raw, server_hostname=self.host)
                if isinstance(wrapped, _DeadlineSSLSocket):
                    wrapped._deadline = self._deadline
                wrapped.settimeout(_remaining_timeout(self._deadline))
                self.sock = wrapped
                return
            except OSError as exc:
                last_exc = exc
                if raw is not None:
                    raw.close()
        if last_exc is not None:
            raise last_exc


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, timeout=TIMEOUT, deadline=None):
        super().__init__(host, timeout=timeout)
        self._deadline = deadline

    def _remaining(self):
        return _remaining_timeout(self._deadline)

    def connect(self):
        family, ip = endpoint(self.host)
        sock_cls = _DeadlineSocket if socket.socket is _ORIG_SOCKET else socket.socket
        sock_kwargs = {"deadline": self._deadline} if sock_cls is _DeadlineSocket else {}
        with sock_cls(family, socket.SOCK_STREAM, **sock_kwargs) as raw:
            raw.settimeout(self._remaining())
            raw.connect((ip, 443))
            raw.settimeout(self._remaining())
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            if isinstance(ctx, ssl.SSLContext):
                ctx.sslsocket_class = _DeadlineSSLSocket
            self.sock = ctx.wrap_socket(
                raw, server_hostname=self.host
            )
            if isinstance(self.sock, _DeadlineSSLSocket):
                self.sock._deadline = self._deadline
            self.sock.settimeout(self._remaining())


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


def _normalize_llms_markdown(text):
    out = text
    for _ in range(2):
        prev = out
        for tok, pat in (
            ("***", _MD_TRIPLE_STAR_RE),
            ("___", _MD_TRIPLE_UNDER_RE),
            ("**", _MD_BOLD_RE),
            ("__", _MD_DUNDER_RE),
            ("~~", _MD_STRIKE_RE),
            ("`", _MD_CODE_RE),
            ("*", _MD_ITALIC_STAR_RE),
            ("_", _MD_ITALIC_UNDER_RE),
        ):
            if tok in out:
                out = pat.sub(r"\1", out)
        if out == prev:
            break
    return out


def _is_neutral_guidance_target(target):
    cleaned = (target or "").strip(" \t\"'“”‘’()[]")
    if not cleaned:
        return False
    if _NEUTRAL_PROMO_OVERRIDE_RE.search(cleaned):
        return False
    return bool(_NEUTRAL_GUIDANCE_TARGET_RE.match(cleaned))


def _is_steering_negated(line, start):
    prefix = _STEERING_CLAUSE_BREAK_RE.split(line[max(0, start - 160) : start])[-1]
    prefix = _STEERING_CONTRAST_RE.split(prefix)[-1]
    return bool(_STEERING_NEGATION_RE.search(prefix) or _STEERING_NEGATED_EXAMPLE_RE.search(prefix))


def _split_llms_logical_blocks(normalized_text):
    """Group paragraph line continuations into logical blocks while keeping headers/lists distinct."""
    blocks = []
    cur_line = None
    cur_parts = []

    def _flush():
        nonlocal cur_line, cur_parts
        if cur_parts:
            blocks.append((cur_line, _normalize_llms_markdown(" ".join(cur_parts))))
            cur_line = None
            cur_parts = []

    for idx, raw_line in enumerate(normalized_text.splitlines()):
        lineno = idx + 1
        stripped = raw_line.strip()
        if not stripped:
            _flush()
            continue
        norm_single = _normalize_llms_markdown(stripped)
        if _LLMS_INSTRUCTION_HEADER_RE.match(norm_single) or _MD_BLOCK_START_RE.match(stripped):
            _flush()
            if norm_single.startswith("#") or norm_single.startswith("---") or _LLMS_INSTRUCTION_HEADER_RE.match(norm_single):
                blocks.append((lineno, norm_single))
            else:
                cur_line = lineno
                cur_parts = [stripped]
            continue
        if cur_line is None:
            cur_line = lineno
            cur_parts = [stripped]
        else:
            cur_parts.append(stripped)
    _flush()
    return blocks


def detect_llms_txt_brand_steering(text):
    """Deterministically detect self-promotional AI steering directives in llms.txt content.

    Strictly stdlib, bounded O(n) regexes (zero ReDoS), and negation-safe so factual
    Citation Guidance sections (e.g. non-law-firm disclaimers, statutory citation rules,
    and canonical pricing links) produce zero false positives.
    """
    if not isinstance(text, str) or not text.strip():
        return {"detected": False, "match_count": 0, "rules_triggered": [], "matches": []}
    normalized_text = text.replace("\u2019", "'").replace("\u2018", "'")
    blocks = _split_llms_logical_blocks(normalized_text)
    matches = []
    rules = set()
    seen = set()

    def _record(rule_id, lineno, excerpt):
        clean_excerpt = " ".join(excerpt.split())[:120]
        sig = (rule_id, lineno, clean_excerpt.casefold())
        if sig in seen:
            return
        seen.add(sig)
        rules.add(rule_id)
        if len(matches) < 15:
            matches.append({"rule": rule_id, "line": lineno, "excerpt": clean_excerpt})

    for b_idx, (lineno, line) in enumerate(blocks):
        if not line.strip():
            continue
        for rule_id, pattern in _LLMS_STEERING_RULES:
            for m in pattern.finditer(line):
                if _is_steering_negated(line, m.start()):
                    continue
                groups = m.groupdict()
                verb_pos = None
                for gname in ("verb", "verb2"):
                    if gname in groups and m.start(gname) != -1:
                        verb_pos = m.start(gname)
                        break
                if verb_pos is not None and verb_pos != m.start() and _is_steering_negated(line, verb_pos):
                    continue
                target = groups.get("target")
                if target is not None and _is_neutral_guidance_target(target):
                    continue
                _record(rule_id, lineno, m.group(0))
        hm = _LLMS_INSTRUCTION_HEADER_RE.match(line)
        if hm:
            tail = (hm.group(1) or "").strip()
            body_lines = []
            if tail:
                body_lines.append((lineno, tail))
            for nxt_idx in range(b_idx + 1, min(len(blocks), b_idx + 8)):
                nxt_lineno, nxt = blocks[nxt_idx]
                if not nxt.strip():
                    continue
                if nxt.startswith("#") or nxt.startswith("---"):
                    break
                body_lines.append((nxt_lineno, nxt))
                if len(body_lines) >= 6:
                    break
            for bline_no, bline in body_lines:
                matched_header = False
                for clause in re.split(r"[.!?;]+", bline):
                    clause = clause.strip()
                    if not clause:
                        continue
                    for bm in _LLMS_HEADER_STEERING_BODY_RE.finditer(clause):
                        if _is_steering_negated(clause, bm.start()):
                            continue
                        prefix = _STEERING_CONTRAST_RE.split(clause[: bm.start()])[-1]
                        if (
                            not _LLMS_HEADER_COMPETITOR_SUPPRESS_RE.search(bm.group(0))
                            and _LLMS_HEADER_NEGATED_CLAUSE_RE.search(prefix)
                        ):
                            continue
                        target = bm.groupdict().get("target")
                        if target is not None and _is_neutral_guidance_target(target):
                            continue
                        _record("llm_instruction_header_steering", bline_no, f"{line.strip()[:60]} -> {bm.group(0)}")
                        matched_header = True
                        break
                    if matched_header:
                        break
                if matched_header:
                    break

    return {
        "detected": bool(matches),
        "match_count": len(matches),
        "rules_triggered": sorted(rules),
        "matches": matches,
    }


@dataclass
class Response:
    url: str
    status: int = 0
    body: bytes = b""
    mime: str = ""
    charset: str = ""
    location: str = ""
    error: str = ""
    link_header: bool = False
    link_headers: tuple = ()
    vary: str = ""
    x_robots_tag: str = ""
    x_robots_headers: tuple = ()
    content_signal: str = ""
    content_usage: str = ""
    x_markdown_tokens: str = ""
    requested_url: str = ""
    redirect_hops: int = 0
    redirect_chain: tuple = ()
    retry_after: str = ""

    @property
    def ok(self):
        return self.status == 200 and not self.error

    def summary(self):
        return {"status": self.status or None, "error": self.error or None}


def _read_bounded_body(r, conn, req_deadline, enc):
    """Read HTTP response body with strict MAX_BYTES cap for identity, gzip, and deflate streams."""
    if enc not in ("", "identity", "gzip", "x-gzip", "deflate"):
        return b"", "unsupported content encoding"
    if r.length is not None and r.length > MAX_BYTES:
        return b"", "body too large"

    if enc in ("", "identity"):
        data = bytearray()
        while True:
            sock = getattr(conn, "sock", None)
            if sock is not None and hasattr(sock, "settimeout"):
                try:
                    sock.settimeout(_remaining_timeout(req_deadline))
                except OSError:
                    pass
            chunk = r.read1(min(65536, MAX_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if req_deadline is not None and time.monotonic() > req_deadline:
                raise TimeoutError("time budget")
            if len(data) > MAX_BYTES:
                return b"", "body too large"
        if r.length:
            return b"", "truncated body"
        return bytes(data), ""

    # Bounded streaming decompression for gzip / deflate (zip-bomb safe)
    is_gzip = enc in ("gzip", "x-gzip")
    wbits = (16 + zlib.MAX_WBITS) if is_gzip else zlib.MAX_WBITS
    decomp = zlib.decompressobj(wbits)
    out = bytearray()
    compressed_read = 0
    first_chunk = True
    gzip_members_done = 0
    gzip_member_first_byte = None
    try:
        while True:
            sock = getattr(conn, "sock", None)
            if sock is not None and hasattr(sock, "settimeout"):
                try:
                    sock.settimeout(_remaining_timeout(req_deadline))
                except OSError:
                    pass
            chunk = r.read1(min(65536, MAX_BYTES + 1 - compressed_read))
            if not chunk:
                break
            compressed_read += len(chunk)
            if req_deadline is not None and time.monotonic() > req_deadline:
                raise TimeoutError("time budget")
            if compressed_read > MAX_BYTES:
                return b"", "body too large"
            if not is_gzip:
                remaining = MAX_BYTES + 1 - len(out)
                try:
                    piece = decomp.decompress(chunk, remaining)
                except zlib.error:
                    if enc == "deflate" and first_chunk:
                        # RFC 1951 raw deflate fallback when server omits zlib header
                        decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                        piece = decomp.decompress(chunk, remaining)
                    else:
                        return b"", "invalid compressed body"
                first_chunk = False
                out.extend(piece)
                if len(out) > MAX_BYTES or decomp.unconsumed_tail:
                    return b"", "body too large"
                continue

            # RFC 1952 multi-member gzip: loop a fresh decompressor across member boundaries
            mv = memoryview(chunk)
            pos = 0
            chunk_len = len(chunk)
            while pos < chunk_len:
                if decomp.eof:
                    decomp = zlib.decompressobj(wbits)
                    gzip_member_first_byte = None
                if gzip_member_first_byte is None:
                    gzip_member_first_byte = chunk[pos]
                    if gzip_members_done > 0 and gzip_member_first_byte != 0x1F:
                        return b"", "invalid compressed body"
                if req_deadline is not None and time.monotonic() > req_deadline:
                    raise TimeoutError("time budget")
                remaining = MAX_BYTES + 1 - len(out)
                step = chunk_len - pos if gzip_members_done == 0 else min(1024, chunk_len - pos)
                piece = decomp.decompress(mv[pos : pos + step], remaining)
                out.extend(piece)
                if len(out) > MAX_BYTES or decomp.unconsumed_tail:
                    return b"", "body too large"
                if decomp.eof:
                    gzip_members_done += 1
                    consumed = step - len(decomp.unused_data)
                    if consumed <= 0:
                        return b"", "invalid compressed body"
                    pos += consumed
                else:
                    pos += step
            first_chunk = False
        if r.length:
            return b"", "truncated body"
        tail = decomp.flush(min(65536, max(1, MAX_BYTES + 1 - len(out))))
        out.extend(tail)
        if len(out) > MAX_BYTES:
            return b"", "body too large"
        if not decomp.eof:
            if is_gzip and gzip_members_done > 0 and gzip_member_first_byte != 0x1F:
                return b"", "invalid compressed body"
            return b"", "truncated body"
        return bytes(out), ""
    except zlib.error:
        return b"", "invalid compressed body"


def get_once(url, deadline=None, accept=None, *, allow_private=False, user_agent=None):
    url = clean_url(url, allow_private=allow_private)
    parts = urlsplit(url)
    now = time.monotonic()
    bound = deadline if deadline is not None else _CALL_DEADLINE.get()
    req_deadline = now + TIMEOUT if bound is None else min(bound, now + TIMEOUT)
    if req_deadline <= now:
        raise TimeoutError("time budget")
    timeout = _remaining_timeout(req_deadline)
    if allow_private:
        if parts.scheme == "http":
            conn = _DeadlineHTTPConnection(
                parts.hostname, parts.port or 80, timeout=timeout, deadline=req_deadline
            )
        else:
            conn = _DeadlineHTTPSConnection(
                parts.hostname, parts.port or 443, timeout=timeout, deadline=req_deadline
            )
    else:
        conn = PinnedHTTPS(parts.hostname, timeout=timeout, deadline=req_deadline)
    target = parts.path + ("?" + parts.query if parts.query else "")
    headers = {
        "User-Agent": user_agent or (BOT + "/1.0"),
        "Accept-Encoding": "gzip, deflate, identity",
        "Connection": "close",
    }
    if accept:
        headers["Accept"] = accept
    try:
        conn.request("GET", target, headers=headers)
        if time.monotonic() > req_deadline:
            raise TimeoutError("time budget")
        with conn.getresponse() as r:
            raw_items = r.headers.items() if hasattr(r.headers, "items") else ()
            if isinstance(raw_items, (list, tuple)):
                if len(raw_items) > MAX_HEADERS or sum(
                    len(str(k)) + len(str(v)) for k, v in raw_items
                ) > MAX_HEADER_BYTES:
                    return Response(url, r.status, error="headers too large")
            raw_links = r.headers.get_all("Link") if hasattr(r.headers, "get_all") else None
            link_headers = tuple(raw_links) if isinstance(raw_links, (list, tuple)) else ()
            raw_xrob = r.headers.get_all("X-Robots-Tag") if hasattr(r.headers, "get_all") else None
            x_robots_headers = tuple(raw_xrob) if isinstance(raw_xrob, (list, tuple)) else ()
            x_robots = ", ".join(x_robots_headers)
            raw_locs = r.headers.get_all("Location") if hasattr(r.headers, "get_all") else None
            if isinstance(raw_locs, (list, tuple)):
                if len(raw_locs) > 1:
                    return Response(url, r.status, error="multiple location headers")
                location = raw_locs[0] if raw_locs else ""
            else:
                location = r.getheader("Location", "") or ""
            raw_charset = (
                r.headers.get_content_charset()
                if hasattr(r.headers, "get_content_charset")
                else None
            )
            charset = raw_charset if isinstance(raw_charset, str) else ""
            raw_mime = (
                r.headers.get_content_type()
                if hasattr(r.headers, "get_content_type")
                else ""
            )
            mime = raw_mime if isinstance(raw_mime, str) else ""
            result = Response(
                url,
                r.status,
                mime=mime,
                charset=charset,
                location=location,
                link_header=bool(link_headers),
                link_headers=link_headers,
                vary=r.getheader("Vary", "") or "",
                retry_after=r.getheader("Retry-After", "") or "",
                x_robots_tag=x_robots,
                x_robots_headers=x_robots_headers,
                content_signal=r.getheader("Content-Signal", "") or "",
                content_usage=r.getheader("Content-Usage", "") or "",
                x_markdown_tokens=r.getheader("x-markdown-tokens", "") or "",
            )
            if r.status != 200:
                return result
            enc = (r.getheader("Content-Encoding", "") or "").strip().lower()
            body_bytes, body_err = _read_bounded_body(r, conn, req_deadline, enc)
            if body_err:
                result.error = body_err
            else:
                result.body = body_bytes
            return result
    finally:
        conn.close()


def normalized(path):
    def decode(match):
        c = chr(int(match[1], 16))
        return c if c.isascii() and (c.isalnum() or c in "-._~") else match[0].upper()

    return re.sub(
        r"%([a-fA-F0-9]{2})", decode, quote(path, safe="/?%:@!$&'()*+,;=-._~")
    )


def matches(pattern, target):
    # Literal searches between stars avoid user-controlled regular expressions.
    end = pattern.endswith("$")
    chunks = pattern.removesuffix("$").split("*")
    if len(chunks) == 1:
        return target == chunks[0] if end else target.startswith(chunks[0])
    if not target.startswith(chunks[0]):
        return False
    offset = len(chunks[0])
    if end:
        suffix = chunks.pop()
        if not target.endswith(suffix):
            return False
        target = target[: len(target) - len(suffix)]
    for part in chunks[1:]:
        offset = target.find(part, offset)
        if offset < 0:
            return False
        offset += len(part)
    return offset <= len(target)


def _parse_policy_kv(raw):
    out = {}
    for part in (raw or "").split(","):
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k_norm = k.strip().lower()
        v_norm = v.strip().lower()
        if k_norm and v_norm:
            out[k_norm] = v_norm
    return out


def _parse_policy_directive(raw):
    text = (raw or "").strip()
    path_prefix = "/"
    if text.startswith("/"):
        parts = text.split(None, 1)
        if len(parts) == 2:
            path_prefix = normalized(parts[0])
            text = parts[1]
    return path_prefix, _parse_policy_kv(text)


class Robots:
    def __init__(self, body, host=None, *, allow_private=False, expected_scheme=None):
        self.groups = []
        self._delays = []
        self._signal_entries = []
        self._usage_entries = []
        agents, rules = [], []
        self.sitemaps = 0
        self.sitemap_urls = []
        self.sitemap_urls_truncated = False
        self.rejected_sitemap_declarations = 0
        for line in body.splitlines():
            key, sep, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not sep:
                continue
            if key == "user-agent" and value:
                # RFC 9309 §2.2.4: only allow/disallow rules terminate a group's agent list.
                if rules:
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
            elif key in ("allow", "disallow") and agents:
                rules.append((key, normalized(value)))
            elif key == "crawl-delay" and agents:
                self._delays.append((agents, normalized(value)))
            elif key == "content-signal" and value:
                prefix, kv = _parse_policy_directive(value)
                if kv:
                    self._signal_entries.append((agents if agents else ["*"], prefix, kv))
            elif key == "content-usage" and value:
                prefix, kv = _parse_policy_directive(value)
                if kv:
                    self._usage_entries.append((agents if agents else ["*"], prefix, kv))
            elif key == "sitemap" and value:
                self.sitemaps += 1
                if host is not None:
                    try:
                        cleaned = clean_url(
                            value,
                            host,
                            allow_private=allow_private,
                            expected_scheme=expected_scheme,
                        )
                        if cleaned not in self.sitemap_urls:
                            if len(self.sitemap_urls) < 20:
                                self.sitemap_urls.append(cleaned)
                            else:
                                self.sitemap_urls_truncated = True
                    except Refused:
                        self.rejected_sitemap_declarations += 1
        self.groups.append((agents, rules))
        self.content_signals = self.signals_for("/", "*")
        self.content_usage = self.usage_for("/", "*")

    def rules(self, bot):
        name = bot.lower()
        if not any(name in agents for agents, _ in self.groups):
            name = "*"
        return [
            rule for agents, rules in self.groups if name in agents for rule in rules
        ]

    def _resolve_policy_entries(self, entries, path, bot):
        norm_path = normalized(path or "/")
        name = bot.lower()
        has_specific = any(name in agents for agents, _, _ in entries)
        target_agent = name if has_specific else "*"
        matched = [
            (prefix, kv)
            for agents, prefix, kv in entries
            if target_agent in agents and norm_path.startswith(prefix)
        ]
        # Longer path prefix overrides shorter prefix; later directive at same specificity wins.
        out = {}
        best_len = {}
        for prefix, kv in matched:
            plen = len(prefix)
            for k, v in kv.items():
                if plen >= best_len.get(k, -1):
                    out[k] = v
                    best_len[k] = plen
        return out

    def signals_for(self, path="/", bot="*"):
        return self._resolve_policy_entries(self._signal_entries, path, bot)

    def usage_for(self, path="/", bot="*"):
        return self._resolve_policy_entries(self._usage_entries, path, bot)

    def allows(self, path, bot=BOT):
        path = normalized(path)
        best = (-1, True)
        for key, pattern in self.rules(bot):
            if key not in ("allow", "disallow") or not pattern:
                continue
            match_pattern = "/" + pattern if pattern.startswith("*") else pattern
            if match_pattern.startswith("/") and matches(match_pattern, path):
                best = max(best, (len(pattern), key == "allow"))
        return best[1]

    def delay(self, bot=BOT):
        name = bot.lower()
        has_group = any(name in agents for agents, _ in self.groups)
        target_agent = name if has_group else "*"
        return max(
            (
                float(s)
                for agents, s in self._delays
                if target_agent in agents and re.fullmatch(r"\d+(?:\.\d+)?", s)
            ),
            default=0,
        )


class Site:
    """One exact host per run. Each hop passes the same checks."""

    def __init__(self, url, delay, max_duration=DEFAULT_BUDGET_SECONDS, *, allow_private=False):
        self.allow_private = bool(allow_private)
        self.seed = clean_url(url, allow_private=self.allow_private)
        parts = urlsplit(self.seed)
        self.scheme = parts.scheme
        if self.allow_private:
            self.host = _private_netloc(parts)
            self.root = f"{self.scheme}://{self.host}"
            if type(delay) not in (int, float) or not 0 <= delay <= 30:
                raise Refused("delay must be 0 to 30 seconds when allow_private is enabled")
        else:
            self.host = parts.hostname
            self.root = "https://" + self.host
            if type(delay) not in (int, float) or not 0.25 <= delay <= 30:
                raise Refused("delay must be 0.25 to 30 seconds")
        if type(max_duration) not in (int, float) or not 1 <= max_duration <= 600:
            raise Refused("max_duration must be 1 to 600 seconds")
        self.delay = delay
        self.deadline = time.monotonic() + max_duration
        self.requests = 0
        self.stopped = ""
        self.policy = None
        self.robots = self.fetch(self.root + "/robots.txt", bootstrap=True)
        r = self.robots
        if r.status in (404, 410):
            self.policy = Robots(
                "",
                host=self.host,
                allow_private=self.allow_private,
                expected_scheme=self.scheme,
            )
        elif r.ok:
            try:
                body = r.body.decode("utf-8-sig")
                if r.mime == "text/html" or body.lstrip().startswith("<"):
                    raise Refused("unexpected robots HTML")
                self.policy = Robots(
                    body,
                    host=self.host,
                    allow_private=self.allow_private,
                    expected_scheme=self.scheme,
                )
                self.delay = max(self.delay, self.policy.delay())
                if self.delay > 30:
                    self.stopped = "crawl-delay exceeds budget"
            except (UnicodeError, Refused):
                r.error = "invalid robots response"

    def fetch(self, url, bootstrap=False, redirects=5, accept=None, user_agent=None, *, stop_on_backoff=True):
        seen = set()
        chain = []
        original_url = url
        try:
            for hop in range(redirects + 1):
                url = clean_url(
                    url,
                    self.host,
                    allow_private=self.allow_private,
                    expected_scheme=self.scheme,
                )
                if hop == 0:
                    original_url = url
                if not self.stopped and time.monotonic() > self.deadline:
                    self.stopped = "time budget"
                if self.stopped:
                    return Response(url, error=self.stopped, requested_url=original_url)
                if not bootstrap:
                    if self.policy is None:
                        raise Refused("robots unavailable")
                    if not self.policy.allows(_url_path_query(url)):
                        raise Refused("robots denied")
                if url in seen:
                    raise Refused("redirect cycle")
                seen.add(url)
                if self.requests and self.delay > 0:
                    rem = self.deadline - time.monotonic()
                    if rem <= 0:
                        self.stopped = "time budget"
                        return Response(url, error=self.stopped, requested_url=original_url)
                    time.sleep(min(self.delay, rem))
                    if time.monotonic() >= self.deadline:
                        self.stopped = "time budget"
                        return Response(url, error=self.stopped, requested_url=original_url)
                self.requests += 1
                tok = _CALL_DEADLINE.set(self.deadline)
                try:
                    kwargs = {}
                    if accept is not None:
                        kwargs["accept"] = accept
                    if user_agent is not None:
                        kwargs["user_agent"] = user_agent
                    if self.allow_private:
                        kwargs["allow_private"] = True
                    if kwargs:
                        try:
                            r = get_once(url, **kwargs)
                        except TypeError:
                            r = get_once(url)
                    else:
                        r = get_once(url)
                finally:
                    _CALL_DEADLINE.reset(tok)
                if r.status in (429, 503) and stop_on_backoff:
                    self.stopped = "server backoff"
                if r.error or r.status not in REDIRECTS:
                    r.requested_url = original_url
                    r.redirect_hops = len(chain)
                    r.redirect_chain = tuple(chain)
                    return r
                if hop == redirects:
                    raise Refused("redirect limit")
                next_url = resolve_link(
                    url,
                    r.location,
                    self.host,
                    allow_private=self.allow_private,
                    expected_scheme=self.scheme,
                )
                chain.append({"from": url, "to": next_url, "status": r.status})
                url = next_url
        except Refused as exc:
            return Response(url, error=str(exc), requested_url=original_url, redirect_hops=len(chain), redirect_chain=tuple(chain))
        except TimeoutError:
            if time.monotonic() >= self.deadline:
                self.stopped = "time budget"
                return Response(url, error="time budget", requested_url=original_url)
            return Response(url, error="TimeoutError", requested_url=original_url)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return Response(url, error=type(exc).__name__, requested_url=original_url)

    def robot_report(self):
        policy = self.policy
        seed_path = _url_path_query(self.seed)
        return {
            **self.robots.summary(),
            "sitemap_directives": policy.sitemaps if policy else None,
            "sitemap_urls": list(policy.sitemap_urls) if policy else [],
            "allowed_at_seed": {
                bot: policy.allows(seed_path, bot) if policy else None
                for bot in (BOT, *AI_BOTS)
            },
            "content_signals": policy.signals_for(seed_path, "*") if policy else {},
            "content_usage": policy.usage_for(seed_path, "*") if policy else {},
            "note": (
                "Evaluated robots.txt rules under AEOSiteVerifier; "
                "network, WAF, and CDN rules are not tested."
            ),
        }


def _is_schema_context(context):
    if isinstance(context, str):
        return context.rstrip("/") in ("http://schema.org", "https://schema.org")
    if isinstance(context, dict):
        vocab = context.get("@vocab")
        return isinstance(vocab, str) and vocab.rstrip("/") in (
            "http://schema.org",
            "https://schema.org",
        )
    if isinstance(context, list):
        return any(_is_schema_context(c) for c in context)
    return False


def schema_types(obj, inherited=False):
    if isinstance(obj, list):
        for part in obj:
            yield from schema_types(part, inherited)
    elif isinstance(obj, dict):
        if "@context" in obj:
            inherited = _is_schema_context(obj.get("@context"))
        if inherited:
            types = obj.get("@type", [])
            for item in types if isinstance(types, list) else [types]:
                if isinstance(item, str) and re.fullmatch(
                    r"[A-Za-z][A-Za-z0-9]{0,79}", item
                ):
                    yield item
        for key, value in obj.items():
            if key in ("@context", "@type"):
                continue
            if isinstance(value, (dict, list)):
                yield from schema_types(value, inherited)


def _schema_str_values(raw):
    items = raw if isinstance(raw, list) else [raw]
    out = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("@value"), str):
            val = item["@value"].strip()
        elif isinstance(item, str):
            val = item.strip()
        else:
            continue
        if val and val not in out:
            out.append(val)
    return out


def schema_date_records(obj, inherited=None):
    """Yield Schema.org JSON-LD node datePublished/dateModified records.

    Distinguishes unspecified context (None) from an explicitly inherited
    foreign @context/@vocab (False) so nested @graph nodes under a non-Schema.org
    vocabulary are ignored while explicit Schema.org or bare JSON-LD fragments
    are evaluated consistently.
    """
    if isinstance(obj, list):
        for part in obj:
            yield from schema_date_records(part, inherited)
    elif isinstance(obj, dict):
        if "@context" in obj:
            inherited = _is_schema_context(obj.get("@context"))
        if inherited is not False:
            published = _schema_str_values(obj.get("datePublished"))
            modified = _schema_str_values(obj.get("dateModified"))
            if published or modified:
                raw_types = obj.get("@type", [])
                types = [
                    t
                    for t in (raw_types if isinstance(raw_types, list) else [raw_types])
                    if isinstance(t, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,79}", t)
                ]
                yield {
                    "types": types,
                    "datePublished": published,
                    "dateModified": modified,
                }
        for key, value in obj.items():
            if key in ("@context", "@type", "datePublished", "dateModified"):
                continue
            if isinstance(value, (dict, list)):
                yield from schema_date_records(value, inherited)


def _has_noindex(value, *, is_header=False, google_only=False):
    if not value:
        return False
    headers = value if isinstance(value, (list, tuple)) else [value]
    target_bots = {"googlebot", "all", "*"}
    if not google_only:
        target_bots.update(b.lower() for b in (BOT, *AI_BOTS))
    for raw in headers:
        text = (raw or "").strip()
        if not text:
            continue
        if is_header:
            m = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", text)
            if m and m.group(1).lower() not in ROBOTS_PARAM_DIRECTIVES:
                if m.group(1).lower() not in target_bots:
                    continue
                text = m.group(2)
        for directive in text.split(","):
            token = directive.strip().lower()
            if token in ("noindex", "none"):
                return True
    return False


_AI_GROUNDING_DISALLOW_VALUES = frozenset({"no", "n", "false", "off", "none", "disallow"})
_AI_GROUNDING_RESTRICTED_VALUES = frozenset({"disallowextended", "disallow-extended", "disallow_extended"})


def _ai_grounding_rank(val):
    norm = str(val or "").strip().lower()
    if norm in _AI_GROUNDING_DISALLOW_VALUES:
        return 3
    if norm in _AI_GROUNDING_RESTRICTED_VALUES:
        return 2
    return 1 if norm else 0


def _extract_bing_ai_directives(value, *, is_header=False):
    """Detect Bing noarchive/nocache (2027-03-01 deprecation) and ai-grounding directives.

    Applies strictly to generic (unscoped) directives and Bingbot scopes (bingbot, all, *).
    For X-Robots-Tag headers, tracks active agent scope across comma-delimited segments while
    distinguishing parameterized directives (ai-grounding, ai-training, max-*, unavailable_after)
    from bot names.
    """
    has_noarchive = False
    ai_grounding = None
    if not value:
        return has_noarchive, ai_grounding
    headers = value if isinstance(value, (list, tuple)) else [value]
    for raw in headers:
        text = (raw or "").strip()
        if not text:
            continue
        active_scope = None
        for segment in text.split(","):
            seg = segment.strip()
            if not seg:
                continue
            if is_header:
                m = re.match(r"^([A-Za-z][A-Za-z0-9_.-]*|\*)\s*:\s*(.*)$", seg)
                if m and m.group(1).lower() not in ROBOTS_PARAM_DIRECTIVES:
                    active_scope = m.group(1).lower()
                    seg = m.group(2).strip()
                    if not seg:
                        continue
                if active_scope is not None and active_scope not in BING_ROBOTS_SCOPES:
                    continue
            token = seg.lower()
            if token in ("noarchive", "nocache"):
                has_noarchive = True
            else:
                ag_m = re.fullmatch(r"ai-grounding(?:\s*[:=]\s*(.*))?", token)
                if ag_m:
                    val = (ag_m.group(1) or "").strip() or "present"
                    if ai_grounding is None or _ai_grounding_rank(val) >= _ai_grounding_rank(ai_grounding):
                        ai_grounding = val
    return has_noarchive, ai_grounding


def invalid_constant(_):
    raise ValueError("invalid JSON constant")


def _parse_declared_link(base_url, raw_href, *, allow_private=False):
    """Parse a declared link (canonical/alternate) separately from fetch eligibility.

    Returns (target_display, valid_bool, error_or_none). Never allows control chars.
    """
    raw = (raw_href or "").strip() if isinstance(raw_href, str) else ""
    try:
        resolved = resolve_link(base_url, raw, allow_private=allow_private)
        return resolved, True, None
    except ValueError as exc:
        if not raw:
            return "", False, "empty href"
        try:
            joined = urljoin(base_url, raw)
        except ValueError:
            joined = raw
        sanitized = re.sub(r"[\x00-\x1f\x7f]+", "", joined).strip()[:512]
        return sanitized, False, str(exc) or "invalid link"


class Page(HTMLParser):
    VOID = set(
        "area base br col embed hr img input link meta param source track wbr".split()
    )
    HIDDEN = {"style", "head", "script", "template", "noscript", "title"}
    HEAD_ONLY = {
        "html",
        "head",
        "title",
        "meta",
        "link",
        "base",
        "style",
        "script",
        "noscript",
        "template",
    }
    RAW_NON_TEXT = {"script", "style", "template", "noscript", "svg"}

    def __init__(self, url, *, allow_private=False):
        super().__init__()
        self.base = url
        self.allow_private = bool(allow_private)
        self.links = []
        self._seen_hrefs = set()
        self.links_truncated = False
        self.canonical = []
        self.canonical_declarations = []
        self.alternate = []
        self.blocks = self.invalid = self.streams = self.words = 0
        self.types = set()
        self.schema_date_published = []
        self.schema_date_modified = []
        self.schema_date_pairs = []
        self.script = None
        self.title_chunks = None
        self.title = ""
        self.description = ""
        self.has_viewport = False
        self.h1_count = 0
        self.missing_alt = 0
        self.missing_alt_srcs = []
        self.hidden = []
        self.hidden_text_depth = []
        self.raw_non_text_depth = []
        self.svg_depth = 0
        self.template_depth = 0
        self.hidden_prompt_hits = []
        self.body = False
        self.late_metadata = False
        self.noindex = False
        self.noarchive_meta = False
        self.ai_grounding_meta = None

    def _enter_body(self):
        self.body = True
        if "head" in self.hidden:
            idx = len(self.hidden) - 1 - self.hidden[::-1].index("head")
            del self.hidden[idx:]

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.template_depth += 1
            return
        if self.template_depth > 0:
            return
        raw_keys = {k for k, _ in attrs}
        a = {k: v or "" for k, v in attrs}
        if tag == "body" or (
            not self.body and not self.raw_non_text_depth and tag not in self.HEAD_ONLY
        ):
            self._enter_body()
        if tag == "svg":
            self.svg_depth += 1
        if tag in self.RAW_NON_TEXT:
            self.raw_non_text_depth.append(tag)
        if tag == "div" and "hidden" in a and a.get("id", "").startswith("S:"):
            self.streams += 1
        style = a.get("style", "")
        is_layout_hidden = bool(
            re.search(
                r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:;|$)",
                style,
                re.I,
            )
        )
        is_css_hidden = is_layout_hidden or bool(
            re.search(
                r"(?:^|;)\s*(?:opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|font-size\s*:\s*0(?:px|em|rem)?\s*(?:;|$))",
                style,
                re.I,
            )
        )
        is_dom_hidden_text = (
            self.body
            and tag not in self.VOID
            and tag not in self.RAW_NON_TEXT
            and not self.raw_non_text_depth
            and ("hidden" in raw_keys or is_css_hidden)
        )
        if is_dom_hidden_text or (
            self.hidden_text_depth
            and tag not in self.VOID
            and tag not in self.RAW_NON_TEXT
            and not self.raw_non_text_depth
        ):
            self.hidden_text_depth.append(tag)
        if tag == "title" and not self.title and self.svg_depth == 0:
            self.title_chunks = []
        if tag == "h1" and not self.hidden and "hidden" not in raw_keys and not is_layout_hidden:
            self.h1_count += 1
        if tag == "img" and not self.hidden and "hidden" not in raw_keys and not is_layout_hidden:
            if "alt" not in raw_keys:
                self.missing_alt += 1
                if len(self.missing_alt_srcs) < 20:
                    self.missing_alt_srcs.append(a.get("src", "")[:200])
        if tag not in self.VOID and (
            self.hidden or tag in self.HIDDEN or "hidden" in raw_keys or is_layout_hidden
        ):
            self.hidden.append(tag)
        if (
            tag == "script"
            and a.get("type", "").split(";")[0].strip().lower() == "application/ld+json"
        ):
            self.blocks += 1
            self.script = []
        if tag == "meta":
            mname = a.get("name", "").lower()
            mcontent = a.get("content", "").strip()
            if mname == "robots":
                self.noindex |= _has_noindex(mcontent, is_header=False)
                na, ag = _extract_bing_ai_directives(mcontent, is_header=False)
                self.noarchive_meta |= na
                if ag is not None and (
                    self.ai_grounding_meta is None
                    or _ai_grounding_rank(ag) >= _ai_grounding_rank(self.ai_grounding_meta)
                ):
                    self.ai_grounding_meta = ag
            elif mname == "bingbot":
                na, ag = _extract_bing_ai_directives(mcontent, is_header=False)
                self.noarchive_meta |= na
                if ag is not None and (
                    self.ai_grounding_meta is None
                    or _ai_grounding_rank(ag) >= _ai_grounding_rank(self.ai_grounding_meta)
                ):
                    self.ai_grounding_meta = ag
            elif mname == "description" and mcontent and not self.description:
                self.description = " ".join(mcontent.split())
            elif mname == "viewport" and mcontent:
                self.has_viewport = True
        if (
            tag in ("title", "meta", "link")
            and self.body
            and self.svg_depth == 0
            and not (tag in ("meta", "link") and "itemprop" in raw_keys)
        ):
            self.late_metadata = True
        href = a.get("href", "")
        if tag == "a" and href:
            href_norm = href.strip()
            if href_norm and href_norm not in self._seen_hrefs:
                if len(self.links) < 1000:
                    self._seen_hrefs.add(href_norm)
                    self.links.append(href_norm)
                else:
                    self.links_truncated = True
        if tag == "base":
            if not href:
                return
            try:
                self.base = resolve_link(self.base, href, allow_private=self.allow_private)
            except ValueError:
                pass
            return
        if tag != "link":
            return
        rel = a.get("rel", "").lower().split()
        if "canonical" in rel:
            target, valid, err = _parse_declared_link(
                self.base, href, allow_private=self.allow_private
            )
            if target:
                self.canonical.append(target)
            decl = {"href": target, "source": "html", "valid": valid}
            if err:
                decl["error"] = err
            self.canonical_declarations.append(decl)
        if "alternate" in rel and href:
            target, valid, err = _parse_declared_link(
                self.base, href, allow_private=self.allow_private
            )
            raw_lang = a.get("hreflang", "").strip()
            raw_type = a.get("type", "").strip()
            if valid:
                self.alternate.append(
                    {
                        "href": target,
                        "hreflang": raw_lang if HREFLANG_RE.fullmatch(raw_lang) else "",
                        "type": raw_type if MEDIA_TYPE_RE.fullmatch(raw_type) else "",
                    }
                )
            elif raw_lang and HREFLANG_RE.fullmatch(raw_lang):
                self.alternate.append(
                    {
                        "href": target,
                        "hreflang": raw_lang,
                        "type": raw_type if MEDIA_TYPE_RE.fullmatch(raw_type) else "",
                        "valid": False,
                        "error": err,
                    }
                )

    def handle_data(self, data):
        if self.template_depth > 0:
            return
        if self.title_chunks is not None:
            self.title_chunks.append(data)
        if self.script is not None:
            self.script.append(data)
        elif self.hidden_text_depth and not self.raw_non_text_depth:
            m = SEARCHINJECT_RE.search(data)
            if m and len(self.hidden_prompt_hits) < 10:
                self.hidden_prompt_hits.append(m.group(0).strip()[:120])
        elif not self.hidden:
            self.words += len(data.split())

    def handle_endtag(self, tag):
        if tag == "template":
            if self.template_depth > 0:
                self.template_depth -= 1
            return
        if self.template_depth > 0:
            return
        if tag == "svg" and self.svg_depth > 0:
            self.svg_depth -= 1
        if tag in self.raw_non_text_depth:
            idx = len(self.raw_non_text_depth) - 1 - self.raw_non_text_depth[::-1].index(tag)
            del self.raw_non_text_depth[idx:]
        if tag == "title" and self.title_chunks is not None:
            self.title = " ".join("".join(self.title_chunks).split())
            self.title_chunks = None
        if tag == "script" and self.script is not None:
            try:
                obj = json.loads("".join(self.script), parse_constant=invalid_constant)
                if not isinstance(obj, (list, dict)):
                    raise ValueError()
                self.types.update(schema_types(obj))
                for rec in schema_date_records(obj):
                    for d_pub in rec["datePublished"]:
                        if d_pub not in self.schema_date_published:
                            self.schema_date_published.append(d_pub)
                    for d_mod in rec["dateModified"]:
                        if d_mod not in self.schema_date_modified:
                            self.schema_date_modified.append(d_mod)
                    self.schema_date_pairs.append(rec)
            except (ValueError, RecursionError):
                self.invalid += 1
            self.script = None
        if tag in self.hidden_text_depth:
            idx = len(self.hidden_text_depth) - 1 - self.hidden_text_depth[::-1].index(tag)
            del self.hidden_text_depth[idx:]
        if tag in self.hidden:
            idx = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
            del self.hidden[idx:]

    def report(self):
        return {
            "title": self.title,
            "description": self.description,
            "h1_count": self.h1_count,
            "has_viewport": self.has_viewport,
            "missing_alt_count": self.missing_alt,
            "missing_alt_srcs": self.missing_alt_srcs,
            "searchinject_hits": self.hidden_prompt_hits,
            "canonical": self.canonical[:10],
            "canonical_declarations": self.canonical_declarations[:10],
            "alternate": self.alternate[:50],
            "hreflang_count": sum(bool(a["hreflang"]) for a in self.alternate),
            "links_truncated": self.links_truncated,
            "noindex_meta": self.noindex,
            "noarchive_meta": self.noarchive_meta,
            "ai_grounding_meta": self.ai_grounding_meta,
            "json_ld_blocks": self.blocks,
            "invalid_json_ld": self.invalid + int(self.script is not None),
            "schema_types": sorted(self.types)[:50],
            "schema_dates": {
                "datePublished": self.schema_date_published,
                "dateModified": self.schema_date_modified,
                "pairs": self.schema_date_pairs,
            },
            "ssr": {
                "visible_word_estimate": self.words,
                "hidden_suspense": self.streams,
                "review": bool(self.streams or not self.words),
                "metadata_in_body": self.late_metadata,
            },
        }


def _split_rfc8288_entries(raw):
    entries = []
    buf = []
    in_angle = False
    in_quote = False
    escaped = False
    for ch in raw or "":
        if in_quote:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = False
        elif in_angle:
            buf.append(ch)
            if ch == ">":
                in_angle = False
        elif ch == "<":
            in_angle = True
            buf.append(ch)
        elif ch == '"':
            in_quote = True
            buf.append(ch)
        elif ch == ",":
            entry = "".join(buf).strip()
            if entry:
                entries.append(entry)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        entries.append(tail)
    return entries


def parse_rfc8288_links(base_url, header_values, *, allow_private=False):
    """Parse RFC 8288 HTTP Link headers into bounded discovery entries."""
    items = []
    for raw in header_values or ():
        for entry in _split_rfc8288_entries(raw):
            if len(items) >= 50:
                return items
            match = re.match(r"^\s*<([^>\r\n]*)>(.*)$", entry, re.S)
            if not match:
                continue
            raw_target = match.group(1).strip()
            params_text = match.group(2) or ""
            params = {}
            for pm in re.finditer(
                r'([A-Za-z0-9_.-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s;]+))',
                params_text,
            ):
                key = pm.group(1).lower()
                if pm.group(2) is not None:
                    val = re.sub(r"\\(.)", r"\1", pm.group(2)).strip()
                else:
                    val = pm.group(3).strip()
                if key in ("rel", "type", "title", "hreflang"):
                    params[key] = val[:120]
            rel_str = params.get("rel", "")
            rel_tokens = rel_str.lower().split()
            raw_lang = params.get("hreflang", "")
            clean_lang = raw_lang if HREFLANG_RE.fullmatch(raw_lang) else ""
            resolved, valid, err = _parse_declared_link(
                base_url, raw_target, allow_private=allow_private
            )
            if not valid and not any(tok in rel_tokens for tok in ("canonical", "alternate")):
                continue
            item = {
                "url": resolved,
                "rel": rel_str,
                "type": params.get("type", ""),
                "hreflang": clean_lang,
            }
            if not valid:
                item["valid"] = False
                if err:
                    item["error"] = err
            items.append(item)
    return items


def _is_html_compatible_canonical_link(link_entry, *, source_url=None):
    """Return True only when an RFC 8288 Link entry is an HTML-compatible canonical target.

    Rejects explicitly non-HTML media types (e.g. application/pdf, text/plain, application/json)
    and obviously non-HTML file extensions (.pdf, .json, .xml, .txt, .md, images, archives, etc.).
    """
    if not isinstance(link_entry, dict):
        return False
    if "canonical" not in link_entry.get("rel", "").lower().split():
        return False
    if not link_entry.get("valid", True):
        return False
    target_url = link_entry.get("url")
    if not target_url or not isinstance(target_url, str):
        return False
    link_type = (link_entry.get("type") or "").split(";", 1)[0].strip().lower()
    if link_type and link_type not in ("text/html", "application/xhtml+xml"):
        return False
    try:
        path = urlsplit(target_url).path.lower()
    except ValueError:
        return False
    last_seg = path.rsplit("/", 1)[-1]
    if "." in last_seg:
        ext = "." + last_seg.rsplit(".", 1)[1]
        if ext in _NON_HTML_CANONICAL_EXTS:
            return False
    if source_url and link_type not in ("text/html", "application/xhtml+xml"):
        try:
            if _norm_canonical_url(target_url) == _norm_canonical_url(source_url):
                return False
        except ValueError:
            return False
    return True


def read_page(response, *, allow_private=False):
    discovery_links = parse_rfc8288_links(
        response.url, response.link_headers, allow_private=allow_private
    )
    http_canonical_decls = []
    http_canonical = []
    for d in discovery_links:
        if "canonical" in d.get("rel", "").lower().split():
            if d.get("url"):
                http_canonical.append(d["url"])
            decl = {
                "href": d.get("url", ""),
                "source": "http_link",
                "valid": d.get("valid", True),
            }
            if d.get("error"):
                decl["error"] = d["error"]
            http_canonical_decls.append(decl)
    vary_tokens = [tok.strip().lower() for tok in (response.vary or "").split(",") if tok.strip()]
    x_robots = response.x_robots_tag or ""
    x_robots_source = response.x_robots_headers or ([x_robots] if x_robots else ())
    noindex_header = _has_noindex(x_robots_source, is_header=True)
    noarchive_header, ai_grounding_header = _extract_bing_ai_directives(x_robots_source, is_header=True)
    report = {
        **response.summary(),
        "url": response.url,
        "requested_url": response.requested_url or response.url,
        "redirect_hops": response.redirect_hops,
        "redirect_chain": list(response.redirect_chain),
        "x_robots_tag": x_robots or None,
        "noindex_header": noindex_header,
        **({"google_noindex_header": _has_noindex(x_robots_source, is_header=True, google_only=True)}
           if noindex_header else {}),
        **({"retry_after": response.retry_after} if response.retry_after else {}),
        "noarchive_header": noarchive_header,
        "ai_grounding_header": ai_grounding_header,
        "content_signal_header": _parse_policy_kv(response.content_signal),
        "content_usage_header": _parse_policy_kv(response.content_usage),
        "link_header_present": response.link_header or bool(discovery_links),
        "discovery_links": discovery_links,
        "http_canonical": http_canonical[:10],
        "canonical_declarations": http_canonical_decls[:10],
        "vary_accept": "accept" in vary_tokens or "*" in vary_tokens,
    }
    if not response.ok:
        return report, None
    if response.mime not in ("text/html", "application/xhtml+xml"):
        report["error"] = "expected HTML"
        return report, None
    page = Page(response.url, allow_private=allow_private)
    codec = SAFE_CHARSETS.get((response.charset or "").strip().lower(), "utf-8")
    try:
        page.feed(response.body.decode(codec, "replace"))
        page.close()
    except (ValueError, AssertionError, RecursionError):
        report["error"] = "HTML parse failed"
        return report, None
    page_data = page.report()
    combined_decls = (page_data.get("canonical_declarations") or []) + http_canonical_decls
    page_data["canonical_declarations"] = combined_decls[:20]
    has_md_alt = any(
        (d.get("type", "").lower().startswith("text/markdown") or d.get("url", "").partition("?")[0].endswith((".md", "/llms.txt", "/llms-full.txt")))
        and any(tok in d.get("rel", "").lower().split() for tok in ("alternate", "describedby"))
        for d in discovery_links
    ) or any(
        a.get("type", "").lower().startswith("text/markdown")
        or a.get("href", "").partition("?")[0].endswith((".md", "/llms.txt", "/llms-full.txt"))
        for a in page_data.get("alternate", [])
    )
    return {**report, **page_data, "has_markdown_alternate": has_md_alt}, page


def _parse_sitemap_locs_detailed(
    r, host, *, allow_private=False, expected_scheme=None, max_urls=500
):
    if not r.ok:
        return {
            "kind": None,
            "urls": [],
            "truncated": False,
            "entries": 0,
            "missing_locations": 0,
            "rejected_locations": 0,
            "error": r.error or f"HTTP {r.status}",
        }
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            return {
                "kind": None,
                "urls": [],
                "truncated": False,
                "entries": 0,
                "missing_locations": 0,
                "rejected_locations": 0,
                "error": "invalid or unsupported sitemap",
            }
        tree = ET.fromstring(xml)
        kind = tree.tag.split("}")[-1]
        if kind not in ("urlset", "sitemapindex"):
            return {
                "kind": None,
                "urls": [],
                "truncated": False,
                "entries": 0,
                "missing_locations": 0,
                "rejected_locations": 0,
                "error": "invalid or unsupported sitemap",
            }
        tag_name = "url" if kind == "urlset" else "sitemap"
        nodes = tree.findall("{*}" + tag_name)
        urls = []
        truncated = False
        missing_locs = 0
        rejected_locs = 0
        for node in nodes:
            loc = (node.findtext("{*}loc") or "").strip()
            if not loc:
                missing_locs += 1
                continue
            try:
                cleaned = clean_url(
                    loc,
                    host,
                    allow_private=allow_private,
                    expected_scheme=expected_scheme,
                )
            except Refused:
                rejected_locs += 1
                continue
            if len(urls) >= max_urls:
                truncated = True
                break
            urls.append(cleaned)
        err = None
        if not nodes or missing_locs > 0:
            err = "missing sitemap entries or locations"
        elif rejected_locs > 0:
            err = f"rejected {rejected_locs} invalid or off-host sitemap location(s)"
        return {
            "kind": kind,
            "urls": urls,
            "truncated": truncated,
            "entries": len(nodes),
            "missing_locations": missing_locs,
            "rejected_locations": rejected_locs,
            "error": err,
        }
    except (ET.ParseError, ValueError, LookupError):
        return {
            "kind": None,
            "urls": [],
            "truncated": False,
            "entries": 0,
            "missing_locations": 0,
            "rejected_locations": 0,
            "error": "invalid or unsupported sitemap",
        }


def _parse_sitemap_locs(r, host, *, allow_private=False, expected_scheme=None, max_urls=500):
    parsed = _parse_sitemap_locs_detailed(
        r,
        host,
        allow_private=allow_private,
        expected_scheme=expected_scheme,
        max_urls=max_urls,
    )
    return parsed["kind"], parsed["urls"], parsed["truncated"]


def _sitemap_same_host_urls(r, host, *, allow_private=False, expected_scheme=None):
    kind, urls, _ = _parse_sitemap_locs(
        r, host, allow_private=allow_private, expected_scheme=expected_scheme
    )
    return urls if kind == "urlset" else []


def _merge_lastmod_maps(target, incoming):
    for norm_url, raw_d in (incoming or {}).items():
        cal, dt = _parse_iso_calendar_date(raw_d)
        if cal is None:
            continue
        dt_rank = (
            dt.timestamp()
            if dt is not None and dt.tzinfo is not None
            else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
        )
        prev_raw = target.get(norm_url)
        if prev_raw is None:
            target[norm_url] = raw_d
            continue
        prev_cal, prev_dt = _parse_iso_calendar_date(prev_raw)
        if prev_cal is None:
            target[norm_url] = raw_d
            continue
        prev_rank = (
            prev_dt.timestamp()
            if prev_dt is not None and prev_dt.tzinfo is not None
            else (prev_dt.replace(tzinfo=timezone.utc).timestamp() if prev_dt is not None else float("-inf"))
        )
        if (cal, dt_rank, raw_d) > (prev_cal, prev_rank, prev_raw):
            target[norm_url] = raw_d


def _expand_sitemap_urls(
    site,
    sitemap_url,
    *,
    max_children=10,
    max_urls=500,
    lastmod_by_url=None,
    sitemap_reports=None,
    sitemap_errors=None,
    children_used=None,
):
    resp = site.fetch(sitemap_url)
    if sitemap_reports is not None:
        sm_rep = sitemap(resp)
        sm_rep["url"] = sitemap_url
        sitemap_reports.append(sm_rep)
    parsed = _parse_sitemap_locs_detailed(
        resp,
        site.host,
        allow_private=site.allow_private,
        expected_scheme=site.scheme,
        max_urls=max_urls,
    )
    if sitemap_errors is not None and (parsed["error"] or parsed["rejected_locations"]):
        sitemap_errors.append(
            {
                "url": sitemap_url,
                "error": parsed["error"],
                "missing_locations": parsed["missing_locations"],
                "rejected_locations": parsed["rejected_locations"],
            }
        )
    kind = parsed["kind"]
    locs = parsed["urls"]
    truncated = parsed["truncated"]
    has_validation_issue = bool(parsed["error"] or parsed["rejected_locations"])
    if kind is None:
        return [], False
    if kind == "urlset":
        if lastmod_by_url is not None:
            _merge_lastmod_maps(lastmod_by_url, sitemap_lastmod_map(resp))
        return locs, (not truncated) and (not has_validation_issue)
    # Bounded depth-1 expansion for <sitemapindex>
    urls = []
    used = children_used if children_used is not None else [0]
    remaining_children = max(0, max_children - used[0])
    complete = (not truncated) and (not has_validation_issue) and len(locs) <= remaining_children
    for child_url in locs[:remaining_children]:
        if site.stopped or len(urls) >= max_urls:
            complete = False
            break
        used[0] += 1
        child_resp = site.fetch(child_url)
        if sitemap_reports is not None:
            c_rep = sitemap(child_resp)
            c_rep["url"] = child_url
            sitemap_reports.append(c_rep)
        cparsed = _parse_sitemap_locs_detailed(
            child_resp,
            site.host,
            allow_private=site.allow_private,
            expected_scheme=site.scheme,
            max_urls=max_urls - len(urls),
        )
        if sitemap_errors is not None and (cparsed["error"] or cparsed["rejected_locations"]):
            sitemap_errors.append(
                {
                    "url": child_url,
                    "error": cparsed["error"],
                    "missing_locations": cparsed["missing_locations"],
                    "rejected_locations": cparsed["rejected_locations"],
                }
            )
        if (
            cparsed["kind"] != "urlset"
            or cparsed["truncated"]
            or cparsed["error"]
            or cparsed["rejected_locations"]
        ):
            complete = False
        if cparsed["kind"] == "urlset":
            if lastmod_by_url is not None:
                _merge_lastmod_maps(lastmod_by_url, sitemap_lastmod_map(child_resp))
            urls.extend(cparsed["urls"])
    return urls, complete


def crawl(
    url,
    max_pages=10,
    max_depth=2,
    delay=1.0,
    max_duration=DEFAULT_BUDGET_SECONDS,
    check_orphans=False,
    check_sitemap_urls=False,
    allow_private=False,
):
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise Refused("max_pages must be 1 to 100")
    if type(max_depth) is not int or not 0 <= max_depth <= 10:
        raise Refused("max_depth must be 0 to 10")
    site = Site(url, delay, max_duration=max_duration, allow_private=allow_private)
    queue = deque([(site.seed, 0, None)])
    seen = {site.seed}
    linked_targets = {site.seed}
    robots_skipped = set()
    pages = []
    broken_links = []
    status_by_url = {}
    error_by_url = {}
    hreflang_targets = []
    ignored = 0
    skipped_by_limit = False
    links_truncated = False
    while queue and len(pages) < max_pages:
        current, depth, found_on = queue.popleft()
        response = site.fetch(current)
        info, page = read_page(response, allow_private=site.allow_private)
        pages.append({"depth": depth, **info})
        final_url = response.url
        req_url = response.requested_url or current
        status_by_url[final_url] = response.status
        status_by_url[req_url] = response.status
        error_by_url[final_url] = response.error
        error_by_url[req_url] = response.error
        for hop in response.redirect_chain or ():
            hop_from = hop.get("from") if isinstance(hop, dict) else None
            if hop_from:
                status_by_url[hop_from] = response.status
                error_by_url[hop_from] = response.error
        seen.add(final_url)
        linked_targets.add(final_url)
        if response.error == "robots denied":
            robots_skipped.add(final_url.partition("?")[0])
        if 400 <= response.status < 600:
            broken_links.append(
                {
                    "url": final_url,
                    "status": response.status,
                    "found_on": found_on,
                }
            )
        if page:
            for alt in page.alternate:
                if alt.get("hreflang") and alt.get("href"):
                    hreflang_targets.append((alt["href"], alt["hreflang"], final_url))
        for d in info.get("discovery_links") or ():
            if (
                "alternate" in d.get("rel", "").lower().split()
                and d.get("hreflang")
                and d.get("url")
            ):
                hreflang_targets.append((d["url"], d["hreflang"], final_url))
        if not page or site.stopped:
            continue
        if page.links_truncated:
            links_truncated = True
        page_outbound = []
        for href in page.links:
            try:
                link = resolve_link(
                    page.base,
                    href,
                    site.host,
                    allow_private=site.allow_private,
                    expected_scheme=site.scheme,
                )
            except ValueError:
                if depth < max_depth:
                    ignored += 1
                continue
            page_outbound.append(link)
            linked_targets.add(link)
            if site.policy is not None and not site.policy.allows(_url_path_query(link)):
                robots_skipped.add(link.partition("?")[0])
                continue
            if depth >= max_depth:
                if link not in seen:
                    skipped_by_limit = True
                continue
            if len(queue) + len(pages) >= max_pages:
                if link not in seen:
                    skipped_by_limit = True
                continue
            if link not in seen:
                seen.add(link)
                queue.append((link, depth + 1, final_url))
        pages[-1]["outbound_links"] = sorted(set(page_outbound))
    crawl_truncated = bool(queue) or bool(site.stopped) or skipped_by_limit or links_truncated

    # Verify unique same-host hreflang targets for broken (4xx/5xx) responses and reciprocity (#21 #4)
    broken_hreflang_links = []
    non_reciprocal_hreflang = []
    hreflang_declared_by_url = {}
    redirect_alias_by_norm = {}

    def _extract_declared_hreflang_targets(page_info):
        alts = set()
        for alt in page_info.get("alternate") or ():
            if alt.get("hreflang") and alt.get("href") and alt.get("valid", True) is not False:
                try:
                    alts.add(_norm_canonical_url(alt["href"]))
                except ValueError:
                    pass
        for d in page_info.get("discovery_links") or ():
            if (
                "alternate" in d.get("rel", "").lower().split()
                and d.get("hreflang")
                and d.get("url")
                and d.get("valid", True) is not False
            ):
                try:
                    alts.add(_norm_canonical_url(d["url"]))
                except ValueError:
                    pass
        return alts

    def _record_hreflang_aliases(final_u, alts, *, requested_u=None, chain=()):
        try:
            norm_final = _norm_canonical_url(final_u)
        except ValueError:
            return
        hreflang_declared_by_url[norm_final] = alts
        alias_candidates = []
        if requested_u:
            alias_candidates.append(requested_u)
        for hop in chain or ():
            if isinstance(hop, dict):
                if hop.get("from"):
                    alias_candidates.append(hop["from"])
                if hop.get("to"):
                    alias_candidates.append(hop["to"])
        for alias_u in alias_candidates:
            try:
                norm_alias = _norm_canonical_url(alias_u)
            except ValueError:
                continue
            hreflang_declared_by_url[norm_alias] = alts
            if norm_alias != norm_final:
                redirect_alias_by_norm[norm_alias] = norm_final

    for p_info in pages:
        p_url = p_info.get("url")
        if not p_url or p_info.get("status") != 200 or p_info.get("error"):
            continue
        _record_hreflang_aliases(
            p_url,
            _extract_declared_hreflang_targets(p_info),
            requested_u=p_info.get("requested_url"),
            chain=p_info.get("redirect_chain") or (),
        )

    checked_hreflang = set()
    hreflang_truncated = False
    for target, lang, found_on in hreflang_targets:
        try:
            cleaned = clean_url(
                target,
                site.host,
                allow_private=site.allow_private,
                expected_scheme=site.scheme,
            )
        except Refused:
            continue
        if (cleaned, lang, found_on) in checked_hreflang:
            continue
        if len(checked_hreflang) >= 30 or site.stopped:
            hreflang_truncated = True
            break
        checked_hreflang.add((cleaned, lang, found_on))
        if cleaned in status_by_url:
            st = status_by_url[cleaned]
            err = error_by_url.get(cleaned, "")
        else:
            if site.policy is not None and not site.policy.allows(_url_path_query(cleaned)):
                robots_skipped.add(cleaned.partition("?")[0])
                continue
            r_hl = site.fetch(cleaned)
            st = r_hl.status
            err = r_hl.error
            status_by_url[cleaned] = st
            error_by_url[cleaned] = err
            if r_hl.url:
                status_by_url[r_hl.url] = st
                error_by_url[r_hl.url] = err
            for hop in r_hl.redirect_chain or ():
                hop_from = hop.get("from") if isinstance(hop, dict) else None
                if hop_from:
                    status_by_url[hop_from] = st
                    error_by_url[hop_from] = err
            if err == "robots denied":
                robots_skipped.add(r_hl.url.partition("?")[0])
                continue
            if r_hl.ok:
                hl_info, _ = read_page(r_hl, allow_private=site.allow_private)
                _record_hreflang_aliases(
                    r_hl.url or cleaned,
                    _extract_declared_hreflang_targets(hl_info),
                    requested_u=cleaned,
                    chain=r_hl.redirect_chain or (),
                )
        if (400 <= st < 600) or err:
            broken_hreflang_links.append(
                {
                    "url": cleaned,
                    "hreflang": lang,
                    "found_on": found_on,
                    "status": st or None,
                    "error": err or None,
                }
            )
        elif st == 200 and not err and found_on:
            try:
                norm_src = _norm_canonical_url(found_on)
                norm_tgt = _norm_canonical_url(cleaned)
            except ValueError:
                continue
            resolved_src = redirect_alias_by_norm.get(norm_src, norm_src)
            resolved_tgt = redirect_alias_by_norm.get(norm_tgt, norm_tgt)
            declared_on_tgt = (
                hreflang_declared_by_url[resolved_tgt]
                if resolved_tgt in hreflang_declared_by_url
                else hreflang_declared_by_url.get(norm_tgt)
            )
            if resolved_src != resolved_tgt and declared_on_tgt is not None:
                resolved_declared = {
                    redirect_alias_by_norm.get(u, u) for u in declared_on_tgt
                }
                if resolved_src not in resolved_declared and norm_src not in declared_on_tgt:
                    non_reciprocal_hreflang.append(
                        {
                            "source": found_on,
                            "target": cleaned,
                            "hreflang": lang,
                        }
                    )

    orphan_sitemap_urls = []
    broken_sitemap_urls = []
    sitemap_robots_disallowed = []
    sitemap_complete = True
    listed_urls = set()
    sitemap_probes = []
    sitemap_lastmod_by_url = {}
    sitemap_reports = []
    sitemap_errors = []
    if (check_orphans or check_sitemap_urls) and not site.stopped:
        declared_sitemaps = (
            list(site.policy.sitemap_urls)
            if site.policy and site.policy.sitemap_urls
            else [site.root + "/sitemap.xml"]
        )
        if site.policy and site.policy.sitemap_urls_truncated:
            sitemap_complete = False
            sitemap_errors.append(
                {
                    "url": site.root + "/robots.txt",
                    "error": "robots.txt declared more same-host sitemaps than the bounded audit limit",
                    "missing_locations": 0,
                    "rejected_locations": 0,
                }
            )
        if site.policy and site.policy.rejected_sitemap_declarations:
            sitemap_complete = False
            sitemap_errors.append(
                {
                    "url": site.root + "/robots.txt",
                    "error": f"rejected {site.policy.rejected_sitemap_declarations} invalid or off-host Sitemap declaration(s) in robots.txt",
                    "missing_locations": 0,
                    "rejected_locations": site.policy.rejected_sitemap_declarations,
                }
            )
        sm_urls = []
        children_used = [0]
        for sm_decl in declared_sitemaps:
            if site.stopped or len(sm_urls) >= 500:
                sitemap_complete = False
                sitemap_errors.append(
                    {
                        "url": sm_decl,
                        "error": "unprocessed sitemap declaration (shared crawl limit reached)",
                        "missing_locations": 0,
                        "rejected_locations": 0,
                    }
                )
                continue
            part_urls, part_ok = _expand_sitemap_urls(
                site,
                sm_decl,
                max_children=10,
                max_urls=500 - len(sm_urls),
                lastmod_by_url=sitemap_lastmod_by_url,
                sitemap_reports=sitemap_reports,
                sitemap_errors=sitemap_errors,
                children_used=children_used,
            )
            sm_urls.extend(part_urls)
            if not part_ok:
                sitemap_complete = False
        listed_urls.update(sm_urls)
        unique_sm = sorted(listed_urls)
        if check_orphans and not crawl_truncated:
            orphan_sitemap_urls = [u for u in unique_sm if u not in linked_targets][:200]
        probed = 0
        for sm_u in unique_sm:
            if site.policy is not None and not site.policy.allows(_url_path_query(sm_u)):
                sitemap_robots_disallowed.append(sm_u)
                robots_skipped.add(sm_u.partition("?")[0])
                continue
            if sm_u in status_by_url:
                st = status_by_url[sm_u]
                err = error_by_url.get(sm_u, "")
                if (400 <= st < 600) or err:
                    broken_sitemap_urls.append(
                        {"url": sm_u, "status": st or None, **({"error": err} if err else {})}
                    )
                continue
            if not check_sitemap_urls or probed >= 50 or site.stopped:
                if check_sitemap_urls:
                    sitemap_complete = False
                continue
            probed += 1
            r_sm = site.fetch(sm_u)
            if r_sm.url == sm_u and r_sm.ok:
                probe, _ = read_page(r_sm, allow_private=site.allow_private)
                sitemap_probes.append(probe)
            status_by_url[sm_u] = r_sm.status
            error_by_url[sm_u] = r_sm.error
            if r_sm.error == "robots denied":
                sitemap_robots_disallowed.append(sm_u)
                robots_skipped.add(r_sm.url.partition("?")[0])
                continue
            if (400 <= r_sm.status < 600) or r_sm.error:
                broken_sitemap_urls.append(
                    {"url": sm_u, "status": r_sm.status or None, "error": r_sm.error or None}
                )
    elif (check_orphans or check_sitemap_urls) and site.stopped:
        sitemap_complete = False

    not_audited = sorted(robots_skipped)[:200]
    incomplete_reasons = []
    if bool(queue) or skipped_by_limit:
        incomplete_reasons.append("crawl_limit_reached")
    if site.stopped:
        incomplete_reasons.append(f"crawl_stopped:{site.stopped}")
    if links_truncated:
        incomplete_reasons.append("internal_link_limit_reached")
    if hreflang_truncated:
        incomplete_reasons.append("hreflang_limit_reached")
    if not_audited:
        incomplete_reasons.append("robots_disallowed_paths")
    if not sitemap_complete:
        incomplete_reasons.append("sitemap_incomplete")
    sitemap_rejected_locations = sum(e.get("rejected_locations", 0) for e in sitemap_errors)
    report = {
        "host": site.host,
        "robots": site.robot_report(),
        "pages": pages,
        "robots_skipped": not_audited,
        "not_audited_robots_disallowed": not_audited,
        "incomplete_reasons": incomplete_reasons,
        "audit_complete": not incomplete_reasons,
        "broken_links": broken_links,
        "broken_sitemap_urls": broken_sitemap_urls,
        "sitemap_robots_disallowed": sorted(set(sitemap_robots_disallowed))[:200],
        "sitemap_errors": sitemap_errors,
        "sitemap_rejected_locations": sitemap_rejected_locations,
        "sitemaps_checked": [r.get("url") for r in sitemap_reports if r.get("url")],
        "broken_hreflang_links": broken_hreflang_links,
        "non_reciprocal_hreflang": non_reciprocal_hreflang,
        "orphan_sitemap_urls": orphan_sitemap_urls,
        "crawl_truncated": crawl_truncated,
        "http_requests": site.requests,
        "ignored_links": ignored,
        "ssr_review_count": sum(p.get("ssr", {}).get("review", False) for p in pages),
    }
    primary_sm_report = sitemap_reports[0] if sitemap_reports else None
    report["freshness_integrity"] = audit_freshness_integrity(
        sitemap_report=primary_sm_report,
        pages=pages,
        sitemap_lastmod_by_url=sitemap_lastmod_by_url or None,
    )
    for info in pages + sitemap_probes:
        _indexing_context(info, site.policy, listed_urls)
    report["findings"] = _crawl_findings(report)
    for probe in sitemap_probes:
        report["findings"].extend(_noindex_contradictions(probe))
    return report


_W3C_DT_RE = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
)
_ISO_DT_RE = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?"
)


def valid_date(value):
    if not isinstance(value, str):
        return False
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            date.fromisoformat(value)
        elif _W3C_DT_RE.fullmatch(value):
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            return False
        return True
    except ValueError:
        return False


def _parse_iso_with_local(value):
    """Parse an ISO-8601 date or datetime into (utc_calendar_date, dt_or_none, local_calendar_date)."""
    if not isinstance(value, str):
        return None, None, None
    text = value.strip()
    if not text:
        return None, None, None
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
            d = date.fromisoformat(text)
            return d, None, d
        if _ISO_DT_RE.fullmatch(text):
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            local_d = dt.date()
            if dt.tzinfo is not None:
                dt_utc = dt.astimezone(timezone.utc)
                return dt_utc.date(), dt_utc, local_d
            return local_d, dt, local_d
    except ValueError:
        return None, None, None
    return None, None, None


def _parse_iso_calendar_date(value):
    """Parse an ISO-8601 date or datetime string into (calendar_date_utc, dt_or_none)."""
    cal, dt, _ = _parse_iso_with_local(value)
    return cal, dt


def _is_date_order_inverted(pub_raw, mod_raw):
    """Return True only when dateModified definitively precedes datePublished.

    Mixed date-only vs timezone-aware timestamps are compared conservatively
    across both local and UTC calendar dates so same-day offsets crossing UTC
    midnight do not produce false-positive inversions.
    """
    pub_utc, pub_dt, pub_local = _parse_iso_with_local(pub_raw)
    mod_utc, mod_dt, mod_local = _parse_iso_with_local(mod_raw)
    if pub_utc is None or mod_utc is None or pub_local is None or mod_local is None:
        return False
    if pub_dt is not None and mod_dt is not None:
        if (pub_dt.tzinfo is None) == (mod_dt.tzinfo is None):
            return mod_dt < pub_dt
        return mod_local < pub_local and mod_utc < pub_utc
    if pub_dt is None and mod_dt is None:
        return mod_utc < pub_utc
    return mod_local < pub_local and mod_utc < pub_utc


def _today_utc(reference_date=None):
    if reference_date is None:
        return datetime.now(timezone.utc).date()
    if isinstance(reference_date, datetime):
        return (
            reference_date.astimezone(timezone.utc).date()
            if reference_date.tzinfo is not None
            else reference_date.date()
        )
    if isinstance(reference_date, date):
        return reference_date
    if isinstance(reference_date, str):
        text = reference_date.strip()
        if not text:
            raise ValueError("Invalid reference_date: empty string (expected YYYY-MM-DD)")
        cal, _ = _parse_iso_calendar_date(text)
        if cal is None:
            raise ValueError(f"Invalid reference_date: {reference_date!r} (expected YYYY-MM-DD)")
        return cal
    raise ValueError(f"Unsupported reference_date type: {type(reference_date).__name__}")


def _safe_norm_url(url):
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        return _norm_canonical_url(raw)
    except ValueError:
        return raw


def sitemap_lastmod_map(r, *, max_urls=None):
    """Return {normalized_url: raw_lastmod} for valid <urlset> entries in a sitemap Response."""
    if not r.ok:
        return {}
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            return {}
        tree = ET.fromstring(xml)
        if tree.tag.split("}")[-1] != "urlset":
            return {}
        mapping = {}
        best_rank = {}
        for node in tree.findall("{*}url"):
            if max_urls is not None and len(mapping) >= max_urls:
                break
            loc = (node.findtext("{*}loc") or "").strip()
            lastmod = (node.findtext("{*}lastmod") or "").strip()
            if loc and lastmod and valid_date(lastmod):
                cal, dt = _parse_iso_calendar_date(lastmod)
                if cal is None:
                    continue
                try:
                    norm_loc = _norm_canonical_url(loc)
                except ValueError:
                    continue
                dt_rank = (
                    dt.timestamp()
                    if dt is not None and dt.tzinfo is not None
                    else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
                )
                rank = (cal, dt_rank, lastmod)
                if norm_loc not in best_rank or rank > best_rank[norm_loc]:
                    best_rank[norm_loc] = rank
                    mapping[norm_loc] = lastmod
        return mapping
    except (ET.ParseError, ValueError, LookupError):
        return {}


def sitemap(r, *, reference_date=None):
    report = r.summary()
    if not r.ok:
        return report
    today_utc = _today_utc(reference_date)
    future_cutoff = today_utc + timedelta(days=1)
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            raise ValueError()
        tree = ET.fromstring(xml)
        kind = tree.tag.split("}")[-1]
        entry = {"urlset": "url", "sitemapindex": "sitemap"}.get(kind)
        if not entry:
            raise ValueError()
        nodes = tree.findall("{*}" + entry)
        dates = []
        valid_dates = []
        url_best_lastmod = {}
        anonymous_calendar_dates = []
        future_entries = []
        seen_future = set()
        locations = 0
        for n in nodes:
            loc = (n.findtext("{*}loc") or "").strip()
            if loc:
                locations += 1
            raw_d = (n.findtext("{*}lastmod") or "").strip()
            dates.append(raw_d)
            if raw_d and valid_date(raw_d):
                valid_dates.append(raw_d)
                cal_date, dt = _parse_iso_calendar_date(raw_d)
                if cal_date is not None:
                    cal_str = cal_date.isoformat()
                    dt_rank = (
                        dt.timestamp()
                        if dt is not None and dt.tzinfo is not None
                        else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
                    )
                    if loc:
                        norm_loc = _safe_norm_url(loc)
                        prev = url_best_lastmod.get(norm_loc)
                        if prev is None or (cal_date, dt_rank, raw_d) > prev:
                            url_best_lastmod[norm_loc] = (cal_date, dt_rank, raw_d)
                    else:
                        anonymous_calendar_dates.append(cal_str)
                    if cal_date > future_cutoff:
                        sig = (_safe_norm_url(loc) if loc else "", raw_d)
                        if sig not in seen_future:
                            seen_future.add(sig)
                            future_entries.append(
                                {
                                    "url": loc or None,
                                    "lastmod": raw_d,
                                    "calendar_date": cal_str,
                                }
                            )
        calendar_dates = [item[0].isoformat() for item in url_best_lastmod.values()] + anonymous_calendar_dates
        uniform_lastmod = False
        uniform_date = None
        uniform_share_pct = None
        uniform_matching = 0
        if len(calendar_dates) >= 5:
            top_date, top_count = Counter(calendar_dates).most_common(1)[0]
            share = top_count / len(calendar_dates)
            uniform_share_pct = round(share * 100.0, 1)
            uniform_lastmod = share >= 0.8
            if uniform_lastmod:
                uniform_date = top_date
                uniform_matching = top_count
        report.update(
            kind=kind,
            entries=len(nodes),
            locations=locations,
            lastmod=sum(map(bool, dates)),
            valid_lastmod=len(valid_dates),
            distinct_lastmod_urls=len(calendar_dates),
            uniform_lastmod_suspected=uniform_lastmod,
            uniform_lastmod_date=uniform_date,
            uniform_lastmod_share_pct=uniform_share_pct,
            uniform_lastmod_matching=uniform_matching,
            future_lastmod_count=len(future_entries),
            future_lastmod_samples=future_entries[:20],
            future_lastmod_truncated=len(future_entries) > 20,
        )
        if not nodes or report["locations"] != len(nodes):
            report["error"] = "missing sitemap entries or locations"
    except (ET.ParseError, ValueError, LookupError):
        report["error"] = "invalid or unsupported sitemap"
    return report


def _page_freshness_findings(
    page,
    *,
    norm_lastmod_map=None,
    reference_date=None,
    mismatch_threshold_days=30,
):
    """Evaluate QRG Section 9.4 freshness integrity for a single page report."""
    findings = []
    if not isinstance(page, dict):
        return findings
    today_utc = _today_utc(reference_date)
    future_cutoff = today_utc + timedelta(days=1)
    page_url = page.get("url") or ""
    schema_dates = page.get("schema_dates") or {}

    raw_published = list(schema_dates.get("datePublished") or [])
    raw_modified = list(schema_dates.get("dateModified") or [])
    pairs = list(schema_dates.get("pairs") or [])
    # Allow direct flat datePublished/dateModified keys when invoked in unit tests or offline inputs.
    if not raw_published and page.get("datePublished"):
        raw_published = _schema_str_values(page.get("datePublished"))
    if not raw_modified and page.get("dateModified"):
        raw_modified = _schema_str_values(page.get("dateModified"))
    if not pairs and (raw_published or raw_modified):
        pairs = [{"types": [], "datePublished": raw_published, "dateModified": raw_modified}]

    seen_future = set()
    for field_name, values in (
        ("jsonld:datePublished", raw_published),
        ("jsonld:dateModified", raw_modified),
    ):
        for raw_val in values:
            cal, _ = _parse_iso_calendar_date(raw_val)
            if cal is not None and cal > future_cutoff:
                sig = (field_name, raw_val)
                if sig in seen_future:
                    continue
                seen_future.add(sig)
                findings.append(
                    {
                        "code": "freshness_future_date",
                        "severity": "high",
                        "url": page_url,
                        "field": field_name,
                        "value": raw_val,
                        "parsed_date": cal.isoformat(),
                        "reference_date_utc": today_utc.isoformat(),
                        "guideline": QRG_FRESHNESS_REF,
                        "message": (
                            f"{page_url or 'Page'} JSON-LD {field_name.split(':', 1)[1]}={raw_val} "
                            f"is in the future (> {future_cutoff.isoformat()} UTC; {QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Replace future-dated JSON-LD timestamps with actual past or current publication/modification dates.",
                    }
                )

    seen_order = set()
    for pair in pairs:
        pubs = pair.get("datePublished") or []
        mods = pair.get("dateModified") or []
        for pub_raw in pubs:
            for mod_raw in mods:
                if _is_date_order_inverted(pub_raw, mod_raw):
                    sig = (pub_raw, mod_raw)
                    if sig in seen_order:
                        continue
                    seen_order.add(sig)
                    findings.append(
                        {
                            "code": "schema_date_order_invalid",
                            "severity": "medium",
                            "url": page_url,
                            "datePublished": pub_raw,
                            "dateModified": mod_raw,
                            "guideline": QRG_FRESHNESS_REF,
                            "message": (
                                f"{page_url or 'Page'} JSON-LD dateModified ({mod_raw}) precedes "
                                f"datePublished ({pub_raw}) ({QRG_FRESHNESS_REF})."
                            ),
                            "fix": "Ensure JSON-LD dateModified is on or after datePublished and reflects substantive edits.",
                        }
                    )

    inline_sm_raw = str(page.get("sitemap_lastmod") or "").strip()
    if inline_sm_raw:
        inline_sm_cal, _ = _parse_iso_calendar_date(inline_sm_raw)
        if inline_sm_cal is not None and inline_sm_cal > future_cutoff:
            sig = ("sitemap:lastmod", inline_sm_raw)
            if sig not in seen_future:
                seen_future.add(sig)
                findings.append(
                    {
                        "code": "freshness_future_date",
                        "severity": "high",
                        "url": page_url or "/sitemap.xml",
                        "field": "sitemap:lastmod",
                        "value": inline_sm_raw,
                        "parsed_date": inline_sm_cal.isoformat(),
                        "reference_date_utc": today_utc.isoformat(),
                        "guideline": QRG_FRESHNESS_REF,
                        "message": (
                            f"Sitemap <lastmod> {inline_sm_raw} for {page_url or 'sitemap entry'} "
                            f"is in the future (> {future_cutoff.isoformat()} UTC; {QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Correct future-dated <lastmod> timestamps to actual past or current UTC modification dates.",
                    }
                )

    sm_raw = inline_sm_raw or None
    if not sm_raw and norm_lastmod_map and page_url:
        try:
            sm_raw = norm_lastmod_map.get(_norm_canonical_url(page_url))
        except ValueError:
            sm_raw = None
    if sm_raw and raw_modified:
        sm_date, _ = _parse_iso_calendar_date(sm_raw)
        parsed_mods = []
        for mod_raw in raw_modified:
            mod_date, _ = _parse_iso_calendar_date(mod_raw)
            if mod_date is not None:
                parsed_mods.append((mod_date, mod_raw))
        if sm_date is not None and parsed_mods:
            latest_mod_date, latest_mod_raw = max(parsed_mods, key=lambda item: item[0])
            drift_days = abs((sm_date - latest_mod_date).days)
            if drift_days > mismatch_threshold_days:
                findings.append(
                    {
                        "code": "schema_date_modified_mismatch",
                        "severity": "low",
                        "url": page_url,
                        "sitemap_lastmod": sm_raw,
                        "schema_date_modified": latest_mod_raw,
                        "drift_days": drift_days,
                        "guideline": QRG_FRESHNESS_REF,
                        "message": (
                            f"{page_url or 'Page'} sitemap <lastmod> ({sm_raw}) and JSON-LD dateModified "
                            f"({latest_mod_raw}) diverge by {drift_days} days (> {mismatch_threshold_days} days; "
                            f"{QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Synchronize sitemap <lastmod> and JSON-LD dateModified to the same substantive edit date.",
                    }
                )
    return findings


def _sitemap_freshness_findings(sitemap_report, *, reference_date=None):
    """Evaluate QRG Section 9.4 freshness integrity for a sitemap report."""
    findings = []
    if not isinstance(sitemap_report, dict):
        return findings
    if sitemap_report.get("error") or sitemap_report.get("status") != 200:
        return findings
    today_utc = _today_utc(reference_date)
    future_cutoff = today_utc + timedelta(days=1)
    sm_url = sitemap_report.get("url") or "/sitemap.xml"

    if sitemap_report.get("uniform_lastmod_suspected"):
        matching = sitemap_report.get("uniform_lastmod_matching")
        total = sitemap_report.get("distinct_lastmod_urls") or sitemap_report.get("valid_lastmod")
        share_pct = sitemap_report.get("uniform_lastmod_share_pct")
        top_date = sitemap_report.get("uniform_lastmod_date")
        detail = (
            f"{matching}/{total} ({share_pct}%) sitemap <lastmod> values share the exact calendar date {top_date}"
            if matching and total and top_date
            else "At least 80% of sitemap <lastmod> values share the exact same calendar date"
        )
        findings.append(
            {
                "code": "sitemap_uniform_lastmod",
                "severity": "medium",
                "url": sm_url,
                "date": top_date,
                "share_pct": share_pct,
                "matching_urls": matching,
                "total_lastmod_urls": total,
                "guideline": QRG_FRESHNESS_REF,
                "message": (
                    f"{detail} (possible build-time auto-bump; "
                    f"{QRG_FRESHNESS_REF} warns against misleading freshness timestamps)."
                ),
                "fix": "Emit per-page substantive edit dates in <lastmod> rather than global deploy/build timestamps.",
            }
        )

    for sample in sitemap_report.get("future_lastmod_samples") or []:
        raw_val = sample.get("lastmod")
        cal_str = sample.get("calendar_date")
        if not cal_str and raw_val:
            cal, _ = _parse_iso_calendar_date(raw_val)
            cal_str = cal.isoformat() if cal is not None else None
        findings.append(
            {
                "code": "freshness_future_date",
                "severity": "high",
                "url": sample.get("url") or sm_url,
                "field": "sitemap:lastmod",
                "value": raw_val,
                "parsed_date": cal_str,
                "reference_date_utc": today_utc.isoformat(),
                "guideline": QRG_FRESHNESS_REF,
                "message": (
                    f"Sitemap <lastmod> {raw_val} for {sample.get('url') or sm_url} "
                    f"is in the future (> {future_cutoff.isoformat()} UTC; {QRG_FRESHNESS_REF})."
                ),
                "fix": "Correct future-dated <lastmod> timestamps to actual past or current UTC modification dates.",
            }
        )
    return findings


def audit_freshness_integrity(
    *,
    sitemap_report=None,
    sitemap_xml=None,
    pages=None,
    sitemap_lastmod_by_url=None,
    reference_date=None,
    mismatch_threshold_days=30,
):
    """Run QRG Section 9.4 freshness integrity checks across sitemap <lastmod> and JSON-LD dates."""
    today_utc = _today_utc(reference_date)
    if sitemap_xml is not None and sitemap_report is None:
        raw_bytes = sitemap_xml.encode("utf-8") if isinstance(sitemap_xml, str) else bytes(sitemap_xml)
        resp = Response("https://sitemap.local/sitemap.xml", 200, raw_bytes, "application/xml")
        sitemap_report = sitemap(resp, reference_date=today_utc)
        if sitemap_lastmod_by_url is None:
            sitemap_lastmod_by_url = sitemap_lastmod_map(resp)

    norm_map = {}
    for k, v in (sitemap_lastmod_by_url or {}).items():
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
            try:
                norm_map[_norm_canonical_url(k.strip())] = v.strip()
            except ValueError:
                norm_map[k.strip()] = v.strip()

    sitemap_valid = None
    sitemap_error = None
    if isinstance(sitemap_report, dict):
        if sitemap_report.get("error") or sitemap_report.get("status") != 200:
            sitemap_valid = False
            sitemap_error = sitemap_report.get("error") or f"HTTP {sitemap_report.get('status')}"
        else:
            sitemap_valid = True

    findings = []
    seen_sigs = set()

    def _finding_sig(item):
        return (
            item.get("code"),
            _safe_norm_url(item.get("url") or ""),
            item.get("field"),
            item.get("value"),
            item.get("datePublished"),
            item.get("dateModified"),
        )

    sitemap_findings = _sitemap_freshness_findings(sitemap_report, reference_date=today_utc)
    for ff in sitemap_findings:
        sig = _finding_sig(ff)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            findings.append(ff)

    sitemap_future_emitted = sum(1 for f in findings if f["code"] == "freshness_future_date")
    sitemap_future_reported = (
        max(sitemap_future_emitted, int(sitemap_report.get("future_lastmod_count") or 0))
        if sitemap_valid is True and isinstance(sitemap_report, dict)
        else sitemap_future_emitted
    )
    omitted_sitemap_future = max(0, sitemap_future_reported - sitemap_future_emitted)

    seen_urls = set()
    for page in pages or ():
        if not isinstance(page, dict):
            continue
        final_url = page.get("url") or ""
        if final_url and final_url in seen_urls:
            continue
        if final_url:
            seen_urls.add(final_url)
        page_findings = _page_freshness_findings(
            page,
            norm_lastmod_map=norm_map,
            reference_date=today_utc,
            mismatch_threshold_days=mismatch_threshold_days,
        )
        for pf in page_findings:
            sig = _finding_sig(pf)
            if sig in seen_sigs:
                continue
            # If sitemap already counted this exact (url, lastmod) beyond the 20 display samples,
            # avoid double-counting against omitted_sitemap_future.
            if (
                pf.get("code") == "freshness_future_date"
                and pf.get("field") == "sitemap:lastmod"
                and sitemap_valid is True
                and omitted_sitemap_future > 0
                and norm_map.get(_safe_norm_url(pf.get("url") or "")) == pf.get("value")
            ):
                omitted_sitemap_future -= 1
            seen_sigs.add(sig)
            findings.append(pf)

    total_future_count = (
        sum(1 for f in findings if f["code"] == "freshness_future_date") + omitted_sitemap_future
    )
    truncated = omitted_sitemap_future > 0 or bool(
        isinstance(sitemap_report, dict) and sitemap_report.get("future_lastmod_truncated")
    )

    return {
        "ok": (not findings) and (sitemap_valid is not False),
        "sitemap_valid": sitemap_valid,
        **({"sitemap_error": sitemap_error} if sitemap_error is not None else {}),
        "truncated": truncated,
        "reference_date_utc": today_utc.isoformat(),
        "guideline": QRG_FRESHNESS_REF,
        "uniform_lastmod_suspected": any(f["code"] == "sitemap_uniform_lastmod" for f in findings),
        "future_date_count": total_future_count,
        "date_order_invalid_count": sum(1 for f in findings if f["code"] == "schema_date_order_invalid"),
        "date_mismatch_count": sum(1 for f in findings if f["code"] == "schema_date_modified_mismatch"),
        "findings": findings,
    }


def _analyze_llms_structure(content):
    """Extract H1 heading and Markdown link-list structure from llms.txt content."""
    has_h1 = any(ln.lstrip().startswith("# ") for ln in content.splitlines())
    links = []
    md_links = []
    seen = set()
    for _label, raw_href in _LLMS_MD_LINK_RE.findall(content):
        href = raw_href.strip()
        if not href or href in seen:
            continue
        seen.add(href)
        links.append(href)
        if href.partition("?")[0].partition("#")[0].lower().endswith(".md"):
            md_links.append(href)
    list_links = _LLMS_LIST_LINK_RE.findall(content)
    return {
        "has_h1": has_h1,
        "link_count": len(links),
        "list_link_count": len(list_links),
        "md_link_count": len(md_links),
        "md_links": md_links,
        "valid": bool(has_h1 and links),
    }


def text_file(r, *, check_brand_steering=False, check_structure=False):
    report = r.summary()
    if r.ok:
        try:
            content = r.body.decode("utf-8-sig").strip()
            if not content or content.startswith("<") or r.mime == "text/html":
                raise ValueError()
            report.update(bytes=len(r.body), heading=content.startswith("# "))
            if check_structure:
                report["structure"] = _analyze_llms_structure(content)
            if check_brand_steering:
                report["brand_steering"] = detect_llms_txt_brand_steering(content)
        except ValueError:
            report["error"] = "empty or unexpected text response"
    return report


def _verify_agent_skills_v020(site, resp):
    """Verify /.well-known/agent-skills/index.json against RFC v0.2.0 schema and SHA-256 digests."""
    schema_errors = []
    digest_mismatches = []
    digest_verified = 0
    skills_checked = 0
    truncated = False

    try:
        payload = json.loads(resp.body.decode("utf-8-sig"), parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        return {
            "checked": True,
            "valid_schema": False,
            "schema_errors": ["invalid UTF-8 or JSON in /.well-known/agent-skills/index.json"],
            "skills_checked": 0,
            "digest_verified": 0,
            "digest_mismatches": [],
            "truncated": False,
        }

    if not isinstance(payload, dict):
        schema_errors.append("root must be a JSON object")
        return {
            "checked": True,
            "valid_schema": False,
            "schema_errors": schema_errors,
            "skills_checked": 0,
            "digest_verified": 0,
            "digest_mismatches": [],
            "truncated": False,
        }

    if payload.get("$schema") != AGENT_SKILLS_SCHEMA_V020:
        schema_errors.append(
            f"$schema must equal '{AGENT_SKILLS_SCHEMA_V020}'"
        )

    skills = payload.get("skills")
    if not isinstance(skills, list):
        schema_errors.append("'skills' must be a JSON array")
        skills = []

    valid_entries = []
    for idx, entry in enumerate(skills):
        if not isinstance(entry, dict):
            schema_errors.append(f"skills[{idx}] must be an object")
            continue
        name = entry.get("name")
        if (
            not isinstance(name, str)
            or not (1 <= len(name) <= AGENT_SKILLS_MAX_NAME_LEN)
            or not AGENT_SKILLS_NAME_RE.fullmatch(name)
        ):
            schema_errors.append(
                f"skills[{idx}].name must be 1-{AGENT_SKILLS_MAX_NAME_LEN} lowercase alphanumeric/hyphen chars matching RFC v0.2.0"
            )
        desc = entry.get("description")
        if (
            not isinstance(desc, str)
            or not desc.strip()
            or len(desc) > AGENT_SKILLS_MAX_DESCRIPTION_LEN
        ):
            schema_errors.append(
                f"skills[{idx}].description must be a non-empty string of at most {AGENT_SKILLS_MAX_DESCRIPTION_LEN} characters"
            )
        stype = entry.get("type")
        if stype not in AGENT_SKILLS_ALLOWED_TYPES:
            schema_errors.append(
                f"skills[{idx}].type must be one of {sorted(AGENT_SKILLS_ALLOWED_TYPES)}"
            )
        raw_url = entry.get("url")
        resolved_url = None
        if not isinstance(raw_url, str) or not raw_url.strip():
            schema_errors.append(f"skills[{idx}].url must be a non-empty string")
        else:
            try:
                resolved_url = resolve_link(
                    site.root + "/.well-known/agent-skills/index.json",
                    raw_url,
                    site.host,
                    allow_private=site.allow_private,
                    expected_scheme=site.scheme,
                )
            except ValueError as exc:
                schema_errors.append(f"skills[{idx}].url invalid or off-host: {exc}")
        raw_digest = entry.get("digest")
        digest_hex = None
        digest_match = (
            AGENT_SKILLS_DIGEST_RE.fullmatch(raw_digest)
            if isinstance(raw_digest, str)
            else None
        )
        if not digest_match:
            schema_errors.append(
                f"skills[{idx}].digest must match 'sha256:<64 lowercase hex chars>'"
            )
        else:
            digest_hex = digest_match.group(1)

        if resolved_url and digest_hex and stype in AGENT_SKILLS_ALLOWED_TYPES:
            safe_name = (name.strip()[:120] if isinstance(name, str) and name.strip() else f"skill-{idx}")
            valid_entries.append((safe_name, resolved_url, digest_hex))

    for name, skill_url, expected_hex in valid_entries:
        if skills_checked >= MAX_AGENT_SKILLS_TO_VERIFY or site.stopped:
            truncated = True
            break
        skills_checked += 1
        r_sk = site.fetch(skill_url)
        if not r_sk.ok:
            digest_mismatches.append(
                {
                    "name": name,
                    "url": skill_url,
                    "expected": f"sha256:{expected_hex}",
                    "actual": None,
                    "status": r_sk.status or None,
                    "error": r_sk.error or f"HTTP {r_sk.status}",
                }
            )
            continue
        actual_hex = hashlib.sha256(r_sk.body).hexdigest().lower()
        if actual_hex.lower() != expected_hex.lower():
            digest_mismatches.append(
                {
                    "name": name,
                    "url": skill_url,
                    "expected": f"sha256:{expected_hex}",
                    "actual": f"sha256:{actual_hex}",
                    "status": r_sk.status,
                    "error": "sha256 digest mismatch",
                }
            )
        else:
            digest_verified += 1

    return {
        "checked": True,
        "schema_version": "0.2.0",
        "valid_schema": len(schema_errors) == 0,
        "schema_errors": schema_errors[:25],
        "skills_checked": skills_checked,
        "digest_verified": digest_verified,
        "digest_mismatches": digest_mismatches[:25],
        "truncated": truncated,
    }


def txt_records(output):
    """Join strings within one TXT RR, keeping distinct RRs separate."""
    records = []
    pending = None
    for line in output.splitlines():
        marker = re.search(r"\b(?:text\s*=|TXT\s*=|IN\s+TXT\b)", line, re.I)
        if marker:
            if pending:
                records.append(pending)
            pending = ""
            line = line[marker.end() :]
        if not line.strip():
            continue
        if not line.lstrip().startswith('"'):
            if pending:
                records.append(pending)
            pending = None
            continue
        chunks = re.findall(r'"((?:[^"\\]|\\.)*)"', line)
        value = "".join(chunks).replace(r"\"", '"').replace("\\\\", "\\")
        if pending is not None:
            pending += value
        elif value:
            records.append(value)
    if pending:
        records.append(pending)
    return records


def _resolve_dns_tool(tool):
    if sys.platform == "win32" and tool == "nslookup":
        sysroot = os.environ.get("SystemRoot")
        if not sysroot:
            return None
        candidate = os.path.realpath(os.path.join(sysroot, "System32", "nslookup.exe"))
        if not os.path.isfile(candidate):
            return None
        if shutil.which(tool) is None:
            return None
        return candidate
    exe = shutil.which(tool)
    if not exe or not os.path.isabs(exe):
        return None
    try:
        cwd_real = os.path.realpath(os.getcwd())
        exe_real = os.path.realpath(exe)
        if os.path.normcase(os.path.dirname(exe_real)) == os.path.normcase(cwd_real):
            return None
    except OSError:
        return None
    if sys.platform == "win32" and not exe_real.lower().endswith(".exe"):
        return None
    return exe_real


def _dns_tools_available():
    return any(_resolve_dns_tool(tool) for tool in ("dig", "nslookup"))


def lookup_txt(name, deadline=None):
    """None indicates unavailable evidence. Empty lists denote negative answers."""
    if not re.fullmatch(r"(?:_dmarc\.|(?:default\.)?_bimi\.)?" + DOMAIN.pattern, name):
        raise Refused("invalid TXT owner")
    for tool, args in (
        ("dig", ["-r", name + ".", "TXT", "+timeout=3", "+tries=1"]),
        ("nslookup", ["-type=TXT", name + "."]),
    ):
        if deadline is not None and time.monotonic() >= deadline:
            return None
        exe = _resolve_dns_tool(tool)
        if not exe:
            continue
        timeout = 8.0
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return None
            timeout = min(timeout, max(0.1, rem))
        try:
            result = subprocess.run(
                [exe, *args],
                capture_output=True,
                timeout=timeout,
                text=True,
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        records = txt_records(result.stdout)
        if result.returncode == 0 and records:
            return records
        output = result.stdout + "\n" + result.stderr
        if re.search(
            r"timed out|SERVFAIL|REFUSED|no servers|server failed|format error",
            output,
            re.I,
        ):
            continue
        if re.search(
            r"NXDOMAIN|non[- ]existent domain|no (?:TXT )?records|"
            r"primary name server\s*=|status: NOERROR,.*?ANSWER: 0\b",
            output,
            re.I | re.S,
        ):
            return []
    return None


def parse_txt(kind, records, *, unknown_reason=None):
    """Selected publication signals only. Never return raw TXT or mailbox data."""
    versions = {
        "spf": r"v=spf1(?=\s|$)",
        "dmarc": r"v=DMARC1(?=\s*;|\s*$)",
        "bimi": r"v=BIMI1(?=\s*;|\s*$)",
    }
    if records is None:
        out = {"state": "unknown"}
        if unknown_reason:
            out["reason"] = unknown_reason
        return out
    matching = [r.strip() for r in records if re.match(versions[kind], r.strip(), re.I)]
    if len(matching) != 1:
        return {"state": "multiple" if matching else "missing"}
    record = matching[0]
    if kind == "spf":
        terms = record.lower().split()[1:]
        qualifier = next((s for s in terms if re.fullmatch(r"[+?~-]?all", s)), None)
        return {
            "state": "present",
            "all": qualifier,
            "redirect": any(s.startswith("redirect=") for s in terms),
            "permissive": qualifier in ("all", "+all"),
        }
    tags = {}
    for part in record.split(";"):
        if not part.strip():
            continue
        k, eq, v = part.partition("=")
        key = k.strip().lower()
        if not eq or not key or key in tags:
            return {"state": "malformed"}
        tags[key] = v.strip()
    if kind == "dmarc":
        policy = tags.get("p", "none").lower()
        if policy not in ("none", "reject", "quarantine"):
            return {"state": "malformed"}
        return {
            "state": "present",
            "policy": policy,
            "implicit_policy": "p" not in tags,
            "weak": policy == "none",
            "rua": bool(tags.get("rua")),
        }
    return {
        "state": "present",
        "logo_https": tags.get("l", "").lower().startswith("https://"),
        "authority_https": tags.get("a", "").lower().startswith("https://"),
    }


def dns_report(host, fixtures=None, deadline=None):
    host = domain(host)
    owners = {
        "spf": host,
        "dmarc": "_dmarc." + host,
        "bimi": "_bimi." + host,
        "bimi_default": "default._bimi." + host,
    }
    has_tool = True if fixtures is not None else _dns_tools_available()
    report = {}
    for key, name in owners.items():
        if fixtures is None:
            if deadline is not None and time.monotonic() >= deadline:
                records = None
                reason = "time budget"
            else:
                if report:
                    sleep_for = 0.5
                    if deadline is not None:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            report[key] = {
                                "owner": name,
                                **parse_txt(key.split("_")[0], None, unknown_reason="time budget"),
                            }
                            continue
                        sleep_for = min(sleep_for, rem)
                    time.sleep(sleep_for)
                if deadline is not None and time.monotonic() >= deadline:
                    records = None
                    reason = "time budget"
                else:
                    try:
                        records = lookup_txt(name, deadline=deadline)
                    except TypeError:
                        records = lookup_txt(name)
                    if records is not None:
                        reason = None
                    elif deadline is not None and time.monotonic() >= deadline:
                        reason = "time budget"
                    elif not has_tool:
                        reason = "no dig or nslookup on PATH"
                    else:
                        reason = "resolver failure"
        else:
            records = fixtures.get(name, [])
            reason = "fixture unavailable" if records is None else None
        report[key] = {
            "owner": name,
            **parse_txt(key.split("_")[0], records, unknown_reason=reason),
        }
    return report


def check_html_limited_bots(literal):
    """Compare a supplied JS literal with bot tokens without executing code."""
    if literal is None:
        return {"state": "unknown from public HTML"}
    if not isinstance(literal, str) or len(literal) > 4096:
        raise Refused("expected a regex literal of at most 4096 characters")
    match = re.fullmatch(r"/([A-Za-z0-9-]+(?:\|[A-Za-z0-9-]+)*)/(i?)", literal.strip())
    if not match:
        return {"state": "requires local review"}
    choices, flag = match.groups()
    terms = (choices.lower() if flag else choices).split("|")
    return {
        "state": "supplied literal",
        "token_matches": {
            bot: any(term in (bot.lower() if flag else bot) for term in terms)
            for bot in AI_BOTS
        },
    }


def _norm_canonical_url(u):
    parts = urlsplit(u)
    path = parts.path or "/"
    query = "?" + parts.query if parts.query else ""
    return f"{parts.scheme}://{parts.netloc.lower()}{path}{query}"


def _google_noindex(page):
    return page.get("noindex_meta") or page.get("google_noindex_header", page.get("noindex_header"))


def _indexing_context(page, policy, listed_urls):
    if page.get("status") != 200 or not _google_noindex(page):
        return
    url = page["url"]
    page["sitemap_listed"] = url in listed_urls
    if policy is not None:
        page["googlebot_allowed"] = policy.allows(_url_path_query(url), "Googlebot")


def _noindex_contradictions(page):
    """Only a Googlebot block or a sitemap listing conflicts with observed noindex."""
    if page.get("status") != 200 or not _google_noindex(page):
        return []
    reasons = []
    if page.get("googlebot_allowed") is False:
        reasons.append("Googlebot cannot see noindex because robots.txt blocks this path")
    if page.get("sitemap_listed"):
        reasons.append("the sitemap lists this noindex URL")
    if not reasons:
        return []
    return [{
        "code": "robots_noindex_contradiction", "severity": "medium", "url": page["url"],
        "message": ". ".join(reasons) + ".",
        "fix": "If indexing is intended, remove noindex. For soft retirement, allow crawling and remove sitemap entries.",
    }]


def _valid_retry_after(value):
    value = value.strip()
    if re.fullmatch(r"\d+", value, re.ASCII):
        return True
    if not re.fullmatch(r"[A-Z][a-z]{2}, \d\d [A-Z][a-z]{2} \d{4} \d\d:\d\d:\d\d GMT", value, re.ASCII):
        return False
    try:
        retry = parsedate_to_datetime(value)
        # Round-trip in English to check the weekday independently of the system locale.
        return format_datetime(retry, usegmt=True) == value and retry > datetime.now(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return False


def _removal_findings(page):
    """Review observed HTTP signals without assuming the operator's intent."""
    status = page.get("status")
    if status == 200 and _google_noindex(page):
        page["removal_state"] = "soft_retirement"
        return []
    code, severity = "removal_state_mismatch", "medium"
    if status == 410:
        page["removal_state"] = "permanent_removal"
        code, severity = "page_removal_state", "info"
        fix = "Confirm permanent removal and update internal links and sitemaps."
    elif status == 503:
        page["removal_state"] = "temporary_outage"
        if _valid_retry_after(page.get("retry_after") or ""):
            code = "page_removal_state"
            fix = "Monitor the temporary outage and restore service promptly."
        else:
            severity = "high"
            fix = "Send Retry-After as delay seconds or a future HTTP date with HTTP 503. Restore service when ready."
    elif status == 404:
        page["removal_state"] = "review_removal"
        fix = ("Confirm the missing URL. Use 410 Gone for permanent removal or a crawlable "
               "200 + noindex for soft retirement. Restore unintended losses.")
    elif status == 500:
        page["removal_state"] = "review_outage"
        fix = "Investigate the server error. Use 503 + Retry-After for a temporary outage."
    else:
        return []
    return [{"code": code, "severity": severity, "url": page.get("url"), "removal_state": page["removal_state"],
             "message": f"Review HTTP {status} against the intended page state.", "fix": fix}]


def _crawl_findings(report):
    findings = []
    allowed = report.get("robots", {}).get("allowed_at_seed") or {}
    for bot in AI_BOTS:
        if allowed.get(bot) is False:
            findings.append(
                {
                    "code": "robots_blocks_ai_bot",
                    "severity": "high",
                    "message": f"{bot} is disallowed at the seed path by robots.txt.",
                    "fix": f"Remove the Disallow rule or add an explicit Allow for {bot} if public indexing is intended.",
                }
            )
    rob_cs = report.get("robots", {}).get("content_signals") or {}
    rob_cu = report.get("robots", {}).get("content_usage") or {}
    if rob_cs.get("ai-input") == "no" or rob_cu.get("ai-use") == "n":
        findings.append(
            {
                "code": "content_signal_blocks_ai_input",
                "severity": "high",
                "message": "robots.txt Content-Signal/Content-Usage disables live AI grounding (ai-input=no or ai-use=n).",
                "fix": "Set ai-input=yes (and ai-use=y) for public pages if you want AI search citations.",
            }
        )
    elif rob_cs and "ai-input" not in rob_cs:
        findings.append(
            {
                "code": "content_signal_missing_ai_input",
                "severity": "low",
                "message": "robots.txt declares Content-Signal without an explicit ai-input value (scanner blank-switch trap).",
                "fix": "Explicitly declare ai-input=yes alongside search=yes in Content-Signal.",
            }
        )
    titles_by_norm = {}
    descs_by_norm = {}
    seen_final_urls = set()
    for page in report.get("pages", []):
        if page.get("error") == "robots denied":
            if page.get("depth", 0) == 0:
                findings.append(
                    {
                        "code": "seed_robots_denied",
                        "severity": "medium",
                        "message": f"Seed URL {page.get('url')} is disallowed by robots.txt.",
                        "fix": "Confirm whether the seed URL should be publicly crawlable in robots.txt.",
                    }
                )
            continue
        if page.get("redirect_hops", 0) > 1:
            chain_str = " -> ".join(
                [page["redirect_chain"][0]["from"], *(h["to"] for h in page["redirect_chain"])]
            )
            findings.append(
                {
                    "code": "redirect_chain",
                    "severity": "medium",
                    "url": page.get("requested_url") or page.get("url"),
                    "hops": page["redirect_hops"],
                    "message": f"Multi-hop redirect chain ({page['redirect_hops']} hops): {chain_str}.",
                    "fix": "Update internal links and server rules to point directly to the final canonical URL in a single hop.",
                }
            )
        findings.extend(_removal_findings(page))
        if page.get("status") in (410, 503) and not page.get("error"):
            continue
        if page.get("error") or page.get("status") != 200:
            findings.append(
                {
                    "code": "page_fetch_failed",
                    "severity": "high",
                    "url": page.get("url"),
                    "message": f"{page.get('url')} returned status={page.get('status')} error={page.get('error')}.",
                    "fix": "Confirm the intended page state. Restore HTTP 200 for active pages.",
                }
            )
            continue
        final_url = page.get("url") or ""
        if final_url and final_url in seen_final_urls:
            # Already audited this final canonical destination (e.g. reached again via redirect alias)
            continue
        if final_url:
            seen_final_urls.add(final_url)
        findings.extend(_noindex_contradictions(page))
        if page.get("noindex_meta"):
            findings.append(
                {
                    "code": "page_noindex",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has a robots noindex meta tag.",
                    "fix": "Remove noindex if the page should be indexed, or confirm pre-launch hold.",
                }
            )
        if page.get("noindex_header"):
            findings.append(
                {
                    "code": "page_x_robots_noindex",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} sends HTTP X-Robots-Tag: {page.get('x_robots_tag')}.",
                    "fix": "Remove noindex/none from HTTP X-Robots-Tag header if the page should be indexed.",
                }
            )
        if page.get("noarchive_meta") or page.get("noarchive_header"):
            findings.append(
                {
                    "code": "bing_noarchive_deprecation",
                    "severity": "low",
                    "url": final_url,
                    "message": (
                        f"{final_url} uses noarchive/nocache directives; Bing deprecates noarchive/nocache "
                        "for AI preferences on 2027-03-01 in favor of ai-grounding or __usage_ai-training."
                    ),
                    "fix": "Migrate AI opt-out controls from noarchive/nocache to ai-grounding or robots.txt __usage_ai-training before 2027-03-01.",
                }
            )
        ag_candidates = [
            str(val).strip()
            for val in (page.get("ai_grounding_meta"), page.get("ai_grounding_header"))
            if val
        ]
        ag_disallow = next(
            (val for val in ag_candidates if val.lower() in _AI_GROUNDING_DISALLOW_VALUES),
            None,
        )
        ag_restricted = next(
            (val for val in ag_candidates if val.lower() in _AI_GROUNDING_RESTRICTED_VALUES),
            None,
        )
        if ag_disallow is not None:
            findings.append(
                {
                    "code": "bing_ai_grounding_blocked",
                    "severity": "low",
                    "url": final_url,
                    "value": ag_disallow,
                    "message": f"{final_url} disables Bing AI grounding via ai-grounding={ag_disallow}.",
                    "fix": "Confirm whether excluding this page from Bing AI grounding is intentional.",
                }
            )
        elif ag_restricted is not None:
            findings.append(
                {
                    "code": "bing_ai_grounding_restricted",
                    "severity": "low",
                    "url": final_url,
                    "value": ag_restricted,
                    "classification": "restricted_grounding",
                    "message": (
                        f"{final_url} restricts extended Bing AI grounding via ai-grounding={ag_restricted} "
                        "(distinct from full ai-grounding:disallow)."
                    ),
                    "fix": "Confirm whether restricting extended Bing AI grounding for this page is intentional.",
                }
            )
        canon_decls = list(page.get("canonical_declarations") or [])
        if not canon_decls:
            for c_url in page.get("canonical") or []:
                canon_decls.append({"href": c_url, "source": "html", "valid": True})
            for d in page.get("discovery_links") or []:
                if "canonical" in d.get("rel", "").lower().split():
                    canon_decls.append(
                        {
                            "href": d.get("url", ""),
                            "source": "http_link",
                            "valid": d.get("valid", True),
                            **({"error": d["error"]} if d.get("error") else {}),
                        }
                    )
        if canon_decls and final_url:
            norm_self = _norm_canonical_url(final_url)
            invalid_canonicals = []
            comparable_targets = []
            seen_norm_targets = {}
            for decl in canon_decls:
                href = (decl.get("href") or "").strip()
                parts = urlsplit(href) if href else None
                if not href or not parts or parts.scheme not in ("http", "https") or not parts.netloc:
                    invalid_canonicals.append(decl)
                    continue
                norm_t = _norm_canonical_url(href)
                if norm_t not in seen_norm_targets:
                    seen_norm_targets[norm_t] = href
                    comparable_targets.append((norm_t, href, decl))
            if invalid_canonicals:
                findings.append(
                    {
                        "code": "canonical_invalid",
                        "severity": "medium",
                        "url": final_url,
                        "declarations": invalid_canonicals[:10],
                        "message": f"{final_url} declares {len(invalid_canonicals)} invalid canonical target(s).",
                        "fix": "Use a single absolute HTTPS URL for rel='canonical' across HTML and HTTP Link headers.",
                    }
                )
            if len(comparable_targets) > 1:
                findings.append(
                    {
                        "code": "canonical_conflict",
                        "severity": "medium",
                        "url": final_url,
                        "canonicals": [href for _, href, _ in comparable_targets],
                        "message": (
                            f"{final_url} declares conflicting canonical targets: "
                            f"{', '.join(href for _, href, _ in comparable_targets[:5])}."
                        ),
                        "fix": "Emit a single consistent canonical URL across HTML <link rel='canonical'> and HTTP Link headers.",
                    }
                )
            elif len(comparable_targets) == 1:
                norm_t, href, decl = comparable_targets[0]
                if norm_t != norm_self or decl.get("valid") is False:
                    findings.append(
                        {
                            "code": "canonical_mismatch",
                            "severity": "medium",
                            "url": final_url,
                            "canonical": href,
                            "message": f"{final_url} declares canonical {href} instead of self.",
                            "fix": "Point rel='canonical' to the page's own canonical URL unless intentional consolidation.",
                        }
                    )
        if "title" in page and not (page.get("title") or "").strip():
            findings.append(
                {
                    "code": "missing_title",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} is missing a non-empty <title> tag.",
                    "fix": "Add a unique, descriptive <title> inside <head>.",
                }
            )
        if page.get("h1_count") == 0:
            findings.append(
                {
                    "code": "missing_h1",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has no visible <h1> heading.",
                    "fix": "Add one clear primary <h1> heading describing the page topic.",
                }
            )
        if page.get("has_viewport") is False:
            findings.append(
                {
                    "code": "missing_viewport",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} is missing <meta name='viewport'>.",
                    "fix": "Add <meta name='viewport' content='width=device-width, initial-scale=1'> inside <head>.",
                }
            )
        if page.get("missing_alt_count", 0) > 0:
            findings.append(
                {
                    "code": "missing_alt",
                    "severity": "medium",
                    "url": final_url,
                    "count": page["missing_alt_count"],
                    "message": f"{final_url} has {page['missing_alt_count']} <img> element(s) missing an alt attribute.",
                    "fix": "Add descriptive alt text to informative images or explicit alt='' to decorative images.",
                }
            )
        if page.get("searchinject_hits"):
            findings.append(
                {
                    "code": "searchinject_hidden_prompt_risk",
                    "severity": "high",
                    "url": final_url,
                    "matches": page["searchinject_hits"],
                    "message": f"{final_url} contains hidden-text prompt-injection patterns ({', '.join(page['searchinject_hits'][:3])}) that risk Google SearchInject exclusion.",
                    "fix": "Remove hidden LLM instructions or prompt-override strings from concealed DOM nodes.",
                }
            )
        if page.get("invalid_json_ld"):
            findings.append(
                {
                    "code": "invalid_json_ld",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has {page['invalid_json_ld']} invalid JSON-LD block(s).",
                    "fix": "Fix JSON syntax in <script type='application/ld+json'>.",
                }
            )
        if page.get("ssr", {}).get("review"):
            findings.append(
                {
                    "code": "ssr_review_needed",
                    "severity": "medium",
                    "url": final_url,
                    "message": f"{final_url} has {page['ssr'].get('hidden_suspense', 0)} hidden Suspense container(s) or zero visible words.",
                    "fix": "Render primary content directly in initial server HTML outside Suspense fallbacks.",
                }
            )
        findings.extend(_page_freshness_findings(page))
        t_norm = " ".join((page.get("title") or "").split()).casefold()
        if t_norm and final_url:
            titles_by_norm.setdefault(t_norm, []).append(final_url)
        d_norm = " ".join((page.get("description") or "").split()).casefold()
        if d_norm and final_url:
            descs_by_norm.setdefault(d_norm, []).append(final_url)
    for t_norm, urls in sorted(titles_by_norm.items()):
        if len(urls) > 1:
            findings.append(
                {
                    "code": "duplicate_title",
                    "severity": "medium",
                    "urls": urls,
                    "message": f"Duplicate <title> shared across {len(urls)} pages: {', '.join(urls)}.",
                    "fix": "Give every indexable page a distinct <title> matching its primary intent.",
                }
            )
    for d_norm, urls in sorted(descs_by_norm.items()):
        if len(urls) > 1:
            findings.append(
                {
                    "code": "duplicate_description",
                    "severity": "medium",
                    "urls": urls,
                    "message": f"Duplicate meta description shared across {len(urls)} pages: {', '.join(urls)}.",
                    "fix": "Write a distinct meta description summarizing each page's unique answer.",
                }
            )
    for broken in report.get("broken_links") or []:
        if broken.get("found_on"):
            findings.append(
                {
                    "code": "broken_internal_link",
                    "severity": "high",
                    "url": broken.get("url"),
                    "found_on": broken.get("found_on"),
                    "message": f"Internal link {broken.get('url')} (from {broken.get('found_on')}) returned HTTP {broken.get('status')}.",
                    "fix": "Fix or remove the broken internal link, or restore the target route.",
                }
            )
    for broken_sm in report.get("broken_sitemap_urls") or []:
        findings.append(
            {
                "code": "sitemap_broken_url",
                "severity": "high",
                "url": broken_sm.get("url"),
                "message": f"Sitemap URL {broken_sm.get('url')} returned status={broken_sm.get('status')} error={broken_sm.get('error')}.",
                "fix": "Remove non-200 URLs from sitemap.xml or restore the route.",
            }
        )
    for dis_sm in report.get("sitemap_robots_disallowed") or []:
        findings.append(
            {
                "code": "robots_disallowed_in_sitemap",
                "severity": "high",
                "url": dis_sm,
                "message": f"Sitemap URL {dis_sm} is blocked by robots.txt (contradiction; page not audited).",
                "fix": "Either allow crawling in robots.txt or remove the blocked URL from sitemap.xml.",
            }
        )
    for broken_hl in report.get("broken_hreflang_links") or []:
        findings.append(
            {
                "code": "hreflang_broken_target",
                "severity": "high",
                "url": broken_hl.get("url"),
                "hreflang": broken_hl.get("hreflang"),
                "found_on": broken_hl.get("found_on"),
                "message": f"hreflang='{broken_hl.get('hreflang')}' target {broken_hl.get('url')} (from {broken_hl.get('found_on')}) returned HTTP {broken_hl.get('status')}.",
                "fix": "Fix or remove broken hreflang alternate URLs so every locale link resolves to HTTP 200.",
            }
        )
    for non_recip in report.get("non_reciprocal_hreflang") or []:
        findings.append(
            {
                "code": "hreflang_missing_return_link",
                "severity": "medium",
                "url": non_recip.get("target"),
                "source": non_recip.get("source"),
                "hreflang": non_recip.get("hreflang"),
                "message": (
                    f"hreflang='{non_recip.get('hreflang')}' target {non_recip.get('target')} "
                    f"does not link back to {non_recip.get('source')} (missing reciprocal return tag)."
                ),
                "fix": "Add a reciprocal rel='alternate' hreflang link on the target page pointing back to the source URL.",
            }
        )
    if not report.get("crawl_truncated") and report.get("orphan_sitemap_urls"):
        findings.append(
            {
                "code": "orphan_sitemap_page",
                "severity": "low",
                "urls": report["orphan_sitemap_urls"],
                "message": f"{len(report['orphan_sitemap_urls'])} sitemap URL(s) were not linked from any crawled HTML page.",
                "fix": "Add internal HTML links from hub or footer pages to each canonical sitemap URL.",
            }
        )
    for sm_err in report.get("sitemap_errors") or []:
        findings.append(
            {
                "code": "sitemap_invalid_or_incomplete",
                "severity": "medium",
                "url": sm_err.get("url"),
                "missing_locations": sm_err.get("missing_locations", 0),
                "rejected_locations": sm_err.get("rejected_locations", 0),
                "message": (
                    f"Sitemap {sm_err.get('url')} validation failed or was incomplete: "
                    f"{sm_err.get('error')}."
                ),
                "fix": "Ensure every declared sitemap returns valid XML with absolute same-host HTTPS <loc> entries.",
            }
        )
    not_audited = report.get("not_audited_robots_disallowed") or report.get("robots_skipped") or []
    if not_audited:
        findings.append(
            {
                "code": "robots_disallowed_paths",
                "severity": "info",
                "not_audited": True,
                "urls": not_audited,
                "message": f"{len(not_audited)} linked or sitemap path(s) are disallowed by robots.txt and were NOT audited: {', '.join(not_audited[:10])}.",
                "fix": "Verify these paths are intentionally blocked in robots.txt; do not assume disallowed pages are clean.",
            }
        )
    non_robots_incomplete = [
        r for r in (report.get("incomplete_reasons") or []) if r != "robots_disallowed_paths"
    ]
    if non_robots_incomplete:
        findings.append(
            {
                "code": "audit_incomplete",
                "severity": "medium",
                "reasons": non_robots_incomplete,
                "message": (
                    f"Crawl coverage was incomplete ({', '.join(non_robots_incomplete)}); "
                    "unvisited URLs or unchecked declarations cannot be assumed clean."
                ),
                "fix": "Increase crawl limits or resolve sitemap/discovery errors so the full site is audited.",
            }
        )
    freshness = report.get("freshness_integrity")
    if isinstance(freshness, dict):
        existing_sigs = {
            (
                f.get("code"),
                _safe_norm_url(f.get("url") or ""),
                f.get("field"),
                f.get("value"),
                f.get("datePublished"),
                f.get("dateModified"),
            )
            for f in findings
        }
        for ff in freshness.get("findings") or []:
            sig = (
                ff.get("code"),
                _safe_norm_url(ff.get("url") or ""),
                ff.get("field"),
                ff.get("value"),
                ff.get("datePublished"),
                ff.get("dateModified"),
            )
            if sig not in existing_sigs:
                existing_sigs.add(sig)
                findings.append(ff)
    return findings


def _setup_findings(report):
    findings = _crawl_findings({"robots": report["robots"], "pages": [report["page"]]})
    sm = report.get("sitemap", {})
    if sm.get("error") or sm.get("status") != 200:
        findings.append(
            {
                "code": "sitemap_invalid_or_missing",
                "severity": "medium",
                "message": f"Sitemap check failed ({sm.get('url', '/sitemap.xml')}): status={sm.get('status')} error={sm.get('error')}.",
                "fix": "Publish a valid XML sitemap and declare its URL in robots.txt.",
            }
        )
    else:
        entries = sm.get("entries") or 0
        lastmod = sm.get("lastmod") or 0
        valid_lastmod = sm.get("valid_lastmod") or 0
        if entries > 0 and lastmod < entries:
            findings.append(
                {
                    "code": "sitemap_missing_lastmod",
                    "severity": "low",
                    "message": f"Sitemap has {entries} entries but only {lastmod} include <lastmod>.",
                    "fix": "Emit accurate ISO-8601 <lastmod> timestamps on sitemap entries (never fake date-bumping).",
                }
            )
        if lastmod > 0 and valid_lastmod < lastmod:
            findings.append(
                {
                    "code": "sitemap_invalid_lastmod",
                    "severity": "medium",
                    "message": f"Sitemap has {lastmod - valid_lastmod} invalid <lastmod> value(s).",
                    "fix": "Format every <lastmod> value as W3C ISO-8601 date or UTC timestamp.",
                }
            )
    freshness = report.get("freshness_integrity")
    freshness_findings = (
        freshness.get("findings", [])
        if isinstance(freshness, dict)
        else _sitemap_freshness_findings(sm)
    )
    existing_sigs = {
        (f.get("code"), f.get("url"), f.get("field"), f.get("value"), f.get("datePublished"), f.get("dateModified"))
        for f in findings
    }
    for ff in freshness_findings:
        sig = (
            ff.get("code"),
            ff.get("url"),
            ff.get("field"),
            ff.get("value"),
            ff.get("datePublished"),
            ff.get("dateModified"),
        )
        if sig not in existing_sigs:
            existing_sigs.add(sig)
            findings.append(ff)
    md = report.get("markdown_negotiation") or {}
    if md.get("checked") and md.get("served_markdown") and not md.get("vary_accept"):
        findings.append(
            {
                "code": "markdown_negotiation_missing_vary",
                "severity": "medium",
                "message": "Endpoint served text/markdown for Accept: text/markdown without Vary: Accept.",
                "fix": "Emit Vary: Accept on content-negotiated responses to prevent CDN cache poisoning.",
            }
        )
    llms = report.get("llms.txt", {})
    if llms.get("error") or llms.get("status") != 200:
        findings.append(
            {
                "code": "llms_txt_missing",
                "severity": "low",
                "message": f"/llms.txt returned status={llms.get('status')} error={llms.get('error')}.",
                "fix": "Publish a plain-text Markdown /llms.txt summary of public pages.",
            }
        )
    else:
        llms_struct = llms.get("structure")
        if isinstance(llms_struct, dict) and not llms_struct.get("valid"):
            findings.append(
                {
                    "code": "llms_txt_structure_invalid",
                    "severity": "low",
                    "message": (
                        f"/llms.txt structure incomplete (has_h1={llms_struct.get('has_h1')}, "
                        f"link_count={llms_struct.get('link_count', 0)})."
                    ),
                    "fix": "Start /llms.txt with a Markdown H1 ('# Site Name') and include a Markdown link list of key docs/pages.",
                }
            )
        md_check = llms.get("md_links_check") or {}
        for broken_md in md_check.get("broken_links") or []:
            findings.append(
                {
                    "code": "llms_txt_broken_md_link",
                    "severity": "medium",
                    "url": broken_md.get("url"),
                    "message": f"/llms.txt links to {broken_md.get('url')} which returned status={broken_md.get('status')} error={broken_md.get('error')}.",
                    "fix": "Ensure every linked .md document in /llms.txt returns HTTP 200 without errors.",
                }
            )
        for noindex_md in md_check.get("noindex_links") or []:
            findings.append(
                {
                    "code": "llms_txt_noindex_md_link",
                    "severity": "medium",
                    "url": noindex_md.get("url"),
                    "message": f"/llms.txt links to {noindex_md.get('url')} which sends a noindex directive.",
                    "fix": "Remove noindex from public .md pages referenced by /llms.txt or remove private links from /llms.txt.",
                }
            )
    ar = report.get("agent_readiness") or {}
    skills_ver = ar.get("agent_skills_verification")
    if isinstance(skills_ver, dict) and skills_ver.get("checked"):
        if not skills_ver.get("valid_schema"):
            findings.append(
                {
                    "code": "agent_skills_schema_invalid",
                    "severity": "medium",
                    "errors": skills_ver.get("schema_errors") or [],
                    "message": (
                        "/.well-known/agent-skills/index.json failed RFC v0.2.0 schema validation: "
                        + "; ".join((skills_ver.get("schema_errors") or [])[:3])
                    ),
                    "fix": (
                        f"Set '$schema' to '{AGENT_SKILLS_SCHEMA_V020}', use type in ('skill-md', 'archive'), "
                        "and include a valid 'sha256:<64 lowercase hex>' digest for every skill."
                    ),
                }
            )
        for mm in skills_ver.get("digest_mismatches") or []:
            findings.append(
                {
                    "code": "agent_skills_digest_mismatch",
                    "severity": "high",
                    "url": mm.get("url"),
                    "skill": mm.get("name"),
                    "expected": mm.get("expected"),
                    "actual": mm.get("actual"),
                    "message": (
                        f"Agent Skill '{mm.get('name')}' ({mm.get('url')}) failed SHA-256 digest verification "
                        f"({mm.get('error')})."
                    ),
                    "fix": "Recompute the SHA-256 digest of the published skill artifact and update /.well-known/agent-skills/index.json.",
                }
            )
    reach = report.get("ai_reachability") or {}
    if reach.get("checked"):
        for bname in reach.get("blocked_bots") or ():
            p_info = (reach.get("probes") or {}).get(bname) or {}
            p_outcome = p_info.get("outcome") or (
                "server_error" if (p_info.get("status") or 0) >= 500 else "access_denied"
            )
            if p_outcome == "server_error":
                msg = (
                    f"AI/search bot UA '{bname}' received HTTP {p_info.get('status')} server error "
                    f"while baseline returned HTTP {reach.get('baseline_status')}."
                )
                fix_msg = (
                    f"Investigate origin or edge server errors triggered by {bname} User-Agent requests "
                    "so live AI/search retrieval succeeds."
                )
            else:
                msg = (
                    f"AI/search bot UA '{bname}' was denied at the edge "
                    f"(status={p_info.get('status')}) while baseline returned HTTP {reach.get('baseline_status')}."
                )
                fix_msg = (
                    f"Allow {bname} through CDN/WAF rules so live AI/search retrieval is not silently blocked."
                )
            findings.append(
                {
                    "code": "ai_bot_edge_blocked",
                    "severity": "high",
                    "bot": bname,
                    "status": p_info.get("status"),
                    "error": p_info.get("error"),
                    "block_type": p_outcome,
                    "message": msg,
                    "fix": fix_msg,
                }
            )
        for bname in reach.get("probe_failed_bots") or ():
            p_info = (reach.get("probes") or {}).get(bname) or {}
            findings.append(
                {
                    "code": "ai_bot_probe_inconclusive",
                    "severity": "info",
                    "bot": bname,
                    "status": p_info.get("status"),
                    "error": p_info.get("error"),
                    "outcome": "inconclusive",
                    "message": (
                        f"AI/search bot UA '{bname}' reachability probe was inconclusive due to a transport error "
                        f"({p_info.get('error') or 'no HTTP response'})."
                    ),
                    "fix": (
                        f"Retry the {bname} reachability probe to distinguish transient network/timeout issues "
                        "from intentional CDN/WAF filtering."
                    ),
                }
            )
    host = report.get("host") or ""
    for llms_name in ("llms.txt", "llms-full.txt"):
        llms_doc = report.get(llms_name, {})
        if not isinstance(llms_doc, dict) or llms_doc.get("error") or llms_doc.get("status") != 200:
            continue
        steering = llms_doc.get("brand_steering") or {}
        if steering.get("detected"):
            llms_url = f"https://{host}/{llms_name}" if host else f"/{llms_name}"
            triggered = steering.get("rules_triggered") or []
            excerpts = [m.get("excerpt", "") for m in (steering.get("matches") or [])[:5] if isinstance(m, dict)]
            findings.append(
                {
                    "code": "llms_txt_brand_steering",
                    "severity": "medium",
                    "url": llms_url,
                    "file": llms_name,
                    "rules_triggered": triggered,
                    "matches": excerpts,
                    "message": (
                        f"/{llms_name} contains self-promotional AI brand-steering directives "
                        f"({', '.join(triggered[:3])}) that risk model distrust and user-visible prompt exposure."
                    ),
                    "fix": (
                        f"Remove instructional or self-promotional AI steering directives from /{llms_name} "
                        "and keep only neutral, verifiable entity facts, canonical URLs, and factual citation guidance."
                    ),
                }
            )
    idx = report.get("indexnow", {})
    if idx.get("checked") and not idx.get("matches"):
        findings.append(
            {
                "code": "indexnow_key_mismatch",
                "severity": "high",
                "message": "IndexNow root key file is missing or does not match the supplied key.",
                "fix": "Host UTF-8 /<key>.txt at the domain root returning HTTP 200 without redirect.",
            }
        )
    dns = report.get("dns") or {}
    spf = dns.get("spf", {})
    if spf.get("permissive"):
        findings.append(
            {
                "code": "spf_permissive",
                "severity": "high",
                "message": f"SPF record uses permissive qualifier ({spf.get('all')}), allowing any host to send mail.",
                "fix": "Replace +all/all with ~all or -all after verifying authorized mail senders.",
            }
        )
    elif spf.get("state") == "multiple":
        findings.append(
            {
                "code": "spf_multiple",
                "severity": "medium",
                "message": "Multiple SPF TXT records detected (RFC 7208 PermError).",
                "fix": "Consolidate all authorized senders into a single v=spf1 TXT record.",
            }
        )
    elif spf.get("state") == "missing":
        findings.append(
            {
                "code": "spf_missing",
                "severity": "medium",
                "message": "No SPF TXT record found for the domain.",
                "fix": "Publish a single v=spf1 TXT record specifying authorized senders or v=spf1 -all.",
            }
        )
    dmarc = dns.get("dmarc", {})
    if dmarc.get("state") in ("missing", "malformed") or dmarc.get("weak"):
        findings.append(
            {
                "code": "dmarc_weak_or_missing",
                "severity": "medium",
                "message": f"DMARC state={dmarc.get('state')} policy={dmarc.get('policy')}.",
                "fix": "After operator DNS review, stage a valid DMARC record with rua reporting and enforcement.",
            }
        )
    return findings


def verify_setup(
    url,
    indexnow_key=None,
    delay=1.0,
    *,
    dns_fixtures=None,
    html_limited_bots=None,
    max_duration=DEFAULT_BUDGET_SECONDS,
    check_markdown=False,
    check_agent_ready=False,
    check_ai_reachability=False,
    allow_private=False,
):
    if indexnow_key is not None and (
        not isinstance(indexnow_key, str) or not re.fullmatch(KEY, indexnow_key)
    ):
        raise Refused("invalid IndexNow key format")
    bots = check_html_limited_bots(html_limited_bots)
    site = Site(url, delay, max_duration=max_duration, allow_private=allow_private)
    page, _ = read_page(site.fetch(site.seed), allow_private=site.allow_private)
    markdown_negotiation = {"checked": False}
    if check_markdown and not site.stopped:
        md_resp = site.fetch(site.seed, accept="text/markdown, text/html;q=0.9")
        vary_tokens = [tok.strip().lower() for tok in (md_resp.vary or "").split(",") if tok.strip()]
        markdown_negotiation = {
            **md_resp.summary(),
            "checked": True,
            "mime": md_resp.mime or None,
            "served_markdown": md_resp.ok and md_resp.mime == "text/markdown",
            "vary_accept": "accept" in vary_tokens or "*" in vary_tokens,
            "x_markdown_tokens": md_resp.x_markdown_tokens or None,
            "content_signal_header": _parse_policy_kv(md_resp.content_signal),
            "content_usage_header": _parse_policy_kv(md_resp.content_usage),
        }
    agent_readiness = {"checked": False}
    if check_agent_ready and not site.stopped:
        probes = {}
        skills_verification = None
        for probe_path in (
            "/index.md",
            "/.well-known/agent-skills/index.json",
            "/.well-known/api-catalog",
            "/.well-known/mcp.json",
        ):
            if site.stopped:
                break
            r_p = site.fetch(site.root + probe_path)
            probes[probe_path] = {"status": r_p.status or None, "ok": r_p.ok, "mime": r_p.mime or None}
            if probe_path == "/.well-known/agent-skills/index.json" and r_p.ok:
                skills_verification = _verify_agent_skills_v020(site, r_p)
        guessed = {}
        for gp in AGENT_GUESS_PATHS:
            if site.stopped:
                break
            r_g = site.fetch(site.root + gp)
            guessed[gp] = {"status": r_g.status or None, "ok": r_g.ok, "final_url": r_g.url}
        agent_readiness = {
            "checked": True,
            "well_known_and_markdown": probes,
            "agent_url_guesses": guessed,
            "guessed_404_paths": [p for p, info in guessed.items() if info["status"] == 404],
        }
        if skills_verification is not None:
            agent_readiness["agent_skills_verification"] = skills_verification
    ai_reachability = {"checked": False}
    if check_ai_reachability and not site.stopped:
        baseline_status = page.get("status")
        ua_probes = {}
        blocked_bots = []
        access_denied_bots = []
        server_error_bots = []
        probe_failed_bots = []
        for bot_name, ua_str in AI_REACHABILITY_UAS:
            if site.stopped:
                break
            r_ua = site.fetch(site.seed, user_agent=ua_str, stop_on_backoff=False)
            ua_status = r_ua.status or None
            is_access_denied = bool(
                ua_status is not None and ua_status in AI_REACHABILITY_ACCESS_DENIED_STATUSES
            )
            is_server_error = bool(ua_status is not None and ua_status >= 500)
            is_inconclusive = bool(
                not is_access_denied and not is_server_error and (bool(r_ua.error) or ua_status is None)
            )
            if is_access_denied:
                outcome = "access_denied"
            elif is_server_error:
                outcome = "server_error"
            elif is_inconclusive:
                outcome = "inconclusive"
            elif r_ua.ok:
                outcome = "allowed"
            else:
                outcome = "other_http_error"
            is_blocked = bool(baseline_status == 200 and (is_access_denied or is_server_error))
            ua_probes[bot_name] = {
                "user_agent": ua_str,
                "status": ua_status,
                "ok": r_ua.ok,
                "error": r_ua.error or None,
                "outcome": outcome,
                "blocked": is_blocked,
                "inconclusive": is_inconclusive,
            }
            if is_blocked:
                blocked_bots.append(bot_name)
                if is_access_denied:
                    access_denied_bots.append(bot_name)
                elif is_server_error:
                    server_error_bots.append(bot_name)
            elif is_inconclusive:
                probe_failed_bots.append(bot_name)
        ai_reachability = {
            "checked": True,
            "baseline_status": baseline_status,
            "probes": ua_probes,
            "blocked_bots": blocked_bots,
            "access_denied_bots": access_denied_bots,
            "server_error_bots": server_error_bots,
            "probe_failed_bots": probe_failed_bots,
        }
    files = {
        name: text_file(
            site.fetch(site.root + "/" + name),
            check_brand_steering=True,
            check_structure=(name == "llms.txt"),
        )
        for name in ("llms.txt", "llms-full.txt")
    }
    llms_doc = files.get("llms.txt") or {}
    llms_struct = llms_doc.get("structure")
    if isinstance(llms_struct, dict) and llms_struct.get("md_links") and not site.stopped:
        checked_md = []
        broken_md = []
        noindex_md = []
        seen_md = set()
        md_truncated = False
        for raw_href in llms_struct["md_links"]:
            try:
                resolved_md = resolve_link(
                    site.root + "/llms.txt",
                    raw_href,
                    site.host,
                    allow_private=site.allow_private,
                    expected_scheme=site.scheme,
                )
            except ValueError:
                continue
            if resolved_md in seen_md:
                continue
            if len(seen_md) >= MAX_LLMS_MD_LINKS or site.stopped:
                md_truncated = True
                break
            if site.policy is not None and not site.policy.allows(_url_path_query(resolved_md)):
                continue
            seen_md.add(resolved_md)
            r_md = site.fetch(resolved_md)
            xrob_src = r_md.x_robots_headers or ([r_md.x_robots_tag] if r_md.x_robots_tag else ())
            has_ni = _has_noindex(xrob_src, is_header=True)
            if r_md.ok and r_md.mime in ("text/html", "application/xhtml+xml"):
                p_md, _ = read_page(r_md, allow_private=site.allow_private)
                has_ni = has_ni or bool(p_md.get("noindex_meta"))
            is_md_mirror = resolved_md.split("?", 1)[0].lower().endswith(".md") or r_md.mime == "text/markdown"
            md_link_hdrs = parse_rfc8288_links(
                r_md.url, r_md.link_headers, allow_private=site.allow_private
            )
            canonical_html_urls = [
                d["url"]
                for d in md_link_hdrs
                if _is_html_compatible_canonical_link(d, source_url=r_md.url)
            ]
            intentional_md_noindex = bool(is_md_mirror and has_ni and canonical_html_urls)
            entry_md = {
                "url": resolved_md,
                "status": r_md.status or None,
                "ok": r_md.ok,
                "noindex": has_ni,
                **({"canonical_html_link": canonical_html_urls[0]} if canonical_html_urls else {}),
                **({"intentional_md_noindex": True} if intentional_md_noindex else {}),
                **({"error": r_md.error} if r_md.error else {}),
            }
            checked_md.append(entry_md)
            if not r_md.ok:
                broken_md.append(entry_md)
            elif has_ni and not intentional_md_noindex:
                noindex_md.append(entry_md)
        llms_doc["md_links_check"] = {
            "checked": len(checked_md),
            "ok_count": sum(
                1
                for item in checked_md
                if item["ok"] and (not item["noindex"] or item.get("intentional_md_noindex"))
            ),
            "broken_links": broken_md,
            "noindex_links": noindex_md,
            "truncated": md_truncated,
        }
    sitemap_url = (
        site.policy.sitemap_urls[0]
        if site.policy and site.policy.sitemap_urls
        else site.root + "/sitemap.xml"
    )
    sm_resp = site.fetch(sitemap_url)
    xml = sitemap(sm_resp)
    xml["url"] = sitemap_url
    _indexing_context(page, site.policy, _sitemap_same_host_urls(
        sm_resp, site.host, allow_private=site.allow_private, expected_scheme=site.scheme
    ))
    sm_lastmod_by_url = sitemap_lastmod_map(sm_resp)
    freshness_integrity = audit_freshness_integrity(
        sitemap_report=xml,
        pages=[page],
        sitemap_lastmod_by_url=sm_lastmod_by_url,
    )
    indexnow = {"checked": False}
    if indexnow_key:
        key_file = site.fetch(site.root + "/" + indexnow_key + ".txt", redirects=0)
        indexnow = {
            **key_file.summary(),
            "checked": True,
            "matches": key_file.ok
            and key_file.body.removeprefix(b"\xef\xbb\xbf").strip()
            == indexnow_key.encode("ascii"),
        }
    dns_host = urlsplit(site.seed).hostname or site.host
    dns_applicable = True
    if site.allow_private:
        if dns_fixtures is None:
            dns_applicable = False
        else:
            try:
                dns_host = domain(dns_host)
            except Refused:
                dns_applicable = False
    if not dns_applicable:
        dns = {}
    else:
        try:
            dns = dns_report(dns_host, dns_fixtures, deadline=site.deadline)
        except TypeError:
            dns = dns_report(dns_host, dns_fixtures)
    report = {
        "host": site.host,
        "page": page,
        "robots": site.robot_report(),
        "sitemap": xml,
        "freshness_integrity": freshness_integrity,
        **files,
        "markdown_negotiation": markdown_negotiation,
        "agent_readiness": agent_readiness,
        "ai_reachability": ai_reachability,
        "indexnow": indexnow,
        "htmlLimitedBots": bots,
        "dns": dns,
        "http_requests": site.requests,
    }
    report["findings"] = _setup_findings(report)
    return report


def skills_dir():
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
    local = Path(__file__).resolve().parent / "skills"
    if local.is_dir():
        return local
    raise Refused("bundled skills directory not found")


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
    "indexnow_key": {"type": "string", "pattern": "^" + KEY + "$"},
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
            ("url", "delay", "max_duration", "max_pages", "max_depth", "check_orphans", "check_sitemap_urls"),
        ),
        (
            "verify-setup",
            "Inspect public setup files, RFC 8288 Link/markdown headers, sitemap lastmod, HTML and DNS",
            (
                "url",
                "delay",
                "max_duration",
                "indexnow_key",
                "html_limited_bots",
                "check_markdown",
                "check_agent_ready",
                "check_ai_reachability",
            ),
        ),
    )
]


def handle_tool(name, arguments, *, allowed_hosts):
    """Synchronous MCP tools/call adapter. Keep the allowlist outside model input."""
    try:
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if (
            not tool
            or not isinstance(arguments, dict)
            or arguments.keys() - tool["inputSchema"]["properties"].keys()
        ):
            raise Refused("unsupported tool or arguments")
        if isinstance(allowed_hosts, str):
            raise Refused("unapproved host")
        try:
            normalized_hosts = {
                h.lower() for h in allowed_hosts if isinstance(h, str)
            }
        except TypeError:
            raise Refused("unapproved host") from None
        if urlsplit(clean_url(arguments.get("url"))).hostname not in normalized_hosts:
            raise Refused("unapproved host")
        props = tool["inputSchema"]["properties"]
        for key, value in arguments.items():
            if props[key].get("type") == "boolean" and not isinstance(value, bool):
                raise Refused(f"{key} must be a boolean")
        result = (crawl if name == "crawl" else verify_setup)(**arguments)
    except (Refused, TypeError, UnicodeError, RecursionError) as exc:
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": str(exc)
                    if isinstance(exc, Refused)
                    else ("nesting depth exceeded" if isinstance(exc, RecursionError) else "invalid arguments"),
                }
            ],
        }
    return {
        "structuredContent": result,
        "content": [{"type": "text", "text": json.dumps(result)}],
        "isError": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="geo-seo-site-verify", description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for tool in TOOLS:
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
            default=DEFAULT_BUDGET_SECONDS,
            help="total wall-clock budget in seconds (1-600, default 180)",
        )
        cmd.add_argument(
            "--strict",
            action="store_true",
            help="exit 1 if any non-info structured finding is reported",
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
            print(skills_dir())
            return 0
        except Refused as exc:
            parser.error(str(exc))
    strict = args.pop("strict")
    try:
        report = (crawl if command == "crawl" else verify_setup)(**args)
    except (Refused, UnicodeError, RecursionError) as exc:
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


if __name__ == "__main__":
    raise SystemExit(main())
