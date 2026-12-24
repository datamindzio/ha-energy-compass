// S-144 c1–c4 (docs PRD §3.22, design docs/design/S-143.md §3.2–§3.4 in the ems repo): the CARD ELEMENT with the HA mock — fake `hass` in,
// the mounted shared view's DOM out. c1 centring, c2 icon position and c5 need a real layout: test-s144-layout.mjs.
// Seams: nodes `[data-node]`, device layer `[data-device-root]` / `[data-device]`, separate load `[data-sep-node]`, compact tiles `.tile`,
// hidden list `dl.sr`. Width reaches the card through ResizeObserver (< 300 px = compact).
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { testNew as test } from "./s144-red.mjs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { C3, DEV, hassOf } from "./s144-hass.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));

class FakeNode {
  constructor(tag) {
    this.tag = tag;
    this.attrs = {};
    this.children = [];
    this.dataset = {};
    this.hidden = false;
    this.parent = null;
    this.style = { cssText: "", setProperty() {} };
    this.classList = { toggle() {}, add() {}, remove() {}, contains: () => false };
    this.clientWidth = 360;
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  append(...kids) { for (const k of kids) { if (k instanceof FakeNode) k.parent = this; this.children.push(k); } }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.parent = null; }
  addEventListener() {}
  removeEventListener() {}
  getBoundingClientRect() { return { width: 360, height: 300 }; }
  set textContent(v) { this.children = [String(v)]; }
}

globalThis.Node = FakeNode;
globalThis.document = { createElement: (tag) => new FakeNode(tag), createElementNS: (ns, tag) => new FakeNode(tag), addEventListener() {}, removeEventListener() {}, visibilityState: "visible", hidden: false };
globalThis.HTMLElement = class { attachShadow() { return new FakeNode("shadow"); } };
globalThis.customElements = { defs: new Map(), get(n) { return this.defs.get(n); }, define(n, c) { this.defs.set(n, c); } };
globalThis.window = globalThis;
globalThis.requestAnimationFrame = () => 1; // the animation never ticks: the tests read the DOM the update left
globalThis.cancelAnimationFrame = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
const OBSERVERS = [];
globalThis.ResizeObserver = class { constructor(cb) { this.cb = cb; OBSERVERS.push(this); } observe() {} disconnect() {} };
await import(pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href);
const Card = customElements.get("energy-compass-flow-card");

const TYPE = "custom:energy-compass-flow-card";
function card(config, hass, width = 360) {
  const c = new Card();
  const ro = OBSERVERS.at(-1);
  c.setConfig(config);
  c.hass = hass;
  ro.cb([{ contentRect: { width } }]);
  c.resize = (w) => ro.cb([{ contentRect: { width: w } }]);
  return c;
}

// ---- reading the DOM ----
const norm = (s) => String(s).replaceAll("\u00a0", " ").replaceAll("\u202f", " ").trim();
function walk(node, fn) {
  fn(node);
  for (const k of node.children ?? []) if (typeof k !== "string") walk(k, fn);
}
const elements = (c, pred) => { const out = []; walk(c._host, (n) => { if (pred(n.attrs ?? {}, n)) out.push(n); }); return out; };
/** the words of one box, one entry per text leaf (icons and empty lines give nothing) */
const lines = (n) => n.children.flatMap((k) => (typeof k !== "string" ? lines(k) : norm(k) ? [norm(k)] : []));
const isTile = (a) => String(a.class ?? "").split(/\s+/).includes("tile");
const isBox = (a) => "data-node" in a || "data-device" in a || "data-device-root" in a || "data-sep-node" in a || isTile(a);
const boxes = (c) => elements(c, isBox);
const one = (c, pred, what) => { const found = elements(c, pred); assert.equal(found.length, 1, `one element ${what}`); return found[0]; };
const node = (c, id) => lines(one(c, (a) => a["data-node"] === id, `data-node=${id}`));
const sepNode = (c, i) => one(c, (a) => a["data-sep-node"] === String(i), `data-sep-node=${i}`);
const device = (c, i) => one(c, (a) => a["data-device"] === String(i), `data-device=${i}`);
const boxText = (c) => boxes(c).map((b) => lines(b).join(" | ")).join(" ‖ ");
/** the paragraphs a person reads outside every box and list */
const paragraphs = (c) => elements(c, (_a, n) => n.tag === "p").map((p) => lines(p).join(" ").replace(/^◌ /, ""));
const assertNoRemovedWords = (c) => {
  assert.ok(boxes(c).length >= 4, "there are boxes to read");
  for (const gone of [/niepełne/, /\b\d{4,} W\b/, /źródło/]) assert.doesNotMatch(boxText(c), gone, `no node or tile says ${gone}`);
};

// ---- c1: the node texts of S-143 criterion 3 -----------------------------------------------------------------------------------------------

for (const width of [360, 720]) {
  test(`S144_c1_C3_every_node_reads_name_and_power_and_the_battery_also_percent_at_${width}_px`, () => {
    const c = card({ type: TYPE }, hassOf(C3), width);
    assert.deepEqual(node(c, "pv"), ["PV", "3,0 kW"]);
    assert.deepEqual(node(c, "home"), ["Dom", "800 W"]);
    assert.deepEqual(node(c, "battery_charge"), ["Do baterii", "1,5 kW", "64 %"]);
    assert.deepEqual(node(c, "battery_discharge"), ["Z baterii", "0 W", "64 %"]);
    assert.deepEqual(node(c, "grid_import"), ["Z sieci", "0 W"]);
    assert.deepEqual(node(c, "grid_export"), ["Do sieci", "700 W"]);
    assertNoRemovedWords(c);
  });
}

test("S144_c1_C3_compact_tiles_read_name_power_direction_and_battery_percent", () => {
  const c = card({ type: TYPE }, hassOf(C3), 280);
  assert.deepEqual(elements(c, isTile).map(lines), [
    ["PV", "3,0 kW", "→", "produkcja"],
    ["Dom", "800 W", "←", "zużycie"],
    ["Sieć", "700 W", "↑", "oddawanie"],
    ["Bateria", "1,5 kW", "↓", "ładowanie", "64 %"],
  ]);
  assertNoRemovedWords(c);
});

test("S144_c1_separate_load_home_device_and_the_root_of_the_device_layer_read_name_and_power_only", () => {
  const c = card(
    { type: TYPE, devices: [{ entity: DEV(0), name: "Pompa ciepła", kind: "included" }, { entity: DEV(1), name: "Ładowarka EV", kind: "excluded" }] },
    hassOf({ ...C3, load: 2500, devices: [1200, 7000] }),
  );
  assert.deepEqual(lines(sepNode(c, 1)), ["Ładowarka EV", "7,0 kW"]);
  assert.deepEqual(lines(device(c, 0)), ["Pompa ciepła", "1,2 kW"]);
  assert.deepEqual(lines(one(c, (a) => "data-device-root" in a, "data-device-root")), ["Dom", "2,5 kW"]);
  assertNoRemovedWords(c);
});

test("S144_c1_nodes_without_power_say_brak_danych_and_without_soc_a_dash_never_zero", () => {
  const c = card({ type: TYPE }, hassOf({ pv: null, grid: -700, battery: null, load: null, soc: null }));
  assert.deepEqual(node(c, "pv"), ["PV", "brak danych"]);
  assert.deepEqual(node(c, "home"), ["Dom", "brak danych"]);
  assert.deepEqual(node(c, "battery_charge"), ["Do baterii", "brak danych", "—"]);
  assert.deepEqual(node(c, "battery_discharge"), ["Z baterii", "brak danych", "—"]);
  assertNoRemovedWords(c);
});

// ---- c2: the icon chosen in the card editor stays in the device's box (guard: green on v3; position: test-s144-layout.mjs) ----------------------

for (const [where, show, find] of [["separate", undefined, sepNode], ["in_Dom", "home", device]]) {
  test(`S144_c2_the_chosen_icon_stays_in_the_box_of_the_${where}_device_with_its_name_and_power`, () => {
    const c = card(
      { type: TYPE, devices: [{ entity: DEV(0), name: "Ładowarka EV", kind: "excluded", icon: "mdi:ev-station", ...(show ? { show } : {}) }] },
      hassOf({ ...C3, devices: [7000] }),
    );
    const box = find(c, 0);
    const icons = [];
    walk(box, (x) => { if (x.tag === "ha-icon") icons.push(x.attrs.icon); });
    assert.deepEqual(icons, ["mdi:ev-station"]);
    assert.deepEqual(lines(box), ["Ładowarka EV", "7,0 kW"]);
  });
}

// ---- c3: a device „poza falownikiem” with an `unavailable` entity — the sentence outside the nodes (S-143 criterion 6) ---------------------------

const HOME_SENTENCE = "Dom i Sieć nie obejmują: Sauna — brak danych.";
const GRID_SENTENCE = "Sieć nie obejmuje: Ładowarka EV — brak danych.";

for (const [where, width] of [["full", 360], ["compact", 280]]) {
  for (const [place, name, show, sentence] of [["in_Dom", "Sauna", "home", HOME_SENTENCE], ["separate", "Ładowarka EV", "separate", GRID_SENTENCE]]) {
    test(`S144_c3_${where}_unavailable_${place}_load_is_named_outside_the_nodes_and_no_node_says_niepelne`, () => {
      const config = { type: TYPE, devices: [{ entity: DEV(0), name, kind: "excluded", ...(show === "home" ? { show } : {}) }] };
      const c = card(config, hassOf({ ...C3, devices: [null] }), width);
      assert.deepEqual(paragraphs(c), [sentence], "exactly the sentence about the load; no source line in the HA card");
      assertNoRemovedWords(c);
      c.hass = hassOf({ ...C3, devices: [2000] });
      assert.deepEqual(paragraphs(c), [], "the data came back: no sentence");
    });
  }
}

// ---- c4: a card configured before the change --------------------------------------------------------------------------------------------------

/** one config per card generation (S-067, S-068, S-076, S-085 / T-998) */
const OLD_CONFIGS = {
  S067_bare: { type: TYPE },
  S067_title_theme_entry: { type: TYPE, title: "Przepływ energii", theme: "dark", entry: "a" },
  S068_devices: { type: TYPE, devices: [{ entity: DEV(0) }, { entity: DEV(1), name: "Piec", icon: "mdi:fire" }] },
  S076_kind: { type: TYPE, devices: [{ entity: DEV(0), kind: "included" }, { entity: DEV(1), name: "Piec", kind: "excluded" }] },
  S085_show: { type: TYPE, devices: [{ entity: DEV(0), kind: "excluded", show: "home" }, { entity: DEV(1), name: "Piec", kind: "excluded", show: "separate" }] },
};
const freeze = (o) => { for (const v of Object.values(o)) if (v && typeof v === "object") freeze(v); return Object.freeze(o); };

for (const [name, config] of Object.entries(OLD_CONFIGS)) {
  test(`S144_c4_${name}_config_shows_the_new_nodes_and_stays_identical`, () => {
    const before = JSON.stringify(config);
    const mine = freeze(JSON.parse(before)); // a write into the config throws
    const c = card(mine, hassOf({ ...C3, devices: [200, 300] }), 360);
    assert.deepEqual(node(c, "pv"), ["PV", "3,0 kW"]);
    assert.deepEqual(node(c, "battery_charge"), ["Do baterii", "1,5 kW", "64 %"]);
    assertNoRemovedWords(c);
    c.resize(280);
    c.resize(720);
    c.hass = hassOf({ ...C3, pv: 3100, devices: [200, 300] });
    c.getCardSize();
    assert.equal(JSON.stringify(mine), before, "the card does not rewrite its configuration");
  });
}
