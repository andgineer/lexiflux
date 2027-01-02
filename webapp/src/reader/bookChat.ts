import { computed, onScopeDispose, reactive, ref, shallowRef } from 'vue';
import { csrfToken } from '../api';
import { escapeHtml, markdownEmphasis, readNdjson } from './articleStream';
import {
  fetchLookInside, fetchMeaningStatus, type LookInsideStatus, type MeaningStatus, retryMeaningSearch, startLookInside,
} from './bookChatServer';
import type { Connection } from './connection';
import { refusalReason } from './followUps';
import type { WordRange } from './viewport';

interface WordPos {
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
  // Another book's title; such an entry is text only.
  book?: string;
}

interface WikipediaPassage {
  kind: 'wikipedia';
  edition: string;
  title: string;
  url: string;
  preview: string;
}

export type Passage = BookPassage | WikipediaPassage;

interface Snapshot {
  question: string;
  page: number;
  visible: WordRange | null;
  selection: WordRange | null;
}

type TurnState = 'asking' | 'done' | 'stopped' | 'failed' | 'no-reply';

interface CalibreOffer {
  calibre_id: number;
  title: string;
  author: string;
}

type OfferState = 'offered' | 'reading' | 'preparing' | 'downloading' | 'ready' | 'failed' | 'asked';

export interface OfferView {
  offer: CalibreOffer;
  state: OfferState;
  percent: number;
  add: boolean;
}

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
  offers: OfferView[];
  askedAgainWith?: CalibreOffer;
}

interface BookChatEvent {
  event: 'scope' | 'progress' | 'answer' | 'error' | 'done';
  last_word?: WordPos | null;
  text?: string;
  passages_read?: Passage[];
  offers?: CalibreOffer[];
  html?: string;
}

export interface ChatEnv {
  connection: Connection;
  isOpen(): boolean;
  bookCode(): string;
  page(): number;
  // The nearest earlier page with words; null when there is none.
  textEndPage(): number | null;
  visibleRange(): WordRange | null;
  // The words of the selection while its translation popup is open.
  popupSelection(): WordRange | null;
  // The last words on the page up to this one.
  wordsUpTo(last: number, count: number): string[];
  // The text of the words first..last as the popup shows them.
  rangeText(range: WordRange): string;
  jump(page: number, word: number): Promise<boolean>;
  back(): Promise<void>;
  // Settles when the words on the screen are those of the book's text.
  textIsCurrent(): Promise<unknown>;
}

const BOOK_CHAT_URL = '/book/ask';
const MEANING_POLL_MS = 3000;
const LOOK_INSIDE_POLL_MS = 1000;
const LOOK_INSIDE_PENDING = new Set(['reading', 'preparing', 'downloading']);
const MEANING_PENDING = new Set(['waiting', 'downloading', 'preparing']);
const MAX_SENT_TURNS = 50;
const LIMIT_WORDS = 5;
const SUBJECT_CHARS = 80;
const REFUSED = new Set([400, 403, 404]);
export const MODEL_DOWNLOAD = 'Downloading the meaning-search model (about 120 MB) once…';

export function limitLine(
  spoilers: boolean,
  page: number,
  visible: WordRange | null,
  textEndPage: number | null,
  lastWords: string[],
): string {
  if (spoilers) return 'Reads the whole book';
  if (visible) {
    return `Reads up to page ${page}: “…${lastWords.join(' ')}”`;
  }
  return textEndPage ? `Reads up to the end of page ${textEndPage}` : 'Reads nothing yet';
}

export function subjectSelection(selection: WordRange | null, visible: WordRange | null): WordRange | null {
  if (!selection || !visible) return null;
  return visible.first <= selection.first && selection.last <= visible.last ? selection : null;
}

export function subjectText(selectedText: string | null): string {
  if (selectedText === null) return 'the text on screen';
  const text = selectedText.replace(/\s+/g, ' ').trim();
  return text.length > SUBJECT_CHARS ? `${text.slice(0, SUBJECT_CHARS - 1)}…` : text;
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
  if (status.state === 'downloading') return MODEL_DOWNLOAD;
  if (status.state === 'waiting' || status.state === 'preparing') {
    return `Preparing meaning search for this book… ${status.percent || 0}%`;
  }
  if (status.state === 'failed') {
    return `Meaning search is unavailable for this book: ${status.reason.replace(/[.\s]+$/, '')}.`;
  }
  return '';
}

// With spoilers off an article shows no preview: its opening section can give the ending away.
export function passageLine(passage: Passage, spoilers = false): string {
  if (passage.kind === 'wikipedia') {
    const name = `Wikipedia (${passage.edition}) · ${passage.title}`;
    return spoilers && passage.preview ? `${name} — ${passage.preview}` : name;
  }
  const chapter = passage.chapter ? ` · ${passage.chapter}` : '';
  if (passage.book) return `${passage.book}${chapter} — ${passage.preview}`;
  return `p. ${passage.page}${chapter}: “${passage.preview}”`;
}

export function answerHtml(text: string): string {
  return markdownEmphasis(escapeHtml(text)).replace(/\n/g, '<br>');
}

export type BookChat = ReturnType<typeof useBookChat>;

/** The chat about one book. Does nothing until the first `refresh`, when the book is on the screen. */
export function useBookChat(env: ChatEnv) {
  const turns = ref<ChatTurn[]>([]);
  const question = ref('');
  const spoilers = ref(false);
  const web = ref(false);
  const refusal = ref('');
  const canGoBack = ref(false);
  const meaning = ref<MeaningStatus | null>(null);
  const retryingMeaning = ref(false);
  const screen = shallowRef<ReturnType<typeof readScreen> | null>(null);

  let controller: AbortController | null = null;
  let nextTurnId = 1;
  let meaningTimer: ReturnType<typeof setTimeout> | undefined;
  let reasks: { view: OfferView; question: string }[] = [];
  // Bumped by New chat, so reads started before it no longer touch the chat.
  let generation = 0;
  let closed = false;

  const online = computed(() => env.connection.online());
  const asking = computed(() => turns.value.find(turn => turn.state === 'asking'));
  const canAsk = computed(() => !!screen.value && online.value && !asking.value && !!question.value.trim());
  const limit = computed(() => (screen.value
    ? limitLine(spoilers.value, screen.value.page, screen.value.visible, screen.value.textEndPage, screen.value.lastWords)
    : ''));
  const subject = computed(() => (screen.value ? subjectText(screen.value.selectedText) : ''));
  const unsent = computed(() => {
    if (!screen.value) return new Set<ChatTurn>();
    const sent = new Set(sentTurns(turns.value, screen.value.page, screen.value.visible, spoilers.value));
    return new Set(turns.value.filter(turn => turn.state === 'done' && !sent.has(turn)));
  });
  const meaningPending = computed(() => MEANING_PENDING.has(meaning.value?.state ?? ''));
  const canRetryMeaning = computed(() => meaning.value?.state === 'failed' && !retryingMeaning.value);

  function readScreen() {
    const visible = env.visibleRange();
    const selection = subjectSelection(env.popupSelection(), visible);
    return {
      page: env.page(),
      visible,
      selection,
      textEndPage: env.textEndPage(),
      lastWords: visible ? env.wordsUpTo(visible.last, LIMIT_WORDS) : [],
      selectedText: selection && env.rangeText(selection),
    };
  }

  function refresh(): void {
    screen.value = readScreen();
  }

  function showMeaning(status: MeaningStatus | null): void {
    if (closed) return;
    clearTimeout(meaningTimer);
    // A failed check keeps the line as it was and tries again in 3 seconds.
    if (status) {
      meaning.value = status;
      retryingMeaning.value = false;
      if (!meaningPending.value) return;
    }
    meaningTimer = setTimeout(() => {
      if (env.isOpen()) void checkMeaning();
    }, MEANING_POLL_MS);
  }

  // Also called when the tab opens: the line refreshes every 3 seconds only while it is open.
  async function checkMeaning(): Promise<void> {
    showMeaning(await fetchMeaningStatus(env.connection, env.bookCode()));
  }

  async function retryMeaning(): Promise<void> {
    retryingMeaning.value = true;
    showMeaning(await retryMeaningSearch(env.connection, env.bookCode()));
  }

  async function lookInside(view: OfferView, asked: string): Promise<void> {
    if (view.state !== 'offered') return;
    const started = generation;
    view.state = 'reading';
    showLookInside(view, asked, started, await startLookInside(env.connection, view.offer.calibre_id, view.add));
  }

  function showLookInside(view: OfferView, asked: string, started: number, status: LookInsideStatus | null): void {
    if (started !== generation) return;
    if (status?.state === 'failed') {
      view.state = 'failed';
    } else if (!status || LOOK_INSIDE_PENDING.has(status.state)) {
      if (status) {
        view.state = status.state as OfferState;
        view.percent = status.percent || 0;
      }
      setTimeout(async () => {
        if (started !== generation) return;
        showLookInside(view, asked, started, await fetchLookInside(env.connection, view.offer.calibre_id));
      }, LOOK_INSIDE_POLL_MS);
    } else {
      view.state = 'ready';
      reasks.push({ view, question: asked });
      void askAgain();
    }
  }

  // A book read from Calibre asks its question again once no reply is coming.
  async function askAgain(): Promise<void> {
    if (asking.value) return;
    const next = reasks.shift();
    if (!next) return;
    next.view.state = 'asked';
    await send(next.question, next.view.offer);
  }

  async function ask(): Promise<void> {
    if (!canAsk.value) return;
    const text = question.value.trim();
    question.value = '';
    await send(text);
  }

  async function retry(turn: ChatTurn): Promise<void> {
    if (asking.value || !turns.value.includes(turn) || turn.state === 'done') return;
    await send(turn.snapshot.question, turn.askedAgainWith);
  }

  async function send(text: string, askedAgainWith?: CalibreOffer): Promise<void> {
    const started = generation;
    await env.textIsCurrent();
    if (started !== generation || asking.value) return;
    refusal.value = '';
    const { page, visible, selection } = screen.value = readScreen();
    const turn: ChatTurn = reactive({
      id: nextTurnId++,
      snapshot: { question: text, page, visible, selection },
      state: 'asking',
      answer: '',
      passages: [],
      progress: '',
      errorHtml: '',
      lastWord: null,
      spoilers: spoilers.value,
      web: web.value,
      jumpFailed: false,
      offers: [],
      askedAgainWith,
    });
    turns.value = [...turns.value.filter(item => item.state === 'done'), turn];
    await run(turn);
  }

  function stop(): void {
    if (!asking.value) return;
    controller?.abort();
    Object.assign(asking.value, { state: 'stopped', progress: '' });
  }

  function newChat(): void {
    generation++;
    reasks = [];
    controller?.abort();
    turns.value = [];
    question.value = '';
    refusal.value = '';
  }

  function requestBody(turn: ChatTurn): string {
    const { page, visible, selection } = turn.snapshot;
    return JSON.stringify({
      book_code: env.bookCode(),
      calibre_id: turn.askedAgainWith?.calibre_id,
      page,
      visible,
      selection,
      question: turn.snapshot.question,
      turns: sentTurns(turns.value, page, visible, turn.spoilers).map(item => ({
        question: item.snapshot.question,
        answer: item.answer,
        last_word: item.lastWord,
        spoilers: item.spoilers,
      })),
      spoilers: turn.spoilers,
      web: turn.web,
    });
  }

  function refuse(turn: ChatTurn, reason: string): void {
    turns.value = turns.value.filter(item => item !== turn);
    question.value = question.value ? `${turn.snapshot.question} ${question.value}` : turn.snapshot.question;
    refusal.value = reason;
  }

  async function run(turn: ChatTurn): Promise<void> {
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    const settle = (state: TurnState, change: Partial<ChatTurn> = {}): void => {
      if (signal.aborted || turn.state !== 'asking') return;
      Object.assign(turn, { state, progress: '', ...change });
    };
    try {
      const response = await env.connection.send(BOOK_CHAT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
        body: requestBody(turn),
        signal,
      });
      if (signal.aborted) return;
      if (REFUSED.has(response.status)) {
        const reason = await refusalReason(response);
        if (!signal.aborted) refuse(turn, reason);
        return;
      }
      if (!response.ok || !response.body) return;
      await readNdjson<BookChatEvent>(response.body.getReader(), event => {
        if (signal.aborted || turn.state !== 'asking') return;
        if (event.event === 'scope') {
          turn.lastWord = event.last_word ?? null;
          void checkMeaning();
        } else if (event.event === 'progress') {
          turn.progress = event.text || '';
        } else if (event.event === 'answer') {
          settle('done', {
            answer: event.text || '',
            passages: event.passages_read || [],
            offers: (event.offers || []).map(offer => ({ offer, state: 'offered', percent: 0, add: false })),
          });
        } else if (event.event === 'error') {
          settle('failed', { errorHtml: event.html || '' });
        }
      });
    } catch {
      // A dropped connection is "no reply" below unless the answer already came.
    } finally {
      settle('no-reply');
      void askAgain();
    }
  }

  async function openPassage(turn: ChatTurn, passage: BookPassage): Promise<void> {
    const opened = await env.jump(passage.page, passage.word).catch(() => false);
    turn.jumpFailed = !opened;
    if (opened) canGoBack.value = true;
  }

  function jumped(): void {
    canGoBack.value = false;
  }

  async function goBack(): Promise<void> {
    canGoBack.value = false;
    await env.back();
  }

  onScopeDispose(() => {
    newChat();
    clearTimeout(meaningTimer);
    closed = true;
  });

  return {
    turns, question, spoilers, web, refusal, canGoBack, online, asking, canAsk, limit, subject, unsent,
    meaning, meaningPending, canRetryMeaning,
    refresh, checkMeaning, retryMeaning, lookInside, ask, retry, stop, newChat, openPassage, jumped, goBack,
  };
}
