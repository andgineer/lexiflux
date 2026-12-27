import { vi } from "vitest";
import { Unreachable } from "../../src/api";
import type { Connection } from "../../src/reader/connection";
import { Viewport } from "../../src/reader/viewport";

export const LINE = 20;

/** A text area with a layout: `perLine` words a line, the lines of `LINE` px below each other. */
export class TextPage {
  readonly scroller = document.createElement("div");
  readonly words = document.createElement("div");
  readonly space = document.createElement("div");
  readonly viewport: Viewport;
  readonly scrolled = vi.fn();
  readonly viewed = vi.fn();
  height: number;
  /** Px above the first line, as of a picture. */
  above = 0;
  /** Px below the last line, as the margin of a paragraph. */
  below = 0;

  constructor(
    height = 100,
    public perLine = 5,
  ) {
    this.height = height;
    this.scroller.append(this.words, this.space);
    document.body.append(this.scroller);
    let top = 0;
    Object.defineProperties(this.scroller, {
      clientHeight: { get: () => this.height },
      clientWidth: { get: () => 100 },
      scrollTop: {
        get: () => top,
        set: (value: number) => {
          const room = this.#textHeight() + (parseFloat(this.space.style.height) || 0);
          top = Math.min(Math.max(value, 0), Math.max(room - this.height, 0));
        },
      },
    });
    this.scroller.getBoundingClientRect = () => new DOMRect(0, 0, 100, this.height);
    this.words.getBoundingClientRect = () => new DOMRect(0, -top, 100, this.#textHeight());
    this.viewport = new Viewport(this, this.scrolled, this.viewed);
  }

  #textHeight(): number {
    const count = this.words.querySelectorAll(".word").length;
    return this.above + Math.ceil(count / this.perLine) * LINE + this.below;
  }

  layOut(): void {
    this.words.querySelectorAll<HTMLElement>(".word").forEach((word, index) => {
      word.getBoundingClientRect = () => {
        const y = this.above + Math.floor(index / this.perLine) * LINE - this.scroller.scrollTop;
        const width = 100 / this.perLine;
        return new DOMRect((index % this.perLine) * width, y, width - 1, LINE);
      };
    });
  }

  show(html: string): void {
    this.viewport.show(html);
    this.layOut();
  }

  scrollByHand(top: number): void {
    this.scroller.dispatchEvent(new Event("wheel"));
    this.scroller.scrollTop = top;
    this.scroller.dispatchEvent(new Event("scroll"));
  }

  scrollByCode(top: number): void {
    this.scroller.scrollTop = top;
    this.scroller.dispatchEvent(new Event("scroll"));
  }

  remove(): void {
    this.viewport.destroy();
    this.scroller.remove();
  }
}

export function wordsHtml(ids: Iterable<number>, text = (id: number) => `w${id}`): string {
  return [...ids].map((id) => `<span id="word-${id}" class="word">${text(id)}</span>`).join(" ");
}

export function count(size: number): number[] {
  return Array.from({ length: size }, (_, index) => index);
}

export type Answer = (url: string, init: RequestInit) => Response | Promise<Response>;

/** A server that a test can put out of reach. */
export class TestConnection implements Connection {
  reachable = true;
  readonly calls: { url: string; init: RequestInit }[] = [];
  #waiting: (() => void)[] = [];

  constructor(public answer: Answer = () => new Response("{}")) {}

  online = (): boolean => this.reachable;

  send = async (url: string, init: RequestInit = {}): Promise<Response> => {
    if (!this.reachable) throw new Unreachable("offline");
    this.calls.push({ url, init });
    return await this.answer(url, init);
  };

  returned = (signal: AbortSignal): Promise<void> =>
    new Promise((resolve, reject) => {
      signal.throwIfAborted();
      signal.addEventListener("abort", () => reject(signal.reason));
      this.#waiting.push(resolve);
    });

  restore(): void {
    this.reachable = true;
    for (const resolve of this.#waiting.splice(0)) resolve();
  }

  to(path: string): { url: string; init: RequestInit }[] {
    return this.calls.filter(({ url }) => url.split("?")[0] === path);
  }
}

export const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
