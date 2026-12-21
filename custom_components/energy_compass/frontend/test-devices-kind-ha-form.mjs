// S-076 §3.4 (dev, T-902 review round 2): the kind select as Home Assistant's `ha-form` really drives it.
// ha-form (home-assistant/frontend src/components/ha-form/ha-form.ts) calls `computeHelper(schema)` with the schema ONLY, never the data, and
// renders the select selector clearable unless the schema item is `required`. The acceptance tests call `computeHelper(schema, data)`, so
// these cases pin the one-argument call and the schema item as HA reads it. Fake DOM: a minimal copy, as in test-devices-kind-editor-dom.mjs.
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
    this.textContent = "";
  }

  setAttribute(k, v) {
    this.attributes.set(k, String(v));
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

  focus() {}

  _all() {
    return this.children.flatMap((c) => (c instanceof FakeElement ? [c, ...c._all()] : []));
  }

  _matches(selector) {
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

const INCLUDED_HELP = "Za licznikiem (CT) falownika — falownik już je liczy w „Dom”. Np. pompa ciepła.";
const EXCLUDED_HELP = "Przed licznikiem (CT) falownika — falownik go nie widzi; karta doliczy je do Domu i Sieci. Np. ładowarka EV.";

let run = 0;
async function editor(devices) {
  const defs = fakeBrowser();
  run += 1;
  await import(`${pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href}?haform${run}`);
  const ed = new (defs.get("energy-compass-flow-card-editor"))();
  const power = (name) => ({ state: "100", attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: name } });
  const states = { "sensor.a": power("Pompa"), "sensor.b": power("Bojler") };
  ed.setConfig({ type: "custom:energy-compass-flow-card", title: "Dom", devices });
  ed.hass = { states, locale: { language: "pl" }, entities: {}, devices: {} };
  return { ed, states };
}

const form = (ed, i) => ed._section.querySelectorAll(".dev-row")[i].querySelector("ha-form");
// exactly what ha-form does: the schema item only
const helperAsHa = (ed, i) => form(ed, i).computeHelper(form(ed, i).schema[0]);
const pick = (ed, i, kind) => form(ed, i).dispatchEvent({ type: "value-changed", detail: { value: { kind } }, stopPropagation() {} });

test("kind_form_schema_item_is_required_so_ha_shows_no_clear_button", async () => {
  const { ed } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded" }]);
  for (const i of [0, 1]) assert.equal(form(ed, i).schema[0].required, true, `row ${i}: required: true (ha-select hides the clear icon only when required)`);
});

test("kind_form_helper_with_the_schema_only_follows_the_row_value_included", async () => {
  const { ed } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded" }]);
  assert.equal(helperAsHa(ed, 0), INCLUDED_HELP);
});

test("kind_form_helper_with_the_schema_only_follows_the_row_value_excluded", async () => {
  const { ed } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded" }]);
  assert.equal(helperAsHa(ed, 1), EXCLUDED_HELP, "an excluded row must not show the included help");
});

test("kind_form_helper_with_the_schema_only_follows_a_change_both_ways", async () => {
  const { ed } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }]);
  pick(ed, 0, "excluded");
  assert.equal(helperAsHa(ed, 0), EXCLUDED_HELP);
  assert.equal(helperAsHa(ed, 1), INCLUDED_HELP, "the other row keeps its own help");
  pick(ed, 0, "included");
  assert.equal(helperAsHa(ed, 0), INCLUDED_HELP);
});

test("kind_form_helper_with_the_schema_only_follows_the_row_after_a_reorder", async () => {
  const { ed } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded" }]);
  const down = ed._section.querySelectorAll(".dev-row")[0].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === "down0");
  down.dispatchEvent({ type: "click" });
  assert.equal(form(ed, 0).data.kind, "excluded");
  assert.equal(helperAsHa(ed, 0), EXCLUDED_HELP, "the moved entry carries its kind and its help");
  assert.equal(helperAsHa(ed, 1), INCLUDED_HELP);
});

test("kind_form_helper_stays_right_while_a_name_is_typed", async () => {
  const { ed } = await editor([{ entity: "sensor.a", kind: "excluded" }]);
  const name = ed._section.querySelectorAll("ha-textfield")[0];
  name.value = "Pompa 2";
  name.dispatchEvent({ type: "input" });
  assert.equal(helperAsHa(ed, 0), EXCLUDED_HELP, "typing rebuilds nothing and the help still describes the saved kind");
});

test("kind_form_gets_the_new_hass_when_the_rows_are_not_rebuilt", async () => {
  const { ed, states } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded" }]);
  const next = { states, locale: { language: "pl" }, entities: {}, devices: {} };
  ed.hass = next;
  for (const i of [0, 1]) assert.equal(form(ed, i).hass, next, `row ${i}: the kind form follows hass like the pickers do`);
});
