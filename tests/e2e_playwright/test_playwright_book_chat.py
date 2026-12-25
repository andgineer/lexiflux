import re

import pytest
from django.core.cache import cache
from llmbroker import NoLLMAvailableError
from playwright.sync_api import Locator, Page, expect

from lexiflux.models import BookPage, LanguagePreferences
from tests.e2e_playwright.conftest import LONG_BOOK_PAGES, long_page_text
from tests.e2e_playwright.fakes import chat_answer, chat_tool_call
from tests.e2e_playwright.pages import ReaderPage

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = {"width": 390, "height": 760}

# Measured here without the reader's code: the words wholly inside the text area.
STRICT_VISIBLE_RANGE = """() => {
  const area = document.getElementById('book-page-scroller').getBoundingClientRect();
  const ids = Array.from(document.querySelectorAll('#words-container .word')).filter(word => {
    const r = word.getBoundingClientRect();
    return r.top >= area.top && r.bottom <= area.bottom && r.left >= area.left && r.right <= area.right;
  }).map(word => Number(word.id.slice('word-'.length)));
  return ids.length ? { first: Math.min(...ids), last: Math.max(...ids) } : null;
}"""

# Scrolls so that a line of words is cut by each edge of the text area by several pixels.
SCROLL_TO_CUT_LINES = """() => {
  const scroller = document.getElementById('book-page-scroller');
  const words = Array.from(document.querySelectorAll('#words-container .word'));
  const cutBy = (edge) => words.some(word => {
    const r = word.getBoundingClientRect();
    return r.top < edge - 4 && r.bottom > edge + 4;
  });
  for (let top = 200; top < 600; top++) {
    scroller.scrollTop = top;
    const area = scroller.getBoundingClientRect();
    if (cutBy(area.top) && cutBy(area.bottom)) return top;
  }
  return null;
}"""

TOP_LINE_WORD = """() => {
  const area = document.getElementById('book-page-scroller').getBoundingClientRect();
  const word = Array.from(document.querySelectorAll('#words-container .word'))
    .find(item => item.getBoundingClientRect().top >= area.top - 1);
  return word ? Number(word.id.slice('word-'.length)) : null;
}"""


class BookChatTab:
    def __init__(self, reader: ReaderPage) -> None:
        self.reader = reader
        self.page: Page = reader.page
        self.root = self.page.locator("#book-chat")
        self.field = self.root.locator(".book-chat-field")
        self.send = self.root.locator(".book-chat-send")
        self.stop = self.root.locator(".book-chat-stop")
        self.new_chat = self.root.locator(".book-chat-new")
        self.turns = self.root.locator(".book-chat-turn")
        self.limit = self.root.locator(".book-chat-limit")
        self.subject = self.root.locator(".book-chat-subject")
        self.spoilers = self.root.locator(".book-chat-spoilers")
        self.web = self.root.locator(".book-chat-web")
        self.web_warning = self.root.locator(".book-chat-web-warning")
        self.refusal = self.root.locator(".book-chat-refusal")
        self.back = self.root.locator(".book-chat-back")

    def open(self) -> "BookChatTab":
        if not self.root.is_visible():
            self.reader.chat_button().click()
        expect(self.root).to_be_visible()
        return self

    def ask(self, question: str) -> dict:
        with self.page.expect_request("**/book/ask") as request:
            self.field.fill(question)
            self.field.press("Enter")
        return request.value.post_data_json

    def turn(self, index: int) -> Locator:
        return self.turns.nth(index)

    def answer(self, index: int) -> Locator:
        return self.turn(index).locator(".book-chat-answer")

    def unsent_mark(self, index: int) -> Locator:
        return self.turn(index).locator(".book-chat-unsent")


def scroller(page: Page) -> Locator:
    return page.locator("#book-page-scroller")


def turn_page(reader: ReaderPage, button: str, number: int) -> None:
    """Presses a page button until the page with that number is open."""
    for _ in range(20):
        if reader.page_number() == number:
            return
        reader.page.locator(button).click()
        reader.page.wait_for_timeout(150)
    reader.expect_page(number)


def last_five_words(page: int, last: int) -> str:
    return " ".join(f"p{page}w{index}" for index in range(last - 4, last + 1))


@pytest.fixture
def long_reader(logged_in_page: Page, server_url: str, long_book) -> ReaderPage:
    return ReaderPage(logged_in_page, server_url).open(long_book.code, page=3)


@pytest.fixture
def chat(long_reader: ReaderPage, fake_book_chat_pool, fake_stream) -> BookChatTab:
    return BookChatTab(long_reader).open()


@pytest.mark.parametrize("viewport", [None, PHONE], ids=["desktop", "phone"])
def test_opening_chat_requests_no_article_whatever_was_open_before(
    reader: ReaderPage, fake_stream, viewport
):
    if viewport:
        reader.page.set_viewport_size(viewport)
    reader.open_article("page")
    expect(reader.panel(1)).to_have_text("Article about page")
    chat = BookChatTab(reader).open()
    expect(chat.field).to_be_visible()
    expect(reader.panel(1)).to_be_hidden()
    reader.page.reload()
    reader.expect_text()

    BookChatTab(reader).open()
    reader.click_word("Content")
    expect(reader.inline_translation()).to_have_text("Translation of Content")
    reader.page.wait_for_timeout(300)

    assert [request.word for request in fake_stream.requests] == ["page"]


def test_selecting_words_with_book_chat_open_shows_the_popup_and_loads_no_article(
    reader: ReaderPage, fake_stream
):
    chat = BookChatTab(reader).open()
    reader.click_word("page")
    expect(reader.inline_translation()).to_have_text("Translation of page")
    expect(chat.subject).to_have_text("page")
    reader.page.wait_for_timeout(300)
    assert fake_stream.requests == []
    expect(reader.panel(1)).to_have_text("")


def test_without_ai_articles_book_chat_is_there(
    approved_user, book, logged_in_page: Page, server_url: str
):
    preferences = LanguagePreferences.get_or_create_language_preferences(
        approved_user, book.language
    )
    preferences.lexical_articles.all().delete()
    reader = ReaderPage(logged_in_page, server_url).open(book.code)
    reader.click_word("page")
    rail = reader.page.get_by_role("navigation", name="Reader panel tabs")
    expect(rail.get_by_role("button")).to_have_text(["Chat"])
    expect(BookChatTab(reader).open().field).to_be_visible()


@pytest.mark.parametrize("viewport", [None, PHONE], ids=["desktop", "phone"])
def test_the_field_and_its_buttons_stay_below_the_scrolling_turns(
    long_reader: ReaderPage, fake_book_chat_pool, fake_stream, viewport
):
    if viewport:
        long_reader.page.set_viewport_size(viewport)
    chat = BookChatTab(long_reader).open()
    long_answer = "\n".join(f"Line {index} of a long answer." for index in range(80))
    fake_book_chat_pool.script = [chat_answer(long_answer)]
    chat.ask("Tell me everything")
    expect(chat.answer(0)).to_contain_text("Line 79 of a long answer.")

    turns = chat.root.locator(".messages")
    assert turns.evaluate("element => element.scrollHeight > element.clientHeight")
    for control in (chat.field, chat.send, chat.new_chat):
        expect(control).to_be_in_viewport(ratio=1)
    assert (
        chat.field.bounding_box()["y"]
        >= turns.bounding_box()["y"] + turns.bounding_box()["height"] - 1
    )


def test_on_a_phone_the_panel_leaves_a_third_of_the_screen_to_the_text(
    long_reader: ReaderPage, fake_book_chat_pool, fake_stream
):
    page = long_reader.page
    page.set_viewport_size(PHONE)
    chat = BookChatTab(long_reader).open()
    panel = page.get_by_role("region", name="Reader panel")

    fake_book_chat_pool.script = [chat_answer("Short answer.")]
    chat.ask("Who?")
    expect(chat.answer(0)).to_be_in_viewport(ratio=1)
    height = panel.bounding_box()["height"]
    assert height <= 520
    assert long_reader.scroller.bounding_box()["height"] >= PHONE["height"] / 3 - 20

    long_reader.open_article("p3w2")
    expect(long_reader.panel(1)).to_have_text("Article about p3w2")
    assert panel.bounding_box()["height"] == height


def test_the_limit_line_refreshes_on_resize_and_with_the_panel(
    long_reader: ReaderPage, fake_book_chat_pool, fake_stream
):
    page = long_reader.page
    chat = BookChatTab(long_reader).open()

    def expect_limit() -> int:
        page.wait_for_timeout(300)
        last = page.evaluate(STRICT_VISIBLE_RANGE)["last"]
        expect(chat.limit).to_have_text(f"Reads up to page 3: “…{last_five_words(3, last)}”")
        return last

    shown = expect_limit()
    page.set_viewport_size({"width": 900, "height": 500})
    smaller = expect_limit()
    assert smaller < shown

    page.get_by_role("button", name="Chat", exact=True).click()
    expect(chat.root).to_be_hidden()
    wider = page.evaluate(STRICT_VISIBLE_RANGE)["last"]
    assert wider > smaller
    page.wait_for_timeout(300)
    expect(chat.limit).to_have_text(f"Reads up to page 3: “…{last_five_words(3, wider)}”")

    page.set_viewport_size(PHONE)
    chat.open()
    expect_limit()


def test_reload_starts_a_new_chat_with_the_flags_off(chat: BookChatTab):
    chat.ask("Asked before the reload")
    expect(chat.answer(0)).to_have_text("Answer 1")
    chat.spoilers.check()
    chat.web.check()
    chat.page.reload()
    chat = BookChatTab(chat.reader).open()
    expect(chat.spoilers).not_to_be_checked()
    expect(chat.web).not_to_be_checked()
    expect(chat.turns).to_have_count(0)


def test_the_visible_range_and_the_limit_line_follow_the_screen(chat: BookChatTab):
    page = chat.page
    assert page.evaluate(SCROLL_TO_CUT_LINES) is not None
    visible = page.evaluate(STRICT_VISIBLE_RANGE)
    assert visible["first"] > 0

    expect(chat.limit).to_have_text(f"Reads up to page 3: “…{last_five_words(3, visible['last'])}”")
    body = chat.ask("Who is he?")
    assert body["page"] == 3
    assert body["visible"] == visible
    expect(chat.answer(0)).to_have_text("Answer 1")

    scroller(page).evaluate("element => { element.scrollTop += 200; }")
    moved = page.evaluate(STRICT_VISIBLE_RANGE)
    assert moved["last"] > visible["last"]
    expect(chat.limit).to_have_text(f"Reads up to page 3: “…{last_five_words(3, moved['last'])}”")

    chat.spoilers.check()
    expect(chat.limit).to_have_text("Reads the whole book")
    chat.spoilers.uncheck()

    turn_page(chat.reader, "#prev-button", 2)
    on_page_2 = page.evaluate(STRICT_VISIBLE_RANGE)
    expect(chat.limit).to_have_text(
        f"Reads up to page 2: “…{last_five_words(2, on_page_2['last'])}”"
    )


def test_a_page_without_words_has_no_visible_range(chat: BookChatTab):
    page = chat.page
    chat.reader.go_to_page(LONG_BOOK_PAGES + 1)
    chat.reader.expect_page(LONG_BOOK_PAGES + 1)
    expect(chat.limit).to_have_text(f"Reads up to the end of page {LONG_BOOK_PAGES}")
    body = chat.ask("What happened so far?")
    assert body["visible"] is None
    expect(chat.answer(0)).to_have_text("Answer 1")


def test_after_two_pages_without_words_the_limit_names_the_last_page_with_words(
    chat: BookChatTab,
):
    page = chat.page
    chat.reader.go_to_page(LONG_BOOK_PAGES + 2)
    chat.reader.expect_page(LONG_BOOK_PAGES + 2)
    expect(chat.limit).to_have_text(f"Reads up to the end of page {LONG_BOOK_PAGES}")


def test_the_subject_is_the_open_popup_while_its_words_are_on_screen(chat: BookChatTab):
    reader, page = chat.reader, chat.page
    expect(chat.subject).to_have_text("the text on screen")

    reader.click_word("p3w5")
    expect(chat.subject).to_have_text("p3w5")
    body = chat.ask("What does it mean here?")
    word = page.locator("#words-container .word", has_text="p3w5").first.get_attribute("id")
    selected = int(word.split("-")[1])
    assert body["selection"] == {"first": selected, "last": selected}
    expect(chat.answer(0)).to_have_text("Answer 1")

    scroller(page).evaluate("element => { element.scrollTop += 300; }")
    expect(chat.subject).to_have_text("the text on screen")
    scroller(page).evaluate("element => { element.scrollTop = 0; }")
    expect(chat.subject).to_have_text("p3w5")

    reader.click_word("p3w6")
    expect(page.locator("span.translation-span")).to_have_count(1)
    expect(chat.subject).to_have_text("p3w5 p3w6")

    reader.inline_translation().click()
    expect(page.locator("span.translation-span")).to_have_count(0)
    expect(chat.subject).to_have_text("the text on screen")

    reader.click_word("p3w7")
    expect(chat.subject).to_have_text("p3w7")
    chat.reader.go_to_page(2)
    chat.reader.expect_page(2)
    expect(page.locator("#word-7")).to_be_in_viewport(ratio=1)
    expect(chat.subject).to_have_text("the text on screen")


def test_the_chat_survives_selection_tabs_paging_and_jumps(chat: BookChatTab):
    reader, page = chat.reader, chat.page
    chat.ask("First question")
    expect(chat.answer(0)).to_have_text("Answer 1")

    reader.click_word("p3w2")
    reader.article_button().click()
    expect(reader.panel(1)).to_have_text("Article about p3w2")
    chat.open()
    page.locator("#next-button").click()
    chat.reader.go_to_page(1)
    chat.reader.expect_page(1)

    expect(chat.turns).to_have_count(1)
    expect(chat.answer(0)).to_have_text("Answer 1")


def test_progress_then_passages_read_jump_and_lead_back_to_the_exact_place(
    chat: BookChatTab, fake_book_chat_pool
):
    page = chat.page
    gate = fake_book_chat_pool.gate()
    fake_book_chat_pool.script = [
        chat_tool_call("find_text", text="lighthouse"),
        gate,
        chat_answer("It is **the lighthouse**.\nSee the passage."),
    ]
    scroller(page).hover()
    page.mouse.wheel(0, 333)
    page.wait_for_timeout(500)
    place = page.evaluate(TOP_LINE_WORD)
    assert place > 0

    chat.ask("Where was the light?")
    turn = chat.turn(0)
    expect(turn.locator(".spinner")).to_be_visible()
    expect(turn.locator(".book-chat-progress")).to_have_text('Searching the book for "lighthouse"…')
    expect(chat.send).to_be_disabled()
    expect(chat.stop).to_be_enabled()
    gate.set()

    expect(chat.answer(0)).to_have_text("It is the lighthouse.See the passage.")
    expect(chat.answer(0).locator("b")).to_have_text("the lighthouse")
    passage = turn.locator(".book-chat-passage")
    expect(passage).to_have_count(1)
    expect(passage).to_have_text(re.compile(r"^p\. 1: “.*lighthouse.*”$"))
    expect(chat.back).to_be_hidden()

    passage.click()
    chat.reader.expect_page(1)
    expect(page.locator("#word-100")).to_have_text("lighthouse")
    assert page.evaluate(TOP_LINE_WORD) <= 100
    top_line = page.evaluate(
        """() => {
          const area = document.getElementById('book-page-scroller').getBoundingClientRect();
          const word = document.getElementById('word-100').getBoundingClientRect();
          return word.top - area.top < word.height;
        }"""
    )
    assert top_line
    expect(chat.back).to_be_visible()
    expect(chat.back).to_have_text("Back to where you were")
    turns_box = chat.root.locator(".book-chat-turns").bounding_box()
    back_box, subject_box = chat.back.bounding_box(), chat.subject.bounding_box()
    assert turns_box["y"] + turns_box["height"] <= back_box["y"] + 1
    assert back_box["y"] + back_box["height"] <= subject_box["y"] + 1

    chat.back.click()
    chat.reader.expect_page(3)
    expect(chat.back).to_be_hidden()
    page.wait_for_function(f"() => ({TOP_LINE_WORD})() === {place}")
    expect(chat.turns).to_have_count(1)


def test_another_jump_hides_the_way_back(chat: BookChatTab, fake_book_chat_pool):
    page = chat.page
    fake_book_chat_pool.script = [
        chat_tool_call("find_text", text="lighthouse"),
        chat_answer("Here."),
    ]
    chat.ask("Where?")
    chat.turn(0).locator(".book-chat-passage").click()
    expect(chat.back).to_be_visible()
    chat.reader.go_to_page(2)
    chat.reader.expect_page(2)
    expect(chat.back).to_be_hidden()


def test_a_failed_jump_says_the_passage_could_not_be_opened(
    logged_in_page: Page, server_url: str, long_book, fake_book_chat_pool
):
    page = logged_in_page
    # The book is not on the device: its pages come one by one.
    page.route("**/api/books/*/text*", lambda route: route.fulfill(status=404, body="{}"))
    chat = BookChatTab(ReaderPage(page, server_url).open(long_book.code, page=3)).open()
    fake_book_chat_pool.script = [
        chat_tool_call("find_text", text="lighthouse"),
        chat_answer("Here."),
    ]
    chat.ask("Where?")
    page.route("**/page?*", lambda route: route.fulfill(status=404, body="gone"))
    chat.turn(0).locator(".book-chat-passage").click()
    expect(chat.turn(0).locator(".book-chat-jump-failed")).to_have_text(
        "Could not open this passage."
    )
    expect(chat.back).to_be_hidden()
    assert chat.reader.page_number() == 3


def test_turns_past_the_screen_are_marked_not_sent_and_update_live(chat: BookChatTab):
    page = chat.page
    chat.ask("On page three")
    expect(chat.answer(0)).to_have_text("Answer 1")
    expect(chat.unsent_mark(0)).to_be_hidden()

    turn_page(chat.reader, "#prev-button", 2)
    expect(chat.unsent_mark(0)).to_be_visible()
    expect(chat.unsent_mark(0)).to_have_text("Not sent to the AI")
    body = chat.ask("On page two")
    assert body["turns"] == []
    expect(chat.answer(1)).to_have_text("Answer 2")

    turn_page(chat.reader, "#next-button", 3)
    expect(chat.unsent_mark(0)).to_be_hidden()
    expect(chat.unsent_mark(1)).to_be_hidden()


def test_an_error_shows_the_server_alert_with_retry(chat: BookChatTab, fake_book_chat_pool):
    fake_book_chat_pool.script = [
        NoLLMAvailableError("none", reason="timeout"),
        NoLLMAvailableError("none", reason="timeout"),
        chat_answer("Now it works."),
    ]
    chat.ask("Who?")
    turn = chat.turn(0)
    expect(turn.locator(".alert")).to_contain_text("busy right now")
    turn.locator(".book-chat-retry").click()
    expect(chat.answer(0)).to_have_text("Now it works.")
    expect(turn.locator(".alert")).to_have_count(0)


def test_stop_keeps_the_question_marked_stopped_with_retry(chat: BookChatTab, fake_book_chat_pool):
    gate = fake_book_chat_pool.gate()
    fake_book_chat_pool.script = [gate, chat_answer("Too late.")]
    chat.ask("Who?")
    expect(chat.stop).to_be_enabled()
    chat.stop.click()
    turn = chat.turn(0)
    expect(turn.locator(".book-chat-note")).to_have_text("Stopped")
    gate.set()
    turn.locator(".book-chat-retry").click()
    expect(chat.answer(0)).to_have_text("Answer 2")


def test_a_refused_question_goes_back_into_the_field_in_red(chat: BookChatTab, fake_book_chat_pool):
    expect(chat.field).to_have_attribute("maxlength", "1000")
    question = "q" * 1001
    chat.field.evaluate(
        "(field, value) => { field.value = value; field.dispatchEvent(new Event('input')); }",
        question,
    )
    chat.field.press("Enter")
    expect(chat.refusal).to_be_visible()
    expect(chat.refusal).to_have_css("color", "rgb(165, 40, 27)")
    expect(chat.field).to_have_value(question)
    expect(chat.turns).to_have_count(0)
    expect(chat.root.locator(".book-chat-retry")).to_have_count(0)
    assert fake_book_chat_pool.calls == []


def test_search_wikipedia_sets_the_flag_and_warns_only_with_spoilers_off(chat: BookChatTab):
    expect(chat.web_warning).to_be_hidden()
    chat.web.check()
    expect(chat.web_warning).to_have_text(
        ". The AI may know the ending, and Wikipedia may reveal it."
    )
    chat.spoilers.check()
    expect(chat.web_warning).to_be_hidden()
    chat.spoilers.uncheck()
    body = chat.ask("Is it famous?")
    assert body["web"] is True
    assert body["spoilers"] is False
    expect(chat.answer(0)).to_have_text("Answer 1")


def test_new_chat_empties_the_turns_and_keeps_the_flags(chat: BookChatTab):
    chat.spoilers.check()
    chat.ask("One")
    expect(chat.answer(0)).to_have_text("Answer 1")
    chat.field.fill("draft")
    chat.new_chat.click()
    expect(chat.turns).to_have_count(0)
    expect(chat.field).to_have_value("")
    expect(chat.spoilers).to_be_checked()


def test_closing_an_older_popup_keeps_the_newest_as_the_subject(chat: BookChatTab):
    reader, page = chat.reader, chat.page
    reader.click_word("p3w5")
    reader.click_word("p3w20")
    expect(page.locator("span.translation-span")).to_have_count(2)
    expect(chat.subject).to_have_text("p3w20")

    page.locator("#translation-word-5 .translation-text").click()
    expect(page.locator("span.translation-span")).to_have_count(1)
    expect(chat.subject).to_have_text("p3w20")

    page.locator("#translation-word-20 .translation-text").click()
    expect(chat.subject).to_have_text("the text on screen")


@pytest.fixture
def book_link(long_book) -> None:
    first = BookPage.objects.get(book=long_book, number=1)
    first.content = long_page_text(1, {3: '<a href="target.html">golink</a>', 100: "lighthouse"})
    first.word_slices = None
    first.save()
    long_book.anchor_map = {"target.html": {"page": 2}}
    long_book.save()
    cache.clear()


def test_a_jump_through_a_book_link_hides_the_way_back(
    book_link, chat: BookChatTab, fake_book_chat_pool
):
    page = chat.page
    fake_book_chat_pool.script = [
        chat_tool_call("find_text", text="lighthouse"),
        chat_answer("Here."),
    ]
    chat.ask("Where?")
    chat.turn(0).locator(".book-chat-passage").click()
    chat.reader.expect_page(1)
    expect(chat.back).to_be_visible()

    scroller(page).evaluate("element => { element.scrollTop = 0; }")
    page.locator("#words-container a[data-href]").click()
    chat.reader.expect_page(2)
    expect(chat.back).to_be_hidden()


@pytest.mark.parametrize(
    "size",
    [
        {"width": 390, "height": 760},
        {"width": 800, "height": 600},
        {"width": 667, "height": 375},
        {"width": 844, "height": 390},
    ],
    ids=lambda size: f"{size['width']}x{size['height']}",
)
def test_the_field_is_wide_and_short_windows_scroll_the_whole_chat(
    long_reader: ReaderPage, fake_book_chat_pool, fake_stream, size
):
    page = long_reader.page
    page.set_viewport_size(size)
    chat = BookChatTab(long_reader).open()
    answer = "\n".join(f"Line {index} of the answer." for index in range(30))
    fake_book_chat_pool.script = [chat_answer(answer)]
    chat.ask("Tell me")
    expect(chat.answer(0)).to_contain_text("Line 29 of the answer.")

    panel = page.get_by_role("region", name="Reader panel").bounding_box()
    field = chat.field.bounding_box()
    turns = chat.root.locator(".messages").bounding_box()
    assert field["width"] >= 200
    assert field["y"] >= turns["y"] + turns["height"] - 1
    send, new_chat = chat.send.bounding_box(), chat.new_chat.bounding_box()
    assert send["x"] >= field["x"] + field["width"]
    assert new_chat["y"] + new_chat["height"] <= field["y"] + 1
    for box in (send, new_chat):
        assert box["x"] + box["width"] <= panel["x"] + panel["width"]
        assert box["x"] + box["width"] <= size["width"]

    if size["height"] < 500:
        chat.answer(0).locator("br").first.scroll_into_view_if_needed()
        expect(chat.answer(0)).to_be_in_viewport()
        chat.field.scroll_into_view_if_needed()
        expect(chat.field).to_be_in_viewport(ratio=1)
        expect(chat.send).to_be_in_viewport(ratio=1)
