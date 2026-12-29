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

    def test_live_examples_never_dispatch(self):
        text = """## CLI
~~~sh
geo-seo lint --urls-file absent.txt --json-out absent.json
aeo-kit brand-audit score 'saved answers.json' \\
    --brand Example
~~~
Use `geo-seo --version`.
geo-seo cwv mobile.json --template home
## MCP
```json
{"name":"aeo_lint_url","arguments":{"url":"https://example.org/"}}
```
~~~
{"name":"aeo_lint_html","arguments":{"html":"<p>Example</p>"}}
~~~
"""
        with patch("socket.socket.connect", side_effect=AssertionError("network access")):
            errors, counts = v.validate_live({"skills/sample/SKILL.md": text})
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"CLI": 4, "MCP": 2})

    def test_live_rejects_nested_cli_and_mcp_drift(self):
        text = """## CLI
```sh
geo-seo tracker --config profile.json --state state.json report --bad-flag
geo-seo lint --html-fi page.html
geo-seo cwv report.json --template typo
geo-seo lint --help --typo
aeo-kit brand-audit diff baseline.json
```
Try `geo-seo lint --missing`.
## MCP
```json
{"name":"aeo_lint_html","arguments":{"html":"<p>Example</p>"}}
```
~~~json
{"name":"aeo_mine_gsc_queries","arguments":{"rows":[{"query":"how","clicks":-1}]}}
~~~
```json
{"name":"aeo_missing_tool","arguments":{}}
```
```json
{"name":"aeo_lint_html","arguments":{"html":"first","html":"second"}}
```
"""
        errors, counts = v.validate_live({"skills/sample/SKILL.md": text})
        self.assertEqual(counts, {"CLI": 0, "MCP": 1})
        self.assertEqual(sum("invalid CLI example" in err for err in errors), 6, errors)
        self.assertEqual(sum("invalid MCP example" in err for err in errors), 3, errors)
        self.assertIn("arguments.rows.clicks", "\n".join(errors))
        self.assertTrue(all("skills/sample/SKILL.md" in err for err in errors))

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
        for term in ("geo-seo sov", "tools/list", "- [ ] ", "primary sources"):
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

    def test_multi_tool_skill_validates_every_example_and_command(self):
        self.path = self.pack / "skills" / "aeo-gsc-analytics" / "SKILL.md"
        content = self.path.read_text(encoding="utf-8")
        self.assert_invalid(content.replace("geo-seo cwv", "removed"), "missing geo-seo cwv")
        self.assert_invalid(content.replace('"referrals"', '"unknown"'), "invalid MCP example")
        drift = content.replace('"visits":12', '"visits":-1').replace("--template home", "--template bad")
        self.path.write_text(drift, encoding="utf-8")
        errors = "\n".join(v.validate(self.pack, live=True))
        self.assertIn("invalid CLI example", errors)
        self.assertIn("invalid MCP example", errors)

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

    def test_build_metadata_scanned_without_allowing_arbitrary_files(self):
        directory = self.pack / v.EGG_INFO
        directory.mkdir()
        (directory / "dependency_links.txt").write_text("\n", encoding="utf-8")
        self.assertEqual(v.validate(self.pack), [])
        (directory / "PKG-INFO").write_text("token" + "=private-fixture", encoding="utf-8")
        (directory / "other.txt").touch()
        errors = "\n".join(v.validate(self.pack))
        self.assertIn("restricted content", errors)
        self.assertIn("unexpected", errors)
        self.assertNotIn("private-fixture", errors)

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
                                 ("codex", ".agents"), ("cursor", ".agents"),
                                 ("antigravity", ".agents"), ("kimi", ".kimi-code"),
                                 ("copilot", ".github"), ("windsurf", ".windsurf"),
                                 ("gemini", ".gemini"), ("opencode", ".opencode"),
                                 ("kiro", ".kiro"), ("hermes", ".hermes")):
            with self.subTest(client=client):
                result = self.run_script("install.py", client, str(self.project))
                self.assertEqual(result.returncode, 0, result.stderr)
                folder = self.project / location / "skills"
                self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted(v.SKILLS))
                for name in v.SKILLS:
                    relative = Path(name) / "SKILL.md"
                    self.assertEqual((folder / relative).read_bytes(),
                                     (self.pack / "skills" / relative).read_bytes())

    def test_preview_and_select_one_skill(self):
        (self.project / ".git").rmdir()
        (self.project / ".github").mkdir()
        folder = self.project / ".github" / "skills"
        name = "aeo-claim-consistency"
        args = ("install.py", "copilot", str(self.project), "--skill", name)
        preview = self.run_script(*args, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn(name, preview.stdout)
        self.assertNotIn(v.SUITE, preview.stdout)
        self.assertFalse(folder.exists())
        self.assertEqual(self.run_script(*args).returncode, 0)
        self.assertEqual(list(folder.iterdir()), [folder / name])
        target = folder / name / "SKILL.md"
        original = target.read_bytes()
        self.assertIn("0 change", self.run_script(*args, "--dry-run").stdout)
        self.assertIn("remove", self.run_script(*args, "--uninstall", "--dry-run").stdout)
        self.assertEqual(target.read_bytes(), original)
        target.write_bytes(b"local")
        self.assertEqual(self.run_script(*args, "--dry-run").returncode, 1)
        self.assertIn("backup", self.run_script(*args, "--upgrade", "--dry-run").stdout)
        self.assertEqual(target.read_bytes(), b"local")
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_invalid_selection_and_incompatible_options(self):
        for flags in (("--skill", "../outside"), ("--uninstall", "--upgrade")):
            result = self.run_script("install.py", "kiro", str(self.project), *flags)
            self.assertEqual(result.returncode, 2)
        with self.assertRaises(ValueError):
            installer.install("kiro", self.project, skill="../outside", root=self.pack)
        self.assertFalse((self.project / ".kiro").exists())

    def test_uninstall_guards_local_files_and_shared_clients(self):
        args = ("install.py", "cursor", str(self.project), "--uninstall")
        self.assertEqual(self.run_script(*args).returncode, 0)
        self.assertFalse((self.project / ".agents").exists())
        folder = installer.install("codex", self.project, root=self.pack)
        target = folder / v.SKILLS[-1] / "SKILL.md"
        target.write_bytes(b"my changes")
        for flags in ((), ("--force",), ("--dry-run",)):
            result = self.run_script(*args, *flags)
            self.assertEqual(result.returncode, 1)
            self.assertIn("modified", result.stderr)
            self.assertTrue((folder / v.SUITE / "SKILL.md").exists())
            self.assertEqual(target.read_bytes(), b"my changes")
        installer.install("cursor", self.project, root=self.pack, upgrade=True)
        note = target.with_name("local.txt")
        note.write_bytes(b"keep")
        self.assertEqual(self.run_script(*args, "--skill", v.SUITE).returncode, 0)
        self.assertFalse((folder / v.SUITE).exists())
        self.assertTrue(target.exists())
        self.assertEqual(self.run_script(*args).returncode, 0)
        self.assertEqual(list(folder.iterdir()), [target.parent])
        self.assertEqual(note.read_bytes(), b"keep")
        self.assertEqual(target.with_name("SKILL.md.bak").read_bytes(), b"my changes")
        self.assertFalse(target.exists())

    def test_uninstall_refuses_links_and_rolls_back_failed_removals(self):
        folder = installer.install("gemini", self.project, root=self.pack)
        linked = folder / v.SKILLS[-1]
        with patch.object(installer, "is_linked", side_effect=lambda path: path == linked), self.assertRaises(ValueError):
            installer.install("gemini", self.project, uninstall=True, root=self.pack)
        original_unlink = Path.unlink

        def fail_second(path, **kwargs):
            if path == folder / v.SKILLS[1] / "SKILL.md":
                raise OSError("locked file")
            return original_unlink(path, **kwargs)

        with patch.object(Path, "unlink", fail_second), self.assertRaises(OSError):
            installer.install("gemini", self.project, uninstall=True, root=self.pack)
        for name in v.SKILLS:
            target = folder / name / "SKILL.md"
            self.assertEqual(list(target.parent.iterdir()), [target])
            self.assertEqual(target.read_bytes(), (self.pack / "skills" / name / "SKILL.md").read_bytes())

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
        self.assertFalse((self.project / ".agents").exists())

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

    def test_installer_preflights_non_dir_parent_and_dir_target_and_source_links(self):
        # Regular file occupying .claude must fail preflight with ValueError
        (self.project / ".claude").write_text("file", encoding="utf-8")
        with self.assertRaises(ValueError):
            installer.install("claude", self.project, root=self.pack)
        (self.project / ".claude").unlink()

        # Directory occupying SKILL.md under --upgrade must fail preflight cleanly
        dir_target = self.project / ".claude" / "skills" / v.SKILLS[-1] / "SKILL.md"
        dir_target.mkdir(parents=True)
        with self.assertRaises(ValueError):
            installer.install("claude", self.project, upgrade=True, root=self.pack)
        self.assertFalse((self.project / ".claude" / "skills" / v.SUITE).exists())
        dir_target.rmdir()

        # Directory occupying SKILL.md.bak under --upgrade must fail preflight cleanly
        bak_dir = self.project / ".claude" / "skills" / v.SKILLS[-1] / "SKILL.md.bak"
        bak_dir.mkdir(parents=True)
        with self.assertRaises(ValueError):
            installer.install("claude", self.project, upgrade=True, root=self.pack)
        self.assertFalse((self.project / ".claude" / "skills" / v.SUITE).exists())

        # Direct install() must refuse linked source files even without CLI main()
        src_suite = (self.pack / "skills" / v.SUITE / "SKILL.md").resolve()
        with patch.object(installer, "is_linked", side_effect=lambda p: Path(p).resolve() == src_suite):
            with self.assertRaises(ValueError):
                installer.install("grok", self.project, root=self.pack)

    def test_installer_cleans_created_dirs_on_pre_publish_error_and_continues_rollback(self):
        # Failure during backup read before _publish_all must not orphan newly created skill dirs
        folder = self.project / ".grok" / "skills"
        last_target = folder / v.SKILLS[-1] / "SKILL.md"
        last_target.parent.mkdir(parents=True)
        last_target.write_text("old", encoding="utf-8")
        last_resolved = last_target.resolve()

        orig_read_bytes = Path.read_bytes
        seen_last = [0]

        def fail_second_read(self_path):
            if self_path.resolve() == last_resolved:
                seen_last[0] += 1
                if seen_last[0] >= 2:
                    raise OSError("unreadable during staging")
            return orig_read_bytes(self_path)

        with patch.object(Path, "read_bytes", fail_second_read), self.assertRaises(OSError):
            installer.install("grok", self.project, upgrade=True, root=self.pack)
        self.assertFalse((folder / v.SUITE).exists())

        # Partial rollback failure on one file must still restore remaining committed files
        installer.install("claude", self.project, root=self.pack)
        c_folder = self.project / ".claude" / "skills"
        for name in v.SKILLS:
            (c_folder / name / "SKILL.md").write_text(f"ORIG_{name}", encoding="utf-8")
        orig_replace = os.replace
        calls = [0]
        rollback_failed = [False]

        def fail_commit_and_one_restore(src, dst):
            calls[0] += 1
            if calls[0] == 5:
                raise OSError("disk full")
            if calls[0] == 6 and not rollback_failed[0]:
                rollback_failed[0] = True
                raise OSError("locked file during rollback")
            return orig_replace(src, dst)

        with patch.object(os, "replace", side_effect=fail_commit_and_one_restore), self.assertRaises(OSError) as cm:
            installer.install("claude", self.project, upgrade=True, root=self.pack)
        # First committed file (earlier than the failed rollback entry) must still be restored
        first_skill = c_folder / v.SKILLS[0] / "SKILL.md"
        self.assertEqual(first_skill.read_text(encoding="utf-8"), f"ORIG_{v.SKILLS[0]}")
        # M9: failed rollback must report both errors, name the failed file, and retain its recovery backup
        msg = str(cm.exception)
        self.assertIn("disk full", msg)
        self.assertIn("locked file during rollback", msg)
        self.assertIn("manual recovery required", msg)
        self.assertIn("backup preserved at", msg)
        preserved = [p for p in c_folder.rglob("*") if p.is_file() and p.name not in {"SKILL.md", "SKILL.md.bak"}]
        self.assertEqual(len(preserved), 1, f"expected 1 retained rollback snapshot, found {preserved}")
        self.assertIn(str(preserved[0].resolve()), msg)

    def test_readme_documents_29_mcp_tools_and_validator_enforces_schema_bounds(self):
        # N2: README documents 33 MCP tools matching companion catalogue
        readme = (v.ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("33 `aeo_*` tools", readme)
        self.assertNotIn("16 `aeo_*` tools", readme)

        # N3: companion schema string-length and array-size bounds enforced offline
        over_name = '```json\n{"name":"aeo_check_brand_claims","arguments":{"content":"ok","facts":{"canonical_name":"' + ("a" * 201) + '","launch_status":"live"}}}\n```'
        self.assertFalse(v.check_example("aeo_check_brand_claims", over_name))
        exact_name = '```json\n{"name":"aeo_check_brand_claims","arguments":{"content":"ok","facts":{"canonical_name":"' + ("a" * 200) + '","launch_status":"live"}}}\n```'
        self.assertTrue(v.check_example("aeo_check_brand_claims", exact_name))
        too_many_terms = '```json\n{"name":"aeo_check_brand_claims","arguments":{"content":"ok","facts":{"canonical_name":"Acme","launch_status":"live","forbidden_mischaracterizations":[' + ",".join('"x"' for _ in range(65)) + ']}}}\n```'
        self.assertFalse(v.check_example("aeo_check_brand_claims", too_many_terms))
        over_term = '```json\n{"name":"aeo_audit_llm_accuracy","arguments":{"answer":"ok","rules":{"forbidden_claims":["' + ("x" * 201) + '"]}}}\n```'
        self.assertFalse(v.check_example("aeo_audit_llm_accuracy", over_term))
        over_url = '```json\n{"name":"aeo_audit_llm_accuracy","arguments":{"answer":"ok","rules":{"sources":["https://example.invalid/' + ("a" * 4080) + '"]}}}\n```'
        self.assertFalse(v.check_example("aeo_audit_llm_accuracy", over_url))
        too_many_content = '```json\n{"name":"aeo_check_brand_claims","arguments":{"content":[' + ",".join('{"a":1}' for _ in range(65)) + '],"facts":{"canonical_name":"Acme","launch_status":"live"}}}\n```'
        self.assertFalse(v.check_example("aeo_check_brand_claims", too_many_content))

    def test_validator_rejects_bad_mcp_examples_empty_fragments_autolinks_and_live_geo_seo(self):
        # check_example rejects whitespace-only strings, unknown keys, non-string answer, extra keys,
        # duplicate JSON keys, and NaN constants
        bad_claims = '```json\n{"name":"aeo_check_brand_claims","arguments":{"content":"   ","facts":{"canonical_name":"   ","launch_status":"live","bogus":1}}}\n```'
        self.assertFalse(v.check_example("aeo_check_brand_claims", bad_claims))
        bad_acc = '```json\n{"name":"aeo_audit_llm_accuracy","arguments":{"answer":123,"rules":{"not_real":true}}}\n```'
        self.assertFalse(v.check_example("aeo_audit_llm_accuracy", bad_acc))
        bad_extra = '```json\n{"name":"aeo_lint_html","arguments":{"html":"<p>ok</p>"},"extra":1}\n```'
        self.assertFalse(v.check_example("aeo_lint_html", bad_extra))
        bad_dup = '```json\n{"name":"aeo_lint_html","name":"aeo_lint_html","arguments":{"html":"<p>ok</p>"}}\n```'
        self.assertFalse(v.check_example("aeo_lint_html", bad_dup))
        bad_nan = '```json\n{"name":"aeo_audit_llm_accuracy","arguments":{"answer":"ok","rules":{"require_citation":NaN}}}\n```'
        self.assertFalse(v.check_example("aeo_audit_llm_accuracy", bad_nan))

        # check_links rejects empty fragments and external autolinks
        for bad_link in ("[x](#)", "[x](README.md#)", "<https://example.invalid>"):
            with self.subTest(bad_link=bad_link):
                self.assert_invalid(self.text + "\n" + bad_link + "\n", "reference")
        mail_autolink = "<" + "mailto" + ":user" + "@example.invalid>"
        self.assertIn("reference", "\n".join(v.check_links("README.md", mail_autolink, {"README.md": ""})))

        # UTF-8 BOM and CRLF are accepted without false frontmatter errors
        self.assertEqual(v.check_skill(v.SUITE, self.text.replace("\n", "\r\n")), [])
        self.path.write_bytes(b"\xef\xbb\xbf" + self.text.encode("utf-8"))
        self.assertEqual(v.validate(self.pack), [])
        self.path.write_text(self.text, encoding="utf-8")

        # Inline triple backticks and tilde fences work without false errors
        inline_text = self.text.replace("## Output\n", "## Output\n\nUse `` ``` `` to fence code.\n\n~~~sh\n## fake-heading\n~~~\n")
        self.assertEqual(v.check_skill(v.SUITE, inline_text), [])
        self.assert_invalid(inline_text + "\n[bad](#fake-heading)\n", "broken heading reference")

        # LIVE: freshness guard catches canonical `geo-seo freshness` and legacy `aeo-kit freshness`
        fresh_path = self.pack / "skills" / "aeo-source-freshness-watch" / "SKILL.md"
        fresh_text = fresh_path.read_text(encoding="utf-8")
        geo_live = fresh_text.replace("LIVE:", "Note:")
        self.assertIn("LIVE:", "\n".join(v.check_skill("aeo-source-freshness-watch", geo_live)))
        legacy_live = fresh_text.replace("geo-seo freshness", "aeo-kit freshness").replace("LIVE:", "Note:")
        self.assertIn("LIVE:", "\n".join(v.check_skill("aeo-source-freshness-watch", legacy_live)))
        # #31: contradictory labels containing 'LIVE:' as a substring must fail
        for bad_label in ("NOT LIVE:", "NON-LIVE:", "OFFLINE, NOT LIVE:"):
            with self.subTest(bad_label=bad_label):
                mutated = fresh_text.replace("LIVE:", bad_label)
                self.assertIn("LIVE:", "\n".join(v.check_skill("aeo-source-freshness-watch", mutated)))
        # Valid Markdown emphasis / list markers before LIVE: are accepted
        for ok_label in ("**LIVE:**", "- LIVE:", "> LIVE:"):
            with self.subTest(ok_label=ok_label):
                mutated = fresh_text.replace("LIVE:", ok_label)
                self.assertEqual(v.check_skill("aeo-source-freshness-watch", mutated), [])

        # Missing root returns a clean error instead of crashing
        self.assertTrue(v.validate(self.base / "does-not-exist"))

    def test_is_linked_windows_reparse_fallback(self):
        class Py311Path(os.PathLike):
            def __init__(self, target):
                self._target = str(target)

            def __fspath__(self):
                return self._target

            def is_symlink(self):
                return False

        class FakeStat:
            st_file_attributes = 0x400
            st_reparse_tag = 0xA0000003

        with patch.object(v.os, "name", "nt"), patch.object(v.os, "lstat", return_value=FakeStat()):
            self.assertTrue(v.is_linked(Py311Path(self.project)))

    def test_validate_preserves_prior_errors_when_later_file_has_invalid_utf8(self):
        (self.pack / "README.md").write_text("ghp_" + "z" * 36 + "\n", encoding="utf-8")
        (self.pack / "skills" / v.SKILLS[-1] / "SKILL.md").write_bytes(b"\xff")
        errors = "\n".join(v.validate(self.pack))
        self.assertIn("restricted content", errors)
        self.assertIn("UTF-8", errors)

    def test_install_supports_kimi_and_exits_1_on_runtime_error(self):
        res_kimi = self.run_script("install.py", "kimi", str(self.project))
        self.assertEqual(res_kimi.returncode, 0, res_kimi.stderr)
        self.assertTrue((self.project / ".kimi-code" / "skills" / v.SUITE / "SKILL.md").is_file())
        non_project = self.base / "not_a_proj"
        non_project.mkdir()
        res_err = self.run_script("install.py", "claude", str(non_project))
        self.assertEqual(res_err.returncode, 1)

    def test_installer_allows_linked_parent_refuses_linked_root_or_below_and_reports_removal_rollback(self):
        nested_proj = self.base / "linked_parent" / "project"
        nested_proj.mkdir(parents=True)
        (nested_proj / ".git").mkdir()
        linked_parent = self.base / "linked_parent"
        # Linked ancestor directories above --project / source root (e.g. macOS /tmp, /var) must succeed.
        with patch.object(installer, "is_linked", side_effect=lambda p: Path(p) in (linked_parent, self.pack.parent)):
            dest = installer.install("claude", nested_proj, root=self.pack)
        self.assertTrue((dest / v.SUITE / "SKILL.md").is_file())

        # Linked --project root itself and linked below-root targets must fail.
        with patch.object(installer, "is_linked", side_effect=lambda p: Path(p) == self.project):
            with self.assertRaisesRegex(ValueError, "linked project root"):
                installer.install("claude", self.project, root=self.pack)
        self.assertFalse((self.project / ".claude").exists())

        linked_dest = self.project.resolve(strict=True) / ".claude"
        with patch.object(installer, "is_linked", side_effect=lambda p: Path(p) == linked_dest):
            with self.assertRaisesRegex(ValueError, "linked destination"):
                installer.install("claude", self.project, root=self.pack)
        self.assertFalse((self.project / ".claude").exists())

        folder = installer.install("gemini", self.project, root=self.pack)
        orig_unlink = Path.unlink
        orig_replace = os.replace

        def fail_second_unlink(path, **kwargs):
            if path == folder / v.SKILLS[1] / "SKILL.md":
                raise OSError("locked on remove")
            return orig_unlink(path, **kwargs)

        def fail_restore(src, dst):
            if Path(dst) == folder / v.SKILLS[0] / "SKILL.md":
                raise OSError("restore denied")
            return orig_replace(src, dst)

        with (
            patch.object(Path, "unlink", fail_second_unlink),
            patch.object(os, "replace", fail_restore),
            self.assertRaises(OSError) as cm,
        ):
            installer.install("gemini", self.project, uninstall=True, root=self.pack)
        self.assertIn("Skill removal failed", str(cm.exception))
        self.assertIn("restore denied", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
