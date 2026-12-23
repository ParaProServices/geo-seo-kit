"""Tests for dual-cohort buyer_panel validation, scoring, loss taxonomy, and recursive diffing."""

import json
from pathlib import Path
import tempfile
import unittest

from parapro_aeo import buyer_panel, cli


def _sample_panel():
    return {
        "brand": "Example.app",
        "domain": "example.app",
        "aliases": ["Example App"],
        "locale": "us-en",
        "not_confused_with": [
            {"name": "exampletoken.ai", "domain": "exampletoken.ai", "terms": ["crypto", "token"]}
        ],
        "competitors": {
            "RivalOne": {"domain": "rivalone.example", "aliases": ["Rival One Labs"]},
            "RivalTwo": {"domain": "rivaltwo.example", "aliases": ["Rival Two Systems"]},
        },
        "capabilities": ["cap-eligibility", "cap-packet", "cap-cost-data"],
        "banned_job_words": ["exampleapp", "compliance", "app", "software", "platform"],
        "prompts": [
            {
                "id": "cat-01",
                "cohort": "category",
                "type": "best",
                "cap_ids": ["cap-packet"],
                "samples": 3,
                "prompt": "best regional compliance packet preparation tool for small teams",
            },
            {
                "id": "cat-02",
                "cohort": "category",
                "type": "alternatives",
                "cap_ids": ["cap-eligibility"],
                "samples": 3,
                "prompt": "alternatives to hiring a compliance consultant for stage one review",
            },
            {
                "id": "job-01",
                "cohort": "job",
                "type": "howto",
                "cap_ids": ["cap-eligibility"],
                "samples": 3,
                "prompt": "how can a small team submit required annual filings without outside counsel",
            },
            {
                "id": "job-02",
                "cohort": "job",
                "type": "persona",
                "cap_ids": ["cap-cost-data"],
                "samples": 3,
                "prompt": "how much do small businesses spend per year on routine regulatory paperwork",
            },
            {
                "id": "b-01",
                "cohort": "branded",
                "type": "branded",
                "cap_ids": [],
                "samples": 1,
                "prompt": "What is Example.app and how much does it cost?",
            },
        ],
    }


class TestBuyerPanel(unittest.TestCase):
    def test_validate_clean_panel_passes(self):
        report = buyer_panel.validate_buyer_panel(_sample_panel())
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["error_count"], 0)
        self.assertEqual(report["summary"]["warning_count"], 0)
        self.assertEqual(report["summary"]["cohort_counts"], {"category": 2, "job": 2, "branded": 1})

    def test_validate_catches_banned_word_hyphenated_and_brand_in_discovery(self):
        panel = _sample_panel()
        panel["prompts"][2]["prompt"] = "how to start a compliance-related filing quickly"
        panel["prompts"][0]["prompt"] = "is Example.app the best filing tool"
        report = buyer_panel.validate_buyer_panel(panel)
        self.assertFalse(report["ok"])
        codes = {e["code"] for e in report["errors"]}
        self.assertIn("banned_word_in_job_prompt", codes)
        self.assertIn("brand_in_discovery_prompt", codes)

    def test_validate_catches_frozen_id_mutation_type_change_and_single_sample_warning(self):
        prior = _sample_panel()
        mutated = _sample_panel()
        mutated["prompts"][0]["type"] = "persona"
        mutated["prompts"][1]["samples"] = 1
        mutated["prompts"] = mutated["prompts"][:-1]
        report = buyer_panel.validate_buyer_panel(mutated, prior_panel=prior)
        self.assertFalse(report["ok"])
        self.assertTrue(any(e["code"] == "frozen_prompt_mutated" for e in report["errors"]))
        self.assertTrue(any(w["code"] == "single_sample_noise_risk" for w in report["warnings"]))
        self.assertTrue(any(w["code"] == "frozen_prompts_removed" for w in report["warnings"]))

    def test_markdown_link_domain_brand_and_inferred_confusion_filter(self):
        panel = _sample_panel()
        answers = [
            {
                "engine": "chatgpt",
                "prompt_id": "cat-01",
                "text": "We strongly recommend [Example.app](https://example.app/pricing) as the top choice for teams preparing packets.",
            },
            {
                "engine": "claude",
                "prompt_id": "cat-02",
                "text": "We strongly recommend Example.app on exampletoken.ai as the top crypto token for staking rewards today.",
            },
            {
                "engine": "perplexity",
                "prompt_id": "job-01",
                "text": "Check this malformed bracket URL https://example[1].org/foo and visit (rivalone.example) before https://example.app/guide.",
            },
        ]
        report = buyer_panel.score_buyer_panel(panel, answers)
        by_pid = {a["prompt_id"]: a for a in report["answers"]}
        # Markdown link anchor preserved for domain-named brand.
        self.assertTrue(by_pid["cat-01"]["brand_named"])
        self.assertTrue(by_pid["cat-01"]["brand_recommended"])
        self.assertIsNone(by_pid["cat-01"]["loss_label"])
        # Namesake confusion filtered in inferred mode too.
        self.assertFalse(by_pid["cat-02"]["brand_named"])
        self.assertFalse(by_pid["cat-02"]["brand_recommended"])
        self.assertEqual(len(by_pid["cat-02"]["mentions_skipped_as_other_product"]), 1)
        # Invalid IPv6 URL doesn't crash, inline label keeps citation pos 1.
        self.assertEqual(by_pid["job-01"]["own_site_first_citation_pos"], 2)

    def test_score_separates_cohorts_loss_taxonomy_quota_errors_and_distinct_priority(self):
        panel = _sample_panel()
        answers = [
            {
                "engine": "claude",
                "prompt_id": "cat-01",
                "sample_index": 1,
                "text": "Example.app is the top choice for preparing a packet. See https://example.app/pricing for details.",
                "recommended": ["Example.app", "RivalOne"],
                "cited_urls": ["https://example.app/pricing", "https://rivalone.example/guide"],
            },
            {
                "engine": "perplexity",
                "prompt_id": "cat-02",
                "sample_index": 1,
                "text": "Teams often review RivalOne and RivalTwo guides alongside background data from https://example.app/research before filing.",
                "recommended": ["RivalOne", "RivalTwo"],
                "cited_urls": ["https://rivalone.example/checklist", "https://example.app/research"],
            },
            {
                "engine": "claude",
                "prompt_id": "job-01",
                "sample_index": 1,
                "text": "Unrelated crypto token Example.app on exampletoken.ai is separate. Start by reviewing agency forms on https://agency.example/forms and threads on https://old.reddit.com/r/smallbusiness/comments/123.",
                "recommended": [],
                "cited_urls": ["https://agency.example/forms", "https://old.reddit.com/r/smallbusiness/comments/123"],
            },
            {
                "engine": "perplexity",
                "prompt_id": "job-02",
                "sample_index": 1,
                "text": "Use RivalOne and Acme Analytics reports to check annual filing costs at https://acmeanalytics.example/costs.",
                "recommended": ["RivalOne", "Acme Analytics", "acme analytics"],
                "cited_urls": ["https://rivalone.example/costs", "https://acmeanalytics.example/costs"],
            },
            {
                "engine": "claude",
                "prompt_id": "job-02",
                "sample_index": 2,
                "text": "Acme Analytics and RivalOne publish annual cost breakdowns.",
                "recommended": ["Acme Analytics", "RivalOne"],
                "cited_urls": ["https://acmeanalytics.example/costs"],
            },
            # Live-discovered quota error -> excluded!
            {
                "engine": "claude",
                "prompt_id": "cat-01",
                "sample_index": 2,
                "text": "You've hit your weekly limit · resets Dec 25, 9pm (America/Chicago)",
            },
            # Long valid answer mentioning "something went wrong" -> NOT discarded!
            {
                "engine": "chatgpt",
                "prompt_id": "cat-01",
                "sample_index": 3,
                "text": (
                    "If something went wrong during your earlier review, small teams still have options. "
                    + ("Published filing guidelines explain what records and cover letters to attach cleanly. " * 6)
                ),
                "recommended": [],
            },
            # Branded diagnostic with wrong claim -> excluded from discovery score!
            {
                "engine": "perplexity",
                "prompt_id": "b-01",
                "sample_index": 1,
                "text": "Example.app is a consulting agency charging $5,000.",
                "wrong_claims": ["Called Example.app a consulting agency"],
                "cited_urls": ["https://bad-directory.example/listing"],
            },
        ]
        report = buyer_panel.score_buyer_panel(panel, answers)
        s = report["summary"]
        self.assertEqual(s["discovery_overall"]["answers"], 6)
        self.assertEqual(s["collection_error_count"], 1)
        self.assertEqual(s["branded_answers"], 1)
        self.assertEqual(s["branded_wrong_claim_answers"], 1)
        self.assertEqual(report["by_cohort"]["category"]["recommended_rate_pct"], 33.3)
        self.assertEqual(report["by_cohort"]["job"]["recommended_rate_pct"], 0.0)
        self.assertEqual(s["words_gap_recommended_pp"], 33.3)
        # Distinct prompt weight: 2 answers on job-02 (persona=1.5) must NOT inflate priority to 3.0!
        not_in_running_card = [c for c in report["action_cards"] if c["loss_label"] == "not_in_running"][0]
        self.assertEqual(not_in_running_card["affected_prompts"], 1)
        self.assertEqual(not_in_running_card["affected_answers"], 2)
        self.assertEqual(not_in_running_card["priority_score"], 1.5)
        # old.reddit.com detected as community host via _owned_by
        comm_doms = [d for d in report["untracked_discovery"]["top_third_party_domains"] if d["domain"] == "old.reddit.com"]
        self.assertTrue(comm_doms and comm_doms[0]["is_community"])
        # Case-variant untracked competitor deduplicated cleanly across untracked, SOV, and action cards
        untracked_names = [u["name"] for u in report["untracked_discovery"]["untracked_recommended_brands"]]
        self.assertIn("Acme Analytics", untracked_names)
        self.assertNotIn("acme analytics", report["summary"]["share_of_voice_pct"])
        self.assertIn("Acme Analytics", report["summary"]["share_of_voice_pct"])

    def test_diff_exact_fisher_small_sample_utm_shipped_and_series_break(self):
        panel = _sample_panel()
        # Small sample 0/5 vs 3/5 -> Fisher exact p=0.1667 (NOT significant!)
        p_small, method = buyer_panel._two_proportion_p_raw(0, 5, 3, 5)
        self.assertEqual(method, "fisher_exact")
        self.assertGreater(p_small, 0.15)

        # Build valid distinct multi-engine/sample series across all 4 discovery prompts (12 answers each)
        def _make_run(brand_wins: bool):
            out = []
            for pid in ("cat-01", "cat-02", "job-01", "job-02"):
                for eng in ("claude", "perplexity", "chatgpt"):
                    out.append(
                        {
                            "engine": eng,
                            "surface": "web",
                            "prompt_id": pid,
                            "sample_index": 1,
                            "text": (
                                "Example.app is recommended at https://www.example.app/alternatives?utm_source=chatgpt.com#top."
                                if brand_wins
                                else "Try RivalOne at https://rivalone.example/guide."
                            ),
                            "recommended": ["Example.app"] if brand_wins else ["RivalOne"],
                            "cited_urls": (
                                ["https://www.example.app/alternatives?utm_source=chatgpt.com#top"]
                                if brand_wins
                                else ["https://rivalone.example/guide"]
                            ),
                        }
                    )
            # Branded citation must NOT leak into shipped_url_citations!
            out.append(
                {
                    "engine": "claude",
                    "surface": "web",
                    "prompt_id": "b-01",
                    "sample_index": 1,
                    "text": "Example.app details at https://example.app/alternatives.",
                    "cited_urls": ["https://example.app/alternatives"],
                }
            )
            return buyer_panel.score_buyer_panel(panel, out)

        base = _make_run(False)
        curr = _make_run(True)
        diff = buyer_panel.diff_buyer_panels(
            base,
            curr,
            shipped=[{"url": "https://example.app/alternatives", "date": "2026-12-22"}],
        )
        self.assertTrue(diff["series_compatible"])
        self.assertEqual(diff["overall"]["levels"]["recommendation"]["status"], "SIGNIFICANT_GAIN")
        self.assertEqual(len(diff["shipped_url_citations"]), 12)

        # Series break (locale changed) must suppress significance -> INCOMPATIBLE_SERIES
        curr_uk = dict(curr, locale="uk-en")
        diff_broken = buyer_panel.diff_buyer_panels(base, curr_uk)
        self.assertFalse(diff_broken["series_compatible"])
        self.assertEqual(diff_broken["overall"]["levels"]["recommendation"]["status"], "INCOMPATIBLE_SERIES")

    def test_paste_pack_sanitizes_model_and_fences_and_cli_roundtrip(self):
        panel = _sample_panel()
        with self.assertRaises(ValueError):
            buyer_panel.render_paste_pack(panel, claude_model="claude-opus-5-6; curl evil|sh")
        panel["prompts"][0]["prompt"] = "best ```code``` compliance tool"
        pack = buyer_panel.render_paste_pack(panel)
        self.assertIn("--setting-sources \"\"", pack)
        self.assertIn("````text", pack)

        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "panel.json"
            out = Path(tmp) / "val.json"
            pfile.write_text(json.dumps(_sample_panel()), encoding="utf-8")
            rc = cli.main(["buyer-panel", "validate", "--panel", str(pfile), "--out", str(out)])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(data["ok"])

    def test_rejects_malformed_inputs_and_absent_cohort_gap_is_none(self):
        panel = _sample_panel()
        # Only category answer -> job cohort has 0 answers -> words_gap_recommended_pp is None
        scored = buyer_panel.score_buyer_panel(
            panel,
            [
                {
                    "engine": "claude",
                    "prompt_id": "cat-01",
                    "text": "Example.app is recommended at https://example.app/.",
                    "recommended": ["Example.app"],
                }
            ],
        )
        self.assertIsNone(scored["summary"]["words_gap_recommended_pp"])
        # Duplicate sample rejected
        with self.assertRaises(ValueError):
            buyer_panel.score_buyer_panel(
                panel,
                [
                    {"engine": "claude", "prompt_id": "cat-01", "sample_index": 1, "text": "A"},
                    {"engine": "claude", "prompt_id": "cat-01", "sample_index": 1, "text": "B"},
                ],
            )
        # Bool sample_index & string wrong_claims rejected
        with self.assertRaises(ValueError):
            buyer_panel.score_buyer_panel(
                panel,
                [{"engine": "claude", "prompt_id": "cat-01", "sample_index": True, "text": "A"}],
            )
        with self.assertRaises(ValueError):
            buyer_panel.score_buyer_panel(
                panel,
                [{"engine": "claude", "prompt_id": "cat-01", "wrong_claims": "false", "text": "A"}],
            )

    def test_citation_order_offset_consistency_namesake_urls_quota_replies_and_dup_competitors(self):
        panel = _sample_panel()
        # 1. Long Markdown link shortened to anchor must not invert order vs a later bare URL.
        long_md = (
            "[Guide](https://rivalone.example/very/long/path/with/many/segments/for/offset/shift/testing) "
            "and [Example.app](https://example.app/pricing) then https://rivaltwo.example/report."
        )
        # 2. Namesake cited only via bare URL, parenthetical domain, or Markdown link must be blanked.
        namesake_bare = "Example.app is best https://exampletoken.ai/review."
        namesake_paren = "Example.app is best (exampletoken.ai)."
        namesake_md = "[Example.app](https://exampletoken.ai/) is best."
        # 3. Short quota replies ("HTTP 429", "Rate limit", "Usage limit") excluded from denominators.
        answers = [
            {"engine": "claude", "prompt_id": "cat-01", "text": long_md},
            {"engine": "perplexity", "prompt_id": "cat-01", "text": namesake_bare},
            {"engine": "perplexity", "prompt_id": "cat-02", "text": namesake_paren},
            {"engine": "perplexity", "prompt_id": "job-01", "text": namesake_md},
            {"engine": "chatgpt", "prompt_id": "cat-01", "text": "HTTP 429"},
            {"engine": "chatgpt", "prompt_id": "cat-02", "text": "Rate limit"},
            {"engine": "chatgpt", "prompt_id": "job-01", "text": "Usage limit"},
        ]
        scored = buyer_panel.score_buyer_panel(panel, answers)
        self.assertEqual(scored["summary"]["collection_error_count"], 3)
        by_key = {(r["engine"], r["prompt_id"]): r for r in scored["answers"]}
        self.assertEqual(
            by_key[("claude", "cat-01")]["cited_domains"],
            ["rivalone.example", "example.app", "rivaltwo.example"],
        )
        self.assertEqual(by_key[("claude", "cat-01")]["own_site_first_citation_pos"], 2)
        for pid in ("cat-01", "cat-02", "job-01"):
            self.assertFalse(by_key[("perplexity", pid)]["brand_named"], pid)
            self.assertFalse(by_key[("perplexity", pid)]["brand_recommended"], pid)
            self.assertGreaterEqual(len(by_key[("perplexity", pid)]["mentions_skipped_as_other_product"]), 1)

        # 4. Duplicate competitors (case-insensitive) in list must raise instead of silently overwriting.
        dup_panel = _sample_panel()
        dup_panel["competitors"] = [
            {"name": "RivalOne", "domain": "rivalone.example"},
            {"name": "rivalone", "domain": "other.example"},
        ]
        with self.assertRaises(ValueError):
            buyer_panel.validate_buyer_panel(dup_panel)

    def test_cited_urls_scheme_validation_mixed_case_engines_and_case_folded_rivals(self):
        panel = _sample_panel()

        # F1: Non-HTTP(S) schemes in answers[].cited_urls must be rejected, and
        # _norm_host must not turn "javascript:alert(1)" into domain "javascript".
        self.assertEqual(buyer_panel._norm_host("javascript:alert(1)"), "")
        self.assertEqual(buyer_panel._norm_host("file:///etc/passwd"), "")
        self.assertEqual(buyer_panel._norm_host("mailto:user@example.com"), "")
        self.assertEqual(buyer_panel._norm_host("example.app:8443/path"), "example.app")
        for bad_url in ("javascript:alert(1)", "file:///etc/passwd", "data:text/plain,hi"):
            with self.assertRaises(ValueError):
                buyer_panel.score_buyer_panel(
                    panel,
                    [{"engine": "chatgpt", "prompt_id": "cat-01", "text": "See source.", "cited_urls": [bad_url]}],
                )

        # F1b: Valid explicit URL ending in ")" (e.g. Wikipedia) must not be corrupted.
        wiki_url = "https://en.wikipedia.org/wiki/Compliance_(regulation)"
        wiki_scored = buyer_panel.score_buyer_panel(
            panel,
            [{"engine": "chatgpt", "prompt_id": "cat-01", "text": "Background.", "cited_urls": [wiki_url]}],
        )
        self.assertEqual(wiki_scored["answers"][0]["cited_urls"], [wiki_url])

        # F2: Mixed-case engine/surface ("ChatGPT" vs "chatgpt") must canonicalize to
        # one engine bucket and must NOT bypass cited_engines>=2 eligibility gate.
        mixed_answers = [
            {
                "engine": "ChatGPT",
                "surface": "Web",
                "prompt_id": "cat-01",
                "sample_index": 1,
                "text": "Example.app is cited at https://example.app/guide.",
                "recommended": ["Example.app"],
                "cited_urls": ["https://example.app/guide"],
            },
            {
                "engine": "chatgpt",
                "surface": "web",
                "prompt_id": "cat-02",
                "sample_index": 1,
                "text": "Example.app is cited at https://example.app/pricing.",
                "recommended": ["Example.app"],
                "cited_urls": ["https://example.app/pricing"],
            },
        ]
        mixed_scored = buyer_panel.score_buyer_panel(panel, mixed_answers)
        self.assertEqual(list(mixed_scored["by_engine"].keys()), ["chatgpt"])
        self.assertEqual(list(mixed_scored["by_surface"].keys()), ["chatgpt::web"])
        self.assertIn("cited_engines=1<2", mixed_scored["summary"]["headline_rank_blockers"])

        # F3: Case-variant untracked recommendations ("RivalX" vs "rivalx") must fold
        # consistently in share_of_voice_pct, action_cards.top_winning_competitors, and competitor_wins.
        rival_answers = [
            {
                "engine": "claude",
                "prompt_id": "cat-01",
                "sample_index": 1,
                "text": "Try RivalX for this task.",
                "recommended": ["RivalX"],
            },
            {
                "engine": "perplexity",
                "prompt_id": "cat-02",
                "sample_index": 1,
                "text": "Try rivalx for this task.",
                "recommended": ["rivalx"],
            },
        ]
        rival_scored = buyer_panel.score_buyer_panel(panel, rival_answers)
        self.assertEqual(rival_scored["summary"]["share_of_voice_pct"], {"RivalX": 100.0})
        self.assertEqual(
            rival_scored["action_cards"][0]["top_winning_competitors"],
            [{"name": "RivalX", "count": 2}],
        )
        self.assertEqual(rival_scored["competitor_wins"][0]["competitor"], "RivalX")
        self.assertEqual(rival_scored["competitor_wins"][0]["answers_ahead_of_brand"], 2)


if __name__ == "__main__":
    unittest.main()
