import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from kit_cli import run_kit
from parapro_aeo_langgraph import __version__, collect
from parapro_aeo_langgraph.cli import main

ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.json"
        self.out = self.path.parent / "reports"
        self.original = json.loads(
            (ROOT / "examples/run_config.json").read_text(encoding="utf-8")
        )
        self.args = ["--config", str(self.path), "--out-dir", str(self.out)]

    def invoke(self, expected, **changes):
        self.path.write_text(json.dumps(self.original | changes), encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(self.args)
        self.assertEqual(code, expected, stderr.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def report(self, stem="2026-W50"):
        return json.loads((self.out / (stem + ".json")).read_bytes())

    def files(self):
        return {p.name: p.read_bytes() for p in self.out.iterdir()}

    def test_both_commands_expose_version_without_inputs(self):
        for entry, name in ((main, "geo-seo-cron-run"), (collect.main, "geo-seo-cron-collect")):
            with (
                self.subTest(command=name),
                redirect_stdout(io.StringIO()) as output,
                self.assertRaises(SystemExit) as stopped,
            ):
                entry(["--version"])
            self.assertEqual(stopped.exception.code, 0)
            self.assertEqual(output.getvalue(), f"{name} {__version__}\n")

    def test_dry_run_json_matches_exit_codes_and_preserves_history(self):
        self.args.extend(["--dry-run", "--json"])
        stdout, stderr = self.invoke(0)
        self.assertEqual(stderr, "")
        self.assertEqual(json.loads(stdout), {
            "estimated_cost_micros": 0,
            "baseline_week": None,
            "baseline_gap": False,
            "would_regress": False,
            "exit_code": 0,
        })
        self.assertFalse(self.out.exists())

        self.args = self.args[:-2]
        self.invoke(0)
        before = self.files()
        self.args.extend(["--dry-run", "--json"])
        for week, actions, cap, expected, cost, regressed in (
            ("2026-W51", [], 50, 5, 50, True),
            ("2026-W52", ["publish"], 50, 3, 50, True),
            ("2026-W52", ["publish"], 29, 4, 20, False),
        ):
            with self.subTest(exit_code=expected):
                stdout, stderr = self.invoke(
                    expected, week=week, mentions=1, proposed_actions=actions,
                    step_cost_micros=10, max_cost_micros=cap,
                )
                self.assertEqual(stderr, "")
                self.assertEqual(json.loads(stdout), {
                    "estimated_cost_micros": cost,
                    "baseline_week": "2026-W50",
                    "baseline_gap": week == "2026-W52",
                    "would_regress": regressed,
                    "exit_code": expected,
                })
                self.assertEqual(self.files(), before)

    def test_json_alone_never_publishes(self):
        self.args.append("--json")
        stdout, stderr = self.invoke(2)
        self.assertEqual(stdout, "")
        self.assertIn("--json requires --dry-run", stderr)
        self.assertFalse(self.out.exists())

    def test_idempotent_byte_for_byte(self):
        self.invoke(0)
        first = self.files()
        self.assertEqual(set(first), {"2026-W50.json", "2026-W50.md"})
        self.assertIn(b"40.00% (4/10)", first["2026-W50.md"])
        self.assertIsNone(self.report()["baseline_week"])
        self.invoke(0)
        self.assertEqual(first, self.files())

    def test_approval_output_stable_and_no_dispatch(self):
        changes = dict(proposed_actions=["draft_email", "publish"])
        stdout, _ = self.invoke(3, **changes)
        first = self.files()
        self.assertIn("AWAITING_HUMAN_APPROVAL", stdout)
        self.assertEqual(
            self.report()["pending_approvals"], changes["proposed_actions"]
        )
        self.assertNotIn("__interrupt__", self.report())
        self.invoke(3, **changes)
        self.assertEqual(first, self.files())

    def test_regression_exit_and_rerun_use_prior_week(self):
        self.invoke(0)
        changes = dict(week="2026-W51", run_id="next", mentions=2)
        stdout, _ = self.invoke(5, **changes)
        self.assertIn("regressions=1", stdout)
        report = self.report("2026-W51")
        self.assertEqual(report["baseline_week"], "2026-W50")
        self.assertEqual(report["regressions"], ["Share of voice declined"])
        self.assertEqual(report["freshness_diff"]["unchanged"], report["target_urls"])
        first = self.files()
        self.invoke(5, **changes)
        self.assertEqual(first, self.files())
        self.invoke(3, **changes, proposed_actions=["publish"])
        self.assertEqual(self.report("2026-W51")["regressions"], report["regressions"])

    def test_missing_sample_and_missing_week_are_distinct(self):
        self.invoke(0)
        self.invoke(5, week="2026-W51", mentions=0, total_mentions=0)
        self.assertIn(
            "Share of voice sample missing", self.report("2026-W51")["regressions"]
        )
        self.invoke(0, week="2026-W53", mentions=0)
        w53 = self.report("2026-W53")
        self.assertEqual(w53["baseline_week"], "2026-W51")
        self.assertTrue(w53["baseline_gap"])

    def test_partial_preserves_complete_baseline(self):
        self.invoke(0)
        before = self.files()
        self.invoke(4, max_steps=1, proposed_actions=["publish"])
        partial = self.report("2026-W50.partial")
        self.assertEqual(partial["pending_approvals"], ["publish"])
        self.assertTrue(partial["budget_exhausted"])
        for name, data in before.items():
            self.assertEqual(self.files()[name], data)
        self.invoke(0, week="2026-W51")
        self.assertEqual(self.report("2026-W51")["baseline_week"], "2026-W50")

    def test_cost_stop_cannot_seed_baseline(self):
        self.invoke(4, step_cost_micros=1, max_cost_micros=2)
        self.assertEqual(self.report("2026-W50.partial")["cost_micros_used"], 2)
        self.invoke(0, week="2026-W51")
        self.assertIsNone(self.report("2026-W51")["baseline_week"])

    def test_reject_cross_monitor_and_corrupt_history(self):
        self.invoke(0)
        before = self.files()
        self.invoke(2, monitor_id="different")
        self.invoke(2, monitor_id="different", week="2026-W51")
        self.assertEqual(before, self.files())
        (self.out / "2026-W50.json").write_bytes(b"{")
        self.invoke(2, week="2026-W51")
        self.assertFalse((self.out / "2026-W51.json").exists())

    def test_bad_config_and_io_failures(self):
        self.invoke(2, max_steps=-1)
        self.assertFalse(self.out.exists())
        self.path.write_bytes(b'{"max_steps":1,"max_steps":5}')
        with redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main(self.args), 2)
        self.assertIn("duplicate JSON field", stderr.getvalue())
        self.out.write_bytes(b"occupied")
        self.invoke(1)
        self.assertEqual(self.out.read_bytes(), b"occupied")

    def test_protect_input_from_overwrite(self):
        self.out.mkdir()
        self.path = self.out / "2026-W50.json"
        self.args[1] = str(self.path)
        self.invoke(2)
        self.assertEqual(self.report(), self.original)

    def test_network_share_rejected_before_io(self):
        with redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(
                main(
                    [
                        "--config",
                        str(self.path),
                        "--out-dir",
                        "//legacy-retired-example.invalid/share",
                    ]
                ),
                2,
            )
        self.assertIn("local paths", stderr.getvalue())

    @staticmethod
    def cli_process(args, *, collector=False):
        module = (
            "parapro_aeo_langgraph.collect"
            if collector
            else "parapro_aeo_langgraph.cli"
        )
        return subprocess.run(  # noqa: S603
            [sys.executable, "-B", "-m", module, *args],
            capture_output=True,
            timeout=60,
        )

    def test_two_week_lint_collect_run_from_saved_html(self):
        url = "https://example.invalid/guide"
        description = "Verified public guide to store pickup hours and locations."
        expected = self.path.parent / "expected.json"
        expected.write_text(json.dumps({"pickup": "weekdays"}), encoding="utf-8")
        original = f'<meta name="description" content="{description}"><link rel="canonical" href="{url}">'
        changed = (
            '<meta name="robots" content="noindex"><link rel="canonical" href="/wrong">'
        )
        for week, meta, expected_description, code in (
            ("2026-W50", original, description, 0),
            ("2026-W51", changed, "", 5),
        ):
            html = self.path.parent / f"{week}.html"
            lint = self.path.parent / f"{week}-lint.json"
            html.write_text(
                '<html lang="en"><head><title>Public guide to store pickup</title>'
                f"{meta}</head><body><main><h1>Guide</h1><p>Pickup is available on weekdays.</p>"
                "</main></body></html>",
                encoding="utf-8",
            )
            run_kit("lint", "--html-file", html, "--url", url, "--json-out", lint)
            native = json.loads(lint.read_bytes())["pages"][0]
            self.assertNotIn("claims", native)
            args = ["--monitor-id", "guide", "--week", week, "--lint-json", lint]
            invalid = self.path.parent / "invalid.json"
            rejected = self.cli_process(
                [*args, "--expected-claims", expected, "--out", invalid], collector=True
            )
            self.assertEqual(rejected.returncode, 2, rejected.stderr)
            self.assertIn(b"claims", rejected.stderr)
            self.assertFalse(invalid.exists())

            collected = self.cli_process([*args, "--out", self.path], collector=True)
            self.assertEqual(collected.returncode, 0, collected.stderr)
            config = json.loads(self.path.read_bytes())
            page = config["pages"][0]
            self.assertEqual(page["description"], expected_description)
            self.assertIn("Pickup is available on weekdays.", page["text"])
            self.assertEqual(page["claims"], {})
            self.assertEqual(config["expected_claims"], {})
            result = self.cli_process(self.args)
            self.assertEqual(result.returncode, code, result.stderr)
            report = self.report(week)
            self.assertEqual(report["accuracy_findings"], [])
            self.assertEqual(report["claim_conflicts"], [])

        first, second = self.report("2026-W50"), self.report("2026-W51")
        self.assertNotIn(f"{url} missing description", first["lint_findings"])
        self.assertEqual(first["regressions"], [])
        self.assertEqual(second["baseline_week"], "2026-W50")
        self.assertFalse(second["baseline_gap"])
        self.assertEqual(second["freshness_diff"]["changed"], [url])
        self.assertEqual(
            second["regressions"],
            [
                f"Lint: {url} V02.canonical",
                f"Lint: {url} V02.description_missing",
                f"Lint: {url} V02.noindex",
                f"Lint: {url} missing description",
            ],
        )
        md = (self.out / "2026-W51.md").read_text(encoding="utf-8")
        for label in second["regressions"]:
            self.assertIn(f"    {label}\n", md)

    def test_two_week_explicit_claims_are_compared_only_when_supplied(self):
        root = self.path.parent
        guide = "https://example.invalid/guide"
        terms = "https://example.invalid/terms"
        expected = root / "expected.json"
        expected.write_text(json.dumps({"pickup": "weekdays"}), encoding="utf-8")
        html, lint, enriched = (
            root / "page.html",
            root / "lint.json",
            root / "pages.json",
        )
        html.write_text(
            '<html lang="en"><head><title>Store pickup information</title>'
            '<meta name="description" content="Store pickup hours and locations."></head>'
            "<body><main><h1>Guide</h1><p>Check store hours for pickup.</p></main></body></html>",
            encoding="utf-8",
        )
        for week, claim, code in (
            ("2026-W50", "weekdays", 0),
            ("2026-W51", "weekends", 5),
        ):
            run_kit("lint", "--html-file", html, "--url", guide, "--json-out", lint)
            # The upstream collector supplies structured facts in a separate copy.
            page = json.loads(lint.read_bytes())["pages"][0]
            pages = [
                page | {"claims": {"pickup": claim}},
                {
                    "url": terms,
                    "title": "Terms",
                    "description": "Terms of pickup",
                    "text": "Weekday pickup.",
                    "claims": {"pickup": "weekdays"},
                },
            ]
            enriched.write_text(json.dumps(pages), encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                rc = collect.main(
                    [
                        "--monitor-id",
                        "claims",
                        "--week",
                        week,
                        "--lint-json",
                        str(enriched),
                        "--expected-claims",
                        str(expected),
                        "--out",
                        str(self.path),
                    ]
                )
                self.assertEqual(rc, 0, err.getvalue())
                self.assertEqual(main(self.args), code, err.getvalue())
            self.assertEqual(
                json.loads(self.path.read_bytes())["pages"][0]["claims"]["pickup"],
                claim,
            )
        self.assertEqual(self.report()["accuracy_findings"], [])
        self.assertEqual(
            self.report("2026-W51")["regressions"],
            [
                "Conflict: pickup",
                f"Accuracy: {guide} mismatch pickup",
            ],
        )

    def test_cli_process_exit_codes(self):
        for args, code in [([], 2), (self.args, 1), (["--help"], 0)]:
            with self.subTest(args=args):
                result = self.cli_process(args)
                self.assertEqual(result.returncode, code, result.stderr)
        self.path.write_text(
            json.dumps(self.original | {"proposed_actions": ["create_pr"]}),
            encoding="utf-8",
        )
        result = self.cli_process(self.args)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(b"AWAITING_HUMAN_APPROVAL", result.stdout)

    def test_utf8_bom_config_nan_rejection_and_bool_schema_version(self):
        self.path.write_bytes(b"\xef\xbb\xbf" + json.dumps(self.original).encode("utf-8"))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(self.args), 0)
        # Reject NaN in JSON input
        self.path.write_text('{"monitor_id": "x", "max_steps": NaN}', encoding="utf-8")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(self.args), 2)
        self.assertIn("NaN", err.getvalue())
        # Reject boolean schema_version in prior week baseline
        prior = self.out / "2026-W50.json"
        bad = json.loads(prior.read_text(encoding="utf-8"))
        bad["schema_version"] = True
        prior.write_text(json.dumps(bad), encoding="utf-8")
        self.invoke(2, week="2026-W51", run_id="catalog-2026-W51")

    def test_weekly_history_collection_and_locking(self):
        # Skipped/partial week still detects regression against latest completed snapshot
        self.invoke(0)  # 2026-W50 (4/10)
        self.invoke(4, week="2026-W51", max_steps=1)  # partial W51
        self.invoke(5, week="2026-W52", run_id="r52", mentions=1)  # compares to W50
        w52 = self.report("2026-W52")
        self.assertEqual(w52["baseline_week"], "2026-W50")
        self.assertTrue(w52["baseline_gap"])
        self.assertIn("Share of voice declined", w52["regressions"])
        self.assertIn("Baseline gap", (self.out / "2026-W52.md").read_text(encoding="utf-8"))

        # Completed rerun removes superseded .partial.* files; partial notes completed exists
        self.invoke(0, week="2026-W51", run_id="r51-done")
        self.assertFalse((self.out / "2026-W51.partial.json").exists())
        self.assertFalse((self.out / "2026-W51.partial.md").exists())
        self.invoke(4, week="2026-W51", run_id="r51-part", max_steps=1)
        self.assertIn(
            "completed snapshot for 2026-W51 already exists",
            (self.out / "2026-W51.partial.md").read_text(encoding="utf-8"),
        )

        # Protect input config named <week>.partial.json from cleanup deletion
        partial_in = self.out / "2026-W50.partial.json"
        partial_bytes = json.dumps(self.original).encode("utf-8")
        partial_in.write_bytes(partial_bytes)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err_pi:
            self.assertEqual(main(["--config", str(partial_in), "--out-dir", str(self.out)]), 2)
        self.assertTrue(partial_in.exists())
        self.assertEqual(partial_in.read_bytes(), partial_bytes)
        self.assertIn("input", err_pi.getvalue())
        partial_in.unlink()

        # Non-adjacent cross-monitor ownership rejected
        _, err = self.invoke(2, monitor_id="other-monitor", week="2026-W53")
        self.assertIn("output directory belongs to another monitor", err)

        # Field-named validation errors
        _, err_num = self.invoke(2, max_steps="5")
        self.assertIn("max_steps", err_num)
        _, err_unk = self.invoke(2, mystery_flag=1)
        self.assertIn("mystery_flag", err_unk)

        # Lockfile contention fails cleanly with exit 1
        lock = self.out / ".aeo-cron.lock"
        lock.write_text("99999\n", encoding="utf-8")
        try:
            _, err_lock = self.invoke(1, week="2026-W50")
            self.assertIn("lock file", err_lock)
        finally:
            lock.unlink(missing_ok=True)

    def test_collect_tracker_and_explicit_claims(self):
        lint_file = self.path.parent / "lint.json"
        html_file = self.path.parent / "sample.html"
        html_file.write_text(
            "<!doctype html><html lang='en'><head><title>Guide</title>"
            "<meta name='description' content='Verified public guide description.'></head>"
            "<body><main><h1>Guide</h1><p>Direct answer about public records.</p></main></body></html>",
            encoding="utf-8",
        )
        run_kit(
            "lint",
            "--html-file",
            html_file,
            "--url",
            "https://example.invalid/guide",
            "--json-out",
            lint_file,
        )
        tracker_file = self.path.parent / "tracker.json"
        tracker_file.write_text(
            json.dumps(
                {
                    "prompts": [{"id": "p1", "brand": "demo"}],
                    "weekly_runs": [
                        {
                            "prompt_id": "p1",
                            "engine": "chatgpt",
                            "run_date_utc": "2026-12-08",
                            "brand_mentioned": True,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        collected = self.path.parent / "collected.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = collect.main(
                [
                    "--monitor-id",
                    "demo-mon",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_file),
                    "--tracker-state",
                    str(tracker_file),
                    "--brand",
                    "demo",
                    "--out",
                    str(collected),
                ]
            )
        self.assertEqual(rc, 0)
        cfg_data = json.loads(collected.read_text(encoding="utf-8"))
        self.assertEqual(cfg_data["pages"][0]["title"], "Guide")
        self.assertEqual(cfg_data["pages"][0]["description"], "Verified public guide description.")
        self.assertIn("Direct answer", cfg_data["pages"][0]["text"])
        out2 = self.path.parent / "reports2"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--config", str(collected), "--out-dir", str(out2)]), 0)
        rep2 = json.loads((out2 / "2026-W50.json").read_text(encoding="utf-8"))
        self.assertEqual(rep2["sov_summary"]["mentions"], 1)
        self.assertEqual(rep2["sov_summary"]["total_mentions"], 1)
        # #5: real meta description from geo-seo lint must NOT produce a 'missing description' finding
        self.assertFalse(
            any("missing description" in f for f in rep2["lint_findings"]),
            rep2["lint_findings"],
        )

        # #30: native geo-seo lint JSON + --expected-claims fails closed (exit 2) rather than emitting false missing claims
        exp_claims = self.path.parent / "expected_claims.json"
        exp_claims.write_text(json.dumps({"category": "example"}), encoding="utf-8")
        collected_bad = self.path.parent / "collected_bad_claims.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err_ec:
            rc_ec = collect.main(
                [
                    "--monitor-id",
                    "demo-mon",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_file),
                    "--expected-claims",
                    str(exp_claims),
                    "--out",
                    str(collected_bad),
                ]
            )
        self.assertEqual(rc_ec, 2)
        self.assertIn("claims", err_ec.getvalue())
        self.assertFalse(collected_bad.exists())

        # #30: page entries carrying an explicit claims dict still detect mismatch & missing normally
        claims_pages = self.path.parent / "pages_with_claims.json"
        claims_pages.write_text(
            json.dumps(
                [
                    {
                        "url": "https://example.invalid/a",
                        "title": "A",
                        "description": "Desc A",
                        "text": "Body A",
                        "claims": {"category": "wrong"},
                    },
                    {
                        "url": "https://example.invalid/b",
                        "title": "B",
                        "description": "Desc B",
                        "text": "Body B",
                        "claims": {},
                    },
                ]
            ),
            encoding="utf-8",
        )
        # #30: mixing a native lint file (no claims) with a page file carrying claims must ALSO fail closed
        collected_mixed = self.path.parent / "collected_mixed_claims.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err_mix:
            rc_mix = collect.main(
                [
                    "--monitor-id",
                    "claims-mon",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_file),
                    "--lint-json",
                    str(claims_pages),
                    "--expected-claims",
                    str(exp_claims),
                    "--out",
                    str(collected_mixed),
                ]
            )
        self.assertEqual(rc_mix, 2)
        self.assertIn("https://example.invalid/guide", err_mix.getvalue())
        self.assertFalse(collected_mixed.exists())

        collected_claims = self.path.parent / "collected_with_claims.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc_ok_claims = collect.main(
                [
                    "--monitor-id",
                    "claims-mon",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(claims_pages),
                    "--expected-claims",
                    str(exp_claims),
                    "--out",
                    str(collected_claims),
                ]
            )
        self.assertEqual(rc_ok_claims, 0)
        out3 = self.path.parent / "reports3"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--config", str(collected_claims), "--out-dir", str(out3)]), 0)
        rep3 = json.loads((out3 / "2026-W50.json").read_text(encoding="utf-8"))
        self.assertIn("https://example.invalid/a mismatch category", rep3["accuracy_findings"])
        self.assertIn("https://example.invalid/b missing category", rep3["accuracy_findings"])

        # Public architecture doc describes neutral checkpointer injection
        arch = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
        self.assertIn("synchronous LangGraph checkpointer interface", arch)

    def test_lock_released_on_write_error_and_held_during_audit(self):
        from unittest.mock import patch

        from parapro_aeo_langgraph import cli as cli_mod

        self.out.mkdir()
        with patch("os.write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                with cli_mod._dir_lock(self.out):
                    pass
        self.assertFalse((self.out / ".aeo-cron.lock").exists())

        lock_seen_during_audit = False
        real_run_audit = cli_mod.run_audit

        def _spy_run_audit(state):
            nonlocal lock_seen_during_audit
            lock_seen_during_audit = (self.out / ".aeo-cron.lock").exists()
            return real_run_audit(state)

        with patch.object(cli_mod, "run_audit", side_effect=_spy_run_audit):
            self.invoke(0)
        self.assertTrue(lock_seen_during_audit)
        self.assertFalse((self.out / ".aeo-cron.lock").exists())

    def test_atomic_pair_publish_rolls_back_md_if_json_fails(self):
        from unittest.mock import patch

        self.invoke(0)
        orig_md = (self.out / "2026-W50.md").read_bytes()
        orig_json = (self.out / "2026-W50.json").read_bytes()

        real_replace = Path.replace
        calls = 0

        def _fail_second_replace(self_path, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated json replace failure")
            return real_replace(self_path, target)

        with patch.object(Path, "replace", _fail_second_replace):
            self.invoke(1, run_id="changed-run")
        self.assertEqual((self.out / "2026-W50.md").read_bytes(), orig_md)
        self.assertEqual((self.out / "2026-W50.json").read_bytes(), orig_json)

    def test_collect_rejects_malformed_tracker_claims_and_unc_paths(self):
        lint_p = self.path.parent / "lint_strict.json"
        lint_p.write_text(
            json.dumps([{"url": "https://example.invalid/", "title": "H", "description": "D", "text": "T"}]),
            encoding="utf-8",
        )
        out_p = self.path.parent / "collected_strict.json"

        # Missing prompt id must not match missing run prompt_id as None in brand_prompts
        bad_trackers = [
            {"prompts": [{"brand": "demo"}], "weekly_runs": [{"engine": "chatgpt", "run_date_utc": "2026-12-08", "brand_mentioned": True}]},
            {"prompts": [{"id": ["bad"], "brand": "demo"}], "weekly_runs": []},
            {"prompts": [{"id": "p1", "brand": "other"}], "weekly_runs": []},
            {"prompts": [{"id": "p1", "brand": "demo"}]},
            {
                "prompts": [{"id": "p1", "brand": "demo"}],
                "weekly_runs": [{"prompt_id": "p1", "run_date_utc": "2026-12-08", "brand_mentioned": True}],
            },
            {
                "prompts": [{"id": "p1", "brand": "demo"}],
                "weekly_runs": [{"prompt_id": "p1", "engine": "chatgpt", "run_date_utc": "2026-12-08T00:00:00Z", "brand_mentioned": True}],
            },
            {
                "prompts": [{"id": "p1", "brand": "demo"}],
                "weekly_runs": [{"prompt_id": "p1", "engine": "chatgpt", "run_date_utc": "2026-12-08", "brand_mentioned": "true"}],
            },
            {
                "prompts": [{"id": "p1", "brand": "demo"}],
                "weekly_runs": [
                    {"prompt_id": "p1", "engine": "chatgpt", "run_date_utc": "2026-12-08", "brand_mentioned": True},
                    {"prompt_id": "p1", "engine": "chatgpt", "run_date_utc": "2026-12-09", "brand_mentioned": True},
                ],
            },
        ]
        for idx, bad_tracker in enumerate(bad_trackers):
            tp = self.path.parent / f"bad_tracker_{idx}.json"
            tp.write_text(json.dumps(bad_tracker), encoding="utf-8")
            with self.subTest(bad_tracker=idx), redirect_stderr(io.StringIO()):
                rc = collect.main(
                    [
                        "--monitor-id",
                        "m",
                        "--week",
                        "2026-W50",
                        "--lint-json",
                        str(lint_p),
                        "--tracker-state",
                        str(tp),
                        "--brand",
                        "demo",
                        "--out",
                        str(out_p),
                    ]
                )
                self.assertEqual(rc, 2)

        # Non-dict or non-string claims must be rejected, not silently coerced
        for idx, bad_claims in enumerate((["not-a-dict"], {"pickup": False}, {"pickup": None})):
            lp = self.path.parent / f"bad_claims_{idx}.json"
            lp.write_text(
                json.dumps([{"url": "https://example.invalid/", "claims": bad_claims}]),
                encoding="utf-8",
            )
            with self.subTest(bad_claims=idx), redirect_stderr(io.StringIO()):
                rc = collect.main(
                    [
                        "--monitor-id",
                        "m",
                        "--week",
                        "2026-W50",
                        "--lint-json",
                        str(lp),
                        "--out",
                        str(out_p),
                    ]
                )
                self.assertEqual(rc, 2)

        # UNC path rejected in collect.main
        with redirect_stderr(io.StringIO()) as err:
            rc_unc = collect.main(
                [
                    "--monitor-id",
                    "m",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_p),
                    "--out",
                    "//legacy-retired-example.invalid/share/out.json",
                ]
            )
        self.assertEqual(rc_unc, 2)
        self.assertIn("geo-seo-cron-collect:", err.getvalue())

    def test_publish_and_collect_refuse_serialized_output_over_max_bytes(self):
        from unittest.mock import patch

        from parapro_aeo_langgraph import cli as cli_mod

        # Compute digest size on a normal run, then run into a fresh directory with a cap
        # larger than the input config but smaller than the serialized digest.
        self.invoke(0)
        orig_json = (self.out / "2026-W50.json").read_bytes()
        cfg_size = len(self.path.read_bytes())
        self.assertGreater(len(orig_json), cfg_size)
        small_cap = len(orig_json) - 10
        fresh_out = self.path.parent / "reports_cap"
        with (
            patch.object(cli_mod, "MAX_BYTES", small_cap),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err_buf,
        ):
            rc_cap = main(["--config", str(self.path), "--out-dir", str(fresh_out)])
        self.assertEqual(rc_cap, 2)
        self.assertIn("serialized snapshot exceeds maximum size", err_buf.getvalue())
        self.assertFalse((fresh_out / "2026-W50.json").exists())
        self.assertFalse((fresh_out / "2026-W50.md").exists())

        # collect.main refuses to write a run_config.json exceeding collect.MAX_BYTES
        lint_p = self.path.parent / "lint_cap.json"
        lint_p.write_text(
            json.dumps([{"url": "https://example.invalid/", "title": "H", "description": "D", "text": "T"}]),
            encoding="utf-8",
        )
        out_p = self.path.parent / "too_large_config.json"
        with patch.object(collect, "MAX_BYTES", 150), redirect_stderr(io.StringIO()) as cerr:
            rc = collect.main(
                [
                    "--monitor-id",
                    "m",
                    "--week",
                    "2026-W50",
                    "--lint-json",
                    str(lint_p),
                    "--out",
                    str(out_p),
                ]
            )
        self.assertEqual(rc, 2)
        self.assertIn("exceeds maximum size", cerr.getvalue())
        self.assertFalse(out_p.exists())

    def test_b3_corrupt_baseline_missing_fingerprint_fails_closed_exit_2(self):
        other = dict(self.original["pages"][0], url=self.original["pages"][0]["url"] + "second")
        self.invoke(0, pages=[self.original["pages"][0], other])
        # Corrupt the W50 digest by dropping one fingerprint while retaining both target_urls
        w50_path = self.out / "2026-W50.json"
        w50 = json.loads(w50_path.read_text(encoding="utf-8"))
        w50["fingerprints"].pop(other["url"])
        w50_path.write_text(json.dumps(w50), encoding="utf-8")
        _, err = self.invoke(2, week="2026-W51", run_id="w51", pages=[self.original["pages"][0]])
        self.assertIn("fingerprints keys do not match target_urls", err)
        self.assertFalse((self.out / "2026-W51.json").exists())

    def test_m6_dry_run_enforces_max_bytes_same_as_publish(self):
        from unittest.mock import patch

        from parapro_aeo_langgraph import cli as cli_mod

        self.invoke(0)
        orig_json = (self.out / "2026-W50.json").read_bytes()
        small_cap = len(orig_json) - 10
        fresh_out = self.path.parent / "dry_run_cap"
        with (
            patch.object(cli_mod, "MAX_BYTES", small_cap),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err_buf,
        ):
            rc_dry = main(["--config", str(self.path), "--out-dir", str(fresh_out), "--dry-run"])
        self.assertEqual(rc_dry, 2)
        self.assertIn("serialized snapshot exceeds maximum size", err_buf.getvalue())
        self.assertFalse(fresh_out.exists())

    def test_m8_rollback_restore_failure_preserves_md_backup_and_reports_both_errors(self):
        from unittest.mock import patch

        self.invoke(0)
        orig_md = (self.out / "2026-W50.md").read_bytes()
        orig_json = (self.out / "2026-W50.json").read_bytes()

        real_replace = Path.replace
        calls = 0

        def _fail_json_and_restore(self_path, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated json publish failure")
            if calls == 3:
                raise OSError("simulated markdown restore failure")
            return real_replace(self_path, target)

        with patch.object(Path, "replace", _fail_json_and_restore):
            _, err = self.invoke(1, run_id="changed-run")
        self.assertIn("simulated json publish failure", err)
        self.assertIn("simulated markdown restore failure", err)
        self.assertIn("prior Markdown backup preserved at", err)
        self.assertEqual((self.out / "2026-W50.json").read_bytes(), orig_json)
        leftover_backups = [
            p for p in self.out.iterdir() if p.name not in {"2026-W50.json", "2026-W50.md"}
        ]
        self.assertEqual(len(leftover_backups), 1)
        self.assertEqual(leftover_backups[0].read_bytes(), orig_md)
        self.assertIn(str(leftover_backups[0]), err)

    def test_linked_leaf_and_nt_unc_rejected_while_linked_ancestor_parent_allowed(self):
        from unittest.mock import patch

        from parapro_aeo_langgraph import cli as cli_mod

        parent = self.path.parent
        lint_p = parent / "lint_leaf.json"
        lint_p.write_text(
            json.dumps([{"url": "https://example.invalid/", "title": "H", "description": "D", "text": "T"}]),
            encoding="utf-8",
        )
        collected_p = parent / "collected_parent_ok.json"
        out_sub = parent / "out_under_linked_parent"

        # 1. Windows NT device UNC paths rejected in both CLIs before I/O.
        for unc in (r"\??\UNC\example.invalid\share\cfg.json", "/??/UNC/example.invalid/share"):
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["--config", unc, "--out-dir", str(out_sub)]), 2)
            self.assertIn("local paths", err.getvalue())
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(
                    collect.main(
                        [
                            "--monitor-id", "m1", "--week", "2026-W50",
                            "--lint-json", unc, "--out", str(collected_p),
                        ]
                    ),
                    2,
                )
            self.assertIn("local paths", err.getvalue())

        # 2. A linked parent/ancestor (e.g. macOS /tmp -> /private/tmp) must succeed
        #    for both collect --out and run --config/--out-dir.
        with (
            patch.object(collect, "_is_linked", side_effect=lambda p: p == parent),
            patch.object(cli_mod, "_is_linked", side_effect=lambda p: p == parent),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(
                collect.main(
                    [
                        "--monitor-id", "m1", "--week", "2026-W50",
                        "--lint-json", str(lint_p), "--out", str(collected_p),
                    ]
                ),
                0,
            )
            self.assertEqual(main(["--config", str(collected_p), "--out-dir", str(out_sub)]), 0)
        self.assertTrue((out_sub / "2026-W50.json").is_file())

        # 3. Linked leaf inputs/outputs and linked snapshots inside out_dir must fail.
        snap = out_sub / "2026-W50.json"
        for target in (collected_p, out_sub, snap):
            with (
                patch.object(cli_mod, "_is_linked", side_effect=lambda p, t=target: p == t),
                redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(main(["--config", str(collected_p), "--out-dir", str(out_sub)]), 2)
            self.assertIn("linked", err.getvalue().lower())
        for target in (lint_p, collected_p):
            with (
                patch.object(collect, "_is_linked", side_effect=lambda p, t=target: p == t),
                redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(
                    collect.main(
                        [
                            "--monitor-id", "m1", "--week", "2026-W50",
                            "--lint-json", str(lint_p), "--out", str(collected_p),
                        ]
                    ),
                    2,
                )
            self.assertIn("linked", err.getvalue().lower())

    def test_dangling_snapshot_link_fails_closed_instead_of_falling_back(self):
        from unittest.mock import patch

        from parapro_aeo_langgraph import cli as cli_mod

        # Seed an older valid week (W48) so W50 would fall back if W49 were skipped.
        self.invoke(0, week="2026-W48")
        self.assertTrue((self.out / "2026-W48.json").is_file())
        self.path.write_text(json.dumps(self.original), encoding="utf-8")
        dangling = self.out / "2026-W49.json"

        # 1. Cross-platform check: direct_prior.exists() is False while _is_linked is True.
        with (
            patch.object(cli_mod, "_is_linked", side_effect=lambda p: p == dangling),
            redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(
                main(["--config", str(self.path), "--out-dir", str(self.out)]),
                2,
            )
        self.assertIn("linked", err.getvalue().lower())
        self.assertFalse((self.out / "2026-W50.json").exists())

        # 2. Cross-platform directory-entry check: a non-file entry matching WEEK_FILE_RE
        #    (simulating a dangling symlink in out_dir.iterdir()) fails before is_file().
        dangling.mkdir()
        try:
            with (
                patch.object(cli_mod, "_is_linked", side_effect=lambda p: p == dangling),
                redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(
                    main(["--config", str(self.path), "--out-dir", str(self.out)]),
                    2,
                )
            self.assertIn("linked", err.getvalue().lower())
            self.assertFalse((self.out / "2026-W50.json").exists())
        finally:
            dangling.rmdir()

        # 3. Real dangling symlink check where OS permits symlinks.
        try:
            dangling.symlink_to(self.out / "does-not-exist.json")
        except OSError:
            return
        try:
            self.assertFalse(dangling.exists())
            self.assertFalse(dangling.is_file())
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(
                    main(["--config", str(self.path), "--out-dir", str(self.out)]),
                    2,
                )
            self.assertIn("linked", err.getvalue().lower())
            self.assertFalse((self.out / "2026-W50.json").exists())
        finally:
            dangling.unlink(missing_ok=True)
