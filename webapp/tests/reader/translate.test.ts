import { afterEach, beforeEach, describe, expect, type MockInstance, test, vi } from "vitest";
import { flush } from "../support/textPage";
import { TranslatePage } from "../support/translatePage";

let page: TranslatePage;
let open: MockInstance<typeof window.open>;

beforeEach(() => {
  page = new TranslatePage();
  vi.spyOn(console, "error").mockImplementation(() => {});
  open = vi.spyOn(window, "open").mockReturnValue(null);
});

afterEach(() => {
  page.remove();
  vi.restoreAllMocks();
});

const wordIds = (call: { url: string }) =>
  new URL(call.url, "http://localhost").searchParams.get("word-ids");

describe("the popup", () => {
  test("asks for the translation of the words and for nothing else", async () => {
    page.select(1, 2);
    expect(page.popupText().querySelector(".spinner")).not.toBeNull();
    await flush();
    expect(page.connection.calls.map(({ url }) => url)).toEqual([
      "/translate?word-ids=1.2&book-code=test-book&book-page-number=5&lexical-article=0",
    ]);
    expect(page.popupText().innerHTML).toBe("Translated");
    expect(page.translate.selection).toMatchObject({
      ids: [1, 2],
      text: "w1 w2",
      translation: "Translated",
    });
  });

  test("closed gives the text back as it was and stops asking", async () => {
    const before = page.text.words.innerHTML;
    page.select(1, 2);
    await flush();
    page.translate.hide(page.popups()[0]);
    expect(page.text.words.innerHTML).toBe(before);
    expect(page.translate.selection).toBeNull();
    expect(page.translate.popup).toBeNull();
    expect(page.popups()).toEqual([]);
  });

  test("closed while it waits drops the answer", async () => {
    let answer = (_: Response): void => {};
    page.answer = () => new Promise((settle) => (answer = settle));
    page.select(1);
    await flush();
    page.translate.hide(page.popups()[0]);
    expect(page.connection.calls[0].init.signal?.aborted).toBe(true);
    answer(Response.json(page.translation));
    await flush();
    expect(page.popups()).toEqual([]);
    expect(page.saved.size).toBe(0);
  });

  test("closed leaves the articles about its words, and others can be opened", async () => {
    page.openArticle = "1";
    page.select(1, 2);
    await flush();
    page.streams[0].send({ event: "delta", text: "Article" }, { event: "done" });
    page.streams[0].end();
    await flush();
    const field = document.querySelector<HTMLInputElement>(".follow-up-field");
    if (field) field.value = "typed";

    page.translate.hide(page.popups()[0]);

    expect(page.translate.subject).toMatchObject({ text: "w1 w2", canPlay: false });
    expect(page.panel().textContent).toBe("Article");
    expect(document.querySelector<HTMLInputElement>(".follow-up-field")?.value).toBe("typed");
    page.translate.openArticle("2");
    await flush();
    expect(page.connection.to("/translate/stream").map(wordIds)).toEqual(["1.2", "1.2"]);
    page.translate.leavePage();
    expect(page.translate.subject).toBeNull();
  });

  test("over words of an older text asks nothing", async () => {
    page.textIsCurrent = async () => {
      page.translate.leavePage();
      return false;
    };
    page.openArticle = "1";
    page.select(1);
    await flush();
    expect(page.connection.calls).toEqual([]);
  });

  test("beside another one takes its words over", async () => {
    page.select(1, 2);
    page.select(3);
    expect(page.popups()).toHaveLength(1);
    expect(page.translate.selection?.ids).toEqual([1, 2, 3]);
    page.select(8);
    expect(page.popups()).toHaveLength(2);
    expect(page.translate.selection?.ids).toEqual([8]);
    await flush();
    expect(page.connection.calls.map(wordIds)).toEqual(["1.2.3", "8"]);
  });

  test("an older one closed leaves the latest selection", () => {
    page.select(1);
    page.select(8);
    page.translate.hide(page.popups()[0]);
    expect(page.translate.selection?.ids).toEqual([8]);
  });

  test("over a gap in the word numbers asks for real words only", async () => {
    page.remove();
    page = new TranslatePage([0, 1, 2, 7, 8, 9]);
    page.select(2, 7);
    await flush();
    page.select(8);
    await flush();
    expect(page.connection.calls.map(wordIds)).toEqual(["2.7", "2.7.8"]);
    expect(page.popups()).toHaveLength(1);
  });

  test("a selection only touching a word does not take it", () => {
    const range = document.createRange();
    range.setStart(page.text.viewport.word(3)?.firstChild as Node, 1);
    range.setEnd(page.text.viewport.word(5) as HTMLElement, 0);
    page.translate.select(range);
    expect(page.translate.selection?.ids).toEqual([3, 4]);
  });

  test("shows Markdown emphasis and lines, and other markup as text", async () => {
    page.translation = { article: "spring\n*noun:* **весна** <x>\n" };
    page.select(1);
    await flush();
    expect(page.popupText().innerHTML).toBe("spring<br><i>noun:</i> <b>весна</b> &lt;x&gt;");
    expect(page.translate.selection?.translation).toBe("spring");
  });

  test("shows a dictionary entry, which is no single translation", async () => {
    page.translation = {
      article: '<div class="wiktionary"><ol><li>весна &lt;x&gt;</li></ol></div>',
      html: true,
    };
    page.select(1);
    await flush();
    expect(page.popupText().querySelector("li")?.textContent).toBe("весна <x>");
    expect(page.translate.selection?.translation).toBeNull();
  });

  test("shows the server's error as HTML and does not keep it", async () => {
    page.translation = { article: '<div class="alert"><p>No key</p></div>', error: true };
    page.select(1);
    await flush();
    expect(page.popupText().querySelector(".alert p")?.textContent).toBe("No key");
    expect(page.saved.size).toBe(0);
  });

  test("a refusal says the translation failed", async () => {
    page.answer = () => new Response("", { status: 500 });
    page.select(1);
    await flush();
    expect(page.popupText().textContent).toBe("Translation failed");
  });

  test("a page turn stops everything", async () => {
    page.answer = () => new Promise(() => {});
    page.openArticle = "1";
    page.select(1);
    await flush();
    page.translate.leavePage();
    expect(page.connection.calls.map(({ init }) => init.signal?.aborted)).toEqual([true, true]);
    expect(page.translate.selection).toBeNull();
  });
});

describe("without a connection", () => {
  test("a translation seen before comes from the device", async () => {
    page.select(1);
    await flush();
    page.translate.hide(page.popups()[0]);
    page.connection.reachable = false;
    page.select(1);
    await flush();
    expect(page.popupText().textContent).toBe("Translated");
  });

  test("another one waits and comes by itself", async () => {
    page.connection.reachable = false;
    page.select(1);
    await flush();
    expect(page.popupText().textContent).toBe("Needs a connection");
    page.connection.restore();
    await flush();
    expect(page.popupText().textContent).toBe("Translated");
  });

  test("a proxy without its server counts as no connection", async () => {
    page.answer = () => new Response("", { status: 502 });
    page.select(1);
    await flush();
    expect(page.popupText().textContent).toBe("Needs a connection");
  });

  test("a popup closed while it waits asks no more", async () => {
    page.connection.reachable = false;
    page.select(1);
    await flush();
    page.translate.hide(page.popups()[0]);
    page.connection.restore();
    await flush();
    expect(page.connection.calls).toEqual([]);
  });
});

describe("articles", () => {
  const streams = () => page.connection.to("/translate/stream");

  async function article(): Promise<void> {
    page.select(1, 2);
    page.translate.openArticle("1");
    await flush();
  }

  test("are asked for only when opened; an open one follows the next word", async () => {
    page.select(1);
    await flush();
    expect(streams()).toEqual([]);
    page.translate.openArticle("1");
    page.openArticle = "1";
    await flush();
    page.select(5);
    await flush();
    expect(streams().map(({ url }) => url)).toEqual([
      "/translate/stream?word-ids=1&book-code=test-book&book-page-number=5&lexical-article=1",
      "/translate/stream?word-ids=5&book-code=test-book&book-page-number=5&lexical-article=1",
    ]);
  });

  test("without words nothing is asked", () => {
    page.translate.openArticle("1");
    expect(streams()).toEqual([]);
  });

  test("show that they load, then the text as it comes", async () => {
    await article();
    expect(page.panel().querySelector(".spinner")).not.toBeNull();
    const [stream] = page.streams;
    stream.send({ event: "delta", text: "**bo" });
    await flush();
    expect(page.panel().innerHTML).toBe("**bo");
    stream.send({ event: "delta", text: "ld** and *it*" });
    await flush();
    expect(page.panel().innerHTML).toBe("<b>bold</b> and <i>it</i>");
    stream.send({ event: "replace", text: "whole *answer*" }, { event: "delta", text: "!" });
    await flush();
    expect(page.panel().innerHTML).toBe("whole <i>answer</i>!");
  });

  test("one that is loaded or loading is not asked for again", async () => {
    await article();
    page.translate.openArticle("1");
    expect(streams()).toHaveLength(1);
    page.streams[0].send({ event: "delta", text: "answer" }, { event: "done" });
    page.streams[0].end();
    await flush();
    page.translate.openArticle("1");
    expect(streams()).toHaveLength(1);
    expect(page.panel().innerHTML).toBe("answer");
    expect(page.saved.get("1 5 1.2")).toEqual({ text: "answer" });
  });

  test("new words end the running one, and its late text is ignored", async () => {
    page.openArticle = "1";
    page.select(1);
    await flush();
    page.streams[0].send({ event: "delta", text: "old" });
    await flush();
    page.select(8);
    await flush();
    expect(streams().map(({ init }) => init.signal?.aborted)).toEqual([true, false]);
    page.streams[0].send({ event: "delta", text: "late" });
    page.streams[1].send({ event: "delta", text: "new" });
    await flush();
    page.streams[0].fail(new DOMException("aborted", "AbortError"));
    await flush();
    expect(page.panel().innerHTML).toBe("new");
  });

  const CUT = { event: "error", kind: "cut_off", html: '<div class="alert">cut off</div>' };
  const BUSY = { event: "error", kind: "busy", html: '<div class="alert">busy</div>' };

  test.each([
    ["a cut answer keeps its text", CUT, "partial", "cut off"],
    ["another error replaces the text", BUSY, "", "busy"],
  ])("%s; it can be loaded again", async (_, event, text, alert) => {
    await article();
    page.streams[0].send({ event: "delta", text: "partial" }, event, { event: "done" });
    page.streams[0].end();
    await flush();
    expect(page.panel().textContent).toBe(`${text}${alert}Load again`);
    expect(page.saved.has("1 5 1.2")).toBe(false);
    expect(document.querySelector(".follow-up-field")).toBeNull();

    page.panel().querySelector<HTMLButtonElement>(".article-retry")?.click();
    await flush();
    expect(streams()).toHaveLength(2);
    expect(page.panel().querySelector(".spinner")).not.toBeNull();
  });

  test("a stream that ends with no `done` was cut", async () => {
    await article();
    page.streams[0].send({ event: "delta", text: "*half*" });
    page.streams[0].end();
    await flush();
    expect(page.panel().innerHTML).toContain("<i>half</i>");
    expect(page.panel().textContent).toContain("The answer was cut off.");
  });

  test("a stream that ends with nothing, or a refusal, says it did not load", async () => {
    await article();
    page.streams[0].end();
    await flush();
    expect(page.panel().textContent).toContain("The article did not load.");
    page.answer = () => new Response("", { status: 500 });
    page.panel().querySelector<HTMLButtonElement>(".article-retry")?.click();
    await flush();
    expect(page.panel().textContent).toContain("The article did not load.");
    expect(page.panel().querySelector(".spinner")).toBeNull();
  });

  test("asked for offline waits and loads by itself", async () => {
    page.connection.reachable = false;
    await article();
    expect(page.panel().textContent).toContain("It loads by itself when the connection is back.");
    page.connection.restore();
    await flush();
    page.streams[0].send({ event: "delta", text: "answer" }, { event: "done" });
    page.streams[0].end();
    await flush();
    expect(page.panel().innerHTML).toBe("answer");
  });

  test("a connection lost before the first word is waited for", async () => {
    await article();
    page.streams[0].fail(new Error("dropped"));
    await flush();
    expect(page.panel().textContent).toContain("Needs a connection");
    page.connection.restore();
    await flush();
    expect(streams()).toHaveLength(2);
  });

  test("seen before come from the device while offline, with their question field", async () => {
    page.saved.set("1 5 1.2", { text: "*kept*" });
    page.connection.reachable = false;
    await article();
    expect(page.panel().innerHTML).toBe("<i>kept</i>");
    const field = document.querySelector<HTMLInputElement>(".follow-up-field");
    expect(field?.disabled).toBe(true);
    expect(field?.placeholder).toBe("Needs a connection");
  });

  test("a finished one gets a question field, which new words take away", async () => {
    await article();
    page.streams[0].send({ event: "delta", text: "Article" });
    await flush();
    expect(document.querySelector(".follow-up-field")).toBeNull();
    page.streams[0].send({ event: "done" });
    page.streams[0].end();
    await flush();
    expect(document.querySelector("#lexical-chat-1 .follow-up-field")).not.toBeNull();
    page.select(8);
    expect(document.querySelector(".follow-up-field")).toBeNull();
  });

  test("by settings that the app does not know is shown, not kept, and the app asks for them", async () => {
    page.settingsVersion = "old";
    await article();
    page.streams[0].send({ event: "delta", text: "New" }, { event: "done" });
    page.streams[0].end();
    await flush();
    expect(page.panel().textContent).toBe("New");
    expect(page.saved.size).toBe(0);
    expect(page.onOldSettings).toHaveBeenCalled();
  });

  test("by settings that were changed is written again", async () => {
    await article();
    page.streams[0].send({ event: "delta", text: "Old" }, { event: "done" });
    page.streams[0].end();
    await flush();
    page.translate.settingsChanged("1");
    expect(page.streams).toHaveLength(1);
    page.openArticle = "1";
    page.settingsVersion = "new";
    page.translate.settingsChanged("1");
    await flush();
    expect(page.streams).toHaveLength(2);
    expect(page.panel().textContent).not.toContain("Old");
  });

  test("under way by the new settings is not asked for again", async () => {
    page.settingsVersion = "old";
    page.answerVersion = "new";
    page.openArticle = "1";
    await article();
    page.streams[0].send({ event: "delta", text: "New" });
    await flush();
    page.settingsVersion = "new";
    page.translate.settingsChanged("1");
    page.streams[0].send({ event: "done" });
    page.streams[0].end();
    await flush();
    expect(page.streams).toHaveLength(1);
    expect(page.panel().textContent).toBe("New");
  });

  test.each([
    ["new", 1],
    ["old", 2],
  ])("asked for before the settings changed and written by the %s ones", async (version, asked) => {
    page.settingsVersion = "old";
    page.openArticle = "1";
    let answer = (): void => {};
    const usual = page.answer;
    page.answer = (url, init) => {
      const response = usual(url, init) as Response;
      if (!url.startsWith("/translate/stream") || page.streams.length > 1) return response;
      return new Promise((settle) => (answer = () => settle(response)));
    };
    page.answerVersion = version;
    await article();
    page.settingsVersion = "new";
    page.translate.settingsChanged("1");
    await flush();
    expect(page.streams).toHaveLength(1);
    answer();
    await flush();
    expect(page.streams).toHaveLength(asked);
  });

  test("a site opens in its own window, again with the button", async () => {
    await article();
    page.streams[0].send({ event: "site", url: "https://glosbe.com/x" }, { event: "done" });
    page.streams[0].end();
    await flush();
    const shown = ["https://glosbe.com/x", "Lexical-1", expect.any(String)];
    expect(open).toHaveBeenLastCalledWith(...shown);
    page.panel().querySelector<HTMLButtonElement>(".open-window")?.click();
    expect(open).toHaveBeenCalledTimes(2);
    expect(page.panel().querySelector("iframe")).toBeNull();
  });

  test("a site that is not to open at once waits for the button", async () => {
    await article();
    const url = "https://glosbe.com/x";
    page.streams[0].send({ event: "site", url, window: false }, { event: "done" });
    page.streams[0].end();
    await flush();
    expect(open).not.toHaveBeenCalled();
    page.panel().querySelector<HTMLButtonElement>(".open-window")?.click();
    expect(open).toHaveBeenCalledWith(url, "Lexical-1", expect.any(String));
  });
});
