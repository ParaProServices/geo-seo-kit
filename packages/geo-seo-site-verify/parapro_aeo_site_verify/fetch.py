"""Site verification fetch."""

import http.client
import ipaddress
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

from . import DEFAULT_BUDGET_SECONDS, TIMEOUT


class Refused(ValueError):
    """Fixed messages only. Avoid echoing user input and server data."""


def domain(facade, value):
    if not isinstance(value, str) or len(value) > 253 or not facade.DOMAIN.fullmatch(value):
        raise facade.Refused("expected a fully qualified ASCII DNS name")
    name = value.lower()
    if name.endswith(facade.LOCAL_SUFFIXES):
        raise facade.Refused("local or special-use domain")
    return name


def _private_netloc(facade, parts):
    host = parts.hostname
    if not host:
        raise facade.Refused("invalid host")
    try:
        ip = ipaddress.ip_address(host)
        host_repr = f"[{ip}]" if ip.version == 6 else str(ip)
    except ValueError:
        name = host.lower()
        if not re.fullmatch(rf"(?:localhost|(?:{facade.LABEL}\.)*{facade.LABEL})", name):
            raise facade.Refused("invalid host")
        host_repr = name
    try:
        port = parts.port
    except ValueError:
        raise facade.Refused("invalid port") from None
    default_port = 443 if parts.scheme == "https" else 80
    if port is not None and not (1 <= port <= 65535):
        raise facade.Refused("invalid port")
    if port is None or port == default_port:
        return host_repr
    return f"{host_repr}:{port}"


def _url_path_query(url):
    parts = urlsplit(url)
    path = parts.path or "/"
    return path + ("?" + parts.query if parts.query else "")


def clean_url(facade, value, host=None, *, allow_private=False, expected_scheme=None):
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or re.search(r"[\s\\\x00-\x1f\x7f]", value)
    ):
        raise facade.Refused("invalid URL")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise facade.Refused("invalid HTTPS host") from None
    if allow_private:
        if (
            parts.scheme not in ("http", "https")
            or parts.username
            or parts.password
            or "@" in parts.netloc
        ):
            raise facade.Refused("only HTTP/HTTPS without credentials")
        if expected_scheme is not None and parts.scheme != expected_scheme:
            raise facade.Refused("scheme mismatch")
        netloc = facade._private_netloc(parts)
        if host is not None and netloc != host:
            raise facade.Refused("off host")
        origin = f"{parts.scheme}://{netloc}"
    else:
        try:
            name = facade.domain(parts.hostname)
        except ValueError:
            raise facade.Refused("invalid HTTPS host") from None
        if parts.scheme != "https" or parts.netloc.lower() not in (name, name + ":443"):
            raise facade.Refused("only HTTPS on port 443 without credentials")
        if host is not None and name != host:
            raise facade.Refused("off host")
        origin = "https://" + name
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if any(part in (".", "..") for part in facade.normalized(path).split("/")):
        raise facade.Refused("ambiguous dot segment")
    query = quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
    url = origin + path + ("?" + query if query else "")
    if len(url) > 2048 or re.search(r"%(?![0-9A-Fa-f]{2})", url):
        raise facade.Refused("invalid URL encoding")
    return url


def resolve_link(facade, base, href, host=None, *, allow_private=False, expected_scheme=None):
    if not isinstance(href, str):
        raise facade.Refused("invalid link")
    href = href.strip(" \t")
    if not href or re.search(r"[\x00-\x1f\\\x7f]", href):
        raise facade.Refused("invalid link")
    joined = urljoin(base, href)
    try:
        return facade.clean_url(
            joined,
            host,
            allow_private=allow_private,
            expected_scheme=expected_scheme,
        )
    except (ValueError, UnicodeError):
        if host is not None and not allow_private:
            try:
                parts = urlsplit(joined)
                other = facade.domain(parts.hostname)
            except ValueError:
                other = None
            if other and other != host and parts.scheme == "https":
                raise facade.Refused(
                    f"invalid off-host redirect to {other}; rerun with that exact hostname"
                ) from None
        raise facade.Refused("invalid or off-host link") from None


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


def endpoints(facade, host):
    """Validate the entire answer set before exposing any address to connect()."""
    answers = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)
    if not answers:
        raise facade.Refused("no addresses")
    verified = {}
    for family, _, _, _, addr in answers:
        try:
            ip = ipaddress.ip_address(addr[0])
        except ValueError:
            raise facade.Refused("invalid address") from None
        expected = socket.AF_INET if ip.version == 4 else socket.AF_INET6
        if family != expected or not facade.public_ip(str(ip)):
            raise facade.Refused("non-public address")
        verified[family, str(ip)] = None
    # Keep resolver order within each family and try duplicate records only once.
    return sorted(verified, key=lambda item: item[0] != socket.AF_INET)


def endpoint(facade, host):
    """Return the preferred validated address for single-endpoint callers."""
    return facade.endpoints(host)[0]


def _remaining_timeout(deadline, cap=TIMEOUT):
    if deadline is None:
        return cap
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise TimeoutError("time budget")
    return min(cap, rem)


class _DeadlineSocket(socket.socket):
    def __init__(self, *args, deadline=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline = deadline

    def recv(self, bufsize, flags=0):
        self.settimeout(self.facade._remaining_timeout(self._deadline))
        return super().recv(bufsize, flags)

    def recv_into(self, buffer, nbytes=0, flags=0):
        self.settimeout(self.facade._remaining_timeout(self._deadline))
        return super().recv_into(buffer, nbytes, flags)


class _DeadlineSSLSocket(ssl.SSLSocket):
    _deadline = None

    def recv(self, buflen=1024, flags=0):
        self.settimeout(self.facade._remaining_timeout(self._deadline))
        return super().recv(buflen, flags)

    def recv_into(self, buffer, nbytes=None, flags=0):
        self.settimeout(self.facade._remaining_timeout(self._deadline))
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
                if socket.socket is self.facade._ORIG_SOCKET:
                    sock = self.facade._DeadlineSocket(family, socktype, proto, deadline=self._deadline)
                else:
                    sock = socket.socket(family, socktype, proto)
                sock.settimeout(self.facade._remaining_timeout(self._deadline))
                sock.connect(sockaddr)
                sock.settimeout(self.facade._remaining_timeout(self._deadline))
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
            ctx.sslsocket_class = self.facade._DeadlineSSLSocket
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
                if socket.socket is self.facade._ORIG_SOCKET:
                    raw = self.facade._DeadlineSocket(family, socktype, proto, deadline=self._deadline)
                else:
                    raw = socket.socket(family, socktype, proto)
                raw.settimeout(self.facade._remaining_timeout(self._deadline))
                raw.connect(sockaddr)
                raw.settimeout(self.facade._remaining_timeout(self._deadline))
                wrapped = self._context.wrap_socket(raw, server_hostname=self.host)
                if isinstance(wrapped, self.facade._DeadlineSSLSocket):
                    wrapped._deadline = self._deadline
                wrapped.settimeout(self.facade._remaining_timeout(self._deadline))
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
        return self.facade._remaining_timeout(self._deadline)

    def connect(self):
        if self._deadline is None:
            self._deadline = time.monotonic() + (TIMEOUT if self.timeout is None else self.timeout)
        self._remaining()
        addresses = self.facade.endpoints(self.host)
        sock_cls = self.facade._DeadlineSocket if socket.socket is self.facade._ORIG_SOCKET else socket.socket
        sock_kwargs = {"deadline": self._deadline} if sock_cls is self.facade._DeadlineSocket else {}
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if isinstance(ctx, ssl.SSLContext):
            ctx.sslsocket_class = self.facade._DeadlineSSLSocket
        for index, (family, ip) in enumerate(addresses):
            # TCP and the TLS handshake share one slice. A server that accepts TCP
            # but stalls on TLS must leave time for the remaining pinned IPs.
            attempts_left = len(addresses) - index
            attempt_deadline = time.monotonic() + self._remaining() / attempts_left
            try:
                with sock_cls(family, socket.SOCK_STREAM, **sock_kwargs) as raw:
                    raw.settimeout(self.facade._remaining_timeout(attempt_deadline))
                    raw.connect((ip, 443))
                    raw.settimeout(self.facade._remaining_timeout(attempt_deadline))
                    wrapped = ctx.wrap_socket(raw, server_hostname=self.host)
            except ssl.SSLError:
                # Never mask a certificate or protocol failure with a retry.
                raise
            except OSError:
                if attempts_left == 1:
                    raise
                continue
            try:
                if isinstance(wrapped, self.facade._DeadlineSSLSocket):
                    wrapped._deadline = self._deadline
                wrapped.settimeout(self._remaining())
            except OSError:
                wrapped.close()
                raise
            self.sock = wrapped
            return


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


def _read_bounded_body(facade, r, conn, req_deadline, enc):
    """Read HTTP response body with strict MAX_BYTES cap for identity, gzip, and deflate streams."""
    if enc not in ("", "identity", "gzip", "x-gzip", "deflate"):
        return b"", "unsupported content encoding"
    if r.length is not None and r.length > facade.MAX_BYTES:
        return b"", "body too large"

    if enc in ("", "identity"):
        data = bytearray()
        while True:
            sock = getattr(conn, "sock", None)
            if sock is not None and hasattr(sock, "settimeout"):
                try:
                    sock.settimeout(facade._remaining_timeout(req_deadline))
                except OSError:
                    pass
            chunk = r.read1(min(65536, facade.MAX_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if req_deadline is not None and time.monotonic() > req_deadline:
                raise TimeoutError("time budget")
            if len(data) > facade.MAX_BYTES:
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
                    sock.settimeout(facade._remaining_timeout(req_deadline))
                except OSError:
                    pass
            chunk = r.read1(min(65536, facade.MAX_BYTES + 1 - compressed_read))
            if not chunk:
                break
            compressed_read += len(chunk)
            if req_deadline is not None and time.monotonic() > req_deadline:
                raise TimeoutError("time budget")
            if compressed_read > facade.MAX_BYTES:
                return b"", "body too large"
            if not is_gzip:
                remaining = facade.MAX_BYTES + 1 - len(out)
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
                if len(out) > facade.MAX_BYTES or decomp.unconsumed_tail:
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
                remaining = facade.MAX_BYTES + 1 - len(out)
                step = chunk_len - pos if gzip_members_done == 0 else min(1024, chunk_len - pos)
                piece = decomp.decompress(mv[pos : pos + step], remaining)
                out.extend(piece)
                if len(out) > facade.MAX_BYTES or decomp.unconsumed_tail:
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
        tail = decomp.flush(min(65536, max(1, facade.MAX_BYTES + 1 - len(out))))
        out.extend(tail)
        if len(out) > facade.MAX_BYTES:
            return b"", "body too large"
        if not decomp.eof:
            if is_gzip and gzip_members_done > 0 and gzip_member_first_byte != 0x1F:
                return b"", "invalid compressed body"
            return b"", "truncated body"
        return bytes(out), ""
    except zlib.error:
        return b"", "invalid compressed body"


def get_once(facade, url, deadline=None, accept=None, *, allow_private=False, user_agent=None):
    url = facade.clean_url(url, allow_private=allow_private)
    parts = urlsplit(url)
    now = time.monotonic()
    bound = deadline if deadline is not None else facade._CALL_DEADLINE.get()
    req_deadline = now + facade.TIMEOUT if bound is None else min(bound, now + facade.TIMEOUT)
    if req_deadline <= now:
        raise TimeoutError("time budget")
    timeout = facade._remaining_timeout(req_deadline)
    if allow_private:
        if parts.scheme == "http":
            conn = facade._DeadlineHTTPConnection(
                parts.hostname, parts.port or 80, timeout=timeout, deadline=req_deadline
            )
        else:
            conn = facade._DeadlineHTTPSConnection(
                parts.hostname, parts.port or 443, timeout=timeout, deadline=req_deadline
            )
    else:
        conn = facade.PinnedHTTPS(parts.hostname, timeout=timeout, deadline=req_deadline)
    target = parts.path + ("?" + parts.query if parts.query else "")
    headers = {
        "User-Agent": user_agent or (facade.BOT + "/1.0"),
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
                if len(raw_items) > facade.MAX_HEADERS or sum(
                    len(str(k)) + len(str(v)) for k, v in raw_items
                ) > facade.MAX_HEADER_BYTES:
                    return facade.Response(url, r.status, error="headers too large")
            raw_links = r.headers.get_all("Link") if hasattr(r.headers, "get_all") else None
            link_headers = tuple(raw_links) if isinstance(raw_links, (list, tuple)) else ()
            raw_xrob = r.headers.get_all("X-Robots-Tag") if hasattr(r.headers, "get_all") else None
            x_robots_headers = tuple(raw_xrob) if isinstance(raw_xrob, (list, tuple)) else ()
            x_robots = ", ".join(x_robots_headers)
            raw_locs = r.headers.get_all("Location") if hasattr(r.headers, "get_all") else None
            if isinstance(raw_locs, (list, tuple)):
                if len(raw_locs) > 1:
                    return facade.Response(url, r.status, error="multiple location headers")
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
            result = facade.Response(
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
            body_bytes, body_err = facade._read_bounded_body(r, conn, req_deadline, enc)
            if body_err:
                result.error = body_err
            else:
                result.body = body_bytes
            return result
    finally:
        conn.close()


class Site:
    """One exact host per run. Each hop passes the same checks."""

    def __init__(self, url, delay, max_duration=DEFAULT_BUDGET_SECONDS, *, allow_private=False):
        self.allow_private = bool(allow_private)
        self.seed = self.facade.clean_url(url, allow_private=self.allow_private)
        parts = urlsplit(self.seed)
        self.scheme = parts.scheme
        if self.allow_private:
            self.host = self.facade._private_netloc(parts)
            self.root = f"{self.scheme}://{self.host}"
            if type(delay) not in (int, float) or not 0 <= delay <= 30:
                raise self.facade.Refused("delay must be 0 to 30 seconds when allow_private is enabled")
        else:
            self.host = parts.hostname
            self.root = "https://" + self.host
            if type(delay) not in (int, float) or not 0.25 <= delay <= 30:
                raise self.facade.Refused("delay must be 0.25 to 30 seconds")
        if type(max_duration) not in (int, float) or not 1 <= max_duration <= 600:
            raise self.facade.Refused("max_duration must be 1 to 600 seconds")
        self.delay = delay
        self.deadline = time.monotonic() + max_duration
        self.requests = 0
        self.stopped = ""
        self.policy = None
        self.robots = self.fetch(self.root + "/robots.txt", bootstrap=True)
        r = self.robots
        if r.status in (404, 410):
            self.policy = self.facade.Robots(
                "",
                host=self.host,
                allow_private=self.allow_private,
                expected_scheme=self.scheme,
            )
        elif r.ok:
            try:
                body = r.body.decode("utf-8-sig")
                if r.mime == "text/html" or body.lstrip().startswith("<"):
                    raise self.facade.Refused("unexpected robots HTML")
                self.policy = self.facade.Robots(
                    body,
                    host=self.host,
                    allow_private=self.allow_private,
                    expected_scheme=self.scheme,
                )
                self.delay = max(self.delay, self.policy.delay())
                if self.delay > 30:
                    self.stopped = "crawl-delay exceeds budget"
            except (UnicodeError, self.facade.Refused):
                r.error = "invalid robots response"

    def fetch(self, url, bootstrap=False, redirects=5, accept=None, user_agent=None, *, stop_on_backoff=True):
        seen = set()
        chain = []
        original_url = url
        try:
            for hop in range(redirects + 1):
                url = self.facade.clean_url(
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
                    return self.facade.Response(url, error=self.stopped, requested_url=original_url)
                if not bootstrap:
                    if self.policy is None:
                        raise self.facade.Refused("robots unavailable")
                    if not self.policy.allows(self.facade._url_path_query(url)):
                        raise self.facade.Refused("robots denied")
                if url in seen:
                    raise self.facade.Refused("redirect cycle")
                seen.add(url)
                if self.requests and self.delay > 0:
                    rem = self.deadline - time.monotonic()
                    if rem <= 0:
                        self.stopped = "time budget"
                        return self.facade.Response(url, error=self.stopped, requested_url=original_url)
                    time.sleep(min(self.delay, rem))
                    if time.monotonic() >= self.deadline:
                        self.stopped = "time budget"
                        return self.facade.Response(url, error=self.stopped, requested_url=original_url)
                self.requests += 1
                tok = self.facade._CALL_DEADLINE.set(self.deadline)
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
                            r = self.facade.get_once(url, **kwargs)
                        except TypeError:
                            r = self.facade.get_once(url)
                    else:
                        r = self.facade.get_once(url)
                finally:
                    self.facade._CALL_DEADLINE.reset(tok)
                if r.status in (429, 503) and stop_on_backoff:
                    self.stopped = "server backoff"
                if r.error or r.status not in self.facade.REDIRECTS:
                    r.requested_url = original_url
                    r.redirect_hops = len(chain)
                    r.redirect_chain = tuple(chain)
                    return r
                if hop == redirects:
                    raise self.facade.Refused("redirect limit")
                next_url = self.facade.resolve_link(
                    url,
                    r.location,
                    self.host,
                    allow_private=self.allow_private,
                    expected_scheme=self.scheme,
                )
                chain.append({"from": url, "to": next_url, "status": r.status})
                url = next_url
        except self.facade.Refused as exc:
            return self.facade.Response(url, error=str(exc), requested_url=original_url, redirect_hops=len(chain), redirect_chain=tuple(chain))
        except TimeoutError:
            if time.monotonic() >= self.deadline:
                self.stopped = "time budget"
                return self.facade.Response(url, error="time budget", requested_url=original_url)
            return self.facade.Response(url, error="TimeoutError", requested_url=original_url)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return self.facade.Response(url, error=type(exc).__name__, requested_url=original_url)

    def robot_report(self):
        policy = self.policy
        seed_path = self.facade._url_path_query(self.seed)
        preferences = policy.ai_preferences(seed_path) if policy else {}
        return {
            **self.robots.summary(),
            "sitemap_directives": policy.sitemaps if policy else None,
            "sitemap_urls": list(policy.sitemap_urls) if policy else [],
            "allowed_at_seed": {
                bot: policy.allows(seed_path, bot) if policy else None
                for bot in (self.facade.BOT, *self.facade.AI_BOTS)
            },
            "content_signals": policy.signals_for(seed_path, "*") if policy else {},
            "content_usage": policy.usage_for(seed_path, "*") if policy else {},
            **({"ai_preferences": preferences} if preferences else {}),
            "note": (
                "Evaluated robots.txt rules under AEOSiteVerifier; "
                "network, WAF, and CDN rules are not tested."
            ),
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


def _dns_tools_available(facade):
    return any(facade._resolve_dns_tool(tool) for tool in ("dig", "nslookup"))


def lookup_txt(facade, name, deadline=None):
    """None indicates unavailable evidence. Empty lists denote negative answers."""
    if not re.fullmatch(r"(?:_dmarc\.|(?:default\.)?_bimi\.)?" + facade.DOMAIN.pattern, name):
        raise facade.Refused("invalid TXT owner")
    for tool, args in (
        ("dig", ["-r", name + ".", "TXT", "+timeout=3", "+tries=1"]),
        ("nslookup", ["-type=TXT", name + "."]),
    ):
        if deadline is not None and time.monotonic() >= deadline:
            return None
        exe = facade._resolve_dns_tool(tool)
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
        records = facade.txt_records(result.stdout)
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


def dns_report(facade, host, fixtures=None, deadline=None):
    host = facade.domain(host)
    owners = {
        "spf": host,
        "dmarc": "_dmarc." + host,
        "bimi": "_bimi." + host,
        "bimi_default": "default._bimi." + host,
    }
    has_tool = True if fixtures is not None else facade._dns_tools_available()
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
                                **facade.parse_txt(key.split("_")[0], None, unknown_reason="time budget"),
                            }
                            continue
                        sleep_for = min(sleep_for, rem)
                    time.sleep(sleep_for)
                if deadline is not None and time.monotonic() >= deadline:
                    records = None
                    reason = "time budget"
                else:
                    try:
                        records = facade.lookup_txt(name, deadline=deadline)
                    except TypeError:
                        records = facade.lookup_txt(name)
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
            **facade.parse_txt(key.split("_")[0], records, unknown_reason=reason),
        }
    return report
