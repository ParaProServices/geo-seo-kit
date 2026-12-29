"""Compare live producer contracts with independent snapshots and the dashboard."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest

from parapro_aeo import (
    attribution, bing_ai, bot_logs, cohort_retention as cohort, content_decay, cro_audit as cro,
    ctr_audit as ctr, gsc, gsc_genai, gsc_scoreboard, history, prioritize, semantic_audit,
    report_dashboard, snippet_telemetry, watch,
)
from parapro_aeo.contract_validator import (
    ContractValidationError, SUPPORTED_ARTIFACTS, SUPPORTED_DASHBOARD_FAMILIES, validate_artifact,
)
from test_gsc_page_archive import accepts, mutations
from test_report_dashboard import required_fields

FIXTURES = Path(__file__).parent / "fixtures"
EXPECTED = json.loads((FIXTURES / "expected_contracts.json").read_text("utf-8"))
FAMILIES = EXPECTED["families"]
SAMPLES = {
    sample["label"]: sample["payload"]
    for sample in json.loads((FIXTURES / "v060_contract_samples.json").read_text("utf-8"))["samples"]
}
SITE = "https://example.com"
WINDOWS = (("2026-09-23", "2026-10-20"), ("2026-10-21", "2026-11-17"), ("2026-11-18", "2026-12-15"))


def archive(path, windows, mode="gsc_branded_classification"):
    for (start, end), rows in windows:
        result = gsc.archive_gsc_page_window(
            path, rows, site=SITE, window_start=start, window_end=end,
            brand_filter_mode=mode, classifier_id="v1-brand-filter" if mode == "preclassified_verified" else None,
            reference_date="2026-12-18",
        )
    return result


def observation(path, clicks, impressions, modified=None):
    return dict(url=SITE + path, clicks=clicks, impressions=impressions,
                branded_classification="NON_BRANDED", date_modified=modified)


def archives(root, expanded):
    if expanded:
        complete = archive(root / "single.json", [(WINDOWS[-1], [
            observation("/a", 100, 1000, "2026-06-01"), observation("/b", 80, 900, "2026-06-01"),
        ])])
        decay_windows = []
        for month, clicks in zip(("09", "10", "11"), (100, 80, 40)):
            row = observation("/guides/audit-workflows", clicks, 1000, "2026-06-01")
            row["non_brand_clicks"] = clicks
            decay_windows.append(((f"2026-{month}-01", f"2026-{month}-28"), [row]))
        source = archive(root / "decay.json", decay_windows, "preclassified_verified")
    else:
        complete_rows = []
        partial_rows = []
        for i, (alpha, beta, healthy) in enumerate(((120, 140, 80), (90, 100, 82), (48, 55, 85))):
            complete_rows.append([
                observation("/guide/decaying-alpha", alpha, alpha * 20, "2026-06-01"),
                observation("/guide/decaying-beta", beta, beta * 20, "2026-05-15"),
                observation("/guide/healthy", healthy, healthy * 20, "2026-06-01"),
            ])
            partial_rows.append([
                observation("/guide/complete-page", 120 - 30*i, 2000 - 400*i, None if i else "2026-07-15"),
                observation("/guide/partial-page", 100 - 30*i, (1500, 1200, 900)[i], None if i else "2026-08-01"),
                observation("/guide/partial-page", None if i else 0, (200, 180, 150)[i]),
            ])
        complete = source = archive(root / "complete.json", zip(WINDOWS, complete_rows))
        yield "gsc-page-archive-partial", archive(root / "partial.json", zip(WINDOWS, partial_rows))
    yield "gsc-page-archive-complete", complete
    yield "content-decay", content_decay.audit_content_decay(
        source, reference_date="2026-12-01" if expanded else "2026-12-18"
    )


def produce(root, mode):
    inputs = EXPECTED[mode]
    expanded = mode == "expanded"
    brand = "ExampleBrand" if expanded else "acme.example"
    ledger = dict(schema=history.SCHEMA_ID, version=history.VERSION, entries=[], updated_at_utc="2026-11-01T00:00:00Z")
    for i, day in enumerate(("2026-11-01", "2026-12-01") if expanded else ("2026-12-01", "2026-12-08")):
        data = dict(gsc_data={"clicks": (100, 130)[i], "impressions": (2000, 2400)[i]})
        if expanded:
            data = dict(
                gsc_data={"gsc_web_clicks": (111, 222)[i], "gsc_web_impressions": (2200, 4100)[i]},
                bing_data={"bing_ai_citations": (12, 29)[i], "bing_ai_cited_pages": (4, 9)[i]},
                bot_logs_data={"ai_search_bot_hits": (40, 88)[i], "bot_blocked_hits": (2, 3)[i]},
                brand_audit_data={"overall": {"mention_rate_pct": (45.5, 62.5)[i]}},
            )
        ledger, _, _ = history.record_snapshot(ledger, snapshot_date=day, brand=brand, **data)
    retention = cohort.compute_cohort_metrics(**inputs["cohort"])
    for day in (["2026-12-15"] if expanded else ["2026-12-08", "2026-12-15"]):
        sidecar = cohort.create_or_update_cohort_sidecar(
            root / "sidecar.json", snapshot_date=day, brand="acme.example", cohort_report=retention,
        )
    crawl = SAMPLES["crawl-status"]
    telemetry = SAMPLES["passage-telemetry"]
    if expanded:
        crawl = dict(schema=cro.CRAWL_STATUS_SCHEMA_ID, urls=[
            dict(url=SITE + "/a", status_code=200, final_url=None),
            dict(url=SITE + "/b", status_code=301, final_url=SITE + "/c"),
        ])
        telemetry = dict(telemetry, referrer_host="chatgpt.com")
        pages = json.loads((FIXTURES / "cro_corpus_36.json").read_text("utf-8"))["pages"]
        conversion = cro.run_cro_audit_batch(pages)
    else:
        conversion = cro.run_cro_audit_batch(**inputs["cro"], crawl_status=crawl)
    bots = bot_logs.analyze_bot_logs(inputs["bot_logs"])
    curve, widths = ctr.load_ctr_curve(), ctr.load_font_widths()
    for asset in (curve, widths):
        del asset["_loaded_from"]
    reports = {
        "ctr-curve": curve, "serp-font-widths": widths,
        "ctr-audit": ctr.run_ctr_audit(inputs["ctr"]["rows"], pages=inputs["ctr"]["pages"]),
        "crawl-status": crawl, "cro-audit": conversion, "cohort-retention": retention,
        "cohort-history": sidecar, "passage-telemetry": snippet_telemetry.sanitize_telemetry_payload(telemetry),
        "history-ledger": ledger, "history-trend": history.compute_history_trend(ledger),
        "scoreboard": gsc_scoreboard.compute_seo_scoreboard(**inputs["scoreboard"]),
        "semantic-audit": semantic_audit.run_semantic_audit(**inputs["semantic"]),
        "bot-logs": bots, "watch": watch.evaluate_watch_batch(**inputs["watch"]),
        "attribution": attribution.attribute_ai_traffic(**inputs["attribution"], bot_log_report=bots),
        "prioritize": prioritize.prioritize_findings(**inputs["prioritize"]),
        "bing-ai": bing_ai.analyze_bing_ai(**inputs["bing_ai"]),
        "gsc-genai": gsc_genai.analyze_gsc_genai(**inputs["gsc_genai"]),
    }
    reports.update(archives(root, expanded))
    # Break any aliases between rows, projections and repeated item lists.
    return json.loads(json.dumps(reports, allow_nan=False))


def leaves(value, path=()):
    if isinstance(value, (dict, list)):
        for key, child in value.items() if isinstance(value, dict) else enumerate(value):
            yield from leaves(child, (*path, key))
    elif value is not None:
        yield path


def at(doc, path):
    for key in path:
        doc = doc[key]
    return doc


class ContractParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.live = produce(cls.root, "compact")
        cls.parser = argparse.ArgumentParser()
        report_dashboard.configure(cls.parser)

    def rejected(self, label, doc):
        family = FAMILIES[label]
        with self.assertRaises(ContractValidationError):
            validate_artifact(family, doc)
        if family in SUPPORTED_DASHBOARD_FAMILIES:
            src, out = self.root / "invalid.json", self.root / "report.html"
            src.write_text(json.dumps(doc), encoding="utf-8")
            args = self.parser.parse_args(["--input", str(src), "--html-out", str(out)])
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(report_dashboard.run(args), 1)
            self.assertFalse(out.exists())

    def test_optional_query_gap_and_migration_are_additive(self):
        rows = [dict(url=SITE, query=q, clicks=c, page_clicks=100, impressions=1000, position=3)
                for q, c in (("guide", 30), ("setup", 40), ("ExampleBrand", 10))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.json"
            doc = gsc.archive_gsc_page_window(
                path, rows, site=SITE, window_start="2026-04-01", window_end="2026-04-28",
                reference_date="2026-05-03", brand_filter_mode="brand_regex", brand_regex="ExampleBrand",
                transition_kind="url", pre_window_end="2026-03-01")
            self.assertEqual(gsc.load_gsc_page_archive(path), doc)
        validate_artifact("gsc-page-archive.v1", doc)
        window = doc["windows"][0]
        self.assertEqual(window["records"][0]["non_brand_clicks"], 70)
        warning, = window["query_warnings"]
        self.assertEqual(warning["code"], "gsc_anonymized_query_gap")
        self.assertEqual(warning["visible_query_clicks"], 80)
        bad = deepcopy(doc)
        bad["windows"][0]["query_warnings"][0]["visible_query_clicks"] = 69
        with self.assertRaises(ContractValidationError):
            validate_artifact("gsc-page-archive.v1", bad)
        self.assertEqual(window["transition_guard"]["days_apart"], 31)
        self.assertTrue(window["transition_guard"]["active"])
        for key in ("days_apart", "active"):
            bad = deepcopy(doc)
            bad["windows"][0]["transition_guard"][key] = 91
            with self.assertRaises(ValueError):
                gsc.validate_gsc_page_archive(bad)
            with self.assertRaises(ContractValidationError):
                validate_artifact("gsc-page-archive.v1", bad)

    def test_brand_clicks_count_towards_coverage_only(self):
        row = dict(url=SITE, query="docs", clicks=5, page_clicks=100, branded_classification="NON_BRANDED")
        for clicks in (95, None):
            brand = dict(row, query="ExampleBrand", clicks=clicks, branded_classification="BRANDED")
            with self.subTest(clicks=clicks):
                doc = archive(self.root / "brand.json", [(WINDOWS[0], [brand, row])])
                window, = doc["windows"]
                self.assertNotIn("query_warnings", window)
                self.assertEqual(window["records"][0]["non_brand_clicks"], 5)

    def test_archive_conflicting_totals_round_trip(self):
        row = dict(url=SITE + "/a", query="docs", clicks=5, page_clicks=100, branded_classification="NON_BRANDED")
        path = self.root / "variants.json"
        doc = archive(path, [(WINDOWS[0], [row, dict(row, url=SITE + "/a/", page_clicks=90)])])
        self.assertEqual(gsc.load_gsc_page_archive(path), doc)
        validate_artifact("gsc-page-archive.v1", doc)
        warning, = doc["windows"][0]["query_warnings"]
        self.assertEqual(warning["code"], "conflicting_page_clicks_variants")

    def test_preclassified_non_brand_metric_is_not_a_full_query_total(self):
        row = dict(url=SITE, query="guide", non_brand_clicks=5, page_clicks=100)
        for data in (row, dict(row, clicks=100)):
            doc = archive(self.root / "classified.json", [(WINDOWS[0], [data])], "preclassified_verified")
            self.assertNotIn("query_warnings", doc["windows"][0])

    def test_page_warning_only_with_complete_query_evidence(self):
        row = dict(url=SITE, query="guide", clicks=2, page_clicks=40, branded_classification="NON_BRANDED")
        with tempfile.TemporaryDirectory() as tmp:
            for other in (dict(row, clicks=None), dict(row, query=None), dict(row, clicks_complete=False)):
                doc = gsc.archive_gsc_page_window(
                    Path(tmp) / "pages.json", [row, other], site=SITE, window_start="2026-04-01",
                    window_end="2026-04-28", reference_date="2026-05-03",
                    brand_filter_mode="gsc_branded_classification")
                self.assertNotIn("query_warnings", doc["windows"][0])
        with self.assertRaises(ValueError):
            ctr.run_ctr_audit([row], transition_kind="url")

    def test_ctr_gap_per_page_before_filters(self):
        rows = [dict(url=SITE + p, query=q, clicks=c, page_clicks=100, impressions=500, position=pos)
                for p, q, c, pos in (("/a", "one", 10, 1), ("/a", "two", 50, 80),
                                     ("/b", "three", 81, 1))]
        rows.append(dict(rows[0], scope="generativeAi", clicks=80))
        result = ctr.run_ctr_audit(rows)
        warning, = result["query_warnings"]
        self.assertEqual(warning, dict(url=SITE + "/a", code="gsc_anonymized_query_gap",
                                      visible_query_clicks=60, page_clicks=100))
        warning["visible_query_clicks"] = 120
        with self.assertRaises(ContractValidationError):
            validate_artifact("ctr-audit", result)

    def test_conflicting_totals_skip_only_ambiguous_gap(self):
        row = dict(url=SITE + "/a", query="one", clicks=5, impressions=500, position=2, page_clicks=100)
        for variant in (SITE + "/a", SITE + "/a/", SITE + "/a#top", "http://example.com/a"):
            with self.subTest(variant=variant):
                rows = [row, dict(row, url=variant, query="two", page_clicks=90), dict(row, url=SITE + "/b")]
                report = ctr.run_ctr_audit(rows)
                validate_artifact("ctr-audit", report)
                conflict, gap = report["query_warnings"]
                self.assertEqual(conflict["code"], "conflicting_page_clicks_variants")
                self.assertEqual(conflict["url"], row["url"])
                self.assertEqual(conflict["variants"], sorted(
                    [dict(url=r["url"], page_clicks=r["page_clicks"]) for r in rows[:2]],
                    key=lambda v: (v["url"], v["page_clicks"])))
                self.assertEqual(gap["url"], SITE + "/b")
                self.assertEqual(gap["code"], "gsc_anonymized_query_gap")
                self.assertEqual(ctr.run_ctr_audit(rows[::-1])["query_warnings"], report["query_warnings"])
                conflict["variants"].pop()
                with self.assertRaises(ContractValidationError):
                    validate_artifact("ctr-audit", report)

    def test_query_warnings_accepts_original_observation_shape(self):
        conflict, = gsc.query_warnings([(SITE, "one", 1, 10), (SITE, "two", 1, 12)])
        self.assertEqual(conflict["variants"], [{"url": SITE, "page_clicks": n} for n in (10, 12)])

    def test_ctr_missing_query_clicks_are_unknown(self):
        for missing in (None, ""):
            rows = [dict(url=SITE, query="docs", clicks=20, page_clicks=100, impressions=200, position=1),
                    dict(url=SITE, query="help", clicks=missing, impressions=200, position=2)]
            self.assertNotIn("query_warnings", ctr.run_ctr_audit(rows))

    def test_ctr_guard_boundaries_and_opt_in(self):
        rows = [dict(url=SITE, query="docs", clicks=20, impressions=200, position=1)]
        plain = ctr.run_ctr_audit(rows)
        self.assertNotIn("query_warnings", plain)
        self.assertNotIn("transition_guard", plain)
        for start, active in (("2026-03-31", True), ("2026-04-01", False)):
            result = ctr.run_ctr_audit(rows, transition_kind="domain", pre_window_end="2026-01-01",
                                       post_window_start=start)
            self.assertIs(result["transition_guard"]["active"], active)
            self.assertEqual(result["rows"], plain["rows"])
        with self.assertRaises(ValueError):
            ctr.run_ctr_audit(rows, transition_kind="url", pre_window_end="2026-01-02",
                              post_window_start="2026-01-01")

    def test_live_snapshot(self):
        self.assertEqual(len(FAMILIES), 21)
        self.assertEqual(len(set(FAMILIES.values())), 19)
        self.assertEqual(set(FAMILIES.values()), set(SUPPORTED_ARTIFACTS))
        self.assertEqual(self.live.keys(), FAMILIES.keys())
        self.assertEqual(SAMPLES.keys(), FAMILIES.keys())
        for label, doc in self.live.items():
            with self.subTest(label=label):
                validate_artifact(FAMILIES[label], doc)
                expected = deepcopy(SAMPLES[label])
                # Persisted timestamps vary per run. CRO prose changed during promotion.
                for path in leaves(expected):
                    if path[-1] in {"recorded_at_utc", "updated_at_utc", "archived_at_utc"}:
                        at(expected, path[:-1])[path[-1]] = at(doc, path)
                if label == "cro-audit":
                    self.assertTrue(doc["disclaimer"])
                    expected["disclaimer"] = doc["disclaimer"]
                self.assertEqual(doc, expected)

    def sweep(self, reports, count):
        total = 0
        for label, doc in reports.items():
            family = FAMILIES[label]
            validate_artifact(family, doc)
            for path in list(leaves(doc)):
                parent = at(doc, path[:-1])
                key = path[-1]
                original, parent[key] = parent[key], ["wrong"]
                try:
                    with self.assertRaises(ContractValidationError, msg=(label, path)):
                        validate_artifact(family, doc)
                finally:
                    parent[key] = original
                total += 1
        self.assertEqual(total, count)

    def test_scalar_substitutions(self):
        self.sweep(self.live, 2119)
        with tempfile.TemporaryDirectory() as tmp:
            expanded = produce(Path(tmp), "expanded")
        self.assertEqual(set(expanded), set(FAMILIES) - {"gsc-page-archive-partial"})
        self.sweep(expanded, 3614)

    def test_required_deletions(self):
        tested = set()
        for label, path, keys in required_fields(self.live):
            doc = deepcopy(self.live[label])
            parent = at(doc, path)
            for key in keys.split() if keys else list(parent):
                with self.subTest(label=label, path=path, key=key):
                    saved = parent.pop(key)
                    self.rejected(label, doc)
                    parent[key] = saved
                    tested.add((FAMILIES[label], path, key))
        self.assertEqual(len(tested), 381)
        self.assertEqual({f for f, _, _ in tested}, set(SUPPORTED_DASHBOARD_FAMILIES))

    def test_archive_triples(self):
        path = self.root / "candidate.json"
        total = 0
        for label, doc in mutations(self.live["gsc-page-archive-partial"]):
            path.write_text(json.dumps(doc), encoding="utf-8")
            expected = accepts(validate_artifact, "gsc-page-archive", doc)
            self.assertEqual(accepts(gsc.validate_gsc_page_archive, doc), expected, label)
            self.assertEqual(accepts(gsc.load_gsc_page_archive, path), expected, label)
            total += 1
        self.assertEqual(total, 1388)

    def test_mutated_measurements_and_provenance(self):
        # R12-B1, M1, M2, M3 and Fable-M2. Each replacement targets one live field.
        changes = {
            "ctr-audit": {
                "opportunities.0.clicks": 0, "opportunities.0.impressions": 5000,
                "opportunities.0.position": 0.5, "opportunities.0.expected_ctr": 0.9,
                "opportunities.0.estimated_missed_clicks": 1, "rows.0.position": 9999,
                "rows.0.actual_ctr": 0.75, "summary.total_estimated_missed_clicks": 417.09,
                "pagination.returned_rows": 3, "pagination.total_page_snippets": 0,
                "pagination.offset": 99, "ctr_unit": "percent",
            },
            "content-decay": {
                "windows": [], "windows.1.window_days": 12, "windows.1.window_id": "other",
                "windows.1.window_start": "2026-09-01", "windows.0.brand_filter_mode": "brand_regex",
                "windows_comparable": False, "all_items.0.evaluated_windows": [],
                "all_items.0.latest_clicks": 500, "all_items.0.baseline_clicks": 2,
                "all_items.0.mid_clicks": 0, "all_items.0.cumulative_delta_pct": 42,
                "flagged.0.decay_flagged": False, "summary.decay_flagged_count": 0,
            },
            "cohort-retention": {
                "reference_ts_utc": "0001-01-01T00:00:00+01:00",
                "reference_exclusive_utc": "2026-01-01T00:00:00Z",
                "d7_cutoff_utc": "2026-01-10T00:00:00+00:99",
                "overall.d30_eligible_users": 3, "overall.d7_eligible_users": 4,
                "overall.total_revenue_usd": 333, "ai_engines_combined.users": 4,
                "engines.chatgpt.d7_eligible_users": 99, "included_users": 0,
            },
            "cro-audit": {
                "pages.0.has_primary_cta": False, "pages.3.has_primary_cta": True,
                "pages.0.opening_dom_cta.found": False, "pages.3.findings": [],
                "summary.passed_pages": 4, "placement_model": "browser",
                "page_type_rules_version": "1.0.01",
            },
            "watch": {
                "items.0.status": "ok", "items.0.recommendation": "keep_monitoring",
                "items.0.ok": True, "ok": True, "anomaly_count": 0,
            },
            "history-ledger": {"updated_at_utc": "9999-12-31T23:59:59-23:59"},
            "passage-telemetry": {"visible_heading_ids.0": 4},
        }
        tested = 0
        for label, replacements in changes.items():
            for path, value in replacements.items():
                with self.subTest(label=label, path=path):
                    doc = deepcopy(self.live[label])
                    *prefix, key = [int(k) if k.isdigit() else k for k in path.split(".")]
                    parent = at(doc, prefix)
                    self.assertNotEqual(parent[key], value)
                    parent[key] = value
                    self.rejected(label, doc)
                    tested += 1
        self.assertGreaterEqual(tested, 40)

    def test_ctr_ingestion_and_empty_pages(self):
        # R12-H1, M3, N1
        row = EXPECTED["compact"]["ctr"]["rows"][0]
        duplicate = dict(row, url=row["url"] + "?utm_source=test")
        result = ctr.run_ctr_audit([row, duplicate])
        merged, = result["rows"]
        self.assertEqual(merged["clicks"], 2 * row["clicks"])
        self.assertEqual(ctr.DEFAULT_MAX_RESPONSE_BYTES, 2_000_000)
        self.assertIn("2_000_000", ctr.run_ctr_audit.__doc__)
        for offset in (1, 100):
            empty = ctr.run_ctr_audit([row], offset=offset)
            page = empty["pagination"]
            self.assertEqual((page["returned_rows"], page["next_offset"], page["truncated"]), (0, None, False))
            for key, value in (("next_offset", offset + 1), ("truncated", True), ("returned_rows", 1)):
                corrupt = deepcopy(empty)
                corrupt["pagination"][key] = value
                self.rejected("ctr-audit", corrupt)

    def test_timestamp_boundaries(self):
        # R12-H2, H3 / Fable-M1, Fable-M2 / H3b, Fable-N2
        event = EXPECTED["compact"]["cohort"]["events"][0]
        for stamp in ("2026-12-01T00:00:00+00:99", "2026-12-01T00:00:00-00:60",
                      "2026-12-01 00:00:00Z", "0001-01-01T00:00:00+01:00",
                      "9999-12-31T23:59:59-23:59"):
            with self.assertRaises(ValueError):
                cohort.compute_cohort_metrics([event], reference_date=stamp)
            with self.assertRaises(ValueError):
                cohort.compute_cohort_metrics([dict(event, first_touch_ts=stamp)], reference_date="2026-12-15")
            for label in ("gsc-page-archive-complete", "gsc-page-archive-partial"):
                doc = deepcopy(self.live[label])
                for target, key in ((doc, "updated_at_utc"), (doc["windows"][0], "archived_at_utc")):
                    for valid in (None, "2026-12-01T05:30:00+05:30"):
                        target[key] = valid
                        validate_artifact(FAMILIES[label], doc)
                        gsc.validate_gsc_page_archive(doc)
                    target[key] = stamp
                    self.rejected(label, doc)
                    with self.assertRaises(ValueError):
                        content_decay.audit_content_decay(doc, reference_date="2026-12-18")
                    target[key] = None

    def test_document_wide_controls_and_destinations(self):
        # R12-H4 and Fable-N1
        def check(html):
            return cro.run_cro_audit_batch([dict(url=SITE, html=html)])["pages"][0]["has_primary_cta"]

        form = ('<main><form id="dest" action="/signup"></form>'
                '<button type="submit" form="dest">Get Started</button></main>')
        self.assertTrue(check(form))
        for tag in ("header", "nav", "aside"):
            self.assertFalse(check(f'<{tag}><input type="search" form="dest"></{tag}>' + form))
        for path in ("/%6Cogin", "/%256Cogin", "/signup/../login"):
            self.assertFalse(check(f'<main><a href="{path}">Get Started</a></main>'))
