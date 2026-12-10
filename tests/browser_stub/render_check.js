// Headless render check: minimal DOM stubs + real API payload, verifies the
// viewer's render functions build lanes, pedal bands and the stop-order list
// without throwing. Run with: node tests/browser_stub/render_check.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

class FakeElement {
  constructor(id) {
    this.id = id;
    this.children = [];
    this.style = {};
    this.innerHTML = "";
    this.textContent = "";
    this.hidden = false;
    this.value = "0";
    this._listeners = {};
  }
  appendChild(child) { this.children.push(child); return child; }
  append(...kids) { kids.forEach((k) => this.children.push(k)); }
  addEventListener(type, fn) {
    (this._listeners[type] ||= []).push(fn);
  }
  querySelector(sel) { return new FakeElement(sel); }
}

const elements = new Map();
function getById(id) {
  if (!elements.has(id)) elements.set(id, new FakeElement(id));
  return elements.get(id);
}

const documentStub = {
  getElementById: getById,
  querySelector: (sel) => getById(sel.replace("#", "")),
  createElement: (tag) => new FakeElement(tag),
};

const payloadPath = path.join(__dirname, "rehearsal_payload.json");
const payload = JSON.parse(fs.readFileSync(payloadPath, "utf8"));

const sandbox = {
  document: documentStub,
  fetch: async () => ({
    ok: true,
    json: async () => payload,
  }),
  console,
};
vm.createContext(sandbox);
const appJs = fs.readFileSync(
  path.join(__dirname, "..", "..", "pedal_viewer", "static", "app.js"),
  "utf8");
vm.runInContext(appJs, sandbox);

setImmediate(() => {
  const timeline = getById("timeline");
  const pedalBands = getById("pedal-bands");
  const stopOrder = getById("stop-order");
  const tableBody = getById("note-table").querySelector("tbody");

  const laneCount = timeline.children.filter(
    (el) => el.className === "lane").length;
  const bandCount = pedalBands.children.length;
  const stopItems = stopOrder.children.length;
  const marks = timeline.children
    .flatMap((lane) => lane.children.find((c) => c.className === "lane-track")
      ?.children || [])
    .filter((mark) => String(mark.className).startsWith("mark"));
  const liftMarks = marks.filter((m) => m.className === "mark lift").length;
  const stopMarks = marks.filter((m) => m.className === "mark stop").length;

  const failures = [];
  if (laneCount === 0) failures.push("no note lanes rendered");
  if (bandCount !== 2) failures.push(`expected 2 pedal bands, got ${bandCount}`);
  if (stopItems !== payload.notes.length)
    failures.push("stop order list length mismatch");
  if (stopMarks !== payload.notes.length)
    failures.push("every note needs a stop mark");
  if (liftMarks === 0) failures.push("expected lift markers for held notes");

  if (failures.length) {
    console.error("RENDER CHECK FAILED:", failures.join("; "));
    process.exit(1);
  }
  console.log(
    `RENDER OK: ${laneCount} lanes, ${bandCount} pedal bands, ` +
    `${liftMarks} lift marks, ${stopMarks} stop marks, ` +
    `${stopItems} stop-order entries`);
});
