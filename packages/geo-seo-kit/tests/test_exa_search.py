"""Mocked tests for optional `geo-seo exa-search` and guarded `network.post_json`.

Zero live or paid Exa API requests are made in this suite.
"""

from __future__ import annotations

import contextlib
import gzip
import http.client
import io
import json
import os
import socket
import tempfile
import unittest
import zlib
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import brand_audit, cited_urls, cli, exa_search, network
from parapro_aeo.budget_guard import BudgetExceededError
from parapro_aeo.network import JsonPostResult


class _FakeHttpResponse(io.BytesIO):
    def __init__(self, body: bytes = b"", status: int = 200, **headers: str):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for k, v in headers.items():
            self.headers[k.replace("_", "-")] = v

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


def _ok_payload(
    results: list[dict],
    *,
    cost_total: float = 0.007,
    search_time: float = 142.5,
    resolved: str = "neural",
    request_id: str = "req-test-001",
) -> str:
    return json.dumps(
        {
            "requestId": request_id,
            "resolvedSearchType": resolved,
            "searchTime": search_time,
            "costDollars": {"total": cost_total, "search": {"neural": cost_total}},
            "results": results,
        }
    )


class PostJsonGuardTests(unittest.TestCase):
    def test_requires_https(self):
        with patch.object(socket, "getaddrinfo") as dns:
            with self.assertRaisesRegex(ValueError, "HTTPS is required"):
                network.post_json(
                    "http://api.exa.ai/search",
                    {"query": "test"},
                    allowed_hosts=exa_search.EXA_ALLOWED_HOSTS,
                )
            dns.assert_not_called()

    def test_allows_only_exact_exa_host(self):
        with patch.object(socket, "getaddrinfo") as dns:
            for bad_url in (
                "https://evil.example/search",
                "https://api.exa.ai.evil.example/search",
                "https://sub.api.exa.ai/search",
            ):
                with self.subTest(url=bad_url), self.assertRaisesRegex(ValueError, "Host not allowed"):
                    network.post_json(
                        bad_url,
                        {"query": "test"},
                        allowed_hosts=exa_search.EXA_ALLOWED_HOSTS,
                    )
            dns.assert_not_called()

    def test_refuses_redirects_without_following(self):
        for code in (301, 302, 303, 307, 308):
            with self.subTest(status=code):
                fake_resp = _FakeHttpResponse(b"", status=code, Location="https://evil.example/steal")

                @contextlib.contextmanager
                def fake_send(*_args, **_kwargs):
                    yield fake_resp

                with patch.object(network, "_send_request", side_effect=fake_send) as send:
                    with self.assertRaisesRegex(ValueError, f"Redirect refused.*{code}"):
                        network.post_json(
                            exa_search.EXA_SEARCH_URL,
                            {"query": "test"},
                            extra_headers={"x-api-key": "exa-secret-should-not-leak"},
                            allowed_hosts=exa_search.EXA_ALLOWED_HOSTS,
                        )
                    self.assertEqual(send.call_count, 1)

    def test_invalid_header_value_does_not_leak_api_key(self):
        secret = "exa-top-secret-key-9999\r\nX-Injected: 1"
        with patch.object(socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
            with patch.object(network, "connection") as conn_fn:
                with self.assertRaises(ValueError) as ctx:
                    network.post_json(
                        exa_search.EXA_SEARCH_URL,
                        {"query": "test"},
                        extra_headers={"x-api-key": secret},
                        allowed_hosts=exa_search.EXA_ALLOWED_HOSTS,
                    )
                self.assertNotIn("exa-top-secret-key-9999", str(ctx.exception))
                conn_fn.assert_called_once()

    def test_gzip_json_post_response(self):
        raw = gzip.compress(b'{"results": [], "requestId": "r1"}')
        fake_resp = _FakeHttpResponse(raw, status=200, Content_Encoding="gzip")

        @contextlib.contextmanager
        def fake_send(method, url, **_kwargs):
            self.assertEqual(method, "POST")
            self.assertEqual(url, exa_search.EXA_SEARCH_URL)
            yield fake_resp

        with patch.object(network, "_send_request", side_effect=fake_send):
            res = network.post_json(
                exa_search.EXA_SEARCH_URL,
                {"query": "hello"},
                extra_headers={"x-api-key": "test-key"},
                allowed_hosts=exa_search.EXA_ALLOWED_HOSTS,
            )
        self.assertEqual(res.status, 200)
        self.assertEqual(json.loads(res.body)["requestId"], "r1")


class ExaSearchTests(unittest.TestCase):
    def test_pricing_estimates_and_notice(self):
        self.assertEqual(exa_search.estimate_request_cost_usd("lite", 10), 0.004)
        self.assertEqual(exa_search.estimate_request_cost_usd("auto", 10), 0.007)
        self.assertEqual(exa_search.estimate_request_cost_usd("deep", 10), 0.012)
        self.assertEqual(exa_search.estimate_request_cost_usd("deep-reasoning", 10), 0.015)
        self.assertEqual(exa_search.estimate_request_cost_usd("auto", 25), 0.022)
        self.assertEqual(exa_search.PRICING_AS_OF, "2026-12-23")
        self.assertIn("2026-12-23", exa_search.PRICING_NOTICE)
        self.assertIn(exa_search.PRICING_URL, exa_search.PRICING_NOTICE)

    def test_dry_run_makes_zero_network_calls_and_needs_no_key(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(exa_search, "post_json") as post_mock,
            patch.object(socket, "getaddrinfo") as dns_mock,
        ):
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(
                    [
                        "exa-search",
                        "--question",
                        "best open source seo toolkit",
                        "--question",
                        "how to audit json-ld graphs",
                        "--domain",
                        "example.org",
                        "--dry-run",
                    ]
                )
        self.assertEqual(rc, 0)
        post_mock.assert_not_called()
        dns_mock.assert_not_called()
        report = json.loads(out.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["engine"], "exa")
        self.assertEqual(report["source_kind"], "search")
        self.assertEqual(report["pricing_estimate"]["estimated_total_usd"], 0.014)
        self.assertEqual(report["pricing_estimate"]["pricing_as_of"], "2026-12-23")
        self.assertIn("check", report["pricing_estimate"]["pricing_notice"].lower())
        self.assertIn("not AI-generated answers", report["search_disclosure"])
        self.assertIn("2026-12-23", err.getvalue())

    def test_rejects_missing_budget_and_missing_key_without_network(self):
        with patch.object(exa_search, "post_json") as post_mock:
            with self.assertRaises(BudgetExceededError) as ctx:
                exa_search.run_exa_search(
                    [{"prompt": "example query"}],
                    max_budget_usd=None,
                    api_key="dummy-key",
                )
            self.assertIn("--max-budget-usd", str(ctx.exception))
            self.assertIn("2026-12-23", str(ctx.exception))

            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, "EXA_API_KEY"):
                    exa_search.run_exa_search(
                        [{"prompt": "example query"}],
                        max_budget_usd=0.05,
                    )
            post_mock.assert_not_called()

    def test_cli_does_not_accept_api_key_flag(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            cli.main(["exa-search", "--question", "q", "--api-key", "secret"])
        self.assertEqual(ctx.exception.code, 2)

    def test_success_own_domain_matching_and_highlights(self):
        calls = []

        def fake_post(url, payload, **kwargs):
            calls.append((url, payload, kwargs))
            return JsonPostResult(
                status=200,
                headers={"content-type": "application/json"},
                body=_ok_payload(
                    [
                        {
                            "url": "https://other.example/post",
                            "title": "Other Guide",
                            "publishedDate": "2026-11-01",
                            "author": "Alex",
                        },
                        {
                            "url": "https://docs.example.org/schema-audit",
                            "title": "Example Docs Schema Audit",
                            "publishedDate": "2026-12-01",
                            "highlights": ["Validate Schema.org JSON-LD graphs offline."],
                        },
                        {
                            "url": "https://www.example.org/overview",
                            "title": "Example Overview",
                        },
                    ],
                    cost_total=0.007,
                ),
                url=url,
            )

        report = exa_search.run_exa_search(
            [{"prompt": "schema audit tool", "prompt_id": "p1"}],
            domain="https://www.Example.org/docs",
            search_type="auto",
            num_results=10,
            include_highlights=True,
            max_budget_usd=0.02,
            api_key="exa-live-secret-1234",
            post_fn=fake_post,
        )
        self.assertEqual(len(calls), 1)
        url, payload, kwargs = calls[0]
        self.assertEqual(url, exa_search.EXA_SEARCH_URL)
        self.assertEqual(kwargs["allowed_hosts"], frozenset({"api.exa.ai"}))
        self.assertEqual(kwargs["extra_headers"], {"x-api-key": "exa-live-secret-1234"})
        self.assertEqual(payload["contents"], {"highlights": True})
        self.assertNotIn("summary", payload["contents"])

        self.assertEqual(report["engine"], "exa")
        self.assertEqual(report["source_kind"], "search")
        self.assertEqual(report["domain"], "example.org")
        self.assertEqual(report["summary"]["succeeded"], 1)
        self.assertEqual(report["summary"]["own_domain_found_count"], 1)
        self.assertEqual(report["summary"]["own_domain_found_rate_pct"], 100.0)
        self.assertEqual(report["summary"]["avg_own_domain_position"], 2.0)

        row = report["answers"][0]
        self.assertEqual(row["engine"], "exa")
        self.assertEqual(row["source_kind"], "search")
        self.assertEqual(row["prompt_id"], "p1")
        self.assertTrue(row["own_domain_found"])
        self.assertEqual(row["own_domain_position"], 2)
        self.assertEqual(
            row["own_domain_urls"],
            ["https://docs.example.org/schema-audit", "https://www.example.org/overview"],
        )
        self.assertIn("not an AI answer", row["answer"])
        serialized = json.dumps(report) + exa_search.render_markdown(report)
        self.assertNotIn("exa-live-secret-1234", serialized)

    def test_no_results_clean(self):
        def fake_post(url, _payload, **_kwargs):
            return JsonPostResult(status=200, headers={}, body=_ok_payload([]), url=url)

        report = exa_search.run_exa_search(
            [{"prompt": "obscure query"}],
            domain="example.org",
            max_budget_usd=0.02,
            api_key="test-key",
            post_fn=fake_post,
        )
        self.assertEqual(report["summary"]["succeeded"], 1)
        self.assertEqual(report["summary"]["total_results"], 0)
        self.assertFalse(report["answers"][0]["own_domain_found"])
        self.assertEqual(report["answers"][0]["cited_urls"], [])

    def test_budget_reserved_before_call_and_stops_when_over_budget(self):
        calls = []

        def fake_post(url, payload, **_kwargs):
            calls.append(payload["query"])
            return JsonPostResult(status=200, headers={}, body=_ok_payload([], cost_total=0.007), url=url)

        # Even first call exceeds budget -> raises BudgetExceededError with 0 network calls.
        with self.assertRaises(BudgetExceededError):
            exa_search.run_exa_search(
                [{"prompt": "q1"}],
                search_type="auto",
                max_budget_usd=0.005,
                api_key="test-key",
                post_fn=fake_post,
            )
        self.assertEqual(calls, [])

        # Budget fits 2 of 3 calls -> executes 2, stops BEFORE call 3.
        report = exa_search.run_exa_search(
            [{"prompt": "q1"}, {"prompt": "q2"}, {"prompt": "q3"}],
            search_type="auto",
            max_budget_usd=0.015,
            api_key="test-key",
            post_fn=fake_post,
        )
        self.assertEqual(calls, ["q1", "q2"])
        self.assertEqual(report["stopped_reason"], "budget_exceeded")
        self.assertEqual(report["skipped_questions"], ["q3"])
        self.assertEqual(report["budget"]["requests_used"], 2)
        self.assertAlmostEqual(report["budget"]["cost_usd_used"], 0.014, places=6)

    def test_reported_higher_cost_reconciles_and_blocks_next_call(self):
        calls = []

        def fake_post(url, payload, **_kwargs):
            calls.append(payload["query"])
            # Estimate is $0.007, but Exa reports $0.016 -> leaves only $0.004 of $0.020 cap.
            return JsonPostResult(status=200, headers={}, body=_ok_payload([], cost_total=0.016), url=url)

        report = exa_search.run_exa_search(
            [{"prompt": "q1"}, {"prompt": "q2"}],
            search_type="auto",
            max_budget_usd=0.020,
            api_key="test-key",
            post_fn=fake_post,
        )
        self.assertEqual(calls, ["q1"])
        self.assertEqual(report["stopped_reason"], "budget_exceeded")
        self.assertEqual(report["skipped_questions"], ["q2"])
        self.assertEqual(report["budget"]["requests_used"], 1)
        self.assertAlmostEqual(report["budget"]["cost_usd_used"], 0.016, places=6)

    def test_timeout_counts_as_spent_and_never_retries(self):
        calls = []

        def fake_post(_url, payload, **_kwargs):
            calls.append(payload["query"])
            raise TimeoutError("HTTP request deadline exceeded")

        report = exa_search.run_exa_search(
            [{"prompt": "q1"}, {"prompt": "q2"}],
            search_type="auto",
            max_budget_usd=0.010,
            api_key="test-key",
            post_fn=fake_post,
        )
        # Call 1 timed out (no retry!), stayed charged $0.007, so call 2 ($0.014 > $0.010) is blocked.
        self.assertEqual(calls, ["q1"])
        self.assertEqual(report["answers"][0]["error"]["code"], "timeout")
        self.assertEqual(report["stopped_reason"], "budget_exceeded")
        self.assertEqual(report["skipped_questions"], ["q2"])
        self.assertEqual(report["budget"]["requests_used"], 1)
        self.assertAlmostEqual(report["budget"]["cost_usd_used"], 0.007, places=6)

    def test_bad_key_401_rate_limit_429_and_key_redaction(self):
        secret = "exa-secret-value-xyz"
        for status, tag, err_text in (
            (401, "INVALID_API_KEY", f"Invalid key {secret}"),
            (402, "INSUFFICIENT_CREDITS", "No credits left"),
            (429, "RATE_LIMIT", "Too many requests"),
        ):
            with self.subTest(status=status):
                calls = []

                def fake_post(url, payload, **_kwargs):
                    calls.append(payload["query"])
                    return JsonPostResult(
                        status=status,
                        headers={},
                        body=json.dumps({"error": err_text, "tag": tag}),
                        url=url,
                    )

                report = exa_search.run_exa_search(
                    [{"prompt": "q1"}, {"prompt": "q2"}],
                    max_budget_usd=0.05,
                    api_key=secret,
                    post_fn=fake_post,
                )
                self.assertEqual(calls, ["q1"])
                self.assertEqual(report["stopped_reason"], f"http_{status}")
                self.assertEqual(report["skipped_questions"], ["q2"])
                self.assertEqual(report["answers"][0]["error"]["status"], status)
                self.assertEqual(report["answers"][0]["error"]["tag"], tag)
                self.assertNotIn(secret, json.dumps(report))
                self.assertNotIn(secret, exa_search.render_markdown(report))

    def test_malformed_reply_handled_cleanly(self):
        for bad_body in ("not-json", '{"results": "not-a-list"}', '{"results": [], "searchTime": NaN}'):
            with self.subTest(body=bad_body):
                def fake_post(url, _payload, **_kwargs):
                    return JsonPostResult(status=200, headers={}, body=bad_body, url=url)

                report = exa_search.run_exa_search(
                    [{"prompt": "q1"}],
                    max_budget_usd=0.05,
                    api_key="test-key",
                    post_fn=fake_post,
                )
                self.assertEqual(report["summary"]["failed"], 1)
                self.assertEqual(report["answers"][0]["error"]["code"], "malformed_response")

    def test_load_questions_txt_and_json_formats(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            txt = root / "q.txt"
            txt.write_text("# comment\n\nfirst question\nsecond question\n", encoding="utf-8")
            self.assertEqual(
                [q["prompt"] for q in exa_search.load_questions(txt, ["third"])],
                ["first question", "second question", "third"],
            )

            prompts_json = root / "prompts.json"
            prompts_json.write_text(
                json.dumps({"prompts": [{"id": "p1", "prompt": "from brand audit"}]}),
                encoding="utf-8",
            )
            loaded = exa_search.load_questions(prompts_json, None)
            self.assertEqual(loaded, [{"prompt": "from brand audit", "prompt_id": "p1"}])

    def test_downstream_compatibility_dead_cited_urls_and_brand_audit(self):
        def fake_post(url, _payload, **_kwargs):
            return JsonPostResult(
                status=200,
                headers={},
                body=_ok_payload(
                    [
                        {
                            "url": "https://example.org/guide",
                            "title": "ExampleCo SEO Guide",
                            "highlights": ["ExampleCo publishes an open-source guide."],
                        }
                    ]
                ),
                url=url,
            )

        exa_report = exa_search.run_exa_search(
            [{"prompt": "best open source seo guide"}],
            domain="example.org",
            max_budget_usd=0.05,
            api_key="test-key",
            post_fn=fake_post,
        )

        # 1. dead-cited-urls extracts answers[].cited_urls cleanly with engine='exa' (no double count).
        extracted = cited_urls.extract_domain_cited_urls(exa_report, "example.org")
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0]["url"], "https://example.org/guide")
        self.assertEqual(extracted[0]["engines"], ["exa"])
        self.assertEqual(extracted[0]["citation_count"], 1)

        # 2. brand-audit score accepts answers[] and flags source_kind='search' explicitly.
        scored = brand_audit.score_brand_audit(
            brand="ExampleCo",
            answers=exa_report["answers"],
            brand_hosts=("example.org",),
        )
        self.assertEqual(scored["source_kinds"], ["search"])
        self.assertEqual(scored["search_result_rows"], 1)
        self.assertIn("not AI-generated answers", scored["search_result_notice"])
        self.assertEqual(scored["scored_runs"][0]["source_kind"], "search")
        scored_md = brand_audit._render_score_md(scored)
        self.assertIn("not AI-generated answers", scored_md)
        self.assertIn("Do not present search rows as AI citations", scored_md)

    def test_broken_http_and_gzip_replies_do_not_crash_and_keep_paid_results(self):
        secret = "exa-secret-broken-reply"
        for exc in (
            http.client.IncompleteRead(b"partial"),
            http.client.BadStatusLine(f"bad status {secret}"),
            EOFError("Compressed file ended before the end-of-stream marker"),
            zlib.error("Error -3 while decompressing data"),
        ):
            with self.subTest(exc=type(exc).__name__):
                calls = []

                def fake_post(url, payload, **_kwargs):
                    calls.append(payload["query"])
                    if payload["query"] == "q2":
                        raise exc
                    return JsonPostResult(
                        status=200,
                        headers={},
                        body=_ok_payload(
                            [{"url": f"https://example.org/{payload['query']}", "title": payload["query"]}]
                        ),
                        url=url,
                    )

                report = exa_search.run_exa_search(
                    [{"prompt": "q1"}, {"prompt": "q2"}, {"prompt": "q3"}],
                    max_budget_usd=0.05,
                    api_key=secret,
                    post_fn=fake_post,
                )
                self.assertEqual(calls, ["q1", "q2", "q3"])
                self.assertEqual(report["summary"]["succeeded"], 2)
                self.assertEqual(report["summary"]["failed"], 1)
                self.assertEqual(report["answers"][0]["cited_urls"], ["https://example.org/q1"])
                self.assertEqual(report["answers"][1]["error"]["code"], "transport_error")
                self.assertEqual(report["answers"][2]["cited_urls"], ["https://example.org/q3"])
                self.assertEqual(report["budget"]["requests_used"], 3)
                self.assertAlmostEqual(report["budget"]["cost_usd_used"], 0.021, places=6)
                self.assertNotIn(secret, json.dumps(report))

    def test_output_paths_validated_before_live_calls_and_stdout_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            qfile = root / "questions.txt"
            qfile.write_text("q1\nq2\n", encoding="utf-8")
            existing_dir = root / "adir"
            existing_dir.mkdir()
            missing_parent_out = root / "no-such-dir" / "out.json"

            bad_cases = [
                ["--questions-file", str(qfile), "--json-out", str(qfile)],
                ["--questions-file", str(qfile), "--json-out", str(root / "same.out"), "--md-out", str(root / "same.out")],
                ["--questions-file", str(qfile), "--json-out", str(missing_parent_out)],
                ["--questions-file", str(qfile), "--json-out", str(existing_dir)],
            ]
            for extra_args in bad_cases:
                with self.subTest(args=extra_args):
                    with (
                        patch.dict(os.environ, {"EXA_API_KEY": "test-key"}, clear=True),
                        patch.object(exa_search, "post_json") as post_mock,
                    ):
                        out, err = io.StringIO(), io.StringIO()
                        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                            rc = cli.main(["exa-search", "--max-budget-usd", "0.05", *extra_args])
                    self.assertEqual(rc, 2)
                    post_mock.assert_not_called()

            # If writing still fails after paid calls, JSON report is printed to stdout.
            out_path = root / "report.json"

            def fake_post(url, _payload, **_kwargs):
                return JsonPostResult(
                    status=200,
                    headers={},
                    body=_ok_payload([{"url": "https://example.org/saved", "title": "Saved"}]),
                    url=url,
                )

            with (
                patch.dict(os.environ, {"EXA_API_KEY": "test-key"}, clear=True),
                patch.object(exa_search, "post_json", side_effect=fake_post),
                patch.object(exa_search, "emit", side_effect=OSError("disk full")),
            ):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = cli.main(
                        [
                            "exa-search",
                            "--question",
                            "q1",
                            "--max-budget-usd",
                            "0.05",
                            "--json-out",
                            str(out_path),
                        ]
                    )
            self.assertEqual(rc, 2)
            fallback = json.loads(out.getvalue())
            self.assertEqual(fallback["answers"][0]["cited_urls"], ["https://example.org/saved"])
            self.assertIn("disk full", err.getvalue())

    def test_max_requests_requires_positive_integer(self):
        with patch.object(exa_search, "post_json") as post_mock:
            for bad_max in (0, -1, False):
                for dry in (True, False):
                    with self.subTest(max_requests=bad_max, dry_run=dry):
                        with self.assertRaisesRegex(ValueError, "max_requests must be an integer >= 1"):
                            exa_search.run_exa_search(
                                [{"prompt": "q1"}],
                                max_budget_usd=0.05,
                                max_requests=bad_max,
                                dry_run=dry,
                                api_key="test-key",
                                post_fn=post_mock,
                            )
            post_mock.assert_not_called()

    def test_per_type_default_timeouts_and_explicit_override(self):
        seen_timeouts: dict[str, float] = {}

        def fake_post(url, payload, **kwargs):
            seen_timeouts[payload["type"]] = kwargs["timeout"]
            return JsonPostResult(status=200, headers={}, body=_ok_payload([]), url=url)

        expected = {
            "auto": 15.0,
            "lite": 15.0,
            "fast": 15.0,
            "instant": 15.0,
            "deep": 30.0,
            "deep-lite": 30.0,
            "deep-reasoning": 60.0,
        }
        for stype, want in expected.items():
            exa_search.run_exa_search(
                [{"prompt": f"q-{stype}"}],
                search_type=stype,
                max_budget_usd=0.05,
                api_key="test-key",
                post_fn=fake_post,
            )
            self.assertEqual(seen_timeouts[stype], want)

        # Explicit timeout overrides per-type default.
        exa_search.run_exa_search(
            [{"prompt": "q-override"}],
            search_type="deep-reasoning",
            timeout=45.0,
            max_budget_usd=0.05,
            api_key="test-key",
            post_fn=fake_post,
        )
        self.assertEqual(seen_timeouts["deep-reasoning"], 45.0)

    def test_malformed_result_urls_skipped_without_aborting_paid_run(self):
        def fake_post(url, _payload, **_kwargs):
            return JsonPostResult(
                status=200,
                headers={},
                body=_ok_payload(
                    [
                        {"url": "https://[invalid-ipv6/path", "title": "Bad IPv6"},
                        {"url": "https://example.org:99999/bad-port", "title": "Bad Port"},
                        {"url": "https://example.org/good", "title": "Good Page"},
                    ]
                ),
                url=url,
            )

        report = exa_search.run_exa_search(
            [{"prompt": "q1"}],
            domain="example.org",
            max_budget_usd=0.05,
            api_key="test-key",
            post_fn=fake_post,
        )
        self.assertEqual(report["summary"]["succeeded"], 1)
        self.assertEqual(report["answers"][0]["cited_urls"], ["https://example.org/good"])
        self.assertTrue(report["answers"][0]["own_domain_found"])

    def test_search_exa_once_forwards_objective_omits_default_num_results_and_enforces_guard(self):
        from parapro_aeo.budget_guard import SpendGuard

        seen_bodies = []

        def fake_post(url, payload, **_kwargs):
            seen_bodies.append(payload)
            return JsonPostResult(
                status=200,
                headers={"content-type": "application/json"},
                body=_ok_payload(
                    [{"url": "https://example.org/docs", "title": "Docs", "highlights": ["Hi"]}]
                ),
                url=url,
            )

        guard = SpendGuard(max_budget_usd=0.010, max_requests=0, allow_write=False)
        res = exa_search.search_exa_once(
            query="official python docs",
            objective="Rank primary reference docs first.",
            target_domain="example.org",
            search_type="auto",
            num_results=None,
            api_key="test-key",
            guard=guard,
            post_fn=fake_post,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["source_kind"], "web_search")
        self.assertIs(res["is_ai_citation"], False)
        self.assertTrue(res["own_domain_found"])
        self.assertEqual(
            seen_bodies[0],
            {
                "query": "official python docs",
                "type": "auto",
                "objective": "Rank primary reference docs first.",
                "contents": {"highlights": True},
            },
        )
        self.assertNotIn("numResults", seen_bodies[0])

        # Second auto call ($0.007) pushes total to $0.014 > $0.010 -> refused before post_fn!
        over = exa_search.search_exa_once(
            query="second query",
            objective="verify refusal before network",
            search_type="auto",
            num_results=None,
            api_key="test-key",
            guard=guard,
            post_fn=fake_post,
        )
        self.assertFalse(over["ok"])
        self.assertEqual(over["error"]["code"], "budget_exceeded")
        self.assertEqual(len(seen_bodies), 1)

    def test_failed_search_with_target_domain_sets_own_domain_found_none(self):
        from parapro_aeo.budget_guard import SpendGuard

        failure_cases = [
            ("timeout", lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("timed out"))),
            (
                "http_error",
                lambda url, *_a, **_k: JsonPostResult(
                    status=503,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"error": "upstream unavailable"}),
                    url=url,
                ),
            ),
            (
                "malformed_json",
                lambda url, *_a, **_k: JsonPostResult(
                    status=200,
                    headers={"content-type": "application/json"},
                    body="{not-json",
                    url=url,
                ),
            ),
            (
                "malformed_missing_results",
                lambda url, *_a, **_k: JsonPostResult(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"requestId": "req-1"}),
                    url=url,
                ),
            ),
            (
                "transport_error",
                lambda *_a, **_k: (_ for _ in ()).throw(OSError("connection reset")),
            ),
        ]

        for label, post_fn in failure_cases:
            with self.subTest(case=label):
                report = exa_search.run_exa_search(
                    [{"prompt": "q1"}],
                    domain="example.org",
                    max_budget_usd=0.05,
                    api_key="test-key",
                    post_fn=post_fn,
                )
                self.assertEqual(report["summary"]["failed"], 1)
                self.assertIsNone(report["answers"][0]["own_domain_found"])

                guard = SpendGuard(max_budget_usd=0.05, max_requests=0, allow_write=False)
                single = exa_search.search_exa_once(
                    query="q1",
                    objective="check failed domain flag",
                    target_domain="example.org",
                    api_key="test-key",
                    guard=guard,
                    post_fn=post_fn,
                )
                self.assertFalse(single["ok"])
                self.assertIsNone(single["own_domain_found"])

        # Succeeded search with zero matching results still reports False.
        def ok_empty(url, *_a, **_k):
            return JsonPostResult(
                status=200,
                headers={"content-type": "application/json"},
                body=_ok_payload([]),
                url=url,
            )

        guard_ok = SpendGuard(max_budget_usd=0.05, max_requests=0, allow_write=False)
        ok_res = exa_search.search_exa_once(
            query="q1",
            objective="confirm empty success reports false",
            target_domain="example.org",
            api_key="test-key",
            guard=guard_ok,
            post_fn=ok_empty,
        )
        self.assertTrue(ok_res["ok"])
        self.assertIs(ok_res["own_domain_found"], False)


if __name__ == "__main__":
    unittest.main()
