import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { lastReadText, momentText } from "../src/lastRead";
import { deviceName, sendPlaces } from "../src/places/background";
import { Places } from "../src/places/place";
import { useLibrary } from "../src/stores/library";
import { useSession } from "../src/stores/session";
import { BookServer, fakeBook } from "./support/bookServer";
import { type Disk, newDisk } from "./support/disk";

const HOUR = 3_600_000;

let server: BookServer;
let disk: Disk;
let assign: ReturnType<typeof vi.spyOn>;
let reload: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  disk = newDisk();
  localStorage.clear();
  signIn(1);
  server = new BookServer();
  server.books = {
    alice: { ...fakeBook("Alice", 60), read: { page: 6, word: 0, age: 5 * HOUR } },
    genius: { ...fakeBook("Genius", 30), read: { page: 30, word: 0, age: 9 * HOUR } },
    fresh: fakeBook("Fresh", 10),
  };
  vi.stubGlobal("fetch", server.fetch);
  assign = vi.spyOn(location, "assign").mockImplementation(() => {});
  reload = vi.spyOn(location, "reload").mockImplementation(() => {});
});

/** What the apps of a test listen to must end with it: the next one uses the same document. */
let listening: [string, EventListenerOrEventListenerObject][] = [];
let waiting: ReturnType<typeof setTimeout>[] = [];

beforeEach(() => {
  const listen = document.addEventListener.bind(document);
  vi.spyOn(document, "addEventListener").mockImplementation((type, listener, options) => {
    listening.push([type, listener]);
    listen(type, listener, options);
  });
  const wait = globalThis.setTimeout;
  vi.stubGlobal("setTimeout", (...args: Parameters<typeof setTimeout>) => {
    const timer = wait(...args);
    waiting.push(timer);
    return timer;
  });
});

afterEach(() => {
  vi.useRealTimers();
  waiting.forEach(clearTimeout);
  waiting = [];
  for (const [type, listener] of listening) document.removeEventListener(type, listener);
  listening = [];
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(navigator, "serviceWorker");
});

function signIn(reader: number): void {
  document.cookie = `csrftoken=token-of-${reader}`;
  if (server) server.reader = reader;
}

/** The app opened anew on the same device. */
function openApp() {
  setActivePinia(createPinia());
  const session = useSession();
  return { session, library: useLibrary() };
}

async function readAlice(): Promise<void> {
  const { session, library } = openApp();
  await session.start();
  await library.open();
  await library.opened("alice");
  await vi.waitFor(() => expect(library.books?.[0]).toMatchObject({ code: "alice", saved: true }));
}

const titles = (library: ReturnType<typeof useLibrary>) => library.books?.map(({ title }) => title);

describe("who is reading", () => {
  it("needs the server the first time", async () => {
    server.online = false;
    const { session } = openApp();
    await session.start();
    expect(session.boot).toBeNull();
    expect(session.online).toBe(false);

    server.online = true;
    await session.askBoot();
    expect(session.boot?.user).toBe(1);
    expect(session.online).toBe(true);
  });

  it("shows the saved books at once and without a connection", async () => {
    await readAlice();
    server.online = false;
    const { session, library } = openApp();
    await session.start();
    await library.open();
    expect(titles(library)).toEqual(["Alice", "Genius", "Fresh"]);
    expect(library.books?.map(({ saved }) => saved)).toEqual([true, false, false]);
    expect((await session.books().page("alice", 60)).html).toBe("Alice 60");
  });

  it("stays offline when an answer from before the loss is read late", async () => {
    const { session } = openApp();
    await session.start();
    let arrive = () => {};
    const late = session.request(() => new Promise<void>((resolve) => (arrive = resolve)));
    dispatchEvent(new Event("offline"));
    arrive();
    await late;
    expect(session.online).toBe(false);
    await session.askBoot();
    expect(session.online).toBe(true);
  });

  it("asks again by itself after an error of the server or a dropped request", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    server.failing = "/api/boot";
    const { session } = openApp();
    await session.start();
    expect(session.boot).toBeNull();
    server.failing = null;
    server.online = false;
    await vi.advanceTimersByTimeAsync(2_000);
    await vi.waitFor(() => expect(server.asked("/api/boot")).toBe(2));
    server.online = true;
    await vi.advanceTimersByTimeAsync(4_000);
    await vi.waitFor(() => expect(session.boot?.user).toBe(1));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(server.asked("/api/boot")).toBe(3);
  });

  it("shows nothing of the last reader after another login until the server answers", async () => {
    await readAlice();
    signIn(2);
    server.online = false;
    const { session } = openApp();
    await session.start();
    expect(session.boot).toBeNull();

    server.online = true;
    await session.askBoot();
    expect(session.boot?.user).toBe(2);
    expect(await session.books().all()).toEqual([]);
  });

  it("starts anew when the server names another reader than the one shown", async () => {
    await readAlice();
    const { session } = openApp();
    server.reader = 2;
    await session.start();
    await vi.waitFor(() => expect(reload).toHaveBeenCalled());
    expect(session.boot?.user).toBe(1);
    const later = openApp().session;
    await later.start();
    expect(later.boot?.user).toBe(2);
  });

  it("a single reader keeps the books through a renewed session", async () => {
    server.singleUser = true;
    await readAlice();
    document.cookie = "csrftoken=renewed";
    server.online = false;
    const { session } = openApp();
    await session.start();
    expect(session.boot?.user).toBe(1);
  });

  it("an expired session leads to the login page and keeps everything", async () => {
    await readAlice();
    server.reader = null;
    history.replaceState(null, "", "/library?x=1");
    const { session } = openApp();
    await session.start();
    await vi.waitFor(() =>
      expect(assign).toHaveBeenCalledWith("/accounts/login/?next=%2Flibrary%3Fx%3D1"),
    );
    expect((await session.books().get("alice"))?.text).toBeTruthy();
  });

  it("signing out removes the books and keeps the places", async () => {
    await readAlice();
    const { session } = openApp();
    await session.start();
    server.before = (url) => {
      if (url.includes("/api/places/")) throw new TypeError("no answer");
    };
    await session.places().move("alice", { page: 9, word: 1, scroll: 0 });
    await session.signOut();

    expect(server.reader).toBeNull();
    expect(assign).toHaveBeenLastCalledWith("/accounts/login/?next=%2F");
    server.online = false;
    const later = openApp().session;
    await later.start();
    expect(later.boot).toBeNull();
    const places = new Places({ userId: 1, deviceName: "" });
    expect((await places.ownPlaces()).get("alice")).toMatchObject({ page: 9, word: 1 });
    expect(await session.books().all()).toEqual([]);
  });

  it("signing out without a connection changes nothing", async () => {
    await readAlice();
    const { session } = openApp();
    await session.start();
    server.online = false;
    await expect(session.signOut()).rejects.toThrow();
    expect((await session.books().get("alice"))?.text).toBeTruthy();
    expect(session.online).toBe(false);
  });
});

describe("the library", () => {
  it("has the saved books while the server's list does not come", async () => {
    await readAlice();
    server.before = (url) => (url === "/api/library" ? new Promise(() => {}) : undefined);
    const { session, library } = openApp();
    await session.start();
    await library.openDevice();
    expect(library.books?.[0]).toMatchObject({ code: "alice", saved: true });
    expect(server.asked("/api/library")).toBe(1);
  });

  it("has the server's list while another book's download hangs", async () => {
    server.before = (url) => (url.includes("/alice/text") ? new Promise(() => {}) : undefined);
    const first = openApp();
    await first.session.start();
    await first.library.opened("alice");
    await vi.waitFor(() => expect(server.asked("/alice/text")).toBe(1));

    const { session, library } = openApp();
    await session.start();
    server.books.tide = fakeBook("Tide", 3);
    await library.refresh();
    expect(titles(library)).toContain("Tide");
    await vi.waitFor(() => expect(server.asked("/alice/text")).toBe(2));
  });

  it("lists the last read first, with the server's places", async () => {
    const { session, library } = openApp();
    await session.start();
    await library.open();
    expect(library.books).toMatchObject([
      { title: "Alice", percent: 10, place: { page: 6, chapter: "Chapter 6" } },
      { title: "Genius", percent: 100 },
      { title: "Fresh", percent: 0, place: null, lastRead: null },
    ]);
  });

  it("shows a place read here that the server has not got yet", async () => {
    await readAlice();
    server.online = false;
    const { session, library } = openApp();
    await session.start();
    await library.open();
    await session.places().move("alice", { page: 30, word: 2, scroll: 0 });
    await vi.waitFor(() =>
      expect(library.books?.[0]).toMatchObject({
        percent: 50,
        place: { page: 30, chapter: "Chapter 30" },
      }),
    );
  });

  it("shows another device's later place, not this one's older", async () => {
    await readAlice();
    const { session, library } = openApp();
    await session.start();
    await session.places().move("alice", { page: 30, word: 2, scroll: 0 });
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + HOUR);
    server.books.alice.read = { page: 45, word: 0, age: 0 };
    await library.open();
    expect(library.books?.[0].place?.page).toBe(45);
  });

  it("shows the other device's newer place after this one's clock was a day ahead", async () => {
    await readAlice();
    const { session, library } = openApp();
    await session.start();
    const now = Date.now();
    const clock = vi.spyOn(Date, "now").mockReturnValue(now + 24 * HOUR);
    await library.opened("alice");
    await session.places().move("alice", { page: 30, word: 2, scroll: 0 });
    await vi.waitFor(() => expect(session.places().isUnsent("alice")).toBe(false));
    clock.mockReturnValue(now + HOUR);
    server.books.alice.read = { page: 45, word: 0, age: 0 };
    await library.open();
    expect(library.books?.find(({ code }) => code === "alice")).toMatchObject({
      place: { page: 45 },
      lastRead: now + HOUR,
    });
  });

  it("shows a place read here after the list came, though the clock was set back", async () => {
    await readAlice();
    const { session, library } = openApp();
    await session.start();
    await library.open();
    vi.spyOn(Date, "now").mockReturnValue(Date.now() - 24 * HOUR);
    await session.places().move("alice", { page: 30, word: 2, scroll: 0 });
    await vi.waitFor(() => expect(library.books?.[0].place?.page).toBe(30));
  });

  it("does not show an unsent place older than another device's", async () => {
    await readAlice();
    server.refusePlaces = true;
    const { session, library } = openApp();
    await session.start();
    await session.places().move("alice", { page: 30, word: 2, scroll: 0 });
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + 2 * HOUR);
    server.books.alice.read = { page: 45, word: 0, age: HOUR };
    await library.refresh();
    expect(library.books?.[0].place?.page).toBe(45);
    server.books.alice.read = { page: 45, word: 0, age: 3 * HOUR };
    await library.refresh();
    expect(library.books?.[0].place?.page).toBe(30);
  });

  it("starts anew when the list is another reader's", async () => {
    await readAlice();
    const { session, library } = openApp();
    await session.start();
    await library.open();
    signIn(2);
    server.books = { secret: fakeBook("Secret", 3) };
    await library.refresh();
    await vi.waitFor(() => expect(reload).toHaveBeenCalled());
    expect(titles(library)).not.toContain("Secret");
  });

  it("asks for the list again by itself after an error of the server", async () => {
    const { session, library } = openApp();
    await session.start();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    server.failing = "/api/library";
    await library.open();
    expect(library.failed).toBe(true);
    expect(session.online).toBe(true);
    await vi.advanceTimersByTimeAsync(2_000);
    await vi.waitFor(() => expect(server.asked("/api/library")).toBe(2));

    server.failing = null;
    await vi.advanceTimersByTimeAsync(4_000);
    await vi.waitFor(() => expect(titles(library)).toEqual(["Alice", "Genius", "Fresh"]));
    expect(library.failed).toBe(false);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(server.asked("/api/library")).toBe(3);
  });

  it("tries a download again by itself after an error of the server", async () => {
    const { session, library } = openApp();
    await session.start();
    await library.open();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    server.failing = "from=26";
    await library.opened("alice");
    await vi.waitFor(() => expect(server.asked("from=26")).toBe(1));
    await vi.advanceTimersByTimeAsync(2_000);
    await vi.waitFor(() => expect(server.asked("from=26")).toBe(2));
    expect(session.online).toBe(true);

    server.failing = null;
    await vi.advanceTimersByTimeAsync(3_900);
    expect(server.asked("from=26")).toBe(2);
    await vi.advanceTimersByTimeAsync(200);
    await vi.waitFor(() => expect(library.books?.[0].saved).toBe(true));
  });

  it("still tries a failed download again when another book is opened meanwhile", async () => {
    const { session, library } = openApp();
    await session.start();
    await library.open();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    server.failing = "/alice/text";
    await library.opened("alice");
    await vi.waitFor(() => expect(vi.getTimerCount()).toBeGreaterThan(0));
    await vi.waitFor(() => expect(server.asked("/alice/text")).toBe(1));
    server.failing = null;
    const book = (title: string) => library.books?.find((item) => item.title === title);
    await library.opened("genius");
    await vi.waitFor(() => expect(book("Genius")?.saved).toBe(true));
    await vi.advanceTimersByTimeAsync(2_000);
    await vi.waitFor(() => expect(book("Alice")?.saved).toBe(true));
  });

  it("goes on with a cut download when the connection returns", async () => {
    server.before = (url) => {
      if (url.includes("from=26")) throw new TypeError("cut");
    };
    const { session, library } = openApp();
    await session.start();
    await library.open();
    await library.opened("alice");
    await vi.waitFor(() => expect(session.online).toBe(false));
    await vi.waitFor(() =>
      expect(library.books?.[0]).toMatchObject({ saved: false, saving: 41 }),
    );

    server.before = () => {};
    dispatchEvent(new Event("online"));
    await vi.waitFor(() => expect(library.books?.[0]).toMatchObject({ saved: true, saving: null }));
  });

  it("keeps a book opened by a direct link, before any list was loaded", async () => {
    const { session, library } = openApp();
    await session.start();
    await library.opened("genius");
    await vi.waitFor(async () =>
      expect((await session.books().get("genius"))?.text).toBeTruthy(),
    );
  });

  it("works from the server alone when the browser has no storage", async () => {
    vi.stubGlobal("indexedDB", {
      open: () => {
        throw new DOMException("refused", "SecurityError");
      },
    });
    const { session, library } = openApp();
    await session.start();
    await library.open();
    expect(titles(library)).toEqual(["Alice", "Genius", "Fresh"]);
    expect((await session.books().page("alice", 2)).html).toBe("online: Alice 2");
  });

  it("knows without a connection that there are no books", async () => {
    server.books = {};
    const first = openApp();
    await first.session.start();
    await first.library.open();
    expect(first.library.books).toEqual([]);

    server.online = false;
    const { session, library } = openApp();
    await session.start();
    await library.open();
    expect(library.books).toEqual([]);
  });

  it("does not take books that left the device for no books", async () => {
    server.books = {};
    const first = openApp();
    await first.session.start();
    await first.library.open();
    server.books = { tide: fakeBook("Tide", 3) };
    await first.library.refresh();
    await first.session.books().clear();

    server.online = false;
    const { session, library } = openApp();
    await session.start();
    await library.open();
    expect(library.books).toBeNull();
    expect(library.failed).toBe(true);
  });

  it("says when the first list does not come", async () => {
    const { session, library } = openApp();
    await session.start();
    server.online = false;
    await library.open();
    expect(library.books).toBeNull();
    expect(library.failed).toBe(true);
  });
});

describe("a storage used up by books", () => {
  async function readBoth(): Promise<void> {
    const { session, library } = openApp();
    await session.start();
    await library.open();
    for (const code of ["genius", "alice"]) {
      await library.opened(code);
      await vi.waitFor(async () => expect((await session.books().get(code))?.text).toBeTruthy());
      await new Promise((resolve) => setTimeout(resolve, 2));
    }
  }
  const saved = async (session: ReturnType<typeof useSession>) =>
    (await session.books().all()).filter(({ text }) => text).map(({ code }) => code);

  it("gives way to the places, by one book for all that did not fit", async () => {
    await readBoth();
    const { session } = openApp();
    await session.start();
    await session.askBoot();
    disk.limit = disk.used;
    const places = session.places();
    const moves = [7, 8, 9].map((page) => places.move("alice", { page, word: 0, scroll: 0 }));
    expect(await Promise.all(moves)).toEqual([true, true, true]);
    expect(session.cannotSavePlace).toBe(false);
    expect(await saved(session)).toHaveLength(1);

    // A kill may lose what localStorage got last.
    localStorage.clear();
    server.online = false;
    const later = await new Places({ userId: 1, deviceName: "" }).open("alice");
    expect(later.place).toEqual({ page: 9, word: 0, scroll: 0 });
  });

  it("warns only when no copy is left to keep the place in", async () => {
    await readBoth();
    const copies = localStorage;
    let refused = false;
    vi.stubGlobal("localStorage", {
      get length() {
        return copies.length;
      },
      key: (index: number) => copies.key(index),
      getItem: (key: string) => copies.getItem(key),
      setItem: (key: string, value: string) => {
        if (refused) throw new DOMException("full", "QuotaExceededError");
        copies.setItem(key, value);
      },
    });
    const { session } = openApp();
    await session.start();
    disk.limit = 0;
    expect(await session.places().move("alice", { page: 7, word: 0, scroll: 0 })).toBe(false);
    expect(session.cannotSavePlace).toBe(false);
    refused = true;
    await session.places().move("alice", { page: 8, word: 0, scroll: 0 });
    expect(session.cannotSavePlace).toBe(true);
  });

  it("gives way to a new login, so that the books show offline", async () => {
    await readBoth();
    disk.limit = disk.used;
    document.cookie = "csrftoken=next-login-of-1";
    await openApp().session.start();
    server.online = false;
    const { session } = openApp();
    await session.start();
    expect(session.boot?.user).toBe(1);
    expect(await saved(session)).toEqual(["alice"]);
  });
});

it.each([
  ["2026-12-24T00:05", "2026-12-24T23:00", "today"],
  ["2026-12-23T23:59", "2026-12-24T00:01", "yesterday"],
  ["2026-12-18T12:00", "2026-12-24T12:00", "18 December"],
  ["2025-11-09T12:00", "2026-01-02T12:00", "9 November 2025"],
])("a book read at %s is, at %s, read %s", (read, now, text) => {
  expect(lastReadText(Date.parse(read), Date.parse(now))).toBe(text);
});

describe("sending places after the app is closed", () => {
  it("is asked for also for a place left unsent by an earlier start", async () => {
    await readAlice();
    server.online = false;
    const earlier = new Places({ userId: 1, deviceName: "" });
    await earlier.move("fresh", { page: 4, word: 0, scroll: 0 });
    const tags: string[] = [];
    const ready = Promise.resolve({ sync: { register: async (tag: string) => tags.push(tag) } });
    Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { ready } });
    const { session, library } = openApp();
    await session.start();
    await library.open();

    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.waitFor(() => expect(tags).toContain("lexiflux-places:1"));
  });

  it("is asked for only when the app goes to the background with an unsent place", async () => {
    const tags: string[] = [];
    // With a connection Chrome sends the event at once, also while the page is open.
    const register = async (tag: string) => {
      tags.push(tag);
      await sendPlaces(tag).catch(() => {});
    };
    const ready = Promise.resolve({ sync: { register } });
    Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { ready } });
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const show = (state: DocumentVisibilityState) => {
      visibility.mockReturnValue(state);
      document.dispatchEvent(new Event("visibilitychange"));
    };
    const { session } = openApp();
    await session.start();
    const places = session.places();

    for (const page of [1, 2, 3]) {
      await places.move("fresh", { page, word: 0, scroll: 0 });
      await vi.waitFor(() => expect(places.isUnsent("fresh")).toBe(false));
    }
    show("hidden");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(server.sent.filter((sent) => sent.startsWith("fresh"))).toEqual(["fresh:1", "fresh:2", "fresh:3"]);
    expect(tags).toEqual([]);

    show("visible");
    server.online = false;
    await places.move("fresh", { page: 4, word: 0, scroll: 0 });
    expect(tags).toEqual([]);
    show("hidden");
    await vi.waitFor(() => expect(tags).toEqual(["lexiflux-places:1"]));
    // The reader stores its last place only when it is told of being hidden.
    await places.move("fresh", { page: 5, word: 0, scroll: 0 });
    await vi.waitFor(() => expect(tags).toHaveLength(2));
  });

  it("fails while a place is unsent, so that the browser tries again", async () => {
    const places = new Places({ userId: 1, deviceName: "" });
    server.online = false;
    await places.move("alice", { page: 2, word: 0, scroll: 0 });
    await expect(sendPlaces("lexiflux-places:1")).rejects.toThrow("not sent");
    await expect(sendPlaces("lexiflux-places:2")).resolves.toBeUndefined();
    await expect(sendPlaces("something else")).resolves.toBeUndefined();
  });

  it.each([
    ["Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148", 5, "Phone"],
    ["Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/140 Mobile Safari/537.36", 5, "Phone"],
    ["Mozilla/5.0 (Linux; Android 15; SM-X910) Chrome/140 Safari/537.36", 5, "Tablet"],
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/18 Safari", 5, "Tablet"],
    ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/18 Safari", 0, "Computer"],
  ])("names the device by %s", (agent, touches, name) => {
    expect(deviceName(agent, touches)).toBe(name);
  });
});

it("says the time of day as well", () => {
  const now = Date.parse("2026-12-20T12:00:00");
  expect(momentText(Date.parse("2026-12-19T22:40:00"), now)).toBe("yesterday at 22:40");
  expect(momentText(Date.parse("2026-12-03T07:05:00"), now)).toBe("on 3 December at 07:05");
});
