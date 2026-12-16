import gzip
import http.client
import io
import ipaddress
import socket
import ssl
import time
import unittest
from unittest.mock import MagicMock, patch

from parapro_aeo_mcp import network as net

URL = "https://source.example.invalid/article"
PUBLIC = "8.8.8.8"


def record(address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (address, 443))


class Destinations(unittest.TestCase):
    def test_nonpublic_ranges(self):
        ranges = (
            "0.0.0.0/8",
            "10.0.0.0/8",
            "100.64.0.0/10",
            "127.0.0.0/8",
            "169.254.0.0/16",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "192.0.0.0/24",
            "192.0.2.0/24",
            "198.18.0.0/15",
            "198.51.100.0/24",
            "203.0.113.0/24",
            "224.0.0.0/4",
            "240.0.0.0/4",
            "::/128",
            "::1/128",
            "fc00::/7",
            "fe80::/10",
            "fec0::/10",
            "ff00::/8",
            "::ffff:0:0/96",
            "64:ff9b::/96",
            "64:ff9b:1::/48",
            "2001::/32",
            "2001:db8::/32",
            "2002::/16",
        )
        for cidr in ranges:
            block = ipaddress.ip_network(cidr)
            for ip in (block[0], block[block.num_addresses // 2], block[-1]):
                with self.subTest(cidr=cidr, ip=ip), self.assertRaises(ValueError):
                    net.public_ip(str(ip))

    def test_ipv4_mapped_and_nat64_public_embedded_rejected(self):
        # On Python 3.12, ipaddress.ip_address(x).is_global is True for these;
        # the GLOBAL_V6 (2000::/3) check is load-bearing and must stay enforced.
        for addr in ("::ffff:8.8.8.8", "64:ff9b::808:808"):
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                net.public_ip(addr)

    def test_hex_host_resolution_never_connects(self):
        for host in ("127.0.0.0x1", "0x7f.0.0.0x1"):
            with (
                self.subTest(host=host),
                patch("socket.getaddrinfo", return_value=[record("127.0.0.1")]),
                patch.object(net, "PinnedHTTPS") as conn,
            ):
                with self.assertRaises(ValueError):
                    net.resolve(host)
                conn.assert_not_called()

    def test_denied_before_network(self):
        for url in (
            "file:///example",
            "ftp://source.invalid",
            "http://source.invalid",
            "https://localhost/",
            "https://x.localhost/",
            "https://internal.local/",
            "https://user:pass@[2001:4860:4860::8888]/",
            "https://source.invalid:8443/",
            "https://source.invalid\\@localhost/",
            "https://source.invalid/\nheader",
            "https://[fe80::1%25eth0]/",
            "https://[::ffff:127.0.0.1]/",
            "https://169.254.169.254/latest/",
            "https://168.63.129.16/",
            "https://100.100.100.200/",
            "https://[fd00:ec2::254]/",
            "https://127.1/",
            "https://2130706433/",
            "https://[::1]/",
            "https://10.1.1.1/",
        ):
            with self.subTest(url=url), patch.object(net, "request") as request:
                with self.assertRaises(ValueError):
                    net.fetch(url)
                request.assert_not_called()

    def test_all_records_checked(self):
        for ips in ([PUBLIC, "10.0.2.3"], ["::1", PUBLIC], ["169.254.169.254"], []):
            with (
                self.subTest(ips=ips),
                patch("socket.getaddrinfo", return_value=list(map(record, ips))),
            ):
                with patch.object(net, "PinnedHTTPS") as conn, self.assertRaises(ValueError):
                    net.fetch(URL)
                conn.assert_not_called()

    def test_numeric_connect_with_original_tls_name(self):
        for ip in (PUBLIC, "2001:4860:4860::8888"):
            with self.subTest(ip=ip), patch("socket.getaddrinfo", return_value=[record(ip)]) as dns:
                host = "source.example.invalid"
                conn = net.PinnedHTTPS(host, net.resolve(host))
                self.assertTrue(conn._context.check_hostname)
                with (
                    patch("socket.socket") as sock,
                    patch.object(conn._context, "wrap_socket") as tls,
                ):
                    conn.connect()
                    raw = sock.return_value.__enter__.return_value
                    raw.connect.assert_called_once_with((ip, 443))
                    tls.assert_called_once_with(raw, server_hostname=host)
                dns.assert_called_once()

    def test_redirect_targets_rechecked_including_robots(self):
        for target in (
            "https://localhost/admin",
            "//127.0.0.1/",
            "https://[::1]/",
            "https://169.254.169.254/",
            "file:///example",
            "http://source.invalid",
        ):
            for redirect_robots in (True, False):

                def fake(parts, limit):
                    if not redirect_robots and parts.path == "/robots.txt":
                        return net.Response(parts.geturl(), 404, {}, b"")
                    return net.Response(parts.geturl(), 302, {"location": target}, b"")

                with self.subTest(target=target, robots=redirect_robots):
                    with patch.object(net, "request", side_effect=fake) as request:
                        with self.assertRaises(ValueError):
                            net.fetch(URL)
                        self.assertEqual(request.call_count, 1 if redirect_robots else 2)

    def test_dns_change_between_robots_and_page(self):
        with patch("socket.getaddrinfo", side_effect=[[record(PUBLIC)], [record("127.0.0.1")]]):
            with patch.object(net, "PinnedHTTPS") as conn:
                response = conn.return_value.getresponse.return_value.__enter__.return_value
                response.status = 404
                with self.assertRaisesRegex(ValueError, "public unicast"):
                    net.fetch(URL)
                self.assertEqual(conn.call_count, 1)
                self.assertEqual(conn.return_value.request.call_args.args, ("GET", "/robots.txt"))

    def test_redirect_cap(self):
        with patch.object(
            net, "request", return_value=net.Response(URL, 301, {"location": "/next"}, b"")
        ) as get:
            with self.assertRaisesRegex(ValueError, "redirect limit"):
                net.follow(URL)
            self.assertEqual(get.call_count, net.MAX_REDIRECTS + 1)

    def test_ssrf_url_obfuscation_and_local_tlds_rejected_before_dns(self):
        for url in (
            "https://0x7f.0x00.0x00.0x01/",
            "https://127.0.0.0x1/",
            "https://127.0x1/",
            "https://0177.0.0.0x1/",
            "https://169.254.0xa9fe/",
            "https://0x7f000001/",
            "https://0177.0.0.1/",
            "https://017700000001/",
            "https://2130706433/",
            "http://2130706433/",
            "http://0x7f000001/",
            "https://0.0.0.0/",
            "https://0/",
            "https://100.64.0.1/",
            "https://100.127.255.254/",
            "https://[::ffff:127.0.0.1]/",
            "https://[::ffff:169.254.169.254]/",
            "https://[::ffff:7f00:1]/",
            "https://[0:0:0:0:0:ffff:127.0.0.1]/",
            "https://[fe80::1]/",
            "https://[fc00::1]/",
            "https://[fd00::1]/",
            "https://[2002:7f00:1::1]/",
            "https://[64:ff9b::127.0.0.1]/",
            "https://host.localdomain/",
            "https://printer.home.arpa/",
            "https://app.lan/",
            "https://db.corp/",
            "https://svc.intranet/",
            "https://api.private/",
            "gopher://127.0.0.1:6379/",
            "file:///etc/passwd",
            "ftp://example.com/",
        ):
            with (
                self.subTest(url=url),
                patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")),
                patch.object(net, "PinnedHTTPS") as conn,
            ):
                with self.assertRaises(ValueError):
                    net.fetch(url)
                conn.assert_not_called()
        self.assertEqual(net.parse_url("https://example.xn--p1ai/path").hostname, "example.xn--p1ai")

    def test_dns_multi_record_mixed_v4_v6_rejects_any_private(self):
        for bad in (
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "fe80::1",
            "fc00::1",
            "100.64.0.1",
            "0.0.0.0",
        ):
            with (
                self.subTest(bad=bad),
                patch("socket.getaddrinfo", return_value=[record(PUBLIC), record(bad)]),
                patch.object(net, "PinnedHTTPS") as conn,
            ):
                with self.assertRaises(ValueError):
                    net.fetch(URL)
                conn.assert_not_called()

    def test_redirect_to_obfuscated_and_ipv6_private_targets(self):
        for target in (
            "https://127.0.0.0x1/",
            "https://0x7f.0x00.0x00.0x01/",
            "https://[::ffff:169.254.169.254]/",
            "https://[fc00::1]/",
            "https://[fe80::1]/",
            "https://100.64.0.1/",
            "gopher://127.0.0.1/",
        ):
            def fake(parts, limit):
                if parts.path == "/robots.txt":
                    return net.Response(parts.geturl(), 404, {}, b"")
                return net.Response(parts.geturl(), 302, {"location": target}, b"")

            with self.subTest(target=target), patch.object(net, "request", side_effect=fake) as req:
                with self.assertRaises(ValueError):
                    net.fetch(URL)
                self.assertEqual(req.call_count, 2)


class PolicyAndLimits(unittest.TestCase):
    def test_groups_longest_match_and_wildcards(self):
        rules = (
            "User-agent: *\nDisallow: /\nUser-agent: ParaproAEO\n"
            "Disallow: /private\nAllow: /private/open\nDisallow: /*.pdf$\n"
            "User-agent: ParaproAEO\nDisallow: /more\nAllow: /more"
        )
        for path in ("/private", "/%70rivate/1", "/a.pdf"):
            self.assertFalse(net.allowed(rules, path))
        for path in ("/", "/a.pdf?query", "/more", "/private/open"):
            self.assertTrue(net.allowed(rules, path))

    def test_disallow_and_unavailable_policy(self):
        for status in (200, 401, 403, 429, 500):
            with self.subTest(status=status), patch.object(net, "request") as get:
                get.return_value = net.Response(URL, status, {}, b"User-agent: *\nDisallow: /")
                with self.assertRaises(ValueError):
                    net.fetch(URL)
                get.assert_called_once()

    def test_redirect_new_origin_policy(self):
        with patch.object(
            net,
            "request",
            side_effect=[
                net.Response(URL, 404, {}, b""),
                net.Response(URL, 307, {"location": "https://other.invalid/path"}, b""),
                net.Response(URL, 200, {}, b"User-agent: *\nDisallow: /path"),
            ],
        ) as get:
            with self.assertRaisesRegex(ValueError, "Disallowed"):
                net.fetch(URL)
            self.assertEqual(get.call_args.args[0].geturl(), "https://other.invalid/robots.txt")

    def test_size_and_encoding(self):
        def read(data, headers):
            response = MagicMock()
            response.getheader.side_effect = headers.get
            response.read1.side_effect = io.BytesIO(data).read1
            return net.read_body(response, 64)

        self.assertEqual(read(b"a" * 64, {}), b"a" * 64)
        self.assertEqual(read(gzip.compress(b"text"), {"Content-Encoding": "gzip"}), b"text")
        for body, headers in (
            (b"a" * 65, {}),
            (b"", {"Content-Length": "65"}),
            (b"a", {"Content-Length": "2"}),
            (b"b", {"Content-Encoding": "br"}),
            (gzip.compress(b"a" * 1000), {"Content-Encoding": "gzip"}),
            (b"x", {"Content-Encoding": "gzip"}),
            (b"1234567890", {"Content-Length": "\u0661\u0660"}),
            (b"a", {"Content-Length": "1", "Transfer-Encoding": "chunked"}),
        ):
            with self.subTest(headers=headers), self.assertRaises(ValueError):
                read(body, headers)

    def test_header_bomb_multiple_locations_chunked_and_tls_floor(self):
        class FakeSock:
            def __init__(self, raw):
                self._buf = io.BytesIO(raw)

            def makefile(self, mode):
                return self._buf

        def run_raw(raw):
            resp = http.client.HTTPResponse(FakeSock(raw))
            resp.begin()
            with (
                patch("socket.getaddrinfo", return_value=[record(PUBLIC)]),
                patch.object(net, "PinnedHTTPS") as cls,
            ):
                conn = cls.return_value
                conn.getresponse.return_value = resp
                return net.request(net.parse_url(URL), 64)

        huge_header = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
            + (b"X-Robots-Tag: " + b"a" * 4000 + b"\r\n") * 3
            + b"Content-Length: 2\r\n\r\nhi"
        )
        with self.assertRaisesRegex(ValueError, "header exceeded"):
            run_raw(huge_header)

        dup_location = (
            b"HTTP/1.1 302 Found\r\n"
            b"Location: https://a.example.invalid/\r\n"
            b"Location: https://127.0.0.1/\r\n\r\n"
        )
        with self.assertRaisesRegex(ValueError, "Multiple Location"):
            run_raw(dup_location)

        chunked_bomb = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: text/html\r\n\r\n"
            b"41\r\n" + b"a" * 65 + b"\r\n0\r\n\r\n"
        )
        with self.assertRaisesRegex(ValueError, "exceeded read limits"):
            run_raw(chunked_bomb)

        conn = net.PinnedHTTPS("source.example.invalid", ipaddress.ip_address(PUBLIC))
        self.assertEqual(conn._context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_read_body_deadline_timeout(self):
        response = MagicMock()
        response.getheader.side_effect = {}.get
        response.fp = None
        response.read1.return_value = b"x"
        ticks = iter([0.0, 0.0, 1.0, 10.0])
        with patch.object(time, "monotonic", side_effect=lambda: next(ticks)):
            with self.assertRaisesRegex(ValueError, "exceeded read limits"):
                net.read_body(response, 64)

    def test_per_call_wall_clock_deadline_closes_slow_header_socket(self):
        import threading

        closed = threading.Event()

        class SlowConn:
            def __init__(self, host, ip):
                self.sock = self

            def close(self):
                closed.set()

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                closed.wait(timeout=2.0)
                raise OSError("socket closed by deadline timer")

        with (
            patch.object(net, "CALL_TIMEOUT", 0.05),
            patch("socket.getaddrinfo", return_value=[record(PUBLIC)]),
            patch.object(net, "PinnedHTTPS", SlowConn),
        ):
            started = time.monotonic()
            with self.assertRaisesRegex(ValueError, "did not respond within"):
                net.fetch(URL)
            self.assertTrue(closed.is_set())
            self.assertLess(time.monotonic() - started, 1.5)

    def test_ai_crawler_status_all_major_tokens(self):
        policy = (
            "User-agent: *\nAllow: /\n"
            "User-agent: GPTBot\nDisallow: /\n"
            "User-agent: ClaudeBot\nDisallow: /article\n"
        )
        status = net.ai_crawler_status(policy, "/article")
        self.assertEqual(set(status), set(net.AI_CRAWLERS))
        self.assertEqual(status["GPTBot"], "disallowed")
        self.assertEqual(status["ClaudeBot"], "disallowed")
        self.assertEqual(status["PerplexityBot"], "allowed")
        self.assertEqual(status["OAI-SearchBot"], "allowed")
        self.assertEqual(status["ChatGPT-User"], "allowed")
        self.assertEqual(status["Google-Extended"], "allowed")
        self.assertEqual(status["Bingbot"], "allowed")

    def test_empty_named_robots_groups_and_unrelated_directives(self):
        empty_named = (
            "User-agent: *\nDisallow: /\n"
            "User-agent: ParaproAEO\n"
            "User-agent: GPTBot\n"
        )
        self.assertTrue(net.allowed(empty_named, "/public"))
        self.assertTrue(net.allowed(empty_named, "/public", "GPTBot"))
        self.assertFalse(net.allowed(empty_named, "/public", "ClaudeBot"))

        unrelated_only = (
            "User-agent: *\nDisallow: /\n"
            "User-agent: ParaproAEO\nCrawl-delay: 5\n"
        )
        self.assertTrue(net.allowed(unrelated_only, "/public"))

        unrelated_before_wildcard = (
            "User-agent: ParaproAEO\nCrawl-delay: 5\n"
            "User-agent: *\nDisallow: /\n"
        )
        # RFC 9309 §2.2.4: unknown/other records (Crawl-delay) must not split a User-agent group.
        self.assertFalse(net.allowed(unrelated_before_wildcard, "/public"))
        self.assertFalse(net.allowed(unrelated_before_wildcard, "/public", "GPTBot"))

        # #27 §2: Crawl-delay and Content-Signal between User-agent lines do not split the group
        for sep_line in ("Crawl-delay: 10", "Content-Signal: ai-input=no", "Sitemap: https://a.invalid/s.xml"):
            policy = f"User-agent: GPTBot\n{sep_line}\nUser-agent: ClaudeBot\nDisallow: /\n"
            with self.subTest(sep_line=sep_line):
                self.assertFalse(net.allowed(policy, "/", "GPTBot"))
                self.assertFalse(net.allowed(policy, "/", "ClaudeBot"))

        multi_named = (
            "User-agent: *\nDisallow: /\n"
            "User-agent: ParaproAEO\nAllow: /a\n"
            "User-agent: ParaproAEO\nDisallow: /b\n"
        )
        self.assertTrue(net.allowed(multi_named, "/a"))
        self.assertFalse(net.allowed(multi_named, "/b"))
        self.assertTrue(net.allowed(multi_named, "/c"))

    def test_header_drip_deadline_eof_deadline_and_header_ows(self):
        # 1. #27 §1: slow-drip response headers bounded by CALL_TIMEOUT (even with 1 byte every 0.08s)
        import threading

        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.bind(("127.0.0.1", 0))
        port = server_sock.getsockname()[1]
        server_sock.listen(1)
        stop_srv = threading.Event()

        def drip_server():
            try:
                server_sock.settimeout(3.0)
                conn, _ = server_sock.accept()
                with conn:
                    conn.settimeout(1.0)
                    try:
                        conn.recv(4096)
                    except OSError:
                        pass
                    payload = b"HTTP/1.1 200 OK\x0d\x0a" + b"X-Slow: " + b"a" * 60 + b"\x0d\x0a\x0d\x0ahi"
                    for i in range(len(payload)):
                        if stop_srv.is_set():
                            break
                        try:
                            conn.sendall(payload[i : i + 1])
                        except OSError:
                            break
                        stop_srv.wait(0.08)
            finally:
                server_sock.close()

        t = threading.Thread(target=drip_server, daemon=True)
        t.start()
        try:
            class PlainLoopbackConn(net.PinnedHTTPS):
                def connect(self):
                    raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    raw.settimeout(self.timeout)
                    raw.connect(("127.0.0.1", port))
                    self.sock = (
                        net._DeadlineSocket(raw, self._deadline, self.timeout)
                        if self._deadline is not None
                        else raw
                    )

            with (
                patch.object(net, "CALL_TIMEOUT", 0.25),
                patch("socket.getaddrinfo", return_value=[record(PUBLIC)]),
                patch.object(net, "PinnedHTTPS", PlainLoopbackConn),
            ):
                started = time.monotonic()
                with self.assertRaisesRegex(ValueError, "did not respond within"):
                    net.fetch(URL)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 1.5)
        finally:
            stop_srv.set()
            t.join(timeout=2.0)

        # 2. #14 §2: read_body checks expired deadline before breaking on EOF
        resp_eof = MagicMock()
        resp_eof.getheader.side_effect = {}.get
        resp_eof.fp = None
        resp_eof.read1.side_effect = [b"hi", b""]
        ticks = iter([0.0, 0.0, 0.2, 0.2, 5.0])
        with patch.object(time, "monotonic", side_effect=lambda: next(ticks)):
            with self.assertRaisesRegex(ValueError, "exceeded read limits"):
                net.read_body(resp_eof, 64, deadline=1.0)

        # 3. #14 §2: trailing OWS on Content-Length & Content-Encoding accepted
        resp_ows_cl = MagicMock()
        resp_ows_cl.getheader.side_effect = {"Content-Length": "5 "}.get
        resp_ows_cl.fp = None
        resp_ows_cl.read1.side_effect = io.BytesIO(b"hello").read1
        self.assertEqual(net.read_body(resp_ows_cl, 64), b"hello")

        resp_ows_gz = MagicMock()
        resp_ows_gz.getheader.side_effect = {"Content-Encoding": "gzip "}.get
        resp_ows_gz.fp = None
        resp_ows_gz.read1.side_effect = io.BytesIO(gzip.compress(b"ok")).read1
        self.assertEqual(net.read_body(resp_ows_gz, 64), b"ok")

        # 4. #14 §2: undecoded Transfer-Encoding: chunked (with trailing OWS) refused
        class FakeSock:
            def __init__(self, raw):
                self._buf = io.BytesIO(raw)

            def makefile(self, mode):
                return self._buf

        raw_te = b"HTTP/1.1 200 OK\x0d\x0aTransfer-Encoding: chunked \x0d\x0a\x0d\x0a5\x0d\x0ahello\x0d\x0a0\x0d\x0a\x0d\x0a"
        te_resp = http.client.HTTPResponse(FakeSock(raw_te))
        te_resp.begin()
        try:
            with self.assertRaisesRegex(ValueError, "Transfer-Encoding"):
                net.read_body(te_resp, 64)
        finally:
            te_resp.close()

        # 5. Non-ASCII whitespace in Content-Length / Content-Encoding and empty Transfer-Encoding refused
        resp_nbsp_cl = MagicMock()
        resp_nbsp_cl.getheader.side_effect = {"Content-Length": "5\xa0"}.get
        resp_nbsp_cl.fp = None
        with self.assertRaisesRegex(ValueError, "Invalid or excessive"):
            net.read_body(resp_nbsp_cl, 64)

        resp_empty_te = MagicMock()
        resp_empty_te.getheader.side_effect = {"Transfer-Encoding": "   "}.get
        resp_empty_te.fp = None
        with self.assertRaisesRegex(ValueError, "Transfer-Encoding"):
            net.read_body(resp_empty_te, 64)

        # 6. Connection: close response body reads succeed through _DeadlineSocket + _DeadlineRawIO
        c_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        c_server.bind(("127.0.0.1", 0))
        c_port = c_server.getsockname()[1]
        c_server.listen(1)

        def close_server():
            try:
                c_server.settimeout(3.0)
                conn, _ = c_server.accept()
                with conn:
                    conn.settimeout(1.0)
                    try:
                        conn.recv(4096)
                    except OSError:
                        pass
                    conn.sendall(
                        b"HTTP/1.1 200 OK\x0d\x0aConnection: close\x0d\x0aContent-Type: text/plain\x0d\x0a\x0d\x0a"
                    )
                    time.sleep(0.02)
                    conn.sendall(b"hello world")
            finally:
                c_server.close()

        ct = threading.Thread(target=close_server, daemon=True)
        ct.start()
        try:
            used_wrapper = []

            class CloseLoopbackConn(net.PinnedHTTPS):
                def connect(self):
                    raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    raw.settimeout(self.timeout)
                    raw.connect(("127.0.0.1", c_port))
                    assert self._deadline is not None
                    self.sock = net._DeadlineSocket(raw, self._deadline, self.timeout)
                    used_wrapper.append(True)

            with (
                patch("socket.getaddrinfo", return_value=[record(PUBLIC)]),
                patch.object(net, "PinnedHTTPS", CloseLoopbackConn),
            ):
                res = net.request(net.parse_url(URL), 64, deadline=time.monotonic() + 5.0)
                self.assertEqual(used_wrapper, [True])
                self.assertEqual(res.status, 200)
                self.assertEqual(res.body, b"hello world")
        finally:
            ct.join(timeout=2.0)

        # 7. read_body enforces body_deadline even when both call deadline and socket read_timeout are long
        b_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        b_server.bind(("127.0.0.1", 0))
        b_port = b_server.getsockname()[1]
        b_server.listen(1)
        b_stop = threading.Event()

        def slow_body_server():
            try:
                b_server.settimeout(3.0)
                conn, _ = b_server.accept()
                with conn:
                    conn.settimeout(1.0)
                    try:
                        conn.recv(4096)
                    except OSError:
                        pass
                    conn.sendall(b"HTTP/1.1 200 OK\x0d\x0aContent-Length: 10\x0d\x0a\x0d\x0ahi")
                    b_stop.wait(2.0)
            finally:
                b_server.close()

        bt = threading.Thread(target=slow_body_server, daemon=True)
        bt.start()
        try:
            class SlowBodyConn(net.PinnedHTTPS):
                def connect(self):
                    raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    raw.settimeout(5.0)
                    raw.connect(("127.0.0.1", b_port))
                    self.sock = net._DeadlineSocket(raw, time.monotonic() + 30.0, 5.0)

            with (
                patch.object(net, "TIMEOUT", 0.2),
                patch("socket.getaddrinfo", return_value=[record(PUBLIC)]),
                patch.object(net, "PinnedHTTPS", SlowBodyConn),
            ):
                started = time.monotonic()
                with self.assertRaises((TimeoutError, ValueError)):
                    net.request(net.parse_url(URL), 64, deadline=time.monotonic() + 30.0)
                self.assertLess(time.monotonic() - started, 1.5)
        finally:
            b_stop.set()
            bt.join(timeout=2.0)

    def test_read_body_handles_closed_socket_after_first_chunk(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.close()
        response = MagicMock()
        response.getheader.side_effect = {"Content-Length": "5"}.get
        response.isclosed.side_effect = [False, True]
        response.fp.raw._sock = sock
        response.read1.side_effect = [b"hello", b""]
        self.assertEqual(net.read_body(response, 64), b"hello")
