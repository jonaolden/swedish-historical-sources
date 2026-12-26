"""Source-tagged citation ledger and citation-aware search filtering."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .kb import KB_SITE_URL


class CitationMixin:
    """Citation ledger, page identity canonicalization and exclude_cited helpers."""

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

    def _cited_index(
        self, topic: Optional[str] = None, include_dismissed: bool = True,
    ) -> Dict[str, Any]:
        idx: Dict[str, Any] = {
            "lb": set(),
            "kb": set(),
            "kb_unknown_part": set(),
            "ra_pages": set(),
            "ra_urls": set(),
            "generic_keys": {
                "alvin": set(),
                "isof": set(),
                "ksamsok": set(),
                "riksdagen": set(),
            },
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
                    if topic is not None and rec.get("topic") != topic:
                        continue
                    status = str(rec.get("status") or "cited").strip().lower()
                    if status not in ("cited", "dismissed"):
                        continue
                    if status == "dismissed" and not include_dismissed:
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
                    else:
                        keys = idx["generic_keys"].setdefault(source, set())
                        wid_s = str(wid or "").strip()
                        if wid_s:
                            keys.add(f"{wid_s}|{page or ''}")
                        if isinstance(page_url, str) and page_url.strip():
                            norm = self._norm_match_url(page_url)
                            if norm:
                                keys.add(norm)
        except Exception:
            return idx
        return idx

    def _generic_is_cited(
        self, idx: Dict[str, Any], source: str,
        work_id: Any = None, page: Any = None, page_url: Any = None,
    ) -> bool:
        keys = (idx.get("generic_keys") or {}).get(str(source or "").strip().lower())
        if not keys:
            return False
        wid = str(work_id or "").strip()
        if wid and f"{wid}|{page or ''}" in keys:
            return True
        if isinstance(page_url, str) and page_url.strip():
            norm = self._norm_match_url(page_url)
            if norm and norm in keys:
                return True
        return False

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

    async def record_citation(
        self, work_id: str, quote: str, page: Optional[str] = None,
        note: Optional[str] = None, verified_against: Optional[str] = None,
        source: str = "litteraturbanken", source_url: Optional[str] = None,
        title: Optional[str] = None,
        status: str = "cited", topic: Optional[str] = None,
        reference_code: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist a verified quotation from any supported source.

        `source` is 'litteraturbanken' (default), 'kb', 'riksarkivet', or a
        newer source such as 'ksamsok', 'isof', 'riksdagen', 'sprakbanken' or
        'alvin'.  `work_id` is the source-specific id: LB lbworkid, KB package
        id (e.g. dark-6950142), Riksarkivet record/canvas id, or another
        source's persistent id.  Pass `source_url` from a result's page_url
        (optionally `title` and `page`) so the citation is clickable.  Write
        only after reading the passage or inspecting the page image; set
        verified_against to the image path when visually checked.

        `status='dismissed'` records a known false-positive/namesake page: it
        is skipped by future exclude_cited searches (just like cited pages)
        but omitted from list_citations()/export_citations() bibliographies.
        `topic` scopes exclude_cited when desired, and `reference_code` stores
        Riksarkivet Källhänvisning, Alvin URN:NBN, K-samsök URI or Riksdagen
        dok_id.  Duplicate (source, work_id, page, quote, status) records are
        not appended twice.
        """
        source = (source or "litteraturbanken").strip().lower()
        status = (status or "cited").strip().lower()
        if status not in ("cited", "dismissed"):
            return {"ok": False, "error": "status must be 'cited' or 'dismissed'"}
        path = os.path.join(self._root(), "citations.jsonl")
        quote_s = (quote or "").strip()
        want_wid = str(work_id or "").strip()
        want_page = str(page or "").strip()
        if os.path.exists(path):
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
                        rec_source = str(rec.get("source") or "litteraturbanken").strip().lower()
                        rec_status = str(rec.get("status") or "cited").strip().lower()
                        if (rec_source == source
                                and str(rec.get("work_id") or "").strip() == want_wid
                                and str(rec.get("page") or "").strip() == want_page
                                and str(rec.get("quote") or "").strip() == quote_s
                                and rec_status == status):
                            return {"ok": True, "duplicate": True, "recorded": rec}
            except Exception:
                pass
        entry: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": source,
            "work_id": work_id,
            "page": page,
            "quote": quote,
            "note": note,
            "verified_against": verified_against,
            "status": status,
        }
        if topic is not None:
            entry["topic"] = topic
        if reference_code is not None:
            entry["reference_code"] = reference_code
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
        source: Optional[str] = None, status: Optional[str] = "cited",
    ) -> Dict[str, Any]:
        """Read back the citation ledger, optionally filtered to one work/source.

        `source` filters to a source tag; old entries without a source tag are
        treated as Litteraturbanken.  `status` defaults to 'cited' so dismissed
        false-positive pages stay out of bibliographies; pass status='all' (or
        None) to include dismissed entries, or status='dismissed' for only
        those.  LB entries missing page_url/markdown_link are enriched when
        possible.
        """
        path = os.path.join(self._root(), "citations.jsonl")
        if not os.path.exists(path):
            return {"ok": True, "count": 0, "citations": [],
                    "note": "no citations recorded yet"}
        status_filter = None
        if status is not None and str(status).strip().lower() not in ("", "all"):
            status_filter = str(status).strip().lower()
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
                rec_status = str(rec.get("status") or "cited").strip().lower()
                if status_filter and rec_status != status_filter:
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

    async def export_citations(
        self, fmt: str = "markdown", source: Optional[str] = None,
        topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Export verified citations as 'markdown', 'bibtex', or 'csl'."""
        res = await self.list_citations(limit=500, source=source)
        rows = [
            r for r in res.get("citations", [])
            if r.get("status", "cited") == "cited"
            and (not topic or r.get("topic") == topic)
        ]
        fmt = (fmt or "markdown").strip().lower()
        if fmt == "markdown":
            lines = []
            for i, r in enumerate(rows, 1):
                title = r.get("work_title") or r.get("work_id")
                ref = f" ({r['reference_code']})" if r.get("reference_code") else ""
                pg = f", p. {r['page']}" if r.get("page") else ""
                link = f" — [source]({r['page_url']})" if r.get("page_url") else ""
                lines.append(
                    f"{i}. **{title}**{ref}{pg} [{r['source']}]{link}\n"
                    f"   > {r.get('quote', '')}"
                )
            return {"ok": True, "format": "markdown", "count": len(rows),
                    "content": "\n".join(lines)}
        if fmt == "bibtex":
            entries = []
            for i, r in enumerate(rows, 1):
                key = self._safe_id(f"{r['source']}_{r.get('work_id')}_{i}")
                title = (r.get("work_title") or r.get("work_id") or "").replace("{", "").replace("}", "")
                note = r.get("reference_code") or r.get("note") or ""
                entries.append(
                    f"@misc{{{key},\n"
                    f"  title = {{{{{title}}}}},\n"
                    f"  howpublished = {{{r['source']}}},\n"
                    f"  pages = {{{r.get('page') or ''}}},\n"
                    f"  url = {{{r.get('page_url') or ''}}},\n"
                    f"  note = {{{note}}}\n}}"
                )
            return {"ok": True, "format": "bibtex", "count": len(rows),
                    "content": "\n\n".join(entries)}
        if fmt == "csl":
            items = [{
                "id": f"{r['source']}:{r.get('work_id')}:{i}",
                "type": "manuscript" if r["source"] in ("riksarkivet", "alvin") else "document",
                "title": r.get("work_title") or r.get("work_id"),
                "page": r.get("page"),
                "URL": r.get("page_url"),
                "archive": r["source"],
                "archive_location": r.get("reference_code"),
                "note": r.get("quote"),
            } for i, r in enumerate(rows, 1)]
            return {"ok": True, "format": "csl", "count": len(rows), "items": items}
        return {"ok": False, "error": "fmt must be 'markdown', 'bibtex', or 'csl'"}
