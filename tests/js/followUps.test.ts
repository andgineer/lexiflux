import { TextDecoder, TextEncoder } from 'util';
import fetchMock from 'jest-fetch-mock';

Object.assign(global, { TextDecoder, TextEncoder });

class ControlledStream {
  private encoder = new TextEncoder();
  private queue: ({ done: boolean; value?: Uint8Array } | Error)[] = [];
  private waiting: ((result: { done: boolean; value?: Uint8Array }) => void) | null = null;
  private failWith: ((error: Error) => void) | null = null;

  reader = {
    read: (): Promise<{ done: boolean; value?: Uint8Array }> => {
      const next = this.queue.shift();
      if (next instanceof Error) return Promise.reject(next);
      if (next) return Promise.resolve(next);
      return new Promise((resolve, reject) => {
        this.waiting = resolve;
        this.failWith = reject;
      });
    },
  };

  send(...events: object[]): void {
    for (const event of events) {
      this.deliver({ done: false, value: this.encoder.encode(JSON.stringify(event) + '\n') });
    }
  }

  end(): void {
    this.deliver({ done: true });
  }

  fail(error: Error): void {
    const reject = this.failWith;
    if (!reject) {
      this.queue.push(error);
      return;
    }
    this.waiting = null;
    this.failWith = null;
    reject(error);
  }

  private deliver(result: { done: boolean; value?: Uint8Array }): void {
    if (this.waiting) {
      const resolve = this.waiting;
      this.waiting = null;
      this.failWith = null;
      resolve(result);
    } else {
      this.queue.push(result);
    }
  }
}

type Reply =
  | { kind: 'stream'; stream: ControlledStream }
  | { kind: 'status'; status: number; error?: string }
  | { kind: 'unreachable' };

let replies: Reply[] = [];
let asks: { body: any; headers: any; signal: AbortSignal }[] = [];

const flush = async () => {
  for (let i = 0; i < 5; i++) await new Promise(resolve => setTimeout(resolve, 0));
};
const chat = () => document.getElementById('lexical-chat-1') as HTMLElement;
const field = () => chat().querySelector('.follow-up-field') as HTMLInputElement;
const sendButton = () => chat().querySelector('.follow-up-send') as HTMLButtonElement;
const turns = () => Array.from(chat().querySelectorAll<HTMLElement>('.follow-up-turn'));
const refusal = () => chat().querySelector('.follow-up-refusal') as HTMLElement;
const params = new URLSearchParams({
  'word-ids': '3.4',
  'book-code': 'test-book',
  'book-page-number': '5',
  'lexical-article': '1',
});

function streamReply(): ControlledStream {
  const stream = new ControlledStream();
  replies.push({ kind: 'stream', stream });
  return stream;
}

function type(text: string): void {
  field().value = text;
  field().dispatchEvent(new Event('input'));
}

function submit(text: string): void {
  type(text);
  chat().querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }));
}

function loadFollowUps() {
  jest.resetModules();
  return require('../../lexiflux/viewport/followUps');
}

beforeEach(() => {
  replies = [];
  asks = [];
  document.cookie = 'csrftoken=the-token';
  document.body.innerHTML = `
    <div id="lexical-content-1" class="lexical-content"></div>
    <div id="lexical-chat-1" class="lexical-chat"></div>
  `;
  fetchMock.resetMocks();
  fetchMock.mockImplementation(((input: string, init: RequestInit) => {
    asks.push({ body: JSON.parse(String(init.body)), headers: init.headers, signal: init.signal as AbortSignal });
    const reply = replies.shift();
    if (!reply || reply.kind === 'unreachable') return Promise.reject(new TypeError('Failed to fetch'));
    if (reply.kind === 'status') {
      return Promise.resolve({ ok: false, status: reply.status, json: () => Promise.resolve({ error: reply.error }) });
    }
    return Promise.resolve({ ok: true, status: 200, body: { getReader: () => reply.stream.reader } });
  }) as any);
});

describe('follow-up questions under an AI article', () => {
  test('shows the question at once, streams the reply under it and keeps both', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'The <b>article</b>');
    const stream = streamReply();

    submit('What does it mean?');
    await flush();

    expect(field().value).toBe('');
    expect(turns()).toHaveLength(1);
    expect(turns()[0].querySelector('.follow-up-question')!.textContent).toBe('What does it mean?');
    expect(turns()[0].querySelector('.spinner-border')).not.toBeNull();
    expect(sendButton().disabled).toBe(true);

    stream.send({ event: 'delta', text: 'It <means>' });
    await flush();
    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('It <means>');
    expect(turns()[0].querySelector('.spinner-border')).toBeNull();

    stream.send({ event: 'delta', text: ' this.' }, { event: 'done' });
    stream.end();
    await flush();
    expect(turns()[0].dataset.state).toBe('done');
    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('It <means> this.');
    expect(turns()[0].querySelector('.follow-up-retry')).toBeNull();
  });

  test('sends what the reader sees in the panel, with the CSRF token', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'The <b>article</b>');
    streamReply();

    submit('  Why?  ');
    await flush();

    expect(fetchMock.mock.calls[0][0]).toBe('/translate/ask');
    expect(asks[0].body).toEqual({
      book_code: 'test-book',
      book_page_number: 5,
      word_ids: '3.4',
      lexical_article: 1,
      article: 'The <b>article</b>',
      exchanges: [],
      question: 'Why?',
    });
    expect(asks[0].headers['X-CSRFToken']).toBe('the-token');
  });

  test('puts only completed replies into the next question\'s context', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    const first = streamReply();
    submit('First?');
    await flush();
    first.send({ event: 'delta', text: 'One.' }, { event: 'done' });
    first.end();
    await flush();

    const second = streamReply();
    submit('Second?');
    await flush();
    second.send({ event: 'delta', text: 'Half' });
    second.fail(new Error('network'));
    await flush();

    streamReply();
    submit('Third?');
    await flush();

    expect(asks[2].body.exchanges).toEqual([{ question: 'First?', answer: 'One.' }]);
    expect(asks[2].body.question).toBe('Third?');
  });

  test('allows one question at a time', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    streamReply();
    submit('First?');
    await flush();

    submit('Second?');
    await flush();

    expect(asks).toHaveLength(1);
    expect(field().value).toBe('Second?');
    expect(sendButton().disabled).toBe(true);
  });

  test('replaces the reply so far when another model\'s whole answer won', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    const stream = streamReply();
    submit('Q?');
    await flush();

    stream.send({ event: 'delta', text: 'draft' }, { event: 'replace', text: 'whole' }, { event: 'done' });
    stream.end();
    await flush();

    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('whole');
    expect(turns()[0].dataset.state).toBe('done');
  });

  test('marks a reply cut off by a dropped connection and keeps what came', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    const stream = streamReply();
    submit('Q?');
    await flush();

    stream.send({ event: 'delta', text: 'partial' });
    stream.fail(new Error('reset'));
    await flush();

    expect(turns()[0].dataset.state).toBe('cut');
    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('partial');
    expect(turns()[0].querySelector('.follow-up-cut')!.textContent).toContain('The reply was cut off.');
    expect((turns()[0].querySelector('.follow-up-retry') as HTMLButtonElement).disabled).toBe(false);
  });

  test('marks a reply the server broke off, and one that ended without finishing', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    const brokenOff = streamReply();
    submit('First?');
    await flush();
    brokenOff.send(
      { event: 'delta', text: 'part' },
      { event: 'error', kind: 'cut_off', html: '<div class="alert">cut off</div>' },
      { event: 'done' },
    );
    brokenOff.end();
    await flush();

    const unfinished = streamReply();
    submit('Second?');
    await flush();
    unfinished.send({ event: 'delta', text: 'half' });
    unfinished.end();
    await flush();

    expect(turns().map(turn => turn.dataset.state)).toEqual(['cut', 'cut']);
    expect(turns()[0].querySelector('.alert')).toBeNull();
    expect(turns()[0].textContent).toContain('The reply was cut off.');
  });

  test('keeps a question sent with no connection, and Retry sends it in the same place', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    replies.push({ kind: 'unreachable' });
    submit('Q?');
    await flush();

    expect(turns()[0].dataset.state).toBe('cut');
    expect(turns()[0].textContent).toContain('Not sent');

    const stream = streamReply();
    (turns()[0].querySelector('.follow-up-retry') as HTMLButtonElement).click();
    await flush();
    stream.send({ event: 'delta', text: 'Answer' }, { event: 'done' });
    stream.end();
    await flush();

    expect(turns()).toHaveLength(1);
    expect(turns()[0].dataset.state).toBe('done');
    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('Answer');
    expect(asks[1].body.question).toBe('Q?');
  });

  test('shows a pool that cannot answer with its alert, the question kept and Retry beside it', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    const stream = streamReply();
    submit('Q?');
    await flush();

    stream.send(
      { event: 'error', kind: 'busy', html: '<div class="alert alert-info">The AI models are busy</div>' },
      { event: 'done' },
    );
    stream.end();
    await flush();

    expect(turns()[0].dataset.state).toBe('cut');
    expect(turns()[0].querySelector('.follow-up-question')!.textContent).toBe('Q?');
    expect(turns()[0].querySelector('.alert')!.textContent).toBe('The AI models are busy');
    expect(turns()[0].querySelector('.follow-up-retry')).not.toBeNull();
  });

  test('hands a refused question back to the field with the server\'s reason', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    replies.push({ kind: 'status', status: 400, error: 'This question is too long.' });

    submit('A long question');
    await flush();

    expect(turns()).toHaveLength(0);
    expect(field().value).toBe('A long question');
    expect(refusal().hidden).toBe(false);
    expect(refusal().textContent).toBe('This question is too long.');

    streamReply();
    submit('Shorter');
    await flush();
    expect(refusal().hidden).toBe(true);
  });

  test('keeps a refused question ahead of what the reader typed while it waited', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    let answer: (value: unknown) => void = () => undefined;
    fetchMock.mockImplementationOnce((() => new Promise(resolve => { answer = resolve; })) as any);
    submit('Too much');
    await flush();
    type('typed since');

    answer({ ok: false, status: 413, json: () => Promise.resolve({ error: 'Too long to ask about.' }) });
    await flush();

    expect(field().value).toBe('Too much typed since');
    expect(refusal().textContent).toBe('Too long to ask about.');
  });

  test('closing the panel aborts the reply and empties the conversation', async () => {
    const followUps = loadFollowUps();
    followUps.openFollowUps('1', params, 'article');
    const stream = streamReply();
    submit('Q?');
    await flush();

    followUps.closeAllFollowUps();
    stream.send({ event: 'delta', text: 'late' });
    await flush();

    expect(asks[0].signal.aborted).toBe(true);
    expect(chat().innerHTML).toBe('');
  });

  test('a panel without a chat element takes no questions', () => {
    const followUps = loadFollowUps();
    chat().remove();

    followUps.openFollowUps('1', params, 'article');

    expect(document.querySelector('.follow-up-field')).toBeNull();
  });
});
