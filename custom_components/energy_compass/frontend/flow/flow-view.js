// flow-shared v3 — source of truth: ems cloud/panel/src/flow/flow-view.js; do not edit a copy
// SVG renderer of the live flow chart (docs/design/S-063.md §4, ADR-0051): ribbons, "+"/"−" particles, nodes, compact tiles, status line, mode
// row, flow list, and (S-068, only when `flow.devices` is non-empty) the device layer: Dom → devices / „Pozostałe”. All text comes in through `labels`; time comes from `meta` and the rAF timestamp; the shapes come from `flow-rule.js`.
import { FRAME_CAP_MS, TWEEN_MS, density, makePath, newStream, opacity, prefill, retarget, settled, speed, step, valueAt } from "./flow-anim.js";

/** @typedef {any} Any */
const NS = "http://www.w3.org/2000/svg";
const SVG_TAGS = new Set(["svg", "g", "path", "text", "rect"]);
const LEFT = ["pv", "battery_discharge", "grid_import"];
const SRC_COLOR = { pv: "pv", battery_discharge: "batt", grid_import: "grid", home: "home" };
const NODE_COLOR = { pv: "pv", battery_discharge: "batt", grid_import: "grid", home: "home", battery_charge: "batt", grid_export: "grid" };
const FAULTS = ["write_ineffective", "clock_skew"];
const NBSP = "\u00a0";

const T = (/** @type {string} */ c) => `--f-${c}`;

/** @param {number} v @param {number} lo @param {number} hi */
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
/** @param {string} tag @param {Record<string, Any>|null} [attrs] @param {Any[]} kids @returns {Any} */
function h(tag, attrs, ...kids) {
  const e = SVG_TAGS.has(tag) ? document.createElementNS(NS, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) if (v !== null && v !== undefined && v !== false) {
    if (k === "style") e.style.cssText = String(v); // CSSOM, not an attribute: CSP `style-src 'self'` refuses a style attribute (ADR-0054 §2)
    else e.setAttribute(k, v === true ? "" : String(v));
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
/** @param {number} w watts: "800 W" below 1000 after rounding, else "3,0 kW" */
function fmtW(w) {
  const r = Math.round(w);
  return r < 1000 ? `${r}${NBSP}W` : `${(r / 1000).toFixed(1).replace(".", ",")}${NBSP}kW`;
}
/** exact watts for the second line of a ≥ 1000 W value; pl-PL grouping from 5 digits @param {number} w */
function fmtExact(w) {
  const r = String(Math.round(w));
  return `${r.length >= 5 ? r.replace(/\B(?=(\d{3})+$)/g, NBSP) : r}${NBSP}W`;
}
/** @param {string} s @param {Record<string, string>} map */
const fill = (s, map) => s.replace(/<[^<>]+>/g, (m) => map[m] ?? m);
const WARSAW = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Warsaw", hourCycle: "h23", day: "numeric", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
/** HH:MM:SS of an epoch-seconds instant in Europe/Warsaw, with `D.MM ` when it is not the Warsaw day of `now` @param {number} t @param {number} now */
function fmtTime(t, now) {
  /** @param {number} s */
  const parts = (s) => Object.fromEntries(WARSAW.formatToParts(new Date(s * 1000)).map((p) => [p.type, p.value]));
  const a = parts(t);
  const b = parts(now);
  const hms = `${a.hour}:${a.minute}:${a.second}`;
  return a.day === b.day && a.month === b.month ? hms : `${a.day}.${a.month} ${hms}`;
}

/**
 * @param {Any} el host element (or shadow root) the chart is built in
 * @param {{theme?: string, compact?: boolean|string, reducedMotion?: boolean, labels: Any, status?: boolean, socSource?: boolean, list?: boolean, icon?: (name: string) => Any}} opts
 */
export function mountFlow(el, opts) {
  const labels = opts.labels ?? {};
  /** @param {string} path @returns {string} */
  const L = (path) => {
    const v = path.split(".").reduce((o, k) => (o && typeof o === "object" ? o[k] : undefined), labels);
    return typeof v === "string" ? v : typeof labels[path] === "string" ? labels[path] : "";
  };
  /** raw label value (string, or a function of the joined names for `partial.*`) @param {string} path @returns {Any} */
  const LV = (path) => path.split(".").reduce((o, k) => (o && typeof o === "object" ? o[k] : undefined), labels) ?? labels[path];
  /** the note text of S-075 §3.3: the slot is a text with `<nazwy>` or a function of the joined names @param {string} key @param {string[]} names */
  const partialText = (key, names) => {
    const v = LV(`partial.${key}`);
    const joined = names.join(", ");
    return typeof v === "function" ? String(v(joined)) : typeof v === "string" ? fill(v, { "<nazwy>": joined }) : "";
  };
  const root = h("div", { class: "ecf", "data-theme": opts.theme ?? "auto" });
  const st = h("div", { class: "st" });
  const md = h("div", { class: "md" });
  const fig = h("figure", { "aria-label": L("chart_label") });
  const dia = h("div", { class: "dia" });
  const srl = h("dl", { class: "sr" });
  const lst = h("div", { class: "lst" });
  fig.append(dia, srl, lst);
  root.append(...(opts.status === false ? [] : [st]), md, fig);
  el.append(root);

  /** @type {Map<string, Any>} */
  const ribs = new Map();
  let w = 0;
  let flow = /** @type {Any} */ (null);
  let meta = /** @type {Any} */ (null);
  let stale = false;
  let lastSig = "";
  let clock = 0;
  let last = /** @type {number|null} */ (null);
  let raf = 0;
  let svg = /** @type {Any} */ (null);
  let gRb = /** @type {Any} */ (null);
  let gPt = /** @type {Any} */ (null);
  let dsvg = /** @type {Any} */ (null);
  let gRbD = /** @type {Any} */ (null);
  let gPtD = /** @type {Any} */ (null);
  const dev = h("div", { class: "dev" });
  let hidden = typeof document !== "undefined" && (document.visibilityState === "hidden" || document.hidden === true);
  let destroyed = false;
  const mql = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
  let reduced = opts.reducedMotion === true || (mql?.matches ?? false);

  const isCompact = () => (opts.compact === true ? true : opts.compact === false ? false : w < 300);
  const animating = () => !destroyed && !reduced && !hidden && !stale && !isCompact() && ribs.size > 0;

  // ---------- geometry ----------
  /** indices (in `flow.devices`) of the loads that stand beside Dom (rule v3 `place = "separate"`, S-084 §3.1) */
  const sepIdx = () => /** @type {Any[]} */ (flow?.devices ?? []).flatMap((d, i) => (d.place === "separate" ? [i] : []));
  /** the home loads of the device layer under Dom: every device that is not separate */
  const homeIdx = () => /** @type {Any[]} */ (flow?.devices ?? []).flatMap((d, i) => (d.place === "separate" ? [] : [i]));
  /** hidden probe of §3.2: the name in the node's font at the node's inner width; one read per (name, width), not per frame */
  const probe = h("div", { class: "prb", "aria-hidden": "true" });
  root.append(probe);
  /** @type {Map<string, number>} */
  const lineCache = new Map();
  /** number of lines a separate node's name takes at `inner` px; a probe that reports 0 (jsdom, hidden frame) counts as 2 @param {string} name @param {number} inner */
  function nameLines(name, inner) {
    const key = `${inner}|${name}`;
    let n = lineCache.get(key);
    if (n === undefined) {
      probe.style.width = `${inner}px`;
      probe.textContent = name;
      const ph = probe.offsetHeight;
      n = ph > 0 ? Math.max(1, Math.round(ph / 16)) : 2;
      if (ph > 0) lineCache.set(key, n);
      probe.textContent = "";
    }
    return n;
  }
  /** width of the right column (device node width `nd` of S-068 §3.2 / `nr` of S-084 §3.1) @param {number} d */
  const rightW = (d) => clamp(0.38 * d, 112, 200);
  function geo() {
    const side = w >= 720 && !isCompact();
    const d = side ? w - 304 : w;
    const small = d < 480;
    const nw = small ? clamp(0.28 * d, 92, 120) : clamp(0.2 * d, 128, 168);
    const hh = small ? 21 : 25;
    const hs = small ? [68, 119, 68] : [86, 120, 86];
    const gap = small ? 12 : 20;
    const tops = [hh, hh + hs[0] + gap, hh + hs[0] + gap + hs[1] + gap];
    const seps = sepIdx();
    const nr = rightW(d);
    const rw = seps.length ? nr : nw;
    /** per node: column, box (S-084 §3.1; with no separate load exactly the three rows of before) */
    /** @type {Record<string, {col: "l"|"r", top: number, h: number, w: number}>} */
    const boxes = {
      pv: { col: "l", top: tops[0], h: hs[0], w: nw },
      battery_discharge: { col: "l", top: tops[1], h: hs[1], w: nw },
      grid_import: { col: "l", top: tops[2], h: hs[2], w: nw },
      home: { col: "r", top: tops[0], h: hs[0], w: rw },
      battery_charge: { col: "r", top: tops[1], h: hs[1], w: rw },
      grid_export: { col: "r", top: tops[2], h: hs[2], w: rw },
    };
    let H = tops[2] + hs[2];
    if (seps.length) {
      const inner = nr - (small ? 18 : 24);
      const sg = small ? 8 : 10;
      let y = tops[2];
      for (const i of seps) {
        const lines = nameLines(flow.devices[i].name || "", inner);
        const hgt = small ? clamp(26 + 16 * lines, 58, 90) : clamp(36 + 16 * lines, 68, 100);
        boxes[`dev:${i}`] = { col: "r", top: y, h: hgt, w: nr };
        y += hgt + sg;
      }
      const doSieci = y - sg + gap;
      boxes.grid_export.top = doSieci;
      boxes.grid_import.top = Math.round((boxes[`dev:${seps[0]}`].top + doSieci) / 2);
      H = doSieci + hs[2];
    }
    const rightKeys = ["home", "battery_charge", ...seps.map((i) => `dev:${i}`), "grid_export"];
    return { side, d, small, nw, rw, seps, boxes, rightKeys, hs, tops, H, T: small ? 56 : 72, Ts: small ? 44 : 52, vf: small ? 16 : d < 720 ? 22 : 24 };
  }
  /** device layer region (S-068 §3.2) for the diagram geometry `g`: the home loads and „Pozostałe” only */
  function devGeo(/** @type {Any} */ g) {
    const m = homeIdx().length + 1;
    const nh = g.small ? 44 : 52;
    const gp = g.small ? 8 : 10;
    const stack = m * nh + (m - 1) * gp;
    const rootH = g.hs[0];
    const hh = g.small ? 21 : 25;
    const body = Math.max(stack, rootH);
    return { nd: rightW(g.d), nh, gp, stack, rootH, hh, H: hh + body, nw: g.nw, sTop: hh + (body - stack) / 2, rTop: hh + (body - rootH) / 2, cy: hh + body / 2, Td: g.small ? 36 : 44 };
  }
  /** vertical centre of device slot `i` (the last slot is „Pozostałe”) */
  const devY = (/** @type {Any} */ dg, /** @type {number} */ i) => dg.sTop + i * (dg.nh + dg.gp) + dg.nh / 2;
  /** vertical centres of the stacked ribbons at each node; stacks use the displayed thickness */
  function layout() {
    const g = geo();
    const all = [...ribs.values()];
    const live = all.filter((r) => !r.dev);
    const devs = all.filter((r) => r.dev).sort((a, b) => a.idx - b.idx);
    /** @type {Record<string, number>} */
    const ctr = {};
    for (const [k, b] of Object.entries(g.boxes)) ctr[k] = b.top + b.h / 2;
    /** @type {Map<Any, {y0: number, y1: number, th: number}>} */
    const out = new Map();
    for (const r of all) out.set(r, { y0: 0, y1: 0, th: Math.max(0, valueAt(r.th, clock)) });
    /** @param {string} node @param {"from"|"to"} side @param {string[]} order @param {"y0"|"y1"} key */
    const stack = (node, side, order, key) => {
      const rs = live.filter((r) => r[side] === node).sort((a, b) => order.indexOf(a[side === "from" ? "to" : "from"]) - order.indexOf(b[side === "from" ? "to" : "from"]));
      let y = ctr[node] - rs.reduce((s, r) => s + /** @type {Any} */ (out.get(r)).th, 0) / 2;
      for (const r of rs) {
        const o = /** @type {Any} */ (out.get(r));
        o[key] = y + o.th / 2;
        y += o.th;
      }
    };
    for (const n of LEFT) stack(n, "from", g.rightKeys, "y0");
    for (const n of g.rightKeys) stack(n, "to", LEFT, "y1");
    const x0 = g.nw;
    const x1 = g.d - g.rw;
    const dg = devs.length ? devGeo(g) : null;
    if (dg) {
      let y = dg.cy - devs.reduce((s, r) => s + /** @type {Any} */ (out.get(r)).th, 0) / 2;
      for (const r of devs) {
        const o = /** @type {Any} */ (out.get(r));
        o.y0 = y + o.th / 2;
        o.y1 = devY(dg, r.idx);
        y += o.th;
      }
    }
    for (const r of all) {
      const o = /** @type {Any} */ (out.get(r));
      const a = r.dev && dg ? dg.nw : x0;
      const b = r.dev && dg ? g.d - dg.nd : x1;
      r.geo = { ...o, path: makePath(a, o.y0, b, o.y1), x0: a, x1: b };
      r.len = r.geo.path.len;
    }
    return g;
  }

  // ---------- ribbons ----------
  /** @param {Any} r */
  function drop(r) {
    r.el?.remove();
    for (const e of r.pts.values()) e.remove();
    ribs.delete(r.key);
  }
  /** @param {Any} r */
  function clearParticles(r) {
    r.stream = null;
    for (const e of r.pts.values()) e.remove();
    r.pts.clear();
  }
  function snapAll() {
    for (const r of [...ribs.values()]) {
      if (r.gone) drop(r);
      else r.th = settled(r.thT);
    }
  }
  /** @param {boolean} snap */
  function sync(snap) {
    const g = geo();
    /** @type {Record<string, number>} */
    const sums = {};
    for (const r of flow.ribbons) {
      sums[r.from] = (sums[r.from] ?? 0) + r.w;
      sums[r.to] = (sums[r.to] ?? 0) + r.w;
    }
    const dl = /** @type {Any[]} */ (flow.devices ?? []);
    const hl = homeIdx();
    /** device ribbons Dom → home load / „Pozostałe” (S-068 §3.1); `idx` = slot in the layer */
    const devRibs = [];
    hl.forEach((i, slot) => dl[i].drawn && devRibs.push({ from: "home", to: `dev:${i}`, w: dl[i].w, dev: true, idx: slot }));
    if (flow.rest?.drawn) devRibs.push({ from: "home", to: "rest", w: flow.rest.w, dev: true, idx: hl.length });
    const smax = Math.max(0, ...Object.values(sums), devRibs.reduce((s, r) => s + r.w, 0));
    const dmax = Math.max(0, ...devRibs.map((r) => r.w));
    const sepMax = Math.max(0, ...g.seps.map((/** @type {number} */ i) => sums[`dev:${i}`] ?? 0));
    // one k for the whole view (S-068 §3.2, S-084 §3.3): 1 kW = 20 px until a node stack, the stack at a separate node or a single device ribbon would overflow
    const k = Math.min(0.02, smax > 0 ? g.T / smax : Infinity, sepMax > 0 ? g.Ts / sepMax : Infinity, dmax > 0 ? (g.small ? 36 : 44) / dmax : Infinity);
    const seen = new Set();
    for (const f of [...flow.ribbons, ...devRibs]) {
      const key = `${f.from}>${f.to}`;
      seen.add(key);
      const thT = Math.max(1, k * f.w);
      let r = ribs.get(key);
      if (!r) {
        r = { key, from: f.from, to: f.to, w: f.w, dev: f.dev === true, idx: f.idx ?? 0, thT, th: snap ? settled(thT) : { from: 0, to: thT, start: clock }, dens: settled(density(f.w)), spd: settled(speed(f.w)), stream: null, len: 0, el: null, pts: new Map(), gone: false };
        ribs.set(key, r);
      } else {
        r.gone = false;
        r.w = f.w;
        r.idx = f.idx ?? 0;
        r.thT = thT;
        r.th = retarget(r.th, thT, clock, snap);
        r.dens = retarget(r.dens, density(f.w), clock, snap);
        r.spd = retarget(r.spd, speed(f.w), clock, snap);
      }
    }
    for (const r of [...ribs.values()]) {
      if (seen.has(r.key)) continue;
      // a ribbon whose target slot is gone from the layer is removed at once (a fade would run into a node that is not there)
      const orphan = r.dev && (r.to === "rest" ? !flow.rest : !(dl[Number(r.to.slice(4))] && dl[Number(r.to.slice(4))].place !== "separate"));
      if (snap || orphan) drop(r);
      else {
        r.gone = true;
        r.thT = 0;
        r.th = retarget(r.th, 0, clock, false);
      }
    }
  }

  /** paths, thickness and particles of the current state into the SVG */
  function draw() {
    if (!svg) return;
    const rs = [...ribs.values()];
    const fs = geo().small ? "12" : "14";
    for (const r of rs) {
      const o = r.geo;
      if (!o) continue;
      if (!r.el) {
        r.el = h("path", { "data-from": r.from, "data-to": r.to });
        (r.dev ? gRbD : gRb).append(r.el);
      }
      const hh = o.th / 2;
      const xm = (o.x0 + o.x1) / 2;
      const f = (/** @type {number} */ n) => n.toFixed(2);
      r.el.setAttribute("class", `rb rb-${SRC_COLOR[/** @type {"pv"} */ (r.from)]}`);
      r.el.setAttribute("data-w", String(r.w));
      r.el.setAttribute("data-th", o.th.toFixed(3));
      r.el.setAttribute("data-len", r.len.toFixed(2));
      r.el.setAttribute("d", `M${f(o.x0)},${f(o.y0 - hh)}C${f(xm)},${f(o.y0 - hh)} ${f(xm)},${f(o.y1 - hh)} ${f(o.x1)},${f(o.y1 - hh)}L${f(o.x1)},${f(o.y1 + hh)}C${f(xm)},${f(o.y1 + hh)} ${f(xm)},${f(o.y0 + hh)} ${f(o.x0)},${f(o.y0 + hh)}Z`);
      const ps = r.stream ? r.stream.list : [];
      const keep = new Set();
      for (const p of ps) {
        const id = `${r.key}#${p.id}`;
        keep.add(id);
        let e = r.pts.get(id);
        if (!e) {
          e = h("text", { "data-particle": true, "data-pid": id, "data-from": r.from, "data-to": r.to }, p.sign);
          r.pts.set(id, e);
          (r.dev ? gPtD : gPt).append(e);
        }
        const pos = o.path.at(p.d);
        e.setAttribute("class", `pt pt-${SRC_COLOR[/** @type {"pv"} */ (r.from)]}`);
        e.setAttribute("data-d", p.d.toFixed(3));
        e.setAttribute("x", pos.x.toFixed(3));
        e.setAttribute("y", pos.y.toFixed(3));
        e.setAttribute("font-size", fs);
        e.setAttribute("opacity", opacity(p, r.len, clock).toFixed(2));
      }
      for (const [id, e] of r.pts) if (!keep.has(id)) (e.remove(), r.pts.delete(id));
    }
  }

  // ---------- loop ----------
  function stopLoop() {
    if (raf && typeof cancelAnimationFrame === "function") cancelAnimationFrame(raf);
    raf = 0;
    last = null;
    for (const r of ribs.values()) clearParticles(r);
  }
  function schedule() {
    if (!raf && animating()) raf = requestAnimationFrame(frame);
  }
  /** @param {number} [ts] */
  function frame(ts) {
    raf = 0;
    if (!animating()) return;
    const t = typeof ts === "number" ? ts : performance.now();
    const dt = last === null ? 0 : clamp(t - last, 0, FRAME_CAP_MS);
    last = t;
    clock += dt;
    for (const r of [...ribs.values()]) if (r.gone && clock >= r.th.start + TWEEN_MS) drop(r);
    layout();
    for (const r of ribs.values()) {
      const dens = valueAt(r.dens, clock);
      if (!r.stream) {
        r.stream = newStream();
        prefill(r.stream, r.len, dens, clock);
      }
      step(r.stream, dt, r.len, dens, valueAt(r.spd, clock), clock);
    }
    draw();
    schedule();
  }
  /** after any change of the inputs that decide whether the loop may run */
  function applyMode() {
    if (reduced || stale) snapAll();
    if (animating()) schedule();
    else stopLoop();
  }

  // ---------- text parts ----------
  /** `mark`: the value lacks an excluded load without data — the second line says „niepełne” instead of the exact W (S-075 §3.3) @param {number|null} v @param {boolean} [two] @param {boolean} [mark] */
  function valueNodes(v, two = true, mark = false) {
    if (v === null || v === undefined) return [h("div", { class: "v nodata" }, L("no_data")), two ? h("div", { class: "mu" }, NBSP) : null];
    if (two && mark) return [h("div", { class: "v" }, fmtW(v)), h("div", { class: "mu pm" }, L("partial_mark"))];
    return [h("div", { class: "v" }, fmtW(v)), two ? h("div", { class: "mu" }, Math.round(v) >= 1000 ? fmtExact(v) : NBSP) : null];
  }
  const partialOf = (/** @type {string} */ k) => (k === "home" ? flow.partial?.home : k === "grid_import" || k === "grid_export" ? flow.partial?.grid : false) === true;
  /** note under the device layer (S-075 §3.3 item 3, split by S-084 §3.5): 0–2 sentences — the excluded loads of Dom without data (when Dom is partial), then every other one (when Sieć is partial) */
  function partialNote() {
    const p = flow.partial;
    if (!p || (!p.home && !p.grid)) return null;
    const miss = /** @type {Any[]} */ (flow.devices ?? []).filter((d) => d.kind === "excluded" && (d.w === null || d.w === undefined));
    const inHome = miss.filter((d) => p.home && d.place !== "separate");
    const rest = miss.filter((d) => p.grid && !inHome.includes(d));
    const names = (/** @type {Any[]} */ xs) => xs.map((d) => d.name || "");
    const text = [inHome.length ? partialText(p.grid ? "both" : "home", names(inHome)) : "", rest.length ? partialText("grid", names(rest)) : ""].filter(Boolean).join(" ");
    if (!text) return null;
    return h("p", { class: "pn" }, h("span", { class: "g", "aria-hidden": "true" }, "◌"), " ", h("span", null, text));
  }
  /** @param {string} src */
  const srcText = (src) => L(`soc_src_text.${src}`);
  function socLines() {
    const pct = meta.soc_pct;
    const icon = h("svg", { width: 14, height: 8, "aria-hidden": "true", style: "vertical-align:-1px;margin-right:4px" }, h("rect", { x: 0.5, y: 0.5, width: 13, height: 7, fill: "none", stroke: "currentColor" }), h("rect", { x: 1, y: 1, width: pct === null || pct === undefined ? 0 : clamp(pct, 0, 100) * 0.12, height: 6, fill: "currentColor" }));
    const soc = h("div", { class: "soc" }, icon, pct === null || pct === undefined ? "—" : `${Math.round(pct)}${NBSP}%`);
    const s = meta.soc_src;
    const word = !s ? "—" : [s === "estimator_unanchored" ? h("span", { "aria-hidden": "true" }, "◌ ") : null, srcText(s)];
    return [soc, h("div", { class: "src", style: opts.socSource === false ? null : undefined }, opts.socSource === false ? NBSP : word)];
  }
  function statusLine() {
    const t = fmtTime(meta.t, meta.now);
    const src = h("span", { class: "mu" }, L(`src.${meta.source}`));
    const live = h("span", { role: "status", "aria-live": "polite", class: "sr" }, stale ? fill(L("stale"), { "<HH:MM:SS>": t }) : "");
    st.replaceChildren(...(stale ? [h("span", { class: "mu", "aria-hidden": "true" }, "–"), h("span", { class: "stl" }, fill(L("stale"), { "<HH:MM:SS>": t }))] : [h("span", { class: "dot" }), h("span", null, fill(L("measured"), { "<HH:MM:SS>": t }))]), src, live);
  }
  function modeRow() {
    const c = meta.control ?? {};
    const m = meta.mode;
    /** @type {Any[]} */
    let line = [];
    let hint = "";
    let cls = "";
    if (c.state === "plan") {
      if (!m) line = [h("span", { class: "mu" }, L("no_plan"))];
      else if (!m.mode || !L(`mode.${m.mode}`)) line = [L("mode_unknown")];
      else {
        line = [h("span", { class: `chip m-${m.mode}` }, L(`mode.${m.mode}`))];
        if (m.balance) line.push(h("span", { class: "chip" }, h("span", { "aria-hidden": "true" }, "☾ "), L("balance")));
        hint = L(m.balance ? "hint.balance" : `hint.${m.mode}`);
      }
    } else if (c.state === "failsafe") {
      const fault = FAULTS.includes(c.failsafe_reason);
      cls = fault ? "fault" : "";
      const why = c.failsafe_reason ? ` — ${L(`failsafe.${c.failsafe_reason}`) || c.failsafe_reason}` : "";
      line = [h("span", { class: "g", "aria-hidden": "true" }, fault ? "! " : "◆ "), L("control.failsafe") + why];
      hint = L("not_executed");
    } else if (c.state === "off" || c.state === "hold") {
      line = [h("span", { "aria-hidden": "true", class: c.state === "hold" ? "mu" : "" }, c.state === "hold" ? "◌ " : "◆ "), L(`control.${c.state}`)];
      hint = L("not_executed");
    } else line = [h("span", { class: "mu" }, `– ${L("control_unknown")}`)];
    md.className = `md ${cls}`;
    md.replaceChildren(...[h("div", null, ...line), hint ? h("div", { class: "hint" }, hint) : null].filter(Boolean));
  }
  const valueOf = (/** @type {number|null} */ v) => (v === null || v === undefined ? L("no_data") : Math.round(v) >= 1000 ? `${fmtW(v)} (${fmtExact(v)})` : fmtW(v));
  function lists() {
    const n = flow.nodes;
    const bat = (/** @type {string} */ k) => (k.startsWith("battery") ? [meta.soc_pct === null || meta.soc_pct === undefined ? null : fill(L("soc_sr"), { "<n>": String(Math.round(meta.soc_pct)) }), meta.soc_src ? fill(L("soc_src"), { "<tekst>": srcText(meta.soc_src) }) : null] : []);
    const dl = /** @type {Any[]} */ (flow.devices ?? []);
    const dname = (/** @type {Any} */ d) => d.name || "";
    // S-075 §7: with kinds the entries read „<name>, <kind>: <value>”, a partial Dom / Sieć node ends with „niepełne”
    const kinded = dl.some((d) => d.kind);
    const kindOf = (/** @type {Any} */ d) => (d.kind ? L(`kind.${d.kind}`) : "");
    const hl = dl.flatMap((d, i) => (d.place === "separate" ? [] : [i]));
    // S-084 §7: the separate loads stand between „Do baterii” and „Do sieci”, once, with the word „obok Domu”
    const order = [...LEFT, "home", "battery_charge", ...dl.flatMap((d, i) => (d.place === "separate" ? [`dev:${i}`] : [])), "grid_export"];
    srl.replaceChildren(
      ...order.flatMap((k) => {
        if (k.startsWith("dev:")) {
          const d = dl[Number(k.slice(4))];
          return [h("dt", null, `${[dname(d), L("kind.separate")].filter(Boolean).join(", ")}: `), h("dd", null, valueOf(d.w))];
        }
        const mark = partialOf(k) && n[k] !== null;
        return [h("dt", null, `${L(`n.${k}`)}${mark || kinded ? ": " : ""}`), h("dd", null, [valueOf(n[k]), ...bat(k), mark ? L("partial_mark") : null].filter(Boolean).join(", "))];
      }),
      ...(flow.rest
        ? [...hl.map((i) => [[dname(dl[i]), kindOf(dl[i])].filter(Boolean).join(", "), dl[i].w]), [L("n.rest"), flow.rest.w ?? null]].flatMap(([nm, v]) => [h("dt", null, kinded ? `${nm}: ` : nm), h("dd", null, valueOf(v))])
        : []),
    );
    /** @param {string} s */
    const lab = (s) => (s.startsWith("dev:") ? dname(dl[Number(s.slice(4))]) : L(`n.${s}`));
    const rows = flow.ribbons.flatMap((/** @type {Any} */ r) => [
      h("dt", { "aria-label": fill(L("list_row_sr"), { "<od>": lab(r.from), "<do>": lab(r.to) }), style: `--c:var(${T(/** @type {Any} */ (SRC_COLOR)[r.from])})` }, h("span", { class: "sw", "aria-hidden": "true" }), fill(L("list_row"), { "<od>": lab(r.from), "<do>": lab(r.to) })),
      h("dd", null, fmtW(r.w)),
    ]);
    /** @param {string} to @param {string} text */
    const devRow = (to, text) => [
      h("dt", { "aria-label": fill(L("list_row_sr"), { "<od>": lab("home"), "<do>": text }), style: `--c:var(${T("home")})` }, h("span", { class: "sw", "aria-hidden": "true" }), fill(L("list_row"), { "<od>": lab("home"), "<do>": text })),
      h("dd", null, fmtW(to === "rest" ? flow.rest.w : dl[Number(to)].w)),
    ];
    const drows = [...dl.flatMap((d, i) => (d.place !== "separate" && d.drawn ? devRow(String(i), dname(d)) : [])), ...(flow.rest?.drawn ? devRow("rest", L("n.rest")) : [])];
    lst.replaceChildren(h("div", { class: "tt" }, L("list_title")), flow.no_flow && !drows.length ? h("div", { class: "mu" }, L("no_flow")) : h("dl", null, ...rows, ...drows));
    if (opts.list === false) lst.className = "lst sr";
  }
  function nodeBox(/** @type {string} */ k, /** @type {Any} */ g) {
    const b = g.boxes[k];
    const left = b.col === "l";
    const v = flow.nodes[k];
    const battery = k.startsWith("battery");
    const style = `${left ? "left" : "right"}:0;top:${b.top}px;width:${b.w}px;height:${b.h}px;--c:var(${T(NODE_COLOR[/** @type {"pv"} */ (k)])})`;
    const wide = !g.small;
    return h("div", { class: `nd ${left ? "l" : "r"} n-${k === "pv" ? "pv" : "x"}${v === null || v < 20 ? " idle" : ""}${wide ? " wide" : ""}${!left && g.seps.length ? " rp" : ""}`, style, "data-node": k },
      ...[h("div", { class: "lb" }, L(`n.${k}`)), ...valueNodes(v, true, partialOf(k)), ...(battery ? socLines() : [])].filter(Boolean).flatMap((x) => [x, " "]));
  }
  /** node of a separate load (S-084 §3.2): name (wraps), value, and — only when the host passes `icon` — the icon at the right end of the value line */
  function sepNode(/** @type {number} */ i, /** @type {Any} */ g) {
    const d = flow.devices[i];
    const b = g.boxes[`dev:${i}`];
    const v = d.w;
    const name = d.name || "";
    const ic = d.icon && typeof opts.icon === "function" ? opts.icon(d.icon) : null;
    const val = valueNodes(v, false)[0];
    const vr = h("div", { class: "vr" }, val, ic instanceof Node ? h("span", { class: "ic", "aria-hidden": "true" }, ic) : null);
    return h("div", { class: `nd r sn${v === null || v < 20 ? " idle" : ""}${g.small ? "" : " wide"}`, style: `right:0;top:${b.top}px;width:${b.w}px;height:${b.h}px;--c:var(--f-home)`, title: name, "data-node": `dev:${i}`, "data-sep-node": String(i) }, ...withGaps([h("div", { class: "lb nm", title: name }, name), vr]));
  }
  const withGaps = (/** @type {Any[]} */ xs) => xs.filter(Boolean).flatMap((x) => [x, " "]);
  /** device node / „Pozostałe” node of the device layer (S-068 §3.2) */
  function devNode(/** @type {Any} */ d, /** @type {number} */ i, /** @type {Any} */ dg, /** @type {Any} */ g, /** @type {boolean} */ isRest, /** @type {number} */ slot) {
    const v = d.w;
    const name = isRest ? L("n.rest") : d.name || "";
    const ic = !isRest && d.icon && typeof opts.icon === "function" ? opts.icon(d.icon) : null;
    const lb = h("div", { class: "lb" }, ic instanceof Node ? h("span", { class: "ic", "aria-hidden": "true" }, ic) : null, h("span", { class: "nm", title: name }, name));
    return h("div", { class: `nd r dn${v === null || v < 20 ? " idle" : ""}${g.small ? "" : " wide"}${isRest ? " rest" : ""}`, style: `right:0;top:${devY(dg, slot) - dg.nh / 2}px;width:${dg.nd}px;height:${dg.nh}px;--c:var(--f-home)`, title: name, "data-device": isRest ? "rest" : String(i) }, ...withGaps([lb, ...valueNodes(v, false)]));
  }
  /** heading of the device layer / the compact home list: „Pobory” as before, „Pobory w domu” once a load stands beside Dom (S-084 §3.3) */
  const devTitle = () => (sepIdx().length ? L("dev_title_home") : L("dev_title"));
  function devRegion(/** @type {Any} */ g) {
    const dg = devGeo(g);
    const dl = /** @type {Any[]} */ (flow.devices ?? []);
    const hl = homeIdx();
    const v = flow.nodes.home;
    const rootNode = h("div", { class: `nd l n-x${v === null || v < 20 ? " idle" : ""}${g.small ? "" : " wide"}`, style: `left:0;top:${dg.rTop}px;width:${dg.nw}px;height:${dg.rootH}px;--c:var(--f-home)`, "data-device-root": true }, ...withGaps([h("div", { class: "lb" }, L("n.home")), ...valueNodes(v, true, partialOf("home"))]));
    dsvg.setAttribute("width", String(g.d));
    dsvg.setAttribute("height", String(dg.H));
    dsvg.setAttribute("viewBox", `0 0 ${g.d} ${dg.H}`);
    dev.className = `dev${g.small ? "" : " wide"}`;
    dev.replaceChildren(h("div", { class: "dv", style: `width:${g.d}px;height:${dg.H}px;max-width:100%` }, dsvg, h("div", { class: "hd", style: "left:0" }, devTitle()), rootNode, ...hl.map((i, slot) => devNode(dl[i], i, dg, g, false, slot)), devNode(flow.rest, hl.length, dg, g, true, hl.length)));
  }
  /** compact variant: one row per home load, then „Pozostałe” (S-068 §3.4) */
  function devList() {
    const row = (/** @type {string} */ name, /** @type {number|null} */ v, /** @type {boolean} */ isRest) =>
      h("div", { class: `rw${isRest ? " rest" : ""}${v === null || v < 20 ? " idle" : ""}`, style: "--c:var(--f-home)" }, h("span", { class: "bar", "aria-hidden": "true" }), h("span", { class: "nm", title: name }, name), " ", h("span", { class: `vl${v === null ? " nodata" : ""}` }, v === null ? L("no_data") : fmtW(v)));
    const dl = /** @type {Any[]} */ (flow.devices ?? []);
    return h("div", { class: "dcl" }, h("div", { class: "tt" }, devTitle()), ...homeIdx().map((i) => row(dl[i].name || "", dl[i].w, false)), row(L("n.rest"), flow.rest?.w ?? null, true));
  }
  /** compact variant: one row per separate load, in list order, the name wraps and is never cut (S-084 §3.4) */
  function sepList() {
    const dl = /** @type {Any[]} */ (flow.devices ?? []);
    const row = (/** @type {number} */ i) => {
      const d = dl[i];
      const v = d.w;
      const name = d.name || "";
      return h("div", { class: `rw sp${v === null || v < 20 ? " idle" : ""}`, style: "--c:var(--f-home)", "data-sep-node": String(i), title: name }, h("span", { class: "bar", "aria-hidden": "true" }), h("span", { class: "nm", title: name }, name), " ", h("span", { class: `vl${v === null ? " nodata" : ""}` }, v === null ? L("no_data") : fmtW(v)));
    };
    return h("div", { class: "dcl scl" }, h("div", { class: "tt" }, L("sep_title")), ...sepIdx().map(row));
  }
  function tiles() {
    const n = flow.nodes;
    const big = (/** @type {number|null} */ a, /** @type {number|null} */ b) => (a === null && b === null ? null : Math.max(a ?? 0, b ?? 0));
    const dir = (/** @type {string} */ arrow, /** @type {string} */ key) => [h("span", { "aria-hidden": "true" }, `${arrow} `), L(`d.${key}`)];
    const active = (/** @type {number|null} */ x) => x !== null && x >= 20;
    // a node without data has no direction line at all (S-063 §4.8: defined for numbers only); "bez przepływu" would claim it idle
    const gridV = big(n.grid_import, n.grid_export);
    const battV = big(n.battery_charge, n.battery_discharge);
    /** @type {Any[][]} */
    const defs = [
      ["pv", L("n.pv"), n.pv, active(n.pv) ? dir("→", "produce") : null, n.pv !== null && n.pv >= 20],
      ["home", L("n.home"), n.home, active(n.home) ? dir("←", "consume") : n.home === null ? null : dir("", "idle"), n.home !== null && n.home >= 20],
      ["grid", L("t.grid"), gridV, active(n.grid_import) ? dir("↓", "import") : active(n.grid_export) ? dir("↑", "export") : gridV === null ? null : dir("", "idle"), active(n.grid_import) || active(n.grid_export)],
      ["batt", L("t.battery"), battV, active(n.battery_discharge) ? dir("↑", "discharge") : active(n.battery_charge) ? dir("↓", "charge") : battV === null ? null : dir("", "idle"), active(n.battery_charge) || active(n.battery_discharge)],
    ];
    const col = { pv: "pv", home: "home", grid: "grid", batt: "batt" };
    return h("div", { class: "tiles" }, ...defs.map(([k, label, v, d, on]) => h("div", { class: `tile${on ? "" : " idle"}`, style: `--c:var(${T(/** @type {Any} */ (col)[k])})` }, h("div", { class: "lb mu" }, label), ...valueNodes(v, false), h("div", null, ...(d ?? [NBSP])), ...(v !== null && (k === "home" ? partialOf("home") : k === "grid" && partialOf("grid_import")) ? [h("div", { class: "pm" }, L("partial_mark"))] : []), ...(k === "batt" ? socLines() : []))),
    );
  }

  /** everything except the per-frame ribbons and particles */
  function render() {
    if (!flow || !meta) return;
    const compact = isCompact();
    const g = geo();
    const hasDev = !!flow.rest;
    const hasSep = sepIdx().length > 0;
    root.className = `ecf${stale ? " stale" : ""}${compact ? " compact" : ""}${g.side ? " side" : ""}`;
    if (opts.status !== false) statusLine();
    modeRow();
    lists();
    root.style.setProperty("--vf", `${g.vf}px`);
    if (compact) {
      svg = null;
      for (const r of ribs.values()) {
        r.el = null;
        r.pts.clear();
        r.stream = null;
      }
      dia.removeAttribute("style");
      dia.replaceChildren(...[tiles(), flow.no_flow ? h("div", { class: "mu" }, L("no_flow")) : null, hasSep ? sepList() : null, hasDev ? devList() : null].filter(Boolean));
      fig.replaceChildren(dia, ...[partialNote()].filter(Boolean), srl, lst);
      return;
    }
    if (!svg) {
      svg = h("svg", { "aria-hidden": "true" });
      gRb = h("g");
      gPt = h("g");
      svg.append(gRb, gPt);
      dsvg = h("svg", { "aria-hidden": "true" });
      gRbD = h("g");
      gPtD = h("g");
      dsvg.append(gRbD, gPtD);
      for (const r of ribs.values()) {
        r.el = null;
        r.pts.clear();
        r.stream = null;
      }
    }
    svg.setAttribute("width", String(g.d));
    svg.setAttribute("height", String(g.H));
    svg.setAttribute("viewBox", `0 0 ${g.d} ${g.H}`);
    dia.style.cssText = `width:${g.d}px;height:${g.H}px;max-width:100%`;
    const headers = [h("div", { class: "hd", style: "left:0" }, L("sources")), h("div", { class: "hd", style: "right:0;text-align:right" }, L("sinks"))];
    const nf = flow.no_flow ? [h("div", { class: "nf", style: `left:${g.nw}px;right:${g.rw}px;top:${g.H / 2 - 9}px` }, L("no_flow"))] : [];
    dia.replaceChildren(svg, ...headers, ...[...LEFT, "home", "battery_charge"].map((k) => nodeBox(k, g)), ...g.seps.map((/** @type {number} */ i) => sepNode(i, g)), nodeBox("grid_export", g), ...nf);
    if (hasDev) devRegion(g);
    fig.replaceChildren(dia, ...(hasDev ? [dev] : []), ...[partialNote()].filter(Boolean), srl, lst);
  }

  // ---------- inputs ----------
  /** @param {Any} f @param {Any} m */
  function update(f, m) {
    if (destroyed) return;
    const first = flow === null;
    // S-084 §3.3 „Setting changed”: the set of separate loads (or the number of loads) differs → the new layout at once, no tween towards a node that has moved
    const sig = (f.devices ?? []).map((/** @type {Any} */ d) => (d.place === "separate" ? "s" : "h")).join("");
    const changed = !first && sig !== lastSig;
    lastSig = sig;
    flow = f;
    meta = m;
    const age = (m.now ?? 0) - (m.t ?? 0);
    stale = m.stale === true || (opts.status !== false && (m.status === "offline" || age > 2 * (m.interval_s || 15) || age > 180));
    if (changed) for (const r of ribs.values()) clearParticles(r);
    sync(first || reduced || stale || isCompact() || changed);
    render();
    if (!isCompact()) {
      layout();
      draw();
    }
    applyMode();
  }

  /** @param {number} nw */
  function resized(nw) {
    if (destroyed || !nw || nw === w) return;
    const was = isCompact();
    w = nw;
    if (flow && was !== isCompact()) for (const r of ribs.values()) r.th = settled(r.thT);
    render();
    if (flow && !isCompact()) {
      layout();
      draw();
    }
    applyMode();
  }
  w = Math.round(root.clientWidth || root.getBoundingClientRect().width || 360);
  const ro = typeof ResizeObserver === "function" ? new ResizeObserver((entries) => resized(Math.round(entries[entries.length - 1].contentRect.width))) : null;
  ro?.observe(root);
  /** @param {Any} e */
  const onMedia = (e) => {
    reduced = opts.reducedMotion === true || !!e.matches;
    applyMode();
  };
  mql?.addEventListener?.("change", onMedia);
  const onVis = () => {
    hidden = document.visibilityState === "hidden" || document.hidden === true;
    applyMode();
  };
  document.addEventListener("visibilitychange", onVis);

  return {
    update,
    destroy() {
      destroyed = true;
      stopLoop();
      ro?.disconnect();
      mql?.removeEventListener?.("change", onMedia);
      document.removeEventListener("visibilitychange", onVis);
      root.remove();
    },
  };
}
