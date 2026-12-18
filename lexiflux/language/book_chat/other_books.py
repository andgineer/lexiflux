"""Other books the reader may ask about: in lexiflux or only in the reader's Calibre library."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from django.db.models import Q

from lexiflux.language.book_chat import calibre
from lexiflux.models import Book

MAX_MATCHES = 5
LEXIFLUX = "lexiflux"
CALIBRE = "calibre"
_NOT_WORD = re.compile(r"[\W_]+")
# Letters with no decomposition into a base letter and an accent.
_FOLDED = str.maketrans({"đ": "d", "ø": "o", "ł": "l", "ß": "ss"})


def words(text: str) -> list[str]:
    plain = "".join(
        char
        for char in unicodedata.normalize("NFKD", text.casefold().translate(_FOLDED))
        if not unicodedata.combining(char)
    )
    return _NOT_WORD.sub(" ", plain).split()


def _contains(wanted: list[str], text: str) -> bool:
    return set(wanted) <= set(words(text))


def _author_matches(wanted: list[str], authors: list[str]) -> bool:
    return not wanted or any(_contains(wanted, name) for name in authors)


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


def _readable(user: Any) -> Any:
    books = Book.objects.select_related("author", "language")
    if getattr(user, "is_superuser", False):
        return books.all()
    return books.filter(Q(owner=user) | Q(shared_with=user) | Q(public=True)).distinct()


def find_books(
    user: Any,
    open_book: Book,
    title: str,
    author: str | None = None,
) -> list[BookMatch]:
    """Matches in order: the reader's lexiflux books, archived included, then Calibre."""
    wanted_title = words(title)
    wanted_author = words(author or "")
    if not wanted_title:
        return []

    def matches(book_title: str, authors: list[str]) -> bool:
        return _contains(wanted_title, book_title) and _author_matches(wanted_author, authors)

    found = [
        BookMatch(LEXIFLUX, book.title, book.author.name, book=book)
        for book in _readable(user).exclude(pk=open_book.pk).order_by("id")
        if matches(book.title, _lexiflux_authors(book))
    ]
    if not calibre.available():
        return found[:MAX_MATCHES]
    seen = {_key(open_book.title, open_book.author.name)}
    seen |= {_key(match.title, match.author) for match in found}
    for record in calibre.all_books():
        if not matches(record.title, list(record.authors)):
            continue
        key = _key(record.title, record.author)
        if key in seen:
            continue
        seen.add(key)
        found.append(BookMatch(CALIBRE, record.title, record.author, calibre_id=record.id))
    return found[:MAX_MATCHES]
