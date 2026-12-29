"""IndexNow option 2 and local rehearsal. Every site response is a fixture."""

import io
import json
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import aeo_site_setup_verifier as v
from verify_fixtures import HOST, ROOT, SEED, OfflineSite


class IndexNow(OfflineSite):
    def setUp(self):
        super().setUp()
        self.key = "A" * 32
        self.location = ROOT + "/catalog/ownership.txt"
        self.seed = ROOT + "/catalog/show?item=1"
        self.add("/catalog/show?item=1", "<h1>Catalog</h1>", mime="text/html")
        self.add("/catalog/ownership.txt", "\ufeff" + self.key + "\r\n")

    def setup_report(self, seed=None):
        return v.verify_setup(
            seed or self.seed, indexnow_key=self.key,
            indexnow_key_location=self.location, indexnow_dry_run=True,
        )

    def test_custom_location_and_redacted_mcp_preview_only_call_the_site(self):
        args = {
            "url": self.seed, "indexnow_key": self.key,
            "indexnow_key_location": self.location, "indexnow_dry_run": True,
        }
        with patch.object(v, "PinnedHTTPS") as connection:
            result = v.handle_tool("verify-setup", args, allowed_hosts={HOST})
        connection.assert_not_called()
        self.assertFalse(result["isError"])
        indexnow = result["structuredContent"]["indexnow"]
        self.assertEqual(indexnow["option"], 2)
        self.assertEqual(indexnow["status"], 200)
        self.assertTrue(indexnow["matches"])
        self.assertTrue(indexnow["in_scope"])
        dry = indexnow["dry_run"]
        self.assertFalse(dry["submitted"])
        self.assertTrue(dry["ready"])
        self.assertEqual(dry["method"], "POST")
        self.assertEqual(dry["payload"], {
            "host": HOST, "urlList": [self.seed], "key": "[redacted]", "keyLocation": "[redacted]",
        })
        self.assertEqual(set(dry["status_codes"]), {"200", "202", "403", "422"})
        self.assertIn("pending", dry["status_codes"]["202"])
        self.assertIn("key", dry["status_codes"]["403"])
        self.assertIn("host", dry["status_codes"]["422"])
        self.assertNotIn(self.key, json.dumps(result))
        self.assertNotIn(self.location, json.dumps(result))
        self.assertEqual(self.requests.count(self.location), 1)
        self.assertNotIn(SEED + self.key + ".txt", self.requests)
        self.assertTrue(all(url.startswith(SEED) for url in self.requests))

    def test_directory_scope_is_distinct_from_matching_key_contents(self):
        for path, expected in (("/catalog/", True), ("/catalog/deep/page", True),
                               ("/catalog", False), ("/catalogue/page", False),
                               ("/Catalog/page", False), ("/", False)):
            with self.subTest(path=path):
                self.add(path, "<h1>Catalog item</h1>", mime="text/html")
                report = self.setup_report(ROOT + path)
                check = report["indexnow"]
                self.assertTrue(check["matches"])
                self.assertEqual(check["in_scope"], expected)
                self.assertEqual(check["dry_run"]["ready"], expected)
                codes = {f["code"] for f in report["findings"]}
                self.assertEqual("indexnow_key_out_of_scope" in codes, not expected)
                self.assertNotIn("indexnow_key_mismatch", codes)

    def test_mismatched_empty_missing_and_redirected_key_files(self):
        for status, body in ((200, "not the key"), (200, self.key + "\nextra"), (200, ""),
                             (404, self.key), (301, "")):
            with self.subTest(status=status, size=len(body)):
                self.add("/catalog/ownership.txt", body, status=status, location="/unexpected")
                report = self.setup_report()
                self.assertFalse(report["indexnow"]["matches"])
                self.assertFalse(report["indexnow"]["dry_run"]["ready"])
                self.assertIn("indexnow_key_mismatch", {f["code"] for f in report["findings"]})
                self.assertNotIn(self.key, json.dumps(report))
        self.assertNotIn(ROOT + "/unexpected", self.requests)

    def test_robots_denial_does_not_try_another_location(self):
        self.add("/robots.txt", "User-agent: *\nDisallow: /catalog/ownership.txt\n")
        report = self.setup_report()
        self.assertEqual(report["indexnow"]["error"], "robots denied")
        self.assertFalse(report["indexnow"]["dry_run"]["ready"])
        self.assertNotIn(self.location, self.requests)
        self.assertNotIn(SEED + self.key + ".txt", self.requests)

    def test_invalid_location_or_arguments_refused_before_any_fetch(self):
        for location in (True, 42, "", "/key.txt", "//other.invalid/keys.txt", "http://" + HOST + "/key.txt",
                         "https://other.invalid/file.txt", "https://127.0.0.1/key.txt",
                         "https://user@" + HOST + "/file.txt", ROOT + ":8443/key.txt", ROOT + "/",
                         ROOT + "/dir/", ROOT + "/a/../key.txt", ROOT + "/%2E%2E/key.txt",
                         ROOT + "/file.txt?v=1", ROOT + "/file.txt#section", "https://[bad"):
            with self.subTest(location=location), self.assertRaises(v.Refused):
                v.verify_setup(SEED, self.key, indexnow_key_location=location)
        with self.assertRaises(v.Refused):
            v.verify_setup(SEED, indexnow_key_location=self.location)
        with self.assertRaises(v.Refused):
            v.verify_setup(SEED, indexnow_dry_run=1)
        for bad in ({"indexnow_dry_run": "false"}, {"indexnow_key_location": None},
                    {"indexnow_key_location": self.location}, {"indexnow_key": "short"}):
            result = v.handle_tool("verify-setup", {"url": SEED, **bad}, allowed_hosts={HOST})
            self.assertTrue(result["isError"])
        with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as exc:
            self.cli("verify-setup", SEED, "--indexnow-key", self.key,
                     "--indexnow-key-location", "https://other.invalid/" + self.key + ".txt")
        self.assertEqual(exc.exception.code, 2)
        self.assertNotIn(self.key, stderr.getvalue())
        self.assertEqual(self.requests, [])

    def test_option_one_and_keyless_dry_run_never_publish_a_key(self):
        self.add("/" + self.key + ".txt", self.key)
        report = v.verify_setup(SEED, self.key, indexnow_dry_run=True)
        self.assertEqual(report["indexnow"]["option"], 1)
        self.assertTrue(report["indexnow"]["matches"])
        self.assertTrue(report["indexnow"]["in_scope"])
        self.assertNotIn("keyLocation", report["indexnow"]["dry_run"]["payload"])
        self.assertNotIn(self.key, json.dumps(report))
        preview = v.verify_setup(SEED, indexnow_dry_run=True)["indexnow"]
        self.assertFalse(preview["checked"])
        self.assertFalse(preview["dry_run"]["ready"])
        self.assertFalse(preview["dry_run"]["submitted"])
        self.assertEqual(self.requests.count(SEED + self.key + ".txt"), 1)
        self.assertEqual(v.verify_setup(SEED)["indexnow"], {"checked": False})

    def test_cli_all_outputs_redact_key_and_location_and_explain_statuses(self):
        with TemporaryDirectory() as temp:
            md, data = Path(temp) / "report.md", Path(temp) / "report.json"
            code, out = self.cli(
                "verify-setup", self.seed, "--indexnow-key", self.key, "--indexnow-key-location", self.location,
                "--indexnow-dry-run", "--format", "summary", "--md-out", str(md), "--json-out", str(data),
            )
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(data.read_text("utf-8"))["indexnow"]["dry_run"]["ready"])
            for text in (out, md.read_text("utf-8"), data.read_text("utf-8")):
                self.assertNotIn(self.key, text)
                self.assertNotIn(self.location, text)
                for status in ("200", "202", "403", "422"):
                    self.assertIn(status, text)

    def test_only_setup_can_request_indexnow(self):
        properties = {t["name"]: t["inputSchema"]["properties"] for t in v.TOOLS}
        for option in ("indexnow_key_location", "indexnow_dry_run"):
            self.assertIn(option, properties["verify-setup"])
            self.assertNotIn(option, properties["crawl"])
        self.assertTrue(v.handle_tool("crawl", {"url": SEED, "indexnow_dry_run": True},
                                      allowed_hosts={HOST})["isError"])
        self.assertEqual(self.requests, [])
