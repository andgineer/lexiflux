import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import type { Page } from "../../src/books/types";
import type { DevicePlace, Opening, Place } from "../../src/places/place";
import { type Reading, useReading } from "../../src/reader/reading";
import { count, flush, LINE, TextPage, wordsHtml } from "../support/textPage";

const at = (page: number, word = 0, scroll = 0): Place => ({ page, word, scroll });
const OPENED: Opening = { place: null, from: null, own: null, offer: Promise.resolve(null) };

function onComputer(place: Place): DevicePlace {
  const more = { device: "c", deviceName: "Computer", moveId: "m", seq: 1, readAt: 0 };
  return { ...place, ...more, history: [place], current: 0 };
}

const places = {
  open: vi.fn<() => Promise<Opening>>(),
  move: vi.fn(async () => true),
  jump: vi.fn(async () => true),
  back: vi.fn(async () => true),
  forward: vi.fn(async () => true),
  backTarget: vi.fn<() => Place | null>(() => null),
  forwardTarget: vi.fn<() => Place | null>(() => null),
  leave: vi.fn(),
};

let screen: TextPage;
let reading: Reading;
let loadPage: ReturnType<typeof vi.fn<(number: number, signal: AbortSignal) => Promise<Page>>>;
const onPageChange = vi.fn();
const onJumped = vi.fn();
const onShown = vi.fn();
const linkTarget = vi.fn(async (href: string) => (href === "#two" ? at(2, 7) : null));

const pageOf = (number: number): Page => ({
  number,
  html: wordsHtml(count(100)),
  textEndPage: number - 1,
  version: "v1",
});

beforeEach(() => {
  vi.clearAllMocks();
  places.open.mockResolvedValue(OPENED);
  places.backTarget.mockReturnValue(null);
  loadPage = vi.fn(async (number) => pageOf(number));
  reading = useReading({
    book: "book",
    places,
    pageCount: () => 3,
    loadPage: (number, signal) => loadPage(number, signal),
    linkTarget,
    onPageChange,
    onShown,
    onJumped,
  });
  screen = new TextPage();
  const { viewport } = screen;
  const show = viewport.show.bind(viewport);
  vi.spyOn(viewport, "show").mockImplementation((html) => {
    show(html);
    screen.layOut();
  });
  screen.scrolled.mockImplementation(() => reading.scrolled());
});

afterEach(() => {
  reading.close();
  screen.remove();
  vi.useRealTimers();
});

async function openAt(place: Place | null = null): Promise<void> {
  places.open.mockResolvedValue({ ...OPENED, place, own: place });
  await reading.open(screen.viewport, null);
}

function nothingRecorded(): void {
  for (const record of [places.move, places.jump, places.back, places.forward])
    expect(record).not.toHaveBeenCalled();
}

describe("opening", () => {
  test("shows the place and stores nothing", async () => {
    await openAt(at(2, 40));
    expect(reading.page.value).toBe(2);
    expect(screen.viewport.place().word).toBe(40);
    expect(reading.textEndPage.value).toBe(1);
    nothingRecorded();
  });

  test("of a book not read yet shows its beginning", async () => {
    await openAt();
    expect([reading.page.value, reading.word.value]).toEqual([1, 0]);
    nothingRecorded();
  });

  test("at a page that is no more shows the end of the last one and stores nothing", async () => {
    await openAt(at(9, 40));
    expect([reading.page.value, reading.word.value]).toEqual([3, 99]);
    nothingRecorded();
  });

  test("at a page named by the address is a jump from the place", async () => {
    places.open.mockResolvedValue({ ...OPENED, place: at(1, 50) });
    await reading.open(screen.viewport, 3);
    expect(reading.page.value).toBe(3);
    expect(places.jump).toHaveBeenCalledWith("book", at(1, 50), at(3));
  });

  test("another device's place says so, until the page is left", async () => {
    const from = onComputer(at(3, 30));
    places.open.mockResolvedValue({ ...OPENED, place: at(3, 30), from, own: at(1, 5) });
    await reading.open(screen.viewport, null);
    expect(reading.notice.value).toEqual({ opened: true, place: from, own: at(1, 5) });
    await reading.next();
    expect(reading.notice.value).not.toBeNull();
    while (reading.page.value === 3) await reading.previous();
    expect(reading.notice.value).toBeNull();
  });

  test("another device's place opens beyond the pages this device knows of", async () => {
    const from = onComputer(at(5, 30));
    places.open.mockResolvedValue({ ...OPENED, place: at(5, 30), from, own: at(1, 5) });
    await reading.open(screen.viewport, null);
    expect([reading.page.value, reading.word.value]).toEqual([5, 30]);
    nothingRecorded();
  });

  test("a place told of later is only offered", async () => {
    const late = onComputer(at(3, 30));
    places.open.mockResolvedValue({ ...OPENED, place: at(1, 5), offer: Promise.resolve(late) });
    await reading.open(screen.viewport, null);
    await flush();
    expect(reading.page.value).toBe(1);
    expect(reading.notice.value).toEqual({ opened: false, place: late, own: null });
  });

  test("fails only when the page cannot be had at all", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    loadPage.mockRejectedValue(new Error("no such page"));
    await openAt();
    expect(reading.failed.value).toBe(true);
  });
});

describe("while the book opens", () => {
  const FOUND: Opening = { ...OPENED, place: at(3, 75), own: at(3, 75) };
  let answerPlaces: (opening: Opening) => void;
  let answerPage: (page: Page) => void;

  beforeEach(() => {
    places.open.mockReturnValue(new Promise((settle) => (answerPlaces = settle)));
    loadPage.mockReturnValueOnce(new Promise((settle) => (answerPage = settle)));
    places.backTarget.mockReturnValue(at(1));
    places.forwardTarget.mockReturnValue(at(2));
  });
  afterEach(() => places.forwardTarget.mockReturnValue(null));

  const moves: [string, () => unknown][] = [
    ["next", () => reading.next()],
    ["previous", () => reading.previous()],
    ["back", () => reading.back()],
    ["forward", () => reading.forward()],
    ["a new page of the text", () => reading.reload()],
    ["scrolling", () => screen.scrollByHand(40)],
    ["scrolling and closing", () => (screen.scrollByHand(40), dispatchEvent(new Event("pagehide")))],
  ];

  test.each(moves)("%s stores nothing and changes nothing", async (_, move) => {
    const opening = reading.open(screen.viewport, null);
    move();
    await flush();
    answerPlaces(FOUND);
    await flush();
    move();
    await flush();
    answerPage(pageOf(3));
    await opening;
    await new Promise((settle) => setTimeout(settle, 300));
    expect([reading.page.value, screen.viewport.place().word]).toEqual([3, 75]);
    nothingRecorded();
  });

  test("a jump waits for the place only and leaves from it; the last one counts", async () => {
    const opening = reading.open(screen.viewport, null);
    const first = reading.jump(at(1));
    const last = reading.jump(at(2, 7));
    await flush();
    expect(loadPage).not.toHaveBeenCalled();
    answerPlaces(FOUND);
    expect([await first, await last]).toEqual([false, true]);
    answerPage(pageOf(3));
    expect(await opening).toBe(false);
    expect([reading.page.value, reading.word.value]).toEqual([2, 7]);
    expect(places.jump).toHaveBeenCalledTimes(1);
    expect(places.jump).toHaveBeenCalledWith("book", at(3, 75), at(2, 7));
    expect(places.move).not.toHaveBeenCalled();
    expect(reading.failed.value).toBe(false);
  });

  test("a jump goes though the opened page cannot be had; then moves count", async () => {
    const opening = reading.open(screen.viewport, null);
    answerPlaces(FOUND);
    await flush();
    void reading.next();
    expect(await reading.jump(at(1))).toBe(true);
    answerPage(pageOf(3));
    expect(await opening).toBe(false);
    expect(reading.page.value).toBe(1);
    expect(places.jump).toHaveBeenCalledWith("book", at(3, 75), at(1));
    await reading.next();
    expect(places.move).toHaveBeenCalledWith("book", at(1, 20));
  });

  test("so does one after the book could not be opened", async () => {
    loadPage.mockReset();
    loadPage.mockRejectedValueOnce(new Error("no such page"));
    loadPage.mockRejectedValueOnce(new Error("no such page"));
    loadPage.mockImplementation(async (number) => pageOf(number));
    const opening = reading.open(screen.viewport, null);
    answerPlaces(FOUND);
    await opening;
    expect(await reading.jump(at(2))).toBe(false);
    expect(reading.failed.value).toBe(true);
    nothingRecorded();
    expect(await reading.jump(at(1))).toBe(true);
    expect(reading.failed.value).toBe(false);
    expect(places.jump).toHaveBeenCalledWith("book", at(3, 75), at(1));
  });
});

describe("a page shown anew", () => {
  test("stays at its place and stores nothing", async () => {
    await openAt(at(2, 40));
    loadPage.mockResolvedValueOnce({ ...pageOf(2), version: "v2" });
    await reading.reload();
    expect(onShown).toHaveBeenLastCalledWith(expect.objectContaining({ version: "v2" }));
    expect([reading.page.value, screen.viewport.place().word]).toEqual([2, 40]);
    nothingRecorded();
  });

  test("does not hold up a page on its way", async () => {
    await openAt();
    const jump = reading.jump(at(3));
    await reading.reload();
    expect(await jump).toBe(true);
    expect(reading.page.value).toBe(3);
  });

  test("by a jump within the page is told of too", async () => {
    await openAt(at(2, 40));
    onShown.mockClear();
    await reading.jump(at(2, 10));
    expect(onShown).toHaveBeenCalledTimes(1);
  });
});

describe("turning", () => {
  test("within a page stores the first word of the new screen", async () => {
    await openAt();
    await reading.next();
    expect(places.move).toHaveBeenLastCalledWith("book", at(1, 20));
    expect(loadPage).toHaveBeenCalledTimes(1);
    await reading.previous();
    expect(places.move).toHaveBeenLastCalledWith("book", at(1, 0));
  });

  test("past the end of a page shows the next one, and back its end", async () => {
    await openAt(at(1, 95));
    await reading.next();
    expect(places.move).toHaveBeenLastCalledWith("book", at(2));
    expect(onPageChange).toHaveBeenCalled();
    await reading.previous();
    expect(places.move).toHaveBeenLastCalledWith("book", at(1, 75));
    expect(screen.viewport.visibleRange()?.last).toBe(99);
  });

  test("past both ends of the book does nothing", async () => {
    await openAt(at(3, 95));
    await reading.next();
    expect([reading.page.value, screen.viewport.place().word]).toEqual([3, 95]);
    await openAt(at(1));
    await reading.previous();
    nothingRecorded();
  });

  test("a page that cannot be had leaves the old page and place", async () => {
    await openAt(at(1, 95));
    loadPage.mockRejectedValue(new Error("no such page"));
    await reading.next();
    expect(reading.page.value).toBe(1);
    expect(reading.loading.value).toBeNull();
    expect(reading.failed.value).toBe(false);
    nothingRecorded();
  });

  test("an answer for an earlier request is dropped", async () => {
    await openAt();
    const answers: Record<number, (page: Page) => void> = {};
    loadPage.mockImplementation((number) => new Promise((settle) => (answers[number] = settle)));
    const first = reading.jump(at(2));
    const second = reading.jump(at(3));
    answers[3](pageOf(3));
    expect(await second).toBe(true);
    answers[2](pageOf(2));
    expect(await first).toBe(false);
    expect(reading.page.value).toBe(3);
    expect(places.jump).toHaveBeenCalledTimes(1);
  });
});

describe("scrolling", () => {
  beforeEach(async () => {
    await openAt();
    vi.useFakeTimers();
  });

  test("stores the place at once, then at most every 250 ms, and the last one", () => {
    const storedAt: number[] = [];
    const start = Date.now();
    places.move.mockImplementation(async () => storedAt.push(Date.now() - start) > 0);
    for (let step = 1; step <= 10; step++) {
      screen.scrollByHand(step * LINE);
      if (step === 1) expect(places.move).toHaveBeenCalledWith("book", at(1, 5));
      vi.advanceTimersByTime(50);
    }
    vi.advanceTimersByTime(1000);
    expect(storedAt).toEqual([0, 250, 500]);
    expect(places.move).toHaveBeenLastCalledWith("book", at(1, 50));
    screen.scrollByHand(LINE);
    expect(places.move).toHaveBeenLastCalledWith("book", at(1, 5));
  });

  test("another layout right after a stored scroll stores nothing", async () => {
    screen.scrollByHand(10 * LINE);
    expect(places.move).toHaveBeenCalledTimes(1);
    // Word 50 is now inside the line of word 49.
    screen.perLine = 7;
    window.dispatchEvent(new Event("resize"));
    screen.viewport.realign();
    expect(screen.viewport.place().word).toBe(49);
    vi.advanceTimersByTime(1000);
    expect(places.move).toHaveBeenCalledTimes(1);
    await reading.jump(at(3));
    expect(places.jump).toHaveBeenCalledWith("book", at(1, 50), at(3));
  });

  test("by code stores nothing", () => {
    screen.scrollByCode(200);
    vi.advanceTimersByTime(1000);
    nothingRecorded();
  });

  test.each([
    ["pagehide", () => window.dispatchEvent(new Event("pagehide"))],
    ["freeze", () => document.dispatchEvent(new Event("freeze"))],
    ["closing the book", () => reading.close()],
    [
      "hiding",
      () => {
        vi.spyOn(document, "visibilityState", "get").mockReturnValueOnce("hidden");
        document.dispatchEvent(new Event("visibilitychange"));
      },
    ],
  ])("is stored at once on %s", (_, leave) => {
    screen.scrollByHand(LINE);
    screen.scrollByHand(3 * LINE);
    leave();
    expect(places.move).toHaveBeenCalledWith("book", at(1, 15));
  });
});

describe("jumps", () => {
  test("store the exact place being left, though it was scrolled to only now", async () => {
    await openAt();
    screen.scrollByHand(LINE);
    screen.scrollByHand(4 * LINE);
    expect(await reading.jump(at(3, 60))).toBe(true);
    expect(places.jump).toHaveBeenCalledWith("book", at(1, 20), at(3, 60));
    expect(places.move).toHaveBeenCalledTimes(1);
    expect(onJumped).toHaveBeenCalledTimes(1);
  });

  test("back and forward store it as well, and go where the history leads", async () => {
    await openAt(at(2));
    places.backTarget.mockReturnValue(at(1, 35));
    screen.scrollByHand(LINE);
    screen.scrollByHand(4 * LINE);
    expect(await reading.back()).toBe(true);
    expect(places.back).toHaveBeenCalledWith("book", at(2, 20));
    expect(screen.viewport.place().word).toBe(35);
    expect(reading.canGoBack.value).toBe(true);
    expect(await reading.forward()).toBe(false);
    places.forwardTarget.mockReturnValueOnce(at(2, 20));
    expect(await reading.forward()).toBe(true);
    expect(places.forward).toHaveBeenCalledWith("book", at(1, 35));
  });

  test("a link of the book is a jump; an unknown one does nothing", async () => {
    await openAt();
    await reading.followLink("#two");
    expect(places.jump).toHaveBeenCalledWith("book", at(1), at(2, 7));
    await reading.followLink("#nowhere");
    expect(places.jump).toHaveBeenCalledTimes(1);
  });

  test("to a page that cannot be had stores nothing", async () => {
    await openAt();
    loadPage.mockRejectedValue(new Error("no such page"));
    expect(await reading.jump(at(2))).toBe(false);
    nothingRecorded();
    expect(onJumped).not.toHaveBeenCalled();
  });
});
