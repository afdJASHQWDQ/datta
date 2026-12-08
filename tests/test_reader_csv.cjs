const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { gzipSync } = require("node:zlib");

const id = "17909947464342766425";
const doc = { id, safe_id: id, title: "قانون ملی توسعه هوش مصنوعی", article_count: 93, excerpt: "گزیده", viewer_pack: "abc" };
const articleText = 'متن فارسی، "نقل قول"\nخط دوم';
const articles = Array.from({ length: 93 }, (_, i) => ({
  id: `a${i + 1}`,
  label: `ماده ${i + 1}`,
  text: i === 0 ? articleText : i === 1 ? "=1+1" : `متن ماده ${i + 1}`,
}));

function reader(fetch) {
  const nodes = new Map();
  const downloads = [];
  const blobs = new Map();
  const node = (key) => {
    if (!nodes.has(key)) nodes.set(key, {
      classList: { add() {}, remove() {} },
      querySelectorAll: () => [],
      setAttribute() {}, addEventListener() {}, remove() {},
      click() { downloads.push({ filename: this.download, blob: blobs.get(this.href) }); },
    });
    return nodes.get(key);
  };
  const context = vm.createContext({
    fetch, AbortController, Blob, Response, DecompressionStream, setTimeout: () => {},
    URL: {
      createObjectURL(blob) { const url = `blob:${blobs.size}`; blobs.set(url, blob); return url; },
      revokeObjectURL() {},
    },
    document: {
      getElementById: node,
      createElement: (tag) => node(`new-${tag}`),
      body: { style: {}, appendChild() {} },
    },
  });
  const app = fs.readFileSync(path.join(__dirname, "../assets/app.js"), "utf8");
  vm.runInContext(app.replace("  initTheme();\n  bindEvents();\n  loadData();", "  globalThis.reader = { openReader, exportDocCsv, closeReader, state };"), context);
  return { ...context.reader, downloads, button: node("exportDocCsvBtn") };
}

function readCsv(buffer) {
  const csv = Buffer.from(buffer).toString("utf8");
  assert.equal(csv[0], "\uFEFF");
  return Array.from(csv.slice(1).matchAll(/(?:^|\r\n)((?:"(?:[^"]|"")*"(?:,|(?=\r\n)))+)/g), ([, row]) =>
    Array.from(row.matchAll(/"((?:[^"]|"")*)"/g), ([, cell]) => cell.replace(/""/g, '"')));
}

test("published pack exports all 93 articles, including rows outside the reader's filter and first page", async () => {
  const app = reader(async (url) => {
    assert.equal(url, "./data/viewer/abc.bin");
    return new Response(gzipSync(JSON.stringify({ [id]: { ...doc, articles } })));
  });
  app.state.searchMode = "fulltext";
  app.state.query = "نقل قول";
  const opening = app.openReader(doc);
  assert.equal(app.button.disabled, true);
  app.exportDocCsv();
  assert.equal(app.downloads.length, 0);
  await opening;
  assert.equal(app.button.textContent, "دانلود CSV مواد");
  app.exportDocCsv();
  const { filename, blob } = app.downloads[0];
  assert.equal(filename, `datta-${id}-articles.csv`);
  const [header, ...rows] = readCsv(await blob.arrayBuffer());
  assert.equal(rows.length, 93);
  const col = (name) => header.indexOf(name);
  assert.equal(rows[0][col("id")], id);
  assert.equal(rows[0][col("article_text")], articleText);
  assert.equal(rows[1][col("article_text")], "'=1+1");
  assert.equal(rows[92][col("article_number")], "93");
  assert.equal(rows[92][col("article_text")], "متن ماده 93");
});

test("missing payload offers a clearly labelled metadata CSV without article text", async () => {
  const app = reader(async () => new Response(null, { status: 404 }));
  await app.openReader(doc);
  assert.equal(app.button.textContent, "دانلود CSV فراداده");
  app.exportDocCsv();
  const { filename, blob } = app.downloads[0];
  assert.equal(filename, `datta-${id}-metadata.csv`);
  const [header, ...rows] = readCsv(await blob.arrayBuffer());
  assert.equal(rows.length, 1);
  assert.equal(rows[0][header.indexOf("excerpt")], "گزیده");
  assert.ok(!header.includes("article_text"));
  app.closeReader();
  assert.equal(app.button.disabled, true);
});
