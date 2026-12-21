// S-076 D8 (docs/design/S-076.md §8, ems repo; ADR-0051 §2): the vendored `flow/` files are the byte-for-byte flow-shared v2 of ems
// (`make flow-export`). The hashes below are the ems `cloud/panel/src/flow/SHA256SUMS` of v2; a later shared version changes them here
// in the same commit as the new `flow/` files.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const FLOW = join(dirname(fileURLToPath(import.meta.url)), "flow");
const V2_SUMS = {
  "flow-rule.js": "26fa23be6732ef816962b0bc44bf6a4f344fb5edd94bbc16582d3e3c5b1cb4f7",
  "flow-anim.js": "655aec1cf1d776d53d753f117154def914588dc48c4edd60e7a0eecebd24f32f",
  "flow-view.js": "1ca360ead91e74c54816329d0cb436d023074b8b9130d93a8671c02220ae3c6b",
  "flow-view.css": "81d515e88413d4823546c7cfe050dff0d1b5da2d22579461df5c11965f350962",
  "flow-rule.cases.json": "9680462ad681acdfe4773e46a8ddaf758fa4051bac67ceedd72b8c6da4b22759",
};

test("S076_D8_the_vendored_flow_files_are_the_ems_flow_shared_v2_bytes", () => {
  for (const [name, expected] of Object.entries(V2_SUMS)) {
    assert.equal(createHash("sha256").update(readFileSync(join(FLOW, name))).digest("hex"), expected, `${name} differs from ems flow-shared v2 (run make flow-export)`);
  }
});

test("S076_D8_SHA256SUMS_lists_exactly_the_v2_hashes", () => {
  const listed = Object.fromEntries(readFileSync(join(FLOW, "SHA256SUMS"), "utf8").trim().split("\n").map((l) => l.split(/\s+/).reverse()));
  assert.deepEqual(listed, V2_SUMS);
});

test("S076_D8_the_cases_file_and_the_module_headers_say_shared_version_2", () => {
  assert.equal(JSON.parse(readFileSync(join(FLOW, "flow-rule.cases.json"), "utf8")).shared_version, 2);
  for (const f of ["flow-rule.js", "flow-anim.js", "flow-view.js"]) assert.match(readFileSync(join(FLOW, f), "utf8").split("\n")[0], /^\/\/ flow-shared v2 /, f);
});
