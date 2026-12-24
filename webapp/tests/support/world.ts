import { IDBFactory } from "fake-indexeddb";
import type { PlaceEnv } from "../../src/places/env";
import { Places } from "../../src/places/place";
import { FakeServer, type Reply, type Request, type Row } from "./fakeServer";

export const BOOKS = ["alice", "genius"];

/** What becomes of one request; delays in ms. */
export interface Fate {
  kind:
    | "normal"
    | "lost" // never reaches the server
    | "unanswered" // the server commits, the connection breaks before the answer
    | "loginPage"
    | "portalJson" // a successful JSON answer that is not about this place
    | "error500";
  up: number;
  down: number;
  /** The network delivers the same request once more after this delay. */
  again?: number;
}

const PROMPT: Fate = { kind: "normal", up: 20, down: 20 };

type Schema = [name: string, options: IDBObjectStoreParameters | undefined][];

/** An IndexedDB with a copy of what is committed, so that a crash at any moment can be replayed. */
class DiskDb {
  schema: Schema = [];
  committed = new Map<string, { store: string; value: unknown; key?: IDBValidKey }>();
  factory: Promise<IDBFactory> = Promise.resolve(new IDBFactory());

  clone(): DiskDb {
    const copy = new DiskDb();
    copy.schema = this.schema;
    copy.committed = new Map(this.committed);
    if (copy.schema.length) copy.factory = seeded(copy);
    return copy;
  }

  note(store: string, value: unknown, key?: IDBValidKey): void {
    const { userId, bookCode } = value as Record<string, unknown>;
    this.committed.set(JSON.stringify([store, key ?? [userId, bookCode]]), { store, value, key });
  }
}

function seeded(disk: DiskDb): Promise<IDBFactory> {
  return new Promise((resolve, reject) => {
    const factory = new IDBFactory();
    const req = factory.open("lexiflux-places", 1);
    req.onerror = () => reject(req.error);
    req.onupgradeneeded = () => {
      for (const [name, options] of disk.schema) req.result.createObjectStore(name, options);
    };
    req.onsuccess = () => {
      const tx = req.result.transaction(
        disk.schema.map(([name]) => name),
        "readwrite",
      );
      for (const { store, value, key } of disk.committed.values())
        tx.objectStore(store).put(value, key);
      tx.oncomplete = () => {
        req.result.close();
        resolve(factory);
      };
    };
  });
}

/** One opening of the app in a browser tab. */
export class Tab {
  alive = true;
  places!: Places;
  wake = () => {};
  /** The browser once closed its database connection. */
  dropped = false;
  readonly transactions = new Set<IDBTransaction>();
  readonly connections = new Set<IDBDatabase>();

  constructor(
    readonly device: Device,
    readonly user: number,
  ) {}

  /** The process is gone: nothing it still planned happens, uncommitted transactions roll back. */
  die(): void {
    this.alive = false;
    for (const tx of this.transactions) {
      try {
        tx.abort();
      } catch {
        // Committing already.
      }
    }
    for (const db of this.connections) db.close();
    this.device.tabs = this.device.tabs.filter((tab) => tab !== this);
  }
}

export class Device {
  storage = new Map<string, string>();
  /** What localStorage held before each of its latest writes. */
  olderStorage: Map<string, string>[] = [];
  disk = new DiskDb();
  tabs: Tab[] = [];
  online = true;
  session: number | null = 1;
  clock = 0;
  clockChanges: number[] = [];
  /** What becomes of the next requests of each kind. */
  putFates: Fate[] = [];
  getFates: Fate[] = [];

  /** localStorage takes no new values. */
  full = false;
  /** Requests still on their way when the device loses power never arrive. */
  boot = 0;

  constructor(
    readonly world: World,
    readonly name: string,
  ) {}

  get id(): string | undefined {
    const stored = this.disk.committed.get('["device","id"]')?.value;
    return (stored as string | undefined) ?? this.storage.get("lexiflux-device");
  }

  openTab(user: number): Tab {
    const tab = new Tab(this, user);
    this.tabs.push(tab);
    tab.places = new Places({ userId: user, deviceName: this.name, env: this.world.env(tab) });
    tab.places.start();
    return tab;
  }
}

interface Timer {
  at: number;
  fire: () => void;
}

export class World {
  now = 1_800_000_000_000;
  readonly server = new FakeServer(BOOKS, () => this.now);
  readonly devices: Device[] = [];
  /** When the request that made a server's row was sent and when it arrived. */
  readonly arrivals = new WeakMap<Row, { sentAt: number; at: number }>();
  onStored = (_user: number, _book: string, _row: Row, _replaced?: Row) => {};
  requests = 0;
  readonly seen = new Map<string, number>();
  #timers = new Set<Timer>();
  #busy = 0;
  #ids = 0;

  addDevice(name: string): Device {
    const device = new Device(this, name);
    this.devices.push(device);
    return device;
  }

  see(what: string): void {
    this.seen.set(what, (this.seen.get(what) ?? 0) + 1);
  }

  at(delay: number, fire: () => void): Timer {
    const timer = { at: this.now + delay, fire };
    this.#timers.add(timer);
    return timer;
  }

  /** Lets everything that waits for no clock finish. */
  async settle(): Promise<void> {
    do await nextTask();
    while (this.#busy > 0);
  }

  async advance(ms: number): Promise<void> {
    const until = this.now + ms;
    await this.settle();
    while (await this.#fireNext(until));
    this.now = until;
  }

  async until<T>(promise: Promise<T>): Promise<T> {
    let done = false;
    void promise.finally(() => {
      done = true;
    });
    await this.settle();
    while (!done) {
      if (!(await this.#fireNext(Infinity))) throw new Error("nothing left to wait for");
    }
    return promise;
  }

  async #fireNext(until: number): Promise<boolean> {
    let next: Timer | null = null;
    for (const timer of this.#timers) if (!next || timer.at < next.at) next = timer;
    if (!next || next.at > until) return false;
    this.#timers.delete(next);
    this.now = Math.max(this.now, next.at);
    next.fire();
    await this.settle();
    return true;
  }

  env(tab: Tab): PlaceEnv {
    const { device } = tab;
    const { storage } = device;
    return {
      indexedDB: {
        open: (name: string, version: number) => this.#openDb(tab, name, version),
      } as IDBFactory,
      localStorage: {
        get length() {
          return storage.size;
        },
        key: (index) => [...storage.keys()][index] ?? null,
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => {
          if (!tab.alive) return;
          if (device.full) throw new DOMException("full", "QuotaExceededError");
          device.olderStorage = [...device.olderStorage.slice(-3), new Map(storage)];
          storage.set(key, value);
        },
      },
      fetch: (url, init) => this.#fetch(tab, url, init),
      now: () => this.now + device.clock,
      setTimeout: (callback, ms) => this.at(ms, () => tab.alive && callback()),
      clearTimeout: (timer) => this.#timers.delete(timer as Timer),
      newId: () => `00000000-0000-4000-8000-${String(++this.#ids).padStart(12, "0")}`,
      persist: () => {},
      onWake: (callback) => {
        tab.wake = () => tab.alive && callback();
      },
    };
  }

  // A stand-in request: place.ts sets only these handlers, and the disk of a clone opens late.
  #openDb(tab: Tab, name: string, version: number): IDBOpenDBRequest {
    const proxy = {} as Record<"onsuccess" | "onerror" | "onupgradeneeded", () => void> & {
      result: IDBDatabase;
      error: DOMException | null;
    };
    if (!tab.alive) return proxy as unknown as IDBOpenDBRequest;
    const { disk } = tab.device;
    this.#busy++;
    void disk.factory.then((factory) => {
      const req = factory.open(name, version);
      req.onupgradeneeded = () => {
        proxy.result = req.result;
        const create = req.result.createObjectStore.bind(req.result);
        req.result.createObjectStore = (store, options) => {
          disk.schema = [...disk.schema, [store, options]];
          return create(store, options);
        };
        proxy.onupgradeneeded();
      };
      req.onsuccess = () => {
        this.#busy--;
        proxy.result = req.result;
        this.#watch(tab, disk, req.result);
        if (tab.alive) proxy.onsuccess();
        else req.result.close();
      };
      req.onerror = () => {
        this.#busy--;
        proxy.error = req.error;
        proxy.onerror();
      };
    });
    return proxy as unknown as IDBOpenDBRequest;
  }

  #watch(tab: Tab, disk: DiskDb, db: IDBDatabase): void {
    tab.connections.add(db);
    const begin = db.transaction.bind(db);
    db.transaction = (names, mode, options) => {
      const tx = begin(names, mode, options);
      const writes: Parameters<DiskDb["note"]>[] = [];
      tab.transactions.add(tx);
      this.#busy++;
      const over = () => {
        this.#busy--;
        tab.transactions.delete(tx);
      };
      tx.addEventListener("complete", () => {
        for (const write of writes) disk.note(...write);
        over();
      });
      tx.addEventListener("abort", over);
      const objectStore = tx.objectStore.bind(tx);
      tx.objectStore = (storeName) => {
        const store = objectStore(storeName);
        const put = store.put.bind(store);
        store.put = (value, key) => {
          writes.push([storeName, value, key]);
          return key === undefined ? put(value) : put(value, key);
        };
        return store;
      };
      return tx;
    };
  }

  #fetch(tab: Tab, url: string, init: RequestInit): Promise<Pick<Response, "ok" | "json">> {
    const { device } = tab;
    return new Promise((resolve, reject) => {
      if (!tab.alive) return;
      const fail = () => reject(new TypeError("Failed to fetch"));
      if (!device.online) return fail();
      this.requests++;
      init.signal?.addEventListener("abort", () =>
        reject(new DOMException("aborted", "AbortError")),
      );
      const fates = init.method === "PUT" ? device.putFates : device.getFates;
      const fate = fates.shift() ?? PROMPT;
      const sentAt = this.now;
      const { boot } = device;
      const request = {
        method: init.method ?? "GET",
        url,
        headers: init.headers as Record<string, string>,
        body: init.body as string | undefined,
        session: device.session,
      };
      const answer = (status: number, json: () => unknown) =>
        this.at(fate.down, () => {
          if (!device.online) fail();
          else resolve({ ok: status === 200, json: async () => json() });
        });
      this.see(`${init.method} ${fate.kind}`);
      this.at(fate.up, () => {
        if (device.boot !== boot) return;
        switch (fate.kind) {
          case "lost":
            return this.at(fate.down, fail);
          case "loginPage":
            return answer(200, () => JSON.parse("<!DOCTYPE html>"));
          case "portalJson":
            return answer(200, () => foreignAnswer(request, this.requests));
          case "error500":
            return answer(500, () => ({ error: "500" }));
        }
        const reply = this.#deliver(request, sentAt);
        if (fate.again !== undefined) {
          this.at(fate.again, () => {
            if (device.boot !== boot) return;
            this.see("request delivered twice");
            this.#deliver(request, sentAt);
          });
        }
        if (fate.kind === "unanswered") return this.at(fate.down, fail);
        // As text over the wire: an answer shares no objects with the server.
        const body = JSON.stringify(reply.body);
        return answer(reply.status, () => JSON.parse(body));
      });
    });
  }

  #deliver(request: Request, sentAt: number): Reply {
    const before = new Map(this.server.rows);
    const reply = this.server.handle(request);
    if (reply.status !== 200) this.see(`answer ${reply.status}`);
    for (const [key, rows] of this.server.rows) {
      for (const row of rows) {
        const old = before.get(key) ?? [];
        if (old.includes(row)) continue;
        this.arrivals.set(row, { sentAt, at: this.now });
        const [, user, book] = /^(\d+):(.*)$/.exec(key) as RegExpExecArray;
        const replaced = old.find(({ device }) => device === row.device);
        this.onStored(Number(user), book, row, replaced);
      }
    }
    if (request.method === "PUT" && reply.status === 200) {
      const { seq, move } = JSON.parse(request.body as string);
      if (move !== reply.body.move && seq > (reply.body.seq as number)) {
        this.see("unknown move at the server");
      }
      if (seq < (reply.body.seq as number)) this.see("lower seq at the server");
      if (seq === reply.body.seq && this.requestedBefore(reply)) this.see("same seq at the server");
    }
    return reply;
  }

  requestedBefore(reply: Reply): boolean {
    const row = this.server
      .rowsOf(reply.body.user as number, reply.body.book as string)
      .find(({ device }) => device === reply.body.device);
    return row !== undefined && this.arrivals.get(row)?.at !== this.now;
  }
}

/** Successful JSON that says nothing about the asked place, however much it looks like it. */
function foreignAnswer({ url, body, session: user }: Request, variant: number): unknown {
  const [, , , book, device] = url.split("/");
  const { seq, page, word, scroll, history, current } = JSON.parse(body ?? "{}");
  const own = { device, device_name: "", seq, page, word, scroll, history, current, age_ms: 0 };
  const places = body ? [own] : [];
  return [
    { ok: true },
    { ...own, user, book: `${book}-other`, places },
    { ...own, user: -1, book, places },
    { ...own, user: body ? user : -1, book, device: "other", places },
  ][variant % 4];
}

export function nextTask(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}
