import { IDBFactory, IDBKeyRange, IDBObjectStore } from "fake-indexeddb";
import { vi } from "vitest";

interface Row {
  html?: string;
  data?: ArrayBuffer;
}

interface Internals {
  _rawObjectStore: { records: { values(): Iterable<{ value: Row }> } };
  transaction: IDBTransaction & { _abort(name: string): void };
}

export interface Disk {
  limit: number;
  /** Of the pages and pictures committed so far. */
  used: number;
}

const sizeOf = ({ html, data }: Row) => (html?.length ?? 0) + (data?.byteLength ?? 0);

/**
 * A new empty browser storage; `limit` is how many characters and bytes of pages and pictures fit.
 * As in Chromium, a used up storage refuses every transaction that writes in any database, also
 * one that frees more than it writes; one that only deletes succeeds.
 */
export function newDisk(limit = Infinity): Disk {
  const disk: Disk = { limit, used: 0 };
  vi.stubGlobal("indexedDB", new IDBFactory());
  vi.stubGlobal("IDBKeyRange", IDBKeyRange);
  const added = new WeakMap<IDBTransaction, number>();

  function measureAtCommit(tx: Internals["transaction"]): void {
    if (added.has(tx)) return;
    added.set(tx, 0);
    if (!tx.objectStoreNames.contains("pages")) return;
    const stores = ["pages", "pictures"].map((name) => tx.objectStore(name));
    tx.addEventListener("complete", () => {
      disk.used = 0;
      for (const store of stores)
        for (const { value } of (store as unknown as Internals)._rawObjectStore.records.values())
          disk.used += sizeOf(value);
    });
  }

  const { put, delete: remove } = IDBObjectStore.prototype;
  vi.spyOn(IDBObjectStore.prototype, "put").mockImplementation(function (
    this: IDBObjectStore,
    value,
    key,
  ) {
    const { transaction } = this as unknown as Internals;
    measureAtCommit(transaction);
    const size = (added.get(transaction) ?? 0) + sizeOf(value as Row);
    added.set(transaction, size);
    const request = put.call(this, value, key);
    if (disk.used >= disk.limit || disk.used + size > disk.limit)
      transaction._abort("QuotaExceededError");
    return request;
  });
  vi.spyOn(IDBObjectStore.prototype, "delete").mockImplementation(function (
    this: IDBObjectStore,
    key,
  ) {
    measureAtCommit((this as unknown as Internals).transaction);
    return remove.call(this, key);
  });
  return disk;
}
