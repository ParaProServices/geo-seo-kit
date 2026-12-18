"""Unit tests for parapro_aeo.semantic_audit (v0.5.0 flagship offline semantic audit)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from parapro_aeo import semantic_audit as sa

ROOT = Path(__file__).resolve().parents[1]


class SemanticAuditTests(unittest.TestCase):
    def _sample_pages(self) -> list[dict]:
        return [
            {
                "url": "https://example.invalid/oklahoma-commutation-guide",
                "title": "Oklahoma Commutation Guide",
                "category": "clemency",
                "target_query": "Oklahoma commutation eligibility",
                "html": (
                    "<html><body>"
                    "<h1>Oklahoma Commutation Guide</h1>"
                    "<h2>Oklahoma Commutation Eligibility Requirements</h2>"
                    "<p>Oklahoma commutation eligibility requires an application to the Oklahoma Pardon and Parole Board. "
                    "Applicants submit institutional records and sentencing documents for stage one docket review.</p>"
                    "<h2>Filing Deadlines</h2>"
                    "<p>It takes several months to process once submitted to the board.</p>"
                    "<p>Check <a href='/oklahoma-parole-timeline'>the parole timeline</a> for hearing schedules.</p>"
                    "</body></html>"
                ),
                "fanout_queries": [
                    "Oklahoma commutation eligibility requirements pardon parole board",
                    "how to submit commutation packet stage one docket",
                    "governor final commutation signature veto timeline",
                ],
            },
            {
                "url": "https://example.invalid/oklahoma-commutation-guide-dup",
                "title": "Oklahoma Commutation Guide Overview",
                "category": "clemency",
                "target_query": "Oklahoma commutation eligibility",
                "html": (
                    "<html><body>"
                    "<h1>Oklahoma Commutation Guide</h1>"
                    "<h2>Oklahoma Commutation Eligibility Requirements</h2>"
                    "<p>Oklahoma commutation eligibility requires an application to the Oklahoma Pardon and Parole Board. "
                    "Applicants submit institutional records and sentencing documents for stage one docket review.</p>"
                    "<h2>Filing Deadlines</h2>"
                    "<p>Oklahoma commutation applications take several months to process once submitted to the board.</p>"
                    "</body></html>"
                ),
            },
            {
                "url": "https://example.invalid/oklahoma-parole-timeline",
                "title": "Oklahoma Parole and Commutation Hearing Timeline",
                "category": "clemency",
                "text": (
                    "# Oklahoma Parole and Commutation Hearing Timeline\n\n"
                    "## Stage One and Stage Two Hearings\n\n"
                    "Oklahoma Pardon and Parole Board dockets review commutation applications and institutional records "
                    "before forwarding recommendations to the Governor.\n\n"
                    "## Governor Decision Window\n\n"
                    "This usually arrives within ninety days of the Stage Two recommendation.\n"
                ),
            },
            {
                "url": "https://example.invalid/sourdough-bread-baking",
                "title": "Artisan Sourdough Bread Baking Recipe",
                "category": "cooking",
                "text": (
                    "# Artisan Sourdough Bread Baking Recipe\n\n"
                    "## Starter Fermentation\n\n"
                    "Sourdough bread fermentation combines wild yeast, flour hydration, salt, and dutch oven steam "
                    "for caramelized crust development.\n"
                ),
            },
        ]

    def test_bm25_tfidf_cannibalization_link_gaps_outliers_and_dispositions(self):
        pages = self._sample_pages()
        rep = sa.run_semantic_audit(
            pages,
            cannibal_threshold=0.80,
            link_gap_threshold=0.25,
            fanout_threshold=0.25,
        )
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["scoring_backend"], "bm25_tfidf")
        self.assertEqual(rep["summary"]["total_pages"], 4)

        # 1. Cannibalization pair detected between the two near-duplicate commutation guides
        cannibal = rep["cannibalization_pairs"]
        self.assertGreaterEqual(len(cannibal), 1)
        top_c = cannibal[0]
        self.assertEqual(
            {top_c["url_a"], top_c["url_b"]},
            {
                "https://example.invalid/oklahoma-commutation-guide",
                "https://example.invalid/oklahoma-commutation-guide-dup",
            },
        )
        self.assertEqual(top_c["recommendation"], "MERGE")
        self.assertIsNone(top_c["both_models_agree"])

        # 2. Link gap: guide -> parole-timeline IS linked in HTML, so NOT a link gap;
        #    guide-dup <-> parole-timeline is NOT linked, so MUST appear in broken_cluster_link_gaps!
        gap_pairs = [{g["url_a"], g["url_b"]} for g in rep["broken_cluster_link_gaps"]]
        self.assertNotIn(
            {
                "https://example.invalid/oklahoma-commutation-guide",
                "https://example.invalid/oklahoma-parole-timeline",
            },
            gap_pairs,
        )
        self.assertIn(
            {
                "https://example.invalid/oklahoma-commutation-guide-dup",
                "https://example.invalid/oklahoma-parole-timeline",
            },
            gap_pairs,
        )

        # 3. Outlier: sourdough page flagged as semantic outlier
        outlier_urls = {o["url"] for o in rep["semantic_outliers"]}
        self.assertIn("https://example.invalid/sourdough-bread-baking", outlier_urls)

        # 4. Fan-out coverage & anaphora check
        fc_by_url = {f["url"]: f for f in rep["fanout_coverage"]}
        guide_fc = fc_by_url["https://example.invalid/oklahoma-commutation-guide"]
        self.assertEqual(guide_fc["query_count"], 3)
        self.assertGreaterEqual(len(guide_fc["covered_queries"]), 1)
        self.assertGreaterEqual(len(guide_fc["missing_queries"]), 1)

        # Anaphora warnings catch bare "It " on Filing Deadlines and "This " on Governor Decision Window
        ana_headings = {(w["url"], w["heading"], w["pronoun"]) for w in rep["anaphora_warnings"]}
        self.assertIn(
            ("https://example.invalid/oklahoma-commutation-guide", "Filing Deadlines", "It"),
            ana_headings,
        )
        self.assertIn(
            ("https://example.invalid/oklahoma-parole-timeline", "Governor Decision Window", "This"),
            ana_headings,
        )

        # Dispositions assigned accurately
        by_url = {p["url"]: p for p in rep["pages"]}
        self.assertEqual(by_url["https://example.invalid/oklahoma-commutation-guide"]["disposition"], "MERGE_CANDIDATE")
        self.assertEqual(by_url["https://example.invalid/sourdough-bread-baking"]["disposition"], "ISOLATED_OUTLIER")
        self.assertEqual(by_url["https://example.invalid/oklahoma-parole-timeline"]["disposition"], "REWRITE_PASSAGE")

    def test_dual_model_dense_vectors_and_agreement_flag(self):
        pages = [
            {"url": "https://example.invalid/a", "title": "Page A", "category": "cat", "text": "Alpha topic text."},
            {"url": "https://example.invalid/b", "title": "Page B", "category": "cat", "text": "Beta topic text."},
            {"url": "https://example.invalid/c", "title": "Page C", "category": "cat", "text": "Gamma topic text."},
        ]
        # minilm says A & B are 0.99 similar; bge says A & B are 0.96 similar -> both_models_agree=True
        # minilm says A & C are 0.92 similar; bge says A & C are 0.80 similar -> avg 0.86 >= 0.85, both_models_agree=False
        vectors = {
            "minilm": {
                "https://example.invalid/a": [1.0, 0.0, 0.0],
                "https://example.invalid/b": [0.99, 0.141, 0.0],
                "https://example.invalid/c": [0.92, 0.392, 0.0],
            },
            "bge": {
                "https://example.invalid/a": [1.0, 0.0, 0.0],
                "https://example.invalid/b": [0.96, 0.28, 0.0],
                "https://example.invalid/c": [0.80, 0.60, 0.0],
            },
        }
        rep = sa.run_semantic_audit(pages, vectors=vectors, cannibal_threshold=0.85, link_gap_threshold=0.85)
        self.assertEqual(rep["scoring_backend"], "dense_vectors")
        self.assertEqual(rep["vector_models"], ["bge", "minilm"])
        pairs = {(p["url_a"], p["url_b"]): p for p in rep["cannibalization_pairs"]}
        ab = pairs[("https://example.invalid/a", "https://example.invalid/b")]
        ac = pairs[("https://example.invalid/a", "https://example.invalid/c")]
        self.assertTrue(ab["both_models_agree"])
        self.assertFalse(ac["both_models_agree"])
        self.assertIn("minilm", ab["model_scores"])
        self.assertIn("bge", ab["model_scores"])
        # PCA variance explained is positive and bounded [0, 100]
        self.assertGreater(rep["pca"]["variance_explained_pct"], 0.0)
        self.assertLessEqual(rep["pca"]["variance_explained_pct"], 100.0)

    def test_pca_determinism_and_offline_html_xss_escaping(self):
        pages = [
            {
                "url": "https://example.invalid/xss?q=</script><img src=x onerror=alert(1)>",
                "title": "</script><b>Malicious Title</b>",
                "category": "sec<test>",
                "text": "Security audit content with structured entities.",
            },
            {
                "url": "https://example.invalid/clean",
                "title": "Clean Page",
                "category": "sec",
                "text": "Clean entity content with verified definitions.",
            },
        ]
        rep1 = sa.run_semantic_audit(pages)
        rep2 = sa.run_semantic_audit(pages)
        self.assertEqual(rep1["pca"], rep2["pca"])

        html_out = sa.render_semantic_audit_html(rep1)
        # Zero external CDN references
        self.assertNotIn("cdn.", html_out.lower())
        self.assertNotIn("https://unpkg", html_out.lower())
        self.assertNotIn("https://cdnjs", html_out.lower())
        # Raw script breakout MUST NOT appear anywhere in HTML
        self.assertNotIn("</script><img", html_out)
        self.assertNotIn("<b>Malicious Title</b>", html_out)
        self.assertIn("\\u003c/script\\u003e", html_out)

    def test_security_bounds_and_html_prescreen(self):
        # 1. Oversized pages list (> MAX_PAGES)
        with self.assertRaises(ValueError):
            sa.run_semantic_audit([{"url": f"https://e.invalid/{i}", "title": "x"} for i in range(sa.MAX_PAGES + 1)])

        # 2. Oversized page text (> MAX_PAGE_CHARS)
        with self.assertRaises(ValueError):
            sa.run_semantic_audit([{"url": "https://e.invalid/a", "title": "A", "text": "x" * (sa.MAX_PAGE_CHARS + 1)}])

        # 3. Oversized vector dims (> MAX_VECTOR_DIMS)
        with self.assertRaises(ValueError):
            sa.run_semantic_audit(
                [{"url": "https://e.invalid/a", "title": "A", "text": "hi"}],
                vectors={"m": {"https://e.invalid/a": [0.1] * (sa.MAX_VECTOR_DIMS + 1)}},
            )

        # 4. Non-finite vector floats and bools rejected
        for bad_val in (float("nan"), float("inf"), float("-inf"), True):
            with self.assertRaises(ValueError):
                sa.run_semantic_audit(
                    [{"url": "https://e.invalid/a", "title": "A", "text": "hi"}],
                    vectors={"m": {"https://e.invalid/a": [bad_val, 1.0]}},
                )

        # 5. O(N) Fable-M3 HTML prescreen catches >64 unclosed '<', '<!--', '<![CDATA[' while allowing Next.js RSC scripts
        for bad_html in (
            "<html><body>" + ("<!-- unclosed " * 66),
            "<div " * 70,
            "<html><body>" + ("<![CDATA[ unclosed " * 66),
        ):
            with self.assertRaises(ValueError):
                sa.prescreen_html_markup(bad_html)

        # Next.js RSC inline script chunks with embedded '<script' string literals must pass prescreen cleanly
        rsc_html = (
            '<html><body><div hidden id="S:0"><p>Hidden RSC chunk</p></div>'
            '<script>self.__next_f.push([1,"<script>example"])</script>'
            '<h1>Live Next.js Page</h1><p>Visible content after hidden div.</p>'
            '<a href="https://example.invalid/next">Next</a></body></html>'
        )
        sa.prescreen_html_markup(rsc_html)
        h1, passages, links = sa.extract_page_passages_and_links({"html": rsc_html}, "https://example.invalid/")
        self.assertEqual(h1, "Live Next.js Page")
        self.assertTrue(any("Visible content after hidden div." in p["text"] for p in passages))
        self.assertFalse(any("Hidden RSC chunk" in p["text"] for p in passages))
        self.assertEqual(links, ["https://example.invalid/next"])

    def test_b1_b6_m2_n1_n5_adversarial_regressions(self):
        # B6: overflow-safe L2 normalization for [1e200, 1e200] & OverflowError -> ValueError for 10**400
        norm = sa._normalize_dense_vector([1e200, 1e200], "vec")
        self.assertAlmostEqual(norm[0], 0.70710678, places=5)
        self.assertAlmostEqual(norm[1], 0.70710678, places=5)
        with self.assertRaises(ValueError):
            sa._validate_finite_float(10**400, "huge")
        with self.assertRaises(ValueError):
            sa.run_semantic_audit(
                [{"url": "https://e.invalid/a", "title": "A", "text": "alpha"}],
                vectors={"m": {"https://e.invalid/a": [10**400, 1.0]}},
            )

        # M2: 3 same-topic pages + 1 unrelated lexical outlier flags ONLY the 1 unrelated outlier
        k8s_corpus = [
            {
                "url": "https://e.invalid/k1",
                "title": "Kubernetes Autoscaling Guide",
                "category": "k8s",
                "text": "Kubernetes horizontal pod autoscaler scales cluster workloads automatically using CPU metrics and memory limits.",
            },
            {
                "url": "https://e.invalid/k2",
                "title": "Kubernetes Ingress Routing",
                "category": "k8s",
                "text": "Kubernetes ingress controllers route HTTP traffic into cluster services with TLS certificates and load balancing.",
            },
            {
                "url": "https://e.invalid/k3",
                "title": "Kubernetes RBAC Security",
                "category": "k8s",
                "text": "Kubernetes cluster RBAC roles restrict pod permissions across namespaces for secure workloads.",
            },
            {
                "url": "https://e.invalid/bread",
                "title": "Sourdough Bread Recipe",
                "category": "baking",
                "text": "Ferment wild yeast sourdough starter with flour hydration salt and dutch oven steam.",
            },
        ]
        rep_lex = sa.run_semantic_audit(k8s_corpus)
        self.assertEqual([o["url"] for o in rep_lex["semantic_outliers"]], ["https://e.invalid/bread"])

        # M2: dual-model disagreement surfaced when model_a=0.95 and model_b=0.70 (mean 0.825 < 0.85)
        disagree_pages = [
            {"url": "https://e.invalid/x", "title": "X", "category": "c", "text": "Alpha"},
            {"url": "https://e.invalid/y", "title": "Y", "category": "c", "text": "Beta"},
        ]
        disagree_vecs = {
            "model_a": {
                "https://e.invalid/x": [1.0, 0.0],
                "https://e.invalid/y": [0.95, 0.3122499],
            },
            "model_b": {
                "https://e.invalid/x": [1.0, 0.0],
                "https://e.invalid/y": [0.70, 0.7141428],
            },
        }
        rep_dis = sa.run_semantic_audit(disagree_pages, vectors=disagree_vecs, cannibal_threshold=0.85)
        self.assertEqual(len(rep_dis["cannibalization_pairs"]), 1)
        pair = rep_dis["cannibalization_pairs"][0]
        self.assertFalse(pair["both_models_agree"])
        self.assertTrue(pair["models_disagree"])
        self.assertIn("model_a", pair["model_scores"])
        self.assertIn("model_b", pair["model_scores"])

        # N1: HTML scatter plot uses Object.create(null) for byUrl
        html_out = sa.render_semantic_audit_html(rep_lex)
        self.assertIn("Object.create(null)", html_out)

        # N5: non-string title/category/fanout_queries raise ValueError
        for bad_page in (
            {"url": "https://e.invalid/1", "title": 12345, "text": "ok"},
            {"url": "https://e.invalid/1", "title": "ok", "category": ["ops"], "text": "ok"},
            {"url": "https://e.invalid/1", "title": "ok", "fanout_queries": [123], "text": "ok"},
        ):
            with self.assertRaises(ValueError):
                sa.run_semantic_audit([bad_page])

    def test_cli_semantic_audit_outputs_json_md_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            pages_file = cwd / "pages.json"
            fanout_file = cwd / "fanout.json"
            links_file = cwd / "links.json"
            pages_file.write_text(json.dumps(self._sample_pages()), encoding="utf-8")
            fanout_file.write_text(
                json.dumps({"https://example.invalid/sourdough-bread-baking": ["sourdough starter hydration ratio"]}),
                encoding="utf-8",
            )
            links_file.write_text(
                json.dumps({"https://example.invalid/oklahoma-commutation-guide": ["https://example.invalid/oklahoma-commutation-guide-dup"]}),
                encoding="utf-8",
            )
            out_json = cwd / "audit.json"
            out_md = cwd / "audit.md"
            out_html = cwd / "audit.html"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "parapro_aeo",
                    "semantic-audit",
                    "--pages",
                    str(pages_file),
                    "--fanout",
                    str(fanout_file),
                    "--links",
                    str(links_file),
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                    "--html-out",
                    str(out_html),
                ],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=20,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["summary"]["total_pages"], 4)
            self.assertIn("# Semantic Cluster", out_md.read_text(encoding="utf-8"))
            self.assertIn("<svg id=\"plot\"", out_html.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
