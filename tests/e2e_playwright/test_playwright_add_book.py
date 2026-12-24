import re

import pytest
import requests
from playwright.sync_api import Page, expect

from lexiflux.models import Book
from tests.e2e_playwright.library_page import LibraryPage

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def dialog(logged_in_page: Page, server_url: str, db_init) -> Page:
    page = LibraryPage(logged_in_page, server_url).open().page
    page.get_by_role("link", name="Add").click()
    expect(page.locator("#importModalLabel")).to_have_text("Import Book")
    expect(page.locator("#importModal")).to_be_visible()
    return page


def import_it(page: Page) -> None:
    page.locator("#importModal button[type=submit]").click()
    expect(page.locator("#editBookModal.show")).to_be_visible(timeout=20_000)


def open_in_reader(page: Page, title: str) -> Book:
    page.locator("#editBookModal .btn-primary").click()
    expect(page).to_have_url(re.compile("/reader"))
    expect(page.locator("#dropdownMenuButton")).to_contain_text(title)
    return Book.objects.last()


def test_tabs(dialog: Page):
    dialog.locator("#url-tab").click()
    expect(dialog.locator("#bookUrl")).to_be_visible()
    dialog.locator("#paste-tab").click()
    expect(dialog.locator("#pasteOverlay")).to_be_visible()
    dialog.locator("#file-tab").click()
    expect(dialog.locator("#bookFile")).to_be_visible()


def test_from_a_url(dialog: Page, monkeypatch):
    def get(*_args, **_kwargs):
        response = requests.Response()
        response.status_code = 200
        response._content = b"""
        <html><head><title>Pride and Prejudice</title></head><body>
            <h1>Pride and Prejudice</h1>
            <p>By Jane Austen</p>
            <p>It is a truth universally acknowledged, that a single man in possession
            of a good fortune, must be in want of a wife.</p>
        </body></html>
        """
        return response

    monkeypatch.setattr(requests, "get", get)
    dialog.locator("#url-tab").click()
    dialog.locator("#bookUrl").fill("https://example.com/test-book.html")
    dialog.locator("#cleaningLevel").select_option("aggressive")
    import_it(dialog)

    expect(dialog.locator("#bookTitle")).to_have_value(re.compile("Pride and Prejudice"))
    expect(dialog.locator("#bookAuthor")).to_be_visible()
    book = open_in_reader(dialog, "Pride and Prejudice")
    assert ">Pride and Prejudice</h1>" in book.pages.first().content
    expect(dialog.locator("#words-container")).to_contain_text("universally acknowledged")


def test_from_pasted_text(dialog: Page):
    dialog.locator("#paste-tab").click()
    expect(dialog.locator("#pasteContentInput")).to_be_focused()
    dialog.locator("#pasteContentInput").fill(
        "# Test Book\n\nThis is a test book created via paste.\n\nThe end."
    )
    expect(dialog.locator("#pasteContentStatus")).to_contain_text("Text content ready")
    dialog.locator("#pasteFormat").select_option("txt")
    import_it(dialog)

    dialog.locator("#bookTitle").fill("Test Pasted Book")
    dialog.locator("#bookAuthor").fill("Test Author")
    book = open_in_reader(dialog, "Test Pasted Book")
    assert "book created via paste." in book.pages.first().content


def test_from_a_file(dialog: Page, tmp_path):
    file = tmp_path / "book.txt"
    file.write_text("# Test File Import\n\nThis is a test book created via file upload.")
    dialog.locator("#bookFile").set_input_files(file)
    import_it(dialog)

    dialog.locator("#bookTitle").fill("Test File Book")
    dialog.locator("#bookAuthor").press_sequentially("Test Author")
    # The answers to the author search must not be taken for the end of saving.
    suggestions = dialog.locator("#editBookModal .suggestions-content .list-group-item")
    expect(suggestions.first).to_be_visible()
    expect(dialog).to_have_url(re.compile("/library/add$"))
    book = open_in_reader(dialog, "Test File Book")
    assert "book created via file upload." in book.pages.first().content
