const DB_NAME = "lexiflux-places";
const DB_VERSION = 1;

export type StoreName = "places" | "device";

// Raised when the browser has closed the cached connection (low memory, a phone waking up).
const DISCONNECT_ERRORS = new Set([
  "InvalidStateError",
  "TransactionInactiveError",
  "AbortError",
  "UnknownError",
]);

const DISCONNECT_MESSAGES = [
  /database is disconnecting/i,
  /the database connection is closing/i,
  /connection.*closed/i,
];

export function isDisconnectError(err: unknown): boolean {
  const { name, message } = (err ?? {}) as { name?: string; message?: string };
  if (name && DISCONNECT_ERRORS.has(name)) return true;
  return DISCONNECT_MESSAGES.some((re) => re.test(message ?? ""));
}

export function isNoSpaceError(err: unknown): boolean {
  return (err as { name?: string } | null)?.name === "QuotaExceededError";
}

export class PlacesDb {
  #factory: IDBFactory | null;
  #opening: Promise<IDBDatabase> | null = null;

  constructor(factory: IDBFactory | null) {
    this.#factory = factory;
  }

  /** The value given to `done` once the transaction is committed. `work` may run twice. */
  async run<T>(
    storeName: StoreName,
    mode: IDBTransactionMode,
    work: (store: IDBObjectStore, done: (value: T) => void) => void,
  ): Promise<T> {
    try {
      return await runTx(await this.#open(), storeName, mode, work);
    } catch (err) {
      if (!isDisconnectError(err)) throw err;
      this.reset();
      return runTx(await this.#open(), storeName, mode, work);
    }
  }

  reset(): void {
    this.#opening = null;
  }

  #open(): Promise<IDBDatabase> {
    if (this.#opening) return this.#opening;
    const factory = this.#factory;
    if (!factory) return Promise.reject(new Error("no indexedDB"));
    const forget = () => {
      if (this.#opening === opening) this.#opening = null;
    };
    const opening = new Promise<IDBDatabase>((resolve, reject) => {
      const req = factory.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        req.result.createObjectStore("places", { keyPath: ["userId", "bookCode"] });
        req.result.createObjectStore("device");
      };
      req.onsuccess = () => {
        const db = req.result;
        db.onclose = forget;
        db.onversionchange = () => {
          db.close();
          forget();
        };
        resolve(db);
      };
      req.onerror = () => reject(req.error);
      req.onblocked = () => reject(new Error("indexedDB open blocked"));
    });
    this.#opening = opening;
    opening.catch(forget);
    return opening;
  }
}

function runTx<T>(
  db: IDBDatabase,
  storeName: StoreName,
  mode: IDBTransactionMode,
  work: (store: IDBObjectStore, done: (value: T) => void) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, mode, { durability: "strict" });
    let result: T;
    tx.oncomplete = () => resolve(result);
    // Also after a failed request; the reason is not known earlier.
    tx.onabort = () => reject(tx.error ?? new Error("transaction aborted"));
    work(tx.objectStore(storeName), (value) => {
      result = value;
    });
  });
}
