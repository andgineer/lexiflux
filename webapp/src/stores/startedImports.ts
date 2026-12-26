export interface Running {
  id: string;
  /** What the reader gave: a file name, an address. */
  name: string;
}

/** The imports whose end is not known yet: of this tab, and those that the server has, of every tab. */
export class StartedImports {
  readonly #prefix: string;

  constructor(user: number | undefined) {
    this.#prefix = `lexiflux-import-${user}-`;
  }

  /** For this tab alone: another one cannot know whether it is still on its way. */
  start(it: Running): void {
    this.#in(() => sessionStorage, (storage) => this.#put(storage, it));
  }

  /** The server has it: the app opened anew, or in another tab, may wait for its end. */
  share(it: Running): void {
    this.#in(() => localStorage, (storage) => this.#put(storage, it));
  }

  own(): Running | null {
    return this.#in(() => sessionStorage, (storage) => this.#first(storage));
  }

  shared(): Running | null {
    return this.#in(() => localStorage, (storage) => this.#first(storage));
  }

  end({ id }: Running): void {
    for (const get of [() => sessionStorage, () => localStorage])
      this.#in(get, (storage) => storage.removeItem(this.#prefix + id));
  }

  #put(storage: Storage, it: Running): void {
    storage.setItem(this.#prefix + it.id, JSON.stringify(it));
  }

  #first(storage: Storage): Running | null {
    const keys = Array.from({ length: storage.length }, (_, i) => storage.key(i) ?? "");
    const key = keys.find((name) => name.startsWith(this.#prefix));
    return key ? (JSON.parse(storage.getItem(key) ?? "null") as Running | null) : null;
  }

  /** Without a storage the server finishes the import anyway. */
  #in<T>(get: () => Storage, work: (storage: Storage) => T): T | null {
    try {
      return work(get());
    } catch {
      return null;
    }
  }
}
