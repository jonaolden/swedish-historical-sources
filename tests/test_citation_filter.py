import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "swedish_historical_sources.py"


def load_tools_class():
    spec = importlib.util.spec_from_file_location(
        "swedish_historical_sources", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Tools


class CitationFilterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        Tools = load_tools_class()
        self.tools = Tools()
        self.tools.valves.cache_dir = self.tmp.name
        self.ledger = Path(self.tmp.name) / "citations.jsonl"

    def write_ledger(self, rows):
        self.ledger.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )

    def test_index_canonicalizes_pages_and_legacy_entries(self):
        self.write_ledger(
            [
                {
                    "source": None,
                    "work_id": "lb1",
                    "page": "10 (printed 5)",
                    "page_url": "https://litteraturbanken.se/forfattare/A/titlar/B/sida/10/faksimil",
                },
                {
                    "source": "litteraturbanken",
                    "work_id": "lb2",
                    "page": "II.150",
                },
                {
                    "source": "kb",
                    "work_id": "dark-abc",
                    "page": "3",
                    "page_url": "https://digitalt.kb.se/dark-abc/part/2/page/3",
                },
                {
                    "source": "kb",
                    "work_id": "dark-def",
                    "page": "7",
                },
                {
                    "source": "riksarkivet",
                    "work_id": "A0068759_01389",
                    "page": "Bild 1389",
                    "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                },
            ]
        )
        idx = self.tools._cited_index()
        self.assertEqual(idx["entries"], 5)
        self.assertIn("lb1|10", idx["lb"])
        self.assertIn("lb2|II.150", idx["lb"])
        self.assertIn("dark-abc|2|3", idx["kb"])
        self.assertIn("dark-def|7", idx["kb_unknown_part"])
        self.assertIn("A0068759_01389", idx["ra_pages"])

        # Legacy entries without a source tag are Litteraturbanken.
        self.assertEqual(self.tools._lb_page_key("lb9", None, "165 (printed 159)"), "lb9|165")
        self.assertEqual(
            self.tools._lb_page_key(
                "lb9", "https://litteraturbanken.se/forfattare/X/titlar/Y/sida/165/faksimil"
            ),
            "lb9|165",
        )

    def test_kb_unknown_part_matches_any_part(self):
        self.write_ledger(
            [
                {
                    "source": "kb",
                    "work_id": "dark-abc",
                    "page": "3",
                    "page_url": "https://digitalt.kb.se/dark-abc/part/2/page/3",
                },
                {"source": "kb", "work_id": "dark-def", "page": "7"},
            ]
        )
        idx = self.tools._cited_index()
        self.assertTrue(self.tools._kb_is_cited(idx, "dark-abc|2|3"))
        self.assertFalse(self.tools._kb_is_cited(idx, "dark-abc|1|3"))
        self.assertTrue(self.tools._kb_is_cited(idx, "dark-def|1|7"))
        self.assertTrue(self.tools._kb_is_cited(idx, "dark-def|2|7"))

    def test_ra_filters_pages_and_updates_links(self):
        self.write_ledger(
            [
                {
                    "source": "riksarkivet",
                    "work_id": "A0068759_01389",
                    "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                }
            ]
        )
        idx = self.tools._cited_index()
        item = {
            "title": "Test record",
            "id": "rec1",
            "iiif_manifest": "https://lbiiif.riksarkivet.se/arkis!A0068759/manifest",
            "page_url": "https://sok.riksarkivet.se/arkiv/rec1",
            "snippets": [
                {
                    "text": "drop all cited",
                    "pages": [
                        {
                            "id": "_01389",
                            "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                        }
                    ],
                },
                {
                    "text": "keep mixed",
                    "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                    "page_urls": [
                        "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                        "https://sok.riksarkivet.se/bildvisning/A0068759_00814",
                    ],
                    "pages": [
                        {
                            "id": "_01389",
                            "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                        },
                        {
                            "id": "_00814",
                            "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_00814",
                        },
                    ],
                },
                {
                    "text": "drop via snippet url",
                    "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                },
            ],
        }
        keep, filtered, removed = self.tools._ra_filter_cited_result(item, idx)
        self.assertTrue(keep)
        self.assertEqual(removed, {"A0068759_01389"})
        self.assertEqual(len(filtered["snippets"]), 1)
        snip = filtered["snippets"][0]
        self.assertEqual(snip["text"], "keep mixed")
        self.assertEqual(len(snip["pages"]), 1)
        self.assertEqual(
            snip["pages"][0]["page_url"],
            "https://sok.riksarkivet.se/bildvisning/A0068759_00814",
        )
        self.assertEqual(
            snip["page_url"],
            "https://sok.riksarkivet.se/bildvisning/A0068759_00814",
        )
        self.assertNotIn("page_urls", snip)

    def test_ra_drops_record_when_all_pages_cited(self):
        self.write_ledger(
            [
                {
                    "source": "riksarkivet",
                    "work_id": "A0068759_01389",
                    "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                }
            ]
        )
        idx = self.tools._cited_index()
        item = {
            "title": "All cited",
            "snippets": [
                {
                    "text": "x",
                    "pages": [
                        {
                            "id": "_01389",
                            "page_url": "https://sok.riksarkivet.se/bildvisning/A0068759_01389",
                        }
                    ],
                }
            ],
        }
        keep, _, removed = self.tools._ra_filter_cited_result(item, idx)
        self.assertFalse(keep)
        self.assertEqual(removed, {"A0068759_01389"})

    def test_ra_metadata_exact_url_match(self):
        self.write_ledger(
            [
                {
                    "source": "riksarkivet",
                    "work_id": "9697",
                    "page_url": "https://sok.riksarkivet.se/sbl/Presentation.aspx?id=9697&forceOrdinarySite=true",
                }
            ]
        )
        idx = self.tools._cited_index()
        item = {
            "title": "SBL",
            "page_url": "https://sok.riksarkivet.se/sbl/Presentation.aspx?forceOrdinarySite=true&id=9697",
        }
        keep, _, removed = self.tools._ra_filter_cited_result(item, idx)
        self.assertFalse(keep)
        self.assertEqual(len(removed), 1)


if __name__ == "__main__":
    unittest.main()
