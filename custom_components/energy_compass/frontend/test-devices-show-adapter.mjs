// S-085 c2, c3, c4 (docs/design/S-085.md §3.1, §3.4, §8 D6 D7 D8 in the ems repo; ADR-0062 §5, §6): the ADAPTER with `devices[].show`, and the vendored
// flow-shared v3 cases it is held to. Seam (QA, S-085 §3.4):
//   devicesOf(config, states) -> [{p_w, name, icon, kind?, show?}]   `show: "home"` ONLY when the entry is `kind: "excluded"` and `show` is exactly "home";
//                                                                  in every other case (absent, "separate", unknown, null, a list, an included entry) NO `show` member
//   flowWithDevices(...)      -> `devices[i]` carries `place` ("home" | "separate", flow-shared v3 output) next to name, icon, kind; nodes `dev:<i>` for separate loads
//   validateConfig(config)    -> never throws because of `show` (S-085 §3.1)
// The S084_* cases come from `flow/flow-rule.cases.json` after `make flow-export` of flow-shared v3 (ems T-991): until it is vendored they are missing and
// every test of the loop below is red for that reason.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "./s144-red.mjs";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const adapter = () => import(pathToFileURL(join(HERE, "energy-compass-flow-adapter.js")).href);
const CASES = () => JSON.parse(readFileSync(join(HERE, "flow", "flow-rule.cases.json"), "utf8"));
const byName = (name) => {
  const c = CASES().cases.find((x) => x.name === name);
  assert.ok(c, `${name} in flow/flow-rule.cases.json (make flow-export of flow-shared v3)`);
  return c;
};

const st = (state, unit, extra = {}) => ({ state: String(state), attributes: { ...(unit === undefined ? {} : { unit_of_measurement: unit }), ...extra } });
const DEV = (i) => `sensor.device_${i}_power`;
const measurementOf = (inp) => ({ pv_w: inp.pv_w, grid_w: inp.grid_w, battery_w: inp.battery_w, load_w: inp.load_w, soc_pct: 50 });
const statesOf = (watts, unit = "W") =>
  Object.fromEntries(watts.map((w, i) => [DEV(i), w === null ? st("unavailable", unit) : st(unit === "kW" ? w / 1000 : w, unit, { friendly_name: `Friendly ${i}` })]));
const round = (v) => (v === null ? null : Math.round(v));
const entry = (d, i) => ({ entity: DEV(i), kind: d.kind, ...("show" in d ? { show: d.show } : {}) });
const configOfCase = (c) => ({ type: "custom:energy-compass-flow-card", devices: c.in.devices.map(entry) });

// ---- c2, c3, c4 (D7): the S084_* cases of the shared file, through fake states ---------------------------------------------------------------

const S084 = [
  "S084_R1_ev_separate_beside_dom",
  "S084_R2_ev_separate_pv_shared",
  "S084_R3_ev_separate_with_charging",
  "S084_R4_sauna_home_ev_separate",
  "S084_R1_ev_home_is_the_F11_view",
  "S084_show_absent_is_separate",
  "S084_show_unknown_is_separate",
  "S084_show_null_is_separate",
  "S084_included_with_show_separate_is_ignored",
  "S084_separate_without_data",
  "S084_separate_under_20_w_no_ribbon",
  "S084_separate_exactly_20_w_is_drawn",
  "S084_home_null_separate_keeps_its_power",
  "S084_home_null_with_home_load_rest_no_data",
  "S084_two_separate_share_pv_in_list_order",
  "S084_separate_node_index_is_the_list_index",
  "S084_six_separate_with_charging_and_home",
  "S084_battery_discharge_feeds_separate_before_export",
  "S084_separate_not_in_home_sum_but_in_grid_sum",
];

test("S085_c2_the_vendored_cases_file_is_flow_shared_v3_or_later_and_carries_the_S084_cases", () => {
  const file = CASES();
  assert.ok(file.shared_version >= 3, "flow-shared v3 or later vendored (make flow-export); the exact version is test-flow-shared-v4");
  const names = file.cases.map((c) => c.name).filter((n) => n.startsWith("S084_"));
  for (const want of S084) assert.ok(names.includes(want), `${want} is vendored`);
});

for (const unit of ["W", "kW"]) {
  for (const name of S084) {
    test(`S085_c2_D7_${name}_from_fake_hass_states_in_${unit}_equals_the_case`, async () => {
      const { flowWithDevices } = await adapter();
      const c = byName(name);
      const watts = c.in.devices.map((d) => d.p_w);
      const out = flowWithDevices(measurementOf(c.in), configOfCase(c), statesOf(watts, unit));
      assert.equal(out.devices.length, c.out.devices.length, `${name}: one output entry per counted device`);
      c.out.devices.forEach((want, i) => {
        assert.equal(round(out.devices[i].w), want.w, `${name} devices[${i}].w`);
        assert.equal(out.devices[i].drawn, want.drawn, `${name} devices[${i}].drawn`);
        assert.equal(out.devices[i].place, want.place, `${name} devices[${i}].place reaches the view`);
        assert.equal(out.devices[i].kind, c.in.devices[i].kind, `${name} devices[${i}].kind`);
      });
      if (c.out.rest === null) assert.equal(out.rest, null, `${name}: no Pozostałe`);
      else {
        assert.equal(round(out.rest.w), c.out.rest.w, `${name} rest.w`);
        assert.equal(out.rest.drawn, c.out.rest.drawn, `${name} rest.drawn`);
      }
      assert.deepEqual(out.partial, c.out.partial, `${name}: partial passed through`);
      for (const [node, want] of Object.entries(c.out.nodes)) assert.equal(round(out.nodes[node]), want, `${name} nodes.${node}`);
      assert.deepEqual(
        out.ribbons.map((r) => `${r.from}>${r.to}:${Math.round(r.w)}`),
        c.out.ribbons.map((r) => `${r.from}>${r.to}:${r.w}`),
        `${name}: ribbons in rule order`,
      );
    });
  }
}

// ---- §3.4 the adapter's part ---------------------------------------------------------------------------------------------------------------

test("S085_c2_devicesOf_passes_show_home_for_an_excluded_entry_and_nothing_else", async () => {
  const { devicesOf } = await adapter();
  const config = {
    devices: [
      { entity: DEV(0), kind: "excluded", show: "home" },
      { entity: DEV(1), kind: "excluded", show: "separate" },
      { entity: DEV(2), kind: "excluded" },
      { entity: DEV(3), kind: "excluded", show: "obok" },
      { entity: DEV(4), kind: "excluded", show: null },
      { entity: DEV(5), kind: "excluded", show: ["home"] },
    ],
  };
  const d = devicesOf(config, statesOf([1, 2, 3, 4, 5, 6]));
  assert.equal(d[0].show, "home");
  for (const i of [1, 2, 3, 4, 5]) assert.equal("show" in d[i], false, `entry ${i}: no show member (absent means separate)`);
  assert.ok(d.every((x) => x.kind === "excluded"));
});

test("S085_c3_devicesOf_ignores_show_on_an_included_entry_and_on_an_entry_without_kind", async () => {
  const { devicesOf } = await adapter();
  const d = devicesOf({ devices: [{ entity: DEV(0), kind: "included", show: "home" }, { entity: DEV(1), show: "home" }, { entity: DEV(2) }] }, statesOf([1, 2, 3]));
  for (const i of [0, 1, 2]) assert.equal("show" in d[i], false, `entry ${i}`);
  assert.equal("kind" in d[1], false, "no kind in config, no kind member");
});

test("S085_c3_an_old_config_with_an_excluded_device_and_no_show_is_separate_not_in_home", async () => {
  const { flowWithDevices } = await adapter();
  const cfg = { type: "custom:energy-compass-flow-card", devices: [{ entity: DEV(0), name: "Pompa ciepła" }, { entity: DEV(1), name: "Ładowarka EV", kind: "excluded" }] };
  const out = flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 2000, load_w: 3000, soc_pct: 50 }, cfg, statesOf([1200, 7000]));
  assert.equal(Math.round(out.nodes.home), 3000, "Dom 3,0 kW: the EV is not in Dom any more");
  assert.equal(Math.round(out.nodes.grid_import), 8000, "Sieć still carries it");
  assert.equal(Math.round(out.nodes["dev:1"]), 7000);
  assert.deepEqual(out.devices.map((x) => x.place), ["home", "separate"]);
  assert.equal(Math.round(out.rest.w), 1800);
});

test("S085_c3_a_config_with_only_included_devices_or_no_kind_counts_as_before", async () => {
  const { flowWithDevices } = await adapter();
  const m = { pv_w: 3000, grid_w: 0, battery_w: 0, load_w: 3000, soc_pct: 50 };
  const cfg = { type: "custom:energy-compass-flow-card", devices: [{ entity: DEV(0) }, { entity: DEV(1), kind: "included", show: "separate" }, { entity: DEV(2), show: "home" }] };
  const out = flowWithDevices(m, cfg, statesOf([1800, 700, 100]));
  assert.deepEqual(out.devices.map((x) => [x.w, x.drawn]), [[1800, true], [700, true], [100, true]]);
  assert.deepEqual(out.devices.map((x) => x.place), ["home", "home", "home"]);
  assert.deepEqual([out.rest.w, out.rest.drawn], [400, true]);
  assert.equal(Math.round(out.nodes.home), 3000);
  assert.deepEqual(out.partial, { home: false, grid: false });
});

test("S085_c2_the_adapter_does_not_mutate_the_config_with_show", async () => {
  const { flowWithDevices } = await adapter();
  const cfg = { type: "custom:energy-compass-flow-card", devices: [{ entity: DEV(0), kind: "excluded", show: "home" }, { entity: DEV(1), kind: "excluded", show: "obok" }] };
  const before = structuredClone(cfg);
  flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 0, load_w: 3000, soc_pct: 50 }, cfg, statesOf([100, 7000]));
  assert.deepEqual(cfg, before);
});

// ---- D6: setConfig / validateConfig never throws because of show -------------------------------------------------------------------------------

for (const bad of ["separate", "home", "obok", "", 1, 0, true, null, [], ["home"], {}]) {
  test(`S085_D6_validateConfig_does_not_throw_for_show_${JSON.stringify(bad)}_on_an_excluded_or_an_included_entry`, async () => {
    const { validateConfig } = await adapter();
    assert.doesNotThrow(() => validateConfig({ devices: [{ entity: "sensor.a", kind: "excluded", show: bad }, { entity: "sensor.b", kind: "included", show: bad }, { entity: "sensor.c", show: bad }] }));
  });
}

test("S085_D6_the_other_device_errors_are_unchanged_next_to_show", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
  assert.throws(() => validateConfig({ devices: [{ entity: "sensor.a", kind: "exluded", show: "home" }] }), { message: TEXT["card.err_device_kind"] }, "a wrong kind still throws");
  assert.throws(() => validateConfig({ devices: [{ kind: "excluded", show: "home" }] }), { message: TEXT["card.err_device_entity"] });
  assert.throws(() => validateConfig({ devices: new Array(7).fill({ entity: "sensor.a", kind: "excluded", show: "home" }) }), { message: TEXT["card.err_devices_limit"] });
});

// ---- D8 (c3): S-068 numbers do not move ------------------------------------------------------------------------------------------------------

test("S085_c3_D8_deviceCardSize_is_S068s_function_unchanged", async () => {
  const { deviceCardSize } = await adapter();
  assert.deepEqual([0, 1, 2, 3, 6].map((n) => deviceCardSize(n, false)), [0, 3, 4, 5, 9]);
  assert.deepEqual([0, 1, 2, 3, 6].map((n) => deviceCardSize(n, true)), [0, 2, 2, 3, 4]);
});
