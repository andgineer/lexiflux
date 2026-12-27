import os
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse
from urllib.request import urlopen

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import Browser, Page, Playwright, expect

from lexiflux.language.book_chat.meaning import index
from lexiflux.language.sentence_extractor import get_spacy_sentencizer
from lexiflux.models import Book, BookPage, Language, LanguagePreferences
from tests.e2e_playwright.connection import Connection
from tests.e2e_playwright.fakes import FakeArticleStream, FakeBookChatPool, FakeFollowUpPool
from tests.e2e_playwright.pages import ReaderPage
from tests.meaning_fakes import HashingEmbedder

# Playwright's sync API keeps an event loop in the main thread, which trips Django's
# async-safety check on every ORM call the tests make.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

HERE = Path(__file__).parent


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Called with the whole session's items, not only this folder's.
    for item in items:
        if HERE in item.path.parents:
            item.add_marker(pytest.mark.playwright)


# The app asks again 5 seconds after a lost request; 5 is also the default here.
expect.set_options(timeout=15_000)


@pytest.fixture(scope="session", autouse=True)
def built_app() -> None:
    root = HERE.parent.parent
    built = root / "lexiflux" / "static" / "lexiflux" / "app" / "index.html"
    sources = [root / "webapp" / "index.html", root / "webapp" / "vite.config.ts"]
    sources += [path for path in (root / "webapp" / "src").rglob("*") if path.is_file()]
    newest = max(sources, key=lambda path: path.stat().st_mtime)
    if not built.exists():
        pytest.fail("The app is not built: run `invoke buildjs`", pytrace=False)
    if built.stat().st_mtime < newest.stat().st_mtime:
        pytest.fail(f"{newest} is newer than the built app: run `invoke buildjs`", pytrace=False)


@pytest.fixture(scope="session", autouse=True)
def warm_sentences() -> None:
    # Else the first lookup loads the language, for seconds on a busy machine.
    get_spacy_sentencizer("en")


@pytest.fixture(scope="session")
def browser(launch_browser):
    # The root conftest's Selenium `browser` fixture would shadow pytest-playwright's.
    playwright_browser = launch_browser()
    yield playwright_browser
    playwright_browser.close()


@pytest.fixture(scope="module", params=["chromium", "webkit"])
def any_browser(request, playwright: Playwright) -> Iterator[Browser]:
    browser = getattr(playwright, request.param).launch()
    yield browser
    browser.close()


@pytest.fixture
def connection(live_server) -> Iterator[Connection]:
    connection = Connection(urlparse(live_server.url).port)
    yield connection
    connection.cut()


@pytest.fixture
def fake_stream() -> Iterator[FakeArticleStream]:
    fake = FakeArticleStream()
    with patch("lexiflux.views.lexical_views.stream_article", side_effect=fake):
        yield fake
        # A gate left closed would hold the single-threaded live server for the next test.
        fake.release_all()


@pytest.fixture
def fake_follow_up_pool() -> Iterator[FakeFollowUpPool]:
    fake = FakeFollowUpPool()
    with patch("lexiflux.language.follow_up.llms_for", return_value=fake):
        yield fake
        fake.release_all()


@pytest.fixture
def fake_book_chat_pool() -> Iterator[FakeBookChatPool]:
    fake = FakeBookChatPool()
    with patch("lexiflux.language.book_chat.chat.llms_for", return_value=fake):
        yield fake
        fake.release_all()


@pytest.fixture(autouse=True)
def fake_translator() -> Iterator[MagicMock]:
    translator = MagicMock()
    translator.translate.side_effect = lambda term: f"Translation of {term.word}"
    with patch("lexiflux.views.lexical_views.get_translator", return_value=translator):
        yield translator


@pytest.fixture
def server_url(live_server) -> str:
    # The live server binds 0.0.0.0 for the Selenium hub; the local browser talks to localhost.
    return f"http://localhost:{urlparse(live_server.url).port}"


@pytest.fixture
def page_errors(page: Page) -> Iterator[list[str]]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield errors
    assert not errors, f"JavaScript errors on the page: {errors}"


@pytest.fixture
def logged_in_page(page: Page, server_url: str, approved_user, page_errors) -> Iterator[Page]:
    client = Client()
    client.force_login(approved_user)
    page.context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": server_url,
            }
        ]
    )
    yield page
    for opened in page.context.pages:
        opened.close()
    # The app also asks by itself. The server takes requests in turn: once this one is answered,
    # nothing holds the database, which the end of the test empties.
    with suppress(OSError):
        urlopen(f"{server_url}/sw.js").read()


@pytest.fixture
def reader(logged_in_page: Page, server_url: str, book) -> ReaderPage:
    return ReaderPage(logged_in_page, server_url).open(book.code)


@pytest.fixture
def language_preferences(approved_user, book) -> LanguagePreferences:
    return LanguagePreferences.get_or_create_language_preferences(approved_user, book.language)


LONG_PAGE_WORDS = 900
WORDS_PER_PARAGRAPH = 30
LONG_BOOK_PAGES = 3


def long_page_text(page: int, special: dict[int, str] | None = None) -> str:
    words = [(special or {}).get(index, f"p{page}w{index}") for index in range(LONG_PAGE_WORDS)]
    paragraphs = [
        " ".join(words[start : start + WORDS_PER_PARAGRAPH])
        for start in range(0, LONG_PAGE_WORDS, WORDS_PER_PARAGRAPH)
    ]
    return "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)


@pytest.fixture
def long_book(db_init, approved_user, author) -> Book:
    """Pages longer than the screen, then a page without words."""
    book = Book.objects.create(
        title="The Long Book",
        author=author,
        language=Language.objects.get(name="English"),
        code="long-book-code",
        owner=approved_user,
    )
    for number in range(1, LONG_BOOK_PAGES + 1):
        special = {100: "lighthouse"} if number == 1 else None
        BookPage.objects.create(book=book, number=number, content=long_page_text(number, special))
    BookPage.objects.create(book=book, number=LONG_BOOK_PAGES + 1, content="<p>   </p>")
    BookPage.objects.create(book=book, number=LONG_BOOK_PAGES + 2, content="<p> </p>")
    return book


@pytest.fixture
def meaning_embedder(monkeypatch) -> Iterator[HashingEmbedder]:
    """Builds run on the builder's own thread; the fake embedder holds them at its gates."""
    embedder = HashingEmbedder()
    builder = index.IndexBuilder()
    monkeypatch.setattr(index, "BUILDER", builder)
    monkeypatch.setattr(index, "embedder_factory", lambda: embedder)
    yield embedder
    embedder.release_all()
    assert builder.drain(30), "a meaning-search build was still running after the test"
