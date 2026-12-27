// S-067 §3.5 (T-691 dev test): the card-level states of the card, driven through `set hass` with a minimal fake DOM.
// The vendored view's own behaviour is covered by its tests in ems; here what the card decides, including which of host and status is visible.
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "node:test";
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
  get text() { return this.children.map((c) => (typeof c === "string" ? c : c.text)).join("|"); }
}

globalThis.Node = FakeNode;
globalThis.document = { createElement: (tag) => new FakeNode(tag), createElementNS: (ns, tag) => new FakeNode(tag), addEventListener() {}, removeEventListener() {}, visibilityState: "visible", hidden: false };
globalThis.HTMLElement = class { attachShadow() { return new FakeNode("shadow"); } };
globalThis.customElements = { defs: new Map(), get(n) { return this.defs.get(n); }, define(n, c) { this.defs.set(n, c); } };
globalThis.window = globalThis;
await import(pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href);
const { TEXT, LABELS } = await import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
const Card = customElements.get("energy-compass-flow-card");

const reg = (key, entry, n = key) => [`sensor.${n}_${entry}`, { entity_id: `sensor.${n}_${entry}`, platform: "energy_compass", translation_key: key, device_id: `dev_${entry}` }];
const hassOf = (entries, states = {}) => ({
  entities: Object.fromEntries(entries.flatMap((e) => ["flow_pv_power", "flow_grid_power", "flow_battery_power", "flow_load_power", "flow_battery_soc", "flow_mode"].map((k) => reg(k, e)))),
  devices: Object.fromEntries(entries.map((e) => [`dev_${e}`, { name: `EC ${e}`, primary_config_entry: e, config_entries: [e] }])),
  states,
  themes: { darkMode: false },
});
const card = (config) => {
  const c = new Card();
  c.setConfig({ type: "custom:energy-compass-flow-card", ...config });
  return c;
};
const kind = (c) => c._status.dataset.kind;

test("S067_c1_the_card_shows_loading_until_hass_and_the_registry_are_there", () => {
  const c = card({});
  assert.equal(kind(c), "loading");
  c.hass = {};
  assert.equal(kind(c), "loading");
  assert.equal(c._status.text, TEXT["card.loading"]);
});

test("S067_c1_two_entries_without_an_entry_option_ask_for_one_and_the_option_picks_it", () => {
  const c = card({});
  c.hass = hassOf(["a", "b"]);
  assert.equal(kind(c), "pick_entry");
  assert.match(c._status.text, /Wybierz instalację Energy Compass/);
  c.setConfig({ entry: "b" });
  c.hass = hassOf(["a", "b"]);
  assert.equal(kind(c), "empty", "the entry is found; no state has a number");
});

test("S067_c6_no_sensors_or_an_unknown_entry_is_the_not_found_state", () => {
  const c = card({});
  c.hass = hassOf([]);
  assert.equal(kind(c), "not_found");
  c.setConfig({ entry: "zzz" });
  c.hass = hassOf(["a"]);
  assert.equal(kind(c), "not_found");
});

test("S067_c6_all_four_powers_without_a_number_is_the_empty_state_with_the_title_kept", () => {
  const c = card({ title: "Dom" });
  const bad = { state: "unavailable", attributes: { unit_of_measurement: "W" } };
  c.hass = hassOf(["a"], Object.fromEntries(["pv_power", "grid_power", "battery_power", "load_power"].map((k) => [`sensor.flow_${k}_a`, bad])));
  assert.equal(kind(c), "empty");
  assert.equal(c._title.hidden, false);
  assert.equal(c._title.text, "Dom");
  assert.match(c._status.text, /Brak danych/);
});

test("S067_c7_the_theme_follows_hass_dark_mode_and_the_option_wins", () => {
  const c = card({});
  c.hass = { ...hassOf(["a"]), themes: { darkMode: true } };
  assert.equal(c._card.dataset.theme, "dark");
  c.setConfig({ theme: "light" });
  assert.equal(c._card.dataset.theme, "light");
});

test("S067_c3_getCardSize_and_getGridOptions", () => {
  const c = card({});
  assert.equal(c.getCardSize(), 9);
  assert.deepEqual(c.getGridOptions(), { columns: 12, min_columns: 6, rows: "auto" });
});

const POWERS = ["pv_power", "grid_power", "battery_power", "load_power"];
const live = (value, extra = {}) => ({ state: String(value), last_updated: `t${value}`, attributes: { unit_of_measurement: "W" }, ...extra });
const gone = { state: "unavailable", last_updated: "t0", attributes: { unit_of_measurement: "W" } };
const withPowers = (value) => Object.fromEntries(POWERS.map((k) => [`sensor.flow_${k}_a`, value]));

test("S067_c2_a_number_shows_the_chart_host_and_hides_the_status_and_back", () => {
  const c = card({});
  c.hass = hassOf(["a"], { ...withPowers(gone), "sensor.flow_pv_power_a": live(3000) });
  assert.equal(kind(c), "view");
  assert.equal(c._host.hidden, false, "the chart host is visible when the view is drawn");
  assert.equal(c._status.hidden, true, "no status box over the chart");
  assert.equal(c._host.children.length, 1, "the shared view is mounted into the host");
  assert.equal(c._status.children.length, 0);

  c.hass = hassOf(["a"], withPowers(gone));
  assert.equal(kind(c), "empty");
  assert.equal(c._host.hidden, true, "the host is hidden when there is no chart");
  assert.equal(c._status.hidden, false);
  assert.equal(c._host.children.length, 0, "the view is destroyed with the empty state");

  c.hass = hassOf(["a"], { ...withPowers(gone), "sensor.flow_load_power_a": live(25) });
  assert.equal(kind(c), "view", "a number again brings the chart back");
  assert.equal(c._host.hidden, false);
  assert.equal(c._status.hidden, true);
  assert.equal(c._host.children.length, 1);
});

test("S067_c2_loading_pick_and_not_found_hide_the_host_and_show_the_status", () => {
  const c = card({});
  for (const hass of [{}, hassOf(["a", "b"]), hassOf([])]) {
    c.hass = hass;
    assert.equal(c._host.hidden, true, kind(c));
    assert.equal(c._status.hidden, false, kind(c));
  }
});

test("S067_c2_reconnect_with_the_same_hass_draws_the_chart_again", () => {
  const c = card({});
  const hass = hassOf(["a"], { ...withPowers(gone), "sensor.flow_pv_power_a": live(3000) });
  c.hass = hass;
  assert.equal(kind(c), "view");
  assert.equal(c._host.children.length, 1);

  c.disconnectedCallback();
  assert.equal(c._host.children.length, 0, "the view is destroyed on disconnect");

  c.connectedCallback();
  assert.equal(kind(c), "view", "connected again: mounted again with the current hass");
  assert.equal(c._host.hidden, false);
  assert.equal(c._host.children.length, 1, "the view is mounted into the host");
  assert.ok(c._view, "a mounted view");

  c.disconnectedCallback();
  c.connectedCallback();
  c.hass = hass; // the next push with the same state objects
  assert.equal(c._host.children.length, 1);
  assert.ok(c._view);
});

// ---- S-067 c4, ADR-0010: the words of `control_off` follow `control_by` ------------------------------------------------------------------

// Red-first (T-2256): a todo until the card has the ADR-0010 words; the marker then switches itself off.
const RED_FIRST = { todo: !("card.control_off_ha" in TEXT) };
const OFF_HA = ["Sterowanie z HA wyłączone", "plan z Home Assistant nie jest teraz wykonywany"];
const OFF = ["Sterowanie wyłączone", "plan nie jest teraz wykonywany"];

let tick = 0;
const modeHass = (state, controlBy) => {
  tick += 1; // HA publishes a new state object with a new last_updated on every change, an attribute-only one too
  const attributes = { balance: false, failsafe_reason: state === "failsafe" ? "no_plan" : null };
  if (controlBy !== undefined) attributes.control_by = controlBy;
  return hassOf(["a"], {
    ...withPowers(gone), // one live power draws the chart without a ribbon: the fake DOM has no animation frames
    "sensor.flow_pv_power_a": live(3000),
    "sensor.flow_mode_a": { state, last_updated: `m${tick}`, attributes },
  });
};
const assertWords = (c, shown, hidden, label) => {
  assert.equal(kind(c), "view", label);
  assert.equal(c._host.children.length, 1, `${label}: one mounted view`);
  const text = c._host.text;
  for (const words of shown) assert.ok(text.includes(words), `${label}: shows „${words}” in ${text}`);
  for (const words of hidden) assert.ok(!text.includes(words), `${label}: does not show „${words}”`);
};

test("S067_c4_control_off_names_home_assistant_only_for_control_by_home_assistant", RED_FIRST, () => {
  const ha = card({});
  ha.hass = modeHass("control_off", "home_assistant");
  assertWords(ha, OFF_HA, OFF, "home_assistant");
  for (const controlBy of ["ems_device", undefined, "something_else"]) {
    const c = card({});
    c.hass = modeHass("control_off", controlBy);
    assertWords(c, OFF, OFF_HA, `control_by ${controlBy}`);
  }
});

test("S067_c4_a_push_that_changes_only_control_by_changes_the_words", RED_FIRST, () => {
  const c = card({});
  c.hass = modeHass("control_off", "ems_device");
  assertWords(c, OFF, OFF_HA, "ems_device first");
  c.hass = modeHass("control_off", "home_assistant");
  assertWords(c, OFF_HA, OFF, "switched to home_assistant");
  c.hass = modeHass("control_off", "ems_device");
  assertWords(c, OFF, OFF_HA, "switched back to ems_device");
  c.hass = modeHass("control_off", "home_assistant");
  c.hass = modeHass("failsafe", "ems_device");
  assertWords(c, [OFF[1]], OFF_HA, "failsafe in EMS device mode");
});

test("S067_c4_the_card_has_its_own_two_texts_and_leaves_the_panels_labels_alone", RED_FIRST, () => {
  assert.equal(TEXT["card.control_off_ha"], OFF_HA[0]);
  assert.equal(TEXT["card.not_executed_ha"], OFF_HA[1]);
  const c = card({});
  c.hass = modeHass("control_off", "home_assistant");
  assertWords(c, OFF_HA, OFF, "home_assistant");
  assert.equal(LABELS.control.off, OFF[0], "LABELS keeps the panel's words after the card used its own");
  assert.equal(LABELS.not_executed, OFF[1]);
});
