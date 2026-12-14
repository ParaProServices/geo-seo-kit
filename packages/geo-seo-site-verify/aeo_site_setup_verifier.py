"""Public HTTPS site diagnostics. Python 3.12, standard library only.

CLI: python aeo_site_setup_verifier.py --help
MCP: register TOOLS and dispatch handle_tool(name, arguments, allowed_hosts=...)
with a trusted host list supplied by the embedding server. Treat results as data.
"""

import argparse
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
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

BOT = "AEOSiteVerifier"
AI_BOTS = (
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "PerplexityBot",
    "Google-Extended",
    "Bingbot",
    "xAI-Bot",
    "GrokAgent",
    "Twitterbot",
)
MAX_BYTES = 2_097_152
TIMEOUT = 10
DEFAULT_BUDGET_SECONDS = 180.0
_CALL_DEADLINE: ContextVar[float | None] = ContextVar("_CALL_DEADLINE", default=None)
REDIRECTS = {301, 302, 303, 307, 308}
LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
DOMAIN = re.compile(rf"(?:{LABEL}\.)+[A-Za-z]([A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?")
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
    if name.endswith((".local", ".localhost", ".internal", ".home.arpa", ".onion")):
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


def clean_url(value, host=None, *, allow_private=False):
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
        if parts.scheme not in ("http", "https") or parts.username or parts.password:
            raise Refused("only HTTP/HTTPS without credentials")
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


def resolve_link(base, href, host=None, *, allow_private=False):
    if not href or re.search(r"[\x00-\x1f\\\x7f]", href):
        raise Refused("invalid link")
    joined = urljoin(base, href)
    try:
        return clean_url(joined, host, allow_private=allow_private)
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
        return address != "168.63.129.16" and ip not in ipaddress.ip_network(
            "192.0.0.0/24"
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


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, timeout=TIMEOUT, deadline=None):
        super().__init__(host, timeout=timeout)
        self._deadline = deadline

    def _remaining(self):
        if self._deadline is None:
            return TIMEOUT
        rem = self._deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("request deadline exceeded")
        return min(TIMEOUT, max(0.1, rem))

    def connect(self):
        family, ip = endpoint(self.host)
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(self._remaining())
            raw.connect((ip, 443))
            raw.settimeout(self._remaining())
            self.sock = ssl.create_default_context().wrap_socket(
                raw, server_hostname=self.host
            )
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


@dataclass
class Response:
    url: str
    status: int = 0
    body: bytes = b""
    mime: str = ""
    location: str = ""
    error: str = ""
    link_header: bool = False
    link_headers: tuple = ()
    vary: str = ""
    x_robots_tag: str = ""
    content_signal: str = ""
    content_usage: str = ""
    x_markdown_tokens: str = ""
    requested_url: str = ""
    redirect_hops: int = 0
    redirect_chain: tuple = ()

    @property
    def ok(self):
        return self.status == 200 and not self.error

    def summary(self):
        return {"status": self.status or None, "error": self.error or None}


def get_once(url, deadline=None, accept=None, *, allow_private=False):
    url = clean_url(url, allow_private=allow_private)
    parts = urlsplit(url)
    now = time.monotonic()
    bound = deadline if deadline is not None else _CALL_DEADLINE.get()
    req_deadline = now + TIMEOUT if bound is None else min(bound, now + TIMEOUT)
    if req_deadline <= now:
        raise TimeoutError("time budget")
    timeout = min(TIMEOUT, max(0.1, req_deadline - now))
    if allow_private:
        if parts.scheme == "http":
            conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
        else:
            conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout)
    else:
        conn = PinnedHTTPS(parts.hostname, timeout=timeout, deadline=req_deadline)
    target = parts.path + ("?" + parts.query if parts.query else "")
    headers = {
        "User-Agent": BOT + "/1.0",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if accept:
        headers["Accept"] = accept
    try:
        conn.request("GET", target, headers=headers)
        if time.monotonic() > req_deadline:
            raise TimeoutError("time budget")
        with conn.getresponse() as r:
            link_headers = tuple(r.headers.get_all("Link") or ())
            x_robots = ", ".join(r.headers.get_all("X-Robots-Tag") or ())
            result = Response(
                url,
                r.status,
                mime=r.headers.get_content_type(),
                location=r.getheader("Location", ""),
                link_header=bool(link_headers),
                link_headers=link_headers,
                vary=r.getheader("Vary", ""),
                x_robots_tag=x_robots,
                content_signal=r.getheader("Content-Signal", ""),
                content_usage=r.getheader("Content-Usage", ""),
                x_markdown_tokens=r.getheader("x-markdown-tokens", ""),
            )
            if r.status != 200:
                return result
            if r.getheader("Content-Encoding", "identity").lower() != "identity":
                result.error = "unsupported content encoding"
                return result
            if r.length is not None and r.length > MAX_BYTES:
                result.error = "body too large"
                return result
            data = bytearray()
            while chunk := r.read1(min(65536, MAX_BYTES + 1 - len(data))):
                data.extend(chunk)
                if time.monotonic() > req_deadline:
                    raise TimeoutError("time budget")
                if len(data) > MAX_BYTES:
                    result.error = "body too large"
                    return result
            if r.length:
                result.error = "truncated body"
            else:
                result.body = bytes(data)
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


class Robots:
    def __init__(self, body, host=None, *, allow_private=False):
        self.groups = []
        agents, rules = [], []
        self.sitemaps = 0
        self.sitemap_urls = []
        self.content_signals = {}
        self.content_usage = {}
        for line in body.splitlines():
            key, sep, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not sep:
                continue
            if key == "user-agent" and value:
                if rules:
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
            elif key in ("allow", "disallow", "crawl-delay") and agents:
                rules.append((key, normalized(value)))
            elif key == "content-signal" and value:
                self.content_signals.update(_parse_policy_kv(value))
            elif key == "content-usage" and value:
                self.content_usage.update(_parse_policy_kv(value))
            elif key == "sitemap" and value:
                self.sitemaps += 1
                if host is not None and len(self.sitemap_urls) < 3:
                    try:
                        cleaned = clean_url(value, host, allow_private=allow_private)
                        if cleaned not in self.sitemap_urls:
                            self.sitemap_urls.append(cleaned)
                    except Refused:
                        pass
        self.groups.append((agents, rules))

    def rules(self, bot):
        name = bot.lower()
        if not any(name in agents for agents, _ in self.groups):
            name = "*"
        return [
            rule for agents, rules in self.groups if name in agents for rule in rules
        ]

    def allows(self, path, bot=BOT):
        path = normalized(path)
        best = (-1, True)
        for key, pattern in self.rules(bot):
            if (
                key in ("allow", "disallow")
                and pattern.startswith("/")
                and matches(pattern, path)
            ):
                best = max(best, (len(pattern), key == "allow"))
        return best[1]

    def delay(self):
        return max(
            (
                float(s)
                for k, s in self.rules(BOT)
                if k == "crawl-delay" and re.fullmatch(r"\d+(?:\.\d+)?", s)
            ),
            default=0,
        )


class Site:
    """One exact host per run. Each hop passes the same checks."""

    def __init__(self, url, delay, max_duration=DEFAULT_BUDGET_SECONDS, *, allow_private=False):
        self.allow_private = bool(allow_private)
        self.seed = clean_url(url, allow_private=self.allow_private)
        parts = urlsplit(self.seed)
        if self.allow_private:
            self.host = _private_netloc(parts)
            self.root = f"{parts.scheme}://{self.host}"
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
            self.policy = Robots("", host=self.host, allow_private=self.allow_private)
        elif r.ok:
            try:
                body = r.body.decode("utf-8-sig")
                if r.mime == "text/html" or body.lstrip().startswith("<"):
                    raise Refused("unexpected robots HTML")
                self.policy = Robots(body, host=self.host, allow_private=self.allow_private)
                self.delay = max(self.delay, self.policy.delay())
                if self.delay > 30:
                    self.stopped = "crawl-delay exceeds budget"
            except (UnicodeError, Refused):
                r.error = "invalid robots response"

    def fetch(self, url, bootstrap=False, redirects=5, accept=None):
        seen = set()
        chain = []
        original_url = url
        try:
            for hop in range(redirects + 1):
                url = clean_url(url, self.host, allow_private=self.allow_private)
                if hop == 0:
                    original_url = url
                if not self.stopped and time.monotonic() > self.deadline:
                    self.stopped = "time budget"
                if self.stopped:
                    return Response(url, error=self.stopped, requested_url=original_url)
                if not bootstrap:
                    if self.policy is None:
                        raise Refused("robots unavailable")
                    if not self.policy.allows(url[len(self.root) :]):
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
                if r.status in (429, 503):
                    self.stopped = "server backoff"
                if r.status not in REDIRECTS:
                    r.requested_url = original_url
                    r.redirect_hops = len(chain)
                    r.redirect_chain = tuple(chain)
                    return r
                if hop == redirects:
                    raise Refused("redirect limit")
                next_url = resolve_link(url, r.location, self.host, allow_private=self.allow_private)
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
        return {
            **self.robots.summary(),
            "sitemap_directives": policy.sitemaps if policy else None,
            "sitemap_urls": list(policy.sitemap_urls) if policy else [],
            "allowed_at_seed": {
                bot: policy.allows(self.seed[len(self.root) :], bot) if policy else None
                for bot in (BOT, *AI_BOTS)
            },
            "content_signals": dict(policy.content_signals) if policy else {},
            "content_usage": dict(policy.content_usage) if policy else {},
            "note": (
                "Evaluated robots.txt rules under AEOSiteVerifier; "
                "network, WAF, and CDN rules are not tested."
            ),
        }


def schema_types(obj, inherited=False):
    if isinstance(obj, list):
        for part in obj:
            yield from schema_types(part, inherited)
    elif isinstance(obj, dict):
        context = obj.get("@context")
        if context is not None:
            contexts = context if isinstance(context, list) else [context]
            inherited = any(
                isinstance(c, str)
                and c.rstrip("/") in ("http://schema.org", "https://schema.org")
                for c in contexts
            )
        if inherited:
            types = obj.get("@type", [])
            for item in types if isinstance(types, list) else [types]:
                if isinstance(item, str) and re.fullmatch(
                    r"[A-Za-z][A-Za-z0-9]{0,79}", item
                ):
                    yield item
        yield from schema_types(obj.get("@graph"), inherited)


def invalid_constant(_):
    raise ValueError("invalid JSON constant")


class Page(HTMLParser):
    VOID = set(
        "area base br col embed hr img input link meta param source track wbr".split()
    )
    HIDDEN = {"style", "head", "script", "template", "noscript", "title"}

    def __init__(self, url, *, allow_private=False):
        super().__init__()
        self.base = url
        self.allow_private = bool(allow_private)
        self.links = []
        self.canonical = []
        self.alternate = []
        self.blocks = self.invalid = self.streams = self.words = 0
        self.types = set()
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
        self.hidden_prompt_hits = []
        self.body = False
        self.late_metadata = False
        self.noindex = False

    def handle_starttag(self, tag, attrs):
        raw_keys = {k for k, _ in attrs}
        a = {k: v or "" for k, v in attrs}
        if tag == "body":
            self.body = True
            if "head" in self.hidden:
                idx = len(self.hidden) - 1 - self.hidden[::-1].index("head")
                del self.hidden[idx:]
        if tag == "div" and "hidden" in a and a.get("id", "").startswith("S:"):
            self.streams += 1
        style = a.get("style", "")
        is_css_hidden = bool(
            re.search(
                r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|font-size\s*:\s*0(?:px|em|rem)?\s*(?:;|$))",
                style,
                re.I,
            )
        )
        is_dom_hidden_text = (
            self.body
            and tag not in self.VOID
            and tag not in ("script", "style", "template", "noscript", "svg")
            and ("hidden" in raw_keys or is_css_hidden)
        )
        if is_dom_hidden_text or (self.hidden_text_depth and tag not in self.VOID):
            self.hidden_text_depth.append(tag)
        if tag == "title" and not self.title:
            self.title_chunks = []
        if tag == "h1" and not self.hidden and "hidden" not in raw_keys:
            self.h1_count += 1
        if tag == "img" and not self.hidden and "hidden" not in raw_keys:
            if "alt" not in raw_keys:
                self.missing_alt += 1
                if len(self.missing_alt_srcs) < 20:
                    self.missing_alt_srcs.append(a.get("src", "")[:200])
        if tag not in self.VOID and (
            self.hidden or tag in self.HIDDEN or "hidden" in a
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
                self.noindex |= bool(
                    re.search(r"\b(noindex|none)\b", mcontent, re.I)
                )
            elif mname == "description" and mcontent and not self.description:
                self.description = " ".join(mcontent.split())
            elif mname == "viewport" and mcontent:
                self.has_viewport = True
        if tag in ("title", "meta", "link") and self.body:
            self.late_metadata = True
        href = a.get("href", "")
        if tag == "a" and href and len(self.links) < 1000:
            self.links.append(href)
        if tag not in ("link", "base") or not href:
            return
        try:
            target = resolve_link(self.base, href, allow_private=self.allow_private)
        except ValueError:
            return
        if tag == "base":
            self.base = target
            return
        rel = a.get("rel", "").lower().split()
        if "canonical" in rel:
            self.canonical.append(target.partition("?")[0])
        if "alternate" in rel:
            raw_lang = a.get("hreflang", "").strip()
            raw_type = a.get("type", "").strip()
            self.alternate.append(
                {
                    "href": target.partition("?")[0],
                    "hreflang": raw_lang if HREFLANG_RE.fullmatch(raw_lang) else "",
                    "type": raw_type if MEDIA_TYPE_RE.fullmatch(raw_type) else "",
                }
            )

    def handle_data(self, data):
        if self.title_chunks is not None:
            self.title_chunks.append(data)
        if self.script is not None:
            self.script.append(data)
        elif self.hidden_text_depth:
            m = SEARCHINJECT_RE.search(data)
            if m and len(self.hidden_prompt_hits) < 10:
                self.hidden_prompt_hits.append(m.group(0).strip()[:120])
        elif not self.hidden:
            self.words += len(data.split())

    def handle_endtag(self, tag):
        if tag == "title" and self.title_chunks is not None:
            self.title = " ".join("".join(self.title_chunks).split())
            self.title_chunks = None
        if tag == "script" and self.script is not None:
            try:
                obj = json.loads("".join(self.script), parse_constant=invalid_constant)
                if not isinstance(obj, (list, dict)):
                    raise ValueError()
                self.types.update(schema_types(obj))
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
            "alternate": self.alternate[:50],
            "hreflang_count": sum(bool(a["hreflang"]) for a in self.alternate),
            "noindex_meta": self.noindex,
            "json_ld_blocks": self.blocks,
            "invalid_json_ld": self.invalid + int(self.script is not None),
            "schema_types": sorted(self.types)[:50],
            "ssr": {
                "visible_word_estimate": self.words,
                "hidden_suspense": self.streams,
                "review": bool(self.streams or not self.words),
                "metadata_in_body": self.late_metadata,
            },
        }


def parse_rfc8288_links(base_url, header_values, *, allow_private=False):
    """Parse RFC 8288 HTTP Link headers into bounded discovery entries."""
    items = []
    for raw in header_values or ():
        for match in re.finditer(r"<([^>\r\n]+)>(?:\s*;\s*([^,\r\n]*))?", raw):
            if len(items) >= 50:
                return items
            raw_target = match.group(1).strip()
            params_text = match.group(2) or ""
            try:
                resolved = resolve_link(base_url, raw_target, allow_private=allow_private)
            except ValueError:
                continue
            params = {}
            for pm in re.finditer(r'([A-Za-z0-9_.-]+)\s*=\s*(?:"([^"]*)"|([^\s;]+))', params_text):
                key = pm.group(1).lower()
                val = (pm.group(2) if pm.group(2) is not None else pm.group(3)).strip()
                if key in ("rel", "type", "title", "hreflang"):
                    params[key] = val[:120]
            items.append(
                {
                    "url": resolved.partition("?")[0],
                    "rel": params.get("rel", ""),
                    "type": params.get("type", ""),
                }
            )
    return items


def read_page(response, *, allow_private=False):
    discovery_links = parse_rfc8288_links(
        response.url, response.link_headers, allow_private=allow_private
    )
    vary_tokens = [tok.strip().lower() for tok in (response.vary or "").split(",") if tok.strip()]
    x_robots = response.x_robots_tag or ""
    noindex_header = bool(re.search(r"\b(noindex|none)\b", x_robots, re.I))
    report = {
        **response.summary(),
        "url": response.url.partition("?")[0],
        "requested_url": (response.requested_url or response.url).partition("?")[0],
        "redirect_hops": response.redirect_hops,
        "redirect_chain": list(response.redirect_chain),
        "x_robots_tag": x_robots or None,
        "noindex_header": noindex_header,
        "content_signal_header": _parse_policy_kv(response.content_signal),
        "content_usage_header": _parse_policy_kv(response.content_usage),
        "link_header_present": response.link_header or bool(discovery_links),
        "discovery_links": discovery_links,
        "vary_accept": "accept" in vary_tokens or "*" in vary_tokens,
    }
    if not response.ok:
        return report, None
    if response.mime not in ("text/html", "application/xhtml+xml"):
        report["error"] = "expected HTML"
        return report, None
    page = Page(response.url, allow_private=allow_private)
    try:
        page.feed(response.body.decode("utf-8", "replace"))
        page.close()
    except (ValueError, AssertionError, RecursionError):
        report["error"] = "HTML parse failed"
        return report, None
    page_data = page.report()
    has_md_alt = any(
        (d.get("type", "").lower().startswith("text/markdown") or d.get("url", "").endswith((".md", "/llms.txt", "/llms-full.txt")))
        and any(tok in d.get("rel", "").lower().split() for tok in ("alternate", "describedby"))
        for d in discovery_links
    ) or any(
        a.get("type", "").lower().startswith("text/markdown")
        or a.get("url", "").endswith((".md", "/llms.txt", "/llms-full.txt"))
        for a in page_data.get("alternate", [])
    )
    return {**report, **page_data, "has_markdown_alternate": has_md_alt}, page


def _sitemap_same_host_urls(r, host, *, allow_private=False):
    if not r.ok:
        return []
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            return []
        tree = ET.fromstring(xml)
        if tree.tag.split("}")[-1] != "urlset":
            return []
        urls = []
        for node in tree.findall("{*}url"):
            loc = (node.findtext("{*}loc") or "").strip()
            if not loc:
                continue
            try:
                cleaned = clean_url(loc, host, allow_private=allow_private)
            except Refused:
                continue
            urls.append(cleaned.partition("?")[0])
            if len(urls) >= 500:
                break
        return urls
    except (ET.ParseError, ValueError, LookupError):
        return []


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
    linked_targets = {site.seed.partition("?")[0]}
    robots_skipped = set()
    pages = []
    broken_links = []
    status_by_url = {}
    hreflang_targets = []
    ignored = 0
    while queue and len(pages) < max_pages:
        current, depth, found_on = queue.popleft()
        response = site.fetch(current)
        info, page = read_page(response, allow_private=site.allow_private)
        pages.append({"depth": depth, **info})
        final_clean = response.url.partition("?")[0]
        req_clean = (response.requested_url or current).partition("?")[0]
        status_by_url[final_clean] = response.status
        status_by_url[req_clean] = response.status
        seen.add(response.url)
        linked_targets.add(final_clean)
        if 400 <= response.status < 600:
            broken_links.append(
                {
                    "url": final_clean,
                    "status": response.status,
                    "found_on": found_on,
                }
            )
        if page:
            for alt in page.alternate:
                if alt.get("hreflang") and alt.get("href"):
                    hreflang_targets.append((alt["href"], alt["hreflang"], final_clean))
        if not page or site.stopped:
            continue
        page_outbound = []
        for href in page.links:
            try:
                link = resolve_link(page.base, href, site.host, allow_private=site.allow_private)
            except ValueError:
                if depth < max_depth:
                    ignored += 1
                continue
            clean_target = link.partition("?")[0]
            page_outbound.append(clean_target)
            if depth >= max_depth:
                continue
            linked_targets.add(clean_target)
            if site.policy is not None and not site.policy.allows(link[len(site.root) :]):
                robots_skipped.add(clean_target)
                continue
            if len(queue) + len(pages) >= max_pages:
                continue
            if link not in seen:
                seen.add(link)
                queue.append((link, depth + 1, final_clean))
        pages[-1]["outbound_links"] = sorted(set(page_outbound))
    crawl_truncated = bool(queue) or bool(site.stopped)

    # Verify unique same-host hreflang targets for broken (4xx/5xx) responses
    broken_hreflang_links = []
    checked_hreflang = set()
    for target, lang, found_on in hreflang_targets:
        if len(checked_hreflang) >= 30 or site.stopped:
            break
        try:
            cleaned = clean_url(target, site.host, allow_private=site.allow_private)
        except Refused:
            continue
        t_clean = cleaned.partition("?")[0]
        if (t_clean, lang, found_on) in checked_hreflang:
            continue
        checked_hreflang.add((t_clean, lang, found_on))
        if t_clean in status_by_url:
            st = status_by_url[t_clean]
            err = ""
        else:
            if site.policy is not None and not site.policy.allows(cleaned[len(site.root) :]):
                robots_skipped.add(t_clean)
                continue
            r_hl = site.fetch(cleaned)
            st = r_hl.status
            err = r_hl.error
            status_by_url[t_clean] = st
        if (400 <= st < 600) or err:
            broken_hreflang_links.append(
                {
                    "url": t_clean,
                    "hreflang": lang,
                    "found_on": found_on,
                    "status": st or None,
                    "error": err or None,
                }
            )

    orphan_sitemap_urls = []
    broken_sitemap_urls = []
    sitemap_robots_disallowed = []
    if (check_orphans or check_sitemap_urls) and not site.stopped:
        sitemap_url = (
            site.policy.sitemap_urls[0]
            if site.policy and site.policy.sitemap_urls
            else site.root + "/sitemap.xml"
        )
        sm_urls = _sitemap_same_host_urls(
            site.fetch(sitemap_url), site.host, allow_private=site.allow_private
        )
        unique_sm = sorted(set(sm_urls))
        if check_orphans:
            orphan_sitemap_urls = [u for u in unique_sm if u not in linked_targets][:200]
        probed = 0
        for sm_u in unique_sm:
            if site.policy is not None and not site.policy.allows(sm_u[len(site.root) :]):
                sitemap_robots_disallowed.append(sm_u)
                robots_skipped.add(sm_u)
                continue
            if sm_u in status_by_url:
                st = status_by_url[sm_u]
                if 400 <= st < 600:
                    broken_sitemap_urls.append({"url": sm_u, "status": st})
                continue
            if not check_sitemap_urls or probed >= 50 or site.stopped:
                continue
            probed += 1
            r_sm = site.fetch(sm_u)
            status_by_url[sm_u] = r_sm.status
            if (400 <= r_sm.status < 600) or r_sm.error:
                broken_sitemap_urls.append(
                    {"url": sm_u, "status": r_sm.status or None, "error": r_sm.error or None}
                )

    not_audited = sorted(robots_skipped)[:200]
    report = {
        "host": site.host,
        "robots": site.robot_report(),
        "pages": pages,
        "robots_skipped": not_audited,
        "not_audited_robots_disallowed": not_audited,
        "audit_complete": (not crawl_truncated) and (not not_audited),
        "broken_links": broken_links,
        "broken_sitemap_urls": broken_sitemap_urls,
        "sitemap_robots_disallowed": sorted(set(sitemap_robots_disallowed))[:200],
        "broken_hreflang_links": broken_hreflang_links,
        "orphan_sitemap_urls": orphan_sitemap_urls,
        "crawl_truncated": crawl_truncated,
        "http_requests": site.requests,
        "ignored_links": ignored,
        "ssr_review_count": sum(p.get("ssr", {}).get("review", False) for p in pages),
    }
    report["findings"] = _crawl_findings(report)
    return report


def valid_date(value):
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            date.fromisoformat(value)
        elif re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)", value
        ):
            datetime.fromisoformat(value)
        else:
            return False
        return True
    except ValueError:
        return False


def sitemap(r):
    report = r.summary()
    if not r.ok:
        return report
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
        dates = [(n.findtext("{*}lastmod") or "").strip() for n in nodes]
        valid_dates = [d for d in dates if valid_date(d)]
        uniform_lastmod = False
        if len(valid_dates) >= 5:
            top_count = max(valid_dates.count(d) for d in set(valid_dates))
            uniform_lastmod = (top_count / len(valid_dates)) > 0.8
        report.update(
            kind=kind,
            entries=len(nodes),
            locations=sum(bool((n.findtext("{*}loc") or "").strip()) for n in nodes),
            lastmod=sum(map(bool, dates)),
            valid_lastmod=len(valid_dates),
            uniform_lastmod_suspected=uniform_lastmod,
        )
        if not nodes or report["locations"] != len(nodes):
            report["error"] = "missing sitemap entries or locations"
    except (ET.ParseError, ValueError, LookupError):
        report["error"] = "invalid or unsupported sitemap"
    return report


def text_file(r):
    report = r.summary()
    if r.ok:
        try:
            content = r.body.decode("utf-8-sig").strip()
            if not content or content.startswith("<") or r.mime == "text/html":
                raise ValueError()
            report.update(bytes=len(r.body), heading=content.startswith("# "))
        except ValueError:
            report["error"] = "empty or unexpected text response"
    return report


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
        if os.path.dirname(exe_real) == cwd_real:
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
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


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
        if page.get("error") or page.get("status") != 200:
            findings.append(
                {
                    "code": "page_fetch_failed",
                    "severity": "high",
                    "message": f"{page.get('url')} returned status={page.get('status')} error={page.get('error')}.",
                    "fix": "Confirm the exact canonical HTTPS host and ensure the page serves HTTP 200.",
                }
            )
            continue
        final_url = page.get("url") or ""
        if final_url and final_url in seen_final_urls:
            # Already audited this final canonical destination (e.g. reached again via redirect alias)
            continue
        if final_url:
            seen_final_urls.add(final_url)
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
        canonicals = page.get("canonical") or []
        if canonicals and final_url:
            if _norm_canonical_url(canonicals[0]) != _norm_canonical_url(final_url):
                findings.append(
                    {
                        "code": "canonical_mismatch",
                        "severity": "medium",
                        "url": final_url,
                        "canonical": canonicals[0],
                        "message": f"{final_url} declares canonical {canonicals[0]} instead of self.",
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
        if sm.get("uniform_lastmod_suspected"):
            findings.append(
                {
                    "code": "sitemap_uniform_lastmod_bug",
                    "severity": "low",
                    "message": "Over 80% of sitemap <lastmod> values share the exact same timestamp (possible build-time date overwrite bug).",
                    "fix": "Emit per-page substantive edit dates instead of a global deploy/build timestamp.",
                }
            )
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
    files = {
        name: text_file(site.fetch(site.root + "/" + name))
        for name in ("llms.txt", "llms-full.txt")
    }
    sitemap_url = (
        site.policy.sitemap_urls[0]
        if site.policy and site.policy.sitemap_urls
        else site.root + "/sitemap.xml"
    )
    xml = sitemap(site.fetch(sitemap_url))
    xml["url"] = sitemap_url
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
    if site.allow_private and dns_fixtures is None:
        dns = {}
    else:
        try:
            dns = dns_report(site.host, dns_fixtures, deadline=site.deadline)
        except TypeError:
            dns = dns_report(site.host, dns_fixtures)
    report = {
        "host": site.host,
        "page": page,
        "robots": site.robot_report(),
        "sitemap": xml,
        **files,
        "markdown_negotiation": markdown_negotiation,
        "agent_readiness": agent_readiness,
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
        "description": "Probe /index.md, /.well-known/agent-skills/index.json, /.well-known/api-catalog, /.well-known/mcp.json, and agent URL-guessing paths",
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
            ("url", "delay", "max_duration", "indexnow_key", "html_limited_bots", "check_markdown", "check_agent_ready"),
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
        if (
            isinstance(allowed_hosts, str)
            or urlsplit(clean_url(arguments.get("url"))).hostname not in allowed_hosts
        ):
            raise Refused("unapproved host")
        result = (crawl if name == "crawl" else verify_setup)(**arguments)
    except (Refused, TypeError, UnicodeError) as exc:
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": str(exc)
                    if isinstance(exc, Refused)
                    else "invalid arguments",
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
                help="probe /index.md, /.well-known/* agent discovery endpoints, and common agent-guessed URLs",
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
    except (Refused, UnicodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    primary = report["pages"][0] if command == "crawl" else report["page"]
    ok = primary["status"] == 200 and not primary["error"]
    if strict and any(f.get("severity") != "info" for f in (report.get("findings") or [])):
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
