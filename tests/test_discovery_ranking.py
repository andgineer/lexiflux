"""Ranking with duplicate editions and independent vector stores."""

# Tests request the imported pytest fixtures by name.
# ruff: noqa: F811

from uuid import uuid4

import pytest

from lexiflux.language.book_chat import catalog_search, catalog_store, discovery, lexicon
from lexiflux.language.book_chat.meaning import index
from lexiflux.models import BookMeaningIndex
from tests.test_book_chat import arthur_book  # noqa: F401
from tests.test_catalog_index import STORY, catalog, model, scan  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("failed", ["Calibre", "Lexiflux"])
def test_vector_failure_keeps_other_source_and_local_word_hits(
    catalog, model, arthur_book, user, failed
):
    catalog.add(1, "The Forest", languages=("eng",), files={"TXT": STORY})
    assert scan(catalog)["indexed"] == 1
    index.BUILDER.request_discovery(arthur_book)
    assert index.BUILDER.run_next()
    # The query has an exact hit only in the damaged source.
    if failed == "Calibre":
        with catalog_store.connect(catalog.library) as db, db:
            db.execute("UPDATE batches SET vectors=? WHERE book=1", (b"bad",))
        word = "archers"
    else:
        assert BookMeaningIndex.objects.filter(book=arthur_book).update(vectors=b"bad") == 1
        word = "Arthur"

    hits, coverage = discovery.discover(user, discovery.Search(query=word))
    by_source = {"Lexiflux" if hit.book else "Calibre": hit for hit in hits}
    assert set(by_source) == {"Lexiflux", "Calibre"}
    assert by_source.pop(failed).counts[word] > 0
    assert next(iter(by_source.values())).evidence == "Full text similarity"
    assert f"{failed}: meaning search unavailable." in coverage


def test_semantic_shortlist_counts_verified_editions(catalog, model, user, monkeypatch):
    monkeypatch.setattr(catalog_search, "SHORTLIST", 2)
    for key in (1, 2):
        catalog.add(key, "The Forest", languages=("eng",), files={"TXT": STORY})
    catalog.add(3, "The Forest", languages=("eng",), files={"TXT": b"An ocean voyage"})
    assert scan(catalog)["indexed"] == 3

    # Both copies outrank the unrelated story. No exact title or word matches.
    hits, _ = discovery.discover(user, discovery.Search(query="archer"))
    assert [hit.record.id for hit in hits] == [1, 3]
    assert len(hits[0].aliases) == 1
    assert all(hit.evidence == "Full text similarity" for hit in hits)


def test_calibre_shortlist_uses_import_for_identity_only(
    catalog, model, user, arthur_book, monkeypatch
):
    monkeypatch.setattr(catalog_search, "SHORTLIST", 2)
    # One catalog record matches the imported text, another has its provenance.
    text = lexicon.imported_text(arthur_book).encode()
    for key, body in enumerate((text, text + b" Extra page.", b"An ocean voyage"), 1):
        catalog.add(key, "A Story", languages=("eng",), files={"TXT": body})
    library_id, book_id = uuid4(), uuid4()
    with catalog.connect() as db:
        db.execute("ALTER TABLE books ADD COLUMN uuid")
        db.execute("UPDATE books SET uuid=? WHERE id=2", (str(book_id),))
        db.execute("CREATE TABLE library_id(uuid)")
        db.execute("INSERT INTO library_id VALUES (?)", (str(library_id),))
    arthur_book.calibre_library_uuid = library_id
    arthur_book.calibre_book_uuid = book_id
    arthur_book.save()
    lexicon.index_import(arthur_book)
    assert scan(catalog)["indexed"] == 3

    request = discovery.Search(query="Quazzlethorp", source="calibre")
    hits, coverage = discovery.discover(user, request)
    assert len(hits) == 2 and hits[0].book == arthur_book and hits[1].record.id == 3
    assert all(hit.evidence == "Full text similarity" for hit in hits)
    assert "Lexiflux" not in str(coverage)
