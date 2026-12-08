#!/usr/bin/env python3
"""Crawl datta.ir and write every document (metadata + full text) to disk.

Modes
-----
1. Full crawl (default): enumerates listing + fetches full article text for
   every document via ``GET /api/ui/documents/<id>`` (incremental/resumable).
2. ``--listing-only``: enumerates the entire listing (metadata, نوع سند,
   زیرنوع, موضوعات, dates, status, article counts) in parallel without detail
   calls — indexes all ~66,864 documents in ~1–2 minutes.
3. ``--limit-per-type N``: balanced multi-type batch of N full-text documents
   per نوع سند.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from pathlib import Path

from .api import DOCUMENT_TYPES, DattaAPI
from .client import HttpClient, HttpError
from .records import build_record, manifest_entry, safe_doc_id, utcnow_iso, viewer_doc_payload

PAGE_SIZE = 100  # listing page size supported by /api/ui/documents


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
    """Yield listing items sequentially for offsets ``[start, end)``."""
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


def fetch_listing_parallel(
    api: DattaAPI,
    document_type: str | None,
    start: int,
    end: int,
    workers: int = 4,
) -> list[dict]:
    """Fetch listing offsets ``[start, end)`` concurrently across *workers*.

    Resilient by design: a page that fails all retries is logged and retried
    sequentially in smaller windows; a window that still fails is skipped
    (a later run re-indexes the gap) instead of sinking the whole shard.
    """
    if end <= start:
        return []
    spans = [
        (off, min(PAGE_SIZE, end - off))
        for off in range(start, end, PAGE_SIZE)
    ]
    pages: dict[int, list[dict]] = {}
    failed_spans: list[tuple[int, int]] = []
    pool_workers = max(1, min(workers, len(spans)))
    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        futs = {
            pool.submit(api.list_documents, document_type, lim, off): (off, lim)
            for off, lim in spans
        }
        for fut in as_completed(futs):
            off, lim = futs[fut]
            try:
                page = fut.result()
                pages[off] = page.get("documents") or []
            except Exception as exc:  # noqa: BLE001 - log & isolate, never sink the shard
                print(
                    f"  !! listing page type={document_type} offset={off} "
                    f"limit={lim} failed: {type(exc).__name__}: {exc}",
                    flush=True,
                )
                failed_spans.append((off, lim))

    # Sequential fallback: split stubborn spans into smaller windows so one
    # bad page cannot sink the whole shard.
    for off, lim in sorted(failed_spans):
        sub = 25
        for sub_off in range(off, off + lim, sub):
            sub_lim = min(sub, off + lim - sub_off)
            try:
                page = api.list_documents(document_type, sub_lim, sub_off)
                pages[sub_off] = page.get("documents") or []
            except Exception as exc:  # noqa: BLE001 - log & skip, recoverable later
                print(
                    f"  !! listing sub-page type={document_type} offset={sub_off} "
                    f"limit={sub_lim} skipped: {type(exc).__name__}: {exc}",
                    flush=True,
                )

    out: list[dict] = []
    for off in sorted(pages):
        out.extend(pages[off])
    return out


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


def collect_work_items(
    api: DattaAPI,
    types: list[str | None],
    shard: int,
    shard_count: int,
    workers: int = 4,
):
    """Return ``(listing_items, total_in_shard)`` for this shard."""
    items: list[dict] = []
    total_in_shard = 0
    for doc_type in types:
        total = api.total_count(doc_type)
        start, end = shard_range(total, shard, shard_count)
        if end <= start:
            continue
        print(f"  type={doc_type or 'ALL'} total={total} shard range=[{start},{end})", flush=True)
        items.extend(fetch_listing_parallel(api, doc_type, start, end, workers=workers))
        total_in_shard += end - start
    return items, total_in_shard


def _total_count_with_retry(api: DattaAPI, document_type: str | None, attempts: int = 4) -> int:
    """``api.total_count`` with patience — a transient throttle must not kill a shard."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return api.total_count(document_type)
        except Exception as exc:  # noqa: BLE001 - retried below
            last = exc
            wait_s = min(5.0 * (attempt + 1), 30.0)
            print(
                f"  !! total_count({document_type}) attempt {attempt + 1}/{attempts} "
                f"failed: {type(exc).__name__}: {exc} (retry in {wait_s:.0f}s)",
                flush=True,
            )
            time.sleep(wait_s)
    raise HttpError(f"total_count({document_type}) failed after {attempts} attempts: {last}")


# ----------------------------------------------------------------------
# listing-only full-corpus index (fast path)
# ----------------------------------------------------------------------
def crawl_listing_only(
    args,
    api: DattaAPI,
    client: HttpClient,
    out_path: Path,
    manifest_path: Path,
    run_started: float,
    explicit_types: list[str],
) -> int:
    """Index the whole corpus from listing pages only (no detail calls).

    Enumerates the *unfiltered* listing when no explicit types are given —
    the site's ``document_type`` filter is unreliable for some buckets
    (e.g. رأی is server-capped at 357 of 15,317), while the unfiltered
    listing serves all 66,864 docs including deep offsets. Explicit
    ``--types`` still enumerate per type. Checkpoints the manifest after
    every chunk, so partial progress survives a cancelled/timed-out job.
    """
    target_types: list[str | None] = explicit_types if explicit_types else [None]
    manifest: list[dict] = []
    seen_ids: set[str] = set()
    now_iso = utcnow_iso()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    print("enumerating listing ...", flush=True)
    t0 = time.time()
    with out_path.open("a", encoding="utf-8") as out_fh:
        for doc_type in target_types:
            if args.limit is not None:
                s_start, s_end = shard_range(args.limit, args.shard, args.shard_count)
            else:
                total = _total_count_with_retry(api, doc_type)
                s_start, s_end = shard_range(total, args.shard, args.shard_count)
            if s_end <= s_start:
                continue
            # chunked so the manifest checkpoints periodically on huge ranges
            for c_start in range(s_start, s_end, 2000):
                c_end = min(c_start + 2000, s_end)
                t1 = time.time()
                items = fetch_listing_parallel(api, doc_type, c_start, c_end, workers=args.workers)
                new = 0
                for item in items:
                    if item["id"] in seen_ids:
                        continue
                    seen_ids.add(item["id"])
                    rec = build_record(item, item, fetched_at=now_iso)
                    out_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    entry = manifest_entry(rec)
                    entry["has_full_text"] = False
                    manifest.append(entry)
                    new += 1
                out_fh.flush()
                # checkpoint after every chunk so a cancelled job keeps progress
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
                )
                expected = c_end - c_start
                gap_note = ""
                if new < expected:
                    gap_note = f"  ⚠️ GAP: {expected - new} docs skipped (site errors) — rerun to fill"
                print(
                    f"  [{doc_type or 'ALL'}] indexed {new}/{expected} docs "
                    f"(range {c_start}:{c_end}) in {time.time() - t1:.1f}s{gap_note}",
                    flush=True,
                )

    print(
        f"listing-only done: {len(manifest)} indexed "
        f"({time.time() - t0:.1f}s enumerate), "
        f"{client.request_count} HTTP requests in {time.time() - run_started:.1f}s",
        flush=True,
    )
    return 0


# ----------------------------------------------------------------------
# main crawl
# ----------------------------------------------------------------------
def crawl(args) -> int:
    run_started = time.time()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest) if args.manifest else out_path.with_suffix(".manifest.json")
    state_path = Path(args.state) if args.state else out_path.with_suffix(".state.json")

    client = HttpClient(delay=args.delay, timeout=args.timeout, retries=args.retries)
    api = DattaAPI(client)

    if getattr(args, "counts_out", None) and args.shard == 0:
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
    # Unfiltered enumeration is the only *complete* one: the site's
    # document_type filter is unreliable for some buckets (رأی, سایر),
    # while the unfiltered listing serves the full corpus incl. deep offsets.
    types: list[str | None] = explicit_types if explicit_types else [None]

    listing_only = getattr(args, "listing_only", False)
    state = load_state(state_path)
    done_ids = set(state) | ids_in_jsonl(out_path)
    print(f"resume: {len(done_ids)} ids already crawled", flush=True)

    # Fast path: --listing-only enumerates per نوع سند and exits early.
    if listing_only:
        return crawl_listing_only(
            args, api, client, out_path, manifest_path, run_started, explicit_types
        )

    print("enumerating listing ...", flush=True)
    t0 = time.time()
    limit_per_type = getattr(args, "limit_per_type", None)
    sample_spread = getattr(args, "sample_spread", False)

    if limit_per_type is not None and limit_per_type > 0:
        target_types = explicit_types if explicit_types else list(DOCUMENT_TYPES)
        listing = []
        for idx, doc_type in enumerate(target_types):
            # When shards == len(target_types), each shard owns its own type directly
            if args.shard_count == len(target_types):
                if idx != args.shard:
                    continue
                type_items = sample_type_listing(api, doc_type, limit_per_type, sample_spread)
                print(f"  type={doc_type} sampled={len(type_items)} (owned by shard {args.shard})", flush=True)
                listing.extend(type_items)
            else:
                type_items = sample_type_listing(api, doc_type, limit_per_type, sample_spread)
                s_start, s_end = shard_range(len(type_items), args.shard, args.shard_count)
                if s_end > s_start:
                    print(f"  type={doc_type} sampled={len(type_items)} slice=[{s_start},{s_end})", flush=True)
                    listing.extend(type_items[s_start:s_end])
        total_in_shard = len(listing)
    elif args.limit is not None:
        s_start, s_end = shard_range(args.limit, args.shard, args.shard_count)
        doc_type = explicit_types[0] if len(explicit_types) == 1 else None
        listing = (
            fetch_listing_parallel(api, doc_type, s_start, s_end, workers=args.workers)
            if s_end > s_start
            else []
        )
        total_in_shard = len(listing)
    else:
        listing, total_in_shard = collect_work_items(
            api, types, args.shard, args.shard_count, workers=args.workers
        )
    print(f"listing: {len(listing)} docs in shard ({time.time() - t0:.1f}s)", flush=True)

    # Deduplicate listing items while preserving order.
    deduped_listing: list[dict] = []
    seen_listing_ids: set[str] = set()
    for item in listing:
        if item["id"] not in seen_listing_ids:
            seen_listing_ids.add(item["id"])
            deduped_listing.append(item)
    listing = deduped_listing

    # Full detail crawl path: decide what still needs fetching.
    todo: list[dict] = []
    skipped = 0
    docs_dir = Path(args.docs_dir) if getattr(args, "docs_dir", None) else None
    if docs_dir:
        docs_dir.mkdir(parents=True, exist_ok=True)

    require_local_doc = docs_dir and not getattr(args, "resume_from_state", False)
    for item in listing:
        doc_id = item["id"]
        if doc_id in done_ids and not args.refresh:
            doc_file_ok = True
            safe_name = f"{safe_doc_id(doc_id)}.json"
            if require_local_doc and not ((docs_dir / safe_name).exists() or (Path("data/docs") / safe_name).exists()):
                doc_file_ok = False
            if doc_file_ok and state.get(doc_id) == item.get("updatedAt"):
                skipped += 1
                continue
        todo.append(item)
    print(f"to fetch: {len(todo)} (skipped {skipped} up-to-date)", flush=True)

    manifest: list[dict] = []
    fetched = failed = 0
    max_seconds = getattr(args, "max_seconds", None)
    per_doc_dir = out_path.parent / "documents" if args.per_doc else None
    if per_doc_dir:
        per_doc_dir.mkdir(parents=True, exist_ok=True)

    def fetch(item: dict) -> tuple[dict, dict]:
        document = api.get_document(item["id"])
        return item, build_record(item, document)

    timed_out = False
    with out_path.open("a", encoding="utf-8") as out_fh:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            it = iter(todo)
            in_flight: dict = {}

            def top_up() -> None:
                while len(in_flight) < args.workers * 2:
                    if max_seconds and (time.time() - run_started) >= max_seconds:
                        return
                    try:
                        nxt = next(it)
                    except StopIteration:
                        return
                    in_flight[pool.submit(fetch, nxt)] = nxt

            top_up()
            processed = 0
            while in_flight:
                done_set, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                for fut in done_set:
                    item = in_flight.pop(fut)
                    processed += 1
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
                    if processed % 250 == 0:
                        save_state(state_path, state)
                        print(
                            f"  {processed}/{len(todo)} processed ({fetched} ok, {failed} err, "
                            f"{client.request_count} reqs, {time.time() - run_started:.0f}s)",
                            flush=True,
                        )
                if max_seconds and (time.time() - run_started) >= max_seconds:
                    timed_out = True
                else:
                    top_up()

    save_state(state_path, state)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    if timed_out:
        print(
            f"checkpoint: reached --max-seconds={max_seconds}s cleanly after {fetched} fetched "
            f"(remaining items will resume on next run)",
            flush=True,
        )
    print(
        f"done: {fetched} fetched, {failed} failed, {skipped} skipped, "
        f"{client.request_count} HTTP requests in {time.time() - run_started:.1f}s",
        flush=True,
    )
    return 0 if (failed == 0 or fetched > 0 and timed_out) else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Crawl datta.ir documents (metadata + full text).")
    p.add_argument("--out", default="data/shards/all.jsonl", help="JSONL output file")
    p.add_argument("--manifest", default=None, help="manifest JSON path (default: <out>.manifest.json)")
    p.add_argument("--state", default=None, help="resume state path (default: <out>.state.json)")
    p.add_argument("--docs-dir", default=None, help="write compact viewer JSON files to this directory")
    p.add_argument("--resume-from-state", action="store_true", help="skip unchanged documents in state even if their viewer file is stored externally")
    p.add_argument("--counts-out", default=None, help="write corpus counts_by_type JSON to this path")
    p.add_argument("--types", default=None, help="comma-separated نوع سند filter, e.g. 'قانون,مقرره'")
    p.add_argument("--limit", type=int, default=None, help="only crawl the first N listing entries (smoke test)")
    p.add_argument("--limit-per-type", type=int, default=None, help="crawl up to N documents of each نوع سند")
    p.add_argument("--sample-spread", action="store_true", help="when using --limit-per-type, sample across early/mid/late offsets")
    p.add_argument("--listing-only", action="store_true", help="index all listing metadata + topics without fetching per-doc detail")
    p.add_argument("--max-seconds", type=int, default=None, help="gracefully checkpoint and exit after N seconds")
    p.add_argument("--shard", type=int, default=0, help="this shard index (0-based)")
    p.add_argument("--shard-count", type=int, default=1, help="total number of shards")
    p.add_argument("--workers", type=int, default=4, help="parallel detail fetches")
    p.add_argument("--delay", type=float, default=0.25, help="min seconds between HTTP requests")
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
