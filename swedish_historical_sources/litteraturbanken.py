"""Litteraturbanken search, download, offline reading, images and authority tools."""

from __future__ import annotations

import base64
import bisect
import io
import json
import os
import posixpath
import re
import urllib.parse
import zipfile
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple, Union


DEFAULT_INCLUDE = (
    "lbworkid,title,shorttitle,sort_date.plain,imprintyear,"
    "main_author.full_name,main_author.authorid,titleid,startpagename,"
    "mediatype,has_epub,url"
)
LIST_INCLUDE = (
    "lbworkid,title,shorttitle,sort_date.plain,imprintyear,"
    "main_author.full_name,main_author.authorid,titleid,startpagename,"
    "mediatype,has_epub"
)
WORD_RE = re.compile(r"\w+", re.UNICODE)
PAGE_MARK_RE = re.compile(r"\[\[page ([^\]]*)\]\]")
BLOCK_TAGS = {
    "p", "div", "section", "article", "blockquote", "li", "ul", "ol", "tr",
    "table", "h1", "h2", "h3", "h4", "h5", "h6", "figure", "figcaption",
    "header", "footer", "aside", "dl", "dt", "dd",
}


class _XHTMLTextParser(HTMLParser):
    """Turn Litteraturbanken XHTML into readable text with page markers."""

    def __init__(self, seen_pages: Optional[set] = None) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.skip = 0
        self.seen_pages = seen_pages if seen_pages is not None else set()

    def _mark(self, label: Any) -> None:
        lab = str(label).strip() if label is not None else ""
        if lab and lab in self.seen_pages:
            return
        if lab:
            self.seen_pages.add(lab)
            self.parts.append(f"\n\n[[page {lab}]]\n\n")
        else:
            self.parts.append("\n\n[[page]]\n\n")

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in ("head", "script", "style"):
            self.skip += 1
            return
        if self.skip:
            return
        a = dict(attrs)
        if tag == "a":
            aid = (a.get("id") or "").strip()
            m = re.fullmatch(r"start([A-Za-z0-9]+)", aid)
            if m:
                self._mark(m.group(1))
        elif tag == "span":
            etype = (a.get("epub:type") or a.get("type") or "").lower()
            if "pagebreak" in etype:
                self._mark(a.get("title") or (a.get("id") or "").replace("page", ""))

        if tag == "br":
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("head", "script", "style"):
            if self.skip:
                self.skip -= 1
            return
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        data = data.replace("\u00ad", "").replace("\u200b", "")
        data = re.sub(r"\s+", " ", data)
        if data:
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


class LitteraturbankenMixin:
    """Litteraturbanken-specific retrieval, cache, image and authority methods."""

    @staticmethod
    def _join_words(words: List[Dict[str, Any]]) -> str:
        out = ""
        for item in words or []:
            w = item.get("word") if isinstance(item, dict) else None
            if not isinstance(w, str) or not w:
                continue
            if not out:
                out = w
            elif w in ",.;:!?)]}" or out.endswith(("(", "[", "«", "“")):
                out += w
            else:
                out += " " + w
        return out

    def _join_snippet(
        self, left_words: List[Dict[str, Any]], match_words: List[Dict[str, Any]],
        right_words: List[Dict[str, Any]],
    ) -> str:
        text = self._join_words(left_words)
        match = self._join_words(match_words)
        if match:
            marked = f"**{match}**"
            if text and match[0] in ",.;:!?)]}":
                text += marked
            elif text:
                text += " " + marked
            else:
                text = marked
        right = self._join_words(right_words)
        if right:
            if text and right[0] in ",.;:!?)]}":
                text += right
            elif text:
                text += " " + right
            else:
                text = right
        return text.strip()

    def _work_summary(self, src: Dict[str, Any]) -> Dict[str, Any]:
        src = src or {}
        author = src.get("main_author")
        if not isinstance(author, dict):
            authors = src.get("authors") or src.get("work_authors") or []
            author = authors[0] if authors and isinstance(authors[0], dict) else {}
        year_obj = src.get("sort_date") or src.get("sort_date_imprint") or {}
        year = year_obj.get("plain") if isinstance(year_obj, dict) else year_obj
        if not year:
            year = src.get("imprintyear")
        title = self._clean_text(src.get("shorttitle") or src.get("title"))
        full_title = self._clean_text(src.get("title"))
        out: Dict[str, Any] = {
            "work_id": src.get("lbworkid") or src.get("work_id"),
            "title": title,
            "author": self._clean_text(author.get("full_name")),
            "author_id": author.get("authorid"),
            "year": year,
            "mediatype": src.get("mediatype") or src.get("doc_type"),
        }
        if full_title and full_title != title:
            out["full_title"] = full_title
        if "has_epub" in src:
            out["has_epub"] = bool(src.get("has_epub"))
        if src.get("doc_type"):
            out["doc_type"] = src.get("doc_type")
        url = src.get("url")
        if isinstance(url, str) and url:
            out["site_url"] = url if url.startswith("http") else (
                self.valves.site_url.rstrip("/") + "/" + url.lstrip("/"))
        else:
            aid = out.get("author_id")
            tid = src.get("titleid") or src.get("work_titleid")
            sp = src.get("startpagename")
            mt = out.get("mediatype")
            if aid and tid and sp and mt:
                path = f"/författare/{aid}/titlar/{tid}/sida/{sp}/{mt}"
                out["site_url"] = self.valves.site_url.rstrip("/") + urllib.parse.quote(path, safe="/")
        return {k: v for k, v in out.items() if v is not None}

    def _abs_site_url(self, url: Any) -> Optional[str]:
        if not isinstance(url, str) or not url:
            return None
        if url.startswith("http"):
            return url
        return self.valves.site_url.rstrip("/") + "/" + url.lstrip("/")

    def _site_urls_from_records(self, recs: List[Dict[str, Any]]) -> Dict[str, str]:
        urls: Dict[str, str] = {}
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            mt = rec.get("mediatype") or rec.get("doc_type")
            u = self._abs_site_url(rec.get("url"))
            if mt and u:
                urls[str(mt)] = u
        return urls

    def _url_for_page(
        self, start_url: Optional[str], page: Any = None, mediatype: Optional[str] = None,
    ) -> Optional[str]:
        """Turn a work's start URL into a direct page URL on litteraturbanken.se."""
        start = self._abs_site_url(start_url)
        if not start:
            return None
        if "/sida/" not in start:
            return start
        prefix, rest = start.split("/sida/", 1)
        bits = rest.split("/")
        current_mt = bits[1] if len(bits) > 1 and bits[1] else "etext"
        mt = mediatype or current_mt
        if page is None or str(page).strip() == "":
            if mt == current_mt:
                return start
            return f"{prefix}/sida/{bits[0]}/{mt}"
        return f"{prefix}/sida/{urllib.parse.quote(str(page).strip(), safe='')}/{mt}"

    def _read_meta(self, work_id: str) -> Dict[str, Any]:
        try:
            safe = self._safe_id(work_id)
            path = os.path.join(self._root(), "meta", f"{safe}.json")
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _update_meta(self, work_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        meta = self._read_meta(work_id)
        meta.update({k: v for k, v in (updates or {}).items() if v is not None})
        try:
            safe = self._safe_id(work_id)
            path = os.path.join(self._root(), "meta", f"{safe}.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return meta

    def _site_urls_for_work(self, work_id: str, fetch: bool = False) -> Tuple[Dict[str, str], Dict[str, Any]]:
        meta = self._read_meta(work_id)
        urls = meta.get("site_urls")
        if not isinstance(urls, dict) or not urls:
            urls = {}
            if fetch:
                r = self._work_info_raw(work_id)
                if r.get("ok"):
                    recs = [x for x in ((r.get("data") or {}).get("data") or []) if isinstance(x, dict)]
                    urls = self._site_urls_from_records(recs)
                    if urls:
                        meta = self._update_meta(work_id, {"site_urls": urls})
        return (urls if isinstance(urls, dict) else {}), meta

    def _start_page_links(
        self, start_url: Optional[str], page: Any, title: Optional[str],
        mediatype: Optional[str] = None,
    ) -> Dict[str, str]:
        url = self._url_for_page(start_url, page, mediatype)
        if not url:
            return {}
        label = title or "source"
        if page is not None and str(page).strip():
            label = f"{label}, p. {page}"
        return {"page_url": url, "markdown_link": f"[{label}]({url})"}

    def _page_links_from_urls(
        self, urls: Dict[str, str], page: Any, title: Optional[str],
        prefer: str = "etext",
    ) -> Dict[str, str]:
        urls = urls or {}
        etext_url = self._url_for_page(urls.get("etext"), page, "etext") if urls.get("etext") else None
        faks_url = self._url_for_page(urls.get("faksimil"), page, "faksimil") if urls.get("faksimil") else None
        primary = (faks_url or etext_url) if prefer == "faksimil" else (etext_url or faks_url)
        if not primary:
            for mt, u in urls.items():
                primary = self._url_for_page(u, page, mt)
                if primary:
                    break
        out: Dict[str, str] = {}
        if primary:
            label = title or "source"
            if page is not None and str(page).strip():
                label = f"{label}, p. {page}"
            out["page_url"] = primary
            out["markdown_link"] = f"[{label}]({primary})"
        if etext_url:
            out["etext_url"] = etext_url
        if faks_url:
            out["faksimil_url"] = faks_url
        return out

    def _cached_page_links(
        self, work_id: str, page: Any = None, urls: Optional[Dict[str, str]] = None,
        meta: Optional[Dict[str, Any]] = None, prefer: str = "etext",
    ) -> Dict[str, str]:
        if urls is None or meta is None:
            fetched_urls, fetched_meta = self._site_urls_for_work(work_id, fetch=True)
            if urls is None:
                urls = fetched_urls
            if meta is None:
                meta = fetched_meta
        title = (meta or {}).get("title") or work_id
        return self._page_links_from_urls(urls or {}, page, title, prefer=prefer)

    async def probe(self) -> Dict[str, Any]:
        """Check API/site connectivity and the persistent cache directory.

        Run this first if a request fails unexpectedly.  It distinguishes
        missing outbound network from bad work IDs or missing formats.
        """
        api = await self._aapi_json("GET", "/deployment_info")
        opds_url = self.valves.site_url.rstrip("/") + "/api/opds/"
        opds = await self._afetch("GET", opds_url, headers={"Accept": "application/atom+xml,*/*"})
        try:
            root = self._root()
            test = os.path.join(root, ".write_test")
            with open(test, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(test)
            writable = True
        except Exception as exc:
            root = os.path.abspath(self.valves.cache_dir)
            writable = False
            api.setdefault("cache_error", f"{type(exc).__name__}: {exc}")
        return {
            "ok": bool(api.get("ok")),
            "api_reachable": bool(api.get("ok")),
            "site_reachable": opds["status"] == 200,
            "base_url": self.valves.base_url,
            "site_url": self.valves.site_url,
            "cache_dir": root,
            "cache_writable": writable,
            "deployment_info": api.get("data") if api.get("ok") else api,
            "opds_status": opds["status"],
            "opds_content_type": opds.get("ctype"),
        }

    async def search(
        self, q: str, limit: int = 10, offset: int = 0,
        authors: Optional[str] = None, about_authors: Optional[str] = None,
        work_ids: Optional[str] = None, prefix: bool = False,
        suffix: bool = False, word_form_only: bool = False,
        modernized: Optional[bool] = None, proofread: Optional[bool] = None,
        include_modernized: bool = True, fragments: int = 3,
        exclude_cited: bool = False, topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Full-text search across Litteraturbanken works, with snippets.

        This is the best first search for finding sources that mention a person,
        place or phrase.  Returned snippets include the printed page label when
        the API provides it, plus `page_url` (a direct link to that page in the
        LB viewer) and `markdown_link` ready to paste into the final answer.
        Use markdown_link/page_url for citations so readers can click straight to
        the cited page.  Use work_ids='lb2389992' to search one work, or
        authors='KellgrenJH' to restrict to works by that author.

        Args:
          q: search string (spaces are allowed).
          limit: number of works to return (1-50).
          offset: result offset for paging.
          authors: optional authorid filter (single id or comma-separated).
          about_authors: optional authorid filter for works about an author.
          work_ids: optional lbworkid filter (single id or comma-separated).
          prefix / suffix: allow prefix/suffix word matching.
          word_form_only: restrict to the exact word form.
          modernized / proofread: optional boolean flags.
          include_modernized: include modernized spellings (default true).
          fragments: snippets per work (1-20).
          exclude_cited: when True, omit snippets whose page is already recorded
             in the whole citation ledger (all chats) and omit works left with
             no uncited snippets; scans extra API results to fill `limit`.
             Useful after earlier searches to surface only new pages. Default False.
        """
        q = (q or "").strip()
        if not q:
            return {"ok": False, "error": "empty query"}
        limit = max(1, min(50, int(limit)))
        offset = max(0, int(offset))
        base_params: Dict[str, Any] = {
            "number_of_fragments": max(1, min(20, int(fragments))),
            "include": DEFAULT_INCLUDE,
        }
        if authors:
            base_params["authors"] = authors
        if about_authors:
            base_params["about_authors"] = about_authors
        if work_ids:
            base_params["work_ids"] = work_ids
        if prefix:
            base_params["prefix"] = True
        if suffix:
            base_params["suffix"] = True
        if word_form_only:
            base_params["word_form_only"] = True
        if modernized is not None:
            base_params["modernized"] = modernized
        if proofread is not None:
            base_params["proofread"] = proofread
        if include_modernized is not None:
            base_params["include_modernized"] = include_modernized

        cited = self._cited_index(topic=topic) if exclude_cited else None
        excluded_keys: set = set()
        excluded_works = 0
        results: List[Dict[str, Any]] = []
        total_works: Any = None
        total_n = 0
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
                fetch_n = min(50, remaining + min(len(cited["lb"]), 50))
            params = dict(base_params)
            params["from"] = raw_offset
            params["to"] = raw_offset + fetch_n
            # The site lowercases searches; the index stores lowercase word forms.
            r = await self._aapi_json(
                "GET",
                f"/search/{urllib.parse.quote(q.lower(), safe='')}",
                params=params,
            )
            if not r.get("ok"):
                if attempts == 0 and not results:
                    return r
                warning = str(r.get("error") or "search request failed")
                break
            payload = r.get("data") or {}
            if attempts == 0:
                total_works = payload.get("hits")
                try:
                    total_n = int(total_works or 0)
                except Exception:
                    total_n = 0
            raw_hits = [x for x in (payload.get("data") or []) if isinstance(x, dict)]
            if not raw_hits:
                raw_end = raw_offset
                break
            batch_start = raw_offset
            processed = 0
            for hit in raw_hits:
                if len(results) >= limit:
                    break
                processed += 1
                src = hit.get("source") if isinstance(hit.get("source"), dict) else hit
                item = self._work_summary(src)
                snippets: List[Dict[str, Any]] = []
                for frag in (hit.get("highlight") or [])[:params["number_of_fragments"]]:
                    if not isinstance(frag, dict):
                        continue
                    text = self._join_snippet(
                        (frag.get("left_context") or [])[-8:],
                        frag.get("match") or [],
                        (frag.get("right_context") or [])[:8],
                    )
                    attrs: Dict[str, Any] = {}
                    if frag.get("match"):
                        attrs = frag["match"][0].get("attrs") or {}
                    elif frag.get("left_context"):
                        attrs = frag["left_context"][-1].get("attrs") or {}
                    page = attrs.get("n")
                    ix = attrs.get("ix")
                    snip: Dict[str, Any] = {"text": text.strip()}
                    if page is not None:
                        snip["page"] = page
                    if ix is not None:
                        snip["page_index"] = ix
                    start = self._abs_site_url(src.get("url")) or item.get("site_url")
                    snip.update(self._start_page_links(
                        start, page, item.get("title") or item.get("work_id"),
                        src.get("mediatype") or item.get("mediatype"),
                    ))
                    snippets.append(snip)
                if cited is not None and snippets:
                    kept: List[Dict[str, Any]] = []
                    for sn in snippets:
                        key = self._lb_page_key(
                            item.get("work_id"), sn.get("page_url"), sn.get("page")
                        )
                        if key and key in cited["lb"]:
                            excluded_keys.add(key)
                            continue
                        kept.append(sn)
                    if not kept:
                        excluded_works += 1
                        continue
                    snippets = kept
                if snippets:
                    item["snippets"] = snippets
                results.append(item)
            raw_end = batch_start + processed
            raw_offset = raw_end
            attempts += 1
            if (cited is None or raw_end >= total_n
                    or len(results) >= limit or attempts >= 6):
                break
            if processed == 0:
                break

        has_more = raw_end < total_n
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "query": q,
            "total_works": total_works,
            "returned": len(results),
            "offset": offset,
            "has_more": has_more,
            "results": results,
        }
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = len(excluded_keys)
            if excluded_works:
                out["excluded_cited_works"] = excluded_works
            out["next_offset"] = raw_end if has_more else None
        if warning:
            out["warning"] = warning
        return out

    async def query_string(
        self, q: str, doc_types: str = "etext", limit: int = 10,
        offset: int = 0, include: Optional[str] = None,
        sort_field: Optional[str] = None, author_aggregation: bool = False,
    ) -> Dict[str, Any]:
        """Elasticsearch query_string search for fuzzy/wildcard/proximity work.

        Unlike search(), this forwards Lucene syntax.  It returns work metadata,
        not snippets, so download the chosen work with fetch_work() and read it.
        Examples:
          Officerare~2          fuzzy (edit distance 2; catches OCR errors)
          Fried*                wildcard/prefix
          "Wier Vier"~3         terms within 3 positions
          befattning AND officerare
          name_for_index:Frans* field-scoped
        """
        q = (q or "").strip()
        if not q:
            return {"ok": False, "error": "empty query"}
        limit = max(1, min(50, int(limit)))
        offset = max(0, int(offset))
        params: Dict[str, Any] = {
            "q": q, "from": offset, "to": offset + limit,
            "include": include or DEFAULT_INCLUDE,
        }
        if sort_field:
            params["sort_field"] = sort_field
        if author_aggregation:
            params["author_aggregation"] = True
        r = await self._aapi_json(
            "GET",
            f"/query_string/{urllib.parse.quote(doc_types, safe=',')}",
            params=params,
        )
        if not r.get("ok"):
            return r
        payload = r.get("data") or {}
        results = [self._work_summary(x) for x in (payload.get("data") or []) if isinstance(x, dict)]
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "query": q,
            "doc_types": doc_types,
            "total_works": payload.get("hits"),
            "distinct_hits": payload.get("distinct_hits"),
            "returned": len(results),
            "offset": offset,
            "results": results,
        }
        if author_aggregation:
            aggs = [x for x in (payload.get("author_aggregation") or []) if isinstance(x, dict)]
            aggs.sort(key=lambda x: x.get("doc_count") or 0, reverse=True)
            out["author_aggregation"] = aggs[:30]
        return out

    async def search_by_date(
        self, year_from: int, year_to: int, doc_types: str = "etext",
        limit: int = 25, offset: int = 0, date_field: str = "sort_date.plain",
        order: str = "asc", include: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Find works whose date is inside a year range (inclusive).

        Uses a raw Elasticsearch range query on /query/{doc_types}.  This is
        the reliable date filter; the old text_filter expression path is not.
        Example: search_by_date(1780, 1800) gives works printed 1780-1800.
        """
        if int(year_from) > int(year_to):
            return {"ok": False, "error": "year_from must be <= year_to"}
        order = order if order in ("asc", "desc") else "asc"
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        query_obj = {
            "query": {"range": {date_field: {"gte": str(year_from), "lte": str(year_to)}}},
            "sort": [{date_field: {"order": order}}],
        }
        params = {
            "search": json.dumps(query_obj, ensure_ascii=False),
            "from": offset,
            "to": offset + limit,
            "include": include or DEFAULT_INCLUDE,
        }
        r = await self._aapi_json(
            "GET",
            f"/query/{urllib.parse.quote(doc_types, safe=',')}",
            params=params,
        )
        if not r.get("ok"):
            return r
        payload = r.get("data") or {}
        results = [self._work_summary(x) for x in (payload.get("data") or []) if isinstance(x, dict)]
        return {
            "ok": True,
            "source": "litteraturbanken",
            "year_from": int(year_from),
            "year_to": int(year_to),
            "date_field": date_field,
            "total_works": payload.get("hits"),
            "returned": len(results),
            "offset": offset,
            "results": results,
        }

    def _work_info_raw(self, work_id: str) -> Dict[str, Any]:
        return self._api_json("GET", "/get_work_info", params={
            "lbworkid": work_id,
            "exclude": "content_vector,text,sourcedesc,errata,parts",
        })

    async def _awork_info_raw(self, work_id: str) -> Dict[str, Any]:
        return await self._aapi_json("GET", "/get_work_info", params={
            "lbworkid": work_id,
            "exclude": "content_vector,text,sourcedesc,errata,parts",
        })

    @staticmethod
    def _faksimil_from_recs(recs: List[Dict[str, Any]]) -> Dict[str, Any]:
        fak = None
        for x in recs:
            if not isinstance(x, dict):
                continue
            mt = x.get("mediatype") or x.get("doc_type")
            if mt == "faksimil" and isinstance(x.get("pages"), list) and x.get("pages"):
                fak = x
                break
        if not fak:
            return {}
        update: Dict[str, Any] = {
            "faksimil_pages": [dict(p) for p in (fak.get("pages") or []) if isinstance(p, dict)],
            "faksimil_width": fak.get("width"),
            "faksimil_sizes": fak.get("faksimil_sizes"),
        }
        return {k: v for k, v in update.items() if v is not None}

    async def get_work_info(self, work_id: str) -> Dict[str, Any]:
        """Bibliographic metadata, available formats and page information.

        Returns every mediatype record for the work (usually etext, faksimil
        and/or pdf), including whether an EPUB exists, export formats, page
        count and faksimil image sizes.  Use fetch_work() for text and
        get_page_image() for a facsimile page.
        """
        work_id = (work_id or "").strip()
        if not work_id:
            return {"ok": False, "source": "litteraturbanken",
                    "error": "work_id is required"}
        r = await self._awork_info_raw(work_id)
        if not r.get("ok"):
            return {**r, "source": "litteraturbanken"}
        payload = r.get("data") or {}
        recs = [x for x in (payload.get("data") or []) if isinstance(x, dict)]
        if not recs:
            return {"ok": False, "source": "litteraturbanken",
                    "work_id": work_id, "error": "work not found"}

        summary = self._work_summary(recs[0])
        records: List[Dict[str, Any]] = []
        for rec in recs:
            mt = rec.get("mediatype") or rec.get("doc_type")
            exports = []
            for exp in rec.get("export") or []:
                if isinstance(exp, dict):
                    exports.append({"type": exp.get("type"), "size": exp.get("size"),
                                    "updated": exp.get("updated")})
            pages = rec.get("pages") or []
            page_labels = [str(p.get("pagename")) for p in pages if isinstance(p, dict)]
            rec_out: Dict[str, Any] = {
                "mediatype": mt,
                "doc_type": rec.get("doc_type"),
                "urn": rec.get("urn"),
                "has_epub": bool(rec.get("has_epub")),
                "searchable": rec.get("searchable"),
                "proofread": rec.get("proofread"),
                "page_count": rec.get("page_count"),
                "start_page": rec.get("startpagename"),
                "end_page": rec.get("endpagename"),
                "language": rec.get("language"),
                "license": rec.get("license"),
                "exports": exports,
                "page_labels_preview": page_labels[:12],
                "page_labels_count": len(page_labels),
                "site_url": self._abs_site_url(rec.get("url")),
            }
            if rec.get("has_epub"):
                rec_out["epub_url"] = (
                    self.valves.site_url.rstrip("/")
                    + f"/api/opds/download/{urllib.parse.quote(work_id, safe='')}.epub"
                )
            if mt == "faksimil" or rec.get("faksimil_sizes"):
                rec_out["faksimil_sizes"] = rec.get("faksimil_sizes")
                rec_out["faksimil_widths"] = rec.get("width")
                rec_out["has_page_images"] = bool(pages)
            records.append({k: v for k, v in rec_out.items() if v is not None})

        site_urls = self._site_urls_from_records(recs)
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "work_id": work_id,
            **summary,
            "available_mediatypes": [r.get("mediatype") for r in records if r.get("mediatype")],
            "has_epub": any(r.get("has_epub") for r in records),
            "site_urls": site_urls,
            "records": records,
        }
        meta_updates: Dict[str, Any] = {
            "work_id": work_id,
            "title": summary.get("title"),
            "author": summary.get("author"),
            "site_urls": site_urls,
        }
        meta_updates.update(self._faksimil_from_recs(recs))
        self._update_meta(work_id, meta_updates)
        intro = next((rec.get("workintro") for rec in recs if rec.get("workintro")), "")
        intro_text = self._strip_html(intro)
        if intro_text:
            out["description"] = intro_text[:1200]
            if len(intro_text) > 1200:
                out["description_truncated"] = True
        return out

    async def list_works(
        self, doc_types: str = "etext", author_id: Optional[str] = None,
        about_author: bool = False, filter_string: Optional[str] = None,
        sort_field: Optional[str] = None, size: int = 20,
        after: Optional[str] = None, show_all: bool = False,
        include: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List catalogue works, optionally by/about an author.

        Cursor pagination: keep the same filters and pass the returned `next`
        value as `after` for the next page.  With author_id set, about_author
        chooses works about that person instead of works written by them.
        """
        size = max(1, min(1000, int(size)))
        params: Dict[str, Any] = {
            "size": size,
            "include": include or LIST_INCLUDE,
        }
        if after:
            params["after"] = after
        if filter_string:
            params["filter_string"] = filter_string
        if sort_field:
            params["sort_field"] = sort_field
        if show_all:
            params["show_all"] = True
        if author_id and about_author:
            params["about_author"] = True
        path = f"/list_all/{urllib.parse.quote(doc_types, safe=',')}"
        if author_id:
            path += "/" + urllib.parse.quote(author_id, safe="")
        r = await self._aapi_json("GET", path, params=params)
        if not r.get("ok"):
            return r
        payload = r.get("data") or {}
        results = [self._work_summary(x) for x in (payload.get("data") or []) if isinstance(x, dict)]
        return {
            "ok": True,
            "source": "litteraturbanken",
            "doc_types": doc_types,
            "author_id": author_id,
            "about_author": bool(author_id and about_author),
            "total_works": payload.get("hits"),
            "distinct_hits": payload.get("distinct_hits"),
            "returned": len(results),
            "next": payload.get("next"),
            "results": results,
        }

    @staticmethod
    def _form_download_ok(r: Dict[str, Any]) -> Tuple[bool, str]:
        if r.get("error") and r.get("status") == 0:
            return False, "network error"
        if r.get("status") != 200:
            return False, f"HTTP {r.get('status')}"
        data = r.get("data") or b""
        if not data:
            return False, "empty body"
        low = data[:200].lstrip().lower()
        if low.startswith(b"<!doctype") or low.startswith(b"<html"):
            return False, "HTML page instead of export"
        if data[:2] == b"PK":
            return False, "unexpected zip response"
        if low.startswith(b'{"error"') or (len(data) < 200 and low.startswith((b"{", b"["))):
            return False, "JSON error instead of export"
        if len(data) < 100:
            return False, f"too short ({len(data)} bytes)"
        return True, ""

    def _form_download(self, spec: str) -> Dict[str, Any]:
        url = self.valves.base_url.rstrip("/") + "/download"
        body = urllib.parse.urlencode({"files": spec}).encode("utf-8")
        return self._fetch(
            "POST", url, body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    async def _aform_download(self, spec: str) -> Dict[str, Any]:
        url = self.valves.base_url.rstrip("/") + "/download"
        body = urllib.parse.urlencode({"files": spec}).encode("utf-8")
        return await self._afetch(
            "POST", url, body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def _epub_to_text(self, raw: bytes) -> Tuple[str, Dict[str, Any]]:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            order: List[str] = []
            opf = ""
            opf_path = ""
            if "META-INF/container.xml" in names:
                container = zf.read("META-INF/container.xml").decode("utf-8", "replace")
                m = re.search(r'full-path=["\']([^"\']+)["\']', container)
                if m:
                    opf_path = urllib.parse.unquote(m.group(1))
                    if opf_path in names:
                        opf = zf.read(opf_path).decode("utf-8", "replace")
            if opf:
                base = posixpath.dirname(opf_path)
                manifest: Dict[str, str] = {}
                for item in re.finditer(r"<item\b[^>]*>", opf):
                    tag = item.group(0)
                    idm = re.search(r'\bid=["\']([^"\']+)["\']', tag)
                    hrefm = re.search(r'\bhref=["\']([^"\']+)["\']', tag)
                    if idm and hrefm:
                        href = urllib.parse.unquote(hrefm.group(1))
                        full = posixpath.normpath(posixpath.join(base, href)) if base else posixpath.normpath(href)
                        manifest[idm.group(1)] = full
                for ref in re.finditer(r"<itemref\b[^>]*\bidref=[\"']([^\"']+)[\"']", opf):
                    href = manifest.get(ref.group(1))
                    if href:
                        order.append(href)
            if not order:
                order = sorted(
                    n for n in names
                    if n.lower().endswith((".xhtml", ".html", ".htm"))
                    and os.path.basename(n).lower() != "nav.xhtml"
                )
            seen_pages: set = set()
            parts: List[str] = []
            for href in order:
                key = href.lstrip("./")
                if key not in names:
                    base_name = os.path.basename(key)
                    cand = [n for n in names if os.path.basename(n) == base_name]
                    if not cand:
                        continue
                    key = cand[0]
                parser = _XHTMLTextParser(seen_pages)
                parser.feed(zf.read(key).decode("utf-8", "replace"))
                parser.close()
                text = parser.text()
                if text:
                    parts.append(text)
            text = re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip()
            title = ""
            creator = ""
            if opf:
                tm = re.search(r"(?is)<dc:title[^>]*>(.*?)</dc:title>", opf)
                cm = re.search(r"(?is)<dc:creator[^>]*>(.*?)</dc:creator>", opf)
                if tm:
                    title = unescape(re.sub(r"<[^>]+>", "", tm.group(1))).strip()
                if cm:
                    creator = unescape(re.sub(r"<[^>]+>", "", cm.group(1))).strip()
            return text, {"title": title, "author": creator, "spine_documents": len(order)}

    def _save_work_text(
        self, work_id: str, text: str, source: str, raw_path: Optional[str],
        bytes_downloaded: int, meta: Optional[Dict[str, Any]] = None,
        truncated: bool = False, expected: Optional[int] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        root = self._root()
        safe_wid = self._safe_id(work_id)
        path = os.path.join(root, "text", f"{safe_wid}-etext.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        markers = PAGE_MARK_RE.findall(text)
        meta = dict(meta or {})
        if not meta.get("site_urls"):
            fetched_urls, _ = self._site_urls_for_work(work_id, fetch=True)
            if fetched_urls:
                meta["site_urls"] = fetched_urls
        record = {
            **self._read_meta(work_id),
            "work_id": work_id,
            "text_path": path,
            "source": "litteraturbanken",
            "text_source": source,
            "chars": len(text),
            "page_markers": len(markers),
            "bytes_downloaded": bytes_downloaded,
            "truncated": bool(truncated),
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if expected is not None:
            record["missing_bytes"] = expected
        if meta.get("title"):
            record["title"] = meta["title"]
        if meta.get("author"):
            record["author"] = meta["author"]
        if meta.get("site_urls"):
            record["site_urls"] = meta["site_urls"]
        try:
            with open(os.path.join(root, "meta", f"{safe_wid}.json"), "w", encoding="utf-8") as fh:
                json.dump(record, fh, ensure_ascii=False, indent=2)
        except Exception:
            pass
        out: Dict[str, Any] = {
            "ok": True,
            "work_id": work_id,
            "source": "litteraturbanken",
            "text_source": source,
            "text_path": path,
            "raw_path": raw_path,
            "chars": len(text),
            "page_markers": len(markers),
            "first_page_markers": markers[:8],
            "bytes_downloaded": bytes_downloaded,
            "truncated": bool(truncated),
            "preview": text[:280].replace("\n", " "),
        }
        if meta.get("title"):
            out["title"] = meta["title"]
        if meta.get("author"):
            out["author"] = meta["author"]
        if expected is not None and truncated:
            out["expected_missing_bytes"] = expected
            out["note"] = (
                "The download response was a few bytes shorter than declared; "
                "the received text is cached, but the tail may be incomplete."
            )
        if len(text) < 1500:
            out["short_text_warning"] = (
                "This export is very short; it may be metadata only or an "
                "untranscribed manuscript. Check get_work_info()/get_page_image()."
            )
        urls = record.get("site_urls")
        if isinstance(urls, dict) and urls:
            out["site_urls"] = urls
            out.update(self._page_links_from_urls(
                urls, None, meta.get("title") or work_id,
                prefer="etext" if urls.get("etext") else "faksimil",
            ))
        if extra:
            out.update(extra)
        return out

    def _cached_work(self, work_id: str) -> Dict[str, Any]:
        root = self._root()
        safe_wid = self._safe_id(work_id)
        path = os.path.join(root, "text", f"{safe_wid}-etext.txt")
        if not os.path.exists(path):
            return {"ok": False, "source": "litteraturbanken",
                    "work_id": work_id, "error": "not cached",
                    "hint": "call fetch_work(work_id) first"}
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        meta: Dict[str, Any] = {}
        try:
            with open(os.path.join(root, "meta", f"{safe_wid}.json"), "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except Exception:
            pass
        markers = PAGE_MARK_RE.findall(text)
        out: Dict[str, Any] = {
            "ok": True,
            "work_id": work_id,
            "cached": True,
            "text_path": path,
            "chars": len(text),
            "page_markers": len(markers),
            "first_page_markers": markers[:8],
            "source": "litteraturbanken",
            "text_source": meta.get("text_source") or meta.get("source"),
            "preview": text[:280].replace("\n", " "),
        }
        for k in ("title", "author", "fetched_at", "truncated", "short_text_warning"):
            if meta.get(k) is not None:
                out[k] = meta[k]
        urls = meta.get("site_urls")
        if isinstance(urls, dict) and urls:
            out["site_urls"] = urls
            out.update(self._page_links_from_urls(urls, None, meta.get("title") or work_id))
        return out

    async def fetch_work(
        self, work_id: str, prefer: str = "epub", refresh: bool = False,
    ) -> Dict[str, Any]:
        """Download a whole work as text and cache it for reading/searching.

        work_id: lbworkid, e.g. 'lb2389992'.
        prefer:  'epub' (default; clean site OPDS route, spine-ordered with
                 page anchors) or 'txt' (form-encoded API /download fallback).
        refresh: re-download even if already cached.

        Writes lb_cache/text/<work_id>-etext.txt (with [[page N]] markers when
        available) so read_cached() and local_search() can use it immediately.
        """
        work_id = (work_id or "").strip()
        if not work_id:
            return {"ok": False, "source": "litteraturbanken", "error": "work_id is required"}
        if prefer not in ("epub", "txt"):
            return {"ok": False, "source": "litteraturbanken",
                    "error": "prefer must be 'epub' or 'txt'"}
        root = self._root()
        safe_wid = self._safe_id(work_id)
        text_path = os.path.join(root, "text", f"{safe_wid}-etext.txt")
        if os.path.exists(text_path) and not refresh:
            return self._cached_work(work_id)

        attempts: List[Dict[str, Any]] = []
        modes = ["epub", "txt"] if prefer == "epub" else ["txt", "epub"]
        for mode in modes:
            if mode == "epub":
                url = (self.valves.site_url.rstrip("/")
                       + f"/api/opds/download/{urllib.parse.quote(work_id, safe='')}.epub")
                r = await self._afetch("GET", url, headers={"Accept": "application/epub+zip,application/zip,*/*"})
                ctype = r.get("ctype") or ""
                if r.get("status") == 200 and (r.get("data") or b"")[:2] == b"PK":
                    try:
                        text, meta = self._epub_to_text(r["data"])
                    except Exception as exc:
                        attempts.append({"mode": "epub", "status": r.get("status"),
                                         "error": f"invalid epub: {type(exc).__name__}: {exc}"})
                        continue
                    if text:
                        raw_path = os.path.join(root, "raw", f"{safe_wid}.epub")
                        with open(raw_path, "wb") as fh:
                            fh.write(r["data"])
                        return self._save_work_text(
                            work_id, text, "epub", raw_path, len(r["data"]), meta=meta,
                        )
                    attempts.append({"mode": "epub", "status": r.get("status"),
                                     "error": "epub produced no text"})
                else:
                    attempts.append({
                        "mode": "epub", "status": r.get("status"), "ctype": ctype,
                        "bytes": len(r.get("data") or b""),
                        "error": r.get("error"),
                    })
            else:
                for mediatype in ("etext", "faksimil"):
                    spec = f"{work_id}-{mediatype}-txt"
                    r = await self._aform_download(spec)
                    ok, reason = self._form_download_ok(r)
                    if not ok:
                        attempts.append({
                            "mode": "txt", "spec": spec, "status": r.get("status"),
                            "ctype": r.get("ctype"), "bytes": len(r.get("data") or b""),
                            "error": reason,
                        })
                        continue
                    data = r.get("data") or b""
                    text = data.decode("utf-8", "replace").lstrip("\ufeff")
                    raw_path = os.path.join(root, "raw", f"{safe_wid}.txt")
                    with open(raw_path, "wb") as fh:
                        fh.write(data)
                    meta = {"title": "", "author": ""}
                    first_lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:2]
                    if first_lines:
                        meta["title"] = first_lines[0]
                    if len(first_lines) > 1:
                        meta["author"] = first_lines[1]
                    extra = {}
                    if mediatype == "faksimil":
                        extra["note"] = (
                            "This work has no etext export; fetched the faksimil "
                            "text export, which may only be metadata/description."
                        )
                    return self._save_work_text(
                        work_id, text, f"{mediatype}-txt", raw_path, len(data),
                        meta=meta, truncated=bool(r.get("truncated")),
                        expected=r.get("expected"), extra=extra,
                    )

        return {
            "ok": False, "source": "litteraturbanken", "work_id": work_id,
            "error": "no route produced text",
            "attempts": attempts,
            "hint": "Check the work id with get_work_info(); a faksimil-only work "
                    "may have no transcription. Page images still work via get_page_image().",
        }

    async def fetch_many(
        self, work_ids: List[str], prefer: str = "epub", refresh: bool = False,
    ) -> Dict[str, Any]:
        """Fetch several works in sequence; each result is cached independently."""
        results = []
        for wid in work_ids or []:
            results.append(await self.fetch_work(wid, prefer=prefer, refresh=refresh))
        ok = [r for r in results if r.get("ok")]
        return {
            "ok": bool(ok),
            "n_requested": len(work_ids or []),
            "n_ok": len(ok),
            "total_chars": sum(r.get("chars", 0) for r in ok),
            "results": results,
        }

    async def list_cached(self) -> Dict[str, Any]:
        """Inventory of downloaded texts, with character counts and metadata."""
        root = self._root()
        tdir = os.path.join(root, "text")
        mdir = os.path.join(root, "meta")
        out: Dict[str, Any] = {"texts": [], "raw_files": [], "cache_dir": root}
        for name in sorted(os.listdir(tdir)):
            if not name.endswith(".txt"):
                continue
            p = os.path.join(tdir, name)
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except Exception:
                continue
            work_id = (name[:-len("-etext.txt")]
                       if name.endswith("-etext.txt") else name.split("-")[0])
            item: Dict[str, Any] = {
                "work_id": work_id, "file": name, "path": p,
                "chars": len(text), "page_markers": len(PAGE_MARK_RE.findall(text)),
            }
            try:
                with open(os.path.join(mdir, f"{work_id}.json"), "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                for k in ("title", "author", "source", "fetched_at"):
                    if meta.get(k):
                        item[k] = meta[k]
            except Exception:
                pass
            out["texts"].append(item)
        rdir = os.path.join(root, "raw")
        for name in sorted(os.listdir(rdir)):
            if name.startswith("_dl_"):
                continue
            p = os.path.join(rdir, name)
            if os.path.isfile(p):
                out["raw_files"].append({"name": name, "bytes": os.path.getsize(p)})
        out["total_chars"] = sum(x["chars"] for x in out["texts"])
        return out

    @staticmethod
    def _page_at_offset(markers: List[Tuple[int, int, str]], offset: int) -> Optional[str]:
        if not markers:
            return None
        idx = bisect.bisect_right([m[0] for m in markers], offset) - 1
        if idx < 0:
            return None
        label = markers[idx][2].strip()
        return label or None

    async def read_cached(
        self, work_id: str, offset: int = 0, max_chars: int = 8000,
        page: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read a slice of cached text, optionally starting at a printed page.

        Use offset + next_offset to paginate.  Pass page='22' or page='I' to
        start at that [[page N]] marker instead.  current_page is the nearest
        printed-page marker at or before the returned text.  The result also
        includes page_url/markdown_link for opening that page in the LB viewer.
        """
        root = self._root()
        safe_wid = self._safe_id(work_id)
        path = os.path.join(root, "text", f"{safe_wid}-etext.txt")
        if not os.path.exists(path):
            return {"ok": False, "source": "litteraturbanken", "work_id": work_id,
                    "error": f"work {work_id} is not cached; call fetch_work(work_id) first"}
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
        marks = [(m.start(), m.end(), m.group(1)) for m in PAGE_MARK_RE.finditer(data)]
        if page is not None:
            want = str(page).strip()
            hit = next((m for m in marks if m[2].strip() == want), None)
            if not hit:
                return {"ok": False, "work_id": work_id,
                        "error": f"page marker {want!r} not found",
                        "available_markers_preview": [m[2] for m in marks[:30]]}
            offset = hit[0]
        offset = max(0, int(offset))
        max_chars = max(1, min(30000, int(max_chars)))
        chunk = data[offset:offset + max_chars]
        nxt = offset + len(chunk)
        current_page = self._page_at_offset(marks, offset)
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "work_id": work_id,
            "path": path,
            "total_chars": len(data),
            "offset": offset,
            "next_offset": nxt,
            "eof": nxt >= len(data),
            "current_page": current_page,
            "text": chunk,
        }
        out.update(self._cached_page_links(work_id, current_page))
        return out

    async def local_search(
        self, query: str, work_id: Optional[str] = None, fuzzy: bool = True,
        max_edit: int = 2, fold: str = "diacritics", near: Optional[int] = None,
        context_chars: int = 180, max_hits: int = 40,
    ) -> Dict[str, Any]:
        """Search cached texts offline: diacritic folding, fuzzy, proximity.

        Needs no network.  `fold` is 'none', 'diacritics' (folds é/ü, keeps
        å/ä/ö distinct) or 'aggressive' (also folds å/ä/ö).  `near` is an
        optional character span for multi-word matches; None means adjacent.
        Every hit includes char_offset and printed page so read_cached() can
        retrieve the exact passage.  Each hit also carries page_url,
        markdown_link and faksimil_url (when available); use markdown_link in
        the final answer so citations open directly at the cited page.
        """
        if fold not in ("none", "diacritics", "aggressive"):
            return {"ok": False, "error": "fold must be none, diacritics or aggressive"}
        root = self._root()
        tdir = os.path.join(root, "text")
        names = [n for n in sorted(os.listdir(tdir)) if n.endswith(".txt")]
        if work_id:
            prefix = self._safe_id(work_id) + "-"
            names = [n for n in names if n.startswith(prefix)]
        if not names:
            return {"ok": False, "error": "no cached texts match",
                    "work_id": work_id, "hint": "call fetch_work() first"}

        q_parts = [m.group(0) for m in WORD_RE.finditer(query or "")]
        q_folded = [self._fold(p, fold) for p in q_parts]
        if not q_folded:
            return {"ok": False, "error": "empty query"}
        max_edit = max(0, min(4, int(max_edit)))
        max_hits = max(1, min(200, int(max_hits)))
        hits: List[Dict[str, Any]] = []
        total = 0
        for name in names:
            path = os.path.join(tdir, name)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except Exception:
                continue
            tokens = [(m.start(), m.end(), m.group()) for m in WORD_RE.finditer(text)]
            if not tokens:
                continue
            marks = [(m.start(), m.end(), m.group(1)) for m in PAGE_MARK_RE.finditer(text)]
            work_key = (name[:-len("-etext.txt")]
                        if name.endswith("-etext.txt") else name.split("-")[0])
            urls, meta = self._site_urls_for_work(work_key, fetch=True)
            folded = [self._fold(t[2], fold) for t in tokens]
            if fuzzy:
                uniq = set(folded)
                allowed: List[set] = []
                for qf in q_folded:
                    bucket = {qf}
                    if len(qf) >= 4:
                        for u in uniq:
                            if abs(len(u) - len(qf)) <= max_edit and self._lev(u, qf, max_edit) <= max_edit:
                                bucket.add(u)
                    allowed.append(bucket)
            else:
                allowed = [{qf} for qf in q_folded]

            n = len(tokens)
            if len(q_folded) == 1:
                want = allowed[0]
                for i in range(n):
                    if folded[i] not in want:
                        continue
                    total += 1
                    if len(hits) < max_hits:
                        s, e = tokens[i][0], tokens[i][1]
                        page = self._page_at_offset(marks, s)
                        hit = {
                            "work_id": work_key,
                            "file": name,
                            "line": text.count("\n", 0, s) + 1,
                            "char_offset": s,
                            "page": page,
                            "match": tokens[i][2],
                            "context": text[max(0, s - context_chars):e + context_chars],
                        }
                        hit.update(self._page_links_from_urls(urls, page, meta.get("title") or work_key))
                        hits.append(hit)
            else:
                k = len(q_folded)
                for i in range(n - k + 1):
                    if any(folded[i + j] not in allowed[j] for j in range(k)):
                        continue
                    if near is not None:
                        span = tokens[i + k - 1][1] - tokens[i][0]
                        if span > near:
                            continue
                    total += 1
                    if len(hits) < max_hits:
                        s, e = tokens[i][0], tokens[i + k - 1][1]
                        page = self._page_at_offset(marks, s)
                        hit = {
                            "work_id": work_key,
                            "file": name,
                            "line": text.count("\n", 0, s) + 1,
                            "char_offset": s,
                            "page": page,
                            "match": text[s:e],
                            "context": text[max(0, s - context_chars):e + context_chars],
                        }
                        hit.update(self._page_links_from_urls(urls, page, meta.get("title") or work_key))
                        hits.append(hit)
        return {
            "ok": True,
            "source": "litteraturbanken",
            "query": query,
            "fold_mode": fold,
            "fuzzy": bool(fuzzy),
            "max_edit": max_edit,
            "files_searched": len(names),
            "total_matches": total,
            "returned": len(hits),
            "truncated": total > len(hits),
            "hits": hits,
            "note": "char_offset and page refer to the cached text; pass the offset to read_cached() to quote exactly.",
        }

    async def get_page_image(
        self, work_id: str, page: Union[int, str], size: int = 4,
        return_base64: bool = True,
    ) -> Dict[str, Any]:
        """Download one facsimile page as a JPEG for visual verification.

        No PDF renderer is needed: the site's page image endpoint is fetched
        directly.  `page` may be:
          * an int: 1-based ordinal in the faksimil page list, or
          * a string: the exact printed page label (e.g. 'I', '22', 'iv').
        `size` is 1-5 (default 4; larger is clearer but more tokens/bytes).

        By default return_base64=True: in OpenWebUI the data_uri is extracted
        automatically and displayed as an image in the chat (the model sees
        only [image], not the base64 text).  The result also includes
        `image_markdown` for embedding the public image URL in a final answer,
        and `page_url`/`markdown_link` for opening the page on Litteraturbanken.
        When an image supports the answer, include image_markdown in the final
        reply next to the citation.  Set return_base64=False only when you
        explicitly do not want an image attached to the tool result.
        """
        work_id = (work_id or "").strip()
        if not work_id:
            return {"ok": False, "source": "litteraturbanken", "error": "work_id is required"}
        meta = self._read_meta(work_id)
        fak: Optional[Dict[str, Any]] = None
        summary: Dict[str, Any] = {}
        site_urls: Dict[str, str] = {}
        if meta.get("faksimil_pages"):
            summary = {"title": meta.get("title"), "author": meta.get("author")}
            site_urls = meta.get("site_urls") if isinstance(meta.get("site_urls"), dict) else {}
            fak = {
                "pages": meta.get("faksimil_pages") or [],
                "width": meta.get("faksimil_width") or {},
                "faksimil_sizes": meta.get("faksimil_sizes") or [],
            }
        else:
            r = await self._awork_info_raw(work_id)
            if not r.get("ok"):
                return {**r, "source": "litteraturbanken"}
            recs = [x for x in ((r.get("data") or {}).get("data") or []) if isinstance(x, dict)]
            summary = self._work_summary(recs[0]) if recs else {}
            site_urls = self._site_urls_from_records(recs)
            meta_updates: Dict[str, Any] = {
                "work_id": work_id,
                "title": summary.get("title"),
                "author": summary.get("author"),
                "site_urls": site_urls,
            }
            meta_updates.update(self._faksimil_from_recs(recs))
            self._update_meta(work_id, meta_updates)
            fak = next(
                (x for x in recs
                 if (x.get("mediatype") or x.get("doc_type")) == "faksimil" and x.get("pages")),
                None,
            )
        if not fak:
            return {"ok": False, "source": "litteraturbanken", "work_id": work_id,
                    "error": "no faksimil page images for this work"}
        pages = [x for x in (fak.get("pages") or []) if isinstance(x, dict)]
        if not pages:
            return {"ok": False, "source": "litteraturbanken",
                    "work_id": work_id, "error": "faksimil record has no pages"}

        pg: Optional[Dict[str, Any]] = None
        if isinstance(page, int) and not isinstance(page, bool):
            if 1 <= page <= len(pages):
                pg = pages[page - 1]
        else:
            want = str(page).strip()
            pg = next((x for x in pages if str(x.get("pagename")) == want), None)
        if not pg:
            return {
                "ok": False, "source": "litteraturbanken", "work_id": work_id,
                "error": f"page {page!r} not found in faksimil page list",
                "page_count": len(pages),
                "available_labels_preview": [x.get("pagename") for x in pages[:30]],
                "hint": "Use an int for the 1-based ordinal, or an exact pagename string such as 'I' or '22'.",
            }
        try:
            imagenumber = int(pg.get("imagenumber"))
        except Exception:
            return {"ok": False, "source": "litteraturbanken", "work_id": work_id,
                    "error": "page has no imagenumber", "page": pg}

        width = fak.get("width") or {}
        sizes = set()
        if isinstance(width, dict):
            for k, v in width.items():
                if str(k).startswith("size_") and v:
                    try:
                        sizes.add(int(str(k).split("_", 1)[1]))
                    except Exception:
                        pass
        if not sizes:
            for x in fak.get("faksimil_sizes") or []:
                try:
                    sizes.add(int(x) + 1)
                except Exception:
                    pass
        if not sizes:
            sizes = {1, 2, 3, 4, 5}
        try:
            size = int(size)
        except Exception:
            return {"ok": False, "error": "size must be an integer from 1 to 5",
                    "available_sizes": sorted(sizes)}
        if size not in sizes:
            return {"ok": False, "error": f"size {size} is not available",
                    "available_sizes": sorted(sizes)}

        wq = urllib.parse.quote(work_id, safe="")
        url = (self.valves.site_url.rstrip("/")
               + f"/txt/{wq}/{wq}_{size}/{wq}_{size}_{imagenumber:04d}.jpeg")
        safe_wid = self._safe_id(work_id)
        label = self._safe_id(str(pg.get("pagename") or imagenumber), fallback=str(imagenumber))
        out_path = os.path.join(self._root(), "pages", f"{safe_wid}-p{label}-s{size}.jpg")
        data = b""
        cache_hit = False
        ctype = "image/jpeg"
        if os.path.exists(out_path):
            try:
                with open(out_path, "rb") as fh:
                    cached = fh.read()
                if cached.startswith(b"\xff\xd8"):
                    data = cached
                    cache_hit = True
            except Exception:
                data = b""
        if not data:
            img = await self._afetch("GET", url, headers={"Accept": "image/jpeg,image/*,*/*"})
            data = img.get("data") or b""
            if img.get("status") != 200 or not data.startswith(b"\xff\xd8"):
                return {
                    "ok": False, "source": "litteraturbanken",
                    "work_id": work_id, "page": pg.get("pagename"),
                    "status": img.get("status"), "image_url": url,
                    "ctype": img.get("ctype"), "bytes": len(data),
                    "error": img.get("error") or "site did not return a JPEG image",
                }
            ctype = img.get("ctype") or "image/jpeg"
            try:
                with open(out_path, "wb") as fh:
                    fh.write(data)
                self._prune_image_cache()
            except Exception:
                pass
        title = summary.get("title") or work_id
        page_label = pg.get("pagename")
        links = self._page_links_from_urls(site_urls, page_label, title, prefer="faksimil")
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "work_id": work_id,
            "page_label": page_label,
            "page_index": pg.get("pageindex"),
            "image_number": imagenumber,
            "size": size,
            "declared_width": width.get(f"size_{size}") if isinstance(width, dict) else None,
            "bytes": len(data),
            "image_path": out_path,
            "image_url": url,
            "image_markdown": f"![{title} — page {page_label}]({url})",
            "content_type": ctype,
            "cache_hit": cache_hit,
            "note": "Image is already attached inline via data_uri; embed "
                    "image_markdown in your reply to show it. Do NOT pass image_url "
                    "to display_file. The image URL is public. Verify quotations "
                    "against this image before recording a citation.",
        }
        out.update(links)
        if return_base64:
            out["data_uri"] = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return out

    def _authors(self, force: bool = False) -> List[Dict[str, Any]]:
        if self._author_cache is not None and not force:
            return self._author_cache
        root = self._root()
        path = os.path.join(root, "authors.json")
        if os.path.exists(path) and not force:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, list) and data:
                    self._author_cache = data
                    return data
            except Exception:
                pass
        r = self._api_json("GET", "/get_authors", params={
            "include": "authorid,full_name,name_for_index,surname,other_name,birth,death,wikidata,gender,external_ref",
        })
        if not r.get("ok"):
            self._author_cache = []
            return []
        payload = r.get("data")
        authors = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(authors, list):
            authors = []
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(authors, fh, ensure_ascii=False)
        except Exception:
            pass
        self._author_cache = authors
        return authors

    async def _aauthors(self, force: bool = False) -> List[Dict[str, Any]]:
        if self._author_cache is not None and not force:
            return self._author_cache
        root = self._root()
        path = os.path.join(root, "authors.json")
        if os.path.exists(path) and not force:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, list) and data:
                    self._author_cache = data
                    return data
            except Exception:
                pass
        r = await self._aapi_json("GET", "/get_authors", params={
            "include": "authorid,full_name,name_for_index,surname,other_name,birth,death,wikidata,gender,external_ref",
        })
        if not r.get("ok"):
            self._author_cache = []
            return []
        payload = r.get("data")
        authors = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(authors, list):
            authors = []
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(authors, fh, ensure_ascii=False)
        except Exception:
            pass
        self._author_cache = authors
        return authors

    async def resolve_person(
        self, name: str, limit: int = 8, refresh: bool = False,
        external: bool = True,
    ) -> Dict[str, Any]:
        """Resolve a personal name across LB, Libris XL and Wikidata.

        The fast local pass matches LB authority records (exact, partial, then
        fuzzy edit distance <= 2) and returns birth/death dates, alternate
        names, Wikidata id and SBL/SKBL/SoL/BLF links.  With external=True
        (default) it also queries Libris XL and Wikidata concurrently and maps
        Wikidata identifiers to SBL (P3217), SKBL (P4963), Litteraturbanken
        (P5101), SELIBR/Libris (P906), Alvin (P6821), Riksarkivet NAD (P5324)
        and K-samsök (P1260), plus deterministic Runeberg/SBL link-outs.
        """
        name = (name or "").strip()
        if not name:
            return {"ok": False, "source": "litteraturbanken", "error": "name is required"}
        ext: Dict[str, Any] = {}
        if external and hasattr(self, "_authority_external_lookup"):
            try:
                ext = await self._authority_external_lookup(name, limit)
            except Exception as exc:
                ext = {"errors": [f"{type(exc).__name__}: {exc}"], "libris": [], "wikidata": []}
        authors = await self._aauthors(force=refresh)
        local_candidates: List[Dict[str, Any]] = []
        if authors:
            q = self._fold(name)
            scored: List[Tuple[int, str, Dict[str, Any]]] = []
            for a in authors:
                if not isinstance(a, dict):
                    continue
                names: List[str] = []
                for key in ("full_name", "name_for_index", "surname", "autocomplete"):
                    v = a.get(key)
                    if isinstance(v, str):
                        names.append(v)
                for key in ("other_name", "pseudonym"):
                    extra = a.get(key)
                    if isinstance(extra, list):
                        for v in extra:
                            if isinstance(v, str):
                                names.append(v)
                            elif isinstance(v, dict):
                                for k2 in ("full_name", "name_for_index"):
                                    if isinstance(v.get(k2), str):
                                        names.append(v[k2])
                best = 99
                for n in names:
                    fn = self._fold(n)
                    if not fn:
                        continue
                    if fn == q:
                        best = 0
                        break
                    if q in fn or fn in q:
                        best = min(best, 1)
                    elif len(q) >= 5 and self._lev(fn, q, 2) <= 2:
                        best = min(best, 2)
                if best < 99:
                    scored.append((best, str(a.get("full_name") or ""), a))
            scored.sort(key=lambda t: (t[0], t[1]))
            for score, _, a in scored[:max(1, min(50, int(limit)))]:
                wd = a.get("wikidata") or {}
                if not isinstance(wd, dict):
                    wd = {}
                local_candidates.append({
                    "match_quality": {0: "exact", 1: "partial", 2: "fuzzy"}.get(score, "?"),
                    "authorid": a.get("authorid"),
                    "full_name": a.get("full_name"),
                    "surname": a.get("surname"),
                    "other_name": a.get("other_name"),
                    "birth": (a.get("birth") or {}).get("plain") if isinstance(a.get("birth"), dict) else None,
                    "death": (a.get("death") or {}).get("plain") if isinstance(a.get("death"), dict) else None,
                    "gender": a.get("gender"),
                    "sbl": wd.get("sbl_link"),
                    "skbl": wd.get("skbl_link"),
                    "sol": wd.get("sol_link"),
                    "blf": wd.get("blf_link"),
                    "wikidata_id": wd.get("wikidata_id"),
                    "wikipedia": wd.get("wikipedia"),
                    "external_ref": a.get("external_ref"),
                })
        libris = ext.get("libris") if isinstance(ext.get("libris"), list) else []
        wikidata = ext.get("wikidata") if isinstance(ext.get("wikidata"), list) else []
        runeberg_url = ext.get("runeberg_search_url") or (
            "https://runeberg.org/search/?q=" + urllib.parse.quote(name)
            if external else None
        )
        if not local_candidates and not libris and not wikidata:
            if not authors and not external:
                return {"ok": False, "source": "litteraturbanken",
                        "error": "could not fetch author authority list"}
            if not authors:
                return {"ok": False, "source": "litteraturbanken",
                        "error": "could not fetch author authority list",
                        "external_errors": ext.get("errors") or None}
            return {
                "ok": True, "source": "litteraturbanken", "query": name,
                "n_candidates": 0, "authority_size": len(authors),
                "candidates": [], "libris": libris, "wikidata": wikidata,
                "runeberg_search_url": runeberg_url,
            }
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "query": name,
            "n_candidates": len(local_candidates),
            "authority_size": len(authors),
            "candidates": local_candidates,
        }
        if external:
            out["libris"] = libris
            out["wikidata"] = wikidata
            out["external_counts"] = {"libris": len(libris), "wikidata": len(wikidata)}
            if runeberg_url:
                out["runeberg_search_url"] = runeberg_url
            sbl_urls: List[str] = []
            if ext.get("sbl_url"):
                sbl_urls.append(str(ext["sbl_url"]))
            for c in local_candidates:
                if c.get("sbl"):
                    sbl_urls.append(str(c["sbl"]))
            for c in wikidata:
                if c.get("sbl_url"):
                    sbl_urls.append(str(c["sbl_url"]))
            if sbl_urls:
                out["sbl_url"] = sbl_urls[0]
            if ext.get("errors"):
                out["external_errors"] = ext["errors"]
        return {k: v for k, v in out.items() if v is not None}

    async def get_author(self, author_id: str) -> Dict[str, Any]:
        """Full authority record for one authorid, including biography text."""
        author_id = (author_id or "").strip()
        if not author_id:
            return {"ok": False, "source": "litteraturbanken", "error": "author_id is required"}
        r = await self._aapi_json("GET", f"/get_author/{urllib.parse.quote(author_id, safe='')}")
        if not r.get("ok"):
            return {**r, "source": "litteraturbanken"}
        payload = r.get("data") or {}
        rec = payload.get("data", payload) if isinstance(payload, dict) else {}
        if not isinstance(rec, dict) or not rec:
            return {"ok": False, "source": "litteraturbanken",
                    "author_id": author_id, "error": "author not found"}
        wd = rec.get("wikidata") or {}
        if not isinstance(wd, dict):
            wd = {}
        bio = self._strip_html(rec.get("intro") or rec.get("intro_text") or "")
        out: Dict[str, Any] = {
            "ok": True,
            "source": "litteraturbanken",
            "authorid": rec.get("authorid") or author_id,
            "full_name": rec.get("full_name"),
            "name_for_index": rec.get("name_for_index"),
            "surname": rec.get("surname"),
            "other_name": rec.get("other_name"),
            "birth": (rec.get("birth") or {}).get("plain") if isinstance(rec.get("birth"), dict) else None,
            "death": (rec.get("death") or {}).get("plain") if isinstance(rec.get("death"), dict) else None,
            "gender": rec.get("gender"),
            "wikidata_id": wd.get("wikidata_id"),
            "sbl": wd.get("sbl_link"),
            "skbl": wd.get("skbl_link"),
            "sol": wd.get("sol_link"),
            "blf": wd.get("blf_link"),
            "wikipedia": wd.get("wikipedia"),
            "external_ref": rec.get("external_ref"),
            "biography_text": bio[:6000],
            "biography_chars": len(bio),
        }
        if len(bio) > 6000:
            out["biography_truncated"] = True
        return {k: v for k, v in out.items() if v is not None}
