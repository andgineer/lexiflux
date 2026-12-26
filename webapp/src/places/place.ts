import { isNoSpaceError, PlacesDb, type StoreName } from "./db";
import { browserEnv, type PlaceEnv } from "./env";
import {
  append,
  type DevicePlace,
  type History,
  isId,
  isUnsent,
  NO_HISTORY,
  parseDevicePlace,
  parsePlace,
  parseRecord,
  type Place,
  placeOf,
  type PlaceRecord,
  remember,
  stay,
} from "./record";

export type { DevicePlace, Place } from "./record";

const DEVICE_KEY = "lexiflux-device";
const PLACE_PREFIX = "lexiflux-place:";
export const RETRY_MS = [2_000, 4_000, 8_000, 16_000, 30_000];
const REQUEST_TIMEOUT_MS = 10_000;
const OPEN_WAIT_MS = 1_000;
const STORAGE_TIMEOUT_MS = 3_000;

export interface PlacesOptions {
  userId: number;
  deviceName: string;
  env?: PlaceEnv;
  /** The book's place was stored, sent or found unsent. */
  onChange?: (bookCode: string) => void;
  /** Neither storage took the place. */
  onCannotSave?: () => void;
  /** Repeats a write that found no room in IndexedDB, after making some. */
  makingRoom?: (write: () => Promise<unknown>) => Promise<unknown>;
}

export interface Opening {
  /** Where to open the book; null when it was never read. */
  place: Place | null;
  /** The other device whose place it is; null when it is this device's. */
  from: DevicePlace | null;
  /** This device's place. */
  own: Place | null;
  /**
   * A place newer than the opened one, from a server that answered later: only to be offered.
   * Settles with the first answer after the opening, so not while there is no connection.
   */
  offer: Promise<DevicePlace | null>;
}

export interface OwnPlace extends Place {
  movedAt: number;
  seq: number;
  ackedSeq: number;
}

interface Waiting {
  opened: PlaceRecord | null;
  settle(offer: DevicePlace | null): void;
}

/** The reading places of one user on this device. */
export class Places {
  readonly #options: PlacesOptions;
  readonly #env: PlaceEnv;
  readonly #db: PlacesDb;
  readonly #device: Promise<void>;
  #deviceId: string;
  #persistAsked = false;

  /** The highest numbered record this tab knows, by book. */
  readonly #newest = new Map<string, PlaceRecord>();
  /** Books whose newest record is this tab's move, not committed to IndexedDB yet. */
  readonly #uncommitted = new Set<string>();
  /** Books whose copy in localStorage is behind: it refused the last write. */
  readonly #copyBehind = new Set<string>();
  /** Back/Forward as this tab shows it. */
  readonly #views = new Map<string, History>();
  readonly #openedAt = new Map<string, number>();
  readonly #known = new Map<string, DevicePlace[]>();
  /** Books opened without an answer from the server yet. */
  readonly #waiting = new Map<string, Waiting>();

  readonly #sending = new Set<string>();
  readonly #sendAgain = new Set<string>();
  readonly #failures = new Map<string, number>();
  readonly #retries = new Map<string, unknown>();

  constructor(options: PlacesOptions) {
    this.#options = options;
    this.#env = options.env ?? browserEnv();
    this.#db = new PlacesDb(this.#env.indexedDB);
    const id = this.#readLocal(DEVICE_KEY);
    this.#deviceId = isId(id) ? id : this.#env.newId();
    this.#device = this.#restoreDevice();
  }

  /**
   * Sends every unsent place, now and whenever the connection or the page comes back.
   * An opening that is still not answered is then asked again.
   */
  start(): void {
    this.#env.onWake(() => {
      void this.sendAll();
      for (const bookCode of this.#waiting.keys())
        this.#offerFrom(bookCode, this.#askPlaces(bookCode));
    });
    void this.sendAll();
  }

  async open(bookCode: string): Promise<Opening> {
    const openedAt = this.#env.now();
    this.#openedAt.set(bookCode, openedAt);
    const asked = this.#askPlaces(bookCode);
    const wait = this.#within(OPEN_WAIT_MS, asked);

    let own = await this.#update(bookCode, (record) => record && { ...record, openedAt });
    const offer = new Promise<DevicePlace | null>((settle) => {
      this.#waiting.get(bookCode)?.settle(null);
      this.#waiting.set(bookCode, { opened: own, settle });
    });
    this.#offerFrom(bookCode, asked);
    const early = await wait;
    if (early) own = this.#newestAtHand(bookCode);
    const from = early && this.#newerElsewhere(early, own, own);

    const history = own ?? NO_HISTORY;
    this.#views.set(bookCode, from ? append(history, placeOf(from)) : history);
    const opened = from ?? own;
    return {
      place: opened && placeOf(opened),
      from,
      own: own && placeOf(own),
      offer: early ? Promise.resolve(null) : offer,
    };
  }

  /** The reader turned the page or scrolled. True once the place survives a killed browser. */
  move(bookCode: string, place: Place): Promise<boolean> {
    return this.#record(bookCode, stay(this.#view(bookCode), exact(place)));
  }

  jump(bookCode: string, leaving: Place, target: Place): Promise<boolean> {
    const left = stay(this.#view(bookCode), exact(leaving));
    return this.#record(bookCode, append(left, exact(target)));
  }

  backTarget(bookCode: string): Place | null {
    return this.#neighbour(bookCode, -1);
  }

  forwardTarget(bookCode: string): Place | null {
    return this.#neighbour(bookCode, 1);
  }

  back(bookCode: string, leaving: Place): Promise<boolean> {
    return this.#step(bookCode, leaving, -1);
  }

  forward(bookCode: string, leaving: Place): Promise<boolean> {
    return this.#step(bookCode, leaving, 1);
  }

  /** The page is closing: sends what is unsent without waiting for the storage. */
  leave(): void {
    for (const bookCode of this.#newest.keys()) {
      const record = this.#newestAtHand(bookCode);
      if (record && isUnsent(record)) void this.#exchange(record, true);
    }
  }

  /** True when nothing is left to send. */
  async sendAll(): Promise<boolean> {
    const books = await this.#storedBooks();
    const sent = await Promise.all([...books].map((bookCode) => this.#send(bookCode)));
    return sent.every(Boolean);
  }

  /** This device's places, without asking the server. */
  async ownPlaces(): Promise<Map<string, OwnPlace>> {
    const own = new Map<string, OwnPlace>();
    for (const bookCode of await this.#storedBooks()) {
      const record = await this.#update(bookCode);
      if (!record) continue;
      const { movedAt, seq, ackedSeq } = record;
      own.set(bookCode, { ...placeOf(record), movedAt, seq, ackedSeq });
    }
    return own;
  }

  isUnsent(bookCode: string): boolean {
    const record = this.#newestAtHand(bookCode);
    return record !== null && isUnsent(record);
  }

  /** Whether it is this device's own place, not one of another device. */
  isOwn(bookCode: string, { device }: DevicePlace): boolean {
    return device === this.#newestAtHand(bookCode)?.deviceId;
  }

  /** Every device's place, newest first: from the server, else as last heard from it. */
  async devices(bookCode: string): Promise<DevicePlace[]> {
    await this.#askPlaces(bookCode);
    const own = this.#newestAtHand(bookCode);
    const all = this.#known.get(bookCode) ?? [];
    const others = all.filter((place) => place.device !== own?.deviceId);
    if (own) others.push(this.#ownPlace(own, all));
    return others.sort((a, b) => b.readAt - a.readAt);
  }

  #view(bookCode: string): History {
    return this.#views.get(bookCode) ?? this.#newestAtHand(bookCode) ?? NO_HISTORY;
  }

  #neighbour(bookCode: string, step: 1 | -1): Place | null {
    const { history, current } = this.#view(bookCode);
    return history[current + step] ?? null;
  }

  #step(bookCode: string, leaving: Place, step: 1 | -1): Promise<boolean> {
    if (!this.#neighbour(bookCode, step)) return Promise.resolve(false);
    const { history, current } = stay(this.#view(bookCode), exact(leaving));
    return this.#record(bookCode, { history, current: current + step });
  }

  async #record(bookCode: string, { history, current }: History): Promise<boolean> {
    const now = this.#env.now();
    const known = this.#newestAtHand(bookCode);
    const moveId = this.#env.newId();
    const record: PlaceRecord = {
      v: 1,
      userId: this.#options.userId,
      bookCode,
      deviceId: known?.deviceId ?? this.#deviceId,
      knownMoves: remember(known?.knownMoves ?? [], moveId),
      moveId,
      seq: (known?.seq ?? 0) + 1,
      ...history[current],
      history,
      current,
      movedAt: now,
      openedAt: this.#openedAt.get(bookCode) ?? known?.openedAt ?? now,
      ackedSeq: known?.ackedSeq ?? 0,
    };
    this.#views.set(bookCode, { history, current });
    this.#newest.set(bookCode, record);
    this.#uncommitted.add(bookCode);
    const copied = this.#writeCopy(record);
    if (!this.#persistAsked) {
      this.#persistAsked = true;
      this.#env.persist();
    }
    const { makingRoom } = this.#options;
    const commit = () => this.#commit(bookCode, unchanged);
    let refused = false;
    let stored = await commit().then(
      () => true,
      (err: unknown) => {
        refused = isNoSpaceError(err);
        return false;
      },
    );
    void this.#send(bookCode);
    if (refused && makingRoom)
      stored = await makingRoom(commit).then(
        () => true,
        () => false,
      );
    if (!stored && !copied) this.#options.onCannotSave?.();
    this.#options.onChange?.(bookCode);
    return stored;
  }

  #readLocal(key: string): string | null {
    try {
      return this.#env.localStorage?.getItem(key) ?? null;
    } catch {
      return null;
    }
  }

  #writeLocal(key: string, value: string): boolean {
    try {
      this.#env.localStorage?.setItem(key, value);
      return this.#env.localStorage !== null;
    } catch {
      return false;
    }
  }

  #copyKey(bookCode: string): string {
    return `${PLACE_PREFIX}${this.#options.userId}:${bookCode}`;
  }

  #readCopy(bookCode: string): PlaceRecord | null {
    try {
      const raw = JSON.parse(this.#readLocal(this.#copyKey(bookCode)) ?? "null");
      return parseRecord(raw, this.#options.userId, bookCode);
    } catch {
      return null;
    }
  }

  #writeCopy(record: PlaceRecord): boolean {
    const written = this.#writeLocal(this.#copyKey(record.bookCode), JSON.stringify(record));
    if (written) this.#copyBehind.delete(record.bookCode);
    else this.#copyBehind.add(record.bookCode);
    return written;
  }

  #newestAtHand(bookCode: string): PlaceRecord | null {
    const copy = this.#readCopy(bookCode);
    const mine = this.#newest.get(bookCode) ?? null;
    return this.#copyBehind.has(bookCode) ? newest(mine, copy) : newest(copy, mine);
  }

  #transact<T>(
    storeName: StoreName,
    mode: IDBTransactionMode,
    work: (store: IDBObjectStore, done: (value: T) => void) => void,
  ): Promise<T> {
    return new Promise((resolve, reject) => {
      const timer = this.#env.setTimeout(() => {
        this.#db.reset();
        reject(new Error("indexedDB does not answer"));
      }, STORAGE_TIMEOUT_MS);
      this.#db
        .run(storeName, mode, work)
        .then(resolve, reject)
        .finally(() => this.#env.clearTimeout(timer));
    });
  }

  async #restoreDevice(): Promise<void> {
    try {
      this.#deviceId = await this.#transact<string>("device", "readwrite", (store, done) => {
        const req = store.get("id");
        req.onsuccess = () => {
          if (isId(req.result)) return done(req.result);
          store.put(this.#deviceId, "id");
          done(this.#deviceId);
        };
      });
    } catch {
      // The one in localStorage, or a new one.
    }
    this.#writeLocal(DEVICE_KEY, this.#deviceId);
  }

  async #storedBooks(): Promise<Set<string>> {
    const { userId } = this.#options;
    const books = new Set(this.#newest.keys());
    const prefix = this.#copyKey("");
    try {
      const storage = this.#env.localStorage;
      for (let i = 0; i < (storage?.length ?? 0); i++) {
        const key = storage?.key(i);
        if (key?.startsWith(prefix)) books.add(key.slice(prefix.length));
      }
    } catch {
      // Refused storage: the other copy names the books.
    }
    try {
      const keys = await this.#transact<IDBValidKey[]>("places", "readonly", (store, done) => {
        const req = store.getAllKeys();
        req.onsuccess = () => done(req.result);
      });
      for (const [user, bookCode] of keys as [number, string][]) {
        if (user === userId) books.add(bookCode);
      }
    } catch {
      // The same.
    }
    return books;
  }

  /** Applies the change to the newest record in every copy; it may be applied twice. */
  async #update(
    bookCode: string,
    change: (record: PlaceRecord | null) => PlaceRecord | null = unchanged,
  ): Promise<PlaceRecord | null> {
    await this.#device;
    const unsentBefore = this.isUnsent(bookCode);
    const record = await this.#commit(bookCode, change).catch(() =>
      this.#merge(bookCode, null, change),
    );
    if (this.isUnsent(bookCode) !== unsentBefore) this.#options.onChange?.(bookCode);
    return record;
  }

  async #commit(
    bookCode: string,
    change: (record: PlaceRecord | null) => PlaceRecord | null,
  ): Promise<PlaceRecord | null> {
    const { userId } = this.#options;
    const record = await this.#transact<PlaceRecord | null>(
      "places",
      "readwrite",
      (store, done) => {
        const req = store.get([userId, bookCode]);
        req.onsuccess = () => {
          const stored = parseRecord(req.result, userId, bookCode);
          const merged = this.#merge(bookCode, stored, change);
          if (merged && JSON.stringify(merged) !== JSON.stringify(stored)) store.put(merged);
          done(merged);
        };
      },
    );
    if (this.#newest.get(bookCode) === record) this.#uncommitted.delete(bookCode);
    return record;
  }

  // Runs inside the transaction and without waiting, so memory and localStorage never lag behind it.
  #merge(
    bookCode: string,
    stored: PlaceRecord | null,
    change: (record: PlaceRecord | null) => PlaceRecord | null,
  ): PlaceRecord | null {
    const copy = this.#readCopy(bookCode);
    const mine = this.#newest.get(bookCode) ?? null;
    let record = newest(stored, this.#newestAtHand(bookCode));
    if (mine && this.#uncommitted.has(bookCode)) {
      // Another tab that numbered its move above this one in localStorage moved later.
      const movedLater = copy !== null && copy.seq > mine.seq;
      if (movedLater) this.#uncommitted.delete(bookCode);
      else if (stored && stored.seq >= mine.seq && stored.moveId !== mine.moveId) {
        const moveId = this.#env.newId();
        // In turn, so that the limit drops the oldest of both tabs.
        const both = mine.knownMoves.flatMap((id, i) => [id, stored.knownMoves[i] ?? id]);
        const knownMoves = remember(stored.knownMoves, moveId, ...both);
        const { deviceId, ackedSeq, seq } = stored;
        record = { ...mine, deviceId, moveId, knownMoves, ackedSeq, seq: seq + 1 };
      }
    }
    // Tabs may have moved before they saw each other's moves: it is one device all the same.
    for (const other of [stored, copy, mine]) {
      if (!record || !other || record.knownMoves.includes(other.moveId)) continue;
      const acked = other.ackedSeq > record.ackedSeq ? other : record;
      const moves = [record.moveId, other.moveId, ...record.knownMoves, ...other.knownMoves];
      record = { ...record, knownMoves: remember(acked.knownMoves, ...moves) };
    }
    record = change(record);
    if (record) {
      this.#newest.set(bookCode, record);
      if (JSON.stringify(record) !== JSON.stringify(copy)) this.#writeCopy(record);
    }
    return record;
  }

  /** False while something is unsent, also when an earlier call is still sending it. */
  async #send(bookCode: string): Promise<boolean> {
    if (this.#sending.has(bookCode)) {
      this.#sendAgain.add(bookCode);
      return false;
    }
    this.#sending.add(bookCode);
    this.#env.clearTimeout(this.#retries.get(bookCode));
    this.#retries.delete(bookCode);
    let sent: boolean;
    do {
      this.#sendAgain.delete(bookCode);
      sent = await this.#sendNewest(bookCode).catch(() => false);
    } while (this.#sendAgain.has(bookCode));
    this.#sending.delete(bookCode);
    if (sent) this.#failures.delete(bookCode);
    else this.#retryLater(bookCode);
    return sent;
  }

  #retryLater(bookCode: string): void {
    const failures = this.#failures.get(bookCode) ?? 0;
    this.#failures.set(bookCode, failures + 1);
    const delay = RETRY_MS[Math.min(failures, RETRY_MS.length - 1)];
    this.#retries.set(
      bookCode,
      this.#env.setTimeout(() => void this.#send(bookCode), delay),
    );
  }

  /** True when nothing is left to send. */
  async #sendNewest(bookCode: string): Promise<boolean> {
    let record = await this.#update(bookCode);
    while (record && isUnsent(record)) {
      const { seq, deviceId }: PlaceRecord = record;
      record = await this.#exchange(record, false);
      if (record && record.deviceId !== deviceId) continue;
      if (!record || (isUnsent(record) && record.seq === seq)) return false;
    }
    return true;
  }

  /** The record as the server's answer leaves it; null without a valid answer. */
  async #exchange(record: PlaceRecord, keepalive: boolean): Promise<PlaceRecord | null> {
    const { bookCode, deviceId, userId } = record;
    const askedAt = this.#env.now();
    const raw = await this.#request(`${placesUrl(bookCode)}/${deviceId}`, {
      method: "PUT",
      keepalive,
      headers: { "Content-Type": "application/json", "X-Lexiflux": "1" },
      body: JSON.stringify({
        user: userId,
        move: record.moveId,
        known_moves: record.knownMoves,
        seq: record.seq,
        age_ms: Math.max(askedAt - record.movedAt, 0),
        opened_age_ms: Math.max(askedAt - record.openedAt, 0),
        ...placeOf(record),
        history: record.history,
        current: record.current,
        device_name: this.#options.deviceName,
      }),
    });
    const places = this.#parseAnswer(raw, askedAt, bookCode, deviceId);
    if (!places) return null;
    const own = await this.#learn(bookCode, places);
    this.#offer(bookCode, places);
    return own;
  }

  /** What the server has, already compared with this device's record. */
  async #askPlaces(bookCode: string): Promise<DevicePlace[] | null> {
    const askedAt = this.#env.now();
    const raw = await this.#request(placesUrl(bookCode), { method: "GET" });
    const places = this.#parseAnswer(raw, askedAt, bookCode);
    if (!places) return null;
    const own = await this.#learn(bookCode, places);
    if (own && isUnsent(own)) void this.#send(bookCode);
    return places;
  }

  /** Null unless a successful JSON answer arrives in time. */
  #request(url: string, init: RequestInit): Promise<unknown> {
    const abort = new AbortController();
    const ask = async () => {
      const response = await this.#env.fetch(url, {
        cache: "no-store",
        ...init,
        signal: abort.signal,
      });
      return response.ok ? await response.json() : null;
    };
    const answer = ask().catch(() => null);
    return this.#within(REQUEST_TIMEOUT_MS, answer, () => abort.abort());
  }

  #within<T>(ms: number, promise: Promise<T>, onTimeout = () => {}): Promise<T | null> {
    return new Promise((resolve) => {
      const timer = this.#env.setTimeout(() => {
        onTimeout();
        resolve(null);
      }, ms);
      void promise.then((value) => {
        this.#env.clearTimeout(timer);
        resolve(value);
      });
    });
  }

  /** Null unless it names this user, book and device: a login page or a captive portal does not. */
  #parseAnswer(
    raw: unknown,
    askedAt: number,
    bookCode: string,
    deviceId?: string,
  ): DevicePlace[] | null {
    const { user, book, device, places } = (raw ?? {}) as Record<string, unknown>;
    if (user !== this.#options.userId || book !== bookCode || !Array.isArray(places)) return null;
    const parsed = places.map((place) => parseDevicePlace(place, askedAt));
    if (parsed.includes(null)) return null;
    const all = parsed as DevicePlace[];
    if (deviceId === undefined) return all;
    return device === deviceId && all.some((place) => place.device === deviceId) ? all : null;
  }

  /** Compares this device's record with what the server has for it. */
  #learn(bookCode: string, places: DevicePlace[]): Promise<PlaceRecord | null> {
    this.#known.set(bookCode, places);
    return this.#update(bookCode, (record) => {
      if (!record) return null;
      const stored = places.find((place) => place.device === record.deviceId);
      if (!stored) return { ...record, ackedSeq: 0 };
      if (!record.knownMoves.includes(stored.moveId)) {
        // This copy is an old one: a restored phone backup, or a kill that lost the newest record.
        return { ...record, deviceId: this.#env.newId(), ackedSeq: 0 };
      }
      const ackedSeq = stored.seq;
      const knownMoves = remember([stored.moveId, ...record.knownMoves]);
      if (stored.moveId === record.moveId || stored.seq < record.seq)
        return { ...record, knownMoves, ackedSeq };
      // Another tab's move got to the server under this number: the later one is still to be sent.
      const moveId = this.#env.newId();
      const seq = stored.seq + 1;
      return { ...record, moveId, seq, knownMoves: remember(knownMoves, moveId), ackedSeq };
    });
  }

  #offerFrom(bookCode: string, asked: Promise<DevicePlace[] | null>): void {
    void asked.then((places) => places && this.#offer(bookCode, places));
  }

  #offer(bookCode: string, places: DevicePlace[]): void {
    const waiting = this.#waiting.get(bookCode);
    if (!waiting) return;
    this.#waiting.delete(bookCode);
    const now = this.#newestAtHand(bookCode);
    waiting.settle(this.#newerElsewhere(places, waiting.opened, now));
  }

  #ownPlace(own: PlaceRecord, places: DevicePlace[]): DevicePlace {
    const sent = places.find(
      (place) => place.device === own.deviceId && place.moveId === own.moveId,
    );
    if (sent) return sent;
    return {
      device: own.deviceId,
      deviceName: this.#options.deviceName,
      moveId: own.moveId,
      seq: own.seq,
      ...placeOf(own),
      history: own.history,
      current: own.current,
      readAt: Math.min(own.movedAt, this.#env.now()),
    };
  }

  /** The newest place later than the opened one that did not come from this record's own moves. */
  #newerElsewhere(
    places: DevicePlace[],
    opened: PlaceRecord | null,
    now: PlaceRecord | null,
  ): DevicePlace | null {
    const others = places.filter((place) => !now?.knownMoves.includes(place.moveId));
    if (!others.length) return null;
    const latest = others.reduce((a, b) => (b.readAt > a.readAt ? b : a));
    return !opened || latest.readAt > this.#ownPlace(opened, places).readAt ? latest : null;
  }
}

function unchanged(record: PlaceRecord | null): PlaceRecord | null {
  return record;
}

function exact({ page, word, scroll }: Place): Place {
  // Overscroll goes beyond both ends.
  const place = parsePlace({ page, word, scroll: Math.min(Math.max(scroll, 0), 1) || 0 });
  if (!place) throw new RangeError(`no such place: page ${page}, word ${word}`);
  return place;
}

function placesUrl(bookCode: string): string {
  return `/api/places/${encodeURIComponent(bookCode)}`;
}

/** The highest number, and the first of equal ones. */
function newest(...records: (PlaceRecord | null)[]): PlaceRecord | null {
  return records.reduce(
    (best, record) => (!best || (record && record.seq > best.seq) ? record : best),
    null,
  );
}
