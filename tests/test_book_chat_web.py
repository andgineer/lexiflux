import dataclasses
import json
import math
import os
import time

import allure
import httpx
import pytest
from django.urls import reverse
from llmbroker import AuthError, ProviderError

from lexiflux.language import key_store
from lexiflux.language.book_chat import chat, web_search
from lexiflux.language.book_chat.chat import NO_ROOM
from lexiflux.language.book_chat.evidence import Evidence
from lexiflux.language.book_chat.prompt import WEB_SEARCH, WEB_SEARCH_SPOILERS_OFF, system_prompt
from lexiflux.language.book_chat.tools import MAX_TOOL_RESULT_CHARS, ONE_WEB_SEARCH, ToolContext
from lexiflux.language.book_chat.tools import web_search as web_search_tool
from lexiflux.models import AIKey
from tests.brave import brave_reply, brave_result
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

pytestmark = [allure.epic("AI articles"), allure.feature("Book chat web search")]

OWN_KEY = "brave-own-key-5c1d"
SERVER_KEY = "brave-server-key-8e2f"
REF = web_search.BRAVE_KEY_REF


def web_request(scope, key=OWN_KEY, **changes):
    return dataclasses.replace(make_request(scope, **changes), web=True, web_key=key)


def web_ctx(scope, key=OWN_KEY, remaining=lambda: math.inf):
    return ToolContext(text=scope.text, evidence=Evidence(), remaining=remaining, web_key=key)


def offered(llms, index=0):
    return [spec["function"]["name"] for spec in llms.calls[index].get("tools") or []]


def progress(events):
    return [event["text"] for event in events if event["event"] == "progress"]


def answer(events):
    (event,) = [event for event in events if event["event"] == "answer"]
    return event


def results_of(llms, index):
    return tool_results(llms.calls[index]["messages"])


class TestGuard:
    def test_default_tests_never_reach_brave_or_read_the_developers_key(
        self, no_real_brave_calls, single_user
    ):
        with pytest.raises(RuntimeError, match="a test reached Brave"):
            web_search.http_client().get(web_search.BRAVE_URL)

        assert no_real_brave_calls == [web_search.BRAVE_URL]
        no_real_brave_calls.clear()
        assert os.environ.get(REF) is None
        assert not web_search.env_file().exists()
        assert web_search.server_key() is None


class TestKey:
    def test_the_readers_own_key_comes_first(self, user, single_user, server_keys):
        server_keys(REF, SERVER_KEY)
        key_store.save_own_key(user, REF, OWN_KEY)

        assert web_search.brave_key(user.id) == OWN_KEY

    def test_single_user_without_an_own_key_uses_the_environment_then_env_file(
        self, user, single_user, server_keys, tmp_path, monkeypatch
    ):
        assert web_search.brave_key(user.id) is None
        (tmp_path / ".env").write_text(f"{REF}=from-env-file\n", encoding="utf-8")
        assert web_search.brave_key(user.id) == "from-env-file"
        server_keys(REF, SERVER_KEY)
        assert web_search.brave_key(user.id) == SERVER_KEY
        monkeypatch.setenv(REF, "  ")
        assert web_search.brave_key(user.id) == "from-env-file"

    def test_multi_user_never_uses_the_servers_key(self, user, multi_user, server_keys, tmp_path):
        (tmp_path / ".env").write_text(f"{REF}=from-env-file\n", encoding="utf-8")
        server_keys(REF, SERVER_KEY)
        assert web_search.brave_key(user.id) is None

        key_store.save_own_key(user, REF, OWN_KEY)
        assert web_search.brave_key(user.id) == OWN_KEY

    @pytest.mark.parametrize(
        ("mode", "expected"), [("single_user", SERVER_KEY), ("multi_user", None)]
    )
    def test_a_saved_key_that_no_longer_decrypts_counts_as_not_set(
        self, request, user, server_keys, mode, expected
    ):
        request.getfixturevalue(mode)
        server_keys(REF, SERVER_KEY)
        AIKey.objects.create(user=user, ref=REF, encrypted="not-a-fernet-token")

        assert web_search.brave_key(user.id) == expected


class TestKeysPage:
    def test_the_web_search_key_is_listed_with_lexifluxs_hint(self, client, user, server_keys):
        client.force_login(user)
        response = client.get(reverse("ai-keys"))
        rows = {row["ref"]: row for row in response.context["keys"]}
        brave = rows[REF]

        assert list(rows)[-1] == REF
        assert brave["name"] == "Brave Search"
        assert brave["web"] is True
        assert brave["pool"] is False
        assert [ref for ref, row in rows.items() if row["web"]] == [REF]
        assert brave["hint_html"] == (
            'Brave Search API key, Search plan: <a href="https://brave.com/search/api/"'
            ' target="_blank" rel="noopener">https://brave.com/search/api/</a> — Brave gives $5'
            " of free credit a month, about 1,000 searches"
        )
        assert brave["effort"] == "Signup with a phone or card check"

    def test_the_intro_says_own_keys_pay_for_articles_and_web_searches(
        self, client, user, server_keys
    ):
        client.force_login(user)
        content = client.get(reverse("ai-keys")).content.decode()

        assert (
            "Your own keys pay for your AI articles and book chat&#x27;s web searches." in (content)
            or "Your own keys pay for your AI articles and book chat's web searches." in content
        )

    @pytest.mark.parametrize(
        ("mode", "source"), [("single_user", "server"), ("multi_user", "none")]
    )
    def test_the_row_says_whose_key_it_is(self, request, client, user, server_keys, mode, source):
        request.getfixturevalue(mode)
        server_keys(REF, SERVER_KEY)
        client.force_login(user)

        content = client.get(reverse("ai-keys")).content.decode()
        rows = {row["ref"]: row for row in client.get(reverse("ai-keys")).context["keys"]}

        assert rows[REF]["source"] == source
        assert SERVER_KEY not in content

    def test_the_key_is_saved_and_cleared_like_any_other(self, client, user, server_keys):
        client.force_login(user)

        saved = client.post(
            reverse("ai_key_api", args=[REF]),
            data=json.dumps({"key": OWN_KEY}),
            content_type="application/json",
        )
        assert saved.json()["key"]["source"] == "own"
        assert saved.json()["key"]["last4"] == OWN_KEY[-4:]
        assert key_store.own_key(user.id, REF) == OWN_KEY

        cleared = client.delete(reverse("ai_key_api", args=[REF]))
        assert cleared.json()["key"]["source"] == "none"
        assert key_store.own_key(user.id, REF) is None


class TestWhenOffered:
    @pytest.mark.parametrize(
        ("mode", "web", "own_key", "server_key"),
        [
            pytest.param("single_user", False, True, True, id="search-the-web-off"),
            pytest.param("single_user", True, False, False, id="on-without-a-key"),
            pytest.param("multi_user", True, False, True, id="multi-user-with-only-a-server-key"),
        ],
    )
    def test_without_the_flag_or_a_key_the_tool_is_not_offered_and_nothing_is_sent(
        self, request, client, user, arthur_book, asking, brave, server_keys, mode, web, own_key,
        server_key,
    ):  # fmt: skip
        request.getfixturevalue(mode)
        if own_key:
            key_store.save_own_key(user, REF, OWN_KEY)
        if server_key:
            server_keys(REF, SERVER_KEY)
        # The model calls the tool anyway: it is not run.
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("web_search", "w", query="Arthur novels")]), reply("Ответ.")]
        )

        events = _events(_post(client, _body(arthur_book, web=web)))

        assert events[0]["web"] is False
        assert "web_search" not in offered(asking["llms"])
        assert "web_search" not in asking["llms"].calls[0]["messages"][0]["content"]
        assert results_of(asking["llms"], 1)["w"].startswith("Not run: there is no tool")
        assert answer(events)["text"] == "Ответ."
        assert progress(events) == []
        assert brave.requests == []

    @pytest.mark.parametrize(
        ("mode", "own_key"),
        [
            pytest.param("multi_user", True, id="own-key"),
            pytest.param("single_user", False, id="server-key"),
        ],
    )
    def test_with_the_flag_and_a_key_the_tool_is_offered_and_scope_says_web_on(
        self, request, client, user, arthur_book, asking, brave, server_keys, mode, own_key
    ):
        request.getfixturevalue(mode)
        server_keys(REF, SERVER_KEY)
        if own_key:
            key_store.save_own_key(user, REF, OWN_KEY)
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("web_search", "w", query="Arthur novels")]), reply("Ответ.")]
        )

        events = _events(_post(client, _body(arthur_book, web=True)))

        assert events[0]["web"] is True
        assert "web_search" in offered(asking["llms"])
        assert brave.requests[0].headers["X-Subscription-Token"] == (
            OWN_KEY if own_key else SERVER_KEY
        )

    def test_the_key_is_read_once_per_question(
        self, client, user, arthur_book, asking, brave, monkeypatch, multi_user
    ):
        key_store.save_own_key(user, REF, OWN_KEY)
        reads = []
        real = key_store.own_key

        def counting(user_id, ref):
            reads.append(ref)
            return real(user_id, ref)

        monkeypatch.setattr(key_store, "own_key", counting)
        asking["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("web_search", "a", query="one")]),
                reply(calls=[call("web_search", "b", query="two")]),
                reply("Ответ."),
            ]
        )

        _events(_post(client, _body(arthur_book, web=True)))

        assert reads.count(REF) == 1

    def test_the_key_is_not_read_with_search_the_web_off(
        self, client, user, arthur_book, asking, monkeypatch
    ):
        reads = []
        monkeypatch.setattr(key_store, "own_key", lambda user_id, ref: reads.append(ref))
        asking["llms"] = FakeChatLLMs([reply("Ответ.")])

        _events(_post(client, _body(arthur_book)))

        assert REF not in reads


class TestPrompt:
    def test_offered_the_prompt_says_how_to_use_web_search(self, arthur_book):
        system = system_prompt(web_request(scope_at_cutoff(arthur_book)))

        assert WEB_SEARCH in system
        for rule in (
            "once per question",
            "at most 100 characters",
            "other works, authors and background",
            "not for this book's events, which the reader's copy settles",
            "evidence of what they say, not of the reader's edition",
            "Never paste book text longer than a short quote into a query",
        ):
            assert rule in system

    def test_with_spoilers_off_it_never_searches_for_later_events(self, arthur_book):
        off = system_prompt(web_request(scope_at_cutoff(arthur_book)))
        on = system_prompt(web_request(scope_at_cutoff(arthur_book, spoilers=True)))

        assert WEB_SEARCH_SPOILERS_OFF in off
        assert "Never search the web for what happens later in this book" in off
        assert WEB_SEARCH_SPOILERS_OFF not in on
        assert WEB_SEARCH in on

    @pytest.mark.parametrize(("web", "key"), [(True, None), (False, OWN_KEY)])
    def test_not_offered_the_prompt_says_nothing_about_the_web(self, arthur_book, web, key):
        req = dataclasses.replace(make_request(scope_at_cutoff(arthur_book)), web=web, web_key=key)
        system = system_prompt(req)

        assert "web_search" not in system
        assert "{web_search}" not in system


class TestSearch:
    def test_the_request_asks_brave_for_at_most_5_results_with_the_key(self, arthur_book, brave):
        web_search_tool(web_ctx(scope_at_cutoff(arthur_book)), "Arthur Grimble")

        (request,) = brave.requests
        assert request.method == "GET"
        assert str(request.url).startswith("https://api.search.brave.com/res/v1/llm/context?")
        assert request.url.params["q"] == "Arthur Grimble"
        assert request.url.params["maximum_number_of_urls"] == "5"
        assert request.headers["X-Subscription-Token"] == OWN_KEY

    @pytest.mark.parametrize(("left", "waits"), [(math.inf, 10.0), (60.0, 10.0), (3.5, 3.5)])
    def test_it_waits_at_most_10_seconds_and_never_past_the_questions_time(
        self, arthur_book, brave, left, waits
    ):
        web_search_tool(web_ctx(scope_at_cutoff(arthur_book), remaining=lambda: left), "Grimble")

        timeout = brave.requests[0].extensions["timeout"]
        assert timeout == dict.fromkeys(("connect", "read", "write", "pool"), waits)

    def test_with_no_time_left_it_is_not_sent_and_does_not_count(self, arthur_book, brave):
        ctx = web_ctx(scope_at_cutoff(arthur_book), remaining=lambda: 0.0)

        result = web_search_tool(ctx, "Grimble")

        assert result.text == 'Web search for "Grimble": timed out.'
        assert brave.requests == []
        assert ctx.web_searched is False

    def test_a_slow_reply_is_given_up_when_its_time_is_over(self, arthur_book, brave):
        def slow(request):
            time.sleep(2)
            return brave_reply(brave_result("https://example.org/late"))

        brave.script = [slow]
        ctx = web_ctx(scope_at_cutoff(arthur_book), remaining=lambda: 0.3)

        started = time.monotonic()
        result = web_search_tool(ctx, "Grimble")

        assert time.monotonic() - started < 1.5
        assert result.text == 'Web search for "Grimble": timed out.'
        assert result.read == ()

    def test_a_query_over_100_characters_is_refused_and_does_not_count(
        self, arthur_book, fake, brave
    ):
        long_query = "word " * 20 + "x"  # 101 characters
        spaced = "   ".join(["word"] * 20)  # 99 characters once its spaces are collapsed
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("web_search", "long", query=long_query)]),
                reply(calls=[call("web_search", "spaced", query=spaced)]),
                reply("Ответ."),
            ]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book, spoilers=True)))

        results = results_of(fake["llms"], 2)
        assert results["long"] == "Not searched: a web search is at most 100 characters."
        assert progress(events)[0] == f'Searching the web for "{long_query}"…'
        assert "1 web result(s)" in results["spaced"]
        assert brave.queries() == [" ".join(["word"] * 20)]

    def test_a_query_of_100_characters_is_searched(self, arthur_book, brave):
        query = "x" * 100

        web_search_tool(web_ctx(scope_at_cutoff(arthur_book)), query)

        assert brave.queries() == [query]

    def test_with_spoilers_off_the_progress_line_hides_the_query(self, arthur_book, fake, brave):
        long_query = "secret " * 15  # over 100 characters: refused, still a progress line
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("web_search", "l", query=long_query)]),
                reply(calls=[call("web_search", "w", query="Grimble dies")]),
                reply("Ответ."),
            ]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        assert progress(events) == ["Searching the web…", "Searching the web…"]
        assert "Grimble dies" not in json.dumps([e for e in events if e["event"] != "answer"])
        assert "secret" not in json.dumps(events)
        assert brave.queries() == ["Grimble dies"]

    def test_with_spoilers_off_book_tools_still_name_what_they_search(
        self, arthur_book, fake, brave
    ):
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", "f", text="job")]), reply("Ок.")]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        assert progress(events) == ['Searching the book for "job"…']

    def test_one_request_per_question_later_calls_are_not_run_and_show_no_progress(
        self, arthur_book, fake, brave
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("web_search", "a", query="first"),
                        call("web_search", "b", query="second"),
                    ]
                ),
                reply(calls=[call("web_search", "c", query="third")]),
                reply("Ответ."),
            ]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book, spoilers=True)))

        assert brave.queries() == ["first"]
        assert progress(events) == ['Searching the web for "first"…']
        assert results_of(fake["llms"], 1)["b"] == ONE_WEB_SEARCH
        assert results_of(fake["llms"], 2)["c"] == ONE_WEB_SEARCH
        assert ONE_WEB_SEARCH == "Not run: one web search per question; answer with what you have."

    def test_a_failed_search_also_counts_as_the_questions_search(self, arthur_book, fake, brave):
        brave.script = [httpx.Response(500)]
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("web_search", "a", query="first")]),
                reply(calls=[call("web_search", "b", query="second")]),
                reply("Ответ."),
            ]
        )

        run_question(web_request(scope_at_cutoff(arthur_book)))

        assert len(brave.requests) == 1
        assert results_of(fake["llms"], 2)["b"] == ONE_WEB_SEARCH

    def test_the_model_gets_title_url_and_snippets_cut_at_a_word_end(self, arthur_book, brave):
        # 1,601 characters; the 1,000th falls inside a word.
        long_snippet = "a " + " ".join(f"word{n:03d}" for n in range(200))
        brave.script = [
            brave_reply(
                brave_result("https://one.example/a", "First page", ["Alpha.", "Beta.", "Gamma."]),
                brave_result("https://www.two.example/b", None, ["Untitled text."]),
                brave_result("https://three.example/c", "Long page", [long_snippet]),
            )
        ]

        result = web_search_tool(web_ctx(scope_at_cutoff(arthur_book)), "Grimble")

        cut = long_snippet[:1000].rsplit(" ", 1)[0]
        assert result.text == (
            '3 web result(s) for "Grimble":\n\n'
            "First page\nhttps://one.example/a\nAlpha.\n\nBeta.\n\nGamma.\n\n"
            "www.two.example\nhttps://www.two.example/b\nUntitled text.\n\n"
            f"Long page\nhttps://three.example/c\n{cut}"
        )
        assert len(cut) <= 1000
        assert long_snippet[len(cut)] == " "
        assert not long_snippet[1000].isspace()

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://files.example/x",
            "javascript:alert(1)",
            "/relative/page",
            "mailto:a@b.example",
            "",
        ],
    )
    def test_results_without_an_http_or_https_url_are_dropped(self, arthur_book, brave, url):
        brave.script = [
            brave_reply(
                brave_result(url, "Dropped", ["Dropped text."]),
                brave_result("http://kept.example/", "Kept", ["Kept text."]),
            )
        ]

        result = web_search_tool(web_ctx(scope_at_cutoff(arthur_book)), "Grimble")

        assert "Dropped" not in result.text
        assert result.text.startswith('1 web result(s) for "Grimble":')
        assert [entry.url for entry in result.read] == ["http://kept.example/"]

    def test_the_result_is_at_most_6000_characters_results_dropped_from_the_end(
        self, arthur_book, brave
    ):
        brave.script = [
            brave_reply(
                *(
                    brave_result(
                        f"https://site{n}.example/", f"Title {n} " + "t" * 400, ["s " * 499]
                    )
                    for n in range(5)
                )
            )
        ]

        result = web_search_tool(web_ctx(scope_at_cutoff(arthur_book)), "Grimble")

        assert len(result.text) <= MAX_TOOL_RESULT_CHARS
        assert result.text.startswith('4 web result(s) for "Grimble":')
        assert [entry.domain for entry in result.read] == [f"site{n}.example" for n in range(4)]
        assert "site4.example" not in result.text

    @pytest.mark.parametrize(
        ("step", "reason"),
        [
            (httpx.Response(401), "the search key was refused"),
            (httpx.Response(403), "the search key was refused"),
            (httpx.Response(429), "Brave is busy or out of credit"),
            (httpx.Response(402), "Brave is busy or out of credit"),
            (httpx.ReadTimeout("slow"), "timed out"),
            (httpx.Response(500), "failed"),
            (httpx.Response(503), "failed"),
            (httpx.Response(404), "failed"),
            (httpx.ConnectError("refused"), "failed"),
            (httpx.Response(200, text="<html>not json</html>"), "failed"),
            (brave_reply(), "no web results"),
            (httpx.Response(200, json={}), "no web results"),
            (brave_reply(brave_result("ftp://only.example/x")), "no web results"),
        ],
    )
    def test_each_failure_reaches_the_model_as_text(self, arthur_book, brave, step, reason):
        brave.script = [step]

        result = web_search_tool(web_ctx(scope_at_cutoff(arthur_book)), "Grimble")

        assert result.text == f'Web search for "Grimble": {reason}.'
        assert result.read == ()

    def test_after_a_failure_the_book_tools_keep_working(self, arthur_book, fake, brave):
        brave.script = [httpx.Response(503)]
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("web_search", "w", query="Grimble"),
                        call("find_text", "f", text="job"),
                    ]
                ),
                reply("Ответ."),
            ]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        results = results_of(fake["llms"], 1)
        assert results["w"] == 'Web search for "Grimble": failed.'
        assert "H1 (" in results["f"]
        assert [entry["kind"] for entry in answer(events)["passages_read"]] == ["hit"]

    @pytest.mark.parametrize(
        ("status", "refused"), [(401, True), (403, True), (429, False), (500, False)]
    )
    def test_a_refused_key_is_carried_by_the_answer_event(
        self, arthur_book, fake, brave, status, refused
    ):
        brave.script = [httpx.Response(status)]
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("web_search", "w", query="Grimble")]), reply("Ответ.")]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        assert answer(events)["web_key_refused"] is refused

    @pytest.mark.parametrize(
        ("failure", "status", "refused"),
        [
            pytest.param("final", 401, True, id="final-call-fails-after-refused"),
            pytest.param("key", 403, True, id="pool-key-refused-after-refused"),
            pytest.param("final", 429, False, id="final-call-fails-after-busy"),
        ],
    )
    def test_a_refused_key_is_also_carried_by_the_error_event_that_ends_the_question(
        self, arthur_book, fake, brave, failure, status, refused
    ):
        brave.script = [httpx.Response(status)]
        if failure == "final":
            after = [
                reply(calls=[call("find_text", "f1", text="job")]),
                reply(calls=[call("find_text", "f2", text="job")]),
                ProviderError("down", status=500),
            ]
        else:
            after = [AuthError("refused", status=401)]
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("web_search", "w", query="Grimble")]), *after]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        (error,) = [event for event in events if event["event"] == "error"]
        assert error["web_key_refused"] is refused
        assert [event["event"] for event in events if event["event"] == "answer"] == []

    def test_results_are_never_cached_the_same_query_twice_makes_two_requests(
        self, client, user, arthur_book, asking, brave, multi_user
    ):
        key_store.save_own_key(user, REF, OWN_KEY)
        for _ in range(2):
            asking["llms"] = FakeChatLLMs(
                [reply(calls=[call("web_search", "w", query="Grimble")]), reply("Ответ.")]
            )
            events = _events(_post(client, _body(arthur_book, web=True)))
            assert answer(events)["passages_read"][0]["kind"] == "web"

        assert brave.queries() == ["Grimble", "Grimble"]


class TestPassagesRead:
    def test_each_result_joins_the_passages_read_in_the_order_received(
        self, arthur_book, fake, brave
    ):
        long_text = "Grimble was a harbour master. " * 20
        brave.script = [
            brave_reply(
                brave_result("https://one.example/grimble", "Grimble", [long_text]),
                brave_result("https://two.example/porter", None, ["Night porters."]),
            )
        ]
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", "f", text="job")]),
                reply(calls=[call("web_search", "w", query="Grimble")]),
                reply("Ответ."),
            ]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        passages = answer(events)["passages_read"]
        assert [entry["kind"] for entry in passages] == ["hit", "web", "web"]
        first, second = passages[1:]
        assert set(first) == {"kind", "domain", "title", "url", "preview"}
        assert first["domain"] == "one.example"
        assert first["title"] == "Grimble"
        assert first["url"] == "https://one.example/grimble"
        assert len(first["preview"]) == 200
        assert first["preview"].endswith("…")
        assert " ".join(long_text.split()).startswith(first["preview"][:-1])
        assert second == {
            "kind": "web",
            "domain": "two.example",
            "title": "two.example",
            "url": "https://two.example/porter",
            "preview": "Night porters.",
        }

    def test_web_results_have_no_ids_read_passage_takes_book_hits_only(
        self, arthur_book, fake, brave
    ):
        fake["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("web_search", "w", query="Grimble")]),
                reply(calls=[call("read_passage", "r", hit="H1")]),
                reply("Ответ."),
            ]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        assert "was not returned in this question" in results_of(fake["llms"], 2)["r"]
        assert "H1" not in results_of(fake["llms"], 1)["w"]
        assert [entry["kind"] for entry in answer(events)["passages_read"]] == ["web"]

    def test_a_result_that_did_not_reach_the_model_is_not_listed(
        self, arthur_book, fake, brave, monkeypatch
    ):
        monkeypatch.setattr(chat._Question, "fits", lambda *_args: False)
        fake["llms"] = FakeChatLLMs(
            [reply(calls=[call("web_search", "w", query="Grimble")]), reply("Ответ.")]
        )

        events = run_question(web_request(scope_at_cutoff(arthur_book)))

        assert results_of(fake["llms"], 1)["w"] == NO_ROOM
        assert answer(events)["passages_read"] == []
