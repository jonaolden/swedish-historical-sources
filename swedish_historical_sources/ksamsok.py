"""K-samsök / SOCH cultural heritage search (source='ksamsok')."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

KSAMSOK_URL = "https://kulturarvsdata.se/ksamsok/api"
KSAMSOK_FIELDS = (
    "itemLabel,itemDescription,itemName,itemType,thumbnail,lowresSource,url,"
    "placeName,fromTime,toTime,itemLicense,serviceOrganization"
)


class KSamsokMixin:
    """K-samsök search and relation lookup over the public SOCH API."""

    @staticmethod
    def _ksamsok_escape(value: Any) -> str:
        return str(value or "").replace("\\", "\\\\").replace('"', '\\"').strip()

    @staticmethod
    def _ksamsok_extract_fields(record: Dict[str, Any]) -> Dict[str, List[str]]:
        fields: Dict[str, List[str]] = {}
        raw = record.get("field") if isinstance(record.get("field"), list) else []
        if isinstance(record.get("field"), dict):
            raw = [record.get("field")]
        for f in raw:
            if not isinstance(f, dict):
                continue
            name = f.get("name")
            if not name:
                continue
            content = f.get("content")
            if content is None or content == "":
                continue
            fields.setdefault(str(name), []).append(str(content))
        return fields

    def _ksamsok_normalize_record(self, record: Dict[str, Any]) -> Dict[str, Any]:
        fields = self._ksamsok_extract_fields(record)

        def first(key: str) -> Optional[str]:
            vals = fields.get(key) or []
            return vals[0] if vals else None

        work_id = first("itemId") or str(record.get("@id") or record.get("id") or "")
        title = first("itemLabel") or first("itemName") or first("itemDescription") or work_id
        description = self._marked_text(first("itemDescription") or first("itemName") or "")
        item_type = first("itemType")
        thumbnail = first("thumbnail")
        lowres = first("lowresSource")
        url = first("url")
        page_url = url or (work_id if work_id.startswith("http") else None)
        places = fields.get("placeName") or []
        out: Dict[str, Any] = {
            "source": "ksamsok",
            "work_id": work_id,
            "item_id": work_id,
            "title": title,
            "description": description or None,
            "snippet": description or None,
            "item_type": item_type,
            "type": item_type,
            "thumbnail_url": thumbnail,
            "image_url": lowres or thumbnail,
            "place": places[0] if places else None,
            "places": places or None,
            "from_time": first("fromTime"),
            "to_time": first("toTime"),
            "license": first("itemLicense"),
            "service_organization": first("serviceOrganization"),
            "reference_code": work_id or None,
        }
        if page_url:
            out.update(self._make_link(page_url, title))
        return {k: v for k, v in out.items() if v is not None}

    async def ksamsok_search(
        self, q: str, place: Optional[str] = None, item_type: Optional[str] = None,
        has_image: bool = False, bbox_wgs84: Optional[str] = None,
        limit: int = 10, offset: int = 0, exclude_cited: bool = False,
        object_id: Optional[str] = None, relation: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search K-samsök / SOCH for museum objects, photos, buildings and sites.

        `q` is free text (CQL text match); optional `place`, `item_type`,
        `has_image=True` and `bbox_wgs84` ('minLon minLat maxLon maxLat')
        narrow the search.  `limit` is 1-500 and `offset` skips records.
        Results carry work_id = persistent kulturarvsdata.se URI, title,
        description/snippet, thumbnail_url/image_url, license, page_url and
        markdown_link.  With exclude_cited=True records already recorded in
        citations.jsonl (source='ksamsok') are skipped.  Pass `object_id` to
        look up relations (e.g. relation='isVisualizedBy' linked photographs
        or sameAs references) instead of searching.
        """
        if object_id:
            params: Dict[str, Any] = {
                "method": "getRelations",
                "version": "1.1",
                "objectId": str(object_id).strip(),
                "relation": str(relation or "isVisualizedBy").strip(),
            }
            r = await self._ahttp_json(KSAMSOK_URL, params)
            if not r.get("ok"):
                return {"ok": False, "source": "ksamsok", **{k: v for k, v in r.items() if k != "ok"}}
            payload = r.get("data") if isinstance(r.get("data"), dict) else {}
            result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
            relations = result.get("relations") if isinstance(result.get("relations"), dict) else {}
            return {
                "ok": True,
                "source": "ksamsok",
                "object_id": str(object_id).strip(),
                "relation": params["relation"],
                "relations": relations,
                "echo": result.get("echo"),
                "note": "Use linked object URIs with ksamsok_search('', object_id=...) or follow page_url.",
            }
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "ksamsok", "error": "q or object_id is required"}
        try:
            limit = max(1, min(500, int(limit)))
            offset = max(0, int(offset))
        except Exception:
            return {"ok": False, "source": "ksamsok",
                    "error": "limit and offset must be integers"}
        cql = f'text="{self._ksamsok_escape(q)}"'
        if place:
            cql += f' AND placeName="{self._ksamsok_escape(place)}"'
        if item_type:
            cql += f' AND itemType="{self._ksamsok_escape(item_type)}"'
        if has_image:
            cql += " AND thumbnailExists=j"
        if bbox_wgs84:
            cql += f' AND boundingBox=/WGS84 "{self._ksamsok_escape(bbox_wgs84)}"'

        cited = self._cited_index() if exclude_cited else None
        fetch_n = limit
        if cited is not None:
            cited_n = len((cited.get("generic_keys") or {}).get("ksamsok") or ())
            fetch_n = min(500, limit + min(cited_n, 50))
        params = {
            "method": "search",
            "version": "1.1",
            "recordSchema": "xml",
            "hitsPerPage": fetch_n,
            "startRecord": offset + 1,
            "query": cql,
            "fields": KSAMSOK_FIELDS,
        }
        r = await self._ahttp_json(KSAMSOK_URL, params)
        if not r.get("ok"):
            return {"ok": False, "source": "ksamsok", "query": cql,
                    **{k: v for k, v in r.items() if k != "ok"}}
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        try:
            total_hits = int(result.get("totalHits") or 0)
        except Exception:
            total_hits = 0
        raw_records: List[Dict[str, Any]] = []
        records_obj = result.get("records") if isinstance(result.get("records"), dict) else {}
        recs = records_obj.get("record")
        if isinstance(recs, dict):
            raw_records = [recs]
        elif isinstance(recs, list):
            raw_records = [x for x in recs if isinstance(x, dict)]
        results: List[Dict[str, Any]] = []
        excluded = 0
        for rec in raw_records:
            item = self._ksamsok_normalize_record(rec)
            if cited is not None and self._generic_is_cited(
                cited, "ksamsok", item.get("work_id"), page_url=item.get("page_url"),
            ):
                excluded += 1
                continue
            if len(results) < limit:
                results.append(item)
        out: Dict[str, Any] = {
            "ok": True,
            "source": "ksamsok",
            "query": cql,
            "total_hits": total_hits,
            "returned": len(results),
            "offset": offset,
            "limit": limit,
            "has_more": (offset + len(raw_records)) < total_hits,
            "next_offset": (offset + len(raw_records)) if (offset + len(raw_records)) < total_hits else None,
            "results": results,
            "note": "K-samsök records aggregate Swedish museums and heritage organizations; verify details at page_url and respect item license.",
        }
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = excluded
        return out
