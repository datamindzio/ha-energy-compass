// S-067 (ADR-0051 §2, §3; FM-F9-21): the vendored copy `frontend/flow/` — SHA256SUMS, header, shared cases, anim constants.
// Run: `cd custom_components/energy_compass/frontend && node --test test-*.mjs`. No dependencies (this repo has no package.json).
//
// What `frontend/flow/` must hold (made by `make flow-export HA=<checkout>` in ems, nothing edited by hand):
//   flow-rule.js, flow-anim.js, flow-view.js, flow-rule.cases.json, SHA256SUMS  (more files are allowed if SHA256SUMS lists them)
// The anim criteria run against the vendored bytes unchanged (ADR-0051 §3): the pure part (constants, `tween`) only — the DOM part
// of flow-view.js is tested in ems on the same bytes, which this checksum test makes true.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const FLOW = join(HERE, "flow");
const MODULES = ["flow-rule.js", "flow-anim.js", "flow-view.js"];
const sha = (path) => createHash("sha256").update(readFileSync(path)).digest("hex");
const load = (name) => import(pathToFileURL(join(FLOW, name)).href);
const cases = () => JSON.parse(readFileSync(join(FLOW, "flow-rule.cases.json"), "utf8"));

function sums() {
  const found = new Map();
  for (const line of readFileSync(join(FLOW, "SHA256SUMS"), "utf8").split("\n")) {
    if (!line.trim()) continue;
    const m = line.match(/^([0-9a-f]{64})\s+\*?(.+)$/);
    assert.ok(m, `SHA256SUMS line "${line}" must be "<sha256>  <path>"`);
    found.set(m[2].trim().split("/").pop(), m[1]);
  }
  return found;
}

test("S067_FM_F9_21_the_vendored_files_and_SHA256SUMS_exist", () => {
  for (const f of [...MODULES, "flow-rule.cases.json", "SHA256SUMS"]) {
    assert.ok(existsSync(join(FLOW, f)), `custom_components/energy_compass/frontend/flow/${f}`);
  }
});

test("S067_FM_F9_21_SHA256SUMS_lists_the_modules_and_the_cases_and_every_hash_matches_the_bytes", () => {
  const m = sums();
  for (const f of [...MODULES, "flow-rule.cases.json"]) assert.ok(m.has(f), `${f} is listed in SHA256SUMS`);
  for (const [name, hash] of m) {
    assert.ok(existsSync(join(FLOW, name)), `${name} listed in SHA256SUMS exists`);
    assert.equal(sha(join(FLOW, name)), hash, `${name}: a hand-edited or stale copy`);
  }
  // nothing unlisted hides in the directory
  for (const f of readdirSync(FLOW)) assert.ok(f === "SHA256SUMS" || m.has(f), `${f} is not covered by SHA256SUMS`);
});

for (const f of MODULES) {
  test(`S067_FM_F9_21_${f}_header_is_the_flow_shared_line_with_the_shared_version_of_the_cases`, () => {
    const v = cases().shared_version;
    assert.ok(Number.isInteger(v) && v >= 1);
    const first = readFileSync(join(FLOW, f), "utf8").split("\n")[0];
    assert.equal(first, `// flow-shared v${v} — source of truth: ems cloud/panel/src/flow/${f}; do not edit a copy`);
  });
}

// ---- c2: the rule, E1–E4 and every other shared case (the same file the panel iterates) ----------------------------------------------

test("S067_c2_the_cases_file_has_E1_to_E4", () => {
  const c = cases();
  assert.equal(c.dead_zone_w, 20);
  assert.equal(c.max_devices, 6);
  assert.equal(c.cases.filter((x) => /^E[1-4]_/.test(x.name)).length, 4);
});

const close = (a, b, tol, what) => {
  if (b === null) return assert.equal(a, null, what);
  assert.ok(a !== null && Math.abs(a - b) <= tol, `${what}: ${a} vs ${b}`);
};

test("S067_c2_flowRule_satisfies_every_case_of_the_vendored_cases_file", async () => {
  const { flowRule } = await load("flow-rule.js");
  const file = cases();
  for (const c of file.cases) {
    const input = JSON.parse(JSON.stringify(c.in));
    const out = flowRule(input);
    assert.deepEqual(Object.keys(out.nodes).sort(), Object.keys(c.out.nodes).sort(), c.name);
    for (const [name, v] of Object.entries(c.out.nodes)) close(out.nodes[name], v, file.tolerance, `${c.name} node ${name}`);
    assert.deepEqual(
      out.ribbons.map((r) => `${r.from}>${r.to}`),
      c.out.ribbons.map((r) => `${r.from}>${r.to}`),
      `${c.name} ribbons`,
    );
    c.out.ribbons.forEach((r, i) => close(out.ribbons[i].w, r.w, file.tolerance, `${c.name} ribbon ${r.from}>${r.to}`));
    assert.equal(out.no_flow, c.out.no_flow, `${c.name} no_flow`);
    assert.deepEqual(input, c.in, `${c.name}: flowRule must not change its input`);
  }
});

// ---- c5: smooth transition — the pure part of flow-anim.js (same assertions as ems flow_anim.test.ts) -------------------------------

test("S067_c5_flow_anim_constants_are_the_designers_values", async () => {
  const a = await load("flow-anim.js");
  assert.equal(a.DEAD_ZONE_W, 20);
  assert.equal(a.CLIP_W, 3000);
  assert.equal(a.GAP_MIN_PX, 24);
  assert.equal(a.SPEED_MAX, 90);
  assert.equal(a.TWEEN_MS, 1000);
  assert.equal(a.FRAME_CAP_MS, 50);
  assert.ok(a.TWEEN_MS >= 500 && a.TWEEN_MS <= 2000, "PRD window 0.5–2 s");
});

for (const [prev, next] of [[800, 1600], [1600, 800], [0, 1500], [3000, 20], [12.5, 12.5]]) {
  test(`S067_c5_tween_${prev}_to_${next}_is_monotonic_with_steps_of_at_most_25_percent_at_60_fps`, async () => {
    const { tween, TWEEN_MS } = await load("flow-anim.js");
    const start = 5000;
    const diff = Math.abs(next - prev);
    let last = tween(prev, next, start, start, TWEEN_MS);
    assert.ok(Math.abs(last - prev) < 1e-6, "starts at prev");
    for (let t = start + 1000 / 60; t <= start + TWEEN_MS + 100; t += 1000 / 60) {
      const v = tween(prev, next, start, t, TWEEN_MS);
      assert.ok(v >= Math.min(prev, next) - 1e-9 && v <= Math.max(prev, next) + 1e-9, `inside the range at +${Math.round(t - start)} ms`);
      assert.ok((v - last) * Math.sign(next - prev) >= -1e-9, `monotonic at +${Math.round(t - start)} ms`);
      assert.ok(Math.abs(v - last) <= 0.25 * diff + 1e-9, `step <= 25 % of the difference at +${Math.round(t - start)} ms`);
      last = v;
    }
    assert.ok(Math.abs(last - next) < 1e-6, "ends at next");
  });
}

test("S067_c5_tween_before_start_is_prev_and_after_end_is_next", async () => {
  const { tween } = await load("flow-anim.js");
  assert.ok(Math.abs(tween(800, 1600, 1000, 900, 1000) - 800) < 1e-6);
  assert.ok(Math.abs(tween(800, 1600, 1000, 2000, 1000) - 1600) < 1e-6);
  assert.ok(Math.abs(tween(800, 1600, 1000, 60000, 1000) - 1600) < 1e-6);
});

test("S067_c5_the_modules_import_only_siblings_and_flow_rule_and_flow_anim_are_pure", () => {
  for (const f of MODULES) {
    const src = readFileSync(join(FLOW, f), "utf8");
    assert.doesNotMatch(src, /^\s*import\s[^;]*from\s+["'](?!\.\/)/m, `${f} imports only siblings`);
  }
  for (const f of ["flow-rule.js", "flow-anim.js"]) {
    const src = readFileSync(join(FLOW, f), "utf8");
    assert.doesNotMatch(src, /Date\.now\s*\(|performance\.now\s*\(|new Date\s*\(\s*\)/, `${f} reads no global clock`);
    assert.doesNotMatch(src, /\bdocument\b|\bwindow\b/, `${f} touches no DOM`);
  }
});
