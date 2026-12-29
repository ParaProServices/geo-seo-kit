import hashlib
import json
import unittest
from copy import deepcopy
from pathlib import Path

from parapro_aeo import accuracy, sov, tracker
from parapro_aeo.common import read_json

EX = Path(__file__).resolve().parents[1] / "examples"
HOSTS = {"atlas": "atlas.invalid"}
ENGINES = ["demo"]
GUIDE = "https://atlas.invalid/guide"


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.state = tracker.defaults(tracker.SCHEMA["properties"])
        tracker.add_prompts(self.state, read_json(EX / "prompts.json"))
        self.runs = read_json(EX / "runs.json")
        self.targets = read_json(EX / "targets.json")

    def record(self, items, replace=False):
        return tracker.record_runs(self.state, items, HOSTS, ENGINES, replace)

    def test_normalization(self):
        norm = tracker.normalize_url
        self.assertEqual(
            norm(GUIDE), norm("https://ATLAS.invalid:443/guide/?utm_id=1&gclid=x#more")
        )
        self.assertNotEqual(norm(GUIDE), norm(GUIDE + "?page=2"))
        self.assertNotEqual(norm(GUIDE), norm(GUIDE.lower().replace("guide", "Guide")))
        self.assertEqual(norm(GUIDE + "?a=1&b=2"), norm(GUIDE + "?b=2&a=1"))

    def test_import_merge_and_rank(self):
        tracker.import_targets(self.state, self.targets, HOSTS)
        tracker.import_targets(
            self.state,
            [dict(self.targets[0], overlap_count=3, url=self.targets[0]["url"] + "/")],
            HOSTS,
        )
        targets = self.state["outreach_targets"]
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["overlap_count"], 3)
        self.assertEqual(next(tracker.leaderboard(targets))["rank"], 1)
        self.assertEqual(next(tracker.funnel(targets, HOSTS))["pitch_rate"], "0.0%")
        # K10: lowering overlap_count requires --replace
        with self.assertRaisesRegex(ValueError, "--replace"):
            tracker.import_targets(
                self.state, [dict(self.targets[0], overlap_count=1)], HOSTS
            )
        tracker.import_targets(
            self.state,
            [dict(self.targets[0], overlap_count=1, prompt_ids=[])],
            HOSTS,
            replace=True,
        )
        self.assertEqual(self.state["outreach_targets"][0]["overlap_count"], 1)
        self.assertEqual(self.state["outreach_targets"][0]["prompt_ids"], [])

    def test_placement_window_and_backfill(self):
        tracker.import_targets(self.state, self.targets, HOSTS)
        later = dict(self.runs[1], run_date_utc="2026-01-19")
        self.record([later])
        self.record(self.runs)
        rows = tracker.analyze(self.state, HOSTS, ENGINES)
        self.assertEqual(
            [r["newly_placed_url_cited"] for r in rows], [False, True, False]
        )
        self.assertEqual(rows[2]["transition"], "cited -> cited")
        metrics, md, _ = sov.sov_report(rows, HOSTS, ENGINES)
        self.assertEqual(metrics[0]["placed_url_citation_rate_pct"], "100.00")
        self.assertEqual(metrics[0]["direct_citation_delta_pp"], "0.00")
        self.assertIn("trail.invalid (1)", md)

    def test_replacement_and_tamper_detection(self):
        self.record(self.runs)
        self.record(self.runs)
        revised = dict(self.runs[0], brand_mentioned=True)
        with self.assertRaises(ValueError):
            self.record([revised])
        self.record([revised], replace=True)
        self.state["weekly_runs"][0]["brand_cited_directly"] = True
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            tracker.analyze(self.state, HOSTS, ENGINES)

    def test_cross_brand_and_chronology(self):
        tracker.import_targets(self.state, self.targets, HOSTS)
        target = self.state["outreach_targets"][0]
        for change in (
            {"pitch_date": "2026-01-18"},
            {"placed_url": GUIDE},
            {"prompt_ids": ["unknown"]},
            {"followup_dates": ["2026-01-01"]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                tracker.check_target({**target, **change}, {"packing": "atlas"}, HOSTS)
        with self.assertRaises(ValueError):
            tracker.import_targets(self.state, [dict(target, url=GUIDE)], HOSTS)

    def test_schema_types_and_flags(self):
        for change in (
            {"engine": "unknown"},
            {"brand_recommended": True},
            {"run_date_utc": "2026-02-30"},
            {"brand_mentioned": 1},
            {"prompt_id": "bad"},
            {"prompt_id": "packing\n"},
            {"unknown": 0},
            {"brand_cited_directly": True},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                tracker.record_runs(
                    deepcopy(self.state), [dict(self.runs[0], **change)], HOSTS, ENGINES
                )
        with self.assertRaisesRegex(ValueError, "duplicate weekly"):
            self.record([self.runs[0], dict(self.runs[0], run_date_utc="2026-01-06")])

    def test_search_baseline_is_separate(self):
        baseline = [
            dict(
                prompt_id="packing",
                brand="atlas",
                run_date_utc="2026-01-05",
                prompt_text=self.state["prompts"][0]["prompt_text"],
                result_urls=[GUIDE],
                brand_result=True,
                report_cited_urls=None,
                report_brand_mentioned=None,
                report_brand_cited_directly=None,
            )
        ]
        data, md, export = tracker.report(self.state, [], HOSTS, baseline)
        self.assertEqual(data["weekly"], [])
        self.assertEqual(data["search"][0]["result_count"], 1)
        self.assertIn("Week 0", md)
        self.assertIn("result_count", export)
        with self.assertRaises(ValueError):
            tracker.report(self.state, [], HOSTS, baseline * 2)

    def test_empty_and_tied_domains(self):
        rows, md, _ = sov.sov_report([], HOSTS, ENGINES)
        self.assertEqual(rows[0]["runs"], 0)
        self.assertIn("No weekly observations", md)
        self.assertEqual(sov.top_domains({"z": 3, "a": 3}), "a (3), z (3)")

    def test_weekly_delta_uses_common_prompt_intersection(self):
        changes = [
            {"run_date_utc": "2026-01-05", "brand": "atlas", "engine": "demo", "prompt_id": "p1",
             "brand_mentioned": True, "brand_recommended": False, "brand_cited_directly": False, "placed_urls": [], "cited_urls": ""},
            {"run_date_utc": "2026-01-05", "brand": "atlas", "engine": "demo", "prompt_id": "p2",
             "brand_mentioned": False, "brand_recommended": False, "brand_cited_directly": False, "placed_urls": [], "cited_urls": ""},
            {"run_date_utc": "2026-01-12", "brand": "atlas", "engine": "demo", "prompt_id": "p1",
             "brand_mentioned": True, "brand_recommended": False, "brand_cited_directly": False, "placed_urls": [], "cited_urls": ""},
            {"run_date_utc": "2026-01-12", "brand": "atlas", "engine": "demo", "prompt_id": "p2",
             "brand_mentioned": False, "brand_recommended": False, "brand_cited_directly": False, "placed_urls": [], "cited_urls": ""},
            {"run_date_utc": "2026-01-12", "brand": "atlas", "engine": "demo", "prompt_id": "p3",
             "brand_mentioned": True, "brand_recommended": True, "brand_cited_directly": False, "placed_urls": [], "cited_urls": ""},
        ]
        rows, md_text, csv_text = sov.sov_report(changes, HOSTS, ENGINES)
        week2 = next(r for r in rows if r["week_start_utc"] == "2026-01-12")
        self.assertEqual(week2["common_prompt_count"], 2)
        self.assertEqual(week2["excluded_unmatched_prompts"], 1)
        self.assertEqual(week2["mention_rate_pct"], "66.67")
        self.assertEqual(week2["mention_delta_pp"], "0.00")
        self.assertEqual(
            csv_text.splitlines()[0].split(",")[-2:],
            ["common_prompt_count", "excluded_unmatched_prompts"],
        )
        self.assertEqual(sov.SOV_FIELDS[-2:], ["common_prompt_count", "excluded_unmatched_prompts"])
        self.assertIn("delta_pp compares common prompts shared across both adjacent weeks", md_text)
        self.assertNotIn("Prompt mix can change.", md_text)

        # Duplicate runs of one prompt in week 1 must not skew per-prompt common delta.
        dup_changes = [
            changes[0],
            changes[0],
            changes[1],
            changes[2],
            changes[3],
        ]
        dup_rows, _, _ = sov.sov_report(dup_changes, HOSTS, ENGINES)
        dup_w2 = next(r for r in dup_rows if r["week_start_utc"] == "2026-01-12")
        self.assertEqual(dup_w2["mention_delta_pp"], "0.00")

        # Legacy rows omitting prompt_id fall back to all-runs week-over-week delta.
        legacy = [{k: v for k, v in row.items() if k != "prompt_id"} for row in changes]
        leg_rows, _, _ = sov.sov_report(legacy, HOSTS, ENGINES)
        leg_w2 = next(r for r in leg_rows if r["week_start_utc"] == "2026-01-12")
        self.assertEqual(leg_w2["common_prompt_count"], 0)
        self.assertEqual(leg_w2["mention_delta_pp"], "16.67")


class AccuracyTests(unittest.TestCase):
    def setUp(self):
        self.pack = read_json(EX / "accuracy_rules.json")
        self.state = {"prompts": [], "outreach_targets": []}

    def score(self, text, **extra):
        return accuracy.scorecard(
            self.state,
            [dict(brand="atlas", answer=text, **extra)],
            accuracy.validate_pack(self.pack),
            tracker.normalize_url,
        )["results"][0]

    def test_supported_missing_and_omitted(self):
        self.assertEqual(
            self.score("Atlas offers 2 maps.\nSource: " + GUIDE)["citation_status"],
            "supported_citation",
        )
        self.assertEqual(
            self.score("Atlas offers 2 maps.")["unsupported_claim_types"],
            ["quantitative"],
        )
        self.assertEqual(
            self.score("Atlas offers maps.")["citation_status"], "unsupported_mention"
        )
        self.assertEqual(self.score("A map.")["citation_status"], "omitted")
        self.assertEqual(
            self.score("Atlas offers 2 maps. Other notes " + GUIDE)["severity"],
            "MEDIUM_UNSUPPORTED",
        )

    def test_negation_scope_and_pronoun(self):
        self.pack["brands"]["trail"] = {"alias": "trail", "rules": [], "sources": []}
        for text in (
            "Atlas never guarantees delivery.",
            "Atlas offers maps but Trail guarantees delivery.",
            "Atlas guarantees delivery?",
        ):
            self.assertFalse(self.score(text)["findings"])
        self.assertEqual(
            self.score("Atlas offers maps. It guarantees delivery.")["severity"],
            "HIGH_ENTITY_DRIFT",
        )

    def test_held_rules_and_sentence_scope(self):
        spec = self.pack["rules"]["delivery"]
        spec["requires_hold"] = True
        self.assertFalse(self.score("Atlas guarantees delivery.")["findings"])
        self.pack["brands"]["atlas"]["held"] = True
        self.assertTrue(self.score("Atlas guarantees delivery.")["findings"])
        self.assertFalse(
            self.score("Atlas guarantees delivery when ready.")["findings"]
        )
        spec.pop("requires_hold")
        spec["sentence_scope"] = "shipping"
        self.assertTrue(self.score("Shipping guarantees delivery.")["findings"])
        self.assertFalse(
            self.score("Shipping versus pickup guarantees delivery.")["findings"]
        )

    def test_synthetic_retirement(self):
        self.pack["retired_label_sha256"] = hashlib.sha256(b"legacy").hexdigest()
        self.pack["rules"]["retired_active"] = {
            "pattern": "available",
            "severity": "HIGH_ENTITY_DRIFT",
        }
        row = self.score(
            "Legacy is available.", engine="legacy-retired-example.invalid"
        )
        self.assertEqual(row["findings"][0]["rule"], "retired_active")
        self.assertNotIn("legacy", json.dumps(row))
        self.assertFalse(self.score("Legacy was available.")["findings"])

    def test_invalid_rules_dates_and_urls(self):
        with self.assertRaises(ValueError):
            self.score("Atlas", run_date_utc="2026-02-30")
        with self.assertRaises(ValueError):
            self.score("Atlas", cited_urls=["no URL"])
        self.pack["brands"]["atlas"]["rules"].append("undefined")
        with self.assertRaises(ValueError):
            accuracy.validate_pack(self.pack)

        # Inline regex flags in brand alias and non-string retired_label_sha256
        bad_alias = deepcopy(read_json(EX / "accuracy_rules.json"))
        bad_alias["brands"]["atlas"]["alias"] = "(?i)atlas"
        with self.assertRaises(ValueError):
            accuracy.validate_pack(bad_alias)

        bad_sha = deepcopy(read_json(EX / "accuracy_rules.json"))
        bad_sha["retired_label_sha256"] = 12345
        with self.assertRaises(ValueError):
            accuracy.validate_pack(bad_sha)

        # K9: retired_active rule without retired_label_sha256 must fail validation
        bad_ret = deepcopy(read_json(EX / "accuracy_rules.json"))
        bad_ret["rules"]["retired_active"] = {
            "pattern": "available",
            "severity": "HIGH_ENTITY_DRIFT",
        }
        with self.assertRaisesRegex(ValueError, "retired_label_sha256"):
            accuracy.validate_pack(bad_ret)
