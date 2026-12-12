"""Headless Anki collection storage and safe, debounced AnkiWeb synchronization.

Ported from echo-words' `anki.py`; the changes for lexiflux are listed in
`specs/plans/20261209-instant-anki.md`, "What is ported as is, what changes".
"""

import asyncio
import hashlib
import logging
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from anki.collection import Collection
from anki.errors import SyncError, SyncErrorKind
from anki.notes import Note as AnkiNote
from anki.notes import NoteId
from anki.sync import SyncAuth
from anki.sync_pb2 import SyncCollectionResponse, SyncStatusResponse

NOTE_TYPE_NAME = "Lexiflux Translation Model"
FIELD_NAMES = ("Front", "Back")
TEMPLATE_NAMES = ("Card 1",)
_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    ("Card 1", "{{Front}}", "{{FrontSide}}<hr id='answer'>{{Back}}"),
)
_CSS = (
    ".card { font-family: arial; font-size: 20px; "
    "text-align: center; color: black; background-color: white; }"
)
SYNC_INTERVAL_SECONDS = 5 * 60
MEDIA_SYNC_WAIT_SECONDS = 60.0
MEDIA_NAME_LIMIT = 120
STAGING_DIR = "lexiflux-staging"
# The field of each of a word's three notes that shows the word, and so carries its recording.
SOUND_FIELDS = ("Front", "Back", "Back")
_FULL_SYNC = (
    SyncCollectionResponse.FULL_SYNC,
    SyncCollectionResponse.FULL_DOWNLOAD,
    SyncCollectionResponse.FULL_UPLOAD,
)

logger = logging.getLogger(__name__)


class AnkiError(RuntimeError):
    """A card could not be safely stored in the collection."""


class MisconfiguredNoteTypeError(AnkiError):
    """The existing Lexiflux note type is incompatible with this version."""

    def __init__(self) -> None:
        super().__init__(
            f"note type {NOTE_TYPE_NAME} is misconfigured — fix or delete it in Anki",
        )


class FullSyncRequiredError(AnkiError):
    """Anki requires a destructive one-way transfer that must be resolved manually."""

    def __init__(self) -> None:
        super().__init__("Anki requires a one-way full sync — resolve it manually")


class LoginRequiredError(AnkiError):
    """AnkiWeb refused the stored key and there is no password to log in again with."""

    def __init__(self) -> None:
        super().__init__("AnkiWeb needs you to log in again")


class LoginRejectedError(AnkiError):
    """AnkiWeb rejected this username and password; they are not tried again until changed."""

    def __init__(self) -> None:
        super().__init__("AnkiWeb rejected the username or password")


@dataclass(frozen=True)
class Credentials:
    username: str
    # None for a login made in the UI: lexiflux never stores that password.
    password: str | None


@dataclass(frozen=True)
class WordKey:
    language: str
    term: str


@dataclass(frozen=True)
class WordRow:
    """What lexiflux knows about one word's notes: its state row."""

    key: WordKey
    # (Front, Back) of the word-first note, the blank note and the translation-first note.
    fields: tuple[tuple[str, str], ...]
    deck: str
    note_ids: tuple[int, ...] | None = None
    recording: str = ""
    reached_ankiweb: bool = False
    changed_since: bool = False
    notes_behind: bool = False
    notes_written_at: float | None = None


@dataclass(frozen=True)
class Tier:
    """Decks searched for a word's existing notes: these decks, or every deck except these."""

    decks: tuple[str, ...]
    include: bool = True


class Persistence(Protocol):
    """lexiflux state of one AnkiWeb account; synchronous, callable from executor threads."""

    def credentials(self) -> Credentials | None: ...

    def load_auth(self) -> SyncAuth | None: ...

    def save_auth(self, auth: SyncAuth) -> None: ...

    def drop_auth(self) -> None: ...

    def empty_account(self) -> bool: ...

    def set_empty_account(self, value: bool) -> None: ...  # noqa: FBT001

    def rows(self) -> list[WordRow]: ...

    def row(self, key: WordKey) -> WordRow | None: ...

    def save_row(self, row: WordRow) -> None: ...

    def mark_synced(self, started_at: float) -> None: ...

    def takeover_tiers(self, row: WordRow) -> list[Tier]: ...


@dataclass(frozen=True)
class SyncState:
    enabled: bool
    last_result: str | None
    last_sync_at: datetime | None
    unsynced_changes: bool
    full_sync_required: bool
    sync_error: str | None = None
    ankiweb_newer: bool = False


class Recorder(Protocol):
    """Records words' pronunciations off the card path; the store hands it unrecorded words."""

    def wanted(self, language: str) -> bool: ...

    def queue(self, key: WordKey) -> None: ...


class Clock(Protocol):
    def __call__(self) -> float: ...


class Sleeper(Protocol):
    async def __call__(self, delay: float) -> None: ...


class SyncBackend(Protocol):
    """The only network-capable part of the store; tests replace this boundary."""

    def login(
        self,
        collection: Collection,
        username: str,
        password: str,
        endpoint: str | None,
    ) -> SyncAuth: ...

    def sync_collection(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncCollectionResponse: ...

    def sync_status(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncStatusResponse: ...

    def full_download(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None: ...

    def full_upload(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None: ...

    def media_sync_status(self, collection: Collection) -> bool: ...


class PylibSyncBackend:
    """Calls Anki's own synchronization implementation without a GUI."""

    def login(
        self,
        collection: Collection,
        username: str,
        password: str,
        endpoint: str | None,
    ) -> SyncAuth:
        with _logged(collection, "login"):
            return collection.sync_login(username, password, endpoint)

    def sync_collection(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncCollectionResponse:
        with _logged(collection, "sync") as log:
            response = collection.sync_collection(auth, sync_media=True)
            log.result = SyncCollectionResponse.ChangesRequired.Name(response.required)
            return response

    def sync_status(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncStatusResponse:
        with _logged(collection, "sync status") as log:
            response = collection.sync_status(auth)
            log.result = SyncStatusResponse.Required.Name(response.required)
            return response

    def full_download(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None:
        self._full_transfer(collection, auth, server_usn, upload=False)

    def full_upload(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None:
        self._full_transfer(collection, auth, server_usn, upload=True)

    def media_sync_status(self, collection: Collection) -> bool:
        active = bool(collection.media_sync_status().active)
        if not active:
            logger.info("AnkiWeb [%s] media sync: idle", _account_of(collection))
        return active

    def _full_transfer(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
        *,
        upload: bool,
    ) -> None:
        collection.close_for_full_sync()
        try:
            with _logged(collection, "full upload" if upload else "full download"):
                collection.full_upload_or_download(
                    auth=auth,
                    server_usn=server_usn,
                    upload=upload,
                )
        finally:
            collection.reopen(after_full_sync=True)


def _account_of(collection: Collection) -> str:
    return Path(collection.path).parent.name


class _Log:
    result = "ok"


@contextmanager
def _logged(collection: Collection, action: str) -> Iterator[_Log]:
    """One AnkiWeb request in the log, by account folder, never by login or key."""
    account = _account_of(collection)
    log = _Log()
    started = time.monotonic()
    logger.info("AnkiWeb [%s] %s ...", account, action)
    try:
        yield log
    except BaseException as exc:
        logger.warning(
            "AnkiWeb [%s] %s failed after %.1f s: %s",
            account,
            action,
            time.monotonic() - started,
            exc,
        )
        raise
    logger.info(
        "AnkiWeb [%s] %s: %s in %.1f s",
        account,
        action,
        log.result,
        time.monotonic() - started,
    )


def account_id(username: str) -> str:
    return hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()[:16]


class AnkiStore:
    """Own one AnkiWeb account's local collection and serialize every blocking pylib call."""

    def __init__(  # noqa: PLR0913 - echo-words' constructor plus a wall clock for sync marks.
        self,
        folder: Path,
        persistence: Persistence,
        *,
        sync_backend: SyncBackend | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleeper = asyncio.sleep,
        wall: Callable[[], float] = time.time,
        recorder: Recorder | None = None,
    ) -> None:
        self.folder = folder
        self.collection_path = folder / "collection.anki2"
        self.bootstrap_path = folder / "bootstrap.pending"
        self.persistence = persistence
        self.sync_backend = sync_backend or PylibSyncBackend()
        self.clock = clock
        self.sleep = sleep
        self.wall = wall
        self.recorder = recorder
        self.collection: Collection | None = None
        self.sync_error: str | None = None
        self._lock = asyncio.Lock()
        self._sync_task: asyncio.Task[None] | None = None
        self._sync_generation = 0
        self._synced_generation = 0
        self._last_sync_at: float | None = None
        self._last_sync_wall: datetime | None = None
        self._last_sync_result: str | None = None
        self._auth: SyncAuth | None = None
        self._rejected: tuple[str, str] | None = None

    async def open(self) -> None:
        """Open the collection, bootstrap a fresh synced copy by download, write pending words."""
        if self.collection is not None:
            return
        self.collection_path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not self.collection_path.exists()
        if fresh:
            # Collection() creates its database before a bootstrap can run.
            # Persist the intent first so a crash or failed download retries.
            self.bootstrap_path.write_text("pending\n", encoding="utf-8")
        needs_bootstrap = fresh or self.bootstrap_path.exists()
        self.collection = await asyncio.to_thread(Collection, str(self.collection_path))
        logger.info(
            "Anki [%s] opened the collection%s",
            self.folder.name,
            ", downloading it from AnkiWeb" if needs_bootstrap else "",
        )
        try:
            if needs_bootstrap:
                async with self._lock:
                    await self._sync_with_auth_retry(bootstrap=True)
                    await _to_thread_uncancellable(self._rewrite_blocking)
                self._last_sync_at = self.clock()
                self._last_sync_wall = datetime.now(tz=UTC)
                self._last_sync_result = "ok"
                self.bootstrap_path.unlink(missing_ok=True)
        except (Exception, asyncio.CancelledError):
            collection = self._require_collection()
            self.collection = None
            await _to_thread_uncancellable(collection.close)
            raise
        await self.write_pending()
        self.schedule_sync()

    async def close(self) -> None:
        """Stop the debounce task and close the local collection."""
        if self._sync_task is not None:
            self._sync_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._sync_task
            self._sync_task = None
        async with self._lock:
            collection = self.collection
            self.collection = None
            if collection is not None:
                await _to_thread_uncancellable(collection.close)
                logger.info("Anki [%s] closed the collection", self.folder.name)

    def close_now(self) -> None:
        """Close at process exit, on the loop thread: the default executor is already gone."""
        if self._sync_task is not None:
            self._sync_task.cancel()
            self._sync_task = None
        collection = self.collection
        self.collection = None
        if collection is not None:
            collection.close()

    async def write_word(self, key: WordKey, *, due_only: bool = False) -> None:
        """Write one word's notes from its state row: add them, or update them in place."""
        async with self._lock:
            written = await _to_thread_uncancellable(self._write_word_blocking, key, due_only)
        if written is not None:
            self.schedule_sync()
            if not written.recording and not due_only:
                self._queue_recording(written.key)

    async def write_pending(self) -> None:
        """Write every word whose notes are missing or behind, then queue unrecorded words."""
        rows = await asyncio.to_thread(self.persistence.rows)
        for row in rows:
            if row.note_ids is not None and not row.notes_behind:
                continue
            try:
                await self.write_word(row.key, due_only=True)
            except Exception as exc:  # noqa: BLE001 - one word never stops the others.
                logger.warning("could not write the Anki notes of %r: %s", row.key.term, exc)
        await self._queue_unrecorded()

    def _queue_recording(self, key: WordKey) -> None:
        if self.recorder is not None and self.recorder.wanted(key.language):
            self.recorder.queue(key)

    async def _queue_unrecorded(self) -> None:
        if self.recorder is None:
            return
        # Read under the lock: a recording handed over meanwhile is then seen, not queued again.
        async with self._lock:
            keys = await _to_thread_uncancellable(self._unrecorded_blocking, self.recorder)
        for key in keys:
            self.recorder.queue(key)

    def _unrecorded_blocking(self, recorder: Recorder) -> list[WordKey]:
        collection = self._require_collection()
        return [
            row.key
            for row in self.persistence.rows()
            if not row.recording
            and recorder.wanted(row.key.language)
            # A word whose notes the reader deleted is not recorded.
            and (
                row.note_ids is None
                or any(_note_or_none(collection, note_id) for note_id in row.note_ids)
            )
        ]

    async def add_recording(self, key: WordKey, audio: bytes) -> str | None:
        """Add a word's recording to the collection and to its notes."""
        async with self._lock:
            filename = await _to_thread_uncancellable(self._add_recording_blocking, key, audio)
        if filename is not None:
            self.schedule_sync()
        return filename

    async def sync_now(self) -> None:
        """Sync once at once, without the debounce."""
        async with self._lock:
            await self._sync_once()

    async def wait_for_media_sync(self, timeout: float = MEDIA_SYNC_WAIT_SECONDS) -> None:
        """Wait until the media sync a collection sync started has finished, or the timeout."""
        deadline = self.clock() + timeout
        while self.collection is not None and self.clock() < deadline:
            try:
                active = await asyncio.to_thread(
                    self.sync_backend.media_sync_status,
                    self.collection,
                )
            except Exception as exc:  # noqa: BLE001 - a failed media sync ends the wait.
                logger.warning("Anki media sync failed: %s", exc)
                return
            if not active:
                return
            await self.sleep(0.5)

    def schedule_sync(self) -> None:
        """Request a sync; repeated requests are coalesced into five-minute ticks."""
        self._sync_generation += 1
        if self._sync_task is None or self._sync_task.done():
            self._sync_task = asyncio.create_task(
                self._sync_loop(),
                name="lexiflux-anki-sync",
            )

    async def wait_for_sync(self) -> None:
        """Wait for the currently scheduled sync, primarily for orderly tests."""
        if self._sync_task is not None:
            await self._sync_task

    async def _sync_loop(self) -> None:
        try:
            while self._synced_generation < self._sync_generation:
                if self._last_sync_at is not None:
                    delay = self._last_sync_at + SYNC_INTERVAL_SECONDS - self.clock()
                    if delay > 0:
                        logger.info("Anki [%s] next sync in %.0f s", self.folder.name, delay)
                        await self.sleep(delay)
                synced = False
                async with self._lock:
                    target_generation = self._sync_generation
                    synced = await self._sync_once()
                    if synced:
                        self._synced_generation = target_generation
                if synced:
                    await self.write_pending()
        finally:
            self._sync_task = None

    async def _sync_once(self) -> bool:
        """One sync under the held lock; failures are recorded, never raised."""
        started_at = self.wall()
        try:
            await self._sync_with_auth_retry(bootstrap=False)
            await asyncio.to_thread(self.persistence.mark_synced, started_at)
        except FullSyncRequiredError as exc:
            self.sync_error = str(exc)
            self._last_sync_result = "full-sync-required"
            logger.error("Anki sync requires manual resolution: %s", exc)  # noqa: TRY400
        except Exception as exc:  # noqa: BLE001 - sync never affects card delivery.
            self.sync_error = str(exc)
            self._last_sync_result = "error"
            logger.warning("Anki sync failed: %s", exc)
        else:
            self.sync_error = None
            self._last_sync_result = "ok"
            self._last_sync_at = self.clock()
            self._last_sync_wall = datetime.now(tz=UTC)
            return True
        self._last_sync_at = self.clock()
        self._last_sync_wall = datetime.now(tz=UTC)
        return False

    async def status(self) -> SyncState:
        """Return sync state, including durable collection changes after a restart."""
        required = SyncCollectionResponse.NO_CHANGES
        empty_account = False
        local_changes = self._synced_generation < self._sync_generation
        rows: list[WordRow] = []
        try:
            async with self._lock:
                required, empty_account, modified = await _to_thread_uncancellable(
                    self._sync_status_blocking,
                )
                local_changes = local_changes or modified
                rows = await asyncio.to_thread(self.persistence.rows)
        except Exception as exc:  # noqa: BLE001 - status still reports its cached state.
            logger.warning("could not read Anki sync status: %s", exc)
            required = (
                SyncCollectionResponse.NORMAL_SYNC
                if self._synced_generation < self._sync_generation
                else SyncCollectionResponse.NO_CHANGES
            )
        if empty_account and required == SyncCollectionResponse.FULL_UPLOAD:
            # The first upload into a brand-new account is lexiflux's to make, not the reader's.
            required = SyncCollectionResponse.NORMAL_SYNC
        local_changes = local_changes or any(
            row.note_ids is None or not row.reached_ankiweb or row.changed_since for row in rows
        )
        full = required in _FULL_SYNC
        return SyncState(
            enabled=True,
            last_result=self._last_sync_result,
            last_sync_at=self._last_sync_wall,
            # AnkiWeb answers "sync needed" for either side's changes; only the copy tells whose.
            unsynced_changes=local_changes or full,
            ankiweb_newer=required != SyncCollectionResponse.NO_CHANGES and not local_changes,
            full_sync_required=full
            or bool(self.sync_error and "one-way full sync" in self.sync_error),
            sync_error=self.sync_error,
        )

    def _sync_status_blocking(self) -> tuple[int, bool, bool]:
        collection = self._require_collection()
        # Status never logs in: without a key it reports what is already known.
        auth = self._auth or self.persistence.load_auth()
        empty_account = self.persistence.empty_account()
        modified = collection.mod > collection.db.scalar("select ls from col")
        if auth is None:
            return SyncCollectionResponse.NO_CHANGES, empty_account, modified
        response = self.sync_backend.sync_status(collection, auth)
        return response.required, empty_account, modified

    async def _sync_with_auth_retry(self, *, bootstrap: bool) -> None:
        try:
            await _to_thread_uncancellable(self._sync_blocking, bootstrap)
        except SyncError as exc:
            if exc.kind != SyncErrorKind.AUTH:
                raise
            self._auth = None
            await asyncio.to_thread(self.persistence.drop_auth)
            await _to_thread_uncancellable(self._sync_blocking, bootstrap)

    def _sync_blocking(self, bootstrap: bool) -> None:  # noqa: FBT001
        collection = self._require_collection()
        auth = self._get_auth(collection)
        output = self.sync_backend.sync_collection(collection, auth)
        auth = _follow_endpoint(auth, output.new_endpoint)
        self._auth = auth
        self.persistence.save_auth(auth)
        required = output.required
        if bootstrap:
            self.persistence.set_empty_account(required == SyncCollectionResponse.NO_CHANGES)
            if required in (
                SyncCollectionResponse.FULL_DOWNLOAD,
                SyncCollectionResponse.FULL_SYNC,
            ):
                self.sync_backend.full_download(collection, auth, output.server_media_usn)
            elif required == SyncCollectionResponse.FULL_UPLOAD:
                raise FullSyncRequiredError
            return
        if required not in _FULL_SYNC:
            return
        if self.persistence.empty_account():
            if required == SyncCollectionResponse.FULL_UPLOAD:
                self.sync_backend.full_upload(collection, auth, output.server_media_usn)
                self.persistence.set_empty_account(False)
                return
            if not _has_lexiflux_notes(collection):
                # Another device filled the account first; this copy holds nothing to lose.
                self.sync_backend.full_download(collection, auth, output.server_media_usn)
                self.persistence.set_empty_account(False)
                return
        raise FullSyncRequiredError

    def _get_auth(self, collection: Collection) -> SyncAuth:
        if self._auth is None:
            self._auth = self._resolve_auth(collection)
        return self._auth

    def _resolve_auth(self, collection: Collection) -> SyncAuth:
        stored = self.persistence.load_auth()
        if stored is not None:
            return stored
        credentials = self.persistence.credentials()
        if credentials is None or credentials.password is None:
            raise LoginRequiredError
        attempt = (credentials.username, _digest(credentials.password))
        if attempt == self._rejected:
            raise LoginRejectedError
        try:
            auth = self.sync_backend.login(
                collection,
                credentials.username,
                credentials.password,
                None,
            )
        except SyncError as exc:
            if exc.kind == SyncErrorKind.AUTH:
                self._rejected = attempt
                raise LoginRejectedError from exc
            raise
        self.persistence.save_auth(auth)
        return auth

    def _write_word_blocking(self, key: WordKey, due_only: bool) -> WordRow | None:  # noqa: FBT001
        row = self.persistence.row(key)
        if row is None:
            return None
        if due_only and row.note_ids is not None and not row.notes_behind:
            # Written meanwhile by the request that recorded it.
            return None
        collection = self._require_collection()
        try:
            model = _ensure_note_type(collection)
        except MisconfiguredNoteTypeError:
            if row.note_ids is not None:
                self.persistence.save_row(replace(row, notes_behind=True))
            raise
        if row.note_ids is None:
            row = self._take_over_or_add(collection, model, row)
            action = "added"
        else:
            _update_notes(collection, row, row.note_ids)
            action = "updated"
        logger.info(
            "Anki [%s] %s the notes of %s %r in %r",
            self.folder.name,
            action,
            key.language,
            key.term,
            row.deck,
        )
        row = replace(
            row,
            changed_since=True,
            notes_behind=False,
            notes_written_at=self.wall(),
        )
        self.persistence.save_row(row)
        return row

    def _take_over_or_add(self, collection: Collection, model: dict, row: WordRow) -> WordRow:
        deck_id = _deck_id(collection, row.deck)
        taken = self._find_word_notes(collection, row)
        recording = row.recording or _recording_of(taken, row.key.language)
        row = replace(row, recording=recording)
        note_ids = []
        for index, found in enumerate(taken):
            note = found or collection.new_note(model)
            note.fields = list(_note_fields(row, index))
            if found is None:
                collection.add_note(note, deck_id)
            else:
                collection.update_note(note)
            note_ids.append(int(note.id))
        if any(taken):
            logger.info(
                "Anki [%s] took over %d existing notes of %r",
                self.folder.name,
                sum(found is not None for found in taken),
                row.key.term,
            )
        return replace(row, note_ids=tuple(note_ids))

    def _find_word_notes(self, collection: Collection, row: WordRow) -> list[AnkiNote | None]:
        """The word's existing notes by shape, tier by tier; a crash between adding and
        recording ids must not add them twice, and exported notes are taken over."""
        taken: list[AnkiNote | None] = [None, None, None]
        excluded = {
            note_id
            for other in self.persistence.rows()
            if other.key != row.key and other.note_ids
            for note_id in other.note_ids
        }
        for tier in self.persistence.takeover_tiers(row):
            ids = _with_children(
                collection,
                [deck_id for name in tier.decks if (deck_id := collection.decks.id_for_name(name))],
            )
            if tier.include and not ids:
                continue
            found = find_shapes(
                collection,
                row.key.term,
                ids if tier.include else None,
                excluded,
                exclude_decks=[] if tier.include else ids,
            )
            for index, note in enumerate(found):
                if taken[index] is None and note is not None:
                    taken[index] = note
                    excluded.add(int(note.id))
            if all(note is not None for note in taken):
                break
        return taken

    def _rewrite_blocking(self) -> None:
        """After a fresh bootstrap, put back the notes AnkiWeb's copy may lack."""
        collection = self._require_collection()
        for row in self.persistence.rows():
            if row.note_ids is None:
                continue
            if row.reached_ankiweb and not row.changed_since:
                continue
            try:
                self._rewrite_row(collection, row)
            except Exception as exc:  # noqa: BLE001 - one word never stops the others.
                logger.warning("could not re-write the Anki notes of %r: %s", row.key.term, exc)

    def _rewrite_row(self, collection: Collection, row: WordRow) -> None:
        assert row.note_ids is not None  # noqa: S101 - callers skip pending rows.
        present = [note_id for note_id in row.note_ids if _note_or_none(collection, note_id)]
        if row.reached_ankiweb:
            # The reader deleted what AnkiWeb's copy lacks; only present notes are updated.
            _update_notes(collection, row, present)
            self.persistence.save_row(replace(row, notes_written_at=self.wall()))
            return
        try:
            model = _ensure_note_type(collection)
        except MisconfiguredNoteTypeError:
            self.persistence.save_row(replace(row, note_ids=None))
            raise
        deck_id = _deck_id(collection, row.deck)
        note_ids = []
        for index, note_id in enumerate(row.note_ids):
            note = _note_or_none(collection, note_id)
            if note is None:
                note = collection.new_note(model)
                note.fields = list(_note_fields(row, index))
                collection.add_note(note, deck_id)
            else:
                note.fields = list(_note_fields(row, index))
                collection.update_note(note)
            note_ids.append(int(note.id))
        self.persistence.save_row(
            replace(
                row,
                note_ids=tuple(note_ids),
                changed_since=True,
                notes_written_at=self.wall(),
            ),
        )

    def _add_recording_blocking(self, key: WordKey, audio: bytes) -> str | None:
        row = self.persistence.row(key)
        if row is None or row.recording:
            return None
        collection = self._require_collection()
        filename = _add_media(collection, key.language, key.term, audio)
        logger.info("Anki [%s] added the recording %s", self.folder.name, filename)
        # Saved with "notes behind": a crash before the notes carry it is healed by the pass.
        row = replace(row, recording=filename, notes_behind=row.note_ids is not None)
        self.persistence.save_row(row)
        if row.note_ids is not None:
            try:
                _ensure_note_type(collection)
            except MisconfiguredNoteTypeError:
                logger.warning("the recording of %r waits for the note type", key.term)
                return filename
            _update_notes(collection, row, row.note_ids)
            self.persistence.save_row(
                replace(
                    row,
                    notes_behind=False,
                    changed_since=True,
                    notes_written_at=self.wall(),
                ),
            )
        return filename

    def _require_collection(self) -> Collection:
        if self.collection is None:
            raise RuntimeError("Anki collection is not open")
        return self.collection


def _digest(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _follow_endpoint(auth: SyncAuth, endpoint: str) -> SyncAuth:
    if not endpoint or endpoint == auth.endpoint:
        return auth
    return SyncAuth(hkey=auth.hkey, endpoint=endpoint)


def _ensure_note_type(collection: Collection) -> dict:
    models = collection.models
    existing = models.by_name(NOTE_TYPE_NAME)
    if existing is not None:
        fields = tuple(field["name"] for field in existing["flds"])
        templates = tuple(template["name"] for template in existing["tmpls"])
        if fields != FIELD_NAMES or templates != TEMPLATE_NAMES:
            logger.warning(
                "note type %s has fields %s and templates %s; expected %s and %s",
                NOTE_TYPE_NAME,
                fields,
                templates,
                FIELD_NAMES,
                TEMPLATE_NAMES,
            )
            raise MisconfiguredNoteTypeError
        return existing

    model = models.new(NOTE_TYPE_NAME)
    for name in FIELD_NAMES:
        models.add_field(model, models.new_field(name))
    for name, front, back in _TEMPLATES:
        template = models.new_template(name)
        template["qfmt"] = front
        template["afmt"] = back
        models.add_template(model, template)
    model["css"] = _CSS
    models.add(model)
    created = models.by_name(NOTE_TYPE_NAME)
    if created is None:
        raise RuntimeError(f"Anki did not create the {NOTE_TYPE_NAME} note type")
    return created


def _deck_id(collection: Collection, deck: str) -> int:
    deck_id = collection.decks.id(deck)
    if deck_id is None:
        raise AnkiError(f"could not create Anki deck {deck!r}")
    return int(deck_id)


def _with_children(collection: Collection, deck_ids: Iterable[int]) -> list[int]:
    # A deck clause `did:` leaves out child decks.
    return sorted(
        {
            int(child)
            for deck_id in deck_ids
            for child in collection.decks.deck_and_child_ids(deck_id)  # type: ignore[arg-type]
        },
    )


def _note_or_none(collection: Collection, note_id: int) -> AnkiNote | None:
    try:
        return collection.get_note(NoteId(note_id))
    except Exception:  # noqa: BLE001 - pylib raises NotFoundError for a deleted note.
        return None


def _has_lexiflux_notes(collection: Collection) -> bool:
    return any(
        model["name"].startswith(NOTE_TYPE_NAME) and collection.models.use_count(model)
        for model in collection.models.all()
    )


def _note_fields(row: WordRow, index: int) -> tuple[str, str]:
    front, back = row.fields[index]
    if not row.recording:
        return front, back
    tag = f" [sound:{row.recording}]"
    return (front + tag, back) if SOUND_FIELDS[index] == "Front" else (front, back + tag)


def _update_notes(collection: Collection, row: WordRow, note_ids: Iterable[int]) -> None:
    for index, note_id in enumerate(row.note_ids or ()):
        if note_id not in note_ids:
            continue
        note = _note_or_none(collection, note_id)
        if note is None:
            # The reader deleted it; lexiflux never re-adds a note it has written.
            continue
        fields = list(_note_fields(row, index))
        if note.fields != fields:
            note.fields = fields
            collection.update_note(note)


_SOUND_TAG = re.compile(r" ?\[sound:[^\]]*\]")


def strip_sound(value: str) -> str:
    return _SOUND_TAG.sub("", value)


def nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _sounds(value: str) -> list[str]:
    return re.findall(r"\[sound:([^\]]*)\]", value)


def _recording_of(notes: list[AnkiNote | None], language: str) -> str:
    prefix = f"lexiflux-{language}-"
    for note in notes:
        if note is None:
            continue
        for value in note.fields:
            for name in _sounds(value):
                if name.startswith(prefix):
                    return name
    return ""


def search_term(term: str) -> str:
    return _query_value(term).translate(_SEARCH_WILDCARDS).replace(":", "\\:")


@dataclass
class _Shapes:
    word_first: list[AnkiNote] = field(default_factory=list)
    blank: list[AnkiNote] = field(default_factory=list)
    translation_first: list[AnkiNote] = field(default_factory=list)
    cognates: list[AnkiNote] = field(default_factory=list)


def find_shapes(
    collection: Collection,
    term: str,
    deck_ids: list[int] | None,
    exclude: set[int],
    *,
    exclude_decks: Sequence[int] = (),
) -> list[AnkiNote | None]:
    """The word-first, blank and translation-first notes of a term in the given decks, or, with
    deck_ids None, in every deck except exclude_decks."""
    term = nfc(term)
    value = search_term(term)
    # Deck ids only, never names: a name may break or widen the search; did: must be parenthesised.
    if deck_ids is not None:
        decks = f"(did:{','.join(str(deck) for deck in deck_ids)})"
    elif exclude_decks:
        decks = f"-(did:{','.join(str(deck) for deck in exclude_decks)})"
    else:
        decks = ""
    queries = (
        f'{decks} ("Front:{value}" OR "Front:{value} [sound:*")',
        f'{decks} "Back:{value} (*"',
        f'{decks} "Back:{value}<br><br>*"',
    )
    found = _Shapes()
    seen: set[int] = set()
    for query in queries:
        for note_id in collection.find_notes(query):
            if int(note_id) in exclude or int(note_id) in seen:
                continue
            note = collection.get_note(note_id)
            if not _is_lexiflux_note(collection, note):
                continue
            seen.add(int(note_id))
            _classify(note, term, found)
    return _pick(found)


def _is_lexiflux_note(collection: Collection, note: AnkiNote) -> bool:
    model = collection.models.get(note.mid)
    if model is None or not model["name"].startswith(NOTE_TYPE_NAME):
        return False
    return tuple(field["name"] for field in model["flds"]) == FIELD_NAMES


def _sentence_has(back: str, term: str) -> bool:
    _head, separator, sentence = back.partition("<br><br>")
    return bool(separator) and term in sentence


def _classify(note: AnkiNote, term: str, found: _Shapes) -> None:
    front = nfc(strip_sound(note["Front"]))
    back = nfc(strip_sound(note["Back"]))
    prefix = f"{term}<br><br>"
    if front == term and back.startswith(prefix):
        found.cognates.append(note)
    elif front == term and _sentence_has(back, term):
        found.word_first.append(note)
    elif back.startswith(f"{term} ("):
        found.blank.append(note)
    elif back.startswith(prefix) and front != term and _sentence_has(back, term):
        found.translation_first.append(note)


def _pick(found: _Shapes) -> list[AnkiNote | None]:
    def newest(notes: list[AnkiNote]) -> AnkiNote | None:
        return max(notes, key=lambda note: note.mod, default=None)

    word_first = newest(found.word_first)
    translation_first = newest(found.translation_first)
    cognates = sorted(found.cognates, key=lambda note: note.id)
    if word_first is None and cognates:
        word_first = cognates.pop(0)
    if translation_first is None and cognates:
        translation_first = cognates.pop(0)
    return [word_first, newest(found.blank), translation_first]


def media_name(language: str, term: str) -> str:
    slug = re.sub(r"[\W_]+", "-", term.casefold()).strip("-")
    digest = hashlib.sha1(term.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    head = f"lexiflux-{language}-"
    tail = f"-{digest}.wav"
    room = MEDIA_NAME_LIMIT - len(head.encode("utf-8")) - len(tail.encode("utf-8"))
    while len(slug.encode("utf-8")) > room:
        slug = slug[:-1]
    return f"{head}{slug.rstrip('-')}{tail}"


def _add_media(collection: Collection, language: str, term: str, audio: bytes) -> str:
    staging_dir = Path(collection.path).parent / STAGING_DIR
    staging_dir.mkdir(exist_ok=True)
    staged = staging_dir / media_name(language, term)
    staged.write_bytes(audio)
    try:
        return collection.media.add_file(str(staged))
    finally:
        staged.unlink(missing_ok=True)


# `*` and `_` are wildcards in an Anki search, inside quotes as well as outside.
_SEARCH_WILDCARDS = str.maketrans({"*": r"\*", "_": r"\_"})


def _query_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


async def _to_thread_uncancellable[T](function: Callable[..., T], *args: object) -> T:
    """Let a blocking pylib call finish before cancellation closes its collection."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise
