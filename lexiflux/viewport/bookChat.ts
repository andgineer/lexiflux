import { escapeHtml, markdownEmphasis, readNdjson } from './articleStream';
import { bindQuestionField, csrfToken, refusalReason } from './followUps';

export interface WordRange {
  first: number;
  last: number;
}

export interface WordPos {
  page: number;
  word: number;
}

export interface BookPassage {
  kind: 'hit' | 'passage';
  id: string;
  page: number;
  word: number;
  chapter: string | null;
  preview: string;
}

export interface WebPassage {
  kind: 'web';
  domain: string;
  title: string;
  url: string;
  preview: string;
}

export type Passage = BookPassage | WebPassage;

interface Snapshot {
  question: string;
  page: number;
  visible: WordRange | null;
  selection: WordRange | null;
}

type TurnState = 'asking' | 'done' | 'stopped' | 'failed' | 'no-reply';

export interface ChatTurn {
  id: number;
  snapshot: Snapshot;
  state: TurnState;
  answer: string;
  passages: Passage[];
  progress: string;
  errorHtml: string;
  lastWord: WordPos | null;
  spoilers: boolean;
  web: boolean;
  jumpFailed: boolean;
}

interface BookChatEvent {
  event: 'scope' | 'progress' | 'answer' | 'error' | 'done';
  last_word?: WordPos | null;
  text?: string;
  passages_read?: Passage[];
  html?: string;
  web?: boolean;
  web_key_refused?: boolean;
}

export interface MeaningStatus {
  state: string;
  percent: number;
  reason: string;
}

export interface ChatEnv {
  bookCode(): string;
  page(): number;
  visibleRange(): WordRange | null;
  // The words of the selection while its translation popup is open.
  popupSelection(): WordRange | null;
  wordText(index: number): string;
  // The text of the words first..last as the popup shows them.
  rangeText(range: WordRange): string;
  saveExactPlace(): Promise<boolean>;
  jump(page: number, word: number): Promise<boolean>;
  back(): Promise<void>;
  // Meaning search's build state for this book; null when it cannot be read.
  meaningStatus?(): Promise<MeaningStatus | null>;
  retryMeaning?(): Promise<MeaningStatus | null>;
}

export const BOOK_CHAT_URL = '/book/ask';
export const MEANING_URL = '/book/meaning-search';
export const MEANING_RETRY_URL = '/book/meaning-search/retry';
export const MEANING_POLL_MS = 3000;
const MEANING_PENDING = new Set(['waiting', 'downloading', 'preparing']);
export const MAX_SENT_TURNS = 50;
const LIMIT_WORDS = 5;
const SUBJECT_CHARS = 80;
const REFUSED = new Set([400, 403, 404]);
const NO_REPLY = 'No reply came.';
const STOPPED = 'Stopped';
const NOT_SENT = 'Not sent to the AI';
const JUMP_FAILED = 'Could not open this passage.';

export function limitLine(
  spoilers: boolean,
  page: number,
  visible: WordRange | null,
  wordText: (index: number) => string,
): string {
  if (spoilers) return 'Reads the whole book';
  if (visible) {
    const words: string[] = [];
    for (let index = Math.max(0, visible.last - LIMIT_WORDS + 1); index <= visible.last; index++) {
      words.push(wordText(index));
    }
    return `Reads up to page ${page}: “…${words.join(' ')}”`;
  }
  return page > 1 ? `Reads up to the end of page ${page - 1}` : 'Reads nothing yet';
}

export function subjectSelection(selection: WordRange | null, visible: WordRange | null): WordRange | null {
  if (!selection || !visible) return null;
  return visible.first <= selection.first && selection.last <= visible.last ? selection : null;
}

export function subjectLine(selectedText: string | null): string {
  if (selectedText === null) return 'About: the text on screen';
  const text = selectedText.replace(/\s+/g, ' ').trim();
  const cut = text.length > SUBJECT_CHARS ? `${text.slice(0, SUBJECT_CHARS - 1)}…` : text;
  return `About: ${cut}`;
}

function after(a: WordPos, b: WordPos): boolean {
  return a.page > b.page || (a.page === b.page && a.word > b.word);
}

function reached(turn: ChatTurn, page: number, visible: WordRange | null): boolean {
  if (!turn.lastWord) return true;
  if (!visible) return turn.lastWord.page < page;
  return !after(turn.lastWord, { page, word: visible.last });
}

// The answered turns the next question carries; every other answered turn is "not sent".
export function sentTurns(
  turns: ChatTurn[],
  page: number,
  visible: WordRange | null,
  spoilers: boolean,
): ChatTurn[] {
  const allowed = turns.filter(
    turn => turn.state === 'done' && reached(turn, page, visible) && (spoilers || !turn.spoilers),
  );
  return allowed.slice(-MAX_SENT_TURNS);
}

export function meaningLine(status: MeaningStatus | null): string {
  if (!status) return '';
  if (status.state === 'downloading') return 'Downloading the meaning-search model (about 120 MB) once…';
  if (status.state === 'waiting' || status.state === 'preparing') {
    return `Preparing meaning search for this book… ${status.percent || 0}%`;
  }
  if (status.state === 'failed') {
    return `Meaning search is unavailable for this book: ${status.reason.replace(/[.\s]+$/, '')}.`;
  }
  return '';
}

async function meaningJson(response: Response): Promise<MeaningStatus | null> {
  return response.ok ? (await response.json()) as MeaningStatus : null;
}

export async function fetchMeaningStatus(bookCode: string): Promise<MeaningStatus | null> {
  try {
    return await meaningJson(await fetch(`${MEANING_URL}?book-code=${encodeURIComponent(bookCode)}`));
  } catch {
    return null;
  }
}

export async function retryMeaningSearch(bookCode: string): Promise<MeaningStatus | null> {
  try {
    return await meaningJson(await fetch(MEANING_RETRY_URL, {
      method: 'POST',
      headers: { 'X-CSRFToken': csrfToken() },
      body: new URLSearchParams({ 'book-code': bookCode }),
    }));
  } catch {
    return null;
  }
}

// With spoilers off a web page shows only its domain: its title can give the ending away.
export function passageLine(passage: Passage, spoilers = false): string {
  if (passage.kind === 'web') {
    if (!spoilers) return `Web · ${passage.domain}`;
    return ['Web · ' + passage.domain, passage.title, passage.preview].filter(part => part).join(' — ');
  }
  const chapter = passage.chapter ? ` · ${passage.chapter}` : '';
  return `p. ${passage.page}${chapter} — ${passage.preview}`;
}

// With spoilers off the URL is kept out of an href, so hover or long press does not show it.
function webEntryHtml(passage: WebPassage, index: number, spoilers: boolean): string {
  const line = escapeHtml(passageLine(passage, spoilers));
  const classes = 'btn btn-link btn-sm p-0 text-start book-chat-web-passage';
  if (!spoilers) {
    return `<li><button type="button" class="${classes}" data-passage="${index}">${line}</button></li>`;
  }
  const href = escapeHtml(passage.url).replace(/"/g, '&quot;');
  return `<li><a class="${classes}" href="${href}" target="_blank" rel="noopener noreferrer">${line}</a></li>`;
}

export function answerHtml(text: string): string {
  return markdownEmphasis(escapeHtml(text)).replace(/\n/g, '<br>');
}

interface Elements {
  root: HTMLElement;
  turns: HTMLElement;
  back: HTMLButtonElement;
  subject: HTMLElement;
  spoilers: HTMLInputElement;
  limit: HTMLElement;
  meaning: HTMLElement;
  meaningSpinner: HTMLElement;
  meaningText: HTMLElement;
  meaningRetry: HTMLButtonElement;
  web: HTMLInputElement;
  webWarning: HTMLElement;
  webNoKey: HTMLElement;
  webRefused: HTMLElement;
  form: HTMLFormElement;
  field: HTMLInputElement;
  send: HTMLButtonElement;
  stop: HTMLButtonElement;
  newChat: HTMLButtonElement;
  refusal: HTMLElement;
}

export class BookChat {
  turns: ChatTurn[] = [];
  private controller: AbortController | null = null;
  private nextTurnId = 1;
  private el: Elements;
  private meaningTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(root: HTMLElement, private env: ChatEnv) {
    const find = <T extends HTMLElement>(selector: string): T => root.querySelector(selector) as T;
    this.el = {
      root,
      turns: find('.book-chat-turns'),
      back: find('.book-chat-back'),
      subject: find('.book-chat-subject'),
      spoilers: find('.book-chat-spoilers'),
      limit: find('.book-chat-limit'),
      meaning: find('.book-chat-meaning'),
      meaningSpinner: find('.book-chat-meaning-spinner'),
      meaningText: find('.book-chat-meaning-text'),
      meaningRetry: find('.book-chat-meaning-retry'),
      web: find('.book-chat-web'),
      webWarning: find('.book-chat-web-warning'),
      webNoKey: find('.book-chat-web-no-key'),
      webRefused: find('.book-chat-web-refused'),
      form: find('.book-chat-form'),
      field: find('.book-chat-field'),
      send: find('.book-chat-send'),
      stop: find('.book-chat-stop'),
      newChat: find('.book-chat-new'),
      refusal: find('.book-chat-refusal'),
    };
    // The browser restores checkboxes on reload; the flags start off with every book opened.
    this.el.spoilers.checked = false;
    this.el.web.checked = false;
    bindQuestionField(this.el.form, this.el.field, () => this.updateButtons(), () => void this.ask());
    this.el.spoilers.addEventListener('change', () => this.refresh());
    this.el.web.addEventListener('change', () => {
      if (!this.el.web.checked) this.showWebKeyLine(null);
      this.refresh();
    });
    this.el.stop.addEventListener('click', () => this.stop());
    this.el.newChat.addEventListener('click', () => this.newChat());
    this.el.back.addEventListener('click', () => void this.goBack());
    this.el.meaningRetry.addEventListener('click', () => void this.retryMeaning());
    this.renderTurns();
    this.refresh();
    void this.checkMeaning();
  }

  private isOpen(): boolean {
    return this.el.root.classList.contains('active');
  }

  private showMeaning(status: MeaningStatus | null): void {
    if (this.meaningTimer !== null) clearTimeout(this.meaningTimer);
    this.meaningTimer = null;
    // A failed check keeps the line as it was and tries again in 3 seconds.
    if (!status) {
      this.scheduleMeaningCheck();
      return;
    }
    const line = meaningLine(status);
    this.el.meaning.hidden = !line;
    this.el.meaningText.textContent = line;
    this.el.meaningSpinner.hidden = !MEANING_PENDING.has(status.state);
    this.el.meaningRetry.hidden = status.state !== 'failed';
    if (MEANING_PENDING.has(status.state)) this.scheduleMeaningCheck();
  }

  private scheduleMeaningCheck(): void {
    this.meaningTimer = setTimeout(() => {
      this.meaningTimer = null;
      if (this.isOpen()) void this.checkMeaning();
    }, MEANING_POLL_MS);
  }

  // Also called when the tab opens: the line refreshes every 3 seconds only while it is open.
  async checkMeaning(): Promise<void> {
    if (!this.env.meaningStatus) return;
    this.showMeaning(await this.env.meaningStatus());
  }

  private async retryMeaning(): Promise<void> {
    if (!this.env.retryMeaning) return;
    this.el.meaningRetry.hidden = true;
    this.showMeaning(await this.env.retryMeaning());
  }

  private showWebKeyLine(line: 'no-key' | 'refused' | null): void {
    this.el.webNoKey.hidden = line !== 'no-key';
    this.el.webRefused.hidden = line !== 'refused';
  }

  private asking(): ChatTurn | undefined {
    return this.turns.find(turn => turn.state === 'asking');
  }

  private updateButtons(): void {
    const asking = !!this.asking();
    this.el.send.disabled = asking || !this.el.field.value.trim();
    this.el.stop.disabled = !asking;
    this.el.turns.querySelectorAll<HTMLButtonElement>('.book-chat-retry').forEach(button => {
      button.disabled = asking;
    });
  }

  refresh(): void {
    const page = this.env.page();
    const visible = this.env.visibleRange();
    const spoilers = this.el.spoilers.checked;
    this.el.limit.textContent = limitLine(spoilers, page, visible, index => this.env.wordText(index));
    const subject = subjectSelection(this.env.popupSelection(), visible);
    this.el.subject.textContent = subjectLine(subject ? this.env.rangeText(subject) : null);
    this.el.webWarning.hidden = spoilers || !this.el.web.checked;
    const sent = new Set(sentTurns(this.turns, page, visible, spoilers));
    this.turns.forEach(turn => {
      const mark = this.el.turns.querySelector<HTMLElement>(`[data-turn="${turn.id}"] .book-chat-unsent`);
      if (mark) mark.hidden = turn.state !== 'done' || sent.has(turn);
    });
  }

  private turnHtml(turn: ChatTurn): string {
    let html = `<p class="book-chat-question">${escapeHtml(turn.snapshot.question)}</p>`;
    html += `<p class="book-chat-unsent small text-muted mb-1" hidden>${NOT_SENT}</p>`;
    if (turn.state === 'asking') {
      html += '<div class="book-chat-waiting"><span class="spinner-border spinner-border-sm text-primary" role="status">'
        + '<span class="visually-hidden">Waiting for the reply...</span></span>'
        + `<span class="book-chat-progress small text-muted">${escapeHtml(turn.progress)}</span></div>`;
    }
    if (turn.state === 'done') {
      html += `<div class="book-chat-answer">${answerHtml(turn.answer)}</div>`;
      if (turn.passages.length) {
        html += '<ul class="book-chat-passages list-unstyled small mb-0">'
          + turn.passages.map((passage, index) => (passage.kind === 'web'
            ? webEntryHtml(passage, index, turn.spoilers)
            : `<li><button type="button" class="btn btn-link btn-sm p-0 text-start book-chat-passage" data-passage="${index}">`
              + `${escapeHtml(passageLine(passage))}</button></li>`
          )).join('')
          + '</ul>';
      }
      if (turn.jumpFailed) {
        html += `<p class="book-chat-jump-failed text-danger small mb-0">${JUMP_FAILED}</p>`;
      }
    }
    if (turn.state === 'stopped' || turn.state === 'no-reply' || turn.state === 'failed') {
      const note = turn.state === 'failed'
        ? turn.errorHtml
        : `<span class="book-chat-note">${turn.state === 'stopped' ? STOPPED : NO_REPLY}</span>`;
      html += `<div class="book-chat-cut">${note}<button type="button" class="btn btn-outline-secondary btn-sm book-chat-retry">Retry</button></div>`;
    }
    return html;
  }

  private renderTurns(): void {
    this.el.turns.innerHTML = '';
    this.turns.forEach(turn => {
      const element = document.createElement('div');
      element.className = 'book-chat-turn';
      element.dataset.turn = String(turn.id);
      element.dataset.state = turn.state;
      element.innerHTML = this.turnHtml(turn);
      element.querySelector('.book-chat-retry')?.addEventListener('click', () => void this.retry(turn));
      element.querySelectorAll<HTMLButtonElement>('button.book-chat-web-passage').forEach(button => {
        const passage = turn.passages[Number(button.dataset.passage)] as WebPassage;
        button.addEventListener('click', () => {
          window.open(passage.url, '_blank', 'noopener,noreferrer');
        });
      });
      element.querySelectorAll<HTMLElement>('.book-chat-passage').forEach(button => {
        const passage = turn.passages[Number(button.dataset.passage)];
        button.addEventListener('click', () => void this.openPassage(turn, passage as BookPassage));
      });
      this.el.turns.appendChild(element);
    });
    this.updateButtons();
    this.refresh();
  }

  private showRefusal(reason: string): void {
    this.el.refusal.textContent = reason;
    this.el.refusal.hidden = !reason;
  }

  private discardUnanswered(): void {
    this.turns = this.turns.filter(turn => turn.state === 'done');
  }

  async ask(): Promise<void> {
    const question = this.el.field.value.trim();
    if (!question || this.asking()) return;
    this.el.field.value = '';
    await this.send(question);
  }

  async retry(turn: ChatTurn): Promise<void> {
    if (this.asking() || !this.turns.includes(turn) || turn.state === 'done') return;
    await this.send(turn.snapshot.question);
  }

  private async send(question: string): Promise<void> {
    this.showRefusal('');
    this.discardUnanswered();
    const visible = this.env.visibleRange();
    const turn: ChatTurn = {
      id: this.nextTurnId++,
      snapshot: {
        question,
        page: this.env.page(),
        visible,
        selection: subjectSelection(this.env.popupSelection(), visible),
      },
      state: 'asking',
      answer: '',
      passages: [],
      progress: '',
      errorHtml: '',
      lastWord: null,
      spoilers: this.el.spoilers.checked,
      web: this.el.web.checked,
      jumpFailed: false,
    };
    this.turns.push(turn);
    await this.run(turn);
  }

  stop(): void {
    const turn = this.asking();
    if (!turn) return;
    this.controller?.abort();
    this.controller = null;
    turn.state = 'stopped';
    turn.progress = '';
    this.renderTurns();
  }

  newChat(): void {
    this.controller?.abort();
    this.controller = null;
    this.turns = [];
    this.el.field.value = '';
    this.showRefusal('');
    this.renderTurns();
  }

  private requestBody(turn: ChatTurn): string {
    const earlier = sentTurns(
      this.turns.filter(item => item !== turn),
      turn.snapshot.page,
      turn.snapshot.visible,
      turn.spoilers,
    );
    return JSON.stringify({
      book_code: this.env.bookCode(),
      page: turn.snapshot.page,
      visible: turn.snapshot.visible,
      selection: turn.snapshot.selection,
      question: turn.snapshot.question,
      turns: earlier.map(item => ({
        question: item.snapshot.question,
        answer: item.answer,
        last_word: item.lastWord,
        spoilers: item.spoilers,
      })),
      spoilers: turn.spoilers,
      web: turn.web,
    });
  }

  private refuse(turn: ChatTurn, reason: string): void {
    this.turns = this.turns.filter(item => item !== turn);
    const typed = this.el.field.value;
    this.el.field.value = typed ? `${turn.snapshot.question} ${typed}` : turn.snapshot.question;
    this.showRefusal(reason);
    this.renderTurns();
  }

  private async run(turn: ChatTurn): Promise<void> {
    this.controller?.abort();
    const controller = new AbortController();
    this.controller = controller;
    const { signal } = controller;
    this.renderTurns();
    this.el.turns.lastElementChild?.scrollIntoView?.({ block: 'nearest' });
    const body = this.requestBody(turn);
    const settle = (state: TurnState, change: Partial<ChatTurn> = {}): void => {
      if (signal.aborted || turn.state !== 'asking') return;
      Object.assign(turn, { state, progress: '', ...change });
      this.renderTurns();
    };
    try {
      const response = await fetch(BOOK_CHAT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
        body,
        signal,
      });
      if (signal.aborted) return;
      if (REFUSED.has(response.status)) {
        const reason = await refusalReason(response);
        if (!signal.aborted) this.refuse(turn, reason);
        return;
      }
      if (!response.ok || !response.body) {
        settle('no-reply');
        return;
      }
      await readNdjson<BookChatEvent>(response.body.getReader(), event => {
        if (signal.aborted || turn.state !== 'asking') return;
        if (event.event === 'scope') {
          turn.lastWord = event.last_word ?? null;
          if (event.web) this.showWebKeyLine(null);
          else if (turn.web) this.showWebKeyLine('no-key');
          void this.checkMeaning();
        } else if (event.event === 'progress') {
          turn.progress = event.text || '';
          this.renderTurns();
        } else if (event.event === 'answer') {
          if (event.web_key_refused) this.showWebKeyLine('refused');
          settle('done', { answer: event.text || '', passages: event.passages_read || [] });
        } else if (event.event === 'error') {
          if (event.web_key_refused) this.showWebKeyLine('refused');
          settle('failed', { errorHtml: event.html || '' });
        }
      });
    } catch {
      // A dropped connection is "no reply" below unless the answer already came.
    } finally {
      settle('no-reply');
      if (this.controller === controller) this.controller = null;
    }
  }

  private async openPassage(turn: ChatTurn, passage: BookPassage): Promise<void> {
    let opened = false;
    try {
      opened = await this.env.saveExactPlace() && await this.env.jump(passage.page, passage.word);
    } catch {
      opened = false;
    }
    turn.jumpFailed = !opened;
    if (opened) this.el.back.hidden = false;
    this.renderTurns();
  }

  jumped(): void {
    this.el.back.hidden = true;
  }

  private async goBack(): Promise<void> {
    this.el.back.hidden = true;
    await this.env.back();
  }
}
