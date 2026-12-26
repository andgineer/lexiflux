import { join } from "node:path";
import { firstLoad } from "./first-load.mjs";

const LIMIT_KB = 120;
const build = join(import.meta.dirname, "../../lexiflux/static/lexiflux/app");

const { files, later } = firstLoad(build);
const show = (size, text) => console.log(`${(size / 1024).toFixed(1).padStart(7)} KB  ${text}`);
let total = 0;
for (const [name, size] of files) {
  total += size;
  show(size, name);
}
for (const [name, size] of later) show(size, `${name}  not in the first load`);
show(total, `first load, at most ${LIMIT_KB} KB`);
if (!files.size || total > LIMIT_KB * 1024) {
  console.error("The first load is over the limit.");
  process.exit(1);
}
