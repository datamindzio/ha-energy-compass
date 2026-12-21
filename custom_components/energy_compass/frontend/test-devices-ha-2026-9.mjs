// T-933: three things that only showed in a real Home Assistant 2026.9.1 (design check T-890, docs/design/S-068.md §3.5/§3.7, S-076.md §3.4),
// against stubs that behave like HA's components do there:
//   1. `ha-form` / `ha-entity-picker` ignore `focus()`; the control is a `button` in a NESTED shadow root, rendered a few frames later;
//   2. the name field is `ha-input` (properties label, value, placeholder, hint; event `input`) — `ha-textfield` is not defined;
//   3. the device icon the card creates for the shared view is a `ha-icon` that draws 24 px unless `--mdc-icon-size` says 16.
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
    this.shadowRoot = null;
    this.focused = 0;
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

/** a shadow root: children only, no way into the light DOM of its host — `section.querySelector` does not see through it */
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
      this.innerFocus = [];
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
    /** runs frames until `n` have passed */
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

let run = 0;
async function editor(devices, { renderAfter = 3 } = {}) {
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
  await import(`${pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href}?ha29${run}`);
  const ed = new (defs.get("energy-compass-flow-card-editor"))();
  const power = (name) => ({ state: "100", attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: name } });
  const states = { "sensor.a": power("Pompa"), "sensor.b": power("Bojler"), "sensor.c": power("Piec") };
  ed.setConfig({ type: "custom:energy-compass-flow-card", title: "Dom", devices });
  ed.hass = { states, locale: { language: "pl" }, entities: {}, devices: {} };
  await frames.tick(10); // the first render settles
  return { ed, frames };
}

const rows = (ed) => ed._section.querySelectorAll(".dev-row");
const emit = (target, v) => target.dispatchEvent({ type: "value-changed", detail: { value: v }, stopPropagation() {} });
const innerButton = (host) => host.button;

test("T933_focus_after_a_kind_write_lands_on_the_button_inside_the_ha_form_once_it_has_rendered", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }]);
  emit(rows(ed)[1].querySelector("ha-form"), { kind: "excluded" });
  const form = rows(ed)[1].querySelector("ha-form");
  await frames.tick(1);
  assert.equal(innerButton(form), null, "the control is not rendered yet");
  await frames.tick(10);
  assert.ok(innerButton(form), "now it is");
  assert.equal(innerButton(form).focused, 1, "focus is on the button inside the nested shadow roots");
  for (const i of [0]) assert.equal(rows(ed)[i].querySelector("ha-form").button?.focused ?? 0, 0, "the other row keeps its focus alone");
});

test("T933_focus_after_adding_a_device_lands_on_the_button_inside_the_add_picker", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }]);
  const add = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  emit(add, "sensor.b");
  await frames.tick(20);
  assert.equal(rows(ed).length, 2, "the device was added");
  const next = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  assert.equal(innerButton(next).focused, 1, "the add picker is ready for the next one, as before");
});

test("T933_focus_after_removing_a_device_lands_on_the_button_inside_the_picker_that_takes_its_place", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }, { entity: "sensor.c" }]);
  const rm = rows(ed)[0].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === "rm0");
  rm.dispatchEvent({ type: "click" });
  await frames.tick(20);
  const focused = ed._section.querySelectorAll("ha-entity-picker").filter((p) => p.button?.focused === 1);
  assert.equal(focused.length, 1, "exactly one control took the focus");
  assert.equal(focused[0].dataset.focus, "row0", "the row that took the removed one's place (S-068 section 3.7)");
});

test("T936_removing_the_last_device_focuses_the_add_picker", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }]);
  rows(ed)[1].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === "rm1").dispatchEvent({ type: "click" });
  await frames.tick(20);
  const focused = ed._section.querySelectorAll("ha-entity-picker").filter((p) => p.button?.focused === 1);
  assert.deepEqual(focused.map((p) => p.dataset.focus), ["add"]);
});

test("T936_focus_after_changing_a_rows_entity_lands_on_the_same_rows_entity_picker", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }]);
  const picker = rows(ed)[1].querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "row1");
  emit(picker, "sensor.c");
  await frames.tick(20);
  assert.equal(ed._config.devices[1].entity, "sensor.c", "the entity changed");
  const focused = ed._section.querySelectorAll("ha-entity-picker").filter((p) => p.button?.focused === 1);
  assert.deepEqual(focused.map((p) => p.dataset.focus), ["row1"], "exactly the same row's picker, on the button inside it");
});

test("T936_focus_after_adding_the_sixth_device_lands_on_the_new_rows_entity_picker", async () => {
  const five = ["a", "b", "c", "d", "e"].map((x) => ({ entity: `sensor.${x}` }));
  const { ed, frames } = await editor(five);
  const add = ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add");
  assert.ok(add, "the add picker is drawn with five devices");
  emit(add, "sensor.f");
  await frames.tick(20);
  assert.equal(rows(ed).length, 6);
  assert.equal(ed._section.querySelectorAll("ha-entity-picker").find((p) => p.dataset.focus === "add"), undefined, "no add picker at the limit");
  const focused = ed._section.querySelectorAll("ha-entity-picker").filter((p) => p.button?.focused === 1);
  assert.deepEqual(focused.map((p) => p.dataset.focus), ["row5"]);
});

test("T933_the_up_and_down_buttons_keep_taking_focus_directly", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }]);
  rows(ed)[0].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === "down0").dispatchEvent({ type: "click" });
  await frames.tick(1);
  const button = rows(ed)[1].querySelectorAll("ha-icon-button").find((b) => b.dataset.focus === "up1");
  assert.equal(button.focused, 1);
});

test("T933_waiting_for_the_control_gives_up_when_the_row_is_gone_or_never_renders", async () => {
  const { ed, frames } = await editor([{ entity: "sensor.a" }, { entity: "sensor.b" }], { renderAfter: 100000 });
  emit(rows(ed)[1].querySelector("ha-form"), { kind: "excluded" });
  await frames.tick(500); // must terminate and throw nothing
  assert.equal(rows(ed)[1].querySelector("ha-form").button, null);
});

test("T933_the_name_field_is_an_ha_input_with_hint_not_a_textfield", async () => {
  const { ed } = await editor([{ entity: "sensor.a" }]);
  const row = rows(ed)[0];
  assert.equal(row.querySelector("ha-textfield"), null, "ha-textfield is not defined in HA 2026.9");
  const name = row.querySelector("ha-input");
  assert.ok(name, "an ha-input");
  assert.equal(name.label, "Nazwa");
  assert.equal(name.placeholder, "Pompa");
  assert.equal(typeof name.hint, "string");
  assert.ok(name.hint.length > 0, "the help sits in `hint`");
  assert.equal(name.helper, undefined);
  assert.equal(name.helperPersistent, undefined);
  name.value = "Klima";
  name.dispatchEvent({ type: "input" });
  assert.equal(ed._config.devices[0].name, "Klima");
});

