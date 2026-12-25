export interface Target {
  page: number;
  word: number;
}

export interface Chapter extends Target {
  title: string;
}

export interface ServerPlace extends Target {
  chapter: string | null;
  /** By this device's clock. */
  readAt: number;
  openedAt: number;
}

/** A book as the server's library lists it. */
export interface LibraryBook {
  id: number;
  code: string;
  title: string;
  author: string;
  language: string | null;
  languageName: string | null;
  archived: boolean;
  pages: number;
  place: ServerPlace | null;
  textVersion: string;
  /** This device's moves up to this number are taken into account in `place`. */
  ownSeq: number;
}

/** What comes with the first pages of a text. */
export interface Text {
  version: string;
  pageCount: number;
  contents: Chapter[];
  links: Record<string, Target>;
  /** Addresses of the pictures in the pages stored so far. */
  pictures: string[];
}

export interface Page {
  number: number;
  html: string;
  /** The nearest earlier page with words. */
  textEndPage: number | null;
  /** Of the text its words are numbered in; null when not known. */
  version: string | null;
}

/** One book of one reader on this device. */
export interface StoredBook {
  userId: number;
  code: string;
  listed: LibraryBook;
  /** When it was opened here last; null for a book that is not to be kept here. */
  openedAt: number | null;
  /** The text whose every page is stored: the book is saved. */
  text: Text | null;
  /** The text being downloaded and its first page that is not stored yet. */
  loading: { text: Text; next: number } | null;
}

export interface LookupKey {
  page: number;
  /** Ids of the selected words, as the server takes them: "12.13". */
  words: string;
  /** The article's id, or "translation". */
  article: string;
  /** The article's or the translator's settings: another setting gives another answer. */
  settings: unknown;
}
