/** Static syntax + import graph audit for Debian/npm release. */
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const files = [];
function walk(dir) {
  for (const item of readdirSync(dir, { withFileTypes: true })) {
    if (["node_modules", ".git", ".venv", "__pycache__"].includes(item.name)) continue;
    const path = join(dir, item.name);
    if (item.isDirectory()) walk(path);
    else if ([".js", ".mjs"].includes(extname(item.name))) files.push(path);
  }
}
walk(root);
let imports = 0;
for (const file of files) {
  execFileSync(process.execPath, ["--check", file], { stdio: "pipe" });
  const src = readFileSync(file, "utf8");
  for (const match of src.matchAll(/(?:import\s*(?:[^;]*?\s+from\s+)?|import\s*\(|export\s+[^;]*?\s+from\s+)["'](\.{1,2}\/[^"']+)["']/g)) {
    imports++;
    const child = resolve(dirname(file), match[1]);
    assert.ok(existsSync(child) || existsSync(child + ".js") || existsSync(child + ".mjs"),
      `Unresolved import: ${file} -> ${match[1]}`);
  }
}
const lock = JSON.parse(readFileSync(join(root, "package-lock.json"), "utf8"));
const packageJson = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
assert.equal(lock.packages[""].version, packageJson.version, "Lockfile version mismatch");
assert.match(readFileSync(join(root, "js/services/auth.js"), "utf8"), /login.*?request\("login",\s*\{\s*body:/s);
assert.match(readFileSync(join(root, "backend/request-guards.mjs"), "utf8"), /"\/api\/v1\/pose-candidates": "POST"/);
console.log(`PASS: ${files.length} JavaScript files, ${imports} relative imports; auth method contract; lockfile`);
