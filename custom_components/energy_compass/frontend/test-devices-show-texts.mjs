// S-085 §5, §8 D11 (docs/design/S-085.md in the ems repo): the words of `devices[].show` — exact texts in `energy-compass-flow-texts.js` (`TEXT`, flat
// `card.<key>`) and the three new label slots of the shared view (`dev_title_home`, `sep_title`, `kind.separate`), always passed by the card.
// Other specs' words are not asserted here, except `card.ed_dev_kind_excluded_help`, which S-085 §5 / S-076 §6 changes.
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "./s085-red.mjs";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);
const slot = (labels, key) => labels[key] ?? key.split(".").reduce((o, k) => (o == null ? o : o[k]), labels);

const WORDS = {
  "card.ed_dev_show": "Pokazuj",
  "card.ed_dev_show_separate": "Osobno, obok Domu",
  "card.ed_dev_show_home": "W domu",
  "card.ed_dev_show_separate_help": "Własna pozycja obok Domu, nie wlicza się do zużycia domu. Np. ładowarka EV.",
  "card.ed_dev_show_home_help": "Wlicza się do zużycia domu. Np. sauna.",
  "card.dev_title_home": "Urządzenia w domu",
  "card.sep_title": "Urządzenia obok Domu",
  "card.kind.separate": "obok Domu",
  "card.ed_dev_kind_excluded_help": "Przed licznikiem (CT) falownika — falownik go nie widzi; karta doliczy je do Sieci. Np. ładowarka EV.",
};

for (const [key, words] of Object.entries(WORDS)) {
  test(`S085_D11_${key}_has_the_exact_text`, async () => {
    const { TEXT } = await texts();
    assert.equal(TEXT[key], words);
  });
}

test("S085_D11_the_cards_labels_carry_the_three_new_slots_of_the_shared_view", async () => {
  const { LABELS, TEXT } = await texts();
  assert.equal(slot(LABELS, "dev_title_home"), TEXT["card.dev_title_home"]);
  assert.equal(slot(LABELS, "dev_title_home"), "Urządzenia w domu");
  assert.equal(slot(LABELS, "sep_title"), TEXT["card.sep_title"]);
  assert.equal(slot(LABELS, "sep_title"), "Urządzenia obok Domu");
  assert.equal(slot(LABELS, "kind.separate"), TEXT["card.kind.separate"]);
  assert.equal(slot(LABELS, "kind.separate"), "obok Domu");
});

test("S085_D11_dev_title_home_has_the_same_words_as_the_S068_dev_title_and_the_old_slots_stay", async () => {
  const { LABELS, TEXT } = await texts();
  assert.equal(TEXT["card.dev_title_home"], TEXT["card.dev_title"]);
  assert.equal(slot(LABELS, "dev_title"), "Urządzenia w domu", "S-068 slot kept");
  assert.equal(slot(LABELS, "kind.excluded"), "poza falownikiem", "S-076 slot kept");
  assert.equal(slot(LABELS, "kind.included"), "w zużyciu falownika", "S-076 slot kept");
});

test("S085_D11_the_two_options_and_the_two_help_texts_exist_and_differ", async () => {
  const { TEXT } = await texts();
  assert.notEqual(TEXT["card.ed_dev_show_separate_help"], TEXT["card.ed_dev_show_home_help"]);
  for (const k of ["card.ed_dev_show_separate", "card.ed_dev_show_home"]) assert.ok(TEXT[k], `${k} exists`);
});
