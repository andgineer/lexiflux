import pytest
from django.urls import reverse
from playwright.sync_api import Page, expect

from tests.e2e_playwright.fakes import chat_answer, chat_tool_call
from tests.e2e_playwright.pages import ReaderPage
from tests.e2e_playwright.test_playwright_book_chat import BookChatTab
from tests.wikipedia import article
from tests.wikipedia import reply as wiki_reply

pytestmark = pytest.mark.django_db(transaction=True)

ARTICLE_URL = "https://en.wikipedia.org/wiki/The_Porter_(novel)"


@pytest.fixture
def chat(logged_in_page: Page, server_url: str, long_book, fake_book_chat_pool) -> BookChatTab:
    reader = ReaderPage(logged_in_page, server_url).open(long_book.code, page=3)
    return BookChatTab(reader).open()


def offered(fake_book_chat_pool) -> list[str]:
    return [spec["function"]["name"] for spec in fake_book_chat_pool.calls[0]["tools"]]


def search(query: str = "The Porter"):
    return chat_tool_call("search_wikipedia", query=query, edition="en")


def test_the_checkbox_reads_search_wikipedia_with_no_key_lines(chat: BookChatTab):
    expect(chat.root.get_by_label("Search Wikipedia")).to_be_visible()
    expect(chat.web).not_to_be_checked()
    expect(chat.root.locator(".book-chat-web-no-key")).to_have_count(0)
    expect(chat.root.locator(".book-chat-web-refused")).to_have_count(0)


def test_with_search_wikipedia_off_the_model_is_never_offered_the_tool(
    chat: BookChatTab, fake_book_chat_pool, wiki
):
    fake_book_chat_pool.script = [search(), chat_answer("No.")]

    body = chat.ask("Other books about porters?")

    assert body["web"] is False
    expect(chat.answer(0)).to_have_text("No.")
    assert "search_wikipedia" not in offered(fake_book_chat_pool)
    assert wiki.requests == []


def test_with_search_wikipedia_on_the_model_may_search_with_no_key(
    chat: BookChatTab, fake_book_chat_pool, wiki
):
    fake_book_chat_pool.script = [search("porters"), chat_answer("Yes.")]
    chat.web.check()

    chat.ask("Other books about porters?")

    expect(chat.answer(0)).to_have_text("Yes.")
    assert "search_wikipedia" in offered(fake_book_chat_pool)
    assert wiki.queries() == ["porters"]


def _answer_with_an_article(chat: BookChatTab, fake_book_chat_pool, wiki) -> None:
    wiki.script = [wiki_reply(article("The Porter (novel)", "He leaves the harbour."))]
    fake_book_chat_pool.script = [search(), chat_answer("Ok.")]
    chat.web.check()
    chat.ask("Is there a similar book?")
    expect(chat.answer(0)).to_have_text("Ok.")


@pytest.mark.parametrize(
    "spoilers_on", [True, False], ids=["spoilers-on-link", "spoilers-off-button"]
)
def test_an_article_entry_opens_its_url_in_a_new_tab(
    chat: BookChatTab, fake_book_chat_pool, wiki, spoilers_on
):
    page = chat.page
    page.context.route("https://en.wikipedia.org/**", lambda route: route.fulfill(body="article"))
    if spoilers_on:
        chat.spoilers.check()
    _answer_with_an_article(chat, fake_book_chat_pool, wiki)
    entry = chat.turn(0).locator(".book-chat-web-passage")
    if spoilers_on:
        expect(entry).to_have_attribute("href", ARTICLE_URL)
        expect(entry).to_have_attribute("rel", "noopener noreferrer")
    else:
        assert entry.evaluate("element => element.tagName") == "BUTTON"
        assert entry.get_attribute("href") is None
        assert "wikipedia.org" not in chat.root.inner_html()
    reader_url = page.url

    with page.context.expect_page() as opened:
        entry.click()

    new_tab = opened.value
    expect(new_tab).to_have_url(ARTICLE_URL)
    assert new_tab.evaluate("() => [window.opener === null, document.referrer]") == [True, ""]
    assert page.url == reader_url
    expect(chat.back).to_be_hidden()
    expect(page.locator("#page-number")).to_have_text("3")


def test_with_spoilers_off_an_article_entry_shows_edition_and_title_only(
    chat: BookChatTab, fake_book_chat_pool, wiki
):
    _answer_with_an_article(chat, fake_book_chat_pool, wiki)

    expect(chat.turn(0).locator(".book-chat-web-passage")).to_have_text(
        "Wikipedia (en) · The Porter (novel)"
    )


def test_with_spoilers_on_an_article_entry_shows_edition_title_and_preview(
    chat: BookChatTab, fake_book_chat_pool, wiki
):
    chat.spoilers.check()
    _answer_with_an_article(chat, fake_book_chat_pool, wiki)

    expect(chat.turn(0).locator(".book-chat-web-passage")).to_have_text(
        "Wikipedia (en) · The Porter (novel) — He leaves the harbour."
    )


@pytest.mark.usefixtures("single_user")
def test_the_keys_page_has_no_web_search_section(logged_in_page: Page, server_url):
    page = logged_in_page
    page.goto(f"{server_url}{reverse('ai-keys')}")

    expect(page.locator(".card h5", has_text="Web search")).to_have_count(0)
    expect(page.locator("p.text-muted").first).to_contain_text(
        "Your own key pays for your AI articles."
    )
    assert "Brave" not in page.content()
