import gzip
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from crawler.publish import build_site


class TestPublish(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.artifacts = self.root / "artifacts"
        (self.source / "assets").mkdir(parents=True)
        for path in (".nojekyll", "assets/app.js", "assets/styles.css"):
            (self.source / path).touch()
        (self.source / "index.html").write_text(
            '<link href="./assets/styles.css"><script src="./assets/app.js"></script>', encoding="utf-8"
        )

    def write_json(self, path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def read_json(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def read_doc(self, site, entry):
        with gzip.open(site / "data" / "viewer" / f"{entry['viewer_pack']}.bin", "rt", encoding="utf-8") as stream:
            return json.load(stream)[entry["id"]]

    def test_publish_then_restore_artifact_only_docs(self):
        sample = "3271992522521172563"
        detail = "neshast:123"
        index = self.source / "data" / "index"
        self.write_json(index / "meta.json", {"total": 4, "parts": ["part-00.json"]})
        self.write_json(index / "part-00.json", [
            {"id": sample, "has_full_text": True, "has_local_doc": False},
            {"id": detail, "has_local_doc": False},
            {"id": "checked-in", "has_local_doc": True},
            {"id": "missing", "has_full_text": True, "has_local_doc": True},
        ])
        self.write_json(self.source / "data" / "docs" / "checked-in.json", {
            "id": "checked-in", "articles": [{"text": "متن موجود در مخزن"}],
        })
        self.write_json(self.source / "data" / "state.json", {sample: "2026-12-02"})
        shard = self.artifacts / "latest" / "shard-0"
        self.write_json(shard / "docs_new" / "neshast_123.json", {"id": detail, "articles": []})
        records = [
            {"id": sample, "articles": [{"label": "ماده ۱", "text": "متن آزمایشی فارسی\nبند دوم"}], "fetched_at": "2026-12-02"},
            {"id": "not-indexed", "articles": []},
        ]
        (shard / "shards").mkdir()
        (shard / "shards" / "shard-0.jsonl").write_text("\n".join(map(json.dumps, records)), encoding="utf-8")

        site = self.root / "site"
        self.assertEqual(build_site(self.source, self.artifacts, site), 3)
        published = self.read_json(site / "data" / "index" / "part-00.json")
        self.assertTrue(published[0]["has_local_doc"])
        self.assertEqual(self.read_doc(site, published[0])["articles"][0]["text"], "متن آزمایشی فارسی\nبند دوم")
        self.assertEqual(self.read_doc(site, published[1])["articles"], [])
        self.assertFalse(published[3]["has_local_doc"])
        self.assertNotIn("viewer_pack", published[3])
        self.assertEqual(self.read_json(site / "data" / "index" / "meta.json")["local_viewer_docs"], 3)
        self.assertFalse((site / "data" / "state.json").exists())
        self.assertFalse(self.read_json(index / "part-00.json")[0]["has_local_doc"])

        snapshot = self.root / "previous.zip"
        with ZipFile(snapshot, "w") as archive:
            for path in (site / "data" / "viewer").glob("*.bin"):
                archive.write(path, f"viewer/{path.name}")
        # An older artifact must not replace the latest payload from the snapshot.
        new_artifacts = self.root / "new-artifacts"
        self.write_json(new_artifacts / "docs_new" / "old.json", {
            "id": sample, "articles": [], "fetched_at": "2026-12-01",
        })
        self.write_json(new_artifacts / "docs_new" / "updated.json", {
            "id": detail, "articles": [{"text": "متن تازه"}], "fetched_at": "2026-12-03",
        })
        second = self.root / "second"
        self.assertEqual(build_site(self.source, new_artifacts, second, snapshot), 3)
        self.assertEqual(self.read_doc(second, published[0]), self.read_doc(site, published[0]))
        self.assertEqual(self.read_doc(second, published[1])["articles"][0]["text"], "متن تازه")

    def test_legacy_manifest(self):
        self.write_json(self.source / "data" / "manifest.json", [{"id": "missing", "has_full_text": True}])
        site = self.root / "site"
        self.assertEqual(build_site(self.source, self.artifacts, site), 0)
        self.assertFalse(self.read_json(site / "data" / "manifest.json")[0]["has_local_doc"])

    def test_staged_html_uses_content_versioned_asset_paths(self):
        self.write_json(self.source / "data" / "manifest.json", [])
        script = self.source / "assets/app.js"
        script.write_text("old code", encoding="utf-8")
        first = self.root / "first"
        build_site(self.source, self.artifacts, first)
        script.write_text("new code", encoding="utf-8")
        second = self.root / "second"
        build_site(self.source, self.artifacts, second)
        bundles = [next((site / "assets").glob("app.*.js")) for site in (first, second)]
        self.assertNotEqual(bundles[0].name, bundles[1].name)
        for site, bundle in zip((first, second), bundles):
            html = (site / "index.html").read_text(encoding="utf-8")
            self.assertIn(f'src="./assets/{bundle.name}"', html)
            self.assertRegex(html, r'href="\./assets/styles\.[0-9a-f]{16}\.css"')
            self.assertNotIn('src="./assets/app.js"', html)
        self.assertEqual(bundles[1].read_text(encoding="utf-8"), "new code")
