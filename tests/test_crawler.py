"""Unit tests for the datta.ir crawler.

Run with:  python -m unittest discover -s tests -v
(Uses real API responses captured from the live site as fixtures.)
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crawler.api import DattaAPI  # noqa: E402
from crawler.crawl import ids_in_jsonl, load_state, save_state, shard_range  # noqa: E402
from crawler.records import (  # noqa: E402
    build_record,
    document_url,
    extract_topic_labels,
    manifest_entry,
    safe_doc_id,
    viewer_doc_payload,
)
from crawler.serve import normalize_persian  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class TestRecords(unittest.TestCase):
    def test_build_record_merges_listing_and_detail(self):
        detail = load("detail_civil_code.json")["document"]
        # Simulate the listing item for the same document: same metadata,
        # empty articles, plus listing-only fields.
        item = {k: v for k, v in detail.items() if k != "articles"}
        item["articles"] = []
        # Listing backend omits approval_authority; detail backend must win.
        item["backend"] = {"document_subtype": "قانون", "document_type_family": "قانون"}
        item["document_type"] = "قانون"   # listing-only fields
        item["document_subtype"] = "قانون"
        item["recommendedScore"] = 83.0
        record = build_record(item, detail, fetched_at="2026-01-01T00:00:00+00:00")
        self.assertEqual(record["recommendedScore"], 83.0)

        # نوع سند
        self.assertEqual(record["type"], "قانون")
        self.assertEqual(record["document_type"], "قانون")
        # موضوعات
        self.assertEqual(record["subject"], "قراردادها")
        self.assertEqual(record["topics"], detail["titleCodeItems"])
        # full text preserved
        self.assertEqual(len(record["articles"]), 3)
        self.assertTrue(record["articles"][0]["text"])
        # derived fields
        self.assertEqual(record["url"], "https://datta.ir/library/12021850837713548188")
        self.assertEqual(record["fetched_at"], "2026-01-01T00:00:00+00:00")
        # backend metadata preserved
        self.assertEqual(record["backend"]["approval_authority"], "مجلس شورای ملی")
        self.assertIn("qavanin.ir", record["backend"]["source_url"])

    def test_build_record_neshast_id(self):
        detail = load("detail_neshast.json")["document"]
        record = build_record(None, detail)
        self.assertEqual(record["type"], "نشست قضائی")
        self.assertEqual(record["id"], "neshast:313ef62a-f2e2-4a4f-c500-08d606441130")
        self.assertEqual(
            record["url"],
            "https://datta.ir/library/neshast:313ef62a-f2e2-4a4f-c500-08d606441130",
        )
        self.assertEqual(len(record["articles"]), 4)

    def test_manifest_entry(self):
        detail = load("detail_civil_code.json")["document"]
        rec = build_record(None, detail)
        entry = manifest_entry(rec)
        self.assertEqual(entry["id"], "12021850837713548188")
        self.assertEqual(entry["safe_id"], "12021850837713548188")
        self.assertEqual(entry["title"], detail["title"])
        self.assertEqual(entry["type"], "قانون")
        self.assertEqual(entry["subject"], "قراردادها")
        self.assertIn("مدني", entry["topics"])
        self.assertEqual(entry["approval_authority"], "مجلس شورای ملی")
        self.assertEqual(entry["article_count"], 1546)
        self.assertTrue(entry["excerpt"])

    def test_viewer_doc_payload_and_safe_id(self):
        detail = load("detail_neshast.json")["document"]
        rec = build_record(None, detail)
        self.assertEqual(
            safe_doc_id(rec["id"]),
            "neshast_313ef62a-f2e2-4a4f-c500-08d606441130",
        )
        payload = viewer_doc_payload(rec)
        self.assertEqual(len(payload["articles"]), 4)
        self.assertEqual(payload["articles"][0]["label"], "پرسش")
        self.assertTrue(payload["articles"][0]["text"])
        self.assertEqual(normalize_persian("قانون مدني كشور"), "قانون مدنی کشور")

    def test_document_url(self):
        self.assertEqual(document_url("123"), "https://datta.ir/library/123")


class TestSharding(unittest.TestCase):
    def test_shard_range_partitions_total(self):
        total, n = 66864, 8
        ranges = [shard_range(total, i, n) for i in range(n)]
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[-1][1], total)
        for (_, end), (nxt_start, _) in zip(ranges, ranges[1:]):
            self.assertEqual(end, nxt_start)  # contiguous, no gaps/overlaps
        sizes = [e - s for s, e in ranges]
        self.assertLessEqual(max(sizes) - min(sizes), 1)  # balanced

    def test_shard_range_small_total(self):
        self.assertEqual(shard_range(3, 0, 8), (0, 0))
        self.assertEqual(shard_range(3, 2, 8), (0, 1))


class TestState(unittest.TestCase):
    def test_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            self.assertEqual(load_state(path), {})
            save_state(path, {"a": "1403/01/01", "b": "2026-01-01"})
            self.assertEqual(load_state(path), {"a": "1403/01/01", "b": "2026-01-01"})

    def test_ids_in_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.jsonl"
            self.assertEqual(ids_in_jsonl(path), set())
            path.write_text(
                '{"id": "1"}\n{"id": "neshast:x"}\nnot json\n{"id": "2"}\n',
                encoding="utf-8",
            )
            self.assertEqual(ids_in_jsonl(path), {"1", "2", "neshast:x"})


class FakeClient:
    """In-memory stand-in for HttpClient serving the fixtures."""

    def __init__(self):
        self.listing = load("listing_law.json")
        self.details = {
            "12021850837713548188": load("detail_civil_code.json")["document"],
            "neshast:313ef62a-f2e2-4a4f-c500-08d606441130": load("detail_neshast.json")["document"],
        }
        self.request_count = 0

    def get_json(self, path, params=None):
        self.request_count += 1
        if path == "/api/ui/documents":
            return self.listing
        doc_id = path.rsplit("/", 1)[-1]
        import urllib.parse

        doc_id = urllib.parse.unquote(doc_id)
        return {"document": self.details[doc_id]}


class TestAPI(unittest.TestCase):
    def test_counts_and_detail(self):
        api = DattaAPI(FakeClient())
        counts = api.counts_by_type()
        self.assertEqual(counts["قانون"], 1703)
        self.assertEqual(sum(counts.values()), 66864)
        doc = api.get_document("12021850837713548188")
        self.assertEqual(doc["title"], "قانون مدني")
        self.assertEqual(len(doc["articles"]), 3)

    def test_neshast_detail_url_encoding(self):
        api = DattaAPI(FakeClient())
        doc = api.get_document("neshast:313ef62a-f2e2-4a4f-c500-08d606441130")
        self.assertEqual(doc["type"], "نشست قضائی")


class TestCrawlFlow(unittest.TestCase):
    """End-to-end crawl against a fake API (no network)."""

    def test_crawl_and_resume(self):
        from crawler import crawl as crawl_mod

        listing = load("listing_law.json")
        details = {d["id"]: d for d in listing["documents"]}
        details["12021850837713548188"] = load("detail_civil_code.json")["document"]

        class FakeAPI:
            def __init__(self, client=None):
                pass

            def total_count(self, t=None):
                return listing["count"]

            def list_documents(self, document_type=None, limit=100, offset=0):
                return {
                    "count": listing["count"],
                    "counts_by_type": listing["counts_by_type"],
                    "documents": listing["documents"][offset : offset + limit],
                }

            def get_document(self, doc_id):
                return details[doc_id]

        original = crawl_mod.DattaAPI
        crawl_mod.DattaAPI = FakeAPI
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "out.jsonl"
                argv = ["--out", str(out), "--limit", "5", "--workers", "2", "--delay", "0"]
                self.assertEqual(crawl_mod.crawl(crawl_mod.parse_args(argv)), 0)
                lines = out.read_text(encoding="utf-8").strip().split("\n")
                self.assertEqual(len(lines), 5)
                record = json.loads(lines[0])
                self.assertEqual(record["type"], "قانون")
                self.assertIn("url", record)

                manifest = json.loads(
                    Path(str(out).replace(".jsonl", ".manifest.json")).read_text(encoding="utf-8")
                )
                self.assertEqual(len(manifest), 5)
                state = json.loads(
                    Path(str(out).replace(".jsonl", ".state.json")).read_text(encoding="utf-8")
                )
                self.assertEqual(len(state), 5)

                # Second run: state can resume work without a local copy of the viewer corpus.
                resume = argv + ["--docs-dir", str(Path(tmp) / "docs"), "--resume-from-state"]
                self.assertEqual(crawl_mod.crawl(crawl_mod.parse_args(resume)), 0)
                self.assertEqual(list((Path(tmp) / "docs").glob("*.json")), [])
                lines = out.read_text(encoding="utf-8").strip().split("\n")
                self.assertEqual(len(lines), 5)
        finally:
            crawl_mod.DattaAPI = original


if __name__ == "__main__":
    unittest.main()
