import unittest

from parapro_aeo.link_graph import analyze_link_graph


class LinkFindings(unittest.TestCase):
    def test_query_noindex_excluded_from_path_recommendations(self):
        report = analyze_link_graph([
            {"url": "/"}, {"url": "/pricing/?id=2#top", "noindex": True}, {"url": "/demo"},
        ])
        self.assertEqual([r["target_url"] for r in report["recommendations"]], ["/demo"])

    def test_duplicate_targets_are_sorted_bounded_and_counted(self):
        urls = [f"/item?id={i:04}" for i in range(3000)]
        links = [{"href": u, "text": "Item"} for u in reversed(urls)]
        finding, = analyze_link_graph([{"url": "/", "links": links + links[:1]}])["findings"]
        self.assertEqual(len(finding["targets"]), 50)
        self.assertEqual(finding["targets"], urls[:50])
        self.assertEqual(finding["total_target_count"], 3000)
        self.assertIs(finding["truncated"], True)

    def test_normalization_across_sources_and_canonicals(self):
        pages = [
            {"url": "/", "links": [{"href": "/a/#top", "text": " Price  Guide "},
                                   {"href": "/alias", "text": "PRICE GUIDE"},
                                   {"href": "https://example.net/", "text": "price guide"}]},
            {"url": "/alias", "canonical": "/a"},
            {"url": "/b", "outbound_links": [{"url": "/c", "anchor_text": "price guide"}]},
        ]
        finding, = analyze_link_graph(pages)["findings"]
        self.assertEqual(finding["code"], "duplicate_anchor_different_targets")
        self.assertEqual(finding["anchor"], "price guide")
        self.assertEqual(finding["targets"], ["/a", "/c"])

    def test_distinct_query_targets_and_external_pages(self):
        root = "https://example.org/"
        pages = [
            {"url": root, "links": [{"href": url, "text": "Order details"} for url in
                                     ("item?id=2&utm_source=a", "item?id=1", "https://example.net/item")]},
            {"url": root + "item?id=2", "noindex": True},
            {"url": "https://example.net/item", "noindex": True},
        ]
        duplicate, blocked = analyze_link_graph(pages)["findings"]
        self.assertEqual(duplicate["targets"], [root + "item?id=1", root + "item?id=2"])
        self.assertEqual(blocked["target_url"], root + "item?id=2")

    def test_generic_and_single_target(self):
        links = [{"href": url, "text": text} for url in ("/one", "/two")
                 for text in (" Read MORE ", "Learn More", "Next", "Previous", "Home", "")]
        links.extend({"href": u, "text": "Guide"} for u in ("/a/", "/a#x", "/a?utm_medium=q"))
        self.assertEqual(analyze_link_graph([{"url": "/", "links": links}])["findings"], [])

    def test_noindex_distinct_internal_edges_and_legacy_links(self):
        for flag in ("noindex", "noindex_meta", "noindex_header"):
            with self.subTest(flag=flag):
                report = analyze_link_graph([
                    {"url": "/", "links": ["/old", "/old#top", {"href": "/new"}, "//example.net/old"]},
                    {"url": "/old", flag: True}, {"url": "/new", flag: False},
                ])
                self.assertEqual(report["findings"], [
                    {"code": "internal_link_to_noindex", "source_url": "/", "target_url": "/old"}])
                self.assertEqual(report["summary"]["total_internal_edges"], 2)
                self.assertNotIn("/old", [r["target_url"] for r in report["recommendations"]])
