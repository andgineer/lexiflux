"""Chromium refuses every write to a used up storage, also one that would free more."""

import random
import string

import pytest
from playwright.sync_api import expect

from lexiflux.models import Author, Book, BookPage, Language
from tests.e2e_playwright.library_page import LibraryPage

pytestmark = pytest.mark.django_db(transaction=True)

QUOTA = 3_000_000
PAGES = 25
PAGE_SIZE = 40_000


@pytest.fixture
def big_books(db_init, approved_user) -> list[str]:
    titles = ["Alpha", "Beta", "Gamma", "Delta"]
    author = Author.objects.create(name="Ada Bell")
    letters = random.Random(1)
    for title in titles:
        book = Book.objects.create(
            title=title,
            author=author,
            language=Language.objects.get(name="English"),
            owner=approved_user,
        )
        for number in range(1, PAGES + 1):
            # Not to be compressed away.
            word = "".join(letters.choices(string.ascii_letters, k=PAGE_SIZE))
            BookPage.objects.create(book=book, number=number, content=f"<p>one {word}</p>")
    return titles


def test_new_books_take_the_room_of_the_longest_unopened(logged_in_page, server_url, big_books):
    page = logged_in_page
    # Before the first write: Chromium remembers for a while how much room there is.
    # From a page that stays: leaving the page that sets the limit lifts it.
    cdp = page.context.new_cdp_session(page.context.new_page())
    cdp.send("Storage.overrideQuotaForOrigin", {"origin": server_url, "quotaSize": QUOTA})
    library = LibraryPage(page, server_url).open()

    for title in big_books:
        library.save(title)

    storage = cdp.send("Storage.getUsageAndQuota", {"origin": server_url})
    assert storage["usage"] <= storage["quota"] == QUOTA

    library.wait_for_service_worker()
    page.context.set_offline(True)
    page.reload()
    expect(library.rows()).to_have_count(len(big_books))
    expect(library.row("Delta")).to_contain_text("· Saved")
    expect(library.row("Gamma")).to_contain_text("· Saved")
    expect(library.row("Alpha")).to_contain_text("Not saved")
