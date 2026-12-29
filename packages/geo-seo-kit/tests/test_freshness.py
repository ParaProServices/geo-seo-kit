import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from test_transport import Reply

from parapro_aeo import common, freshness, profile

EX = Path(__file__).resolve().parents[1] / "examples"


class ValidationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "input.json"

    def test_strict_json_and_size(self):
        for payload in ('{"a":1,"a":2}', '{"a":Infinity}', '{"a":NaN}'):
            with self.assertRaises(ValueError):
                common.decode_json(payload)
        self.file.write_bytes(b"12345")
        with self.assertRaises(ValueError):
            common.read_bytes(self.file, 4)

    def test_bad_profile(self):
        data = common.read_json(EX / "brand_profile.json")
        for patch_data in (
            {"brands": {}},
            {"engines": ["x", "x"]},
            {"unknown": True},
            {"lint_rules": [{"code": "rule", "pattern": ".*"}]},
            {"brands": {"host": {"id": "atlas", "canonical_name": "Atlas"}}},
        ):
            self.file.write_text(json.dumps({**data, **patch_data}), "utf8")
            with self.assertRaises(ValueError):
                profile.load_profile(self.file)

    def test_bad_sources(self):
        source = common.read_json(EX / "sources.json")[0]
        for data in (
            [],
            [123],
            [{"scope": []}],
            [source, source],
            [dict(source, id="../secret")],
            [dict(source, scope="bad")],
            [dict(source, marker="")],
            [dict(source, url="http://atlas.invalid/guide")],
            [dict(source, url="file:///dummy")],
        ):
            self.file.write_text(json.dumps(data), "utf8")
            with self.assertRaises(ValueError):
                freshness.load_sources(self.file)

    def test_publish_rejects_directory_and_symlink(self):
        with self.assertRaises(ValueError):
            common.publish({self.root: "bad"})
        target = self.root / "linked.json"
        with (
            patch.object(Path, "is_symlink", return_value=True),
            self.assertRaises(ValueError),
        ):
            common.publish({target: "bad"})

    def test_utf8_hint_and_md_control_strip_and_is_linked_fallback(self):
        # K7: UTF-16LE file names the file and PowerShell UTF-8 hint
        utf16 = self.root / "utf16.txt"
        utf16.write_bytes("hello".encode("utf-16"))
        with self.assertRaisesRegex(ValueError, "utf16.txt.*UTF-8"):
            common.read_text(utf16)

        # K11: ANSI ESC and C1 control chars stripped in md()
        self.assertEqual(common.md("Title \x1b[31mRed\x1b[0m\x9b2J"), "Title \\[31mRed\\[0m2J")

        # K15: is_linked works cleanly even without Path.is_junction
        class FakePath:
            def is_symlink(self):
                return False

        self.assertFalse(common.is_linked(FakePath()))

    def test_atomic_rollback(self):
        md = self.file.with_suffix(".md")
        common.publish({md: "old", self.file: "old-json"})
        original = os.replace

        def fail_second(src, dst):
            if dst == self.file:
                raise OSError("simulated failure")
            original(src, dst)

        with (
            patch.object(os, "replace", side_effect=fail_second),
            self.assertRaises(OSError),
        ):
            common.publish({md: "new", self.file: "new-json"})
        self.assertEqual(
            {p.read_text("utf8") for p in self.root.iterdir()}, {"old", "old-json"}
        )


class FactEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "rates.txt"
        self.file.write_text("Rate 10%\nOther facts", encoding="utf-8")
        self.source = dict(id="rates", url="https://example.com/rates", title="Rates", scope="text")

    def capture(self, facts, previous=None):
        sources = freshness._validate_sources([{**self.source, "facts": facts}])
        return freshness.capture(sources, previous, self.root)

    def test_excerpt_canonicalization_and_silent_drift(self):
        facts = [dict(id="rate", excerpt=" Rate  10% "),
                 dict(id="term", evidence_hash=freshness.evidence_hash("Other facts"))]
        base = self.capture(facts)
        stored = base["sources"][0]["facts"]
        self.assertEqual(stored[0], dict(id="rate", evidence_hash=freshness.sha(b"Rate 10%")))
        facts[0]["excerpt"] = "Rate\n10%"
        self.assertFalse(self.capture(facts[::-1], base)["diff"])
        facts[0]["excerpt"] = "Rate 20%"
        report = self.capture(facts, base)
        self.assertEqual(report["review_ids"], ["rates"])
        self.assertEqual(report["diff"][0]["evidence_hash_drift"], ["rate"])
        self.assertEqual(report["sources"][0]["sha256"], base["sources"][0]["sha256"])

    def test_missing_evidence_cannot_establish_baseline(self):
        for fact in (dict(excerpt="rate 10%"), dict(evidence_hash=freshness.evidence_hash("Rate 99%"))):
            with self.subTest(fact=fact):
                report = self.capture([dict(id="rate", **fact)])
                self.assertEqual(report["result"], "failed")
                self.assertEqual(report["diff"][0]["excerpt_missing"], ["rate"])

    def test_unchanged_registry_detects_live_evidence_loss(self):
        facts = [dict(id="text", excerpt="10%   Other"), dict(id="line", evidence_hash=freshness.evidence_hash("Rate 10%")),
                 dict(id="stable", excerpt="Other facts")]
        base = self.capture(facts)
        self.assertEqual(base["result"], "baseline")
        self.file.write_text("Rate 99%\nOther facts", encoding="utf-8")
        report = self.capture(facts, base)
        self.assertEqual(report["diff"][0]["evidence_hash_drift"], ["line", "text"])
        self.assertEqual(report["diff"][0]["excerpt_missing"], ["line", "text"])
        self.assertEqual(report["review_ids"], ["rates"])
        repeated = self.capture(facts, report)
        self.assertEqual(repeated["sources"][0]["state"], "unchanged")
        self.assertEqual(repeated["sources"][0]["excerpt_missing"], ["line", "text"])
        self.file.write_text("Rate 10%\nOther facts", encoding="utf-8")
        self.assertEqual(self.capture(facts, repeated)["diff"][0]["evidence_hash_drift"], ["line", "text"])

    def test_invalid_missing_evidence_ledger(self):
        facts = [dict(id="rate", excerpt="Rate 10%")]
        base = self.capture(facts)
        base["sources"][0]["excerpt_missing"] = ["rate"]
        with self.assertRaisesRegex(ValueError, "missing evidence"):
            self.capture(facts, base)

    def test_truncated_snapshot_cannot_verify_partial_line(self):
        with patch.object(freshness, "MAX_SNAPSHOT_LINE_CHARS", 4):
            report = self.capture([dict(id="rate", evidence_hash=freshness.evidence_hash("Rate"))])
        self.assertEqual(report["result"], "failed")
        self.assertIn("Incomplete", report["sources"][0]["error"])

    def test_live_fact_marker_and_invalid_ledger(self):
        facts = [dict(id="rate", marker="Rate")]
        base = self.capture(facts)
        self.file.write_text("Rate 25%\nOther facts", encoding="utf-8")
        self.assertEqual(self.capture(facts, base)["diff"][0]["evidence_hash_drift"], ["rate"])
        base["sources"][0]["facts"][0]["evidence_hash"] = "bad"
        with self.assertRaisesRegex(ValueError, "evidence_hash"):
            self.capture(facts, base)

    def test_reject_ambiguous_evidence(self):
        for facts in ([dict(id="a", evidence_hash="bad")], [dict(id="a", excerpt="x")] * 2,
                      [dict(id="a", excerpt="x", marker="x")]):
            with self.subTest(facts=facts), self.assertRaisesRegex(ValueError, "Invalid fact|evidence_hash|Duplicate fact"):
                self.capture(facts)


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.sources = freshness.load_sources(EX / "sources.json")
        self.source = self.sources[0]
        self.body = b"<main>Atlas field notes</main>"

    def test_text_links_markers(self):
        old = freshness.digest(self.source, self.body)
        self.assertEqual(
            old,
            freshness.digest(
                self.source, b"<main>Atlas  field notes<script>new</script></main>"
            ),
        )
        self.assertNotEqual(
            old,
            freshness.digest(
                self.source, b'<main>Atlas field notes<a href="/notes"></a></main>'
            ),
        )
        for data in (b"<main>wrong</main>", b"<main>Atlas field notes"):
            with self.assertRaises(ValueError):
                freshness.digest(self.source, data)

    def test_direct_only_and_invalid_response(self):
        for response in (
            Reply(status=302),
            Reply(self.body, Content_Type="text/plain"),
            Reply(self.body, Content_Type="text/html", Content_Length="1"),
        ):
            with patch.object(freshness, "get", return_value=response) as get:
                self.assertEqual(
                    freshness.capture(self.sources, None)["result"], "failed"
                )
                get.assert_called_once()

    def test_change_states(self):
        def capture(previous=None, body=None, etag="a"):
            with patch.object(
                freshness,
                "get",
                return_value=Reply(
                    body or self.body, Content_Type="text/html", ETag=etag
                ),
            ):
                return freshness.capture(self.sources, previous)

        base = capture()
        self.assertEqual(capture(base)["diff"], [])
        etag_diff = capture(base, etag="b")["diff"][0]
        self.assertEqual(etag_diff["state"], "headers_only")
        self.assertEqual(etag_diff["change_reasons"], ["etag_changed"])
        changed = capture(base, b"<main>Atlas field notes updated</main>")
        self.assertEqual(changed["review_ids"], ["guide"])
        self.assertEqual(changed["diff"][0]["change_reasons"], ["hash_changed"])
        self.assertIsNotNone(changed["sources"][0]["last_change_detected_at_utc"])
        self.source["marker"] = "Atlas"
        self.assertEqual(capture(base)["diff"][0]["state"], "reconfigured")
        self.source["id"] = "new"
        added_removed = capture(base)["diff"]
        self.assertEqual([d["state"] for d in added_removed], ["added", "removed"])
        self.assertEqual([d["change_reasons"] for d in added_removed], [["new_source"], ["removed"]])
        with patch.object(freshness, "get", return_value=Reply(status=503)):
            err_diff = freshness.capture(self.sources, base)["diff"][0]
            self.assertEqual(err_diff["state"], "error")
            self.assertEqual(err_diff["change_reasons"], ["status_changed"])
        with patch.object(
            freshness,
            "get",
            return_value=Reply(self.body, Content_Type="text/html", ETag="v1", Last_Modified="Mon"),
        ):
            rich_base = freshness.capture(self.sources, None)
        with patch.object(freshness, "get", return_value=Reply(status=503)):
            rich_err = freshness.capture(self.sources, rich_base)["diff"][0]
            self.assertEqual(rich_err["state"], "error")
            self.assertEqual(rich_err["change_reasons"], ["status_changed"])
        with patch.object(freshness, "get", side_effect=OSError("connection refused")):
            net_err = freshness.capture(self.sources, rich_base)["diff"][0]
            self.assertEqual(net_err["state"], "error")
            self.assertEqual(net_err["change_reasons"], ["fetch_failed"])
        base["sources"][0]["sha256"] = "invalid"
        with self.assertRaises(ValueError):
            capture(base)

    def test_pdf_and_isolated_archive_selection(self):
        pdf = {"scope": "pdf"}
        self.assertEqual(len(freshness.digest(pdf, b"%PDF-1.4\n%%EOF")), 64)
        with self.assertRaises(ValueError):
            freshness.digest(pdf, b"%PDF-1.4")
        spec = {
            "scope": "zip_csv",
            "member": "data.csv",
            "headers": ["name,"],
            "row_pattern": r"atlas/a,\d+",
        }

        def archive(data):
            out = io.BytesIO()
            with ZipFile(out, "w") as z:
                z.writestr("data.csv", data)
            return out.getvalue()

        data = b"name,count\natlas/a,3\nother,4\na/ note"
        self.assertEqual(
            freshness.digest(spec, archive(data)),
            freshness.digest(spec, archive(data.replace(b"other,4", b"other,5"))),
        )
        for bad in (
            data.split(b"a/ note")[0],
            data + b"\natlas/a,4",
            data.split(b"\n", 1)[1],
        ):
            with self.assertRaises(ValueError):
                freshness.digest(spec, archive(bad))

        # UTF-8 BOM in zip_csv and main HTML should hash identically to non-BOM
        self.assertEqual(
            freshness.digest(spec, archive(b"\xef\xbb\xbf" + data.replace(b"\n", b"\r\n"))),
            freshness.digest(spec, archive(data)),
        )
        self.assertEqual(
            freshness.digest(self.source, b"\xef\xbb\xbf" + self.body),
            freshness.digest(self.source, self.body),
        )
        # MainContent ignores <template><main> and leading-whitespace javascript: links
        self.assertEqual(
            freshness.digest(
                self.source,
                b'<template><main>ignored</main></template><main>Atlas field notes<a href=" javascript:void(0)">x</a></main>',
            ),
            freshness.digest(self.source, b"<main>Atlas field notes<span>x</span></main>"),
        )
        with self.assertRaises(ValueError):
            freshness.digest(
                self.source, b"<main>Atlas field notes</main><main>unclosed"
            )

        # Malformed previous ledger shapes fail with ValueError
        for bad_prev in ([], {"version": 1, "result": "baseline", "sources": "not-list"}, {"version": 1, "result": "baseline", "sources": [123]}):
            with self.assertRaises(ValueError):
                freshness.capture(self.sources, bad_prev)

        # K8: offline/online ledger mode mismatch and version mismatch name the ledger
        valid_offline_row = {
            **self.source,
            "offline": True,
            "http_status": None,
            "etag": None,
            "last_modified": None,
            "content_type": "text/html",
            "last_change_detected_at_utc": None,
            "sha256": "a" * 64,
        }
        offline_base = {
            "version": freshness.VERSION,
            "captured_at_utc": "2026-01-01T00:00:00Z",
            "result": "baseline",
            "sources": [valid_offline_row],
        }
        with self.assertRaisesRegex(ValueError, "my_ledger.json.*offline"):
            freshness.capture(self.sources, offline_base, None, ledger_path=Path("my_ledger.json"))
        bad_ver = {**offline_base, "version": 99}
        with self.assertRaisesRegex(ValueError, "my_ledger.json.*version 99"):
            freshness.capture(self.sources, bad_ver, None, ledger_path=Path("my_ledger.json"))

        # K31-06: incomplete prior ledger fails with labeled ValueError BEFORE any fetch
        missing_captured = {k: v for k, v in offline_base.items() if k != "captured_at_utc"}
        with (
            patch.object(freshness, "fetch") as no_fetch,
            self.assertRaisesRegex(ValueError, "captured_at_utc.*my_ledger.json"),
        ):
            freshness.capture(self.sources, missing_captured, Path("."), ledger_path=Path("my_ledger.json"))
        no_fetch.assert_not_called()

        for missing_field in ("last_change_detected_at_utc", "etag", "last_modified", "content_type"):
            bad_row = {k: v for k, v in valid_offline_row.items() if k != missing_field}
            bad_prev = {**offline_base, "sources": [bad_row]}
            with (
                self.subTest(missing_field=missing_field),
                patch.object(freshness, "fetch") as no_fetch,
                self.assertRaisesRegex(ValueError, f"{missing_field}.*my_ledger.json"),
            ):
                freshness.capture(self.sources, bad_prev, Path("."), ledger_path=Path("my_ledger.json"))
            no_fetch.assert_not_called()

        # K31-01: freshness.fetch enforces shared wall-clock deadline on dribbled body
        clock = [500.0]

        class SlowFreshnessReply(Reply):
            def read(self, n=-1):
                clock[0] += 20.0
                return b"<main>Atlas field notes"

        with (
            patch.object(freshness.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(
                freshness,
                "get",
                return_value=SlowFreshnessReply(Content_Type="text/html"),
            ),
        ):
            slow_row = freshness.fetch(self.source)
        self.assertIn("deadline", slow_row.get("error", ""))

        # K16: tolerate application/x-zip-compressed and application/octet-stream for zip_csv/pdf
        zip_bytes = archive(data)
        zip_src = {**spec, "id": "z", "title": "Z", "url": "https://atlas.invalid/z.zip"}
        with patch.object(
            freshness,
            "get",
            return_value=Reply(zip_bytes, Content_Type="application/x-zip-compressed"),
        ):
            row = freshness.fetch(zip_src)
        self.assertNotIn("error", row)
        self.assertEqual(len(row["sha256"]), 64)
        pdf_src = {"id": "p", "title": "P", "url": "https://atlas.invalid/p.pdf", "scope": "pdf"}
        with patch.object(
            freshness,
            "get",
            return_value=Reply(b"%PDF-1.4\n%%EOF", Content_Type="application/octet-stream"),
        ):
            pdf_row = freshness.fetch(pdf_src)
        self.assertNotIn("error", pdf_row)
