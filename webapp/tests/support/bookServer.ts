import type { Boot, Font } from "../../src/books/reader";
import type { LibraryBook } from "../../src/books/types";

export interface FakeBook {
  title: string;
  version: string;
  pages: string[];
  archived?: boolean;
  /** Age of the place in ms. */
  read?: { page: number; word: number; age: number } | null;
}

export const PICTURE = new Uint8Array([1, 2, 3]).buffer;

/** Answers `fetch` as the server does, for one signed-in reader at a time. */
export class BookServer {
  books: Record<string, FakeBook> = {};
  reader: number | null = 1;
  singleUser = false;
  readerSettings: Boot["reader_settings"] = {
    default: { font_family: null, font_size: null },
    books: {},
  };
  online = true;
  requests: string[] = [];
  /** Requests with this in the address get an error 500. */
  failing: string | null = null;
  refusePlaces = false;
  /** Every place received, as "book:number". */
  sent: string[] = [];
  readonly #places = new Map<string, Record<string, unknown>>();
  /** The last answer about each import, by its id. */
  imports = new Map<string, unknown>();
  importForms: FormData[] = [];
  /** Answers a new import; null forgets it at once. */
  startImport: (form: FormData) => Response | null = () => json({ state: "working", book: null });
  /** Called before every answer; throws to break the connection. */
  before: (url: string) => void | Promise<void> = () => {};

  readonly fetch = async (input: string, init?: RequestInit): Promise<Response> => {
    this.requests.push(input);
    if (!this.online) throw new TypeError("Failed to fetch");
    await this.before(input);
    const url = new URL(input, "http://localhost");
    if (this.failing && input.includes(this.failing)) return json({}, 500);
    if (this.reader === null) return json({ error: "Sign in first" }, 401);
    if (url.pathname === "/accounts/logout/" && init?.method === "POST") {
      this.reader = null;
      return new Response("<!DOCTYPE html>");
    }
    if (url.pathname === "/api/boot") return json(this.boot());
    if (url.pathname === "/api/library") return json(this.library());
    if (url.pathname === "/api/reader-settings/") {
      const { book_code: book, ...font } = Object.fromEntries(new URLSearchParams(String(init?.body)));
      const saved = font as unknown as Font;
      const books = { ...this.readerSettings.books, [book]: saved };
      this.readerSettings = { default: saved, books };
      return json({ status: "success" });
    }
    if (url.pathname.startsWith("/api/places/")) return this.#place(url.pathname, init);
    if (url.pathname.startsWith("/api/import-book/")) return this.#import(url.pathname, init);
    const text = /^\/api\/books\/(.+)\/text$/.exec(url.pathname);
    if (text) return this.#text(text[1], url.searchParams);
    if (url.pathname.startsWith("/book/"))
      return new Response(PICTURE, { headers: { "Content-Type": "image/png" } });
    if (url.pathname === "/page") return this.#page(url.searchParams);
    return json({ error: "no such page" }, 404);
  };

  asked(part: string): number {
    return this.requests.filter((url) => url.includes(part)).length;
  }

  boot(): Boot {
    return {
      user: this.reader as number,
      user_name: `reader ${this.reader}`,
      user_language: "en",
      single_user: this.singleUser,
      version: "1",
      reader_settings: this.readerSettings,
      languages: {},
    };
  }

  library() {
    return {
      user: this.reader,
      books: Object.entries(this.books).map(([code, book], index) => ({
        id: index + 1,
        code,
        title: book.title,
        author: "Ada Bell",
        language: "en",
        language_name: "English",
        archived: book.archived ?? false,
        pages: book.pages.length,
        place: book.read
          ? {
              page: book.read.page,
              word: book.read.word,
              chapter: `Chapter ${book.read.page}`,
              read_age_ms: book.read.age,
              opened_age_ms: book.read.age,
            }
          : null,
        text_version: book.version,
      })),
    };
  }

  #place(path: string, init?: RequestInit): Response {
    if (this.refusePlaces) return json({}, 500);
    const [, , , book, device] = path.split("/");
    if (init?.method === "PUT") {
      const { user: _user, known_moves: _known, opened_age_ms: _opened, ...place } = JSON.parse(
        String(init.body),
      );
      this.sent.push(`${book}:${place.seq}`);
      this.#places.set(book, { device, ...place });
    }
    const place = this.#places.get(book);
    return json({ user: this.reader, book, device, places: place ? [place] : [] });
  }

  async #import(path: string, init?: RequestInit): Promise<Response> {
    if (init?.method === "POST") {
      const form = init.body as FormData;
      this.importForms.push(form);
      const id = String(form.get("id"));
      const answer = this.imports.has(id) ? json(this.imports.get(id)) : this.startImport(form);
      if (!answer) return json({ state: "working", book: null });
      if (answer.ok) this.imports.set(id, await answer.clone().json());
      return answer;
    }
    const known = this.imports.get(path.split("/")[3]);
    return known ? json(known) : json({ error: "No such import" }, 404);
  }

  #text(code: string, query: URLSearchParams): Response {
    const book = this.books[code];
    if (!book) return json({ error: "no book" }, 404);
    const from = Number(query.get("from") ?? 1);
    const count = Number(query.get("count") ?? book.pages.length);
    const next = from + count;
    const pages = book.pages
      .map((html, i) => ({ number: i + 1, html, text_end_page: i || null }))
      .slice(from - 1, next - 1);
    return json({
      book: code,
      version: book.version,
      page_count: book.pages.length,
      next_page: next <= book.pages.length ? next : null,
      pages,
      ...(from === 1 && {
        title: book.title,
        contents: book.pages.map((_, i) => ({ title: `Chapter ${i + 1}`, page: i + 1, word: 0 })),
        links: { "notes.html#n1": { page: 2, word: 3 } },
      }),
    });
  }

  #page(query: URLSearchParams): Response {
    const number = Number(query.get("book-page-number"));
    const book = this.books[query.get("book-code") ?? ""];
    const html = `online: ${book.pages[number - 1]}`;
    return json({ html, data: { pageNumber: number, textEndPage: null } });
  }
}

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function fakeBook(title: string, pages: number, version = "v1"): FakeBook {
  return { title, version, pages: Array.from({ length: pages }, (_, i) => `${title} ${i + 1}`) };
}

export function listed(server: BookServer): LibraryBook[] {
  return Object.entries(server.books).map(([code, book], index) => ({
    id: index + 1,
    code,
    title: book.title,
    author: "Ada Bell",
    language: "en",
    languageName: "English",
    archived: book.archived ?? false,
    pages: book.pages.length,
    place: null,
    textVersion: book.version,
    ownSeq: 0,
  }));
}
