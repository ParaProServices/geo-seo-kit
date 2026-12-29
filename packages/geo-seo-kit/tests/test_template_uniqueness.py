"""Offline, synthetic page batches for the template-uniqueness command."""

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from parapro_aeo import cli
from parapro_aeo import template_uniqueness as tu
from parapro_aeo.common import DeadlineExceededError

PAGES = [
    {
        "url": "/cedar",
        "text": "Cedar bicycle repairs include a frame check and wheel alignment before we adjust the brakes and test every gear.",
    },
    {
        "url": "/birch",
        "html": (
            "<nav>Book online</nav><main><p>Birch bicycle repairs include a frame check "
            "and wheel alignment before we adjust the brakes and test every gear.</p></main>"
        ),
    },
    {"url": "/routes", "text": "Meet beside the fountain for Saturday morning trail rides."},
]


class TemplateUniquenessTests(unittest.TestCase):
    def test_city_swap_and_distinct_copy(self):
        result = tu.analyze_template_uniqueness(PAGES)
        self.assertFalse(result["ok"])
        self.assertEqual(result["schema"], "geo-seo-kit.template-uniqueness.v1")
        self.assertEqual(
            result["summary"],
            {
                "total_pages": 3,
                "near_duplicate_pages": 2,
                "near_duplicate_pairs": 1,
                "pairs_truncated": False,
            },
        )
        a, b, c = result["pages"]
        self.assertEqual([a["url"], b["url"], c["url"]], ["/birch", "/cedar", "/routes"])
        self.assertEqual((a["word_count"], a["shingle_count"]), (19, 17))
        self.assertEqual((a["nearest_url"], b["nearest_url"]), ("/cedar", "/birch"))
        self.assertEqual(a["max_jaccard"], 16 / 18)
        self.assertEqual(b["uniqueness_pct"], 11.11)
        self.assertEqual(c["uniqueness_pct"], 100)
        self.assertIsNone(c["nearest_url"])
        self.assertFalse(c["near_duplicate"])
        (pair,) = result["near_duplicate_pairs"]
        self.assertEqual((pair["url_a"], pair["url_b"]), ("/birch", "/cedar"))
        self.assertEqual((pair["shared_shingles"], pair["union_shingles"]), (16, 18))
        self.assertEqual(pair["jaccard"], 16 / 18)
        self.assertEqual(pair["minhash_estimate"], 116 / 128)

    def test_exact_threshold_rejects_overestimates_and_accepts_underestimates(self):
        high = tu.analyze_template_uniqueness(PAGES, threshold=0.9)
        self.assertTrue(high["ok"])
        self.assertEqual(high["near_duplicate_pairs"], [])
        self.assertEqual(high["pages"][0]["max_jaccard"], 16 / 18)
        low = tu.analyze_template_uniqueness(PAGES, seed=2, threshold=16 / 18)
        (pair,) = low["near_duplicate_pairs"]
        self.assertLess(pair["minhash_estimate"], 16 / 18)
        self.assertEqual(pair["jaccard"], 16 / 18)
        self.assertFalse(low["ok"])

    def test_only_visible_main_copy_and_unicode_words_are_compared(self):
        pages = [
            {"url": "/a", "text": "ＣＡＦÉ Straße, e\u0301té 42 東京!"},
            {
                "url": "/b",
                "html": (
                    "<head><title>Page title</title></head><body>Shared header"
                    "<main><h1>Caf&eacute; STRASSE</h1><script>tracking</script>"
                    "<style>styles</style><p hidden>Different offer</p><nav>Links</nav>"
                    "<p>été&nbsp;42 <strong>東京</strong></p></main><footer>More</footer></body>"
                ),
            },
        ]
        report = tu.analyze_template_uniqueness(pages, threshold=1)
        (pair,) = report["near_duplicate_pairs"]
        self.assertEqual(pair["jaccard"], 1)
        self.assertEqual(pair["minhash_estimate"], 1)
        self.assertEqual(pair["shared_shingles"], 3)
        self.assertEqual(report["pages"][0]["uniqueness_pct"], 0)

    def test_text_takes_precedence_and_shared_layout_is_excluded(self):
        layout = "<body><nav>All our local bicycle repair shops</nav><main>{}</main></body>"
        pages = [
            {"url": "/a", "html": layout.format("Book a wheel alignment")},
            {"url": "/b", "html": layout.format("Choose your new helmet")},
            {"url": "/c", "html": layout.format("Choose your new helmet"), "text": "Book a wheel alignment"},
        ]
        report = tu.analyze_template_uniqueness(pages)
        (pair,) = report["near_duplicate_pairs"]
        self.assertEqual((pair["url_a"], pair["url_b"]), ("/a", "/c"))
        self.assertEqual(report["pages"][1]["max_jaccard"], 0)

    def test_set_shingles_preserve_word_order_and_short_copies(self):
        pages = [
            {"url": "/a", "text": "red blue red blue red blue"},
            {"url": "/b", "text": "red blue"},
            {"url": "/c", "text": "blue red"},
        ]
        report = tu.analyze_template_uniqueness(pages, shingle_size=2, threshold=0.5)
        self.assertEqual(report["pages"][0]["shingle_count"], 2)
        self.assertEqual(report["pages"][0]["nearest_url"], "/b")
        self.assertEqual([p["jaccard"] for p in report["near_duplicate_pairs"]], [0.5, 0.5])
        pages.append({"url": "/d", "text": "Red BLUE!"})
        (pair,) = tu.analyze_template_uniqueness(pages)["near_duplicate_pairs"]
        self.assertEqual((pair["url_a"], pair["url_b"]), ("/b", "/d"))

    def test_no_band_hits_and_total_signature_collision_match_exhaustive_results(self):
        words = "a b c d e f g h i j k l".split()
        corpus = [words[start : start + 6] for start in range(7)] + [words[:5], ["x", "y"]]
        pages = [{"url": f"/{i}", "text": " ".join(row)} for i, row in enumerate(corpus)]
        shingles = [set(zip(row[:-1], row[1:], strict=True)) for row in corpus]
        expected = {}
        nearest = []
        for i, left in enumerate(shingles):
            scores = {}
            for j, right in enumerate(shingles):
                if i == j:
                    continue
                score = len(left & right) / len(left | right)
                scores[j] = score
                if i < j and score >= 0.4:
                    expected[f"/{i}", f"/{j}"] = score
            best = max(scores, key=scores.__getitem__)
            nearest.append((f"/{best}" if scores[best] else None, scores[best]))

        def check():
            result = tu.analyze_template_uniqueness(pages, shingle_size=2, threshold=0.4)
            actual = {(p["url_a"], p["url_b"]): p["jaccard"] for p in result["near_duplicate_pairs"]}
            self.assertEqual(actual, expected)
            self.assertEqual([(p["nearest_url"], p["max_jaccard"]) for p in result["pages"]], nearest)

        check()
        with patch.object(tu, "_bands", return_value=()):
            check()
        with patch.object(tu, "_minhash", return_value=(1,) * tu.SIGNATURE_SIZE):
            check()

    def test_recover_a_better_match_after_a_partial_band_hit(self):
        pages = [
            {"url": "/a", "text": "one two three four five"},
            {"url": "/b", "text": "one two three four"},
            {"url": "/c", "text": "one two three four five six"},
        ]
        # Only A and B share a band. C is closer to A than B is.
        with patch.object(tu, "_bands", side_effect=lambda p: [(0, (int(p.url == "/c"),))]):
            report = tu.analyze_template_uniqueness(pages, shingle_size=1, threshold=0.8)
        self.assertEqual(report["pages"][0]["nearest_url"], "/c")
        self.assertEqual([p["jaccard"] for p in report["near_duplicate_pairs"]], [5 / 6, 4 / 5])

    def test_cap_preserves_counts_strongest_first_and_stable_ties(self):
        pages = [{"url": f"/{i:02}", "text": "a b c d e"} for i in range(22)]
        pages[0]["text"] += " f"
        report = tu.analyze_template_uniqueness(pages, shingle_size=1)
        self.assertEqual(report, tu.analyze_template_uniqueness(pages[::-1], shingle_size=1))
        self.assertEqual(report["summary"]["near_duplicate_pairs"], 231)
        self.assertEqual(report["summary"]["near_duplicate_pages"], 22)
        self.assertTrue(report["summary"]["pairs_truncated"])
        pairs = report["near_duplicate_pairs"]
        self.assertEqual(len(pairs), 200)
        self.assertTrue(all(p["jaccard"] == 1 for p in pairs))
        self.assertEqual((pairs[0]["url_a"], pairs[0]["url_b"]), ("/01", "/02"))

    def test_invalid_pages_and_options(self):
        invalid_batches: tuple[Any, ...] = (
            None,
            [],
            PAGES[:1],
            PAGES * (tu.MAX_PAGES // 3 + 1),
            [PAGES[0], None],
            [PAGES[0], {"url": " /cedar ", "text": "words"}],
            [PAGES[0], {"text": "no url"}],
            [PAGES[0], {"url": "/missing"}],
            [PAGES[0], {"url": "/a\nb", "text": "words"}],
            [PAGES[0], {"url": "u" * (tu.MAX_URL_CHARS + 1), "text": "words"}],
            [PAGES[0], {"url": "/empty", "text": " ,?! "}],
            [PAGES[0], {"url": "/empty", "html": "<script>nothing</script>"}],
            [PAGES[0], {"url": "/a", "text": ["unexpected"]}],
            [PAGES[0], {"url": "/a", "text": "x" * (tu.MAX_PAGE_CHARS + 1)}],
        )
        for i, pages in enumerate(invalid_batches):
            with self.subTest(batch=i), self.assertRaises(ValueError):
                tu.analyze_template_uniqueness(pages)
        with patch.object(tu, "MAX_TOTAL_WORDS", 25), self.assertRaisesRegex(ValueError, "Batch exceeds"):
            tu.analyze_template_uniqueness(PAGES)
        invalid_options: dict[str, tuple[Any, ...]] = {
            "threshold": (0, -0.1, 1.01, float("nan"), float("inf"), True, "0.9"),
            "shingle_size": (0, 11, -1, 2.5, False),
            "seed": (-1, 2**32, 1.2, True),
        }
        for name, invalid in invalid_options.items():
            for value in invalid:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    tu.analyze_template_uniqueness(PAGES, **{name: value})

    def test_deadline_is_checked_in_every_stage(self):
        budget = Mock()
        tu.analyze_template_uniqueness(PAGES, budget=budget)
        # 3 pages read, 17 + 17 + 7 shingles hashed, 16 shared shingles indexed, 3 pages compared.
        checks = 3 + 41 + 16 + 3
        self.assertEqual(budget.check.call_count, checks)
        for passed in range(checks):
            budget.check.side_effect = [1.0] * passed + [DeadlineExceededError("late")]
            with self.assertRaises(DeadlineExceededError):
                tu.analyze_template_uniqueness(PAGES, budget=budget)

    def test_mcp_entry_point_returns_the_same_report(self):
        self.assertEqual(tu.analyze_template_uniqueness_mcp(pages=PAGES), tu.analyze_template_uniqueness(PAGES))
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            tu.analyze_template_uniqueness_mcp(pages=PAGES, timeout_seconds=60)


class TemplateUniquenessCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "pages.json"
        self.source.write_text(json.dumps({"pages": PAGES}), encoding="utf-8")

    def invoke(self, *args, rc=0):
        out, err = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(out),
            redirect_stderr(err),
            patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")),
            patch("socket.socket.connect", side_effect=AssertionError("unexpected network")),
        ):
            code = cli.main(["template-uniqueness", "--pages", str(self.source), *map(str, args)])
        self.assertEqual(code, rc, err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        if rc == 2:
            self.assertEqual(out.getvalue(), "")
            self.assertIn("geo-seo template-uniqueness error", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_json_stdout_reports_and_opt_in_gate(self):
        data = json.loads(self.invoke())
        self.assertFalse(data["ok"])
        self.assertTrue(json.loads(self.invoke("--threshold", "0.9", "--fail-on-duplicates"))["ok"])
        output, markdown = self.root / "report.json", self.root / "report.md"
        self.assertEqual(
            self.invoke("--json-out", output, "--md-out", markdown, "--fail-on-duplicates", rc=1), ""
        )
        self.assertEqual(json.loads(output.read_text("utf-8")), data)
        self.assertIn("Showing 1 of 1 pairs", markdown.read_text("utf-8"))
        self.assertIn("16 / 18", markdown.read_text("utf-8"))
        self.assertIn("11.11%", markdown.read_text("utf-8"))

    def test_escaped_markdown_and_cli_options(self):
        pages = [PAGES[0], {"url": "/<script>|[abc]", "text": PAGES[0]["text"]}]
        self.source.write_text(json.dumps(pages), encoding="utf-8")
        data = json.loads(self.invoke("--seed", "0", "--shingle-size", "1"))
        self.assertEqual(data["settings"]["seed"], 0)
        self.assertEqual(data["settings"]["shingle_size"], 1)
        output = self.root / "pairs.md"
        self.invoke("--md-out", output)
        self.assertIn(r"/&lt;script&gt;\|\[abc\]", output.read_text("utf-8"))

    def test_invalid_input_and_output_collisions_fail_cleanly(self):
        initial = self.source.read_bytes()
        self.assertIn("distinct", self.invoke("--json-out", self.source, rc=2))
        self.assertEqual(self.source.read_bytes(), initial)
        target = self.root / "out"
        self.assertIn("distinct", self.invoke("--json-out", target, "--md-out", target, rc=2))
        self.assertIn("threshold", self.invoke("--threshold", "nan", "--json-out", target, rc=2))
        self.source.write_text('{"pages":[],"pages":[]}', encoding="utf-8")
        self.assertIn("repeated JSON key", self.invoke("--md-out", target, rc=2))
        self.assertFalse(target.exists())

    def test_stable_across_python_hash_seeds_without_site_packages(self):
        outputs = []
        for hash_seed in ("1", "180"):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-S",
                    "-m",
                    "parapro_aeo",
                    "template-uniqueness",
                    "--input",
                    self.source,
                ],
                env={
                    **os.environ,
                    "PYTHONHASHSEED": hash_seed,
                    "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                },
                cwd=self.root,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), tu.analyze_template_uniqueness(PAGES))
            outputs.append(proc.stdout)
        self.assertEqual(*outputs)

    def test_null_text_falls_back_to_html_and_nul_text_is_rejected(self) -> None:
        pages = [
            {"url": "https://example.com/a", "text": None, "html": "<main><p>alpha beta gamma delta epsilon</p></main>"},
            {"url": "https://example.com/b", "text": "alpha beta gamma delta epsilon"},
        ]
        report = tu.analyze_template_uniqueness(pages, threshold=0.8)
        self.assertFalse(report["ok"])
        self.assertEqual(report["near_duplicate_pairs"][0]["jaccard"], 1.0)

        with self.assertRaisesRegex(ValueError, "NUL"):
            tu.analyze_template_uniqueness(
                [
                    {"url": "https://example.com/a", "text": "alpha\x00beta gamma delta"},
                    {"url": "https://example.com/b", "text": "alpha beta gamma delta"},
                ]
            )

    def test_run_rejects_symlinked_input_or_output_ancestor(self) -> None:
        real_dir = self.root / "real"
        real_dir.mkdir()
        pages_file = real_dir / "pages.json"
        pages_file.write_text(json.dumps(PAGES), encoding="utf-8")
        link_dir = self.root / "link"
        try:
            link_dir.symlink_to(real_dir, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        args = argparse.Namespace(
            pages=link_dir / "pages.json",
            threshold=0.8,
            shingle_size=3,
            seed=42,
            fail_on_duplicates=False,
            json_out=None,
            md_out=None,
            markdown=False,
        )
        with self.assertRaises(ValueError):
            tu.run(args)
        args_out = argparse.Namespace(
            pages=pages_file,
            threshold=0.8,
            shingle_size=3,
            seed=42,
            fail_on_duplicates=False,
            json_out=link_dir / "out.json",
            md_out=None,
            markdown=False,
        )
        with self.assertRaises(ValueError):
            tu.run(args_out)
