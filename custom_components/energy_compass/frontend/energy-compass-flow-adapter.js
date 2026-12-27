// Adapter from Home Assistant states to the flow view's input (docs/design/S-067.md §3.3, §3.4; ADR-0052 §2, §3; FM-F9-20).
// Pure: no DOM, no hass object kept, no timers. The card owns the DOM; the numbers and the shapes come from `flow/flow-rule.js`.
import { flowRule } from "./flow/flow-rule.js";
import { TEXT } from "./energy-compass-flow-texts.js";

export const PLATFORM = "energy_compass";
export const POWER_KEYS = ["flow_pv_power", "flow_grid_power", "flow_battery_power", "flow_load_power"];
export const FLOW_KEYS = [...POWER_KEYS, "flow_battery_soc", "flow_mode"];
const UNIT_FACTOR = { W: 1, kW: 1000, MW: 1000000 };
const NUMBER = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;
const PLAN_MODES = { grid_charge: "GRID_CHARGE", hold: "HOLD", sell: "SELL", self_use: "SELF_USE" };
const THEMES = ["auto", "light", "dark"];
export const KINDS = ["included", "excluded"];
export const COMPACT_BELOW_PX = 300;

const parse = (state) => {
  const raw = state?.state;
  if (typeof raw !== "string" || !NUMBER.test(raw.trim())) return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
};

/** one HA state object -> watts, or null (unavailable, unknown, not a number, a unit that is not W / kW / MW) */
export function numberOf(state) {
  const n = parse(state);
  const f = Object.hasOwn(UNIT_FACTOR, state?.attributes?.unit_of_measurement) ? UNIT_FACTOR[state.attributes.unit_of_measurement] : undefined;
  return n === null || f === undefined ? null : n * f;
}

/** the SOC state -> percent, only with the unit `%` and inside 0-100 */
export function socOf(state) {
  const n = parse(state);
  return n !== null && state.attributes?.unit_of_measurement === "%" && n >= 0 && n <= 100 ? n : null;
}

export function measurementOf(states) {
  return {
    pv_w: numberOf(states.flow_pv_power),
    grid_w: numberOf(states.flow_grid_power),
    battery_w: numberOf(states.flow_battery_power),
    load_w: numberOf(states.flow_load_power),
    soc_pct: socOf(states.flow_battery_soc),
  };
}

/** false when none of the four powers is a number: the card shows „Brak danych” instead of the chart */
export const hasAnyPower = (m) => [m.pv_w, m.grid_w, m.battery_w, m.load_w].some((v) => typeof v === "number");

/** the `flow_mode` state -> the view's `control` / `mode` (§3.4 table) */
export function modeOf(state) {
  const value = state?.state;
  const attrs = state?.attributes ?? {};
  if (typeof value === "string" && Object.hasOwn(PLAN_MODES, value)) return { control: { state: "plan" }, mode: { mode: PLAN_MODES[value], balance: attrs.balance === true } };
  if (value === "unknown") return { control: { state: "plan" }, mode: { mode: null, balance: attrs.balance === true } };
  if (value === "control_off") return { control: { state: "off" }, mode: null };
  if (value === "failsafe") return { control: { state: "failsafe", failsafe_reason: attrs.failsafe_reason ?? null }, mode: null };
  return { control: { state: null }, mode: null };
}

/** true when `control_off` speaks only for Home Assistant's own control (ADR-0010); a missing or other `control_by` is not */
export const isHaControlOff = (state) => state?.state === "control_off" && state.attributes?.control_by === "home_assistant";

/** `light` / `dark` of the card option, else HA's own dark mode; never `auto` */
export function resolveTheme(config, hass) {
  if (config?.theme === "light" || config?.theme === "dark") return config.theme;
  return hass?.themes?.darkMode === true ? "dark" : "light";
}

export const isCompact = (widthPx) => widthPx < COMPACT_BELOW_PX;

export const MAX_DEVICES = 6;

export function validateConfig(config) {
  if (config?.theme !== undefined && !THEMES.includes(config.theme)) throw new Error(TEXT["card.err_theme"]);
  const devices = config?.devices;
  if (devices !== undefined) {
    if (!Array.isArray(devices)) throw new Error(TEXT["card.err_devices"]);
    if (devices.length > MAX_DEVICES) throw new Error(TEXT["card.err_devices_limit"]);
    for (const d of devices) {
      if (typeof d?.entity !== "string" || d.entity === "") throw new Error(TEXT["card.err_device_entity"]);
      if (Object.hasOwn(d, "kind") && !KINDS.includes(d.kind)) throw new Error(TEXT["card.err_device_kind"]);
    }
  }
  return config;
}

// ---- device layer (docs/design/S-068.md §3.5) ----------------------------------------------------------------------------------------------

const configDevices = (config) => (Array.isArray(config?.devices) ? config.devices : []);
const text = (v) => (typeof v === "string" && v !== "" ? v : null);

/** the name a device row shows: the config name, else HA's friendly name (follows a rename), else the entity id */
export const deviceName = (device, state) => text(device?.name) ?? text(state?.attributes?.friendly_name) ?? device?.entity ?? "";

/** config.devices -> [{p_w, name, icon, kind?, show?}] in config order (`kind` only when the entry has one: S-076 §3.2; `show: "home"` only on an excluded entry with exactly that value: S-085 §3.4) */
export function devicesOf(config, states) {
  return configDevices(config).map((d) => ({
    p_w: numberOf(states?.[d.entity]),
    name: deviceName(d, states?.[d.entity]),
    icon: text(d.icon),
    ...(KINDS.includes(d.kind) ? { kind: d.kind } : {}),
    ...(d.kind === "excluded" && d.show === "home" ? { show: "home" } : {}),
  }));
}

/** the shared rule's output with the device layer; each `devices[i]` also carries `name`, `icon` and `kind` when set (the rule stays pure numbers; `place` comes from the rule); `partial` comes from the rule */
export function flowWithDevices(measurement, config, states) {
  const devices = devicesOf(config, states);
  const out = flowRule({ ...measurement, devices: devices.map(({ p_w, kind, show }) => ({ p_w, ...(kind ? { kind } : {}), ...(show ? { show } : {}) })) });
  return { ...out, devices: out.devices.map((d, i) => ({ ...d, name: devices[i].name, icon: devices[i].icon, ...(devices[i].kind ? { kind: devices[i].kind } : {}) })) };
}

export const deviceEntityIds = (config) => configDevices(config).map((d) => d.entity);

/** true when a device entity's state object differs (identity) between two `hass.states` maps */
export const deviceStatesChanged = (prev, next, config) => deviceEntityIds(config).some((id) => prev?.[id] !== next?.[id]);

/** the rows `getCardSize()` adds for `count` devices shown in Dom (+ „Pozostałe”) */
export function deviceCardSize(count, compact) {
  if (!count) return 0;
  const m = count + 1;
  return compact ? Math.ceil((8 + 17 + m * 24) / 50) : Math.ceil((12 + 1 + 12 + 21 + Math.max(m * 44 + (m - 1) * 8, 68)) / 50);
}

/** the rows `getCardSize()` adds for `n` separate devices beside Dom (S-085 §3.4); 0 adds nothing */
export function separateCardSize(n, compact) {
  if (!n) return 0;
  return compact ? Math.ceil((25 + 28 * n) / 50) : Math.ceil((58 * n + 8 * (n - 1) + 12) / 50);
}

/** `{h, n}` of the config alone: devices shown in Dom, and excluded devices without `show: "home"` (separate) */
export function deviceSplit(config) {
  const list = configDevices(config);
  const n = list.filter((d) => d?.kind === "excluded" && d.show !== "home").length;
  return { h: list.length - n, n };
}

/**
 * The flow sensors of every Energy Compass entry, from HA's frontend entity registry (`hass.entities`: `platform`,
 * `translation_key`, `device_id`; its display entries carry no unique id or config entry id) and the device registry
 * (`hass.devices[id].primary_config_entry`). The sensors set `translation_key` = their key, so the card never reads entity ids.
 * -> Map<entryId, {title, entities: {flow_pv_power: entity_id, ...}}>
 */
export function discoverEntries(hass) {
  const entries = new Map();
  for (const [entityId, reg] of Object.entries(hass?.entities ?? {})) {
    if (reg?.platform !== PLATFORM || !FLOW_KEYS.includes(reg.translation_key)) continue;
    const device = hass.devices?.[reg.device_id];
    const entryId = device?.primary_config_entry ?? device?.config_entries?.[0] ?? reg.device_id ?? "";
    if (!entries.has(entryId)) entries.set(entryId, { title: device?.name_by_user ?? device?.name ?? entryId, entities: {} });
    entries.get(entryId).entities[reg.translation_key] = reg.entity_id ?? entityId;
  }
  return entries;
}

/**
 * The card-level state of §3.5: {kind: "loading"} | {kind: "pick_entry"} | {kind: "not_found"} | {kind: "ready", entities, entryId}.
 * "empty" (row 4) needs the states, so the card decides it from `hasAnyPower`.
 */
export function selectEntry(hass, config) {
  if (!hass || !hass.entities) return { kind: "loading" };
  const entries = discoverEntries(hass);
  if (!config?.entry && entries.size >= 2) return { kind: "pick_entry" };
  const entryId = config?.entry || [...entries.keys()][0];
  const found = entries.get(entryId);
  return found ? { kind: "ready", entryId, entities: found.entities } : { kind: "not_found" };
}
