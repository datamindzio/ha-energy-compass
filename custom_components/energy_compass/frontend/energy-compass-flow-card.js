// Energy Compass — przepływ: the Lovelace card of S-067 (docs/design/S-067.md; ADR-0052; ADR-0051; ADR-0054).
// Served by the integration from /energy_compass_frontend and registered with `add_extra_js_url`; it reads the six `flow_*` sensors of
// one config entry, builds the input of the shared rule (`flow/flow-rule.js`) and renders with the shared view (`flow/flow-view.js`).
// It renders on HA's `set hass` push only: no timer, no polling, nothing fetched from outside HA.

// Every module the card loads is fetched under `/energy_compass_frontend/<version>/` (the integration serves the same directory there),
// so an update changes the URL of every file, the vendored view's own `./flow-anim.js` and the adapter's `./…-texts.js` included
// (ADR-0052 §1, FM-F9-19). The version is this script's own `?v=`; without it (tests, a dev checkout) the siblings load by plain relative URL.
const VERSION = new URL(import.meta.url).searchParams.get("v");
const BASE = VERSION ? new URL(`./${encodeURIComponent(VERSION)}/`, import.meta.url).pathname : "";
const [{ flowRule }, { mountFlow }, { hasAnyPower, isCompact, measurementOf, modeOf, resolveTheme, selectEntry, validateConfig, discoverEntries, FLOW_KEYS }, { LABELS, TEXT }] = await Promise.all(
  VERSION
    ? [
        import(`${BASE}flow/flow-rule.js`),
        import(`${BASE}flow/flow-view.js`),
        import(`${BASE}energy-compass-flow-adapter.js`),
        import(`${BASE}energy-compass-flow-texts.js`),
      ]
    : [import("./flow/flow-rule.js"), import("./flow/flow-view.js"), import("./energy-compass-flow-adapter.js"), import("./energy-compass-flow-texts.js")],
);

const CARD = "energy-compass-flow-card";
const EDITOR = `${CARD}-editor`;
const WIDE_FROM_PX = 360;

/** `./name` next to this script: under the versioned path when the script has a `?v=`, so an update never keeps an old file */
function sibling(name) {
  return new URL(name, VERSION ? new URL(BASE, import.meta.url) : import.meta.url).pathname;
}

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? "" : String(v));
  e.append(...kids.filter((k) => k !== null && k !== undefined));
  return e;
}

class EnergyCompassFlowCard extends HTMLElement {
  static getConfigElement() {
    return document.createElement(EDITOR);
  }

  static getStubConfig() {
    return { type: `custom:${CARD}`, title: TEXT["card.default_title"] };
  }

  constructor() {
    super();
    this._config = {};
    this._hass = null;
    this._width = 0;
    this._compact = false;
    this._theme = "light";
    this._signature = "";
    this._view = null;
    this._viewKey = "";
    this._lastInput = null;
    this._card = el("ha-card", { class: "ecc", "data-theme": "light" });
    this._title = el("div", { class: "ttl", role: "heading", "aria-level": "2" });
    this._status = el("div", { role: "status" });
    this._host = el("div", { class: "view" });
    this._card.append(this._title, this._status, this._host);
    const root = this.attachShadow({ mode: "open" });
    for (const name of ["./flow/flow-view.css", "./energy-compass-flow-card.css"]) root.append(el("link", { rel: "stylesheet", href: sibling(name) }));
    root.append(this._card);
    this._observer = typeof ResizeObserver === "function" ? new ResizeObserver((entries) => this._resized(entries[entries.length - 1].contentRect.width)) : null;
  }

  connectedCallback() {
    this._observer?.observe(this);
  }

  disconnectedCallback() {
    this._observer?.disconnect();
    this._unmount();
  }

  setConfig(config) {
    validateConfig(config);
    this._config = { ...config };
    this._signature = "";
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() {
    return this._compact ? 7 : 9;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  _resized(width) {
    if (!width || Math.round(width) === this._width) return;
    this._width = Math.round(width);
    this._card.classList.toggle("wide", this._width >= WIDE_FROM_PX);
    this._signature = "";
    this._render();
  }

  _unmount() {
    this._view?.destroy();
    this._view = null;
    this._viewKey = "";
  }

  _setBody(kind, ...content) {
    this._host.hidden = kind !== "view";
    this._status.hidden = kind === "view";
    this._status.replaceChildren(...content);
    if (kind !== "view") this._unmount();
    this._status.dataset.kind = kind;
    if (kind !== "view" && kind !== "empty") this._signature = ""; // the next push with the same states must draw the view again
  }

  _box(kind, glyph, title, help) {
    const cls = kind === "empty" ? "empty" : "warn";
    const text = [el("div", { class: "t" }, title), el("div", { class: "h" }, help)];
    return kind === "empty"
      ? el("div", { class: cls }, el("div", { class: "g", "aria-hidden": "true" }, glyph), ...text)
      : el("div", { class: cls }, el("span", { class: "g", "aria-hidden": "true" }, glyph), el("div", null, ...text));
  }

  _render() {
    const hass = this._hass;
    this._compact = isCompact(this._width || 360);
    this._theme = resolveTheme(this._config, hass);
    this._card.dataset.theme = this._theme;
    const title = this._config.title ?? "";
    this._title.hidden = title === "";
    this._title.textContent = title;

    const sel = selectEntry(hass, this._config);
    if (sel.kind === "loading") return this._setBody("loading", el("div", { class: "loading" }, TEXT["card.loading"]));
    if (sel.kind === "pick_entry") return this._setBody("pick_entry", this._box("warn", "!", TEXT["card.pick_entry_title"], TEXT["card.pick_entry_help"]));
    if (sel.kind === "not_found") return this._setBody("not_found", this._box("warn", "!", TEXT["card.not_found_title"], TEXT["card.not_found_help"]));

    const states = Object.fromEntries(FLOW_KEYS.map((k) => [k, sel.entities[k] ? hass.states?.[sel.entities[k]] : undefined]));
    // HA states are immutable objects: the same objects, theme and width mean nothing changed for this card
    const signature = `${this._theme}|${this._compact}|${FLOW_KEYS.map((k) => (states[k] ? `${states[k].last_updated}${states[k].state}` : "-")).join("|")}`;
    const objects = FLOW_KEYS.map((k) => states[k]);
    if (signature === this._signature && objects.every((s, i) => s === this._lastObjects?.[i])) return;
    this._signature = signature;
    this._lastObjects = objects;

    const measurement = measurementOf(states);
    if (!hasAnyPower(measurement)) return this._setBody("empty", this._box("empty", "◌", TEXT["card.empty_title"], TEXT["card.empty_help"]));
    this._setBody("view");
    const key = `${this._theme}|${this._compact}`;
    if (this._viewKey !== key) {
      this._unmount();
      this._view = mountFlow(this._host, { theme: this._theme, compact: this._compact, list: false, status: false, socSource: false, labels: LABELS });
      this._viewKey = key;
    }
    const now = Date.now() / 1000;
    const { control, mode } = modeOf(states.flow_mode);
    this._view.update(flowRule(measurement), { t: now, now, interval_s: 15, source: "live", status: "online", soc_pct: measurement.soc_pct, soc_src: null, control, mode });
  }
}

class EnergyCompassFlowCardEditor extends HTMLElement {
  constructor() {
    super();
    this._config = {};
    this._hass = null;
    this._form = null;
  }

  setConfig(config) {
    this._config = { ...config };
    this._update();
  }

  set hass(hass) {
    this._hass = hass;
    this._update();
  }

  _schema(entries) {
    const options = (list) => ({ select: { mode: "dropdown", options: list } });
    const theme = ["auto", "light", "dark"].map((value) => ({ value, label: TEXT[`card.ed_theme_${value}`] }));
    return [
      { name: "title", selector: { text: {} } },
      { name: "theme", selector: options(theme) },
      ...(entries.length >= 2 ? [{ name: "entry", selector: options(entries) }] : []),
    ];
  }

  _update() {
    if (!this._hass) return;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) => TEXT[`card.ed_${schema.name}`] ?? schema.name;
      this._form.addEventListener("value-changed", (event) => this._changed(event.detail.value));
      this.append(this._form);
    }
    const entries = [...discoverEntries(this._hass)].map(([value, e]) => ({ value, label: e.title }));
    this._form.hass = this._hass;
    this._form.schema = this._schema(entries);
    this._form.data = { title: this._config.title ?? "", theme: this._config.theme ?? "auto", entry: this._config.entry ?? "" };
  }

  _changed(value) {
    const config = { ...this._config, ...value };
    if (!config.title) delete config.title;
    if (!config.theme || config.theme === "auto") delete config.theme;
    if (!config.entry) delete config.entry;
    this._config = config;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }
}

if (!customElements.get(CARD)) customElements.define(CARD, EnergyCompassFlowCard);
if (!customElements.get(EDITOR)) customElements.define(EDITOR, EnergyCompassFlowCardEditor);
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === CARD)) {
  window.customCards.push({ type: CARD, name: TEXT["card.picker_name"], preview: true, description: TEXT["card.picker_desc"] });
}
