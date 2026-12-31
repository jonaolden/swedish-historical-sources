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
  registers.py        # Local SQLite FTS5 registers (RegistersMixin)
  manuscripts.py      # Manuscripta.se TEI + Alvin OAI-PMH (ManuscriptsMixin)
  runeberg.py         # Projekt Runeberg reference works (RunebergMixin)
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
| Registers (local) | `registers_search` |
| Manuscripts | `manuscripta_search`, `alvin_get_record` |
| Projekt Runeberg | `runeberg_search` |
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

## Two-stage search (token-efficient triage)

Search methods accept `detail='summary'` or `detail='full'` (aliases such as
`compact`, `meta`, `brief` and `triage` map to `summary`). `detail='summary'`
returns compact metadata cards with source/IDs, title, author, year/date,
place, reference_code, match_count/matched_pages and one `page_url`, dropping
snippets, highlight coordinates, full XML, OCR text and repeated notes.
`detail='full'` preserves the complete response. `exclude_cited` filtering
always runs before compaction so page-level filtering still sees snippets.

The `default_search_detail` valve defaults to `'full'` (existing behaviour);
set it to `'summary'` in Open WebUI's Valve UI to triage all individual
searches. `search_all()` defaults to `detail='summary'` and, in summary mode,
asks KB for `level='work'` so one publication does not consume all KB slots.
Stage-2 drill-downs use targeted lookups:

- **Litteraturbanken:** `search(q, work_ids='<work_id>', detail='full')` or
  `fetch_work('<work_id>')`.
- **KB Digitalt:** `kb_search_content('<package_id>', q)` and
  `kb_get_page_image('<package_id>', page)`.
- **Riksarkivet:** `ra_get_page_text('<iiif_manifest>', '<page_id>')` and
  `ra_get_page_image('<iiif_manifest>', page)`.
- **ISOF:** `isof_search(place_id=<id>)` fetches scanned index cards for one
  place; `detail='full'` returns full folklore texts.
- **Registers:** `registers_search(record_id='<dataset:id>')` reads one record body.
- **Riksdagen:** `riksdagen_search(dok_id='<dok_id>')` reads one document text.
- **Runeberg:** `runeberg_search(volume='<work_id>', page='<page>')` reads OCR text.
- **K-samsök:** `ksamsok_search('', object_id='<work_id>')` fetches relations.

Recommended Open WebUI custom-model system prompt:

> Start broad research with `search_all(..., detail='summary')` or individual
> searches with `detail='summary'`. Review titles, years, and match counts
> first, then drill down only into the most relevant `work_id` / `package_id` /
> `iiif_manifest` / `dok_id` / `place_id` records. Use `detail='full'` or
> targeted ID lookups only for the 1-3 most relevant works.

## Detailed method reference

- **`search(q, ...)`** searches Litteraturbanken works and returns snippets with
  printed page labels, `page_url` and `markdown_link`. Filters: `limit`,
  `offset`, `authors`, `about_authors`, `work_ids`, `prefix`, `suffix`,
  `word_form_only`, `modernized`, `proofread`, `include_modernized`,
  `fragments` (1-20) and `exclude_cited`. In summary mode it requests up to 10
  fragments internally so `match_count` and `matched_pages` stay informative.
- **`query_string(q, ...)`** forwards Lucene syntax (`Officerare~2`, `Fried*`,
  `"Wier Vier"~3`, `AND`/`OR`, field-scoped queries) and returns work metadata
  only; download with `fetch_work()` and read with `read_cached()` /
  `local_search()`. `search_by_date(year_from, year_to)` uses an Elasticsearch
  range query on `sort_date.plain`.
- **`kb_search(q, ...)`** covers KB Digitalt literature, collections and open
  newspapers 1645-1876 (newspapers 1877 to about 1926 are on tidningar.kb.se but
  not in the open search API; younger material is restricted). Key arguments:
  `level='page'|'work'`, `media` genre aliases, `publication`, `field`,
  `from_date`/`to_date` (YYYY or ISO), `sort`, `limit`/`offset`, `snippets`
  (1-10; forced to 1 in summary), `exclude_cited`, `expand_spelling`, and
  `preset='riksdagstryck'` (or `riksdagstryck:borgare`/`:prast`) for
  Riksdagstrycket 1521-1899. Every hit carries `source='kb'`, `package_id`,
  `page_url`/`markdown_link`, image fields and OCR snippets; verify OCR on the
  page image before citing. `kb_search_content(package_id, q)` returns exact
  matches with `xywh` coordinates; `kb_get_page_image(package_id, page,
  part=1, width=200-2000, image_service_id=..., region=..., padding=...)`
  accepts a `xywh` string or `[ulx,uly,lrx,lry]` region and returns an inline
  `data_uri`, `image_markdown` and page links.
- **`ra_search(...)`** searches Riksarkivet metadata (`text`, `name`, `place`)
  or AI-transcribed handwriting (`transcribed_text`, which forces
  `only_digitised_materials=true`). Arguments include `from_year`/`to_year`,
  `only_digitised`, `object_type` (`Record`, `RecordSet`, `Agent`, `Register`,
  `Topography`, ...), `sort`, `limit`/`offset`, `max_snippets` (1-10),
  `exclude_cited` and `expand_spelling`. Open material is generally older than
  110 years; the API is beta and transcriptions are automatic and error-prone.
  `ra_get_page_text(manifest_url, page, include_lines=True)` parses ALTO XML
  into full page text plus optional `{text, xywh}` lines; pass a line's `xywh`
  or a highlight `[ulx,uly,lrx,lry]` as `region` to `ra_get_page_image()`
  (`width` 200-2000, `padding`). Inline images are already attached via
  `data_uri`; 403 errors still include viewer link and rights metadata.
- **`isof_search(q='', dataset='placenames'|'folklore', ...)`** queries
  Ortnamnsregistret place names (~3.7M scanned index cards) or Sägenkartan
  folklore. Placenames accept a `parish` filter and normally enrich hits with
  basis/index cards; `place_id=<id>` fetches those cards directly in Stage 2.
  Folklore returns full text, places with coordinates, year and record links.
  Both are open JSON under CC BY; verify scanned card readings on `page_url`.
- **`lexicon_lookup(term, mode='lexicon'|'corpus', ...)`** uses Karp for
  historical dictionaries (Dalin, Swedberg, Schlyter, Hellqvist, Söderwall)
  and Korp for corpora with `preset='kubhist2'` (17th-19th c. newspapers),
  `preset='kubhist2_stockholm'` or `preset='fsv'` (1200s-1526), optionally
  filtered by `from_year`/`to_year`, `limit`, `exclude_cited` and `topic`.
  Summary mode caps Korp KWIC retrieval at 5 hits and returns `corpora_count`
  plus non-zero `corpus_hits` instead of the full corpora list; Karp entries keep
  a <=140-character `definition` gloss and drop the raw XML.
- **`registers_search(q='', datasets=..., from_year=..., to_year=1899,
  place=..., limit=..., offset=..., exclude_cited=..., detail=...,
  record_id=...)`** runs SQLite FTS5 over ingested `sdhk` (medieval charters
  pre-1540), `sbl`, `skbl`, `rosenberg` (1882-83) and `swerik` (1867-1899)
  protocols. Summary mode adds `counts_by_dataset`; pass
  `record_id='sbl:10735'` (with no query) to read one full record body.
- **`runeberg_search(q='', works=..., volume=..., page=..., ...)`** searches
  cached `Articles.lst` headwords across `sbh`, `hgsl`, `rosenberg` (default)
  or `nf1` and `statskal_1881`; pass `volume` and `page` without `q` to read
  one OCR page.
- **`riksdagen_search(q='', doktyp=..., from_date=..., to_date=...,
  include_text=False, dok_id=..., ...)`** searches parliamentary documents;
  `doktyp` accepts `prot`, `mot`, `prop`, `sou`, `sfs`, etc. Pass `dok_id`
  alone to read one plain-text document.
- **`ksamsok_search(q, place=..., item_type=..., has_image=..., bbox_wgs84=...,
  limit=1-500, offset=..., object_id=..., relation=..., ...)`** queries
  K-samsök/SOCH; pass `object_id` and `relation` (default `isVisualizedBy`) to
  fetch relations instead of searching.
- **`manuscripta_search(q, repository=..., detail=...)`** searches the cached
  Manuscripta.se TEI catalog (shelfmarks, dates, summaries, TEI XML and IIIF
  manifests); `alvin_get_record(alvin_id)` resolves an Alvin record via OAI-PMH.
- **`fetch_scan_image(url, alt=..., return_base64=True)`** downloads public
  scans only from allowlisted hosts (`archive.org`, `archivelab.org`,
  `runeberg.org`, `kb.se`, `riksarkivet.se`, `litteraturbanken.se`,
  `kulturarvsdata.se`, `isof.se`, `manuscripta.se`, `alvin-portal.org`), caps
  at 12 MB and validates redirects. The image is attached inline via
  `data_uri`; embed `image_markdown` in the reply and do not pass `image_url` to
  `display_file`.
- **`search_all(q, sources=..., from_year=..., to_year=...,
  limit_per_source=5, exclude_cited=False, detail='summary')`** fans out
  concurrently and returns per-source results, preserving failures inline.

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
- `default_search_detail` — `'full'` (default) or `'summary'` for individual
  search methods; `search_all` always defaults to `'summary'`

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
is up to date and exposes the same 33 async public methods as the package. The
unit tests use synthetic citation ledgers and recorded fixtures and do not
require network access.
