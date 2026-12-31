"""Local SQLite FTS5 search over pre-1900 Swedish registers (source='registers')."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

REGISTERS_DB_FILENAME = "historical_registers.sqlite"


class RegistersMixin:
    """Offline SQLite FTS5 lookup for SDHK, SBL, SKBL, Rosenberg and SWERIK."""

    def _registers_db_path(self) -> str:
        return os.path.join(self._subroot("registers"), REGISTERS_DB_FILENAME)

    @staticmethod
    def _registers_fts_query(q: str) -> str:
        s = (q or "").strip()
        if any(op in s for op in ('"', " AND ", " OR ", " NEAR", "*")):
            return s
        tokens = [t.replace('"', "") for t in s.split() if t]
        return " AND ".join(f'"{t}"' for t in tokens)

    def _registers_query_sync(
        self,
        q: str,
        datasets: Optional[List[str]],
        from_year: Optional[int],
        to_year: Optional[int],
        place: Optional[str],
        limit: int,
        offset: int,
        cited: Optional[Dict[str, Any]],
        summary: bool = False,
    ) -> Dict[str, Any]:
        db_path = self._registers_db_path()
        if not os.path.exists(db_path):
            return {
                "ok": False,
                "source": "registers",
                "error": f"local register index not found at {db_path}",
                "hint": "Run scripts/ingest_registers.py to index SDHK, SBL, SKBL, Rosenberg or SWERIK.",
            }
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            available = [
                r[0] for r in conn.execute("SELECT DISTINCT dataset FROM records ORDER BY dataset")
            ]
            where = ["records_fts MATCH ?"]
            params: List[Any] = [self._registers_fts_query(q)]
            if datasets:
                ds_clean = [str(d).strip().lower() for d in datasets if str(d).strip()]
                if ds_clean:
                    where.append(f"r.dataset IN ({','.join('?' for _ in ds_clean)})")
                    params.extend(ds_clean)
            if from_year is not None:
                where.append("(r.year_to IS NULL OR r.year_to >= ?)")
                params.append(int(from_year))
            if to_year is not None:
                where.append("(r.year_from IS NULL OR r.year_from <= ?)")
                params.append(int(to_year))
            if place:
                where.append("r.place LIKE ?")
                params.append(f"%{place.strip()}%")

            where_sql = " AND ".join(where)
            total_hits = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM records_fts JOIN records r ON r.id = records_fts.rowid WHERE {where_sql}",
                    params,
                ).fetchone()[0]
            )
            counts_by_dataset: Optional[Dict[str, int]] = None
            if summary:
                counts_by_dataset = {
                    str(row[0]): int(row[1])
                    for row in conn.execute(
                        f"SELECT r.dataset, COUNT(*) FROM records_fts "
                        f"JOIN records r ON r.id = records_fts.rowid "
                        f"WHERE {where_sql} GROUP BY r.dataset ORDER BY r.dataset",
                        params,
                    ).fetchall()
                }
            extra = 30 if cited is not None else 0
            sql = f"""
                SELECT
                    r.dataset, r.record_id, r.title, r.year_from, r.year_to,
                    r.place, r.page_url, r.reference_code, r.meta_json,
                    snippet(records_fts, 2, '**', '**', ' ... ', 28) AS snippet,
                    bm25(records_fts, 4.0, 2.0, 1.0) AS rank
                FROM records_fts
                JOIN records r ON r.id = records_fts.rowid
                WHERE {where_sql}
                ORDER BY rank
                LIMIT ? OFFSET ?
            """
            rows = conn.execute(sql, (*params, limit + extra, offset)).fetchall()
            results: List[Dict[str, Any]] = []
            excluded = 0
            for r in rows:
                ds = str(r["dataset"])
                wid = f"{ds}:{r['record_id']}"
                page_url = str(r["page_url"])
                if cited is not None and (
                    self._generic_is_cited(cited, f"register:{ds}", wid, page_url=page_url)
                    or self._generic_is_cited(cited, "registers", wid, page_url=page_url)
                ):
                    excluded += 1
                    continue
                if len(results) >= limit:
                    continue
                item: Dict[str, Any] = {
                    "source": f"register:{ds}",
                    "dataset": ds,
                    "work_id": wid,
                    "record_id": r["record_id"],
                    "title": r["title"],
                    "year_from": r["year_from"],
                    "year_to": r["year_to"],
                    "place": r["place"] or None,
                    "snippet": r["snippet"],
                    "reference_code": r["reference_code"],
                    "meta": json.loads(r["meta_json"] or "{}"),
                }
                item.update(self._make_link(page_url, r["title"]))
                results.append({k: v for k, v in item.items() if v is not None})

            has_more = (offset + len(rows)) < total_hits
            out: Dict[str, Any] = {
                "ok": True,
                "source": "registers",
                "query": q,
                "available_datasets": available,
                "total_hits": total_hits,
                "returned": len(results),
                "offset": offset,
                "limit": limit,
                "has_more": has_more,
                "next_offset": (offset + len(rows)) if has_more else None,
                "results": results,
            }
            if counts_by_dataset is not None:
                out["counts_by_dataset"] = counts_by_dataset
            if cited is not None:
                out["exclude_cited"] = True
                out["excluded_cited"] = excluded
            return out
        except sqlite3.OperationalError as exc:
            return {"ok": False, "source": "registers", "error": f"FTS query error: {exc}"}
        finally:
            conn.close()

    def _registers_record_sync(self, record_id: str) -> Dict[str, Any]:
        raw = str(record_id or "").strip()
        if not raw:
            return {"ok": False, "source": "registers", "error": "record_id is required"}
        db_path = self._registers_db_path()
        if not os.path.exists(db_path):
            return {
                "ok": False,
                "source": "registers",
                "error": f"local register index not found at {db_path}",
                "hint": "Run scripts/ingest_registers.py to index SDHK, SBL, SKBL, Rosenberg or SWERIK.",
            }
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            ds, _, rid = raw.partition(":") if ":" in raw else ("", "", raw)
            ds = ds.strip().lower()
            rid = rid.strip()
            select_sql = (
                "SELECT dataset, record_id, title, year_from, year_to, place, "
                "body, page_url, reference_code, meta_json FROM records "
            )
            if ds and rid:
                row = conn.execute(
                    select_sql + "WHERE dataset = ? AND record_id = ? LIMIT 1",
                    (ds, rid),
                ).fetchone()
            else:
                row = conn.execute(
                    select_sql + "WHERE record_id = ? LIMIT 1",
                    (rid or raw,),
                ).fetchone()
            if row is None:
                return {
                    "ok": False, "source": "registers",
                    "record_id": raw, "error": "record not found",
                }
            ds = str(row["dataset"])
            wid = f"{ds}:{row['record_id']}"
            out: Dict[str, Any] = {
                "ok": True,
                "source": "registers",
                "dataset": ds,
                "work_id": wid,
                "record_id": row["record_id"],
                "title": row["title"],
                "year_from": row["year_from"],
                "year_to": row["year_to"],
                "place": row["place"] or None,
                "body": row["body"],
                "reference_code": row["reference_code"],
                "meta": json.loads(row["meta_json"] or "{}"),
            }
            out.update(self._make_link(
                str(row["page_url"]), row["title"], None,
            ))
            return {k: v for k, v in out.items() if v is not None}
        except sqlite3.OperationalError as exc:
            return {"ok": False, "source": "registers", "record_id": raw,
                    "error": f"register lookup error: {exc}"}
        finally:
            conn.close()

    async def registers_search(
        self,
        q: str = "",
        datasets: Optional[List[str]] = None,
        from_year: Optional[int] = None,
        to_year: Optional[int] = 1899,
        place: Optional[str] = None,
        limit: int = 10,
        offset: int = 0,
        exclude_cited: bool = False,
        topic: Optional[str] = None,
        detail: Optional[str] = None,
        record_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search locally indexed pre-1900 registers via SQLite FTS5.
        datasets: 'sdhk', 'sbl', 'skbl', 'rosenberg', 'swerik'; filters years/place.
        detail='summary' includes counts_by_dataset; pass record_id='sbl:10735' to read one record.
        """
        if record_id and not (q or "").strip():
            return await asyncio.to_thread(self._registers_record_sync, record_id)
        q = (q or "").strip()
        if not q:
            return {"ok": False, "source": "registers", "error": "empty query"}
        try:
            limit = max(1, min(50, int(limit)))
            offset = max(0, int(offset))
        except Exception:
            return {"ok": False, "source": "registers", "error": "limit and offset must be integers"}
        mode = self._resolve_detail(detail)
        cited = self._cited_index(topic=topic) if exclude_cited else None
        out = await asyncio.to_thread(
            self._registers_query_sync,
            q, datasets, from_year, to_year, place, limit, offset, cited,
            mode == "summary",
        )
        if mode == "summary":
            return self._compact_response(
                out,
                drill_down_hint=(
                    "Use registers_search(record_id='<dataset:id>') to read the "
                    "full record body."
                ),
            )
        return out
