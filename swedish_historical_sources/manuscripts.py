"""Pre-1900 Swedish manuscripts via Manuscripta.se (TEI+IIIF) and Alvin (OAI-PMH)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional

MANUSCRIPTA_ZIP_URL = "https://codeload.github.com/manuscripta/data/zip/HEAD"
MANUSCRIPTA_SITE_URL = "https://www.manuscripta.se"
ALVIN_OAI_URL = "https://www.alvin-portal.org/oai/oai"
ALVIN_VIEW_URL = "https://www.alvin-portal.org/alvin/view.jsf?pid=alvin-record:"
MANUSCRIPTA_TEI_NS = {"tei": "http://www.tei-c.org/ns/1.0"}
ALVIN_OAI_NS = {
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
}


class ManuscriptsMixin:
    """Search Manuscripta.se medieval/early-modern TEI catalog and resolve Alvin records."""

    def _manuscripta_parse_tei(self, xml_bytes: bytes, stem: str) -> Optional[Dict[str, Any]]:
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return None
        ms_id = stem.removeprefix("ms-").removesuffix(".xml")

        def _join_xpath(xpath: str) -> str:
            parts = [
                self._clean_text(" ".join(el.itertext()))
                for el in root.findall(xpath, MANUSCRIPTA_TEI_NS)
            ]
            return " ".join(p for p in parts if p).strip()

        title = _join_xpath(".//tei:titleStmt/tei:title")
        repo = _join_xpath(".//tei:msIdentifier/tei:repository")
        shelfmark = _join_xpath(".//tei:msIdentifier/tei:idno")
        orig_date = _join_xpath(".//tei:origin//tei:origDate")
        summary = _join_xpath(".//tei:msContents/tei:summary")
        blob = self._clean_text(" ".join(root.itertext()))[:8000]
        return {
            "id": ms_id,
            "title": title or f"{repo} {shelfmark}".strip() or f"ms-{ms_id}",
            "repository": repo,
            "shelfmark": shelfmark,
            "date": orig_date,
            "summary": summary[:600],
            "search_blob": self._fold(blob, "diacritics"),
            "page_url": f"{MANUSCRIPTA_SITE_URL}/ms/{ms_id}",
            "xml_url": f"{MANUSCRIPTA_SITE_URL}/ms/{ms_id}.xml",
            "iiif_manifest": f"{MANUSCRIPTA_SITE_URL}/iiif/{ms_id}/manifest.json",
        }

    async def _manuscripta_index(self, refresh: bool = False) -> Dict[str, Any]:
        path = os.path.join(self._subroot("manuscripta"), "index.json")
        if not refresh and os.path.exists(path) and (time.time() - os.path.getmtime(path)) < 30 * 86400:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, list) and cached:
                    return {"ok": True, "records": cached, "cached": True}
            except Exception:
                pass
        r = await self._afetch("GET", MANUSCRIPTA_ZIP_URL, headers={"Accept": "application/zip,*/*"})
        if r.get("status") != 200 or not r.get("data"):
            return {
                "ok": False, "source": "manuscripta", "status": r.get("status"),
                "error": r.get("error") or "failed to download manuscripta TEI archive",
            }
        records: List[Dict[str, Any]] = []
        tmp = tempfile.NamedTemporaryFile(delete=False)
        try:
            tmp.write(r["data"])
            tmp.close()
            r["data"] = b""
            with zipfile.ZipFile(tmp.name) as zf:
                for name in zf.namelist():
                    if "/msDescs/" in name and name.endswith(".xml"):
                        stem = os.path.splitext(os.path.basename(name))[0]
                        rec = self._manuscripta_parse_tei(zf.read(name), stem)
                        if rec:
                            records.append(rec)
        except Exception as exc:
            return {"ok": False, "source": "manuscripta", "error": f"invalid zip: {exc}"}
        finally:
            try:
                tmp.close()
                os.unlink(tmp.name)
            except Exception:
                pass
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(records, fh, ensure_ascii=False)
        except Exception:
            pass
        return {"ok": True, "records": records, "cached": False}

    async def manuscripta_search(
        self,
        q: str,
        repository: Optional[str] = None,
        limit: int = 10,
        offset: int = 0,
        exclude_cited: bool = False,
        topic: Optional[str] = None,
        refresh: bool = False,
        detail: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search medieval/early-modern Swedish manuscripts on manuscripta.se.
        Returns shelfmarks, dates, summaries, TEI XML links and IIIF manifests;
        detail='summary' returns compact triage rows.
        """
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "manuscripta", "error": "empty query"}
        try:
            limit = max(1, min(50, int(limit)))
            offset = max(0, int(offset))
        except Exception:
            return {"ok": False, "source": "manuscripta", "error": "limit and offset must be integers"}
        mode = self._resolve_detail(detail)
        idx = await self._manuscripta_index(refresh=refresh)
        if not idx.get("ok"):
            return idx
        records = idx["records"]
        terms = [self._fold(t, "diacritics") for t in q.split() if t]
        repo_q = self._fold(repository, "diacritics") if repository else None
        cited = self._cited_index(topic=topic) if exclude_cited else None

        matched: List[Dict[str, Any]] = []
        excluded = 0
        for rec in records:
            if repo_q and repo_q not in self._fold(rec.get("repository") or "", "diacritics"):
                continue
            blob = rec.get("search_blob") or ""
            if not all(t in blob for t in terms):
                continue
            wid = f"ms-{rec['id']}"
            page_url = rec["page_url"]
            if cited is not None and self._generic_is_cited(
                cited, "manuscripta", wid, page_url=page_url,
            ):
                excluded += 1
                continue
            item: Dict[str, Any] = {
                "source": "manuscripta",
                "work_id": wid,
                "ms_id": rec["id"],
                "title": rec["title"],
                "repository": rec.get("repository") or None,
                "shelfmark": rec.get("shelfmark") or None,
                "date": rec.get("date") or None,
                "summary": rec.get("summary") or None,
                "snippet": rec.get("summary") or None,
                "iiif_manifest": rec["iiif_manifest"],
                "xml_url": rec["xml_url"],
                "reference_code": (
                    f"{rec.get('repository', '')} {rec.get('shelfmark', '')}".strip()
                    or f"manuscripta.se/ms/{rec['id']}"
                ),
            }
            item.update(self._make_link(page_url, item["shelfmark"] or item["title"]))
            matched.append({k: v for k, v in item.items() if v is not None})

        page_slice = matched[offset : offset + limit]
        has_more = (offset + len(page_slice)) < len(matched)
        out: Dict[str, Any] = {
            "ok": True,
            "source": "manuscripta",
            "query": q,
            "indexed_total": len(records),
            "total_hits": len(matched),
            "returned": len(page_slice),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": (offset + len(page_slice)) if has_more else None,
            "results": page_slice,
        }
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = excluded
        if mode == "summary":
            return self._compact_response(
                out,
                drill_down_hint=(
                    "Use page_url or iiif_manifest on a relevant manuscript, or "
                    "alvin_get_record('<alvin_id>') for linked Alvin records."
                ),
            )
        return out

    async def alvin_get_record(self, alvin_id: str) -> Dict[str, Any]:
        """Resolve one Alvin manuscript/letter/portrait record via OAI-PMH.
        Accepts numeric id, 'alvin-record:12345', or an Alvin URN:NBN.
        """
        raw_id = (alvin_id or "").strip()
        if not raw_id:
            return {"ok": False, "source": "alvin", "error": "alvin_id is required"}
        numeric = raw_id.rsplit(":", 1)[-1].rsplit("-", 1)[-1]
        identifier = f"oai:ALVIN.org:{numeric}"
        url = self._params_url(ALVIN_OAI_URL, {
            "verb": "GetRecord",
            "metadataPrefix": "oai_dc",
            "identifier": identifier,
        })
        r = await self._afetch("GET", url, headers={"Accept": "application/xml,text/xml,*/*"})
        if r.get("status") != 200 or not r.get("data"):
            return {
                "ok": False, "source": "alvin", "work_id": f"alvin-record:{numeric}",
                "status": r.get("status"),
                "error": r.get("error") or f"Alvin OAI-PMH HTTP {r.get('status')}",
            }
        try:
            root = ET.fromstring(r["data"])
        except ET.ParseError as exc:
            return {"ok": False, "source": "alvin", "error": f"invalid OAI-PMH XML: {exc}"}
        dc = root.find(".//oai_dc:dc", ALVIN_OAI_NS)
        if dc is None:
            err_el = root.find(".//oai:error", ALVIN_OAI_NS)
            msg = (err_el.text or "").strip() if err_el is not None else "record not found"
            return {"ok": False, "source": "alvin", "work_id": f"alvin-record:{numeric}", "error": msg}

        def _vals(tag: str) -> List[str]:
            return [
                self._clean_text(el.text)
                for el in dc.findall(f"dc:{tag}", ALVIN_OAI_NS)
                if el.text and el.text.strip()
            ]

        identifiers = _vals("identifier")
        urn = next(
            (i for i in identifiers if i.startswith("urn:nbn:")),
            f"urn:nbn:se:alvin:portal:record-{numeric}",
        )
        titles = _vals("title")
        title = titles[0] if titles else f"Alvin record {numeric}"
        page_url = ALVIN_VIEW_URL + urllib.parse.quote(numeric, safe="")
        out: Dict[str, Any] = {
            "ok": True,
            "source": "alvin",
            "work_id": f"alvin-record:{numeric}",
            "title": title,
            "creators": _vals("creator") or None,
            "dates": _vals("date") or None,
            "descriptions": _vals("description") or None,
            "subjects": _vals("subject") or None,
            "publishers": _vals("publisher") or None,
            "identifiers": identifiers or None,
            "reference_code": urn,
        }
        out.update(self._make_link(page_url, title))
        return {k: v for k, v in out.items() if v is not None}
