#!/usr/bin/env python3
"""Crawl datta.ir and write every document (metadata + full text) to disk.

Usage examples
--------------
Crawl everything (all types, all shards on one machine)::

    python -m crawler.crawl --out data/shards/all.jsonl

Crawl only laws, with 4 workers::

    python -m crawler.crawl --types قانون --workers 4 --out data/laws.jsonl

Shard the work across N machines (used by the GitHub Actions workflow);
shard *i* handles listing offsets ``[i*total/N, (i+1)*total/N)``::

    python -m crawler.crawl --shard 3 --shard-count 8 --out data/shards/shard-3.jsonl

Resume / incremental behaviour
------------------------------
* Already-crawled ids are skipped (state file + ids already present in the
  output file). Re-running the same command only fetches what is new.
* If the listing reports a newer ``updatedAt`` than the state file, the
  document is re-fetched. ``--refresh`` forces re-fetching everything.

Output
------
* ``--out`` — JSONL file, one document per line (default, appendable).
* ``--per-doc`` — additionally write ``<out-dir>/documents/<id>.json`` files.
* ``--manifest`` — JSON index of the documents written in this run.
* ``--state`` — JSON resume state ``{id: updatedAt}``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .api import DOCUMENT_TYPES, DattaAPI
from .client import HttpClient, HttpError
from .records import build_record, manifest_entry

PAGE_SIZE = 100  # listing page size (the API accepts at least 100)


# ----------------------------------------------------------------------
# state / resume helpers
# ----------------------------------------------------------------------
def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}
    return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def ids_in_jsonl(path: Path) -> set[str]:
    """Ids already present in an existing JSONL output (for resume)."""
    found: set[str] = set()
    if not path.exists():
        return found
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                found.add(json.loads(line)["id"])
            except (ValueError, KeyError):
                continue
    return found


# ----------------------------------------------------------------------
# listing / sharding
# ----------------------------------------------------------------------
def shard_range(total: int, shard: int, shard_count: int) -> tuple[int, int]:
    return total * shard // shard_count, total * (shard + 1) // shard_count


def iter_listing(api: DattaAPI, document_type: str | None, start: int, end: int):
    """Yield listing items for offsets ``[start, end)`` of one listing."""
    offset = start
    while offset < end:
        page = api.list_documents(
            document_type=document_type,
            limit=min(PAGE_SIZE, end - offset),
            offset=offset,
        )
        docs = page.get("documents") or []
        if not docs:
            break
        yield from docs
        offset += len(docs)


def collect_work_items(api: DattaAPI, types: list[str | None], shard: int, shard_count: int):
    """Return ``(listing_items, total_in_shard)`` for this shard."""
    items: list[dict] = []
    total_in_shard = 0
    for doc_type in types:
        total = api.total_count(doc_type)
        start, end = shard_range(total, shard, shard_count)
        if end <= start:
            continue
        print(f"  type={doc_type or 'ALL'} total={total} shard range=[{start},{end})", flush=True)
        items.extend(iter_listing(api, doc_type, start, end))
        total_in_shard += end - start
    return items, total_in_shard


# ----------------------------------------------------------------------
# main crawl
# ----------------------------------------------------------------------
def crawl(args) -> int:
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest) if args.manifest else out_path.with_suffix(".manifest.json")
    state_path = Path(args.state) if args.state else out_path.with_suffix(".state.json")

    client = HttpClient(delay=args.delay, timeout=args.timeout, retries=args.retries)
    api = DattaAPI(client)

    types: list[str | None] = [None] if not args.types else [t.strip() for t in args.types.split(",") if t.strip()]
    if args.limit is not None:
        types = [None]

    state = load_state(state_path)
    done_ids = set(state) | ids_in_jsonl(out_path)
    print(f"resume: {len(done_ids)} ids already crawled", flush=True)

    print("enumerating listing ...", flush=True)
    t0 = time.time()
    if args.limit is not None:
        listing = list(iter_listing(api, None, 0, args.limit))
        total_in_shard = len(listing)
    else:
        listing, total_in_shard = collect_work_items(api, types, args.shard, args.shard_count)
    print(f"listing: {len(listing)} docs in shard ({time.time() - t0:.1f}s)", flush=True)

    # Decide what still needs fetching.
    todo: list[dict] = []
    skipped = 0
    for item in listing:
        doc_id = item["id"]
        if doc_id in done_ids and not args.refresh:
            # Re-fetch only when the listing shows a newer updatedAt.
            if state.get(doc_id) == item.get("updatedAt"):
                skipped += 1
                continue
        todo.append(item)
    print(f"to fetch: {len(todo)} (skipped {skipped} up-to-date)", flush=True)

    manifest: list[dict] = []
    fetched = failed = 0
    per_doc_dir = out_path.parent / "documents" if args.per_doc else None
    if per_doc_dir:
        per_doc_dir.mkdir(parents=True, exist_ok=True)

    def fetch(item: dict) -> tuple[dict, dict | None]:
        document = api.get_document(item["id"])
        return item, build_record(item, document)

    with out_path.open("a", encoding="utf-8") as out_fh:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(fetch, item): item for item in todo}
            for i, fut in enumerate(as_completed(futures), 1):
                item = futures[fut]
                try:
                    _, record = fut.result()
                except (HttpError, KeyError, ValueError) as exc:
                    failed += 1
                    print(f"  !! {item['id']}: {exc}", flush=True)
                    continue
                out_fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                out_fh.flush()
                if per_doc_dir:
                    safe = record["id"].replace("/", "_").replace(":", "_")
                    (per_doc_dir / f"{safe}.json").write_text(
                        json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
                    )
                state[record["id"]] = record.get("updatedAt")
                manifest.append(manifest_entry(record))
                fetched += 1
                if i % 500 == 0:
                    save_state(state_path, state)
                    print(f"  {i}/{len(todo)} fetched, {failed} failed, {client.request_count} requests", flush=True)

    save_state(state_path, state)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"done: {fetched} fetched, {failed} failed, {skipped} skipped, "
        f"{client.request_count} HTTP requests in {time.time() - t0:.1f}s",
        flush=True,
    )
    return 0 if failed == 0 else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Crawl datta.ir documents (metadata + full text).")
    p.add_argument("--out", default="data/shards/all.jsonl", help="JSONL output file")
    p.add_argument("--manifest", default=None, help="manifest JSON path (default: <out>.manifest.json)")
    p.add_argument("--state", default=None, help="resume state path (default: <out>.state.json)")
    p.add_argument("--types", default=None, help="comma-separated نوع سند filter, e.g. 'قانون,مقرره'")
    p.add_argument("--limit", type=int, default=None, help="only crawl the first N listing entries (smoke test)")
    p.add_argument("--shard", type=int, default=0, help="this shard index (0-based)")
    p.add_argument("--shard-count", type=int, default=1, help="total number of shards")
    p.add_argument("--workers", type=int, default=4, help="parallel detail fetches")
    p.add_argument("--delay", type=float, default=0.4, help="min seconds between HTTP requests")
    p.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout in seconds")
    p.add_argument("--retries", type=int, default=4, help="retries per request")
    p.add_argument("--refresh", action="store_true", help="re-fetch even up-to-date documents")
    p.add_argument("--per-doc", action="store_true", help="also write one JSON file per document")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.shard < 0 or args.shard >= args.shard_count:
        print("--shard must be in [0, --shard-count)", file=sys.stderr)
        return 2
    if args.types:
        unknown = set(args.types.split(",")) - set(DOCUMENT_TYPES)
        if unknown:
            print(f"warning: unknown document types: {sorted(unknown)}", file=sys.stderr)
    return crawl(args)


if __name__ == "__main__":
    raise SystemExit(main())
