"""Curated pre-1900 Swedish reference works on Projekt Runeberg (source='runeberg')."""

from __future__ import annotations

import io
import json
import os
import re
import time
import urllib.parse
import zipfile
from typing import Any, Dict, List, Optional

RUNEBERG_BASE_URL = "https://runeberg.org"
RUNEBERG_SHELF: Dict[str, Dict[str, Any]] = {
    "sbh": {
        "title": "Svenskt biografiskt handlexikon (1906, covering pre-1900 Swedes)",
        "volumes": ["sbh"],
    },
    "hgsl": {
        "title": "Historiskt-geografiskt och statistiskt lexikon öfver Sverige (1859-1870)",
        "volumes": [f"hgsl/{i}" for i in range(1, 8)],
    },
    "rosenberg": {
        "title": "Rosenbergs geografiskt-statistiskt handlexikon (1882-1883)",
        "volumes": ["rosenberg/1", "rosenberg/2"],
    },
    "nf1": {
        "title": "Nordisk familjebok, 1st ed. (1876-1899)",
        "volumes": [f"nf{a}{b}" for a in ("a",) for b in "abcdefghijklmnopqrst"],
    },
    "statskal_1881": {
        "title": "Sveriges statskalender 1881",
        "volumes": ["statskal/1881"],
    },
}


class RunebergMixin:
    """Headword search and page reading for pre-1900 Projekt Runeberg works."""

    @staticmethod
    def _runeberg_decode(raw: bytes) -> str:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("iso-8859-1", errors="replace")

    @staticmethod
    def _runeberg_parse_articles(raw_text: str) -> List[Dict[str, str]]:
        entries: List[Dict[str, str]] = []
        for line in raw_text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            if len(parts) < 2:
                continue
            slug = parts[0].strip()
            heading = parts[1].strip()
            pages = parts[2].strip() if len(parts) > 2 else ""
            if not pages and re.fullmatch(r"[A-Za-z]?\d{4}(?:\.html)?", slug):
                pages = slug.removesuffix(".html")
            entries.append({"slug": slug, "heading": heading, "pages": pages})
        return entries

    async def _runeberg_volume_articles(
        self, volume: str, refresh: bool = False,
    ) -> List[Dict[str, str]]:
        cache_dir = self._subroot("runeberg")
        cache_path = os.path.join(cache_dir, f"{self._safe_id(volume)}_articles.json")
        if not refresh and os.path.exists(cache_path) and (time.time() - os.path.getmtime(cache_path)) < 30 * 86400:
            try:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, list):
                    return cached
            except Exception:
                pass
        vol = volume.strip("/")
        url = (
            f"{RUNEBERG_BASE_URL}/download.pl?"
            + urllib.parse.urlencode({"mode": "txtzip", "work": vol})
        )
        r = await self._afetch("GET", url, headers={"Accept": "application/zip,*/*"})
        raw = b""
        if r.get("status") == 200 and r.get("data"):
            try:
                with zipfile.ZipFile(io.BytesIO(r["data"])) as zf:
                    lst_names = [
                        n for n in zf.namelist()
                        if os.path.basename(n).lower() == "articles.lst"
                    ]
                    if lst_names:
                        raw = zf.read(lst_names[0])
            except Exception:
                raw = b""
        if not raw:
            fallback = f"{RUNEBERG_BASE_URL}/{vol}/Articles.lst"
            r = await self._afetch("GET", fallback, headers={"Accept": "text/plain,*/*"})
            if r.get("status") != 200 or not r.get("data"):
                return []
            raw = r["data"]
        entries = self._runeberg_parse_articles(self._runeberg_decode(raw))
        try:
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(entries, fh, ensure_ascii=False)
        except Exception:
            pass
        return entries

    async def _runeberg_read_page(self, volume: str, page: str) -> Dict[str, Any]:
        vol = volume.strip("/")
        tok = re.sub(r"[^0-9A-Za-z_-]", "", str(page or "").strip().removesuffix(".html"))
        if not vol or not tok:
            return {"ok": False, "source": "runeberg", "error": "volume and page are required"}
        txt_url = f"{RUNEBERG_BASE_URL}/{vol}/{tok}.txt"
        html_url = f"{RUNEBERG_BASE_URL}/{vol}/{tok}.html"
        r = await self._afetch("GET", txt_url, headers={"Accept": "text/plain,*/*"})
        if r.get("status") == 200 and r.get("data"):
            text = self._runeberg_decode(r["data"]).strip()
        else:
            r = await self._afetch("GET", html_url, headers={"Accept": "text/html,*/*"})
            if r.get("status") != 200 or not r.get("data"):
                return {
                    "ok": False, "source": "runeberg", "work_id": vol, "page": tok,
                    "status": r.get("status"),
                    "error": r.get("error") or f"Runeberg HTTP {r.get('status')}",
                    **self._make_link(html_url, f"Runeberg {vol}", tok),
                }
            text = self._strip_html(self._runeberg_decode(r["data"])).strip()
        out: Dict[str, Any] = {
            "ok": True,
            "source": "runeberg",
            "work_id": vol,
            "page": tok,
            "text": text[:20000],
            "text_chars": len(text),
            "truncated": len(text) > 20000,
            "reference_code": f"runeberg:{vol}/{tok}",
            "note": "OCR text from Projekt Runeberg; verify against the page facsimile at page_url (or fetch_scan_image).",
        }
        out.update(self._make_link(html_url, f"Runeberg {vol}", tok))
        return out

    async def runeberg_search(
        self,
        q: str = "",
        works: Optional[List[str]] = None,
        volume: Optional[str] = None,
        page: Optional[str] = None,
        limit: int = 10,
        exclude_cited: bool = False,
        topic: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search headwords in curated pre-1900 Runeberg works, or read one page.
        works defaults to ['sbh','hgsl','rosenberg'] (also 'nf1','statskal_1881').
        Pass volume and page (without q) to read OCR text. detail='summary'|'full'.
        """
        if volume and page and not (q or "").strip():
            return await self._runeberg_read_page(volume, page)
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "runeberg", "error": "q, or volume and page, is required"}
        try:
            limit = max(1, min(50, int(limit)))
        except Exception:
            return {"ok": False, "source": "runeberg", "error": "limit must be an integer"}
        mode = self._resolve_detail(detail)

        selected = [str(w).strip().lower() for w in (works or ["sbh", "hgsl", "rosenberg"])]
        q_folded = self._fold(q, "diacritics")
        cited = self._cited_index(topic=topic) if exclude_cited else None

        results: List[Dict[str, Any]] = []
        excluded = 0
        for work_key in selected:
            spec = RUNEBERG_SHELF.get(work_key)
            if not spec:
                continue
            for vol in spec["volumes"]:
                entries = await self._runeberg_volume_articles(vol)
                for entry in entries:
                    if q_folded not in self._fold(entry["heading"], "diacritics"):
                        continue
                    slug = entry["slug"]
                    first_page = entry["pages"].split()[0] if entry["pages"] else ""
                    page_url = (
                        f"{RUNEBERG_BASE_URL}/{vol}/{first_page}.html"
                        if first_page
                        else f"{RUNEBERG_BASE_URL}/{vol}/{slug}"
                    )
                    if cited is not None and self._generic_is_cited(
                        cited, "runeberg", vol, page=first_page or slug, page_url=page_url,
                    ):
                        excluded += 1
                        continue
                    item: Dict[str, Any] = {
                        "source": "runeberg",
                        "work_key": work_key,
                        "work_id": vol,
                        "title": entry["heading"],
                        "page": first_page or None,
                        "pages": entry["pages"] or None,
                        "reference_code": f"runeberg:{vol}/{first_page or slug}",
                    }
                    item.update(self._make_link(page_url, f"{entry['heading']} ({vol})", first_page or None))
                    results.append({k: v for k, v in item.items() if v is not None})
                    if len(results) >= limit:
                        break
                if len(results) >= limit:
                    break

        out: Dict[str, Any] = {
            "ok": True,
            "source": "runeberg",
            "query": q,
            "works_searched": selected,
            "available_works": sorted(RUNEBERG_SHELF.keys()),
            "returned": len(results),
            "results": results,
            "note": "Use runeberg_search(volume=work_id, page=page) to read OCR text, or open page_url to verify the scan.",
        }
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = excluded
        if mode == "summary":
            return self._compact_response(
                out,
                drill_down_hint=(
                    "Use runeberg_search(volume='<work_id>', page='<page>') to "
                    "read the OCR text of a relevant entry."
                ),
            )
        return out
