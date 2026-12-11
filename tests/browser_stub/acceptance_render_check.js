// Headless render check for the acceptance page. Feeds the real API payloads
// through the real acceptance.js in a minimal DOM stub, then asserts that the
// sheet, the side-by-side pedal/audio lanes and the anomaly table are built.
// Run with: node tests/browser_stub/acceptance_render_check.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

class FakeElement {
  constructor(id, tag) {
    this.id = id;
    this.tag = tag || "div";
    this.children = [];
    this.style = {};
    this.innerHTML = "";
    this.textContent = "";
    this.value = "";
    this.hidden = false;
    this.disabled = false;
    this.width = 720;
    this.height = 120;
    this._listeners = {};
  }
  appendChild(child) { this.children.push(child); return child; }
  append(...kids) { kids.forEach((k) => this.children.push(k)); }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  querySelector(sel) { return getById(`${this.id} ${sel}`); }
  setAttribute(k, v) { this[k] = v; }
  getContext() {
    return new Proxy({}, { get: () => () => {} });
  }
}

const elements = new Map();
function getById(id) {
  if (!elements.has(id)) elements.set(id, new FakeElement(id));
  return elements.get(id);
}

const documentStub = {
  getElementById: getById,
  querySelector: (sel) => getById(sel.replace("#", "")),
  createElement: (tag) => new FakeElement(null, tag),
  createElementNS: (ns, tag) => new FakeElement(null, tag),
};

const payload = JSON.parse(fs.readFileSync(
  path.join(__dirname, "acceptance_payload.json"), "utf8"));

let callCount = 0;
let tailFetched = false;
const sandbox = {
  document: documentStub,
  window: {},
  performance: { now: () => Date.now() },
  cancelAnimationFrame: () => {},
  requestAnimationFrame: () => 0,
  fetch: async (url) => {
    callCount += 1;
    if (url.includes("/tail")) tailFetched = true;
    let body;
    if (url === "/api/acceptance") body = payload.catalog;
    else if (url.endsWith("/inspection")) body = payload.inspection;
    else if (url.endsWith("/playback")) body = payload.playback;
    else if (url.includes("/tail")) {
      body = {
        piano_id: payload.inspection.piano_id,
        string: [0, 64, 0],
        pedal_frame: 81000,
        start_frame: 80000,
        end_frame: 83000,
        start_ms: 1666.6,
        end_ms: 1729.1,
        sample_rate: 48000,
        samples: [{ frame: 81000, amplitude: 7500 },
                  { frame: 81240, amplitude: 400 }],
      };
    } else body = {};
    return { ok: true, status: 200, json: async () => body };
  },
  console,
  Set, Map, Promise, Math, Error, JSON, Proxy, Date,
  Object, Array, String, Number, encodeURIComponent,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
const js = fs.readFileSync(path.join(
  __dirname, "..", "..", "pedal_viewer", "static", "acceptance.js"), "utf8");
vm.runInContext(js, sandbox);

function wait() { return new Promise((r) => setImmediate(r)); }

(async () => {
  for (let i = 0; i < 20 && !getById("piano-select").children.length; i++) {
    await wait();
  }
  const select = getById("piano-select");
  select.value = "PIANO-01";
  const openBtn = getById("open-piano");
  openBtn._listeners["click"][0]();
  for (let i = 0; i < 20 && getById("anom-table tbody")
      .children.length === 0; i++) {
    await wait();
  }

  const failures = [];
  if (!select.children.length) failures.push("catalog did not populate");
  if (getById("sheet-panel").hidden) failures.push("sheet panel hidden");
  if (getById("play-panel").hidden) failures.push("playback panel hidden");
  if (getById("pedal-lane").children.length === 0)
    failures.push("pedal lane empty");
  const svg = getById("audio-lane").children.find((c) => c.tag === "svg");
  if (!svg || !svg.children.length)
    failures.push("audio envelopes not drawn");
  const anomRows = getById("anom-table tbody").children;
  if (anomRows.length !== payload.inspection.anomaly_count)
    failures.push("anomaly rows mismatch");
  const releaseRows = getById("release-table tbody").children;
  const expectedReleases = payload.inspection.releases
    .reduce((n, r) => n + r.damped.length, 0);
  if (releaseRows.length !== expectedReleases)
    failures.push("release rows mismatch");
  if (getById("sign-sheet").disabled !== !payload.inspection.signable)
    failures.push("sign button state wrong");

  // Click the first anomaly row: it must fetch the tail and reveal the
  // replay box (click-to-replay of the anomalous tail).
  if (anomRows.length) {
    const clickHandlers = anomRows[0]._listeners["click"] || [];
    if (!clickHandlers.length) failures.push("anomaly row not clickable");
    else {
      clickHandlers[0]();
      for (let i = 0; i < 20 && getById("replay-box").hidden; i++) await wait();
    }
    if (getById("replay-box").hidden)
      failures.push("replay box did not open on click");
    if (!tailFetched) failures.push("tail was not fetched on click");
  }

  if (failures.length) {
    console.error("ACCEPTANCE RENDER FAILED:", failures.join("; "));
    process.exit(1);
  }
  console.log(
    `ACCEPTANCE RENDER OK: ${select.children.length} pianos, ` +
    `${svg.children.length} envelopes, ${anomRows.length} anomaly rows, ` +
    `${releaseRows.length} release rows, ${callCount} fetches, ` +
    `replay=${tailFetched}`);
})();
