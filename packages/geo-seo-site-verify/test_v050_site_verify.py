"""Unit tests for geo-seo-site-verify v0.5.0 upgrades."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import time
import unittest
from unittest.mock import MagicMock, patch
import zlib

import aeo_site_setup_verifier as v

HOST = "example.invalid"
ROOT = "https://" + HOST
SEED = ROOT + "/"
ROBOTS = ROOT + "/robots.txt"


def plain(body: str, url: str = ROOT + "/file.txt", **extra) -> v.Response:
    return v.Response(url, 200, body.encode("utf-8"), "text/plain", **extra)


def html(body: str, url: str = SEED, **extra) -> v.Response:
    return v.Response(url, 200, body.encode("utf-8"), "text/html", **extra)


class SiteVerifyV050Tests(unittest.TestCase):
    def test_expanded_ai_bots_list(self):
        expected_new = {
            "Google-GeminiNotebook",
            "Applebot-Extended",
            "Meta-ExternalFetcher",
            "DuckAssistBot",
            "Claude-Code",
            "Claude-Agent",
            "OAI-AdsBot",
            "Amzn-SearchBot",
            "Amzn-User",
            "__usage_ai-training",
        }
        self.assertTrue(expected_new.issubset(set(v.AI_BOTS)))

    def test_agent_skills_rfc_v020_schema_and_sha256_verification(self):
        skill_bytes = b"# Audit Skill\nRun deterministic checks.\n"
        good_digest = "sha256:" + hashlib.sha256(skill_bytes).hexdigest()
        bad_digest = "sha256:" + ("0" * 64)

        valid_index = {
            "$schema": "https://schemas.agentskills.io/discovery/0.2.0/schema.json",
            "skills": [
                {
                    "name": "audit-skill",
                    "type": "skill-md",
                    "description": "Audit skill instructions",
                    "url": "/skills/audit/SKILL.md",
                    "digest": good_digest,
                }
            ],
        }
        page_html = (
            "<html><head><title>Home</title>"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<link rel="canonical" href="{SEED}"></head>'
            "<body><h1>Home</h1><p>Public page content.</p></body></html>"
        )
        base_routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(page_html, SEED),
            ROOT + "/llms.txt": plain("# Example\n- [Skill](/skills/audit/SKILL.md)\n", ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
            ROOT + "/index.md": plain("# Home\n", ROOT + "/index.md"),
            ROOT + "/.well-known/agent-skills/index.json": v.Response(
                ROOT + "/.well-known/agent-skills/index.json",
                200,
                json.dumps(valid_index).encode("utf-8"),
                "application/json",
            ),
            ROOT + "/skills/audit/SKILL.md": v.Response(
                ROOT + "/skills/audit/SKILL.md", 200, skill_bytes, "text/markdown"
            ),
            ROOT + "/.well-known/api-catalog": v.Response(ROOT + "/.well-known/api-catalog", 404),
            ROOT + "/.well-known/mcp.json": v.Response(ROOT + "/.well-known/mcp.json", 404),
            **{ROOT + p: v.Response(ROOT + p, 404) for p in v.AGENT_GUESS_PATHS},
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: base_routes[url]), patch.object(v.time, "sleep"):
            rep_ok = v.verify_setup(SEED, dns_fixtures={}, check_agent_ready=True)
        sv = rep_ok["agent_readiness"]["agent_skills_verification"]
        self.assertTrue(sv["valid_schema"])
        self.assertEqual(sv["digest_verified"], 1)
        self.assertEqual(sv["digest_mismatches"], [])
        codes_ok = {f["code"] for f in rep_ok["findings"]}
        self.assertNotIn("agent_skills_schema_invalid", codes_ok)
        self.assertNotIn("agent_skills_digest_mismatch", codes_ok)

        # Invalid schema + mismatched digest
        bad_index = {
            "$schema": "https://schemas.agentskills.io/discovery/0.1.0/schema.json",
            "skills": [
                {
                    "name": "bad-type-skill",
                    "type": "invalid-type",
                    "description": "Bad type",
                    "url": "/skills/audit/SKILL.md",
                    "digest": good_digest,
                },
                {
                    "name": "tampered-skill",
                    "type": "skill-md",
                    "description": "Tampered digest",
                    "url": "/skills/audit/SKILL.md",
                    "digest": bad_digest,
                },
            ],
        }
        bad_routes = {
            **base_routes,
            ROOT + "/.well-known/agent-skills/index.json": v.Response(
                ROOT + "/.well-known/agent-skills/index.json",
                200,
                json.dumps(bad_index).encode("utf-8"),
                "application/json",
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: bad_routes[url]), patch.object(v.time, "sleep"):
            rep_bad = v.verify_setup(SEED, dns_fixtures={}, check_agent_ready=True)
        codes_bad = {f["code"] for f in rep_bad["findings"]}
        self.assertIn("agent_skills_schema_invalid", codes_bad)
        self.assertIn("agent_skills_digest_mismatch", codes_bad)

    def test_llms_txt_structure_and_linked_md_checks_bounded(self):
        md_lines = [f"- [Doc {i}](/docs/doc-{i}.md)" for i in range(20)]
        llms_body = "# Docs Hub\n\n" + "\n".join(md_lines) + "\n"
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Hello world.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain(llms_body, ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
        }
        for i in range(20):
            u = f"{ROOT}/docs/doc-{i}.md"
            if i == 1:
                routes[u] = v.Response(u, 404)
            elif i == 2:
                routes[u] = v.Response(
                    u,
                    200,
                    b"# Secret\n",
                    "text/markdown",
                    x_robots_tag="noindex",
                    x_robots_headers=("noindex",),
                )
            else:
                routes[u] = v.Response(u, 200, f"# Doc {i}\n".encode("utf-8"), "text/markdown")

        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes[url]), patch.object(v.time, "sleep"):
            rep = v.verify_setup(SEED, dns_fixtures={})

        md_check = rep["llms.txt"]["md_links_check"]
        self.assertEqual(md_check["checked"], 15)  # strict <= 15 cap
        self.assertTrue(md_check["truncated"])
        self.assertEqual(len(md_check["broken_links"]), 1)
        self.assertEqual(len(md_check["noindex_links"]), 1)
        codes = {f["code"] for f in rep["findings"]}
        self.assertIn("llms_txt_broken_md_link", codes)
        self.assertIn("llms_txt_noindex_md_link", codes)
        self.assertNotIn("llms_txt_structure_invalid", codes)

    def test_opt_in_ai_reachability_ua_matrix_probe(self):
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Hello world.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain("# Home\n- [Home](/)\n", ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
        }

        def fake_get_once(url, **kw):
            ua = kw.get("user_agent") or ""
            if url == SEED and "OAI-SearchBot" in ua:
                return v.Response(SEED, 403)
            if url == SEED and "PerplexityBot" in ua:
                return v.Response(SEED, 429)
            return routes[url]

        with (
            patch.object(v, "get_once", side_effect=fake_get_once),
            patch.object(v.time, "sleep"),
            patch.object(v, "dns_report", return_value={}),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            rc = v.main(["verify-setup", SEED, "--check-ai-reachability", "--strict"])
        self.assertEqual(rc, 1)
        rep = json.loads(out.getvalue())
        self.assertTrue(rep["ai_reachability"]["checked"])
        self.assertEqual(set(rep["ai_reachability"]["blocked_bots"]), {"OAI-SearchBot", "PerplexityBot"})
        blocked_findings = [f for f in rep["findings"] if f["code"] == "ai_bot_edge_blocked"]
        self.assertEqual({f["bot"] for f in blocked_findings}, {"OAI-SearchBot", "PerplexityBot"})

    def test_bounded_gzip_deflate_and_zip_bomb_protection(self):
        raw_payload = b"<html><body><h1>Compressed Page</h1></body></html>"

        def _fake_resp(data: bytes, enc: str):
            stream = io.BytesIO(data)
            resp = MagicMock()
            resp.status = 200
            resp.length = len(data)

            def _read1(n=-1):
                chunk = stream.read(n)
                resp.length = max(0, resp.length - len(chunk))
                return chunk

            resp.read1.side_effect = _read1
            return resp

        # 1. Valid gzip
        gz_bytes = gzip.compress(raw_payload)
        body, err = v._read_bounded_body(_fake_resp(gz_bytes, "gzip"), MagicMock(), None, "gzip")
        self.assertEqual(err, "")
        self.assertEqual(body, raw_payload)

        # 2. Valid zlib deflate
        def_bytes = zlib.compress(raw_payload)
        body2, err2 = v._read_bounded_body(_fake_resp(def_bytes, "deflate"), MagicMock(), None, "deflate")
        self.assertEqual(err2, "")
        self.assertEqual(body2, raw_payload)

        # 3. Valid raw RFC 1951 deflate (no zlib header)
        co = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_def = co.compress(raw_payload) + co.flush()
        body3, err3 = v._read_bounded_body(_fake_resp(raw_def, "deflate"), MagicMock(), None, "deflate")
        self.assertEqual(err3, "")
        self.assertEqual(body3, raw_payload)

        # 4. Zip-bomb exceeding MAX_BYTES is rejected cleanly without decompressing unboundedly
        bomb_plain = b"A" * (v.MAX_BYTES + 100_000)
        bomb_gz = gzip.compress(bomb_plain)
        self.assertLess(len(bomb_gz), 50_000)  # tiny compressed size, huge expanded size
        body4, err4 = v._read_bounded_body(_fake_resp(bomb_gz, "gzip"), MagicMock(), None, "gzip")
        self.assertEqual(err4, "body too large")
        self.assertEqual(body4, b"")

        # 5. Corrupt compressed stream
        body5, err5 = v._read_bounded_body(_fake_resp(b"not-valid-gzip", "gzip"), MagicMock(), None, "gzip")
        self.assertEqual(err5, "invalid compressed body")
        self.assertEqual(body5, b"")

    def test_reciprocal_hreflang_and_bing_noarchive_ai_grounding(self):
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                "<html><head><title>EN Home</title>"
                '<meta name="viewport" content="width=device-width">'
                '<meta name="bingbot" content="noarchive, ai-grounding: no">'
                f'<link rel="canonical" href="{SEED}">'
                f'<link rel="alternate" hreflang="es" href="{ROOT}/es">'
                f'<link rel="alternate" hreflang="fr" href="{ROOT}/fr">'
                "</head><body><h1>Home</h1><p>English content.</p></body></html>",
                SEED,
            ),
            # /es links back to SEED (reciprocal -> OK)
            ROOT + "/es": html(
                "<html><head><title>ES Home</title>"
                '<meta name="viewport" content="width=device-width">'
                f'<link rel="canonical" href="{ROOT}/es">'
                f'<link rel="alternate" hreflang="en" href="{SEED}">'
                "</head><body><h1>Inicio</h1><p>Contenido en espanol.</p></body></html>",
                ROOT + "/es",
            ),
            # /fr does NOT link back to SEED (non-reciprocal -> flagged!)
            ROOT + "/fr": html(
                "<html><head><title>FR Home</title>"
                '<meta name="viewport" content="width=device-width">'
                f'<link rel="canonical" href="{ROOT}/fr">'
                "</head><body><h1>Accueil</h1><p>Contenu francais.</p></body></html>",
                ROOT + "/fr",
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes[url]), patch.object(v.time, "sleep"):
            rep = v.crawl(SEED, max_pages=5, max_depth=1)

        non_recip = rep["non_reciprocal_hreflang"]
        self.assertEqual(len(non_recip), 1)
        self.assertEqual(non_recip[0]["target"], ROOT + "/fr")
        self.assertEqual(non_recip[0]["source"], SEED)
        self.assertEqual(non_recip[0]["hreflang"], "fr")

        codes = {f["code"] for f in rep["findings"]}
        self.assertIn("hreflang_missing_return_link", codes)
        self.assertIn("bing_noarchive_deprecation", codes)
        self.assertIn("bing_ai_grounding_blocked", codes)

    def test_b3_ai_reachability_429_does_not_abort_remaining_probes_or_llms_txt(self):
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain("# Home\n- [Guide](/guide.md)\n", ROOT + "/llms.txt"),
            ROOT + "/guide.md": v.Response(ROOT + "/guide.md", 200, b"# Guide\n", "text/markdown"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
        }

        def fake_get_once(url, **kw):
            ua = kw.get("user_agent") or ""
            if url == SEED and "OAI-SearchBot" in ua:
                return v.Response(SEED, 429)
            return routes[url]

        with patch.object(v, "get_once", side_effect=fake_get_once), patch.object(v.time, "sleep"):
            rep = v.verify_setup(SEED, dns_fixtures={}, check_ai_reachability=True)

        reach = rep["ai_reachability"]
        self.assertTrue(reach["checked"])
        # All 4 UA probes must execute even though OAI-SearchBot got 429
        self.assertEqual(set(reach["probes"].keys()), {"OAI-SearchBot", "Claude-SearchBot", "PerplexityBot", "Googlebot"})
        self.assertEqual(reach["blocked_bots"], ["OAI-SearchBot"])
        # llms.txt and sitemap must NOT fail with server backoff
        self.assertEqual(rep["llms.txt"]["status"], 200)
        self.assertIsNone(rep["llms.txt"].get("error"))
        self.assertEqual(rep["sitemap"]["status"], 200)

    def test_b5_ai_grounding_and_ai_training_headers_do_not_bypass_noindex(self):
        self.assertTrue(v._has_noindex(["ai-grounding: no, noindex"], is_header=True))
        self.assertTrue(v._has_noindex(["ai-training: no, noindex"], is_header=True))
        self.assertFalse(v._has_noindex(["ai-grounding: no, index"], is_header=True))

    def test_m7_truncated_chunked_gzip_and_deflate_rejected(self):
        def _fake_chunked_resp(data: bytes):
            stream = io.BytesIO(data)
            resp = MagicMock()
            resp.status = 200
            resp.length = None  # chunked transfer encoding
            resp.read1.side_effect = lambda n=-1: stream.read(n)
            return resp

        valid_gz = gzip.compress(b"Hello world! " * 100)
        body_gz, err_gz = v._read_bounded_body(_fake_chunked_resp(valid_gz[:-12]), MagicMock(), None, "gzip")
        self.assertEqual(body_gz, b"")
        self.assertEqual(err_gz, "truncated body")

        valid_zlib = zlib.compress(b"Hello world! " * 100)
        body_zl, err_zl = v._read_bounded_body(_fake_chunked_resp(valid_zlib[:-8]), MagicMock(), None, "deflate")
        self.assertEqual(body_zl, b"")
        self.assertEqual(err_zl, "truncated body")

    def test_dogfood2_llms_txt_md_mirror_with_noindex_and_canonical_link_is_allowed(self):
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain(
                "# Docs\n- [Good Mirror](/guide.md)\n- [Bare Noindex Mirror](/bare.md)\n",
                ROOT + "/llms.txt",
            ),
            ROOT + "/guide.md": v.Response(
                ROOT + "/guide.md",
                200,
                b"# Guide\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
                link_header=True,
                link_headers=(f'<{ROOT}/guide>; rel="canonical"',),
            ),
            ROOT + "/bare.md": v.Response(
                ROOT + "/bare.md",
                200,
                b"# Bare\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
            ),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes[url]), patch.object(v.time, "sleep"):
            rep = v.verify_setup(SEED, dns_fixtures={})

        md_check = rep["llms.txt"]["md_links_check"]
        self.assertEqual(md_check["checked"], 2)
        self.assertEqual(md_check["ok_count"], 1)
        self.assertEqual([item["url"] for item in md_check["noindex_links"]], [ROOT + "/bare.md"])
        ni_findings = [f for f in rep["findings"] if f["code"] == "llms_txt_noindex_md_link"]
        self.assertEqual([f["url"] for f in ni_findings], [ROOT + "/bare.md"])

    def test_n3_n5_agent_skills_strict_lowercase_digest_and_no_untrusted_reflection(self):
        skill_bytes = b"# Skill\nDeterministic check.\n"
        upper_digest = "sha256:" + hashlib.sha256(skill_bytes).hexdigest().upper()
        huge_untrusted = "X" * 5000
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain("# Home\n- [Home](/)\n", ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
            ROOT + "/index.md": plain("# Home\n", ROOT + "/index.md"),
            ROOT + "/skills/audit/SKILL.md": v.Response(
                ROOT + "/skills/audit/SKILL.md", 200, skill_bytes, "text/markdown"
            ),
            ROOT + "/.well-known/api-catalog": v.Response(ROOT + "/.well-known/api-catalog", 404),
            ROOT + "/.well-known/mcp.json": v.Response(ROOT + "/.well-known/mcp.json", 404),
            **{ROOT + p: v.Response(ROOT + p, 404) for p in v.AGENT_GUESS_PATHS},
        }
        # Strict RFC v0.2.0 conformance (M23): uppercase hex digest MUST be rejected
        upper_index = {
            "$schema": v.AGENT_SKILLS_SCHEMA_V020,
            "skills": [
                {
                    "name": "audit-skill",
                    "type": "skill-md",
                    "description": "Audit skill",
                    "url": "/skills/audit/SKILL.md",
                    "digest": upper_digest,
                }
            ],
        }
        routes_upper = {
            **routes,
            ROOT + "/.well-known/agent-skills/index.json": v.Response(
                ROOT + "/.well-known/agent-skills/index.json", 200, json.dumps(upper_index).encode("utf-8"), "application/json"
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes_upper[url]), patch.object(v.time, "sleep"):
            rep_upper = v.verify_setup(SEED, dns_fixtures={}, check_agent_ready=True)
        sv_upper = rep_upper["agent_readiness"]["agent_skills_verification"]
        self.assertFalse(sv_upper["valid_schema"])
        self.assertEqual(sv_upper["digest_verified"], 0)
        self.assertTrue(any("digest" in err for err in sv_upper["schema_errors"]))
        self.assertIn("agent_skills_schema_invalid", {f["code"] for f in rep_upper["findings"]})

        # Malicious huge untrusted strings must NOT be reflected in schema_errors
        bad_index = {
            "$schema": huge_untrusted,
            "skills": [
                {
                    "name": "evil",
                    "type": huge_untrusted,
                    "description": "d",
                    "url": "/skills/audit/SKILL.md",
                    "digest": huge_untrusted,
                }
            ],
        }
        routes_bad = {
            **routes,
            ROOT + "/.well-known/agent-skills/index.json": v.Response(
                ROOT + "/.well-known/agent-skills/index.json", 200, json.dumps(bad_index).encode("utf-8"), "application/json"
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes_bad[url]), patch.object(v.time, "sleep"):
            rep_bad = v.verify_setup(SEED, dns_fixtures={}, check_agent_ready=True)
        errs = rep_bad["agent_readiness"]["agent_skills_verification"]["schema_errors"]
        self.assertGreaterEqual(len(errs), 3)
        for err in errs:
            self.assertNotIn("XXXX", err)
            self.assertLess(len(err), 300)

    def test_m21_m22_bing_ai_directives_scope_isolation_and_disallowextended(self):
        # M21: Googlebot / non-Bing scopes must NEVER trigger Bing findings
        self.assertEqual(
            v._extract_bing_ai_directives("Googlebot: noarchive, ai-grounding:disallow", is_header=True),
            (False, None),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("GPTBot: noarchive, ai-grounding:disallow", is_header=True),
            (False, None),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("Googlebot: max-snippet:-1, ai-grounding:disallow", is_header=True),
            (False, None),
        )

        # M22: Comma-delimited X-Robots-Tag tracks active scope across segments and distinguishes param directives
        self.assertEqual(
            v._extract_bing_ai_directives("index, Bingbot: ai-grounding:disallow", is_header=True),
            (False, "disallow"),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("Googlebot: noarchive, Bingbot: ai-grounding:disallow, noarchive", is_header=True),
            (True, "disallow"),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("Bingbot: noarchive, Googlebot: ai-grounding:disallow", is_header=True),
            (True, None),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("index, Bingbot: ai-grounding:disallowextended", is_header=True),
            (False, "disallowextended"),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("max-snippet:-1, ai-grounding:disallowextended", is_header=True),
            (False, "disallowextended"),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("all: nocache", is_header=True),
            (True, None),
        )
        self.assertEqual(
            v._extract_bing_ai_directives("*: noarchive", is_header=True),
            (True, None),
        )

        # End-to-end: <meta name="googlebot" content="noarchive, ai-grounding:disallow"> must NOT trigger Bing findings
        routes_google_only = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                "<html><head><title>Home</title>"
                '<meta name="viewport" content="width=device-width">'
                '<meta name="googlebot" content="noarchive, ai-grounding:disallow">'
                f'<link rel="canonical" href="{SEED}"></head>'
                "<body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
                x_robots_tag="Googlebot: noarchive, ai-grounding:disallow",
                x_robots_headers=("Googlebot: noarchive, ai-grounding:disallow",),
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes_google_only[url]), patch.object(v.time, "sleep"):
            rep_google = v.crawl(SEED, max_pages=1, max_depth=0)
        codes_google = {f["code"] for f in rep_google["findings"]}
        self.assertNotIn("bing_noarchive_deprecation", codes_google)
        self.assertNotIn("bing_ai_grounding_blocked", codes_google)
        self.assertNotIn("bing_ai_grounding_restricted", codes_google)

        # End-to-end: disallowextended is classified separately from full disallow
        routes_restricted = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                "<html><head><title>Home</title>"
                '<meta name="viewport" content="width=device-width">'
                f'<link rel="canonical" href="{SEED}"></head>'
                "<body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
                x_robots_tag="index, Bingbot: ai-grounding:disallowextended",
                x_robots_headers=("index, Bingbot: ai-grounding:disallowextended",),
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes_restricted[url]), patch.object(v.time, "sleep"):
            rep_restricted = v.crawl(SEED, max_pages=1, max_depth=0)
        codes_restricted = {f["code"] for f in rep_restricted["findings"]}
        self.assertNotIn("bing_ai_grounding_blocked", codes_restricted)
        self.assertIn("bing_ai_grounding_restricted", codes_restricted)
        restricted_finding = next(f for f in rep_restricted["findings"] if f["code"] == "bing_ai_grounding_restricted")
        self.assertEqual(restricted_finding["value"], "disallowextended")
        self.assertEqual(restricted_finding["classification"], "restricted_grounding")

    def test_m23_agent_skills_v020_strict_rfc_conformance(self):
        from types import SimpleNamespace

        site = SimpleNamespace(
            root=ROOT,
            host=HOST,
            scheme="https",
            allow_private=False,
            stopped=True,
        )
        # Exact M23 reproduction: invalid name, >1024 description, uppercase hex digest
        bad_entry = {
            "name": "A B",
            "description": "x" * 1025,
            "type": "skill-md",
            "url": "/SKILL.md",
            "digest": "sha256:" + "A" * 64,
        }
        resp_bad = SimpleNamespace(
            body=json.dumps({"$schema": v.AGENT_SKILLS_SCHEMA_V020, "skills": [bad_entry]}).encode("utf-8")
        )
        res_bad = v._verify_agent_skills_v020(site, resp_bad)
        self.assertFalse(res_bad["valid_schema"])
        self.assertEqual(len(res_bad["schema_errors"]), 3)

        # Additional invalid name forms
        for bad_name in ("", "a" * 65, "-lead", "trail-", "double--hyphen", "Upper", "under_score"):
            entry = {
                "name": bad_name,
                "description": "Valid description",
                "type": "skill-md",
                "url": "/SKILL.md",
                "digest": "sha256:" + "a" * 64,
            }
            resp = SimpleNamespace(
                body=json.dumps({"$schema": v.AGENT_SKILLS_SCHEMA_V020, "skills": [entry]}).encode("utf-8")
            )
            self.assertFalse(v._verify_agent_skills_v020(site, resp)["valid_schema"], f"Expected invalid name: {bad_name!r}")

        # Boundary-valid RFC v0.2.0 entry (64-char name, 1024-char description, lowercase hex digest)
        good_entry = {
            "name": "a" * 31 + "-" + "b" * 32,
            "description": "x" * 1024,
            "type": "skill-md",
            "url": "/SKILL.md",
            "digest": "sha256:" + "0123456789abcdef" * 4,
        }
        resp_good = SimpleNamespace(
            body=json.dumps({"$schema": v.AGENT_SKILLS_SCHEMA_V020, "skills": [good_entry]}).encode("utf-8")
        )
        res_good = v._verify_agent_skills_v020(site, resp_good)
        self.assertTrue(res_good["valid_schema"])
        self.assertEqual(res_good["schema_errors"], [])

    def test_m24_llms_txt_noindex_md_not_exempted_by_non_html_canonical(self):
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain(
                "# Docs\n"
                "- [PDF Typed](/doc-pdf-type.md)\n"
                "- [PDF Ext](/doc-pdf-ext.md)\n"
                "- [JSON Typed](/doc-json-type.md)\n"
                "- [TXT Ext](/doc-txt-ext.md)\n"
                "- [HTML Typed](/doc-html-ok.md)\n",
                ROOT + "/llms.txt",
            ),
            ROOT + "/doc-pdf-type.md": v.Response(
                ROOT + "/doc-pdf-type.md",
                200,
                b"# Manual\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
                link_header=True,
                link_headers=('</doc.pdf>; rel="canonical"; type="application/pdf"',),
            ),
            ROOT + "/doc-pdf-ext.md": v.Response(
                ROOT + "/doc-pdf-ext.md",
                200,
                b"# Manual\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
                link_header=True,
                link_headers=('</doc.pdf>; rel="canonical"',),
            ),
            ROOT + "/doc-json-type.md": v.Response(
                ROOT + "/doc-json-type.md",
                200,
                b"# API\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
                link_header=True,
                link_headers=('</api/spec>; rel="canonical"; type="application/json"',),
            ),
            ROOT + "/doc-txt-ext.md": v.Response(
                ROOT + "/doc-txt-ext.md",
                200,
                b"# Notes\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
                link_header=True,
                link_headers=('</notes.txt>; rel="canonical"',),
            ),
            ROOT + "/doc-html-ok.md": v.Response(
                ROOT + "/doc-html-ok.md",
                200,
                b"# Guide\n",
                "text/markdown",
                x_robots_tag="noindex",
                x_robots_headers=("noindex",),
                link_header=True,
                link_headers=('</guide>; rel="canonical"; type="text/html"',),
            ),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes[url]), patch.object(v.time, "sleep"):
            rep = v.verify_setup(SEED, dns_fixtures={})

        md_check = rep["llms.txt"]["md_links_check"]
        self.assertEqual(md_check["checked"], 5)
        self.assertEqual(md_check["ok_count"], 1)
        self.assertEqual(
            {item["url"] for item in md_check["noindex_links"]},
            {
                ROOT + "/doc-pdf-type.md",
                ROOT + "/doc-pdf-ext.md",
                ROOT + "/doc-json-type.md",
                ROOT + "/doc-txt-ext.md",
            },
        )
        ni_urls = {f["url"] for f in rep["findings"] if f["code"] == "llms_txt_noindex_md_link"}
        self.assertNotIn(ROOT + "/doc-html-ok.md", ni_urls)
        self.assertIn(ROOT + "/doc-pdf-type.md", ni_urls)

    def test_m25_reciprocal_hreflang_redirect_alias_consistent_across_crawl_budgets(self):
        # Exact M25 reproduction: / links to /es (hreflang + <a>), /es -> 301 -> /spanish (no return link)
        routes_missing_return = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                "<html><head><title>Home</title>"
                '<meta name="viewport" content="width=device-width">'
                f'<link rel="canonical" href="{SEED}">'
                '<link rel="alternate" hreflang="es" href="/es">'
                '</head><body><h1>Home</h1><a href="/es">ES</a></body></html>',
                SEED,
            ),
            ROOT + "/es": v.Response(ROOT + "/es", 301, location="/spanish"),
            ROOT + "/spanish": html(
                "<html><head><title>Inicio</title>"
                '<meta name="viewport" content="width=device-width">'
                f'<link rel="canonical" href="{ROOT}/spanish">'
                "</head><body><h1>Inicio</h1><p>Sin enlace de retorno.</p></body></html>",
                ROOT + "/spanish",
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes_missing_return[url]), patch.object(v.time, "sleep"):
            rep_1 = v.crawl(SEED, max_pages=1, max_depth=1)
            rep_2 = v.crawl(SEED, max_pages=2, max_depth=1)

        self.assertEqual(len(rep_1["non_reciprocal_hreflang"]), 1)
        self.assertEqual(len(rep_2["non_reciprocal_hreflang"]), 1)
        self.assertEqual(rep_1["non_reciprocal_hreflang"], rep_2["non_reciprocal_hreflang"])
        self.assertIn("hreflang_missing_return_link", {f["code"] for f in rep_1["findings"]})
        self.assertIn("hreflang_missing_return_link", {f["code"] for f in rep_2["findings"]})

        # Positive reciprocal case: /spanish links back to SEED -> 0 missing under both max_pages=1 and max_pages=2
        routes_reciprocal = {
            **routes_missing_return,
            ROOT + "/spanish": html(
                "<html><head><title>Inicio</title>"
                '<meta name="viewport" content="width=device-width">'
                f'<link rel="canonical" href="{ROOT}/spanish">'
                f'<link rel="alternate" hreflang="en" href="{SEED}">'
                "</head><body><h1>Inicio</h1><p>Con enlace de retorno.</p></body></html>",
                ROOT + "/spanish",
            ),
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes_reciprocal[url]), patch.object(v.time, "sleep"):
            rep_ok_1 = v.crawl(SEED, max_pages=1, max_depth=1)
            rep_ok_2 = v.crawl(SEED, max_pages=2, max_depth=1)

        self.assertEqual(rep_ok_1["non_reciprocal_hreflang"], [])
        self.assertEqual(rep_ok_2["non_reciprocal_hreflang"], [])

    def test_m26_ai_reachability_transport_errors_are_inconclusive_not_edge_blocked(self):
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(
                f"<html><head><title>Home</title><meta name='viewport' content='width=device-width'><link rel='canonical' href='{SEED}'></head><body><h1>Home</h1><p>Public page.</p></body></html>",
                SEED,
            ),
            ROOT + "/llms.txt": plain("# Home\n- [Home](/)\n", ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
        }

        # Exact M26 reproduction: baseline 200, every UA probe raises TimeoutError
        def timeout_get_once(url, **kw):
            if kw.get("user_agent"):
                raise TimeoutError("timed out")
            return routes[url]

        with patch.object(v, "get_once", side_effect=timeout_get_once), patch.object(v.time, "sleep"):
            rep_to = v.verify_setup(SEED, dns_fixtures={}, check_ai_reachability=True)

        reach_to = rep_to["ai_reachability"]
        self.assertTrue(reach_to["checked"])
        self.assertEqual(reach_to["blocked_bots"], [])
        self.assertEqual(reach_to["access_denied_bots"], [])
        self.assertEqual(reach_to["server_error_bots"], [])
        self.assertEqual(
            reach_to["probe_failed_bots"],
            ["OAI-SearchBot", "Claude-SearchBot", "PerplexityBot", "Googlebot"],
        )
        for bot_name in reach_to["probe_failed_bots"]:
            p = reach_to["probes"][bot_name]
            self.assertIsNone(p["status"])
            self.assertEqual(p["outcome"], "inconclusive")
            self.assertFalse(p["blocked"])
            self.assertTrue(p["inconclusive"])
        self.assertFalse(any(f["code"] == "ai_bot_edge_blocked" for f in rep_to["findings"]))
        inconc_findings = [f for f in rep_to["findings"] if f["code"] == "ai_bot_probe_inconclusive"]
        self.assertEqual(len(inconc_findings), 4)
        self.assertTrue(all(f["severity"] == "info" for f in inconc_findings))

        # Mixed HTTP responses: 406 (access denied), 502 (server error), OSError (inconclusive), 200 (allowed)
        def mixed_get_once(url, **kw):
            ua = kw.get("user_agent") or ""
            if url == SEED and "OAI-SearchBot" in ua:
                return v.Response(SEED, 406)
            if url == SEED and "Claude-SearchBot" in ua:
                return v.Response(SEED, 502)
            if url == SEED and "PerplexityBot" in ua:
                raise ConnectionResetError("connection reset")
            return routes[url]

        with patch.object(v, "get_once", side_effect=mixed_get_once), patch.object(v.time, "sleep"):
            rep_mix = v.verify_setup(SEED, dns_fixtures={}, check_ai_reachability=True)

        reach_mix = rep_mix["ai_reachability"]
        self.assertEqual(reach_mix["blocked_bots"], ["OAI-SearchBot", "Claude-SearchBot"])
        self.assertEqual(reach_mix["access_denied_bots"], ["OAI-SearchBot"])
        self.assertEqual(reach_mix["server_error_bots"], ["Claude-SearchBot"])
        self.assertEqual(reach_mix["probe_failed_bots"], ["PerplexityBot"])
        self.assertEqual(reach_mix["probes"]["Googlebot"]["outcome"], "allowed")
        by_bot = {f["bot"]: f for f in rep_mix["findings"] if f["code"] == "ai_bot_edge_blocked"}
        self.assertEqual(set(by_bot.keys()), {"OAI-SearchBot", "Claude-SearchBot"})
        self.assertEqual(by_bot["OAI-SearchBot"]["block_type"], "access_denied")
        self.assertEqual(by_bot["Claude-SearchBot"]["block_type"], "server_error")

    def test_agent_skills_deeply_nested_json_and_recursion_error_defense_in_depth(self):
        nested_payload = b"[" * 5000 + b"]" * 5000
        page_html = (
            "<html><head><title>Home</title>"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<link rel="canonical" href="{SEED}"></head>'
            "<body><h1>Home</h1><p>Public page content.</p></body></html>"
        )
        routes = {
            ROBOTS: plain("User-agent: *\nAllow: /\n", ROBOTS),
            SEED: html(page_html, SEED),
            ROOT + "/llms.txt": plain("# Example\n- [Home](/)\n", ROOT + "/llms.txt"),
            ROOT + "/llms-full.txt": v.Response(ROOT + "/llms-full.txt", 404),
            ROOT + "/sitemap.xml": plain(
                f"<urlset><url><loc>{SEED}</loc><lastmod>2026-12-01</lastmod></url></urlset>",
                ROOT + "/sitemap.xml",
            ),
            ROOT + "/index.md": plain("# Home\n", ROOT + "/index.md"),
            ROOT + "/.well-known/agent-skills/index.json": v.Response(
                ROOT + "/.well-known/agent-skills/index.json",
                200,
                nested_payload,
                "application/json",
            ),
            ROOT + "/.well-known/api-catalog": v.Response(ROOT + "/.well-known/api-catalog", 404),
            ROOT + "/.well-known/mcp.json": v.Response(ROOT + "/.well-known/mcp.json", 404),
            **{ROOT + p: v.Response(ROOT + p, 404) for p in v.AGENT_GUESS_PATHS},
        }
        with patch.object(v, "get_once", side_effect=lambda url, **kw: routes[url]), patch.object(v.time, "sleep"):
            rep = v.verify_setup(SEED, dns_fixtures={}, check_agent_ready=True)
        sv = rep["agent_readiness"]["agent_skills_verification"]
        self.assertTrue(sv["checked"])
        self.assertFalse(sv["valid_schema"])
        self.assertTrue(sv["schema_errors"])
        self.assertIn("agent_skills_schema_invalid", {f["code"] for f in rep["findings"]})

        # Deterministic cross-platform RecursionError check inside _verify_agent_skills_v020
        # (Linux C-stack may parse 5,000 nested brackets without hitting RecursionError)
        with (
            patch.object(v, "get_once", side_effect=lambda url, **kw: routes[url]),
            patch.object(v.time, "sleep"),
            patch.object(v.json, "loads", side_effect=RecursionError("maximum recursion depth exceeded")),
        ):
            rep_rec = v.verify_setup(SEED, dns_fixtures={}, check_agent_ready=True)
        sv_rec = rep_rec["agent_readiness"]["agent_skills_verification"]
        self.assertFalse(sv_rec["valid_schema"])
        self.assertIn("invalid UTF-8 or JSON in /.well-known/agent-skills/index.json", sv_rec["schema_errors"])
        self.assertIn("agent_skills_schema_invalid", {f["code"] for f in rep_rec["findings"]})

        # Defence-in-depth: handle_tool() catches RecursionError cleanly
        with patch.object(v, "verify_setup", side_effect=RecursionError("maximum recursion depth exceeded")):
            mcp_err = v.handle_tool("verify-setup", {"url": SEED}, allowed_hosts={HOST})
        self.assertTrue(mcp_err["isError"])
        self.assertEqual(mcp_err["content"][0]["text"], "nesting depth exceeded")

        # Defence-in-depth: main() catches RecursionError via parser.error (SystemExit 2)
        err_buf = io.StringIO()
        with (
            patch.object(v, "verify_setup", side_effect=RecursionError("maximum recursion depth exceeded")),
            contextlib.redirect_stderr(err_buf),
            self.assertRaises(SystemExit) as cm,
        ):
            v.main(["verify-setup", SEED])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("nesting depth exceeded", err_buf.getvalue())

    def test_llms_txt_adversarial_markdown_links_linear_time(self):
        # 2 MiB of "[a](" runs must complete in linear time (well under 0.5s, locally ~0.02s)
        adversarial = "[a](" * (2 * 1024 * 1024 // 4)
        t0 = time.perf_counter()
        res = v._analyze_llms_structure(adversarial)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5)
        self.assertEqual(res["link_count"], 0)
        self.assertEqual(res["list_link_count"], 0)
        self.assertFalse(res["valid"])

        # Repeated open brackets also stay linear
        brackets = "[[" * (512 * 1024)
        t1 = time.perf_counter()
        res_b = v._analyze_llms_structure(brackets)
        self.assertLess(time.perf_counter() - t1, 0.5)
        self.assertEqual(res_b["link_count"], 0)

        # Valid llms.txt structure still extracts inline, list, and .md links
        valid_llms = (
            "# Site Title\n\n"
            "See [Overview](https://example.invalid/overview.md).\n"
            "- [Guide](/docs/guide.md)\n"
            "* [API](https://example.invalid/api)\n"
            "  + [FAQ](/faq.md?v=1#top)\n"
        )
        parsed = v._analyze_llms_structure(valid_llms)
        self.assertTrue(parsed["has_h1"])
        self.assertTrue(parsed["valid"])
        self.assertEqual(parsed["link_count"], 4)
        self.assertEqual(parsed["list_link_count"], 3)
        self.assertEqual(parsed["md_link_count"], 3)

    def test_multimember_gzip_trailing_junk_and_300mb_bomb(self):
        def _fake_resp(data: bytes, *, step: int | None = None, chunked: bool = False):
            stream = io.BytesIO(data)
            resp = MagicMock()
            resp.status = 200
            resp.length = None if chunked else len(data)

            def _read1(n=-1):
                want = min(n, step) if (step is not None and n > 0) else (step or n)
                chunk = stream.read(want)
                if resp.length is not None:
                    resp.length = max(0, resp.length - len(chunk))
                return chunk

            resp.read1.side_effect = _read1
            return resp

        part_a = b"A" * 1200
        part_b = b"B" * 1200
        two_member = gzip.compress(part_a) + gzip.compress(part_b)

        # Single-chunk, split-chunk, and x-gzip multi-member streams decode all 2400 bytes
        body1, err1 = v._read_bounded_body(_fake_resp(two_member), MagicMock(), None, "gzip")
        self.assertEqual(err1, "")
        self.assertEqual(body1, part_a + part_b)

        body2, err2 = v._read_bounded_body(_fake_resp(two_member, step=17), MagicMock(), None, "x-gzip")
        self.assertEqual(err2, "")
        self.assertEqual(body2, part_a + part_b)

        # Trailing non-gzip junk after a valid gzip member is rejected
        for junk in (b"TRAILING_JUNK", b"\x00", b"\x1f\x00"):
            with_junk = gzip.compress(b"A" * 100) + junk
            bj, ej = v._read_bounded_body(_fake_resp(with_junk), MagicMock(), None, "gzip")
            self.assertEqual((bj, ej), (b"", "invalid compressed body"))
            bj_s, ej_s = v._read_bounded_body(_fake_resp(with_junk, step=13), MagicMock(), None, "gzip")
            self.assertEqual((bj_s, ej_s), (b"", "invalid compressed body"))

        # Bad CRC still rejected as invalid compressed body
        bad_crc = bytearray(gzip.compress(b"Hello CRC world"))
        bad_crc[-6] ^= 0xFF
        bc, ec = v._read_bounded_body(_fake_resp(bytes(bad_crc)), MagicMock(), None, "gzip")
        self.assertEqual((bc, ec), (b"", "invalid compressed body"))

        # Multi-member total exceeding MAX_BYTES is rejected
        over_cap = gzip.compress(b"X" * (v.MAX_BYTES - 100)) + gzip.compress(b"Y" * 200)
        bo, eo = v._read_bounded_body(_fake_resp(over_cap), MagicMock(), None, "gzip")
        self.assertEqual((bo, eo), (b"", "body too large"))

        # 300 MB gzip bomb (both single-member and second-member) rejected fast
        co = zlib.compressobj(level=1, wbits=16 + zlib.MAX_WBITS)
        zero_mb = b"\x00" * (1024 * 1024)
        bomb_300m = b"".join(co.compress(zero_mb) for _ in range(300)) + co.flush()
        t0 = time.perf_counter()
        bb1, eb1 = v._read_bounded_body(_fake_resp(bomb_300m), MagicMock(), None, "gzip")
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual((bb1, eb1), (b"", "body too large"))

        t1 = time.perf_counter()
        bb2, eb2 = v._read_bounded_body(_fake_resp(gzip.compress(part_a) + bomb_300m), MagicMock(), None, "gzip")
        self.assertLess(time.perf_counter() - t1, 1.0)
        self.assertEqual((bb2, eb2), (b"", "body too large"))


if __name__ == "__main__":
    unittest.main()
