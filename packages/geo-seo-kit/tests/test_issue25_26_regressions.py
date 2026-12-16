"""Regression tests for geo-seo-kit issues #25 (items 1-9) and #26 (lint ROLES currency).

Network tests use a loopback server on 127.0.0.1 only. getaddrinfo and
public_address are patched here, in the test harness, so the real request,
redirect and body code can reach that server. Nothing leaves the host.
"""

import encodings.punycode
import importlib.util
import io
import re
import socket
import sys
import threading
import time
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import brand_audit, lint, network, nextjs_scaffold, schema_audit
from parapro_aeo.network import Response

PACKAGES = Path(__file__).resolve().parents[2]
SITE_VERIFY = PACKAGES / "geo-seo-site-verify" / "aeo_site_setup_verifier.py"
MCP_SRC = PACKAGES / "geo-seo-mcp" / "src"
# The cross-package tests need the monorepo siblings; an sdist of this package alone lacks them.
MONOREPO = SITE_VERIFY.is_file() and (MCP_SRC / "parapro_aeo_mcp" / "network.py").is_file()


def load_site_verify():
    spec = importlib.util.spec_from_file_location("_gsk_site_verify", SITE_VERIFY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_mcp_network():
    if str(MCP_SRC) not in sys.path:
        sys.path.insert(0, str(MCP_SRC))
    from parapro_aeo_mcp import network as mcp_network

    return mcp_network


class Reply(io.BytesIO):
    def __init__(self, body=b"", status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for k, v in headers.items():
            self.headers[k.replace("_", "-")] = v

    def getcode(self):
        return self.status


class LoopbackServer:
    """Minimal raw-socket HTTP server on 127.0.0.1 that records each request."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []
        self.stop = threading.Event()
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
            path = head[0].split(" ")[1]
            headers = {}
            for line in head[1:]:
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
            self.requests.append((path, headers))
            self.handler(self, conn, path)
        except OSError:
            pass
        finally:
            conn.close()

    def drip(self, conn, seconds, interval=0.2):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.stop.is_set():
            conn.sendall(b"a")
            time.sleep(interval)

    def close(self):
        self.stop.set()
        self.srv.close()


def send(conn, status, headers=(), body=b""):
    conn.sendall(
        f"HTTP/1.1 {status}\r\n".encode()
        + b"".join(f"{k}: {v}\r\n".encode() for k, v in headers)
        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )


class LoopbackCase(unittest.TestCase):
    def start(self, handler):
        server = LoopbackServer(handler)
        self.addCleanup(server.close)
        answer = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.port))
        ]
        dns = patch.object(socket, "getaddrinfo", side_effect=lambda *a, **k: answer)
        dns.start()
        self.addCleanup(dns.stop)
        policy = patch.object(network, "public_address", return_value=True)
        policy.start()
        self.addCleanup(policy.stop)
        return server


# --- #25 item 1: brand mention is a word match, not a substring test -----------------


class BrandMentionTests(unittest.TestCase):
    def rate(self, brand, answer):
        report = brand_audit.score_brand_audit(
            brand=brand, answers=[{"prompt": "p", "engine": "e", "answer": answer}]
        )
        return report["engine_summary"][0]["mention_rate_pct"]

    def test_brand_inside_another_word_is_not_a_mention(self):
        self.assertEqual(self.rate("Art", "Cart costs $2.50"), 0.0)

    def test_whole_word_brand_is_still_a_mention(self):
        self.assertEqual(self.rate("Atlas", "Atlas costs $2"), 100.0)
        self.assertEqual(self.rate("Atlas", "Try atlas."), 100.0)
        self.assertEqual(self.rate("Atlas Co.", "We used Atlas Co. last year"), 100.0)
        self.assertEqual(self.rate("C++", "Learn C++ today"), 100.0)
        self.assertEqual(self.rate("Atlas", "Atlases are maps"), 0.0)


# --- #25 item 2: fragment @id refs resolve against the document URL ------------------


class FragmentIdTests(unittest.TestCase):
    def test_fragment_ref_resolves_to_absolute_definition(self):
        report = schema_audit.audit_schema(
            jsonld_blocks=[
                {
                    "@graph": [
                        {"@type": "Thing", "@id": "https://demo.invalid/#org"},
                        {"@type": "Thing", "publisher": {"@id": "#org"}},
                    ]
                }
            ],
            url="https://demo.invalid/",
        )
        self.assertEqual(report["id_graph"]["dangling_refs"], [])

    def test_absolute_ref_resolves_to_fragment_definition(self):
        report = schema_audit.audit_schema(
            jsonld_blocks=[
                {
                    "@graph": [
                        {"@type": "Thing", "@id": "#org"},
                        {
                            "@type": "Thing",
                            "publisher": {"@id": "https://demo.invalid/#org"},
                        },
                    ]
                }
            ],
            url="https://demo.invalid/",
        )
        self.assertEqual(report["id_graph"]["dangling_refs"], [])

    def test_unresolved_fragment_is_still_reported(self):
        report = schema_audit.audit_schema(
            jsonld_blocks=[
                {
                    "@graph": [
                        {"@type": "Thing", "@id": "https://demo.invalid/#org"},
                        {"@type": "Thing", "publisher": {"@id": "#missing"}},
                    ]
                }
            ],
            url="https://demo.invalid/",
        )
        self.assertEqual(report["id_graph"]["dangling_refs"], ["#missing"])
        codes = {(f["code"], f["severity"]) for f in report["findings"]}
        self.assertIn(("schema_dangling_id_ref", "high"), codes)

    def test_slashless_origin_matches_root_path_ids(self):
        # PR #35 Bugbot: `#org` against `https://demo.invalid` resolves to
        # `https://demo.invalid#org`, which names the same node as `/#org`.
        for defined, ref in (
            ("https://demo.invalid/#org", "#org"),
            ("#org", "https://demo.invalid/#org"),
            ("https://demo.invalid#org", "https://demo.invalid/#org"),
        ):
            with self.subTest(defined=defined, ref=ref):
                report = schema_audit.audit_schema(
                    jsonld_blocks=[
                        {
                            "@graph": [
                                {"@type": "Thing", "@id": defined},
                                {"@type": "Thing", "publisher": {"@id": ref}},
                            ]
                        }
                    ],
                    url="https://demo.invalid",
                )
                self.assertEqual(report["id_graph"]["dangling_refs"], [])

    def test_slashless_origin_still_reports_a_missing_fragment(self):
        report = schema_audit.audit_schema(
            jsonld_blocks=[
                {
                    "@graph": [
                        {"@type": "Thing", "@id": "https://demo.invalid/#org"},
                        {"@type": "Thing", "publisher": {"@id": "#missing"}},
                    ]
                }
            ],
            url="https://demo.invalid",
        )
        self.assertEqual(report["id_graph"]["dangling_refs"], ["#missing"])


# --- #25 items 3 and 4: scaffold sitemap dates and htmlLimitedBots literal -----------

SCAFFOLD = dict(
    site_name="Atlas", site_url="https://atlas.example.com", description="Maps."
)
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def sitemap_entries(files):
    return [
        line.strip()
        for line in files["app/sitemap.ts"].splitlines()
        if line.strip().startswith("{ path:")
    ]


class ScaffoldSitemapTests(unittest.TestCase):
    def test_no_hard_coded_date_without_caller_dates(self):
        files = nextjs_scaffold.generate_nextjs_files(
            **SCAFFOLD, routes=["/faq", "/a", "/b", "/c"]
        )
        entries = sitemap_entries(files)
        self.assertEqual(len(entries), 5)
        for entry in entries:
            self.assertNotIn("lastModified", entry)
        self.assertIsNone(DATE_RE.search(files["app/sitemap.ts"]))

    def test_per_route_dates_are_emitted_only_where_supplied(self):
        files = nextjs_scaffold.generate_nextjs_files(
            **SCAFFOLD,
            routes=["/faq", "/a"],
            route_dates={"/faq": "2026-03-04", "/": "2026-02-01"},
        )
        entries = {
            re.search(r'path: "([^"]*)"', e)[1]: e for e in sitemap_entries(files)
        }
        self.assertIn('lastModified: "2026-03-04"', entries["/faq"])
        self.assertIn('lastModified: "2026-02-01"', entries["/"])
        self.assertNotIn("lastModified", entries["/a"])
        self.assertEqual(
            DATE_RE.findall(files["app/sitemap.ts"]), ["2026-02-01", "2026-03-04"]
        )

    def test_invalid_dates_and_unknown_routes_are_refused(self):
        for dates in (
            {"/faq": "March 4"},
            {"/faq": "2026-02-30"},
            {"/nope": "2026-03-04"},
        ):
            with self.subTest(dates=dates), self.assertRaises(ValueError):
                nextjs_scaffold.generate_nextjs_files(
                    **SCAFFOLD, routes=["/faq"], route_dates=dates
                )


@unittest.skipUnless(MONOREPO, "needs the geo-seo-site-verify sibling package")
class ScaffoldHtmlLimitedBotsTests(unittest.TestCase):
    def test_site_verify_can_evaluate_scaffold_literal(self):
        verifier = load_site_verify()
        files = nextjs_scaffold.generate_nextjs_files(**SCAFFOLD)
        literal = re.search(
            r"export const htmlLimitedBots = (.+);",
            files["next.config.htmlLimitedBots.snippet.ts"],
        )[1]
        self.assertEqual(
            re.fullmatch(r"/(.*)/i", literal)[1].split("|"),
            list(nextjs_scaffold.AI_CRAWLERS),
        )
        result = verifier.check_html_limited_bots(literal)
        self.assertEqual(result["state"], "supplied literal")
        shared = [
            b for b in nextjs_scaffold.AI_CRAWLERS if b in result["token_matches"]
        ]
        self.assertTrue(shared)
        for bot in shared:
            self.assertTrue(result["token_matches"][bot], bot)


# --- #25 item 5: README names the pyproject distribution ----------------------------


class ReadmeTests(unittest.TestCase):
    def test_readme_names_the_pyproject_distribution(self):
        root = Path(__file__).resolve().parents[1]
        name = re.search(
            r'^name = "([^"]+)"', (root / "pyproject.toml").read_text("utf-8"), re.M
        )[1]
        readme = (root / "README.md").read_text("utf-8")
        self.assertEqual(name, "geo-seo-kit")
        self.assertNotIn("parapro-aeo-kit", readme)
        self.assertNotIn("Install from PyPI", readme)
        self.assertIn(name, readme)


# --- #25 item 6: the deadline covers header and body reads --------------------------


class DeadlineDripTests(LoopbackCase):
    TIMEOUT = 1.5  # injected via fetch(timeout=...); stands in for DEFAULT_TIMEOUT

    def run_drip(self, handler):
        self.start(handler)
        started = time.monotonic()
        result = network.fetch("http://drip-probe.com/", timeout=self.TIMEOUT)
        elapsed = time.monotonic() - started
        self.assertLess(
            elapsed,
            self.TIMEOUT + 2.0,
            f"returned after {elapsed:.1f}s: {result.error}",
        )
        self.assertIn("TimeoutError", result.error)
        self.assertEqual(result.body, "")

    def test_header_drip_is_bounded_by_the_deadline(self):
        def handler(server, conn, path):
            conn.sendall(b"HTTP/1.1 200 OK\r\nX-Pad: ")
            server.drip(conn, 8)

        self.run_drip(handler)

    def test_body_drip_is_bounded_by_the_deadline(self):
        def handler(server, conn, path):
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 1000\r\n\r\n"
            )
            server.drip(conn, 8)

        self.run_drip(handler)

    def test_prompt_response_still_succeeds(self):
        self.start(
            lambda server, conn, path: send(
                conn, "200 OK", [("Content-Type", "text/html")], b"<p>ok</p>"
            )
        )
        result = network.fetch("http://drip-probe.com/", timeout=self.TIMEOUT)
        self.assertEqual(
            (result.error, result.body, result.status), ("", "<p>ok</p>", 200)
        )


# --- #25 item 7: charset allowlist ---------------------------------------------------

URL = "https://schema.org/docs/terms.html"


class CharsetTests(unittest.TestCase):
    def test_unlisted_charset_is_rejected_without_decoding(self):
        reply = Reply(b"a" * 1000, Content_Type="text/html; charset=punycode")
        with (
            patch.object(network, "get", return_value=reply),
            patch.object(
                encodings.punycode,
                "punycode_decode",
                wraps=encodings.punycode.punycode_decode,
            ) as decoder,
        ):
            result = network.fetch(URL)
        decoder.assert_not_called()
        self.assertIn("charset", result.error)
        self.assertEqual(result.body, "")

    def test_listed_charsets_still_decode(self):
        for charset, raw, text in (
            ("utf-8", "café".encode(), "café"),
            ("UTF-8", b"\xef\xbb\xbfok", "ok"),
            ("utf-8-sig", b"\xef\xbb\xbfok", "ok"),
            ("us-ascii", b"ok", "ok"),
            ("ascii", b"ok", "ok"),
            ("iso-8859-1", b"caf\xe9", "café"),
            ("latin-1", b"caf\xe9", "café"),
            ("windows-1252", b"\x93q\x94", "“q”"),
            ("Shift_JIS", "日本".encode("shift_jis"), "日本"),
            ("gb18030", "中文".encode("gb18030"), "中文"),
            ("windows-1251", "мир".encode("cp1251"), "мир"),
            (None, b"\xef\xbb\xbfok", "ok"),
        ):
            content_type = "text/html" + (f"; charset={charset}" if charset else "")
            with (
                self.subTest(charset=charset),
                patch.object(
                    network, "get", return_value=Reply(raw, Content_Type=content_type)
                ),
            ):
                result = network.fetch(URL)
                self.assertEqual((result.error, result.body), ("", text))

    def test_unknown_charset_name_is_rejected(self):
        with patch.object(
            network,
            "get",
            return_value=Reply(b"ok", Content_Type="text/html; charset=x-no-such"),
        ):
            result = network.fetch(URL)
        self.assertTrue(result.error)
        self.assertEqual(result.body, "")


# --- #25 item 8: address policy agrees across kit, MCP and site-verify ---------------

ADDRESS_TABLE = {
    "8.8.8.8": True,
    "1.1.1.1": True,
    "2001:4860:4860::8888": True,
    "2606:4700:4700::1111": True,
    "168.63.129.16": False,
    "127.0.0.1": False,
    "0.0.0.0": False,
    "10.0.0.1": False,
    "172.16.0.1": False,
    "192.168.1.1": False,
    "169.254.169.254": False,
    "100.64.0.1": False,
    "192.0.0.1": False,
    "192.0.0.9": False,
    "198.18.0.1": False,
    "224.0.0.1": False,
    "240.0.0.1": False,
    "255.255.255.255": False,
    "::": False,
    "::1": False,
    "fe80::1": False,
    "fe80::1%eth0": False,
    "fc00::1": False,
    "::ffff:127.0.0.1": False,
    "::ffff:8.8.8.8": False,
    "64:ff9b::a9fe:a9fe": False,
    "2002:a9fe:a9fe::1": False,
    "2001:0::1": False,
    "2001:db8::1": False,
    "3fff::1": False,
}


class AddressPolicyTests(unittest.TestCase):
    def test_kit_denies_azure_wireserver(self):
        self.assertFalse(network.public_address("168.63.129.16"))

    @unittest.skipUnless(MONOREPO, "needs the geo-seo-mcp and geo-seo-site-verify sibling packages")
    def test_kit_mcp_and_site_verify_agree_on_shared_table(self):
        verifier = load_site_verify()
        mcp_network = load_mcp_network()

        def mcp_public(address):
            try:
                mcp_network.public_ip(address)
            except ValueError:
                return False
            return True

        for address, expected in ADDRESS_TABLE.items():
            with self.subTest(address=address):
                self.assertEqual(
                    (
                        network.public_address(address),
                        mcp_public(address),
                        verifier.public_ip(address),
                    ),
                    (expected, expected, expected),
                )


# --- #25 item 9: only Accept* extra headers cross to another host --------------------


class CrossHostHeaderTests(LoopbackCase):
    EXTRA = {"X-Secret": "token", "Cookie": "session=probe", "Accept-Language": "fr"}

    def handler(self, server, conn, path):
        if path == "/redir-other":
            send(conn, "302 Found", [("Location", "http://second-probe.com/landing")])
        elif path == "/redir-same":
            send(conn, "302 Found", [("Location", "/landing")])
        else:
            send(conn, "200 OK", [("Content-Type", "text/html")], b"ok")

    def test_cross_host_redirect_drops_non_accept_headers(self):
        server = self.start(self.handler)
        result = network.fetch(
            "http://first-probe.com/redir-other", extra_headers=self.EXTRA
        )
        self.assertEqual(result.error, "")
        (path1, first), (path2, second) = server.requests
        self.assertEqual(
            (path1, first["host"], path2, second["host"]),
            ("/redir-other", "first-probe.com", "/landing", "second-probe.com"),
        )
        self.assertEqual(
            (first["x-secret"], first["cookie"]), ("token", "session=probe")
        )
        self.assertNotIn("x-secret", second)
        self.assertNotIn("cookie", second)
        self.assertEqual(second["accept-language"], "fr")

    def test_same_host_redirect_keeps_extra_headers(self):
        server = self.start(self.handler)
        result = network.fetch(
            "http://first-probe.com/redir-same", extra_headers=self.EXTRA
        )
        self.assertEqual(result.error, "")
        self.assertEqual(
            [h.get("cookie") for _, h in server.requests], ["session=probe"] * 2
        )
        self.assertEqual([h.get("x-secret") for _, h in server.requests], ["token"] * 2)


# --- #26: lint ROLES covers every scaffold crawler -----------------------------------


class LintRolesTests(unittest.TestCase):
    def test_new_tokens_have_a_role_and_a_policy_line(self):
        for token in ("Claude-SearchBot", "Claude-User", "Perplexity-User"):
            with self.subTest(token=token):
                self.assertIn(token, lint.ROLES)
                self.assertTrue(lint.ROLES[token])
                page = {"final_url": URL, "findings": []}
                lint.policy(
                    page,
                    Response(
                        URL,
                        f"User-agent: {token}\nDisallow: /\n",
                        [{"url": URL, "status": 200}],
                    ),
                )
                row = page["policy"]["agents"][token]
                self.assertEqual(
                    (row["decision"], row["group"]), ("disallow", token.lower())
                )
                self.assertEqual(
                    page["policy"]["agents"]["Googlebot"]["decision"], "allow"
                )

    def test_user_block_message_names_the_blocked_agent(self):
        # PR #35 Bugbot: V12.user_block said "ChatGPT-User" for every user-request agent.
        for token in ("ChatGPT-User", "Claude-User", "Perplexity-User"):
            with self.subTest(token=token):
                page = {"final_url": URL, "findings": []}
                lint.policy(
                    page,
                    Response(
                        URL,
                        f"User-agent: {token}\nDisallow: /\n",
                        [{"url": URL, "status": 200}],
                    ),
                )
                messages = [
                    f["message"] if isinstance(f, dict) else str(f)
                    for f in page["findings"]
                    if "V12.user_block" in str(f)
                ]
                self.assertEqual(len(messages), 1, page["findings"])
                self.assertIn(token, messages[0])
                others = {"ChatGPT-User", "Claude-User", "Perplexity-User"} - {token}
                for other in others:
                    self.assertNotIn(other, messages[0])

    def test_every_scaffold_crawler_has_a_lint_role(self):
        missing = [b for b in nextjs_scaffold.AI_CRAWLERS if b not in lint.ROLES]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
