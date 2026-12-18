from dataclasses import dataclass

from lexiflux.language.book_chat.book_text import BookText, ScopeRefusedError, WordPos
from lexiflux.models import Book, BookPage

WordRange = tuple[int, int]


@dataclass(frozen=True)
class Scope:
    page: int
    visible: WordRange | None
    # Inside the visible range, or `None`.
    selection: WordRange | None
    # The last fully visible word, else the last word of the nearest earlier page with words.
    last_word: WordPos | None
    spoilers: bool
    text: BookText


def _check_range(name: str, words: WordRange | None, count: int) -> None:
    if words is None:
        return
    first, last = words
    if not 0 <= first <= last < count:
        raise ScopeRefusedError(f"The {name} words are not on this page. Reload the page.")


def resolve_scope(
    book: Book,
    page_number: int,
    visible: WordRange | None,
    selection: WordRange | None,
    *,
    spoilers: bool,
) -> Scope:
    page = BookPage.objects.filter(book=book, number=page_number).first()
    if page is None:
        raise ScopeRefusedError("This page is not in the book. Reload the page.")
    count = len(page.words)
    probe = BookText(book, None)
    probe.cache(page)
    _check_range("visible", visible, count)
    _check_range("selected", selection, count)
    if selection is not None and (
        visible is None or not visible[0] <= selection[0] <= selection[1] <= visible[1]
    ):
        selection = None
    last_word = (
        probe.end_before(page_number) if visible is None else WordPos(page_number, visible[1])
    )
    limit = probe.last_word() if spoilers else last_word
    text = BookText(book, limit)
    text.cache(page)
    return Scope(
        page=page_number,
        visible=visible,
        selection=selection,
        last_word=last_word,
        spoilers=spoilers,
        text=text,
    )
