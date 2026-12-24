import { isDisconnectError } from "../places/db";

export { isNoSpaceError } from "../places/db";

const DB_NAME = "lexiflux-books";
const DB_VERSION = 1;

/** `reader`: who used this device last, with what the server said about them. */
const STORES = {
  books: ["userId", "code"],
  pages: ["userId", "code", "version", "number"],
  pictures: ["userId", "code", "src"],
  lookups: ["userId", "code", "version", "page", "words", "article", "settings"],
  reader: "key",
};

export type StoreName = keyof typeof STORES;
export type Stores = Record<StoreName, IDBObjectStore>;

/** Every record under this beginning of the key. */
export function under(...prefix: IDBValidKey[]): IDBKeyRange {
  // An array sorts after every number and string.
  return IDBKeyRange.bound(prefix, [...prefix, []]);
}

export class BooksDb {
  #opening: Promise<IDBDatabase> | null = null;

  /** The value given to `done` once the transaction is committed. `work` may run twice. */
  async run<T = void>(
    mode: IDBTransactionMode,
    work: (stores: Stores, done: (value: T) => void) => void,
  ): Promise<T> {
    try {
      return await runTx(await this.#open(), mode, work);
    } catch (err) {
      if (!isDisconnectError(err)) throw err;
      this.#opening = null;
      return runTx(await this.#open(), mode, work);
    }
  }

  #open(): Promise<IDBDatabase> {
    if (this.#opening) return this.#opening;
    const forget = () => {
      if (this.#opening === opening) this.#opening = null;
    };
    const opening = new Promise<IDBDatabase>((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        for (const [name, keyPath] of Object.entries(STORES))
          req.result.createObjectStore(name, { keyPath });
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
  mode: IDBTransactionMode,
  work: (stores: Stores, done: (value: T) => void) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const names = Object.keys(STORES) as StoreName[];
    const tx = db.transaction(names, mode);
    let result: T;
    tx.oncomplete = () => resolve(result);
    // Only here is the reason known when the space runs out at the commit.
    tx.onabort = () => reject(tx.error ?? new DOMException("transaction aborted", "AbortError"));
    const stores = Object.fromEntries(names.map((name) => [name, tx.objectStore(name)])) as Stores;
    work(stores, (value) => {
      result = value;
    });
  });
}
