import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from parapro_aeo.nextjs_scaffold import generate_nextjs_files


class QueryMetadata(unittest.TestCase):
    def setUp(self):
        self.metadata = generate_nextjs_files(
            site_name="Example", site_url="https://example.com", description="Example"
        )["lib/metadata.ts"]

    def test_generated_helpers_are_wired(self):
        self.assertIn("export function stripTrackingParams", self.metadata)
        self.assertIn("robots: { index: false, follow: true }", self.metadata)
        self.assertIn("searchParams?", self.metadata)
        self.assertIn("queryRobots(clean)", self.metadata)
        self.assertIn("canonicalParams?: string[]", self.metadata)

    def test_linear_path_trimming(self):
        self.assertNotIn(r"/\/+$/", self.metadata)
        rows = self.execute("""
  { path: "/docs" + "/".repeat(200000) },
  { path: "/docs" + "/".repeat(200000) + "end/" },
  { path: "/" },
""")
        for row, path in zip(rows, ("/docs", "/docs" + "/" * 200000 + "end", "/"), strict=True):
            self.assertEqual(row["alternates"]["canonical"], "https://example.com" + path)

    def execute(self, inputs):
        if not shutil.which("node") or int(subprocess.check_output(
                ["node", "-p", "process.versions.node.split('.')[0]"])) < 23:
            self.skipTest("Native TypeScript execution requires Node 23+")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        module = root / "metadata.mts"
        module.write_text(self.metadata + """
const inputs = [""" + inputs + """];
console.log(JSON.stringify(inputs.map(item => buildPageMetadata({title:"A", description:"B", ...item}))));
""", encoding="utf-8")
        return json.loads(subprocess.check_output(["node", "--experimental-strip-types", str(module)], timeout=8))

    def test_execute_generated_typescript(self):
        rows = self.execute("""
  { path: "/docs/?utm_source=a&fbclid=x&gclid=y&msclkid=z&mc_cid=a&mc_eid=b&ref=c&srsltid=d&UTM_X=e#top" },
  { path: "/docs?session=x&z=x&a=1&a=2&reference=abc", canonicalParams: ["z", "a"] },
  { path: "/docs?session=abc&unknown=x", searchParams: {arbitrary: "value", page: "2"} },
  { path: "/docs?ref=x&page=1", searchParams: {page: ["2", "3"]}, canonicalParams: ["page", "ref"] },
  { path: "/docs?filter=color&utm_source=a" },
  { path: "/docs", searchParams: {sort: "price", page: "2", ref: "x"}, canonicalParams: ["page", "sort"] },
  { path: "/docs?sortOrder=asc" },
  { path: "/docs", searchParams: {search: ["a", "b"]} },
  { path: "/docs?q=" },
""")
        for row, suffix in zip(rows[:4], ("", "?a=1&a=2&z=x", "", "?page=2&page=3"), strict=True):
            self.assertEqual(row["alternates"]["canonical"], "https://example.com/docs" + suffix)
            self.assertEqual(row["openGraph"]["url"], row["alternates"]["canonical"])
            self.assertNotIn("robots", row)
        for row in rows[4:]:
            self.assertEqual(row["robots"], {"index": False, "follow": True})
            self.assertNotIn("alternates", row)
