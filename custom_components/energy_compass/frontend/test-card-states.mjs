// S-067 §3.5 (T-691 dev test): the card-level states of the card, driven through `set hass` with a minimal fake DOM.
// The ready state (the shared view) is covered by the vendored view's own tests in ems; here only what the card decides.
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
    this.classList = { toggle() {}, add() {} };
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  append(...kids) { this.children.push(...kids); }
  replaceChildren(...kids) { this.children = kids; }
  set textContent(v) { this.children = [String(v)]; }
  get text() { return this.children.map((c) => (typeof c === "string" ? c : c.text)).join("|"); }
}

globalThis.document = { createElement: (tag) => new FakeNode(tag) };
globalThis.HTMLElement = class { attachShadow() { return new FakeNode("shadow"); } };
globalThis.customElements = { defs: new Map(), get(n) { return this.defs.get(n); }, define(n, c) { this.defs.set(n, c); } };
globalThis.window = globalThis;
await import(pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href);
const { TEXT } = await import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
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
