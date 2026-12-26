"""Riksarkivet archive search, transcription snippets and IIIF page images."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple, Union


RA_RECORDS_URL = "https://data.riksarkivet.se/api/records"
RA_BILDRISNING_URL = "https://sok.riksarkivet.se/bildvisning"


class RiksarkivetMixin:
    """Riksarkivet search and image methods."""

    @staticmethod
    def _ra_canvas_meta(canvas: Dict[str, Any], needles: Tuple[str, ...]) -> Optional[str]:
        for m in canvas.get("metadata") or []:
            if not isinstance(m, dict):
                continue
            lab = m.get("label") or {}
            labels: List[str] = []
            if isinstance(lab, dict):
                for v in lab.values():
                    if isinstance(v, list):
                        labels.extend(str(x) for x in v)
                    elif v:
                        labels.append(str(v))
            if not any(any(n.lower() in label.lower() for n in needles) for label in labels):
                continue
            val = m.get("value") or {}
            if isinstance(val, dict):
                for k in ("none", "sv", "en"):
                    v = val.get(k)
                    if isinstance(v, list) and v:
                        return str(v[0])
                    if isinstance(v, str) and v:
                        return v
                for v in val.values():
                    if isinstance(v, list) and v:
                        return str(v[0])
                    if isinstance(v, str) and v:
                        return v
            elif isinstance(val, str) and val:
                return val
        return None

    @staticmethod
    def _ra_viewer_url(manifest_url: Optional[str], page_id: Any) -> Optional[str]:
        if not manifest_url or page_id is None:
            return None
        m = re.search(r"arkis!([^/?#]+)", str(manifest_url))
        base = m.group(1) if m else None
        pid = str(page_id).strip()
        if not pid:
            return None
        if base:
            if pid.startswith("_"):
                full = base + pid
            elif re.match(rf"^{re.escape(base)}_", pid):
                full = pid
            elif "_" in pid:
                full = base + "_" + pid.rsplit("_", 1)[-1]
            else:
                full = base + "_" + pid
        else:
            full = pid.lstrip("_")
        return (RA_BILDRISNING_URL.rstrip("/") + "/"
                + urllib.parse.quote(full, safe=""))

    def _ra_manifest_cache_path(self, manifest_url: str) -> str:
        cache_dir = self._subroot("ra", "manifests")
        digest = hashlib.sha1(manifest_url.encode("utf-8")).hexdigest()
        return os.path.join(cache_dir, digest + ".json")

    def _ra_read_manifest_cache(self, manifest_url: str) -> Optional[Dict[str, Any]]:
        cache_path = self._ra_manifest_cache_path(manifest_url)
        if not os.path.exists(cache_path):
            return None
        try:
            with open(cache_path, "r", encoding="utf-8") as fh:
                cached = json.load(fh)
        except Exception:
            return None
        if isinstance(cached, dict) and cached.get("canvases"):
            return cached
        return None

    def _ra_parse_manifest(self, man: Dict[str, Any], manifest_url: str) -> Dict[str, Any]:
        mlabel = man.get("label") if isinstance(man.get("label"), dict) else {}
        labels: List[str] = []
        for v in mlabel.values():
            if isinstance(v, list):
                labels.extend(str(x) for x in v)
            elif v:
                labels.append(str(v))
        manifest_title = labels[0] if labels else ""
        canvases: List[Dict[str, Any]] = []
        for idx, c in enumerate(man.get("items") or [], 1):
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or c.get("@id") or "")
            clabel = c.get("label") if isinstance(c.get("label"), dict) else {}
            c_labels: List[str] = []
            for v in clabel.values():
                if isinstance(v, list):
                    c_labels.extend(str(x) for x in v)
                elif v:
                    c_labels.append(str(v))
            label = c_labels[0] if c_labels else f"Bild {idx}"
            page_id = self._ra_canvas_meta(c, ("Bildid", "Image ID"))
            if not page_id:
                m = re.search(r"arkis!(.+?)(?:/canvas)?$", cid)
                page_id = m.group(1) if m else f"canvas-{idx}"
            link = self._ra_canvas_meta(c, ("Länk", "Link"))
            source_ref = self._ra_canvas_meta(c, ("Källhänvisning", "Source reference"))
            rights = self._ra_canvas_meta(c, ("Rättigheter", "Rights"))
            alto_url = None
            for s in c.get("seeAlso") or []:
                if isinstance(s, dict):
                    sid = str(s.get("id") or "")
                    if str(s.get("type") or "").upper() == "ALTO" or sid.lower().endswith(".xml"):
                        alto_url = sid
                        break
            img_service = None
            image_url = None
            items = c.get("items") or []
            if items and isinstance(items[0], dict):
                inner = items[0].get("items") or []
                if inner and isinstance(inner[0], dict):
                    body = inner[0].get("body") if isinstance(inner[0].get("body"), dict) else {}
                    image_url = body.get("id")
                    for svc in body.get("service") or []:
                        if isinstance(svc, dict):
                            sid = svc.get("id") or svc.get("@id")
                            typ = str(svc.get("type") or svc.get("@type") or "")
                            if sid and ("ImageService3" in typ or not img_service):
                                img_service = str(sid)
                                if "ImageService3" in typ:
                                    break
                    if not img_service and isinstance(image_url, str) and "/full/" in image_url:
                        img_service = image_url.split("/full/", 1)[0]
            canvases.append({
                "page_index": idx,
                "page_id": page_id,
                "label": label,
                "viewer_url": link,
                "source_reference": source_ref,
                "rights": rights,
                "width": c.get("width"),
                "height": c.get("height"),
                "image_service_id": img_service,
                "image_url": image_url,
                "alto_url": alto_url,
                "canvas_id": cid,
            })
        return {
            "manifest_url": manifest_url,
            "manifest_title": manifest_title,
            "canvases": canvases,
        }

    def _ra_store_manifest(self, manifest_url: str, data: Dict[str, Any]) -> None:
        try:
            with open(self._ra_manifest_cache_path(manifest_url), "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
        except Exception:
            pass

    def _ra_manifest_index(self, manifest_url: str) -> Dict[str, Any]:
        manifest_url = (manifest_url or "").strip()
        if not manifest_url:
            return {"ok": False, "error": "manifest_url is required"}
        cached = self._ra_read_manifest_cache(manifest_url)
        if cached is not None:
            return {"ok": True, "data": cached, "cached": True}
        r = self._http_json(manifest_url)
        if not r.get("ok"):
            return r
        man = r.get("data") if isinstance(r.get("data"), dict) else {}
        data = self._ra_parse_manifest(man, manifest_url)
        self._ra_store_manifest(manifest_url, data)
        return {"ok": True, "data": data, "cached": False}

    async def _ara_manifest_index(self, manifest_url: str) -> Dict[str, Any]:
        manifest_url = (manifest_url or "").strip()
        if not manifest_url:
            return {"ok": False, "error": "manifest_url is required"}
        cached = self._ra_read_manifest_cache(manifest_url)
        if cached is not None:
            return {"ok": True, "data": cached, "cached": True}
        r = await self._ahttp_json(manifest_url)
        if not r.get("ok"):
            return r
        man = r.get("data") if isinstance(r.get("data"), dict) else {}
        data = self._ra_parse_manifest(man, manifest_url)
        self._ra_store_manifest(manifest_url, data)
        return {"ok": True, "data": data, "cached": False}

    @staticmethod
    def _ra_match_canvas(canvases: List[Dict[str, Any]], page: Any) -> Optional[Dict[str, Any]]:
        if not canvases or isinstance(page, bool):
            return None
        if isinstance(page, int):
            return canvases[page - 1] if 1 <= page <= len(canvases) else None
        s = str(page).strip()
        if not s:
            return None
        if s.isdigit():
            idx = int(s)
            return canvases[idx - 1] if 1 <= idx <= len(canvases) else None
        norm = s.lower().lstrip("_")
        for c in canvases:
            pid = str(c.get("page_id") or "").lower()
            if pid == s.lower() or pid.lstrip("_") == norm:
                return c
            if pid.endswith("_" + norm) or pid.rsplit("_", 1)[-1] == norm:
                return c
        return None

    def _ra_normalize_item(
        self, item: Dict[str, Any], max_snippets: int = 3,
    ) -> Dict[str, Any]:
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        links = item.get("_links") if isinstance(item.get("_links"), dict) else {}

        def _names(entries: Any) -> List[str]:
            out: List[str] = []
            for e in entries or []:
                if isinstance(e, dict):
                    cap = self._clean_text(e.get("caption") or e.get("name"))
                    if cap and cap not in out:
                        out.append(cap)
            return out

        hierarchy = _names(meta.get("hierarchy"))
        provenance = _names(meta.get("provenance"))
        institutions = _names(meta.get("archivalInstitution"))
        title = self._clean_text(item.get("caption")) or ""
        ref_code = meta.get("referenceCode")
        item_id = item.get("id")
        if not title and item.get("objectType") == "Register":
            parts: List[str] = []
            for key in ("childsName", "groomsName", "bridesName", "propertyName"):
                val = self._clean_text(meta.get(key))
                if val:
                    parts.append(str(val))
                    break
            for key in ("fathersName", "mothersName"):
                val = self._clean_text(meta.get(key))
                if val:
                    parts.append(str(val))
            for key in ("parish", "districtCourtSessions"):
                val = self._clean_text(meta.get(key))
                if val:
                    parts.append(str(val))
            if meta.get("date"):
                parts.append(str(meta["date"]))
            title = " — ".join(parts)
        label = title or ref_code or str(item_id or "Riksarkivet")
        images = links.get("image")
        manifest = None
        if isinstance(images, list) and images:
            first = images[0]
            manifest = first.get("@id") if isinstance(first, dict) else str(first)
        elif isinstance(images, str):
            manifest = images
        page_url = links.get("html") or links.get("self")
        out: Dict[str, Any] = {
            "source": "riksarkivet",
            "id": item_id,
            "object_type": item.get("objectType"),
            "type": item.get("type"),
            "title": label,
            "reference_code": ref_code,
            "date": meta.get("date"),
            "archive": hierarchy or None,
            "provenance": provenance or None,
            "archival_institution": institutions or None,
        }
        simple_meta = {
            k: v for k, v in meta.items()
            if k not in ("hierarchy", "provenance", "archivalInstitution")
            and not isinstance(v, (dict, list)) and v not in (None, "")
        }
        if simple_meta:
            out["metadata"] = simple_meta
        if page_url:
            out.update(self._make_link(str(page_url), label, None))
        if manifest:
            out["iiif_manifest"] = manifest
        trans = item.get("transcribedText")
        if isinstance(trans, dict):
            raw_snips = trans.get("snippets") if isinstance(trans.get("snippets"), list) else []
            snip_out: List[Dict[str, Any]] = []
            for sn in raw_snips[:max_snippets]:
                if not isinstance(sn, dict):
                    continue
                text = self._marked_text(sn.get("text"))
                pages: List[Dict[str, Any]] = []
                page_urls: List[str] = []
                for p in sn.get("pages") or []:
                    if not isinstance(p, dict):
                        continue
                    pid = str(p.get("id") or "").strip()
                    if not pid:
                        continue
                    vurl = self._ra_viewer_url(manifest, pid) if manifest else None
                    pages.append({"id": pid, "width": p.get("width"),
                                  "height": p.get("height"), "page_url": vurl})
                    if vurl and vurl not in page_urls:
                        page_urls.append(vurl)
                highlights: List[Dict[str, Any]] = []
                for hgroup in (sn.get("highlights") or [])[:3]:
                    if not isinstance(hgroup, list):
                        continue
                    for h in hgroup[:3]:
                        if isinstance(h, dict):
                            hout: Dict[str, Any] = {
                                "text": self._marked_text(h.get("text")),
                                "ulx": h.get("ulx"), "uly": h.get("uly"),
                                "lrx": h.get("lrx"), "lry": h.get("lry"),
                            }
                            if h.get("pageIdx") is not None:
                                hout["pageIdx"] = h.get("pageIdx")
                            highlights.append(hout)
                sn_item: Dict[str, Any] = {"text": text}
                if pages:
                    sn_item["pages"] = pages
                if len(page_urls) > 1:
                    sn_item["page_urls"] = page_urls
                if highlights:
                    sn_item["highlights"] = highlights[:5]
                sn_url = page_urls[0] if page_urls else (str(page_url) if page_url else None)
                if sn_url:
                    sn_item.update(self._make_link(sn_url, label, None))
                snip_out.append({k: v for k, v in sn_item.items() if v is not None})
            if snip_out:
                out["snippet_count"] = len(raw_snips)
                out["snippets"] = snip_out
                out["snippet"] = snip_out[0].get("text")
        return {k: v for k, v in out.items() if v is not None}

    async def ra_search(
        self, q: Optional[str] = None, transcribed_text: Optional[str] = None,
        name: Optional[str] = None, place: Optional[str] = None,
        from_year: Optional[int] = None, to_year: Optional[int] = None,
        only_digitised: bool = False, object_type: Optional[str] = None,
        sort: str = "relevance", limit: int = 10, offset: int = 0,
        max_snippets: int = 3, exclude_cited: bool = False,
        expand_spelling: bool = False, topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search Riksarkivet archives and AI-transcribed documents (source='riksarkivet').

        Use `transcribed_text` to search inside AI-transcribed handwritten
        material (court records, protocols, registers, letters).  This forces
        only_digitised_materials=true as required by Riksarkivet, and returns
        snippets with coordinates plus the IIIF manifest for verifying the
        page via ra_get_page_image().  `q` searches archive metadata (`text`);
        `name` and `place` are metadata filters; they can be combined.
        Riksarkivet's open material is generally older than 110 years and
        GDPR-reviewed; the API is beta.  Transcriptions are automatic and
        contain errors, so always inspect the page image before quoting.

        Args:
          q: free-text metadata search (mapped to API `text`).
          transcribed_text: free-text search in AI-transcribed handwritten
             documents; use historical spelling variants and wildcards.
          name: free-text search on person/actor names.
          place: free-text search on place names (e.g. 'Stockholm').
          from_year / to_year: optional integer year limits.
          only_digitised: restrict to digitised material (automatically true
             when transcribed_text is used).
          object_type: optional facet, e.g. Record, RecordSet, Agent,
             Register, Topography.
          sort: relevance, time_asc, time_desc, alpha_asc, alpha_desc.
          limit: 1-50 results; offset for paging; max_snippets: 1-10
             transcribed snippets per hit.
          exclude_cited: when True, omit snippets/pages already recorded in the
             whole citation ledger (all chats); records left with no uncited
             snippets are omitted, and metadata-only results whose exact
             page_url is already cited are omitted. Scans extra API results to
             fill `limit`. Use after earlier searches to surface only new pages.
             Default False.
        Returns results with source='riksarkivet', archive hierarchy,
        reference_code, page_url/markdown_link, iiif_manifest, and snippet
        coordinates/page links.  Use ra_get_page_image(manifest_url, page_id).
        """
        q = (q or "").strip()
        transcribed_text = (transcribed_text or "").strip()
        name = (name or "").strip()
        place = (place or "").strip()
        if not any((q, transcribed_text, name, place)):
            return {"ok": False, "source": "riksarkivet",
                    "error": "provide at least one of q, transcribed_text, name or place"}
        try:
            limit = max(1, min(50, int(limit)))
            offset = max(0, int(offset))
            max_snips = max(1, min(10, int(max_snippets)))
        except Exception:
            return {"ok": False, "source": "riksarkivet",
                    "error": "limit, offset and max_snippets must be integers"}
        year_min = None
        year_max = None
        if from_year is not None:
            try:
                year_min = int(from_year)
            except Exception:
                return {"ok": False, "source": "riksarkivet",
                        "error": "from_year must be an integer"}
        if to_year is not None:
            try:
                year_max = int(to_year)
            except Exception:
                return {"ok": False, "source": "riksarkivet",
                        "error": "to_year must be an integer"}
        if year_min is not None and year_max is not None and year_min > year_max:
            return {"ok": False, "source": "riksarkivet",
                    "error": "from_year is after to_year"}
        sort_map = {
            "relevance": "relevance",
            "time_asc": "timeAsc", "date_asc": "timeAsc", "oldest": "timeAsc",
            "time_desc": "timeDesc", "date_desc": "timeDesc", "newest": "timeDesc",
            "alpha_asc": "alphaAsc", "alpha_desc": "alphaDesc",
        }
        sort_key = sort_map.get((sort or "relevance").strip().lower())
        if not sort_key:
            return {"ok": False, "source": "riksarkivet",
                    "error": "sort must be relevance, time_asc, time_desc, alpha_asc or alpha_desc"}
        search_q = q
        search_transcribed = transcribed_text
        expanded_query: Optional[str] = None
        if expand_spelling:
            if transcribed_text:
                search_transcribed, expanded_query = self._expand_query_for_search(transcribed_text, True)
            elif q:
                search_q, expanded_query = self._expand_query_for_search(q, True)
        base_params: Dict[str, Any] = {"sort": sort_key}
        if search_q:
            base_params["text"] = search_q
        if search_transcribed:
            base_params["transcribed_text"] = search_transcribed
        if name:
            base_params["name"] = name
        if place:
            base_params["place"] = place
        if year_min is not None:
            base_params["year_min"] = year_min
        if year_max is not None:
            base_params["year_max"] = year_max
        digitised_flag = bool(only_digitised or transcribed_text)
        if digitised_flag:
            base_params["only_digitised_materials"] = True
        if object_type:
            ot = str(object_type).strip()
            if ot:
                base_params["facet"] = f"ObjectType:{ot}"
        cited = self._cited_index(topic=topic) if exclude_cited else None
        excluded_keys: set = set()
        excluded_records = 0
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
            if cited is not None:
                cited_n = len(cited["ra_pages"]) + len(cited["ra_urls"])
                fetch_n = min(50, remaining + min(cited_n, 50))
            params = dict(base_params)
            params["limit"] = fetch_n
            params["offset"] = raw_offset
            r = await self._ahttp_json(RA_RECORDS_URL, params)
            if not r.get("ok"):
                if attempts == 0 and not results:
                    err = dict(r)
                    err["source"] = "riksarkivet"
                    return err
                warning = str(r.get("error") or "Riksarkivet search request failed")
                break
            payload = r.get("data") if isinstance(r.get("data"), dict) else {}
            if attempts == 0:
                try:
                    total = int(payload.get("totalHits") or 0)
                except Exception:
                    total = 0
            raw_items = payload.get("items") if isinstance(payload.get("items"), list) else []
            if not raw_items:
                raw_end = raw_offset
                break
            batch_start = raw_offset
            processed = 0
            for raw in raw_items:
                if len(results) >= limit:
                    break
                processed += 1
                if not isinstance(raw, dict):
                    continue
                item = self._ra_normalize_item(raw, max_snips)
                if cited is not None:
                    keep, item, removed = self._ra_filter_cited_result(item, cited)
                    excluded_keys.update(removed)
                    if not keep:
                        excluded_records += 1
                        continue
                results.append(item)
            raw_end = batch_start + processed
            raw_offset = raw_end
            attempts += 1
            if (cited is None or raw_end >= total
                    or len(results) >= limit or attempts >= 6):
                break
            if processed == 0:
                break
        has_more = raw_end < total
        out: Dict[str, Any] = {
            "ok": True,
            "source": "riksarkivet",
            "query": {
                "q": q or None,
                "transcribed_text": transcribed_text or None,
                "name": name or None,
                "place": place or None,
                "from_year": year_min,
                "to_year": year_max,
                "only_digitised_materials": digitised_flag,
                "object_type": object_type,
            },
            "total_hits": total,
            "returned": len(results),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": raw_end if has_more else None,
            "sort": sort_key,
            "results": results,
            "note": ("RA transcriptions are AI/HTR output and can contain errors; "
                     "verify pages with ra_get_page_image(manifest_url, page_id) "
                     "before recording a citation."),
        }
        if expanded_query:
            out["expanded_query"] = expanded_query
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = len(excluded_keys)
            if excluded_records:
                out["excluded_cited_records"] = excluded_records
        if warning:
            out["warning"] = warning
        out["query"] = {k: v for k, v in out["query"].items() if v is not None}
        return out

    async def ra_get_page_text(
        self, manifest_url: str, page: Union[int, str],
        include_lines: bool = False,
    ) -> Dict[str, Any]:
        """Fetch and parse the full ALTO XML transcription for one Riksarkivet page.

        Returns the complete page text plus page/source_reference/rights and
        viewer links.  With include_lines=True, also returns `lines` with
        {text, xywh} for every ALTO TextLine; pass a line's xywh (or a
        [ulx, uly, lrx, lry] highlight) as `region` to ra_get_page_image() to
        fetch a tightly cropped IIIF strip for visual verification.
        """
        idx = await self._ara_manifest_index(manifest_url)
        if not idx.get("ok"):
            return {**idx, "source": "riksarkivet"}
        data_idx = idx.get("data") if isinstance(idx.get("data"), dict) else {}
        canvases = data_idx.get("canvases") or []
        canvas = self._ra_match_canvas(canvases, page)
        if not canvas:
            return {"ok": False, "source": "riksarkivet", "manifest_url": manifest_url,
                    "error": f"page {page!r} not found"}
        alto_url = canvas.get("alto_url")
        if not alto_url:
            return {"ok": False, "source": "riksarkivet", "page_id": canvas.get("page_id"),
                    "manifest_url": manifest_url,
                    "error": "no ALTO transcription linked on this canvas"}

        alto_dir = self._subroot("ra", "alto")
        key = hashlib.sha1(str(alto_url).encode("utf-8")).hexdigest()[:16]
        cache_path = os.path.join(alto_dir, f"{key}.xml")
        xml_bytes = b""
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "rb") as fh:
                    xml_bytes = fh.read()
            except Exception:
                xml_bytes = b""
        if not xml_bytes:
            r = await self._afetch("GET", str(alto_url),
                                   headers={"Accept": "application/xml,text/xml,*/*"})
            if r.get("status") != 200 or not r.get("data"):
                return {"ok": False, "source": "riksarkivet", "alto_url": alto_url,
                        "manifest_url": manifest_url, "page_id": canvas.get("page_id"),
                        "status": r.get("status"),
                        "error": r.get("error") or "ALTO fetch failed"}
            xml_bytes = r["data"]
            try:
                with open(cache_path, "wb") as fh:
                    fh.write(xml_bytes)
            except Exception:
                pass

        try:
            root = ET.fromstring(xml_bytes)
        except Exception as exc:
            return {"ok": False, "source": "riksarkivet", "alto_url": alto_url,
                    "manifest_url": manifest_url, "page_id": canvas.get("page_id"),
                    "error": f"invalid ALTO XML: {type(exc).__name__}: {exc}"}
        lines: List[Dict[str, Any]] = []
        text_lines: List[str] = []
        for elem in root.iter():
            if elem.tag.endswith("TextLine"):
                words = [
                    ch.attrib.get("CONTENT", "")
                    for ch in elem
                    if ch.tag.endswith("String") and ch.attrib.get("CONTENT")
                ]
                line_text = " ".join(words).strip()
                if not line_text:
                    continue
                text_lines.append(line_text)
                if include_lines:
                    try:
                        hpos = int(float(elem.attrib.get("HPOS", 0)))
                        vpos = int(float(elem.attrib.get("VPOS", 0)))
                        w = int(float(elem.attrib.get("WIDTH", 0)))
                        h = int(float(elem.attrib.get("HEIGHT", 0)))
                    except Exception:
                        hpos = vpos = w = h = 0
                    lines.append({"text": line_text, "xywh": f"{hpos},{vpos},{w},{h}"})

        out: Dict[str, Any] = {
            "ok": True,
            "source": "riksarkivet",
            "manifest_url": manifest_url,
            "page_id": canvas.get("page_id"),
            "page_index": canvas.get("page_index"),
            "page_count": len(canvases),
            "source_reference": canvas.get("source_reference"),
            "rights": canvas.get("rights"),
            "alto_url": alto_url,
            "text": "\n".join(text_lines),
            "line_count": len(text_lines),
            "note": ("ALTO/HTR text is automatic and can contain errors; inspect the "
                     "page image with ra_get_page_image() before quoting."),
        }
        if include_lines:
            out["lines"] = lines
        viewer_url = canvas.get("viewer_url") or self._ra_viewer_url(manifest_url, canvas.get("page_id"))
        if viewer_url:
            out.update(self._make_link(viewer_url, data_idx.get("manifest_title") or "Riksarkivet"))
        return {k: v for k, v in out.items() if v is not None}

    async def ra_get_page_image(
        self, manifest_url: str, page: Union[int, str],
        width: int = 1200, return_base64: bool = True,
        region: Optional[str] = None,
        padding: int = 120,
    ) -> Dict[str, Any]:
        """Download a Riksarkivet page image via its IIIF manifest (source='riksarkivet').

        `manifest_url` is the iiif_manifest returned by ra_search (e.g.
        'https://lbiiif.riksarkivet.se/arkis!A0068663/manifest').  `page` is
        either a 1-based canvas number or the page id from a snippet (e.g.
        '_00018' or 'A0068663_00018').  `width` is 200-2000 px.
        `region` crops with the IIIF Image API: pass 'ulx,uly,w,h' (e.g. a
        line's xywh from ra_get_page_text(include_lines=True)), or
        '[ulx,uly,lrx,lry]' from ra_search highlights, or 'full';
        `padding` adds pixels of context around the region.

        The small manifest index is cached in the KB/RA cache.  By default
        return_base64=True returns a data_uri for display as an image in chat;
        image_url, image_markdown, viewer page_url/markdown_link, source
        reference, rights and ALTO URL are included.  If Riksarkivet returns
        403 (restricted scan), the error still carries the viewer link and
        rights metadata.  Always verify the AI transcription against this
        page image before recording a citation.
        """
        try:
            width = max(200, min(2000, int(width)))
        except Exception:
            return {"ok": False, "source": "riksarkivet",
                    "error": "width must be an integer"}
        idx = await self._ara_manifest_index(manifest_url)
        if not idx.get("ok"):
            err = dict(idx)
            err["source"] = "riksarkivet"
            return err
        data_idx = idx.get("data") if isinstance(idx.get("data"), dict) else {}
        canvases = data_idx.get("canvases") if isinstance(data_idx.get("canvases"), list) else []
        canvas = self._ra_match_canvas(canvases, page)
        if not canvas:
            return {"ok": False, "source": "riksarkivet",
                    "manifest_url": manifest_url,
                    "error": f"page {page!r} not found in manifest",
                    "page_count": len(canvases)}
        manifest_title = data_idx.get("manifest_title") or "Riksarkivet"
        page_label = canvas.get("label") or str(canvas.get("page_id") or "")
        viewer_url = (canvas.get("viewer_url")
                      or self._ra_viewer_url(manifest_url, canvas.get("page_id")))
        link_label = manifest_title if not page_label else f"{manifest_title} — {page_label}"
        link_fields: Dict[str, Any] = {}
        if viewer_url:
            link_fields["page_url"] = viewer_url
            link_fields["markdown_link"] = f"[{link_label}]({viewer_url})"
        reg_seg, reg_suffix = self._iiif_region(
            region, padding,
            canvas_w=canvas.get("width"), canvas_h=canvas.get("height"),
        )
        size_seg = self._iiif_size(reg_seg, width)
        image_url = None
        svc = canvas.get("image_service_id")
        if svc:
            image_url = str(svc).rstrip("/") + f"/{reg_seg}/{size_seg}/0/default.jpg"
        elif canvas.get("image_url"):
            if reg_seg == "full":
                image_url = re.sub(r"/full/[^/]+/", f"/full/{size_seg}/",
                                   str(canvas["image_url"]), count=1)
            else:
                image_url = re.sub(r"/full/[^/]+/", f"/{reg_seg}/{size_seg}/",
                                   str(canvas["image_url"]), count=1)
        if not image_url:
            return {"ok": False, "source": "riksarkivet",
                    "manifest_url": manifest_url, "page_id": canvas.get("page_id"),
                    "error": "manifest canvas has no image service"}
        mhash = hashlib.sha1(manifest_url.encode("utf-8")).hexdigest()[:16]
        safe_pid = self._safe_id(str(canvas.get("page_id") or "page"), fallback="page")
        page_dir = self._subroot("ra", "pages")
        out_path = os.path.join(page_dir, f"{mhash}-{safe_pid}-w{width}{reg_suffix}.jpg")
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
                err: Dict[str, Any] = {
                    "ok": False,
                    "source": "riksarkivet",
                    "manifest_url": manifest_url,
                    "page_id": canvas.get("page_id"),
                    "status": img.get("status"),
                    "image_url": image_url,
                    "bytes": len(data),
                    "ctype": img.get("ctype"),
                    "error": img.get("error") or "Riksarkivet did not return an image",
                }
                err.update(link_fields)
                if canvas.get("source_reference"):
                    err["source_reference"] = canvas["source_reference"]
                if canvas.get("rights"):
                    err["rights"] = canvas["rights"]
                if img.get("status") == 403:
                    err["hint"] = (
                        "Riksarkivet IIIF restricts scans under 110 years old or "
                        "missing an open license tag; open page_url in the web "
                        "viewer instead."
                    )
                return {k: v for k, v in err.items() if v is not None}
            ctype = detected
            try:
                with open(out_path, "wb") as fh:
                    fh.write(data)
                self._prune_image_cache()
            except Exception:
                pass
        out: Dict[str, Any] = {
            "ok": True,
            "source": "riksarkivet",
            "manifest_url": manifest_url,
            "page_id": canvas.get("page_id"),
            "page_index": canvas.get("page_index"),
            "page_count": len(canvases),
            "label": page_label,
            "title": manifest_title,
            "width": width,
            "height": canvas.get("height"),
            "bytes": len(data),
            "image_path": out_path,
            "image_url": image_url,
            "image_markdown": f"![{manifest_title} — {page_label}]({image_url})",
            "content_type": ctype,
            "cache_hit": cache_hit,
            "note": ("Image is already attached inline via data_uri; embed "
                     "image_markdown in your reply to show the page. Do NOT pass "
                     "image_url to display_file. AI-transcribed text can contain "
                     "errors; check this page image before quoting or recording "
                     "a citation."),
        }
        if region:
            out["region"] = reg_seg
        if viewer_url:
            out["page_url"] = viewer_url
            out["markdown_link"] = f"[{link_label}]({viewer_url})"
        if canvas.get("source_reference"):
            out["source_reference"] = canvas["source_reference"]
        if canvas.get("rights"):
            out["rights"] = canvas["rights"]
        if canvas.get("alto_url"):
            out["alto_url"] = canvas["alto_url"]
        out = {k: v for k, v in out.items() if v is not None}
        if return_base64:
            out["data_uri"] = f"data:{ctype};base64," + base64.b64encode(data).decode("ascii")
        return out
