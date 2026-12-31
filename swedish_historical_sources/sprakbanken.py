"""Språkbanken historical lexicons (Karp) and corpora (Korp) lookup."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

SPRAAKBANKEN_KARP_URL = "https://spraakbanken4.it.gu.se/karp/v7"
SPRAAKBANKEN_KORP_URL = "https://ws.spraakbanken.gu.se/ws/korp/v8"
SPRAAKBANKEN_KARP_RESOURCES = "dalin,swedberg,schlyter,hellqvist,soederwall"
SPRAAKBANKEN_KORP_PREFERRED = [
    "BIBEL1873DALIN",
    "SAKPROSA1700-1749",
    "SAKPROSA1800-1849",
    "LAG1800",
    "DAGBOCKER1700TAL",
    "DAGBOCKER1800-1849",
    "FSBBREV1700TAL",
    "KUBHIST2-STOCKHOLMSPOSTEN-1800",
    "KUBHIST2-POSTTIDNINGAR-1700",
    "SDHK-SVENSKA",
]
SPRAAKBANKEN_KORP_PRESETS: Dict[str, Tuple[Tuple[str, ...], int]] = {
    "kubhist2": (("KUBHIST2-",), 40),
    "kubhist2_stockholm": (
        (
            "KUBHIST2-AFTONBLADET",
            "KUBHIST2-DAGENSNYHETER",
            "KUBHIST2-POSTOCHINRIKES",
            "KUBHIST2-POSTTIDNINGAR",
            "KUBHIST2-STOCKHOLMS",
        ),
        40,
    ),
    "fsv": (("FSV-", "FORNSVENSKA"), 60),
}


class SprakbankenMixin:
    """Historical dictionary and corpus searches via Språkbanken Text."""

    async def _korp_all_corpora(self, force: bool = False) -> List[str]:
        path = os.path.join(self._root(), "meta", "korp_all_corpora.json")
        if os.path.exists(path) and not force:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, list) and cached:
                    return [str(x) for x in cached]
            except Exception:
                pass
        r = await self._ahttp_json(SPRAAKBANKEN_KORP_URL + "/info")
        if not r.get("ok"):
            return []
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        available = sorted(
            str(c) for c in (payload.get("corpora") or []) if isinstance(c, str)
        )
        if available:
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(available, fh, ensure_ascii=False)
            except Exception:
                pass
        return available

    async def _korp_corpora(
        self,
        force: bool = False,
        preset: Optional[str] = None,
        from_year: Optional[int] = None,
        to_year: Optional[int] = None,
    ) -> List[str]:
        preset_key = (preset or "").strip().lower()
        if preset_key:
            spec = SPRAAKBANKEN_KORP_PRESETS.get(preset_key)
            if not spec:
                return []
            prefixes, max_n = spec
            available = await self._korp_all_corpora(force=force)
            matched = [c for c in available if c.upper().startswith(prefixes)]
            if (from_year is not None or to_year is not None) and preset_key.startswith("kubhist2"):
                filtered: List[str] = []
                for cid in matched:
                    tail = cid.rsplit("-", 1)[-1]
                    if tail.isdigit() and len(tail) == 4:
                        decade = int(tail)
                        if from_year is not None and decade + 9 < from_year:
                            continue
                        if to_year is not None and decade > to_year:
                            continue
                    filtered.append(cid)
                if filtered:
                    matched = filtered
            return matched[:max_n]

        # Default behavior preserved for backward compatibility with meta/korp_corpora.json
        path = os.path.join(self._root(), "meta", "korp_corpora.json")
        if os.path.exists(path) and not force:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, list) and cached:
                    return [str(x) for x in cached]
            except Exception:
                pass
        available = await self._korp_all_corpora(force=force)
        if not available:
            return []
        selected = [c for c in SPRAAKBANKEN_KORP_PREFERRED if c in available]
        if len(selected) < 3:
            pat = re.compile(
                r"(1700|1800|1900|DALIN|SAKPROSA|DAGBOCKER|FSB|KUBHIST|LAG1800|BIBEL|SDHK|TIDNING)",
                re.I,
            )
            for c in available:
                if pat.search(c) and c not in selected:
                    selected.append(c)
                if len(selected) >= 12:
                    break
        if not selected:
            selected = available[:8]
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(selected, fh, ensure_ascii=False)
        except Exception:
            pass
        return selected

    @staticmethod
    def _korp_cqp_for_term(term: str) -> str:
        tokens = [t for t in (term or "").strip().split() if t]
        parts = []
        for tok in tokens:
            esc = tok.replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'[word="{esc}" %c]')
        return " ".join(parts)

    def _sprakbanken_entry(self, hit: Dict[str, Any]) -> Dict[str, Any]:
        resource = hit.get("resource")
        entry_id = hit.get("id")
        entry = hit.get("entry") if isinstance(hit.get("entry"), dict) else {}
        definitions: List[str] = []
        for sense in entry.get("senses") or []:
            if not isinstance(sense, dict):
                continue
            definition = sense.get("definition")
            texts: List[str] = []
            if isinstance(definition, dict):
                raw_texts = definition.get("text")
                if isinstance(raw_texts, list):
                    texts = [str(x) for x in raw_texts if x]
                elif raw_texts:
                    texts = [str(raw_texts)]
            elif isinstance(definition, str):
                texts = [definition]
            for t in texts:
                t = self._clean_text(self._strip_html(t))
                if t and t not in definitions:
                    definitions.append(t)
        xml = str(entry.get("xml") or "")
        if not definitions and xml:
            for m in re.finditer(r"(?is)<def[^>]*>(.*?)</def>", xml):
                t = self._clean_text(self._strip_html(m.group(1)))
                if t and t not in definitions:
                    definitions.append(t)
        baseform = entry.get("baseform")
        url = (
            f"{SPRAAKBANKEN_KARP_URL}/entries/"
            f"{urllib.parse.quote(str(resource or ''), safe='')}/"
            f"{urllib.parse.quote(str(entry_id or ''), safe='')}"
        )
        title = baseform or entry.get("lemgram") or entry_id
        out: Dict[str, Any] = {
            "source": "sprakbanken",
            "lexicon": resource,
            "resource": resource,
            "entry_id": entry_id,
            "work_id": f"karp:{resource}:{entry_id}",
            "title": title,
            "baseform": baseform,
            "part_of_speech": entry.get("partOfSpeech"),
            "gram": entry.get("gram"),
            "definitions": definitions or None,
            "definition": definitions[0] if definitions else None,
            "lemgram": entry.get("lemgram"),
            "reference_code": f"{resource} {baseform or entry_id}",
            "entry_url": url,
            "xml": xml[:4000] if xml else None,
        }
        if url:
            out.update(self._make_link(url, f"{resource}: {title}"))
        return {k: v for k, v in out.items() if v is not None}

    def _sprakbanken_kwic(self, kwic: Dict[str, Any], term: str, cqp: str) -> Dict[str, Any]:
        tokens = [t for t in (kwic.get("tokens") or []) if isinstance(t, dict)]
        words = [str(t.get("word") or "") for t in tokens]
        match = kwic.get("match") if isinstance(kwic.get("match"), dict) else {}
        structs = kwic.get("structs") if isinstance(kwic.get("structs"), dict) else {}
        start = match.get("start")
        end = match.get("end")
        matched = ""
        snippet = ""
        if (
            isinstance(start, int)
            and isinstance(end, int)
            and 0 <= start <= end <= len(words)
        ):
            matched = " ".join(words[start:end]).strip()
            before = " ".join(words[:start]).strip()
            after = " ".join(words[end:]).strip()
            snippet = " ".join(
                x for x in (before, f"**{matched}**" if matched else "", after) if x
            ).strip()
        else:
            snippet = " ".join(words).strip()
        corpus = kwic.get("corpus")
        position = match.get("position")
        link = "https://spraakbanken.gu.se/korp/#?" + urllib.parse.urlencode(
            {"corpus": corpus or "", "cqp": cqp}
        )
        date = structs.get("text_date") or structs.get("text_year")
        doc_title = structs.get("newspaper_title") or structs.get("text_title")
        out: Dict[str, Any] = {
            "source": "sprakbanken",
            "corpus": corpus,
            "work_id": f"korp:{corpus}:{position}",
            "title": doc_title or term,
            "date": date,
            "match": matched or None,
            "snippet": snippet or None,
            "text": snippet or None,
            "position": position,
            "reference_code": f"Korp {corpus}:{position}",
            "corpus_url": link,
        }
        if link:
            out.update(self._make_link(link, f"Korp {corpus or ''}".strip()))
        return {k: v for k, v in out.items() if v is not None}

    async def lexicon_lookup(
        self,
        term: str,
        mode: str = "lexicon",
        limit: int = 8,
        preset: Optional[str] = None,
        from_year: Optional[int] = None,
        to_year: Optional[int] = None,
        exclude_cited: bool = False,
        topic: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Look up a term in historical dictionaries (mode='lexicon') or corpora.
        Corpus mode uses Korp with preset='kubhist2', 'kubhist2_stockholm' or 'fsv'
        and optional from_year/to_year. detail='summary' returns compact triage hits.
        """
        term = (term or "").strip()
        if not term:
            return {"ok": False, "source": "sprakbanken", "error": "term is required"}
        try:
            limit = max(1, min(50, int(limit)))
        except Exception:
            return {"ok": False, "source": "sprakbanken", "error": "limit must be an integer"}
        detail_mode = self._resolve_detail(detail)
        quoted = urllib.parse.quote(term)
        saob_url = "https://svenska.se/saob/?sok=" + quoted
        runeberg_url = "https://runeberg.org/search/?q=" + quoted
        m = (mode or "lexicon").strip().lower()
        if m in ("karp", "ordbok", "dictionary", "lexicons"):
            m = "lexicon"
        if m in ("korp", "corpora", "corpus_search") or preset:
            m = "corpus"
        if m not in ("lexicon", "corpus"):
            return {
                "ok": False, "source": "sprakbanken",
                "saob_url": saob_url, "runeberg_search_url": runeberg_url,
                "error": "mode must be 'lexicon' or 'corpus'",
            }

        if m == "lexicon":
            safe_term = re.sub(r'[|()"]+', " ", term).strip()
            query = f"or(startswith|baseform|{safe_term}||equals|baseform|{safe_term})"
            url = f"{SPRAAKBANKEN_KARP_URL}/query/{SPRAAKBANKEN_KARP_RESOURCES}"
            r = await self._ahttp_json(url, {
                "q": query, "from": 0, "size": limit, "lexicon_stats": True,
            })
            if not r.get("ok"):
                return {
                    "ok": False, "source": "sprakbanken", "term": term,
                    "mode": "lexicon", "saob_url": saob_url,
                    "runeberg_search_url": runeberg_url,
                    **{k: v for k, v in r.items() if k != "ok"},
                }
            payload = r.get("data") if isinstance(r.get("data"), dict) else {}
            hits = payload.get("hits") if isinstance(payload.get("hits"), list) else []
            results = [self._sprakbanken_entry(h) for h in hits[:limit] if isinstance(h, dict)]
            total = payload.get("total")
            out = {
                "ok": True, "source": "sprakbanken", "term": term, "mode": "lexicon",
                "saob_url": saob_url, "runeberg_search_url": runeberg_url,
                "resources": SPRAAKBANKEN_KARP_RESOURCES.split(","),
                "distribution": payload.get("distribution"),
                "total_hits": total if isinstance(total, int) else len(results),
                "returned": len(results), "results": results,
                "note": "Karp lexicon definitions are historical dictionary entries; cite lexicon name, baseform and SAOB/entry link.",
            }
            if detail_mode == "summary":
                return self._compact_response(
                    out,
                    drill_down_hint=(
                        "Re-run with detail='full' to read full dictionary entries "
                        "and XML."
                    ),
                )
            return out

        preset_key = (preset or "").strip().lower() or None
        if preset_key and preset_key not in SPRAAKBANKEN_KORP_PRESETS:
            return {
                "ok": False, "source": "sprakbanken", "term": term, "mode": "corpus",
                "error": f"preset must be one of {sorted(SPRAAKBANKEN_KORP_PRESETS)}",
            }
        corpora = await self._korp_corpora(
            preset=preset_key, from_year=from_year, to_year=to_year,
        )
        if not corpora:
            return {
                "ok": False, "source": "sprakbanken", "term": term,
                "mode": "corpus", "preset": preset_key,
                "saob_url": saob_url, "runeberg_search_url": runeberg_url,
                "error": "could not fetch matching Korp corpora from /v8/info",
            }
        cited = self._cited_index(topic=topic) if exclude_cited else None
        cited_n = len((cited.get("generic_keys") or {}).get("sprakbanken") or ()) if cited else 0
        fetch_n = min(100, limit + min(cited_n, 50)) if cited is not None else limit
        cqp = self._korp_cqp_for_term(term)
        end_n = min(fetch_n, 5) if detail_mode == "summary" else fetch_n
        params: Dict[str, Any] = {
            "corpus": ",".join(corpora),
            "cqp": cqp,
            "start": 0,
            "end": max(0, end_n - 1),
            "show_struct": "text_date,text_title,newspaper_title,text_year",
        }
        r = await self._ahttp_json(SPRAAKBANKEN_KORP_URL + "/query", params)
        if not r.get("ok"):
            return {
                "ok": False, "source": "sprakbanken", "term": term,
                "mode": "corpus", "preset": preset_key,
                "saob_url": saob_url, "runeberg_search_url": runeberg_url,
                "corpora": corpora, **{k: v for k, v in r.items() if k != "ok"},
            }
        payload = r.get("data") if isinstance(r.get("data"), dict) else {}
        if isinstance(payload.get("ERROR"), dict):
            err = payload["ERROR"]
            return {
                "ok": False, "source": "sprakbanken", "term": term,
                "mode": "corpus", "preset": preset_key,
                "saob_url": saob_url, "runeberg_search_url": runeberg_url,
                "corpora": corpora, "cqp": cqp,
                "error": f"{err.get('type') or 'CQPError'}: {err.get('value') or err}",
            }
        kwic = payload.get("kwic") if isinstance(payload.get("kwic"), list) else []
        results: List[Dict[str, Any]] = []
        excluded = 0
        for k in kwic:
            if not isinstance(k, dict):
                continue
            item = self._sprakbanken_kwic(k, term, cqp)
            if cited is not None and self._generic_is_cited(
                cited, "sprakbanken", item.get("work_id"), page_url=item.get("page_url"),
            ):
                excluded += 1
                continue
            if len(results) < limit:
                results.append(item)
        total = payload.get("hits")
        out: Dict[str, Any] = {
            "ok": True, "source": "sprakbanken", "term": term, "mode": "corpus",
            "saob_url": saob_url, "runeberg_search_url": runeberg_url,
            "corpora": corpora, "cqp": cqp,
            "corpus_hits": payload.get("corpus_hits"),
            "total_hits": total if isinstance(total, int) else len(results),
            "returned": len(results), "results": results,
            "note": "Korp KWIC snippets come from OCR/transcribed historical corpora; verify against the cited source before quoting.",
        }
        if preset_key:
            out["preset"] = preset_key
        if cited is not None:
            out["exclude_cited"] = True
            out["excluded_cited"] = excluded
        if detail_mode == "summary":
            return self._compact_response(
                out,
                drill_down_hint=(
                    "Re-run with detail='full' for more KWIC hits, or narrow "
                    "preset/from_year/to_year."
                ),
            )
        return out
