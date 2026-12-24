// @vitest-environment node
import fc from "fast-check";
import { expect, it } from "vitest";
import { type Event, Reader, type Settle } from "./support/reader";
import type { Fate } from "./support/world";

const SOAK = process.env.LEXIFLUX_PLACE_SOAK === "1";
const RUNS = SOAK ? 20_000 : 500;

// 2 is the clone, or the phone again while there is none.
const device = fc.constantFrom(0, 0, 1, 2);
const tab = fc.nat(2);
const then = fc.constantFrom<Settle>("all", "all", 0, 1, 2);
const delay = fc.constantFrom(5, 300, 4_000, 9_000);

const fate: fc.Arbitrary<Fate> = fc.record(
  {
    kind: fc.constantFrom<Fate["kind"]>(
      "normal",
      "normal",
      "lost",
      "unanswered",
      "loginPage",
      "portalJson",
      "error500",
    ),
    up: fc.oneof(delay, fc.constantFrom(12_000, 25_000)),
    down: delay,
    again: fc.constantFrom(1, 3_000, 20_000),
  },
  { requiredKeys: ["kind", "up", "down"] },
);

const event: fc.Arbitrary<Event> = fc.oneof(
  { weight: 10, arbitrary: fc.record({ do: fc.constant("move" as const), device, tab, then }) },
  {
    weight: 5,
    arbitrary: fc.record({
      do: fc.constantFrom("jump" as const, "back" as const, "forward" as const),
      device,
      tab,
      then,
    }),
  },
  { weight: 1, arbitrary: fc.record({ do: fc.constant("scrollByCode" as const), device, tab }) },
  { weight: 2, arbitrary: fc.record({ do: fc.constant("openTab" as const), device }) },
  {
    weight: 2,
    arbitrary: fc.record({ do: fc.constant("openBook" as const), device, tab, book: fc.nat(1) }),
  },
  { weight: 2, arbitrary: fc.record({ do: fc.constant("closeTab" as const), device, tab }) },
  {
    weight: 3,
    arbitrary: fc.record({
      do: fc.constant("kill" as const),
      device,
      survives: fc.constantFrom("both" as const, "indexedDB" as const, "localStorage" as const),
      stale: fc.nat(3),
    }),
  },
  {
    weight: 5,
    arbitrary: fc.record({
      do: fc.constantFrom("offline" as const, "online" as const, "networkBack" as const),
      device,
    }),
  },
  {
    weight: 5,
    arbitrary: fc.record({
      do: fc.constant("fate" as const),
      device,
      of: fc.constantFrom("PUT" as const, "PUT" as const, "GET" as const),
      fate,
    }),
  },
  {
    weight: 2,
    arbitrary: fc.record({
      do: fc.constant("session" as const),
      device,
      user: fc.constantFrom(null, 1, 1, 2),
    }),
  },
  {
    weight: 1,
    arbitrary: fc.record({
      do: fc.constant("clock" as const),
      device,
      by: fc.constantFrom(-7_200_000, -30_000, 45_000, 7_200_000),
    }),
  },
  {
    weight: 1,
    arbitrary: fc.record({
      do: fc.constantFrom("visible" as const, "disconnect" as const),
      device,
      tab,
    }),
  },
  {
    weight: 2,
    arbitrary: fc.record({
      do: fc.constantFrom("backup" as const, "restore" as const, "clone" as const),
      device,
    }),
  },
  {
    weight: 1,
    arbitrary: fc.record({
      do: fc.constantFrom("localStorageFull" as const, "localStorageFree" as const),
      device,
    }),
  },
  {
    weight: 1,
    arbitrary: fc.record({
      do: fc.constantFrom(
        "recreateServer" as const,
        "saveServer" as const,
        "restoreServer" as const,
      ),
    }),
  },
  {
    weight: 5,
    arbitrary: fc.record({
      do: fc.constant("wait" as const),
      ms: fc.constantFrom(10, 1_000, 5_000, 40_000),
    }),
  },
);

/** Sequences that once broke the guarantee, or are too rare to wait for. */
const FIXED: [Event[]][] = [
  // The other device's place comes a second after the book is opened.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 40_000 },
      { do: "move", device: 1, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "closeTab", device: 0, tab: 0 },
      { do: "fate", device: 0, of: "GET", fate: { kind: "normal", up: 4_000, down: 5 } },
      { do: "openTab", device: 0 },
      { do: "wait", ms: 5_000 },
    ],
  ],
  // A tab with a dropped connection commits after a later move of another tab.
  [
    [
      { do: "openTab", device: 0 },
      { do: "openTab", device: 0 },
      { do: "disconnect", device: 0, tab: 0 },
      { do: "move", device: 0, tab: 0, then: 0 },
      { do: "move", device: 0, tab: 1, then: "all" },
      { do: "wait", ms: 10 },
      { do: "kill", device: 0, survives: "both", stale: 0 },
    ],
  ],
  // The restored phone's next move gets the very number the server already has.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "backup", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "restore", device: 0 },
      { do: "offline", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "networkBack", device: 0 },
      { do: "wait", ms: 40_000 },
    ],
  ],
  // The restored phone's next move gets a lower number than the server has.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "backup", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "restore", device: 0 },
      { do: "offline", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "networkBack", device: 0 },
      { do: "wait", ms: 40_000 },
    ],
  ],
  // The backup holds a move that was not sent yet, and the phone read on after it.
  [
    [
      { do: "offline", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "backup", device: 0 },
      { do: "networkBack", device: 0 },
      { do: "wait", ms: 40_000 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 40_000 },
      { do: "restore", device: 0 },
      { do: "openTab", device: 0 },
      { do: "wait", ms: 40_000 },
    ],
  ],
  // The reader turns the page before the server names another device's later place.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1000 },
      { do: "closeTab", device: 0, tab: 0 },
      { do: "wait", ms: 40000 },
      { do: "move", device: 1, tab: 0, then: "all" },
      { do: "wait", ms: 40000 },
      { do: "fate", device: 0, of: "GET", fate: { kind: "normal", up: 5, down: 4_000 } },
      { do: "openTab", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 5000 },
    ],
  ],
  // The restored phone's reader turns the page before the server names the phone's later place.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1000 },
      { do: "backup", device: 0 },
      { do: "wait", ms: 40000 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 40000 },
      { do: "restore", device: 0 },
      { do: "fate", device: 0, of: "GET", fate: { kind: "normal", up: 5, down: 4_000 } },
      { do: "openTab", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 5000 },
    ],
  ],
  // The same, and the first question fails.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1000 },
      { do: "backup", device: 0 },
      { do: "wait", ms: 40000 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 40000 },
      { do: "restore", device: 0 },
      { do: "fate", device: 0, of: "GET", fate: { kind: "error500", up: 5, down: 5 } },
      { do: "openTab", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 5000 },
    ],
  ],
  // Its reader reads on offline, past the number that the server has.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "backup", device: 0 },
      { do: "wait", ms: 40_000 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 40_000 },
      { do: "restore", device: 0 },
      { do: "offline", device: 0 },
      { do: "openTab", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "online", device: 0 },
      { do: "wait", ms: 5_000 },
    ],
  ],
  // The clock is set back between a loss and the reopening that shows it.
  [
    [
      { do: "move", device: 1, tab: 0, then: "all" },
      { do: "jump", device: 1, tab: 0, then: 2 },
      { do: "closeTab", device: 1, tab: 0 },
      { do: "clock", device: 1, by: -7_200_000 },
      { do: "jump", device: 0, tab: 0, then: "all" },
      { do: "kill", device: 1, survives: "indexedDB", stale: 0 },
      { do: "fate", device: 0, of: "PUT", fate: { kind: "normal", up: 12_000, down: 5 } },
    ],
  ],
  // The kill takes back a move made 10 ms after the last one kept.
  [
    [
      { do: "openBook", device: 0, tab: 0, book: 1 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "fate", device: 0, of: "PUT", fate: { kind: "normal", up: 5, down: 5 } },
      { do: "move", device: 0, tab: 0, then: 0 },
      { do: "closeTab", device: 0, tab: 0 },
      { do: "wait", ms: 10 },
      { do: "kill", device: 0, survives: "indexedDB", stale: 0 },
    ],
  ],
  // Forward repeats a place that the restored phone gets back from the server.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "backup", device: 0 },
      { do: "wait", ms: 40_000 },
      { do: "jump", device: 0, tab: 0, then: "all" },
      { do: "back", device: 0, tab: 0, then: "all" },
      { do: "jump", device: 1, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "forward", device: 0, tab: 0, then: "all" },
      { do: "kill", device: 0, survives: "both", stale: 0 },
      { do: "jump", device: 0, tab: 0, then: "all" },
      { do: "jump", device: 1, tab: 0, then: "all" },
      { do: "restore", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
    ],
  ],
  // Two phones set up from one backup, both in use.
  [
    [
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "wait", ms: 1_000 },
      { do: "clone", device: 0 },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 2, tab: 0, then: "all" },
      { do: "move", device: 0, tab: 0, then: "all" },
      { do: "move", device: 2, tab: 0, then: "all" },
      { do: "jump", device: 2, tab: 0, then: "all" },
      { do: "wait", ms: 40_000 },
    ],
  ],
];

const EVERYTHING = [
  ...["move", "jump", "back", "forward", "scrollByCode", "openTab", "openBook", "closeTab", "kill"],
  ...["offline", "online", "networkBack", "fate", "session", "clock", "visible", "disconnect"],
  ...[
    "localStorageFull",
    "localStorageFree",
    "backup",
    "restore",
    "clone",
    "recreateServer",
    "saveServer",
    "restoreServer",
    "wait",
  ],
  ...["normal", "lost", "unanswered", "loginPage", "portalJson", "error500"].flatMap((kind) => [
    `PUT ${kind}`,
    `GET ${kind}`,
  ]),
  ...["both", "indexedDB", "localStorage"].map((what) => `killed, survives: ${what}`),
  ...[
    "answer 401",
    "answer 409",
    "request delivered twice",
    "lower seq at the server",
    "same seq at the server",
    "unknown move at the server",
  ],
  ...[
    "uncommitted move at a kill",
    "device restored from a backup",
    "server recreated",
    "server restored",
  ],
  ...[
    "another device's place opened",
    "a newer place offered later",
    "later place offered",
    "an open tab sent by itself",
  ],
  "exact reading time at the server",
];

it(
  "never loses or silently replaces a reading place",
  async () => {
    const seen = new Map<string, number>();
    const see = (what: string, times = 1) => seen.set(what, (seen.get(what) ?? 0) + times);
    await fc.assert(
      fc.asyncProperty(
        fc.array(event, { minLength: 1, maxLength: 40, size: "max" }),
        async (events) => {
          const reader = new Reader();
          await reader.run(events);
          for (const { do: what } of events) see(what);
          for (const [what, times] of reader.world.seen) see(what, times);
        },
      ),
      { numRuns: RUNS, examples: FIXED },
    );
    expect(EVERYTHING.filter((what) => !seen.get(what))).toEqual([]);
    if (process.env.LEXIFLUX_PLACE_SEEN) console.log(Object.fromEntries(seen));
  },
  SOAK ? 3_600_000 : 120_000,
);
