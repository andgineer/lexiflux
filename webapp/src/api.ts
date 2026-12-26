/** The server did not answer, or something else answered in its place. */
export class Unreachable extends Error {}

/** The session is over: only signing in helps. */
export class SignedOut extends Error {}

/** What the server says is wrong, and with which fields. */
export interface Fault {
  error?: string;
  fields?: Record<string, string>;
}

export class Refused extends Error {
  constructor(
    readonly status: number,
    readonly fault: Fault = {},
  ) {
    super(`the server answered ${status}`);
  }

  /** The server failed: the same request may succeed later. */
  get mayPass(): boolean {
    return this.status >= 500;
  }
}

/** Whether the same request may succeed later. */
export function mayPass(err: unknown): boolean {
  return err instanceof Unreachable || (err instanceof Refused && err.mayPass);
}

const TIMEOUT_MS = 20_000;
/** Enough for a part of a book on a poor connection. */
export const DOWNLOAD_TIMEOUT_MS = 60_000;
const LOGIN_PATH = "/accounts/login/";

export function csrfToken(): string {
  return decodeURIComponent(/(?:^|;\s*)csrftoken=([^;]+)/.exec(document.cookie)?.[1] ?? "");
}

/** The answer whatever its status is, if it is this server's and the session is not over. */
export async function send(url: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(url, { cache: "no-store", ...init });
  } catch (err) {
    if (init.signal?.aborted && !isTimeout(init.signal)) throw err;
    throw new Unreachable(url);
  }
  if (response.status === 401) throw new SignedOut(url);
  if (response.redirected) {
    const { origin, pathname } = new URL(response.url);
    if (origin === location.origin && pathname === LOGIN_PATH) throw new SignedOut(url);
  }
  return response;
}

function isTimeout(signal: AbortSignal): boolean {
  return (signal.reason as { name?: string } | undefined)?.name === "TimeoutError";
}

async function ask(url: string, timeout: number, init: RequestInit = {}): Promise<Response> {
  const response = await send(url, { signal: AbortSignal.timeout(timeout), ...init });
  // The proxy in front of a stopped server.
  if ([502, 503, 504].includes(response.status)) throw new Unreachable(url);
  if (!response.ok) throw new Refused(response.status, await faultOf(response));
  return response;
}

async function faultOf(response: Response): Promise<Fault> {
  const { error, fields } = ((await response.json().catch(() => null)) ?? {}) as Fault;
  return { error: typeof error === "string" ? error : undefined, fields };
}

export async function getJson<T>(url: string, timeout = TIMEOUT_MS): Promise<T> {
  return jsonOf<T>(url, await ask(url, timeout));
}

export async function postForm<T>(url: string, fields: Record<string, string>): Promise<T> {
  const response = await ask(url, TIMEOUT_MS, {
    method: "POST",
    headers: { "X-CSRFToken": csrfToken() },
    body: new URLSearchParams(fields),
  });
  return jsonOf<T>(url, response);
}

/** A file may take long to go up, so a form with one has a longer `timeout`. */
export async function postFiles<T>(url: string, fields: FormData, timeout: number): Promise<T> {
  const headers = { "X-CSRFToken": csrfToken() };
  return jsonOf<T>(url, await ask(url, timeout, { method: "POST", headers, body: fields }));
}

export async function sendJson<T>(
  method: "POST" | "PUT" | "DELETE",
  url: string,
  body?: unknown,
): Promise<T> {
  const response = await ask(url, TIMEOUT_MS, {
    method,
    headers: { "X-CSRFToken": csrfToken(), "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return jsonOf<T>(url, response);
}

async function jsonOf<T>(url: string, response: Response): Promise<T> {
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
