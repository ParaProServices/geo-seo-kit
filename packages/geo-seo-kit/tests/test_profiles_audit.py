"""Unit tests for profiles_audit.py (cross-directory entity/profile consistency audit)."""

from __future__ import annotations

import argparse
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parapro_aeo import network, profiles_audit


CANONICAL_ENTITY = {
    "brand": "AtlasLegal",
    "domain": "https://www.atlaslegal.invalid",
    "canonical_description": (
        "AtlasLegal is an Oklahoma legal document preparation platform priced at $499 "
        "and is not a law firm. Public records access follows 51 O.S. § 24A.1."
    ),
    "required_terms": ["not a law firm", "$499", "Oklahoma"],
    "forbidden_terms": ["law firm", "legal advice", "free legal representation"],
    "namesake_confusion_terms": ["Atlas Legal Staffing LLC", "Atlas Logistics"],
    "identifiers": {
        "sos_filing": "3512345678",
        "ora_statute": "51 O.S. § 24A.1",
    },
}


class ProfilesAuditOfflineTests(unittest.TestCase):
    def test_offline_scoring_statuses_sorting_and_required_substring_protection(self):
        profiles = [
            # 1. CONSISTENT: exact copy, domain linked, identifiers present, "not a law firm" must NOT trigger forbidden "law firm"
            {
                "platform": "LinkedIn",
                "url": "https://linkedin.com/company/atlaslegal",
                "title": "AtlasLegal | Official Profile",
                "description": CANONICAL_ENTITY["canonical_description"],
                "text": "Visit https://atlaslegal.invalid for details. Filing ID 3512345678.",
            },
            # 2. DRIFT: missing required terms, contains standalone forbidden "law firm" & "legal advice"
            {
                "platform": "Crunchbase",
                "url": "https://crunchbase.com/organization/atlaslegal",
                "title": "AtlasLegal",
                "description": "AtlasLegal is a full-service law firm giving legal advice nationwide.",
                "text": "Pricing starts at $1999.",
            },
            # 3. CONFUSED: namesake confusion hit
            {
                "platform": "G2",
                "url": "https://g2.com/products/atlaslegal",
                "title": "AtlasLegal Reviews",
                "description": "AtlasLegal is also known as Atlas Legal Staffing LLC for warehouse recruiting.",
                "text": "Learn more at atlaslegal.invalid.",
            },
            # 4. UNREACHABLE: empty / 404
            {
                "platform": "Yelp",
                "url": "https://yelp.com/biz/atlaslegal",
                "title": "",
                "description": "",
                "text": "",
                "status_code": 404,
            },
        ]

        with patch.object(network, "fetch") as mock_fetch:
            report = profiles_audit.audit_entity_profiles(CANONICAL_ENTITY, profiles, fetch_live=False)
            mock_fetch.assert_not_called()

        self.assertFalse(report["ok"])
        self.assertEqual(report["mode"], "offline")
        self.assertEqual(report["brand"], "AtlasLegal")
        self.assertEqual(report["domain"], "atlaslegal.invalid")

        summary = report["summary"]
        self.assertEqual(summary["total_profiles"], 4)
        self.assertEqual(summary["consistent_count"], 1)
        self.assertEqual(summary["drift_count"], 1)
        self.assertEqual(summary["confused_count"], 1)
        self.assertEqual(summary["unreachable_count"], 1)
        self.assertEqual(summary["domain_linked_count"], 2)
        self.assertEqual(summary["profiles_with_forbidden_terms"], 1)
        self.assertEqual(summary["profiles_with_namesake_confusion"], 1)

        # Sorted worst-first (consistency_score ascending)
        scores = [p["consistency_score"] for p in report["profiles"]]
        self.assertEqual(scores, sorted(scores))

        by_plat = {p["platform"]: p for p in report["profiles"]}

        li = by_plat["LinkedIn"]
        self.assertEqual(li["status"], "CONSISTENT")
        self.assertEqual(li["consistency_score"], 100.0)
        self.assertEqual(li["token_similarity_pct"], 100.0)
        self.assertTrue(li["domain_linked"])
        self.assertEqual(li["missing_required_terms"], [])
        self.assertEqual(li["forbidden_terms_found"], [])
        self.assertEqual(li["namesake_confusion_hits"], [])
        self.assertEqual(li["missing_identifiers"], [])

        cb = by_plat["Crunchbase"]
        self.assertEqual(cb["status"], "DRIFT")
        self.assertFalse(cb["domain_linked"])
        self.assertEqual(cb["missing_required_terms"], ["not a law firm", "$499", "Oklahoma"])
        self.assertEqual(cb["forbidden_terms_found"], ["law firm", "legal advice"])

        g2 = by_plat["G2"]
        self.assertEqual(g2["status"], "CONFUSED")
        self.assertTrue(g2["domain_linked"])
        self.assertEqual(g2["namesake_confusion_hits"], ["Atlas Legal Staffing LLC"])

        yelp = by_plat["Yelp"]
        self.assertEqual(yelp["status"], "UNREACHABLE")
        self.assertEqual(yelp["consistency_score"], 0.0)

        rec = report["recommended_canonical_copy"]
        self.assertEqual(rec["brand"], "AtlasLegal")
        self.assertIn("3512345678", rec["paste_ready_paragraph"])
        self.assertIn("https://atlaslegal.invalid", rec["paste_ready_paragraph"])

        md_text = profiles_audit.render_profiles_audit_markdown(report)
        self.assertIn("# Cross-Directory Entity Profile Consistency Audit: AtlasLegal", md_text)
        self.assertIn("**CONFUSED**", md_text)
        self.assertIn("## Recommended Canonical Copy", md_text)

    def test_forbidden_term_flagged_when_second_occurrence_outside_required_phrase(self):
        profiles = [
            {
                "platform": "DirectoryX",
                "url": "https://dir.invalid/atlas",
                "title": "AtlasLegal",
                "description": CANONICAL_ENTITY["canonical_description"],
                "text": "AtlasLegal is not a law firm, though reviewers call it a boutique law firm. atlaslegal.invalid",
            }
        ]
        report = profiles_audit.audit_entity_profiles(CANONICAL_ENTITY, profiles, fetch_live=False)
        p = report["profiles"][0]
        self.assertEqual(p["forbidden_terms_found"], ["law firm"])
        self.assertEqual(p["status"], "DRIFT")


class ProfilesAuditLiveAndSecurityTests(unittest.TestCase):
    def test_live_fetch_populates_missing_text_and_description_via_network_fetch(self):
        html = (
            "<html><head>"
            "<title>AtlasLegal — Official Directory</title>"
            f'<meta name="description" content="{CANONICAL_ENTITY["canonical_description"]}">'
            "<script>var fake = 'Atlas Logistics';</script>"
            "</head><body>"
            '<p>Filing 3512345678. <a href="https://atlaslegal.invalid/about">Website</a></p>'
            "</body></html>"
        )
        live_resp = network.Response(
            url="https://directory.example.org/atlaslegal",
            body=html,
            hops=[{"url": "https://directory.example.org/atlaslegal", "status": 200}],
        )
        profiles = [
            {
                "platform": "DirectoryOrg",
                "url": "https://directory.example.org/atlaslegal",
                "title": "",
                "description": "",
                "text": "",
            }
        ]
        with patch.object(network, "fetch", return_value=live_resp) as mock_fetch:
            report = profiles_audit.audit_entity_profiles(CANONICAL_ENTITY, profiles, fetch_live=True, timeout_s=7.0)
            mock_fetch.assert_called_once_with("https://directory.example.org/atlaslegal", timeout=7.0)

        self.assertTrue(report["ok"])
        p = report["profiles"][0]
        self.assertEqual(p["status"], "CONSISTENT")
        self.assertTrue(p["fetched_live"])
        self.assertTrue(p["domain_linked"])
        # Script tag content "Atlas Logistics" must NOT be treated as visible text!
        self.assertEqual(p["namesake_confusion_hits"], [])
        self.assertEqual(p["consistency_score"], 100.0)

    def test_live_fetch_ssrf_blocks_allow_private_and_loopback(self):
        with self.assertRaises(ValueError):
            profiles_audit.audit_entity_profiles(
                CANONICAL_ENTITY,
                [{"platform": "Local", "url": "http://127.0.0.1/profile"}],
                fetch_live=True,
                allow_private=True,
            )

        with patch.object(socket, "getaddrinfo") as dns_mock:
            report = profiles_audit.audit_entity_profiles(
                CANONICAL_ENTITY,
                [{"platform": "Local", "url": "http://127.0.0.1/profile"}],
                fetch_live=True,
            )
            dns_mock.assert_not_called()
        self.assertEqual(report["profiles"][0]["status"], "UNREACHABLE")

    def test_cli_configure_and_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entity_path = root / "entity.json"
            entity_path.write_text(json.dumps(CANONICAL_ENTITY), encoding="utf-8")
            profiles_path = root / "profiles.json"
            profiles_path.write_text(
                json.dumps(
                    [
                        {
                            "platform": "Crunchbase",
                            "url": "https://crunchbase.com/organization/atlaslegal",
                            "title": "AtlasLegal",
                            "description": "Outdated bio without pricing or disclaimer.",
                            "text": "",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            out_json = root / "out.json"
            out_md = root / "out.md"

            parser = argparse.ArgumentParser()
            profiles_audit.configure(parser)
            args = parser.parse_args(
                [
                    "--entity",
                    str(entity_path),
                    "--profiles",
                    str(profiles_path),
                    "--fail-on-drift",
                    "--json-out",
                    str(out_json),
                    "--md-out",
                    str(out_md),
                ]
            )
            rc = profiles_audit.run(args)
            self.assertEqual(rc, 1)
            payload = json.loads(out_json.read_text("utf-8"))
            self.assertEqual(payload["summary"]["drift_count"], 1)
            self.assertIn("Cross-Directory Entity Profile Consistency Audit", out_md.read_text("utf-8"))

    def test_namesake_disambiguation_protection_bool_status_and_malformed_url(self):
        entity = {
            "brand": "PleaBench.com",
            "domain": "pleabench.com",
            "canonical_description": (
                "PleaBench.com publishes a $0 CC BY 4.0 open benchmark and is distinct from PlainBench.com."
            ),
            "required_terms": ["distinct from PlainBench.com", "CC BY 4.0"],
            "forbidden_terms": ["law firm"],
            "namesake_confusion_terms": ["PlainBench.com"],
        }
        profiles = [
            {
                "platform": "GitHub",
                "url": "https://github.com/pleabench",
                "description": (
                    "PleaBench.com publishes a $0 CC BY 4.0 open benchmark and is distinct from PlainBench.com."
                ),
                "text": "Official site: https://pleabench.com",
                "status_code": True,  # bool must be ignored, not treated as int 1
            },
            {
                "platform": "ConfusedDir",
                "url": "http://[::1/bad",
                "description": "PleaBench (PlainBench.com) offers enterprise analytics.",
                "text": "Visit https://pleabench.com",
            },
        ]
        report = profiles_audit.audit_entity_profiles(entity, profiles, fetch_live=False)
        by_plat = {p["platform"]: p for p in report["profiles"]}
        self.assertEqual(by_plat["GitHub"]["status"], "CONSISTENT")
        self.assertEqual(by_plat["GitHub"]["namesake_confusion_hits"], [])
        self.assertIsNone(by_plat["GitHub"]["status_code"])
        self.assertEqual(by_plat["ConfusedDir"]["status"], "CONFUSED")
        self.assertEqual(by_plat["ConfusedDir"]["namesake_confusion_hits"], ["PlainBench.com"])

    def test_m5_contrast_clause_without_comma_flags_confused_profile(self):
        entity = {
            "brand": "PleaBench.com",
            "domain": "pleabench.com",
            "canonical_description": "PleaBench.com publishes historical Oklahoma plea benchmarks.",
            "required_terms": ["not a law firm"],
            "forbidden_terms": ["law firm"],
            "namesake_confusion_terms": ["PlainBench.com"],
        }
        profiles = [
            {
                "platform": "DirectoryNoComma",
                "url": "https://dir.invalid/pleabench",
                "description": "PleaBench.com is not a law firm but is affiliated with PlainBench.com.",
                "text": "Official site: https://pleabench.com",
            }
        ]
        report = profiles_audit.audit_entity_profiles(entity, profiles, fetch_live=False)
        p = report["profiles"][0]
        self.assertEqual(p["status"], "CONFUSED")
        self.assertEqual(p["namesake_confusion_hits"], ["PlainBench.com"])


if __name__ == "__main__":
    unittest.main()
