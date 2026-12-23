"""Bounded HTTP GETs and guarded HTTPS JSON POSTs, with fresh public address checks."""

import codecs
import gzip
import hashlib
import http.client
import io
import ipaddress
import json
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
# Decode only these charsets; any other server-named codec (e.g. punycode, whose decoder is
# super-linear) is refused before decoding (#25 item 7). Every listed decoder is linear: each
# decoded 8 MiB of hostile bytes in well under a second when the list was chosen.
ALLOWED_CHARSETS = frozenset(
    codecs.lookup(name).name
    for name in (
        "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "ascii",
        "iso-8859-1", "iso-8859-2", "iso-8859-5", "iso-8859-7", "iso-8859-9", "iso-8859-15",
        "windows-1250", "windows-1251", "windows-1252", "windows-1253", "windows-1254",
        "windows-1255", "windows-1256", "windows-1257", "windows-1258", "koi8-r", "koi8-u",
        "shift_jis", "euc-jp", "iso-2022-jp", "gb18030", "gbk", "gb2312", "big5", "euc-kr",
    )
)
# Ranges denied whatever the running Python's ipaddress flags say: platform services such as
# the Azure WireServer, and transition ranges. Mirrors geo-seo-mcp's DENIED table (#25 item 8).
DENIED_NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        (
            "0.0.0.0/8",
            "100.64.0.0/10",
            "169.254.0.0/16",
            "168.63.129.16/32",
            "192.0.0.0/24",
            "192.88.99.0/24",
            "198.18.0.0/15",
            "224.0.0.0/4",
            "240.0.0.0/4",
            "2001::/23",
            "2001:db8::/32",
            "2002::/16",
            "3fff::/20",
        ),
    )
)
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
        and not any(ip in block for block in DENIED_NETWORKS)
    )


def remaining_time(deadline):
    if deadline is None:
        return None
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("HTTP request deadline exceeded")
    return left


class _DeadlineReader(io.RawIOBase):
    """Raw response reader that bounds every socket read by the shared deadline.

    Closing the socket from a watchdog does not wake a read blocked inside a makefile()
    reader, and a peer that drips one byte per read never trips a fixed per-read timeout.
    Setting the socket timeout to the time left before each read bounds header and body
    reads on both plain and TLS sockets (#25 item 6).
    """

    def __init__(self, sock, deadline):
        super().__init__()
        self._sock = sock
        self._deadline = deadline
        self._raw = sock.makefile("rb", buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer):
        self._sock.settimeout(remaining_time(self._deadline))
        return self._raw.readinto(buffer)

    def close(self):
        if not self.closed:
            self._raw.close()
        super().close()


class _DeadlineSocketView:
    """The only socket surface http.client.HTTPResponse uses: makefile("rb")."""

    def __init__(self, sock, deadline):
        self._sock = sock
        self._deadline = deadline

    def makefile(self, mode="r", *args, **kwargs):
        require(mode == "rb", "Unsupported response stream mode")
        return io.BufferedReader(_DeadlineReader(self._sock, self._deadline))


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
    if deadline is not None:

        def bounded_response(sock, *args, **kwargs):
            return http.client.HTTPResponse(_DeadlineSocketView(sock, deadline), *args, **kwargs)

        conn.response_class = bounded_response  # type: ignore[assignment]
    return conn


def _merge_headers(base_headers, extra_headers):
    req_headers = dict(base_headers)
    if extra_headers is None:
        return req_headers
    forbidden = (chr(13), chr(10))
    for k, v in extra_headers.items():
        k_str = str(k).strip()
        v_str = str(v).strip()
        require(
            bool(k_str)
            and not any(ch in k_str or ch in v_str for ch in forbidden),
            f"Invalid HTTP header: {k!r}",
        )
        req_headers[k_str] = v_str
    return req_headers


@contextmanager
def _send_request(
    method,
    url,
    *,
    timeout=DEFAULT_TIMEOUT,
    deadline=None,
    extra_headers=None,
    body=None,
    base_headers=None,
):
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
        req_headers = _merge_headers(
            base_headers
            or {
                "User-Agent": f"parapro-aeo-kit/{__version__}",
                "Accept-Encoding": "identity",
            },
            extra_headers,
        )
        if body is None:
            conn.request(method, path, headers=req_headers)
        else:
            conn.request(method, path, body=body, headers=req_headers)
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


@contextmanager
def get(url, timeout=DEFAULT_TIMEOUT, *, deadline=None, extra_headers=None):
    with _send_request(
        "GET",
        url,
        timeout=timeout,
        deadline=deadline,
        extra_headers=extra_headers,
    ) as response:
        yield response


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
        origin_host = urlsplit(normalized(url)).hostname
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
                # Caller headers (cookies, tokens) belong to the requested host. After a
                # redirect to another host, forward only content-negotiation headers (#25 item 9).
                get_kwargs["extra_headers"] = (
                    extra_headers
                    if urlsplit(url).hostname == origin_host
                    else {
                        k: v
                        for k, v in extra_headers.items()
                        if str(k).strip().lower().startswith("accept")
                    }
                )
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
                if codecs.lookup(charset).name not in ALLOWED_CHARSETS:
                    raise ValueError(f"Unsupported response charset: {charset}")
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


@dataclass(frozen=True)
class JsonPostResult:
    status: int
    headers: dict[str, str]
    body: str
    url: str


def _decode_json_body(raw, headers, max_bytes):
    encoding = headers.get("Content-Encoding", "identity").strip().lower()
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(max_bytes + 1)
        require(len(raw) <= max_bytes, "Expanded response exceeds size limit")
    elif encoding != "identity":
        raise ValueError("Unsupported content encoding")
    try:
        return raw.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError as exc:
        raise ValueError("Response body is not valid UTF-8") from exc


def post_json(
    url,
    payload,
    *,
    timeout=DEFAULT_TIMEOUT,
    deadline=None,
    extra_headers=None,
    max_bytes=MAX_BYTES,
    allowed_hosts=None,
):
    """Send a bounded HTTPS JSON POST with public-IP pinning and zero redirects."""
    url = normalized(url)
    parsed = urlsplit(url)
    require(parsed.scheme == "https", "HTTPS is required for JSON POST requests")
    host = (parsed.hostname or "").lower()
    if allowed_hosts is not None:
        allowed = frozenset(str(item).strip().lower() for item in allowed_hosts)
        require(host in allowed, f"Host not allowed for JSON POST: {host}")
    body_bytes = json.dumps(payload, allow_nan=False).encode("utf-8")
    if deadline is None:
        deadline = time.monotonic() + timeout
    base_headers = {
        "User-Agent": f"parapro-aeo-kit/{__version__}",
        "Accept": "application/json",
        "Accept-Encoding": "gzip, identity",
        "Content-Type": "application/json",
        "Content-Length": str(len(body_bytes)),
        "Connection": "close",
    }
    with _send_request(
        "POST",
        url,
        timeout=timeout,
        deadline=deadline,
        extra_headers=extra_headers,
        body=body_bytes,
        base_headers=base_headers,
    ) as response:
        status = response.status
        require(
            status not in (301, 302, 303, 307, 308),
            f"Redirect refused for JSON POST (HTTP {status})",
        )
        raw = bounded_body(response, max_bytes, deadline=deadline)
        text = _decode_json_body(raw, response.headers, max_bytes)
        resp_headers = {k.lower(): v for k, v in response.headers.items()}
        return JsonPostResult(status=status, headers=resp_headers, body=text, url=url)
