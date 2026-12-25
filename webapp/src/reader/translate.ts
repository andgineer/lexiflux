import { Unreachable } from "../api";
import {
  type ArticleStreamEvent,
  CUT_OFF_ERROR,
  escapeHtml,
  markdownEmphasis,
  readNdjson,
} from "./articleStream";
import type { Connection } from "./connection";
import type { FollowUps } from "./followUps";
import { Pronunciation } from "./pronunciation";
import { TranslationSpanManager } from "./TranslationSpanManager";
import type { Viewport } from "./viewport";

export interface TranslationResponse {
  article?: string;
  error?: boolean;
  html?: boolean;
  pronounce?: boolean;
}

/** An article as it is kept on the device. */
export type SavedArticle = { text: string } | { url: string };

/** The words whose popup was opened last. */
export interface Selection {
  ids: number[];
  text: string;
  /** One line, for the articles about these words. */
  translation: string | null;
  canPlay: boolean;
  waitingForSound: boolean;
}

export interface TranslateEnv {
  bookCode: string;
  page(): number;
  viewport: Viewport;
  connection: Connection;
  followUps: FollowUps;
  /** The number of the article that is open, from 1, as a string. */
  openArticle(): string | null;
  content(article: string): HTMLElement | null;
  /** An answer opened on this device before; "0" is the translation. */
  saved<T>(article: string, page: number, words: string): Promise<T | null>;
  save(article: string, page: number, words: string, answer: unknown): void;
  /** The words or their popup changed. */
  onChange(): void;
  /** Settles when the words on the screen are those of the text: a page of an older one is left. */
  textIsCurrent(): Promise<unknown>;
}

const LINE_WIDTH_CHARS = 120;
const TRANSLATION = "0";
const SPINNER = '<span class="spinner" role="status" aria-label="Loading"></span>';
const WAITING_TRANSLATION = '<span class="needs-connection">Needs a connection</span>';
export const WAITING_ARTICLE =
  '<div class="article-waiting" role="status"><strong>Needs a connection</strong>' +
  "<p>You have not opened this on this device yet.</p>" +
  "<p>It loads by itself when the connection is back.</p></div>";
const RETRY = '<button type="button" class="article-retry">Load again</button>';
// Trimmed: `keep-line-breaks` panels render the surrounding newlines as blank lines.
const CUT_OFF_NOTICE =
  '<div class="alert alert-info" role="alert"><p>The answer was cut off.</p></div>';
const FAILED_NOTICE =
  '<div class="alert alert-danger" role="alert"><p>The article did not load.</p></div>';
const WINDOW_FEATURES =
  "location=no,menubar=no,toolbar=no,scrollbars=yes,width=800,height=600";

/** The popups over the selected words and the articles about the latest ones. */
export class Translate {
  readonly spans = new TranslationSpanManager();
  readonly #env: TranslateEnv;
  readonly #sounds: Pronunciation;
  readonly #loaded = new Set<string>();
  readonly #streams = new Map<string, AbortController>();
  readonly #requests = new Map<HTMLElement, AbortController>();
  readonly #windows = new Map<string, Window | null>();
  #popup: HTMLElement | null = null;
  #subject: Selection | null = null;

  constructor(env: TranslateEnv) {
    this.#env = env;
    this.#sounds = new Pronunciation(env.connection, () => this.#changed());
  }

  /** The words, while their popup is open. */
  get selection(): Selection | null {
    return this.#popup && this.#subject;
  }

  /** What the articles are about: the words stay when their popup is closed. */
  get subject(): Selection | null {
    return this.#subject;
  }

  /** The popup of the selection. */
  get popup(): HTMLElement | null {
    return this.#popup;
  }

  /** Opens a popup over the words; loads their article when one is open. */
  select(range: Range): void {
    const { viewport } = this.#env;
    const picked = this.#wordIdsOf(range);
    if (!picked.length) return;
    this.#forgetArticles();
    // Replaced at once: the closing of the old popup is not reported.
    this.#popup = null;
    const neighbours = viewport.neighbours(picked[0], picked[picked.length - 1]);
    const ids = this.spans.getExtendedWordIds(picked, neighbours);
    for (const spanId of this.spans.getAffectedSpans(picked, neighbours)) {
      const popup = viewport.words.querySelector<HTMLElement>(`#translation-word-${spanId}`);
      if (popup) this.hide(popup);
    }
    this.#translateInText(ids);
    const article = this.#env.openArticle();
    if (article) this.openArticle(article);
  }

  /** The article's button was tapped, or it is open when words are selected. */
  openArticle(article: string): void {
    if (!this.#subject || this.#loaded.has(article) || this.#streams.has(article)) return;
    const params = this.#params(this.#subject.ids, article);
    void this.#loadArticle(article, params);
  }

  playSelection(): void {
    this.#popup?.querySelector<HTMLButtonElement>(".pronounce-button")?.click();
  }

  hide(popup: HTMLElement): void {
    this.#requests.get(popup)?.abort();
    this.#requests.delete(popup);
    this.spans.removeSpan(spanIdOf(popup));
    this.#sounds.release(popup);
    const original = popup.querySelector(".original-text");
    popup.replaceWith(...(original?.childNodes ?? []));
    if (this.#popup !== popup || !this.#subject) return;
    this.#setSubject({ ...this.#subject, canPlay: false, waitingForSound: false }, null);
  }

  /** Before another page is shown. */
  leavePage(): void {
    this.#forgetArticles();
    if (this.#subject) this.#setSubject(null, null);
    for (const request of this.#requests.values()) request.abort();
    this.#requests.clear();
    this.#sounds.release(this.#env.viewport.words);
    this.spans.clear();
  }

  #forgetArticles(): void {
    for (const stream of this.#streams.values()) stream.abort();
    this.#streams.clear();
    this.#loaded.clear();
    this.#env.followUps.closeAll();
  }

  #setSubject(subject: Selection | null, popup: HTMLElement | null): void {
    this.#subject = subject;
    this.#popup = popup;
    this.#env.onChange();
  }

  #changed(): void {
    if (!this.#subject || !this.#popup) return;
    const button = this.#popup.querySelector<HTMLButtonElement>(".pronounce-button") ?? null;
    this.#subject = {
      ...this.#subject,
      canPlay: button !== null,
      waitingForSound: this.#sounds.isWaiting(button),
    };
    this.#env.onChange();
  }

  #params(wordIds: number[], article: string): URLSearchParams {
    return new URLSearchParams({
      "word-ids": wordIds.join("."),
      "book-code": this.#env.bookCode,
      "book-page-number": String(this.#env.page()),
      "lexical-article": article,
    });
  }

  /**
   * The server's answer; without a connection the one kept on the device, else the server's when
   * the connection is back.
   */
  async #answer<T>(
    params: URLSearchParams,
    ask: () => Promise<T>,
    signal: AbortSignal,
    onWait: () => void,
  ): Promise<{ answer: T; saved: boolean }> {
    const { connection } = this.#env;
    let reachable = connection.online();
    for (;;) {
      await this.#env.textIsCurrent();
      signal.throwIfAborted();
      if (reachable) {
        try {
          return { answer: await ask(), saved: false };
        } catch (err) {
          if (!(err instanceof Unreachable)) throw err;
        }
      }
      signal.throwIfAborted();
      const [article, page, words] = ["lexical-article", "book-page-number", "word-ids"].map(
        (name) => params.get(name) ?? "",
      );
      const saved = await this.#env.saved<T>(article, Number(page), words).catch(() => null);
      signal.throwIfAborted();
      if (saved) return { answer: saved, saved: true };
      onWait();
      await connection.returned(signal);
      reachable = true;
    }
  }

  #keep(params: URLSearchParams, answer: unknown): void {
    this.#env.save(
      params.get("lexical-article") ?? "",
      Number(params.get("book-page-number")),
      params.get("word-ids") ?? "",
      answer,
    );
  }

  #translateInText(ids: number[]): void {
    const { viewport, connection } = this.#env;
    const params = this.#params(ids, TRANSLATION);
    const popup = this.#createPopup(ids);
    const text = popup.querySelector(".original-text")?.textContent ?? "";
    this.spans.addSpan(ids);
    this.#setSubject(
      { ids, text, translation: null, canPlay: false, waitingForSound: false },
      popup,
    );
    viewport.showCutPopups();
    viewport.showBottom(popup);
    const request = new AbortController();
    this.#requests.set(popup, request);
    const ask = async (): Promise<TranslationResponse> => {
      const response = await connection.send(`/translate?${params}`, { signal: request.signal });
      if (isProxyError(response)) throw new Unreachable(response.url);
      if (!response.ok) throw new Error(`The translation failed with status ${response.status}`);
      return (await response.json()) as TranslationResponse;
    };
    const onWait = () => {
      translationText(popup).innerHTML = WAITING_TRANSLATION;
      viewport.showBottom(popup);
    };
    this.#answer(params, ask, request.signal, onWait)
      .then(({ answer, saved }) => {
        if (request.signal.aborted) return;
        if (!saved && answer.article && !answer.error) this.#keep(params, answer);
        this.#showTranslation(popup, answer, params);
      })
      .catch((error) => {
        if (request.signal.aborted) return;
        console.error("Error during translation:", error);
        this.#showTranslation(popup, {}, params);
      })
      .finally(() => {
        if (this.#requests.get(popup) === request) this.#requests.delete(popup);
      });
  }

  #createPopup(ids: number[]): HTMLElement {
    const { viewport } = this.#env;
    const range = document.createRange();
    range.setStartBefore(viewport.word(ids[0]) as HTMLElement);
    range.setEndAfter(viewport.word(ids[ids.length - 1]) as HTMLElement);
    const popup = document.createElement("span");
    popup.className = "translation-span";
    popup.id = `translation-word-${ids[0]}`;
    popup.innerHTML = `<span class="original-text"></span><span class="translation-text">${SPINNER}</span>`;
    popup.firstElementChild?.append(range.cloneContents());
    range.deleteContents();
    range.insertNode(popup);
    window.getSelection()?.removeAllRanges();
    return popup;
  }

  #showTranslation(popup: HTMLElement, data: TranslationResponse, params: URLSearchParams): void {
    const element = translationText(popup);
    if (data.article) {
      // Error HTML comes from the server's autoescaped template and dictionary HTML is escaped
      // as the server builds it; other article text is plain translator output.
      element.innerHTML =
        data.error || data.html
          ? data.article
          : markdownEmphasis(escapeHtml(data.article.trim())).replace(/\n/g, "<br>");
    } else {
      element.innerHTML = '<span class="translation-failed" role="alert">Translation failed</span>';
    }
    if (this.#popup === popup && this.#subject && data.article && !data.error)
      this.#subject.translation = oneLine(element);
    if (data.article && data.pronounce) {
      const button = this.#sounds.createButton(params);
      const word = element.querySelector(".wiktionary-word");
      if (word) word.after(" ", button);
      else element.append(" ", button);
    }
    if (this.#popup === popup) this.#changed();
    this.#env.viewport.showBottom(popup);
  }

  async #loadArticle(article: string, params: URLSearchParams): Promise<void> {
    const content = this.#env.content(article);
    if (!content) return;
    const { connection, followUps } = this.#env;
    followUps.close(article);
    const stream = new AbortController();
    this.#streams.set(article, stream);
    const { signal } = stream;
    const showWait = () => {
      content.innerHTML = WAITING_ARTICLE;
    };
    const showLoading = () => {
      content.innerHTML = `<div class="article-loading">${SPINNER}<p>Writing the article…</p></div>`;
    };
    const ask = async (): Promise<SavedArticle | null> => {
      const response = await connection.send(`/translate/stream?${params}`, { signal });
      if (isProxyError(response)) throw new Unreachable(response.url);
      if (!response.ok || !response.body)
        throw new Error(`Article stream failed with status ${response.status}`);
      return this.#readArticle(content, response.body.getReader(), signal);
    };
    showLoading();
    try {
      const { answer, saved } = await this.#answer(params, ask, signal, showWait);
      if (signal.aborted) return;
      if (!answer) return this.#offerRetry(article, content);
      this.#loaded.add(article);
      if (!saved) this.#keep(params, answer);
      if ("url" in answer) {
        this.#showSite(article, content, answer.url, !saved);
        return;
      }
      content.innerHTML = markdownEmphasis(answer.text);
      followUps.open(article, params, answer.text);
    } catch (error) {
      if (signal.aborted) return;
      console.error("Error in lexical article stream:", error);
      content.innerHTML = FAILED_NOTICE;
      this.#offerRetry(article, content);
    } finally {
      if (this.#streams.get(article) === stream) this.#streams.delete(article);
    }
  }

  /** Shows the article while it comes; null when it did not come whole. */
  async #readArticle(
    content: HTMLElement,
    reader: Parameters<typeof readNdjson>[0],
    signal: AbortSignal,
  ): Promise<SavedArticle | null> {
    let text = "";
    let url: string | null = null;
    let done = false;
    let failed = false;
    const onEvent = (event: ArticleStreamEvent): void => {
      if (signal.aborted) return;
      if (event.event === "delta" || event.event === "replace") {
        text = event.event === "delta" ? text + (event.text ?? "") : (event.text ?? "");
        content.innerHTML = markdownEmphasis(text);
      } else if (event.event === "error") {
        failed = true;
        const before = event.kind === CUT_OFF_ERROR ? markdownEmphasis(text) : "";
        content.innerHTML = before + (event.html ?? "");
      } else if (event.event === "site") {
        url = event.url ?? "";
      } else {
        done = true;
      }
    };
    try {
      await readNdjson(reader, onEvent);
    } catch (error) {
      signal.throwIfAborted();
      if (!text && !failed) throw new Unreachable(String(error));
    }
    if (failed || signal.aborted) return null;
    if (url !== null) return { url };
    // The server always ends with `done`; without it the connection dropped mid-answer.
    if (done) return { text };
    content.innerHTML = text ? markdownEmphasis(text) + CUT_OFF_NOTICE : FAILED_NOTICE;
    return null;
  }

  #offerRetry(article: string, content: HTMLElement): void {
    content.insertAdjacentHTML("beforeend", RETRY);
    content.querySelector(".article-retry")?.addEventListener("click", () => {
      this.openArticle(article);
    });
  }

  #showSite(article: string, content: HTMLElement, url: string, openNow: boolean): void {
    content.innerHTML =
      '<button type="button" class="open-window">Open in separate window</button>';
    const open = () => this.#openWindow(`Lexical-${article}`, url);
    content.querySelector(".open-window")?.addEventListener("click", open);
    if (openNow) open();
  }

  #openWindow(key: string, url: string): void {
    const opened = this.#windows.get(key);
    if (opened && !opened.closed) {
      try {
        opened.location.href = url;
        opened.focus();
        return;
      } catch {
        // The browser does not let this page touch that window any more.
      }
    }
    this.#windows.set(key, window.open(url, key, WINDOW_FEATURES));
  }

  #wordIdsOf(range: Range): number[] {
    const { words } = this.#env.viewport;
    return [...words.querySelectorAll<HTMLElement>(".word")]
      .filter((word) => holds(range, word))
      .map((word) => Number(word.id.slice("word-".length)));
  }
}

/** A word that is only touched by the end of a selection is not part of it. */
function holds(range: Range, word: HTMLElement): boolean {
  if (!range.intersectsNode(word)) return false;
  const inside = document.createRange();
  inside.selectNodeContents(word);
  return (
    range.compareBoundaryPoints(Range.END_TO_START, inside) < 0 &&
    range.compareBoundaryPoints(Range.START_TO_END, inside) > 0
  );
}

function spanIdOf(popup: HTMLElement): number {
  return Number(popup.id.slice("translation-word-".length));
}

function translationText(popup: HTMLElement): HTMLElement {
  return popup.querySelector(".translation-text") as HTMLElement;
}

/** The proxy in front of a stopped server. */
function isProxyError(response: Response): boolean {
  return [502, 503, 504].includes(response.status);
}

/** Null for a dictionary entry: it has no single translation. */
function oneLine(element: HTMLElement): string | null {
  if (element.querySelector(".wiktionary")) return null;
  const [line] = element.innerHTML.split("<br>");
  const holder = document.createElement("span");
  holder.innerHTML = line;
  return (holder.textContent ?? "").trim().slice(0, LINE_WIDTH_CHARS) || null;
}
