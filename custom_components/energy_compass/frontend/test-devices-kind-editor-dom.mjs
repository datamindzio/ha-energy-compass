// S-076 c1 (docs/design/S-076.md §3.4, §8 D1 D2 in the ems repo; ADR-0060 §6): the editor ELEMENT's kind select, against the same minimal fake DOM as
// test-devices-editor-dom.mjs (S-068). The fake is copied, not imported, so that file stays untouched.
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "./s076-red.mjs";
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


// ---- S-076 c1 (docs/design/S-076.md §3.4, §3.5, §8 D1 D2, ems repo): the kind select in each device row ---------------------------------------------
//
// Seam (QA, S-076): in every `.dev-row` of `ed._section`, below the entity picker, a per-row `ha-form` (HA's form element — properties as HA sets them):
//   form.schema         = [{name: "kind", selector: {select: {mode: "dropdown", options: [{value: "included", label}, {value: "excluded", label}]}}}]
//   form.data           = {kind: entry.kind ?? "included"}
//   form.computeLabel(schema)           -> card.ed_dev_kind
//   form.computeHelper(schema, data)    -> the help of the CURRENT value (card.ed_dev_kind_included_help / _excluded_help)
//   `value-changed` with detail.value {kind} -> ONE `config-changed`; excluded sets `kind: "excluded"` on that entry, included REMOVES the key;
//   the event's propagation is stopped (the top S-067 ha-form must not see it). After a write the rows re-render and the same row's select
//   (the element carrying data-focus="kind<i>") gets focus.
// The ha-form's own DOM (the dropdown) is HA's; the designer checks it in a real HA (D9).
const TEXT_KIND = {
  label: "Gdzie jest podłączone",
  included: "W zużyciu falownika",
  excluded: "Poza falownikiem",
  includedHelp: "Za licznikiem (CT) falownika — falownik już je liczy w „Dom”. Np. pompa ciepła.",
  excludedHelp: "Przed licznikiem (CT) falownika — falownik go nie widzi; karta doliczy je do Domu i Sieci. Np. ładowarka EV.",
};
let run = 0;
async function editor({ config, states }) {
  const defs = fakeBrowser();
  run += 1;
  await import(`${pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href}?kind${run}`);
  const ed = new (defs.get("energy-compass-flow-card-editor"))();
  const fired = [];
  ed.addEventListener("config-changed", (e) => fired.push(e.detail.config));
  ed.setConfig(config);
  ed.hass = { states, locale: { language: "pl" }, entities: {}, devices: {} };
  return { ed, fired };
}

const power = (name) => ({ state: "100", attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: name } });
const STATES = { "sensor.a": power("Pompa"), "sensor.b": power("Bojler"), "sensor.c": power("Ładowarka"), "sensor.d": power("Piec") };
const rows = (ed) => ed._section.querySelectorAll(".dev-row");
const form = (ed, i) => rows(ed)[i].querySelector("ha-form");
const cfgOf = (...devices) => ({ type: "custom:energy-compass-flow-card", title: "Dom", devices });
const pick = (ed, i, kind) => {
  let stopped = 0;
  form(ed, i).dispatchEvent({ type: "value-changed", detail: { value: { kind } }, stopPropagation: () => (stopped += 1) });
  return stopped;
};
const helperOf = (ed, i) => form(ed, i).computeHelper(form(ed, i).schema[0], form(ed, i).data);
const button = (ed, i, key) => rows(ed)[i].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === `${key}${i}`);
const removeButton = (ed, i) => rows(ed)[i].querySelectorAll("ha-icon-button").find((b) => /^Usuń: /.test(b.ariaLabel ?? ""));

test("S076_c1_D1_every_device_row_has_a_kind_select_below_the_entity_picker_and_above_the_name", async () => {
  const { ed } = await editor({ config: cfgOf({ entity: "sensor.a" }, { entity: "sensor.b" }), states: STATES });
  assert.equal(rows(ed).length, 2);
  for (let i = 0; i < 2; i += 1) {
    const all = rows(ed)[i]._all().map((e) => e.tagName);
    assert.equal(all.filter((t) => t === "HA-FORM").length, 1, `row ${i}: exactly one ha-form`);
    assert.ok(all.indexOf("HA-ENTITY-PICKER") < all.indexOf("HA-FORM"), `row ${i}: the kind select sits under the sensor picker`);
    assert.ok(all.indexOf("HA-FORM") < all.indexOf("HA-TEXTFIELD"), `row ${i}: and above the name field`);
  }
});

test("S076_c1_D1_the_select_schema_is_a_required_dropdown_of_exactly_the_two_kinds_no_empty_option", async () => {
  const { ed } = await editor({ config: cfgOf({ entity: "sensor.a" }), states: STATES });
  const f = form(ed, 0);
  assert.equal(f.schema.length, 1);
  assert.equal(f.schema[0].name, "kind");
  const sel = f.schema[0].selector.select;
  assert.equal(sel.mode, "dropdown");
  assert.deepEqual(sel.options, [
    { value: "included", label: TEXT_KIND.included },
    { value: "excluded", label: TEXT_KIND.excluded },
  ]);
  assert.ok(!sel.options.some((o) => o.value === "" || o.value == null), "no empty option");
  assert.ok(!sel.custom_value && !sel.multiple, "a single, closed choice");
  assert.equal(f.computeLabel(f.schema[0]), TEXT_KIND.label);
});

test("S076_c1_D1_an_entry_without_kind_shows_included_with_the_included_help_and_writes_nothing", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a" }), states: STATES });
  assert.deepEqual(form(ed, 0).data, { kind: "included" });
  assert.equal(helperOf(ed, 0), TEXT_KIND.includedHelp);
  assert.equal(fired.length, 0, "opening the editor changes nothing");
});

test("S076_c1_D1_an_entry_with_kind_excluded_in_yaml_shows_excluded_with_the_excluded_help", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a", kind: "excluded" }), states: STATES });
  assert.deepEqual(form(ed, 0).data, { kind: "excluded" });
  assert.equal(helperOf(ed, 0), TEXT_KIND.excludedHelp);
  assert.equal(fired.length, 0);
});

test("S076_c1_D1_choosing_excluded_fires_one_config_changed_with_kind_excluded_on_that_entry_only", async () => {
  const cfg = cfgOf({ entity: "sensor.a" }, { entity: "sensor.b", name: "Bojler", icon: "mdi:water-boiler" }, { entity: "sensor.c" });
  const before = structuredClone(cfg);
  const { ed, fired } = await editor({ config: cfg, states: STATES });
  pick(ed, 1, "excluded");
  assert.equal(fired.length, 1, "one config-changed at once, no restart, no YAML");
  assert.deepEqual(fired[0].devices, [{ entity: "sensor.a" }, { entity: "sensor.b", name: "Bojler", icon: "mdi:water-boiler", kind: "excluded" }, { entity: "sensor.c" }]);
  assert.equal(fired[0].title, "Dom", "other keys unchanged");
  assert.equal(fired[0].type, before.type);
  assert.deepEqual(cfg, before, "the config handed to setConfig is not mutated");
});

test("S076_c1_D1_after_the_write_the_row_shows_excluded_and_its_help_follows_the_choice", async () => {
  const { ed } = await editor({ config: cfgOf({ entity: "sensor.a" }, { entity: "sensor.b" }), states: STATES });
  pick(ed, 0, "excluded");
  assert.deepEqual(form(ed, 0).data, { kind: "excluded" });
  assert.equal(helperOf(ed, 0), TEXT_KIND.excludedHelp);
  assert.deepEqual(form(ed, 1).data, { kind: "included" }, "the other row is untouched");
  assert.equal(helperOf(ed, 1), TEXT_KIND.includedHelp);
});

test("S076_c1_D1_choosing_included_again_fires_one_config_changed_whose_entry_has_no_kind_key", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a", name: "Pompa" }), states: STATES });
  pick(ed, 0, "excluded");
  pick(ed, 0, "included");
  assert.equal(fired.length, 2, "one write per change");
  assert.deepEqual(fired[1].devices, [{ entity: "sensor.a", name: "Pompa" }]);
  assert.ok(!("kind" in fired[1].devices[0]), "the key is removed, not written as „included”");
  assert.deepEqual(form(ed, 0).data, { kind: "included" });
  assert.equal(helperOf(ed, 0), TEXT_KIND.includedHelp);
});

test("S076_c1_D1_a_yaml_kind_included_stays_until_the_user_changes_the_select_and_then_the_key_goes", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a", kind: "included" }), states: STATES });
  assert.deepEqual(form(ed, 0).data, { kind: "included" });
  assert.equal(fired.length, 0, "nothing is rewritten on open");
  pick(ed, 0, "excluded");
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.a", kind: "excluded" }]);
  pick(ed, 0, "included");
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.a" }]);
});

test("S076_c1_D1_the_rows_value_changed_stops_propagation_so_the_top_form_never_sees_it", async () => {
  const { ed } = await editor({ config: cfgOf({ entity: "sensor.a" }), states: STATES });
  assert.ok(pick(ed, 0, "excluded") >= 1, "stopPropagation called");
});

test("S076_c1_D1_an_unknown_value_from_the_select_writes_nothing", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a" }), states: STATES });
  pick(ed, 0, "whatever");
  pick(ed, 0, undefined);
  assert.equal(fired.length, 0);
});

// ---- D2 (c1): add, change entity, move, remove, focus ---------------------------------------------------------------------------------------

test("S076_c1_D2_adding_a_device_appends_entity_only_without_kind_and_the_new_row_shows_included", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a", kind: "excluded" }), states: STATES });
  const add = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  add.dispatchEvent({ type: "value-changed", detail: { value: "sensor.b" }, stopPropagation() {} });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.a", kind: "excluded" }, { entity: "sensor.b" }]);
  assert.ok(!("kind" in fired.at(-1).devices[1]));
  assert.equal(rows(ed).length, 2);
  assert.deepEqual(form(ed, 1).data, { kind: "included" });
  assert.equal(helperOf(ed, 1), TEXT_KIND.includedHelp);
  assert.deepEqual(form(ed, 0).data, { kind: "excluded" }, "the first row keeps its kind");
});

test("S076_c1_D2_changing_the_entity_of_an_excluded_row_keeps_its_kind_name_and_icon", async () => {
  const { ed, fired } = await editor({
    config: cfgOf({ entity: "sensor.a", kind: "excluded", name: "EV", icon: "mdi:ev-station" }, { entity: "sensor.b" }),
    states: STATES,
  });
  const picker = rows(ed)[0].querySelector("ha-entity-picker");
  picker.dispatchEvent({ type: "value-changed", detail: { value: "sensor.c" }, stopPropagation() {} });
  assert.deepEqual(fired.at(-1).devices[0], { entity: "sensor.c", kind: "excluded", name: "EV", icon: "mdi:ev-station" });
  assert.deepEqual(form(ed, 0).data, { kind: "excluded" });
});

test("S076_c1_D2_moving_a_row_down_takes_its_kind_with_it", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a", kind: "excluded" }, { entity: "sensor.b" }, { entity: "sensor.c", kind: "included" }), states: STATES });
  button(ed, 0, "down").dispatchEvent({ type: "click" });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.b" }, { entity: "sensor.a", kind: "excluded" }, { entity: "sensor.c", kind: "included" }]);
  assert.deepEqual([0, 1, 2].map((i) => form(ed, i).data.kind), ["included", "excluded", "included"]);
});

test("S076_c1_D2_moving_a_row_up_takes_its_kind_with_it", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded" }), states: STATES });
  button(ed, 1, "up").dispatchEvent({ type: "click" });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.b", kind: "excluded" }, { entity: "sensor.a" }]);
  assert.deepEqual([0, 1].map((i) => form(ed, i).data.kind), ["excluded", "included"]);
});

test("S076_c1_D2_removing_a_row_drops_its_kind_and_the_next_row_keeps_its_own", async () => {
  const { ed, fired } = await editor({ config: cfgOf({ entity: "sensor.a", kind: "excluded" }, { entity: "sensor.b" }, { entity: "sensor.c", kind: "excluded" }), states: STATES });
  removeButton(ed, 0).dispatchEvent({ type: "click" });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.b" }, { entity: "sensor.c", kind: "excluded" }]);
  assert.equal(rows(ed).length, 2);
  assert.deepEqual([0, 1].map((i) => form(ed, i).data.kind), ["included", "excluded"]);
});

test("S076_c1_D2_after_a_kind_write_focus_returns_to_the_same_rows_select", async () => {
  const { ed } = await editor({ config: cfgOf({ entity: "sensor.a" }, { entity: "sensor.b" }, { entity: "sensor.c" }), states: STATES });
  pick(ed, 1, "excluded");
  const target = rows(ed)[1].querySelector('[data-focus="kind1"]');
  assert.ok(target, 'the row\'s select carries data-focus="kind1"');
  assert.ok(target.focused >= 1, "focused after the re-render");
  for (const i of [0, 2]) assert.equal(rows(ed)[i].querySelector(`[data-focus="kind${i}"]`)?.focused ?? 0, 0, `row ${i} did not take the focus`);
  pick(ed, 1, "included");
  assert.ok(rows(ed)[1].querySelector('[data-focus="kind1"]').focused >= 1, "also when going back to included");
});

test("S076_c1_D2_the_editor_with_no_devices_has_no_select_and_six_devices_have_six", async () => {
  const none = await editor({ config: { type: "custom:energy-compass-flow-card" }, states: STATES });
  assert.equal(none.ed._section.querySelectorAll("ha-form").length, 0, "0 devices: no select anywhere");
  const sixDevices = ["a", "b", "c", "d", "e", "f"].map((s) => ({ entity: `sensor.${s}` }));
  const six = await editor({ config: cfgOf(...sixDevices), states: { ...STATES, ...Object.fromEntries(["e", "f"].map((s) => [`sensor.${s}`, power(s)])) } });
  assert.equal(rows(six.ed).length, 6);
  assert.equal(six.ed._section.querySelectorAll("ha-form").length, 6, "6 rows with selects at the limit");
});

test("S076_c1_D2_a_config_pushed_by_HA_with_a_new_kind_updates_the_rows_select", async () => {
  const { ed } = await editor({ config: cfgOf({ entity: "sensor.a" }), states: STATES });
  ed.setConfig(cfgOf({ entity: "sensor.a", kind: "excluded" }));
  assert.deepEqual(form(ed, 0).data, { kind: "excluded" });
  assert.equal(helperOf(ed, 0), TEXT_KIND.excludedHelp);
});
