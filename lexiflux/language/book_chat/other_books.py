"""Other books the reader may ask about: in lexiflux or only in the reader's Calibre library."""

from dataclasses import dataclass
from typing import Any

from lexiflux.language.book_chat import calibre, discovery
from lexiflux.language.book_chat.lexicon import metadata_words as words
from lexiflux.models import Book

MAX_MATCHES = 5
LEXIFLUX = "lexiflux"
CALIBRE = "calibre"


def _contains(wanted: list[str], text: str, *, partial: bool) -> bool:
    if not wanted:
        return True
    parts = words(text)
    if partial:
        return all(any(word in part for part in parts) for word in wanted)
    return set(wanted) <= set(parts)


def _key(title: str, author: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    return tuple(words(title)), tuple(words(author))


def _lexiflux_authors(book: Book) -> list[str]:
    return [name for name in book.author.name.split("&") if name.strip()]


@dataclass(frozen=True)
class BookMatch:
    source: str
    title: str
    author: str
    book: Book | None = None
    calibre_id: int | None = None


def find_books(
    user: Any,
    open_book: Book,
    title: str,
    author: str | None = None,
    *,
    calibre_only: bool = False,
) -> list[BookMatch]:
    """Up to five matches across libraries, or the Calibre catalog for pagination."""
    wanted_title = words(title)
    wanted_author = words(author or "")
    if not wanted_title and not wanted_author and not calibre_only:
        return []

    def matches(book_title: str, authors: list[str]) -> bool:
        return _contains(wanted_title, book_title, partial=calibre_only) and (
            not wanted_author
            or any(_contains(wanted_author, name, partial=calibre_only) for name in authors)
        )

    items, _ = discovery.collect(user, discovery.Search(), exclude=open_book.pk, queue=False)
    found = [
        BookMatch(LEXIFLUX, book.title, book.author.name, book=book)
        for item in items
        if (book := item.book) and matches(book.title, _lexiflux_authors(book))
    ]
    if not calibre.available():
        return [] if calibre_only else found[:MAX_MATCHES]
    existing = {_key(match.title, match.author): match.book for match in found}
    seen = set()
    if calibre_only:
        found = []
    else:
        seen.update(existing)
    for item in items:
        record = item.record
        if not record or not matches(record.title, list(record.authors)):
            continue
        key = _key(record.title, record.author)
        if key in seen:
            continue
        seen.add(key)
        found.append(
            BookMatch(CALIBRE, record.title, record.author, existing.get(key), record.id),
        )
        if not calibre_only and len(found) >= MAX_MATCHES:
            break
    if calibre_only:
        return sorted(found, key=lambda match: match.title.casefold())
    return found[:MAX_MATCHES]
