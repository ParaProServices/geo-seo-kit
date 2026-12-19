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
        self.assertIn("...queryRobots(", self.metadata)

    def test_execute_generated_typescript(self):
        if not shutil.which("node") or int(subprocess.check_output(
                ["node", "-p", "process.versions.node.split('.')[0]"])) < 23:
            self.skipTest("Native TypeScript execution requires Node 23+")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        module = root / "metadata.mts"
        module.write_text(self.metadata + """
const inputs = [
  { path: "/docs/?utm_source=a&fbclid=x&gclid=y&msclkid=z&mc_cid=a&mc_eid=b&ref=c&srsltid=d&UTM_X=e#top" },
  { path: "/docs?z=x&a=1&a=2&reference=abc" },
  { path: "/docs?filter=color&utm_source=a" },
  { path: "/docs", searchParams: {sort: "price", page: "2", ref: "x"} },
  { path: "/docs", searchParams: {search: ["a", "b"]} },
  { path: "/docs?q=" },
];
console.log(JSON.stringify(inputs.map(item => buildPageMetadata({title:"A", description:"B", ...item}))));
""", encoding="utf-8")
        rows = json.loads(subprocess.check_output(["node", "--experimental-strip-types", str(module)]))
        for row, suffix in zip(rows, ("", "?a=1&a=2&reference=abc&z=x", "", "?page=2", "", ""), strict=True):
            self.assertEqual(row["alternates"]["canonical"], "https://example.com/docs" + suffix)
            self.assertEqual(row["openGraph"]["url"], row["alternates"]["canonical"])
        for row in rows[:2]:
            self.assertNotIn("robots", row)
        for row in rows[2:]:
            self.assertEqual(row["robots"], {"index": False, "follow": True})
