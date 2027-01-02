"""Importing a book that only its owner sees."""

from collections.abc import Callable

from lexiflux.ebook.book_loader_base import BookLoaderBase
from lexiflux.ebook.book_loader_epub import BookLoaderEpub
from lexiflux.ebook.book_loader_html import BookLoaderHtml
from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.models import Book, CustomUser

LOADERS: dict[str, type[BookLoaderBase]] = {
    "txt": BookLoaderPlainText,
    "html": BookLoaderHtml,
    "epub": BookLoaderEpub,
}


def create_private_book(
    loader: BookLoaderBase,
    user: CustomUser,
    finish: Callable[[Book], None],
) -> Book:
    """`finish` saves the book; if anything fails, no book is left."""
    try:
        # Not by email: a user without one would give the book to everybody.
        book = loader.create(None)
        book.owner = user
        book.public = False
        finish(book)
    except Exception:
        if loader.book is not None:
            loader.book.delete()
        raise
    return book
