"""Regressions for issues #1 (geo-seo-cwv script), #5 (lint description) and #6 (SpendGuard)."""

import json
import math
import re
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import budget_guard, cli

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]


class AdvertisedScriptsTests(unittest.TestCase):
    """#1: every command the root README lists for the core CLI must be installable."""

    def test_readme_core_cli_commands_are_project_scripts(self):
        scripts = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"][
            "scripts"
        ]
        row = next(
            line
            for line in (REPO / "README.md").read_text("utf8").splitlines()
            if "`packages/geo-seo-kit`" in line
        )
        commands_cell = row.split("|")[3]
        advertised = re.findall(r"`(geo-seo(?:-[a-z]+)*)`", commands_cell)
        self.assertIn("geo-seo-cwv", advertised)
        for name in advertised:
            self.assertIn(
                name,
                scripts,
                f"README advertises {name} but pyproject has no such script",
            )

    def test_cwv_script_runs_the_cwv_subcommand(self):
        scripts = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"][
            "scripts"
        ]
        self.assertEqual(scripts["geo-seo-cwv"], "parapro_aeo.cli:cwv_main")
        self.assertEqual(scripts["aeo-cwv"], "parapro_aeo.cli:cwv_main")
        out = StringIO()
        with patch.object(sys, "argv", ["geo-seo-cwv", "--help"]), redirect_stdout(out):
            with self.assertRaises(SystemExit) as result:
                cli.cwv_main()
        self.assertEqual(result.exception.code, 0)
        self.assertIn("Lighthouse", out.getvalue())


class LintDescriptionTests(unittest.TestCase):
    """#5: lint must report the meta description it already validates."""

    def lint(self, head):
        with tempfile.TemporaryDirectory() as tmp:
            html = Path(tmp) / "page.html"
            html.write_text(
                f"<!doctype html><html lang='en'><head><title>Guide</title>{head}</head>"
                "<body><main><h1>Guide</h1><p>Direct answer.</p></main></body></html>",
                encoding="utf-8",
            )
            out = Path(tmp) / "lint.json"
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                cli.main(
                    [
                        "lint",
                        "--html-file",
                        str(html),
                        "--url",
                        "https://example.invalid/guide",
                        "--json-out",
                        str(out),
                    ]
                )
            return json.loads(out.read_text("utf8"))["pages"][0]

    def test_metrics_carry_the_meta_description(self):
        page = self.lint(
            "<meta name='description' content='  How appeals   work in Oklahoma.  '>"
        )
        self.assertEqual(
            page["metrics"]["description"], "How appeals work in Oklahoma."
        )
        self.assertEqual(
            page["metrics"]["description_chars"], len("How appeals work in Oklahoma.")
        )

    def test_missing_description_is_empty_not_absent(self):
        page = self.lint("")
        self.assertEqual(page["metrics"]["description"], "")
        self.assertEqual(page["metrics"]["description_chars"], 0)
        self.assertIn("V02.description_missing", {f["code"] for f in page["findings"]})


class SpendGuardTests(unittest.TestCase):
    """#6: the spend guard must fail closed on every input it accepts."""

    def test_sub_micro_charges_are_not_free(self):
        guard = budget_guard.SpendGuard(max_budget_usd=0.0)
        with self.assertRaises(budget_guard.BudgetExceededError):
            guard.charge(action="probe", cost_usd=4e-7)
        self.assertEqual(guard.cost_micros_used, 0)

    def test_many_sub_micro_charges_accumulate(self):
        guard = budget_guard.SpendGuard(max_budget_usd=0.0001)  # 100 micros
        for _ in range(100):
            guard.charge(action="probe", cost_usd=4e-7)
        with self.assertRaises(budget_guard.BudgetExceededError):
            guard.charge(action="probe", cost_usd=4e-7)
        self.assertEqual(guard.cost_micros_used, 100)

    def test_cap_rounds_down(self):
        self.assertEqual(
            budget_guard.SpendGuard(max_budget_usd=0.0000019).max_cost_micros, 1
        )
        self.assertEqual(
            budget_guard.SpendGuard(max_budget_usd=0.29).max_cost_micros, 290_000
        )

    def test_non_finite_costs_raise_value_error(self):
        guard = budget_guard.SpendGuard(max_budget_usd=1.0)
        for bad in (math.nan, math.inf, -math.inf):
            with self.subTest(cost=bad), self.assertRaises(ValueError):
                guard.charge(action="probe", cost_usd=bad)
        self.assertEqual(guard.cost_micros_used, 0)
        self.assertEqual(guard.ledger, [])

    def test_constructor_rejects_bad_caps_and_counters(self):
        bad = [
            dict(max_budget_usd=math.nan),
            dict(max_budget_usd=math.inf),
            dict(max_budget_usd=True),
            dict(max_budget_usd="1"),
            dict(max_requests=True),
            dict(max_requests=1.5),
            dict(max_requests=-1),
            dict(cost_micros_used=-5_000_000),
            dict(cost_micros_used=1.5),
            dict(requests_used=-1),
            dict(allow_write="false"),
            dict(allow_write=1),
        ]
        for kwargs in bad:
            with (
                self.subTest(**{k: repr(v) for k, v in kwargs.items()}),
                self.assertRaises(ValueError),
            ):
                budget_guard.SpendGuard(**kwargs)

    def test_negative_used_counter_cannot_buy_headroom(self):
        with self.assertRaises(ValueError):
            budget_guard.SpendGuard(max_budget_usd=1.0, cost_micros_used=-5_000_000)

    def test_charge_rejects_non_integer_requests(self):
        guard = budget_guard.SpendGuard(max_budget_usd=1.0, max_requests=5)
        for bad in (True, 1.5, -1):
            with self.subTest(requests=bad), self.assertRaises(ValueError):
                guard.charge(action="probe", requests=bad)
        with self.assertRaises(ValueError):
            guard.charge(action="probe", cost_usd=True)

    def test_concurrent_charges_cannot_overspend(self):
        class SlowCapGuard(budget_guard.SpendGuard):
            # Widen the window between the cap check and the commit so an unserialized race shows.
            @property
            def max_cost_micros(self):
                time.sleep(0.02)
                return super().max_cost_micros

        guard = SlowCapGuard(max_budget_usd=0.000005)  # 5 micros
        outcomes = []

        def spend():
            try:
                guard.charge(action="probe", cost_usd=0.000001)
                outcomes.append("ok")
            except budget_guard.BudgetExceededError:
                outcomes.append("refused")

        threads = [threading.Thread(target=spend) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(guard.cost_micros_used, 5)
        self.assertEqual(outcomes.count("ok"), 5)
        self.assertEqual(sum(entry["cost_micros"] for entry in guard.ledger), 5)

    def test_existing_contract_still_holds(self):
        guard = budget_guard.SpendGuard(max_budget_usd=0.50, max_requests=2)
        guard.charge(action="a", cost_usd=0.20)
        guard.charge(action="b", cost_usd=0.30)
        self.assertEqual(guard.cost_micros_used, 500_000)
        self.assertEqual(guard.remaining_usd, 0.0)


if __name__ == "__main__":
    unittest.main()
