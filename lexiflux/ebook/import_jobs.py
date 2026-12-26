"""Imports in the background: they finish whatever happens to the page that asked for them."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import close_old_connections

from lexiflux.models import Book

logger = logging.getLogger(__name__)

WORKING = "working"
READY = "ready"
FAILED = "failed"


class BookImportError(Exception):
    """Says to the reader why there is no book; `field` is the one to correct."""

    def __init__(self, message: str, field: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass
class ImportJob:
    id: UUID
    field: str
    state: str = WORKING
    book_id: int | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "state": self.state,
            "book": self.book_id,
            "error": self.error,
            "fields": {self.field: self.error} if self.error else {},
        }


def finished_job(user_id: int, job_id: UUID) -> ImportJob | None:
    """An import whose job is gone with a restart, by the book that it left."""
    book = Book.objects.filter(owner_id=user_id, import_id=job_id).only("pk").first()
    return book and ImportJob(job_id, field="", state=READY, book_id=book.pk)


class ImportJobs:
    """By reader and the id that the reader's device gave: a request sent twice adds one book."""

    def __init__(self, in_background: bool = True) -> None:
        self.in_background = in_background
        self._jobs: dict[tuple[int, UUID], ImportJob] = {}
        self._lock = threading.Lock()

    def get(self, user_id: int, job_id: UUID) -> ImportJob | None:
        with self._lock:
            job = self._jobs.get((user_id, job_id))
        return job or finished_job(user_id, job_id)

    def start(self, user_id: int, job_id: UUID, field: str, work: Callable[[], Book]) -> ImportJob:
        with self._lock:
            if job := self._jobs.get((user_id, job_id)):
                return job
            job = self._jobs[user_id, job_id] = ImportJob(job_id, field)
        if self.in_background:
            threading.Thread(
                target=self._run,
                args=(job, work),
                name="lexiflux-import",
                daemon=True,
            ).start()
        else:
            self._run(job, work)
        return job

    @staticmethod
    def _run(job: ImportJob, work: Callable[[], Book]) -> None:
        try:
            close_old_connections()
            job.book_id = work().pk
            job.state = READY
        except Exception as error:
            logger.exception("Error importing book")
            job.error = str(error) or "The book could not be read"
            if isinstance(error, BookImportError):
                job.field = error.field
            job.state = FAILED
        finally:
            close_old_connections()


JOBS = ImportJobs()
