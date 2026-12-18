import httpx
import pytest
from django.urls import reverse
from playwright.sync_api import Page, expect

from lexiflux.language import key_store
from lexiflux.language.book_chat.web_search import BRAVE_KEY_REF
from tests.brave import brave_reply, brave_result
from tests.e2e_playwright.pages import ReaderPage
from tests.e2e_playwright.test_playwright_book_chat import BookChatTab
from tests.e2e_playwright.fakes import chat_answer, chat_tool_call

pytestmark = pytest.mark.django_db(transaction=True)

OWN_KEY = "brave-playwright-key-4a7e"
PAGE_URL = "https://web.example/porter?ref=1"


@pytest.fixture
def chat(logged_in_page: Page, server_url: str, long_book, fake_book_chat_pool) -> BookChatTab:
    reader = ReaderPage(logged_in_page, server_url).open(long_book.code, page=3)
    return BookChatTab(reader).open()


@pytest.fixture
def own_key(approved_user) -> None:
    key_store.save_own_key(approved_user, BRAVE_KEY_REF, OWN_KEY)


def offered(fake_book_chat_pool) -> list[str]:
    return [spec["function"]["name"] for spec in fake_book_chat_pool.calls[0]["tools"]]


def no_key_line(chat: BookChatTab):
    return chat.root.locator(".book-chat-web-no-key")


@pytest.mark.usefixtures("own_key")
def test_with_search_the_web_off_the_model_is_never_offered_the_web_tool(
    chat: BookChatTab, fake_book_chat_pool, brave
):
    fake_book_chat_pool.script = [chat_tool_call("web_search", query="porters"), chat_answer("No.")]

    body = chat.ask("Other books about porters?")

    assert body["web"] is False
    expect(chat.answer(0)).to_have_text("No.")
    assert "web_search" not in offered(fake_book_chat_pool)
    assert brave.requests == []
    expect(no_key_line(chat)).to_be_hidden()


@pytest.mark.usefixtures("own_key")
def test_with_search_the_web_on_and_a_key_the_model_may_search_once(
    chat: BookChatTab, fake_book_chat_pool, brave
):
    fake_book_chat_pool.script = [
        chat_tool_call("web_search", query="porters"),
        chat_answer("Yes."),
    ]
    chat.web.check()

    chat.ask("Other books about porters?")

    expect(chat.answer(0)).to_have_text("Yes.")
    assert "web_search" in offered(fake_book_chat_pool)
    assert brave.queries() == ["porters"]
    expect(no_key_line(chat)).to_be_hidden()


def test_without_a_key_the_tab_says_web_search_needs_one(
    chat: BookChatTab, fake_book_chat_pool, brave
):
    chat.web.check()

    chat.ask("Is it famous?")

    expect(chat.answer(0)).to_have_text("Answer 1")
    line = no_key_line(chat)
    expect(line).to_have_text("Web search needs a Brave Search key — add one on the AI keys page")
    expect(line.get_by_role("link", name="the AI keys page")).to_have_attribute(
        "href", reverse("ai-keys")
    )
    assert "web_search" not in offered(fake_book_chat_pool)
    assert brave.requests == []
    reader_url = chat.page.url

    with chat.page.context.expect_page() as opened:
        line.get_by_role("link", name="the AI keys page").click()

    expect(opened.value).to_have_url(f"{chat.reader.server_url}{reverse('ai-keys')}")
    opened.value.close()
    assert chat.page.url == reader_url
    expect(chat.turns).to_have_count(1)
    chat.web.uncheck()
    expect(line).to_be_hidden()


@pytest.mark.usefixtures("own_key")
def test_a_refused_key_shows_under_the_checkbox(chat: BookChatTab, fake_book_chat_pool, brave):
    brave.script = [httpx.Response(401)]
    fake_book_chat_pool.script = [chat_tool_call("web_search", query="porters"), chat_answer("Ok.")]
    chat.web.check()

    chat.ask("Other books?")

    line = chat.root.locator(".book-chat-web-refused")
    expect(line).to_have_text("Brave refused the search key — replace it on the AI keys page")
    expect(line.get_by_role("link", name="the AI keys page")).to_have_attribute(
        "href", reverse("ai-keys")
    )


def _answer_with_a_web_page(chat: BookChatTab, fake_book_chat_pool, brave) -> None:
    brave.script = [
        brave_reply(brave_result(PAGE_URL, "The porter's ending", ["He leaves the harbour."]))
    ]
    fake_book_chat_pool.script = [chat_tool_call("web_search", query="porter"), chat_answer("Ok.")]
    chat.web.check()
    chat.ask("Is there a similar book?")
    expect(chat.answer(0)).to_have_text("Ok.")


@pytest.mark.usefixtures("own_key")
@pytest.mark.parametrize(
    "spoilers_on", [True, False], ids=["spoilers-on-link", "spoilers-off-button"]
)
def test_a_web_entry_opens_its_url_in_a_new_tab(
    chat: BookChatTab, fake_book_chat_pool, brave, spoilers_on
):
    page = chat.page
    page.context.route("https://web.example/**", lambda route: route.fulfill(body="the page"))
    if spoilers_on:
        chat.spoilers.check()
    _answer_with_a_web_page(chat, fake_book_chat_pool, brave)
    entry = chat.turn(0).locator(".book-chat-web-passage")
    if spoilers_on:
        expect(entry).to_have_attribute("href", PAGE_URL)
        expect(entry).to_have_attribute("rel", "noopener noreferrer")
    else:
        assert entry.evaluate("element => element.tagName") == "BUTTON"
        assert entry.get_attribute("href") is None
        assert "web.example/porter" not in chat.root.inner_html()
    reader_url = page.url

    with page.context.expect_page() as opened:
        entry.click()

    new_tab = opened.value
    expect(new_tab).to_have_url(PAGE_URL)
    assert new_tab.evaluate("() => [window.opener === null, document.referrer]") == [True, ""]
    assert page.url == reader_url
    expect(chat.back).to_be_hidden()
    expect(page.locator("#page-number")).to_have_text("3")


@pytest.mark.usefixtures("own_key")
def test_with_spoilers_off_a_web_entry_shows_the_domain_only(
    chat: BookChatTab, fake_book_chat_pool, brave
):
    _answer_with_a_web_page(chat, fake_book_chat_pool, brave)

    expect(chat.turn(0).locator(".book-chat-web-passage")).to_have_text("Web · web.example")


@pytest.mark.usefixtures("own_key")
def test_with_spoilers_on_a_web_entry_shows_domain_title_and_preview(
    chat: BookChatTab, fake_book_chat_pool, brave
):
    chat.spoilers.check()
    _answer_with_a_web_page(chat, fake_book_chat_pool, brave)

    expect(chat.turn(0).locator(".book-chat-web-passage")).to_have_text(
        "Web · web.example — The porter's ending — He leaves the harbour."
    )


@pytest.mark.usefixtures("single_user")
def test_the_keys_page_has_a_web_search_section_for_the_brave_key(
    logged_in_page: Page, server_url, server_keys
):
    server_keys(BRAVE_KEY_REF, "brave-server-key-never-shown")
    page = logged_in_page
    page.goto(f"{server_url}{reverse('ai-keys')}")

    section = page.locator(".card", has=page.locator("h5", has_text="Web search"))
    expect(section.locator(".card-header small")).to_have_text(
        "Book chat's Search the web uses this key."
    )
    row = section.locator(f'li.ai-key[data-ref="{BRAVE_KEY_REF}"]')
    expect(row.locator("h6")).to_contain_text("Brave Search")
    expect(row.locator(".key-hint")).to_have_text(
        "Brave Search API key, Search plan: https://brave.com/search/api/ — Brave gives $5 of"
        " free credit a month, about 1,000 searches"
    )
    expect(row.locator(".key-hint a")).to_have_attribute("href", "https://brave.com/search/api/")
    expect(row.locator(".key-effort")).to_have_text("Signup with a phone or card check")
    expect(row.locator(".key-source")).to_have_text("Server's key")
    expect(section.locator("li.ai-key")).to_have_count(1)
    paid = page.locator(".card", has=page.locator("h5", has_text="Paid models"))
    expect(paid.locator(f'li.ai-key[data-ref="{BRAVE_KEY_REF}"]')).to_have_count(0)
    expect(page.locator("p.text-muted").first).to_contain_text(
        "Your own keys pay for your AI articles and book chat's web searches."
    )
    assert "brave-server-key-never-shown" not in page.content()
