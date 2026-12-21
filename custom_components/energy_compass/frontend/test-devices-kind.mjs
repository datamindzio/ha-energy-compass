// S-076 c2, c3, c4 (docs/design/S-076.md §3.2, §3.3, §6, §8 D3 D4 D5 D6 D7 in the ems repo; ADR-0060 §6; ADR-0051): the card's device KIND —
// the adapter passes `kind` into the vendored rule, the rule's `partial` comes back, the config key is validated, the §6 words exist.
// Same seams as test-devices-adapter.mjs (S-068); only what is new is asserted here:
//   devicesOf(config, states)          -> [{p_w, name, icon, kind?}]   `kind` = the config entry's kind ("included" | "excluded") when present,
//                                          otherwise NO `kind` member (§3.2: the S-068 DOM and tests stay unchanged, c3).
//   flowWithDevices(measurement, config, states) -> the vendored rule's output (flow-shared v2: devices[i] {w, drawn}, rest, partial {home, grid}),
//                                          each devices[i] extended with name, icon and the same `kind` (absent when the config has none);
//                                          `partial` passed through.
//   validateConfig(config)             -> config   throws `card.err_device_kind` for an entry with `kind` present and not "included" | "excluded";
//                                          the `entity` check of the same entry comes first (`card.err_device_entity`).
//   texts.js: TEXT (flat `card.<key>`) and LABELS (the view slots, flat or nested; `partial.*` are functions of the names or strings with a
//          placeholder).
// The vendored `flow/` is made by `make flow-export` in ems (flow-shared v2): flow-rule.cases.json byte-identical to ems api/core/flow-rule.cases.json
// (S068_* and S075_* cases), so the S075 cases below run against whatever the vendored file carries.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "./s085-red.mjs";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const adapter = () => import(pathToFileURL(join(HERE, "energy-compass-flow-adapter.js")).href);
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
const CASES = () => JSON.parse(readFileSync(join(HERE, "flow", "flow-rule.cases.json"), "utf8"));
const byName = (name) => {
  const c = CASES().cases.find((x) => x.name === name);
  assert.ok(c, `${name} in flow/flow-rule.cases.json (make flow-export, flow-shared v2)`);
  return c;
};

const st = (state, unit, extra = {}) => ({ state: String(state), attributes: { ...(unit === undefined ? {} : { unit_of_measurement: unit }), ...extra } });
const DEV = (i) => `sensor.device_${i}_power`;
const measurementOf = (inp) => ({ pv_w: inp.pv_w, grid_w: inp.grid_w, battery_w: inp.battery_w, load_w: inp.load_w, soc_pct: 50 });
const configOf = (kinds, extra = []) => ({
  type: "custom:energy-compass-flow-card",
  devices: kinds.map((k, i) => ({ entity: DEV(i), ...(k === undefined ? {} : { kind: k }), ...(k === "excluded" ? { show: "home" } : {}), ...(extra[i] ?? {}) })),
});
const statesOf = (watts, unit = "W") =>
  Object.fromEntries(
    watts.map((w, i) => [DEV(i), w === null ? st("unavailable", unit) : st(unit === "kW" ? w / 1000 : w, unit, { friendly_name: `Friendly ${i}` })]),
  );
const round = (v) => (v === null ? null : Math.round(v));

// ---- c2 (D3): the S075_* cases of the shared file, through fake states ---------------------------------------------------------------------

const S075 = [
  "S075_P1_discharge_and_net_grid",
  "S075_P2_export_absorbed_by_excluded_load",
  "S075_excluded_smaller_than_export_net_stays_export",
  "S075_included_above_home_rest_zero",
  "S075_included_without_data_not_in_sum_not_partial",
  "S075_excluded_without_data_is_partial",
  "S075_excluded_without_data_grid_has_no_value",
  "S075_excluded_without_data_home_null_partial_grid_only",
  "S075_excluded_valid_with_home_null_grid_still_net",
  "S075_excluded_grid_null_home_still_adds",
  "S075_small_excluded_load_value_kept_ribbon_hidden",
  "S075_exactly_20_w_excluded_is_drawn_19_is_not",
  "S075_six_loads_mixed_kinds",
  "S075_explicit_included_kind_equals_no_kind",
  "S075_no_devices_partial_false",
  "S075_seventh_load_ignored_even_if_excluded",
];

test("S076_c2_the_vendored_cases_file_carries_the_S075_cases_of_flow_shared_v2", () => {
  assert.ok(existsSync(join(HERE, "flow", "flow-rule.cases.json")));
  const names = CASES().cases.map((c) => c.name).filter((n) => n.startsWith("S075_"));
  assert.deepEqual(names.sort(), [...S075].sort());
});

test("S076_c3_the_vendored_cases_file_still_carries_the_seven_S068_cases", () => {
  const names = CASES().cases.map((c) => c.name).filter((n) => n.startsWith("S068_"));
  assert.equal(names.length, 7);
  assert.ok(names.includes("S068_devices_rest_500") && names.includes("S068_seventh_device_ignored"));
});

for (const unit of ["W", "kW"]) {
  for (const name of S075) {
    test(`S076_c2_D3_${name}_from_fake_hass_states_in_${unit}_equals_the_case`, async () => {
      const { flowWithDevices } = await adapter();
      const c = byName(name);
      const kinds = c.in.devices.map((d) => d.kind);
      const watts = c.in.devices.map((d) => d.p_w);
      const out = flowWithDevices(measurementOf(c.in), configOf(kinds, c.in.devices.map((d) => ("show" in d ? { show: d.show } : {}))), statesOf(watts, unit));
      assert.equal(out.devices.length, c.out.devices.length, `${name}: one output entry per counted device`);
      c.out.devices.forEach((want, i) => {
        assert.equal(round(out.devices[i].w), want.w, `${name} devices[${i}].w`);
        assert.equal(out.devices[i].drawn, want.drawn, `${name} devices[${i}].drawn`);
        assert.equal(out.devices[i].kind, kinds[i], `${name} devices[${i}].kind carried to the output for the view`);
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
        `${name}: ribbons`,
      );
    });
  }
}

test("S076_c2_P1_heat_pump_without_kind_and_EV_excluded_gives_Dom_10_Sieć_8_Pozostałe_1_8", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 2000, load_w: 3000, soc_pct: 50 }, configOf([undefined, "excluded"], [{ name: "Pompa ciepła" }, { name: "Ładowarka EV" }]), statesOf([1200, 7000]));
  assert.equal(Math.round(out.nodes.home), 10000, "Dom 10,0 kW");
  assert.equal(Math.round(out.nodes.grid_import), 8000, "Z sieci 8,0 kW");
  assert.equal(Math.round(out.nodes.battery_discharge), 2000, "Z baterii 2,0 kW");
  assert.deepEqual(out.devices.map((d) => [d.name, d.w]), [["Pompa ciepła", 1200], ["Ładowarka EV", 7000]]);
  assert.equal(out.rest.w, 1800);
  assert.deepEqual(out.partial, { home: false, grid: false });
  assert.equal("kind" in out.devices[0], false, "the entry without kind has no kind member in the output (S-068 DOM unchanged)");
  assert.equal(out.devices[1].kind, "excluded");
});

test("S076_c2_P2_EV_excluded_absorbs_the_export_Dom_9_Sieć_4_no_export", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 5000, grid_w: -3000, battery_w: 0, load_w: 2000, soc_pct: 50 }, configOf(["excluded"]), statesOf([7000]));
  assert.equal(Math.round(out.nodes.home), 9000, "Dom 9,0 kW");
  assert.equal(Math.round(out.nodes.grid_import), 4000, "Z sieci 4,0 kW");
  assert.equal(Math.round(out.nodes.grid_export), 0, "Do sieci 0 W");
  assert.deepEqual(out.ribbons.map((r) => `${r.from}>${r.to}:${Math.round(r.w)}`), ["pv>home:5000", "grid_import>home:4000"]);
  assert.equal(out.rest.w, 2000);
});

test("S076_c2_a_kind_change_in_config_changes_the_numbers_on_the_same_states", async () => {
  const { flowWithDevices } = await adapter();
  const m = { pv_w: 0, grid_w: 1000, battery_w: 0, load_w: 3000, soc_pct: 50 };
  const states = statesOf([7000]);
  assert.equal(Math.round(flowWithDevices(m, configOf([undefined]), states).nodes.home), 3000);
  assert.equal(Math.round(flowWithDevices(m, configOf(["included"]), states).nodes.home), 3000);
  assert.equal(Math.round(flowWithDevices(m, configOf(["excluded"]), states).nodes.home), 10000);
});

test("S076_c2_only_excluded_and_the_inverter_idle_Dom_7_Sieć_7_rest_0_not_drawn", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 0, battery_w: 0, load_w: 0, soc_pct: 50 }, configOf(["excluded"]), statesOf([7000]));
  assert.equal(Math.round(out.nodes.home), 7000);
  assert.equal(Math.round(out.nodes.grid_import), 7000);
  assert.deepEqual([out.rest.w, out.rest.drawn], [0, false]);
});

test("S076_c2_devicesOf_carries_kind_only_when_the_config_has_one", async () => {
  const { devicesOf } = await adapter();
  const d = devicesOf(configOf([undefined, "included", "excluded"]), statesOf([10, 20, 30]));
  assert.equal("kind" in d[0], false, "no kind in config -> no kind member");
  assert.equal(d[1].kind, "included");
  assert.equal(d[2].kind, "excluded");
  assert.deepEqual(d.map((x) => x.p_w), [10, 20, 30]);
});

test("S076_c2_the_adapter_does_not_mutate_the_config", async () => {
  const { flowWithDevices } = await adapter();
  const cfg = configOf([undefined, "excluded"]);
  const before = structuredClone(cfg);
  flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 0, load_w: 3000, soc_pct: 50 }, cfg, statesOf([100, 7000]));
  assert.deepEqual(cfg, before);
});

// ---- c3 (D4): configs without kind behave as S-068 ----------------------------------------------------------------------------------------

for (const name of [
  "S068_devices_rest_500",
  "S068_device_above_home_rest_zero_not_drawn",
  "S068_unavailable_device_not_in_sum",
  "S068_small_device_value_shown_ribbon_hidden",
  "S068_no_devices_no_rest_node",
  "S068_null_home_rest_no_data",
  "S068_seventh_device_ignored",
]) {
  test(`S076_c3_D4_${name}_with_entries_without_kind_is_unchanged_and_never_partial`, async () => {
    const { flowWithDevices } = await adapter();
    const c = byName(name);
    const watts = c.in.devices.map((d) => d.p_w);
    const out = flowWithDevices(measurementOf(c.in), configOf(watts.map(() => undefined)), statesOf(watts));
    c.out.devices.forEach((want, i) => {
      assert.equal(round(out.devices[i].w), want.w, `devices[${i}].w`);
      assert.equal(out.devices[i].drawn, want.drawn, `devices[${i}].drawn`);
      assert.equal("kind" in out.devices[i], false, `devices[${i}]: no kind member without a kind in config`);
    });
    if (c.out.rest === null) assert.equal(out.rest, null);
    else assert.deepEqual([round(out.rest.w), out.rest.drawn], [c.out.rest.w, c.out.rest.drawn]);
    assert.deepEqual(out.ribbons.map((r) => `${r.from}>${r.to}:${Math.round(r.w)}`), c.out.ribbons.map((r) => `${r.from}>${r.to}:${r.w}`));
    assert.deepEqual(out.partial, { home: false, grid: false }, "an old config is never partial");
    for (const [node, want] of Object.entries(c.out.nodes ?? {})) assert.equal(round(out.nodes[node]), want, `nodes.${node}`);
  });
}

test("S076_c3_D4_an_old_config_with_names_and_icons_only_counts_every_device_included", async () => {
  const { flowWithDevices } = await adapter();
  const cfg = { type: "custom:energy-compass-flow-card", devices: [{ entity: DEV(0) }, { entity: DEV(1), name: "Bojler", icon: "mdi:water-boiler" }] };
  const out = flowWithDevices({ pv_w: 3000, grid_w: 0, battery_w: 0, load_w: 3000, soc_pct: 50 }, cfg, statesOf([1800, 700]));
  assert.deepEqual(out.devices.map((d) => [d.w, d.drawn]), [[1800, true], [700, true]]);
  assert.deepEqual([out.rest.w, out.rest.drawn], [500, true]);
  assert.equal(Math.round(out.nodes.home), 3000);
  assert.deepEqual(out.partial, { home: false, grid: false });
});

test("S076_c3_a_config_without_devices_is_unchanged_and_not_partial", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 600, battery_w: 0, load_w: 600, soc_pct: 50 }, { type: "custom:energy-compass-flow-card" }, {});
  assert.deepEqual(out.devices, []);
  assert.equal(out.rest, null);
  assert.deepEqual(out.partial, { home: false, grid: false });
});

// ---- c4 (D5): an excluded device without a number is partial -----------------------------------------------------------------------------

for (const [label, make] of [
  ["unavailable", () => st("unavailable", "W")],
  ["unknown", () => st("unknown", "W")],
  ["missing from hass.states", () => undefined],
]) {
  test(`S076_c4_D5_an_excluded_device_that_is_${label.replaceAll(" ", "_")}_is_not_in_Dom_or_Sieć_and_both_are_partial`, async () => {
    const { flowWithDevices } = await adapter();
    const states = { [DEV(0)]: st(1200, "W") };
    if (make()) states[DEV(1)] = make();
    const out = flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 2000, load_w: 3000, soc_pct: 50 }, configOf([undefined, "excluded"]), states);
    assert.equal(Math.round(out.nodes.home), 3000, "Dom 3,0 kW, not 10,0");
    assert.equal(Math.round(out.nodes.grid_import), 1000, "Z sieci 1,0 kW");
    assert.deepEqual(out.partial, { home: true, grid: true });
    assert.deepEqual([out.devices[1].w, out.devices[1].drawn], [null, false], "EV „brak danych”, no ribbon");
    assert.equal(out.devices[1].kind, "excluded");
    assert.deepEqual([out.devices[0].w, out.rest.w], [1200, 1800]);
  });
}

test("S076_c4_D5_the_load_sensor_down_too_marks_only_Sieć_partial_and_Dom_has_no_data", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 1000, battery_w: 2000, load_w: null, soc_pct: 50 }, configOf([undefined, "excluded"]), statesOf([1200, null]));
  assert.deepEqual(out.partial, { home: false, grid: true });
  assert.equal(out.nodes.home, null);
});

test("S076_c4_D5_the_number_coming_back_clears_partial", async () => {
  const { flowWithDevices } = await adapter();
  const m = { pv_w: 0, grid_w: 1000, battery_w: 2000, load_w: 3000, soc_pct: 50 };
  const cfg = configOf([undefined, "excluded"]);
  assert.deepEqual(flowWithDevices(m, cfg, statesOf([1200, null])).partial, { home: true, grid: true });
  const up = flowWithDevices(m, cfg, statesOf([1200, 7000]));
  assert.deepEqual(up.partial, { home: false, grid: false });
  assert.equal(Math.round(up.nodes.home), 10000);
});

test("S076_c4_D5_an_included_device_without_a_number_is_not_partial", async () => {
  const { flowWithDevices } = await adapter();
  const out = flowWithDevices({ pv_w: 0, grid_w: 3000, battery_w: 0, load_w: 3000, soc_pct: 50 }, configOf([undefined, undefined]), statesOf([null, 500]));
  assert.deepEqual(out.partial, { home: false, grid: false });
  assert.equal(Math.round(out.nodes.home), 3000);
  assert.equal(out.rest.w, 2500);
});

// ---- D6 (c4): setConfig / validateConfig ---------------------------------------------------------------------------------------------------

test("S076_D6_kind_with_any_other_value_throws_card_err_device_kind", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  assert.equal(TEXT["card.err_device_kind"], "Nieprawidłowy kind urządzenia w devices — dozwolone: included albo excluded.");
  for (const bad of ["exluded", "Excluded", "", 1, 0, true, null, [], ["excluded"], {}]) {
    assert.throws(
      () => validateConfig({ devices: [{ entity: "sensor.a" }, { entity: "sensor.b", kind: bad }] }),
      { message: TEXT["card.err_device_kind"] },
      JSON.stringify(bad),
    );
  }
});

test("S076_D6_kind_included_excluded_or_absent_does_not_throw", async () => {
  const { validateConfig } = await adapter();
  for (const k of ["included", "excluded", undefined]) assert.doesNotThrow(() => validateConfig(configOf([k, k])), String(k));
  assert.doesNotThrow(() => validateConfig(configOf(["included", "excluded", undefined, "excluded", "included", undefined])));
});

test("S076_D6_an_entry_without_entity_and_with_a_bad_kind_throws_the_entity_error_first", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  for (const entry of [{ kind: "exluded" }, { entity: "", kind: 5 }, { entity: null, kind: null }]) {
    assert.throws(() => validateConfig({ devices: [entry] }), { message: TEXT["card.err_device_entity"] }, JSON.stringify(entry));
  }
});

test("S076_D6_the_other_device_errors_are_unchanged_next_to_kind", async () => {
  const { validateConfig } = await adapter();
  const { TEXT } = await texts();
  assert.throws(() => validateConfig({ devices: "x" }), { message: TEXT["card.err_devices"] });
  assert.throws(() => validateConfig(configOf(new Array(7).fill("excluded"))), { message: TEXT["card.err_devices_limit"] });
  assert.doesNotThrow(() => validateConfig({ devices: [{ entity: "sensor.a", name: 5, icon: {}, colour: "red" }] }));
});

test("S076_D6_the_card_setConfig_throws_card_err_device_kind_before_touching_the_element", async () => {
  const defs = new Map();
  globalThis.HTMLElement = class HTMLElement {
    attachShadow() {
      return { appendChild() {}, append() {}, querySelector: () => null, querySelectorAll: () => [], innerHTML: "" };
    }
  };
  globalThis.customElements = { get: (n) => defs.get(n), define: (n, c) => defs.set(n, c), whenDefined: async (n) => defs.get(n) };
  globalThis.window = globalThis;
  await import(`${pathToFileURL(join(HERE, "energy-compass-flow-card.js")).href}?s076setconfig`);
  const { TEXT } = await texts();
  const Card = defs.get("energy-compass-flow-card");
  assert.ok(Card, "the card element is defined");
  const bare = Object.create(Card.prototype);
  for (const bad of ["exluded", 1, null]) {
    assert.throws(() => bare.setConfig({ type: "custom:energy-compass-flow-card", devices: [{ entity: "sensor.a", kind: bad }] }), { message: TEXT["card.err_device_kind"] }, String(bad));
  }
  assert.throws(() => bare.setConfig({ type: "custom:energy-compass-flow-card", devices: [{ kind: "exluded" }] }), { message: TEXT["card.err_device_entity"] });
});

// ---- D7: the §6 words and the view slots -----------------------------------------------------------------------------------------------

const WORDS = {
  "card.ed_dev_kind": "Gdzie jest podłączone",
  "card.ed_dev_kind_included": "W zużyciu falownika",
  "card.ed_dev_kind_excluded": "Poza falownikiem",
  "card.ed_dev_kind_included_help": "Za licznikiem (CT) falownika — falownik już je liczy w „Dom”. Np. pompa ciepła.",
  "card.ed_dev_kind_excluded_help": "Przed licznikiem (CT) falownika — falownik go nie widzi; karta doliczy je do Sieci. Np. ładowarka EV.",
  "card.kind.included": "w zużyciu falownika",
  "card.kind.excluded": "poza falownikiem",
  "card.partial_mark": "niepełne",
  "card.partial.both": "Dom i Sieć nie obejmują: {names} — brak danych.",
  "card.partial.home": "Dom nie obejmuje: {names} — brak danych.",
  "card.partial.grid": "Sieć nie obejmuje: {names} — brak danych.",
  "card.err_device_kind": "Nieprawidłowy kind urządzenia w devices — dozwolone: included albo excluded.",
};

for (const [key, words] of Object.entries(WORDS)) {
  test(`S076_D7_text_${key}_is_the_designers_words`, async () => {
    const { TEXT } = await texts();
    assert.equal(TEXT[key], words);
  });
}

const slot = (labels, key) => labels[key] ?? key.split(".").reduce((o, k) => (o == null ? o : o[k]), labels);
// partial.* slots are „functions of <nazwy>”: a function of the names, or a string carrying a placeholder.
const note = (v, names) => (typeof v === "function" ? v(names) : String(v).replace(/\{names\}|<nazwy>/, names));

test("S076_D7_the_cards_labels_carry_the_partial_and_kind_slots_of_the_shared_view", async () => {
  const { LABELS, TEXT } = await texts();
  assert.equal(slot(LABELS, "partial_mark"), TEXT["card.partial_mark"]);
  assert.equal(slot(LABELS, "partial_mark"), "niepełne");
  assert.equal(slot(LABELS, "kind.included"), "w zużyciu falownika");
  assert.equal(slot(LABELS, "kind.excluded"), "poza falownikiem");
  assert.equal(slot(LABELS, "dev_title"), "Urządzenia w domu", "S-068 slots kept");
  assert.equal(slot(LABELS, "n.rest"), "Pozostałe", "S-068 slots kept");
});

test("S076_D7_the_partial_note_slots_say_which_device_the_numbers_are_without", async () => {
  const { LABELS } = await texts();
  assert.equal(note(slot(LABELS, "partial.both"), "Ładowarka EV"), "Dom i Sieć nie obejmują: Ładowarka EV — brak danych.");
  assert.equal(note(slot(LABELS, "partial.home"), "Ładowarka EV"), "Dom nie obejmuje: Ładowarka EV — brak danych.");
  assert.equal(note(slot(LABELS, "partial.grid"), "Ładowarka EV, Bojler"), "Sieć nie obejmuje: Ładowarka EV, Bojler — brak danych.");
});
