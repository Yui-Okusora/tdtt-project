/** Validate each precached asset by parsing the service-worker array literal. */
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve, dirname } from "node:path";
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const sw = readFileSync(resolve(root, "sw.js"), "utf8");
const declaration = sw.match(/const APP_FILES\s*=\s*\[[\s\S]*?\];/);
assert.ok(declaration, "APP_FILES array must exist");
const paths = Function(`${declaration[0]}; return APP_FILES;`)();
assert.ok(paths.length >= 65, "Unexpectedly empty precache manifest");
assert.equal(paths.some((item) => typeof item !== "string"), false, "Sparse or invalid precache entry");
assert.equal(new Set(paths).size, paths.length, "Duplicate precache file");
for (const path of paths) {
  assert.match(path, /^\.\//);
  if (path !== "./") assert.ok(existsSync(resolve(root, path)), `Missing precache file: ${path}`);
}
console.log(`PASS: ${paths.length} precache files exist and array has no holes`);
