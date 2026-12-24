// S-144 test fixtures: the HA mock's `hass` object. Pure data, no Node imports: test-s144-card.mjs imports it and
// test-s144-layout.mjs serves it to the browser. Not a test file (no `test-` prefix).

const reg = (key) => [`sensor.${key}_a`, { entity_id: `sensor.${key}_a`, platform: "energy_compass", translation_key: key, device_id: "dev_a" }];
const FLOW_KEYS = ["flow_pv_power", "flow_grid_power", "flow_battery_power", "flow_load_power", "flow_battery_soc", "flow_mode"];
const live = (value, unit = "W") => ({ state: String(value), last_updated: `t${value}`, attributes: { unit_of_measurement: unit } });
const gone = () => ({ state: "unavailable", last_updated: "gone", attributes: { unit_of_measurement: "W" } });
export const DEV = (i) => `sensor.device_${i}_power`;

/** `null` anywhere = the entity is `unavailable`; `devices` are the watts of `DEV(i)` */
export function hassOf({ pv, grid, battery, load, soc = 64, devices = [], dark = false }) {
  const state = (v, unit) => (v === null ? gone() : live(v, unit));
  const states = {
    "sensor.flow_pv_power_a": state(pv),
    "sensor.flow_grid_power_a": state(grid),
    "sensor.flow_battery_power_a": state(battery),
    "sensor.flow_load_power_a": state(load),
    "sensor.flow_battery_soc_a": state(soc, "%"),
  };
  devices.forEach((w, i) => { states[DEV(i)] = state(w); });
  return {
    entities: Object.fromEntries(FLOW_KEYS.map(reg)),
    devices: { dev_a: { name: "EC a", primary_config_entry: "a", config_entries: ["a"] } },
    states,
    themes: { darkMode: dark },
  };
}

/** S-143 criterion 3 (design §8 „C3”) */
export const C3 = { pv: 3000, grid: -700, battery: -1500, load: 800, soc: 64 };

const sep = (i, name, extra = {}) => ({ entity: DEV(i), name, kind: "excluded", ...extra });
const SIX = ["Ładowarka EV", "Ładowarka EV gościnna", "Klimatyzacja w sypialni na piętrze", "Sauna", "Podgrzewacz basenu", "Warsztat"];

/** card `devices` + the `hass` input, per layout scenario */
export const SCENES = {
  sep0: { devices: [], in: C3 },
  sep1: { devices: [sep(0, SIX[0], { icon: "mdi:ev-station" })], in: { ...C3, devices: [7000] } },
  sep6: { devices: SIX.map((n, i) => sep(i, n)), in: { ...C3, devices: [7000, 3000, 900, 450, 60, 150] } },
  home: {
    devices: [{ entity: DEV(0), name: "Pompa ciepła", kind: "included", icon: "mdi:heat-pump" }, sep(1, SIX[0], { icon: "mdi:ev-station" })],
    in: { ...C3, load: 2500, devices: [1200, 7000] },
  },
  missing: {
    devices: [sep(0, "Podgrzewacz wody użytkowej w garażu n.2")],
    in: { pv: null, grid: -700, battery: null, load: null, soc: null, devices: [null] },
  },
  outside_home: { devices: [sep(0, "Sauna", { show: "home" })], in: { ...C3, devices: [null] } },
  outside_separate: { devices: [sep(0, "Ładowarka EV")], in: { ...C3, devices: [null] } },
};
