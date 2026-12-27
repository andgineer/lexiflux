export interface WordRange {
  first: number;
  last: number;
}

interface Box {
  top: number;
  left: number;
  bottom: number;
  right: number;
}

interface Piece {
  top: number;
  bottom: number;
  isWord: boolean;
}

export interface ViewportElements {
  scroller: HTMLElement;
  words: HTMLElement;
  /** Empty, below the text: gives room to put any word on the top line. */
  space: HTMLElement;
}

/** The place on a page. Without words on it the word is -1 and only `scroll` counts. */
export interface PagePlace {
  word: number;
  scroll: number;
}

// Sub-pixel scroll rounding must not make the word at the top edge count as cut.
const EDGE_TOLERANCE_PX = 1;
const DEFAULT_LINE_HEIGHT = 24;
const PICTURES = "img, svg, video, canvas";
const INPUTS = ["wheel", "touchmove", "pointerdown"] as const;

/** One page of a book on the screen. Knows nothing of other pages and of the server. */
export class Viewport {
  readonly scroller: HTMLElement;
  readonly words: HTMLElement;
  readonly #space: HTMLElement;
  readonly #onScroll: () => void;
  readonly #onView: () => void;
  /** The place to return to when the layout changes, and how far below the top edge it was. */
  #anchor: PagePlace & { offset: number } = { word: -1, scroll: 0, offset: 0 };
  /** The reader did something that can scroll since the last scroll made by code. */
  #input = false;
  /** Where code put the text: arriving there is no move of the reader. */
  #aligned: number | null = null;
  /** The text went somewhere before the browser told what the reader did. */
  #unexplained = false;
  #resized: ResizeObserver | null = null;
  #size = "";

  /**
   * `onScroll` is called when the reader scrolls, not when code does; `onView` whenever other text
   * may be on the screen.
   */
  constructor(
    { scroller, words, space }: ViewportElements,
    onScroll: () => void = () => {},
    onView: () => void = () => {},
  ) {
    this.scroller = scroller;
    this.words = words;
    this.#space = space;
    this.#onScroll = onScroll;
    this.#onView = onView;
    for (const type of INPUTS) scroller.addEventListener(type, this.#noteInput, { passive: true });
    document.addEventListener("keydown", this.#noteInput, true);
    scroller.addEventListener("scroll", this.#scrolled, { passive: true });
    // A late picture moves the text below it.
    words.addEventListener("load", this.realign, true);
    addEventListener("resize", this.fit);
    if (typeof ResizeObserver !== "undefined") {
      this.#resized = new ResizeObserver(this.fit);
      this.#resized.observe(scroller);
    }
  }

  destroy(): void {
    document.removeEventListener("keydown", this.#noteInput, true);
    removeEventListener("resize", this.fit);
    this.#resized?.disconnect();
  }

  readonly #noteInput = (event: Event): void => {
    this.#input = true;
    if (this.#unexplained && (event.type === "wheel" || event.type === "touchmove"))
      this.#scrolled();
  };

  readonly #scrolled = (): void => {
    const isAligned = this.scroller.scrollTop === this.#aligned;
    // Told once: the reader may scroll back to the same place.
    this.#aligned = null;
    this.#unexplained = !this.#input && !isAligned;
    if (this.#input && !isAligned) {
      this.#setAnchor();
      this.#onScroll();
    }
    this.#onView();
  };

  /** In the order of the text. Their numbers may have gaps: the markup of a page is cleaned. */
  #wordElements(): HTMLElement[] {
    return [...this.words.querySelectorAll<HTMLElement>(".word")];
  }

  word(id: number): HTMLElement | null {
    return this.words.querySelector<HTMLElement>(`#word-${id}`);
  }

  /** The words right before the first and right after the last one, where there are any. */
  neighbours(first: number, last: number): number[] {
    const ids = this.#wordElements().map(wordId);
    return [ids[ids.indexOf(first) - 1], ids[ids.indexOf(last) + 1]].filter(
      (id) => id !== undefined,
    );
  }

  /** The text of the last words up to this one. */
  wordsUpTo(last: number, count: number): string[] {
    const elements = this.#wordElements().filter((element) => wordId(element) <= last);
    return elements.slice(-count).map((element) => element.textContent ?? "");
  }

  rangeText({ first, last }: WordRange): string {
    const from = this.word(first);
    const to = this.word(last);
    if (!from || !to) return "";
    const range = document.createRange();
    range.setStartBefore(from);
    range.setEndAfter(to);
    return range.toString();
  }

  show(html: string): void {
    this.words.innerHTML = html;
    this.#scrollTo(0);
  }

  /** The exact place, or the nearest earlier one that exists; gives the one it took. */
  goTo(place: PagePlace): PagePlace {
    const elements = this.#wordElements();
    const word = elements.length
      ? wordId(elements.findLast((element) => wordId(element) <= place.word) ?? elements[0])
      : -1;
    const taken = { word, scroll: word === -1 ? place.scroll : 0 };
    this.#anchor = { ...taken, offset: 0 };
    this.#input = false;
    this.realign();
    return taken;
  }

  /** The first word that starts on the screen, else the last one above it. */
  place(): PagePlace {
    const elements = this.#wordElements().filter(isShown);
    if (!elements.length) {
      const room = this.#textHeight() - this.scroller.clientHeight;
      const scroll = room > 0 ? this.scroller.scrollTop / room : 0;
      return { word: -1, scroll: Math.min(Math.max(scroll, 0), 1) };
    }
    const { top, bottom } = this.#textArea();
    const first = elements.find((element) => {
      const rect = element.getBoundingClientRect();
      return rect.top >= top - EDGE_TOLERANCE_PX && rect.top < bottom;
    });
    const above = () =>
      elements.findLast((element) => element.getBoundingClientRect().top < top) ?? elements[0];
    return { word: wordId(first ?? above()), scroll: 0 };
  }

  /**
   * One screen down; false when the end of the text is already on the screen. Whatever was not
   * wholly seen before is on the new screen from its top.
   */
  screenDown(): boolean {
    const seenFrom = this.scroller.scrollTop;
    const seenTo = seenFrom + this.scroller.clientHeight;
    const pieces = this.#pieces();
    // The margin below the last line alone would be an empty screen.
    const end = pieces.length
      ? pieces.reduce((lowest, { bottom }) => Math.max(lowest, bottom), 0)
      : this.#textHeight();
    if (end <= seenTo + EDGE_TOLERANCE_PX) return false;
    const cut = pieces.filter(
      ({ top, bottom }) =>
        top > seenFrom + EDGE_TOLERANCE_PX && top < seenTo && bottom > seenTo + EDGE_TOLERANCE_PX,
    );
    const next = this.#wholeLine(pieces, seenFrom + this.#screenStep());
    this.#turnTo(Math.min(next, seenTo, ...cut.map(({ top }) => top)));
    return true;
  }

  /** One screen up; false when the beginning of the text is already on the screen. */
  screenUp(): boolean {
    const from = this.scroller.scrollTop;
    if (from <= 0) return false;
    const top = Math.max(from - this.#screenStep(), 0);
    const line = this.#wholeLine(this.#pieces(), top);
    this.#turnTo(line < from - EDGE_TOLERANCE_PX ? line : top);
    return true;
  }

  toEnd(): void {
    const top = Math.max(this.#textHeight() - this.scroller.clientHeight, 0);
    this.#turnTo(this.#wholeLine(this.#pieces(), top));
  }

  /** The words wholly visible. */
  visibleRange(): WordRange | null {
    const area = this.#textArea();
    if (area.bottom <= area.top || area.right <= area.left) return null;
    const visible = (element: HTMLElement) => {
      const rect = element.getBoundingClientRect();
      return (
        rect.top >= area.top - EDGE_TOLERANCE_PX &&
        rect.bottom <= area.bottom + EDGE_TOLERANCE_PX &&
        rect.left >= area.left - EDGE_TOLERANCE_PX &&
        rect.right <= area.right + EDGE_TOLERANCE_PX
      );
    };
    const seen = this.#wordElements().filter((element) => isShown(element) && visible(element));
    if (!seen.length) return null;
    return { first: wordId(seen[0]), last: wordId(seen[seen.length - 1]) };
  }

  /** After the text area may have got another size. */
  readonly fit = (): void => {
    if (this.#size !== this.#sizeNow()) this.realign();
  };

  /** Puts the text back where it was after the layout changed. */
  readonly realign = (): void => {
    const input = this.#input;
    this.#size = this.#sizeNow();
    const { word, scroll, offset } = this.#anchor;
    const element = word === -1 ? null : this.word(word);
    if (element) {
      const first = word === wordId(this.#wordElements()[0]) && offset === 0;
      const top = element.getBoundingClientRect().top - this.scroller.getBoundingClientRect().top;
      // What stands above the first word, a picture or a heading, belongs to its place.
      this.#scrollTo(first ? 0 : this.scroller.scrollTop + top - offset);
    } else {
      this.#scrollTo(scroll * Math.max(this.#textHeight() - this.scroller.clientHeight, 0));
    }
    this.showCutPopups();
    // The reader may be in the middle of scrolling.
    this.#input = input;
    this.#onView();
  };

  /** A popup cut by the top edge is moved into view. */
  showCutPopups(): void {
    const { top } = this.scroller.getBoundingClientRect();
    const cut = [...this.words.querySelectorAll(".translation-span")]
      .map((popup) => popup.getBoundingClientRect())
      .filter((rect) => rect.top < top && rect.bottom > top);
    if (!cut.length) return;
    const above = top - Math.min(...cut.map((rect) => rect.top));
    this.#scrollTo(this.scroller.scrollTop - above);
  }

  /** Scrolls down as little as needed, never past the top of the element. */
  showBottom(element: HTMLElement): void {
    const rect = element.getBoundingClientRect();
    const area = this.scroller.getBoundingClientRect();
    const hidden = Math.min(rect.bottom - area.bottom, rect.top - area.top);
    if (hidden > 0) this.#scrollTo(this.scroller.scrollTop + hidden);
  }

  #setAnchor(): void {
    const place = this.place();
    const element = place.word === -1 ? null : this.word(place.word);
    const top = this.scroller.getBoundingClientRect().top;
    const offset = element ? element.getBoundingClientRect().top - top : 0;
    this.#anchor = { ...place, offset };
  }

  #scrollTo(top: number): void {
    const room = Math.max(top + this.scroller.clientHeight - this.#textHeight(), 0);
    this.#space.style.height = `${Math.ceil(room)}px`;
    this.scroller.scrollTop = top;
    this.#input = false;
    this.#aligned = this.scroller.scrollTop;
    this.#unexplained = false;
  }

  #sizeNow(): string {
    return `${this.scroller.clientWidth}x${this.scroller.clientHeight}`;
  }

  #textHeight(): number {
    return this.words.getBoundingClientRect().height;
  }

  #screenStep(): number {
    const { top } = this.#textArea();
    const first = this.#wordElements().find((word) => word.getBoundingClientRect().bottom > top);
    const line = first?.getBoundingClientRect().height || DEFAULT_LINE_HEIGHT;
    return Math.max(this.scroller.clientHeight - line, this.scroller.clientHeight / 2);
  }

  /** What a screen should show whole, words and pictures, from the top of the text. */
  #pieces(): Piece[] {
    const zero = this.scroller.getBoundingClientRect().top - this.scroller.scrollTop;
    return [...this.words.querySelectorAll<HTMLElement>(`.word, ${PICTURES}`)]
      .filter(isShown)
      .map((element) => {
        const { top, bottom } = element.getBoundingClientRect();
        const isWord = element.classList.contains("word");
        return { top: top - zero, bottom: bottom - zero, isWord };
      });
  }

  /** `top`, or the next line when it would cut one of words. */
  #wholeLine(pieces: Piece[], top: number): number {
    const index = pieces.findIndex((piece) => piece.top >= top - EDGE_TOLERANCE_PX);
    const before = pieces[index - 1];
    return before?.isWord && before.bottom > top + EDGE_TOLERANCE_PX ? pieces[index].top : top;
  }

  #turnTo(top: number): void {
    this.#scrollTo(top);
    this.showCutPopups();
    this.#setAnchor();
  }

  #textArea(): Box {
    const rect = this.scroller.getBoundingClientRect();
    return {
      top: Math.max(rect.top, 0),
      left: Math.max(rect.left, 0),
      bottom: Math.min(rect.bottom, window.innerHeight),
      right: Math.min(rect.right, window.innerWidth),
    };
  }
}

export function wordId(element: Element): number {
  return Number(element.id.slice("word-".length));
}

/** A word in something folded has no box. */
function isShown(element: Element): boolean {
  const { width, height } = element.getBoundingClientRect();
  return width > 0 || height > 0;
}
