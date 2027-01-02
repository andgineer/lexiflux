import { beforeEach, expect, test } from 'vitest';
import {
  fetchLookInside, fetchMeaningStatus, retryMeaningSearch, startLookInside,
} from '../../src/reader/bookChatServer';
import { TestConnection } from '../support/textPage';

let connection: TestConnection;

beforeEach(() => {
  document.cookie = 'csrftoken=the%20token';
  connection = new TestConnection();
});

test('the state is read for this book and Retry posts it with the CSRF token', async () => {
  connection.answer = () => Response.json({ state: 'preparing', percent: 35, reason: '' });
  await expect(fetchMeaningStatus(connection, 'a b')).resolves.toEqual({ state: 'preparing', percent: 35, reason: '' });
  expect(connection.calls[0].url).toBe('/book/meaning-search?book-code=a%20b');
  await retryMeaningSearch(connection, 'the-book');
  const { url, init } = connection.calls[1];
  expect(url).toBe('/book/meaning-search/retry');
  expect(init.method).toBe('POST');
  expect(new Headers(init.headers).get('X-CSRFToken')).toBe('the token');
  expect(String(init.body)).toBe('book-code=the-book');
});

test('a refused or failed request reads as no state', async () => {
  connection.answer = () => new Response('', { status: 403 });
  await expect(fetchMeaningStatus(connection, 'x')).resolves.toBeNull();
  connection.reachable = false;
  await expect(fetchMeaningStatus(connection, 'x')).resolves.toBeNull();
  await expect(retryMeaningSearch(connection, 'x')).resolves.toBeNull();
});

test('Look inside: start posts the book and the checkbox with the CSRF token; status reads it', async () => {
  connection.answer = () => Response.json({ state: 'reading', percent: 0 });
  expect(await startLookInside(connection, 9, true)).toEqual({ state: 'reading', percent: 0 });
  const { url, init } = connection.calls[0];
  expect(url).toBe('/book/look-inside');
  expect(new Headers(init.headers).get('X-CSRFToken')).toBe('the token');
  expect(String(init.body)).toBe('calibre-id=9&add=1');
  expect(await fetchLookInside(connection, 9)).toEqual({ state: 'reading', percent: 0 });
  expect(connection.calls[1].url).toBe('/book/look-inside/status?calibre-id=9');
  connection.answer = () => new Response('', { status: 404 });
  expect(await fetchLookInside(connection, 9)).toEqual({ state: 'failed', percent: 0 });
  expect(await startLookInside(connection, 9, false)).toEqual({ state: 'failed', percent: 0 });
  connection.answer = () => new Response('', { status: 500 });
  expect(await fetchLookInside(connection, 9)).toBeNull();
  connection.reachable = false;
  expect(await fetchLookInside(connection, 9)).toBeNull();
});
