#!/usr/bin/env python3
"""Lightweight HTTP server for the datta.ir crawled-data explorer.

Serves the static RTL web app at ``/`` and ``/data/*`` from the repository
root, plus an optional fast full-text search endpoint ``/api/search?q=...``
over ``data/docs/*.json`` (the frontend gracefully falls back to client-side
filtering when hosted on static GitHub Pages).
"""
from __future__ import annotations

import argparse
import gzip
import json
import mimetypes
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "data" / "docs"

mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")


def normalize_persian(text: str) -> str:
    """Unify Arabic/Persian Yeh & Kaf and collapse whitespace for search."""
    if not text:
        return ""
    return (
        text.replace("ي", "ی")
        .replace("ك", "ک")
        .replace("ة", "ه")
        .replace("\u200c", " ")
        .lower()
    )


def search_docs_fulltext(query: str, limit: int = 100) -> dict:
    """Search inside ``data/docs/*.json`` (titles + full article texts)."""
    norm_q = normalize_persian(query).strip()
    if not norm_q or not DOCS_DIR.exists():
        return {"query": query, "matches": []}

    terms = [t for t in norm_q.split() if t]
    matches: list[dict] = []
    for path in sorted(DOCS_DIR.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        title_norm = normalize_persian(doc.get("title") or "")
        matched_articles: list[dict] = []
        title_hit = all(t in title_norm for t in terms)

        for art in doc.get("articles") or []:
            raw_text = art.get("text") or ""
            norm_text = normalize_persian(raw_text)
            if all(t in norm_text for t in terms):
                pos = norm_text.find(terms[0])
                start = max(0, pos - 70)
                end = min(len(raw_text), pos + 170)
                snippet = ("…" if start > 0 else "") + raw_text[start:end].strip() + (
                    "…" if end < len(raw_text) else ""
                )
                matched_articles.append(
                    {
                        "id": art.get("id") or "",
                        "label": art.get("label") or "",
                        "snippet": snippet,
                    }
                )
                if len(matched_articles) >= 3:
                    break

        if title_hit or matched_articles:
            matches.append(
                {
                    "id": doc.get("id"),
                    "safe_id": doc.get("safe_id"),
                    "title_hit": title_hit,
                    "article_hits": matched_articles,
                }
            )
            if len(matches) >= limit:
                break

    return {"query": query, "count": len(matches), "matches": matches}


class ExplorerHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def end_headers(self) -> None:
        # Allow embedding in Arena live-preview iframes and cross-origin reads.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        super().end_headers()

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.end_headers()

    def _send_json(self, payload: object, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        accept_enc = self.headers.get("Accept-Encoding", "")
        use_gzip = "gzip" in accept_enc and len(raw) > 1024
        body = gzip.compress(raw, compresslevel=5) if use_gzip else raw

        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/health":
            doc_count = len(list(DOCS_DIR.glob("*.json"))) if DOCS_DIR.exists() else 0
            self._send_json({"ok": True, "full_docs": doc_count})
            return
        if parsed.path == "/api/search":
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0]
            limit = min(200, max(1, int((qs.get("limit") or ["100"])[0])))
            self._send_json(search_docs_fulltext(q, limit=limit))
            return
        super().do_GET()

    def guess_type(self, path: str) -> str:
        ctype = super().guess_type(path)
        if ctype in ("text/html", "text/css", "text/javascript", "application/javascript", "application/json"):
            return f"{ctype}; charset=utf-8"
        return ctype

    def log_message(self, fmt: str, *args) -> None:
        # Keep server logs concise.
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve the datta.ir data explorer UI.")
    parser.add_argument("--host", default="0.0.0.0", help="bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="bind port (default: 8000)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), ExplorerHandler)
    print(f"Serving datta.ir explorer on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
