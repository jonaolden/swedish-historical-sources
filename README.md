# Swedish Historical Sources: LB, KB & Riksarkivet

An Open WebUI tool (`class Tools`, tool ID `litteraturbanken`) for searching,
reading, visually verifying and citing Swedish historical sources through
three public APIs in one namespaced interface.

- **Litteraturbanken:** full-text search, works/catalogue lookup, EPUB/TXT
  download into a persistent cache, offline local search, facsimile page
  images, person/authority lookup.
- **KB Digitalt / data.kb.se:** digitized literature, newspapers, manuscripts,
  maps, portraits and other collections; page-level OCR search, IIIF content
  search and page images.
- **Riksarkivet:** archive metadata, AI-transcribed handwritten documents and
  IIIF page images with ALTO links.

The module is pure Python standard library (Pydantic is optional, used for the
`Valves` model when available) and is designed to stay small enough for a
low-memory host.

## Project layout

The source is modular for development, then bundled into one file for
Open WebUI (which stores and executes a tool as a single Python source string):

```text
swedish_historical_sources/
  common.py           # Valves, shared HTTP/cache/text/link helpers (CommonMixin)
  litteraturbanken.py # LB search, downloads, images, authority (LitteraturbankenMixin)
  kb.py               # KB Digitalt search/content/images (KBMixin)
  riksarkivet.py      # Riksarkivet search/transcriptions/images (RiksarkivetMixin)
  citations.py        # Source-tagged ledger + exclude_cited filtering (CitationMixin)
  tools.py            # Orchestration: class Tools combines the mixins
  __init__.py         # Exports Tools
build.py              # Bundles the package into a standalone Open WebUI file
dist/
  swedish_historical_sources.py  # Generated single-file tool, compatible with Open WebUI
tests/
  test_citation_filter.py
  test_modular_bundle.py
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
| Riksarkivet | `ra_search`, `ra_get_page_image` |
| Citations | `record_citation`, `list_citations` |

All source-specific results include a `source` tag (`litteraturbanken`, `kb`
or `riksarkivet`), clickable `page_url`/`markdown_link` fields, and page-image
helpers return inline chat images plus Markdown image links.

## Citation ledger and `exclude_cited`

`record_citation()` appends verified quotations to `citations.jsonl` in the
configured cache directory. Entries are tagged with `source` so the three APIs
are not confused. Old entries without a source tag are treated as
Litteraturbanken.

`list_citations(source=..., work_id=...)` reads the ledger back; LB entries
missing links are enriched when possible.

The three search methods accept an optional filter:

```python
await t.search("Oldenburg", exclude_cited=True)
await t.kb_search("Oldenburg", level="page", exclude_cited=True)
await t.ra_search(transcribed_text="Gulddragaren", exclude_cited=True)
```

When `exclude_cited=True`:

- The **whole citation ledger** (across chats) is read.
- Results are filtered **by page**, using each source's page identity:
  - LB: `work_id` + `/sida/<page>/` token (or page label fallback)
  - KB: `package + part + page` from the page URL (or `package + page` when
    the ledger entry has no part); applies to `level="page"` only
  - Riksarkivet: viewer page token such as `A0068663_00018`, including pages
    inside snippets; metadata-only results can match an exact cited `page_url`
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

The cache stores downloaded LB texts/metadata, KB and Riksarkivet page images,
Riksarkivet manifest indexes and `citations.jsonl`. Treat the cache as
personal research data and do not commit it to git.

## Installing in Open WebUI

Run `python3 build.py` first, then deploy the generated
`dist/swedish_historical_sources.py` (do not paste the package files or edit
the dist file directly). The tool is stored in Open WebUI's tool table (in
this deployment `/app/backend/data/webui.db`, tool ID `litteraturbanken`).
Update the tool's `content` with the dist file, regenerate function specs from
`Tools`, update the tool metadata/name/description, and restart Open WebUI.
Existing chats may cache old specs; use a new chat or refresh the browser.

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
is up to date and exposes the same 21 async public methods as the package. The
unit tests use synthetic citation ledgers and do not require network access.
