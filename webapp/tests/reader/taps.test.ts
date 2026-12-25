import { beforeEach, describe, expect, test, vi } from "vitest";
import { handleClick, handleMouseUp } from "../../src/reader/taps";

const translate = {
  hide: vi.fn((popup: HTMLElement) => popup.remove()),
  select: vi.fn<(range: Range) => void>(),
};
const links = { follow: vi.fn(), openOutside: vi.fn() };

const POPUP = `<span class="translation-span" id="translation-word-1">
    <span class="original-text"><span class="word" id="word-1">note</span></span>
    <span class="translation-text"><span class="text">Pick another translator in</span></span>
  </span>`;

beforeEach(() => {
  vi.clearAllMocks();
  window.getSelection()?.removeAllRanges();
  document.body.innerHTML = `
    <span class="word" id="word-0">first</span> <i>gap</i>
    <a data-href="#note" href="javascript:void(0);" id="inside"><span class="word" id="word-5">link</span></a>
    <a href="https://example.com/x" id="outside"><b>site</b></a>`;
});

const find = (selector: string) => document.querySelector(selector) as HTMLElement;

function mouseUp(selector: string): boolean {
  const event = new MouseEvent("mouseup", { bubbles: true });
  Object.defineProperty(event, "target", { value: find(selector) });
  return handleMouseUp(event, translate);
}

function click(selector: string): MouseEvent {
  const event = new MouseEvent("click", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "target", { value: find(selector) });
  handleClick(event, links);
  return event;
}

/** Built in the page: the parser would split links inside links. */
function addPopup(parent: HTMLElement): void {
  parent.insertAdjacentHTML("beforeend", POPUP);
  const link = document.createElement("a");
  link.className = "alert-link";
  link.setAttribute("href", "/language-preferences/");
  find(".translation-text").append(link);
}

function select(from: string, to: string): void {
  const range = document.createRange();
  range.setStart(find(from), 0);
  range.setEndAfter(find(to));
  window.getSelection()?.addRange(range);
}

describe("a tap", () => {
  test("on a word selects this word", () => {
    mouseUp("#word-0");
    expect(translate.select).toHaveBeenCalledTimes(1);
    expect(translate.select.mock.calls[0][0].toString()).toBe("first");
  });

  test("between the words selects nothing", () => {
    mouseUp("i");
    expect(translate.select).not.toHaveBeenCalled();
  });

  test("on a word of a link follows the link and translates nothing", () => {
    mouseUp("#word-5");
    expect(translate.select).not.toHaveBeenCalled();
    expect(click("#word-5").defaultPrevented).toBe(true);
    expect(links.follow).toHaveBeenCalledWith("#note");
  });

  test.each([
    ["a part of a picture", '<map><area id="link" href="https://example.com/x"></map>'],
    ["a drawing", '<svg><a id="link" xlink:href="https://example.com/x"></a></svg>'],
    ["no protocol", '<a id="link" href="//example.com/x">x</a>'],
  ])("on a link of %s opens the site outside the reader", (_, html) => {
    document.body.innerHTML = html;
    expect(click("#link").defaultPrevented).toBe(true);
    expect(links.openOutside).toHaveBeenCalledWith(expect.stringMatching(/^https?:\/\/example.com\/x$/));
  });

  test("on a link to a site opens it outside the reader", () => {
    expect(click("#outside b").defaultPrevented).toBe(true);
    expect(links.openOutside).toHaveBeenCalledWith("https://example.com/x");
  });

  test("dragged over words selects them, also when it ends on a link", () => {
    select("#word-0", "#word-5");
    mouseUp("#word-5");
    click("#word-5");
    expect(translate.select.mock.calls[0][0].toString()).toContain("link");
    expect(links.follow).not.toHaveBeenCalled();
  });
});

describe.each(["body", "#inside"])("a tap on a popup in %s", (parent) => {
  beforeEach(() => addPopup(find(parent)));

  test("keeps the popup when it is on the popup's own link", () => {
    expect(mouseUp(".alert-link")).toBe(false);
    expect(translate.hide).not.toHaveBeenCalled();
    expect(click(".alert-link").defaultPrevented).toBe(false);
    expect(links.follow).not.toHaveBeenCalled();
  });

  test.each([".text", "#word-1"])("closes the popup when it is on %s", (selector) => {
    expect(mouseUp(selector)).toBe(true);
    expect(translate.hide).toHaveBeenCalledTimes(1);
    expect(find(".translation-span")).toBeNull();
    expect(translate.select).not.toHaveBeenCalled();
  });

  test("does not follow the book's link", () => {
    click("#word-1");
    expect(links.follow).not.toHaveBeenCalled();
  });
});
