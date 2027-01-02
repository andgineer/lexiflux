import { csrfToken } from '../api';
import type { Connection } from './connection';

export interface MeaningStatus {
  state: string;
  percent: number;
  reason: string;
}

export interface LookInsideStatus {
  state: string;
  percent: number;
}

const MEANING_URL = '/book/meaning-search';
const MEANING_RETRY_URL = '/book/meaning-search/retry';
const LOOK_INSIDE_URL = '/book/look-inside';
const LOOK_INSIDE_STATUS_URL = '/book/look-inside/status';

// Null when no answer came.
async function request<T>(
  connection: Connection,
  url: string,
  form?: Record<string, string>,
  notFound: T | null = null,
): Promise<T | null> {
  try {
    const response = await connection.send(url, form && {
      method: 'POST',
      headers: { 'X-CSRFToken': csrfToken() },
      body: new URLSearchParams(form),
    });
    if (response.status === 404) return notFound;
    return response.ok ? (await response.json()) as T : null;
  } catch {
    return null;
  }
}

export function fetchMeaningStatus(connection: Connection, bookCode: string): Promise<MeaningStatus | null> {
  return request(connection, `${MEANING_URL}?book-code=${encodeURIComponent(bookCode)}`);
}

export function retryMeaningSearch(connection: Connection, bookCode: string): Promise<MeaningStatus | null> {
  return request(connection, MEANING_RETRY_URL, { 'book-code': bookCode });
}

// The book or the read is unknown.
const UNKNOWN: LookInsideStatus = { state: 'failed', percent: 0 };

export function startLookInside(connection: Connection, calibreId: number, add: boolean): Promise<LookInsideStatus | null> {
  return request(connection, LOOK_INSIDE_URL, { 'calibre-id': String(calibreId), add: add ? '1' : '0' }, UNKNOWN);
}

export function fetchLookInside(connection: Connection, calibreId: number): Promise<LookInsideStatus | null> {
  return request(connection, `${LOOK_INSIDE_STATUS_URL}?calibre-id=${calibreId}`, undefined, UNKNOWN);
}
