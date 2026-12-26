// Writes public/features.json: the feature ids of this build (src/lib/features.ts). The desk reads it at start-up to
// note when each new feature went live (backend app/services/deploy_log.py). Runs before `next build`.
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const src = readFileSync(join(root, "src/lib/features.ts"), "utf8");
const ids = [...new Set([...src.matchAll(/\{\s*id:\s*"([^"]+)",\s*area:/g)].map((m) => m[1]))];
writeFileSync(join(root, "public/features.json"), JSON.stringify({ ids }) + "\n");
console.log(`features.json: ${ids.length} feature ids`);
