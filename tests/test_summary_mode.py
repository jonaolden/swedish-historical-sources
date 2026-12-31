import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ingest_registers import ingest_rosenberg, ingest_sdhk, open_register_db
from swedish_historical_sources import Tools

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class SummaryModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = Tools()
        self.tools.valves.cache_dir = self.tmp.name
        self.tools.valves.default_min_interval_s = 0.0
        self.tools.valves.ra_min_interval_s = 0.0
        self.tools.valves.max_retries = 0

    def test_resolve_detail_valves_and_compact_helpers(self):
        t = self.tools
        self.assertEqual(t._resolve_detail(None), "full")
        self.assertEqual(t._resolve_detail("weird"), "full")
        for alias in ("summary", "compact", "meta", "metadata", "brief", "triage"):
            self.assertEqual(t._resolve_detail(alias), "summary")
        t.valves.default_search_detail = "summary"
        self.assertEqual(t._resolve_detail(None), "summary")
        self.assertEqual(t._resolve_detail("full"), "full")
        self.assertEqual(t._resolve_detail(None, default="full"), "full")

        item = {
            "source": "riksarkivet",
            "id": "rec1",
            "title": "T",
            "date": "1700",
            "reference_code": "R1",
            "page_url": "https://example.org/page",
            "site_url": "https://example.org/site",
            "markdown_link": "[x](https://example.org/page)",
            "archive": ["Arkiv", "Serie", "Volym", "Extra"],
            "provenance": ["P"],
            "metadata": {"k": "v"},
            "iiif_manifest": "https://example.org/manifest",
            "snippet_count": 2,
            "snippets": [
                {
                    "text": "long snippet " * 200,
                    "page": "5",
                    "pages": [{"id": "pid1", "page_url": "https://example.org/p1"}],
                    "highlights": [{"ulx": 1, "uly": 2, "lrx": 3, "lry": 4}],
                },
                {"text": "second", "page": "7"},
            ],
        }
        out = t._compact_item(item)
        self.assertEqual(out["archive"], "Arkiv / Serie / Volym")
        self.assertEqual(out["match_count"], 2)
        self.assertEqual(out["matched_pages"], ["5", "pid1", "7"])
        for key in ("site_url", "markdown_link", "snippets", "provenance", "metadata"):
            self.assertNotIn(key, out)

        karp = {
            "source": "sprakbanken",
            "lexicon": "dalin",
            "resource": "dalin",
            "baseform": "gulddragare",
            "definition": "x" * 200,
            "xml": "<entry>" + "y" * 500 + "</entry>",
            "reference_code": "dalin gulddragare",
            "page_url": "https://example.org/karp",
        }
        kout = t._compact_item(karp)
        self.assertEqual(len(kout["definition"]), 141)
        self.assertTrue(kout["definition"].endswith("…"))
        self.assertNotIn("xml", kout)

        payload = {
            "ok": True,
            "note": "n",
            "newspaper_coverage_note": "n2",
            "search_url": "u",
            "available_datasets": ["a"],
            "available_works": ["b"],
            "resources": ["c"],
            "corpora": ["x", "y", "z"],
            "corpus_hits": {"a": 0, "b": 3},
            "results": [item],
        }
        compact = t._compact_response(payload, drill_down_hint="drill")
        self.assertEqual(compact["detail"], "summary")
        self.assertEqual(compact["next_step"], "drill")
        self.assertEqual(compact["corpora_count"], 3)
        self.assertEqual(compact["corpus_hits"], {"b": 3})
        for key in (
            "note", "newspaper_coverage_note", "search_url",
            "available_datasets", "available_works", "resources", "corpora",
        ):
            self.assertNotIn(key, compact)
        self.assertNotIn("snippets", compact["results"][0])

    def test_litteraturbanken_summary(self):
        captured = {}
        payload = {
            "hits": 1,
            "data": [
                {
                    "source": {
                        "lbworkid": "lb1",
                        "title": "Oldenburgs bok",
                        "shorttitle": "Oldenburgs bok",
                        "main_author": {"full_name": "A. Author", "authorid": "a1"},
                        "sort_date": {"plain": "1890"},
                        "mediatype": "etext",
                        "url": "https://litteraturbanken.se/forfattare/a1/titlar/t1/sida/1/etext",
                    },
                    "highlight": [
                        {"match": [{"word": "Oldenburg", "attrs": {"n": "5"}}]}
                    ],
                }
            ],
        }

        async def fake_api(method, path, params=None, body=None):
            captured["params"] = params
            return {"ok": True, "status": 200, "data": payload}

        self.tools._aapi_json = fake_api
        r = asyncio.run(self.tools.search("Oldenburg", detail="summary"))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["detail"], "summary")
        self.assertIn("next_step", r)
        self.assertGreaterEqual(captured["params"]["number_of_fragments"], 10)
        item = r["results"][0]
        self.assertEqual(item["work_id"], "lb1")
        self.assertEqual(item["match_count"], 1)
        self.assertEqual(item["matched_pages"], ["5"])
        self.assertNotIn("snippets", item)
        self.assertNotIn("markdown_link", item)

    def test_kb_summary_uses_one_fragment_and_compacts(self):
        captured = {}
        payload = {
            "total": 1,
            "hits": [
                {
                    "@id": "https://data.kb.se/dark-abc/part/1/page/3",
                    "hasFilePackage": {"@id": "https://data.kb.se/dark-abc"},
                    "title": "Tidningen",
                    "isPartOf": {"title": "Stockholms Posten"},
                    "datePublished": "1850",
                    "genreForm": [{"prefLabel": {"sv": "Dagstidningar"}}],
                    "imageServiceId": "https://example.org/iiif/dark-abc",
                    "thumbnail": "https://example.org/thumb.jpg",
                    "page": 3,
                    "snippets": ["<em>Oldenburg</em> ett", "andra"],
                }
            ],
        }

        async def fake_http(url, params=None):
            captured["params"] = params
            return {"ok": True, "status": 200, "data": payload}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.kb_search("Oldenburg", detail="summary"))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(captured["params"]["number_of_fragments"], 1)
        self.assertEqual(r["detail"], "summary")
        for key in ("note", "newspaper_coverage_note", "search_url"):
            self.assertNotIn(key, r)
        item = r["results"][0]
        self.assertEqual(item["package_id"], "dark-abc")
        self.assertEqual(item["page"], 3)
        self.assertEqual(item["match_count"], 2)
        for key in (
            "snippets", "snippet", "image_service_id", "thumbnail_url",
            "image_url", "markdown_link",
        ):
            self.assertNotIn(key, item)

    def test_ra_summary_drops_highlights_and_preserves_triage_fields(self):
        payload = {
            "totalHits": 1,
            "items": [
                {
                    "id": "rec1",
                    "objectType": "Record",
                    "caption": "Oldenburgs handlingar",
                    "metadata": {
                        "referenceCode": "R 1",
                        "date": "1700",
                        "hierarchy": [{"caption": "Arkiv A"}, {"caption": "Serie B"}],
                        "provenance": [{"caption": "P"}],
                        "archivalInstitution": [{"caption": "RA"}],
                        "parish": "Stockholm",
                    },
                    "_links": {
                        "html": "https://sok.riksarkivet.se/arkiv/rec1",
                        "image": [{
                            "@id": "https://lbiiif.riksarkivet.se/arkis!A0068663/manifest"
                        }],
                    },
                    "transcribedText": {
                        "snippets": [
                            {
                                "text": "<em>Oldenburg</em> nämns",
                                "pages": [{"id": "A0068663_00018", "width": 100, "height": 100}],
                                "highlights": [[{
                                    "text": "Oldenburg",
                                    "ulx": 1, "uly": 2, "lrx": 3, "lry": 4,
                                }]],
                            }
                        ]
                    },
                }
            ],
        }

        async def fake_http(url, params=None):
            return {"ok": True, "status": 200, "data": payload}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.ra_search(
            transcribed_text="Oldenburg", detail="summary",
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["detail"], "summary")
        item = r["results"][0]
        self.assertEqual(item["id"], "rec1")
        self.assertEqual(item["archive"], "Arkiv A / Serie B")
        self.assertEqual(item["reference_code"], "R 1")
        self.assertEqual(item["match_count"], 1)
        self.assertEqual(item["matched_pages"], ["A0068663_00018"])
        self.assertEqual(
            item["iiif_manifest"],
            "https://lbiiif.riksarkivet.se/arkis!A0068663/manifest",
        )
        for key in ("snippets", "snippet", "provenance", "metadata"):
            self.assertNotIn(key, item)
        self.assertNotIn("ulx", json.dumps(item))

        # exclude_cited still filters page snippets before compaction.
        ledger = Path(self.tmp.name) / "citations.jsonl"
        ledger.write_text(json.dumps({
            "source": "riksarkivet",
            "work_id": "A0068663_00018",
            "page_url": "https://sok.riksarkivet.se/bildvisning/A0068663_00018",
        }) + "\n", encoding="utf-8")
        r2 = asyncio.run(self.tools.ra_search(
            transcribed_text="Oldenburg", exclude_cited=True, detail="summary",
        ))
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual(r2["returned"], 0)

    def test_isof_summary_skips_cards_and_place_id_drilldown(self):
        placenames = json.loads((FIXTURES / "isof_placenames.json").read_text(encoding="utf-8"))
        basis = json.loads((FIXTURES / "isof_placename_basis.json").read_text(encoding="utf-8"))
        calls = []

        async def fake_http(url, params=None):
            calls.append(url)
            if url.endswith("/v1/place-names"):
                return {"ok": True, "status": 200, "data": placenames}
            if url.endswith("/v1/place-name-basis"):
                return {"ok": True, "status": 200, "data": basis}
            return {"ok": False, "error": f"unexpected url {url}"}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.isof_search("Oldenburg", limit=2, detail="summary"))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["detail"], "summary")
        self.assertEqual(len(calls), 1)
        item = r["results"][0]
        self.assertEqual(item["id"], 1564296)
        self.assertEqual(item["work_id"], "placename:1564296")
        self.assertEqual(item["title"], "Oldenburg")
        self.assertEqual(item["parish"], "Stora Råby sn")
        self.assertIn("page_url", item)
        for key in ("cards", "note", "place_name"):
            self.assertNotIn(key, item)
        self.assertNotIn("note", r)

        drill = asyncio.run(self.tools.isof_search(place_id=1564296))
        self.assertTrue(drill.get("ok"), drill)
        self.assertEqual(drill["id"], 1564296)
        self.assertEqual(drill["work_id"], "placename:1564296")
        self.assertEqual(drill["card_count"], 1)
        self.assertEqual(drill["cards"][0]["card_id"], 1501201)
        self.assertEqual(
            drill["page_url"],
            "https://ortnamnsregistret.isof.se/place-names/1564296",
        )

        folklore_payload = {
            "metadata": {"total": 1},
            "data": [{
                "_id": "54362",
                "_source": {
                    "id": "54362",
                    "title": "Skogsrå",
                    "text": "En lång folkloretext om skogsrået.",
                    "year": "1900",
                },
            }],
        }

        async def fake_folklore(url, params=None):
            return {"ok": True, "status": 200, "data": folklore_payload}

        self.tools._ahttp_json = fake_folklore
        fol = asyncio.run(self.tools.isof_search(
            "skogsrå", dataset="folklore", limit=1, detail="summary",
        ))
        self.assertTrue(fol.get("ok"), fol)
        fitem = fol["results"][0]
        self.assertEqual(fitem["title"], "Skogsrå")
        self.assertEqual(fitem["year"], "1900")
        for key in ("text", "snippet", "places", "note"):
            self.assertNotIn(key, fitem)
        self.assertIn("detail='full'", fol["next_step"])

    def test_sprakbanken_summary_karp_and_korp(self):
        karp_payload = {
            "total": 1,
            "distribution": {"dalin": 1},
            "hits": [{
                "resource": "dalin",
                "id": "E1",
                "entry": {
                    "baseform": "gulddragare",
                    "senses": [{"definition": {"text": ["D" * 200]}}],
                    "xml": "<entry>" + "x" * 4000 + "</entry>",
                },
            }],
        }
        captured = {}

        async def fake_http(url, params=None):
            if "/karp/" in url:
                return {"ok": True, "status": 200, "data": karp_payload}
            captured["params"] = params
            return {
                "ok": True,
                "status": 200,
                "data": {
                    "hits": 1,
                    "corpus_hits": {"A": 0, "B": 2},
                    "kwic": [{
                        "corpus": "A",
                        "match": {"position": 1, "start": 0, "end": 1},
                        "tokens": [{"word": "Oldenburg"}],
                    }],
                },
            }

        self.tools._ahttp_json = fake_http
        lex = asyncio.run(self.tools.lexicon_lookup(
            "gulddragare", mode="lexicon", detail="summary",
        ))
        self.assertTrue(lex.get("ok"), lex)
        self.assertEqual(lex["detail"], "summary")
        item = lex["results"][0]
        self.assertEqual(item["resource"], "dalin")
        self.assertEqual(len(item["definition"]), 141)
        for key in ("xml", "note"):
            self.assertNotIn(key, item)
        self.assertNotIn("resources", lex)

        meta_dir = self.tools._subroot("meta")
        with open(os.path.join(meta_dir, "korp_corpora.json"), "w", encoding="utf-8") as fh:
            json.dump(["A", "B", "C"], fh)
        corp = asyncio.run(self.tools.lexicon_lookup(
            "Oldenburg", mode="corpus", limit=8, detail="summary",
        ))
        self.assertTrue(corp.get("ok"), corp)
        self.assertEqual(captured["params"]["end"], 4)
        self.assertEqual(corp["corpora_count"], 3)
        self.assertNotIn("corpora", corp)
        self.assertEqual(corp["corpus_hits"], {"B": 2})
        hit = corp["results"][0]
        self.assertEqual(hit["work_id"], "korp:A:1")
        for key in ("snippet", "text"):
            self.assertNotIn(key, hit)

    def test_registers_summary_counts_and_record_drilldown(self):
        tmp_path = Path(self.tmp.name)
        db_path = tmp_path / "registers" / "historical_registers.sqlite"
        sdhk_csv = tmp_path / "sdhk.csv"
        sdhk_csv.write_text(
            "sdhk;datering;utfärdandeort;innehåll\n"
            "1001;1475-06-12;Stockholm;Borgmästare och råd i Stockholm utfärdar brev om guld.\n",
            encoding="utf-8",
        )
        ros_csv = tmp_path / "rosenberg.csv"
        ros_csv.write_text(
            "id;ortnamn;socken;län;text\n"
            "42;Södermalm;Katarina;Stockholms stad;Stadsdel i Stockholm söder om Slussen.\n",
            encoding="utf-8",
        )
        conn = open_register_db(db_path)
        ingest_sdhk(conn, sdhk_csv)
        ingest_rosenberg(conn, ros_csv)
        conn.close()

        r = asyncio.run(self.tools.registers_search("Stockholm", detail="summary"))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["detail"], "summary")
        self.assertEqual(r["counts_by_dataset"], {"rosenberg": 1, "sdhk": 1})
        self.assertNotIn("available_datasets", r)
        self.assertIn("next_step", r)
        for hit in r["results"]:
            self.assertNotIn("snippet", hit)
            self.assertNotIn("meta", hit)
            self.assertIn("work_id", hit)
            self.assertIn("page_url", hit)

        rec = asyncio.run(self.tools.registers_search(record_id="sdhk:1001"))
        self.assertTrue(rec.get("ok"), rec)
        self.assertEqual(rec["dataset"], "sdhk")
        self.assertEqual(rec["work_id"], "sdhk:1001")
        self.assertEqual(rec["year_from"], 1475)
        self.assertIn("brev om guld", rec["body"])
        self.assertEqual(rec["reference_code"], "SDHK 1001")
        self.assertIn("page_url", rec)

        bare = asyncio.run(self.tools.registers_search(record_id="42"))
        self.assertTrue(bare.get("ok"), bare)
        self.assertEqual(bare["dataset"], "rosenberg")
        self.assertIn("Slussen", bare["body"])

    def test_ksamsok_riksdagen_manuscripta_runeberg_summary(self):
        ks_payload = {
            "result": {
                "totalHits": 1,
                "records": {"record": [{
                    "field": [
                        {"name": "itemId", "content": "http://kulturarvsdata.se/smm-sm/photo/Fo1"},
                        {"name": "itemLabel", "content": "Oldenburg"},
                        {"name": "itemDescription", "content": "<em>Oldenburg</em> foto"},
                        {"name": "url", "content": "https://digitaltmuseum.se/1"},
                    ]
                }]},
            }
        }
        captured = {}

        async def fake_ks(url, params=None):
            captured["ks"] = params
            return {"ok": True, "status": 200, "data": ks_payload}

        self.tools._ahttp_json = fake_ks
        ks = asyncio.run(self.tools.ksamsok_search("Oldenburg", detail="summary"))
        self.assertTrue(ks.get("ok"), ks)
        self.assertEqual(ks["detail"], "summary")
        kitem = ks["results"][0]
        self.assertEqual(kitem["work_id"], "http://kulturarvsdata.se/smm-sm/photo/Fo1")
        self.assertEqual(kitem["title"], "Oldenburg")
        for key in ("description", "snippet", "thumbnail_url", "image_url"):
            self.assertNotIn(key, kitem)
        self.assertNotIn("note", ks)

        rd_payload = {"dokumentlista": {
            "@traffar": "1",
            "dokument": [{
                "dok_id": "FV09132",
                "titel": "Protokoll",
                "beteckning": "132",
                "datum": "1972-12-06",
                "doktyp": "prot",
                "summary": "Om <mark>Oldenburg</mark>.",
            }],
        }}

        async def fake_rd(url, params=None):
            return {"ok": True, "status": 200, "data": rd_payload}

        self.tools._ahttp_json = fake_rd
        rd = asyncio.run(self.tools.riksdagen_search("Oldenburg", detail="summary"))
        self.assertTrue(rd.get("ok"), rd)
        ritem = rd["results"][0]
        self.assertEqual(ritem["dok_id"], "FV09132")
        self.assertEqual(ritem["document_type"], "prot")
        for key in ("snippet", "summary", "text_url", "html_url"):
            self.assertNotIn(key, ritem)
        self.assertNotIn("note", rd)

        tei = b"""<?xml version="1.0" encoding="UTF-8"?>
        <TEI xmlns="http://www.tei-c.org/ns/1.0">
          <teiHeader><fileDesc>
            <titleStmt><title>Stockholms lagbok</title></titleStmt>
            <sourceDesc><msDesc>
              <msIdentifier><repository>Kungliga biblioteket</repository><idno>B 154</idno></msIdentifier>
              <msContents><summary>Medeltida svensk stadslag.</summary></msContents>
            </msDesc></sourceDesc>
          </fileDesc></teiHeader>
        </TEI>"""
        ms_buf = io.BytesIO()
        with zipfile.ZipFile(ms_buf, "w") as zf:
            zf.writestr("data/msDescs/ms-100001.xml", tei)
        ms_zip = ms_buf.getvalue()
        rb_buf = io.BytesIO()
        with zipfile.ZipFile(rb_buf, "w") as zf:
            zf.writestr("Articles.lst", "0123|Oldenburg, Carl|0123\n")
        rb_zip = rb_buf.getvalue()

        async def fake_fetch(method, url, body=None, headers=None, max_bytes=None):
            if "manuscripta" in url:
                return {"status": 200, "data": ms_zip, "ctype": "application/zip", "error": None}
            if "download.pl" in url:
                return {"status": 200, "data": rb_zip, "ctype": "application/zip", "error": None}
            return {"status": 200, "data": b"text", "ctype": "text/plain", "error": None}

        self.tools._afetch = fake_fetch
        ms = asyncio.run(self.tools.manuscripta_search("stadslag", detail="summary"))
        self.assertTrue(ms.get("ok"), ms)
        mitem = ms["results"][0]
        self.assertEqual(mitem["shelfmark"], "B 154")
        self.assertIn("iiif_manifest", mitem)
        for key in ("summary", "snippet", "xml_url"):
            self.assertNotIn(key, mitem)

        rb = asyncio.run(self.tools.runeberg_search(
            "Oldenburg", works=["sbh"], detail="summary",
        ))
        self.assertTrue(rb.get("ok"), rb)
        self.assertEqual(rb["detail"], "summary")
        self.assertNotIn("available_works", rb)
        self.assertNotIn("note", rb)
        self.assertEqual(rb["results"][0]["page"], "0123")

    def test_search_all_defaults_to_summary_and_passes_mode(self):
        calls = {}

        def recorder(name):
            async def fn(*args, **kwargs):
                calls[name] = kwargs
                return {"ok": True, "source": name}
            return fn

        names = [
            "search", "kb_search", "ra_search", "ksamsok_search", "isof_search",
            "riksdagen_search", "registers_search", "manuscripta_search",
            "runeberg_search", "lexicon_lookup",
        ]
        for name in names:
            setattr(self.tools, name, recorder(name))
        sources = [
            "litteraturbanken", "kb", "riksarkivet", "ksamsok", "isof",
            "riksdagen", "registers", "manuscripta", "runeberg", "kubhist2",
        ]
        res = asyncio.run(self.tools.search_all("Oldenburg", sources=sources))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["detail"], "summary")
        self.assertEqual(set(calls), set(names))
        for name, kwargs in calls.items():
            self.assertEqual(kwargs.get("detail"), "summary", name)
        self.assertEqual(calls["kb_search"].get("level"), "work")

        calls.clear()
        res_full = asyncio.run(self.tools.search_all(
            "Oldenburg", sources=["lb", "kb", "ra"], detail="full",
        ))
        self.assertTrue(res_full["ok"], res_full)
        self.assertEqual(res_full["detail"], "full")
        self.assertEqual(calls["kb_search"].get("level"), "page")
        for name in ("search", "kb_search", "ra_search"):
            self.assertEqual(calls[name].get("detail"), "full")

    def test_valve_default_summary_applies_to_direct_search(self):
        self.tools.valves.default_search_detail = "summary"
        payload = {"result": {"totalHits": 0, "records": {"record": []}}}

        async def fake_http(url, params=None):
            return {"ok": True, "status": 200, "data": payload}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.ksamsok_search("Oldenburg"))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["detail"], "summary")


if __name__ == "__main__":
    unittest.main()
