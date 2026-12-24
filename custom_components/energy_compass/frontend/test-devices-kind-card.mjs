// S-076 c2, c3, c4 (docs/design/S-076.md §3.1, §8 D3 D4 D5 D7 in the ems repo): the CARD ELEMENT end to end — fake `hass` in, the mounted shared view's
// DOM out (same minimal fake DOM as test-card-states.mjs; the vendored view is flow-shared v3 after `make flow-export`).
// What is read from the view (names from the spec, §8 D3 / D5 / D7): ribbon elements carry `data-from`, `data-to`, `data-w` (devices as `dev:<i>`,
// the rest as `rest`); node values are text leaves in „3,0 kW" format; the node mark is the leaf „niepełne"; the note is one text leaf; the
// accessibility rows carry the device words (read from text leaves or aria-label values).
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "./s144-red.mjs";
import { fileURLToPath, pathToFileURL } from "node:url";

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
globalThis.requestAnimationFrame = () => 1; // the view's animation never ticks: the tests read the DOM the update left
globalThis.cancelAnimationFrame = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
await import(pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href);
const Card = customElements.get("energy-compass-flow-card");
const CASES = () => JSON.parse(readFileSync(join(HERE, "flow", "flow-rule.cases.json"), "utf8"));

const reg = (key, entry) => [`sensor.${key}_${entry}`, { entity_id: `sensor.${key}_${entry}`, platform: "energy_compass", translation_key: key, device_id: `dev_${entry}` }];
const FLOW_KEYS = ["flow_pv_power", "flow_grid_power", "flow_battery_power", "flow_load_power", "flow_battery_soc", "flow_mode"];
const live = (value, unit = "W", extra = {}) => ({ state: String(value), last_updated: `t${value}`, attributes: { unit_of_measurement: unit, ...extra } });
const gone = (state = "unavailable") => ({ state, last_updated: `g${state}`, attributes: { unit_of_measurement: "W", friendly_name: "Friendly 1" } });
const DEV = (i) => `sensor.device_${i}_power`;

function hassOf({ pv, grid, battery, load, devices = [] }) {
  const states = {
    "sensor.flow_pv_power_a": pv === null ? gone() : live(pv),
    "sensor.flow_grid_power_a": grid === null ? gone() : live(grid),
    "sensor.flow_battery_power_a": battery === null ? gone() : live(battery),
    "sensor.flow_load_power_a": load === null ? gone() : live(load),
    "sensor.flow_battery_soc_a": live(50, "%"),
  };
  devices.forEach((d, i) => { states[DEV(i)] = typeof d === "object" && d !== null ? d : d === null ? gone() : live(d, "W", { friendly_name: `Friendly ${i}` }); });
  return {
    entities: Object.fromEntries(FLOW_KEYS.map((k) => reg(k, "a"))),
    devices: { dev_a: { name: "EC a", primary_config_entry: "a", config_entries: ["a"] } },
    states,
    themes: { darkMode: false },
  };
}
const card = (devices, hass) => {
  const c = new Card();
  c.setConfig({ type: "custom:energy-compass-flow-card", devices });
  c.hass = hass;
  return c;
};

const norm = (s) => String(s).replaceAll("\u00a0", " ").replaceAll("\u202f", " ");
function walk(node, fn) {
  fn(node);
  for (const k of node.children ?? []) if (typeof k !== "string") walk(k, fn);
}
const leaves = (c) => { const out = []; walk(c._host, (n) => { for (const k of n.children) if (typeof k === "string") out.push(norm(k)); }); return out; };
const elements = (c, pred) => { const out = []; walk(c._host, (n) => { if (pred(n.attrs ?? {})) out.push(n); }); return out; };
const ribbon = (c, from, to) => elements(c, (a) => a["data-from"] === from && a["data-to"] === to).map((e) => Number(e.attrs["data-w"]));
const toWatts = (c, to) => elements(c, (a) => a["data-to"] === to).map((e) => Number(e.attrs["data-w"]));
const allText = (c) => { const out = leaves(c); walk(c._host, (n) => { for (const v of Object.values(n.attrs ?? {})) out.push(norm(v)); }); return out; };
// S-143 / S-144: no box says „niepełne” any more; the hidden list for screen readers keeps it (S-143 c10)
const marks = (c) => { let n = 0; walk(c._host, (x) => { if (x.tag === "dd") n += x.children.filter((k) => typeof k === "string" && /, niepełne$/.test(norm(k))).length; }); return n; };
const boxMarks = (c) => { let n = 0; for (const box of elements(c, (a) => "data-node" in a || "data-device" in a || "data-device-root" in a || "data-sep-node" in a)) walk(box, (x) => { n += x.children.filter((k) => typeof k === "string" && norm(k).includes("niepełne")).length; }); return n; };

const P1 = { pv: 0, grid: 1000, battery: 2000, load: 3000 };
const P2 = { pv: 5000, grid: -3000, battery: 0, load: 2000 };
// S-085 §9 (qa): an excluded device in these S-076 cases is „w domu” (the default is now „osobno”)
const cfg = (...kinds) => kinds.map((k, i) => ({ entity: DEV(i), ...(k === undefined ? {} : { kind: k }), ...(k === "excluded" ? { show: "home" } : {}) }));
const NOTE_BOTH = "Dom i Sieć nie obejmują: Friendly 1 — brak danych.";

// ---- c2 (D3): P1 and P2 in the card ----------------------------------------------------------------------------------------------------------

test("S076_c2_D3_P1_card_reads_Dom_10_Sieć_8_Baterii_2_and_the_device_ribbons", () => {
  const c = card(cfg(undefined, "excluded"), hassOf({ ...P1, devices: [1200, 7000] }));
  const l = leaves(c);
  assert.ok(l.includes("10,0 kW"), `Dom 10,0 kW in ${JSON.stringify(l)}`);
  assert.ok(l.includes("8,0 kW"), "Z sieci 8,0 kW");
  assert.ok(l.includes("2,0 kW"), "Z baterii 2,0 kW");
  assert.deepEqual(toWatts(c, "dev:0"), [1200]);
  assert.deepEqual(toWatts(c, "dev:1"), [7000]);
  assert.deepEqual(toWatts(c, "rest"), [1800], "Pozostałe 1,8 kW");
  assert.deepEqual(ribbon(c, "grid_import", "home"), [8000]);
  assert.deepEqual(ribbon(c, "battery_discharge", "home"), [2000]);
  assert.equal(marks(c), 0, "nothing partial");
});

test("S076_c2_D3_P2_card_reads_Dom_9_Sieć_4_no_export_ribbon", () => {
  const c = card(cfg("excluded"), hassOf({ ...P2, devices: [7000] }));
  const l = leaves(c);
  assert.ok(l.includes("9,0 kW"), "Dom 9,0 kW");
  assert.ok(l.includes("4,0 kW"), "Z sieci 4,0 kW");
  assert.equal(elements(c, (a) => a["data-to"] === "grid_export").length, 0, "no export ribbon");
  assert.deepEqual(ribbon(c, "pv", "home"), [5000]);
  assert.deepEqual(ribbon(c, "grid_import", "home"), [4000]);
  assert.deepEqual(toWatts(c, "dev:0"), [7000]);
  assert.deepEqual(toWatts(c, "rest"), [2000]);
});

test("S076_c2_D3_the_same_P1_states_with_the_EV_included_give_Dom_3_not_10", () => {
  const c = card(cfg(undefined, undefined), hassOf({ ...P1, devices: [1200, 7000] }));
  assert.ok(leaves(c).includes("3,0 kW"));
  assert.ok(!leaves(c).includes("10,0 kW"));
  assert.deepEqual(toWatts(c, "rest"), [0].filter(() => false), "Pozostałe 0 W is not drawn");
});

test("S076_c2_a_new_config_with_kind_re_renders_the_card_with_the_new_numbers", () => {
  const hass = hassOf({ ...P1, devices: [1200, 7000] });
  const c = card(cfg(undefined, undefined), hass);
  assert.ok(leaves(c).includes("3,0 kW"));
  c.setConfig({ type: "custom:energy-compass-flow-card", devices: cfg(undefined, "excluded") });
  c.hass = hass;
  assert.ok(leaves(c).includes("10,0 kW"), "setConfig with the same hass re-renders (S-076 §3.2)");
});

// ---- D7: the accessibility words ---------------------------------------------------------------------------------------------------------------

// the row of the hidden list is "<name>, <rodzaj>: <value>": one text/aria-label, or a name leaf followed by a value leaf (dt / dd)
const rows = (c) => {
  const l = leaves(c);
  return [...allText(c), ...l.slice(1).map((v, i) => `${l[i].replace(/: $/, "")}: ${v}`)];
};

test("S076_D7_the_accessibility_list_says_which_device_is_outside_the_inverter_and_a_device_without_kind_says_nothing_extra", () => {
  const c = card([{ entity: DEV(0), name: "Pompa ciepła" }, { entity: DEV(1), name: "Ładowarka EV", kind: "excluded", show: "home" }], hassOf({ ...P1, devices: [1200, 7000] }));
  const r = rows(c);
  assert.ok(r.some((x) => x.includes("Ładowarka EV, poza falownikiem: 7,0 kW (7000 W)")), "excluded row");
  assert.ok(r.some((x) => x.includes("Pompa ciepła: 1,2 kW (1200 W)")), "device without kind");
  assert.ok(!r.some((x) => x.includes("Pompa ciepła, ")), "no „, <rodzaj>” for a device without kind (c3)");
});

test("S076_D7_an_explicit_included_device_is_read_as_w_zuzyciu_falownika", () => {
  const c = card([{ entity: DEV(0), name: "Pompa ciepła", kind: "included" }], hassOf({ ...P1, devices: [1200] }));
  assert.ok(rows(c).some((x) => x.includes("Pompa ciepła, w zużyciu falownika: 1,2 kW (1200 W)")));
});

// ---- c4 (D5): an excluded device without a number ---------------------------------------------------------------------------------------------

for (const dead of ["unavailable", "unknown"]) {
  test(`S076_c4_D5_P1_with_the_EV_${dead}_Dom_3_Sieć_1_partial_in_the_list_only_and_the_note_names_the_device`, () => {
    const hass = hassOf({ ...P1, devices: [1200, gone(dead)] });
    const c = card(cfg(undefined, "excluded"), hass);
    const l = leaves(c);
    assert.ok(l.includes("3,0 kW"), "Dom 3,0 kW");
    assert.ok(l.includes("1,0 kW"), "Z sieci 1,0 kW");
    assert.ok(marks(c) >= 3, `the hidden list says „niepełne” for Dom, Z sieci and Do sieci (got ${marks(c)})`);
    assert.equal(boxMarks(c), 0, "no node says „niepełne” (S-143 c6)");
    assert.equal(l.filter((x) => x === NOTE_BOTH).length, 1, `the note, exactly once, in ${JSON.stringify(l)}`);
    assert.ok(l.includes("brak danych"), "EV node „brak danych”");
    assert.deepEqual(toWatts(c, "dev:1"), [], "no ribbon for the EV");
    assert.deepEqual(toWatts(c, "dev:0"), [1200]);
    assert.deepEqual(toWatts(c, "rest"), [1800]);
  });
}

test("S076_c4_D5_with_the_load_sensor_down_too_the_note_says_Sieć_only_and_Dom_has_no_mark", () => {
  const c = card(cfg(undefined, "excluded"), hassOf({ ...P1, load: null, devices: [1200, gone()] }));
  const l = leaves(c);
  assert.ok(l.includes("Sieć nie obejmuje: Friendly 1 — brak danych."), `in ${JSON.stringify(l)}`);
  assert.ok(!l.includes(NOTE_BOTH));
  assert.ok(marks(c) >= 1 && marks(c) < 3, "the hidden list marks the grid rows, Dom not");
  assert.equal(boxMarks(c), 0, "no node says „niepełne” (S-143 c6)");
  assert.ok(l.includes("brak danych"), "Dom „brak danych”");
});

test("S076_c4_D5_the_EV_back_to_7000_clears_the_marks_and_the_note", () => {
  const c = card(cfg(undefined, "excluded"), hassOf({ ...P1, devices: [1200, gone()] }));
  assert.ok(marks(c) >= 3);
  c.hass = hassOf({ ...P1, devices: [1200, 7000] });
  assert.equal(marks(c), 0, "no „niepełne”");
  assert.ok(!leaves(c).includes(NOTE_BOTH), "no note");
  assert.ok(leaves(c).includes("10,0 kW"));
});

test("S076_c4_D5_two_excluded_devices_without_a_number_are_named_in_config_order_joined_with_a_comma", () => {
  const c = card([{ entity: DEV(0), name: "Ładowarka EV", kind: "excluded", show: "home" }, { entity: DEV(1), name: "Sauna", kind: "excluded", show: "home" }, { entity: DEV(2) }], hassOf({ ...P1, devices: [gone(), gone("unknown"), 300] }));
  assert.ok(leaves(c).includes("Dom i Sieć nie obejmują: Ładowarka EV, Sauna — brak danych."), JSON.stringify(leaves(c)));
});

test("S076_c4_D5_an_included_device_without_a_number_is_brak_danych_without_niepelne_and_without_a_note", () => {
  const c = card(cfg(undefined, undefined), hassOf({ ...P1, devices: [gone(), 500] }));
  assert.equal(marks(c), 0);
  assert.ok(!leaves(c).some((x) => x.includes("nie obejmuj")));
  assert.ok(leaves(c).includes("brak danych"));
});

// ---- c3 (D4): an old config renders exactly what the S-068 card rendered ---------------------------------------------------------------------
// Regression guard, GREEN today by design (c3 = „looks and counts as before"): the sha256 of the card's mounted view DOM for every S068_* case, taken
// from the flow-shared v4 view (vendored byte for byte; S-144). Against the S-068 v1 snapshots the differences are the `title=<name>` attribute the shared view adds to the device name spans and the device node, and (v3) one aria-hidden measuring probe `<div aria-hidden=true class=prb>` — not card changes; entries without `kind` are otherwise identical. The seventh-device case is covered by the adapter tests — the card refuses 7 entries. If the view's DOM changes for a config without kind, this fails.

const serialize = (n) => (typeof n === "string" ? n : `<${n.tag} ${Object.entries(n.attrs).sort().map(([k, v]) => `${k}=${v}`).join(" ")} style=${n.style.cssText}>${n.children.map(serialize).join("")}</${n.tag}>`);
const sha = (s) => createHash("sha256").update(s).digest("hex").slice(0, 16);
const S068_DOM = {
  S068_devices_rest_500: "86d96e3c3a1c7622",
  S068_device_above_home_rest_zero_not_drawn: "e8ff8bccc84bef3c",
  S068_unavailable_device_not_in_sum: "4a658f4fcc9468e9",
  S068_small_device_value_shown_ribbon_hidden: "133c1c2569906fa0",
  S068_no_devices_no_rest_node: "b360c7d1466d1769",
  S068_null_home_rest_no_data: "910101601be25057",
};

for (const name of Object.keys(S068_DOM)) {
  test(`S076_c3_D4_${name}_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot`, () => {
    const cs = CASES().cases.find((x) => x.name === name);
    assert.ok(cs, name);
    const watts = cs.in.devices.map((d) => d.p_w);
    const c = card(watts.map((_, i) => ({ entity: DEV(i) })), hassOf({ pv: cs.in.pv_w, grid: cs.in.grid_w, battery: cs.in.battery_w, load: cs.in.load_w, devices: watts }));
    assert.equal(sha(serialize(c._host)), S068_DOM[name], `${name}: the mounted view's DOM changed for a config without kind`);
  });
}
