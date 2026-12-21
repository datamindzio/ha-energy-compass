// The editor's device section as a pure model (docs/design/S-068.md §3.7; ADR-0052 §4). Every function takes a card config and returns a NEW
// config (the input is never mutated); the editor element renders from these and fires one `config-changed` with the result.
import { MAX_DEVICES, deviceName } from "./energy-compass-flow-adapter.js";
import { TEXT } from "./energy-compass-flow-texts.js";

export { MAX_DEVICES };

const listOf = (config) => (Array.isArray(config?.devices) ? config.devices : []);
const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, k) => String(values[k]));

/** `device_class: power` or unit W / kW, any domain, minus the listed entities (except `own`) and the card's own flow sensors */
export function eligibleEntities(states, config, { flowEntityIds = [], own = null } = {}) {
  const taken = new Set(listOf(config).map((d) => d.entity));
  const skip = new Set(flowEntityIds);
  return Object.entries(states ?? {})
    .filter(([id, s]) => {
      const a = s?.attributes ?? {};
      if (a.device_class !== "power" && a.unit_of_measurement !== "W" && a.unit_of_measurement !== "kW") return false;
      return !skip.has(id) && (id === own || !taken.has(id));
    })
    .map(([id]) => id);
}

export function editorView(config) {
  const count = listOf(config).length;
  const full = count >= MAX_DEVICES;
  return { count, counter: fill(TEXT["card.ed_dev_count"], { n: count }), canAdd: !full, showAddPicker: !full, limitText: full ? TEXT["card.ed_dev_limit"] : null };
}

const withDevices = (config, devices) => {
  const { devices: _old, ...rest } = config ?? {};
  return devices.length ? { ...rest, devices } : rest;
};

const patch = (config, i, key, value) => {
  const list = listOf(config);
  if (!list[i]) return config;
  const { [key]: _gone, ...entry } = list[i];
  return withDevices(config, list.map((d, j) => (j === i ? (value ? { ...entry, [key]: value } : entry) : d)));
};

/** `config` = AFTER the add. The add picker is gone at the limit (see `editorView`): the new row's entity picker takes the focus then */
export const focusAfterAdd = (config) => (listOf(config).length >= MAX_DEVICES ? { target: "row", index: listOf(config).length - 1 } : { target: "add" });

export const addDevice = (config, entity) => (listOf(config).length >= MAX_DEVICES ? config : withDevices(config, [...listOf(config), { entity }]));
export const setEntity = (config, i, entity) => (listOf(config)[i] && entity ? withDevices(config, listOf(config).map((d, j) => (j === i ? { ...d, entity } : d))) : config);
export const setName = (config, i, name) => patch(config, i, "name", name);
export const setIcon = (config, i, icon) => patch(config, i, "icon", icon);
/** `excluded` sets the key; `included` removes it (a pre-S-076 config stays byte-identical, S-076 §3.4). Either way `show` is dropped in the same write (S-085 §3.2) */
export const setKind = (config, i, kind) => patch(patch(config, i, "show", ""), i, "kind", kind === "excluded" ? "excluded" : "");
/** `home` sets the key; anything else removes it: `separate` is the default and is never written (S-085 §3.2) */
export const setShow = (config, i, show) => patch(config, i, "show", show === "home" ? "home" : "");

/** the select's value and the help of the CURRENT value (S-076 §3.4) */
export const kindView = (device) => {
  const kind = device?.kind === "excluded" ? "excluded" : "included";
  return { kind, help: TEXT[`card.ed_dev_kind_${kind}_help`] };
};

/** the show select's value and the help of the CURRENT value (S-085 §3.2); only `show: "home"` on an excluded entry is `home` */
export const showView = (device) => {
  const show = device?.kind === "excluded" && device?.show === "home" ? "home" : "separate";
  return { show, help: TEXT[`card.ed_dev_show_${show}_help`] };
};

export function moveDevice(config, i, delta) {
  const list = [...listOf(config)];
  const j = i + delta;
  if (!list[i] || j < 0 || j >= list.length) return config;
  [list[i], list[j]] = [list[j], list[i]];
  return withDevices(config, list);
}

export const removeDevice = (config, i) => withDevices(config, listOf(config).filter((_, j) => j !== i));

export const rowControls = (config, i) => ({ upDisabled: i <= 0, downDisabled: i >= listOf(config).length - 1 });

export function rowLabels(config, i, states) {
  const d = listOf(config)[i];
  const name = deviceName(d, states?.[d?.entity]);
  return {
    title: fill(TEXT["card.ed_dev_n"], { i: i + 1 }),
    up: fill(TEXT["card.ed_dev_up"], { name }),
    down: fill(TEXT["card.ed_dev_down"], { name }),
    remove: fill(TEXT["card.ed_dev_remove"], { name }),
  };
}

/** `config` = BEFORE the removal; the index is the one AFTER it */
export const focusAfterRemove = (config, i) => (i < listOf(config).length - 1 ? { target: "row", index: i } : { target: "add" });

/** `config` = BEFORE the move. The same button of the moved row; a disabled button cannot take focus, so at either end it is the opposite arrow */
export function focusAfterMove(config, i, delta) {
  const j = i + delta;
  if (j < 0 || j >= listOf(config).length) return { target: "button", key: `${delta < 0 ? "up" : "down"}${i}` };
  const key = delta < 0 ? (j === 0 ? "down" : "up") : (j === listOf(config).length - 1 ? "up" : "down");
  return { target: "button", key: `${key}${j}` };
}
