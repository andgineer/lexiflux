"""Resumable, single-writer background indexing of the active Calibre library."""

import json
import logging
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from django.core.files import locks

from lexiflux.language.book_chat import calibre, catalog_migration, lexicon, vector_codec
from lexiflux.language.book_chat import catalog_store as store
from lexiflux.language.book_chat.meaning import bulk, index, runtime

logger = logging.getLogger(__name__)
SYNC_SECONDS = 900
RETRY_SECONDS = 60
MIN_FREE = 1024**3
SECTIONS = 12
COMPACT_AFTER = 32
WITH_PDF = 4
ACTIONS = ("pause", "resume", "sync", "rebuild", "retry")
# A targeted retry wakes the worker without clearing unrelated errors.
RETRY_ONE = -1
REBUILD = 2


class Interrupted(Exception):  # noqa: N818
    """A pause, rescan or folder change. Committed batches remain usable."""


def status(folder: Path, *, brief: bool = False) -> dict[str, Any]:
    if not runtime.supported():
        return {"state": "unavailable"}
    with store.connect(folder) as db:
        control = dict(db.execute("SELECT * FROM control").fetchone())
        counts = db.execute(
            "SELECT count(*) total, count(metadata) searchable, count(summary) [indexed],"
            " count(error) failed FROM books",
        ).fetchone()
        if control["paused"]:
            control["state"] = "paused"
        elif control["requested"] and control["state"] != "failed":
            control["state"] = "waiting"
        if brief:
            return {**counts, "state": control["state"]}
        lexical, failed = db.execute(
            "SELECT sum(d.length>0),sum(d.length=0) FROM documents d JOIN books b ON b.id=d.id"
            " WHERE d.signature=? || b.signature",
            (lexicon.VERSION,),
        ).fetchone()
        return {
            **control,
            **counts,
            "lexical": lexical or 0,
            "lexical_failed": failed or 0,
            "problems": store.failures(db, folder),
            "generated": store.generated(db, folder),
        }


def _progress(db: sqlite3.Connection, state: str, title: str = "", percent: int = 0) -> None:
    db.execute(
        "UPDATE control SET state=?, title=?, percent=?, message=''",
        (state, title, percent),
    )


def _reconcile(db: sqlite3.Connection, entries: dict[int, store.Entry], retry: bool) -> None:
    previous = {
        row["id"]: row
        for row in db.execute(
            "SELECT id,signature,description,summary IS NOT NULL AS complete FROM books",
        )
    }
    with db:
        db.executemany(
            "DELETE FROM books WHERE id=?",
            ((i,) for i in previous.keys() - entries.keys()),
        )
        for key, entry in entries.items():
            old = previous.get(key)
            if old and old["complete"] and old["signature"] != entry.signature:
                # Older signatures omitted the fallback PDF. Keep successfully indexed EPUBs.
                signature = json.loads(entry.signature)
                if signature[-1] and len(signature[-1]) == WITH_PDF:
                    signature[-1].pop()
                    if json.dumps(signature) == old["signature"]:
                        db.execute(
                            "UPDATE books SET signature=? WHERE id=?",
                            (entry.signature, key),
                        )
                        if old["description"] == entry.description:
                            continue
            if old is None or old["signature"] != entry.signature:
                db.execute(
                    "INSERT OR REPLACE INTO books(id,signature,description) VALUES (?,?,?)",
                    (key, entry.signature, entry.description),
                )
            elif old["description"] != entry.description:
                db.execute(
                    "UPDATE books SET description=?,metadata=NULL WHERE id=?",
                    (entry.description, key),
                )
        db.execute("DELETE FROM documents WHERE id NOT IN (SELECT id FROM books)")
        if retry:
            db.execute("UPDATE books SET error=NULL")
        db.execute("UPDATE control SET scanned=?", (time.time(),))


class Build:
    def __init__(self, folder: Path, db: sqlite3.Connection) -> None:
        self.folder = folder
        self.db = db
        self.batch: dict[int, tuple[str, lexicon.Document]] = {}
        self.summaries: dict[int, bytes] = {}
        self.until = time.monotonic() + SYNC_SECONDS

    def checkpoint(self) -> None:
        row = self.db.execute("SELECT paused,requested FROM control").fetchone()
        if (
            any(row)
            or time.monotonic() >= self.until
            or not calibre.available()
            or self.folder != calibre.library_dir()
        ):
            raise Interrupted
        if shutil.disk_usage(calibre.FOLDER_FILE.parent).free < MIN_FREE:
            raise OSError("Less than 1 GB of disk space left. Free space and sync again.")

    def progress(self, state: str) -> None:
        with self.db:
            _progress(self.db, state)

    def run(self) -> None:
        if self.db.execute("SELECT requested FROM control").fetchone()[0] != REBUILD:
            catalog_migration.convert_passages(self.db)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            request = self.db.execute("SELECT requested FROM control").fetchone()[0]
            # Consuming a sync and scheduling its lexical pass must be atomic.
            # A periodic rescan can interrupt that pass even without user input.
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS lexical_refresh "
                "(id INTEGER PRIMARY KEY, last_id INTEGER)",
            )
            if request == REBUILD:
                # Rebuild must also recover from unreadable or corrupt passage batches.
                self.db.execute("DELETE FROM books")
                self.db.execute("DELETE FROM documents")
                self.db.execute("DELETE FROM vocabulary")
                self.db.execute("DELETE FROM lexical_refresh")
                self.db.execute(f"PRAGMA user_version={vector_codec.DEFAULT_VERSION}")
            elif request > 0:
                self.db.execute("INSERT OR REPLACE INTO lexical_refresh VALUES (1,0)")
            self.db.execute("UPDATE control SET requested=0")
            _progress(self.db, "scanning")
        entries = store.snapshot(self.folder)
        _reconcile(self.db, entries, request > 0)
        if refresh := self.db.execute("SELECT last_id FROM lexical_refresh").fetchone():
            self.retry_lexical(entries, refresh[0])
            with self.db:
                self.db.execute("DELETE FROM lexical_refresh")
        pending = self.db.execute(
            "SELECT id,summary IS NULL AND error IS NULL AS needs_text FROM books "
            "WHERE metadata IS NULL OR (summary IS NULL AND error IS NULL) "
            "ORDER BY EXISTS(SELECT 1 FROM batches WHERE book=books.id) DESC,id",
        ).fetchall()
        if pending:
            self.checkpoint()
            with bulk.batches(lambda: self.progress("downloading")) as embed:
                self.metadata(entries, embed)
                try:
                    for row in pending:
                        self.checkpoint()
                        if row["needs_text"]:
                            self.book(entries[row["id"]], embed)
                finally:
                    self.flush()
        latest = self.db.execute("SELECT max(segment) FROM documents").fetchone()[0]
        if latest and latest > COMPACT_AFTER:
            self.checkpoint()
            lexicon.compact(self.db)
        self.progress("ready")

    def retry_lexical(self, entries: dict[int, store.Entry], last_id: int) -> None:
        pending = self.db.execute(
            "SELECT b.id FROM books b LEFT JOIN documents d ON d.id=b.id "
            "WHERE b.id>? AND b.summary IS NOT NULL AND "
            "(d.length=0 OR d.signature!=? || b.signature OR d.id IS NULL) ORDER BY b.id",
            (last_id, lexicon.VERSION),
        ).fetchall()
        try:
            for (key,) in pending:
                self.checkpoint()
                entry = entries[key]
                with self.db:
                    _progress(self.db, "reading", entry.record.title)
                document = store.lexical_document(entry.record)
                if store.fingerprint(entry.record) == entry.signature:
                    self.batch[key] = (lexicon.VERSION + entry.signature, document)
                if len(self.batch) >= lexicon.SEGMENT_SIZE:
                    self.flush_refresh()
        finally:
            if self.batch:
                self.flush_refresh()

    def flush_refresh(self) -> None:
        # Commit the cursor with the segment, including failed extractions, so a
        # slow unreadable file cannot consume every subsequent scan window.
        with self.db:
            self.db.execute("UPDATE lexical_refresh SET last_id=?", (max(self.batch),))
            self.flush()

    def flush(self) -> None:
        if self.batch:
            lexicon.append(self.db, self.batch)
            self.batch.clear()
        # A summary marks the book complete. Publish it only after its postings
        # are durable so a crash resumes from the saved passage batches.
        if self.summaries:
            with self.db:
                self.db.executemany(
                    "UPDATE books SET summary=? WHERE id=?",
                    ((summary, key) for key, summary in self.summaries.items()),
                )
            self.summaries.clear()

    def metadata(self, entries: dict[int, store.Entry], embed: bulk.Batch) -> None:
        ids = [row[0] for row in self.db.execute("SELECT id FROM books WHERE metadata IS NULL")]
        for start in range(0, len(ids), index.BATCH_CHUNKS):
            self.checkpoint()
            keys = ids[start : start + index.BATCH_CHUNKS]
            batch = embed([runtime.PASSAGE_PREFIX + entries[i].metadata() for i in keys])
            with self.db:
                self.db.executemany(
                    "UPDATE books SET metadata=? WHERE id=?",
                    ((v.astype(np.float16).tobytes(), i) for v, i in zip(batch, keys, strict=True)),
                )
                _progress(self.db, "metadata", percent=100 * (start + len(keys)) // len(ids))

    def book(self, entry: store.Entry, embed: bulk.Batch) -> None:
        record = entry.record
        key = record.id
        with self.db:
            _progress(self.db, "reading", record.title)
        try:
            chunks = store.passages(record)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cannot index Calibre record %s: %s", key, exc)
            self.batch[key] = (lexicon.VERSION + entry.signature, lexicon.Document.parse(""))
            with self.db:
                self.db.execute("UPDATE books SET error=? WHERE id=?", (str(exc)[:150], key))
            return
        if isinstance(chunks, store.Passages):
            self.batch[key] = (lexicon.VERSION + entry.signature, chunks.document)
        bits = store.passage_bits(self.db)
        parts = [
            vector_codec.decode(row[0], bits)
            for row in self.db.execute(
                "SELECT vectors FROM batches WHERE book=? ORDER BY start",
                (key,),
            )
        ]
        for start in range(sum(map(len, parts)), len(chunks), index.BATCH_CHUNKS):
            self.checkpoint()
            texts = chunks[start : start + index.BATCH_CHUNKS]
            batch = embed([runtime.PASSAGE_PREFIX + text for text in texts])
            parts.append(batch)
            with self.db:
                self.db.execute(
                    "INSERT INTO batches VALUES (?,?,?)",
                    (key, start, vector_codec.encode(batch, bits)),
                )
                _progress(
                    self.db,
                    "indexing",
                    record.title,
                    (start + len(texts)) * 100 // len(chunks),
                )
        # The whole-book centroid and section centroids support broad themes and local events.
        matrix = np.concatenate(parts)
        sections = np.array_split(matrix, min(len(matrix), SECTIONS))
        summary = np.stack([part.mean(axis=0) for part in [matrix, *sections]])
        summary /= np.maximum(np.linalg.norm(summary, axis=1, keepdims=True), 1e-12)
        if store.fingerprint(record) == entry.signature:
            self.summaries[key] = summary.astype(np.float16).tobytes()
        else:
            self.batch.pop(key, None)
            with self.db:
                self.db.execute("DELETE FROM books WHERE id=?", (key,))
        if len(self.batch) >= lexicon.SEGMENT_SIZE:
            self.flush()


class Scheduler:
    def __init__(self, *, autostart: bool = True) -> None:
        self.autostart = autostart
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.autostart or not calibre.available() or not runtime.supported():
            return
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.loop, name="calibre-index", daemon=True)
                self.thread.start()

    def request(self, folder: Path, action: str, book_id: int | None = None) -> bool:
        with store.connect(folder) as db, db:
            if action in ("retry", "refresh"):
                if action == "retry":
                    changed = db.execute(
                        "UPDATE books SET error=NULL WHERE id=? AND error IS NOT NULL",
                        (book_id,),
                    )
                    if not changed.rowcount:
                        return False
                # Preserve a pending full sync or rebuild, and respect a paused index.
                db.execute("UPDATE control SET requested=? WHERE requested=0", (RETRY_ONE,))
            elif action == "pause":
                db.execute("UPDATE control SET paused=1")
            else:
                db.execute(
                    "UPDATE control SET paused=0, requested=max(requested,?)",
                    (REBUILD if action == "rebuild" else 1,),
                )
        self.start()
        self.wake.set()
        return True

    def loop(self) -> None:
        while calibre.available():
            self.wake.clear()
            delay = RETRY_SECONDS
            try:
                folder = calibre.library_dir()
                if folder:
                    delay = self.step(folder)
            except Exception:  # noqa: BLE001
                logger.exception("Calibre index unavailable")
            self.wake.wait(delay)

    def step(self, folder: Path) -> float:
        with (
            store.connect(folder) as db,
            (calibre.FOLDER_FILE.parent / "worker.lock").open("ab") as handle,
        ):
            if not locks.lock(handle, locks.LOCK_EX | locks.LOCK_NB):
                return RETRY_SECONDS
            control = db.execute("SELECT * FROM control").fetchone()
            if control["paused"]:
                return RETRY_SECONDS
            left = control["scanned"] + SYNC_SECONDS - time.time()
            if not control["requested"] and control["state"] == "ready" and left > 0:
                return min(left, RETRY_SECONDS)
            try:
                Build(folder, db).run()
            except Interrupted:
                return 0
            except Exception as exc:  # noqa: BLE001
                logger.exception("Calibre indexing interrupted")
                with db:
                    db.execute(
                        "UPDATE control SET state='failed', message=?",
                        (str(exc)[:200],),
                    )
            return RETRY_SECONDS


WORKER = Scheduler()
