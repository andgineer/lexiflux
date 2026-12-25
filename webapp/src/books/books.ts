import { DOWNLOAD_TIMEOUT_MS, getFile, getJson, Refused } from "../api";
import { type BooksDb, isNoSpaceError, type Stores, under } from "./db";
import type { LibraryBook, LookupKey, Page, StoredBook, Target, Text } from "./types";

const PAGES_AT_ONCE = 25;

interface TextAnswer {
  version: string;
  page_count: number;
  /** The first page after these ones, null after the last one. */
  next_page: number | null;
  pages: { number: number; html: string; text_end_page: number | null }[];
  contents?: Text["contents"];
  links?: Text["links"];
}

interface Picture {
  type: string;
  data: ArrayBuffer;
}

interface PageAnswer {
  html: string;
  data: { pageNumber: number; textEndPage: number | null };
}

type Work<T> = (stores: Stores, done: (value: T) => void) => void;

export interface BooksOptions {
  db: BooksDb;
  userId: number;
  /** A book was saved, removed, or a part of it stored. */
  onChange?: (code: string) => void;
  /** There is no room for this book, even without the other saved ones. */
  onNoSpace?: (code: string) => void;
  /** Every request to the server goes through it. */
  request?: <T>(ask: () => Promise<T>) => Promise<T>;
}

/** The books, pictures and lookups of one reader on this device. */
export class Books {
  readonly #options: BooksOptions;
  readonly #db: BooksDb;
  readonly #downloads = new Map<string, Promise<void>>();
  /** How many times room was made. */
  #freed = 0;
  #freeing: Promise<boolean> | null = null;

  constructor(options: BooksOptions) {
    this.#options = options;
    this.#db = options.db;
  }

  #request<T>(ask: () => Promise<T>): Promise<T> {
    return this.#options.request ? this.#options.request(ask) : ask();
  }

  all(): Promise<StoredBook[]> {
    return this.#db.run<StoredBook[]>("readonly", ({ books }, done) => {
      const req = books.getAll(under(this.#options.userId));
      req.onsuccess = () => done(req.result);
    });
  }

  get(code: string): Promise<StoredBook | null> {
    return this.#db.run<StoredBook | null>("readonly", ({ books }, done) => {
      const req = books.get([this.#options.userId, code]);
      req.onsuccess = () => done(req.result ?? null);
    });
  }

  /** Takes over the server's list. A book that is not in it was deleted or is no longer shared. */
  async setLibrary(listed: LibraryBook[]): Promise<void> {
    const codes = new Set(listed.map(({ code }) => code));
    for (const { code } of await this.all()) if (!codes.has(code)) await this.#delete(code);
    await this.#store(null, ({ books }) => {
      for (const book of listed) {
        const key = { userId: this.#options.userId, code: book.code };
        const req = books.get([key.userId, key.code]);
        req.onsuccess = () => {
          const stored = (req.result ?? NOT_KEPT) as StoredBook;
          books.put({ ...stored, ...key, listed: book });
        };
      }
    });
  }

  /** The reader opened the book: from now on it belongs on the device. */
  keep(code: string): Promise<void> {
    const { userId } = this.#options;
    return this.#store(code, ({ books }) => {
      const req = books.get([userId, code]);
      req.onsuccess = () => {
        if (req.result) books.put({ ...req.result, openedAt: Date.now() });
      };
    });
  }

  /** Goes on with every download that was cut, and renews changed texts, last opened first. */
  async resume(): Promise<void> {
    const kept = (await this.all()).filter(isKept);
    kept.sort((a, b) => b.openedAt - a.openedAt);
    let failed: Refused | null = null;
    for (const { code } of kept) {
      try {
        await this.download(code);
      } catch (err) {
        // One that the server does not give must not hold back the others.
        if (!(err instanceof Refused)) throw err;
        if (err.mayPass) failed = err;
      }
    }
    if (failed) throw failed;
  }

  /** Settles when the book is saved, removed or has no room; fails when the server cannot be reached. */
  download(code: string): Promise<void> {
    const running = this.#downloads.get(code);
    if (running) return running;
    const download = this.#download(code).finally(() => this.#downloads.delete(code));
    this.#downloads.set(code, download);
    return download;
  }

  async #download(code: string): Promise<void> {
    for (;;) {
      const book = await this.get(code);
      if (!book || !isKept(book)) return;
      if (book.text?.version === book.listed.textVersion) break;
      const next = book.loading?.next ?? 1;
      try {
        if (!(await this.#storePart(code, next, await this.#request(() => askPart(code, next))))) return;
      } catch (err) {
        if (!isNoSpaceError(err)) throw err;
        await this.remove(code);
        this.#options.onNoSpace?.(code);
        return;
      }
      this.#options.onChange?.(code);
    }
    if (onWifi()) await this.savePictures(code);
  }

  /** False when the book was removed meanwhile. */
  #storePart(code: string, from: number, answer: TextAnswer): Promise<boolean> {
    const { userId } = this.#options;
    const { version, pages, page_count: pageCount, next_page: next } = answer;
    return this.#store<boolean>(code, (stores, done) => {
      const req = stores.books.get([userId, code]);
      req.onsuccess = () => {
        const book = req.result as StoredBook | undefined;
        if (!isKept(book)) return done(false);
        done(true);
        let { loading } = book;
        if (loading?.text.version !== version) {
          const { contents, links } = answer;
          loading =
            contents && links
              ? { text: { version, pageCount, contents, links, pictures: [] }, next: 1 }
              : null;
        }
        const listed = { ...book.listed, textVersion: version };
        // Another tab stored this part already, or the text changed: go on from the right page.
        if (loading?.next !== from) return stores.books.put({ ...book, listed, loading });

        for (const { number, html, text_end_page: textEndPage } of pages)
          stores.pages.put({ userId, code, version, number, html, textEndPage });
        const pictures = [...new Set([...loading.text.pictures, ...picturesIn(pages)])];
        const text = { ...loading.text, pictures };
        if (next !== null) {
          stores.books.put({ ...book, listed, loading: { text, next } });
        } else {
          stores.books.put({ ...book, listed, text, loading: null });
          for (const store of [stores.pages, stores.lookups])
            for (const range of otherVersions(userId, code, version)) store.delete(range);
        }
      };
    });
  }

  /** The book as far as it is on this device, else null: also before its first part is stored. */
  async text(code: string): Promise<Text | null> {
    const book = await this.get(code);
    return book?.text ?? book?.loading?.text ?? null;
  }

  /** Contents and link targets: from the device if they are there, else from the server. */
  async outline(code: string): Promise<Pick<Text, "contents" | "links">> {
    const stored = await this.text(code).catch(() => null);
    if (stored) return stored;
    const { contents = [], links = {} } = await this.#request(() => askPart(code, 1, 1));
    return { contents, links };
  }

  /** From the device if it is there, else from the server. */
  async page(code: string, number: number): Promise<Page> {
    const { userId } = this.#options;
    const stored = await this.text(code)
      .then(
        (text) =>
          text &&
          this.#db.run<Page | null>("readonly", ({ pages }, done) => {
            const req = pages.get([userId, code, text.version, number]);
            req.onsuccess = () => done(req.result ?? null);
          }),
      )
      .catch(() => null);
    if (stored) return pageOf(stored);
    const query = new URLSearchParams({ "book-code": code, "book-page-number": String(number) });
    const { html, data } = await this.#request(() => getJson<PageAnswer>(`/page?${query}`));
    const version = await this.version(code).catch(() => null);
    return { number: data.pageNumber, html, textEndPage: data.textEndPage, version };
  }

  /** Where a link inside the book leads. */
  async linkTarget(code: string, link: string): Promise<Target | null> {
    const { links } = await this.outline(code);
    return Object.hasOwn(links, link) ? links[link] : null;
  }

  /** From the device if it is there, else from the server, and is stored then. */
  async picture(code: string, src: string): Promise<Blob> {
    const { userId } = this.#options;
    const stored = await this.#db
      .run<Picture | null>("readonly", ({ pictures }, done) => {
        const req = pictures.get([userId, code, src]);
        req.onsuccess = () => done(req.result ?? null);
      })
      .catch(() => null);
    if (stored) return new Blob([stored.data], { type: stored.type });
    const picture = await this.#request(() => getFile(src));
    // Shown anyway; only not there offline.
    await this.#keepPicture(code, src, picture).catch(() => {});
    return new Blob([picture.data], { type: picture.type });
  }

  /** Without making room: a picture never removes a text. */
  #keepPicture(code: string, src: string, picture: Picture): Promise<void> {
    const { userId } = this.#options;
    return this.#db.run("readwrite", ({ books, pictures }) => {
      const req = books.get([userId, code]);
      req.onsuccess = () => {
        if (isKept(req.result)) pictures.put({ userId, code, src, ...picture });
      };
    });
  }

  async missingPictures(code: string): Promise<string[]> {
    const { userId } = this.#options;
    const wanted = (await this.text(code))?.pictures ?? [];
    const stored = await this.#db.run<string[]>("readonly", ({ pictures }, done) => {
      const req = pictures.getAllKeys(under(userId, code));
      req.onsuccess = () => done((req.result as [number, string, string][]).map(([, , src]) => src));
    });
    return wanted.filter((src) => !stored.includes(src));
  }

  /** Fetches the pictures that are not on the device yet; how many are still missing. */
  async savePictures(code: string): Promise<number> {
    for (const src of await this.missingPictures(code)) {
      try {
        await this.#keepPicture(code, src, await this.#request(() => getFile(src)));
      } catch (err) {
        if (isNoSpaceError(err)) break;
        if (!(err instanceof Refused)) throw err;
      }
      this.#options.onChange?.(code);
    }
    return (await this.missingPictures(code)).length;
  }

  /** A translation or an article opened here before. */
  async lookup<T>(code: string, key: LookupKey): Promise<T | null> {
    const version = await this.version(code);
    if (!version) return null;
    return this.#db.run<T | null>("readonly", ({ lookups }, done) => {
      const { page, words, article, settings } = lookupKey(key);
      const req = lookups.get([this.#options.userId, code, version, page, words, article, settings]);
      req.onsuccess = () => done(req.result?.answer ?? null);
    });
  }

  async saveLookup(code: string, key: LookupKey, answer: unknown): Promise<void> {
    const version = await this.version(code);
    if (!version) return;
    const { userId } = this.#options;
    await this.#store(code, ({ lookups }) => {
      lookups.put({ userId, code, version, ...lookupKey(key), answer });
    });
  }

  /** Word ids are counted in one version of the text. */
  async version(code: string): Promise<string | null> {
    const book = await this.get(code);
    return book && (book.text?.version ?? book.listed.textVersion);
  }

  /**
   * Removes everything of the book but its line in the library.
   * In two steps: a full storage refuses every transaction that writes, also one that frees more.
   */
  async remove(code: string): Promise<void> {
    const line = await this.#delete(code);
    if (line)
      await this.#db
        .run("readwrite", ({ books }) => void books.put({ ...line, ...NOT_KEPT }))
        // Without its line the book is not listed offline until the server's next list.
        .catch(() => {});
    this.#options.onChange?.(code);
  }

  /**
   * Removes the book that was not opened for the longest time; false when there is none.
   * To make room for a book, only those that were opened before it.
   */
  async freeSpace(forBook: string | null = null): Promise<boolean> {
    const kept = (await this.all()).filter(isKept);
    const limit = kept.find(({ code }) => code === forBook)?.openedAt ?? Infinity;
    const others = kept.filter(({ code, openedAt }) => code !== forBook && openedAt <= limit);
    if (!others.length) return false;
    await this.remove(others.reduce((a, b) => (b.openedAt < a.openedAt ? b : a)).code);
    this.#freed++;
    return true;
  }

  /** Removes all books of this reader. */
  clear(): Promise<void> {
    const all = under(this.#options.userId);
    return this.#db.run("readwrite", ({ books, pages, pictures, lookups }) => {
      for (const store of [books, pages, pictures, lookups]) store.delete(all);
    });
  }

  /** With the line, which must never say "saved" without the pages. Gives the line. */
  #delete(code: string): Promise<StoredBook | undefined> {
    const { userId } = this.#options;
    return this.#db.run<StoredBook | undefined>("readwrite", (stores, done) => {
      const req = stores.books.get([userId, code]);
      req.onsuccess = () => done(req.result);
      stores.books.delete([userId, code]);
      for (const store of [stores.pages, stores.pictures, stores.lookups])
        store.delete(under(userId, code));
    });
  }

  #store<T = void>(forBook: string | null, work: Work<T>): Promise<T> {
    return this.makingRoom(() => this.#db.run("readwrite", work), forBook);
  }

  /**
   * Writes, making room by removing the longest unopened books.
   * One book gives way to all the writes that were refused before it was gone.
   */
  async makingRoom<T>(write: () => Promise<T>, forBook: string | null = null): Promise<T> {
    for (;;) {
      const freed = this.#freed;
      try {
        return await write();
      } catch (err) {
        if (!isNoSpaceError(err)) throw err;
        if (this.#freed !== freed || (await this.#freeing)) continue;
        this.#freeing = this.freeSpace(forBook).finally(() => {
          this.#freeing = null;
        });
        if (!(await this.#freeing)) throw err;
      }
    }
  }
}

const NOT_KEPT = { openedAt: null, text: null, loading: null };

function isKept(book: StoredBook | undefined): book is StoredBook & { openedAt: number } {
  return typeof book?.openedAt === "number";
}

function otherVersions(userId: number, code: string, version: string): IDBKeyRange[] {
  const range = (from: IDBValidKey[], to: IDBValidKey[]) => IDBKeyRange.bound(from, to, true, true);
  return [
    range([userId, code], [userId, code, version]),
    range([userId, code, version, []], [userId, code, []]),
  ];
}

function askPart(code: string, from: number, count = PAGES_AT_ONCE): Promise<TextAnswer> {
  const url = `/api/books/${encodeURIComponent(code)}/text?from=${from}&count=${count}`;
  return getJson<TextAnswer>(url, DOWNLOAD_TIMEOUT_MS);
}

function pageOf({ number, html, textEndPage, version }: Page): Page {
  return { number, html, textEndPage, version };
}

function lookupKey({ settings, ...key }: LookupKey): LookupKey & { settings: string } {
  return { ...key, settings: JSON.stringify(settings) };
}

function picturesIn(pages: { html: string }[]): string[] {
  const found: string[] = [];
  for (const { html } of pages) {
    if (!html.includes("<img")) continue;
    // Parsed apart from the page, so nothing is fetched.
    const parsed = new DOMParser().parseFromString(html, "text/html");
    for (const img of parsed.querySelectorAll("img")) {
      const src = img.getAttribute("src");
      if (src?.startsWith("/book/")) found.push(src);
    }
  }
  return found;
}

/** Only some browsers tell; the others wait for "Save now". */
function onWifi(): boolean {
  const { connection } = navigator as { connection?: { type?: string } };
  return connection?.type === "wifi" || connection?.type === "ethernet";
}
