"""Exercise conversion, activation and lexical refresh against disposable catalogs."""

from pathlib import Path

import pytest

from lexiflux.language.book_chat import (
    catalog_index,
    catalog_migration,
    catalog_store,
    discovery,
    lexicon,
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


def test_migrate_preserves_current_postings_and_digests(catalog, reads, model, user):
    folder = catalog.library
    expected = matches(user)
    assert expected == {
        key: (key, lexicon.Document.parse("archers " * key).digest) for key in range(1, 6)
    }
    with catalog_store.connect(folder) as db, db:
        db.execute("DELETE FROM documents WHERE id=3")
        db.execute("UPDATE documents SET signature='old' WHERE id=4")
        db.execute("UPDATE documents SET length=0,digest='' WHERE id=5")
    before = matches(user)
    assert before == {1: expected[1], 2: expected[2]}
    assert catalog_index.status(folder)["lexical"] == 2

    def interrupt():
        if reads:
            raise InterruptedError

    with pytest.raises(InterruptedError):
        catalog_migration.migrate(folder, 8, checkpoint=interrupt)
    assert reads == [3] and matches(user) == before
    catalog_migration.migrate(folder, 8)
    assert reads == [3, 4, 5] and not model.calls
    status = catalog_index.status(folder)
    assert status["lexical"] == status["indexed"] == 5 and not status["lexical_failed"]
    assert matches(user) == expected
    with catalog_store.connect(folder) as db:
        frequency, postings = db.execute(
            "SELECT frequency,postings FROM vocabulary WHERE form='archers'"
        ).fetchone()
        assert frequency == 5
        assert list(lexicon.unpacked(postings)) == [(key, key) for key in range(1, 6)]

    catalog_migration.migrate(folder, 8, rollback=True)
    assert catalog_index.status(folder)["lexical"] == 2
    assert matches(user) == before


def test_resume_interrupted_pointer_swap_and_retire_generation(
    catalog, reads, model, monkeypatch, user
):
    folder = catalog.library
    original = catalog_store.cache_path(folder)
    with catalog_store.connect(folder) as db, db:
        db.execute("DELETE FROM documents")
    replace = Path.replace

    def interrupt(path, target):
        if target == original.with_suffix(".generation"):
            raise InterruptedError
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        with pytest.raises(InterruptedError):
            catalog_migration.migrate(folder, 8)
    assert catalog_store.active_path(folder) == original
    assert reads == [1, 2, 3, 4, 5]
    files = set(original.parent.glob("*.sqlite3"))
    assert len(files) == 2
    published = catalog_migration.migrate(folder, 8)
    assert set(original.parent.glob("*.sqlite3")) == files == {original, published}
    assert reads == [1, 2, 3, 4, 5] and not model.calls
    assert set(matches(user)) == {2, 3, 4, 5}

    with catalog_store.connect(folder) as db, db:
        db.execute("UPDATE documents SET digest='mutated' WHERE id=2")
    catalog_migration.migrate(folder, 8, rollback=True)
    assert not matches(user)
    assert catalog_migration.migrate(folder, 8) != published
    assert matches(user)[2] == (2, lexicon.Document.parse("archers archers").digest)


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
    assert status["state"] == "ready" and status["lexical"] == 3
    assert status["lexical_failed"] == 1 and status["indexed"] == 5
    with catalog_store.connect(folder) as db, db:
        db.execute("UPDATE control SET scanned=0")
    assert scan(catalog, None)["lexical"] == 3
    assert reads == [1, 2, 3, 4] and not model.calls
