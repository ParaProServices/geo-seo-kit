"""Bounded public HTTPS reads. Resolve once per hop, connect by numeric address."""

import contextvars
import gzip
import http.client
import io
import ipaddress
import re
import socket
import ssl
import threading
import time
import zlib
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

from . import __version__

AGENT = "ParaproAEO"
AI_CRAWLERS = (
    "Googlebot",
    "GPTBot",
    "OAI-SearchBot",
    "OAI-AdsBot",
    "ChatGPT-User",
    "PerplexityBot",
    "Perplexity-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "Claude-Code",
    "Claude-Agent",
    "Google-Extended",
    "Google-GeminiNotebook",
    "Bingbot",
    "Applebot-Extended",
    "Meta-ExternalFetcher",
    "DuckAssistBot",
    "Amzn-SearchBot",
    "Amzn-User",
    "Amazonbot",
    "ExaSearchBot",
    "CCBot",
    "xAI-Bot",
    "GrokAgent",
    "Twitterbot",
)
_ROBOTS_KNOWN_DIRECTIVES = frozenset(
    {"user-agent", "allow", "disallow", "sitemap", "crawl-delay", "content-signal", "host"}
)
MAX_BYTES = 2 * 1024 * 1024
MAX_HEADER_VALUE = 8192
MAX_REDIRECTS = 5
TIMEOUT = 8
CALL_TIMEOUT = 30
_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar("_deadline", default=None)
LOCAL_TLDS = frozenset(
    {
        "local",
        "localhost",
        "localdomain",
        "internal",
        "arpa",
        "lan",
        "home",
        "corp",
        "intranet",
        "private",
    }
)
TLD_RE = re.compile(r"(?:[a-z]{2,63}|xn--[a-z0-9](?:[a-z0-9-]{0,57}[a-z0-9])?)")
# Include transition networks and platform services even on Python versions
# whose address classification treats some of these ranges as global.
DENIED = tuple(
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
GLOBAL_V6 = ipaddress.ip_network("2000::/3")


def public_ip(value):
    ip = ipaddress.ip_address(value)
    if (
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or any(ip in block for block in DENIED)
        or (ip.version == 6 and (ip.scope_id or ip not in GLOBAL_V6))
    ):
        raise ValueError("Only public unicast destinations are permitted")
    return ip


def parse_url(url):
    if len(url) > 4096 or not url.isascii() or "\\" in url or re.search(r"[\x00-\x20\x7f]", url):
        raise ValueError("Use an ASCII URL with percent-encoded paths")
    parts = urlsplit(url)
    host = parts.hostname
    if (
        parts.scheme != "https"
        or not host
        or parts.port not in (443, None)
        or "@" in parts.netloc
        or "%" in parts.netloc
    ):
        raise ValueError("Expected a public HTTPS URL on port 443 without credentials")
    authority = f"[{host}]" if ":" in host else host
    if parts.netloc.lower() not in (authority, authority + ":443"):
        raise ValueError("Malformed URL authority")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        if (
            len(labels) < 2
            or len(host) > 253
            or labels[-1] in LOCAL_TLDS
            or not TLD_RE.fullmatch(labels[-1])
            or host.endswith("..")
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)
        ):
            raise ValueError("Expected a public DNS name")
    else:
        public_ip(host)
    return parts._replace(fragment="", netloc=authority, path=parts.path or "/")


def resolve(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        records = socket.getaddrinfo(host.rstrip(".") + ".", 443, type=socket.SOCK_STREAM)
        addresses = [public_ip(record[4][0]) for record in records]
        if not addresses:
            raise ValueError("No usable DNS records")
        return addresses[0]
    return public_ip(host)


class _DeadlineRawIO(io.RawIOBase):
    def __init__(self, sock, deadline, read_timeout):
        self._raw = sock.makefile("rb", buffering=0)
        self._sock = getattr(self._raw, "_sock", sock)
        self._deadline = deadline
        self._body_deadline = None
        self._read_timeout = read_timeout

    def readable(self):
        return True

    def readinto(self, b):
        if self.closed:
            raise ValueError("I/O operation on closed file")
        deadline = (
            min(self._deadline, self._body_deadline)
            if self._body_deadline is not None
            else self._deadline
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Source did not respond within {CALL_TIMEOUT} s")
        self._sock.settimeout(min(self._read_timeout, remaining))
        return self._raw.readinto(b)

    def close(self):
        try:
            if not self._raw.closed:
                self._raw.close()
        finally:
            super().close()


class _DeadlineSocket:
    def __init__(self, sock, deadline, read_timeout):
        self._sock = sock
        self._deadline = deadline
        self._read_timeout = read_timeout

    def _cap_timeout(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Source did not respond within {CALL_TIMEOUT} s")
        self._sock.settimeout(min(self._read_timeout, remaining))

    def recv(self, bufsize, flags=0):
        self._cap_timeout()
        return self._sock.recv(bufsize, flags)

    def recv_into(self, buffer, nbytes=0, flags=0):
        self._cap_timeout()
        return self._sock.recv_into(buffer, nbytes, flags)

    def send(self, data, flags=0):
        self._cap_timeout()
        return self._sock.send(data, flags)

    def sendall(self, data, flags=0):
        self._cap_timeout()
        return self._sock.sendall(data, flags)

    def makefile(self, mode="r", buffering=None, *args, **kwargs):
        if "b" in mode and "w" not in mode and "+" not in mode:
            raw = _DeadlineRawIO(self._sock, self._deadline, self._read_timeout)
            if buffering == 0:
                return raw
            bufsize = buffering if isinstance(buffering, int) and buffering > 0 else io.DEFAULT_BUFFER_SIZE
            return io.BufferedReader(raw, buffer_size=bufsize)
        return self._sock.makefile(mode, buffering, *args, **kwargs)

    def close(self):
        return self._sock.close()

    def __getattr__(self, name):
        return getattr(self._sock, name)


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, deadline=None):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_default_certs()
        super().__init__(host, 443, timeout=TIMEOUT, context=context)
        self.ip = ip
        self._deadline = deadline

    def connect(self):
        family = socket.AF_INET6 if self.ip.version == 6 else socket.AF_INET
        connect_timeout = self.timeout
        if self._deadline is not None:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Source did not respond within {CALL_TIMEOUT} s")
            connect_timeout = min(self.timeout, remaining)
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(connect_timeout)
            raw.connect((str(self.ip), 443))
            if self._deadline is not None:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Source did not respond within {CALL_TIMEOUT} s")
                raw.settimeout(min(self.timeout, remaining))
            tls_sock = self._context.wrap_socket(raw, server_hostname=self.host)
            self.sock = (
                _DeadlineSocket(tls_sock, self._deadline, self.timeout)
                if self._deadline is not None
                else tls_sock
            )


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    headers: dict
    body: bytes

    @property
    def media(self):
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    def text(self):
        match = re.search(
            r'charset\s*=\s*["\x27]?([\w-]+)', self.headers.get("content-type", ""), re.I
        )
        encoding = match[1].lower() if match else "utf-8"
        if encoding not in {"utf-8", "utf8", "ascii", "iso-8859-1", "windows-1252"}:
            raise ValueError("Unsupported source charset")
        return self.body.decode(encoding).removeprefix("\ufeff")


def read_body(response, limit, deadline=None):
    encoding_raw = response.getheader("Content-Encoding", "identity")
    encoding = (encoding_raw if encoding_raw is not None else "identity").strip(" \t").lower() or "identity"
    if encoding not in ("identity", "gzip"):
        raise ValueError("Encoded response refused")
    size_raw = response.getheader("Content-Length")
    size = size_raw.strip(" \t") if size_raw is not None else None
    te_raw = response.getheader("Transfer-Encoding")
    has_te = te_raw is not None
    te = te_raw.strip(" \t").lower() if has_te else ""
    if size is not None:
        if not (size.isascii() and size.isdigit()) or int(size) > limit or has_te:
            raise ValueError("Invalid or excessive response size")
    if has_te:
        if te != "chunked" or getattr(response, "chunked", None) is False:
            raise ValueError("Unsupported or undecoded Transfer-Encoding")
    data = bytearray()
    call_deadline = deadline if deadline is not None else _DEADLINE.get()
    body_deadline = time.monotonic() + TIMEOUT
    effective_deadline = min(body_deadline, call_deadline) if call_deadline is not None else body_deadline
    raw_io = getattr(getattr(response, "fp", None), "raw", None)
    if isinstance(raw_io, _DeadlineRawIO):
        raw_io._body_deadline = effective_deadline
    raw_sock = getattr(raw_io, "_sock", None)
    while True:
        remaining = effective_deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Response exceeded read limits")
        if isinstance(raw_sock, socket.socket):
            try:
                if raw_sock.fileno() != -1:
                    raw_sock.settimeout(remaining)
            except OSError:
                pass
        chunk = response.read1(min(65536, limit + 1 - len(data)))
        if time.monotonic() > effective_deadline:
            raise ValueError("Response exceeded read limits")
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError("Response exceeded read limits")
    if size is not None and len(data) != int(size):
        raise ValueError("Incomplete response")
    if encoding == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as reader:
                data = reader.read(limit + 1)
        except (EOFError, OSError, zlib.error) as exc:
            raise ValueError("Invalid gzip body") from exc
        if len(data) > limit:
            raise ValueError("Expanded response exceeded read limits")
    return bytes(data)


def request(parts, limit, deadline=None):
    call_deadline = deadline if deadline is not None else _DEADLINE.get()
    if call_deadline is not None and call_deadline - time.monotonic() <= 0:
        raise ValueError(f"Source did not respond within {CALL_TIMEOUT} s")
    conn = PinnedHTTPS(parts.hostname, resolve(parts.hostname))
    if call_deadline is not None and hasattr(conn, "_deadline"):
        conn._deadline = call_deadline
    timed_out = threading.Event()
    timer = None
    if call_deadline is not None:
        remaining = call_deadline - time.monotonic()
        if remaining <= 0:
            conn.close()
            raise ValueError(f"Source did not respond within {CALL_TIMEOUT} s")

        def _abort():
            timed_out.set()
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

        timer = threading.Timer(remaining, _abort)
        timer.daemon = True
        timer.start()
    try:
        path = parts.path + ("?" + parts.query if parts.query else "")
        conn.request(
            "GET",
            path,
            headers={
                "User-Agent": f"{AGENT}/{__version__}",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
        )
        with conn.getresponse() as response:
            if timed_out.is_set() or (call_deadline is not None and time.monotonic() > call_deadline):
                raise ValueError(f"Source did not respond within {CALL_TIMEOUT} s")
            msg = getattr(response, "headers", None)
            locations = msg.get_all("Location") if hasattr(msg, "get_all") else None
            if isinstance(locations, list) and len(locations) > 1:
                raise ValueError("Multiple Location headers")
            headers = {}
            for k in ("Location", "ETag", "Last-Modified", "Content-Type", "X-Robots-Tag"):
                val = response.getheader(k)
                if val is not None:
                    cap = 4096 if k == "Location" else MAX_HEADER_VALUE
                    if isinstance(val, str) and len(val) > cap:
                        raise ValueError("Response header exceeded limit")
                    headers[k.lower()] = val
            body = read_body(response, limit, call_deadline) if response.status == 200 else b""
            if timed_out.is_set() or (call_deadline is not None and time.monotonic() > call_deadline):
                raise ValueError(f"Source did not respond within {CALL_TIMEOUT} s")
            return Response(parts.geturl(), response.status, headers, body)
    except (OSError, http.client.HTTPException) as exc:
        if timed_out.is_set() or (call_deadline is not None and time.monotonic() >= call_deadline):
            raise ValueError(f"Source did not respond within {CALL_TIMEOUT} s") from exc
        raise
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()


def matches(pattern, path):
    """Match robots * and terminal $ without evaluating remote regular expressions."""
    exact = pattern.endswith("$")
    pieces = pattern.removesuffix("$").split("*")
    if not path.startswith(pieces[0]):
        return False
    offset = len(pieces[0])
    if exact:
        if len(pieces) == 1:
            return offset == len(path)
        suffix = pieces.pop()
        if not path.endswith(suffix):
            return False
        path = path[: len(path) - len(suffix)]
    for piece in pieces[1:]:
        index = path.find(piece, offset)
        if index < 0:
            return False
        offset = index + len(piece)
    return offset <= len(path)


def octets(value):
    def decode(m):
        c = chr(int(m[1], 16))
        return c if c.isascii() and (c.isalnum() or c in "-._~") else m[0].upper()

    return re.sub(r"%([0-9A-Fa-f]{2})", decode, quote(value, safe="/:?&=+%*,$;!@'()"))


def allowed(policy, path, agent=AGENT):
    token = agent.lower()
    groups = {token: [], "*": []}
    seen = set()
    agents = set()
    has_rules = False
    for line in policy.splitlines():
        key, sep, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep:
            continue
        if key == "user-agent":
            if has_rules:
                agents.clear()
                has_rules = False
            name = value.lower()
            agents.add(name)
            if name in groups:
                seen.add(name)
        elif key in ("allow", "disallow"):
            has_rules = True
            for name in groups:
                if name in agents:
                    groups[name].append((octets(value), key == "allow"))
    rules = groups[token] if token in seen else groups["*"]
    target = octets(path)
    return max(((len(p), ok) for p, ok in rules if p and matches(p, target)), default=(0, True))[1]


def classify_robots_policy(policy, media=""):
    body = (policy or "").removeprefix("\ufeff")
    if media in ("text/html", "application/xhtml+xml") or re.match(r"\s*<", body):
        return "unavailable"
    if not body.strip():
        return "checked"
    has_known = False
    has_non_comment = False
    for line in body.splitlines():
        stripped = line.partition("#")[0].strip()
        if not stripped:
            continue
        has_non_comment = True
        key, sep, _ = stripped.partition(":")
        if sep and key.strip().lower() in _ROBOTS_KNOWN_DIRECTIVES:
            has_known = True
    if has_non_comment and not has_known:
        return "unrecognized"
    return "checked"


def ai_crawler_status(policy, path, status="checked"):
    if status in ("unavailable", "unrecognized"):
        return {bot: "unknown" for bot in AI_CRAWLERS}
    return {
        bot: ("allowed" if allowed(policy, path, bot) else "disallowed")
        for bot in AI_CRAWLERS
    }


def follow(url, policies=None):
    for count in range(MAX_REDIRECTS + 1):
        parts = parse_url(url)
        if policies is not None:
            origin = parts.netloc
            if origin not in policies:
                robot = follow(parts._replace(path="/robots.txt", query="").geturl())
                if robot.status in (404, 410):
                    policies[origin] = ("absent", "")
                elif robot.status == 200:
                    policy_text = robot.text()
                    policy_state = classify_robots_policy(policy_text, robot.media)
                    policies[origin] = (policy_state, policy_text)
                else:
                    raise ValueError("Could not confirm robots.txt permission")
            path = parts.path + ("?" + parts.query if parts.query else "")
            policy_status, policy_text = policies[origin]
            if policy_status in ("checked", "absent") and not allowed(policy_text, path):
                raise ValueError("Disallowed by robots.txt")
        result = request(parts, MAX_BYTES if policies is not None else 512000)
        if result.status not in (301, 302, 303, 307, 308):
            return result
        location = result.headers.get("location")
        if not location or count == MAX_REDIRECTS:
            raise ValueError("Invalid redirect or redirect limit reached")
        url = urljoin(parts.geturl(), location)


def fetch(url):
    policies = {}
    token = _DEADLINE.set(time.monotonic() + CALL_TIMEOUT)
    try:
        result = follow(url, policies)
        if result.status != 200 or not result.body:
            raise ValueError(f"Expected nonempty HTTP 200 response (received {result.status})")
        final_parts = urlsplit(result.url)
        final_path = (final_parts.path or "/") + (
            "?" + final_parts.query if final_parts.query else ""
        )
        policy_status, policy_text = policies[final_parts.netloc]
        return result, {
            "agent": AGENT,
            "allowed": True if policy_status in ("checked", "absent") else None,
            "status": policy_status,
            "ai_crawlers": ai_crawler_status(policy_text, final_path, status=policy_status),
        }
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        raise ValueError("DNS, HTTPS or response decoding failed") from exc
    finally:
        _DEADLINE.reset(token)
