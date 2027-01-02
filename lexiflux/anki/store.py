"""Headless Anki collection storage and safe, debounced AnkiWeb synchronization.

Ported from echo-words' `anki_store.py`; lexiflux's rules for it are in `specs/anki.md`.
"""

import asyncio
import hashlib
import logging
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from anki.collection import Collection
from anki.errors import SyncError, SyncErrorKind
from anki.notes import Note as AnkiNote
from anki.sync import SyncAuth
from anki.sync_pb2 import SyncCollectionResponse

from lexiflux.anki.notes import (
    MisconfiguredNoteTypeError,
    WordKey,
    WordRow,
    add_media,
    ensure_deck,
    ensure_note_type,
    find_shapes,
    has_lexiflux_notes,
    note_fields,
    note_or_none,
    recording_of,
    update_notes,
    with_children,
)
from lexiflux.anki.sync import (
    FullSyncRequiredError,
    LoginRejectedError,
    LoginRequiredError,
    PylibSyncBackend,
    SyncBackend,
    follow_endpoint,
)

SYNC_INTERVAL_SECONDS = 5 * 60
MEDIA_SYNC_WAIT_SECONDS = 60.0
_FULL_SYNC = (
    SyncCollectionResponse.FULL_SYNC,
    SyncCollectionResponse.FULL_DOWNLOAD,
    SyncCollectionResponse.FULL_UPLOAD,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Credentials:
    username: str
    # None for a login made in the UI: lexiflux never stores that password.
    password: str | None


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
                or any(note_or_none(collection, note_id) for note_id in row.note_ids)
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
        auth = follow_endpoint(auth, output.new_endpoint)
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
            if not has_lexiflux_notes(collection):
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
            model = ensure_note_type(collection)
        except MisconfiguredNoteTypeError:
            if row.note_ids is not None:
                self.persistence.save_row(replace(row, notes_behind=True))
            raise
        if row.note_ids is None:
            row = self._take_over_or_add(collection, model, row)
            action = "added"
        else:
            update_notes(collection, row, row.note_ids)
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
        deck_id = ensure_deck(collection, row.deck)
        taken = self._find_word_notes(collection, row)
        recording = row.recording or recording_of(taken, row.key.language)
        row = replace(row, recording=recording)
        note_ids = []
        for index, found in enumerate(taken):
            note = found or collection.new_note(model)
            note.fields = list(note_fields(row, index))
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
            ids = with_children(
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
        present = [note_id for note_id in row.note_ids if note_or_none(collection, note_id)]
        if row.reached_ankiweb:
            # The reader deleted what AnkiWeb's copy lacks; only present notes are updated.
            update_notes(collection, row, present)
            self.persistence.save_row(replace(row, notes_written_at=self.wall()))
            return
        try:
            model = ensure_note_type(collection)
        except MisconfiguredNoteTypeError:
            self.persistence.save_row(replace(row, note_ids=None))
            raise
        deck_id = ensure_deck(collection, row.deck)
        note_ids = []
        for index, note_id in enumerate(row.note_ids):
            note = note_or_none(collection, note_id)
            if note is None:
                note = collection.new_note(model)
                note.fields = list(note_fields(row, index))
                collection.add_note(note, deck_id)
            else:
                note.fields = list(note_fields(row, index))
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
        filename = add_media(collection, key.language, key.term, audio)
        logger.info("Anki [%s] added the recording %s", self.folder.name, filename)
        # Saved with "notes behind": a crash before the notes carry it is healed by the pass.
        row = replace(row, recording=filename, notes_behind=row.note_ids is not None)
        self.persistence.save_row(row)
        if row.note_ids is not None:
            try:
                ensure_note_type(collection)
            except MisconfiguredNoteTypeError:
                logger.warning("the recording of %r waits for the note type", key.term)
                return filename
            update_notes(collection, row, row.note_ids)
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


async def _to_thread_uncancellable[T](function: Callable[..., T], *args: object) -> T:
    """Let a blocking pylib call finish before cancellation closes its collection."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise
