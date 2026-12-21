// flow-shared v2 — source of truth: ems cloud/panel/src/flow/flow-rule.js; do not edit a copy
// The live power-flow rule of PRD §3.8 (F9), ADR-0051, with the loads of PRD §3.10 (F11, S-075, ADR-0060 §6): pure, no clock, no DOM.
// Normative cases: api/core/flow-rule.cases.json (rule text "flow-shared v2" there).

const DEAD_ZONE_W = 20;
const MAX_DEVICES = 6;

/**
 * @typedef {{p_w: number|null, kind?: "included"|"excluded"}} FlowDevice kind absent = included
 * @typedef {{pv_w: number|null, grid_w: number|null, battery_w: number|null, load_w: number|null, devices?: FlowDevice[]}} FlowInput
 * @typedef {{from: string, to: string, w: number}} Ribbon
 * @typedef {{w: number|null, drawn: boolean}} DeviceFlow
 * @typedef {{home: boolean, grid: boolean}} Partial an excluded load without data: Dom / Sieć are without that load
 * @typedef {{nodes: Record<string, number|null>, ribbons: Ribbon[], no_flow: boolean, devices: DeviceFlow[], rest: DeviceFlow|null, partial: Partial}} FlowOut
 */

/** @param {number|null|undefined} v @param {number} sign */
const part = (v, sign) => (v === null || v === undefined || Number.isNaN(v) ? null : Math.max(0, sign * v));

/**
 * @param {FlowInput} input signed powers [W]; null = no data
 * @returns {FlowOut}
 */
export function flowRule(input) {
  const list = (input.devices ?? []).slice(0, MAX_DEVICES);
  let excluded = 0; // Σ valid excluded [W]
  let included = 0; // Σ valid included [W]
  let excludedMissing = false;
  for (const d of list) {
    const w = part(d.p_w, 1);
    if (d.kind === "excluded") {
      if (w === null) excludedMissing = true;
      else excluded += w;
    } else if (w !== null) included += w;
  }
  const load = part(input.load_w, 1);
  const home = load === null ? null : load + excluded;
  const gridNet = input.grid_w === null || input.grid_w === undefined || Number.isNaN(input.grid_w) ? null : input.grid_w + excluded;
  /** @type {Record<string, number|null>} */
  const nodes = {
    pv: part(input.pv_w, 1),
    battery_discharge: part(input.battery_w, 1),
    grid_import: gridNet === null ? null : Math.max(0, gridNet),
    home,
    battery_charge: part(input.battery_w, -1),
    grid_export: gridNet === null ? null : Math.max(0, -gridNet),
  };
  /** @type {Record<string, number>} */
  const left = {};
  for (const k of Object.keys(nodes)) left[k] = nodes[k] ?? 0;
  const steps = [
    ["pv", "home"],
    ["battery_discharge", "home"],
    ["grid_import", "home"],
    ["pv", "battery_charge"],
    ["grid_import", "battery_charge"],
    ["pv", "grid_export"],
    ["battery_discharge", "grid_export"],
  ];
  /** @type {Ribbon[]} */
  const ribbons = [];
  for (const [from, to] of steps) {
    const w = Math.min(left[from], left[to]);
    left[from] -= w;
    left[to] -= w;
    if (w >= DEAD_ZONE_W) ribbons.push({ from, to, w });
  }
  /** @type {DeviceFlow[]} */
  const devices = [];
  /** @type {DeviceFlow|null} */
  let rest = null;
  if (list.length > 0) {
    for (const d of list) {
      const w = part(d.p_w, 1);
      devices.push({ w, drawn: w !== null && home !== null && w >= DEAD_ZONE_W });
    }
    if (load === null) rest = { w: null, drawn: false };
    else {
      const w = Math.max(0, load - included);
      rest = { w, drawn: w >= DEAD_ZONE_W };
    }
  }
  const partial = { home: excludedMissing && home !== null, grid: excludedMissing && gridNet !== null };
  return { nodes, ribbons, no_flow: ribbons.length === 0, devices, rest, partial };
}
