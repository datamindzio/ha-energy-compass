// S-076 acceptance tests are red until T-902 builds `devices[].kind`. The `cards` CI job runs every
// `test-*.mjs` here, so a red file would block the PR: every test that fails today is marked `todo`
// (node:test reports it, does not fail the run). The tests in GUARDS pass today (backward-compat and
// non-throw guards) and stay live.
//
// T-902: when the behaviour is built, delete this file and switch the import in
// test-devices-kind.mjs, test-devices-kind-editor-dom.mjs and test-devices-kind-card.mjs back to
// `import { test } from "node:test";` — every test must then pass with no `todo`.
import { test as nodeTest } from "node:test";

const GUARDS = new Set([
  "S076_D6_an_entry_without_entity_and_with_a_bad_kind_throws_the_entity_error_first",
  "S076_D6_kind_included_excluded_or_absent_does_not_throw",
  "S076_D6_the_other_device_errors_are_unchanged_next_to_kind",
  "S076_c2_D3_the_same_P1_states_with_the_EV_included_give_Dom_3_not_10",
  "S076_c2_the_adapter_does_not_mutate_the_config",
  "S076_c3_D4_S068_device_above_home_rest_zero_not_drawn_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_devices_rest_500_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_no_devices_no_rest_node_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_null_home_rest_no_data_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_small_device_value_shown_ribbon_hidden_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_unavailable_device_not_in_sum_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_the_vendored_cases_file_still_carries_the_seven_S068_cases",
  "S076_c4_D5_an_included_device_without_a_number_is_brak_danych_without_niepelne_and_without_a_note",
]);

export const RED_UNTIL_T902 = "red until T-902 builds devices[].kind (S-076)";

export function test(name, fn) {
  if (GUARDS.has(name)) return nodeTest(name, fn);
  return nodeTest(name, { todo: RED_UNTIL_T902 }, fn);
}
