# datta.ir Crawler

Crawls the entire [datta.ir](https://datta.ir/) legal-document library
(~66,800 documents: laws, regulations, verdicts, precedents, judicial
sessions, opinions) and stores every document — **metadata + full text** —
as JSON.

The crawler uses the same JSON API the website's own frontend uses:

| Endpoint | What it returns |
|---|---|
| `GET /api/ui/documents?document_type=<نوع سند>&limit=N&offset=M` | Paginated listing: full metadata, empty article lists |
| `GET /api/ui/documents/<id>` | One complete document, **all articles with full text** in a single response |

## What you get per document

Each output record contains (among other fields):

| Field | Meaning |
|---|---|
| `type` / `document_type` / `document_subtype` | **نوع سند** — `قانون`, `مقرره`, `رأی`, `رویه قضایی`, `نشست قضائی`, `نظر`, `سایر` |
| `subject` | **موضوع** — primary topic label (e.g. `قراردادها`) |
| `topics` (`titleCodeItems`) | **موضوعات** — coded topics, e.g. `[{"code": 186, "title": "مدني"}]` |
| `text_topics_top` (`textCodeItemsTop`) | additional coded topics from the text |
| `title`, `status`, `latestStatus` | title and validity status |
| `approvedAt`, `updatedAt`, `officialGazetteDate` | dates |
| `backend.approval_authority`, `backend.source_url` | approving body and original source (e.g. qavanin.ir) |
| `articleCount`, `articles[]` | every ماده / بند / تبصره with `label`, `text`, `text_id`, `parent_id`, `unit_kind`, `toc_label`, `node_url`, `references`, … |
| `url` | canonical page on datta.ir |
| `fetched_at` | when the document was crawled |

## Run it in GitHub Actions (recommended)

Open **Actions → Crawl datta.ir → Run workflow**. Inputs:

| Input | Default | Meaning |
|---|---|---|
| `types` | *(all)* | نوع سند filter, comma-separated, e.g. `قانون,مقرره` |
| `shard_count` | `8` | parallel shards (each shard crawls a slice of the listing) |
| `workers` | `4` | parallel fetches per shard |
| `delay` | `0.4` | min seconds between HTTP requests |
| `limit` | `0` | smoke test: only the first N listing entries |
| `refresh` | off | re-fetch even up-to-date documents |

The workflow also runs **automatically every Monday 03:00 UTC** (incremental:
only new or changed documents are re-fetched).

Results:

* Each shard's data is uploaded as a workflow **artifact** (`shard-<i>`,
  90-day retention) containing `shard-<i>.jsonl` (one document per line),
  its manifest and its resume state.
* The `collect` job commits **`data/index/`** (metadata), **`data/state.json`**
  (resume state) and a size-limited subset of **`data/docs/`** for local use.
  A document in the resume state has been crawled, but that alone does not mean
  its text is available to the viewer.

> The full JSONL corpus is large (gigabytes), so it lives in artifacts
> rather than git. Download the artifacts from the run page, or run the
> crawler locally (below) for a permanent local copy.

## Browse Crawled Data (Web Explorer)

A full Persian RTL web explorer (`index.html` + `assets/`) is included for
browsing, filtering by **نوع سند** and **موضوعات**, full-text searching across
crawled articles, reading complete documents (`data/docs/*.json`), and
exporting filtered results to JSON/CSV. Each open document also has a CSV
button: it exports all articles as separate rows (regardless of search or
pagination), or offers a clearly labeled metadata/preview CSV if the
article payload is unavailable. CSV files include a UTF-8 BOM for Persian
text; import the `id` and `article_id` columns as text in spreadsheets to
preserve long identifiers.

Run the local explorer with:

```bash
python -m crawler.serve --port 8000
# then open http://localhost:8000
```

### Publish the full viewer to GitHub Pages

**Deploy explorer to GitHub Pages** builds the static site after crawls on
`main` and after app changes. The first build recovers text from retained crawl
artifacts (both `docs_new/` and JSONL shards) and the checked-in `data/docs/`.
It publishes compact, compressed packs under `data/viewer/` and marks only
indexed documents with a published payload as readable. The browser downloads
only the pack for the document being opened.

The `viewer-data` prerelease holds the latest pack snapshot outside Git so
future deployments do not depend on old artifacts being retained. Subsequent
builds merge new shards into that snapshot. If a document was crawled but both
its artifact and its snapshot copy are missing, use a targeted `refresh` crawl
for its type (or refresh the full corpus if needed), then redeploy.

To build the same static explorer locally with previously downloaded shards:

```bash
python -m crawler.publish --artifacts ./artifacts --site .cache/viewer
python -m http.server 8000 --directory .cache/viewer
```

Pass `--snapshot /path/to/viewer-docs-….zip` to reuse a release snapshot. The
static build supports metadata search and in-document text search; the local
`crawler.serve` text-search API searches the local `data/docs/` files.

## Run it locally

Python 3.10+, no third-party dependencies:

```bash
# smoke test: first 20 documents
python -m crawler.crawl --limit 20 --out data/smoke.jsonl

# only laws (نوع سند = قانون)
python -m crawler.crawl --types قانون --out data/laws.jsonl

# everything
python -m crawler.crawl --out data/all.jsonl

# one JSON file per document, in addition to JSONL
python -m crawler.crawl --per-doc --out data/all.jsonl
```

Useful flags: `--workers`, `--delay` (be polite — default 0.4 s),
`--shard i --shard-count N` (split the work across machines),
`--refresh` (ignore resume state), `--types قانون,مقرره`.

**Resume / incremental:** re-running the same command skips documents that
are already in the output/state and re-fetches only those whose `updatedAt`
changed in the listing.

## Tests

```bash
python -m unittest discover -s tests -v
node --test tests/test_reader_csv.cjs # Node.js 22+
```

## Layout

```
crawler/
  client.py    throttled HTTP client (retries, backoff, identifiable UA)
  api.py       datta.ir API wrapper (listing + detail)
  records.py   API payload → output record (نوع سند / موضوعات mapping)
  crawl.py     CLI: enumerate → fetch → write JSONL/manifest/state
  publish.py   merge viewer payloads and stage the static Pages site
tests/         unit tests with real API responses as fixtures
.github/workflows/crawl.yml   Actions workflow (manual + weekly schedule)
```

## Notes

* The crawler identifies itself with the User-Agent
  `datta-crawler/1.0 (+https://github.com/afdJASHQWDQ/datta)` and throttles
  requests. Note that datta.ir's `robots.txt` disallows `/api/` for
  crawlers; this tool exists for collecting the site's public data for
  research/reuse — run it responsibly.
* Document ids are either numeric (`12021850837713548188`) or
  `neshast:<uuid>` for judicial sessions; both are handled.
* Output is UTF-8 JSON/JSONL with Persian text preserved as-is.
