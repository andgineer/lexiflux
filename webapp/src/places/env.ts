export interface PlaceEnv {
  /** Null where the browser refuses it. */
  indexedDB: IDBFactory | null;
  /** Null where the browser refuses it, and in a service worker. */
  localStorage: Pick<Storage, "getItem" | "setItem" | "key" | "length"> | null;
  fetch(url: string, init: RequestInit): Promise<Pick<Response, "ok" | "json">>;
  now(): number;
  setTimeout(callback: () => void, ms: number): unknown;
  clearTimeout(timer: unknown): void;
  newId(): string;
  /** Asks the browser not to evict the site's data. */
  persist(): void;
  /** Calls back when the connection returns or the page becomes visible. */
  onWake(callback: () => void): void;
}

function refusedAsNull<T>(get: () => T): T | null {
  try {
    return get() ?? null;
  } catch {
    return null;
  }
}

function newId(): string {
  // randomUUID exists only on https and localhost.
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");
}

function onWake(callback: () => void): void {
  if (typeof document === "undefined") return;
  addEventListener("online", callback);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") callback();
  });
}

export function browserEnv(): PlaceEnv {
  return {
    indexedDB: refusedAsNull(() => globalThis.indexedDB),
    localStorage: refusedAsNull(() => globalThis.localStorage),
    fetch: (url, init) => fetch(url, init),
    now: () => Date.now(),
    setTimeout: (callback, ms) => setTimeout(callback, ms),
    clearTimeout: (timer) => clearTimeout(timer as ReturnType<typeof setTimeout>),
    newId,
    persist: () => void navigator.storage?.persist?.().catch(() => {}),
    onWake,
  };
}
