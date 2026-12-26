import { vi } from "vitest";
import { FollowUps } from "../../src/reader/followUps";
import { Translate, type TranslationResponse } from "../../src/reader/translate";
import { ControlledStream } from "../reader/controlledStream";
import { type Answer, count, TestConnection, TextPage, wordsHtml } from "./textPage";

/** A page of words, its popups and two article panels, with answers given by the test. */
export class TranslatePage {
  readonly text = new TextPage(400);
  readonly connection = new TestConnection((url, init) => this.answer(url, init));
  readonly streams: ControlledStream[] = [];
  readonly saved = new Map<string, unknown>();
  readonly onChange = vi.fn();
  readonly onOldSettings = vi.fn();
  /** What the app knows; the answers have none. */
  settingsVersion: string | null = null;
  /** Of the settings that the server takes. */
  answerVersion: string | null = null;
  readonly translate: Translate;
  translation: TranslationResponse = { article: "Translated" };
  openArticle: string | null = null;
  textIsCurrent: (() => Promise<boolean>) | undefined;

  constructor(ids: Iterable<number> = count(20)) {
    this.text.show(wordsHtml(ids));
    const panels = document.createElement("div");
    panels.innerHTML = [1, 2]
      .map((n) => `<div id="lexical-content-${n}"></div><div id="lexical-chat-${n}"></div>`)
      .join("");
    document.body.append(panels);
    const key = (...parts: (string | number)[]) => parts.join(" ");
    this.translate = new Translate({
      bookCode: "test-book",
      page: () => 5,
      viewport: this.text.viewport,
      connection: this.connection,
      followUps: new FollowUps(this.connection, (n) => document.getElementById(`lexical-chat-${n}`)),
      openArticle: () => this.openArticle,
      content: (n) => document.getElementById(`lexical-content-${n}`),
      saved: async <T>(article: string, page: number, words: string) =>
        (this.saved.get(key(article, page, words)) as T | undefined) ?? null,
      save: (article, page, words, answer) => this.saved.set(key(article, page, words), answer),
      version: () => this.settingsVersion,
      onOldSettings: this.onOldSettings,
      onChange: this.onChange,
      textIsCurrent: () => this.textIsCurrent?.() ?? Promise.resolve(true),
    });
  }

  answer: Answer = (url) => {
    if (!url.startsWith("/translate/stream")) return Response.json(this.translation);
    const stream = new ControlledStream();
    stream.version = this.answerVersion;
    this.streams.push(stream);
    return stream.response;
  };

  select(first: number, last = first): void {
    const range = document.createRange();
    range.setStartBefore(this.text.viewport.word(first) as HTMLElement);
    range.setEndAfter(this.text.viewport.word(last) as HTMLElement);
    this.translate.select(range);
    this.text.layOut();
  }

  popups(): HTMLElement[] {
    return [...this.text.words.querySelectorAll<HTMLElement>(".translation-span")];
  }

  popupText(): HTMLElement {
    return this.text.words.querySelector(".translation-text") as HTMLElement;
  }

  panel(number = 1): HTMLElement {
    return document.getElementById(`lexical-content-${number}`) as HTMLElement;
  }

  remove(): void {
    this.translate.leavePage();
    this.text.remove();
    document.body.innerHTML = "";
  }
}
