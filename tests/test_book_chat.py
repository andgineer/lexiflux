import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

import allure
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from llmbroker import (
    AuthError,
    LLMTimeoutError,
    MissingKeyError,
    NoLLMAvailableError,
    ProviderError,
)

from lexiflux.language import key_store
from lexiflux.language.book_chat import chat, tools
from lexiflux.language.book_chat.book_text import ScopeRefusedError, WordPos
from lexiflux.language.book_chat.chat import NO_ROOM, ask_book
from lexiflux.language.book_chat.evidence import Evidence, Hit, PassageRead
from lexiflux.language.book_chat.prompt import (
    SELECTION_CLOSE,
    SELECTION_OPEN,
    SPOILERS_OFF,
    SPOILERS_ON,
    BookChatRefusedError,
    BookChatRequest,
    Turn,
    messages_size,
    turn_prompt,
)
from lexiflux.language.book_chat.scope import resolve_scope
from lexiflux.language.book_chat.tools import ToolContext, find_text, read_passage
from lexiflux.language.llm import ArticleError
from lexiflux.models import Author, Book, BookPage, Language, LanguagePreferences
from tests.conftest import USER_PASSWORD

pytestmark = [allure.epic("AI articles"), allure.feature("Book chat")]

PAGE_1 = (
    "<h2>Chapter One</h2><p>Arthur walked into the office of Mr Grimble at the harbour. "
    "Grimble looked at his hands and said that the night porter had fled to Brest. "
    "So Grimble offered Arthur the job of night porter, and Arthur took it.</p>"
)
PAGE_2 = (
    "<h2>The Night Shift</h2><p>Arthur worked every night at the harbour gate. "
    "He watched the ships and counted the lamps along the quay. "
    "Nothing happened for weeks, and Arthur grew bored of the lamps.</p>"
    "<h2>The Fire</h2><p>Then the zeppelin Quazzlethorpe exploded above the harbour, "
    "and Arthur ran.</p>"
)
PAGE_3 = "<p>Grimble fired Arthur after the Quazzlethorpe fire and the lamps went dark.</p>"
FUTURE = ("zeppelin", "Quazzlethorpe", "The Fire", "fired Arthur")


def word_index(page, text, occurrence=1):
    seen = 0
    for index, (start, end) in enumerate(page.words):
        if page.content[start:end] == text:
            seen += 1
            if seen == occurrence:
                return index
    raise AssertionError(f"no word {text!r} on page {page.number}")


@pytest.fixture
def arthur_book(db_init, user):
    book = Book.objects.create(
        title="The Porter",
        author=Author.objects.create(name="Unpublished Writer"),
        language=Language.objects.get(name="English"),
        code="the-porter",
        owner=user,
    )
    for number, content in enumerate([PAGE_1, PAGE_2, PAGE_3], start=1):
        BookPage.objects.create(book=book, number=number, content=content)
    fire = word_index(page(book, 2), "The", 2)
    book.toc = [["Chapter One", 1, 0], ["The Night Shift", 2, 0], ["The Fire", 2, fire]]
    book.save()
    return book


def page(book, number):
    return BookPage.objects.get(book=book, number=number)


def cutoff(book):
    """The reader's last visible word: "lamps." just before the chapter with the explosion."""
    return word_index(page(book, 2), "lamps", 2)


def add_page(book, number, content):
    return BookPage.objects.create(book=book, number=number, content=content)


def numbered_words(count, prefix="w"):
    return [f"{prefix}{number:04d}" for number in range(count)]


def scope_at_cutoff(book, *, spoilers=False, selection=None):
    return resolve_scope(book, 2, (0, cutoff(book)), selection, spoilers=spoilers)


def make_request(scope, question="How did Arthur get this job?", turns=(), user=None):
    return BookChatRequest(
        scope=scope,
        title="The Porter",
        author="Unpublished Writer",
        text_language="English",
        user_language="Russian",
        question=question,
        turns=tuple(turns),
        user=user or SimpleNamespace(id=7),
    )


def reply(text="", calls=()):
    return SimpleNamespace(text=text, tool_calls=list(calls) or None)


def call(name, call_id=None, **args):
    return {
        "id": call_id or f"id-{name}-{json.dumps(args, sort_keys=True)}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


POOL_CHAT_ARGUMENTS = {"tools", "operation", "fastest_of", "wait"}


class FakeChatLLMs:
    def __init__(self, script=()):
        self.script = list(script)
        self.calls = []

    def __getattr__(self, name):
        raise AssertionError(f"only the free pool's chat may be used, not `{name}`")

    def chat(self, messages, **kwargs):
        assert set(kwargs) <= POOL_CHAT_ARGUMENTS, f"not a free pool call: {kwargs}"
        self.calls.append({"messages": copy.deepcopy(messages), **kwargs})
        if not self.script:
            raise AssertionError("the model was asked more often than the test scripted")
        item = self.script.pop(0)
        if callable(item):
            item = item(messages)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture
def fake():
    holder = {"llms": FakeChatLLMs()}
    with patch(
        "lexiflux.language.book_chat.chat.llms_for",
        side_effect=lambda user: holder["llms"],
    ):
        yield holder


def run_question(req):
    return list(ask_book(req, turn_prompt(req)))


def outbound(llms):
    return "\n".join(json.dumps(c["messages"], ensure_ascii=False) for c in llms.calls)


def tool_results(messages):
    return {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}


def user_message(req):
    return turn_prompt(req).messages()[-1]["content"]


def context(scope):
    return ToolContext(text=scope.text, evidence=Evidence())


def commit(ctx, result):
    ctx.evidence.commit(result)
    return result


class TestLimit:
    def test_the_limit_is_the_last_visible_word(self, arthur_book):
        scope = scope_at_cutoff(arthur_book)

        assert scope.last_word == WordPos(2, cutoff(arthur_book))
        assert scope.text.limit == WordPos(2, cutoff(arthur_book))

    def test_a_selection_never_moves_the_limit(self, arthur_book):
        ships = word_index(page(arthur_book, 2), "ships")
        scope = scope_at_cutoff(arthur_book, selection=(ships, ships))

        assert scope.text.limit == WordPos(2, cutoff(arthur_book))
        assert "grew bored of the lamps" in user_message(make_request(scope))

    @pytest.mark.parametrize("selection", [(0, 0), (3, 100)])
    def test_a_selection_not_inside_the_visible_range_is_ignored(self, arthur_book, selection):
        last = len(page(arthur_book, 2).words) - 1
        selection = (selection[0], min(selection[1], last))
        scope = resolve_scope(arthur_book, 2, (1, cutoff(arthur_book)), selection, spoilers=False)

        assert scope.selection is None
        assert SELECTION_OPEN not in user_message(make_request(scope))

    def test_a_page_without_words_takes_the_last_word_of_the_nearest_earlier_page(
        self, arthur_book
    ):
        add_page(arthur_book, 4, '<p><img src="x.png"></p>')
        add_page(arthur_book, 5, "<p></p>")
        last = len(page(arthur_book, 3).words) - 1

        scope = resolve_scope(arthur_book, 5, None, None, spoilers=False)

        assert scope.last_word == WordPos(3, last)
        assert scope.text.limit == WordPos(3, last)

    def test_a_missing_visible_range_takes_the_limit_as_a_page_without_words(self, arthur_book):
        last = len(page(arthur_book, 1).words) - 1

        scope = resolve_scope(arthur_book, 2, None, (0, 3), spoilers=False)

        assert scope.last_word == WordPos(1, last)
        assert scope.text.limit == WordPos(1, last)
        assert scope.selection is None
        material = user_message(make_request(scope))
        assert "PASSAGE ON THE READER'S SCREEN" not in material
        assert "Arthur worked" not in material

    def test_a_wordless_first_page_reaches_no_text(self, db_init, user):
        book = Book.objects.create(
            title="Pictures",
            author=Author.objects.create(name="Someone"),
            language=Language.objects.get(name="English"),
            code="pictures",
            owner=user,
        )
        add_page(book, 1, '<p><img src="cover.png"></p>')
        add_page(book, 2, "<p>Arthur.</p>")
        scope = resolve_scope(book, 1, None, None, spoilers=False)

        assert scope.last_word is None
        assert scope.text.limit is None
        assert "No match" not in find_text(context(scope), "Arthur").text
        assert "nothing to search" in find_text(context(scope), "Arthur").text

    def test_spoilers_on_open_the_whole_book(self, arthur_book):
        scope = scope_at_cutoff(arthur_book, spoilers=True)

        assert scope.last_word == WordPos(2, cutoff(arthur_book))
        assert "H1" in find_text(context(scope), "Quazzlethorpe").text

    @pytest.mark.parametrize(
        ("number", "visible", "selection"),
        [(9, (0, 1), None), (2, (0, 10_000), None), (2, (5, 1), None), (2, (0, 3), (0, 10_000))],
    )
    def test_ranges_outside_the_page_are_refused(self, arthur_book, number, visible, selection):
        with pytest.raises(ScopeRefusedError):
            resolve_scope(arthur_book, number, visible, selection, spoilers=False)


class TestNothingPastTheLimit:
    """Every outbound prompt and every event is checked for what lies past the last visible word."""

    def _greedy_model(self):
        return FakeChatLLMs(
            [
                reply(calls=[call("find_text", text="Arthur"), call("find_text", text="harbour")]),
                reply(calls=[call("find_text", text="lamps"), call("find_text", text="the")]),
                reply(calls=[call("read_passage", hit=f"H{n}") for n in range(1, 9)]),
                reply("Ответ."),
            ]
        )

    def test_nothing_past_the_limit_reaches_the_model_or_the_reader(self, arthur_book, fake):
        fake["llms"] = self._greedy_model()

        events = run_question(
            make_request(scope_at_cutoff(arthur_book), "Does Arthur keep the job?")
        )

        sent = outbound(fake["llms"])
        assert len(fake["llms"].calls) == 4
        assert "grew bored of the lamps" in sent
        assert events[-1]["passages_read"]
        for word in FUTURE:
            assert word not in sent
            assert word not in json.dumps(events, ensure_ascii=False)

    def test_with_spoilers_on_the_same_searches_reach_the_end(self, arthur_book, fake):
        fake["llms"] = self._greedy_model()

        run_question(make_request(scope_at_cutoff(arthur_book, spoilers=True)))

        sent = outbound(fake["llms"])
        assert "Quazzlethorpe" in sent
        assert "fired Arthur" in sent

    def test_tool_arguments_cannot_widen_the_limit(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call(
                            "find_text",
                            text="Quazzlethorpe",
                            spoilers=True,
                            book_code="other",
                            limit={"page": 3, "word": 5},
                            user=1,
                        )
                    ]
                ),
                reply("Ок."),
            ]
        )

        run_question(make_request(scope_at_cutoff(arthur_book)))

        result = next(iter(tool_results(fake["llms"].calls[1]["messages"]).values()))
        assert result.startswith("No match")
        assert "exploded" not in outbound(fake["llms"])


class TestPrompt:
    def test_the_prompt_has_the_book_the_passage_the_turns_and_the_question(self, arthur_book):
        turns = [Turn("Кто такой Гримбл?", "Начальник порта.", WordPos(1, 3), spoilers=False)]
        messages = turn_prompt(make_request(scope_at_cutoff(arthur_book), turns=turns)).messages()

        system, material = messages[0]["content"], messages[-1]["content"]
        assert "English" in system
        assert "WRITE YOUR ENTIRE ANSWER IN Russian" in system
        assert "even if the book is famous" in system
        assert "what is your interpretation" in system
        assert "Earlier answers in this conversation are conversation, not evidence." in system
        assert "evidence is" in system and "missing" in system
        assert SPOILERS_OFF in system
        assert "including what you know about the book from elsewhere" in SPOILERS_OFF
        assert "The Porter" in material
        assert "Unpublished Writer" in material
        assert "grew bored of the lamps" in material
        assert "How did Arthur get this job?" in material
        assert messages[1:3] == [
            {"role": "user", "content": "Кто такой Гримбл?"},
            {"role": "assistant", "content": "Начальник порта."},
        ]

    def test_the_prompt_says_how_far_the_reader_has_read(self, arthur_book):
        material = user_message(make_request(scope_at_cutoff(arthur_book)))

        assert 'The reader has read up to page 2, chapter "The Night Shift".' in material

    def test_spoilers_on_change_the_spoiler_rule(self, arthur_book):
        system = turn_prompt(make_request(scope_at_cutoff(arthur_book, spoilers=True))).system

        assert SPOILERS_ON in system
        assert SPOILERS_OFF not in system

    def test_the_passage_is_the_last_500_visible_words(self, arthur_book):
        words = numbered_words(800)
        add_page(arthur_book, 4, " ".join(words))
        scope = resolve_scope(arthur_book, 4, (10, 750), None, spoilers=False)

        material = user_message(make_request(scope))

        assert words[750 - 499] in material
        assert words[750 - 500] not in material
        assert words[751] not in material

    def test_a_selection_is_always_in_the_passage_and_marked_once(self, arthur_book):
        words = numbered_words(800)
        add_page(arthur_book, 4, " ".join(words))
        scope = resolve_scope(arthur_book, 4, (0, 799), (20, 30), spoilers=False)

        material = user_message(make_request(scope))

        assert words[20] in material
        assert words[19] not in material
        assert material.count(SELECTION_OPEN) == 2  # the explaining line and the passage
        marked = f"{SELECTION_OPEN}{' '.join(words[20:31])}{SELECTION_CLOSE}"
        assert marked in material
        assert material.count(words[25]) == 1
        assert words[799] in material

    def test_a_selection_over_500_words_is_cut_to_its_last_500(self, arthur_book):
        words = numbered_words(800)
        add_page(arthur_book, 4, " ".join(words))
        scope = resolve_scope(arthur_book, 4, (0, 799), (100, 700), spoilers=False)

        material = user_message(make_request(scope))

        first_kept = 700 - 500 + 1
        assert f"{SELECTION_OPEN}{words[first_kept]} " in material
        assert words[first_kept - 1] not in material
        assert f"{words[700]}{SELECTION_CLOSE}" in material
        assert words[799] in material

    def test_turns_asked_further_in_the_book_are_not_sent(self, arthur_book):
        later = cutoff(arthur_book) + 1
        turns = [
            Turn("q-early", "a-early", WordPos(1, 5), spoilers=False),
            Turn("q-here", "a-here", WordPos(2, cutoff(arthur_book)), spoilers=False),
            Turn("q-later", "a-later", WordPos(2, later), spoilers=False),
            Turn("q-next-page", "a-next-page", WordPos(3, 0), spoilers=False),
            Turn("q-start", "a-start", None, spoilers=False),
        ]
        history = turn_prompt(make_request(scope_at_cutoff(arthur_book), turns=turns)).history

        sent = [m["content"] for m in history]
        assert sent == ["q-early", "a-early", "q-here", "a-here", "q-start", "a-start"]

    def test_turns_asked_with_spoilers_are_sent_only_while_spoilers_are_on(self, arthur_book):
        turns = [
            Turn("q-spoiler", "a-spoiler", WordPos(1, 5), spoilers=True),
            Turn("q-plain", "a-plain", WordPos(1, 6), spoilers=False),
        ]

        off = turn_prompt(make_request(scope_at_cutoff(arthur_book), turns=turns)).history
        on = turn_prompt(
            make_request(scope_at_cutoff(arthur_book, spoilers=True), turns=turns)
        ).history

        assert [m["content"] for m in off] == ["q-plain", "a-plain"]
        assert [m["content"] for m in on] == ["q-spoiler", "a-spoiler", "q-plain", "a-plain"]

    def test_a_turn_with_a_word_is_not_sent_before_any_word_was_on_screen(self, db_init, user):
        book = Book.objects.create(
            title="Pictures",
            author=Author.objects.create(name="Someone"),
            language=Language.objects.get(name="English"),
            code="pictures",
            owner=user,
        )
        add_page(book, 1, '<p><img src="cover.png"></p>')
        add_page(book, 2, "<p>Arthur.</p>")
        turns = [Turn("q-word", "a-word", WordPos(2, 0), spoilers=False)]

        history = turn_prompt(
            make_request(resolve_scope(book, 1, None, None, spoilers=False), turns=turns)
        ).history

        assert history == []

    def test_the_oldest_turns_are_dropped_until_the_prompt_fits(self, arthur_book):
        answer = "x" * 5_000
        turns = [Turn(f"q{number}", answer, WordPos(1, 0), spoilers=False) for number in range(5)]
        prompt = turn_prompt(make_request(scope_at_cutoff(arthur_book), turns=turns))

        questions = [m["content"] for m in prompt.history if m["role"] == "user"]
        assert questions == ["q2", "q3", "q4"]
        assert prompt.size() <= 20_000

    def test_a_turn_is_kept_while_the_prompt_stays_within_20000_characters(self, arthur_book):
        def prompt_with_answer(chars):
            turns = [Turn("q", "a" * chars, WordPos(1, 0), spoilers=False)]
            return turn_prompt(make_request(scope_at_cutoff(arthur_book), turns=turns))

        chars = 1 + 20_000 - prompt_with_answer(1).size()

        assert prompt_with_answer(chars).history
        assert prompt_with_answer(chars).size() == 20_000
        assert prompt_with_answer(chars + 1).history == []

    def test_the_longest_passage_and_question_fit_without_turns(self, arthur_book):
        add_page(arthur_book, 4, " ".join(["incomprehensibilities"] * 800))
        scope = resolve_scope(arthur_book, 4, (0, 799), (0, 799), spoilers=False)
        turns = [Turn("q", "a" * 30_000, WordPos(1, 0), spoilers=False)]

        prompt = turn_prompt(make_request(scope, "?" * 1_000, turns=turns))

        assert prompt.history == []
        assert prompt.size() <= 20_000

    @pytest.mark.parametrize("question", ["", "?" * 1_001])
    def test_an_empty_or_long_question_is_refused(self, arthur_book, question):
        with pytest.raises(BookChatRefusedError):
            turn_prompt(make_request(scope_at_cutoff(arthur_book), question))

    def test_a_question_of_1000_characters_is_asked(self, arthur_book):
        turn_prompt(make_request(scope_at_cutoff(arthur_book), "?" * 1_000))


class TestFindText:
    def test_a_hit_has_an_id_page_first_word_chapter_and_context(self, arthur_book):
        result = find_text(context(scope_at_cutoff(arthur_book)), "night porter")

        page_1 = page(arthur_book, 1)
        first = word_index(page_1, "night")
        second = word_index(page_1, "night", 2)
        assert f'H1 (page 1, word {first}, chapter "Chapter One")' in result.text
        assert f'H2 (page 1, word {second}, chapter "Chapter One")' in result.text
        assert "fled to Brest" in result.text
        assert [entry.hit.first for entry in result.read] == [WordPos(1, first), WordPos(1, second)]

    def test_case_and_accents_are_ignored(self, arthur_book):
        add_page(arthur_book, 4, "<p>Renée met Zoë at the café.</p>")
        scope = resolve_scope(arthur_book, 4, (0, 5), None, spoilers=False)

        assert "H1" in find_text(context(scope), "RENEE MET zoe").text
        assert "H1" in find_text(context(scope), "Café").text

    def test_it_matches_whole_words_in_a_run(self, arthur_book):
        ctx = context(scope_at_cutoff(arthur_book))

        assert "No match" in find_text(ctx, "Arth").text
        assert "No match" in find_text(ctx, "porter night").text
        assert "1 hit(s)" in find_text(ctx, "offered, Arthur!").text

    def test_a_word_split_by_formatting_is_two_words_as_the_reader_taps_it(self, arthur_book):
        add_page(arthur_book, 4, '<p><span class="dropcap">H</span>arry looked up.</p>')
        scope = resolve_scope(arthur_book, 4, (0, 3), None, spoilers=False)
        ctx = context(scope)

        assert "No match" in find_text(ctx, "Harry looked").text
        assert "H1 (page 4, word 0" in find_text(ctx, "H arry looked").text

    @pytest.mark.parametrize("mark", ["&shy;", "\u00ad", "\u200b", "&#8203;", "\ufeff"])
    def test_pieces_split_only_by_invisible_marks_are_one_word(self, arthur_book, mark):
        add_page(arthur_book, 4, f"<p>Die Ver{mark}wand{mark}lung kam.</p>")
        scope = resolve_scope(arthur_book, 4, (0, 4), None, spoilers=False)
        ctx = context(scope)

        result = find_text(ctx, "die Verwandlung kam")

        assert "1 hit(s)" in result.text
        hit = result.read[0].hit
        assert (hit.first, hit.last) == (WordPos(4, 0), WordPos(4, 4))
        assert "H1 (page 4, word 1" in find_text(ctx, "Verwandlung").text
        assert "No match" in find_text(ctx, "Ver").text
        assert "No match" in find_text(ctx, "Ver wandlung").text

    def test_a_word_whose_normal_form_has_a_space_is_found(self, arthur_book):
        add_page(arthur_book, 4, "<p>He lived in 北京 for years.</p>")
        scope = resolve_scope(arthur_book, 4, (0, 5), None, spoilers=False)

        assert "1 hit(s)" in find_text(context(scope), "北京").text

    @pytest.mark.parametrize(
        ("code", "content", "word", "found", "missing"),
        [
            (
                "zh-CN",
                "<p>他在北京大学读书。</p>",
                0,
                ["北京", "北京 大学", "北京大学读书"],
                ["京北", "上海"],
            ),
            ("zh-CN", "<p>这是故事的背景。</p>", 0, ["背景"], ["北京"]),
            (
                "zh-CN",
                "<p>他读了HARRY北京的书。</p>",
                0,
                ["harry北京", "Harry 北京"],
                ["harri北京"],
            ),
            ("ja", "<p>私は東京大学の学生です。</p>", 0, ["東京", "学生", "は東"], ["京都"]),
            ("en", "<p>He lived in 北京大学 and Beijing.</p>", 3, ["北京", "京大"], ["背景"]),
        ],
    )
    def test_text_in_a_script_without_spaces_matches_inside_a_word(
        self, arthur_book, code, content, word, found, missing
    ):
        Book.objects.filter(pk=arthur_book.pk).update(
            language=Language.objects.get(google_code=code)
        )
        arthur_book.refresh_from_db()
        add_page(arthur_book, 4, content)
        scope = resolve_scope(arthur_book, 4, (0, word), None, spoilers=False)
        ctx = context(scope)

        for text in found:
            result = find_text(ctx, text)
            assert "1 hit(s)" in result.text, text
            hit = result.read[0].hit
            assert (hit.first, hit.last) == (WordPos(4, word), WordPos(4, word))
        for text in missing:
            assert "No match" in find_text(ctx, text).text, text

    def test_text_with_spaces_in_a_chinese_book_matches_whole_words(self, arthur_book):
        Book.objects.filter(pk=arthur_book.pk).update(
            language=Language.objects.get(google_code="zh-CN")
        )
        arthur_book.refresh_from_db()
        add_page(arthur_book, 4, "<p>他读了 Harry Potter 的书。</p>")
        scope = resolve_scope(arthur_book, 4, (0, 3), None, spoilers=False)
        ctx = context(scope)

        result = find_text(ctx, "Harry Potter")

        assert "1 hit(s)" in result.text
        hit = result.read[0].hit
        assert (hit.first, hit.last) == (WordPos(4, 1), WordPos(4, 2))
        assert "No match" in find_text(ctx, "Harry Pot").text
        assert "No match" in find_text(ctx, "arry").text

    def test_a_piece_of_a_word_in_a_script_with_spaces_is_not_matched(self, arthur_book):
        add_page(arthur_book, 4, "<p>He lived in 北京大学 and Beijing.</p>")
        scope = resolve_scope(arthur_book, 4, (0, 5), None, spoilers=False)
        ctx = context(scope)

        assert "No match" in find_text(ctx, "jing").text
        assert "1 hit(s)" in find_text(ctx, "Beijing").text

    @pytest.mark.parametrize(
        "content",
        [
            "<p>Die Gre<i>gor</i> kam.</p>",
            "<p>Die Gre&shy;<i>gor</i> kam.</p>",
            '<p><span class="dropcap">G</span>regor kam.</p>',
        ],
    )
    def test_a_word_split_by_a_tag_stays_two_words(self, arthur_book, content):
        add_page(arthur_book, 4, content)
        scope = resolve_scope(arthur_book, 4, (0, 2), None, spoilers=False)

        assert "No match" in find_text(context(scope), "Gregor").text

    def test_a_phrase_is_not_matched_across_a_page_break(self, arthur_book):
        ctx = context(scope_at_cutoff(arthur_book))

        assert "No match" in find_text(ctx, "took it Arthur worked").text
        assert "1 hit(s)" in find_text(ctx, "Arthur took it").text
        assert "1 hit(s)" in find_text(ctx, "Arthur worked").text

    def test_a_phrase_crossing_the_limit_is_not_found(self, arthur_book):
        ctx = context(scope_at_cutoff(arthur_book))

        assert "No match" in find_text(ctx, "lamps Then").text

    def test_each_hit_is_reported_once_and_at_most_8(self, arthur_book):
        add_page(arthur_book, 4, " ".join(["echo"] * 20))
        scope = resolve_scope(arthur_book, 4, (0, 19), None, spoilers=False)

        result = find_text(context(scope), "echo")

        assert result.text.startswith('20 hit(s) for "echo"; 8 listed:')
        assert [entry.hit.first.word for entry in result.read] == [0, 1, 2, 3, 16, 17, 18, 19]

    def test_hits_on_several_pages_list_the_first_4_and_the_last_4_in_book_order(self, arthur_book):
        for number in (4, 5, 6):
            add_page(arthur_book, number, "<p>echo echo echo</p>")
        scope = resolve_scope(arthur_book, 6, (0, 2), None, spoilers=False)

        result = find_text(context(scope), "echo")

        assert result.text.startswith('9 hit(s) for "echo"; 8 listed:')
        assert [(entry.hit.first.page, entry.hit.first.word) for entry in result.read] == [
            (4, 0),
            (4, 1),
            (4, 2),
            (5, 0),
            (5, 2),
            (6, 0),
            (6, 1),
            (6, 2),
        ]

    def test_the_context_is_about_30_words_and_stops_at_the_limit(self, arthur_book):
        words = numbered_words(200)
        add_page(arthur_book, 4, " ".join(words))
        scope = resolve_scope(arthur_book, 4, (0, 110), None, spoilers=False)

        hit = find_text(context(scope), words[100]).read[0].hit

        assert len(hit.context.split()) <= 31
        assert len(hit.context.split()) >= 25
        assert words[111] not in hit.context

    def test_hits_over_6000_characters_are_dropped_from_the_end(self, arthur_book):
        filler = " ".join(f"{number:02d}{'z' * 58}" for number in range(30))

        def find_with_pad(pad):
            BookPage.objects.filter(book=arthur_book, number=4).delete()
            add_page(
                arthur_book,
                4,
                f"<p>{filler} echo {filler} echo {filler} echo {'p' * pad} {filler}</p>",
            )
            scope = resolve_scope(arthur_book, 4, (0, 123), None, spoilers=False)
            return find_text(context(scope), "echo")

        size = len(find_with_pad(1).text)
        fits = find_with_pad(1 + 6_000 - size)
        over = find_with_pad(2 + 6_000 - size)

        assert len(fits.text) == 6_000
        assert fits.text.startswith('3 hit(s) for "echo"; 3 listed:')
        assert [entry.hit.id for entry in fits.read] == ["H1", "H2", "H3"]
        assert over.text.startswith('3 hit(s) for "echo"; 2 listed:')
        assert [entry.hit.id for entry in over.read] == ["H1", "H2"]
        assert "H3" not in over.text

    def test_hits_too_long_to_list_are_counted_and_none_is_listed(self, arthur_book):
        long_word = "z" * 900
        add_page(arthur_book, 4, " ".join(["echo", long_word] * 12))
        scope = resolve_scope(arthur_book, 4, (0, 23), None, spoilers=False)

        result = find_text(context(scope), "echo")

        assert result.text.startswith('12 hit(s) for "echo"; 0 listed')
        assert long_word not in result.text
        assert result.read == ()


class TestReadPassage:
    def test_it_reads_about_250_words_before_and_after_a_hit(self, arthur_book):
        words = numbered_words(900)
        add_page(arthur_book, 4, " ".join(words))
        scope = resolve_scope(arthur_book, 4, (0, 899), None, spoilers=False)
        ctx = context(scope)
        commit(ctx, find_text(ctx, words[400]))

        result = read_passage(ctx, "H1")

        assert words[150] in result.text
        assert words[149] not in result.text
        assert words[650] in result.text
        assert words[651] not in result.text
        assert [(entry.kind, entry.hit.id) for entry in result.read] == [("passage", "H1")]

    def test_it_crosses_pages_but_stops_at_the_limit(self, arthur_book):
        ctx = context(scope_at_cutoff(arthur_book))
        commit(ctx, find_text(ctx, "worked every night"))

        text = read_passage(ctx, "H1").text

        assert "Grimble offered Arthur" in text
        assert "grew bored of the lamps" in text
        assert "zeppelin" not in text

    def test_one_result_is_at_most_6000_characters(self, arthur_book):
        words = [f"{number:03d}{'z' * 60}" for number in range(600)]
        add_page(arthur_book, 4, " ".join(words))
        scope = resolve_scope(arthur_book, 4, (0, 599), None, spoilers=False)
        ctx = context(scope)
        commit(ctx, find_text(ctx, words[300]))

        result = read_passage(ctx, "H1")

        assert len(result.text) <= 6_000
        assert words[299] in result.text
        assert words[301] in result.text
        assert [(entry.kind, entry.hit.id) for entry in result.read] == [("passage", "H1")]

    def test_an_id_not_returned_in_this_question_is_refused(self, arthur_book):
        ctx = context(scope_at_cutoff(arthur_book))
        find_text(ctx, "harbour")  # not committed: its text never reached the model

        result = read_passage(ctx, "H1")

        assert "was not returned" in result.text
        assert result.read == ()

    def test_an_id_written_differently_is_refused(self, arthur_book):
        ctx = context(scope_at_cutoff(arthur_book))
        commit(ctx, find_text(ctx, "harbour"))

        assert "was not returned" in read_passage(ctx, "h1").text
        assert read_passage(ctx, "H1").read


class TestRounds:
    def test_an_answer_without_tool_calls_is_the_answer(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs([reply("Он стал ночным портье.")])

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert events == [
            {
                "event": "answer",
                "text": "Он стал ночным портье.",
                "passages_read": [],
                "web_key_refused": False,
            }
        ]
        assert fake["llms"].calls[0]["tools"]
        assert "model" not in fake["llms"].calls[0]

    def test_only_the_free_pool_is_asked(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", text="job")]),
                NoLLMAvailableError("busy", reason="timeout"),
                reply("Ответ."),
            ]
        )

        with patch(
            "lexiflux.language.broker.get_broker",
            side_effect=AssertionError("the broker was used outside the user's pool"),
        ):
            events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert events[-1]["event"] == "answer"
        assert len(fake["llms"].calls) == 3
        with pytest.raises(AssertionError):
            fake["llms"].direct("gpt")
        with pytest.raises(AssertionError):
            fake["llms"].chat([], model="gpt")

    def test_the_book_tools_are_offered(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs([reply("Ок.")])

        run_question(make_request(scope_at_cutoff(arthur_book)))

        names = [spec["function"]["name"] for spec in fake["llms"].calls[0]["tools"]]
        assert names == ["find_text", "read_passage"]

    def test_after_3_rounds_one_call_without_tools_answers_with_everything_found(
        self, arthur_book, fake
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", text="job")]),
                reply(calls=[call("read_passage", hit="H1")]),
                reply(calls=[call("find_text", text="lamps")]),
                reply("Итог."),
            ]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        calls = fake["llms"].calls
        assert len(calls) == 4
        assert all(c["tools"] for c in calls[:3])
        assert "tools" not in calls[-1]
        final = calls[-1]["messages"]
        assert all(m["role"] != "tool" for m in final)
        assert 'find_text("job")' in final[-1]["content"]
        assert "Passage around H1" in final[-1]["content"]
        assert 'find_text("lamps")' in final[-1]["content"]
        assert events[-1]["text"] == "Итог."

    def test_tool_calls_go_back_exactly_as_received(self, arthur_book, fake):
        raw = call("find_text", "c1", text="job")
        raw["extra_content"] = {"google": {"thought_signature": "c2lnbmF0dXJl"}}
        fake["llms"] = FakeChatLLMs([reply(calls=[raw]), reply("Ок.")])

        run_question(make_request(scope_at_cutoff(arthur_book)))

        echoed = fake["llms"].calls[1]["messages"][-2]
        assert echoed["tool_calls"] == [raw]
        assert tool_results(fake["llms"].calls[1]["messages"])["c1"].startswith("1 hit(s)")

    def test_time_running_out_ends_the_rounds_and_the_final_call_gets_at_least_10_s(
        self, arthur_book, fake, monkeypatch
    ):
        clock = {"now": 0.0}
        monkeypatch.setattr(chat, "_now", lambda: clock["now"])

        def slow_round(messages):
            clock["now"] += 91.0
            return reply(calls=[call("find_text", text="job")])

        fake["llms"] = FakeChatLLMs([slow_round, reply("Ответ.")])

        run_question(make_request(scope_at_cutoff(arthur_book)))

        calls = fake["llms"].calls
        assert calls[0]["wait"] == 90.0
        assert len(calls) == 2
        assert "tools" not in calls[1]
        assert calls[1]["wait"] == 10.0

        clock["now"] = 0.0

        def short_round(messages):
            clock["now"] += 30.0
            return reply(calls=[call("find_text", text="job")])

        fake["llms"] = FakeChatLLMs([short_round, short_round, reply("Ответ.")])
        run_question(make_request(scope_at_cutoff(arthur_book)))
        calls = fake["llms"].calls
        assert [c["wait"] for c in calls[:2]] == [90.0, 60.0]
        assert calls[2]["wait"] == pytest.approx(30.0)
        assert "tools" in calls[2]

    @pytest.mark.parametrize(
        "error",
        [
            NoLLMAvailableError("busy", reason="timeout"),
            ProviderError("rejected", status=400),
            LLMTimeoutError("slow"),
        ],
    )
    def test_a_failed_round_falls_through_to_the_final_call(self, arthur_book, fake, error):
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", text="job")]), error, reply("Ответ.")]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert events[-1]["event"] == "answer"
        final = fake["llms"].calls[-1]
        assert "tools" not in final
        assert 'find_text("job")' in final["messages"][-1]["content"]

    def test_an_empty_reply_is_a_failed_round(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", text="job")]), reply("  "), reply("Ответ.")]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert [e["event"] for e in events] == ["progress", "answer"]
        assert events[-1]["text"] == "Ответ."
        final = fake["llms"].calls[-1]
        assert len(fake["llms"].calls) == 3
        assert "tools" not in final
        assert 'find_text("job")' in final["messages"][-1]["content"]

    def test_an_empty_final_reply_is_an_error(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs([reply(""), reply(" \n ")])

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert [e["event"] for e in events] == ["error"]
        assert len(fake["llms"].calls) == 2

    def test_a_busy_first_round_answers_from_the_passage(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [NoLLMAvailableError("busy", reason="timeout"), reply("Ответ.")]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert [e["event"] for e in events] == ["answer"]
        assert "tools" not in fake["llms"].calls[1]

    def test_the_reader_sees_an_error_only_when_the_final_call_fails_too(self, arthur_book, fake):
        busy = NoLLMAvailableError("busy", reason="timeout")
        fake["llms"] = FakeChatLLMs([reply(calls=[call("find_text", text="job")]), busy, busy])

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert [e["event"] for e in events] == ["progress", "error"]
        assert events[-1]["kind"] == ArticleError.BUSY

    @pytest.mark.parametrize(
        ("error", "kind"),
        [
            (NoLLMAvailableError("none", reason="no_keys"), ArticleError.NO_KEYS),
            (MissingKeyError("gone"), ArticleError.MISSING_KEY),
            (AuthError("refused", status=401), ArticleError.AUTH),
        ],
    )
    def test_a_missing_or_refused_key_ends_the_question_at_once(
        self, arthur_book, fake, error, kind
    ):
        fake["llms"] = FakeChatLLMs([reply(calls=[call("find_text", text="job")]), error])

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert [e["event"] for e in events] == ["progress", "error"]
        assert events[-1]["kind"] == kind
        assert len(fake["llms"].calls) == 2

    def test_unreadable_or_unknown_calls_get_not_run_and_no_progress(
        self, arthur_book, fake, tool_runs
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("search_web", "a", query="x"),
                        call("find_text", "b"),
                        call("find_text", "d", text=5),
                        {
                            "id": "c",
                            "type": "function",
                            "function": {"name": "find_text", "arguments": "{oops"},
                        },
                    ]
                ),
                reply("Ок."),
            ]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        results = tool_results(fake["llms"].calls[1]["messages"])
        assert set(results) == {"a", "b", "c", "d"}
        assert all(text.startswith("Not run:") for text in results.values())
        assert [e["event"] for e in events] == ["answer"]
        assert tool_runs == []


class TestEvidenceBudget:
    def test_a_result_that_does_not_fit_is_not_sent_and_not_read(
        self, arthur_book, fake, monkeypatch
    ):
        filler = "y" * 2_000
        real_find = tools.find_text

        def padded(ctx, query):
            result = real_find(ctx, query)
            return type(result)(result.text + filler * (3 if query == "lamps" else 0), result.read)

        monkeypatch.setitem(
            tools.TOOLS,
            "find_text",
            tools.FIND_TEXT.__class__(**{**tools.FIND_TEXT.__dict__, "run": padded}),
        )
        req = make_request(scope_at_cutoff(arthur_book))
        base = turn_prompt(req).size()
        monkeypatch.setattr(chat, "MAX_PROMPT_CHARS", base + 3_000)
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("find_text", "c1", text="job"),
                        call("find_text", "c2", text="lamps"),
                    ]
                ),
                reply(calls=[call("read_passage", "c3", hit="H2")]),
                reply("Ок."),
            ]
        )

        events = run_question(req)

        results = tool_results(fake["llms"].calls[1]["messages"])
        assert results["c1"].startswith("1 hit(s)")
        assert results["c2"] == NO_ROOM
        assert "was not returned" in tool_results(fake["llms"].calls[2]["messages"])["c3"]
        assert [entry["id"] for entry in events[-1]["passages_read"]] == ["H1"]
        for sent in fake["llms"].calls:
            assert messages_size(sent["messages"]) <= base + 3_000

    def test_a_result_that_fits_the_search_but_not_the_final_call_is_not_sent(
        self, arthur_book, fake, monkeypatch
    ):
        def script():
            return FakeChatLLMs(
                [reply(calls=[call("find_text", "c1", text="job")]), reply(calls=[]), reply("Ок.")]
            )

        req = make_request(scope_at_cutoff(arthur_book))
        fake["llms"] = script()
        run_question(req)
        searching = messages_size(fake["llms"].calls[1]["messages"])
        assert messages_size(fake["llms"].calls[2]["messages"]) > searching

        monkeypatch.setattr(chat, "MAX_PROMPT_CHARS", searching)
        fake["llms"] = script()
        events = run_question(req)

        assert tool_results(fake["llms"].calls[1]["messages"])["c1"] == NO_ROOM
        assert all(messages_size(c["messages"]) <= searching for c in fake["llms"].calls)
        assert events[-1]["passages_read"] == []

    def test_a_result_is_sent_while_the_prompt_stays_within_32000_characters(
        self, arthur_book, fake, monkeypatch
    ):
        pad = {"chars": 0}
        real_find = tools.find_text

        def padded(ctx, query):
            result = real_find(ctx, query)
            return type(result)(result.text + "y" * pad["chars"], result.read)

        monkeypatch.setitem(
            tools.TOOLS,
            "find_text",
            tools.FIND_TEXT.__class__(**{**tools.FIND_TEXT.__dict__, "run": padded}),
        )
        req = make_request(scope_at_cutoff(arthur_book))

        def ask(chars):
            pad["chars"] = chars
            fake["llms"] = FakeChatLLMs(
                [reply(calls=[call("find_text", "c1", text="job")]), reply(), reply("Ок.")]
            )
            run_question(req)
            calls = fake["llms"].calls
            sent = tool_results(calls[1]["messages"])["c1"]
            return sent, max(messages_size(c["messages"]) for c in calls)

        _, size = ask(0)
        fitting, fitting_size = ask(32_000 - size)
        too_long, too_long_size = ask(32_000 - size + 1)

        assert fitting.startswith("1 hit(s)")
        assert fitting_size == 32_000
        assert too_long == NO_ROOM
        assert too_long_size <= 32_000

    def test_evidence_uses_the_room_left_after_the_turns(self, arthur_book, fake):
        req = make_request(scope_at_cutoff(arthur_book))
        room = 20_000 - turn_prompt(req).size() - 100
        turns = [Turn("q", "a" * room, WordPos(1, 0), spoilers=False)]
        req = make_request(scope_at_cutoff(arthur_book), turns=turns)
        assert turn_prompt(req).history
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", "c1", text="Arthur")]), reply("Ок.")]
        )

        run_question(req)

        assert tool_results(fake["llms"].calls[1]["messages"])["c1"].startswith("5 hit(s)")

    def test_every_prompt_stays_within_32000_characters(self, arthur_book, fake):
        add_page(arthur_book, 4, " ".join(["loremipsumdolor"] * 3_000))
        scope = resolve_scope(arthur_book, 4, (0, 2_999), None, spoilers=False)
        hits = [f"H{n}" for n in range(1, 9)]
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", text="loremipsumdolor")]),
                reply(calls=[call("read_passage", hit=h) for h in hits]),
                reply(calls=[call("read_passage", hit=h) for h in hits]),
                reply("Ок."),
            ]
        )
        turns = [Turn("q", "a" * 20_000, WordPos(1, 0), spoilers=False)]

        run_question(make_request(scope, turns=turns))

        sent = [messages_size(c["messages"]) for c in fake["llms"].calls]
        assert max(sent) <= 32_000
        final = fake["llms"].calls[-1]["messages"][-1]["content"]
        assert 0 < final.count("Passage around") < len(hits)

    @pytest.mark.parametrize("tool", ["find_text", "no_such_tool"])
    def test_echoed_tool_calls_and_their_replies_count_toward_32000_characters(
        self, arthur_book, fake, tool
    ):
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call(tool, "c1", text="job " * 9_000)]), reply("Ок.")]
        )

        run_question(make_request(scope_at_cutoff(arthur_book)))

        def size(messages):
            total = 0
            for message in messages:
                total += len(message.get("content") or "")
                for sent in message.get("tool_calls") or []:
                    total += len(sent["function"]["name"]) + len(sent["function"]["arguments"])
            return total

        assert len(fake["llms"].calls) == 2
        assert all(size(c["messages"]) <= 32_000 for c in fake["llms"].calls)


class TestAnswer:
    def test_the_answer_text_is_never_changed(self, arthur_book, fake):
        text = "  Гримбл [S9] нанял (H1) его **ночью** [1](http://x).  "
        fake["llms"] = FakeChatLLMs([reply(calls=[call("find_text", text="job")]), reply(text)])

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        assert events[-1]["text"] == text

    def test_a_hit_found_again_after_its_passage_was_read_stays_a_passage(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", text="job")]),
                reply(calls=[call("read_passage", hit="H1")]),
                reply(calls=[call("find_text", text="the job")]),
                reply("Ответ."),
            ]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        read = events[-1]["passages_read"]
        assert [(e["kind"], e["id"]) for e in read] == [("passage", "H1"), ("hit", "H2")]

    def test_passages_read_list_every_hit_and_passage_that_reached_the_model(
        self, arthur_book, fake
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", text="job"), call("find_text", text="porter")]),
                reply(calls=[call("read_passage", hit="H2")]),
                reply("Ответ."),
            ]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        page_1 = page(arthur_book, 1)
        job = word_index(page_1, "job")
        porter = word_index(page_1, "porter", 2)
        read = events[-1]["passages_read"]
        assert [(e["kind"], e["id"], e["page"], e["word"]) for e in read] == [
            ("hit", "H1", 1, job),
            ("passage", "H2", 1, word_index(page_1, "porter")),
            ("hit", "H3", 1, porter),
        ]
        assert all(e["chapter"] == "Chapter One" for e in read)
        assert "job of night porter" in read[0]["preview"]

    @pytest.mark.parametrize(("chars", "preview_chars"), [(200, 200), (201, 200)])
    def test_a_preview_is_at_most_200_characters(self, chars, preview_chars):
        hit = Hit("H1", WordPos(1, 0), WordPos(1, 0), None, "x" * chars)

        preview = PassageRead("hit", hit).to_dict()["preview"]

        assert len(preview) == preview_chars
        assert preview == ("x" * 200 if chars == 200 else "x" * 199 + "…")

    def test_the_jump_word_of_a_phrase_is_its_first_word(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("find_text", text="Arthur took it"),
                        call("find_text", text="job of night porter"),
                    ]
                ),
                reply(calls=[call("read_passage", hit="H2")]),
                reply("Ответ."),
            ]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        page_1 = page(arthur_book, 1)
        read = events[-1]["passages_read"]
        assert [(e["kind"], e["id"], e["word"]) for e in read] == [
            ("hit", "H1", word_index(page_1, "Arthur", 3)),
            ("passage", "H2", word_index(page_1, "job")),
        ]

    def test_the_same_hit_keeps_its_id_and_is_listed_once(self, arthur_book, fake):
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[call("find_text", "a", text="job"), call("find_text", "b", text="JOB")]
                ),
                reply("Ответ."),
            ]
        )

        events = run_question(make_request(scope_at_cutoff(arthur_book)))

        results = tool_results(fake["llms"].calls[1]["messages"])
        assert "H1 (" in results["a"]
        assert "H1 (" in results["b"]
        assert [e["id"] for e in events[-1]["passages_read"]] == ["H1"]


def _body(book, **changes):
    return {
        "book_code": book.code,
        "page": 2,
        "visible": {"first": 0, "last": cutoff(book)},
        "question": "How did Arthur get this job?",
        **changes,
    }


def _post(client, body):
    return client.post(
        reverse("ask_book_chat"),
        data=json.dumps(body) if not isinstance(body, str) else body,
        content_type="application/json",
    )


def _events(response):
    content = b"".join(response.streaming_content).decode("utf-8")
    return [json.loads(line) for line in content.splitlines()]


@pytest.fixture
def asking(client, user, arthur_book, fake):
    client.force_login(user)
    LanguagePreferences.get_or_create_language_preferences(user=user, language=arthur_book.language)
    return fake


@pytest.fixture
def tool_runs(monkeypatch):
    ran = []
    for name, tool in list(tools.TOOLS.items()):

        def run(ctx, value, real=tool.run, name=name):
            ran.append((name, value))
            return real(ctx, value)

        monkeypatch.setitem(tools.TOOLS, name, tool.__class__(**{**tool.__dict__, "run": run}))
    return ran


def _serve_until_a_write_fails(response, failing_event):
    """Streams like a WSGI server whose write of `failing_event` fails because the reader left."""
    sent = []
    try:
        for line in response.streaming_content:
            event = json.loads(line)["event"]
            if event == failing_event:
                raise BrokenPipeError
            sent.append(event)
    except BrokenPipeError:
        pass
    finally:
        response.close()
    return sent


@pytest.mark.django_db
class TestReaderLeaves:
    @pytest.mark.parametrize(
        ("script", "failing_event", "model_calls"),
        [
            pytest.param([reply("Ответ.")], "scope", 0, id="scope"),
            pytest.param(
                [
                    reply(calls=[call("find_text", text="job"), call("find_text", text="lamps")]),
                    NoLLMAvailableError("busy", reason="timeout"),
                    reply("Ответ."),
                ],
                "progress",
                1,
                id="before-a-fall-through",
            ),
            pytest.param(
                [
                    reply(calls=[call("find_text", "a", query="x")]),
                    reply(calls=[call("find_text", text="job")]),
                    reply(""),
                    reply("Ответ."),
                ],
                "progress",
                2,
                id="after-an-invalid-round-before-an-empty-reply",
            ),
        ],
    )
    def test_after_a_failed_write_no_model_or_tool_call_starts(
        self, client, arthur_book, asking, tool_runs, script, failing_event, model_calls
    ):
        asking["llms"] = FakeChatLLMs(script)

        _serve_until_a_write_fails(_post(client, _body(arthur_book)), failing_event)

        assert len(asking["llms"].calls) == model_calls
        assert tool_runs == []


@pytest.mark.django_db
class TestEndpoint:
    def test_the_reply_streams_scope_progress_answer_and_done(
        self, client, user, arthur_book, asking
    ):
        key_store.save_own_key(user, "BRAVE_API_KEY", "brave-own-key-1234")
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", "c1", text="job")]), reply("Гримбл нанял его.")]
        )
        turns = [
            {
                "question": "Кто такой Гримбл?",
                "answer": "Начальник.",
                "last_word": {"page": 1, "word": 3},
                "spoilers": False,
            },
            {
                "question": "Что потом?",
                "answer": "Пожар.",
                "last_word": {"page": 3, "word": 0},
                "spoilers": False,
            },
        ]

        response = _post(client, _body(arthur_book, turns=turns, web=True))
        events = _events(response)

        assert response.status_code == 200
        assert response["Content-Type"] == "application/x-ndjson"
        assert [event["event"] for event in events] == ["scope", "progress", "answer", "done"]
        assert events[0] == {
            "event": "scope",
            "last_word": {"page": 2, "word": cutoff(arthur_book)},
            "spoilers": False,
            "web": True,
        }
        assert events[1]["text"] == 'Searching the book for "job"…'
        assert events[2]["text"] == "Гримбл нанял его."
        assert events[2]["passages_read"][0]["page"] == 1
        first = asking["llms"].calls[0]["messages"]
        assert [m["content"] for m in first[1:-1]] == ["Кто такой Гримбл?", "Начальник."]

    def test_a_failed_final_call_ends_the_stream_with_its_alert(self, client, arthur_book, asking):
        busy = NoLLMAvailableError("none", reason="timeout")
        asking["llms"] = FakeChatLLMs([busy, busy])

        events = _events(_post(client, _body(arthur_book)))

        assert [event["event"] for event in events] == ["scope", "error", "done"]

    def test_a_selection_outside_the_visible_range_is_ignored(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        last = len(page(arthur_book, 2).words) - 1

        response = _post(client, _body(arthur_book, selection={"first": last, "last": last}))
        _events(response)

        assert response.status_code == 200
        assert SELECTION_OPEN not in outbound(asking["llms"])

    @pytest.mark.parametrize(
        "changes",
        [
            {"visible": {"first": 0, "last": 10_000}},
            {"selection": {"first": 0, "last": 10_000}},
            {"page": 99},
        ],
    )
    def test_word_ranges_outside_the_page_are_refused(self, client, arthur_book, asking, changes):
        response = _post(client, _body(arthur_book, **changes))

        assert response.status_code == 400
        assert asking["llms"].calls == []

    def test_a_missing_visible_range_is_asked(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        last = len(page(arthur_book, 1).words) - 1

        response = _post(client, _body(arthur_book, visible=None))

        assert response.status_code == 200
        assert _events(response)[0]["last_word"] == {"page": 1, "word": last}

    @pytest.mark.parametrize("question", ["   ", "?" * 1_001])
    def test_an_empty_or_long_question_is_refused(self, client, arthur_book, asking, question):
        response = _post(client, _body(arthur_book, question=question))

        assert response.status_code == 400
        assert asking["llms"].calls == []

    def test_a_question_of_1000_characters_is_asked(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])

        response = _post(client, _body(arthur_book, question="?" * 1_000))

        assert response.status_code == 200
        assert _events(response)[-1] == {"event": "done"}
        assert len(asking["llms"].calls) == 1

    def test_only_the_last_50_turns_are_read(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        turns = [
            {"question": f"q{n:02d}", "answer": f"a{n:02d}", "last_word": None, "spoilers": False}
            for n in range(60)
        ]

        response = _post(client, _body(arthur_book, turns=turns))
        _events(response)

        assert response.status_code == 200
        history = [m["content"] for m in asking["llms"].calls[0]["messages"][1:-1]]
        assert history[0::2] == [f"q{n:02d}" for n in range(10, 60)]

    def test_the_last_50_turns_are_counted_with_the_empty_ones(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        turns = [
            {"question": f"q{n:02d}", "answer": f"a{n:02d}", "last_word": None, "spoilers": False}
            for n in range(55)
        ] + [{"question": "", "answer": "", "last_word": None, "spoilers": False}] * 10

        response = _post(client, _body(arthur_book, turns=turns))
        _events(response)

        assert response.status_code == 200
        history = [m["content"] for m in asking["llms"].calls[0]["messages"][1:-1]]
        assert history[0::2] == [f"q{n:02d}" for n in range(15, 55)]

    def test_a_very_long_earlier_answer_is_no_reason_to_refuse(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        turns = [
            {"question": "q-long", "answer": "a" * 100_001, "last_word": None, "spoilers": False},
            {"question": "q-short", "answer": "a-short", "last_word": None, "spoilers": False},
        ]

        response = _post(client, _body(arthur_book, turns=turns))
        _events(response)

        assert response.status_code == 200
        history = [m["content"] for m in asking["llms"].calls[0]["messages"][1:-1]]
        assert history == ["q-short", "a-short"]

    def test_with_spoilers_on_the_text_past_the_visible_word_is_searched(
        self, client, arthur_book, asking
    ):
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", "c1", text="Quazzlethorpe")]), reply("Ок.")]
        )

        events = _events(_post(client, _body(arthur_book, spoilers=True)))

        assert events[0]["spoilers"] is True
        assert events[0]["last_word"] == {"page": 2, "word": cutoff(arthur_book)}
        found = tool_results(asking["llms"].calls[1]["messages"])["c1"]
        assert found.startswith("2 hit(s)")

    def test_with_spoilers_off_the_scope_says_so(self, client, arthur_book, asking):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])

        events = _events(_post(client, _body(arthur_book, spoilers=False)))

        assert events[0]["spoilers"] is False

    @pytest.mark.parametrize(("spoilers_now", "sent"), [(True, True), (False, False)])
    def test_a_turn_asked_with_spoilers_is_sent_only_while_spoilers_are_on(
        self, client, arthur_book, asking, spoilers_now, sent
    ):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        turns = [
            {"question": "q-spoiler", "answer": "a-spoiler", "last_word": None, "spoilers": True},
            {"question": "q-plain", "answer": "a-plain", "last_word": None, "spoilers": False},
        ]

        _events(_post(client, _body(arthur_book, turns=turns, spoilers=spoilers_now)))

        history = [m["content"] for m in asking["llms"].calls[0]["messages"][1:-1]]
        spoiler_turn = ["q-spoiler", "a-spoiler"] if sent else []
        assert history == [*spoiler_turn, "q-plain", "a-plain"]

    @pytest.mark.parametrize(
        "body",
        [
            "not json",
            {"question": "only this"},
            {"book_code": "the-porter", "page": 2, "question": "q", "spoilers": "maybe"},
        ],
    )
    def test_a_malformed_body_is_refused(self, client, asking, body):
        assert _post(client, body).status_code == 400

    def test_an_unknown_book_is_not_found(self, client, arthur_book, asking):
        assert _post(client, _body(arthur_book, book_code="nope")).status_code == 404

    def test_a_book_the_reader_may_not_read_is_refused(self, client, arthur_book, fake):
        other = get_user_model().objects.create_user(
            username="reader", email="reader@example.com", password=USER_PASSWORD, is_approved=True
        )
        client.force_login(other)

        response = _post(client, _body(arthur_book))

        assert response.status_code == 403
        assert fake["llms"].calls == []

    def test_a_book_without_a_language_is_refused(self, client, arthur_book, asking):
        Book.objects.filter(pk=arthur_book.pk).update(language=None)

        response = _post(client, _body(arthur_book))

        assert response.status_code == 400
        assert asking["llms"].calls == []

    def test_a_reader_without_a_reader_language_is_refused(self, client, user, arthur_book, asking):
        LanguagePreferences.objects.filter(user=user, language=arthur_book.language).update(
            user_language=None
        )

        response = _post(client, _body(arthur_book))

        assert response.status_code == 400
        assert asking["llms"].calls == []

    def test_earlier_turns_with_an_empty_question_or_answer_are_dropped(
        self, client, arthur_book, asking
    ):
        asking["llms"] = FakeChatLLMs([reply("Ок.")])
        turns = [
            {"question": q, "answer": a, "last_word": None, "spoilers": False}
            for q, a in [(" ", "a-empty-q"), ("q-empty-a", "\n"), ("q-kept", "a-kept")]
        ]

        _events(_post(client, _body(arthur_book, turns=turns)))

        first = asking["llms"].calls[0]["messages"]
        assert [m["content"] for m in first[1:-1]] == ["q-kept", "a-kept"]

    def test_get_is_not_allowed(self, client, asking):
        assert client.get(reverse("ask_book_chat")).status_code == 405

    def test_requires_login(self, client, arthur_book, fake):
        assert _post(client, _body(arthur_book)).status_code in (302, 401, 403)
        assert fake["llms"].calls == []

    def test_csrf_is_checked(self, user, arthur_book, fake):
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)

        assert _post(client, _body(arthur_book)).status_code == 403
        assert fake["llms"].calls == []
