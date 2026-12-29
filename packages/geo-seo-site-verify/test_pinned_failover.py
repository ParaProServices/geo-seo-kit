"""Exercise the public connector without resolving names or opening sockets."""

import socket
import ssl
import unittest
from unittest.mock import MagicMock, call, patch

import aeo_site_setup_verifier as v


HOST = "example.invalid"
IPV4 = "8.8.8.8"
IPV6 = "2606:4700:4700::1111"


def answer(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    addr = (ip, 443, 0, 0) if family == socket.AF_INET6 else (ip, 443)
    return family, socket.SOCK_STREAM, 6, "", addr


class PinnedFailover(unittest.TestCase):
    def setUp(self):
        self.conn = v.PinnedHTTPS(HOST, deadline=109.0)
        self.now = 100.0
        self.enterContext(patch.object(v.time, "monotonic", side_effect=lambda: self.now))
        self.lookup = self.enterContext(patch.object(socket, "getaddrinfo"))
        self.lookup.return_value = [answer(IPV6), answer(IPV4)]
        self.socket = self.enterContext(patch.object(socket, "socket"))
        self.raw = [MagicMock() for _ in range(3)]
        for sock in self.raw:
            sock.__enter__.return_value = sock
        self.socket.side_effect = self.raw
        self.ctx = self.enterContext(patch.object(ssl, "create_default_context")).return_value

    def test_refusal_then_timeout_then_ipv6_uses_one_answer_set_and_tls_name(self):
        self.lookup.return_value += [answer(IPV4), answer("1.1.1.1")]
        self.raw[0].connect.side_effect = ConnectionRefusedError

        def time_out(_address):
            self.now += self.raw[1].settimeout.call_args.args[0]
            raise TimeoutError

        self.raw[1].connect.side_effect = time_out
        self.conn.connect()
        self.lookup.assert_called_once_with(HOST + ".", 443, type=socket.SOCK_STREAM)
        self.assertEqual(self.socket.call_args_list, [
            call(socket.AF_INET, socket.SOCK_STREAM),
            call(socket.AF_INET, socket.SOCK_STREAM),
            call(socket.AF_INET6, socket.SOCK_STREAM),
        ])
        for sock, ip, timeout in zip(self.raw, [IPV4, "1.1.1.1", IPV6], [3, 4.5, 4.5]):
            sock.connect.assert_called_once_with((ip, 443))
            self.assertEqual(sock.settimeout.call_args_list[0], call(timeout))
            sock.__exit__.assert_called_once()
        self.ctx.wrap_socket.assert_called_once_with(self.raw[2], server_hostname=HOST)
        self.assertIs(self.conn.sock, self.ctx.wrap_socket.return_value)
        self.conn.sock.settimeout.assert_called_once_with(4.5)

    def test_stalled_handshake_leaves_time_for_ipv6_and_restores_the_request_deadline(self):
        def connect(_address):
            self.now += 1.0

        def handshake(raw, *, server_hostname):
            self.assertEqual(server_hostname, HOST)
            if raw is self.raw[0]:
                self.now += raw.settimeout.call_args.args[0]
                raise TimeoutError
            return self.ctx.wrap_socket.return_value

        self.raw[0].connect.side_effect = connect
        self.ctx.wrap_socket.side_effect = handshake
        self.conn.connect()
        self.assertEqual(self.raw[0].settimeout.call_args_list, [call(4.5), call(3.5)])
        self.raw[0].__exit__.assert_called_once()
        self.raw[1].connect.assert_called_once_with((IPV6, 443))
        self.assertEqual(self.ctx.wrap_socket.call_count, 2)
        self.conn.sock.settimeout.assert_called_once_with(4.5)
        self.lookup.assert_called_once()

    def test_no_retry_after_success_or_tls_verification_failure(self):
        self.ctx.wrap_socket.side_effect = ssl.SSLCertVerificationError
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.conn.connect()
        self.assertIsNone(self.conn.sock)
        self.socket.assert_called_once()
        self.raw[0].__exit__.assert_called_once()
        self.ctx.wrap_socket.side_effect = None
        self.conn.connect()
        self.assertEqual(self.socket.call_count, 2)
        self.raw[1].connect.assert_called_once_with((IPV4, 443))
        self.assertEqual(self.lookup.call_count, 2)

    def test_mixed_invalid_or_empty_answers_fail_before_connect(self):
        for records in ([], [answer("::1")], [answer("bad")],
                        [answer(IPV4), answer(IPV6), answer("10.0.0.1")],
                        [answer(IPV4), answer(IPV6 + "%2")]):
            with self.subTest(records=records), self.assertRaises(v.Refused):
                self.lookup.return_value = records
                self.conn.connect()
        self.socket.assert_not_called()

    def test_ipv6_only_and_last_connection_error(self):
        self.lookup.return_value = [answer(IPV6), answer("2606:4700:4700::1001")]
        self.raw[0].connect.side_effect = TimeoutError
        self.raw[1].connect.side_effect = ConnectionRefusedError
        with self.assertRaises(ConnectionRefusedError):
            self.conn.connect()
        self.assertEqual(self.socket.call_count, 2)
        self.ctx.wrap_socket.assert_not_called()
        self.assertIsNone(self.conn.sock)

    def test_expired_deadline_prevents_next_attempt(self):
        def expire(_address):
            self.now = 109.0
            raise ConnectionRefusedError

        self.raw[0].connect.side_effect = expire
        with self.assertRaisesRegex(TimeoutError, "time budget"):
            self.conn.connect()
        self.socket.assert_called_once()
        self.ctx.wrap_socket.assert_not_called()
        with self.assertRaises(TimeoutError):
            self.conn.connect()
        self.lookup.assert_called_once()

    def test_expiry_during_handshake_closes_wrapped_socket(self):
        def complete_late(*_args, **_kwargs):
            self.now = 110.0
            return self.ctx.wrap_socket.return_value

        self.ctx.wrap_socket.side_effect = complete_late
        with self.assertRaises(TimeoutError):
            self.conn.connect()
        self.ctx.wrap_socket.return_value.close.assert_called_once_with()
        self.assertIsNone(self.conn.sock)
