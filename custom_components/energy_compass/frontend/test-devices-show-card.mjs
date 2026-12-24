// S-085 c2, c3, c4, c5 (docs/design/S-085.md §3.3, §3.4, §4, §8 D6 D7 D8 D9 D10 D11 D12 in the ems repo; S-084 §3.3 / §3.4): the CARD ELEMENT end to end —
// fake `hass` in, the mounted shared view's DOM out (flow-shared vendored by `make flow-export`; T-998, v4 by S-144). Seam (QA, from S-084 / S-085 specs):
//   a separate load is ONE element with `data-sep-node=<i>` (<i> = index in `devices` = the `<i>` of its `dev:<i>` ribbons): its node at >= 300 px, its row
//   at < 300 px; it holds the name, the value (or „brak danych") and the icon after the value; it is never inside `[data-device-root]` (the home layer).
//   Ribbons carry `data-from`, `data-to`, `data-w`; a home device is `dev:<i>` from home, Pozostałe is `rest`. Since S-143 the mark „niepełne” is only in the hidden list.
//   Width reaches the card through ResizeObserver (`contentRect.width`): 280 = compact variant, 360 / 720 = diagram.
// Real layout (no horizontal scroll, nothing overlapping at 280 / 360 / 720 px) cannot be measured in node: D13 / D14 are the designer's.
import assert from "node:assert/strict";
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
const OBSERVERS = [];
globalThis.ResizeObserver = class { constructor(cb) { this.cb = cb; OBSERVERS.push(this); } observe() {} disconnect() {} };
await import(pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href);
const Card = customElements.get("energy-compass-flow-card");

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
// `width`: the card's content width in px, delivered the way HA does (ResizeObserver): < 300 is the compact variant
const card = (devices, hass, width) => {
  const c = new Card();
  const ro = OBSERVERS[OBSERVERS.length - 1];
  c.setConfig({ type: "custom:energy-compass-flow-card", devices });
  c.hass = hass;
  c._ro = ro;
  if (width) ro.cb([{ contentRect: { width } }]);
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


const DEVICE_ROOT = (a) => "data-device-root" in a;
const sepNodes = (c) => elements(c, (a) => "data-sep-node" in a);
const sepNode = (c, i) => sepNodes(c).filter((n) => n.attrs["data-sep-node"] === String(i));
const sepOf = (c, i) => { const n = sepNode(c, i); assert.equal(n.length, 1, `one element with data-sep-node=${i} (the separate load's node / row)`); return n[0]; };
/** document-order tokens of one element: text leaves, and "<icon>" for every ha-icon */
const tokens = (n) => { const out = []; walk(n, (x) => { if (x.tag === "ha-icon") out.push("<icon>"); for (const k of x.children) if (typeof k === "string") out.push(norm(k)); }); return out; };
const serialize = (n) => (typeof n === "string" ? n : `<${n.tag} ${Object.entries(n.attrs).sort().map(([k, v]) => `${k}=${v}`).join(" ")} style=${n.style.cssText}>${n.children.map(serialize).join("")}</${n.tag}>`);
const inHomeLayer = (c) => { let found = 0; for (const root of elements(c, DEVICE_ROOT)) walk(root, (n) => { if ("data-sep-node" in (n.attrs ?? {})) found += 1; }); return found; };

const P1 = { pv: 0, grid: 1000, battery: 2000, load: 3000 };
const R2 = { pv: 5000, grid: -3000, battery: 0, load: 2000 };
const R3 = { pv: 3000, grid: 0, battery: -2000, load: 1000 };
const R4 = { pv: 0, grid: 3000, battery: 0, load: 3000 };
const PC = { entity: DEV(0), name: "Pompa ciepła" };
const EV = (i, extra = {}) => ({ entity: DEV(i), name: "Ładowarka EV", kind: "excluded", ...extra });
const NOTE_GRID = "Sieć nie obejmuje: Ładowarka EV — brak danych.";

// ---- c2 (D7): R1-R4 of PRD §3.12 with the EV „osobno” ----------------------------------------------------------------------------------------

test("S085_c2_D7_R1_card_reads_Dom_3_EV_7_Z_sieci_8_Z_baterii_2_and_EV_is_its_own_node", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 7000] }));
  const l = leaves(c);
  for (const v of ["3,0 kW", "7,0 kW", "8,0 kW", "2,0 kW"]) assert.ok(l.includes(v), `${v} in ${JSON.stringify(l)}`);
  assert.ok(!l.includes("10,0 kW"), "the EV is not in Dom");
  assert.deepEqual(ribbon(c, "battery_discharge", "home"), [2000]);
  assert.deepEqual(ribbon(c, "grid_import", "home"), [1000]);
  assert.deepEqual(ribbon(c, "grid_import", "dev:1"), [7000]);
  assert.deepEqual(toWatts(c, "dev:0"), [1200], "home layer: Pompa ciepła");
  assert.deepEqual(toWatts(c, "rest"), [1800], "home layer: Pozostałe");
  assert.equal(marks(c), 0, "nothing partial");
});

test("S085_c2_D7_R1_the_EV_is_one_element_with_its_name_and_value_outside_the_home_layer", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 7000] }));
  assert.equal(sepNodes(c).length, 1, "one separate load");
  const t = tokens(sepOf(c, 1)); // data-sep-node=1 is the list index of the EV
  assert.ok(t.includes("Ładowarka EV"), `name in ${JSON.stringify(t)}`);
  assert.ok(t.includes("7,0 kW"), `value in ${JSON.stringify(t)}`);
  assert.equal(sepNode(c, 0).length, 0, "the heat pump is a home device, no separate node");
  assert.equal(inHomeLayer(c), 0, "never inside [data-device-root]");
});

test("S085_c2_D7_R2_card_reads_Dom_2_EV_7_Z_sieci_4_PV_feeds_Dom_first_then_EV_no_export", () => {
  const c = card([EV(0)], hassOf({ ...R2, devices: [7000] }));
  const l = leaves(c);
  for (const v of ["2,0 kW", "7,0 kW", "4,0 kW"]) assert.ok(l.includes(v), `${v} in ${JSON.stringify(l)}`);
  assert.deepEqual(ribbon(c, "pv", "home"), [2000]);
  assert.deepEqual(ribbon(c, "pv", "dev:0"), [3000]);
  assert.deepEqual(ribbon(c, "grid_import", "dev:0"), [4000]);
  assert.equal(elements(c, (a) => a["data-to"] === "grid_export").length, 0, "Do sieci 0 W: no export ribbon");
  assert.deepEqual(toWatts(c, "rest"), [], "no home devices, no Pozostałe");
  assert.equal(sepNode(c, 0).length, 1);
});

test("S085_c2_D7_R3_card_reads_Dom_1_Do_baterii_2_EV_7_Z_sieci_7_PV_charges_before_the_EV_takes_the_rest_from_the_grid", () => {
  const c = card([EV(0)], hassOf({ ...R3, devices: [7000] }));
  const l = leaves(c);
  for (const v of ["1,0 kW", "2,0 kW"]) assert.ok(l.includes(v), `${v} in ${JSON.stringify(l)}`);
  assert.ok(l.filter((x) => x === "7,0 kW").length >= 2, `EV and Z sieci both 7,0 kW in ${JSON.stringify(l)}`);
  assert.deepEqual(ribbon(c, "pv", "home"), [1000]);
  assert.deepEqual(ribbon(c, "pv", "battery_charge"), [2000]);
  assert.deepEqual(ribbon(c, "grid_import", "dev:0"), [7000]);
});

test("S085_c2_D7_R4_card_reads_Dom_7_EV_7_Z_sieci_14_with_the_sauna_w_domu_under_Dom", () => {
  const c = card([EV(0), { entity: DEV(1), name: "Sauna", kind: "excluded", show: "home" }], hassOf({ ...R4, devices: [7000, 4000] }));
  const l = leaves(c);
  for (const v of ["7,0 kW", "14,0 kW"]) assert.ok(l.includes(v), `${v} in ${JSON.stringify(l)}`);
  assert.deepEqual(ribbon(c, "grid_import", "home"), [7000]);
  assert.deepEqual(ribbon(c, "grid_import", "dev:0"), [7000]);
  assert.deepEqual(toWatts(c, "dev:1"), [4000], "the sauna is under Dom");
  assert.deepEqual(toWatts(c, "rest"), [3000], "Pozostałe 3,0 kW");
  assert.deepEqual(sepNodes(c).map((n) => n.attrs["data-sep-node"]), ["0"], "only the EV is separate");
  assert.equal(inHomeLayer(c), 0);
});

test("S085_c2_D7_R1_with_the_EV_show_home_is_the_S076_view_Dom_10_Z_sieci_8_EV_under_Dom_and_no_separate_node", () => {
  const c = card([PC, EV(1, { show: "home" })], hassOf({ ...P1, devices: [1200, 7000] }));
  const l = leaves(c);
  for (const v of ["10,0 kW", "8,0 kW", "2,0 kW"]) assert.ok(l.includes(v), `${v} in ${JSON.stringify(l)}`);
  assert.deepEqual(toWatts(c, "dev:0"), [1200]);
  assert.deepEqual(toWatts(c, "dev:1"), [7000]);
  assert.deepEqual(toWatts(c, "rest"), [1800]);
  assert.equal(sepNodes(c).length, 0, "no separate node");
});

test("S085_c2_changing_show_in_the_config_re_renders_the_card_with_the_new_layout", () => {
  const hass = hassOf({ ...P1, devices: [1200, 7000] });
  const c = card([PC, EV(1, { show: "home" })], hass);
  assert.ok(leaves(c).includes("10,0 kW"));
  c.setConfig({ type: "custom:energy-compass-flow-card", devices: [PC, EV(1)] });
  c.hass = hass;
  assert.ok(leaves(c).includes("3,0 kW"), "now osobno: Dom 3,0 kW");
  assert.equal(sepNodes(c).length, 1);
});

test("S085_c2_a_separate_load_has_no_dev_ribbon_from_home_and_the_accessibility_words_still_say_obok_Domu", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 7000] }));
  assert.equal(elements(c, (a) => a["data-from"] === "home" && a["data-to"] === "dev:1").length, 0, "the EV is not fed from Dom");
  // the hidden list reads "<name>, <rodzaj>: <value>": one text/aria-label, or a name leaf followed by a value leaf (dt / dd)
  const l = leaves(c);
  const all = [...l, ...l.slice(1).map((v, i) => `${l[i].replace(/: $/, "")}: ${v}`)];
  walk(c._host, (n) => { for (const v of Object.values(n.attrs ?? {})) all.push(norm(v)); });
  assert.ok(all.some((x) => x.includes("Ładowarka EV, obok Domu: 7,0 kW (7000 W)")), "row words: name, rodzaj, value");
});

// ---- D6: `show` never breaks the card ---------------------------------------------------------------------------------------------------------

for (const bad of ["separate", "obok", 1, null, []]) {
  test(`S085_D6_setConfig_with_show_${JSON.stringify(bad)}_does_not_throw_and_the_card_is_as_without_show`, () => {
    const hass = hassOf({ ...P1, devices: [1200, 7000] });
    const plain = card([PC, EV(1)], hass);
    const c = new Card();
    assert.doesNotThrow(() => c.setConfig({ type: "custom:energy-compass-flow-card", devices: [PC, EV(1, { show: bad })] }));
    c.hass = hass;
    assert.equal(serialize(c._host), serialize(plain._host), "same view as without show (osobno)");
  });
}

// ---- c3 (D8): old configs and cards without excluded devices are as before -----------------------------------------------------------------

test("S085_c3_D8_an_old_config_with_the_EV_excluded_and_no_show_is_osobno_the_R1_view_not_the_S076_Dom_10", () => {
  const c = card([PC, { entity: DEV(1), name: "Ładowarka EV", kind: "excluded" }], hassOf({ ...P1, devices: [1200, 7000] }));
  assert.ok(leaves(c).includes("3,0 kW"), "Dom 3,0 kW");
  assert.ok(!leaves(c).includes("10,0 kW"));
  assert.equal(sepNodes(c).length, 1);
});

for (const [label, devices] of [
  ["only_included", [{ entity: DEV(0), name: "Pompa ciepła", kind: "included" }, { entity: DEV(1), name: "Piec", kind: "included" }]],
  ["no_kind", [{ entity: DEV(0), name: "Pompa ciepła" }, { entity: DEV(1), name: "Piec" }]],
]) {
  test(`S085_c3_D8_${label}_cards_render_the_same_with_a_stale_show_home_or_separate`, () => {
    const hass = hassOf({ ...P1, devices: [1200, 700] });
    const plain = card(devices, hass);
    for (const show of ["home", "separate"]) {
      const c = card(devices.map((d) => ({ ...d, show })), hass);
      assert.equal(serialize(c._host), serialize(plain._host), `show ${show} on an included / kind-less entry is ignored`);
    }
    assert.equal(sepNodes(plain).length, 0);
    assert.deepEqual(toWatts(plain, "rest"), [1100]);
  });
}

test("S085_c3_D8_a_card_with_no_devices_has_no_separate_node_and_no_device_layer", () => {
  const c = card([], hassOf({ ...P1 }));
  assert.equal(sepNodes(c).length, 0);
  assert.deepEqual(toWatts(c, "rest"), []);
});

// ---- c4 (D9): a separate load without a number or under 20 W ------------------------------------------------------------------------------------

for (const dead of ["unavailable", "unknown"]) {
  test(`S085_c4_D9_the_EV_osobno_${dead}_is_brak_danych_without_a_ribbon_Dom_not_marked_and_the_note_names_it`, () => {
    const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, gone(dead)] }));
    const l = leaves(c);
    assert.ok(l.includes("3,0 kW"), "Dom 3,0 kW");
    assert.ok(l.includes("brak danych"), "„brak danych”");
    assert.ok(tokens(sepOf(c, 1)).includes("brak danych"), "in the EV's own node");
    assert.deepEqual(toWatts(c, "dev:1"), [], "no ribbon for the EV");
    assert.equal(marks(c), 2, `the hidden list says „niepełne” for Z sieci and Do sieci only, not Dom (got ${marks(c)})`);
    assert.equal(boxMarks(c), 0, "no node says „niepełne” (S-143 c6)");
    assert.equal(l.filter((x) => x === NOTE_GRID).length, 1, `the note, exactly once, in ${JSON.stringify(l)}`);
    assert.ok(!l.some((x) => x.startsWith("Dom i Sieć")), "not the Dom-and-Sieć note");
  });
}

test("S085_c4_D9_the_EV_osobno_12_W_shows_12_W_and_has_no_ribbon", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 12] }));
  assert.ok(tokens(sepOf(c, 1)).includes("12 W"), JSON.stringify(tokens(sepOf(c, 1))));
  assert.deepEqual(toWatts(c, "dev:1"), [], "under 20 W: no ribbon");
  assert.equal(marks(c), 0, "a small load is not missing data");
});

test("S085_c4_D9_the_EV_osobno_coming_back_clears_the_marks_and_the_note", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, gone()] }));
  assert.equal(marks(c), 2);
  c.hass = hassOf({ ...P1, devices: [1200, 7000] });
  assert.equal(marks(c), 0);
  assert.ok(!leaves(c).includes(NOTE_GRID));
  assert.equal(elements(c, (a) => a["data-from"] === "home" && a["data-to"] === "dev:1").length, 0, "separate: still no ribbon from Dom");
  assert.deepEqual(ribbon(c, "grid_import", "dev:1"), [7000]);
});

test("S085_c4_D9_a_home_EV_without_data_is_still_the_S076_view_Dom_and_Sieć_marked", () => {
  const c = card([PC, EV(1, { show: "home" })], hassOf({ ...P1, devices: [1200, gone()] }));
  assert.ok(marks(c) >= 3, `the hidden list marks Dom, Z sieci and Do sieci (got ${marks(c)})`);
  assert.equal(boxMarks(c), 0, "no node says „niepełne” (S-143 c6)");
  assert.ok(leaves(c).includes("Dom i Sieć nie obejmują: Ładowarka EV — brak danych."));
});

// ---- c5 / D10: getCardSize ---------------------------------------------------------------------------------------------------------------------

const sizeOf = (devices, width) => card(devices, hassOf({ ...P1, devices: devices.map(() => 500) }), width).getCardSize();
const inc = (i) => ({ entity: DEV(i), kind: "included" });
const sep = (i) => ({ entity: DEV(i), kind: "excluded" });
const home = (i) => ({ entity: DEV(i), kind: "excluded", show: "home" });
const many = (n, make, from = 0) => Array.from({ length: n }, (_, k) => make(from + k));

for (const [n, full, compact] of [[1, 11, 9], [2, 12, 9], [6, 17, 11]]) {
  test(`S085_D10_getCardSize_with_${n}_separate_device${n > 1 ? "s" : ""}_is_${full}_full_and_${compact}_compact`, () => {
    assert.equal(sizeOf(many(n, sep)), full, "full");
    assert.equal(sizeOf(many(n, sep), 280), compact, "compact (280 px)");
  });
}

test("S085_D10_getCardSize_with_1_separate_and_2_in_Dom_is_15_full_and_11_compact", () => {
  const devices = [sep(0), home(1), inc(2)];
  assert.equal(sizeOf(devices), 15);
  assert.equal(sizeOf(devices, 280), 11);
});

test("S085_D10_getCardSize_with_everything_in_Dom_is_todays_number_whether_included_or_excluded_w_domu", () => {
  for (const n of [1, 2, 3, 6]) {
    for (const width of [undefined, 280]) {
      const today = sizeOf(many(n, inc), width);
      assert.equal(sizeOf(many(n, home), width), today, `${n} excluded „w domu” = ${n} included (${width ?? "full"})`);
    }
  }
  assert.equal(sizeOf(many(3, inc)), 14, "S-068: 9 + 5");
  assert.equal(sizeOf([]), 9);
  assert.equal(sizeOf([], 280), 7);
});

// ---- D12: the icon of a separate load -----------------------------------------------------------------------------------------------------------

test("S085_D12_a_separate_device_with_an_icon_has_one_aria_hidden_icon_in_its_node_after_the_value", () => {
  const c = card([PC, EV(1, { icon: "mdi:ev-station" })], hassOf({ ...P1, devices: [1200, 7000] }));
  const n = sepOf(c, 1);
  const icons = []; // [ha-icon, hidden]: hidden = the icon or a wrapper inside the node carries aria-hidden="true"
  const visit = (x, hidden) => { const h = hidden || x.attrs?.["aria-hidden"] === "true"; if (x.tag === "ha-icon") icons.push([x, h]); for (const k of x.children ?? []) if (typeof k !== "string") visit(k, h); };
  visit(n, false);
  assert.equal(icons.length, 1, "exactly one icon element");
  assert.equal(icons[0][0].attrs.icon, "mdi:ev-station");
  assert.equal(icons[0][1], true, "decorative: aria-hidden");
  const t = tokens(n);
  assert.ok(t.indexOf("<icon>") > t.indexOf("7,0 kW"), `icon after the value in ${JSON.stringify(t)}`);
});

test("S085_D12_a_separate_device_without_an_icon_has_no_icon_element", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 7000] }));
  assert.ok(!tokens(sepOf(c, 1)).includes("<icon>"));
});

test("S085_D12_in_the_compact_variant_a_separate_device_row_shows_no_icon", () => {
  const c = card([PC, EV(1, { icon: "mdi:ev-station" })], hassOf({ ...P1, devices: [1200, 7000] }), 280);
  const n = sepOf(c, 1); // the compact row is the data-sep-node element
  assert.ok(!tokens(n).includes("<icon>"), "no icon in compact");
  assert.ok(tokens(n).includes("Ładowarka EV") && tokens(n).includes("7,0 kW"));
});

// ---- c5 / D11: compact order, 280 / 360 / 720, six separate devices ----------------------------------------------------------------------------

test("S085_D11_compact_card_with_one_separate_and_one_included_device_has_Urządzenia_obok_Domu_above_Urządzenia_w_domu", () => {
  const c = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 7000] }), 280);
  const l = leaves(c);
  const sepAt = l.indexOf("Urządzenia obok Domu");
  const homeAt = l.indexOf("Urządzenia w domu");
  assert.ok(sepAt >= 0, `„Urządzenia obok Domu” in ${JSON.stringify(l)}`);
  assert.ok(homeAt >= 0, "„Urządzenia w domu”");
  assert.ok(sepAt < homeAt, "separate list first, the home list explains Dom's tile");
  assert.equal(l.filter((x) => x === "Urządzenia obok Domu").length, 1);
});

test("S085_D11_the_device_layer_heading_is_Urządzenia_w_domu_as_soon_as_a_separate_load_exists_and_the_compact_heading_is_absent_without_one", () => {
  const withSep = card([PC, EV(1)], hassOf({ ...P1, devices: [1200, 7000] }));
  assert.ok(leaves(withSep).includes("Urządzenia w domu"), "the layer under Dom is named „w domu”");
  const none = card([PC, { entity: DEV(1), name: "Piec" }], hassOf({ ...P1, devices: [1200, 700] }), 280);
  assert.ok(!leaves(none).includes("Urządzenia obok Domu"), "no separate list without separate loads");
});

const SIX = ["Ładowarka EV", "Sauna", "Pompa basenowa", "Warsztat", "Studnia głębinowa", "Domek gościnny"].map((name, i) => ({ entity: DEV(i), name, kind: "excluded", ...(i < 2 ? { icon: "mdi:flash" } : {}) }));

for (const width of [280, 360, 720]) {
  test(`S085_c5_six_separate_devices_at_${width}_px_each_have_a_node_with_the_whole_name_and_its_value`, () => {
    const watts = [7000, 2200, 800, 450, 300, 90];
    const c = card(SIX, hassOf({ pv: 0, grid: 12000, battery: 0, load: 1000, devices: watts }), width);
    assert.deepEqual(sepNodes(c).map((n) => n.attrs["data-sep-node"]), ["0", "1", "2", "3", "4", "5"], "one node / row per device, in list order");
    const want = ["7,0 kW", "2,2 kW", "800 W", "450 W", "300 W", "90 W"];
    sepNodes(c).forEach((n, i) => {
      const t = tokens(n);
      assert.ok(t.includes(SIX[i].name), `${width} px: name „${SIX[i].name}” whole in ${JSON.stringify(t)}`);
      assert.ok(t.includes(want[i]), `${width} px: value ${want[i]} in ${JSON.stringify(t)}`);
    });
    assert.equal(inHomeLayer(c), 0);
    if (width >= 300) for (const i of [0, 1, 2, 3, 4, 5]) assert.equal(toWatts(c, `dev:${i}`).length >= 1, true, `${width} px: ribbon to dev:${i}`);
    else assert.equal(elements(c, (a) => "data-to" in a).length, 0, "compact: no ribbons");
  });
}
