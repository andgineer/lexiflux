import json
from types import SimpleNamespace
from unittest.mock import patch

import allure
import httpx
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from llmbroker import (
    LLMTimeoutError,
    NoLLMAvailableError,
    StreamInterruptedError,
    StreamReplacementError,
)

from lexiflux.language.follow_up import (
    FOLLOW_UP,
    MAX_FOLLOW_UP_PROMPT_CHARS,
    MAX_QUESTION_CHARS,
    Exchange,
    FollowUpRefusedError,
    follow_up_prompt,
    follow_up_request,
    reading_text,
    stream_follow_up,
)
from lexiflux.language.llm import ArticleError, ArticleEvent
from lexiflux.models import LanguagePreferences, TranslationHistory
from tests.conftest import USER_PASSWORD, article_id
from tests.test_llm import FakeLLMs

ARTICLE_HTML = (
    "<b>make out</b> — разглядеть, различить\n"
    "<table><tr><td>made out</td><td>разглядел</td></tr>"
    "<tr><td>making out</td><td>различая</td></tr></table>\n"
    "Пример: She made out a shape in the fog.<br>Она различила силуэт в тумане.\n"
    "&lt;i&gt; stays as the reader sees it"
)

pytestmark = [allure.epic("AI articles"), allure.feature("Follow-up questions")]


def _request(question="Что это значит?", exchanges=(), **changes):
    values = {
        "word": "made out",
        "sentence": "She made out a shape in the fog.",
        "text_language": "English",
        "user_language": "Russian",
        "article_title": "In depth",
        "article": ARTICLE_HTML,
        "question": question,
        "exchanges": exchanges,
        "user": SimpleNamespace(id=7),
    } | changes
    return follow_up_request(**values)


@pytest.fixture
def fake():
    holder = {"llms": FakeLLMs()}
    with patch("lexiflux.language.follow_up.llms_for", side_effect=lambda user: holder["llms"]):
        yield holder


class TestReadingText:
    def test_a_table_reads_one_row_per_line_with_its_cells_side_by_side(self):
        text = reading_text(ARTICLE_HTML)

        assert "разглядеть, различить\nmade out | разглядел\nmaking out | различая\n" in text

    def test_tags_go_and_line_breaks_stay(self):
        text = reading_text(ARTICLE_HTML)

        assert text.startswith("make out — разглядеть")
        assert "the fog.\nОна различила" in text
        assert "<b>" not in text
        assert "<td>" not in text

    def test_escaped_markup_stays_the_text_the_reader_sees(self):
        assert "<i> stays as the reader sees it" in reading_text(ARTICLE_HTML)


class TestPrompt:
    def test_the_prompt_carries_every_part_in_reading_order(self):
        exchanges = (
            Exchange("А в прошлом времени?", "made out"),
            Exchange("А отрицание?", "didn't make out"),
        )

        prompt = follow_up_prompt(_request("А второй ответ верный?", exchanges))

        order = [
            'The selected wording: "made out"',
            'Its place in the text: "She made out a shape in the fog."',
            "=== In depth ===\nmake out — разглядеть, различить\n",
            "=== END OF In depth ===",
            "Question 1: А в прошлом времени?\nYour answer 1: made out",
            "Question 2: А отрицание?\nYour answer 2: didn't make out",
            "=== END OF EARLIER QUESTIONS ===",
            "=== THE LEARNER'S QUESTION NOW ===\nА второй ответ верный?\n",
        ]
        positions = [prompt.index(part) for part in order]
        assert positions == sorted(positions)
        assert "A learner of English" in prompt
        assert prompt.endswith(
            "WRITE YOUR ENTIRE ANSWER IN Russian. Plain text only: no Markdown, no HTML, no\n"
            "headings.",
        )

    def test_without_turns_or_a_longer_sentence_those_parts_are_left_out(self):
        prompt = follow_up_prompt(_request(sentence="made out"))

        assert "EARLIER QUESTIONS" not in prompt
        assert "Its place in the text" not in prompt

    def test_a_turn_without_its_reply_never_reaches_the_prompt(self):
        req = _request(exchanges=[Exchange("Первый?", "Ответ."), Exchange("Оборванный?", "  ")])

        assert req.exchanges == (Exchange("Первый?", "Ответ."),)

    def test_braces_in_the_readers_text_are_not_taken_for_placeholders(self):
        prompt = follow_up_prompt(_request("Что значит {question} и {user_language}?"))

        assert "Что значит {question} и {user_language}?" in prompt

    def test_an_empty_question_is_refused(self):
        with pytest.raises(FollowUpRefusedError, match="Type a question"):
            follow_up_prompt(_request("   "))

    def test_a_question_over_the_limit_is_refused_with_the_limit(self):
        with pytest.raises(FollowUpRefusedError) as refused:
            follow_up_prompt(_request("а" * (MAX_QUESTION_CHARS + 1)))

        assert str(MAX_QUESTION_CHARS) in str(refused.value)
        assert not refused.value.too_large

    def test_an_oversized_conversation_is_refused_with_its_size_and_the_limit(self):
        long_reply = "а" * MAX_FOLLOW_UP_PROMPT_CHARS

        with pytest.raises(FollowUpRefusedError) as refused:
            follow_up_prompt(_request(exchanges=[Exchange("Вопрос?", long_reply)]))

        assert refused.value.too_large
        assert str(MAX_FOLLOW_UP_PROMPT_CHARS) in str(refused.value)


class TestStream:
    def test_the_pool_streams_the_reply(self, fake):
        fake["llms"] = FakeLLMs(script=["При", "вет"])
        req = _request()

        events = list(stream_follow_up(req, "the prompt"))

        assert events == [ArticleEvent.delta("При"), ArticleEvent.delta("вет")]
        assert fake["llms"].calls == [
            ("stream", "the prompt", {"operation": FOLLOW_UP, "fastest_of": 2, "wait": 25}),
        ]
        assert fake["llms"].streams[0].closed

    def test_text_a_whole_answer_beat_is_replaced_by_that_answer(self, fake):
        replacement = StreamReplacementError(
            "lost the race",
            replacement=SimpleNamespace(text="whole reply"),
            streamed_llm_name="slow",
        )
        fake["llms"] = FakeLLMs(script=["draft", replacement])

        events = list(stream_follow_up(_request(), "prompt"))

        assert events == [ArticleEvent.delta("draft"), ArticleEvent.replace("whole reply")]

    @pytest.mark.parametrize(
        "error",
        [
            StreamInterruptedError("died", llm_name="x"),
            LLMTimeoutError("wait ran out"),
            httpx.ReadError("connection reset"),
        ],
    )
    def test_a_reply_that_breaks_off_keeps_its_text_and_ends_cut_off(self, fake, error):
        fake["llms"] = FakeLLMs(script=["partial", error])

        events = list(stream_follow_up(_request(), "prompt"))

        assert events[0] == ArticleEvent.delta("partial")
        assert (events[1].event, events[1].kind) == ("error", ArticleError.CUT_OFF)

    def test_a_busy_pool_is_explained_and_never_a_paid_call(self, fake):
        fake["llms"] = FakeLLMs(script=[NoLLMAvailableError("none", reason="timeout")])

        (event,) = stream_follow_up(_request(), "prompt")

        assert (event.event, event.kind) == ("error", ArticleError.BUSY)
        assert [call[0] for call in fake["llms"].calls] == ["stream"]

    def test_a_reader_who_leaves_mid_reply_closes_the_pool_stream(self, fake):
        fake["llms"] = FakeLLMs(script=["one", "two", "three"])
        events = stream_follow_up(_request(), "prompt")

        assert next(events) == ArticleEvent.delta("one")
        events.close()

        assert fake["llms"].streams[0].closed


def _body(book, lexical_article=2, question="Что это значит?", **extra):
    return {
        "book_code": book.code,
        "book_page_number": 1,
        "word_ids": "2",
        "lexical_article": article_id(book, lexical_article),
        "article": ARTICLE_HTML,
        "question": question,
        **extra,
    }


def _post(client, body):
    return client.post(
        reverse("ask_follow_up"),
        data=json.dumps(body) if not isinstance(body, str) else body,
        content_type="application/json",
    )


def _events(response):
    body = b"".join(response.streaming_content).decode("utf-8")
    return [json.loads(line) for line in body.splitlines()]


@pytest.fixture
def asking(client, user, book, fake):
    client.force_login(user)
    LanguagePreferences.get_or_create_language_preferences(user=user, language=book.language)
    return fake


@pytest.mark.django_db
class TestEndpoint:
    def test_the_pool_is_asked_the_prompt_built_from_the_page_and_the_panel(
        self, client, book, asking
    ):
        asking["llms"] = FakeLLMs(script=["Это ", "значит"])
        exchanges = [{"question": "Первый?", "answer": "Ответ."}]

        response = _post(client, _body(book, exchanges=exchanges))
        events = _events(response)

        assert response.status_code == 200
        assert response["Content-Type"] == "application/x-ndjson"
        assert response["Cache-Control"] == "no-cache"
        assert events == [
            {"event": "delta", "text": "Это "},
            {"event": "delta", "text": "значит"},
            {"event": "done"},
        ]
        ((name, prompt, kwargs),) = asking["llms"].calls
        assert (name, kwargs["operation"]) == ("stream", FOLLOW_UP)
        assert 'The selected wording: "page"' in prompt
        assert 'Its place in the text: "Content of page 1"' in prompt
        assert "=== In depth ===\nmake out — разглядеть" in prompt
        assert "Question 1: Первый?\nYour answer 1: Ответ." in prompt
        assert "A learner of English" in prompt

    def test_an_article_on_a_paid_model_is_still_asked_about_on_the_pool(
        self, client, book, asking
    ):
        # Panel 2 is In depth on Sol: explaining what is on screen is not worth a paid call.
        _events(_post(client, _body(book, lexical_article=2)))

        assert [call[0] for call in asking["llms"].calls] == ["stream"]

    def test_a_pool_error_ends_the_stream_with_its_alert(self, client, book, asking):
        asking["llms"] = FakeLLMs(script=[NoLLMAvailableError("none", reason="timeout")])

        events = _events(_post(client, _body(book)))

        assert [event["event"] for event in events] == ["error", "done"]
        assert events[0]["kind"] == ArticleError.BUSY
        assert "busy" in events[0]["html"]

    def test_a_question_over_the_limit_is_refused_before_any_model_is_asked(
        self, client, book, asking
    ):
        response = _post(client, _body(book, question="а" * (MAX_QUESTION_CHARS * 5)))

        assert response.status_code == 400
        assert str(MAX_QUESTION_CHARS) in response.json()["error"]
        assert asking["llms"].calls == []

    def test_a_conversation_too_long_to_ask_about_is_refused_with_413(self, client, book, asking):
        exchanges = [{"question": "Вопрос?", "answer": "а" * MAX_FOLLOW_UP_PROMPT_CHARS}]

        response = _post(client, _body(book, exchanges=exchanges))

        assert response.status_code == 413
        assert str(MAX_FOLLOW_UP_PROMPT_CHARS) in response.json()["error"]
        assert asking["llms"].calls == []

    def test_a_site_panel_takes_no_questions(self, client, book, asking):
        response = _post(client, _body(book, lexical_article=4))

        assert response.status_code == 400
        assert asking["llms"].calls == []

    def test_a_panel_that_does_not_exist_is_not_found(self, client, book, asking):
        assert _post(client, _body(book) | {"lexical_article": 99999}).status_code == 404

    @pytest.mark.parametrize("body", ["not json", {"question": "only this"}])
    def test_a_body_that_cannot_be_read_is_refused(self, client, asking, body):
        response = _post(client, body)

        assert response.status_code == 400
        assert response.json()["error"]

    @pytest.mark.parametrize("word_ids", [None, "", "a", "1.", "999", "-1", "1.999", "1.999.2"])
    def test_word_ids_that_are_not_on_the_page_are_refused(self, client, book, asking, word_ids):
        response = _post(client, _body(book) | {"word_ids": word_ids})

        assert response.status_code == 400
        assert "Reload the page." in response.json()["error"]
        assert asking["llms"].calls == []

    def test_get_is_not_allowed(self, client, asking):
        assert client.get(reverse("ask_follow_up")).status_code == 405

    def test_asking_records_no_translation_history(self, client, book, asking):
        _events(_post(client, _body(book)))

        assert not TranslationHistory.objects.exists()

    def test_requires_login(self, client, book):
        response = _post(client, _body(book))

        assert response.status_code in (302, 401, 403)

    def test_a_private_book_of_another_user_is_refused(self, client, book, fake):
        other = get_user_model().objects.create_user(
            username="reader", email="reader@example.com", password=USER_PASSWORD, is_approved=True
        )
        client.force_login(other)

        response = _post(client, _body(book))

        assert response.status_code == 403
        assert fake["llms"].calls == []
