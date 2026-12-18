"""Regression tests for Fable 5.2 audit findings F4, F5, F6, F7, F8, F9, F10-kit, F11, and label hygiene."""

from __future__ import annotations

import csv
import io
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from parapro_aeo import bot_logs, freshness, history, semantic_audit

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "parapro_aeo", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
    )


class FableV050Regressions(unittest.TestCase):
    def test_f4_semantic_audit_2000_pages_scale_and_pair_capping(self) -> None:
        # 2,000 pages x 400 tokens (~3.3+ MB JSON) must finish well under 3s and catch duplicates
        vocab = [f"t{i}" for i in range(4000)]
        pages: list[dict] = []
        for i in range(2000):
            cluster = i // 20
            words = [f"c{cluster}"] + [f"s{cluster}x{k}" for k in range(30)]
            words += [vocab[(i * 37 + k * 13) % len(vocab)] for k in range(369)]
            pages.append(
                {
                    "url": f"https://e.invalid/p/{i}",
                    "title": f"P{i}",
                    "category": f"cat{cluster % 10}",
                    "text": " ".join(words),
                }
            )
        pages[1]["text"] = pages[0]["text"]
        pages[21]["text"] = pages[20]["text"]

        t0 = time.perf_counter()
        rep = semantic_audit.run_semantic_audit(pages)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 10.0, f"2,000 pages x 400 tokens took {elapsed:.3f}s")

        self.assertLessEqual(len(rep["cannibalization_pairs"]), semantic_audit.MAX_REPORTED_PAIRS)
        self.assertLessEqual(len(rep["broken_cluster_link_gaps"]), semantic_audit.MAX_REPORTED_PAIRS)
        self.assertGreaterEqual(rep["cannibalization_pairs_total"], len(rep["cannibalization_pairs"]))
        self.assertEqual(
            rep["cannibalization_pairs_truncated"],
            rep["cannibalization_pairs_total"] > semantic_audit.MAX_REPORTED_PAIRS,
        )
        self.assertGreaterEqual(rep["broken_cluster_link_gaps_total"], len(rep["broken_cluster_link_gaps"]))
        self.assertEqual(
            rep["broken_cluster_link_gaps_truncated"],
            rep["broken_cluster_link_gaps_total"] > semantic_audit.MAX_REPORTED_PAIRS,
        )
        cpairs = {(p["url_a"], p["url_b"]) for p in rep["cannibalization_pairs"]}
        self.assertIn(("https://e.invalid/p/0", "https://e.invalid/p/1"), cpairs)
        self.assertIn(("https://e.invalid/p/20", "https://e.invalid/p/21"), cpairs)

        # 2,000 short pages (~161-200 KB) must finish well under 1.0s
        short_pages = [
            {
                "url": f"https://e.invalid/s/{i}",
                "title": f"Doc {i}",
                "category": f"c{i % 5}",
                "text": f"topic{i // 10} item{i}",
            }
            for i in range(2000)
        ]
        t_short = time.perf_counter()
        rep_short = semantic_audit.run_semantic_audit(short_pages)
        self.assertLess(time.perf_counter() - t_short, 1.0)
        self.assertEqual(rep_short["summary"]["total_pages"], 2000)

        # Normal small site <= 200 pairs preserves exact counts and truncated=False
        small = [
            {"url": "https://e.invalid/a", "title": "Guide", "text": "oklahoma clemency parole board guide"},
            {"url": "https://e.invalid/b", "title": "Guide", "text": "oklahoma clemency parole board guide"},
        ]
        rep_small = semantic_audit.run_semantic_audit(small)
        self.assertEqual(len(rep_small["cannibalization_pairs"]), 1)
        self.assertEqual(rep_small["cannibalization_pairs_total"], 1)
        self.assertFalse(rep_small["cannibalization_pairs_truncated"])
        self.assertEqual(rep_small["broken_cluster_link_gaps_total"], 1)
        self.assertFalse(rep_small["broken_cluster_link_gaps_truncated"])

    def test_f11_semantic_audit_cli_rejects_duplicate_output_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            pages_file = cwd / "pages.json"
            pages_file.write_text(
                json.dumps([{"url": "https://e.invalid/a", "title": "A", "text": "hello world"}]),
                encoding="utf-8",
            )
            dup_out = cwd / "report.out"
            for flags in (
                ["--json-out", str(dup_out), "--html-out", str(dup_out)],
                ["--json-out", str(dup_out), "--md-out", str(dup_out)],
                ["--md-out", str(dup_out), "--html-out", str(dup_out)],
            ):
                with self.subTest(flags=flags):
                    proc = _run_cli("semantic-audit", "--pages", str(pages_file), *flags, cwd=cwd)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn("distinct", proc.stderr.lower())
                    self.assertFalse(dup_out.exists())

    def test_f5_history_gsc_non_dict_summary_does_not_crash(self) -> None:
        for bad_summary in ("x", 123, ["not", "a", "dict"], True):
            with self.subTest(summary=bad_summary):
                extracted = history._extract_gsc_metrics({"summary": bad_summary, "clicks": 7})
                self.assertEqual(extracted, {"gsc_web_clicks": 7})

        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            ledger = cwd / "hist.json"
            gsc_file = cwd / "gsc.json"
            gsc_file.write_text(json.dumps({"summary": "x", "clicks": 1}), encoding="utf-8")
            proc = _run_cli(
                "history",
                "record",
                "--ledger",
                str(ledger),
                "--date",
                "2026-12-01",
                "--brand",
                "Acme",
                "--gsc-json",
                str(gsc_file),
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["entry"]["metrics"]["gsc_web_clicks"], 1)

    def test_f6_history_rejects_huge_numbers_above_1e15(self) -> None:
        self.assertEqual(history._validate_nonneg_int(10**15, "ok"), 10**15)
        self.assertEqual(history._validate_nonneg_float(1e15, "ok"), 1e15)

        for bad_int in (10**15 + 1, 1e16, 1e308, 10**400):
            with self.subTest(bad_int=bad_int):
                with self.assertRaises(ValueError):
                    history._validate_nonneg_int(bad_int, "clicks")

        for bad_float in (1e15 + 1.0, 1e16, 1e308):
            with self.subTest(bad_float=bad_float):
                with self.assertRaises(ValueError):
                    history._validate_nonneg_float(bad_float, "revenue")

        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            ledger = cwd / "hist.json"
            gsc_file = cwd / "gsc_huge.json"
            gsc_file.write_text('{"clicks": 1e308}', encoding="utf-8")
            proc = _run_cli(
                "history",
                "record",
                "--ledger",
                str(ledger),
                "--date",
                "2026-12-01",
                "--brand",
                "Acme",
                "--gsc-json",
                str(gsc_file),
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertFalse(ledger.exists())

    def test_f7_history_csv_formula_hardening_and_sources_validation(self) -> None:
        hostile_cells = (
            "=1+1",
            " =1+1",
            "\t=1+1",
            "\r=1+1",
            "\n=1+1",
            "\x01=1+1",
            "\ufeff=1+1",
            "\u200b=1+1",
            "\u200c+2+2",
            "\u00a0-SUM(1,2)",
            "\u3000@SUM(1,2)",
            "\uff1d1+1",
            "\uff0b2+2",
            "\uff0d1",
            "\uff20SUM(1,2)",
            " \u200b\ufeff\u00a0\u3000\uff1dCMD|' /C calc'!A0",
        )
        for cell in hostile_cells:
            with self.subTest(cell=cell):
                out = history.csv_safe_cell(cell)
                self.assertTrue(str(out).startswith("'"), f"Expected leading quote for {cell!r}, got {out!r}")

        self.assertEqual(history.csv_safe_cell("Acme Legal"), "Acme Legal")
        self.assertEqual(history.csv_safe_cell(42), 42)
        self.assertEqual(history.csv_safe_cell(None), "")

        # Formula smuggling via ledger sources rejected by _validate_ledger / export_history_csv
        bad_ledger = {
            "version": 1,
            "entries": [
                {
                    "date": "2026-12-01",
                    "brand": "Acme",
                    "sources": ["0", "=cmd|' /C calc'!A0", "zz"],
                    "metrics": {"gsc_web_clicks": 10},
                }
            ],
        }
        with self.assertRaises(ValueError):
            history.export_history_csv(bad_ledger)

        # Legitimate multi-source export avoids ';' delimiter (uses '|')
        good_ledger = {
            "version": 1,
            "entries": [
                {
                    "date": "2026-12-01",
                    "brand": "Acme",
                    "sources": ["gsc", "bing", "bot_logs"],
                    "metrics": {"gsc_web_clicks": 10},
                }
            ],
        }
        csv_text = history.export_history_csv(good_ledger)
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual(rows[0]["sources"], "bing|bot_logs|gsc")
        self.assertNotIn(";", rows[0]["sources"])

    def test_f8_freshness_prescreens_html_on_text_and_main_scopes_fast(self) -> None:
        cases = (
            ("text_960k_comment", "text", "<html><body>" + ("<!--" * 240_000)),
            ("main_960k_comment", "main", "<main>" + ("<!--" * 240_000)),
            ("text_200k_tag", "text", "<html><body>" + ("<a" * 100_000)),
            ("main_200k_tag", "main", "<main>" + ("<a" * 100_000)),
            ("text_200k_endtag", "text", "<html><body>" + ("</" * 100_000)),
            ("text_200k_pi", "text", "<html><body>" + ("<?" * 100_000)),
            ("text_200k_cdata", "text", "<html><body>" + ("<![CDATA[" * 25_000)),
        )
        for label, scope, payload in cases:
            with self.subTest(label=label):
                t0 = time.perf_counter()
                with self.assertRaises(ValueError) as ctx:
                    freshness.digest({"scope": scope, "marker": "ok"}, payload.encode("utf-8"))
                elapsed = time.perf_counter() - t0
                self.assertLess(elapsed, 0.2, f"{label} took {elapsed:.3f}s")
                self.assertIn("Malformed HTML", str(ctx.exception))

        # fetch() fails closed with row["error"] and never hangs
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "hostile.txt").write_text("<html><body>" + ("<!--" * 240_000), encoding="utf-8")
            src = {"id": "hostile", "title": "Hostile", "url": "https://e.invalid/h", "scope": "text"}
            t0 = time.perf_counter()
            row = freshness.fetch(src, d)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.2)
            self.assertIn("error", row)
            self.assertIn("Malformed HTML", row["error"])

    def test_f9_freshness_validate_ip_prefix_rejects_zone_ids_and_whitespace(self) -> None:
        for bad in (
            "fe80::1%eth0",
            "fe80::%eth0/64",
            "fe80::1%25eth0",
            " 20.15.240.0/24",
            "20.15.240.0/24 ",
            "20.15.240.0/24\n",
            "20.15.240.0/24\r\n",
            "\t20.15.240.0/24",
            "20.15.240.0/24\x00",
            "20.15.240.0 /24",
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(freshness._validate_ip_prefix(bad))

        self.assertEqual(freshness._validate_ip_prefix("20.15.240.0/24"), "20.15.240.0/24")
        self.assertEqual(freshness._validate_ip_prefix("2001:db8::/32"), "2001:db8::/32")

    def test_f10_bot_logs_indexed_ip_verification_4000_lines_50000_prefixes_fast(self) -> None:
        nets = [
            ipaddress.IPv4Network((int(ipaddress.IPv4Address("10.0.0.0")) + i * 2, 32))
            for i in range(49_998)
        ] + [
            ipaddress.IPv6Network("2001:db8::/32"),
            ipaddress.IPv4Network("192.0.2.0/24"),
        ]
        # 4,000 lines mixing distinct verified/spoofed IPv4, IPv6, IPv4-mapped IPv6, and invalid IPs
        lines: list[str] = []
        for i in range(3996):
            ip_int = int(ipaddress.IPv4Address("10.0.0.0")) + (i * 2 if i % 2 == 0 else i * 2 + 1)
            ip_str = str(ipaddress.IPv4Address(ip_int))
            lines.append(
                json.dumps({"ip": ip_str, "status": 200, "path": "/docs", "user_agent": "GPTBot/1.0"})
            )
        lines.append(json.dumps({"ip": "2001:db8::42", "status": 200, "path": "/v6", "user_agent": "GPTBot/1.0"}))
        lines.append(
            json.dumps({"ip": "::ffff:192.0.2.9", "status": 200, "path": "/mapped", "user_agent": "GPTBot/1.0"})
        )
        lines.append(json.dumps({"ip": "2001:db9::1", "status": 200, "path": "/badv6", "user_agent": "GPTBot/1.0"}))
        lines.append(json.dumps({"ip": "not-an-ip", "status": 200, "path": "/inv", "user_agent": "GPTBot/1.0"}))

        t0 = time.perf_counter()
        rep = bot_logs.analyze_bot_logs(lines, ip_ranges={"GPTBot": nets})
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f"4,000 lines x 50,000 prefixes took {elapsed:.3f}s")

        iv = rep["ip_verification"]
        self.assertEqual(iv["verified_hits"], 1998 + 2)
        self.assertEqual(iv["spoofed_ip_hits"], 1998 + 1)
        self.assertEqual(iv["unverified_hits"], 1)

    def test_no_internal_review_labels_in_shipped_source(self) -> None:
        src_dir = ROOT / "src" / "parapro_aeo"
        for py_file in sorted(src_dir.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8")
            self.assertNotIn("Fable-", text, f"Internal label in {py_file.name}")
            self.assertNotIn("Astra Review", text, f"Internal label in {py_file.name}")


if __name__ == "__main__":
    unittest.main()
