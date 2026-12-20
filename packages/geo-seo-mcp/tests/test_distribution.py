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
        self.assertEqual(project["dependencies"], ["geo-seo-kit==1.1.0"])
        studio = tomllib.loads((ROOT.parent / "geo-seo-studio/pyproject.toml").read_text("utf-8"))["project"]
        self.assertEqual(studio["version"], __version__)
        self.assertEqual(studio["dependencies"], [*project["dependencies"], f"geo-seo-kit-mcp=={__version__}"])
        self.assertEqual(project["name"], "geo-seo-kit-mcp")
        self.assertEqual(project["scripts"][project["name"]], "parapro_aeo_mcp.__main__:main")
        self.assertEqual(project["scripts"]["geo-seo-mcp"], "parapro_aeo_mcp.__main__:main")
        self.assertIn("mcp-name: " + manifest["name"], README)
        self.assertEqual(__version__, "1.1.0")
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

    def test_client_snippets(self):
        configs = re.findall(
            r"```(json|toml)\n(.*?)\n```", README.split("## Tool arguments")[0], re.S
        )
        self.assertEqual(len(configs), 5)
        for client in ("Antigravity", "Claude Code", "Codex", "Cursor", "Grok CLI"):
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
        self.assertIn("Twenty-eight tools analyze input in memory.", security_text)
        self.assertNotIn("Twenty-three tools analyze input in memory.", security_text)
        self.assertNotIn("Twenty-two tools analyze input in memory.", security_text)
        self.assertNotIn("Twenty tools analyze input in memory.", security_text)
        self.assertNotIn("Thirteen tools analyze input in memory.", security_text)
        self.assertNotIn("Three tools analyze input in memory.", security_text)

    def test_tool_examples(self):
        examples = re.findall(r"### `(aeo_\w+)`.*?```json\n(.*?)\n```", README, re.S)
        self.assertEqual(len(examples), 30)
        self.assertEqual({name for name, _ in examples}, set(TOOLS))
        for name, data in examples:
            args = json.loads(data)
            validate(args, TOOLS[name][1])
            if "url" not in args:
                self.assertIn("ok", call(name, args))
