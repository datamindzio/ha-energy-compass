// flow-shared v3 — source of truth: ems cloud/panel/src/flow/flow-anim.js; do not edit a copy
// Pure animation model of the flow chart (docs/design/S-063.md §4.5, ADR-0051): constants of the designer, tween, ribbon centre-line path and
// the particles on it. Time is a parameter (ms), never read from a global clock; no DOM.

export const DEAD_ZONE_W = 20;
export const CLIP_W = 3000;
export const GAP_MIN_PX = 24;
export const SPEED_MAX = 90;
export const TWEEN_MS = 1000;
export const FRAME_CAP_MS = 50;
export const FADE_MS = 200;
export const EDGE_FADE_PX = 8;

/** @param {number} p watts @returns {number} watts clipped to [DEAD_ZONE_W, CLIP_W] */
export const clampPower = (p) => Math.min(CLIP_W, Math.max(DEAD_ZONE_W, p));
/** particles per px of a ribbon with power `p` (spacing 24·3000/Pc px) @param {number} p */
export const density = (p) => clampPower(p) / CLIP_W / GAP_MIN_PX;
/** particle speed in px/s @param {number} p */
export const speed = (p) => (SPEED_MAX * clampPower(p)) / CLIP_W;

/**
 * Value between `prev` and `next`: 0.5 − 0.5·cos(π·p) easing, monotonic, never outside [prev, next].
 * @param {number} prev @param {number} next @param {number} startMs @param {number} nowMs @param {number} durationMs
 */
export function tween(prev, next, startMs, nowMs, durationMs) {
  const p = Math.min(1, Math.max(0, (nowMs - startMs) / durationMs));
  return p >= 1 ? next : prev + (next - prev) * (0.5 - 0.5 * Math.cos(Math.PI * p));
}

/** @typedef {{from: number, to: number, start: number}} Tw */
/** a tween that starts at `to` (no movement) @param {number} to @returns {Tw} */
export const settled = (to) => ({ from: to, to, start: 0 });
/** current value of a tween @param {Tw} t @param {number} now */
export const valueAt = (t, now) => tween(t.from, t.to, t.start, now, TWEEN_MS);
/** new target, starting from the currently displayed value; `snap` jumps at once @param {Tw} t @param {number} to @param {number} now @param {boolean} snap @returns {Tw} */
export const retarget = (t, to, now, snap) => (snap ? settled(to) : { from: valueAt(t, now), to, start: now });

/**
 * Cubic Bézier centre line with horizontal tangents (control points at 50 % of the field), sampled for arc length.
 * @param {number} x0 @param {number} y0 @param {number} x1 @param {number} y1
 */
export function makePath(x0, y0, x1, y1) {
  const N = 32;
  const xm = (x0 + x1) / 2;
  /** @param {number} t */
  const pt = (t) => {
    const u = 1 - t;
    const a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, e = t * t * t;
    return { x: a * x0 + (b + c) * xm + e * x1, y: (a + b) * y0 + (c + e) * y1 };
  };
  const acc = [0];
  let prev = pt(0);
  for (let i = 1; i <= N; i++) {
    const q = pt(i / N);
    acc.push(acc[i - 1] + Math.hypot(q.x - prev.x, q.y - prev.y));
    prev = q;
  }
  const len = acc[N];
  return {
    len,
    /** point at distance `d` from the source end (clamped to the path) @param {number} d */
    at(d) {
      const s = Math.min(len, Math.max(0, d));
      let i = 1;
      while (i < N && acc[i] < s) i++;
      const f = acc[i] > acc[i - 1] ? (s - acc[i - 1]) / (acc[i] - acc[i - 1]) : 0;
      return pt((i - 1 + f) / N);
    },
  };
}

/**
 * @typedef {{id: number, d: number, sign: string, born: number, die: number|null}} Particle
 * @typedef {{list: Particle[], nextId: number, nextSign: number, free: number}} Stream
 * `free`: px from the source end to the last entered particle — it keeps growing after that particle left the sink end,
 * so a ribbon shorter than its spacing is empty between two entries (a particle "only now and then", §4.5).
 */
/** @returns {Stream} */
export const newStream = () => ({ list: [], nextId: 1, nextSign: 0, free: 0 });

/** @param {Stream} s @param {number} d @param {number} now @returns {Particle} */
function add(s, d, now) {
  const p = { id: s.nextId++, d, sign: s.nextSign++ % 2 === 0 ? "+" : "\u2212", born: now, die: null };
  s.list.push(p);
  return p;
}

/** live particles (not fading out), source end first @param {Stream} s */
const alive = (s) => s.list.filter((p) => p.die === null).sort((a, b) => a.d - b.d);

/**
 * Fill a ribbon at the current spacing (no empty start).
 * @param {Stream} s @param {number} len @param {number} dens particles per px @param {number} now
 */
export function prefill(s, len, dens, now) {
  const gap = 1 / dens;
  const ds = [];
  for (let d = 0; d < len; d += gap) ds.push(d);
  // created sink end first: the creation order is the order they leave, so the signs alternate along the whole ribbon
  for (const d of ds.reverse()) add(s, d, now - FADE_MS);
}

/**
 * Advance one ribbon by `dtMs`: move at `spd` px/s, drop what reached the sink, let a new one in at the source when the free gap reaches
 * the spacing, then make the count follow the density (a particle in the middle of the largest gap / drop the one closing the smallest).
 * @param {Stream} s @param {number} dtMs @param {number} len @param {number} dens particles per px @param {number} spd px/s @param {number} now
 */
export function step(s, dtMs, len, dens, spd, now) {
  const mv = (spd * dtMs) / 1000;
  for (const p of s.list) p.d += mv;
  s.list = s.list.filter((p) => p.d <= len && (p.die === null || p.die > now));
  const gap = 1 / dens;
  let a = alive(s);
  let free = a.length ? a[0].d : s.free + mv;
  while (free >= gap) add(s, (free -= gap), now);
  a = alive(s);
  const want = len * dens;
  while (a.length > Math.ceil(want) && a.length > 1) {
    let k = 1;
    for (let i = 2; i < a.length; i++) if (a[i].d - a[i - 1].d < a[k].d - a[k - 1].d) k = i;
    a[k].die = now + FADE_MS;
    a = alive(s);
  }
  while (a.length < Math.floor(want)) {
    const edges = [0, ...a.map((p) => p.d), len];
    let k = 1;
    for (let i = 2; i < edges.length; i++) if (edges[i] - edges[i - 1] > edges[k] - edges[k - 1]) k = i;
    add(s, (edges[k] + edges[k - 1]) / 2, now);
    a = alive(s);
  }
  s.free = a.length ? a[0].d : free;
}

/** opacity of a particle: fades in/out over FADE_MS and over the last 8 px at both ends
 * @param {Particle} p @param {number} len @param {number} now */
export function opacity(p, len, now) {
  let o = Math.min(1, (now - p.born) / FADE_MS, p.d / EDGE_FADE_PX, (len - p.d) / EDGE_FADE_PX);
  if (p.die !== null) o = Math.min(o, (p.die - now) / FADE_MS);
  return Math.max(0, o);
}
