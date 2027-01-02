"""The reader in the browsers of the phones it is made for: Chromium and WebKit."""

import re
import struct
import zlib
from collections.abc import Iterator
from urllib.parse import urlparse

import pytest
from django.utils import timezone
from playwright.sync_api import Browser, BrowserContext, Page, Request, Route, expect

from lexiflux.models import Book, BookImage, BookPage, DevicePlace, Language
from tests.e2e_playwright.conftest import long_page_text
from tests.e2e_playwright.connection import Connection
from tests.e2e_playwright.library_page import LibraryPage
from tests.e2e_playwright.pages import ReaderPage, until

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = {"width": 390, "height": 844}
COMPUTER = {"width": 1280, "height": 800}
CODE = "the-reader-book"
OFFLINE = "No connection."
# Longer than the pause between two attempts to reach the server.
BACK_MS = 20_000

TOP_WORD = """() => {
  const area = document.getElementById('book-page-scroller').getBoundingClientRect();
  const word = [...document.querySelectorAll('#words-container .word')]
    .find(item => item.getBoundingClientRect().top >= area.top - 1);
  return word ? word.id : null;
}"""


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


def picture() -> bytes:
    """A grey PNG, 40 by 30."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", 40, 30, 8, 0, 0, 0, 0)
    pixels = zlib.compress((b"\0" + b"\x80" * 40) * 30)
    parts = chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + parts


@pytest.fixture
def book(db_init, approved_user, author) -> Book:
    book = Book.objects.create(
        title="The Long Way",
        author=author,
        language=Language.objects.get(name="English"),
        code=CODE,
        owner=approved_user,
        toc=[["Chapter I", 1, 0], ["Chapter II", 3, 60]],
        anchor_map={"target.html": {"page": 2, "item_id": "1", "item_name": "target.html"}},
    )
    pages = {
        1: long_page_text(1, {3: '<a href="target.html">golink</a>'}),
        2: long_page_text(2),
        3: long_page_text(3),
        4: '<p>before <img src="map.png" alt="A map"> <object>lost words</object> after</p>'
        '<p><img src="https://example.com/spy.png" alt="Spy"></p>',
    }
    for number, content in pages.items():
        BookPage.objects.create(book=book, number=number, content=content)
    BookImage.objects.create(
        book=book, filename="map.png", image_data=picture(), content_type="image/png"
    )
    return book


@pytest.fixture
def reader(logged_in_page: Page, server_url: str, book) -> ReaderPage:
    return ReaderPage(logged_in_page, server_url).open(CODE)


def scroll(reader: ReaderPage, pixels: int) -> str:
    """Scrolls like the reader does and gives the top word."""
    reader.scroller.hover()
    reader.page.mouse.wheel(0, pixels)
    reader.page.wait_for_function("() => document.querySelector('#book-page-scroller').scrollTop")
    reader.page.wait_for_timeout(600)
    return reader.page.evaluate(TOP_WORD)


def expect_top(reader: ReaderPage, word: str) -> None:
    reader.page.wait_for_function(f"(word) => ({TOP_WORD})() === word", arg=word)


def expect_in_top_line(reader: ReaderPage, word: str) -> None:
    """Another font puts other words before it in its line."""
    reader.page.wait_for_function(
        """(word) => {
          const area = document.getElementById('book-page-scroller').getBoundingClientRect();
          const element = document.getElementById(word);
          if (!element) return false;
          const { top, height } = element.getBoundingClientRect();
          return top >= area.top - 1 && top < area.top + 2 * height;
        }""",
        arg=word,
    )


def save_on_device(reader: ReaderPage) -> None:
    menu = reader.open_menu()
    expect(menu).to_contain_text("Text saved")
    menu.get_by_role("button", name="Close menu").click()
    LibraryPage(reader.page, reader.server_url).wait_for_service_worker()


def go_offline(reader: ReaderPage, connection: Connection) -> None:
    connection.cut()
    reader.page.reload()
    reader.expect_text()
    expect(reader.page.get_by_text(OFFLINE)).to_be_visible()


def another_device_stopped(user, book: Book, **fields) -> DevicePlace:
    history = [{"page": 3, "word": 90, "scroll": 0}]
    return DevicePlace.objects.create(
        user=user,
        book=book,
        device="0d6f6d0e-9b6e-4a83-8b7c-1f7f4f0c2a11",
        move="6f3a4c5e-2f0b-4c56-9a4d-0f6f1f7f4b22",
        seq=1,
        **{
            "device_name": "Phone",
            "page": 3,
            "word": 90,
            "scroll": 0,
            "history": history,
            "current": 0,
            **fields,
        },
    )


class TestReading:
    def test_turning_and_scrolling_then_the_same_word_after_reopening(self, reader, context):
        page = reader.page
        page.get_by_role("button", name="Next page").click()
        screen = page.evaluate(TOP_WORD)
        assert screen != "word-0"
        page.keyboard.press("ArrowRight")
        page.wait_for_function(f"(word) => ({TOP_WORD})() !== word", arg=screen)
        page.keyboard.press("ArrowLeft")
        expect_top(reader, screen)
        while reader.page_number() == 1:
            page.get_by_role("button", name="Next page").click()
            page.wait_for_timeout(150)
        top = scroll(reader, 500)
        assert top != "word-0"

        page.close()
        again = ReaderPage(context.new_page(), reader.server_url).open(CODE)

        again.expect_page(2)
        expect_top(again, top)
        place = DevicePlace.objects.get()
        assert (place.page, f"word-{place.word}") == (2, top)

    def test_contents_and_the_page_field(self, reader):
        reader.open_menu().get_by_role("button", name="Chapter II").click()
        reader.expect_page(3)
        expect_top(reader, "word-60")
        expect(reader.page.locator("header")).to_contain_text("Chapter II")

        page = reader.page
        page.get_by_role("button", name="Go to page").click()
        field = page.get_by_label("Go to page, 1 to 4")
        expect(field).to_be_focused()
        field.fill("2")
        field.press("Enter")
        reader.expect_page(2)

    def test_search_leads_to_the_page(self, reader):
        page = reader.page
        page.get_by_role("button", name="Search in book").click()
        page.get_by_role("searchbox").fill("p3w250")
        result = page.get_by_role("list", name="Results").get_by_role("button")
        expect(result).to_have_count(1)
        expect(result.locator("mark")).to_have_text("p3w250")
        result.click()
        reader.expect_page(3)

    def test_without_a_book_the_last_one_opens(self, reader):
        scroll(reader, 500)
        reader.page.goto(f"{reader.server_url}/reader")
        reader.expect_text()
        expect(reader.page).to_have_url(re.compile(rf"/reader\?book-code={CODE}$"))

    def test_an_unknown_book_leads_to_the_library(self, reader):
        reader.page.goto(f"{reader.server_url}/reader?book-code=no-such-book")
        expect(reader.page.get_by_role("heading", name="Library")).to_be_visible()

    def test_font_and_size_are_kept_and_do_not_move_the_text(self, reader):
        page = reader.page
        top = scroll(reader, 500)
        menu = reader.open_menu()
        for _ in range(3):
            menu.get_by_role("button", name="Larger text").click()
        with page.expect_response(lambda answer: "reader-settings" in answer.url):
            menu.get_by_label("Font").select_option(label="Monospace")
        menu.get_by_role("button", name="Close menu").click()

        text = page.locator("#words-container")
        expect(text).to_have_css("font-size", "22px")
        expect(text).to_have_css("font-family", "monospace")
        expect_in_top_line(reader, top)
        assert f"word-{DevicePlace.objects.get().word}" == top
        page.reload()
        expect(text).to_have_css("font-size", "22px")
        expect_in_top_line(reader, top)

    def test_words_removed_with_their_markup_leave_no_hole(self, reader):
        reader.go_to_page(4)
        page = reader.page
        ids = page.eval_on_selector_all(".word", "words => words.map(word => word.id)")
        assert ids == ["word-0", "word-3"]

        reader.click_word("before")
        reader.click_word("after")

        expect(reader.popup).to_have_count(1)
        expect(reader.popup.locator(".original-text .word")).to_have_count(2)


# The app's request for the places of all devices is answered late.
SLOW_PLACES = """(() => {
  const ask = window.fetch;
  window.fetch = (url, init) => {
    const late = String(url).startsWith('/api/places/') && (init?.method ?? 'GET') === 'GET';
    const wait = late ? new Promise((resolve) => setTimeout(resolve, 900)) : Promise.resolve();
    return wait.then(() => ask(url, init));
  };
})()"""

PICTURE_ROWS = """() => {
  const area = document.getElementById('book-page-scroller').getBoundingClientRect();
  const picture = document.querySelector('#words-container img').getBoundingClientRect();
  const top = Math.max(area.top, picture.top) - picture.top;
  const bottom = Math.min(area.bottom, picture.bottom) - picture.top;
  return top < bottom ? [Math.round(top), Math.round(bottom)] : null;
}"""


def go_to_page_now(page: Page, number: int) -> None:
    page.get_by_role("button", name="Book menu").click()
    field = page.get_by_role("textbox", name="Go to page")
    field.fill(str(number))
    field.press("Enter")


def click_first_chapter(page: Page) -> None:
    page.get_by_role("button", name="Book menu").click()
    page.get_by_role("button", name="Chapter I", exact=False).first.click()


def turn_the_wheel(page: Page) -> None:
    page.locator("#book-page-scroller").hover()
    page.mouse.wheel(0, 300)


class TestOpening:
    @pytest.fixture
    def stored(self, reader) -> tuple[int, int]:
        reader.go_to_page(3)
        scroll(reader, 500)
        save_on_device(reader)
        place = DevicePlace.objects.get()
        assert place.page == 3
        assert place.word > 0
        return place.page, place.word

    @pytest.fixture
    def opening(self, reader, stored, context) -> Page:
        """The app opened anew: the book is known, its place is not."""
        reader.page.close()
        page = context.new_page()
        page.add_init_script(SLOW_PLACES)
        page.goto(f"{reader.server_url}/reader?book-code={CODE}")
        expect(page.get_by_role("button", name="Book menu")).to_be_enabled()
        expect(page.locator(".word")).to_have_count(0)
        return page

    @pytest.mark.parametrize(
        "move",
        [
            lambda page: page.get_by_role("button", name="Next page").click(),
            lambda page: page.get_by_role("button", name="Previous page").click(),
            lambda page: page.keyboard.press("ArrowRight"),
            lambda page: page.keyboard.press("PageUp"),
            lambda page: page.keyboard.press("Space"),
            turn_the_wheel,
        ],
        ids=["next", "previous", "arrow", "page-up", "space", "wheel"],
    )
    def test_a_move_before_the_place_is_shown_is_none(self, reader, stored, opening, move):
        move(opening)
        again = ReaderPage(opening, reader.server_url)
        again.expect_page(stored[0])
        expect_top(again, f"word-{stored[1]}")
        opening.wait_for_timeout(600)
        place = DevicePlace.objects.get()
        assert (place.page, place.word) == stored
        opening.reload()
        again.expect_page(stored[0])
        expect_top(again, f"word-{stored[1]}")

    @pytest.mark.parametrize(
        ("jump", "number"),
        [(lambda page: go_to_page_now(page, 2), 2), (click_first_chapter, 1)],
        ids=["page", "contents"],
    )
    def test_a_jump_leaves_from_the_opened_place(self, reader, stored, opening, jump, number):
        jump(opening)
        again = ReaderPage(opening, reader.server_url)
        again.expect_page(number)
        again.open_menu().get_by_role("button", name="Back").click()
        again.expect_page(stored[0])
        expect_top(again, f"word-{stored[1]}")


# Not a Playwright route: WebKit passes the requests of a service worker by it.
HALF_SAVED = """(() => {
  const ask = window.fetch;
  window.failingPage = 40;
  window.fetch = (url, init) => {
    if (window.healed) return ask(url, init);
    if (/\\/text\\?from=26&/.test(url)) {
      window.halfSaved = true;
      return Promise.reject(new TypeError('cut'));
    }
    const page = /book-page-number=(\\d+)/.exec(url);
    if (page && Number(page[1]) === window.failingPage)
      return Promise.resolve(new Response('', { status: 500 }));
    return ask(url, init);
  };
})()"""


class TestOpenedPageMissing:
    """The book is on the device only up to page 25, and the page to open is 40."""

    @pytest.fixture
    def half_saved(self, logged_in_page, server_url, book) -> ReaderPage:
        for number in range(5, 41):
            BookPage.objects.create(book=book, number=number, content=long_page_text(number))
        page = logged_in_page
        page.add_init_script(HALF_SAVED)
        reader = ReaderPage(page, server_url).open(CODE)
        # The second part is asked for once the first is stored.
        page.wait_for_function("() => window.halfSaved")
        page.evaluate("window.failingPage = null")
        reader.go_to_page(40)
        scroll(reader, 500)
        LibraryPage(page, server_url).wait_for_service_worker()
        return reader

    @pytest.mark.parametrize("trouble", ["offline", "server-error"])
    def test_another_page_can_be_opened(self, half_saved, connection, trouble):
        reader, page = half_saved, half_saved.page
        top = f"word-{DevicePlace.objects.get().word}"
        assert top != "word-0"
        if trouble == "offline":
            connection.cut()
        page.reload()
        expect(page.get_by_role("status").filter(has_text="Page 40")).to_be_visible()

        page.get_by_role("button", name="Next page").click()
        go_to_page_now(page, 5)
        reader.expect_page(5)
        reader.expect_text()

        page.evaluate("window.healed = true")
        if trouble == "offline":
            connection.restore()
            expect(page.get_by_text(OFFLINE)).to_have_count(0, timeout=BACK_MS)
        reader.open_menu().get_by_role("button", name="Back").click()
        reader.expect_page(40)
        expect_top(reader, top)

    def test_an_address_left_for_another_page_is_not_repeated(self, half_saved, server_url):
        reader, page = half_saved, half_saved.page
        page.goto(f"{server_url}/reader?book-code={CODE}&book-page-number=40")
        expect(page.get_by_role("status").filter(has_text="Page 40")).to_be_visible()
        go_to_page_now(page, 5)
        reader.expect_page(5)
        page.reload()
        reader.expect_page(5)


def test_previous_reaches_the_top_past_tall_lines(logged_in_page, server_url, book):
    page = logged_in_page
    heading = '<h1 style="font-size:90px">Tall words of a heading</h1><p>and some text</p>'
    BookPage.objects.create(book=book, number=5, content=heading * 4)
    page.set_viewport_size({"width": 390, "height": 260})
    reader = ReaderPage(page, server_url).open(CODE, page=5)
    scroll(reader, 100_000)
    position = "() => document.querySelector('#book-page-scroller').scrollTop"
    before = page.evaluate(position)
    while before > 0:
        page.get_by_role("button", name="Previous page").click()
        now = page.evaluate(position)
        assert now < before
        before = now


class TestPictures:
    def test_stay_after_a_jump_within_the_page(self, reader):
        page = reader.page
        loaded = "() => document.querySelector('img[alt=\"A map\"]').naturalWidth === 40"
        reader.go_to_page(4)
        page.wait_for_function(loaded)
        go_to_page_now(page, 4)
        expect(page.get_by_role("dialog")).to_have_count(0)
        page.wait_for_timeout(300)
        page.wait_for_function(loaded)

    @pytest.mark.parametrize("style", ["width:300px;height:400px", "width:300px;height:1500px"])
    def test_next_shows_every_part_of_one(self, logged_in_page, server_url, book, style):
        page = logged_in_page
        lines = "".join(f"<p>line{number}</p>" for number in range(14))
        content = f'{lines}<p><img src="map.png" alt="A map" style="{style}"></p>'
        BookPage.objects.create(book=book, number=5, content=content + long_page_text(5))
        height = int(style.rsplit(":", 1)[1].removesuffix("px"))
        reader = ReaderPage(page, server_url)
        # Every way the bottom edge can cut the lines and the picture.
        for screen in range(760, 850, 6):
            page.set_viewport_size({"width": 390, "height": screen})
            reader.open(CODE, page=5)
            page.wait_for_function("() => document.querySelector('.word + img, img').naturalWidth")
            seen: set[int] = set()
            for _ in range(5):
                rows = page.evaluate(PICTURE_ROWS)
                seen.update(range(*rows) if rows else [])
                page.get_by_role("button", name="Next page").click()
            assert len(seen) == height, f"{height - len(seen)} px never seen at height {screen}"


class TestHostileBooks:
    def test_a_book_stays_inside_the_text_area(self, logged_in_page, server_url, book):
        cover = '<div style="position:fixed;inset:0;z-index:99999;background:#fff">Session expired</div>'
        BookPage.objects.create(book=book, number=5, content=cover + long_page_text(5))
        page = logged_in_page
        ReaderPage(page, server_url).open(CODE, page=5)
        covered = page.evaluate(
            """() => [...document.querySelectorAll('header button, header a, nav button')]
              .filter((control) => {
                const { x, y, width, height } = control.getBoundingClientRect();
                return document.elementFromPoint(x + width / 2, y + height / 2)
                  .closest('#words-container');
              }).length"""
        )
        assert covered == 0

    @pytest.mark.parametrize("target", ["img[usemap]", "a"])
    def test_a_link_to_another_site_opens_beside_the_app(
        self, logged_in_page, server_url, book, context, target
    ):
        content = (
            '<p><map name="m"><area shape="rect" coords="0,0,90,90" href="https://example.com/a">'
            '</map><img usemap="#m" src="map.png" style="width:100px;height:100px"></p>'
            '<p><a href="https://example.com/b">another site</a></p>'
        )
        BookPage.objects.create(book=book, number=5, content=content + long_page_text(5))
        context.route(
            re.compile("^https?://example.com/"),
            lambda route: route.fulfill(body="another site", content_type="text/html"),
        )
        page = logged_in_page
        ReaderPage(page, server_url).open(CODE, page=5)
        expect(page).to_have_url(re.compile(rf"book-code={CODE}$"))
        page.wait_for_function("() => document.querySelector('img[usemap]').naturalWidth")
        with context.expect_page() as opened:
            page.locator(f"#words-container {target}").click(position={"x": 20, "y": 10})
        assert urlparse(opened.value.url).netloc == "example.com"
        expect(page).to_have_url(re.compile(rf"book-code={CODE}$"))


class TestMenus:
    @pytest.mark.parametrize("name", ["Book menu", "Search in book"])
    def test_the_focus_stays_inside_and_goes_back(self, reader, name):
        page = reader.page
        button = page.get_by_role("button", name=name)
        button.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        inside = "() => document.activeElement.closest('[role=dialog]') !== null"
        controls = set()
        for key in ["Tab"] * 30 + ["Shift+Tab"] * 30:
            page.keyboard.press(key)
            assert page.evaluate(inside)
            controls.add(page.evaluate("() => document.activeElement.outerHTML"))
        assert len(controls) > 2
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(button).to_be_focused()


class TestClosedPopup:
    @pytest.mark.parametrize("size", [PHONE, COMPUTER], ids=["phone", "computer"])
    def test_leaves_the_article_and_its_questions(self, reader, fake_stream, size):
        page = reader.page
        page.set_viewport_size(size)
        reader.open_article("p1w20")
        expect(reader.panel(1)).to_have_text("Article about p1w20")
        field = page.locator("#lexical-chat-1 .follow-up-field")
        field.fill("half a question")

        reader.popup.click()

        expect(reader.popup).to_have_count(0)
        expect(reader.panel(1)).to_be_visible()
        expect(field).to_have_value("half a question")
        reader.article_button("In depth").click()
        expect(reader.panel(2)).to_have_text("Article about p1w20")
        expect(page.get_by_role("heading", name="p1w20")).to_be_visible()
        assert [request.word for request in fake_stream.requests] == ["p1w20", "p1w20"]


def test_a_text_that_changed_is_shown_before_the_next_lookup(reader, book, context, fake_stream):
    page = reader.page
    scroll(reader, 60)
    save_on_device(reader)
    place = DevicePlace.objects.get()
    old = Book.objects.get(pk=book.pk).current_text_hash()
    BookPage.objects.filter(book=book, number=1).delete()
    BookPage.objects.create(book=book, number=1, content="<p>quite new</p>" + long_page_text(1))
    # Another window of the app gets the new text.
    other = context.new_page()
    LibraryPage(other, reader.server_url).open()
    version = """async () => {
      const db = await new Promise((resolve) => {
        const asked = indexedDB.open('lexiflux-books');
        asked.onsuccess = () => resolve(asked.result);
      });
      const books = await new Promise((resolve) => {
        const all = db.transaction('books').objectStore('books').getAll();
        all.onsuccess = () => resolve(all.result);
      });
      db.close();
      return books[0].text.version;
    }"""
    for _ in range(50):
        if not other.evaluate(version).endswith(old):
            break
        other.wait_for_timeout(100)
    assert not other.evaluate(version).endswith(old)
    other.close()
    asked: list[str] = []
    page.on("request", lambda request: asked.append(urlparse(request.url).path))

    reader.click_word("p1w20")

    expect(reader.word("quite")).to_be_attached()
    page.wait_for_timeout(500)
    assert "/translate" not in asked
    after = DevicePlace.objects.get()
    assert (after.page, after.word, after.seq) == (place.page, place.word, place.seq)
    reader.click_word("p1w20")
    expect(reader.inline_translation()).to_have_text("Translation of p1w20")


class TestRequests:
    def test_a_tapped_word_asks_for_its_translation_only(self, reader, fake_stream):
        page = reader.page
        page.wait_for_timeout(1_000)
        asked: list[str] = []
        page.on("request", lambda request: asked.append(urlparse(request.url).path))

        reader.click_word("p1w20")

        expect(reader.inline_translation()).to_have_text("Translation of p1w20")
        page.wait_for_timeout(500)
        assert asked == ["/translate"]

    def test_the_article_buttons_stay_in_place_when_the_translation_arrives(self, reader):
        held: list[Route] = []
        reader.page.route("**/translate?*", lambda route: held.append(route))
        reader.click_word("p1w20")
        button = reader.article_button("Article")
        expect(button).to_be_visible()
        until(reader.page, lambda: held)
        before = button.bounding_box()
        held[0].continue_()
        expect(reader.inline_translation()).to_contain_text("Translation of")
        expect(reader.page.get_by_role("button", name="Play recording").first).to_be_visible()
        assert button.bounding_box() == before

    def test_chat_asks_for_no_article(self, reader, fake_stream):
        reader.open_article("p1w20")
        expect(reader.panel(1)).to_have_text("Article about p1w20")
        reader.chat_button().click()
        reader.click_word("p1w25")
        expect(reader.inline_translation()).to_contain_text("Translation of")
        reader.page.wait_for_timeout(500)
        assert [request.word for request in fake_stream.requests] == ["p1w20"]

    def test_nothing_is_asked_from_another_host(self, reader, context, fake_stream):
        requests: list[Request] = []
        context.on("request", lambda request: requests.append(request))
        reader.page.reload()
        reader.expect_text()
        reader.open_article("p1w20")
        expect(reader.panel(1)).to_have_text("Article about p1w20")
        reader.page.get_by_role("button", name="Close panel").click()
        reader.popup.click()
        reader.go_to_page(4)
        loaded = "() => document.querySelector('img[alt=\"A map\"]').naturalWidth === 40"
        reader.page.wait_for_function(loaded)

        # Chromium tells of the requests that the page's policy stops, too.
        sent = [request.url for request in requests if request.failure != "csp"]
        hosts = {urlparse(url).netloc for url in sent if not url.startswith("blob:")}
        assert hosts == {urlparse(reader.server_url).netloc}

    def test_a_book_runs_no_script(self, reader):
        page = reader.page
        ran = page.evaluate(
            """async () => {
              const box = document.getElementById('words-container');
              box.insertAdjacentHTML('beforeend', '<img src="x" onerror="window.ran = 1">');
              const script = document.createElement('script');
              script.textContent = 'window.ran = 2';
              box.append(script);
              await new Promise((resolve) => setTimeout(resolve, 500));
              return window.ran ?? 0;
            }"""
        )
        assert ran == 0


class TestOffline:
    def test_reads_moves_and_looks_up_what_was_seen(
        self, reader, connection, fake_stream, approved_user
    ):
        page = reader.page
        reader.open_article("p1w20")
        expect(reader.panel(1)).to_have_text("Article about p1w20")
        page.get_by_role("button", name="Close panel").click()
        menu = reader.open_menu()
        menu.get_by_role("button", name="Save now").click()
        expect(menu).to_contain_text("Pictures saved")
        menu.get_by_role("button", name="Close menu").click()
        save_on_device(reader)
        go_offline(reader, connection)

        reader.open_article("p1w20")
        expect(reader.inline_translation()).to_have_text("Translation of p1w20")
        expect(reader.panel(1)).to_have_text("Article about p1w20")
        page.get_by_role("button", name="Close panel").click()

        page.locator("#words-container a[data-href]").click()
        reader.expect_page(2)
        reader.open_menu().get_by_role("button", name="Back").click()
        reader.expect_page(1)
        reader.open_menu().get_by_role("button", name="Chapter II").click()
        reader.expect_page(3)
        expect_top(reader, "word-60")
        expect(reader.open_menu()).to_contain_text("not sent yet")
        page.keyboard.press("Escape")

        reader.go_to_page(4)
        loaded = "() => document.querySelector('img[alt=\"A map\"]').naturalWidth === 40"
        page.wait_for_function(loaded)
        page.reload()
        reader.expect_page(4)

        connection.restore()
        expect(page.get_by_text(OFFLINE)).to_have_count(0, timeout=BACK_MS)
        menu = reader.open_menu()
        expect(menu).not_to_contain_text("not sent yet", timeout=BACK_MS)
        assert DevicePlace.objects.get(user=approved_user).page == 4

    def test_an_article_asked_for_offline_loads_by_itself(self, reader, connection, fake_stream):
        page = reader.page
        save_on_device(reader)
        go_offline(reader, connection)

        reader.open_article("p1w20")

        expect(reader.inline_translation()).to_have_text("Needs a connection")
        expect(reader.panel(1)).to_contain_text("It loads by itself when the connection is back.")
        connection.restore()
        expect(reader.panel(1)).to_have_text("Article about p1w20", timeout=BACK_MS)
        expect(reader.inline_translation()).to_have_text("Translation of p1w20")
        expect(page.get_by_text(OFFLINE)).to_have_count(0)

    def test_the_library_opens_a_saved_book(self, reader, connection):
        page = reader.page
        save_on_device(reader)
        top = scroll(reader, 500)
        page.get_by_role("link", name="Library").click()
        library = LibraryPage(page, reader.server_url)
        expect(library.row("The Long Way")).to_contain_text("· Saved")
        connection.cut()
        library.book_link("The Long Way").click()
        reader.expect_text()
        expect_top(reader, top)


class TestSlowServer:
    """A saved book opens at once; what the server says comes later."""

    def test_a_saved_book_does_not_wait_for_the_list(self, reader, connection):
        save_on_device(reader)
        top = scroll(reader, 500)
        held = connection.hold("GET", "/api/library")

        reader.page.reload()
        held.wait_caught()
        reader.expect_text()
        expect_top(reader, top)
        assert not held.released.is_set() and not held.finished.is_set()

        held.release()
        scroll(reader, 300)
        reader.expect_page(1)

    def test_the_place_of_another_device_on_a_page_added_since(
        self, reader, connection, book, approved_user
    ):
        save_on_device(reader)
        BookPage.objects.create(book=book, number=5, content=long_page_text(5))
        another_device_stopped(
            approved_user,
            book,
            read_at=timezone.now(),
            page=5,
            history=[{"page": 5, "word": 90, "scroll": 0}],
        )
        held = connection.hold("GET", "/api/library")

        reader.page.reload()
        held.wait_caught()
        reader.expect_page(5)
        expect_top(reader, "word-90")

        held.release()
        expect(reader.page.locator("#page-number")).to_have_text("Page 5 of 5")
        expect_top(reader, "word-90")
        assert DevicePlace.objects.get().page == 5

    def test_no_book_waits_for_the_download_of_another(
        self, reader, connection, book, approved_user
    ):
        save_on_device(reader)
        other = Book.objects.create(
            title="The Slow One",
            author=book.author,
            language=book.language,
            code="slow-book",
            owner=approved_user,
        )
        BookPage.objects.create(book=other, number=1, content=long_page_text(1))
        download = "/api/books/slow-book/text?from=1&count=25"
        cut = connection.hold("GET", download)
        reader.open(other.code)
        cut.wait_caught()

        held = connection.hold("GET", download)
        reader.open(CODE)
        held.wait_caught()
        assert not held.finished.is_set()
        held.release()

        held = connection.hold("GET", download)
        reader.page.goto(f"{reader.server_url}/reader?book-code=unknown")
        expect(reader.page).to_have_url(re.compile("/library$"))
        assert not held.finished.is_set()
        cut.release()

    def test_a_revoked_book_is_left_when_the_list_comes(self, reader, connection, book):
        save_on_device(reader)
        book.delete()
        held = connection.hold("GET", "/api/library")

        reader.page.reload()
        held.wait_caught()
        reader.expect_text()
        held.release()

        expect(reader.page).to_have_url(re.compile("/library$"))
        expect(LibraryPage(reader.page, reader.server_url).rows()).to_have_count(0)


class TestPlaces:
    def test_the_place_of_another_device_opens_with_a_way_back(
        self, reader, approved_user, book, context
    ):
        top = scroll(reader, 500)
        reader.page.close()
        another_device_stopped(approved_user, book, read_at=timezone.now())

        reader = ReaderPage(context.new_page(), reader.server_url).open(CODE)

        reader.expect_page(3)
        expect_top(reader, "word-90")
        notice = reader.page.get_by_role("status").filter(has_text="You stopped here on the phone")
        expect(notice).to_be_visible()
        notice.get_by_role("button", name=re.compile("^Go to page 1, last read on this")).click()
        reader.expect_page(1)
        expect_top(reader, top)
        expect(notice).to_have_count(0)

        menu = reader.open_menu()
        places = menu.get_by_role("region", name="Where you stopped").get_by_role("button")
        expect(places).to_have_count(2)
        places.filter(has_text="Phone").filter(has_text="Page 3").click()
        reader.expect_page(3)
        expect_top(reader, "word-90")


def test_the_computer_layout(reader):
    page = reader.page
    page.set_viewport_size(COMPUTER)
    page.locator("#words-container a[data-href]").click()
    reader.expect_page(2)
    page.get_by_role("button", name="Back to previous place").click()
    reader.expect_page(1)
    page.get_by_role("button", name="Forward", exact=True).click()
    reader.expect_page(2)
    rail = page.get_by_role("navigation", name="Reader panel tabs")
    expect(rail).to_contain_text("Tap a word to see its articles.")
    page.get_by_role("button", name="Text", exact=True).click()
    expect(page.get_by_role("heading", name="Text size")).to_be_in_viewport()
