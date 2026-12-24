// S-076 D8 (docs/design/S-076.md §8, ems repo; ADR-0051 §2): the vendored `flow/` files are the byte-for-byte flow-shared v4 of ems (S-144)
// (`make flow-export`). The hashes below are the ems `cloud/panel/src/flow/SHA256SUMS` of v4; a later shared version changes them here
// in the same commit as the new `flow/` files.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "./s144-red.mjs";
import { fileURLToPath } from "node:url";

const FLOW = join(dirname(fileURLToPath(import.meta.url)), "flow");
const V4_SUMS = {
  "flow-rule.js": "e3d88387a6030888919eb418256ded6142fcb0d717a83999b705044a4577a223",
  "flow-anim.js": "1aed2f3d697b248a58bed11f767fea42a9eae90f0519f7b831bb376289784d36",
  "flow-view.js": "cad335eeee440602c4978fe693abb929285556a00d2acd9fb85411f1bf4c18be",
  "flow-view.css": "c8a8becde892b27d941f4ab748dd4eb327018b71fa2a30ac8ef3fff268934f09",
  "flow-rule.cases.json": "2f74a8fb43c48974800b31002b31f41057e38d53c5eb68ea11f621a226e77028",
};

test("S076_D8_the_vendored_flow_files_are_the_ems_flow_shared_v4_bytes", () => {
  for (const [name, expected] of Object.entries(V4_SUMS)) {
    assert.equal(createHash("sha256").update(readFileSync(join(FLOW, name))).digest("hex"), expected, `${name} differs from ems flow-shared v4 (run make flow-export)`);
  }
});

test("S076_D8_SHA256SUMS_lists_exactly_the_v4_hashes", () => {
  const listed = Object.fromEntries(readFileSync(join(FLOW, "SHA256SUMS"), "utf8").trim().split("\n").map((l) => l.split(/\s+/).reverse()));
  assert.deepEqual(listed, V4_SUMS);
});

test("S076_D8_the_cases_file_and_the_module_headers_say_shared_version_4", () => {
  assert.equal(JSON.parse(readFileSync(join(FLOW, "flow-rule.cases.json"), "utf8")).shared_version, 4);
  for (const f of ["flow-rule.js", "flow-anim.js", "flow-view.js"]) assert.match(readFileSync(join(FLOW, f), "utf8").split("\n")[0], /^\/\/ flow-shared v4 /, f);
});
