"""Riksdagen open data search (source='riksdagen')."""

from __future__ import annotations

import asyncio
import re
import urllib.parse
from typing import Any, Dict, List, Optional

RIKSDAGEN_DOKLISTA_URL = "https://data.riksdagen.se/dokumentlista/"
RIKSDAGEN_DOKUMENT_URL = "https://data.riksdagen.se/dokument/"
RIKSDAGEN_SITE_DOK_URL = "https://www.riksdagen.se/sv/dokument-och-lagar/dokument/"


class RiksdagenMixin:
    """Search Swedish parliamentary documents and read their plain text."""

    @staticmethod
    def _riksdagen_date(value: Optional[str], end: bool = False) -> Optional[str]:
        if value is None:
            return None
        s = str(value).strip()
        if not s:
            return None
        if re.fullmatch(r"\d{4}", s):
            return f"{s}-12-31" if end else f"{s}-01-01"
        return s

    async def _riksdagen_fetch_text(
        self, dok_id: str, max_chars: int = 20000,
    ) -> Dict[str, Any]:
        dok_id = str(dok_id or "").strip()
        if not dok_id:
            return {"ok": False, "error": "dok_id is required", "source": "riksdagen"}
        url = f"{RIKSDAGEN_DOKUMENT_URL}{urllib.parse.quote(dok_id, safe='')}.text"
        r = await self._afetch("GET", url, headers={"Accept": "text/plain,*/*"})
        if r.get("status") != 200:
            return {"ok": False, "source": "riksdagen", "dok_id": dok_id,
                    "text_url": url, "status": r.get("status"),
                    "error": r.get("error") or f"Riksdagen HTTP {r.get('status')}"}
        raw = (r.get("data") or b"").decode("utf-8", "replace")
        text = raw
        if raw.lstrip().startswith("<"):
            text = self._strip_html(raw)
        text = text.strip()
        full_len = len(text)
        truncated = full_len > max_chars
        return {
            "ok": True,
            "source": "riksdagen",
            "dok_id": dok_id,
            "work_id": dok_id,
            "text_url": url,
            "text": text[:max_chars],
            "text_chars": full_len,
            "truncated": truncated,
        }

    def _riksdagen_normalize(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        dok_id = doc.get("dok_id") or doc.get("id")
        title = doc.get("titel") or doc.get("notisrubrik") or dok_id
        summary = self._marked_text(doc.get("summary") or doc.get("notis") or "")
        datum = doc.get("datum")
        bet = doc.get("beteckning")
        rm = doc.get("rm")
        ref = bet or rm
        page_url = (RIKSDAGEN_SITE_DOK_URL
                    + urllib.parse.quote(str(dok_id), safe="") + "/") if dok_id else None
        out: Dict[str, Any] = {
            "source": "riksdagen",
            "work_id": dok_id,
            "dok_id": dok_id,
            "title": title,
            "reference_code": ref or None,
            "beteckning": bet or None,
            "rm": rm or None,
            "date": datum,
            "document_type": doc.get("doktyp"),
            "organ": doc.get("organ"),
            "snippet": summary or None,
            "summary": summary or None,
            "text_url": (
                f"{RIKSDAGEN_DOKUMENT_URL}{urllib.parse.quote(str(dok_id), safe='')}.text"
                if dok_id else None
            ),
            "html_url": (
                f"{RIKSDAGEN_DOKUMENT_URL}{urllib.parse.quote(str(dok_id), safe='')}.html"
                if dok_id else None
            ),
        }
        if page_url:
            out.update(self._make_link(page_url, title))
        return {k: v for k, v in out.items() if v is not None}

    async def riksdagen_search(
        self, q: str = "", doktyp: Optional[str] = None,
        from_date: Optional[str] = None, to_date: Optional[str] = None,
        limit: int = 10, offset: int = 0, exclude_cited: bool = False,
        dok_id: Optional[str] = None, include_text: bool = False,
        from_year: Optional[int] = None, to_year: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Search Riksdagen's open data (protocols, motions, propositions, SOU).

        `q` is the full-text search term; optional `doktyp` filters document
        type ('prot', 'mot', 'prop', 'sou', 'sfs', ...), and `from_date` /
        `to_date` accept YYYY or YYYY-MM-DD.  Results carry work_id=dok_id,
        title, reference_code (beteckning/rm), date, snippet and page_url.
        With include_text=True the plain-text document is fetched for each
        returned hit (text_preview).  Pass only `dok_id` to read one document's
        plain text directly.  With exclude_cited=True documents already in
        citations.jsonl (source='riksdagen') are skipped.
        """
        if dok_id and not (q or "").strip():
            res = await self._riksdagen_fetch_text(str(dok_id).strip())
            if res.get("ok"):
                res.update(self._make_link(
                    RIKSDAGEN_SITE_DOK_URL + urllib.parse.quote(str(dok_id).strip(), safe="") + "/",
                    str(dok_id).strip(),
                ))
            return res
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "riksdagen", "error": "q or dok_id is required"}
        try:
            limit = max(1, min(50, int(limit)))
            offset = max(0, int(offset))
        except Exception:
            return {"ok": False, "source": "riksdagen",
                    "error": "limit and offset must be integers"}
        cited = self._cited_index() if exclude_cited else None
        fetch_n = limit
        if cited is not None:
            cited_n = len((cited.get("generic_keys") or {}).get("riksdagen") or ())
            fetch_n = min(50, limit + min(cited_n, 50))
        page_num = (offset // limit) + 1 if limit else 1
        params: Dict[str, Any] = {
            "sok": q,
            "utformat": "json",
            "p": page_num,
            "sz": fetch_n,
        }
        if doktyp:
            params["doktyp"] = str(doktyp).strip()
        if from_date is None and from_year is not None:
            from_date = str(from_year)
        if to_date is None and to_year is not None:
            to_date = str(to_year)
        fd = self._riksdagen_date(from_date, end=False)
        td = self._riksdagen_date(to_date, end=True)
        if fd:
            params["from"] = fd
        if td:
            params["tom"] = td
        r = await self._ahttp_json(RIKSDAGEN_DOKLISTA_URL, params)
        if not r.get("ok"):
            return {"ok": False, "source": "riksdagen",
                    **{k: v for k, v in r.items() if k != "ok"}}
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        dl = payload.get("dokumentlista") if isinstance(payload.get("dokumentlista"), dict) else {}
        docs = dl.get("dokument")
        if isinstance(docs, dict):
            raw_docs = [docs]
        elif isinstance(docs, list):
            raw_docs = [d for d in docs if isinstance(d, dict)]
        else:
            raw_docs = []
        try:
            total_hits = int(dl.get("@traffar") or 0)
        except Exception:
            total_hits = 0
        results: List[Dict[str, Any]] = []
        excluded = 0
        for raw in raw_docs:
            item = self._riksdagen_normalize(raw)
            if cited is not None and self._generic_is_cited(
                cited, "riksdagen", item.get("work_id"), page_url=item.get("page_url"),
            ):
                excluded += 1
                continue
            if len(results) < limit:
                results.append(item)
        if include_text and results:
            texts = await asyncio.gather(
                *(self._riksdagen_fetch_text(str(item.get("dok_id"))) for item in results),
                return_exceptions=True,
            )
            for item, tres in zip(results, texts):
                if isinstance(tres, dict) and tres.get("ok"):
                    item["text_preview"] = tres.get("text", "")[:4000]
                    item["text_chars"] = tres.get("text_chars")
                    item["text_truncated"] = bool(tres.get("truncated"))
                elif isinstance(tres, Exception):
                    item["text_error"] = f"{type(tres).__name__}: {tres}"
                elif isinstance(tres, dict):
                    item["text_error"] = tres.get("error")
        has_more = (offset + len(raw_docs)) < total_hits
        out: Dict[str, Any] = {
            "ok": True,
            "source": "riksdagen",
            "query": q,
            "doktyp": doktyp,
            "from_date": fd,
            "to_date": td,
            "total_hits": total_hits,
            "returned": len(results),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "next_offset": (offset + len(raw_docs)) if has_more else None,
            "results": results,
            "note": "Riksdagen open data covers parliamentary documents; verify quotations against the linked document at page_url.",
        }
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = excluded
        return out
