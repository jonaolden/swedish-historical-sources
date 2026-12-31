"""Swedish historical source retrieval toolkit for OpenWebUI.

One tool with clearly namespaced methods for Swedish historical sources:

  * Litteraturbanken: search(), query_string(), search_by_date(),
    get_work_info(), fetch_work(), read_cached(), local_search(),
    get_page_image(), resolve_person(), get_author()
  * KB Digitalt / data.kb.se: kb_search(), kb_search_content(),
    kb_get_page_image() for digitized literature, newspapers, manuscripts,
    maps, portraits and other collections
  * Riksarkivet: ra_search(), ra_get_page_image(), ra_get_page_text() for
    archive metadata, AI-transcribed handwritten documents, ALTO full-page
    transcriptions and IIIF page images
  * K-samsök / SOCH: ksamsok_search() for museum collections, historical
    photographs, buildings and cultural heritage objects
  * ISOF: isof_search() for Ortnamnsregistret place-name index cards and
    Sägenkartan folklore records
  * Riksdagen: riksdagen_search() for parliamentary protocols, motions,
    propositions and inquiries
  * Språkbanken: lexicon_lookup() for historical dictionaries (Karp) and
    historical corpora (Korp), with SAOB link-outs
  * Cross-archive authority lookup via resolve_person() (LB + Libris XL +
    Wikidata), federated search_all(), and allowlisted public scan-image
    retrieval via fetch_scan_image()

KB and Riksarkivet results include source='kb' or source='riksarkivet',
clickable page_url/markdown_link fields, and the citation ledger records a
source tag so references from different APIs are not confused.  The search
methods accept optional exclude_cited=True to omit page-level results already
recorded in the whole citation ledger (all chats), so later searches surface
new pages.  record_citation() also supports status='dismissed' (known dead
ends) and topic scoping, and export_citations() exports the verified
bibliography as Markdown, BibTeX or CSL-JSON.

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

Shared configuration and helpers for HTTP, cache access and common formatting.
"""

from __future__ import annotations

import asyncio
import base64
import email.utils
import hashlib
import http.client
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    from pydantic import BaseModel

    class Valves(BaseModel):
        base_url: str = "https://red.litteraturbanken.se/api"
        site_url: str = "https://litteraturbanken.se"
        cache_dir: str = "/app/backend/data/lb_cache" if os.path.isdir("/app/backend/data") else os.path.abspath("lb_cache")
        timeout_s: int = 120
        user_agent: str = "lb-research-tool/2.0"
        max_cache_mb: int = 500
        ra_min_interval_s: float = 1.05
        default_min_interval_s: float = 0.20
        max_retries: int = 2
        default_search_detail: str = "full"
except Exception:  # pydantic not available
    class Valves:  # type: ignore
        base_url = "https://red.litteraturbanken.se/api"
        site_url = "https://litteraturbanken.se"
        cache_dir = "/app/backend/data/lb_cache" if os.path.isdir("/app/backend/data") else os.path.abspath("lb_cache")
        timeout_s = 120
        user_agent = "lb-research-tool/2.0"
        max_cache_mb = 500
        ra_min_interval_s = 1.05
        default_min_interval_s = 0.20
        max_retries = 2
        default_search_detail = "full"


# Pre-1906 Swedish orthographic variants for historical search expansion.
_SWE_ORTHO_RULES: List[Tuple[str, str]] = [
    (r"(?<=[aeiouyåäö])v(?=[aeiouyåäö])", "fv"),  # över -> öfver, brev -> bref
    (r"v\b", "f"),                                # brev -> bref, blev -> blef
    (r"\bv(?=[aeiouyåäö])", "hv"),                # vad -> hvad, vit -> hvit
    (r"t\b", "dt"),                               # gott -> godt, rött -> rödt
    (r"\bkv", "qv"),                              # kvarn -> qvarn
    (r"ck", "k"),                                 # tryck -> tryk
    (r"ä", "e"),                                  # där -> der, häst -> hest
]


class CommonMixin:
    """Shared HTTP, cache-path and text/link helpers used by all sources."""

    _SUMMARY_ITEM_KEYS = (
        "source", "dataset", "work_key", "work_id", "package_id", "id", "dok_id",
        "title", "author", "author_id", "publication", "year", "year_from",
        "year_to", "date", "from_time", "to_time", "place", "parish", "county",
        "item_type", "document_type", "repository", "shelfmark", "resource",
        "baseform", "reference_code", "match_count", "matched_pages",
        "page", "pages", "iiif_manifest", "page_url", "site_url",
    )

    def _resolve_detail(
        self, detail: Optional[str], default: Optional[str] = None,
    ) -> str:
        raw = detail if detail is not None else (
            default if default is not None
            else getattr(self.valves, "default_search_detail", "full")
        )
        mode = str(raw or "full").strip().lower()
        if mode in ("compact", "meta", "metadata", "brief", "triage"):
            return "summary"
        return "summary" if mode == "summary" else "full"

    @classmethod
    def _compact_item(cls, item: Dict[str, Any]) -> Dict[str, Any]:
        """Reduce a normalized hit to high-signal triage metadata."""
        if not isinstance(item, dict):
            return item
        out: Dict[str, Any] = {}
        for k in cls._SUMMARY_ITEM_KEYS:
            v = item.get(k)
            if v is not None and v != "" and v != []:
                out[k] = v

        # Keep only one URL during triage (prefer page_url over site_url)
        if "page_url" in out and "site_url" in out:
            out.pop("site_url", None)

        # Collapse RA archive hierarchy into a compact breadcrumb
        if isinstance(item.get("archive"), list) and item["archive"]:
            out["archive"] = " / ".join(str(x) for x in item["archive"][:3])

        # Derive match_count and matched_pages from snippets without keeping snippet text
        snippets = item.get("snippets")
        if isinstance(snippets, list) and snippets:
            if "match_count" not in out:
                out["match_count"] = int(item.get("snippet_count") or len(snippets))
            if "matched_pages" not in out:
                pages: List[str] = []
                for sn in snippets:
                    if not isinstance(sn, dict):
                        continue
                    if sn.get("page") is not None:
                        p = str(sn["page"])
                        if p not in pages:
                            pages.append(p)
                    for p_obj in sn.get("pages") or []:
                        if isinstance(p_obj, dict) and p_obj.get("id"):
                            pid = str(p_obj["id"])
                            if pid not in pages:
                                pages.append(pid)
                if pages:
                    out["matched_pages"] = pages[:10]
        elif item.get("snippet_count") is not None and "match_count" not in out:
            out["match_count"] = item["snippet_count"]

        # Keep a short gloss for Karp dictionary entries (unusable without a definition)
        if item.get("lexicon") and item.get("definition"):
            defn = str(item["definition"])
            out["definition"] = defn[:140] + ("…" if len(defn) > 140 else "")

        return out

    @classmethod
    def _compact_response(
        cls, payload: Dict[str, Any], drill_down_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Strip verbose boilerplate and compact results for Stage-1 triage."""
        if not isinstance(payload, dict) or not payload.get("ok"):
            return payload
        out = dict(payload)
        out["detail"] = "summary"
        if isinstance(out.get("results"), list):
            out["results"] = [cls._compact_item(x) for x in out["results"]]
        for drop_key in (
            "note", "newspaper_coverage_note", "search_url",
            "available_datasets", "available_works", "resources",
        ):
            out.pop(drop_key, None)
        # Korp: replace 40-60 item corpora list with count + non-zero corpus_hits
        if isinstance(out.get("corpora"), list):
            out["corpora_count"] = len(out.pop("corpora"))
        if isinstance(out.get("corpus_hits"), dict):
            out["corpus_hits"] = {
                k: v for k, v in out["corpus_hits"].items() if v
            }
        if drill_down_hint:
            out["next_step"] = drill_down_hint
        return out

    # plumbing
    def _root(self) -> str:
        d = os.path.abspath(self.valves.cache_dir)
        for sub in ("raw", "text", "pages", "meta", "images"):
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
        max_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        """HTTP request that keeps partial bodies on IncompleteRead."""
        h = {"User-Agent": self.valves.user_agent, "Accept": "*/*"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        out: Dict[str, Any] = {
            "status": 0, "data": b"", "ctype": "", "error": None,
            "truncated": False, "expected": None, "headers": {},
            "final_url": url,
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
            try:
                out["headers"] = dict(exc.headers) if exc.headers else {}
            except Exception:
                pass
            return out
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
            return out
        try:
            out["status"] = getattr(resp, "status", 0)
            try:
                out["final_url"] = resp.geturl() or url
            except Exception:
                out["final_url"] = url
            out["ctype"] = resp.headers.get("Content-Type", "")
            try:
                out["headers"] = dict(resp.headers)
            except Exception:
                pass
            try:
                if max_bytes is not None:
                    out["data"] = resp.read(max_bytes + 1)
                else:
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

    # non-blocking async HTTP with per-host politeness and retry/backoff
    def _host_lock(self, url: str) -> asyncio.Lock:
        host = urllib.parse.urlsplit(url).netloc.lower()
        locks = getattr(self, "_host_locks", None)
        if locks is None:
            locks = self._host_locks = {}
        if host not in locks:
            locks[host] = asyncio.Lock()
        return locks[host]

    def _host_interval(self, host: str) -> float:
        if "riksarkivet.se" in host:
            return float(getattr(self.valves, "ra_min_interval_s", 1.05))
        return float(getattr(self.valves, "default_min_interval_s", 0.20))

    @staticmethod
    def _retry_after_seconds(value: Any) -> Optional[float]:
        if value is None:
            return None
        s = str(value).strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            pass
        try:
            dt = email.utils.parsedate_to_datetime(s)
            if dt is not None:
                return dt.timestamp() - time.time()
        except Exception:
            pass
        return None

    async def _afetch(
        self, method: str, url: str, body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        max_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        host = urllib.parse.urlsplit(url).netloc.lower()
        interval = self._host_interval(host)
        retries = int(getattr(self.valves, "max_retries", 2))
        last_map = getattr(self, "_host_last_req", None)
        if last_map is None:
            last_map = self._host_last_req = {}

        r: Dict[str, Any] = {"status": 0, "data": b"", "error": "request not sent"}
        async with self._host_lock(url):
            for attempt in range(retries + 1):
                wait = interval - (time.monotonic() - last_map.get(host, 0.0))
                if wait > 0:
                    await asyncio.sleep(wait)
                if max_bytes is None:
                    r = await asyncio.to_thread(self._fetch, method, url, body, headers)
                else:
                    r = await asyncio.to_thread(
                        self._fetch, method, url, body, headers, max_bytes,
                    )
                last_map[host] = time.monotonic()
                if r.get("status") not in (429, 503) or attempt >= retries:
                    return r
                ra_hdr = None
                hdrs = r.get("headers") or {}
                for key, val in hdrs.items():
                    if str(key).lower() == "retry-after":
                        ra_hdr = val
                        break
                delay = 1.5 * (2 ** attempt)
                parsed = self._retry_after_seconds(ra_hdr)
                if parsed is not None:
                    delay = min(15.0, max(0.0, parsed))
                await asyncio.sleep(delay)
        return r

    @staticmethod
    def _params_url(url: str, params: Optional[Dict[str, Any]]) -> str:
        if not params:
            return url
        pairs: List[Tuple[str, str]] = []
        for k, v in params.items():
            if v is None:
                continue
            vals = v if isinstance(v, (list, tuple)) else [v]
            for item in vals:
                if item is not None:
                    pairs.append((k, CommonMixin._qval(item)))
        if pairs:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(pairs)
        return url

    async def _aapi_json(
        self, method: str, path: str, params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = self._api_url(path, params)
        data = None
        headers: Dict[str, str] = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        r = await self._afetch(method, url, body=data, headers=headers)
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

    async def _ahttp_json(
        self, url: str, params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """GET JSON from a non-LB source; KB requires Accept: application/json."""
        url = self._params_url(url, params)
        r = await self._afetch("GET", url, headers={"Accept": "application/json"})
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

    def _subroot(self, source: str, *subs: str) -> str:
        d = os.path.join(self._root(), source)
        for sub in subs:
            d = os.path.join(d, sub)
            os.makedirs(d, exist_ok=True)
        os.makedirs(d, exist_ok=True)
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

    _SCAN_IMAGE_HOSTS = (
        "archive.org",
        "archivelab.org",
        "runeberg.org",
        "kb.se",
        "riksarkivet.se",
        "litteraturbanken.se",
        "kulturarvsdata.se",
        "isof.se",
        "manuscripta.se",
        "alvin-portal.org",
    )

    @classmethod
    def _scan_image_host_allowed(cls, host: str) -> bool:
        host = (host or "").strip().lower().rstrip(".")
        return bool(host) and any(
            host == allowed or host.endswith("." + allowed)
            for allowed in cls._SCAN_IMAGE_HOSTS
        )

    @staticmethod
    def _detect_image_type(data: bytes, ctype: str = "") -> Tuple[Optional[str], Optional[str]]:
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", "jpg"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png", "png"
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif", "gif"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp", "webp"
        ctype_main = (ctype or "").split(";")[0].strip().lower()
        if ctype_main.startswith("image/"):
            ext = ctype_main.split("/", 1)[1]
            ext = {"jpeg": "jpg", "svg+xml": "svg"}.get(ext, ext)
            return ctype_main, ext or "img"
        return None, None

    async def fetch_scan_image(
        self, url: str, alt: Optional[str] = None, return_base64: bool = True,
    ) -> Dict[str, Any]:
        """Download an allowlisted public scan/image URL and return it inline.
        Hosts: archive.org, runeberg.org, kb.se, riksarkivet.se, litteraturbanken.se,
        kulturarvsdata.se, isof.se, manuscripta.se, alvin-portal.org. Inline data_uri
        is already attached; embed image_markdown and verify quotations on it.
        """
        url = (url or "").strip()
        if not url:
            return {"ok": False, "source": "scan_image", "error": "url is required"}
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return {"ok": False, "source": "scan_image", "url": url,
                    "error": "url must be an absolute http(s) URL"}
        if not self._scan_image_host_allowed(parsed.hostname):
            return {
                "ok": False, "source": "scan_image", "url": url,
                "error": "host is not allowlisted for scan images",
                "allowed_hosts": list(self._SCAN_IMAGE_HOSTS),
            }
        max_bytes = 12 * 1024 * 1024
        cache_key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        image_dir = self._subroot("images")
        data = b""
        ctype = ""
        cache_path = None
        final_url = url
        cache_hit = False
        for ext in ("jpg", "png", "gif", "webp", "img"):
            candidate = os.path.join(image_dir, f"{cache_key}.{ext}")
            if os.path.exists(candidate):
                try:
                    with open(candidate, "rb") as fh:
                        cached = fh.read()
                except Exception:
                    continue
                detected, _ = self._detect_image_type(cached)
                if detected:
                    data, ctype, cache_path, cache_hit = cached, detected, candidate, True
                    break
        if not data:
            img = await self._afetch(
                "GET", url,
                headers={"Accept": "image/jpeg,image/png,image/webp,image/gif,image/*,*/*"},
                max_bytes=max_bytes,
            )
            final_url = img.get("final_url") or url
            fparsed = urllib.parse.urlsplit(final_url)
            if (
                fparsed.scheme not in ("http", "https")
                or not fparsed.hostname
                or not self._scan_image_host_allowed(fparsed.hostname)
            ):
                return {
                    "ok": False, "source": "scan_image", "url": url,
                    "final_url": final_url,
                    "error": "redirected to a non-allowlisted host",
                }
            if img.get("status") != 200 or not img.get("data"):
                return {
                    "ok": False, "source": "scan_image", "url": url,
                    "final_url": final_url,
                    "status": img.get("status"), "error": img.get("error") or "image fetch failed",
                }
            data = img.get("data") or b""
            ctype = img.get("ctype") or ""
            if len(data) > max_bytes:
                return {
                    "ok": False, "source": "scan_image", "url": url,
                    "final_url": final_url, "bytes": len(data),
                    "error": f"image is larger than {max_bytes} bytes",
                }
            detected, ext = self._detect_image_type(data, ctype)
            if not detected or not ext:
                return {
                    "ok": False, "source": "scan_image", "url": url,
                    "content_type": ctype, "bytes": len(data),
                    "error": "response is not a supported image (JPEG/PNG/GIF/WebP)",
                }
            ctype = detected
            cache_path = os.path.join(image_dir, f"{cache_key}.{ext}")
            try:
                with open(cache_path, "wb") as fh:
                    fh.write(data)
                self._prune_image_cache()
            except Exception:
                pass
        if not cache_path:
            cache_path = os.path.join(image_dir, f"{cache_key}.img")
        label = (alt or urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] or "scan image")
        label = label.replace("]", " ").strip() or "scan image"
        out: Dict[str, Any] = {
            "ok": True,
            "source": "scan_image",
            "url": url,
            "final_url": final_url,
            "image_url": final_url,
            "alt": label,
            "content_type": ctype,
            "bytes": len(data),
            "image_path": cache_path,
            "image_markdown": f"![{label}]({final_url})",
            "cache_hit": cache_hit,
            "note": ("Image is already attached inline via data_uri; embed "
                     "image_markdown in your reply to show it. Do NOT pass "
                     "image_url to display_file. Verify quotations against "
                     "this image before recording a citation."),
        }
        if return_base64:
            out["data_uri"] = f"data:{ctype};base64," + base64.b64encode(data).decode("ascii")
        return out

    # cache hygiene
    @staticmethod
    def _safe_id(value: str, fallback: str = "item") -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("._")
        return cleaned[:120] or fallback

    def _prune_image_cache(self) -> None:
        limit_bytes = int(getattr(self.valves, "max_cache_mb", 500)) * 1024 * 1024
        if limit_bytes <= 0:
            return
        root = self._root()
        img_dirs = [
            os.path.join(root, "pages"),
            os.path.join(root, "images"),
            os.path.join(root, "kb", "pages"),
            os.path.join(root, "ra", "pages"),
        ]
        files: List[Tuple[float, int, str]] = []
        total = 0
        for d in img_dirs:
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                p = os.path.join(d, name)
                if os.path.isfile(p):
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    total += st.st_size
                    files.append((st.st_mtime, st.st_size, p))
        if total <= limit_bytes:
            return
        files.sort()  # oldest mtime first
        target = int(limit_bytes * 0.85)
        for _, sz, p in files:
            if total <= target:
                break
            try:
                os.remove(p)
                total -= sz
            except OSError:
                pass

    # text folding / spelling helpers shared by all sources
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

    @classmethod
    def _expand_swedish_spelling(cls, term: str, max_variants: int = 6) -> List[str]:
        base = (term or "").strip()
        if not base or " " in base or len(base) < 3:
            return [base] if base else []
        variants = [base]
        low = base.lower()
        for pat, repl in _SWE_ORTHO_RULES:
            cand = re.sub(pat, repl, low)
            if cand != low and cand not in variants:
                variants.append(cand)
            if len(variants) >= max_variants:
                break
        return variants

    def _expand_query_for_search(self, q: str, enabled: bool) -> Tuple[str, Optional[str]]:
        """Return (query_to_send, expanded_query_or_None)."""
        s = (q or "").strip()
        if not enabled or not s:
            return s, None
        if re.search(r'[\s"()]', s) or re.search(r"\b(?:AND|OR|NOT)\b", s):
            return s, None
        variants = self._expand_swedish_spelling(s)
        if len(variants) <= 1:
            return s, None
        expanded = "(" + " OR ".join(variants) + ")"
        return expanded, expanded

    # shared IIIF region parsing
    @staticmethod
    def _iiif_region(
        region: Optional[Union[str, List[int], Tuple[int, ...]]],
        padding: int = 120,
        canvas_w: Optional[int] = None,
        canvas_h: Optional[int] = None,
    ) -> Tuple[str, str]:
        """Return (iiif_region_segment, cache_suffix)."""
        if not region:
            return "full", ""
        pad = max(0, min(1000, int(padding or 0)))
        if isinstance(region, str):
            s = region.strip()
            if s.lower() == "full":
                return "full", ""
            if s.lower().startswith("pct:"):
                return s, "-r" + hashlib.sha1(s.encode()).hexdigest()[:8]
            nums = [int(x) for x in re.findall(r"\d+", s)]
            if len(nums) != 4:
                return "full", ""
            if s.startswith("["):
                ulx, uly, lrx, lry = nums
                x, y = min(ulx, lrx), min(uly, lry)
                w, h = abs(lrx - ulx), abs(lry - uly)
            else:
                x, y, w, h = nums
        elif isinstance(region, (list, tuple)) and len(region) == 4:
            # Support [ulx, uly, lrx, lry] directly from Riksarkivet highlights
            ulx, uly, lrx, lry = [int(v) for v in region]
            x, y = min(ulx, lrx), min(uly, lry)
            w, h = abs(lrx - ulx), abs(lry - uly)
        else:
            return "full", ""

        x = max(0, x - pad)
        y = max(0, y - pad)
        w = w + 2 * pad
        h = h + 2 * pad
        if canvas_w:
            w = min(w, max(1, int(canvas_w) - x))
        if canvas_h:
            h = min(h, max(1, int(canvas_h) - y))
        seg = f"{x},{y},{w},{h}"
        return seg, "-r" + hashlib.sha1(seg.encode()).hexdigest()[:8]

    @staticmethod
    def _iiif_size(reg_seg: str, width: int) -> str:
        """Return a IIIF size segment, capping crops at native width (no upscale)."""
        w = int(width)
        if reg_seg and reg_seg != "full" and not reg_seg.startswith("pct:"):
            parts = reg_seg.split(",")
            if len(parts) == 4:
                try:
                    region_w = int(parts[2])
                except Exception:
                    region_w = 0
                if region_w > 0:
                    w = min(w, region_w)
        return f"{w},"

    @staticmethod
    def _marked_text(value: Any) -> str:
        """Convert API highlight tags to Markdown **bold**."""
        if not isinstance(value, str):
            return ""
        s = value
        if re.search(r"(?i)<span[^>]*highlight", s):
            s = re.sub(r"(?i)<span[^>]*highlight[^>]*>", "<em>", s)
            s = re.sub(r"(?i)</span>", "</em>", s)
        s = re.sub(r"(?i)<(?:em|mark|strong)[^>]*>", "**", s)
        s = re.sub(r"(?i)</(?:em|mark|strong)>", "**", s)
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
