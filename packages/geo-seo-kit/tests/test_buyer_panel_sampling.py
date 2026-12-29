"""Repeated-run statistics and brand seats of ``buyer-panel score``.

Expected numbers come from hand calculation, a published worked example or a
second method (solving the score equation by bisection), not from the module.
"""

import contextlib
import io
import json
import math
from pathlib import Path
import tempfile
import unittest

from parapro_aeo import buyer_panel, cli, panel_sampling

FIXTURE = Path(__file__).parent / "fixtures" / "buyer_panel_v120_score.json"
NEW_KEYS = {"sampling", "brand_seats"}


def solve_score_limits(share, n, z=1.959963984540054):
    """Find both p0 with (share - p0)^2 = z^2 p0 (1 - p0) / n by bisection."""

    def outside(p0):
        return (share - p0) ** 2 > z * z * p0 * (1 - p0) / n

    def bisect(out, inside):
        for _ in range(200):
            mid = (out + inside) / 2
            if outside(mid):
                out = mid
            else:
                inside = mid
        return inside

    inner = min(max(share, 1e-9), 1 - 1e-9)
    return (0.0 if share == 0 else bisect(0.0, inner)), (1.0 if share == 1 else bisect(1.0, inner))


def panel(prompts, **extra):
    return {
        "brand": "OwnBrand",
        "domain": "own.example",
        "competitors": {
            "RivalOne": {"domain": "rivalone.example", "aliases": ["Rival One Labs"]},
            "RivalTwo": {"domain": "rivaltwo.example"},
        },
        "prompts": prompts,
        **extra,
    }


def prompt(pid, cohort="category", **extra):
    text = f"which provider handles request number {pid} best"
    return {"id": pid, "cohort": cohort, "type": "best", "samples": 20, "prompt": text, **extra}


def answer(pid, run, cited=False, recommended=(), engine="engine-a", **extra):
    return {
        "engine": engine,
        "surface": "app",
        "prompt_id": pid,
        "sample_index": run,
        "text": "A plain answer without any tracked name in it.",
        "recommended": list(recommended),
        "cited_urls": ["https://own.example/guide"] if cited else ["https://reviews.example/list"],
        **extra,
    }


def series(pid, results, **extra):
    return [answer(pid, run, cited=bool(hit), **extra) for run, hit in enumerate(results, 1)]


class WilsonTests(unittest.TestCase):
    def test_nist_worked_example(self):
        # NIST/SEMATECH e-Handbook 7.2.4.1: p = 0.13, n = 200, z = 1.645 gives 0.09577.
        low, _ = panel_sampling.wilson_interval(0.13, 200, z=1.645)
        self.assertAlmostEqual(low, 0.09577, places=5)

    def test_matches_independent_solution_of_the_score_equation(self):
        for n in (2, 3, 5, 20, 500):
            for hits in {0, 1, n // 2, n - 1, n}:
                with self.subTest(n=n, hits=hits):
                    expected = solve_score_limits(hits / n, n)
                    actual = panel_sampling.wilson_interval(hits / n, n)
                    self.assertAlmostEqual(actual[0], expected[0], places=9)
                    self.assertAlmostEqual(actual[1], expected[1], places=9)

    def test_edges_have_closed_form_limits_and_nonzero_width(self):
        z2 = 1.959963984540054**2
        for n in (2, 3, 20, 500):
            low, high = panel_sampling.wilson_interval(0.0, n)
            self.assertEqual(low, 0.0)
            self.assertAlmostEqual(high, z2 / (n + z2), places=12)
            low, high = panel_sampling.wilson_interval(1.0, n)
            self.assertEqual(high, 1.0)
            self.assertAlmostEqual(low, n / (n + z2), places=12)


class ContractTests(unittest.TestCase):
    def test_v120_input_gives_v120_output_plus_new_keys(self):
        frozen = json.loads(FIXTURE.read_text(encoding="utf-8"))
        report = buyer_panel.score_buyer_panel(frozen["panel"], frozen["answers"])
        self.assertEqual(set(report) - set(frozen["expected"]), NEW_KEYS)
        old_part = {key: value for key, value in report.items() if key not in NEW_KEYS}
        # Compare serialized text: catches changed types, key order and nested additions.
        self.assertEqual(json.dumps(old_part), json.dumps(frozen["expected"]))
        self.assertEqual(list(report)[: len(old_part)], list(frozen["expected"]))

    def test_diff_accepts_a_v120_snapshot_against_a_new_one(self):
        frozen = json.loads(FIXTURE.read_text(encoding="utf-8"))
        report = buyer_panel.score_buyer_panel(frozen["panel"], frozen["answers"])
        old_diff = buyer_panel.diff_buyer_panels(frozen["expected"], frozen["expected"])
        self.assertEqual(buyer_panel.diff_buyer_panels(frozen["expected"], report), old_diff)

    def test_fixture_statistics_by_hand(self):
        frozen = json.loads(FIXTURE.read_text(encoding="utf-8"))
        report = buyer_panel.score_buyer_panel(frozen["panel"], frozen["answers"])
        overall = report["sampling"]["overall"]
        # Prompt shares: cat-01 = mean(2/3, 0), cat-02 = 0, job-01 = 0, job-02 = 1.
        self.assertEqual(overall["mean_citation_share_pct"], 33.3)
        self.assertEqual(report["summary"]["discovery_overall"]["citation_rate_pct"], 42.9)
        self.assertEqual((overall["answers"], overall["prompts"]), (7, 4))
        low, high = solve_score_limits(1 / 3, 4)
        self.assertEqual(overall["ci95_low_pct"], round(100 * low, 1))
        self.assertEqual(overall["ci95_high_pct"], round(100 * high, 1))
        # One repeated cell with 2 of 3: 3/2 * 2/3 * 1/3 = 1/3; one of three pairs agrees.
        self.assertEqual(overall["within_prompt_variance"], 0.3333)
        self.assertEqual(overall["citation_agreement_pct"], 33.3)
        # Seat sets {own, two}, {one, newco}, {own}: Jaccard 0, 1/2, 0.
        self.assertEqual(overall["brand_seat_overlap_pct"], 16.7)
        self.assertEqual(overall["prompts_with_mixed_results"], 1)
        seats = {row["cluster"]: row["distinct_brand_seats"] for row in report["brand_seats"]["by_query_cluster"]}
        self.assertEqual(seats, {"category": 4, "job": 2})
        self.assertEqual(report["brand_seats"]["overall"]["distinct_brand_seats"], 4)


class SamplingTests(unittest.TestCase):
    def score(self, prompts, answers, **extra):
        return buyer_panel.score_buyer_panel(panel(prompts, **extra), answers)["sampling"]

    def test_single_run_has_share_but_no_interval_or_variance(self):
        report = self.score([prompt("p1"), prompt("p2")], series("p1", [1]) + series("p2", [1]))
        for row in (report["overall"], *report["by_prompt"], *report["by_engine_surface"].values()):
            self.assertEqual(row["ci_status"], "single_run")
            self.assertIsNone(row["ci95_low_pct"])
            self.assertIsNone(row["ci95_high_pct"])
            self.assertIsNone(row["citation_agreement_pct"])
            self.assertIsNone(row["brand_seat_overlap_pct"])
        self.assertEqual(report["overall"]["mean_citation_share_pct"], 100.0)
        self.assertIsNone(report["overall"]["within_prompt_variance"])

    def test_one_prompt_on_two_engines_is_not_a_repeated_run(self):
        answers = series("p1", [1]) + series("p1", [1], engine="engine-b")
        self.assertEqual(self.score([prompt("p1")], answers)["overall"]["ci_status"], "single_run")

    def test_group_with_one_prompt_defers_to_its_cell(self):
        report = self.score([prompt("p1")], series("p1", [1, 1, 1]))
        self.assertEqual(report["overall"]["ci_status"], "single_prompt")
        self.assertIsNone(report["overall"]["ci95_low_pct"])
        cell = report["by_prompt"][0]
        self.assertEqual((cell["ci_status"], cell["runs"], cell["citing_runs"]), ("ok", 3, 3))
        # n / (n + z^2) = 3 / 6.8415
        self.assertEqual((cell["ci95_low_pct"], cell["ci95_high_pct"]), (43.9, 100.0))

    def test_more_runs_of_the_same_prompts_do_not_narrow_the_group_interval(self):
        prompts = [prompt(f"p{i}") for i in range(4)]
        few = [a for i in range(4) for a in series(f"p{i}", [i % 2] * 2)]
        many = [a for i in range(4) for a in series(f"p{i}", [i % 2] * 20)]
        few_row = self.score(prompts, few)["overall"]
        many_row = self.score(prompts, many)["overall"]
        low, high = solve_score_limits(0.5, 4)
        for row in (few_row, many_row):
            self.assertEqual(row["ci95_low_pct"], round(100 * low, 1))
            self.assertEqual(row["ci95_high_pct"], round(100 * high, 1))
        self.assertEqual((few_row["answers"], many_row["answers"]), (8, 80))

    def test_uneven_runs_do_not_weight_prompts_or_engines(self):
        # p1: engine-a 10/10, engine-b 0/2 -> 1/2. p2: 0/2 -> 0. Mean 25%, pooled 10/14.
        answers = series("p1", [1] * 10) + series("p1", [0, 0], engine="engine-b") + series("p2", [0, 0])
        report = self.score([prompt("p1"), prompt("p2")], answers)
        self.assertEqual(report["overall"]["mean_citation_share_pct"], 25.0)
        self.assertEqual((report["overall"]["min_runs"], report["overall"]["max_runs"]), (2, 10))
        self.assertEqual(report["by_engine_surface"]["engine-a::app"]["mean_citation_share_pct"], 50.0)
        self.assertEqual(report["by_engine_surface"]["engine-b::app"]["ci_status"], "single_prompt")

    def test_variance_and_agreement(self):
        # p1 hits 2 of 4: 4/3 * 1/4 = 1/3, agreeing pairs 2 of 6. p2 is constant: 0 and 1.
        answers = series("p1", [1, 0, 1, 0]) + series("p2", [1, 1])
        row = self.score([prompt("p1"), prompt("p2")], answers)["overall"]
        self.assertEqual(row["within_prompt_variance"], round((1 / 3 + 0) / 2, 4))
        self.assertEqual(row["citation_agreement_pct"], round(100 * (1 / 3 + 1) / 2, 1))
        self.assertEqual(row["prompts_with_mixed_results"], 1)
        # Only the own brand appears, and only in citing runs, so seats agree like citations.
        self.assertEqual(row["brand_seat_overlap_pct"], 66.7)

    def test_collection_errors_are_not_runs_and_no_answers_is_reported(self):
        answers = [answer("p1", 1, cited=True), answer("p1", 2, collection_error=True)]
        report = self.score([prompt("p1"), prompt("p2", cohort="job")], answers)
        self.assertEqual(report["by_prompt"][0]["runs"], 1)
        job = [row for row in report["by_query_cluster"] if row["cluster"] == "job"][0]
        self.assertEqual((job["ci_status"], job["answers"], job["mean_citation_share_pct"]), ("no_answers", 0, None))
        empty = self.score([prompt("p1")], [])
        self.assertEqual((empty["overall"]["ci_status"], empty["by_prompt"]), ("no_answers", []))

    def test_branded_prompts_stay_out(self):
        branded = {"id": "b1", "cohort": "branded", "type": "branded", "samples": 3, "prompt": "What is OwnBrand?"}
        report = self.score([prompt("p1"), branded], series("p1", [0, 0]) + series("b1", [1, 1, 1]))
        self.assertEqual(report["overall"]["mean_citation_share_pct"], 0.0)
        self.assertEqual([row["prompt_id"] for row in report["by_prompt"]], ["p1"])
        self.assertEqual([row["cluster"] for row in report["by_query_cluster"]], ["category"])

    def test_answer_order_does_not_change_the_report(self):
        answers = series("p1", [1, 0, 1]) + series("p2", [0, 1], engine="engine-b")
        prompts = [prompt("p1"), prompt("p2")]
        self.assertEqual(
            json.dumps(self.score(prompts, answers)), json.dumps(self.score(prompts, answers[::-1]))
        )


class BrandSeatTests(unittest.TestCase):
    def seats(self, prompts, answers, **extra):
        return buyer_panel.score_buyer_panel(panel(prompts, **extra), answers)["brand_seats"]

    def test_spellings_aliases_and_legal_forms_are_one_seat(self):
        names = ["NewCo", "newco, Inc.", "NEWCO™", "ＮｅｗＣｏ L.L.C.", "New\u200bCo", "“NewCo”"]
        answers = [answer("p1", i, recommended=[name]) for i, name in enumerate(names, 1)]
        answers += [answer("p1", 10, recommended=["Rival One Labs"]), answer("p1", 11, recommended=["RivalOne LLC"])]
        row = self.seats([prompt("p1")], answers)["overall"]
        self.assertEqual(row["distinct_brand_seats"], 2)
        self.assertEqual(
            [(s["brand"], s["tracked"], s["answers"]) for s in row["seats"]],
            [("NewCo", False, 6), ("RivalOne", True, 2)],
        )

    def test_no_fuzzy_merge_and_symbols_survive(self):
        answers = [answer("p1", 1, recommended=["New Co", "NewCo", "Tool C", "Tool C++", "!!!"])]
        self.assertEqual(self.seats([prompt("p1")], answers)["overall"]["distinct_brand_seats"], 5)

    def test_tracked_brands_that_normalize_alike_stay_apart(self):
        competitors = {"Acme Inc": {"domain": "a.example"}, "Acme LLC": {"domain": "b.example"}}
        answers = [answer("p1", 1, recommended=["Acme Inc", "Acme LLC"])]
        row = self.seats([prompt("p1")], answers, competitors=competitors)["overall"]
        self.assertEqual({s["brand"] for s in row["seats"]}, {"Acme Inc", "Acme LLC"})

    def test_named_recommended_and_site_cited_are_separate(self):
        answers = [
            answer("p1", 1, text="RivalOne and RivalOne again. Zenith Tools exists too."),
            answer("p1", 2, recommended=["RivalTwo", "NewCo"], cited_urls=["https://docs.rivalone.example/x"]),
        ]
        row = self.seats([prompt("p1")], answers)["overall"]
        self.assertEqual(row["distinct_brand_seats"], 3)
        self.assertEqual(
            (row["recommended_brand_seats"], row["named_brand_seats"], row["site_cited_brand_seats"]), (2, 1, 1)
        )
        self.assertEqual(row["untracked_brand_seats"], 1)
        one = [s for s in row["seats"] if s["brand"] == "RivalOne"][0]
        self.assertEqual(
            (one["answers"], one["named_answers"], one["recommended_answers"], one["site_cited_answers"]), (2, 1, 0, 1)
        )

    def test_declared_clusters_and_cohort_fallback_do_not_mix(self):
        prompts = [
            prompt("p1", cluster="Pricing"),
            prompt("p2", cohort="job", cluster=" pricing "),
            prompt("p3", cluster="job"),
            prompt("p4", cohort="job"),
        ]
        answers = [answer(f"p{i}", 1, recommended=[f"Brand{i}"]) for i in range(1, 5)]
        rows = self.seats(prompts, answers)["by_query_cluster"]
        self.assertEqual(
            [(r["cluster"], r["cluster_source"], r["prompts"], r["distinct_brand_seats"]) for r in rows],
            [("Pricing", "declared", 2, 2), ("job", "declared", 1, 1), ("job", "cohort", 1, 1)],
        )

    def test_invalid_cluster_is_rejected(self):
        for bad in (5, "", "x" * 121, ["a"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "cluster"):
                buyer_panel.validate_buyer_panel(panel([prompt("p1", cluster=bad)]))

    def test_seat_list_is_bounded_but_counts_are_not(self):
        answers = [answer("p1", 1, recommended=[f"Brand{i:03d}" for i in range(100)])]
        row = self.seats([prompt("p1")], answers)["overall"]
        self.assertEqual((row["distinct_brand_seats"], len(row["seats"]), row["seats_truncated"]), (100, 50, True))


class CliTests(unittest.TestCase):
    def test_score_writes_new_sections_and_escapes_names(self):
        doc = panel([prompt("p1", cluster="a|b"), prompt("p2", cluster="a|b")])
        answers = series("p1", [1, 0, 1]) + series("p2", [0, 0, 0])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "panel.json").write_text(json.dumps(doc), encoding="utf-8")
            (root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
            args = ["buyer-panel", "score", "--panel", str(root / "panel.json"), "--answers", str(root / "answers.json")]
            with contextlib.redirect_stdout(io.StringIO()):
                code = cli.main([*args, "--json-out", str(root / "r.json"), "--md-out", str(root / "r.md")])
            self.assertEqual(code, 0)
            report = json.loads((root / "r.json").read_text(encoding="utf-8"))
            text = (root / "r.md").read_text(encoding="utf-8")
        self.assertTrue(NEW_KEYS <= set(report))
        self.assertIn("## Repeated Runs", text)
        self.assertIn("## Brand Seats", text)
        self.assertIn("a\\|b", text)
        low, high = solve_score_limits(1 / 3, 2)
        self.assertIn(f"{round(100 * low, 1)}% to {round(100 * high, 1)}%", text)
        self.assertTrue(math.isfinite(report["sampling"]["overall"]["mean_citation_share_pct"]))


if __name__ == "__main__":
    unittest.main()
