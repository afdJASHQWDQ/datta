"""Build a static explorer from checked-in docs, crawl artifacts and a prior snapshot."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import sqlite3
import tempfile
from itertools import groupby
from pathlib import Path
from zipfile import ZipFile

from .records import viewer_doc_payload


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def stage_frontend(source: Path, site: Path) -> None:
    """Give each JS/CSS version its own URL so a new HTML page never runs old code."""
    assets = site / "assets"
    shutil.copytree(source / "assets", assets)
    html = (source / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "styles.css"):
        asset = assets / name
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()[:16]
        versioned = f"{asset.stem}.{digest}{asset.suffix}"
        asset.rename(assets / versioned)
        html = html.replace(f'"./assets/{name}"', f'"./assets/{versioned}"')
    (site / "index.html").write_text(html, encoding="utf-8")
    shutil.copyfile(source / ".nojekyll", site / ".nojekyll")


def build_site(source: Path, artifacts: Path, site: Path, snapshot: Path | None = None) -> int:
    """Materialize downloadable packs and mark only published documents as readable."""
    data = source / "data"
    source_index = data / "index"
    chunked = (source_index / "meta.json").is_file()
    meta = read_json(source_index / "meta.json") if chunked else {}
    parts = meta["parts"] if chunked else ["manifest.json"]
    chunks = {name: read_json((source_index if chunked else data) / name) for name in parts}
    indexed = {doc["id"] for chunk in chunks.values() for doc in chunk}
    pack_for: dict[str, str] = {}

    # Stage only files intended for the public site (not state, logs or raw shards).
    site.mkdir(parents=True, exist_ok=False)
    stage_frontend(source, site)
    packs = site / "data" / "viewer"
    packs.mkdir(parents=True)
    if (data / "counts.json").is_file():
        shutil.copyfile(data / "counts.json", site / "data" / "counts.json")

    with tempfile.TemporaryDirectory() as tmp:
        db = sqlite3.connect(Path(tmp) / "docs.sqlite")
        try:
            db.execute("CREATE TABLE docs (id TEXT PRIMARY KEY, pack TEXT, fetched TEXT, payload TEXT)")
            db.execute("CREATE INDEX docs_pack ON docs(pack, id)")

            def store(doc: dict) -> None:
                doc_id = doc.get("id")
                if doc_id not in indexed or not isinstance(doc.get("articles"), list):
                    return
                pack = hashlib.sha256(doc_id.encode("utf-8")).hexdigest()[:3]
                pack_for[doc_id] = pack
                db.execute(
                    "INSERT INTO docs VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE "
                    "SET fetched=excluded.fetched, payload=excluded.payload "
                    "WHERE excluded.fetched >= docs.fetched",
                    (doc_id, pack, doc.get("fetched_at") or "", compact(doc)),
                )

            if snapshot:
                with ZipFile(snapshot) as archive:
                    for name in archive.namelist():
                        if name.startswith("viewer/") and name.endswith(".bin"):
                            with archive.open(name) as member, gzip.GzipFile(fileobj=member) as content:
                                for doc in json.load(content).values():
                                    store(doc)

            for path in sorted((data / "docs").glob("*.json")):
                store(read_json(path))
            for path in sorted(artifacts.rglob("shard-*.jsonl")):
                with path.open(encoding="utf-8") as stream:
                    for line in stream:
                        if line.strip():
                            record = json.loads(line)
                            if record.get("id") in indexed and isinstance(record.get("articles"), list):
                                store(viewer_doc_payload(record))
            for path in sorted(artifacts.rglob("docs_new/*.json")):
                store(read_json(path))

            # A reader downloads just one small pack, not an entire JSONL shard.
            rows = db.execute("SELECT pack, id, payload FROM docs ORDER BY pack, id")
            for pack, group in groupby(rows, key=lambda row: row[0]):
                with gzip.open(packs / f"{pack}.bin", "wt", encoding="utf-8", compresslevel=6) as stream:
                    stream.write("{")
                    for i, (_, doc_id, payload) in enumerate(group):
                        stream.write(("," if i else "") + compact(doc_id) + ":" + payload)
                    stream.write("}")
        finally:
            db.close()

    target_index = site / "data" / "index" if chunked else site / "data"
    target_index.mkdir(exist_ok=True)
    for name, chunk in chunks.items():
        for doc in chunk:
            pack = pack_for.get(doc["id"])
            doc["has_local_doc"] = pack is not None
            if pack:
                doc["viewer_pack"] = pack
                doc["has_full_text"] = True
            else:
                doc.pop("viewer_pack", None)
        (target_index / name).write_text(compact(chunk), encoding="utf-8")
    if chunked:
        meta["local_viewer_docs"] = len(pack_for)
        (target_index / "meta.json").write_text(compact(meta), encoding="utf-8")
    print(f"Published text payloads for {len(pack_for):,} of {len(indexed):,} indexed documents", flush=True)
    return len(pack_for)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--artifacts", type=Path, default=Path("artifacts"))
    parser.add_argument("--site", type=Path, required=True, help="new output directory")
    parser.add_argument("--snapshot", type=Path, help="previous viewer snapshot zip")
    args = parser.parse_args()
    build_site(args.source, args.artifacts, args.site, args.snapshot)


if __name__ == "__main__":
    main()
