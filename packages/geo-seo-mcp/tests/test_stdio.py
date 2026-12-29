import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from parapro_aeo.common import DeadlineExceededError

from parapro_aeo_mcp.__main__ import MAX_MESSAGE, Session, serve

ROOT = Path(__file__).resolve().parents[1]
SOURCE = os.pathsep.join(str(p / "src") for p in (ROOT, ROOT.parent / "geo-seo-kit"))
PARAMS = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "1.0"},
}
EXPECTED = {
    "aeo_audit_serp_ctr",
    "aeo_audit_conversion_readiness",
    "aeo_audit_web_credibility",
    "aeo_audit_buyer_panel",
    "aeo_analyze_cohort_retention",
    "aeo_analyze_backlink_gap",
    "aeo_audit_render",
    "aeo_analyze_bing_ai",
    "aeo_analyze_gsc_genai",
    "aeo_analyze_template_uniqueness",
    "aeo_lint_html",
    "aeo_lint_url",
    "aeo_check_brand_claims",
    "aeo_audit_llm_accuracy",
    "aeo_check_source_freshness",
    "aeo_score_brand_audit",
    "aeo_mine_gsc_queries",
    "aeo_analyze_bot_logs",
    "aeo_attribute_ai_traffic",
    "aeo_analyze_link_graph",
    "aeo_join_gsc_ai",
    "aeo_diff_brand_audits",
    "aeo_prioritize_findings",
    "aeo_check_md_parity",
    "aeo_audit_schema",
    "aeo_analyze_fanout",
    "aeo_audit_freshness_integrity",
    "aeo_classify_gsc_delta",
    "aeo_trace_wrong_claims",
    "aeo_compare_surfaces",
    "aeo_audit_dead_cited_urls",
    "aeo_audit_entity_profiles",
    "aeo_evaluate_publish_watch",
    "aeo_compute_seo_scoreboard",
    "aeo_audit_semantic_clusters",
    "aeo_summarize_visibility_history",
}


def request(method, rid=1, **params):
    return {"jsonrpc": "2.0", "method": method, "id": rid, "params": params}


READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def exchange(raw):
    sink = io.BytesIO()
    serve(io.BytesIO(raw), sink)
    return sink.getvalue()


def frame(body, framed):
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body if framed else body + b"\n"


class Boundaries(unittest.TestCase):
    def rpc(self, message, framed, size=None):
        def pack(obj):
            return frame(json.dumps(obj, ensure_ascii=False).encode(), framed)

        body = json.dumps(message, ensure_ascii=False).encode()
        wire = exchange(pack(request("initialize", **PARAMS)) + pack(READY)
                        + frame(body.ljust(size or 0), framed))
        if framed:
            header, rest = wire.split(b"\r\n\r\n", 1)
            reply = rest[int(header.split(b":")[1]):]
            _, data = reply.split(b"\r\n\r\n", 1)
        else:
            _, reply = wire.split(b"\n", 1)
            data = reply[:-1]
        self.assertEqual(reply, frame(data, framed))
        return json.loads(data), len(reply)

    def test_inbound_and_id(self):
        for framed in (False, True):
            self.assertIn("result", self.rpc(request("ping"), framed, 4_194_304)[0])
            self.assertEqual(-32700, self.rpc(request("ping"), framed, 4_194_305)[0]["error"]["code"])
            for rid in ("é" * 128, "猫" * 85 + "a", 10**255):
                self.assertEqual(rid, self.rpc(request("ping", rid), framed)[0]["id"])
            for rid in ("é" * 128 + "a", "x" * 257, 10**256):
                reply, _ = self.rpc(request("ping", rid), framed)
                self.assertIsNone(reply["id"])
                self.assertEqual(-32600, reply["error"]["code"])

    def test_exact_outbound_and_deadline(self):
        req = request("tools/call", 7, name="aeo_lint_html", arguments={"html": "test"})
        for framed in (False, True):
            with patch("parapro_aeo_mcp.__main__.call") as handler:
                # Both the probe and the target use seven digits in the length header.
                handler.return_value = "x" * 1_000_000
                _, probe = self.rpc(req, framed)
                handler.return_value += "x" * (2_097_152 - probe)
                reply, size = self.rpc(req, framed)
                self.assertEqual(2_097_152, size)
                self.assertFalse(reply["result"]["isError"])
                handler.return_value += "x"
                reply, _ = self.rpc(req, framed)
                self.assertEqual(-32000, reply["error"]["code"])
                self.assertEqual(7, reply["id"])
                handler.side_effect = DeadlineExceededError("expired")
                reply, _ = self.rpc(req, framed)
                self.assertTrue(reply["result"]["isError"])
                self.assertIn("DeadlineExceededError", reply["result"]["content"][0]["text"])

    def test_ctr_worst_case_complete_frame(self):
        rid = "\x01" * 256
        self.assertEqual(1536, len(json.dumps(rid)) - 2)
        rows = [dict(url=f"https://example.com/{i}/" + "猫" * 900,
                     clicks=1, impressions=1000, position=1) for i in range(500)]
        for framed in (False, True):
            req = request("tools/call", rid, name="aeo_audit_serp_ctr", arguments={"rows": rows})
            reply, size = self.rpc(req, framed)
            self.assertEqual(rid, reply["id"])
            self.assertLessEqual(size, 2_000_000)
            self.assertFalse(reply["result"]["isError"])
            page = json.loads(reply["result"]["content"][0]["text"])["pagination"]
            self.assertTrue(page["byte_capped"])
            self.assertEqual(page["returned_rows"], page["next_offset"])
            self.assertGreater(page["next_offset"], 0)


class Protocol(unittest.TestCase):
    def test_malformed_and_recovery(self):
        for bad, code in [
            (b"{", -32700),
            (b"\xff", -32700),
            (b"NaN", -32700),
            (b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', -32700),
            (b'{"jsonrpc":"2.0","id":1,"method":"ping","method":"tools/list"}', -32700),
            (b'{"a":' * 3000 + b"1" + b"}" * 3000, -32700),
            (b"null", -32600),
            (b"[]", -32600),
            (b"{}", -32600),
            (b'{"jsonrpc":"2.0","id":false,"method":"ping"}', -32600),
            (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600),
            (b'{"jsonrpc":"2.0","id":1.5,"method":"ping"}', -32600),
            (b'{"jsonrpc":"2.0","id":[],"method":"ping"}', -32600),
            (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', -32602),
        ]:
            with self.subTest(bad=bad):
                lines = exchange(
                    bad + b"\n" + json.dumps(request("ping", 0)).encode() + b"\n"
                ).splitlines()
                self.assertEqual(len(lines), 2)
                self.assertEqual(json.loads(lines[0])["error"]["code"], code)
                self.assertEqual(json.loads(lines[1]), {"jsonrpc": "2.0", "id": 0, "result": {}})

    def test_limits_and_framing_errors(self):
        for frame in (
            b"Content-Length: -1\r\n\r\n",
            b"Content-Length: 5\n\n{}",
            b"Content-Length: 2\nContent-Length: 4\n\n{}",
            b"Content-Length: 99999999\n\n",
        ):
            out = exchange(frame)
            head, body = out.split(b"\r\n\r\n")
            self.assertEqual(head, f"Content-Length: {len(body)}".encode())
            self.assertEqual(json.loads(body)["error"]["code"], -32700)
        self.assertEqual(json.loads(exchange(b"x" * (MAX_MESSAGE + 1)))["error"]["code"], -32700)

    def test_max_message_exact_boundaries(self):
        base = json.dumps(request("ping", 1)).encode()
        pad = b" " * (MAX_MESSAGE - len(base))
        exact_payload = base + pad
        self.assertEqual(len(exact_payload), MAX_MESSAGE)

        # NDJSON: exact MAX_MESSAGE payload bytes + LF or CRLF delimiter must succeed.
        for delim in (b"\n", b"\r\n"):
            with self.subTest(mode="ndjson_exact", delim=delim):
                resp = json.loads(exchange(exact_payload + delim))
                self.assertEqual(resp, {"jsonrpc": "2.0", "id": 1, "result": {}})

        # NDJSON: MAX_MESSAGE + 1 payload bytes + LF must fail with parse error (-32700).
        over_payload = exact_payload + b" "
        self.assertEqual(len(over_payload), MAX_MESSAGE + 1)
        self.assertEqual(json.loads(exchange(over_payload + b"\n"))["error"]["code"], -32700)

        # Content-Length: exact MAX_MESSAGE bytes must succeed; MAX_MESSAGE + 1 must fail.
        cl_exact = f"Content-Length: {len(exact_payload)}\r\n\r\n".encode() + exact_payload
        head, body = exchange(cl_exact).split(b"\r\n\r\n")
        self.assertEqual(head, f"Content-Length: {len(body)}".encode())
        self.assertEqual(json.loads(body), {"jsonrpc": "2.0", "id": 1, "result": {}})

        cl_over = f"Content-Length: {len(over_payload)}\r\n\r\n".encode() + over_payload
        _, over_body = exchange(cl_over).split(b"\r\n\r\n")
        self.assertEqual(json.loads(over_body)["error"]["code"], -32700)

    def test_lifecycle_and_errors(self):
        session = Session()
        handle = session.handle
        self.assertIsNone(handle(READY))
        self.assertEqual(handle(request("tools/list"))["error"]["code"], -32002)
        self.assertEqual(handle(request("unknown"))["error"]["code"], -32601)
        self.assertEqual(handle(request("initialize"))["error"]["code"], -32602)
        init = handle(request("initialize", **{**PARAMS, "protocolVersion": "unknown"}))
        self.assertEqual(init["result"]["protocolVersion"], PARAMS["protocolVersion"])
        self.assertEqual(handle(request("tools/list"))["error"]["code"], -32002)
        self.assertIsNone(handle(READY))
        self.assertIsNone(handle({"jsonrpc": "2.0", "method": "ignored"}))
        self.assertEqual(handle(request("initialize", **PARAMS))["error"]["code"], -32600)
        self.assertEqual(handle(request("tools/call", name="aeo.lint"))["error"]["code"], -32602)
        self.assertEqual(handle(request("tools/list", cursor="bad"))["error"]["code"], -32602)
        for args in (
            {},
            {"html": 4},
            {"html": "hi", "extra": True},
            {"html": "<h1>ok</h1>", "canonical_url": "https://example.invalid/\n"},
        ):
            self.assertTrue(
                handle(request("tools/call", name="aeo_lint_html", arguments=args))["result"][
                    "isError"
                ]
            )
        self.assertTrue(
            handle(
                request(
                    "tools/call",
                    name="aeo_check_source_freshness",
                    arguments={
                        "url": "https://example.invalid/",
                        "prior": {"sha256": "a" * 64 + "\n"},
                    },
                )
            )["result"]["isError"]
        )
        self.assertIsNone(handle({"jsonrpc": "2.0", "id": 9, "result": {}}))
        self.assertEqual(exchange(b'{"jsonrpc":"2.0","method":"notifications/unknown"}\n'), b"")

    def test_nonfinite_float_overflow_and_cli_usage(self):
        # 1e400 is valid JSON; tools/call must reply with the request id and tool isError=True
        # rather than dropping the id with -32700 Parse error, and subsequent requests must work.
        stream = b"".join(
            [
                b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}\n',
                b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
                b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"aeo_diff_brand_audits","arguments":{"baseline_prompts":[{"prompt":"p","engine":"e","mention_rate_pct":10}],"current_prompts":[{"prompt":"p","engine":"e","mention_rate_pct":20}],"min_delta_pct":1e400}}}\n',
                b'{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"aeo_audit_schema","arguments":{"jsonld":{"@context":"https://schema.org","@type":"Thing","x":1e400}}}}\n',
                b'{"jsonrpc":"2.0","id":9,"method":"tools/list","params":{}}\n',
            ]
        )
        replies = [json.loads(line) for line in exchange(stream).splitlines()]
        by_id = {r.get("id"): r for r in replies}
        self.assertIn(7, by_id)
        self.assertTrue(by_id[7]["result"]["isError"])
        self.assertIn("Non-finite number", by_id[7]["result"]["content"][0]["text"])
        self.assertIn(8, by_id)
        self.assertTrue(by_id[8]["result"]["isError"])
        self.assertIn("arguments.jsonld", by_id[8]["result"]["content"][0]["text"])
        self.assertIn(9, by_id)
        self.assertIn("tools", by_id[9]["result"])

        from contextlib import redirect_stderr
        from parapro_aeo_mcp.__main__ import main as cli_main

        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            cli_main(["--unknown"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("Usage: geo-seo-mcp", err.getvalue())
        self.assertNotIn("parapro-aeo-mcp", err.getvalue())

    def test_astra_r5_blockers_return_tool_error_never_internal_error(self):
        # B1: all 4 malformed nested fanout payloads must return tool isError=True (never -32603)
        # B2: malformed HTML in aeo_audit_schema & aeo_check_md_parity must return tool isError=True (never -32603)
        # NIT 4: aggregate revenue overflow (2 x 1e308) must return tool isError=True (never serialization error)
        calls = [
            (10, "aeo_analyze_fanout", {"traces": {"output": [{"type": "message", "content": 1}]}}),
            (
                11,
                "aeo_analyze_fanout",
                {"traces": {"output": [{"type": "message", "content": [{"type": "text", "annotations": True}]}]}},
            ),
            (12, "aeo_analyze_fanout", {"traces": {"messages": [{"author": "user"}]}}),
            (13, "aeo_analyze_fanout", {"traces": {"mapping": {"a": {"message": {"author": "user"}}}}}),
            (14, "aeo_audit_schema", {"html": "<![unknown]>"}),
            (15, "aeo_check_md_parity", {"html": "<![unknown]>", "markdown": "test"}),
            (
                16,
                "aeo_attribute_ai_traffic",
                {
                    "referrals": [{"engine": "chatgpt", "conversions": 1, "revenue_usd": 1.0}],
                    "self_reported": [
                        {"engine": "claude", "conversions": 1, "revenue_usd": 1e308},
                        {"engine": "claude", "conversions": 1, "revenue_usd": 1e308},
                    ],
                },
            ),
        ]
        from html.parser import HTMLParser
        from unittest.mock import patch

        lines = [
            json.dumps(request("initialize", 1, **PARAMS)).encode() + b"\n",
            json.dumps(READY).encode() + b"\n",
        ]
        for rid, name, args in calls:
            lines.append(json.dumps(request("tools/call", rid, name=name, arguments=args)).encode() + b"\n")
        with patch.object(
            HTMLParser,
            "feed",
            side_effect=AssertionError("unknown status keyword 'unknown' in marked section"),
        ):
            replies = [json.loads(line) for line in exchange(b"".join(lines)).splitlines()]
        by_id = {r.get("id"): r for r in replies}
        for rid, name, _ in calls:
            with self.subTest(rid=rid, name=name):
                self.assertIn(rid, by_id)
                self.assertNotIn("error", by_id[rid], by_id[rid])
                self.assertTrue(by_id[rid]["result"]["isError"], by_id[rid])
        for rid in (10, 11, 12, 13):
            self.assertIn("Trace #1", by_id[rid]["result"]["content"][0]["text"])


class LivePipes(unittest.TestCase):
    def exercise(self, framed):
        with subprocess.Popen(
            [sys.executable, "-B", "-m", "parapro_aeo_mcp"],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": SOURCE},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as process:
            watchdog = threading.Timer(10, process.kill)
            watchdog.start()
            try:

                def send(message):
                    body = json.dumps(message, ensure_ascii=False).encode()
                    if framed:
                        head = (
                            f"Content-Length: {len(body)}\r\nContent-Type: application/json\r\n\r\n"
                        )
                        process.stdin.write(head.encode() + body)
                    else:
                        process.stdin.write(body + b"\n")
                    process.stdin.flush()
                    if "id" not in message:
                        return
                    if framed:
                        line = process.stdout.readline()
                        self.assertRegex(line, rb"^Content-Length: \d+\r\n$")
                        self.assertEqual(process.stdout.readline(), b"\r\n")
                        data = process.stdout.read(int(line.split(b":")[1]))
                    else:
                        data = process.stdout.readline()
                        self.assertTrue(data.endswith(b"\n"))
                    response = json.loads(data)
                    self.assertEqual(response["jsonrpc"], "2.0")
                    self.assertEqual(response["id"], message["id"])
                    return response["result"]

                init = send(request("initialize", **PARAMS))
                self.assertEqual(init["protocolVersion"], PARAMS["protocolVersion"])
                self.assertIn("tools", init["capabilities"])
                send(READY)
                self.assertEqual(send(request("ping", "alive")), {})
                listed = send(request("tools/list", 2))
                self.assertEqual({t["name"] for t in listed["tools"]}, EXPECTED)
                result = send(
                    request(
                        "tools/call",
                        3,
                        name="aeo_lint_html",
                        arguments={"html": "<h1>Résumé</h1>\n<p>Café</p>"},
                    )
                )
                self.assertFalse(result["isError"])
                self.assertEqual(json.loads(result["content"][0]["text"])["ssr_words"], 2)
                # R12-H4. A search field outside main still belongs to the target form.
                html = ('<header><input type="search" form="dest"></header>'
                        '<main><form id="dest" action="/signup"></form>'
                        '<button type="submit" form="dest">Get Started</button></main>')
                cro = send(request("tools/call", 5, name="aeo_audit_conversion_readiness",
                                   arguments={"pages": [{"url": "https://example.com/", "html": html}]}))
                self.assertFalse(cro["isError"])
                self.assertFalse(json.loads(cro["content"][0]["text"])["pages"][0]["has_primary_cta"])
                blocked = send(
                    request(
                        "tools/call",
                        4,
                        name="aeo_lint_url",
                        arguments={"url": "https://127.0.0.1/"},
                    )
                )
                self.assertTrue(blocked["isError"])
                process.stdin.close()
                self.assertEqual(process.wait(timeout=5), 0)
                self.assertEqual(process.stdout.read(), b"")
                self.assertEqual(process.stderr.read(), b"")
            finally:
                watchdog.cancel()
                if process.poll() is None:
                    process.kill()

    def test_newline_stdio(self):
        self.exercise(False)

    def test_content_length_stdio(self):
        self.exercise(True)

    def test_cli_flags(self):
        env = {**os.environ, "PYTHONPATH": SOURCE}
        for flag, expected in (
            ("--version", "geo-seo-mcp"),
            ("--help", "Usage:"),
            ("--self-test", "OK 36 tools"),
        ):
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "parapro_aeo_mcp", flag],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(expected, proc.stdout)
        bad = subprocess.run(
            [sys.executable, "-B", "-m", "parapro_aeo_mcp", "--bogus"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(bad.returncode, 2)
        self.assertIn("Usage:", bad.stderr)
