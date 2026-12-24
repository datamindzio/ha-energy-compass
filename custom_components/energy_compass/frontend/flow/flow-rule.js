// flow-shared v4 — source of truth: ems cloud/panel/src/flow/flow-rule.js; do not edit a copy
// The live power-flow rule of PRD §3.8 (F9), ADR-0051, with the loads of PRD §3.10 (F11, S-075, ADR-0060 §6) and the excluded loads
// beside Dom of PRD §3.12 (F13, S-084, ADR-0062 §5): pure, no clock, no DOM.
// Normative cases: api/core/flow-rule.cases.json (rule text "flow-shared v3" there).

const DEAD_ZONE_W = 20;
const MAX_DEVICES = 6;

/**
 * @typedef {{p_w: number|null, kind?: "included"|"excluded", show?: string|null}} FlowDevice kind absent = included; show only for excluded: "home" = in Dom, anything else = separate
 * @typedef {{pv_w: number|null, grid_w: number|null, battery_w: number|null, load_w: number|null, devices?: FlowDevice[]}} FlowInput
 * @typedef {{from: string, to: string, w: number}} Ribbon
 * @typedef {{w: number|null, drawn: boolean, place: "home"|"separate"}} DeviceFlow drawn = ribbon Dom → device (false for a separate one)
 * @typedef {{w: number|null, drawn: boolean}} RestFlow
 * @typedef {{home: boolean, grid: boolean}} Partial an excluded load without data: Dom (only a "home" one) / Sieć (any excluded) are without that load
 * @typedef {{nodes: Record<string, number|null>, ribbons: Ribbon[], no_flow: boolean, devices: DeviceFlow[], rest: RestFlow|null, partial: Partial}} FlowOut nodes `dev:<i>` exist for separate loads only
 */

/** @param {number|null|undefined} v @param {number} sign */
const part = (v, sign) => (v === null || v === undefined || Number.isNaN(v) ? null : Math.max(0, sign * v));

/**
 * @param {FlowInput} input signed powers [W]; null = no data
 * @returns {FlowOut}
 */
export function flowRule(input) {
  const list = (input.devices ?? []).slice(0, MAX_DEVICES);
  // place: only an excluded load with show === "home" (and every included one) is in Dom; absent/null/unknown show = separate
  const places = list.map((d) => (d.kind !== "excluded" || d.show === "home" ? "home" : "separate"));
  let excluded = 0; // Σ valid excluded, all [W]
  let excludedHome = 0; // Σ valid excluded that sit in Dom [W]
  let included = 0; // Σ valid included [W]
  let missingHome = false; // an excluded "home" load without data
  let missingAny = false; // any excluded load without data
  list.forEach((d, i) => {
    const w = part(d.p_w, 1);
    if (d.kind === "excluded") {
      if (w === null) {
        missingAny = true;
        if (places[i] === "home") missingHome = true;
      } else {
        excluded += w;
        if (places[i] === "home") excludedHome += w;
      }
    } else if (w !== null) included += w;
  });
  const load = part(input.load_w, 1);
  const home = load === null ? null : load + excludedHome;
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
  /** @type {string[]} */
  const separate = []; // node keys of the separate loads, list order
  list.forEach((d, i) => {
    if (places[i] === "separate") {
      nodes[`dev:${i}`] = part(d.p_w, 1);
      separate.push(`dev:${i}`);
    }
  });
  /** @type {Record<string, number>} */
  const left = {};
  for (const k of Object.keys(nodes)) left[k] = nodes[k] ?? 0;
  const steps = [
    ["pv", "home"],
    ["battery_discharge", "home"],
    ["grid_import", "home"],
    ["pv", "battery_charge"],
    ["grid_import", "battery_charge"],
  ];
  for (const k of separate) for (const src of ["pv", "battery_discharge", "grid_import"]) steps.push([src, k]);
  steps.push(["pv", "grid_export"], ["battery_discharge", "grid_export"]);
  /** @type {Ribbon[]} */
  const ribbons = [];
  for (const [from, to] of steps) {
    const w = Math.min(left[from], left[to]);
    left[from] -= w;
    left[to] -= w;
    if (w >= DEAD_ZONE_W) ribbons.push({ from, to, w });
  }
  /** @type {DeviceFlow[]} */
  const devices = list.map((d, i) => {
    const w = part(d.p_w, 1);
    const place = /** @type {"home"|"separate"} */ (places[i]);
    return { w, drawn: place === "home" && w !== null && home !== null && w >= DEAD_ZONE_W, place };
  });
  /** @type {RestFlow|null} */
  let rest = null;
  if (places.includes("home")) {
    if (load === null) rest = { w: null, drawn: false };
    else {
      const w = Math.max(0, load - included);
      rest = { w, drawn: w >= DEAD_ZONE_W };
    }
  }
  const partial = { home: missingHome && home !== null, grid: missingAny && gridNet !== null };
  return { nodes, ribbons, no_flow: ribbons.length === 0, devices, rest, partial };
}
