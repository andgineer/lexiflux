"""Reading a book from the reader's Calibre library into lexiflux, one background job per book."""

import logging
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.db import close_old_connections, transaction

from lexiflux.ebook.book_loader_base import BookLoaderBase
from lexiflux.ebook.book_loader_epub import BookLoaderEpub
from lexiflux.ebook.book_loader_html import BookLoaderHtml
from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.language.book_chat import calibre, catalog_store
from lexiflux.language.book_chat.meaning import index as meaning_index
from lexiflux.language.book_chat.meaning import runtime as meaning_runtime
from lexiflux.models import Author, Book, Language

logger = logging.getLogger(__name__)

READING = "reading"
PREPARING = "preparing"
DOWNLOADING = "downloading"
READY = "ready"
FAILED = "failed"

LOADERS: dict[str, type[BookLoaderBase]] = {
    ".epub": BookLoaderEpub,
    ".html": BookLoaderHtml,
    ".txt": BookLoaderPlainText,
}


@dataclass
class Job:
    calibre_id: int
    title: str
    add: bool
    state: str = READING
    book_id: int | None = None
    thread: threading.Thread | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        state, percent = self.state, 0
        if state == READY and self.book_id is not None and meaning_runtime.supported():
            book = Book.objects.filter(pk=self.book_id).first()
            build = meaning_index.BUILDER.status(book) if book is not None else {}
            if build.get("state") in (meaning_index.WAITING, meaning_index.PREPARING):
                state, percent = PREPARING, int(build.get("percent") or 0)
            elif build.get("state") == meaning_index.DOWNLOADING:
                state = DOWNLOADING
        return {"state": state, "percent": percent, "title": self.title}


def _import(record: calibre.CalibreBook, path: Path, user: Any, add: bool) -> Book:
    loader_class = LOADERS.get(path.suffix.lower())
    if loader_class is None:
        raise calibre.CalibreReadError(f"lexiflux does not import {path.suffix} files")
    language = None
    if code := record.language_code():
        language = Language.objects.filter(google_code=code).first()
    loader = loader_class(str(path), original_filename=path.name)
    with transaction.atomic():
        book = loader.create(None, forced_language=language.name if language else None)
        book.title = record.title[:200] or book.title
        if record.authors:
            book.author, _ = Author.objects.get_or_create(name=record.author)
        book.calibre_library_uuid = record.library_uuid
        book.calibre_book_uuid = record.book_uuid
        book.owner = user
        book.public = False
        book.archived = not add
        book.save()
    return book


class Jobs:
    """Look inside jobs by Calibre id; `autostart=False` leaves running them to `run` (tests)."""

    def __init__(self, autostart: bool = True) -> None:
        self.autostart = autostart
        self._jobs: dict[tuple[Path, int], Job] = {}
        self._lock = threading.Lock()

    def start(self, record: calibre.CalibreBook, user: Any, add: bool) -> Job:
        with self._lock:
            key = (record.library, record.id)
            job = self._jobs.get(key)
            if job is not None and job.state == READING:
                return job
            if job is not None and job.state == READY:
                book = Book.objects.filter(pk=job.book_id).first()
                if book is not None:
                    if add and book.archived:
                        book.archived = False
                        book.save(update_fields=["archived"])
                    return job
            job = Job(record.id, record.title, add)
            self._jobs[key] = job
        if self.autostart:
            job.thread = threading.Thread(
                target=self.run,
                args=(job, record, user),
                name="lexiflux-look-inside",
                daemon=True,
            )
            job.thread.start()
        return job

    def get(self, calibre_id: int) -> Job | None:
        folder = calibre.library_dir()
        with self._lock:
            return self._jobs.get((folder, calibre_id)) if folder else None

    def activity(self, folder: Path) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [job for (path, _), job in self._jobs.items() if path == folder]
        return [job.to_dict() for job in reversed(jobs)]

    def run(self, job: Job, record: calibre.CalibreBook, user: Any) -> None:
        try:
            close_old_connections()
            with tempfile.TemporaryDirectory(prefix="lexiflux-calibre-") as workdir:
                path = catalog_store.for_import(record, Path(workdir))
                book = _import(record, path, user, job.add)
            job.book_id = book.id
            meaning_index.BUILDER.request(book)
            job.state = READY
        except Exception as error:  # noqa: BLE001
            logger.warning("could not read Calibre book %s: %s", record.id, error)
            job.state = FAILED
        finally:
            close_old_connections()


JOBS = Jobs()
