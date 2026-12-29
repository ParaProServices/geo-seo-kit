"""Fan-out limits shared across sitemap roots, children and verifier entry points."""

import io
import json
from contextlib import redirect_stderr
from unittest.mock import patch

import aeo_site_setup_verifier as v
from verify_fixtures import HOST, ROOT, SEED, OfflineSite


def index(*paths):
    items = "".join(f"<sitemap><loc>{ROOT}{path}</loc></sitemap>" for path in paths)
    return f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</sitemapindex>'


def urlset(*paths):
    items = "".join(f"<url><loc>{ROOT}{path}</loc><lastmod>2025-01-01</lastmod></url>" for path in paths)
    return f"<urlset>{items}</urlset>"


class SitemapBudgets(OfflineSite):
    def test_child_budget_is_shared_and_duplicates_do_not_consume_it(self):
        self.add("/robots.txt", f"Sitemap: {ROOT}/one.xml\nSitemap: {ROOT}/two.xml\n")
        self.add("/one.xml", index("/a.xml", "/a.xml"))
        self.add("/two.xml", index("/a.xml", "/b.xml", "/c.xml"))
        self.add("/a.xml", urlset("/page-a"))
        self.add("/b.xml", urlset("/page-b"))
        report = v.crawl(SEED, check_orphans=True, max_sitemaps=2)
        self.assertEqual(report["sitemaps_checked"], [
            ROOT + path for path in ("/one.xml", "/a.xml", "/two.xml", "/b.xml")
        ])
        self.assertEqual(report["orphan_sitemap_urls"], [ROOT + "/page-a", ROOT + "/page-b"])
        self.assertEqual(report["sitemap_errors"][0]["error"], "max_sitemaps reached")
        self.assertIn("sitemap_incomplete", report["incomplete_reasons"])
        self.assertFalse(report["audit_complete"])
        self.assertEqual(self.requests.count(ROOT + "/a.xml"), 1)

    def test_url_budget_stops_before_extra_child_or_probes_and_limits_lastmod(self):
        self.add("/sitemap.xml", index("/a.xml", "/b.xml", "/c.xml"))
        self.add("/a.xml", urlset("/"))
        self.add("/b.xml", urlset("/last", "/outside"))
        self.add("/last", status=404)
        with patch.object(v, "audit_freshness_integrity", wraps=v.audit_freshness_integrity) as audit:
            report = v.crawl(SEED, check_sitemap_urls=True, max_sitemap_urls=2)
        self.assertEqual(report["sitemap_urls_count"], 2)
        self.assertEqual(report["broken_sitemap_urls"][0]["url"], ROOT + "/last")
        self.assertFalse(report["audit_complete"])
        self.assertEqual(report["sitemap_errors"][0]["error"], "max_sitemap_urls reached")
        self.assertEqual(set(audit.call_args.kwargs["sitemap_lastmod_by_url"]), {SEED, ROOT + "/last"})
        self.assertNotIn(ROOT + "/outside", self.requests)

    def test_empty_or_failed_shard_does_not_consume_url_budget(self):
        self.add("/sitemap.xml", index("/broken.xml", "/good.xml"))
        self.add("/broken.xml", status=404)
        self.add("/good.xml", urlset("/"))
        self.add("/", '<meta name="robots" content="noindex">', mime="text/html")
        report = v.verify_setup(SEED, max_sitemap_urls=1)
        self.assertTrue(report["page"]["sitemap_listed"])
        self.assertEqual(report["sitemap"]["kind"], "sitemapindex")
        self.assertEqual(report["sitemap_errors"][0]["error"], "HTTP 404")
        self.assertIn("robots_noindex_contradiction", {f["code"] for f in report["findings"]})
        self.assertFalse(report["audit_complete"])

    def test_exact_limits_and_successful_mcp_expansion_beyond_defaults(self):
        children = [f"/{i}.xml" for i in range(11)]
        self.add("/sitemap.xml", index(*children))
        for i, child in enumerate(children):
            self.add(child, urlset(*(f"/p{i}-{j}" for j in range(50))))
        for tool in v.TOOLS:
            name = tool["name"]
            properties = tool["inputSchema"]["properties"]
            self.assertEqual(properties["max_sitemaps"]["default"], 10)
            self.assertEqual(properties["max_sitemap_urls"]["default"], 500)
            args = {"url": SEED}
            if name == "crawl":
                args["check_orphans"] = True
            bounded = v.handle_tool(name, args, allowed_hosts={HOST})["structuredContent"]
            self.assertEqual(len(bounded["sitemaps_checked"]), 11)
            self.assertEqual(bounded["sitemap_urls_count"], 500)
            self.assertFalse(bounded["audit_complete"])
            args.update(max_sitemaps=11, max_sitemap_urls=550)
            full = v.handle_tool(name, args, allowed_hosts={HOST})["structuredContent"]
            self.assertEqual(len(full["sitemaps_checked"]), 12)
            self.assertEqual(full["sitemap_urls_count"], 550)
            self.assertTrue(full["audit_complete"])
            self.assertEqual(full["sitemap_errors"], [])

    def test_bad_budgets_refused_before_io_in_both_adapters(self):
        for name in ("crawl", "verify-setup"):
            for option, maximum in (("max_sitemaps", 100), ("max_sitemap_urls", 50_000)):
                for value in (None, "3", False, True, 1.5, 0, -1, maximum + 1):
                    with self.subTest(name=name, option=option, value=value):
                        error = v.handle_tool(name, {"url": SEED, option: value}, allowed_hosts={HOST})
                        self.assertTrue(error["isError"])
                        self.assertIn(option, error["content"][0]["text"])
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                    v.main([name, SEED, "--" + option.replace("_", "-"), "0"])
                self.assertEqual(exc.exception.code, 2)
        self.assertEqual(self.requests, [])

    def test_cli_wires_both_limits_and_strict_marks_incomplete(self):
        self.add("/sitemap.xml", index("/a.xml", "/b.xml"))
        self.add("/a.xml", urlset("/", "/extra"))
        for command, extra in (("verify-setup", []), ("crawl", ["--check-orphans"])):
            code, text = self.cli(
                command, SEED, *extra, "--max-sitemaps", "1", "--max-sitemap-urls", "1", "--strict",
            )
            self.assertEqual(code, 1)
            report = json.loads(text)
            self.assertEqual(report["sitemap_urls_count"], 1)
            self.assertEqual([e["error"] for e in report["sitemap_errors"]], [
                "max_sitemaps reached", "max_sitemap_urls reached",
            ])
            self.assertFalse(report["audit_complete"])
        self.assertEqual(self.requests.count(ROOT + "/sitemap.xml"), 2)

    def test_no_off_host_denied_nested_or_repeated_fetches(self):
        self.add("/robots.txt", "User-agent: *\nDisallow: /private.xml\n")
        self.add("/sitemap.xml", index("/sitemap.xml", "/off.xml", "/private.xml", "/nested.xml")
                 .replace(ROOT + "/off.xml", "https://other.invalid/off.xml"))
        self.add("/nested.xml", index("/forbidden.xml"))
        for command in (v.verify_setup, v.crawl):
            report = command(SEED, **({"check_orphans": True} if command == v.crawl else {}))
            self.assertFalse(report["audit_complete"])
            self.assertEqual(report["sitemap_errors"][0]["rejected_locations"], 2)
            self.assertIn("robots denied", [e["error"] for e in report["sitemap_errors"]])
            self.assertIn("nested sitemap index", report["sitemap_errors"][-1]["error"])
            self.assertIn("sitemap_invalid_or_incomplete", {f["code"] for f in report["findings"]})
        self.assertEqual(self.requests.count(ROOT + "/sitemap.xml"), 2)
        self.assertNotIn(ROOT + "/private.xml", self.requests)

    def test_no_crawl_sitemap_work_without_opt_in_and_stop_on_backoff(self):
        v.crawl(SEED, max_sitemaps=1)
        self.assertNotIn(ROOT + "/sitemap.xml", self.requests)
        self.add("/sitemap.xml", index("/busy.xml", "/next.xml"))
        self.add("/busy.xml", status=429)
        report = v.verify_setup(SEED)
        self.assertFalse(report["audit_complete"])
        self.assertNotIn(ROOT + "/next.xml", self.requests)
        self.assertEqual(report["sitemap_errors"][0]["error"], "HTTP 429")

    def test_sitemap_url_redirecting_to_robots_denied_path_keeps_disallowed_finding(self):
        self.add("/robots.txt", "User-agent: *\nDisallow: /private\n")
        self.add("/", '<a href="/go">Go</a>', mime="text/html")
        self.add("/go", status=301, location="/private")
        self.add("/sitemap.xml", urlset("/", "/go"))
        report = v.crawl(SEED, check_sitemap_urls=True)
        self.assertIn(ROOT + "/go", report["sitemap_robots_disallowed"])
        self.assertIn("robots_disallowed_in_sitemap", {f["code"] for f in report["findings"]})
