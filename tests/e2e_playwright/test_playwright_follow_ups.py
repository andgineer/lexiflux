import pytest
from llmbroker import NoLLMAvailableError
from playwright.sync_api import expect

from lexiflux.language.follow_up import MAX_QUESTION_CHARS
from tests.e2e_playwright.pages import ReaderPage

pytestmark = pytest.mark.django_db(transaction=True)


def _chat(reader: ReaderPage, number: int = 1):
    return reader.page.locator(f"#lexical-chat-{number}")


def _ask(reader: ReaderPage, question: str) -> None:
    chat = _chat(reader)
    chat.locator(".follow-up-field").fill(question)
    chat.locator(".follow-up-field").press("Enter")


def test_a_conversation_under_the_article_streams_and_carries_its_earlier_turns(
    reader: ReaderPage, fake_stream, fake_follow_up_pool
):
    fake_stream.scripts["page"] = ["<b>page</b> — страница"]
    gate = fake_follow_up_pool.gate()
    fake_follow_up_pool.scripts = [["It means ", gate, "a sheet."], ["Pages."]]
    panel, chat = reader.panel(1), _chat(reader)

    reader.open_article("page")
    expect(panel).to_have_text("page — страница")
    turns = chat.locator(".follow-up-turn")

    _ask(reader, "What does it mean?")
    expect(turns.nth(0).locator(".follow-up-question")).to_have_text("What does it mean?")
    expect(turns.nth(0).locator(".follow-up-answer")).to_have_text("It means")
    expect(chat.locator(".follow-up-send")).to_be_disabled()
    gate.set()
    expect(turns.nth(0).locator(".follow-up-answer")).to_have_text("It means a sheet.")
    expect(turns.nth(0)).to_have_attribute("data-state", "done")

    _ask(reader, "And the plural?")
    expect(turns.nth(1).locator(".follow-up-answer")).to_have_text("Pages.")

    first, second = fake_follow_up_pool.prompts
    assert 'The selected wording: "page"' in first
    assert "=== Article ===\npage — страница\n" in first
    assert "Question 1: What does it mean?\nYour answer 1: It means a sheet." in second
    expect(panel).to_have_text("page — страница")
    assert len(fake_stream.requests) == 1


def test_a_pool_that_cannot_answer_keeps_the_question_and_retry_fills_its_place(
    reader: ReaderPage, fake_stream, fake_follow_up_pool
):
    fake_follow_up_pool.scripts = [[NoLLMAvailableError("none", reason="timeout")], ["Answer."]]
    chat = _chat(reader)
    reader.open_article("page")
    expect(reader.panel(1)).to_have_text("Article about page")

    _ask(reader, "Why?")
    turn = chat.locator(".follow-up-turn")
    expect(turn.locator(".alert")).to_contain_text("busy right now")
    turn.locator(".follow-up-retry").click()

    expect(turn).to_have_count(1)
    expect(turn.locator(".follow-up-answer")).to_have_text("Answer.")
    expect(turn.locator(".alert")).to_have_count(0)


def test_a_question_too_long_goes_back_into_the_field_with_its_limit(
    reader: ReaderPage, fake_stream, fake_follow_up_pool
):
    chat = _chat(reader)
    reader.open_article("page")
    expect(reader.panel(1)).to_have_text("Article about page")
    question = "q" * (MAX_QUESTION_CHARS + 1)

    _ask(reader, question)

    expect(chat.locator(".follow-up-refusal")).to_contain_text(str(MAX_QUESTION_CHARS))
    expect(chat.locator(".follow-up-field")).to_have_value(question)
    expect(chat.locator(".follow-up-turn")).to_have_count(0)
    assert fake_follow_up_pool.prompts == []


def test_a_new_selection_ends_the_conversation(
    reader: ReaderPage, fake_stream, fake_follow_up_pool
):
    chat = _chat(reader)
    reader.open_article("page")
    expect(reader.panel(1)).to_have_text("Article about page")
    _ask(reader, "Why?")
    expect(chat.locator(".follow-up-answer")).to_have_text("Reply 1")

    reader.open_article("Content")

    expect(reader.panel(1)).to_have_text("Article about Content")
    expect(chat.locator(".follow-up-turn")).to_have_count(0)
    expect(chat.locator(".follow-up-field")).to_have_value("")


def test_a_site_panel_has_no_question_field(reader: ReaderPage, fake_stream):
    reader.open_article("page", "glosbe")
    expect(reader.panel(4).get_by_role("button", name="Open in separate window")).to_be_visible()
    assert reader.page.locator("#lexical-chat-4").count() == 0
    assert reader.page.locator("#lexical-chat-1").count() == 1
