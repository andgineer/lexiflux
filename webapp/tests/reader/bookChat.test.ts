import { mount as mountComponent, type VueWrapper } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { defineComponent, h, nextTick, ref } from 'vue';
import { Unreachable } from '../../src/api';
import {
  answerHtml, type BookChat, type ChatEnv, type ChatTurn, limitLine, meaningLine, passageLine, sentTurns,
  subjectSelection, subjectText, useBookChat,
} from '../../src/reader/bookChat';
import type { LookInsideStatus, MeaningStatus } from '../../src/reader/bookChatServer';
import ChatPane from '../../src/reader/ChatPane.vue';
import type { WordRange } from '../../src/reader/viewport';
import { flush, TestConnection } from '../support/textPage';
import { ControlledStream } from './controlledStream';

let replies: (() => Response | Promise<Response>)[] = [];
// Null fails the request.
let meaningStates: (MeaningStatus | null)[];
let lookInsideStates: (LookInsideStatus | null)[];
let connection: TestConnection;

const unreachable = (): Response => { throw new Unreachable('Failed to fetch'); };
const json = (state: object | null) => (state ? Response.json(state) : new Response('', { status: 500 }));

function answer(url: string): Response | Promise<Response> {
  switch (url.split('?')[0]) {
    case '/book/ask': return (replies.shift() ?? unreachable)();
    case '/book/meaning-search': return json(meaningStates.length > 1 ? meaningStates.shift()! : meaningStates[0]);
    case '/book/meaning-search/retry': return json({ state: 'waiting', percent: 0, reason: '' });
    default: return json(lookInsideStates.shift() ?? null);
  }
}

const asks = () => connection.to('/book/ask').map(({ init }) => ({ ...init, body: JSON.parse(String(init.body)) }));

interface Screen {
  page: number;
  visible: WordRange | null;
  selection: WordRange | null;
  jumpTo: boolean | Error;
  calls: string[];
}

let screen: Screen;
let chat: BookChat;
let pane: VueWrapper | null = null;

const root = () => document.getElementById('book-chat') as HTMLElement;
const el = <T extends HTMLElement>(selector: string) => root().querySelector(selector) as T;
const field = () => el<HTMLInputElement>('.book-chat-field');
const sendButton = () => el<HTMLButtonElement>('.book-chat-send');
const stopButton = () => el<HTMLButtonElement>('.book-chat-stop');
const spoilers = () => el<HTMLInputElement>('.book-chat-spoilers');
const web = () => el<HTMLInputElement>('.book-chat-web');
const refusal = () => el<HTMLElement>('.book-chat-refusal');
const back = () => el<HTMLButtonElement>('.book-chat-back');

async function check(box: HTMLInputElement, checked: boolean): Promise<void> {
  box.checked = checked;
  box.dispatchEvent(new Event('change'));
  await nextTick();
}

const turns = () => Array.from(root().querySelectorAll<HTMLElement>('.book-chat-turn'));
const unsentMarks = () => turns().map(turn => !(turn.querySelector('.book-chat-unsent') as HTMLElement).hidden);

const lastWords = (last: number, count: number) =>
  Array.from({ length: Math.min(count, last + 1) }, (_, index) => `w${last - Math.min(count, last + 1) + 1 + index}`);

const env: Omit<ChatEnv, 'connection'> = {
  isOpen: () => true,
  bookCode: () => 'the-book',
  page: () => screen.page,
  textEndPage: () => (screen.page > 1 ? screen.page - 1 : null),
  visibleRange: () => screen.visible,
  popupSelection: () => screen.selection,
  wordsUpTo: lastWords,
  rangeText: range => `selected ${range.first}-${range.last}`,
  jump: async (page, word) => {
    screen.calls.push(`jump ${page}:${word}`);
    if (screen.jumpTo instanceof Error) throw screen.jumpTo;
    if (screen.jumpTo) chat.jumped();
    return screen.jumpTo;
  },
  back: async () => {
    screen.calls.push('back');
    chat.jumped();
  },
  textIsCurrent: async () => {},
};

function streamReply(): ControlledStream {
  const stream = new ControlledStream();
  replies.push(() => stream.response);
  return stream;
}

function type(text: string): void {
  field().value = text;
  field().dispatchEvent(new Event('input'));
}

function submit(text: string): void {
  type(text);
  el<HTMLFormElement>('.book-chat-form').dispatchEvent(new Event('submit', { cancelable: true }));
}

async function answered(question: string, answer = `Answer to ${question}`, lastWord: object | null = null) {
  const stream = streamReply();
  submit(question);
  await flush();
  stream.send(
    { event: 'scope', last_word: lastWord, spoilers: spoilers().checked },
    { event: 'answer', text: answer, passages_read: [] },
    { event: 'done' },
  );
  stream.end();
  await flush();
}

function mount(more: Partial<ChatEnv> = {}): void {
  pane?.unmount();
  const Reader = defineComponent(() => {
    chat = useBookChat({ ...env, connection, ...more });
    chat.refresh();
    void chat.checkMeaning();
    return () => h(ChatPane, { chat });
  });
  pane = mountComponent(Reader, { attachTo: document.body });
}

afterEach(() => {
  pane?.unmount();
  pane = null;
});

function turn(id: number, change: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id,
    snapshot: { question: `q${id}`, page: 1, visible: null, selection: null },
    state: 'done',
    answer: `a${id}`,
    passages: [],
    progress: '',
    errorHtml: '',
    lastWord: null,
    spoilers: false,
    web: false,
    jumpFailed: false,
    offers: [],
    ...change,
  };
}

beforeEach(() => {
  replies = [];
  meaningStates = [{ state: 'none', percent: 0, reason: '' }];
  lookInsideStates = [];
  screen = { page: 3, visible: { first: 10, last: 40 }, selection: null, jumpTo: true, calls: [] };
  document.cookie = 'csrftoken=the%20token';
  connection = new TestConnection(answer);
  mount();
});

describe('limit line', () => {
  test('names the page and the last 5 words ending at the last visible word', () => {
    expect(limitLine(false, 12, { first: 3, last: 40 }, 11, lastWords(40, 5))).toBe('Reads up to page 12: “…w36 w37 w38 w39 w40”');
  });

  test('takes fewer words when the page starts closer than 5 words before', () => {
    expect(limitLine(false, 2, { first: 0, last: 2 }, 1, lastWords(2, 5))).toBe('Reads up to page 2: “…w0 w1 w2”');
  });

  test('without a visible word reads up to the end of the nearest earlier page with words, or nothing', () => {
    expect(limitLine(false, 12, null, 11, [])).toBe('Reads up to the end of page 11');
    expect(limitLine(false, 12, null, 9, [])).toBe('Reads up to the end of page 9');
    expect(limitLine(false, 3, null, null, [])).toBe('Reads nothing yet');
  });

  test('with spoilers on reads the whole book', () => {
    expect(limitLine(true, 12, { first: 3, last: 40 }, 11, lastWords(40, 5))).toBe('Reads the whole book');
    expect(limitLine(true, 1, null, null, [])).toBe('Reads the whole book');
  });
});

describe('subject', () => {
  test('is the selection only when all its words are visible', () => {
    const visible = { first: 10, last: 40 };
    expect(subjectSelection({ first: 10, last: 40 }, visible)).toEqual({ first: 10, last: 40 });
    expect(subjectSelection({ first: 9, last: 12 }, visible)).toBeNull();
    expect(subjectSelection({ first: 39, last: 41 }, visible)).toBeNull();
    expect(subjectSelection({ first: 12, last: 12 }, null)).toBeNull();
    expect(subjectSelection(null, visible)).toBeNull();
  });

  test('line shows the selected words cut to 80 characters, or the screen', () => {
    expect(subjectText(null)).toBe('the text on screen');
    expect(subjectText('he  took\nthe job')).toBe('he took the job');
    expect(subjectText('x'.repeat(80))).toBe(`${'x'.repeat(80)}`);
    const cut = subjectText('y'.repeat(81));
    expect(cut).toHaveLength(80);
    expect(cut).toBe(`${'y'.repeat(79)}…`);
  });

  test('the tab shows the subject live: popup selection on screen, else the screen', async () => {
    expect(el('.book-chat-subject').textContent).toBe('the text on screen');
    screen.selection = { first: 12, last: 14 };
    chat.refresh();
    await nextTick();
    expect(el('.book-chat-subject').textContent).toBe('selected 12-14');
    screen.visible = { first: 13, last: 40 };
    chat.refresh();
    await nextTick();
    expect(el('.book-chat-subject').textContent).toBe('the text on screen');
  });
});

describe('answer and passages read', () => {
  test('HTML in the answer is text; emphasis and line breaks are kept', () => {
    const html = answerHtml('<b>raw</b> **bold** and *it*\nnext');
    const box = document.createElement('div');
    box.innerHTML = html;
    expect(box.querySelectorAll('b')).toHaveLength(1);
    expect(box.querySelector('b')!.textContent).toBe('bold');
    expect(box.querySelector('i')!.textContent).toBe('it');
    expect(box.querySelectorAll('br')).toHaveLength(1);
    expect(box.textContent).toBe('<b>raw</b> bold and itnext');
  });

  test('a passage line has page, chapter and preview; without a chapter no chapter part', () => {
    const passage = { kind: 'hit' as const, id: 'H1', page: 12, word: 4, chapter: 'Chapter 3', preview: 'he took the job' };
    expect(passageLine(passage)).toBe('p. 12 · Chapter 3: “he took the job”');
    expect(passageLine({ ...passage, chapter: null })).toBe('p. 12: “he took the job”');
  });

  test('passages are listed in the order received, one line each', async () => {
    const stream = streamReply();
    submit('Where?');
    await flush();
    stream.send({
      event: 'answer',
      text: 'There.',
      passages_read: [
        { kind: 'passage', id: 'H2', page: 2, word: 7, chapter: null, preview: 'second' },
        { kind: 'hit', id: 'H1', page: 1, word: 3, chapter: 'One', preview: 'first' },
      ],
    });
    await flush();
    const lines = Array.from(root().querySelectorAll('.book-chat-passage')).map(item => item.textContent);
    expect(lines).toEqual(['p. 2: “second”', 'p. 1 · One: “first”']);
  });
});

describe('Search Wikipedia', () => {
  const article = {
    kind: 'wikipedia' as const,
    edition: 'de',
    title: 'Der Schimmelreiter',
    url: 'https://de.wikipedia.org/wiki/Der_Schimmelreiter?a=1&b="x"',
    preview: 'Der Deichgraf opfert sich.',
  };

  async function ask(question: string, answer: Record<string, unknown> = {}): Promise<void> {
    const stream = streamReply();
    submit(question);
    await flush();
    stream.send(
      { event: 'scope', last_word: null, spoilers: spoilers().checked },
      { event: 'answer', text: 'Ok.', passages_read: [], ...answer },
      { event: 'done' },
    );
    stream.end();
    await flush();
  }

  test('the checkbox reads Search Wikipedia and no key lines are left under it', () => {
    expect(web().closest('label')!.textContent!.trim()).toBe('Search Wikipedia');
    expect(root().querySelector('.book-chat-web-no-key')).toBeNull();
    expect(root().querySelector('.book-chat-web-refused')).toBeNull();
    expect(root().innerHTML).not.toMatch(/brave|ai-keys|AI keys page/i);
  });

  test('an article line shows edition, title and preview; with spoilers off no preview', () => {
    expect(passageLine(article, true)).toBe('Wikipedia (de) · Der Schimmelreiter — Der Deichgraf opfert sich.');
    expect(passageLine(article, false)).toBe('Wikipedia (de) · Der Schimmelreiter');
    expect(passageLine(article)).toBe('Wikipedia (de) · Der Schimmelreiter');
    expect(passageLine({ ...article, preview: '' }, true)).toBe('Wikipedia (de) · Der Schimmelreiter');
  });

  async function askWithArticle(spoilersOn: boolean, passage: object = article): Promise<HTMLElement> {
    await check(spoilers(), spoilersOn);
    await check(web(), true);
    await ask('Who?', {
      passages_read: [
        { kind: 'hit', id: 'H1', page: 1, word: 3, chapter: null, preview: 'first' },
        passage,
      ],
    });
    return root().querySelector('.book-chat-web-passage') as HTMLElement;
  }

  test('with spoilers on the article entry is a link opening a new tab without a referrer', async () => {
    const link = await askWithArticle(true);
    const lines = Array.from(root().querySelectorAll('.book-chat-passages li')).map(item => item.textContent);
    expect(lines).toEqual(['p. 1: “first”', 'Wikipedia (de) · Der Schimmelreiter — Der Deichgraf opfert sich.']);
    expect(link.tagName).toBe('A');
    expect(link.getAttribute('href')).toBe(article.url);
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    expect(link.attributes).toHaveLength(4);
  });

  test('with spoilers off the article entry is a button that keeps the URL out of the page', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    const button = await askWithArticle(false);
    expect(button.tagName).toBe('BUTTON');
    expect(button.textContent).toBe('Wikipedia (de) · Der Schimmelreiter');
    expect(button.hasAttribute('href')).toBe(false);
    expect(root().innerHTML).not.toContain('wikipedia.org');
    button.click();
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith(article.url, '_blank', 'noopener,noreferrer');
    open.mockRestore();
  });

  test.each([true, false])('opening an article saves no place and shows no way back (spoilers %s)', async spoilersOn => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    const entry = await askWithArticle(spoilersOn);
    entry.addEventListener('click', event => event.preventDefault());
    entry.click();
    await flush();
    expect(screen.calls).toEqual([]);
    expect(back().hidden).toBe(true);
    open.mockRestore();
  });

  test.each([true, false])('an article entry shows its edition, title and preview as text, never HTML (spoilers %s)', async spoilersOn => {
    const evil = '<img src=x onerror="window.hacked=1">';
    const entry = await askWithArticle(spoilersOn, {
      ...article, edition: `e${evil}`, title: `t${evil}`, preview: `p${evil}`,
    });
    expect(root().querySelector('.book-chat-passages img')).toBeNull();
    const name = `Wikipedia (e${evil}) · t${evil}`;
    expect(entry.textContent).toBe(spoilersOn ? `${name} — p${evil}` : name);
  });

  test.each([
    [false, true, 'Wikipedia (de) · Der Schimmelreiter'],
    [true, false, 'Wikipedia (de) · Der Schimmelreiter — Der Deichgraf opfert sich.'],
  ])('"spoilers off" is the setting the question was sent with (sent %s, now %s)', async (sentWith, now, line) => {
    await check(spoilers(), sentWith);
    await check(web(), true);
    await ask('Who?', { passages_read: [article] });
    await check(spoilers(), now);
    await ask('Again?', { passages_read: [] });
    expect(root().querySelector('.book-chat-web-passage')!.textContent).toBe(line);
  });
});

describe('earlier turns and "not sent to the AI"', () => {
  test('a turn whose word is after the last visible word is not sent', () => {
    const before = turn(1, { lastWord: { page: 3, word: 40 } });
    const later = turn(2, { lastWord: { page: 3, word: 41 } });
    const earlierPage = turn(3, { lastWord: { page: 2, word: 900 } });
    const laterPage = turn(4, { lastWord: { page: 4, word: 0 } });
    expect(sentTurns([before, later, earlierPage, laterPage], 3, { first: 0, last: 40 }, false))
      .toEqual([before, earlierPage]);
  });

  test('a turn asked with spoilers on is not sent while spoilers are off', () => {
    const spoiled = turn(1, { spoilers: true, lastWord: { page: 1, word: 0 } });
    const plain = turn(2, { lastWord: { page: 1, word: 0 } });
    expect(sentTurns([spoiled, plain], 3, { first: 0, last: 40 }, false)).toEqual([plain]);
    expect(sentTurns([spoiled, plain], 3, { first: 0, last: 40 }, true)).toEqual([spoiled, plain]);
  });

  test('with no visible word a turn is sent only if its page is before the current page', () => {
    const earlierPage = turn(1, { lastWord: { page: 2, word: 900 } });
    const samePage = turn(2, { lastWord: { page: 3, word: 0 } });
    expect(sentTurns([earlierPage, samePage], 3, null, false)).toEqual([earlierPage]);
  });

  test('a turn with no word passes the position check; the spoilers check still applies', () => {
    const noWord = turn(1, { lastWord: null });
    expect(sentTurns([noWord], 1, null, false)).toEqual([noWord]);
    expect(sentTurns([noWord], 3, { first: 0, last: 0 }, false)).toEqual([noWord]);
    const spoiled = turn(2, { lastWord: null, spoilers: true });
    expect(sentTurns([spoiled], 1, null, false)).toEqual([]);
    expect(sentTurns([spoiled], 1, null, true)).toEqual([spoiled]);
  });

  test('only the last 50 unmarked turns are sent', () => {
    const many = Array.from({ length: 55 }, (_, index) => turn(index + 1));
    const marked = turn(100, { lastWord: { page: 9, word: 0 } });
    const sent = sentTurns([...many, marked], 3, { first: 0, last: 40 }, false);
    expect(sent).toHaveLength(50);
    expect(sent[0].id).toBe(6);
    expect(sent[49].id).toBe(55);
  });

  test('marks update live and marked turns are not sent', async () => {
    await answered('First', 'A1', { page: 3, word: 40 });
    await answered('Second', 'A2', { page: 3, word: 20 });
    expect(unsentMarks()).toEqual([false, false]);

    screen.visible = { first: 0, last: 30 };
    chat.refresh();
    await nextTick();
    expect(unsentMarks()).toEqual([true, false]);

    const stream = streamReply();
    submit('Third');
    await flush();
    expect(asks()[2].body.turns).toEqual([
      { question: 'Second', answer: 'A2', last_word: { page: 3, word: 20 }, spoilers: false },
    ]);
    stream.end();
    await flush();

    screen.visible = { first: 0, last: 50 };
    chat.refresh();
    await nextTick();
    expect(unsentMarks()).toEqual([false, false, false]);
  });

  test('a turn is tagged with the flags it was sent with and the word from the scope event', async () => {
    await check(spoilers(), true);
    await check(web(), true);
    await answered('First', 'A1', { page: 3, word: 33 });
    await answered('Second', 'A2', null);
    const stream = streamReply();
    submit('Third');
    await flush();
    expect(asks()[2].body.turns).toEqual([
      { question: 'First', answer: 'A1', last_word: { page: 3, word: 33 }, spoilers: true },
      { question: 'Second', answer: 'A2', last_word: null, spoilers: true },
    ]);
    expect(asks()[2].body.web).toBe(true);
    stream.end();
  });
});

describe('question field and buttons', () => {
  test('the field is one line of at most 1,000 characters with Send on the phone keyboard', () => {
    expect(field().type).toBe('text');
    expect(field().maxLength).toBe(1000);
    expect(field().getAttribute('enterkeyhint')).toBe('send');
  });

  test('Enter confirming an input-method composition does not send', () => {
    const composing = new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, cancelable: true });
    field().dispatchEvent(composing);
    expect(composing.defaultPrevented).toBe(true);
    const plain = new KeyboardEvent('keydown', { key: 'Enter', cancelable: true });
    field().dispatchEvent(plain);
    expect(plain.defaultPrevented).toBe(false);
  });

  test('Send needs text and no reply coming; Stop only while a reply is coming', async () => {
    expect(sendButton().disabled).toBe(true);
    expect(stopButton().disabled).toBe(true);
    type('   ');
    await nextTick();
    expect(sendButton().disabled).toBe(true);
    type('Who?');
    await nextTick();
    expect(sendButton().disabled).toBe(false);

    const stream = streamReply();
    submit('Who?');
    await flush();
    type('Next');
    await nextTick();
    expect(sendButton().disabled).toBe(true);
    expect(stopButton().disabled).toBe(false);

    stream.send({ event: 'answer', text: 'Him.', passages_read: [] });
    await flush();
    expect(sendButton().disabled).toBe(false);
    expect(stopButton().disabled).toBe(true);
  });

  test('the flags start off and survive New chat', async () => {
    expect(spoilers().checked).toBe(false);
    expect(web().checked).toBe(false);

    await check(spoilers(), true);
    await check(web(), true);
    el<HTMLButtonElement>('.book-chat-new').click();
    await nextTick();
    expect(spoilers().checked).toBe(true);
    expect(web().checked).toBe(true);
  });

  test('the web warning shows only with spoilers off and web on', async () => {
    const warning = el<HTMLElement>('.book-chat-web-warning');
    expect(warning.textContent).toBe('. The AI may know the ending, and Wikipedia may reveal it.');
    expect(warning.hidden).toBe(true);
    await check(web(), true);
    expect(warning.hidden).toBe(false);
    await check(spoilers(), true);
    expect(warning.hidden).toBe(true);
    expect(el('.book-chat-limit').textContent).toBe('Reads the whole book');
  });
});

describe('sending', () => {
  test('waits for the screen to show the text as it is now', async () => {
    mount({
      textIsCurrent: async () => {
        await flush();
        screen.visible = { first: 11, last: 41 };
      },
    });
    const stream = streamReply();
    submit('Who?');
    await flush();
    await flush();
    expect(asks()[0].body.visible).toEqual({ first: 11, last: 41 });
    stream.end();
  });

  test('the request carries the snapshot, both flags and the decoded CSRF token', async () => {
    screen.selection = { first: 12, last: 14 };
    await check(web(), true);
    const stream = streamReply();
    submit('  Who is he?  ');
    await flush();
    expect(asks()[0].body).toEqual({
      book_code: 'the-book',
      page: 3,
      visible: { first: 10, last: 40 },
      selection: { first: 12, last: 14 },
      question: 'Who is he?',
      turns: [],
      spoilers: false,
      web: true,
    });
    expect(new Headers(asks()[0].headers).get('X-CSRFToken')).toBe('the token');
    stream.end();
  });

  test('a selection not wholly on screen is not sent', async () => {
    screen.selection = { first: 5, last: 14 };
    const stream = streamReply();
    submit('Who?');
    await flush();
    expect(asks()[0].body.selection).toBeNull();
    stream.end();
  });

  test('while the reply is coming the question shows with a spinner and the latest progress line', async () => {
    const stream = streamReply();
    submit('How did he get the job?');
    await flush();
    const [asking] = turns();
    expect(asking.querySelector('.book-chat-question')!.textContent).toBe('How did he get the job?');
    expect(asking.querySelector('.spinner')).not.toBeNull();

    stream.send({ event: 'scope', last_word: { page: 3, word: 40 }, spoilers: false });
    stream.send({ event: 'progress', tool: 'find_text', text: 'Searching the book for "job"…' });
    stream.send({ event: 'progress', tool: 'read_passage', text: 'Reading the passage around H1…' });
    await flush();
    expect(turns()[0].querySelector('.book-chat-progress')!.textContent).toBe('Reading the passage around H1…');

    stream.send({ event: 'answer', text: 'By a letter.', passages_read: [] }, { event: 'done' });
    stream.end();
    await flush();
    expect(turns()[0].querySelector('.spinner')).toBeNull();
    expect(turns()[0].querySelector('.book-chat-answer')!.textContent).toBe('By a letter.');
  });

  test('an answer completes the turn even if done never arrives', async () => {
    const stream = streamReply();
    submit('Who?');
    await flush();
    stream.send({ event: 'answer', text: 'Him.', passages_read: [] });
    await flush();
    expect(turns()[0].dataset.state).toBe('done');
    stream.fail(new TypeError('network error'));
    await flush();
    expect(turns()[0].dataset.state).toBe('done');
    expect(turns()[0].querySelector('.book-chat-retry')).toBeNull();
  });

  test('a later page change does not alter a question already sent', async () => {
    const stream = streamReply();
    submit('Who?');
    await flush();
    screen.page = 1;
    screen.visible = { first: 0, last: 5 };
    await flush();
    expect(asks()[0].body).toMatchObject({ page: 3, visible: { first: 10, last: 40 } });
    stream.end();
  });

  test('after paging, Retry asks again from where the reader is now, with the turns the marks say', async () => {
    await answered('Before', 'A0', { page: 3, word: 20 });
    await answered('Early', 'A1', { page: 1, word: 2 });
    const first = streamReply();
    submit('Who?');
    await flush();
    first.end();
    await flush();
    expect(turns()[2].querySelector('.book-chat-note')!.textContent).toBe('No reply came.');

    screen.page = 1;
    screen.visible = { first: 0, last: 5 };
    screen.selection = { first: 1, last: 2 };
    await check(spoilers(), true);
    await check(web(), true);
    chat.refresh();
    await nextTick();
    expect(unsentMarks().slice(0, 2)).toEqual([true, false]);

    const second = streamReply();
    (turns()[2].querySelector('.book-chat-retry') as HTMLButtonElement).click();
    await flush();
    expect(asks()[3].body).toEqual({
      book_code: 'the-book',
      page: 1,
      visible: { first: 0, last: 5 },
      selection: { first: 1, last: 2 },
      question: 'Who?',
      spoilers: true,
      web: true,
      turns: [{ question: 'Early', answer: 'A1', last_word: { page: 1, word: 2 }, spoilers: false }],
    });
    second.send({ event: 'answer', text: 'Him.', passages_read: [] });
    second.end();
    await flush();
    expect(turns().map(item => item.querySelector('.book-chat-question')!.textContent))
      .toEqual(['Before', 'Early', 'Who?']);
    expect(turns()[2].dataset.state).toBe('done');
  });
});

describe('stop, errors, no reply and refusals', () => {
  test('Stop discards the reply and keeps the question marked Stopped, with Retry', async () => {
    const stream = streamReply();
    submit('Who?');
    await flush();
    stopButton().click();
    await nextTick();
    expect(asks()[0].signal!.aborted).toBe(true);
    expect(turns()[0].dataset.state).toBe('stopped');
    expect(turns()[0].querySelector('.book-chat-note')!.textContent).toBe('Stopped');
    expect(turns()[0].querySelector('.book-chat-retry')).not.toBeNull();

    stream.send({ event: 'answer', text: 'Late.', passages_read: [] });
    await flush();
    expect(turns()[0].dataset.state).toBe('stopped');
    expect(turns()[0].querySelector('.book-chat-answer')).toBeNull();
  });

  test('an error event shows the server alert under the question, with Retry', async () => {
    const stream = streamReply();
    submit('Who?');
    await flush();
    stream.send({ event: 'error', kind: 'busy', html: '<div class="alert alert-warning">The free AI pool is busy right now.</div>' });
    await flush();
    expect(turns()[0].querySelector('.alert')!.textContent).toBe('The free AI pool is busy right now.');
    expect(turns()[0].querySelector('.book-chat-retry')).not.toBeNull();
  });

  test.each([
    ['the reply ends without an answer', (stream: ControlledStream) => { stream.send({ event: 'done' }); stream.end(); }],
    ['the connection drops', (stream: ControlledStream) => stream.fail(new TypeError('network error'))],
  ])('no reply when %s', async (_name, finish) => {
    const stream = streamReply();
    submit('Who?');
    await flush();
    finish(stream);
    await flush();
    expect(turns()[0].querySelector('.book-chat-note')!.textContent).toBe('No reply came.');
    expect(turns()[0].querySelector('.book-chat-retry')).not.toBeNull();
  });

  test('no reply when the server cannot be reached', async () => {
    replies.push(unreachable);
    submit('Who?');
    await flush();
    expect(turns()[0].querySelector('.book-chat-note')!.textContent).toBe('No reply came.');
  });

  test.each([400, 403, 404])('a %s refusal shows in red under the field and the question goes back ahead of new text', async status => {
    let refuse: (response: Response) => void = () => undefined;
    replies.push(() => new Promise(resolve => { refuse = resolve; }));
    submit('Who?');
    await flush();
    type('typed since');
    refuse(Response.json({ error: `Refused ${status}.` }, { status }));
    await flush();
    expect(refusal().hidden).toBe(false);
    expect(refusal().textContent).toBe(`Refused ${status}.`);
    expect(refusal().classList.contains('refusal')).toBe(true);
    expect(field().value).toBe('Who? typed since');
    expect(turns()).toHaveLength(0);
    expect(root().querySelector('.book-chat-retry')).toBeNull();
  });

  test('stopped and failed questions are never sent as earlier turns; a new question discards them', async () => {
    await answered('Kept', 'A1', { page: 3, word: 10 });
    const stopped = streamReply();
    submit('Stopped one');
    await flush();
    stopButton().click();
    stopped.end();

    const stream = streamReply();
    submit('Next');
    await flush();
    expect(asks()[2].body.turns.map((item: any) => item.question)).toEqual(['Kept']);
    expect(turns().map(item => item.querySelector('.book-chat-question')!.textContent)).toEqual(['Kept', 'Next']);
    stream.send({ event: 'error', kind: 'busy', html: '<div class="alert">busy</div>' });
    await flush();

    const third = streamReply();
    submit('Third');
    await flush();
    expect(asks()[3].body.turns.map((item: any) => item.question)).toEqual(['Kept']);
    expect(turns().map(item => item.querySelector('.book-chat-question')!.textContent)).toEqual(['Kept', 'Third']);
    third.end();
  });

  test('New chat clears a refusal message', async () => {
    replies.push(() => Response.json({ error: 'Too long.' }, { status: 400 }));
    submit('Refused one');
    await flush();
    expect(refusal().hidden).toBe(false);
    el<HTMLButtonElement>('.book-chat-new').click();
    await nextTick();
    expect(refusal().hidden).toBe(true);
    expect(refusal().textContent).toBe('');
  });

  test('New chat stops the reply, discards it and empties the turns and the field', async () => {
    await answered('One');
    const failed = streamReply();
    submit('Two');
    await flush();
    failed.end();
    await flush();
    const coming = streamReply();
    (turns()[1].querySelector('.book-chat-retry') as HTMLButtonElement).click();
    await flush();
    type('draft');

    el<HTMLButtonElement>('.book-chat-new').click();
    await nextTick();

    expect(asks()[2].signal!.aborted).toBe(true);
    expect(turns()).toHaveLength(0);
    expect(field().value).toBe('');
    coming.send({ event: 'answer', text: 'Late.', passages_read: [] });
    await flush();
    expect(turns()).toHaveLength(0);

    const next = streamReply();
    submit('Fresh');
    await flush();
    expect(asks()[3].body.turns).toEqual([]);
    next.end();
  });
});

describe('jumping to a passage read', () => {
  async function answerWithPassage() {
    const stream = streamReply();
    submit('Where?');
    await flush();
    stream.send({
      event: 'answer',
      text: 'There.',
      passages_read: [{ kind: 'hit', id: 'H1', page: 1, word: 7, chapter: null, preview: 'first' }],
    });
    stream.end();
    await flush();
  }

  const passage = () => root().querySelector('.book-chat-passage') as HTMLButtonElement;

  test('jumps to the word and offers the way back once', async () => {
    await answerWithPassage();
    expect(back().hidden).toBe(true);
    passage().focus();
    passage().click();
    await flush();
    expect(document.activeElement).toBe(document.body);
    expect(screen.calls).toEqual(['jump 1:7']);
    expect(back().hidden).toBe(false);
    expect(back().textContent).toBe('Back to where you were');

    back().click();
    await flush();
    expect(screen.calls).toEqual(['jump 1:7', 'back']);
    expect(back().hidden).toBe(true);
    expect(turns()).toHaveLength(1);
  });

  test('another jump hides the way back', async () => {
    await answerWithPassage();
    passage().click();
    await flush();
    chat.jumped();
    await nextTick();
    expect(back().hidden).toBe(true);
  });

  test.each([
    ['the jump fails', () => { screen.jumpTo = false; }],
    ['the jump throws', () => { screen.jumpTo = new Error('page failed'); }],
  ])('when %s the list says the passage could not be opened', async (_name, breakIt) => {
    await answerWithPassage();
    breakIt();
    passage().click();
    await flush();
    expect(root().querySelector('.book-chat-jump-failed')!.textContent).toBe('Could not open this passage.');
    expect(back().hidden).toBe(true);
  });
});

describe('meaning search line', () => {
  const status = (state: string, percent = 0, reason = ''): MeaningStatus => ({ state, percent, reason });
  let isOpen: boolean;
  const checks = () => connection.to('/book/meaning-search').length;
  const line = () => el<HTMLElement>('.book-chat-meaning');
  const lineText = () => el<HTMLElement>('.book-chat-meaning-text').textContent;
  const spinner = () => el<HTMLElement>('.book-chat-meaning-spinner');
  const retry = () => el<HTMLButtonElement>('.book-chat-meaning-retry');

  function mountWithMeaning(states: (MeaningStatus | null)[], open = true): void {
    connection.calls.length = 0;
    meaningStates = states;
    isOpen = open;
    mount({ isOpen: () => isOpen });
  }

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  test('says what is happening, nothing once ready, unknown or unavailable', () => {
    expect(meaningLine(status('waiting'))).toBe('Preparing meaning search for this book… 0%');
    expect(meaningLine(status('preparing', 35))).toBe('Preparing meaning search for this book… 35%');
    expect(meaningLine(status('downloading'))).toBe('Downloading the meaning-search model (about 120 MB) once…');
    expect(meaningLine(status('failed', 0, 'preparing took too long'))).toBe(
      'Meaning search is unavailable for this book: preparing took too long.',
    );
    expect(meaningLine(status('failed', 0, 'it broke.'))).toBe('Meaning search is unavailable for this book: it broke.');
    for (const state of ['ready', 'none', 'unavailable']) expect(meaningLine(status(state))).toBe('');
    expect(meaningLine(null)).toBe('');
  });

  test('the line sits under the limit line', () => {
    const limit = el<HTMLElement>('.book-chat-limit').parentElement!;
    expect(limit.nextElementSibling).toBe(line());
  });

  test('while preparing it shows a spinner and refreshes every 3 seconds until ready', async () => {
    mountWithMeaning([status('preparing', 35), status('preparing', 70), status('ready')]);
    await vi.advanceTimersByTimeAsync(0);
    expect(line().hidden).toBe(false);
    expect(spinner().hidden).toBe(false);
    expect(retry().hidden).toBe(true);
    expect(lineText()).toBe('Preparing meaning search for this book… 35%');
    await vi.advanceTimersByTimeAsync(2_999);
    expect(checks()).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(checks()).toBe(2);
    expect(lineText()).toBe('Preparing meaning search for this book… 70%');
    await vi.advanceTimersByTimeAsync(3_000);
    expect(checks()).toBe(3);
    expect(line().hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(checks()).toBe(3);
  });

  test('a failed check keeps the line as it was and checks again 3 seconds later', async () => {
    mountWithMeaning([status('preparing', 35), null, status('preparing', 70)]);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(3_000);
    expect(checks()).toBe(2);
    expect(line().hidden).toBe(false);
    expect(spinner().hidden).toBe(false);
    expect(lineText()).toBe('Preparing meaning search for this book… 35%');
    await vi.advanceTimersByTimeAsync(2_999);
    expect(checks()).toBe(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(checks()).toBe(3);
    expect(lineText()).toBe('Preparing meaning search for this book… 70%');
  });

  test('a failed first check also tries again', async () => {
    mountWithMeaning([null, status('waiting')]);
    await vi.advanceTimersByTimeAsync(0);
    expect(line().hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(3_000);
    expect(checks()).toBe(2);
    expect(lineText()).toBe('Preparing meaning search for this book… 0%');
  });

  test('the first time it says the model is downloaded once', async () => {
    mountWithMeaning([status('downloading')]);
    await vi.advanceTimersByTimeAsync(0);
    expect(lineText()).toBe('Downloading the meaning-search model (about 120 MB) once…');
    expect(spinner().hidden).toBe(false);
  });

  test('it does not refresh while the chat is closed and refreshes again when it opens', async () => {
    mountWithMeaning([status('preparing', 10)], false);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(checks()).toBe(1);
    isOpen = true;
    await chat.checkMeaning();
    await vi.advanceTimersByTimeAsync(3_000);
    expect(checks()).toBe(3);
  });

  test('nothing shows when meaning search is unavailable or the book has no index yet', async () => {
    for (const state of ['unavailable', 'none', 'ready']) {
      mountWithMeaning([status(state)]);
      await vi.advanceTimersByTimeAsync(3_000);
      expect(line().hidden).toBe(true);
      expect(checks()).toBe(1);
    }
  });

  test('a failure shows its reason with Retry, which starts the build again', async () => {
    mountWithMeaning([status('failed', 0, 'preparing took too long')]);
    await vi.advanceTimersByTimeAsync(0);
    expect(lineText()).toBe('Meaning search is unavailable for this book: preparing took too long.');
    expect(spinner().hidden).toBe(true);
    expect(retry().hidden).toBe(false);
    meaningStates = [status('preparing', 5)];
    retry().click();
    await vi.advanceTimersByTimeAsync(0);
    expect(connection.to('/book/meaning-search/retry')).toHaveLength(1);
    expect(lineText()).toBe('Preparing meaning search for this book… 0%');
    expect(retry().hidden).toBe(true);
    await vi.advanceTimersByTimeAsync(3_000);
    expect(lineText()).toBe('Preparing meaning search for this book… 5%');
  });

  test('sending a question checks the state once the server has the question', async () => {
    mountWithMeaning([status('none')]);
    await vi.advanceTimersByTimeAsync(0);
    meaningStates = [status('waiting')];
    const stream = streamReply();
    submit('Who?');
    await vi.advanceTimersByTimeAsync(0);
    expect(checks()).toBe(1);
    stream.send({ event: 'scope', last_word: null, spoilers: false });
    await vi.advanceTimersByTimeAsync(0);
    expect(checks()).toBe(2);
    expect(lineText()).toBe('Preparing meaning search for this book… 0%');
  });
});

describe('other books', () => {
  const OFFER = { calibre_id: 9, title: 'Ocean Song', author: 'Ada Bell' };
  const starts = () => connection.to('/book/look-inside').map(({ init }) => String(init.body));
  const offer = () => el<HTMLElement>('.book-chat-offer');
  const offerText = () => offer().querySelector('.book-chat-offer-line')!.textContent;
  const lookInside = () => offer().querySelector<HTMLButtonElement>('.book-chat-look-inside');
  const addBox = () => offer().querySelector<HTMLInputElement>('.book-chat-offer-add');
  const status = (state: string, percent = 0): LookInsideStatus => ({ state, percent });

  async function answeredWithOffer(question = 'Is it like Ocean Song?', offers = [OFFER]): Promise<void> {
    const stream = streamReply();
    submit(question);
    await vi.advanceTimersByTimeAsync(0);
    stream.send(
      { event: 'scope', last_word: null, spoilers: false },
      { event: 'answer', text: 'From what I know…', passages_read: [], offers },
      { event: 'done' },
    );
    stream.end();
    await vi.advanceTimersByTimeAsync(0);
  }

  beforeEach(() => {
    vi.useFakeTimers();
    lookInsideStates = [status('reading')];
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  test('another book\'s passage is a text line with its title, not a link', async () => {
    const passage = { kind: 'hit' as const, id: 'H3', page: 2, word: 5, chapter: 'Two', preview: 'the violin', book: 'Ocean Café' };
    expect(passageLine(passage)).toBe('Ocean Café · Two — the violin');
    expect(passageLine({ ...passage, chapter: null })).toBe('Ocean Café — the violin');
    const stream = streamReply();
    submit('Where?');
    await vi.advanceTimersByTimeAsync(0);
    stream.send({ event: 'answer', text: 'There.', passages_read: [passage] });
    await vi.advanceTimersByTimeAsync(0);
    const item = el<HTMLElement>('.book-chat-passages li');
    expect(item.textContent).toBe('Ocean Café · Two — the violin');
    expect(item.querySelector('a, button')).toBeNull();
  });

  test('an offer under the answer: the book, Look inside and an unticked "Also add"', async () => {
    await answeredWithOffer('Is it like Ocean Song?', [OFFER, { ...OFFER, calibre_id: 10, title: 'Sea', author: '' }]);
    const offers = Array.from(root().querySelectorAll('.book-chat-offer'));
    expect(offers).toHaveLength(2);
    expect(offerText()).toBe('“Ocean Song” by Ada Bell is in your Calibre library.');
    expect(lookInside()!.textContent).toBe('Look inside');
    expect(addBox()!.checked).toBe(false);
    expect(offer().textContent).toContain('Also add to the lexiflux library');
  });

  test('Look inside reads, prepares, then asks the same question again marked with the book', async () => {
    await answeredWithOffer();
    await check(addBox()!, true);
    lookInsideStates = [status('reading'), status('preparing', 35), status('downloading'), status('ready')];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    expect(starts()).toEqual(['calibre-id=9&add=1']);
    expect(offerText()).toBe('Reading “Ocean Song” from Calibre…');
    expect(lookInside()).toBeNull();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe('Preparing meaning search for “Ocean Song”… 35%');
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe('Downloading the meaning-search model (about 120 MB) once…');
    const again = streamReply();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(asks()).toHaveLength(2);
    expect(asks()[1].body.question).toBe('Is it like Ocean Song?');
    expect(offerText()).toBe('Read — asked again below');
    const last = turns()[turns().length - 1];
    expect(last.querySelector('.book-chat-asked-again')!.textContent).toBe('Asked again with “Ocean Song”');
    again.end();
  });

  test('the question is asked again with the checkboxes as they are now', async () => {
    await answeredWithOffer();
    lookInsideStates = [status('ready')];
    await check(spoilers(), true);
    streamReply();
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    expect(asks()[1].body.spoilers).toBe(true);
  });

  test('the re-ask waits until a reply in progress ends', async () => {
    await answeredWithOffer();
    lookInsideStates = [status('reading'), status('ready')];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    const other = streamReply();
    submit('Another question');
    await vi.advanceTimersByTimeAsync(1_000);
    expect(asks().map(ask => ask.body.question)).toEqual(['Is it like Ocean Song?', 'Another question']);
    const again = streamReply();
    other.send({ event: 'answer', text: 'Done.', passages_read: [] });
    other.end();
    await vi.advanceTimersByTimeAsync(0);
    expect(asks().map(ask => ask.body.question)).toEqual([
      'Is it like Ocean Song?', 'Another question', 'Is it like Ocean Song?',
    ]);
    again.end();
  });

  test('a failure replaces the offer with "Couldn\'t read this book."', async () => {
    await answeredWithOffer();
    lookInsideStates = [status('failed')];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    expect(offerText()).toBe("Couldn't read this book.");
    expect(asks()).toHaveLength(1);
  });

  test('a failed status check keeps the progress line and checks again', async () => {
    await answeredWithOffer();
    lookInsideStates = [status('reading'), status('preparing', 35), null, null, status('preparing', 70)];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe('Preparing meaning search for “Ocean Song”… 35%');
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe('Preparing meaning search for “Ocean Song”… 35%');
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe('Preparing meaning search for “Ocean Song”… 35%');
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe('Preparing meaning search for “Ocean Song”… 70%');
  });

  test('a start request that got no answer keeps reading and checks the status', async () => {
    await answeredWithOffer();
    lookInsideStates = [null, status('failed')];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    expect(offerText()).toBe('Reading “Ocean Song” from Calibre…');
    await vi.advanceTimersByTimeAsync(1_000);
    expect(offerText()).toBe("Couldn't read this book.");
  });

  test('New chat while a reply is coming drops the re-ask of a book that becomes ready', async () => {
    await answeredWithOffer();
    lookInsideStates = [status('reading'), status('reading'), status('ready')];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    const other = streamReply();
    submit('Another question');
    await vi.advanceTimersByTimeAsync(2_000);
    el<HTMLButtonElement>('.book-chat-new').click();
    other.end();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(asks().map(ask => ask.body.question)).toEqual(['Is it like Ocean Song?', 'Another question']);
  });

  test('New chat drops a pending re-ask', async () => {
    await answeredWithOffer();
    lookInsideStates = [status('reading'), status('ready')];
    lookInside()!.click();
    await vi.advanceTimersByTimeAsync(0);
    el<HTMLButtonElement>('.book-chat-new').click();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(asks()).toHaveLength(1);
    expect(turns()).toHaveLength(0);
  });
});

test('without a connection the field says so, and works again when it is back', async () => {
  const online = ref(true);
  mount({ connection: { online: () => online.value, send: connection.send, returned: connection.returned } });
  type('typed');
  online.value = false;
  await nextTick();
  expect([field().disabled, field().placeholder]).toEqual([true, 'Needs a connection']);
  expect(sendButton().disabled).toBe(true);
  online.value = true;
  await nextTick();
  expect([field().disabled, field().placeholder]).toEqual([false, 'Ask about the book']);
  expect(field().value).toBe('typed');
  expect(sendButton().disabled).toBe(false);
});

test('Send works while a phone keyboard still composes the word', async () => {
  field().dispatchEvent(new CompositionEvent('compositionstart'));
  type('Who');
  await nextTick();
  expect(sendButton().disabled).toBe(false);
});

test('a question asked scrolls into view; one that is refused leaves the scrolling alone', async () => {
  const scrolled = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {});
  await answered('First');
  expect(scrolled.mock.contexts).toEqual([turns()[0]]);
  expect(scrolled).toHaveBeenCalledWith({ block: 'nearest' });
  replies.push(() => new Response('{}', { status: 400 }));
  submit('Second');
  await flush();
  expect(turns()).toHaveLength(1);
  expect(scrolled).toHaveBeenCalledTimes(2);
  scrolled.mockRestore();
});

test('progress in one turn does not take the focus from an earlier one', async () => {
  const earlier = streamReply();
  submit('Where?');
  await flush();
  earlier.send({
    event: 'answer',
    text: 'There.',
    passages_read: [{ kind: 'hit', id: 'H1', page: 1, word: 7, chapter: null, preview: 'first' }],
  });
  earlier.end();
  await flush();
  const passage = el<HTMLButtonElement>('.book-chat-passage');
  passage.focus();

  const stream = streamReply();
  submit('Next');
  await flush();
  stream.send({ event: 'progress', text: 'Searching…' });
  await flush();
  expect(el('.book-chat-progress').textContent).toBe('Searching…');
  expect(document.activeElement).toBe(passage);
  stream.send({ event: 'answer', text: 'Here.', passages_read: [] });
  stream.end();
  await flush();
  expect(document.activeElement).toBe(passage);
});

describe('leaving the reader', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  const preparing = { state: 'preparing', percent: 5, reason: '' };

  test('stops the reply that is coming', async () => {
    const stream = streamReply();
    submit('Who?');
    await vi.advanceTimersByTimeAsync(0);
    pane!.unmount();
    expect(asks()[0].signal!.aborted).toBe(true);
    stream.end();
  });

  test.each([
    ['between two checks', 0],
    ['while a check is under way', 3_000],
  ])('stops all polling %s', async (_name, wait) => {
    meaningStates = [preparing];
    mount();
    lookInsideStates = Array.from({ length: 9 }, () => preparing);
    const stream = streamReply();
    submit('Is it like Ocean Song?');
    await vi.advanceTimersByTimeAsync(0);
    stream.send({
      event: 'answer', text: 'Yes.', passages_read: [], offers: [{ calibre_id: 9, title: 'Ocean Song', author: '' }],
    });
    stream.end();
    await vi.advanceTimersByTimeAsync(0);
    el<HTMLButtonElement>('.book-chat-look-inside').click();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(connection.to('/book/look-inside/status')).toHaveLength(1);

    if (wait) vi.advanceTimersByTime(wait);
    const sent = connection.calls.length;
    pane!.unmount();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(connection.calls).toHaveLength(sent);
  });
});
