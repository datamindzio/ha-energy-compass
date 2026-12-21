// T-933 item 3: the `ha-icon` the card hands to the shared view (the `icon` option of mountFlow) draws 24 px in HA 2026.9 unless
// `--mdc-icon-size` is set; the view's slot is 16 px. Same minimal fake DOM as test-devices-kind-card.mjs, the vendored view mounted for real.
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
}

globalThis.Node = FakeNode;
globalThis.document = { createElement: (tag) => new FakeNode(tag), createElementNS: (ns, tag) => new FakeNode(tag), addEventListener() {}, removeEventListener() {}, visibilityState: "visible", hidden: false };
globalThis.HTMLElement = class { attachShadow() { return new FakeNode("shadow"); } };
globalThis.customElements = { defs: new Map(), get(n) { return this.defs.get(n); }, define(n, c) { this.defs.set(n, c); } };
globalThis.window = globalThis;
globalThis.requestAnimationFrame = () => 1;
globalThis.cancelAnimationFrame = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
await import(pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href);
const Card = customElements.get("energy-compass-flow-card");

const FLOW_KEYS = ["flow_pv_power", "flow_grid_power", "flow_battery_power", "flow_load_power", "flow_battery_soc", "flow_mode"];
const reg = (key) => [`sensor.${key}_a`, { entity_id: `sensor.${key}_a`, platform: "energy_compass", translation_key: key, device_id: "dev_a" }];
const live = (value, unit = "W", extra = {}) => ({ state: String(value), last_updated: `t${value}`, attributes: { unit_of_measurement: unit, ...extra } });

function walk(node, fn) {
  fn(node);
  for (const k of node.children ?? []) if (typeof k !== "string") walk(k, fn);
}

test("T933_the_ha_icon_of_a_device_node_is_set_to_16_px", () => {
  const c = new Card();
  c.setConfig({ type: "custom:energy-compass-flow-card", devices: [{ entity: "sensor.device_0_power", icon: "mdi:ev-station" }] });
  c.hass = {
    entities: Object.fromEntries(FLOW_KEYS.map(reg)),
    devices: { dev_a: { name: "EC a", primary_config_entry: "a", config_entries: ["a"] } },
    states: {
      "sensor.flow_pv_power_a": live(0),
      "sensor.flow_grid_power_a": live(1000),
      "sensor.flow_battery_power_a": live(0),
      "sensor.flow_load_power_a": live(1000),
      "sensor.flow_battery_soc_a": live(50, "%"),
      "sensor.device_0_power": live(300, "W", { friendly_name: "Ładowarka" }),
    },
    themes: { darkMode: false },
  };
  const icons = [];
  walk(c._host, (n) => { if (n.tag === "ha-icon") icons.push(n); });
  assert.equal(icons.length, 1, "the device's icon is drawn as a ha-icon");
  assert.equal(icons[0].attrs.icon, "mdi:ev-station");
  assert.match(icons[0].attrs.style ?? "", /--mdc-icon-size:\s*16px/);
});
