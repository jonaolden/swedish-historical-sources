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

Shared configuration and helpers for HTTP, cache access and common formatting.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from html import unescape
from typing import Any, Dict, List, Optional, Tuple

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


class CommonMixin:
    """Shared HTTP, cache-path and text/link helpers used by all sources."""

    # plumbing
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
