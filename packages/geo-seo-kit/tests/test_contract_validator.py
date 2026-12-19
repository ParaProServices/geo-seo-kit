"""Contract validator tests covering all 17 schemas / 19 live representations and Round 12 regressions."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

from parapro_aeo import contract_validator as cv

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "v060_contract_samples.json"


class ContractValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.fixture_doc = raw
        cls.samples = raw["samples"]
        cls.by_label = {entry["label"]: entry for entry in cls.samples}

    def _copy_sample(self, label: str) -> dict:
        return copy.deepcopy(self.by_label[label]["payload"])

    def test_all_19_representations_and_17_schemas_validate_cleanly(self) -> None:
        self.assertEqual(len(self.samples), 19)
        self.assertEqual(self.fixture_doc["schema_count"], 17)
        self.assertEqual(self.fixture_doc["representation_count"], 19)

        seen_families: set[str] = set()
        for entry in self.samples:
            label = entry["label"]
            family = entry["family"]
            payload = entry["payload"]
            with self.subTest(label=label, family=family):
                canonical = cv.resolve_canonical_family(family)
                seen_families.add(canonical)
                cv.validate_artifact(family, payload)

        self.assertEqual(sorted(seen_families), sorted(cv.SUPPORTED_ARTIFACTS))
        self.assertEqual(len(cv.SUPPORTED_DASHBOARD_FAMILIES), 11)

    def test_invalid_watch_date_keeps_error_report_valid(self) -> None:
        from parapro_aeo import watch

        report = watch.evaluate_watch_batch(
            [{"url": "https://example.org/", "shipped_at": "2026-02-29"}],
            as_of="2026-03-01", dry_run=True,
        )
        self.assertEqual(report["items"][0]["status"], "data_error")
        self.assertIsNone(report["items"][0]["shipped_at"])
        cv.validate_artifact("watch", report)

    def test_scoreboard_and_watch_calendar_dates(self) -> None:
        for family, path, keys in (
            ("scoreboard", (), ("ai_data_start",)),
            ("scoreboard", ("curve", "weeks", 0), ("start_date", "end_date")),
            ("scoreboard", ("curve", "weeks", 0, "ai_search"), ("ai_data_start",)),
            ("scoreboard", ("known_search_updates", 0), ("start_date", "end_date", "announced_date")),
            ("watch", ("items", 0), ("shipped_at",)),
        ):
            for key in keys:
                doc = self._copy_sample(family)
                target = doc
                for part in path:
                    target = target[part]
                target[key] = "2024-02-29"
                cv.validate_artifact(family, doc)
                for bad in ("2026-02-29", "20260102", "2026-01-01T12:00:00Z"):
                    with self.subTest(path=path, key=key, bad=bad):
                        target[key] = bad
                        with self.assertRaises(cv.ContractValidationError):
                            cv.validate_artifact(family, doc)

    def test_family_aliases_and_unknown_families(self) -> None:
        for alias, target in cv.FAMILY_ALIASES.items():
            with self.subTest(alias=alias):
                self.assertEqual(cv.resolve_canonical_family(alias), target)

        for bad in ("", "   ", "nonexistent-schema", None, 123):
            with self.subTest(bad=bad):
                with self.assertRaises(cv.ContractValidationError):
                    cv.resolve_canonical_family(bad)  # type: ignore[arg-type]

    def test_r12_b1_ctr_opportunity_row_equality_position_and_impressions(self) -> None:
        ctr_base = self._copy_sample("ctr-audit")
        cv.validate_artifact("ctr-audit", ctr_base)

        # 1) Fabricated opportunity metrics diverging from its originating row
        m_fab = copy.deepcopy(ctr_base)
        opp0 = m_fab["opportunities"][0]
        opp0["clicks"] = 0
        opp0["impressions"] = 5000
        opp0["actual_ctr"] = 0.0
        opp0["ctr_gap"] = opp0["expected_ctr"]
        opp0["estimated_missed_clicks"] = round(opp0["expected_ctr"] * 5000, 2)
        m_fab["summary"]["total_estimated_missed_clicks"] = round(
            sum(float(o["estimated_missed_clicks"]) for o in m_fab["opportunities"]), 2
        )
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_fab)

        # 2) Opportunity position=999999.0 even when mutated on BOTH opp and matching row
        m_pos_hi = copy.deepcopy(ctr_base)
        key0 = (m_pos_hi["opportunities"][0]["canonical_url"], m_pos_hi["opportunities"][0]["query"])
        m_pos_hi["opportunities"][0]["position"] = 999999.0
        for row in m_pos_hi["rows"]:
            if (row["canonical_url"], row["query"]) == key0:
                row["position"] = 999999.0
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_pos_hi)

        # 3) Sub-1.0 position=0.5 on row
        m_pos_lo = copy.deepcopy(ctr_base)
        m_pos_lo["rows"][-1]["position"] = 0.5
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_pos_lo)

        # 4) Flagged opportunity with impressions < thresholds.min_impressions
        m_low_imp = copy.deepcopy(ctr_base)
        opp_li = m_low_imp["opportunities"][0]
        key_li = (opp_li["canonical_url"], opp_li["query"])
        matching_row = next(
            r for r in m_low_imp["rows"] if (r["canonical_url"], r["query"]) == key_li
        )
        for target in (opp_li, matching_row):
            target["clicks"] = 0
            target["impressions"] = 10
            target["actual_ctr"] = 0.0
            target["ctr_gap"] = target["expected_ctr"]
            target["estimated_missed_clicks"] = round(target["expected_ctr"] * 10, 2)
        m_low_imp["summary"]["total_estimated_missed_clicks"] = round(
            sum(float(o["estimated_missed_clicks"]) for o in m_low_imp["opportunities"]), 2
        )
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_low_imp)

        # 5) Row-level estimated_missed_clicks drift (+0.04)
        m_row_drift = copy.deepcopy(ctr_base)
        m_row_drift["rows"][0]["estimated_missed_clicks"] = round(
            m_row_drift["rows"][0]["estimated_missed_clicks"] + 0.04, 2
        )
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_row_drift)

        # 6) Duplicate (canonical_url, query) inside rows
        m_dup = copy.deepcopy(ctr_base)
        m_dup["rows"].append(copy.deepcopy(m_dup["rows"][-1]))
        m_dup["pagination"]["total_rows"] += 1
        m_dup["pagination"]["returned_rows"] += 1
        m_dup["summary"]["total_gsc_rows"] += 1
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_dup)

    def test_r12_h3_fable_m1_space_separated_timestamps_rejected(self) -> None:
        cohort_base = self._copy_sample("cohort-retention")
        ledger_base = self._copy_sample("history-ledger")
        archive_base = self._copy_sample("gsc-page-archive-complete")

        bad_space_timestamps = (
            "2026-12-01 00:00:00Z",
            "2026-12-01 12:30:45+00:00",
            "2026-12-01 12:30:45",
        )
        for bad_ts in bad_space_timestamps:
            with self.subTest(bad_ts=bad_ts):
                with self.assertRaises(cv.ContractValidationError):
                    cv._parse_iso_timestamp_utc(bad_ts, "test.ts")
                with self.assertRaises(cv.ContractValidationError):
                    cv._req_iso_date_or_datetime(bad_ts, "test.dt")

                m_coh = copy.deepcopy(cohort_base)
                m_coh["reference_ts_utc"] = bad_ts
                with self.assertRaises(cv.ContractValidationError):
                    cv.validate_artifact("cohort-retention", m_coh)

                m_led = copy.deepcopy(ledger_base)
                m_led["updated_at_utc"] = bad_ts
                with self.assertRaises(cv.ContractValidationError):
                    cv.validate_artifact("history", m_led)

                m_arc = copy.deepcopy(archive_base)
                m_arc["updated_at_utc"] = bad_ts
                with self.assertRaises(cv.ContractValidationError):
                    cv.validate_artifact("gsc-page-archive.v1", m_arc)

    def test_fable_m2_utc_overflow_timestamps_raise_contract_validation_error(self) -> None:
        """Extreme offset timestamps MUST raise ContractValidationError, NEVER uncaught OverflowError."""
        cohort_base = self._copy_sample("cohort-retention")
        ledger_base = self._copy_sample("history-ledger")
        archive_base = self._copy_sample("gsc-page-archive-complete")

        overflow_timestamps = (
            "0001-01-01T00:00:00+01:00",
            "0001-01-01T00:00:00+23:59",
            "9999-12-31T23:59:59-23:59",
            "9999-12-31T23:59:59-01:00",
        )
        for bad_ts in overflow_timestamps:
            with self.subTest(bad_ts=bad_ts):
                with self.assertRaises(cv.ContractValidationError):
                    cv._parse_iso_timestamp_utc(bad_ts, "test.ov_ts")
                with self.assertRaises(cv.ContractValidationError):
                    cv._req_iso_date_or_datetime(bad_ts, "test.ov_dt")

                m_coh = copy.deepcopy(cohort_base)
                m_coh["reference_ts_utc"] = bad_ts
                with self.assertRaises(cv.ContractValidationError):
                    cv.validate_artifact("cohort-retention", m_coh)

                m_led = copy.deepcopy(ledger_base)
                m_led["updated_at_utc"] = bad_ts
                with self.assertRaises(cv.ContractValidationError):
                    cv.validate_artifact("history", m_led)

                m_arc = copy.deepcopy(archive_base)
                m_arc["updated_at_utc"] = bad_ts
                with self.assertRaises(cv.ContractValidationError):
                    cv.validate_artifact("gsc-page-archive.v1", m_arc)

        # Cohort cutoff subtraction overflow (0001-01-01T00:00:00Z - 7 days) also caught cleanly
        m_min_year = copy.deepcopy(cohort_base)
        m_min_year["reference_ts_utc"] = "0001-01-01T00:00:00Z"
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("cohort-retention", m_min_year)

    def test_r12_m1_decay_mixed_provenance_and_empty_windows(self) -> None:
        decay_base = self._copy_sample("content-decay")
        cv.validate_artifact("content-decay", decay_base)

        # 1) Empty windows -> rejected
        d_empty = copy.deepcopy(decay_base)
        d_empty["windows"] = []
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("content-decay", d_empty)

        # 2) Mixed decay provenance with windows_comparable=True -> rejected
        d_mixed_mode = copy.deepcopy(decay_base)
        d_mixed_mode["windows"][0]["brand_filter_mode"] = "brand_regex"
        d_mixed_mode["windows"][0]["brand_regex"] = "acme"
        d_mixed_mode["windows"][0]["classifier_id"] = None
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("content-decay", d_mixed_mode)

        # 3) Overlapping windows -> rejected
        d_overlap = copy.deepcopy(decay_base)
        d_overlap["windows"][1]["window_start"] = d_overlap["windows"][0]["window_end"]
        d_overlap["windows"][1]["window_id"] = (
            f"{d_overlap['windows'][1]['window_start']}..{d_overlap['windows'][1]['window_end']}"
        )
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("content-decay", d_overlap)

        # 4) Extra unknown window_clicks key -> rejected
        d_extra_wc = copy.deepcopy(decay_base)
        d_extra_wc["all_items"][0]["window_clicks"]["2020-01-01..2020-01-28"] = 50
        for flagged in d_extra_wc["flagged"]:
            if flagged["target"] == d_extra_wc["all_items"][0]["target"]:
                flagged["window_clicks"]["2020-01-01..2020-01-28"] = 50
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("content-decay", d_extra_wc)

    def test_r12_m2_watch_cro_and_cohort_cross_field_invariants(self) -> None:
        # 1) Watch anomaly relabeled 'ok' -> rejected
        w_relabel = self._copy_sample("watch")
        self.assertEqual(w_relabel["items"][0]["traffic_check"]["status"], "anomaly")
        w_relabel["ok"] = True
        w_relabel["ok_count"] = len(w_relabel["items"])
        w_relabel["anomaly_count"] = 0
        w_relabel["items"][0]["status"] = "ok"
        w_relabel["items"][0]["recommendation"] = "keep_monitoring"
        w_relabel["items"][0]["ok"] = True
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("watch", w_relabel)

        # 2) CRO has_primary_cta=False despite opening_dom_cta.found=True -> rejected
        cro_flip = self._copy_sample("cro-audit")
        mutated = False
        for pg in cro_flip["pages"]:
            if pg["page_type"] == "landing" and pg["opening_dom_cta"]["found"] is True:
                pg["has_primary_cta"] = False
                mutated = True
                break
        self.assertTrue(mutated)
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("cro-audit", cro_flip)

        # 3) Cohort d30_eligible_users > d7_eligible_users -> rejected
        coh_mono = self._copy_sample("cohort-retention")
        for blk in (coh_mono["engines"]["chatgpt"], coh_mono["overall"], coh_mono["ai_engines_combined"]):
            blk["d7_eligible_users"] = 0
            blk["d7_retained_users"] = 0
            blk["d7_right_censored_excluded"] = blk["users"]
            blk["d7_retention_pct"] = None
            blk["d30_eligible_users"] = 1
            blk["d30_retained_users"] = 0
            blk["d30_right_censored_excluded"] = blk["users"] - 1
            blk["d30_retention_pct"] = 0.0
        coh_mono["d7_retention_by_engine"]["chatgpt"] = None
        coh_mono["d30_retention_by_engine"]["chatgpt"] = 0.0
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("cohort-retention", coh_mono)

    def test_r12_m3_ctr_out_of_range_offset_and_417_09_aggregate(self) -> None:
        ctr_base = self._copy_sample("ctr-audit")
        self.assertEqual(ctr_base["summary"]["total_estimated_missed_clicks"], 417.0)

        # 1) Exact 417.09 aggregate (+0.09 drift from exact 417.00) -> rejected
        m_417_09 = copy.deepcopy(ctr_base)
        m_417_09["summary"]["total_estimated_missed_clicks"] = 417.09
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", m_417_09)

        # 2) Valid out-of-range offset pagination passes cleanly
        past_end = copy.deepcopy(ctr_base)
        past_end["rows"] = []
        past_end["opportunities"] = []
        past_end["page_snippets"] = []
        past_end["pagination"]["offset"] = 999999
        past_end["pagination"]["returned_rows"] = 0
        past_end["pagination"]["returned_opportunities"] = 0
        past_end["pagination"]["returned_page_snippets"] = 0
        past_end["pagination"]["truncated"] = False
        past_end["pagination"]["next_offset"] = None
        past_end["pagination"]["byte_capped"] = False
        cv.validate_artifact("ctr-audit", past_end)

        # 3) Out-of-range offset claiming truncated=True / next_offset -> rejected
        bad_past_end = copy.deepcopy(past_end)
        bad_past_end["pagination"]["truncated"] = True
        bad_past_end["pagination"]["next_offset"] = 1000000
        with self.assertRaises(cv.ContractValidationError):
            cv.validate_artifact("ctr-audit", bad_past_end)


if __name__ == "__main__":
    unittest.main()
