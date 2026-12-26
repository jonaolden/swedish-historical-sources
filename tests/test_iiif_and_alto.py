import asyncio
import hashlib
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


class IIIFAndAltoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = Tools()
        self.tools.valves.cache_dir = self.tmp.name
        self.tools.valves.default_min_interval_s = 0.0
        self.tools.valves.ra_min_interval_s = 0.0

    def test_iiif_region_xywh_with_padding_and_clamp(self):
        seg, suffix = self.tools._iiif_region(
            "100,200,300,50", padding=50, canvas_w=1000, canvas_h=1000,
        )
        self.assertEqual(seg, "50,150,400,150")
        self.assertTrue(suffix.startswith("-r"))
        # No clipping on a smaller canvas: width/height stop at canvas edge.
        seg2, _ = self.tools._iiif_region(
            "100,200,300,50", padding=50, canvas_w=400, canvas_h=1000,
        )
        self.assertEqual(seg2, "50,150,350,150")

    def test_iiif_region_riksarkivet_ulx_uly_lrx_lry(self):
        seg, suffix = self.tools._iiif_region([100, 200, 400, 250], padding=50)
        self.assertEqual(seg, "50,150,400,150")
        str_seg, str_suffix = self.tools._iiif_region(
            "[100, 200, 400, 250]", padding=50,
        )
        same_seg, same_suffix = self.tools._iiif_region(
            "100,200,300,50", padding=50,
        )
        self.assertEqual(seg, same_seg)
        self.assertEqual(str_seg, same_seg)
        self.assertEqual(suffix, same_suffix)
        self.assertEqual(str_suffix, same_suffix)

    def test_iiif_region_full_and_pct(self):
        self.assertEqual(self.tools._iiif_region(None), ("full", ""))
        self.assertEqual(self.tools._iiif_region("full"), ("full", ""))
        seg, suffix = self.tools._iiif_region("pct:10,10,50,50")
        self.assertEqual(seg, "pct:10,10,50,50")
        self.assertTrue(suffix.startswith("-r"))

    def _write_manifest_and_alto(self, manifest_url: str, alto_url: str):
        manifest = {
            "manifest_url": manifest_url,
            "manifest_title": "Testmanifest",
            "canvases": [
                {
                    "page_index": 1,
                    "page_id": "A0068663_00001",
                    "label": "Bild 1",
                    "viewer_url": None,
                    "source_reference": "SE/RA/420422/01/E VI a 2 aa/173",
                    "rights": "Public Domain Mark",
                    "width": 1000,
                    "height": 1500,
                    "image_service_id": "https://lbiiif.riksarkivet.se/iiif/3/arkis!A0068663_00001",
                    "image_url": None,
                    "alto_url": alto_url,
                    "canvas_id": "https://lbiiif.riksarkivet.se/arkis!A0068663/canvas/1",
                }
            ],
        }
        mdir = self.tools._subroot("ra", "manifests")
        digest = hashlib.sha1(manifest_url.encode("utf-8")).hexdigest()
        with open(os.path.join(mdir, digest + ".json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
        adir = self.tools._subroot("ra", "alto")
        key = hashlib.sha1(alto_url.encode("utf-8")).hexdigest()[:16]
        alto_bytes = (FIXTURES / "alto_sample.xml").read_bytes()
        with open(os.path.join(adir, key + ".xml"), "wb") as fh:
            fh.write(alto_bytes)

    def test_ra_get_page_image_caps_crop_width_and_accepts_png(self):
        manifest_url = "https://lbiiif.riksarkivet.se/arkis!A0068663/manifest"
        alto_url = "https://sok.riksarkivet.se/dokument/alto/A006/A0068663/A0068663_00001.xml"
        self._write_manifest_and_alto(manifest_url, alto_url)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        calls = []

        async def fake_afetch(method, url, body=None, headers=None, max_bytes=None):
            calls.append(url)
            return {
                "status": 200, "data": png, "ctype": "image/png",
                "error": None, "headers": {}, "final_url": url,
            }

        self.tools._afetch = fake_afetch
        res = asyncio.run(self.tools.ra_get_page_image(
            manifest_url, "A0068663_00001", width=1200, region="100,200,300,40",
            padding=0,
        ))
        self.assertTrue(res.get("ok"), res)
        self.assertIn("/100,200,300,40/300,/0/default.jpg", res["image_url"])
        self.assertEqual(res["content_type"], "image/png")
        self.assertTrue(res["data_uri"].startswith("data:image/png;base64,"))
        # A cached PNG is still recognized as PNG (not JPEG) on the second call.
        res2 = asyncio.run(self.tools.ra_get_page_image(
            manifest_url, "A0068663_00001", width=1200, region="100,200,300,40",
            padding=0,
        ))
        self.assertTrue(res2.get("cache_hit"))
        self.assertEqual(res2["content_type"], "image/png")
        self.assertTrue(res2["data_uri"].startswith("data:image/png;base64,"))
        self.assertEqual(len(calls), 1)

    def test_ra_get_page_text_reads_full_alto_and_lines(self):
        manifest_url = "https://lbiiif.riksarkivet.se/arkis!A0068663/manifest"
        alto_url = "https://sok.riksarkivet.se/dokument/alto/A006/A0068663/A0068663_00001.xml"
        self._write_manifest_and_alto(manifest_url, alto_url)
        res = asyncio.run(self.tools.ra_get_page_text(
            manifest_url, "A0068663_00001", include_lines=True,
        ))
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["source"], "riksarkivet")
        self.assertEqual(res["line_count"], 15)
        self.assertEqual(len(res["lines"]), 15)
        self.assertEqual(res["lines"][0]["text"], "Gulddragaren i Stockholm")
        self.assertEqual(res["lines"][0]["xywh"], "100,200,300,40")
        self.assertEqual(res["lines"][-1]["text"], "femtonde raden")
        self.assertEqual(res["source_reference"], "SE/RA/420422/01/E VI a 2 aa/173")
        self.assertEqual(res["rights"], "Public Domain Mark")
        self.assertIn("Gulddragaren i Stockholm\nandra raden", res["text"])
        self.assertTrue(res["text"].endswith("femtonde raden"))
        self.assertEqual(
            res["page_url"], "https://sok.riksarkivet.se/bildvisning/A0068663_00001",
        )
        self.assertIn("markdown_link", res)

    def test_ra_get_page_text_omits_lines_by_default(self):
        manifest_url = "https://lbiiif.riksarkivet.se/arkis!A0068663/manifest"
        alto_url = "https://sok.riksarkivet.se/dokument/alto/A006/A0068663/A0068663_00001.xml"
        self._write_manifest_and_alto(manifest_url, alto_url)
        res = asyncio.run(self.tools.ra_get_page_text(
            manifest_url, 1, include_lines=False,
        ))
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["line_count"], 15)
        self.assertNotIn("lines", res)

    def test_ra_get_page_text_missing_alto(self):
        manifest_url = "https://lbiiif.riksarkivet.se/arkis!A0068663/manifest"
        alto_url = "https://sok.riksarkivet.se/dokument/alto/A006/A0068663/A0068663_00001.xml"
        self._write_manifest_and_alto(manifest_url, alto_url)
        mdir = self.tools._subroot("ra", "manifests")
        digest = hashlib.sha1(manifest_url.encode("utf-8")).hexdigest()
        path = os.path.join(mdir, digest + ".json")
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data["canvases"][0]["alto_url"] = None
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        res = asyncio.run(self.tools.ra_get_page_text(manifest_url, 1))
        self.assertFalse(res.get("ok"))
        self.assertIn("no ALTO", res.get("error", ""))


if __name__ == "__main__":
    unittest.main()
