"""Privacy checks for both the Python sanitizer and the generated JavaScript."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import quote

from parapro_aeo import snippet_telemetry as telemetry
from parapro_aeo.contract_validator import validate_artifact


SENSITIVE_TELEMETRY_MATRIX_INPUTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("astra_bang_ssn", "123!45!6789", ("123!45!6789", "123-45-6789", "123456789", "6789")),
    (
        "astra_bang_intl_phone",
        "44!20!7946!0958",
        ("44!20!7946!0958", "44 20 7946 0958", "442079460958", "7946", "0958"),
    ),
    ("fable_h1_invis_ssn", "123\u2063-45-6789", ("123-45-6789", "123456789", "6789", "\u2063")),
    ("fable_h1_endash_ssn", "123\u201345\u20136789", ("123-45-6789", "123456789", "6789", "\u2013")),
    ("fable_h1_endash_phone", "555\u2013123\u20134567", ("555-123-4567", "5551234567", "4567", "\u2013")),
    ("fable_h1_intl_plus_phone", "+44 20 7946 0958", ("44 20 7946 0958", "442079460958", "7946", "0958")),
    ("fable_h1_paren_phone", "(555)123-4567", ("(555)123-4567", "555)123-4567", "5551234567", "555", "4567")),
    (
        "fable_h1_invis_email",
        "visitor\u2063@example.org",
        ("visitor@example.org", "visitorexample.org", "visitor", "example.org", "\u2063"),
    ),
    ("astra_call_intl_phone", "Call 44 20 7946 0958", ("44 20 7946 0958", "442079460958", "7946", "0958")),
    (
        "r3_plain_email",
        "visitor@example.org",
        ("visitor@example.org", "visitorexample.org", "visitor", "example.org"),
    ),
    (
        "r3_triple_encoded_email",
        "visitor%252540example.org",
        ("visitor@example.org", "visitorexample.org", "visitor%40example.org", "visitor", "example.org"),
    ),
    (
        "r3_zwsp_fullwidth_email",
        "visitor\u200b\uff20example.org",
        ("visitor@example.org", "visitorexample.org", "visitor", "example.org", "\u200b", "\uff20"),
    ),
    ("r3_boundary_free_ssn", "account123-45-6789", ("123-45-6789", "123456789", "6789")),
    ("r3_spaced_ssn", "123 45 6789", ("123 45 6789", "123-45-6789", "123456789", "6789")),
    ("r3_dotted_ssn", "123.45.6789", ("123.45.6789", "123456789", "6789")),
    ("r3_boundary_free_digits", "customer_123456789", ("123456789", "456789")),
    ("r3_uuid", "550e8400-e29b-41d4-a716-446655440000", ("550e8400", "446655440000", "a716")),
    ("r3_prefixed_secret", "sk_live_secret123456", ("sk_live", "secret123456", "123456")),
    ("r3_mixed_alnum_token", "aB3dE6gH9jK2mN5pQ8rS", ("aB3dE6gH9jK2mN5pQ8rS", "aB3dE6", "mN5pQ8rS")),
    (
        "r3_jwt_token",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig999",
        ("eyJhbGci", "eyJzdWIi", "sig999"),
    ),
    ("r6_bracket_ssn", "123[45]6789", ("123[45]6789", "123456789", "6789")),
    ("r6_rbracket_ssn", "123]45]6789", ("123]45]6789", "123456789", "6789")),
    ("r6_bracket_phone", "555[123]4567", ("555[123]4567", "5551234567", "4567")),
    ("r6_bracket_intl_phone", "44[20]7946[0958]", ("44[20]7946[0958]", "442079460958", "7946", "0958")),
    ("r6_mixed_dash_bracket_ssn", "123-45[6789", ("123-45[6789", "123456789", "6789")),
    ("r6_brace_ssn", "123{45}6789", ("123{45}6789", "123456789", "6789")),
    ("r6_invalid_calendar_date", "2026-19-39", ("2026-19-39", "20261939", "19-39")),
    (
        "r6_arabic_indic_ssn",
        "\u0661\u0662\u0663-\u0664\u0665-\u0666\u0667\u0668\u0669",
        ("\u0661\u0662\u0663", "\u0666\u0667\u0668\u0669", "123-45-6789", "123456789", "6789"),
    ),
)


MATRIX_RETAINED_FIELDS: tuple[str, ...] = (
    "path",
    "text_fragment",
    "hash_anchor",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "visible_heading_ids",
)


def field_value(field, raw):
    if field == "path":
        return f"/matrix/{raw}/end"
    if field == "visible_heading_ids":
        return [raw]
    return raw


class TelemetryTests(unittest.TestCase):
    def test_endpoint_checked_before_generation(self):
        for endpoint in ("https://other.example.org/post", "//other.example.org", r"/\other.example.org",
                         "/\t/other.example.org", "data:text/plain,hello", "javascript:void(0)"):
            for key in ("endpoint", "send_beacon_url"):
                with self.subTest(endpoint=endpoint, key=key), self.assertRaises(ValueError):
                    telemetry.build_landing_telemetry_js(**{key: endpoint})
        parser = argparse.ArgumentParser()
        telemetry.configure(parser)
        self.assertNotIn("--send-beacon-url", parser.format_help())
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "landing.js"
            args = parser.parse_args(["--endpoint", "//other.example.org", "--out", str(output)])
            with self.assertRaises(ValueError):
                telemetry.run(args)
            self.assertFalse(output.exists())

    def test_cli_transport(self):
        parser = argparse.ArgumentParser()
        telemetry.configure(parser)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "landing.js"
            self.assertEqual(telemetry.run(parser.parse_args(["--out", str(output)])), 0)
            script = output.read_text(encoding="utf-8")
        self.assertEqual(script, telemetry.build_landing_telemetry_js())
        self.assertNotIn("sendBeacon", script)
        for token in (
            "window.fetch(",
            'method: "POST"',
            "keepalive: true",
            'credentials: "omit"',
            'referrerPolicy: "no-referrer"',
            'mode: "same-origin"',
            "Object.freeze",
            "data-geo-seo-config",
        ):
            self.assertIn(token, script)

    def test_allowlists_and_calendar_dates(self):
        clean = telemetry.sanitize_telemetry_payload(
            {
                "visible_headings": ["raw prose"],
                "unknown": "private",
                "schema": "wrong",
                "referrer_host": "https://chatgpt.com.example.org",
                "ai_engine": "private",
                "path": "/2024/02/29/guide",
                "utm_source": "2024-02-29",
                "utm_medium": "1900-02-29",
                "utm_campaign": "2000-02-29",
                "text_fragment": "2026-02-29",
            }
        )
        self.assertNotIn("unknown", clean)
        self.assertNotIn("visible_headings", clean)
        self.assertEqual(clean["schema"], telemetry.TELEMETRY_PAYLOAD_SCHEMA)
        self.assertEqual(clean["referrer_host"], "other")
        self.assertEqual(clean["ai_engine"], "other")
        self.assertEqual(clean["path"], "/2024/02/29/guide")
        self.assertEqual(clean["utm_source"], "2024-02-29")
        self.assertEqual(clean["utm_campaign"], "2000-02-29")
        self.assertNotIn("1900-02-29", clean["utm_medium"])
        self.assertNotIn("2026-02-29", clean["text_fragment"])
        for host in ("chatgpt.com", "perplexity.ai"):
            cleaned = telemetry.sanitize_telemetry_payload({"referrer_host": "https://" + host + "/private"})
            self.assertEqual(cleaned["referrer_host"], host)

    def test_all_retained_fields(self):
        for label, raw, forbidden in SENSITIVE_TELEMETRY_MATRIX_INPUTS:
            data = {field: field_value(field, raw) for field in MATRIX_RETAINED_FIELDS}
            cleaned = telemetry.sanitize_telemetry_payload(data)
            for key, val in cleaned.items():
                with self.subTest(label=label, field=key):
                    self.assertNotRegex(str(val), r"@|[0-9](?:[^A-Za-z0-9]*[0-9]){6,}")
                    for token in forbidden:
                        self.assertNotIn(token, str(val))

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_js_python_parity_and_consent(self):
        cases = [v for _, v, _ in SENSITIVE_TELEMETRY_MATRIX_INPUTS]
        cases.extend(["2024-02-29", "2026-02-29", "1*2*3*4*5*6*7", "2024/02/29"])
        js = (
            """
const calls = [];
const loc = new URL('https://example.com/');
global.window = {location:loc, innerHeight:800, fetch:(url, opts) => calls.push(opts)};
let raw;
global.document = {referrer:'https://chatgpt.com/', querySelectorAll:()=>[{
    getBoundingClientRect:()=>({height:1,width:1,top:0,bottom:1}), getAttribute:()=>raw
}]};
"""
            + telemetry.build_landing_telemetry_js(endpoint="/collect", capture_text_fragment=True)
            + """
const results = JSON.parse(require('fs').readFileSync(0, 'utf8')).map(value => {
    raw = value;
    loc.pathname = '/matrix/' + encodeURIComponent(value) + '/end';
    loc.hash = encodeURIComponent(value);
    for (const k of ['utm_source','utm_medium','utm_campaign']) loc.searchParams.set(k, value);
    window.performance = {getEntriesByType:()=>[{name:loc.href + ':~:text=' + encodeURIComponent(value)}]};
    return window.__geoSeoPassageTelemetry.collect();
});
const blocked = window.createGeoSeoTelemetry({
    endpoint: "https://other.example.org/post", consentGranted: true
}).collect();
console.log(JSON.stringify({calls,results,blocked}));
"""
        )
        proc = subprocess.run(
            ["node", "-e", js], input=json.dumps(cases), capture_output=True, encoding="utf-8", timeout=20
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["calls"], [])
        self.assertEqual(data["blocked"]["beacon_blocked_reason"], "cross_origin_refused")
        self.assertFalse(data["blocked"]["beacon_sent"])
        for raw, result in zip(cases, data["results"], strict=True):
            validate_artifact("passage-telemetry", result)
            self.assertEqual(result["referrer_host"], "chatgpt.com")
            expected = telemetry.sanitize_telemetry_payload(
                {k: field_value(k, raw) for k in MATRIX_RETAINED_FIELDS}
            )
            for k in MATRIX_RETAINED_FIELDS:
                with self.subTest(raw=raw, field=k):
                    self.assertEqual(result[k], expected[k])

    def test_chromium_isolated_requests(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright unavailable")
        hits = Queue()

        class Receiver(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Set-Cookie", "session=private; Path=/")
                self.end_headers()
                self.wfile.write(b"<h1>private heading</h1>")

            def do_POST(self):
                hits.put((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        with sync_playwright() as pw, ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            if not Path(pw.chromium.executable_path).exists():
                self.skipTest("Chromium unavailable")
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            script = telemetry.build_landing_telemetry_js(
                endpoint="/collect", capture_text_fragment=True, consent_granted=True
            )
            page.add_init_script(script=script)
            base = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            count = 0
            try:
                for label, raw, forbidden in SENSITIVE_TELEMETRY_MATRIX_INPUTS:
                    for field in MATRIX_RETAINED_FIELDS:
                        encoded = quote(raw, safe="")
                        url = base + (f"/matrix/{encoded}/end" if field == "path" else "/clean")
                        if field.startswith("utm_"):
                            url += f"?{field}={encoded}"
                        elif field == "hash_anchor":
                            url += "#" + encoded
                        elif field == "text_fragment":
                            url += "#:~:text=" + encoded
                        page.goto(url, referer="https://example.org/private")
                        if field == "visible_heading_ids":
                            page.evaluate("v => document.querySelector('h1').id = v", raw)
                        page.evaluate("window.__geoSeoPassageTelemetry.collect()")
                        path, headers, data = hits.get(timeout=5)
                        count += 1
                        with self.subTest(label=label, field=field):
                            self.assertEqual(path, "/collect")
                            self.assertIsNone(headers.get("Cookie"))
                            self.assertIsNone(headers.get("Referer"))
                            doc = json.loads(data)
                            validate_artifact("passage-telemetry", doc)
                            self.assertTrue(doc[field])
                            self.assertNotIn("private heading", data.decode())
                            for token in forbidden:
                                self.assertNotIn(token, data.decode())
                self.assertEqual(count, 196)
                self.assertTrue(hits.empty())
            finally:
                browser.close()
                server.shutdown()
                thread.join()
