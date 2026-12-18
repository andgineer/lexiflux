import re
import threading

import pytest
from playwright.sync_api import Page, expect

from lexiflux.language.book_chat.meaning import index
from lexiflux.language.book_chat.meaning.chunks import book_chunks
from tests.e2e_playwright.pages import ReaderPage
from tests.e2e_playwright.test_playwright_book_chat import BookChatTab

pytestmark = pytest.mark.django_db(transaction=True)

# The line refreshes every 3 seconds.
REFRESH_TIMEOUT_MS = 8_000


@pytest.fixture
def chat(logged_in_page: Page, server_url: str, long_book, fake_book_chat_pool) -> BookChatTab:
    reader = ReaderPage(logged_in_page, server_url).open(long_book.code, page=3)
    return BookChatTab(reader).open()


def meaning_line(chat: BookChatTab):
    return chat.root.locator(".book-chat-meaning")


def test_while_preparing_the_line_shows_progress_and_goes_away_when_ready(
    chat: BookChatTab, long_book, meaning_embedder, fake_book_chat_pool
):
    total = len(book_chunks(long_book))
    assert total > 16
    first, second = threading.Event(), threading.Event()
    meaning_embedder.batch_gates = [first, second]
    line = meaning_line(chat)
    expect(line).to_be_hidden()

    chat.ask("Who is there?")

    expect(chat.answer(0)).to_have_text("Answer 1")
    expect(line).to_be_visible()
    expect(line.locator(".book-chat-meaning-spinner")).to_be_visible()
    expect(line).to_contain_text("Preparing meaning search for this book… 0%")
    expect(chat.limit.locator("xpath=following-sibling::*[1]")).to_have_class(
        "book-chat-meaning small text-muted mb-1",
    )
    first.set()
    expect(line).to_contain_text(
        f"Preparing meaning search for this book… {16 * 100 // total}%",
        timeout=REFRESH_TIMEOUT_MS,
    )
    second.set()
    expect(line).to_be_hidden(timeout=REFRESH_TIMEOUT_MS)


def test_questions_during_preparation_are_answered_with_the_other_tools(
    chat: BookChatTab, meaning_embedder, fake_book_chat_pool
):
    gate = threading.Event()
    meaning_embedder.batch_gates = [gate]
    chat.ask("First?")
    expect(chat.answer(0)).to_have_text("Answer 1")
    expect(meaning_line(chat)).to_contain_text("Preparing meaning search")

    chat.ask("Second?")

    expect(chat.answer(1)).to_have_text("Answer 2")
    for call in fake_book_chat_pool.calls:
        names = [spec["function"]["name"] for spec in call["tools"]]
        assert names == ["find_text", "read_passage", "find_book"]
    gate.set()
    expect(meaning_line(chat)).to_be_hidden(timeout=REFRESH_TIMEOUT_MS)


def test_the_first_time_the_line_says_the_model_is_downloaded_once(
    chat: BookChatTab, meaning_embedder
):
    meaning_embedder.download = True
    meaning_embedder.download_gate = threading.Event()

    chat.ask("Who?")

    line = meaning_line(chat)
    expect(line).to_contain_text("Downloading the meaning-search model (about 120 MB) once…")
    expect(line.locator(".book-chat-meaning-spinner")).to_be_visible()
    meaning_embedder.download_gate.set()
    expect(line).to_be_hidden(timeout=REFRESH_TIMEOUT_MS)


def test_a_failure_shows_its_reason_and_retry_builds_again(chat: BookChatTab, meaning_embedder):
    meaning_embedder.failure = TimeoutError()

    chat.ask("Who?")

    line = meaning_line(chat)
    expect(line).to_contain_text(
        "Meaning search is unavailable for this book: preparing took too long.",
        timeout=REFRESH_TIMEOUT_MS,
    )
    expect(line.locator(".book-chat-meaning-spinner")).to_be_hidden()
    meaning_embedder.failure = None
    gate = threading.Event()
    meaning_embedder.batch_gates = [*([threading.Event()] * len(meaning_embedder.calls)), gate]
    for done in meaning_embedder.batch_gates[:-1]:
        done.set()
    line.locator(".book-chat-meaning-retry").click()
    expect(line).to_contain_text("Preparing meaning search for this book")
    gate.set()
    expect(line).to_be_hidden(timeout=REFRESH_TIMEOUT_MS)


def test_opening_the_tab_refreshes_the_line(
    logged_in_page: Page, server_url: str, book, meaning_embedder, fake_stream
):
    reader = ReaderPage(logged_in_page, server_url).open(book.code)
    reader.open_sidebar()
    chat = BookChatTab(reader)
    expect(reader.page.locator("#lexical-tab-1")).to_have_class(re.compile(r"\bactive\b"))
    reader.page.wait_for_load_state("networkidle")
    # Built while the page is idle: the test database refuses a write while another thread reads.
    meaning_embedder.failure = RuntimeError("the runtime crashed")
    index.BUILDER.request(book)
    assert index.BUILDER.drain(10)
    reader.page.wait_for_timeout(3_500)
    expect(meaning_line(chat)).to_be_hidden()

    chat.tab.click()

    expect(meaning_line(chat)).to_contain_text(
        "Meaning search is unavailable for this book: the runtime crashed.",
        timeout=2_000,
    )


def test_on_a_phone_the_line_keeps_refreshing_with_the_sidebar_collapsed(
    logged_in_page: Page, server_url: str, long_book, meaning_embedder, fake_book_chat_pool
):
    logged_in_page.set_viewport_size({"width": 390, "height": 760})
    reader = ReaderPage(logged_in_page, server_url).open(long_book.code, page=3)
    # On phones the sidebar button sits in the collapsed top menu.
    toggler = logged_in_page.locator("#top-navbar .navbar-toggler")
    toggler.click()
    chat = BookChatTab(reader).open()
    gate = threading.Event()
    meaning_embedder.batch_gates = [gate]
    chat.ask("Who?")
    expect(chat.answer(0)).to_have_text("Answer 1")
    expect(meaning_line(chat)).to_contain_text("Preparing meaning search")
    sidebar = logged_in_page.locator("#lexical-panel")
    button = logged_in_page.locator("#lexical-panel-button")
    if not button.is_visible():
        toggler.click()
    button.click()
    expect(sidebar).not_to_have_class(re.compile(r"(^|\s)show(\s|$)"))
    checks: list[str] = []
    logged_in_page.on(
        "request",
        lambda request: checks.append(request.url)
        if "/book/meaning-search" in request.url
        else None,
    )

    logged_in_page.wait_for_timeout(7_000)

    assert len(checks) >= 2
    gate.set()
