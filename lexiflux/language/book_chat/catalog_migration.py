"""Explicit, reversible conversion of a single-user catalog. Never invoked by chat."""

import hashlib
import re
import sqlite3
import tempfile
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import numpy as np
from django.core.files import locks

from lexiflux.language.book_chat import calibre, lexicon, vector_codec
from lexiflux.language.book_chat import catalog_store as store


def _verify(db: sqlite3.Connection) -> None:
    bits = store.passage_bits(db)
    if (
        db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("Invalid search database")
    for blob, metadata in db.execute(
        "SELECT vectors,metadata FROM batches JOIN books ON book=id WHERE start=0 LIMIT 5",
    ):
        if not np.isfinite(vector_codec.decode(blob, bits) @ store.vectors(metadata)[0]).all():
            raise ValueError("Invalid passage similarity")
    for frequency, blob in db.execute("SELECT frequency,postings FROM vocabulary LIMIT 5"):
        if len(list(lexicon.unpacked(blob))) != frequency:
            raise ValueError("Invalid document frequency")


def _stamp(source: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for row in source.execute(
        "SELECT id,signature,description,metadata,summary,error FROM books ORDER BY id",
    ):
        digest.update(repr(tuple(row)).encode())
    for row in source.execute("SELECT book,start,vectors FROM batches ORDER BY book,start"):
        digest.update(row[2])
    # A sync can refresh word counts and digests without changing any vectors.
    for row in source.execute("SELECT * FROM documents ORDER BY id"):
        digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def _candidate(base: Path, pending: Path) -> Path:
    # The pointer itself is the resume record. Publishing consumes it atomically,
    # so a previously active (and possibly edited) index can never be resumed.
    if pending.exists():
        name = pending.read_text(encoding="utf8")
        if not re.fullmatch(rf"{base.stem}-[0-9a-f]{{32}}\.sqlite3", name):
            raise ValueError("Invalid pending catalog generation")
    else:
        name = f"{base.stem}-{uuid.uuid4().hex}.sqlite3"
        with tempfile.TemporaryDirectory(dir=base.parent) as directory:
            staged = Path(directory) / "generation"
            staged.write_text(name, encoding="utf8")
            staged.replace(pending)
    return base.with_name(name)


def _seed(source: sqlite3.Connection, db: sqlite3.Connection) -> None:
    # Seed once, in one transaction. Recopying old segments on resume could
    # overwrite newer backfill segments or reintroduce retired postings.
    with db:
        db.execute(
            "UPDATE control SET paused=(?)",
            (source.execute("SELECT paused FROM control").fetchone()[0],),
        )
        if db.execute("SELECT 1 FROM books LIMIT 1").fetchone():
            return
        db.executemany(
            "INSERT INTO books VALUES (?,?,?,?,?,?)",
            source.execute("SELECT * FROM books"),
        )
        db.executemany(
            "INSERT INTO documents VALUES (?,?,?,?,?)",
            source.execute(
                "SELECT d.* FROM documents d JOIN books b ON d.id=b.id "
                "WHERE d.signature=? || b.signature AND d.length>0 AND d.digest!=''",
                (lexicon.VERSION,),
            ),
        )
        if db.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
            # Compaction after backfill filters out obsolete postings by segment.
            db.executemany(
                "INSERT INTO vocabulary VALUES (?,?,?,?,?)",
                source.execute("SELECT * FROM vocabulary"),
            )


def _backfill(
    db: sqlite3.Connection,
    entries: dict[int, store.Entry],
    checkpoint: Callable[[], None],
) -> None:
    batch: dict[int, tuple[str, lexicon.Document]] = {}
    current = dict(db.execute("SELECT id,signature FROM documents"))
    try:
        for key, entry in entries.items():
            signature = lexicon.VERSION + entry.signature
            if current.get(key) == signature:
                continue
            checkpoint()
            batch[key] = (signature, store.lexical_document(entry.record))
            if len(batch) >= lexicon.SEGMENT_SIZE:
                lexicon.append(db, batch)
                batch.clear()
    finally:
        if batch:
            lexicon.append(db, batch)
    lexicon.compact(db)
    if db.execute("SELECT count(*) FROM documents").fetchone()[0] != len(entries):
        raise ValueError("Incomplete vocabulary")


def migrate(
    folder: Path,
    bits: int,
    *,
    rollback: bool = False,
    checkpoint: Callable[[], None] = lambda: None,
) -> Path:
    """A stable baseline plus an atomic pointer. Interrupted staging files are resumable."""
    if not calibre.available() or folder != calibre.library_dir():
        raise ValueError("Select a local library first")
    base = store.cache_path(folder)
    marker = base.with_suffix(".generation")
    if not base.exists():
        raise ValueError("Sync the catalog first")
    with (base.parent / "worker.lock").open("ab") as handle:
        if not locks.lock(handle, locks.LOCK_EX | locks.LOCK_NB):
            raise ValueError("Pause indexing and retry")
        if rollback:
            with closing(sqlite3.connect(base.as_uri() + "?mode=ro", uri=True)) as source:
                if source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Original index failed verification")
            marker.unlink(missing_ok=True)
            return base
        if store.active_path(folder) != base:
            raise ValueError("Rollback to the original index before another migration")
        with store.connect(folder) as source:
            source.execute("BEGIN")
            entries = store.snapshot(folder)
            if {key: e.signature for key, e in entries.items()} != dict(
                source.execute("SELECT id,signature FROM books"),
            ):
                raise ValueError("The catalog changed. Sync before migrating")
            if source.execute(
                "SELECT 1 FROM books WHERE summary IS NULL AND error IS NULL",
            ).fetchone():
                raise ValueError("Finish indexing first")
            token = f"{lexicon.VERSION}-{vector_codec.ENCODING}-{bits}-{_stamp(source)}"
            pending = base.with_name(f"{base.stem}-{token}.pending")
            target = _candidate(base, pending)
            with closing(sqlite3.connect(target)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(store.SCHEMA + lexicon.SCHEMA)
                _seed(source, db)
                vector_codec.convert(source, db, bits, checkpoint)
                _backfill(db, entries, checkpoint)
                _verify(db)
                db.execute("VACUUM")
            if (
                not calibre.available()
                or folder != calibre.library_dir()
                or store.snapshot(folder) != entries
            ):
                raise ValueError("The selected catalog changed during migration")
        pending.replace(marker)
        return target
