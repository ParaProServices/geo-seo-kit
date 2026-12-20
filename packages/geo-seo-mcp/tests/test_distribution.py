import json
from pathlib import Path
import re
import tomllib
import unittest

from parapro_aeo_mcp import __version__
from parapro_aeo_mcp.tools import TOOLS, call, validate

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


class Distribution(unittest.TestCase):
    def test_manifest_and_metadata(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        self.assertEqual(project["dependencies"], ["geo-seo-kit==1.0.0"])
        studio = tomllib.loads((ROOT.parent / "geo-seo-studio/pyproject.toml").read_text("utf-8"))["project"]
        self.assertEqual(studio["version"], __version__)
        self.assertEqual(studio["dependencies"], [*project["dependencies"], f"geo-seo-kit-mcp=={__version__}"])
        self.assertEqual(project["name"], "geo-seo-kit-mcp")
        self.assertEqual(project["scripts"][project["name"]], "parapro_aeo_mcp.__main__:main")
        self.assertEqual(project["scripts"]["geo-seo-mcp"], "parapro_aeo_mcp.__main__:main")
        self.assertIn("mcp-name: " + manifest["name"], README)
        self.assertEqual(__version__, "1.0.0")
        self.assertEqual(manifest["version"], __version__)
        self.assertEqual(project["version"], __version__)
        self.assertEqual(manifest["packages"][0]["version"], __version__)
        self.assertEqual(manifest["packages"][0]["identifier"], project["name"])
        self.assertEqual(manifest["packages"][0]["transport"], {"type": "stdio"})
        self.assertRegex(manifest["name"], r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")
        self.assertFalse(manifest["name"].startswith("io.github.example/"))
        self.assertEqual(manifest["name"], "io.github.ParaProServices/geo-seo-mcp")
        self.assertLessEqual(len(manifest["description"]), 100)
        self.assertNotEqual(manifest["packages"][0]["version"], "latest")
        self.assertTrue(manifest["$schema"].startswith("https://static.modelcontextprotocol.io/schemas/"))
        for name in TOOLS:
            self.assertRegex(name, r"^[a-zA-Z0-9_-]{1,64}$")
        self.assertEqual(project["license"], "MIT AND CC-BY-SA-3.0")
        self.assertEqual(project["license-files"], ["LICENSE", "NOTICE"])
        self.assertTrue((ROOT / "LICENSE").is_file())
        self.assertTrue((ROOT / "NOTICE").is_file())
        self.assertTrue((ROOT / "SECURITY.md").is_file())
        desc_lower = project["description"].lower()
        for word in ("analytics", "parity", "schema"):
            self.assertIn(word, desc_lower)

    def test_server_json_pinned_offline_contract(self):
        fixture = json.loads(
            (ROOT / "tests/fixtures/server_schema_contract.json").read_text(encoding="utf-8")
        )
        manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        for key in fixture["required_top_level"]:
            self.assertIn(key, manifest)
        self.assertTrue(manifest["$schema"].startswith(fixture["$schema_prefix"]))
        self.assertRegex(manifest["name"], fixture["name_regex"])
        self.assertLessEqual(len(manifest["description"]), fixture["max_description_length"])
        self.assertIsInstance(manifest["packages"], list)
        self.assertGreaterEqual(len(manifest["packages"]), 1)
        for pkg in manifest["packages"]:
            for key in fixture["required_package_fields"]:
                self.assertIn(key, pkg)
            self.assertIn(pkg["registryType"], fixture["allowed_registry_types"])
            self.assertIn(pkg["transport"]["type"], fixture["allowed_transports"])

    def test_client_snippets(self):
        configs = re.findall(
            r"```(json|toml)\n(.*?)\n```", README.split("## Tool arguments")[0], re.S
        )
        self.assertEqual(len(configs), 6)
        for client in ("Antigravity", "Claude Code", "Codex", "Cursor", "Grok CLI", "Kimi Code"):
            self.assertIn(f"### {client}", README)
        for fmt, data in configs:
            servers = (
                json.loads(data)["mcpServers"]
                if fmt == "json"
                else tomllib.loads(data)["mcp_servers"]
            )
            config = servers["geo_seo"]
            self.assertEqual(config["command"], "geo-seo-mcp")
            self.assertEqual(config["args"], [])
            self.assertEqual(config.get("type", "stdio"), "stdio")
        security_text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("Twenty-seven tools analyze input in memory.", security_text)
        self.assertNotIn("Twenty-three tools analyze input in memory.", security_text)
        self.assertNotIn("Twenty-two tools analyze input in memory.", security_text)
        self.assertNotIn("Twenty tools analyze input in memory.", security_text)
        self.assertNotIn("Thirteen tools analyze input in memory.", security_text)
        self.assertNotIn("Three tools analyze input in memory.", security_text)

    def test_tool_examples(self):
        examples = re.findall(r"### `(aeo_\w+)`.*?```json\n(.*?)\n```", README, re.S)
        self.assertEqual(len(examples), 29)
        self.assertEqual({name for name, _ in examples}, set(TOOLS))
        for name, data in examples:
            args = json.loads(data)
            validate(args, TOOLS[name][1])
            if "url" not in args:
                self.assertIn("ok", call(name, args))
