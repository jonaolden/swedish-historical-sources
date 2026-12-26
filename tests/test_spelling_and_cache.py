import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from swedish_historical_sources import Tools


def jpeg_response(data_suffix: bytes = b"") -> dict:
    return {
        "status": 200,
        "data": b"\xff\xd8\xff\xe0" + data_suffix,
        "ctype": "image/jpeg",
        "error": None,
        "truncated": False,
        "expected": None,
        "headers": {},
    }


class SpellingAndCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = Tools()
        self.tools.valves.cache_dir = self.tmp.name
        self.tools.valves.default_min_interval_s = 0.0
        self.tools.valves.ra_min_interval_s = 0.0
        self.tools.valves.max_retries = 0

    def test_expand_swedish_spelling(self):
        self.assertIn("öfver", self.tools._expand_swedish_spelling("över"))
        self.assertIn("bref", self.tools._expand_swedish_spelling("brev"))
        self.assertIn("hvad", self.tools._expand_swedish_spelling("vad"))
        self.assertIn("qvarn", self.tools._expand_swedish_spelling("kvarn"))
        self.assertIn("tryk", self.tools._expand_swedish_spelling("tryck"))
        self.assertIn("der", self.tools._expand_swedish_spelling("där"))
        self.assertEqual(self.tools._expand_swedish_spelling(""), [])
        self.assertEqual(self.tools._expand_swedish_spelling("å"), ["å"])
        # Multi-word terms are not orthographically expanded.
        self.assertEqual(
            self.tools._expand_swedish_spelling("över gården"),
            ["över gården"],
        )

    def test_expand_query_only_for_single_terms(self):
        q, expanded = self.tools._expand_query_for_search("över", True)
        self.assertEqual(q, "(över OR öfver)")
        self.assertEqual(expanded, q)
        q2, exp2 = self.tools._expand_query_for_search("över", False)
        self.assertEqual(q2, "över")
        self.assertIsNone(exp2)
        q3, exp3 = self.tools._expand_query_for_search('"över"', True)
        self.assertEqual(q3, '"över"')
        self.assertIsNone(exp3)
        q4, exp4 = self.tools._expand_query_for_search("över OR brev", True)
        self.assertEqual(q4, "över OR brev")
        self.assertIsNone(exp4)

    def test_prune_image_cache_removes_oldest_and_keeps_ledger(self):
        self.tools.valves.max_cache_mb = 1
        root = self.tools._root()
        pages = os.path.join(root, "pages")
        kb_pages = self.tools._subroot("kb", "pages")
        ra_pages = self.tools._subroot("ra", "pages")
        self.tools._subroot("meta")
        files = [
            (os.path.join(pages, "old.jpg"), 1000),
            (os.path.join(kb_pages, "mid.jpg"), 2000),
            (os.path.join(ra_pages, "new.jpg"), 3000),
        ]
        size = 600 * 1024
        for path, mtime in files:
            with open(path, "wb") as fh:
                fh.write(b"x" * size)
            os.utime(path, (mtime, mtime))
        ledger = os.path.join(root, "citations.jsonl")
        with open(ledger, "w", encoding="utf-8") as fh:
            fh.write('{"source":"kb","work_id":"dark-abc","page":"3","quote":"q"}\n')
        meta = os.path.join(root, "meta", "keep.json")
        with open(meta, "w", encoding="utf-8") as fh:
            fh.write("{}")

        self.tools._prune_image_cache()

        self.assertFalse(os.path.exists(files[0][0]))
        self.assertFalse(os.path.exists(files[1][0]))
        self.assertTrue(os.path.exists(files[2][0]))
        self.assertTrue(os.path.exists(ledger))
        self.assertTrue(os.path.exists(meta))
        with open(ledger, "r", encoding="utf-8") as fh:
            self.assertIn("dark-abc", fh.read())

    def test_kb_image_service_only_produces_distinct_filenames(self):
        calls = []

        def fake_fetch(method, url, body=None, headers=None):
            calls.append(url)
            return jpeg_response(url.encode("utf-8"))

        self.tools._fetch = fake_fetch
        r1 = asyncio.run(self.tools.kb_get_page_image(
            "", page=1, width=800, return_base64=False,
            image_service_id="https://data.kb.se/iiif/3/dark-1/0001.jp2",
        ))
        r2 = asyncio.run(self.tools.kb_get_page_image(
            "", page=1, width=800, return_base64=False,
            image_service_id="https://data.kb.se/iiif/3/dark-1/0002.jp2",
        ))
        self.assertTrue(r1.get("ok"), r1)
        self.assertTrue(r2.get("ok"), r2)
        self.assertNotEqual(r1["image_path"], r2["image_path"])
        self.assertIn("svc-", os.path.basename(r1["image_path"]))
        self.assertIn("svc-", os.path.basename(r2["image_path"]))
        self.assertIn("/full/800,/0/default.jpg", r1["image_url"])
        self.assertFalse(r1.get("cache_hit"))
        self.assertTrue(os.path.exists(r1["image_path"]))
        self.assertTrue(os.path.exists(r2["image_path"]))
        # Second fetch of the same service is a cache hit.
        before = len(calls)
        r3 = asyncio.run(self.tools.kb_get_page_image(
            "", page=1, width=800, return_base64=False,
            image_service_id="https://data.kb.se/iiif/3/dark-1/0001.jp2",
        ))
        self.assertTrue(r3.get("cache_hit"))
        self.assertEqual(len(calls), before)
        self.assertEqual(r3["image_path"], r1["image_path"])

    def test_kb_region_crop_url_and_cache_suffix(self):
        self.tools._fetch = lambda method, url, body=None, headers=None: jpeg_response(url.encode())
        r = asyncio.run(self.tools.kb_get_page_image(
            "", page=1, width=800, return_base64=False,
            image_service_id="https://data.kb.se/iiif/3/dark-1/0001.jp2",
            region="100,200,300,50", padding=50,
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertIn("/50,150,400,150/400,/0/default.jpg", r["image_url"])
        self.assertIn("-r", os.path.basename(r["image_path"]))
        self.assertEqual(r["region"], "50,150,400,150")
        # Crops larger than requested width keep the requested width.
        self.assertEqual(self.tools._iiif_size("50,150,400,150", 400), "400,")
        self.assertEqual(self.tools._iiif_size("50,150,1000,150", 800), "800,")
        self.assertEqual(self.tools._iiif_size("full", 1200), "1200,")

    def test_kb_png_response_ctype_data_uri_and_cache(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        calls = []

        async def fake_afetch(method, url, body=None, headers=None):
            calls.append(url)
            return {
                "status": 200, "data": png, "ctype": "image/png",
                "error": None, "headers": {},
            }

        self.tools._afetch = fake_afetch
        r = asyncio.run(self.tools.kb_get_page_image(
            "", page=1, width=600, region="0,0,300,100", padding=0,
            image_service_id="https://data.kb.se/iiif/3/dark-1/0001.jp2",
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertIn("/0,0,300,100/300,/0/default.jpg", r["image_url"])
        self.assertEqual(r["content_type"], "image/png")
        self.assertTrue(r["data_uri"].startswith("data:image/png;base64,"))
        self.assertFalse(r.get("cache_hit"))
        r2 = asyncio.run(self.tools.kb_get_page_image(
            "", page=1, width=600, region="0,0,300,100", padding=0,
            image_service_id="https://data.kb.se/iiif/3/dark-1/0001.jp2",
        ))
        self.assertTrue(r2.get("cache_hit"))
        self.assertEqual(r2["content_type"], "image/png")
        self.assertTrue(r2["data_uri"].startswith("data:image/png;base64,"))
        self.assertEqual(len(calls), 1)

    def test_fetch_tracks_final_url_and_byte_cap(self):
        class FakeResponse:
            status = 200
            headers = {"Content-Type": "image/jpeg"}

            def geturl(self):
                return "https://ia123.us.archive.org/page.jpg"

            def read(self, n=-1):
                self.read_n = n
                return b"\xff\xd8\xff" + b"x" * 10

            def close(self):
                pass

        fake = FakeResponse()
        with mock.patch("urllib.request.urlopen", return_value=fake):
            r = self.tools._fetch("GET", "https://archive.org/page.jpg", max_bytes=10)
        self.assertEqual(fake.read_n, 11)
        self.assertEqual(r["final_url"], "https://ia123.us.archive.org/page.jpg")
        self.assertTrue(r["data"].startswith(b"\xff\xd8\xff"))

    def test_fetch_scan_image_allowlist_cache_and_inline_data(self):
        calls = []
        captured = {}

        async def fake_afetch(method, url, body=None, headers=None, max_bytes=None):
            calls.append(url)
            captured["max_bytes"] = max_bytes
            out = jpeg_response(url.encode("utf-8"))
            out["final_url"] = url
            return out

        self.tools._afetch = fake_afetch
        r = asyncio.run(self.tools.fetch_scan_image(
            "https://runeberg.org/img/fcstorborg/0220.1.jpg",
            alt="Forsstrand page 190",
        ))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["source"], "scan_image")
        self.assertEqual(r["content_type"], "image/jpeg")
        self.assertEqual(captured["max_bytes"], 12 * 1024 * 1024)
        self.assertTrue(r["data_uri"].startswith("data:image/jpeg;base64,"))
        self.assertIn("![Forsstrand page 190]", r["image_markdown"])
        self.assertIn("display_file", r["note"])
        self.assertTrue(os.path.exists(r["image_path"]))
        self.assertFalse(r.get("cache_hit"))
        # Cached image is reused without another HTTP request.
        r2 = asyncio.run(self.tools.fetch_scan_image(
            "https://runeberg.org/img/fcstorborg/0220.1.jpg",
        ))
        self.assertTrue(r2.get("cache_hit"))
        self.assertEqual(len(calls), 1)
        # Non-allowlisted hosts are rejected, including substring lookalikes.
        for bad_host in ("example.com", "notarchive.org"):
            bad = asyncio.run(self.tools.fetch_scan_image(
                f"https://{bad_host}/scan.jpg",
            ))
            self.assertFalse(bad.get("ok"))
            self.assertIn("allowlisted", bad.get("error", ""))
        # Post-redirect off-domain hops are rejected.
        async def fake_redirect(method, url, body=None, headers=None, max_bytes=None):
            out = jpeg_response(b"redirect")
            out["final_url"] = "https://evil.example/scan.jpg"
            return out

        self.tools._afetch = fake_redirect
        bad_redirect = asyncio.run(self.tools.fetch_scan_image(
            "https://archive.org/download/item/page.jpg",
        ))
        self.assertFalse(bad_redirect.get("ok"))
        self.assertIn("redirected to a non-allowlisted host", bad_redirect.get("error", ""))
        # Non-image responses are rejected.
        async def fake_html(method, url, body=None, headers=None, max_bytes=None):
            return {
                "status": 200, "data": b"<html>not an image</html>",
                "ctype": "text/html", "error": None, "truncated": False,
                "expected": None, "headers": {}, "final_url": url,
            }

        self.tools._afetch = fake_html
        bad2 = asyncio.run(self.tools.fetch_scan_image(
            "https://archive.org/download/item/page.jpg",
        ))
        self.assertFalse(bad2.get("ok"))
        self.assertIn("not a supported image", bad2.get("error", ""))

    def test_lb_get_page_image_caches_work_info_and_meta(self):
        work_info = {
            "data": [
                {
                    "lbworkid": "lb1",
                    "title": "Testverk",
                    "mediatype": "faksimil",
                    "has_epub": False,
                    "pages": [{"pagename": "1", "imagenumber": 1}],
                    "width": {"size_4": 1000},
                    "faksimil_sizes": [3],
                    "url": "/forfattare/A/titlar/T/sida/1/faksimil",
                }
            ]
        }
        calls = []

        def fake_fetch(method, url, body=None, headers=None):
            calls.append(url)
            if "get_work_info" in url:
                return {
                    "status": 200, "data": json.dumps(work_info).encode("utf-8"),
                    "ctype": "application/json", "error": None,
                    "truncated": False, "expected": None, "headers": {},
                }
            if "/txt/lb1/" in url:
                return jpeg_response(url.encode("utf-8"))
            return {"status": 404, "data": b"", "ctype": "text/plain",
                    "error": None, "truncated": False, "expected": None, "headers": {}}

        self.tools._fetch = fake_fetch
        r1 = asyncio.run(self.tools.get_page_image(
            "lb1", 1, size=4, return_base64=False,
        ))
        self.assertTrue(r1.get("ok"), r1)
        self.assertEqual(r1["source"], "litteraturbanken")
        self.assertFalse(r1.get("cache_hit"))
        self.assertTrue(os.path.exists(r1["image_path"]))
        with open(os.path.join(self.tmp.name, "meta", "lb1.json"), "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        self.assertEqual(len(meta.get("faksimil_pages") or []), 1)
        self.assertEqual(meta.get("faksimil_width"), {"size_4": 1000})
        self.assertEqual(meta.get("faksimil_sizes"), [3])
        info_calls = [u for u in calls if "get_work_info" in u]
        self.assertEqual(len(info_calls), 1)

        r2 = asyncio.run(self.tools.get_page_image(
            "lb1", 1, size=4, return_base64=False,
        ))
        self.assertTrue(r2.get("ok"), r2)
        self.assertTrue(r2.get("cache_hit"))
        # Cached meta avoids another /get_work_info request.
        info_calls2 = [u for u in calls if "get_work_info" in u]
        self.assertEqual(len(info_calls2), 1)
        self.assertEqual(r2["image_path"], r1["image_path"])

        # bool must not be treated as ordinal 1.
        rbool = asyncio.run(self.tools.get_page_image(
            "lb1", True, size=4, return_base64=False,
        ))
        self.assertFalse(rbool.get("ok"))
        self.assertIn("not found", rbool.get("error", ""))


if __name__ == "__main__":
    unittest.main()
