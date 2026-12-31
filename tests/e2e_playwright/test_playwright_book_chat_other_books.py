import pytest
from playwright.sync_api import Page, expect

from lexiflux.language.book_chat import catalog_index, look_inside
from lexiflux.language.book_chat.meaning import runtime
from lexiflux.models import Book
from tests.calibre_fakes import FakeCalibre
from tests.e2e_playwright.fakes import chat_answer, chat_tool_call
from tests.e2e_playwright.pages import ReaderPage
from tests.e2e_playwright.test_playwright_book_chat import BookChatTab

pytestmark = pytest.mark.django_db(transaction=True)

LIGHTHOUSE = (
    b"The Lighthouse Keeper\n\nMarta climbed the lighthouse stairs every evening.\n\n"
    b"In the end Marta sold the lighthouse and sailed to Lisbon."
)


@pytest.fixture
def calibre_library(tmp_path, monkeypatch, single_user):  # noqa: ARG001
    library = FakeCalibre(tmp_path / "calibre").use(monkeypatch)
    library.add(9, "Ocean Song", ("Ada Bell",), ("eng",), {"TXT": LIGHTHOUSE})
    monkeypatch.setattr(look_inside, "JOBS", look_inside.Jobs())
    monkeypatch.setattr(runtime, "supported", lambda: False)
    return library


@pytest.fixture
def chat(logged_in_page: Page, server_url: str, long_book, fake_book_chat_pool) -> BookChatTab:
    reader = ReaderPage(logged_in_page, server_url).open(long_book.code, page=3)
    return BookChatTab(reader).open()


@pytest.mark.usefixtures("calibre_library")
def test_look_inside_reads_the_calibre_book_and_asks_again(chat: BookChatTab, fake_book_chat_pool):
    fake_book_chat_pool.script = [
        chat_tool_call("find_book", title="Ocean Song"),
        chat_answer("From what I know, it is about a lighthouse."),
        chat_tool_call("find_text", text="Lisbon", book="B1"),
        chat_answer("Marta sails to Lisbon."),
    ]

    chat.ask("How does Ocean Song end?")

    offer = chat.turn(0).locator(".book-chat-offer")
    expect(offer.locator(".book-chat-offer-line")).to_have_text(
        "“Ocean Song” by Ada Bell is in your Calibre library."
    )
    add = offer.get_by_label("Also add to the lexiflux library")
    expect(add).not_to_be_checked()
    with chat.page.expect_request("**/book/ask") as again:
        offer.get_by_role("button", name="Look inside").click()

    assert again.value.post_data_json["calibre_id"] == 9
    assert again.value.post_data_json["question"] == "How does Ocean Song end?"
    expect(offer.locator(".book-chat-offer-line")).to_have_text("Read — asked again below")
    expect(chat.turn(1).locator(".book-chat-asked-again")).to_have_text(
        "Asked again with “Ocean Song”"
    )
    expect(chat.answer(1)).to_have_text("Marta sails to Lisbon.")
    entry = chat.turn(1).locator(".book-chat-passages li")
    expect(entry).to_have_count(1)
    expect(entry).to_contain_text("Ocean Song — ")
    expect(entry.locator("a, button")).to_have_count(0)
    assert Book.objects.get(title="Ocean Song").archived


@pytest.mark.usefixtures("calibre_library")
def test_chat_can_search_calibre_directly(chat: BookChatTab, fake_book_chat_pool):
    fake_book_chat_pool.script = [
        chat_tool_call("search_calibre"),
        chat_tool_call("find_text", text="Marta", book="C9"),
        chat_tool_call("read_passage", hit="H1"),
        chat_answer("Marta sails to Lisbon."),
    ]
    chat.ask("Check my Calibre books for a story about a lighthouse. Where does Marta go?")
    expect(chat.answer(0)).to_have_text("Marta sails to Lisbon.")
    expect(chat.turn(0).locator(".book-chat-other-passage").first).to_contain_text("Ocean Song")
    expect(chat.turn(0).locator(".book-chat-offer")).to_have_count(0)
    assert "Lisbon" in fake_book_chat_pool.calls[-1]["messages"][-1]["content"]
    book = Book.objects.get(title="Ocean Song")
    assert book.archived and not book.public and book.owner_id is not None


def test_recommendation_to_passage(
    calibre_library, chat: BookChatTab, fake_book_chat_pool, monkeypatch
):
    monkeypatch.setattr(runtime, "supported", lambda: True)
    catalog_index.WORKER.step(calibre_library.library)
    assert not Book.objects.filter(title="Ocean Song").exists()
    fake_book_chat_pool.script = [
        chat_tool_call("recommend_books", query="a lighthouse keeper who sails away"),
        chat_tool_call("find_text", book="C9", text="Marta"),
        chat_tool_call("read_passage", hit="H1"),
        chat_answer("In Ocean Song, Marta sails to Lisbon."),
    ]
    chat.ask("Find a story about a lighthouse and check where the keeper goes.")
    expect(chat.answer(0)).to_have_text("In Ocean Song, Marta sails to Lisbon.")
    messages = fake_book_chat_pool.calls[1]["messages"]
    assert "C9: “Ocean Song”" in messages[-1]["content"]
    assert "Lisbon" in fake_book_chat_pool.calls[-1]["messages"][-1]["content"]
    assert Book.objects.get(title="Ocean Song").archived
