"""Upgrade the disposable catalog in place, keeping the existing embeddings."""

import sqlite3
from collections.abc import Callable

import numpy as np

from lexiflux.language.book_chat import catalog_search, vector_codec
from lexiflux.language.book_chat import catalog_store as store


def _sample_scores(db: sqlite3.Connection) -> list[float]:
    """Use book metadata as local queries without loading a model."""
    scores = []
    for row in db.execute(
        "SELECT * FROM books WHERE summary IS NOT NULL AND metadata IS NOT NULL "
        "ORDER BY id LIMIT 5",
    ):
        query = store.vectors(row["metadata"])[0]
        match = catalog_search.score(row, query)
        catalog_search.rerank(db, match, query)
        scores.append(match.score)
    return scores


def convert_passages(
    db: sqlite3.Connection,
    checkpoint: Callable[[], None] = lambda: None,
) -> None:
    """Commit passage bytes and their format together. No retained generations."""
    source_bits = store.passage_bits(db)
    if source_bits == vector_codec.DEFAULT_BITS:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS lexical_refresh (id INTEGER PRIMARY KEY, last_id INTEGER)",
        )
        scores = _sample_scores(db)
        books = list(db.execute("SELECT DISTINCT book FROM batches ORDER BY book"))
        before = db.execute("SELECT count(*) FROM batches").fetchone()[0]
        converted = 0
        for (book,) in books:
            checkpoint()
            rows = db.execute(
                "SELECT start,vectors FROM batches WHERE book=? ORDER BY start",
                (book,),
            ).fetchall()
            for start, blob in rows:
                matrix = vector_codec.decode(blob, source_bits)
                if not np.isfinite(matrix).all():
                    raise ValueError("Invalid catalog passage vectors")
                encoded = vector_codec.encode(matrix, vector_codec.DEFAULT_BITS)
                db.execute(
                    "UPDATE batches SET vectors=? WHERE book=? AND start=?",
                    (encoded, book, start),
                )
                converted += 1
        if converted != before:
            raise ValueError("Incomplete passage conversion")
        db.execute(f"PRAGMA user_version={vector_codec.DEFAULT_VERSION}")
        if not np.allclose(scores, _sample_scores(db), atol=0.01):
            raise ValueError("Catalog sample scores changed unexpectedly")
        # A pre-upgrade scan could skip missing rows below its saved cursor.
        db.execute("INSERT OR REPLACE INTO lexical_refresh VALUES (1,0)")
        db.execute("UPDATE control SET state='scanning'")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Invalid search database")
    # SQLite cannot change page size in WAL mode. Active readers can prevent
    # a mode change, in which case reclaim space using the existing page size.
    try:
        db.execute("PRAGMA journal_mode=DELETE")
    except sqlite3.OperationalError:
        db.execute("VACUUM")
    else:
        try:
            db.execute(f"PRAGMA page_size={vector_codec.PAGE_SIZE}")
            db.execute("VACUUM")
        finally:
            db.execute("PRAGMA journal_mode=WAL")
