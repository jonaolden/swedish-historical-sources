"""Cross-archive authority lookup helpers (Libris XL and Wikidata)."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
from typing import Any, Dict, List, Optional

LIBRIS_FIND_URL = "https://libris.kb.se/find.jsonld"
WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
SBL_ARTICLE_URL = "https://sok.riksarkivet.se/Sbl/Mobil/Artikel/"
SKBL_ARTICLE_URL = "https://skbl.se/sv/artikel/"
LITTERATURBANKEN_AUTHOR_URL = "https://litteraturbanken.se/forfattare/"


class AuthorityMixin:
    """External authority searches used by resolve_person()."""

    async def _libris_authority_search(
        self, name: str, limit: int = 8,
    ) -> Dict[str, Any]:
        params = {"q": name, "@type": "Person", "_limit": 5}
        r = await self._ahttp_json(LIBRIS_FIND_URL, params)
        if not r.get("ok"):
            return {"ok": False, "results": [],
                    "error": r.get("error") or "Libris XL request failed"}
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        results: List[Dict[str, Any]] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            item_id = it.get("@id") or it.get("id")
            if not item_id:
                continue
            url = str(item_id).split("#", 1)[0]
            desc = it.get("description")
            if isinstance(desc, list):
                desc_text = " ".join(str(x) for x in desc if x)
            else:
                desc_text = str(desc or "")
            exact = []
            for m in it.get("exactMatch") or []:
                if isinstance(m, dict) and m.get("@id"):
                    exact.append(str(m.get("@id")))
            wikidata_id = None
            for uri in exact:
                if "/entity/Q" in uri:
                    wikidata_id = uri.rsplit("/", 1)[-1]
                    break
            variants = []
            for v in it.get("hasVariant") or []:
                if isinstance(v, dict):
                    variants.append({
                        "family_name": v.get("familyName"),
                        "given_name": v.get("givenName"),
                        "life_span": v.get("lifeSpan"),
                    })
            identified = []
            for ident in it.get("identifiedBy") or []:
                if isinstance(ident, dict) and ident.get("value"):
                    identified.append({
                        "type": ident.get("@type") or ident.get("type"),
                        "value": ident.get("value"),
                    })
            results.append({
                "libris_id": str(item_id),
                "url": url,
                "type": it.get("@type") or it.get("type"),
                "family_name": it.get("familyName"),
                "given_name": it.get("givenName"),
                "life_span": it.get("lifeSpan"),
                "description": self._clean_text(desc_text) if desc_text else None,
                "variants": variants or None,
                "same_as": exact or None,
                "identified_by": identified or None,
                "wikidata_id": wikidata_id,
                "runeberg_search_url": (
                    "https://runeberg.org/search/?q=" + urllib.parse.quote(name)
                ),
            })
        return {"ok": True, "total": payload.get("totalItems"), "results": results}

    async def _wikidata_authority_search(
        self, name: str, limit: int = 8,
    ) -> Dict[str, Any]:
        try:
            n = max(1, min(20, int(limit)))
        except Exception:
            n = 8
        escaped = str(name).replace("\\", "\\\\").replace('"', '\\"')
        sparql = f"""
SELECT ?item ?itemLabel ?sbl ?skbl ?lb ?selibr ?alvin ?nad ?ksamsok ?birth ?death WHERE {{
  SERVICE wikibase:mwapi {{
    bd:serviceParam wikibase:api "EntitySearch".
    bd:serviceParam wikibase:endpoint "www.wikidata.org".
    bd:serviceParam mwapi:search "{escaped}".
    bd:serviceParam mwapi:language "sv".
    ?item wikibase:apiOutputItem mwapi:item.
  }}
  OPTIONAL {{ ?item wdt:P3217 ?sbl. }}
  OPTIONAL {{ ?item wdt:P4963 ?skbl. }}
  OPTIONAL {{ ?item wdt:P5101 ?lb. }}
  OPTIONAL {{ ?item wdt:P906 ?selibr. }}
  OPTIONAL {{ ?item wdt:P6821 ?alvin. }}
  OPTIONAL {{ ?item wdt:P5324 ?nad. }}
  OPTIONAL {{ ?item wdt:P1260 ?ksamsok. }}
  OPTIONAL {{ ?item wdt:P569 ?birth. }}
  OPTIONAL {{ ?item wdt:P570 ?death. }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "sv,en". }}
}} LIMIT {n}
""".strip()
        url = self._params_url(WIKIDATA_SPARQL_URL, {"query": sparql, "format": "json"})
        r = await self._afetch(
            "GET", url,
            headers={"Accept": "application/sparql-results+json"},
        )
        if r.get("status") != 200:
            return {"ok": False, "results": [],
                    "error": r.get("error") or f"Wikidata HTTP {r.get('status')}"}
        try:
            payload = json.loads((r.get("data") or b"").decode("utf-8", "replace"))
        except Exception as exc:
            return {"ok": False, "results": [],
                    "error": f"non-JSON Wikidata response: {exc}"}
        bindings = (((payload.get("results") or {}).get("bindings")) or [])
        grouped: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        for b in bindings:
            if not isinstance(b, dict):
                continue
            item = (b.get("item") or {}).get("value")
            if not item:
                continue
            if item not in grouped:
                grouped[item] = {"wikidata_url": item,
                                 "wikidata_id": str(item).rsplit("/", 1)[-1]}
                order.append(item)
            rec = grouped[item]
            for var in ("itemLabel", "sbl", "skbl", "lb", "selibr", "alvin",
                        "nad", "ksamsok", "birth", "death"):
                val = (b.get(var) or {}).get("value")
                if val and var not in rec:
                    rec[var] = val
        results: List[Dict[str, Any]] = []
        runeberg_url = "https://runeberg.org/search/?q=" + urllib.parse.quote(name)
        for item in order:
            raw = grouped[item]
            sbl = raw.get("sbl")
            skbl = raw.get("skbl")
            lb = raw.get("lb")
            selibr = raw.get("selibr")
            alvin = raw.get("alvin")
            nad = raw.get("nad")
            ksamsok = raw.get("ksamsok")
            out: Dict[str, Any] = {
                "wikidata_id": raw.get("wikidata_id"),
                "wikidata_url": raw.get("wikidata_url"),
                "label": raw.get("itemLabel"),
                "sbl_id": sbl,
                "sbl_url": (SBL_ARTICLE_URL + urllib.parse.quote(str(sbl), safe="")) if sbl else None,
                "skbl_id": skbl,
                "skbl_url": (SKBL_ARTICLE_URL + urllib.parse.quote(str(skbl), safe="")) if skbl else None,
                "litteraturbanken_id": lb,
                "litteraturbanken_url": (
                    LITTERATURBANKEN_AUTHOR_URL + urllib.parse.quote(str(lb), safe="")
                ) if lb else None,
                "selibr_id": selibr,
                "libris_search_url": (
                    "https://libris.kb.se/find?q=" + urllib.parse.quote(str(selibr))
                ) if selibr else None,
                "alvin_id": alvin,
                "alvin_url": (
                    str(alvin) if str(alvin).startswith(("http://", "https://", "urn:"))
                    else "https://www.alvin-portal.org/alvin/view.jsf?pid=" + urllib.parse.quote(str(alvin))
                ) if alvin else None,
                "riksarkivet_nad_id": nad,
                "riksarkivet_nad_url": (
                    "https://sok.riksarkivet.se/nad?arkis=" + urllib.parse.quote(str(nad), safe="")
                ) if nad else None,
                "ksamsok_id": ksamsok,
                "ksamsok_url": (
                    str(ksamsok) if str(ksamsok).startswith(("http://", "https://"))
                    else "https://kulturarvsdata.se/" + str(ksamsok).lstrip("/")
                ) if ksamsok else None,
                "birth": raw.get("birth"),
                "death": raw.get("death"),
                "runeberg_search_url": runeberg_url,
            }
            results.append({k: v for k, v in out.items() if v is not None})
        return {"ok": True, "results": results}

    async def _authority_external_lookup(
        self, name: str, limit: int = 8,
    ) -> Dict[str, Any]:
        libris_task = self._libris_authority_search(name, limit)
        wikidata_task = self._wikidata_authority_search(name, limit)
        settled = await asyncio.gather(libris_task, wikidata_task, return_exceptions=True)
        errors: List[str] = []
        libris_res: Dict[str, Any]
        wikidata_res: Dict[str, Any]
        if isinstance(settled[0], Exception):
            errors.append(f"libris: {type(settled[0]).__name__}: {settled[0]}")
            libris_res = {"ok": False, "results": []}
        else:
            libris_res = settled[0] if isinstance(settled[0], dict) else {"ok": False, "results": []}
        if isinstance(settled[1], Exception):
            errors.append(f"wikidata: {type(settled[1]).__name__}: {settled[1]}")
            wikidata_res = {"ok": False, "results": []}
        else:
            wikidata_res = settled[1] if isinstance(settled[1], dict) else {"ok": False, "results": []}
        if not libris_res.get("ok") and libris_res.get("error"):
            errors.append(f"libris: {libris_res['error']}")
        if not wikidata_res.get("ok") and wikidata_res.get("error"):
            errors.append(f"wikidata: {wikidata_res['error']}")
        wikidata = wikidata_res.get("results") or []
        out: Dict[str, Any] = {
            "libris": libris_res.get("results") or [],
            "wikidata": wikidata,
            "runeberg_search_url": (
                "https://runeberg.org/search/?q=" + urllib.parse.quote(name)
            ),
        }
        for wd in wikidata:
            if isinstance(wd, dict) and wd.get("sbl_url"):
                out["sbl_url"] = wd["sbl_url"]
                break
        if errors:
            out["errors"] = errors
        return out
