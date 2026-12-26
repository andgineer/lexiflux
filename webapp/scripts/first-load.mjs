import { readdirSync, readFileSync } from "node:fs";
import { basename, join } from "node:path";
import { gzipSync } from "node:zlib";

const STATIC_IMPORT = /(?:\bfrom|\bimport)\s*["']\.\/([^"']+)["']/g;

/**
 * Compressed sizes. The service worker fetches all that it saves on the first visit; `later` is what
 * it does not save. A file that a saved one cannot run without counts too, and is an error.
 */
export function firstLoad(build) {
  const names = readdirSync(build, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => join(entry.parentPath, entry.name).slice(build.length + 1))
    .sort();
  const text = (name) => readFileSync(join(build, name), "utf8");
  const worker = names.includes("sw.js") ? text("sw.js") : "";
  const page = names.includes("index.html") ? text("index.html") : "";
  const files = new Map();
  const later = new Map();
  for (const name of names) {
    const isLater = name.startsWith("assets/") && !worker.includes(name);
    (isLater ? later : files).set(name, gzipSync(readFileSync(join(build, name))).length);
  }
  for (const name of files.keys()) {
    if (!name.endsWith(".js") || name === "sw.js") continue;
    for (const [, imported] of text(name).matchAll(STATIC_IMPORT))
      if (later.has(`assets/${basename(imported)}`))
        throw new Error(`${name} needs ${imported}, which is not saved on the device`);
  }
  for (const name of later.keys())
    if (page.includes(name)) throw new Error(`The page needs ${name}, which is not saved on the device`);
  return { files, later };
}
