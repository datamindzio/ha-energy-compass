// S-144 c1 (centring), c2 (icon position), c3 (the sentence is painted), c4 (the editor writes nothing), c5 (280 / 360 / 720 px, light and dark):
// the card in a REAL browser with the HA mock — the card script and its styles served as HA serves them, `hass` from s144-hass.mjs,
// `ha-card` / `ha-icon` as small stubs. No packages (this repo has no package.json): headless Chromium over `--remote-debugging-pipe`.
// Browser: $CHROME_BIN, else Chrome / Chromium on PATH or in /Applications, else Playwright's headless shell. None = the tests FAIL.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { homedir, tmpdir } from "node:os";
import { delimiter, dirname, extname, join, normalize } from "node:path";
import { after, before } from "node:test";
import { testNew as test } from "./s144-red.mjs";
import { fileURLToPath } from "node:url";
import { SCENES } from "./s144-hass.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));

// ---- the HA mock page -------------------------------------------------------------------------------------------------------------------------

const PAGE = `<!doctype html><html lang="pl"><head><meta charset="utf-8">
<style>body{margin:0;font-family:Roboto,"Noto Sans",Verdana,sans-serif}</style></head><body><div id="root"></div>
<script type="module">
import { SCENES, hassOf } from "/s144-hass.mjs";
const stub = (name, css) => customElements.define(name, class extends HTMLElement {
  constructor() { super(); this.attachShadow({ mode: "open" }).innerHTML = "<style>" + css + "</style><slot></slot>"; }
});
stub("ha-card", ":host{display:block;border-radius:12px;box-sizing:border-box}");
stub("ha-icon", ":host{display:inline-block;width:var(--mdc-icon-size,24px);height:var(--mdc-icon-size,24px);background:currentColor}");
stub("ha-form", ":host{display:block}");
stub("ha-entity-picker", ":host{display:block}");
stub("ha-alert", ":host{display:block}");
await import("/energy-compass-flow-card.js");
const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
const settle = async (root) => {
  await Promise.all([...root.querySelectorAll("link")].map((l) => (l.sheet ? null : new Promise((r, j) => { l.onload = r; l.onerror = j; }))));
  await frame(); await frame();
  await new Promise((r) => setTimeout(r, 1300)); // the view tweens numbers for 1 s
};
window.mount = async (scene, width, dark) => {
  const s = SCENES[scene];
  document.body.style.background = dark ? "#111111" : "#fafafa";
  const host = document.getElementById("root");
  host.style.width = width + "px";
  const card = document.createElement("energy-compass-flow-card");
  card.setConfig({ type: "custom:energy-compass-flow-card", devices: s.devices });
  card.hass = hassOf({ ...s.in, dark });
  host.replaceChildren(card);
  await settle(card.shadowRoot);
  return true;
};
window.editor = async (config) => {
  const before = JSON.stringify(config);
  const written = [];
  const ed = document.createElement("energy-compass-flow-card-editor");
  ed.addEventListener("config-changed", (e) => written.push(e.detail.config));
  ed.setConfig(config);
  ed.hass = hassOf({ pv: 1, grid: 0, battery: 0, load: 1, devices: [1, 2] });
  document.getElementById("root").replaceChildren(ed);
  await frame(); await frame();
  return { written, same: JSON.stringify(config) === before, devices: ed.querySelectorAll("ha-entity-picker").length };
};
window.ready = true;
</script></body></html>`;

const TYPES = { ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json" };
const server = createServer((req, res) => {
  const path = new URL(req.url, "http://x").pathname;
  if (path === "/") return res.writeHead(200, { "content-type": "text/html; charset=utf-8" }).end(PAGE);
  const file = join(HERE, normalize(path));
  if (!file.startsWith(HERE) || !existsSync(file)) return res.writeHead(404).end();
  res.writeHead(200, { "content-type": TYPES[extname(file)] ?? "application/octet-stream" }).end(readFileSync(file));
});

// ---- the browser ------------------------------------------------------------------------------------------------------------------------------

function findBrowser() {
  if (process.env.CHROME_BIN) return process.env.CHROME_BIN;
  const names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"];
  const fixed = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ...(process.env.PATH ?? "").split(delimiter).flatMap((d) => names.map((n) => join(d, n))),
  ];
  const found = fixed.find((p) => existsSync(p));
  if (found) return found;
  for (const cache of [join(homedir(), "Library/Caches/ms-playwright"), join(homedir(), ".cache/ms-playwright")]) {
    if (!existsSync(cache)) continue;
    const builds = readdirSync(cache).filter((d) => /^chromium_headless_shell-\d+$/.test(d)).sort((a, b) => Number(b.split("-")[1]) - Number(a.split("-")[1]));
    for (const build of builds) {
      for (const sub of readdirSync(join(cache, build))) {
        const bin = join(cache, build, sub, "chrome-headless-shell");
        if (existsSync(bin)) return bin;
      }
    }
  }
  return null;
}

let browser;
let profile;
let session;
let origin;
let nextId = 0;
const waiting = new Map();

const send = (method, params = {}, sessionId = session) =>
  new Promise((resolve, reject) => {
    const id = (nextId += 1);
    const timer = setTimeout(() => { waiting.delete(id); reject(new Error(`browser timeout: ${method}`)); }, 20000);
    waiting.set(id, (msg) => { clearTimeout(timer); return msg.error ? reject(new Error(`${method}: ${msg.error.message}`)) : resolve(msg.result); });
    browser.stdio[3].write(`${JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) })}\0`);
  });

async function evaluate(expression) {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
  return r.result.value;
}

async function open(width) {
  await send("Emulation.setDeviceMetricsOverride", { width, height: 1400, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: `${origin}/` });
  for (let i = 0; i < 100; i += 1) {
    if (await evaluate("window.ready === true").catch(() => false)) return;
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error("the HA mock page did not load the card");
}

before(async () => {
  const bin = findBrowser();
  assert.ok(bin, "no Chrome / Chromium found: set CHROME_BIN (the S-144 layout checks need a real browser)");
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  origin = `http://127.0.0.1:${server.address().port}`;
  profile = mkdtempSync(join(tmpdir(), "s144-chrome-"));
  const flags = ["--headless", "--remote-debugging-pipe", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars", `--user-data-dir=${profile}`, ...(process.env.CI ? ["--no-sandbox"] : [])];
  browser = spawn(bin, [...flags, "about:blank"], { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
  let buffer = "";
  browser.stdio[4].setEncoding("utf8");
  browser.stdio[4].on("data", (chunk) => {
    buffer += chunk;
    const parts = buffer.split("\0");
    buffer = parts.pop();
    for (const part of parts) {
      const msg = JSON.parse(part);
      waiting.get(msg.id)?.(msg);
      waiting.delete(msg.id);
    }
  });
  const { targetId } = await send("Target.createTarget", { url: "about:blank" }, null);
  session = (await send("Target.attachToTarget", { targetId, flatten: true }, null)).sessionId;
});

after(async () => {
  if (browser && browser.exitCode === null && browser.signalCode === null) {
    const exited = new Promise((r) => browser.once("exit", r));
    // Browser.close lets Chrome stop its child processes too (kill() reaches only the main one); SIGKILL if it hangs
    browser.stdio[3].on("error", () => {});
    browser.stdio[3].write(`${JSON.stringify({ id: (nextId += 1), method: "Browser.close" })}\0`);
    const timer = setTimeout(() => browser.kill("SIGKILL"), 10000);
    await exited;
    clearTimeout(timer);
  }
  server.close();
  // a child process still writing into the profile must not fail the suite over a leftover temp directory
  try {
    if (profile) rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  } catch (error) {
    console.warn(`temp browser profile not removed: ${error.message}`);
  }
});

// ---- measuring (runs in the page) -------------------------------------------------------------------------------------------------------------

function measure() {
  const card = document.querySelector("energy-compass-flow-card");
  const root = card.shadowRoot;
  const clean = (s) => (s ?? "").replace(/[\s\u00a0\u202f]+/g, " ").trim();
  const rect = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
  const textRects = (box) => {
    const out = [];
    const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (!clean(n.textContent)) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      const rs = [...range.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
      out.push({ text: clean(n.textContent), el: n.parentElement, rects: rs.map((r) => ({ l: r.left, t: r.top, r: r.right, b: r.bottom })) });
    }
    return out;
  };
  const rgba = (c) => {
    const n = (c.match(/[\d.]+/g) ?? []).map(Number);
    const scale = c.startsWith("color(") ? 255 : 1;
    return { rgb: n.slice(0, 3).map((v) => v * scale), a: n.length > 3 ? n[3] : 1 };
  };
  const background = (el) => {
    for (let e = el; e; e = e.parentElement ?? e.getRootNode().host) {
      const c = rgba(getComputedStyle(e).backgroundColor);
      if (c.a >= 0.99) return c.rgb;
    }
    return [255, 255, 255];
  };
  const lum = (rgb) => rgb.map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  const contrast = (el) => {
    const [a, b] = [lum(rgba(getComputedStyle(el).color).rgb), lum(background(el))];
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  };
  const boxes = [...root.querySelectorAll(".nd, .tile, .view [data-sep-node]")].map((box) => {
    const r = rect(box);
    const texts = textRects(box);
    const all = texts.flatMap((t) => t.rects);
    const top = Math.min(...all.map((t) => t.t));
    const bottom = Math.max(...all.map((t) => t.b));
    const icons = [...box.querySelectorAll("ha-icon")].map((i) => ({ icon: i.getAttribute("icon"), ...rect(i) }));
    return {
      node: box.getAttribute("data-node"),
      device: box.getAttribute("data-device"),
      sep: box.getAttribute("data-sep-node"),
      tile: box.classList.contains("tile"),
      main: box.closest(".dia") === root.querySelector(".dia"),
      r,
      words: texts.map((t) => t.text),
      texts: texts.map((t) => ({ text: t.text, rects: t.rects, contrast: contrast(t.el) })),
      above: top - r.t,
      below: r.b - bottom,
      outside: all.some((t) => t.l < r.l - 0.5 || t.r > r.r + 0.5 || t.t < r.t - 0.5 || t.b > r.b + 0.5),
      cut: box.scrollWidth > box.clientWidth + 1 || box.scrollHeight > box.clientHeight + 1,
      icons,
    };
  });
  const ecc = root.querySelector("ha-card");
  return {
    theme: ecc.getAttribute("data-theme"),
    card: rect(ecc),
    scroll: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - document.documentElement.clientWidth,
    cardScroll: ecc.scrollWidth - ecc.clientWidth,
    boxes,
    paragraphs: [...root.querySelectorAll(".view p")].map((p) => ({ text: clean(p.textContent).replace(/^◌ /, ""), r: rect(p) })),
  };
}

async function show(scene, width, dark = false) {
  await open(width);
  await evaluate(`window.mount(${JSON.stringify(scene)}, ${width}, ${dark})`);
  const m = await evaluate(`(${measure.toString()})()`);
  assert.ok(m.boxes.length >= 4, `the card drew its nodes / tiles (got ${m.boxes.length})`);
  return m;
}

const label = (b) => `${b.node ?? (b.device !== null ? `device ${b.device}` : b.tile ? "tile" : "box")} „${b.words.join(" ").slice(0, 40)}”`;
const SOURCES = ["pv", "battery_discharge", "grid_import"];
const middle = (col) => (Math.min(...col.map((b) => b.r.t)) + Math.max(...col.map((b) => b.r.b))) / 2;
const centred = (m) => m.boxes.filter((b) => Math.abs(b.above - b.below) > 2).map((b) => `${label(b)}: above ${b.above.toFixed(1)}, below ${b.below.toFixed(1)}`);

// ---- c1: centring (S-143 criteria 1 and 2) ----------------------------------------------------------------------------------------------------

for (const width of [360, 720]) {
  for (const [scene, separate] of [["sep0", 0], ["sep1", 1], ["sep6", 6]]) {
    test(`S144_c1_both_columns_share_one_centre_and_no_nodes_overlap_${scene}_${width}_px`, async () => {
      const m = await show(scene, width);
      const main = m.boxes.filter((b) => b.node !== null && b.main);
      const sources = main.filter((b) => SOURCES.includes(b.node));
      const sinks = main.filter((b) => !SOURCES.includes(b.node));
      assert.equal(sources.length, 3);
      assert.equal(sinks.length, 3 + separate, "home, battery, grid and the separate loads");
      const off = Math.abs(middle(sources) - middle(sinks));
      assert.ok(off <= 1, `middle of the sources column vs the sinks column: ${off.toFixed(1)} px`);
      for (const a of main) for (const b of main) {
        if (a === b) continue;
        assert.ok(!(a.r.l < b.r.r && b.r.l < a.r.r && a.r.t < b.r.b && b.r.t < a.r.b), `${label(a)} and ${label(b)} overlap`);
      }
    });
  }
}

for (const width of [280, 360, 720]) {
  for (const scene of ["sep0", "sep6", "home", "missing"]) {
    test(`S144_c1_the_content_of_every_node_is_centred_vertically_${scene}_${width}_px`, async () => {
      const m = await show(scene, width);
      // the compact list of separate loads is rows, not boxes: S-143 criterion 2 is about nodes and tiles
      const boxed = { ...m, boxes: m.boxes.filter((b) => b.node !== null || b.device !== null || b.tile) };
      assert.deepEqual(centred(boxed), []);
    });
  }
}

// ---- c2: the icon stays beside the name or the power ------------------------------------------------------------------------------------------

for (const width of [360, 720]) {
  test(`S144_c2_the_chosen_icon_is_painted_in_its_node_on_the_line_of_the_name_or_the_power_${width}_px`, async () => {
    const m = await show("home", width);
    for (const [icon, name, power] of [["mdi:heat-pump", "Pompa ciepła", "1,2 kW"], ["mdi:ev-station", "Ładowarka EV", "7,0 kW"]]) {
      const holders = m.boxes.filter((b) => b.icons.some((i) => i.icon === icon));
      assert.equal(holders.length, 1, `one box with ${icon}`);
      const box = holders[0];
      const i = box.icons.find((x) => x.icon === icon);
      assert.ok(i.w > 0 && i.h > 0, "painted");
      assert.ok(i.l >= box.r.l - 0.5 && i.r <= box.r.r + 0.5 && i.t >= box.r.t - 0.5 && i.b <= box.r.b + 0.5, `${icon} inside its box`);
      assert.ok(box.words.includes(name) && box.words.includes(power), `${icon}: ${name} ${power} in ${JSON.stringify(box.words)}`);
      const line = box.texts.filter((t) => t.text === name || t.text === power).flatMap((t) => t.rects);
      assert.ok(line.some((t) => i.t < t.b && t.t < i.b), `${icon} stands on the line of „${name}” or „${power}”`);
    }
  });
}

// ---- c3 + c5: 280 / 360 / 720 px, light and dark ----------------------------------------------------------------------------------------------

for (const dark of [false, true]) {
  for (const width of [280, 360, 720]) {
    const theme = dark ? "dark" : "light";
    for (const scene of ["sep6", "home", "missing"]) {
      test(`S144_c5_${scene}_is_readable_without_horizontal_scroll_at_${width}_px_${theme}`, async () => {
        const m = await show(scene, width, dark);
        assert.equal(m.theme, theme);
        assert.ok(m.scroll <= 0, `the page scrolls horizontally by ${m.scroll} px`);
        assert.ok(m.cardScroll <= 0, `the card scrolls horizontally by ${m.cardScroll} px`);
        for (const b of m.boxes) {
          assert.ok(!b.cut && !b.outside, `${label(b)} is clipped`);
          assert.ok(b.r.l >= m.card.l - 0.5 && b.r.r <= m.card.r + 0.5, `${label(b)} leaves the card`);
          for (const t of b.texts) {
            assert.ok(t.rects.length > 0, `${label(b)}: „${t.text}” is painted`);
            assert.ok(t.contrast >= 4.5, `${label(b)}: „${t.text}” contrast ${t.contrast.toFixed(2)}`);
          }
        }
        const words = m.boxes.flatMap((b) => b.words);
        assert.deepEqual(words.filter((w) => /niepełne|źródło|\d{4,} W/.test(w)), [], "name and power only (S-143)");
        const names = SCENES[scene].devices.map((d) => d.name);
        const text = words.join(" ");
        if (width >= 300) for (const n of names) assert.ok(text.includes(n), `„${n}” is shown`);
        if (width < 300) {
          const tiles = m.boxes.filter((b) => b.tile);
          assert.deepEqual(tiles.map((b) => b.words[0]), ["PV", "Dom", "Sieć", "Bateria"], "compact variant");
          for (const b of tiles) assert.ok(b.words.length >= 2, `${label(b)}: name and power`);
          assert.ok(tiles[3].words.includes(scene === "missing" ? "—" : "64 %"), "the battery tile has its %");
        }
      });
    }
    for (const [scene, sentence] of [["outside_home", "Dom i Sieć nie obejmują: Sauna — brak danych."], ["outside_separate", "Sieć nie obejmuje: Ładowarka EV — brak danych."]]) {
      test(`S144_c3_${scene}_the_sentence_is_painted_outside_the_nodes_at_${width}_px_${theme}`, async () => {
        const m = await show(scene, width, dark);
        assert.deepEqual(m.paragraphs.map((p) => p.text), [sentence]);
        const [p] = m.paragraphs;
        assert.ok(p.r.w > 0 && p.r.h > 0 && p.r.l >= m.card.l && p.r.r <= m.card.r + 0.5, "painted inside the card");
        for (const b of m.boxes) assert.ok(!(p.r.l < b.r.r && b.r.l < p.r.r && p.r.t < b.r.b && b.r.t < p.r.b), `the sentence lies on ${label(b)}`);
        assert.ok(!m.boxes.some((b) => b.words.includes("niepełne")), "no node says „niepełne”");
      });
    }
  }
}

// ---- c4: opening the editor on an old card writes nothing -------------------------------------------------------------------------------------

test("S144_c4_opening_the_editor_on_a_card_configured_before_leaves_its_config_identical", async () => {
  await open(720);
  const config = { type: "custom:energy-compass-flow-card", title: "Dom", theme: "dark", devices: [{ entity: "sensor.device_0_power" }, { entity: "sensor.device_1_power", name: "Piec", icon: "mdi:fire", kind: "excluded" }] };
  const out = await evaluate(`window.editor(${JSON.stringify(config)})`);
  assert.ok(out.devices >= 2, "the editor drew the device rows");
  assert.deepEqual(out.written, [], "no config-changed without a user action");
  assert.ok(out.same, "the config object is not rewritten");
});
