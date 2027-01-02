"""End-to-end discovery with a disposable Calibre folder and a scripted model."""

# Tests request the imported pytest fixtures by name.
# ruff: noqa: F811

import base64
import io
import json
import sqlite3
from uuid import uuid4

import numpy as np
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from ebooklib import epub

from lexiflux.language.book_chat import (
    calibre,
    catalog_index,
    catalog_store,
    chat,
    discovery,
    lexicon,
    look_inside,
    tools,
    vector_codec,
)
from lexiflux.language.book_chat.book_text import BookText
from lexiflux.language.book_chat.evidence import CalibreOffer, Evidence
from lexiflux.language.book_chat.meaning import index
from lexiflux.models import APIToken, Book, BookDiscovery, BookPage, ReadingLoc
from lexiflux.views.library_chat import Conversation, Verify, _plot_languages
from tests.test_book_chat import (  # noqa: F401
    FakeChatLLMs,
    _events,
    arthur_book,
    call,
    fake,
    reply,
    scope_at_cutoff,
    tool_results,
)
from tests.test_catalog_index import STORY, catalog, model, scan  # noqa: F401

pytestmark = pytest.mark.django_db


def post(client, **body):
    return client.post("/api/library/ask", body, content_type="application/json")


def test_library_stream_mix_and_refresh(catalog, model, client, user, arthur_book, fake):
    client.force_login(user)
    arthur_book.archived = True
    arthur_book.save()
    catalog.add(42, "Forest Archers", languages=("eng",), files={"TXT": STORY})
    library_id, book_id = uuid4(), uuid4()
    with catalog.connect() as db:
        db.execute("ALTER TABLE books ADD COLUMN uuid")
        db.execute("UPDATE books SET uuid=?", (str(book_id),))
        db.execute("CREATE TABLE library_id(uuid)")
        db.execute("INSERT INTO library_id VALUES (?)", (str(library_id),))
    before = (catalog.library / "metadata.db").read_bytes()
    scan(catalog)
    fake["llms"] = FakeChatLLMs(
        [
            reply(calls=[call("discover_books", "both")]),
            reply(calls=[call("verify_passage", "quote", id="L2", text="archers")]),
            reply("Try [L1] or [L2]. Never [L999]."),
            reply("Again [L2]"),
        ]
    )
    events = _events(post(client, question="Which books have a plot like The Black Arrow?"))
    assert [e["event"] for e in events] == ["progress", "progress", "answer", "done"]
    answer = events[-2]
    a, b = answer["cards"]
    assert a["code"] == arthur_book.code and b["code"] is None
    assert b["calibre"]["url"] == "calibre://show-book/Calibre_Library/42"
    assert "Import" in tool_results(fake["llms"].calls[2]["messages"])["quote"]
    assert (catalog.library / "metadata.db").read_bytes() == before
    assert Book.objects.count() == 1
    assert Book.objects.get().archived
    assert str(catalog.library) not in json.dumps(fake["llms"].calls)
    assert {s["function"]["name"] for s in fake["llms"].calls[0]["tools"]} == {
        "discover_books",
        "verify_passage",
    }
    token = answer["conversation"]
    imported = Book.objects.create(
        owner=user,
        title="Forest Archers",
        language=arthur_book.language,
        author=arthur_book.author,
        calibre_library_uuid=library_id,
        calibre_book_uuid=book_id,
    )
    updated = post(client, conversation=token, refresh=True).json()["cards"]
    assert len(updated) == 2 and updated[1]["calibre"] and updated[1]["code"] == imported.code
    followup = _events(
        post(client, conversation=token, question="Which of those do I already have in Russian?")
    )
    assert followup[-2]["cards"] == updated[1:]
    assert followup[-2]["validated"] == updated
    catalog.file(42, "TXT").write_bytes(b"Replaced edition")
    assert len(post(client, conversation=token, refresh=True).json()["cards"]) == 1


def legacy_upload(
    client, user, transport, filename="story.txt", content=STORY.replace(b" ", b"  ")
):
    user.email = "reader@example.invalid"
    user.save()
    token = APIToken.generate_for_user(user)
    headers = {"Authorization": f"Bearer {token.token}"}
    metadata = {"title": "Forest Archers", "language": "eng"}
    url = reverse("calibre_upload_book")
    if transport == "multipart":
        return client.post(
            url,
            {
                "book_file": SimpleUploadedFile(filename, content),
                "metadata": json.dumps(metadata),
            },
            headers=headers,
        )
    return client.post(
        url,
        {
            "opcode": "UPLOAD_BOOK",
            "book_data": {"filename": filename, "content": base64.b64encode(content).decode()},
            "metadata": metadata,
        },
        content_type="application/json",
        headers=headers,
    )


@pytest.mark.parametrize("transport", ["multipart", "json"])
def test_legacy_upload_refresh_matches_only_same_text_and_language(
    catalog, model, client, approved_user, transport
):
    client.force_login(approved_user)
    catalog.add(1, "Forest Archers", languages=("eng",), files={"TXT": STORY})
    catalog.add(2, "Forest Archers", languages=("rus",), files={"TXT": STORY})
    catalog.add(3, "Forest Archers", languages=("eng",), files={"TXT": STORY + b"New ending."})
    scan(catalog)
    conversation = Conversation.load(approved_user, "")
    hits, _ = discovery.discover(approved_user, discovery.Search(source="calibre"))
    original = conversation.response([conversation.remember(hit) for hit in hits])
    assert all(card["code"] is None for card in original["cards"])
    model.calls.clear()

    upload = legacy_upload(client, approved_user, transport)
    assert upload.status_code == 200
    book = Book.objects.get(owner=approved_user)
    assert not book.calibre_library_uuid and not book.calibre_book_uuid
    refreshed = post(client, conversation=original["conversation"], refresh=True).json()["cards"]
    assert {card["calibre"]["id"]: card["code"] for card in refreshed} == {
        "1": book.code,
        "2": None,
        "3": None,
    }
    assert not model.calls


@pytest.mark.parametrize("fmt", ["HTML", "EPUB"])
def test_legacy_upload_refresh_preserves_inline_text(catalog, model, client, approved_user, fmt):
    client.force_login(approved_user)
    markup = b"<p>He saw <em>Arthur</em>.</p><p>An <b>ar</b>cher &amp; rider.</p>"
    content = markup
    if fmt == "EPUB":
        story = epub.EpubBook()
        story.set_title("Forest Archers")
        story.set_language("en")
        chapter = epub.EpubHtml(title="Chapter", file_name="story.xhtml", content=markup)
        story.add_item(chapter)
        story.add_item(epub.EpubNcx())
        story.spine = [chapter]
        output = io.BytesIO()
        epub.write_epub(output, story)
        content = output.getvalue()
    catalog.add(1, "Forest Archers", languages=("eng",), files={fmt: content})
    spaced = markup.replace(b"</em>.", b"</em> .")
    catalog.add(2, "Forest Archers", languages=("eng",), files={"HTML": spaced})
    assert scan(catalog)["lexical"] == 2
    conversation = Conversation.load(approved_user, "")
    hits, _ = discovery.discover(approved_user, discovery.Search(source="calibre"))
    original = conversation.response([conversation.remember(hit) for hit in hits])
    assert len(original["cards"]) == 2

    upload = legacy_upload(client, approved_user, "multipart", f"story.{fmt.lower()}", content)
    assert upload.status_code == 200
    book = Book.objects.get(owner=approved_user)
    assert " ".join(lexicon.imported_text(book).split()) == "He saw Arthur. An archer & rider."
    refreshed = post(client, conversation=original["conversation"], refresh=True).json()["cards"]
    assert {card["calibre"]["id"]: card["code"] for card in refreshed} == {
        "1": book.code,
        "2": None,
    }


def test_legacy_upload_survives_discovery_cache_failure(client, approved_user, monkeypatch):
    def unavailable(book):
        raise RuntimeError("Cache unavailable")

    monkeypatch.setattr(lexicon, "index_import", unavailable)
    upload = legacy_upload(client, approved_user, "multipart")
    assert upload.status_code == 200
    assert Book.objects.get(owner=approved_user, code=upload.json()["book_code"]).pages.exists()


def test_library_chat_without_catalog_or_word_counts(
    single_user, monkeypatch, client, user, arthur_book, fake
):
    monkeypatch.setattr(calibre, "library_dir", lambda: None)
    monkeypatch.setattr(index.BUILDER, "request_discovery", lambda book: None)
    client.force_login(user)
    fake["llms"] = FakeChatLLMs(
        [
            reply(calls=[call("discover_books", "local", query=arthur_book.title)]),
            reply("Try [L1]"),
        ]
    )
    answer = _events(post(client, question="Which books have a plot like The Black Arrow?"))[-2]
    assert any("disconnected" in line for line in answer["coverage"])
    (card,) = answer["cards"]
    assert card["code"] == arthur_book.code
    assert card["calibre"] is None
    assert not BookDiscovery.objects.exists()


def test_library_final_round_distinguishes_missing_name_from_similarity(
    catalog, model, client, user, fake
):
    catalog.add(1, "The Outlaw Archers", files={"TXT": STORY})
    catalog.add(2, "Missing File")
    scan(catalog)
    client.force_login(user)
    fake["llms"] = FakeChatLLMs(
        [
            reply(calls=[call("discover_books", terms="Zelmorwyn")]),
            reply(calls=[call("discover_books", query="Zelmorwyn")]),
            reply(calls=[call("discover_books", vocabulary="Zelmorwyn*")]),
            reply("I found no mention in the indexed text."),
        ]
    )
    answer = _events(post(client, question="Which books mention Zelmorwyn?"))[-2]
    assert not answer["cards"]
    final = fake["llms"].calls[-1]["messages"][-1]["content"]
    assert 'Search {"terms":"Zelmorwyn"}' in final
    assert (
        "Search returned no required term matches. Check coverage before drawing conclusions."
        in final
    )
    assert "No word counts returned. Similarity alone cannot establish a mention." in final
    assert "[L1] · The Outlaw Archers" in final
    assert "Full text similarity" in final
    assert "Incomplete word search: 1 without indexed text." in final
    assert "Attested forms (documents): none found" in final


def test_exact_title_survives_hybrid_ranking(catalog, model, user):
    for key in range(1, discovery.TOP + 1):
        text = f"The black arrow flew overhead. Chapter {key}."
        catalog.add(key, f"Story {key}", files={"TXT": text.encode()})
    scan(catalog)
    catalog.add(99, "The Black Arrow")
    items, _ = discovery.discover(user, discovery.Search(query="The Black Arrow"))
    assert items[0].record.id == 99
    assert "Full text similarity" in items[1].evidence
    assert "arrow × 1" in items[1].evidence


@pytest.fixture
def paired_import(catalog, arthur_book):
    catalog.add(42, "The Porter", files={"TXT": b"Arthur Richard"})
    library_id, book_id = uuid4(), uuid4()
    with catalog.connect() as db:
        db.execute("ALTER TABLE books ADD COLUMN uuid")
        db.execute("UPDATE books SET uuid=?", (str(book_id),))
        db.execute("CREATE TABLE library_id(uuid)")
        db.execute("INSERT INTO library_id VALUES (?)", (str(library_id),))
    arthur_book.calibre_library_uuid = library_id
    arthur_book.calibre_book_uuid = book_id
    arthur_book.save()
    return arthur_book


def test_unranked_import_links_title_hits_before_limit_and_on_refresh(
    paired_import, user, monkeypatch, client, fake, catalog
):
    monkeypatch.setattr(discovery, "TOP", 2)
    title = paired_import.title
    paired_import.title = "Renamed"
    paired_import.save()
    paired_import.pages.all().delete()
    fields = dict(owner=user, author=paired_import.author, language=paired_import.language)
    manual = Book.objects.create(title=title, **fields)
    sequel = Book.objects.create(title=f"{title} Returns", **fields)
    for book in (manual, paired_import):
        BookPage.objects.create(book=book, number=1, content="<p>Arthur walked home.</p>")

    # The original answer cited only the second copy, before the index linked them.
    conversation = Conversation.load(user, "")
    imports, _ = discovery.collect(user, discovery.Search(source="lexiflux"), queue=False)
    (record,), _ = discovery.collect(user, discovery.Search(source="calibre"), queue=False)
    hit = next(item for item in imports if item.book == manual)
    hit.evidence = "Matched title or author"
    assert conversation.remember(hit) == "L1"
    assert conversation.remember(record) == "L2"
    original = conversation.response(["L2"])
    assert original["cards"][0]["code"] is None

    for book in (manual, paired_import):
        lexicon.index_import(book)

    hits, _ = discovery.discover(user, discovery.Search(query=title))
    assert [hit.book for hit in hits] == [manual, sequel]
    assert hits[0].record.id == 42
    assert hits[0].evidence == "Matched title or author"
    assert not discovery.discover(user, discovery.Search(source="calibre", terms="Arthur"))[0]

    client.force_login(user)
    refreshed = post(client, conversation=original["conversation"], refresh=True).json()
    assert refreshed["redirects"] == {"L2": "L1"}
    (card,) = refreshed["cards"]
    assert card["code"] == manual.code and card["calibre"]["id"] == "42"
    assert card["evidence"] == "Matched title or author"
    ReadingLoc.objects.create(
        book=manual, user=user, page_number=1, word=3, last_access=timezone.now()
    )
    fake["llms"] = FakeChatLLMs(
        [
            reply(calls=[call("verify_passage", "quote", id="L2", text="Arthur")]),
            reply("Try [L2]"),
        ]
    )
    answer = _events(post(client, conversation=refreshed["conversation"], question="Again"))[-2]
    assert "Arthur walked" in tool_results(fake["llms"].calls[1]["messages"])["quote"]
    assert answer["cards"] == answer["validated"] == [card]
    assert answer["citations"] == ["L2"]
    assert answer["redirects"] == {"L2": "L1"}

    bounded = Conversation.load(user, answer["conversation"])
    assert bounded.remember(record) == "L1"
    assert bounded.state["refs"] == conversation.state["refs"]
    monkeypatch.setattr("lexiflux.views.library_chat.MAX_REFS", 2)
    assert bounded.remember(hits[1]) == "L3"
    assert set(bounded.state["refs"]) == {"L1", "L3"}
    assert not bounded.redirects and not bounded.response(["L2"])["cards"]

    catalog.file(42, "TXT").write_bytes(b"Replaced edition")
    stale = Conversation.load(user, answer["conversation"])
    assert not stale.redirects and not stale.response(["L2"])["cards"]
    assert "stale" in stale.verify(Verify(id="L2", text="Arthur"))


@pytest.mark.parametrize("language", ["", "und", "zxx", "mul", "unknown"])
def test_unknown_language_cannot_prove_same_edition(language, paired_import):
    first = discovery.Item("a", "One", "Ada", language, digest="same")
    second = discovery.Item("b", "Two", "Ada", language, digest="same")
    assert discovery.merge([first, second]) == [first, second]
    first.book = second.book = paired_import
    assert discovery.merge([first, second]) == [first]


@pytest.mark.parametrize("first", ["lexiflux", "calibre"])
def test_single_source_calls_reuse_verified_reference(paired_import, user, first):
    conversation = Conversation.load(user, "")
    second = "calibre" if first == "lexiflux" else "lexiflux"
    for source in (first, second):
        items, _ = discovery.discover(user, discovery.Search(source=source))
        assert conversation.remember(items[0]) == "L1"
    assert conversation.current["L1"].book and conversation.current["L1"].record
    # Older tokens might already have an ID for each source.
    other_key = conversation.current["L1"].aliases[0]
    conversation.state["refs"]["L2"] = [other_key, "Unrelated evidence", ""]
    conversation.revalidate()
    cards = conversation.response(["L1", "L2"])["cards"]
    assert len(cards) == 1 and cards[0]["evidence"] == "Catalog metadata"
    assert cards[0]["code"] == paired_import.code and cards[0]["calibre"]["id"] == "42"


def test_calibre_hit_opens_unindexed_import_without_borrowing_matches(
    catalog, paired_import, user, model
):
    scan(catalog)
    assert not BookDiscovery.objects.filter(book=paired_import).exists()
    ReadingLoc.objects.create(
        book=paired_import, user=user, page_number=1, word=10, last_access=timezone.now()
    )
    for source in ("both", "calibre"):
        hits, coverage = discovery.discover(user, discovery.Search(source=source, terms="Richard"))
        (hit,) = hits
        assert hit.book == paired_import and hit.record.id == 42
        assert hit.counts == {"Richard": 1}
        if source == "calibre":
            assert "Lexiflux" not in str(coverage)
        conversation = Conversation.load(user, "")
        ref = conversation.remember(hit)
        assert "Arthur walked" in conversation.verify(Verify(id=ref, text="Arthur"))
    assert not discovery.discover(user, discovery.Search(source="lexiflux", terms="Richard"))[0]
    open_book = Book.objects.create(
        owner=user,
        title="Another book",
        author=paired_import.author,
        language=paired_import.language,
    )
    ctx = tools.ToolContext(BookText(open_book, None), Evidence(), user=user)
    result = tools.find_book(ctx, "", terms="Richard")
    assert result.books == (("B1", paired_import),) and not result.catalog


@pytest.mark.parametrize("change", ["back", "deleted", "revoked", "edited"])
def test_verified_history_rechecks_import_even_for_calibre_reference(
    catalog, paired_import, user, client, fake, change
):
    client.force_login(user)
    place = ReadingLoc.objects.create(
        book=paired_import, user=user, page_number=3, word=8, last_access=timezone.now()
    )
    fake["llms"] = FakeChatLLMs(
        [
            reply(calls=[call("discover_books", source="calibre")]),
            reply(calls=[call("verify_passage", "quote", id="L1", text="Grimble")]),
            reply("Grimble fired Arthur [L1]"),
            reply("Follow-up"),
        ]
    )
    answer = _events(post(client, question="What happened?"))[-2]
    assert "Grimble fired Arthur" in tool_results(fake["llms"].calls[2]["messages"])["quote"]
    token = answer["conversation"]
    place.word += 1
    place.save()
    assert "Grimble fired Arthur" in str(Conversation.load(user, token).state["history"])
    if change == "back":
        place.word = 0
        place.save()
    elif change == "deleted":
        place.delete()
    elif change == "revoked":
        paired_import.owner = type(user).objects.create_user(
            username="other", email="other@example.invalid"
        )
        paired_import.save()
    else:
        page = paired_import.pages.get(number=3)
        page.content = "<p>Changed ending</p>"
        page.save()
    refreshed = post(client, conversation=token, refresh=True).json()
    assert refreshed["cards"][0]["calibre"]["id"] == "42"
    _events(post(client, question="Repeat that", conversation=refreshed["conversation"]))
    assert "Grimble fired Arthur" not in str(fake["llms"].calls[-1]["messages"])


def test_saved_image_page_allows_verification_of_earlier_pages(multi_user, arthur_book, user):
    page = arthur_book.pages.get(number=2)
    page.content = '<img src="cover.jpg">'
    page.save()
    ReadingLoc.objects.create(
        book=arthur_book, user=user, page_number=2, word=-1, last_access=timezone.now()
    )
    conversation = Conversation.load(user, "")
    ref = conversation.remember(discovery.discover(user, discovery.Search())[0][0])
    assert "Arthur walked" in conversation.verify(Verify(id=ref, text="Arthur"))
    assert "no match" in conversation.verify(Verify(id=ref, text="fired")).lower()


def test_revalidate_keeps_the_referenced_import_when_layout_differs(multi_user, user, arthur_book):
    title = "Different Layout"
    copy = Book.objects.create(
        owner=user,
        title=title,
        author=arthur_book.author,
        language=arthur_book.language,
    )
    BookPage.objects.create(
        book=copy, number=1, content=f"<p>{lexicon.imported_text(arthur_book)}</p>"
    )
    for book in (arthur_book, copy):
        lexicon.index_import(book)
    assert copy.discovery.digest == arthur_book.discovery.digest
    assert copy.current_text_hash() != arthur_book.current_text_hash()
    item = discovery.discover(user, discovery.Search(query=title))[0][0]
    assert item.book == copy
    conversation = Conversation.load(user, "")
    ref = conversation.remember(item)
    conversation.state["history"] = [{"role": "assistant", "content": "Try [L1]"}]
    token = conversation.response([ref])["conversation"]
    refreshed = Conversation.load(user, token)
    assert refreshed.response([ref])["cards"][0]["code"] == copy.code
    assert refreshed.state["history"] == conversation.state["history"]
    page = copy.pages.get()
    page.content = "<p>Changed source</p>"
    page.save()
    stale = Conversation.load(user, token)
    assert not stale.current and not stale.state["history"]


@pytest.mark.parametrize("index_current", [False, True])
def test_reader_excludes_editions_before_counts_and_import(
    catalog, model, user, arthur_book, index_current
):
    original = lexicon.imported_text(arthur_book)
    if index_current:
        lexicon.index_import(arthur_book)
    duplicate = Book.objects.create(
        owner=user,
        title="Another layout",
        author=arthur_book.author,
        language=arthur_book.language,
    )
    BookPage.objects.create(book=duplicate, number=1, content=f"<p>{original}</p>")
    lexicon.index_import(duplicate)
    catalog.add(1, "THE PORTER!", ("Unpublished Writer",), files={"TXT": b"Quazzlethorpe ending"})
    catalog.add(2, "Another name", files={"TXT": original.encode()})
    scan(catalog)
    ctx = tools.ToolContext(scope_at_cutoff(arthur_book).text, Evidence(), user=user)
    for result in (
        tools.find_book(ctx, "", terms="Quazzlethorpe"),
        tools.find_book(ctx, "", vocabulary="Quazz*"),
        tools.recommend_books(ctx, "Quazzlethorpe"),
    ):
        assert "Lexiflux: 0 records" in result.text and "Calibre: 0 records" in result.text
        assert "Quazzlethorpe" not in result.text
        assert not result.catalog and not result.books
    assert not tools.find_book(ctx, "Another").books
    assert not tools.search_calibre(ctx).catalog
    for key in (1, 2):
        record = calibre.book(key)
        with pytest.raises(tools.ToolArgumentError):
            chat._load_calibre(ctx, CalibreOffer(key, record.title, record.author))
        assert look_inside.JOBS.get(key) is None
    # The reader-only fallback must never merge unrelated Library editions.
    assert len(discovery.discover(user, discovery.Search(terms="Quazzlethorpe"))[0]) >= 2


def test_reader_excludes_uuid_even_after_renaming(catalog, model, user, arthur_book):
    catalog.add(1, "Renamed", files={"TXT": b"Quazzlethorpe"})
    catalog.add(2, arthur_book.title, (arthur_book.author.name,), files={"TXT": STORY})
    arthur_book.calibre_library_uuid = uuid4()
    arthur_book.calibre_book_uuid = uuid4()
    arthur_book.save()
    with catalog.connect() as db:
        db.execute("ALTER TABLE books ADD COLUMN uuid")
        db.execute("UPDATE books SET uuid=? WHERE id=1", (str(arthur_book.calibre_book_uuid),))
        db.execute("UPDATE books SET uuid=? WHERE id=2", (str(uuid4()),))
        db.execute("CREATE TABLE library_id(uuid)")
        db.execute("INSERT INTO library_id VALUES (?)", (str(arthur_book.calibre_library_uuid),))
    scan(catalog)
    items, coverage = discovery.discover(user, discovery.Search(), exclude=arthur_book.pk)
    assert [i.record.id for i in items] == [2]
    assert "Calibre: 1 records" in str(coverage)


def test_benchmark_replaces_only_the_last_readable_book(tmp_path):
    from scripts.benchmark_library import benchmark_text

    benchmark_text([(42, "Forest", 1), (43, "", 1)], tmp_path, "test")
    for name, sql in [
        ("test-postings", "SELECT id FROM documents"),
        ("test-fts", "SELECT rowid FROM idx"),
    ]:
        with sqlite3.connect(tmp_path / name) as db:
            assert db.execute(sql).fetchall() == [(42,)]


def test_private_books_are_never_ranked_or_suggested(
    multi_user, arthur_book, user, client, monkeypatch
):
    user_preferences = type(user).objects.create_user(
        username="another", email="another@example.invalid"
    )
    monkeypatch.setattr(calibre, "library_dir", lambda: pytest.fail("Touched the local library"))
    assert not _plot_languages(user_preferences)
    lexicon.index_import(arthur_book)
    query = discovery.Search(vocabulary="Quazz*")
    items, coverage = discovery.discover(user_preferences, query)
    assert not items and "Quazzlethorpe" not in str(coverage)
    arthur_book.shared_with.add(user_preferences)
    _, coverage = discovery.discover(user_preferences, query)
    assert "Quazzlethorpe (1)" in str(coverage)
    items, _ = discovery.discover(user_preferences, discovery.Search(terms="arthur Grimble"))
    assert items[0].counts["Grimble"] == 4
    conv = Conversation.load(user_preferences, "")
    conv.remember(items[0])
    token = conv.response(["L1"])["conversation"]
    client.force_login(user)
    assert post(client, conversation=token, refresh=True).status_code == 400
    assert client.get("/api/calibre").status_code == 403
    arthur_book.shared_with.clear()
    client.force_login(user_preferences)
    assert post(client, conversation=token, refresh=True).json()["cards"] == []


def test_passage_limit_and_content_invalidation(multi_user, arthur_book, user, model):
    index.BUILDER.request_discovery(arthur_book)
    index.BUILDER.run_next()
    assert BookDiscovery.objects.filter(book=arthur_book).exists()
    assert index.has_current_index(arthur_book)
    conversation = Conversation.load(user, "")
    item = discovery.discover(user, discovery.Search(query="harbour"))[0][0]
    conversation.remember(item)
    ReadingLoc.objects.create(
        book=arthur_book, user=user, page_number=1, word=10, last_access=timezone.now()
    )
    assert "Arthur" in conversation.verify(Verify(id="L1", text="Arthur"))
    assert "Quazzlethorpe" not in conversation.verify(Verify(id="L1", text="Arthur"))
    assert "no match" in conversation.verify(Verify(id="L1", text="Quazzlethorpe")).lower()
    page = arthur_book.pages.get(number=1)
    page.content = "<p>Another edition.</p>"
    page.save()
    assert not BookDiscovery.objects.filter(book=arthur_book).exists()
    assert not index.has_current_index(arthur_book)


def test_multilingual_required_terms_and_counts(catalog, model, user):
    story = "Medieval archers fight in a civil war. "
    catalog.add(1, "Control", languages=("eng",), files={"TXT": (story * 90).encode()})
    catalog.add(
        2,
        "Original",
        languages=("eng",),
        files={"TXT": ((story + "Richard forest ") * 90).encode()},
    )
    catalog.add(3, "Translation", languages=("rus",), files={"TXT": "Дик Дика Дика лес".encode()})
    catalog.add(4, "False friend", languages=("rus",), files={"TXT": "Дика рыба".encode()})
    catalog.add(5, "Metadata only")
    assert scan(catalog)["lexical"] == 4
    request = discovery.Search(query=story, terms="Richard|Дик|Дика forest|лес")
    items, coverage = discovery.discover(user, request)
    assert {i.title for i in items} == {"Original", "Translation"}
    assert items[0].counts["Richard"] == 90
    assert "4 lexical" in str(coverage)
    request.language = "ru"
    request.terms = "Дик лес"
    assert discovery.discover(user, request)[0][0].counts["Дика"] == 2
    assert not discovery.discover(user, discovery.Search(terms="Nonesuch"))[0]
    assert "Richard (1)" in str(
        discovery.discover(user, discovery.Search(vocabulary="Richrd", edits=1))[1]
    )


def test_required_alternatives_match_complete_token_sets(catalog, model, user):
    for key, text in enumerate(
        ["東京太郎 森", "Richard 東京 forest", "東京 太郎 森", "東京太郎", "Richard"], 1
    ):
        catalog.add(key, f"Story {key}", files={"TXT": text.encode()})
    scan(catalog)
    hits, _ = discovery.discover(user, discovery.Search(terms="東京太郎|Richard 森|forest"))
    counts = {item.record.id: item.counts for item in hits}
    assert counts == {
        1: lexicon.Document.parse("東京太郎 森").counts,
        2: {"Richard": 1, "forest": 1},
    }
    assert all("東京太郎 ×" not in item.evidence for item in hits)


def test_fuzzy_exact_import_survives_scan_and_result_limits(
    catalog, model, user, arthur_book, monkeypatch
):
    # The exact spelling comes after many unrelated forms, while each neighbor
    # is attested in more documents.
    BookPage.objects.create(book=arthur_book, number=4, content="<p>Дик Дик</p>")
    lexicon.index_import(arthur_book)
    for key in (1, 2):
        catalog.add(key, str(key), files={"TXT": "Дика Дику".encode()})
    scan(catalog)
    monkeypatch.setattr(discovery, "MAX_INSPECTED", 2)
    monkeypatch.setattr(discovery, "MAX_FORMS", 2)
    request = discovery.Search(vocabulary="ДИК", edits=1)
    _, coverage = discovery.discover(user, request)
    assert "Дик (1), Дика (2)" in str(coverage)
    assert "Дику" not in str(coverage) and "Partial scan" in str(coverage)
    request.source = "lexiflux"
    request.edits = 0
    assert "Дик (1)" in str(discovery.discover(user, request)[1])


def test_fuzzy_exact_calibre_counts_all_segments(catalog, model, user, monkeypatch):
    monkeypatch.setattr(lexicon, "SEGMENT_SIZE", 1)
    for key in (1, 2, 3):
        catalog.add(key, str(key), files={"TXT": "Дик ДИК Дика Дику".encode()})
    scan(catalog)
    monkeypatch.setattr(discovery, "MAX_INSPECTED", 1)
    _, coverage = discovery.discover(user, discovery.Search(vocabulary="дик", edits=1))
    assert "Дик (3)" in str(coverage) and "ДИК (3)" in str(coverage)
    assert "Partial scan" in str(coverage)


def test_image_only_import_has_no_searchable_vectors(multi_user, model, user, arthur_book):
    arthur_book.pages.all().delete()
    BookPage.objects.create(book=arthur_book, number=1, content='<img src="cover.jpg">')
    index.BUILDER.request_discovery(arthur_book)
    assert index.BUILDER.run_next()
    assert not index.load_index(arthur_book).chunks
    assert index.has_current_index(arthur_book)
    hits, coverage = discovery.discover(user, discovery.Search(query=arthur_book.title))
    assert hits[0].book == arthur_book and not hits[0].vector
    assert "0 with full text vectors" in str(coverage)
    assert not index.BUILDER.run_next() and not model.calls


def test_catalog_changes_and_retry_preserve_reader_offsets(
    catalog, model, user, arthur_book, monkeypatch
):
    place = ReadingLoc.objects.create(
        book=arthur_book, user=user, page_number=2, word=7, last_access=timezone.now()
    )
    index.BUILDER.request_discovery(arthur_book)
    assert index.BUILDER.run_next()
    offsets = index.load_index(arthur_book).chunks
    assert offsets
    catalog.add(1, "Changed", files={"TXT": b"Original"})
    catalog.add(2, "Deleted", files={"TXT": b"Original"})
    assert scan(catalog)["lexical"] == 2
    catalog.file(1, "TXT").write_bytes(b"Replacement Replacement")
    with catalog.connect() as db:
        db.execute("DELETE FROM books WHERE id=2")
    assert not discovery.discover(user, discovery.Search(terms="Original"))[0]

    def fail(record):
        raise calibre.CalibreReadError("Temporary failure")

    with monkeypatch.context() as patch:
        patch.setattr(catalog_store, "passages", fail)
        assert scan(catalog)["failed"] == 1
    assert catalog_index.WORKER.request(catalog.library, "retry", 1)
    assert scan(catalog, None)["lexical"] == 1
    assert not discovery.discover(user, discovery.Search(terms="Original"))[0]
    (hit,), _ = discovery.discover(user, discovery.Search(terms="Replacement"))
    assert hit.counts == {"Replacement": 2}
    place.refresh_from_db()
    assert (place.page_number, place.word) == (2, 7)
    assert index.load_index(arthur_book).chunks == offsets


def test_fuzzy_lookup_seeks_spelling_before_unrelated_scripts(catalog, model, user, monkeypatch):
    catalog.add(1, "English", languages=("eng",), files={"TXT": STORY})
    catalog.add(2, "Russian", languages=("rus",), files={"TXT": "Дик Дика".encode()})
    scan(catalog)
    monkeypatch.setattr(discovery, "MAX_INSPECTED", 2)
    request = discovery.Search(vocabulary="Дик", language="ru", edits=1)
    _, coverage = discovery.discover(user, request)
    assert "Дик (1)" in str(coverage) and "Дика (1)" in str(coverage)
    assert "Partial scan" in str(coverage)
    request.vocabulary = "Дикк"
    assert "Дик (1)" in str(discovery.discover(user, request)[1])
    monkeypatch.setattr(discovery, "MAX_INSPECTED", 100)
    _, coverage = discovery.discover(user, request)
    assert "Дик (1)" in str(coverage) and "Дика (1)" in str(coverage)
    assert "Partial scan" not in str(coverage)


def test_same_title_not_identity(catalog, user, arthur_book, model):
    catalog.add(
        1,
        arthur_book.title,
        authors=(arthur_book.author.name,),
        languages=("eng",),
        files={"TXT": STORY},
    )
    scan(catalog)
    assert len(discovery.discover(user, discovery.Search())[0]) == 2
    assert len(discovery.discover(user, discovery.Search(source="lexiflux"))[0]) == 1


def test_unsafe_record_links(tmp_path, monkeypatch):
    monkeypatch.setattr(calibre, "config_dir", lambda: tmp_path)
    (tmp_path / "gui.json").write_text(
        json.dumps({"library_usage_stats": {"/a/My Books": 1, "/b/My_Books": 2}})
    )
    assert not calibre.show_book_url(tmp_path / "My Books", 42)
    assert not calibre.show_book_url(tmp_path / "_", 42)
    for invalid in [0, -1, "42", True, 2**63]:
        assert not calibre.show_book_url(tmp_path / "Valid", invalid)


def test_segment_replacement_compaction_and_original_forms():
    db = sqlite3.connect(":memory:")
    db.executescript(lexicon.SCHEMA)
    lexicon.append(
        db, {1: ("a", lexicon.Document.parse("Éva Éva")), 500: ("b", lexicon.Document.parse("Éva"))}
    )
    lexicon.append(db, {1: ("c", lexicon.Document.parse("東京 東京"))})
    lexicon.compact(db)
    rows = {
        word: list(lexicon.unpacked(blob))
        for word, blob in db.execute("SELECT form,postings FROM vocabulary")
    }
    assert rows["Éva"] == [(500, 1)] and rows["東京"] == [(1, 2)]
    assert "Éva" not in rows


@pytest.mark.parametrize("bits", [16, 8, 6, 4])
def test_codec(bits):
    data = np.random.default_rng(42).uniform(-1, 1, (4, 384)).astype(np.float32)
    blob = vector_codec.encode(data, bits)
    assert len(blob) == 4 * (384 * bits // 8 + (2 if bits != 16 else 0))
    assert np.max(np.abs(vector_codec.decode(blob, bits) - data)) < max(0.001, 2 / (2**bits))


def test_sync_refreshes_old_digests_and_vector_only_books(catalog, model):
    markup = b"<p>He saw <em>Arthur</em>.</p>"
    for key in (1, 2):
        catalog.add(key, f"Story {key}", files={"HTML": markup})
    assert scan(catalog)["lexical"] == 2
    model.calls.clear()
    with catalog_store.connect(catalog.library) as db, db:
        db.execute("DELETE FROM documents WHERE id=2")
        db.execute(
            "UPDATE documents SET signature='1.1.1' || (SELECT signature FROM books WHERE id=1),"
            " digest=? WHERE id=1",
            (lexicon.Document.parse("He saw Arthur .").digest,),
        )
    assert catalog_index.status(catalog.library)["lexical"] == 0
    status = scan(catalog)
    assert status["lexical"] == 2 and status["indexed"] == status["searchable"] == 2
    assert not model.calls
    assert catalog_store.active_path(catalog.library) == catalog_store.cache_path(catalog.library)
    with catalog_store.connect(catalog.library) as db:
        assert dict(db.execute("SELECT id,digest FROM documents")) == {
            key: lexicon.Document.parse("He saw Arthur.").digest for key in (1, 2)
        }


def test_sync_repairs_backfill_and_outdated_tokens_without_embedding(
    catalog, model, user, monkeypatch
):
    for key in (1, 2, 3, 4):
        catalog.add(key, f"Story {key}", files={"TXT": STORY + str(key).encode()})
    scan(catalog)
    model.calls.clear()
    extracted = []
    read_text = catalog_store.read_text

    def read(record, work):
        extracted.append(record.id)
        if record.id == 1 and extracted.count(1) == 1:
            raise OSError("Temporary failure")
        return read_text(record, work)

    monkeypatch.setattr(catalog_store, "read_text", read)
    with catalog_store.connect(catalog.library) as db, db:
        db.execute("DELETE FROM documents")
    result = scan(catalog)
    assert result["indexed"] == 4 and result["lexical_failed"] == 1
    with catalog_store.connect(catalog.library) as db, db:
        db.execute("UPDATE documents SET signature='old' WHERE id=2")
        db.execute("DELETE FROM documents WHERE id=3")
    result = scan(catalog)
    assert result["lexical"] == 4 and result["lexical_failed"] == 0
    assert extracted == [1, 2, 3, 4, 1, 2, 3]
    assert not model.calls
    assert len(discovery.discover(user, discovery.Search(terms="archers"))[0]) == 4


def test_strong_semantic_match_survives_incidental_word_overlap():
    # The first book is in translation. Only the other nine share query words.
    books = [discovery.Item(str(i), "book", "", "") for i in range(10)]
    semantic = {item.key: 10 - i for i, item in enumerate(books)}
    lexical = {item.key: i for i, item in enumerate(books) if i}
    ranked = discovery._fuse(books, set(), lexical, semantic, True)
    assert ranked.index(books[0]) < ranked.index(books[5])


def test_one_plot_request_searches_languages_and_keeps_original_fallback(
    catalog, model, client, user, fake
):
    catalog.add(1, "Sea", languages=("eng",), files={"TXT": b"The whale swims."})
    catalog.add(2, "More", languages=("hrv",), files={"TXT": b"Kapetan lovi kita."})
    catalog.add(3, "Other", files={"TXT": b"A whale and a boat."})
    scan(catalog)
    model.calls.clear()
    client.force_login(user)
    fake["llms"] = FakeChatLLMs(
        [
            reply(
                calls=[
                    call(
                        "discover_books",
                        query="whale",
                        translations=["hr: kita", "ru: кит", "unusable"],
                    )
                ]
            ),
            reply("Read [L1], [L2], [L3]."),
        ]
    )
    answer = _events(post(client, question="A plot about a whale"))[-2]
    description = fake["llms"].calls[0]["tools"][0]["function"]["description"]
    assert "hr" in description and "en" in description
    assert "ru" not in description.split("Plot languages:")[-1]
    assert len(model.calls) == 1
    assert set(model.calls[0][0]) == {"query: whale", "query: kita"}
    cards = {card["title"]: card["evidence"] for card in answer["cards"]}
    assert "kita × 1" in cards["More"]
    assert "whale × 1" in cards["Other"] and "whale × 1" in cards["Sea"]


def test_translations_respect_filters_and_lexical_fallback(catalog, model, user):
    catalog.add(1, "Sea", languages=("eng",), files={"TXT": b"A whale."})
    catalog.add(2, "More", languages=("hrv",), files={"TXT": b"Kapetan lovi kita."})
    scan(catalog)
    model.calls.clear()
    model.failure = TimeoutError()
    query = {"query": "whale", "translations": ["hr: kita"]}
    hits, coverage = discovery.discover(user, discovery.Search(**query, language="hr"))
    assert [i.title for i in hits] == ["More"]
    assert model.calls[0][0] == ["query: kita"]
    assert "Meaning search unavailable" in str(coverage)
    hits, _ = discovery.discover(user, discovery.Search(**query, terms="whale"))
    assert [i.title for i in hits] == ["Sea"]
    assert model.calls[-1][0] == ["query: whale"]


def test_plot_language_hints_use_primary_language_and_survive_offline_catalog(
    catalog, user, arthur_book, monkeypatch
):
    catalog.add(1, "Sea", languages=("HRV", "rus"))
    assert set(_plot_languages(user)) == {"en", "hr"}

    def broken():
        raise OSError("unavailable")

    monkeypatch.setattr(calibre, "library_dir", broken)
    assert _plot_languages(user) == ["en"]


def test_plot_interleaving_ranks_distinct_editions(monkeypatch, user):
    copies = [discovery.Item(f"e{i}", "Copy", "", "en", digest="same") for i in range(12)]
    other = discovery.Item("other", "Other", "", "en")
    russian = [discovery.Item(f"r{i}", "Other language", "", "ru") for i in range(12)]
    items = [*copies, other, *russian]
    monkeypatch.setattr(discovery, "collect", lambda *args: (items, []))
    monkeypatch.setattr(discovery, "_fuse", lambda group, *args: group)
    hits, _ = discovery.discover(user, discovery.Search(query="sea", translations=["ru: море"]))
    assert hits[:4] == [copies[0], russian[0], other, russian[1]]
    assert len(hits[0].aliases) == 11
