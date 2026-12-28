"""The library in the browsers of the phones it is made for: Chromium and WebKit."""

import re
from collections.abc import Iterator
from datetime import timedelta
from urllib.parse import urlparse

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import Browser, BrowserContext, Page, expect

from lexiflux.models import Author, Book, BookImage, BookPage, Language, ReadingLoc
from tests.conftest import USER_PASSWORD
from tests.e2e_playwright.connection import Connection, http_answer
from tests.e2e_playwright.library_page import OFFLINE, LibraryPage, sign_in

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = {"width": 390, "height": 844}
COMPUTER = {"width": 1280, "height": 800}


@pytest.fixture
def context(any_browser: Browser) -> Iterator[BrowserContext]:
    context = any_browser.new_context(viewport=PHONE)
    yield context
    context.close()


@pytest.fixture
def page(context: BrowserContext) -> Page:
    return context.new_page()


@pytest.fixture
def server_url(connection: Connection) -> str:
    return connection.url


@pytest.fixture
def page_errors(page: Page) -> Iterator[list[str]]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield errors
    # WebKit reports so every request that a navigation cuts, though the app handles it.
    errors = [error for error in errors if not error.endswith("due to access control checks.")]
    assert not errors, f"JavaScript errors on the page: {errors}"


def new_book(owner, title: str, author: str, language: str = "English", **fields) -> Book:
    book = Book.objects.create(
        title=title,
        author=Author.objects.get_or_create(name=author)[0],
        language=Language.objects.get(name=language),
        owner=owner,
        **fields,
    )
    for number in range(1, 5):
        content = f"<p>{title} page {number}</p>"
        BookPage.objects.create(book=book, number=number, content=content)
    return book


@pytest.fixture
def books(db_init, approved_user) -> dict[str, Book]:
    books = [
        new_book(approved_user, "Ocean Song", "Ada Bell", toc=[["Chapter I", 1, 0]]),
        new_book(approved_user, "Mirna luka", "Ivo Kern", "Serbian"),
        new_book(approved_user, "Old Harbour", "Ada Bell", archived=True),
    ]
    ReadingLoc.objects.create(
        user=approved_user,
        book=books[0],
        page_number=2,
        word=0,
        last_access=timezone.now() - timedelta(minutes=1),
    )
    return {book.title: book for book in books}


@pytest.fixture
def library(logged_in_page: Page, server_url: str, books) -> LibraryPage:
    return LibraryPage(logged_in_page, server_url).open()


class TestOnline:
    def test_lists_books_and_continues_the_last_one(self, library, books):
        page = library.page
        expect(library.titles()).to_have_text(["Ocean Song", "Mirna luka"])
        expect(library.row("Ocean Song")).to_contain_text("Ada Bell · English · today")
        expect(library.row("Ocean Song")).to_contain_text("50%")
        expect(library.row("Mirna luka")).to_contain_text("Ivo Kern · Serbian · not started")
        card = page.get_by_role("link", name="Continue reading")
        expect(card).to_contain_text("Chapter I, page 2 of 4")

        card.click()
        expect(page).to_have_url(re.compile(rf"/reader\?book-code={books['Ocean Song'].code}$"))

    def test_filters_and_search(self, library):
        page = library.page

        page.get_by_role("button", name="Serbian").click()
        expect(library.titles()).to_have_text(["Mirna luka"])
        page.get_by_role("button", name="Archived").click()
        expect(library.titles()).to_have_text(["Old Harbour"])
        page.get_by_role("button", name="All").click()
        expect(library.titles()).to_have_text(["Ocean Song", "Mirna luka"])

        page.get_by_role("button", name="Search your books").click()
        field = page.get_by_role("searchbox", name="Search your books")
        expect(field).to_be_focused()
        field.fill("KERN")
        expect(library.titles()).to_have_text(["Mirna luka"])
        field.fill("nothing like it")
        expect(page.get_by_text("No books match.")).to_be_visible()

    def test_the_computer_layout_has_the_same_actions(self, library):
        page = library.page
        page.set_viewport_size(COMPUTER)

        expect(page.get_by_role("link", name="Settings")).to_be_visible()
        expect(page.get_by_role("link", name="Add book")).to_be_visible()
        page.get_by_role("searchbox", name="Search your books").fill("ocean")
        expect(library.titles()).to_have_text(["Ocean Song"])
        width = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        assert width <= 0

    def test_everything_is_reached_with_the_keyboard(self, library, any_browser):
        if any_browser.browser_type.name == "webkit":
            pytest.skip("Safari's Tab skips links unless the reader asks for them")
        page = library.page
        page.locator("body").press("Tab")
        names = []
        for _ in range(14):
            focused = page.locator(":focus")
            names.append(focused.get_attribute("aria-label") or focused.inner_text().split("\n")[0])
            assert focused.evaluate("e => getComputedStyle(e).outlineStyle") == "solid"
            page.keyboard.press("Tab")
        assert names == [
            "Search your books",
            "Add",
            "Library",
            "Export words",
            "Settings",
            "About",
            "Continue reading",
            "All",
            "English",
            "Serbian",
            "Archived",
            "Ocean Song",
            "Edit Ocean Song",
            "Mirna luka",
        ]


class TestOffline:
    def test_works_after_one_visit(self, library, books, connection):
        page = library.page
        library.save("Mirna luka")
        library.wait_for_service_worker()
        library.reload_without(connection)

        expect(library.titles()).to_have_text(["Mirna luka", "Ocean Song"])
        expect(library.row("Mirna luka")).to_contain_text("Ivo Kern · Saved")
        link = library.row("Mirna luka").get_by_role("link")
        expect(link).to_have_attribute("href", f"/reader?book-code={books['Mirna luka'].code}")
        expect(library.row("Ocean Song")).to_contain_text("Not saved, needs a connection")
        expect(library.row("Ocean Song").get_by_role("link")).to_have_count(0)
        expect(page.get_by_role("link", name="Continue reading")).to_contain_text("Mirna luka")
        expect(page.get_by_role("link", name="Add")).to_have_count(0)
        expect(page.get_by_role("button", name="Settings")).to_be_disabled()

        page.goto(page.url.replace("/library", "/"))
        expect(page.get_by_text(OFFLINE)).to_be_visible()

    def test_the_connection_comes_and_goes_without_a_reload(self, library):
        page = library.page
        page.context.set_offline(True)
        expect(page.get_by_text(OFFLINE)).to_be_visible()
        page.context.set_offline(False)
        expect(page.get_by_text(OFFLINE)).to_have_count(0)
        expect(library.row("Ocean Song").get_by_role("link")).to_have_count(2)

    def test_the_first_visit_is_enough_for_the_list(self, library, connection):
        library.wait_for_service_worker()
        library.reload_without(connection)
        expect(library.titles()).to_have_text(["Ocean Song", "Mirna luka"])
        expect(library.rows().get_by_role("link")).to_have_count(0)

    def test_a_lost_request_does_not_put_it_off_to_the_next_visit(self, library):
        page = library.page
        library.wait_for_service_worker()
        page.evaluate(
            "navigator.serviceWorker.getRegistration().then((worker) => worker.unregister())"
        )
        page.add_init_script("""
            const register = ServiceWorkerContainer.prototype.register;
            let lost = false;
            ServiceWorkerContainer.prototype.register = function (...asked) {
                if (lost) return register.apply(this, asked);
                lost = true;
                return Promise.reject(new TypeError("Failed to fetch"));
            };
        """)
        page.reload()
        library.wait_for_service_worker()


ASSETS = "/static/lexiflux/app/assets/"


@pytest.mark.parametrize("how", ["dropped", "error 500"])
class TestOneFailedRequest:
    """The connection itself is fine, so nothing else tells the app to try again."""

    @pytest.fixture
    def context(self, any_browser: Browser) -> Iterator[BrowserContext]:
        # The worker would have everything on the device already.
        context = any_browser.new_context(viewport=PHONE, service_workers="block")
        yield context
        context.close()

    @pytest.fixture
    def fail(self, connection, how):
        def fail(path: str) -> None:
            if how == "dropped":
                connection.lose_request("GET", path)
            else:
                answer = http_answer("500 Internal Server Error", "text/plain", b"")
                connection.answer("GET", path, answer)

        return fail

    @pytest.mark.parametrize("path", ["/api/boot", "/api/library", f"{ASSETS}ReaderView"])
    def test_without_a_book_the_reader_still_leads_to_the_library(
        self, logged_in_page: Page, server_url, db_init, fail, path
    ):
        # A part of the app is asked for twice: ahead, and when it is needed.
        for _ in range(2):
            fail(path)
        logged_in_page.goto(f"{server_url}/reader")
        expect(logged_in_page).to_have_url(re.compile("/library$"), timeout=20_000)
        expect(logged_in_page.get_by_text("No books yet.")).to_be_visible(timeout=20_000)

    def test_a_screen_still_opens_and_looks_as_it_should(self, library, fail):
        page = library.page
        for name in ("EditBookView", "EditBookView", "FormScreen", "FormScreen"):
            fail(f"{ASSETS}{name}")
        library.row("Ocean Song").get_by_role("link", name="Edit").click()
        heading = page.get_by_role("heading", name="Edit book")
        expect(heading).to_be_visible(timeout=20_000)
        expect(heading).to_have_css("font-size", "20px")
        expect(page.get_by_label("Title")).to_have_css("height", "48px")

    @pytest.mark.parametrize("path", ["/api/books/", "/api/my-language"])
    def test_a_form_still_fills(self, library, books, server_url, fail, path):
        page = library.page
        fail(path)
        if path == "/api/books/":
            library.row("Ocean Song").get_by_role("link", name="Edit").click()
            expect(page.get_by_label("Title")).to_have_value("Ocean Song", timeout=20_000)
        else:
            page.goto(f"{server_url}/library/my-language")
            expect(page.get_by_label("I speak")).to_have_value("en", timeout=20_000)


def test_no_request_leaves_the_server(context, server_url, approved_user, books):
    book = books["Mirna luka"]
    BookImage.objects.create(book=book, filename="a.png", image_data=b"x", content_type="image/png")
    hosts = set()
    context.on("request", lambda request: hosts.add(urlparse(request.url).netloc))
    sign_in(context, server_url, approved_user)
    library = LibraryPage(context.new_page(), server_url).open()
    library.wait_for_service_worker()
    library.page.evaluate("url => fetch(url)", f"/api/books/{book.code}/text")
    for path in ("add", f"edit/{book.id}", "my-language"):
        library.page.goto(f"{server_url}/library/{path}")
        expect(library.page.get_by_role("button", name="Close")).to_be_visible()
        expect(
            library.page.get_by_role("combobox").or_(library.page.locator("textarea"))
        ).to_be_visible()
    for path in ("language/en", "language/en/article/new", "ai-keys", "anki", "export", "about"):
        library.page.goto(f"{server_url}/settings/{path}")
        expect(library.page.get_by_role("heading", level=1)).to_be_visible()
        library.page.wait_for_load_state("networkidle")
    library.open()
    library.page.reload()
    expect(library.rows()).to_have_count(2)

    assert hosts == {urlparse(server_url).netloc}


class TestReaders:
    def test_another_reader_of_the_device_sees_nothing_of_the_first(
        self, library, server_url, connection
    ):
        library.save("Ocean Song")
        library.wait_for_service_worker()
        other = get_user_model().objects.create_user("other", "other@example.com", USER_PASSWORD)
        other.is_approved = True
        other.language = Language.objects.get(name="English")
        other.save()

        context = library.page.context
        context.clear_cookies()
        sign_in(context, server_url, other)
        connection.cut()
        library.page.reload()
        expect(library.page.get_by_role("button", name="Try again")).to_be_visible()
        expect(library.page.get_by_text("Ocean Song")).to_have_count(0)

        connection.restore()
        library.page.get_by_role("button", name="Try again").click()
        expect(library.page.get_by_text("No books yet.")).to_be_visible()
        expect(library.page.get_by_text("Ocean Song")).to_have_count(0)

    def test_signing_out_and_in_again(self, library, approved_user):
        page = library.page
        library.save("Ocean Song")
        page.get_by_role("button", name="Sign out").click()
        expect(page).to_have_url(re.compile(r"/accounts/login/\?next=%2F$"))

        page.get_by_label("Username").fill(approved_user.username)
        page.locator("input[name=password]").fill(USER_PASSWORD)
        page.locator("button[type=submit], input[type=submit]").first.click()
        expect(page.get_by_role("heading", name="Library")).to_be_visible()
        expect(library.titles()).to_have_text(["Ocean Song", "Mirna luka"])
        expect(library.row("Ocean Song")).not_to_contain_text("Saved")

    def test_an_unapproved_user_is_told_so(self, page: Page, server_url: str, user):
        page.goto(f"{server_url}/library")
        expect(page).to_have_url(re.compile(r"/accounts/login/\?next=%2Flibrary$"))
        page.get_by_label("Username").fill(user.username)
        page.locator("input[name=password]").fill(USER_PASSWORD)
        page.locator("button[type=submit], input[type=submit]").first.click()
        expect(page.get_by_text("Your account is not approved yet.")).to_be_visible()
        expect(page).to_have_url(re.compile(reverse("login")))
