"""KB Digitalt / data.kb.se search, content search and IIIF page images."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple, Union


KB_SEARCH_URL = "https://data.kb.se/search"
KB_OBJECT_URL = "https://data.kb.se"
KB_SITE_URL = "https://digitalt.kb.se"
KB_TIDNINGAR_URL = "https://tidningar.kb.se"
KB_GENRE_ALIASES = {
    "newspaper": "Dagstidningar",
    "newspapers": "Dagstidningar",
    "tidningar": "Dagstidningar",
    "literature": "Skönlitteratur",
    "fiction": "Skönlitteratur",
    "skönlitteratur": "Skönlitteratur",
    "skonlitteratur": "Skönlitteratur",
    "manuscript": "Handskrifter",
    "manuscripts": "Handskrifter",
    "handskrifter": "Handskrifter",
    "portrait": "Porträtt",
    "portraits": "Porträtt",
    "porträtt": "Porträtt",
    "photograph": "Fotografier (påsiktsbilder)",
    "photographs": "Fotografier (påsiktsbilder)",
    "map": "Kartor",
    "maps": "Kartor",
    "drawing": "Teckningar",
    "drawings": "Teckningar",
    "poster": "Affischer",
    "posters": "Affischer",
}


class KBMixin:
    """KB Digitalt search and image methods."""

    @staticmethod
    def _kb_year_date(value: Any, end: bool = False) -> Optional[str]:
        if value is None:
            return None
        s = str(value).strip()
        if not s:
            return None
        if re.fullmatch(r"\d{4}", s):
            return f"{s}-12-31" if end else f"{s}-01-01"
        return s

    @staticmethod
    def _kb_package_id(hit: Dict[str, Any]) -> Optional[str]:
        candidates: List[str] = []
        fp = hit.get("hasFilePackage")
        if isinstance(fp, dict) and fp.get("@id"):
            candidates.append(str(fp.get("@id")))
        if hit.get("@id"):
            candidates.append(str(hit.get("@id")))
        for raw in candidates:
            m = re.search(r"(dark-[A-Za-z0-9]+)", raw)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _kb_page_url(hit: Dict[str, Any], q: Optional[str] = None) -> Optional[str]:
        raw = hit.get("@id")
        if not raw:
            return None
        path = urllib.parse.urlparse(str(raw)).path.lstrip("/")
        if not path:
            return None
        url = KB_SITE_URL.rstrip("/") + "/" + path
        if q and q.strip() and q.strip() != "*":
            url += "?q=" + urllib.parse.quote(q.strip(), safe="")
        return url

    def _kb_package_index_path(self, package_id: str) -> str:
        cache_dir = self._subroot("kb", "manifests")
        return os.path.join(cache_dir, f"{self._safe_id(package_id)}.json")

    def _kb_index_from_meta(
        self, package_id: str, meta: Dict[str, Any],
    ) -> Dict[str, Any]:
        title = self._clean_text(meta.get("name") or meta.get("title") or "") or package_id
        files: List[str] = []
        for f in meta.get("includes") or []:
            if isinstance(f, dict):
                fn = str(f.get("fileName") or "").strip().lstrip("/")
                if fn and fn.lower().endswith((".jp2", ".jpg", ".jpeg", ".tif", ".tiff")):
                    files.append(fn)
        files.sort()
        data: Dict[str, Any] = {
            "package_id": package_id,
            "title": title,
            "files": files,
            "page_count": len(files),
        }
        if "accessAllowed" in meta:
            data["accessAllowed"] = meta.get("accessAllowed")
        return data

    def _kb_read_package_cache(self, package_id: str) -> Optional[Dict[str, Any]]:
        path = self._kb_package_index_path(package_id)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                cached = json.load(fh)
        except Exception:
            return None
        if isinstance(cached, dict) and isinstance(cached.get("files"), list):
            return cached
        return None

    def _kb_write_package_cache(self, package_id: str, data: Dict[str, Any]) -> None:
        try:
            with open(self._kb_package_index_path(package_id), "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
        except Exception:
            pass

    def _kb_package_index(self, package_id: str) -> Dict[str, Any]:
        """Cached KB package metadata index: {title, accessAllowed, files}."""
        package_id = (package_id or "").strip()
        if not package_id:
            return {"ok": False, "error": "package_id is required"}
        cached = self._kb_read_package_cache(package_id)
        if cached is not None:
            return {"ok": True, "data": cached, "cached": True}
        meta_url = (KB_OBJECT_URL.rstrip("/") + "/"
                    + urllib.parse.quote(package_id, safe="") + ".jsonld")
        mr = self._http_json(meta_url)
        if not mr.get("ok"):
            return mr
        meta = mr.get("data") if isinstance(mr.get("data"), dict) else {}
        data = self._kb_index_from_meta(package_id, meta)
        self._kb_write_package_cache(package_id, data)
        return {"ok": True, "data": data, "cached": False}

    async def _akb_package_index(self, package_id: str) -> Dict[str, Any]:
        package_id = (package_id or "").strip()
        if not package_id:
            return {"ok": False, "error": "package_id is required"}
        cached = self._kb_read_package_cache(package_id)
        if cached is not None:
            return {"ok": True, "data": cached, "cached": True}
        meta_url = (KB_OBJECT_URL.rstrip("/") + "/"
                    + urllib.parse.quote(package_id, safe="") + ".jsonld")
        mr = await self._ahttp_json(meta_url)
        if not mr.get("ok"):
            return mr
        meta = mr.get("data") if isinstance(mr.get("data"), dict) else {}
        data = self._kb_index_from_meta(package_id, meta)
        self._kb_write_package_cache(package_id, data)
        return {"ok": True, "data": data, "cached": False}

    def _kb_normalize_hit(
        self, hit: Dict[str, Any], q: str, level: str,
    ) -> Dict[str, Any]:
        title = self._clean_text(hit.get("title")) or ""
        pub = hit.get("isPartOf") if isinstance(hit.get("isPartOf"), dict) else {}
        pub_title = self._clean_text(pub.get("title")) or ""
        issue = hit.get("isIssueOfEdition") if isinstance(hit.get("isIssueOfEdition"), dict) else {}
        place = None
        manufacture = issue.get("manufacture") if isinstance(issue.get("manufacture"), dict) else {}
        pl = manufacture.get("place") if isinstance(manufacture.get("place"), dict) else {}
        if pl.get("label"):
            place = self._clean_text(pl.get("label"))
        contributors: List[str] = []
        for c in hit.get("contribution") or []:
            if not isinstance(c, dict):
                continue
            for a in c.get("agent") or []:
                if isinstance(a, dict):
                    nm = self._clean_text(a.get("displayName") or a.get("name"))
                    if nm and nm not in contributors:
                        contributors.append(nm)
        genres: List[str] = []
        for g in hit.get("genreForm") or []:
            if not isinstance(g, dict):
                continue
            lab = g.get("prefLabel") if isinstance(g.get("prefLabel"), dict) else {}
            val = lab.get("sv") or lab.get("en")
            if val and val not in genres:
                genres.append(str(val))
        snippets: List[str] = []
        for s in hit.get("snippets") or []:
            if isinstance(s, str) and s.strip():
                snippets.append(self._marked_text(s))
        image_service = hit.get("imageServiceId")
        thumbnail = hit.get("thumbnail")
        image_url = None
        if image_service:
            image_url = str(image_service).rstrip("/") + "/full/1200,/0/default.jpg"
            if not thumbnail:
                thumbnail = str(image_service).rstrip("/") + "/full/200,/0/default.jpg"
        page = hit.get("page")
        part = hit.get("part")
        package_id = self._kb_package_id(hit)
        page_url = self._kb_page_url(hit, q if level == "page" else None)
        label = title or pub_title or package_id or "KB"
        out: Dict[str, Any] = {
            "source": "kb",
            "id": hit.get("@id"),
            "package_id": package_id,
            "title": title or pub_title,
            "publication": pub_title or None,
            "date": hit.get("datePublished"),
            "place": place,
            "contributors": contributors or None,
            "genre": genres or None,
            "page": page,
            "part": part,
            "snippets": snippets or None,
        }
        if snippets:
            out["snippet"] = snippets[0]
        if image_url:
            out["image_url"] = image_url
        if thumbnail:
            out["thumbnail_url"] = thumbnail
        if image_service:
            out["image_service_id"] = image_service
        if page_url:
            out.update(self._make_link(page_url, label, page if level == "page" else None))
        if level == "page" and package_id:
            out["work_url"] = f"{KB_SITE_URL}/{package_id}"
        return {k: v for k, v in out.items() if v is not None}

    async def kb_search(
        self, q: str, level: str = "page", media: Optional[str] = None,
        publication: Optional[str] = None, field: Optional[str] = None,
        from_date: Optional[str] = None, to_date: Optional[str] = None,
        sort: str = "relevance", limit: int = 10, offset: int = 0,
        snippets: int = 5, exclude_cited: bool = False,
        expand_spelling: bool = False, topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search KB Digitalt / data.kb.se (digitized literature, newspapers, collections).

        This is the KB source in this tool (source='kb').  One API covers KB's
        digitized collections (early printed books, fiction, manuscripts, maps,
        portraits, posters, photographs, official publications) and digitized
        Swedish newspapers.  Use `level='page'` (default) to find mentions with
        OCR snippets and a direct link to the cited page; use `level='work'` to
        find whole works/objects by metadata (useful for images, maps, etc.).
        For a known package use kb_search_content() and kb_get_page_image().

        Coverage: the open API contains digitized newspapers 1645-1876.
        Newspapers 1877 to about 1926 are searchable/viewable page by page on
        tidningar.kb.se but are not in this open API; younger material is
        restricted.  Later-date newspaper searches include a tidningar search
        URL in the result.  OCR of historical print contains errors; verify
        quotations on the page image before recording a citation.

        Args:
          q: query string; KB supports AND/OR/NOT, "exact phrase" and
             wildcards where indexed.  Try historical spelling variants.
          level: 'page' (default, page-level full text + snippets) or 'work'
             (package-level works/objects, e.g. portraits/photos/maps).
          media: optional genre filter, e.g. 'Dagstidningar', 'Skönlitteratur',
             'Handskrifter', 'Porträtt', 'Kartor', 'Teckningar', 'Affischer';
             aliases like 'newspapers', 'literature', 'manuscripts', 'portraits'
             are accepted.
          publication: optional exact newspaper/periodical title filter, e.g.
             'Stockholms Posten (Online)'.
          field: optional metadata field: title, contribution, or subject.
          from_date / to_date: year or ISO date; YYYY becomes YYYY-01-01 /
             YYYY-12-31.
          sort: relevance, date_asc, date_desc, title_asc, title_desc, random.
          limit: 1-50 results; offset for paging; snippets: fragments per page
             (1-10).
          exclude_cited: when True (with level='page'), omit page results whose
             page is already recorded in the whole citation ledger (all chats);
             scans extra API results to fill `limit`. Use after earlier searches
             to surface only new pages. Default False. Work-level search returns
             packages, not pages, and is not page-filtered.
        Every result carries source='kb', package_id, page_url/markdown_link
        (direct to the cited page), image_url and OCR snippets.
        """
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "kb", "error": "empty query"}
        search_q, expanded_query = self._expand_query_for_search(q, expand_spelling)
        level = (level or "page").strip().lower()
        if level not in ("page", "work"):
            return {"ok": False, "source": "kb",
                    "error": "level must be 'page' or 'work'"}
        field_name = (field or "").strip().lower()
        if field_name and field_name not in ("title", "contribution", "subject"):
            return {"ok": False, "source": "kb",
                    "error": "field must be title, contribution or subject"}
        try:
            limit = max(1, min(50, int(limit)))
            offset = max(0, int(offset))
            snips = max(1, min(10, int(snippets)))
        except Exception:
            return {"ok": False, "source": "kb",
                    "error": "limit, offset and snippets must be integers"}
        genre = None
        if media:
            media_s = str(media).strip()
            genre = KB_GENRE_ALIASES.get(media_s.casefold(), media_s)
        sort_map = {
            "relevance": "relevance",
            "date_asc": "datePublished",
            "date_desc": "-datePublished",
            "title_asc": "title",
            "title_desc": "-title",
            "random": "random",
        }
        sort_key = sort_map.get((sort or "relevance").strip().lower())
        if not sort_key:
            return {"ok": False, "source": "kb",
                    "error": "sort must be relevance, date_asc, date_desc, title_asc, title_desc or random"}
        from_d = self._kb_year_date(from_date, end=False)
        to_d = self._kb_year_date(to_date, end=True)
        if from_d and to_d and from_d > to_d:
            return {"ok": False, "source": "kb",
                    "error": "from_date is after to_date"}
        base_params: Dict[str, Any] = {
            "q": search_q,
            "searchGranularity": "part" if level == "page" else "package",
            "number_of_fragments": snips,
            "_sort": sort_key,
        }
        if genre:
            base_params["genreForm"] = genre
        if publication:
            base_params["isPartOf"] = publication
        if field_name:
            base_params["_field"] = field_name
        if from_d:
            base_params["from"] = from_d
        if to_d:
            base_params["to"] = to_d
        cited = self._cited_index(topic=topic) if exclude_cited else None
        page_filter = cited is not None and level == "page"
        excluded_keys: set = set()
        results: List[Dict[str, Any]] = []
        total = 0
        raw_offset = offset
        raw_end = offset
        attempts = 0
        warning: Optional[str] = None
        while True:
            remaining = limit - len(results)
            if remaining <= 0:
                break
            fetch_n = remaining
            if page_filter:
                cited_n = len(cited["kb"]) + len(cited["kb_unknown_part"])
                fetch_n = min(50, remaining + min(cited_n, 50))
            params = dict(base_params)
            params["limit"] = fetch_n
            params["offset"] = raw_offset
            r = await self._ahttp_json(KB_SEARCH_URL, params)
            if not r.get("ok"):
                if attempts == 0 and not results:
                    err = dict(r)
                    err["source"] = "kb"
                    return err
                warning = str(r.get("error") or "KB search request failed")
                break
            payload = r.get("data") if isinstance(r.get("data"), dict) else {}
            if attempts == 0:
                try:
                    total = int(payload.get("total") or 0)
                except Exception:
                    total = 0
            raw_hits = payload.get("hits") if isinstance(payload.get("hits"), list) else []
            if not raw_hits:
                raw_end = raw_offset
                break
            batch_start = raw_offset
            processed = 0
            for hit in raw_hits:
                if len(results) >= limit:
                    break
                processed += 1
                if not isinstance(hit, dict):
                    continue
                item = self._kb_normalize_hit(hit, q, level)
                if page_filter:
                    key = self._kb_page_key(
                        item.get("package_id"), item.get("page_url"),
                        item.get("page"), item.get("part"),
                    )
                    if self._kb_is_cited(cited, key):
                        if key:
                            excluded_keys.add(key)
                        continue
                results.append(item)
            raw_end = batch_start + processed
            raw_offset = raw_end
            attempts += 1
            if (not page_filter or raw_end >= total
                    or len(results) >= limit or attempts >= 6):
                break
            if processed == 0:
                break
        has_more = raw_end < total
        out: Dict[str, Any] = {
            "ok": True,
            "source": "kb",
            "query": q,
            "level": level,
            "total": total,
            "returned": len(results),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": raw_end if has_more else None,
            "results": results,
        }
        if expanded_query:
            out["expanded_query"] = expanded_query
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = len(excluded_keys)
            if level == "work":
                out["cited_filter_note"] = (
                    "exclude_cited filters page-level results (level='page'); "
                    "level='work' returns whole packages and was not page-filtered."
                )
        if warning:
            out["warning"] = warning
        ui_params: Dict[str, Any] = {"q": q}
        if genre:
            ui_params["genreForm"] = genre
        out["search_url"] = KB_SITE_URL + "/search?" + urllib.parse.urlencode(ui_params)
        if level == "page" and results:
            out["note"] = ("Snippets are OCR text; historical spelling and fraktur "
                           "can be misread. Verify quotations with kb_get_page_image() "
                           "before recording a citation.")
        def _year(v: Optional[str]) -> Optional[int]:
            m = re.match(r"(\d{4})", str(v or ""))
            return int(m.group(1)) if m else None
        yf, yt = _year(from_d), _year(to_d)
        newspaper_query = genre == "Dagstidningar" or bool(publication)
        hit_news = any("Dagstidningar" in (x.get("genre") or []) for x in results)
        late = bool((yt and yt > 1876) or (yf and yf > 1876))
        if newspaper_query or hit_news or late:
            out["newspaper_coverage_note"] = (
                "KB's open API contains digitized newspapers 1645-1876. "
                "Newspapers from 1877 to about 1926 are searchable/readable page by page "
                "on tidningar.kb.se but are not in the open search API; newspapers "
                "younger than 100 years are restricted to KB/library terminals. "
                "Present tidningar_search_url to the user as a clickable browser link; "
                "do not fetch it with fetch_url (tidningar.kb.se is a JavaScript SPA "
                "and returns only its title index to plain HTTP)."
            )
            tparams: Dict[str, Any] = {"q": q}
            if from_d:
                tparams["from"] = from_d
            if to_d:
                tparams["to"] = to_d
            out["tidningar_search_url"] = (KB_TIDNINGAR_URL + "/search?"
                                           + urllib.parse.urlencode(tparams))
        return out

    async def kb_search_content(self, package_id: str, q: str) -> Dict[str, Any]:
        """Search inside one digitized KB work/issue (IIIF Content Search).

        Use after a kb_search hit to locate exact OCR matches with surrounding
        context and highlight coordinates (source='kb').  `package_id` is the
        KB package id (e.g. 'dark-6950142'); `q` is the word or phrase.
        Returns matches with match/context, xywh coordinates, image service id,
        and page_url/markdown_link to the page.  This endpoint returns matches
        only, not the full page text; inspect the page with kb_get_page_image().
        """
        package_id = (package_id or "").strip()
        q = (q or "").strip()
        if not package_id or not q:
            return {"ok": False, "source": "kb",
                    "error": "package_id and q are required"}
        url = f"{KB_SEARCH_URL}/content/{urllib.parse.quote(package_id, safe='')}"
        r = await self._ahttp_json(url, {"q": q})
        if not r.get("ok"):
            err = dict(r)
            err["source"] = "kb"
            err["package_id"] = package_id
            return err
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        raw_items = [x for x in (payload.get("items") or []) if isinstance(x, dict)]
        by_xywh: Dict[str, Dict[str, Any]] = {}
        for it in raw_items:
            target = str(it.get("target") or "")
            m = re.search(r"#xywh=([^&#]+)", target)
            if m:
                by_xywh[m.group(1)] = it
        matches: List[Dict[str, Any]] = []

        def _add_match(match: str, context: str, xywh: Optional[str],
                       img_target: str) -> None:
            m2 = re.search(r"_(\d+)\.jp2$", urllib.parse.unquote(img_target), re.I)
            page_no = int(m2.group(1)) if m2 else None
            page_url = (f"{KB_SITE_URL}/{package_id}/part/1/page/{page_no}"
                        if page_no else f"{KB_SITE_URL}/{package_id}")
            mo: Dict[str, Any] = {
                "match": match,
                "context": context or match,
                "xywh": xywh,
                "page": page_no,
                "image_service_id": img_target or None,
            }
            mo.update(self._make_link(page_url, package_id, page_no))
            matches.append({k: v for k, v in mo.items() if v is not None})

        for page in payload.get("annotations") or []:
            if not isinstance(page, dict):
                continue
            for ann in page.get("items") or []:
                if not isinstance(ann, dict):
                    continue
                target = ann.get("target") if isinstance(ann.get("target"), dict) else {}
                source = str(target.get("source") or "")
                m = re.search(r"#xywh=([^&#]+)", source)
                xywh = m.group(1) if m else None
                sel = next((s for s in (target.get("selector") or [])
                            if isinstance(s, dict) and s.get("type") == "TextQuoteSelector"), {})
                prefix = str(sel.get("prefix") or "")
                exact = str(sel.get("exact") or "")
                suffix = str(sel.get("suffix") or "")
                extra = by_xywh.get(xywh) if xywh else None
                if not exact and extra:
                    body = extra.get("body") if isinstance(extra.get("body"), dict) else {}
                    exact = str(body.get("value") or "")
                if not exact:
                    continue
                img_target = ""
                if extra:
                    img_target = str(extra.get("target") or "").split("#", 1)[0]
                if not img_target:
                    candidate = source.split("#", 1)[0]
                    img_target = "" if candidate.endswith("/annotation") else candidate
                context = ""
                if prefix or suffix:
                    context = (prefix + "**" + exact + "**" + suffix).strip()
                _add_match(exact.strip(), context, xywh, img_target)
        if not matches:
            for it in raw_items:
                body = it.get("body") if isinstance(it.get("body"), dict) else {}
                exact = str(body.get("value") or "").strip()
                if not exact:
                    continue
                target = str(it.get("target") or "")
                m = re.search(r"#xywh=([^&#]+)", target)
                xywh = m.group(1) if m else None
                _add_match(exact, exact, xywh, target.split("#", 1)[0])
        return {
            "ok": True,
            "source": "kb",
            "package_id": package_id,
            "query": q,
            "total_matches": len(matches),
            "matches": matches,
            "viewer_url": f"{KB_SITE_URL}/{package_id}",
            "note": ("Coordinates use the IIIF image; verify matches on the page image "
                     "with kb_get_page_image(package_id, page)."),
        }

    async def kb_get_page_image(
        self, package_id: str, page: Union[int, str] = 1, part: int = 1,
        width: int = 1200, return_base64: bool = True,
        image_service_id: Optional[str] = None,
        region: Optional[str] = None,
        padding: int = 120,
    ) -> Dict[str, Any]:
        """Download one page image from KB Digitalt as JPEG (source='kb').

        `package_id` is the KB package id from kb_search results (e.g.
        'dark-6950142'); `page` is the 1-based page ordinal in the package
        (use the `page` field from a hit, not a printed page label).  `part` is
        normally 1 and is used in the viewer link.  `width` is 200-2000 px.
        `image_service_id` can override package lookup if already known.
        `region` crops with the IIIF Image API: pass the xywh string from
        kb_search_content() (e.g. '100,200,300,50'), or a bracketed string
        '[ulx,uly,lrx,lry]'; `padding` adds pixels of context around the region.

        By default return_base64=True returns a data_uri that Open WebUI
        displays as an image in chat; the result also includes image_url,
        image_markdown (embed in the final answer) and page_url/markdown_link.
        Verify OCR text on this image before recording a citation.
        """
        package_id = (package_id or "").strip()
        if not package_id and not image_service_id:
            return {"ok": False, "source": "kb",
                    "error": "package_id or image_service_id is required"}
        try:
            width = max(200, min(2000, int(width)))
            part = max(1, int(part))
        except Exception:
            return {"ok": False, "source": "kb",
                    "error": "width and part must be integers"}
        title = ""
        files: List[str] = []
        page_count = 0
        if package_id:
            mr = await self._akb_package_index(package_id)
            if not mr.get("ok"):
                err = dict(mr)
                err["source"] = "kb"
                err["package_id"] = package_id
                return err
            meta = mr.get("data") if isinstance(mr.get("data"), dict) else {}
            if meta.get("accessAllowed") is False:
                return {"ok": False, "source": "kb", "package_id": package_id,
                        "error": "KB marks this item as limited access; page image "
                                 "is not available without permission"}
            title = self._clean_text(meta.get("title") or "") or package_id
            files = [str(f) for f in (meta.get("files") or []) if f]
            page_count = len(files)
        if image_service_id:
            service = str(image_service_id).strip().rstrip("/")
            if isinstance(page, int) and not isinstance(page, bool):
                page_no = page
            elif str(page).strip().isdigit():
                page_no = int(str(page).strip())
            else:
                pm = re.search(r"_(\d+)\.(?:jp2|jpe?g|tiff?)(?:$|/)",
                               urllib.parse.unquote(service), re.I)
                page_no = int(pm.group(1)) if pm else 1
            fname = ""
        else:
            if not files:
                return {"ok": False, "source": "kb", "package_id": package_id,
                        "error": "no page images listed for this package"}
            try:
                page_no = int(page)
            except Exception:
                return {"ok": False, "source": "kb", "package_id": package_id,
                        "error": "page must be a 1-based integer page ordinal"}
            if not 1 <= page_no <= len(files):
                return {"ok": False, "source": "kb", "package_id": package_id,
                        "error": f"page {page_no} out of range",
                        "page_count": len(files),
                        "hint": "Use a 1-based page ordinal from a kb_search hit."}
            fname = files[page_no - 1]
            service = (KB_OBJECT_URL.rstrip("/") + "/iiif/3/"
                       + urllib.parse.quote(f"{package_id}/{fname}", safe=""))
        reg_seg, reg_suffix = self._iiif_region(region, padding)
        size_seg = self._iiif_size(reg_seg, width)
        image_url = f"{service}/{reg_seg}/{size_seg}/0/default.jpg"
        page_dir = self._subroot("kb", "pages")
        base_name = package_id or (
            "svc-" + hashlib.sha1(service.encode("utf-8")).hexdigest()[:12]
        )
        out_path = os.path.join(
            page_dir, f"{self._safe_id(base_name)}-p{page_no:04d}-w{width}{reg_suffix}.jpg"
        )
        data = b""
        ctype = "image/jpeg"
        cache_hit = False
        if os.path.exists(out_path):
            try:
                with open(out_path, "rb") as fh:
                    cached = fh.read()
                detected, _ = self._detect_image_type(cached)
                if detected:
                    data, ctype, cache_hit = cached, detected, True
            except Exception:
                data = b""
        if not data:
            img = await self._afetch("GET", image_url,
                                     headers={"Accept": "image/jpeg,image/png,image/*,*/*"})
            data = img.get("data") or b""
            detected, _ = self._detect_image_type(data, img.get("ctype") or "")
            if img.get("status") != 200 or not detected:
                return {"ok": False, "source": "kb", "package_id": package_id,
                        "page": page_no, "status": img.get("status"),
                        "image_url": image_url, "bytes": len(data),
                        "ctype": img.get("ctype"),
                        "error": img.get("error") or "KB did not return an image"}
            ctype = detected
            try:
                with open(out_path, "wb") as fh:
                    fh.write(data)
                self._prune_image_cache()
            except Exception:
                pass
        title = title or package_id or "KB page"
        viewer_url = (f"{KB_SITE_URL}/{package_id}/part/{part}/page/{page_no}"
                      if package_id else None)
        links = self._make_link(viewer_url, title, page_no)
        out: Dict[str, Any] = {
            "ok": True,
            "source": "kb",
            "package_id": package_id,
            "page": page_no,
            "part": part,
            "page_count": page_count or None,
            "title": title,
            "width": width,
            "bytes": len(data),
            "image_path": out_path,
            "image_url": image_url,
            "image_service_id": service,
            "image_markdown": f"![{title} — page {page_no}]({image_url})",
            "content_type": ctype,
            "cache_hit": cache_hit,
            "note": ("Image is already attached inline via data_uri; embed "
                     "image_markdown in your reply to show the page. Do NOT pass "
                     "image_url to display_file. Verify OCR quotations against "
                     "this image before recording a citation."),
        }
        if region:
            out["region"] = reg_seg
        out.update(links)
        out = {k: v for k, v in out.items() if v is not None}
        if return_base64:
            out["data_uri"] = f"data:{ctype};base64," + base64.b64encode(data).decode("ascii")
        return out
