"""Offline CLI tests. Even temporary projects stay beside this file."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

if sys.version_info >= (3, 12):
    import aeo_universal_setup as setup


HERE = Path(__file__).resolve().parent
CONFIGS = {
    "claude": ".mcp.json",
    "grok": ".grok/config.toml",
    "codex": ".codex/config.toml",
    "antigravity": ".agents/mcp_config.json",
    "cursor": ".cursor/mcp.json",
    "kimi": ".kimi-code/mcp.json",
}
SKILLS = {
    "claude": ".claude/skills",
    "grok": ".grok/skills",
    "codex": ".agents/skills",
    "antigravity": ".agents/skills",
    "cursor": ".agents/skills",
    "kimi": ".kimi-code/skills",
}
STDIO = {"command": "geo-seo-mcp", "args": []}
MANIFEST = '---\nname: aeo-test\ndescription: "Review: local fixtures."\n---\n\n# Test\nReview.\n'


def save(file, content):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content if isinstance(content, bytes) else content.encode())
    return file


def snapshot(root):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            if p.is_file() else None for p in root.rglob("*")}


class PythonFloor(unittest.TestCase):
    def test_setup_python_floor(self):
        run = subprocess.run([sys.executable, HERE / "aeo_universal_setup.py", "--help"],
                             capture_output=True, text=True, timeout=10)
        if sys.version_info < (3, 12):
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("needs Python 3.12 or newer", run.stderr)
        else:
            self.assertEqual(run.returncode, 0)


@unittest.skipIf(sys.version_info < (3, 12), "geo-seo-setup requires Python 3.12+")
class InstallerCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "sample project"
        self.pack = self.base / "pack"
        self.src = self.pack / "skills"
        self.manifest = save(self.src / "aeo-test/SKILL.md", MANIFEST)

    def cli(self, *args, expected=0):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            status = setup.main(list(map(str, args)))
        self.assertEqual(status, expected, out.getvalue())
        return out.getvalue()

    def generate(self, *flags, platform="all", expected=0):
        return self.cli("generate", "--project-dir", self.root, "--platform", platform,
                        *flags, expected=expected)

    def install(self, *flags, platform="all", source=None, expected=0):
        return self.cli("install-skills", "--skills-src", source or self.src,
                        "--target-dir", self.root, "--platform", platform, *flags, expected=expected)

    def doctor(self, *flags, expected=0):
        return self.cli("doctor", "--project-dir", self.root, *flags, expected=expected)


class Generation(InstallerCase):
    def test_default_and_explicit_preview_create_nothing(self):
        for flags in ((), ("--dry-run",)):
            out = self.generate(*flags)
            self.assertIn("DRY RUN", out)
            self.assertIn("geo-seo-mcp", out)
            self.assertEqual(out.count("create "), 6)
            self.assertFalse(self.root.exists())

    def test_preview_existing_config_unchanged(self):
        save(self.root / ".mcp.json", '{"mcpServers":{"existing":{"command":"other"}}}')
        before = snapshot(self.root)
        self.generate()
        self.generate("--dry-run")
        self.assertEqual(snapshot(self.root), before)

    def test_apply_cannot_be_abbreviated_or_combined_with_preview(self):
        for flags in (("--app",), ("--apply", "--dry-run")):
            with self.assertRaises(SystemExit) as exc:
                self.generate(*flags)
            self.assertEqual(exc.exception.code, 2)
            with self.assertRaises(SystemExit):
                self.install(*flags)
        self.assertFalse(self.root.exists())

    def test_each_native_schema_in_isolation(self):
        for platform, rel in CONFIGS.items():
            with self.subTest(platform=platform):
                self.root = self.base / platform
                self.generate("--apply", platform=platform)
                files = [p for p in self.root.rglob("*") if p.is_file()]
                self.assertEqual(files, [self.root / rel])
                text = files[0].read_text(encoding="utf-8")
                if platform in ("grok", "codex"):
                    self.assertEqual(tomllib.loads(text), {"mcp_servers": {"geo_seo": STDIO}})
                else:
                    entry = STDIO if platform in ("antigravity", "kimi") else {**STDIO, "type": "stdio"}
                    self.assertEqual(json.loads(text), {"mcpServers": {"geo_seo": entry}})
                self.doctor()

    def test_all_second_apply_skips_replacement(self):
        self.generate("--apply")
        before = snapshot(self.root)
        with patch.object(os, "replace") as replace:
            self.assertEqual(self.generate("--apply").count("unchanged"), 6)
            replace.assert_not_called()
        self.assertEqual(snapshot(self.root), before)
        self.assertIn("6 files checked", self.doctor())

    def test_antigravity_explicit_global_layout_stays_under_root(self):
        rel = ".gemini/config/mcp_config.json"
        path = save(self.root / rel, '{"mcpServers":{"keep":{"command":"old"}}}')
        self.generate("--antigravity-global", "--apply", platform="antigravity")
        self.assertEqual(json.loads(path.read_bytes())["mcpServers"],
                         {"keep": {"command": "old"}, "geo_seo": STDIO})
        self.assertFalse((self.root / ".agents").exists())
        self.doctor()

    def test_merge_preserves_json_values_escaped_keys_and_nesting(self):
        original = (r'{"precision":1.234567890123456789,"nested":{"mcpServers":{}},'
                    r'"mcp\u0053ervers":{"previous":{"command":"local","args":["a,b}"]}}}')
        for platform in ("claude", "cursor", "antigravity"):
            with self.subTest(platform=platform):
                path = save(self.root / CONFIGS[platform], original)
                self.generate("--apply", platform=platform)
                text = path.read_bytes().decode()
                self.assertIn("1.234567890123456789", text)
                value = json.loads(text)
                self.assertEqual(value["mcpServers"].pop("geo_seo")["command"], STDIO["command"])
                self.assertEqual(value, json.loads(original))
                self.generate("--apply", platform=platform)
                self.assertEqual(path.read_bytes(), text.encode())

    def test_missing_or_empty_json_server_map(self):
        for text in ('{"other": ["a"]}', '{"mcpServers": { }}', '{}'):
            path = save(self.root / ".mcp.json", text)
            self.generate("--apply", platform="claude")
            data = json.loads(path.read_bytes())
            self.assertIn("geo_seo", data["mcpServers"])
            if "other" in text:
                self.assertEqual(data["other"], ["a"])

    def test_toml_merge_retains_comments_dates_and_nested_tables(self):
        original = (b'# local\r\ndate = 2025-01-01\r\n[mcp_servers."other.server"]\r\n'
                    b'command = "existing"\r\n[mcp_servers."other.server".env]\r\nMODE = "test"')
        for platform in ("grok", "codex"):
            with self.subTest(platform=platform):
                path = save(self.root / CONFIGS[platform], original)
                self.generate("--apply", platform=platform)
                after = path.read_bytes()
                self.assertTrue(after.startswith(original))
                data = tomllib.loads(after.decode())
                self.assertEqual(data["mcp_servers"].pop("geo_seo"), STDIO)
                self.assertEqual(data, tomllib.loads(original.decode()))
                self.generate("--apply", platform=platform)
                self.assertEqual(path.read_bytes(), after)

    def test_toml_inline_and_dotted_tables(self):
        for source in ('mcp_servers = {} # kept',
                       'mcp_servers = { old = {command="a}b", args=["x"]} } # kept',
                       'mcp_servers.old.command = "legacy" # kept'):
            with self.subTest(source=source):
                path = save(self.root / ".grok/config.toml", source)
                self.generate("--apply", platform="grok")
                text = path.read_bytes().decode()
                self.assertIn("# kept", text)
                result = tomllib.loads(text)
                self.assertEqual(result["mcp_servers"].pop("geo_seo"), STDIO)
                self.assertEqual(result, tomllib.loads(source))

    def test_same_name_conflict_prevents_entire_batch(self):
        for platform, rel in CONFIGS.items():
            with self.subTest(platform=platform):
                self.root = self.base / platform
                save(self.root / rel, 'mcp_servers.geo_seo.command = "local"'
                     if rel.endswith(".toml") else '{"mcpServers":{"geo_seo":{"command":"local"}}}')
                before = snapshot(self.root)
                self.assertIn("conflict", self.generate("--apply", expected=1))
                self.assertEqual(snapshot(self.root), before)

    def test_compatible_external_settings_preserved(self):
        path = save(self.root / ".codex/config.toml",
                    '[mcp_servers.geo_seo]\ncommand = "geo-seo-mcp"\nenabled = false')
        before = path.read_bytes()
        self.generate("--apply")
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_inputs_are_never_replaced(self):
        for source in ("", "{", "[]", '{"mcpServers":[]}', '{"a":1,"a":2}', '{"a":NaN}', b"\xff"):
            with self.subTest(source=source):
                path = save(self.root / ".cursor/mcp.json", source)
                before = path.read_bytes()
                self.generate("--apply", expected=1)
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse((self.root / ".mcp.json").exists())
        for source in ("[unfinished", "mcp_servers = 1", "a=1\na=2"):
            path = save(self.root / ".grok/config.toml", source)
            self.generate("--apply", platform="grok", expected=1)
            self.assertEqual(path.read_bytes().decode(), source)

    def test_replace_failure_keeps_original_and_cleans_temp(self):
        path = save(self.root / ".mcp.json", "{}")
        real_replace = os.replace

        def fail_primary(src, dest):
            if Path(dest) == path:
                raise PermissionError()
            return real_replace(src, dest)

        with patch.object(os, "replace", side_effect=fail_primary) as replace:
            self.generate("--apply", expected=1)
        src, dest = replace.call_args.args
        self.assertEqual(Path(src).parent, path.parent)
        self.assertEqual(dest, path)
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(path.read_bytes(), b"{}")

        # Atomic backup failure preserves pre-existing .aeo-bak intact
        bak = path.with_name(".mcp.json.aeo-bak")
        bak.write_bytes(b'{"prior_backup":true}')
        with patch.object(os, "replace", side_effect=PermissionError()):
            self.generate("--apply", expected=1)
        self.assertEqual(bak.read_bytes(), b'{"prior_backup":true}')
        self.assertEqual(path.read_bytes(), b"{}")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".mcp.json", ".mcp.json.aeo-bak"])

        # Primary replace failure after backup replace succeeds restores pre-existing .aeo-bak
        with patch.object(os, "replace", side_effect=fail_primary):
            self.generate("--apply", expected=1)
        self.assertEqual(bak.read_bytes(), b'{"prior_backup":true}')
        self.assertEqual(path.read_bytes(), b"{}")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".mcp.json", ".mcp.json.aeo-bak"])

    def test_toml_merge_preserves_non_bmp_unicode_command_path(self):
        cmd = "bin/\U0001f680/geo-seo-mcp"
        self.generate("--platform", "codex", "--command", cmd, "--apply")
        cfg = self.root / CONFIGS["codex"]
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(data["mcp_servers"]["geo_seo"]["command"], cmd)
        self.doctor("--command", cmd)
        with self.assertRaises(setup.Problem):
            setup._toml_string("bad\ud800path")
        # Inline table with NaN value still merges safely
        nan_cfg = self.root / CONFIGS["grok"]
        save(nan_cfg, 'mcp_servers = { old = { command = "x", token_limit = nan } }\n')
        self.generate("--platform", "grok", "--apply")
        parsed = tomllib.loads(nan_cfg.read_text(encoding="utf-8"))
        self.assertEqual(parsed["mcp_servers"]["geo_seo"], STDIO)

    def test_concurrent_edit_detected_before_replace(self):
        path = save(self.root / ".mcp.json", "{}")
        change, = setup.config_plan(self.root, ["claude"], False)
        save(path, '{"new":true}')
        with self.assertRaises(setup.Problem):
            change.write()
        self.assertEqual(path.read_bytes(), b'{"new":true}')


class Skills(InstallerCase):
    def test_preview_is_read_only_even_for_new_project(self):
        before = snapshot(self.base)
        self.assertIn("DRY RUN", self.install())
        self.install("--dry-run")
        self.assertEqual(snapshot(self.base), before)

    def test_native_skill_dirs_and_support_files(self):
        save(self.manifest.parent / "references/data.bin", b"\x00\xff")
        for platform, rel in SKILLS.items():
            with self.subTest(platform=platform):
                self.root = self.base / platform
                self.install("--apply", platform=platform)
                dest = self.root / rel / "aeo-test"
                self.assertEqual((dest / "SKILL.md").read_bytes(), self.manifest.read_bytes())
                self.assertEqual((dest / "references/data.bin").read_bytes(), b"\x00\xff")
                self.assertEqual(len(list(self.root.rglob("SKILL.md"))), 1)
                self.doctor()

    def test_all_deduplicates_and_reinstall_is_noop(self):
        self.install("--apply", source=self.pack)
        self.assertEqual(len(list(self.root.rglob("SKILL.md"))), 4)
        before = snapshot(self.root)
        with patch.object(os, "replace") as replace:
            self.install("--apply", source=self.manifest.parent)
            replace.assert_not_called()
        self.assertEqual(before, snapshot(self.root))

    def test_edited_file_cancels_whole_copy(self):
        save(self.root / ".agents/skills/aeo-test/SKILL.md", "edited")
        before = snapshot(self.root)
        self.assertIn("conflict", self.install("--apply", expected=1))
        self.assertEqual(before, snapshot(self.root))

    def test_empty_missing_or_incomplete_source(self):
        self.install("--apply", source=self.base / "missing", expected=1)
        empty = self.base / "empty"
        empty.mkdir()
        self.install("--apply", source=empty, expected=1)
        (self.src / "incomplete").mkdir()
        self.install("--apply", expected=1)
        self.assertFalse(self.root.exists())

    def test_bad_frontmatter_rejected_by_install_and_doctor(self):
        dest = self.root / ".agents/skills/aeo-test/SKILL.md"
        for raw in (b"\xff", "no yaml", MANIFEST.replace("---\n\n", ""),
                    MANIFEST.replace("aeo-test", "wrong"), MANIFEST.replace("name:", "Name:"),
                    MANIFEST.replace("description:", "description: first\ndescription:"),
                    MANIFEST.replace('fixtures."', "fixtures."), MANIFEST.replace("description:", "other:"),
                    MANIFEST.replace('"Review: local fixtures."', "null"),
                    MANIFEST.replace('"Review: local fixtures."', "null # placeholder"),
                    MANIFEST.replace('"Review: local fixtures."', "|\n    first\n  second"),
                    MANIFEST + "\x00",
                    MANIFEST.replace('"Review: local fixtures."', '""'),
                    MANIFEST.replace('"Review: local fixtures."', "a" * 1025),
                    MANIFEST.split("#")[0]):
            with self.subTest(raw=str(raw)[:60]):
                save(self.manifest, raw)
                self.install("--apply", expected=1)
                self.assertFalse((self.root / ".claude").exists())
                save(dest, raw)
                self.doctor(expected=1)

    def test_yaml_subset(self):
        for value in ("'Check ''all'' pages'", "Simple title", ">-\n  Check\n  local pages",
                      "|\n  Inspect: screenshots"):
            save(self.manifest, MANIFEST.replace('"Review: local fixtures."', value))
            self.install()

    def test_linked_destination_rejected(self):
        self.root.mkdir()
        dest = self.root / ".agents"
        with patch.object(Path, "is_junction", lambda p: p == dest):
            self.install("--apply", expected=1)
            self.generate("--apply", expected=1)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_source_link_rejected(self):
        with patch.object(Path, "is_symlink", lambda p: p == self.manifest):
            self.install("--apply", expected=1)
        self.assertFalse(self.root.exists())

    def test_skill_write_failure_removes_staging_file(self):
        with patch.object(os, "replace", side_effect=PermissionError()):
            self.install("--apply", expected=1)
        self.assertFalse(any(p.is_file() for p in self.root.rglob("*")))
        self.assertEqual(self.manifest.read_bytes(), MANIFEST.encode())


class Diagnostics(InstallerCase):
    def test_inline_plugin_without_root_mcp(self):
        entry = {"command": "uvx", "args": ["geo-seo-kit-mcp"], "type": "stdio"}
        path = self.root / ".claude-plugin/plugin.json"
        for package in ("geo-seo-kit-mcp", "geo-seo-kit-mcp==1.0.0"):
            entry["args"] = [package]
            save(path, json.dumps({"mcpServers": {"geo_seo": entry}}))
            self.assertIn("1 files checked, 0 errors", self.doctor())
            self.assertFalse((self.root / ".mcp.json").exists())
        for change in ({"args": ["other"]}, {"args": ["geo-seo-kit-mcp", "--other"]},
                       {"env": {"X": "1"}}, {"url": "https://example.com"}, {"type": "http"}):
            self.assertFalse(setup.compatible({**entry, **change}))


    def test_missing_or_empty_project(self):
        self.doctor(expected=1)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        self.assertIn("no supported", self.doctor(expected=1))
        capture = save(self.base / "capture.json", '{"tools":[]}')
        self.assertIn("no supported", self.doctor("--tools-list", capture, expected=1))

    def test_collects_independent_errors_read_only(self):
        for rel in CONFIGS.values():
            save(self.root / rel, "[bad" if rel.endswith(".toml") else "{bad")
        save(self.root / ".cursor/skills/aeo-test/SKILL.md", "missing header")
        (self.root / ".grok/skills/broken").mkdir(parents=True)
        before = snapshot(self.root)
        output = self.doctor(expected=1)
        self.assertEqual(output.count("invalid TOML"), 2)
        self.assertEqual(output.count("invalid JSON"), 4)
        self.assertIn("missing YAML", output)
        self.assertIn("missing SKILL.md", output)
        self.assertEqual(snapshot(self.root), before)

    def test_invalid_structure_or_command(self):
        for value in ({"mcp_servers": {}}, {"mcpServers": []},
                      {"mcpServers": {"other": 1}}, {"mcpServers": {"other": {}}},
                      {"mcpServers": {"geo_seo": {"command": "unexpected"}}},
                      {"mcpServers": {"other": {"args": "oops", "command": "other"}}}):
            with self.subTest(data=value):
                save(self.root / ".mcp.json", json.dumps(value))
                self.doctor(expected=1)

    def test_tool_names_in_json_toml_and_settings(self):
        self.generate("--apply")
        for key in ("tools", "enabledTools", "disabledTools", "enabled_tools", "disabled_tools"):
            for name in ("", "dot.name", "has spaces", "bad/name", "ü", "A" * 65, "end\n"):
                with self.subTest(key=key, name=name):
                    names = {name: {"eager": True}} if key == "tools" else [name]
                    save(self.root / CONFIGS["antigravity"],
                         json.dumps({"mcpServers": {"geo_seo": {**STDIO, key: names}}}))
                    self.assertIn("unsafe tool", self.doctor(expected=1))
        for name in ("A-b_012", "a" * 52):
            save(self.root / CONFIGS["antigravity"], json.dumps(
                {"mcpServers": {"geo_seo": {**STDIO, "enabledTools": [name]}}}))
            self.doctor()
        path = self.root / CONFIGS["codex"]
        save(path, path.read_bytes() + b'enabled_tools = ["x.y"]\n')
        self.assertIn("unsafe tool", self.doctor(expected=1))

    def test_raw_and_qualified_length_limits(self):
        self.assertTrue(setup.safe_tool("X" * 64))
        self.assertFalse(setup.safe_tool("X" * 65))
        self.assertTrue(setup.safe_tool("X" * 52, "geo_seo"))
        self.assertFalse(setup.safe_tool("X" * 53, "geo_seo"))

    def test_skill_tool_examples(self):
        for tool in ("aeo_lint_html", "aeo.lint", "x" * 53):
            block = json.dumps({"name": tool, "arguments": {}})
            save(self.manifest, MANIFEST + "```json\n" + block + "\n```\n")
            save(self.root / ".agents/skills/aeo-test/SKILL.md", self.manifest.read_bytes())
            if tool == "aeo_lint_html":
                self.doctor()
                self.install()
            else:
                self.assertIn("unsafe tool", self.doctor(expected=1))
                self.install("--apply", expected=1)

    def test_toml_comment_and_nonsecret_numeric_limit(self):
        path = save(
            self.root / ".codex/config.toml",
            'max_tokens = 500\ntoken_limit = 500\ntoken_budget = 2048\n'
            'total_token_count = 1000\ncached_token_count = 250\nmax_output_token_count = 4096\n',
        )
        self.doctor()
        self.assertFalse(setup.secret({"token_limit": 500}))
        self.assertFalse(setup.secret({"total_token_count": 500}))
        self.assertFalse(setup.secret({"cached_token_count": 500}))
        self.assertFalse(setup.secret({"max_output_token_count": 500}))
        self.assertTrue(setup.secret({"token_limit": "literal-secret-value"}))
        self.assertTrue(setup.secret({"token": "plain-literal"}))
        marker = "legacy-retired-example.invalid"
        save(path, "# password=" + marker)
        output = self.doctor(expected=1)
        self.assertIn("possible literal secret", output)
        self.assertNotIn(marker, output)

    def test_doctor_accepts_custom_command_flag(self):
        for cmd in ("my-wrapper", os.path.abspath(str(self.base / "my-wrapper.exe"))):
            with self.subTest(cmd=cmd):
                self.root = self.base / ("custom-" + os.path.basename(cmd))
                with patch.object(setup.shutil, "which", return_value=None):
                    self.generate("--platform", "claude", "--command", cmd, "--apply")
                    out = self.doctor("--command", cmd)
                self.assertIn("0 errors", out)
                self.assertIn(cmd, out)
                # Without --command, default doctor still rejects mismatched custom wrapper
                self.doctor(expected=1)
        # Invalid --command values are rejected by doctor too
        for bad in ("", "   ", "line1\nline2"):
            with self.subTest(bad=bad):
                self.doctor("--command", bad, expected=1)
        # Secret-like --command values are never echoed in warnings
        secret_cmd = "https://user:pass123456@example.invalid/wrapper"
        self.root = self.base / "redact-cmd"
        with patch.object(setup.shutil, "which", return_value=None):
            gen_out = self.generate("--platform", "claude", "--command", secret_cmd, "--apply")
            doc_out = self.doctor("--command", secret_cmd, expected=1)
        self.assertNotIn(secret_cmd, gen_out)
        self.assertNotIn(secret_cmd, doc_out)
        self.assertIn("<redacted command>", doc_out)

    def test_saved_tools_list(self):
        self.generate("--apply")
        file = self.base / "response.json"
        for payload in ({"tools": [{"name": "aeo_lint_html"}]},
                        {"result": {"tools": [{"name": "aeo_check_brand_claims"}]}}):
            save(file, json.dumps(payload))
            self.doctor("--tools-list", file)
        for payload in ({}, {"tools": [None]}, {"tools": [{}]},
                        {"tools": [{"name": "dot.tool"}]}, {"tools": [{"name": "a" * 57}]}):
            save(file, json.dumps(payload))
            self.doctor("--tools-list", file, expected=1)

    def test_secret_findings_and_errors_never_echo_values(self):
        marker = "legacy-retired-example.invalid"
        for fields in ({"env": {"SERVICE_API_KEY": marker}},
                       {"env": {"clientSecret": marker}},
                       {"headers": {"Authorization": "Bearer " + marker}},
                       {"args": ["--token", marker]}, {"args": ["--password=" + marker]},
                       {"args": ["--api-key=" + marker]},
                       {"url": "https://example.invalid/service?access_token=" + marker},
                       {"url": "https://demo:" + marker + "@example.invalid/"}):
            with self.subTest(field=list(fields)):
                save(self.root / ".mcp.json", json.dumps({"mcpServers": {
                    "other": {"command": "run", **fields}}}))
                out = self.doctor(expected=1)
                self.assertIn("possible literal secret", out)
                self.assertNotIn(marker, out)
                self.assertNotIn(marker, self.generate())
        save(self.root / ".mcp.json", '{"mcpServers":{' + marker)
        self.assertNotIn(marker, self.doctor(expected=1))
        self.assertNotIn(marker, self.generate("--apply", expected=1))

    def test_toml_nested_and_inline_secrets(self):
        marker = "legacy-retired-example.invalid"
        for rel in (".grok/config.toml", ".codex/config.toml"):
            save(self.root / rel, '[mcp_servers.other]\ncommand="run"\n'
                 f'env = {{SERVICE_TOKEN = "{marker}"}}\n')
        output = self.doctor(expected=1)
        self.assertEqual(output.count("possible literal secret"), 2)
        self.assertNotIn(marker, output)

    def test_placeholder_references_are_not_literals(self):
        cursor = {"mcpServers": {"other": {"command": "local",
                  "env": {"SERVICE_API_KEY": "$" + "{env:SERVICE_API_KEY}"}}}}
        save(self.root / ".cursor/mcp.json", json.dumps(cursor))
        save(self.root / ".grok/config.toml", '[mcp_servers.remote]\n'
             'url = "https://example.invalid/"\nheaders = {Authorization="Bearer $' + '{TOKEN}"}')
        save(self.root / ".codex/config.toml", '[mcp_servers.remote]\n'
             'url="https://example.invalid/"\nbearer_token_env_var="SERVICE_TOKEN"')
        self.doctor()

    def test_subprocess_end_to_end(self):
        for command in (["generate", "--platform", "all", "--project-dir", self.root, "--apply"],
                        ["install-skills", "--platform", "all", "--skills-src", self.src,
                         "--target-dir", self.root, "--apply"], ["doctor", "--project-dir", self.root]):
            run = subprocess.run([sys.executable, "-B", HERE / "aeo_universal_setup.py", *command],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("10 files checked, 0 errors", run.stdout)

    def test_utf8_bom_configs_and_inline_toml_comment_secret(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".mcp.json").write_bytes(
            b'\xef\xbb\xbf{"mcpServers": {"other": {"command": "tool", "args": []}}}\n'
        )
        (self.root / ".grok").mkdir(parents=True, exist_ok=True)
        (self.root / ".grok/config.toml").write_bytes(
            b'\xef\xbb\xbf[mcp_servers.other]\ncommand = "tool"\nargs = []\n'
        )
        self.generate("--platform", "claude", "--apply")
        self.generate("--platform", "grok", "--apply")
        self.doctor()
        marker = "ghp_1234567890abcdef1234567890"
        save(
            self.root / ".grok/config.toml",
            f'[mcp_servers.geo_seo]\ncommand = "geo-seo-mcp" # {marker}\nargs = []\n',
        )
        out = self.doctor(expected=1)
        self.assertIn("possible literal secret", out)
        self.assertNotIn(marker, out)

    def test_hardening_backup_and_secret_regressions(self):
        # --command abs path, PATH warning, and Next steps
        abs_cmd = os.path.abspath(str(self.base / "geo-seo-mcp"))
        with patch.object(setup.shutil, "which", return_value=None):
            out = self.generate("--platform", "claude", "--command", abs_cmd, "--apply")
            self.assertIn("Next:", out)
            self.assertIn("WARN", out)
            doc = self.doctor()
            self.assertIn("WARN", doc)

        # Backup created atomically on merge of existing config
        existing_cfg = self.root / ".cursor/mcp.json"
        save(existing_cfg, '{"mcpServers":{"other":{"command":"tool","args":[]}}}\n')
        out_merge = self.generate("--platform", "cursor", "--apply")
        bak = existing_cfg.with_name("mcp.json.aeo-bak")
        self.assertTrue(bak.is_file())
        self.assertIn("backup", out_merge)
        self.assertEqual(bak.read_bytes(), b'{"mcpServers":{"other":{"command":"tool","args":[]}}}\n')

        # Doctor collects linked skill error AND earlier config secret error together
        save(self.root / ".mcp.json", json.dumps({"mcpServers": {"other": {"command": "run", "env": {"OPENAI_API_KEY_2": "plainvalue"}}}}))
        bad_skill_dir = self.root / ".claude/skills/linked-skill"
        bad_skill_dir.mkdir(parents=True, exist_ok=True)
        with patch.object(Path, "is_symlink", lambda p: p == bad_skill_dir):
            out_doc = self.doctor(expected=1)
        self.assertIn("possible literal secret", out_doc)
        self.assertIn("refusing linked path", out_doc)
        self.assertIn("doctor:", out_doc)

        # Foreign skill with nested YAML metadata downgraded to NOTE (exit 0)
        self.root = self.base / "foreign-proj"
        save(
            self.root / ".claude/skills/third-party/SKILL.md",
            "---\nname: third-party\ndescription: Custom skill\nmetadata:\n  owner: team\n---\n\n# Body\n",
        )
        out_foreign = self.doctor()
        self.assertIn("NOTE", out_foreign)
        self.assertIn("0 errors", out_foreign)

        # Context-aware secret screening (--pass, --auth, AUTH, DB -p, $ummer2026, suffixed keys)
        for spec in (
            {"env": {"password": "$ummer2026"}},
            {"env": {"TOKEN_PROD": "val123"}},
            {"env": {"SECRET_VALUE": "val456"}},
            {"env": {"AUTH": "literal-auth"}},
            {"args": ["--pass", "literal-pass"]},
            {"args": ["--auth", "literal-auth"]},
            {"args": ["mysql", "-u", "root", "-p", "hunter2"]},
        ):
            self.assertTrue(setup.secret(spec), f"expected secret hit for {spec}")
        for safe_spec in (
            {"args": ["server", "-p", "8080"]},
            {"args": ["server", "-p", "production"]},
            {"args": ["mysql", "-u", "root", "-p", "$DB_PASS"]},
            {"env": {"AUTH": "${AUTH}"}},
            {"env": {"AUTHOR": "Jane Doe"}},
        ):
            self.assertFalse(setup.secret(safe_spec), f"unexpected false positive for {safe_spec}")

        # __pycache__ and dot-files inside skill directory skipped on copy
        self.root = self.base / "clean-copy"
        save(self.src / "aeo-test/__pycache__/x.pyc", b"\x00\x01")
        save(self.src / "aeo-test/.env", "SECRET=1")
        self.install("--platform", "claude", "--apply")
        copied = [p.name for p in (self.root / ".claude/skills/aeo-test").rglob("*")]
        self.assertNotIn("x.pyc", copied)
        self.assertNotIn(".env", copied)

        # Real 6 core + 5 setup skills install cleanly (50 files checked)
        core_skills = HERE.parent / "geo-seo-skills/skills"
        setup_skills = HERE.parent / "geo-seo-site-verify/skills"
        if HERE.parent.name == "packages":
            self.assertTrue(core_skills.is_dir(), f"Missing monorepo skill dir: {core_skills}")
            self.assertTrue(setup_skills.is_dir(), f"Missing monorepo skill dir: {setup_skills}")
        if core_skills.is_dir() and setup_skills.is_dir():
            self.root = self.base / "full-suite"
            self.generate("--apply")
            self.install("--apply", source=core_skills)
            self.install("--apply", source=setup_skills)
            out_full = self.doctor()
            self.assertIn("50 files checked, 0 errors", out_full)

    def test_docs_and_cli_use_canonical_geo_seo_names(self):
        for doc_name in ("README.md", "COMPATIBILITY_MATRIX.md"):
            text = (HERE / doc_name).read_text(encoding="utf-8")
            for stale in ("parapro-aeo-mcp", "open-aeo-skills", "open-aeo-setup-automation", "aeo-kit"):
                self.assertNotIn(stale, text, f"{doc_name} still contains stale name {stale!r}")
        help_run = subprocess.run(
            [sys.executable, "-B", HERE / "aeo_universal_setup.py", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(help_run.returncode, 0, help_run.stderr)
        self.assertIn("usage: geo-seo-setup", help_run.stdout)
        if HERE.parent.name == "packages":
            cli_checks = [
                (HERE.parent / "geo-seo-kit", True, ["-m", "parapro_aeo", "--help"], "usage: geo-seo"),
                (HERE.parent / "geo-seo-kit", True, ["-m", "parapro_aeo", "--version"], "geo-seo 1.0.0"),
                (HERE.parent / "geo-seo-mcp", True, ["-m", "parapro_aeo_mcp", "--help"], "Usage: geo-seo-mcp"),
                (HERE.parent / "geo-seo-cron", True, ["-m", "parapro_aeo_langgraph.cli", "--help"], "usage: geo-seo-cron-run"),
                (HERE.parent / "geo-seo-cron", True, ["-m", "parapro_aeo_langgraph.collect", "--help"], "usage: geo-seo-cron-collect"),
                (HERE.parent / "geo-seo-site-verify", False, ["aeo_site_setup_verifier.py", "--help"], "usage: geo-seo-site-verify"),
            ]
            stale_cli = ("aeo-kit", "parapro-aeo-mcp", "aeo-cron-run", "aeo-cron-collect")
            for cwd, use_src, argv, expected in cli_checks:
                env = os.environ.copy()
                env["PYTHONDONTWRITEBYTECODE"] = "1"
                if use_src:
                    env["PYTHONPATH"] = os.pathsep.join(
                        (str(cwd / "src"), str(HERE.parent / "geo-seo-kit" / "src"))
                    )
                res = subprocess.run([sys.executable, "-B", *argv], cwd=str(cwd), env=env, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{argv} failed: {res.stderr}")
                combined = res.stdout + "\n" + res.stderr
                self.assertIn(expected, combined, f"{argv} missing {expected!r}")
                for stale in stale_cli:
                    self.assertNotIn(stale, combined, f"{argv} help still contains stale name {stale!r}")

    def test_doctor_accepts_all_shipped_mcp_aliases_and_recommends_geo_seo_kit_mcp(self):
        # Plain doctor accepts all three shipped aliases (bare and absolute path)
        for alias in ("geo-seo-mcp", "geo-seo-kit-mcp", "parapro-aeo-mcp"):
            for label, make_cmd in (
                ("bare", lambda _r, a=alias: a),
                ("abs", lambda r, a=alias: str(r / "bin" / a)),
                ("abs-exe", lambda r, a=alias: str(r / "Scripts" / f"{a}.exe")),
            ):
                with self.subTest(alias=alias, kind=label), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    cmd = make_cmd(root)
                    (root / ".mcp.json").write_text(
                        json.dumps({"mcpServers": {setup.SERVER: {"type": "stdio", "command": cmd, "args": []}}}),
                        encoding="utf-8",
                    )
                    with patch.object(setup.shutil, "which", return_value=None):
                        out = StringIO()
                        with redirect_stdout(out), redirect_stderr(out):
                            rc = setup.doctor(root, None)
                    self.assertEqual(rc, 0, out.getvalue())
                    self.assertIn("python -m pip install geo-seo-kit-mcp==1.0.0", out.getvalue())
                    self.assertNotIn("pip install geo-seo-mcp\"", out.getvalue())

        # Explicit non-default --command must still reject the aliases
        for alias in ("geo-seo-kit-mcp", "parapro-aeo-mcp"):
            with self.subTest(rejected_alias=alias), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".mcp.json").write_text(
                    json.dumps({"mcpServers": {setup.SERVER: {"type": "stdio", "command": alias, "args": []}}}),
                    encoding="utf-8",
                )
                self.assertEqual(setup.doctor(root, None, command="custom-mcp"), 1)

        # Unrelated commands remain rejected
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".mcp.json").write_text(
                json.dumps({"mcpServers": {setup.SERVER: {"type": "stdio", "command": "other-mcp", "args": []}}}),
                encoding="utf-8",
            )
            self.assertEqual(setup.doctor(root, None), 1)

    def test_install_preserves_shipped_aliases_and_writes_canonical_for_new(self):
        for alias in ("geo-seo-kit-mcp", "parapro-aeo-mcp"):
            with self.subTest(alias=alias), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                mcp_path = root / ".mcp.json"
                existing = {"mcpServers": {setup.SERVER: {"type": "stdio", "command": alias, "args": []}}}
                mcp_path.write_text(json.dumps(existing), encoding="utf-8")
                changes = list(setup.config_plan(root, ["claude"], False, setup.COMMAND))
                self.assertEqual(len(changes), 1)
                self.assertEqual(changes[0].after, changes[0].before)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            changes = list(setup.config_plan(root, ["claude"], False, setup.COMMAND))
            data = json.loads(changes[0].after.decode("utf-8"))
            self.assertEqual(data["mcpServers"][setup.SERVER]["command"], "geo-seo-mcp")

    def test_yaml_quoted_scalar_trailing_comments_and_fenced_tool_examples(self):
        # Quoted YAML scalars with trailing comments are accepted; internal # is preserved.
        valid_skill = (
            "---\n"
            'name: "aeo-quoted" # inline comment\n'
            "description: 'Works # inside' # trailing comment\n"
            'note: "Escaped \\" # inside" # ok\n'
            "---\n\n"
            "# Skill\n\n"
            "Valid no-arg tools/call:\n"
            "~~~json\n"
            '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "aeo_lint_html"}}\n'
            "~~~\n\n"
            "Unrelated JSON-LD snippet with a name field must not be treated as an MCP tool:\n"
            "  ```json\n"
            '  {"@context": "https://schema.org", "@type": "Organization", "name": "Example Corp"}\n'
            "  ```\n"
        ).encode("utf-8")
        setup.validate_skill(Path("aeo-quoted/SKILL.md"), valid_skill)

        # Invalid trailing text after quoted scalars must still be rejected.
        for bad_desc in (
            '"Works" trailing',
            '"Works"#nospace',
            "'Works' trailing",
            "'Works'#nospace",
        ):
            with self.subTest(bad_desc=bad_desc):
                bad = f"---\nname: aeo-quoted\ndescription: {bad_desc}\n---\n\n# Body\n".encode("utf-8")
                with self.assertRaises(setup.Problem):
                    setup.validate_skill(Path("aeo-quoted/SKILL.md"), bad)

        # Tilde-fenced and indented tools/call examples (including without `arguments`) must be validated.
        bad_fences = (
            (
                "tilde-no-args",
                '~~~json\n{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"bad tool!"}}\n~~~\n',
            ),
            (
                "indented-backtick-no-args",
                '  ```json\n  {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"bad tool!"}}\n  ```\n',
            ),
            (
                "tilde-with-args",
                '~~~json\n{"name":"bad tool!","arguments":{}}\n~~~\n',
            ),
        )
        for label, fence in bad_fences:
            with self.subTest(fence=label):
                doc = f"---\nname: aeo-quoted\ndescription: Valid\n---\n\n# Body\n\n{fence}".encode("utf-8")
                with self.assertRaises(setup.Problem):
                    setup.validate_skill(Path("aeo-quoted/SKILL.md"), doc)

    def test_structured_summary_refreshed_backup_and_partial_install_recovery(self):
        # Dry-run emits structured summary counts.
        dry_out = self.generate("--platform", "claude")
        self.assertIn("Summary: Created=1 Merged=0 Unchanged=0 Failed=0 Backups=0", dry_out)

        # Merge with pre-existing stale .aeo-bak refreshes backup AND reports it in output + summary.
        cfg = self.root / ".mcp.json"
        bak = self.root / ".mcp.json.aeo-bak"
        save(cfg, '{"mcpServers":{"other":{"command":"tool","args":[]}}}\n')
        save(bak, '{"mcpServers":{"older":{"command":"old","args":[]}}}\n')
        merge_out = self.generate("--platform", "claude", "--apply")
        self.assertIn("backup", merge_out)
        self.assertIn("Summary: Created=0 Merged=1 Unchanged=0 Failed=0 Backups=1", merge_out)
        self.assertEqual(bak.read_bytes(), b'{"mcpServers":{"other":{"command":"tool","args":[]}}}\n')

        # Repeat apply reports Unchanged=1 and execute() returns structured dict.
        repeat_out = self.generate("--platform", "claude", "--apply")
        self.assertIn("Summary: Created=0 Merged=0 Unchanged=1 Failed=0 Backups=0", repeat_out)
        plan = setup.config_plan(self.root, ["claude"], False, setup.COMMAND)
        buf = StringIO()
        with redirect_stdout(buf):
            report = setup.execute(plan, apply=False)
        self.assertEqual(report["mode"], "dry_run")
        self.assertEqual(len(report["unchanged"]), 1)
        self.assertEqual(report["failed"], [])

        # Partial-install failure emits structured summary + RECOVERY guidance on stderr.
        self.root = self.base / "partial-recovery"
        save(self.root / ".mcp.json", '{"mcpServers":{"other":{"command":"tool","args":[]}}}\n')
        orig_write = setup.Change.write
        calls = {"n": 0}

        def _fail_second(change_self):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full")
            return orig_write(change_self)

        with patch.object(setup.Change, "write", _fail_second):
            out = StringIO()
            err = StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = setup.main(["generate", "--platform", "all", "--project-dir", str(self.root), "--apply"])
        self.assertEqual(rc, 1)
        stderr_text = err.getvalue()
        self.assertIn("Summary: Created=0 Merged=1 Unchanged=0 Failed=1 Backups=1", stderr_text)
        self.assertIn("RECOVERY:", stderr_text)
        self.assertIn(".aeo-bak", stderr_text)

    def test_posix_x_ok_check_and_skills_only_doctor_skips_default_path_warn(self):
        # POSIX absolute --command checks os.X_OK, not just os.path.isfile().
        fake_bin = "/usr/local/bin/geo-seo-mcp"
        with (
            patch.object(setup.os, "name", "posix"),
            patch.object(setup.os.path, "isabs", return_value=True),
            patch.object(setup.os.path, "isfile", return_value=True),
            patch.object(setup.os, "access", return_value=False) as mock_access,
        ):
            warn = setup._command_path_warning(fake_bin)
            self.assertIsNotNone(warn)
            self.assertIn("WARN", warn)
            mock_access.assert_called_once_with(fake_bin, setup.os.X_OK)

        with (
            patch.object(setup.os, "name", "posix"),
            patch.object(setup.os.path, "isabs", return_value=True),
            patch.object(setup.os.path, "isfile", return_value=True),
            patch.object(setup.os, "access", return_value=True),
        ):
            self.assertIsNone(setup._command_path_warning(fake_bin))

        # Skills-only project with no configured MCP server skips default geo-seo-mcp PATH warning.
        self.root = self.base / "skills-only-proj"
        self.install("--platform", "claude", "--apply")
        with patch.object(setup.shutil, "which", return_value=None):
            out_skills = self.doctor()
        self.assertIn("0 errors", out_skills)
        self.assertNotIn("WARN", out_skills)

        # Explicit non-default --command on skills-only project still warns when missing.
        with patch.object(setup.shutil, "which", return_value=None):
            out_custom = self.doctor("--command", "custom-geo-mcp")
        self.assertIn("WARN custom-geo-mcp not found on PATH", out_custom)

        # Project with an invalid MCP config still warns when default command is missing on PATH.
        broken_mcp = self.base / "broken-mcp-project"
        save(broken_mcp / ".mcp.json", '{"mcpServers": {"geo_seo": {"command": "geo-seo-mcp", "args": ["--bad"]}}}\n')
        with patch.object(setup.shutil, "which", return_value=None):
            out = StringIO()
            err = StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = setup.main(["doctor", "--project-dir", str(broken_mcp)])
        self.assertEqual(rc, 1)
        self.assertIn("WARN geo-seo-mcp not found on PATH", err.getvalue())

    def test_packaging_declares_compatibility_matrix_and_updated_description(self):
        manifest = HERE / "MANIFEST.in"
        self.assertTrue(manifest.is_file(), "packages/geo-seo-setup/MANIFEST.in must exist")
        manifest_text = manifest.read_text(encoding="utf-8")
        self.assertIn("COMPATIBILITY_MATRIX.md", manifest_text)
        self.assertIn("LICENSE", manifest_text)
        self.assertIn("README.md", manifest_text)
        pyproject = tomllib.loads((HERE / "pyproject.toml").read_text(encoding="utf-8"))
        desc = pyproject["project"]["description"].lower()
        for word in ("analytics", "parity", "schema"):
            self.assertIn(word, desc)


if __name__ == "__main__":
    unittest.main()
