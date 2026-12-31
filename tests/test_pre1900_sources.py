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


class Pre1900SourcesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = Tools()
        self.tools.valves.cache_dir = self.tmp.name
        self.tools.valves.default_min_interval_s = 0.0
        self.tools.valves.ra_min_interval_s = 0.0
        self.tools.valves.max_retries = 0

    def test_korp_kubhist2_preset_and_decade_filter(self):
        captured = {}

        async def fake_http(url, params=None):
            if url.endswith("/info"):
                return {
                    "ok": True,
                    "status": 200,
                    "data": {
                        "corpora": [
                            "KUBHIST2-AFTONBLADET-1830",
                            "KUBHIST2-AFTONBLADET-1880",
                            "KUBHIST2-DAGENSNYHETER-1890",
                            "FSV-ERIKSKRONIKAN",
                        ]
                    },
                }
            captured["params"] = params
            return {
                "ok": True,
                "status": 200,
                "data": {
                    "hits": 1,
                    "kwic": [
                        {
                            "corpus": "KUBHIST2-AFTONBLADET-1880",
                            "match": {"position": 7, "start": 0, "end": 1},
                            "structs": {"text_date": "1884-05-02", "newspaper_title": "Aftonbladet"},
                            "tokens": [{"word": "Oldenburg"}, {"word": "i"}, {"word": "Stockholm"}],
                        }
                    ],
                },
            }

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.lexicon_lookup(
            "Oldenburg", mode="corpus", preset="kubhist2_stockholm",
            from_year=1877, to_year=1899, limit=5,
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["preset"], "kubhist2_stockholm")
        self.assertNotIn("1830", captured["params"]["corpus"])
        self.assertIn("KUBHIST2-AFTONBLADET-1880", captured["params"]["corpus"])
        self.assertEqual(r["results"][0]["date"], "1884-05-02")

    def test_kb_riksdagstryck_preset(self):
        captured = {}

        async def fake_http(url, params=None):
            captured["params"] = params
            return {"ok": True, "status": 200, "data": {"total": 0, "hits": []}}

        self.tools._ahttp_json = fake_http
        r = asyncio.run(self.tools.kb_search("gulddragare", preset="riksdagstryck:borgare"))
        self.assertTrue(r.get("ok"), r)
        self.assertIn('"riksdagstryck"', captured["params"]["q"])
        self.assertIn('"Borgareståndet"', captured["params"]["q"])
        self.assertEqual(captured["params"]["from"], "1521-01-01")
        self.assertEqual(captured["params"]["to"], "1899-12-31")
        self.assertIn("riksdagstryck.kb.se", r["riksdagstryck_search_url"])

    def test_registers_sqlite_fts5_and_exclude_cited(self):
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

        r = asyncio.run(self.tools.registers_search("Stockholm", datasets=["sdhk", "rosenberg"]))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["returned"], 2)
        hit = next(x for x in r["results"] if x["dataset"] == "sdhk")
        self.assertEqual(hit["reference_code"], "SDHK 1001")

        asyncio.run(self.tools.record_citation(
            hit["work_id"], "brev om guld", source="register:sdhk",
            source_url=hit["page_url"], title=hit["title"],
        ))
        r2 = asyncio.run(self.tools.registers_search("Stockholm", exclude_cited=True))
        self.assertEqual(r2["returned"], 1)
        self.assertEqual(r2["excluded_cited"], 1)

    def test_manuscripta_and_alvin(self):
        tei = b"""<?xml version="1.0" encoding="UTF-8"?>
        <TEI xmlns="http://www.tei-c.org/ns/1.0">
          <teiHeader>
            <fileDesc>
              <titleStmt><title>Stockholms lagbok</title></titleStmt>
              <sourceDesc><msDesc>
                <msIdentifier>
                  <repository>Kungliga biblioteket</repository>
                  <idno>B 154</idno>
                </msIdentifier>
                <msContents><summary>Medeltida svensk stadslag.</summary></msContents>
                <history><origin><origDate>1450-1500</origDate></origin></history>
              </msDesc></sourceDesc>
            </fileDesc>
          </teiHeader>
        </TEI>"""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("data-master/msDescs/ms-100001.xml", tei)
        zip_bytes = buf.getvalue()

        oai_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"
                 xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/"
                 xmlns:dc="http://purl.org/dc/elements/1.1/">
          <GetRecord><record><metadata><oai_dc:dc>
            <dc:title>Brev till Stockholm 1742</dc:title>
            <dc:creator>Linné, Carl von</dc:creator>
            <dc:identifier>urn:nbn:se:alvin:portal:record-555</dc:identifier>
          </oai_dc:dc></metadata></record></GetRecord>
        </OAI-PMH>""".encode("utf-8")

        async def fake_fetch(method, url, body=None, headers=None, max_bytes=None):
            if "manuscripta" in url:
                return {"status": 200, "data": zip_bytes, "ctype": "application/zip", "error": None}
            return {"status": 200, "data": oai_xml, "ctype": "application/xml", "error": None}

        self.tools._afetch = fake_fetch
        ms = asyncio.run(self.tools.manuscripta_search("stadslag", repository="Kungliga"))
        self.assertTrue(ms.get("ok"), ms)
        self.assertEqual(ms["results"][0]["shelfmark"], "B 154")
        self.assertTrue(ms["results"][0]["iiif_manifest"].endswith("/iiif/100001/manifest.json"))

        alv = asyncio.run(self.tools.alvin_get_record("urn:nbn:se:alvin:portal:record-555"))
        self.assertTrue(alv.get("ok"), alv)
        self.assertEqual(alv["reference_code"], "urn:nbn:se:alvin:portal:record-555")
        self.assertEqual(alv["title"], "Brev till Stockholm 1742")

    def test_runeberg_search_and_read_page(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Articles.lst", "0123|Oldenburg, Carl|0123\n")
        zip_bytes = buf.getvalue()

        async def fake_fetch(method, url, body=None, headers=None, max_bytes=None):
            if "download.pl" in url:
                return {
                    "status": 200,
                    "data": zip_bytes,
                    "ctype": "application/zip",
                    "error": None,
                }
            return {
                "status": 200,
                "data": "Oldenburg, gulddragare i Stockholm.".encode("utf-8"),
                "ctype": "text/plain",
                "error": None,
            }

        self.tools._afetch = fake_fetch
        r = asyncio.run(self.tools.runeberg_search("Oldenburg", works=["sbh"]))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["returned"], 1)
        self.assertEqual(r["results"][0]["page"], "0123")

        pg = asyncio.run(self.tools.runeberg_search(volume="sbh", page="0123"))
        self.assertTrue(pg.get("ok"), pg)
        self.assertIn("gulddragare i Stockholm", pg["text"])

    def test_runeberg_prefixed_page_and_html_fallback(self):
        entries = self.tools._runeberg_parse_articles("a0001|Oldenburg, Carl|a0001\n")
        self.assertEqual(entries[0]["pages"], "a0001")

        async def fake_fetch(method, url, body=None, headers=None, max_bytes=None):
            if url.endswith(".txt"):
                return {"status": 404, "data": b"", "ctype": "text/html", "error": None}
            return {
                "status": 200,
                "data": b"<html><body><p>Oldenburg, gulddragare i Stockholm.</p></body></html>",
                "ctype": "text/html",
                "error": None,
            }

        self.tools._afetch = fake_fetch
        pg = asyncio.run(self.tools.runeberg_search(volume="sbh", page="a0001"))
        self.assertTrue(pg.get("ok"), pg)
        self.assertIn("gulddragare i Stockholm", pg["text"])


if __name__ == "__main__":
    unittest.main()
