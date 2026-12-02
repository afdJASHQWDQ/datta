#!/usr/bin/env python3
"""Crawl datta.ir and write every document (metadata + full text) to disk.

Usage examples
--------------
Crawl everything (all types, all shards on one machine)::

    python -m crawler.crawl --out data/shards/all.jsonl

Crawl only laws, with 4 workers::

    python -m crawler.crawl --types قانون --workers 4 --out data/laws.jsonl

Crawl a balanced multi-type batch (e.g. 45 docs of every نوع سند) and emit
compact per-document JSONs for the web viewer::

    python -m crawler.crawl --limit-per-type 45 --sample-spread --docs-dir data/docs

Shard the work across N machines (used by the GitHub Actions workflow);
shard *i* handles listing offsets ``[i*total/N, (i+1)*total/N)``::

    python -m crawler.crawl --shard 3 --shard-count 8 --out data/shards/shard-3.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .api import DOCUMENT_TYPES, DattaAPI
from .client import HttpClient, HttpError
from .records import build_record, manifest_entry, safe_doc_id, utcnow_iso, viewer_doc_payload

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


def sample_type_listing(
    api: DattaAPI,
     doc_type: str,
    per_type: int,
    spread: bool,
) -> list[dict]:
    """Fetch up to ``per_type`` listing items for ``doc_type``."""
    total = api.total_count(doc_type)
    if total <= 0 or per_type <= 0:
        return []
    target = min(total, per_type)
    if not spread or total <= target * 2:
        return list(iter_listing(api, doc_type, 0, target))

    # Sample across 3 evenly-spaced slices (front, middle, tail) so the
    # crawled batch spans different subjects, authorities, and eras.
    slices = 3
    base_chunk = target // slices
    remainder = target % slices
    seen: dict[str, dict] = {}
    for idx in range(slices):
        want = base_chunk + (1 if idx < remainder else 0)
        if want <= 0:
            continue
        max_start = max(0, total - want)
        start = (max_start * idx) // max(1, slices - 1) if slices > 1 else 0
        for item in iter_listing(api, doc_type, start, start + want):
            seen.setdefault(item["id"], item)
    return list(seen.values())[:target]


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

    if args.counts_out and args.shard == 0:
        try:
            counts = api.counts_by_type()
            counts_payload = {
                "total": sum(counts.values()),
                "counts_by_type": counts,
                "fetched_at": utcnow_iso(),
            }
            counts_path = Path(args.counts_out)
            counts_path.parent.mkdir(parents=True, exist_ok=True)
            counts_path.write_text(
                json.dumps(counts_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except HttpError as exc:
            print(f"warning: could not fetch counts_by_type: {exc}", flush=True)

    explicit_types = [t.strip() for t in (args.types or "").split(",") if t.strip()]
    types: list[str | None] = explicit_types if explicit_types else [None]

    state = load_state(state_path)
    done_ids = set(state) | ids_in_jsonl(out_path)
    print(f"resume: {len(done_ids)} ids already crawled", flush=True)

    print("enumerating listing ...", flush=True)
    t0 = time.time()
    limit_per_type = getattr(args, "limit_per_type", None)
    sample_spread = getattr(args, "sample_spread", False)

    if limit_per_type is not None and limit_per_type > 0:
        target_types = explicit_types if explicit_types else list(DOCUMENT_TYPES)
        # Partition per-type items across shards cleanly.
        listing = []
        for doc_type in target_types:
            if args.shard_count >= len(target_types):
                # Assign types to shards round-robin first when shards >= types
                pass
            type_items = sample_type_listing(api, doc_type, limit_per_type, sample_spread)
            s_start, s_end = shard_range(len(type_items), args.shard, args.shard_count)
            if s_end > s_start:
                print(
                    f"  type={doc_type} sampled={len(type_items)} shard slice=[{s_start},{s_end})",
                    flush=True,
                )
                listing.extend(type_items[s_start:s_end])
        total_in_shard = len(listing)
    elif args.limit is not None:
        s_start, s_end = shard_range(args.limit, args.shard, args.shard_count)
        doc_type = explicit_types[0] if len(explicit_types) == 1 else None
        listing = list(iter_listing(api, doc_type, s_start, s_end)) if s_end > s_start else []
        total_in_shard = len(listing)
    else:
        listing, total_in_shard = collect_work_items(api, types, args.shard, args.shard_count)
    print(f"listing: {len(listing)} docs in shard ({time.time() - t0:.1f}s)", flush=True)

    # Deduplicate listing items while preserving order.
    deduped_listing: list[dict] = []
    seen_listing_ids: set[str] = set()
    for item in listing:
        if item["id"] not in seen_listing_ids:
            seen_listing_ids.add(item["id"])
            deduped_listing.append(item)
    listing = deduped_listing

    # Decide what still needs fetching.
    todo: list[dict] = []
    skipped = 0
    docs_dir = Path(args.docs_dir) if getattr(args, "docs_dir", None) else None
    if docs_dir:
        docs_dir.mkdir(parents=True, exist_ok=True)

    for item in listing:
        doc_id = item["id"]
        if doc_id in done_ids and not args.refresh:
            # Also re-fetch if --docs-dir is requested and this doc's viewer file is missing.
            doc_file_ok = True
            safe_name = f"{safe_doc_id(doc_id)}.json"
            if docs_dir and not ((docs_dir / safe_name).exists() or (Path("data/docs") / safe_name).exists()):
                doc_file_ok = False
            if doc_file_ok and state.get(doc_id) == item.get("updatedAt"):
                skipped += 1
                continue
        todo.append(item)
    print(f"to fetch: {len(todo)} (skipped {skipped} up-to-date)", flush=True)

    manifest: list[dict] = []
    fetched = failed = 0
    per_doc_dir = out_path.parent / "documents" if args.per_doc else None
    if per_doc_dir:
        per_doc_dir.mkdir(parents=True, exist_ok=True)

    def fetch(item: dict) -> tuple[dict, dict]:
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
                safe = safe_doc_id(record["id"])
                if per_doc_dir:
                    (per_doc_dir / f"{safe}.json").write_text(
                        json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
                    )
                if docs_dir:
                    (docs_dir / f"{safe}.json").write_text(
                        json.dumps(viewer_doc_payload(record), ensure_ascii=False),
                        encoding="utf-8",
                    )
                state[record["id"]] = record.get("updatedAt")
                manifest.append(manifest_entry(record))
                fetched += 1
                if i % 500 == 0:
                    save_state(state_path, state)
                    print(f"  {i}/{len(todo)} fetched, {failed} failed, {client.request_count} requests", flush=True)

    save_state(state_path, state)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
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
    p.add_argument("--docs-dir", default=None, help="write compact viewer JSON files to this directory")
    p.add_argument("--counts-out", default=None, help="write corpus counts_by_type JSON to this path")
    p.add_argument("--types", default=None, help="comma-separated نوع سند filter, e.g. 'قانون,مقرره'")
    p.add_argument("--limit", type=int, default=None, help="only crawl the first N listing entries (smoke test)")
    p.add_argument("--limit-per-type", type=int, default=None, help="crawl up to N documents of each نوع سند")
    p.add_argument("--sample-spread", action="store_true", help="when using --limit-per-type, sample across early/mid/late offsets")
    p.add_argument("--shard", type=int, default=0, help="this shard index (0-based)")
    p.add_argument("--shard-count", type=int, default=1, help="total number of shards")
    p.add_argument("--workers", type=int, default=4, help="parallel detail fetches")
    p.add_argument("--delay", type=float, default=0.4, help="min seconds between HTTP requests")
    p.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout in seconds")
    p.add_argument("--retries", type=int, default=4, help="retries per request")
    p.add_argument("--refresh", action="store_true", help="re-fetch even up-to-date documents")
    p.add_argument("--per-doc", action="store_true", help="also write one raw JSON file per document")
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
