// S-085 c1 (docs/design/S-085.md §3.2, §3.3, §8 D1 D2 D3 D4 D5 D6 in the ems repo; ADR-0062 §6): the editor ELEMENT's „Pokazuj” field, against a fake DOM
// that behaves like HA 2026.9.1 where it matters (the same one as test-devices-ha-2026-9.mjs, copied so that file stays untouched).
//
// Seam (QA, S-085 §3.2): in a `.dev-row` whose entry has `kind: "excluded"` there is a SECOND `ha-form` of its own, right after the kind form and
// before the name field, carrying `data-focus="show<i>"` (the kind form carries `data-focus="kind<i>"`, S-076 §3.4). In any other row there is no
// element with `data-focus="show<i>"` and exactly one `ha-form`. HA properties of the show form:
//   form.schema   = [{name: "show", required: true, selector: {select: {mode: "dropdown", options: [{value: "separate", label}, {value: "home", label}]}}}]
//   form.data     = {show: "home"} when the entry has show "home", else {show: "separate"}
//   form.computeLabel(schema)  -> card.ed_dev_show;  form.computeHelper(schema)  -> the help of the CURRENT value (ONE argument, as ha-form calls it)
//   `value-changed` {show} -> ONE `config-changed` (see §3.2 table), propagation stopped.
// The ha-form's own DOM (the dropdown) is HA's; the designer checks it in a real HA (D14).
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "./s085-red.mjs";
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
    this.shadowRoot = null;
    this.focused = 0;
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

class FakeShadow {
  constructor() {
    this.children = [];
  }
}

/** HA's ha-form / ha-entity-picker: `focus()` does nothing; the button shows up in a nested shadow root after `renderAfter` frames */
function hostWithNestedButton(tag, renderAfter, frames) {
  return class extends FakeElement {
    constructor() {
      super(tag);
      this.button = null;
      frames.later(renderAfter, () => {
        const inner = new FakeElement("ha-selector");
        inner.shadowRoot = new FakeShadow();
        const item = new FakeElement("ha-combo-box-item");
        item.shadowRoot = new FakeShadow();
        this.button = new FakeElement("button");
        item.shadowRoot.children.push(new FakeElement("span"), this.button);
        inner.shadowRoot.children.push(item);
        this.shadowRoot = new FakeShadow();
        this.shadowRoot.children.push(inner);
      });
    }

    focus() {} // what HA 2026.9 does
  };
}

function makeFrames() {
  const queue = [];
  let frame = 0;
  const later = (n, fn) => queue.push({ at: frame + n, fn });
  return {
    later,
    raf: (fn) => later(1, fn),
    async tick(n) {
      for (let i = 0; i < n; i += 1) {
        frame += 1;
        for (const q of queue.filter((x) => x.at <= frame)) {
          queue.splice(queue.indexOf(q), 1);
          q.fn();
        }
      }
    },
  };
}

const T = {
  label: "Pokazuj",
  separate: "Osobno, obok Domu",
  home: "W domu",
  separateHelp: "Własna pozycja obok Domu, nie wlicza się do zużycia domu. Np. ładowarka EV.",
  homeHelp: "Wlicza się do zużycia domu. Np. sauna.",
};

const power = (name) => ({ state: "100", attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: name } });
const STATES = { "sensor.a": power("Pompa"), "sensor.b": power("Bojler"), "sensor.c": power("Ładowarka"), "sensor.d": power("Piec") };
let run = 0;
async function editor(config, { renderAfter = 3 } = {}) {
  const frames = makeFrames();
  const defs = new Map();
  globalThis.HTMLElement = class HTMLElement extends FakeElement {
    constructor() {
      super("div");
    }
  };
  globalThis.customElements = { defs, get: (n) => defs.get(n), define: (n, c) => defs.set(n, c), whenDefined: async (n) => defs.get(n) };
  globalThis.window = globalThis;
  const stubs = { "ha-form": hostWithNestedButton("ha-form", renderAfter, frames), "ha-entity-picker": hostWithNestedButton("ha-entity-picker", renderAfter, frames) };
  globalThis.document = { createElement: (tag) => (defs.has(tag) ? new (defs.get(tag))() : stubs[tag] ? new stubs[tag]() : new FakeElement(tag)) };
  globalThis.CustomEvent = class CustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  };
  globalThis.requestAnimationFrame = frames.raf;
  delete globalThis.customCards;
  run += 1;
  await import(`${pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href}?show${run}`);
  const ed = new (defs.get("energy-compass-flow-card-editor"))();
  const fired = [];
  ed.addEventListener("config-changed", (e) => fired.push(e.detail.config));
  ed.setConfig(config);
  ed.hass = { states: STATES, locale: { language: "pl" }, entities: {}, devices: {} };
  await frames.tick(10);
  return { ed, fired, frames };
}

const cfgOf = (...devices) => ({ type: "custom:energy-compass-flow-card", title: "Dom", devices });
const rows = (ed) => ed._section.querySelectorAll(".dev-row");
const kindForm = (ed, i) => rows(ed)[i].querySelector(`[data-focus="kind${i}"]`);
const showForm = (ed, i) => rows(ed)[i].querySelector(`[data-focus="show${i}"]`);
/** the show form of row i; the test fails on the missing field (not on a null dereference) */
const mustShow = (ed, i) => { const f = showForm(ed, i); assert.ok(f, `row ${i}: a second ha-form with data-focus="show${i}" (S-085 §3.2)`); return f; };
const helperAsHa = (f) => f.computeHelper(f.schema[0]);
const pickShow = (ed, i, show) => {
  let stopped = 0;
  mustShow(ed, i).dispatchEvent({ type: "value-changed", detail: { value: { show } }, stopPropagation: () => (stopped += 1) });
  return stopped;
};
const pickKind = (ed, i, kind) => kindForm(ed, i).dispatchEvent({ type: "value-changed", detail: { value: { kind } }, stopPropagation() {} });
const button = (ed, i, key) => rows(ed)[i].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === `${key}${i}`);
const removeButton = (ed, i) => rows(ed)[i].querySelectorAll("ha-icon-button").find((b) => /^Usuń: /.test(b.ariaLabel ?? ""));

// ---- D1 (c1): when the field exists, where, and what it offers ---------------------------------------------------------------------------

test("S085_c1_D1_a_row_without_kind_or_with_kind_included_has_no_Pokazuj_field_in_the_DOM", async () => {
  const { ed } = await editor(cfgOf({ entity: "sensor.a" }, { entity: "sensor.b", kind: "included" }, { entity: "sensor.c", kind: "included", show: "home" }));
  assert.equal(rows(ed).length, 3);
  for (let i = 0; i < 3; i += 1) {
    assert.equal(showForm(ed, i), null, `row ${i}: no data-focus="show${i}" (not disabled, not hidden — absent)`);
    assert.equal(rows(ed)[i].querySelectorAll("ha-form").length, 1, `row ${i}: the kind form only`);
  }
});

test("S085_c1_D1_an_excluded_row_has_the_field_directly_after_the_kind_select_and_before_the_name", async () => {
  const { ed } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }));
  const all = rows(ed)[0]._all();
  const forms = all.filter((e) => e.tagName === "HA-FORM");
  assert.equal(forms.length, 2, "a second ha-form of its own, not a second field in the kind form");
  assert.equal(forms[0], kindForm(ed, 0));
  assert.equal(forms[1], mustShow(ed, 0));
  assert.ok(all.indexOf(all.find((e) => e.tagName === "HA-ENTITY-PICKER")) < all.indexOf(forms[0]), "sensor picker first");
  assert.ok(all.indexOf(forms[1]) < all.indexOf(all.find((e) => e.tagName === "HA-INPUT")), "above the name field");
  const between = all.slice(all.indexOf(forms[0]) + 1, all.indexOf(forms[1]));
  assert.ok(!between.some((e) => ["HA-INPUT", "HA-ICON-PICKER", "HA-ENTITY-PICKER"].includes(e.tagName)), "nothing sits between kind and Pokazuj");
});

test("S085_c1_D1_the_schema_is_a_required_dropdown_of_exactly_the_two_values_no_empty_option", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }));
  const f = mustShow(ed, 0);
  assert.equal(f.schema.length, 1);
  assert.equal(f.schema[0].name, "show");
  assert.equal(f.schema[0].required, true, "required: HA shows no clear button");
  const sel = f.schema[0].selector.select;
  assert.equal(sel.mode, "dropdown");
  assert.deepEqual(sel.options, [
    { value: "separate", label: T.separate },
    { value: "home", label: T.home },
  ]);
  assert.ok(!sel.custom_value && !sel.multiple, "a single, closed choice");
  assert.equal(f.computeLabel(f.schema[0]), T.label);
  assert.deepEqual(f.data, { show: "separate" });
  assert.equal(helperAsHa(f), T.separateHelp);
  assert.equal(fired.length, 0, "opening the editor changes nothing");
});

test("S085_c1_D1_an_entry_with_show_home_shows_W_domu_with_its_help", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }));
  assert.deepEqual(mustShow(ed, 0).data, { show: "home" });
  assert.equal(helperAsHa(mustShow(ed, 0)), T.homeHelp);
  assert.equal(fired.length, 0);
});

test("S085_c1_D1_the_helper_called_with_the_schema_only_follows_each_rows_own_value", async () => {
  const { ed } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }, { entity: "sensor.b", kind: "excluded", show: "home" }));
  assert.equal(helperAsHa(mustShow(ed, 0)), T.separateHelp);
  assert.equal(helperAsHa(mustShow(ed, 1)), T.homeHelp, "one row's help is not the other's");
});

// ---- D2 (c1): the writes -------------------------------------------------------------------------------------------------------------------

test("S085_c1_D2_picking_W_domu_fires_one_config_changed_with_show_home_on_that_entry_only", async () => {
  const cfg = cfgOf({ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded", name: "EV", icon: "mdi:ev-station" }, { entity: "sensor.c", kind: "excluded" });
  const before = structuredClone(cfg);
  const { ed, fired } = await editor(cfg);
  const stopped = pickShow(ed, 1, "home");
  assert.equal(fired.length, 1, "one config-changed at once, no restart, no YAML");
  assert.deepEqual(fired[0].devices, [{ entity: "sensor.a" }, { entity: "sensor.b", kind: "excluded", name: "EV", icon: "mdi:ev-station", show: "home" }, { entity: "sensor.c", kind: "excluded" }]);
  assert.equal(fired[0].title, "Dom", "other keys unchanged");
  assert.deepEqual(cfg, before, "the config handed to setConfig is not mutated");
  assert.ok(stopped >= 1, "the row's value-changed does not reach the top form");
  assert.deepEqual(mustShow(ed, 1).data, { show: "home" });
  assert.equal(helperAsHa(mustShow(ed, 1)), T.homeHelp, "the help follows the choice");
  assert.deepEqual(mustShow(ed, 2).data, { show: "separate" }, "the other row is untouched");
});

test("S085_c1_D2_picking_Osobno_after_W_domu_fires_one_event_and_removes_the_show_key", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home", name: "Sauna" }));
  pickShow(ed, 0, "separate");
  assert.equal(fired.length, 1);
  assert.deepEqual(fired[0].devices, [{ entity: "sensor.a", kind: "excluded", name: "Sauna" }]);
  assert.ok(!("show" in fired[0].devices[0]), "the key is removed, not written as „separate”");
  assert.deepEqual(mustShow(ed, 0).data, { show: "separate" });
  assert.equal(helperAsHa(mustShow(ed, 0)), T.separateHelp);
});

test("S085_c1_D2_one_write_per_change_there_and_back", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }));
  pickShow(ed, 0, "home");
  pickShow(ed, 0, "separate");
  pickShow(ed, 0, "home");
  assert.equal(fired.length, 3);
  assert.deepEqual(fired.map((c) => c.devices[0].show), ["home", undefined, "home"]);
});

test("S085_c1_D2_picking_the_value_already_shown_writes_nothing_in_either_select", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }, { entity: "sensor.b", kind: "excluded", show: "home" }, { entity: "sensor.c" }, { entity: "sensor.d", kind: "included" }));
  pickShow(ed, 0, "separate"); // already „Osobno”
  pickShow(ed, 1, "home"); // already „W domu”
  pickKind(ed, 0, "excluded"); // kind already excluded
  pickKind(ed, 2, "included"); // no kind = included
  pickKind(ed, 3, "included"); // explicit included
  assert.equal(fired.length, 0);
});

test("S085_c1_D2_an_unknown_show_from_yaml_stays_as_it_is_when_the_shown_value_is_picked_again", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "obok" }));
  pickShow(ed, 0, "separate");
  assert.equal(fired.length, 0, "„Osobno” is what is shown: nothing to write, the YAML value stays");
  pickShow(ed, 0, "home");
  assert.equal(fired.length, 1);
  assert.equal(fired[0].devices[0].show, "home");
});

test("S085_c1_D2_a_value_outside_the_two_writes_nothing", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }));
  pickShow(ed, 0, "whatever");
  pickShow(ed, 0, undefined);
  pickShow(ed, 0, null);
  assert.equal(fired.length, 0);
});

// ---- D3 (c1): a kind change takes show with it, in the same event -------------------------------------------------------------------------

test("S085_c1_D3_kind_to_included_removes_kind_and_show_in_one_event", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home", name: "Sauna" }));
  pickKind(ed, 0, "included");
  assert.equal(fired.length, 1, "one change is one event (setKind drops show itself)");
  assert.deepEqual(fired[0].devices, [{ entity: "sensor.a", name: "Sauna" }]);
  assert.equal(showForm(ed, 0), null, "the field is gone and its value forgotten");
});

test("S085_c1_D3_kind_back_to_excluded_starts_from_Osobno_with_no_show_key", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }));
  pickKind(ed, 0, "included");
  pickKind(ed, 0, "excluded");
  assert.equal(fired.length, 2);
  assert.deepEqual(fired[1].devices, [{ entity: "sensor.a", kind: "excluded" }]);
  assert.deepEqual(mustShow(ed, 0).data, { show: "separate" });
  assert.equal(helperAsHa(mustShow(ed, 0)), T.separateHelp);
});

test("S085_c1_D3_an_included_entry_with_a_stale_show_home_gets_no_show_when_it_turns_excluded", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "included", show: "home" }, { entity: "sensor.b", show: "home" }));
  pickKind(ed, 0, "excluded");
  pickKind(ed, 1, "excluded");
  assert.equal(fired.length, 2);
  assert.deepEqual(fired[0].devices[0], { entity: "sensor.a", kind: "excluded" });
  assert.deepEqual(fired[1].devices[1], { entity: "sensor.b", kind: "excluded" });
  assert.deepEqual(mustShow(ed, 0).data, { show: "separate" });
});

test("S085_c1_D3_choosing_excluded_makes_the_field_appear_in_that_row_only", async () => {
  const { ed } = await editor(cfgOf({ entity: "sensor.a" }, { entity: "sensor.b" }, { entity: "sensor.c", kind: "excluded" }));
  assert.equal(showForm(ed, 1), null);
  pickKind(ed, 1, "excluded");
  assert.ok(mustShow(ed, 1), "appeared");
  assert.equal(showForm(ed, 0), null, "row 0 still has none");
  assert.ok(mustShow(ed, 2), "row 2 keeps its field");
});

test("S085_c1_D3_a_config_pushed_by_HA_with_a_new_show_updates_the_field", async () => {
  const { ed } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }));
  ed.setConfig(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }));
  assert.deepEqual(mustShow(ed, 0).data, { show: "home" });
  assert.equal(helperAsHa(mustShow(ed, 0)), T.homeHelp);
  ed.setConfig(cfgOf({ entity: "sensor.a" }));
  assert.equal(showForm(ed, 0), null);
});

// ---- D4 (c1): other edits keep show -------------------------------------------------------------------------------------------------------

test("S085_c1_D4_changing_entity_name_or_icon_keeps_show", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }, { entity: "sensor.b" }));
  rows(ed)[0].querySelector("ha-entity-picker").dispatchEvent({ type: "value-changed", detail: { value: "sensor.c" }, stopPropagation() {} });
  assert.deepEqual(fired.at(-1).devices[0], { entity: "sensor.c", kind: "excluded", show: "home" });
  const name = rows(ed)[0].querySelector("ha-input");
  name.value = "Sauna";
  name.dispatchEvent({ type: "input" });
  assert.deepEqual(fired.at(-1).devices[0], { entity: "sensor.c", kind: "excluded", show: "home", name: "Sauna" });
  rows(ed)[0].querySelector("ha-icon-picker").dispatchEvent({ type: "value-changed", detail: { value: "mdi:sauna" }, stopPropagation() {} });
  assert.deepEqual(fired.at(-1).devices[0], { entity: "sensor.c", kind: "excluded", show: "home", name: "Sauna", icon: "mdi:sauna" });
  assert.deepEqual(mustShow(ed, 0).data, { show: "home" });
});

test("S085_c1_D4_moving_a_row_takes_its_show_with_it_both_ways", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }, { entity: "sensor.b", kind: "excluded" }, { entity: "sensor.c" }));
  button(ed, 0, "down").dispatchEvent({ type: "click" });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.b", kind: "excluded" }, { entity: "sensor.a", kind: "excluded", show: "home" }, { entity: "sensor.c" }]);
  assert.deepEqual([0, 1].map((i) => mustShow(ed, i).data.show), ["separate", "home"]);
  assert.equal(helperAsHa(mustShow(ed, 1)), T.homeHelp, "the moved row carries its own help");
  button(ed, 1, "up").dispatchEvent({ type: "click" });
  assert.deepEqual(fired.at(-1).devices[0], { entity: "sensor.a", kind: "excluded", show: "home" });
  assert.deepEqual([0, 1].map((i) => mustShow(ed, i).data.show), ["home", "separate"]);
});

test("S085_c1_D4_removing_a_row_takes_its_show_and_the_next_row_keeps_its_own", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }, { entity: "sensor.b" }, { entity: "sensor.c", kind: "excluded" }));
  removeButton(ed, 0).dispatchEvent({ type: "click" });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.b" }, { entity: "sensor.c", kind: "excluded" }]);
  assert.equal(showForm(ed, 0), null);
  assert.deepEqual(mustShow(ed, 1).data, { show: "separate" });
});

test("S085_c1_D4_adding_a_device_writes_the_entity_only_and_the_new_row_has_no_field", async () => {
  const { ed, fired } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }));
  const add = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  add.dispatchEvent({ type: "value-changed", detail: { value: "sensor.b" }, stopPropagation() {} });
  assert.deepEqual(fired.at(-1).devices, [{ entity: "sensor.a", kind: "excluded", show: "home" }, { entity: "sensor.b" }]);
  assert.equal(showForm(ed, 1), null);
  assert.deepEqual(mustShow(ed, 0).data, { show: "home" }, "row 0 keeps its value");
});

test("S085_c1_D4_six_excluded_devices_have_six_Pokazuj_fields_and_twelve_forms", async () => {
  const six = ["a", "b", "c", "d", "e", "f"].map((s) => ({ entity: `sensor.${s}`, kind: "excluded" }));
  const { ed } = await editor(cfgOf(...six));
  assert.equal(rows(ed).length, 6);
  for (let i = 0; i < 6; i += 1) assert.ok(mustShow(ed, i), `row ${i}`);
  assert.equal(ed._section.querySelectorAll("ha-form").length, 12);
});

// ---- D5 (c1): focus after a write, in HA's real ha-form ------------------------------------------------------------------------------------

test("S085_c1_D5_after_a_Pokazuj_write_the_focus_lands_on_the_button_inside_that_rows_Pokazuj_form", async () => {
  const { ed, frames } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }, { entity: "sensor.b", kind: "excluded" }));
  pickShow(ed, 1, "home");
  const form = mustShow(ed, 1);
  assert.ok(form, 'the form carries data-focus="show1" after the re-render');
  await frames.tick(1);
  assert.equal(form.button, null, "the control is not rendered yet");
  await frames.tick(10);
  assert.ok(form.button, "now it is");
  assert.equal(form.button.focused, 1, "focus is on the Pokazuj button inside the nested shadow roots");
  assert.equal(kindForm(ed, 1).button?.focused ?? 0, 0, "not on the kind button of that row");
  assert.equal(mustShow(ed, 0).button?.focused ?? 0, 0, "the other row keeps its focus alone");
});

test("S085_c1_D5_after_a_kind_write_the_focus_stays_on_the_kind_button_and_not_on_the_new_field", async () => {
  const { ed, frames } = await editor(cfgOf({ entity: "sensor.a" }, { entity: "sensor.b" }));
  pickKind(ed, 1, "excluded");
  await frames.tick(10);
  assert.equal(kindForm(ed, 1).button.focused, 1);
  assert.ok(mustShow(ed, 1), "the field has appeared");
  assert.equal(mustShow(ed, 1).button.focused, 0, "it does not steal the focus (S-085 §7)");
});

test("S085_c1_D5_a_kind_write_that_removes_the_field_still_returns_focus_to_the_kind_button", async () => {
  const { ed, frames } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded", show: "home" }));
  pickKind(ed, 0, "included");
  await frames.tick(10);
  assert.equal(kindForm(ed, 0).button.focused, 1);
});

test("S085_c1_D5_a_Pokazuj_write_never_throws_or_loops_when_the_control_never_renders", async () => {
  const { ed, frames } = await editor(cfgOf({ entity: "sensor.a", kind: "excluded" }), { renderAfter: 100000 });
  pickShow(ed, 0, "home");
  await frames.tick(500);
  assert.equal(mustShow(ed, 0).button, null);
});

// ---- D6: any show in YAML is shown as Osobno and writes nothing ---------------------------------------------------------------------------

for (const bad of ["separate", "obok", 1, null, []]) {
  test(`S085_D6_show_${JSON.stringify(bad)}_in_yaml_is_shown_as_Osobno_obok_Domu_and_nothing_is_written`, async () => {
    const cfg = cfgOf({ entity: "sensor.a", kind: "excluded", show: bad });
    const { ed, fired } = await editor(cfg);
    assert.deepEqual(mustShow(ed, 0).data, { show: "separate" });
    assert.equal(helperAsHa(mustShow(ed, 0)), T.separateHelp);
    pickShow(ed, 0, "separate");
    assert.equal(fired.length, 0, "picking „Osobno, obok Domu” there fires nothing");
    assert.deepEqual(cfg.devices[0].show, bad, "the YAML value is untouched");
  });
}
