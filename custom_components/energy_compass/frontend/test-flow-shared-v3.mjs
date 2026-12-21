// S-076 D8 (docs/design/S-076.md §8, ems repo; ADR-0051 §2): the vendored `flow/` files are the byte-for-byte flow-shared v3 of ems
// (`make flow-export`). The hashes below are the ems `cloud/panel/src/flow/SHA256SUMS` of v3; a later shared version changes them here
// in the same commit as the new `flow/` files.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const FLOW = join(dirname(fileURLToPath(import.meta.url)), "flow");
const V3_SUMS = {
  "flow-rule.js": "b94bba6bdbaaeb007564be7497857c92d71aa4efa3d7ba19deef4204dc45d84e",
  "flow-anim.js": "132c15ba50b887fe7492c5717ec3730664d8d6f4fee6fd793e946faccecb8289",
  "flow-view.js": "ba9a26ac3827255b8b54bc7045da91deb0950bb3d209616eeff161007474d736",
  "flow-view.css": "25fd4550e345ace69278063cc8470e5025954d622f3979971676651ac1675b3f",
  "flow-rule.cases.json": "55eb16586cc11463a85bd6f02c7703781c56383a0375b444559306e75eb808f8",
};

test("S076_D8_the_vendored_flow_files_are_the_ems_flow_shared_v3_bytes", () => {
  for (const [name, expected] of Object.entries(V3_SUMS)) {
    assert.equal(createHash("sha256").update(readFileSync(join(FLOW, name))).digest("hex"), expected, `${name} differs from ems flow-shared v3 (run make flow-export)`);
  }
});

test("S076_D8_SHA256SUMS_lists_exactly_the_v3_hashes", () => {
  const listed = Object.fromEntries(readFileSync(join(FLOW, "SHA256SUMS"), "utf8").trim().split("\n").map((l) => l.split(/\s+/).reverse()));
  assert.deepEqual(listed, V3_SUMS);
});

test("S076_D8_the_cases_file_and_the_module_headers_say_shared_version_3", () => {
  assert.equal(JSON.parse(readFileSync(join(FLOW, "flow-rule.cases.json"), "utf8")).shared_version, 3);
  for (const f of ["flow-rule.js", "flow-anim.js", "flow-view.js"]) assert.match(readFileSync(join(FLOW, f), "utf8").split("\n")[0], /^\/\/ flow-shared v3 /, f);
});
