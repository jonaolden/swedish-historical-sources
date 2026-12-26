"""Swedish historical source retrieval toolkit for OpenWebUI.

One tool with clearly namespaced methods for three sources:

  * Litteraturbanken (existing methods): search(), query_string(),
    get_work_info(), fetch_work(), read_cached(), local_search(),
    get_page_image(), resolve_person(), get_author()
  * KB Digitalt / data.kb.se: kb_search(), kb_search_content(),
    kb_get_page_image() for digitized literature, newspapers, manuscripts,
    maps, portraits and other collections
  * Riksarkivet: ra_search(), ra_get_page_image() for archive metadata,
    AI-transcribed handwritten documents and IIIF page images

KB and Riksarkivet results include source='kb' or source='riksarkivet',
clickable page_url/markdown_link fields, and the citation ledger records a
source tag so references from different APIs are not confused.  The three
search methods (search, kb_search, ra_search) accept optional
exclude_cited=True to omit page-level results already recorded in the whole
citation ledger (all chats), so later searches surface new pages.

Litteraturbanken API and download details that matter in practice:
  * GET /api/opds/download/<lbworkid>.epub on litteraturbanken.se returns a
    clean EPUB when the work has one.  It is preferred: complete, spine-ordered
    and its page anchors become [[page N]] markers.
  * POST /api/download works with form encoding: files=<spec>.  JSON bodies
    currently fail server-side (HTTP 500).  The text export response can be a
    few bytes shorter than declared (IncompleteRead); the received bytes are
    kept, and the result notes the truncation.
  * Facsimile page images can be fetched directly from the site; no PDF
    renderer is needed:
      /txt/<lbworkid>/<lbworkid>_<size>/<lbworkid>_<size>_<imagenumber:04d>.jpeg

Pure Python standard library.  Downloads are small enough for the 8 GB host;
no model, PDF library or third-party package is required.
"""

from __future__ import annotations

import base64
import bisect
import hashlib
import http.client
import io
import json
import os
import posixpath
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    from pydantic import BaseModel

    class Valves(BaseModel):
        base_url: str = "https://red.litteraturbanken.se/api"
        site_url: str = "https://litteraturbanken.se"
        cache_dir: str = "/app/backend/data/lb_cache" if os.path.isdir("/app/backend/data") else os.path.abspath("lb_cache")
        timeout_s: int = 120
        user_agent: str = "lb-research-tool/2.0"
except Exception:  # pydantic not available
    class Valves:  # type: ignore
        base_url = "https://red.litteraturbanken.se/api"
        site_url = "https://litteraturbanken.se"
        cache_dir = "/app/backend/data/lb_cache" if os.path.isdir("/app/backend/data") else os.path.abspath("lb_cache")
        timeout_s = 120
        user_agent = "lb-research-tool/2.0"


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
KB_SEARCH_URL = "https://data.kb.se/search"
KB_OBJECT_URL = "https://data.kb.se"
KB_SITE_URL = "https://digitalt.kb.se"
KB_TIDNINGAR_URL = "https://tidningar.kb.se"
RA_RECORDS_URL = "https://data.riksarkivet.se/api/records"
RA_BILDRISNING_URL = "https://sok.riksarkivet.se/bildvisning"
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


class Tools:
    def __init__(self) -> None:
        self.valves = Valves()
        self._author_cache: Optional[List[Dict[str, Any]]] = None

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------

    def _root(self) -> str:
        d = os.path.abspath(self.valves.cache_dir)
        for sub in ("raw", "text", "pages", "meta"):
            os.makedirs(os.path.join(d, sub), exist_ok=True)
        return d

    @staticmethod
    def _qval(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v)

    def _api_url(self, path: str, params: Optional[Dict[str, Any]] = None) -> str:
        url = self.valves.base_url.rstrip("/") + "/" + path.lstrip("/")
        if params:
            clean = {k: self._qval(v) for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        return url

    def _fetch(
        self, method: str, url: str, body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """HTTP request that keeps partial bodies on IncompleteRead."""
        h = {"User-Agent": self.valves.user_agent, "Accept": "*/*"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        out: Dict[str, Any] = {
            "status": 0, "data": b"", "ctype": "", "error": None,
            "truncated": False, "expected": None, "headers": {},
        }
        try:
            resp = urllib.request.urlopen(req, timeout=self.valves.timeout_s)
        except urllib.error.HTTPError as exc:
            out["status"] = exc.code
            try:
                out["data"] = exc.read()
            except Exception:
                pass
            try:
                out["ctype"] = exc.headers.get("Content-Type", "") if exc.headers else ""
            except Exception:
                pass
            return out
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
            return out
        try:
            out["status"] = getattr(resp, "status", 0)
            out["ctype"] = resp.headers.get("Content-Type", "")
            try:
                out["headers"] = dict(resp.headers)
            except Exception:
                pass
            try:
                out["data"] = resp.read()
            except http.client.IncompleteRead as exc:
                out["data"] = exc.partial
                out["truncated"] = True
                out["expected"] = exc.expected
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                resp.close()
            except Exception:
                pass
        return out

    def _api_json(
        self, method: str, path: str, params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = self._api_url(path, params)
        data = None
        headers: Dict[str, str] = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        r = self._fetch(method, url, body=data, headers=headers)
        if r["status"] == 0:
            return {"ok": False, "error": r["error"],
                    "hint": "No outbound network to the Litteraturbanken API, or timeout."}
        if not 200 <= r["status"] < 300:
            detail = r["data"][:600].decode("utf-8", "replace")
            return {"ok": False, "status": r["status"], "url": url, "error": detail}
        try:
            payload = json.loads(r["data"].decode("utf-8", "replace"))
        except Exception as exc:
            return {"ok": False, "status": r["status"],
                    "error": f"non-JSON response: {exc}",
                    "preview": r["data"][:200].decode("utf-8", "replace")}
        return {"ok": True, "status": r["status"], "data": payload}

    def _subroot(self, source: str, *subs: str) -> str:
        d = os.path.join(self._root(), source)
        for sub in subs:
            os.makedirs(os.path.join(d, sub), exist_ok=True)
        return d

    def _http_json(
        self, url: str, params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """GET JSON from a non-LB source; KB requires Accept: application/json."""
        if params:
            pairs: List[Tuple[str, str]] = []
            for k, v in params.items():
                if v is None:
                    continue
                vals = v if isinstance(v, (list, tuple)) else [v]
                for item in vals:
                    if item is not None:
                        pairs.append((k, self._qval(item)))
            if pairs:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(pairs)
        r = self._fetch("GET", url, headers={"Accept": "application/json"})
        if r["status"] == 0:
            return {"ok": False, "url": url,
                    "error": r["error"] or "network error or timeout"}
        if not 200 <= r["status"] < 300:
            return {"ok": False, "status": r["status"], "url": url,
                    "error": r["data"][:600].decode("utf-8", "replace")}
        try:
            payload = json.loads((r["data"] or b"").decode("utf-8", "replace"))
        except Exception as exc:
            return {"ok": False, "status": r["status"], "url": url,
                    "error": f"non-JSON response: {exc}",
                    "preview": (r["data"] or b"")[:200].decode("utf-8", "replace")}
        return {"ok": True, "status": r["status"], "url": url, "data": payload}

    @staticmethod
    def _marked_text(value: Any) -> str:
        """Convert API <em> highlight tags to Markdown **bold**."""
        if not isinstance(value, str):
            return ""
        s = re.sub(r"(?i)<em[^>]*>", "**", value)
        s = re.sub(r"(?i)</em>", "**", s)
        s = re.sub(r"(?s)<[^>]+>", " ", s)
        s = re.sub(r"\s+", " ", unescape(s)).strip()
        return s

    @staticmethod
    def _make_link(
        url: Optional[str], label: Optional[str] = None, page: Any = None,
    ) -> Dict[str, str]:
        if not url:
            return {}
        lab = label or "source"
        if page is not None and str(page).strip():
            lab = f"{lab}, p. {page}"
        return {"page_url": url, "markdown_link": f"[{lab}]({url})"}

    @staticmethod
    def _strip_html(value: Any) -> str:
        if not isinstance(value, str):
            return ""
        s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", value)
        s = re.sub(r"(?is)<br\s*/?>", "\n", s)
        s = re.sub(r"(?is)</p>", "\n\n", s)
        s = re.sub(r"(?s)<[^>]+>", " ", s)
        s = unescape(s)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        return re.sub(r"\s+([,.;:!?])", r"\1", text)

    @staticmethod
    def _clean_text(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return re.sub(r"\s+", " ", value).strip()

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

    # ------------------------------------------------------------------
    # summaries
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # clickable source links / cached metadata
    # ------------------------------------------------------------------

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
            path = os.path.join(self._root(), "meta", f"{work_id}.json")
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _update_meta(self, work_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        meta = self._read_meta(work_id)
        meta.update({k: v for k, v in (updates or {}).items() if v is not None})
        try:
            path = os.path.join(self._root(), "meta", f"{work_id}.json")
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

    # ------------------------------------------------------------------
    # connectivity
    # ------------------------------------------------------------------

    async def probe(self) -> Dict[str, Any]:
        """Check API/site connectivity and the persistent cache directory.

        Run this first if a request fails unexpectedly.  It distinguishes
        missing outbound network from bad work IDs or missing formats.
        """
        api = self._api_json("GET", "/deployment_info")
        opds_url = self.valves.site_url.rstrip("/") + "/api/opds/"
        opds = self._fetch("GET", opds_url, headers={"Accept": "application/atom+xml,*/*"})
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

    # ------------------------------------------------------------------
    # search
    # ------------------------------------------------------------------

    async def search(
        self, q: str, limit: int = 10, offset: int = 0,
        authors: Optional[str] = None, about_authors: Optional[str] = None,
        work_ids: Optional[str] = None, prefix: bool = False,
        suffix: bool = False, word_form_only: bool = False,
        modernized: Optional[bool] = None, proofread: Optional[bool] = None,
        include_modernized: bool = True, fragments: int = 3,
        exclude_cited: bool = False,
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

        cited = self._cited_index() if exclude_cited else None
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
            r = self._api_json(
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
        r = self._api_json(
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
        r = self._api_json(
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
            "year_from": int(year_from),
            "year_to": int(year_to),
            "date_field": date_field,
            "total_works": payload.get("hits"),
            "returned": len(results),
            "offset": offset,
            "results": results,
        }

    # ------------------------------------------------------------------
    # metadata / catalogue
    # ------------------------------------------------------------------

    def _work_info_raw(self, work_id: str) -> Dict[str, Any]:
        return self._api_json("GET", "/get_work_info", params={
            "lbworkid": work_id,
            "exclude": "content_vector,text,sourcedesc,errata,parts",
        })

    async def get_work_info(self, work_id: str) -> Dict[str, Any]:
        """Bibliographic metadata, available formats and page information.

        Returns every mediatype record for the work (usually etext, faksimil
        and/or pdf), including whether an EPUB exists, export formats, page
        count and faksimil image sizes.  Use fetch_work() for text and
        get_page_image() for a facsimile page.
        """
        work_id = (work_id or "").strip()
        if not work_id:
            return {"ok": False, "error": "work_id is required"}
        r = self._work_info_raw(work_id)
        if not r.get("ok"):
            return r
        payload = r.get("data") or {}
        recs = [x for x in (payload.get("data") or []) if isinstance(x, dict)]
        if not recs:
            return {"ok": False, "work_id": work_id, "error": "work not found"}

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
            "work_id": work_id,
            **summary,
            "available_mediatypes": [r.get("mediatype") for r in records if r.get("mediatype")],
            "has_epub": any(r.get("has_epub") for r in records),
            "site_urls": site_urls,
            "records": records,
        }
        self._update_meta(work_id, {
            "work_id": work_id,
            "title": summary.get("title"),
            "author": summary.get("author"),
            "site_urls": site_urls,
        })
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
        r = self._api_json("GET", path, params=params)
        if not r.get("ok"):
            return r
        payload = r.get("data") or {}
        results = [self._work_summary(x) for x in (payload.get("data") or []) if isinstance(x, dict)]
        return {
            "ok": True,
            "doc_types": doc_types,
            "author_id": author_id,
            "about_author": bool(author_id and about_author),
            "total_works": payload.get("hits"),
            "distinct_hits": payload.get("distinct_hits"),
            "returned": len(results),
            "next": payload.get("next"),
            "results": results,
        }

    # ------------------------------------------------------------------
    # whole-work retrieval / local cache
    # ------------------------------------------------------------------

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
        path = os.path.join(root, "text", f"{work_id}-etext.txt")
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
            "source": source,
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
            with open(os.path.join(root, "meta", f"{work_id}.json"), "w", encoding="utf-8") as fh:
                json.dump(record, fh, ensure_ascii=False, indent=2)
        except Exception:
            pass
        out: Dict[str, Any] = {
            "ok": True,
            "work_id": work_id,
            "source": source,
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
        path = os.path.join(root, "text", f"{work_id}-etext.txt")
        if not os.path.exists(path):
            return {"ok": False, "work_id": work_id, "error": "not cached",
                    "hint": "call fetch_work(work_id) first"}
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        meta: Dict[str, Any] = {}
        try:
            with open(os.path.join(root, "meta", f"{work_id}.json"), "r", encoding="utf-8") as fh:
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
            "source": meta.get("source"),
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
            return {"ok": False, "error": "work_id is required"}
        if prefer not in ("epub", "txt"):
            return {"ok": False, "error": "prefer must be 'epub' or 'txt'"}
        root = self._root()
        text_path = os.path.join(root, "text", f"{work_id}-etext.txt")
        if os.path.exists(text_path) and not refresh:
            return self._cached_work(work_id)

        attempts: List[Dict[str, Any]] = []
        modes = ["epub", "txt"] if prefer == "epub" else ["txt", "epub"]
        for mode in modes:
            if mode == "epub":
                url = (self.valves.site_url.rstrip("/")
                       + f"/api/opds/download/{urllib.parse.quote(work_id, safe='')}.epub")
                r = self._fetch("GET", url, headers={"Accept": "application/epub+zip,application/zip,*/*"})
                ctype = r.get("ctype") or ""
                if r.get("status") == 200 and (r.get("data") or b"")[:2] == b"PK":
                    try:
                        text, meta = self._epub_to_text(r["data"])
                    except Exception as exc:
                        attempts.append({"mode": "epub", "status": r.get("status"),
                                         "error": f"invalid epub: {type(exc).__name__}: {exc}"})
                        continue
                    if text:
                        raw_path = os.path.join(root, "raw", f"{work_id}.epub")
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
                    r = self._form_download(spec)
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
                    raw_path = os.path.join(root, "raw", f"{work_id}.txt")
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
            "ok": False, "work_id": work_id, "error": "no route produced text",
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
            work_id = name.split("-")[0]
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
        path = os.path.join(root, "text", f"{work_id}-etext.txt")
        if not os.path.exists(path):
            return {"ok": False, "work_id": work_id,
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

    # ------------------------------------------------------------------
    # offline search
    # ------------------------------------------------------------------

    @staticmethod
    def _fold(s: str, mode: str = "diacritics") -> str:
        """Normalise for matching (none / diacritics / aggressive)."""
        t = s.replace("\u017f", "s").replace("\u00df", "ss")
        t = t.replace("\u00e6", "ae").replace("\u00c6", "ae")
        t = t.replace("\u0153", "oe").replace("\u0152", "oe")
        t = t.replace("\u00f8", "o").replace("\u00d8", "o")
        if mode == "none":
            return t.casefold()
        if mode == "diacritics":
            t = (t.replace("\u00e5", "\u0001a").replace("\u00c5", "\u0001a")
                  .replace("\u00e4", "\u0001e").replace("\u00c4", "\u0001e")
                  .replace("\u00f6", "\u0001o").replace("\u00d6", "\u0001o"))
        t = unicodedata.normalize("NFKD", t)
        t = "".join(ch for ch in t if not unicodedata.combining(ch))
        if mode == "diacritics":
            t = (t.replace("\u0001a", "\u00e5").replace("\u0001e", "\u00e4")
                  .replace("\u0001o", "\u00f6"))
        return t.casefold()

    @staticmethod
    def _lev(a: str, b: str, maxd: int) -> int:
        if a == b:
            return 0
        if abs(len(a) - len(b)) > maxd:
            return maxd + 1
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            best = i
            for j, cb in enumerate(b, 1):
                cost = 0 if ca == cb else 1
                v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
                cur.append(v)
                if v < best:
                    best = v
            if best > maxd:
                return maxd + 1
            prev = cur
        return prev[-1]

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
            names = [n for n in names if n.startswith(work_id + "-")]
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
            work_key = name.split("-")[0]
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

    # ------------------------------------------------------------------
    # facsimile page images
    # ------------------------------------------------------------------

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
            return {"ok": False, "error": "work_id is required"}
        r = self._work_info_raw(work_id)
        if not r.get("ok"):
            return r
        recs = [x for x in ((r.get("data") or {}).get("data") or []) if isinstance(x, dict)]
        summary = self._work_summary(recs[0]) if recs else {}
        site_urls = self._site_urls_from_records(recs)
        self._update_meta(work_id, {
            "work_id": work_id,
            "title": summary.get("title"),
            "author": summary.get("author"),
            "site_urls": site_urls,
        })
        fak = next((x for x in recs if x.get("mediatype") == "faksimil" and x.get("pages")), None)
        if not fak:
            return {"ok": False, "work_id": work_id,
                    "error": "no faksimil page images for this work",
                    "available_mediatypes": [x.get("mediatype") for x in recs]}
        pages = [x for x in (fak.get("pages") or []) if isinstance(x, dict)]
        if not pages:
            return {"ok": False, "work_id": work_id, "error": "faksimil record has no pages"}

        pg: Optional[Dict[str, Any]] = None
        if isinstance(page, int):
            if 1 <= page <= len(pages):
                pg = pages[page - 1]
        else:
            want = str(page).strip()
            pg = next((x for x in pages if str(x.get("pagename")) == want), None)
        if not pg:
            return {
                "ok": False, "work_id": work_id,
                "error": f"page {page!r} not found in faksimil page list",
                "page_count": len(pages),
                "available_labels_preview": [x.get("pagename") for x in pages[:30]],
                "hint": "Use an int for the 1-based ordinal, or an exact pagename string such as 'I' or '22'.",
            }
        try:
            imagenumber = int(pg.get("imagenumber"))
        except Exception:
            return {"ok": False, "work_id": work_id,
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
        img = self._fetch("GET", url, headers={"Accept": "image/jpeg,image/*,*/*"})
        data = img.get("data") or b""
        if img.get("status") != 200 or not data.startswith(b"\xff\xd8"):
            return {
                "ok": False, "work_id": work_id, "page": pg.get("pagename"),
                "status": img.get("status"), "image_url": url,
                "ctype": img.get("ctype"), "bytes": len(data),
                "error": img.get("error") or "site did not return a JPEG image",
            }
        label = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(pg.get("pagename") or imagenumber))
        out_path = os.path.join(self._root(), "pages", f"{work_id}-p{label}-s{size}.jpg")
        with open(out_path, "wb") as fh:
            fh.write(data)
        title = summary.get("title") or work_id
        page_label = pg.get("pagename")
        links = self._page_links_from_urls(site_urls, page_label, title, prefer="faksimil")
        out: Dict[str, Any] = {
            "ok": True,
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
            "content_type": img.get("ctype"),
            "note": "The image URL is public; include image_markdown in a reply to show it. "
                    "Verify quotations against this image before recording a citation.",
        }
        out.update(links)
        if return_base64:
            out["data_uri"] = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return out

    # ------------------------------------------------------------------
    # author authority
    # ------------------------------------------------------------------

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

    async def resolve_person(
        self, name: str, limit: int = 8, refresh: bool = False,
    ) -> Dict[str, Any]:
        """Resolve a personal name against LB's author authority records.

        Returns candidates with birth/death dates, alternate names, Wikidata id
        and SBL/SKBL/SoL/BLF links.  Match order is exact, partial, then fuzzy
        (edit distance <= 2), so abbreviated or misspelled names usually resolve.
        """
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "name is required"}
        authors = self._authors(force=refresh)
        if not authors:
            return {"ok": False, "error": "could not fetch author authority list"}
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
        out = []
        for score, _, a in scored[:max(1, min(50, int(limit)))]:
            wd = a.get("wikidata") or {}
            if not isinstance(wd, dict):
                wd = {}
            out.append({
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
        return {
            "ok": True,
            "query": name,
            "n_candidates": len(out),
            "authority_size": len(authors),
            "candidates": out,
        }

    async def get_author(self, author_id: str) -> Dict[str, Any]:
        """Full authority record for one authorid, including biography text."""
        author_id = (author_id or "").strip()
        if not author_id:
            return {"ok": False, "error": "author_id is required"}
        r = self._api_json("GET", f"/get_author/{urllib.parse.quote(author_id, safe='')}")
        if not r.get("ok"):
            return r
        payload = r.get("data") or {}
        rec = payload.get("data", payload) if isinstance(payload, dict) else {}
        if not isinstance(rec, dict) or not rec:
            return {"ok": False, "author_id": author_id, "error": "author not found"}
        wd = rec.get("wikidata") or {}
        if not isinstance(wd, dict):
            wd = {}
        bio = self._strip_html(rec.get("intro") or rec.get("intro_text") or "")
        out: Dict[str, Any] = {
            "ok": True,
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

    # ------------------------------------------------------------------
    # KB Digitalt / data.kb.se
    # ------------------------------------------------------------------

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
            "q": q,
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
        cited = self._cited_index() if exclude_cited else None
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
            r = self._http_json(KB_SEARCH_URL, params)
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
                "younger than 100 years are restricted to KB/library terminals."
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
        r = self._http_json(url, {"q": q})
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
    ) -> Dict[str, Any]:
        """Download one page image from KB Digitalt as JPEG (source='kb').

        `package_id` is the KB package id from kb_search results (e.g.
        'dark-6950142'); `page` is the 1-based page ordinal in the package
        (use the `page` field from a hit, not a printed page label).  `part` is
        normally 1 and is used in the viewer link.  `width` is 200-2000 px.
        `image_service_id` can override package lookup if already known.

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
            meta_url = (KB_OBJECT_URL.rstrip("/") + "/"
                        + urllib.parse.quote(package_id, safe="") + ".jsonld")
            mr = self._http_json(meta_url)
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
            title = self._clean_text(meta.get("name") or meta.get("title") or "") or package_id
            for f in meta.get("includes") or []:
                if isinstance(f, dict):
                    fn = str(f.get("fileName") or "").strip().lstrip("/")
                    if fn and fn.lower().endswith((".jp2", ".jpg", ".jpeg", ".tif", ".tiff")):
                        files.append(fn)
            files.sort()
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
        image_url = f"{service}/full/{width},/0/default.jpg"
        page_dir = self._subroot("kb", "pages")
        base_name = package_id or "kb"
        out_path = os.path.join(page_dir, f"{base_name}-p{page_no:04d}-w{width}.jpg")
        data = b""
        cache_hit = False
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
            img = self._fetch("GET", image_url,
                              headers={"Accept": "image/jpeg,image/*,*/*"})
            data = img.get("data") or b""
            if img.get("status") != 200 or not data.startswith(b"\xff\xd8"):
                return {"ok": False, "source": "kb", "package_id": package_id,
                        "page": page_no, "status": img.get("status"),
                        "image_url": image_url, "bytes": len(data),
                        "ctype": img.get("ctype"),
                        "error": img.get("error") or "KB did not return a JPEG image"}
            try:
                with open(out_path, "wb") as fh:
                    fh.write(data)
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
            "content_type": "image/jpeg",
            "cache_hit": cache_hit,
            "note": ("Include image_markdown in the final reply to show the page; "
                     "verify OCR quotations against this image before recording a citation."),
        }
        out.update(links)
        out = {k: v for k, v in out.items() if v is not None}
        if return_base64:
            out["data_uri"] = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return out

    # ------------------------------------------------------------------
    # Riksarkivet
    # ------------------------------------------------------------------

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

    def _ra_manifest_index(self, manifest_url: str) -> Dict[str, Any]:
        manifest_url = (manifest_url or "").strip()
        if not manifest_url:
            return {"ok": False, "error": "manifest_url is required"}
        cache_dir = self._subroot("ra", "manifests")
        digest = hashlib.sha1(manifest_url.encode("utf-8")).hexdigest()
        cache_path = os.path.join(cache_dir, digest + ".json")
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, dict) and cached.get("canvases"):
                    return {"ok": True, "data": cached, "cached": True}
            except Exception:
                pass
        r = self._http_json(manifest_url)
        if not r.get("ok"):
            return r
        man = r.get("data") if isinstance(r.get("data"), dict) else {}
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
                "width": c.get("width"),
                "height": c.get("height"),
                "image_service_id": img_service,
                "image_url": image_url,
                "alto_url": alto_url,
                "canvas_id": cid,
            })
        data = {
            "manifest_url": manifest_url,
            "manifest_title": manifest_title,
            "canvases": canvases,
        }
        try:
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
        except Exception:
            pass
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
        base_params: Dict[str, Any] = {"sort": sort_key}
        if q:
            base_params["text"] = q
        if transcribed_text:
            base_params["transcribed_text"] = transcribed_text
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
        cited = self._cited_index() if exclude_cited else None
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
            r = self._http_json(RA_RECORDS_URL, params)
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
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = len(excluded_keys)
            if excluded_records:
                out["excluded_cited_records"] = excluded_records
        if warning:
            out["warning"] = warning
        out["query"] = {k: v for k, v in out["query"].items() if v is not None}
        return out

    async def ra_get_page_image(
        self, manifest_url: str, page: Union[int, str],
        width: int = 1200, return_base64: bool = True,
    ) -> Dict[str, Any]:
        """Download a Riksarkivet page image via its IIIF manifest (source='riksarkivet').

        `manifest_url` is the iiif_manifest returned by ra_search (e.g.
        'https://lbiiif.riksarkivet.se/arkis!A0068663/manifest').  `page` is
        either a 1-based canvas number or the page id from a snippet (e.g.
        '_00018' or 'A0068663_00018').  `width` is 200-2000 px.

        The small manifest index is cached in the KB/RA cache.  By default
        return_base64=True returns a data_uri for display as an image in chat;
        image_url, image_markdown, viewer page_url/markdown_link, source
        reference and ALTO URL are included.  Always verify the AI
        transcription against this page image before recording a citation.
        """
        try:
            width = max(200, min(2000, int(width)))
        except Exception:
            return {"ok": False, "source": "riksarkivet",
                    "error": "width must be an integer"}
        idx = self._ra_manifest_index(manifest_url)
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
        image_url = None
        svc = canvas.get("image_service_id")
        if svc:
            image_url = str(svc).rstrip("/") + f"/full/{width},/0/default.jpg"
        elif canvas.get("image_url"):
            image_url = re.sub(r"/full/[^/]+/", f"/full/{width},/",
                               str(canvas["image_url"]), count=1)
        if not image_url:
            return {"ok": False, "source": "riksarkivet",
                    "manifest_url": manifest_url, "page_id": canvas.get("page_id"),
                    "error": "manifest canvas has no image service"}
        mhash = hashlib.sha1(manifest_url.encode("utf-8")).hexdigest()[:16]
        safe_pid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(canvas.get("page_id") or "page"))
        page_dir = self._subroot("ra", "pages")
        out_path = os.path.join(page_dir, f"{mhash}-{safe_pid}-w{width}.jpg")
        data = b""
        cache_hit = False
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
            img = self._fetch("GET", image_url,
                              headers={"Accept": "image/jpeg,image/*,*/*"})
            data = img.get("data") or b""
            if img.get("status") != 200 or not data.startswith(b"\xff\xd8"):
                return {"ok": False, "source": "riksarkivet",
                        "manifest_url": manifest_url,
                        "page_id": canvas.get("page_id"),
                        "status": img.get("status"), "image_url": image_url,
                        "bytes": len(data), "ctype": img.get("ctype"),
                        "error": img.get("error") or "Riksarkivet did not return a JPEG image"}
            try:
                with open(out_path, "wb") as fh:
                    fh.write(data)
            except Exception:
                pass
        manifest_title = data_idx.get("manifest_title") or "Riksarkivet"
        page_label = canvas.get("label") or str(canvas.get("page_id") or "")
        viewer_url = (canvas.get("viewer_url")
                      or self._ra_viewer_url(manifest_url, canvas.get("page_id")))
        link_label = manifest_title if not page_label else f"{manifest_title} — {page_label}"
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
            "content_type": "image/jpeg",
            "cache_hit": cache_hit,
            "note": ("AI-transcribed text can contain errors; check this page image "
                     "before quoting or recording a citation."),
        }
        if viewer_url:
            out["page_url"] = viewer_url
            out["markdown_link"] = f"[{link_label}]({viewer_url})"
        if canvas.get("source_reference"):
            out["source_reference"] = canvas["source_reference"]
        if canvas.get("alto_url"):
            out["alto_url"] = canvas["alto_url"]
        out = {k: v for k, v in out.items() if v is not None}
        if return_base64:
            out["data_uri"] = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return out

    # ------------------------------------------------------------------
    # citation-aware search filtering (whole citation ledger, page-level)
    # ------------------------------------------------------------------

    @staticmethod
    def _first_page_token(value: Any) -> Optional[str]:
        if value is None:
            return None
        s = str(value).strip()
        if not s:
            return None
        tok = s.split()[0].strip()
        return tok or None

    @staticmethod
    def _norm_match_url(value: Any) -> Optional[str]:
        if not isinstance(value, str):
            return None
        raw = value.strip()
        if not raw:
            return None
        parts = urllib.parse.urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw.rstrip("/") or raw
        path = parts.path or "/"
        if len(path) > 1:
            path = path.rstrip("/")
        query = ""
        if parts.query:
            query = urllib.parse.urlencode(
                sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
            )
        return urllib.parse.urlunsplit(
            (parts.scheme.lower(), parts.netloc.lower(), path, query, "")
        )

    def _lb_page_key(
        self, work_id: Any, page_url: Any = None, page: Any = None,
    ) -> Optional[str]:
        wid = str(work_id or "").strip()
        if not wid:
            return None
        token = None
        if isinstance(page_url, str) and page_url.strip():
            path = urllib.parse.urlparse(page_url).path
            m = re.search(r"/sida/([^/]+)(?:/|$)", path)
            if m:
                token = urllib.parse.unquote(m.group(1)).strip()
        if not token:
            token = self._first_page_token(page)
        if not token:
            return None
        return f"{wid}|{token}"

    def _kb_page_key(
        self, package_id: Any, page_url: Any = None, page: Any = None,
        part: Any = None,
    ) -> Optional[str]:
        pkg = str(package_id or "").strip()
        pr: Optional[int] = None
        pg: Optional[int] = None
        if isinstance(page_url, str) and page_url.strip():
            path = urllib.parse.urlparse(page_url).path
            m = re.search(r"/(dark-[A-Za-z0-9]+)/part/(\d+)/page/(\d+)", path)
            if m:
                pkg = m.group(1)
                pr = int(m.group(2))
                pg = int(m.group(3))
        if pkg:
            m = re.search(r"(dark-[A-Za-z0-9]+)", pkg)
            if m:
                pkg = m.group(1)
        if not pkg:
            return None
        if pg is None:
            try:
                pg = int(str(page).strip())
            except Exception:
                return None
        if pr is None and part is not None:
            try:
                pr = int(part)
            except Exception:
                pr = None
        return f"{pkg}|{pr if pr is not None else ''}|{pg}"

    @staticmethod
    def _ra_page_token(
        page_url: Any = None, page_id: Any = None,
        manifest_url: Any = None,
    ) -> Optional[str]:
        if isinstance(page_url, str) and page_url.strip():
            path = urllib.parse.urlparse(page_url).path
            m = re.search(r"/bildvisning/([^/]+)", path)
            if m:
                tok = urllib.parse.unquote(m.group(1)).strip()
                if tok:
                    return tok
        pid = str(page_id or "").strip()
        if not pid:
            return None
        if re.fullmatch(r"[A-Za-z0-9]+_\d+", pid):
            return pid
        base = None
        if isinstance(manifest_url, str):
            m = re.search(r"arkis!([^/?#]+)", manifest_url)
            if m:
                base = m.group(1)
        if base:
            if pid.startswith("_"):
                return base + pid
            if pid.startswith(base + "_"):
                return pid
            if "_" in pid:
                return base + "_" + pid.rsplit("_", 1)[-1]
            return base + "_" + pid
        return pid.lstrip("_") or None

    def _cited_index(self) -> Dict[str, Any]:
        idx: Dict[str, Any] = {
            "lb": set(),
            "kb": set(),
            "kb_unknown_part": set(),
            "ra_pages": set(),
            "ra_urls": set(),
            "entries": 0,
        }
        path = os.path.join(self._root(), "citations.jsonl")
        if not os.path.exists(path):
            return idx
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    idx["entries"] += 1
                    source = str(rec.get("source") or "litteraturbanken").strip().lower()
                    wid = rec.get("work_id")
                    page = rec.get("page")
                    page_url = (rec.get("page_url")
                                or rec.get("faksimil_url")
                                or rec.get("etext_url"))
                    if source == "litteraturbanken":
                        key = self._lb_page_key(wid, page_url, page)
                        if key:
                            idx["lb"].add(key)
                    elif source == "kb":
                        key = self._kb_page_key(wid, page_url, page)
                        if key:
                            pkg, part, pg = key.split("|")
                            if part:
                                idx["kb"].add(key)
                            else:
                                idx["kb_unknown_part"].add(f"{pkg}|{pg}")
                    elif source == "riksarkivet":
                        tok = self._ra_page_token(page_url)
                        if tok:
                            idx["ra_pages"].add(tok)
                        wid_s = str(wid or "").strip()
                        if re.fullmatch(r"[A-Za-z0-9]+_\d+", wid_s):
                            idx["ra_pages"].add(wid_s)
                        if isinstance(page_url, str) and page_url.strip():
                            norm = self._norm_match_url(page_url)
                            if norm:
                                idx["ra_urls"].add(norm)
        except Exception:
            return idx
        return idx

    @staticmethod
    def _kb_is_cited(idx: Dict[str, Any], key: Optional[str]) -> bool:
        if not key:
            return False
        if key in idx["kb"]:
            return True
        pkg, _part, pg = key.split("|")
        return f"{pkg}|{pg}" in idx["kb_unknown_part"]

    def _ra_filter_cited_result(
        self, item: Dict[str, Any], cited: Dict[str, Any],
    ) -> Tuple[bool, Dict[str, Any], set]:
        removed: set = set()
        label = item.get("title") or item.get("id") or "source"
        snippets = item.get("snippets")
        if isinstance(snippets, list) and snippets:
            kept_snips: List[Dict[str, Any]] = []
            for sn in snippets:
                if not isinstance(sn, dict):
                    continue
                pages = sn.get("pages") if isinstance(sn.get("pages"), list) else []
                if pages:
                    kept_pages: List[Dict[str, Any]] = []
                    for p in pages:
                        if not isinstance(p, dict):
                            continue
                        tok = self._ra_page_token(
                            p.get("page_url"), p.get("id"), item.get("iiif_manifest")
                        )
                        if tok and tok in cited["ra_pages"]:
                            removed.add(tok)
                            continue
                        kept_pages.append(p)
                    if not kept_pages:
                        continue
                    sn2 = dict(sn)
                    sn2["pages"] = kept_pages
                    urls: List[str] = []
                    for p in kept_pages:
                        u = p.get("page_url")
                        if isinstance(u, str) and u and u not in urls:
                            urls.append(u)
                    if urls:
                        if len(urls) > 1:
                            sn2["page_urls"] = urls
                        else:
                            sn2.pop("page_urls", None)
                        sn2.update(self._make_link(urls[0], label, None))
                    kept_snips.append(sn2)
                else:
                    tok = self._ra_page_token(sn.get("page_url"))
                    if tok and tok in cited["ra_pages"]:
                        removed.add(tok)
                        continue
                    kept_snips.append(sn)
            if not kept_snips:
                return False, item, removed
            item2 = dict(item)
            item2["snippets"] = kept_snips
            item2["snippet"] = kept_snips[0].get("text")
            return True, item2, removed
        top_url = item.get("page_url")
        if isinstance(top_url, str) and top_url.strip():
            norm = self._norm_match_url(top_url)
            if norm and norm in cited["ra_urls"]:
                tok = self._ra_page_token(top_url)
                removed.add(tok if tok else norm)
                return False, item, removed
        return True, item, removed

    # ------------------------------------------------------------------
    # citation ledger
    # ------------------------------------------------------------------

    async def record_citation(
        self, work_id: str, quote: str, page: Optional[str] = None,
        note: Optional[str] = None, verified_against: Optional[str] = None,
        source: str = "litteraturbanken", source_url: Optional[str] = None,
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist a verified quotation from any supported source.

        `source` is 'litteraturbanken' (default), 'kb', or 'riksarkivet'.
        `work_id` is the source-specific id: LB lbworkid, KB package id
        (e.g. dark-6950142), or Riksarkivet record/canvas id.  Pass `source_url`
        from a result's page_url (optionally `title` and `page`) so the citation
        is clickable.  Write only after reading the passage or inspecting the
        page image; set verified_against to the image path when visually
        checked.  Every entry is tagged with `source` so APIs are not confused.
        """
        source = (source or "litteraturbanken").strip().lower()
        path = os.path.join(self._root(), "citations.jsonl")
        entry: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": source,
            "work_id": work_id,
            "page": page,
            "quote": quote,
            "note": note,
            "verified_against": verified_against,
        }
        if source == "litteraturbanken":
            urls, meta = self._site_urls_for_work(work_id, fetch=True)
            prefer = "faksimil" if re.search(
                r"\.(?:jpe?g|png|webp)$", verified_against or "", re.I
            ) else "etext"
            work_title = title or meta.get("title")
            links = self._page_links_from_urls(
                urls, page, work_title or work_id, prefer=prefer
            )
            if work_title:
                entry["work_title"] = work_title
            entry.update(links)
            if source_url:
                entry.update(self._make_link(
                    source_url, entry.get("work_title") or work_id, page))
        else:
            if title:
                entry["work_title"] = title
            if (not source_url and source == "kb"
                    and re.match(r"^dark-[A-Za-z0-9]+$", str(work_id or ""))
                    and page is not None and str(page).strip().isdigit()):
                source_url = (f"{KB_SITE_URL}/{work_id}/part/1/page/"
                              + str(int(str(page).strip())))
            if source_url:
                entry.update(self._make_link(
                    source_url, entry.get("work_title") or work_id, page))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return {"ok": True, "recorded": entry, "ledger": path}

    async def list_citations(
        self, work_id: Optional[str] = None, limit: int = 50,
        source: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read back the citation ledger, optionally filtered to one work/source.

        `source` filters to 'litteraturbanken', 'kb', or 'riksarkivet'; old
        entries without a source tag are treated as Litteraturbanken.  LB
        entries missing page_url/markdown_link are enriched when possible.
        """
        path = os.path.join(self._root(), "citations.jsonl")
        if not os.path.exists(path):
            return {"ok": True, "count": 0, "citations": [],
                    "note": "no citations recorded yet"}
        out: List[Dict[str, Any]] = []
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                rec.setdefault("source", "litteraturbanken")
                if work_id and rec.get("work_id") != work_id:
                    continue
                if source and rec.get("source") != source.strip().lower():
                    continue
                out.append(rec)
        limit = max(1, min(500, int(limit)))
        total = len(out)
        out = out[-limit:]
        cache: Dict[str, Tuple[Dict[str, str], Dict[str, Any]]] = {}
        for rec in out:
            if (rec.get("page_url")
                    or rec.get("source") != "litteraturbanken"
                    or not rec.get("work_id")):
                continue
            wid = str(rec["work_id"])
            if wid not in cache:
                cache[wid] = self._site_urls_for_work(wid, fetch=True)
            urls, meta = cache[wid]
            if not urls:
                continue
            prefer = "faksimil" if re.search(
                r"\.(?:jpe?g|png|webp)$", rec.get("verified_against") or "", re.I
            ) else "etext"
            links = self._page_links_from_urls(
                urls, rec.get("page"), meta.get("title") or wid, prefer=prefer
            )
            rec.update(links)
            if meta.get("title") and not rec.get("work_title"):
                rec["work_title"] = meta["title"]
        return {"ok": True, "count": total, "citations": out}
