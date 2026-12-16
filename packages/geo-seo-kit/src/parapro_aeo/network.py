"""Bounded HTTP GETs, with a fresh public address check for each hop."""

import gzip
import hashlib
import http.client
import io
import ipaddress
import re
import socket
import threading
import time
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urldefrag, urljoin, urlsplit, urlunsplit

from . import __version__
from .common import MAX_BYTES, require, restricted

MAX_REDIRECTS = 8
DEFAULT_TIMEOUT = 15.0
BODY_CHUNK_BYTES = 65536
OFFLINE_HINT = (
    " Save the page (e.g. `curl -o page.html URL`) and run "
    "`aeo-kit lint --html-file page.html --url <intended public URL>`."
)
Report = dict[str, Any]


def hostname(value):
    require(isinstance(value, str), "Expected hostname string")
    labels = value.split(".")
    require(
        len(labels) > 1
        and bool(
            re.fullmatch(r"(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59}[a-z0-9])", labels[-1])
        )
        and len(value) <= 253
        and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in labels
        ),
        f"expected a public hostname ({value!r} is not a public host on a standard port).{OFFLINE_HINT}",
    )
    return value


def parse_url(value):
    require(
        type(value) is str
        and not re.search(r'[\s\x00-\x1f\x7f\\<>"]|%(?![\da-fA-F]{2})', value),
        "invalid URL characters",
    )
    url = urlsplit(value)
    require(
        url.scheme in ("https", "http")
        and url.hostname
        and "@" not in url.netloc
        and not url.netloc.endswith(":")
        and url.port != 0,
        "expected HTTP(S) URL without credentials",
    )
    hostname(url.hostname)
    return url


def normalized(url: str) -> str:
    """Preserve query, path case and non-root trailing slashes."""
    parse_url(url)
    u = urlsplit(urldefrag(url)[0])
    if u.scheme not in ("http", "https") or not u.hostname or u.username is not None:
        raise ValueError("Expected an HTTP(S) URL without credentials")
    if re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("Invalid URL characters")
    host = u.hostname.encode("idna").decode()
    if ":" in host:
        host = f"[{host}]"
    if u.port is not None and u.port != (443 if u.scheme == "https" else 80):
        host += f":{u.port}"
    return urlunsplit(
        (
            u.scheme,
            host,
            quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~"),
            quote(u.query, safe="/?:@!$&'()*+,;=%-._~"),
            "",
        )
    )


def resolve(base: str, value: str) -> str:
    if not value.strip():
        return ""
    try:
        return normalized(urljoin(base, value.strip()))
    except (ValueError, UnicodeError):
        return ""


def public_address(address):
    ip = ipaddress.ip_address(address)
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_unspecified
        and not getattr(ip, "ipv4_mapped", None)
        and not getattr(ip, "sixtofour", None)
        and not getattr(ip, "teredo", None)
    )


def remaining_time(deadline):
    if deadline is None:
        return None
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("HTTP request deadline exceeded")
    return left


def connection(url, timeout, *, deadline=None, sockets=None):
    parsed = parse_url(url)
    secure = parsed.scheme == "https"
    port = 443 if secure else 80
    require(
        parsed.port in (None, port),
        f"Nonstandard HTTP port ({parsed.port} on {parsed.hostname} is not a standard port {port}).{OFFLINE_HINT}",
    )
    host = parsed.hostname
    require(
        not host.endswith(
            (
                ".localhost",
                ".local",
                ".internal",
                ".invalid",
                ".test",
                ".example",
                ".onion",
                ".arpa",
            )
        ),
        "Reserved hostname",
    )
    left = remaining_time(deadline)
    effective = min(timeout, left) if left is not None else timeout
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    require(
        addresses and all(public_address(a[4][0]) for a in addresses),
        "Expected only public addresses",
    )

    # Use the checked sockaddr directly while retaining the original Host and TLS name.
    def connect_checked(*args):
        for family, kind, proto, _, addr in addresses:
            step_left = remaining_time(deadline)
            step_timeout = (
                min(timeout, step_left) if step_left is not None else timeout
            )
            sock = socket.socket(family, kind, proto)
            if sockets is not None:
                sockets.append(sock)
            try:
                sock.settimeout(step_timeout)
                sock.connect(addr)
                return sock
            except OSError:
                sock.close()
        raise OSError("Cannot connect to public source")

    cls = http.client.HTTPSConnection if secure else http.client.HTTPConnection
    conn = cls(host, port, timeout=effective)
    require(hasattr(conn, "_create_connection"), "Unsupported HTTP transport")
    conn._create_connection = connect_checked  # type: ignore[attr-defined]
    return conn


@contextmanager
def get(url, timeout=DEFAULT_TIMEOUT, *, deadline=None, extra_headers=None):
    url = normalized(url)
    parsed = urlsplit(url)
    if deadline is None:
        deadline = time.monotonic() + timeout
    left = remaining_time(deadline)
    active_sockets: list[socket.socket] = []
    expired = threading.Event()

    def abort_active():
        expired.set()
        for sock in list(active_sockets):
            try:
                sock.close()
            except OSError:
                pass

    timer = threading.Timer(left, abort_active)
    timer.daemon = True
    timer.start()
    conn = None
    try:
        conn = connection(url, min(timeout, left), deadline=deadline, sockets=active_sockets)
        path = parsed.path + ("?" + parsed.query if parsed.query else "")
        remaining_time(deadline)
        req_headers = {
            "User-Agent": f"parapro-aeo-kit/{__version__}",
            "Accept-Encoding": "identity",
        }
        if extra_headers is not None:
            for k, v in extra_headers.items():
                k_str = str(k).strip()
                v_str = str(v).strip()
                require(
                    bool(k_str)
                    and "\r" not in k_str
                    and "\n" not in k_str
                    and "\r" not in v_str
                    and "\n" not in v_str,
                    f"Invalid HTTP header: {k!r}",
                )
                req_headers[k_str] = v_str
        conn.request("GET", path, headers=req_headers)
        remaining_time(deadline)
        with conn.getresponse() as response:
            remaining_time(deadline)
            yield response
    except OSError as exc:
        if expired.is_set():
            raise TimeoutError("HTTP request deadline exceeded") from exc
        raise
    finally:
        timer.cancel()
        if conn is not None:
            conn.close()
        for sock in list(active_sockets):
            try:
                sock.close()
            except OSError:
                pass


def bounded_body(response, limit, *, deadline=None):
    lengths = response.headers.get_all("Content-Length") or []
    expected = None
    for value in lengths:
        text = value.strip()
        require(text.isdigit(), "Invalid Content-Length")
        parsed = int(text)
        require(parsed <= limit, "Oversized or incomplete response")
        require(expected is None or expected == parsed, "Conflicting Content-Length")
        expected = parsed
    chunks = []
    total = 0
    while total <= limit:
        remaining_time(deadline)
        to_read = min(BODY_CHUNK_BYTES, limit + 1 - total)
        chunk = response.read(to_read)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    remaining_time(deadline)
    raw = b"".join(chunks)
    require(
        len(raw) <= limit and (expected is None or expected == len(raw)),
        "Oversized or incomplete response",
    )
    return raw


@dataclass
class Response:
    url: str
    body: str = ""
    hops: list[Report] = field(default_factory=list)
    error: str = ""
    sha256: str = ""

    @property
    def status(self) -> int | None:
        return (
            self.hops[-1]["status"]
            if self.hops and self.hops[-1]["url"] == self.url
            else None
        )

    def evidence(self) -> Report:
        return dict(
            final_url=self.url,
            status=self.status,
            responses=self.hops,
            error=self.error or None,
            sha256=self.sha256 or None,
        )


def fetch(
    url: str,
    terms=(),
    *,
    timeout: float = DEFAULT_TIMEOUT,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    result = Response(url)
    visited: set[str] = set()
    deadline = time.monotonic() + timeout
    try:
        for _ in range(MAX_REDIRECTS + 1):
            remaining_time(deadline)
            url = normalized(result.url)
            result.url = url
            if terms and restricted(url, terms):
                raise ValueError("Restricted URL")
            if url in visited:
                raise ValueError("Redirect cycle")
            visited.add(url)
            get_kwargs: dict[str, Any] = dict(timeout=timeout, deadline=deadline)
            if extra_headers is not None:
                get_kwargs["extra_headers"] = extra_headers
            with get(url, **get_kwargs) as response:
                headers = response.headers
                status = response.getcode()
                location = headers.get("Location")
                result.hops.append(
                    dict(
                        url=url,
                        status=status,
                        location=location,
                        content_type=headers.get("Content-Type"),
                        x_robots_tag=headers.get_all("X-Robots-Tag", []),
                        link=headers.get_all("Link", []),
                        vary=headers.get_all("Vary", []),
                        x_markdown_tokens=headers.get("x-markdown-tokens"),
                        content_signal=headers.get("Content-Signal"),
                        content_usage=headers.get("Content-Usage"),
                        cache_control=headers.get("Cache-Control"),
                    )
                )
                if status in (301, 302, 303, 307, 308) and location:
                    target = resolve(url, location)
                    if not target:
                        raise ValueError("Invalid redirect target")
                    if url.startswith("https:") and not target.startswith("https:"):
                        raise ValueError("Insecure redirect")
                    result.url = target
                    continue
                if status != 200:
                    return result
                raw = bounded_body(response, MAX_BYTES, deadline=deadline)
                encoding = headers.get("Content-Encoding", "identity").strip().lower()
                if encoding == "gzip":
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                        raw = stream.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise ValueError("Expanded response exceeds size limit")
                elif encoding != "identity":
                    raise ValueError("Unsupported content encoding")
                result.sha256 = hashlib.sha256(raw).hexdigest()
                charset = headers.get_content_charset() or "utf-8-sig"
                result.body = raw.decode(charset, errors="replace").removeprefix(
                    "\ufeff"
                )
                return result
        raise ValueError("Too many redirects")
    except (
        OSError,
        zlib.error,
        http.client.HTTPException,
        ValueError,
        LookupError,
        EOFError,
        OverflowError,
    ) as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        return result
