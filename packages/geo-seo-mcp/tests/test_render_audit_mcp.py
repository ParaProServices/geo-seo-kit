"""The render tool accepts bounded snapshots and uses the Kit engine directly."""

import inspect
import json
import unittest
from unittest.mock import patch

from parapro_aeo import render_audit
from parapro_aeo_mcp.__main__ import Session
from parapro_aeo_mcp.tools import TOOLS, call, catalogue

NAME = "aeo_audit_render"


class RenderTool(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS")))

    def test_catalogue_matches_kit_contract(self):
        (entry,) = (t for t in catalogue() if t["name"] == NAME)
        self.assertEqual(
            entry["annotations"],
            {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        )
        self.assertIs(entry["inputSchema"], render_audit.MCP_AUDIT_RENDER_INPUT_SCHEMA)
        handler = inspect.signature(TOOLS[NAME][2]).parameters
        core = inspect.signature(render_audit.audit_render).parameters
        self.assertEqual(set(handler), set(entry["inputSchema"]["properties"]))
        for name, param in handler.items():
            self.assertEqual(param.default, core[name].default)
            self.assertEqual(param.default is param.empty, name in entry["inputSchema"]["required"])

    def test_identical_offline_kit_and_stdio_results(self):
        args = {
            "html": '<div role="tabpanel" hidden><p>Short answer.</p></div>',
            "pricing_html": "<main>$12/month</main>",
            "pricing_md": "USD 12.00 / month",
            "llms_txt": "- Pricing coming soon",
            "jsonld": '{"@type":"Product","offers":{"price":"19","priceCurrency":"USD"}}',
        }
        expected = render_audit.audit_render(**args)
        with patch.object(render_audit, "audit_render", wraps=render_audit.audit_render) as engine:
            reply = self.invoke(args)
            engine.assert_called_once()
        self.assertIs(reply["isError"], False)
        self.assertEqual(json.loads(reply["content"][0]["text"]), expected)
        self.assertEqual(len(expected["findings"]), 3)

    def test_schema_refuses_local_paths_unknown_fields_and_invalid_values(self):
        for extra in (
            {"html_file": "page.html"},
            {"url": "https://example.invalid/"},
            {"html": ""},
            {"llms_txt": " "},
            {"jsonld": []},
            {"pricing_html": False},
            {"pricing_md": "x" * 1_000_001},
            {"timeout_seconds": 0},
            {"timeout_seconds": True},
        ):
            with self.subTest(field=next(iter(extra))):
                reply = self.invoke({"html": "<main>Sample</main>", **extra})
                self.assertIs(reply["isError"], True)
        with self.assertRaises(ValueError):
            call(NAME, {"pricing_md": "USD 10"})

    def test_parser_failures_and_deadlines_return_tool_errors(self):
        self.assertIs(self.invoke({"html": "<section>" * 300})["isError"], True)
        with patch("parapro_aeo.common.time.monotonic", side_effect=[0, 31]):
            reply = self.invoke({"html": "<p>Sample</p>"})
        self.assertTrue(reply["isError"])
        self.assertEqual(json.loads(reply["content"][0]["text"])["error_type"], "DeadlineExceededError")

    def invoke(self, arguments):
        session = Session()
        session.state = "ready"
        response = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": NAME, "arguments": arguments},
            }
        )
        self.assertNotIn("error", response)
        return response["result"]
