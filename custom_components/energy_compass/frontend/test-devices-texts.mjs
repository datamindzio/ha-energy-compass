// S-068 D14 (docs/design/S-068.md §6, §8 D14): the designer's words for the device layer and its editor — exact — and the two view labels
// the card hands to the shared view.
//
// Seams (QA): `frontend/energy-compass-flow-texts.js` exports `TEXT` (flat, keyed `card.<key>`, as S-067 test-card.mjs) and, for the view
// slots, `LABELS` — either flat (`{"dev_title": …, "n.rest": …}`) or nested (`{dev_title, n: {rest}}`); both read the same here.
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const texts = () => import(pathToFileURL(join(HERE, "energy-compass-flow-texts.js")).href);

const WORDS = {
  "card.dev_title": "Urządzenia w domu",
  "card.n_rest": "Pozostałe",
  "card.ed_devices": "Urządzenia w domu",
  "card.ed_dev_count": "{n} z 6",
  "card.ed_dev_help": "Dodaj czujniki mocy urządzeń, np. pompy ciepła, bojlera czy ładowarki EV. Karta pokaże, ile każde z nich bierze z domu, a resztę jako „Pozostałe”.",
  "card.ed_dev_n": "Urządzenie {i}",
  "card.ed_dev_entity": "Czujnik mocy",
  "card.ed_dev_name": "Nazwa",
  "card.ed_dev_name_help": "Puste = nazwa encji",
  "card.ed_dev_icon": "Ikona (opcjonalnie)",
  "card.ed_dev_add": "Dodaj urządzenie",
  "card.ed_dev_limit": "Limit: 6 urządzeń. Usuń jedno, żeby dodać inne.",
  "card.ed_dev_none": "Brak czujników mocy w Home Assistant (klasa power albo jednostka W lub kW).",
  "card.ed_dev_up": "Przesuń wyżej: {name}",
  "card.ed_dev_down": "Przesuń niżej: {name}",
  "card.ed_dev_remove": "Usuń: {name}",
  "card.err_devices": "Nieprawidłowa wartość devices — oczekiwana lista urządzeń.",
  "card.err_devices_limit": "Za dużo urządzeń w devices — karta pokazuje najwyżej 6.",
  "card.err_device_entity": "Każde urządzenie w devices potrzebuje pola entity (encja czujnika mocy).",
};

for (const [key, words] of Object.entries(WORDS)) {
  test(`S068_D14_text_${key}_is_the_designers_words`, async () => {
    const { TEXT } = await texts();
    assert.equal(TEXT[key], words);
  });
}

const slot = (labels, key) => labels[key] ?? key.split(".").reduce((o, k) => (o == null ? o : o[k]), labels);

test("S068_D14_the_cards_labels_hold_dev_title_and_n_rest_for_the_shared_view_slots", async () => {
  const { LABELS, TEXT } = await texts();
  assert.ok(LABELS && typeof LABELS === "object", "texts.js exports LABELS (the view's label slots)");
  assert.equal(slot(LABELS, "dev_title"), "Urządzenia w domu");
  assert.equal(slot(LABELS, "n.rest"), "Pozostałe");
  assert.equal(slot(LABELS, "dev_title"), TEXT["card.dev_title"]);
  assert.equal(slot(LABELS, "n.rest"), TEXT["card.n_rest"]);
});
