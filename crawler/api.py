"""Typed wrapper around the datta.ir JSON API used by the website frontend.

Endpoints (verified against the live site):

* ``GET /api/ui/documents?document_type=<نوع سند>&limit=N&offset=M``
  → ``{"count": int, "counts_by_type": {...}, "documents": [...], ...}``
  Listing items carry full metadata but an empty ``articles`` list.

* ``GET /api/ui/documents/<id>``
  → ``{"document": {...}}`` with *all* articles (full text) in one response.
  ``<id>`` is either a numeric id or ``neshast:<uuid>`` (colon URL-encoded).

Document types (نوع سند) seen on the site:
``قانون``, ``مقرره``, ``رأی``, ``رویه قضایی``, ``نشست قضائی``, ``نظر``, ``سایر``.
"""
from __future__ import annotations

import urllib.parse

from .client import HttpClient

LISTING_PATH = "/api/ui/documents"
DETAIL_PATH = "/api/ui/documents/{doc_id}"

# Document types (نوع سند) as returned in ``counts_by_type``.
DOCUMENT_TYPES = ["قانون", "مقرره", "رأی", "رویه قضایی", "نشست قضائی", "نظر", "سایر"]


class DattaAPI:
    def __init__(self, client: HttpClient) -> None:
        self.client = client

    # ------------------------------------------------------------------
    def list_documents(
        self,
        document_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        """Return one page of the document listing."""
        params: dict = {"limit": limit, "offset": offset}
        if document_type:
            params["document_type"] = document_type
        return self.client.get_json(LISTING_PATH, params)

    def counts_by_type(self) -> dict:
        """Return ``{نوع سند: total}`` for the whole corpus (one cheap call)."""
        page = self.list_documents(limit=1, offset=0)
        return page.get("counts_by_type") or {}

    def total_count(self, document_type: str | None = None) -> int:
        """Total number of documents (optionally restricted to one type)."""
        page = self.list_documents(document_type=document_type, limit=1, offset=0)
        return int(page.get("count") or 0)

    # ------------------------------------------------------------------
    def get_document(self, doc_id: str) -> dict:
        """Return the full document dict (metadata + all articles with text)."""
        path = DETAIL_PATH.format(doc_id=urllib.parse.quote(doc_id, safe=""))
        payload = self.client.get_json(path)
        return payload["document"]
