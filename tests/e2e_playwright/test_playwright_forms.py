"""The forms around the books: adding, editing, the reader's language."""

import json
import re
import threading
from collections.abc import Iterator

import pytest
import requests
from django.contrib.auth import get_user_model
from playwright.sync_api import Browser, BrowserContext, Page, expect

from lexiflux.ebook.import_jobs import ImportJobs
from lexiflux.models import Author, Book, BookPage, DevicePlace, Language, LanguagePreferences
from lexiflux.views import import_views
from tests.conftest import USER_PASSWORD, html_response
from tests.e2e_playwright.connection import Connection
from tests.e2e_playwright.device import Device, Spot
from tests.e2e_playwright.library_page import LibraryPage
from tests.e2e_playwright.pages import ReaderPage, until

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = {"width": 390, "height": 844}
STORY = "Marta climbed the lighthouse stairs every evening to look at the sea."
LINK = "https://example.com/keeper"
FIELD = "Or paste a link or text"
WAIT_MS = 20_000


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


@pytest.fixture(autouse=True)
def jobs(monkeypatch) -> ImportJobs:
    jobs = ImportJobs()
    monkeypatch.setattr(import_views, "JOBS", jobs)
    return jobs


class Web:
    """The web page that is imported; closed, it does not answer."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.gate.set()
        self.error: Exception | None = None

    def get(self, *_args, **_kwargs) -> requests.Response:
        assert self.gate.wait(WAIT_MS / 1000)
        if self.error:
            raise self.error
        menu = '<a href="/menu">Menu of the site</a>'
        story = f"<h1>The Keeper</h1><p>{STORY}</p><p>{STORY}</p>"
        title = "<title>The Keeper</title>"
        return html_response(f"<html><head>{title}</head><body>{menu}{story}</body></html>")


@pytest.fixture
def web(monkeypatch) -> Iterator[Web]:
    web = Web()
    monkeypatch.setattr(requests, "get", web.get)
    yield web
    web.gate.set()
    for thread in threading.enumerate():
        if thread.name == "lexiflux-import":
            thread.join(WAIT_MS / 1000)


@pytest.fixture
def library(logged_in_page: Page, server_url: str, db_init) -> LibraryPage:
    return LibraryPage(logged_in_page, server_url).open()


@pytest.fixture
def screen(library: LibraryPage) -> Page:
    page = library.page
    page.get_by_role("link", name="Add").click()
    expect(page.get_by_role("heading", name="Add a book")).to_be_focused()
    return page


def add(page: Page) -> None:
    page.get_by_role("button", name="Add book").click()


def expect_added(page: Page) -> None:
    expect(page.get_by_role("heading", name="Book added")).to_be_visible(timeout=WAIT_MS)
    expect(page.get_by_label("Title")).to_be_visible()


def save_and_open(page: Page, title: str) -> Book:
    page.get_by_role("button", name="Save and open").click()
    expect(page).to_have_url(re.compile("/reader"))
    expect(page.get_by_role("button", name=title)).to_be_visible()
    return Book.objects.last()


class TestAdd:
    def test_a_link(self, screen: Page, web):
        expect(screen.get_by_label("How much of the page to keep")).to_have_count(0)
        screen.get_by_label(FIELD).fill(LINK)
        screen.get_by_label("How much of the page to keep").select_option(
            "Almost everything, with links"
        )
        add(screen)
        expect_added(screen)
        expect(screen.get_by_label("Title")).to_have_value(re.compile("The Keeper"))
        expect(screen.get_by_label("Language")).to_have_value("en")

        book = save_and_open(screen, "The Keeper")
        expect(screen.locator("#words-container")).to_contain_text("lighthouse stairs")
        expect(screen.locator("#words-container")).to_contain_text("Menu of the site")
        assert not book.public

    @pytest.mark.parametrize("kind, shown", [("Plain text", "<i>evening</i>"), ("HTML", "evening")])
    def test_pasted_text(self, screen: Page, kind, shown):
        screen.get_by_label(FIELD).fill(f"<p>{STORY}</p><p>In the <i>evening</i>.</p>")
        screen.get_by_label("The pasted text is").select_option(kind)
        add(screen)
        expect_added(screen)

        screen.get_by_label("Title").fill("Test Pasted Book")
        screen.get_by_label("Author").fill("Test Author")
        book = save_and_open(screen, "Test Pasted Book")
        assert book.author.name == "Test Author"
        expect(screen.locator("#words-container")).to_contain_text(f"In the {shown}.")

    def test_a_file(self, screen: Page, tmp_path):
        Author.objects.create(name="Test Author")
        file = tmp_path / "Tide.txt"
        file.write_text(STORY)
        screen.get_by_label("Choose a file").set_input_files(file)
        expect(screen.get_by_text("Tide.txt")).to_be_visible()
        expect(screen.get_by_label(FIELD)).to_have_count(0)
        add(screen)
        expect_added(screen)

        expect(screen.get_by_label("Title")).to_have_value("Tide")
        author = screen.get_by_label("Author")
        author.fill("")
        author.press_sequentially("Tes")
        screen.get_by_role("list", name="Known authors").get_by_role("button").click()
        expect(author).to_have_value("Test Author")
        expect(author).to_be_focused()
        book = save_and_open(screen, "Tide")
        assert (book.title, book.author.name) == ("Tide", "Test Author")

    def test_a_removed_file_gives_the_text_back(self, screen: Page, tmp_path):
        screen.get_by_label(FIELD).fill(LINK)
        file = tmp_path / "Tide.txt"
        file.write_text(STORY)
        screen.get_by_label("Choose a file").set_input_files(file)
        screen.get_by_role("button", name="Remove the file").click()
        expect(screen.get_by_label(FIELD)).to_have_value(LINK)

    def test_calibre(self, screen: Page, context):
        # Only Chromium can be allowed the clipboard; WebKit is left with the selected text.
        if context.browser.browser_type.name == "chromium":
            context.grant_permissions(["clipboard-read", "clipboard-write"])
        row = screen.get_by_role("button", name="Send books from Calibre")
        expect(row).to_have_attribute("aria-expanded", "false")
        row.click()
        expect(screen.get_by_text("Load plugin from file")).to_be_visible()
        with screen.expect_download() as download:
            screen.get_by_role("link", name="Download the plugin").click()
        assert download.value.suggested_filename == "Lexiflux_Calibre_Plugin.zip"

        expect(screen.get_by_label("Server URL")).to_have_value(re.compile("^http://localhost:"))
        screen.get_by_role("button", name="Make an API token").click()
        token = screen.get_by_label("API token")
        expect(token).to_have_value(re.compile(".{20}"))
        first = token.input_value()
        screen.get_by_role("button", name="Make another API token").click()
        expect(token).not_to_have_value(first)
        screen.get_by_role("button", name="Copy the API token").click()
        expect(screen.get_by_text(re.compile("^API token (copied|selected)"))).to_be_visible()


class TestRefused:
    def test_errors_stand_at_the_field(self, screen: Page, web, tmp_path):
        add(screen)
        field = screen.get_by_label(FIELD)
        expect(screen.get_by_role("alert")).to_have_text("Choose a file, or paste a link or text")
        expect(field).to_be_focused()
        expect(field).to_have_accessible_description("Choose a file, or paste a link or text")

        web.error = requests.ConnectionError("no route")
        field.fill(LINK)
        add(screen)
        expect(screen.get_by_role("alert")).to_have_text(
            "The page could not be loaded: no route", timeout=WAIT_MS
        )
        expect(field).to_have_value(LINK)

        file = tmp_path / "Tide.pdf"
        file.write_text(STORY)
        screen.get_by_label("Choose a file").set_input_files(file)
        expect(screen.get_by_role("alert")).to_have_count(0)
        add(screen)
        expect(screen.get_by_role("alert")).to_have_text("Unsupported file format for Tide.pdf")
        assert not Book.objects.exists()


class TestLongImport:
    @pytest.fixture
    def waiting(self, screen: Page, web) -> Page:
        web.gate.clear()
        screen.get_by_label(FIELD).fill(LINK)
        add(screen)
        expect(screen.get_by_role("status")).to_contain_text(f"Adding {LINK}…")
        expect(screen.get_by_role("button", name="Add book")).to_have_count(0)
        return screen

    def test_the_screen_waits_for_the_end(self, waiting: Page, web):
        waiting.wait_for_timeout(2_500)
        expect(waiting.get_by_role("status")).to_contain_text("Adding")
        web.gate.set()
        expect_added(waiting)

    def test_goes_on_in_the_library(self, waiting: Page, web):
        waiting.get_by_role("link", name="To the library").click()
        expect(waiting.get_by_role("status")).to_contain_text(f"Adding {LINK}…")
        web.gate.set()
        library = LibraryPage(waiting, "")
        expect(library.titles()).to_have_text([re.compile("The Keeper")], timeout=WAIT_MS)
        expect(waiting.get_by_role("status")).to_contain_text("The Keeper is added.")
        waiting.get_by_role("link", name="Check its title and author").click()
        expect_added(waiting)

    def test_goes_on_after_a_reload(self, waiting: Page, web):
        waiting.reload()
        expect(waiting.get_by_role("status")).to_contain_text(f"Adding {LINK}…")
        web.gate.set()
        expect_added(waiting)
        assert Book.objects.count() == 1

    def test_goes_through_a_lost_connection(self, waiting: Page, web, connection):
        connection.cut()
        expect(waiting.get_by_text("It goes on by itself")).to_be_visible(timeout=WAIT_MS)
        web.gate.set()
        connection.restore()
        expect_added(waiting)
        assert Book.objects.count() == 1

    def test_another_tab_does_not_call_a_slow_upload_lost(
        self, screen: Page, web, connection, server_url
    ):
        sending = connection.hold("POST", "/api/import-book/")
        screen.get_by_label(FIELD).fill(LINK)
        add(screen)
        sending.wait_caught()
        other = screen.context.new_page()
        LibraryPage(other, server_url).open()
        other.wait_for_timeout(7_000)
        expect(other.get_by_text("is not added")).to_have_count(0)
        sending.release()
        expect_added(screen)
        assert Book.objects.count() == 1

    def test_another_tab_keeps_its_own_text(self, waiting: Page, web, server_url):
        other = waiting.context.new_page()
        other.goto(f"{server_url}/library/add")
        expect(other.get_by_role("status")).to_contain_text(f"Adding {LINK}…")
        user = waiting.evaluate("fetch('/api/boot').then((r) => r.json()).then((b) => b.user)")
        typed = json.dumps({"text": STORY, "cleaning": "moderate", "format": "txt"})
        other.evaluate(
            "([key, text]) => sessionStorage.setItem(key, text)",
            [f"lexiflux-draft-{user}-add", typed],
        )
        other.reload()
        expect(other.get_by_role("status")).to_contain_text(f"Adding {LINK}…")
        web.gate.set()
        expect_added(waiting)
        expect(other.get_by_label(FIELD)).to_have_value(STORY, timeout=WAIT_MS)
        expect(other.get_by_role("heading", name="Add a book")).to_be_visible()

    @pytest.mark.parametrize("closed", [False, True], ids=["left open", "closed"])
    def test_a_server_restarted_after_the_end_adds_nothing_twice(
        self, waiting: Page, web, connection, server_url, jobs, monkeypatch, closed
    ):
        # "Adding…" is shown earlier; closed before the answer, the app cannot know of the import.
        is_known = "Object.keys(localStorage).some((key) => key.startsWith('lexiflux-import-'))"
        until(waiting, lambda: waiting.evaluate(is_known))
        connection.cut()
        expect(waiting.get_by_text("It goes on by itself")).to_be_visible(timeout=WAIT_MS)
        context = waiting.context
        if closed:
            waiting.close()
        web.gate.set()
        for thread in threading.enumerate():
            if thread.name == "lexiflux-import":
                thread.join(WAIT_MS / 1000)
        monkeypatch.setattr(import_views, "JOBS", ImportJobs())
        connection.restore()
        if closed:
            page = context.new_page()
            LibraryPage(page, server_url).open()
            expect(page.get_by_text("The Keeper is added.")).to_be_visible(timeout=WAIT_MS)
        else:
            expect_added(waiting)
        assert Book.objects.count() == 1

    def test_a_failure_leads_back_to_the_form(self, waiting: Page, web):
        waiting.get_by_role("link", name="To the library").click()
        web.error = requests.ConnectionError("no route")
        web.gate.set()
        expect(waiting.get_by_role("alert")).to_contain_text(
            f"{LINK} is not added. The page could not be loaded: no route", timeout=WAIT_MS
        )
        waiting.get_by_role("link", name="Back to adding it").click()
        expect(waiting.get_by_label(FIELD)).to_have_value(LINK)
        expect(waiting.get_by_role("alert")).to_contain_text("no route")


class TestConnection:
    def test_the_screen_keeps_what_was_typed(self, screen: Page, connection):
        screen.get_by_label(FIELD).fill(STORY)
        screen.context.set_offline(True)
        expect(screen.get_by_text("A book can be added only with one.")).to_be_visible()
        expect(screen.get_by_role("button", name="Add book")).to_be_disabled()
        screen.context.set_offline(False)
        add(screen)
        expect_added(screen)

    def test_opens_without_one(self, library, server_url, connection):
        page = library.page
        library.wait_for_service_worker()
        page.goto(f"{server_url}/library/add")
        page.get_by_label(FIELD).fill(STORY)
        connection.cut()
        page.reload()
        expect(page.get_by_text("A book can be added only with one.")).to_be_visible()
        expect(page.get_by_label(FIELD)).to_have_value(STORY)


def test_closing_leads_back_and_forgets(screen: Page):
    screen.get_by_label(FIELD).fill(STORY)
    screen.get_by_role("button", name="Close").click()
    expect(screen).to_have_url(re.compile(r"/library$"))
    screen.get_by_role("link", name="Add").click()
    expect(screen.get_by_label(FIELD)).to_have_value("")


def settle(page: Page) -> None:
    """SQLite in memory does not let a test write while the server does."""
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(300)


def new_book(owner, title: str, language: str = "en", **fields) -> Book:
    book = Book.objects.create(
        title=title,
        author=Author.objects.get_or_create(name="Ada Bell")[0],
        language=Language.objects.get(google_code=language),
        owner=owner,
        **fields,
    )
    for number in range(1, 4):
        content = f"<p>{title} page {number}</p>"
        BookPage.objects.create(book=book, number=number, content=content)
    return book


class TestEdit:
    @pytest.fixture
    def ocean(self, db_init, approved_user) -> Book:
        return new_book(approved_user, "Ocean Song")

    @pytest.fixture
    def harbour(self, db_init, approved_user) -> Book:
        return new_book(approved_user, "Old Harbour", archived=True)

    @pytest.fixture
    def device(self, context, connection, approved_user, ocean, library) -> Device:
        """Has the book and a place in it."""
        device = Device(context, connection, approved_user, ocean).open()
        assert device.go_to_page(2) == Spot(2, 0)
        device.until(lambda: device.row() is not None, lambda: "the place is not sent")
        device.save()
        return device

    @pytest.fixture
    def screen(self, ocean, harbour, library) -> Page:
        page = library.open().page
        page.get_by_role("link", name="Edit Ocean Song").click()
        expect(page.get_by_role("heading", name="Edit book")).to_be_focused()
        expect(page.get_by_label("Title")).to_have_value("Ocean Song")
        return page

    def test_everything_is_saved_and_shown_at_once(self, screen: Page, ocean):
        expect(screen.get_by_text(ocean.code)).to_be_visible()
        expect(screen.get_by_label("Author")).to_have_value("Ada Bell")
        expect(screen.get_by_label("Language")).to_have_value("en")
        screen.get_by_label("Title").fill("Updated: Ocean Song")
        screen.get_by_label("Author").fill("Mira Sol")
        screen.get_by_label("Language").select_option("Serbian")
        screen.get_by_role("switch", name="Public").check()
        screen.get_by_role("button", name="Save", exact=True).click()

        expect(screen).to_have_url(re.compile(r"/library$"))
        row = LibraryPage(screen, "").row("Updated: Ocean Song")
        expect(row).to_contain_text("Mira Sol · Serbian")
        ocean.refresh_from_db()
        assert (ocean.public, ocean.archived) == (True, False)

    def test_the_links_to_goodreads_follow_the_text(self, screen: Page):
        screen.get_by_label("Title").fill("Salt & Sea")
        link = screen.get_by_role("link", name="Find the title on Goodreads")
        address = "https://www.goodreads.com/search?q="
        expect(link).to_have_attribute("href", f"{address}Salt%20%26%20Sea")
        expect(link).to_have_attribute("target", "_blank")
        link = screen.get_by_role("link", name="Find the author on Goodreads")
        expect(link).to_have_attribute("href", f"{address}Ada%20Bell")

    def test_archive(self, screen: Page):
        screen.get_by_role("switch", name="Archived").check()
        screen.get_by_role("button", name="Save", exact=True).click()
        expect(screen).to_have_url(re.compile(r"/library$"))
        screen.get_by_role("button", name="Archived").click()
        library = LibraryPage(screen, "")
        expect(library.titles()).to_have_text(["Ocean Song", "Old Harbour"])

        screen.get_by_role("link", name="Edit Old Harbour").click()
        screen.get_by_role("switch", name="Archived").uncheck()
        screen.get_by_role("button", name="Save", exact=True).click()
        expect(library.titles()).to_have_text(["Old Harbour"])

    def test_errors_stand_at_their_fields(self, screen: Page, ocean):
        title, author = screen.get_by_label("Title"), screen.get_by_label("Author")
        title.fill(" ")
        author.fill("")
        screen.get_by_role("button", name="Save", exact=True).click()
        expect(title).to_have_accessible_description("Title is required")
        expect(author).to_have_accessible_description("Author is required")
        expect(title).to_be_focused()
        ocean.refresh_from_db()
        assert ocean.title == "Ocean Song"

    def test_the_saved_copy_follows_an_edit(self, device: Device, library, ocean):
        page = device.page
        device.reader.open_menu().get_by_role("link", name="Edit title").click()
        page.get_by_label("Title").fill("Tide Song")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page).to_have_url(re.compile("/reader"))
        expect(page.get_by_role("button", name="Tide Song")).to_be_visible()
        device.expect_at(Spot(2, 0))

        library = LibraryPage(page, device.connection.url).open()
        library.reload_without(device.connection)
        expect(library.row("Tide Song")).to_contain_text("Saved")
        library.book_link("Tide Song").click()
        expect(page.get_by_role("button", name="Tide Song")).to_be_visible()
        device.expect_at(Spot(2, 0))

    def test_a_deleted_book_leaves_the_device_but_its_place_stays(self, device: Device, ocean):
        page = device.page
        place = device.record()
        assert place
        device.reader.open_menu().get_by_role("link", name="Edit title").click()
        page.get_by_role("button", name="Delete book").click()
        keep = page.get_by_role("button", name="Keep it")
        expect(keep).to_be_focused()
        keep.click()
        expect(page.get_by_role("button", name="Delete book")).to_be_focused()
        assert Book.objects.filter(pk=ocean.pk).exists()

        page.get_by_role("button", name="Delete book").click()
        page.get_by_role("button", name="Delete", exact=True).click()
        expect(page).to_have_url(re.compile(r"/library$"))
        expect(page.get_by_text("No books yet.")).to_be_visible()
        assert not Book.objects.filter(pk=ocean.pk).exists()
        assert not DevicePlace.objects.exists()
        assert device.record() == place
        LibraryPage(page, device.connection.url).reload_without(device.connection)
        expect(page.get_by_text("No books yet.")).to_be_visible()

    def test_the_next_book_of_a_series_does_not_open_at_the_deleted_ones_place(
        self, device: Device, server_url, approved_user, ocean
    ):
        page = device.page
        page.goto(f"{server_url}/library/edit/{ocean.id}")
        page.get_by_role("button", name="Delete book").click()
        page.get_by_role("button", name="Delete", exact=True).click()
        expect(page.get_by_text("No books yet.")).to_be_visible()

        settle(page)
        later = new_book(approved_user, "Ocean Song Again")
        library = LibraryPage(page, server_url).open()
        library.book_link("Ocean Song Again").click()
        expect(page.locator("#page-number")).to_have_text("Page 1 of 3")
        assert later.code != ocean.code

    def test_a_lost_answer_to_deleting(self, screen: Page, connection, ocean):
        screen.get_by_role("button", name="Delete book").click()
        connection.lose_answer("DELETE", "/api/books/")
        delete = screen.get_by_role("button", name="Delete", exact=True)
        delete.click()
        expect(screen.get_by_role("alert")).to_contain_text("No answer from the server")
        expect(delete).to_be_enabled(timeout=WAIT_MS)
        delete.click()
        expect(screen).to_have_url(re.compile(r"/library$"))
        expect(LibraryPage(screen, "").rows()).to_have_count(0)

    def test_without_a_connection_nothing_typed_is_lost(self, screen: Page, connection, ocean):
        title, save = screen.get_by_label("Title"), screen.get_by_role("button", name="Save")
        title.fill("Tide Song")
        connection.cut()
        save.click()
        expect(screen.get_by_role("alert")).to_have_text(
            "No answer from the server, so the change may not be saved."
            " What you entered is still here."
        )
        expect(screen.get_by_text("A book can be changed only with one.")).to_be_visible()
        expect(save).to_be_disabled()
        expect(title).to_have_value("Tide Song")
        connection.restore()
        expect(save).to_be_enabled(timeout=WAIT_MS)
        save.click()
        expect(LibraryPage(screen, "").row("Tide Song")).to_be_visible()

    def test_an_expired_login_loses_nothing_typed(self, screen: Page, context, approved_user):
        screen.get_by_label("Title").fill("Tide Song")
        context.clear_cookies(name="sessionid")
        screen.get_by_role("button", name="Save", exact=True).click()
        expect(screen).to_have_url(re.compile(r"/accounts/login/\?next="))
        screen.get_by_label("Username").fill(approved_user.username)
        screen.locator("input[name=password]").fill(USER_PASSWORD)
        screen.locator("button[type=submit], input[type=submit]").first.click()
        expect(screen.get_by_label("Title")).to_have_value("Tide Song")
        screen.get_by_role("button", name="Save", exact=True).click()
        expect(LibraryPage(screen, "").row("Tide Song")).to_be_visible()

    def test_an_untouched_form_hides_nothing_newer(self, screen: Page, ocean):
        screen.get_by_label("Author").fill("Mira Sol")
        # Loaded anew, as by a link to the settings: the screen is not closed.
        screen.reload()
        expect(screen.get_by_label("Author")).to_have_value("Mira Sol")
        settle(screen)
        Book.objects.filter(pk=ocean.pk).update(title="Tide Song", archived=True)
        screen.reload()
        expect(screen.get_by_label("Title")).to_have_value("Tide Song")
        expect(screen.get_by_role("switch", name="Archived")).to_be_checked()
        expect(screen.get_by_label("Author")).to_have_value("Mira Sol")

    def test_a_late_answer_leaves_the_reader_where_they_are(self, device: Device, connection):
        page = device.page
        device.reader.open_menu().get_by_role("link", name="Edit title").click()
        page.get_by_label("Title").fill("Tide Song")
        saving = connection.hold("PUT", "/api/books/")
        page.get_by_role("button", name="Save", exact=True).click()
        saving.wait_caught()
        page.get_by_role("button", name="Close").click()
        expect(page.get_by_role("button", name="Ocean Song")).to_be_visible()
        saving.release()
        expect(page.get_by_role("button", name="Tide Song")).to_be_visible()
        page.wait_for_timeout(500)
        expect(page).to_have_url(re.compile("/reader"))

    def test_a_late_answer_to_deleting_leaves_the_reader_where_they_are(
        self, screen: Page, connection
    ):
        screen.get_by_role("button", name="Delete book").click()
        deleting = connection.hold("DELETE", "/api/books/")
        screen.get_by_role("button", name="Delete", exact=True).click()
        deleting.wait_caught()
        screen.get_by_role("button", name="Close").click()
        library = LibraryPage(screen, "")
        expect(library.row("Ocean Song")).to_be_visible()
        screen.get_by_role("link", name="Add").click()
        deleting.release()
        screen.wait_for_timeout(1_000)
        expect(screen.get_by_role("heading", name="Add a book")).to_be_visible()

    def test_closing_changes_nothing(self, screen: Page, ocean):
        screen.get_by_label("Title").fill("Tide Song")
        screen.get_by_role("button", name="Close").click()
        expect(LibraryPage(screen, "").row("Ocean Song")).to_be_visible()
        screen.get_by_role("link", name="Edit Ocean Song").click()
        expect(screen.get_by_label("Title")).to_have_value("Ocean Song")

    def test_another_readers_public_book(self, library, server_url, db_init):
        other = get_user_model().objects.create_user("other", "other@example.com", USER_PASSWORD)
        book = new_book(other, "Mirna luka", public=True)
        page = library.page
        page.goto(f"{server_url}/library/edit/{book.id}")
        expect(page.get_by_label("Title")).to_have_value("Mirna luka")
        expect(page.get_by_role("switch")).to_have_count(0)
        expect(page.get_by_role("button", name="Delete book")).to_have_count(0)

    def test_a_book_that_is_not_there(self, library, server_url):
        page = library.page
        page.goto(f"{server_url}/library/edit/999")
        expect(page.get_by_role("alert")).to_contain_text("There is no such book")
        page.get_by_role("link", name="Back to the library").click()
        expect(page).to_have_url(re.compile(r"/library$"))


class TestMyLanguage:
    def test_from_signing_up_to_the_first_translation_settings(
        self, page: Page, server_url, db_init
    ):
        page.goto(f"{server_url}/accounts/signup/")
        page.locator("input[name=username]").fill("newcomer")
        page.locator("input[name=email]").fill("newcomer@example.com")
        page.locator("input[name=password1]").fill("ocean-song-7")
        page.locator("input[name=password2]").fill("ocean-song-7")
        page.locator("button[type=submit], input[type=submit]").first.click()
        expect(page).to_have_url(re.compile("/accounts/login/"))
        user = get_user_model().objects.get(username="newcomer")
        user.is_approved = True
        user.save()
        page.goto(f"{server_url}/library")
        page.get_by_label("Username").fill("newcomer")
        page.locator("input[name=password]").fill("ocean-song-7")
        page.locator("button[type=submit], input[type=submit]").first.click()

        page.get_by_role("link", name="Choose your language").click()
        expect(page.get_by_text("Welcome to Lexiflux!")).to_be_visible()
        expect(page.get_by_role("switch")).to_have_count(0)
        page.get_by_role("button", name="Save").click()
        expect(page.get_by_label("I speak")).to_have_accessible_description("Choose your language")
        page.get_by_label("I speak").select_option("Russian")
        page.get_by_role("button", name="Save").click()
        expect(page).to_have_url(re.compile(r"/library$"))
        expect(page.get_by_text("No books yet.")).to_be_visible()
        expect(page.get_by_role("link", name="Choose your language")).to_have_count(0)

        page.get_by_role("link", name="Add").click()
        page.get_by_label(FIELD).fill(STORY)
        add(page)
        expect_added(page)
        page.get_by_label("Title").fill("Tide")
        page.get_by_label("Language").select_option("Serbian")
        save_and_open(page, "Tide")
        page.locator("#words-container span.word", has_text="Marta").first.click()
        expect(page.get_by_role("button", name="Article", exact=True)).to_be_visible()
        translation = ReaderPage(page, server_url).inline_translation()
        expect(translation).to_have_text("Translation of Marta")
        settle(page)
        serbian = LanguagePreferences.objects.get(user=user, language="sr")
        assert serbian.user_language_id == "ru"

    @pytest.mark.parametrize("everywhere", [False, True])
    def test_a_later_change(self, library, server_url, approved_user, everywhere):
        french = Language.objects.get(google_code="fr")
        LanguagePreferences.get_or_create_language_preferences(approved_user, french)
        page = library.page
        page.goto(f"{server_url}/library/my-language")
        expect(page.get_by_label("I speak")).to_have_value("en")
        page.get_by_label("I speak").select_option("Spanish")
        if everywhere:
            page.get_by_role("switch", name="Translate all my books to it").check()
        page.get_by_role("button", name="Save").click()

        expect(page).to_have_url(re.compile(r"/library$"))
        approved_user.refresh_from_db()
        assert approved_user.language_id == "es"
        preferences = LanguagePreferences.objects.get(user=approved_user, language="fr")
        assert preferences.user_language_id == ("es" if everywhere else "en")

    def test_a_late_answer_leaves_the_reader_where_they_are(self, library, server_url, connection):
        page = library.page
        page.goto(f"{server_url}/library/my-language")
        page.get_by_label("I speak").select_option("Spanish")
        saving = connection.hold("PUT", "/api/my-language")
        page.get_by_role("button", name="Save").click()
        saving.wait_caught()
        page.get_by_role("button", name="Close").click()
        page.get_by_role("link", name="Add").click()
        saving.release()
        page.wait_for_timeout(1_000)
        expect(page.get_by_role("heading", name="Add a book")).to_be_visible()

    def test_an_expired_login_loses_no_choice(self, library, server_url, approved_user):
        page = library.page
        page.goto(f"{server_url}/library/my-language")
        page.get_by_label("I speak").select_option("Spanish")
        page.get_by_role("switch", name="Translate all my books to it").check()
        page.context.clear_cookies(name="sessionid")
        page.get_by_role("button", name="Save").click()
        page.get_by_label("Username").fill(approved_user.username)
        page.locator("input[name=password]").fill(USER_PASSWORD)
        page.locator("button[type=submit], input[type=submit]").first.click()
        expect(page.get_by_label("I speak")).to_have_value("es")
        expect(page.get_by_role("switch", name="Translate all my books to it")).to_be_checked()

    def test_offline_no_translation_into_the_former_language(
        self, library, server_url, approved_user, connection
    ):
        page = library.page
        library.wait_for_service_worker()
        new_book(approved_user, "Ocean Song")

        def speak_spanish(everywhere: bool) -> None:
            page.goto(f"{server_url}/library/my-language")
            expect(page.get_by_label("I speak")).to_be_visible()
            page.get_by_label("I speak").select_option("Spanish")
            page.get_by_role("switch", name="Translate all my books to it").set_checked(everywhere)
            page.get_by_role("button", name="Save").click()
            expect(page).to_have_url(re.compile(r"/library$"))

        library.open().save("Ocean Song")
        speak_spanish(everywhere=False)
        library.book_link("Ocean Song").click()
        reader = ReaderPage(page, server_url)
        reader.click_word("page")
        expect(reader.inline_translation()).to_have_text("Translation of page")
        connection.cut()
        page.reload()
        reader.click_word("page")
        expect(reader.inline_translation()).to_have_text("Translation of page")

        connection.restore()
        speak_spanish(everywhere=True)
        library.book_link("Ocean Song").click()
        reader.expect_text()
        connection.cut()
        page.reload()
        reader.click_word("page")
        expect(reader.inline_translation()).to_have_text("Needs a connection")

    def test_without_a_connection(self, library, server_url, connection):
        page = library.page
        library.wait_for_service_worker()
        page.goto(f"{server_url}/library/my-language")
        page.get_by_label("I speak").select_option("Spanish")
        page.context.set_offline(True)
        expect(page.get_by_text("The language can be changed only with one.")).to_be_visible()
        expect(page.get_by_role("button", name="Save")).to_be_disabled()
        expect(page.get_by_label("I speak")).to_have_value("es")
        page.context.set_offline(False)
        expect(page.get_by_role("button", name="Save")).to_be_enabled()
