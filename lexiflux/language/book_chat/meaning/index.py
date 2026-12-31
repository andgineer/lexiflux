"""One meaning index per book, built in the background one book at a time."""

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from django.db import IntegrityError, close_old_connections, transaction

from lexiflux.language.book_chat import lexicon
from lexiflux.language.book_chat.book_text import WordPos
from lexiflux.language.book_chat.meaning import runtime
from lexiflux.language.book_chat.meaning.chunks import CHUNKING_VERSION, book_chunks
from lexiflux.language.book_chat.meaning.runtime import (
    DIMENSIONS,
    PASSAGE_PREFIX,
    REVISION,
    Embedder,
    RuntimeEmbedder,
)
from lexiflux.models import Book, BookMeaningIndex

logger = logging.getLogger(__name__)

BATCH_CHUNKS = 16
BATCH_SECONDS = 300.0
MAX_REASON_CHARS = 150

WAITING = "waiting"
DOWNLOADING = "downloading"
PREPARING = "preparing"
FAILED = "failed"
READY = "ready"
NONE = "none"
UNAVAILABLE = "unavailable"

embedder_factory: Callable[[], Embedder] = RuntimeEmbedder


@dataclass
class BuildState:
    state: str
    percent: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, str | int]:
        return {"state": self.state, "percent": self.percent, "reason": self.reason}


@dataclass(frozen=True)
class MeaningIndex:
    chunks: list[tuple[WordPos, WordPos]]
    vectors: np.ndarray


def _current(book_id: int) -> "BookMeaningIndex | None":
    return BookMeaningIndex.objects.filter(
        book_id=book_id,
        model_revision=REVISION,
        chunking_version=CHUNKING_VERSION,
    ).first()


def has_current_index(book: Book) -> bool:
    return BookMeaningIndex.objects.filter(
        book=book,
        model_revision=REVISION,
        chunking_version=CHUNKING_VERSION,
    ).exists()


def ready(book: Book) -> bool:
    """A current index, and the runtime and model installed to search it."""
    return has_current_index(book) and embedder_factory().installed()


def load_index(book: Book) -> MeaningIndex | None:
    stored = _current(book.id)
    if stored is None:
        return None
    vectors = np.frombuffer(bytes(stored.vectors), dtype=np.float32).reshape(-1, DIMENSIONS)
    chunks = [(WordPos(a, b), WordPos(c, d)) for a, b, c, d in stored.chunks]
    return MeaningIndex(chunks, vectors)


def _reason(error: BaseException) -> str:
    if isinstance(error, TimeoutError):
        return "preparing took too long"
    text = " ".join(str(error).split())
    if len(text) > MAX_REASON_CHARS:
        return text[:MAX_REASON_CHARS] + "…"
    return text or type(error).__name__


class IndexBuilder:
    """Builds one book at a time; `autostart=False` leaves the jobs to `run_next` (tests)."""

    def __init__(self, autostart: bool = True) -> None:
        self.autostart = autostart
        self._queue: deque[int] = deque()
        self._discovery: set[int] = set()
        self._states: dict[int, BuildState] = {}
        self._lock = threading.Condition()
        self._thread: threading.Thread | None = None

    def request_discovery(self, book: Book) -> None:
        with self._lock:
            self._discovery.add(book.pk)
            if book.pk not in self._states or self._states[book.pk].state == FAILED:
                self._states.pop(book.pk, None)
                self._add(book.pk)

    def request(self, book: Book) -> None:
        """Queue the book unless it has a current index, is queued, building or has failed."""
        if not runtime.supported():
            return
        with self._lock:
            if book.id in self._states:
                return
        if ready(book):
            return
        self._add(book.id)

    def retry(self, book: Book) -> None:
        if not runtime.supported():
            return
        with self._lock:
            state = self._states.get(book.id)
            if state is not None and state.state != FAILED:
                return
            self._states.pop(book.id, None)
        if not ready(book):
            self._add(book.id)

    def status(self, book: Book) -> dict[str, str | int]:
        if not runtime.supported():
            return BuildState(UNAVAILABLE).to_dict()
        with self._lock:
            state = self._states.get(book.id)
            if state is not None:
                return state.to_dict()
        return BuildState(READY if ready(book) else NONE).to_dict()

    def _add(self, book_id: int) -> None:
        with self._lock:
            if book_id in self._states:
                return
            self._states[book_id] = BuildState(WAITING)
            self._queue.append(book_id)
            if self.autostart and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(
                    target=self._run,
                    name="lexiflux-meaning-index",
                    daemon=True,
                )
                self._thread.start()
            self._lock.notify_all()

    def _set(self, book_id: int, state: str, percent: int = 0, reason: str = "") -> None:
        with self._lock:
            self._states[book_id] = BuildState(state, percent, reason)
            self._lock.notify_all()

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._queue:
                    self._lock.wait()
            self.run_next()

    def run_next(self) -> bool:
        with self._lock:
            if not self._queue:
                return False
            book_id = self._queue.popleft()
        try:
            close_old_connections()
            self._build(book_id)
        except Exception as error:  # noqa: BLE001
            logger.warning("could not prepare meaning search for book %s: %s", book_id, error)
            self._set(book_id, FAILED, reason=_reason(error))
        finally:
            close_old_connections()
        return True

    def _build(self, book_id: int) -> None:
        with self._lock:
            discovery = book_id in self._discovery
            self._discovery.discard(book_id)
        book = Book.objects.filter(pk=book_id).first()
        if book is None:
            self._forget(book_id)
            return
        if discovery:
            lexicon.index_import(book)
            if not runtime.supported() or has_current_index(book):
                self._forget(book_id)
                return
        embedder = embedder_factory()
        embedder.prepare(lambda: self._set(book_id, DOWNLOADING))
        if has_current_index(book):
            # Only the runtime or model was missing.
            self._forget(book_id)
            return
        self._set(book_id, PREPARING)
        version = book.current_text_hash()
        chunks = book_chunks(book)
        vectors = np.zeros((len(chunks), DIMENSIONS), dtype=np.float32)
        for start in range(0, len(chunks), BATCH_CHUNKS):
            batch = chunks[start : start + BATCH_CHUNKS]
            texts = [PASSAGE_PREFIX + chunk.text for chunk in batch]
            vectors[start : start + len(batch)] = embedder.embed(texts, BATCH_SECONDS)
            self._set(book_id, PREPARING, (start + len(batch)) * 100 // len(chunks))
        self._save(book_id, chunks, vectors, version)
        self._forget(book_id)

    def _save(self, book_id: int, chunks: list, vectors: np.ndarray, version: str) -> None:
        stored = [[c.first.page, c.first.word, c.last.page, c.last.word] for c in chunks]
        try:
            with transaction.atomic():
                if (
                    not Book.objects.select_for_update()
                    .filter(pk=book_id, text_hash=version)
                    .exists()
                ):
                    return
                BookMeaningIndex.objects.update_or_create(
                    book_id=book_id,
                    defaults={
                        "model_revision": REVISION,
                        "chunking_version": CHUNKING_VERSION,
                        "chunks": stored,
                        "vectors": vectors.astype(np.float32).tobytes(),
                    },
                )
        except IntegrityError:
            logger.info("book %s was deleted while its meaning index was built", book_id)

    def _forget(self, book_id: int) -> None:
        with self._lock:
            self._states.pop(book_id, None)
            if book_id in self._discovery:
                self._add(book_id)
            self._lock.notify_all()

    def drain(self, timeout: float) -> bool:
        """Wait until nothing is queued or building; False on timeout."""
        with self._lock:
            return self._lock.wait_for(
                lambda: not self._queue and all(s.state == FAILED for s in self._states.values()),
                timeout,
            )


BUILDER = IndexBuilder()
