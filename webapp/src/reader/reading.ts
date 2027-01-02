import { ref, shallowRef } from "vue";
import type { Page, Target } from "../books/types";
import type { DevicePlace, Place, Places } from "../places/place";
import type { PagePlace, Viewport } from "./viewport";

const CAPTURE_MS = 250;

export interface ReadingOptions {
  book: string;
  places: Pick<
    Places,
    "open" | "move" | "jump" | "back" | "forward" | "backTarget" | "forwardTarget" | "leave"
  >;
  /** How many pages the book has; null while it is not known. */
  pageCount(): number | null;
  /** Waits for the connection if it has to; fails when the page cannot be had at all. */
  loadPage(number: number, signal: AbortSignal): Promise<Page>;
  linkTarget(href: string): Promise<Target | null>;
  /** Another page is about to replace the one on the screen. */
  onPageChange?(): void;
  /** A page was put on the screen, also the same one again. */
  onShown?(page: Page): void;
  /** A new page or screen is shown. */
  onMoved?(): void;
  onJumped?(): void;
}

/** What the reader is told about a place on another device. */
export interface PlaceNotice {
  /** False for a place the server told of after the book was opened: it is only offered. */
  opened: boolean;
  place: DevicePlace;
  /** Where this device stopped. */
  own: Place | null;
}

export type Reading = ReturnType<typeof useReading>;

/** The reader's moves in one book: shows the pages and gives every place to `places`. */
export function useReading(options: ReadingOptions) {
  const { book, places } = options;
  const page = ref(0);
  const word = ref(0);
  const textEndPage = ref<number | null>(null);
  /** The page being waited for. */
  const loading = ref<number | null>(null);
  const canGoBack = ref(false);
  const canGoForward = ref(false);
  const notice = shallowRef<PlaceNotice | null>(null);
  const failed = ref(false);

  let viewport: Viewport | null = null;
  let current: Place = { page: 1, word: 0, scroll: 0 };
  let capturing: ReturnType<typeof setTimeout> | undefined;
  /** The reader scrolled since the place was stored. Another layout alone is no move. */
  let unstored = false;
  let latest = new AbortController();
  /** False until a page is on the screen: before that only a jump has a place to move from. */
  let opened = false;
  /** The place to open is known, though its page may be long in coming. */
  let placeKnown = false;
  let settlePlace: () => void;
  const findingPlace = new Promise<void>((settle) => (settlePlace = settle));

  /** Every place of the reader's own moves is stored through here. */
  function store(write: () => Promise<boolean>): void {
    if (opened) void write();
  }

  function setCurrent(number: number, place: PagePlace): Place {
    current = { page: number, ...place };
    page.value = number;
    word.value = place.word;
    return current;
  }

  function historyChanged(): void {
    canGoBack.value = places.backTarget(book) !== null;
    canGoForward.value = places.forwardTarget(book) !== null;
  }

  /** The place on the screen now, also when it was scrolled to only a moment ago. */
  function exactPlace(): Place {
    if (!unstored || !viewport) return current;
    return { page: page.value, ...viewport.place() };
  }

  /** False when it was not shown: it cannot be had, or the reader went elsewhere meanwhile. */
  async function show(
    target: Place,
    record: (leaving: Place) => void,
    atEnd = false,
    count = options.pageCount(),
  ) {
    latest.abort();
    const mine = new AbortController();
    latest = mine;
    const number = Math.max(Math.min(target.page, count ?? target.page), 1);
    loading.value = number;
    failed.value = false;
    let loaded: Page;
    try {
      loaded = await options.loadPage(number, mine.signal);
    } catch {
      if (mine.signal.aborted) return false;
      loading.value = null;
      failed.value = page.value === 0;
      return false;
    }
    if (mine.signal.aborted || !viewport) return false;
    loading.value = null;
    const leaving = exactPlace();
    stopCapturing();
    options.onPageChange?.();
    viewport.show(loaded.html);
    options.onShown?.(loaded);
    textEndPage.value = loaded.textEndPage;
    if (atEnd) {
      viewport.toEnd();
      setCurrent(loaded.number, viewport.place());
    } else {
      // Of a page that is no more, the nearest earlier place is the end of the last one.
      const word = loaded.number < target.page ? Infinity : target.word;
      setCurrent(loaded.number, viewport.goTo({ word, scroll: target.scroll }));
    }
    opened = true;
    record(leaving);
    historyChanged();
    options.onMoved?.();
    return true;
  }

  const save = () => store(() => places.move(book, current));

  /** `target` when the address of the page names one: that counts as a jump. */
  async function open(on: Viewport, target: number | null): Promise<boolean> {
    viewport = on;
    const found = await places.open(book);
    const start = found.place ?? current;
    current = start;
    placeKnown = true;
    settlePlace();
    let shown: boolean;
    if (target === null) {
      // A place from the server may be on a page added since this device got its list of books.
      shown = await show(start, () => {}, false, found.from ? null : options.pageCount());
      if (shown && found.from)
        notice.value = { opened: true, place: found.from, own: found.own };
    } else {
      shown = await show({ page: target, word: 0, scroll: 0 }, () => {
        const { place } = found;
        if (place) store(() => places.jump(book, place, current));
        else save();
      });
    }
    void found.offer.then((place) => {
      if (place) notice.value = { opened: false, place, own: null };
    });
    return shown;
  }

  async function next(): Promise<void> {
    if (!opened) return;
    if (viewport?.screenDown()) return turned();
    const count = options.pageCount();
    if (count === null || page.value >= count) return;
    await turnTo({ page: page.value + 1, word: 0, scroll: 0 }, false);
  }

  async function previous(): Promise<void> {
    if (!opened) return;
    if (viewport?.screenUp()) return turned();
    if (page.value <= 1) return;
    await turnTo({ page: page.value - 1, word: 0, scroll: 0 }, true);
  }

  async function turnTo(target: Place, atEnd: boolean): Promise<void> {
    if (await show(target, save, atEnd)) forgetOpened();
  }

  function turned(): void {
    if (!viewport) return;
    // A page asked for before must not replace the screen turned to since.
    cancelLoading();
    stopCapturing();
    setCurrent(page.value, viewport.place());
    save();
    options.onMoved?.();
  }

  function cancelLoading(): void {
    latest.abort();
    loading.value = null;
  }

  /** "You stopped here" is true only until the page is left. */
  function forgetOpened(): void {
    if (notice.value?.opened) notice.value = null;
  }

  /** Goes also when the page to open cannot be had: the place left is then the one to open. */
  async function jump(target: Target & { scroll?: number }): Promise<boolean> {
    if (!placeKnown) await findingPlace;
    const shown = await show({ scroll: 0, ...target }, (leaving) => {
      store(() => places.jump(book, leaving, current));
    });
    if (shown) jumped();
    return shown;
  }

  async function back(): Promise<boolean> {
    const target = places.backTarget(book);
    return target !== null && step(target, (leaving) => places.back(book, leaving));
  }

  async function forward(): Promise<boolean> {
    const target = places.forwardTarget(book);
    return target !== null && step(target, (leaving) => places.forward(book, leaving));
  }

  async function step(target: Place, write: (leaving: Place) => Promise<boolean>) {
    if (!opened) return false;
    const shown = await show(target, (leaving) => store(() => write(leaving)));
    if (shown) jumped();
    return shown;
  }

  function jumped(): void {
    forgetOpened();
    options.onJumped?.();
  }

  async function followLink(href: string): Promise<void> {
    const target = await options.linkTarget(href).catch(() => null);
    if (target) await jump(target);
  }

  /** Shows the page anew where it is, because its text changed. That is no move. */
  async function reload(): Promise<void> {
    if (!opened || loading.value !== null) return;
    capture();
    await show(current, () => {});
  }

  /** Called by the viewport while the reader scrolls. */
  function scrolled(): void {
    if (!opened) return;
    unstored = true;
    if (capturing === undefined) captureScrolling();
  }

  function captureScrolling(): void {
    capturing = capture() ? setTimeout(captureScrolling, CAPTURE_MS) : undefined;
  }

  /** False when there was nothing to store. */
  function capture(): boolean {
    const place = exactPlace();
    unstored = false;
    if (place.word === current.word && place.scroll === current.scroll) return false;
    setCurrent(place.page, place);
    save();
    return true;
  }

  function stopCapturing(): void {
    clearTimeout(capturing);
    capturing = undefined;
    unstored = false;
  }

  function hidden(): void {
    if (document.visibilityState === "hidden") capture();
  }

  function leave(): void {
    capture();
    places.leave();
  }

  document.addEventListener("visibilitychange", hidden);
  document.addEventListener("freeze", capture);
  addEventListener("pagehide", leave);

  function close(): void {
    capture();
    stopCapturing();
    cancelLoading();
    viewport = null;
    document.removeEventListener("visibilitychange", hidden);
    document.removeEventListener("freeze", capture);
    removeEventListener("pagehide", leave);
  }

  return {
    page,
    word,
    textEndPage,
    loading,
    canGoBack,
    canGoForward,
    notice,
    failed,
    open,
    next,
    previous,
    jump,
    back,
    forward,
    followLink,
    reload,
    scrolled,
    close,
  };
}
