// S-067 c1, c9 (docs/design/S-067.md §3.2, §6.1, D2 D10 D13; ADR-0052 §1; FM-F9-19): the card script registers itself for the card picker,
// the card texts are the designer's words, and nothing in the card reaches outside HA.
//
// Seams (QA): `frontend/energy-compass-flow-card.js` (the ES module HA loads; defines the custom elements as a side effect, once),
// `frontend/energy-compass-flow-texts.js` exporting `TEXT` — a flat object keyed `card.<key>` (§6.1), Polish.
// The card script is imported with the minimum of browser globals a headless runtime lacks: HTMLElement, customElements, window.
import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const CARD = join(HERE, "energy-compass-flow-card.js");
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);

function fakeBrowser() {
  const defs = new Map();
  globalThis.HTMLElement = class HTMLElement {
    attachShadow() {
      return { appendChild() {}, append() {}, querySelector: () => null, querySelectorAll: () => [], innerHTML: "" };
    }
  };
  globalThis.customElements = {
    defs,
    get: (name) => defs.get(name),
    define(name, ctor) {
      if (defs.has(name)) throw new Error(`customElements.define("${name}") twice`);
      defs.set(name, ctor);
    },
    whenDefined: async (name) => defs.get(name),
  };
  globalThis.window = globalThis;
  delete globalThis.customCards;
  return defs;
}

let run = 0;
async function importCardTwice() {
  const defs = fakeBrowser();
  const url = pathToFileURL(CARD).href;
  run += 1; // a fresh module instance per call: the query string defeats the module cache
  await import(`${url}?run${run}a`);
  await import(`${url}?run${run}b`); // a second evaluation of the same script (HA may load it twice)
  return defs;
}

// ---- c1: the card is in the picker -------------------------------------------------------------------------------------------------------

test("S067_c1_the_card_script_defines_the_card_and_its_editor_once", async () => {
  assert.ok(existsSync(CARD), "custom_components/energy_compass/frontend/energy-compass-flow-card.js");
  const defs = await importCardTwice();
  assert.deepEqual([...defs.keys()].sort(), ["energy-compass-flow-card", "energy-compass-flow-card-editor"]);
});

test("S067_c1_exactly_one_window_customCards_entry_with_the_name_the_description_and_a_preview", async () => {
  await importCardTwice();
  const { TEXT } = await texts();
  const mine = (globalThis.customCards ?? []).filter((c) => c.type === "energy-compass-flow-card");
  assert.equal(mine.length, 1, "pushed once even when the script is evaluated twice");
  assert.deepEqual(mine[0], {
    type: "energy-compass-flow-card",
    name: "Energy Compass — przepływ",
    preview: true,
    description: TEXT["card.picker_desc"],
  });
  assert.equal(TEXT["card.picker_name"], mine[0].name, "the picker name is card.picker_name");
});

test("S067_c1_getStubConfig_is_the_type_and_the_default_title", async () => {
  const defs = await importCardTwice();
  const Card = defs.get("energy-compass-flow-card");
  assert.deepEqual(Card.getStubConfig(), { type: "custom:energy-compass-flow-card", title: "Przepływ energii" });
});

test("S067_c7_setConfig_rejects_a_wrong_theme_with_card_err_theme", async () => {
  const defs = await importCardTwice();
  const { TEXT } = await texts();
  const Card = defs.get("energy-compass-flow-card");
  const bare = Object.create(Card.prototype); // setConfig must validate before it touches anything of a constructed element
  for (const theme of ["Dark", "x", ""]) {
    assert.throws(() => bare.setConfig({ type: "custom:energy-compass-flow-card", theme }), { message: TEXT["card.err_theme"] });
  }
});

test("S067_c1_the_card_script_imports_its_modules_by_relative_url_from_the_same_static_path", () => {
  const src = readFileSync(CARD, "utf8");
  const specs = [...src.matchAll(/\bfrom\s+["']([^"']+)["']|\bimport\s*\(\s*["']([^"']+)["']\s*\)/g)].map((m) => m[1] ?? m[2]);
  assert.ok(specs.length > 0, "the card imports the vendored view (./flow/flow-view.js) and its adapter");
  for (const s of specs) assert.match(s, /^\.\.?\//, `import "${s}" is relative`);
  assert.ok(specs.some((s) => s === "./flow/flow-view.js"), "uses the vendored view");
  assert.ok(specs.some((s) => s === "./flow/flow-rule.js"), "uses the vendored rule");
});

// ---- c4/D13: the designer's words (§6.1), exact -----------------------------------------------------------------------------------------

const WORDS = {
  "card.picker_name": "Energy Compass — przepływ",
  "card.picker_desc": "Animowany przepływ mocy — PV, sieć, bateria i dom — z czujników integracji Energy Compass, z trybem pracy.",
  "card.default_title": "Przepływ energii",
  "card.loading": "Ładowanie…",
  "card.pick_entry_title": "Wybierz instalację Energy Compass",
  "card.pick_entry_help": "W Home Assistant są co najmniej dwie instalacje Energy Compass. Wybierz jedną w ustawieniach karty: Edytuj → Instalacja Energy Compass.",
  "card.not_found_title": "Nie znaleziono czujników Energy Compass",
  "card.not_found_help": "Sprawdź, czy integracja Energy Compass jest dodana i działa, a jej czujniki przepływu są włączone: Ustawienia → Urządzenia i usługi → Energy Compass.",
  "card.empty_title": "Brak danych",
  "card.empty_help": "Czujniki przepływu Energy Compass są teraz niedostępne. Wykres pojawi się sam, gdy integracja znów odczyta dane.",
  "card.err_theme": "Nieprawidłowa wartość theme — dozwolone: auto, light, dark.",
  "card.control_unknown": "Stan nieznany — brak danych z integracji",
  "card.ed_title": "Tytuł karty (opcjonalnie)",
  "card.ed_theme": "Kolory",
  "card.ed_theme_auto": "Jak motyw Home Assistant",
  "card.ed_theme_light": "Jasne",
  "card.ed_theme_dark": "Ciemne",
  "card.ed_entry": "Instalacja Energy Compass",
  // ADR-0010: the words of `control_off` when only Home Assistant's own control is off
  "card.control_off_ha": "Sterowanie z HA wyłączone",
  "card.not_executed_ha": "plan z Home Assistant nie jest teraz wykonywany",
};
// Red-first (T-2256): a todo until the card has the ADR-0010 words; the marker then switches itself off.
const RED_FIRST = ["card.control_off_ha", "card.not_executed_ha"];

const { TEXT: CURRENT } = await texts();
for (const [key, words] of Object.entries(WORDS)) {
  test(`S067_c1_text_${key}_is_the_designers_words`, { todo: RED_FIRST.includes(key) && !(key in CURRENT) }, async () => {
    const { TEXT } = await texts();
    assert.equal(TEXT[key], words);
  });
}

// ---- c9: no request outside HA (D10, ADR-0051 §3) ----------------------------------------------------------------------------------------

const OWN = ["energy-compass-flow-card.js", "energy-compass-flow-adapter.js", "energy-compass-flow-texts.js"];
const flowFiles = () => (existsSync(join(HERE, "flow")) ? readdirSync(join(HERE, "flow")).filter((f) => f.endsWith(".js")).map((f) => join("flow", f)) : []);

// The SVG namespace URI is an identifier, not a request: `createElementNS("http://www.w3.org/2000/svg", …)` is allowed, nothing else is.
const withoutNamespaces = (src) => src.replace(/https?:\/\/www\.w3\.org\/\d{4}\/[A-Za-z0-9/._-]+/g, "");

test("S067_c9_the_card_files_and_the_vendored_modules_contain_nothing_that_can_leave_HA", () => {
  const files = [...OWN, ...flowFiles()];
  assert.ok(files.includes("flow/flow-view.js") || flowFiles().length >= 3, "the vendored modules are there to be checked");
  for (const f of files) {
    assert.ok(existsSync(join(HERE, f)), `${f} exists`);
    const src = withoutNamespaces(readFileSync(join(HERE, f), "utf8"));
    assert.doesNotMatch(src, /https?:\/\//, `${f}: no absolute http(s) URL`);
    assert.doesNotMatch(src, /(?:from|import)\s*\(?\s*["']\/\//, `${f}: no protocol-relative module specifier`);
    assert.doesNotMatch(src, /\bfetch\s*\(/, `${f}: no fetch(`);
    assert.doesNotMatch(src, /XMLHttpRequest|\bWebSocket\b|\bEventSource\b|navigator\.sendBeacon/, `${f}: no XHR / WebSocket / EventSource / beacon`);
    assert.doesNotMatch(src, /@import/, `${f}: no CSS @import`);
    assert.doesNotMatch(src, /url\(\s*["']?(?:https?:)?\/\//, `${f}: no url() with a host`);
    assert.doesNotMatch(src, /\bsrc\s*=\s*["'](?:https?:)?\/\//, `${f}: no remote src`);
  }
});

test("S067_c3_the_card_has_no_timer_of_its_own_it_renders_on_the_hass_push_and_the_view_owns_the_only_loop", () => {
  for (const f of OWN) {
    assert.ok(existsSync(join(HERE, f)), `${f} exists`);
    const src = readFileSync(join(HERE, f), "utf8");
    assert.doesNotMatch(src, /\bsetInterval\s*\(|\bsetTimeout\s*\(/, `${f}: no own polling or delayed render (Z-47)`);
  }
});

test("S067_c3_the_card_renders_in_the_hass_setter", () => {
  const src = readFileSync(CARD, "utf8");
  assert.match(src, /\bset\s+hass\s*\(/, "a `set hass(...)` setter — HA's push of every state change");
});
