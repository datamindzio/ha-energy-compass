// S-067 c2, c4, c6, c7, c8 (docs/design/S-067.md §3.3, §3.4, D3 D5 D7 D8 D9; ADR-0052 §2, §3; FM-F9-20): the adapter from HA states
// to the view's input. The adapter is a PURE module (no DOM, no hass object):
//
//   frontend/energy-compass-flow-adapter.js  exports
//     numberOf(state)        -> W | null    one HA state object `{state, attributes:{unit_of_measurement}}` (or undefined) -> watts (§3.4 number rule)
//     socOf(state)           -> % | null    same null rule, unit `%` only as given, outside 0–100 -> null
//     measurementOf(states)  -> {pv_w, grid_w, battery_w, load_w, soc_pct}
//                               states = {flow_pv_power, flow_grid_power, flow_battery_power, flow_load_power, flow_battery_soc}
//                               (each a state object or undefined)
//     hasAnyPower(measurement) -> boolean   false when none of the four power values is a number (card state 4, „Brak danych”)
//     modeOf(state)          -> {control, mode}   the `flow_mode` state object (or undefined) -> the view's meta (§3.4 table);
//                               control = {state, failsafe_reason?}, mode = {mode, balance} | null
//     resolveTheme(config, hass) -> "light" | "dark"   config.theme light/dark wins, else hass.themes.darkMode === true ? dark : light
//     isCompact(widthPx)     -> boolean     width < 300
//     validateConfig(config) -> config      throws Error(card.err_theme text) for a `theme` outside auto|light|dark
// These names are the QA seam; how the card finds the six entities of an entry in the registry (ADR-0052 §3, "the ticket verifies
// against HA 2026.9") and the DOM are the dev's. Everything else about the adapter is free.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const adapter = () => import(pathToFileURL(join(HERE, "energy-compass-flow-adapter.js")).href);
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
const rule = () => import(pathToFileURL(join(HERE, "flow", "flow-rule.js")).href);
const CASES = () => JSON.parse(readFileSync(join(HERE, "flow", "flow-rule.cases.json"), "utf8"));

const st = (state, unit) => ({ state: String(state), attributes: unit === undefined ? {} : { unit_of_measurement: unit } });
const W = (n) => st(n, "W");

// ---- c2: one state -> watts -----------------------------------------------------------------------------------------------------------

for (const [state, unit, want] of [
  ["3000", "W", 3000],
  ["-700", "W", -700],
  ["0", "W", 0],
  ["1234.5", "W", 1234.5],
  ["3.0", "kW", 3000],
  ["0.8", "kW", 800],
  ["-1.5", "kW", -1500],
  ["0.002", "MW", 2000],
  ["unavailable", "W", null],
  ["unknown", "W", null],
  ["", "W", null],
  ["abc", "W", null],
  ["NaN", "W", null],
  ["Infinity", "W", null],
  ["800", "Wh", null], // any other unit is never guessed
  ["800", "kWh", null],
  ["800", undefined, null], // no unit is never guessed
]) {
  test(`S067_c2_numberOf_${JSON.stringify(state)}_${unit}_is_${want}`, async () => {
    const { numberOf } = await adapter();
    assert.equal(numberOf(st(state, unit)), want);
  });
}

test("S067_c6_numberOf_a_missing_state_object_is_null", async () => {
  const { numberOf } = await adapter();
  assert.equal(numberOf(undefined), null);
  assert.equal(numberOf(null), null);
});

for (const [state, unit, want] of [
  ["54", "%", 54],
  ["0", "%", 0],
  ["100", "%", 100],
  ["100.5", "%", null],
  ["-1", "%", null],
  ["unavailable", "%", null],
  ["unknown", "%", null],
  ["abc", "%", null],
]) {
  test(`S067_c6_socOf_${state}_${unit}_is_${want}`, async () => {
    const { socOf } = await adapter();
    assert.equal(socOf(st(state, unit)), want);
  });
}

// ---- c2: E1–E4 with a fake HA (the cases file the panel iterates too), W and kW -----------------------------------------------------

const statesOf = (w, unit = "W") => {
  const f = unit === "kW" ? 1 / 1000 : 1;
  const mk = (v) => (v === null ? st("unavailable", unit) : st(v * f, unit));
  return {
    flow_pv_power: mk(w.pv_w),
    flow_grid_power: mk(w.grid_w),
    flow_battery_power: mk(w.battery_w),
    flow_load_power: mk(w.load_w),
    flow_battery_soc: st(54, "%"),
  };
};
const ribbonsOf = (out) => out.ribbons.map((r) => `${r.from}>${r.to}:${Math.round(r.w)}`);

test("S067_c2_measurementOf_reads_the_five_states_with_the_signs_of_the_contract", async () => {
  const { measurementOf } = await adapter();
  const m = measurementOf(statesOf({ pv_w: 3000, grid_w: -700, battery_w: -1500, load_w: 800 }));
  assert.deepEqual(m, { pv_w: 3000, grid_w: -700, battery_w: -1500, load_w: 800, soc_pct: 54 });
});

for (const unit of ["W", "kW"]) {
  test(`S067_c2_E1_to_E4_from_fake_hass_states_in_${unit}_equal_the_shared_cases`, async () => {
    const { measurementOf } = await adapter();
    const { flowRule } = await rule();
    const file = CASES();
    const wanted = file.cases.filter((c) => /^E[1-4]_/.test(c.name));
    assert.equal(wanted.length, 4);
    for (const c of wanted) {
      const out = flowRule(measurementOf(statesOf(c.in, unit)));
      assert.deepEqual(
        out.ribbons.map((r) => `${r.from}>${r.to}`),
        c.out.ribbons.map((r) => `${r.from}>${r.to}`),
        `${c.name} ribbons`,
      );
      c.out.ribbons.forEach((r, i) => assert.ok(Math.abs(out.ribbons[i].w - r.w) < 1e-3, `${c.name} ${r.from}>${r.to} ${out.ribbons[i].w} vs ${r.w}`));
      for (const [n, v] of Object.entries(c.out.nodes)) assert.ok(Math.abs(out.nodes[n] - v) < 1e-3, `${c.name} node ${n}`);
      assert.equal(out.no_flow, c.out.no_flow, `${c.name} no_flow`);
    }
  });
}

test("S067_c2_E4_nodes_show_15_10_25_W_and_no_ribbon", async () => {
  const { measurementOf } = await adapter();
  const { flowRule } = await rule();
  const out = flowRule(measurementOf(statesOf({ pv_w: 15, grid_w: 10, battery_w: 0, load_w: 25 })));
  assert.equal(out.nodes.pv, 15);
  assert.equal(out.nodes.grid_import, 10);
  assert.equal(out.nodes.home, 25);
  assert.deepEqual(out.ribbons, []);
  assert.equal(out.no_flow, true);
});

test("S067_c2_E1_in_kW_gives_the_same_values_as_in_W_3_0_kW_and_0_8_kW", async () => {
  const { measurementOf } = await adapter();
  const kw = measurementOf({ ...statesOf({ pv_w: 3000, grid_w: -700, battery_w: -1500, load_w: 800 }), flow_pv_power: st("3.0", "kW"), flow_load_power: st("0.8", "kW") });
  assert.equal(kw.pv_w, 3000);
  assert.equal(kw.load_w, 800);
});

test("S067_c2_E1_with_a_unit_Wh_on_pv_makes_only_the_pv_node_no_data", async () => {
  const { measurementOf } = await adapter();
  const { flowRule } = await rule();
  const s = statesOf({ pv_w: 3000, grid_w: -700, battery_w: -1500, load_w: 800 });
  s.flow_pv_power = st("3000", "Wh");
  const out = flowRule(measurementOf(s));
  assert.equal(out.nodes.pv, null);
  assert.equal(out.nodes.home, 800);
  assert.ok(out.ribbons.every((r) => r.from !== "pv"), "no ribbon from the no-data node");
});

// ---- c6 / FM-F9-20: unavailable, unknown, non-numeric -> that node „brak danych”, its ribbons not drawn, the rest works ---------------

test("S067_c6_battery_unavailable_pv_2000_grid_minus_500_load_1500_is_the_edge_case_of_the_cases_file", async () => {
  const { measurementOf } = await adapter();
  const { flowRule } = await rule();
  const edge = CASES().cases.find((c) => c.name === "edge_null_battery_node_no_data_rest_works");
  assert.ok(edge, "the shared cases carry edge_null_battery_node_no_data_rest_works");
  const s = statesOf({ pv_w: 2000, grid_w: -500, battery_w: 0, load_w: 1500 });
  s.flow_battery_power = st("unavailable", "W");
  const out = flowRule(measurementOf(s));
  assert.equal(out.nodes.battery_discharge, null);
  assert.equal(out.nodes.battery_charge, null);
  assert.deepEqual(ribbonsOf(out), ["pv>home:1500", "pv>grid_export:500"]);
  assert.equal(out.nodes.pv, 2000);
  assert.equal(out.nodes.home, 1500);
  assert.equal(out.nodes.grid_export, 500);
  for (const k of ["in", "out"]) assert.ok(edge[k], k);
});

for (const bad of ["unavailable", "unknown", "", "abc"]) {
  for (const key of ["flow_pv_power", "flow_grid_power", "flow_battery_power", "flow_load_power"]) {
    test(`S067_c6_${key}_${JSON.stringify(bad)}_no_ribbon_touches_a_no_data_node_and_the_others_keep_their_numbers`, async () => {
      const { measurementOf } = await adapter();
      const { flowRule } = await rule();
      const s = statesOf({ pv_w: 2000, grid_w: -500, battery_w: 300, load_w: 1800 });
      s[key] = st(bad, "W");
      const out = flowRule(measurementOf(s));
      const nullNodes = Object.entries(out.nodes).filter(([, v]) => v === null).map(([n]) => n);
      const expectNull = {
        flow_pv_power: ["pv"],
        flow_grid_power: ["grid_import", "grid_export"],
        flow_battery_power: ["battery_discharge", "battery_charge"],
        flow_load_power: ["home"],
      }[key];
      assert.deepEqual(nullNodes.sort(), expectNull.sort(), "exactly the nodes of the missing source are no data");
      for (const r of out.ribbons) assert.ok(!nullNodes.includes(r.from) && !nullNodes.includes(r.to), `ribbon ${r.from}>${r.to} touches a no-data node`);
    });
  }
}

test("S067_c6_hasAnyPower_is_false_only_when_all_four_power_values_have_no_number", async () => {
  const { hasAnyPower } = await adapter();
  const none = { pv_w: null, grid_w: null, battery_w: null, load_w: null, soc_pct: 50 };
  assert.equal(hasAnyPower(none), false);
  assert.equal(hasAnyPower({ ...none, load_w: 0 }), true, "0 W is a number");
  assert.equal(hasAnyPower({ ...none, battery_w: -100 }), true);
  assert.equal(hasAnyPower({ ...none, pv_w: 5 }), true);
  assert.equal(hasAnyPower({ ...none, grid_w: 5 }), true);
});

// ---- c4: the mode row (§3.4 table) ----------------------------------------------------------------------------------------------------

const mode = (state, attributes = {}) => ({ state, attributes });

for (const [value, MODE] of [["grid_charge", "GRID_CHARGE"], ["hold", "HOLD"], ["sell", "SELL"], ["self_use", "SELF_USE"]]) {
  for (const balance of [false, true]) {
    test(`S067_c4_modeOf_${value}_balance_${balance}_is_a_plan_with_mode_${MODE}`, async () => {
      const { modeOf } = await adapter();
      const m = modeOf(mode(value, { balance, failsafe_reason: null }));
      assert.equal(m.control.state, "plan");
      assert.equal(m.mode.mode, MODE);
      assert.equal(m.mode.balance, balance);
    });
  }
  test(`S067_c4_modeOf_${value}_without_the_balance_attribute_is_balance_false`, async () => {
    const { modeOf } = await adapter();
    const m = modeOf(mode(value));
    assert.equal(m.control.state, "plan");
    assert.equal(m.mode.balance, false);
  });
}

test("S067_c4_modeOf_control_off_is_control_state_off_and_no_mode", async () => {
  const { modeOf } = await adapter();
  const m = modeOf(mode("control_off", { balance: false, failsafe_reason: null }));
  assert.equal(m.control.state, "off");
  assert.equal(m.mode, null);
});

for (const reason of ["no_plan", "plan_expired", "no_time", "control_disabled", "write_ineffective", "clock_skew"]) {
  test(`S067_c4_modeOf_failsafe_with_reason_${reason}_carries_the_reason`, async () => {
    const { modeOf } = await adapter();
    const m = modeOf(mode("failsafe", { failsafe_reason: reason, balance: false }));
    assert.equal(m.control.state, "failsafe");
    assert.equal(m.control.failsafe_reason, reason);
    assert.equal(m.mode, null);
  });
}

test("S067_c4_modeOf_failsafe_without_a_reason_has_a_null_reason", async () => {
  const { modeOf } = await adapter();
  const m = modeOf(mode("failsafe", { failsafe_reason: null }));
  assert.equal(m.control.state, "failsafe");
  assert.equal(m.control.failsafe_reason ?? null, null);
});

test("S067_c4_FM_F9_22_modeOf_unknown_is_a_plan_with_an_unknown_mode_not_an_error", async () => {
  const { modeOf } = await adapter();
  const m = modeOf(mode("unknown"));
  assert.equal(m.control.state, "plan");
  assert.deepEqual(m.mode, { mode: null, balance: m.mode.balance ?? false });
  assert.equal(m.mode.mode, null);
});

for (const [label, input] of [["unavailable", mode("unavailable")], ["missing entity", undefined], ["another string", mode("sideways")]]) {
  test(`S067_c4_modeOf_${label}_is_control_state_null`, async () => {
    const { modeOf } = await adapter();
    const m = modeOf(input);
    assert.equal(m.control.state, null);
    assert.equal(m.mode, null);
  });
}

test("S067_c4_the_card_has_a_text_for_the_control_unknown_state", async () => {
  const { TEXT } = await texts();
  assert.equal(TEXT["card.control_unknown"], "Stan nieznany — brak danych z integracji");
});

// ---- c7: theme --------------------------------------------------------------------------------------------------------------------------

test("S067_c7_resolveTheme_option_wins_over_the_HA_mode_and_auto_follows_darkMode", async () => {
  const { resolveTheme } = await adapter();
  const dark = { themes: { darkMode: true } };
  const light = { themes: { darkMode: false } };
  assert.equal(resolveTheme({ theme: "dark" }, light), "dark");
  assert.equal(resolveTheme({ theme: "light" }, dark), "light");
  assert.equal(resolveTheme({}, dark), "dark");
  assert.equal(resolveTheme({ theme: "auto" }, dark), "dark");
  assert.equal(resolveTheme({}, light), "light");
  assert.equal(resolveTheme({ theme: "auto" }, light), "light");
});

test("S067_c7_resolveTheme_never_returns_auto_and_defaults_to_light_when_the_mode_is_not_exactly_true", async () => {
  const { resolveTheme } = await adapter();
  for (const hass of [{ themes: {} }, { themes: { darkMode: undefined } }, { themes: { darkMode: "yes" } }, {}]) {
    assert.equal(resolveTheme({ theme: "auto" }, hass), "light");
  }
});

test("S067_c7_a_hass_push_flipping_darkMode_re_resolves_the_theme", async () => {
  const { resolveTheme } = await adapter();
  assert.equal(resolveTheme({}, { themes: { darkMode: false } }), "light");
  assert.equal(resolveTheme({}, { themes: { darkMode: true } }), "dark");
});

for (const bad of ["Dark", "x", "", "DARK", 1, null]) {
  test(`S067_c7_validateConfig_theme_${JSON.stringify(bad)}_throws_card_err_theme`, async () => {
    const { validateConfig } = await adapter();
    const { TEXT } = await texts();
    assert.throws(() => validateConfig({ type: "custom:energy-compass-flow-card", theme: bad }), { message: TEXT["card.err_theme"] });
  });
}

test("S067_c7_validateConfig_accepts_auto_light_dark_absent_and_unknown_keys", async () => {
  const { validateConfig } = await adapter();
  for (const cfg of [{}, { theme: "auto" }, { theme: "light" }, { theme: "dark" }, { title: "x", entry: "abc", future_key: 1 }]) {
    assert.doesNotThrow(() => validateConfig(cfg));
  }
});

// ---- c8: compact below 300 px ------------------------------------------------------------------------------------------------------------

for (const [w, want] of [[260, true], [280, true], [299, true], [299.9, true], [300, false], [374, false], [1280, false]]) {
  test(`S067_c8_isCompact_${w}_px_is_${want}`, async () => {
    const { isCompact } = await adapter();
    assert.equal(isCompact(w), want);
  });
}
