import { csrfToken } from "../api";
import type { BooksDb } from "./db";

export interface Font {
  font_family: string | null;
  font_size: string | null;
}

export interface Article {
  id: number;
  type: string;
  title: string;
  parameters: Record<string, unknown>;
  /** Another one when the same words may get another answer. */
  version: string;
  keeps_line_breaks: boolean;
  takes_follow_ups: boolean;
}

export interface LanguageSettings {
  name: string;
  /** What this language is translated to. */
  user_language: string | null;
  translator: { type: string; parameters: Record<string, unknown> };
  translator_version: string;
  /** In the order of their buttons. */
  articles: Article[];
}

/** The answer of /api/boot. */
export interface Boot {
  user: number;
  user_name: string;
  user_language: string | null;
  single_user: boolean;
  version: string;
  reader_settings: { default: Font; books: Record<string, Font> };
  /** By language code. */
  languages: Record<string, LanguageSettings>;
}

const KEY = "last";

interface Remembered {
  key: typeof KEY;
  boot: Boot;
  login: string;
}

export function rememberReader(db: BooksDb, boot: Boot): Promise<void> {
  const record: Remembered = { key: KEY, boot, login: csrfToken() };
  return db.run("readwrite", ({ reader }) => void reader.put(record));
}

/** Who may see the data on this device without asking the server. */
export async function knownReader(db: BooksDb): Promise<Boot | null> {
  const last = await db.run<Remembered | undefined>("readonly", ({ reader }, done) => {
    const req = reader.get(KEY);
    req.onsuccess = () => done(req.result);
  });
  if (!last) return null;
  // Every login makes a new token, so with another one somebody else may be signed in.
  return last.boot.single_user || last.login === csrfToken() ? last.boot : null;
}

export function forgetReader(db: BooksDb): Promise<void> {
  return db.run("readwrite", ({ reader }) => reader.delete(KEY));
}
