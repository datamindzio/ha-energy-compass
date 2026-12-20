// S-068 c1, c4 (docs/design/S-068.md §3.7, §7, §8 D10 D11 D12; ADR-0052 §4): the visual editor's device section — its rules, as a PURE model.
// The editor element (HA's ha-entity-picker, ha-textfield, ha-icon-picker, ha-alert) renders from this module and fires one
// `config-changed` with the config these functions return; the DOM itself is checked in a real HA (designer check T-700, owner path T-710).
//
// Seam (QA, S-068): `frontend/energy-compass-flow-devices.js` exporting (all pure; a config in, a NEW config out, the input never mutated):
//   MAX_DEVICES = 6
//   eligibleEntities(states, config, {flowEntityIds = [], own = null}) -> string[]
//       the entity ids the pickers offer (§3.7 filter): `attributes.device_class === "power"` OR `attributes.unit_of_measurement` in {W, kW};
//       any domain; minus entities already in config.devices (except `own`, the entity of the row being edited); minus `flowEntityIds`
//       (the six flow_* sensors of Energy Compass the card resolved). `states` = hass.states.
//   editorView(config) -> {count, counter, canAdd, showAddPicker, limitText}
//       counter = "{n} z 6" (card.ed_dev_count); at 6: canAdd = showAddPicker = false and limitText = card.ed_dev_limit, else limitText = null.
//   addDevice(config, entity)        -> config   appends {entity}; at 6 devices returns the config unchanged
//   setName(config, i, name)         -> config   name "" (cleared) removes the `name` key
//   setIcon(config, i, icon)         -> config   icon "" / null (cleared) removes the `icon` key
//   moveDevice(config, i, delta)     -> config   delta -1 (↑) or +1 (↓); out of range -> unchanged
//   removeDevice(config, i)          -> config   the last one removed removes the `devices` key itself
//   rowControls(config, i)           -> {upDisabled, downDisabled}   ↑ on the first row, ↓ on the last
//   rowLabels(config, i, states)     -> {title, up, down, remove}    texts of §6 with the row's shown name (config name, else friendly_name, else entity id)
//   focusAfterRemove(config, i)      -> {target: "row", index} | {target: "add"}   `config` = BEFORE the removal: the next row's entity picker
//                                       (its index AFTER the removal), or the add picker when row i was the last
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const model = () => import(pathToFileURL(join(HERE, "energy-compass-flow-devices.js")).href);
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);

const cfg = (...entities) => ({ type: "custom:energy-compass-flow-card", title: "Dom", devices: entities.map((e) => (typeof e === "string" ? { entity: e } : e)) });
const six = () => cfg("sensor.a", "sensor.b", "sensor.c", "sensor.d", "sensor.e", "sensor.f");
const frozen = (c) => structuredClone(c);

// ---- D11 (c1): the picker filter -------------------------------------------------------------------------------------------------------

const HASS_STATES = {
  "sensor.heat_pump_power": { state: "1800", attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: "Pompa" } },
  "sensor.no_class_kw": { state: "0.7", attributes: { unit_of_measurement: "kW" } },
  "sensor.meter_energy": { state: "12", attributes: { device_class: "energy", unit_of_measurement: "kWh" } },
  "sensor.energy_no_class": { state: "12", attributes: { unit_of_measurement: "kWh" } },
  "sensor.temperature": { state: "21", attributes: { device_class: "temperature", unit_of_measurement: "°C" } },
  "sensor.already_listed": { state: "300", attributes: { device_class: "power", unit_of_measurement: "W" } },
  "sensor.ec_flow_load_power": { state: "3000", attributes: { device_class: "power", unit_of_measurement: "W" } },
  "light.kitchen": { state: "on", attributes: {} },
};

test("S068_c1_D11_only_the_power_sensors_not_yet_listed_and_not_flow_sensors_are_offered", async () => {
  const { eligibleEntities } = await model();
  const got = eligibleEntities(HASS_STATES, cfg("sensor.already_listed"), { flowEntityIds: ["sensor.ec_flow_load_power"] });
  assert.deepEqual([...got].sort(), ["sensor.heat_pump_power", "sensor.no_class_kw"]);
});

test("S068_c1_D11_device_class_power_without_a_unit_is_offered_and_a_unit_W_without_a_class_is_offered", async () => {
  const { eligibleEntities } = await model();
  const states = {
    "sensor.class_only": { state: "5", attributes: { device_class: "power" } },
    "sensor.unit_w_only": { state: "5", attributes: { unit_of_measurement: "W" } },
    "sensor.unit_mwh": { state: "5", attributes: { unit_of_measurement: "Wh" } },
    "sensor.unit_amp": { state: "5", attributes: { unit_of_measurement: "A" } },
  };
  assert.deepEqual([...eligibleEntities(states, cfg(), {})].sort(), ["sensor.class_only", "sensor.unit_w_only"]);
});

test("S068_c1_D11_a_non_sensor_domain_with_a_power_unit_is_offered_any_domain", async () => {
  const { eligibleEntities } = await model();
  const states = { "number.charger_limit": { state: "7000", attributes: { unit_of_measurement: "W" } } };
  assert.deepEqual(eligibleEntities(states, cfg(), {}), ["number.charger_limit"]);
});

test("S068_c1_D11_a_row_keeps_its_own_entity_selectable_in_its_own_picker", async () => {
  const { eligibleEntities } = await model();
  const c = cfg("sensor.already_listed", "sensor.heat_pump_power");
  const own = eligibleEntities(HASS_STATES, c, { flowEntityIds: ["sensor.ec_flow_load_power"], own: "sensor.already_listed" });
  assert.ok(own.includes("sensor.already_listed"), "own entity stays");
  assert.ok(!own.includes("sensor.heat_pump_power"), "another row's entity does not");
  const add = eligibleEntities(HASS_STATES, c, { flowEntityIds: ["sensor.ec_flow_load_power"] });
  assert.ok(!add.includes("sensor.already_listed") && !add.includes("sensor.heat_pump_power"), "the add picker offers neither");
});

test("S068_c1_D11_no_eligible_entity_gives_an_empty_list_not_an_error", async () => {
  const { eligibleEntities } = await model();
  assert.deepEqual(eligibleEntities({}, cfg(), {}), []);
  assert.deepEqual(eligibleEntities({ "light.x": { state: "on", attributes: {} } }, { type: "x" }, {}), []);
});

// ---- D10 (c4): the limit ---------------------------------------------------------------------------------------------------------------------

test("S068_c4_D10_six_devices_no_add_picker_the_limit_text_and_counter_6_z_6", async () => {
  const { editorView, MAX_DEVICES } = await model();
  const { TEXT } = await texts();
  assert.equal(MAX_DEVICES, 6);
  const v = editorView(six());
  assert.equal(v.count, 6);
  assert.equal(v.counter, "6 z 6");
  assert.equal(v.canAdd, false);
  assert.equal(v.showAddPicker, false);
  assert.equal(v.limitText, TEXT["card.ed_dev_limit"]);
  assert.equal(v.limitText, "Limit: 6 urządzeń. Usuń jedno, żeby dodać inne.");
});

test("S068_c4_D10_five_devices_the_add_picker_is_there_no_limit_text_counter_5_z_6", async () => {
  const { editorView } = await model();
  const v = editorView(cfg("sensor.a", "sensor.b", "sensor.c", "sensor.d", "sensor.e"));
  assert.deepEqual([v.count, v.counter, v.canAdd, v.showAddPicker, v.limitText], [5, "5 z 6", true, true, null]);
});

test("S068_c4_D10_zero_and_absent_devices_show_the_add_picker_and_counter_0_z_6", async () => {
  const { editorView } = await model();
  for (const c of [{ type: "x" }, { devices: [] }]) {
    const v = editorView(c);
    assert.deepEqual([v.count, v.counter, v.canAdd, v.showAddPicker, v.limitText], [0, "0 z 6", true, true, null]);
  }
});

test("S068_c4_D10_picking_an_entity_with_five_devices_gives_six_and_the_picker_is_gone", async () => {
  const { addDevice, editorView } = await model();
  const five = cfg("sensor.a", "sensor.b", "sensor.c", "sensor.d", "sensor.e");
  const next = addDevice(five, "sensor.f");
  assert.equal(next.devices.length, 6);
  assert.deepEqual(next.devices[5], { entity: "sensor.f" });
  assert.equal(editorView(next).showAddPicker, false);
});

test("S068_c4_the_editor_refuses_a_seventh_device_the_config_is_unchanged", async () => {
  const { addDevice } = await model();
  const before = frozen(six());
  const next = addDevice(six(), "sensor.g");
  assert.deepEqual(next, before, "no seventh device");
  assert.equal(next.devices.length, 6);
});

test("S068_c4_removing_one_of_six_brings_the_add_picker_back", async () => {
  const { removeDevice, editorView } = await model();
  const v = editorView(removeDevice(six(), 2));
  assert.deepEqual([v.count, v.counter, v.showAddPicker, v.limitText], [5, "5 z 6", true, null]);
});

// ---- D12 (c1): every edit writes the config at once (no restart, no YAML) ------------------------------------------------------------------

test("S068_c1_D12_add_appends_entity_only_and_keeps_the_other_config_keys", async () => {
  const { addDevice } = await model();
  const c = cfg("sensor.a");
  const before = frozen(c);
  const next = addDevice(c, "sensor.b");
  assert.deepEqual(next.devices, [{ entity: "sensor.a" }, { entity: "sensor.b" }]);
  assert.equal(next.title, "Dom");
  assert.equal(next.type, c.type);
  assert.deepEqual(c, before, "the input config is not mutated (HA diffs the old and the new)");
  assert.notEqual(next, c, "a new object, so config-changed carries a change");
});

test("S068_c1_D12_add_to_a_config_without_devices_creates_the_key", async () => {
  const { addDevice } = await model();
  assert.deepEqual(addDevice({ type: "x" }, "sensor.a").devices, [{ entity: "sensor.a" }]);
});

test("S068_c1_D12_typing_a_name_sets_it_clearing_it_removes_the_key", async () => {
  const { setName } = await model();
  const c = cfg("sensor.a", "sensor.b");
  const named = setName(c, 1, "Bojler");
  assert.deepEqual(named.devices, [{ entity: "sensor.a" }, { entity: "sensor.b", name: "Bojler" }]);
  const cleared = setName(named, 1, "");
  assert.deepEqual(cleared.devices[1], { entity: "sensor.b" });
  assert.ok(!("name" in cleared.devices[1]), "the key is gone, not an empty string");
  assert.deepEqual(named.devices[1], { entity: "sensor.b", name: "Bojler" }, "no mutation");
});

test("S068_c1_D12_picking_an_icon_sets_it_clearing_it_removes_the_key", async () => {
  const { setIcon } = await model();
  const withIcon = setIcon(cfg("sensor.a"), 0, "mdi:heat-pump");
  assert.deepEqual(withIcon.devices[0], { entity: "sensor.a", icon: "mdi:heat-pump" });
  for (const empty of ["", null]) {
    const gone = setIcon(withIcon, 0, empty);
    assert.ok(!("icon" in gone.devices[0]), `icon ${JSON.stringify(empty)} removes the key`);
    assert.equal(gone.devices[0].entity, "sensor.a");
  }
});

test("S068_c1_D12_name_and_icon_edits_leave_the_other_field_of_the_row_alone", async () => {
  const { setName, setIcon } = await model();
  const c = cfg({ entity: "sensor.a", name: "Pompa", icon: "mdi:heat-pump" });
  assert.deepEqual(setName(c, 0, "Pompa 2").devices[0], { entity: "sensor.a", name: "Pompa 2", icon: "mdi:heat-pump" });
  assert.deepEqual(setIcon(c, 0, "mdi:flash").devices[0], { entity: "sensor.a", name: "Pompa", icon: "mdi:flash" });
});

test("S068_c1_D12_down_on_row_1_swaps_the_order_up_on_row_2_swaps_it_back", async () => {
  const { moveDevice } = await model();
  const c = cfg("sensor.a", "sensor.b", "sensor.c");
  const down = moveDevice(c, 0, 1);
  assert.deepEqual(down.devices.map((d) => d.entity), ["sensor.b", "sensor.a", "sensor.c"]);
  const up = moveDevice(down, 1, -1);
  assert.deepEqual(up.devices.map((d) => d.entity), ["sensor.a", "sensor.b", "sensor.c"]);
  assert.deepEqual(c.devices.map((d) => d.entity), ["sensor.a", "sensor.b", "sensor.c"], "no mutation");
});

test("S068_c1_D12_a_move_carries_the_name_and_icon_with_the_row", async () => {
  const { moveDevice } = await model();
  const c = cfg({ entity: "sensor.a", name: "A", icon: "mdi:a" }, "sensor.b");
  assert.deepEqual(moveDevice(c, 0, 1).devices, [{ entity: "sensor.b" }, { entity: "sensor.a", name: "A", icon: "mdi:a" }]);
});

test("S068_c1_D12_a_move_past_either_end_changes_nothing", async () => {
  const { moveDevice } = await model();
  const c = cfg("sensor.a", "sensor.b");
  assert.deepEqual(moveDevice(c, 0, -1), c);
  assert.deepEqual(moveDevice(c, 1, 1), c);
});

test("S068_c1_D12_remove_drops_that_row_only", async () => {
  const { removeDevice } = await model();
  const next = removeDevice(cfg("sensor.a", "sensor.b", "sensor.c"), 1);
  assert.deepEqual(next.devices.map((d) => d.entity), ["sensor.a", "sensor.c"]);
});

test("S068_c5_D12_removing_the_only_row_removes_the_devices_key_and_the_card_is_as_S067", async () => {
  const { removeDevice } = await model();
  const next = removeDevice(cfg("sensor.a"), 0);
  assert.ok(!("devices" in next), "no `devices: []` left behind");
  assert.equal(next.title, "Dom");
  assert.equal(next.type, "custom:energy-compass-flow-card");
});

test("S068_c1_D12_the_up_of_row_1_and_the_down_of_the_last_row_are_disabled", async () => {
  const { rowControls } = await model();
  const c = cfg("sensor.a", "sensor.b", "sensor.c");
  assert.deepEqual(rowControls(c, 0), { upDisabled: true, downDisabled: false });
  assert.deepEqual(rowControls(c, 1), { upDisabled: false, downDisabled: false });
  assert.deepEqual(rowControls(c, 2), { upDisabled: false, downDisabled: true });
  assert.deepEqual(rowControls(cfg("sensor.a"), 0), { upDisabled: true, downDisabled: true });
});

test("S068_c1_D12_each_icon_button_aria_label_contains_the_rows_shown_name", async () => {
  const { rowLabels } = await model();
  const states = {
    "sensor.a": { state: "1", attributes: { friendly_name: "Friendly A" } },
    "sensor.b": { state: "1", attributes: {} },
  };
  const c = cfg({ entity: "sensor.a" }, { entity: "sensor.b" }, { entity: "sensor.a", name: "Pompa" });
  const a = rowLabels(c, 0, states);
  assert.equal(a.up, "Przesuń wyżej: Friendly A");
  assert.equal(a.down, "Przesuń niżej: Friendly A");
  assert.equal(a.remove, "Usuń: Friendly A");
  assert.equal(a.title, "Urządzenie 1");
  const b = rowLabels(c, 1, states);
  assert.equal(b.remove, "Usuń: sensor.b", "no friendly name -> entity id");
  assert.equal(b.title, "Urządzenie 2");
  const named = rowLabels(c, 2, states);
  assert.equal(named.up, "Przesuń wyżej: Pompa", "the config name wins");
  assert.equal(named.title, "Urządzenie 3");
});

test("S068_c1_D12_focus_after_remove_is_the_next_rows_entity_picker_or_the_add_picker_after_the_last", async () => {
  const { focusAfterRemove } = await model();
  const c = cfg("sensor.a", "sensor.b", "sensor.c");
  assert.deepEqual(focusAfterRemove(c, 0), { target: "row", index: 0 });
  assert.deepEqual(focusAfterRemove(c, 1), { target: "row", index: 1 });
  assert.deepEqual(focusAfterRemove(c, 2), { target: "add" });
  assert.deepEqual(focusAfterRemove(cfg("sensor.a"), 0), { target: "add" });
});

test("S068_c1_D12_a_whole_session_add_name_icon_reorder_remove_ends_without_devices_and_never_mutates", async () => {
  const { addDevice, setName, setIcon, moveDevice, removeDevice } = await model();
  let c = { type: "custom:energy-compass-flow-card" };
  const seen = [c];
  for (const step of [
    (x) => addDevice(x, "sensor.pompa"),
    (x) => addDevice(x, "sensor.bojler"),
    (x) => setName(x, 0, "Pompa ciepła"),
    (x) => setIcon(x, 1, "mdi:water-boiler"),
    (x) => moveDevice(x, 1, -1),
    (x) => removeDevice(x, 0),
    (x) => removeDevice(x, 0),
  ]) {
    const snapshot = frozen(c);
    const next = step(c);
    assert.deepEqual(c, snapshot, "the previous config was not mutated");
    assert.notDeepEqual(next, c, "every editor action is a change that fires config-changed");
    c = next;
    seen.push(c);
  }
  assert.deepEqual(c, { type: "custom:energy-compass-flow-card" });
});
