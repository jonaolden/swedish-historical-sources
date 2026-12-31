"""ISOF Ortnamnsregistret place names and Sägenkartan folklore (source='isof')."""

from __future__ import annotations

import asyncio
import json
import os
import urllib.parse
from typing import Any, Dict, List, Optional

ISOF_PLACENAMES_URL = "https://placenameservice.isof.se"
ISOF_FOLKLORE_URL = "https://ull.isof.se/folkeservice/api/es/documents/"
ISOF_ORTNAMN_SITE_URL = "https://ortnamnsregistret.isof.se/place-names/"
SAGENKARTAN_RECORD_URL = "https://sagenkartan.isof.se/#/records/"


class ISOFMixin:
    """ISOF place-name index cards and folklore records."""

    async def _isof_parish_id(self, parish: str) -> Optional[int]:
        parish = (parish or "").strip()
        if not parish:
            return None
        if parish.isdigit():
            return int(parish)
        path = os.path.join(self._root(), "meta", "isof_parishes.json")
        data: Any = None
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                data = None
        if not isinstance(data, list) or not data:
            r = await self._ahttp_json(ISOF_PLACENAMES_URL + "/v1/geo-reference/parishes")
            if not r.get("ok"):
                return None
            data = r.get("data")
            if isinstance(data, list) and data:
                try:
                    with open(path, "w", encoding="utf-8") as fh:
                        json.dump(data, fh, ensure_ascii=False)
                except Exception:
                    pass
        if not isinstance(data, list):
            return None
        want = self._fold(parish)
        partial = None
        for row in data:
            if not isinstance(row, dict):
                continue
            name = self._fold(str(row.get("name") or ""))
            if not name:
                continue
            if name == want:
                try:
                    return int(row.get("id"))
                except Exception:
                    return None
            if partial is None and (want in name or name in want):
                partial = row
        if partial is not None:
            try:
                return int(partial.get("id"))
            except Exception:
                return None
        return None

    async def _isof_place_cards(
        self, place_id: Any, limit: int = 8,
    ) -> List[Dict[str, Any]]:
        url = ISOF_PLACENAMES_URL + "/v1/place-name-basis"
        r = await self._ahttp_json(url, {
            "place-name-id": str(place_id),
            "page-number": 1,
            "page-size": max(1, min(50, int(limit))),
        })
        if not r.get("ok"):
            return []
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        rows = payload.get("place_name_basis") if isinstance(payload.get("place_name_basis"), list) else []
        cards: List[Dict[str, Any]] = []
        for b in rows:
            if not isinstance(b, dict):
                continue
            cid = b.get("id")
            has_front = bool(b.get("has_front_side_image"))
            card: Dict[str, Any] = {
                "card_id": cid,
                "type": b.get("type"),
                "place_name_basis": b.get("place_name_basis"),
                "evidence_year_oldest": b.get("evidence_year_oldest"),
                "evidence_years": b.get("evidence_years"),
                "evidence_information": b.get("evidence_information"),
                "text_archive_card": b.get("text_archive_card"),
                "interpretation": b.get("interpretation"),
                "comment": b.get("comment_on_card") or b.get("comment"),
                "source": b.get("source"),
                "record_year": b.get("record_year"),
                "has_front_side_image": has_front,
                "image_url": (
                    f"{ISOF_PLACENAMES_URL}/v1/place-name-basis/{cid}/image/front-side"
                    if cid is not None and has_front else None
                ),
                "pdf_url": (
                    f"{ISOF_PLACENAMES_URL}/v1/place-name-basis/{cid}/pdf"
                    if cid is not None and b.get("has_pdf") else None
                ),
            }
            cards.append({k: v for k, v in card.items() if v is not None})
        return cards

    def _isof_normalize_placename(self, p: Dict[str, Any]) -> Dict[str, Any]:
        pid = p.get("id")
        name = p.get("place_name")
        parish = p.get("parish_name")
        county = p.get("county_name")
        label = name or str(pid or "Ortnamn")
        out: Dict[str, Any] = {
            "source": "isof",
            "dataset": "placenames",
            "id": pid,
            "work_id": f"placename:{pid}",
            "title": name,
            "place_name": name,
            "place_type": p.get("place_type"),
            "place_clarification": p.get("place_clarification"),
            "place_basis_type": p.get("place_basis_type"),
            "parish": parish,
            "parish_name": parish,
            "county": county,
            "county_name": county,
            "district": p.get("district_name"),
            "province": p.get("province_name"),
            "latitude": p.get("latitude"),
            "longitude": p.get("longitude"),
            "language": p.get("language"),
            "country_area": p.get("country_area_name"),
            "reference_code": f"Ortnamnsregistret {pid}" if pid is not None else None,
        }
        if pid is not None:
            url = ISOF_ORTNAMN_SITE_URL + urllib.parse.quote(str(pid), safe="")
            out.update(self._make_link(url, label))
            out["site_url"] = url
        return {k: v for k, v in out.items() if v is not None}

    def _isof_normalize_folklore(self, hit: Dict[str, Any]) -> Dict[str, Any]:
        src = hit.get("_source") if isinstance(hit.get("_source"), dict) else {}
        rid = src.get("id") or hit.get("_id")
        title = src.get("title") or src.get("headwords") or f"Sägen {rid}"
        text = src.get("text") or ""
        places: List[Dict[str, Any]] = []
        for p in src.get("places") or []:
            if not isinstance(p, dict):
                continue
            loc = p.get("location") if isinstance(p.get("location"), dict) else {}
            places.append({
                "name": p.get("name"),
                "parish": p.get("parish"),
                "county": p.get("county"),
                "province": p.get("landskap"),
                "district": p.get("harad"),
                "latitude": loc.get("lat"),
                "longitude": loc.get("lon"),
            })
        year = src.get("year")
        if not year and src.get("approvedate"):
            year = str(src.get("approvedate"))[:4]
        url = SAGENKARTAN_RECORD_URL + urllib.parse.quote(str(rid), safe="") if rid is not None else None
        out: Dict[str, Any] = {
            "source": "isof",
            "dataset": "folklore",
            "id": rid,
            "work_id": f"folklore:{rid}",
            "title": title,
            "text": text or None,
            "snippet": (self._clean_text(text) or "")[:500] or None,
            "places": places or None,
            "year": year,
            "approvedate": src.get("approvedate"),
            "source_citation": src.get("source"),
            "archive": src.get("archive"),
            "reference_code": f"Sägenkartan {rid}" if rid is not None else None,
        }
        if url:
            out.update(self._make_link(url, title))
            out["site_url"] = url
        return {k: v for k, v in out.items() if v is not None}

    async def isof_search(
        self, q: str = "", dataset: str = "placenames", parish: Optional[str] = None,
        limit: int = 10, offset: int = 0, exclude_cited: bool = False,
        detail: Optional[str] = None, place_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Search ISOF place-name index cards (dataset='placenames') or folklore.
        placenames returns place metadata; use isof_search(place_id=<id>) to fetch cards.
        folklore returns full texts; parish filters placenames; exclude_cited skips recorded items.
        detail='summary' (default triage card) or 'full' (index cards / full texts).
        """
        # Stage-2 targeted drill-down: fetch index cards for one chosen place_id
        if place_id is not None and not (q or "").strip():
            cards = await self._isof_place_cards(place_id, limit=max(8, int(limit)))
            url = ISOF_ORTNAMN_SITE_URL + urllib.parse.quote(str(place_id), safe="")
            out = {
                "ok": True, "source": "isof", "dataset": "placenames",
                "id": place_id, "work_id": f"placename:{place_id}",
                "card_count": len(cards), "cards": cards,
            }
            out.update(self._make_link(url, f"Ortnamn {place_id}"))
            return out
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "isof", "error": "empty query"}
        try:
            limit = max(1, min(50, int(limit)))
            offset = max(0, int(offset))
        except Exception:
            return {"ok": False, "source": "isof",
                    "error": "limit and offset must be integers"}
        mode = self._resolve_detail(detail)
        ds = (dataset or "placenames").strip().lower()
        cited = self._cited_index() if exclude_cited else None
        cited_n = len((cited.get("generic_keys") or {}).get("isof") or ()) if cited else 0
        fetch_n = min(50, limit + min(cited_n, 50)) if cited is not None else limit

        if ds in ("placenames", "placename", "ortnamn", "ortnamnsregistret"):
            parish_id = await self._isof_parish_id(parish) if parish else None
            page = (offset // limit) + 1 if limit else 1
            params: Dict[str, Any] = {
                "place-name": q,
                "place-name-search-type": "Contains",
                "page-number": page,
                "page-size": fetch_n,
            }
            if parish_id is not None:
                params["parish-id"] = str(parish_id)
            r = await self._ahttp_json(ISOF_PLACENAMES_URL + "/v1/place-names", params)
            if not r.get("ok"):
                return {"ok": False, "source": "isof", "dataset": "placenames",
                        **{k: v for k, v in r.items() if k != "ok"}}
            payload = r.get("data") if isinstance(r.get("data"), dict) else {}
            rows = payload.get("place_names") if isinstance(payload.get("place_names"), list) else []
            try:
                total = int(payload.get("count") or 0)
            except Exception:
                total = 0
            normalized: List[Dict[str, Any]] = []
            excluded = 0
            for p in rows:
                if not isinstance(p, dict):
                    continue
                item = self._isof_normalize_placename(p)
                if cited is not None and self._generic_is_cited(
                    cited, "isof", item.get("work_id"), page_url=item.get("page_url"),
                ):
                    excluded += 1
                    continue
                if len(normalized) >= limit:
                    continue
                normalized.append(item)
            if normalized and mode == "full":
                cards_list = await asyncio.gather(
                    *(self._isof_place_cards(item.get("id")) for item in normalized),
                    return_exceptions=True,
                )
                for item, cards in zip(normalized, cards_list):
                    if isinstance(cards, list) and cards:
                        item["cards"] = cards
                        item["card_ids"] = [c.get("card_id") for c in cards if c.get("card_id") is not None]
            out: Dict[str, Any] = {
                "ok": True,
                "source": "isof",
                "dataset": "placenames",
                "query": q,
                "parish_filter": parish,
                "parish_id": parish_id,
                "total_hits": total,
                "returned": len(normalized),
                "offset": offset,
                "limit": limit,
                "has_more": (offset + len(rows)) < total,
                "next_offset": (offset + len(rows)) if (offset + len(rows)) < total else None,
                "results": normalized,
                "note": "Ortnamnsregistret cards are scanned archival index cards; open image_url/page_url to verify readings.",
            }
            if cited is not None:
                out["exclude_cited"] = True
                out["excluded_cited"] = excluded
            if mode == "summary":
                return self._compact_response(
                    out,
                    drill_down_hint=(
                        "Use isof_search(place_id=<id>) to fetch scanned index "
                        "cards for a relevant place."
                    ),
                )
            return out

        if ds in ("folklore", "sagenkartan", "sägner", "sagner", "sagen"):
            params = {
                "search": q,
                "type": "arkiv,tryckt",
                "country": "sweden",
                "categorytypes": "sägner",
                "from": offset,
                "size": fetch_n,
            }
            r = await self._ahttp_json(ISOF_FOLKLORE_URL, params)
            if not r.get("ok"):
                return {"ok": False, "source": "isof", "dataset": "folklore",
                        **{k: v for k, v in r.items() if k != "ok"}}
            payload = r.get("data") if isinstance(r.get("data"), dict) else {}
            rows = payload.get("data") if isinstance(payload.get("data"), list) else []
            total_obj: Any = None
            meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            if isinstance(meta.get("total"), (dict, int)):
                total_obj = meta.get("total")
            elif isinstance(payload.get("total"), (dict, int)):
                total_obj = payload.get("total")
            elif isinstance(payload.get("hits"), (dict, int)):
                total_obj = payload.get("hits")
            if isinstance(total_obj, dict):
                try:
                    total = int(total_obj.get("value") or 0)
                except Exception:
                    total = len(rows)
            elif isinstance(total_obj, int):
                total = total_obj
            else:
                total = len(rows)
            results: List[Dict[str, Any]] = []
            excluded = 0
            for hit in rows:
                if not isinstance(hit, dict):
                    continue
                item = self._isof_normalize_folklore(hit)
                if cited is not None and self._generic_is_cited(
                    cited, "isof", item.get("work_id"), page_url=item.get("page_url"),
                ):
                    excluded += 1
                    continue
                if len(results) < limit:
                    results.append(item)
            out = {
                "ok": True,
                "source": "isof",
                "dataset": "folklore",
                "query": q,
                "total_hits": total,
                "returned": len(results),
                "offset": offset,
                "limit": limit,
                "has_more": (offset + len(rows)) < total,
                "next_offset": (offset + len(rows)) if (offset + len(rows)) < total else None,
                "results": results,
                "note": "Sägenkartan records are CC BY folklore archive transcriptions; cite title and record link.",
            }
            if cited is not None:
                out["exclude_cited"] = True
                out["excluded_cited"] = excluded
            if mode == "summary":
                return self._compact_response(
                    out,
                    drill_down_hint="Re-run with detail='full' to read full folklore texts.",
                )
            return out

        return {"ok": False, "source": "isof",
                "error": "dataset must be 'placenames' or 'folklore'"}
