import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { firstLoad } from "../scripts/first-load.mjs";

let build: string;

beforeEach(() => {
  build = mkdtempSync(join(tmpdir(), "first-load-"));
  mkdirSync(join(build, "assets"));
});

afterEach(() => rmSync(build, { recursive: true }));

function make(files: Record<string, string>): void {
  const usual = {
    "index.html": '<script src="/static/assets/index-1.js"></script>',
    "sw.js": "save('assets/index-1.js')",
    "assets/index-1.js": 'const later = () => import("./settings-1.js")',
    "assets/settings-1.js": "export const a = 1",
  };
  for (const [name, text] of Object.entries({ ...usual, ...files }))
    writeFileSync(join(build, name), text);
}

const names = () => {
  const { files, later } = firstLoad(build);
  return [[...files.keys()], [...later.keys()]];
};

it("counts all but what the worker does not save", () => {
  make({});
  expect(names()).toEqual([["assets/index-1.js", "index.html", "sw.js"], ["assets/settings-1.js"]]);
});

it("counts a screen that the worker saves", () => {
  make({ "sw.js": "save('assets/index-1.js', 'assets/settings-1.js')" });
  expect(names()[1]).toEqual([]);
});

it.each(['import{a}from"./settings-1.js"', 'import "./settings-1.js"', 'export * from "./settings-1.js"'])(
  "a saved file that needs one that is not: %s",
  (code) => {
    make({ "assets/index-1.js": code });
    expect(() => firstLoad(build)).toThrow("not saved");
  },
);

it("a page that needs a file that is not saved", () => {
  make({ "index.html": '<link href="/static/assets/settings-1.js">' });
  expect(() => firstLoad(build)).toThrow("not saved");
});
