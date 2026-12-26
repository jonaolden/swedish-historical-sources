"""Open WebUI orchestration entry point.

Composes the shared helpers and source-specific mixins into the single `Tools`
class Open WebUI expects.  Use `build.py` to produce the standalone single-file
module for the Open WebUI tool store.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from .authority import AuthorityMixin
from .citations import CitationMixin
from .common import CommonMixin, Valves
from .isof import ISOFMixin
from .kb import KBMixin
from .ksamsok import KSamsokMixin
from .litteraturbanken import LitteraturbankenMixin
from .riksarkivet import RiksarkivetMixin
from .riksdagen import RiksdagenMixin
from .sprakbanken import SprakbankenMixin


class Tools(
    CommonMixin,
    CitationMixin,
    AuthorityMixin,
    LitteraturbankenMixin,
    KBMixin,
    RiksarkivetMixin,
    KSamsokMixin,
    ISOFMixin,
    RiksdagenMixin,
    SprakbankenMixin,
):
    """One Open WebUI tool exposing LB, KB, Riksarkivet and open Swedish sources."""

    def __init__(self) -> None:
        self.valves = Valves()
        self._author_cache: Optional[List[Dict[str, Any]]] = None
        self._host_locks: Dict[str, asyncio.Lock] = {}
        self._host_last_req: Dict[str, float] = {}

    async def search_all(
        self, q: str, sources: Optional[List[str]] = None,
        from_year: Optional[int] = None, to_year: Optional[int] = None,
        limit_per_source: int = 5, exclude_cited: bool = False,
    ) -> Dict[str, Any]:
        """Search multiple sources concurrently and return results grouped by source.

        `sources` defaults to ['litteraturbanken', 'kb', 'riksarkivet']; also
        accepts 'ksamsok', 'isof' and 'riksdagen' (short aliases 'lb' and 'ra'
        work).  `from_year` / `to_year` are applied where the source supports
        date filters.  Per-source failures are returned inline so one failing
        API does not discard the others.  With exclude_cited=True each source
        skips pages/items already in citations.jsonl.
        """
        wanted = [s.lower() for s in (sources or ["litteraturbanken", "kb", "riksarkivet"])]
        try:
            per = max(1, min(50, int(limit_per_source)))
        except Exception:
            per = 5
        tasks: Dict[str, Any] = {}
        if "litteraturbanken" in wanted or "lb" in wanted:
            tasks["litteraturbanken"] = self.search(
                q, limit=per, exclude_cited=exclude_cited,
            )
        if "kb" in wanted:
            tasks["kb"] = self.kb_search(
                q, from_date=str(from_year) if from_year is not None else None,
                to_date=str(to_year) if to_year is not None else None,
                limit=per, exclude_cited=exclude_cited,
            )
        if "riksarkivet" in wanted or "ra" in wanted:
            tasks["riksarkivet"] = self.ra_search(
                transcribed_text=q, from_year=from_year, to_year=to_year,
                limit=per, exclude_cited=exclude_cited,
            )
        if "ksamsok" in wanted:
            tasks["ksamsok"] = self.ksamsok_search(
                q, limit=per, exclude_cited=exclude_cited,
            )
        if "isof" in wanted:
            tasks["isof"] = self.isof_search(
                q, limit=per, exclude_cited=exclude_cited,
            )
        if "riksdagen" in wanted:
            tasks["riksdagen"] = self.riksdagen_search(
                q, from_year=from_year, to_year=to_year,
                limit=per, exclude_cited=exclude_cited,
            )
        names = list(tasks.keys())
        settled = await asyncio.gather(*tasks.values(), return_exceptions=True)
        by_source: Dict[str, Any] = {}
        for name, res in zip(names, settled):
            if isinstance(res, Exception):
                by_source[name] = {"ok": False, "source": name,
                                   "error": f"{type(res).__name__}: {res}"}
            else:
                by_source[name] = res
        return {"ok": any(bool(v.get("ok")) for v in by_source.values() if isinstance(v, dict)),
                "query": q, "sources": by_source}
