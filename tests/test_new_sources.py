import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from swedish_historical_sources import Tools

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class NewSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = Tools()
        self.tools.valves.cache_dir = self.tmp.name
        self.tools.valves.default_min_interval_s = 0.0
        self.tools.valves.ra_min_interval_s = 0.0
        self.tools.valves.max_retries = 0

    def test_ksamsok_search_normalization_and_exclude_cited(self):
        captured = {}
        payload = {
            "result": {
                "totalHits": 1,
                "records": {
                    "record": [
                        {
                            "field": [
                                {"name": "itemId", "content": "http://kulturarvsdata.se/smm-sm/photo/Fo217071"},
                                {"name": "itemLabel", "content": "Oldenburg"},
                                {"name": "itemDescription", "content": "Foto av <em>Oldenburg</em>"},
                                {"name": "itemType", "content": "Foto"},
                                {"name": "thumbnail", "content": "https://example.org/thumb.jpg"},
                                {"name": "lowresSource", "content": "https://example.org/low.jpg"},
                                {"name": "url", "content": "https://digitaltmuseum.se/021015715293"},
                                {"name": "placeName", "content": "Oldenburg"},
                                {"name": "itemLicense", "content": "http://kulturarvsdata.se/resurser/License#cc0"},
                                {"name": "serviceOrganization", "content": "SMM"},
                            ]
                        }
                    ]
                },
            }
        }

        async def fake_http(url, params=None):
            captured["url"] = url
            captured["params"] = params
            return {"ok": True, "status": 200, "data": payload}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.ksamsok_search(
            "Oldenburg", place="Oldenburg", has_image=True, limit=5,
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["returned"], 1)
        self.assertEqual(r["total_hits"], 1)
        self.assertIn('text="Oldenburg"', captured["params"]["query"])
        self.assertIn('placeName="Oldenburg"', captured["params"]["query"])
        self.assertIn("thumbnailExists=j", captured["params"]["query"])
        item = r["results"][0]
        self.assertEqual(item["source"], "ksamsok")
        self.assertEqual(item["work_id"], "http://kulturarvsdata.se/smm-sm/photo/Fo217071")
        self.assertEqual(item["title"], "Oldenburg")
        self.assertIn("**Oldenburg**", item["description"])
        self.assertEqual(item["thumbnail_url"], "https://example.org/thumb.jpg")
        self.assertEqual(item["image_url"], "https://example.org/low.jpg")
        self.assertEqual(item["license"], "http://kulturarvsdata.se/resurser/License#cc0")
        self.assertEqual(item["page_url"], "https://digitaltmuseum.se/021015715293")
        self.assertIn("markdown_link", item)

        asyncio.run(self.tools.record_citation(
            item["work_id"], "Foto av Oldenburg", source="ksamsok",
            source_url=item["page_url"], title=item["title"],
            reference_code=item["work_id"],
        ))
        r2 = asyncio.run(self.tools.ksamsok_search(
            "Oldenburg", limit=5, exclude_cited=True,
        ))
        self.assertEqual(r2["returned"], 0)
        self.assertEqual(r2["excluded_cited"], 1)

    def test_isof_placenames_cards_and_exclude_cited(self):
        placenames = json.loads((FIXTURES / "isof_placenames.json").read_text(encoding="utf-8"))
        basis = json.loads((FIXTURES / "isof_placename_basis.json").read_text(encoding="utf-8"))
        calls = []

        async def fake_http(url, params=None):
            calls.append((url, params))
            if url.endswith("/v1/place-names"):
                return {"ok": True, "status": 200, "data": placenames}
            if url.endswith("/v1/place-name-basis"):
                return {"ok": True, "status": 200, "data": basis}
            return {"ok": False, "error": f"unexpected url {url}"}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.isof_search("Oldenburg", limit=2))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["source"], "isof")
        self.assertEqual(r["dataset"], "placenames")
        self.assertEqual(r["returned"], 2)
        self.assertEqual(r["total_hits"], 2)
        first = r["results"][0]
        self.assertEqual(first["id"], 1564296)
        self.assertEqual(first["work_id"], "placename:1564296")
        self.assertEqual(first["place_name"], "Oldenburg")
        self.assertEqual(first["parish"], "Stora Råby sn")
        self.assertEqual(first["page_url"], "https://ortnamnsregistret.isof.se/place-names/1564296")
        self.assertEqual(len(first["cards"]), 1)
        card = first["cards"][0]
        self.assertEqual(card["card_id"], 1501201)
        self.assertEqual(card["evidence_year_oldest"], "1684")
        self.assertEqual(
            card["image_url"],
            "https://placenameservice.isof.se/v1/place-name-basis/1501201/image/front-side",
        )
        self.assertEqual(calls[0][1]["place-name"], "Oldenburg")
        self.assertEqual(calls[0][1]["place-name-search-type"], "Contains")

        asyncio.run(self.tools.record_citation(
            first["work_id"], "Oldenburg", source="isof",
            source_url=first["page_url"], title="Oldenburg",
        ))
        r2 = asyncio.run(self.tools.isof_search("Oldenburg", limit=2, exclude_cited=True))
        self.assertEqual(r2["returned"], 1)
        self.assertEqual(r2["excluded_cited"], 1)
        self.assertEqual(r2["results"][0]["id"], 1565313)

    def test_isof_folklore_normalization(self):
        payload = {
            "metadata": {"total": {"value": 1, "relation": "eq"}},
            "data": [
                {
                    "_id": "54362",
                    "_source": {
                        "id": "54362",
                        "title": "Skogsrå",
                        "text": "En käring fick påhälsning av skogsråa.",
                        "year": None,
                        "approvedate": "1900-01-01T00:00:00",
                        "places": [
                            {
                                "name": "Älgå sn",
                                "county": "Värmlands län",
                                "landskap": "Värmland",
                                "harad": "Jösse hd",
                                "location": {"lat": 59.64389, "lon": 12.475},
                            }
                        ],
                        "source": "Carl-Martin Bergstrand 1948",
                        "archive": {"archive": "Institutet för språk och folkminnen"},
                    },
                }
            ],
        }

        async def fake_http(url, params=None):
            return {"ok": True, "status": 200, "data": payload}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.isof_search("skogsrå", dataset="folklore", limit=1))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["dataset"], "folklore")
        self.assertEqual(r["total_hits"], 1)
        item = r["results"][0]
        self.assertEqual(item["source"], "isof")
        self.assertEqual(item["id"], "54362")
        self.assertEqual(item["work_id"], "folklore:54362")
        self.assertEqual(item["title"], "Skogsrå")
        self.assertIn("skogsråa", item["text"])
        self.assertEqual(item["year"], "1900")
        self.assertEqual(item["page_url"], "https://sagenkartan.isof.se/#/records/54362")
        self.assertEqual(item["places"][0]["name"], "Älgå sn")
        self.assertEqual(item["places"][0]["latitude"], 59.64389)

    def test_riksdagen_search_and_dok_text(self):
        captured = {}
        payload = {
            "dokumentlista": {
                "@traffar": "1",
                "@sidor": "1",
                "dokument": [
                    {
                        "dok_id": "FV09132",
                        "titel": "Riksdagens protokoll 1972:132",
                        "beteckning": "132",
                        "rm": "1972",
                        "datum": "1972-12-06",
                        "doktyp": "prot",
                        "organ": "Kammaren",
                        "summary": "Man hade tänkt sig att <mark>Oldenburg</mark> skulle få möjlighet.",
                    }
                ],
            }
        }

        async def fake_http(url, params=None):
            captured["url"] = url
            captured["params"] = params
            return {"ok": True, "status": 200, "data": payload}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.riksdagen_search(
            "Oldenburg", doktyp="prot", from_date="1972", to_date="1972", limit=5,
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["returned"], 1)
        self.assertEqual(r["total_hits"], 1)
        self.assertEqual(captured["url"], "https://data.riksdagen.se/dokumentlista/")
        self.assertEqual(captured["params"]["from"], "1972-01-01")
        self.assertEqual(captured["params"]["tom"], "1972-12-31")
        self.assertEqual(captured["params"]["doktyp"], "prot")
        item = r["results"][0]
        self.assertEqual(item["source"], "riksdagen")
        self.assertEqual(item["work_id"], "FV09132")
        self.assertEqual(item["dok_id"], "FV09132")
        self.assertEqual(item["reference_code"], "132")
        self.assertEqual(item["date"], "1972-12-06")
        self.assertIn("**Oldenburg**", item["snippet"])
        self.assertEqual(
            item["page_url"],
            "https://www.riksdagen.se/sv/dokument-och-lagar/dokument/FV09132/",
        )
        self.assertEqual(item["text_url"], "https://data.riksdagen.se/dokument/FV09132.text")

        async def fake_fetch(method, url, body=None, headers=None):
            return {
                "status": 200,
                "data": b"<dokumentstatus><dokument>Hej Oldenburg</dokument></dokumentstatus>",
                "ctype": "text/plain", "error": None, "headers": {},
            }

        self.tools._afetch = fake_fetch
        txt = asyncio.run(self.tools.riksdagen_search(dok_id="FV09132"))
        self.assertTrue(txt.get("ok"), txt)
        self.assertIn("Hej Oldenburg", txt["text"])
        self.assertEqual(txt["dok_id"], "FV09132")

        asyncio.run(self.tools.record_citation(
            "FV09132", "Hej Oldenburg", source="riksdagen",
            source_url=item["page_url"], title=item["title"],
        ))
        r2 = asyncio.run(self.tools.riksdagen_search(
            "Oldenburg", limit=5, exclude_cited=True,
        ))
        self.assertEqual(r2["returned"], 0)
        self.assertEqual(r2["excluded_cited"], 1)

    def test_sprakbanken_lexicon_and_corpus(self):
        karp_payload = {
            "total": 1,
            "distribution": {"dalin": 1},
            "hits": [
                {
                    "resource": "dalin",
                    "id": "E1",
                    "entry": {
                        "baseform": "gulddragare",
                        "partOfSpeech": "nn",
                        "gram": ["m. 5."],
                        "senses": [
                            {"definition": {"text": ["Handtverkare, som utdrager guld till fina trådar."]}}
                        ],
                        "xml": "<entry><def>Handtverkare, som utdrager guld till fina trådar.</def></entry>",
                    },
                }
            ],
        }

        async def fake_http(url, params=None):
            if "/karp/" in url:
                return {"ok": True, "status": 200, "data": karp_payload}
            if url.endswith("/query"):
                return {
                    "ok": True,
                    "status": 200,
                    "data": {
                        "hits": 1,
                        "corpus_hits": {"KUBHIST2-STOCKHOLMSPOSTEN-1800": 1},
                        "kwic": [
                            {
                                "corpus": "KUBHIST2-STOCKHOLMSPOSTEN-1800",
                                "match": {"position": 42, "start": 1, "end": 3},
                                "tokens": [
                                    {"word": "Hertigen"},
                                    {"word": "af"},
                                    {"word": "Oldenburg"},
                                    {"word": "och"},
                                ],
                            }
                        ],
                    },
                }
            return {"ok": False, "error": f"unexpected url {url}"}

        self.tools._ahttp_json = fake_http
        lex = asyncio.run(self.tools.lexicon_lookup("gulddragare", mode="lexicon", limit=2))
        self.assertTrue(lex.get("ok"), lex)
        self.assertEqual(lex["source"], "sprakbanken")
        self.assertIn("https://svenska.se/saob/?sok=gulddragare", lex["saob_url"])
        self.assertEqual(lex["returned"], 1)
        item = lex["results"][0]
        self.assertEqual(item["source"], "sprakbanken")
        self.assertEqual(item["resource"], "dalin")
        self.assertEqual(item["baseform"], "gulddragare")
        self.assertEqual(item["definition"], "Handtverkare, som utdrager guld till fina trådar.")
        self.assertIn("/karp/v7/entries/dalin/E1", item["page_url"])

        meta_dir = self.tools._subroot("meta")
        with open(os.path.join(meta_dir, "korp_corpora.json"), "w", encoding="utf-8") as fh:
            json.dump(["KUBHIST2-STOCKHOLMSPOSTEN-1800"], fh)
        corp = asyncio.run(self.tools.lexicon_lookup("Oldenburg", mode="corpus", limit=2))
        self.assertTrue(corp.get("ok"), corp)
        self.assertEqual(corp["mode"], "corpus")
        self.assertEqual(corp["total_hits"], 1)
        self.assertEqual(corp["returned"], 1)
        hit = corp["results"][0]
        self.assertEqual(hit["corpus"], "KUBHIST2-STOCKHOLMSPOSTEN-1800")
        self.assertIn("**af Oldenburg**", hit["snippet"])
        self.assertIn("saob_url", corp)

    def test_authority_external_parsers_and_resolve_person(self):
        libris_payload = {
            "totalItems": 1,
            "items": [
                {
                    "@id": "https://libris.kb.se/c9prv8dw4nhccx1#it",
                    "@type": "Person",
                    "familyName": "Linné",
                    "givenName": "Carl von",
                    "lifeSpan": "1707-1778",
                    "description": ["Naturforskare."],
                    "exactMatch": [{"@id": "http://www.wikidata.org/entity/Q1043"}],
                    "hasVariant": [
                        {"familyName": "Linnæus", "givenName": "Carolus", "lifeSpan": "1707-1778"}
                    ],
                }
            ],
        }

        async def fake_http(url, params=None):
            return {"ok": True, "status": 200, "data": libris_payload}

        self.tools._ahttp_json = fake_http
        lib = asyncio.run(self.tools._libris_authority_search("Carl von Linné"))
        self.assertTrue(lib.get("ok"), lib)
        self.assertEqual(lib["results"][0]["wikidata_id"], "Q1043")
        self.assertEqual(lib["results"][0]["family_name"], "Linné")
        self.assertEqual(lib["results"][0]["url"], "https://libris.kb.se/c9prv8dw4nhccx1")

        wd_payload = {
            "results": {
                "bindings": [
                    {
                        "item": {"value": "http://www.wikidata.org/entity/Q1043"},
                        "itemLabel": {"value": "Carl von Linné"},
                        "sbl": {"value": "10735"},
                        "skbl": {"value": "abc"},
                        "lb": {"value": "LinnéCarl"},
                        "alvin": {"value": "urn:nbn:se:alvin:portal:123"},
                        "nad": {"value": "SE/RA/123"},
                    }
                ]
            }
        }

        async def fake_fetch(method, url, body=None, headers=None):
            self.assertIn("query.wikidata.org", url)
            self.assertIn("application/sparql-results+json", (headers or {}).get("Accept", ""))
            return {
                "status": 200, "data": json.dumps(wd_payload).encode("utf-8"),
                "ctype": "application/json", "error": None, "headers": {},
            }

        self.tools._afetch = fake_fetch
        wd = asyncio.run(self.tools._wikidata_authority_search("Carl von Linné"))
        self.assertTrue(wd.get("ok"), wd)
        row = wd["results"][0]
        self.assertEqual(row["wikidata_id"], "Q1043")
        self.assertEqual(row["sbl_url"], "https://sok.riksarkivet.se/Sbl/Mobil/Artikel/10735")
        self.assertEqual(row["skbl_url"], "https://skbl.se/sv/artikel/abc")
        self.assertEqual(row["litteraturbanken_url"], "https://litteraturbanken.se/forfattare/Linn%C3%A9Carl")
        self.assertIn("runeberg.org/search", row["runeberg_search_url"])

    def test_resolve_person_local_plus_external_and_search_all(self):
        async def fake_api(method, path, params=None, body=None):
            self.assertEqual(path, "/get_authors")
            return {
                "ok": True, "status": 200,
                "data": {"data": [
                    {
                        "authorid": "L1",
                        "full_name": "Carl von Linné",
                        "surname": "Linné",
                        "birth": {"plain": "1707"},
                        "death": {"plain": "1778"},
                        "wikidata": {"wikidata_id": "Q1043", "sbl_link": "https://example/sbl"},
                    }
                ]},
            }

        async def fake_external(name, limit=8):
            return {
                "libris": [{"libris_id": "x", "family_name": "Linné"}],
                "wikidata": [{"wikidata_id": "Q1043", "sbl_url": "https://sok.riksarkivet.se/Sbl/Mobil/Artikel/10735"}],
                "runeberg_search_url": "https://runeberg.org/search/?q=" + name,
                "sbl_url": "https://sok.riksarkivet.se/Sbl/Mobil/Artikel/10735",
            }

        self.tools._aapi_json = fake_api
        self.tools._authority_external_lookup = fake_external
        r = asyncio.run(self.tools.resolve_person("Carl von Linné", limit=3))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["n_candidates"], 1)
        self.assertEqual(r["candidates"][0]["authorid"], "L1")
        self.assertEqual(len(r["libris"]), 1)
        self.assertEqual(len(r["wikidata"]), 1)
        self.assertEqual(r["sbl_url"], "https://sok.riksarkivet.se/Sbl/Mobil/Artikel/10735")
        self.assertIn("runeberg_search_url", r)

        async def fake_search(q, **kwargs):
            return {"ok": True, "source": "litteraturbanken", "query": q}

        async def fake_kb(q, **kwargs):
            return {"ok": True, "source": "kb", "query": q}

        async def fake_ra(**kwargs):
            return {"ok": True, "source": "riksarkivet", "query": kwargs.get("transcribed_text")}

        async def fake_fail(q, **kwargs):
            raise RuntimeError("boom")

        self.tools.search = fake_search
        self.tools.kb_search = fake_kb
        self.tools.ra_search = fake_ra
        self.tools.isof_search = fake_fail
        res = asyncio.run(self.tools.search_all(
            "Oldenburg", sources=["lb", "kb", "ra", "isof"], limit_per_source=2,
        ))
        self.assertTrue(res["ok"])
        self.assertEqual(res["sources"]["litteraturbanken"]["query"], "Oldenburg")
        self.assertEqual(res["sources"]["kb"]["query"], "Oldenburg")
        self.assertEqual(res["sources"]["riksarkivet"]["query"], "Oldenburg")
        self.assertFalse(res["sources"]["isof"]["ok"])
        self.assertIn("RuntimeError: boom", res["sources"]["isof"]["error"])


if __name__ == "__main__":
    unittest.main()
