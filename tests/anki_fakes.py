import asyncio
from collections import deque
from dataclasses import replace
from pathlib import Path

from anki.sync import SyncAuth
from anki.sync_pb2 import SyncCollectionResponse

from lexiflux.anki.notes import WordKey, WordRow
from lexiflux.anki.store import AnkiStore, Credentials, Recorder, Tier


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.delays: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.delays.append(delay)
        self.now += delay
        await asyncio.sleep(0)


class FakeSyncBackend:
    def __init__(
        self,
        required: list[int | Exception],
        *,
        full_download_error: Exception | None = None,
        full_upload_error: Exception | None = None,
        status_required: int = SyncCollectionResponse.NO_CHANGES,
        login_error: Exception | None = None,
        media_active: list[bool | Exception] | None = None,
    ) -> None:
        self.required = deque(required)
        self.full_download_error = full_download_error
        self.full_upload_error = full_upload_error
        self.status_required = status_required
        self.login_error = login_error
        self.login_key = "persisted-key"
        self.media_active = deque(media_active or [])
        self.login_calls: list[tuple[str, str, str | None]] = []
        self.auths: list[SyncAuth] = []
        self.full_downloads: list[tuple[str, int]] = []
        self.full_uploads: list[tuple[str, int]] = []
        self.status_calls = 0
        self.media_status_calls = 0
        self.calls: list[str] = []
        # Note fronts the collection held at each sync: what AnkiWeb received.
        self.synced_fronts: list[list[str]] = []

    def login(self, _collection, username, password, endpoint):
        self.login_calls.append((username, password, endpoint))
        if self.login_error is not None:
            raise self.login_error
        return SyncAuth(hkey=self.login_key, endpoint=endpoint or "https://login/")

    def sync_collection(self, collection, auth):
        self.calls.append("sync")
        self.auths.append(auth)
        self.synced_fronts.append(
            sorted(collection.get_note(nid)["Front"] for nid in collection.find_notes("")),
        )
        required = self.required.popleft() if self.required else SyncCollectionResponse.NO_CHANGES
        if isinstance(required, Exception):
            raise required
        return SyncCollectionResponse(
            required=required,
            new_endpoint="https://shard/",
            server_media_usn=42,
        )

    def sync_status(self, _collection, _auth):
        self.status_calls += 1
        return SyncCollectionResponse(required=self.status_required)

    def full_download(self, _collection, auth, server_usn):
        self.calls.append("download")
        self.full_downloads.append((auth.endpoint, server_usn))
        if self.full_download_error is not None:
            error, self.full_download_error = self.full_download_error, None
            raise error

    def full_upload(self, _collection, auth, server_usn):
        self.calls.append("upload")
        self.full_uploads.append((auth.endpoint, server_usn))
        if self.full_upload_error is not None:
            error, self.full_upload_error = self.full_upload_error, None
            raise error

    def media_sync_status(self, _collection):
        self.media_status_calls += 1
        active = self.media_active.popleft() if self.media_active else False
        if isinstance(active, Exception):
            raise active
        return active


class MemoryPersistence:
    """The persistence interface in memory, for the store's own tests."""

    def __init__(
        self,
        username: str = "owner@example.com",
        password: str | None = "secret",
    ) -> None:
        self.username = username
        self.password = password
        self.auth: SyncAuth | None = None
        self.auth_username: str | None = None
        self.empty = False
        self.word_rows: dict[WordKey, WordRow] = {}
        self.save_auth_threads: list[str] = []

    def credentials(self) -> Credentials | None:
        return Credentials(self.username, self.password)

    def load_auth(self) -> SyncAuth | None:
        if self.auth_username != self.username:
            return None
        return self.auth

    def save_auth(self, auth: SyncAuth) -> None:
        import threading  # noqa: PLC0415

        self.save_auth_threads.append(threading.current_thread().name)
        self.auth = auth
        self.auth_username = self.username

    def drop_auth(self) -> None:
        self.auth = None

    def empty_account(self) -> bool:
        return self.empty

    def set_empty_account(self, value: bool) -> None:  # noqa: FBT001
        self.empty = value

    def rows(self) -> list[WordRow]:
        return list(self.word_rows.values())

    def row(self, key: WordKey) -> WordRow | None:
        return self.word_rows.get(key)

    def save_row(self, row: WordRow) -> None:
        self.word_rows[row.key] = row

    def takeover_tiers(self, row: WordRow) -> list[Tier]:
        return [Tier((row.deck,))]

    def mark_synced(self, started_at: float) -> None:
        for key, row in list(self.word_rows.items()):
            if row.note_ids is None or row.notes_written_at is None:
                continue
            if row.notes_written_at < started_at:
                self.word_rows[key] = replace(row, reached_ankiweb=True, changed_since=False)


def word_fields(term: str, translation: str = "translation") -> tuple[tuple[str, str], ...]:
    sentence = f"A {term} here."
    return (
        (term, f"{translation}<br><br>{sentence}"),
        (f"A __({translation})___ here.", f"{term} ({translation})<br><br>{sentence}"),
        (translation, f"{term}<br><br>{sentence}"),
    )


def pending_row(
    term: str,
    *,
    language: str = "en",
    translation: str = "translation",
    deck: str = "Lexiflux English",
) -> WordRow:
    return WordRow(WordKey(language, term), word_fields(term, translation), deck)


def make_store(
    folder: Path,
    persistence: MemoryPersistence,
    backend: FakeSyncBackend,
    clock: FakeClock | None = None,
    recorder: Recorder | None = None,
) -> AnkiStore:
    clock = clock or FakeClock()
    return AnkiStore(
        folder,
        persistence,
        sync_backend=backend,
        clock=clock,
        sleep=clock.sleep,
        recorder=recorder,
    )
