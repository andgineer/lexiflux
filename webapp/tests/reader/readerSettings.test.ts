import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { type EffectScope, effectScope } from "vue";
import { FONTS, MAX_SIZE, MIN_SIZE, useReaderSettings } from "../../src/reader/readerSettings";
import { useSession } from "../../src/stores/session";
import { BookServer } from "../support/bookServer";
import { newDisk } from "../support/disk";

const MONO = { font_family: "monospace", font_size: "22px" };

let server: BookServer;
let scope: EffectScope;

beforeEach(() => {
  newDisk();
  localStorage.clear();
  document.cookie = "csrftoken=the-token";
  server = new BookServer();
  vi.stubGlobal("fetch", server.fetch);
});

afterEach(() => scope.stop());

async function open(book = "alice") {
  scope?.stop();
  setActivePinia(createPinia());
  const session = useSession();
  await session.start();
  scope = effectScope();
  const settings = scope.run(() => useReaderSettings(book)) as ReturnType<typeof useReaderSettings>;
  return { session, settings };
}

const shown = ({ size, family }: ReturnType<typeof useReaderSettings>) => [size.value, family.value];

describe("the font of a book", () => {
  test("is the app's own until one is chosen", async () => {
    const { settings } = await open();
    expect(shown(settings)).toEqual([19, "serif"]);
    expect(settings.style.value).toEqual({ fontSize: "19px", fontFamily: "var(--serif)" });
  });

  test("is the book's own, else the one chosen last", async () => {
    server.readerSettings = { default: MONO, books: { alice: { ...MONO, font_size: "14px" } } };
    expect(shown((await open("alice")).settings)).toEqual([14, "monospace"]);
    expect(shown((await open("genius")).settings)).toEqual([22, "monospace"]);
  });

  test("changes at once and is sent to the server", async () => {
    const { settings } = await open();
    settings.change({ size: 21 });
    settings.change({ family: "monospace" });
    expect(settings.style.value).toEqual({ fontSize: "21px", fontFamily: "monospace" });
    await vi.waitFor(() =>
      expect(server.readerSettings.books.alice).toEqual({ ...MONO, font_size: "21px" }),
    );
    expect(shown((await open()).settings)).toEqual([21, "monospace"]);
  });

  test("stays between the smallest and the largest size", async () => {
    const { settings } = await open();
    settings.change({ size: 5 });
    expect(settings.size.value).toBe(MIN_SIZE);
    settings.change({ size: 99 });
    expect(settings.size.value).toBe(MAX_SIZE);
    await vi.waitFor(() => expect(server.readerSettings.books.alice?.font_size).toBe("24px"));
  });

  test("changed offline is kept over a restart and sent when the connection is back", async () => {
    let { session, settings } = await open();
    server.online = false;
    settings.change({ size: 23 });
    ({ session, settings } = await open());
    expect(settings.size.value).toBe(23);
    expect(server.readerSettings.books).toEqual({});

    await vi.waitFor(() => expect(session.online).toBe(false));
    server.online = true;
    await session.askBoot();
    await vi.waitFor(() => expect(server.readerSettings.books.alice?.font_size).toBe("23px"));
    await vi.waitFor(() =>
      expect(localStorage.getItem(`lexiflux-fonts:${session.boot?.user}`)).toBe("{}"),
    );
    expect(settings.size.value).toBe(23);
  });

  test("a server that fails to save it does not lose it", async () => {
    const { settings } = await open();
    server.failing = "reader-settings";
    settings.change({ size: 23 });
    await vi.waitFor(() => expect(server.asked("reader-settings")).toBeGreaterThan(0));
    server.failing = null;
    expect(shown((await open()).settings)[0]).toBe(23);
  });

  test("is sent again by itself after an error of the server", async () => {
    const { session, settings } = await open();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      server.failing = "reader-settings";
      settings.change({ size: 23 });
      await vi.waitFor(() => expect(server.asked("reader-settings")).toBe(1));
      server.failing = null;
      await vi.waitFor(() => expect(vi.getTimerCount()).toBeGreaterThan(0));
      await vi.advanceTimersByTimeAsync(2_000);
      await vi.waitFor(() => expect(server.readerSettings.books.alice?.font_size).toBe("23px"));
      expect(session.online).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});

test("the fonts offered come from the device, each once", () => {
  expect(new Set(FONTS.map(({ value }) => value)).size).toBe(FONTS.length);
  expect(FONTS[0].value).toBe("serif");
});
