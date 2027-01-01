"""Exercise conversion, activation and lexical refresh against disposable catalogs."""

import sqlite3

import numpy as np
import pytest
from django.core.management import call_command

from lexiflux.language.book_chat import (
    catalog_index,
    catalog_migration,
    catalog_store,
    discovery,
    vector_codec,
)
from tests.test_catalog_index import catalog, model, scan  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def reads(catalog, model, monkeypatch):
    for key in range(1, 6):
        catalog.add(key, f"Book {key}", files={"TXT": b"archers " * key})
    assert scan(catalog)["lexical"] == 5
    model.calls.clear()
    extracted = []
    read_text = catalog_store.read_text

    def read(record, work):
        extracted.append(record.id)
        if record.id == 1:
            raise OSError("Temporary failure")
        return read_text(record, work)

    monkeypatch.setattr(catalog_store, "read_text", read)
    return extracted


def matches(user):
    hits, _ = discovery.discover(user, discovery.Search(terms="archers"))
    return {hit.record.id: (hit.counts["archers"], hit.digest) for hit in hits}


def legacy(db):
    """Restore the on-disk format used by the original vector-only catalog."""
    with db:
        for book, start, blob in db.execute("SELECT book,start,vectors FROM batches").fetchall():
            matrix = vector_codec.decode(blob, 8)
            db.execute(
                "UPDATE batches SET vectors=? WHERE book=? AND start=?",
                (vector_codec.encode(matrix, 16), book, start),
            )
        db.execute("PRAGMA user_version=1")


def snapshot(db):
    return list(map(tuple, db.execute("SELECT id,metadata,summary FROM books ORDER BY id")))


def test_int8_default_and_worker_upgrade(catalog, reads, model, user):
    folder = catalog.library
    expected = matches(user)
    with catalog_store.connect(folder) as db, db:
        assert catalog_store.passage_bits(db) == 8
        assert db.execute("PRAGMA page_size").fetchone()[0] == vector_codec.PAGE_SIZE
        headers = snapshot(db)
        assert all(len(row[1]) == 384 * 2 for row in headers)
        legacy(db)
        db.execute("DELETE FROM documents WHERE id=3")
        db.execute("UPDATE documents SET signature='old' WHERE id=4")
        db.execute("UPDATE documents SET length=0,digest='' WHERE id=5")
        db.execute("UPDATE control SET scanned=0")
        db.execute("INSERT INTO lexical_refresh VALUES (1,4)")
    assert catalog_index.status(folder)["lexical"] == 2
    assert scan(catalog, None)["lexical"] == 5
    assert reads == [3, 4, 5] and not model.calls
    assert matches(user) == expected
    with catalog_store.connect(folder) as db:
        assert catalog_store.passage_bits(db) == 8
        assert snapshot(db) == headers
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        for (blob,) in db.execute("SELECT vectors FROM batches"):
            assert np.isfinite(vector_codec.decode(blob, 8)).all()
    assert len(list(catalog_store.cache_path(folder).parent.glob("*.sqlite3"))) == 1


def test_interrupted_conversion_and_repeat_command(catalog, reads, model, user):
    folder = catalog.library
    with catalog_store.connect(folder) as db:
        legacy(db)
        original = list(map(tuple, db.execute("SELECT * FROM batches ORDER BY book,start")))
        headers = snapshot(db)
        steps = []

        def interrupt():
            steps.append(1)
            if len(steps) == 3:
                raise InterruptedError

        with pytest.raises(InterruptedError):
            catalog_migration.convert_passages(db, interrupt)
        assert catalog_store.passage_bits(db) == 16
        assert list(map(tuple, db.execute("SELECT * FROM batches ORDER BY book,start"))) == original
    call_command("migrate_catalog")
    call_command("migrate_catalog")
    assert not model.calls and not reads
    with catalog_store.connect(folder) as db:
        assert snapshot(db) == headers
        assert catalog_store.passage_bits(db) == 8
        for book, start, blob in original:
            current = db.execute(
                "SELECT vectors FROM batches WHERE book=? AND start=?",
                (book, start),
            ).fetchone()[0]
            assert current == vector_codec.encode(vector_codec.decode(blob, 16), 8)
    hits, _ = discovery.discover(user, discovery.Search(terms="archers", query="civil war"))
    assert len(hits) == 5


@pytest.mark.parametrize("timeout", [False, True])
def test_interrupted_manual_refresh_resumes_automatically(
    catalog, reads, model, monkeypatch, timeout
):
    folder = catalog.library
    with catalog_store.connect(folder) as db, db:
        db.execute("DELETE FROM documents WHERE id=5")
        db.execute("UPDATE documents SET signature='old'")
    checkpoint = catalog_index.Build.checkpoint

    def interrupt(build):
        if len(reads) == (2 if timeout else 1):
            if timeout:
                build.until = 0
            else:
                raise InterruptedError
        checkpoint(build)

    with monkeypatch.context() as patch:
        patch.setattr(catalog_index.Build, "checkpoint", interrupt)
        assert scan(catalog)["lexical"] == (1 if timeout else 0)
    assert reads == ([1, 2] if timeout else [1])
    catalog_index.Scheduler(autostart=False).step(folder)
    status = catalog_index.status(folder)
    assert status["state"] == "ready" and status["lexical"] == 4
    assert status["lexical_failed"] == 1 and status["indexed"] == 5
    with catalog_store.connect(folder) as db, db:
        db.execute("UPDATE control SET scanned=0")
    assert scan(catalog, None)["lexical"] == 4
    assert reads == [1, 2, 3, 4, 5] and not model.calls


def test_rebuild_replaces_corrupt_legacy_vectors(catalog, model):
    catalog.add(1, "Book", files={"TXT": b"An archer in the forest."})
    assert scan(catalog)["indexed"] == 1
    with catalog_store.connect(catalog.library) as db, db:
        db.execute("PRAGMA user_version=1")
        db.execute("UPDATE batches SET vectors=x'01'")
    assert scan(catalog, "rebuild")["indexed"] == 1
    with catalog_store.connect(catalog.library) as db:
        assert catalog_store.passage_bits(db) == 8
        blob = db.execute("SELECT vectors FROM batches").fetchone()[0]
        assert vector_codec.decode(blob, 8).shape == (1, 384)


def test_busy_catalog_action_is_retryable(catalog, user, client, monkeypatch):
    client.force_login(user)

    def locked(*args):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    monkeypatch.setattr(catalog_index.WORKER, "request", locked)
    response = client.post("/api/calibre", {"action": "pause"}, content_type="application/json")
    assert response.status_code == 503
    assert "retry" in response.content.decode()
