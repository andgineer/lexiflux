import { IDBObjectStore } from "fake-indexeddb";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Unreachable } from "../src/api";
import { Books } from "../src/books/books";
import { BooksDb, under } from "../src/books/db";
import type { LookupKey } from "../src/books/types";
import { BookServer, fakeBook, listed, PICTURE } from "./support/bookServer";
import { type Disk, newDisk } from "./support/disk";

let server: BookServer;
let disk: Disk;

beforeEach(() => {
  disk = newDisk();
  server = new BookServer();
  server.books = { alice: fakeBook("Alice", 60), genius: fakeBook("Genius", 60) };
  vi.stubGlobal("fetch", server.fetch);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const noRoom = vi.fn();
beforeEach(() => noRoom.mockClear());

function openApp(userId = 1): Books {
  return new Books({ db: new BooksDb(), userId, onNoSpace: noRoom });
}

async function withLibrary(userId = 1): Promise<Books> {
  const books = openApp(userId);
  await books.setLibrary(listed(server));
  return books;
}

let clock = 1_800_000_000_000;

/** Opens the book later than every one before. */
async function read(books: Books, code: string): Promise<void> {
  vi.spyOn(Date, "now").mockReturnValue((clock += 1000));
  await books.keep(code);
  await books.download(code);
}

const isSaved = async (books: Books, code: string) => Boolean((await books.get(code))?.text);

const storedPages = (userId: number) =>
  new BooksDb().run<number>("readonly", ({ pages }, done) => {
    const req = pages.count(under(userId));
    req.onsuccess = () => done(req.result);
  });

const word: LookupKey = { page: 1, words: "3", article: "7", settings: { model: "pool" } };

describe("saving a book", () => {
  it("opens every page, link and contents entry without a connection", async () => {
    const books = await withLibrary();
    await read(books, "alice");
    server.online = false;

    const later = openApp();
    expect(await isSaved(later, "alice")).toBe(true);
    for (let number = 1; number <= 60; number++) {
      const textEndPage = number - 1 || null;
      expect(await later.page("alice", number)).toEqual({
        number,
        html: `Alice ${number}`,
        textEndPage,
        version: "v1",
      });
    }
    expect((await later.text("alice"))?.contents[59]).toEqual({
      title: "Chapter 60",
      page: 60,
      word: 0,
    });
    expect(await later.linkTarget("alice", "notes.html#n1")).toEqual({ page: 2, word: 3 });
    expect(await later.linkTarget("alice", "toString")).toBeNull();
  });

  it("does not download books that were not opened", async () => {
    const books = await withLibrary();
    await books.resume();
    expect(server.asked("/text")).toBe(0);
    await expect(books.page("genius", 3)).resolves.toMatchObject({ html: "online: Genius 3" });
    server.online = false;
    await expect(books.page("genius", 3)).rejects.toThrow(Unreachable);
  });

  it("goes on after an interruption and is saved only with every page", async () => {
    const books = await withLibrary();
    let parts = 0;
    server.before = (url) => {
      if (url.includes("/text") && ++parts > 2) throw new TypeError("cut");
    };
    await expect(read(books, "alice")).rejects.toThrow(Unreachable);
    expect(await isSaved(books, "alice")).toBe(false);
    // The part that arrived is read from the device already.
    expect((await books.page("alice", 50)).html).toBe("Alice 50");

    server.before = () => {};
    server.requests = [];
    const later = openApp();
    await later.resume();
    expect(await isSaved(later, "alice")).toBe(true);
    expect(server.requests.filter((url) => url.includes("/text"))).toEqual([
      "/api/books/alice/text?from=51&count=25",
    ]);
  });

  it("starts again when the text changed between two parts", async () => {
    const books = await withLibrary();
    let parts = 0;
    server.before = (url) => {
      if (url.includes("/text") && ++parts === 2) server.books.alice = fakeBook("New Alice", 60, "v2");
    };
    await read(books, "alice");
    expect((await books.text("alice"))?.version).toBe("v2");
    expect((await books.page("alice", 1)).html).toBe("New Alice 1");
    expect((await books.page("alice", 60)).html).toBe("New Alice 60");
    expect(await storedPages(1)).toBe(60);
  });

  it("keeps the old text readable until the changed one is complete", async () => {
    const books = await withLibrary();
    await read(books, "alice");
    await books.saveLookup("alice", word, "old");
    server.books.alice = fakeBook("New Alice", 60, "v2");
    await books.setLibrary(listed(server));
    let parts = 0;
    server.before = (url) => {
      if (url.includes("/text") && ++parts > 1) throw new TypeError("cut");
    };
    await expect(books.resume()).rejects.toThrow(Unreachable);
    expect((await books.page("alice", 1)).html).toBe("Alice 1");
    expect(await books.lookup("alice", word)).toBe("old");

    server.before = () => {};
    await books.resume();
    expect((await books.page("alice", 1)).html).toBe("New Alice 1");
    expect(await storedPages(1)).toBe(60);
    // Its word ids are those of the old text.
    expect(await books.lookup("alice", word)).toBeNull();
  });

  it("two tabs download one book together", async () => {
    const [one, two] = [await withLibrary(), openApp()];
    await Promise.all([read(one, "alice"), read(two, "alice")]);
    expect(await isSaved(one, "alice")).toBe(true);
    expect(await storedPages(1)).toBe(60);
  });

  it("a book the server refuses does not hold back the others", async () => {
    const books = await withLibrary();
    for (const code of ["genius", "alice"]) await books.keep(code);
    delete server.books.alice;
    await books.resume();
    expect(await isSaved(books, "genius")).toBe(true);
  });

  it("a login page or a captive portal instead of the text saves nothing", async () => {
    const books = await withLibrary();
    vi.stubGlobal("fetch", async () => new Response("<!DOCTYPE html>"));
    await expect(read(books, "alice")).rejects.toThrow(Unreachable);
    expect(await isSaved(books, "alice")).toBe(false);
  });

  it("removes a book that is no longer in the server's library", async () => {
    const books = await withLibrary();
    await read(books, "alice");
    delete server.books.alice;
    await books.setLibrary(listed(server));
    expect(await books.get("alice")).toBeNull();
    expect(await storedPages(1)).toBe(0);
  });
});

describe("pictures", () => {
  const src = "/book/alice/image/a&b.png";

  beforeEach(() => {
    server.books.alice.pages[1] = '<img src="/book/alice/image/a&amp;b.png"><img src="https://x/y">';
  });

  it("wait for Save now where the browser does not tell the connection", async () => {
    const books = await withLibrary();
    await read(books, "alice");
    expect(server.asked("/image/")).toBe(0);
    expect(await books.missingPictures("alice")).toEqual([src]);

    expect(await books.savePictures("alice")).toBe(0);
    server.online = false;
    const picture = await openApp().picture("alice", src);
    expect(picture.type).toBe("image/png");
    expect(await picture.arrayBuffer()).toEqual(PICTURE);
  });

  it("come with the text on Wi-Fi, after it", async () => {
    vi.stubGlobal("navigator", { connection: { type: "wifi" } });
    const books = await withLibrary();
    await read(books, "alice");
    expect(await books.missingPictures("alice")).toEqual([]);
    expect(server.requests.at(-1)).toBe(src);
    vi.stubGlobal("navigator", { connection: { type: "cellular" } });
    await books.remove("alice");
    await read(books, "alice");
    expect(await books.missingPictures("alice")).toEqual([src]);
  });

  it("are kept when seen", async () => {
    const books = await withLibrary();
    await read(books, "alice");
    await books.picture("alice", src);
    expect(await books.missingPictures("alice")).toEqual([]);
  });

  it("never remove a text when there is no room", async () => {
    const books = await withLibrary();
    await read(books, "genius");
    await read(books, "alice");
    disk.limit = 0;
    expect(await books.savePictures("alice")).toBe(1);
    expect((await books.picture("alice", src)).size).toBe(3);
    expect(await isSaved(books, "genius")).toBe(true);
    expect(await isSaved(books, "alice")).toBe(true);
  });
});

describe("a full storage", () => {
  const size = (code: string) => server.books[code].pages.join("").length;

  it("removes the texts of the longest unopened books first", async () => {
    server.books.third = fakeBook("Third", 60);
    disk.limit = size("alice") + size("genius");
    const books = await withLibrary();
    await read(books, "genius");
    await books.saveLookup("genius", word, "x");
    await read(books, "alice");
    await read(books, "third");

    expect(await isSaved(books, "genius")).toBe(false);
    expect(await isSaved(books, "alice")).toBe(true);
    expect(await isSaved(books, "third")).toBe(true);
    expect(await books.get("genius")).toMatchObject({ openedAt: null });
    // It is not downloaded again only to be removed again.
    server.requests = [];
    await books.resume();
    expect(server.requests).toEqual([]);
  });

  it("does not remove a book opened later than the one being downloaded", async () => {
    disk.limit = size("alice");
    const books = await withLibrary();
    vi.spyOn(Date, "now").mockReturnValue((clock += 1000));
    await books.keep("genius");
    await read(books, "alice");
    await books.resume();
    expect(await isSaved(books, "alice")).toBe(true);
    expect(await isSaved(books, "genius")).toBe(false);
    expect(noRoom).toHaveBeenCalledWith("genius");
    expect(await storedPages(1)).toBe(60);
  });

  it("gives up a book larger than the storage and leaves nothing of it", async () => {
    disk.limit = size("alice") - 1;
    const books = await withLibrary();
    await read(books, "alice");
    expect(noRoom).toHaveBeenLastCalledWith("alice");
    expect(await storedPages(1)).toBe(0);
  });

  it("goes on saving, listing and removing when it is used up to the last byte", async () => {
    for (const code of ["third", "fourth"]) server.books[code] = fakeBook(code, 60);
    disk.limit = size("alice") + size("genius");
    const books = await withLibrary();
    const left = async () =>
      (await books.all()).filter(({ text }) => text).map(({ code }) => code).sort();
    for (const code of ["alice", "genius"]) await read(books, code);
    expect(disk.used).toBe(disk.limit);

    await read(books, "third");
    expect(await left()).toEqual(["genius", "third"]);
    disk.limit = disk.used;
    await books.setLibrary(listed(server));
    expect(await left()).toEqual(["third"]);
    expect((await books.all()).map(({ code }) => code).sort()).toEqual(
      ["alice", "fourth", "genius", "third"],
    );
    disk.limit = disk.used;
    await books.remove("third");
    expect(await books.get("third")).toMatchObject({ text: null, openedAt: null });
    expect(disk.used).toBe(0);
    expect(noRoom).not.toHaveBeenCalled();
  });

  it("never leaves a book saved without its pages when the app is killed while removing", async () => {
    const books = await withLibrary();
    await read(books, "alice");
    const put = vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(() => {
      throw new Error("killed");
    });
    await books.remove("alice");
    put.mockRestore();
    expect(await isSaved(openApp(), "alice")).toBe(false);
    expect(await storedPages(1)).toBe(0);
  });

  it("removes one book for writes that are refused at different moments", async () => {
    const books = await withLibrary();
    for (const code of ["alice", "genius"]) await read(books, code);
    disk.limit = disk.used;
    const refused = () => Promise.reject(new DOMException("full", "QuotaExceededError"));
    const outcomes = [0, 1, 2, 4, 8, 16, 32].map(async (ticks) => {
      let tries = 0;
      // The first try starts at once and fails some time later.
      return books.makingRoom(async () => {
        if (tries++) return "written";
        for (let i = 0; i < ticks; i++) await new Promise((resolve) => setTimeout(resolve));
        return refused();
      });
    });
    expect(new Set(await Promise.all(outcomes))).toEqual(new Set(["written"]));
    expect(await isSaved(books, "alice")).toBe(false);
    expect(await isSaved(books, "genius")).toBe(true);
  });

  it("can be asked for room until no book is left", async () => {
    const books = await withLibrary();
    await read(books, "genius");
    await read(books, "alice");
    expect(await books.freeSpace()).toBe(true);
    expect(await isSaved(books, "alice")).toBe(true);
    expect(await books.freeSpace()).toBe(true);
    expect(await books.freeSpace()).toBe(false);
  });
});

describe("lookups", () => {
  it("are found again only for the same words, article and settings", async () => {
    const books = await withLibrary();
    await books.saveLookup("alice", word, { article: "An article" });
    server.online = false;
    const later = openApp();
    expect(await later.lookup("alice", word)).toEqual({ article: "An article" });
    for (const other of [
      { page: 2 },
      { words: "4" },
      { article: "translation" },
      { settings: { model: "gpt" } },
    ])
      expect(await later.lookup("alice", { ...word, ...other })).toBeNull();
    expect(await later.lookup("genius", word)).toBeNull();
  });
});

describe("two readers of one device", () => {
  it("never see each other's books, and clearing takes only one's own", async () => {
    const first = await withLibrary(1);
    await read(first, "alice");
    await first.saveLookup("alice", word, "secret");
    const second = await withLibrary(12);

    expect((await second.all()).map(({ text }) => text)).toEqual([null, null]);
    expect((await second.page("alice", 1)).html).toBe("online: Alice 1");
    expect(await second.lookup("alice", word)).toBeNull();

    await second.clear();
    expect(await second.all()).toEqual([]);
    expect(await isSaved(first, "alice")).toBe(true);
    await first.clear();
    expect(await storedPages(1)).toBe(0);
  });
});
