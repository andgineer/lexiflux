import pytest
from django.urls import reverse
from playwright.sync_api import Page, expect

from lexiflux.models import Author, Book, Language

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def books(db_init, approved_user):
    author = Author.objects.create(name="Ada Bell")
    english = Language.objects.get(name="English")
    for title, archived in (("Ocean Song", False), ("Old Harbour", True)):
        Book.objects.create(
            title=title, author=author, language=english, owner=approved_user, archived=archived
        )


@pytest.mark.usefixtures("books")
def test_show_archived_shows_marked_archived_books_and_is_remembered(
    logged_in_page: Page, server_url: str
):
    page = logged_in_page
    page.goto(f"{server_url}{reverse('library')}")
    rows = page.locator("#booksList tbody tr")
    show = page.get_by_label("Show archived")

    expect(rows.filter(has_text="Ocean Song")).to_have_count(1)
    expect(rows.filter(has_text="Old Harbour")).to_have_count(0)
    expect(show).not_to_be_checked()

    show.check()
    archived = rows.filter(has_text="Old Harbour")
    expect(archived).to_have_count(1)
    expect(archived.locator(".book-archived")).to_have_text("Archived")
    expect(rows.filter(has_text="Ocean Song").locator(".book-archived")).to_have_count(0)

    page.reload()
    expect(page.get_by_label("Show archived")).to_be_checked()
    expect(rows.filter(has_text="Old Harbour")).to_have_count(1)

    page.get_by_label("Show archived").uncheck()
    expect(rows.filter(has_text="Old Harbour")).to_have_count(0)
    page.reload()
    expect(page.get_by_label("Show archived")).not_to_be_checked()
