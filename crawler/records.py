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

import re
from collections import Counter
from datetime import datetime, timezone

SITE_BASE = "https://datta.ir"
_WS_RE = re.compile(r"\s+")


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def document_url(doc_id: str) -> str:
    return f"{SITE_BASE}/library/{doc_id}"


def safe_doc_id(doc_id: str) -> str:
    """Filesystem- and URL-safe filename stem for a document id."""
    return (doc_id or "").replace("/", "_").replace(":", "_")


def extract_topic_labels(record: dict, limit: int = 8) -> list[str]:
    """Collect clean, deduplicated موضوعات labels from doc + article codes."""
    seen: dict[str, None] = {}

    def add(val: object) -> None:
        if isinstance(val, str):
            s = val.strip()
            if s:
                seen.setdefault(s, None)
        elif isinstance(val, dict):
            t = val.get("title") or val.get("label") or val.get("name")
            if isinstance(t, str) and t.strip():
                seen.setdefault(t.strip(), None)

    # Specific coded topics first (listing 'subject' is often a broad default bucket)
    for item in record.get("titleCodeItems") or []:
        add(item)
    for item in record.get("textCodeItemsTop") or []:
        add(item)
    for code in record.get("titleCodes") or []:
        add(code)
    for code in record.get("textCodesTop") or []:
        add(code)

    if len(seen) < limit:
        art_codes: Counter[str] = Counter()
        for art in record.get("articles") or []:
            for code in art.get("titleCodes") or []:
                if isinstance(code, str) and code.strip():
                    art_codes[code.strip()] += 2
            for code in art.get("textCodes") or []:
                if isinstance(code, str) and code.strip():
                    art_codes[code.strip()] += 1
        for label, _ in art_codes.most_common(limit):
            seen.setdefault(label, None)
            if len(seen) >= limit:
                break

    if len(seen) < limit:
        add(record.get("subject"))

    return list(seen.keys())[:limit]


def extract_excerpt(record: dict, max_len: int = 240) -> str:
    """Short plain-text excerpt from summary or the opening article(s)."""
    summary = (record.get("summary") or "").strip()
    if summary:
        clean = _WS_RE.sub(" ", summary)
        return clean[:max_len] + ("…" if len(clean) > max_len else "")

    parts: list[str] = []
    total = 0
    for art in record.get("articles") or []:
        txt = _WS_RE.sub(" ", (art.get("text") or "").strip())
        if not txt:
            continue
        parts.append(txt)
        total += len(txt)
        if total >= max_len:
            break
    joined = " — ".join(parts)
    if not joined:
        return ""
    return joined[:max_len].rstrip() + ("…" if len(joined) > max_len else "")


def build_record(listing_item: dict | None, document: dict, fetched_at: str | None = None) -> dict:
    """Merge a listing item with its detail document into one record."""
    record = dict(document)
    if listing_item:
        for key, value in listing_item.items():
            # Never overwrite the article list (empty in listings, full in detail).
            if key == "articles":
                continue
            if key == "backend" and isinstance(value, dict) and isinstance(record.get("backend"), dict):
                merged_backend = dict(value)
                for bk, bv in record["backend"].items():
                    if bv not in (None, "", [], {}):
                        merged_backend[bk] = bv
                    else:
                        merged_backend.setdefault(bk, bv)
                record["backend"] = merged_backend
                continue
            record.setdefault(key, value)
            if value not in (None, "", [], {}) and record.get(key) in (None, "", [], {}):
                record[key] = value
    record["url"] = document_url(document["id"])
    record["fetched_at"] = fetched_at or utcnow_iso()
    record["topics"] = document.get("titleCodeItems") or listing_item.get("titleCodeItems") if listing_item else (document.get("titleCodeItems") or [])
    record["text_topics_top"] = (
        (document.get("textCodeItemsTop") or listing_item.get("textCodeItemsTop"))
        if listing_item
        else (document.get("textCodeItemsTop") or [])
    )
    return record


def manifest_entry(record: dict) -> dict:
    """Compact, UI-ready index entry for one crawled document."""
    backend = record.get("backend") or {}
    articles = record.get("articles") or []
    article_count = record.get("articleCount")
    if article_count is None:
        article_count = len(articles)
    return {
        "id": record.get("id"),
        "safe_id": safe_doc_id(record.get("id") or ""),
        "title": record.get("title") or "",
        "type": record.get("type") or record.get("document_type") or "",
        "document_subtype": record.get("document_subtype") or backend.get("document_subtype") or "",
        "subject": record.get("subject") or "",
        "topics": extract_topic_labels(record),
        "approval_authority": backend.get("approval_authority") or "",
        "status": record.get("status") or record.get("latestStatus") or backend.get("latest_status") or "",
        "approved_at": record.get("approvedAt") or backend.get("approval_date") or "",
        "updated_at": record.get("updatedAt") or "",
        "article_count": article_count,
        "excerpt": extract_excerpt(record),
        "source_url": backend.get("source_url") or "",
        "url": record.get("url") or document_url(record.get("id") or ""),
        "fetched_at": record.get("fetched_at") or "",
    }


def viewer_doc_payload(record: dict) -> dict:
    """Compact full-text document payload for the web viewer."""
    entry = manifest_entry(record)
    articles_out = []
    for art in record.get("articles") or []:
        art_backend = art.get("backend") or {}
        topics = list(dict.fromkeys([*(art.get("titleCodes") or []), *(art.get("textCodes") or [])]))
        item: dict = {
            "id": art.get("id") or "",
            "label": art.get("label") or art_backend.get("display_label") or "",
            "text": art.get("text") or "",
        }
        toc = art_backend.get("toc_label") or ""
        if toc and toc != item["label"]:
            item["toc_label"] = toc
        if topics:
            item["topics"] = topics
        refs = art.get("references") or []
        if refs:
            item["references"] = refs
        articles_out.append(item)
    entry["articles"] = articles_out
    return entry
