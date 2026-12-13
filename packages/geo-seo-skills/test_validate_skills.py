"""Offline pack and mutation tests. All fixtures live in the system temp directory."""

import hashlib
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import install as installer
import validate_skills as v


class ReleaseTests(unittest.TestCase):
    def test_actual_release(self):
        self.assertEqual(v.validate(), [])
        self.assertEqual(v.BLOCKED, {})

    def test_sensitive_patterns(self):
        for sample in ("fixture" + "@example.invalid", "sk-" + "Z"*25,
                       "ghp_" + "z"*36, "-----BEGIN " + "PRIVATE KEY-----",
                       "api_key" + " = fixture", '"password"' + ': "fixture"',
                       "Bearer " + "x"*12, "AKIA" + "Z"*16):
            with self.subTest(length=len(sample)):
                self.assertTrue(v.leaks(sample))

    def test_synthetic_retired_name(self):
        stem = b"legacyretiredexample"
        digest = hashlib.sha256(stem).hexdigest()
        with patch.dict(v.BLOCKED, {len(stem): {digest}}):
            for sample in ("legacy-retired-example.invalid", "LEGACY%2DRETIRED.example"):
                self.assertTrue(v.leaks(sample))
            self.assertFalse(v.leaks("unrelated.invalid"))


class CopyTests(unittest.TestCase):
    def setUp(self):
        # S11: always use system temp directory so an interrupted test never dirties the pack.
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.pack = self.base / "pack"
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        for name in v.FILES:
            target = self.pack / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((v.ROOT / name).read_bytes())
        self.path = self.pack / "skills" / v.SUITE / "SKILL.md"
        self.text = self.path.read_text(encoding="utf-8")

    def run_script(self, *args):
        return subprocess.run([sys.executable, "-B", *args], cwd=self.pack,
                              capture_output=True, text=True, timeout=15)

    def assert_invalid(self, text, error):
        self.path.write_text(text, encoding="utf-8")
        self.assertIn(error, "\n".join(v.validate(self.pack)))

    def test_yaml_shape(self):
        header, body = self.text[4:].split("\n---\n", 1)
        name, desc = header.splitlines()
        for bad in (name, desc, desc + "\n" + name, name + "\n" + name + "\n" + desc,
                    name + "\ndescription: null", name + '\ndescription: "  "',
                    name + "\ndescription: [broken", header + "\nextra: x",
                    name + '\ndescription: "' + "x"*1025 + '"',
                    header.replace(v.SUITE, "other"), header.replace(v.SUITE, "bad--name")):
            with self.subTest(header=bad[:40]):
                self.assert_invalid("---\n" + bad + "\n---\n" + body, "frontmatter")
        self.assert_invalid(self.text[4:], "frontmatter")

    def test_required_sections_and_contents(self):
        for title in v.SECTIONS:
            with self.subTest(title=title):
                self.assert_invalid(self.text.replace("## " + title, "### Removed"), "section")
        self.assert_invalid(self.text + "\n## Output\n", "section")
        self.assert_invalid(self.text.split("## Output")[0] + "## Output\n", "empty section")
        for term in ("aeo-kit sov", "tools/list", "- [ ] ", "Oklahoma"):
            with self.subTest(term=term):
                self.assert_invalid(self.text.replace(term, ""), "missing " + term)

    def test_suite_order(self):
        self.assert_invalid(self.text.replace("../aeo-claim-consistency/",
                                             "../aeo-extractability-audit/"), "audit order")

    def test_outreach_gate_and_eight_steps(self):
        self.path = self.pack / "skills" / "aeo-citation-outreach-ops" / "SKILL.md"
        content = self.path.read_text(encoding="utf-8")
        self.assert_invalid(content.replace("8. **", "7. **"), "workflow steps")
        self.assert_invalid(content.replace("DRAFTS ONLY", ""), "missing drafts only")

    def test_mcp_examples(self):
        self.path = self.pack / "skills" / "aeo-claim-consistency" / "SKILL.md"
        content = self.path.read_text(encoding="utf-8")
        for field in ('"arguments"', '"facts"', '"launch_status"', '{"name"'):
            with self.subTest(field=field):
                self.assert_invalid(content.replace(field, '"wrong"'), "invalid MCP example")

    def test_freshness_safeguards_and_live_label(self):
        self.path = self.pack / "skills" / "aeo-source-freshness-watch" / "SKILL.md"
        content = self.path.read_text(encoding="utf-8")
        for term in ("dateModified", "SHA-256", "ETag", "Last-Modified"):
            with self.subTest(term=term):
                self.assert_invalid(content.replace(term, ""), "missing " + term)
        # S7: live freshness command without LIVE: label must fail validation
        self.assert_invalid(content.replace("LIVE:", "Note:"), "LIVE:")

    def test_references(self):
        self.path.write_text(self.text + "\n[check](#verification)\n", encoding="utf-8")
        self.assertEqual(v.validate(self.pack), [])
        for link in ("[x](#gone)", "[x](skill.md)", "![x](lost.png)", "[x](../missing/SKILL.md)",
                     "[x](../../../LICENSE)", "[x](%2e%2e/missing)", "[x][missing]",
                     "[x](unfinished", "[x]: gone"):
            with self.subTest(link=link):
                self.assert_invalid(self.text + "\n" + link + "\n", "reference")

    def test_readme_and_missing_skill(self):
        (self.pack / "README.md").write_text("[bad](no-file)", encoding="utf-8")
        self.path.unlink()
        errors = "\n".join(v.validate(self.pack))
        self.assertIn("README.md broken", errors)
        self.assertIn("missing skills/", errors)

    def test_extra_private_file_rejected_without_echo(self):
        (self.pack / "private-fixture.csv").write_text("sample", encoding="utf-8")
        result = self.run_script("validate_skills.py")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unexpected", result.stderr)
        self.assertNotIn("private-fixture", result.stderr)

    def test_stray_os_file_allowed_on_install_and_dotfiles_in_strict(self):
        # S1 + K31-04: .gitignore/.github pass strict mode; __pycache__ fails strict mode;
        # stray .DS_Store or __pycache__ never blocks install.py (strict=False).
        (self.pack / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
        (self.pack / ".github").mkdir()
        self.assertEqual(v.validate(self.pack, strict=True), [])
        (self.pack / "__pycache__").mkdir()
        self.assertTrue(v.validate(self.pack, strict=True))
        self.assertEqual(v.validate(self.pack, strict=False), [])
        (self.pack / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        self.assertTrue(v.validate(self.pack, strict=True))
        self.assertEqual(v.validate(self.pack, strict=False), [])
        res = self.run_script("install.py", "claude", str(self.project))
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_non_markdown_leak_redacted(self):
        sample = "token" + "=private-fixture"
        (self.pack / "LICENSE").write_text(sample, encoding="utf-8")
        result = self.run_script("validate_skills.py")
        self.assertEqual(result.returncode, 1)
        self.assertIn("restricted", result.stderr)
        self.assertNotIn(sample, result.stderr)

    def test_invalid_bytes_fail_closed(self):
        self.path.write_bytes(b"\xff")
        self.assertIn("UTF-8", str(v.validate(self.pack)))

    def test_install_all_clients_and_repeat(self):
        for client, location in (("claude", ".claude"), ("grok", ".grok"),
                                 ("codex", ".agents"), ("cursor", ".cursor"),
                                 ("antigravity", ".agents")):
            with self.subTest(client=client):
                result = self.run_script("install.py", client, str(self.project))
                self.assertEqual(result.returncode, 0, result.stderr)
                folder = self.project / location / "skills"
                self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted(v.SKILLS))
                for name in v.SKILLS:
                    relative = Path(name) / "SKILL.md"
                    self.assertEqual((folder / relative).read_bytes(),
                                     (self.pack / "skills" / relative).read_bytes())

    def test_project_root_guard_and_force(self):
        # S6: non-project directory is refused unless --force is passed
        non_project = self.base / "downloads"
        non_project.mkdir()
        refused = self.run_script("install.py", "claude", str(non_project))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("project root", refused.stderr)
        self.assertFalse((non_project / ".claude").exists())
        forced = self.run_script("install.py", "claude", str(non_project), "--force")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertTrue((non_project / ".claude" / "skills" / v.SUITE / "SKILL.md").is_file())

    def test_installer_preflights_conflicts_and_upgrade(self):
        folder = self.project / ".agents" / "skills"
        conflict = folder / v.SKILLS[-1] / "SKILL.md"
        conflict.parent.mkdir(parents=True)
        conflict.write_text("keep me", encoding="utf-8")
        res = self.run_script("install.py", "codex", str(self.project))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("--upgrade", res.stderr)
        self.assertEqual(conflict.read_text(encoding="utf-8"), "keep me")
        self.assertFalse((folder / v.SUITE).exists())

        # S9: --upgrade backs up existing SKILL.md to SKILL.md.bak and updates atomically
        upgraded = self.run_script("install.py", "codex", str(self.project), "--upgrade")
        self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertEqual(conflict.with_name("SKILL.md.bak").read_text(encoding="utf-8"), "keep me")
        self.assertEqual(
            conflict.read_bytes(),
            (self.pack / "skills" / v.SKILLS[-1] / "SKILL.md").read_bytes(),
        )
        self.assertTrue((folder / v.SUITE / "SKILL.md").is_file())

    def test_upgrade_midway_failure_rolls_back_all_skills(self):
        # K31-05: injected write failure midway through --upgrade restores every skill cleanly
        installer.install("claude", self.project, root=self.pack)
        folder = self.project / ".claude" / "skills"
        for name in v.SKILLS:
            (folder / name / "SKILL.md").write_text(f"USER_EDIT_{name}", encoding="utf-8")

        orig_replace = os.replace
        calls = [0]

        def fail_midway(src, dst):
            calls[0] += 1
            if calls[0] == 5:
                raise OSError("simulated disk full")
            return orig_replace(src, dst)

        with (
            patch.object(os, "replace", side_effect=fail_midway),
            self.assertRaises(OSError),
        ):
            installer.install("claude", self.project, upgrade=True, root=self.pack)

        for name in v.SKILLS:
            self.assertEqual(
                (folder / name / "SKILL.md").read_text(encoding="utf-8"),
                f"USER_EDIT_{name}",
            )
            self.assertFalse((folder / name / "SKILL.md.bak").exists())
            self.assertEqual([p.name for p in (folder / name).iterdir()], ["SKILL.md"])

    def test_invalid_release_cannot_install(self):
        self.path.write_text("invalid", encoding="utf-8")
        self.assertNotEqual(self.run_script("install.py", "cursor", str(self.project)).returncode, 0)
        self.assertFalse((self.project / ".cursor").exists())

    def test_is_linked_compatible_without_is_junction(self):
        # S5: Python <3.12 Path objects without is_junction must not raise AttributeError
        class OldPath:
            def is_symlink(self):
                return False

        self.assertFalse(v.is_linked(OldPath()))
        self.assertFalse(installer.is_linked(OldPath()))

    def test_fenced_headings_do_not_misalign_sections_or_anchors(self):
        # A ## heading inside a fenced code block must not shift subsequent sections
        injected = self.text.replace(
            "```sh\n",
            "```sh\n## comment-inside-fence\n# fake-anchor\n",
            1,
        )
        self.path.write_text(injected, encoding="utf-8")
        self.assertEqual(v.validate(self.pack), [])
        # A heading inside a fenced code block must not be accepted as a valid anchor
        self.assert_invalid(injected + "\n[bad](#fake-anchor)\n", "broken heading reference")


if __name__ == "__main__":
    unittest.main()
