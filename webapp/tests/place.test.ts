// @vitest-environment node
import { IDBFactory } from "fake-indexeddb";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PlacesDb } from "../src/places/db";
import type { PlaceEnv } from "../src/places/env";
import { type Place, Places } from "../src/places/place";
import { parseRecord } from "../src/places/record";
import { type Device, nextTask, type Tab, World } from "./support/world";

const BOOK = "alice";
const USER = 1;
const at = (page: number, word = 0): Place => ({ page, word, scroll: 0 });

let world: World;
let phone: Device;
let computer: Device;

beforeEach(() => {
  world = new World();
  phone = world.addDevice("phone");
  computer = world.addDevice("computer");
});

async function openBook(device: Device, book = BOOK) {
  const tab = device.openTab(USER);
  return { tab, opening: await world.until(tab.places.open(book)) };
}

async function reopenOffline(device: Device): Promise<Place | null> {
  device.online = false;
  return (await openBook(device)).opening.place;
}

const row = (device: Device) =>
  world.server.rowsOf(USER, BOOK).find((stored) => stored.device === device.id);
const pageOf = (device: Device) => row(device)?.page;

/** The pages of every row with this device's name, the newest first. */
const pagesOf = ({ name }: Device, book = BOOK) =>
  world.server
    .rowsOf(USER, book)
    .filter((stored) => stored.device_name === name)
    .sort((a, b) => b.readAt - a.readAt)
    .map(({ page }) => page);

const backupOf = ({ storage, disk }: Device) => ({
  storage: new Map(storage),
  disk: disk.clone(),
});

/** Reads on for a second at each page. */
async function read(tab: Tab, ...pages: number[]) {
  for (const page of pages) {
    await move(tab, at(page));
    await world.advance(1_000);
  }
}

function die(device: Device) {
  for (const tab of device.tabs) tab.die();
}

async function move(tab: Tab, place: Place) {
  await world.until(tab.places.move(BOOK, place));
}

/** What another tab writes to localStorage shows only after a while, as in browsers. */
function showOtherTabsLate(ms: number) {
  const env = world.env.bind(world);
  const views = new Map<Tab, Map<string, string>>();
  world.env = (tab) => {
    const own = env(tab);
    const view = new Map(tab.device.storage);
    views.set(tab, view);
    const setItem = (key: string, value: string) => {
      own.localStorage?.setItem(key, value);
      for (const [other, seen] of views) {
        if (other === tab) seen.set(key, value);
        else world.at(ms, () => seen.set(key, value));
      }
    };
    const getItem = (key: string) => view.get(key) ?? null;
    return { ...own, localStorage: { length: 0, key: () => null, getItem, setItem } };
  };
}

describe("on the device", () => {
  it("a move survives a tab closed at once", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    void tab.places.move(BOOK, at(3, 7));
    tab.die();
    await world.settle();
    expect(phone.disk.committed.has(JSON.stringify(["places", [USER, BOOK]]))).toBe(false);
    expect(await reopenOffline(phone)).toEqual(at(3, 7));
  });

  it("a stored move survives a killed browser that lost localStorage", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    expect(await world.until(tab.places.move(BOOK, at(3, 7)))).toBe(true);
    die(phone);
    phone.storage = new Map();
    expect(await reopenOffline(phone)).toEqual(at(3, 7));
  });

  it("the device keeps its id when either copy is lost", async () => {
    await openBook(phone);
    const { id } = phone;
    die(phone);
    phone.storage = new Map();
    await openBook(phone);
    expect(phone.storage.get("lexiflux-device")).toBe(id);
    die(phone);
    phone.disk = new (phone.disk.constructor as new () => Device["disk"])();
    await openBook(phone);
    expect(phone.id).toBe(id);
  });

  it("the later move wins, whichever of two tabs made it", async () => {
    phone.online = false;
    const { tab: first } = await openBook(phone);
    const { tab: second } = await openBook(phone);
    await move(first, at(2));
    await move(first, at(3));
    await move(second, at(9));
    die(phone);
    expect(await reopenOffline(phone)).toEqual(at(9));
  });

  it("a tab whose connection was dropped does not overtake a later move of another tab", async () => {
    phone.online = false;
    const { tab: first } = await openBook(phone);
    const { tab: second } = await openBook(phone);
    for (const db of first.connections) db.close();
    void first.places.move(BOOK, at(2));
    await move(second, at(9));
    await world.settle();
    die(phone);
    expect(await reopenOffline(phone)).toEqual(at(9));
  });

  it("the later move wins without localStorage too", async () => {
    phone.online = false;
    phone.storage.set = () => {
      throw new Error("refused");
    };
    const { tab: first } = await openBook(phone);
    const { tab: second } = await openBook(phone);
    await move(first, at(2));
    await move(first, at(3));
    await move(second, at(9));
    die(phone);
    expect(await reopenOffline(phone)).toEqual(at(9));
  });

  it.each(["{", "null", '{"seq":99,"page":1}', JSON.stringify({ v: 1, seq: "99" })])(
    "an unreadable copy %s counts as absent and is repaired",
    async (damaged) => {
      phone.online = false;
      const { tab } = await openBook(phone);
      await move(tab, at(5, 5));
      die(phone);
      const key = `lexiflux-place:${USER}:${BOOK}`;
      const good = phone.storage.get(key);
      phone.storage.set(key, damaged);
      expect(await reopenOffline(phone)).toEqual(at(5, 5));
      expect(phone.storage.get(key)).toBe(good);
    },
  );

  it("a book never read has no place, not page 1", async () => {
    const { opening } = await openBook(phone);
    expect(opening).toMatchObject({ place: null, own: null, from: null });
    expect(world.server.rows.size).toBe(0);
  });

  it("opening a book changes neither the place nor its number", async () => {
    const { tab } = await openBook(phone);
    await move(tab, at(4, 2));
    await world.advance(1_000);
    const before = row(phone);
    die(phone);
    await world.advance(60_000);
    await openBook(phone);
    await world.advance(60_000);
    expect(row(phone)).toBe(before);
  });

  it("another user of the device never sees the place, and it is kept", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    await move(tab, at(4));
    const other = phone.openTab(2);
    expect((await world.until(other.places.open(BOOK))).place).toBeNull();
    expect(await reopenOffline(phone)).toEqual(at(4));
  });
});

describe("Back and Forward", () => {
  it("a jump keeps the exact place it left", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    await move(tab, at(2, 10));
    await world.until(tab.places.jump(BOOK, at(2, 14), at(30)));
    expect(tab.places.backTarget(BOOK)).toEqual(at(2, 14));
    die(phone);

    const { tab: later } = await openBook(phone);
    expect(later.places.backTarget(BOOK)).toEqual(at(2, 14));
    await world.until(later.places.back(BOOK, at(30, 5)));
    expect(later.places.forwardTarget(BOOK)).toEqual(at(30, 5));
    expect(await reopenOffline(phone)).toEqual(at(2, 14));
  });

  it("keeps 100 entries and drops the oldest", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    for (let page = 1; page <= 120; page++) {
      await world.until(tab.places.jump(BOOK, at(page), at(page + 1)));
    }
    let entries = 1;
    while (tab.places.backTarget(BOOK)) {
      await world.until(tab.places.back(BOOK, at(500)));
      entries++;
    }
    expect(entries).toBe(100);
  });

  it("this device's place stays in Back when another device's was opened", async () => {
    const { tab } = await openBook(phone);
    await move(tab, at(12, 3));
    await world.advance(5_000);
    die(phone);
    await move((await openBook(computer)).tab, at(50, 1));
    await world.advance(5_000);

    const { tab: again, opening } = await openBook(phone);
    expect(opening).toMatchObject({
      place: at(50, 1),
      own: at(12, 3),
      from: { deviceName: "computer" },
    });
    await move(again, at(51));
    expect(again.places.backTarget(BOOK)).toEqual(at(12, 3));
  });
});

describe("sending", () => {
  it.each(["loginPage", "portalJson", "error500", "lost"] as const)(
    "after the answer %s the place stays unsent and is sent again by itself",
    async (kind) => {
      const { tab } = await openBook(phone);
      for (let i = 0; i < 4; i++) phone.putFates.push({ kind, up: 5, down: 5 });
      await move(tab, at(6));
      await world.advance(100);
      expect(tab.places.isUnsent(BOOK)).toBe(true);
      expect(row(phone)).toBeUndefined();
      await world.advance(40_000);
      expect(pageOf(phone)).toBe(6);
      expect(tab.places.isUnsent(BOOK)).toBe(false);
    },
  );

  it("an expired login keeps the place until the next sign in", async () => {
    const { tab } = await openBook(phone);
    phone.session = null;
    await move(tab, at(6));
    await world.advance(300_000);
    expect(tab.places.isUnsent(BOOK)).toBe(true);
    phone.session = USER;
    await world.advance(31_000);
    expect(pageOf(phone)).toBe(6);
  });

  it("retries after 2, 4, 8, 16 and then every 30 s", async () => {
    const { tab } = await openBook(phone);
    phone.session = null;
    const started = world.now;
    const sent: number[] = [];
    const handle = world.server.handle.bind(world.server);
    world.server.handle = (request) => {
      sent.push(Math.round((world.now - started) / 1_000));
      return handle(request);
    };
    await move(tab, at(6));
    await world.advance(100_000);
    expect(sent).toEqual([0, 2, 6, 14, 30, 60, 90]);
  });

  it("gives up waiting after 10 s", async () => {
    const { tab } = await openBook(phone);
    phone.putFates.push({ kind: "lost", up: 3_600_000, down: 0 });
    await move(tab, at(6));
    await world.advance(13_000);
    expect(pageOf(phone)).toBe(6);
  });

  it("a connection back during a hanging request is used as soon as that one is given up", async () => {
    const { tab } = await openBook(phone);
    phone.putFates.push({ kind: "lost", up: 3_600_000, down: 0 });
    await move(tab, at(6));
    await world.advance(5_000);
    tab.wake();
    await world.advance(5_100);
    expect(pageOf(phone)).toBe(6);
  });

  it("only the newest place follows one in flight", async () => {
    const { tab } = await openBook(phone);
    const requests = world.requests;
    phone.putFates.push({ kind: "normal", up: 1_000, down: 1_000 });
    for (const page of [2, 3, 4, 5]) await move(tab, at(page));
    await world.advance(5_000);
    expect(pageOf(phone)).toBe(5);
    expect(world.requests - requests).toBe(2);
  });

  it("an older send that arrives after a newer one changes nothing", async () => {
    const { tab } = await openBook(phone);
    phone.putFates.push({ kind: "normal", up: 25_000, down: 5 });
    await move(tab, at(3, 210));
    await move(tab, at(3, 414));
    await world.advance(60_000);
    expect(row(phone)).toMatchObject(at(3, 414));
  });

  it("the app start sends the unsent places of every book", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    await move(tab, at(7));
    await openBook(phone, "genius").then(({ tab: other }) =>
      world.until(other.places.move("genius", at(8))),
    );
    die(phone);
    phone.online = true;
    phone.openTab(USER);
    await world.advance(100);
    expect(pageOf(phone)).toBe(7);
    expect(world.server.rowsOf(USER, "genius")[0].page).toBe(8);
  });

  it("the app start sends a book whose only copy is in localStorage", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    void tab.places.move(BOOK, at(7));
    tab.die();
    await world.settle();
    expect(phone.disk.committed.has(JSON.stringify(["places", [USER, BOOK]]))).toBe(false);
    phone.online = true;
    phone.openTab(USER);
    await world.advance(100);
    expect(pagesOf(phone)).toEqual([7]);
  });

  it("the connection's return sends at once", async () => {
    phone.online = false;
    const { tab } = await openBook(phone);
    await move(tab, at(7));
    await world.advance(200_000);
    phone.online = true;
    tab.wake();
    await world.advance(100);
    expect(pageOf(phone)).toBe(7);
  });

  it("a page that closes sends without waiting for the storage", async () => {
    const { tab } = await openBook(phone);
    void tab.places.move(BOOK, at(7));
    tab.places.leave();
    tab.die();
    await world.advance(100);
    expect(pageOf(phone)).toBe(7);
  });

  it("a server whose database was recreated gets the place again", async () => {
    const { tab } = await openBook(phone);
    await move(tab, at(7));
    await world.advance(1_000);
    world.server.rows.clear();
    die(phone);
    await openBook(phone);
    await world.advance(1_000);
    expect(pageOf(phone)).toBe(7);
  });

  it("150 moves offline and a late answer about an older one leave it one device", async () => {
    const { tab } = await openBook(phone);
    await read(tab, 2);
    phone.getFates.push({ kind: "normal", up: 5, down: 9_000 });
    const listed = tab.places.devices(BOOK);
    await world.advance(100);
    await read(tab, 3, 4);
    await world.until(listed);
    await world.advance(1_000);
    expect(pagesOf(phone)).toEqual([4]);

    phone.online = false;
    await read(tab, ...Array.from({ length: 150 }, (_, i) => i + 5));
    phone.online = true;
    await world.advance(31_000);
    expect(pagesOf(phone)).toEqual([154]);
  });

  const pages = (count: number, from = 1) => Array.from({ length: count }, (_, i) => i + from);

  it.each([20, 150])(
    "after %i pages read online a late opening answer leaves it one device",
    async (count) => {
      await read((await openBook(phone)).tab, ...pages(count));
      die(phone);
      phone.getFates.push({ kind: "normal", up: 5, down: 3_000 });
      const { tab } = await openBook(phone);
      await read(tab, 201, 202);
      await world.advance(10_000);
      expect(pagesOf(phone)).toEqual([202]);
    },
  );

  it("a server restored from a backup 10 pages old gets the place again, on one device", async () => {
    const { tab } = await openBook(phone);
    await read(tab, ...pages(150));
    const backup = new Map(world.server.rows);
    await read(tab, ...pages(10, 151));
    world.server.rows = backup;
    await read(tab, 161);
    await world.advance(10_000);
    expect(pagesOf(phone)).toEqual([161]);
  });

  it("a page that closes writes its move's id down before it sends the move", async () => {
    const { tab } = await openBook(phone);
    await read(tab, 2);
    void tab.places.move(BOOK, at(7));
    tab.places.leave();
    tab.die();
    await world.advance(100);
    const { tab: later } = await openBook(phone);
    await read(later, 8);
    expect(pagesOf(phone)).toEqual([8]);
  });

  it("a closing page sends with keepalive, which outlives it", async () => {
    const env = world.env.bind(world);
    const puts: (boolean | undefined)[] = [];
    world.env = (tab) => {
      const own = env(tab);
      const fetch: PlaceEnv["fetch"] = (url, init) => {
        if (init?.method === "PUT") puts.push(init.keepalive);
        return own.fetch(url, init);
      };
      return { ...own, fetch };
    };
    const { tab } = await openBook(phone);
    void tab.places.move(BOOK, at(7));
    tab.places.leave();
    tab.die();
    await world.advance(100);
    expect(puts).toEqual([true]);
    expect(pagesOf(phone)).toEqual([7]);
  });

  it("a move with the number of one that a closed tab sent is not taken for sent", async () => {
    showOtherTabsLate(20);
    const { tab: closed } = await openBook(phone);
    const { tab } = await openBook(phone);
    void closed.places.move(BOOK, at(2));
    closed.places.leave();
    closed.die();
    void tab.places.move(BOOK, at(3));
    await world.advance(5_000);
    expect(pagesOf(phone)).toEqual([3]);
    expect(tab.places.isUnsent(BOOK)).toBe(false);
  });

  it("a move sent by a hidden page and then renumbered stays one device", async () => {
    phone.full = true;
    const { tab: first } = await openBook(phone);
    const { tab: second } = await openBook(phone);
    void first.places.move(BOOK, at(2));
    void second.places.move(BOOK, at(3));
    second.places.leave();
    await world.advance(5_000);
    expect(pagesOf(phone)).toEqual([3]);
    await read(second, 4);
    expect(pagesOf(phone)).toEqual([4]);
  });

  it("two moves that two tabs gave the same number stay one device", async () => {
    phone.full = true;
    const { tab: first } = await openBook(phone);
    const { tab: second } = await openBook(phone);
    void first.places.move(BOOK, at(2));
    void second.places.move(BOOK, at(3));
    await world.advance(1_000);
    await read(first, 4);
    await read(second, 5);
    expect(pagesOf(phone)).toEqual([5]);
  });

  it.each([1, 2, 3])(
    "a tab that moved %i times before it saw another tab's sent move stays one device",
    async (times) => {
      // Browsers show another tab's write to localStorage late.
      phone.full = true;
      const { tab: first } = await openBook(phone);
      const { tab: second } = await openBook(phone);
      await read(first, 2);
      for (let i = 0; i < times; i++) void second.places.move(BOOK, at(5 + i));
      await world.advance(5_000);
      expect(pagesOf(phone)).toEqual([4 + times]);
    },
  );
});

describe("several devices", () => {
  it("each keeps its own place, and the newest opens", async () => {
    await move((await openBook(phone)).tab, at(10));
    await world.advance(60_000);
    await move((await openBook(computer)).tab, at(20));
    await world.advance(60_000);
    expect([pageOf(phone), pageOf(computer)]).toEqual([10, 20]);

    const { tab, opening } = await openBook(phone);
    expect(opening.place).toEqual(at(20));
    const listed = await world.until(tab.places.devices(BOOK));
    expect(listed.map(({ deviceName, page }) => [deviceName, page])).toEqual([
      ["computer", 20],
      ["phone", 10],
    ]);
    expect(listed.map((place) => tab.places.isOwn(BOOK, place))).toEqual([false, true]);
  });

  it.each([-7_200_000, 7_200_000])(
    "a clock %i ms off does not change which place is the newest",
    async (off) => {
      phone.clock = off;
      await move((await openBook(phone)).tab, at(10));
      await world.advance(60_000);
      await move((await openBook(computer)).tab, at(20));
      await world.advance(60_000);
      expect((await openBook(phone)).opening.place).toEqual(at(20));
      expect(world.server.locations.get(`${USER}:${BOOK}`)?.page).toBe(20);
    },
  );

  it("an unsent place read later opens rather than the server's", async () => {
    await move((await openBook(computer)).tab, at(20));
    await world.advance(60_000);
    const { tab } = await openBook(phone);
    phone.session = null;
    await move(tab, at(21));
    phone.session = USER;
    die(phone);
    expect((await openBook(phone)).opening).toMatchObject({ place: at(21), from: null });
  });

  it("a server slower than a second only offers its newer place", async () => {
    await move((await openBook(phone)).tab, at(10));
    await world.advance(60_000);
    die(phone);
    await move((await openBook(computer)).tab, at(20));
    await world.advance(1_000);
    phone.getFates.push({ kind: "normal", up: 3_000, down: 0 });
    const asked = world.now;
    const { opening } = await openBook(phone);
    expect(world.now - asked).toBe(1_000);
    expect(opening).toMatchObject({ place: at(10), from: null });
    expect(await world.until(opening.offer)).toMatchObject({ ...at(20), deviceName: "computer" });
    expect(pageOf(phone)).toBe(10);
  });
});

describe("an old copy of this device", () => {
  /** The phone is back at page 10; the server has its page 50. */
  async function restored({ sent = true, lost = [20, 50] } = {}) {
    phone.online = sent;
    const { tab } = await openBook(phone);
    await read(tab, 10);
    const backup = backupOf(phone);
    phone.online = true;
    await read(tab, ...lost);
    die(phone);
    await world.advance(3_600_000);
    Object.assign(phone, backup);
  }

  it.each([
    ["sent", true],
    ["not sent", false],
  ])("opens the later place from the server, its own move %s", async (_, sent) => {
    await restored({ sent });
    const { tab, opening } = await openBook(phone);
    expect(opening).toMatchObject({
      place: at(50),
      own: at(10),
      from: { ...at(50), deviceName: "phone" },
    });
    await world.advance(1_000);
    expect(tab.places.isUnsent(BOOK)).toBe(false);
    expect(pagesOf(phone)).toEqual([50, 10]);
    const listed = await world.until(tab.places.devices(BOOK));
    expect(listed.map(({ page }) => page)).toEqual([50, 10]);
    await read(tab, 51);
    expect(pagesOf(phone)).toEqual([51, 50]);
  });

  it.each([
    ["below", [20, 30, 40, 50]],
    ["equal to", [50]],
    ["above", [50]],
  ])("sends a move numbered %s the server's and replaces nothing", async (number, lost) => {
    await restored({ lost });
    phone.online = false;
    const { tab } = await openBook(phone);
    await read(tab, ...(number === "above" ? [60, 61, 62] : [62]));
    phone.online = true;
    tab.wake();
    await world.advance(100);
    expect(pagesOf(phone)).toEqual([62, 50]);
    await read(tab, 63);
    expect(pagesOf(phone)).toEqual([63, 50]);
  });

  it.each([-7_200_000, 7_200_000])("replaces nothing with a clock set by %i ms", async (by) => {
    await restored({ sent: false });
    phone.online = false;
    const { tab } = await openBook(phone);
    await read(tab, 60);
    phone.clock += by;
    phone.online = true;
    await world.advance(60_000);
    expect(pagesOf(phone).sort()).toEqual([50, 60]);
  });

  it("does not wait for the opening answer before it sends", async () => {
    await restored();
    phone.getFates.push({ kind: "normal", up: 5, down: 9_000 });
    const { tab, opening } = await openBook(phone);
    expect(opening.place).toEqual(at(10));
    await move(tab, at(11));
    await world.advance(100);
    expect(pagesOf(phone)).toEqual([11, 50]);
    expect(await world.until(opening.offer)).toMatchObject(at(50));
  });

  it("is another device for this book only", async () => {
    await world.until((await openBook(phone, "genius")).tab.places.move("genius", at(3)));
    await world.advance(1_000);
    await restored();
    const { tab } = await openBook(phone);
    await world.until(tab.places.open("genius"));
    await world.until(tab.places.move("genius", at(4)));
    await world.advance(1_000);
    expect(pagesOf(phone)).toEqual([50, 10]);
    expect(pagesOf(phone, "genius")).toEqual([4]);
  });

  it("in use together with the phone it came from: each has its own place", async () => {
    const { tab } = await openBook(phone);
    await read(tab, 10);
    Object.assign(computer, backupOf(phone));
    const { tab: clone } = await openBook(computer);
    for (const page of [20, 30, 40]) {
      await read(tab, page);
      await read(clone, page + 5);
    }
    expect([pagesOf(phone), pagesOf(computer)]).toEqual([[40], [45]]);
    die(phone);
    expect((await openBook(phone)).opening).toMatchObject({ place: at(45), own: at(40) });
  });

  it("two copies of one old backup are listed apart", async () => {
    await restored();
    Object.assign(computer, backupOf(phone));
    await openBook(phone);
    await world.advance(1_000);
    const { tab } = await openBook(computer);
    await world.advance(1_000);
    const listed = await world.until(tab.places.devices(BOOK));
    expect(listed.map(({ page, deviceName }) => [page, deviceName])).toEqual(
      expect.arrayContaining([
        [50, "phone"],
        [10, "phone"],
        [10, "computer"],
      ]),
    );
    expect(listed).toHaveLength(3);
  });

  it("a kill that lost a sent move keeps it at the server", async () => {
    const { tab } = await openBook(phone);
    await read(tab, 10);
    const { disk } = backupOf(phone);
    await read(tab, 20);
    die(phone);
    Object.assign(phone, { disk, storage: new Map() });
    expect((await openBook(phone)).opening).toMatchObject({ place: at(20), own: at(10) });
  });
});

describe("a server that answers after the reader has moved", () => {
  it.each([
    ["is slow", [{ kind: "normal", up: 5, down: 3_000 }]],
    ["fails at first", [{ kind: "error500", up: 5, down: 5 }]],
  ] as const)("still offers another device's newer place when it %s", async (_, fates) => {
    await read((await openBook(phone)).tab, 10);
    die(phone);
    await world.advance(3_600_000);
    await read((await openBook(computer)).tab, 200);
    await world.advance(3_600_000);
    phone.getFates.push(...fates);
    const { tab, opening } = await openBook(phone);
    expect(opening.place).toEqual(at(10));
    await move(tab, at(11));
    expect(await world.until(opening.offer)).toMatchObject(at(200));
    await world.advance(10_000);
    expect(pagesOf(phone)).toEqual([11]);
  });

  it("asks again when the connection or the page comes back, until it is answered", async () => {
    await read((await openBook(phone)).tab, 10);
    die(phone);
    await world.advance(60_000);
    await read((await openBook(computer)).tab, 200);
    phone.online = false;
    const { tab, opening } = await openBook(phone);
    expect(opening).toMatchObject({ place: at(10), from: null });
    tab.wake();
    await world.advance(1_000);
    phone.online = true;
    tab.wake();
    expect(await world.until(opening.offer)).toMatchObject(at(200));

    const { requests } = world;
    tab.wake();
    await world.advance(60_000);
    expect(world.requests).toBe(requests);
  });

  it("does not offer the reader's own move back", async () => {
    phone.online = false;
    const { tab, opening } = await openBook(phone);
    await move(tab, at(11));
    phone.online = true;
    tab.places.leave();
    expect(await world.until(opening.offer)).toBeNull();
    expect(pagesOf(phone)).toEqual([11]);
  });

  it("settles the offer of an earlier opening", async () => {
    phone.online = false;
    const { tab, opening } = await openBook(phone);
    await world.until(tab.places.open(BOOK));
    expect(await world.until(opening.offer)).toBeNull();
  });
});

it.each(["localStorage", "IndexedDB"])(
  "a damaged device id in %s counts as absent",
  async (where) => {
    if (where === "localStorage") phone.storage.set("lexiflux-device", "garbage");
    else {
      await openBook(phone);
      die(phone);
      phone.storage = new Map();
      phone.disk.note("device", "garbage", "id");
      phone.disk = phone.disk.clone();
    }
    const { tab } = await openBook(phone);
    await move(tab, at(10));
    await world.advance(1_000);
    expect(tab.places.isUnsent(BOOK)).toBe(false);
    expect(pageOf(phone)).toBe(10);
  },
);

it("a place counts as sent though localStorage refused to note it", async () => {
  const { tab } = await openBook(phone);
  phone.putFates.push({ kind: "normal", up: 1_000, down: 5 });
  await move(tab, at(10));
  phone.full = true;
  await world.advance(5_000);
  expect(tab.places.isUnsent(BOOK)).toBe(false);
  die(phone);
  phone.online = false;
  const { tab: later } = await openBook(phone);
  expect(later.places.isUnsent(BOOK)).toBe(false);
});

it("a place lost here is offered even when the reader has moved before the server answered", async () => {
  await move((await openBook(phone)).tab, at(300));
  await world.advance(1_000);
  die(phone);
  const device = phone.id as string;
  phone.disk = new (phone.disk.constructor as new () => Device["disk"])();
  phone.storage = new Map([["lexiflux-device", device]]);
  phone.getFates.push({ kind: "normal", up: 5, down: 3_000 });
  const { tab, opening } = await openBook(phone);
  expect(opening.place).toBeNull();
  await move(tab, at(1, 5));
  expect(await world.until(opening.offer)).toMatchObject(at(300));
});

it("a place no book has is an error at once, not an unsent place for ever", async () => {
  const { tab } = await openBook(phone);
  expect(() => tab.places.move(BOOK, at(0))).toThrow(RangeError);
  expect(() => tab.places.move(BOOK, at(NaN))).toThrow(RangeError);
  await world.until(tab.places.move(BOOK, { page: 1, word: -1, scroll: 1.2 }));
  await world.advance(100);
  expect(row(phone)?.scroll).toBe(1);
});

describe("a browser that refuses storage", () => {
  const refused = () => {
    throw new DOMException("refused", "SecurityError");
  };

  function openRefused(changes: Partial<PlaceEnv>) {
    const tab = phone.openTab(USER);
    const calls = { cannotSave: 0, persist: 0 };
    const env = { ...world.env(tab), persist: () => void calls.persist++, ...changes };
    const places = new Places({
      userId: USER,
      deviceName: "private",
      env,
      onCannotSave: () => void calls.cannotSave++,
    });
    return { places, calls };
  }
  const noDb = { indexedDB: { open: refused } as unknown as IDBFactory };
  const noLocal = {
    localStorage: { length: 0, key: refused, getItem: refused, setItem: refused },
  };

  it.each([
    ["both refuse", { ...noDb, ...noLocal }, 2],
    ["neither exists", { indexedDB: null, localStorage: null }, 2],
    ["only IndexedDB refuses", noDb, 0],
    ["only localStorage refuses", noLocal, 0],
  ])("%s: warns only when nothing is stored, and always sends", async (_, changes, warnings) => {
    const { places, calls } = openRefused(changes);
    await world.until(places.open(BOOK));
    await world.until(places.move(BOOK, at(3)));
    await world.until(places.move(BOOK, at(4)));
    await world.advance(1_000);
    expect(calls).toEqual({ cannotSave: warnings, persist: 1 });
    expect(world.server.rowsOf(USER, BOOK).map(({ page }) => page)).toEqual([4]);
  });

  it("an IndexedDB that never answers does not hold the place back", async () => {
    const silent = { open: () => ({}) } as unknown as IDBFactory;
    const { places } = openRefused({ indexedDB: silent });
    await world.until(places.open(BOOK));
    void places.move(BOOK, at(3));
    await world.advance(10_000);
    expect(world.server.rowsOf(USER, BOOK).map(({ page }) => page)).toEqual([3]);
  });
});

describe("the IndexedDB connection", () => {
  it("is reopened after the browser closed it", async () => {
    const db = new PlacesDb(new IDBFactory());
    const connections: IDBDatabase[] = [];
    const write = (value: string) =>
      db.run<string>("device", "readwrite", (store, done) => {
        connections.push(store.transaction.db);
        store.put(value, "id").onsuccess = () => done(value);
      });
    expect(await write("a")).toBe("a");
    connections[0].close();
    expect(await write("b")).toBe("b");
    expect(connections.at(-1)).not.toBe(connections[0]);
  });

  it("yields to a tab that upgrades the database", async () => {
    const factory = new IDBFactory();
    const db = new PlacesDb(factory);
    await db.run<void>("device", "readonly", (store, done) => {
      store.get("id").onsuccess = () => done();
    });
    const version = await new Promise((resolve, reject) => {
      const req = factory.open("lexiflux-places", 2);
      req.onsuccess = () => resolve(req.result.version);
      req.onblocked = () => reject(new Error("blocked"));
    });
    expect(version).toBe(2);
  });

  it("tells why a request failed", async () => {
    const db = new PlacesDb(new IDBFactory());
    const add = () =>
      db.run<void>("device", "readwrite", (store, done) => {
        store.add("a", "id").onsuccess = () => done();
      });
    await add();
    await expect(add()).rejects.toMatchObject({ name: "ConstraintError" });
  });

  it("tries again after a refused open", async () => {
    const factory = new IDBFactory();
    const open = vi.spyOn(factory, "open").mockImplementationOnce(() => {
      throw new Error("quota");
    });
    const db = new PlacesDb(factory);
    const read = () =>
      db.run<string>("device", "readonly", (store, done) => {
        store.get("id").onsuccess = () => done("read");
      });
    await expect(read()).rejects.toThrow("quota");
    await nextTask();
    expect(await read()).toBe("read");
    expect(open).toHaveBeenCalledTimes(2);
  });
});

it("a record of another user or book is not this book's record", async () => {
  const { tab } = await openBook(phone);
  await move(tab, at(4));
  const raw = JSON.parse(phone.storage.get(`lexiflux-place:${USER}:${BOOK}`) as string);
  expect(parseRecord(raw, USER, BOOK)).toEqual(raw);
  expect(parseRecord(raw, 2, BOOK)).toBeNull();
  expect(parseRecord(raw, USER, "genius")).toBeNull();
});
