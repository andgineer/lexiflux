/** The server did not answer, or something else answered in its place. */
export class Unreachable extends Error {}

/** The session is over: only signing in helps. */
export class SignedOut extends Error {}

export class Refused extends Error {
  constructor(readonly status: number) {
    super(`the server answered ${status}`);
  }

  /** The server failed: the same request may succeed later. */
  get mayPass(): boolean {
    return this.status >= 500;
  }
}

const TIMEOUT_MS = 20_000;
/** Enough for a part of a book on a poor connection. */
export const DOWNLOAD_TIMEOUT_MS = 60_000;
const LOGIN_PATH = "/accounts/login/";

export function csrfToken(): string {
  return /(?:^|;\s*)csrftoken=([^;]+)/.exec(document.cookie)?.[1] ?? "";
}

async function ask(url: string, timeout: number, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(url, {
      cache: "no-store",
      signal: AbortSignal.timeout(timeout),
      ...init,
    });
  } catch {
    throw new Unreachable(url);
  }
  if (response.status === 401) throw new SignedOut(url);
  if (response.redirected) {
    const { origin, pathname } = new URL(response.url);
    if (origin === location.origin && pathname === LOGIN_PATH) throw new SignedOut(url);
  }
  // The proxy in front of a stopped server.
  if ([502, 503, 504].includes(response.status)) throw new Unreachable(url);
  if (!response.ok) throw new Refused(response.status);
  return response;
}

export async function getJson<T>(url: string, timeout = TIMEOUT_MS): Promise<T> {
  const response = await ask(url, timeout);
  try {
    return (await response.json()) as T;
  } catch {
    // The page of a captive portal, or a cut connection.
    throw new Unreachable(url);
  }
}

export async function getFile(url: string): Promise<{ type: string; data: ArrayBuffer }> {
  const response = await ask(url, DOWNLOAD_TIMEOUT_MS);
  const type = response.headers.get("Content-Type") ?? "";
  if (type.startsWith("text/html")) throw new Unreachable(url);
  try {
    return { type, data: await response.arrayBuffer() };
  } catch {
    throw new Unreachable(url);
  }
}

export async function signOutOfServer(): Promise<void> {
  try {
    const headers = { "X-CSRFToken": csrfToken() };
    await ask("/accounts/logout/", TIMEOUT_MS, { method: "POST", headers });
  } catch (err) {
    // The answer leads to the login page, which is what signing out is about.
    if (!(err instanceof SignedOut)) throw err;
  }
}

export function loginUrl(next: string): string {
  return `${LOGIN_PATH}?next=${encodeURIComponent(next)}`;
}
