"""Shared offline routes for site verifier tests."""

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import aeo_site_setup_verifier as v


HOST = "example.invalid"
ROOT = "https://" + HOST
SEED = ROOT + "/"


class OfflineSite(unittest.TestCase):
    def setUp(self):
        self.routes = {}
        self.requests = []
        self.add("/robots.txt", "User-agent: *\nAllow: /\n")
        self.add("/", "<title>Example</title><h1>Example</h1>", mime="text/html")
        self.add("/llms.txt", "# Example\n- [Home](/)")
        self.add("/llms-full.txt", status=404)
        self.add("/sitemap.xml", f"<urlset><url><loc>{SEED}</loc></url></urlset>")
        self.enterContext(patch.object(v, "get_once", side_effect=self.fetch))
        self.enterContext(patch.object(v, "dns_report", return_value={}))
        self.enterContext(patch.object(v.time, "sleep"))

    def add(self, path, body="", *, mime="text/plain", status=200, **kwargs):
        url = ROOT + path
        self.routes[url] = v.Response(url, status, body.encode("utf-8"), mime, **kwargs)

    def fetch(self, url, **_kwargs):
        self.requests.append(url)
        self.assertIn(url, self.routes, "unexpected request")
        return self.routes[url]

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as stdout:
            code = v.main(list(args))
        return code, stdout.getvalue()
