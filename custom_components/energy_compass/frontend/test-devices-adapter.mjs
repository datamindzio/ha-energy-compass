// S-068 c2, c3, c5, c6 (docs/design/S-068.md §3.3, §3.5, §3.6, §8 D1 D2 D3 D4 D13; ADR-0052 §4; ADR-0051): the card's device adapter —
// fake `hass.states` in, the vendored rule's output with the device layer out. Pure functions, no DOM, no hass object.
//
// Seams (QA, S-068; they extend `frontend/energy-compass-flow-adapter.js` of S-067, see test-adapter.mjs):
//   devicesOf(config, states)            -> [{p_w, name, icon}]   one per config.devices[i], config order. `states` is `hass.states`
//                                           (entity_id -> {state, attributes}). p_w = numberOf(states[entity]) (negative as is;
//                                           missing entity -> null). name = config name if a non-empty string, else
//                                           attributes.friendly_name, else the entity id. icon = config icon (string) or null.
//   flowWithDevices(measurement, config, states)
//                                        -> flowRule({...measurement, devices: [{p_w}, …]}) output (vendored `flow/flow-rule.js`),
//                                           each `devices[i]` of the output extended with `name` and `icon` (§3.5). No `devices`
//                                           in config (or []) -> `devices: []`, `rest: null`.
//   deviceEntityIds(config)              -> string[]   every config.devices[i].entity (what the card must watch besides flow_*).
//   deviceStatesChanged(prev, next, config) -> boolean  identity compare (`!==`) of the device entities' state objects in two
//                                           `hass.states` maps (S-067 §2 step 4): a push touching only other entities -> false.
//   deviceCardSize(count, compact)       -> integer   the rows `getCardSize()` adds for `count` devices (§3.5); 0 devices -> 0.
//   validateConfig(config)               -> config    (S-067 seam) now also validates `devices` (§3.6).
// How the card finds the six flow_* entities, the DOM and the view call are the dev's.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const adapter = () => import(pathToFileURL(join(HERE, "energy-compass-flow-adapter.js")).href);
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
const CASES = () => JSON.parse(readFileSync(join(HERE, "flow", "flow-rule.cases.json"), "utf8"));
const CARD = join(HERE, "energy-compass-flow-card.js");

const st = (state, unit, extra = {}) => ({ state: String(state), attributes: { ...(unit === undefined ? {} : { unit_of_measurement: unit }), ...extra } });
const DEV = (i) => `sensor.device_${i}_power`;

// L watts as the load sensor; every other source 0 unless the case says otherwise (the cases file gives pv/grid/battery too).
const measurementOf = (inp) => ({ pv_w: inp.pv_w, grid_w: inp.grid_w, battery_w: inp.battery_w, load_w: inp.load_w, soc_pct: 50 });
const configOf = (n, extra = []) => ({ type: "custom:energy-compass-flow-card", devices: Array.from({ length: n }, (_, i) => ({ entity: DEV(i), ...(extra[i] ?? {}) })) });
const statesOf = (watts, unit = "W") =>
  Object.fromEntries(
    watts.map((w, i) => [DEV(i), w === null ? st("unavailable", unit) : st(unit === "kW" ? w / 1000 : w, unit, { friendly_name: `Friendly ${i}` })]),
  );

// ---- D1 (c2): every S068_* case of the vendored cases file, through fake states ------------------------------------------------------

test("S068_c2_D1_the_vendored_cases_file_carries_the_seven_S068_cases", () => {
  assert.ok(existsSync(join(HERE, "flow", "flow-rule.cases.json")), "flow/flow-rule.cases.json (vendored, T-691/T-718)");
  const names = CASES().cases.map((c) => c.name).filter((n) => n.startsWith("S068_"));
  assert.deepEqual(names.sort(), [
    "S068_device_above_home_rest_zero_not_drawn",
    "S068_devices_rest_500",
    "S068_no_devices_no_rest_node",
    "S068_null_home_rest_no_data",
    "S068_seventh_device_ignored",
    "S068_small_device_value_shown_ribbon_hidden",
    "S068_unavailable_device_not_in_sum",
  ]);
});

for (const unit of ["W", "kW"]) {
  for (const name of [
    "S068_devices_rest_500",
    "S068_device_above_home_rest_zero_not_drawn",
    "S068_unavailable_device_not_in_sum",
    "S068_small_device_value_shown_ribbon_hidden",
    "S068_no_devices_no_rest_node",
    "S068_null_home_rest_no_data",
  ]) {
    test(`S068_c2_D1_${name}_from_fake_hass_states_in_${unit}_equals_the_case`, async () => {
      const { flowWithDevices } = await adapter();
      const c = CASES().cases.find((x) => x.name === name);
      assert.ok(c, `${name} in flow/flow-rule.cases.json`);
      const watts = c.in.devices.map((d) => d.p_w);
      const out = flowWithDevices(measurementOf(c.in), configOf(watts.length), statesOf(watts, unit));
      assert.equal(out.devices.length, c.out.devices.length, "one output entry per configured device");
      c.out.devices.forEach((want, i) => {
        assert.equal(out.devices[i].w === null ? null : Math.round(out.devices[i].w), want.w, `${name} devices[${i}].w`);
        assert.equal(out.devices[i].drawn, want.drawn, `${name} devices[${i}].drawn`);
      });
      if (c.out.rest === null) assert.equal(out.rest, null, `${name}: no Pozostałe`);
      else {
        assert.equal(out.rest.w === null ? null : Math.round(out.rest.w), c.out.rest.w, `${name} rest.w`);
        assert.equal(out.rest.drawn, c.out.rest.drawn, `${name} rest.drawn`);
      }
      assert.deepEqual(
        out.ribbons.map((r) => `${r.from}>${r.to}:${Math.round(r.w)}`),
        c.out.ribbons.map((r) => `${r.from}>${r.to}:${r.w}`),
        `${name}: the main ribbons are untouched by the device layer`,
      );
    });
  }
}

test("S068_c2_L3000_heat_pump_1800_boiler_700_rest_500_from_the_acceptance_text", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 3000, grid_w: 0, battery_w: 0, load_w: 3000, soc_pct: 50 }, configOf(2), statesOf([1800, 700]));
  assert.deepEqual(out.devices.map((d) => [d.w, d.drawn]), [[1800, true], [700, true]]);
  assert.deepEqual([out.rest.w, out.rest.drawn], [500, true]);
});

test("S068_c2_L1000_ev_charger_1200_shows_1200_as_measured_rest_0_and_no_rest_ribbon", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 0, load_w: 1000, soc_pct: 50 }, configOf(1), statesOf([1200]));
  assert.deepEqual([out.devices[0].w, out.devices[0].drawn], [1200, true]);
  assert.deepEqual([out.rest.w, out.rest.drawn], [0, false]);
});

test("S068_c2_D1_S068_seventh_device_ignored_the_rule_guard_is_a_second_line_of_defence", async () => {
  const { flowWithDevices } = await adapter();
  const c = CASES().cases.find((x) => x.name === "S068_seventh_device_ignored");
  const out = flowWithDevices(measurementOf(c.in), configOf(7), statesOf(new Array(7).fill(100)));
  assert.equal(out.devices.length, 6, "the rule keeps six");
  assert.deepEqual([out.rest.w, out.rest.drawn], [100, true]);
});

// ---- D4 (c2): units, names, icons ------------------------------------------------------------------------------------------------------

test("S068_c2_D4_a_kW_device_1_8_is_1800_W", async () => {
  const { devicesOf, flowWithDevices } = await adapter();
  const states = { [DEV(0)]: st("1.8", "kW") };
  assert.equal(devicesOf(configOf(1), states)[0].p_w, 1800);
  const out = flowWithDevices({ pv_w: 3000, grid_w: 0, battery_w: 0, load_w: 3000, soc_pct: 50 }, configOf(1), states);
  assert.equal(Math.round(out.devices[0].w), 1800);
  assert.equal(Math.round(out.rest.w), 1200);
});

test("S068_c2_D4_name_is_the_config_name_else_friendly_name_else_the_entity_id", async () => {
  const { devicesOf } = await adapter();
  const states = {
    [DEV(0)]: st(10, "W", { friendly_name: "Heat pump HA" }),
    [DEV(1)]: st(10, "W", { friendly_name: "Boiler HA" }),
    [DEV(2)]: st(10, "W"),
  };
  const cfg = configOf(4, [{ name: "Pompa" }, {}, {}, {}]);
  const d = devicesOf(cfg, states);
  assert.equal(d[0].name, "Pompa", "config name wins");
  assert.equal(d[1].name, "Boiler HA", "friendly_name");
  assert.equal(d[2].name, DEV(2), "no friendly name -> entity id");
  assert.equal(d[3].name, DEV(3), "entity missing from hass.states -> entity id");
});

test("S068_c2_D4_an_empty_or_non_string_name_is_treated_as_absent", async () => {
  const { devicesOf } = await adapter();
  const states = statesOf([10, 10, 10]);
  const d = devicesOf(configOf(3, [{ name: "" }, { name: 5 }, { name: null }]), states);
  assert.deepEqual(d.map((x) => x.name), ["Friendly 0", "Friendly 1", "Friendly 2"]);
});

test("S068_c2_D4_the_name_follows_an_HA_rename_on_the_next_call", async () => {
  const { devicesOf } = await adapter();
  const cfg = configOf(1);
  assert.equal(devicesOf(cfg, { [DEV(0)]: st(10, "W", { friendly_name: "Old" }) })[0].name, "Old");
  assert.equal(devicesOf(cfg, { [DEV(0)]: st(10, "W", { friendly_name: "New" }) })[0].name, "New");
});

test("S068_c2_D4_icon_is_the_config_icon_or_null_and_a_non_string_icon_is_absent", async () => {
  const { devicesOf } = await adapter();
  const states = statesOf([10, 10, 10]);
  const d = devicesOf(configOf(3, [{ icon: "mdi:heat-pump" }, {}, { icon: 7 }]), states);
  assert.deepEqual(d.map((x) => x.icon), ["mdi:heat-pump", null, null]);
});

test("S068_c2_D4_the_output_devices_carry_name_and_icon_next_to_the_rule_numbers", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 3000, grid_w: 0, battery_w: 0, load_w: 3000, soc_pct: 50 }, configOf(2, [{ name: "Pompa", icon: "mdi:heat-pump" }, {}]), statesOf([1800, 700]));
  assert.equal(out.devices[0].name, "Pompa");
  assert.equal(out.devices[0].icon, "mdi:heat-pump");
  assert.equal(out.devices[1].name, "Friendly 1");
  assert.equal(out.devices[1].icon, null);
  assert.equal(out.devices[0].w, 1800);
});

test("S068_c2_D4_deviceEntityIds_lists_the_configured_entities_in_order", async () => {
  const { deviceEntityIds } = await adapter();
  assert.deepEqual(deviceEntityIds(configOf(3)), [DEV(0), DEV(1), DEV(2)]);
  assert.deepEqual(deviceEntityIds({}), []);
  assert.deepEqual(deviceEntityIds({ devices: [] }), []);
});

test("S068_c2_D4_a_push_changing_only_a_device_entity_counts_as_changed_an_unrelated_one_does_not", async () => {
  const { deviceStatesChanged } = await adapter();
  const cfg = configOf(2);
  const prev = { ...statesOf([100, 200]), "sensor.unrelated": st(1, "W") };
  assert.equal(deviceStatesChanged(prev, { ...prev, [DEV(1)]: st(250, "W") }, cfg), true, "device state object replaced");
  assert.equal(deviceStatesChanged(prev, { ...prev, "sensor.unrelated": st(2, "W") }, cfg), false, "unrelated entity");
  assert.equal(deviceStatesChanged(prev, { ...prev }, cfg), false, "same state objects -> not changed (identity compare)");
  const gone = { ...prev };
  delete gone[DEV(0)];
  assert.equal(deviceStatesChanged(prev, gone, cfg), true, "an entity vanishing from hass.states is a change");
  assert.equal(deviceStatesChanged(prev, { ...prev, "sensor.x": st(1, "W") }, { devices: [] }), false, "no devices -> never");
});

// ---- D2 (c3): a dead sensor is „brak danych”, out of ΣPi ----------------------------------------------------------------------------------

for (const [label, make] of [
  ["unavailable", () => st("unavailable", "W")],
  ["unknown", () => st("unknown", "W")],
  ["empty string", () => st("", "W")],
  ["abc", () => st("abc", "W")],
  ["unit Wh", () => st("800", "Wh")],
  ["no unit", () => st("800")],
  ["missing from hass.states", () => undefined],
]) {
  test(`S068_c3_D2_a_device_that_is_${label.replaceAll(" ", "_")}_has_no_value_no_ribbon_and_is_not_in_the_sum`, async () => {
    const { devicesOf, flowWithDevices } = await adapter();
    const states = { [DEV(1)]: st(500, "W") };
    if (make()) states[DEV(0)] = make();
    assert.equal(devicesOf(configOf(2), states)[0].p_w, null);
    const out = flowWithDevices({ pv_w: 0, grid_w: 2000, battery_w: 0, load_w: 2000, soc_pct: 50 }, configOf(2), states);
    assert.deepEqual([out.devices[0].w, out.devices[0].drawn], [null, false], "„brak danych”, no ribbon");
    assert.deepEqual([out.devices[1].w, out.devices[1].drawn], [500, true]);
    assert.deepEqual([out.rest.w, out.rest.drawn], [1500, true], "L 2000 − Σ(other devices) 500");
  });
}

test("S068_c3_D2_every_device_dead_leaves_the_whole_load_in_Pozostale", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 900, battery_w: 0, load_w: 900, soc_pct: 50 }, configOf(2), statesOf([null, null]));
  assert.deepEqual(out.devices.map((d) => d.w), [null, null]);
  assert.deepEqual([out.rest.w, out.rest.drawn], [900, true]);
});

test("S068_c3_D2_a_push_bringing_the_number_back_draws_the_ribbon_again", async () => {
  const { flowWithDevices } = await adapter();
  const m = { pv_w: 0, grid_w: 2000, battery_w: 0, load_w: 2000, soc_pct: 50 };
  const down = flowWithDevices(m, configOf(2), statesOf([null, 500]));
  const up = flowWithDevices(m, configOf(2), statesOf([800, 500]));
  assert.equal(down.devices[0].drawn, false);
  assert.deepEqual([up.devices[0].w, up.devices[0].drawn], [800, true]);
  assert.equal(up.rest.w, 700);
});

test("S068_c3_a_dead_home_sensor_shows_device_numbers_draws_no_device_ribbon_and_rest_is_no_data", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 2000, grid_w: -2000, battery_w: 0, load_w: null, soc_pct: 50 }, configOf(2), statesOf([1800, 700]));
  assert.deepEqual(out.devices.map((d) => [d.w, d.drawn]), [[1800, false], [700, false]]);
  assert.deepEqual([out.rest.w, out.rest.drawn], [null, false]);
});

// ---- D3 (c6): below 20 W no ribbon ---------------------------------------------------------------------------------------------------------

for (const [w, drawn] of [[12, false], [19, false], [19.9, false], [20, true], [21, true], [0, false]]) {
  test(`S068_c6_D3_a_${w}_W_device_is_${drawn ? "drawn" : "not_drawn"}_and_keeps_its_value`, async () => {
    const { flowWithDevices } = await adapter();
    const out = flowWithDevices({ pv_w: 0, grid_w: 600, battery_w: 0, load_w: 600, soc_pct: 50 }, configOf(1), statesOf([w]));
    assert.equal(out.devices[0].drawn, drawn);
    assert.equal(out.devices[0].w, w, "the value is still there for the node");
    assert.ok(Math.abs(out.rest.w - (600 - w)) < 1e-6, "a small device is still in ΣPi");
  });
}

test("S068_c6_D3_a_negative_device_reading_goes_to_the_rule_as_is_and_draws_nothing", async () => {
  const { devicesOf, flowWithDevices } = await adapter();
  const states = statesOf([-200]);
  assert.equal(devicesOf(configOf(1), states)[0].p_w, -200, "the adapter does not clip");
  const out = flowWithDevices({ pv_w: 0, grid_w: 600, battery_w: 0, load_w: 600, soc_pct: 50 }, configOf(1), states);
  assert.equal(out.devices[0].drawn, false);
  assert.equal(out.rest.w, 600, "a clipped (0 W) device takes nothing from the rest");
});

// ---- c5: 0 devices = S-067 exactly ---------------------------------------------------------------------------------------------------------

for (const [label, cfg] of [["absent", { type: "custom:energy-compass-flow-card" }], ["an empty list", { devices: [] }]]) {
  test(`S068_c5_devices_${label.replaceAll(" ", "_")}_means_no_device_layer_and_no_rest`, async () => {
    const { devicesOf, flowWithDevices, deviceCardSize } = await adapter();
    assert.deepEqual(devicesOf(cfg, {}), []);
    const out = flowWithDevices({ pv_w: 0, grid_w: 600, battery_w: 0, load_w: 600, soc_pct: 50 }, cfg, {});
    assert.deepEqual(out.devices, []);
    assert.equal(out.rest, null);
    assert.equal(deviceCardSize(0, false), 0);
    assert.equal(deviceCardSize(0, true), 0);
  });
}

// ---- §3.5 getCardSize ---------------------------------------------------------------------------------------------------------------------

for (const [n, full, compact] of [[1, 3, 2], [2, 4, 2], [3, 5, 3], [6, 9, 4]]) {
  test(`S068_c2_getCardSize_adds_${full}_rows_full_and_${compact}_compact_for_${n}_devices`, async () => {
    const { deviceCardSize } = await adapter();
    // full: ceil((12 + 1 + 12 + 21 + max(m·44 + (m−1)·8, 68)) / 50), m = n + 1;  compact: ceil((8 + 17 + m·24) / 50)
    assert.equal(deviceCardSize(n, false), full);
    assert.equal(deviceCardSize(n, true), compact);
  });
}

// ---- D13: setConfig / validateConfig ------------------------------------------------------------------------------------------------------

test("S068_D13_devices_that_is_not_a_list_throws_card_err_devices", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  for (const bad of ["x", 5, {}, { entity: "sensor.a" }, true]) {
    assert.throws(() => validateConfig({ devices: bad }), { message: TEXT["card.err_devices"] }, JSON.stringify(bad));
  }
});

test("S068_D13_more_than_six_entries_throws_card_err_devices_limit", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  assert.throws(() => validateConfig(configOf(7)), { message: TEXT["card.err_devices_limit"] });
  assert.throws(() => validateConfig(configOf(12)), { message: TEXT["card.err_devices_limit"] });
});

test("S068_D13_an_entry_without_a_non_empty_string_entity_throws_card_err_device_entity", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  for (const entry of [{ name: "a" }, { entity: "" }, { entity: 5 }, { entity: null }, "sensor.a", null, 7]) {
    assert.throws(() => validateConfig({ devices: [{ entity: "sensor.ok" }, entry] }), { message: TEXT["card.err_device_entity"] }, JSON.stringify(entry));
  }
});

test("S068_D13_six_valid_devices_one_to_six_and_the_empty_list_do_not_throw", async () => {
  const { validateConfig } = await adapter();
  for (const n of [0, 1, 2, 5, 6]) assert.doesNotThrow(() => validateConfig(configOf(n)), `${n} devices`);
  assert.doesNotThrow(() => validateConfig({ type: "x" }), "absent");
});

test("S068_D13_other_types_of_name_and_icon_and_unknown_keys_in_an_entry_are_ignored_not_errors", async () => {
  const { validateConfig } = await adapter();
  assert.doesNotThrow(() => validateConfig({ devices: [{ entity: "sensor.a", name: 5, icon: {}, colour: "red" }] }));
});

test("S068_D13_the_same_entity_twice_in_yaml_is_allowed_and_counted_twice", async () => {
  const { validateConfig, devicesOf, flowWithDevices } = await adapter();
  const cfg = { devices: [{ entity: DEV(0) }, { entity: DEV(0) }] };
  assert.doesNotThrow(() => validateConfig(cfg));
  const states = statesOf([400]);
  assert.equal(devicesOf(cfg, states).length, 2);
  const out = flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 0, load_w: 1000, soc_pct: 50 }, cfg, states);
  assert.equal(out.rest.w, 200, "1000 − 400 − 400");
});

test("S068_D13_devices_is_validated_together_with_theme_the_theme_error_is_kept", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  assert.throws(() => validateConfig({ theme: "x", devices: configOf(1).devices }), { message: TEXT["card.err_theme"] });
});

test("S068_D13_the_card_setConfig_throws_the_device_errors_before_touching_the_element", async () => {
  assert.ok(existsSync(CARD), "frontend/energy-compass-flow-card.js");
  const defs = new Map();
  globalThis.HTMLElement = class HTMLElement {
    attachShadow() {
      return { appendChild() {}, append() {}, querySelector: () => null, querySelectorAll: () => [], innerHTML: "" };
    }
  };
  globalThis.customElements = {
    get: (n) => defs.get(n),
    define: (n, c) => defs.set(n, c),
    whenDefined: async (n) => defs.get(n),
  };
  globalThis.window = globalThis;
  await import(`${pathToFileURL(CARD).href}?s068setconfig`);
  const { TEXT } = await texts();
  const Card = defs.get("energy-compass-flow-card");
  assert.ok(Card, "the card element is defined");
  const bare = Object.create(Card.prototype);
  assert.throws(() => bare.setConfig({ type: "custom:energy-compass-flow-card", devices: "x" }), { message: TEXT["card.err_devices"] });
  assert.throws(() => bare.setConfig({ type: "custom:energy-compass-flow-card", ...configOf(7) }), { message: TEXT["card.err_devices_limit"] });
  assert.throws(() => bare.setConfig({ type: "custom:energy-compass-flow-card", devices: [{ name: "a" }] }), { message: TEXT["card.err_device_entity"] });
});
