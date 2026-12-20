"""MCP dispatcher and wire contract for the credibility audit."""

import json
import unittest
from unittest.mock import patch

from parapro_aeo.credibility_audit import (
    CREDIBILITY_AUDIT_REPORT_SCHEMA,
    CREDIBILITY_AUDIT_SCHEMA,
    MCP_AUDIT_WEB_CREDIBILITY_INPUT_SCHEMA,
    audit_web_credibility_mcp,
    validate_json_schema,
)
from parapro_aeo_mcp import tools
from parapro_aeo_mcp.__main__ import Session

TOOL = "aeo_audit_web_credibility"
URL = "https://example.org/pricing"


class CredibilityMCPTests(unittest.TestCase):
    def test_catalogue_and_dispatcher_agree_with_kit(self):
        (entry,) = [entry for entry in tools.catalogue() if entry["name"] == TOOL]
        self.assertIs(entry["inputSchema"], MCP_AUDIT_WEB_CREDIBILITY_INPUT_SCHEMA)
        self.assertTrue(entry["annotations"]["readOnlyHint"])
        self.assertFalse(entry["annotations"]["openWorldHint"])
        args = {
            "pages": [
                {"url": URL, "html": '<main><a href="/removed">Guide</a></main>'}
            ],
            "crawl_status": {
                "schema": "geo-seo-kit.crawl-status.v1",
                "urls": [{"url": "https://example.org/removed", "status_code": 410}],
            },
        }
        with patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")):
            report = tools.call(TOOL, args)
            self.assertEqual(report, audit_web_credibility_mcp(**args))
        validate_json_schema(report, CREDIBILITY_AUDIT_REPORT_SCHEMA)
        self.assertEqual(report["schema"], CREDIBILITY_AUDIT_SCHEMA)
        self.assertIn("broken_links", {f["id"] for f in report["pages"][0]["findings"]})

    def test_dispatch_and_wire_reject_bad_arguments(self):
        pages = [{"url": URL, "html": "<main></main>"}]
        bad_args = (
            {"pages": []},
            {"pages": [{"url": URL, "html": 1}]},
            {"pages": [{"url": URL, "html": "<main></main>", "debug": True}]},
            {"pages": pages, "default_page_type": "invalid"},
            {"pages": pages, "crawl_status": None},
            {"pages": pages, "crawl_status": {"schema": "wrong", "urls": []}},
            {"pages": pages, "timeout_seconds": True},
            {"pages": pages, "timeout_seconds": 0},
        )
        for args in bad_args:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    tools.call(TOOL, args)
                self.assertTrue(self._wire(args)["isError"])
        valid = self._wire({"pages": pages})
        self.assertFalse(valid["isError"])
        self.assertEqual(
            json.loads(valid["content"][0]["text"])["schema"], CREDIBILITY_AUDIT_SCHEMA
        )

    @staticmethod
    def _wire(arguments):
        session = Session()
        session.state = "ready"
        reply = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": TOOL, "arguments": arguments},
            }
        )
        return reply["result"]
