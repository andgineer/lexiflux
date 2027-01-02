import { defineStore } from "pinia";
import { computed, ref, shallowRef, watch } from "vue";
import { getJson, mayPass } from "../api";
import type { Chapter, LibraryBook, StoredBook, Target } from "../books/types";
import type { OwnPlace } from "../places/place";
import { Retry } from "../retry";
import { useSession } from "./session";

export interface LibraryItem {
  id: number;
  code: string;
  title: string;
  author: string;
  language: string | null;
  languageName: string | null;
  archived: boolean;
  pages: number;
  /** Null for a book that was never opened. */
  place: (Target & { chapter: string | null }) | null;
  percent: number;
  lastRead: number | null;
  /** The whole text is on the device. */
  saved: boolean;
  /** Percent of the text on the device while it is downloaded. */
  saving: number | null;
  noRoom: boolean;
}

interface LibraryAnswer {
  user: number;
  books: {
    id: number;
    code: string;
    title: string;
    author: string;
    language: string | null;
    language_name: string | null;
    archived: boolean;
    pages: number;
    place: {
      page: number;
      word: number;
      chapter: string | null;
      read_age_ms: number;
      opened_age_ms: number;
    } | null;
    text_version: string;
  }[];
}

export const useLibrary = defineStore("library", () => {
  const session = useSession();
  /** Null until the list is known from the device or from the server. */
  const listed = shallowRef<LibraryBook[] | null>(null);
  const stored = shallowRef(new Map<string, StoredBook>());
  const own = shallowRef(new Map<string, OwnPlace>());
  const failed = ref(false);
  /** Tells "no books" from "never loaded", which look the same among the stored books. */
  const noBooksKey = () => `lexiflux-no-books-${session.boot?.user}`;
  const listAgain = new Retry(() => refresh());
  const downloadAgain = new Retry(() => resume());

  /** Last read first. */
  const books = computed<LibraryItem[] | null>(() => {
    const items = listed.value?.map((book) =>
      itemOf(book, stored.value.get(book.code), own.value.get(book.code), session.noRoom),
    );
    items?.sort(
      (a, b) => Number(b.lastRead) - Number(a.lastRead) || a.title.localeCompare(b.title),
    );
    return items ?? null;
  });

  /** Shows what the device has, then what the server says. */
  async function open(): Promise<void> {
    await openDevice();
    await refresh();
  }

  /** Shows what the device has, without asking the server. */
  async function openDevice(): Promise<void> {
    await readDevice();
    if (!listed.value && (stored.value.size || hadNoBooks()))
      listed.value = [...stored.value.values()].map((book) => book.listed);
  }

  async function readDevice(): Promise<void> {
    own.value = await session.places().ownPlaces();
    // Without the storage the server's list is all there is.
    const all = await session.books().all().catch(() => []);
    stored.value = new Map(all.map((book) => [book.code, book]));
  }

  /** Takes the server's list; the downloads go on in the background. */
  async function refresh(): Promise<void> {
    if (await askList()) void resume();
  }

  /** Only the list; true when the server gave it. */
  async function askList(): Promise<boolean> {
    const before = await session.places().ownPlaces();
    const askedAt = Date.now();
    try {
      const answer = await session.request(() => getJson<LibraryAnswer>("/api/library"));
      if (answer.user !== session.boot?.user) {
        void session.askBoot();
        return false;
      }
      const list = answer.books.map((book) => listedBook(book, askedAt, before.get(book.code)));
      listed.value = list;
      failed.value = false;
      listAgain.succeeded();
      rememberNoBooks(!list.length);
      await session.books().setLibrary(list).catch(() => {});
      await readDevice();
      return true;
    } catch (err) {
      failed.value = true;
      if (mayPass(err)) listAgain.later();
      return false;
    }
  }

  function hadNoBooks(): boolean {
    try {
      return localStorage.getItem(noBooksKey()) !== null;
    } catch {
      return false;
    }
  }

  function rememberNoBooks(none: boolean): void {
    try {
      if (none) localStorage.setItem(noBooksKey(), "1");
      else localStorage.removeItem(noBooksKey());
    } catch {
      // Then an empty library is not known offline.
    }
  }

  /** The reader opened the book: from now on it is kept on the device. */
  async function opened(code: string): Promise<void> {
    const books = session.books();
    if (!(await books.get(code).catch(() => null))) await askList();
    session.noRoom.delete(code);
    await books.keep(code).catch(() => {});
    void download(() => books.download(code));
  }

  async function resume(): Promise<void> {
    downloadAgain.stop();
    if (await download(() => session.books().resume())) downloadAgain.succeeded();
  }

  /** True when it succeeded; a cut one goes on by itself. */
  async function download(work: () => Promise<void>): Promise<boolean> {
    try {
      await work();
      return true;
    } catch (err) {
      if (mayPass(err)) downloadAgain.later();
      return false;
    }
  }

  watch(
    () => session.changes,
    () => void readDevice(),
  );
  watch(
    () => session.online,
    (online) => online && session.boot && void refresh(),
  );

  return { books, failed, open, openDevice, refresh, askList, opened };
});

function listedBook(
  book: LibraryAnswer["books"][number],
  askedAt: number,
  own: OwnPlace | undefined,
): LibraryBook {
  const { language_name: languageName, text_version: textVersion, place, ...rest } = book;
  const readAt = place ? askedAt - place.read_age_ms : -Infinity;
  // The server does not know an unsent place; it will compare it by its age.
  const newer = own && own.seq > own.ackedSeq && Math.min(own.movedAt, askedAt) > readAt;
  return {
    ...rest,
    languageName,
    textVersion,
    ownSeq: newer ? own.seq - 1 : (own?.seq ?? 0),
    place: place && {
      page: place.page,
      word: place.word,
      chapter: place.chapter,
      readAt,
      openedAt: askedAt - place.opened_age_ms,
    },
  };
}

function itemOf(
  book: LibraryBook,
  stored: StoredBook | undefined,
  own: OwnPlace | undefined,
  noRoom: Set<string>,
): LibraryItem {
  const { place: server, pages, textVersion: _version, ownSeq, ...rest } = book;
  // By number, because the clock may have been changed since.
  const newer = own && own.seq > ownSeq ? own : null;
  const place = newer
    ? {
        page: newer.page,
        word: newer.word,
        chapter: chapterAt(stored?.text?.contents ?? [], newer),
      }
    : server && { page: server.page, word: server.word, chapter: server.chapter };
  const lastRead = Math.min(
    Math.max(server?.openedAt ?? 0, newer?.movedAt ?? 0, stored?.openedAt ?? 0),
    Date.now(),
  );
  const loading = stored?.loading;
  return {
    ...rest,
    pages,
    place,
    percent: place && pages ? Math.min(Math.round((place.page / pages) * 100), 100) : 0,
    lastRead: lastRead || null,
    saved: Boolean(stored?.text),
    saving: loading && !stored?.text ? Math.floor(((loading.next - 1) / pages) * 100) : null,
    noRoom: noRoom.has(book.code),
  };
}

export function chapterAt(contents: Chapter[], { page, word }: Target): string | null {
  const passed = contents.filter(
    (chapter) => chapter.page < page || (chapter.page === page && chapter.word <= word),
  );
  return passed.at(-1)?.title ?? null;
}
