import { afterEach, describe, expect, test } from "vitest";
import { count, LINE, TextPage, wordsHtml } from "../support/textPage";

let page: TextPage;

function open(ids: Iterable<number> = count(100), height = 100): TextPage {
  page = new TextPage(height);
  page.show(wordsHtml(ids));
  return page;
}

afterEach(() => page.remove());

function popup(top: number, bottom: number): HTMLElement {
  const element = document.createElement("span");
  element.className = "translation-span";
  element.getBoundingClientRect = () =>
    new DOMRect(0, top - page.scroller.scrollTop, 50, bottom - top);
  page.words.append(element);
  return element;
}

describe("the place on the screen", () => {
  test("is the first word that starts on the screen", () => {
    const { viewport } = open();
    expect(viewport.place()).toEqual({ word: 0, scroll: 0 });
    page.scroller.scrollTop = 2 * LINE;
    expect(viewport.place()).toEqual({ word: 10, scroll: 0 });
    page.scroller.scrollTop = 2 * LINE + 5;
    expect(viewport.place()).toEqual({ word: 15, scroll: 0 });
  });

  test("is the last word above when none starts on the screen, or else the first one", () => {
    const { viewport } = open(count(5));
    page.space.style.height = "500px";
    page.scroller.scrollTop = 200;
    expect(viewport.place().word).toBe(4);

    page.above = 1000;
    page.scroller.scrollTop = 0;
    expect(viewport.place().word).toBe(0);
  });

  test("without words is how far the page is scrolled", () => {
    const { viewport } = open([]);
    page.above = 300;
    page.scroller.scrollTop = 50;
    expect(viewport.place()).toEqual({ word: -1, scroll: 0.25 });
    expect(viewport.goTo({ word: -1, scroll: 0.5 })).toEqual({ word: -1, scroll: 0.5 });
    expect(page.scroller.scrollTop).toBe(100);
  });

  test("going to a word puts it on the top line, also at the end of the page", () => {
    const { viewport } = open();
    expect(viewport.goTo({ word: 42, scroll: 0 })).toEqual({ word: 42, scroll: 0 });
    expect(page.scroller.scrollTop).toBe(8 * LINE);
    viewport.goTo({ word: 99, scroll: 0 });
    expect(page.scroller.scrollTop).toBe(19 * LINE);
    expect(viewport.place().word).toBe(95);
  });

  test("going to the first word shows what stands above it", () => {
    const { viewport } = open();
    page.above = 60;
    viewport.goTo({ word: 0, scroll: 0 });
    expect(page.scroller.scrollTop).toBe(0);
  });

  test("a word that is no more gives the nearest earlier one", () => {
    const { viewport } = open();
    expect(viewport.goTo({ word: 500, scroll: 0 }).word).toBe(99);
    expect(viewport.goTo({ word: Infinity, scroll: 0 }).word).toBe(99);
  });
});

describe("a page whose word numbers have gaps", () => {
  // The words 3-52 were cleaned away with their markup.
  const ids = [0, 1, 2, ...count(60).map((id) => id + 53)];

  test("every place is that of a real word", () => {
    const { viewport } = open(ids);
    page.scroller.scrollTop = LINE;
    expect(viewport.place().word).toBe(ids[5]);
    expect(viewport.goTo({ word: 20, scroll: 0 }).word).toBe(2);
    expect(viewport.goTo({ word: 60, scroll: 0 }).word).toBe(60);
    expect(page.scroller.scrollTop).toBe(2 * LINE);
  });

  test("so are the visible words, the neighbours and the last words", () => {
    const { viewport } = open(ids);
    expect(viewport.visibleRange()).toEqual({ first: 0, last: ids[24] });
    expect(viewport.neighbours(2, 2)).toEqual([1, 53]);
    expect(viewport.neighbours(0, 2)).toEqual([53]);
    expect(viewport.wordsUpTo(54, 4)).toEqual(["w1", "w2", "w53", "w54"]);
    expect(viewport.wordsUpTo(30, 2)).toEqual(["w1", "w2"]);
    expect(viewport.rangeText({ first: 1, last: 53 })).toBe("w1 w2 w53");
  });

  test("turning screens reaches the end and comes back", () => {
    const { viewport } = open(ids);
    let screens = 0;
    while (viewport.screenDown()) screens++;
    expect(screens).toBeGreaterThan(1);
    expect(viewport.visibleRange()?.last).toBe(ids[ids.length - 1]);
    while (viewport.screenUp()) screens--;
    expect(viewport.place().word).toBe(0);
  });
});

describe("turning screens", () => {
  test("down keeps the last line and stops at the end of the text", () => {
    const { viewport } = open(count(40));
    expect(viewport.screenDown()).toBe(true);
    expect(viewport.place().word).toBe(20);
    expect(viewport.visibleRange()?.last).toBe(39);
    expect(viewport.screenDown()).toBe(false);
  });

  test("down does not turn to an empty screen when only the margin below the text is left", () => {
    const { viewport } = open(count(40));
    page.below = 30;
    page.scrollByHand(3 * LINE);
    expect(viewport.visibleRange()?.last).toBe(39);
    expect(viewport.screenDown()).toBe(false);
    expect(page.scroller.scrollTop).toBe(3 * LINE);
  });

  test("a line cut by the top edge goes on the top line of the next screen", () => {
    const { viewport } = open(count(200), 95);
    viewport.screenDown();
    // 75 px down cut the fourth line, which was wholly seen before.
    expect(page.scroller.scrollTop).toBe(4 * LINE);
  });

  test("up stops at the beginning", () => {
    const { viewport } = open();
    page.scroller.scrollTop = LINE;
    expect(viewport.screenUp()).toBe(true);
    expect(page.scroller.scrollTop).toBe(0);
    expect(viewport.screenUp()).toBe(false);
  });

  test("up moves though a line is taller than half the screen and the scroll is rounded", () => {
    const { viewport } = open(count(100), 30);
    page.scroller.scrollTop = 2 * LINE + 0.4;
    viewport.screenUp();
    expect(page.scroller.scrollTop).toBeLessThan(2 * LINE - 1);
  });

  test("to the end shows the last words", () => {
    const { viewport } = open();
    viewport.toEnd();
    expect(viewport.visibleRange()).toEqual({ first: 75, last: 99 });
  });
});

describe("the visible words", () => {
  test("are only the wholly visible ones: a line cut by an edge does not count", () => {
    const { viewport } = open();
    page.scroller.scrollTop = 5;
    expect(viewport.visibleRange()).toEqual({ first: 5, last: 24 });
  });

  test("a word beyond the window is not visible even inside the scroller", () => {
    const { viewport } = open(count(1000), window.innerHeight + 100);
    const lines = Math.floor(window.innerHeight / LINE);
    expect(viewport.visibleRange()).toEqual({ first: 0, last: lines * 5 - 1 });
  });

  test("there are none when no word is wholly visible", () => {
    const { viewport } = open(count(20), LINE - 5);
    expect(viewport.visibleRange()).toBeNull();
  });
});

describe("scrolling", () => {
  test("is told only after input of the reader", () => {
    open();
    page.scrollByCode(40);
    expect(page.scrolled).not.toHaveBeenCalled();
    expect(page.viewed).toHaveBeenCalled();
    page.scrollByHand(60);
    expect(page.scrolled).toHaveBeenCalled();
  });

  test("is told also when the reader returns to where code had put the text", () => {
    const { viewport } = open();
    viewport.goTo({ word: 0, scroll: 0 });
    page.scrollByHand(60);
    page.scrolled.mockClear();
    page.scrollByHand(0);
    expect(page.scrolled).toHaveBeenCalled();
  });

  test("by code ends the effect of the input before it", () => {
    const { viewport } = open();
    page.scrollByHand(60);
    viewport.goTo({ word: 50, scroll: 0 });
    page.scroller.dispatchEvent(new Event("scroll"));
    expect(page.scrolled).toHaveBeenCalledTimes(1);
  });
});

describe("another layout", () => {
  test("keeps the word where it was and tells no scroll", () => {
    const { viewport } = open(count(200));
    page.scrollByHand(10 * LINE);
    page.scrolled.mockClear();
    page.perLine = 4;
    page.height = 60;

    window.dispatchEvent(new Event("resize"));
    page.scroller.dispatchEvent(new Event("scroll"));

    expect(page.scroller.scrollTop).toBe(12 * LINE);
    expect(viewport.visibleRange()?.first).toBe(48);
    expect(page.scrolled).not.toHaveBeenCalled();
    page.perLine = 5;
    viewport.realign();
    expect(viewport.place().word).toBe(50);
  });

  test("a late picture above does not move the text", () => {
    open(count(200));
    page.scrollByHand(10 * LINE);
    page.words.insertAdjacentHTML("afterbegin", "<img>");
    page.above = 70;
    page.words.querySelector("img")?.dispatchEvent(new Event("load"));
    expect(page.scroller.scrollTop).toBe(10 * LINE + 70);
    expect(page.scrolled).toHaveBeenCalledTimes(1);
  });

  test("the same size moves nothing", () => {
    const { viewport } = open();
    page.scrollByCode(35);
    viewport.realign();
    page.scrollByCode(35);
    viewport.fit();
    expect(page.scroller.scrollTop).toBe(35);
  });
});

describe("popups", () => {
  test("one cut by the top edge is moved into view", () => {
    const { viewport } = open();
    page.scroller.scrollTop = 50;
    popup(40, 70);
    viewport.showCutPopups();
    expect(page.scroller.scrollTop).toBe(40);
  });

  test("the bottom of one is shown, but never at the cost of its top", () => {
    const { viewport } = open();
    viewport.showBottom(popup(80, 130));
    expect(page.scroller.scrollTop).toBe(30);
    viewport.showBottom(popup(100, 400));
    expect(page.scroller.scrollTop).toBe(100);
  });
});
