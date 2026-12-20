// The editor ELEMENT of the device section (S-068, docs/design/S-068.md §3.7) against a minimal fake DOM — the review of T-692 found
// behaviour that only shows between the element and HA's pickers: the icon picker compared with a stale row, the labels and the entities
// on offer went stale while the editor stayed open, the focus after a move landed on a disabled button, the clear button was shown.
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));

class FakeElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.attributes = new Map();
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.listeners = new Map();
    this.focused = 0;
    this.textContent = "";
  }

  setAttribute(k, v) {
    this.attributes.set(k, String(v));
    if (k === "aria-label") this.ariaLabel = String(v);
    if (k.startsWith("data-")) this.dataset[k.slice(5)] = String(v);
  }

  append(...kids) {
    this.children.push(...kids.filter((k) => typeof k !== "string"));
  }

  replaceChildren(...kids) {
    this.children = [];
    this.append(...kids);
  }

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }

  dispatchEvent(event) {
    for (const fn of this.listeners.get(event.type) ?? []) fn(event);
    return true;
  }

  focus() {
    this.focused += 1;
  }

  _all() {
    return this.children.flatMap((c) => (c instanceof FakeElement ? [c, ...c._all()] : []));
  }

  _matches(selector) {
    const data = selector.match(/^\[data-focus="(.+)"\]$/);
    if (data) return this.dataset.focus === data[1];
    if (selector.startsWith(".")) return this.attributes.get("class")?.split(" ").includes(selector.slice(1)) ?? false;
    return this.tagName === selector.toUpperCase();
  }

  querySelector(selector) {
    return this._all().find((e) => e._matches(selector)) ?? null;
  }

  querySelectorAll(selector) {
    return this._all().filter((e) => e._matches(selector));
  }
}

function fakeBrowser() {
  const defs = new Map();
  globalThis.HTMLElement = class HTMLElement extends FakeElement {
    constructor() {
      super("div");
    }
  };
  globalThis.customElements = { defs, get: (n) => defs.get(n), define: (n, c) => defs.set(n, c), whenDefined: async (n) => defs.get(n) };
  globalThis.window = globalThis;
  globalThis.document = { createElement: (tag) => (defs.has(tag) ? new (defs.get(tag))() : new FakeElement(tag)) };
  globalThis.CustomEvent = class CustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  };
  globalThis.requestAnimationFrame = (fn) => fn();
  delete globalThis.customCards;
  return defs;
}

let run = 0;
async function editor({ config, states }) {
  const defs = fakeBrowser();
  run += 1;
  await import(`${pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href}?dom${run}`);
  const ed = new (defs.get("energy-compass-flow-card-editor"))();
  const fired = [];
  ed.addEventListener("config-changed", (e) => fired.push(e.detail.config));
  const hass = (s) => ({ states: s, locale: { language: "pl" }, entities: {}, devices: {} });
  ed.setConfig(config);
  ed.hass = hass(states);
  return { ed, fired, hass };
}

const power = (name) => ({ state: "100", attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: name } });
const STATES = { "sensor.a": power("Pompa"), "sensor.b": power("Bojler"), "sensor.c": power("Ładowarka") };
const rows = (ed) => ed._section.querySelectorAll(".dev-row");
const value = (ed, i, tag) => rows(ed)[i].querySelector(tag);
const emit = (target, v) => target.dispatchEvent({ type: "value-changed", detail: { value: v }, stopPropagation() {} });

test("S068_T692_an_icon_set_in_the_same_render_is_removed_when_the_picker_is_cleared", async () => {
  const { ed, fired } = await editor({ config: { type: "custom:x", devices: [{ entity: "sensor.a" }] }, states: STATES });
  const picker = value(ed, 0, "ha-icon-picker");
  emit(picker, "mdi:heat-pump");
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.a", icon: "mdi:heat-pump" }]);
  emit(picker, "");
  assert.equal(fired.length, 2, "clearing writes");
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.a" }], "the icon key is gone");
});

test("S068_T692_picking_the_icon_already_in_the_config_writes_nothing", async () => {
  const { ed, fired } = await editor({ config: { type: "custom:x", devices: [{ entity: "sensor.a", icon: "mdi:flash" }] }, states: STATES });
  emit(value(ed, 0, "ha-icon-picker"), "mdi:flash");
  assert.equal(fired.length, 0);
  emit(value(ed, 0, "ha-icon-picker"), "mdi:flash-off");
  emit(value(ed, 0, "ha-icon-picker"), "mdi:flash-off");
  assert.equal(fired.length, 1, "the same icon twice is one write");
});

test("S068_T692_typing_a_name_refreshes_the_aria_labels_of_the_row_buttons", async () => {
  const { ed } = await editor({ config: { type: "custom:x", devices: [{ entity: "sensor.a" }, { entity: "sensor.b" }] }, states: STATES });
  const before = value(ed, 0, "ha-icon-button").ariaLabel;
  assert.match(before, /Pompa/);
  const name = value(ed, 0, "ha-textfield");
  name.value = "Klimatyzacja";
  name.dispatchEvent({ type: "input" });
  const buttons = rows(ed)[0].querySelectorAll("ha-icon-button");
  assert.equal(buttons.length, 3);
  for (const b of buttons) {
    assert.match(b.ariaLabel, /Klimatyzacja/, b.ariaLabel);
    assert.equal(b.label, b.ariaLabel);
  }
  assert.doesNotMatch(rows(ed)[1].querySelector("ha-icon-button").ariaLabel, /Klimatyzacja/, "the other row keeps its own name");
});

test("S068_T692_entities_that_appear_while_the_editor_is_open_are_offered_by_every_picker", async () => {
  const { ed, hass } = await editor({ config: { type: "custom:x", devices: [{ entity: "sensor.a" }] }, states: STATES });
  const add = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  assert.ok(!add.includeEntities.includes("sensor.d"));
  const next = hass({ ...STATES, "sensor.d": power("Piec") });
  ed.hass = next;
  assert.ok(add.includeEntities.includes("sensor.d"), "the add picker offers the new entity");
  assert.equal(add.hass, next, "and holds the current hass");
  const own = value(ed, 0, "ha-entity-picker");
  assert.ok(own.includeEntities.includes("sensor.d") && own.includeEntities.includes("sensor.a"), "the row picker too, its own entity kept");
});

test("S068_T692_a_renamed_entity_updates_the_name_placeholder_without_rebuilding_the_row", async () => {
  const { ed, hass } = await editor({ config: { type: "custom:x", devices: [{ entity: "sensor.a" }] }, states: STATES });
  const row = rows(ed)[0];
  assert.equal(value(ed, 0, "ha-textfield").placeholder, "Pompa");
  ed.hass = hass({ ...STATES, "sensor.a": power("Pompa ciepła") });
  assert.equal(rows(ed)[0], row, "same row element");
  assert.equal(value(ed, 0, "ha-textfield").placeholder, "Pompa ciepła");
});

test("S068_T692_a_row_picker_hides_the_clear_button_and_the_add_picker_does_not", async () => {
  const { ed } = await editor({ config: { type: "custom:x", devices: [{ entity: "sensor.a" }] }, states: STATES });
  assert.equal(value(ed, 0, "ha-entity-picker").required, true);
  assert.equal(value(ed, 0, "ha-entity-picker").hideClearIcon, true);
  const add = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  assert.equal(add.hideClearIcon, false);
});

test("S068_T692_focus_after_a_move_lands_on_an_enabled_button_of_the_moved_row", async () => {
  const cfg = { type: "custom:x", devices: [{ entity: "sensor.a" }, { entity: "sensor.b" }, { entity: "sensor.c" }] };
  const { ed } = await editor({ config: cfg, states: STATES });
  const button = (i, key) => rows(ed)[i].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === `${key}${i}`);
  button(1, "up").dispatchEvent({ type: "click" });
  assert.deepEqual(ed._config.devices.map((d) => d.entity), ["sensor.b", "sensor.a", "sensor.c"]);
  assert.equal(button(0, "down").focused, 1, "to the first row: ↓ (↑ is disabled)");
  assert.equal(button(0, "up").focused, 0);
  button(1, "down").dispatchEvent({ type: "click" });
  assert.deepEqual(ed._config.devices.map((d) => d.entity), ["sensor.b", "sensor.c", "sensor.a"]);
  assert.equal(button(2, "up").focused, 1, "to the last row: ↑ (↓ is disabled)");
  button(2, "up").dispatchEvent({ type: "click" });
  assert.equal(button(1, "up").focused, 1, "a middle row keeps the button that was pressed");
});

test("S068_T692_focusAfterMove_names_the_same_button_or_the_opposite_one_at_an_end", async () => {
  fakeBrowser();
  const { focusAfterMove } = await import(pathToFileURL(join(HERE, "energy-compass-flow-devices.js")).href);
  const c3 = { devices: [{ entity: "a" }, { entity: "b" }, { entity: "c" }] };
  assert.deepEqual(focusAfterMove(c3, 1, -1), { target: "button", key: "down0" });
  assert.deepEqual(focusAfterMove(c3, 2, -1), { target: "button", key: "up1" });
  assert.deepEqual(focusAfterMove(c3, 0, 1), { target: "button", key: "down1" });
  assert.deepEqual(focusAfterMove(c3, 1, 1), { target: "button", key: "up2" });
  const c2 = { devices: [{ entity: "a" }, { entity: "b" }] };
  assert.deepEqual(focusAfterMove(c2, 1, -1), { target: "button", key: "down0" });
  assert.deepEqual(focusAfterMove(c2, 0, 1), { target: "button", key: "up1" });
});
