import hashlib
import os
from pathlib import Path

import allure
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.language.book_chat import calibre, look_inside, other_books, tools
from lexiflux.language.book_chat.evidence import Evidence
from lexiflux.language.book_chat.meaning import index
from lexiflux.language.book_chat.prompt import SPOILERS_OFF, system_prompt
from lexiflux.language.book_chat.tools import MAX_TOOL_RESULT_CHARS, ToolContext
from lexiflux.models import Author, Book, BookPage, Language
from tests.calibre_fakes import FakeCalibre
from tests.executables import python_program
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

pytestmark = [allure.epic("AI articles"), allure.feature("Book chat other books")]

RESOURCES = Path(__file__).parent / "resources"
EPUB = (RESOURCES / "genius.epub").read_bytes()
LIGHTHOUSE = (
    "The Lighthouse Keeper\n\nMarta climbed the lighthouse stairs every evening. "
    "She lit the great lamp and watched the fishing boats return.\n\n"
    "In the last chapter Marta sold the lighthouse to a painter and sailed to Lisbon."
).encode()


@pytest.fixture
def library(tmp_path, monkeypatch):
    return FakeCalibre(tmp_path / "calibre").use(monkeypatch)


def lexiflux_book(owner, title, author, pages, *, code=None, public=False, archived=False):
    book = Book.objects.create(
        title=title,
        author=Author.objects.get_or_create(name=author)[0],
        language=Language.objects.get(name="English"),
        code=code or title.lower().replace(" ", "-")[:20],
        owner=owner,
        public=public,
        archived=archived,
    )
    for number, content in enumerate(pages, start=1):
        BookPage.objects.create(book=book, number=number, content=content)
    return book


@pytest.fixture
def stranger(db_init):
    return get_user_model().objects.create_user(
        username="stranger", email="stranger@example.com", password="x"
    )


@pytest.fixture
def ocean(user):
    return lexiflux_book(
        user,
        "The Ocean Café",
        "Lena Novak",
        [
            "<p>Ivo opened the café by the ocean.</p>",
            "<p>Years later Ivo found the lost violin under the counter.</p>",
        ],
    )


def ctx_for(scope, user, **changes):
    return ToolContext(text=scope.text, evidence=Evidence(), user=user, **changes)


def found(ctx, title, author=None):
    result = tools.find_book(ctx, title, author)
    ctx.commit(result)
    return result


def run_job(calibre_id, user, add=False):
    job = look_inside.JOBS.start(calibre.book(calibre_id), user, add)
    look_inside.JOBS.run(job, calibre.book(calibre_id), user)
    return job


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


@pytest.mark.django_db
class TestFindingABook:
    def test_matches_come_lexiflux_archived_included_then_calibre_with_where_found(
        self, single_user, user, arthur_book, ocean, library
    ):
        archived = lexiflux_book(user, "Ocean Tales", "Mira Sol", ["<p>x</p>"], archived=True)
        library.add(5, "Ocean Stories", ("Pavel Kern",), files={"TXT": b"x"})

        matches = other_books.find_books(user, arthur_book, "ocean")

        assert [(m.source, m.title) for m in matches] == [
            (other_books.LEXIFLUX, ocean.title),
            (other_books.LEXIFLUX, archived.title),
            (other_books.CALIBRE, "Ocean Stories"),
        ]
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        text = found(ctx, "ocean").text
        assert "B1: “The Ocean Café” by Lena Novak, in the reader's lexiflux library" in text
        assert "B2: “Ocean Tales” by Mira Sol, in the reader's lexiflux library" in text
        assert "“Ocean Stories” by Pavel Kern is in the reader's Calibre library" in text

    def test_the_open_book_and_books_the_reader_cannot_open_are_not_listed(
        self, single_user, user, stranger, arthur_book
    ):
        lexiflux_book(stranger, "Porter Secrets", "Someone", ["<p>x</p>"])
        public = lexiflux_book(stranger, "Porter Public", "Someone", ["<p>x</p>"], public=True)

        matches = other_books.find_books(user, arthur_book, "porter")

        assert [m.book for m in matches] == [public]

    def test_matching_ignores_case_accents_and_punctuation_and_needs_every_word(
        self, single_user, user, arthur_book, ocean
    ):
        assert other_books.find_books(user, arthur_book, "ocean cafe")[0].book == ocean
        assert other_books.find_books(user, arthur_book, "THE OCEAN, CAFÉ!")[0].book == ocean
        assert other_books.find_books(user, arthur_book, "ocean bar") == []
        assert other_books.find_books(user, arthur_book, "ocean", "novak")[0].book == ocean
        assert other_books.find_books(user, arthur_book, "ocean", "lena nováková") == []
        assert other_books.find_books(user, arthur_book, "ocean", "LENA, novak")[0].book == ocean

    @pytest.mark.parametrize(
        "title, query",
        [
            ("Élise et la mer", "elise"),
            ("E\u0301lise et la mer", "ÉLISE"),
            ("Mon amie Élise", "amie elise"),
            ("Đurđevdan", "durdevdan"),
            ("Søren", "soren"),
            ("Łódź", "lodz"),
            ("Die Straße", "strasse"),
        ],
    )
    def test_accents_anywhere_and_letters_without_accent_marks_fold(
        self, single_user, user, arthur_book, title, query
    ):
        book = lexiflux_book(user, title, "Ana Ivić", ["<p>x</p>"], code="t")

        assert [m.book for m in other_books.find_books(user, arthur_book, query)] == [book]
        assert [m.book for m in other_books.find_books(user, arthur_book, title, "ivic")] == [book]

    def test_an_author_matches_any_one_of_the_books_authors(
        self, single_user, user, arthur_book, library
    ):
        library.add(3, "Good Omens", ("Terry Pratchett", "Neil Gaiman"))

        assert other_books.find_books(user, arthur_book, "omens", "gaiman")
        assert not other_books.find_books(user, arthur_book, "omens", "terry gaiman")

    def test_at_most_5_matches(self, single_user, user, arthur_book, library):
        for number in range(1, 8):
            library.add(number, f"Sea Song {number}", (f"Author {number}",))

        assert len(other_books.find_books(user, arthur_book, "sea song")) == 5

    def test_one_book_is_listed_once(self, single_user, user, arthur_book, ocean, library):
        archived = lexiflux_book(user, "Ocean Tales", "Mira Sol", ["<p>x</p>"], archived=True)
        library.add(1, "The Ocean Café", ("Lena Novak",))
        library.add(2, "Ocean tales", ("Mira Sol",))
        library.add(3, "The Porter", ("Unpublished Writer",))
        library.add(7, "Ocean Song", ("Ada Bell",))
        library.add(4, "OCEAN SONG", ("Ada Bell",))

        matches = other_books.find_books(user, arthur_book, "ocean")
        porter = other_books.find_books(user, arthur_book, "porter")

        assert [(m.source, m.book, m.calibre_id) for m in matches] == [
            (other_books.LEXIFLUX, ocean, None),
            (other_books.LEXIFLUX, archived, None),
            (other_books.CALIBRE, None, 4),
        ]
        assert porter == []

    def test_progress_line(self, single_user, client, user, arthur_book, asking):
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_book", "c1", title="Ocean Café")]), reply("Ок.")]
        )

        events = _events(_post(client, _body(arthur_book)))

        assert [e["text"] for e in events if e["event"] == "progress"] == [
            "Looking for “Ocean Café” in your books…"
        ]


@pytest.mark.django_db
class TestCalibreLibrary:
    def test_switch_library_and_restore_detection(
        self, single_user, client, user, library, tmp_path
    ):
        client.force_login(user)
        url = reverse("api_calibre")
        library.add(1, "Old Song", files={"TXT": LIGHTHOUSE})
        other = FakeCalibre(tmp_path / "other")
        other.add(1, "New Song", files={"TXT": LIGHTHOUSE})
        other.add(2, "Other Song")
        first = calibre.book(1)
        job = look_inside.JOBS.start(first, user, add=False)
        assert client.get(url).json()["activity"][0]["state"] == "reading"
        response = client.put(url, {"folder": str(other.library)}, content_type="application/json")
        assert response.json()["index"]["indexed"] == 0
        assert client.get(url, {"brief": "1"}).json()["custom"] == str(other.library)
        assert response.json() == {
            "index": response.json()["index"],
            "custom": str(other.library),
            "detected": str(library.library),
            "count": 2,
            "activity": [],
        }
        assert calibre.book(1).title == "New Song"
        assert calibre.book_file(first, "TXT") == library.file(1, "TXT")
        assert look_inside.JOBS.get(1) is None
        look_inside.JOBS.run(job, first, user)
        assert client.get(url).json()["activity"] == []
        response = client.put(url, {"folder": None}, content_type="application/json")
        assert response.json()["count"] == 1
        assert response.json()["activity"][0]["title"] == "Old Song"
        assert calibre.book(1).title == "Old Song"

    def test_invalid_folder_keeps_current_library(
        self, single_user, user, client, library, tmp_path
    ):
        client.force_login(user)
        url = reverse("api_calibre")
        (tmp_path / "metadata.db").write_bytes(b"invalid database")
        for value in (123, "", "relative", str(tmp_path), str(tmp_path / "missing")):
            response = client.put(url, {"folder": value}, content_type="application/json")
            assert response.status_code == 400
            assert "folder" in response.json()["fields"]
            assert calibre.library_dir() == library.library

    def test_multi_user_cannot_read_or_set_the_folder(self, multi_user, user, client, library):
        client.force_login(user)
        url = reverse("api_calibre")
        assert client.get(url).status_code == 403
        response = client.put(
            url, {"folder": str(library.library)}, content_type="application/json"
        )
        assert response.status_code == 403
        assert calibre.custom_folder() is None

    def test_the_library_is_the_one_calibres_settings_name_as_current(self, library):
        library.add(1, "Ocean Song", ("Ada Bell",), ("eng",), {"EPUB": EPUB, "MOBI": b"m"})

        assert calibre.library_dir() == library.library
        record = calibre.book(1)
        assert (record.title, record.authors, record.languages) == (
            "Ocean Song",
            ("Ada Bell",),
            ("eng",),
        )
        assert set(record.formats) == {"EPUB", "MOBI"}

    @pytest.mark.parametrize(
        "platform, env, expected",
        [
            ("darwin", {}, "~/Library/Preferences/calibre"),
            ("linux", {}, "~/.config/calibre"),
            ("linux", {"XDG_CONFIG_HOME": "/xdg"}, "/xdg/calibre"),
            ("win32", {"APPDATA": "/appdata"}, "/appdata/calibre"),
        ],
    )
    def test_calibres_own_settings_folder_per_platform(self, monkeypatch, platform, env, expected):
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(calibre.sys, "platform", platform)

        assert calibre.config_dir() == Path(expected).expanduser()

    def test_the_calibre_connection_cannot_write(self, library):
        import sqlite3  # noqa: PLC0415

        with (
            pytest.raises(sqlite3.OperationalError),
            calibre.connect_library(library.library) as db,
        ):
            db.execute("CREATE TABLE written (a)")

    def test_the_library_is_never_written(self, single_user, user, arthur_book, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        metadata = library.library / "metadata.db"
        before = {path: digest(path) for path in library.library.rglob("*") if path.is_file()}

        other_books.find_books(user, arthur_book, "ocean")
        run_job(1, user)

        after = {path: digest(path) for path in library.library.rglob("*") if path.is_file()}
        assert after == before
        assert metadata in after

    @pytest.mark.parametrize("broken", ["no settings", "no library", "bad database"])
    def test_without_a_readable_library_only_lexiflux_is_searched_silently(
        self, single_user, user, arthur_book, ocean, library, broken
    ):
        library.add(1, "Ocean Song", ("Ada Bell",))
        if broken == "no settings":
            (library.config / "global.py.json").unlink()
        elif broken == "no library":
            (library.library / "metadata.db").unlink()
        else:
            (library.library / "metadata.db").write_bytes(b"not a database")
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)

        result = found(ctx, "ocean")

        assert [m.book for m in other_books.find_books(user, arthur_book, "ocean")] == [ocean]
        assert "Calibre" not in result.text
        assert result.offers == ()


@pytest.mark.django_db
class TestMultiUser:
    def test_no_calibre_lookups_and_no_offers(self, multi_user, user, arthur_book, ocean, library):
        library.add(1, "Ocean Song", ("Ada Bell",))
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)

        result = found(ctx, "ocean")

        assert [m.book for m in other_books.find_books(user, arthur_book, "ocean")] == [ocean]
        assert result.offers == ()
        assert "Calibre" not in result.text

    def test_look_inside_is_refused(self, multi_user, client, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        client.force_login(user)

        response = client.post(reverse("book_chat_look_inside"), {"calibre-id": "1"})

        assert response.status_code == 404
        assert look_inside.JOBS.get(1) is None


@pytest.mark.django_db
class TestSearchingAnotherBook:
    def test_word_search_reads_the_other_book_whole_and_names_it_in_every_hit(
        self, single_user, user, arthur_book, ocean
    ):
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        found(ctx, "ocean")

        result = tools.find_text(ctx, "Ivo", book="B1")
        ctx.commit(result)

        assert '2 hit(s) for "Ivo" in “The Ocean Café”' in result.text
        assert "violin" in result.text
        assert result.text.count("(“The Ocean Café”, page") == 2
        assert [entry.to_dict()["book"] for entry in ctx.evidence.read] == [ocean.title] * 2

    def test_the_open_books_limit_still_holds_for_the_open_book(
        self, single_user, user, arthur_book, ocean
    ):
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        found(ctx, "ocean")

        assert "No match" in tools.find_text(ctx, "Quazzlethorpe").text
        assert "1 hit(s)" in tools.find_text(ctx, "violin", book="B1").text

    def test_reading_around_a_hit_names_a_title_with_a_colon_whole(
        self, single_user, user, arthur_book
    ):
        lexiflux_book(user, "Dune: Messiah", "Frank Herbert", ["<p>Paul walked the desert.</p>"])
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        found(ctx, "dune messiah")
        ctx.commit(tools.find_text(ctx, "desert", book="B1"))

        result = tools.read_passage(ctx, "H1")

        assert result.text.startswith(
            "Passage around H1 (“Dune: Messiah”, page 1, word 3):\nPaul walked the desert."
        )

    def test_reading_around_a_hit_reads_its_book(self, single_user, user, arthur_book, ocean):
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        found(ctx, "ocean")
        ctx.commit(tools.find_text(ctx, "violin", book="B1"))

        result = tools.read_passage(ctx, "H1")

        assert "Ivo opened the café" in result.text
        assert result.read[0].to_dict()["book"] == ocean.title

    def test_the_same_words_in_two_books_get_two_labels(
        self, single_user, user, arthur_book, ocean
    ):
        ocean.pages.filter(number=1).delete()
        BookPage.objects.create(
            book=ocean,
            number=1,
            content="<h2>Chapter One</h2><p>Arthur walked into the office.</p>",
        )
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        found(ctx, "ocean")
        ctx.commit(tools.find_text(ctx, "Arthur walked"))
        ctx.commit(tools.find_text(ctx, "Arthur walked", book="B1"))

        assert len(ctx.evidence.hits) == 2

    def test_a_book_not_returned_by_find_book_in_this_question_is_not_run(
        self, single_user, client, user, arthur_book, ocean, asking
    ):
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_text", "c1", text="Ivo", book="B1")]), reply("Ок.")]
        )

        events = _events(_post(client, _body(arthur_book)))

        assert [e for e in events if e["event"] == "progress"] == []
        results = tool_results(asking["llms"].calls[1]["messages"])
        assert results["c1"].startswith("Not run: book B1 was not returned by find_book")

    @pytest.mark.parametrize("spoilers", [False, True])
    def test_progress_lines_name_the_book_whatever_the_spoilers(
        self, single_user, client, user, arthur_book, ocean, asking, spoilers
    ):
        index.BUILDER.request(ocean)
        index.BUILDER.run_next()
        asking["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_book", "c1", title="ocean")]),
                reply(
                    calls=[
                        call("find_text", "c2", text="Ivo", book="B1"),
                        call("search_book", "c3", query="a lost violin", book="B1"),
                        call("read_passage", "c4", hit="H1"),
                    ]
                ),
                reply("Ок."),
            ]
        )

        events = _events(_post(client, _body(arthur_book, spoilers=spoilers)))

        assert [e["text"] for e in events if e["event"] == "progress"] == [
            "Looking for “ocean” in your books…",
            'Searching “The Ocean Café” for "Ivo"…',
            'Searching “The Ocean Café” by meaning for "a lost violin"…',
            "Reading the passage around H1…",
        ]

    def test_meaning_search_is_offered_once_find_book_returns_another_book(
        self, single_user, client, user, arthur_book, ocean, asking
    ):
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_book", "c1", title="ocean")]), reply("Ок.")]
        )

        _events(_post(client, _body(arthur_book)))

        before, after = asking["llms"].calls
        assert "search_book" not in [s["function"]["name"] for s in before["tools"]]
        assert "search_book" in [s["function"]["name"] for s in after["tools"]]

    def test_not_offered_where_meaning_search_does_not_run(
        self, single_user, client, user, arthur_book, ocean, asking, monkeypatch
    ):
        from lexiflux.language.book_chat.meaning import runtime  # noqa: PLC0415

        monkeypatch.setattr(runtime, "supported", lambda: False)
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_book", "c1", title="ocean")]), reply("Ок.")]
        )

        _events(_post(client, _body(arthur_book)))

        assert "search_book" not in [
            s["function"]["name"] for s in asking["llms"].calls[1]["tools"]
        ]

    def test_meaning_search_in_a_book_with_an_index_lists_its_hits(
        self, single_user, user, arthur_book, ocean
    ):
        index.BUILDER.request(ocean)
        index.BUILDER.run_next()
        ctx = ctx_for(scope_at_cutoff(arthur_book), user, meaning_supported=True)
        found(ctx, "ocean")

        result = tools.search_book(ctx, "violin under the counter", book="B1")

        assert "in “The Ocean Café” closest in meaning" in result.text
        assert "“The Ocean Café”, page" in result.text

    def test_meaning_search_in_a_book_without_an_index_queues_its_build(
        self, single_user, user, arthur_book, ocean
    ):
        ctx = ctx_for(scope_at_cutoff(arthur_book), user, meaning_supported=True)
        found(ctx, "ocean")

        result = tools.search_book(ctx, "violin", book="B1")

        assert result.text == (
            "Meaning search for “The Ocean Café” is being prepared: use find_text for it."
        )
        assert index.BUILDER.status(ocean)["state"] == index.WAITING

    def test_meaning_search_in_a_book_whose_build_failed_is_not_available(
        self, single_user, user, arthur_book, ocean
    ):
        index.BUILDER._set(ocean.id, index.FAILED, reason="no model")
        ctx = ctx_for(scope_at_cutoff(arthur_book), user, meaning_supported=True)
        found(ctx, "ocean")

        result = tools.search_book(ctx, "violin", book="B1")

        assert result.text == "Meaning search is not available for “The Ocean Café”."
        assert index.BUILDER.status(ocean)["state"] == index.FAILED

    def test_other_books_count_against_the_same_evidence_limit(
        self, single_user, user, arthur_book
    ):
        long = lexiflux_book(
            user,
            "Long Night",
            "Ada Bell",
            [f"<p>{('f' * 60 + ' ') * 20} lamp {('f' * 60 + ' ') * 20}</p>"] * 12,
        )
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        found(ctx, "long night")

        result = tools.find_text(ctx, "lamp", book="B1")

        assert long.title in result.text
        assert "12 hit(s)" in result.text
        assert len(result.text) <= MAX_TOOL_RESULT_CHARS
        assert 0 < len(result.read) < 8

    def test_with_spoilers_off_the_named_book_is_not_covered_by_the_spoiler_rule(self, arthur_book):
        system = system_prompt(make_request(scope_at_cutoff(arthur_book)))

        assert SPOILERS_OFF in system
        assert "This rule does not cover a book the reader's question names" in SPOILERS_OFF
        assert "later books of a series still covers books the question does not" in SPOILERS_OFF


@pytest.mark.django_db
class TestCalibreOffers:
    def test_browsing_and_author_only_lookup(
        self, single_user, client, arthur_book, library, asking
    ):
        for number in range(1, 27):
            library.add(number, f"Volume {number:02}", ("Ada Bell",))
        asking["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[call("search_calibre", "list"), call("search_calibre", "next", page=2)]
                ),
                reply(calls=[call("find_book", "author", author="Bell")]),
                reply("Done."),
            ]
        )

        events = _events(_post(client, _body(arthur_book)))
        first, _, last = asking["llms"].calls
        assert "connected (26 records)" in first["messages"][0]["content"]
        specs = {s["function"]["name"]: s["function"]["parameters"] for s in first["tools"]}
        assert set(specs["search_calibre"]["properties"]) == {"title", "author", "page"}
        assert {"terms", "source", "edits"} <= specs["find_book"]["properties"].keys()
        assert tools.FIND_BOOK.parse_options({"edits": 1, "source": "calibre"}) == {
            "edits": "1",
            "source": "calibre",
        }
        results = tool_results(last["messages"])
        assert "page 1 of 2" in results["list"]
        assert "Volume 26" not in results["list"]
        assert "C26: “Volume 26”" in results["next"]
        assert "Volume 01" in results["author"]
        assert look_inside.JOBS.get(26) is None
        assert len(next(e for e in events if e["event"] == "answer")["offers"]) == 3

    def test_recommendation_preserves_long_calibre_identity(
        self, single_user, user, arthur_book, library
    ):
        title = "Ocean " * 26 + "Song"
        author = "Ada " * 26 + "Bell"
        library.add(9, title, (author,))
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        result = tools.recommend_books(ctx, "Ocean")
        ctx.commit(result)
        offer = ctx.calibre_books["C9"]
        assert (offer.title, offer.author) == (title, author)
        assert title not in result.text and author not in result.text

    def test_catalog_finds_partial_names_and_reuses_an_archived_copy(
        self, single_user, user, arthur_book, library
    ):
        library.add(9, "Jekylla", ("Robert Stevenson",))
        archived = lexiflux_book(user, "Jekylla", "Robert Stevenson", ["<p>x</p>"], archived=True)
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)
        result = tools.search_calibre(ctx, title="jekyll", author="steven")
        assert result.books == (("B1", archived),)
        assert not result.offers

    def test_multi_user_has_no_catalog_tool(self, multi_user, client, arthur_book, library, asking):
        library.add(9, "Ocean Song")
        asking["llms"] = FakeChatLLMs([reply("Done.")])
        _events(_post(client, _body(arthur_book)))
        first = asking["llms"].calls[0]
        assert "search_calibre" not in [s["function"]["name"] for s in first["tools"]]
        assert "Calibre" not in first["messages"][0]["content"]

    def test_unknown_calibre_id_cannot_start_a_job(
        self, single_user, client, arthur_book, library, asking
    ):
        library.add(9, "Ocean Song")
        asking["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_text", "c1", book="C9", text="Marta")]),
                reply("Done."),
            ]
        )
        _events(_post(client, _body(arthur_book)))
        assert look_inside.JOBS.get(9) is None
        assert "Not run" in tool_results(asking["llms"].calls[1]["messages"])["c1"]

    def test_failed_import_does_not_end_the_chat(
        self, single_user, client, user, arthur_book, library, asking, monkeypatch
    ):
        library.add(9, "Ocean Song")
        job = run_job(9, user)
        assert job.state == look_inside.FAILED
        monkeypatch.setattr(look_inside.JOBS, "start", lambda *args, **kwargs: job)
        asking["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("search_calibre", "c1", author="Unknown")]),
                reply(calls=[call("find_text", "c2", book="C9", text="Marta")]),
                reply("Cannot read this copy."),
            ]
        )
        events = _events(_post(client, _body(arthur_book)))
        assert "could not read" in tool_results(asking["llms"].calls[2]["messages"])["c2"]
        assert next(e for e in events if e["event"] == "answer")["offers"][0]["calibre_id"] == 9

    def test_a_calibre_lookup_offers_both_a_search_id_and_a_button(
        self, single_user, client, user, arthur_book, library, asking
    ):
        library.add(9, "Ocean Song", ("Ada Bell", "Ivo Kern"), files={"MOBI": b"m"})
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("find_book", "c1", title="ocean song")]), reply("Ок.")]
        )

        events = _events(_post(client, _body(arthur_book)))

        result = tool_results(asking["llms"].calls[1]["messages"])["c1"]
        assert 'find_text(book="C9"' in result
        assert "private archived copy" in result
        assert look_inside.JOBS.get(9) is None
        (answer,) = [e for e in events if e["event"] == "answer"]
        assert answer["offers"] == [
            {"calibre_id": 9, "title": "Ocean Song", "author": "Ada Bell & Ivo Kern"}
        ]

    def test_one_offer_per_book_and_at_most_3_per_answer(
        self, single_user, client, user, arthur_book, library, asking
    ):
        for number in range(1, 6):
            library.add(number, f"Sea Song {number}", (f"Author {number}",))
        asking["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("find_book", "c1", title="sea song 1"),
                        call("find_book", "c2", title="sea song 1"),
                        call("find_book", "c3", title="sea song"),
                    ]
                ),
                reply("Ок."),
            ]
        )

        events = _events(_post(client, _body(arthur_book)))

        (answer,) = [e for e in events if e["event"] == "answer"]
        assert [offer["calibre_id"] for offer in answer["offers"]] == [1, 2, 3]


def fake_converter(tmp_path, *, seconds=0, fails=False, makes_file=True):
    source = (
        "import shutil, sys, time\n"
        f"time.sleep({seconds})\n"
        f"sys.exit(1) if {fails} else None\n"
        f"shutil.copy({str(RESOURCES / 'genius.epub')!r}, sys.argv[2]) if {makes_file} else None\n"
        f"open({str(tmp_path / 'converted-from')!r}, 'w').write(sys.argv[1])\n"
    )
    return python_program(tmp_path / "bin" / "ebook-convert", source)


@pytest.mark.django_db
class TestLookInside:
    def test_epub_is_read_first(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE, "EPUB": EPUB})

        job = run_job(1, user)

        book = Book.objects.get(pk=job.book_id)
        assert "Marta" not in " ".join(page.content for page in book.pages.all())

    def test_epub_then_html_then_txt(self, library, tmp_path):
        library.add(1, "A", files={"TXT": b"t", "HTML": b"<p>h</p>", "EPUB": EPUB})
        library.add(2, "B", files={"TXT": b"t", "HTML": b"<p>h</p>"})
        library.add(3, "C", files={"TXT": b"t", "MOBI": b"m"})

        chosen = [calibre.readable_file(calibre.book(n), tmp_path).suffix for n in (1, 2, 3)]

        assert chosen == [".epub", ".html", ".txt"]

    def test_the_imported_title_is_calibres(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"EPUB": EPUB})

        book = Book.objects.get(pk=run_job(1, user).book_id)

        assert book.title == "Ocean Song"

    def test_another_format_lexiflux_imports_comes_next(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"MOBI": b"m", "TXT": LIGHTHOUSE})

        job = run_job(1, user)

        assert job.state == look_inside.READY
        book = Book.objects.get(pk=job.book_id)
        assert "Marta" in " ".join(page.content for page in book.pages.all())

    def test_other_formats_are_converted_to_epub_with_calibres_converter(
        self, single_user, user, library, tmp_path, monkeypatch
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"PDF": b"p", "MOBI": b"m"})
        program = fake_converter(tmp_path)
        monkeypatch.setattr(calibre, "converter", lambda: program)

        job = run_job(1, user)

        assert job.state == look_inside.READY
        assert (tmp_path / "converted-from").read_text() == str(library.file(1, "MOBI"))

    def test_the_converted_file_is_written_outside_the_library(
        self, single_user, user, library, tmp_path, monkeypatch
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"MOBI": b"m"})
        program = fake_converter(tmp_path)
        monkeypatch.setattr(calibre, "converter", lambda: program)
        targets = []
        original = calibre.run_converter
        monkeypatch.setattr(
            calibre,
            "run_converter",
            lambda program, source, target: (
                targets.append(target),
                original(program, source, target),
            ),
        )
        before = sorted(library.library.rglob("*"))

        assert run_job(1, user).state == look_inside.READY

        assert sorted(library.library.rglob("*")) == before
        assert not targets[0].resolve().is_relative_to(library.library.resolve())

    def test_a_conversion_is_stopped_after_5_minutes(
        self, single_user, user, library, tmp_path, monkeypatch
    ):
        assert calibre.CONVERT_SECONDS == 300
        library.add(1, "Ocean Song", ("Ada Bell",), files={"MOBI": b"m"})
        monkeypatch.setattr(calibre, "converter", lambda: fake_converter(tmp_path, seconds=5))
        monkeypatch.setattr(calibre, "CONVERT_SECONDS", 0.5)

        job = run_job(1, user)

        assert job.state == look_inside.FAILED
        assert not Book.objects.exists()

    @pytest.mark.parametrize("case", ["no converter", "converter fails", "no file made"])
    def test_a_book_that_cannot_be_read_fails(
        self, single_user, client, user, library, tmp_path, monkeypatch, case
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"MOBI": b"m"})
        if case != "no converter":
            program = fake_converter(
                tmp_path, fails=case == "converter fails", makes_file=case != "no file made"
            )
            monkeypatch.setattr(calibre, "converter", lambda: program)

        run_job(1, user)
        client.force_login(user)

        status = client.get(reverse("book_chat_look_inside_status"), {"calibre-id": "1"})
        assert status.json()["state"] == "failed"
        assert not Book.objects.exists()

    def test_an_import_failure_fails_and_leaves_no_book(
        self, single_user, user, library, monkeypatch
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})

        def broken(*_args, **_kwargs):
            Book.objects.create(
                title="half", author=Author.objects.create(name="x"), code="half-book"
            )
            raise ValueError("broken book")

        monkeypatch.setattr(BookLoaderPlainText, "create", broken)

        assert run_job(1, user).state == look_inside.FAILED
        assert not Book.objects.exists()

    def test_reading_then_preparing_meaning_search_then_ready(
        self, single_user, client, user, library
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        client.force_login(user)

        started = client.post(reverse("book_chat_look_inside"), {"calibre-id": "1", "add": "0"})
        assert started.json() == {"state": "reading", "percent": 0, "title": "Ocean Song"}
        job = look_inside.JOBS.get(1)
        look_inside.JOBS.run(job, calibre.book(1), user)

        status = client.get(reverse("book_chat_look_inside_status"), {"calibre-id": "1"}).json()
        assert status["state"] == "preparing"
        assert index.BUILDER.run_next()
        status = client.get(reverse("book_chat_look_inside_status"), {"calibre-id": "1"}).json()
        assert status["state"] == "ready"

    def test_ready_at_once_where_meaning_search_does_not_run(
        self, single_user, user, library, monkeypatch
    ):
        from lexiflux.language.book_chat.meaning import runtime  # noqa: PLC0415

        monkeypatch.setattr(runtime, "supported", lambda: False)
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})

        assert run_job(1, user).to_dict()["state"] == "ready"

    def test_a_failed_index_build_still_reads_as_ready(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        job = run_job(1, user)
        index.embedder_factory = lambda: (_ for _ in ()).throw(RuntimeError("no model"))
        try:
            index.BUILDER.run_next()
        finally:
            from tests.meaning_fakes import HashingEmbedder  # noqa: PLC0415

            index.embedder_factory = HashingEmbedder
        book = Book.objects.get(pk=job.book_id)

        assert index.BUILDER.status(book)["state"] == index.FAILED
        assert job.to_dict()["state"] == "ready"

    def test_the_index_progress_and_model_download_show(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        job = run_job(1, user)
        book = Book.objects.get(pk=job.book_id)

        index.BUILDER._set(book.id, index.PREPARING, 35)
        assert job.to_dict() == {"state": "preparing", "percent": 35, "title": "Ocean Song"}
        index.BUILDER._set(book.id, index.DOWNLOADING)
        assert job.to_dict()["state"] == "downloading"

    def test_ticked_the_book_becomes_an_ordinary_book_of_the_reader(
        self, single_user, client, user, library
    ):
        library.add(1, "Ocean Song", ("Ada Bell", "Ivo Kern"), ("hrv",), {"TXT": LIGHTHOUSE})

        job = run_job(1, user, add=True)

        book = Book.objects.get(pk=job.book_id)
        assert (book.title, book.author.name, book.language.google_code) == (
            "Ocean Song",
            "Ada Bell & Ivo Kern",
            "hr",
        )
        assert (book.owner, book.public, book.archived) == (user, False, False)
        client.force_login(user)
        assert archived_marks(client)["Ocean Song"] is False

    def test_unticked_the_book_is_imported_archived_and_private(
        self, single_user, client, user, library
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), ("eng",), {"TXT": LIGHTHOUSE})

        job = run_job(1, user)

        book = Book.objects.get(pk=job.book_id)
        assert (book.owner, book.public, book.archived) == (user, False, True)

    def test_a_language_with_no_mapping_is_detected(
        self, single_user, user, library, mock_detect_language
    ):
        mock_detect_language.side_effect = lambda *_args, **_kwargs: "de"
        library.add(1, "Ocean Song", ("Ada Bell",), ("zzz",), {"TXT": LIGHTHOUSE})

        book = Book.objects.get(pk=run_job(1, user).book_id)

        assert book.language.google_code == "de"

    def test_look_inside_again_reads_a_deleted_book_again(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        first = run_job(1, user)
        Book.objects.filter(pk=first.book_id).delete()

        again = look_inside.JOBS.start(calibre.book(1), user, False)
        assert again.state == look_inside.READING
        look_inside.JOBS.run(again, calibre.book(1), user)

        assert again.book_id != first.book_id
        assert Book.objects.filter(pk=again.book_id).exists()

    def test_look_inside_again_with_also_add_unarchives_at_once(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        first = run_job(1, user)

        again = look_inside.JOBS.start(calibre.book(1), user, True)

        assert again is first
        assert again.state == look_inside.READY
        assert Book.objects.get(pk=first.book_id).archived is False
        assert Book.objects.count() == 1

    def test_look_inside_again_unticked_is_ready_at_once(self, single_user, user, library):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        first = run_job(1, user)

        assert look_inside.JOBS.start(calibre.book(1), user, False) is first
        assert Book.objects.get(pk=first.book_id).archived is True

    def test_the_next_question_finds_the_read_book_without_an_offer(
        self, single_user, user, arthur_book, library
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        run_job(1, user)
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)

        result = found(ctx, "ocean song")

        assert result.offers == ()
        assert "B1: “Ocean Song” by Ada Bell, in the reader's lexiflux library" in result.text
        assert "1 hit(s)" in tools.find_text(ctx, "Lisbon", book="B1").text

    def test_a_read_book_is_not_refreshed_when_its_calibre_file_changes(
        self, single_user, user, arthur_book, library
    ):
        library.add(1, "Ocean Song", ("Ada Bell",), files={"TXT": LIGHTHOUSE})
        run_job(1, user)
        library.file(1, "TXT").write_bytes(b"Entirely new text about Porto.")
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)

        result = found(ctx, "ocean song")

        assert result.offers == ()
        assert "1 hit(s)" in tools.find_text(ctx, "Lisbon", book="B1").text
        assert Book.objects.count() == 2


@pytest.mark.django_db
class TestPassagesRead:
    def test_other_book_entries_carry_the_books_title(
        self, single_user, client, user, arthur_book, ocean, asking
    ):
        asking["llms"] = FakeChatLLMs(
            [
                reply(calls=[call("find_book", "c1", title="ocean")]),
                reply(calls=[call("find_text", "c2", text="violin", book="B1")]),
                reply("Ок."),
            ]
        )

        events = _events(_post(client, _body(arthur_book)))

        (answer,) = [e for e in events if e["event"] == "answer"]
        (entry,) = answer["passages_read"]
        assert entry["book"] == "The Ocean Café"
        assert entry["chapter"] is None
        assert "violin" in entry["preview"]


@pytest.mark.real_calibre
@pytest.mark.django_db
@pytest.mark.skipif(
    os.environ.get("LEXIFLUX_REAL_CALIBRE") != "1",
    reason="set LEXIFLUX_REAL_CALIBRE=1 to read the real local Calibre library",
)
class TestRealCalibre:
    def test_one_book_is_found_and_read_without_changing_the_library(
        self, single_user, user, arthur_book, monkeypatch
    ):
        monkeypatch.setattr(look_inside, "JOBS", look_inside.Jobs(autostart=False))
        monkeypatch.setattr(calibre, "converter", lambda: None)
        library = calibre.library_dir()
        assert library is not None, "Calibre's settings name no readable library"
        metadata = library / "metadata.db"
        before = digest(metadata)
        record = next(
            (
                r
                for r in calibre.all_books()
                if "EPUB" in r.formats and calibre.book_file(r, "EPUB")
            ),
            None,
        )
        assert record is not None, "no book with an EPUB file in the Calibre library"

        matches = other_books.find_books(user, arthur_book, record.title)
        job = run_job(record.id, user)

        assert any(m.calibre_id == record.id for m in matches) or any(
            other_books._key(m.title, m.author) == other_books._key(record.title, record.author)
            for m in matches
        )
        assert job.state == look_inside.READY
        assert Book.objects.get(pk=job.book_id).pages.exists()
        assert digest(metadata) == before


def edit_url(book):
    return reverse("api_book", kwargs={"book_id": book.id})


def edit(client, book, **changes):
    fields = {
        "title": book.title,
        "author": book.author.name,
        "language": book.language.google_code,
        **changes,
    }
    response = client.put(edit_url(book), fields, content_type="application/json")
    assert response.status_code == 200
    book.refresh_from_db()


def archived_marks(client):
    books = client.get(reverse("api_library")).json()["books"]
    return {book["title"]: book["archived"] for book in books}


@pytest.mark.django_db
class TestArchivedBooks:
    def test_off_by_default_and_the_owner_switches_it_either_way(self, client, user, arthur_book):
        client.force_login(user)
        assert arthur_book.archived is False
        assert client.get(edit_url(arthur_book)).json()["archived"] is False

        edit(client, arthur_book, archived=True)
        assert arthur_book.archived is True
        assert client.get(edit_url(arthur_book)).json()["archived"] is True

        edit(client, arthur_book, archived=False)
        assert arthur_book.archived is False

    def test_a_reader_who_does_not_own_the_book_cannot_switch_it(
        self, client, stranger, user, db_init
    ):
        shared = lexiflux_book(stranger, "Shared Tale", "Someone", ["<p>x</p>"], public=True)
        client.force_login(user)

        assert client.get(edit_url(shared)).json()["archived"] is None
        edit(client, shared, archived=True)
        assert shared.archived is False

    def test_other_readers_still_see_a_public_archived_book_without_the_mark(
        self, client, user, stranger
    ):
        book = lexiflux_book(stranger, "Ocean Tales", "Mira Sol", ["<p>x</p>"], public=True)
        book.archived = True
        book.save()
        client.force_login(user)

        assert archived_marks(client)["Ocean Tales"] is False

    def test_an_admin_is_another_reader_for_books_they_do_not_own(self, client, user, stranger):
        lexiflux_book(stranger, "Ocean Tales", "Mira Sol", ["<p>x</p>"], archived=True)
        user.is_superuser = True
        user.save()
        client.force_login(user)

        assert archived_marks(client)["Ocean Tales"] is False

    def test_the_library_marks_archived_books(self, client, user, ocean):
        archived = lexiflux_book(user, "Ocean Tales", "Mira Sol", ["<p>x</p>"], archived=True)
        client.force_login(user)

        marks = archived_marks(client)

        assert (marks[ocean.title], marks[archived.title]) == (False, True)

    def test_an_archived_book_opens_and_keeps_its_public_setting(
        self, client, user, stranger, db_init
    ):
        book = lexiflux_book(user, "Ocean Tales", "Mira Sol", ["<p>Hello sea</p>"], public=True)
        client.force_login(user)
        edit(client, book, archived=True)

        assert (book.archived, book.public) == (True, True)
        assert client.get(reverse("book_text", args=[book.code])).status_code == 200
        client.force_login(stranger)
        assert client.get(reverse("book_text", args=[book.code])).status_code == 200

    def test_book_chat_finds_and_searches_archived_books(
        self, single_user, user, arthur_book, ocean
    ):
        ocean.archived = True
        ocean.save()
        ctx = ctx_for(scope_at_cutoff(arthur_book), user)

        assert "B1: “The Ocean Café”" in found(ctx, "ocean").text
        assert "1 hit(s)" in tools.find_text(ctx, "violin", book="B1").text
