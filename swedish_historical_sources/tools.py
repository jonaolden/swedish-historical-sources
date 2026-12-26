"""Open WebUI orchestration entry point.

Composes the shared helpers and source-specific mixins into the single `Tools`
class Open WebUI expects.  Use `build.py` to produce the standalone single-file
module for the Open WebUI tool store.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .citations import CitationMixin
from .common import CommonMixin, Valves
from .kb import KBMixin
from .litteraturbanken import LitteraturbankenMixin
from .riksarkivet import RiksarkivetMixin


class Tools(
    CommonMixin,
    CitationMixin,
    LitteraturbankenMixin,
    KBMixin,
    RiksarkivetMixin,
):
    """One Open WebUI tool exposing LB, KB and Riksarkivet methods."""

    def __init__(self) -> None:
        self.valves = Valves()
        self._author_cache: Optional[List[Dict[str, Any]]] = None
