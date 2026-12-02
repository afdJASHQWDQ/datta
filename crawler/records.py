"""Turn raw API payloads into stable output records.

The listing item and the detail document describe the same document; the
detail payload is a superset (it adds the full ``articles`` list). The record
keeps every raw field (so nothing is lost if the API grows new fields) and
adds a few derived conveniences:

* ``url`` — canonical page URL on datta.ir
* ``fetched_at`` — ISO-8601 UTC timestamp of the crawl
* ``topics`` — alias of ``titleCodeItems`` (موضوعات with numeric codes)
* ``text_topics_top`` — alias of ``textCodeItemsTop``

Field mapping for the fields the project cares about:

===================  =====================================================
نوع سند (type)       ``type`` (also ``document_type``,
                     ``document_subtype`` and
                     ``backend.document_type_family``)
موضوعات (topics)     ``subject`` (primary topic label, e.g. "قراردادها")
                     + ``topics`` / ``text_topics_top`` (coded topics)
متن (full text)      ``articles[].text`` (one entry per ماده / بند / ...)
===================  =====================================================
"""
from __future__ import annotations

from datetime import datetime, timezone

SITE_BASE = "https://datta.ir"


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def document_url(doc_id: str) -> str:
    return f"{SITE_BASE}/library/{doc_id}"


def build_record(listing_item: dict | None, document: dict, fetched_at: str | None = None) -> dict:
    """Merge a listing item with its detail document into one record."""
    record = dict(document)
    if listing_item:
        for key, value in listing_item.items():
            # Listing metadata wins for scalar fields; never overwrite the
            # article list (empty in listings, full in the detail payload).
            if key == "articles":
                continue
            record.setdefault(key, value)
            if value not in (None, "", [], {}):
                record[key] = value
    record["url"] = document_url(document["id"])
    record["fetched_at"] = fetched_at or utcnow_iso()
    record["topics"] = document.get("titleCodeItems") or []
    record["text_topics_top"] = document.get("textCodeItemsTop") or []
    return record


def manifest_entry(record: dict) -> dict:
    """Compact index entry for one crawled document."""
    return {
        "id": record.get("id"),
        "title": record.get("title"),
        "type": record.get("type"),
        "subject": record.get("subject"),
        "status": record.get("status"),
        "approved_at": record.get("approvedAt"),
        "updated_at": record.get("updatedAt"),
        "article_count": record.get("articleCount"),
        "url": record.get("url"),
        "fetched_at": record.get("fetched_at"),
    }
