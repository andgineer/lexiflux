import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const LIMIT_KB = 120;
const build = join(import.meta.dirname, "../../lexiflux/static/lexiflux/app");

// The service worker fetches the whole build on the first visit, so all of it counts.
const files = readdirSync(build, { recursive: true, withFileTypes: true })
  .filter((entry) => entry.isFile())
  .map((entry) => join(entry.parentPath, entry.name));
let total = 0;
for (const file of files) {
  const size = gzipSync(readFileSync(file)).length;
  total += size;
  console.log(`${(size / 1024).toFixed(1).padStart(7)} KB  ${file.slice(build.length + 1)}`);
}
console.log(`${(total / 1024).toFixed(1).padStart(7)} KB  first load, at most ${LIMIT_KB} KB`);
if (!files.length || total > LIMIT_KB * 1024) {
  console.error("The first load is over the limit.");
  process.exit(1);
}
