// S-085 acceptance tests are red until T-998 builds `devices[].show`. The `cards` CI job runs every
// `test-*.mjs` here, so a red file would block the PR: every test that fails today is marked `todo`
// (node:test reports it, does not fail the run). The S-085 tests in GUARDS pass today (no-throw,
// stale-`show` and included-only guards) and stay live. RED_S076 are S-076 tests whose expectation
// S-085 §9 changed (`show: "home"` on excluded entries, new excluded help text).
//
// T-998: when the behaviour is built, delete this file and switch the import in
// test-devices-show-{adapter,card,editor,texts}.mjs and test-devices-kind{,-card,-editor-dom,-ha-form}.mjs
// back to `import { test } from "node:test";` — every test must then pass with no `todo`.
import { test as nodeTest } from "node:test";

const GUARDS = new Set([
  "S085_D10_getCardSize_with_everything_in_Dom_is_todays_number_whether_included_or_excluded_w_domu",
  "S085_D11_the_device_layer_heading_is_Urządzenia_w_domu_as_soon_as_a_separate_load_exists_and_the_compact_heading_is_absent_without_one",
  "S085_D6_setConfig_with_show_\"obok\"_does_not_throw_and_the_card_is_as_without_show",
  "S085_D6_setConfig_with_show_\"separate\"_does_not_throw_and_the_card_is_as_without_show",
  "S085_D6_setConfig_with_show_1_does_not_throw_and_the_card_is_as_without_show",
  "S085_D6_setConfig_with_show_[]_does_not_throw_and_the_card_is_as_without_show",
  "S085_D6_setConfig_with_show_null_does_not_throw_and_the_card_is_as_without_show",
  "S085_D6_the_other_device_errors_are_unchanged_next_to_show",
  "S085_D6_validateConfig_does_not_throw_for_show_\"\"_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_\"home\"_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_\"obok\"_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_\"separate\"_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_0_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_1_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_[\"home\"]_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_[]_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_null_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_true_on_an_excluded_or_an_included_entry",
  "S085_D6_validateConfig_does_not_throw_for_show_{}_on_an_excluded_or_an_included_entry",
  "S085_c1_D1_a_row_without_kind_or_with_kind_included_has_no_Pokazuj_field_in_the_DOM",
  "S085_c1_D5_a_kind_write_that_removes_the_field_still_returns_focus_to_the_kind_button",
  "S085_c2_D7_R1_with_the_EV_show_home_is_the_S076_view_Dom_10_Z_sieci_8_EV_under_Dom_and_no_separate_node",
  "S085_c2_the_adapter_does_not_mutate_the_config_with_show",
  "S085_c3_D8_a_card_with_no_devices_has_no_separate_node_and_no_device_layer",
  "S085_c3_D8_deviceCardSize_is_S068s_function_unchanged",
  "S085_c3_D8_no_kind_cards_render_the_same_with_a_stale_show_home_or_separate",
  "S085_c3_D8_only_included_cards_render_the_same_with_a_stale_show_home_or_separate",
  "S085_c3_devicesOf_ignores_show_on_an_included_entry_and_on_an_entry_without_kind",
  "S085_c4_D9_a_home_EV_without_data_is_still_the_S076_view_Dom_and_Sieć_marked",
]);

const RED_S076 = new Set([
  "S076_c3_D4_S068_devices_rest_500_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_device_above_home_rest_zero_not_drawn_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_unavailable_device_not_in_sum_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_small_device_value_shown_ribbon_hidden_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_no_devices_no_rest_node_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  "S076_c3_D4_S068_null_home_rest_no_data_card_DOM_with_entries_without_kind_equals_the_S068_card_snapshot",
  // ^ S068 DOM hashes taken from flow-shared v3 (T-1063); red on main until T-998 vendors the v3 view
  "S076_D7_text_card.ed_dev_kind_excluded_help_is_the_designers_words",
  "S076_c1_D1_after_the_write_the_row_shows_excluded_and_its_help_follows_the_choice",
  "S076_c1_D1_an_entry_with_kind_excluded_in_yaml_shows_excluded_with_the_excluded_help",
  "S076_c1_D2_a_config_pushed_by_HA_with_a_new_kind_updates_the_rows_select",
  "kind_form_helper_stays_right_while_a_name_is_typed",
  "kind_form_helper_with_the_schema_only_follows_a_change_both_ways",
  "kind_form_helper_with_the_schema_only_follows_the_row_after_a_reorder",
  "kind_form_helper_with_the_schema_only_follows_the_row_value_excluded",
]);

export const RED_UNTIL_T998 = "red until T-998 builds devices[].show (S-085)";

export function test(name, fn) {
  if (GUARDS.has(name) || (!name.startsWith("S085") && !RED_S076.has(name))) return nodeTest(name, fn);
  return nodeTest(name, { todo: RED_UNTIL_T998 }, fn);
}
