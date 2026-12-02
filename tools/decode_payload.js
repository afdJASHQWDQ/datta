#!/usr/bin/env node
/**
 * Decode the TanStack Router SSR payload embedded in a datta.ir page.
 *
 * Usage: node tools/decode_payload.js <html-file> [out.json]
 *
 * Prints the router object (or writes it as JSON when out.json is given).
 * The payload is a JS object graph with $R[n] deduplication references;
 * evaluating it in a vm context whose `self` is the global resolves it fully.
 */
const fs = require("fs");
const vm = require("vm");

const file = process.argv[2];
if (!file) {
  console.error("usage: node tools/decode_payload.js <html-file> [out.json]");
  process.exit(2);
}
const html = fs.readFileSync(file, "utf-8");

// The streamed payload lives in the largest <script> block.
const scripts = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
const payload = scripts.sort((a, b) => b.length - a.length)[0];
if (!payload || !payload.includes("$_TSR")) {
  console.error("no $_TSR payload found in", file);
  process.exit(1);
}

const sandbox = { console };
sandbox.self = sandbox; // in browsers, self === window (the global)
sandbox.document = { currentScript: { remove() {} } };
vm.createContext(sandbox);
vm.runInContext(payload, sandbox, { filename: "payload.js" });

const router = sandbox.$_TSR && sandbox.$_TSR.router;
if (!router) {
  console.error("payload did not produce a router object");
  process.exit(1);
}

const out = process.argv[3];
if (out) {
  fs.writeFileSync(out, JSON.stringify(router, null, 2), "utf-8");
  console.error("wrote", out);
} else {
  console.log(JSON.stringify(router, null, 2));
}
