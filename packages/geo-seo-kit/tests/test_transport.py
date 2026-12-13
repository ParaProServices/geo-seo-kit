"""No live requests. All network behavior is exercised with in-memory responses."""

import gzip
import io
import socket
import unittest
from email.message import Message
from unittest.mock import patch

from parapro_aeo import network

URL = "https://schema.org/docs/terms.html"


class Reply(io.BytesIO):
    def __init__(self, body=b"", status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for k, v in headers.items():
            self.headers[k.replace("_", "-")] = v

    def getcode(self):
        return self.status


class TransportTests(unittest.TestCase):
    def test_invalid_url(self):
        for value in (
            "file:///dummy",
            "https://localhost/",
            "https://[::1]/",
            "https://atlas.invalid/%",
            "https://atlas.invalid/a b",
            "https://atlas.invalid:0",
            "http://0x7f.0x0.0x0.0x1/",
            "http://0x7f.0x1/",
            "http://2130706433/",
            "http://0177.0.0.1/",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                network.parse_url(value)

    def test_local_and_reserved_hosts(self):
        with patch.object(socket, "getaddrinfo") as lookup:
            for url in (
                "https://127.0.0.1/",
                "https://atlas.invalid/guide",
                "https://printer.home.arpa/",
                "https://1.0.0.127.in-addr.arpa/",
            ):
                self.assertTrue(network.fetch(url).error)
            lookup.assert_not_called()

    def test_nonpublic_addresses(self):
        for address in (
            "127.0.0.1",
            "0.0.0.0",
            "10.0.0.1",
            "169.254.1.1",
            "100.64.0.1",
            "224.0.0.1",
            "::1",
            "fe80::1",
            "fc00::1",
            "::ffff:127.0.0.1",
            "::ffff:8.8.8.8",
            "64:ff9b::a9fe:a9fe",
            "2002:a9fe:a9fe::1",
            "2001:0::1",
            "198.18.0.1",
            "240.0.0.1",
            "fe80::1%eth0",
            "2001:db8::1",
        ):
            self.assertFalse(network.public_address(address), address)
        self.assertTrue(network.public_address("8.8.8.8"))

    def test_mixed_resolution_rejected_before_connect(self):
        with (
            patch.object(
                socket,
                "getaddrinfo",
                return_value=[
                    (2, 1, 6, "", ("8.8.8.8", 443)),
                    (2, 1, 6, "", ("127.0.0.1", 443)),
                ],
            ),
            patch.object(socket, "socket") as sock,
        ):
            with self.assertRaises(ValueError):
                network.connection(URL, 5)
            sock.assert_not_called()

    def test_single_resolution_pinned_socket(self):
        with (
            patch.object(
                socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]
            ) as dns,
            patch.object(socket, "socket") as sock,
        ):
            conn = network.connection(URL, 5)
            self.assertEqual(conn.host, "schema.org")
            conn._create_connection((conn.host, 443))
            sock.return_value.connect.assert_called_once_with(("8.8.8.8", 443))
            dns.assert_called_once()

    def test_redirect_revalidation(self):
        with patch.object(
            network,
            "get",
            side_effect=[
                Reply(status=302, Location="https://atlas.invalid/guide"),
                ValueError("Reserved hostname"),
            ],
        ) as get:
            result = network.fetch(URL)
            self.assertIn("Reserved hostname", result.error)
            self.assertEqual(get.call_count, 2)
        for dest in (URL, "file:///dummy", URL.replace("https:", "http:")):
            with patch.object(
                network, "get", return_value=Reply(status=302, Location=dest)
            ) as get:
                self.assertTrue(network.fetch(URL).error)
                get.assert_called_once()

    def test_redirect_cap_and_port(self):
        with patch.object(
            network,
            "get",
            side_effect=[Reply(status=301, Location=f"/{i}") for i in range(9)],
        ) as get:
            self.assertIn("Too many redirects", network.fetch(URL).error)
            self.assertEqual(get.call_count, 9)
        with self.assertRaisesRegex(ValueError, "--html-file"):
            network.connection("https://atlas.invalid:9000/", 5)
        with self.assertRaisesRegex(ValueError, "--html-file"):
            network.parse_url("http://localhost:3000/")

    def test_wire_expansion_and_length(self):
        for response in (
            Reply(b"x" * 65),
            Reply(b"short", Content_Length="9"),
            Reply(gzip.compress(b"x" * 200), Content_Encoding="gzip"),
            Reply(Content_Encoding="br"),
        ):
            with (
                patch.object(network, "get", return_value=response),
                patch.object(network, "MAX_BYTES", 64),
            ):
                self.assertTrue(network.fetch(URL).error)
        with patch.object(
            network,
            "get",
            return_value=Reply(gzip.compress(b"ok"), Content_Encoding=" gzip "),
        ):
            result = network.fetch(URL)
            self.assertEqual(result.body, "ok")
            self.assertEqual(len(result.sha256), 64)

    def test_content_length_precheck_and_conflict(self):
        class CountingReply(Reply):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.read_called = False

            def read(self, *args, **kwargs):
                self.read_called = True
                return super().read(*args, **kwargs)

        oversized = CountingReply(b"x" * 100, Content_Length="99999")
        with self.assertRaises(ValueError):
            network.bounded_body(oversized, 64)
        self.assertFalse(oversized.read_called)

        bad_header = CountingReply(b"ok", Content_Length="not-a-number")
        with self.assertRaises(ValueError):
            network.bounded_body(bad_header, 64)
        self.assertFalse(bad_header.read_called)

        conflicting = CountingReply(b"hello", Content_Length="5")
        conflicting.headers["Content-Length"] = "10"
        with self.assertRaises(ValueError):
            network.bounded_body(conflicting, 64)
        self.assertFalse(conflicting.read_called)

    def test_shared_wall_clock_deadline_body_redirects_and_slow_headers(self):
        # K31-01 (a): dribbled body across chunks expires shared monotonic deadline
        class DribbledReply(Reply):
            def __init__(self, clock):
                super().__init__(b"")
                self.clock = clock
                self.reads = 0

            def read(self, n=-1):
                self.reads += 1
                self.clock[0] += 6.0
                return b"x" * 16

        clock = [100.0]
        reply = DribbledReply(clock)
        with (
            patch.object(network.time, "monotonic", side_effect=lambda: clock[0]),
            self.assertRaisesRegex(TimeoutError, "deadline"),
        ):
            network.bounded_body(reply, 1024, deadline=110.0)
        self.assertEqual(reply.reads, 2)

        # K31-01 (b): multi-hop redirect chain shares one deadline
        hop_clock = [200.0]

        def slow_hop(url, timeout=15, deadline=None):
            hop_clock[0] += 6.0
            return Reply(status=302, Location=f"/hop-{int(hop_clock[0])}")

        with (
            patch.object(network.time, "monotonic", side_effect=lambda: hop_clock[0]),
            patch.object(network, "get", side_effect=slow_hop) as mocked_get,
        ):
            res = network.fetch(URL, timeout=10.0)
        self.assertIn("TimeoutError", res.error)
        self.assertLessEqual(mocked_get.call_count, 2)

        # K31-01 (c): slow headers abort active socket via deadline timer
        closed = []

        class SlowSocket:
            def settimeout(self, t):
                pass

            def connect(self, addr):
                pass

            def close(self):
                closed.append(True)

        class FakeConn:
            def __init__(self, sock):
                self.sock = sock

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                # Wait briefly for the short deadline timer to close the socket
                deadline_end = network.time.monotonic() + 1.0
                while not closed and network.time.monotonic() < deadline_end:
                    network.time.sleep(0.01)
                raise OSError("socket closed by deadline timer")

            def close(self):
                pass

        slow_sock = SlowSocket()

        def fake_connection(url, timeout, *, deadline=None, sockets=None):
            if sockets is not None:
                sockets.append(slow_sock)
            return FakeConn(slow_sock)

        with (
            patch.object(network, "connection", side_effect=fake_connection),
            self.assertRaisesRegex(TimeoutError, "deadline"),
        ):
            with network.get(URL, timeout=0.05):
                pass
        self.assertTrue(closed)
