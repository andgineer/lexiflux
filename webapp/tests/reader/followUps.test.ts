import { afterEach, beforeEach, describe, expect, test } from 'vitest';
import { Unreachable } from '../../src/api';
import { FollowUps } from '../../src/reader/followUps';
import { flush, TestConnection } from '../support/textPage';
import { ControlledStream } from './controlledStream';

let replies: (() => Response)[] = [];
let connection: TestConnection;
let followUps: FollowUps;

const unreachable = (): Response => { throw new Unreachable('Failed to fetch'); };
const asks = () => connection.calls.map(({ init }) => ({ ...init, body: JSON.parse(String(init.body)) }));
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
  replies.push(() => stream.response);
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

beforeEach(() => {
  replies = [];
  connection = new TestConnection(() => (replies.shift() ?? unreachable)());
  followUps = new FollowUps(connection, id => document.getElementById(`lexical-chat-${id}`));
  document.cookie = 'csrftoken=the-token';
  document.body.innerHTML = `
    <div id="lexical-content-1" class="lexical-content"></div>
    <div id="lexical-chat-1" class="lexical-chat"></div>
  `;
});

afterEach(() => followUps.closeAll());

describe('follow-up questions under an AI article', () => {
  test('shows the question at once, streams the reply under it and keeps both', async () => {
    followUps.open('1', params, 'The <b>article</b>');
    const stream = streamReply();

    submit('What does it mean?');
    await flush();

    expect(field().value).toBe('');
    expect(turns()).toHaveLength(1);
    expect(turns()[0].querySelector('.follow-up-question')!.textContent).toBe('What does it mean?');
    expect(turns()[0].querySelector('.spinner')).not.toBeNull();
    expect(sendButton().disabled).toBe(true);

    stream.send({ event: 'delta', text: 'It <means>' });
    await flush();
    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('It <means>');
    expect(turns()[0].querySelector('.spinner')).toBeNull();

    stream.send({ event: 'delta', text: ' this.' }, { event: 'done' });
    stream.end();
    await flush();
    expect(turns()[0].dataset.state).toBe('done');
    expect(turns()[0].querySelector('.follow-up-answer')!.textContent).toBe('It <means> this.');
    expect(turns()[0].querySelector('.follow-up-retry')).toBeNull();
  });

  test('sends what the reader sees in the panel, with the CSRF token', async () => {
    followUps.open('1', params, 'The <b>article</b>');
    streamReply();

    submit('  Why?  ');
    await flush();

    expect(connection.calls[0].url).toBe('/translate/ask');
    expect(asks()[0].body).toEqual({
      book_code: 'test-book',
      book_page_number: 5,
      word_ids: '3.4',
      lexical_article: 1,
      article: 'The <b>article</b>',
      exchanges: [],
      question: 'Why?',
    });
    expect(new Headers(asks()[0].headers).get('X-CSRFToken')).toBe('the-token');
  });

  test('puts only completed replies into the next question\'s context', async () => {
    followUps.open('1', params, 'article');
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

    expect(asks()[2].body.exchanges).toEqual([{ question: 'First?', answer: 'One.' }]);
    expect(asks()[2].body.question).toBe('Third?');
  });

  test('allows one question at a time', async () => {
    followUps.open('1', params, 'article');
    streamReply();
    submit('First?');
    await flush();

    submit('Second?');
    await flush();

    expect(asks()).toHaveLength(1);
    expect(field().value).toBe('Second?');
    expect(sendButton().disabled).toBe(true);
  });

  test('replaces the reply so far when another model\'s whole answer won', async () => {
    followUps.open('1', params, 'article');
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
    followUps.open('1', params, 'article');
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
    followUps.open('1', params, 'article');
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
    followUps.open('1', params, 'article');
    replies.push(unreachable);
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
    expect(asks()[1].body.question).toBe('Q?');
  });

  test('shows a pool that cannot answer with its alert, the question kept and Retry beside it', async () => {
    followUps.open('1', params, 'article');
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
    followUps.open('1', params, 'article');
    replies.push(() => Response.json({ error: 'This question is too long.' }, { status: 400 }));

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
    followUps.open('1', params, 'article');
    let answer: (response: Response) => void = () => undefined;
    connection.answer = () => new Promise(resolve => { answer = resolve; });
    submit('Too much');
    await flush();
    type('typed since');

    answer(Response.json({ error: 'Too long to ask about.' }, { status: 413 }));
    await flush();

    expect(field().value).toBe('Too much typed since');
    expect(refusal().textContent).toBe('Too long to ask about.');
  });

  test('closing the panel aborts the reply and empties the conversation', async () => {
    followUps.open('1', params, 'article');
    const stream = streamReply();
    submit('Q?');
    await flush();

    followUps.closeAll();
    stream.send({ event: 'delta', text: 'late' });
    await flush();

    expect(asks()[0].signal!.aborted).toBe(true);
    expect(chat().innerHTML).toBe('');
  });

  test('a panel without a chat element takes no questions', () => {
    chat().remove();

    followUps.open('1', params, 'article');

    expect(document.querySelector('.follow-up-field')).toBeNull();
  });

  test('without a connection the field says so, and works again when it is back', () => {
    followUps.open('1', params, 'article');
    type('typed');
    followUps.setOnline(false);
    expect([field().disabled, field().placeholder]).toEqual([true, 'Needs a connection']);
    expect(sendButton().disabled).toBe(true);

    followUps.setOnline(true);
    expect([field().disabled, field().placeholder]).toEqual([false, 'Ask about this article']);
    expect(field().value).toBe('typed');
    expect(sendButton().disabled).toBe(false);
  });
});
