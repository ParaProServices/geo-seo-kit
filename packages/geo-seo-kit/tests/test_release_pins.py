"""Release inventory by content, independent of source line offsets."""

import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tomllib
import unittest

from parapro_aeo import cli

ROOT = Path(__file__).resolve().parents[3]
KIT = "packages/geo-seo-kit/"
MCP = "packages/geo-seo-mcp/"
SKILLS = "packages/geo-seo-skills/"
SETUP = "packages/geo-seo-setup/"
VERSION = "1.3.0"
LICENSE = "MIT AND CC-BY-SA-3.0"
CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
PYTHON = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"


def literal(source, name):
    node, = (n for n in ast.parse(source).body if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))
    return ast.literal_eval(node.value)


class Release(unittest.TestCase):
    def test_release_inventory(self):
        checked = set()

        def read(path, *required):
            text = (ROOT / path).read_text("utf-8")
            checked.add(path)
            for token in required:
                self.assertIn(token, text, f"{path} missing {token!r}")
            return text

        for slug in ("kit", "mcp", "cron", "setup", "site-verify", "pre-commit-hooks", "studio"):
            directory = "" if slug == "pre-commit-hooks" else f"packages/geo-seo-{slug}/"
            config = tomllib.loads(read(directory + "pyproject.toml"))
            project = config["project"]
            self.assertEqual(project["name"], "geo-seo-kit-mcp" if slug == "mcp" else "geo-seo-" + slug)
            self.assertEqual(project["version"], VERSION)
            floor = "3.12" if slug in ("setup", "site-verify") else "3.11"
            self.assertEqual(project["requires-python"], ">=" + floor)
            if slug == "kit":
                for version in ("3.11", "3.12"):
                    self.assertIn("Programming Language :: Python :: " + version, project["classifiers"])
                self.assertEqual(project["dependencies"], [])
                self.assertEqual(config["tool"]["setuptools"]["package-data"]["parapro_aeo"],
                                 ["schema.json", "data/*.json", "examples/*.json", "examples/offline/*.html"])
            if slug in ("mcp", "cron"):
                self.assertEqual(project["dependencies"], ["geo-seo-kit==" + VERSION])
            elif slug == "studio":
                self.assertEqual(project["dependencies"], ["geo-seo-kit==" + VERSION, "geo-seo-kit-mcp==" + VERSION])
                self.assertEqual(project["optional-dependencies"], {"agui": ["ag-ui-protocol==1.0.0"]})
                self.assertEqual(project["scripts"], {"geo-seo-studio": "parapro_aeo_studio.cli:main"})
                self.assertEqual(config["tool"]["setuptools"]["package-data"]["parapro_aeo_studio"],
                                 ["static/index.html", "static/app.js", "static/app.css"])
            else:
                self.assertEqual(project["dependencies"], [])
        for slug, mod in (("kit", "parapro_aeo"), ("mcp", "parapro_aeo_mcp"), ("cron", "parapro_aeo_langgraph"),
                          ("studio", "parapro_aeo_studio")):
            source = read(f"packages/geo-seo-{slug}/src/{mod}/__init__.py")
            self.assertEqual(literal(source, "__version__"), VERSION)

        server = json.loads(read(MCP + "server.json"))
        self.assertEqual(server["version"], VERSION)
        package, = server["packages"]
        self.assertEqual(package["version"], VERSION)
        self.assertEqual(package["identifier"], "geo-seo-kit-mcp")
        claude = json.loads(read(".claude-plugin/plugin.json"))
        market = json.loads(read(".claude-plugin/marketplace.json"))
        plugin, = market["plugins"]
        codex = json.loads(read(".codex-plugin/plugin.json"))
        self.assertNotIn("license", market["metadata"])
        for item in (market["metadata"], plugin, codex, claude):
            self.assertEqual(item["version"], VERSION)
            self.assertIn("36-tool", item["description"])
            self.assertIn("Zero third-party runtime dependencies (Python stdlib)", item["description"])
            if item is not market["metadata"]:
                self.assertEqual(item["license"], LICENSE)
        self.assertEqual(codex["skills"], "./skills/")
        self.assertEqual(codex["mcpServers"], "./.codex-plugin/mcp.json")
        self.assertIn("36-tool", codex["interface"]["longDescription"])
        self.assertEqual(claude["mcpServers"]["geo_seo"],
                         {"type": "stdio", "command": "uvx", "args": ["geo-seo-kit-mcp"]})
        self.assertFalse((ROOT / ".mcp.json").exists())

        read(KIT + "CITATION.cff", "version: 1.3.0")
        read(KIT + "CONTRIBUTING.md", "Use Python 3.11 or newer.")
        read(KIT + "README.md", "Python 3.11+", "older than 3.11", "uv tool install --python 3.11 .",
             "## Commands and inputs", "44 CLI commands", "Direct commands are `geo-seo-lint`",
             *(f"| `{name}` |" for name in ("report", "ctr-audit", "cro-audit", "buyer-panel", "credibility", "cohort", "backlink-gap", "render-audit", "bing-ai", "gsc-genai", "decay",
                                              "snippet-telemetry", "pre-commit", "exa-search", "template-uniqueness")))
        self.assertEqual(len(cli.COMMANDS), 44)
        read(KIT + "tests/test_cli.py", 'project["dependencies"], []', 'project["version"], __version__',
             'self.invoke("--version")', "geo_seo_kit-*.whl", "len(cli.COMMANDS), 44")
        read(KIT + "tests/test_fable_delta_regressions.py", "marketplace = json.loads(",
             '".claude-plugin" / "marketplace.json"', 'self.assertNotIn("license", marketplace["metadata"])',
             'marketplace["plugins"][0]["license"], "MIT AND CC-BY-SA-3.0"', "codex_plugin = json.loads(",
             '".codex-plugin" / "plugin.json"', 'codex_plugin["license"], "MIT AND CC-BY-SA-3.0"')
        read(KIT + "tests/test_playbooks_cli_syntax.py",
             *("import " + module for module in ("argparse", "contextlib", "hashlib", "importlib.util",
                                                  "io", "re", "shlex", "sys", "unittest")),
             "from pathlib import Path", "from unittest.mock import patch", "cls.setup_mod = (",
             '"aeo_universal_setup_playbook_test", SETUP_MODULE_PATH', "if sys.version_info >= (3, 12)",
             "sys.version_info < (3, 12)", "def test_all_setup_playbook_commands_parse_cleanly", "self.setup_mod.parser()")

        read(SKILLS + "README.md", "local 1.3.0 interfaces", "CLI companion (Python 3.11+",
             "uv tool install --python 3.11 geo-seo-kit==1.3.0", "pip install geo-seo-kit==1.3.0",
             "geo-seo --version", "# Expected: geo-seo 1.3.0", "MCP companion (optional, Python 3.11+",
             "pip install geo-seo-kit-mcp==1.3.0", "36 `aeo_*` tools")
        read(SKILLS + "test_validate_skills.py", "README documents 36 MCP tools",
             'readme = (v.ROOT / "README.md").read_text', 'self.assertIn("36 `aeo_*` tools", readme)')
        read(SKILLS + "skills/aeo-audit-suite/SKILL.md", "pip install geo-seo-kit==1.3.0")
        read("docs/playbooks/README.md", "36 read-only `geo-seo-mcp`", "36-tool read-only",
             "OK 36 tools", "36 read-only `aeo_*` tools")
        read(SETUP + "aeo_universal_setup.py", "pip install geo-seo-kit-mcp==1.3.0", ".claude-plugin/plugin.json")
        read(SETUP + "test_aeo_universal_setup.py", 'patch.object(Path, "is_junction"', "geo-seo 1.3.0",
             "Usage: geo-seo-mcp", 'env["PYTHONPATH"] = os.pathsep.join', "geo-seo-kit-mcp==1.3.0",
             "1 files checked, 0 errors")

        security = "Thirty-four tools analyze input in memory."
        read(MCP + "SECURITY.md", security)
        read(MCP + "tests/test_distribution.py", 'project["dependencies"], ["geo-seo-kit==1.3.0"]',
             'manifest["version"], __version__', 'project["version"], __version__',
             'manifest["packages"][0]["version"], __version__', security, "def test_tool_examples",
             "examples = re.findall(", "set(TOOLS)", "for name, data in examples:", "args = json.loads(data)",
             "validate(args, TOOLS[name][1])", 'if "url" not in args:', 'self.assertIn("ok", call(name, args))')
        read(MCP + "tests/test_semantic_audit_mcp.py", "len(TOOLS), 36", 'msg, "OK 36 tools"')
        read(MCP + "tests/test_watch_scoreboard_mcp.py", "len(TOOLS), 36")
        read(MCP + "tests/test_tools.py", "def test_catalogue_and_arguments", "tools = catalogue()",
             "len(tools), 36", 'call(tool["name"], args)')
        stdio = read(MCP + "tests/test_stdio.py", "os.pathsep.join", 'ROOT.parent / "geo-seo-kit"',
                     '("--self-test", "OK 36 tools")')
        self.assertEqual(stdio.count('"PYTHONPATH": SOURCE'), 2)
        expected = literal(stdio, "EXPECTED")
        self.assertEqual(len(expected), 36)
        self.assertTrue({"aeo_audit_serp_ctr", "aeo_audit_conversion_readiness",
                         "aeo_analyze_cohort_retention", "aeo_audit_web_credibility", "aeo_audit_buyer_panel",
                         "aeo_analyze_backlink_gap", "aeo_audit_render", "aeo_analyze_bing_ai", "aeo_analyze_gsc_genai",
                         "aeo_analyze_template_uniqueness"} <= expected)
        docs = read(MCP + "README.md", "Thirty-six read-only Model Context Protocol tools",
                    "Thirty-four tools work offline", "OK 36 tools", "thirty-six tools",
                    "PYTHONPATH=src:../geo-seo-kit/src", '"src;../geo-seo-kit/src"')
        self.assertCountEqual(re.findall(r"^### `(aeo_\w+)`", docs, re.M), expected)
        read("README.md", "zero third-party runtime dependencies", "36 read-only stdio MCP tools",
             "34 offline + 2 network", "Python 3.11+", "Python 3.12+", "geo-seo-kit==1.3.0",
             "pip install ./packages/geo-seo-kit", "pip install ./packages/geo-seo-mcp",
             *(f"`{name}`" for name in expected))

        workflow = read(".github/workflows/ci.yml", "permissions: { contents: read }", 'python-version: "3.12"',
                        "ruff check --select E4,E7,E9,F,W packages", "python scripts/stage_codex_skills.py --check",
                        "python -B packages/geo-seo-skills/validate_plugin.py --live", "python -m build --wheel",
                        "geo-seo-kit-mcp==1.3.0 geo-seo-mcp --self-test", "geo-seo-kit==1.3.0 geo-seo --version",
                        "OK 36 tools", "geo-seo 1.3.0", "scripts/smoke_wheels.py --wheelhouse",
                        "ag-ui-protocol==1.0.0", "@ag-ui/core@0.0.47", "playwright==1.65.3", "C901")
        self.assertEqual(re.findall(r"^  (\w+):$", workflow.split("jobs:")[1], re.M), ["lint", "test", "packaging"])
        self.assertEqual(workflow.count('python: ["~3.11.14", "~3.12.12", "3.13"]'), 2)
        self.assertIn("os: [ubuntu-latest, windows-latest]", workflow)
        self.assertEqual(workflow.count("uvx --no-index --find-links wheelhouse"), 2)
        self.assertNotIn("id-token:", workflow)
        self.assertIn("ruff check --select E4,E7,E9,F,W .", workflow)
        self.assertNotIn("ruff check .", workflow)
        for slug in ("kit", "mcp", "cron", "skills", "setup", "site-verify", "studio"):
            step = workflow.split(f"- name: Run geo-seo-{slug} tests\n")[1].split("      - ")[0]
            self.assertIn(f"working-directory: packages/geo-seo-{slug}", step)
            self.assertEqual("if: matrix.python != '~3.11.14'" in step, slug in ("setup", "site-verify"))
            if slug in ("mcp", "cron"):
                self.assertIn("src:../geo-seo-kit/src", step)
                self.assertIn("src;../geo-seo-kit/src", step)
        registry = read(".github/workflows/publish-mcp-registry.yml", "id-token: write")
        self.assertNotIn("id-token:", registry.split("  publish:")[0])
        self.assertEqual(registry.count("id-token: write"), 1)
        self.assertCountEqual(re.findall(r"uses: (\S+)", workflow), [CHECKOUT, PYTHON] * 3)
        self.assertEqual(re.findall(r"uses: (\S+)", registry), [CHECKOUT])
        read(".pre-commit-hooks.yaml", "rev: v" + VERSION)
        read("scripts/smoke_wheels.py", "geo-seo-studio==1.3.0", "geo-seo-kit-mcp==1.3.0")
        self.assertEqual(len(checked - {"pyproject.toml", ".claude-plugin/plugin.json"}), 37)

    def test_tracked_public_content(self):
        forbidden = {
            9: "562fbf85ded26f5f9f7a8039db0bbb876d5cddde991fa21daa910484e63afb22",
            13: "8049be89855e9497c71f9df7bffc11f6e89910ef7e16d757abb1961e864d8993",
        }
        crawler = "a7e948db7f60306adbb5333b13fa28270c58e8cb8aa7a4bb94046114079cc1b7"
        email = re.compile(rb"[\w.%+-]+@([\w.-]+\.[a-z]{2,})")
        examples = (b"example.com", b"example.org", b"example.net", b"example.invalid")
        paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).split(b"\0")
        words = set()
        for path in filter(None, paths):
            data = (path + b"\n" + (ROOT / path.decode()).read_bytes()).lower()
            words.update(re.findall(rb"[a-z]{9,}", data))
            for match in email.finditer(data):
                domain = match[1]
                if hashlib.sha256(match[0]).hexdigest() == crawler:
                    continue
                self.assertTrue(domain.endswith(b".example") or any(
                    domain == host or domain.endswith(b"." + host) for host in examples
                ), f"Unexpected email in {path!r}")
        # Scan overlapping substrings, including identifiers and mixed-case names.
        for length, digest in forbidden.items():
            for word in words:
                for pos in range(len(word) - length + 1):
                    if hashlib.sha256(word[pos:pos + length]).hexdigest() == digest:
                        self.fail("Private identifier in tracked files")
