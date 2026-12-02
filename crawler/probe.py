"""Quick connectivity/semantics probe for the datta.ir API (runs in Actions).

Answers, with tiny gentle requests:
* does the unfiltered listing serve deep offsets (30k, 66k)?
* does ``document_type`` accept granular types (e.g. رأی وحدت رویه)?
* is there a ``document_subtype`` filter?
* what fields does a listing item carry?
"""
from __future__ import annotations

import json
import time

from .client import HttpClient

LISTING = "/api/ui/documents"

PROBES = [
    ("unfiltered offset=0", {"limit": 5, "offset": 0}),
    ("unfiltered offset=30000", {"limit": 5, "offset": 30000}),
    ("unfiltered offset=66860", {"limit": 5, "offset": 66860}),
    ("type=رأی", {"document_type": "رأی", "limit": 5, "offset": 0}),
    ("type=رأی offset=400", {"document_type": "رأی", "limit": 5, "offset": 400}),
    ("type=رأی وحدت رویه", {"document_type": "رأی وحدت رویه", "limit": 5, "offset": 0}),
    (
        "type=رأی هیأت عمومی دیوان عدالت اداری",
        {"document_type": "رأی هیأت عمومی دیوان عدالت اداری", "limit": 5, "offset": 0},
    ),
    (
        "type=رأی هیأت تخصصی دیوان عدالت اداری",
        {"document_type": "رأی هیأت تخصصی دیوان عدالت اداری", "limit": 5, "offset": 0},
    ),
    ("subtype=رأی وحدت رویه", {"document_subtype": "رأی وحدت رویه", "limit": 5, "offset": 0}),
    ("subtype=آیین‌نامه", {"document_subtype": "آیین‌نامه", "limit": 5, "offset": 0}),
]


def main() -> int:
    client = HttpClient(delay=1.0, timeout=45.0, retries=1)
    for label, params in PROBES:
        t0 = time.time()
        try:
            page = client.get_json(LISTING, params)
            docs = page.get("documents") or []
            print(
                f"PROBE {label}: OK count={page.get('count')} "
                f"docs={len(docs)} in {time.time() - t0:.1f}s",
                flush=True,
            )
            if docs:
                d = docs[0]
                print(
                    f"  first doc: id={d.get('id')!r} type={d.get('type')!r} "
                    f"document_type={d.get('document_type')!r} "
                    f"document_subtype={d.get('document_subtype')!r}",
                    flush=True,
                )
                print(f"  keys: {sorted(d.keys())}", flush=True)
        except Exception as exc:  # noqa: BLE001 - probe must record everything
            print(
                f"PROBE {label}: FAIL {type(exc).__name__}: {exc} "
                f"in {time.time() - t0:.1f}s",
                flush=True,
            )
    print(f"total HTTP requests: {client.request_count}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
