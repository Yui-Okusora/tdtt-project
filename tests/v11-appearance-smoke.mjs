import assert from "node:assert/strict";
import fs from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const dir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
let stored = new Map();
globalThis.localStorage = {
  getItem: (k) => stored.get(k) ?? null,
  setItem: (k, v) => stored.set(k, String(v)),
};
const props = new Map();
const html = { dataset: {}, style: { setProperty: (k, v) => props.set(k, v) } };
const meta = { setAttribute: (k, v) => props.set(k, v) };
globalThis.document = {
  documentElement: html,
  querySelector: (selector) =>
    selector === 'meta[name="theme-color"]' ? meta : null,
  getElementById: () => null,
};

const { FONTS, PALETTES, getAppearance, setAppearance, initAppearance } =
  await import("../js/services/appearance.js");

let count = 0;
const test = (name, fn) => {
  fn();
  count++;
  console.log("PASS", name);
};

test("Locked to 1 Pink Rose palette and 1 Be Vietnam Pro font", () => {
  assert.equal(PALETTES.length, 1);
  assert.equal(PALETTES[0].id, "rose");
  assert.equal(FONTS.length, 1);
  assert.equal(FONTS[0].id, "be-vietnam-pro");
  assert.match(FONTS[0].body, /Be Vietnam Pro/);
  assert.match(FONTS[0].heading, /Be Vietnam Pro/);
  assert.match(FONTS[0].brand, /Be Vietnam Pro/);
});

test("Appearance always resolves to rose + be-vietnam-pro regardless of stored values", () => {
  stored.set(
    "poseximi-appearance-v1",
    JSON.stringify({ palette: "ocean", font: "sweet" }),
  );
  assert.deepEqual(getAppearance(), { palette: "rose", font: "be-vietnam-pro" });
  const applied = initAppearance();
  assert.deepEqual(applied, { palette: "rose", font: "be-vietnam-pro" });
  assert.equal(html.dataset.palette, "rose");
  assert.equal(html.dataset.font, "be-vietnam-pro");
  assert.equal(props.get("--accent"), "#8c2044");
  assert.match(props.get("--px-font-body"), /Be Vietnam Pro/);
  assert.match(props.get("--px-font-display"), /Be Vietnam Pro/);
});

test("setAppearance keeps Pink Rose and Be Vietnam Pro locked", () => {
  setAppearance({ palette: "ocean", font: "sweet" });
  assert.equal(html.dataset.palette, "rose");
  assert.equal(html.dataset.font, "be-vietnam-pro");
  assert.equal(props.get("--accent"), "#8c2044");
  assert.match(props.get("--px-font-body"), /Be Vietnam Pro/);
});

test("Appearance picker button is removed and Be Vietnam Pro is loaded in index.html", () => {
  const indexHtml = fs.readFileSync(resolve(dir, "index.html"), "utf8");
  assert.ok(!indexHtml.includes('id="appearanceBtn"'));
  assert.match(indexHtml, /family=Be\+Vietnam\+Pro/);
});

test("design-tokens.css and appearance.css use Be Vietnam Pro", () => {
  const tokensCss = fs.readFileSync(resolve(dir, "css/design-tokens.css"), "utf8");
  const appCss = fs.readFileSync(resolve(dir, "css/appearance.css"), "utf8");
  assert.match(tokensCss, /--px-font-body:\s*"Be Vietnam Pro"/);
  assert.match(tokensCss, /--px-font-display:\s*"Be Vietnam Pro"/);
  assert.match(appCss, /--font-body:\s*"Be Vietnam Pro"/);
});

console.log(`${count}/${count} locked appearance checks passed`);
