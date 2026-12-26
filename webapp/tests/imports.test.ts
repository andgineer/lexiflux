import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Draft } from "../src/draft";
import { isLink, useImports } from "../src/stores/imports";
import { useLibrary } from "../src/stores/library";
import { useSession } from "../src/stores/session";
import { BookServer, fakeBook, json } from "./support/bookServer";
import { newDisk } from "./support/disk";

const LONG = 8_000;

let server: BookServer;

beforeEach(() => {
  newDisk();
  localStorage.clear();
  sessionStorage.clear();
  document.cookie = "csrftoken=token";
  server = new BookServer();
  vi.stubGlobal("fetch", server.fetch);
  vi.spyOn(location, "assign").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function openApp() {
  setActivePinia(createPinia());
  const session = useSession();
  await session.start();
  return { session, library: useLibrary(), imports: useImports() };
}

/** The server ends every import that it knows. */
function finish(answer: object = { state: "ready", book: 1, error: "", fields: {} }): void {
  server.books.tide = fakeBook("Tide", 3);
  for (const id of server.imports.keys()) server.imports.set(id, answer);
}

const PREFIX = "lexiflux-import-1-";

type Kept = Pick<Storage, "length" | "key" | "getItem" | "setItem" | "removeItem">;

/** The ids of the imports that this tab, or every tab, remembers. */
const remembered = (storage: Kept = sessionStorage) =>
  Array.from({ length: storage.length }, (_, i) => storage.key(i) ?? "")
    .filter((key) => key.startsWith(PREFIX))
    .map((key) => key.slice(PREFIX.length));

function remember(id: string, name: string, storage: Kept = sessionStorage): void {
  storage.setItem(PREFIX + id, JSON.stringify({ id, name }));
}

/** Each tab has its own `sessionStorage`. */
function newStorage(): Kept {
  const items = new Map<string, string>();
  return {
    get length() {
      return items.size;
    },
    key: (index) => [...items.keys()][index] ?? null,
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => void items.set(key, value),
    removeItem: (key) => void items.delete(key),
  };
}

const started = () => vi.waitFor(() => expect(server.imports.size).toBe(1));

describe("what is sent", () => {
  it.each([
    ["https://example.com/a", { importType: "url", url: "https://example.com/a", cleaning_level: "minimal" }],
    ["  HTTP://example.com  ", { importType: "url", url: "HTTP://example.com", cleaning_level: "minimal" }],
    ["https://example.com is a site", { importType: "paste", paste_format: "html" }],
    ["", { importType: "paste", paste_format: "html" }],
  ])("%j", async (text, expected) => {
    const { imports } = await openApp();
    Object.assign(imports.typed, { text, cleaning: "minimal", format: "html" });
    void imports.add();
    await started();
    const { id, pasted_content: pasted, ...fields } = Object.fromEntries(server.importForms[0]);
    expect(id).toMatch(/^[0-9a-f-]{36}$/);
    expect(fields).toEqual(expected);
    if (expected.importType === "paste") expect(await (pasted as File).text()).toBe(text);
    finish();
    await vi.waitFor(() => expect(imports.running).toBeNull(), LONG);
  });

  it("a chosen file goes before the typed text", async () => {
    const { imports } = await openApp();
    imports.typed.text = "https://example.com";
    imports.file = new File(["story"], "Tide.txt");
    void imports.add();
    await started();
    const file = server.importForms[0].get("file") as File;
    expect([file.name, await file.text()]).toEqual(["Tide.txt", "story"]);
    expect(imports.running?.name).toBe("Tide.txt");
    finish();
    await vi.waitFor(() => expect(imports.running).toBeNull(), LONG);
  });

  it("a file that has gone from the disk is not sent", async () => {
    const { imports } = await openApp();
    const file = new File(["story"], "Tide.txt");
    vi.spyOn(file, "arrayBuffer").mockRejectedValue(new DOMException("", "NotReadableError"));
    imports.file = file;
    await imports.add();
    expect(imports.failure?.fields?.file).toContain("Choose it again");
    expect(server.importForms).toEqual([]);
  });
});

it.each(["see https://example.com", "example.com", "https://example.com and more", ""])(
  "%j is not a link",
  (text) => expect(isLink(text)).toBe(false),
);

describe("an import", () => {
  it("ends by itself: the book is listed, the form is empty", async () => {
    const { imports, library } = await openApp();
    imports.typed.text = "https://example.com/tide";
    void imports.add();
    await started();
    expect(imports.running?.name).toBe("https://example.com/tide");
    finish();
    await vi.waitFor(() => expect(imports.added?.book).toBe(1), LONG);
    expect(library.books?.map(({ title }) => title)).toEqual(["Tide"]);
    expect(imports.typed.text).toBe("");
    expect(imports.running).toBeNull();
    expect(server.importForms).toHaveLength(1);
  });

  it("goes through a lost connection", async () => {
    const { imports, session } = await openApp();
    imports.typed.text = "Once upon a time";
    server.online = false;
    void imports.add();
    await vi.waitFor(() => expect(session.online).toBe(false));
    server.online = true;
    await session.askBoot();
    await started();
    server.online = false;
    await vi.waitFor(() => expect(session.online).toBe(false), LONG);
    expect(imports.running).not.toBeNull();
    finish();
    server.online = true;
    await session.askBoot();
    await vi.waitFor(() => expect(imports.added?.book).toBe(1), LONG);
  });

  it("whose first answer is lost is sent again under the same id", async () => {
    const { imports, session } = await openApp();
    const { fetch } = server;
    let lose = true;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      const answer = await fetch(url, init);
      if (init?.method !== "POST" || !lose) return answer;
      lose = false;
      throw new TypeError("Failed to fetch");
    });
    imports.typed.text = "Once upon a time";
    void imports.add();
    await vi.waitFor(() => expect(session.online).toBe(false));
    await session.askBoot();
    await vi.waitFor(() => expect(server.importForms).toHaveLength(2));
    finish();
    await vi.waitFor(() => expect(imports.added).not.toBeNull(), LONG);
    const [first, second] = server.importForms.map((form) => form.get("id"));
    expect(first).toBe(second);
  });

  it("is sent again when the server was restarted meanwhile", async () => {
    const { imports } = await openApp();
    server.startImport = () => null;
    imports.typed.text = "Once upon a time";
    void imports.add();
    await vi.waitFor(() => expect(server.importForms).toHaveLength(1));
    server.books.tide = fakeBook("Tide", 3);
    server.startImport = () => json({ state: "ready", book: 1 });
    await vi.waitFor(() => expect(imports.added?.book).toBe(1), LONG);
    expect(server.importForms).toHaveLength(2);
  });

  it("is followed to its end by the app opened anew", async () => {
    const first = await openApp();
    first.imports.typed.text = "https://example.com/tide";
    void first.imports.add();
    await started();
    expect(remembered()).toHaveLength(1);

    const { imports } = await openApp();
    imports.resume();
    imports.resume();
    expect(imports.running?.name).toBe("https://example.com/tide");
    finish();
    await vi.waitFor(() => expect(imports.added?.book).toBe(1), LONG);
    await vi.waitFor(() => expect(remembered()).toEqual([]));
    expect(remembered(localStorage)).toEqual([]);
    await vi.waitFor(() => expect(first.imports.running).toBeNull(), LONG);
  });

  it("is remembered before the server has answered", async () => {
    const { imports } = await openApp();
    let answer = () => {};
    server.before = (url) =>
      url === "/api/import-book/" ? new Promise((resolve) => (answer = resolve)) : undefined;
    imports.typed.text = "https://example.com/tide";
    void imports.add();
    await vi.waitFor(() => expect(server.asked("/api/import-book/")).toBe(1));
    expect(remembered()).toHaveLength(1);
    answer();
    await started();
    expect(remembered()).toEqual([...server.imports.keys()]);
    finish();
    await vi.waitFor(() => expect(imports.running).toBeNull(), LONG);
  });

  it("whose request is still on its way at the reload is waited for", async () => {
    remember("late", "Tide.epub");
    const { imports } = await openApp();
    imports.resume();
    await vi.waitFor(() => expect(server.asked("/late")).toBe(1));
    server.imports.set("late", { state: "working", book: null });
    await vi.waitFor(() => expect(server.asked("/late")).toBe(2), LONG);
    finish();
    await vi.waitFor(() => expect(imports.added?.book).toBe(1), LONG);
  });

  it("goes on after an error of the server about its state", async () => {
    const { imports } = await openApp();
    imports.typed.text = "https://example.com/tide";
    void imports.add();
    await started();
    const [id] = server.imports.keys();
    server.failing = `/api/import-book/${id}`;
    await vi.waitFor(() => expect(server.asked(id)).toBe(1), LONG);
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(imports.failure).toBeNull();
    expect(imports.running).not.toBeNull();
    server.failing = null;
    finish();
    await vi.waitFor(() => expect(imports.added?.book).toBe(1), LONG);
  }, 15_000);

  it("of each tab is its own, also after a reload", async () => {
    const tabs = [newStorage(), newStorage()];
    const names = ["https://example.com/tide", "https://example.com/harbour"];
    const apps: ReturnType<typeof useImports>[] = [];
    for (const [i, tab] of tabs.entries()) {
      vi.stubGlobal("sessionStorage", tab);
      const { imports } = await openApp();
      imports.typed.text = names[i];
      void imports.add();
      await vi.waitFor(() => expect(server.imports.size).toBe(i + 1));
      apps.push(imports);
    }
    const [, second] = server.imports.keys();
    server.books.tide = fakeBook("Tide", 3);
    server.imports.set(second, { state: "ready", book: 1 });
    await vi.waitFor(() => expect(apps[1].added).not.toBeNull(), LONG);

    for (const name of ["https://example.com/chapel", "https://example.com/abbey"]) {
      vi.stubGlobal("sessionStorage", newStorage());
      const { imports } = await openApp();
      imports.typed.text = name;
      void imports.add();
      await vi.waitFor(() => expect(imports.running?.name).toBe(name));
    }
    await vi.waitFor(() => expect(server.imports.size).toBe(4));

    vi.stubGlobal("sessionStorage", tabs[0]);
    const { imports } = await openApp();
    imports.resume();
    expect(imports.running?.name).toBe(names[0]);
    finish();
    await vi.waitFor(() => expect(imports.running).toBeNull(), LONG);
    await vi.waitFor(() => expect(remembered(localStorage)).toEqual([]), LONG);
  }, 20_000);

  it("is unknown to the other tabs until the server has it", async () => {
    let answer = () => {};
    server.before = (url) =>
      url === "/api/import-book/" ? new Promise((resolve) => (answer = resolve)) : undefined;
    const first = (await openApp()).imports;
    first.typed.text = "https://example.com/tide";
    void first.add();
    await vi.waitFor(() => expect(server.asked("/api/import-book/")).toBe(1));

    vi.stubGlobal("sessionStorage", newStorage());
    const { imports } = await openApp();
    imports.resume();
    expect(imports.running).toBeNull();

    answer();
    await vi.waitFor(() => expect(remembered(localStorage)).toHaveLength(1));
    imports.resume();
    expect(imports.running?.name).toBe("https://example.com/tide");
    finish();
    await vi.waitFor(() => expect(imports.added?.name).toBe("Tide"), LONG);
    await vi.waitFor(() => expect(first.added?.name).toBe("Tide"), LONG);
  });

  it("of another tab is never called lost", async () => {
    remember("restarted", "Tide.epub", localStorage);
    const { imports } = await openApp();
    imports.resume();
    await vi.waitFor(() => expect(imports.running).toBeNull(), LONG);
    expect(imports.failure).toBeNull();
    expect(remembered(localStorage)).toEqual([]);
  });

  it("of another tab leaves the form of this one alone", async () => {
    remember("other", "Harbour.epub", localStorage);
    server.imports.set("other", { state: "working", book: null });
    const { imports } = await openApp();
    imports.typed.text = "Once upon a time";
    imports.resume();
    expect(imports.running?.name).toBe("Harbour.epub");
    finish();
    await vi.waitFor(() => expect(imports.added?.name).toBe("Tide"), LONG);
    expect(imports.typed.text).toBe("Once upon a time");
    expect(imports.isOwn).toBe(false);
  });

  it("whose book is deleted already is not called added", async () => {
    remember("other", "Harbour.epub", localStorage);
    server.imports.set("other", { state: "ready", book: 7 });
    const { imports } = await openApp();
    imports.resume();
    await vi.waitFor(() => expect(imports.running).toBeNull(), LONG);
    expect(imports.added).toBeNull();
    expect(imports.failure).toBeNull();
  });

  it("is named by the title of its book once it is added", async () => {
    const { imports } = await openApp();
    imports.typed.text = "https://example.com/tide";
    void imports.add();
    await started();
    finish();
    await vi.waitFor(() => expect(imports.added).toEqual({ name: "Tide", book: 1 }), LONG);
  });

  it("that the restarted server has forgotten is told of after a reload", async () => {
    remember("gone", "Tide.epub");
    const { imports } = await openApp();
    imports.resume();
    await vi.waitFor(() => expect(imports.failure?.error).toContain("Add it again"), LONG);
    expect(imports.failure?.name).toBe("Tide.epub");
    expect(remembered()).toEqual([]);
  });

  it("of another reader is left alone", async () => {
    remember("x", "Tide.epub");
    server.reader = 2;
    const { imports } = await openApp();
    imports.resume();
    expect(imports.running).toBeNull();
  });
});

describe("a failure", () => {
  it("at once keeps what was typed and names the field", async () => {
    const { imports } = await openApp();
    const fields = { url: "Invalid URL format" };
    server.startImport = () => json({ error: "Invalid URL format", fields }, 400);
    imports.typed.text = "https://nowhere";
    await imports.add();
    expect(imports.failure).toEqual({ name: "https://nowhere", error: "Invalid URL format", fields });
    expect(imports.typed.text).toBe("https://nowhere");
    expect(remembered()).toEqual([]);
  });

  it("later does the same", async () => {
    const { imports } = await openApp();
    imports.file = new File(["story"], "Tide.txt");
    void imports.add();
    await started();
    finish({ state: "failed", book: null, error: "Broken", fields: { file: "Broken" } });
    await vi.waitFor(() => expect(imports.failure?.fields).toEqual({ file: "Broken" }), LONG);
    expect(imports.file?.name).toBe("Tide.txt");
  });

  it("without an explanation says so", async () => {
    const { imports } = await openApp();
    server.startImport = () => new Response("<h1>Too large</h1>", { status: 413 });
    imports.typed.text = "Once";
    await imports.add();
    expect(imports.failure?.error).toBe("The server refused it (error 413).");
  });
});

describe("what was typed", () => {
  it("outlives a reload and an expired login", async () => {
    const { imports } = await openApp();
    imports.typed.text = "https://example.com/tide";
    server.reader = null;
    await imports.add();
    expect(location.assign).toHaveBeenCalled();
    expect(imports.failure).toBeNull();

    server.reader = 1;
    const later = (await openApp()).imports;
    expect(later.typed.text).toBe("https://example.com/tide");
    later.resume();
    expect(later.running).toBeNull();
  });

  it("is kept only where it differs from what was loaded", () => {
    const draft = new Draft<{ title: string; archived: boolean }>(1, "edit-5");
    const loaded = { title: "Tide", archived: false };
    draft.keepChanges({ title: "Tide Song", archived: false }, loaded);
    expect(draft.read()).toEqual({ title: "Tide Song" });
    draft.keepChanges({ ...loaded }, loaded);
    expect(draft.read()).toEqual({});
  });

  it("belongs to one reader and to one form", () => {
    new Draft<{ title: string }>(1, "edit-5").keep({ title: "Tide" });
    expect(new Draft(1, "edit-5").read()).toEqual({ title: "Tide" });
    expect(new Draft(2, "edit-5").read()).toEqual({});
    expect(new Draft(1, "edit-6").read()).toEqual({});
    new Draft(1, "edit-5").drop();
    expect(new Draft(1, "edit-5").read()).toEqual({});
  });

  it("is no trouble without a storage", () => {
    vi.stubGlobal("sessionStorage", undefined);
    const draft = new Draft(1, "add");
    draft.keep({ text: "x" });
    draft.drop();
    expect(draft.read()).toEqual({});
  });
});
