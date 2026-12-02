#!/usr/bin/env python3
"""Debug helper: fetch a list of URLs and save the raw responses.

Usage (normally run by the probe workflow, not by hand):

    python tools/probe.py OUT_DIR URL [URL ...]

Each response is stored as ``<index>__<sanitised-url>.html`` together with a
``_index.json`` describing status code, final URL and response headers.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

UA = "datta-crawler-probe/0.1 (+https://github.com/afdJASHQWDQ/datta)"


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    urls = sys.argv[2:]
    index = []
    for i, url in enumerate(urls):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
        entry = {"url": url}
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                body = resp.read()
                entry.update(
                    status=resp.status,
                    final_url=resp.geturl(),
                    headers=dict(resp.headers.items()),
                    bytes=len(body),
                )
        except urllib.error.HTTPError as exc:  # keep error bodies too
            body = exc.read()
            entry.update(status=exc.code, final_url=url, headers=dict(exc.headers.items()), bytes=len(body))
        except Exception as exc:  # noqa: BLE001 - probe tool
            body = b""
            entry.update(status=None, error=repr(exc))
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", url)[-90:]
        digest = hashlib.sha1(url.encode()).hexdigest()[:8]
        fname = f"{i:02d}_{digest}_{name}"
        (out / fname).write_bytes(body)
        entry["file"] = fname
        index.append(entry)
        print(f"{entry.get('status')} {entry.get('bytes')} {url} -> {fname}", flush=True)
        time.sleep(0.5)
    (out / "_index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
