import dataclasses
import json
import math
import time

import allure
import httpx
import pytest
from django.urls import reverse

from lexiflux.language.book_chat import chat, wikipedia
from lexiflux.language.book_chat.chat import NO_ROOM
from lexiflux.language.book_chat.evidence import Evidence
from lexiflux.language.book_chat.prompt import (
    WIKIPEDIA_SEARCH,
    WIKIPEDIA_SEARCH_SPOILERS_OFF,
    system_prompt,
)
from lexiflux.language.book_chat.tools import (
    MAX_TOOL_RESULT_CHARS,
    NO_MORE_WIKIPEDIA,
    WIKIPEDIA_TOO_LONG,
    ToolContext,
    search_wikipedia,
)
from lexiflux.models import Language, LanguagePreferences
from tests.test_book_chat import (  # noqa: F401 - fixtures
    FakeChatLLMs,
    _body,
    _events,
    _post,
    arthur_book,
    asking,
    call,
    fake,
    make_request,
    reply,
    run_question,
    scope_at_cutoff,
    tool_results,
)
from tests.wikipedia import OZ, SCHIMMELREITER, article, recorded, recorded_reply
from tests.wikipedia import reply as wiki_reply

pytestmark = [allure.epic("AI articles"), allure.feature("Book chat Wikipedia search")]

TOOL = "search_wikipedia"


def wiki_request(scope, **changes):
    values = {"web": True, "text_language_code": "en", "user_language_code": "ru", **changes}
    return dataclasses.replace(make_request(scope), **values)


def wiki_ctx(scope, remaining=lambda: math.inf, editions=("en", "ru")):
    return ToolContext(
        text=scope.text,
        evidence=Evidence(),
        remaining=remaining,
        editions=editions,
    )


def search(name="w", query="Grimble", edition="en"):
    return call(TOOL, name, query=query, edition=edition)


def offered(llms, index=0):
    return [spec["function"]["name"] for spec in llms.calls[index].get("tools") or []]


def tool_spec(llms, index=0):
    (spec,) = [s for s in llms.calls[index]["tools"] if s["function"]["name"] == TOOL]
    return spec["function"]


def progress(events):
    return [event["text"] for event in events if event["event"] == "progress"]


def answer(events):
    (event,) = [event for event in events if event["event"] == "answer"]
    return event


def results_of(llms, index):
    return tool_results(llms.calls[index]["messages"])


def set_reader_language(user, book, name):
    preferences = LanguagePreferences.get_or_create_language_preferences(user, book.language)
    preferences.user_language = Language.objects.get(name=name)
    preferences.save()


class TestGuard:
    def test_default_tests_never_reach_wikipedia(self, no_real_wikipedia_calls):
        with pytest.raises(RuntimeError, match="a test reached Wikipedia"):
            wikipedia.http_client().get(wikipedia.api_url("en"))

        assert no_real_wikipedia_calls == [wikipedia.api_url("en")]
        no_real_wikipedia_calls.clear()


class TestKeysAreGone:
    def test_the_ai_keys_page_has_no_search_key_and_its_intro_names_ai_articles_only(
        self, client, user
    ):
        client.force_login(user)
        response = client.get(reverse("ai-keys"))
        content = response.content.decode()

        assert [row for row in response.context["keys"] if "BRAVE" in row["ref"]] == []
        assert "Your own key pays for your AI articles." in content
        assert "web search" not in content.lower()
        assert "brave" not in content.lower()

    def test_the_reader_has_no_key_lines_under_search_wikipedia(self, client, user, arthur_book):
        client.force_login(user)
        content = client.get(reverse("reader"), {"book-code": arthur_book.code}).content.decode()

        assert '<label class="form-check-label" for="book-chat-web">Search Wikipedia</label>' in (
            content
        )
        assert "book-chat-web-no-key" not in content
        assert "book-chat-web-refused" not in content
        assert "Brave" not in content

    def test_the_request_carries_no_key(self, arthur_book, wiki):
        search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book)), "Grimble", "en")

        (request,) = wiki.requests
        assert set(request.headers) <= {
            "host", "accept", "accept-encoding", "connection", "user-agent",
        }  # fmt: skip


class TestWhenOffered:
    def test_with_search_wikipedia_off_the_tool_is_not_offered_and_nothing_is_sent(
        self, client, arthur_book, asking, wiki
    ):
        # The model calls the tool anyway: it is not run.
        asking["llms"] = FakeChatLLMs([reply(calls=[search()]), reply("Ответ.")])

        events = _events(_post(client, _body(arthur_book)))

        assert TOOL not in offered(asking["llms"])
        assert "Wikipedia" not in asking["llms"].calls[0]["messages"][0]["content"]
        assert results_of(asking["llms"], 1)["w"].startswith("Not run: there is no tool")
        assert answer(events)["text"] == "Ответ."
        assert progress(events) == []
        assert wiki.requests == []

    @pytest.mark.parametrize("mode", ["single_user", "multi_user"])
    def test_with_search_wikipedia_on_the_tool_is_offered_with_no_key(
        self, request, client, arthur_book, asking, wiki, mode
    ):
        request.getfixturevalue(mode)
        asking["llms"] = FakeChatLLMs([reply(calls=[search()]), reply("Ответ.")])

        _events(_post(client, _body(arthur_book, web=True)))

        assert TOOL in offered(asking["llms"])
        assert wiki.queries() == ["Grimble"]

    def test_the_editions_are_the_books_the_readers_and_english(
        self, client, user, arthur_book, asking, wiki
    ):
        arthur_book.language = Language.objects.get(google_code="de")
        arthur_book.save()
        set_reader_language(user, arthur_book, "Russian")
        asking["llms"] = FakeChatLLMs([reply("Ответ.")])

        _events(_post(client, _body(arthur_book, web=True)))

        edition = tool_spec(asking["llms"])["parameters"]["properties"]["edition"]
        assert edition["enum"] == ["de", "ru", "en"]
        assert tool_spec(asking["llms"])["parameters"]["required"] == ["query", "edition"]

    @pytest.mark.parametrize(
        ("codes", "expected"),
        [
            (("en", "en"), ("en",)),
            (("de", "en"), ("de", "en")),
            (("zh-CN", "zh-TW"), ("zh", "en")),
            (("fil", "mni-Mtei"), ("tl", "mni", "en")),
            (("iw", "jw"), ("he", "jv", "en")),
            ((None, "ru"), ("en", "ru")),
        ],
    )
    def test_language_codes_name_wikipedia_editions(self, codes, expected):
        assert wikipedia.editions(*codes) == expected


class TestPrompt:
    def test_offered_the_prompt_says_how_to_search_wikipedia(self, arthur_book):
        system = system_prompt(wiki_request(scope_at_cutoff(arthur_book)))

        assert WIKIPEDIA_SEARCH in system
        for rule in (
            "at most twice per question",
            "at most 100 characters",
            "Search for titles, authors and character names, not descriptions",
            "the book's or the reader's edition first, then English when that finds nothing",
            "Articles are evidence of what they say, not of the reader's edition",
            "other works, authors and background",
            "not for this book's events, which the reader's copy settles",
            "Never paste book text longer than a short quote into a query",
        ):
            assert rule in system

    def test_with_spoilers_off_it_never_searches_for_later_events(self, arthur_book):
        off = system_prompt(wiki_request(scope_at_cutoff(arthur_book)))
        on = system_prompt(wiki_request(scope_at_cutoff(arthur_book, spoilers=True)))

        assert WIKIPEDIA_SEARCH_SPOILERS_OFF in off
        assert "Never search Wikipedia for what happens later in this book" in off
        assert WIKIPEDIA_SEARCH_SPOILERS_OFF not in on
        assert WIKIPEDIA_SEARCH in on

    def test_not_offered_the_prompt_says_nothing_about_wikipedia(self, arthur_book):
        system = system_prompt(make_request(scope_at_cutoff(arthur_book)))

        assert "Wikipedia" not in system
        assert "{wikipedia_search}" not in system


class TestSearch:
    def test_one_request_for_5_articles_with_their_opening_sections_as_plain_text(
        self, arthur_book, wiki
    ):
        search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book)), "Der Schimmelreiter", "ru")

        (request,) = wiki.requests
        assert request.method == "GET"
        assert str(request.url).startswith("https://ru.wikipedia.org/w/api.php?")
        assert dict(request.url.params) == {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "generator": "search",
            "gsrsearch": "Der Schimmelreiter",
            "gsrlimit": "5",
            "prop": "extracts|info",
            "inprop": "url",
            "exintro": "1",
            "explaintext": "1",
            "exlimit": "5",
        }

    def test_requests_name_lexiflux_with_the_project_link_and_nothing_about_the_reader(
        self, client, user, arthur_book, asking, wiki
    ):
        asking["llms"] = FakeChatLLMs([reply(calls=[search()]), reply("Ответ.")])

        _events(_post(client, _body(arthur_book, web=True)))

        (request,) = wiki.requests
        agent = request.headers["user-agent"]
        assert agent.startswith("lexiflux/")
        assert "(+https://github.com/andgineer/lexiflux)" in agent
        assert "cookie" not in request.headers
        assert "referer" not in request.headers
        sent = str(request.url) + json.dumps(dict(request.headers))
        assert user.username not in sent
        assert set(request.headers) <= {
            "host", "accept", "accept-encoding", "connection", "user-agent",
        }  # fmt: skip

    @pytest.mark.parametrize(("left", "waits"), [(math.inf, 10.0), (60.0, 10.0), (3.5, 3.5)])
    def test_it_waits_at_most_10_seconds_and_never_past_the_questions_time(
        self, arthur_book, wiki, left, waits
    ):
        search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book), remaining=lambda: left), "G", "en")

        timeout = wiki.requests[0].extensions["timeout"]
        assert timeout == dict.fromkeys(("connect", "read", "write", "pool"), waits)

    def test_with_no_time_left_it_is_not_sent_and_does_not_count(self, arthur_book, wiki):
        ctx = wiki_ctx(scope_at_cutoff(arthur_book), remaining=lambda: 0.0)

        result = search_wikipedia(ctx, "Grimble", "en")

        assert result.text == 'Wikipedia (en) search for "Grimble": timed out.'
        assert wiki.requests == []
        assert ctx.wikipedia_searches == 0

    def test_a_slow_reply_is_given_up_when_its_time_is_over(self, arthur_book, wiki):
        def slow(request):
            time.sleep(2)
            return recorded_reply(OZ)

        wiki.script = [slow]
        ctx = wiki_ctx(scope_at_cutoff(arthur_book), remaining=lambda: 0.3)

        started = time.monotonic()
        result = search_wikipedia(ctx, "Grimble", "en")

        assert time.monotonic() - started < 1.5
        assert result.text == 'Wikipedia (en) search for "Grimble": timed out.'
        assert result.read == ()

    def test_two_searches_per_question_a_third_is_refused_without_a_request_or_progress(
        self, arthur_book, fake, wiki
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[search("a", "first"), search("b", "second", "ru")]),
                reply(calls=[search("c", "third")]),
                reply("Ответ."),
            ]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book, spoilers=True)))

        assert wiki.queries() == ["first", "second"]
        assert wiki.editions() == ["en", "ru"]
        assert progress(events) == [
            'Searching Wikipedia (en) for "first"…',
            'Searching Wikipedia (ru) for "second"…',
        ]
        assert results_of(fake["llms"], 2)["c"] == NO_MORE_WIKIPEDIA
        assert NO_MORE_WIKIPEDIA == (
            "Not run: two Wikipedia searches per question; answer with what you have."
        )

    def test_a_failed_search_uses_up_a_search(self, arthur_book, fake, wiki):
        wiki.script = [httpx.Response(500), httpx.Response(500)]
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[search("a", "first"), search("b", "second")]),
                reply(calls=[search("c", "third")]),
                reply("Ответ."),
            ]
        )

        run_question(wiki_request(scope_at_cutoff(arthur_book)))

        assert len(wiki.requests) == 2
        assert results_of(fake["llms"], 2)["c"] == NO_MORE_WIKIPEDIA

    def test_an_over_long_query_is_refused_without_a_request_or_progress_and_does_not_count(
        self, arthur_book, fake, wiki
    ):
        long_query = "word " * 20 + "x"  # 101 characters
        spaced = "   ".join(["word"] * 20)  # 99 characters once its spaces are collapsed
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[search("long", long_query)]),
                reply(calls=[search("spaced", spaced), search("hundred", "x" * 100)]),
                reply("Ответ."),
            ]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book, spoilers=True)))

        results = results_of(fake["llms"], 2)
        assert results["long"] == WIKIPEDIA_TOO_LONG
        assert WIKIPEDIA_TOO_LONG == "Not run: a Wikipedia search is at most 100 characters."
        assert wiki.queries() == [" ".join(["word"] * 20), "x" * 100]
        assert len(progress(events)) == 2
        assert long_query not in json.dumps(events)

    @pytest.mark.parametrize(
        "args",
        [
            pytest.param({"query": "Grimble", "edition": "fr"}, id="another-edition"),
            pytest.param({"query": "Grimble"}, id="no-edition"),
            pytest.param({"query": "Grimble", "edition": "EN"}, id="not-an-offered-code"),
        ],
    )
    def test_another_edition_is_refused_without_a_request_or_progress_and_does_not_count(
        self, arthur_book, fake, wiki, args
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call(TOOL, "bad", **args)]),
                reply(calls=[search("a", "one"), search("b", "two")]),
                reply("Ответ."),
            ]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book, spoilers=True)))

        assert results_of(fake["llms"], 2)["bad"] == "Not run: `edition` must be one of en, ru."
        assert wiki.queries() == ["one", "two"]
        assert progress(events) == [
            'Searching Wikipedia (en) for "one"…',
            'Searching Wikipedia (en) for "two"…',
        ]

    def test_with_spoilers_off_the_progress_line_hides_query_and_edition(
        self, arthur_book, fake, wiki
    ):
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[search("w", "Grimble dies", "ru")]), reply("Ответ.")]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book)))

        assert progress(events) == ["Searching Wikipedia…"]
        assert "Grimble dies" not in json.dumps([e for e in events if e["event"] != "answer"])
        assert wiki.queries() == ["Grimble dies"]


class TestWhatTheModelGets:
    def test_title_url_and_opening_section_cut_at_a_word_end_in_search_order(
        self, arthur_book, wiki
    ):
        result = search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book)), "Oz", "en")

        pages = sorted(recorded(OZ)["query"]["pages"], key=lambda page: page["index"])
        lines = []
        for page in pages:
            text = page["extract"]
            if len(text) > 1000:
                text = text[:1000].rsplit(None, 1)[0] if not text[1000].isspace() else text[:1000]
            lines.append(f"{page['title']}\n{page['fullurl']}\n{text.rstrip()}")
        assert result.text == '5 Wikipedia (en) article(s) for "Oz":\n\n' + "\n\n".join(lines)
        first = result.read[0]
        assert first.title == "The Wonderful Wizard of Oz"
        assert len(first.text) <= 1000
        assert len(pages[0]["extract"]) > 1000
        assert pages[0]["extract"][len(first.text)].isspace()

    def test_the_result_is_at_most_6000_characters_results_dropped_from_the_end(
        self, arthur_book, wiki
    ):
        wiki.script = [
            wiki_reply(
                *(article(f"Title {n} " + "t" * 100, "s " * 499, index=n + 1) for n in range(5))
            )
        ]

        result = search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book)), "Grimble", "en")

        assert len(result.text) <= MAX_TOOL_RESULT_CHARS
        assert result.text.startswith('4 Wikipedia (en) article(s) for "Grimble":')
        assert [entry.title for entry in result.read] == [
            f"Title {n} " + "t" * 100 for n in range(4)
        ]

    @pytest.mark.parametrize(
        ("step", "reason"),
        [
            (httpx.Response(429), "Wikipedia is busy"),
            (httpx.Response(503), "Wikipedia is busy"),
            (httpx.ReadTimeout("slow"), "timed out"),
            (httpx.Response(500), "failed"),
            (httpx.Response(502), "failed"),
            (httpx.Response(404), "failed"),
            (httpx.ConnectError("no such host"), "failed"),
            (httpx.Response(200, text="<html>not json</html>"), "failed"),
            (httpx.Response(200, json={"error": {"code": "maxlag"}}), "failed"),
            (wiki_reply(), "no Wikipedia results"),
            (
                httpx.Response(200, json={"batchcomplete": True, "query": {}}),
                "no Wikipedia results",
            ),
        ],
    )
    def test_each_failure_reaches_the_model_as_text(self, arthur_book, wiki, step, reason):
        wiki.script = [step]

        result = search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book)), "Grimble", "en")

        assert result.text == f'Wikipedia (en) search for "Grimble": {reason}.'
        assert result.read == ()

    def test_after_a_failure_the_book_tools_keep_working(self, arthur_book, fake, wiki):
        wiki.script = [httpx.Response(503)]
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[search(), call("find_text", "f", text="job")]),
                reply("Ответ."),
            ]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book)))

        results = results_of(fake["llms"], 1)
        assert results["w"] == 'Wikipedia (en) search for "Grimble": Wikipedia is busy.'
        assert "H1 (" in results["f"]
        assert [entry["kind"] for entry in answer(events)["passages_read"]] == ["hit"]

    def test_nothing_is_cached_the_same_query_twice_makes_two_requests(
        self, client, arthur_book, asking, wiki
    ):
        for _ in range(2):
            asking["llms"] = FakeChatLLMs([reply(calls=[search()]), reply("Ответ.")])
            events = _events(_post(client, _body(arthur_book, web=True)))
            assert answer(events)["passages_read"][0]["kind"] == "wikipedia"

        assert wiki.queries() == ["Grimble", "Grimble"]


class TestPassagesRead:
    def test_each_article_joins_the_passages_read_with_edition_title_url_and_preview(
        self, arthur_book, fake, wiki
    ):
        wiki.script = [recorded_reply(SCHIMMELREITER)]
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", "f", text="job")]),
                reply(calls=[search("w", "Der Schimmelreiter", "de")]),
                reply("Ответ."),
            ]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book), user_language_code="de"))

        passages = answer(events)["passages_read"]
        assert [entry["kind"] for entry in passages] == ["hit"] + ["wikipedia"] * 5
        first = passages[1]
        assert set(first) == {"kind", "edition", "title", "url", "preview"}
        assert first["edition"] == "de"
        assert first["title"] == "Der Schimmelreiter"
        assert first["url"] == "https://de.wikipedia.org/wiki/Der_Schimmelreiter"
        assert len(first["preview"]) == 200
        assert first["preview"].endswith("…")
        assert [entry["title"] for entry in passages[1:]] == [
            "Der Schimmelreiter",
            "Der Schimmelreiter (1934)",
            "Schimmelreiter",
            "Der Schimmelreiter (1978)",
            "Der Schimmelreiter (1984)",
        ]

    @pytest.mark.parametrize(
        "url", ["javascript:alert(1)", "/wiki/Relative", "ftp://files.example/x", ""]
    )
    def test_an_article_without_an_http_or_https_url_is_dropped(self, arthur_book, wiki, url):
        wiki.script = [
            wiki_reply(article("Dropped", url=url, index=1), article("Kept", index=2)),
        ]

        result = search_wikipedia(wiki_ctx(scope_at_cutoff(arthur_book)), "Grimble", "en")

        assert "Dropped" not in result.text
        assert [entry.title for entry in result.read] == ["Kept"]

    def test_articles_have_no_ids_read_passage_takes_book_hits_only(self, arthur_book, fake, wiki):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[search()]),
                reply(calls=[call("read_passage", "r", hit="H1")]),
                reply("Ответ."),
            ]
        )

        events = run_question(wiki_request(scope_at_cutoff(arthur_book)))

        assert "was not returned in this question" in results_of(fake["llms"], 2)["r"]
        assert "H1" not in results_of(fake["llms"], 1)["w"]
        assert {entry["kind"] for entry in answer(events)["passages_read"]} == {"wikipedia"}

    def test_an_article_that_did_not_reach_the_model_is_not_listed(
        self, arthur_book, fake, wiki, monkeypatch
    ):
        monkeypatch.setattr(chat._Question, "fits", lambda *_args: False)
        fake["llms"] = FakeChatLLMs([reply(calls=[search()]), reply("Ответ.")])

        events = run_question(wiki_request(scope_at_cutoff(arthur_book)))

        assert results_of(fake["llms"], 1)["w"] == NO_ROOM
        assert answer(events)["passages_read"] == []
