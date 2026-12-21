import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";

const root = new URL("../", import.meta.url);
const source = await readFile(new URL("worker/index.js", root));
const built = await readFile(new URL("dist/server/index.js", root));
assert.deepEqual(source, built, "Built Worker differs from source");
const { default: worker } = await import(new URL("dist/server/index.js", root));
assert.equal(typeof worker.fetch, "function");
const manifest = JSON.parse(await readFile(new URL("dist/.openai/hosting.json", root), "utf8"));
assert.equal(manifest.d1, "DB");
assert.ok(!manifest.static);
const response = await worker.fetch(new Request("https://example.test/health"), {});
assert.equal(response.status, 200);
assert.deepEqual(await response.json(), { status: "ok", service: "kogarasu-feedback" });
assert.ok((await readFile(new URL("dist/drizzle/0000_feedback.sql", root), "utf8")).includes("CREATE TABLE feedback"));
console.log(JSON.stringify({ worker: fileURLToPath(new URL("dist/server/index.js", root)), sha256: createHash("sha256").update(built).digest("hex"), validated: true }));
