export function readerUrl(book: { code: string }): string {
  return `/reader?book-code=${encodeURIComponent(book.code)}`;
}

/** Only typed, server-resolved destinations can become links. */
export function safeCalibreUrl(url: string, id: string): boolean {
  const target = /^calibre:\/\/show-book\/([A-Za-z0-9_]+|_hex_-(?:[a-f0-9]{2})+)\/([1-9]\d{0,18})$/.exec(url);
  return !!target && target[1] !== "_" && target[2] === id && BigInt(id) < 2n ** 63n;
}
