// FM-F9-19 (T-757): every file the card loads changes URL with the release. The card script is served as `<root>/card.js?v=<version>`;
// every module it imports, the vendored `flow-view.js` → `flow-anim.js` and the adapter → texts imports included, and both stylesheets
// must resolve under `<root>/<version>/`. The test lays out a served tree with NO file next to the card script (only the versioned copy):
// an import that is not under the versioned path cannot resolve, so the card cannot evaluate.
import assert from "node:assert/strict";
import { cpSync, mkdtempSync, readdirSync, renameSync, rmSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const VERSION = "9.8.7";

function served() {
  const root = mkdtempSync(join(tmpdir(), "ec-served-"));
  const versioned = join(root, VERSION);
  mkdirSync(versioned);
  for (const name of readdirSync(HERE)) {
    if (name.startsWith("test-")) continue;
    cpSync(join(HERE, name), join(versioned, name), { recursive: true });
  }
  renameSync(join(versioned, "energy-compass-flow-card.js"), join(root, "energy-compass-flow-card.js"));
  return root;
}

class FakeNode {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.children = []; this.dataset = {}; this.style = { setProperty() {} }; this.classList = { toggle() {}, add() {}, remove() {} }; }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute() {}
  append(...kids) { this.children.push(...kids); }
  addEventListener() {}
}

test("every module and stylesheet of the card is requested under the versioned path", async () => {
  const links = [];
  globalThis.HTMLElement = class { attachShadow() { return new FakeNode("shadow"); } };
  globalThis.customElements = { defs: new Map(), get(n) { return this.defs.get(n); }, define(n, c) { this.defs.set(n, c); } };
  globalThis.document = { createElement: (tag) => { const n = new FakeNode(tag); if (tag === "link") links.push(n); return n; }, createElementNS: (ns, tag) => new FakeNode(tag) };
  globalThis.window = globalThis;
  const root = served();
  try {
    await import(`${pathToFileURL(join(root, "energy-compass-flow-card.js")).href}?v=${VERSION}`);
    const Card = customElements.get("energy-compass-flow-card");
    assert.ok(Card, "the card evaluated with nothing next to the script but the versioned tree");
    new Card();
    const hrefs = links.map((l) => l.attrs.href);
    assert.equal(hrefs.length, 2, "both stylesheets");
    for (const h of hrefs) assert.ok(h.includes(`/${VERSION}/`), `${h} is under /${VERSION}/`);
    assert.ok(hrefs.some((h) => h.endsWith(`/${VERSION}/flow/flow-view.css`)));
    assert.ok(hrefs.some((h) => h.endsWith(`/${VERSION}/energy-compass-flow-card.css`)));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
