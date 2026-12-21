import { cp, mkdir, readFile, rm } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const manifest = JSON.parse(await readFile(resolve(root, ".openai/hosting.json"), "utf8"));
if (!manifest.project_id || manifest.d1 !== "DB" || manifest.static) throw Error("A Worker Site with D1 binding DB is required.");
await rm(resolve(root, "dist"), { recursive: true, force: true });
await mkdir(resolve(root, "dist/server"), { recursive: true });
await mkdir(resolve(root, "dist/.openai"), { recursive: true });
await cp(resolve(root, "worker/index.js"), resolve(root, "dist/server/index.js"));
await cp(resolve(root, ".openai/hosting.json"), resolve(root, "dist/.openai/hosting.json"));
await cp(resolve(root, "drizzle"), resolve(root, "dist/drizzle"), { recursive: true });
console.log("Built the single-module Worker, D1 migrations and hosting manifest.");
