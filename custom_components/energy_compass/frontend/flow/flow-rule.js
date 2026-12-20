// flow-shared v1 — source of truth: ems cloud/panel/src/flow/flow-rule.js; do not edit a copy
// The live power-flow rule of PRD §3.8 (F9), ADR-0051: pure, no clock, no DOM. Normative cases: api/core/flow-rule.cases.json.

const DEAD_ZONE_W = 20;
const MAX_DEVICES = 6;

/**
 * @typedef {{pv_w: number|null, grid_w: number|null, battery_w: number|null, load_w: number|null, devices?: {p_w: number|null}[]}} FlowInput
 * @typedef {{from: string, to: string, w: number}} Ribbon
 * @typedef {{w: number|null, drawn: boolean}} DeviceFlow
 * @typedef {{nodes: Record<string, number|null>, ribbons: Ribbon[], no_flow: boolean, devices: DeviceFlow[], rest: DeviceFlow|null}} FlowOut
 */

/** @param {number|null|undefined} v @param {number} sign */
const part = (v, sign) => (v === null || v === undefined || Number.isNaN(v) ? null : Math.max(0, sign * v));

/**
 * @param {FlowInput} input signed powers [W]; null = no data
 * @returns {FlowOut}
 */
export function flowRule(input) {
  /** @type {Record<string, number|null>} */
  const nodes = {
    pv: part(input.pv_w, 1),
    battery_discharge: part(input.battery_w, 1),
    grid_import: part(input.grid_w, 1),
    home: part(input.load_w, 1),
    battery_charge: part(input.battery_w, -1),
    grid_export: part(input.grid_w, -1),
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
  const list = (input.devices ?? []).slice(0, MAX_DEVICES);
  if (list.length > 0) {
    const home = nodes.home;
    let sum = 0;
    for (const d of list) {
      const w = part(d.p_w, 1);
      if (w !== null) sum += w;
      devices.push({ w, drawn: w !== null && home !== null && w >= DEAD_ZONE_W });
    }
    if (home === null) rest = { w: null, drawn: false };
    else {
      const w = Math.max(0, home - sum);
      rest = { w, drawn: w >= DEAD_ZONE_W };
    }
  }
  return { nodes, ribbons, no_flow: ribbons.length === 0, devices, rest };
}
