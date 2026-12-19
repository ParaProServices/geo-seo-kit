"""Compatibility of query archives and strict page-window validation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from parapro_aeo import common, gsc
from parapro_aeo.contract_validator import validate_artifact


SITE = "https://example.com"
DELETE = object()
CANDIDATES = (
    None,
    "",
    "  ",
    "a",
    "page",
    "query",
    True,
    False,
    0,
    1,
    -1,
    28,
    29,
    1.5,
    [],
    {},
    "2026-12-01",
    "2026-02-30",
    "2026-11-01T00:00:00Z",
    "2026-12-01T12:00:00Z",
    "2026-02-30T00:00:00Z",
    "2026-12-01T12:00:00",
    "2026-12-01T12:00:00+00:00",
    "2026-12-01T12:00:00-05:30",
    "2026-12-09T05:30:00+05:30",
    "0001-01-01T00:00:00Z",
    "9999-12-31T23:59:59Z",
    "2026-12-01 00:00:00Z",
    "2026-06-10 00:00:00Z",
    "0001-01-01T00:00:00+01:00",
    "0001-01-01T00:00:00+23:59",
    "9999-12-31T23:59:59-23:59",
    "2026-12-01T12:00:00+00:99",
    "2026-12-01T12:00:00-00:60",
    "2026-12-01T12:00:00+25:00",
    "2026-12-01T25:00:00Z",
    "2024-02-29T23:59:59Z",
    "2025-02-29T00:00:00Z",
    "https://example.com",
    "https://other.example.com",
    "sc-domain:example.com",
    "brand_regex",
    "gsc_branded_classification",
    "preclassified_verified",
    "[unclosed",
)


def sample():
    fixtures = Path(__file__).parent / "fixtures" / "v060_contract_samples.json"
    return next(
        s["payload"]
        for s in common.read_json(fixtures)["samples"]
        if s["label"] == "gsc-page-archive-partial"
    )


def mutations(base):
    yield "baseline", base
    # Each replacement and deletion targets the document, window, or one of
    # two records with opposite completeness states.
    for path in ((), ("windows", 0), ("windows", 0, "records", 0), ("windows", 1, "records", 1)):

        def target(doc):
            for part in path:
                doc = doc[part]
            return doc

        for key in target(base):
            for value in (*CANDIDATES, DELETE):
                doc = deepcopy(base)
                if value is DELETE:
                    del target(doc)[key]
                else:
                    target(doc)[key] = value
                yield (path, key, value), doc
    for case in ("timestamps", "regex", "classified", "duplicate", "document", "window", "record"):
        doc = deepcopy(base)
        window = doc["windows"][0]
        records = window["records"]
        if case == "timestamps":
            doc["updated_at_utc"] = ""
            window["archived_at_utc"] = "2026-02-30"
        elif case == "regex":
            window.update(brand_filter_mode="brand_regex", brand_regex="Example")
        elif case == "classified":
            window.update(brand_filter_mode="preclassified_verified", classifier_id="v1")
        elif case == "duplicate":
            records.append(dict(records[0], url=records[0]["url"] + "/"))
        else:
            {"document": doc, "window": window, "record": records[0]}[case]["extra"] = 1
        yield case, doc


def accepts(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return False
    return True


class GscPageArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "archive.json"

    @patch.object(gsc, "_utc_now", side_effect=AssertionError("unexpected timestamp repair"), create=True)
    def test_differential_archive_gate(self, _clock):
        accepted = total = 0
        for label, doc in mutations(sample()):
            self.path.write_bytes(json.dumps(doc).encode())
            expected = accepts(validate_artifact, "gsc-page-archive", doc)
            actual = (
                accepts(gsc.validate_gsc_page_archive, doc),
                accepts(gsc.load_gsc_page_archive, self.path),
            )
            self.assertEqual(actual, (expected, expected), label)
            accepted += expected
            total += 1
        self.assertEqual(total, 1388)
        self.assertGreater(accepted, 0)
        self.assertLess(accepted, total)

    def test_non_brand_clicks_cannot_exceed_total(self):
        for clicks, non_brand, expected in ((0, 1, False), (7, 8, False), (7, 7, True), (7, 0, True)):
            with self.subTest(clicks=clicks, non_brand=non_brand):
                doc = sample()
                doc["windows"][0]["records"][0].update(clicks=clicks, non_brand_clicks=non_brand)
                self.path.write_bytes(json.dumps(doc).encode())
                results = (accepts(validate_artifact, "gsc-page-archive", doc),
                           accepts(gsc.validate_gsc_page_archive, doc),
                           accepts(gsc.load_gsc_page_archive, self.path))
                self.assertEqual(results, (expected,) * 3)

    def test_nullable_and_strict_timestamp_boundaries(self):
        for key in ("updated_at_utc", "archived_at_utc"):
            for value in (
                None,
                DELETE,
                "0001-01-01T00:00:00Z",
                "9999-12-31T23:59:59Z",
                "2026-12-09T05:30:00+05:30",
                "2026-12-01 00:00:00Z",
                "0001-01-01T00:00:00+01:00",
                "9999-12-31T23:59:59-23:59",
                "2026-12-01T12:00:00+00:99",
                "2026-12-01T12:00:00-00:60",
                "",
            ):
                doc = sample()
                target = doc if key == "updated_at_utc" else doc["windows"][0]
                if value is DELETE:
                    del target[key]
                else:
                    target[key] = value
                self.path.write_bytes(json.dumps(doc).encode())
                with self.subTest(key=key, value=value):
                    if value in (
                        None,
                        DELETE,
                        "0001-01-01T00:00:00Z",
                        "9999-12-31T23:59:59Z",
                        "2026-12-09T05:30:00+05:30",
                    ):
                        result = gsc.load_gsc_page_archive(self.path)
                        stored = result if key == "updated_at_utc" else result["windows"][0]
                        self.assertEqual(stored.get(key), target.get(key))
                    else:
                        with self.assertRaises(ValueError):
                            gsc.load_gsc_page_archive(self.path)

    def test_query_mode_byte_identity_and_preservation_on_failure(self):
        rows = [
            {"query": " Caf\u00e9 ", "clicks": 1},
            {"query": "CAF\u00c9", "clicks": 2, "impressions": 8, "position": "1.5"},
        ]
        summary = gsc.archive_gsc_snapshot(self.path, rows, site=SITE, snapshot_date="2026-01-01")
        expected = {
            "site": SITE,
            "snapshots": ["2026-01-01"],
            "total_records": 1,
            "records": [
                {
                    "snapshot_date": "2026-01-01",
                    "site": SITE,
                    "query": "CAF\u00c9",
                    "clicks": 2,
                    "impressions": 8,
                    "ctr": "25%",
                    "position": 1.5,
                }
            ],
        }
        original = (json.dumps(expected, ensure_ascii=False, indent=2) + "\n").encode()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual((summary["added"], summary["updated"]), (1, 1))
        self.assertTrue(self.path.with_suffix(".json.lock").exists())
        with self.assertRaises(ValueError):
            gsc.archive_gsc_snapshot(
                self.path, rows, site=SITE, snapshot_date="2026-01-02", max_bytes=len(original)
            )
        self.assertEqual(self.path.read_bytes(), original)

    def test_page_cli_requires_options_and_preserves_partial_totals(self):
        parser = argparse.ArgumentParser()
        gsc.configure(parser)
        source = self.path.with_suffix(".csv")
        source.write_text(
            "page,non_brand_clicks,impressions\nhttps://example.com/a,7,9\nhttps://example.com/a/,2,\n",
            encoding="utf-8",
        )
        base = [
            "archive",
            str(source),
            "--archive",
            str(self.path),
            "--site",
            SITE,
            "--granularity",
            "page",
            "--classifier-id",
            "v1",
        ]
        opts = [
            "--window-start",
            "2026-01-01",
            "--window-end",
            "2026-01-28",
            "--reference-date",
            "2026-01-31",
            "--brand-filter-mode",
            "preclassified_verified",
        ]
        with patch.object(gsc, "load_gsc_rows", side_effect=AssertionError("query parser used")):
            for i in range(0, len(opts), 2):
                with (
                    self.subTest(flag=opts[i]),
                    redirect_stderr(StringIO()) as err,
                    self.assertRaises(SystemExit) as caught,
                ):
                    gsc.run(parser.parse_args(base + opts[:i] + opts[i + 2 :]))
                self.assertEqual(caught.exception.code, 2)
                self.assertIn(opts[i], err.getvalue())
            with redirect_stdout(StringIO()):
                self.assertEqual(gsc.run(parser.parse_args(base + opts)), 0)
        (record,) = gsc.load_gsc_page_archive(self.path)["windows"][0]["records"]
        self.assertIsNone(record["non_brand_clicks"])
        self.assertEqual(record["observed_clicks_partial"], 9)
        self.assertFalse(record["clicks_complete"])

    def test_page_writer_lag_provenance_and_concurrency(self):
        def write_day(day):
            stamp = f"2026-01-{day:02d}"
            return gsc.archive_gsc_page_window(
                self.path,
                [
                    {"page": SITE, "query": "EXAMPLE", "clicks": 80},
                    {"page": SITE, "query": "guide", "clicks": 4},
                ],
                site=SITE,
                window_start=stamp,
                window_end=stamp,
                reference_date="2026-01-31",
                brand_filter_mode="brand_regex",
                brand_regex="example",
            )

        with self.assertRaises(ValueError):
            write_day(29)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write_day, range(1, 9)))
        windows = write_day(1)["windows"]
        self.assertEqual(len(windows), 8)
        self.assertTrue(all(w["records"][0]["clicks"] == 4 for w in windows))

    def test_out_of_band_query_write_prevents_replace(self):
        stamp = "2026-01-01"
        gsc.archive_gsc_snapshot(self.path, [], site=SITE, snapshot_date=stamp)
        other = b'{"site":"https://example.com","snapshots":[],"records":[]}'

        def interleaved_rows():
            # Iteration happens inside the merge, after the writer has read its snapshot.
            self.path.write_bytes(other)
            yield {"query": "guide", "clicks": 1}

        with self.assertRaises(common.ConcurrentModificationError):
            gsc.archive_gsc_snapshot(self.path, interleaved_rows(), site=SITE, snapshot_date=stamp)
        self.assertEqual(self.path.read_bytes(), other)

    def test_explicit_partial_input_stays_partial_after_page_upsert(self):
        doc = gsc.archive_gsc_page_window(
            self.path,
            [{"url": SITE, "non_brand_clicks": 12, "clicks_complete": False}],
            site=SITE,
            window_start="2026-01-01",
            window_end="2026-01-28",
            brand_filter_mode="preclassified_verified",
            classifier_id="v1",
            reference_date="2026-01-31",
        )
        (record,) = doc["windows"][0]["records"]
        self.assertFalse(record["clicks_complete"])
        self.assertIsNone(record["non_brand_clicks"])
        self.assertEqual(record["observed_clicks_partial"], 12)
        validate_artifact("gsc-page-archive", doc)

    def test_kernel_lock_released_after_writer_crash(self):
        code = """
import os, sys
from parapro_aeo.common import locked_atomic_json_update
locked_atomic_json_update(sys.argv[1], lambda doc: os._exit(17))
"""
        proc = subprocess.run([sys.executable, "-c", code, str(self.path)], timeout=15)
        self.assertEqual(proc.returncode, 17)
        gsc.archive_gsc_snapshot(self.path, [], site=SITE, snapshot_date="2026-01-01")
        self.assertEqual(common.read_json(self.path)["records"], [])
