// Energy Compass — przepływ: the Lovelace card of S-067 (docs/design/S-067.md; ADR-0052; ADR-0051; ADR-0054).
// Served by the integration from /energy_compass_frontend and registered with `add_extra_js_url`; it reads the six `flow_*` sensors of
// one config entry, builds the input of the shared rule (`flow/flow-rule.js`) and renders with the shared view (`flow/flow-view.js`).
// It renders on HA's `set hass` push only: no timer, no polling, nothing fetched from outside HA.

// Every module the card loads is fetched under `/energy_compass_frontend/<version>/` (the integration serves the same directory there),
// so an update changes the URL of every file, the vendored view's own `./flow-anim.js` and the adapter's `./…-texts.js` included
// (ADR-0052 §1, FM-F9-19). The version is this script's own `?v=`; without it (tests, a dev checkout) the siblings load by plain relative URL.
const VERSION = new URL(import.meta.url).searchParams.get("v");
const BASE = VERSION ? new URL(`./${encodeURIComponent(VERSION)}/`, import.meta.url).pathname : "";
const [{ flowRule }, { mountFlow }, { deviceCardSize, deviceSplit, separateCardSize, deviceEntityIds, flowWithDevices, hasAnyPower, isCompact, isHaControlOff, measurementOf, modeOf, resolveTheme, selectEntry, validateConfig, discoverEntries, FLOW_KEYS }, { LABELS, LABELS_HA_CONTROL_OFF, TEXT }, { addDevice, editorView, focusAfterAdd, eligibleEntities, focusAfterMove, focusAfterRemove, moveDevice, removeDevice, kindView, showView, rowControls, rowLabels, setEntity, setIcon, setKind, setName, setShow }] = await Promise.all(
  VERSION
    ? [
        import(`${BASE}flow/flow-rule.js`),
        import(`${BASE}flow/flow-view.js`),
        import(`${BASE}energy-compass-flow-adapter.js`),
        import(`${BASE}energy-compass-flow-texts.js`),
        import(`${BASE}energy-compass-flow-devices.js`),
      ]
    : [import("./flow/flow-rule.js"), import("./flow/flow-view.js"), import("./energy-compass-flow-adapter.js"), import("./energy-compass-flow-texts.js"), import("./energy-compass-flow-devices.js")],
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

/** the first enabled `button` in a node, its light DOM and every (nested) shadow root, in document order */
function firstButton(node, depth) {
  if (!node || depth > 40) return null;
  if (node.tagName === "BUTTON" && !node.disabled) return node;
  const inShadow = node.shadowRoot ? firstButton(node.shadowRoot, depth + 1) : null;
  if (inShadow) return inShadow;
  for (const child of node.children ?? []) {
    const found = firstButton(child, depth + 1);
    if (found) return found;
  }
  return null;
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
    if (this._hass) this._render(); // mounted again with the current hass (S-067 §2.7)
  }

  disconnectedCallback() {
    this._observer?.disconnect();
    this._unmount();
    this._signature = ""; // the view is gone: the same state objects must draw it again on reconnect
    this._lastObjects = null;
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
    const { h, n } = deviceSplit(this._config);
    return (this._compact ? 7 : 9) + deviceCardSize(h, this._compact) + separateCardSize(n, this._compact);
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
    const deviceStates = deviceEntityIds(this._config).map((id) => hass.states?.[id]);
    const objects = [...FLOW_KEYS.map((k) => states[k]), ...deviceStates];
    const signature = `${this._theme}|${this._compact}|${objects.map((s) => (s ? `${s.last_updated}${s.state}` : "-")).join("|")}`;
    if (signature === this._signature && objects.length === this._lastObjects?.length && objects.every((s, i) => s === this._lastObjects[i])) return;
    this._signature = signature;
    this._lastObjects = objects;

    const measurement = measurementOf(states);
    if (!hasAnyPower(measurement)) return this._setBody("empty", this._box("empty", "◌", TEXT["card.empty_title"], TEXT["card.empty_help"]));
    this._setBody("view");
    const haOff = isHaControlOff(states.flow_mode);
    const key = `${this._theme}|${this._compact}|${haOff}`;
    if (this._viewKey !== key) {
      this._unmount();
      this._view = mountFlow(this._host, { theme: this._theme, compact: this._compact, list: false, status: false, socSource: false, labels: haOff ? LABELS_HA_CONTROL_OFF : LABELS, icon: (name) => el("ha-icon", { icon: name, style: "--mdc-icon-size:16px" }) });
      this._viewKey = key;
    }
    const now = Date.now() / 1000;
    const { control, mode } = modeOf(states.flow_mode);
    // no devices: the S-067 rule call itself (c5); with devices the same rule plus the device layer (S-068)
    const flow = deviceEntityIds(this._config).length ? flowWithDevices(measurement, this._config, hass.states) : flowRule(measurement);
    this._view.update(flow, { t: now, now, interval_s: 15, source: "live", status: "online", soc_pct: measurement.soc_pct, soc_src: null, control, mode });
  }
}

class EnergyCompassFlowCardEditor extends HTMLElement {
  constructor() {
    super();
    this._config = {};
    this._hass = null;
    this._form = null;
    this._section = null;
    this._rendered = "";
    this._focus = null;
    this._pickers = [];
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
      this._section = el("div", { class: "devices", style: "display:flex;flex-direction:column;gap:8px;margin-top:16px" });
      this.append(this._form, this._section);
    }
    const entries = [...discoverEntries(this._hass)].map(([value, e]) => ({ value, label: e.title }));
    this._form.hass = this._hass;
    this._form.schema = this._schema(entries);
    this._form.data = { title: this._config.title ?? "", theme: this._config.theme ?? "auto", entry: this._config.entry ?? "" };
    this._renderDevices();
  }

  /** the device section is rebuilt only when the device list differs from what is drawn, so typing a name keeps its focus */
  _renderDevices() {
    const signature = JSON.stringify(this._config.devices ?? []);
    if (this._rendered !== "" && signature === this._rendered) return this._refreshRows();
    this._rendered = signature;
    const states = this._hass.states ?? {};
    this._pickers = [];
    const picker = (label, value, own, onPick, required) => {
      const p = document.createElement("ha-entity-picker");
      p.hass = this._hass;
      p.label = label;
      p.value = value;
      p.required = required;
      p.hideClearIcon = required;
      p.allowCustomEntity = false;
      p.includeEntities = this._eligible(own);
      this._pickers.push({ el: p, own });
      p.style.display = "block";
      p.addEventListener("value-changed", (event) => {
        event.stopPropagation();
        const v = event.detail?.value;
        if (v && v !== value) onPick(v);
      });
      return p;
    };
    const view = editorView(this._config);
    const rows = (this._config.devices ?? []).map((d, i) => this._row(d, i, picker, states));
    const header = el("div", { style: "display:flex;justify-content:space-between;align-items:baseline" },
      el("span", { style: "font-size:16px;font-weight:500;color:var(--primary-text-color)" }, TEXT["card.ed_devices"]),
      el("span", { "aria-live": "polite", style: "color:var(--secondary-text-color);font-variant-numeric:tabular-nums" }, view.counter));
    const help = el("div", { style: "font-size:14px;color:var(--secondary-text-color)" }, TEXT["card.ed_dev_help"]);
    const tail = [];
    if (view.showAddPicker) {
      const add = picker(TEXT["card.ed_dev_add"], "", null, (v) => { const next = addDevice(this._config, v); this._write(next, focusAfterAdd(next)); }, false);
      add.dataset.focus = "add";
      tail.push(add);
      if (add.includeEntities.length === 0) tail.push(el("div", { style: "font-size:14px;color:var(--secondary-text-color)" }, TEXT["card.ed_dev_none"]));
    } else {
      const alert = document.createElement("ha-alert");
      alert.setAttribute("alert-type", "info");
      alert.textContent = view.limitText;
      tail.push(alert);
    }
    this._section.replaceChildren(header, help, ...rows, ...tail);
    this._applyFocus();
  }

  _eligible(own) {
    const flowIds = [...discoverEntries(this._hass).values()].flatMap((e) => Object.values(e.entities));
    return eligibleEntities(this._hass.states ?? {}, this._config, { flowEntityIds: flowIds, own });
  }

  /** the rows stay as they are while the list is unchanged: only what depends on HA (entities on offer, friendly names) and on the typed name follows */
  _refreshRows() {
    const states = this._hass.states ?? {};
    for (const { el: p, own } of this._pickers) {
      p.hass = this._hass;
      const next = this._eligible(own);
      if (next.join("|") !== (p.includeEntities ?? []).join("|")) p.includeEntities = next;
    }
    this._section.querySelectorAll("ha-icon-picker").forEach((p) => { p.hass = this._hass; });
    this._section.querySelectorAll("ha-form").forEach((f) => { f.hass = this._hass; });
    this._section.querySelectorAll(".dev-row").forEach((row, i) => {
      const d = (this._config.devices ?? [])[i];
      if (!d) return;
      const labels = rowLabels(this._config, i, states);
      for (const [key, label] of [["up", labels.up], ["down", labels.down], ["rm", labels.remove]]) {
        const b = row.querySelector(`[data-focus="${key}${i}"]`);
        if (b) { b.label = label; b.setAttribute("aria-label", label); }
      }
      const name = row.querySelector("ha-input");
      if (name) name.placeholder = states[d.entity]?.attributes?.friendly_name ?? d.entity;
    });
  }

  _row(d, i, picker, states) {
    const labels = rowLabels(this._config, i, states);
    const ctl = rowControls(this._config, i);
    const button = (key, icon, label, disabled, onClick) => {
      const b = document.createElement("ha-icon-button");
      b.label = label;
      b.disabled = disabled;
      b.setAttribute("aria-label", label);
      b.dataset.focus = `${key}`;
      const ic = document.createElement("ha-icon");
      ic.setAttribute("icon", icon);
      b.append(ic);
      b.addEventListener("click", onClick);
      return b;
    };
    const name = document.createElement("ha-input");
    name.label = TEXT["card.ed_dev_name"];
    name.value = d.name ?? "";
    name.placeholder = states[d.entity]?.attributes?.friendly_name ?? d.entity;
    name.hint = TEXT["card.ed_dev_name_help"];
    name.addEventListener("input", () => this._write(setName(this._config, i, name.value.trim() === "" ? "" : name.value), null, true));
    const icon = document.createElement("ha-icon-picker");
    icon.hass = this._hass;
    icon.label = TEXT["card.ed_dev_icon"];
    icon.value = d.icon ?? "";
    icon.addEventListener("value-changed", (event) => {
      event.stopPropagation();
      const v = event.detail?.value ?? "";
      // the row is not rebuilt by an icon write, so `d` is stale: compare with the live config
      if (v !== (this._config.devices?.[i]?.icon ?? "")) this._write(setIcon(this._config, i, v), null, true);
    });
    const entity = picker(TEXT["card.ed_dev_entity"], d.entity, d.entity, (v) => this._write(setEntity(this._config, i, v), { target: "row", index: i }), true);
    entity.dataset.focus = `row${i}`;
    // S-076 §3.4: the per-row kind select, an `ha-form` of HA's own select selector; `included` removes the key
    const kind = document.createElement("ha-form");
    kind.hass = this._hass;
    kind.schema = [{ name: "kind", required: true, selector: { select: { mode: "dropdown", options: ["included", "excluded"].map((value) => ({ value, label: TEXT[`card.ed_dev_kind_${value}`] })) } } }];
    // HA's ha-form calls `computeHelper(schema)` with the schema only (no data), so the help is read from the row's own device,
    // live: a kind write rebuilds the rows, so the form and its help always describe the saved value
    kind.data = { kind: kindView(d).kind };
    kind.computeLabel = () => TEXT["card.ed_dev_kind"];
    kind.computeHelper = () => kindView(this._config.devices?.[i] ?? d).help;
    kind.dataset.focus = `kind${i}`;
    kind.addEventListener("value-changed", (event) => {
      event.stopPropagation();
      const v = event.detail?.value?.kind;
      // the value already shown is no write (S-085 §3.2 table)
      if ((v === "included" || v === "excluded") && v !== kindView(this._config.devices?.[i] ?? d).kind) this._write(setKind(this._config, i, v), { target: "button", key: `kind${i}` });
    });
    // S-085 §3.2: a second form of its own, only while the kind is `excluded` (not disabled, not hidden: absent)
    const show = d.kind === "excluded" ? document.createElement("ha-form") : null;
    if (show) {
      show.hass = this._hass;
      show.schema = [{ name: "show", required: true, selector: { select: { mode: "dropdown", options: ["separate", "home"].map((value) => ({ value, label: TEXT[`card.ed_dev_show_${value}`] })) } } }];
      show.data = { show: showView(d).show };
      show.computeLabel = () => TEXT["card.ed_dev_show"];
      show.computeHelper = () => showView(this._config.devices?.[i] ?? d).help;
      show.dataset.focus = `show${i}`;
      show.addEventListener("value-changed", (event) => {
        event.stopPropagation();
        const v = event.detail?.value?.show;
        // the value already shown is no write: an unknown `show` from YAML stays as it is
        if ((v === "home" || v === "separate") && v !== showView(this._config.devices?.[i] ?? d).show) this._write(setShow(this._config, i, v), { target: "button", key: `show${i}` });
      });
    }
    return el("div", { class: "dev-row", style: "border:1px solid var(--divider-color);border-radius:8px;padding:8px 12px;display:flex;flex-direction:column;gap:8px" },
      el("div", { style: "display:flex;justify-content:space-between;align-items:center" },
        el("span", { style: "font-size:14px;font-weight:500;color:var(--primary-text-color)" }, labels.title),
        el("span", null,
          button(`up${i}`, "mdi:arrow-up", labels.up, ctl.upDisabled, () => this._write(moveDevice(this._config, i, -1), focusAfterMove(this._config, i, -1))),
          button(`down${i}`, "mdi:arrow-down", labels.down, ctl.downDisabled, () => this._write(moveDevice(this._config, i, 1), focusAfterMove(this._config, i, 1))),
          button(`rm${i}`, "mdi:delete-outline", labels.remove, false, () => this._write(removeDevice(this._config, i), focusAfterRemove(this._config, i))))),
      entity,
      kind,
      ...(show ? [show] : []),
      el("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px" }, name, icon));
  }

  _applyFocus() {
    const f = this._focus;
    this._focus = null;
    if (!f) return;
    const key = f.target === "add" ? "add" : f.target === "row" ? `row${f.index}` : f.key;
    requestAnimationFrame(() => {
      const target = this._section.querySelector(`[data-focus="${key}"]`);
      if (!target) return;
      target.focus();
      // HA's ha-form / ha-entity-picker take no focus themselves (and render their control asynchronously): the first button inside them does
      if (target.tagName !== "HA-ICON-BUTTON") this._focusInside(target, 0);
    });
  }

  /** waits (about a second of frames) until the component has rendered a button, then focuses it; stops when the row is gone */
  _focusInside(target, tries) {
    if (target.isConnected === false) return;
    const button = firstButton(target, 0);
    if (button) {
      button.focus();
      return;
    }
    if (tries < 60) requestAnimationFrame(() => this._focusInside(target, tries + 1));
  }

  /** `typing`: the DOM already shows the value, so it is not rebuilt (and does not lose the cursor) */
  _write(config, focus = null, typing = false) {
    if (config === this._config) return;
    this._focus = focus;
    this._config = config;
    if (typing) this._rendered = JSON.stringify(config.devices ?? []);
    this._fire(config);
    if (typing) this._refreshRows();
    else this._renderDevices();
  }

  _fire(config) {
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }

  _changed(value) {
    const config = { ...this._config, ...value };
    if (!config.title) delete config.title;
    if (!config.theme || config.theme === "auto") delete config.theme;
    if (!config.entry) delete config.entry;
    this._config = config;
    this._fire(config);
  }
}

if (!customElements.get(CARD)) customElements.define(CARD, EnergyCompassFlowCard);
if (!customElements.get(EDITOR)) customElements.define(EDITOR, EnergyCompassFlowCardEditor);
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === CARD)) {
  window.customCards.push({ type: CARD, name: TEXT["card.picker_name"], preview: true, description: TEXT["card.picker_desc"] });
}
