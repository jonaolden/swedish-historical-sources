import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from swedish_historical_sources import Tools


class CitationFilterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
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

    def test_dismissed_status_topic_scoping_and_duplicate_prevention(self):
        r1 = asyncio.run(self.tools.record_citation(
            "dark-abc", "quoted text", page="3", source="kb",
            source_url="https://digitalt.kb.se/dark-abc/part/1/page/3",
            title="Test", topic="projA",
        ))
        self.assertTrue(r1.get("ok"))
        self.assertFalse(r1.get("duplicate"))
        self.assertEqual(r1["recorded"]["status"], "cited")
        self.assertEqual(r1["recorded"]["topic"], "projA")

        r_dup = asyncio.run(self.tools.record_citation(
            "dark-abc", "  quoted text  ", page="3", source="kb",
            source_url="https://digitalt.kb.se/dark-abc/part/1/page/3",
            title="Test", topic="projB",
        ))
        self.assertTrue(r_dup.get("ok"))
        self.assertTrue(r_dup.get("duplicate"))

        r2 = asyncio.run(self.tools.record_citation(
            "dark-abc", "namesake page", page="4", source="kb",
            source_url="https://digitalt.kb.se/dark-abc/part/1/page/4",
            title="Test", status="dismissed", topic="projA",
        ))
        self.assertTrue(r2.get("ok"))
        self.assertEqual(r2["recorded"]["status"], "dismissed")

        r3 = asyncio.run(self.tools.record_citation(
            "dark-def", "other project", page="1", source="kb",
            source_url="https://digitalt.kb.se/dark-def/part/1/page/1",
            title="Other", topic="projB", reference_code="REF-1",
        ))
        self.assertTrue(r3.get("ok"))
        self.assertEqual(r3["recorded"]["reference_code"], "REF-1")

        r_bad = asyncio.run(self.tools.record_citation(
            "dark-def", "x", page="2", source="kb", status="bogus",
        ))
        self.assertFalse(r_bad.get("ok"))

        lines = [ln for ln in self.ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)

        idx_a = self.tools._cited_index(topic="projA")
        self.assertEqual(idx_a["entries"], 2)
        self.assertIn("dark-abc|1|3", idx_a["kb"])
        self.assertIn("dark-abc|1|4", idx_a["kb"])
        idx_a_cited_only = self.tools._cited_index(topic="projA", include_dismissed=False)
        self.assertEqual(idx_a_cited_only["entries"], 1)
        self.assertIn("dark-abc|1|3", idx_a_cited_only["kb"])
        self.assertNotIn("dark-abc|1|4", idx_a_cited_only["kb"])
        idx_b = self.tools._cited_index(topic="projB")
        self.assertEqual(idx_b["entries"], 1)
        self.assertIn("dark-def|1|1", idx_b["kb"])

        listed = asyncio.run(self.tools.list_citations())
        self.assertEqual([r["quote"] for r in listed["citations"]], ["quoted text", "other project"])
        all_listed = asyncio.run(self.tools.list_citations(status="all"))
        self.assertEqual(all_listed["count"], 3)
        dismissed = asyncio.run(self.tools.list_citations(status="dismissed"))
        self.assertEqual([r["quote"] for r in dismissed["citations"]], ["namesake page"])

    def test_export_citations_formats_exclude_dismissed_and_scope_topic(self):
        asyncio.run(self.tools.record_citation(
            "dark-abc", "verified quote", page="3", source="kb",
            source_url="https://digitalt.kb.se/dark-abc/part/1/page/3",
            title="Test", topic="projA", reference_code="REF-A",
        ))
        asyncio.run(self.tools.record_citation(
            "dark-abc", "dead end", page="4", source="kb",
            source_url="https://digitalt.kb.se/dark-abc/part/1/page/4",
            title="Test", status="dismissed", topic="projA",
        ))
        asyncio.run(self.tools.record_citation(
            "dark-def", "other quote", page="1", source="kb",
            source_url="https://digitalt.kb.se/dark-def/part/1/page/1",
            title="Other", topic="projB",
        ))
        md = asyncio.run(self.tools.export_citations(fmt="markdown", topic="projA"))
        self.assertTrue(md["ok"])
        self.assertEqual(md["count"], 1)
        self.assertIn("verified quote", md["content"])
        self.assertIn("REF-A", md["content"])
        self.assertNotIn("dead end", md["content"])
        self.assertNotIn("other quote", md["content"])
        bib = asyncio.run(self.tools.export_citations(fmt="bibtex"))
        self.assertEqual(bib["count"], 2)
        self.assertIn("@misc{", bib["content"])
        csl = asyncio.run(self.tools.export_citations(fmt="csl", topic="projB"))
        self.assertEqual(csl["count"], 1)
        self.assertEqual(csl["items"][0]["title"], "Other")
        self.assertEqual(csl["items"][0]["archive"], "kb")
        bad = asyncio.run(self.tools.export_citations(fmt="ris"))
        self.assertFalse(bad["ok"])

    def test_dismissed_pages_excluded_from_search_but_not_cited_only(self):
        self.write_ledger(
            [
                {
                    "source": "litteraturbanken",
                    "work_id": "lb1",
                    "page": "5",
                    "quote": "known dead end",
                    "status": "dismissed",
                    "topic": "projA",
                    "page_url": "https://litteraturbanken.se/forfattare/A/titlar/T/sida/5/etext",
                }
            ]
        )
        payload = {
            "hits": 1,
            "data": [
                {
                    "source": {
                        "lbworkid": "lb1",
                        "title": "Test",
                        "shorttitle": "Test",
                        "mediatype": "etext",
                        "url": "https://litteraturbanken.se/forfattare/A/titlar/T/sida/1/etext",
                    },
                    "highlight": [
                        {"match": [{"word": "Oldenburg", "attrs": {"n": "5"}}]}
                    ],
                }
            ],
        }

        async def fake_api(method, path, params=None, body=None):
            return {"ok": True, "status": 200, "data": payload}

        self.tools._aapi_json = fake_api
        filtered = asyncio.run(self.tools.search("Oldenburg", exclude_cited=True))
        self.assertTrue(filtered.get("ok"), filtered)
        self.assertEqual(filtered["returned"], 0)
        self.assertEqual(filtered["excluded_cited"], 1)
        unfiltered = asyncio.run(self.tools.search("Oldenburg", exclude_cited=False))
        self.assertEqual(unfiltered["returned"], 1)
        # Topic scoping: a different project does not hide the page.
        other_topic = asyncio.run(self.tools.search(
            "Oldenburg", exclude_cited=True, topic="projB",
        ))
        self.assertEqual(other_topic["returned"], 1)
        same_topic = asyncio.run(self.tools.search(
            "Oldenburg", exclude_cited=True, topic="projA",
        ))
        self.assertEqual(same_topic["returned"], 0)


if __name__ == "__main__":
    unittest.main()
