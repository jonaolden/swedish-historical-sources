# Swedish Historical Sources: LB, KB, Riksarkivet & Open APIs

An Open WebUI tool (`class Tools`, tool ID `litteraturbanken`) for searching,
reading, visually verifying and citing Swedish historical sources through
several public APIs in one namespaced interface.

- **Litteraturbanken:** full-text search, works/catalogue lookup, EPUB/TXT
  download into a persistent cache, offline local search, facsimile page
  images, person/authority lookup.
- **KB Digitalt / data.kb.se:** digitized literature, newspapers, manuscripts,
  maps, portraits and other collections; page-level OCR search, IIIF content
  search and page images.
- **Riksarkivet:** archive metadata, AI-transcribed handwritten documents,
  full-page ALTO XML transcriptions (`ra_get_page_text`) and IIIF page images
  with optional region cropping.
- **K-samsök / SOCH:** museum objects, historical photographs, buildings and
  heritage sites (`ksamsok_search`).
- **ISOF:** Ortnamnsregistret place-name index cards with scanned card images
  and Sägenkartan folklore records (`isof_search`).
- **Riksdagen open data:** parliamentary protocols, motions, propositions and
  inquiries with optional plain-text reading (`riksdagen_search`).
- **Språkbanken Text:** historical dictionaries (Karp) and historical corpora
  (Korp), always with SAOB/Runeberg link-outs (`lexicon_lookup`).
- **Cross-archive authority lookup and federated search:** `resolve_person`
  combines LB, Libris XL and Wikidata; `search_all` fans out concurrently.
- **Public scans:** `fetch_scan_image` downloads allowlisted public scan
  images (Internet Archive, Projekt Runeberg, KB, Riksarkivet, etc.) with a
  12 MB cap, redirect host validation and inline `data_uri` output.

The module is pure Python standard library (Pydantic is optional, used for the
`Valves` model when available) and is designed to stay small enough for a
low-memory host.

## Project layout

The source is modular for development, then bundled into one file for
Open WebUI (which stores and executes a tool as a single Python source string):

```text
swedish_historical_sources/
  common.py           # Valves, async HTTP/rate-limit/cache/IIIF/spelling helpers (CommonMixin)
  litteraturbanken.py # LB search, downloads, images, authority (LitteraturbankenMixin)
  kb.py               # KB Digitalt search/content/images (KBMixin)
  riksarkivet.py      # Riksarkivet search/ALTO/images (RiksarkivetMixin)
  citations.py        # Source-tagged ledger, export + exclude_cited filtering (CitationMixin)
  authority.py        # Libris XL + Wikidata authority helpers (AuthorityMixin)
  ksamsok.py          # K-samsök / SOCH (KSamsokMixin)
  isof.py             # Ortnamnsregistret + Sägenkartan (ISOFMixin)
  riksdagen.py        # Riksdagen open data (RiksdagenMixin)
  sprakbanken.py      # Karp lexicons + Korp corpora (SprakbankenMixin)
  tools.py            # Orchestration: class Tools combines the mixins + search_all
  __init__.py         # Exports Tools
build.py              # Bundles the package into a standalone Open WebUI file
dist/
  swedish_historical_sources.py  # Generated single-file tool, compatible with Open WebUI
tests/
  fixtures/                       # ALTO / ISOF sample payloads
  test_citation_filter.py
  test_iiif_and_alto.py
  test_modular_bundle.py
  test_new_sources.py
  test_spelling_and_cache.py
```

Open WebUI calls `exec()` on the tool content and expects a top-level `Tools`
class; it cannot import sibling package files from the tool store. `build.py`
therefore strips relative imports, collects standard-library imports and
concatenates the modules in dependency order. The generated `dist` file keeps
the same `Tools` class (inheriting the public async methods from the mixins),
so Open WebUI's spec generation and tool calls work unchanged.

## Methods

Public methods on `Tools`:

| Area | Methods |
| --- | --- |
| Litteraturbanken | `search`, `query_string`, `search_by_date`, `get_work_info`, `list_works`, `fetch_work`, `fetch_many`, `list_cached`, `read_cached`, `local_search`, `get_page_image`, `resolve_person`, `get_author`, `probe` |
| KB Digitalt | `kb_search`, `kb_search_content`, `kb_get_page_image` |
| Riksarkivet | `ra_search`, `ra_get_page_image`, `ra_get_page_text` |
| K-samsök / SOCH | `ksamsok_search` |
| ISOF | `isof_search` |
| Riksdagen | `riksdagen_search` |
| Språkbanken | `lexicon_lookup` |
| Federated search | `search_all` |
| Public scans | `fetch_scan_image` (allowlisted archive.org, runeberg.org, kb.se, riksarkivet.se, etc.) |
| Citations | `record_citation`, `list_citations`, `export_citations` |

All source-specific results include a `source` tag (`litteraturbanken`, `kb`,
`riksarkivet`, `ksamsok`, `isof`, `riksdagen` or `sprakbanken`), clickable
`page_url`/`markdown_link` fields, and page-image helpers return inline chat
images plus Markdown image links. KB and Riksarkivet image helpers accept a
`region` (IIIF crop) and `padding`; Riksarkivet ALTO lines from
`ra_get_page_text(include_lines=True)` carry `xywh` strings that can be passed
directly as `region` to `ra_get_page_image`.

## Citation ledger and `exclude_cited`

`record_citation()` appends verified quotations to `citations.jsonl` in the
configured cache directory. Entries are tagged with `source` so APIs are not
confused; old entries without a source tag are treated as Litteraturbanken.
Duplicate `(source, work_id, page, quote, status)` records are not appended
twice. Optional fields:

- `status="cited"` (default) or `"dismissed"` — dismissed pages are known
  false positives/namesakes: `exclude_cited=True` skips them, but
  `list_citations()` and `export_citations()` omit them from bibliographies.
- `topic="project-name"` — scopes `exclude_cited` via `_cited_index(topic=...)`
  / search `topic=` so parallel research tracks do not hide each other's pages.
- `reference_code="..."` — Riksarkivet Källhänvisning, Alvin URN:NBN,
  K-samsök URI, Riksdagen dok_id, etc.

`list_citations(source=..., work_id=..., status="cited"|"all"|"dismissed")`
reads the ledger back; LB entries missing links are enriched when possible.
`export_citations(fmt="markdown"|"bibtex"|"csl", source=..., topic=...)`
exports only cited entries.

The search methods accept an optional filter:

```python
await t.search("Oldenburg", exclude_cited=True)
await t.kb_search("Oldenburg", level="page", exclude_cited=True)
await t.ra_search(transcribed_text="Gulddragaren", exclude_cited=True)
await t.search_all("Oldenburg", sources=["lb", "kb", "ra"], exclude_cited=True)
```

When `exclude_cited=True`:

- The citation ledger (across chats, or scoped to a `topic`) is read.
- Results are filtered **by page**, using each source's page identity:
  - LB: `work_id` + `/sida/<page>/` token (or page label fallback)
  - KB: `package + part + page` from the page URL (or `package + page` when
    the ledger entry has no part); applies to `level="page"` only
  - Riksarkivet: viewer page token such as `A0068663_00018`, including pages
    inside snippets; metadata-only results can match an exact cited `page_url`
  - Newer sources (`ksamsok`, `isof`, `riksdagen`, ...): generic `work_id` +
    normalized `page_url` keys in `generic_keys`, implemented per source.
- Extra API results are scanned to fill `limit`; raw totals remain unchanged
  and `has_more`/`next_offset` keep referring to raw API offsets.
- Output includes `exclude_cited: true`, `excluded_cited` (cited pages
  removed), plus `excluded_cited_works` (LB) or `excluded_cited_records` (RA)
  when applicable.

`exclude_cited` defaults to `False`, preserving normal search behaviour. Only
pages recorded with `record_citation()` are filtered; pages merely viewed in
earlier search results are not in the ledger.

## Source coverage notes

- **KB newspapers:** the open search API covers digitized newspapers
  1645–1876. Newspapers from 1877 to about 1926 are available page by page on
  `tidningar.kb.se` but not through the open API; later material is
  restricted. KB searches for later dates include a `tidningar.kb.se`
  search link-out.
- **Riksarkivet:** the API is beta and open material is generally older than
  110 years and GDPR-reviewed. `transcribed_text` automatically forces
  `only_digitised_materials=true`. Transcriptions are AI/HTR output and can
  contain errors.
- **OCR:** KB OCR and LB text can misread historical spelling and fraktur.
  Verify quotations on the page image with `kb_get_page_image()` /
  `ra_get_page_image()` / `get_page_image()` before recording a citation.

## Configuration

`Tools.valves` exposes:

- `base_url` — Litteraturbanken API base URL
- `site_url` — Litteraturbanken site URL
- `cache_dir` — persistent cache; inside Open WebUI this defaults to
  `/app/backend/data/lb_cache` when `/app/backend/data` exists, otherwise
  `./lb_cache`
- `timeout_s` — HTTP timeout in seconds
- `user_agent` — outgoing User-Agent header
- `max_cache_mb` — image cache budget in MB (default 500; oldest page JPEGs are pruned, citations/metadata are never pruned)
- `ra_min_interval_s` — per-host minimum interval for Riksarkivet requests (default 1.05 s, ≤1 req/s etiquette)
- `default_min_interval_s` — gentle burst smoothing for other hosts (default 0.20 s)
- `max_retries` — retries on HTTP 429/503 with Retry-After/exponential backoff (default 2)

Requests are non-blocking (`asyncio.to_thread`) with per-host locks and rate
limits. Shared helpers also provide `expand_spelling=True` historical Swedish
orthography expansion for KB/Riksarkivet single-term searches and safe
filename IDs for cache paths.

The cache stores downloaded LB texts/metadata, KB and Riksarkivet page images,
KB/RA manifest and ALTO caches, Korp corpus selection, and `citations.jsonl`.
Treat the cache as personal research data and do not commit it to git.

## Installing in Open WebUI

Run `python3 build.py` first, then deploy the generated
`dist/swedish_historical_sources.py` (do not paste the package files or edit
the dist file directly). The tool is stored in Open WebUI's tool table (in
this deployment `/app/backend/data/webui.db`, tool ID `litteraturbanken`).
Update the tool's `content` with the dist file, regenerate function specs from
`Tools`, update the tool metadata/name/description, and restart Open WebUI.
Existing chats may cache old specs; use a new chat or refresh the browser.

For base models (which have no stored `meta.toolIds`), a manually toggled tool
selection can be lost on page reload. Attach the tool persistently by setting
the model's `toolIds` (custom model) or Open WebUI's global
`models.default_metadata` config to include `litteraturbanken`.

For local development, the package can be imported directly:

```python
from swedish_historical_sources import Tools
```

## Development

```bash
python3 build.py
python3 -m py_compile build.py swedish_historical_sources/*.py tests/*.py
python3 -m unittest discover -s tests -v
```

`tests/test_modular_bundle.py` checks that `dist/swedish_historical_sources.py`
is up to date and exposes the same 29 async public methods as the package. The
unit tests use synthetic citation ledgers and recorded fixtures and do not
require network access.
