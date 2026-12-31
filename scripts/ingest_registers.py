#!/usr/bin/env python3
"""Offline pure-stdlib SQLite FTS5 ingestor for pre-1900 Swedish text registers.

Usage:
  python3 scripts/ingest_registers.py \
      --cache-dir ./lb_cache \
      --sdhk path/to/sdhk.csv \
      --sbl path/to/sbl.csv \
      --skbl path/to/skbl.json \
      --rosenberg path/to/rosenberg.csv \
      --swerik-dir path/to/the-swedish-parliament-corpus/corpus/protocols
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable, Optional

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset TEXT NOT NULL,
    record_id TEXT NOT NULL,
    title TEXT NOT NULL,
    year_from INTEGER,
    year_to INTEGER,
    place TEXT DEFAULT '',
    body TEXT NOT NULL,
    page_url TEXT NOT NULL,
    reference_code TEXT NOT NULL,
    meta_json TEXT DEFAULT '{}',
    UNIQUE(dataset, record_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    title,
    place,
    body,
    content='records',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 0'
);

CREATE TRIGGER IF NOT EXISTS records_ai AFTER INSERT ON records BEGIN
    INSERT INTO records_fts(rowid, title, place, body)
    VALUES (new.id, new.title, new.place, new.body);
END;

CREATE TRIGGER IF NOT EXISTS records_ad AFTER DELETE ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, title, place, body)
    VALUES('delete', old.id, old.title, old.place, old.body);
END;

CREATE INDEX IF NOT EXISTS idx_records_dataset_year
    ON records(dataset, year_from, year_to);
"""


def open_register_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA)
    return conn


def _parse_year(val: Optional[str]) -> Optional[int]:
    if not val:
        return None
    digits = "".join(ch for ch in str(val) if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else None


def _detect_delimiter(sample: str) -> str:
    for delim in ("\t", ";", ","):
        if delim in sample:
            return delim
    return ","


def _upsert(conn: sqlite3.Connection, rows: Iterable[tuple]) -> int:
    sql = """
    INSERT OR REPLACE INTO records
        (dataset, record_id, title, year_from, year_to, place, body, page_url, reference_code, meta_json)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    cur = conn.executemany(sql, rows)
    conn.commit()
    return cur.rowcount


def ingest_rosenberg(conn: sqlite3.Connection, csv_path: Path) -> int:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        reader = csv.DictReader(fh, delimiter=_detect_delimiter(sample))
        batch = []
        for i, row in enumerate(reader, 1):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            name = norm.get("ortnamn") or norm.get("namn") or norm.get("title") or f"entry-{i}"
            county = norm.get("län") or norm.get("lan") or ""
            parish = norm.get("socken") or norm.get("församling") or ""
            desc = norm.get("text") or norm.get("beskrivning") or norm.get("artikel") or " ".join(norm.values())
            rec_id = norm.get("id") or f"rosenberg-{i}"
            place = ", ".join(p for p in (parish, county) if p)
            url = norm.get("url") or (
                "https://sok.riksarkivet.se/rosenberg?Ort=" + urllib.parse.quote(name)
            )
            batch.append((
                "rosenberg", rec_id, name, 1882, 1883, place, desc, url,
                f"Rosenberg (1882-83): {name}",
                json.dumps({"county": county, "parish": parish}, ensure_ascii=False),
            ))
    return _upsert(conn, batch)


def ingest_sbl(conn: sqlite3.Connection, csv_path: Path) -> int:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        reader = csv.DictReader(fh, delimiter=_detect_delimiter(sample))
        batch = []
        for i, row in enumerate(reader, 1):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            sbl_id = norm.get("sblid") or norm.get("id") or str(i)
            name = norm.get("namn") or norm.get("rubrik") or norm.get("title") or f"SBL {sbl_id}"
            y_from = _parse_year(norm.get("född") or norm.get("fodd") or norm.get("birth"))
            y_to = _parse_year(norm.get("död") or norm.get("dod") or norm.get("death"))
            body = "\n".join(
                p for p in (
                    norm.get("ingress") or norm.get("sammanfattning") or "",
                    norm.get("biografi") or norm.get("text") or "",
                    norm.get("källor") or norm.get("kallor") or "",
                ) if p
            ) or " ".join(norm.values())
            url = norm.get("url") or f"https://sok.riksarkivet.se/sbl/Presentation.aspx?id={sbl_id}"
            batch.append((
                "sbl", sbl_id, name, y_from, y_to, "", body, url, f"SBL:{sbl_id}",
                json.dumps({"author": norm.get("författare", "")}, ensure_ascii=False),
            ))
    return _upsert(conn, batch)


def ingest_skbl(conn: sqlite3.Connection, json_path: Path, max_birth_year: int = 1899) -> int:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    entries = data if isinstance(data, list) else data.get("entries", data.values())
    batch = []
    for idx, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("url") or entry.get("id") or idx).strip("/")
        name_obj = entry.get("name") or {}
        title = (
            f"{name_obj.get('firstname', '')} {name_obj.get('lastname', '')}".strip()
            if isinstance(name_obj, dict) else str(name_obj or slug)
        ) or slug
        lifespan = entry.get("lifespan") or {}
        y_from = _parse_year(str((lifespan.get("from") or {}).get("date") or ""))
        y_to = _parse_year(str((lifespan.get("to") or {}).get("date") or ""))
        if y_from and y_from > max_birth_year:
            continue
        article_sv = (entry.get("article") or {}).get("sv") or entry.get("article_sv") or ""
        subtitle = (entry.get("subtitle") or {}).get("sv") or ""
        body = f"{subtitle}\n{article_sv}".strip()
        url = f"https://skbl.se/sv/artikel/{urllib.parse.quote(slug, safe='')}"
        batch.append((
            "skbl", slug, title, y_from, y_to, "", body, url, f"SKBL:{slug}",
            json.dumps({"subtitle": subtitle}, ensure_ascii=False),
        ))
    return _upsert(conn, batch)


def ingest_sdhk(conn: sqlite3.Connection, csv_path: Path) -> int:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        reader = csv.DictReader(fh, delimiter=_detect_delimiter(sample))
        batch = []
        for i, row in enumerate(reader, 1):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            sdhk_nr = norm.get("sdhk") or norm.get("sdhk_nr") or norm.get("id") or str(i)
            date_str = norm.get("datering") or norm.get("datum") or ""
            year = _parse_year(date_str)
            place = norm.get("utfärdandeort") or norm.get("ort") or ""
            regest = norm.get("innehåll") or norm.get("regest") or ""
            full_text = norm.get("brevtext") or norm.get("text") or ""
            body = "\n".join(p for p in (date_str, regest, full_text) if p)
            url = f"https://sok.riksarkivet.se/sdhk?SDHK={urllib.parse.quote(sdhk_nr, safe='')}"
            batch.append((
                "sdhk", sdhk_nr, f"SDHK {sdhk_nr} ({date_str})".strip(),
                year, year, place, body, url, f"SDHK {sdhk_nr}",
                json.dumps({"language": norm.get("språk", "")}, ensure_ascii=False),
            ))
    return _upsert(conn, batch)


def ingest_swerik_tei(conn: sqlite3.Connection, tei_dir: Path, max_year: int = 1899) -> int:
    ns = {"tei": "http://www.tei-c.org/ns/1.0"}
    batch = []
    total = 0
    for xml_file in sorted(tei_dir.rglob("*.xml")):
        year = _parse_year(xml_file.stem)
        if year and year > max_year:
            continue
        try:
            tree = ET.parse(xml_file)
        except ET.ParseError:
            continue
        root = tree.getroot()
        doc_id = xml_file.stem
        title_el = root.find(".//tei:titleStmt/tei:title", ns)
        doc_title = (title_el.text or doc_id).strip() if title_el is not None else doc_id
        for idx, u in enumerate(root.findall(".//tei:u", ns), 1):
            who = u.attrib.get("who", "unknown")
            text = " ".join(" ".join(u.itertext()).split())
            if len(text) < 20:
                continue
            uid = u.attrib.get("{http://www.w3.org/XML/1998/namespace}id") or f"{doc_id}-{idx}"
            url = (
                f"https://github.com/swerik-project/the-swedish-parliament-corpus/"
                f"blob/main/corpus/protocols/{year}/{doc_id}.xml"
            )
            batch.append((
                "swerik", uid, f"{doc_title} [{who}]", year, year, "Stockholm",
                text, url, f"SWERIK:{doc_id}#{uid}",
                json.dumps({"who": who, "protocol": doc_id}, ensure_ascii=False),
            ))
            if len(batch) >= 2000:
                total += _upsert(conn, batch)
                batch.clear()
    if batch:
        total += _upsert(conn, batch)
    return total


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-dir", required=True, type=Path, help="Tools.valves.cache_dir")
    ap.add_argument("--rosenberg", type=Path)
    ap.add_argument("--sbl", type=Path)
    ap.add_argument("--skbl", type=Path)
    ap.add_argument("--sdhk", type=Path)
    ap.add_argument("--swerik-dir", type=Path)
    args = ap.parse_args()

    db_path = args.cache_dir / "registers" / "historical_registers.sqlite"
    conn = open_register_db(db_path)
    if args.rosenberg:
        print("rosenberg:", ingest_rosenberg(conn, args.rosenberg))
    if args.sbl:
        print("sbl:", ingest_sbl(conn, args.sbl))
    if args.skbl:
        print("skbl:", ingest_skbl(conn, args.skbl))
    if args.sdhk:
        print("sdhk:", ingest_sdhk(conn, args.sdhk))
    if args.swerik_dir:
        print("swerik:", ingest_swerik_tei(conn, args.swerik_dir))
    conn.execute("INSERT INTO records_fts(records_fts) VALUES('optimize')")
    conn.close()
    print(f"Wrote {db_path}")


if __name__ == "__main__":
    main()
